"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it
(the Retry count binds its evidence to the same Builds, `BuildRounds`),
and the ledger reads which recorded run of a Card a later Card saw: `stamped_run_seen` from the source run and head the
later Card's header recorded when its prior findings were read (`prior_sources_stamp`), else (a Card created before
that stamp) `run_seen` from the board's run ids and timestamps.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.vocabulary import normalize_card_phase

Card = Mapping[str, Any]
PRIOR_SOURCES_LABEL = "- Prior finding sources:"
_SOURCE_RE = re.compile(r"`([td]_[A-Za-z0-9_]+#[1-9][0-9]*)`=(?:`([0-9]+)`|none)@(?:`([0-9a-f]+)`|none)")


def _num_or_zero(value: Any) -> float:
    return float(value) if type(value) in (int, float) and value == value else 0.0


def card_age_key(card: Card) -> tuple[float, float]:
    """Kanban creation order: ``created_at``, then the board's insertion order (``seq``, the ``tasks`` rowid every
    Factonio board read selects) for a same-second tie; a card without ``seq`` sorts after those with one."""
    seq = card.get("seq")
    return (_num_or_zero(card.get("created_at")), float(seq) if type(seq) is int else math.inf)


def board_order(cards: Sequence[Card]) -> list[dict[str, Any]]:
    """``cards`` oldest first, each re-stamped ``seq`` with its position: by `card_age_key` when every card carries
    its rowid, else by ``created_at`` keeping the input (board read) order for ties. The one Card-age ordering."""
    exact = all(type(c.get("seq")) is int for c in cards)
    ordered = sorted(enumerate(cards), key=lambda p: (card_age_key(p[1]) if exact
                                                       else (_num_or_zero(p[1].get("created_at")), p[0])))
    return [{**card, "seq": position} for position, (_, card) in enumerate(ordered)]


def _chrono_key(card: Card) -> tuple[float, float, str]:
    return (*card_age_key(card), str(card.get("id")))


def _is_build(card: Card) -> bool:
    try:
        return normalize_card_phase(card.get("phase")) == "build"
    except ValueError:
        return False


def round_owner(card: Card, round_of: Mapping[str, int], builds: Sequence[Card]) -> Optional[int]:
    """The index in ``builds`` (oldest first, ``round_of`` by id) of the Build a card belongs to: its newest linked
    parent, else the newest Build created before it (``None``: it precedes every Build)."""
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    return newest_before(card, builds)


def newest_before(card: Card, ordered: Sequence[Card]) -> Optional[int]:
    """The index of the newest of ``ordered`` (in `card_age_key` order) created no later than ``card``, else ``None``."""
    index = bisect_right(ordered, card_age_key(card), key=card_age_key) - 1
    return index if index >= 0 else None


Marks = set[Optional[str]]  # what evidence records: ``reject``, ``unknown`` (unreadable or unproven), ``None``: neither
Slot = tuple[Optional[str], int]  # (Unit slug, ``None``: the implicit Unit; index of one of its Builds)


class BuildRounds:
    """The Build rounds of one Workstream, every Unit's: each piece of recorded evidence marks at most one of them.
    ``builds``: ``(Unit slug, Build Card)``, oldest first."""

    def __init__(self, builds: Iterable[tuple[Optional[str], Card]]) -> None:
        self.builds: dict[Optional[str], list[Card]] = {}
        self.slots: dict[str, Slot] = {}
        for slug, card in builds:
            mine = self.builds.setdefault(slug, [])
            self.slots[str(card["id"])] = (slug, len(mine))
            mine.append(card)
        self.marks: dict[Slot, Marks] = {slot: set() for slot in self.slots.values()}
        self.first = [mine[0] for mine in self.builds.values()]  # each Unit's first Build, oldest first
        self.unknown: set[Optional[str]] = set()  # Units with evidence nothing can place
        self.loose: list[Card] = []  # evidence that may be any Unit's, by its time

    def named(self, ids: Iterable[Any], stamp: Optional[str]) -> list[Slot]:
        """The newest Build each Unit has among ``ids`` (only ``stamp``'s when the evidence carries one)."""
        found = [self.slots[str(i)] for i in ids if str(i) in self.slots]
        return [*{slug: (slug, i) for slug, i in sorted(found, key=lambda s: s[1]) if stamp in (None, slug)}.values()]

    def before(self, at: Card, slugs: Iterable[Optional[str]]) -> list[Slot]:
        """The newest Build of each of these Units created before ``at``."""
        found = [(slug, newest_before(at, self.builds.get(slug, ()))) for slug in slugs]
        return [(slug, i) for slug, i in found if i is not None]

    def mark(self, slots: Sequence[Slot], marks: Marks) -> None:
        """Mark the one Build the evidence belongs to; evidence that may be any of several proves none of them."""
        for slot in slots:
            self.marks[slot] |= marks if len(slots) == 1 else {"unknown"} if marks - {None} else set()

    def settle(self) -> None:
        """Evidence that may be any Unit's proves nothing about the Build each of them had at its time."""
        loose = sorted(self.loose, key=card_age_key)
        for slug, builds in self.builds.items() if loose else ():
            after = [newest_before(build, loose) for build in builds]
            for i, (at, end) in enumerate(zip(after, [*after[1:], len(loose) - 1], strict=True)):
                if at != end:
                    self.marks[slug, i].add("unknown")

    def charges(self, slug: Optional[str]) -> tuple[Optional[list[str]], bool]:
        """``(ids of the Builds right after a rejected one or None when unknown, is the newest Build rejected)``."""
        builds = self.builds[slug]
        marks = [self.marks[slug, i] for i in range(len(builds))]
        if slug in self.unknown or any("unknown" in m and "reject" not in m for m in marks):
            return None, False
        return [str(b["id"]) for b, m in zip(builds[1:], marks, strict=False) if "reject" in m], "reject" in marks[-1]


