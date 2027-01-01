"""Project recorded Unit dependencies. A queued Unit's wait is independently proven by its Cards, never a plan edge."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..foundation.validators import UNIT_SLUG_RE
from ..foundation.vocabulary import contains_holdout_reference
from ..metrics.workstream_summary.core import norm_phase
from ..verification.rounds import card_age_key

Card = Mapping[str, Any]

UPSTREAM_ONE = "Waiting for this Unit to finish its Build:"
UPSTREAM_MANY = "Waiting for these Units to finish their Build:"
VERIFY_NOT_STARTED = "Its Build passed. Verify hasn't started yet."
UNKNOWN = "We don't know why this Unit is queued."
_VERIFY_PHASES = frozenset({"verify-code", "verify-behavior"})


def _build_slugs(units: Sequence[Sequence[Card]]) -> Optional[tuple[dict[str, int], bool]]:
    """``(slug -> unit index, any unstamped Build)`` over the Units' Build Cards; ``None`` when a Unit's Builds
    carry two slugs or two Units share one."""
    owner: dict[str, int] = {}
    unstamped = False
    for i, cards in enumerate(units):
        slugs: set[str] = set()
        for card in (c for c in cards if norm_phase(c) == "build"):
            raw = card.get("unit")
            if not isinstance(raw, str) or not UNIT_SLUG_RE.fullmatch(raw) or contains_holdout_reference(raw):
                unstamped = True
            else:
                slugs.add(raw)
        if len(slugs) > 1 or slugs & owner.keys():
            return None
        owner.update(dict.fromkeys(slugs, i))
    return owner, unstamped


def dependency_plan(nodes: Any, keys: Sequence[str], titles: Sequence[str],
                    units: Sequence[Sequence[Card]]) -> Optional[dict[str, Any]]:
    """Number the submitted Units in declaration order. Match only unambiguous Build slugs."""
    if not isinstance(nodes, list) or not nodes or len(set(keys)) != len(keys):
        return None
    slugs = _build_slugs(units)
    if slugs is None:
        return None
    owner, unstamped = slugs
    numbers = {n["id"]: i for i, n in enumerate(nodes, 1)}
    if unstamped and numbers.keys() - owner.keys():
        return None
    served = []
    for node in nodes:
        slug = node["id"]
        served.append({"number": numbers[slug], "title": titles[owner[slug]] if slug in owner else _sentence(slug),
                       "unit_key": keys[owner[slug]] if slug in owner else None,
                       "depends_on": sorted(numbers[p] for p in node["depends_on"])})
    matched = {owner[slug] for slug in numbers if slug in owner}
    return {"nodes": served, "outside_unit_keys": [k for i, k in enumerate(keys) if i not in matched]}


def planned_entries(plan: Optional[Mapping[str, Any]], nodes: Any) -> list[dict[str, Any]]:
    """``{number, slug, title}`` of each node of a served ``plan`` that no Unit started, in plan order."""
    waiting = [n for n in plan["nodes"] if n["unit_key"] is None] if plan is not None else []
    return [{"number": n["number"], "slug": nodes[n["number"] - 1]["id"], "title": n["title"]} for n in waiting]


def _sentence(slug: str) -> str:
    text = slug.replace("-", " ")
    return text[:1].upper() + text[1:]


def in_served_order(detail: Mapping[str, Any], units: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{units, dependency_plan}`` of ``detail`` with every Unit-key list re-listed in the final served order of
    ``units`` (the caller re-sorts the Units after `attach`, e.g. by activity): each ``queue_reason.on`` and the
    plan's ``outside_unit_keys``. A ``None`` reason or plan stays ``None``; no plan field stays absent."""
    order = {u["key"]: i for i, u in enumerate(units)}

    def ordered(keys: Sequence[str]) -> list[str]:
        return sorted(keys, key=order.__getitem__)

    served = [{**u, "queue_reason": {**r, "on": ordered(r["on"])}} if (r := u.get("queue_reason")) else u
              for u in units]
    if "dependency_plan" not in detail:
        return {"units": served}
    plan = detail["dependency_plan"]
    return {"units": served, "dependency_plan": None if plan is None
            else {**plan, "outside_unit_keys": ordered(plan["outside_unit_keys"])}}


def _latest(cards: Sequence[Card]) -> Optional[Card]:
    """The latest of ``cards`` (`card_age_key`, the unit_rounds order): the one Card at the newest ``created_at``,
    else the highest ``seq`` among the Cards tied there when every one of them carries ``seq``; ``None`` when a tie
    leaves the insertion order unproven."""
    if not cards:
        return None
    newest = max(card_age_key(c)[0] for c in cards)
    tied = [c for c in cards if card_age_key(c)[0] == newest]
    if len(tied) == 1:
        return tied[0]
    seqs = [c.get("seq") for c in tied]
    if not all(type(s) is int for s in seqs) or len(set(seqs)) != len(seqs):
        return None
    return max(tied, key=card_age_key)


