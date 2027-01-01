"""A Define Card's declared outputs, its checked input and the public evidence of an amendment."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional, Union

from ..foundation.run_files import Scenarios
from ..foundation.store_kanban import task_workstream
from ..foundation.vocabulary import contains_holdout_reference, hidden_names, names_any
from .definition import Definition
from .panel import classify_phase, parse_arena_tag, parse_workstream_mode
from .panel_parts.stamps import card_header_block, parse_json_list
from .retry_assessment import AmendmentStamps

INVESTIGATE_MODE = "investigate"
DEFINE_SKILL = "factonio:define"
DEFINITION_LABEL = "Definition output path"
SCENARIO_LABEL = "Hidden Holdout directory"
REPORT_LABEL = "Investigation report path"
_OUTPUT_LINE_RE = re.compile(
    rf"^- ({DEFINITION_LABEL}|{SCENARIO_LABEL}|{REPORT_LABEL}): `([^`\n]+)`[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class DefineCard:
    card_id: str
    workstream: str
    mode: str
    arena: Optional[str]
    factory: bool
    workspace: Optional[Path]
    primary_path: Optional[Path]
    scenario_dir: Optional[Path]
    amendment_stamped: bool = False
    amendment: Optional[AmendmentStamps] = None
    unit: Optional[str] = None
    isolated: bool = False
    run_started_at: Optional[int] = None
    escaped: bool = False


@dataclass(frozen=True)
class HandoffState:
    text: str = ""
    definition: Optional[Definition] = None
    problem: str = ""
    report_ok: bool = False
    scenario_entries: Scenarios = ()
    promise_approved: bool = False


def declared_outputs(body: Any) -> dict[str, Optional[Path]]:
    """One absolute path per output, never a path from the request."""
    found: dict[str, Optional[Path]] = {}
    for m in _OUTPUT_LINE_RE.finditer(card_header_block(body)):
        label, raw = m.group(1), m.group(2).strip()
        usable = os.path.isabs(raw) and not any(ord(c) < 32 or ord(c) == 127 for c in raw)
        path = Path(raw) if usable else None
        found[label] = path if label not in found or found[label] == path else None
    return found


def define_card_from_row(row: Mapping[str, Any], *, requested_mode: str | None = None,
                         amendment: AmendmentStamps | None = None, unit: str | None = None) -> Optional[DefineCard]:
    if classify_phase(dict(row)) != "define":
        return None
    body = row.get("body")
    tag = parse_arena_tag(body)
    mode = requested_mode
    if mode is None:
        info = parse_workstream_mode(row)
        mode = str(info["mode"]) if info else "feature" if tag else ""
    outputs = declared_outputs(body)
    workspace = row.get("workspace_path")
    return DefineCard(
        card_id=str(row["id"]), workstream=task_workstream(row), mode=mode,
        arena=tag["role"] if tag else None,
        factory=DEFINE_SKILL in {s.lower() for s in parse_json_list(row.get("skills"))},
        workspace=Path(workspace) if isinstance(workspace, str) and workspace.strip() else None,
        primary_path=outputs.get(REPORT_LABEL if mode == INVESTIGATE_MODE else DEFINITION_LABEL),
        scenario_dir=outputs.get(SCENARIO_LABEL), amendment_stamped=amendment is not None, amendment=amendment,
        unit=unit, isolated=row.get("workspace_kind") == "worktree",
        run_started_at=row.get("run_started_at"), escaped="\nEscaped from:" in card_header_block(body),
    )


def references_scenarios(text: str, scenario_dir: Path, entries: Scenarios) -> bool:
    needles = {str(scenario_dir)}
    for rel, kind in entries:
        if kind != "dir":
            needles.update((rel, rel.rsplit("/", 1)[-1]))
    names = hidden_names((), needles)
    return names is None or contains_holdout_reference(text) or names_any(text, names)


UNREADABLE, UNFINISHED = "unreadable", "unfinished"


class Version(NamedTuple):
    """One contract whose stored bytes were read back and match the digest recorded for it."""

    sha256: str
    data: bytes


class Gap(NamedTuple):
    """Why a side has no proven version."""

    reason: str


@dataclass(frozen=True)
class AmendmentRevision:
    """One authorized amendment Card and the public contract on both sides of it."""

    workstream: str
    card_id: str
    repo: Optional[str]
    unit: Optional[str]
    reason: str
    decision_id: Optional[str]
    lifecycle: str
    run_id: Optional[int]
    original: Union[Version, Gap]
    result: Union[Version, Gap]

    @property
    def comparison(self) -> Optional[str]:
        if isinstance(self.original, Gap) or isinstance(self.result, Gap):
            return None
        return "unchanged" if self.original.data == self.result.data else "changed"
