"""`/v2` specialist rerun offers (pure, zero I/O): each current reviewer's pinned ``rerun_action`` or its
``rerun_disabled_reason``, and the pause that holds them back per request.

No rule is decided here. The refusals are `verification.rounds.rerun_refusal`, `repos.rerun_evidence` (what the records of
the read already say) and `verification.specialist_rerun` (`build_problem`, `rerun_allowance`), the ones the admission
asks. An offer is never a permission: `POST /specialists/rerun` proves everything again, live.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..repos.roster_index import RERUN_EVIDENCE
from ..verification.findings_ledger import unit_builds
from ..verification.retry_assessment import amendment_done, bound_decision, early_wait, repeat_reason
from ..verification.retry_charges import epoch_charges, unit_retries
from ..verification.rounds import board_order, rerun_refusal
from ..verification.specialist_rerun import build_problem, rerun_allowance
from . import actions, retry_limit
from .served import served_text
from .workstream_units import WorkstreamFacts

Row = Mapping[str, Any]
REASON_MAX = 1000
UNREGISTERED = "the Repository is not registered with Factonio"
LANDED = "this Change has landed; its review is read-only"
CLOSED = "this Change is closed; its review is read-only"
UNKNOWN_TARGET = "the live head and base branch of this Change are not known here; refresh its Merge Gate first"
UNKNOWN_RETRIES = "the Retries this Unit used cannot be read"
NO_ROUND = "no Verify round with this reviewer can be read; run a fresh full Verify"
WITHHELD = "This reviewer cannot be rerun now; read its status with `hermes factonio specialists status`."
PAUSED = "This Workstream is paused; resume it before rerunning a reviewer."
PAUSE_UNKNOWN = "Whether this Workstream is paused cannot be read, so no reviewer can be rerun."


class Offer(NamedTuple):
    """One reviewer's served offer: exactly one of the two is set."""

    action: Optional[dict[str, Any]]
    disabled_reason: Optional[str]


class RepoLimit(NamedTuple):
    """What the Changes of one Repository are judged by: its own entry and Retry limit, never the Workstream's one."""

    inputs: retry_limit.RetryInputs
    views: Mapping[str, Row]  # `retry_limit.unit_views` under ``inputs``


class Budget(NamedTuple):
    """What one Workstream's Units may still spend (`budget`), folded once however many of them are reviewed."""

    entries: Mapping[Optional[str], Row] = {}  # Unit -> its `retry_charges.unit_retries` entry
    repos: Mapping[str, RepoLimit] = {}  # registered slug -> its `RepoLimit`


def budget(facts: WorkstreamFacts, views: Mapping[str, Row]) -> Budget:
    """``views``: the Workstream Repository's `retry_limit.unit_views`."""
    inp = facts.retry
    if inp is None or not facts.specialist_reviews:
        return Budget()
    repos = {}
    for slug, (entry, limit) in facts.retry_repos.items():
        own = inp._replace(repo=entry, max_retries=limit)
        repos[slug] = RepoLimit(own, views if own == inp else retry_limit.unit_views(
            own, facts.workstream, facts.cards, facts.attempts, facts.host_roots))
    return Budget(unit_retries(inp.tasks, inp.runs, inp.records, implicit_unit=True)["by_unit"], repos)


def _refused(reason: str, roots: Sequence[str]) -> Offer:
    text = served_text(reason[:1].upper() + reason[1:], REASON_MAX, roots)
    return Offer(None, WITHHELD if text is None else text if text.endswith((".", "!", "?")) else f"{text}.")


def _budget_problem(facts: WorkstreamFacts, slug: str, unit: Optional[str], spent: Budget) -> Optional[str]:
    """Why the Unit has no Retry left for a rerun of its Change in the Repository ``slug``, with what the Retry-limit step
    under that Repository's limit says it waits for; the inputs and the order are `orchestrator.specialist_rerun`'s."""
    inp, views = spent.repos.get(slug) or (None, {})
    if inp is None or inp.repo is None or inp.decisions is None or inp.receipts is None:
        return UNKNOWN_RETRIES
    builds = unit_builds(inp.tasks, unit)
    decision = bound_decision(inp.decisions, repo=inp.repo, workstream=facts.workstream, unit=unit, tasks=inp.tasks,
                              runs=inp.runs) if builds else None
    allowance = rerun_allowance(
        builds, inp.runs, inp.max_retries, decision, entry=spent.entries.get(unit), mode=inp.mode,
        amendment_done=amendment_done(inp.tasks, decision, facts.workstream, unit),
        epoch_used=epoch_charges(inp.records, facts.workstream, unit, None if decision is None else str(decision["id"])))
    repeats = early_wait(inp.tasks, unit, str(builds[-1]["id"]), decision, []) if builds else []
    if allowance.allowed and not repeats:
        return None
    reason = repeat_reason(repeats) or allowance.reason
    step = (views.get(str(builds[-1]["id"])) or {}).get("detail") if builds else None
    return reason if step is None else f"{reason}. {step['label']}: {step['sentence']}"


