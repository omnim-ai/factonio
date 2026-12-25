"""What replaced a publish preview review: the deliveries that passed verification and were clear while their round
governed, on a local branch or a Change (`repos.verify_history`, `repos.specialist_history`). `preview_evidence` asks it;
it only ever ends a review and says nothing about what may be shown, started, published or landed.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Collection, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..foundation.store_kanban import chunked_in_query
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, RERUN_SPECIALIST_DECISION
from ..repos import change_verification_refusal, local_verification_refusal, recorded_check_head
from ..repos.round_scope import CheckCard, LandingRound
from ..repos.specialist_history import Clearance, asks_for_review, recorded_clearances
from ..repos.verify_history import ChangeFacts, Claim, Held, History, Latest, Life, Lives, Moment, opened, started_cards
from ..repos.verify_index import TrailRows, VerifyIndex
from ..verification.preview import UnitRef, Verified
from ..verification.rounds import RoundRecord, SubjectClaim
from ..verification.verify_facts import VerifyFacts

OTHER_UNIT = "Only another Unit's Verification of this Change is recorded"
FAULTS = (sqlite3.Error, OSError, ValueError)
Registry = dict[str, dict[str, Any]]
Scope = tuple[str, Optional[str], Optional[int]]  # (Repository, local branch, Change number)


class Target(NamedTuple):
    """One exact revision of a registered Repository: a local ``branch``, or the Change ``number``. ``base``: the branch it
    must have been verified against (``None``: its Build named none)."""

    repo: str
    branch: Optional[str]
    number: Optional[int]
    head_sha: str
    base: Optional[str] = None


class Delivery(NamedTuple):
    """What one finished Build delivered. ``targets``: its revision, and each one that recorded base updates moved its
    Change to since; none when its handoff names no exact one. ``archived``: its Card left the board, so it may still
    replace a review but is never offered."""

    build: str
    targets: tuple[Target, ...]
    archived: bool = False


def local_verdict(t: Target, facts: VerifyFacts) -> tuple[bool, dict[str, Any]]:
    """``(whether Publish's own rule verifies the local revision over ``facts``, its status)``."""
    assert t.branch is not None
    refusal, status = local_verification_refusal(t.repo, t.branch, t.head_sha, t.base, facts.workstream, facts=facts)
    return status.get("verified") is True and (t.base is None or refusal is None), status


def _change_refusal(t: Target, unit: Optional[str], workstream: str, change: ChangeFacts) -> tuple[Optional[str], LandingRound]:
    """``(refusal, round)`` of `change_verification_refusal` for the Build's own ``unit``. Checks that carry no Unit stamp
    count too, those of another Unit never do."""
    assert t.number is not None
    found = change.round_for(SubjectClaim(workstream, unit=unit))
    refusal = change_verification_refusal(t.repo, t.number, t.head_sha, found, change.facts)
    if unit is None:
        return refusal or (OTHER_UNIT if found.subject is not None and found.subject.unit is not None else None), found
    if refusal is None:
        return None, found
    unstamped = change.round_for(SubjectClaim(workstream))
    if unstamped.subject is None or unstamped.subject.unit is not None:
        return refusal, found
    return change_verification_refusal(t.repo, t.number, t.head_sha, unstamped, change.facts), unstamped


class _Queue:
    """The Builds of one Unit that delivered one revision, oldest first, asked for in the order its rounds began."""

    def __init__(self) -> None:
        self.claims: list[Claim] = []
        self.at = 0


class _Claims:
    """Whose delivery each round of one ``scope`` reviewed. A round belongs to the Build it names; one that names none to
    the last Build of its Unit that had certainly delivered the revision by then, else the first, and to nobody when
    several Units did. So a later return to a revision never takes over an earlier proof."""

    def __init__(self, scope: Scope, deliveries: Mapping[Scope, list[Claim]], lives: Lives) -> None:
        self._lives = lives
        self._named: dict[tuple[str, str], Claim] = {}
        self._queues: dict[str, dict[UnitRef, _Queue]] = {}
        for claim in deliveries[scope]:
            head = claim.target.head_sha
            self._named.setdefault((claim.build, head), claim)
            self._queues.setdefault(head, {}).setdefault(claim.ref, _Queue()).claims.append(claim)

    def of(self, record: Optional[RoundRecord], head_sha: str, at: Moment) -> Optional[Claim]:
        if record is not None and record.parent:
            return self._named.get((record.parent, head_sha))
        unit = None if record is None else record.evidence.get("unit")
        queues = [q for q in self._queues.get(head_sha, {}).values() if unit is None or q.claims[0].unit == unit]
        return self._last(queues[0], at, keep=record is not None) if len(queues) == 1 else None

    def head_of(self, check: CheckCard) -> Optional[str]:
        return recorded_check_head(check.task, check.runs)

    def _last(self, queue: _Queue, at: Moment, *, keep: bool) -> Claim:
        found = queue.at
        while found + 1 < len(queue.claims) and Latest().then(
                self._lives.get(queue.claims[found + 1].build, Life()).settled).before(at):
            found += 1
        if keep:
            queue.at = found
        return queue.claims[found]


def replacements(history: Mapping[UnitRef, list[Delivery]], newer: Mapping[UnitRef, list[Delivery]], index: VerifyIndex,
                  registry: Registry, board: sqlite3.Connection) -> dict[UnitRef, tuple[Verified, ...]]:
    """What of the ``newer`` deliveries passed verification and was clear while its round governed, by Unit."""
    may = {(ref, d.build) for ref, found in newer.items() for d in found}
    scopes = {_scope(t): _view(t, index) for found in newer.values() for d in found for t in d.targets}
    if not scopes:
        return {}
    delivered: dict[Scope, list[Claim]] = {scope: [] for scope in scopes}
    for ref, found in history.items():
        for d in found:
            for t in d.targets:
                if _scope(t) in delivered:
                    delivered[_scope(t)].append(Claim(ref, _stamp(ref), d.build, t))
    lives = _lives(board, _involved(scopes.values(), delivered, index.trail))
    passed = [(scope, held, settled) for scope, view in scopes.items()
              for held in History(view, index.workstream, lives).held(_Claims(scope, delivered, lives))
              if (held.claim.ref, held.claim.build) in may and (settled := _passed(held, index.workstream)) is not None]
    clear = _clearances([(scope, held) for scope, held, _ in passed], index.trail.rows, registry, board)
    verified: dict[UnitRef, dict[Verified, None]] = {}
    for (_, held, settled), ways in zip(passed, clear, strict=True):
        if any(_in_time(held, settled, way, lives) for way in ways):
            build, t = held.claim.build, held.claim.target
            verified.setdefault(held.claim.ref, {})[Verified(build, t.branch, t.head_sha)] = None
    return {ref: tuple(found) for ref, found in verified.items()}


def _stamp(ref: UnitRef) -> Optional[str]:
    """The Unit that `_delivery` read from a stamp, ``None`` for one known by its branch."""
    return ref.unit.removeprefix("unit:") if ref.unit.startswith("unit:") else None


def _scope(t: Target) -> Scope:
    return t.repo, t.branch, t.number


def _view(t: Target, index: VerifyIndex) -> ChangeFacts:
    return index.change(t.repo, t.number) if t.number is not None else index.branch(t.repo, str(t.branch))


def _involved(views: Iterable[ChangeFacts], delivered: Mapping[Scope, list[Claim]], trail: TrailRows) -> set[str]:
    """Every Card whose place in time may matter."""
    found = {c.build for claims in delivered.values() for c in claims}
    rows: list[Mapping[str, Any]] = [r for r in trail.rows if r["decision"] == RERUN_SPECIALIST_DECISION]
    for view in views:
        found.update(s.id for s in view.history.subjects)
        rows += [*(view.history.rows[r.decision_id] for r in view.history.records), *(view.facts.merge_only or ())]
    return found.union(*map(started_cards, rows))


def _passed(held: Held, workstream: str) -> Optional[Latest]:
    """When all that proves the round had settled, or ``None`` when the rules of its delivery never passed it."""
    for view, settled in held.windows:
        try:
            if _passes(held, view, workstream):
                return settled
        except FAULTS:
            continue
    return None


def _passes(held: Held, view: ChangeFacts, workstream: str) -> bool:
    t, record = held.claim.target, held.record
    if t.number is None:
        # Publish asks for no Unit, but what another Unit's checks took part in is not proven for this one.
        units = {*(s.unit for s in view.history.subjects), *(r.evidence.get("unit") for r in view.history.records)}
        return units <= {None, held.claim.unit} and local_verdict(t, view.facts)[0]
    refusal, found = _change_refusal(t, held.claim.unit, workstream, view)
    return refusal is None and (None if found.row is None else str(found.row["id"])) == (record and record.decision_id)


def _clearances(passed: Sequence[tuple[Scope, Held]], rows: Sequence[Mapping[str, Any]], registry: Registry,
                board: sqlite3.Connection) -> list[list[Clearance]]:
    """How each round of ``passed`` was clear by what it recorded. Cards of no round recorded no requirement, so they are
    held to the one there is now."""
    entries = {str(e["repo"]): e for e in registry.values()}
    wanted: dict[str, dict[str, Mapping[str, Any]]] = {}
    for (repo, branch, number), held in passed:
        if held.record is not None:
            wanted.setdefault(repo, {})[held.record.decision_id] = {"branch": branch} if number is None else {"pr_number": number}
    found = {repo: recorded_clearances(entries[repo], rows, rounds, board) for repo, rounds in wanted.items()}
    return [found[repo][held.record.decision_id] if held.record is not None else
            [] if asks_for_review(entries[repo]) else [Clearance()] for (repo, _, _), held in passed]


def _in_time(held: Held, settled: Latest, way: Clearance, lives: Lives) -> bool:
    """Whether the whole proof certainly held at one time, before anything ended the round or the clearance."""
    settled = settled.then(*(lives.get(i, Life()).settled for i in way.cards))
    return all(settled.before(opened(row, lives)) and (way.signed is None or way.signed < row["seq"])
               for row in (held.until, *way.until) if row is not None)


def _lives(board: sqlite3.Connection, ids: Collection[str]) -> dict[str, Life]:
    event = "(SELECT {}(e.id) FROM task_events e WHERE e.task_id = t.id AND e.kind = '{}')"
    return {str(row[0]): _life(*row[1:]) for row in chunked_in_query(
        board, f"SELECT t.id, t.status, t.created_at, {event.format('MIN', 'created')}, t.completed_at, "
               f"{event.format('MAX', 'completed')}, {event.format('MAX', 'archived')} FROM tasks t "
               "WHERE t.id IN ({placeholders})", sorted(ids))}


def _life(status: str, created: Any, created_event: Any, completed: Any, completed_event: Any, archived_event: Any) -> Life:
    if completed is not None and status in ("done", "archived"):
        settled = Moment(completed, completed_event)
    else:
        settled = Moment(None, archived_event) if status in INACTIVE_CARD_STATUSES else Moment()
    return Life(Moment(created, created_event), settled)
