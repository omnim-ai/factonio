"""The closed event vocabulary and the values allowed in the ledger."""

from __future__ import annotations

import json
import math
import re
from dataclasses import KW_ONLY, dataclass
from enum import Enum, auto
from typing import Any

from ..foundation.validators import no_duplicate_keys, validate_workstream_slug
from ..foundation.vocabulary import for_record, is_utf8_text, iso, parse_iso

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


def _validate(value: Any) -> None:
    if type(value) is dict:
        if not all(is_utf8_text(k) for k in value):
            raise ValueError("Event fields must have text names.")
        for child in value.values():
            _validate(child)
    elif type(value) is list:
        for child in value:
            _validate(child)
    elif value is not None and type(value) not in (bool, float, int) and not (type(value) is str and is_utf8_text(value)):
        raise ValueError("Event data must contain only JSON values.")


def recorded(data: dict[str, Any], actor: str = "orchestrator") -> dict[str, Any]:
    """The display copy, independent of the actor. Never use it to identify an original."""
    _validate(data)
    clean: dict[str, Any] = for_record(data, writing=True)
    return clean


def _envelope(kind: str, actor: str, key: str | None) -> None:
    if kind not in TYPES:
        raise ValueError("Unknown event type.")
    if actor not in ("owner", "orchestrator", "worker", "system") or kind == "decision.made" and actor != "owner":
        raise ValueError("This actor cannot record the event.")
    if key is not None and (not is_utf8_text(key) or not key.strip()):
        raise ValueError("Expected a nonempty event key.")


MAX_DEPTH = 100


def _check_depth(data: Any) -> None:
    """One fact nested too deeply would stop every later read of the history."""
    level = [data]
    for _ in range(MAX_DEPTH):
        level = [child for x in level if isinstance(x, (dict, list, tuple)) for child in (x.values() if isinstance(x, dict) else x)]
        if not level:
            return
    raise ValueError(f"The facts are nested more than {MAX_DEPTH} levels deep.")


def encode(kind: str, actor: str, data: dict[str, Any], key: str | None) -> str:
    _envelope(kind, actor, key)
    if type(data) is not dict or not data.keys() >= set(_REQUIRED[kind].split()):
        raise ValueError("Missing event facts.")
    if kind == "action.settled" and data["outcome"] not in ("done", "refused", "unknown"):
        raise ValueError("Unknown action outcome.")
    _check_depth(data)
    clean = recorded(data)
    if key is not None and (clean != data or "event_mark" in data):
        from ..config.config.settings import private_digest
        clean["event_mark"] = private_digest(data)
    return json.dumps(clean, allow_nan=False, sort_keys=True)


def valid_mark(mark: Any) -> bool:
    return isinstance(mark, str) and re.fullmatch("[0-9a-f]{64}", mark) is not None


def same_mark(saved: Any, incoming: Any) -> bool:
    """Missing and malformed marks supply no evidence, even if they look alike."""
    return valid_mark(saved) and isinstance(incoming, str) and incoming == saved


def same_handoff(saved: dict[str, Any], incoming: dict[str, Any], mark: str | None) -> bool:
    """Only a stored report can predate the mark. Then compare every fact as originally required."""
    if not valid_mark(mark):
        raise ValueError("A handoff is already recorded. Submit the original result again to confirm it.")
    if "handoff_mark" not in saved:
        return saved == incoming
    return same_mark(saved["handoff_mark"], mark)


def same_note(saved: dict[str, Any], incoming: dict[str, Any]) -> bool:
    if not incoming["note"]:
        return saved.get("note") == "" and "note_mark" not in saved
    if "note_mark" not in saved:
        return valid_mark(incoming.get("note_mark")) and saved.get("note") == incoming["note"]
    return same_mark(saved["note_mark"], incoming.get("note_mark"))


def same_event(prior: Event, new: New) -> bool:
    """The saved original, not how Hermes would display the resubmission today."""
    if "event_mark" in prior.data:
        from ..config.config.settings import private_digest
        return same_mark(prior.data["event_mark"], private_digest(new.data))
    return json.dumps(prior.data, sort_keys=True) == json.dumps(new.data, sort_keys=True)


def event_key(key: str | None) -> str | None:
    # These are generated event ids or digests already, not submitted keys.
    if key is None or re.fullmatch(r"(?:note|done):[0-9a-f]{64}|check:e_[0-9a-f]{12}", key):
        return key
    from ..config.config.settings import private_digest
    return "private:" + private_digest(key)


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
