"""One recorded review decides both local publication and landing. Mechanical receipts remain separate."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..foundation.validators import is_full_sha
from ..harness.journey_receipt import (
    acceptance_receipt_errors, claims_acceptance, is_journey_receipt, journey_receipt_errors, receipt_base_ref,
)
from ..ledger import read
from ..ledger.reviews import accepted, review_acceptance_id
from ..ledger import checks, LedgerUnavailable
from ..verification.formal import validate_mechanical_verify_receipt
from ..verification.land_gate import VerifyOutcome, held_refusal
from ..verification.merge_only import freshness_problem
from ..verification.review_record import Round
from ..verification.rounds import SubjectClaim
from .absorption import exact_verified_head
from .forge import entry_checkout
from .git_ops import remote_branch_commit, verify_commit, verify_patch_continuity
from .journey_acceptance import journey_acceptances
from .merge_freshness import fresh_verify_facts, owes_fresh_verify
from .round_scope import LandingRound, landing_claim, read_landing_round


class VerificationUnavailable(VerifyOutcome):
    """A blocked decision caused by a read failure, not a stale review."""


@dataclass(frozen=True, kw_only=True)
class _PanelOutcome(VerifyOutcome):
    # The consensus is indivisible. Pin the reviewers without offering individual Card exceptions.
    panel_verdicts: Mapping[str, str]


def _verified_head_refusal(recorded: Any, *, live_head: Optional[str], allow_patch_continuity: bool,
                           cwd: Optional[Path], base_branch: Optional[str]) -> Optional[str]:
    if not is_full_sha(recorded) or not is_full_sha(live_head):
        return "The verdict head or the live PR head is not a full commit SHA; re-verify"
    verified, live = recorded.lower(), str(live_head).lower()
    if verified == live:
        return None
    mismatch = f"the verdict was recorded for head {verified[:12]} but the live PR head is {live[:12]}"
    if not allow_patch_continuity:
        return f"{mismatch}; re-verify, or pass allow_patch_continuity=True for a mechanical rebase"
    if cwd is None:
        return f"{mismatch}; patch continuity needs a registered local checkout"
    base_ref = f"origin/{base_branch}" if base_branch else None
    continuity = verify_patch_continuity(cwd, verified, live, base_ref=base_ref)
    if continuity.get("continuous") is True:
        return None
    return f"{mismatch}; patch continuity not proven: {continuity.get('reason') or continuity.get('error')}"


def _judged(review: Round) -> VerifyOutcome:
    panel = review.panel
    consensus = panel["consensus"] if panel else None
    if review.passed:
        return VerifyOutcome(None, panel_round=consensus)
    if not review.complete:
        missing = ", ".join(c.card for c in review.checks if not c.report)
        return VerifyOutcome(f"AI verification incomplete: missing a done explicit pass for {missing}.", panel_round=consensus)
    failing = {c.card: str(c.verdict) for c in review.checks if c.verdict in ("reject", "inconclusive")}
    head = review.opened.data["head"].lower()
    streams = (review.opened.stream,)
    if panel:
        why = f"Verification panel {panel['panel_id']} consensus is {consensus}: {panel['reason']}"
        if consensus not in ("reject", "inconclusive") or not failing:
            return VerifyOutcome(why, panel_round=consensus)
        return _PanelOutcome(why, panel_id=panel["panel_id"], panel_consensus=consensus, workstreams=streams,
                             panel_verdicts=failing, panel_round=consensus, round_head_sha=head)
    if not failing:
        return VerifyOutcome("No passing review for the current plan. Run Verify again.")
    first = next(iter(failing))
    return VerifyOutcome(f"Verify card {first} is done with verdict {failing[first]}", verdicts=failing,
                         workstreams=streams, round_head_sha=head)


def _move_refusal(review: Round, repo: str, change: int, head: str) -> VerifyOutcome | None:
    from ..ledger.moves import moves
    from .rebase_core import follow_updates, HeadUpdate

    updates = []
    try:
        history = moves(deciding=review.opened.stream)
    except LedgerUnavailable:
        return VerificationUnavailable("Branch history could not be read. Check the branch before landing.")
    for row in reversed(history):
        ev = row["evidence"]
        if ev.get("change_id") != change or ev.get("repo", "").lower() != repo.lower() or row["seq"] <= review.opened.seq:
            continue
        if row["pending"]:
            return VerificationUnavailable("A branch move has not been confirmed. Check the branch before landing.")
        if ev.get("pushed") is True:
            updates.append(HeadUpdate(ev["old_head_sha"], ev["new_head_sha"], row["result"] == "continuous"))
    reviewed = review.opened.data["head"]
    tip, same = follow_updates(reviewed, updates)
    if updates and (tip != head or reviewed not in same):
        return VerifyOutcome("A recorded branch move requires a fresh review. Run Verify again.")
    return None


def _unit_outcome(found: LandingRound, repo: str, change: int | str, head: str | None, base: str | None,
                  *, continuity: bool = False, cwd: Path | None = None) -> VerifyOutcome:
    if not found.readable:
        return VerificationUnavailable("Verification state could not be read; refusing to land.")
    if found.refusal or found.problem:
        return VerifyOutcome(found.refusal or found.problem)
    review = found.review
    if isinstance(change, str) and (not review or not is_full_sha(head)):
        return VerifyOutcome(f"No local verification cards found for {change} at this commit. Run Verify again.")
    if not review:
        return VerifyOutcome("Verification is incomplete: no review was recorded for this change.", untracked=True)
    data = review.opened.data
    if isinstance(change, str) and head and data["head"].lower() != head.lower():
        return VerifyOutcome(f"No local verification cards found for {change} at this commit. "
                             f"The verdict was recorded for head {data['head'][:12]} but {change} is at {head[:12]}. "
                             "Run Verify again.")
    if base and data["base"] != base:
        return VerifyOutcome(f"The review covered base {data['base']!r}, not {base!r}.")
    if continuity and isinstance(change, int) and head and head != data["head"]:
        if refusal := _move_refusal(review, repo, change, head):
            return refusal
    why = _verified_head_refusal(data["head"], live_head=head, allow_patch_continuity=continuity and review.passed,
                                 cwd=cwd, base_branch=base)
    if why:
        return VerifyOutcome(f"Verification round: {why}", round_id=data["round_id"])
    outcome = _judged(review)
    sources = [data, *(c.report.data for c in review.checks if c.report)]
    refs = sorted({str(src[k]) for src in sources for k in _RECEIPT_REF_KEYS
                   if src.get(k) is not None and not isinstance(src[k], Mapping)})
    return replace(_mechanical_verify_hold(outcome, repo, change, live_head=head, base_branch=base, refs=refs,
                                           linked_branch=data["branch"] if found.linked else None,
                                           stream=review.opened.stream, unit=data["unit"]), round_id=data["round_id"])


def verify_state_refusal(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None, claim: Optional[SubjectClaim] = None,
) -> Optional[str]:
    return verify_state_outcome(full_repo, pr_number, head_sha=head_sha, allow_patch_continuity=allow_patch_continuity,
                                cwd=cwd, base_branch=base_branch, claim=claim).refusal


def patch_pass_carries(full_repo: str, change_id: int) -> bool:
    return not owes_fresh_verify(full_repo, change_id)


def verify_state_outcome(
    full_repo: str, pr_number: int, *, head_sha: Optional[str] = None, allow_patch_continuity: bool = False,
    cwd: Optional[Path] = None, base_branch: Optional[str] = None,
    claim: Optional[SubjectClaim] = None, found: Optional[LandingRound] = None, pinned: bool = False,
) -> VerifyOutcome:
    if found is None:
        found = read_landing_round(full_repo, {"pr_number": pr_number}, claim)
    if found.readable:
        try:
            facts = fresh_verify_facts(full_repo, pr_number, found)
        except ValueError:
            return VerificationUnavailable("The merge-only Build records of this Change could not be read; refusing to merge.")
        if facts and (why := freshness_problem(facts, head_sha and head_sha.lower())):
            return VerifyOutcome(why)
    return _unit_outcome(found, full_repo, pr_number, head_sha, base_branch,
                         continuity=allow_patch_continuity and not pinned, cwd=cwd)


def exact_head_proof(full_repo: str, change_id: Any, outcome: VerifyOutcome, *, head_sha: Any,
                     base_branch: Optional[str], countersigned: bool, allow_patch_continuity: bool,
                     claim: Optional[SubjectClaim] = None) -> Optional[str]:
    proven = exact_verified_head(outcome, countersigned=countersigned, head_sha=head_sha,
                                 allow_patch_continuity=allow_patch_continuity)
    if proven is None or isinstance(change_id, bool) or not isinstance(change_id, int):
        return None
    pinned = verify_state_outcome(full_repo, change_id, head_sha=proven, base_branch=base_branch, claim=claim, pinned=True)
    if pinned.round_id != outcome.round_id:
        return None
    return exact_verified_head(pinned, countersigned=False, head_sha=proven, allow_patch_continuity=False)


_RECEIPT_REF_KEYS = ("mechanical_verify_decision_id", "mechanical_verify_receipt")


def _receipt_problem(repo: str, targets: Sequence[Any], heads: Sequence[str], base: str | None,
                     refs: Sequence[str], stream: str, unit: str | None) -> str | None:
    runs = checks.all_runs(lambda events: events[0].stream == stream or checks.names_change(events, repo, targets, heads))
    referenced = {event.id: event for event in runs if event.stream == stream and event.data["unit"] == unit}

    def passes(receipt: dict[str, Any], change: Any, head: str) -> bool:
        local = isinstance(change, str)
        return str(receipt.get("repo")).lower() == repo.lower() and validate_mechanical_verify_receipt(
            receipt, target_mode="local" if local else "pr", head_sha=head, base_branch=base,
            branch=change if local else None, pr_number=None if local else change)[0]

    for ref in refs:
        event = referenced.get(ref)
        if not event or not any(passes(event.data["receipt"], targets[-1], head) for head in heads):
            return "a Mechanical Verification receipt the round references is missing or not passing"
    for target in targets:
        for head in heads:
            for run in checks.latest(runs, repo, target, head).values():
                if not passes(run.data["receipt"], target, head):
                    return f"the latest Mechanical Verification receipt {run.id} at {head[:12]} does not pass"
    return None


def _mechanical_verify_hold(
    outcome: VerifyOutcome, full_repo: str, change_id: Any, *, linked_branch: str | None = None, live_head: Optional[str], base_branch: Optional[str],
    refs: Sequence[str], stream: str, unit: str | None,
) -> VerifyOutcome:
    if not outcome.countersignable:
        return outcome
    heads = [str(h).lower() for h in dict.fromkeys(h for h in (live_head, outcome.round_head_sha) if is_full_sha(h))]
    targets = (change_id, linked_branch) if linked_branch else (change_id,)
    result = VerifyOutcome
    try:
        why = _receipt_problem(full_repo, targets, heads, base_branch, refs, stream, unit)
    except LedgerUnavailable:
        why, result = "the Mechanical Verification receipts could not be read", VerificationUnavailable
    if why is None:
        return outcome
    return result(outcome.refusal, hold=f"A countersign never covers a Mechanical Verification failure: {why}",
                  round_head_sha=outcome.round_head_sha, panel_round=outcome.panel_round)


def review_evidence(outcome: VerifyOutcome, repo: str, head: Any, base: Any) -> dict[str, Any] | None:
    if (outcome.hold or not outcome.countersignable or not outcome.round_id or not is_full_sha(head)
            or outcome.round_head_sha != head or not base or len(outcome.workstreams) != 1):
        return None
    verdicts = outcome.panel_verdicts if isinstance(outcome, _PanelOutcome) else outcome.verdicts
    return {"repo": repo, "round_id": outcome.round_id, "head_sha": head, "base_branch": base,
            "verify_card_ids": outcome.failing_card_ids, "verdicts": dict(verdicts),
            "panel_id": outcome.panel_id, "consensus": outcome.panel_consensus}


def review_acceptance(outcome: VerifyOutcome, repo: str, head: str, base: str | None) -> str | None:
    evidence = review_evidence(outcome, repo, head, base)
    return review_acceptance_id(accepted(read(outcome.workstreams[0])).values(), evidence) if evidence else None


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


def _current_base_commit(local: bool, base_branch: Optional[str], cwd: Optional[Path]) -> Optional[str]:
    if cwd is None or not base_branch:
        return None
    try:
        return verify_commit(cwd, receipt_base_ref("local", base_branch)) if local \
            else remote_branch_commit(cwd, "origin", base_branch)
    except (OSError, subprocess.SubprocessError):
        return None


def journey_receipt_refusal(full_repo: str, change_id: Any, heads: Sequence[Any], base_branch: Optional[str],
                            cwd: Optional[Path]) -> Optional[str]:
    outcome = _journey_hold(full_repo, change_id, heads, base_branch, cwd)
    return outcome.refusal if outcome else None


def _journey_hold(full_repo: str, change_id: Any, heads: Sequence[Any], base_branch: Optional[str],
                  cwd: Optional[Path]) -> VerifyOutcome | None:
    journey: list[dict[str, Any]] = []
    valid_heads = list(dict.fromkeys(str(h).lower() for h in heads if is_full_sha(h)))
    if not valid_heads:
        return None
    try:
        runs = checks.all_runs(lambda events: checks.names_change(events, full_repo, [change_id], valid_heads))
    except (LedgerUnavailable, ValueError):
        return VerificationUnavailable(f"the Mechanical Verification receipts at {valid_heads[0][:12]} could not be read")
    for head in valid_heads:
        latest = checks.latest(runs, full_repo, change_id, head,
                               only=lambda ev: is_journey_receipt(ev) or claims_acceptance(ev))
        journey.extend(checks.summary(e) for e in latest.values())
    if not journey:
        return None
    base = _current_base_commit(isinstance(change_id, str), base_branch, cwd)
    for row in journey:
        ev = row["evidence"]
        errors = journey_receipt_errors(ev, as_of=utc_today(), base_sha=base) + acceptance_receipt_errors(
            ev, journey_acceptances(full_repo, ev.get("head_sha")) if claims_acceptance(ev) else [], base)
        if errors:
            refusal = VerifyOutcome if base else VerificationUnavailable
            return refusal(f"Mechanical Verification receipt {row['id']} cannot land: {errors[0]}")
    return None


def verify_gate(
    full_repo: str, change_id: int, *, live_head: str, allow_patch_continuity: bool, cwd: Optional[Path],
    base_branch: Optional[str], claim: Optional[SubjectClaim] = None,
) -> tuple[Optional[str], VerifyOutcome]:
    found = read_landing_round(full_repo, {"pr_number": change_id}, claim)
    round_head = found.review.opened.data["head"] if found.review else None
    if journey := _journey_hold(full_repo, change_id, [live_head, round_head], base_branch, cwd):
        return None, journey

    def judged(unit: LandingRound) -> VerifyOutcome:
        return verify_state_outcome(full_repo, change_id, head_sha=live_head, allow_patch_continuity=allow_patch_continuity,
                                    cwd=cwd, base_branch=base_branch, found=unit)

    return _every_unit(found, judged, full_repo, live_head, base_branch)


def _every_unit(found: LandingRound, judged: Callable[[LandingRound], VerifyOutcome], repo: str, head: str, base: Optional[str]
                ) -> tuple[Optional[str], VerifyOutcome]:
    """The owner's acceptance and the outcome for the Unit that lands. Every other Unit in the change needs its own pass or acceptance."""
    outcome = judged(found)
    acceptance = review_acceptance(outcome, repo, head, base)
    if outcome.refusal and not acceptance:
        return None, outcome
    for unit in found.others:
        theirs = judged(unit)
        if isinstance(theirs, VerificationUnavailable):
            return None, theirs
        if theirs.refusal and not review_acceptance(theirs, repo, head, base):
            return None, VerifyOutcome(f"{_unit_label(unit)} is in this change too, and its own review does not allow it: {theirs.refusal}")
    return acceptance, outcome


