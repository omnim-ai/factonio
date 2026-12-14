"""Owner actions: pause one Workstream and resume it safely (`hermes factonio pause` / `resume`).

Both run under the board lock (`orchestrator.pause`), gather facts from the board, Decision Trail, git and the forge,
and apply only what the pure core (`verification.pause`) decides; `orchestrator.pause_reconcile` finishes a resume. Resume approves nothing: it releases, invalidates,
unblocks and starts Verification, and refuses (``state_unknown``) while any fact it needs cannot be read.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.store_kanban import load_runs_by_task
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    PAUSE_WORKSTREAM_DECISION,
    RESUME_WORKSTREAM_DECISION,
    WORKSTREAM_PAUSE_DECISIONS,
    scrub_loosening_hints,
)
from ..projections.workstreams import needs_you_total
from ..trail import log_decision_once, query_decisions_by_name
from ..trail.pause import latest_on
from ..trail.store import iso, parse_iso
from ..verification.panel import classify_phase
from ..verification.pause import FORGE_DECISIONS, HEAD_BOUND_PHASES, forge_operations, resume_plan
from .pause import (
    block_reason,
    board_lock,
    hold_cards,
    holdable,
    latest_state,
    running_cards,
    work_cards,
    workstream_tasks,
)
from .pause_reconcile import (
    evidence_of,
    finish_resume,
    live_head,
    outstanding_starts,
    repo_slug,
    resume_due,
    target_fact,
    target_head,
    verified_checks,
)

WHY_MAX_CHARS = 4000
OWNER_ONLY = ("`hermes factonio {action}` is owner-only: run it outside the factonio worker profile and outside any "
              "Kanban worker run (HERMES_KANBAN_TASK).")

def _epoch_iso(value: Any) -> Optional[str]:
    from datetime import datetime, timezone

    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return iso(datetime.fromtimestamp(value, timezone.utc))

def _pending_decisions(workstream: str) -> Optional[int]:
    """The Workstream's needs-you count from the served read model, ``None`` when it cannot be read."""
    try:
        return needs_you_total(workstream)
    except Exception:
        return None

def _forge_rows(workstream: str, since: Optional[str]) -> list[dict[str, Any]]:
    if since is None:
        return []
    rows = [r for name in FORGE_DECISIONS for r in query_decisions_by_name(name, workstream=workstream, since=since)]
    return forge_operations(sorted(rows, key=lambda r: str(r.get("ts") or ""), reverse=True), since)

def _sent_since(tasks: list[dict[str, Any]]) -> Optional[str]:
    started = [t["started_at"] for t in work_cards(tasks) if t["status"] == "running" and t.get("started_at")]
    return _epoch_iso(min(started)) if started else None

# --- owner actions ------------------------------------------------------------------------------------------------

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

def record_pause_once(decision: str, *, workstream: str, actor: str, why: str, evidence: Mapping[str, Any],
                      result: str) -> tuple[dict[str, Any], bool]:
    """Append one ``decision`` row unless the Workstream's newest pause / resume row already is one, checked inside
    the append's own ``BEGIN IMMEDIATE`` transaction: ``(row, written)``; an existing row is returned unchanged."""
    if decision not in WORKSTREAM_PAUSE_DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(WORKSTREAM_PAUSE_DECISIONS)}")

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        latest = latest_on(conn, [workstream]).get(workstream)
        return str(latest["id"]) if latest is not None and latest["decision"] == decision else None

    row, status = log_decision_once(
        decision, existing=existing, workstream=workstream, repo_slug=repo_slug(workstream), phase="gate",
        actor=actor, why=why, evidence=dict(evidence), result=result)
    return row, status == "written"

