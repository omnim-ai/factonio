"""`/v2` Retry-limit step of a Unit (pure, zero I/O): the served ``retry_limit`` (`unit_views`), the running
``Assessing`` / ``Amending`` header, the four ``record_retry_decision`` actions and the facts of its inbox item.

Every rule is `verification.retry_assessment`'s and the existing budget's: this module re-derives, read-only, the very
inputs `orchestrator.retry_limit.guard_retry_limit` reads (`workstream_reads.load_retry_inputs`) and never calls it,
because that guard spawns the assessment Card. First match (after a merged or closed Unit, which serves nothing):
no decision and a Build allowed -> none; ``verification_problem`` -> ``stopped``; awaiting the amendment ->
``amendment``; an owner-directed decision (`decision_effect` ``directed_build``) with fresh budget left whose newest
Build has no new rejection -> ``verify``; a Build allowed under the decision, or its one stamped ``complete_fix`` Build not yet
assessable -> ``build_allowed``; the newest round not assessable -> ``verify``; no current assessment Card ->
``not_started``; that Card not done -> ``assessment``; done -> ``owner_decision``. Choices whose owner reason directs
the next Build serve the required ``why`` input. Served text is folded, barrier / host-path scrubbed and
capped (``text_truncated`` says so); counts and choice eligibility always use the full evidence.
"""

from __future__ import annotations

from typing import Any, Mapping, NamedTuple, Optional, Sequence

from ..foundation.retry_decision import is_reviewed, owner_budget
from ..foundation.vocabulary import ASSESS_PHASE, HOLDOUT_REDACTED
from ..metrics.workstream_summary import block_display
from ..verification.findings_ledger import (
    newest_round_has_evidence, newest_round_verdicts, unfinished_verify_cards, unit_builds,
)
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.retry_assessment import (
    OUTCOMES, amendment_done, assessment_awaiting, assessment_handoff_failures, assessment_idempotency_key,
    assessment_metadata, assessment_stamps, bound_amendments, bound_decision, build_assessment, can_assess,
    decided_assessment, decision_effect, early_wait,
    governing_decision, ledger_open_code_ids, newest_assessment, newest_build_rejected, newest_run_id, owner_reason_required, parse_amendment_stamp,
    parse_retry_decision_stamp, retry_allowance, retry_choice_failures,
)
from ..verification.rounds import board_order
from ..verification.retry_charges import build_budget, epoch_charges, unit_retries
from . import actions, retry_options
from .retry_options import RetryInputs as RetryInputs
from .served import served_text
from .workstream_units import Attempt, card_stage, card_view, epoch_ms, round_clock, safe_card_id

Card = Mapping[str, Any]

STATES: tuple[str, ...] = ("verify", "not_started", "assessment", "owner_decision", "build_allowed", "amendment",
                           "stopped")
FEATURED = frozenset({"not_started", "assessment", "owner_decision", "amendment", "stopped"})
OUTCOME_NAMES: dict[str, str] = {"complete_fix": "One more Build", "different_approach": "A different approach",
                                 "spec_conflict": "A Specification change", "verification_problem": "A verification fix"}
# The names of the two choices whose owner reason directs the next Build (`owner_reason_required`): no amendment.
DIRECTED_NAMES: dict[str, str] = {"different_approach": "A different approach", "spec_conflict": "A change to the request"}
CHOICE_LABELS: dict[str, str] = {code: f"Choose {name[0].lower()}{name[1:]}" for code, name in OUTCOME_NAMES.items()}
DIRECTED_LABELS: dict[str, str] = {code: f"Choose {name[0].lower()}{name[1:]}" for code, name in DIRECTED_NAMES.items()}
_FRESH = "When it is done, Builds start again with a fresh limit of {limit} Retries."
CONSEQUENCES: dict[str, str] = {
    "complete_fix": "Exactly one Build starts. It must fix the {n} violations the Retry assessment lists below. If "
                    "verification rejects it, the Retry limit applies again.",
    "different_approach": "No Build starts yet. An amendment first changes the approach inside the Specification. "
                          + _FRESH,
    "spec_conflict": "No Build starts yet. An amendment first changes what the Specification promises. " + _FRESH,
    "verification_problem": "No Build follows this decision. Choose it when a scenario, the environment, the Harness "
                            "or a measurement is wrong and the Change is not.",
}
_DIRECTED = ("Your reason is required: it directs the next Build, which starts without a Specification amendment. "
             "If verification rejects it, Builds continue with a fresh limit of {limit} Retries.")
