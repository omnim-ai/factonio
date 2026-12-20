"""The `/v2` read models of the owner's plan review (#472), pure presentation of `metrics.plan_review`: a Workstream's
list-safe summary, the one Needs you item fact, and the `GET /v2/inbox/{item_id}` detail with the whole served public
plan and its `ActionV2` choices (never on a list). The facts come from `metrics.plan_facts` (loaded with `presenter`), as for the gate."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from ..metrics.plan_facts import Presentable
from ..metrics.plan_review import CHOICE_LABELS, PlanFacts
from . import actions
from .served import plan_presentable, served_plan

ITEM_STATES = ("pending", "held")  # the states that put one ``plan_review`` item in Needs you
WORKER_REASON = "Plan decisions are the owner's: they cannot be recorded from a Factonio worker."
CONSEQUENCES: dict[str, str] = {
    "approve": "Approves this plan revision for every Unit: Design (when it applies) and Build may start. It never "
               "approves Design, waives Verify or permits a push or landing.",
    "request_changes": "Sends your feedback to one Define revision in this Workstream; Design and Build stay gated "
                       "until the revised plan is reviewed.",
    "hold": "Keeps the plan waiting for a later choice; nothing starts and the Workstream is not paused.",
}


def presenter(roots: Sequence[str] = ()) -> Presentable:
    """The served-text policy `metrics.plan_facts` loads with: whether this surface can serve a plan whole."""
    return lambda text: plan_presentable(text, roots)


def summary(view: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The list-safe ``plan_review`` of a Workstream or Inbox item (``None`` when no review applies): no plan text."""
    return None if view is None else {"state": view["state"], "spec_digest": view["spec_digest"]}


def attention_fact(view: Optional[Mapping[str, Any]], created_ms: Optional[int]) -> Optional[dict[str, Any]]:
    """What the inbox builds the one ``plan_review`` item from: a ``pending`` or ``held`` review only."""
    if view is None or view["state"] not in ITEM_STATES:
        return None
    return {"card_id": view["card_id"], "run_id": view["run_id"], "created_ms": created_ms,
            "request_key": view["request_key"], "review": summary(view)}


def plan_actions(facts: PlanFacts, view: Mapping[str, Any], worker: bool) -> list[dict[str, Any]]:
    """One `ActionV2` per allowed choice, pinned to exactly this presentation (disabled in a worker context)."""
    return [actions.record_plan_decision_action(
        repo=str(facts.repo), workstream=facts.workstream, card_id=view["card_id"], expected_run_id=view["run_id"],
        spec_digest=view["spec_digest"], request_key=view["request_key"], choice=choice, label=CHOICE_LABELS[choice],
        consequence=CONSEQUENCES[choice], disabled_reason=WORKER_REASON if worker else None)
        for choice in view["choices"]]


def detail_block(facts: PlanFacts, view: Mapping[str, Any], text: Optional[str], roots: Sequence[str],
                 worker: bool) -> dict[str, Any]:
    """The `GET /v2/inbox/{item_id}` ``plan_review``: identity, the whole served public text (``redacted``: host paths
    shown as placeholders; a presentable plan withholds no line) and the actions of this review only."""
    served = served_plan(text, roots) if text is not None and view["state"] != "unavailable" else None
    return {"state": view["state"], "spec_digest": view["spec_digest"], "card_id": view["card_id"],
            "run_id": view["run_id"], "request_key": view["request_key"], "unchanged": bool(view["unchanged"]),
            "text": None if served is None else served.text,
            "redacted": bool(served is not None and served.placeholders),
            "withheld_lines": 0 if served is None else served.withheld_lines,
            "actions": plan_actions(facts, view, worker) if served is not None else []}
