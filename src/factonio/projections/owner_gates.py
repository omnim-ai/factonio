"""The owner's Plan, Promise and Merge-only controls of one Workstream (pure, zero I/O): already-read facts
(`owner_gate_reads`) in, one `ActionV2` per choice out, with the target and consequence each confirmation shows. The
rules are `verification.plan_pins`', `verification.promise_wait`'s and `verification.merge_only`'s; every POST decides
again on the live stores, so nothing here is a permission.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..verification.merge_only import CHOICES as LIMIT_EFFECTS
from ..verification.merge_only import REASONS, limit_pins, repo_name
from ..verification.plan_pins import offered_choices
from ..verification.plan_review import (
    CHANGES_REQUESTED, CHOICE_EFFECTS, CHOICE_NOTES, HELD, REQUEST_CHANGES, Plan, Producer, inert_lines, plan_state,
    standing_request,
)
from . import actions
from .served import safe_lines, served_lines, served_text
from .workstream_units import epoch_ms

EXCERPT_MAX = 600
_GOALS_RE = re.compile(r"^##[ \t]+Goals and acceptance criteria[ \t]*$(.*?)(?=^#{1,2}[ \t]|\Z)", re.MULTILINE | re.DOTALL)
_MARK_RE = re.compile(r"^\s*(?:#+|[-*](?:\s+\[[ xX]\])?)\s+")
_PLAN_LABELS = {"approve": "Approve plan", "hold": "Hold", REQUEST_CHANGES: "Request changes"}
_LIMIT_LABELS = {"grant": "Grant one more", "decline": "Decline"}
_STATE_WORDS = {HELD: "on hold", CHANGES_REQUESTED: "changes requested, not delivered yet"}
_LAPSED = "changes requested, but that request no longer applies; request them again"


class GateInputs(NamedTuple):
    plan: Optional[Plan]
    plan_slug: Optional[str]  # the registry slug of the plan's own Repository
    promises: Mapping[str, tuple[str, Mapping[str, Any]]]  # amendment Card id -> its Repository and `promise_pins`
    questions: Sequence[Mapping[str, Any]]  # `merge_only.open_questions`


def _unit_words(unit: Optional[str]) -> str:
    return "its implicit Unit" if unit is None else f"Unit {unit}"


def plan_excerpt(plan: Plan, roots: Sequence[str] = ()) -> Optional[str]:
    """The start of the plan's own goals as one inert line; lines the served-text policy withholds are left out."""
    spec = plan.documents[0].text if plan.documents else None
    goals = _GOALS_RE.search(spec or "")
    if goals is None:
        return None
    text = "\n".join(_MARK_RE.sub("", line) for line in inert_lines(goals.group(1), plan.places)[0])
    kept = safe_lines(served_lines(text, tuple(root.casefold() for root in roots), max_bytes=1 << 20, host_paths=True))
    return served_text(kept, EXCERPT_MAX, roots)


def plan_gate(plan: Optional[Plan], repo_slug: Optional[str], roots: Sequence[str] = ()) -> Optional[dict[str, Any]]:
    """``{card_id, repo, held, context, actions}`` of a plan the owner can decide on now, else ``None``."""
    offers = [] if plan is None or repo_slug is None else offered_choices(plan)
    if plan is None or not offers or not isinstance(plan.result, Producer):
        return None
    target, producer = plan.target, plan.result
    request = standing_request(plan)
    where = (f"{target.repository}, Workstream {target.workstream}: Define Card {producer.card_id}, run "
             f"{producer.run_id}, version {plan.version}")
    acts = []
    for pins, disabled in offers:
        choice = str(pins["choice"])
        effect = CHOICE_EFFECTS[choice] + CHOICE_NOTES.get(choice, "")
        if request is not None:
            effect = (f"Your request is recorded (decision {request.row_id}) but no Define Card delivers it yet. This "
                      "delivers the same feedback once and records nothing new.")
        acts.append(actions.plan_decision_action(
            pins={"repo": repo_slug, "workstream": target.workstream, **pins},
            label="Deliver request" if request is not None else _PLAN_LABELS[choice],
            consequence=f"{effect} Plan of {where}.", feedback=choice == REQUEST_CHANGES,
            recorded=None if request is None else request.why, disabled_reason=disabled))
    excerpt = plan_excerpt(plan, roots)
    state = plan_state(plan)
    words = _LAPSED if state == CHANGES_REQUESTED and request is None else _STATE_WORDS.get(state, "awaiting your approval")
    context = f"{where}. State: {words}."
    return {"card_id": producer.card_id, "repo": target.repository, "actions": acts, "held": state == HELD,
            "context": context if excerpt is None else f"{context} Excerpt of its goals: {excerpt}"}


