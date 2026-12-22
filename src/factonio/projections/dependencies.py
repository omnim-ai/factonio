"""A `/v2` workstream's Unit dependency plan and its Queued Units' reasons (Pure Core, zero I/O).

The plan is the intent the Workstream `spec.md` ``## Task DAG`` declares, matched to served Units only through the
trusted Build header ``- Unit:`` slug (`metrics.cards` ``unit``): any doubt serves no plan (``None``), never a partial
one. Every non-blank line of the section must be a node, so no entry is ever dropped; a Define ``planned_units``
count is never read. A Queued Unit's reason is the first wait one snapshot proves, independent of the plan: a plan
edge is never the cause of a wait.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, NamedTuple, Optional

from ..foundation.validators import UNIT_SLUG_RE
from ..foundation.vocabulary import contains_holdout_reference, format_change_ref
from ..metrics.workstream_summary import norm_phase
from ..trail import is_gate_snapshot_due
from ..verification.rounds import card_age_key

Card = Mapping[str, Any]

UPSTREAM_ONE = "Waiting for this Unit to finish its Build:"
UPSTREAM_MANY = "Waiting for these Units to finish their Build:"
VERIFY_NOT_STARTED = "Its Build passed. Verify hasn't started yet."
STACK_PARENT = "Its Build passed. It's stacked on {ref}, which hasn't landed yet."
UNKNOWN = "We don't know why this Unit is queued."
MAX_NODES = 200  # a larger Task DAG serves no plan (never a clipped prefix)

_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r" {0,3}(#{1,6})(?:[ \t]|$)")
_DAG_HEADING_RE = re.compile(r" {0,3}##[ \t]+Task DAG\b")
_ITEM_RE = re.compile(r"([ \t]*)(?:([1-9][0-9]{0,5})\.|[-*+])[ \t]+`([^`]*)`:(.*)")
_CLAUSE_RE = re.compile(r"(.*?)\(depends on:([^()]*)\)[ \t]*", re.IGNORECASE)
_NUMBER_RE = re.compile(r"[1-9][0-9]{0,5}")
_VERIFY_PHASES = frozenset({"verify-code", "verify-behavior"})


class _Item(NamedTuple):
    number: Optional[int]  # the explicit ``N.`` number; ``None`` for a bullet (its one-based position)
    slug: str
    refs: tuple[tuple[bool, str], ...]  # ``(backticked, token)`` of each ``depends on`` reference


def _section(text: str) -> Optional[list[str]]:
    """The lines of the one level-two ``Task DAG`` section (to the next column-zero level-one / two heading or EOF),
    else ``None``. Fenced code outside the section is skipped, so a fenced example heading never starts it; inside it
    a fence line or an indented heading is kept as a line like any other, so `_items` rejects the plan (an indented
    heading may belong to the list above it, so ending the section there could drop entries)."""
    sections: list[list[str]] = []
    current: Optional[list[str]] = None
    fence: Optional[str] = None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if fence is not None:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = None
        elif (heading := _HEADING_RE.match(line)) is not None and len(heading.group(1)) <= 2 \
                and (current is None or line[:1] == "#"):
            current = [] if _DAG_HEADING_RE.match(line) else None
            sections += [current] if current is not None else []
        elif current is not None:
            current.append(line)
        elif (opener := _FENCE_RE.match(line)) is not None:
            fence = opener.group(1)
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
    if slug is None or refs is None:
        return None
    return _Item(int(match.group(2)) if match.group(2) else None, slug, refs)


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


def _acyclic(parents: Sequence[Sequence[int]]) -> bool:
    remaining = {i: set(p) for i, p in enumerate(parents)}
    while remaining:
        ready = [i for i, p in remaining.items() if not p & remaining.keys()]
        if not ready:
            return False
        for i in ready:
            del remaining[i]
    return True


def parse_task_dag(text: Any) -> Optional[list[tuple[int, str, list[int]]]]:
    """``(number, slug, direct parent numbers)`` of each Task DAG node in specification order, else ``None``: no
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
    if parents is None or not _acyclic(parents):
        return None
    return [(numbers[i], item.slug, [numbers[j] for j in parents[i]]) for i, item in enumerate(items)]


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
    build = newest[0] if newest and norm_phase(newest[0]) == "build" else None
    if build is not None and build.get("status") == "done" and not any(norm_phase(c) in _VERIFY_PHASES
                                                                         for c in newest):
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


