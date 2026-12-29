"""Pure rules of the public acceptance text: the use cases a Define output must state and the one Acceptance Contract a
Behavior Check is assigned.

`has_use_cases` is the fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

Headings and section boundaries are exactly those markdown-it-py's CommonMark parser reports. The document passes when
the first ``## Goals and acceptance criteria`` section (up to the next level-1 or level-2 heading; a later heading with
that title never reopens it) holds a ``Use cases`` heading of level 3 to 6 followed, before the next heading of any
level, by at least one complete unindented one-line entry `USE_CASE_SHAPE`: each label exactly once, in this case and
order, each value with a letter or digit. Every other line there is ignored. From the top of the file to the end of that
section no raw line holds a fence marker (three backticks or tildes), ``<`` or ``&``, so no code block, HTML, comment or
entity can hide or fake an entry.

`select_contract` picks the bytes a new Behavior Check gets, `assignment_evidence` binds them to its Card in the round's
``spawn_verify`` receipt, and `assignment_history` says what any such receipt, old or damaged, proves about them.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY
from .panel_parts.stamps import BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, panel_roster

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
USE_CASE_SHAPE = "- Starting state: the state before. Action: what happens. Expected: the observable result."
GOALS_TITLE = "Goals and acceptance criteria"
_USE_CASES_TITLE = "Use cases"
_NOT_PLAIN_RE = re.compile(r"```|~~~|[<&]")
_ENTRY_RE = re.compile(r"- Starting state: (.+) Action: (.+) Expected: (.+)")
_WORD_RE = re.compile(r"[^\W_]")
# The line endings markdown-it-py normalizes, so its line maps index these lines (`str.splitlines` also splits on U+2028).
LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


class Heading(NamedTuple):
    level: int
    start: int  # first source line of the heading
    stop: int  # first source line after it
    title: str
    nested: bool = False  # inside a block quote or list item


def markdown_headings(text: str) -> list[Heading]:
    """Every heading the CommonMark parser reports, in document order. Raises `ImportError` without markdown-it-py."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(text)
    return [Heading(int(tok.tag[1:]), tok.map[0], tok.map[1], tokens[i + 1].content, tok.level > 0)
            for i, tok in enumerate(tokens) if tok.type == "heading_open" and tok.map]


def _goals_section(headings: list[Heading], line_count: int) -> tuple[int, list[range]] | None:
    """The line index ending the first Goals section and the line ranges under each ``Use cases`` heading inside it,
    or None without a Goals section."""
    first = next((i for i, h in enumerate(headings) if h.level == 2 and h.title == GOALS_TITLE), None)
    if first is None:
        return None
    after = headings[first + 1:]
    inside = next((i for i, h in enumerate(after) if h.level <= 2), len(after))
    starts = [h.start for h in after] + [line_count]
    blocks = [range(h.stop, starts[i + 1]) for i, h in enumerate(after[:inside])
              if h.level >= 3 and h.title == _USE_CASES_TITLE]
    return starts[inside], blocks


def _is_entry(raw: str) -> bool:
    line = raw.rstrip()
    match = _ENTRY_RE.fullmatch(line)
    if match is None:
        return False
    if any(len(re.findall(re.escape(label), line, re.IGNORECASE)) != 1 for label in USE_CASE_LABELS):
        return False
    return all(_WORD_RE.search(value) for value in match.groups())


def has_use_cases(text: str) -> bool:
    """True only when the text is plain down to the end of the first ``## Goals and acceptance criteria`` and some line
    under one of its ``Use cases`` headings is a complete `USE_CASE_SHAPE` entry. Raises `ImportError` when
    markdown-it-py cannot be imported, so the caller can refuse instead of guessing."""
    lines = LINE_BREAK_RE.split(text)
    section = _goals_section(markdown_headings(text), len(lines))
    if section is None:
        return False
    end, blocks = section
    if any(_NOT_PLAIN_RE.search(line) for line in lines[:end]):
        return False
    return any(_is_entry(lines[index]) for block in blocks for index in block)


# --- The Acceptance Contract assigned to a Behavior Check --------------------------------------------------------------

ASSIGNMENT_KEY = "behavior_assignment"
ASSIGNMENT_SCHEMA_VERSION = 1
ACCEPTANCE_DOCUMENT, SPEC_GOALS = "acceptance_document", "spec_goals"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_CARD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_BEHAVIOR_CARD_KEYS = (*BEHAVIOR_TASK_KEYS, "behavior_card_id", "blackbox_card_id")
_ROUND_KEYS = frozenset({*CODE_TASK_KEYS, *_BEHAVIOR_CARD_KEYS, "panel_lanes", "blackbox_mode", "acceptance_contract",
                         "acceptance_path", ASSIGNMENT_KEY})  # any of them says what the round's lanes were