def promise_action(pins: Mapping[str, Any]) -> dict[str, Any]:
    """The one approval of an amendment Card's promise change, in the wait ``pins`` name."""
    return actions.promise_approval_action(
        pins=dict(pins), label="Approve promise change",
        consequence=(f"Lets only amendment Card {pins['amendment_card_id']} ({_unit_words(pins['unit'])} of Workstream "
                     f"{pins['workstream']}, {pins['repo']}, reason {pins['reason']}) hand off changed Goals or "
                     f"Non-goals. Original promise digest: {pins['promise_digest']}. It does not answer the question or "
                     "resume the worker, and every other gate still applies."))


def limit_gate(question: Mapping[str, Any], unit_key: Optional[str]) -> dict[str, Any]:
    """``{request_id, repo, card_id, created_ms, unit_key, title, context, actions}`` of one open merge-only
    question."""
    terms, choices = question["evidence"]["terms"], tuple(LIMIT_EFFECTS)
    pins = {choice: limit_pins(question, choice) for choice in choices}
    one = pins[choices[0]]
    repo = repo_name(terms["change"])
    change = f"{repo}#{one['change_id']}"
    where = (f"Request {one['request_id']}: Change {change}, Workstream {one['workstream']}, {_unit_words(one['unit'])}, "
             f"continues Build {one['source_card_id']}. Head {one['head_sha']}, target base {one['base_sha']}. "
             f"{one['count_used']} merge-only Builds so far; the cap is {one['cap']}. Reason: {REASONS[terms['reason']]}.")
    return {"request_id": one["request_id"], "repo": repo, "card_id": one["source_card_id"],
            "created_ms": epoch_ms(question.get("ts")), "unit_key": unit_key,
            "title": f"One more merge-only Build for #{one['change_id']}?", "context": where,
            "actions": [actions.merge_only_limit_action(pins=pins[choice], label=_LIMIT_LABELS[choice],
                                                        consequence=f"{LIMIT_EFFECTS[choice]} {where}")
                        for choice in choices]}


def project(inputs: Optional[GateInputs], unit_of: Mapping[str, Optional[str]], replies: Collection[str],
            settled: Collection[str], created_ms: Mapping[str, Optional[int]],
            roots: Sequence[str] = ()) -> dict[str, Any]:
    """``{plan, promises, limits}`` of one open Workstream, each naming its own Repository as ``repo``.
    ``unit_of``: Card id -> the served key of its Unit; ``replies``: the Cards whose reply item is served; ``settled``: the
    Cards of merged or closed Units, whose Change can take no further Build; ``created_ms``: each live Card's creation time."""
    if inputs is None:
        return {"plan": None, "promises": {}, "limits": []}
    plan = plan_gate(inputs.plan, inputs.plan_slug, roots)
    return {"plan": None if plan is None else {**plan, "created_ms": created_ms.get(plan["card_id"])},
            "promises": {card_id: {"repo": repo, "action": promise_action(pins)}
                         for card_id, (repo, pins) in inputs.promises.items() if card_id in replies},
            "limits": [limit_gate(q, unit_of.get(str(q["evidence"]["terms"]["source_card_id"]))) for q in inputs.questions
                       if q["evidence"]["terms"]["source_card_id"] not in settled]}


def actions_of(gates: Mapping[str, Any], unit_of: Mapping[str, Optional[str]], unit_key: Optional[str]
               ) -> list[dict[str, Any]]:
    """The gate actions served on Unit ``unit_key``, or at Workstream level (``None``): the plan's always, a promise's or
    question's when its item is outside every Unit."""
    plan = gates["plan"]
    return [*(plan["actions"] if plan is not None and unit_key is None else ()),
            *(p["action"] for card_id, p in gates["promises"].items() if unit_of.get(card_id) == unit_key),
            *(a for limit in gates["limits"] if limit["unit_key"] == unit_key for a in limit["actions"])]
