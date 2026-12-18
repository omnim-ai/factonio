"""A Unit's rounds (Pure Core, zero I/O): each Build Card with the Verify Cards that verified it.

The one implementation of round grouping (desktop `computeUnitRounds`); `metrics` and the findings ledger both read it,
and the ledger reads `run_seen` for which recorded run of a Card a later Card saw.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Optional

from ..foundation.vocabulary import normalize_card_phase

Card = Mapping[str, Any]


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


def _round_index(card: Card, round_of: Mapping[str, int], builds: Sequence[Card]) -> int:
    linked = [round_of[str(p)] for p in card.get("parents") or () if str(p) in round_of]
    if linked:
        return max(linked)
    index = 0
    for j, build in enumerate(builds):
        if card_age_key(build) <= card_age_key(card):
            index = j
    return index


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
            rounds[_round_index(card, round_of, builds)].append(card)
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
    has a missing or tied end); else ``("unknown", None)`` (missing or tied timestamps)."""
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
    seen = [r for r in others if own is not None and (rid := _instant(r.get("id"))) is not None and rid < own]
    return "earlier", govern(seen) if len(seen) == 1 else None
