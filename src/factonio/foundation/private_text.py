"""Hermes decides what is secret. Factonio knows the scenario barrier and local paths."""

import json
import re
import shlex
import unicodedata
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import islice
from typing import Any
from unicodedata import normalize
from urllib.parse import unquote

plugin_host: Callable[[], Any] = lambda: None  # bound by the package, absent in the offline tool

WITHHELD_BARRIER = "[withheld: barrier]"
MARK = "[withheld: secret or unsafe reference]"  # paths and older records
HOLDOUT_REDACTED = "[redacted]"
REDACTED_PATH = "<path>"
HIDDEN = "«redacted-secret»"  # Hermes's whole-value replacement
HOLDOUT_PATH_RE = re.compile(r"h\s*o\s*l\s*d[\s_./\\-]*o\s*u\s*t\s*s?\s*[/\\]", re.IGNORECASE)
INVISIBLE_CODE_POINTS = frozenset(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFFA0, *range(0x180B, 0x1810), *range(0xFE00, 0xFE10),
     *range(0xE0100, 0xE01F0)]
)
ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\x9d[^\x07\x9c]*(?:\x07|\x9c|$)"
    r"|\x1b[PX^_][^\x1b]*(?:\x1b\\|$)|[\x90\x98\x9e\x9f][^\x9c]*(?:\x9c|$)"
    r"|\x1b[ -/]*[0-~]"
)
ANSI_SYNTAX = frozenset("\x07\x1b\x90\x98\x9b\x9c\x9d\x9e\x9f")


def replacement(ch: str, keep: frozenset) -> str | None:
    if ch in keep:
        return ch
    if ch in "\t\n\r":
        return ch if keep else " "
    category = unicodedata.category(ch)
    if category in ("Zl", "Zp"):
        return " "
    if category.startswith("C") or ord(ch) in INVISIBLE_CODE_POINTS:
        return None
    return ch


def decoded(text: str) -> str:
    for _ in range(5):
        if '%' not in text or (plain := unquote(text)) == text:
            break
        text = plain
    return text.replace(r"\/", "/")


# Carry source ranges through decoding and folding: never return the matching spelling to the caller.
_View = tuple[str, Sequence[tuple[int, int]]]
_ESCAPE = re.compile(r"%[c-fC-F][\da-fA-F](?:%[89aAbB][\da-fA-F]){1,3}|%[\da-fA-F]{2}|\\/")
_BACKSLASH = r"\\(?<!\\\\)\\*+"
_ESC, _CSI, _CODE_END = r"(?:[uU]0*1[bB]|x1[bB]|0?33|e)", r"(?:[uU]0*9[bB]|x9[bB]|0?233)", r"[0-?]*[ -/]*[@-~]"
# A terminal code that a log or JSON spells out, or that has lost its escape character: `\x1b[31m`, `\x1b(B`, `\x9b0K`, `[31m`.
_SPELLED_CODE = rf"{_BACKSLASH}(?:{_ESC}(?:\[{_CODE_END}|[()][0-9A-Z])|{_CSI}{_CODE_END})|(?<!\x1b)\[(?:[\d;]*[mK]|\d[\d;]*[A-Za-z])"
_CODE = re.compile(_SPELLED_CODE)
_WRITTEN = re.compile(_SPELLED_CODE + "|" + _BACKSLASH + r"(?:[abfnrtv]|x[\da-fA-F]{2}|u[\da-fA-F]{4}|U[\da-fA-F]{8}|[0-7]{1,3})")
_JSON = re.compile(r"\\[\\nrt]")  # once, as JSON reads it: `holdout\\a.md` is a folder and a file, not the sign `\a`
_ODD = re.compile(r"[\\%\[]")


def _spoken(written: str) -> str:
    """The character that an escape stands for. Anything that is not printed is a gap between two words."""
    plain = written.lstrip("\\")
    if _CODE.fullmatch(written) or plain[0] in "abfnrtv":
        return "\t" if plain == "t" else "\n"
    code = int(plain[1:], 16) if plain[0] in "xuU" else int(plain, 8)
    ch = chr(code) if code < 0x110000 else "\n"
    return ch if ch.isprintable() else "\n"


