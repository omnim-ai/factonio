"""The owner's review of every finished Workstream and what its confirmation may close (Pure Core).

`work.done_review` is the Finished group of `work.active_view`, whole and in its order. Each entry carries a pin: a digest of the row
as reviewed and of its Workstream's own evidence (`work_facts.reviewed_digest`), so a change elsewhere, or a peer's own
closure, leaves it as it is. `bind` ties the exact ordered entries to the Repository filter, the stores and a secret only the
server has: `is_bound` is the one authority on whether a confirmed review was served here. `judge` compares one target, read
again inside its own write transaction, with what was reviewed; whether it may close at all stays with
`metrics.workstream_closure.manual_done_decision`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .pins import digest

ENTRY_KEYS: tuple[str, ...] = ("workstream", "title", "repo", "pin")
WORKER_REASON = "Only the owner can mark work Done. Nothing can be confirmed from a worker."
PARTIAL_REASON = ("Some plans, pause states or names could not be read, so this list may be incomplete. Refresh Work before "
                  "marking anything Done.")
CONFLICT = "This is not a review Factonio served, or it is no longer valid. Nothing was written. Review the list again."
CARDS_CHANGED = "Its Cards changed since the review. Review it again."
GONE = "There is no such Workstream any more."
REOPENED = "It was marked Done from this review and reopened since. It was not closed again."


class Standing(NamedTuple):
    """One Workstream as Work shows it now."""

    row: Mapping[str, Any]
    group: Optional[str]
    pin: str
    closed: bool
    plan: str
    cards: str  # `pins.cards_digest`
    unread: Optional[str]  # what of it could not be read, in words
    done_id: Optional[str]  # the Done decision in force


def bind(secret: bytes, stores: Sequence[str], repo: Optional[str], entries: Sequence[Mapping[str, Any]], nonce: str) -> str:
    """The review of exactly ``entries``, in this order, under the ``repo`` filter, on ``stores``. ``nonce``: this one reading."""
    said = json.dumps([list(stores), repo, nonce, [[e[k] for k in ENTRY_KEYS] for e in entries]])  # ASCII, whatever the text
    return f"{repo or ''}:{nonce}:{hmac.new(secret, said.encode('ascii'), hashlib.sha256).hexdigest()}"


def is_bound(secret: bytes, stores: Sequence[str], given: str, entries: Sequence[Mapping[str, Any]]) -> bool:
    """Whether `bind` made ``given`` for ``entries``; it names its own filter and reading."""
    repo, _, nonce = given.rpartition(":")[0].rpartition(":")
    made = bind(secret, stores, repo or None, entries, nonce)
    return hmac.compare_digest(made.encode("utf-8", "surrogatepass"), given.encode("utf-8", "surrogatepass"))


def target_key(given: str, workstream: str) -> str:
    """The idempotency key of one Workstream's closure under one review."""
    return f"work-done-{digest([given, workstream])}"


def _what_changed(reviewed: Mapping[str, Any], now: Standing) -> str:
    """Why ``now`` is not what was ``reviewed``, by what matters most to the owner."""
    if now.group == "needs_you":
        return "A decision waits for you."
    if now.row["paused"]:
        return "It is paused."
    if now.plan == "left":
        return "Its plan has work that has not started."
    if now.plan == "unproven":
        return "Its plan does not match the started Units."
    if now.group != "finished":
        return "It is no longer finished."
    for key, said in (("title", "It was renamed"), ("repo", "Its Repository changed")):
        if now.row[key] != reviewed[key]:
            return f"{said} since the review. It is still finished: review it again."
    return "It changed since the review. It is still finished: review it again."


def judge(reviewed: Mapping[str, Any], now: Optional[Standing], cards: str) -> Optional[tuple[str, str]]:
    """``(outcome, reason)`` that keeps a target open, else ``None``: it is exactly what was ``reviewed``. ``cards``: the digest of
    the Cards the closure rule just decided on, which a view kept from before a change does not match."""
    if now is None:
        return "not_found", GONE
    if now.unread is not None:
        return "unreadable", now.unread
    if now.pin != reviewed["pin"]:
        return "changed", _what_changed(reviewed, now)
    return None if now.cards == cards else ("changed", CARDS_CHANGED)


def judge_repeat(now: Optional[Standing]) -> tuple[str, Optional[str], Optional[str]]:
    """``(outcome, reason, decision id)`` of a target this review already closed: ``already_done`` with the Done decision in
    force now, which a later one may have replaced, while it is closed. Only one that is there, was read and is open was reopened."""
    if now is None:
        return "not_found", GONE, None
    if now.closed:
        return "already_done", None, now.done_id
    return ("changed", REOPENED, None) if now.unread is None else ("unreadable", now.unread, None)
