"""What one Change or local branch had proven while each of its Verify rounds governed, from one forward pass (zero I/O).

`verify_index` parses the target once. This pass visits its rounds in append order and hands each of them to the rules of
Publish and the Merge Gate as a *window*: the round, its own Cards and what the earlier Cards of its target still decide
(`_Carry`, one Card for every kind of answer), never the history before it. So the work grows with the recorded rounds and
Cards, and a later round, rejection or return cannot change what an earlier window proves. Cards that no round names are
judged once, together, before the first round that follows them. An archived Verify Card proves nothing, as for those
rules. Nothing here says what may land, start or be shown.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple, Optional, Protocol

from ..foundation.vocabulary import parse_iso
from ..verification.deferred_criteria import INCONCLUSIVE_CAUSE_FIELD, deferred_kinds
from ..verification.panel import (
    classify_phase_from_card, explicit_verify_verdict, local_target_from_body, parse_json_dict, parse_panel_tag, verdict_bucket,
)
from ..verification.pause import round_lane_ids
from ..verification.rounds import RoundRecord, SubjectCard, SubjectClaim, round_reigns
from ..verification.verify_facts import VerifyFacts
from .round_scope import CheckCard, LandingHistory, LandingRound, landing_round

Owner = tuple[str, Optional[str]]  # (Workstream, Unit)
Scope = tuple[Optional[str], Optional[str]]  # an `Owner` on a Change, (head, None) on a local branch
Recorded = Mapping[str, Any]  # one Trail row


class Moment(NamedTuple):
    """When something happened on the board: the second, and its place in the event log, which Hermes prunes. Without
    either it is unknown, so nothing certainly came before or after it."""

    second: Optional[float] = None
    event: Optional[int] = None


class Life(NamedTuple):
    """When a Card was ``created`` and when it ``settled``: completed, else left the board (unknown while it may still
    answer)."""

    created: Moment = Moment()
    settled: Moment = Moment()


Lives = Mapping[str, Life]


class Latest(NamedTuple):
    """The last of several moments, kept so that `before` answers as asking each of them would."""

    event: int = -1
    eventless: float = -math.inf  # the last second of those the event log does not hold
    second: float = -math.inf

    def then(self, *moments: Moment) -> Latest:
        event, eventless, second = self
        for at in moments:
            when = math.inf if at.second is None else at.second
            second = max(second, when)
            if at.event is None:
                eventless = max(eventless, when)
            else:
                event = max(event, at.event)
        return Latest(event, eventless, second)

    def join(self, other: Latest) -> Latest:
        return Latest(max(self.event, other.event), max(self.eventless, other.eventless), max(self.second, other.second))

    def before(self, other: Moment) -> bool:
        """Whether all of them certainly came first; within one second only the event log tells."""
        limit = -math.inf if other.second is None else other.second
        if other.event is None:
            return self.second < limit
        return self.event < other.event and (self.eventless == -math.inf or self.eventless < limit)


def card_names(card: Mapping[str, Any]) -> list[tuple[str, str]]:
    """A Verify Card and its Panel, spelled as `round_names` does."""
    tag = parse_panel_tag(card.get("body"))
    return [("card", str(card["id"])), *([("panel", str(tag["panel_id"]))] if tag else [])]


def round_names(ev: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The Cards and the Panel a round names."""
    panel = ev.get("panel_id")
    return [*(("card", i) for i in round_lane_ids(ev)), *([("panel", str(panel))] if panel else [])]


def started_cards(row: Mapping[str, Any]) -> list[str]:
    """The Cards that the Trail ``row`` started: those of a Verify round, or the one of a Build or a specialist rerun."""
    if row["decision"] == "spawn_verify":
        return round_lane_ids(row["evidence"])
    return [str(row["card_id"])] if row["decision"] in ("spawn_build", "rerun_specialist") else []


