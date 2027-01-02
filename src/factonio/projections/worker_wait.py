"""Read the same worker stop for the owner, the decision and the guarded board write."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from typing import Any

from .. import ledger
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT, board_file, board_id, continues_from, open_board_ro, read_snapshot,
)
from ..foundation.vocabulary import StateUnknown
from ..ledger.questions import Question
from ..trail.history import stream_rows
from ..verification.panel_parts.stamps import parse_json_list
from .guarded_resume import SavedWait, WorkerWait, board_refusal, trail_refusal
from .interventions import BOUND_DECISIONS, validate_request

_TASK_SQL = (f"SELECT id, {WORKSTREAM_SELECT}, assignee, status, skills, block_kind, block_recurrences, "
             "scheduled_until, claim_lock, claim_expires, worker_pid, current_run_id FROM tasks WHERE id = ?")
_RUNS_SQL = "SELECT id, profile, status, outcome, ended_at FROM task_runs WHERE task_id = ? ORDER BY id"
_EVENTS_SQL = "SELECT id, kind, run_id, payload FROM task_events WHERE task_id = ? ORDER BY id"


def _event(row: sqlite3.Row) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload"]) if row["payload"] is not None else None
    except (TypeError, ValueError, RecursionError):
        payload = "unreadable"  # no payload rule accepts a string
    return {**dict(row), "payload": payload}


def worker_wait(conn: sqlite3.Connection, stream: str, f: dict[str, Any]) -> WorkerWait:
    path = board_file(conn)
    if not path:
        raise StateUnknown("Cannot identify the board. Check the Card in Kanban.", stream)
    return WorkerWait(path, json.dumps(f["board_mark"]), os.lstat(path).st_dev, stream, f["card_id"], f["block"],
                      f["run_id"], f["request_id"], f["terms"], recurrences=f.get("recurrences", 1))


def board_facts(conn: sqlite3.Connection, wait: WorkerWait) -> dict[str, Any]:
    card = (wait.card_id,)
    task = conn.execute(_TASK_SQL, card).fetchone()
    comment = None
    if isinstance(wait, SavedWait):
        comment = conn.execute("SELECT id, task_id FROM task_comments WHERE id = ?", (wait.comment_id,)).fetchone()
    return {"task": dict(task) if task else None, "skills": parse_json_list(task["skills"]) if task else [],
            "events": [_event(r) for r in conn.execute(_EVENTS_SQL, card).fetchall()],
            "runs": [dict(r) for r in conn.execute(_RUNS_SQL, card).fetchall()],
            "comment": dict(comment) if comment else None}


def terms_digest(history: list[ledger.Event], request_id: str) -> str:
    """Bind the immutable original mark and the request to this installation's current key."""
    from ..config.config.settings import private_digest

    event = next((e for e in history if e.id == request_id), None)
    if event is None:
        return ""
    if "request_mark" not in event.data:
        # The old question pinned the validated request itself, with JSON's default separators.
        request, _ = validate_request(event.data.get("evidence"))
        return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest() if request else ""
    if not ledger.events.valid_mark(event.data["request_mark"]):
        return ""
    return private_digest([event.id, event.data["request_mark"]])


def history_refusal(history: list[ledger.Event], wait: WorkerWait) -> str | None:
    requests = [r for r in stream_rows(history) if r["type"] == "observation.recorded"
                and r["card_id"] == wait.card_id and r["decision"] in BOUND_DECISIONS]
    stamp = hashlib.sha256(os.fsencode(wait.board)).hexdigest()
    boards = [e.data.get("board") for e in history if e.type == "request.accepted"]
    return trail_refusal(wait, {
        "boards": [{"decision": "request.accepted", "evidence": {"board": wait.board if board == stamp else None}}
                   for board in boards],
        "requests": requests, "terms": terms_digest(history, wait.request_id)})


def proven(conn: sqlite3.Connection, history: list[ledger.Event], stream: str, f: dict[str, Any]) -> bool:
    if f["board"] != board_id() or not continues_from(conn, f["board_mark"]):
        return False
    wait = worker_wait(conn, stream, f)
    board = board_facts(conn, wait)
    return board_refusal(wait, board) is None and history_refusal(history, wait) is None


def waiting(request: ledger.Event, history: list[ledger.Event]) -> str:
    """The same pending receipt for Inbox, chat and terminal."""
    from ..foundation.store_kanban import WorkstreamOnOtherBoard, gate_state

    try:
        with open_board_ro() as conn:
            if gate_state(conn, request.stream) is not None:
                return "The Card is waiting. Resume the paused Workstream to let it continue."
    except WorkstreamOnOtherBoard as exc:
        return f"The Card is waiting on board {exc.recorded}. It continues when Hermes uses that board."
    except (StateUnknown, sqlite3.Error, OSError):
        return "Factonio cannot check the pause yet. It will try again automatically."
    progress: dict[str, Any] = next((e.data["progress"] for e in reversed(history) if e.cause == request.id
                     and e.type == "observation.recorded" and e.data["kind"] == "waiting"), {})
    return str(progress.get("error") or "The Card is waiting. Factonio will try again automatically.")


def still_asked(q: Question) -> bool:
    """Never offer an old worker question while the dispatcher catches up. ``StateUnknown`` when the board cannot be read: that is
    not the same as no question."""
    stream = q.asked.stream
    if q.asked.data["kind"] != "worker_question":
        return True
    try:
        with open_board_ro() as conn, read_snapshot(conn):
            return proven(conn, ledger.read(stream), stream, q.asked.data["facts"])
    except (sqlite3.Error, OSError) as exc:
        raise StateUnknown("Cannot read the board, so it is not known whether a worker waits for your answer. Try again.", stream) from exc
    except (ValueError, KeyError, TypeError):
        return False


def current_question(q: Question) -> bool:
    """For a button: what cannot be checked gets none."""
    try:
        return still_asked(q)
    except StateUnknown:
        return False
