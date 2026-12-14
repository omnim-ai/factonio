"""Pause reconciliation: hold paused Workstreams each tick and finish every resume a crash interrupted.

A resume (`orchestrator.pause_actions`) writes its Trail row while its hold Card is still open, then finishes: it
starts the planned missing Verification, unblocks pause-owned blocks and only then completes the hold. An open hold,
a remaining pause block or an unsettled planned start under a resumed Workstream marks a finish still due
(`resume_due`), and the dispatch tick or a repeated resume repeats it (a Card completion only re-holds paused
Workstreams). Every start is revalidated
(still resumed, Build still done, head unchanged, not yet settled or verified) by the pure core
(`verification.pause.recovery_starts`) under the Workstream's resume lock; only a created Card or a final refusal is
recorded on the hold Card, so it runs at most once, never for a stale head, and a pending gate is retried. The board
lock is never held while Verification starts (it takes it).
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, kanban_spawn_lock
from ..foundation.store_kanban import load_runs_by_task, resolve_kanban_db_path
from ..trail import workstream_repos_from_trail
from ..trail.pause import all_latest_pause_rows
from ..verification.panel import card_targets, classify_phase, parse_unit_slug
from ..verification.pause import pause_state, recovery_starts, start_outcome
from .common import facade
from .pause import (
    board_lock,
    card_workstream,
    hold_cards,
    hold_ids,
    hook_board,
    latest_state,
    open_hold_ids,
    open_hold_workstreams,
    pause_blocked,
    release_holds,
    run_hook,
    work_cards,
    workstream_tasks,
)

def repo_slug(workstream: str) -> str:
    try:
        return workstream_repos_from_trail([workstream]).get(workstream, "")
    except Exception:
        return ""

def _canonical_repo(value: Any, workstream_repo: str) -> Optional[str]:
    """One spelling per registered Repository (its ``repo``), so a slug and an ``owner/name`` target compare equal."""
    spec = str(value or workstream_repo or "")
    entry = facade().get_repo(spec) if spec else None
    return str(entry.get("repo") or entry.get("slug")) if entry is not None else (spec or None)

def target_head(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> tuple[Any, Optional[str]]:
    """``(target, head the Card verifies)`` of a held head-bound Card."""
    from ..metrics import card_expected_head

    pr, local = card_targets(dict(task), runs)
    if local is not None:
        return local, local.get("head_sha")
    return pr, card_expected_head(task)

def live_head(target: Any, workstream_repo: str) -> Optional[str]:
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

def target_fact(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: str) -> dict[str, Any]:
    """The Verification identity fields of a Build or Code Check Card (`verification.pause.verification_key`)."""
    pr, local = card_targets(dict(task), runs)
    target = local or pr or {}
    return {"card_id": str(task["id"]), "branch": target.get("branch"), "pr_number": target.get("number"),
            "base_branch": target.get("base_branch"), "repo": _canonical_repo(target.get("repo"), repo),
            "unit": parse_unit_slug(task.get("body")), "target": target}

def verified_checks(tasks: list[dict[str, Any]], runs: Mapping[str, Any], repo: str) -> list[dict[str, Any]]:
    """The identity of every live Code Check Card: repository, target, Unit and the head it verifies."""
    out = []
    for task in work_cards(tasks):
        if classify_phase(dict(task)) == "verify-code":
            card_runs = list(runs.get(task["id"]) or [])
            fact = target_fact(task, card_runs, repo)
            fact.pop("target")
            out.append({**fact, "head_sha": target_head(task, card_runs)[1]})
    return out

def _resume_lock(board: Optional[str], workstream: str) -> Any:
    """Serializes the Verification starts of one Workstream's resume (a second resume waits, then finds them)."""
    db = resolve_kanban_db_path(board)
    return kanban_spawn_lock(db.with_name(f"{db.name}.resume-{workstream}"))

_STARTED_MARK = "factonio-resume-started"

def _settled(conn: sqlite3.Connection, tasks: list[dict[str, Any]], row_id: Any) -> list[str]:
    """Build Card ids whose start this resume settled (started, refused, stale, gone or verified): the marks
    `_mark_settled` left on the Workstream's hold Cards. A start still pending carries no mark and stays due."""
    from hermes_cli import kanban_db

    prefix = f"{_STARTED_MARK} {row_id} "
    return [c.body[len(prefix):].split()[0] for hold in hold_ids(tasks) for c in kanban_db.list_comments(conn, hold)
            if c.body.startswith(prefix) and c.body[len(prefix):].split()]

