"""The first action each recorded Retry-limit decision still owes (Config & Storage).

`enroll_on` adds one ``retry_continuations`` row inside the transaction that appends the owner's ``retry_limit_decision``,
so neither exists without the other. The row is a schedule, never authority: its pins (the evidence the owner decided on)
are immutable and only ``outcome``, ``attempts``, ``due_at`` and ``admitted`` move. `due_now` is the idle read, one indexed lookup.
`claim` leases one due row, so an interrupted drain is retried when the lease ends. `settle` records a changed outcome as
one reserved ``retry_continuation`` row on the assessment Card together with the next check; an unchanged one only moves
the schedule. Either happens only while the row is still as its check read or leased it, so a check that outlived its
lease never undoes what a later one settled. `record_admission` keeps what the last check of a first action observed, written
before its Card commits: a Card it does not name was never admitted, and one it names may still have been rolled back. Decisions recorded before this table existed have no row and are never backfilled.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple, Optional, TypeVar

from .store import decode_evidence, facade, query_trail_ro, resolve_db_path, trail_db_exists, with_retry

CONTINUATION_DECISION = "retry_continuation"
_T = TypeVar("_T")


class Continuation(NamedTuple):
    """One scheduled row and its decision's recording time. ``due_at`` is ``None`` once settled, for a claimed row its
    lease."""

    decision_id: str
    pins: dict[str, Any]
    outcome: str
    attempts: int
    due_at: Optional[float]
    recorded_at: str
    assessment_card_id: str
    admitted: Optional[dict[str, Any]] = None


class _Overtaken(Exception):
    """Another drain claimed or settled the row since it was read."""


_SELECT = ("SELECT c.decision_id, c.pins_json, c.outcome, c.attempts, c.due_at, d.ts, d.card_id, c.admitted_json "
           "FROM retry_continuations c JOIN decisions d ON d.id = c.decision_id WHERE ")


def enroll_on(conn: sqlite3.Connection, decision_id: str, board: str, pins: Mapping[str, Any], due_at: float) -> None:
    """Schedule the first action of the decision being appended on ``conn`` as ``decision_id``."""
    conn.execute("INSERT INTO retry_continuations(decision_id, board, pins_json, due_at) VALUES (?, ?, ?, ?)",
                 (decision_id, board, json.dumps(dict(pins), sort_keys=True), due_at))


def _continuation(row: Any) -> Continuation:
    return Continuation(str(row[0]), decode_evidence(row[1]), str(row[2]), int(row[3]), row[4], str(row[5]), str(row[6]),
                        None if row[7] is None else decode_evidence(row[7]))


def _on(conn: sqlite3.Connection, query: Callable[[sqlite3.Connection], _T], empty: _T) -> _T:
    try:
        return query(conn)
    except sqlite3.OperationalError as exc:
        if str(exc).startswith("no such table: retry_continuations"):
            return empty
        raise


def _read(query: Callable[[sqlite3.Connection], _T], empty: _T, db_path: Optional[Path]) -> _T:
    """``query`` on the read-only Trail; ``empty`` without a store or in one older than the table."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return empty
    with closing(query_trail_ro(path)) as conn:
        return _on(conn, query, empty)


def retry_continuation(decision_id: str, *, db_path: Optional[Path] = None) -> Optional[Continuation]:
    """The row of ``decision_id``, ``None`` for a decision recorded without one; read errors propagate."""
    found = _read(lambda conn: conn.execute(_SELECT + "c.decision_id = ?", (decision_id,)).fetchone(), None, db_path)
    return None if found is None else _continuation(found)


