"""The one read behind publish previews (#473): what each Unit of a Workstream delivered and which exact revisions passed
verification, by the rules Publish and the Merge Gate apply themselves (`repos.publish_verify`, `repos.specialist_gate`).

Both stores are read once, in one snapshot each, and indexed once (`repos.verify_index`), however many reviews, Units or
rounds there are, and every target is judged over that. Nothing here is written, and no summary of the board decides what
counts as verified.

What may be shown, offered or landed is asked of the round that governs now. What replaced a review is asked of history
too: a revision that passed while its round governed did replace it, whatever its Change delivered or failed since.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..config.config import list_repos
from ..config.config.specialists import parse_roster
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, query_workstream_cards
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import contains_holdout_reference, parse_iso
from ..projections import specialists
from ..repos import change_verification_refusal, local_round_id, local_verification_refusal
from ..repos.build_records import readable_handoffs, recorded_target
from ..repos.rebase_provenance import UPDATE_DECISIONS, RebaseRequest, follow_updates, recorded_updates
from ..repos.roster_index import repo_spellings
from ..repos.round_scope import ROUND_DECISIONS, LandingRound, verify_cards_on
from ..repos.verify_index import ChangeFacts, TrailRows, VerifyIndex
from ..trail import merge_only_rows_on, rows_in_append_order_on
from ..trail.countersign import SPECIALIST_COUNTERSIGN_DECISION
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.panel import parse_unit_slug
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from ..verification.pause import build_handoff, card_phase, round_lane_ids
from ..verification.preview import CLOSED, Attempt, Candidate, Review, UnitRef, Verified
from ..verification.rounds import SubjectClaim
from .preview_target import Proof

OTHER_UNIT = "Only another Unit's Verification of this Change is recorded"
_FAULTS = (sqlite3.Error, OSError, ValueError)
Registry = dict[str, dict[str, Any]]


class Target(NamedTuple):
    """One exact revision of a registered Repository: a local ``branch``, or the Change ``number``. ``base``: the branch it
    must have been verified against (``None``: its Build named none). ``unit`` narrows a Change's rounds."""

    repo: str
    branch: Optional[str]
    number: Optional[int]
    head_sha: str
    base: Optional[str] = None
    unit: Optional[str] = None


class Delivery(NamedTuple):
    """What one finished Build delivered. ``targets``: its revision, newest first when recorded base updates moved its
    Change since; none when its handoff names no exact one. ``archived``: its Card left the board, so it may still
    replace a review but is never offered."""

    build: str
    targets: tuple[Target, ...]
    archived: bool = False


class Past(NamedTuple):
    """The ``round`` of ``target`` that verified what ``build`` delivered and governed until the round, or the merge-only Build,
    that ``next`` records. ``change``: its Change as recorded until then."""

    build: str
    target: Target
    round: str
    change: ChangeFacts
    next: Mapping[str, Any]


class Judged(NamedTuple):
    """The `Proof` of one target with the ``found`` round of a Change and the specialist ``review`` it came from."""

    proof: Proof
    found: Optional[LandingRound]
    review: Mapping[str, Any]


class Evidence(NamedTuple):
    """One Workstream. ``known``: the board has a Card of it; ``archived``: only archived ones. ``builds``: Card id -> its
    place in creation order. ``newest``: what each Unit's last Build on the board delivered. ``verified``: every
    delivery that is verified now, or was while its round governed, and may replace its open review or that offer.
    ``proofs``: ``None`` for what could not be judged."""

    known: bool = False
    archived: bool = False
    builds: Mapping[str, int] = {}
    newest: Mapping[UnitRef, Delivery] = {}
    verified: Mapping[UnitRef, tuple[Verified, ...]] = {}
    proofs: Mapping[Target, Optional[Proof]] = {}
    rows: Sequence[Mapping[str, Any]] = ()

    def proof(self, entry: Optional[Mapping[str, Any]], candidate: Candidate) -> Optional[Proof]:
        return self.proofs.get(_pinned(entry, candidate))


def _pinned(entry: Optional[Mapping[str, Any]], c: Candidate) -> Target:
    return Target(str((entry or {}).get("repo") or ""), c.branch, None, c.head_sha, c.base)


