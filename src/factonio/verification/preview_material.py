"""Pure Core: what a publish preview may present (#473): the Build's routing hint, the recipe's result manifest, a live
URL, an artifact's path, its display class and its payload (zero I/O; nothing here fetches a URL or opens a file).

Every refusal is a `MaterialRefused` whose message is one of a few fixed sentences: the refused value is never echoed.
The confined reads are `repos.preview_files`; the redacted text is `projections.preview_served`.
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Iterable, Mapping, Optional, Sequence

from ..foundation.validators import full_sha_or_none, no_duplicate_keys
from ..foundation.vocabulary import HOLDOUT_RE, contains_holdout_reference, fold_text, is_host_path_value, is_utf8_text

RESULT_MAX_BYTES = 16 * 1024
TEXT_MAX_BYTES = 256 * 1024
FILE_MAX_BYTES = 8 * 1024 * 1024
DIAGNOSTIC_MAX_BYTES = 4 * 1024
VALUE_MAX_CHARS = 2048  # a hint or URL longer than this is refused whole
PATH_MAX_CHARS = 1024  # an artifact path; `preview.Artifact` stores no longer one and none with edge spaces

RESULT_FIELDS: Mapping[str, str] = {"live": "url", "artifact": "artifact"}  # recipe kind -> the manifest's only key
TEXT, IMAGE, DOWNLOAD = "text", "image", "download"
TEXT_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".json", ".diff", ".patch"})
IMAGE_TYPES: Mapping[str, str] = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                                  ".webp": "image/webp"}
# Matched at the start of the file. WebP is a RIFF container: bytes 4-7 are its length.
_IMAGE_SIGNATURES: Mapping[str, re.Pattern[bytes]] = {
    "image/png": re.compile(rb"\x89PNG\r\n\x1a\n"),
    "image/jpeg": re.compile(rb"\xff\xd8\xff"),
    "image/webp": re.compile(rb"RIFF[\s\S]{4}WEBP"),
}

BAD_RESULT = "The preview result is not one valid JSON object of the declared kind."
BAD_URL = "The preview URL is not an allowed HTTPS or assigned local address."
BAD_PATH = "The preview artifact is not a safe relative path."
BAD_TEXT = "The preview artifact is not valid UTF-8 text."
BAD_IMAGE = "The preview artifact does not match its image type."
TOO_LARGE = "The preview material is too large."
PRIVATE = "The preview material names private host or verification data."

_HINT_RE = re.compile(r"/(?:[A-Za-z0-9._~-]+/)*(?:[A-Za-z0-9._~-]+)?")
_URL_RE = re.compile(r"(https?)://([^/?#]*)([A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]*)")
_BAD_ESCAPE_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_ESCAPE_RE = re.compile(rb"%([0-9A-Fa-f]{2})")
_AUTHORITY_RE = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)(?::([1-9][0-9]{0,4}))?")
_HOST_LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_LABEL_RE = re.compile(r"[0-9]+|0x[0-9a-f]*")  # a browser reads a host ending in one as an IPv4 address
_UNSAFE_CHAR_RE = re.compile("[\x00-\x1f\x7f-\x9f\ufffd]")  # controls, or what an undecodable escape becomes
# As `fold_text` treats them: deleted, but the words around a tab or line break stay apart.
_DROP_CONTROLS = {**dict.fromkeys((*range(0x20), *range(0x7F, 0xA0))), **dict.fromkeys(map(ord, "\t\n\r"), " ")}
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
_PLUGIN_MARKERS = ("plugin-data/factonio", "/.hermes/")


class MaterialRefused(ValueError):
    """Preview material that may not be presented; the message is fixed and safe to show."""


@dataclass(frozen=True)
class ArtifactRef:
    """One accepted artifact, bound to the exact file: ``identity`` holds the (device, inode) of the data directory,
    each directory below it and the file. A later read serves it only while every field still matches."""

    path: str
    identity: tuple[tuple[int, int], ...]
    size_bytes: int
    sha256: str
    display: str
    media_type: str
    filename: str


# --- private markers -----------------------------------------------------------------------------


def _fold(text: str) -> str:
    return re.sub("/+", "/", text.replace("\\", "/")).casefold()


def private_markers(roots: Iterable[str]) -> tuple[str, ...]:
    """The host ``roots`` and the plugin's own data paths, folded for matching; a blank or root-only one is dropped."""
    folded = (_fold(r).rstrip("/") for r in roots if r.strip(" /\\."))
    return tuple(sorted({*folded, *_PLUGIN_MARKERS}))


