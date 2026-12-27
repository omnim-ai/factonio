"""What an owner decision confirmed in Desktop is bound to at a Retry limit (Pure Core, zero I/O). The rules are
`retry_assessment`'s.

- **Promise approval** (`promise_pins`): the exact question the amendment Card is blocked on, so an approval given for one
  wait never reaches the next.
- **Reviewed Retry decision** (`retry_terms`): everything one choice was offered on, as one digest. It is an identity to
  compare under the append lock, never a permission: `retry_assessment` still decides whether the choice can be recorded.
- **What the assessed round came to** (`judge`), and whether its assessment read those reviews. A Verdict list alone proves no
  result: a check that ended without one leaves no report, so every check the governing Panel or the recorded round expects
  is counted, and so is a newer check or run that ended without one. Neither a gate nor a permission.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from .findings_ledger import (
    BUILT_IN_LANES, EVIDENCE_HEADING, card_lane, newest_round_has_evidence, review_reports, unfinished_verify_cards,
    unit_builds as unit_builds,
    unit_cards, unit_receipts,
)
from .panel import aggregate_panel_verdicts, classify_phase_from_card, parse_panel_tag, parse_unit_slug, verdict_bucket
from .retry_assessment import (
    AmendmentStamps, amendment_stamps, assesses_build, assessment_idempotency_key, assessment_metadata, can_assess,
    decision_effect, ledger_open_code_ids, newest_run_id, promise_approval_failures,
)
from .review_correction import (
    FindingFacts, ReviewTarget, assessment_stamps, base_record_ids, completed_run, contradicts_target, delivery_target,
    lane_cards, recorded_base, stamped_for,
)
from .rounds import board_order, round_lanes, unit_rounds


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


# --- What the assessed round came to -----------------------------------------------------------------------------------

Report = Mapping[str, Any]
Governing = Sequence[tuple[Report, frozenset[str]]]  # `rounds.round_lanes` without the replaced reports
_SOURCE_RE = re.compile(r'^- source: Card `([^`\n]+)`, run "([^"\n]+)"', re.MULTILINE)


class Judged(NamedTuple):
    result: str  # ``reject``, ``inconclusive``, ``pass`` or ``none`` (no review recorded a result)
    complete: bool  # every expected built-in check recorded a Verdict, and no newer check or run ended without one
    specialist: bool  # only required specialists stand against the round: the built-in checks do not
    read: bool  # the assessment read the very runs that decide


def assessment_read(card: Mapping[str, Any], report: Report) -> bool:
    """Did assessment ``card`` read the run ``report`` selects now? The evidence in its body names the run of each finding
    it lists. A Card it does not name counts only when that run ended before the assessment was created; without both
    times nothing is proven."""
    evidence = str(card.get("body")).rpartition(f"\n{EVIDENCE_HEADING}\n")[2]
    named = _SOURCE_RE.findall(evidence)
    if any(card_id == report["card_id"] for card_id, _ in named):
        return (report["card_id"], str(report["run_id"])) in named
    made, ended = card.get("created_at"), report["run"].get("ended_at")
    return type(made) in (int, float) and type(ended) in (int, float) and ended < made


def _roster(cards: Sequence[Mapping[str, Any]], unit: Optional[str], number: int) -> list[dict[str, Any]]:
    """The built-in checks of the Unit's round ``number`` in Card order, with or without a Verdict."""
    rounds = unit_rounds(board_order(unit_cards(cards, unit)))
    checks = [c for c in (rounds[number - 1] if number <= len(rounds) else ()) if card_lane(c) in BUILT_IN_LANES]
    tags = [parse_panel_tag(c.get("body")) or {} for c in checks]
    return [{"card_id": str(c["id"]), "lane": card_lane(c), "phase": classify_phase_from_card(c), "status": "done",
             "panel_id": tag.get("panel_id"), "vendor": tag.get("vendor")} for c, tag in zip(checks, tags, strict=True)]