def opened(row: Mapping[str, Any], lives: Lives) -> Moment:
    """When ``row`` began: with the first of its Cards, else when it was recorded."""
    created = [lives[i].created for i in started_cards(row) if i in lives]
    if not created:
        try:
            return Moment(int(parse_iso(row["ts"]).timestamp()))
        except (AttributeError, ValueError):
            return Moment()
    events = [m.event for m in created if m.event is not None]
    return Moment(min(m.second or 0 for m in created), min(events) if len(events) == len(created) else None)


@dataclass(frozen=True)
class ChangeFacts:
    """One Change, or one local branch: its parsed ``history`` and the ``facts`` its rounds are judged over."""

    repo: str
    history: LandingHistory
    facts: VerifyFacts

    def round_for(self, claim: SubjectClaim) -> LandingRound:
        return landing_round(self.history, claim)


class Claim(NamedTuple):
    """The one Build whose delivery a round proves: what ``ref`` it belongs to, the ``unit`` its Card is stamped with and
    the exact ``target``."""

    ref: Any
    unit: Optional[str]
    build: str
    target: Any


class Claims(Protocol):
    def of(self, record: Optional[RoundRecord], head_sha: str, at: Moment) -> Optional[Claim]:
        """Whose delivery of ``head_sha`` the round ``record`` (``None``: Cards without one) that began ``at`` reviewed."""

    def head_of(self, check: CheckCard) -> Optional[str]:
        """The one head that ``check``, a Card of a Change that no round names, binds to."""


class Held(NamedTuple):
    """A round (``None``: the Cards no round names) that reviewed what ``claim`` delivered, until the row that ended it
    (``None``: it governs to this day). Any of ``windows`` that the rules pass proves it, once every Card it rests on had
    settled (`Latest`)."""

    claim: Claim
    record: Optional[RoundRecord]
    until: Optional[Recorded]
    windows: Sequence[tuple[ChangeFacts, Latest]]


class _Card(NamedTuple):
    check: CheckCard
    subject: SubjectCard
    life: Life


class _Answer(NamedTuple):
    """All that the rules ask of an earlier Card: two that are equal in it decide the same, but for when they were made."""

    phase: str
    status: str
    verdict: Optional[str]
    deferred: Optional[frozenset[str]]
    cause: str
    base: Optional[str]
    lane: bool


def _local_target(card: _Card) -> Mapping[str, Any]:
    return local_target_from_body(card.check.task.get("body")) or {}


def _answer(card: _Card) -> _Answer:
    task, runs = card.check.task, card.check.runs
    meta = parse_json_dict(runs[-1].get("metadata")) if runs else {}
    return _Answer(classify_phase_from_card(task), task["status"], verdict_bucket(explicit_verify_verdict(runs)),
                   deferred_kinds(meta), str(meta.get(INCONCLUSIVE_CAUSE_FIELD)), _local_target(card).get("base_branch"),
                   parse_panel_tag(task.get("body")) is not None)


@dataclass
class _Carry:
    """What the earlier Cards of one target still decide: the newest one for each `_answer`, the newest Panel whole with
    its round, and when they had all settled (``lanes``: those of Panels). Once a ``local`` revision was reviewed against
    two bases, no later Card settles which one counts, so no more are kept."""

    local: bool
    kept: dict[_Answer, _Card] = field(default_factory=dict)
    bases: set[Optional[str]] = field(default_factory=set)
    panel: tuple[Optional[Recorded], Sequence[_Card]] = (None, ())
    settled: Latest = Latest()
    lanes: Latest = Latest()

    def add(self, cards: Iterable[_Card]) -> None:
        for card in cards:
            answer = _answer(card)
            if answer.lane:
                self.lanes = self.lanes.then(card.life.settled)
            else:
                self.settled = self.settled.then(card.life.settled)
            if not self.local or len(self.bases) < 2:
                self.bases.add(answer.base)
                self.kept[answer] = card

    def end_round(self, row: Recorded, own: Sequence[_Card]) -> None:
        self.add(own)
        if row["evidence"].get("panel_id"):
            self.panel = row, own

    def cards(self) -> list[_Card]:
        return [*self.kept.values(), *self.panel[1]]