# The first line of a direct Build Specification: the digest of the request its Goals fence holds.
REQUEST_RECORD = "<!-- factonio direct-build request sha256:{} -->"
_SPEC_SECTIONS = ("non-goals", "technical approach", "verification commands", "task dag", "verification gap analysis",
                  "provenance")
_MARKED_RE = re.compile(r"^ {0,3}(#{1,2})(?=[ \t]|$)(.*)$", re.MULTILINE)
_UNDERLINED_RE = re.compile(rf"^ {{0,3}}(?:{'|'.join(_SPEC_SECTIONS)})[ \t]*\n {{0,3}}(?:-+|=+)[ \t]*$", re.MULTILINE | re.IGNORECASE)
_DOCUMENT_INFO = frozenset({"text", "markdown", "md"})  # what a fence that quotes a document says it holds


def _line_offsets(text: str) -> list[int]:
    """Where each line of ``text`` starts, then where it ends."""
    return [0, *(m.end() for m in LINE_BREAK_RE.finditer(text)), len(text)]


def _may_hide_section(block: Any) -> bool:
    """Whether a closed code fence or HTML block may be one the author left open, so that it holds the start of the next
    section and closed only on a later block's marker. Shell ``#`` comments are no such sign, nor are the headings of a
    quoted document: a fence that says so, or a longer one around a shorter fence."""
    marked, underlined = _MARKED_RE.findall(block.content), _UNDERLINED_RE.search(block.content)
    if not marked and not underlined:
        return False
    if block.type == "html_block":
        return True
    mark, info = block.markup[0], block.info.strip().lower()
    inner = re.findall(rf"^ {{0,3}}({mark}{{3,}})", block.content, re.MULTILINE)
    if inner and info in {"", *_DOCUMENT_INFO}:
        return any(len(run) >= len(block.markup) for run in inner)  # a fence never holds an opening marker of its own length
    return bool(inner or underlined) or any(
        marks == "##" and (info not in _DOCUMENT_INFO or title.strip(" \t#").lower() in _SPEC_SECTIONS)
        for marks, title in marked)


def _certain_blocks(text: str, start: int, stop: int) -> bool:
    """Whether every code fence and HTML block between these lines of ``text`` ends where its author meant it to, as far
    as `_may_hide_section` can tell: its text cannot tell a quoted document, or only ``#`` lines, from a section swallowed
    the same way. A fence holding exactly the request the document records is certain."""
    from markdown_it import MarkdownIt

    offsets = _line_offsets(text)

    def recorded(block: Any) -> bool:
        held = text[offsets[block.map[0] + 1]:offsets[block.map[1] - 1]].removesuffix("\n")
        return text.startswith(REQUEST_RECORD.format(hashlib.sha256(held.encode("utf-8")).hexdigest()) + "\n")

    blocks = [tok for tok in MarkdownIt("commonmark").parse(text)
              if tok.type in ("fence", "html_block") and tok.map and start <= tok.map[0] < stop]
    return not any(_may_hide_section(b) and (b.type == "html_block" or not recorded(b)) for b in blocks)


def _ends_open_text(span: str) -> bool:
    """Whether a level-1 heading written after ``span`` is one, on that very line: no code fence or HTML block is open."""
    padded = f"{span}\n\n"
    last = markdown_headings(f"{padded}# End\n")[-1]
    return (last.level, last.start, last.nested) == (1, len(LINE_BREAK_RE.findall(padded)), False)


def goals_span(raw: bytes) -> bytes:
    """The exact bytes of the first top-level ``## Goals and acceptance criteria`` of a Specification, heading included,
    up to the next level-1 or level-2 heading or the end of the file. ``ValueError`` when that span is missing, empty or
    not certain: a quoted or listed heading could end it, or a code fence or HTML block left open holds what follows, to
    the end of the file or up to a later block's marker.
    Raises `ImportError` without markdown-it-py."""
    text = raw.decode("utf-8")
    headings = [h for h in markdown_headings(text) if h.level <= 2]
    first = next((i for i, h in enumerate(headings) if h.level == 2 and h.title == GOALS_TITLE and not h.nested), None)
    if first is None:
        raise ValueError(f"it has no `## {GOALS_TITLE}` section")
    goals, after = headings[first], headings[first + 1:first + 2]
    offsets = _line_offsets(text)
    end = offsets[after[0].start] if after else len(text)
    span = text[offsets[goals.start]:end]
    if not text[offsets[goals.stop]:end].strip():
        raise ValueError(f"its `## {GOALS_TITLE}` section is empty")
    if "\0" in span or any(h.nested for h in after):
        raise ValueError(f"the end of its `## {GOALS_TITLE}` section is not certain")
    if not after and not _ends_open_text(span):
        raise ValueError(f"its `## {GOALS_TITLE}` section leaves a code fence or HTML block open")
    if not _certain_blocks(text, goals.start, after[0].start if after else len(offsets)):
        raise ValueError(f"a code fence or HTML block of its `## {GOALS_TITLE}` section may hold the start of the next "
                         "section: close it, mark a fence that quotes a document `markdown`, or supply `acceptance.md`")
    return span.encode("utf-8")


