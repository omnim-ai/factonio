"""Owner actions: pause one Workstream and resume it safely (`hermes factonio pause` / `resume`).

Both read the Workstream's newest pause / resume row only after taking the board lock (`orchestrator.pause`), gather
facts from the board, Decision Trail, git and the forge, and apply only what the pure core (`verification.pause`)
decides. A resume, first or repeated after an interruption, runs one plan (`resume_plan` over `_resume_facts`): it
archives held Cards whose commit is no longer the branch head, starts the Verification still due, then re-gathers the
same facts under the board lock right before releasing the hold, so nothing stale is ever released. Only the owner's
next resume finishes one left incomplete. Resume approves nothing and refuses (``state_unknown``) while any fact it
needs cannot be read.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.store_kanban import BoardUnavailable, board_file, load_runs_by_task, open_board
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
from ..trail.store import iso
from ..verification.panel import classify_phase
from ..verification.pause import (
    FORGE_DECISIONS,
    HEAD_BOUND_PHASES,
    RESUME_INCOMPLETE,
    forge_operations,
    pause_state,
    resume_plan,
)
from .pause import (
    block_reason,
    board_lock,
    hold_cards,
    hold_open,
    holdable,
    latest_state,
    on_pause_board,
    open_hold_ids,
    release_holds,
    row_board,
    running_cards,
    work_cards,
    workstream_tasks,
)
from .pause_reconcile import (
    complete_rounds,
    evidence_of,
    live_head,
    repo_slug,
    resume_lock,
    start_verification,
    target_fact,
    target_head,
    window_since,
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
    return forge_operations(rows, since)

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

def pause_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Pause one Workstream at its next transition (owner-only, idempotent): record ``pause_workstream``, then hold
    every queued Card under one hold Card. Running Cards finish; nothing new starts. Returns ``{ok, workstream,
    paused, already_paused, decision_id, running, held, pending_decisions, forge_operations}``."""
    refusal, clean_why = _preflight(workstream, why, "pause")
    if refusal is not None:
        return refusal
    try:
        with board_lock(board), open_board(board) as conn:
            return _locked_pause(conn, workstream, clean_why, actor)
    except BoardUnavailable as exc:
        return _state_unknown(workstream, str(exc), paused=None)


def _state_unknown(workstream: str, error: str, *, paused: Optional[bool]) -> dict[str, Any]:
    """The ``state_unknown`` refusal: nothing was recorded and no Card was created or released."""
    return _refused(workstream, error, blocked_by="state_unknown", paused=paused)


def _locked_pause(conn: sqlite3.Connection, workstream: str, clean_why: Optional[str], actor: str) -> dict[str, Any]:
    """`pause_workstream` under the board lock, on the existing board ``conn``. The pause entry records ``conn``'s
    board, the only board its hold lives on; while another board holds the Workstream, this one holds nothing."""
    try:
        state = latest_state(workstream, conn)
        row = state["decision"]
        unfinished = not state["paused"] and row is not None and hold_open(conn, workstream, row)
        elsewhere = row is not None and (state["paused"] or unfinished) and not on_pause_board(conn, row)
    except (sqlite3.Error, OSError, ValueError) as exc:
        return _state_unknown(workstream, f"Pause refused: the Decision Trail cannot be read: {exc}", paused=None)
    board = board_file(conn)
    if board is None:
        return _state_unknown(workstream, "Pause refused: the board file cannot be told", paused=None)
    if elsewhere and unfinished and row is not None:
        return _refused(workstream, f"Pause refused: the resume {row['id']} of workstream {workstream!r} is unfinished "
                        f"on board {row_board(row)}; run `hermes factonio resume {workstream}` on that board first.")
    tasks = workstream_tasks(conn, workstream)
    if not state["paused"] and not work_cards(tasks):
        return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
    running = running_cards(tasks)
    evidence = {"workstream": workstream, "board": row_board(row) if elsewhere else board, "running": running,
                "held": [str(t["id"]) for t in holdable(tasks)], "pending_decisions": _pending_decisions(workstream),
                "forge_operations": _forge_rows(workstream, _sent_since(tasks))}
    if elsewhere and row is not None:  # already paused on its own board: nothing is held here
        return {"ok": True, "workstream": workstream, "paused": True, "already_paused": True,
                "decision_id": row["id"], **evidence, "held": []}
    written = False
    if not state["paused"]:
        since = evidence_of(state["decision"]).get("since") if unfinished else None
        row, written = record_pause_once(  # an unfinished resume's window is carried to the next resume
            PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
            why=_why(f"Paused workstream {workstream}", clean_why), evidence={**evidence, "since": since},
            result="paused")
    _hold_id, held = hold_cards(conn, workstream, str(row["id"]))
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": not written,
            "decision_id": row["id"], **evidence, "held": held}

