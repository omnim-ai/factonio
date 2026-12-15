"""Pure, fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

``## Goals and acceptance criteria`` is plain text: no Markdown inside it is interpreted. The one accepted shape: one or
more ``Use cases`` headings of level 3 to 6 inside that section, each followed (up to the next heading) by at least one
entry and only by blank lines and unindented one-line entries `USE_CASE_SHAPE`. Each label appears exactly once in its
entry, in this case and order, and each value holds a letter or digit. From the top of the file to the end of that
section no line holds a fence marker (three backticks or tildes), ``<`` or ``&``, so no code block, HTML, comment or
entity can hide or fake an entry. Anything else refuses.
"""

from __future__ import annotations

import re

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
USE_CASE_SHAPE = "- Starting state: the state before. Action: what happens. Expected: the observable result."
_GOALS_TITLE = "Goals and acceptance criteria"
_USE_CASES_TITLE = "Use cases"
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_NOT_PLAIN_RE = re.compile(r"```|~~~|[<&]")
_ENTRY_RE = re.compile(r"- Starting state: (.+) Action: (.+) Expected: (.+)")
_WORD_RE = re.compile(r"[^\W_]")
# Markdown's line endings only: `str.splitlines` also splits on characters such as U+2028 that Markdown keeps in a line.
_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


def _heading(line: str) -> tuple[int, str] | None:
    """``(level, title)`` of an ATX heading; a setext underline counts as a level-2 boundary with no title."""
    match = _HEADING_RE.match(line)
    if match:
        return len(match.group(1)), match.group(2) or ""
    return (2, "") if _SETEXT_RE.match(line) else None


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


def _block_ok(block: list[str]) -> bool:
    entries = [line for line in block if line.strip()]
    return bool(entries) and all(_is_entry(line) for line in entries)


def has_use_cases(text: str) -> bool:
    """True only for the module's one accepted shape: plain text down to the end of ``## Goals and acceptance
    criteria``, whose every ``Use cases`` heading holds nothing but `USE_CASE_SHAPE` entries."""
    lines = _LINE_BREAK_RE.split(text)
    blocks, end = _use_case_blocks(lines)
    if any(_NOT_PLAIN_RE.search(line) for line in lines[:end]):
        return False
    return bool(blocks) and all(_block_ok(block) for block in blocks)
