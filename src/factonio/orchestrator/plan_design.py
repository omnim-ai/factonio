"""A new Build's admission (Domain Operations): the plan approval of `plan_checkpoint` and, for an approved plan, its own
Design, from the board, Trail and file facts of `verification.plan_review.due_design`. Read-only.

A Design Card made under plan approval ``ask`` writes a directory no other Card is given (``designs/<key>``, the key in
its header), so its content is found through the Card alone: never by a file's date, nor by what lies in the shared
``design/`` directory of Designs made under ``auto``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..arena.arena.manifests import runs_root
from ..config.config import design_dir_path, live_plan_approval, resolve_design_provider
from ..foundation.confined_fs import observed_absent, read_confined
from ..foundation.store_kanban import RunsByTask, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..metrics.design_decision import effective_choices
from ..trail import governing_decisions_from_trail
from ..verification.panel_parts.refs import parse_json_dict
from ..verification.panel_parts.stamps import card_header_block, classify_phase
from ..verification.plan_review import (
    AUTO, DESIGNS_DIR, DesignFacts, Plan, PlanRefused, PlanUnavailable, Producer, define_kind, design_key, due_design,
    linked_design, newest_completed, stamped_version, ui_signal,
)
from .common import has_design_artifacts
from .plan_checkpoint import ApprovedPlan, PlanApprovalRequired, admission_refusal, approved_plan
from .run_documents import DOCUMENT_MAX_BYTES

DESIGN_LINE = "- Approved Design directory: `"


class _Designs(NamedTuple):
    cards: list[DesignFacts]
    headers: dict[str, str]  # of every Card of the Workstream
    runs: RunsByTask


def _designs(db_path: Path, workstream: str, define_id: str = "") -> _Designs:
    status, cards, runs = query_workstream_cards(db_path, workstream=workstream)
    if status != "ok":
        raise PlanUnavailable("The board could not be read, so the state of the plan's Design is unknown.")
    found, follows, headers = [], False, {}
    for card in cards:
        card_id = str(card["id"])
        headers[card_id] = header = card_header_block(card.get("body"))
        follows = follows or card_id == define_id
        if classify_phase(dict(card)) != "design":
            continue
        kind, arena_id = define_kind(header, "")
        found.append(DesignFacts(card_id, str(card["status"]), kind, arena_id,
                                 tuple((int(run["id"]), run.get("outcome")) for run in runs.get(card_id, [])),
                                 stamped_version(header), follows, design_key(header)))
    return _Designs(found, headers, runs)


def _choices(workstream: str) -> dict[str, str]:
    rows = governing_decisions_from_trail([workstream]).get(workstream)
    if rows is None:
        raise PlanUnavailable("The Decision Trail could not be read, so the state of the plan's Design is unknown.")
    return effective_choices(rows)


def _design_dir(workstream: str, design: DesignFacts) -> Path:
    """The own directory of a completed ``design``; `PlanRefused` unless it holds a nonblank `DESIGN.md`,
    `PlanUnavailable` when that cannot be read."""
    run_dir = runs_root() / safe_workstream_dirname(workstream)
    try:
        written = design.key is not None and bool(read_confined(
            run_dir.parent, f"{run_dir.name}/{DESIGNS_DIR}/{design.key}/DESIGN.md", DOCUMENT_MAX_BYTES).strip())
    except OSError as exc:
        if not observed_absent(exc):
            raise PlanUnavailable(f"The DESIGN.md of Design Card {design.card_id} could not be read.") from None
        written = False
    if not written:
        raise PlanRefused(f"Design Card {design.card_id} completed without writing its own readable DESIGN.md. Start a "
                          "new Design.")
    return run_dir / DESIGNS_DIR / str(design.key)


def design_for_build(repo: Mapping[str, Any], plan: Plan) -> Optional[Path]:
    """The design directory a new Build of the approved ``plan`` links, ``None`` when no Design is due; `PlanRefused`
    while a due one is missing, unfinished, made for another plan, rejected or undecided."""
    assert isinstance(plan.result, Producer)
    workstream, define = plan.target.workstream, plan.result
    designs, _, runs = _designs(Path(plan.target.board), workstream, define.card_id)
    choices = _choices(workstream)
    try:
        settings = resolve_design_provider(repo_slug=str(repo["slug"]))
    except ValueError:
        raise PlanUnavailable("The Repository's Design settings are invalid.") from None
    metadata = next((run.get("metadata") for run in runs[define.card_id] if int(run["id"]) == define.run_id), None)
    enabled = settings["effective"] != "off"
    try:
        design = due_design(plan.version, designs, choices, ui=ui_signal(parse_json_dict(metadata)), enabled=enabled,
                            approval=str(settings["approval"]))
        return None if design is None else _design_dir(workstream, design)
    except PlanRefused as exc:
        if enabled or isinstance(exc, PlanUnavailable):
            raise
        raise PlanRefused(f"{exc} The design provider is off, so a new Design must name its `provider`.") from None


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
        raise admission_refusal(exc)(f"No Build was created: the plan is approved, but its Design comes first. {exc}") from None


def design_files(workstream: str, board: Optional[str]) -> Optional[Path]:
    """The design files at hand, whatever was decided on them (plan approval ``auto``): the own directory of the newest
    completed Design when it was given one, else the shared ``design/``."""
    try:
        newest = newest_completed(_designs(resolve_kanban_db_path(board), workstream).cards)
        if newest is not None and newest.key is not None:
            return _design_dir(workstream, newest)
    except PlanRefused:
        return None
    return has_design_artifacts(workstream)


def replayed_design_dir(workstream: str, board: Optional[str], card_id: str) -> Path:
    """The directory the existing Design Card ``card_id`` writes."""
    key = design_key(_designs(resolve_kanban_db_path(board), workstream).headers.get(card_id, ""))
    return design_dir_path(workstream) if key is None else \
        runs_root() / safe_workstream_dirname(workstream) / DESIGNS_DIR / key


def design_for_verify(repo: Mapping[str, Any], workstream: str, board: Optional[str],
                      build_card_id: Optional[str]) -> Optional[Path]:
    """The design directory Verify Cards link: the one the verified Build was bound to, unless the owner asked for a
    revision of that Design since. Without such a Build, `design_files` under plan approval ``auto``; under ``ask``
    nothing, or with no Build named the Design a new Build would be bound to now."""
    auto = live_plan_approval(str(repo["slug"])).policy == AUTO
    try:
        designs = _designs(resolve_kanban_db_path(board), workstream)
        key = design_key(designs.headers.get(build_card_id or "", ""))
        if key is not None:
            design = linked_design(key, designs.cards, _choices(workstream))
            return None if design is None else _design_dir(workstream, design)
        if auto:
            return design_files(workstream, board)
        admitted = None if build_card_id else admit_build(repo, workstream)
    except (PlanRefused, PlanApprovalRequired):
        return None
    return admitted.design if admitted else None
