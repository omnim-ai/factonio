"""Owner actions: pause one Workstream and resume it safely (`hermes factonio pause` / `resume`).

Both run under the board lock (`orchestrator.pause`), gather facts from the board, Decision Trail, git and the forge,
and apply only what the pure core (`verification.pause`) decides. Resume approves nothing: it releases, invalidates,
unblocks and starts Verification, and refuses (``state_unknown``) while any fact it needs cannot be read.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context, kanban_spawn_lock
from ..foundation.store_kanban import load_runs_by_task, resolve_kanban_db_path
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
from ..trail.store import iso, parse_iso
from ..verification.panel import card_targets, classify_phase, parse_unit_slug
from ..verification.pause import FORGE_DECISIONS, HEAD_BOUND_PHASES, forge_operations, resume_plan
from .common import facade
from .pause import (
    block_reason,
    board_lock,
    hold_cards,
    holdable,
    latest_state,
    release_holds,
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

def _repo_slug(workstream: str) -> str:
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
        decision, existing=existing, workstream=workstream, repo_slug=_repo_slug(workstream), phase="gate",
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
    from hermes_cli.kanban_db_connect import connect_closing

    with board_lock(board), connect_closing(board=board) as conn:
        try:
            state = latest_state(workstream)
        except (sqlite3.Error, OSError) as exc:
            return _refused(workstream, f"the Decision Trail cannot be read: {exc}")
        tasks = workstream_tasks(conn, workstream)
        if not state["paused"] and not work_cards(tasks):
            return _refused(workstream, f"unknown workstream {workstream!r}: it has no Cards")
        running = running_cards(tasks)
        evidence = {"workstream": workstream, "running": running, "held": [str(t["id"]) for t in holdable(tasks)],
                    "pending_decisions": _pending_decisions(workstream),
                    "forge_operations": _forge_rows(workstream, _sent_since(tasks))}
        row, written = state["decision"], False
        if not state["paused"]:
            row, written = record_pause_once(
                PAUSE_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
                why=_why(f"Paused workstream {workstream}", clean_why), evidence=evidence, result="paused")
        _hold_id, held = hold_cards(conn, workstream, str(row["id"]))
    return {"ok": True, "workstream": workstream, "paused": True, "already_paused": not written,
            "decision_id": row["id"], **evidence, "held": held}

def _target_head(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> tuple[Any, Optional[str]]:
    """``(target, head the Card verifies)`` of a held head-bound Card."""
    from ..metrics import card_expected_head

    pr, local = card_targets(dict(task), runs)
    if local is not None:
        return local, local.get("head_sha")
    return pr, card_expected_head(task)

def _live_head(target: Any, workstream_repo: str) -> Optional[str]:
    """The branch head ``target`` points at right now (local branch or forge Change), else ``None``."""
    from ..repos.forge import entry_checkout, inspect_forge_change

    if not isinstance(target, Mapping):
        return None
    entry = facade().get_repo(str(target.get("repo") or workstream_repo))
    try:
        if target.get("branch") and entry is not None:
            from ..repos.git_ops import verify_commit

            checkout = entry_checkout(entry)
            return verify_commit(checkout, f"refs/heads/{target['branch']}") if checkout else None
        if target.get("number") is not None and entry is not None:
            return inspect_forge_change(entry, target["number"]).head_sha
    except Exception:
        return None
    return None

def _held_facts(tasks: list[dict[str, Any]], runs: Mapping[str, Any], repo: str) -> list[dict[str, Any]]:
    """Every queued Card (linked under a hold Card or not: a crash may have left one unlinked)."""
    out = []
    for task in holdable(tasks):
        phase = classify_phase(dict(task))
        fact: dict[str, Any] = {"card_id": str(task["id"]), "phase": phase, "target_head": None, "current_head": None}
        if phase in HEAD_BOUND_PHASES:
            target, fact["target_head"] = _target_head(task, list(runs.get(task["id"]) or []))
            fact["current_head"] = _live_head(target, repo)
        out.append(fact)
    return out

def _build_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: str) -> dict[str, Any]:
    pr, local = card_targets(dict(task), runs)
    target = local or pr or {}
    return {"card_id": str(task["id"]), "branch": target.get("branch"), "pr_number": target.get("number"),
            "base_branch": target.get("base_branch"), "repo": target.get("repo") or repo,
            "unit": parse_unit_slug(task.get("body")), "current_head": _live_head(target, repo) if target else None}

def _verified_heads(tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> list[str]:
    heads = []
    for task in work_cards(tasks):
        if classify_phase(dict(task)) == "verify-code":
            heads.append(_target_head(task, list(runs.get(task["id"]) or []))[1])
    return [h for h in heads if h]

def _resume_facts(conn: sqlite3.Connection, workstream: str, paused_at: str) -> dict[str, Any]:
    tasks = workstream_tasks(conn, workstream)
    runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    repo = _repo_slug(workstream)
    since = int(parse_iso(paused_at).timestamp())  # Kanban stamps whole seconds
    builds = [t for t in work_cards(tasks) if classify_phase(dict(t)) == "build" and t["status"] == "done"
              and (t.get("completed_at") or 0) >= since]
    return {"readable": True, "held": _held_facts(tasks, runs, repo),
            "finished_builds": [_build_fact(b, list(runs.get(b["id"]) or []), repo) for b in builds],
            "verified_heads": _verified_heads(tasks, runs),
            "blocked": [{"card_id": str(t["id"]), "block_reason": block_reason(conn, t["id"])}
                        for t in work_cards(tasks) if t["status"] == "blocked"],
            "pending_decisions": _pending_decisions(workstream)}

def _invalidate(conn: sqlite3.Connection, plan: Mapping[str, Any]) -> None:
    from hermes_cli import kanban_db

    for item in plan["invalidated"]:
        kanban_db.archive_task(conn, item["card_id"])

def _resume_lock(board: Optional[str], workstream: str) -> Any:
    """Serializes the Verification starts of one Workstream's resume (a second resume waits, then finds them)."""
    db = resolve_kanban_db_path(board)
    return kanban_spawn_lock(db.with_name(f"{db.name}.resume-{workstream}"))

