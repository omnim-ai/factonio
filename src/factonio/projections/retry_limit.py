"""`/v2` Retry-limit step of a Unit (pure, zero I/O): the served ``retry_limit`` (`unit_views`), the running
``Assessing`` / ``Amending`` header, the four ``record_retry_decision`` actions and the facts of its inbox item.

Every rule is `verification.retry_assessment`'s and the existing budget's: this module re-derives, read-only, the very
inputs `orchestrator.retry_limit.guard_retry_limit` reads (`workstream_reads.load_retry_inputs`) and never calls it,
because that guard spawns the assessment Card. First match (after a merged or closed Unit, which serves nothing):
no decision and a Build allowed -> none; ``verification_problem`` -> ``stopped``; awaiting the amendment ->
``amendment``; an allowed Build with an unfinished Verify Card -> ``verify`` (the grant stays unspent); an owner-directed decision (`decision_effect` ``directed_build``) whose newest Build has no new
rejection -> ``verify``; a Build allowed under the decision, or its one stamped ``complete_fix`` Build not yet
assessable -> ``build_allowed``; the newest round not assessable -> ``verify``; no current assessment Card ->
``not_started``; that Card not done -> ``assessment``; done -> ``owner_decision``. Choices whose owner reason directs
the next Build serve the required ``why`` input. Served text is folded, barrier / host-path scrubbed and
capped (``text_truncated`` says so); counts and choice eligibility always use the full evidence.
"""

from __future__ import annotations

from typing import Any, Collection, Mapping, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, barrier_text, names_any
from ..verification.findings_ledger import (
    newest_round_has_evidence, unfinished_verify_cards, unit_builds,
)
from ..verification.panel import classify_phase_from_card, parse_unit_slug, summarize_unit_retries
from ..verification.recurrence import (
    INCONSISTENT_EPISODE, PENDING_EPISODE, UNAVAILABLE_EPISODE, RetryAuthority, RetrySnapshot, report_names,
    retry_authority,
)
from ..verification.retry_assessment import (
    OUTCOMES, amendment_done, assessment_awaiting, assessment_result_failures, bound_amendments, can_assess,
    completed_result, decision_effect, decision_mode, newest_assessment, newest_run_id, own_records, owner_reason_required,
    parse_amendment_stamp, parse_retry_decision_stamp, requires_diagnosis, stop_counts, withheld_terms,
)
from ..verification.review_correction import shown_finding_id
from ..verification.rounds import retries
from . import actions
from .served import served_text
from .workstream_units import Attempt, card_view, epoch_ms, round_clock, safe_card_id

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
_FRESH = "When it is done, Builds start again with a fresh limit of {limit}."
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
             "If verification rejects it, Builds continue with a fresh limit of {limit}.")
DIRECTED_CONSEQUENCES: dict[str, str] = {
    "different_approach": "The next Build takes the approach you describe. " + _DIRECTED,
    "spec_conflict": "The next Build follows the change to the request you describe. " + _DIRECTED,
}
DIRECTED_VERIFY = ("The Build your decision directed is being verified. Only a new rejection lets another Build "
                   "follow it.")
GRANTED_VERIFY_LABEL = "Waiting for verification"
GRANTED_VERIFY = "Your decision still allows the next Build. It starts only when the running verification has finished."
UNUSABLE_LABEL = "Finished without a usable result"
UNUSABLE_SENTENCE = "No choice can be recorded from it."
ARCHIVED_LABEL = "Archived without an answer"
ARCHIVED_SENTENCE = ("The Retry assessment was archived before you decided. It still holds the next Build; no choice "
                     "can be recorded until it is restored and done.")
UNAVAILABLE_LABEL = "Its proof cannot be read"
UNAVAILABLE_SENTENCE = ("A record behind this assessment cannot be read or contradicts the Trail. It still holds the "
                        "next Build; no choice works until it is restored.")
