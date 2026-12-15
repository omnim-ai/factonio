"""Owner actions: pause one Workstream and resume it from its current state (`hermes factonio pause` / `resume`).

Both run only when the owner asks; nothing finishes, retries or repairs either in the background. Pause records its
row first, so the Card creation gate closes at once, then links every queued Card under one hold Card on its board.
Resume recomputes everything from the live board, Decision Trail and git every time it runs and never reads a stored
plan: it archives held Cards whose commit is no longer their branch head, creates the Verification still due as
children of the hold Card, and only when nothing is left completes the hold, unblocks the Cards the pause stopped and
writes its ``resume_workstream`` row last. A resume that cannot finish writes no row and leaves the Workstream paused.
Resume approves nothing and refuses (``state_unknown``) while any fact it needs cannot be read.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context, kanban_spawn_lock
from ..foundation.store_kanban import (
    CardStateUnknown,
    board_file,
    load_runs_by_task,
    open_board,
    resolve_kanban_db_path,
)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    PAUSE_WORKSTREAM_DECISION,
    RESUME_WORKSTREAM_DECISION,
    WORKSTREAM_PAUSE_DECISIONS,
    scrub_loosening_hints,
)
from ..projections.workstreams import needs_you_total
from ..trail import log_decision_once, query_decisions_by_name, workstream_repos_from_trail
from ..trail.pause import latest_on
from ..trail.store import iso
from ..verification.panel import card_targets, classify_phase, parse_unit_slug
from ..verification.pause import (
    FORGE_DECISIONS,
    HEAD_BOUND_PHASES,
    forge_operations,
    newest_builds,
    resume_plan,
    round_card_ids,
)
from .common import facade
from .pause import (
    block_reason,
    board_lock,
    ensure_hold,
    hold_cards,
    held_ids,
    holdable,
    on_pause_board,
    read_state,
    release_holds,
    row_board,
    running_cards,
    work_cards,
    workstream_tasks,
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


def _forge_rows(workstream: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Forge writes recorded since the earliest still-running Card started (what the pause cannot recall)."""
    started = [t["started_at"] for t in work_cards(tasks) if t["status"] == "running" and t.get("started_at")]
    since = _epoch_iso(min(started)) if started else None
    if since is None:
        return []
    rows = [r for name in FORGE_DECISIONS for r in query_decisions_by_name(name, workstream=workstream, since=since)]
    return forge_operations(rows, since)


def _refused(workstream: Any, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "workstream": workstream if isinstance(workstream, str) else None, "error": error, **extra}


def _state_unknown(workstream: str, error: str) -> dict[str, Any]:
    """The ``state_unknown`` refusal: nothing was recorded, created, released or archived."""
    return _refused(workstream, error, blocked_by="state_unknown")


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
    try:
        return workstream_repos_from_trail([workstream]).get(workstream, "")
    except Exception:
        return ""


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


# --- pause -----------------------------------------------------------------------------------------------------------

NOT_HELD = ("Pause does not hold a Card Hermes restarts after its worker crashes, or one a running worker creates "
            "directly with Hermes; run `hermes factonio pause {workstream}` again to hold them.")


