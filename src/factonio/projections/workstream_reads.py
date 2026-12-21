"""Thin `mode=ro` reads of the `/v2` workstream projection (`workstreams._project_batch`), each one batched query on
the request's lent connection inside its read snapshot: every card's board order and kanban runs, each
workstream's ``start_workstream`` reason and the Retry-limit inputs (`load_retry_inputs`).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .. import trail
from ..foundation.vocabulary import group_rows_by_workstream
from ..foundation.kanban_links import known_parents, read_linked_workstreams
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, table_columns
from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS, WORKER_PROFILE
from ..verification.panel import classify_phase_from_card
from ..verification.retry_assessment import RETRY_LIMIT_DECISION
from ..verification.rounds import SPAWN_VERIFY
from .retry_limit import RetryInputs
from .watermark import enrich, has_table, trail_db_exists

_RUN_FIELDS = ("started_at", "ended_at", "outcome", "error", "metadata", "head_sha")


def load_runs(conn: sqlite3.Connection, names: Sequence[str]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """``(runs, seq)``: each card's runs oldest first (times, outcome, the full head its metadata recorded and only the
    budget evidence the Retry rules read: the error of a crashed or reclaimed run, a crashed run's metadata, else only
    its recorded ``verdict``) and its board insertion order (``tasks`` rowid: the same-second tie-break of
    `rounds.card_age_key`); never served."""
    error = "CASE WHEN r.outcome IN ('crashed', 'reclaimed') THEN r.error END" \
        if "error" in table_columns(conn, "task_runs") else "NULL"
    rows = chunked_in_query(conn, f"SELECT t.id, t.rowid, r.id, r.started_at, r.ended_at, r.outcome, {error}, CASE WHEN "
                            "r.outcome = 'crashed' THEN r.metadata WHEN json_valid(r.metadata) AND json_type(r.metadata, "
                            "'$.verdict') = 'text' THEN json_object('verdict', json_extract(r.metadata, '$.verdict')) "
                            "END, CASE WHEN json_valid(r.metadata) THEN "
                            "json_extract(r.metadata, '$.head_sha') END FROM tasks t LEFT JOIN task_runs r ON "
                            f"r.task_id = t.id WHERE t.{KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) "
                            "ORDER BY t.rowid, r.id", list(names))
    runs: dict[str, list[dict[str, Any]]] = {}
    seq: dict[str, int] = {}
    for row in rows:
        seq[str(row[0])] = int(row[1])
        if row[2] is not None:
            head = row[8].lower() if isinstance(row[8], str) and FULL_SHA_RE.fullmatch(row[8].lower()) else None
            runs.setdefault(str(row[0]), []).append(dict(zip(_RUN_FIELDS, (*row[3:8], head), strict=True)))
    return runs, seq


def start_whys(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, str]:
    if conn is None or not names or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = "
                                                 "'decisions'").fetchone() is None:
        return {}
    col = trail.workstream_column(conn, "decisions")
    rows = chunked_in_query(conn, f"SELECT {col}, why FROM decisions WHERE decision = 'start_workstream' AND {col} "
                            "IN ({placeholders}) ORDER BY ts DESC, rowid DESC", list(names))
    return {str(r[0]): r[1] for r in rows if isinstance(r[1], str)}  # newest first, so the earliest row wins



_RETRY_ROWS = (RETRY_LIMIT_DECISION, *MECHANICAL_VERIFY_DECISIONS, SPAWN_VERIFY)


def _retry_trail(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> Optional[dict[str, list[dict[str, Any]]]]:
    """Each workstream's `retry_limit_decision`, Mechanical Verification and recorded Verify round rows in Decision
    Trail append order (what `guard_retry_limit` reads); ``None`` when a `trail.db` exists but could not be opened
    (unknown, never empty)."""
    if conn is None or not has_table(conn, "decisions"):
        return None if conn is not None or trail_db_exists(trail.trail_db_path()) else {n: [] for n in names}
    col = trail.workstream_column(conn, "decisions")
    rows = enrich(conn, chunked_in_query(conn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND decision "
                                         f"IN ({', '.join('?' for _ in _RETRY_ROWS)}) ORDER BY rowid", list(names),
                                         suffix_params=_RETRY_ROWS))
    return group_rows_by_workstream(names, rows)


def _build_executions_bound(conn: sqlite3.Connection, names: Sequence[str]) -> dict[str, int]:
    """Each workstream's upper bound on the Build executions `guard_retry_limit` budgets: its worker Build Cards
    (archived too), since each Unit charges at most one execution per Build Card (`rounds.unit_charges`)."""
    col, out = KANBAN_WORKSTREAM_COLUMN, dict[str, int]()
    for row in chunked_in_query(
            conn, f"SELECT t.{col}, t.title, t.skills FROM tasks t WHERE t.{col} IN ({{placeholders}}) AND "
                  "t.assignee = ?", list(names), suffix_params=(WORKER_PROFILE,)):
        if classify_phase_from_card({"title": row[1], "skills": row[2]}) == "build":
            out[str(row[0])] = out.get(str(row[0]), 0) + 1
    return out


RetryRepo = tuple[Optional[dict[str, Any]], Optional[int], Optional[str]]  # registry entry, max_retries, mode
_NO_REPO: RetryRepo = (None, None, None)


def load_retry_inputs(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
                      repos: dict[str, RetryRepo], parents: Mapping[str, list[str]]) -> dict[str, RetryInputs]:
    """The `RetryInputs` of each workstream that may serve a Retry-limit step (a recorded decision, or more Build
    executions than its ``max_retries`` by `_build_executions_bound`: no Unit can spend more): the very rows
    `guard_retry_limit` reads (every Card, archived too,
    with its body, Kanban parents and idempotency key; full runs; the Trail rows), in one batch over the lent
    connections. ``repos``: each workstream's registered Repository entry, resolved ``max_retries`` and resolved mode
    (the snapshot's, start evidence first; ``None``: unknown). ``parents``: the Card links the request already read.
    ``sqlite3.Error`` when `kanban.db` cannot be read (the caller's 503). A `trail.db` these reads take as absent
    (`watermark.open_trail`) serves no step and no choice: unknown evidence authorizes nothing.

    shortcut: a workstream at its limit re-parses its Card headers here (the Thread Card read already cut them once);
    share that read's header memo if limit-reaching workstreams ever dominate a scope."""
    rows, bound = _retry_trail(tconn, names), _build_executions_bound(kconn, names) if names else {}

    def over(name: str) -> bool:
        limit = repos.get(name, _NO_REPO)[1]
        return limit is None or bound.get(name, 0) > limit

    wanted = [n for n in names if rows is not None and (bool(rows[n]) or over(n))]
    if not wanted:
        return {}
    status, tasks, runs = read_linked_workstreams(Path(), wanted, conn=kconn, include_card_fields=True,
                                                  loader=known_parents(parents))
    if status != "ok" or rows is None:
        raise sqlite3.OperationalError(f"kanban.db is {status}")
    ids = [t["id"] for mine in tasks.values() for t in mine]
    keys = {str(r[0]): r[1] for r in chunked_in_query(
        kconn, "SELECT id, idempotency_key FROM tasks WHERE id IN ({placeholders}) AND idempotency_key IS NOT NULL",
        ids)} if ids and "idempotency_key" in table_columns(kconn, "tasks") else {}
    out = {}
    for name in wanted:
        mine = tasks.get(name, [])
        out[name] = RetryInputs(
            repo=repos.get(name, _NO_REPO)[0], max_retries=repos.get(name, _NO_REPO)[1], tasks=mine,
            runs={str(t["id"]): runs.get(t["id"], []) for t in mine},
            keys={str(t["id"]): keys[str(t["id"])] for t in mine if str(t["id"]) in keys},
            decisions=[r for r in rows[name] if r["decision"] == RETRY_LIMIT_DECISION],
            receipts=[r for r in rows[name] if r["decision"] not in (RETRY_LIMIT_DECISION, SPAWN_VERIFY)],
            mode=repos.get(name, _NO_REPO)[2], rosters=[r for r in rows[name] if r["decision"] == SPAWN_VERIFY])
    return out