WITHHELD_SENTENCE = "a term it would record or hand over must be withheld from workers. It needs a new assessment run."
_FINISH = "No Build starts until it finishes and you decide."
LANE_REASONS: dict[str, str] = {
    status: f"The Retry assessment is {word}. You decide what happens next when it finishes."
    for status, word in (("running", "running"), ("pending", "queued"), ("warn", "blocked"))}
HEADLINE = "Retry limit reached: decide what happens to this Unit"
REPEAT_HEADLINE = "Repeated defect: decide what happens to this Unit"
WHO_CAN_ACT = ("The owner, in the dashboard, with `hermes factonio retry-decision` or the approval-gated "
               "`factonio_record_retry_decision` tool.")
ENDPOINT = "/retry-decision"
TEXT_MAX, FIELD_MAX, ROWS_MAX, OWNER_WHY_MAX = 600, 240, 12, actions.WHY_MAX_LENGTH
_DECISION_STATES = frozenset({"build_allowed", "amendment", "stopped"})


class RetryInputs(NamedTuple):
    """One workstream's Retry-limit inputs, exactly what the Build guard reads (`workstream_reads.load_retry_inputs`).
    ``decisions`` / ``receipts`` are ``None`` when `trail.db` exists but cannot be read: nothing is served then."""

    repo: Optional[Mapping[str, Any]]  # the registered Repository entry (``slug``, ``repo``), else None
    max_retries: Optional[int]
    tasks: Sequence[Card]  # every Card, archived too, Kanban order, with ``body``, ``seq`` and ``parents``
    runs: Mapping[str, Sequence[Mapping[str, Any]]]  # card id -> full runs, oldest first
    keys: Mapping[str, str]  # card id -> its Kanban idempotency key
    decisions: Optional[Sequence[Mapping[str, Any]]]  # ``retry_limit_decision`` rows, append order
    receipts: Optional[Sequence[Mapping[str, Any]]]  # Mechanical Verification rows, append order
    spawns: Sequence[Mapping[str, Any]]  # the assessments' and Builds' creation and completion rows, append order
    mode: Optional[str] = None  # the Workstream's resolved mode (start evidence first), as the Build guard reads it
    restricted: Optional[Sequence[str]] = ()  # the hidden scenario files' names (``None``: they could not be listed)


def outcome_name(code: str, mode: Optional[str]) -> str:
    """The served name of choice ``code`` in a Workstream of ``mode``."""
    return DIRECTED_NAMES[code] if owner_reason_required(mode, code) else OUTCOME_NAMES[code]


def _lower(code: str, mode: Optional[str]) -> str:
    name = outcome_name(code, mode)
    return name[0].lower() + name[1:]


def _status(card: Optional[Card]) -> str:
    return str((card or {}).get("status") or "").strip().lower()


def _text(value: Any, cap: int, roots: Sequence[str], hidden: Optional[Collection[str]], *, typed: bool = False
          ) -> tuple[Optional[str], bool]:
    """``(served text, cut)``: line breaks folded, withheld whole when it names holdout, a host path or a ``hidden``
    name (`report_names`; ``None``: unknown), any other unsafe reference in it withheld (`barrier_text`; not in what the
    owner ``typed``), capped."""
    if not isinstance(value, str) or not value.strip():
        return None, False
    folded = " ".join(value.split())
    if hidden is None or names_any(folded, hidden):
        return HOLDOUT_REDACTED, False
    if served_text(folded, cap, roots) is None:
        return HOLDOUT_REDACTED, False
    shown = served_text(folded if typed else barrier_text(folded), cap, roots) or HOLDOUT_REDACTED
    exact = value.strip()  # shown as it is recorded when it is one line: its spaces can be part of the repair
    return exact if shown == folded and exact.isprintable() and len(exact) <= cap else shown, len(folded) > cap


class _Ctx(NamedTuple):
    inp: RetryInputs
    workstream: str
    cards: Mapping[str, Card]  # the served Thread Cards by id (live only)
    attempts: Mapping[str, Attempt]
    roots: Sequence[str]


