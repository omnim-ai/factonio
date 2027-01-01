"""Evidence links from admitted rounds and delivered Builds."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import NamedTuple

from ..ledger import Event, checks


def delivered(events: list[Event], by_id: dict[str, Event]) -> dict[str, str]:
    """Connect a delivered Card with the action, attempt and direct request that created it."""
    cards: dict[str, str] = {}
    for e in events:
        if e.type == "action.settled" and e.data["outcome"] == "done" and e.cause:
            result = e.data.get("result") or {}
            if isinstance(result, dict) and (card := result.get("build_card_id") or result.get("card_id")):
                cards[e.cause] = card
                action = by_id[e.cause]
                if action.data.get("kind") == "build_card" and action.cause:
                    cards[action.cause] = card
                    if action.data.get("direct") and (start := by_id[action.cause].cause):
                        cards[start] = card
    return cards


class TrailLinks(NamedTuple):
    rounds: Mapping[str, str] = MappingProxyType({})
    started_on: Mapping[str, str] = MappingProxyType({})
    asked: Mapping[str, str] = MappingProxyType({})


NO_LINKS = TrailLinks()


def round_links_on(workstreams: Sequence[str], histories: Mapping[str, list[Event]]) -> TrailLinks:
    rounds, started_on, asked = dict[str, str](), dict[str, str](), dict[str, str]()
    for name in workstreams:
        history = histories.get(name, [])
        receipts = {e.id: e for e in checks.runs(history)}
        by_id = {e.id: e for e in history}
        for event in history:
            data = event.data
            parent = by_id.get(event.cause or "")
            if event.type == "round.opened":
                rounds[data["round_id"]] = data.get("parent") or ""
            if not parent:
                continue
            if event.type == "action.requested" and data["kind"] == "review_cards" and parent.type == "round.opened":
                receipt = receipts.get(parent.data.get("mechanical_verify_decision_id") or "")
                if receipt and receipt.seq < parent.seq and receipt.data["unit"] == parent.data["unit"]:
                    started_on.update(dict.fromkeys(data["cards"], receipt.id))
            if event.type == "action.settled" and data["outcome"] == "done" and parent.data.get("kind") == "build_card":
                asked[data["result"]["build_card_id"]] = parent.at
    return TrailLinks(rounds, started_on, asked)
