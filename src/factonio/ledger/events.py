"""The closed event vocabulary and the values allowed in the ledger."""

from __future__ import annotations

import json
import math
import re
from dataclasses import KW_ONLY, dataclass
from enum import Enum, auto
from typing import Any

from ..foundation.private_text import decoded, withhold_addresses
from ..foundation.validators import no_duplicate_keys, validate_workstream_slug
from ..foundation.vocabulary import (
    PATH_TOKEN_RE, REDACTED_PATH, WITHHELD_BARRIER, contains_holdout_path,
    is_host_path_token, is_utf8_text, iso, parse_iso,
)

EVENT_VERSION = 1
_REQUIRED = {
    "request.accepted": "repo repository board mode request title",
    "plan.submitted": "version units criteria non_goals",
    "plan.adopted": "version",
    "attempt.started": "unit number charge",
    "attempt.reported": "unit head branch",
    "round.opened": "unit head base lanes",
    "check.reported": "lane verdict findings",
    "observation.recorded": "kind",
    "action.requested": "kind",
    "action.settled": "outcome",
    "decision.asked": "kind question why options recommended blocks digest",
    "decision.withdrawn": "reason",
    "decision.made": "kind option note digest",
    "note.recorded": "text",
}
TYPES = frozenset(_REQUIRED)


class Cause(Enum):
    PREVIOUS = auto()
    DECISION = auto()  # several notices can share one answer in the same append


PREVIOUS = Cause.PREVIOUS


@dataclass(frozen=True)
class New:
    type: str
    actor: str
    data: dict[str, Any]
    _: KW_ONLY
    cause: str | Cause | None = None
    key: str | None = None
    identity: str | None = None  # a pause's hold Card needs its event id before the append


@dataclass(frozen=True)
class Event:
    seq: int
    id: str
    stream: str
    n: int
    type: str
    v: int
    at: str
    actor: str
    cause: str | None
    key: str | None
    data: dict[str, Any]


def check_stream(stream: str) -> None:
    if not isinstance(stream, str):
        raise ValueError("Expected a stream name.")
    validate_workstream_slug(stream.removeprefix("repo:"), "stream")


_QUOTED = re.compile(r'''(?<!\w)(["'`])([^\r\n]*?)\1''')


def _path(token: str) -> bool:
    return contains_holdout_path(token) or is_host_path_token(token, prose=True)


def _quoted(match: re.Match[str]) -> str:
    quote, value = match.groups()
    if value and _path(value.partition(" ")[0]):
        return quote + REDACTED_PATH + quote
    return match.group()


def _token(match: re.Match[str]) -> str:
    token = match.group()
    path = token.rstrip(".!?:")
    return REDACTED_PATH + token[len(path):] if _path(path) else token


def stored_text(value: str, actor: str) -> str:
    """``value`` as the ledger holds it. Withholding the same text again changes nothing, so a fact equals its own record."""
    for _ in range(5):
        text = _withhold(value, actor)
        if text == value:
            return text
        value = text
    return WITHHELD_BARRIER


def _withhold(value: str, actor: str) -> str:
    if actor != "owner" and contains_holdout_path(decoded(value)):
        return WITHHELD_BARRIER
    text = withhold_addresses(value)
    text = PATH_TOKEN_RE.sub(_token, _QUOTED.sub(_quoted, text))
    # A disguised directory name can span tokens. Never return an unresolved reference.
    return WITHHELD_BARRIER if contains_holdout_path(text) else text


def private_location(fields: dict[str, Any]) -> str:
    """Point to the first cut using only the record, never an excerpt from the submitted text."""
    for field, raw in fields.items():
        if not isinstance(raw, str) or (safe := stored_text(raw, "system")) == raw:
            continue
        at = next((i for i, (a, b) in enumerate(zip(raw, safe, strict=False)) if a != b), len(safe))
        line, column = safe.count("\n", 0, at) + 1, at - safe.rfind("\n", 0, at)
        before = re.sub(r"[a-fA-F0-9]{40,}", "…", safe[:at]).split("\n")[-1].strip()[-72:]
        kind = "a private address" if re.match(r"(?i)https?(?::|%3a|%253a)", raw[at:]) else "private text"
        where = f" after ‘{before}’" if before else ""
        return f"the {field.replace('_', ' ')} contains {kind}{where} (line {line}, character {column})"
    return ""


def _clean(value: Any, actor: str) -> Any:
    if type(value) is dict:
        if not all(is_utf8_text(k) for k in value):
            raise ValueError("Event fields must have text names.")
        return {k: _clean(v, actor) for k, v in value.items()}
    if type(value) is list:
        return [_clean(v, actor) for v in value]
    if type(value) is str and is_utf8_text(value):
        return stored_text(value, actor)
    if value is None or type(value) in (bool, float, int):
        return value
    raise ValueError("Event data must contain only JSON values.")


def recorded(data: dict[str, Any], actor: str = "orchestrator") -> dict[str, Any]:
    """``data`` as the ledger will hold it. Facts are compared and fingerprinted only in this form: redacted text never equals
    the raw text it came from, and a digest of the raw text would let a withheld secret be guessed from the words around it."""
    clean: dict[str, Any] = _clean(data, actor)
    return clean


def _envelope(kind: str, actor: str, key: str | None) -> None:
    if kind not in TYPES:
        raise ValueError("Unknown event type.")
    if actor not in ("owner", "orchestrator", "worker", "system") or kind == "decision.made" and actor != "owner":
        raise ValueError("This actor cannot record the event.")
    if key is not None and (not is_utf8_text(key) or not key.strip()):
        raise ValueError("Expected a nonempty event key.")


def encode(kind: str, actor: str, data: dict[str, Any], key: str | None) -> str:
    _envelope(kind, actor, key)
    if type(data) is not dict or not data.keys() >= set(_REQUIRED[kind].split()):
        raise ValueError("Missing event facts.")
    if kind == "action.settled" and data["outcome"] not in ("done", "refused", "unknown"):
        raise ValueError("Unknown action outcome.")
    return json.dumps(_clean(data, actor), allow_nan=False, sort_keys=True)


def _finite(literal: str) -> float:
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError("Expected a finite JSON number.")
    return number


def decode(row: tuple[Any, ...]) -> Event:
    """Read the recorded facts, independent of today's redaction and required fields."""
    seq, identity, stream, n, kind, version, at, actor, cause, key, raw = row
    check_stream(stream)
    _envelope(kind, actor, key)
    data = json.loads(raw, object_pairs_hook=no_duplicate_keys, parse_float=_finite, parse_constant=_finite)
    if (version != EVENT_VERSION or seq < 1 or not re.fullmatch(r"e_[0-9a-f]{12}", identity)
            or iso(parse_iso(at)) != at or not isinstance(data, dict)):
        raise ValueError("Invalid stored event.")
    return Event(seq, identity, stream, n, kind, version, at, actor, cause, key, data)