def recorded_pins(decision_ids: Sequence[str], *, conn: Optional[sqlite3.Connection] = None) -> dict[str, dict[str, Any]]:
    """``{decision id: the evidence it was recorded on}`` of those with a row, read on ``conn`` when lent."""
    def query(on: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        return {str(r[0]): decode_evidence(r[1]) for r in on.execute(
            "SELECT decision_id, pins_json FROM retry_continuations WHERE decision_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(decision_ids)),))}
    if not decision_ids:
        return {}
    return _read(query, {}, None) if conn is None else _on(conn, query, {})


def with_current_checks(rows: Sequence[Mapping[str, Any]], *, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Trail ``rows`` with the ``current_check`` of each observed decision: what its schedule holds now. A row keeps the
    ``next_check_at`` of its own time, and an unchanged outcome adds no row."""
    ids = {str(r["evidence"].get("decision_id")) for r in rows if r.get("decision") == CONTINUATION_DECISION}
    now = {i: item for i in ids if (item := retry_continuation(i, db_path=db_path)) is not None}
    return [dict(r) if r.get("decision") != CONTINUATION_DECISION or (item := now.get(str(r["evidence"].get("decision_id")))) is None
            else {**r, "current_check": {"outcome": item.outcome, "attempts": item.attempts, "next_check_at": item.due_at}}
            for r in rows]


def due_now(board: str, now: float, *, db_path: Optional[Path] = None) -> bool:
    """Does ``board`` owe a check at ``now``? One indexed lookup, whatever the history holds; it writes nothing."""
    return _read(lambda conn: conn.execute("SELECT 1 FROM retry_continuations WHERE board = ? AND due_at <= ? LIMIT 1",
                                           (board, now)).fetchone(), None, db_path) is not None


def _write(step: Callable[[sqlite3.Connection], _T], db_path: Optional[Path]) -> _T:
    def run() -> _T:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                out = step(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return out
    return with_retry(run)


def claim(board: str, now: float, lease_s: float, *, db_path: Optional[Path] = None) -> Optional[Continuation]:
    """The longest-due row of ``board``, hidden from other drains until ``now + lease_s``; ``None`` when nothing is due."""
    def step(conn: sqlite3.Connection) -> Optional[Continuation]:
        row = conn.execute(_SELECT + "c.board = ? AND c.due_at <= ? ORDER BY c.due_at, c.rowid LIMIT 1",
                           (board, now)).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE retry_continuations SET due_at = ? WHERE decision_id = ?", (now + lease_s, str(row[0])))
        return _continuation(row)._replace(due_at=now + lease_s)
    return _write(step, db_path)


def newest_row(workstream: str, *, db_path: Optional[Path] = None) -> Optional[int]:
    """The position of the Workstream's newest Trail row: a later one means that something was recorded since."""
    found = _read(lambda conn: conn.execute("SELECT MAX(rowid) FROM decisions WHERE workstream = ?", (workstream,)).fetchone(),
                  None, db_path)
    return None if found is None else found[0]


def record_admission(decision_id: str, admitted: Mapping[str, Any], workstream: str, newest: Optional[int],
                     claimed: Optional[Continuation] = None, db_path: Optional[Path] = None) -> None:
    """Keep what the last check before the first action's Card commits observed; ``ValueError``, writing nothing, when the
    Workstream has a later row than ``newest`` or an automatic start no longer holds the row as it ``claimed`` it. One by hand
    makes a settled row due again, so that a check observes its Card."""
    held, values = ("", ()) if claimed is None else (
        " AND outcome = ? AND attempts = ? AND due_at = ?", (claimed.outcome, claimed.attempts, claimed.due_at))
    kept = _write(lambda conn: conn.execute(
        "UPDATE retry_continuations SET admitted_json = ?, due_at = COALESCE(due_at, ?) WHERE decision_id = ? AND "
        "(SELECT MAX(rowid) FROM decisions WHERE workstream = ?) IS ?" + held,
        (json.dumps(dict(admitted), sort_keys=True), time.time(), decision_id, workstream, newest, *values)).rowcount, db_path)
    if kept != 1:
        raise ValueError("something was recorded or another check took over meanwhile; nothing was created. Ask again")


def _reschedule(conn: sqlite3.Connection, item: Continuation, outcome: str, attempts: int,
                due_at: Optional[float]) -> bool:
    """Move the row on from exactly the state ``item`` holds; ``False``, writing nothing, when it is in another one."""
    return conn.execute("UPDATE retry_continuations SET outcome = ?, attempts = ?, due_at = ? WHERE decision_id = ? "
                        "AND outcome = ? AND attempts = ? AND due_at = ?",
                        (outcome, attempts, due_at, item.decision_id, item.outcome, item.attempts, item.due_at)).rowcount == 1


def _open_escalation(item: Continuation, db_path: Optional[Path]) -> Optional[str]:
    """The newest unsuperseded escalation of the decision; `_reschedule` refuses the row when another drain added one since."""
    found: list[Any] = _read(lambda conn: conn.execute(
        "SELECT d.id, d.evidence_json FROM decisions d WHERE d.decision = ? AND d.card_id = ? AND d.result = 'escalated' AND "
        "NOT EXISTS (SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) ORDER BY d.rowid DESC",
        (CONTINUATION_DECISION, item.assessment_card_id)).fetchall(), [], db_path)
    return next((str(r[0]) for r in found if decode_evidence(r[1]).get("decision_id") == item.decision_id), None)


def settle(item: Continuation, outcome: str, *, attempts: int, due_at: Optional[float], row: Mapping[str, Any],
           replaces_escalation: bool = False, db_path: Optional[Path] = None) -> bool:
    """Record ``outcome`` (its identity: disposition, reason and Card) with the next check, and ``row`` (`log_decision`
    fields) once per change of it; ``False`` without a new row: it was already recorded, which only moves the schedule, or
    another drain moved on from ``item`` meanwhile, which keeps what that one recorded.
    ``replaces_escalation``: a new row supersedes the decision's open escalation, and only that one."""
    def existing(conn: sqlite3.Connection) -> None:
        if not _reschedule(conn, item, outcome, attempts, due_at):
            raise _Overtaken

    if outcome == item.outcome:
        _write(lambda conn: _reschedule(conn, item, outcome, attempts, due_at), db_path)
        return False
    try:
        facade().log_decision_once(
            CONTINUATION_DECISION, existing=existing, actor="factonio", db_path=db_path,
            supersedes_id=_open_escalation(item, db_path) if replaces_escalation else None, **row)
    except _Overtaken:
        return False
    return True