DIRECTED_CONSEQUENCES: dict[str, str] = {
    "different_approach": "The next Build takes the approach you describe. " + _DIRECTED,
    "spec_conflict": "The next Build follows the change to the request you describe. " + _DIRECTED,
}
DIRECTED_VERIFY = ("The Build your decision directed is being verified. Only a new rejection lets another Build "
                   "follow it.")
UNUSABLE_LABEL = "Finished without a usable result"
UNUSABLE_SENTENCE = "No choice can be recorded from it."
DECIDED_BEFORE = ("The assessment ran again after you decided, so that decision no longer counts. Archive its Card; the next "
                  "Build request starts a new assessment.")
DECIDED_UNPROVEN = ("Your decision's evidence was incomplete, so it starts nothing, even once repaired. Archive the assessment Card; "
                    "the next Build request starts a new one.")
DECIDED_UNREADABLE = ("A decision on this assessment is stored, but its record cannot be applied. It starts nothing, and this "
                      "assessment takes no second one.")
ARCHIVED_LABEL = "Archived"
ARCHIVED_SENTENCE = ("The assessment Card is archived. Restore it to Ready on the Hermes Kanban board so it can finish; no Build "
                     "starts before you decide.")
_FINISH = "No Build starts until it finishes and you decide."
LANE_REASONS: dict[str, str] = {
    status: f"The Retry assessment is {word}. You decide what happens next when it finishes."
    for status, word in (("running", "running"), ("pending", "queued"), ("needs_input", "waiting for your input"),
                         ("fail", "blocked"), ("warn", "archived"))}
HEADLINE = "Retry limit reached: decide what happens to this Unit"
EARLY_HEADLINE = "Retries stopped early: decide what happens to this Unit"
EARLY_REASON = "Same problem still open: choose what happens next"
WHO_CAN_ACT = ("The owner, in the dashboard, with `hermes factonio retry-decision` or the approval-gated "
               "`factonio_record_retry_decision` tool.")
ENDPOINT = "/retry-decision"
TEXT_MAX, FIELD_MAX, ROWS_MAX, OWNER_WHY_MAX = 600, 240, 12, actions.WHY_MAX_LENGTH
_DECISION_STATES = frozenset({"build_allowed", "amendment", "stopped"})


def outcome_name(code: str, mode: Optional[str]) -> str:
    """The served name of choice ``code`` in a Workstream of ``mode``."""
    return DIRECTED_NAMES[code] if owner_reason_required(mode, code) else OUTCOME_NAMES[code]


def _lower(code: str, mode: Optional[str]) -> str:
    name = outcome_name(code, mode)
    return name[0].lower() + name[1:]


def _status(card: Optional[Card]) -> str:
    return str((card or {}).get("status") or "").strip().lower()


def _text(value: Any, cap: int, roots: Sequence[str]) -> tuple[Optional[str], bool]:
    """``(served text, cut)``: whitespace folded, withheld whole when it names holdout or a host path, capped."""
    if not isinstance(value, str) or not value.strip():
        return None, False
    folded = " ".join(value.split())
    return served_text(folded, cap, roots) or HOLDOUT_REDACTED, len(folded) > cap


class _Ctx(NamedTuple):
    inp: RetryInputs
    workstream: str
    cards: Mapping[str, Card]  # the served Thread Cards by id (live only)
    attempts: Mapping[str, Attempt]
    roots: Sequence[str]


def _card(ctx: _Ctx, row: Card) -> dict[str, Any]:
    """The `CardV2` of a full Card row: its Thread Card when live, else the row's own facts (no clock)."""
    cid = str(row.get("id"))
    fallback = {"id": cid, "title": row.get("title"), "status": row.get("status"),
                "phase": classify_phase_from_card(row), "model": row.get("model_override")}
    return card_view(ctx.cards.get(cid, fallback), ctx.attempts, ctx.roots)


