"""Stdlib count of the top-level list items in a Markdown section, as CommonMark (markdown-it) parses them.

A small CommonMark block pass: list items (by content column) and block quotes as containers; paragraphs with lazy
continuation, ATX and setext headings, fenced and indented code, HTML blocks and thematic breaks as leaves; tabs
expand to 4-column stops. ``tests/test_eval_outcomes.py`` checks it against markdown-it-py over generated sections.
shortcut: link reference definitions read as paragraphs; parse them if a Task DAG ever leans on one.
"""

from __future__ import annotations

import re
from typing import Optional

_MARKER_RE = re.compile(r"(?:([-+*])|(\d{1,9})[.)])(?= |$)")
_ATX_RE = re.compile(r"(#{1,6})(?: +(.*?))?(?: +#+)? *$")
_FENCE_RE = re.compile(r"(`{3,})[^`]*$|(~{3,})")
_THEMATIC_RE = re.compile(r"([-*_])(?: *\1){2,} *$")
_SETEXT_RE = re.compile(r"(=+|-+) *$")
_BLOCK_TAGS = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt|"
    "fieldset|figcaption|figure|footer|form|frame|frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|"
    "menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|thead|title|tr|"
    "track|ul")
_ATTR = r"""(?:\s+[a-zA-Z_:][a-zA-Z0-9:._-]*(?:\s*=\s*(?:[^"'=<>`\x00-\x20]+|'[^']*'|"[^"]*"))?)"""
HtmlKind = tuple[re.Pattern[str], Optional[re.Pattern[str]], bool]
# (start, end or None for "ends at a blank line", may interrupt a paragraph): the CommonMark HTML block kinds 1-7.
_HTML_BLOCKS: tuple[HtmlKind, ...] = (
    (re.compile(r"<(?:script|pre|style|textarea)(?=\s|>|$)", re.I),
     re.compile(r"</(?:script|pre|style|textarea)>", re.I), True),
    (re.compile(r"<!--"), re.compile(r"-->"), True),
    (re.compile(r"<\?"), re.compile(r"\?>"), True),
    (re.compile(r"<![A-Z]"), re.compile(r">"), True),
    (re.compile(r"<!\[CDATA\["), re.compile(r"\]\]>"), True),
    (re.compile(rf"</?(?:{_BLOCK_TAGS})(?=\s|/?>|$)", re.I), None, True),
    (re.compile(rf"(?:<[A-Za-z][A-Za-z0-9-]*{_ATTR}*\s*/?>|</[A-Za-z][A-Za-z0-9-]*\s*>)\s*$"), None, False),
)


def _indent(text: str) -> int:
    return len(text) - len(text.lstrip(" "))


def _html_block(text: str) -> Optional[HtmlKind]:
    return next((kind for kind in _HTML_BLOCKS if kind[0].match(text)), None)


def _interrupts(text: str) -> bool:
    """A thematic break, ATX heading, fence, block quote or HTML block (kinds 1-6) ends a paragraph; a list item
    only as ``_Section._open`` allows."""
    if text.startswith(">") or any(rx.match(text) for rx in (_THEMATIC_RE, _ATX_RE, _FENCE_RE)):
        return True
    html = _html_block(text)
    return html is not None and html[2]


def _may_interrupt(marker: re.Match[str], text: str) -> bool:
    """A list item may interrupt a paragraph only with content and, when ordered, starting at 1."""
    return bool(text[marker.end():].strip()) and marker.group(2) in (None, "1")


class _Box:
    """An open container: a list item or a block quote; ``col`` is its content column."""

    __slots__ = ("quote", "col", "has_content", "last_empty")

    def __init__(self, quote: bool, col: int, has_content: bool) -> None:
        self.quote, self.col, self.has_content, self.last_empty = quote, col, has_content, False