def read_evidence(workstream: str, reviews: Collection[Review], board: Optional[sqlite3.Connection],
                  trail: Optional[sqlite3.Connection]) -> Evidence:
    """The `Evidence` of ``workstream`` for what it offers now and for every attempt of ``reviews``, read on the lent
    snapshots (``None``: that store is absent). A store that cannot be read raises."""
    if board is None:
        return Evidence()
    status, cards, runs = query_workstream_cards(Path(), workstream=workstream, conn=board)
    if status != "ok":
        raise ValueError("the board cannot be read")
    rows = [] if trail is None else rows_in_append_order_on(trail, (
        *ROUND_DECISIONS, *UPDATE_DECISIONS, SPECIALIST_COUNTERSIGN_DECISION))
    order = {str(c["id"]): at for at, c in enumerate(cards)}
    registry, recorded = list_repos(), TrailRows(rows)
    history = _deliveries(workstream, cards, _finished(board, workstream), runs, recorded, registry)
    newest = {ref: kept[-1] for ref, found in history.items() if (kept := [d for d in found if not d.archived])}
    attempts = {r.ref: [a for a in r.attempts if a.state != CLOSED] for r in reviews}
    newer = {ref: _since(found, attempts.get(ref, []), newest.get(ref), order) for ref, found in history.items()}
    pins = [_pinned(registry.get(ref.repo), a.candidate) for ref, mine in attempts.items() for a in mine]
    wanted = list(dict.fromkeys([*pins, *(t for found in newer.values() for d in found for t in d.targets)]))
    changes = _change_facts(board, trail) if any(t.number is not None for t in wanted) else {}
    index = VerifyIndex(workstream, cards, runs, recorded, **changes)
    past = [(ref, p) for ref, found in newer.items() for p in _past(found, history[ref], index)]
    judged = _judged([*((t, None) for t in wanted), *((p.target, p.change) for _, p in past)], index, registry, board, trail)
    proofs = {t: None if j is None else j.proof for t, j in zip(wanted, judged, strict=False)}
    replaced = _passed_in_time(past, judged[len(wanted):], rows, board)
    verified = {ref: (*replaced.get(ref, ()), *(v for d in found if (v := _verified(d, proofs)) is not None))
                for ref, found in newer.items()}
    return Evidence(bool(cards), bool(cards) and all(c["status"] == "archived" for c in cards), order, newest, verified,
                    proofs, rows)


def _finished(board: sqlite3.Connection, workstream: str) -> frozenset[str]:
    """The Cards of ``workstream`` that were completed and not reopened, also when they were archived since."""
    return frozenset(str(row[0]) for row in board.execute(
        f"SELECT id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? AND (status = 'done' OR "
        "status = 'archived' AND completed_at IS NOT NULL)", (workstream,)))


def _change_facts(board: sqlite3.Connection, trail: Optional[sqlite3.Connection]) -> dict[str, Any]:
    """What only a Change needs."""
    try:
        merge_only: Optional[list[dict[str, Any]]] = [] if trail is None else merge_only_rows_on(trail)
    except ValueError:  # one unreadable record withholds the proof of every Change, not of a local branch
        merge_only = None
    return {"merge_only": merge_only, "checks": verify_cards_on(board)}


# --- what was delivered ------------------------------------------------------------------------------------------


def _deliveries(workstream: str, cards: Iterable[Mapping[str, Any]], finished: Collection[str],
                runs: Mapping[str, list[dict[str, Any]]], recorded: TrailRows, registry: Registry) -> dict[UnitRef, list[Delivery]]:
    """Every ``finished`` Build, archived since or not, by the Unit it belongs to, oldest first."""
    found: dict[UnitRef, list[Delivery]] = {}
    for card in cards:
        if str(card["id"]) not in finished or card_phase(card) != "build":
            continue
        try:
            ref, delivery = _delivery(workstream, card, runs.get(str(card["id"])) or [], recorded, registry)
        except (TypeError, ValueError):  # a malformed handoff names no revision and no Unit
            continue
        if ref is not None:
            found.setdefault(ref, []).append(delivery._replace(archived=card["status"] == "archived"))
    return found


