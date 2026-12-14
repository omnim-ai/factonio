"""Pause reconciliation and the owner's resume finish.

Dispatch ticks and Card completions only keep Workstreams held (`reconcile_holds`): a paused one, or one whose resume
is incomplete. They never finish a resume. The owner's resume (`orchestrator.pause_actions`) writes its Trail row while
its hold Card is still open, then finishes (`finish_resume`): it starts the planned missing Verification, and only once
every planned start is settled does it unblock pause-owned blocks and complete the hold. Until then the open hold marks
the Workstream `Resume incomplete` and every gate refuses as if paused; running resume again finishes what is left.
Every start is revalidated (still resumed, Build still done, head unchanged, not yet settled, no complete round at that
identity) by the pure core (`verification.pause.recovery_starts`) under the Workstream's resume lock. A round counts as
started only when all its required Cards exist (`complete_rounds`); a repeat creates only the Cards an interrupted round
is missing (its Cards are keyed by the resume). The board lock is never held while Verification starts (it takes it).
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, kanban_spawn_lock
from ..foundation.store_kanban import load_runs_by_task, resolve_kanban_db_path
from ..trail import query_decisions_by_name, workstream_repos_from_trail
from ..trail.pause import all_latest_pause_rows
from ..verification.panel import card_targets, parse_unit_slug
from ..verification.pause import recovery_starts, round_card_ids, start_outcome
from .common import facade
from .pause import (
    board_lock,
    card_workstream,
    hold_cards,
    hold_ids,
    holding_decision,
    hook_board,
    latest_state,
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
    """The Verification identity fields of a Build Card (`verification.pause.verification_key`)."""
    pr, local = card_targets(dict(task), runs)
    target = local or pr or {}
    return {"card_id": str(task["id"]), "branch": target.get("branch"), "pr_number": target.get("number"),
            "base_branch": target.get("base_branch"), "repo": _canonical_repo(target.get("repo"), repo),
            "unit": parse_unit_slug(task.get("body")), "target": target}

def complete_rounds(workstream: str, tasks: list[dict[str, Any]], repo: str) -> list[dict[str, Any]]:
    """The identity (repository, target, Unit, head) of every Verification round of ``workstream`` whose required
    Cards (`round_card_ids`) all exist and are live. A ``spawn_verify`` row is recorded only after the round's Cards
    exist, so a round interrupted part-way has none and stays due."""
    live = {str(t["id"]) for t in tasks}
    out = []
    for row in query_decisions_by_name("spawn_verify", workstream=workstream):
        ev = evidence_of(row)
        ids = round_card_ids(ev)
        if ids is not None and all(i in live for i in ids):
            out.append({"repo": _canonical_repo(row.get("repo_slug"), repo), "branch": ev.get("branch"),
                        "pr_number": ev.get("pr_number"), "unit": ev.get("unit"), "head_sha": ev.get("head_sha")})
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
            "done_builds": list(builds), "live_heads": heads, "verified": complete_rounds(workstream, tasks, repo)}

def _paused_or_unknown(workstream: str) -> bool:
    try:
        return bool(latest_state(workstream)["paused"])
    except Exception:  # an unreadable Trail is no proof of a final refusal
        return True

def _spawn(workstream: str, row_id: Any, item: Mapping[str, Any], board: Optional[str]
           ) -> tuple[str, Mapping[str, Any]]:
    """``(start_outcome, result)`` of one start of resume ``row_id``; every gate stays in `spawn_verification_pair`."""
    target: dict[str, Any] = ({"pr_number": item["pr_number"]} if item.get("pr_number") is not None else
                              {"branch": item["branch"], "head_sha": item["head_sha"],
                               "base_branch": item.get("base_branch")})
    try:
        res = facade().spawn_verification_pair(str(item.get("repo") or ""), workstream, impl_card_id=item["card_id"],
                                               unit=item.get("unit"), board=board, resume_of=str(row_id), **target)
    except ValueError as exc:  # a validation refusal is final, unless a pause (or unreadable Trail) raced in
        return ("retry" if _paused_or_unknown(workstream) else "refused"), {"error": str(exc)}
    except Exception as exc:  # any other failure (I/O, forge, a crash mid-round) stays due for the next resume
        return "retry", {"error": str(exc)}
    return start_outcome(res), res

def _start_note(card_id: Any, outcome: str, res: Mapping[str, Any]) -> str:
    why = res.get("error") or res.get("blocked_by") or "no Verification Card was created"
    if outcome == "refused":
        return f"Verification for build {card_id} was refused: {why}; nothing retries it."
    return f"Verification for build {card_id} is waiting: {why}; run resume again to retry."

def _start_verification(workstream: str, row: Mapping[str, Any], board: Optional[str]
                        ) -> tuple[list[dict[str, Any]], list[str]]:
    """Start the resume row's planned Verification that is still due, revalidated against the live board, Trail and
    branch heads under the Workstream's resume lock (a concurrent finisher waits, then finds the round). Only a
    complete round, a final refusal or a settled verdict is marked; anything else stays due for the next resume."""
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
            outcome, res = _spawn(workstream, row.get("id"), item, board)
            if outcome != "retry":
                _mark_settled(workstream, row.get("id"), str(item["card_id"]), outcome, board)
            if outcome != "started":
                notes.append(_start_note(item["card_id"], outcome, res))
                continue
            started.extend({"card_id": c, "phase": p} for c, p in (
                (res.get("verify_code_task_id"), "verify-code"), (res.get("verify_behavior_task_id"), "verify-behavior"))
                if c)
    return started, notes

def finish_resume(workstream: str, row: Mapping[str, Any], board: Optional[str]
                  ) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Finish the owner's recorded resume ``row``: start its outstanding Verification, then, once every planned start is
    settled and no newer pause exists, unblock pause-owned blocks and complete the hold Card. ``(started, notes,
    complete)``; an incomplete finish leaves the hold open (`Resume incomplete`) for the owner's next resume. Called
    without the board lock (Verification takes it)."""
    from hermes_cli.kanban_db_connect import connect_closing

    try:
        started, notes = _start_verification(workstream, row, board)
    except RuntimeError as exc:  # the hold stays open: the owner's next resume repeats the finish
        return [], [f"{exc}; run resume again."], False
    with board_lock(board), connect_closing(board=board) as conn:
        latest = latest_state(workstream)["decision"]
        if latest is None or latest.get("id") != row.get("id") or outstanding_starts(conn, workstream, row):
            return started, notes, False
        release_holds(conn, workstream, summary=f"Workstream {workstream} resumed (decision {row.get('id')})")
    return started, notes, True