def _all_reported(roster: Sequence[Mapping[str, Any]], governs: Mapping[str, Report], said: Mapping[str, Any],
                  row: Optional[Mapping[str, Any]]) -> bool:
    """Has every check that counts a Verdict: each member of a governing Panel, each check newer than the governing report of
    its lane (or in a lane without one), recorded in a round yet or not, and each check the recorded round ``row`` started
    that no later check of its lane replaced?"""
    order = {c["card_id"]: n for n, c in enumerate(roster)}
    panels = {r["panel_id"] for r in governs.values()} - {None}
    evidence = {} if row is None else row["evidence"]
    if any(c["card_id"] not in said and (c["panel_id"] in panels or c["lane"] not in governs or n > order.get(
            governs[c["lane"]]["card_id"], -1)) for n, c in enumerate(roster)):
        return False

    def replaced(card_id: str, lane: str) -> bool:
        newer = governs.get(lane)
        return newer is not None and card_id in order and order.get(newer["card_id"], -1) > order[card_id] \
            and (evidence.get("panel_id") is None or newer["panel_id"] != evidence["panel_id"])

    return all(card_id in said or replaced(card_id, lane) for card_id, lane in lane_cards(evidence).items())


def _built_in(roster: Sequence[Mapping[str, Any]], governs: Mapping[str, Report], said: Mapping[str, Any], complete: bool) -> str:
    buckets = {verdict_bucket(verdict) for verdict in said.values()}
    if not governs:
        return "none"
    if "reject" in buckets:
        return "reject"
    panels = {r["panel_id"] for r in governs.values()} - {None}
    agreed = all(aggregate_panel_verdicts([{**c, "verdict": said.get(c["card_id"])} for c in roster if c["panel_id"] == p])
                 ["consensus"] == "pass" for p in panels)
    return "pass" if complete and buckets == {"pass"} and agreed else "inconclusive"


def _newest_reported(report: Report, runs: Mapping[Any, Any]) -> bool:
    """Is the run ``report`` selects its Card's newest one? A later one without a Verdict leaves the old Verdict selected."""
    newest = newest_run_id(runs.get(report["card_id"]))
    return newest is None or str(newest) == str(report["run_id"])


def judge(card: Mapping[str, Any], cards: Sequence[Mapping[str, Any]], runs: Mapping[Any, Any], unit: Optional[str], number: int,
          governing: Governing, row: Optional[Mapping[str, Any]]) -> Judged:
    """The result of the Unit's round ``number`` that assessment ``card`` assessed, from its ``governing`` reports, its
    Cards with their ``runs`` and its recorded round ``row``. A proven rejection stands beside a check without a result. A
    later passing companion check does not make a failing review unread."""
    built = [(r, lanes) for r, lanes in governing if r["lane"] in BUILT_IN_LANES]
    governs, said = {lane: r for r, lanes in built for lane in lanes}, {r["card_id"]: r["verdict"] for r, _ in built}
    roster = _roster(cards, unit, number)
    complete = all(_newest_reported(r, runs) for r, _ in governing) and _all_reported(roster, governs, said, row)
    result = _built_in(roster, governs, said, complete)
    rulings = [r for r, _ in governing if r["lane"] not in BUILT_IN_LANES and verdict_bucket(r["verdict"]) != "pass"]
    others = {verdict_bucket(r["verdict"]) for r in rulings}
    specialist = bool(others) and result in ("pass", "none")
    against = rulings if specialist else [r for r, _ in built if verdict_bucket(r["verdict"]) != "pass"]
    return Judged(("reject" if "reject" in others else "inconclusive") if specialist else result, complete, specialist,
                  all(assessment_read(card, r) for r in against or [r for r, _ in built]))


