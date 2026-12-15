"""Pure, fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

The one accepted shape, outside code fences and HTML comments: inside ``## Goals and acceptance criteria``, one or
more ``Use cases`` headings of level 3 to 6, each followed (up to the next heading) by at least one entry and only by
blank lines and unindented one-line entries `USE_CASE_SHAPE`. Each label appears exactly once in its entry (outside
`inline code`), in this case and order, and each value holds a letter or digit. Anything else refuses.
"""

from __future__ import annotations

import re

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
USE_CASE_SHAPE = "- Starting state: <state>. Action: <action>. Expected: <observable result>."
_GOALS_TITLE = "Goals and acceptance criteria"
_USE_CASES_TITLE = "Use cases"
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_COMMENT_RE = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
_ENTRY_RE = re.compile(r"- Starting state: (.+) Action: (.+) Expected: (.+)")
_WORD_RE = re.compile(r"[^\W_]")
# An inline code span reads as the word ``code``: a label quoted in backticks is a value, not a label.
_CODE_SPAN_RE = re.compile(r"`[^`]*`")
# Stands in for every fenced line: never blank, a heading or an entry, so a fence inside a Use cases block refuses.
_FENCED = "<fenced>"


def _closes(line: str, fence: str) -> bool:
    close = _FENCE_CLOSE_RE.match(line)
    return close is not None and close.group(1)[0] == fence[0] and len(close.group(1)) >= len(fence)


def _visible_lines(text: str) -> list[str]:
    """``text``'s lines with HTML comments removed and every fenced line (delimiters included) masked; an unclosed
    fence masks the rest of the text."""
    lines: list[str] = []
    fence = ""
    for line in _COMMENT_RE.sub("", text).splitlines():
        if fence:
            fence = "" if _closes(line, fence) else fence
            lines.append(_FENCED)
            continue
        opened = _FENCE_OPEN_RE.match(line)
        fence = opened.group(1) if opened else ""
        lines.append(_FENCED if opened else line)
    return lines


def _heading(line: str) -> tuple[int, str] | None:
    """``(level, title)`` of an ATX heading; a setext underline counts as a level-2 boundary with no title."""
    match = _HEADING_RE.match(line)
    if match:
        return len(match.group(1)), match.group(2) or ""
    return (2, "") if _SETEXT_RE.match(line) else None


def _use_case_blocks(lines: list[str]) -> list[list[str]]:
    """The lines under each ``Use cases`` heading (level 3+) inside ``## Goals and acceptance criteria``, up to the
    next heading of any level."""
    blocks: list[list[str]] = []
    block: list[str] | None = None
    in_goals = False
    for line in lines:
        heading = _heading(line)
        if heading is None:
            if block is not None:
                block.append(line)
            continue
        level, title = heading
        block = None
        if level <= 2:
            in_goals = level == 2 and title == _GOALS_TITLE
        elif in_goals and title == _USE_CASES_TITLE:
            block = []
            blocks.append(block)
    return blocks


def _is_entry(raw: str) -> bool:
    line = _CODE_SPAN_RE.sub("code", raw.rstrip())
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
    """True only for the module's one accepted shape: every ``Use cases`` heading (level 3 to 6) inside
    ``## Goals and acceptance criteria`` holds at least one entry and nothing but `USE_CASE_SHAPE` entries."""
    blocks = _use_case_blocks(_visible_lines(text))
    return bool(blocks) and all(_block_ok(block) for block in blocks)