def _mark_settled(workstream: str, row_id: Any, card_id: str, outcome: str, board: Optional[str]) -> None:
    """The durable record that this resume settled one Build's start: a comment on the newest hold Card (open or
    already completed), so a finish repeated after a crash never starts it again."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(board=board) as conn:
        for hold in hold_ids(workstream_tasks(conn, workstream))[-1:]:
            kanban_db.add_comment(conn, hold, PLUGIN_ID, f"{_STARTED_MARK} {row_id} {card_id} {outcome}")

def _planned(row: Optional[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [i for i in evidence_of(row).get("to_start") or () if isinstance(i, Mapping)] if row is not None else []

def outstanding_starts(conn: sqlite3.Connection, workstream: str, row: Optional[Mapping[str, Any]]
                       ) -> list[Mapping[str, Any]]:
    """The resume row's planned starts not yet settled. shortcut: tracked on hold Cards only, so a Workstream whose
    every hold Card was archived has none; upgrade to a Trail record if owners archive holds."""
    items = _planned(row)
    if not items or row is None:
        return []
    tasks = workstream_tasks(conn, workstream)
    if not hold_ids(tasks):
        return []
    settled = set(_settled(conn, tasks, row.get("id")))
    return [i for i in items if i.get("card_id") not in settled]

def resume_due(conn: sqlite3.Connection, workstream: str, row: Optional[Mapping[str, Any]]) -> bool:
    """A resumed Workstream still owes work: an open hold Card, a pause-owned block or an outstanding start."""
    return bool(open_hold_ids(conn, workstream) or pause_blocked(conn, workstream_tasks(conn, workstream))
                or outstanding_starts(conn, workstream, row))

def _recovery_facts(workstream: str, row: Mapping[str, Any], items: list[Mapping[str, Any]], board: Optional[str]
                    ) -> dict[str, Any]:
    from hermes_cli.kanban_db_connect import connect_closing

    latest = latest_state(workstream)["decision"]
    with connect_closing(board=board) as conn:
        tasks = workstream_tasks(conn, workstream)
        runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
        attempted = _settled(conn, tasks, row.get("id"))
    repo = repo_slug(workstream)
    builds = {str(t["id"]): t for t in work_cards(tasks) if t["status"] == "done"}
    heads = {}
    for item in items:
        build = builds.get(str(item.get("card_id")))
        if build is not None:
            target = target_fact(build, list(runs.get(build["id"]) or []), repo)["target"]
            heads[str(build["id"])] = live_head(target, repo) if target else None
    return {"still_resumed": latest is not None and latest.get("id") == row.get("id"), "attempted": attempted,
            "done_builds": list(builds),
            "live_heads": heads, "verified": verified_checks(tasks, runs, repo)}

def _paused_or_unknown(workstream: str) -> bool:
    try:
        return bool(latest_state(workstream)["paused"])
    except Exception:  # an unreadable Trail is no proof of a final refusal
        return True

def _spawn(workstream: str, item: Mapping[str, Any], board: Optional[str]) -> tuple[str, Mapping[str, Any]]:
    """``(start_outcome, result)`` of one start; every gate stays in `spawn_verification_pair`."""
    target: dict[str, Any] = ({"pr_number": item["pr_number"]} if item.get("pr_number") is not None else
                              {"branch": item["branch"], "head_sha": item["head_sha"],
                               "base_branch": item.get("base_branch")})
    try:
        res = facade().spawn_verification_pair(str(item.get("repo") or ""), workstream, impl_card_id=item["card_id"],
                                               unit=item.get("unit"), board=board, **target)
    except ValueError as exc:  # a validation refusal is final, unless a pause (or unreadable Trail) raced in
        return ("retry" if _paused_or_unknown(workstream) else "refused"), {"error": str(exc)}
    except Exception as exc:  # any other failure (I/O, forge) created nothing: the next tick retries
        return "retry", {"error": str(exc)}
    return start_outcome(res), res

def _start_note(card_id: Any, outcome: str, res: Mapping[str, Any]) -> str:
    why = res.get("error") or res.get("blocked_by") or "no Verification Card was created"
    if outcome == "refused":
        return f"Verification for build {card_id} was refused: {why}; nothing retries it."
    return f"Verification for build {card_id} is waiting: {why}; the next dispatch tick retries."

def _start_verification(workstream: str, row: Mapping[str, Any], board: Optional[str]
                        ) -> tuple[list[dict[str, Any]], list[str]]:
    """Start the resume row's planned Verification that is still due, revalidated against the live board, Trail and
    branch heads under the Workstream's resume lock (a concurrent finisher waits, then finds the Cards). Only a
    created Card, a final refusal or a settled verdict is marked; a pending gate stays due for the next tick."""
    items = _planned(row)
    started: list[dict[str, Any]] = []
    with _resume_lock(board, workstream):
        try:
            start, settled, notes = recovery_starts(items, _recovery_facts(workstream, row, items, board))
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise RuntimeError(f"the resume of {workstream} cannot be revalidated: {exc}") from None
        for done in settled:
            _mark_settled(workstream, row.get("id"), done["card_id"], done["outcome"], board)
        for item in start:
            outcome, res = _spawn(workstream, item, board)
            if outcome != "retry":
                _mark_settled(workstream, row.get("id"), str(item["card_id"]), outcome, board)
            if outcome != "started":
                notes.append(_start_note(item["card_id"], outcome, res))
                continue
            started.extend({"card_id": c, "phase": p} for c, p in (
                (res.get("verify_code_task_id"), "verify-code"), (res.get("verify_behavior_task_id"), "verify-behavior"))
                if c)
    return started, notes

def finish_resume(workstream: str, row: Optional[Mapping[str, Any]], board: Optional[str]
                  ) -> tuple[list[dict[str, Any]], list[str]]:
    """Finish a recorded resume: start its outstanding Verification, then unblock pause-owned blocks and complete the
    hold Card. Each step leaves its own durable marker until done (an unsettled start, a pause block, the open
    hold), so the next tick (or resume) repeats exactly what a crash or a pending gate left; a newer pause keeps its
    hold. Called without the board lock (Verification takes it)."""
    from hermes_cli.kanban_db_connect import connect_closing

    try:
        started, notes = _start_verification(workstream, row, board) if row is not None else ([], [])
    except RuntimeError as exc:  # the hold stays open: the next tick (or resume) repeats the finish
        return [], [f"{exc}; the next dispatch tick retries."]
    with board_lock(board), connect_closing(board=board) as conn:
        if not latest_state(workstream)["paused"]:
            release_holds(conn, workstream, summary=f"Workstream {workstream} resumed"
                          + (f" (decision {row.get('id')})" if row is not None else ""))
    return started, notes

def evidence_of(row: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    raw = row.get("evidence") if row is not None else None
    return raw if isinstance(raw, Mapping) else {}

def reconcile_holds(*, board: Optional[str] = None) -> dict[str, list[str]]:
    """Hold every queued Card of each paused Workstream, then finish each resume that still owes work (`resume_due`).
    ``{held, released}`` Workstreams; idempotent, and a no-op (no lock, no board read) when no Workstream was ever
    paused."""
    from hermes_cli.kanban_db_connect import connect_closing

    out: dict[str, list[str]] = {"held": [], "released": []}
    latest = all_latest_pause_rows()
    if not latest:
        return out
    paused = {ws: row for ws, row in latest.items() if pause_state([row])["paused"]}
    with board_lock(board), connect_closing(board=board) as conn:
        for ws, row in sorted(paused.items()):
            hold_cards(conn, ws, str(row["id"]))
            out["held"].append(ws)
        resumed = sorted({ws for ws, row in latest.items() if ws not in paused and resume_due(conn, ws, row)}
                         | (open_hold_workstreams(conn) - set(paused)))
    for ws in resumed:
        finish_resume(ws, latest.get(ws), board)
        out["released"].append(ws)
    return out

def _reconcile_card(task_id: str, board: Optional[str]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    if not any(pause_state([row])["paused"] for row in all_latest_pause_rows().values()):
        return  # nothing paused: never touch the board
    with connect_closing(board=board) as conn:
        workstream = card_workstream(conn, task_id)
    if workstream and latest_state(workstream)["paused"]:
        reconcile_holds(board=board)

def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: hold the Cards a completion just made ready in a paused Workstream."""
    if kwargs.get("task_id"):
        run_hook("completed", _reconcile_card, task_id=str(kwargs["task_id"]), board=hook_board(kwargs.get("board")))

def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: reconcile every pause and finish interrupted resumes (skipped on a dry run)."""
    if not kwargs.get("dry_run"):
        run_hook("tick", reconcile_holds, board=hook_board(kwargs.get("board")))
