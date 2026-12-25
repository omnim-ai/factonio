"""The one read behind publish previews (#473): what each Unit of a Workstream delivered and which exact revisions passed
verification, by the rules Publish and the Merge Gate apply themselves (`repos.publish_verify`, `repos.specialist_gate`).

Both stores are read once, in one snapshot each, however many reviews, Units or rounds there are, and every target is judged
over that. Nothing here is written, and no summary of the board decides what counts as verified.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..config.config import list_repos
from ..foundation.store_kanban import query_workstream_cards
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import contains_holdout_reference, trail_phase_filter_values
from ..projections import specialists
from ..repos import change_verification_refusal, local_round_id, local_verification_refusal
from ..repos.build_records import readable_handoffs, recorded_target
from ..repos.rebase_provenance import UPDATE_DECISIONS, RebaseRequest, follow_updates, recorded_updates
from ..repos.roster_index import repo_spellings
from ..repos.round_scope import ROUND_DECISIONS, LandingRound, verify_cards_on
from ..trail import merge_only_rows_on, rows_in_append_order_on
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.panel import local_target_from_body, parse_unit_slug
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from ..verification.pause import build_handoff, card_phase
from ..verification.preview import Candidate, Review, UnitRef, Verified
from ..verification.rounds import SubjectClaim
from ..verification.verify_facts import VerifyFacts
from .preview_target import Proof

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
    Change since; none when its handoff names no exact one."""

    build: str
    targets: tuple[Target, ...]


class Evidence(NamedTuple):
    """One Workstream. ``known``: the board has a Card of it; ``archived``: only archived ones. ``builds``: Card id -> its
    place in creation order. ``newest``: what each Unit delivered last. ``proofs``: ``None`` for what could not be judged."""

    known: bool = False
    archived: bool = False
    builds: Mapping[str, int] = {}
    newest: Mapping[UnitRef, Delivery] = {}
    verified: Mapping[UnitRef, Verified] = {}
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
    rows = [] if trail is None else rows_in_append_order_on(trail, (*ROUND_DECISIONS, *UPDATE_DECISIONS))
    order = {str(c["id"]): at for at, c in enumerate(cards)}
    registry = list_repos()
    history = _deliveries(workstream, cards, runs, rows, registry)
    newest = {ref: found[-1] for ref, found in history.items()}
    newer = {r.ref: _since(history.get(r.ref, []), r, order) for r in reviews}
    judged = [*newest.values(), *(d for found in newer.values() for d in found)]
    pins = [_pinned(registry.get(r.ref.repo), a.candidate) for r in reviews for a in r.attempts]
    wanted = list(dict.fromkeys([*pins, *(t for d in judged for t in d.targets)]))
    facts = _facts(workstream, cards, runs, rows, board, trail, changes=any(t.number is not None for t in wanted))
    proofs = _proofs(wanted, facts, registry, board, trail)
    verified = {ref: v for ref, found in newer.items() if (v := _newest_verified(found, proofs)) is not None}
    return Evidence(bool(cards), bool(cards) and all(c["status"] == "archived" for c in cards), order, newest, verified,
                    proofs, rows)


def _facts(workstream: str, cards: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], rows: list[dict[str, Any]],
           board: sqlite3.Connection, trail: Optional[sqlite3.Connection], *, changes: bool) -> VerifyFacts:
    local: dict[str, list[dict[str, Any]]] = {}
    for card in cards:
        target = local_target_from_body(card.get("body")) if card["status"] != "archived" else None
        if target is not None:
            local.setdefault(target["branch"], []).append(card)
    rounds = [r for r in rows if r["decision"] == "spawn_verify" and r["workstream"] == workstream
              and r["phase"] in trail_phase_filter_values("verify")]
    rounds.sort(key=lambda r: (str(r["ts"]), r["seq"]), reverse=True)
    if not changes:
        return VerifyFacts(workstream, cards, runs, local, rounds, rows)
    try:
        merge_only: Optional[list[dict[str, Any]]] = [] if trail is None else merge_only_rows_on(trail)
    except ValueError:  # one unreadable record withholds the proof of every Change, not of a local branch
        merge_only = None
    return VerifyFacts(workstream, cards, runs, local, rounds, rows, merge_only, verify_cards_on(board))


# --- what was delivered ------------------------------------------------------------------------------------------


def _deliveries(workstream: str, cards: Iterable[Mapping[str, Any]], runs: Mapping[str, list[dict[str, Any]]],
                rows: Sequence[Mapping[str, Any]], registry: Registry) -> dict[UnitRef, list[Delivery]]:
    """Every finished Build on the board by the Unit it belongs to, oldest first."""
    found: dict[UnitRef, list[Delivery]] = {}
    for card in cards:
        if card["status"] != "done" or card_phase(card) != "build":
            continue
        try:
            ref, delivery = _delivery(workstream, card, runs.get(str(card["id"])) or [], rows, registry)
        except (TypeError, ValueError):  # a malformed handoff names no revision and no Unit
            continue
        if ref is not None:
            found.setdefault(ref, []).append(delivery)
    return found


