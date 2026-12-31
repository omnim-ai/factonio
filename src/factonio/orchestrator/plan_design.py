"""Build admission from the current plan, board, ledger and files. A Design for a plan has its own
``designs/<key>`` directory; the Card names it, never a file's modification date.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..arena.arena.manifests import runs_root
from ..config.config import design_dir_path, live_plan_approval, resolve_design_provider, run_data_dir
from ..foundation.confined_fs import observed_absent, read_confined
from ..foundation.store_kanban import RunsByTask, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..verification.panel_parts.stamps import card_header_block, classify_phase
from ..verification.plan_review import (
    AUTO, DESIGNS_DIR, DesignFacts, Plan, PlanRefused, PlanUnavailable, Producer, define_kind, design_key, due_design,
    linked_design, newest_completed, stamped_version,
)
from .plan_checkpoint import ApprovedPlan, PlanApprovalRequired, admission_refusal, approved_plan
from ..foundation.run_files import DOCUMENT_MAX_BYTES

DESIGN_LINE = "- Approved Design directory: `"


class _Designs(NamedTuple):
    cards: list[DesignFacts]
    headers: dict[str, str]  # of every Card of the Workstream
    runs: RunsByTask


def _designs(db_path: Path, workstream: str, version: str = "") -> _Designs:
    status, cards, runs = query_workstream_cards(db_path, workstream=workstream)
    if status != "ok":
        raise PlanUnavailable("The board could not be read, so the state of the plan's Design is unknown.")
    found, headers = [], {}
    for card in cards:
        card_id = str(card["id"])
        headers[card_id] = header = card_header_block(card.get("body"))
        follows = stamped_version(header) == version
        if classify_phase(dict(card)) != "design":
            continue
        kind, arena_id = define_kind(header, "")
        found.append(DesignFacts(card_id, str(card["status"]), kind, arena_id,
                                 tuple((int(run["id"]), run.get("outcome")) for run in runs.get(card_id, [])),
                                 stamped_version(header), follows, design_key(header)))
    return _Designs(found, headers, runs)


def current_design(workstream: str, slug: str) -> dict[str, Any] | None:
    if resolve_design_provider(repo_slug=slug)["approval"] != "ask":
        return None
    cards = _designs(resolve_kanban_db_path(None), workstream).cards
    design = newest_completed(cards)
    if not design or design != cards[-1] or design.status != "done":
        return None
    return design_identity(workstream, design)


def design_identity(workstream: str, design: DesignFacts) -> dict[str, Any]:
    """Bind every file, including mockups, to this run. Never follow links out of the run."""
    import hashlib
    import os
    from ..verification.decision_host import terms_digest

    directory = _design_dir(workstream, design)
    root = directory.parents[2]
    files = {}
    def failed(error: OSError) -> None:
        raise error
    try:
        for folder, dirs, names in os.walk(directory, onerror=failed):
            if any((Path(folder) / d).is_symlink() for d in dirs):
                raise PlanUnavailable("Cannot check a linked Design directory.")
            for name in names:
                path = Path(folder) / name
                data = read_confined(root, str(path.relative_to(root)), DOCUMENT_MAX_BYTES + 1)
                if len(data) > DOCUMENT_MAX_BYTES:
                    raise PlanUnavailable("A Design file is too large to check.")
                files[str(path.relative_to(directory))] = hashlib.sha256(data).hexdigest()
    except OSError as exc:
        raise PlanUnavailable("The Design files could not be read.") from exc
    return {"card_id": design.card_id, "run_id": design.last_run[0], "version": design.version,
            "key": design.key, "files": terms_digest(files), "names": sorted(files)}


def _choices(workstream: str, designs: list[DesignFacts], notes: dict[str, str]) -> dict[str, str]:
    from .. import ledger
    from ..ledger.questions import questions

    choices = {}
    for q in questions(ledger.read(workstream)).values():
        if q.asked.data["kind"] != "design" or not q.end or q.end.type != "decision.made":
            continue
        facts = q.asked.data["facts"]
        card = facts["card_id"]
        design = next((d for d in designs if d.card_id == card and d.status == "done"), None)
        if design and (q.end.data["option"] == "change_design" or design_identity(workstream, design).items() <= facts.items()):
            choices[card] = q.end.data["option"]
            notes[card] = q.end.data["note"]
    return choices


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


def design_for_build(repo: Mapping[str, Any], plan: Plan, board: Optional[str]) -> tuple[Optional[Path], str]:
    """The design directory a new Build of the approved ``plan`` links, ``None`` when no Design is due; `PlanRefused`
    while a due one is missing, unfinished, made for another plan, rejected or undecided."""
    assert isinstance(plan.result, Producer)
    workstream = plan.target.workstream
    designs = _designs(resolve_kanban_db_path(board), workstream, plan.version or "").cards
    notes: dict[str, str] = {}
    latest = newest_completed(designs)
    if latest and latest.status == "done" and latest.version == plan.version:
        _design_dir(workstream, latest)
    choices = _choices(workstream, [latest] if latest else [], notes)
    try:
        settings = resolve_design_provider(repo_slug=str(repo["slug"]))
    except ValueError:
        raise PlanUnavailable("The Repository's Design settings are invalid.") from None
    enabled = settings["effective"] != "off"
    try:
        design = due_design(plan.version, designs, choices, ui=plan.has_ui, enabled=enabled,
                            approval=str(settings["approval"]))
        return (None, "") if design is None else (_design_dir(workstream, design), notes.get(design.card_id, ""))
    except PlanRefused as exc:
        if enabled or isinstance(exc, PlanUnavailable):
            raise
        raise PlanRefused(f"{exc} The design provider is off, so a new Design must name its `provider`.") from None


def admit_build(repo: Mapping[str, Any], workstream: str, board: Optional[str],
                unit: Optional[str] = None, *, any_unit: bool = False) -> Optional[ApprovedPlan]:
    """Apply the same Unit and Design rules under both plan policies. ``any_unit``: no Build is asked for."""
    admitted = approved_plan(repo, workstream, "Build", board)
    if admitted is None:
        return None
    planned = admitted[0].units
    if unit is not None and unit not in planned:
        raise ValueError("This Unit is not in the recorded plan.")
    try:
        design, note = design_for_build(repo, admitted[0], board)
    except PlanRefused as exc:
        raise admission_refusal(exc)(f"No Build was created: the plan is approved, but its Design comes first. {exc}") from None
    if unit is None and planned and not any_unit:
        raise ValueError(f"Name the Unit to build. The plan has {', '.join(planned)}.")
    return replace(admitted[1], design=design, notes=(*admitted[1].notes, note))


def _shared_design(workstream: str) -> Optional[Path]:
    """Return the run's design/ directory if Design produced files there, else None."""
    d = run_data_dir(workstream) / "design"
    if d.is_dir():
        try:
            if any(p.name != ".gitkeep" for p in d.iterdir()):
                return d
        except OSError:
            pass
    return None


def design_files(workstream: str, board: Optional[str]) -> Optional[Path]:
    """The design files at hand, whatever was decided on them (plan approval ``auto``): the own directory of the newest
    completed Design when it was given one, else the shared ``design/``."""
    try:
        newest = newest_completed(_designs(resolve_kanban_db_path(board), workstream).cards)
        if newest is not None and newest.key is not None:
            return _design_dir(workstream, newest)
    except PlanRefused:
        return None
    return _shared_design(workstream)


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
            matching = [d for d in designs.cards if d.key == key]
            design = linked_design(key, matching, _choices(workstream, matching, {}))
            return None if design is None else _design_dir(workstream, design)
        if auto:
            return design_files(workstream, board)
        admitted = None if build_card_id else admit_build(repo, workstream, board, any_unit=True)
    except (PlanRefused, PlanApprovalRequired):
        return None
    return admitted.design if admitted else None
