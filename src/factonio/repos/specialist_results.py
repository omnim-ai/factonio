"""Kanban observer hooks that record each specialist attempt's result in the Decision Trail (Domain Operations layer
thin adapter).

`kanban_task_completed` and `on_kanban_worker_exited` append one ``specialist_result`` row per ended run of a rostered
specialist Card (`repos.specialist_gate.attempt_result`), so a result stays readable after a later attempt replaced it. A
repeated notification finds the row of that Card and run and writes nothing. The rows are audit only: every gate reads
the Card itself, so a missed notification changes no decision. A handler never raises into Kanban.
"""

from __future__ import annotations

import logging
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import WORKER_PROFILE
from ..foundation.vocabulary import SPECIALIST_PHASE, SPECIALIST_RESULT_DECISION

logger = logging.getLogger("factonio.specialist_results")


def _is_specialist(db_path: Path, task_id: str) -> bool:
    from ..foundation.store_kanban import read_task_row
    from ..verification.panel_parts.stamps import classify_phase

    card = read_task_row(db_path, task_id, "id, skills")
    return card is not None and classify_phase({"skills": card.get("skills")}) == SPECIALIST_PHASE


def _record(kwargs: Mapping[str, Any]) -> Optional[str]:
    """The id of the row that now holds this run's result; ``None`` when the Card is no rostered specialist's."""
    task_id, run_id = kwargs.get("task_id"), kwargs.get("run_id")
    if not isinstance(task_id, str) or not task_id or kwargs.get("assignee") != WORKER_PROFILE:
        return None
    from .worktree_hooks import hook_db_path

    db_path = hook_db_path(kwargs.get("board"))
    if not _is_specialist(db_path, task_id):
        return None
    from ..foundation.store_kanban import open_kanban_ro
    from .specialist_gate import attempt_result
    from ..trail.decisions import log_decision_once
    from ..trail.reserved_rows import specialist_result_id

    conn = open_kanban_ro(db_path, strict=True)
    if conn is None:
        return None
    with closing(conn):
        found = attempt_result(conn, task_id, run_id if type(run_id) is int else None)
    if found is None:
        return None
    ev = found["evidence"]
    row, _ = log_decision_once(
        SPECIALIST_RESULT_DECISION, existing=lambda trail: specialist_result_id(trail, task_id, ev["run_id"]),
        workstream=found["workstream"], repo_slug=found["repo_slug"], phase="verify", card_id=task_id,
        why=f"Attempt {ev['attempt']} of specialist reviewer {ev['reviewer_id']} ended: {ev['state']}", evidence=ev,
        result=ev["state"])
    return str(row["id"])


def _guarded(event: str, kwargs: Mapping[str, Any]) -> Optional[str]:
    try:
        return _record(kwargs)
    except Exception as exc:  # a hook never breaks a Kanban transition; the gate still reads the Card
        logger.warning("factonio specialist result %s skipped: %s", event, type(exc).__name__)
        return None


def on_task_completed(**kwargs: Any) -> Optional[str]:
    """`kanban_task_completed`: the attempt's reported result."""
    return _guarded("kanban_task_completed", kwargs)


def on_worker_exited(**kwargs: Any) -> Optional[str]:
    """`on_kanban_worker_exited`: how a run without a completion ended."""
    return _guarded("on_kanban_worker_exited", kwargs)
