"""The Build Card records that locate a Change for the forge gates (the pause gate, #476; absorbed stacks, #620): the
board's worker Build Cards with their runs, the Workstreams its worker Cards establish, and the target each Build
recorded. Reads only; every caller keeps its own
failure policy.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro, task_workstream
from ..foundation.vocabulary import VERIFY_PHASES, WORKER_PROFILE
from ..verification.panel import card_targets, parse_json_dict, parse_json_object_or_none
from ..verification.pause import build_handoff, build_target, card_phase
from ..verification.preview_material import handoff_hint


def worker_builds(*, scoped: bool = False
                  ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], frozenset[str]]:
    """Every worker Build Card (any status; with any Workstream, or none unless ``scoped``), oldest first, its runs
    by Card id, and the nonempty Workstream of every worker Card of any phase, read in the same snapshot (a Card
    establishes its Workstream; it claims no Change); `sqlite3.Error` / `OSError` when the board cannot be read."""
    scope = f" AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') != ''" if scoped else ""
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ?{scope} ORDER BY created_at ASC, rowid ASC",
                            (WORKER_PROFILE,)).fetchall()
        cards = [dict(r) for r in rows]
        builds = [c for c in cards if card_phase(c) == "build"]
        workstreams = frozenset(ws for c in cards if (ws := task_workstream(c)))
        return builds, load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}, workstreams


def board_builds() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """`worker_builds` of a Workstream: Cards whose Workstream is NULL or empty are left out."""
    builds, runs, _workstreams = worker_builds(scoped=True)
    return builds, runs


def board_checks() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Every Code and Behavior Check Card that is not archived, with its runs by Card id; `sqlite3.Error` /
    `OSError` when the board cannot be read."""
    with open_board_ro() as conn:
        cards = [c for c in map(dict, conn.execute("SELECT * FROM tasks WHERE status != 'archived'"))
                 if card_phase(c) in VERIFY_PHASES]
        return cards, load_runs_by_task(conn, [c["id"] for c in cards]) if cards else {}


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
    return parse_json_object_or_none(raw)


def recorded_target(task: Mapping[str, Any], runs: list[dict[str, Any]], *, free_text: bool = True
                    ) -> tuple[Mapping[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """``(newest handoff, Change reference, target)`` a Build Card recorded (`build_handoff`, `card_targets`,
    `build_target`); `TypeError` / `ValueError` when its recorded target cannot be parsed. Without ``free_text`` only
    structured records count: a Change reference in the Card's title, body or result is never read, while its
    header still stamps a local target."""
    handoff = build_handoff(run_handoffs(runs))
    pr, local = card_targets(dict(task), runs) if free_text else card_targets({}, runs, header=task.get("body"))
    return handoff, pr, build_target(pr, local, handoff)


def recorded_preview_hint(runs: list[dict[str, Any]], *, branch: str, head_sha: str) -> Optional[str]:
    """The safe routing hint (`handoff_hint`) the governing Build's own ``runs`` recorded for exactly ``branch`` and
    ``head_sha``. Its newest handoff alone counts, never an earlier one or the Card's text; ``None`` omits it."""
    return handoff_hint(readable_handoffs(runs), branch=branch, head_sha=head_sha)