def pause_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Pause one Workstream at its next transition (owner-only, idempotent): record ``pause_workstream``, then hold
    every queued Card under one hold Card. Running Cards finish; Factonio creates no Card for it. On a paused
    Workstream it records nothing and holds every queued Card not yet held. Returns ``{ok, workstream, paused,
    already_paused, decision_id, running, held, pending_decisions, forge_operations}``."""
    refusal, clean_why = _preflight(workstream, why, "pause")
    if refusal is not None:
        return refusal
    try:
        with board_lock(board), open_board(board) as conn:
            return _locked_pause(conn, workstream, clean_why, actor)
    except CardStateUnknown as exc:
        return _state_unknown(workstream, f"Pause refused: {exc}")


def _locked_pause(conn: sqlite3.Connection, workstream: str, why: Optional[str], actor: str) -> dict[str, Any]:
    """`pause_workstream` under the board lock on the existing board ``conn``, which the pause entry records: its
    hold lives there only. While another board holds the pause, this one holds nothing."""
    state = read_state(conn, workstream)
    row = state["decision"]
    tasks = workstream_tasks(conn, workstream)
    if not state["paused"] and not work_cards(tasks):
        return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
    board = board_file(conn)
    if board is None:
        raise CardStateUnknown("the board file cannot be told", workstream)
    evidence = {"workstream": workstream, "board": board, "running": running_cards(tasks),
                "held": [str(t["id"]) for t in holdable(tasks)], "pending_decisions": _pending_decisions(workstream),
                "forge_operations": _forge_rows(workstream, tasks)}
    if state["paused"] and not on_pause_board(conn, row):
        return {"ok": True, "workstream": workstream, "paused": True, "already_paused": True,
                "decision_id": row["id"], **evidence, "board": row_board(row), "held": []}
    written = False
    if not state["paused"]:
        row, written = record_pause_once(
            PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
            why=_why(f"Paused workstream {workstream}", why), evidence=evidence, result="paused")
    try:
        held = hold_cards(conn, workstream, str(row["id"]))
    except Exception as exc:  # the row stands, so the creation gate is closed; only the owner re-applies the hold
        return _refused(workstream, f"The pause {row['id']} is recorded, so Factonio creates no Card, but holding the "
                        f"queued Cards failed ({exc}); run `hermes factonio pause {workstream}` again.",
                        paused=True, decision_id=row["id"])
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": not written,
            "decision_id": row["id"], **evidence, "held": held, "not_held": NOT_HELD.format(workstream=workstream)}


# --- resume facts ----------------------------------------------------------------------------------------------------


def _evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = row.get("evidence")
    return raw if isinstance(raw, Mapping) else {}


def _canonical_repo(value: Any, workstream_repo: str) -> Optional[str]:
    """One spelling per registered Repository (its ``repo``), so a slug and an ``owner/name`` target compare equal."""
    spec = str(value or workstream_repo or "")
    entry = facade().get_repo(spec) if spec else None
    return str(entry.get("repo") or entry.get("slug")) if entry is not None else (spec or None)


def live_head(target: Any, workstream_repo: str) -> Optional[str]:
    """The branch head ``target`` points at right now (local branch or forge Change), else ``None``."""
    from ..repos.forge import entry_checkout, inspect_forge_change
    from ..repos.git_ops import verify_commit

    if not isinstance(target, Mapping) or not target:
        return None
    entry = facade().get_repo(str(target.get("repo") or workstream_repo))
    try:
        if target.get("branch") and entry is not None:
            checkout = entry_checkout(entry)
            return verify_commit(checkout, f"refs/heads/{target['branch']}") if checkout else None
        if target.get("number") is not None and entry is not None:
            return inspect_forge_change(entry, target["number"]).head_sha
    except Exception:
        return None
    return None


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


def _held_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], heads: _Heads) -> dict[str, Any]:
    from ..metrics import card_expected_head

    phase = classify_phase(dict(task))
    fact: dict[str, Any] = {"card_id": str(task["id"]), "phase": phase, "target_head": None, "current_head": None}
    if phase in HEAD_BOUND_PHASES:
        pr, local = card_targets(dict(task), runs)
        target = local or pr
        fact["target_head"] = local.get("head_sha") if local is not None else card_expected_head(task)
        fact["current_head"] = heads(target)
    return fact


def _build_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], heads: _Heads) -> dict[str, Any]:
    pr, local = card_targets(dict(task), runs)
    target = local or pr or {}
    return {"card_id": str(task["id"]), "branch": target.get("branch"), "pr_number": target.get("number"),
            "base_branch": target.get("base_branch"), "repo": _canonical_repo(target.get("repo"), heads.repo),
            "unit": parse_unit_slug(task.get("body")), "current_head": heads(target)}


def _rounds(workstream: str, tasks: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The identity (repository, target, Unit, head) of every Verification round of ``workstream`` whose required
    Cards (`round_card_ids`) all exist and are live. A ``spawn_verify`` row is recorded only after the round's Cards
    exist, so a round interrupted part-way has none and stays due."""
    live = {str(t["id"]) for t in tasks}
    out = []
    for row in query_decisions_by_name("spawn_verify", workstream=workstream):
        ev = _evidence(row)
        ids = round_card_ids(ev)
        if ids is not None and all(i in live for i in ids):
            out.append({"repo": _canonical_repo(row.get("repo_slug"), repo), "branch": ev.get("branch"),
                        "pr_number": ev.get("pr_number"), "unit": ev.get("unit"), "head_sha": ev.get("head_sha")})
    return out


def _mv_failed(workstream: str) -> list[dict[str, Any]]:
    rows = query_decisions_by_name("mechanical_verify", workstream=workstream)
    return [{"head_sha": _evidence(r).get("head_sha"), "unit": _evidence(r).get("unit")}
            for r in rows if r.get("result") == "fail"]


