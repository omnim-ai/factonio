"""A `/v2` workstream's Unit dependency plan and its Queued Units' reasons (Pure Core, zero I/O).

The plan is the intent the Workstream `spec.md` ``## Task DAG`` declares, matched to served Units only through the
trusted Build header ``- Unit:`` slug (`metrics.cards` ``unit``): any doubt serves no plan (``None``), never a partial
one. Every non-blank line of the section must be a node, so no entry is ever dropped; a Define ``planned_units``
count is never read. A Queued Unit's reason is the first wait one snapshot proves, independent of the plan: a plan
edge is never the cause of a wait. `stack_waits` names the Units whose passed Build may wait on a stack parent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.validators import MAX_PLAN_UNITS, UNIT_SLUG_RE, is_acyclic
from ..foundation.vocabulary import contains_holdout_reference
from ..metrics.workstream_summary.core import norm_phase
from ..verification.rounds import card_age_key

Card = Mapping[str, Any]

UPSTREAM_ONE = "Waiting for this Unit to finish its Build:"
UPSTREAM_MANY = "Waiting for these Units to finish their Build:"
VERIFY_NOT_STARTED = "Its Build passed. Verify hasn't started yet."
UNKNOWN = "We don't know why this Unit is queued."
MAX_NODES = MAX_PLAN_UNITS  # a larger Task DAG serves no plan (never a clipped prefix)

_FENCE_RE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")  # a backtick later in the line makes it inline code
_HEADING_RE = re.compile(r" {0,3}(#{1,6})(?:[ \t]|$)")
_DAG_HEADING_RE = re.compile(r" {0,3}##[ \t]+Task DAG\b")
# Any heading that names a Task DAG, at any level: a plan `parse_task_dag` rejects is still a plan.
_ANY_DAG_HEADING_RE = re.compile(r" {0,3}#{1,6}[ \t].*\btask[ \t]+dag\b", re.IGNORECASE)
_ITEM_RE = re.compile(r"([ \t]*)(?:([1-9][0-9]{0,5})\.|[-*+])[ \t]+`([^`]*)`:(.*)")
_CLAUSE_RE = re.compile(r"(.*?)\(depends on:([^()]*)\)[ \t]*", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,5}")
_VERIFY_PHASES = frozenset({"verify-code", "verify-behavior"})


class _Item(NamedTuple):
    number: Optional[int]  # the explicit ``N.`` number; ``None`` for a bullet (its one-based position)
    slug: str
    title: str
    refs: tuple[tuple[bool, str], ...]  # ``(backticked, token)`` of each ``depends on`` reference


def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _fence_after(fence: Optional[str], line: str) -> Optional[str]:
    """The code fence open after ``line`` when ``fence`` (its opening marker, else ``None``) was open before it."""
    if fence is None:
        opener = _FENCE_RE.match(line)
        return opener.group(1) if opener is not None else None
    return None if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line) else fence


def names_task_dag(text: str) -> bool:
    """Whether any heading of ``text`` names a Task DAG, usable or not. One inside fenced code is an example; a fence
    that never closes proves no example, so a heading after it still counts."""
    fence: Optional[str] = None
    fenced = False
    for line in _lines(text):
        if _ANY_DAG_HEADING_RE.match(line):
            if fence is None:
                return True
            fenced = True
        fence = _fence_after(fence, line)
        fenced = fenced and fence is not None
    return fenced


def _section(text: str) -> Optional[list[str]]:
    """The lines of the one level-two ``Task DAG`` section (to the next column-zero level-one / two heading or EOF),
    else ``None``. Fenced code outside the section is skipped, so a fenced example heading never starts it; inside it
    a fence line or an indented heading is kept as a line like any other, so `_items` rejects the plan (an indented
    heading may belong to the list above it, so ending the section there could drop entries)."""
    sections: list[list[str]] = []
    current: Optional[list[str]] = None
    fence: Optional[str] = None
    for line in _lines(text):
        if fence is not None:
            fence = _fence_after(fence, line)
        elif (heading := _HEADING_RE.match(line)) is not None and len(heading.group(1)) <= 2 \
                and (current is None or line[:1] == "#"):
            current = [] if _DAG_HEADING_RE.match(line) else None
            sections += [current] if current is not None else []
        elif current is not None:
            current.append(line)
        else:
            fence = _fence_after(None, line)
    return sections[0] if len(sections) == 1 else None


def _slug(raw: str) -> Optional[str]:
    return raw if UNIT_SLUG_RE.fullmatch(raw) and not contains_holdout_reference(raw) else None


def _refs(raw: str) -> Optional[tuple[tuple[bool, str], ...]]:
    """``(backticked, token)`` per comma-separated reference (a plan number or a slug); ``()`` for ``none``."""
    if raw.strip().lower() == "none":
        return ()
    out = []
    for token in (t.strip() for t in raw.split(",")):
        quoted = len(token) > 2 and token[0] == token[-1] == "`"
        name = token[1:-1] if quoted else token
        if _slug(name) is None and (quoted or not _NUMBER_RE.fullmatch(name)):
            return None
        out.append((quoted, name))
    return tuple(out)


def _item(match: re.Match[str]) -> Optional[_Item]:
    slug, rest = _slug(match.group(3)), match.group(4)
    clause = _CLAUSE_RE.fullmatch(rest) if rest.lower().count("(depends on:") == 1 else None
    refs = _refs(clause.group(2)) if clause is not None and clause.group(1).strip() else None
    if slug is None or refs is None or clause is None:
        return None
    return _Item(int(match.group(2)) if match.group(2) else None, slug, clause.group(1).strip(), refs)


def _items(lines: Sequence[str]) -> Optional[list[_Item]]:
    """The section's entries: every non-blank line must be a valid entry at the first entry's indentation; any other
    line (prose at any indentation, a sub-bullet, an unmarked, malformed or mis-indented entry) rejects the list."""
    indent: Optional[int] = None
    items: list[_Item] = []
    for line in filter(str.strip, lines):
        match = _ITEM_RE.fullmatch(line)
        width = len(match.group(1).expandtabs(4)) if match is not None else None
        item = _item(match) if match is not None and indent in (None, width) else None
        if item is None:
            return None
        indent = width
        items.append(item)
    return items


def _parents(items: Sequence[_Item], numbers: Sequence[int]) -> Optional[list[list[int]]]:
    """Each item's direct parents (item indices, declaration order, once each); ``None`` on a dangling, ambiguous or
    self reference."""
    by_number = {n: i for i, n in enumerate(numbers)}
    by_slug = {item.slug: i for i, item in enumerate(items)}
    out: list[list[int]] = []
    for i, item in enumerate(items):
        mine: list[int] = []
        for quoted, token in item.refs:
            hits = {by_slug.get(token)} if quoted else {by_slug.get(token), by_number.get(int(token))
                                                        if _NUMBER_RE.fullmatch(token) else None}
            hits.discard(None)
            if len(hits) != 1 or i in hits:
                return None
            mine += [j for j in hits if j is not None and j not in mine]
        out.append(mine)
    return out


def parse_task_dag(text: Any) -> Optional[list[tuple[int, str, list[int]]]]:
    nodes = text if isinstance(text, list) else plan_units(text)
    if not nodes:
        return None
    numbers = {n["id"]: n["number"] for n in nodes}
    return [(n["number"], n["id"], [numbers[p] for p in n["depends_on"]]) for n in nodes]


def plan_units(text: Any) -> Optional[list[dict[str, Any]]]:
    """The number, slug, title and direct parents of each Task DAG node in specification order, else ``None``: no
    usable section, a non-blank line that is not a node (`_items`), an unparsable reference, numbers mixed with
    bullets, duplicate numbering, a duplicate slug, a dangling, ambiguous or self reference, a cycle or more than
    `MAX_NODES` nodes. Numbered items keep their explicit number, bullets (``-``, ``*`` or ``+``, mixed freely)
    their one-based position; references name a number or a (backticked) slug."""
    lines = _section(text) if isinstance(text, str) and "\0" not in text else None
    items = _items(lines) if lines is not None else None
    if not items or len(items) > MAX_NODES or len({item.number is None for item in items}) != 1:
        return None
    numbers = [item.number or i for i, item in enumerate(items, 1)]
    if len(set(numbers)) != len(items) or len({item.slug for item in items}) != len(items):
        return None
    parents = _parents(items, numbers)
    if parents is None or not is_acyclic(dict(enumerate(parents))):
        return None
    return [{"number": numbers[i], "id": item.slug, "title": item.title,
             "depends_on": [items[j].slug for j in parents[i]]} for i, item in enumerate(items)]


def _build_slugs(units: Sequence[Sequence[Card]]) -> Optional[tuple[dict[str, int], bool]]:
    """``(slug -> unit index, any unstamped Build)`` over the Units' Build Cards; ``None`` when a Unit's Builds
    carry two slugs or two Units share one."""
    owner: dict[str, int] = {}
    unstamped = False
    for i, cards in enumerate(units):
        slugs: set[str] = set()
        for card in (c for c in cards if norm_phase(c) == "build"):
            raw = card.get("unit")
            slug = _slug(raw) if isinstance(raw, str) else None
            if slug is None:
                unstamped = True
            else:
                slugs.add(slug)
        if len(slugs) > 1 or slugs & owner.keys():
            return None
        owner.update(dict.fromkeys(slugs, i))
    return owner, unstamped


def dependency_plan(spec_text: Any, keys: Sequence[str], titles: Sequence[str],
                    units: Sequence[Sequence[Card]]) -> Optional[dict[str, Any]]:
    """``{nodes, outside_unit_keys}`` of the served Units (``keys`` / ``titles`` as served, ``units`` their cards):
    a node matched by its Build slug carries that Unit's key and title, an unmatched one ``unit_key: None`` and its
    slug in sentence case; every other Unit is outside the plan, in served order. ``None`` when `parse_task_dag`
    is, the served keys are not distinct, `_build_slugs` is ambiguous, or a node is unmatched while an unstamped
    Build exists. It never reads a Define ``planned_units`` count."""
    nodes = parse_task_dag(spec_text)
    slugs = _build_slugs(units) if nodes is not None and len(set(keys)) == len(keys) else None
    if nodes is None or slugs is None:
        return None
    owner, unstamped = slugs
    if unstamped and any(slug not in owner for _, slug, _ in nodes):
        return None
    served = [{"number": number, "title": titles[owner[slug]] if slug in owner else _sentence(slug),
               "unit_key": keys[owner[slug]] if slug in owner else None, "depends_on": parents}
              for number, slug, parents in nodes]
    matched = {owner[slug] for _, slug, _ in nodes if slug in owner}
    return {"nodes": served, "outside_unit_keys": [k for i, k in enumerate(keys) if i not in matched]}


def planned_entries(plan: Optional[Mapping[str, Any]], spec_text: Any) -> list[dict[str, Any]]:
    """``{number, slug, title}`` of each node of a served ``plan`` that no Unit started, in plan order."""
    waiting = [n for n in plan["nodes"] if n["unit_key"] is None] if plan is not None else []
    slugs = {number: slug for number, slug, _ in parse_task_dag(spec_text) or ()} if waiting else {}
    return [{"number": n["number"], "slug": slugs[n["number"]], "title": n["title"]} for n in waiting if n["number"] in slugs]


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
    raw = current.get("parents") if current is not None and current.get("status") == "todo" else None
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


def attach(detail: Mapping[str, Any], spec_text: Any, units: Sequence[Sequence[Card]],
           rounds: Sequence[Sequence[Sequence[Card]]]) -> dict[str, Any]:
    """The workstream ``detail`` with its ``dependency_plan`` and each served unit's ``queue_reason`` (``units``: each
    served unit's cards, ``rounds``: its `unit_rounds`), both decided from this one snapshot; the reasons never read
    the plan."""
    served = detail["units"]
    keys, titles = [u["key"] for u in served], [u["title"] for u in served]
    reasons = queue_reasons(keys, [u["badge"] for u in served], units, rounds)
    return {**detail, "units": [{**u, "queue_reason": r} for u, r in zip(served, reasons, strict=True)],
            "dependency_plan": dependency_plan(spec_text, keys, titles, units)}