def _block(ctx: _Ctx, row: Optional[Card]) -> Optional[str]:
    """`block_display` of a full Card row, read from its Thread Card when live (the only one carrying its block)."""
    return None if row is None else block_display(ctx.cards.get(str(row.get("id")), row))


def _current_card(ctx: _Ctx, unit: Optional[str], newest_build: Card) -> Optional[Card]:
    """The non-archived assessment Card of the current limit (its idempotency key on the newest Build; newest in board
    order) when it is an assessment Card stamped for exactly this Repository, Workstream and Unit, else ``None``."""
    key = assessment_idempotency_key(ctx.workstream, unit, str(newest_build["id"]))
    hits = board_order([t for t in ctx.inp.tasks if ctx.inp.keys.get(str(t.get("id"))) == key
                        and _status(t) != "archived"])
    card = hits[-1] if hits else None
    repo = (ctx.inp.repo or {}).get("repo")
    if card is None or classify_phase_from_card(card) != ASSESS_PHASE \
            or assessment_stamps(card.get("body")) != (repo, ctx.workstream, unit):
        return None
    return card


def _after_round(ctx: _Ctx, card: Card, builds: Sequence[Card]) -> Optional[int]:
    """The round of the Build the assessment Card was created for (its idempotency key), never today's round."""
    key = ctx.inp.keys.get(str(card.get("id"))) or ""
    build_id = key.rsplit(":", 1)[-1] if key.startswith("retry-assessment:") else None
    return next((n for n, b in enumerate(builds, start=1) if str(b["id"]) == build_id), None)


def assessments_after(inp: Optional[RetryInputs]) -> dict[str, list[tuple[str, str]]]:
    """``{Build id: [(assessment Card id, its stage status), ...]}`` in board order: every live assessment under the
    Build it was created for (its idempotency key), repeated ones included; one that finished without a usable result
    reads ``warn``."""
    out: dict[str, list[tuple[str, str]]] = {}
    if inp is None:
        return out
    for card in board_order([t for t in inp.tasks if classify_phase_from_card(t) == ASSESS_PHASE and _status(t) != "archived"]):
        cid = str(card.get("id"))
        key, status = inp.keys.get(cid) or "", card_stage(card)
        if status == "pass" and assessment_handoff_failures(assessment_metadata(inp.runs.get(cid)),
                                                            ledger_open_code_ids(card.get("body"))):
            status = "warn"
        if key.startswith("retry-assessment:"):
            out.setdefault(key.rsplit(":", 1)[-1], []).append((cid, status))
    return out


def _inventory(items: Sequence[Any], roots: Sequence[str]) -> tuple[list[dict[str, Any]], bool]:
    rows, cut = [], len(items) > ROWS_MAX
    for item in items[:ROWS_MAX]:
        row: dict[str, Any] = {"finding_ids": []}
        for fid in item["finding_ids"]:
            text, clipped = _text(fid, FIELD_MAX, roots)
            row["finding_ids"].append(text or HOLDOUT_REDACTED)
            cut = cut or clipped
        for key in ("location", "violation", "fix"):
            row[key], clipped = _text(item[key], FIELD_MAX, roots)
            row[key] = row[key] or HOLDOUT_REDACTED
            cut = cut or clipped
        rows.append(row)
    return rows, cut


class _Result(NamedTuple):
    served: dict[str, Any]  # `RetryAssessmentV2`
    usable: bool
    outcome: Optional[str]
    violations: int  # the full inventory's size (0 without a complete one)
    shown: bool  # the served inventory is that whole one: nothing left out, cut or withheld
    recommendation: Optional[str]
    failures: dict[str, list[str]]  # choice -> `retry_choice_failures`


def _outcome_metadata(ctx: _Ctx, card: Card, unit: Optional[str]) -> dict[str, Any]:
    """The `assessment_metadata` that governs assessment ``card``: until the owner decides on it its newest run's, then the
    one that decision was made on (`decided_assessment`), never a later run's (``{}`` once that run is gone)."""
    decision = governing_decision([r for r in ctx.inp.decisions or () if r.get("card_id") == card["id"]], unit)
    return assessment_metadata(ctx.inp.runs.get(str(card["id"]))) if decision is None else decided_assessment(decision, ctx.inp.runs)


