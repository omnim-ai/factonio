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
    newest_round_has_evidence, review_reports, unfinished_verify_cards, unit_builds, unit_receipts,
)
from .panel import card_targets, parse_unit_slug
from .retry_assessment import (
    AmendmentStamps, amendment_stamps, assesses_build, assessment_idempotency_key, assessment_metadata, can_assess,
    decision_effect, ledger_open_code_ids, newest_run_id, promise_approval_failures,
)
from .review_correction import FindingFacts, ReviewTarget, assessment_stamps, completed_run, delivery_target, recorded_base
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
    specialist attempts; ``rounds`` are the Workstream's ``spawn_verify`` rows and ``receipts`` its Mechanical Verification
    rows, in append order; ``spec`` is the token of `foundation.run_files.confined_document`."""

    repo: Mapping[str, Any]
    workstream: str
    unit: Optional[str]
    cards: Sequence[Mapping[str, Any]]
    runs: Mapping[Any, Any]
    rounds: Sequence[Mapping[str, Any]]
    receipts: Sequence[Mapping[str, Any]]
    mode: Optional[str]
    retries_used: int
    max_retries: Optional[int]
    spec: str


def _assessed_build(facts: RetryFacts, card: Mapping[str, Any]) -> tuple[Mapping[str, Any], int]:
    """``(Build, its round)`` that ``card`` assesses; `TermsReplaced` unless it is the Unit's newest Build and its round
    is finished, any other ``ValueError`` when ``card`` is stamped for another Repository, Workstream or Unit."""
    if assessment_stamps(card.get("body")) != (facts.repo["repo"], facts.workstream, facts.unit):
        raise ValueError(f"assessment Card {card['id']} is not stamped for this Repository, Workstream and Unit")
    builds = unit_builds(facts.cards, facts.unit)
    if not builds or not assesses_build(card, str(builds[-1]["id"])):
        raise TermsReplaced(f"assessment Card {card['id']} does not assess the Unit's newest Build")
    if not can_assess(builds[-1], unfinished=unfinished_verify_cards(facts.cards, facts.unit),
                      has_evidence=newest_round_has_evidence(facts.cards, facts.runs, facts.receipts, unit=facts.unit)):
        raise TermsReplaced(f"the round assessment Card {card['id']} read is being verified again")
    return builds[-1], len(builds)


def _delivery(facts: RetryFacts, build: Mapping[str, Any]) -> tuple[ReviewTarget, Optional[str]]:
    """``(the one Change and head ``build`` delivered, its recorded base)``; ``ValueError`` when no single one is on
    record. The base is ``None`` when the records do not settle it."""
    known = FindingFacts(facts.repo, facts.workstream, facts.unit, facts.cards, facts.runs, facts.rounds, {}, {}, {}, None)
    target = delivery_target(known, build)
    if target is None:
        raise ValueError(f"Build {build['id']} records no single Repository, Change (or branch and base) and full head")
    try:
        return target, target.base_branch or recorded_base(known, build, target, facts.rounds)
    except ValueError:
        raise ValueError(f"the recorded base of Build {build['id']}'s Change is malformed") from None


def _names_other_change(facts: RetryFacts, card_id: str, target: ReviewTarget) -> bool:
    card = next(c for c in facts.cards if str(c["id"]) == card_id)
    pr, local = card_targets(dict(card), list(facts.runs.get(card["id"]) or []))
    if pr is not None:
        return (str(pr["repo"]).lower(), pr["number"]) != (str(facts.repo["repo"]).lower(), target.pr_number)
    return local is not None and local["branch"] != target.branch


def _reviewed_head(facts: RetryFacts, build: Mapping[str, Any], target: ReviewTarget,
                   reports: Sequence[Mapping[str, Any]]) -> str:
    """The one full head the round's governing ``reports`` judged (without one: its newest Mechanical Verification
    receipt); ``ValueError`` when they name another Change or no single head."""
    if any(_names_other_change(facts, r["card_id"], target) for r in reports):
        raise ValueError(f"the round of Build {build['id']} reviewed another Change than that Build delivered")
    seen = [r["head_sha"] for r in reports] or [
        r["evidence"].get("head_sha") for r in unit_receipts(facts.receipts, facts.unit)
        if str(build["id"]) == str(r.get("card_id") or "") or r["evidence"].get("head_sha") == target.head_sha][-1:]
    if len(set(seen)) != 1 or not isinstance(seen[0], str):
        raise ValueError(f"the round of Build {build['id']} records no single reviewed head")
    return seen[0].lower()


def _round_id(facts: RetryFacts, build: Mapping[str, Any]) -> Optional[str]:
    """The recorded round that governs ``build``: its newest unsuperseded ``spawn_verify`` row, ``None`` without one."""
    return next((str(r["id"]) for r in reversed(facts.rounds) if (r.get("evidence") or {}).get("unit") == facts.unit
                 and not r.get("is_superseded") and str(r.get("card_id") or "") in ("", str(build["id"]))), None)


def retry_terms(facts: RetryFacts, card: Mapping[str, Any], choice: str) -> dict[str, Any]:
    """``{digest, reviewed}`` of the owner's ``choice`` on the finished assessment ``card``: ``reviewed`` is the exact
    scope to show and store, ``digest`` the identity of all of it with the full option evidence, budget and Specification.
    `TermsReplaced` when the assessment is stale, any other ``ValueError`` when its target cannot be proven."""
    build, number = _assessed_build(facts, card)
    target, base = _delivery(facts, build)
    reports = [r for r, lanes in round_lanes(review_reports(facts.cards, facts.runs, unit=facts.unit), number) if lanes]
    build_id, runs = str(build["id"]), facts.runs.get(card["id"])
    reviewed = {
        "effect": decision_effect(facts.mode, choice), "mode": facts.mode, "build_card_id": build_id,
        "build_run_id": completed_run(facts.runs, build)[0].get("id"), "round": number, "round_id": _round_id(facts, build),
        "review_card_ids": [r["card_id"] for r in reports],
        "change": {"pr_number": target.pr_number, "branch": target.branch, "base_branch": base, "head_sha": target.head_sha},
        "reviewed_head_sha": _reviewed_head(facts, build, target, reports)}
    raw = ["factonio-retry-terms", 1, facts.repo["slug"], facts.repo["repo"], facts.workstream, facts.unit, choice, reviewed,
           assessment_idempotency_key(facts.workstream, facts.unit, build_id), str(card["id"]), newest_run_id(runs),
           assessment_metadata(runs), ledger_open_code_ids(card.get("body")),
           [[r["card_id"], r["run_id"], r["lane"], r["verdict"], r["head_sha"]] for r in reports],
           [str(r["id"]) for r in unit_receipts(facts.receipts, facts.unit)],
           facts.retries_used, facts.max_retries, facts.spec]
    return {"digest": hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest(), "reviewed": reviewed}
