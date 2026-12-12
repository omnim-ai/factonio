"""Per-read memo of the pure per-card parses a Thread Card read repeats (pure core, zero I/O).

One `kanban.db` read transaction sees exactly one task row and one run list per card id, so a card's targets,
workstream-mode stamp and each run's decoded ``metadata`` are computed once per read and shared by the page, the
workstream snapshots and the coverage cards. The memo is a plain dict owned by one read (never module state).
"""

from __future__ import annotations

from functools import partial
from typing import Any, Callable, Optional

from ..verification.panel import card_targets, parse_json_dict, parse_workstream_mode

Targets = tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]
# ``(kind, card or run id)`` -> parse result of one read.
CardMemo = dict[tuple[str, Any], Any]


def _once(memo: Optional[CardMemo], key: tuple[str, Any], compute: Callable[[], Any]) -> Any:
    if memo is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


def targets_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]) -> Targets:
    """`card_targets` resolved at most once per card per read; every caller gets its own ``pr`` / ``local_target``
    dict copies (they are embedded in, and may be stamped on, distinct card rows)."""
    pr, local = _once(memo, ("targets", task["id"]), lambda: card_targets(task, runs))
    return (None if pr is None else dict(pr), None if local is None else dict(local))


def workstream_mode_once(task: dict[str, Any], runs: list[dict[str, Any]], memo: Optional[CardMemo]
                         ) -> Optional[dict[str, Any]]:
    """`parse_workstream_mode` parsed at most once per card per read (callers only read the result)."""
    mode: Optional[dict[str, Any]] = _once(memo, ("mode", task["id"]), lambda: parse_workstream_mode(task, runs))
    return mode


def decode_run_metadata(runs_by_task: dict[str, list[dict[str, Any]]], memo: Optional[CardMemo] = None
                        ) -> dict[str, list[dict[str, Any]]]:
    """Replace each run's ``metadata`` JSON text by its `parse_json_dict` value, decoded once per run per read (every
    reader parses it through `parse_json_dict`, which returns a dict as-is); the decoded dicts are read-only."""
    for runs in runs_by_task.values():
        for run in runs:
            run["metadata"] = _once(memo, ("metadata", run["id"]), partial(parse_json_dict, run.get("metadata")))
    return runs_by_task
