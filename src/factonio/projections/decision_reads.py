"""Thin `mode=ro` reads behind the reviewed Retry choices (`retry_options`) and the stored decisions served back
(`decision_receipts`), each one batched query on the request's lent `trail.db` connection inside its read snapshot, and
the memo token of what those terms read outside the Workstream (`base_tokens`). Nothing is written.
"""

from __future__ import annotations

import sqlite3
from functools import cache, partial
from typing import Any, Hashable, Iterable, Mapping, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, load_runs_by_task
from ..foundation.vocabulary import ASSESS_PHASE, DESIGN_DECISION_CHOICES
from ..trail.countersign import COUNTERSIGN_DECISION, SPECIALIST_COUNTERSIGN_DECISION
from ..trail.store import enrich
from ..verification.retry_assessment import RETRY_LIMIT_DECISION, assessed_build_id
from ..verification.review_correction import (
    BASE_DECISIONS, BaseHistory, FindingFacts, assessment_stamps, base_record_ids, delivery_target,
)
from . import memo
from .watermark import has_table

ROUND_ROWS = ("spawn_verify",)
RECEIPT_ROWS: tuple[str, ...] = (*DESIGN_DECISION_CHOICES, COUNTERSIGN_DECISION, SPECIALIST_COUNTERSIGN_DECISION)
Rows = dict[str, list[dict[str, Any]]]


def _marks(values: Sequence[Any]) -> str:
    return ", ".join("?" for _ in values)


def workstream_rows(conn: Optional[sqlite3.Connection], names: Sequence[str], decisions: Sequence[str], *,
                    any_spelling: bool = False) -> Optional[Rows]:
    """Each Workstream's whole ``decisions`` rows in append order (superseded ones marked), in ``any_spelling`` as
    `trail.reserved_rows.design_decided` settles one; ``None`` without a readable Decision Trail."""
    if conn is None or not has_table(conn, "decisions"):
        return None
    col = trail.workstream_column(conn, "decisions")
    decision, out = "lower(trim(decision))" if any_spelling else "decision", Rows({name: [] for name in names})
    for row in enrich(conn, chunked_in_query(
            conn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND {decision} IN ({_marks(decisions)}) "
                  "ORDER BY rowid", list(names), suffix_params=tuple(decisions))) if names else ():
        out.setdefault(str(row.get("workstream")), []).append(row)
    return out


def base_rows(conn: Optional[sqlite3.Connection]) -> list[dict[str, Any]]:
    """Every row of any Workstream that may state a Change's base (`BASE_DECISIONS`), in append order."""
    if conn is None or not has_table(conn, "decisions"):
        return []
    return list(enrich(conn, conn.execute(f"SELECT * FROM decisions WHERE decision IN ({_marks(BASE_DECISIONS)}) "
                                          "ORDER BY rowid", BASE_DECISIONS).fetchall()))


