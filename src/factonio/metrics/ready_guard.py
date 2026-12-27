"""A Ready Card the dispatcher keeps refusing for ``active_pr``: is it current, which episode, what to say (Pure Core).

`orchestrator.ready_guard` owns the facts and effects of the dispatch tick and the status read, which share these rules. A
refusal shows that the dispatcher held the Card, never that a PR exists, work is done or anything may start. Its episode lasts
until the Card provably left unclaimed Ready; time, silence, a restart or another subscriber earns no second request.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal, Mapping, NamedTuple, Optional, Sequence, get_args

from ..foundation.validators import WORKSTREAM_RE, no_duplicate_keys
from ..foundation.vocabulary import scrub_public

KIND = "ready_active_pr"
GUARD_REASON = "active_pr"
GUARD_EVENT = "respawn_guarded"
WINDOW_S = 300  # a refusal older than this is stale
MAX_EVENTS = 512  # events read per Card from before the window, and deciding ones in it, newest first
MAX_PAYLOAD = 256  # a longer payload is cut, so it proves nothing

Notification = Literal["not_attempted", "unroutable", "refused", "unknown", "accepted"]
# ``withdrawn``: not allowed yet, or reserved but provably never sent. ``unroutable``: no driver this process can address.
# Nobody was asked in either case, so somebody still may be. ``review``: an earlier request may or may not cover this refusal.
Receipt = Literal["reserved", "withdrawn", "review", "unroutable", "refused", "unknown", "accepted"]
_UNASKED = ("withdrawn", "unroutable")

# Events that say nothing about whether the Card is dispatchable. Any kind not listed here supersedes an older refusal. A
# heartbeat needs a claim, which is its own event.
NEUTRAL = ("heartbeat", "commented", "attached", "attachment_removed", "edited", "reprioritized")
# Events that prove the Card was not unclaimed Ready (``status`` counts by its payload). Anything else ends no episode.
_EXITS = frozenset({
    "created", "imported", "claimed", "spawned", "reclaimed", "crashed", "timed_out", "stale", "gave_up", "blocked",
    "block_loop_detected", "unblocked", "scheduled", "dependency_wait", "promoted", "promoted_manual", "review_requested",
    "review_reopened", "changes_requested", "completed", "archived",
})
# The statuses a ``status`` event proves an exit with; any other value proves nothing.
_ELSEWHERE = ("triage", "todo", "scheduled", "running", "blocked", "review", "done", "archived")


class Event(NamedTuple):
    """One ``task_events`` row; ``payload`` is read (capped) only for the kinds decided by it."""

    id: int
    kind: str
    payload: Any
    at: Any


class Mark(NamedTuple):
    """What is remembered of a Card: the event its last episode began with, the last refusal seen in it, its request."""

    episode: int
    guard_id: int
    receipt: str


class Scope(NamedTuple):
    """The Workstream's governing state on this board. ``release``: the board event (``None`` once Hermes pruned it) and
    time that ended its last pause, if it had one."""

    state: Literal["open", "closed", "unknown"]  # closed: paused, or its Cards live on another board
    release: Optional[tuple[Optional[int], int]] = None


class Look(NamedTuple):
    """A current refusal and the event its episode began with (0: not seen). ``due``: a request is still to be decided.
    ``first``: it would certainly be the episode's first. ``known``: the events read show whether this continues what was seen
    before; else the PM reviews that."""

    episode: int
    guard_id: int
    guard_at: int
    due: bool
    first: bool
    known: bool


def mark_of(row: Optional[Sequence[Any]]) -> Optional[Mark]:
    """A stored row as a `Mark`; ``ValueError`` for one that Factonio did not write."""
    if row is None:
        return None
    if [type(v) for v in row] != [int, int, str] or not 0 <= row[0] < row[1] or row[2] not in get_args(Receipt):
        raise ValueError("damaged record of a request")
    return Mark(*row)


def _field(event: Event, name: str) -> Any:
    """One field of the payload, ``None`` unless that is one whole JSON object naming each field once."""
    try:
        data = json.loads(event.payload, object_pairs_hook=no_duplicate_keys) if len(event.payload) <= MAX_PAYLOAD else None
    except (ValueError, TypeError, RecursionError):
        return None
    return data.get(name) if isinstance(data, dict) else None


def look(events: Sequence[Event], unread: int, mark: Optional[Mark], now: float, *, kept: bool = True) -> Optional[Look]:
    """The Card's current refusal: its newest deciding event, when that is a valid recent ``active_pr`` refusal, never one
    behind it. The board's event order says which is newest, the clock only whether it is recent. ``events``: those since
    ``mark``, newest first; from event ``unread`` down, some may be missing (0: none is), so a refusal below that may have been
    superseded and is not current. ``kept``: the board still holds the refusal of ``mark``. Without it Hermes pruned events,
    maybe an exit too, so only an exit that is left shows an end; the refusal read now is no less current."""
    guard = next((e for e in events if e.kind not in NEUTRAL), None)
    if guard is None or unread > guard.id or guard.kind != GUARD_EVENT or _field(guard, "reason") != GUARD_REASON \
            or type(guard.at) is not int or not 0 <= int(now) - guard.at <= WINDOW_S:
        return None
    began = next((e.id for e in events if e.id < guard.id and (
        e.kind in _EXITS or e.kind == "status" and _field(e, "status") in _ELSEWHERE)), None)
    if mark is None or began is not None:
        return Look(began or 0, guard.id, guard.at, True, True, began is not None or not unread)
    unasked, known = mark.receipt in _UNASKED, kept and not unread or guard.id == mark.guard_id
    return Look(mark.episode, guard.id, guard.at, unasked or not known, unasked or known, known)


def scope_of(state: Mapping[str, Any], here: Optional[str]) -> Scope:
    """The `Scope` of a checked pause state (`orchestrator.pause.read_state`) for the board ``here``. A known pause or other
    board closes it, however much reading that took. A state that took more than the dispatch tick may read never opens it,
    so status and the tick say the same, but its release still counts."""
    board, release = state["board"], state["release"]
    if state["paused"] or None not in (board, here) and board != here:
        return Scope("closed", release)
    unproven = state.get("wide") or None in (board, here) or state["decision"] is not None and release is None
    return Scope("unknown" if unproven else "open", release)


def excluded(found: Look, scope: Scope) -> bool:
    """Is this refusal known not to count: the Workstream is closed here, or the Card was refused before its last pause ended?
    The board's event order shows that, and the release's own second does not count. With the release's event pruned an open
    Workstream waits for one the tick remembers; an unknown one has only the recorded times."""
    if scope.state == "closed" or scope.release is None:
        return scope.state == "closed"
    event, at = scope.release
    if event is None:
        return scope.state == "open" or found.guard_at <= at
    return found.guard_id <= event or found.guard_at == at


def in_scope(found: Look, scope: Scope) -> bool:
    """May this refusal be acted on: the Workstream is open here, and nothing excludes the refusal?"""
    return scope.state == "open" and not excluded(found, scope)


def receipt_of(answer: Any) -> Receipt:
    """What the host's answer to one request says; only a literal boolean says anything."""
    return "accepted" if answer is True else "refused" if answer is False else "unknown"


