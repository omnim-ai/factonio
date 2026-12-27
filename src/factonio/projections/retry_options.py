"""The reviewed Retry-limit choices of a Unit's current assessment (pure, zero I/O): ``retry_review`` of `GET
/v2/workstreams/{workstream}` and what the sidebar question says and is matched by.

The terms are `verification.promise_wait.retry_terms`', computed from the same facts `orchestrator.retry_review` reads
again inside the append, so an option's ``terms_digest`` is what `POST /retry-decision` confirms. Terms that cannot be
proven serve no review at all; the unpinned legacy actions are not touched. Nothing here is a permission.

What the question says comes from the recorded results alone (`question_lines`). The assessment's own words, like a review's,
stay where they are attributed: a ``proposal`` is shown only against one whole marked acceptance item of the Specification,
and ``full_inventory`` is the exact fix list ``complete_fix`` binds, whole or not at all.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.retry_decision import INSTRUCTED_CHOICES, Ended, owner_text_failure
from ..foundation.vocabulary import is_utf8_text
from ..verification.promise_wait import RetryFacts, choice_terms, retry_basis
from ..verification.retry_assessment import decision_effect, parse_repeated_blockers
from ..verification.retry_charges import NO_RECORDS, RetryRecords
from ..verification.use_cases import proposed_change
from . import actions
from .covered_failures import report_failures, stands_against
from .served import served_reason

SUGGESTED_BY = "Retry assessment"
QUESTION = "How should this change continue?"
_FRESH = " No Build starts until that is done; then Retries start again{limit}."
CONSEQUENCES: Mapping[str, str] = {
    "complete_fix": "One more Build must fix every listed problem ({n}) and keep the requirement. If its review fails, work "
                    "waits for you again.",
    "different_approach": "The Specification is first amended to take the approach you describe; what it promises stays."
                          + _FRESH,
    "spec_conflict": "The Specification's requirement is first changed as you describe." + _FRESH,
    "verification_problem": "No Build follows this decision. Choose it when a scenario, the environment, the Harness or a "
                            "measurement is wrong and the change is not.",
}
DIRECTED = "The next Build follows your instructions, without a Specification amendment. Retries then start again{limit}."
INSTRUCTION_LABELS: Mapping[str, str] = {"different_approach": "New approach", "spec_conflict": "Proposed requirement"}
DIRECTED_LABEL = "Instructions for the next Build"
# Why an owner may pick the option, only from what the assessment and the reviews prove; never advice or an instruction.
KEEP_WHY = ("Keep the current requirement: the assessment lists every remaining problem ({n}), so one more Build knows "
            "exactly what to fix.")
REJECTED_WHY = ("Repairing the current approach did not pass review, so change the approach and keep the promised "
                "behavior.")
RECOMMENDED_WHY: Mapping[str, str] = {
    "verification_problem": "The assessment places the problem in verification, so another Build of this change would "
                            "not solve it.",
    "spec_conflict": "The assessment places the problem in this requirement, so another Build against its current text "
                     "would not solve it.",
}
WITHHELD = ("Part of the fix list cannot be shown safely, so it cannot be reviewed in full before this Build. The assessment Card "
            "holds the full list.")


class RetryInputs(NamedTuple):
    """One workstream's Retry-limit inputs, exactly what the Build guard reads (`workstream_reads.load_retry_inputs`).
    ``ended``: the assessment Cards whose decision does not count (`governing_rows`), which take no other one.
    ``stored`` is history: every recorded decision, whether or not it still authorizes anything (`decision_receipts`).
    ``decisions`` / ``receipts`` are ``None`` when `trail.db` exists but cannot be read: nothing is served then."""

    repo: Optional[Mapping[str, Any]]  # the registered Repository entry (``slug``, ``repo``), else None
    max_retries: Optional[int]
    tasks: Sequence[Mapping[str, Any]]  # every Card, archived too, Kanban order, with ``body``, ``seq`` and ``parents``
    linked: Sequence[Mapping[str, Any]]  # ``tasks`` without the specialist attempts a rerun replaced: the Cards that report Verdicts
    runs: Mapping[str, Sequence[Mapping[str, Any]]]  # card id -> full runs, oldest first
    keys: Mapping[str, str]  # card id -> its Kanban idempotency key
    decisions: Optional[Sequence[Mapping[str, Any]]]  # the ``retry_limit_decision`` rows that still count, append order
    receipts: Optional[Sequence[Mapping[str, Any]]]  # Mechanical Verification rows, append order
    mode: Optional[str] = None  # the Workstream's resolved mode (start evidence first), as the Build guard reads it
    records: RetryRecords = NO_RECORDS  # the merge-only Builds and specialist reruns the Decision Trail admitted
    ended: Mapping[str, Ended] = {}
    stored: Sequence[Mapping[str, Any]] = ()  # every ``retry_limit_decision`` row, append order
    pins: Mapping[str, Mapping[str, Any]] = {}  # decision id -> the evidence it was recorded on (absent: older)
    # What only the reviewed terms read (`retry_options`): the recorded Verify rounds (``None``: not read), every row that
    # may state a Change's base, and the Specification as `(token, text)` of `foundation.run_files.confined_document`.
    rounds: Optional[Sequence[Mapping[str, Any]]] = None
    bases: Sequence[Mapping[str, Any]] = ()
    spec: Optional[str] = None
    spec_text: Optional[str] = None


class Review(NamedTuple):
    served: dict[str, Any]  # `RetryReviewV2`
    scope: dict[str, Any]  # what the review was proven for: `sidebar_questions.proven_pair` reads it


def _shown_whole(text: str, roots: Sequence[str]) -> bool:
    return is_utf8_text(text) and served_reason(text, len(text), roots) == text


def _full_inventory(items: Sequence[Mapping[str, Any]], roots: Sequence[str]) -> Optional[list[dict[str, Any]]]:
    """Every row of a complete fix list with its exact text, or ``None`` when there is none or any of it is withheld."""
    rows = [{"finding_ids": list(i["finding_ids"]), **{k: i[k] for k in ("location", "violation", "fix")}} for i in items]
    texts = [t for row in rows for t in (*row["finding_ids"], row["location"], row["violation"], row["fix"])]
    return rows if rows and all(_shown_whole(t, roots) for t in texts) else None


def _proposal(meta: Mapping[str, Any], spec_text: Optional[str], roots: Sequence[str]
              ) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(current, proposed, the instructions that ask for exactly that replacement)``, all ``None`` without a verified
    pair that can be shown whole."""
    pair = proposed_change(meta, spec_text)
    if pair is None:
        return None, None, None
    asked = f"Replace this requirement:\n{pair[0]}\n\nWith:\n{pair[1]}"
    sendable = owner_text_failure("text", asked) is None and _shown_whole(asked, roots)
    return (*pair, asked) if sendable else (None, None, None)


