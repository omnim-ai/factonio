"""Hermes decides what is secret. Factonio knows the scenario barrier and local paths."""

import json
import re
import shlex
import unicodedata
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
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
_WRITTEN = re.compile(r"(?<!\\)\\++(?:(?:u001[bB]|x1[bB]|033|e)\[[\d;]*m|[nrt]|u[\da-fA-F]{4})")


def _spoken(written: str) -> str:
    plain = written.lstrip("\\")
    if plain in ("n", "r", "t"):
        return "\t" if plain == "t" else "\n"
    ch = "" if "[" in plain else chr(int(plain[1:], 16))
    return ch if ch.isprintable() and ch else "\n"


def _rewrite(view: _View, pattern: re.Pattern[str], read: Callable[[str], str] | None = None) -> _View:
    text, positions = view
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


def _fold(view: _View, ansi: bool) -> _View:
    chars, indices = [], []
    keep = ANSI_SYNTAX if ansi else frozenset()
    for ch, pos in zip(*view, strict=True):
        if part := normalize("NFKC", replacement(ch, keep) or ""):
            chars.append(part)
            indices.extend([pos] * len(part))
    folded: _View = ("".join(chars), indices)
    if ansi:
        for _ in range(5):
            stripped = _rewrite(folded, ANSI_ESCAPE_RE)
            if stripped is folded:
                break
            folded = stripped
        return _fold(folded, False)
    return folded


_BREAKS = dict.fromkeys(map(ord, "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), "\n")


def _views(text: str) -> Iterator[_View]:
    yield text, ()
    written = _WRITTEN.search(text)
    if text.isascii() and text.isprintable() and "%" not in text and r"\/" not in text and not written:
        return
    positions = [(i, i + 1) for i in range(len(text))]
    starts: list[_View] = [(t, positions) for t in dict.fromkeys((text, text.translate(_BREAKS)))]
    if written:
        starts.append(_rewrite(starts[0], _WRITTEN, _spoken))
    seen = {text}
    for start in starts:
        for view in _readings(start):
            if view[0] not in seen:
                seen.add(view[0])
                yield view


def _readings(start: _View) -> Iterator[_View]:
    """A control can split a percent escape, or be encoded itself. Check both orders."""
    for ansi in (None, False, True):
        view, unusual = start, False
        for _ in range(6):
            if not (view[0].isascii() and view[0].isprintable()):
                unusual = True
                if ansi is not None:
                    view = _fold(view, ansi)
            yield view
            if (plain := _rewrite(view, _ESCAPE, decoded)) is view:
                break
            view = plain
        if not unusual:
            break


# `data/holdout/` is part of a data set, and "hold out/in" a pair of words.
_SCENARIO = re.compile(r"(?<![^\W_])(?<!\bdata/)(?<!\bdataset/)(?<!\bdatasets/)(?<!\bsplits/)(?!hold out/(?:in|up|on|off|down)\b(?![./-]))" + HOLDOUT_PATH_RE.pattern
                       + r"|(?:(?<![\w:/.~-])[~/]|(?<![\w/-])runs/)[^\s\"'`]{0,400}?/holdouts?(?:/|(?![\w./-]))", re.I)


def _scenario_names(names: Collection[str]) -> re.Pattern[str] | None:
    cases = {normalize("NFKC", t).casefold() for name in names for t, _ in _views(name) if t.strip()}
    return re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, cases)) + r")(?![^\W_])") if cases else None


def _scenario(text: str, pattern: re.Pattern[str] | None) -> bool:
    for view, _ in _views(text):
        if _SCENARIO.search(re.sub(r"\s+", " ", view)) or pattern and pattern.search(normalize("NFKC", view).casefold()):
            return True
    return False


def names_a_scenario_path(text: str, names: Collection[str] = ()) -> bool:
    return _scenario(text, _scenario_names(names))