def _review_problem(decided: Row, facts: WorkstreamFacts, slug: Optional[str], spent: Budget
                    ) -> tuple[Optional[str], Optional[str]]:
    """``(what no reviewer of the review can be rerun past, why its Unit cannot pay)``: the second is only worth saying of
    a reviewer that could otherwise be rerun."""
    if decided.get("landed") is True:
        return LANDED, None
    if decided.get("lifecycle") == "closed":
        return CLOSED, None
    if slug is None:
        return UNREGISTERED, None
    evidence = decided["review"].get(RERUN_EVIDENCE)
    if evidence is None:
        return None, None
    binding = evidence["binding"]
    if binding["workstream"] != facts.workstream:
        return f"this Verify round belongs to Workstream {binding['workstream']}; rerun the reviewer there", None
    if not decided.get("live_head") or not decided.get("target_base"):
        return UNKNOWN_TARGET, None
    builds = board_order([b for b in facts.builds if b["unit"] == binding["unit"]])
    problem = evidence["problem"] or build_problem(builds, binding)
    return problem, None if problem is not None else _budget_problem(facts, slug, binding["unit"], spent)


def offers(decided: Row, facts: WorkstreamFacts, *, slug: Optional[str], spent: Budget) -> dict[str, Offer]:
    """``{reviewer id: Offer}`` of every reviewer of one decided review (`unit_request` plus ``review``); ``slug``: the
    registered slug of its Repository."""
    review, roots = decided["review"], facts.host_roots
    shared, unpaid = _review_problem(decided, facts, slug, spent)
    evidence = review.get(RERUN_EVIDENCE)
    if evidence is None:  # landed, or no readable round: there is no attempt to judge
        return {str(r["id"]): _refused(shared or NO_ROUND, roots) for r in review["reviewers"]}
    status = {str(c.get("id")): c.get("status") for c in facts.cards}
    out: dict[str, Offer] = {}
    for reviewer in review["reviewers"]:
        rid, state, attempt = str(reviewer["id"]), str(reviewer["state"]), reviewer["controlling_attempt"]
        own = rerun_refusal(reviewer, state=state, expected_attempt=attempt, card_status=status.get(str(reviewer["card_id"])))
        # A stale round says why it is stale; a running attempt says so before anything about the round.
        reason = (shared or own) if state != "pending" or shared in (LANDED, CLOSED) else own
        reason = reason or shared or evidence["reviewers"].get(rid) or unpaid
        out[rid] = _refused(reason, roots) if reason is not None else Offer(
            _action(decided, reviewer, str(slug), served_text(reviewer["name"], 80, roots) or rid), None)
    return out


def _action(decided: Row, reviewer: Row, slug: str, name: str) -> dict[str, Any]:
    binding = decided["review"][RERUN_EVIDENCE]["binding"]
    return actions.rerun_specialist_action(name=name, required=reviewer["role"] == "required", pins={
        "repo": slug, "workstream": binding["workstream"], "unit": binding["unit"], "change_id": decided["change_id"],
        "round_id": binding["round_id"], "expected_attempt": reviewer["controlling_attempt"], "reviewer_id": reviewer["id"],
        "expected_head_sha": binding["head_sha"], "base_branch": binding["base_branch"],
        "policy_revision": binding["policy_revision"]})


def with_pause_held(view: Row, paused: Optional[bool]) -> dict[str, Any]:
    """The detail ``view`` with no rerun offered while its Workstream is ``paused`` or that is unknown (``None``); the
    memoized view is never changed."""
    if paused is False:
        return dict(view)
    reason = PAUSED if paused else PAUSE_UNKNOWN

    def held(unit: Row) -> Row:
        review = unit.get("specialist_review")
        if review is None:
            return unit
        return {**unit, "specialist_review": {**review, "reviewers": [
            r if r["rerun_action"] is None else {**r, "rerun_action": None, "rerun_disabled_reason": reason}
            for r in review["reviewers"]]}}

    return {**view, "units": [held(u) for u in view["units"]]}
