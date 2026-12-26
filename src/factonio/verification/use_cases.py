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
import unicodedata
from typing import Any, Iterator, Mapping, NamedTuple, Optional, Sequence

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

_CHECKBOX_RE = re.compile(r"\A\[[ xX]\]\s+")
# A sentence inside a paragraph or list item counts as a requirement of its own only on positive evidence, so a period alone
# proves nothing (`Assoc.`, `U.S.`). What a cut needs is in `_cut`; anything these patterns do not settle is withheld.
_ASIDE_RE = re.compile(  # code, a quote, emphasis or brackets, each closed: its text is never a requirement of its own
    r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)|\"[^\"]*\"|\u201c[^\u201c\u201d]*\u201d|(\*+)[^*]+\2|(?<!\w)_[^_]+_(?!\w)|\([^()]*\)|\[[^\[\]]*\]")
_APOSTROPHE_RE = re.compile(r"(?<=[A-Za-z])['\u2019](?=[a-z])")
_EXAMPLE_RE = re.compile(r":(?:\s|\Z)|&#?\w+;|\bexample|\be\.g\.|\bsuch as\b", re.IGNORECASE)
_STOP_RE = re.compile(r"(?<!\.)(?<!\.[^\W\d])[.!?]\Z")
_OPENING_RE = re.compile(  # a subject and its verb phrase, or a command with its object: never the rest of a name
    r"(?:It|They|These|Those|This|The|You|We|There|Every|Each|Nothing|Never|Always|If|When|Is|Are|Does|Do) [a-z]|"
    r"(?:Add|Allow|Ask|Block|Check|Count|Create|Delete|Disclose|Draw|Explain|Hide|Keep|List|Log|Offer|Open|Preserve|Read|Record|"
    r"Refuse|Reject|Remove|Report|Require|Return|Run|Save|Send|Serve|Show|Stop|Store|Use|Validate|Verify|Warn|Write) "
    r"(?:(?:a|all|an|any|each|every|it|its|no|only|the|their|them|these|this|those)\b|[a-z]+s[.!?](?:\s|\Z))")
_COLON_RE = re.compile(r":[\"')\]`*_\u201d\u2019]*\Z")
_ENDED_RE = re.compile(r"[.!?][\"')\]`*_\u201d\u2019]*\Z")
_LED_BLOCKS = ("bullet_list", "ordered_list", "fence", "code_block", "blockquote")


class _Text(NamedTuple):
    text: str  # white space folded, without its list mark and checkbox
    required: bool  # a whole requirement: no example, quote, HTML, lead-in or part of a longer list item
    plain: bool  # no inline HTML, so its sentences can be told apart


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


def _leads(block: Any, following: Any) -> bool:
    """Is ``block`` a paragraph that only introduces what follows it (a colon, or a list or example before it ended)?"""
    if block is None or block.type != "paragraph":
        return False
    text = block.children[0].content
    return _COLON_RE.search(text) is not None or following is not None and following.type in _LED_BLOCKS \
        and _ENDED_RE.search(text) is None


def _texts(parent: Any, whole: bool) -> Iterator[tuple[int, _Text]]:
    """``(first line, text)`` of every text block in ``parent`` but headings. ``whole``: could it hold a requirement?"""
    blocks, item = parent.children, parent.type == "list_item"
    for before, block, after in zip([None, *blocks], blocks, [*blocks[1:], None], strict=False):
        own = whole and not _leads(before, block)
        if block.type == "paragraph":
            text = block.children[0].content
            yield block.map[0], _Text(
                " ".join((_CHECKBOX_RE.sub("", text) if item and before is None else text).split()),
                own and not _leads(block, after) and not (item and after is not None),
                all(child.type != "html_inline" for child in block.children[0].token.children or ()))
        elif block.children and block.type != "heading":
            yield from _texts(block, own and block.type != "blockquote" and not (item and block.type in _LED_BLOCKS))
        elif not block.children and block.content:
            yield block.map[0], _Text(" ".join(block.content.split()), False, False)


def _promise_texts(spec_text: str) -> list[_Text]:
    """Every text block under the headings of Goals and Non-goals, as the CommonMark parser bounds it."""
    from markdown_it.tree import SyntaxTreeNode

    headings, count = markdown_headings(spec_text), len(LINE_BREAK_RE.split(spec_text))
    sections = [_promise_range(headings, title, count) for title in (GOALS_TITLE, NON_GOALS_TITLE)]
    return [text for line, text in _texts(SyntaxTreeNode(_tokens(spec_text)), True) if any(line in lines for lines in sections)]


def _prose(text: str) -> Optional[str]:
    """``text`` with every aside blanked at its length (a quote or emphasis keeps its own end mark), or ``None`` when an
    unpaired mark or an introduced example leaves open which of its sentences are requirements."""
    def blank(aside: re.Match[str]) -> str:
        stop = _ENDED_RE.search(aside[0]) if aside[0][0] in "\"\u201c*_" else None
        return "_" * (len(aside[0]) - 1) + (stop[0][0] if stop else "_")

    prose = _APOSTROPHE_RE.sub("_", _ASIDE_RE.sub(blank, text))
    unpaired = any(mark in "\"'`*" or unicodedata.category(mark) in ("Pi", "Pf", "Ps", "Pe") for mark in prose)
    return None if unpaired or _EXAMPLE_RE.search(prose) else prose


def _cut(left: str, right: str) -> bool:
    """Do two sentences surely part between ``left`` and ``right``: an end mark, then words only a new sentence opens with?"""
    return right[:1] == " " and _STOP_RE.search(left) is not None and _OPENING_RE.match(right[1:]) is not None


def promise_clause(spec_text: str, wanted: str) -> Optional[str]:
    """The clause of ``spec_text``'s promise (Goals and Non-goals) that reads exactly ``wanted``, white space folded: a
    whole list item or paragraph, or sentences of one that are surely whole (`_cut`). ``None`` when the promise does not
    hold it exactly once (examples and quotes count), or when it may be an example, a lead-in or part of a longer
    requirement. `ImportError` as for `promise_digest`."""
    clause = " ".join(wanted.split())
    texts = [t for t in _promise_texts(spec_text) if clause and clause in t.text]
    if len(texts) != 1 or texts[0].text.count(clause) != 1 or not texts[0].required:
        return None
    if texts[0].text == clause:
        return clause
    prose, start = _prose(texts[0].text) if texts[0].plain else None, texts[0].text.index(clause)
    if prose is None:
        return None
    end = start + len(clause)
    opens = start == 0 or _cut(prose[:start - 1], prose[start - 1:])
    return clause if opens and (end == len(prose) or _cut(prose[:end], prose[end:])) else None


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