def _result(ctx: _Ctx, card: Card, unit: Optional[str], builds: Sequence[Card]) -> _Result:
    """The assessment Card's `RetryAssessmentV2`: outcome, why, recommendation and inventory only from a valid
    handoff (`assessment_handoff_failures`), the inventory only when complete (`retry_choice_failures`)."""
    meta = _outcome_metadata(ctx, card, unit)
    ids = ledger_open_code_ids(card.get("body"))
    usable = not assessment_handoff_failures(meta, ids)
    failures = {c: retry_choice_failures(meta, ids, c) for c in OUTCOMES}
    full = list(meta["inventory"]) if not failures["complete_fix"] else []
    inventory, cut = _inventory(full, ctx.roots)
    why, why_cut = _text(meta.get("why"), TEXT_MAX, ctx.roots) if usable else (None, False)
    rec, rec_cut = _text(meta.get("recommendation"), TEXT_MAX, ctx.roots) if usable else (None, False)
    outcome = meta["outcome"] if usable else None
    served = {"card": _card(ctx, card), "after_round": _after_round(ctx, card, builds), "outcome": outcome,
              "outcome_label": outcome_name(outcome, ctx.inp.mode) if outcome else None, "why": why, "recommendation": rec,
              "inventory": inventory, "text_truncated": cut or why_cut or rec_cut}
    return _Result(served, usable, outcome, len(full), not cut and HOLDOUT_REDACTED not in str(inventory), rec, failures)


_QUIET: dict[str, tuple[str, str, str]] = {
    "verify": ("pending", "If this round is rejected",
               "The last Retry the limit allows. If it is rejected, the assessment runs, then you decide."),
    "not_started": ("pending", "Not started", f"It starts when the orchestrator next asks for a Build. {_FINISH}"),
}


def _found(result: Optional[_Result], mode: Optional[str]) -> Optional[tuple[str, Optional[int]]]:
    """What a finished assessment recommends, and how many violations a complete fix must fix (``None`` for another
    outcome); ``None`` without a usable result."""
    if result is None or not result.usable or result.outcome is None:
        return None
    return _lower(result.outcome, mode), result.violations if result.outcome == "complete_fix" else None


def _assessment_words(card: Optional[Card], result: Optional[_Result], used: int, mode: Optional[str],
                      block: Optional[str]) -> tuple[str, str, str]:
    """``(status, label, sentence)`` while the assessment Card is not done (``assessment``) or once it is
    (``owner_decision``)."""
    if card is not None and _status(card) == "done":
        found = _found(result, mode)
        if found is None:
            return "warn", UNUSABLE_LABEL, UNUSABLE_SENTENCE
        recommends, violations = found
        lead = "" if violations is None else f"It lists {violations} violations for that Build to fix. "
        return "warn", f"Recommends {recommends}", f"{lead}No Build starts until you decide."
    if _status(card) == "archived":
        return "warn", ARCHIVED_LABEL, ARCHIVED_SENTENCE
    if _status(card) == "running":
        return "running", "Running", f"It reviews why {used} Retries did not pass. {_FINISH}"
    if block == "needs_input":
        return "needs_input", "Needs input", f"The assessment Card needs your input. {_FINISH}"
    if block is not None:
        return "fail", "Blocked", f"The assessment Card is blocked. {_FINISH}"
    return "pending", "Queued", f"It starts when a worker is free. {_FINISH}"


def _decided_words(state: str, decision: Optional[Mapping[str, Any]], n: int, limit: Optional[int], amended: bool,
                   mode: Optional[str], block: Optional[str]) -> tuple[str, str, str]:
    """``(status, label, sentence)`` of the three states a recorded decision governs."""
    choice = str((decision or {}).get("choice"))
    chose, directed = f"You chose: {_lower(choice, mode)}", decision_effect(mode, choice) == "directed_build"
    if state == "stopped":
        return "skipped", chose, ("No Build follows your decision: it records no reason to direct one." if directed
                                  else "No Build follows your decision. The problem to fix is in verification, not "
                                       "in this Change.")
    if state == "amendment" and block is not None:
        status, word = ("needs_input", "needs input") if block == "needs_input" else ("fail", "is blocked")
        return status, f"Amendment {word}", f"{chose}. No Build starts until the amendment is done."
    if state == "amendment":
        return "pending", chose, "No Build starts until the amendment is done. Then the Retry limit starts fresh."
    if directed:
        return "pass", chose, (f"Build allowed: it follows your {'instructions' if is_reviewed(decision) else 'reason'}, with no amendment, under a fresh limit of "
                               f"{limit} Retries.")
    if choice == "complete_fix" or not amended:
        return "pass", "You chose: one more Build", (f"This is the one Build your decision allows. It must fix all {n} "
                                                     "listed violations.")
    return "pass", chose, (f"The amendment is done. Builds run again with a fresh limit of "
                                                    f"{limit} Retries.")


