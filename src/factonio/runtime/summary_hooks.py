"""Kanban observer hooks that queue opt-in `factonio_summary` attention summaries (Domain Operations layer thin adapter).

`kanban_task_blocked`, `kanban_task_completed` (only a `reject` / `inconclusive` Code Check or Behavior Check
verdict) and `on_kanban_worker_exited` (crash, timeout or `triage`) enqueue one `card_attention` row keyed by
the card id; `on_kanban_dispatch_tick` kicks the background drainer, `on_arena_spawned` (an `arena` spawn listener)
names new Arena cards, and `on_arena_evaluated` (an `arena` evaluate listener) queues `card_attention` for the
cards of a `needs_attention` Arena. Every handler ignores non-``factonio``
cards, returns before touching `kanban.db` while no `summary` model is configured anywhere, reads `kanban.db`
read-only, and swallows every exception so a hook can never break Kanban.
"""

from __future__ import annotations

import logging
from contextlib import closing
from typing import Any, Mapping, Optional

from ..config.config import WORKER_PROFILE, list_repos
from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from ..summaries import enqueue_best_effort, kick_drainer_if_pending, resolve_explicit_summary_model
from ..foundation.vocabulary import scrub_public

logger = logging.getLogger("factonio.summary_hooks")

ATTENTION_VERDICTS = frozenset({"reject", "inconclusive"})
ARENA_FAILED_STATUSES = frozenset({"failed", "cancelled"})
# `exit_kind` values of a worker that exited without a failure.
CLEAN_EXIT_KINDS = frozenset({"clean_exit", "rate_limited"})
_TASK_COLUMNS = ("id", "title", "status", "workstream", "assignee", "skills", "result", "block_kind",
                 "last_failure_error")


def _summary_enabled_anywhere() -> bool:
    """True when the global or any repository `summary` model is explicitly configured."""
    if resolve_explicit_summary_model(None) is not None:
        return True
    return any(resolve_explicit_summary_model(slug) is not None for slug in list_repos())


def _load_task(task_id: str, board: Optional[str]) -> Optional[dict[str, Any]]:
    """The card row, read-only; ``None`` when missing or unreadable."""
    conn = open_kanban_ro(resolve_kanban_db_path(board))
    if conn is None:
        return None
    with closing(conn):
        cols = select_list(_TASK_COLUMNS, table_columns(conn, "tasks"))
        row = conn.execute(f"SELECT {cols} FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return dict(row)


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
    from ..verification.panel import classify_phase
    from .watchdog import repo_slug_for_workstream

    slug = repo_slug_for_workstream(task.get("workstream"), sorted(list_repos()))
    payload = {"event": event, **fields}
    if "phase" not in fields:
        payload.update(title=task.get("title"), phase=classify_phase(dict(task)))
    return enqueue_best_effort("card_attention", str(task["id"]), payload, repo_slug=slug)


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
    if task is None:
        return None
    from ..ledger import read
    from ..verification.review_record import assigned_check

    if not task.get("workstream") or not (assigned := assigned_check(read(task["workstream"]), task["id"])):
        return None
    check = assigned[1]
    verdict = check.verdict
    if verdict not in ATTENTION_VERDICTS:
        return None
    title = f"{check.lane.title()} Check"
    label = "rejected" if verdict == "reject" else "inconclusive"
    summary = f"{title}: {label}." + (" Reported after the next Build started." if check.late else "")
    return _enqueue_card_attention(task, "verdict", title=title, phase=f"verify-{check.lane}", verdict=verdict,
                                   summary=summary)


def _worker_exited(kwargs: Mapping[str, Any]) -> Optional[str]:
    failed = kwargs.get("exit_kind") not in CLEAN_EXIT_KINDS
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
    if event.get("new_workstream"):
        enqueue_best_effort("workstream_name", event.get("workstream"), {"title": title, "request": request},
                            repo_slug=slug)
    for task_id, role in event.get("cards") or []:
        enqueue_best_effort("card_name", task_id,
                            {"title": title, "phase": event.get("target"), "role": role, "request": request},
                            repo_slug=slug)


def _arena_attention_cards(arena: Mapping[str, Any]) -> list[tuple[Any, str, Any]]:
    """``(task_id, role, status)`` of the cards a `needs_attention` Arena is about: its failed or cancelled
    cards, else the judge (a done judge without a trusted synthesis), else every candidate."""
    judge = arena.get("judge") or None
    candidates = [(c.get("task_id"), "arena candidate", c.get("status")) for c in arena.get("candidates") or []]
    judges = [(judge.get("task_id"), "arena judge", judge.get("status"))] if judge else []
    failed = [card for card in candidates + judges if card[2] in ARENA_FAILED_STATUSES]
    return failed or judges or candidates


def on_arena_evaluated(event: Mapping[str, Any]) -> None:
    """`arena.add_evaluate_listener` observer: one opt-in `card_attention` per actionable card of a
    `needs_attention` Arena (failed / cancelled card, or an untrusted judge outcome)."""
    if event.get("status") != "needs_attention":
        return
    advisories = [scrub_public(a) for a in event.get("advisories") or [] if isinstance(a, str)]
    for task_id, role, status in _arena_attention_cards(event):
        enqueue_best_effort("card_attention", task_id,
                            {"event": "arena_needs_attention", "title": event.get("title"), "phase": event.get("target"),
                             "role": role, "status": status, "arena_status": "needs_attention",
                             "advisories": advisories},
                            repo_slug=event.get("repo_slug"))


def on_dispatch_tick_drain(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: non-blocking drainer kick when due `pending` rows exist."""
    if kwargs.get("dry_run"):
        return
    try:
        kick_drainer_if_pending()
    except Exception as exc:
        logger.debug("factonio summary drainer kick skipped: %s", exc)
