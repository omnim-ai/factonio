"""A Ready Card the dispatcher keeps refusing for ``active_pr``: is it current, which episode, what to say (Pure Core).

`orchestrator.ready_guard` gathers the facts and owns every effect; the dispatch tick and the status read share these rules.
A refusal is evidence that the dispatcher held the Card, never that a PR exists, that work is done or that anything may
start. An episode lasts until the Card provably left unclaimed Ready: time, silence, a restart or another subscriber never
end one, so none of them earns a second request.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal, Mapping, NamedTuple, Optional, Sequence, get_args

from ..foundation.validators import WORKSTREAM_RE
from ..foundation.vocabulary import WORKER_PROFILE, scrub_public

KIND = "ready_active_pr"
GUARD_REASON = "active_pr"
GUARD_EVENT = "respawn_guarded"
WINDOW_S = 300  # a refusal older than this is stale
MAX_EVENTS = 512  # events read per Card up to its refusal; past them, whether it left Ready in between is unproven

Notification = Literal["not_attempted", "unroutable", "refused", "unknown", "accepted"]
Receipt = Literal["reserved", "unroutable", "refused", "unknown", "accepted"]

# Events that say nothing about whether the Card is dispatchable. Any kind not listed here supersedes an older refusal.
NEUTRAL = frozenset({"commented", "attached", "attachment_removed", "edited", "reprioritized"})
# Events that prove the Card was not unclaimed Ready (``status`` counts by its payload). Anything else ends no episode.
_EXITS = frozenset({
    "created", "imported", "claimed", "spawned", "reclaimed", "crashed", "timed_out", "stale", "gave_up", "blocked",
    "block_loop_detected", "unblocked", "scheduled", "dependency_wait", "promoted", "promoted_manual", "review_requested",
    "review_reopened", "changes_requested", "completed", "archived",
})
# The statuses a ``status`` event proves an exit with; any other value proves nothing.
_ELSEWHERE = ("triage", "todo", "scheduled", "running", "blocked", "review", "done", "archived")
_CARD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_BOARD_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


class Event(NamedTuple):
    """One ``task_events`` row; ``payload`` is read (capped) only for the kinds decided by it."""

    id: int
    kind: str
    payload: Optional[str]
    at: Any


class Mark(NamedTuple):
    """What is remembered of a Card's last episode: its key, the last refusal seen in it and what became of its request."""

    episode: str
    guard_id: int
    guard_at: int
    receipt: str


class Release(NamedTuple):
    """What ended the Workstream's last pause. ``event``: that board event, ``None`` when Hermes no longer keeps it."""

    event: Optional[int]
    at: int


class Scope(NamedTuple):
    """The Workstream's governing state on this board, with the release of its last pause, if it had one."""

    state: Literal["open", "closed", "unknown"]  # closed: paused, or its Cards live on another board
    release: Optional[Release] = None


class Look(NamedTuple):
    """A current refusal. ``due``: its episode has no decided request yet, or cannot be told from the remembered one.
    ``proven``: the events read show that it is the remembered episode, or where it began."""

    episode: str
    guard_id: int
    guard_at: int
    due: bool
    proven: bool


def is_candidate(card: Mapping[str, Any]) -> bool:
    """An unclaimed Ready Factonio Card of a Workstream. ``run_live``: its current run has not ended."""
    return (card.get("status") == "ready" and card.get("assignee") == WORKER_PROFILE and bool(card.get("workstream"))
            and card.get("claim_lock") is None and card.get("worker_pid") is None and not card.get("run_live"))


