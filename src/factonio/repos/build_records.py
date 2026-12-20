"""The Build Card records that locate a Change for the forge gates (the pause gate, #476; absorbed stacks, #620): the
board's worker Build Cards with their runs, and the target each one recorded. Reads only; every caller keeps its own
failure policy.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro
from ..foundation.vocabulary import WORKER_PROFILE
from ..verification.panel import card_targets, parse_json_dict
from ..verification.pause import build_handoff, build_target, card_phase


def worker_builds(*, scoped: bool = False) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Every worker Build Card (any status; with any Workstream, or none unless ``scoped``), oldest first, and its
    runs by Card id; `sqlite3.Error` / `OSError` when the board cannot be read."""
    scope = f" AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') != ''" if scoped else ""
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ?{scope} ORDER BY created_at ASC, rowid ASC",
                            (WORKER_PROFILE,)).fetchall()
        builds = [dict(r) for r in rows if card_phase(dict(r)) == "build"]
        return builds, load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}


def board_builds() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """`worker_builds` of a Workstream: Cards whose Workstream is NULL or empty are left out."""
    return worker_builds(scoped=True)


def run_handoffs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every run's recorded handoff (its metadata object, ``{}`` when unreadable), oldest first."""
    return [parse_json_dict(r.get("metadata")) for r in runs]


def readable_handoffs(runs: list[dict[str, Any]]) -> list[Optional[dict[str, Any]]]:
    """`run_handoffs`, keeping what cannot be read: ``None`` for a recorded, non-blank metadata value that is not a
    JSON object (malformed JSON, an array, a string, ...); ``{}`` only when nothing was recorded."""
    return [_handoff(r.get("metadata")) for r in runs]


def _handoff(raw: Any) -> Optional[dict[str, Any]]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def recorded_target(task: Mapping[str, Any], runs: list[dict[str, Any]], *, free_text: bool = True
                    ) -> tuple[Mapping[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """``(newest handoff, Change reference, target)`` a Build Card recorded (`build_handoff`, `card_targets`,
    `build_target`); `TypeError` / `ValueError` when its recorded target cannot be parsed. Without ``free_text`` only
    structured records count: a Change reference in the Card's title, body or result is never read, while its
    header still stamps a local target."""
    handoff = build_handoff(run_handoffs(runs))
    pr, local = card_targets(dict(task), runs) if free_text else card_targets({}, runs, header=task.get("body"))
    return handoff, pr, build_target(pr, local, handoff)
