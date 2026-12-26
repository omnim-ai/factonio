"""Thin `mode=ro` reads behind the reviewed Retry choices (`retry_options`) and the stored decisions served back
(`decision_receipts`), each one batched query on the request's lent `trail.db` connection inside its read snapshot, and
the memo token of what those terms read outside the Workstream (`base_tokens`). Nothing is written.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Mapping, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query
from ..foundation.vocabulary import ASSESS_PHASE, DESIGN_DECISION_CHOICES
from ..trail.countersign import COUNTERSIGN_DECISION, SPECIALIST_COUNTERSIGN_DECISION
from ..trail.store import enrich
from ..verification.retry_assessment import RETRY_LIMIT_DECISION
from ..verification.review_correction import BASE_DECISIONS
from .watermark import has_table

ROUND_ROWS = ("spawn_verify",)
RECEIPT_ROWS: tuple[str, ...] = (*DESIGN_DECISION_CHOICES, COUNTERSIGN_DECISION, SPECIALIST_COUNTERSIGN_DECISION)
Rows = dict[str, list[dict[str, Any]]]


def _marks(values: Sequence[Any]) -> str:
    return ", ".join("?" for _ in values)


def workstream_rows(conn: Optional[sqlite3.Connection], names: Sequence[str], decisions: Sequence[str]) -> Optional[Rows]:
    """Each Workstream's whole ``decisions`` rows in append order (superseded ones marked); ``None`` without a readable
    Decision Trail."""
    if conn is None or not has_table(conn, "decisions"):
        return None
    col = trail.workstream_column(conn, "decisions")
    out: Rows = {name: [] for name in names}
    for row in enrich(conn, chunked_in_query(
            conn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND decision IN ({_marks(decisions)}) "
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


def undecided(tasks: Sequence[Mapping[str, Any]], decisions: Sequence[Mapping[str, Any]]) -> bool:
    """Does a finished assessment among the ``tasks`` of one Workstream still wait for its decision?"""
    decided = {str(row.get("card_id")) for row in decisions}
    return any(str(t.get("status")) == "done" and str(t.get("id")) not in decided
               and f"factonio:{ASSESS_PHASE}" in str(t.get("skills")) for t in tasks)


def base_tokens(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], names: Sequence[str]
                ) -> dict[str, tuple[Any, ...]]:
    """The memo token of each Workstream with an `undecided` assessment: any row of any Workstream that may move a Change
    to another base replaces the terms it serves. A Workstream without one is not named and never re-read for it."""
    if kconn is None or tconn is None or not names or not has_table(kconn, "tasks") or not has_table(tconn, "decisions"):
        return {}
    done = [(str(row[0]), str(row[1])) for row in chunked_in_query(
        kconn, f"SELECT {KANBAN_WORKSTREAM_COLUMN}, id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) "
               "AND status = 'done' AND skills LIKE ?", list(names), suffix_params=(f"%factonio:{ASSESS_PHASE}%",))]
    if not done:
        return {}
    decided = {str(row[0]) for row in chunked_in_query(
        tconn, "SELECT card_id FROM decisions WHERE card_id IN ({placeholders}) AND decision = ?",
        [card_id for _, card_id in done], suffix_params=(RETRY_LIMIT_DECISION,))}
    waiting = {name for name, card_id in done if card_id not in decided}
    if not waiting:
        return {}
    token = tuple(tconn.execute(f"SELECT COUNT(*), MAX(rowid) FROM decisions WHERE decision IN ({_marks(BASE_DECISIONS)})",
                                BASE_DECISIONS).fetchone())
    return dict.fromkeys(waiting, token)


def receipt_rows(conn: Optional[sqlite3.Connection], names: Sequence[str], signed: Mapping[str, Iterable[str]]
                 ) -> dict[str, Optional[dict[str, dict[str, Any]]]]:
    """Each Workstream's stored design and override rows by id, in append order, with the ``signed`` specialist overrides
    it rests on wherever they were recorded; ``None`` without a readable Decision Trail."""
    own = workstream_rows(conn, names, RECEIPT_ROWS)
    if own is None:
        return dict.fromkeys(names)
    wanted = {name: set(signed.get(name, ())) for name in names}
    other = rows_by_id(conn, {i for ids in wanted.values() for i in ids})
    return {name: {**{str(r["id"]): r for r in own.get(name, [])}, **{i: other[i] for i in sorted(wanted[name]) if i in other}}
            for name in names}
