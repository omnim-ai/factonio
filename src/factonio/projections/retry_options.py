"""The reviewed Retry-limit choices of a Unit's current assessment (pure, zero I/O): ``retry_review`` of `GET
/v2/workstreams/{workstream}` and what the sidebar question says and is matched by.

The terms are `verification.promise_wait.retry_terms`', computed from the same facts `orchestrator.retry_review` reads
again inside the append, so an option's ``terms_digest`` is what `POST /retry-decision` confirms. Terms that cannot be
proven serve no review at all; the unpinned legacy actions are not touched. Nothing here is a permission.

The assessment's optional evidence (``question``, ``problem``, ``proposal``) is worker text: shown only when it is one
safe plain line, or as a proposal only against one whole marked acceptance item of the Specification; otherwise it is left
out and every other choice stays.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.retry_decision import INSTRUCTED_CHOICES, Ended, owner_text_failure
from ..verification.promise_wait import RetryFacts, retry_terms
from ..verification.retry_assessment import decision_effect, parse_repeated_blockers
from ..verification.retry_charges import NO_RECORDS, RetryRecords
from ..verification.use_cases import proposed_change
from . import actions
from .served import QUESTION_LINE_MAX, first_of, plain_line, served_reason

QUESTION_MAX = 120
SUGGESTED_BY = "Retry assessment"
QUESTION = "How should this change continue?"
_FRESH = " No Build starts until that is done; then Retries start again{limit}."
CONSEQUENCES: Mapping[str, str] = {
    "complete_fix": "One more Build fixes every listed problem ({n}) and keeps the requirement. If its review fails, work "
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
# Why an owner may pick the option, from what the assessment proves; never its advice, its why or an instruction.
KEEP_WHY = ("Keep the current requirement: the assessment lists every remaining problem ({n}), so one more Build knows "
            "exactly what to fix.")
RECOMMENDED_WHY: Mapping[str, str] = {
    "different_approach": "Repairing the current approach did not pass review, so change the approach and keep the "
                          "promised behavior.",
    "verification_problem": "The assessment places the problem in verification, so another Build of this change would "
                            "not solve it.",
}
PROPOSED_WHY = "Change this requirement to the proposed text before any further Build works on it."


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


def _exact(text: str, roots: Sequence[str]) -> bool:
    """Can ``text`` be shown, sent back and stored unchanged?"""
    return owner_text_failure("text", text) is None and served_reason(text, len(text), roots) == text


def _proposal(meta: Mapping[str, Any], spec_text: Optional[str], roots: Sequence[str]
              ) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(current, proposed, the instructions that ask for exactly that replacement)``, all ``None`` without a verified
    pair that can be shown whole."""
    pair = proposed_change(meta, spec_text)
    if pair is None:
        return None, None, None
    asked = f"Replace this requirement:\n{pair[0]}\n\nWith:\n{pair[1]}"
    return (*pair, asked) if _exact(asked, roots) else (None, None, None)


def _facts(inp: RetryInputs, workstream: str, unit: Optional[str], used: int) -> Optional[RetryFacts]:
    """What the recorder binds, or ``None`` when any of it was not read."""
    if inp.repo is None or inp.rounds is None or inp.receipts is None or inp.records.reruns is None \
            or inp.spec in (None, "unreadable"):
        return None
    return RetryFacts(inp.repo, workstream, unit, inp.linked, inp.runs, inp.rounds, inp.receipts, inp.bases, inp.mode,
                      used, inp.max_retries, str(inp.spec))


def _suggested(choice: str, recommended: bool, violations: int, proposed: bool) -> Optional[str]:
    if choice == "complete_fix":
        return KEEP_WHY.format(n=violations)
    if choice == "spec_conflict":
        return PROPOSED_WHY if proposed else None
    return RECOMMENDED_WHY[choice] if recommended else None


def _option(base: dict[str, Any], digest: str, inp: RetryInputs, meta: Mapping[str, Any], violations: int,
            roots: Sequence[str]) -> dict[str, Any]:
    choice = base["pins"]["choice"]
    directed, limit = decision_effect(inp.mode, choice) == "directed_build", inp.max_retries
    current, proposed, asked = _proposal(meta, inp.spec_text, roots) if choice == "spec_conflict" and not directed \
        else (None, None, None)
    label = DIRECTED_LABEL if directed else INSTRUCTION_LABELS.get(choice, "")
    text = (DIRECTED if directed else CONSEQUENCES[choice]).format(
        n=violations, limit="" if limit is None else f" (limit: {limit})")
    recommended = base["enabled"] and meta.get("outcome") == choice
    return {"action": actions.reviewed_retry_action(base, terms_digest=digest, consequence=text, instructions=(
                label, asked) if choice in INSTRUCTED_CHOICES else None),
            "current": current, "proposed": proposed,
            "suggested_why": _suggested(choice, recommended, violations, proposed is not None) if base["enabled"] else None,
            "suggested_by": SUGGESTED_BY if recommended else None}