def _resume_facts(conn: sqlite3.Connection, workstream: str) -> dict[str, Any]:
    """Every fact `resume_plan` needs, read now from the board, the Decision Trail and git."""
    tasks = workstream_tasks(conn, workstream)
    runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    by_id = {str(t["id"]): t for t in tasks}
    heads = _Heads(repo_slug(workstream))
    builds = newest_builds([{**t, "unit": parse_unit_slug(t.get("body"))} for t in work_cards(tasks)
                            if classify_phase(dict(t)) == "build"])
    return {"held": [_held_fact(by_id[i], list(runs.get(i) or []), heads) for i in held_ids(conn, tasks)],
            "builds": [_build_fact(b, list(runs.get(b["id"]) or []), heads) for b in builds],
            "verified": _rounds(workstream, tasks, heads.repo), "mv_failed": _mv_failed(workstream),
            "blocked": [{"card_id": str(t["id"]), "block_reason": block_reason(conn, t["id"])}
                        for t in work_cards(tasks) if t["status"] == "blocked"],
            "pending_decisions": _pending_decisions(workstream)}


def _plan(conn: sqlite3.Connection, workstream: str) -> dict[str, Any]:
    """`resume_plan` over facts read now; when the state is known, held Cards for a moved head are archived."""
    from hermes_cli import kanban_db

    try:
        plan = resume_plan(_resume_facts(conn, workstream))
    except (sqlite3.Error, OSError, ValueError) as exc:
        return {"state_unknown": True, "unknown": [f"the resume facts cannot be read ({exc})"]}
    if not plan["state_unknown"]:
        for item in plan["invalidated"]:
            kanban_db.archive_task(conn, item["card_id"])
    return plan


# --- resume ----------------------------------------------------------------------------------------------------------


def resume_lock(board: Optional[str], workstream: str) -> Any:
    """Serializes one Workstream's resumes end to end (a second resume waits, then finds the first one's work). Taken
    before the board lock and never inside it."""
    db = resolve_kanban_db_path(board)
    return kanban_spawn_lock(db.with_name(f"{db.name}.resume-{workstream}"))


def _missing_reviewers(res: Mapping[str, Any]) -> list[str]:
    raw = res.get("specialists")
    roster: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return [str(r.get("id")) for r in roster.get("reviewers") or []
            if isinstance(r, Mapping) and r.get("role") == "required" and not r.get("card_id")]


def _start(workstream: str, pause_id: str, item: Mapping[str, Any], board: Optional[str]
           ) -> tuple[list[dict[str, Any]], Optional[str]]:
    """``(started Cards, why it is not finished or None)`` for one due Verification; every gate stays in
    `spawn_verification_pair`, which creates its Cards under the hold Card (``resume_of``)."""
    target: dict[str, Any] = ({"pr_number": item["pr_number"]} if item.get("pr_number") is not None else
                              {"branch": item["branch"], "head_sha": item["head_sha"],
                               "base_branch": item.get("base_branch")})
    try:
        res = facade().spawn_verification_pair(str(item.get("repo") or ""), workstream, impl_card_id=item["card_id"],
                                               unit=item.get("unit"), board=board, resume_of=pause_id, **target)
    except Exception as exc:  # nothing is final: the Verification stays due for the owner's next resume
        return [], f"Verification for build {item['card_id']} was not created: {exc}"
    if res.get("ok") is not True:
        why = res.get("error") or res.get("blocked_by") or "no Verification Card was created"
        return [], f"Verification for build {item['card_id']} is waiting: {why}"
    started = [{"card_id": c, "phase": p} for c, p in ((res.get("verify_code_task_id"), "verify-code"),
                                                       (res.get("verify_behavior_task_id"), "verify-behavior")) if c]
    missing = _missing_reviewers(res)
    return started, (f"Verification for build {item['card_id']} is missing required reviewer(s) "
                     f"{', '.join(missing)}" if missing else None)


def resume_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                      ) -> dict[str, Any]:
    """Resume one paused Workstream from the state it is in now (owner-only, exactly once).

    Reads held Cards, branch heads, due Verification and pending decisions afresh; refuses (``blocked_by:
    "state_unknown"``, still paused) when any cannot be read. Archives held Cards for a commit that is no longer the
    branch head, creates each due Verification once under the hold Card, then, only when nothing is left, releases the
    hold, unblocks the Cards the pause stopped and records one ``resume_workstream`` row. Otherwise it returns ``ok:
    false``, ``paused: true``, ``resume_incomplete: true`` and ``incomplete`` and records nothing; only the owner's
    next resume continues it. Approves nothing. A repeat returns ``already_resumed: true`` with the same decision."""
    refusal, clean_why = _preflight(workstream, why, "resume")
    if refusal is not None:
        return refusal
    try:
        with resume_lock(board, workstream):
            return _resume(workstream, clean_why, actor, board)
    except CardStateUnknown as exc:
        return _state_unknown(workstream, f"Resume refused; the workstream stays paused: {exc}")