def _rewrite(view: _View, pattern: re.Pattern[str], read: Callable[[str], str] | None = None) -> _View:
    text, positions = view
    if not positions:  # only the words are asked for
        plain = pattern.sub((lambda m: read(m[0])) if read else "", text)
        return view if plain == text else (plain, positions)
    out, at = [], 0
    indices: list[tuple[int, int]] = []
    for match in pattern.finditer(text):
        start, end = match.span()
        out.append(text[at:start])
        indices.extend(positions[at:start])
        if read:
            part = read(match[0])
            out.append(part)
            indices.extend([(positions[start][0], positions[end - 1][1])] * len(part))
        at = end
    if not at:
        return view
    indices.extend(positions[at:])
    return "".join(out) + text[at:], indices


def _fold(view: _View, ansi: bool, gap: str = "") -> _View:
    keep = ANSI_SYNTAX if ansi else frozenset()
    parts = {ch: normalize("NFKC", replacement(ch, keep) or "") for ch in set(view[0])}
    parts.update({ch: f" {part} " for ch, part in parts.items() if unicodedata.category(ch) == "No"})  # `①` before a name, `²` after it
    changed = "".join(ch for ch, part in parts.items() if ch != part)
    folded = _rewrite(view, re.compile(f"[{re.escape(changed)}]"), parts.__getitem__) if changed else view
    if ansi:
        for _ in range(5):
            stripped = _rewrite(folded, ANSI_ESCAPE_RE, lambda _: gap)
            if stripped is folded:
                break
            folded = stripped
        return _fold(folded, False)
    return folded


