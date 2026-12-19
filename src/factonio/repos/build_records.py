"""The Build Card records that locate a Change for the forge gates (the pause gate, #476; absorbed stacks, #620): the
board's worker Build Cards with their runs, and the target each one recorded. Reads only; every caller keeps its own
failure policy.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro
from ..foundation.vocabulary import WORKER_PROFILE
from ..verification.panel import card_targets, parse_json_dict
from ..verification.pause import build_handoff, build_target, card_phase


def board_builds() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Every worker Build Card of a Workstream (any status), oldest first, and its runs by Card id; `sqlite3.Error` /
    `OSError` when the board cannot be read."""
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ? AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') "
                            "!= '' ORDER BY created_at ASC, rowid ASC", (WORKER_PROFILE,)).fetchall()
        builds = [dict(r) for r in rows if card_phase(dict(r)) == "build"]
        return builds, load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}


def run_handoffs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every run's recorded handoff (its metadata object, ``{}`` when unreadable), oldest first."""
    return [parse_json_dict(r.get("metadata")) for r in runs]


def recorded_target(task: Mapping[str, Any], runs: list[dict[str, Any]]
                    ) -> tuple[Mapping[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """``(newest handoff, Change reference, target)`` a Build Card recorded (`build_handoff`, `card_targets`,
    `build_target`); `TypeError` / `ValueError` when its recorded target cannot be parsed."""
    handoff = build_handoff(run_handoffs(runs))
    pr, local = card_targets(dict(task), runs)
    return handoff, pr, build_target(pr, local, handoff)
