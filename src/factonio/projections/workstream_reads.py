"""Thin `mode=ro` reads of the `/v2` workstream projection (`workstreams._project_batch`), each one batched query on
the request's lent connection inside its read snapshot: every card's board order and kanban runs, each
workstream's ``start_workstream`` reason and the Retry-limit inputs (`load_retry_inputs`).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, chunked_in_query, query_workstreams_cards, table_columns,
)
from ..foundation.validators import FULL_SHA_RE
from ..foundation.vocabulary import (
    ASSESS_PHASE, CLAIM, COMPLETE_ASSESSMENT, MECHANICAL_VERIFY_DECISIONS, REPORT_ASSESSMENT, WORKER_PROFILE,
)
from ..metrics.card_scope import build_parents
from ..metrics.cards import load_card_parents
from ..metrics.scenario_names import restricted_scenario_names
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.recurrence import SPAWN_BUILD
from ..verification.retry_assessment import RETRY_LIMIT_DECISION, SPAWN_ASSESSMENT
from ..verification.rounds import SPAWN_VERIFY
from .retry_limit import RetryInputs
from .watermark import enrich, has_table, trail_db_exists

_RUN_FIELDS = ("started_at", "ended_at", "outcome", "error", "metadata", "head_sha")


def load_runs(conn: sqlite3.Connection, names: Sequence[str]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, int]]:
    """``(runs, seq)``: each card's runs oldest first (times, outcome, the full head its metadata recorded and only the
    budget evidence `run_spends_retry` reads: the error of a crashed or reclaimed run, a crashed run's metadata) and
    its board insertion order (``tasks`` rowid: the same-second tie-break of `rounds.card_age_key`); never served."""
    error = "CASE WHEN r.outcome IN ('crashed', 'reclaimed') THEN r.error END" \
        if "error" in table_columns(conn, "task_runs") else "NULL"
    rows = chunked_in_query(conn, f"SELECT t.id, t.rowid, r.id, r.started_at, r.ended_at, r.outcome, {error}, CASE WHEN "
                            "r.outcome = 'crashed' THEN r.metadata END, CASE WHEN json_valid(r.metadata) THEN "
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



_HEADER_CHARS = 8192
_RETRY_ROWS = (SPAWN_ASSESSMENT, *MECHANICAL_VERIFY_DECISIONS)


def _retry_trail(conn: Optional[sqlite3.Connection], names: Sequence[str], assessed: Mapping[str, str]
                 ) -> Optional[dict[str, list[dict[str, Any]]]]:
    """Each workstream's `retry_limit_decision`, assessment spawn and completion and Mechanical Verification rows, and the
    spawn of each Build charged to a decision or (once it had an assessment) of every Build and Verify round, in Decision Trail append order (what `guard_retry_limit` reads: also a decision on one
    of the ``assessed`` Cards, Card id -> workstream, that states another workstream); ``None`` when a `trail.db` exists
    but could not be opened (unknown, never empty)."""
    if conn is None or not has_table(conn, "decisions"):
        return None if conn is not None or trail_db_exists(trail.trail_db_path()) else {n: [] for n in names}
    col = trail.workstream_column(conn, "decisions")
    found = chunked_in_query(conn, f"SELECT *, rowid AS position FROM decisions WHERE {col} IN ({{placeholders}}) AND "
                             f"(decision IN ({', '.join('?' for _ in _RETRY_ROWS)}) OR decision IN (?, ?) AND "
                             f"(instr(evidence_json, '\"retry_decision_id\"') OR {col} IN (SELECT {col} FROM decisions "
                             "WHERE decision = ?))) ORDER BY rowid", list(names),
                             suffix_params=(*_RETRY_ROWS, SPAWN_BUILD, SPAWN_VERIFY, SPAWN_ASSESSMENT))
    out: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
    for row in enrich(conn, found):
        out.setdefault(str(row.get("workstream")), []).append(row)
    cards = {**{str(r.get("card_id")): n for n, mine in out.items() for r in mine if r["decision"] == SPAWN_ASSESSMENT}, **assessed}
    for row in trail.assessment_rows_on(conn, cards):
        out[cards[str(row["card_id"])]].append(row)
    for row in trail.retry_decisions_on(conn, names, cards):
        text = json.dumps(row.get("evidence"))
        named = {ws for cid, ws in cards.items() if cid == row.get("card_id") or json.dumps(cid) in text}
        for ws in {str(row.get("workstream")), *named} & set(out):
            out[ws].append(row)
    return out


def assessment_proofs(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection], names: Sequence[str]
                      ) -> dict[str, str]:
    """``{workstream: digest}`` for each of ``names`` with an assessment Card: of every stored value its owner's choices
    and grants rest on (Cards, links, runs, Trail rows, restricted names) until a Build of its Unit follows a finished
    one, else ``""``. Part of the view's memo version: a value changed in place, which raises no event or row maximum, must
    not leave an old choice enabled."""
    if kconn is None or not names:
        return {}
    ws = f"t.{KANBAN_WORKSTREAM_COLUMN}"
    cards = chunked_in_query(
        kconn, f"SELECT {ws}, t.rowid, t.id, t.status, substr(t.body, 1, {_HEADER_CHARS}), instr(t.skills, 'factonio:assess') "
               f"FROM tasks t WHERE {ws} IN ({{placeholders}}) AND (instr(t.skills, 'factonio:assess') OR "
               "instr(t.skills, 'factonio:build'))", list(names))
    assessed = {str(r[2]): str(r[0]) for r in cards if r[5]}
    built = dict[tuple[str, Optional[str]], int]()
    for r in cards:
        if not r[5] and str(r[0]) in assessed.values():
            key = str(r[0]), parse_unit_slug(r[4])
            built[key] = max(built.get(key, 0), int(r[1]))
    asking = sorted({str(r[0]) for r in cards if r[5] and r[3] == "done"
                     and built.get((str(r[0]), parse_unit_slug(r[4])), 0) < int(r[1])})
    if not asking:
        return dict.fromkeys(assessed.values(), "")
    digests, ids = {n: hashlib.sha256() for n in asking}, {n: set[str]() for n in asking}
    for sql in (f"SELECT {ws}, t.id, t.rowid, t.title, t.body, t.status, t.skills, t.idempotency_key FROM tasks t WHERE {ws} "
                "IN ({placeholders}) ORDER BY t.rowid",
                f"SELECT {ws}, r.task_id, r.id, r.profile, r.status, r.outcome, r.metadata FROM tasks t JOIN task_runs r ON "
                f"r.task_id = t.id WHERE {ws} IN ({{placeholders}}) ORDER BY r.id"):
        for row in chunked_in_query(kconn, sql, asking):
            digests[str(row[0])].update(repr(tuple(row)).encode("utf-8", "replace"))
            ids[str(row[0])].add(str(row[1]))
    links = load_card_parents(kconn, sorted(set().union(*ids.values())), strict=True)
    rows = _retry_trail(tconn, asking, {c: n for c, n in assessed.items() if n in digests}) or {}
    for n in asking:
        digests[n].update(repr((sorted((c, found) for c, found in links.items() if c in ids[n]), rows.get(n), restricted_scenario_names(n))).encode("utf-8", "replace"))
    return {n: digests[n].hexdigest() if n in digests else "" for n in assessed.values()}


def _build_executions_bound(conn: sqlite3.Connection, names: Sequence[str]) -> tuple[dict[str, int], dict[str, str]]:
    """Each workstream's upper bound on the Build executions `guard_retry_limit` budgets: every worker Build Card
    (archived too) counts its raw run count, at least one (a Card without a run reserves one, `task_budgeted_runs`);
    and the workstream of each assessment Card (a repeated defect spawns one before the limit)."""
    col, out, assessed = KANBAN_WORKSTREAM_COLUMN, dict[str, int](), dict[str, str]()
    for row in chunked_in_query(
            conn, f"SELECT t.{col}, t.title, t.skills, COUNT(r.id), t.id FROM tasks t LEFT JOIN task_runs r ON "
                  f"r.task_id = t.id WHERE t.{col} IN ({{placeholders}}) AND t.assignee = ? GROUP BY t.id",
            list(names), suffix_params=(WORKER_PROFILE,)):
        phase = classify_phase_from_card({"title": row[1], "skills": row[2]})
        if phase == "build":
            out[str(row[0])] = out.get(str(row[0]), 0) + max(1, int(row[3]))
        elif phase == ASSESS_PHASE:
            assessed[str(row[4])] = str(row[0])
    return out, assessed


RetryRepo = tuple[Optional[dict[str, Any]], Optional[int], Optional[str]]  # registry entry, max_retries, mode
_NO_REPO: RetryRepo = (None, None, None)


def load_retry_inputs(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
                      repos: dict[str, RetryRepo]) -> dict[str, RetryInputs]:
    """The `RetryInputs` of each workstream that may serve a Retry-limit step (a recorded decision, an assessment Card,
    or more Build executions than its ``max_retries`` by `_build_executions_bound`: no Unit can spend more): the very
    rows
    `guard_retry_limit` reads (every Card, archived too,
    with its body, Kanban parents and idempotency key; full runs; the Trail rows), in one batch over the lent
    connections. ``repos``: each workstream's registered Repository entry, resolved ``max_retries`` and resolved mode
    (the snapshot's, start evidence first; ``None``: unknown).
    ``sqlite3.Error`` when `kanban.db` cannot be read (the caller's 503). A `trail.db` these reads take as absent
    (`watermark.open_trail`) serves no step and no choice: unknown evidence authorizes nothing.

    shortcut: a workstream at its limit re-parses its Card headers here (the Thread Card read already cut them once);
    share that read's header memo if limit-reaching workstreams ever dominate a scope."""
    bound, assessed = _build_executions_bound(kconn, names) if names else ({}, {})
    rows = _retry_trail(tconn, names, assessed)

    def over(name: str) -> bool:
        limit = repos.get(name, _NO_REPO)[1]
        return limit is None or bound.get(name, 0) > limit or name in assessed.values()

    wanted = [n for n in names if rows is not None and (bool(rows[n]) or over(n))]
    if not wanted:
        return {}
    status, tasks, runs = query_workstreams_cards(Path(), workstreams=wanted, conn=kconn, include_card_fields=True)
    if status != "ok" or rows is None:
        raise sqlite3.OperationalError(f"kanban.db is {status}")
    ids = [t["id"] for mine in tasks.values() for t in mine]
    parents = load_card_parents(kconn, ids, strict=True) if ids else {}
    builds = build_parents(kconn, [t for mine in tasks.values() for t in mine], parents)
    keys = {str(r[0]): r[1] for r in chunked_in_query(
        kconn, "SELECT id, idempotency_key FROM tasks WHERE id IN ({placeholders}) AND idempotency_key IS NOT NULL",
        ids)} if ids and "idempotency_key" in table_columns(kconn, "tasks") else {}
    out = {}
    for name in wanted:
        mine = [{**t, "parents": parents.get(str(t["id"]), []), "build_parents": [], **builds.get(str(t["id"]), {})}
                for t in tasks.get(name, [])]
        out[name] = RetryInputs(
            repo=repos.get(name, _NO_REPO)[0], max_retries=repos.get(name, _NO_REPO)[1], tasks=mine,
            runs={str(t["id"]): runs.get(t["id"], []) for t in mine},
            keys={str(t["id"]): keys[str(t["id"])] for t in mine if str(t["id"]) in keys},
            decisions=[r for r in rows[name] if r["decision"] == RETRY_LIMIT_DECISION],
            receipts=[r for r in rows[name] if r["decision"] in MECHANICAL_VERIFY_DECISIONS],
            spawns=[r for r in rows[name] if r["decision"] in (SPAWN_ASSESSMENT, SPAWN_BUILD, SPAWN_VERIFY, *MECHANICAL_VERIFY_DECISIONS, REPORT_ASSESSMENT, COMPLETE_ASSESSMENT, CLAIM)],
            mode=repos.get(name, _NO_REPO)[2], restricted=restricted_scenario_names(name))
    return out
