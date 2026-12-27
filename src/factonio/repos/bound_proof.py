"""What proves a delivery of a bound Workstream (`verification.delivery_target`), read-only: a Unit's local round, or for the
combined release the one Verify round that governs its upstream Change now and the specialist review of a commit.

The combined local round counts for the Change only when it is the one that the first recorded publication of the Change
carried; publishing again never replaces it. Any round of the Change itself takes its place for good, whatever it says."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..foundation.validators import is_full_sha
from ..verification.delivery_target import DeliveryRefused, DeliveryRoute, VerifyStage, route_problem
from ..verification.land_gate import SPECIALIST_CLEAR_STATES, held_refusal, verify_facts
from ..verification.rounds import SubjectClaim
from .publish_verify import (
    bound_round_problem, failing_receipt, journey_receipt_refusal, rigor_problem, round_proof, round_refusal, unit_proof,
    verify_state_outcome,
)
from .round_scope import LandingRound, read_landing_round, read_later_round
from .specialist_gate import review_applies, specialist_review

UPSTREAM_REMOTE = "origin"  # registration holds it to exactly the upstream Repository
UNPROVEN = {"verify_state": "missing", "rigor": "standard", "panel_consensus": "none"}


class Proven(NamedTuple):
    """``refusal``: why nothing is proven (``None``: it is); ``head``: the commit the proof is about; ``record``: what a
    landing records of it; ``facts``: the Verify facts `land_authorization` decides on when there is no ``refusal``;
    ``opened``: the combined round of a release, while that governs."""

    refusal: Optional[str]
    head: str
    record: dict[str, Any]
    facts: Mapping[str, str]
    opened: Optional[str] = None


def unit_evidence(route: DeliveryRoute, sha: str, *, moved_base: bool = False, landing: Optional[Path] = None,
                  upstream_tip: Optional[str] = None, merged_on: Optional[date] = None) -> tuple[Optional[str], dict[str, Any]]:
    """`unit_proof` of the source branch of ``route`` at ``sha``. ``landing`` (the checkout) or ``upstream_tip`` (the upstream base
    commit now, for publishing a release) also asks for no stale journey receipt at ``sha``, with ``merged_on`` as in
    `release_hold`."""
    source, base = str(route.source_branch), str(route.base_branch)
    refusal, proof = unit_proof(route.registered_repo, source, sha, base, str(route.workstream), moved_base=moved_base)
    if refusal is None and (landing is not None or upstream_tip is not None):
        refusal = journey_receipt_refusal(route.registered_repo, source, [sha], base, landing, base_sha=upstream_tip,
                                          merged_on=merged_on)
    return refusal, proof


def owed_review(route: DeliveryRoute, target: Mapping[str, Any], head: str, proof: Mapping[str, Any],
                result: dict[str, Any]) -> tuple[str, str]:
    """``(state, reason)`` of the specialist review delivering exactly ``head`` owes, of the round of ``proof``; kept in
    ``result`` when one applies. A Unit owes none: those judge the combined branch."""
    if route.stage != "release":
        return "not_applicable", ""
    review = specialist_review(route.registered_repo, target, live_head=head, target_base=route.base_branch,
                               verify_round_id=proof.get("round_id"), claim=SubjectClaim(route.workstream))
    if review_applies(review):
        result["specialist_review"] = review
    return review["state"], str(review["reason"])


def governing_round(route: DeliveryRoute, change: int, publication: Mapping[str, Any]
                    ) -> tuple[LandingRound, str, Optional[str]]:
    """The round that governs upstream ``change``, the commit it is about and the base commit it was verified against;
    without a round, the commits of ``publication``. `DeliveryRefused` as `release_proof`."""
    found = _readable(read_landing_round(route.registered_repo, {"pr_number": change}, SubjectClaim(route.workstream)))
    recorded = publication if found.row is None else found.row["evidence"]
    head = recorded.get("head_sha")
    return found, str(head if is_full_sha(head) else publication.get("head_sha")).lower(), recorded.get("base_sha")


def release_proof(entry: Mapping[str, Any], route: DeliveryRoute, change: int, publication: Mapping[str, Any],
                  base: Optional[str], merged_on: Optional[date] = None) -> Proven:
    """The proof of upstream ``change`` of ``route``, recorded by ``publication``. No countersigned rejection counts, as for
    a Unit: a release needs a round that passes. ``base`` and ``merged_on`` as in `release_hold`. `DeliveryRefused`
    (``state_unknown``) when the records cannot be read."""
    repo = route.registered_repo
    found, head, _ = governing_round(route, change, publication)
    opened = str(found.row["id"]) if found.row is not None and found.linked else None
    refusal = _round_problem(entry, route, found, head) or release_hold(route, change, head, opened, base, merged_on)
    if refusal is None:
        outcome = verify_state_outcome(repo, change, head_sha=head, base_branch=route.base_branch, found=found, pinned=True)
        refusal = held_refusal(outcome)
    if refusal is not None or found.row is None:
        return Proven(refusal, head, {}, UNPROVEN)
    return Proven(None, head, round_proof(found.row), verify_facts(outcome, countersigned=False), opened)


def _readable(found: LandingRound) -> LandingRound:
    if not found.readable:
        raise DeliveryRefused("state_unknown", "state_unknown: the Verification records cannot be read")
    return found


def release_hold(route: DeliveryRoute, change: int, head: str, opened: Optional[str], base: Optional[str],
                 merged_on: Optional[date] = None) -> Optional[str]:
    """What recorded at ``head`` holds the release although its governing round passes: a failing Mechanical Verification or
    a journey receipt that is stale against ``base``, the upstream base commit, or whose ceiling expired: today, or before
    ``merged_on``, the UTC day it merged.
    While the combined round ``opened`` governs, those of the integration branch count too, and so does a later combined round
    of ``head`` that does not pass."""
    repo, base_branch, branch = route.registered_repo, route.base_branch, str(route.source_branch)
    failing = failing_receipt(repo, change, head, base_branch)
    if failing is None and opened is not None:
        stage = VerifyStage("combined", route.binding_revision, base_branch)
        failing = failing_receipt(repo, branch, head, base_branch, (str(route.workstream), None, stage))
    named: tuple[Any, ...] = (change,) if opened is None else (change, branch)
    stale = (journey_receipt_refusal(repo, name, [head], base_branch, None, base_sha=base, merged_on=merged_on) for name in named)
    return failing or next(filter(None, stale), None) or (None if opened is None else _later_problem(route, head, opened))


def _later_problem(route: DeliveryRoute, head: str, opened: str) -> Optional[str]:
    """Why the newest combined round of ``head`` recorded after ``opened`` does not pass, its required specialists included
    (``None``: it does, or there is none). It never proves the Change, but no pass is used past its rejection."""
    target = {"branch": str(route.source_branch)}
    found = _readable(read_later_round(route.registered_repo, target, SubjectClaim(route.workstream), opened, head))
    row = found.row
    if found.refusal or found.problem or row is None:
        return found.refusal or found.problem
    state, blocked = owed_review(route, target, head, {"round_id": str(row["id"])}, {})
    why = round_refusal(row, found.cards, head) or (None if state in SPECIALIST_CLEAR_STATES else blocked)
    return None if why is None else f"the later combined Verify round {row['id']} of this commit does not pass: {why}"


def _round_problem(entry: Mapping[str, Any], route: DeliveryRoute, found: LandingRound, head: str) -> Optional[str]:
    """Why the governing round is not one of this release: the combined round that opened it, or a round of the Change itself,
    each under the current integration binding, for the same base and at the Repository's rigor."""
    if found.row is None:
        return found.refusal or found.problem or "no Verify round of this Change counts, nor the one that opened it; verify the Change"
    evidence, name = found.row["evidence"], f"Verify round {found.row['id']}"
    stage = VerifyStage("combined" if found.linked else "direct", route.binding_revision, route.base_branch,
                        evidence.get("base_sha"))
    # A round from before bindings were recorded was direct, and names no binding: it cannot be of the current one.
    why = route_problem({**evidence, "stage": evidence.get("stage") or "direct"}, stage)
    if why is None and evidence.get("base_branch") not in (None, route.base_branch):
        why = "it reviewed another base branch"
    if why is not None:
        return f"{name} does not count: {why}; run Verify again"
    if not found.linked:
        return rigor_problem(entry, evidence)
    return bound_round_problem(entry, str(route.source_branch), head, str(route.workstream), evidence, stage)
