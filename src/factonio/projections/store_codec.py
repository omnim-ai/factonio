"""Pure codec of one persisted projection entry (`store`): exact typed strict-JSON encode / decode, no I/O.

An entry is one JSON object ``{"format", "code", "python", "schemas", "home", "sha256", "entry"}``: the `Header` the
running process expects, the SHA-256 of the raw ``entry`` bytes and ``entry`` itself, ``[[key, version, grain], mode,
payload]``. JSON has no tuple or frozenset, so those values are tagged: an array is a ``list``, ``{"t": [...]}`` a
``tuple``, ``{"s": [...]}`` a ``frozenset`` and ``{"d": [[key, value], ...]}`` a ``dict`` (str keys, insertion order
kept). The key / version / grain triple is always tagged. A payload of only ``dict`` (str keys), ``list`` and scalars
is plain JSON (mode ``0``), a ``tuple`` of such items a plain array (mode ``2``, every ``(detail, attention)`` view),
any other payload tagged (mode ``1``). Only ``None``, ``bool``, ``int``, finite ``float`` and ``str`` are scalars;
anything else (subclasses included) is refused on encode. Every entry is written ASCII-escaped.

Decoding accepts only an entry of the expected `Header` whose hash matches, and parses it strictly: any other format
number, source digest, Python, schema cookie or home, a changed byte, a truncation, non-ASCII bytes, a duplicate
object key or set member, an unknown or malformed tag, trailing data, ``NaN`` / ``Infinity`` or oversized input raises
`EntryError`.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Hashable, NamedTuple, Optional

FORMAT = 1
MAX_ENTRY_BYTES = 8 * 1024 * 1024
_SHA_LEN = 64
_ENTRY_SEP = b'","entry":'
_PLAIN, _TAGGED, _PAIR = 0, 1, 2


class EntryError(ValueError):
    """An entry that must not be used (foreign, stale, damaged or unencodable)."""


class Header(NamedTuple):
    """What an entry is valid for: the format, source digest, Python ``major.minor``, the `kanban.db` / `trail.db`
    schema cookies and the resolved root Hermes home of the process that may use it."""

    code: str
    python: str
    schemas: tuple[Optional[int], Optional[int]]
    home: str


class Entry(NamedTuple):
    key: Hashable
    version: Hashable
    grain: Any
    payload: Any


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _scalar(value: Any) -> bool:
    if type(value) is float and not math.isfinite(value):
        raise EntryError("non-finite float")
    return value is None or type(value) in (bool, int, float, str)


def _tag(value: Any) -> Any:
    kind = type(value)
    if _scalar(value):
        return value
    if kind is list:
        return [_tag(v) for v in value]
    if kind is tuple:
        return {"t": [_tag(v) for v in value]}
    if kind is frozenset:
        return {"s": sorted((_tag(v) for v in value), key=_canonical)}
    if kind is dict and all(type(k) is str for k in value):
        return {"d": [[k, _tag(v)] for k, v in value.items()]}
    raise EntryError(f"unsupported type {kind.__name__}")


def _plain(value: Any) -> bool:
    """``value`` holds only ``dict`` (str keys), ``list`` and scalars: plain JSON decodes it with its exact types."""
    kind = type(value)
    if value is None or kind in (bool, int, float, str):
        return True
    if kind is list:
        return all(_plain(v) for v in value)
    return kind is dict and all(type(k) is str and _plain(v) for k, v in value.items())


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise EntryError("non-finite number")
    return value


def _reject_constant(name: str) -> Any:
    raise EntryError(f"non-finite number {name}")


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise EntryError("duplicate object key")
    return out


def _members(body: list[Any]) -> frozenset[Any]:
    try:
        members = frozenset(body)
    except TypeError:
        raise EntryError("unhashable set member") from None
    if len(members) != len(body):
        raise EntryError("duplicate set member")
    return members


def _mapping(body: list[Any]) -> dict[str, Any]:
    if any(type(p) is not list or len(p) != 2 or type(p[0]) is not str for p in body):
        raise EntryError("a mapping holds [str, value] pairs")
    return _object([(k, v) for k, v in body])


_TAGS = {"t": tuple, "s": _members, "d": _mapping}


def _tagged(pairs: list[tuple[str, Any]]) -> Any:
    """Tagged-JSON ``object_pairs_hook``: every object is exactly one known tag over an array."""
    if len(pairs) != 1 or type(pairs[0][1]) is not list or pairs[0][0] not in _TAGS:
        raise EntryError("an object must be exactly one known tag over an array")
    return _TAGS[pairs[0][0]](pairs[0][1])


_TAGGED_JSON = json.JSONDecoder(object_pairs_hook=_tagged, parse_float=_finite, parse_constant=_reject_constant)
_PLAIN_JSON = json.JSONDecoder(object_pairs_hook=_object, parse_float=_finite, parse_constant=_reject_constant)


def _parse(decoder: json.JSONDecoder, text: str, at: int = 0) -> tuple[Any, int]:
    """``(value, end)`` of the JSON document starting exactly at ``text[at]``."""
    try:
        return decoder.raw_decode(text, at)
    except EntryError:
        raise
    except (RecursionError, ValueError, TypeError) as exc:
        raise EntryError("undecodable value") from exc


def encode_value(value: Any) -> bytes:
    """Canonical tagged JSON bytes of ``value`` (`EntryError` on an unsupported type)."""
    try:
        return _canonical(_tag(value)).encode("ascii")
    except (RecursionError, ValueError) as exc:
        raise EntryError("unencodable value") from exc


def decode_value(raw: bytes) -> Any:
    """Strict inverse of `encode_value` (`EntryError` on anything it would not produce a value for)."""
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise EntryError("not ASCII JSON") from None
    value, end = _parse(_TAGGED_JSON, text)
    if end != len(text):
        raise EntryError("trailing data")
    return value


def entry_name(key: Hashable) -> str:
    """The file name of ``key``'s entry: 32 hex of the SHA-256 of its encoding, plus ``.json``."""
    return hashlib.sha256(encode_value(key)).hexdigest()[:32] + ".json"