_ASK = ("PM: recheck its current state and gates, compare the actual work and evidence with the validated handoff this Card "
        "requires, and identify what is missing before any further step. The refusal proves no delivery and authorizes "
        "nothing: do not infer completion or rerun from it.")
_NOTICE: dict[Notification, str] = {
    "not_attempted": "No request to the driving session has been attempted yet",
    "unroutable": "No request was sent: at the last check this Card had no unique driving session the host could address",
    "refused": "The host refused the one request to the driving session, and it is not repeated",
    "accepted": "The host accepted one request for the driving session, which confirms no receipt, action or resolution",
    "unknown": "Whether the driving session was asked is unknown, and it is not asked again",
}
_PUBLIC: dict[str, Notification] = {"withdrawn": "not_attempted", "unroutable": "unroutable", "refused": "refused",
                                    "accepted": "accepted"}
_REVIEW = (" PM review: the events kept and read of this Card do not show whether it left Ready since an earlier refusal. This "
           "may be the same stall or a new one, and a changed or unchanged key proves neither.")
_DUPLICATE = (" An earlier request may already cover it, so another could be a duplicate. Before asking anyone, recheck the "
              "Card's state, its transitions since then, the earlier notice, its gates and its required handoff evidence.")


def request_text(board: str, workstream: str, card_id: str) -> Optional[str]:
    """The one request, from validated public names only; ``None`` when a name is not safe to send."""
    if not all(WORKSTREAM_RE.fullmatch(name) and scrub_public(name) == name for name in (board, workstream, card_id)):
        return None
    return (f"[Factonio] Board {board}, Workstream {workstream}, Card {card_id}: the dispatcher refused this Ready Card "
            f"({GUARD_REASON}). {_ASK}")


def finding(found: Look, mark: Optional[Mark], scope: Scope, *, readable: bool, identity: Sequence[str]) -> dict[str, Any]:
    """The Card's public ``watchdog_finding``. ``readable``: what is remembered of it could be read. ``identity``: its board
    generation, Workstream and id."""
    notification: Notification = "not_attempted"
    if not readable or not found.first:
        notification = "unknown"
    elif mark is not None and mark.episode == found.episode:
        notification = _PUBLIC.get(mark.receipt, "unknown")
    key = hashlib.sha256(json.dumps([KIND, *identity, found.episode]).encode("utf-8")).hexdigest()[:32]
    notes = " Its pause state or governing board cannot be read, so check that first." if scope.state == "unknown" else ""
    if not found.known or mark is not None and mark.episode == found.episode and mark.receipt == "review":
        notes += _REVIEW + (_DUPLICATE if notification == "unknown" else "")
    return {"kind": KIND, "run_id": None, "key": key, "notification": notification,
            "reason": f"The dispatcher refused this Ready Card ({GUARD_REASON}). {_ASK} {_NOTICE[notification]}.{notes}"}