class _Heads:
    """Branch heads resolved at most once per resume pass: one lookup per Repository and branch or Change."""

    def __init__(self, repo: str) -> None:
        self.repo = repo
        self.seen: dict[tuple[Any, ...], Optional[str]] = {}

    def __call__(self, target: Any) -> Optional[str]:
        if not isinstance(target, Mapping) or not target:
            return None
        key = (str(target.get("repo") or self.repo), target.get("branch"), target.get("number"))
        if key not in self.seen:
            self.seen[key] = live_head(target, self.repo)
        return self.seen[key]

def _held_facts(tasks: list[dict[str, Any]], runs: Mapping[str, Any], heads: _Heads) -> list[dict[str, Any]]:
    """Every queued Card (linked under a hold Card or not: a crash may have left one unlinked)."""
    out = []
    for task in holdable(tasks):
        phase = classify_phase(dict(task))
        fact: dict[str, Any] = {"card_id": str(task["id"]), "phase": phase, "target_head": None, "current_head": None}
        if phase in HEAD_BOUND_PHASES:
            target, fact["target_head"] = target_head(task, list(runs.get(task["id"]) or []))
            fact["current_head"] = heads(target)
        out.append(fact)
    return out

def _build_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], heads: _Heads) -> dict[str, Any]:
    fact = target_fact(task, runs, heads.repo)
    target = fact.pop("target")
    return {**fact, "current_head": heads(target)}

def _resume_facts(conn: sqlite3.Connection, workstream: str, since: int) -> dict[str, Any]:
    """Facts for `resume_plan`: every held Card against its branch's current commit, and the Builds that finished
    since ``since`` (epoch second; `pause_reconcile.window_since`)."""
    tasks = workstream_tasks(conn, workstream)
    runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    repo = repo_slug(workstream)
    heads = _Heads(repo)
    builds = [t for t in work_cards(tasks) if classify_phase(dict(t)) == "build" and t["status"] == "done"
              and (t.get("completed_at") or 0) >= since]
    return {"readable": True, "held": _held_facts(tasks, runs, heads),
            "finished_builds": [_build_fact(b, list(runs.get(b["id"]) or []), heads) for b in builds],
            "verified": complete_rounds(workstream, tasks, repo),
            "blocked": [{"card_id": str(t["id"]), "block_reason": block_reason(conn, t["id"])}
                        for t in work_cards(tasks) if t["status"] == "blocked"],
            "pending_decisions": _pending_decisions(workstream)}

def _plan(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """The resume plan for the window of pause / resume ``row``, applied: stale held Cards are archived."""
    from hermes_cli import kanban_db

    try:
        plan = resume_plan(_resume_facts(conn, workstream, window_since(row)))
    except (sqlite3.Error, OSError, ValueError) as exc:
        return {"state_unknown": True, "unknown": [str(exc)]}
    if not plan["state_unknown"]:
        for item in plan["invalidated"]:
            kanban_db.archive_task(conn, item["card_id"])
    return plan

def _locked_resume(workstream: str, why: Optional[str], actor: str, board: Optional[str]
                   ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]], bool, Optional[dict[str, Any]]]:
    """Under the board lock, from the newest pause / resume row read there: ``(refusal, row, written, plan)``. A
    paused Workstream gets its plan and the ``resume_workstream`` row (written while the hold Card is open, so an open
    hold marks every resume whose finish is still due); an incomplete resume gets the same plan again; a finished or
    never-paused one gets no plan. A missing board refuses with ``state_unknown`` before anything is read or written."""
    try:
        with board_lock(board), open_board(board) as conn:
            return _resume_locked(conn, workstream, why, actor)
    except BoardUnavailable as exc:
        return _state_unknown(workstream, f"Resume refused; the workstream stays paused: {exc}", paused=True), \
            None, False, None


