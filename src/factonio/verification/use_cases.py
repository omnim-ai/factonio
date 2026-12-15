"""Pure, fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

``## Goals and acceptance criteria`` is plain text: no Markdown inside it is interpreted. The document passes when a
``Use cases`` ATX heading of level 3 to 6 inside that section (one to six ``#`` at column 0, one space, then the title;
closing hashes allowed; setext headings never count) is followed, before the next heading,
by at least one complete unindented one-line entry `USE_CASE_SHAPE`: each label exactly once, in this case and order,
each value with a letter or digit. Every other line there is ignored. From the top of the file to the end of that
section no line holds a fence marker (three backticks or tildes), ``<`` or ``&``, so no code block, HTML, comment or
entity can hide or fake an entry.
"""

from __future__ import annotations

import re

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
USE_CASE_SHAPE = "- Starting state: the state before. Action: what happens. Expected: the observable result."
_GOALS_TITLE = "Goals and acceptance criteria"
_USE_CASES_TITLE = "Use cases"
# One to six `#` at column 0, exactly one space, a title starting with a non-space, optional ` #...` and trailing spaces.
_HEADING_RE = re.compile(r"(#{1,6}) (\S.*?)(?: #+)? *")
_NOT_PLAIN_RE = re.compile(r"```|~~~|[<&]")
_ENTRY_RE = re.compile(r"- Starting state: (.+) Action: (.+) Expected: (.+)")
_WORD_RE = re.compile(r"[^\W_]")
# Markdown's line endings only: `str.splitlines` also splits on characters such as U+2028 that Markdown keeps in a line.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


def _heading(line: str) -> tuple[int, str] | None:
    """``(level, title)`` of an ATX heading. Only ATX headings count: a line of only ``-`` or ``=``, bare hashes, a tab
    after the hashes or an indented hash line is never a heading, so it never ends a section or opens a block."""
    match = _HEADING_RE.fullmatch(line)
    return (len(match.group(1)), match.group(2)) if match else None


def _use_case_blocks(lines: list[str]) -> tuple[list[list[str]], int]:
    """The lines under each ``Use cases`` heading (level 3+) inside ``## Goals and acceptance criteria``, up to the
    next heading of any level, and the index just past the last line of the last such section."""
    blocks: list[list[str]] = []
    block: list[str] | None = None
    in_goals = False
    end = 0
    for index, line in enumerate(lines):
        heading = _heading(line)
        if heading is None:
            if block is not None:
                block.append(line)
        else:
            level, title = heading
            block = None
            if level <= 2:
                in_goals = level == 2 and title == _GOALS_TITLE
            elif in_goals and title == _USE_CASES_TITLE:
                block = []
                blocks.append(block)
        if in_goals:
            end = index + 1
    return blocks, end


def _is_entry(raw: str) -> bool:
    line = raw.rstrip()
    match = _ENTRY_RE.fullmatch(line)
    if match is None:
        return False
    if any(len(re.findall(re.escape(label), line, re.IGNORECASE)) != 1 for label in USE_CASE_LABELS):
        return False
    return all(_WORD_RE.search(value) for value in match.groups())


def has_use_cases(text: str) -> bool:
    """True only when the text is plain down to the end of ``## Goals and acceptance criteria`` and some line under one
    of its ``Use cases`` headings is a complete `USE_CASE_SHAPE` entry."""
    lines = _LINE_BREAK_RE.split(text)
    blocks, end = _use_case_blocks(lines)
    if any(_NOT_PLAIN_RE.search(line) for line in lines[:end]):
        return False
    return any(_is_entry(line) for block in blocks for line in block)