def _words(state: str, *, card: Optional[Card], result: Optional[_Result], decision: Optional[Mapping[str, Any]],
           used: int, limit: Optional[int], amended: bool, mode: Optional[str], directed: bool,
           block: Optional[str]) -> tuple[str, str, str]:
    """``(status, label, sentence)`` of a state (Design §2); ``directed``: a ``verify`` wait under an owner-directed
    decision; ``block``: what blocks the state's own Card (`_block`: the amendment, else the assessment)."""
    if state == "verify" and directed:
        return _QUIET["verify"][0], _QUIET["verify"][1], DIRECTED_VERIFY
    if state in _QUIET:
        return _QUIET[state]
    if state in ("assessment", "owner_decision"):
        return _assessment_words(card, result, used, mode, block)
    return _decided_words(state, decision, result.violations if result else 0, limit,
                          amended, mode, block)


def blocked_reason(state: str, sentence: str, *, card: Optional[Card], result: Optional[_Result],
                   decision: Optional[Mapping[str, Any]], used: int, mode: Optional[str], block: Optional[str]) -> Optional[str]:
    """Why a featured ``state`` holds its Unit, for a reader who sees neither the step's title nor its label: the Retry
    assessment and the choice are named. What the Unit's status line says of it (the limit, an assessment that is blocked)
    is left out. ``None`` for a state that is not featured."""
    if state not in FEATURED:
        return None
    if state == "amendment":
        chose = f"You chose {_lower(str((decision or {}).get('choice')), mode)}."
        if block is None:
            return f"{chose} No Build starts until its amendment is done. Then the Retry limit starts fresh."
        held = "needs your input" if block == "needs_input" else "is blocked"
        return f"{chose} Its amendment {held}. No Build starts until it is done."
    if state == "not_started":
        return f"The Retry assessment starts when the orchestrator next asks for a Build. {_FINISH}"
    if state == "assessment":
        if _status(card) == "archived":
            return sentence
        if _status(card) == "running":
            return f"The Retry assessment reviews why {used} {'Retry' if used == 1 else 'Retries'} did not pass. {_FINISH}"
        return f"The Retry assessment starts when a worker is free. {_FINISH}" if block is None else \
            "No Build starts until the Retry assessment finishes and you decide."
    if state == "owner_decision":
        found = _found(result, mode)
        if found is None:
            return f"The Retry assessment finished without a usable result. {UNUSABLE_SENTENCE}"
        recommends, violations = found
        says = f"recommends {recommends}" if violations is None else \
            f"lists {violations} violation{'' if violations == 1 else 's'} for one more Build to fix"
        return f"The Retry assessment {says}. No Build starts until you decide."
    return sentence


def _choice_reason(choice: str, result: _Result, newest: bool, mode: Optional[str]) -> Optional[str]:
    if not newest:
        return "A newer Retry assessment replaced this one; choose on the newest."
    if not result.usable:
        return f"{outcome_name(choice, mode)} cannot be chosen: the assessment finished without a usable result."
    if result.failures[choice]:
        return f"{outcome_name(choice, mode)} cannot be chosen: the assessment lists no complete fix inventory."
    return None


def _consequence(choice: str, result: _Result, inp: RetryInputs) -> str:
    text = DIRECTED_CONSEQUENCES[choice] if owner_reason_required(inp.mode, choice) else CONSEQUENCES[choice]
    return text.format(n=result.violations, limit=inp.max_retries)


