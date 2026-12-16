"""Owner action: pause one Workstream (`hermes factonio pause`), and what pause and resume share.

Pause runs only when the owner asks; nothing finishes, retries or repairs it in the background. It reads its
evidence, links every queued Card under one hold Card on its board, then records its row on the existing Trail, which
closes the Card creation gate: a Card the dispatcher starts before its link is reported running, and any failure
before the row commits gets the hold undone. Resume is `orchestrator.pause_resume`. A ``state_unknown`` refusal
before anything changed is raised (`StateUnknown`): the CLI entry point renders it for every command.
"""

from __future__ import annotations

import contextlib
import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.store_kanban import CardOnOtherBoard, CardStateUnknown, board_file, open_board, owner_action
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    PAUSE_WORKSTREAM_DECISION,
    WORKSTREAM_PAUSE_DECISIONS,
    StateUnknown,
    scrub_loosening_hints,
)
from ..projections.workstreams import needs_you_total
from ..trail import log_decision_once, new_decision_id
from ..trail.decisions import workstream_repos_on_conn
from ..trail.pause import latest_on, read_known, require_writable
from ..trail.store import store_errors
from .pause import (
    board_errors,
    board_lock,
    ensure_hold,
    forge_rows,
    held_ids,
    hold_cards,
    on_pause_board,
    read_state,
    row_board,
    running_cards,
    undo_first_hold,
    unheld_cards,
    work_cards,
    workstream_tasks,
)

WHY_MAX_CHARS = 4000
OWNER_ONLY = ("`hermes factonio {action}` is owner-only: run it outside the factonio worker profile and outside any "
              "Kanban worker run (HERMES_KANBAN_TASK).")


def _pending_decisions(workstream: str, board: Optional[str], *, strict: bool = False) -> Optional[int]:
    """The Workstream's needs-you count from the served read model, read on ``board`` (the board the Workstream
    lives on, which the action runs on). When it cannot be read: `StateUnknown` if ``strict`` (pause evidence),
    else ``None`` (resume refuses an unknown count in `resume_plan`)."""
    from hermes_cli.kanban_db import scoped_current_board

    try:
        with scoped_current_board(board) if board else contextlib.nullcontext():
            return needs_you_total(workstream)
    except Exception as exc:
        if not strict:
            return None
        raise CardStateUnknown(f"the pending decisions cannot be read ({exc})", workstream) from None


def _refused(workstream: Any, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "workstream": workstream if isinstance(workstream, str) else None, "error": error, **extra}


def _clean_why(why: Any) -> Optional[str]:
    if why is None:
        return None
    if not isinstance(why, str) or "\x00" in why or len(why) > WHY_MAX_CHARS:
        raise ValueError(f"why must be a string of at most {WHY_MAX_CHARS} characters without NUL")
    return why.strip() or None


def _preflight(workstream: Any, why: Any, action: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    if in_worker_context():
        return _refused(workstream, OWNER_ONLY.format(action=action)), None
    try:
        validate_workstream_slug(workstream)
        return None, _clean_why(why)
    except ValueError as exc:
        return _refused(workstream, str(exc)), None


def _why(default: str, why: Optional[str]) -> str:
    return scrub_loosening_hints(f"{default}: {why}" if why else default, default)[:WHY_MAX_CHARS]


def repo_slug(workstream: str) -> str:
    """The Workstream's repository from its start entry (``""`` when none); `TrailUnavailable` when unreadable."""
    return read_known(workstream, lambda conn: workstream_repos_on_conn(conn, [workstream]).get(workstream, ""))


def record_pause_once(decision: str, *, workstream: str, actor: str, why: str, evidence: Mapping[str, Any],
                      result: str, repo: str, row_id: Optional[str] = None) -> tuple[dict[str, Any], bool]:
    """Append one ``decision`` row unless the Workstream's newest pause / resume row already is one, checked inside
    the append's own ``BEGIN IMMEDIATE`` transaction: ``(row, written)``; an existing row is returned unchanged. A
    written row gets ``row_id`` when given. The row goes only to an existing `trail.db` (only Workstream start creates
    it); a missing one, or any other Trail store error, is `TrailUnavailable` (``state_unknown``)."""
    if decision not in WORKSTREAM_PAUSE_DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(WORKSTREAM_PAUSE_DECISIONS)}")

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        latest = latest_on(conn, [workstream]).get(workstream)
        return str(latest["id"]) if latest is not None and latest["decision"] == decision else None

    row, status = log_decision_once(
        decision, existing=existing, workstream=workstream, repo_slug=repo, phase="gate",
        actor=actor, why=why, evidence=dict(evidence), result=result, row_id=row_id)
    return row, status == "written"


# --- pause -----------------------------------------------------------------------------------------------------------