def _delivery(workstream: str, card: Mapping[str, Any], runs: list[dict[str, Any]], rows: Sequence[Mapping[str, Any]],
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
    return ref, Delivery(build, _targets(workstream, build, unit, entry, handoff, target, rows))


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
             target: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> tuple[Target, ...]:
    repo, head = str(entry["repo"]), str(target.get("head_sha") or "")
    if not is_full_sha(head) or str(handoff.get("head_sha") or "").strip().lower() != head:
        return ()
    number, branch = target["pr_number"], target["branch"]
    if number is None:
        return (Target(repo, branch, None, head, target["base_branch"]),) \
            if branch and not contains_holdout_reference(branch) else ()
    updates = recorded_updates(RebaseRequest(repo, number, workstream, build, head), entry, rows)
    tip, same = follow_updates(head, updates)
    return tuple(Target(repo, None, number, sha, unit=unit) for sha in dict.fromkeys((tip, *same, head)))


def _since(history: list[Delivery], review: Review, order: Mapping[str, int]) -> list[Delivery]:
    """What was delivered from the oldest known attempt of ``review`` on: all that may replace any of them."""
    known = [order[a.candidate.build] for a in review.attempts if a.candidate.build in order]
    return [d for d in history if order[d.build] >= min(known)] if known else []


def _newest_verified(history: list[Delivery], proofs: Mapping[Target, Optional[Proof]]) -> Optional[Verified]:
    for delivery in reversed(history):
        for t in delivery.targets:
            proof = proofs.get(t)
            if proof is not None and proof.verified and proof.cleared:
                return Verified(delivery.build, t.branch, t.head_sha)
    return None


# --- what was verified -------------------------------------------------------------------------------------------


def _proofs(wanted: Sequence[Target], facts: VerifyFacts, registry: Registry, board: sqlite3.Connection,
            trail: Optional[sqlite3.Connection]) -> dict[Target, Optional[Proof]]:
    """The `Proof` of every ``wanted`` target: Publish's own verification rule or the Merge Gate's for a Change, then one
    read of the required specialist reviews of them all, each bound to the round that decided."""
    judged: dict[Target, tuple[bool, Optional[str]]] = {}
    requests: dict[str, dict[str, Any]] = {}
    for at, target in enumerate(wanted):
        try:
            verified, base, bound = _judge(target, facts)
        except _FAULTS:
            continue
        judged[target] = verified, base
        requests[str(at)] = {"repo": target.repo, "live_head": target.head_sha, "target_base": base, **bound}
    reviews = specialists.decide({facts.workstream: requests}, registry, trail_conn=trail, kanban_conn=board)[facts.workstream]
    return {t: Proof(judged[t][0], reviews[str(at)]["state"] in SPECIALIST_CLEAR_STATES, judged[t][1])
            if t in judged else None for at, t in enumerate(wanted)}


def _judge(t: Target, facts: VerifyFacts) -> tuple[bool, Optional[str], dict[str, Any]]:
    """``(verified, base, what its specialist review is bound to)``."""
    if t.number is not None:
        refusal, found = _change_refusal(t, facts)
        base = None if found.row is None else found.row["evidence"].get("base_branch")
        return refusal is None, base, {"target": {"pr_number": t.number}, "found": found}
    assert t.branch is not None
    refusal, status = local_verification_refusal(t.repo, t.branch, t.head_sha, t.base, facts.workstream, facts=facts)
    base = t.base or status.get("base_branch")  # a Build that named no base is published onto its one verified base
    verified = status.get("verified") is True and (t.base is None or refusal is None)
    return verified, base, {"target": {"branch": t.branch}, "verify_round_id": local_round_id(
        status, branch=t.branch, workstream=facts.workstream, facts=facts)}


def _change_refusal(t: Target, facts: VerifyFacts) -> tuple[Optional[str], LandingRound]:
    """`change_verification_refusal` for the Build's own Unit. Checks that carry no Unit stamp count too, those of another
    Unit never do."""
    assert t.number is not None
    refusal, found = change_verification_refusal(t.repo, t.number, t.head_sha, SubjectClaim(facts.workstream, unit=t.unit),
                                                 facts)
    if refusal is None or t.unit is None:
        return refusal, found
    legacy, unstamped = change_verification_refusal(t.repo, t.number, t.head_sha, SubjectClaim(facts.workstream), facts)
    return (legacy, unstamped) if unstamped.subject is not None and unstamped.subject.unit is None else (refusal, found)
