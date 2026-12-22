"""The once-only keys of the Decision Trail's Retry-limit rows: the owner's decision on an assessment Card
(`orchestrator.retry_limit._not_yet_decided`) and the completion of one of its runs
(`orchestrator.assessment_completion`). Each such row also takes a claim in the append-only `decision_idempotency`, in its
own transaction: the claim outlives the row, so a lost row reads as lost (`assessment_rows`), never as absent."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional

from ..foundation.vocabulary import ANSWER_CLAIM, CLAIM, COMPLETE_ASSESSMENT, COMPLETION_CLAIM, REPORT_ASSESSMENT
from .store import (
    enrich, facade, now_iso, query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, with_retry,
    workstream_column,
)

Mine = Callable[[Mapping[str, Any]], bool]


def completion_recorded_id(conn: sqlite3.Connection, decision: str, card_id: str, run_id: int) -> Optional[str]:
    """The id of the first ``decision`` row of Card ``card_id`` that names its run ``run_id``, read on ``conn``, else
    ``None``: a run completes once, so what was recorded for it first is never replaced."""
    rows = conn.execute("SELECT * FROM decisions WHERE decision = ? AND card_id = ? ORDER BY rowid", (decision, card_id))
    stated = ((str(r["id"]), r["evidence"]) for r in map(row_to_dict, rows.fetchall()))
    return next((i for i, e in stated if isinstance(e, Mapping) and e.get("assessment_run_id") == run_id), None)


# --- Claims that outlive their rows ---


def _key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _answer_key(card_id: str) -> str:
    return f"retry_limit_decision:{card_id}"


def _taken(conn: sqlite3.Connection, key: str) -> Optional[str]:
    """The id of the row claim ``key`` was taken for, else ``None``."""
    row = conn.execute("SELECT decision_id FROM decision_idempotency WHERE key_hash = ?", (_key_hash(key),)).fetchone()
    return None if row is None else str(row[0])


def _take(conn: sqlite3.Connection, key: str, row_id: str) -> None:
    """Take claim ``key`` for the row ``row_id`` this transaction appends next (that it exists is checked at commit)."""
    conn.execute("PRAGMA defer_foreign_keys = ON")
    conn.execute("INSERT INTO decision_idempotency(key_hash, request_hash, decision_id, created_at) VALUES (?, ?, ?, ?)",
                 (_key_hash(key), _key_hash(row_id), row_id, now_iso()))


def _completion_claims(conn: sqlite3.Connection, card_id: str) -> list[str]:
    """The row ids of every completion recorded for Card ``card_id``, oldest first: one numbered claim each."""
    out: list[str] = []
    while (row_id := _taken(conn, f"{COMPLETE_ASSESSMENT}:{card_id}:#{len(out) + 1}")) is not None:
        out.append(row_id)
    return out


def claim_answer(conn: sqlite3.Connection, card_id: str, row_id: str) -> None:
    """Claim assessment Card ``card_id``'s one answer for the row ``row_id`` appended next in this transaction."""
    _take(conn, _answer_key(card_id), row_id)


def claim_completion(conn: sqlite3.Connection, card_id: str, row_id: str) -> None:
    """Claim the next completion of assessment Card ``card_id`` for the row ``row_id`` appended next."""
    _take(conn, f"{COMPLETE_ASSESSMENT}:{card_id}:#{len(_completion_claims(conn, card_id)) + 1}", row_id)


def reported_result(conn: sqlite3.Connection, card_id: str, run_id: int) -> Optional[str]:
    """The result digest the worker of run ``run_id`` last reported for Card ``card_id`` before it completed, else
    ``None``."""
    rows = [row_to_dict(r)["evidence"] for r in conn.execute(
        "SELECT * FROM decisions WHERE decision = ? AND card_id = ? ORDER BY rowid", (REPORT_ASSESSMENT, card_id))]
    mine = [e.get("result_sha256") for e in rows if isinstance(e, Mapping) and e.get("assessment_run_id") == run_id]
    return mine[-1] if mine else None