def _resume(workstream: str, why: Optional[str], actor: str, board: Optional[str]) -> dict[str, Any]:
    with board_lock(board), open_board(board) as conn:
        done, row, plan = _prepare(conn, workstream)
    if done is not None:
        return done
    started: list[dict[str, Any]] = []
    notes: dict[str, str] = {}
    for item in plan["start"]:  # outside the board lock: Mechanical Verification is slow and takes the lock itself
        cards, note = _start(workstream, str(row["id"]), item, board)
        started.extend(cards)
        if note is not None:
            notes[str(item["card_id"])] = note
    with board_lock(board), open_board(board) as conn:
        return _finish(conn, workstream, row, plan, started, notes, why, actor)


def _prepare(conn: sqlite3.Connection, workstream: str) -> tuple[Optional[dict[str, Any]], Any, Any]:
    """Under the board lock: ``(final result, None, None)`` when there is nothing to resume here, else ``(None, pause
    row, plan)`` with stale held Cards archived and the hold Card present for the Verification to create."""
    state = read_state(conn, workstream)
    row = state["decision"]
    if not state["paused"]:
        return _already_resumed(workstream, row), None, None
    if not on_pause_board(conn, row):
        return _refused(workstream, f"Resume refused; the workstream stays paused: its pause {row['id']} holds board "
                        f"{row_board(row)}; run `hermes factonio resume {workstream}` on that board.",
                        paused=True), None, None
    plan = _plan(conn, workstream)
    if plan["state_unknown"]:
        raise CardStateUnknown("; ".join(plan["unknown"]), workstream)
    if plan["start"]:
        ensure_hold(conn, workstream, str(row["id"]))
    return None, row, plan


def _finish(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any], first: Mapping[str, Any],
            started: list[dict[str, Any]], notes: dict[str, str], why: Optional[str], actor: str) -> dict[str, Any]:
    """Under the board lock: recompute the plan and release only when nothing is still due."""
    state = read_state(conn, workstream)
    if not state["paused"] or str(state["decision"]["id"]) != str(row["id"]):
        plan: dict[str, Any] = {"start": [], "unknown": ["the pause changed while this resume ran"], "released": [],
                                "invalidated": [], "next_steps": [], "pending_decisions": first["pending_decisions"]}
    else:
        plan = _plan(conn, workstream)
    incomplete = [*plan["unknown"], *(notes.get(str(s["card_id"])) or f"Verification for build {s['card_id']} is "
                                      "still due" for s in plan.get("start") or [])]
    invalidated = list({i["card_id"]: i for i in [*first["invalidated"], *plan.get("invalidated", [])]}.values())
    result = {"workstream": workstream, "decision_id": row["id"], "invalidated": invalidated, "started": started,
              "pending_decisions": plan.get("pending_decisions", first["pending_decisions"]),
              "next_steps": list(plan.get("next_steps") or first["next_steps"])}
    if incomplete:
        return {"ok": False, "paused": True, "already_resumed": False, "resume_incomplete": True,
                "incomplete": incomplete, "released": [], "unblocked": [], **result,
                "error": f"Resume incomplete; the workstream stays paused: {'; '.join(incomplete)}. Run "
                         f"`hermes factonio resume {workstream}` again."}
    released = list(plan["released"])
    unblocked = release_holds(conn, workstream, summary=f"Workstream {workstream} resumed (pause {row['id']})")
    evidence = {"pause_decision_id": row["id"], "board": row_board(row) or board_file(conn), "released": released,
                "invalidated": invalidated, "started": started, "unblocked": unblocked,
                "pending_decisions": result["pending_decisions"], "next_steps": result["next_steps"]}
    resumed, written = record_pause_once(
        RESUME_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
        why=_why(f"Resumed workstream {workstream}", why), evidence=evidence, result="resumed")
    return {"ok": True, "paused": False, "already_resumed": not written, "resume_incomplete": False,
            "incomplete": [], "released": released, "unblocked": unblocked, **result, "decision_id": resumed["id"]}


def _already_resumed(workstream: str, row: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """A Workstream that is not paused: its latest resume decision (``None`` when it was never paused). Nothing is
    read from that decision's evidence and nothing changes."""
    return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": True, "resume_incomplete": False,
            "decision_id": row.get("id") if row is not None else None, "released": [], "invalidated": [],
            "started": [], "unblocked": [], "incomplete": [], "pending_decisions": _pending_decisions(workstream),
            "next_steps": []}
