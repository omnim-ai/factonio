"""Pure check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

A file passes when a ``Use cases`` heading of level 3 or deeper inside ``## Goals and acceptance criteria`` holds at
least one use case: a list item or heading block carrying `USE_CASE_LABELS` in that order.
"""

from __future__ import annotations

import re

USE_CASE_LABELS = ("Starting state:", "Action:", "Expected:")
_GOALS_HEADING_RE = re.compile(r"^##[ \t]+Goals and acceptance criteria[ \t]*$", re.MULTILINE)
_USE_CASES_HEADING_RE = re.compile(r"^(#{3,6})[ \t]+Use cases[ \t]*$", re.MULTILINE | re.IGNORECASE)
_ANY_HEADING_RE = re.compile(r"^(#{1,6})[ \t]", re.MULTILINE)
# A use case starts at a heading or at a list item indented by at most one space; nested items stay inside it.
_USE_CASE_START_RE = re.compile(r"^(?:#{1,6}[ \t]| ?(?:[-*+]|\d+[.)])[ \t])", re.MULTILINE)


def _section(text: str, start: int, level: int) -> str:
    """``text`` from ``start`` up to the next heading of level ``level`` or shallower."""
    for heading in _ANY_HEADING_RE.finditer(text, start):
        if len(heading.group(1)) <= level:
            return text[start:heading.start()]
    return text[start:]


def _is_use_case(entry: str) -> bool:
    """True when every `USE_CASE_LABELS` label appears in ``entry``, in that order."""
    at = 0
    for label in USE_CASE_LABELS:
        at = entry.find(label, at)
        if at < 0:
            return False
        at += len(label)
    return True


def _use_cases_block_ok(block: str) -> bool:
    starts = [m.start() for m in _USE_CASE_START_RE.finditer(block)]
    bounds = zip([0, *starts], [*starts, len(block)], strict=True)
    return any(_is_use_case(block[lo:hi]) for lo, hi in bounds)


def has_use_cases(text: str) -> bool:
    """True when a ``Use cases`` heading (level 3 or deeper) inside ``## Goals and acceptance criteria`` holds at
    least one use case: a heading or list item carrying ``Starting state:``, ``Action:`` and ``Expected:`` in order."""
    for goals in _GOALS_HEADING_RE.finditer(text):
        section = _section(text, goals.end(), 2)
        for heading in _USE_CASES_HEADING_RE.finditer(section):
            if _use_cases_block_ok(_section(section, heading.end(), len(heading.group(1)))):
                return True
    return False
