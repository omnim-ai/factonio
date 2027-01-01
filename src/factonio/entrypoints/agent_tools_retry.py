"""The assessment handoff gate and the amendment tool."""

from __future__ import annotations

import os
from typing import Any, Callable, Optional, Sequence

from ..foundation.vocabulary import AMENDMENT_REASONS
from .agent_tools_common import completion_metadata, ToolSpec, UNIT_SCHEMA


def public_words(meta: dict[str, Any], restricted: Optional[list[str]], folders: Sequence[str] = ()) -> Callable[[str], str]:
    """What the record and the next Build may hold of the worker's words: web routes stay, secrets, folders here and hidden tests do not."""
    from ..foundation.private_text import review_text
    from ..foundation.vocabulary import hidden_names
    from ..ledger.events import stored_text

    hidden = hidden_names(meta, restricted)
    return lambda value: stored_text(review_text(value, hidden, folders), "worker")


def assessment_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own assessment Card: block until its
    metadata holds a valid outcome (`retry_assessment.assessment_handoff_failures`); ``None`` for any other Card."""
    from ..orchestrator.retry_limit import load_assessment_card
    from .. import ledger
    from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
    from ..ledger.observations import assessment_assignments, handoff
    from ..orchestrator.guards import restricted_scenario_names
    from ..verification.retry_assessment import assessment_data, assessment_handoff_failures
    from .agent_tools_verify_handoff import assigned_run, host_folders

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_assessment_card(card_id) if card_id else None
    if card is None:
        return None
    assigned_run(card, "assessment")
    stream = card["workstream"]
    restricted, folders = restricted_scenario_names(stream), host_folders()
    meta = completion_metadata(args)

    def write(events: list[ledger.Event]) -> list[ledger.New]:
        assignment = assessment_assignments(events).get(card_id)
        if not assignment:
            raise ValueError("No recorded assessment assignment for this Card.")
        failures = assessment_handoff_failures(meta, assignment["open_ids"])
        if failures:
            raise ValueError("; ".join(failures))
        data = {**assignment, **assessment_data(card, meta, public_words(meta, restricted, folders))}
        return handoff(events, data, closed=card["status"] in INACTIVE_CARD_STATUSES)

    try:
        ledger.append(stream, write)
    except ValueError as exc:
        return {"action": "block", "message": f"BLOCKED: kanban_complete of a Retry-limit assessment Card: {exc}"}
    return None


SPAWN_AMENDMENT = "factonio_spawn_amendment"
_SPAWN_AMENDMENT_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "repo": {"type": "string", "description": "Registered Repository slug or 'owner/repo'."},
        "workstream": {"type": "string", "description": "Workstream slug."},
        "unit": {**UNIT_SCHEMA, "description": "Unit slug; omit for the Workstream's implicit Unit."},
        "reason": {"type": "string", "enum": list(AMENDMENT_REASONS), "description": (
            "approach: the owner chose different_approach; spec_conflict: the owner chose spec_conflict; scenario_fix: "
            "the Unit's ledger has an open non-code finding.")},
        "brief": {"type": "string", "description": "What the amendment must change and why."},
        "idempotency_key": {"type": "string", "description": (
            "scenario_fix only: replay key. approach / spec_conflict are idempotent per owner decision.")},
    },
    "required": ["repo", "workstream", "reason", "brief"],
}


def _tool_spawn_amendment(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..orchestrator.retry_limit import spawn_amendment

    return spawn_amendment(args.get("repo"), args.get("workstream"), args.get("unit"), args.get("reason"),
                           args.get("brief"), idempotency_key=args.get("idempotency_key"),
                           session_id=kwargs.get("session_id"))


SPAWN_AMENDMENT_TOOL = ToolSpec(
    name=SPAWN_AMENDMENT,
    description=(
        "Create the Define amendment Card ([define] [amend], factonio:define) of a Unit in its Workstream: it amends "
        "spec.md, acceptance.md and the Unit's hidden scenarios together, and Build then continues on the Unit's "
        "Change. Refused for a closed or paused Workstream and unless the reason holds; an approach or scenario_fix "
        "amendment must keep the promised Goals and Non-goals."),
    parameters=_SPAWN_AMENDMENT_PARAMETERS,
    handler=_tool_spawn_amendment,
)