class _Loose:
    """The Cards of one target that no round names, in creation order, read by one subject's rounds in turn."""

    def __init__(self, cards: Sequence[_Card]) -> None:
        self._cards, self._at = cards, 0

    def until(self, start: Moment) -> list[_Card]:
        """Those not certainly created after ``start`` that were not handed out before."""
        first = self._at
        while self._at < len(self._cards) and not Latest().then(start).before(self._cards[self._at].life.created):
            self._at += 1
        return list(self._cards[first:self._at])

    def during(self, end: Optional[Moment]) -> Iterator[_Card]:
        """The following ones, up to the first that was certainly created after ``end``."""
        for at in range(self._at, len(self._cards)):
            if end is not None and Latest().then(end).before(self._cards[at].life.created):
                return
            yield self._cards[at]


class History:
    """The forward pass over one ``target`` for ``workstream``."""

    def __init__(self, target: ChangeFacts, workstream: str, lives: Lives) -> None:
        self.target, self.workstream, self.lives = target, workstream, lives
        self.records, self.rows, self.where = target.history.records, target.history.rows, target.history.where
        self.local = self.where.change is None
        self.cards: list[_Card] = []
        self._named: dict[tuple[str, str], list[int]] = {}
        taken = {n for r in self.records for n in round_names(r.evidence)}
        self._loose: dict[Scope, list[_Card]] = {}
        for check, subject in zip(target.history.checks, target.history.subjects, strict=True):
            life = lives.get(subject.id, Life())
            card, called = _Card(check, subject, life), card_names(check.task)
            for name in called:
                self._named.setdefault(name, []).append(len(self.cards))
            self.cards.append(card)
            if subject.on_target and taken.isdisjoint(called):
                self._loose.setdefault(self._scope(card), []).append(card)
        for cards in self._loose.values():
            cards.sort(key=lambda c: (c.life.created.second or 0, c.life.created.event or 0))
        self._admitted = [r for r in target.facts.merge_only or ()
                          if r["evidence"]["change"]["repo"] == target.repo.lower()] if not self.local else []

    # --- who is judged with whom ---

    def _scope(self, card: _Card) -> Scope:
        """A local revision counts every Card on it; on a Change each Unit has its own."""
        if self.local:
            return _local_target(card).get("head_sha"), None
        return card.subject.workstream, card.subject.unit

    def _owner(self, record: RoundRecord) -> Owner:
        unit = record.evidence.get("unit")
        return record.workstream, unit if isinstance(unit, str) else None

    def _reads(self, owner: Owner, head_sha: str) -> list[Scope]:
        """The scopes of the unnamed Cards that count for ``owner``: on a Change also those that could be anyone's."""
        return [(head_sha, None)] if self.local else list(dict.fromkeys((w, u) for w in (owner[0], "") for u in (owner[1], None)))

    def _own(self, record: RoundRecord) -> list[_Card]:
        return [self.cards[at] for at in sorted({at for n in round_names(record.evidence) for at in self._named.get(n, ())})]

    def _others(self) -> dict[Owner, tuple[Moment, Any]]:
        """The first round or stamped Card of each of the first two Units on the Change that a claim of the Workstream
        could mean: enough to tell, for any Unit, whether another one was there and since when."""
        first: dict[Owner, tuple[Moment, Any]] = {}
        for record in self.records:
            number = record.linked_change if record.linked_change is not None else record.evidence.get("pr_number")
            if len(first) < 2 and not record.superseded and number == self.where.change and record.workstream in ("", self.workstream):
                first.setdefault(self._owner(record), (opened(self.rows[record.decision_id], self.lives), record))
        for (workstream, unit), cards in self._loose.items():
            if workstream is not None and unit is not None and workstream in ("", self.workstream):
                seen = first.get((workstream, unit))
                if seen is None or Latest().then(cards[0].life.created).before(seen[0]):
                    first[workstream, unit] = cards[0].life.created, cards[0]
        return dict(sorted(first.items(), key=lambda o: o[1][0].second or 0)[:2])

    # --- the pass ---

    def held(self, claims: Claims) -> Iterator[Held]:
        """Every round of the Workstream that reviewed a claimed delivery, and the unnamed Cards that did before one."""
        ends = {record.decision_id: at for record, at in round_reigns(self.records, self.where, self.workstream)}
        again = self._next_on_head()
        others = {} if self.local else self._others()
        carries: dict[Scope, _Carry] = {}
        loose: dict[tuple[Scope, Scope], _Loose] = {}
        yield from self._unnamed(claims, others)
        admitted: dict[str, Recorded] = {}
        waiting = 0
        for record in self.records:
            if record.workstream != self.workstream:
                continue
            row, owner = self.rows[record.decision_id], self._owner(record)
            head = str(record.evidence.get("head_sha") or "").lower()
            while waiting < len(self._admitted) and self._admitted[waiting]["seq"] < row["seq"]:
                admitted[repr(sorted(self._admitted[waiting]["evidence"]["change"].items()))] = self._admitted[waiting]
                waiting += 1
            subject: Scope = (head, None) if self.local else owner
            carry, start, own = carries.setdefault(subject, _Carry(self.local)), opened(row, self.lives), self._own(record)
            queues = [loose.setdefault((subject, key), _Loose(self._loose.get(key, ()))) for key in self._reads(owner, head)]
            for queue in queues:
                carry.add(queue.until(start))
            claim = claims.of(record, head, start) if record.decision_id in ends else None
            if claim is not None:
                at = ends[record.decision_id]
                until = _first(again.get(record.decision_id) if self.local else
                               self.rows[self.records[at].decision_id] if at < len(self.records) else None, self._admitted[waiting] if waiting < len(self._admitted) else None)
                yield Held(claim, record, until, self._windows(record, carry, own, queues, until, others, list(admitted.values())))
            carry.end_round(row, [c for c in own if c.subject.on_target])

    def _next_on_head(self) -> dict[str, Recorded]:
        """Of a local branch, the next round on the same revision, whichever Unit it names, or on none that can be told:
        Publish judges each revision by all of its own Cards, whatever was reviewed at another."""
        found: dict[str, Recorded] = {}
        later: dict[str, Recorded] = {}
        for record in reversed(self.records) if self.local else ():
            head = str(record.evidence.get("head_sha") or "").lower()
            if record.workstream == self.workstream:
                if (following := _first(later.get(head), later.get(""))) is not None:
                    found[record.decision_id] = following
                later[head] = self.rows[record.decision_id]
        return found

    def _windows(self, record: RoundRecord, carry: _Carry, own: Sequence[_Card], queues: Sequence[_Loose], until: Optional[Recorded],
                 others: Mapping[Owner, tuple[Moment, Any]], admitted: list[Recorded]) -> list[tuple[ChangeFacts, Latest]]:
        """The round with what came before it and, as they were while it was not yet proven, the unnamed Cards made
        since. When there are more of those, a second window holds them all: one may have completed the proof."""
        settled = carry.settled.then(*(c.life.settled for c in own))
        if not (self.local and record.evidence.get("panel_id")):  # Publish asks nothing of the lanes of an older Panel
            settled = settled.join(carry.lanes)
        end = None if until is None else opened(until, self.lives)
        since = sorted((c for q in queues for c in q.during(end)), key=lambda c: c.life.created.second or 0)
        near: list[_Card] = []
        for card in since:
            if settled.before(card.life.created):
                break
            near.append(card)
            settled = settled.then(card.life.settled)
        cards = [*carry.cards(), *own]
        found = [(self._window(record, [*cards, *near], carry.panel[0], settled, others, admitted), settled)]
        if len(near) < len(since):
            settled = settled.then(*(c.life.settled for c in since))
            found.append((self._window(record, [*cards, *since], carry.panel[0], settled, others, admitted), settled))
        return found

    def _window(self, record: Optional[RoundRecord], cards: Iterable[_Card], panel: Optional[Recorded], settled: Latest,
                others: Mapping[Owner, tuple[Moment, Any]], admitted: list[Recorded]) -> ChangeFacts:
        records = [] if record is None else [record]
        history, facts = self.target.history, self.target.facts
        kept = {c.subject.id: c for c in cards}
        if self.local:
            rounds = [dict(self.rows[r.decision_id]) for r in records] + ([] if panel is None else [dict(panel)])
            tasks = [c.check.task for c in kept.values() if c.check.task["status"] != "archived"]  # as Publish reads the board
            return ChangeFacts(self.target.repo, replace(history, subjects=[c.subject for c in kept.values()], records=records),
                               replace(facts, local={str(self.where.branch): tasks}, rounds=rounds))
        owner = (self.workstream, None) if record is None else self._owner(record)
        other = min((o for mine, o in others.items() if mine != owner), key=lambda o: o[0].second or 0, default=None)
        if other is not None and not settled.before(other[0]):
            if isinstance(other[1], RoundRecord):
                records.insert(0, other[1])
            else:
                kept[other[1].subject.id] = other[1]
        checks = [c.check for c in kept.values()]
        return ChangeFacts(self.target.repo, replace(history, checks=checks, subjects=[c.subject for c in kept.values()], records=records),
                           replace(facts, checks=[(c.task, c.runs) for c in checks],
                                   merge_only=None if facts.merge_only is None else [dict(r) for r in admitted]))

    # --- Cards that no round names ---

    def _unnamed(self, claims: Claims, others: Mapping[Owner, tuple[Moment, Any]]) -> Iterator[Held]:
        """The unnamed Cards of each local revision, or of the Change, as one review: conflicting ones are never taken for
        rounds of their own. It lasts until the first round there; Cards made after that one count for rounds only."""
        first: dict[Optional[str], Recorded] = {}  # by revision of a local branch, by Unit of a Change
        for record in self.records:
            if record.workstream == self.workstream:
                key = str(record.evidence.get("head_sha") or "").lower() if self.local else self._owner(record)[1]
                first.setdefault(key, self.rows[record.decision_id])
        anyone = "" if self.local else None  # what a round that names none is filed under
        reviews: dict[Optional[str], list[_Card]] = {}
        for (of, unit), cards in self._loose.items():
            if self.local or of in ("", self.workstream):
                ends = first.values() if not self.local and unit is None else [first.get(of if self.local else unit), first.get(anyone)]
                end = _first(*ends)
                start = Latest() if end is None else Latest().then(opened(end, self.lives))
                reviews.setdefault(of if self.local else None, []).extend(
                    c for c in cards if end is None or not start.before(c.life.created))
        for of, cards in reviews.items():
            head = of if self.local else claims.head_of(_newest(cards).check) if cards else None
            claim = None if head is None or not cards else claims.of(None, head, _newest(cards).life.created)
            if claim is not None:
                until = _first(first.get(head if self.local else claim.unit), first.get(anyone), *self._admitted[:1])
                settled = Latest().then(*(c.life.settled for c in cards))
                yield Held(claim, None, until, [(self._window(None, cards, None, settled, others, []), settled)])


def _first(*rows: Optional[Recorded]) -> Optional[Recorded]:
    return min((r for r in rows if r is not None), key=lambda r: r["seq"], default=None)


def _newest(cards: Sequence[_Card]) -> _Card:
    return max(cards, key=lambda c: (c.life.created.second or 0, c.life.created.event or 0))