def _names_marker(text: str, markers: Sequence[str]) -> bool:
    """Whether ``text`` names a marker, also one split by line breaks or controls (a NUL ends it, as in a binary's
    string table). A host root counts only as a whole path or the start of one: ``/app/x``, not ``/app.html``."""
    folded = _fold(text)
    return any(re.search(r"[\x01-\x1f\x7f-\x9f]*".join(map(re.escape, m))
                         + ("" if m in _PLUGIN_MARKERS else r"(?![.-]?\w)"), folded) for m in markers)


def private_text(text: str, markers: Sequence[str]) -> bool:
    """Whether a short value names a hidden scenario or a private root in any spelling a reader could restore."""
    return contains_holdout_reference(text) or any(_names_marker(t, markers) for t in (text, fold_text(text)))


def private_payload(data: bytes, markers: Sequence[str]) -> bool:
    """`private_text` for a whole file. Text is also read without its NULs, so UTF-16 is covered; compressed or
    encoded content is not: this finds known markers, it is not general secret detection. A file that is not UTF-8
    skips the Unicode folding, which would take seconds on a large image."""
    raw = data.decode("utf-8", "replace")
    text = raw.translate(_DROP_CONTROLS)
    hidden = HOLDOUT_RE.search(text) is not None if "\ufffd" in text else contains_holdout_reference(text)
    return hidden or any(_names_marker(t, markers) for t in {raw, raw.replace("\0", "")})


# --- routing hint --------------------------------------------------------------------------------


def preview_hint(value: Any) -> Optional[str]:
    """``value`` when it is a safe origin-relative path (``/``, ``/items/42``, ``/items/``), else ``None``."""
    if not isinstance(value, str) or len(value) > VALUE_MAX_CHARS or not _HINT_RE.fullmatch(value):
        return None
    unsafe = {".", ".."} & set(value.split("/")) or private_text(value, private_markers(()))
    return None if unsafe else value


def handoff_hint(handoffs: Sequence[Optional[Mapping[str, Any]]], *, branch: str, head_sha: str) -> Optional[str]:
    """The `preview_hint` of a Build's newest recorded handoff, only when that handoff names exactly ``branch`` and
    ``head_sha``. ``handoffs`` are oldest first, ``None`` for an unreadable one: it hides every older handoff."""
    newest = next((h for h in reversed(handoffs) if h is None or h), None)
    head = full_sha_or_none(head_sha)
    if newest is None or head is None or not branch or newest.get("branch") != branch:
        return None
    return preview_hint(newest.get("preview_hint")) if full_sha_or_none(newest.get("head_sha")) == head else None


# --- result manifest -----------------------------------------------------------------------------


def _not_finite(_constant: str) -> Any:
    raise ValueError("not a JSON number")


def parse_result(data: bytes, kind: str, *, port: int, markers: Sequence[str]) -> str:
    """The one value of a result manifest: the `live_url` of a ``live`` recipe or the `artifact_path` of an
    ``artifact`` one. The manifest is one UTF-8 JSON object holding exactly that kind's field."""
    if len(data) > RESULT_MAX_BYTES:
        raise MaterialRefused(TOO_LARGE)
    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=no_duplicate_keys, parse_constant=_not_finite)
    except (ValueError, RecursionError):
        raise MaterialRefused(BAD_RESULT) from None
    field = RESULT_FIELDS.get(kind)
    if not isinstance(result, dict) or set(result) != {field} or not isinstance(result[field], str):
        raise MaterialRefused(BAD_RESULT)
    return live_url(result[field], port=port, markers=markers) if kind == "live" else \
        artifact_path(result[field], markers=markers)


# --- live URL ------------------------------------------------------------------------------------


