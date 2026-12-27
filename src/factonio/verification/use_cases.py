"""Pure, fail-closed check that a Define output (`spec.md` / `acceptance.md`) states concrete use cases.

Headings and section boundaries are exactly those markdown-it-py's CommonMark parser reports. The document passes when
the first ``## Goals and acceptance criteria`` section (up to the next level-1 or level-2 heading; a later heading with
that title never reopens it) holds a ``Use cases`` heading of level 3 to 6 followed, before the next heading of any
level, by at least one complete unindented one-line entry `USE_CASE_SHAPE`: each label exactly once, in this case and
order, each value with a letter or digit. Every other line there is ignored. From the top of the file to the end of that
section no raw line holds a fence marker (three backticks or tildes), ``<`` or ``&``, so no code block, HTML, comment or
entity can hide or fake an entry.

The same module owns the promise those headings bound (Goals and Non-goals): its digest (`promise_digest`) and the marked
acceptance item a proposed change replaces (`promise_clause`, `proposed_change`).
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


def _tokens(text: str) -> list[Any]:
    """The CommonMark block tokens of ``text``. Raises `ImportError` without markdown-it-py."""
    from markdown_it import MarkdownIt

    return list(MarkdownIt("commonmark").parse(text))


def markdown_headings(text: str) -> list[Heading]:
    """Every heading the CommonMark parser reports, in document order. Raises `ImportError` without markdown-it-py."""
    tokens = _tokens(text)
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

_MARK = "- [ ] "  # the Define template's acceptance checkbox, unindented: the only evidence that a text is one requirement
_WRAP_RE = re.compile(r"[ \t]*(?:\r\n|\r|\n)[ \t]*")
_UNFINISHED_RE = re.compile(r"(?:[:,\u2026]|\.\.)[^\w\s]*\Z")  # more was to follow
_ENDED_RE = re.compile(r"[.!?][^\w\s]*\Z")


def _promise_range(headings: Sequence[Heading], title: str, line_count: int) -> range:
    """The lines of the first level-2 ``title`` section: its heading, up to the next level-1 or level-2 heading."""
    first = next((i for i, h in enumerate(headings) if h.level == 2 and h.title == title), None)
    if first is None:
        return range(0)
    return range(headings[first].start, next((h.start for h in headings[first + 1:] if h.level <= 2), line_count))


def _promise_section(lines: Sequence[str], headings: Sequence[Heading], title: str) -> list[str]:
    """The `_promise_range` of ``title``, each line without trailing whitespace and trailing blank lines dropped."""
    out = [lines[i].rstrip() for i in _promise_range(headings, title, len(lines))]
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


def _blocks(text: str) -> list[Any]:
    from markdown_it.tree import SyntaxTreeNode

    return list(SyntaxTreeNode(_tokens(text)).children)


def _paragraph(blocks: Sequence[Any]) -> Optional[str]:
    """The source text of ``blocks`` when they are exactly one paragraph, its line wraps read as spaces (a backslash line
    break is no wrap)."""
    text = blocks[0].children[0].content if len(blocks) == 1 and blocks[0].type == "paragraph" else "\\\n"
    return None if "\\\n" in text else _WRAP_RE.sub(" ", text)


def _complete(text: str) -> bool:
    """Is ``text`` one whole paragraph of its own: no list, quote, code or heading, and nothing left to follow?"""
    return _paragraph(_blocks(text)) is not None and _UNFINISHED_RE.search(text) is None


def _introduces(block: Any) -> bool:
    text = _paragraph([block]) if block is not None else None
    return text is not None and (_ENDED_RE.search(text) is None or _UNFINISHED_RE.search(text) is not None)


def _list_items(before: Any, block: Any, after: Any, lines: Sequence[str]) -> list[str]:
    """The complete marked items of the top-level list ``block`` that neither continue the text before them nor are
    continued by the block after the list."""
    out, led = [], _introduces(before)
    for item in block.children:
        text = _paragraph(item.children)
        last = item is block.children[-1] and after is not None and after.type != "heading"
        if text is not None and not led and lines[item.map[0]].startswith(_MARK) and _complete(text[4:]) \
                and not (last and _ENDED_RE.search(text) is None):
            out.append(text[4:])
        led = led or text is not None and _UNFINISHED_RE.search(text) is not None
    return out


def _goals_range(spec_text: str, blocks: Sequence[Any], line_count: int) -> range:
    """The lines of the one Goals section: empty when the text has another heading of that title or when a heading inside a
    quote or a list, which is an example, moves the section that `promise_digest` reads."""
    headings = markdown_headings(spec_text)
    root = [Heading(int(b.tag[1:]), b.map[0], b.map[1], b.children[0].content) for b in blocks if b.type == "heading"]
    goals = _promise_range(root, GOALS_TITLE, line_count)
    alone = sum(h.level == 2 and h.title == GOALS_TITLE for h in headings) == 1
    return goals if alone and goals == _promise_range(headings, GOALS_TITLE, line_count) else range(0)


def _marked_items(spec_text: str) -> list[str]:
    """The text of every complete top-level ``- [ ] `` item of Goals, outside its use cases and before any raw HTML (which
    may enclose what follows it)."""
    lines, tokens = LINE_BREAK_RE.split(spec_text), _tokens(spec_text)
    html = next((tok.map[0] for tok in tokens if tok.type == "html_block"), len(lines))
    blocks, out, cases = _blocks(spec_text), [], 0
    goals = _goals_range(spec_text, blocks, len(lines))
    for before, block, after in zip([None, *blocks], blocks, [*blocks[1:], None], strict=False):
        if block.type == "heading" and (not cases or int(block.tag[1:]) <= cases):
            cases = int(block.tag[1:]) if block.children[0].content == _USE_CASES_TITLE else 0
        elif block.type == "bullet_list" and not cases and block.map[0] in goals and block.map[0] < html:
            out += _list_items(before, block, after, lines)
    return out


def _mentions(spec_text: str, text: str) -> int:
    """How often the promise (Goals and Non-goals, examples and headings too) reads ``text``, white space folded."""
    headings, count = markdown_headings(spec_text), len(LINE_BREAK_RE.split(spec_text))
    promise = [_promise_range(headings, title, count) for title in (GOALS_TITLE, NON_GOALS_TITLE)]
    return sum(" ".join(tok.content.split()).count(" ".join(text.split())) for tok in _tokens(spec_text)
               if tok.content and tok.map and any(tok.map[0] in lines for lines in promise))


def promise_clause(spec_text: str, wanted: str) -> Optional[str]:
    """The one complete marked acceptance item (`_marked_items`) that reads exactly ``wanted``, only line wraps apart, or
    ``None`` when there is none or the promise reads so anywhere else. Which part of a longer text is a requirement is
    never inferred. `ImportError` as for `promise_digest`."""
    clause = _WRAP_RE.sub(" ", wanted.strip())
    return clause if clause in _marked_items(spec_text) and _mentions(spec_text, clause) == 1 else None


def proposed_change(metadata: Any, spec_text: Optional[str]) -> Optional[tuple[str, str]]:
    """``(current item, its complete replacement)`` of an assessment's optional ``proposal``, only while ``current`` is
    one whole marked acceptance item now (`promise_clause`) and ``proposed`` can stand in its place: one complete, different
    paragraph that ends as a sentence if ``current`` does. Anything else proposes nothing, and never invalidates the outcome
    beside it."""
    proposal = metadata.get("proposal") if isinstance(metadata, Mapping) else None
    if not isinstance(proposal, Mapping) or set(proposal) != {"current", "proposed"} or spec_text is None \
            or not all(isinstance(text, str) and text.strip() for text in proposal.values()):
        return None
    new = proposal["proposed"].strip()
    try:
        current = promise_clause(spec_text, proposal["current"])
        if current is None or not _complete(new) or " ".join(new.split()) == " ".join(current.split()):
            return None
    except ImportError:  # no CommonMark parser: neither text can be checked
        return None
    return None if _ENDED_RE.search(current) and not _ENDED_RE.search(new) else (current, new)