def evidence_of(row: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    raw = row.get("evidence") if row is not None else None
    return raw if isinstance(raw, Mapping) else {}

def reconcile_holds(*, board: Optional[str] = None) -> dict[str, list[str]]:
    """Hold every queued Card of each Workstream that is paused or whose resume is incomplete; ``{held}`` Workstreams.
    Never finishes a resume. Idempotent, and a no-op (no lock, no board read) when no Workstream was ever paused."""
    from hermes_cli.kanban_db_connect import connect_closing

    held: list[str] = []
    latest = all_latest_pause_rows()
    if not latest:
        return {"held": held}
    with board_lock(board), connect_closing(board=board) as conn:
        for ws, row in sorted(latest.items()):
            decision_id = holding_decision(conn, ws, row)
            if decision_id is not None:
                hold_cards(conn, ws, decision_id)
                held.append(ws)
    return {"held": held}

def _reconcile_card(task_id: str, board: Optional[str]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    latest = all_latest_pause_rows()
    if not latest:
        return  # never paused: never touch the board
    with connect_closing(board=board) as conn:
        workstream = card_workstream(conn, task_id)
    if workstream in latest:
        reconcile_holds(board=board)

def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: hold the Cards a completion just made ready in a held Workstream."""
    if kwargs.get("task_id"):
        run_hook("completed", _reconcile_card, task_id=str(kwargs["task_id"]), board=hook_board(kwargs.get("board")))

def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: keep paused and resume-incomplete Workstreams held (skipped on a dry run)."""
    if not kwargs.get("dry_run"):
        run_hook("tick", reconcile_holds, board=hook_board(kwargs.get("board")))
