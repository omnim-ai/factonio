"""The identities one Desktop plan choice is pinned to (Pure Core, zero I/O), and whether the owner already made it."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .plan_review import (
    ASK, AWAITING, CHANGES_REQUESTED, CHOICE_STATES, HELD, HOLD, REQUEST_CHANGES, NotReady, OwnerChoice, Plan, Producer,
    choice_terms, plan_state, request_due, standing_request,
)

PIN_NAMES = ("producer_card_id", "run_id", "version", "period", "generation", "terms_digest", "choice")
ALREADY_HELD = "This exact plan is already on hold."


def plan_pins(plan: Plan, choice: str) -> Optional[dict[str, Any]]:
    """The pins of ``choice`` on ``plan`` as it is now, ``None`` when it cannot be decided."""
    if not isinstance(plan.result, Producer) or plan.checkpoint.policy != ASK or plan.checkpoint.period is None:
        return None
    terms = choice_terms(plan, choice)
    return {"producer_card_id": plan.result.card_id, "run_id": plan.result.run_id, "version": plan.version,
            "period": plan.checkpoint.period, "generation": terms.generation, "terms_digest": terms.terms_digest,
            "choice": choice}


def _recorded_pins(choice: OwnerChoice) -> dict[str, Any]:
    recorded = {name: choice.evidence.get(name) for name in PIN_NAMES}
    return {**recorded, "producer_card_id": choice.card_id}


def pinned_choice(plan: Plan, pins: Mapping[str, Any], why: Optional[str]) -> Optional[str]:
    """The decision that already is the confirmation ``pins`` with feedback ``why``: the newest owner choice, still about
    the current plan (or about the one its own unfinished revision Card replaces) in the current enabling period."""
    checkpoint, result = plan.checkpoint, plan.result
    if checkpoint.policy != ASK or not checkpoint.choices:
        return None
    newest = checkpoint.choices[-1]
    revising = isinstance(result, NotReady) and result.revision is not None \
        and result.revision.decision_id == newest.row_id
    if newest.period != checkpoint.period or newest.why != why or not (revising or newest.version == plan.version):
        return None
    recorded = _recorded_pins(newest)
    shown_after = {**recorded, "generation": len(checkpoint.choices)}
    return newest.row_id if dict(pins) in (recorded, shown_after) else None


def offered_choices(plan: Plan) -> list[tuple[dict[str, Any], Optional[str]]]:
    """``(pins, disabled reason)`` of each choice Desktop offers on ``plan``: all three while it waits (Hold disabled
    once held); of a version closed by a request for changes only that request again while its delivery is still due,
    or a new one once it no longer applies; else none."""
    state, choices = plan_state(plan), tuple(CHOICE_STATES)
    if state == CHANGES_REQUESTED:
        request = standing_request(plan)
        if request is not None:
            due = request_due(plan, request.row_id)
            return [] if due is None else [(_recorded_pins(due), None)]
        choices = (REQUEST_CHANGES,)
    elif state not in (AWAITING, HELD):
        return []
    found = [(plan_pins(plan, choice), ALREADY_HELD if (choice, state) == (HOLD, HELD) else None) for choice in choices]
    return [(pins, reason) for pins, reason in found if pins is not None]
