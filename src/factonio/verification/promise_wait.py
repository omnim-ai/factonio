"""What an owner decision confirmed in Desktop is bound to at a Retry limit (Pure Core, zero I/O). The rules are
`retry_assessment`'s.

- **Promise approval** (`promise_pins`): the exact question the amendment Card is blocked on, so an approval given for one
  wait never reaches the next.
- **Reviewed Retry decision** (`retry_terms`): everything one choice was offered on, as one digest. It is an identity to
  compare under the append lock, never a permission: `retry_assessment` still decides whether the choice can be recorded.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from .findings_ledger import (
    BUILT_IN_LANES, newest_round_has_evidence, repair_saw, review_reports, unfinished_verify_cards, unit_builds, unit_receipts,
)
from .panel import parse_unit_slug, verdict_bucket
from .retry_assessment import (
    AmendmentStamps, amendment_stamps, assesses_build, assessment_idempotency_key, assessment_metadata, can_assess,
    decision_effect, ledger_open_code_ids, newest_run_id, promise_approval_failures,
)
from .review_correction import (
    FindingFacts, ReviewTarget, assessment_stamps, base_record_ids, completed_run, contradicts_target, delivery_target,
    recorded_base, stamped_for,
)
from .rounds import round_lanes


def awaits_reply(card: Mapping[str, Any]) -> bool:
    """Whether ``card`` waits for the owner's reply: ``blocked`` or ``triage`` with a needs-input block."""
    return card.get("status") in ("blocked", "triage") and card.get("block_kind") == "needs_input"


def wait_digest(board: str, workstream: str, unit: Optional[str], card_id: str, stamps: AmendmentStamps,
                run_id: Optional[int], event: Mapping[str, Any]) -> str:
    """The opaque identity of one wait: the board, Card, newest run, blocking episode with its question, and the
    amendment."""
    raw = ["factonio-promise-wait", 1, board, workstream, unit, card_id, list(stamps), run_id, event.get("id"),
           event.get("run_id"), event.get("kind"), event.get("payload")]
    return hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()