def unit_rounds(cards: Sequence[Card]) -> list[list[Card]]:
    """A unit's rounds oldest first (desktop `computeUnitRounds`): each Build card then the verify cards linked to
    it (else created after it), in `card_age_key` order; a unit without a Build is one round of all its cards."""
    ordered = sorted(cards, key=_chrono_key)
    builds = [c for c in ordered if _is_build(c)]
    if not builds:
        return [ordered] if ordered else []
    round_of = {str(c.get("id")): i for i, c in enumerate(builds)}
    rounds: list[list[Card]] = [[b] for b in builds]
    for card in ordered:
        if not _is_build(card):
            rounds[round_owner(card, round_of, builds) or 0].append(card)
    return rounds


def _instant(value: Any) -> Any:
    """A board run id or timestamp (an int or finite float); anything else is unknown (``None``)."""
    return value if type(value) is int or (type(value) is float and math.isfinite(value)) else None


def run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]], reader: Mapping[str, Any],
             govern: Callable[[Sequence[Mapping[str, Any]]], Optional[Mapping[str, Any]]]
             ) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card ``reader`` (its ``created_at`` and its own run's ``id``) read when it
    was created, from the board's run ids and timestamps alone: ``("bound", None)``, the ``selected`` run (in force
    now), when there is no ``other`` run or ``selected`` ended before ``reader`` was created; ``("earlier", run)``
    when ``reader``'s run started first or ``reader`` was created before ``selected`` ended, with the run ``govern``
    (the Card's live run selection) picks from the ``others`` that ended before ``reader`` was created (without their
    timestamps: the only one that started before ``reader``'s run; ``None``: unknown, also when any of ``others``
    has a missing or tied end, or without timestamps no usable id); else ``("unknown", None)`` (missing or tied
    timestamps). A Card stamped at its read never gets here (`stamped_run_seen`)."""
    if not others:
        return "bound", None
    made, own, sel = _instant(reader.get("created_at")), _instant(reader.get("id")), _instant(selected.get("id"))
    if own is None or sel is None or own >= sel:
        end = _instant(selected.get("ended_at"))
        if made is None or end is None or end == made:
            return "unknown", None
        if end < made:
            return "bound", None
    ends = [_instant(r.get("ended_at")) for r in others]
    if made is not None and any(at is not None for at in ends):
        seen = [r for r, at in zip(others, ends, strict=True) if at is not None and at < made]
        return "earlier", None if not seen or any(at is None or at == made for at in ends) else govern(seen)
    if any(_instant(r.get("id")) is None for r in others):  # a run that cannot be ordered: which one is unknown
        return "earlier", None
    seen = [r for r in others if own is not None and r["id"] < own]
    return "earlier", govern(seen) if len(seen) == 1 else None


def prior_sources_stamp(sources: Mapping[str, tuple[Any, Any]]) -> str:
    """The Card header line binding each prior finding id it lists to ``(run id, head)`` of the source run its text
    was read from, in the same read (``none``: a run id that is not digits, a head that is not lowercase hex; a head
    binds only when it equals that run's validated full head, `stamped_run_seen`)."""
    def token(value: Any, pattern: str) -> str:
        return f"`{value}`" if isinstance(value, str) and re.fullmatch(pattern, value) else "none"
    tokens = " ".join(f"`{fid}`={token(run, '[0-9]+')}@{token(head, '[0-9a-f]+')}"
                      for fid, (run, head) in sources.items())
    return f"{PRIOR_SOURCES_LABEL} {tokens or 'none'}\n"


def parse_prior_sources(header: str) -> Optional[dict[str, tuple[Optional[str], Optional[str]]]]:
    """``{id: (run id, head)}`` from the one `PRIOR_SOURCES_LABEL` line of a Card ``header`` (``{}`` for ``none``);
    ``None`` without one (a Card created before it). A repeated or malformed line or id raises ``ValueError``."""
    lines = [line.strip() for line in header.splitlines() if line.strip().startswith(PRIOR_SOURCES_LABEL)]
    if not lines:
        return None
    rest = lines[0][len(PRIOR_SOURCES_LABEL):].strip()
    found = list(_SOURCE_RE.finditer(rest))
    if len(lines) > 1 or len({m[1] for m in found}) != len(found) \
            or (rest != "none" and (not found or " ".join(m[0] for m in found) != rest)):
        raise ValueError("the Card's Prior finding sources stamp is malformed")
    return {m[1]: (m[2], m[3]) for m in found}


def stamped_run_seen(selected: Mapping[str, Any], others: Sequence[Mapping[str, Any]],
                     stamped: Optional[tuple[Optional[str], Optional[str]]],
                     head_of: Callable[[Mapping[str, Any]], Optional[str]]) -> tuple[str, Optional[Mapping[str, Any]]]:
    """Which recorded run of a Card a later Card read, by the ``(run id, head)`` its header ``stamped`` for the finding:
    ``("bound", None)`` when that names ``selected`` at its head (`head_of`), ``("earlier", run)`` one of ``others`` at
    its head, else ``("unknown", None)`` (no, malformed or mismatched stamp: never the timestamps' guess)."""
    run_id, head = stamped or (None, None)
    for relation, run in (("bound", selected), *(("earlier", r) for r in others)):
        if run_id is not None and str(run.get("id")) == run_id and head_of(run) == head:
            return relation, None if relation == "bound" else run
    return "unknown", None