def _unit_label(found: LandingRound) -> str:
    assert found.subject
    unit = found.subject.unit
    return f"Unit {unit} of Workstream {found.subject.workstream}" if unit else f"Workstream {found.subject.workstream}"


def local_verification_refusal(full_repo: str, branch: str, sha: str, target_base: Optional[str],
                               workstream: Optional[str]) -> tuple[Optional[str], dict[str, Any]]:
    if not isinstance(full_repo, str) or not full_repo.strip() or not isinstance(branch, str) or not branch.strip() or not is_full_sha(sha):
        reason = "Invalid verification target: provide a repository, branch and full commit SHA."
        return reason, dict(verified=False, reason=reason, consensus="pending", mode="standard", panel_id=None,
                            base_branch=None, round_id=None, branch=branch, workstream=None)
    full_repo = full_repo.strip()
    found = read_landing_round(full_repo, {"branch": branch}, landing_claim(workstream))
    review = found.review
    data = review.opened.data if review else {}
    base = target_base or data.get("base")
    _, outcome = _local_units(found, full_repo, branch, sha, base)
    consensus = outcome.panel_round or ("pass" if not outcome.refusal else
                                       "reject" if "reject" in outcome.verdicts.values() else
                                       "inconclusive" if outcome.verdicts else "pending")
    return outcome.refusal, dict(verified=not outcome.refusal, reason=outcome.refusal, consensus=consensus,
                                 unreadable=isinstance(outcome, VerificationUnavailable),
                                 mode="panel" if data.get("panel_id") else "standard", panel_id=data.get("panel_id"),
                                 base_branch=data.get("base"), round_id=outcome.round_id, branch=branch,
                                 workstream=review.opened.stream if review else None)


