"""A Design hands over one directory for one version. A Build and its reviewers use the same files."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Optional

from .. import ledger
from ..arena.arena.manifests import runs_root
from ..config.config import design_dir_path, live_plan_approval, resolve_design_provider
from ..config.config.settings import digest_matches, private_digest
from ..foundation.confined_fs import observed_absent, read_confined
from ..foundation.run_files import DOCUMENT_MAX_BYTES
from ..foundation.store_kanban import WORKSTREAM_SELECT, query_workstream_cards, read_task_row, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..foundation.private_text import for_reader, for_record
from ..verification.decision_host import terms_digest
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..ledger.builds import builds
from ..ledger.observations import design_assignments, handoff, observations
from ..ledger.questions import questions
from ..verification.plan_review import (
    AUTO, CANDIDATE, DESIGNS_DIR, DesignFacts, Plan, PlanRefused, PlanUnavailable, Producer, due_design,
    linked_design, newest_completed,
)
from .guards import restricted_scenario_names
from .plan_checkpoint import ApprovedPlan, PlanApprovalRequired, admission_refusal, approved_plan

DESIGN_LINE = "- Approved Design directory: `"


def _assignment(asked: dict[str, Any], status: str, version: str = "") -> DesignFacts:
    return DesignFacts(asked["card_id"], status, asked["role"], asked["arena"], (), asked["version"], asked["version"] == version, asked["key"])


def _directory(stream: str, key: str | None) -> Path:
    root = runs_root() / safe_workstream_dirname(stream)
    return root / DESIGNS_DIR / key if key else root / "design"


_PICTURE_MAX_BYTES = 64 << 20  # a screenshot is often larger than any text document


def _files(stream: str, design: DesignFacts) -> dict[str, Any]:
    """Bind every file, including mockups. Never follow links out of the run."""
    directory = _directory(stream, design.key)
    root = runs_root()
    files = {}

    def failed(error: OSError) -> None:
        raise error

    try:
        for folder, dirs, names in os.walk(directory, onerror=failed):
            if any((Path(folder) / d).is_symlink() for d in dirs):
                raise PlanUnavailable("Cannot check a linked Design directory.")
            for name in names:
                path = Path(folder) / name
                limit = DOCUMENT_MAX_BYTES if path == directory / "DESIGN.md" else _PICTURE_MAX_BYTES
                data = read_confined(root, str(path.relative_to(root)), limit + 1)
                if len(data) > limit:
                    raise PlanRefused(f"The Design file {for_reader(name, restricted_scenario_names(stream))} is larger "
                                      f"than {limit >> 20} MB. Make it smaller, then hand over the Design again.")
                if path == directory / "DESIGN.md" and not data.strip():
                    raise PlanRefused("Write a nonblank DESIGN.md before handing over the Design.")
                files[str(path.relative_to(directory))] = private_digest(data)
    except OSError as exc:
        if not observed_absent(exc):
            raise PlanUnavailable("The Design files could not be read.") from exc
        raise PlanRefused("Write the Design files before handing over the Design.") from exc
    if "DESIGN.md" not in files:
        raise PlanRefused(f"Design Card {design.card_id} needs its own readable DESIGN.md.")
    return files


def record_design(card_id: str, run_id: int) -> None:
    row = read_task_row(resolve_kanban_db_path(), card_id,
                        f"rowid AS seq, created_at, id, status, current_run_id, {WORKSTREAM_SELECT}")
    asked = design_assignments(ledger.read(row["workstream"])).get(card_id) if row and row["workstream"] else None
    if not row or not asked or not run_id or row["current_run_id"] != run_id:
        raise ValueError("Only the assigned worker can hand over this Design.")
    stream, design = row["workstream"], _assignment(asked, row["status"])
    data = dict(kind="design", card_id=card_id, run_id=run_id, seq=row["seq"], created_at=row["created_at"],
                repository=asked["repository"], unit=None, version=design.version, key=design.key, role=design.kind, arena=design.arena_id)
    files = _files(stream, design) if design.kind != CANDIDATE else {}
    if files:
        hidden = restricted_scenario_names(stream)
        data.update(files=terms_digest(files) if for_record(files) == files else private_digest(files),
                    names=[for_reader(name, hidden) for name in sorted(files)])

    def submit(events: list[ledger.Event]) -> list[ledger.New]:
        prior = next((e.data for e in observations(events, "design") if e.data["card_id"] == card_id), None)
        if files and prior and digest_matches(prior.get("files"), files):
            data.update(files=prior["files"], names=prior["names"])  # replay only, never written again
        mark = private_digest({k: v for k, v in data.items() if k != "names"})
        return handoff(events, data, original_mark=mark, closed=row["status"] in INACTIVE_CARD_STATUSES)

    ledger.append(stream, submit)


def _designs(events: list[ledger.Event], version: str = "", pending: list[dict[str, Any]] | None = None) -> list[DesignFacts]:
    ordered = {}
    for event in observations(events, "design"):
        d = event.data
        result = DesignFacts(d["card_id"], "done", d["role"], d["arena"], ((d["run_id"], "completed"),),
                             d["version"], d["version"] == version, d["key"])
        ordered[result.card_id] = (d["created_at"], d["seq"], event.seq, result)
    assigned = design_assignments(events)
    for row in pending or ():
        if row["id"] in assigned and row["id"] not in ordered and row["status"] not in INACTIVE_CARD_STATUSES:
            ordered[row["id"]] = (row["created_at"], row["seq"], len(events) + 1, _assignment(assigned[row["id"]], row["status"], version))
    return [entry[-1] for entry in sorted(ordered.values(), key=lambda entry: entry[:3])]


def _identity(events: list[ledger.Event], design: DesignFacts) -> dict[str, Any]:
    event = next(e for e in observations(events, "design") if e.data["card_id"] == design.card_id)
    if not digest_matches(event.data["files"], _files(event.stream, design)):
        raise PlanRefused("The Design files changed after handoff. Start a new Design.")
    return {k: event.data[k] for k in ("card_id", "run_id", "version", "key", "files", "names")}


def current_design(workstream: str, slug: str) -> dict[str, Any] | None:
    if resolve_design_provider(repo_slug=slug)["approval"] != "ask":
        return None
    events = ledger.read(workstream)
    designs = _designs(events)
    design = newest_completed(designs)
    if not design or design != designs[-1]:
        return None
    return _identity(events, design)


def _choices(events: list[ledger.Event], notes: dict[str, str]) -> dict[str, str]:
    choices = {}
    for q in questions(events).values():
        if q.asked.data["kind"] != "design" or not q.end or q.end.type != "decision.made":
            continue
        facts = q.asked.data["facts"]
        card = facts["card_id"]
        if any(e.data["card_id"] == card and e.data["files"] == facts["files"] for e in observations(events, "design")):
            choices[card] = q.end.data["option"]
            notes[card] = q.end.data["note"]
    return choices


def design_for_build(repo: Mapping[str, Any], plan: Plan, board: Optional[str]) -> tuple[Optional[Path], str]:
    assert isinstance(plan.result, Producer)
    stream = plan.target.workstream
    status, pending, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=stream)
    if status != "ok":
        raise PlanUnavailable("The board could not be read, so unfinished Design work is unknown.")
    events = ledger.read(stream)
    designs = _designs(events, plan.version or "", pending)
    notes: dict[str, str] = {}
    choices = _choices(events, notes)
    try:
        settings = resolve_design_provider(repo_slug=str(repo["slug"]))
    except ValueError:
        raise PlanUnavailable("The Repository's Design settings are invalid.") from None
    enabled = settings["effective"] != "off"
    try:
        design = due_design(plan.version, designs, choices, ui=plan.has_ui, enabled=enabled,
                            approval=str(settings["approval"]))
        if not design:
            return None, ""
        _identity(events, design)
        return _directory(stream, design.key), notes.get(design.card_id, "")
    except PlanRefused as exc:
        newest = newest_completed(designs)
        if newest and not isinstance(exc, PlanUnavailable):
            _identity(events, newest)  # files that changed after the handoff withdrew the question, so nothing waits for the owner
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


def design_files(workstream: str, board: Optional[str]) -> Optional[Path]:
    events = ledger.read(workstream)
    newest = newest_completed(_designs(events))
    if not newest:
        return None
    _identity(events, newest)
    return _directory(workstream, newest.key)


def replayed_design_dir(workstream: str, board: Optional[str], card_id: str) -> Path:
    asked = design_assignments(ledger.read(workstream)).get(card_id)
    return _directory(workstream, asked["key"]) if asked and asked["key"] else design_dir_path(workstream)


def design_for_verify(repo: Mapping[str, Any], workstream: str, board: Optional[str],
                      build_card_id: Optional[str]) -> Optional[Path]:
    """A named Build keeps its own link, even when its Card has gone."""
    events = ledger.read(workstream)
    key = next((a.start.data.get("design_key") for group in builds(events).values()
                for a in group.attempts if a.card_id == build_card_id), None)
    try:
        if key is not None:
            design = linked_design(key, _designs(events), _choices(events, {}))
            if not design:
                return None
            _identity(events, design)
            return _directory(workstream, design.key)
        if live_plan_approval(str(repo["slug"])).policy == AUTO:
            return design_files(workstream, board)
        admitted = None if build_card_id else admit_build(repo, workstream, board, any_unit=True)
    except (PlanRefused, PlanApprovalRequired):
        return None
    return admitted.design if admitted else None