def _resume_locked(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str
                   ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]], bool, Optional[dict[str, Any]]]:
    state: Optional[dict[str, Any]] = None
    try:
        state = latest_state(workstream, conn)
        row = state["decision"]
        if row is not None and not on_pause_board(conn, row):
            if not state["paused"] and not hold_open(conn, workstream, row):
                return None, row, False, None  # finished on its own board
            return _other_board(workstream, row, bool(state["paused"])), None, False, None
        if not state["paused"] and (row is None or not open_hold_ids(conn, workstream)):
            return None, row, False, None
        hold_cards(conn, workstream, str(row["id"]))
        plan = _plan(conn, workstream, row)
    except (sqlite3.Error, OSError, ValueError) as exc:
        plan = {"state_unknown": True, "unknown": [str(exc)]}
    paused = state is None or bool(state["paused"])
    if plan["state_unknown"]:
        stays = "paused" if paused else f"in {RESUME_INCOMPLETE}"
        return _refused(workstream, f"Resume refused; the workstream stays {stays}: " + "; ".join(plan["unknown"]),
                        blocked_by="state_unknown", paused=paused, resume_incomplete=not paused), None, False, None
    if not paused:
        return None, row, False, plan
    evidence = {"pause_decision_id": row["id"], "board": row_board(row) or board_file(conn),
                "since": evidence_of(row).get("since") or row["ts"],
                "released": plan["released"], "invalidated": plan["invalidated"], "to_start": plan["start"],
                "unblocked": plan["unblock"], "pending_decisions": plan["pending_decisions"],
                "next_steps": plan["next_steps"]}
    row, written = record_pause_once(
        RESUME_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
        why=_why(f"Resumed workstream {workstream}", why), evidence=evidence, result="resumed")
    return None, row, written, plan


def _other_board(workstream: str, row: Mapping[str, Any], paused: bool) -> dict[str, Any]:
    """The refusal of a resume run on a board other than the one the pause holds: nothing is recorded or released."""
    stays = "paused" if paused else f"in {RESUME_INCOMPLETE}"
    return _refused(workstream, f"Resume refused; the workstream stays {stays}: its pause {row['id']} holds board "
                    f"{row_board(row)}; run `hermes factonio resume {workstream}` on that board.",
                    paused=paused, resume_incomplete=not paused)


def finish_resume(workstream: str, row: Mapping[str, Any], starts: list[Mapping[str, Any]], board: Optional[str]
                  ) -> dict[str, Any]:
    """Finish the owner's resume ``row``: start the planned Verification ``starts``, then, under the board lock and
    only while ``row`` is still the newest pause / resume row, run the plan again (archiving any held Card whose
    branch moved meanwhile) and release the hold once nothing is still due. ``{started, notes, complete, plan,
    unblocked}``; an incomplete finish leaves the hold open (`Resume incomplete`) for the owner's next resume. Called
    under `resume_lock`, never under the board lock (Verification takes it)."""
    started, notes, outcomes = start_verification(workstream, row.get("id"), starts, board)
    out: dict[str, Any] = {"started": started, "notes": notes, "complete": False, "plan": None, "unblocked": [],
                           "paused_by": None}
    try:
        with board_lock(board), open_board(board) as conn:
            _finish_locked(conn, workstream, row, outcomes, out)
    except BoardUnavailable as exc:
        notes.append(f"The resume cannot finish: {exc}; run resume again.")
    return out