def _ended_words(ctx: _Ctx, card_id: Any, usable: bool) -> tuple[str, str]:
    """``(label, sentence)`` of an assessment Card that takes no choice because its one decision is stored and does not
    count, else blank; an assessment without a ``usable`` result says that first."""
    ended = ctx.inp.ended.get(str(card_id))
    if ended is None:
        stored = usable and any(str(row.get("card_id")) == str(card_id) for row in ctx.inp.stored)
        return ("The decision cannot be applied", DECIDED_UNREADABLE) if stored else ("", "")
    return ("The evidence was incomplete", DECIDED_UNPROVEN) if ended.missing else ("The assessment ran again", DECIDED_BEFORE)


def decision_actions(ctx: _Ctx, unit: Optional[str], card: Card, result: _Result) -> list[dict[str, Any]]:
    """The four ``record_retry_decision`` actions of an assessment Card awaiting the owner, in `OUTCOMES` order; a
    choice the recorder would refuse is served disabled with its plain reason. Never authorization: `POST
    /retry-decision` revalidates everything."""
    slug, cid = (ctx.inp.repo or {}).get("slug"), safe_card_id(card.get("id"))
    run_id = newest_run_id(ctx.inp.runs.get(cid)) if cid is not None else None
    if not isinstance(slug, str) or cid is None or run_id is None:
        return []
    newest = newest_assessment(ctx.inp.tasks, unit)
    is_newest = newest is not None and str(newest["id"]) == cid
    mode = ctx.inp.mode
    return [actions.record_retry_decision_action(
        repo=slug, workstream=ctx.workstream, unit=unit, assessment_card_id=cid, expected_run_id=run_id, choice=choice,
        label=DIRECTED_LABELS[choice] if owner_reason_required(mode, choice) else CHOICE_LABELS[choice],
        consequence=_consequence(choice, result, ctx.inp),
        disabled_reason=_ended_words(ctx, cid, result.usable)[1] or _choice_reason(choice, result, is_newest, mode),
        owner_why=owner_reason_required(mode, choice)) for choice in OUTCOMES]


def _decision(ctx: _Ctx, decision: Mapping[str, Any]) -> dict[str, Any]:
    row = next((r for r in ctx.inp.decisions or () if r.get("id") == decision["id"]), {})
    why, _ = _text(decision.get("why"), OWNER_WHY_MAX, ctx.roots)
    return {"id": str(decision["id"]), "choice": decision["choice"],
            "choice_label": outcome_name(decision["choice"], ctx.inp.mode),
            "why": why or "", "decided_ms": epoch_ms(row.get("ts"))}


def _amendment(ctx: _Ctx, decision: Optional[Mapping[str, Any]], unit: Optional[str]) -> Optional[Card]:
    if decision is None:
        return None
    stamped = bound_amendments(ctx.inp.tasks, decision, ctx.workstream, unit)
    return stamped[-1] if stamped else None


def _early_assessment(ctx: _Ctx, unit: Optional[str], build_id: str, decision: Optional[Mapping[str, Any]]) -> Optional[Card]:
    """The assessment Card, archived too, another Build waits on whatever the budget allows (`early_wait`, read from its own
    stamp and never confirmed anew here), unless it is archived and its decision ended: then a new one starts."""
    inp = ctx.inp
    card = build_assessment(inp.tasks, unit, build_id) if early_wait(inp.tasks, unit, build_id, decision, ()) else None
    if card is None or assessment_stamps(card.get("body")) != ((inp.repo or {}).get("repo"), ctx.workstream, unit) \
            or str(card["id"]) in inp.ended and _status(card) == "archived":
        return None
    return card


