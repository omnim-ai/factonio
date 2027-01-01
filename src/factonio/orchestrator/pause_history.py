"""Read the ledger's holds and resolve the board each hold belongs to."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from .. import ledger
from ..foundation.store_kanban import resolve_kanban_db_path
from ..foundation.vocabulary import RESUME_WORKSTREAM_DECISION, WORKSTREAM_PAUSE_DECISIONS
from ..ledger.moves import moves
from ..verification.pause import forge_operations, forge_window_start


def forge_rows(workstream: str, active_pause: str | None) -> list[dict[str, Any]]:
    """Writes already sent since the last finished resume: what a pause cannot recall."""
    from ..ledger.publications import publications

    resumes = [row for row in pauses([workstream]) if row["decision"] == RESUME_WORKSTREAM_DECISION]
    since = forge_window_start(resumes, active_pause)
    rows = moves([ledger.read(workstream)])
    from ..ledger.landings import landings
    rows.extend(r for r in [*publications(complete=True), *landings()] if r["workstream"] == workstream)
    return forge_operations(rows, since)


def board_stamp(path: str) -> str:
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def pauses(names: list[str]) -> list[dict[str, Any]]:
    """Resolve board slugs locally; a relocated board never acquires an old hold."""
    result = []
    for event in ledger.commands(WORKSTREAM_PAUSE_DECISIONS, names):
        released = event.data["kind"] == RESUME_WORKSTREAM_DECISION and any(
            action.cause == event.id and end and end.data["outcome"] == "done"
            for action, end in ledger.attempts(ledger.read(event.stream), "release_hold"))
        data = event.data
        board = os.path.realpath(resolve_kanban_db_path(data.get("board_name")))
        if board_stamp(board) != data.get("board_stamp"):
            raise ledger.LedgerUnavailable("Cannot identify the board that holds this pause. Please try again.")
        result.append({"id": event.id, "ts": event.at, "workstream": event.stream, "actor": event.actor,
                       "decision": data["kind"], "why": data["note"], "result": ("resumed" if released else "resuming") if data["kind"] == "resume" else data["result"],
                       "evidence": {**data["evidence"], "board": board}})
    return result


def latest(workstream: str) -> dict[str, Any] | None:
    return next(iter(pauses([workstream])), None)


def decision_row(decision_id: str, workstream: str) -> dict[str, Any] | None:
    return next((row for row in pauses([workstream]) if row["id"] == decision_id), None)
