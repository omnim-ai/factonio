"""Thin `mode=ro` reads of the `/v2` workstream projection (`workstreams._project_batch`), each one batched query on
the request's lent connection inside its read snapshot: every card's board order and kanban runs, each
workstream's ``start_workstream`` reason and the Retry-limit inputs (`load_retry_inputs`).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, chunked_in_query, query_workstreams_cards, table_columns,
)
from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS, WORKER_PROFILE
from ..metrics.card_scope import read_retry_records, without_replaced_attempts
from ..metrics.cards import load_card_parents
from ..verification.merge_only import repair_cards
from ..verification.panel import classify_phase_from_card
from ..verification.retry_assessment import RETRY_LIMIT_DECISION
from ..verification.retry_charges import NO_RECORDS
from .retry_limit import RetryInputs
from .watermark import enrich, has_table, trail_db_exists

_RUN_FIELDS = ("started_at", "ended_at", "outcome", "error", "metadata", "head_sha", "block_kind", "id",
               "unreadable", "verdict", "findings", "limits")
# What `unit_history` reads to tell what blocks a card now: crashes, the breaker's give-up, whatever replaces or clears
# it, and each new run (`claimed`: a card can leave ``blocked`` without an ``unblocked`` event).
STOP_EVENTS = ("crashed", "timed_out", "protocol_violation", "gave_up", "blocked", "block_loop_detected", "unblocked",
               "completed", "claimed")


def load_runs(conn: sqlite3.Connection, names: Sequence[str]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """``(runs, seq)``: each card's runs oldest first (times, outcome, the full head its metadata recorded, the kind of
    the block that ended it, its id, whether its metadata is ``unreadable`` (present but no JSON object; absent is not),
    its recorded Verdict with the JSON text of a non-pass one's ``findings`` and disclosed ``limits`` (scrubbed by
    `covered_failures` before any is served) and only the budget evidence `run_spends_retry` reads: the error of a
    crashed or reclaimed run, a crashed run's metadata) and its board insertion order (``tasks`` rowid: the same-second
    tie-break of `rounds.card_age_key`); never served as is."""
    error = "CASE WHEN r.outcome IN ('crashed', 'reclaimed') THEN r.error END" \
        if "error" in table_columns(conn, "task_runs") else "NULL"
    block = "CASE WHEN r.outcome = 'blocked' THEN (SELECT CASE WHEN json_valid(e.payload) THEN json_extract(e.payload, " \
            "'$.kind') END FROM task_events e WHERE e.run_id = r.id AND e.task_id = t.id AND e.kind IN ('blocked', " \
            "'block_loop_detected') ORDER BY e.id DESC LIMIT 1) END" if has_table(conn, "task_events") else "NULL"
    unreadable = "CASE WHEN r.metadata IS NULL THEN 0 WHEN json_valid(r.metadata) THEN json_type(r.metadata) <> 'object' " \
                 "ELSE 1 END"
    said = "CASE WHEN json_valid(r.metadata) THEN json_extract(r.metadata, '$.verdict') END"
    failed = f"CASE WHEN LOWER(TRIM({said})) NOT IN ('pass', 'passed') THEN json_extract(r.metadata, '$.{{}}') END"
    rows = chunked_in_query(conn, f"SELECT t.id, t.rowid, r.id, r.started_at, r.ended_at, r.outcome, {error}, CASE WHEN "
                            "r.outcome = 'crashed' THEN r.metadata END, CASE WHEN json_valid(r.metadata) THEN "
                            f"json_extract(r.metadata, '$.head_sha') END, {block}, {unreadable}, {said}, "
                            f"{failed.format('findings')}, {failed.format('disclosed_limits')} FROM tasks t LEFT JOIN "
                            f"task_runs r ON r.task_id = t.id WHERE t.{KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) "
                            "ORDER BY t.rowid, r.id", list(names))
    runs: dict[str, list[dict[str, Any]]] = {}
    seq: dict[str, int] = {}
    for row in rows:
        seq[str(row[0])] = int(row[1])
        if row[2] is not None:
            head = row[8].lower() if isinstance(row[8], str) and FULL_SHA_RE.fullmatch(row[8].lower()) else None
            values = (*row[3:8], head, row[9], row[2], bool(row[10]), *row[11:14])
            runs.setdefault(str(row[0]), []).append(dict(zip(_RUN_FIELDS, values, strict=True)))
    return runs, seq


def load_stop_events(conn: sqlite3.Connection, cards: Sequence[Mapping[str, Any]]
                     ) -> dict[str, list[tuple[str, dict[str, Any]]]]:
    """``{card id: [(kind, payload), ...]}``: the `STOP_EVENTS` of every ``blocked`` card in ``cards``, oldest first."""
    ids = sorted({str(c.get("id")) for c in cards if c.get("status") == "blocked"})
    if not ids or not has_table(conn, "task_events"):
        return {}
    kinds = ", ".join(f"'{kind}'" for kind in STOP_EVENTS)
    out: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for task_id, kind, raw in chunked_in_query(
            conn, "SELECT task_id, kind, CASE WHEN json_valid(payload) THEN payload END FROM task_events WHERE task_id "
                  f"IN ({{placeholders}}) AND kind IN ({kinds}) ORDER BY id", ids):
        payload = json.loads(raw) if raw else None
        out.setdefault(str(task_id), []).append((str(kind), payload if isinstance(payload, dict) else {}))
    return out


def start_whys(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, str]:
    if conn is None or not names or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = "
                                                 "'decisions'").fetchone() is None:
        return {}
    col = trail.workstream_column(conn, "decisions")
    rows = chunked_in_query(conn, f"SELECT {col}, why FROM decisions WHERE decision = 'start_workstream' AND {col} "
                            "IN ({placeholders}) ORDER BY ts DESC, rowid DESC", list(names))
    return {str(r[0]): r[1] for r in rows if isinstance(r[1], str)}  # newest first, so the earliest row wins

# What a chat stamps on its Cards when it has no session id of its own (a gateway routing key, a phone number) is no address.
_SESSION_ID_RE = re.compile(r"(?!\d+\Z)[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")


def load_owner_sessions(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, str]:
    """The chat session that started each workstream: the one its first Card is stamped with, archived or not. That Card is the
    one its ``start_workstream`` row names, or for a start without a row the board's first. Absent when it is not known for
    certain: starts that name chats that differ, a Card gone or without a session, a Trail that cannot be read."""
    if tconn is None and trail_db_exists(trail.trail_db_path()) or not names:
        return {}
    starts: dict[str, set[str]] = {}
    if tconn is not None and has_table(tconn, "decisions"):
        col = trail.workstream_column(tconn, "decisions")
        for name, card in chunked_in_query(tconn, f"SELECT {col}, card_id FROM decisions WHERE decision = 'start_workstream' AND {col} "
                                           "IN ({placeholders})", list(names)):
            starts.setdefault(str(name), set()).add(str(card or ""))
    column, sessions = KANBAN_WORKSTREAM_COLUMN, dict[str, dict[str, Any]]()
    if "session_id" not in table_columns(kconn, "tasks"):
        return {}
    for name, card, session in chunked_in_query(kconn, f"SELECT {column}, id, session_id FROM tasks WHERE {column} IN "
                                                "({placeholders}) ORDER BY rowid", list(names)):
        sessions.setdefault(str(name), {})[str(card)] = session
    out = {}
    for name, cards in sessions.items():
        found = {cards.get(card) for card in starts.get(name) or [next(iter(cards))]}
        if len(found) == 1 and isinstance(session := found.pop(), str) and _SESSION_ID_RE.fullmatch(session):
            out[name] = session
    return out


_RETRY_ROWS = (RETRY_LIMIT_DECISION, *MECHANICAL_VERIFY_DECISIONS)


def _retry_trail(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> Optional[dict[str, list[dict[str, Any]]]]:
    """Each workstream's `retry_limit_decision` and Mechanical Verification rows in Decision Trail append order (what
    `guard_retry_limit` reads); ``None`` when a `trail.db` exists but could not be opened (unknown, never empty)."""
    if conn is None or not has_table(conn, "decisions"):
        return None if conn is not None or trail_db_exists(trail.trail_db_path()) else {n: [] for n in names}
    col = trail.workstream_column(conn, "decisions")
    rows = enrich(conn, chunked_in_query(conn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND decision "
                                         f"IN ({', '.join('?' for _ in _RETRY_ROWS)}) ORDER BY rowid", list(names),
                                         suffix_params=_RETRY_ROWS))
    out: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
    for row in rows:
        out.setdefault(str(row.get("workstream")), []).append(row)
    return out


def _build_executions_bound(conn: sqlite3.Connection, names: Sequence[str]) -> dict[str, int]:
    """Each workstream's upper bound on the Build executions `guard_retry_limit` budgets: every worker Build Card
    (archived too) counts its raw run count, at least one (a Card without a run reserves one, `task_budgeted_runs`)."""
    col, out = KANBAN_WORKSTREAM_COLUMN, dict[str, int]()
    for row in chunked_in_query(
            conn, f"SELECT t.{col}, t.title, t.skills, COUNT(r.id) FROM tasks t LEFT JOIN task_runs r ON "
                  f"r.task_id = t.id WHERE t.{col} IN ({{placeholders}}) AND t.assignee = ? GROUP BY t.id",
            list(names), suffix_params=(WORKER_PROFILE,)):
        if classify_phase_from_card({"title": row[1], "skills": row[2]}) == "build":
            out[str(row[0])] = out.get(str(row[0]), 0) + max(1, int(row[3]))
    return out


RetryRepo = tuple[Optional[dict[str, Any]], Optional[int], Optional[str]]  # registry entry, max_retries, mode
_NO_REPO: RetryRepo = (None, None, None)


def load_retry_inputs(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
                      repos: dict[str, RetryRepo], reviewed: Sequence[str] = ()) -> dict[str, RetryInputs]:
    """The `RetryInputs` of each workstream that may serve a Retry-limit step (a recorded decision, or more Build
    executions than its ``max_retries`` by `_build_executions_bound`: no Unit can spend more) or a specialist rerun offer
    (``reviewed``): the very rows `guard_retry_limit` reads (every Card, archived too, with its body, Kanban parents and
    idempotency key; full runs; the Trail rows), in one batch over the lent connections. ``repos``: each workstream's registered Repository entry, resolved ``max_retries`` and resolved mode
    (the snapshot's, start evidence first; ``None``: unknown).
    ``sqlite3.Error`` when `kanban.db` cannot be read (the caller's 503). A `trail.db` these reads take as absent
    (`watermark.open_trail`) serves no step and no choice: unknown evidence authorizes nothing.

    shortcut: a workstream at its limit re-parses its Card headers here (the Thread Card read already cut them once);
    share that read's header memo if limit-reaching workstreams ever dominate a scope."""
    rows, bound = _retry_trail(tconn, names), _build_executions_bound(kconn, names) if names else {}
    records = read_retry_records(conn=tconn) if tconn is not None else NO_RECORDS
    for rerun in records.reruns or ():
        bound[str(rerun["workstream"])] = bound.get(str(rerun["workstream"]), 0) + 1

    def over(name: str) -> bool:
        limit = repos.get(name, _NO_REPO)[1]
        return limit is None or bound.get(name, 0) > limit

    wanted = [n for n in names if rows is not None and (bool(rows[n]) or n in reviewed or over(n))]
    if not wanted:
        return {}
    status, tasks, runs = query_workstreams_cards(Path(), workstreams=wanted, conn=kconn, include_card_fields=True)
    if status != "ok" or rows is None:
        raise sqlite3.OperationalError(f"kanban.db is {status}")
    ids = [t["id"] for mine in tasks.values() for t in mine]
    parents = load_card_parents(kconn, ids, strict=True) if ids else {}
    keys = {str(r[0]): r[1] for r in chunked_in_query(
        kconn, "SELECT id, idempotency_key FROM tasks WHERE id IN ({placeholders}) AND idempotency_key IS NOT NULL",
        ids)} if ids and "idempotency_key" in table_columns(kconn, "tasks") else {}
    out = {}
    for name in wanted:
        mine = [{**t, "parents": parents.get(str(t["id"]), [])} for t in repair_cards(tasks.get(name, []), records.merge_only)]
        out[name] = RetryInputs(
            repo=repos.get(name, _NO_REPO)[0], max_retries=repos.get(name, _NO_REPO)[1], tasks=mine,
            linked=mine if tconn is None else without_replaced_attempts(mine, conn=tconn),
            runs={str(t["id"]): runs.get(t["id"], []) for t in mine},
            keys={str(t["id"]): keys[str(t["id"])] for t in mine if str(t["id"]) in keys},
            decisions=[r for r in rows[name] if r["decision"] == RETRY_LIMIT_DECISION],
            receipts=[r for r in rows[name] if r["decision"] != RETRY_LIMIT_DECISION],
            mode=repos.get(name, _NO_REPO)[2], records=records)
    return out
