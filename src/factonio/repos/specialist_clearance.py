"""Thin shell: the specialist review one publication or landing is authorized on, held through its write.

A replacement of a reviewer is admitted under the board's `kanban_spawn_lock`. A gate reads the review long before it
writes, so the write itself runs under that same lock (`SpecialistClearance.held`), after the review is read again: a
required replacement is either admitted first and refuses the write, or waits until the write is done.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional

from ..config.config import kanban_spawn_lock
from ..foundation.store_kanban import BoardUnavailable, holds_spawn_lock, resolve_kanban_db_path
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.rounds import review_applies

Review = dict[str, Any]


def _evidence(review: Mapping[str, Any]) -> tuple[Any, ...]:
    """What a clearance stands on: the state, the round and its required attempts (`rounds.review_generation`, which
    no advisory replacement changes)."""
    return review["state"], (review.get("round") or {}).get("id"), review.get("generation"), review.get("others")


class SpecialistClearance:
    """``review``: the specialist review last read for one target (``None``: none was)."""

    def __init__(self) -> None:
        self.review: Optional[Review] = None
        self._read: Optional[Callable[[], Review]] = None

    def decide(self, read: Callable[[], Review]) -> Review:
        """The review to authorize on; ``read`` reads it again at the write."""
        self._read, self.review = read, read()
        return self.review

    @contextmanager
    def held(self) -> Iterator[Optional[str]]:
        """Hold off every replacement while the body writes; yields why the write must not start (``None``: it may).
        ``review`` is then the one read under the lock. Without a review that applies there is no reviewer to replace:
        nothing is locked or read. A caller that already holds the board's lock (`pause_gate.delivery_held`) keeps it; the
        body must not take it again."""
        if self._read is None or not review_applies(self.review):
            yield None
            return
        with ExitStack() as stack:
            try:
                board = resolve_kanban_db_path()
                if not holds_spawn_lock(board):
                    stack.enter_context(kanban_spawn_lock(board))
                refusal = self._recheck(self._read)
            except BoardUnavailable as exc:
                refusal = f"specialist reviews cannot be held still for this write: {exc}"
            yield refusal

    def _recheck(self, read: Callable[[], Review]) -> Optional[str]:
        before, now = self.review, read()
        self.review = now
        if now["state"] not in SPECIALIST_CLEAR_STATES:
            return f"the specialist review no longer clears this write: {now['reason']}"
        return changed_review(before, now)


def changed_review(before: Optional[Review], now: Review) -> Optional[str]:
    if before is None or _evidence(now) != _evidence(before):
        return "the required specialist evidence changed after this write was authorized; try again on the current one"
    return None
