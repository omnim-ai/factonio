"""Read the ledger's holds and resolve the board each hold belongs to."""

from __future__ import annotations

import hashlib
import os
from typing import Any

from .. import ledger
from ..foundation.store_kanban import WorkstreamOnOtherBoard, resolve_board, resolve_kanban_db_path
from ..ledger.plans import origin_of
from ..foundation.vocabulary import WORKSTREAM_PAUSE_DECISIONS


def require_writable(workstream: str, *, required: bool = False) -> None:
    """WAL readers can see an old hold while another writer changes it. Probe before side effects, never inside append. Reads
    only this Workstream: a damaged record of another one is not its problem."""
    from ..foundation.store_kanban import CardStateUnknown
    try:
        with ledger.page_snapshot() as store:
            exists = store is not None
        if exists:
            with ledger.held_history(workstream):
                pass
        elif required:
            raise CardStateUnknown("The event ledger is missing.", workstream)
    except ledger.LedgerUnavailable as exc:
        raise CardStateUnknown(str(exc), workstream) from exc


def pause_row(workstream: str) -> tuple[dict[str, Any] | None, bool, str | None, bool]:
    history = ledger.read(workstream)
    origin = origin_of(history)
    row = next(iter(pauses(history)), None)
    board = resolve_board(origin.data["board"]) if origin else None
    return row, bool(origin), board, bool(origin)


def board_stamp(path: str) -> str:
    return hashlib.sha256(os.fsencode(path)).hexdigest()


def pauses(history: list[ledger.Event]) -> list[dict[str, Any]]:
    """Resolve board slugs locally; a relocated board never acquires an old hold."""
    result = []
    releases = {a.cause for a, end in ledger.attempts(history, "release_hold") if end and end.data["outcome"] == "done"}
    for event in reversed(history):
        if event.cause or event.type not in ("decision.made", "observation.recorded") or event.data.get("kind") not in WORKSTREAM_PAUSE_DECISIONS:
            continue
        if event.type == "observation.recorded" and event.data["kind"] != "pause":
            continue
        released = event.id in releases
        data = event.data
        board = os.path.realpath(resolve_kanban_db_path(data.get("board_name")))
        if board_stamp(board) != data.get("board_stamp"):
            raise ledger.LedgerUnavailable("Cannot identify the board that holds this pause. Please try again.")
        result.append({"id": event.id, "ts": event.at, "workstream": event.stream, "actor": event.actor,
                       "decision": data["kind"], "why": data["note"], "result": ("resumed" if released else "resuming") if data["kind"] == "resume" else data["result"],
                       "evidence": {**data["evidence"], "board": board}})
    return result


def check_board_claim(workstream: str, history: list[ledger.Event], stamp: str) -> None:
    """Check both ways of claiming a board inside the ledger append."""
    origin = origin_of(history)
    if origin and origin.data["board"] != stamp:
        raise WorkstreamOnOtherBoard(workstream, resolve_board(origin.data["board"]), resolve_board(stamp), "starting work")
    row = next(iter(pauses(history)), None)
    if row and board_stamp(row["evidence"]["board"]) != stamp:
        raise WorkstreamOnOtherBoard(workstream, row["evidence"]["board"], resolve_board(stamp), "starting work")


def latest(workstream: str) -> dict[str, Any] | None:
    return next(iter(pauses(ledger.read(workstream))), None)


def decision_row(decision_id: str, workstream: str) -> dict[str, Any] | None:
    return next((row for row in pauses(ledger.read(workstream)) if row["id"] == decision_id), None)