def _state(ctx: _Ctx, unit: Optional[str], entry: Optional[Mapping[str, Any]], builds: Sequence[Card]
           ) -> tuple[Optional[str], Optional[Mapping[str, Any]], Optional[Card]]:
    """``(state, governing bound decision, current assessment Card)`` of §8.2 (``state`` ``None``: nothing served)."""
    inp, limit = ctx.inp, ctx.inp.max_retries
    decision = bound_decision(inp.decisions or (), repo=inp.repo, workstream=ctx.workstream, unit=unit,
                              tasks=inp.tasks, runs=inp.runs) if inp.repo is not None else None
    waiting = _early_assessment(ctx, unit, str(builds[-1]["id"]), decision)
    if waiting is not None:
        return assessment_awaiting(waiting.get("status")), None, waiting
    directed = decision is not None and decision_effect(inp.mode, decision["choice"]) == "directed_build"
    verdict = retry_allowance(builds, limit, decision, amendment_done(inp.tasks, decision, ctx.workstream, unit),
                              budget=owner_budget(build_budget(entry, limit), decision, inp.ended, unit, builds), runs=inp.runs, mode=inp.mode,
                              reruns=0 if decision is None else epoch_charges(inp.records, ctx.workstream, unit,
                                                                              str(decision["id"])),
                              newest_rejected=directed and newest_build_rejected(
                                  builds, newest_round_verdicts(inp.linked, inp.runs, unit=unit),
                                  unfinished_verify_cards(inp.tasks, unit)))
    if directed and verdict["awaiting"] == "verify":  # the directed Build is not rejected yet: no duplicate permission
        return "verify", decision, None
    if verdict["awaiting"] in ("none", "amendment"):
        return ("stopped" if verdict["awaiting"] == "none" else "amendment"), decision, None
    if verdict["allowed"]:
        return ("build_allowed" if decision is not None else None), decision, None
    newest = builds[-1]
    assessable = can_assess(newest, has_evidence=newest_round_has_evidence(inp.linked, inp.runs, inp.receipts or (),
                                                                           unit=unit),
                            unfinished=unfinished_verify_cards(inp.tasks, unit))
    if not assessable:
        spent_fix = decision is not None and decision["choice"] == "complete_fix" \
            and parse_retry_decision_stamp(newest.get("body")) == decision["id"]
        return ("build_allowed", decision, None) if spent_fix else ("verify", None, None)
    card = _current_card(ctx, unit, newest)
    if card is None:
        return "not_started", None, None
    return ("owner_decision" if assessment_awaiting(card.get("status")) == "owner_decision" else "assessment"), None, card


