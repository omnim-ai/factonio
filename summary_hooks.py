"""Kanban observer hooks that queue opt-in `factonio_summary` attention summaries (Layer 3 thin adapter).

`kanban_task_blocked`, `kanban_task_completed` (only a `reject` / `inconclusive` Code Check or Behavior Check
verdict) and `on_kanban_worker_exited` (crash, timeout or `triage`) enqueue one `card_attention` row keyed by
the card id; `on_kanban_dispatch_tick` kicks the background drainer, and `on_arena_spawned` (an `arena` spawn listener)
names new Arena cards. Every handler ignores non-``factonio``
cards, returns before touching `kanban.db` while no `summary` model is configured anywhere, reads `kanban.db`
read-only, and swallows every exception so a hook can never break Kanban.
"""

from __future__ import annotations

import logging
from contextlib import closing
from typing import Any, Mapping, Optional

from .config import WORKER_PROFILE, list_repos
from .store_kanban import load_runs_by_task, open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from .summaries import enqueue_best_effort, kick_drainer_if_pending, resolve_explicit_summary_model
from .verification import classify_phase, explicit_verify_verdict
from .vocabulary import VERIFY_PHASES, scrub_public
from .watchdog import repo_slug_for_tenant

logger = logging.getLogger("factonio.summary_hooks")

ATTENTION_VERDICTS = frozenset({"reject", "inconclusive"})
# `exit_kind` values of a worker that exited without a failure.
_CLEAN_EXIT_KINDS = frozenset({"clean_exit", "rate_limited"})
_TASK_COLUMNS = ("id", "title", "status", "tenant", "assignee", "skills", "result", "block_kind",
                 "last_failure_error")


def _summary_enabled_anywhere() -> bool:
    """True when the global or any repository `summary` model is explicitly configured."""
    if resolve_explicit_summary_model(None) is not None:
        return True
    return any(resolve_explicit_summary_model(slug) is not None for slug in list_repos())


def _load_task(task_id: str, board: Optional[str]) -> Optional[dict[str, Any]]:
    """The card row plus its runs (oldest first), read-only; ``None`` when missing or unreadable."""
    conn = open_kanban_ro(resolve_kanban_db_path(board))
    if conn is None:
        return None
    with closing(conn):
        cols = select_list(_TASK_COLUMNS, table_columns(conn, "tasks"))
        row = conn.execute(f"SELECT {cols} FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "runs": load_runs_by_task(conn, [task_id]).get(task_id, [])}


def _factonio_task(kwargs: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The hook's Factonio card when summaries are enabled, else ``None`` (no `kanban.db` read)."""
    task_id = kwargs.get("task_id")
    if not isinstance(task_id, str) or not task_id or kwargs.get("assignee") != WORKER_PROFILE:
        return None
    if not _summary_enabled_anywhere():
        return None
    task = _load_task(task_id, kwargs.get("board"))
    if task is None or task.get("assignee") not in (None, WORKER_PROFILE):
        return None
    return task


def _enqueue_card_attention(task: Mapping[str, Any], event: str, **fields: Any) -> Optional[str]:
    slug = repo_slug_for_tenant(task.get("tenant"), sorted(list_repos()))
    payload = {"event": event, "title": task.get("title"), "phase": classify_phase(dict(task)), **fields}
    return enqueue_best_effort("card_attention", str(task["id"]), payload, repo_slug=slug, kick=False)


def _guarded(handler: Any, kwargs: Mapping[str, Any]) -> Optional[str]:
    try:
        return handler(kwargs)
    except Exception as exc:
        logger.debug("factonio summary hook %s skipped: %s", getattr(handler, "__name__", handler), exc)
        return None


def _blocked(kwargs: Mapping[str, Any]) -> Optional[str]:
    task = _factonio_task(kwargs)
    if task is None:
        return None
    return _enqueue_card_attention(task, "blocked", block_kind=task.get("block_kind"),
                                   reason=kwargs.get("reason") or task.get("result"))


def _completed(kwargs: Mapping[str, Any]) -> Optional[str]:
    task = _factonio_task(kwargs)
    if task is None or classify_phase(task) not in VERIFY_PHASES:
        return None
    verdict = explicit_verify_verdict(list(task.get("runs") or []))
    if verdict not in ATTENTION_VERDICTS:
        return None
    return _enqueue_card_attention(task, "verdict", verdict=verdict,
                                   summary=scrub_public(str(kwargs.get("summary") or "")))


def _worker_exited(kwargs: Mapping[str, Any]) -> Optional[str]:
    failed = kwargs.get("exit_kind") not in _CLEAN_EXIT_KINDS
    task = _factonio_task(kwargs)
    if task is None or not (failed or task.get("status") == "triage"):
        return None
    return _enqueue_card_attention(task, "worker_exited", exit_kind=kwargs.get("exit_kind"),
                                   exit_code=kwargs.get("exit_code"), outcome=kwargs.get("outcome"),
                                   status=task.get("status"), error=task.get("last_failure_error"))


def on_task_blocked(**kwargs: Any) -> Optional[str]:
    """`kanban_task_blocked`: summarize why the card is blocked."""
    return _guarded(_blocked, kwargs)


def on_task_completed(**kwargs: Any) -> Optional[str]:
    """`kanban_task_completed`: summarize a `reject` / `inconclusive` verify verdict only."""
    return _guarded(_completed, kwargs)


def on_worker_exited(**kwargs: Any) -> Optional[str]:
    """`on_kanban_worker_exited`: summarize a crashed or timed-out worker, or a card left in `triage`."""
    return _guarded(_worker_exited, kwargs)


def on_arena_spawned(event: Mapping[str, Any]) -> None:
    """`arena.add_spawn_listener` observer: opt-in `card_name` per candidate / judge card, plus
    `workstream_name` when the Arena started a new workstream."""
    slug, title, request = event.get("repo_slug"), event.get("title"), event.get("request")
    if event.get("new_tenant"):
        enqueue_best_effort("workstream_name", event.get("tenant"), {"title": title, "request": request},
                            repo_slug=slug)
    for task_id, role in event.get("cards") or []:
        enqueue_best_effort("card_name", task_id,
                            {"title": title, "phase": event.get("target"), "role": role, "request": request},
                            repo_slug=slug)


def on_dispatch_tick_drain(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: non-blocking drainer kick when due `pending` rows exist."""
    if kwargs.get("dry_run"):
        return
    try:
        kick_drainer_if_pending()
    except Exception as exc:
        logger.debug("factonio summary drainer kick skipped: %s", exc)