def _delivery(workstream: str, card: Mapping[str, Any], runs: list[dict[str, Any]], recorded: TrailRows,
              registry: Registry) -> tuple[Optional[UnitRef], Delivery]:
    """The Unit is the ``- Unit:`` stamp, else the exact branch the Build's newest handoff names, also when it delivered
    a Change. Without either it is ``None``: an unknown Unit is never matched with another."""
    build, unit = str(card["id"]), parse_unit_slug(card.get("body"))
    handoff, _, target = recorded_target(card, runs)
    if _unreadable_since(readable_handoffs(runs)):
        handoff, target = {}, {}
    entry = _repository(card, target.get("repo"), registry)
    if entry is None:
        return None, Delivery(build, ())
    branch = handoff.get("branch")
    named = f"unit:{unit}" if unit else f"branch:{branch.strip()}" if isinstance(branch, str) and branch.strip() else None
    ref = None if named is None else UnitRef(str(entry["slug"]), workstream, named)
    return ref, Delivery(build, _targets(workstream, build, unit, entry, handoff, target, recorded))


def _unreadable_since(recorded: list[Optional[dict[str, Any]]]) -> bool:
    """Whether a run after the Build's last readable handoff recorded one that cannot be read: an older handoff does not
    speak for it."""
    last = max((at for at, m in enumerate(recorded) if m is None), default=None)
    return last is not None and not build_handoff([m or {} for m in recorded[last + 1:]])


def _repository(card: Mapping[str, Any], named: Any, registry: Registry) -> Optional[Mapping[str, Any]]:
    """The one registered Repository the Card's stamps and its handoff name."""
    stamps = REPO_LINE_RE.findall(card_header_block(card.get("body")))
    known = {name.lower(): entry for entry in registry.values() for name in repo_spellings(entry)}
    entries = [known.get(str(r).strip().lower()) for r in {*stamps, *([named] if named else [])}]
    slugs = {e["slug"] if e else None for e in entries}
    return entries[0] if len(slugs) == 1 else None


def _targets(workstream: str, build: str, unit: Optional[str], entry: Mapping[str, Any], handoff: Mapping[str, Any],
             target: Mapping[str, Any], recorded: TrailRows) -> tuple[Target, ...]:
    repo, head = str(entry["repo"]), str(target.get("head_sha") or "")
    if not is_full_sha(head) or str(handoff.get("head_sha") or "").strip().lower() != head:
        return ()
    number, branch = target["pr_number"], target["branch"]
    if number is None:
        return (Target(repo, branch, None, head, target["base_branch"]),) \
            if branch and not contains_holdout_reference(branch) else ()
    updates = recorded_updates(RebaseRequest(repo, number, workstream, build, head), entry, recorded.updates(number))
    tip, same = follow_updates(head, updates)
    return tuple(Target(repo, None, number, sha, unit=unit) for sha in dict.fromkeys((tip, *same, head)))


def _since(history: list[Delivery], attempts: Iterable[Attempt], offered: Optional[Delivery], order: Mapping[str, int]
           ) -> list[Delivery]:
    """What was delivered from the oldest of the open ``attempts`` or the ``offered`` local revision on: all that may
    replace any of them. Without either nothing can be replaced."""
    local = offered is not None and any(t.branch is not None for t in offered.targets)
    builds = [*(a.candidate.build for a in attempts), *([offered.build] if offered is not None and local else [])]
    known = [order[b] for b in builds if b in order]
    return [d for d in history if order[d.build] >= min(known)] if known else []


def _verified(delivery: Delivery, proofs: Mapping[Target, Optional[Proof]]) -> Optional[Verified]:
    """The newest revision of ``delivery`` that is verified and clear."""
    for t in delivery.targets:
        proof = proofs.get(t)
        if proof is not None and proof.verified and proof.cleared:
            return Verified(delivery.build, t.branch, t.head_sha)
    return None


# --- what was verified -------------------------------------------------------------------------------------------


