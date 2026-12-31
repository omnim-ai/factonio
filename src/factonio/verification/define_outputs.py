"""What a Define Card declares and whether its public documents are whole (Pure Core, zero I/O): the Card's identity and
output paths from its trusted header, and the public checks of `spec.md` and `acceptance.md` that the worker's handoff
(`orchestrator.define_guardrails`) and the plan review (`projections.plan_source`) share.

On a Card stamped `CONTRACT_STAMP`, `acceptance.md` is generated: `generate_contract` is the one decision on its bytes, and
`contract_failures` compares a delivered pair with it. `tools/define_outcomes.py` is the worker's command for both.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional, Union

from ..foundation.store_kanban import task_workstream
from ..foundation.vocabulary import contains_holdout_reference
from .panel import classify_phase, parse_arena_tag, parse_unit_slug, parse_workstream_mode
from .panel_parts.stamps import card_header_block, parse_json_list
from .retry_assessment import NON_GOALS_TITLE, AmendmentStamps, amendment_stamps
from .use_cases import GOALS_TITLE, LINE_BREAK_RE, USE_CASE_SHAPE, has_use_cases, markdown_headings, shown_blocks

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
# The header stamp of a Card whose `acceptance.md` is generated from its `spec.md`, and any line labelled like one, however
# it is spaced, marked up or cased. A value or another label's line is none.
CONTRACT_STAMP = "- Acceptance Contract format: `generated-v1`\n"
_CONTRACT_LABEL_RE = re.compile(r"^(?:[^\w\n]|_)*Acceptance(?:[^\w\n]|_)*Contract(?:[^\w\n]|_)*format.*\n?", re.MULTILINE | re.IGNORECASE)
_COMMANDS_TITLE = "Verification commands"
_DAG_TITLE = "Task DAG"
_SECTIONS = (GOALS_TITLE, NON_GOALS_TITLE, "Technical approach", _COMMANDS_TITLE, _DAG_TITLE)
_PUBLIC_SECTIONS = (GOALS_TITLE, NON_GOALS_TITLE, _COMMANDS_TITLE)
_SPEC_ONLY_SECTIONS = ("Failing Regression Test", "Verification Gap Analysis", "Arena Synthesis")
# A line whose first characters other than markup are `##`: a level-2 heading, or one that code, HTML, a list or a quote
# may be hiding.
_LEVEL_TWO_RE = re.compile(r"[^\w#`]*(?:\d+[.)][^\w#`]*)?##(?!#)")
_CRITERION_RE = re.compile(r"\s*[-*+]\s+\[[ xX]\]\s.*[^\W_]")
_WORD_RE = re.compile(r"[^\W_]")
_LONE_CR_RE = re.compile(r"\r(?!\n)")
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
    generated: Optional[bool] = None  # `acceptance.md` is generated (`CONTRACT_STAMP`); False: a malformed stamp


Entries = tuple[tuple[str, str], ...]
# One public document as read: its exact text, or ``None`` and the fixed predicate that says why there is none.
Read = tuple[Optional[str], str]


@dataclass(frozen=True)
class HandoffState:
    """What the declared outputs hold. ``scenario_entries`` are ``(relative posix path, kind)`` with kind ``dir``,
    ``file`` (non-empty regular), ``empty`` (empty regular) or ``other`` (symlink, device, fifo, socket)."""

    spec_text: Optional[str]
    acceptance_text: Optional[str]
    report_ok: bool
    scenario_entries: Entries
    promise_approved: bool = False  # the owner approved this amendment Card's promise change (`promise_approved`)
    contract: Optional[tuple[Read, Read, Entries]] = None  # what `contract_failures` compares, on a stamped Card
    handed_over: Optional[Read] = None  # the exact `acceptance.md` these checks judge, on an amendment Card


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


def _generated(body: Any, outputs: Mapping[str, Optional[Path]]) -> Optional[bool]:
    """`DefineCard.generated`: ``None`` without a stamp, ``True`` for exactly `CONTRACT_STAMP` over one directory's
    `spec.md` and `acceptance.md`, else ``False``, which never hands off."""
    found = _CONTRACT_LABEL_RE.findall(card_header_block(body))
    if not found:
        return None
    spec, acceptance = outputs.get(SPEC_LABEL), outputs.get(ACCEPTANCE_LABEL)
    return found == [CONTRACT_STAMP] and spec is not None and spec.name == "spec.md" \
        and acceptance == spec.with_name("acceptance.md")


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
        generated=_generated(row.get("body"), outputs),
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


SPEC_MISSING = "spec_missing: spec.md is missing or empty at the Specification output path."
ACCEPTANCE_MISSING = "acceptance_missing: acceptance.md is missing or empty at the Acceptance Contract output path."
_NO_UNIT = "spec_task_dag_missing: spec.md has no `## Task DAG` section with a Unit line."
CONTRACT_STAMP_INVALID = (
    "contract_format_invalid: the Card header's `- Acceptance Contract format:` stamp is duplicated or malformed, or its "
    "output paths are not `spec.md` and `acceptance.md` of one directory, so the pair cannot be checked. Call "
    "kanban_block with kind \"needs_input\"; this Card cannot hand off.")


def spec_failures(scenario_dir: Path, state: HandoffState) -> list[str]:
    spec = state.spec_text
    if spec is None:
        return [SPEC_MISSING]
    failures = []
    if not _has_task_dag(spec):
        failures.append(_NO_UNIT)
    if references_scenarios(spec, scenario_dir, state.scenario_entries):
        failures.append("spec_references_hidden_scenarios: spec.md names the hidden scenario directory or one of "
                        "its files; describe the behaviour instead.")
    return failures + use_case_failures("spec.md", spec)


# --- The generated Acceptance Contract --------------------------------------------------------------------------------


def _names_scenarios(text: str, scenario_dir: Path, entries: Entries) -> bool:
    return contains_holdout_reference(text) or references_scenarios(text, scenario_dir, entries)


def _sections(spec: str, lines: list[str]) -> Optional[dict[str, range]]:
    """``{title: source lines, heading included}`` of a Specification in the documented outline, else ``None``: one
    `# Title` first, then `_SECTIONS` once each in order, each a plain `## ` line, with at most one of each
    `_SPEC_ONLY_SECTIONS` among them and no other line that could be a level-2 heading, wherever it hides."""
    found = [h for h in markdown_headings(spec, "inline") if h.level <= 2]
    if not found:
        return None
    top, rest = found[0], found[1:]
    titles = [h.title for h in rest]
    if top.level != 1 or not lines[top.start].startswith("# ") or not _WORD_RE.search(top.title) \
            or any(line.strip() for line in lines[:top.start]):
        return None
    if any(h.level != 2 or h.nested or lines[h.start] != f"## {h.title}" for h in rest) \
            or len(set(titles)) != len(titles) or [t for t in titles if t not in _SPEC_ONLY_SECTIONS] != list(_SECTIONS):
        return None
    if sum(_LEVEL_TWO_RE.match(line) is not None for line in spec.splitlines()) != len(rest):
        return None
    return {h.title: range(h.start, stop) for h, stop in
            zip(rest, [*(h.start for h in rest[1:]), len(lines)], strict=True)}


def _certain(spec: str, sections: Mapping[str, range]) -> bool:
    """Whether the public sections start and end at the same lines however lists, quotes, HTML and link definitions are
    read."""
    loose = {h.start for h in markdown_headings(spec, "inline", "html_block", "list", "blockquote", "reference") if h.level <= 2}
    public = [sections[title] for title in _PUBLIC_SECTIONS]
    return {n for lines in public for n in lines if n in loose} == {lines.start for lines in public}


def _content_failures(spec: str, lines: list[str], sections: Mapping[str, range]) -> list[str]:
    """What the outlined sections still lack: a body each, a stated criterion, and a Unit outside code and comments."""
    blocks = shown_blocks(spec)
    prose = {n: lines[n] for at, _, code in blocks if not code for n in at}
    blank = [title for title, at in sections.items()
             if not any(where.start in at and _WORD_RE.search(content) for where, content, _ in blocks)]
    failures = [f"spec_section_blank: spec.md has nothing under {', '.join(f'`## {title}`' for title in blank)}."] if blank else []
    if not any(_CRITERION_RE.match(prose.get(n, "")) for n in sections[GOALS_TITLE]):
        failures.append(f"spec_criterion_missing: spec.md states no `- [ ] ` criterion under `## {GOALS_TITLE}`.")
    if not any(_UNIT_LINE_RE.match(prose.get(n, "")) for n in sections[_DAG_TITLE]):
        failures.append(_NO_UNIT)
    return failures


def generate_contract(spec: Read, scenario_dir: Path, entries: Entries) -> tuple[Optional[str], list[str]]:
    """``(the exact acceptance.md of this spec.md, [])``: its three public sections verbatim, each from its heading up to
    the next level-2 heading. Else ``(None, why not)`` in fixed text that quotes nothing it read."""
    text, problem = spec
    if text is None:
        return None, [f"spec_invalid: spec.md {problem}."] if problem else [SPEC_MISSING]
    failures = spec_failures(scenario_dir, HandoffState(text, None, False, entries))
    if contains_holdout_reference(text):
        failures.append("spec_references_private_material: spec.md refers to private verification material; describe the "
                        "behaviour instead.")
    if failures:  # without the CommonMark parser this names it, so nothing below runs without one
        return None, failures
    lines = LINE_BREAK_RE.split(text)
    sections = _sections(text, lines)
    if sections is None:
        return None, ["spec_outline: spec.md needs a first line `# Title`, then exactly these level-2 headings, once each, in "
                      f"this order, as plain unindented lines: {', '.join(f'`## {title}`' for title in _SECTIONS)}. Only "
                      f"{', '.join(f'`## {title}`' for title in _SPEC_ONLY_SECTIONS)} may be added. No other line may start "
                      "with exactly two `#`, also not in code, comments, lists or quotes. `###` and deeper headings are fine."]
    offsets = [0, *(m.end() for m in LINE_BREAK_RE.finditer(text)), len(text)]
    contract = "".join(text[offsets[at.start]:offsets[at.stop]] for at in map(sections.__getitem__, _PUBLIC_SECTIONS))
    if "\0" in text or _LONE_CR_RE.search(contract) or not _certain(text, sections):
        return None, ["spec_boundary_uncertain: a line under `## " + "`, `## ".join(_PUBLIC_SECTIONS) + "` of spec.md may be "
                      "a level-1 or level-2 heading: a `#` line in HTML, a list or a quote, or a `---` or `===` line directly "
                      "below text (put a blank line before a rule). NUL and, there, bare carriage returns are refused too."]
    failures = _content_failures(text, lines, sections)
    return (None, failures) if failures else (contract, [])


def contract_failures(spec: Read, acceptance: Read, scenario_dir: Path, entries: Entries) -> list[str]:
    """Why this delivered pair is not one Specification and the exact contract it generates (``[]``: it is)."""
    expected, failures = generate_contract(spec, scenario_dir, entries)
    text, problem = acceptance
    if text is None:
        return [*failures, f"acceptance_invalid: acceptance.md {problem}." if problem else ACCEPTANCE_MISSING]
    if _names_scenarios(text, scenario_dir, entries):
        failures.append("acceptance_references_private_material: acceptance.md refers to private verification material.")
    elif expected is not None and text != expected:
        failures.append("acceptance_differs: acceptance.md is not exactly what spec.md generates. Correct spec.md if needed, "
                        "then generate acceptance.md again; never edit it by hand.")
    return failures


# --- The contract before and after an amendment -----------------------------------------------------------------------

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
    unit: Optional[str]  # None: the implicit Unit
    reason: str
    decision_id: Optional[str]
    lifecycle: str  # ``completed`` or ``unfinished``, whatever evidence is left
    run_id: Optional[int]  # the one completing run
    original: Union[Version, Gap]
    result: Union[Version, Gap]

    @property
    def comparison(self) -> Optional[str]:
        """``changed`` or ``unchanged``, byte for byte; ``None`` unless both versions are proven."""
        if isinstance(self.original, Gap) or isinstance(self.result, Gap):
            return None
        return "unchanged" if self.original.data == self.result.data else "changed"
