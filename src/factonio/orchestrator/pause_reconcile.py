"""Pause reconciliation, resume facts and the owner's Verification starts.

Every pause / resume decision is taken from the Workstream's newest ``pause_workstream`` / ``resume_workstream`` row
read *after* acquiring the board lock (`orchestrator.pause.board_lock`): pause, resume, the claim hook and the
reconciliation below. A Trail read before the lock is only the "never paused" hint that keeps an unpaused board
untouched; it never decides a write. Dispatch ticks and Card completions only keep Workstreams held (`reconcile_holds`):
a paused one, or one whose resume is incomplete. They never finish a resume; only the owner's resume
(`orchestrator.pause_actions`) does, starting the Verification its plan asks for here (`start_verification`). A round
counts as started only when all its required Cards exist (`complete_rounds`); a repeat, even after another pause,
creates only the Cards an interrupted round is missing (its Cards are keyed by repository, Workstream, Unit, target,
head and lane, never by a pause or resume).
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import kanban_spawn_lock
from ..foundation.store_kanban import BoardUnavailable, open_board, resolve_kanban_db_path
from ..trail import query_decisions_by_name, workstream_repos_from_trail
from ..trail.pause import all_latest_pause_rows
from ..trail.store import parse_iso
from ..verification.panel import card_targets, parse_unit_slug
from ..verification.pause import round_card_ids, start_outcome
from .common import facade
from .pause import (
    board_lock,
    card_workstream,
    governing_row,
    hold_cards,
    holding_decision,
    hook_board,
    latest_state,
    open_hold_workstreams,
    relink_open_hold,
    run_hook,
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

def resume_lock(board: Optional[str], workstream: str) -> Any:
    """Serializes one Workstream's resumes end to end (a second resume waits, then finds the first one's work). Taken
    before the board lock and never inside it, so the two never nest the other way round."""
    db = resolve_kanban_db_path(board)
    return kanban_spawn_lock(db.with_name(f"{db.name}.resume-{workstream}"))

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

def start_verification(workstream: str, row_id: Any, starts: list[Mapping[str, Any]], board: Optional[str]
                       ) -> tuple[list[dict[str, Any]], list[str], set[tuple[str, Any]]]:
    """Start the planned Verification ``starts`` of resume ``row_id``: ``(started, notes, refused)``, ``refused``
    holding the ``(card_id, head_sha)`` a gate refused for good (only those may stay unstarted in a finished resume).
    Called without the board lock (Verification takes it and re-checks the pause there)."""
    started: list[dict[str, Any]] = []
    notes: list[str] = []
    refused: set[tuple[str, Any]] = set()
    for item in starts:
        outcome, res = _spawn(workstream, row_id, item, board)
        if outcome == "refused":
            refused.add((str(item["card_id"]), item.get("head_sha")))
        if outcome != "started":
            notes.append(_start_note(item["card_id"], outcome, res))
            continue
        started.extend({"card_id": c, "phase": p} for c, p in (
            (res.get("verify_code_task_id"), "verify-code"), (res.get("verify_behavior_task_id"), "verify-behavior"))
            if c)
    return started, notes, refused

def evidence_of(row: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    raw = row.get("evidence") if row is not None else None
    return raw if isinstance(raw, Mapping) else {}

def window_since(row: Mapping[str, Any]) -> int:
    """Epoch second from which finished Builds are owed Verification by the pause or resume ``row``: its recorded
    ``since`` (carried over an unfinished resume), else its own time. ``ValueError`` when unreadable."""
    return int(parse_iso(str(evidence_of(row).get("since") or row["ts"])).timestamp())  # Kanban stamps whole seconds

def _trail_hint() -> Optional[dict[str, Any]]:
    """Every ever-paused Workstream's newest row, ``None`` when the Trail is missing or unreadable (state_unknown)."""
    try:
        return all_latest_pause_rows()
    except (sqlite3.Error, OSError):
        return None


def reconcile_holds(*, board: Optional[str] = None) -> dict[str, list[str]]:
    """Hold every queued Card of each Workstream that is paused or whose resume is incomplete; ``{held}`` Workstreams.
    Decides from the rows read under the board lock, so a resume that finished while this tick waited is seen as
    finished. Never finishes a resume and never creates `kanban.db` or `trail.db`. Idempotent, and a no-op (no lock,
    no board read) when no Workstream was ever paused. While the Trail cannot be read (``state_unknown``), it keeps
    holding every Workstream whose hold Card is still open on the board, and decides nothing else."""
    held: list[str] = []
    if _trail_hint() == {}:  # hint only: a pause holds its own Cards under the lock
        return {"held": held}
    try:
        with board_lock(board), open_board(board) as conn:
            rows = _trail_hint()
            if rows is None:
                return {"held": [ws for ws in open_hold_workstreams(conn) if relink_open_hold(conn, ws)]}
            for ws in sorted({*rows, *open_hold_workstreams(conn)}):
                try:
                    decision_id = holding_decision(conn, ws, governing_row(conn, ws))
                except ValueError:  # an open hold the Trail lost: keep what the board holds
                    decision_id = None
                    if relink_open_hold(conn, ws):
                        held.append(ws)
                if decision_id is not None:
                    hold_cards(conn, ws, decision_id)
                    held.append(ws)
    except BoardUnavailable:
        pass  # state_unknown: nothing to hold on a board that is not there, and never create it
    return {"held": held}


def _reconcile_card(task_id: str, board: Optional[str]) -> None:
    latest = _trail_hint()
    if latest == {}:
        return  # never paused: never touch the board
    try:
        with open_board(board) as conn:
            workstream = card_workstream(conn, task_id)
    except BoardUnavailable:
        return
    if latest is None or workstream in latest:
        reconcile_holds(board=board)

def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: hold the Cards a completion just made ready in a held Workstream."""
    if kwargs.get("task_id"):
        run_hook("completed", _reconcile_card, task_id=str(kwargs["task_id"]), board=hook_board(kwargs.get("board")))

def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: keep paused and resume-incomplete Workstreams held (skipped on a dry run)."""
    if not kwargs.get("dry_run"):
        run_hook("tick", reconcile_holds, board=hook_board(kwargs.get("board")))