def pause_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Pause one Workstream at its next transition (owner-only, idempotent): hold every queued Card under one hold
    Card, then record ``pause_workstream``. Running Cards finish; Factonio creates no Card for it. On a paused
    Workstream it records nothing and holds every queued Card not yet held. Returns ``{ok, workstream, paused,
    already_paused, decision_id, running, held, pending_decisions, forge_operations}``, ``running`` and ``held`` read
    from the board after the hold; raises `StateUnknown` when the board or the Decision Trail cannot be read or
    written, with the hold undone (or named, when undoing it failed too). A Workstream that lives on another board is
    refused (``blocked_by: other_board``), naming both boards."""
    refusal, clean_why = _preflight(workstream, why, "pause")
    if refusal is not None:
        return refusal
    with board_errors(workstream), board_lock(board), open_board(board) as conn:
        require_writable(workstream)  # every branch, before any read: a Trail that takes no write is unknown
        return _locked_pause(conn, workstream, clean_why, actor, board)


def _pause_evidence(workstream: str, board: Optional[str], slug: Optional[str]) -> tuple[dict[str, Any], str]:
    """``(what the pause reports, the Workstream's repository)`` from the Decision Trail and the board ``slug`` it
    runs on, read before the hold so its failure changes nothing: any piece that cannot be read is `StateUnknown`."""
    with store_errors(workstream):
        forge = forge_rows(workstream)
        repo = repo_slug(workstream)
    return {"workstream": workstream, "board": board, "forge_operations": forge,
            "pending_decisions": _pending_decisions(workstream, slug, strict=True)}, repo


def _held_now(conn: sqlite3.Connection, workstream: str, refused: Mapping[str, str]) -> dict[str, Any]:
    """The board after the hold: a Card the dispatcher started before its link is ``running``, every linked one
    ``held``. A Card that is neither (``refused``: the link errors `hold_cards` met), or a board failure, is
    ``state_unknown``."""
    with board_errors(workstream):
        tasks = workstream_tasks(conn, workstream)
        held = held_ids(conn, tasks)
        report = {"running": running_cards(conn, tasks), "held": held}
    gaps = unheld_cards(held, tasks)
    if gaps:
        why = "; ".join(f"{card}: {refused.get(card, 'not linked under the hold Card')}" for card in gaps)
        raise CardStateUnknown(f"after the hold, Card {', '.join(gaps)} of the workstream is neither running, finished "
                               f"nor held ({why}); run `hermes factonio pause {workstream}` again", workstream)
    return report


def _paused_elsewhere(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any], slug: Optional[str]
                      ) -> dict[str, Any]:
    """A pause another board holds: this board holds nothing for it."""
    tasks = workstream_tasks(conn, workstream)
    evidence, _repo = _pause_evidence(workstream, row_board(row), slug)
    return {"ok": True, "paused": True, "already_paused": True, "decision_id": row["id"], **evidence,
            "running": running_cards(conn, tasks), "held": []}


def _locked_pause(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str, slug: Optional[str]
                  ) -> dict[str, Any]:
    """`pause_workstream` under the board lock on the existing board ``conn``, which the pause entry records: its
    hold lives there only. While another board holds the pause, this one holds nothing; a Workstream that lives on
    another board is refused. Every Trail read comes before the hold, and the hold comes before the row, so a
    dispatcher tick never starts a Card that was queued when the row committed."""
    state = read_state(conn, workstream)
    row = state["decision"]
    tasks = workstream_tasks(conn, workstream)
    board = board_file(conn)
    if board is None:
        raise CardStateUnknown("the board file cannot be told", workstream)
    if state["paused"] and not on_pause_board(conn, row):
        return _paused_elsewhere(conn, workstream, row, slug)
    if not state["paused"] and state["board"] not in (None, board):
        other = CardOnOtherBoard(workstream, str(state["board"]), board, "pausing it")
        return _refused(workstream, str(other), blocked_by=other.blocked_by, paused=False, board=board,
                        workstream_board=state["board"])
    if not state["paused"] and not work_cards(tasks):
        return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
    evidence, repo = _pause_evidence(workstream, board, slug)  # every Trail read before the hold changes anything
    if not state["paused"]:
        return _first_pause(conn, workstream, why, actor, new_decision_id(), evidence, repo, slug)
    try:
        with board_errors(workstream), owner_action(workstream, str(row["id"])):
            refused = hold_cards(conn, workstream, str(row["id"]))
    except StateUnknown:  # a store failed: the recorded pause keeps its hold
        raise
    except Exception as exc:  # Hermes refused or crashed; the row stands, so the creation gate is closed
        return _refused(workstream, f"The pause {row['id']} is recorded, so Factonio creates no Card, but holding "
                        f"the queued Cards failed ({exc}); run `hermes factonio pause {workstream}` again.",
                        paused=True, decision_id=row["id"])
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": True, "decision_id": row["id"],
            **evidence, **_held_now(conn, workstream, refused)}  # a gap refuses and keeps this hold


def _first_pause(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str, decision_id: str,
                 evidence: Mapping[str, Any], repo: str, slug: Optional[str]) -> dict[str, Any]:
    """Hold, re-read the board and append the first pause's row, named ``decision_id``, to the existing Trail (never
    created). Every failure after the hold Card exists and before the row commits takes `undo_first_hold`."""
    hold: Optional[str] = None
    stage = "holding the queued Cards on the board kanban.db"
    try:
        with board_errors(workstream), owner_action(workstream, decision_id):
            hold = ensure_hold(conn, workstream, decision_id)
            refused = hold_cards(conn, workstream, decision_id)
        stage = "reading the board kanban.db after the hold"
        report = {**evidence, **_held_now(conn, workstream, refused)}
        stage = "recording the pause in the Decision Trail trail.db"
        row, written = record_pause_once(
            PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor, repo=repo,
            why=_why(f"Paused workstream {workstream}", why), evidence=report, result="paused", row_id=decision_id)
    except Exception as exc:
        undo_first_hold(conn, workstream, decision_id, hold, exc if isinstance(exc, StateUnknown)
                         else CardStateUnknown(f"{stage} failed ({exc})", workstream))
        raise  # unreachable: the undo always raises the cause
    if not written:  # a pause was recorded meanwhile: this board holds nothing for it
        undo_first_hold(conn, workstream, decision_id, hold, None)
        return _paused_elsewhere(conn, workstream, row, slug)
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": False, "decision_id": row["id"],
            **report}