def _start_verification(workstream: str, start: list[Mapping[str, Any]], board: Optional[str]
                        ) -> tuple[list[dict[str, Any]], list[str]]:
    """Start each planned Verification once; a head a live Code Check already targets is skipped."""
    from hermes_cli.kanban_db_connect import connect_closing

    started: list[dict[str, Any]] = []
    notes: list[str] = []
    with _resume_lock(board, workstream):
        with connect_closing(board=board) as conn:
            tasks = workstream_tasks(conn, workstream)
            verified = set(_verified_heads(tasks, load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}))
        for item in start:
            if item.get("head_sha") in verified:
                continue
            target: dict[str, Any] = ({"pr_number": item["pr_number"]} if item.get("pr_number") is not None else
                                      {"branch": item["branch"], "head_sha": item["head_sha"],
                                       "base_branch": item.get("base_branch")})
            try:
                res = facade().spawn_verification_pair(str(item.get("repo") or ""), workstream, impl_card_id=item["card_id"],
                                              unit=item.get("unit"), board=board, **target)
            except Exception as exc:
                notes.append(f"Verification for build {item['card_id']} did not start: {exc}")
                continue
            if res.get("ok"):
                started.extend({"card_id": c, "phase": p} for c, p in (
                    (res.get("verify_code_task_id"), "verify-code"), (res.get("verify_behavior_task_id"), "verify-behavior"))
                    if c)
            else:
                notes.append(f"Verification for build {item['card_id']} is blocked: {res.get('error') or res.get('blocked_by')}")
    return started, notes

def _evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = row.get("evidence")
    return raw if isinstance(raw, Mapping) else {}

def _resume_result(workstream: str, row: Mapping[str, Any], already: bool, started: list[dict[str, Any]],
                   notes: list[str]) -> dict[str, Any]:
    ev = _evidence(row)
    return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": already,
            "decision_id": row.get("id"), "released": list(ev.get("released") or []),
            "invalidated": list(ev.get("invalidated") or []), "started": started,
            "unblocked": list(ev.get("unblocked") or []), "pending_decisions": ev.get("pending_decisions") or 0,
            "next_steps": [*(ev.get("next_steps") or []), *notes]}

def _locked_resume(workstream: str, why: Optional[str], actor: str, board: Optional[str]
                   ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]], bool]:
    """Steps 1-6 under `kanban_spawn_lock`: ``(refusal, resume row, written)``."""
    from hermes_cli.kanban_db_connect import connect_closing

    with board_lock(board), connect_closing(board=board) as conn:
        try:
            state = latest_state(workstream)
            if not state["paused"]:
                if state["decision"] is not None:
                    release_holds(conn, workstream, summary=f"Workstream {workstream} resumed")
                return None, state["decision"], False
            plan = resume_plan(_resume_facts(conn, workstream, str(state["decision"]["ts"])))
        except (sqlite3.Error, OSError, ValueError) as exc:
            plan = {"state_unknown": True, "unknown": [str(exc)]}
        if plan["state_unknown"]:
            return _refused(workstream, "Resume refused; the workstream stays paused: " + "; ".join(plan["unknown"]),
                            blocked_by="state_unknown", paused=True), None, False
        _invalidate(conn, plan)
        evidence = {"pause_decision_id": state["decision"]["id"], "released": plan["released"],
                    "invalidated": plan["invalidated"], "to_start": plan["start"], "unblocked": plan["unblock"],
                    "pending_decisions": plan["pending_decisions"], "next_steps": plan["next_steps"]}
        row, written = record_pause_once(
            RESUME_WORKSTREAM_DECISION, workstream=workstream, actor=actor,
            why=_why(f"Resumed workstream {workstream}", why), evidence=evidence, result="resumed")
        release_holds(conn, workstream, summary=f"Workstream {workstream} resumed (decision {row['id']})")
    return None, row, written

def resume_workstream(workstream: Any, *, why: Any = None, actor: str = "cli", board: Optional[str] = None
                      ) -> dict[str, Any]:
    """Resume one paused Workstream from the state it is actually in (owner-only, exactly once).

    Re-reads held Cards, branch heads, finished Builds and pending decisions; refuses (``blocked_by:
    "state_unknown"``, still paused) when any cannot be read. Archives held Verification for a head that moved,
    records ``resume_workstream``, completes the hold Card, unblocks Cards stopped by the pause and starts missing
    Verification for each Build that finished meanwhile. Approves nothing. A repeat finishes an interrupted resume and
    returns ``already_resumed: true`` with the same decision id."""
    refusal, clean_why = _preflight(workstream, why, "resume")
    if refusal is not None:
        return refusal
    refusal, row, written = _locked_resume(workstream, clean_why, actor, board)
    if refusal is not None:
        return refusal
    if row is None:
        return {"ok": True, "workstream": workstream, "paused": False, "already_resumed": True, "decision_id": None,
                "released": [], "invalidated": [], "started": [], "unblocked": [], "pending_decisions": 0,
                "next_steps": []}
    ev = _evidence(row)
    started, notes = _start_verification(workstream, list(ev.get("to_start") or []), board)
    return _resume_result(workstream, row, not written, started, notes)