def local_verify_outcome(full_repo: str, branch: str, sha: str, target_base: Optional[str], workstream: Optional[str],
                         claim: Optional[SubjectClaim] = None) -> VerifyOutcome:
    found = read_landing_round(full_repo, {"branch": branch}, claim or landing_claim(workstream))
    return _unit_outcome(found, full_repo, branch, sha, target_base)


def local_verify_gate(full_repo: str, branch: str, sha: str, base: Optional[str], workstream: Optional[str],
                      card_id: Optional[str] = None) -> tuple[Optional[str], VerifyOutcome]:
    if journey := _journey_hold(full_repo, branch, [sha], base, entry_checkout(get_repo(full_repo))):
        return None, journey
    found = read_landing_round(full_repo, {"branch": branch}, landing_claim(workstream, card_id))
    return _local_units(found, full_repo, branch, sha, base)


def _local_units(found: LandingRound, full_repo: str, branch: str | int, sha: str, base: Optional[str]) -> tuple[Optional[str], VerifyOutcome]:
    return _every_unit(found, lambda unit: _unit_outcome(unit, full_repo, branch, sha, base), full_repo, sha, base)


def reviews_allow_offer(repo: str, change: int | str, head: str, stream: str) -> bool:
    """The review part of a shared Inbox offer. No Git or forge reads."""
    target = {"branch": change} if isinstance(change, str) else {"pr_number": change}
    found = read_landing_round(repo, target, landing_claim(stream))
    if not found.review:
        return False
    accepted_id, outcome = _local_units(found, repo, change, head, found.review.opened.data["base"])
    return bool(accepted_id) or not held_refusal(outcome)


def local_gate_refusal(full_repo: str, branch: str, sha: str, base: Optional[str], workstream: Optional[str],
                       card_id: Optional[str]) -> Optional[str]:
    acceptance, outcome = local_verify_gate(full_repo, branch, sha, base, workstream, card_id)
    return None if acceptance else held_refusal(outcome)


def verified_workstream(status: Mapping[str, Any], branch: str) -> str | None:
    return status.get("workstream") if status.get("branch") == branch else None


def local_round_id(status: Mapping[str, Any], *, branch: str, workstream: Optional[str]) -> Optional[str]:
    if status.get("branch") != branch or workstream and status.get("workstream") != workstream:
        return None
    return status.get("round_id")