def overruled_passes(reports: Sequence[Report], number: int) -> list[int]:
    """The rounds before ``number`` whose governing built-in ``reports`` (`review_reports`) all pass although another review
    of the same check and revision, which ended later, rejected it: the round shows a pass that no longer stands."""
    def late(old: Report, new: Report) -> bool:
        ends = [r["run"].get("ended_at") for r in (old, new)]
        return old["lane"] == new["lane"] and old["head_sha"] is not None and old["head_sha"] == new["head_sha"] \
            and all(type(at) in (int, float) for at in ends) and ends[0] < ends[1]

    out = []
    for n in range(1, number):
        shown = [r for r, lanes in round_lanes(reports, n) if lanes and r["lane"] in BUILT_IN_LANES]
        if shown and all(verdict_bucket(r["verdict"]) == "pass" for r in shown) and any(
                late(old, new) for old in shown for new in reports if new["round"] == n and verdict_bucket(new["verdict"]) == "reject"):
            out.append(n)
    return out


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


class Basis(NamedTuple):
    """What every choice on one assessment rests on, read and proven once (`retry_basis`)."""

    reviewed: Mapping[str, Any]  # the exact scope, without the choice's own effect
    reports: Sequence[Report]  # the governing `review_reports` (required specialists have their own ``lane``)
    judged: Judged
    against: Sequence[Report]  # those the assessment read that did not pass (a specialist's only when no built-in one failed)
    overruled: Sequence[int]  # `overruled_passes`
    evidence: Sequence[Any]  # the rest of what the digest covers


def retry_basis(facts: RetryFacts, card: Mapping[str, Any]) -> Basis:
    """The `Basis` of the finished assessment ``card``: `TermsReplaced` when it is stale, any other ``ValueError`` when its
    target cannot be proven.

    The round's evidence is every review the assessment's ledger lists. A specialist ruling keeps its own gate: no Retry
    choice accepts or clears one."""
    build, number = _assessed_build(facts, card)
    target, base, base_records = _delivery(facts, build)
    row = _round_row(facts, build)
    said = review_reports(facts.cards, facts.runs, unit=facts.unit)
    governing = [g for g in round_lanes(said, number) if g[1]]
    reports = [r for r, _ in governing]
    build_id, runs = str(build["id"]), facts.runs.get(card["id"])
    reviewed = {
        "mode": facts.mode, "build_card_id": build_id,
        "build_run_id": completed_run(facts.runs, build)[0].get("id"), "round": number,
        "round_id": None if row is None else str(row["id"]),
        "review_card_ids": [r["card_id"] for r in reports],
        "change": {"pr_number": target.pr_number, "branch": target.branch, "base_branch": base, "head_sha": target.head_sha},
        "reviewed_head_sha": _reviewed_head(facts, build, target, base, reports, row)}
    judged = judge(card, facts.cards, facts.runs, facts.unit, number, governing, row)
    against = [r for r in reports if (r["lane"] in BUILT_IN_LANES) != judged.specialist and verdict_bucket(r["verdict"]) != "pass"
               and assessment_read(card, r)]
    return Basis(reviewed, reports, judged, against, overruled_passes(said, number), [
        assessment_idempotency_key(facts.workstream, facts.unit, build_id), str(card["id"]), newest_run_id(runs),
        assessment_metadata(runs), ledger_open_code_ids(card.get("body")),
        [[r["card_id"], r["run_id"], r["lane"], r["verdict"], r["head_sha"]] for r in reports],
        [str(r["id"]) for r in unit_receipts(facts.receipts, facts.unit)],
        base_records, facts.retries_used, facts.max_retries, facts.spec])


def choice_terms(facts: RetryFacts, basis: Basis, choice: str) -> dict[str, Any]:
    """``{digest, reviewed}`` of the owner's ``choice`` on ``basis``: ``reviewed`` is the exact scope to show and store,
    ``digest`` the identity of all of it with the full option evidence, budget and Specification."""
    reviewed = {"effect": decision_effect(facts.mode, choice), **basis.reviewed}
    raw = ["factonio-retry-terms", 1, facts.repo["slug"], facts.repo["repo"], facts.workstream, facts.unit, choice, reviewed,
           *basis.evidence]
    return {"digest": hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest(), "reviewed": reviewed}


def retry_terms(facts: RetryFacts, card: Mapping[str, Any], choice: str) -> dict[str, Any]:
    """The `choice_terms` of one ``choice`` on assessment ``card``, on its own `retry_basis`."""
    return choice_terms(facts, retry_basis(facts, card), choice)
