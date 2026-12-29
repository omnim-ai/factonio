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


def markdown_headings(text: str, *off: str) -> list[Heading]:
    """Every heading the CommonMark parser reports, in document order, with the parser rules ``off`` disabled. Raises
    `ImportError` without markdown-it-py."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").disable(list(off)).parse(text)
    return [Heading(int(tok.tag[1:]), tok.map[0], tok.map[1], tokens[i + 1].content, tok.level > 0)
            for i, tok in enumerate(tokens) if tok.type == "heading_open" and tok.map]


def shown_blocks(text: str) -> list[tuple[range, str, bool]]:
    """``(source lines, content, whether it is code)`` of every paragraph and code block a reader sees; headings, HTML
    blocks and link definitions are none. Raises `ImportError` without markdown-it-py."""
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").disable("inline").parse(text)
    return [(range(*tok.map), tok.content, tok.type != "inline") for i, tok in enumerate(tokens)
            if tok.map and (tok.type in ("fence", "code_block")
                            or tok.type == "inline" and tokens[i - 1].type != "heading_open")]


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
# The start of every line but a heading underline: a break put there keeps a list or quote from absorbing a title. The
# second leaves lines indented like code (four columns) attached too, since one can continue the title above it.
_LINE_STARTS = (re.compile(r"^(?! {0,3}(?:-+|=+)[ \t]*$)", re.MULTILINE),
                re.compile(r"^(?! {4}| {0,3}(?:\t|(?:-+|=+)[ \t]*$))", re.MULTILINE))


def _line_offsets(text: str) -> list[int]:
    """Where each line of ``text`` starts, then where it ends."""
    return [0, *(m.end() for m in LINE_BREAK_RE.finditer(text)), len(text)]


def _absorbs_title(text: str, *off: str) -> bool:
    """Whether a list or quote absorbs a whole underlined title: each line it holds only for want of a blank line above
    is read again in the block around it, with every line below left as it is, by the parser rules not in ``off``."""
    from markdown_it import MarkdownIt
    from markdown_it.rules_block import StateBlock, blockquote, html_block, lheading, list_block, paragraph, reference

    absorbed: list[int] = []
    found: list[int] = []

    def starts_title(state: StateBlock, line: int) -> bool:
        whole, at = state.lineMax, state.line
        state.lineMax = line + 1  # this line alone, so a long run of them is read once
        other = state.is_code_block(line) or any(rule(state, line, line + 1, False) for name, rule in (
            ("html_block", html_block), ("reference", reference)) if name not in off)
        state.lineMax, state.line = whole, at
        return not other

    def leaf(rule: Callable[..., bool]) -> Callable[..., bool]:
        def run(state: StateBlock, start: int, end: int, silent: bool) -> bool:
            done = rule(state, start, end, silent)
            if done and not silent:
                absorbed.extend(n for n in range(start + 1, state.line) if state.sCount[n] < state.blkIndent)
            return done
        return run

    def container(rule: Callable[..., bool]) -> Callable[..., bool]:
        def run(state: StateBlock, start: int, end: int, silent: bool) -> bool:
            done = rule(state, start, end, silent)
            if done and not silent:
                here = [n for n in absorbed if n >= start and state.sCount[n] >= state.blkIndent]
                absorbed[:] = [n for n in absorbed if n < start or state.sCount[n] < state.blkIndent]
                titles = [n for n in here if starts_title(state, n)]
                kind, at = state.parentType, state.line
                # A title that runs into the next candidate is found from there, so no line is read once per candidate.
                found.extend(n for n, stop in zip(titles, [*(n + 1 for n in titles[1:]), end], strict=False)
                             if lheading(state, n, stop, False))
                state.parentType, state.line = kind, at
            return done
        return run

    md = MarkdownIt("commonmark").disable([*off, "inline"])
    md.block.ruler.at("paragraph", leaf(paragraph))
    md.block.ruler.at("reference", leaf(reference))
    md.block.ruler.at("list", container(list_block), {"alt": ["paragraph", "reference", "blockquote"]})
    md.block.ruler.at("blockquote", container(blockquote), {"alt": ["paragraph", "reference", "blockquote", "list"]})
    md.parse(text)
    return bool(found)


def _holds_section(held: str) -> bool:
    """Whether any line inside a code fence or HTML block would start a level-1 or level-2 section if a closing marker
    were missing somewhere before it: nested fences, HTML, lists and quotes never hide one."""
    return _absorbs_title(held, "fence", "html_block") or any(
        h.level <= 2 for text in (held, *(starts.sub("***\n", held) for starts in _LINE_STARTS))
        for h in markdown_headings(text, "fence", "html_block", "inline"))


def _may_swallow_section(text: str, start: int, stop: int, closed: int) -> bool:
    """Whether these lines of ``text``, from the Goals heading to the end of its section, may hold the start of another
    (the heading ending it runs from ``stop`` to ``closed`` and may be only the rest of a title begun above): in a code
    fence or HTML block (`_holds_section`), or as an underlined title a list or quote absorbs because no blank line
    precedes it. Nothing tells a quoted heading from a swallowed one, except in the fence holding exactly the request
    the document records."""
    from markdown_it import MarkdownIt

    offsets = _line_offsets(text)

    def recorded(block: Any) -> bool:
        held = text[offsets[block.map[0] + 1]:offsets[block.map[1] - 1]].removesuffix("\n")
        return text.startswith(REQUEST_RECORD.format(hashlib.sha256(held.encode("utf-8")).hexdigest()) + "\n")

    def as_written(block: Any) -> str:  # `content` lacks the indentation of the block, which can change what a line is
        return LINE_BREAK_RE.sub("\n", text[offsets[block.map[0] + (block.type == "fence")]:offsets[block.map[1]]])

    span = LINE_BREAK_RE.sub("\n", text[offsets[start]:offsets[stop]])
    if _absorbs_title(text[offsets[start]:offsets[closed]]) \
            or any(sum(h.level <= 2 for h in markdown_headings(starts.sub("\n", span))) > 1 for starts in _LINE_STARTS):
        return True
    return any((_holds_section(tok.content) or _holds_section(as_written(tok))) and (tok.type == "html_block" or not recorded(tok))
               for tok in MarkdownIt("commonmark").parse(text)
               if tok.type in ("fence", "html_block") and tok.map and start <= tok.map[0] < stop)


def _ends_open_text(span: str) -> bool:
    """Whether a level-1 heading written after ``span`` is one, on that very line: no code fence or HTML block is open."""
    padded = f"{span}\n\n"
    last = markdown_headings(f"{padded}# End\n")[-1]
    return (last.level, last.start, last.nested) == (1, len(LINE_BREAK_RE.findall(padded)), False)


def goals_span(raw: bytes) -> bytes:
    """The exact bytes of the first top-level ``## Goals and acceptance criteria`` of a Specification, heading included,
    up to the next level-1 or level-2 heading or the end of the file. ``ValueError`` when that span is missing, empty or
    not certain: a quoted or listed heading could end it, a code fence or HTML block is left open, or a line in it may
    start another section (`_may_swallow_section`).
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
    stop, closed = (after[0].start, after[0].stop) if after else (len(offsets) - 1,) * 2
    if _may_swallow_section(text, goals.start, stop, closed):
        raise ValueError(f"its `## {GOALS_TITLE}` section may hold the start of the next section: a line in a code fence, "
                         "HTML block, list or quote reads as a level-1 or level-2 heading. Supply the public contract as "
                         "`acceptance.md`, or remove that line")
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