def _judged(wanted: Sequence[tuple[Target, Optional[ChangeFacts]]], index: VerifyIndex, registry: Registry,
            board: sqlite3.Connection, trail: Optional[sqlite3.Connection]) -> list[Optional[Judged]]:
    """Every ``wanted`` target, judged now or over the earlier `ChangeFacts` beside it: Publish's own verification rule or
    the Merge Gate's for a Change, then one read of the required specialist reviews of them all, each bound to the round
    that decided. ``None``: it could not be judged."""
    judged: dict[int, tuple[bool, Optional[str], Optional[LandingRound]]] = {}
    requests: dict[str, dict[str, Any]] = {}
    for at, (target, earlier) in enumerate(wanted):
        try:
            verified, base, bound = _judge(target, index, earlier)
        except _FAULTS:
            continue
        judged[at] = verified, base, bound.get("found")
        requests[str(at)] = {"repo": target.repo, "live_head": target.head_sha, "target_base": base, **bound}
    reviews = specialists.decide({index.workstream: requests}, registry, trail_conn=trail, kanban_conn=board)[index.workstream]
    out: list[Optional[Judged]] = [None] * len(wanted)
    for at, (verified, base, found) in judged.items():
        review = reviews[str(at)]
        out[at] = Judged(Proof(verified, review["state"] in SPECIALIST_CLEAR_STATES, base), found, review)
    return out


def _judge(t: Target, index: VerifyIndex, earlier: Optional[ChangeFacts] = None) -> tuple[bool, Optional[str], dict[str, Any]]:
    """``(verified, base, what its specialist review is bound to)``."""
    if t.number is not None:
        refusal, found = _change_refusal(t, index.workstream, earlier or index.change(t.repo, t.number))
        base = None if found.row is None else _reviewed_base(found.row["evidence"])
        return refusal is None, base, {"target": {"pr_number": t.number}, "found": found}
    assert t.branch is not None
    facts = index.local(t.branch, t.head_sha)
    refusal, status = local_verification_refusal(t.repo, t.branch, t.head_sha, t.base, facts.workstream, facts=facts)
    base = t.base or status.get("base_branch")  # a Build that named no base is published onto its one verified base
    verified = status.get("verified") is True and (t.base is None or refusal is None)
    return verified, base, {"target": {"branch": t.branch}, "verify_round_id": local_round_id(
        status, branch=t.branch, workstream=facts.workstream, facts=facts)}


def _reviewed_base(evidence: Mapping[str, Any]) -> Optional[str]:
    """The base a Change's round was reviewed against. Only its specialist roster records one, unless it began local."""
    base: Optional[str] = evidence.get("base_branch") or (parse_roster(evidence.get("specialists")) or {}).get("base_branch")
    return base


def _change_refusal(t: Target, workstream: str, change: ChangeFacts) -> tuple[Optional[str], LandingRound]:
    """``(refusal, round)`` of `change_verification_refusal` for the Build's own Unit. Checks that carry no Unit stamp
    count too, those of another Unit never do."""
    assert t.number is not None
    found = change.round_for(SubjectClaim(workstream, unit=t.unit))
    refusal = change_verification_refusal(t.repo, t.number, t.head_sha, found, change.facts)
    if t.unit is None:
        return refusal or (OTHER_UNIT if found.subject is not None and found.subject.unit is not None else None), found
    if refusal is None:
        return None, found
    unstamped = change.round_for(SubjectClaim(workstream))
    if unstamped.subject is None or unstamped.subject.unit is not None:
        return refusal, found
    return change_verification_refusal(t.repo, t.number, t.head_sha, unstamped, change.facts), unstamped


# --- what was verified before -------------------------------------------------------------------------------------


class Moment(NamedTuple):
    """When a Card was created or completed: the second, and its place in the board's event log, which Hermes prunes."""

    second: Optional[float]
    event: Optional[int]

    def before(self, other: Moment) -> bool:
        """Whether this certainly came first; within one second only the event log tells."""
        if self.event is not None and other.event is not None:
            return self.event < other.event
        return self.second is not None and other.second is not None and self.second < other.second