Key = tuple[str, Any]  # a Change's lowercase ``(repo or slug, number)``
GateKey = tuple[Any, ...]
ChangeId = tuple[str, str, str, int]  # `change_identity`


def _owners(unit_rows: Sequence[Mapping[str, Any]]) -> dict[Key, list[int]]:
    """Each served ``pr:`` Unit's index by its Change's `Key` (canonical Repository and number, never a title or a
    number alone), built once per Workstream projection."""
    out: dict[Key, list[int]] = {}
    for j, u in enumerate(unit_rows):
        if u.get("kind") == "pr":
            out.setdefault((str(u.get("repo") or "").strip().lower(), u.get("number")), []).append(j)
    return out


# A Change URL, matched whole: ``(host[:port], repository path, number)`` of a GitHub (github.com or Enterprise) PR or a
# GitLab MR.
_HOST = r"https://([a-z0-9.-]+(?::[0-9]{1,5})?)/"
_CHANGE_URLS = (("github", re.compile(_HOST + r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/([1-9][0-9]{0,17})")),
                ("gitlab", re.compile(_HOST + r"([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)/-/merge_requests/([1-9][0-9]{0,17})")))


def change_identity(url: Any) -> Optional[ChangeId]:
    """The Change ``url`` names exactly: ``(forge, host[:port], lowercase repository path, number)``. Anything else (an
    extra path segment, a query, another shape or type): ``None``."""
    for forge, pattern in _CHANGE_URLS:
        m = pattern.fullmatch(url) if isinstance(url, str) else None
        if m:
            return forge, m.group(1), m.group(2).lower(), int(m.group(3))
    return None


def _target_names(target: Mapping[str, Any]) -> set[str]:
    return {str(target.get(k) or "").strip().lower() for k in ("repo", "repo_slug")}


def _handoff_number(key: str, value: Any, target: Mapping[str, Any]) -> Optional[int]:
    """The Change number one recorded handoff field names in ``target``'s registered Repository (``0`` for a matching
    ``repo``, which names none): a `change_identity` URL on its registered forge, host (and port) and path, or a
    positive ``pr_number``; any other value: ``None``."""
    if key == "repo":
        return 0 if isinstance(value, str) and value.strip().lower() in _target_names(target) else None
    if key == "pr_number":
        return value if type(value) is int and value >= 1 else None
    found, want = change_identity(value), change_identity(target.get("url"))
    return found[3] if found is not None and want is not None and found[:3] == want[:3] else None


def handoffs_agree(handoffs: Any, target: Mapping[str, Any], number: Optional[int]) -> bool:
    """Whether every handoff field a card's runs recorded (`card_memo.handoffs`) names one and the same Change in
    ``target``'s registered Repository, on its forge and host: ``number`` when given. Only an omitted field (absent,
    ``None`` or ``""``) proves nothing either way; an unreadable, malformed (``false``, ``0``, another type),
    conflicting or foreign value never agrees, and no title or header text repairs it."""
    if not isinstance(handoffs, tuple):
        return False
    seen: set[int] = set()
    for fields in handoffs:
        if not isinstance(fields, Mapping):
            return False
        for key, value in fields.items():
            if value is None or (isinstance(value, str) and value == ""):
                continue
            found = _handoff_number(key, value, target)
            if found is None:
                return False
            seen |= {found} - {0}
    return len(seen) <= 1 and (number is None or seen <= {number})


def _publishers(unit_rows: Sequence[Mapping[str, Any]], handoffs: Mapping[str, Any]
                ) -> dict[ChangeId, dict[int, list[Card]]]:
    """Each Change's publishing Builds by served Unit index: the Builds whose runs recorded it as an exact
    ``published_pr`` URL, the only proof of ownership. Built once per Workstream projection."""
    out: dict[ChangeId, dict[int, list[Card]]] = {}
    for j, u in enumerate(unit_rows):
        for card in (c for c in u["cards"] if norm_phase(c) == "build"):
            for change in {change_identity(f.get("published_pr")) for f in handoffs.get(str(card.get("id"))) or ()}:
                if change is not None:
                    out.setdefault(change, {}).setdefault(j, []).append(card)
    return out


def _parent_unit(target: Mapping[str, Any], unit_rows: Sequence[Mapping[str, Any]], owners: Mapping[Key, list[int]],
                 publishers: Mapping[ChangeId, Mapping[int, Sequence[Card]]], handoffs: Mapping[str, Any]
                 ) -> Optional[int]:
    """The one served Unit owning ``target``'s Change: the only Unit here with a Build that published exactly that
    Change (`_publishers`), served as its ``pr:`` Unit, no card's recorded handoff contradicting it (`_hands_off`).
    A Build that is itself stamped on the Change (``stacked``) or in another Repository never owns it. None, several,
    or any Unit on that Change landed (a known landing beats any open observation): ``None``."""
    change, names, number = change_identity(target.get("url")), _target_names(target), target["change_id"]
    hits = {j for name in names for j in owners.get((name, number), ())}
    found = publishers.get(change, {}) if change is not None else {}
    if len(found) != 1 or any(unit_rows[j].get("merged") for j in hits):
        return None
    ((j, builds),) = found.items()
    stacked = target.get("stacked") or frozenset()
    owns = j in hits and all(str(b.get("id")) not in stacked and (
        b.get("repo_stamp") is None or str(b["repo_stamp"]).strip().lower() in names) for b in builds)
    return j if owns and all(_hands_off(c, target, handoffs, number) for c in unit_rows[j]["cards"]) else None


def _hands_off(card: Mapping[str, Any], target: Mapping[str, Any], handoffs: Mapping[str, Any], number: Optional[int]
               ) -> bool:
    """Whether nothing ``card`` hands off contradicts Change ``number`` of ``target``'s Repository: its parsed target's
    URL (when it has one) on the registered forge, host and path, and every handoff its runs recorded
    (`handoffs_agree`; a card missing from ``handoffs`` proves nothing)."""
    pr = card.get("pr")
    url = pr.get("url") if isinstance(pr, Mapping) else None
    return (url is None or _handoff_number("pr_url", url, target) is not None) \
        and handoffs_agree(handoffs.get(str(card.get("id"))), target, number)


def gate_key(target: Mapping[str, Any]) -> GateKey:
    """A gate observation's or target's exact identity: forge, lowercase slug and ``owner/repo``, Change number."""
    return (target.get("forge"), str(target.get("repo_slug") or "").lower(),
            str(target.get("repo") or "").strip().lower(), target.get("change_id"))


def _observation(target: Mapping[str, Any], gates: Mapping[GateKey, Sequence[Mapping[str, Any]]]
                 ) -> Optional[Mapping[str, Any]]:
    """The one successful stored gate observation of exactly ``target`` (`gate_key`, its own URL naming that same
    Change on the registered forge and host: `change_identity`) showing it ``open`` or ``closed`` (closed without
    merge is unmerged); none, several, a failed read or another state (``merged``, unknown): ``None``."""
    same = gates.get(gate_key(target), ())
    snap = same[0] if len(same) == 1 else None
    want = change_identity(target.get("url"))
    if snap is None or want is None or want[0] != target.get("forge") or change_identity(snap.get("url")) != want:
        return None  # e.g. a re-registration on another forge or host, or a snapshot of another Change
    return snap if snap.get("ok") is True and snap.get("state") in ("open", "closed") else None


def stack_candidates(served: Sequence[Mapping[str, Any]], unit_rows: Sequence[Mapping[str, Any]],
                     rounds: Sequence[Sequence[Sequence[Card]]], targets: Mapping[str, Mapping[str, Any]],
                     gates: Sequence[Mapping[str, Any]], handoffs: Mapping[str, Any]
                     ) -> dict[str, dict[str, Any]]:
    """Clock-free ``{reason, observation, change, head_sha}`` by served key of each Queued Unit whose served reason
    is ``verify_not_started`` and whose newest round's Build (also its latest Build: a tie gives nothing) carries a
    stack parent target (`stack_reads.gather`) this Workstream serves (``served``; any other parent proves nothing),
    with one `_observation`, one owning `_parent_unit` and its own handoffs naming its own Change (`_hands_off`;
    ``handoffs``: `card_memo.handoffs` by card id): ``reason`` is the ``stack_parent``
    reason, ``observation`` what the gate observation's refresh deadline reads, ``change`` the lowercase
    ``(repo, number)`` a landing vetoes and ``head_sha`` the parent's served target head. Owners, publishers and
    observations are indexed once, and each distinct parent's owner is found once, before the per-Unit lookups. `stack_at` adds
    the clock and the landing veto."""
    owners, seen, parents = _owners(unit_rows), dict[GateKey, list[Mapping[str, Any]]](), dict[GateKey, Optional[int]]()
    publishers = _publishers(unit_rows, handoffs)
    for g in gates:
        if isinstance(g, Mapping):
            seen.setdefault(gate_key(g), []).append(g)

    def parent_of(target: Mapping[str, Any]) -> Optional[int]:
        key = gate_key(target)
        if key not in parents:
            parents[key] = _parent_unit(target, unit_rows, owners, publishers, handoffs)
        return parents[key]

    found = (_candidate(i, served, unit_rows, rounds[i], targets, seen, parent_of, handoffs) for i in range(len(served)))
    return {served[i]["key"]: c for i, c in enumerate(found) if c is not None}


def _candidate(i: int, served: Sequence[Mapping[str, Any]], unit_rows: Sequence[Mapping[str, Any]],
               rounds: Sequence[Sequence[Card]], targets: Mapping[str, Mapping[str, Any]],
               gates: Mapping[GateKey, Sequence[Mapping[str, Any]]],
               parent_of: Callable[[Mapping[str, Any]], Optional[int]], handoffs: Mapping[str, Any]
               ) -> Optional[dict[str, Any]]:
    reason, newest = served[i].get("queue_reason"), rounds[-1] if rounds else ()
    if not reason or reason["kind"] != "verify_not_started" or not newest:
        return None
    build = newest[0]
    target = targets.get(str(build.get("id"))) \
        if _latest([c for c in unit_rows[i]["cards"] if norm_phase(c) == "build"]) is build else None
    if target is None or target.get("served") is not True:
        return None  # only a parent Change this Workstream serves: it cannot establish another's current target
    snap, parent = _observation(target, gates), parent_of(target)
    ref, url, pr = format_change_ref(target["forge"], target["change_id"]), target.get("url"), build.get("pr")
    own = pr.get("number") if isinstance(pr, Mapping) and type(pr.get("number")) is int else None
    if snap is None or parent is None or parent == i or ref is None or not _hands_off(build, target, handoffs, own):
        return None  # no matching observation, no one owner here or unreadable handoffs
    raw_ci = snap.get("ci")
    ci = {k: raw_ci.get(k) for k in ("checks_passed", "checks_failed", "checks_pending")} \
        if isinstance(raw_ci, Mapping) else {}  # what its deadline reads
    deadline = {**{k: snap.get(k) for k in ("ok", "checked_at", "head_sha", "has_required_checks")}, "ci": ci}
    head = target.get("head_sha")
    return {"reason": {"kind": "stack_parent", "sentence": STACK_PARENT.format(ref=ref), "on": [],
                       "parent": {"ref": ref, "url": url, "unit_key": served[parent]["key"]}},
            "observation": deadline, "change": [str(target["repo"]).lower(), target["change_id"]],
            "head_sha": head if isinstance(head, str) else None}


def stack_at(candidates: Any, now_ms: int, landed: Optional[frozenset[tuple[str, int]]]) -> dict[str, dict[str, Any]]:
    """The ``stack_parent`` reason of each `stack_candidates` entry still proven at ``now_ms`` (UTC epoch ms): its
    observation is not due under the existing gate deadline alone (`trail.is_gate_snapshot_due` at the parent's
    served ``head_sha``, ``None`` when its served target has none; a future-dated one is due), and ``landed`` (the
    governing landings read for this request) does not settle its Change. An unreadable landing read (``None``), or
    a view predating the candidates, serves none. Every input is the Workstream's own, so every read scope clocks it
    alike."""
    if landed is None or not isinstance(candidates, Mapping):
        return {}
    now = datetime.fromtimestamp(now_ms / 1000, timezone.utc)

    def current(c: Mapping[str, Any]) -> bool:
        seen = c.get("observation")
        return isinstance(seen, Mapping) and not is_gate_snapshot_due(seen, now, head_sha=c.get("head_sha"))

    return {key: c["reason"] for key, c in candidates.items() if tuple(c["change"]) not in landed and current(c)}


def apply_stack(payload: Mapping[str, Any], reasons: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """A list summary or a detail with each `stack_at` reason replacing its Unit's ordinary ``verify_not_started``
    reason; never mutates the shared memoized ``payload``."""
    if not reasons:
        return dict(payload)
    return {**payload, "units": [{**u, "queue_reason": reasons[u["key"]]}
                                 if u["key"] in reasons and (u.get("queue_reason") or {}).get("kind")
                                 == "verify_not_started" else u for u in payload["units"]]}