def _payload(event: Event) -> Mapping[str, Any]:
    try:
        data = json.loads(event.payload or "")
    except (ValueError, TypeError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _exits(event: Event) -> bool:
    if event.kind == "status":
        return _payload(event).get("status") in _ELSEWHERE
    return event.kind in _EXITS


def _current_guard(events: Sequence[Event], now: float) -> Optional[Event]:
    """The newest deciding event when it is a valid recent ``active_pr`` refusal; never one behind it. The board's event
    order says which is newest, the clock only whether it is recent."""
    newest = next((e for e in events if e.kind not in NEUTRAL), None)
    if newest is None or newest.kind != GUARD_EVENT or _payload(newest).get("reason") != GUARD_REASON:
        return None
    return newest if type(newest.at) is int and 0 <= int(now) - newest.at <= WINDOW_S else None


def look(events: Sequence[Event], mark: Optional[Mark], now: float, *, board: str, workstream: str, card_id: str
         ) -> Optional[Look]:
    """The current refusal of one Card, ``None`` without one. ``events``: its newest deciding one and those before it, back
    to ``mark`` when there is one; more than ``MAX_EVENTS`` show that older events were left out. The remembered refusal
    itself needs no history: nothing lies between."""
    whole = len(events) <= MAX_EVENTS
    ordered = sorted(events, key=lambda e: e.id, reverse=True)
    guard = _current_guard(ordered, now)
    if guard is None:
        return None
    seen = mark.guard_id if mark is not None else 0
    left = next((e.id for e in ordered if seen < e.id < guard.id and _exits(e)), None)
    if mark is not None and left is None:
        proven = whole or guard.id <= seen
        return Look(mark.episode, guard.id, guard.at, not proven, proven)
    identity = json.dumps([KIND, board, workstream, card_id, left or 0])
    return Look(hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32], guard.id, guard.at, True,
                whole or left is not None)


def may_ask(found: Look, mark: Optional[Mark]) -> bool:
    """Would a request for this episode certainly be its first? Yes when nothing is remembered of the Card, because every
    request is remembered before it is made; otherwise only when the episode is proven."""
    return mark is None or found.proven


def in_scope(found: Look, scope: Scope) -> bool:
    """May this refusal be acted on: the Workstream is open here, and the Card was refused after any pause ended? The
    board's event order decides that, whatever the clock did, but the release's own second never counts."""
    if scope.state != "open" or scope.release is None:
        return scope.state == "open"
    event, at = scope.release
    return found.guard_at > at if event is None else found.guard_id > event and found.guard_at != at


def is_shown(found: Look, scope: Scope) -> bool:
    """Does status show it? As `in_scope`, and also while the governing state cannot be read."""
    return scope.state == "unknown" or in_scope(found, scope)


def receipt_of(answer: Any) -> Receipt:
    """What the host's answer to one request says; only a literal boolean says anything."""
    if answer is True:
        return "accepted"
    return "refused" if answer is False else "unknown"


_ASK = ("PM: recheck its current state and gates, compare the actual work and evidence with the validated handoff this Card "
        "requires, and identify what is missing before any further step. The refusal proves no delivery and authorizes "
        "nothing: do not infer completion or rerun from it.")
_NOTICE: dict[Notification, str] = {
    "not_attempted": "No request to the driving session has been attempted yet",
    "unroutable": "No request was sent: this Card has no unique driving session the host can address",
    "refused": "The host refused the one request to the driving session, and it is not repeated",
    "accepted": "The host accepted one request for the driving session, which confirms no receipt, action or resolution",
    "unknown": "Whether the driving session was asked is unknown, and it is not asked again",
}


def request_text(board: str, workstream: str, card_id: str) -> Optional[str]:
    """The one request, from validated public names only; ``None`` when a name is not safe to send."""
    names = ((_BOARD_RE, board), (WORKSTREAM_RE, workstream), (_CARD_RE, card_id))
    if not all(pattern.fullmatch(name) and scrub_public(name) == name for pattern, name in names):
        return None
    return (f"[Factonio] Board {board}, Workstream {workstream}, Card {card_id}: the dispatcher refused this Ready Card "
            f"({GUARD_REASON}). {_ASK}")


def notification_of(found: Look, mark: Optional[Mark], *, readable: bool) -> Notification:
    """What became of the episode's request. ``readable``: the store of receipts could be read."""
    if not readable or not may_ask(found, mark):
        return "unknown"
    if found.due or mark is None:
        return "not_attempted"
    known: tuple[Notification, ...] = get_args(Notification)
    return next((n for n in known if n == mark.receipt), "unknown")  # reserved without an outcome is unknown too


def finding(found: Look, notification: Notification, scope: Scope) -> dict[str, Any]:
    """The Card's public ``watchdog_finding``."""
    unread = " Its pause state or governing board cannot be read, so check that first." if scope.state == "unknown" else ""
    return {"kind": KIND, "run_id": None, "key": found.episode, "notification": notification,
            "reason": f"The dispatcher refused this Ready Card ({GUARD_REASON}). {_ASK} {_NOTICE[notification]}.{unread}"}