def _past(found: Iterable[Delivery], history: Iterable[Delivery], index: VerifyIndex) -> list[Past]:
    """Every round that verified exactly what one of the ``found`` deliveries of a Unit left on a Change, and no longer
    decides for it. A round is its own Build's; one that names no Build is the first's in ``history`` that delivered its
    head, so a later return to that head never borrows it."""
    first: dict[Target, str] = {}
    for d in history:
        for t in d.targets:
            first.setdefault(t, d.build)
    delivered = {(d.build, t) for d in found for t in d.targets if t.number is not None}
    past = []
    for sample in {(t.repo, t.number): t for _, t in delivered}.values():
        assert sample.number is not None
        change = index.change(sample.repo, sample.number)
        for record, at in change.reigns(index.workstream):
            target = sample._replace(head_sha=str(record.evidence.get("head_sha") or "").lower())
            build = record.parent or first.get(target)
            if build is None or (build, target) not in delivered:
                continue
            then, ended = change.under(record, at)
            if ended is not None:
                past.append(Past(build, target, record.decision_id, then, ended))
    return past


def _passed_in_time(past: Sequence[tuple[UnitRef, Past]], judged: Sequence[Optional[Judged]],
                    rows: Iterable[Mapping[str, Any]], board: sqlite3.Connection) -> dict[UnitRef, list[Verified]]:
    """What each Unit had verified and clear while its round governed: every Verdict and owner countersign it took came
    before what ended that. A later one is no proof, since the round had stopped deciding."""
    passed = [(ref, p, j) for (ref, p), j in zip(past, judged, strict=True)
              if j is not None and j.proof.verified and j.proof.cleared
              and j.found is not None and j.found.row is not None and j.found.row["id"] == p.round]
    if not passed:
        return {}
    signed = {str(r["id"]): r["seq"] for r in rows if r["decision"] == SPECIALIST_COUNTERSIGN_DECISION}
    times = _card_times(board, {i for _, p, j in passed for i in (*_deciding_cards(j), *_started(p.next))})
    found: dict[UnitRef, list[Verified]] = {}
    for ref, p, j in passed:
        opened, sign = _opened(p.next, times), j.review["countersign_id"]
        if all(i in times and times[i][1].before(opened) for i in _deciding_cards(j)) \
                and (sign is None or sign in signed and signed[sign] < p.next["seq"]):
            found.setdefault(ref, []).append(Verified(p.build, None, p.target.head_sha))
    return found


def _deciding_cards(judged: Judged) -> list[str]:
    """The finished Verify Cards of the Change and the required specialists' that ``judged`` rests on."""
    checks = [] if judged.found is None else [str(t["id"]) for t, _ in judged.found.cards if t["status"] == "done"]
    return [*checks, *(str(r["card_id"]) for r in judged.review["reviewers"] if r["role"] == "required")]


def _started(row: Mapping[str, Any]) -> list[str]:
    """The Cards that the round or Build ``row`` records started with."""
    return [str(row["card_id"])] if row["decision"] == "spawn_build" else round_lane_ids(row["evidence"])


def _opened(row: Mapping[str, Any], times: Mapping[str, tuple[Moment, Moment]]) -> Moment:
    """When ``row`` began: with the first of its Cards, else when it was recorded."""
    created = [times[i][0] for i in _started(row) if i in times]
    if not created:
        return Moment(int(parse_iso(row["ts"]).timestamp()), None)
    events = [m.event for m in created if m.event is not None]
    return Moment(min(m.second or 0 for m in created), min(events) if len(events) == len(created) else None)


def _card_times(board: sqlite3.Connection, ids: Collection[str]) -> dict[str, tuple[Moment, Moment]]:
    """``{Card id: (created, last completed)}``."""
    event = "(SELECT {}(e.id) FROM task_events e WHERE e.task_id = t.id AND e.kind = '{}')"
    return {str(r[0]): (Moment(r[1], r[2]), Moment(r[3], r[4])) for r in chunked_in_query(
        board, f"SELECT t.id, t.created_at, {event.format('MIN', 'created')}, t.completed_at, "
               f"{event.format('MAX', 'completed')} FROM tasks t WHERE t.id IN ({{placeholders}})", sorted(ids))}
