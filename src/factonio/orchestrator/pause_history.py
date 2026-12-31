"""Read the ledger's holds and resolve the board each hold belongs to."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from .. import ledger
from ..foundation.store_kanban import resolve_kanban_db_path
from ..foundation.vocabulary import RESUME_WORKSTREAM_DECISION, WORKSTREAM_PAUSE_DECISIONS
from ..trail import query_decisions_by_name
from ..verification.pause import FORGE_DECISIONS, forge_operations, forge_window_start


def forge_rows(workstream: str, active_pause: str | None) -> list[dict[str, Any]]:
    """Writes already sent since the last finished resume: what a pause cannot recall."""
    from ..ledger.publications import publications

    resumes = [row for row in pauses([workstream]) if row["decision"] == RESUME_WORKSTREAM_DECISION]
    since = forge_window_start(resumes, active_pause)
    rows = [r for name in FORGE_DECISIONS if name not in ("publish_change", "land_change") for r in query_decisions_by_name(name, workstream=workstream)]
    from ..ledger.landings import landings
    rows.extend(r for r in [*publications(complete=True), *landings()] if r["workstream"] == workstream)
    return forge_operations(rows, since)


def board_stamp(path: str) -> str:
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def pauses(names: list[str]) -> list[dict[str, Any]]:
    """Resolve board slugs locally; a relocated board never acquires an old hold."""
    result = []
    for event in ledger.commands(WORKSTREAM_PAUSE_DECISIONS, names):
        data = event.data
        board = os.path.realpath(resolve_kanban_db_path(data.get("board_name")))
        if board_stamp(board) != data.get("board_stamp"):
            raise ledger.LedgerUnavailable("Cannot identify the board that holds this pause. Please try again.")
        result.append({"id": event.id, "ts": event.at, "workstream": event.stream, "actor": event.actor,
                       "decision": data["kind"], "why": data["note"], "result": data["result"],
                       "evidence": {**data["evidence"], "board": board}})
    return result


def latest(workstream: str) -> dict[str, Any] | None:
    return next(iter(pauses([workstream])), None)


def decision_row(decision_id: str, workstream: str) -> dict[str, Any] | None:
    return next((row for row in pauses([workstream]) if row["id"] == decision_id), None)