def _prefix(header: Header) -> bytes:
    head = {"format": FORMAT, "code": header.code, "python": header.python, "schemas": list(header.schemas),
            "home": header.home}
    return _canonical(head)[:-1].encode("ascii") + b',"sha256":"'


def _payload(value: Any) -> tuple[int, bytes]:
    try:
        if _plain(value):
            return _PLAIN, _canonical(value).encode("ascii")
        if type(value) is tuple and all(_plain(v) for v in value):
            return _PAIR, _canonical(list(value)).encode("ascii")
    except (RecursionError, ValueError) as exc:
        raise EntryError("unencodable value") from exc
    return _TAGGED, encode_value(value)


def encode_entry(header: Header, entry: Entry) -> bytes:
    mode, payload = _payload(entry.payload)
    body = b"[" + encode_value([entry.key, entry.version, entry.grain]) + b"," + str(mode).encode("ascii") + b"," \
        + payload + b"]"
    raw = _prefix(header) + hashlib.sha256(body).hexdigest().encode("ascii") + _ENTRY_SEP + body + b"}"
    if len(raw) > MAX_ENTRY_BYTES:
        raise EntryError("entry too large")
    return raw


def _body(header: Header, raw: bytes) -> str:
    """The ``entry`` text of ``raw`` once its header is ``header``'s and its hash matches, else `EntryError`."""
    prefix = _prefix(header)
    start = len(prefix) + _SHA_LEN + len(_ENTRY_SEP)
    if len(raw) > MAX_ENTRY_BYTES or not raw.startswith(prefix) or not raw.endswith(b"}") \
            or raw[len(prefix) + _SHA_LEN:start] != _ENTRY_SEP:
        raise EntryError("foreign or damaged header")
    body = raw[start:-1]
    if hashlib.sha256(body).hexdigest().encode("ascii") != raw[len(prefix):len(prefix) + _SHA_LEN]:
        raise EntryError("payload hash mismatch")
    try:
        return body.decode("ascii")  # every entry is written ASCII-escaped
    except UnicodeDecodeError:
        raise EntryError("not ASCII JSON") from None


def decode_entry(header: Header, raw: bytes) -> Entry:
    """The `Entry` of ``raw`` when it is exactly what `encode_entry` wrote for ``header``, else `EntryError`."""
    text = _body(header, raw)
    if not text.startswith("["):
        raise EntryError("an entry is [[key, version, grain], mode, payload]")
    meta, at = _parse(_TAGGED_JSON, text, 1)
    if type(meta) is not list or len(meta) != 3 or text[at:at + 3] not in (",0,", ",1,", ",2,"):
        raise EntryError("an entry is [[key, version, grain], mode, payload]")
    mode = int(text[at + 1])
    payload, end = _parse(_TAGGED_JSON if mode == _TAGGED else _PLAIN_JSON, text, at + 3)
    if end != len(text) - 1 or not text.endswith("]"):
        raise EntryError("trailing data")
    if mode == _PAIR:
        if type(payload) is not list:
            raise EntryError("a pair payload is an array")
        payload = tuple(payload)
    try:
        hash((meta[0], meta[1]))
    except TypeError:
        raise EntryError("unhashable key or version") from None
    return Entry(meta[0], meta[1], meta[2], payload)
