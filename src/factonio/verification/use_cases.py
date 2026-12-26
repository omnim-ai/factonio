"""Pure, fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

Headings and section boundaries are exactly those markdown-it-py's CommonMark parser reports. The document passes when
the first ``## Goals and acceptance criteria`` section (up to the next level-1 or level-2 heading; a later heading with
that title never reopens it) holds a ``Use cases`` heading of level 3 to 6 followed, before the next heading of any
level, by at least one complete unindented one-line entry `USE_CASE_SHAPE`: each label exactly once, in this case and
order, each value with a letter or digit. Every other line there is ignored. From the top of the file to the end of that
section no raw line holds a fence marker (three backticks or tildes), ``<`` or ``&``, so no code block, HTML, comment or
entity can hide or fake an entry.

The same module owns the promise those headings bound (Goals and Non-goals): its digest (`promise_digest`) and the exact
clause a proposed change replaces (`promise_clause`, `proposed_change`).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, NamedTuple, Optional, Sequence

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
USE_CASE_SHAPE = "- Starting state: the state before. Action: what happens. Expected: the observable result."
GOALS_TITLE = "Goals and acceptance criteria"
NON_GOALS_TITLE = "Non-goals"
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


def markdown_headings(text: str) -> list[Heading]:
    """Every heading the CommonMark parser reports, in document order. Raises `ImportError` without markdown-it-py."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(text)
    return [Heading(int(tok.tag[1:]), tok.map[0], tok.map[1], tokens[i + 1].content)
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


# --- The promise: Goals and Non-goals -----------------------------------------------------------------------------

_ITEM_RE = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?")
_SENTENCE_END_RE = re.compile(r"[.!?][\"')\]`*_\u201d\u2019]*\Z")


def _promise_section(lines: Sequence[str], headings: Sequence[Any], title: str) -> list[str]:
    """The first level-2 ``title`` section (heading included, up to the next level-1 or level-2 heading), each line
    without trailing whitespace and trailing blank lines dropped."""
    first = next((i for i, h in enumerate(headings) if h.level == 2 and h.title == title), None)
    if first is None:
        return []
    end = next((h.start for h in headings[first + 1:] if h.level <= 2), len(lines))
    out = [line.rstrip() for line in lines[headings[first].start:end]]
    while out and not out[-1]:
        out.pop()
    return out


def promise_digest(spec_text: str) -> Optional[str]:
    """The sha256 of the promise in ``spec.md``: its first ``## Goals and acceptance criteria`` and ``## Non-goals``
    sections (CommonMark headings), trailing whitespace on each line ignored. ``None`` without a Goals section; raises
    `ImportError` without markdown-it-py, so the caller refuses instead of guessing."""
    headings = markdown_headings(spec_text)
    lines = LINE_BREAK_RE.split(spec_text)
    goals = _promise_section(lines, headings, GOALS_TITLE)
    if not goals:
        return None
    payload = json.dumps([goals, _promise_section(lines, headings, NON_GOALS_TITLE)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _clauses(section: Sequence[str]) -> list[str]:
    """The list items and paragraphs under one section's headings, each folded to one line without its list mark."""
    out, fresh = list[str](), True
    for line in section:
        mark = _ITEM_RE.match(line)
        if not line.strip() or line.startswith("#"):
            fresh = True
        elif fresh or mark is not None:
            out.append(" ".join((line[mark.end():] if mark else line).split()))
            fresh = False
        else:
            out[-1] += " " + " ".join(line.split())
    return out


def _whole(before: str, clause: str, after: str) -> bool:
    """Is ``clause`` one or more whole sentences between ``before`` and ``after`` of the same list item or paragraph?"""
    opens = not before or before.endswith(" ") and _SENTENCE_END_RE.search(before.rstrip()) is not None \
        and not clause[0].islower()
    closes = not after or after.startswith(" ") and _SENTENCE_END_RE.search(clause) is not None \
        and not after.lstrip()[0].islower()
    return opens and closes


def promise_clause(spec_text: str, wanted: str) -> Optional[str]:
    """The clause of ``spec_text``'s promise (Goals and Non-goals) that reads exactly ``wanted``, white space folded: a
    whole list item or paragraph, or whole sentences of one. ``None`` when the promise does not hold it exactly once or
    holds it only inside a longer sentence. `ImportError` as for `promise_digest`."""
    headings, lines = markdown_headings(spec_text), LINE_BREAK_RE.split(spec_text)
    clauses = [c for title in (GOALS_TITLE, NON_GOALS_TITLE) for c in _clauses(_promise_section(lines, headings, title))]
    clause = " ".join(wanted.split())
    if not clause or sum(c.count(clause) for c in clauses) != 1:
        return None
    before, _, after = next(c for c in clauses if clause in c).partition(clause)
    return clause if _whole(before, clause, after) else None


def proposed_change(metadata: Any, spec_text: Optional[str]) -> Optional[tuple[str, str]]:
    """``(current clause, its complete replacement)`` of an assessment's optional ``proposal``, only while ``current`` is
    one whole clause of the Specification's promise now (`promise_clause`); anything else proposes nothing, and never
    invalidates the outcome beside it."""
    proposal = metadata.get("proposal") if isinstance(metadata, Mapping) else None
    if not isinstance(proposal, Mapping) or set(proposal) != {"current", "proposed"} or spec_text is None \
            or not all(isinstance(text, str) and text.strip() for text in proposal.values()):
        return None
    try:
        current, new = promise_clause(spec_text, proposal["current"]), proposal["proposed"].strip()
    except ImportError:  # no CommonMark parser: the clause cannot be checked
        return None
    return None if current is None or " ".join(new.split()) == current else (current, new)