def _unit_view(ctx: _Ctx, unit: Optional[str], entry: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    builds = unit_builds(ctx.inp.tasks, unit)
    if not builds:
        return None
    state, decision, card = _state(ctx, unit, entry, builds)
    if state is None:
        return None
    directed = state == "verify" and decision is not None
    if state in _DECISION_STATES and decision is not None:
        card = next((t for t in ctx.inp.tasks if str(t.get("id")) == decision["assessment_card_id"]), None)
    else:
        decision = None
    amendment = _amendment(ctx, decision, unit)
    result = _result(ctx, card, unit, builds) if card is not None else None
    used, limit = int((entry or {}).get("retries") or 0), ctx.inp.max_retries
    block = _block(ctx, amendment if state == "amendment" else card)
    status, label, sentence = _words(state, card=card, result=result, decision=decision, used=used, limit=limit,
                                     amended=amendment_done(ctx.inp.tasks, decision, ctx.workstream, unit),
                                     mode=ctx.inp.mode, directed=directed, block=block)
    reason = blocked_reason(state, sentence, card=card, result=result, decision=decision, used=used, mode=ctx.inp.mode, block=block)
    ended = _ended_words(ctx, (card or {}).get("id"), result is not None and result.usable) if state == "owner_decision" else ("", "")
    if ended[1]:
        status, (label, sentence), reason = "warn", ended, ended[1]
    detail = {"state": state, "status": status, "label": label, "sentence": sentence, "featured": state in FEATURED,
              "assessment": result.served if result is not None else None,
              "decision": _decision(ctx, decision) if decision is not None else None,
              "amendment": _card(ctx, amendment) if amendment is not None else None}
    live = card if state == "assessment" and _status(card) == "running" else \
        amendment if state == "amendment" and _status(amendment) == "running" else None
    acts = decision_actions(ctx, unit, card, result) if state == "owner_decision" and card and result else []
    item = {"state": state, "status": status, "card_id": safe_card_id(card.get("id")),
            "created_ms": epoch_ms(card.get("created_at")), "round": result.served["after_round"] if result else None,
            "used": used, "limit": limit, "early": retry_options.stopped_early(card, used, limit), "outcome": result.outcome if result else None,
            "recommendation": result.served["recommendation"] if result else None} \
        if card is not None and state in ("assessment", "owner_decision") else None
    review = None
    if item is not None and card is not None and result is not None and state == "owner_decision":
        meta = _outcome_metadata(ctx, card, unit)
        review = retry_options.review(ctx.inp, ctx.workstream, unit, card, acts, meta=meta, violations=result.violations,
                                      shown=result.shown, used=used, roots=ctx.roots)
        item.update(review_key=review.served["review_key"] if review else None, scope=review.scope if review else None,
                    lines=retry_options.question_lines(card, meta, review, used=used, limit=limit, usable=result.usable,
                                                       roots=ctx.roots))
    return {"build_id": str(builds[-1]["id"]), "detail": detail, "actions": acts, "item": item, "blocked_reason": reason,
            "review": review.served if review is not None else None,
            "live": None if live is None else {"badge": "Assessing" if state == "assessment" else "Amending",
                                               "card_id": str(live["id"])}}


def unit_views(inp: Optional[RetryInputs], workstream: str, cards: Sequence[Card], attempts: Mapping[str, Attempt],
               roots: Sequence[str] = ()) -> dict[str, dict[str, Any]]:
    """Each stamped Unit's (the implicit one too) Retry-limit view, keyed by its newest Build Card id (the served
    Unit holding that Card carries it): ``{build_id, detail, actions, item, blocked_reason, live}``. Empty without inputs or while the
    Decision Trail is unreadable (unknown evidence authorizes nothing)."""
    if inp is None or inp.decisions is None or inp.receipts is None:
        return {}
    ctx = _Ctx(inp, workstream, {str(c.get("id")): c for c in cards}, attempts, roots)
    entries = unit_retries(inp.tasks, inp.runs, inp.records, max_retries=inp.max_retries, implicit_unit=True)["by_unit"]
    units = {parse_unit_slug(t.get("body")) for t in inp.tasks if classify_phase_from_card(t) == "build"}
    views = (_unit_view(ctx, unit, entries.get(unit)) for unit in sorted(units, key=lambda u: (u is not None, u or "")))
    return {v["build_id"]: v for v in views if v is not None}


SUMMARY_KEYS: tuple[str, ...] = ("state", "status", "label", "sentence", "featured")
LIVE_LINES: dict[str, str] = {"Assessing": "Retry assessment · Running", "Amending": "Amendment · Running"}


def view_of(views: Mapping[str, Mapping[str, Any]], cards: Sequence[Card], terminal: bool
            ) -> Optional[Mapping[str, Any]]:
    """The view of the served Unit holding a view's newest Build Card; ``None`` once it is merged or closed."""
    ids = {str(c.get("id")) for c in cards}
    return None if terminal else next((v for k, v in views.items() if k in ids), None)


def apply(detail: Mapping[str, Any], view: Optional[Mapping[str, Any]], attempts: Mapping[str, Attempt],
          cards: Sequence[Card]) -> dict[str, Any]:
    """The Unit ``detail`` with its ``retry_limit`` and ``retry_review``; while the assessment or amendment Card runs, the Unit is served
    running with the neutral ``Assessing`` / ``Amending`` badge and that Card's current-attempt clock (§8.4)."""
    out = {**detail, "retry_limit": view["detail"] if view is not None else None,
           "retry_review": view["review"] if view is not None else None}
    live = view["live"] if view is not None else None
    card = next((c for c in cards if live is not None and str(c.get("id")) == live["card_id"]), None)
    if live is None or card is None:
        return out
    active, anchors = round_clock([card], attempts)
    return {**out, "state": "running", "badge": live["badge"], "tone": None, "active_seconds": active,
            "live_anchors_ms": anchors, "anchor_epoch_ms": anchors[0] if anchors else None}


def amendment_ids(inp: Optional[RetryInputs]) -> frozenset[str]:
    """Every amendment Card of a recorded decision (its stamp), served on its Unit and never as a framing step."""
    return frozenset() if inp is None else frozenset(str(t.get("id")) for t in inp.tasks
                                                       if parse_amendment_stamp(t.get("body")))


def summary(value: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The list summary's ``retry_limit``: only its five summary fields."""
    return None if value is None else {k: value[k] for k in SUMMARY_KEYS}