def select_contract(document: Optional[bytes], specification: Optional[bytes]) -> tuple[str, bytes]:
    """``(source, bytes)`` of the contract a new Behavior Check gets: the eligible `acceptance.md` whole, else only the
    Goals of the Specification (`goals_span`). ``ValueError`` when neither can be told for certain."""
    if document is not None:
        return ACCEPTANCE_DOCUMENT, document
    if specification is None:
        raise ValueError("it could not be read")
    return SPEC_GOALS, goals_span(specification)


def _behavior_cards(evidence: Mapping[str, Any]) -> list[Any]:
    """Every Behavior Check Card id a ``spawn_verify`` row records, canonical or legacy, a Panel's lanes included."""
    lanes = evidence.get("panel_lanes")
    rows = [evidence, *(lane for lane in lanes if isinstance(lane, Mapping))] if isinstance(lanes, list) else [evidence]
    return [row[k] for row in rows for k in _BEHAVIOR_CARD_KEYS if row.get(k) is not None]


def _mechanical_only(evidence: Mapping[str, Any]) -> bool:
    return evidence.get("blackbox_mode") in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY


def _recorded_assignment(evidence: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The assignment ``evidence`` records, ``None`` unless it is exactly what `assignment_evidence` makes and the rest
    of the row agrees with it."""
    found = evidence.get(ASSIGNMENT_KEY)
    if not isinstance(found, Mapping):
        return None
    card, source, sha256 = found.get("card_id"), found.get("source"), found.get("sha256")
    cards = _behavior_cards(evidence)
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256) or type(found.get("schema_version")) is not int \
            or source not in (ACCEPTANCE_DOCUMENT, SPEC_GOALS) or not isinstance(card, str) or not _CARD_ID_RE.fullmatch(card):
        return None
    whole = {"schema_version": ASSIGNMENT_SCHEMA_VERSION, "role": "behavior", "card_id": card, "source": source,
             "sha256": sha256, "version": f"sha256:{sha256}"}
    panel = evidence.get("panel_lanes") is not None or evidence.get("rigor") == "high"
    agrees = bool(cards) and all(c == card for c in cards) and card not in [evidence.get(k) for k in CODE_TASK_KEYS] \
        and not (panel and panel_roster(evidence).problem) and not _mechanical_only(evidence) \
        and (evidence.get("acceptance_contract") is True) == (source == ACCEPTANCE_DOCUMENT)
    return whole if agrees and dict(found) == whole else None


def assignment_evidence(evidence: Mapping[str, Any], source: Optional[str], sha256: Optional[str]) -> dict[str, Any]:
    """The receipt fields binding the contract to the Behavior Check Card the round's ``evidence`` names; ``{}`` for a
    round without one. ``ValueError`` when the two do not match, so no such receipt is recorded."""
    cards = _behavior_cards(evidence)
    if source is None and not cards:
        return {}
    fields = {ASSIGNMENT_KEY: {"schema_version": ASSIGNMENT_SCHEMA_VERSION, "role": "behavior",
                               "card_id": cards[0] if cards else None, "source": source, "sha256": sha256,
                               "version": f"sha256:{sha256}"},
              **({"acceptance_contract": True} if source == ACCEPTANCE_DOCUMENT else {})}
    if _recorded_assignment({**evidence, **fields}) is None:
        raise ValueError("the round's Behavior Check and its assigned Acceptance Contract do not match")
    return fields


def assignment_history(evidence: Mapping[str, Any], intact: Callable[[str], bool]) -> Optional[dict[str, Any]]:
    """What a ``spawn_verify`` row proves about its Behavior Check's contract, as a read serves it: ``state`` ``assigned``
    (valid, and ``intact(sha256)`` observed that version's bytes), ``unavailable``, ``version_not_recorded`` (a round from
    before versions) or ``not_applicable`` (recorded as having no Behavior Check). Only a valid assignment's own fields
    are repeated. ``None``: the row records no lane at all, so nothing says it had a Behavior Check."""
    if not _ROUND_KEYS & evidence.keys():
        return None
    if ASSIGNMENT_KEY not in evidence:
        earned_away = _mechanical_only(evidence) and not _behavior_cards(evidence)
        return {"state": "not_applicable" if earned_away else "version_not_recorded"}
    found = _recorded_assignment(evidence)
    if found is None:
        return {"state": "unavailable"}
    return {**found, "state": "assigned" if intact(found["sha256"]) else "unavailable"}