def _card(ctx: _Ctx, row: Card) -> dict[str, Any]:
    """The `CardV2` of a full Card row: its Thread Card when live, else the row's own facts (no clock)."""
    cid = str(row.get("id"))
    live = ctx.cards.get(cid)
    fallback = {"id": cid, "title": row.get("title"), "status": row.get("status"),
                "phase": classify_phase_from_card(row), "model": row.get("model_override")}
    return card_view(live if live is not None else fallback, ctx.attempts, ctx.roots)


def _after_round(ctx: _Ctx, card: Card, builds: Sequence[Card]) -> Optional[int]:
    """The round of the Build the assessment Card was created for (its idempotency key), never today's round."""
    key = ctx.inp.keys.get(str(card.get("id"))) or ""
    build_id = key.rsplit(":", 1)[-1] if key.startswith("retry-assessment:") else None
    return next((n for n, b in enumerate(builds, start=1) if str(b["id"]) == build_id), None)


def _inventory(items: Sequence[Any], roots: Sequence[str], hidden: Optional[Collection[str]]
               ) -> tuple[list[dict[str, Any]], bool]:
    rows, cut = [], len(items) > ROWS_MAX
    for item in items[:ROWS_MAX]:
        row: dict[str, Any] = {"finding_ids": []}
        for fid in item["finding_ids"]:
            text, clipped = _text(shown_finding_id(fid, hidden), FIELD_MAX, roots, hidden)
            row["finding_ids"].append(text or HOLDOUT_REDACTED)
            cut = cut or clipped
        for key in ("location", "violation", "fix"):
            row[key], clipped = _text(item[key], FIELD_MAX, roots, hidden)
            row[key] = row[key] or HOLDOUT_REDACTED
            cut = cut or clipped
        rows.append(row)
    return rows, cut


class _Result(NamedTuple):
    served: dict[str, Any]  # `RetryAssessmentV2`
    usable: bool
    outcome: Optional[str]
    violations: int  # the full inventory's size (0 without a complete one)
    recommendation: Optional[str]
    failures: dict[str, list[str]]  # choice -> `retry_choice_failures`
    withheld: frozenset[str]  # the choices whose terms could not be recorded or delivered as they are worded


