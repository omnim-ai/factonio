"""The pause check of the forge writes (#476): publish, land and restack refuse while their Workstream is paused,
and refuse ``state_unknown`` while its state cannot be established.

The Workstream is the caller's explicit one, else every Workstream whose Build Card recorded the target (its branch
or Change); each is checked through the creation gate's own state read (`store_kanban.forge_gate_refusal`). Reads
only: nothing here records, holds or creates anything.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    CardStateUnknown,
    forge_gate_refusal,
    load_runs_by_task,
    open_board_ro,
    task_workstream,
)
from ..foundation.vocabulary import WORKER_PROFILE, StateUnknown
from ..verification.panel import card_targets, parse_json_dict
from ..verification.pause import build_handoff, build_target, card_phase


def _records(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: Optional[str], change: Any) -> bool:
    """Whether a Build Card recorded ``change`` (a branch name, or a Change number) of ``repo``: in its trusted stamp
    or handoff, or as its worktree branch. A Build that recorded no repository matches any, and one whose recorded
    target cannot be parsed matches too (its Workstream is then checked: fail closed)."""
    handoff = build_handoff([parse_json_dict(r.get("metadata")) for r in runs])
    try:
        pr, local = card_targets(dict(task), runs)
        target = build_target(pr, local, handoff)
    except (TypeError, ValueError):
        return True
    recorded = {str(r).lower() for r in (target["repo"], handoff.get("repo"), (pr or {}).get("repo")) if r}
    if repo is not None and recorded and repo.lower() not in recorded:
        return False
    if isinstance(change, str):
        return change in {target["branch"], handoff.get("branch"), task.get("branch_name")}
    return change in {target["pr_number"], (pr or {}).get("number"), handoff.get("pr_number")}


def recording_workstreams(repo: Optional[str], change: Any) -> list[str]:
    """Every Workstream whose Build Card (any status) recorded ``change`` of ``repo``, sorted; `CardStateUnknown`
    when the board is missing, unreadable or corrupt (a Build there may have recorded it)."""
    try:
        with open_board_ro() as conn:
            rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ? AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') "
                                "!= ''", (WORKER_PROFILE,)).fetchall()
            builds = [dict(r) for r in rows if card_phase(dict(r)) == "build"]
            runs = load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is unreadable ({exc})") from None
    return sorted({task_workstream(b) for b in builds if _records(b, list(runs.get(b["id"]) or []), repo, change)})


def forge_pause_refusal(workstream: Optional[str], repo: Optional[str], change: Any, action: str
                        ) -> Optional[dict[str, Any]]:
    """``{workstream, error}`` (plus ``blocked_by: state_unknown`` when the state cannot be established) when
    ``action`` on ``change`` of ``repo`` is refused because its Workstream is paused, else ``None``."""
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    try:
        for name in [named] if named else recording_workstreams(repo, change):
            refusal = forge_gate_refusal(name, action)
            if refusal is not None:
                return {"workstream": name, "error": refusal}
    except StateUnknown as exc:
        return {"workstream": exc.workstream or named, "error": str(exc), "blocked_by": exc.blocked_by}
    return None