def promise_pins(card: Optional[Mapping[str, Any]], *, repo: Mapping[str, Any], workstream: str, board: str,
                 run_id: Optional[int], event: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The pins of the promise approval ``card`` can take now, ``None`` when it can take none: it must await the owner's
    reply in a known block and carry one valid original promise stamp for ``repo`` and ``workstream``."""
    if card is None or event is None or not awaits_reply(card):
        return None
    unit, stamps = parse_unit_slug(card.get("body")), amendment_stamps(card.get("body"))[1]
    if stamps is None or stamps.digest is None or promise_approval_failures(
            card, repo_full=str(repo["repo"]), workstream=workstream, unit=unit):
        return None
    card_id = str(card["id"])
    return {"repo": str(repo["slug"]), "workstream": workstream, "unit": unit, "amendment_card_id": card_id,
            "reason": stamps.reason, "promise_digest": stamps.digest,
            "wait_digest": wait_digest(board, workstream, unit, card_id, stamps, run_id, event)}


# --- The terms of a reviewed Retry decision ------------------------------------------------------------------------------


class TermsReplaced(ValueError):
    """The assessment no longer describes the Unit's newest finished round, so terms reviewed on it are stale."""


class RetryFacts(NamedTuple):
    """One read of what a Unit's Retry choices rest on. ``cards`` carry their ``parents`` and leave out replaced
    specialist attempts; ``rounds`` are the Workstream's ``spawn_verify`` rows, ``receipts`` its Mechanical Verification rows
    and ``bases`` the `review_correction.BASE_DECISIONS` rows of every Workstream (a landing or restack may be recorded
    outside this one), in append order; ``spec`` is the token of `foundation.run_files.confined_document`."""

    repo: Mapping[str, Any]
    workstream: str
    unit: Optional[str]
    cards: Sequence[Mapping[str, Any]]
    runs: Mapping[Any, Any]
    rounds: Sequence[Mapping[str, Any]]
    receipts: Sequence[Mapping[str, Any]]
    bases: Sequence[Mapping[str, Any]]
    mode: Optional[str]
    retries_used: int
    max_retries: Optional[int]
    spec: str


def _assessed_build(facts: RetryFacts, card: Mapping[str, Any]) -> tuple[Mapping[str, Any], int]:
    """``(Build, its round)`` that ``card`` assesses; `TermsReplaced` unless it is the Unit's newest Build and its round
    is finished, any other ``ValueError`` when ``card`` is stamped for another Repository, Workstream or Unit."""
    if assessment_stamps(card.get("body")) != (facts.repo["repo"], facts.workstream, facts.unit) \
            or not stamped_for(card.get("body"), facts.unit):
        raise ValueError(f"assessment Card {card['id']} is not stamped for this Repository, Workstream and Unit")
    builds = unit_builds(facts.cards, facts.unit)
    if not builds or not assesses_build(card, str(builds[-1]["id"])):
        raise TermsReplaced(f"assessment Card {card['id']} does not assess the Unit's newest Build")
    if not can_assess(builds[-1], unfinished=unfinished_verify_cards(facts.cards, facts.unit),
                      has_evidence=newest_round_has_evidence(facts.cards, facts.runs, facts.receipts, unit=facts.unit)):
        raise TermsReplaced(f"the round assessment Card {card['id']} read is being verified again")
    return builds[-1], len(builds)


def _known(facts: RetryFacts) -> FindingFacts:
    return FindingFacts(facts.repo, facts.workstream, facts.unit, facts.cards, facts.runs, facts.rounds, {}, {}, {}, None)


def _delivery(facts: RetryFacts, build: Mapping[str, Any]) -> tuple[ReviewTarget, Optional[str], list[str]]:
    """``(the one Change and head ``build`` delivered, its recorded base, the ids of the rows stating that base)``;
    ``ValueError`` when no single one is on record. The base is ``None`` when the records do not settle it."""
    known = _known(facts)
    target = delivery_target(known, build)
    if target is None or contradicts_target(known, build, completed_run(facts.runs, build)[1], target):
        raise ValueError(f"Build {build['id']} records no single Repository, Change (or branch and base) and full head")
    try:
        return target, target.base_branch or recorded_base(known, build, target, facts.bases), \
            base_record_ids(known, build, target, facts.bases)
    except ValueError:
        raise ValueError(f"the recorded base of Build {build['id']}'s Change is malformed") from None


def _round_row(facts: RetryFacts, build: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The recorded round that governs ``build``: its newest unsuperseded ``spawn_verify`` row, ``None`` without one. A
    round of a merge-only Build, which ``cards`` leaves out, reviewed the same work at its merged head."""
    older = {str(b["id"]) for b in unit_builds(facts.cards, facts.unit)} - {str(build["id"])}
    return next((r for r in reversed(facts.rounds) if (r.get("evidence") or {}).get("unit") == facts.unit
                 and not r.get("is_superseded") and str(r.get("card_id") or "") not in older), None)


def _reviewed_head(facts: RetryFacts, build: Mapping[str, Any], target: ReviewTarget, base: Optional[str],
                   reports: Sequence[Mapping[str, Any]], row: Optional[Mapping[str, Any]]) -> str:
    """The one full head the round's governing ``reports`` judged (without one: its newest Mechanical Verification
    receipt); ``ValueError`` when they or the recorded round ``row`` name no single head or contradict ``target`` or its
    settled ``base``."""
    receipts = [] if reports else [
        r["evidence"] for r in unit_receipts(facts.receipts, facts.unit)
        if str(build["id"]) == str(r.get("card_id") or "") or r["evidence"].get("head_sha") == target.head_sha][-1:]
    seen = {r["head_sha"] for r in reports} | {r.get("head_sha") for r in receipts}
    head = seen.pop() if len(seen) == 1 else None
    if not isinstance(head, str):
        raise ValueError(f"the round of Build {build['id']} records no single reviewed head")
    known, reviewed = _known(facts), target._replace(head_sha=head.lower())
    cards = {str(c["id"]): c for c in facts.cards}
    claims = [*((cards[r["card_id"]], r["metadata"]) for r in reports), *(({}, r) for r in receipts),
              ({}, {} if row is None else row["evidence"])]
    if any(contradicts_target(known, card, said, reviewed) for card, said in claims) \
            or len({base, *(said.get("base_branch") for _, said in claims)} - {None}) > 1:
        raise ValueError(f"the round of Build {build['id']} does not name exactly the target that Build delivered")
    return reviewed.head_sha


def retry_terms(facts: RetryFacts, card: Mapping[str, Any], choice: str) -> dict[str, Any]:
    """``{digest, reviewed, reports, assessed}`` of the owner's ``choice`` on the finished assessment ``card``: ``reviewed`` is the
    exact scope to show and store, ``digest`` the identity of all of it with the full option evidence, budget and
    Specification, ``reports`` the governing `review_reports` behind it (required specialists have their own
    ``lane``) and ``assessed`` whether ``card`` read the very built-in runs that did not pass (`repair_saw`; a check run again
    since is another review). Neither is stored.
    `TermsReplaced` when the assessment is stale, any other ``ValueError`` when its target cannot be proven.

    The round's evidence is every review the assessment's ledger lists. A specialist ruling keeps its own gate: no Retry
    choice accepts or clears one."""
    build, number = _assessed_build(facts, card)
    target, base, base_records = _delivery(facts, build)
    row = _round_row(facts, build)
    reports = [r for r, lanes in round_lanes(review_reports(facts.cards, facts.runs, unit=facts.unit), number) if lanes]
    build_id, runs = str(build["id"]), facts.runs.get(card["id"])
    reviewed = {
        "effect": decision_effect(facts.mode, choice), "mode": facts.mode, "build_card_id": build_id,
        "build_run_id": completed_run(facts.runs, build)[0].get("id"), "round": number,
        "round_id": None if row is None else str(row["id"]),
        "review_card_ids": [r["card_id"] for r in reports],
        "change": {"pr_number": target.pr_number, "branch": target.branch, "base_branch": base, "head_sha": target.head_sha},
        "reviewed_head_sha": _reviewed_head(facts, build, target, base, reports, row)}
    raw = ["factonio-retry-terms", 1, facts.repo["slug"], facts.repo["repo"], facts.workstream, facts.unit, choice, reviewed,
           assessment_idempotency_key(facts.workstream, facts.unit, build_id), str(card["id"]), newest_run_id(runs),
           assessment_metadata(runs), ledger_open_code_ids(card.get("body")),
           [[r["card_id"], r["run_id"], r["lane"], r["verdict"], r["head_sha"]] for r in reports],
           [str(r["id"]) for r in unit_receipts(facts.receipts, facts.unit)],
           base_records, facts.retries_used, facts.max_retries, facts.spec]
    return {"digest": hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest(), "reviewed": reviewed,
            "reports": reports, "assessed": all(repair_saw(card, runs or (), r, f"{r['card_id']}#1") for r in reports
                                                if r["lane"] in BUILT_IN_LANES and verdict_bucket(r["verdict"]) != "pass")}
