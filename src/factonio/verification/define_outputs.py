"""What a Define Card declares and whether its public documents are whole (Pure Core, zero I/O): the Card's identity and
output paths from its trusted header, and the public checks of `spec.md` and `acceptance.md` that the worker's handoff
(`orchestrator.define_guardrails`) and the plan review (`projections.plan_source`) share.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import task_workstream
from .panel import classify_phase, parse_arena_tag, parse_unit_slug, parse_workstream_mode
from .panel_parts.stamps import card_header_block, parse_json_list
from .retry_assessment import AmendmentStamps, amendment_stamps
from .use_cases import USE_CASE_SHAPE, has_use_cases

INVESTIGATE_MODE = "investigate"
DEFINE_SKILL = "factonio:define"
# Header labels written by `orchestrator.start.build_define_card` / `build_investigate_card`.
SPEC_LABEL = "Specification output path"
ACCEPTANCE_LABEL = "Acceptance Contract output path"
SCENARIO_LABEL = "Hidden Holdout directory"
REPORT_LABEL = "Investigation report path"
ARENA_SPEC_LABELS = {"candidate": "Candidate spec output path", "judge": "Canonical spec output path"}
_OUTPUT_LINE_RE = re.compile(
    rf"^- ({'|'.join((SPEC_LABEL, ACCEPTANCE_LABEL, SCENARIO_LABEL, REPORT_LABEL, *ARENA_SPEC_LABELS.values()))}): "
    r"`([^`\n]+)`[ \t]*$", re.MULTILINE)
_TASK_DAG_HEADING_RE = re.compile(r"^##[ \t]+Task DAG\b.*$", re.MULTILINE)
_SECTION_END_RE = re.compile(r"^#{1,2}[ \t]", re.MULTILINE)
_UNIT_LINE_RE = re.compile(r"^\s*(\d+\.|[-*])\s+`[a-z0-9][a-z0-9-]*`", re.MULTILINE)


@dataclass(frozen=True)
class DefineCard:
    card_id: str
    workstream: str
    mode: str
    arena: bool
    factory: bool  # carries `DEFINE_SKILL`; a Card read as Define from its `[define]` title alone does not
    workspace: Optional[Path]
    spec_path: Optional[Path]
    acceptance_path: Optional[Path]
    scenario_dir: Optional[Path]
    report_path: Optional[Path]
    amendment_stamped: bool = False  # the header carries any amendment stamp line (`amendment_stamps`)
    amendment: Optional[AmendmentStamps] = None  # its well-formed stamps; None when stamped ones fail closed
    unit: Optional[str] = None
    primary_path: Optional[Path] = None  # the output `PRIMARY_OUTPUT_LIMIT_SECONDS` applies to
    isolated: bool = False  # dispatched into its own worktree; any other workspace may be shared and is never checked
    run_started_at: Optional[int] = None  # of the current run (not the first claim); None: not running


@dataclass(frozen=True)
class HandoffState:
    """What the declared outputs hold. ``scenario_entries`` are ``(relative posix path, kind)`` with kind ``dir``,
    ``file`` (non-empty regular), ``empty`` (empty regular) or ``other`` (symlink, device, fifo, socket)."""

    spec_text: Optional[str]
    acceptance_text: Optional[str]
    report_ok: bool
    scenario_entries: tuple[tuple[str, str], ...]
    promise_approved: bool = False  # the owner approved this amendment Card's promise change (`promise_approved`)


def declared_outputs(body: Any) -> dict[str, Optional[Path]]:
    """``{label: absolute path or None}`` for each output label in the Card header (``None`` when a label is
    relative, carries a control character, or is declared twice with different values)."""
    found: dict[str, Optional[Path]] = {}
    for m in _OUTPUT_LINE_RE.finditer(card_header_block(body)):
        label, raw = m.group(1), m.group(2).strip()
        usable = os.path.isabs(raw) and not any(ord(c) < 32 or ord(c) == 127 for c in raw)
        path = Path(raw) if usable else None
        found[label] = path if label not in found or found[label] == path else None
    return found


def define_card_from_row(row: Mapping[str, Any]) -> Optional[DefineCard]:
    """The `DefineCard` of a Kanban row, or ``None`` when the row is not a Define Card."""
    if classify_phase(dict(row)) != "define":
        return None
    card_id = str(row["id"])
    mode_info = parse_workstream_mode(row)
    outputs = declared_outputs(row.get("body"))
    workspace = row.get("workspace_path")
    stamped, stamps = amendment_stamps(row.get("body"))
    primary = REPORT_LABEL if mode_info and mode_info["mode"] == INVESTIGATE_MODE else SPEC_LABEL
    if tag := parse_arena_tag(row.get("body")):
        primary = ARENA_SPEC_LABELS.get(tag["role"] or "", "")
    return DefineCard(
        card_id=card_id,
        workstream=task_workstream(row),
        mode=str(mode_info["mode"]) if mode_info else "",
        arena=parse_arena_tag(row.get("body")) is not None,
        factory=DEFINE_SKILL in {s.lower() for s in parse_json_list(row.get("skills"))},
        workspace=Path(workspace) if isinstance(workspace, str) and workspace.strip() else None,
        spec_path=outputs.get(SPEC_LABEL),
        acceptance_path=outputs.get(ACCEPTANCE_LABEL),
        scenario_dir=outputs.get(SCENARIO_LABEL),
        report_path=outputs.get(REPORT_LABEL),
        amendment_stamped=stamped,
        amendment=stamps,
        unit=parse_unit_slug(row.get("body")),
        primary_path=outputs.get(primary),
        isolated=row.get("workspace_kind") == "worktree",
        run_started_at=row.get("run_started_at"),
    )


def _has_task_dag(spec: str) -> bool:
    for heading in _TASK_DAG_HEADING_RE.finditer(spec):
        rest = spec[heading.end():]
        end = _SECTION_END_RE.search(rest)
        if _UNIT_LINE_RE.search(rest[:end.start()] if end else rest):
            return True
    return False


def references_scenarios(spec: str, scenario_dir: Path, entries: tuple[tuple[str, str], ...]) -> bool:
    needles = {str(scenario_dir)}
    for rel, kind in entries:
        if kind != "dir":
            needles.update((rel, rel.rsplit("/", 1)[-1]))
    return any(needle and needle in spec for needle in needles)


def _use_cases_line(name: str) -> str:
    return (f"use_cases_missing: {name} needs `## Goals and acceptance criteria` as plain text with a `### Use cases` "
            f"heading followed by at least one complete one-line entry like `{USE_CASE_SHAPE}` (each label once, in "
            "this case and order, each value with a letter or digit). From the top of the file to the end of that "
            "section, write no code fences, HTML or entities: no ``` or ~~~, `<` or `&`.")


def use_case_failures(name: str, text: str) -> list[str]:
    try:
        complete = has_use_cases(text)
    except ImportError as exc:  # fail closed: without the CommonMark parser no heading can be trusted
        return [f"use_cases_unverifiable: {name} cannot be checked because the Python module "
                f"`{exc.name or 'markdown_it'}` (markdown-it-py) cannot be imported in the Hermes environment."]
    return [] if complete else [_use_cases_line(name)]


def spec_failures(scenario_dir: Path, state: HandoffState) -> list[str]:
    spec = state.spec_text
    if spec is None:
        return ["spec_missing: spec.md is missing or empty at the Specification output path."]
    failures = []
    if not _has_task_dag(spec):
        failures.append("spec_task_dag_missing: spec.md has no `## Task DAG` section with a Unit line.")
    if references_scenarios(spec, scenario_dir, state.scenario_entries):
        failures.append("spec_references_hidden_scenarios: spec.md names the hidden scenario directory or one of "
                        "its files; describe the behaviour instead.")
    return failures + use_case_failures("spec.md", spec)
