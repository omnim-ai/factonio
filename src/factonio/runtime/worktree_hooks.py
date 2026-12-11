"""Card-exit implicit worktree housekeeping (Domain Operations layer thin adapter).

`kanban_task_completed` and `on_kanban_worker_exited` for a card assigned to the ``factonio`` profile prune dead
owned worktree registrations in every registered Repository checkout and, for a terminal (``done`` / ``archived``)
Build card, release its ``<checkout>/.worktrees/t_<hex>`` workspace through the fail-closed engine in
`repos.worktrees` (`housekeep_card_exit`). Inside the card's own worker process (``HERMES_KANBAN_TASK`` is the card)
the workspace removal is deferred to the dispatcher's later `on_kanban_worker_exited`. Hooks read `kanban.db`
read-only, make no network calls, write no trail rows, log one line to ``factonio.worktree_hooks`` and swallow every
exception so a hook can never break a Kanban transition.
"""

from __future__ import annotations

import logging
import os
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import list_repos
from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from ..foundation.vocabulary import WORKER_PROFILE
from ..repos.forge import entry_checkout
from ..repos import WorktreeCleanup, empty_cleanup, housekeep_card_exit, prune_owned_worktree_metadata
from ..verification.panel import classify_phase

logger = logging.getLogger("factonio.worktree_hooks")

TERMINAL_STATUSES = frozenset({"done", "archived"})
_TASK_COLUMNS = ("id", "title", "status", "assignee", "skills", "workspace_path")


def _load_task(task_id: str, board: Optional[str]) -> Optional[dict[str, Any]]:
    """The card row, read-only; ``None`` when missing or the board is unreadable."""
    conn = open_kanban_ro(resolve_kanban_db_path(board))
    if conn is None:
        return None
    with closing(conn):
        cols = select_list(_TASK_COLUMNS, table_columns(conn, "tasks"))
        row = conn.execute(f"SELECT {cols} FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row is not None else None


def _registered_checkouts() -> list[Path]:
    """Each distinct registered Repository checkout (resolved), in registry order."""
    seen: dict[Path, None] = {}
    for entry in list_repos().values():
        checkout = entry_checkout(entry)
        if checkout is not None:
            seen.setdefault(checkout.resolve(), None)
    return list(seen)


def _prune_registered(board: Optional[str], out: WorktreeCleanup) -> None:
    try:
        checkouts = _registered_checkouts()
    except Exception as exc:  # an unreadable registry skips the prune, never the card exit
        out["errors"].append({"worktree": None, "branch": None, "error": f"registry: {type(exc).__name__}"})
        return
    for checkout in checkouts:
        prune_owned_worktree_metadata(checkout, board=board, out=out)


def _housekeep(event: str, kwargs: Mapping[str, Any]) -> Optional[WorktreeCleanup]:
    task_id, board = kwargs.get("task_id"), kwargs.get("board")
    if not isinstance(task_id, str) or not task_id or kwargs.get("assignee") != WORKER_PROFILE:
        return None
    board = board if isinstance(board, str) and board else None
    task = _load_task(task_id, board)
    if task is None or task.get("assignee") != WORKER_PROFILE:
        return None  # unknown or foreign card: fail closed
    release = task.get("status") in TERMINAL_STATUSES and classify_phase(task) == "build"
    deferred = release and os.environ.get("HERMES_KANBAN_TASK") == task_id
    out = housekeep_card_exit(task, board=board) if release and not deferred else empty_cleanup()
    _prune_registered(board, out)
    logger.info("factonio worktree housekeeping %s %s%s: removed=%d pruned_metadata=%d held=%d errors=%d", event,
                task_id, " (workspace deferred)" if deferred else "", len(out["removed"]),
                len(out["pruned_metadata"]), len(out["held"]), len(out["errors"]))
    return out


def _guarded(event: str, kwargs: Mapping[str, Any]) -> Optional[WorktreeCleanup]:
    try:
        return _housekeep(event, kwargs)
    except Exception as exc:  # a hook never breaks a Kanban transition
        logger.warning("factonio worktree housekeeping %s skipped: %s", event, type(exc).__name__)
        return None


def on_task_completed(**kwargs: Any) -> Optional[WorktreeCleanup]:
    """`kanban_task_completed`: card-exit housekeeping (workspace removal deferred inside the card's own worker)."""
    return _guarded("kanban_task_completed", kwargs)


def on_worker_exited(**kwargs: Any) -> Optional[WorktreeCleanup]:
    """`on_kanban_worker_exited`: card-exit housekeeping in the dispatcher after the worker exited."""
    return _guarded("on_kanban_worker_exited", kwargs)