def review(inp: RetryInputs, workstream: str, unit: Optional[str], card: Mapping[str, Any], legacy: Sequence[dict[str, Any]],
           *, meta: Mapping[str, Any], violations: int, used: int, roots: Sequence[str] = ()) -> Optional[Review]:
    """The `Review` of assessment ``card``, one option per served ``legacy`` action (their eligibility is kept), or
    ``None`` when its exact target cannot be proven or a store was not read. ``violations``: its complete inventory."""
    facts = _facts(inp, workstream, unit, used)
    if facts is None or not legacy:
        return None
    try:
        terms = [retry_terms(facts, card, a["pins"]["choice"]) for a in legacy]
    except ValueError:
        return None
    served = [_option(a, t["digest"], inp, meta, violations, roots) for a, t in zip(legacy, terms, strict=True)]
    raw = ["factonio-retry-review", 1, [o["action"]["pins"] for o in served]]
    reviewed = terms[0]["reviewed"]
    change = reviewed["change"]
    return Review({"review_key": hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest(),
                   "options": served},
                  {"repo": facts.repo["slug"], "unit": unit, "build_card_id": reviewed["build_card_id"],
                   "change_id": change["branch"] if change["pr_number"] is None else change["pr_number"],
                   "head_sha": reviewed["reviewed_head_sha"], "assessed": terms[0]["assessed"],
                   "reviews": [{k: str(r[k]) for k in ("card_id", "run_id", "lane", "verdict")} for r in terms[0]["reports"]]})


# --- What the question says ------------------------------------------------------------------------------------------


def _happened(verdicts: Optional[Sequence[str]], used: int) -> str:
    """What the ``verdicts`` of the assessed round's governing reviews came to, never why: a rejection, an inconclusive
    review, only passes, no review at all, or (``None``) a round that cannot be proven."""
    after = f" after {used} {'retry' if used == 1 else 'retries'}" if used else ""
    if verdicts is None:
        return f"The review results of the change could not be confirmed{after}."
    if verdicts and all(v == "pass" for v in verdicts):
        return f"The latest recorded reviews passed, but work is still paused{after}."
    said = "has no recorded review result" if not verdicts else "has no conclusive review result" \
        if all(v in ("pass", "inconclusive") for v in verdicts) else "failed review"
    return f"The change {'still ' if used else ''}{said}{after}."


def _why_now(card: Mapping[str, Any], used: int, limit: Optional[int]) -> str:
    if limit is not None and used >= limit:
        return "With no retries left, work is paused until you decide."
    if parse_repeated_blockers(card.get("body")):
        return ("A completed repair left the same problem open, so automatic retries stopped early. Work is paused until "
                "you decide.")
    return "Work is paused until you decide."


def question_lines(card: Mapping[str, Any], meta: Mapping[str, Any], found: Optional[Review], *, used: int,
                   limit: Optional[int], usable: bool, roots: Sequence[str] = ()) -> dict[str, Optional[str]]:
    """``{question, happened, remaining, why_now}`` of the choice on ``card``. ``remaining`` is ``None`` when the
    assessment states nothing that can be shown: the review's own findings are the next best evidence."""
    asked = plain_line(meta.get("question"), QUESTION_MAX, roots) if usable else None
    problem = plain_line(meta.get("problem"), QUESTION_LINE_MAX, roots) if usable else None
    listed = meta.get("inventory") if usable and isinstance(meta.get("inventory"), list) else []
    lines = [plain_line(row.get("violation"), QUESTION_LINE_MAX, roots) for row in listed or [] if isinstance(row, Mapping)]
    return {"question": asked if asked is not None and asked.endswith("?") else QUESTION,
            "happened": _happened(None if found is None else [r["verdict"] for r in found.scope["reviews"]], used),
            "remaining": problem or first_of([line for line in lines if line is not None]),
            "why_now": _why_now(card, used, limit)}