def _finish_locked(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any],
                   outcomes: Mapping[tuple[str, Any], str], out: dict[str, Any]) -> None:
    """`finish_resume` under the board lock; fills ``out`` (``complete`` only once the hold is released,
    ``paused_by`` when a newer pause superseded ``row``). ``outcomes`` maps each tried ``(card_id, head_sha)``
    start to its `start_outcome`: only a ``refused`` one may stay unstarted in a finished resume."""
    notes = out["notes"]
    try:
        latest = latest_state(workstream, conn)["decision"]
    except (sqlite3.Error, OSError, ValueError) as exc:
        notes.append(f"the resume of {workstream} cannot be revalidated: {exc}; run resume again.")
        return
    if latest is None or latest.get("id") != row.get("id"):
        if latest is not None and pause_state([latest])["paused"]:
            out["paused_by"] = latest.get("id")
        notes.append("The workstream was paused again; this resume releases nothing.")
        return
    out["plan"] = plan = _plan(conn, workstream, row)
    if plan["state_unknown"]:
        notes.append("The resume cannot finish: " + "; ".join(plan["unknown"]) + "; run resume again.")
        return
    waiting = {card for (card, _head), outcome in outcomes.items() if outcome != "started"}  # already noted
    due = [s for s in plan["start"] if outcomes.get((str(s["card_id"]), s.get("head_sha"))) != "refused"]
    if due:
        notes.extend(f"Verification for build {s['card_id']} is still due; run resume again."
                     for s in due if str(s["card_id"]) not in waiting)
        return
    out["unblocked"] = release_holds(conn, workstream,
                                     summary=f"Workstream {workstream} resumed (decision {row.get('id')})")
    out["complete"] = True
    return

def _resume_result(workstream: str, row: Optional[Mapping[str, Any]], already: bool,
                   plans: list[Optional[Mapping[str, Any]]], finish: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """The resume result: a finished (or never-paused) Workstream reports its recorded resume (``finish`` ``None``),
    otherwise what this run's plans and finish did."""
    ev = evidence_of(row)
    done = [p for p in plans if p is not None and not p.get("state_unknown")]
    if finish is None:
        return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": True,
                "resume_incomplete": False, "decision_id": row.get("id") if row is not None else None,
                "released": list(ev.get("released") or []), "invalidated": list(ev.get("invalidated") or []),
                "started": [], "unblocked": list(ev.get("unblocked") or []),
                "pending_decisions": ev.get("pending_decisions") or 0, "next_steps": list(ev.get("next_steps") or [])}
    invalidated = list({i["card_id"]: i for p in done for i in p["invalidated"]}.values())
    notes = list(finish["notes"])
    paused_by = finish.get("paused_by")
    incomplete = not finish["complete"] and paused_by is None
    if incomplete:
        notes.append(f"{RESUME_INCOMPLETE}: new Cards, publication and landing stay refused until "
                     f"`hermes factonio resume {workstream}` runs again and finishes.")
    return {"ok": True, "workstream": workstream, "paused": paused_by is not None, "paused_by": paused_by,
            "already_resumed": already, "resume_incomplete": incomplete,
            "decision_id": row.get("id") if row is not None else None,
            "released": list(done[-1]["released"]), "invalidated": invalidated, "started": list(finish["started"]),
            "unblocked": list(finish["unblocked"]), "pending_decisions": done[-1]["pending_decisions"],
            "next_steps": [*done[-1]["next_steps"], *notes]}

def resume_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                      ) -> dict[str, Any]:
    """Resume one paused Workstream from the state it is actually in (owner-only, exactly once).

    Re-reads held Cards, branch heads, finished Builds and pending decisions; refuses (``blocked_by:
    "state_unknown"``, still paused) when any cannot be read. Archives held Cards for a commit that is no longer the
    branch head, records ``resume_workstream``, starts missing Verification for each Build that finished meanwhile
    (matched by repository, target, Unit and live head), then re-checks every held Card and releases the hold.
    Approves nothing. A finish that cannot complete (a crash, a pending gate) leaves the hold open: the Workstream
    reports `Resume incomplete` (``resume_incomplete: true``) and stays refused as if paused; nothing automatic
    finishes it. Running resume again reruns the whole plan against live state and returns ``already_resumed: true``
    with the same decision id; a finished resume replays nothing. Resumes of one Workstream run one at a time."""
    refusal, clean_why = _preflight(workstream, why, "resume")
    if refusal is not None:
        return refusal
    with resume_lock(board, workstream):
        refusal, row, written, plan = _locked_resume(workstream, clean_why, actor, board)
        if refusal is not None:
            return refusal
        if row is None or plan is None:
            return _resume_result(workstream, row, True, [], None)
        finish = finish_resume(workstream, row, list(plan["start"]), board)
    return _resume_result(workstream, row, not written, [plan, finish["plan"]], finish)