_BREAKS = dict.fromkeys(map(ord, "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), "\n")


def _views(text: str, *, placed: bool = False) -> Iterator[_View]:
    """The text as written and every other way to read it. ``placed`` also says where each character came from, at a price."""
    yield text, ()
    plain = text.isascii() and text.isprintable()
    if plain and not _ODD.search(text):
        return
    written = _WRITTEN.search(text)
    if plain and not written and "%" not in text and r"\/" not in text:
        return
    positions = [(i, i + 1) for i in range(len(text))] if placed else ()
    starts: list[_View] = [(t, positions) for t in dict.fromkeys((text, text.translate(_BREAKS)))]
    if (stripped := _rewrite(starts[0], ANSI_ESCAPE_RE)) is not starts[0]:  # before `…` becomes dots and `\` joins a name
        starts.append(stripped)
    if written:
        bare = _rewrite(starts[0], _CODE)
        starts += (_rewrite(starts[0], _WRITTEN, _spoken), bare, _rewrite(bare, _WRITTEN, _spoken),
                   _rewrite(starts[0], _JSON, lambda m: "\\" if m == r"\\" else "\n"))
    seen = {text}
    for start in starts:
        for view in _readings(start):
            if view[0] not in seen:
                seen.add(view[0])
                yield view


def _readings(start: _View) -> Iterator[_View]:
    """A control can split a percent escape, or be encoded itself. Check both orders. A terminal code can stand inside a
    word or between two: read it as nothing and as a gap."""
    for ansi, gap in ((None, ""), (False, ""), (True, ""), (True, " ")):
        view, unusual = start, False
        for _ in range(6):
            if not (view[0].isascii() and view[0].isprintable()):
                unusual = True
                if ansi is not None:
                    view = _fold(view, ansi, gap)
            yield view
            if (plain := _rewrite(view, _ESCAPE, decoded)) is view:
                break
            view = plain
        if not unusual:
            break


# Only an ASCII letter or digit makes one word with a name. Chinese and Japanese put no space before one.
_APART = "(?<![A-Za-z0-9])"
# `data/holdout/` is part of a data set, and "hold out/in" a pair of words.
_SCENARIO = re.compile(_APART + r"(?<!\bdata/)(?<!\bdataset/)(?<!\bdatasets/)(?<!\bsplits/)(?!hold out/(?:in|up|on|off|down)\b(?![./-]))" + HOLDOUT_PATH_RE.pattern
                       + r"|(?:(?<![A-Za-z0-9:/.~-])[~/]|(?<![A-Za-z0-9/-])runs/)[^\s\"'`]{0,400}?/holdouts?(?:/|(?![A-Za-z0-9_./-]))", re.I)


def _scenario_names(names: Collection[str]) -> re.Pattern[str] | None:
    cases = {normalize("NFKC", t).casefold() for name in names for t, _ in _views(name) if t.strip()}
    return re.compile(_APART + "(?:" + "|".join(map(re.escape, cases)) + ")(?![A-Za-z0-9])") if cases else None


def _scenario(text: str, pattern: re.Pattern[str] | None) -> bool:
    for view, _ in _views(text):
        if _SCENARIO.search(re.sub(r"\s+", " ", view)):
            return True
        if pattern and any(pattern.search(t.casefold()) for t in dict.fromkeys((normalize("NFKC", view), view))):
            return True
    return False


def names_a_scenario_path(text: str, names: Collection[str] = ()) -> bool:
    return _scenario(text, _scenario_names(names))


_ROOT = "(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes|etc|usr|data|run|Library)"
_START = rf"(?:/{_ROOT}/|~[/\\]|[A-Za-z]:[/\\](?!/)|(?i:file):/|(?<![A-Za-z0-9\\])\\\\[\w.$-]+[/\\])"
_ADDRESS = (r"(?P<address>(?i:(?<![A-Za-z0-9+.-])(?:https?(?::|%3a|%253a)|(?<![/\\~])(?:(?:[\w-]{1,63}\.)+[\w-]+(?::\d+)?(?=/|%2f|%252f)|localhost:\d+/))"
            r'''|(?<![A-Za-z0-9./~-])(?:\\?/|%2f|%252f)|[?&#])[^\s"'`<>]++(?:(?<==)(?:"[^"\r\n]*"|'[^'\r\n]*'))?)''')
_FOLDER = re.compile(r"/@fs/|/(?:home|Users)/(?!(?:\d+|[\da-f-]{36}|[:{][^/]*)/)[^/?#]+/|/Volumes/|/var/folders/|\b[A-Za-z]:[/\\]|(?i:\.hermes|hermes[_-]home|plugin-data)")
_PARAM = re.compile(r'''([?#&])([^?#&=]*+=(?:"[^"]*"|'[^']*'|[^&#]*)|[^?#&]+)''')
_PATH_END = r'''[^\s"'`<>()[\]{}]*+'''
_COMMON = re.compile(r"/usr/(?:local/)?(?:s?bin|lib\w*|share|include)\b")
_METHOD = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) $")


class _Paths:
    def __init__(self, roots: Collection[str] | None) -> None:
        folders = [rf"{re.escape(f.rstrip('/'))}(?![\w.-])" for f in sorted(roots or ()) if f]
        rooted = "|".join((_START, r"~[a-z_][\w-]*/", r"(?:\.\.[/\\])+" + _ROOT + r"[/\\]", *folders))
        # "/home" alone is as often a page of an app as a folder, and it gives nothing away. "front/data" is no path, in any language.
        start = rooted if roots is not None else f"{rooted}|/"
        self.quoted = re.compile("|".join(rf"(?<={q})(?:{start})[^{q}\r\n]*" for q in "\"'`"))
        self.scanner = re.compile("|".join((
            rf"(?P<path>(?:(?<![A-Za-z0-9./~-])(?:{rooted})|(?:(?<![\w./~-])|(?<=\s-[a-zA-Z]))(?:{start})){_PATH_END}|(?<![a-zA-Z\d])(?i:file):/{_PATH_END})",
            _ADDRESS, rf"(?<![A-Za-z0-9+.-])[A-Za-z][\w+.-]*+://{_PATH_END}")))
        self.folders = folders if roots is not None else [r"^/"]

    def address(self, raw: str, depth: int = 0) -> Iterator[tuple[int, int]]:
        base = re.split(r"[?#&]", raw, maxsplit=1)[0]
        plain = decoded(base)
        authority, _, path = re.sub(r"(?i)^(?:[a-z][\w+.-]*:)?//", "", plain).partition("/")
        host = re.sub(r":\d+$", "", authority.lower()).rstrip(".")
        local = re.fullmatch(r"localhost|127\.[\d.]+|0\.0\.0\.0|\[::1?\]|[\w-]+\.local", host)
        if depth > 3 or _FOLDER.search(plain) or any(re.search(f, plain) for f in self.folders) or (
                local and re.match(r"(?:root|tmp|var|opt|mnt|srv|etc|usr|run|Library)/[^/]+/", path)) or (
                re.search(r"[?#&]", plain) and any(self.address(plain, depth + 1))):
            yield 0, len(raw)
            return
        for m in _PARAM.finditer(raw, len(base)):
            name, eq, value = decoded(m[2]).partition("=")
            part = value if eq else name
            if re.match(_START, part) or re.search(r"[/?#&]", part) and any(self.address(part, depth + 1)):
                yield m.span(2)

    def spans(self, text: str) -> Iterator[tuple[int, int]]:
        yield from (m.span() for m in self.quoted.finditer(text) if not _COMMON.match(m[0]))
        for m in self.scanner.finditer(text):
            if m["path"] and not _COMMON.match(m[0]) and not (
                    _METHOD.search(text[max(0, m.start() - 8):m.start()]) and not re.match(r"/(?:home|Users|root)/", m[0])):
                yield m.span()
            for a, b in self.address(m[0].rstrip(".,;:!?)]}*")):
                yield m.start() + a, m.start() + b

    def hide(self, text: str) -> str:
        cuts = bytearray(len(text))
        placed = any(next(self.spans(view), None) for view, _ in islice(_views(text), 1, None))
        for view, positions in _views(text, placed=True) if placed else [(text, ())]:
            for a, b in self.spans(view):
                if positions:
                    a, b = positions[a][0], positions[b - 1][1]
                cuts[a:b] = b"x" * (b - a)
        pieces: list[str] = []
        at = 0
        for m in re.finditer(b"x+", cuts):
            pieces.extend((text[at:m.start()], MARK))
            at = m.end()
        return "".join(pieces) + text[at:]


# Hermes can mark its own mark again. Then a record would differ from itself when it is recorded once more.
_TWICE = re.compile("(?:«redacted:){2,}")
_ANSWERS: ContextVar[dict[Any, str] | None] = ContextVar("factonio_filter_answers", default=None)


@contextmanager
def one_read() -> Iterator[None]:
    """Check each text once within one read. The next read checks again: a secret or a scenario saved meanwhile has to count."""
    if _ANSWERS.get() is not None:
        yield
        return
    token = _ANSWERS.set({})
    try:
        yield
    finally:
        _ANSWERS.reset(token)


_UNCHECKED = "Hermes could not check for secrets. Nothing was recorded."


def _instead(value: str, mark: str) -> str:
    """While Hermes cannot check, our own sentence says why nothing is shown. Nothing else of the text comes with it. At any
    other time a text that holds the sentence gets the mark like every other text."""
    if _UNCHECKED in value:
        try:
            _filter(_UNCHECKED)
        except ValueError:
            return _UNCHECKED
    return mark


def _filter(text: str) -> str:
    answers = _ANSWERS.get()
    if answers is not None and (known := answers.get(text)) is not None:
        return known
    try:
        shown = plugin_host().redact_text(text, force=True)
        if isinstance(shown, str):
            shown = _TWICE.sub("«redacted:", shown)
            if answers is not None:
                answers[text] = shown
            return shown
    except Exception:
        pass
    raise ValueError(_UNCHECKED)


def _command(items: list[Any]) -> bool:
    """A program with an option. A list of plain words, such as labels, is no command."""
    return len(items) > 1 and all(isinstance(word, str) for word in items) and not re.search(r"\s", items[0]) and any(
        word.startswith("-") for word in items)


# Where an answer goes, not a text that somebody wrote. Hermes's filter takes every name of a chat for a secret, and then
# nobody in Telegram or Slack could be asked. In these fields it stays as it is on this machine, and `for_outside` hides the
# field. In the middle of a sentence Hermes does not know such a name.
_SESSION_FIELDS = frozenset({"session", "session_id", "session_key", "driver_session", "check_session"})
_CHAT = re.compile(r"agent:[\w.-]{1,64}:[\w.-]{1,64}:[\w.:@+-]{1,200}")


def _chat(name: str) -> bool:
    """The name of a chat, without a token in it. In the middle of a sentence Hermes sees only such a token."""
    try:
        return bool(_CHAT.fullmatch(name)) and "«redacted" not in _filter(f"x {name}")
    except ValueError:
        return False


class _Projection:
    def __init__(self, names: Collection[str] | None, paths: _Paths | None = None, *, writing: bool = False) -> None:
        self.names = None if names is None else frozenset(names)
        self.unknown = names is None
        self.scenario = _scenario_names(names or ())
        self.paths = paths
        self.writing = writing

    def text(self, value: str, key: str | None = None) -> str:
        answers = _ANSWERS.get()
        if answers is None or self.paths:
            return self._text(value, key)
        asked = (self.names, self.writing, key, value)
        if (known := answers.get(asked)) is None:
            known = answers[asked] = self._text(value, key)
        return known

    def _text(self, value: str, key: str | None) -> str:
        if self.unknown or _scenario(value, self.scenario):
            if self.writing:
                _filter(value)
            return _instead(value, WITHHELD_BARRIER)
        try:
            shown = _filter(value)
            if key is not None and shown not in (MARK, HIDDEN):
                # What is left can still be a secret because of its name, as in {"password": "swordfish"}. Then all of it goes.
                line = json.dumps({key: shown}, ensure_ascii=False)
                if _filter(line) != line:
                    return HIDDEN
        except ValueError:
            if self.writing:
                raise
            return _instead(value, HOLDOUT_REDACTED)
        return self.paths.hide(shown) if self.paths else shown

    def words(self, words: list[str]) -> list[str]:
        command = shlex.join(words)
        try:
            shown = _filter(command)
        except ValueError:
            if self.writing:
                raise
            return [HOLDOUT_REDACTED] * len(words)
        left = shlex.split(shown) if shown.count("'") == command.count("'") else []
        if len(left) == len(words):
            return [self.text(word) if word == kept else HIDDEN for word, kept in zip(words, left, strict=True)]
        return [self.text(word) if shown == command or shlex.quote(word) in shown else HIDDEN for word in words]

    def walk(self, item: Any, key: str | None = None) -> Any:
        if isinstance(item, str):
            if key in _SESSION_FIELDS and not (self.paths or self.unknown or _scenario(item, self.scenario)) and _chat(item):
                return item
            return self.text(item, key)
        if isinstance(item, list):
            if _command(item):
                return self.words(item)
            return [self.walk(child) for child in item]
        if not isinstance(item, dict):
            return item
        result: dict[Any, Any] = {}
        slot = 0
        for name, child in item.items():
            shown: Any = name
            if isinstance(name, str) and (shown := self.text(name)) != name:
                base = MARK if shown in (MARK, WITHHELD_BARRIER) else shown
                while shown in (MARK, WITHHELD_BARRIER) or shown in item or shown in result:
                    slot += 1
                    shown = f"{base} {slot}"
            result[shown] = self.walk(child, name)
        return result


def for_record(value: Any, *, writing: bool = False) -> Any:
    with one_read():
        return _Projection((), writing=writing).walk(value)


def for_reader(value: Any, names: Collection[str] | None) -> Any:
    with one_read():
        return _Projection(names).walk(value)


def for_outside(value: Any, names: Collection[str] | None, roots: Collection[str] | None) -> Any:
    with one_read():
        return _Projection(names, _Paths(roots)).walk(value)