def rows_by_id(conn: Optional[sqlite3.Connection], ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The rows of exactly ``ids``, of any Workstream."""
    wanted = sorted(set(ids))
    if conn is None or not wanted or not has_table(conn, "decisions"):
        return {}
    return {str(row["id"]): row for row in enrich(conn, chunked_in_query(
        conn, "SELECT * FROM decisions WHERE id IN ({placeholders})", wanted))}


Assessed = tuple[Optional[str], Optional[str], str]  # (`owner/repo`, Unit, Build id) an assessment Card is stamped for


def _assessed(body: Any) -> Optional[Assessed]:
    repo_name, _, unit = assessment_stamps(body)
    build_id = assessed_build_id({"body": body})
    return None if build_id is None else (repo_name, unit, build_id)


def base_tokens(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], names: Sequence[str],
                registry: Mapping[str, Any], versions: Mapping[str, Hashable], extra: Hashable) -> dict[str, tuple[str, ...]]:
    """Of each Workstream with a finished assessment nobody decided on: the ids, in append order, of the rows of any
    Workstream that state or move the base of a Change it assesses (`base_record_ids`). They are its memo token, so no other
    row replaces the view, and the only base rows its terms need (`workstream_reads.load_retry_inputs`). ``versions`` and
    ``extra``: what keys its own Cards, the registry and the stores. A Workstream without such an assessment is not named.

    A new base row anywhere costs one pass over those rows (`BaseHistory`) and one batched read of the assessed Builds,
    however many Workstreams wait."""
    if kconn is None or tconn is None or not names or not has_table(kconn, "tasks") or not has_table(tconn, "decisions"):
        return {}
    done = [(str(row[0]), str(row[1]), row[2]) for row in chunked_in_query(
        kconn, f"SELECT {KANBAN_WORKSTREAM_COLUMN}, id, body FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) "
               "AND status = 'done' AND skills LIKE ? ORDER BY id", list(names), suffix_params=(f"%factonio:{ASSESS_PHASE}%",))]
    decided = {str(row[0]) for row in chunked_in_query(
        tconn, "SELECT card_id FROM decisions WHERE card_id IN ({placeholders}) AND decision = ?",
        [card_id for _, card_id, _ in done], suffix_params=(RETRY_LIMIT_DECISION,))}
    waiting: dict[str, list[Assessed]] = {}
    for name, card_id, body in done:
        if card_id not in decided:
            waiting.setdefault(name, []).extend(filter(None, [_assessed(body)]))
    if not waiting:
        return {}
    newest = tuple(tconn.execute(f"SELECT COUNT(*), MAX(rowid) FROM decisions WHERE decision IN ({_marks(BASE_DECISIONS)})",
                                 BASE_DECISIONS).fetchone())

    @cache
    def read() -> tuple[dict[str, dict[str, Any]], dict[str, Any], BaseHistory, dict[str, int]]:
        ids = sorted({build_id for assessed in waiting.values() for _, _, build_id in assessed})
        builds = {str(r[0]): {"id": str(r[0]), "body": r[1], "status": r[2]} for r in chunked_in_query(
            kconn, "SELECT id, body, status FROM tasks WHERE id IN ({placeholders})", ids)}
        rows = base_rows(tconn)
        return builds, load_runs_by_task(kconn, list(builds)), BaseHistory(rows), {str(r["id"]): n for n, r in enumerate(rows)}

    def token(name: str) -> tuple[str, ...]:
        builds, runs, history, order = read()
        ids = set[str]()
        for repo_name, unit, build_id in waiting[name]:
            build = builds.get(build_id)
            for slug, entry in registry.items():
                if build is not None and isinstance(entry, Mapping) and entry.get("repo") == repo_name:
                    facts = FindingFacts({**entry, "slug": slug}, name, unit, [build], runs, (), {}, {}, {}, None)
                    target = delivery_target(facts, build)
                    ids.update(() if target is None else base_record_ids(facts, build, target, history.naming(build, target)))
        return tuple(sorted(ids, key=order.__getitem__))

    return {name: memo.get_or_compute(("v2_bases", name), (versions[name], extra, newest), partial(token, name)) for name in waiting}


def receipt_rows(conn: Optional[sqlite3.Connection], names: Sequence[str], signed: Mapping[str, Iterable[str]]
                 ) -> dict[str, Optional[dict[str, dict[str, Any]]]]:
    """Each Workstream's stored design and override rows by id, in append order, with the ``signed`` specialist overrides
    it rests on wherever they were recorded; ``None`` without a readable Decision Trail."""
    own = workstream_rows(conn, names, RECEIPT_ROWS, any_spelling=True)
    if own is None:
        return dict.fromkeys(names)
    wanted = {name: set(signed.get(name, ())) for name in names}
    other = rows_by_id(conn, {i for ids in wanted.values() for i in ids})
    return {name: {**{str(r["id"]): r for r in own.get(name, [])}, **{i: other[i] for i in sorted(wanted[name]) if i in other}}
            for name in names}