class _Section:
    """Line-by-line block structure; ``count`` holds the top-level items seen inside the section."""

    def __init__(self, title: re.Pattern[str]) -> None:
        self.title = title
        self.boxes: list[_Box] = []  # open containers, outermost first
        self.leaf: Optional[str] = None  # "para", "fence", "code" or "html" in the innermost container
        self.fence = ""  # the open fence's marker run
        self.html_end: Optional[re.Pattern[str]] = None  # the open HTML block's end; None: a blank line
        self.para: list[str] = []  # top-level paragraph text, a setext heading's content
        self.level: Optional[int] = None
        self.done = False
        self.count = 0

    def feed(self, raw: str) -> None:
        line = raw.expandtabs(4)
        depth, pos = self._matched(line)
        rest = line[pos:]
        if self.leaf in ("fence", "html") and depth == len(self.boxes):
            self._leaf_line(rest, len(line))
        elif not rest.strip():
            self._close_to(depth)
            self.leaf = None if self.leaf == "para" else self.leaf
        else:
            for box in self.boxes[:depth]:
                box.has_content = True
            self._content(rest, pos, depth)

    def _matched(self, line: str) -> tuple[int, int]:
        """How many open containers, outermost first, the line continues, and the column after them."""
        pos = 0
        for depth, box in enumerate(self.boxes):
            rest = line[pos:]
            indent = _indent(rest)
            if box.quote:
                if rest[indent:indent + 1] != ">":  # markdown-it continues a quote at any indentation
                    return depth, pos
                pos += indent + 1 + (rest[indent + 1:indent + 2] == " ")
                box.last_empty = not line[pos:].strip()
            elif not box.has_content if not rest.strip() else pos + indent < box.col:
                return depth, pos
            else:
                pos = box.col
        return len(self.boxes), pos

    def _close_to(self, depth: int) -> None:
        if len(self.boxes) > depth:
            del self.boxes[depth:]
            self.leaf = None

    def _leaf_line(self, rest: str, width: int) -> None:
        """A line inside the open fence or HTML block: does it close it?"""
        text = rest.strip()
        if self.leaf == "fence":
            closes = _indent(rest) < 4 and text.startswith(self.fence) and not text.strip(self.fence[0])
        elif not text:  # markdown-it ends any HTML block at a blank line less indented than its list item
            closes = self.html_end is None or (bool(self.boxes) and not self.boxes[-1].quote
                                               and width < self.boxes[-1].col)
        else:
            closes = self.html_end is not None and self.html_end.search(text) is not None
        if closes:
            self.leaf = None

    def _breaks(self, text: str, indent: int, inside: int) -> bool:
        """Whether a line that the open containers past the first ``inside`` do not continue ends their lazy run,
        judged in the content of those first ``inside`` containers (markdown-it's paragraph terminators)."""
        cols = [-1, 0] + [box.col for box in self.boxes[:inside]]
        blk, list_indent = cols[-1], cols[-2]
        if indent - blk >= 4:
            return False
        if _interrupts(text):
            return True
        return _MARKER_RE.match(text) is not None and not (0 <= list_indent <= indent - 4 and indent < blk)

    def _lazy(self, text: str, indent: int, depth: int) -> bool:
        """A line continuing the innermost paragraph past containers it does not match; the outermost such block
        quote decides (it ends at a terminator or after an empty quoted line), else the innermost list item."""
        quote = next((d for d in range(depth, len(self.boxes)) if self.boxes[d].quote), None)
        if self.leaf != "para" or (quote is not None and self.boxes[quote].last_empty):
            return False
        return not self._breaks(text, indent, len(self.boxes) if quote is None else quote)

    def _content(self, rest: str, pos: int, depth: int) -> None:
        text, indent, tip = rest.lstrip(" "), _indent(rest), depth == len(self.boxes)
        tip_para = tip and self.leaf == "para"
        if (tip and self.leaf == "code" and indent >= 4) or (not tip and self._lazy(text, pos + indent, depth)):
            return
        if tip_para and indent < 4 and _SETEXT_RE.match(text):
            self._setext(text[0])
            return
        opened, rest = self._open(rest, pos, depth, tip_para)
        if opened is None:
            return
        if not opened and tip_para and (indent >= 4 or not _interrupts(text)):
            self._add_para(rest)
            return
        self._close_to(len(self.boxes) if opened else depth)
        self._leaf(rest)

    def _open(self, rest: str, col: int, depth: int, tip_para: bool) -> tuple[Optional[bool], str]:
        """Opens every container the line starts: ``(opened any, remaining text)``, with ``None`` when the line
        held only list markers (an item that starts empty)."""
        opened = False
        while _indent(rest) < 4 and not _THEMATIC_RE.match(rest.lstrip(" ")):
            box, end = self._starts_box(rest, col, tip_para and not opened)
            if box is None:
                break
            if not opened:
                self._close_to(depth)
            self._push(box)
            opened, col, rest = True, box.col, rest[end:]
            if not box.quote and not box.has_content:
                return None, rest
        return opened, rest

    @staticmethod
    def _starts_box(rest: str, col: int, after_para: bool) -> tuple[Optional[_Box], int]:
        """The container the text opens (``None``: none) and where its content starts in ``rest``."""
        indent = _indent(rest)
        if rest[indent:indent + 1] == ">":
            end = indent + 1 + (rest[indent + 1:indent + 2] == " ")
            quote = _Box(True, col + end, True)
            quote.last_empty = not rest[end:].strip()
            return quote, end
        marker = _MARKER_RE.match(rest, indent)
        if marker is None or (after_para and not _may_interrupt(marker, rest)):
            return None, 0
        after = rest[marker.end():]
        spaces = _indent(after) if after.strip() and _indent(after) <= 4 else 1
        end = marker.end() + spaces
        return _Box(False, col + end, bool(after.strip())), end

    def _push(self, box: _Box) -> None:
        if not self.boxes and not box.quote and self.level is not None and not self.done:
            self.count += 1
        self.boxes.append(box)
        self.leaf = None

    def _leaf(self, rest: str) -> None:
        text = rest.lstrip(" ")
        heading, fence, html = _ATX_RE.match(text), _FENCE_RE.match(text), _html_block(text)
        if _indent(rest) >= 4:
            self.leaf = "code"
        elif heading:
            self.leaf = None
            if not self.boxes:
                self._heading(len(heading.group(1)), heading.group(2) or "")
        elif fence:
            self.leaf, self.fence = "fence", fence.group(1) or fence.group(2)
        elif html:
            closed = html[1] is not None and html[1].search(text) is not None
            self.leaf, self.html_end = None if closed else "html", html[1]
        elif not text or _THEMATIC_RE.match(text):
            self.leaf = None
        else:
            self.leaf, self.para = "para", []
            self._add_para(rest)

    def _add_para(self, rest: str) -> None:
        if not self.boxes:
            self.para.append(rest.strip())

    def _setext(self, char: str) -> None:
        self.leaf = None
        if not self.boxes:
            self._heading(1 if char == "=" else 2, "\n".join(self.para))

    def _heading(self, level: int, text: str) -> None:
        if self.level is None:
            if self.title.search(text):
                self.level = level
        elif level <= self.level:
            self.done = True


def section_top_items(text: str, title: re.Pattern[str]) -> int:
    """Top-level list items in the first section whose heading matches ``title``, up to the next top-level heading
    of the same or a higher level; content indented to an item's content column (nested lists, headings,
    paragraphs, code) belongs to that item."""
    section = _Section(title)
    for line in text.splitlines():
        section.feed(line)
        if section.done:
            break
    return section.count