def _finish_interrupted_resume(workstream: str, board: Optional[str]) -> None:
    """A resume that still owes work (`resume_due`) finishes it before a new pause supersedes it."""
    from hermes_cli.kanban_db_connect import connect_closing

    try:
        state = latest_state(workstream)
        if state["paused"] or state["decision"] is None:
            return
        with connect_closing(board=board) as conn:
            unfinished = resume_due(conn, workstream, state["decision"])
    except (sqlite3.Error, OSError):
        return  # the pause itself re-reads and refuses on an unreadable Trail
    if unfinished:
        finish_resume(workstream, state["decision"], board)

def pause_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Pause one Workstream at its next transition (owner-only, idempotent): record ``pause_workstream``, then hold
    every queued Card under one hold Card. Running Cards finish; nothing new starts. Returns ``{ok, workstream,
    paused, already_paused, decision_id, running, held, pending_decisions, forge_operations}``."""
    refusal, clean_why = _preflight(workstream, why, "pause")
    if refusal is not None:
        return refusal
    from hermes_cli.kanban_db_connect import connect_closing

    _finish_interrupted_resume(workstream, board)
    with board_lock(board), connect_closing(board=board) as conn:
        try:
            state = latest_state(workstream)
        except (sqlite3.Error, OSError) as exc:
            return _refused(workstream, f"the Decision Trail cannot be read: {exc}")
        tasks = workstream_tasks(conn, workstream)
        if not state["paused"] and not work_cards(tasks):
            return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
        running = running_cards(tasks)
        carried = [] if state["paused"] else [str(i.get("card_id")) for i in
                                               outstanding_starts(conn, workstream, state["decision"])]
        evidence = {"workstream": workstream, "running": running, "held": [str(t["id"]) for t in holdable(tasks)],
                    "pending_decisions": _pending_decisions(workstream),
                    "forge_operations": _forge_rows(workstream, _sent_since(tasks))}
        row, written = state["decision"], False
        if not state["paused"]:
            row, written = record_pause_once(  # starts still pending are carried to the next resume
                PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
                why=_why(f"Paused workstream {workstream}", clean_why), evidence={**evidence, "carried_starts": carried},
                result="paused")
        _hold_id, held = hold_cards(conn, workstream, str(row["id"]))
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": not written,
            "decision_id": row["id"], **evidence, "held": held}

def _held_facts(tasks: list[dict[str, Any]], runs: Mapping[str, Any], repo: str) -> list[dict[str, Any]]:
    """Every queued Card (linked under a hold Card or not: a crash may have left one unlinked)."""
    out = []
    for task in holdable(tasks):
        phase = classify_phase(dict(task))
        fact: dict[str, Any] = {"card_id": str(task["id"]), "phase": phase, "target_head": None, "current_head": None}
        if phase in HEAD_BOUND_PHASES:
            target, fact["target_head"] = target_head(task, list(runs.get(task["id"]) or []))
            fact["current_head"] = live_head(target, repo)
        out.append(fact)
    return out

def _build_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: str) -> dict[str, Any]:
    fact = target_fact(task, runs, repo)
    target = fact.pop("target")
    return {**fact, "current_head": live_head(target, repo) if target else None}

def _resume_facts(conn: sqlite3.Connection, workstream: str, pause_row: Mapping[str, Any]) -> dict[str, Any]:
    """Facts for `resume_plan`: Builds that finished during the pause plus those whose start the previous resume
    still owed when this pause began (``carried_starts``)."""
    tasks = workstream_tasks(conn, workstream)
    runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    repo = repo_slug(workstream)
    since = int(parse_iso(str(pause_row["ts"])).timestamp())  # Kanban stamps whole seconds
    carried = {str(c) for c in evidence_of(pause_row).get("carried_starts") or ()}
    builds = [t for t in work_cards(tasks) if classify_phase(dict(t)) == "build" and t["status"] == "done"
              and ((t.get("completed_at") or 0) >= since or str(t["id"]) in carried)]
    return {"readable": True, "held": _held_facts(tasks, runs, repo),
            "finished_builds": [_build_fact(b, list(runs.get(b["id"]) or []), repo) for b in builds],
            "verified": verified_checks(tasks, runs, repo),
            "blocked": [{"card_id": str(t["id"]), "block_reason": block_reason(conn, t["id"])}
                        for t in work_cards(tasks) if t["status"] == "blocked"],
            "pending_decisions": _pending_decisions(workstream)}

def _invalidate(conn: sqlite3.Connection, plan: Mapping[str, Any]) -> None:
    from hermes_cli import kanban_db

    for item in plan["invalidated"]:
        kanban_db.archive_task(conn, item["card_id"])

def _resume_result(workstream: str, row: Mapping[str, Any], already: bool, started: list[dict[str, Any]],
                   notes: list[str]) -> dict[str, Any]:
    ev = evidence_of(row)
    return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": already,
            "decision_id": row.get("id"), "released": list(ev.get("released") or []),
            "invalidated": list(ev.get("invalidated") or []), "started": started,
            "unblocked": list(ev.get("unblocked") or []), "pending_decisions": ev.get("pending_decisions") or 0,
            "next_steps": [*(ev.get("next_steps") or []), *notes]}

def _locked_resume(workstream: str, why: Optional[str], actor: str, board: Optional[str]
                   ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]], bool, bool]:
    """Steps 1-4 under `kanban_spawn_lock`: ``(refusal, resume row, written, unfinished)``. The hold Card exists
    before the row is written, so an open hold marks every resume whose finish is still due."""
    from hermes_cli.kanban_db_connect import connect_closing

    with board_lock(board), connect_closing(board=board) as conn:
        try:
            state = latest_state(workstream)
            if not state["paused"]:
                return None, state["decision"], False, resume_due(conn, workstream, state["decision"])
            plan = resume_plan(_resume_facts(conn, workstream, state["decision"]))
        except (sqlite3.Error, OSError, ValueError) as exc:
            plan = {"state_unknown": True, "unknown": [str(exc)]}
        if plan["state_unknown"]:
            return _refused(workstream, "Resume refused; the workstream stays paused: " + "; ".join(plan["unknown"]),
                            blocked_by="state_unknown", paused=True), None, False, False
        hold_cards(conn, workstream, str(state["decision"]["id"]))
        _invalidate(conn, plan)
        evidence = {"pause_decision_id": state["decision"]["id"], "released": plan["released"],
                    "invalidated": plan["invalidated"], "to_start": plan["start"], "unblocked": plan["unblock"],
                    "pending_decisions": plan["pending_decisions"], "next_steps": plan["next_steps"]}
        row, written = record_pause_once(
            RESUME_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
            why=_why(f"Resumed workstream {workstream}", why), evidence=evidence, result="resumed")
    return None, row, written, True

def resume_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                      ) -> dict[str, Any]:
    """Resume one paused Workstream from the state it is actually in (owner-only, exactly once).

    Re-reads held Cards, branch heads, finished Builds and pending decisions; refuses (``blocked_by:
    "state_unknown"``, still paused) when any cannot be read. Archives held Verification for a head that moved,
    records ``resume_workstream``, starts missing Verification for each Build that finished meanwhile (matched by
    repository, target, Unit and live head), then completes the hold Card and unblocks Cards stopped by the pause.
    Approves nothing. A repeat finishes only what the resume still owes (an open hold, a pause block, a start whose
    gate was pending), revalidating every start against live state, and returns ``already_resumed: true`` with the
    same decision id; a finished resume replays nothing."""
    refusal, clean_why = _preflight(workstream, why, "resume")
    if refusal is not None:
        return refusal
    refusal, row, written, unfinished = _locked_resume(workstream, clean_why, actor, board)
    if refusal is not None:
        return refusal
    if row is None:
        return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": True, "decision_id": None,
                "released": [], "invalidated": [], "started": [], "unblocked": [], "pending_decisions": 0,
                "next_steps": []}
    started, notes = finish_resume(workstream, row, board) if unfinished else ([], [])
    return _resume_result(workstream, row, not written, started, notes)