def _assessed_mode(mode: Optional[str], decision: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The mode a recommendation is worded in: the one the owner decided it in (recorded with the ``decision``), whatever
    they chose instead; an amendment recorded without its mode was never about a request."""
    if decision is None:
        return mode
    return decision.get("mode") or (None if decision.get("effect") == "amendment" else mode)


def _result(ctx: _Ctx, card: Card, builds: Sequence[Card], decision: Optional[Mapping[str, Any]],
            hidden: Optional[Collection[str]]) -> _Result:
    """The assessment Card's `RetryAssessmentV2`: outcome, why, recommendation and inventory only from a valid
    result, a repeated-defect one with its diagnosis (`assessment_result_failures`), the inventory only when
    complete. Under a recorded ``decision`` the result it approved, never a later completion's."""
    meta = decision["result"] if decision is not None else completed_result(ctx.inp.runs.get(str(card["id"])))
    body, mode = card.get("body"), _assessed_mode(ctx.inp.mode, decision)
    usable = not assessment_result_failures(meta, body)
    failures = {c: assessment_result_failures(meta, body, c) for c in OUTCOMES}
    full = list(meta["inventory"]) if not failures["complete_fix"] else []
    inventory, cut = _inventory(full, ctx.roots, hidden)
    why, why_cut = _text(meta.get("why"), TEXT_MAX, ctx.roots, hidden) if usable else (None, False)
    rec, rec_cut = _text(meta.get("recommendation"), TEXT_MAX, ctx.roots, hidden) if usable else (None, False)
    outcome = meta["outcome"] if usable else None
    served = {"card": _card(ctx, card), "after_round": _after_round(ctx, card, builds), "outcome": outcome,
              "outcome_label": outcome_name(outcome, mode) if outcome else None, "why": why, "recommendation": rec,
              "inventory": inventory, "text_truncated": cut or why_cut or rec_cut}
    return _Result(served, usable, outcome, len(full), rec, failures, _withheld_choices(ctx, card, meta, hidden) if usable else frozenset())


def _withheld_choices(ctx: _Ctx, card: Card, meta: Mapping[str, Any], hidden: Optional[Collection[str]]) -> frozenset[str]:
    """The choices `guards.require_deliverable` refuses here, where the recommendation is the why of each one whose
    reason the owner does not type: all of them while the restricted names cannot be listed."""
    return frozenset(OUTCOMES) if hidden is None else frozenset(
        c for c in OUTCOMES if not owner_reason_required(ctx.inp.mode, c)
        and withheld_terms(card, ctx.inp.spawns, c, meta, meta.get("recommendation"), hidden))


_QUIET: dict[str, tuple[str, str, str]] = {
    "verify": ("pending", "If this round is rejected",
               "The last Retry the limit allows. If it is rejected, the assessment runs, then you decide."),
    "not_started": ("pending", "Not started", f"It starts when the orchestrator next asks for a Build. {_FINISH}"),
}


UNCOUNTED_STOP = "the Unit's Builds did not pass"


def _stopped_at(stop: tuple[Optional[int], Optional[int]]) -> Optional[str]:
    """The counts recorded when the assessment stopped the Unit (``None``: none were), never today's or the Unit's
    lifetime Retries; the same words while it runs and once it is done."""
    used, limit = stop
    return None if used is None else \
        f"the Unit stopped at {used} of {retries(limit) if limit is not None else 'an unrecorded limit'}"


def _assessment_words(card: Optional[Card], result: Optional[_Result], stop: tuple[Optional[int], Optional[int]],
                      mode: Optional[str], lifetime: int) -> tuple[str, str, str]:
    """``(status, label, sentence)`` while the assessment Card is not done (``assessment``; archived unanswered: it
    still holds, neither queued nor decidable) or once it is (``owner_decision``: with its stop counts when the Unit's
    ``lifetime`` Retries, served beside it, are others)."""
    stopped = _stopped_at(stop)
    if _status(card) == "archived":
        return "warn", ARCHIVED_LABEL, ARCHIVED_SENTENCE
    if card is not None and _status(card) == "done":
        if result is None or not result.usable or result.outcome is None:
            return "warn", UNUSABLE_LABEL, UNUSABLE_SENTENCE
        lead = f"It lists {result.violations} violations for that Build to fix. " \
            if result.outcome == "complete_fix" else ""
        shown = "" if stopped is None or stop[0] == lifetime else f"T{stopped[1:]}. "
        return "warn", f"Recommends {_lower(result.outcome, mode)}", f"{shown}{lead}No Build starts until you decide."
    if _status(card) == "running":
        return "running", "Running", f"It reviews why {stopped or UNCOUNTED_STOP}. {_FINISH}"
    if _status(card) in ("blocked", "triage"):
        return "warn", "Blocked", f"The assessment Card is blocked. {_FINISH}"
    return "pending", "Queued", f"It starts when a worker is free. {_FINISH}"


def _decided_words(state: str, choice: str, n: int, limit: Optional[int], amended: bool, mode: Optional[str]
                   ) -> tuple[str, str, str]:
    """``(status, label, sentence)`` of the three states a recorded decision governs."""
    chose, directed = f"You chose: {_lower(choice, mode)}", decision_effect(mode, choice) == "directed_build"
    if state == "stopped":
        return "skipped", chose, ("No Build follows your decision: it records no reason to direct one." if directed
                                  else "No Build follows your decision. The problem to fix is in verification, not "
                                       "in this Change.")
    if state == "amendment":
        return "pending", chose, "No Build starts until the amendment is done. Then the Retry limit starts fresh."
    if directed:
        return "pass", chose, (f"Build allowed: it follows your reason, with no amendment, under a fresh limit of "
                               f"{retries(limit)}.")
    if choice == "complete_fix" or not amended:
        return "pass", "You chose: one more Build", (f"This is the one Build your decision allows. It must fix all {n} "
                                                     "listed violations.")
    return "pass", chose, (f"The amendment is done. Builds run again with a fresh limit of "
                                                    f"{retries(limit)}.")


def _words(state: str, *, card: Optional[Card], result: Optional[_Result], decision: Optional[Mapping[str, Any]],
           stop: tuple[Optional[int], Optional[int]], limit: Optional[int], amended: bool, mode: Optional[str], directed: bool, lifetime: int
           ) -> tuple[str, str, str]:
    """``(status, label, sentence)`` of a state (Design §2); ``directed``: a ``verify`` wait under an owner-directed
    decision."""
    if state == "verify" and directed:
        return _QUIET["verify"][0], _QUIET["verify"][1], DIRECTED_VERIFY
    if state in _QUIET:
        return _QUIET[state]
    if state in ("assessment", "owner_decision"):
        return _assessment_words(card, result, stop, mode, lifetime)
    return _decided_words(state, str((decision or {}).get("choice")), result.violations if result else 0, limit,
                          amended, mode)


def _choice_reason(choice: str, result: _Result, newest: bool, mode: Optional[str], held: bool) -> Optional[str]:
    if held:
        return UNAVAILABLE_SENTENCE
    if not newest:
        return "A newer Retry assessment replaced this one; choose on the newest."
    if not result.usable:
        return f"{outcome_name(choice, mode)} cannot be chosen: the assessment finished without a usable result."
    if result.failures[choice]:
        return f"{outcome_name(choice, mode)} cannot be chosen: the assessment lists no complete fix inventory."
    if choice in result.withheld:
        return f"{outcome_name(choice, mode)} cannot be chosen: {WITHHELD_SENTENCE}"
    return None


def _consequence(choice: str, result: _Result, inp: RetryInputs) -> str:
    text = DIRECTED_CONSEQUENCES[choice] if owner_reason_required(inp.mode, choice) else CONSEQUENCES[choice]
    return text.format(n=result.violations, limit=retries(inp.max_retries))


def decision_actions(ctx: _Ctx, unit: Optional[str], card: Card, result: _Result, *, held: bool = False
                     ) -> list[dict[str, Any]]:
    """The four ``record_retry_decision`` actions of an assessment Card awaiting the owner, in `OUTCOMES` order; a
    choice the recorder would refuse, every one while the episode's proof cannot be read (``held``), is served
    disabled with its plain reason. Never authorization: `POST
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
        disabled_reason=_choice_reason(choice, result, is_newest, mode, held),
        owner_why=owner_reason_required(mode, choice)) for choice in OUTCOMES]


def _decision(ctx: _Ctx, decision: Mapping[str, Any], hidden: Optional[Collection[str]]) -> dict[str, Any]:
    row = next((r for r in ctx.inp.decisions or () if r.get("id") == decision["id"]), {})
    why, _ = _text(decision.get("why"), OWNER_WHY_MAX, ctx.roots, hidden, typed=decision.get("why_source") == "owner")
    return {"id": str(decision["id"]), "choice": decision["choice"],
            "choice_label": outcome_name(decision["choice"], decision_mode(ctx.inp.mode, decision)),
            "why": why or "", "decided_ms": epoch_ms(row.get("ts"))}


def _amendment(ctx: _Ctx, decision: Optional[Mapping[str, Any]], unit: Optional[str]) -> Optional[Card]:
    if decision is None:
        return None
    stamped = bound_amendments(ctx.inp.tasks, decision, ctx.workstream, unit, (ctx.inp.repo or {}).get("repo"))
    return stamped[-1] if stamped else None


def _waiting(ctx: _Ctx, unit: Optional[str], builds: Sequence[Card], decision: Optional[Mapping[str, Any]],
             card: Optional[Card], pending: bool) -> tuple[Optional[str], Optional[Mapping[str, Any]], Optional[Card]]:
    """The state of a refused Build: ``verify`` until the newest round can be assessed, then the assessment's."""
    inp, newest = ctx.inp, builds[-1]
    assessable = pending or can_assess(
        newest, runs=inp.runs.get(newest["id"]), unfinished=unfinished_verify_cards(inp.tasks, unit),
        has_evidence=newest_round_has_evidence(inp.tasks, inp.runs, inp.receipts or (), unit=unit))
    if not assessable:
        spent_fix = decision is not None and decision["choice"] == "complete_fix" \
            and parse_retry_decision_stamp(newest.get("body")) == decision["id"]
        return ("build_allowed", decision, None) if spent_fix else ("verify", None, None)
    if card is None:
        return "not_started", None, None
    return ((("owner_decision" if assessment_awaiting(card.get("status")) == "owner_decision" else "assessment"),
             None, card))


def _authority(ctx: _Ctx, unit: Optional[str], entry: Optional[Mapping[str, Any]]) -> RetryAuthority:
    """The Build guard's `retry_authority` over this read's snapshot."""
    inp = ctx.inp
    return retry_authority(RetrySnapshot(
        repo=inp.repo or {}, workstream=ctx.workstream, unit=unit, max_retries=inp.max_retries, mode=inp.mode,
        tasks=inp.tasks, runs=inp.runs, keys=inp.keys, decisions=inp.decisions or (), spawns=inp.spawns, restricted=inp.restricted), entry)


def _state(ctx: _Ctx, unit: Optional[str], auth: RetryAuthority, builds: Sequence[Card]
           ) -> tuple[Optional[str], Optional[Mapping[str, Any]], Optional[Card]]:
    """``(state, governing decision, current assessment Card)`` of §8.2 (``state`` ``None``: nothing served, also while
    the newest Build's assessment is not known or the governing proof cannot be used: the guard refuses then)."""
    decision, verdict = auth.decision, auth.verdict
    if auth.stop in (UNAVAILABLE_EPISODE, INCONSISTENT_EPISODE):
        return None, None, None
    if auth.stop is None:
        if verdict["awaiting"] in ("none", "amendment"):
            return ("stopped" if verdict["awaiting"] == "none" else "amendment"), decision, None
        if verdict["awaiting"] == "verify":  # an owner-directed Build not rejected yet
            return "verify", decision, None
        if auth.granted and decision is not None and auth.unfinished:  # the grant stands, unspent
            return "verify", None, None
        if auth.granted:
            return ("build_allowed" if decision is not None else None), decision, None
    return _waiting(ctx, unit, builds, decision, auth.current, auth.stop == PENDING_EPISODE)


def _unit_view(ctx: _Ctx, unit: Optional[str], entry: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    builds = unit_builds(ctx.inp.tasks, unit)
    if not builds:
        return None
    auth = _authority(ctx, unit, entry)
    state, decision, card = _state(ctx, unit, auth, builds)
    if state is None:
        return None
    directed = state == "verify" and decision is not None
    if state in _DECISION_STATES and decision is not None:
        card = next((t for t in ctx.inp.tasks if str(t.get("id")) == decision["assessment_card_id"]), None)
    else:
        decision = None
    amendment = _amendment(ctx, decision, unit)
    hidden = report_names(ctx.inp.tasks, ctx.inp.runs, unit, ctx.inp.restricted) if card is not None else ()
    result = _result(ctx, card, builds, decision, hidden) if card is not None else None
    stop = stop_counts(card.get("body"), own_records(str(card.get("id")), ctx.inp.spawns)) if card is not None else (None, None)
    status, label, sentence = _words(state, card=card, result=result, decision=decision,
                                     stop=stop, limit=ctx.inp.max_retries,
                                     amended=amendment_done(ctx.inp.tasks, decision, ctx.workstream, unit, ctx.inp.runs,
                                                            (ctx.inp.repo or {}).get("repo")),
                                     mode=decision_mode(ctx.inp.mode, decision), directed=directed,
                                     lifetime=int((entry or {}).get("retries") or 0))
    held = bool(auth.problem) or bool(auth.unproven) and result is not None and result.usable
    if state == "verify" and auth.granted and auth.decision is not None:
        label, sentence = GRANTED_VERIFY_LABEL, GRANTED_VERIFY
    if held and card is not None:  # held, but nothing can be decided: the served choices say so too
        status, label, sentence = "warn", UNAVAILABLE_LABEL, UNAVAILABLE_SENTENCE
    detail = {"state": state, "status": status, "label": label, "sentence": sentence, "featured": state in FEATURED,
              "assessment": result.served if result is not None else None,
              "decision": _decision(ctx, decision, hidden) if decision is not None else None,
              "amendment": _card(ctx, amendment) if amendment is not None else None}
    live = card if state == "assessment" and _status(card) == "running" else \
        amendment if state == "amendment" and _status(amendment) == "running" else None
    acts = decision_actions(ctx, unit, card, result, held=held) \
        if state == "owner_decision" and card and result else []
    item = {"state": state, "status": status, "card_id": safe_card_id(card.get("id")),
            "created_ms": epoch_ms(card.get("created_at")), "round": result.served["after_round"] if result else None,
            "used": auth.used, "limit": auth.limit, "outcome": result.outcome if result else None,
            "repeated": requires_diagnosis(card.get("body")), "archived": _status(card) == "archived",
            "unavailable": held,
            "stop_counts": stop,
            "recommendation": result.served["recommendation"] if result else None} \
        if card is not None and state in ("assessment", "owner_decision") else None
    served = [str(b["id"]) for b in builds if str(b["id"]) in ctx.cards] or [str(builds[-1]["id"])]
    return {"build_id": served[-1], "detail": detail, "actions": acts, "item": item,
            "live": None if live is None else {"badge": "Assessing" if state == "assessment" else "Amending",
                                               "card_id": str(live["id"])}}


def unit_views(inp: Optional[RetryInputs], workstream: str, cards: Sequence[Card], attempts: Mapping[str, Attempt],
               roots: Sequence[str] = ()) -> dict[str, dict[str, Any]]:
    """Each stamped Unit's (the implicit one too) Retry-limit view, keyed by its newest served Build Card id (the
    served Unit holding that Card carries it; an archived newest Build is not served, but its assessment still is):
    ``{build_id, detail, actions, item, live}``. Empty without inputs or while the Decision Trail is unreadable
    (unknown evidence authorizes nothing)."""
    if inp is None or inp.decisions is None or inp.receipts is None:
        return {}
    ctx = _Ctx(inp, workstream, {str(c.get("id")): c for c in cards}, attempts, roots)
    entries = summarize_unit_retries(inp.tasks, inp.runs, max_retries=inp.max_retries, implicit_unit=True)["by_unit"]
    units = {parse_unit_slug(t.get("body")) for t in inp.tasks if classify_phase_from_card(t) == "build"}
    views = (_unit_view(ctx, unit, entries.get(unit)) for unit in sorted(units, key=lambda u: (u is not None, u or "")))
    return {v["build_id"]: v for v in views if v is not None}


SUMMARY_KEYS: tuple[str, ...] = ("state", "status", "label", "sentence", "featured")
LIVE_LINES: dict[str, str] = {"Assessing": "Retry assessment · Running", "Amending": "Amendment · Running"}


def view_of(views: Mapping[str, Mapping[str, Any]], cards: Sequence[Card], terminal: bool
            ) -> Optional[Mapping[str, Any]]:
    """The view of the served Unit holding a view's newest served Build Card; ``None`` once it is merged or closed."""
    ids = {str(c.get("id")) for c in cards}
    return None if terminal else next((v for k, v in views.items() if k in ids), None)


def apply(detail: Mapping[str, Any], view: Optional[Mapping[str, Any]], attempts: Mapping[str, Attempt],
          cards: Sequence[Card]) -> dict[str, Any]:
    """The Unit ``detail`` with its ``retry_limit``; while the assessment or amendment Card runs, the Unit is served
    running with the neutral ``Assessing`` / ``Amending`` badge and that Card's current-attempt clock (§8.4)."""
    out = {**detail, "retry_limit": view["detail"] if view is not None else None}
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
