"""What a reviewer's words keep when they are recorded for good: web routes, closing tags, docs pages and commit links. Never a
secret, an address that is itself a key, or a folder of this computer."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Optional
from urllib.parse import unquote

from .vocabulary import CREDENTIAL_RE, LINE_TAIL, WITHHELD_BARRIER, WITHHELD_SENSITIVE, contains_holdout_reference, names_any

# The same for a reviewer's own words (`review_text`), which a repair works from: a web route, a closing tag, a relative path
# and a plain web address (`withhold_addresses`) stay. A host path needs its root AND a folder in it, and still runs to its closing quote
# or line end.
_HOST_ROOT = "(?:home|Users|root|tmp|var|private|opt|mnt|srv|Volumes|etc|usr|data|run|Library)"
_HOST_START = (rf"(?:/{_HOST_ROOT}/|~[/\\]|[A-Za-z]:[/\\](?!/)"
               r"|(?i:file):/|(?<![\w\\])\\\\[\w.$-]+[/\\])")
PRIVATE_TEXT_RE = re.compile("|".join((
    CREDENTIAL_RE.pattern,
    r"(?<![\w+.-])(?!(?i:https?|file):)[A-Za-z][\w+.-]*://\S+",
    r"(?<![\w+.-])(?i:https?)://[^/\s@]*@\S+",  # a login in the address
    *(rf"(?<={q}){_HOST_START}[^{q}\r\n]*(?={q})" for q in "\"'`"),
    rf"(?<![\w./~-]){_HOST_START}{LINE_TAIL}",
    rf"(?<![\w./~-])(?:\.\.[/\\])+{_HOST_ROOT}[/\\]{LINE_TAIL}",
    rf"(?<!\S)\S*?(?i:\.hermes|hermes[_-]home|plugin-data){LINE_TAIL}",
)))

_ADDRESS_RE = re.compile(r"(?<![\w+.-])(?i:https?)://[^\s\"'`<>]+")
# Whoever has one of these addresses can post or read with it.
_KEY_ADDRESS_RE = re.compile(
    r"(?i:https?://(?:hooks\.[\w.-]+/|[\w.-]*discord(?:app)?\.com/api/webhooks/|api\.telegram\.org/(?:file/)?bot"
    r"|[\w.-]*webhook\.office\.com/|maker\.ifttt\.com/|[^/]*/(?:[^?#]*/)?webhooks?/[^/?#]{16,}))")
_PARAMETER_RE = re.compile(
    r"(?<=[?&#])[\w.-]{0,64}?(?i:sig|key|auth|code|session|passw|token|secret|otp|jwt)[\w.-]{0,64}=[^\s&\"'`<>]*")
_HOME_IN_ADDRESS_RE = re.compile(r"/@fs/|/(?:home|Users)/[^/?#]+/|/Volumes/|/var/folders/|/[A-Za-z]:[/\\]")
_LOCAL_RE = re.compile(r"(?i:https?)://(?:localhost|127\.[\d.]+|0\.0\.0\.0|\[::1?\]|[\w-]+\.local)(?::\d+)?/")
_LOCAL_FOLDER_RE = re.compile(r"/(?:home|Users|root|tmp|var|private|opt|mnt|srv|etc|usr|run|Library)/[^/?#]+/")
_WORD_RE = re.compile(r"[A-Z]?[a-z]{2,}")


def decoded(text: str) -> str:
    """``text`` without percent encoding, however often it was applied."""
    for _ in range(5):
        plain = unquote(text) if "%" in text else text
        if plain == text:
            break
        text = plain
    return text


def _random(segment: str) -> bool:
    """A long path segment of small letters, capitals and digits that is mostly not words. Slugs, file names and commit ids are."""
    chars = sum(map(str.isalnum, segment))
    return (chars >= 20 and all(any(map(kind, segment)) for kind in (str.islower, str.isupper, str.isdigit))
            and sum(map(str.isalnum, _WORD_RE.sub("", segment))) > 0.4 * chars)


def _private(address: str) -> bool:
    plain = decoded(address)
    path = re.split(r"[?#]", plain, maxsplit=1)[0]
    return bool(_KEY_ADDRESS_RE.match(plain) or _HOME_IN_ADDRESS_RE.search(plain)
                or _LOCAL_RE.match(plain) and _LOCAL_FOLDER_RE.search(plain)
                or any(_random(part) for part in path.split("/")[3:]))


def withhold_addresses(text: str, mark: str) -> str:
    """``text`` with ``mark`` for each address that is a key or names a folder here, and for each secret parameter."""
    def one(match: re.Match[str]) -> str:
        whole = match.group()
        address = whole.rstrip(".,;:!?)]}*")
        return mark + whole[len(address):] if _private(address) else whole

    return _PARAMETER_RE.sub(mark, _ADDRESS_RE.sub(one, text))


def withhold_folders(text: str, folders: Sequence[str], mark: str) -> str:
    """``text`` with ``mark`` for each path inside one of ``folders``: up to its closing quote or the end of its line."""
    for folder in sorted(folders, key=len, reverse=True):
        if folder in text:
            text = re.sub(rf"(?<![\w.~-]){re.escape(folder)}(?![\w-])[^\"'`\r\n]*", lambda _: mark, text)
    return text


def review_text(text: str, hidden: Optional[Collection[str]] = (), folders: Sequence[str] = ()) -> str:
    """A reviewer's ``text`` for whoever repairs or retests: withheld like `barrier_text` when it mentions a holdout or a
    ``hidden`` name, also percent-encoded; else only secrets, private addresses and host paths (`PRIVATE_TEXT_RE`, and the
    ``folders`` of this installation) are `WITHHELD_SENSITIVE` (owner decision, 1 January 2027)."""
    if hidden is None or any(contains_holdout_reference(t) or names_any(t, hidden) for t in {text, decoded(text)}):
        return WITHHELD_BARRIER
    text = withhold_addresses(withhold_folders(text, folders, WITHHELD_SENSITIVE), WITHHELD_SENSITIVE)
    return PRIVATE_TEXT_RE.sub(WITHHELD_SENSITIVE, text)
