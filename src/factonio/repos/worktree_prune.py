"""`git worktree remove` failure handling for safe-worktree pruning: re-check, refusals, and the guarded fallback."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from ..foundation.git_cli import git_err
from .worktree_cards import Recheck, Refusal, fallback_refusal, live_worktree_entry

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def _is_lock_refusal(proc: subprocess.CompletedProcess[str]) -> bool:
    text = f"{proc.stderr or ''}\n{proc.stdout or ''}".lower()
    return "locked" in text or "lock reason" in text


def _handle_still_registered(
    wt: dict[str, Any],
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    list_err: Optional[str],
    recheck: Callable[[dict[str, Any], Path], Recheck],
    *,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> None:
    """Git refused (or the listing failed): report why, never override it."""
    held_as, _, kanban_error = (None, [], None) if list_err else recheck(wt, main_path)
    note_kanban_error(kanban_error)
    if held_as is not None:
        hold(wt, *held_as)
    else:
        errors.append({"path": wt["path"], "error": list_err or git_err(proc, "worktree remove")})


def _apply_fallback_refusal(
    wt: dict[str, Any],
    proc: subprocess.CompletedProcess[str],
    refusal: Refusal,
    *,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> None:
    note_kanban_error(refusal[2])
    if refusal[0] is not None:
        hold(wt, *refusal[0])
    else:
        errors.append({"path": wt["path"], "error": f"{git_err(proc, 'worktree remove')}; {refusal[1]}"})


def _remove_deregistered_leftover(
    wt: dict[str, Any],
    wt_path: Path,
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    *,
    db_path: Optional[Path],
    db_required: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> Optional[str]:
    refusal = fallback_refusal(wt_path, main_path, wt["branch"], db_path, db_required)
    if refusal is not None:
        _apply_fallback_refusal(wt, proc, refusal, hold=hold, note_kanban_error=note_kanban_error, errors=errors)
        return None
    shutil.rmtree(wt_path, ignore_errors=True)
    if wt_path.exists():
        errors.append({"path": wt["path"], "error": git_err(proc, "worktree remove")})
        return None
    return "fallback rmtree"


def _handle_failed_removal(
    wt: dict[str, Any],
    wt_path: Path,
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    recheck: Callable[[dict[str, Any], Path], Recheck],
    *,
    db_path: Optional[Path],
    db_required: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> Optional[str]:
    """Handle a refused/incomplete ``git worktree remove``; return the removal method or ``None`` to skip."""
    if _is_lock_refusal(proc):
        hold(wt, "review", "worktree is locked (git refused removal)")
        return None
    sinks: dict[str, Any] = {"hold": hold, "note_kanban_error": note_kanban_error, "errors": errors}
    current, list_err = live_worktree_entry(main_path, wt["path"])
    if list_err or current is not None:
        _handle_still_registered(wt, main_path, proc, list_err, recheck, **sinks)
        return None
    if wt_path.exists():
        return _remove_deregistered_leftover(
            wt, wt_path, main_path, proc, db_path=db_path, db_required=db_required, **sinks
        )
    return "git worktree remove"


def prune_single_candidate(
    wt: dict[str, Any],
    main_path: Path,
    recheck: Callable[[dict[str, Any], Path], Recheck],
    *,
    db_path: Optional[Path],
    db_required: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    removed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    prune_missing: Callable[..., None],
) -> bool:
    """Re-check and remove one ``safe`` candidate; returns whether ``git worktree remove`` was attempted. A candidate
    whose path is gone (only its admin dir is left) goes to ``prune_missing`` (the targeted pruner)."""
    wt_path = Path(wt["path"])
    held_as, dropped_scratch, kanban_error = recheck(wt, main_path)
    note_kanban_error(kanban_error)
    if held_as is not None:
        hold(wt, *held_as)
        return False
    if not os.path.lexists(wt_path):  # only the admin dir is left: targeted prune, never --force
        prune_missing(wt, main_path, hold=hold, removed=removed, errors=errors)
        return True
    if wt.get("exists") is False:  # audited missing, restored since: never `--force` over unaudited contents
        hold(wt, "review", "worktree changed since audit: its missing directory reappeared")
        return False
    proc = _facade._run_git(["worktree", "remove", "--force", str(wt_path)], cwd=main_path, timeout=120)
    method: Optional[str] = "git worktree remove"
    if proc.returncode != 0 or wt_path.exists():
        method = _handle_failed_removal(
            wt, wt_path, main_path, proc, recheck, db_path=db_path, db_required=db_required,
            hold=hold, note_kanban_error=note_kanban_error, errors=errors,
        )
    if method is not None:
        removed.append({
            "path": wt["path"], "branch": wt["branch"], "size_bytes": wt["size_bytes"],
            "size_human": wt["size_human"], "size_exact": wt["size_exact"], "method": method,
            "dropped_scratch": dropped_scratch,
        })
    return True