def _facts(inp: RetryInputs, workstream: str, unit: Optional[str], used: int) -> Optional[RetryFacts]:
    """What the recorder binds, or ``None`` when any of it was not read."""
    if inp.repo is None or inp.rounds is None or inp.receipts is None or inp.records.reruns is None \
            or inp.spec in (None, "unreadable"):
        return None
    return RetryFacts(inp.repo, workstream, unit, inp.linked, inp.runs, inp.rounds, inp.receipts, inp.bases, inp.mode,
                      used, inp.max_retries, str(inp.spec))


def _suggested(choice: str, recommended: bool, violations: int, proposed: bool, rejected: bool) -> Optional[str]:
    """``proposed``: a verified replacement is shown; ``rejected``: a repair of this Change failed its review."""
    if choice == "complete_fix":
        return KEEP_WHY.format(n=violations)
    if not recommended or choice == "spec_conflict" and not proposed:
        return None
    return RECOMMENDED_WHY.get(choice) or (REJECTED_WHY if rejected else None)


def _option(base: dict[str, Any], digest: str, inp: RetryInputs, meta: Mapping[str, Any], violations: int,
            roots: Sequence[str], rejected: bool) -> dict[str, Any]:
    choice = base["pins"]["choice"]
    directed, limit = decision_effect(inp.mode, choice) == "directed_build", inp.max_retries
    current, proposed, asked = _proposal(meta, inp.spec_text, roots) if choice == "spec_conflict" and not directed and base["enabled"] \
        else (None, None, None)
    label = DIRECTED_LABEL if directed else INSTRUCTION_LABELS.get(choice, "")
    text = (DIRECTED if directed else CONSEQUENCES[choice]).format(
        n=violations, limit="" if limit is None else f" (limit: {limit})")
    recommended = base["enabled"] and meta.get("outcome") == choice
    return {"action": actions.reviewed_retry_action(base, terms_digest=digest, consequence=text, instructions=(
                label, asked) if choice in INSTRUCTED_CHOICES else None),
            "current": current, "proposed": proposed,
            "suggested_why": _suggested(choice, recommended, violations, proposed is not None, rejected) if base["enabled"] else None,
            "suggested_by": SUGGESTED_BY if recommended else None}