def assessment_rows_on(conn: sqlite3.Connection, card_ids: Collection[str]) -> list[dict[str, Any]]:
    """What the Trail holds on the completions and answers of assessment Cards ``card_ids``, read on ``conn``: their
    report and completion rows in append order, whatever Workstream such a row states now, then one `CLAIM` pseudo-row
    per claim they took."""
    ids = sorted(set(card_ids))
    if not ids:
        return []
    rows = enrich(conn, conn.execute(
        "SELECT * FROM decisions WHERE decision IN (?, ?) AND card_id IN (SELECT value FROM json_each(?)) ORDER BY rowid",
        (REPORT_ASSESSMENT, COMPLETE_ASSESSMENT, json.dumps(ids))).fetchall())
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decision_idempotency'").fetchone() is None:
        return rows  # a store from before claims
    found = [(cid, COMPLETION_CLAIM, row_id) for cid in ids for row_id in _completion_claims(conn, cid)]
    found += [(cid, ANSWER_CLAIM, row_id) for cid in ids if (row_id := _taken(conn, _answer_key(cid))) is not None]
    return rows + [{"decision": CLAIM, "card_id": cid, "evidence": {"kind": kind, "decision_id": row_id}}
                   for cid, kind, row_id in found]


def assessment_rows(card_ids: Collection[str], *, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`assessment_rows_on` the Decision Trail, read-only (``[]`` without a store)."""
    path = resolve_db_path(db_path)
    if not card_ids or not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return assessment_rows_on(conn, card_ids)


# --- The owner's decision ---


def retry_decided_id(conn: sqlite3.Connection, card_id: str, mine: Mine) -> Optional[str]:
    """The id of the first ``retry_limit_decision`` row that mentions assessment Card ``card_id``, in its column or its
    evidence, and that ``mine`` accepts (an answer to that Card for this Repository, Workstream and Unit: the once-only
    key; a foreign row never takes the answer) read on ``conn``, else the row its claim was taken for, though that row is
    gone or damaged; ``None`` without either."""
    rows = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM decisions WHERE decision = 'retry_limit_decision' AND (card_id = ? OR instr(evidence_json, "
        "json_quote(?))) ORDER BY rowid", (card_id, card_id))]
    return next((str(r["id"]) for r in rows if mine(r)), None) or _taken(conn, _answer_key(card_id))


def retry_decisions_on(conn: sqlite3.Connection, workstreams: Collection[str], card_ids: Collection[str]
                       ) -> list[dict[str, Any]]:
    """Every ``retry_limit_decision`` row of ``workstreams`` or that mentions one of their assessment Cards ``card_ids`` (in
    its column or its evidence, as `retry_decided_id` matches it), read on ``conn`` in append order."""
    col = workstream_column(conn, "decisions")
    return enrich(conn, conn.execute(
        f"SELECT * FROM decisions WHERE decision = 'retry_limit_decision' AND ({col} IN (SELECT value FROM json_each(?1)) "
        "OR EXISTS (SELECT 1 FROM json_each(?2) c WHERE decisions.card_id = c.value OR instr(decisions.evidence_json, "
        "json_quote(c.value)))) ORDER BY rowid",
        (json.dumps(sorted(workstreams)), json.dumps(sorted(card_ids)))).fetchall())


def query_retry_decisions(workstream: str, card_ids: Collection[str], *, db_path: Optional[Path] = None
                          ) -> list[dict[str, Any]]:
    """`retry_decisions_on` the Decision Trail for one ``workstream``, read-only: the rows the locked once-only check
    sees too."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return retry_decisions_on(conn, [workstream], card_ids)


def retry_decided_locked(card_id: str, mine: Mine, *, db_path: Optional[Path] = None) -> Optional[str]:
    """`retry_decided_id` read under the `trail.db` write lock: ``BEGIN IMMEDIATE`` waits out (busy timeout,
    `with_retry`) an append in flight, so a concurrent decision is seen once committed. Writes nothing; a missing,
    unreadable or corrupt store raises (`TrailUnavailable`, ``OSError``, ``sqlite3.Error``)."""
    def read() -> Optional[str]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                return retry_decided_id(conn, card_id, mine)
            finally:
                conn.rollback()
    return with_retry(read)
