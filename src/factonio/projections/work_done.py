"""The owner's review of every finished Workstream and what its confirmation may close (Pure Core).

`review` is the Finished group of `work.active_view`, whole and in its order. Each entry carries a pin: a digest of the row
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

from . import work

ENTRY_KEYS: tuple[str, ...] = ("workstream", "title", "repo", "pin")
WORKER_REASON = "Only the owner can mark work Done. Nothing can be confirmed from a worker."
PARTIAL_REASON = ("Some plans, pause states or names could not be read, so this list may be incomplete. Refresh Work before "
                  "marking anything Done.")
CONFLICT = "This is not a review Factonio served, or it is no longer valid. Nothing was written. Review the list again."
CARDS_CHANGED = "Its Cards changed since the review. Review it again."
GONE = "There is no such Workstream any more."


class Standing(NamedTuple):
    """One Workstream as Work shows it now."""

    row: Mapping[str, Any]
    group: Optional[str]
    pin: str
    closed: bool
    plan: str
    cards: str  # `work_facts.cards_digest`
    unread: Optional[str]  # what of it could not be read, in words


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()


def _unread(entry: work.Entry, paused: Optional[bool]) -> Optional[str]:
    facts = entry["facts"]
    for failed, what in ((paused is None, "Its pause state"), (facts["plan"] == "unreadable", "Its plan"),
                         (not facts["name_readable"], "Its name")):
        if failed:
            return f"{what} could not be read."
    return None


def standing(entry: work.Entry, paused: Optional[bool], now_ms: int) -> Standing:
    row, _ = work.history_row(entry, {entry["workstream"]: paused}, now_ms)
    return Standing(row, work.group_of(entry, paused, now_ms), _digest([entry["facts"]["reviewed"], row]), entry["closed"],
                    entry["facts"]["plan"], entry["facts"]["cards"], _unread(entry, paused))


def review(index: work.WorkIndex, paused: Mapping[str, Optional[bool]], now_ms: int, repo: Optional[work.RepoFilter],
           is_worker: bool) -> tuple[list[dict[str, Any]], Optional[str]]:
    """``(entries, why nothing here can be confirmed)`` of the Finished group under ``repo``."""
    view = work.active_view(index, paused, now_ms, repo)
    by_name = {e["workstream"]: e for e in index.workstreams}
    [rows] = [g["rows"] for g in view["groups"] if g["kind"] == "finished"]
    shown = [standing(by_name[r["workstream"]], paused.get(r["workstream"]), now_ms) for r in rows]
    entries = [{"workstream": s.row["workstream"], "title": s.row["title"], "repo": s.row["repo"], "pin": s.pin} for s in shown]
    if is_worker:
        return entries, WORKER_REASON
    if view["partial"] or any(s.unread is not None for s in shown):
        return entries, PARTIAL_REASON
    where = "" if repo is None else " in this Repository"
    return entries, None if entries else f"No finished Workstream{where} waits to be marked Done."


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
    return f"work-done-{_digest([given, workstream])}"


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