def review(inp: RetryInputs, workstream: str, unit: Optional[str], card: Mapping[str, Any], legacy: Sequence[dict[str, Any]],
           *, meta: Mapping[str, Any], inventory: Sequence[Mapping[str, Any]], used: int, roots: Sequence[str] = ()) -> Optional[Review]:
    """The `Review` of assessment ``card``, one option per served ``legacy`` action (their eligibility is kept), or
    ``None`` when its exact target cannot be proven, a store was not read or a decision on it is already stored.
    ``inventory``: its complete fix list, which ``complete_fix`` binds; that option is closed unless all of it can be shown."""
    facts = _facts(inp, workstream, unit, used)
    if facts is None or not legacy or any(str(r.get("card_id")) == str(card["id"]) for r in inp.stored):
        return None
    try:
        basis = retry_basis(facts, card)
        terms = [choice_terms(facts, basis, a["pins"]["choice"]) for a in legacy]
    except ValueError:
        return None
    whole = _full_inventory(inventory, roots)
    offers = [{**a, "enabled": False, "disabled_reason": WITHHELD}
              if a["enabled"] and a["pins"]["choice"] == "complete_fix" and whole is None else a for a in legacy]
    served = [_option(a, t["digest"], inp, meta, len(inventory), roots, basis.judged.result == "reject" and used > 0)
              for a, t in zip(offers, terms, strict=True)]
    raw = ["factonio-retry-review", 1, [o["action"]["pins"] for o in served]]
    reviewed = basis.reviewed
    change = reviewed["change"]
    return Review({"review_key": hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest(),
                   "options": served, "full_inventory": whole},
                  {"repo": facts.repo["slug"], "unit": unit, "build_card_id": reviewed["build_card_id"],
                   "change_id": change["branch"] if change["pr_number"] is None else change["pr_number"],
                   "head_sha": reviewed["reviewed_head_sha"], **basis.judged._asdict(),
                   "against": stands_against(report_failures(basis.against, facts.repo, roots)), "overruled": list(basis.overruled),
                   "reviews": [{k: str(r[k]) for k in ("card_id", "run_id", "lane", "verdict")} for r in basis.reports]})


# --- What the question says ------------------------------------------------------------------------------------------


_CAME_TO: Mapping[tuple[str, bool], str] = {  # (`Judged.result`, whether only required specialists stand against it)
    ("none", False): "has no recorded review result", ("inconclusive", False): "has no conclusive review result",
    ("reject", False): "failed review", ("inconclusive", True): "has no conclusive required specialist review",
    ("reject", True): "failed a required specialist review"}


def _happened(scope: Optional[Mapping[str, Any]], used: int) -> str:
    """What the reviews of the assessed round came to (`promise_wait.judge`), never why; ``None``: a round that cannot be
    proven."""
    after = f" after {used} {'retry' if used == 1 else 'retries'}" if used else ""
    if scope is None:
        return f"The review results of the change could not be confirmed{after}."
    if not scope["read"]:
        return f"The change has review results that its assessment may not have read{after}."
    if scope["result"] == "pass":
        return f"The latest recorded reviews passed, but work is still paused{after}."
    return f"The change {'still ' if used else ''}{_CAME_TO[scope['result'], scope['specialist']]}{after}."


def stopped_early(card: Mapping[str, Any], used: int, limit: Optional[int]) -> bool:
    """Did a repeated blocker stop the Unit with Retries left?"""
    return (limit is None or used < limit) and bool(parse_repeated_blockers(card.get("body")))


def _why_now(card: Mapping[str, Any], used: int, limit: Optional[int]) -> str:
    if limit is not None and used >= limit:
        return "With no retries left, work is paused until you decide."
    if stopped_early(card, used, limit):
        return ("A completed repair left the same problem open, so automatic retries stopped early. Work is paused until "
                "you decide.")
    return "Work is paused until you decide."


NOT_SAID = "No recorded check says what is still open. The assessment is in Details."
NOT_PROVEN = "No single reviewed revision is on record. The assessment is in Details."
NOT_READ = "The newest results are not the ones this assessment read. They are in Details."
NO_RESULT = "A review of this round recorded no result."
FALSE_PASS = "Late reviews can show a false pass: round {n} is shown as passed, but a review of that revision that ended later rejected it."


def _remaining(scope: Optional[Mapping[str, Any]]) -> str:
    if scope is None:
        return NOT_PROVEN
    out = [*(FALSE_PASS.format(n=n) for n in scope["overruled"][-1:]), NOT_READ if not scope["read"] else scope["against"],
           NO_RESULT if not scope["complete"] or scope["result"] == "none" else ""]
    return " ".join(filter(None, out)) or NOT_SAID


def question_lines(card: Mapping[str, Any], found: Optional[Review], *, used: int, limit: Optional[int]) -> dict[str, str]:
    """``{question, happened, remaining, why_now}`` of the choice on ``card``, from what the reviews recorded and the budget.
    Neither the assessment's words nor a finding's are repeated: both can be advice, and Details holds them."""
    scope = None if found is None else found.scope
    return {"question": QUESTION, "happened": _happened(scope, used), "remaining": _remaining(scope),
            "why_now": _why_now(card, used, limit)}