_ROOT = "(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes|etc|usr|data|run|Library)"
_START = rf"(?:/{_ROOT}/|~[/\\]|[A-Za-z]:[/\\](?!/)|(?i:file):/|(?<![\w\\])\\\\[\w.$-]+[/\\])"
_ADDRESS = (r"(?P<address>(?i:(?<![\w+.-])(?:https?(?::|%3a|%253a)|(?<![/\\~])(?:(?:[\w-]+\.)+[\w-]+(?::\d+)?(?=/|%2f|%252f)|localhost:\d+/))"
            r'''|(?<![\w./~-])(?:\\?/|%2f|%252f)|[?&#])[^\s"'`<>]++(?:(?<==)(?:"[^"\r\n]*"|'[^'\r\n]*'))?)''')
_FOLDER = re.compile(r"/@fs/|/(?:home|Users)/(?!(?:\d+|[\da-f-]{36}|[:{][^/]*)/)[^/?#]+/|/Volumes/|/var/folders/|\b[A-Za-z]:[/\\]|(?i:\.hermes|hermes[_-]home|plugin-data)")
_PARAM = re.compile(r'''([?#&])([^?#&=]*+=(?:"[^"]*"|'[^']*'|[^&#]*)|[^?#&]+)''')
_PATH_END = r'''[^\s"'`<>()[\]{}]*+'''
_COMMON = re.compile(r"/usr/(?:local/)?(?:s?bin|lib\w*|share|include)\b")
_METHOD = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) $")


class _Paths:
    def __init__(self, roots: Collection[str] | None) -> None:
        folders = [rf"{re.escape(f.rstrip('/'))}(?![\w.-])" for f in sorted(roots or ()) if f]
        start = "|".join((_START, r"~[a-z_][\w-]*/", rf"/{_ROOT}\b", r"(?:\.\.[/\\])+" + _ROOT + r"[/\\]", *(folders if roots is not None else ["/"])))
        self.quoted = re.compile("|".join(rf"(?<={q})(?:{start})[^{q}\r\n]*" for q in "\"'`"))
        self.scanner = re.compile("|".join((
            rf"(?P<path>(?:(?<![\w./~-])|(?<=\s-[a-zA-Z]))(?:{start}){_PATH_END}|(?<![a-zA-Z\d])(?i:file):/{_PATH_END})",
            _ADDRESS, rf"(?<![\w+.-])[A-Za-z][\w+.-]*+://{_PATH_END}")))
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
        for view, positions in _views(text):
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
    raise ValueError("Hermes could not check for secrets. Nothing was recorded.")


def _command(items: list[Any]) -> bool:
    """A program with an option. A list of plain words, such as labels, is no command."""
    return len(items) > 1 and all(isinstance(word, str) for word in items) and not re.search(r"\s", items[0]) and any(
        word.startswith("-") for word in items[1:])


# Where an answer goes, not a text that somebody wrote. Hermes's filter takes every name of a chat for a secret, and then
# nobody in Telegram or Slack could be asked. It stays on this machine: `for_outside` hides it.
_SESSION_FIELDS = frozenset({"session", "session_id", "session_key", "driver_session"})
_CHAT = re.compile(r"agent:[\w.-]{1,64}:[\w.-]{1,64}:[\w.:@+-]{1,200}")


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
            return WITHHELD_BARRIER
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
            return HOLDOUT_REDACTED
        return self.paths.hide(shown) if self.paths else shown

    def words(self, words: list[str]) -> list[str]:
        command = shlex.join(words)
        try:
            shown = _filter(command)
        except ValueError:
            if self.writing:
                raise
            return [HOLDOUT_REDACTED] * len(words)
        return [self.text(word) if shown == command or shlex.quote(word) in shown else HIDDEN for word in words]

    def walk(self, item: Any, key: str | None = None) -> Any:
        if isinstance(item, str):
            if key in _SESSION_FIELDS and not self.paths and _CHAT.fullmatch(item) and not (self.unknown or _scenario(item, self.scenario)):
                return item
            return self.text(item, key)
        if isinstance(item, list):
            if _command(item):
                return self.words(item)
            return [self.walk(child) for child in item]
        if not isinstance(item, dict):
            return item
        result: dict[str, Any] = {}
        slot = 0
        for name, child in item.items():
            shown = self.text(name)
            if shown != name:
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