def _passed_build(newest: Sequence[Card]) -> Optional[Card]:
    """The newest round's Build when it is ``done`` and the round has no Verify Card."""
    build = newest[0] if newest and norm_phase(newest[0]) == "build" else None
    passed = build is not None and build.get("status") == "done" and not any(norm_phase(c) in _VERIFY_PHASES
                                                                              for c in newest)
    return build if passed else None


def _reason(index: int, rounds: Sequence[Sequence[Card]], owner: Mapping[str, int], by_id: Mapping[str, Card],
            keys: Sequence[str]) -> dict[str, Any]:
    """The first proven wait of the Queued Unit ``index`` (`queue_reasons`)."""
    newest = rounds[-1] if rounds else ()
    current = _latest(newest)
    raw = current.get("wait_parents", current.get("parents")) if current is not None and current.get("status") == "todo" else None
    waits = sorted({owner[p] for p in map(str, raw if isinstance(raw, list) else ())
                    if owner.get(p, index) != index and by_id[p].get("status") != "done"})
    if waits:
        return {"kind": "upstream_unit", "sentence": UPSTREAM_ONE if len(waits) == 1 else UPSTREAM_MANY,
                "on": [keys[i] for i in waits]}
    if _passed_build(newest) is not None:
        return {"kind": "verify_not_started", "sentence": VERIFY_NOT_STARTED, "on": []}
    return {"kind": "unknown", "sentence": UNKNOWN, "on": []}


def queue_reasons(keys: Sequence[str], badges: Sequence[str], units: Sequence[Sequence[Card]],
                  rounds: Sequence[Sequence[Sequence[Card]]]) -> list[Optional[dict[str, Any]]]:
    """``{kind, sentence, on}`` of each served Unit whose badge is ``Queued`` (else ``None``), first proven case:
    ``upstream_unit`` (the newest round's latest Card is Kanban ``todo`` with direct parents not ``done`` in other
    Units: ``on`` their keys once each, in served order), ``verify_not_started`` (the newest round's Build is
    ``done`` and has no Verify Card), else ``unknown``. Missing, same-Unit and framing parents never prove a wait."""
    owner = {str(c.get("id")): i for i, cards in enumerate(units) for c in cards}
    by_id = {str(c.get("id")): c for cards in units for c in cards}
    return [_reason(i, rounds[i], owner, by_id, keys) if badge == "Queued" else None
            for i, badge in enumerate(badges)]


def _change(card: Card) -> tuple[Optional[str], Any]:
    """``(lowercase repository, Change number)`` a Card served its work on; ``(None, None)`` when none is."""
    target = card.get("pr") or card.get("local_target") or {}
    repo = target.get("repo")
    return repo.strip().lower() if isinstance(repo, str) else None, target.get("number")


def stack_waits(detail: Mapping[str, Any], units: Sequence[Sequence[Card]], rounds: Sequence[Sequence[Sequence[Card]]],
                stacks: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """``{served key: candidate}`` of each Unit of ``detail`` (`attach`) whose reason is ``verify_not_started`` and
    whose newest round's own Build (never an earlier one) has a stack parent candidate in ``stacks``
    (`stack_parent.evidence`) that is another Change of the Repository the Build served. An ``upstream_unit`` wait
    always wins. The candidates are clock-free: `stack_parent.at` decides per read which still hold."""
    out: dict[str, Mapping[str, Any]] = {}
    for unit, cards, mine in zip(detail["units"], units, rounds, strict=True):
        if not stacks or (unit["queue_reason"] or {}).get("kind") != "verify_not_started":
            continue
        build = _passed_build(mine[-1])
        found = stacks.get(str(build.get("id"))) if build is not None else None
        if build is None or found is None:
            continue
        names = {found["repo"].lower(), found["slug"].lower()}
        if _change(build)[0] in {None, *names} and not any(
                repo in names and number == found["number"] for repo, number in map(_change, cards)):
            out[unit["key"]] = found
    return out


def attach(detail: Mapping[str, Any], nodes: Any, units: Sequence[Sequence[Card]],
           rounds: Sequence[Sequence[Sequence[Card]]]) -> dict[str, Any]:
    """The workstream ``detail`` with its ``dependency_plan`` and each served unit's ``queue_reason`` (``units``: each
    served unit's cards, ``rounds``: its `unit_rounds`), both decided from this one snapshot; the reasons never read
    the plan."""
    served = detail["units"]
    keys, titles = [u["key"] for u in served], [u["title"] for u in served]
    reasons = queue_reasons(keys, [u["badge"] for u in served], units, rounds)
    return {**detail, "units": [{**u, "queue_reason": r} for u, r in zip(served, reasons, strict=True)],
            "dependency_plan": dependency_plan(nodes, keys, titles, units)}
