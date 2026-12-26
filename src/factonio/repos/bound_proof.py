"""What proves a delivery of a bound Workstream (`verification.delivery_target`), read-only: a Unit's local round, or for the
combined release the one Verify round that governs its upstream Change now and the specialist review of a commit.

The combined local round counts for the Change only through the recorded publication that opened it from the fork at
exactly that round's commit. Any later round of the Change itself takes its place, whatever it says."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..foundation.validators import is_full_sha
from ..verification.delivery_target import DeliveryRefused, DeliveryRoute, VerifyStage, route_problem
from ..verification.land_gate import held_refusal, verify_facts
from ..verification.rounds import SubjectClaim
from .publish_verify import (
    bound_round_problem, journey_receipt_refusal, rigor_problem, round_proof, unit_proof, verify_state_outcome,
)
from .round_scope import LandingRound, read_landing_round
from .specialist_gate import review_applies, specialist_review

UPSTREAM_REMOTE = "origin"  # registration holds it to exactly the upstream Repository
UNPROVEN = {"verify_state": "missing", "rigor": "standard", "panel_consensus": "none"}


class Proven(NamedTuple):
    """``refusal``: why nothing is proven (``None``: it is); ``head``: the commit the proof is about; ``record``: what a
    landing records of it; ``facts``: the Verify facts `land_authorization` decides on when there is no ``refusal``."""

    refusal: Optional[str]
    head: str
    record: dict[str, Any]
    facts: Mapping[str, str]


def unit_evidence(route: DeliveryRoute, sha: str, *, moved_base: bool = False, landing: Optional[Path] = None
                  ) -> tuple[Optional[str], dict[str, Any]]:
    """`unit_proof` of the Unit of ``route`` at ``sha``. ``landing`` (the checkout) also asks for what only a landing owes: no
    stale journey receipt at ``sha``."""
    source, base = str(route.source_branch), str(route.base_branch)
    refusal, proof = unit_proof(route.registered_repo, source, sha, base, str(route.workstream), moved_base=moved_base)
    if refusal is None and landing is not None:
        refusal = journey_receipt_refusal(route.registered_repo, source, [sha], base, landing)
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


def release_proof(entry: Mapping[str, Any], route: DeliveryRoute, change: int, publication: Mapping[str, Any], cwd: Path
                  ) -> Proven:
    """The proof of upstream ``change`` of ``route``, opened by ``publication``. No countersigned rejection counts, as for a
    Unit: a release needs a round that passes. `DeliveryRefused` (``state_unknown``) when the records cannot be read."""
    repo, base = route.registered_repo, str(route.base_branch)
    found = read_landing_round(repo, {"pr_number": change}, SubjectClaim(route.workstream))
    if not found.readable:
        raise DeliveryRefused("state_unknown", "state_unknown: the Verification records cannot be read")
    recorded = {} if found.row is None else found.row["evidence"].get("head_sha")
    head = str(recorded if is_full_sha(recorded) else publication.get("head_sha")).lower()
    refusal = _round_problem(entry, route, found, publication, head) or stale_release_journey(route, change, head, cwd)
    if refusal is None:
        outcome = verify_state_outcome(repo, change, head_sha=head, base_branch=base, found=found, pinned=True)
        refusal = held_refusal(outcome)
    if refusal is not None or found.row is None:
        return Proven(refusal, head, {}, UNPROVEN)
    return Proven(None, head, round_proof(found.row), verify_facts(outcome, countersigned=False))


def stale_release_journey(route: DeliveryRoute, change: int, head: str, cwd: Path) -> Optional[str]:
    """`journey_receipt_refusal` at ``head``, under the Change and under its branch, which was judged before it was opened."""
    return next(filter(None, (journey_receipt_refusal(route.registered_repo, named, [head], route.base_branch, cwd)
                              for named in (change, str(route.source_branch)))), None)


def _round_problem(entry: Mapping[str, Any], route: DeliveryRoute, found: LandingRound, publication: Mapping[str, Any],
                   head: str) -> Optional[str]:
    """Why the governing round is not one of this release: the combined round of exactly the published commit, or a round of
    the Change itself, each under the current integration binding, for the same base and at the Repository's rigor."""
    if found.row is None:
        return found.refusal or found.problem or "no Verify round is recorded for this release"
    evidence, name = found.row["evidence"], f"Verify round {found.row['id']}"
    stage = VerifyStage("combined" if found.linked else "direct", route.binding_revision, route.base_branch,
                        evidence.get("base_sha"))
    why = route_problem(evidence, stage)
    if why is None and evidence.get("base_branch") not in (None, route.base_branch):
        why = "it reviewed another base branch"
    if why is not None:
        return f"{name} does not count: {why}; run Verify again"
    if not found.linked:
        return rigor_problem(entry, evidence)
    if (evidence.get("branch"), head) != (route.source_branch, str(publication.get("head_sha")).lower()):
        return f"{name} judged another commit than the published one; publish the release again, or verify the Change"
    return bound_round_problem(entry, str(route.source_branch), head, str(route.workstream), evidence, stage)