def _public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether an address literal is neither another spelling of this host nor a group. An IPv6 literal that embeds
    an IPv4 address (``::ffff:127.0.0.1``, ``::127.0.0.1``) is always refused."""
    embeds = isinstance(ip, ipaddress.IPv6Address) and (int(ip) >> 32) in (0, 0xFFFF)
    return not (embeds or ip.is_loopback or ip.is_unspecified or ip.is_multicast)


def _public_host(host: str) -> bool:
    """Whether ``host`` (lowercase) is a valid host name or address that does not spell loopback."""
    labels = host.split(".")
    try:
        if host.startswith("["):  # brackets hold an IPv6 literal only
            return _public_ip(ipaddress.IPv6Address(host[1:-1]))
        if _NUMERIC_LABEL_RE.fullmatch(labels[-1]):
            return _public_ip(ipaddress.IPv4Address(host))
    except ValueError:
        return False
    return len(host) <= 253 and all(_HOST_LABEL_RE.fullmatch(label) for label in labels) \
        and labels[-1] != "localhost" and host != "localhost.localdomain"


def _allowed_authority(scheme: str, authority: str, port: int) -> bool:
    parts = _AUTHORITY_RE.fullmatch(authority)
    if parts is None:
        return False
    host, given = parts.groups()
    if host in _LOOPBACK_HOSTS:
        return given == str(port)
    return scheme == "https" and (given is None or int(given) <= 65535) and _public_host(host.lower())


def _decodings(text: str) -> list[str]:
    """``text`` and each result of percent-decoding it again until nothing changes (each pass shortens it)."""
    found = [text]
    while True:
        decoded = _ESCAPE_RE.sub(lambda m: bytes([int(m[1], 16)]), found[-1].encode("utf-8")).decode("utf-8", "replace")
        if decoded == found[-1]:
            return found
        found.append(decoded)


def live_url(value: str, *, port: int, markers: Sequence[str]) -> str:
    """``value`` when it is an absolute HTTPS URL with a valid host, or names ``localhost``, ``127.0.0.1`` or
    ``[::1]`` (HTTP or HTTPS) at exactly the assigned ``port``. Never normalized, never requested."""
    parts = _URL_RE.fullmatch(value) if len(value) <= VALUE_MAX_CHARS else None
    if parts is None or _BAD_ESCAPE_RE.search(value) or not _allowed_authority(parts[1], parts[2], port):
        raise MaterialRefused(BAD_URL)
    target = _decodings(parts[3])
    if any(_UNSAFE_CHAR_RE.search(t) for t in target):
        raise MaterialRefused(BAD_URL)
    # A URL path always starts like a host path, so only an embedded one (`?file=/home/...`) counts beside the markers.
    # The host roots are matched against the target alone: `https://app/` does not name the root `/app`.
    if private_text(value, _PLUGIN_MARKERS) \
            or any(private_text(t, markers) or is_host_path_value(f"-{t}") for t in target):
        raise MaterialRefused(PRIVATE)
    return value


# --- artifact ------------------------------------------------------------------------------------


def artifact_path(value: Any, *, markers: Sequence[str]) -> str:
    """``value`` when it is a relative ``/``-separated path without empty, ``.`` or ``..`` components, backslashes,
    unprintable characters or edge spaces that names nothing private."""
    if not isinstance(value, str) or not is_utf8_text(value) or len(value) > PATH_MAX_CHARS \
            or not value.isprintable() or value != value.strip() or "\\" in value \
            or {"", ".", ".."} & set(value.split("/")):
        raise MaterialRefused(BAD_PATH)
    if private_text(value, markers) or is_host_path_value(value):
        raise MaterialRefused(PRIVATE)
    return value


def classify(path: str) -> tuple[str, str]:
    """``(display, media type)`` from the file name alone; anything but the listed text and raster suffixes is an
    opaque download."""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return TEXT, "text/plain"
    return (IMAGE, IMAGE_TYPES[suffix]) if suffix in IMAGE_TYPES else (DOWNLOAD, "application/octet-stream")


def size_limit(display: str) -> int:
    return TEXT_MAX_BYTES if display == TEXT else FILE_MAX_BYTES


def check_payload(data: bytes, display: str, media_type: str, *, markers: Sequence[str]) -> None:
    """Refuse a payload its display class may not present. Text is only decoded here: its private lines are
    withheld when it is served. A file that cannot be redacted line by line is refused whole."""
    if display == TEXT:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise MaterialRefused(BAD_TEXT) from None
        return
    if display == IMAGE and not _IMAGE_SIGNATURES[media_type].match(data):
        raise MaterialRefused(BAD_IMAGE)
    if private_payload(data, markers):
        raise MaterialRefused(PRIVATE)


def download_name(path: str, sha256: str) -> str:
    """A generated file name: the content digest plus the artifact's own suffix when it is short ASCII."""
    suffix = PurePosixPath(path).suffix.lower()
    return f"preview-{sha256[:12]}{suffix if re.fullmatch(r'[.][a-z0-9]{1,10}', suffix) else '.bin'}"
