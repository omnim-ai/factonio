"""A new Build's admission (Domain Operations): the plan approval of `plan_checkpoint` and, for an approved plan, its own
Design, from the board, Trail and file facts of `verification.plan_review.due_design`. Read-only. With plan approval
``auto`` no Design is waited for here and linking follows the files alone (`common.has_design_artifacts`).
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..arena.arena.manifests import runs_root
from ..config.config import live_plan_approval, resolve_design_provider
from ..foundation.confined_fs import read_confined
from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..metrics.design_decision import effective_choices
from ..trail import governing_decisions_from_trail
from ..verification.panel import classify_phase_from_card, parse_json_dict
from ..verification.panel_parts.stamps import card_header_block
from ..verification.plan_review import (
    AUTO, DesignFacts, Plan, PlanRefused, Producer, define_kind, due_design, stamped_version, ui_signal,
)
from .common import has_design_artifacts
from .plan_checkpoint import ApprovedPlan, PlanApprovalRequired, approved_plan
from .run_documents import DOCUMENT_MAX_BYTES

DESIGN_LINE = "- Approved Design directory: `"


def _design_facts(cards: Sequence[Mapping[str, Any]], runs: Mapping[str, list[dict[str, Any]]],
                  define_id: str) -> list[DesignFacts]:
    found, follows = [], False
    for card in cards:
        card_id = str(card["id"])
        follows = follows or card_id == define_id
        if classify_phase_from_card(card) != "design":
            continue
        header = card_header_block(card.get("body"))
        kind, arena_id = define_kind(header, "")
        found.append(DesignFacts(card_id, str(card["status"]), kind, arena_id,
                                 tuple((int(run["id"]), run.get("outcome")) for run in runs.get(card_id, [])),
                                 stamped_version(header), follows))
    return found


def _design_dir(workstream: str, card_id: str, created_at: int) -> Path:
    """The Workstream's ``design/`` directory when its `DESIGN.md` is a regular file written since Design Card
    ``card_id`` was created: files an earlier Design left there never pass for this one's."""
    run_dir = runs_root() / safe_workstream_dirname(workstream)
    path = run_dir / "design" / "DESIGN.md"
    try:
        text = read_confined(run_dir.parent, f"{run_dir.name}/design/{path.name}", DOCUMENT_MAX_BYTES)
        own = bool(text.strip()) and int(os.lstat(path).st_mtime) >= created_at
    except OSError:
        own = False
    if not own:
        raise PlanRefused(f"Design Card {card_id} completed without writing its own readable DESIGN.md. Start a new Design.")
    return path.parent


def design_for_build(repo: Mapping[str, Any], plan: Plan) -> Optional[Path]:
    """The design directory a new Build of the approved ``plan`` links, ``None`` when no Design is due; `PlanRefused`
    while a due one is missing, unfinished, made for another plan, rejected or undecided."""
    assert isinstance(plan.result, Producer)
    workstream, define = plan.target.workstream, plan.result
    status, cards, runs = query_workstream_cards(Path(plan.target.board), workstream=workstream)
    rows = governing_decisions_from_trail([workstream]).get(workstream)
    if status != "ok" or rows is None:
        raise PlanRefused("The board or the Decision Trail could not be read, so the state of its Design is unknown.")
    try:
        settings = resolve_design_provider(repo_slug=str(repo["slug"]))
    except ValueError:
        raise PlanRefused("The Repository's Design settings are invalid.") from None
    metadata = next((run.get("metadata") for run in runs[define.card_id] if int(run["id"]) == define.run_id), None)
    design = due_design(plan.version, _design_facts(cards, runs, define.card_id), effective_choices(rows),
                        ui=ui_signal(parse_json_dict(metadata)), enabled=settings["effective"] != "off",
                        approval=str(settings["approval"]))
    if design is None:
        return None
    created_at = next(int(card["created_at"]) for card in cards if card["id"] == design.card_id)
    return _design_dir(workstream, design.card_id, created_at)


def admit_build(repo: Mapping[str, Any], workstream: str) -> Optional[ApprovedPlan]:
    """The approval a new Build is bound to (`approved_plan`), with the plan's Design when one is due;
    `PlanApprovalRequired` while the plan or that Design waits. Call it under `kanban_spawn_lock` and
    `plan_approval_lock`, before the first side effect."""
    admitted = approved_plan(repo, workstream, "Build")
    if admitted is None:
        return None
    try:
        return replace(admitted[1], design=design_for_build(repo, admitted[0]))
    except PlanRefused as exc:
        raise PlanApprovalRequired(f"No Build was created: the plan is approved, but its Design comes first. {exc}") from None


def design_for_verify(repo: Mapping[str, Any], workstream: str, board: Optional[str],
                      build_card_id: Optional[str]) -> Optional[Path]:
    """The design directory Verify Cards link. While plan approval is required it is the one the verified Build linked,
    so a rejected or outdated Design is never checked against."""
    design_dir = has_design_artifacts(workstream)
    if design_dir is None or not build_card_id or live_plan_approval(str(repo["slug"])).policy == AUTO:
        return design_dir
    _, cards, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    header = next((card_header_block(card.get("body")) for card in cards if card["id"] == build_card_id), DESIGN_LINE)
    return design_dir if DESIGN_LINE in header else None
