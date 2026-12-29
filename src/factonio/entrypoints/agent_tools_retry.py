"""Retry-limit agent surfaces: the approval-gated ``factonio_record_retry_decision`` tool, its ``pre_tool_call``
gate, the ``kanban_complete`` gate of the read-only assessment Card and the ``factonio_spawn_amendment`` tool. Policy
lives in `verification.retry_assessment` and `orchestrator.retry_limit`; this module only binds arguments and renders
directives."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Callable, Optional

from ..config.config import in_worker_context, is_worker_profile
from ..foundation.vocabulary import AMENDMENT_REASONS, RETRY_OUTCOMES, StateUnknown
from .agent_tools_common import completion_metadata, ToolSpec, UNIT_SCHEMA
from .agent_tools_policy import approve_directive, decide_policy_gate, registered_entry

RECORD_RETRY_DECISION = "factonio_record_retry_decision"
_DECISION_FIELDS = ("workstream", "assessment_card_id", "choice", "why")

RECORD_RETRY_DECISION_DESCRIPTION = (
    "Record the owner's one Retry-limit decision for a Unit after its assessment Card is done: `choice` is "
    "complete_fix, different_approach, spec_conflict or verification_problem, with the owner's `why`. In a quick "
    "Workstream different_approach and spec_conflict need no Specification amendment: the owner's typed `why` is the "
    "binding direction of the next Build, never the assessment's recommendation. Always asks the human to approve "
    "exactly these arguments; refused in workers, with approvals off, under YOLO or unattended."
)
RECORD_RETRY_DECISION_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "repo": {"type": "string", "description": "Registered Repository slug or 'owner/repo'."},
        "workstream": {"type": "string", "description": "Workstream slug."},
        "unit": {**UNIT_SCHEMA, "description": "Unit slug; omit for the Workstream's implicit Unit."},
        "assessment_card_id": {"type": "string", "description": "The Unit's newest, done assessment Card id."},
        "choice": {"type": "string", "enum": list(RETRY_OUTCOMES), "description": "The owner's choice."},
        "why": {"type": "string", "description": (
            "The owner's own reason, recorded on the Decision Trail; in a quick Workstream it directs the next Build "
            "under different_approach / spec_conflict.")},
    },
    "required": ["repo", "workstream", "assessment_card_id", "choice", "why"],
}


def decision_key(args: Any) -> Optional[tuple[Any, ...]]:
    """Every effect-bearing argument of one call (``None``: fail closed on a missing or non-string one)."""
    if not isinstance(args, Mapping) or ("unit" in args and not isinstance(args["unit"], str)):
        return None
    entry = registered_entry(args.get("repo"))
    values = [args.get(f) for f in _DECISION_FIELDS]
    if entry is None or not all(isinstance(v, str) and v.strip() for v in values):
        return None
    return (RECORD_RETRY_DECISION, str(entry["slug"]), values[0], values[1], args.get("unit"), *values[2:])


def _evidence_token(args: Mapping[str, Any]) -> str:
    """The evidence the choice rests on now: an approval of it is none of a later assessment run, edit or delivery."""
    from ..orchestrator.retry_limit import registered_repo
    from ..orchestrator.retry_pins import evidence_token

    return evidence_token(registered_repo(args["repo"]), args["workstream"], args.get("unit"), args["choice"])


def _approval_message(key: tuple[Any, ...], effect: str) -> str:
    _, slug, workstream, card_id, unit, choice, why = key
    directs = " This why is the binding direction of the next Build; no amendment." if effect == "directed_build" else ""
    return (f"Record the owner's Retry-limit decision {choice} for {unit or 'the implicit Unit'} of Workstream "
            f"{workstream} in {slug} on assessment Card {card_id}, why: {why!r}.{directs}")


def _block_reason(is_worker: bool, decision: str) -> str:
    if is_worker:
        return "is owner-only and refused in the factonio worker profile and Kanban worker runs"
    if decision != "approve":
        return "needs a human approval but this session has approvals off, YOLO active or no interactive human"
    return "needs a registered repo and non-blank workstream, assessment_card_id, choice and why (unit a string)"


def _validated(args: Mapping[str, Any]) -> tuple[Optional[str], str]:
    """``(refusal, effect)``: the recorder's refusal (``None``: it would record) and the choice's effect."""
    from ..orchestrator.retry_limit import require_undecided, validate_retry_decision

    try:
        row = validate_retry_decision(args["repo"], args["workstream"], args.get("unit"), args["assessment_card_id"],
                                      args["choice"], args["why"])
        require_undecided(row["evidence"]["assessment_card_id"])
    except (ValueError, StateUnknown) as exc:
        return str(exc), ""
    return None, str(row["effect"])


def retry_decision_gate(ctx: Any, args: Any, *, approvals_off: bool, yolo: bool, interactive_human: bool,
                        register: Callable[[str, tuple[Any, ...]], None]) -> dict[str, Any]:
    """``pre_tool_call`` directive: ``block`` in workers, whenever no human can approve and for a decision that does
    not bind to its assessment Card (`validate_retry_decision`) or is already recorded (`require_undecided`), else
    ``approve`` with a non-authorizing pending escalation (``register``) for exactly these arguments and this evidence."""
    from ..orchestrator.retry_limit import OWNER_SURFACES

    is_worker = is_worker_profile(ctx)
    decision = decide_policy_gate(is_worker=is_worker, policy="ask", approvals_off=approvals_off, yolo=yolo,
                                  interactive_human=interactive_human)
    key = decision_key(args)
    if decision != "approve" or key is None:
        return {"action": "block", "message": f"BLOCKED: {RECORD_RETRY_DECISION} {_block_reason(is_worker, decision)}. "
                                              f"The owner uses {OWNER_SURFACES}."}
    evidence = _evidence_token(args)  # before the checks: what changes under them is not what was approved
    refusal, effect = _validated(args)
    if refusal is not None:
        return {"action": "block", "message": f"BLOCKED: {RECORD_RETRY_DECISION} refused, nothing was recorded: "
                                              f"{refusal}."}
    return approve_directive((*key, evidence), _approval_message(key, effect), register)


def record_approved_decision(args: dict[str, Any], consume: Callable[[tuple[Any, ...]], bool]) -> dict[str, Any]:
    """The tool handler: refuse workers, then record only what a consumed one-shot human approval names."""
    from ..orchestrator.retry_limit import OWNER_SURFACES, record_retry_decision

    if in_worker_context():
        raise PermissionError(f"{RECORD_RETRY_DECISION} is owner-only and refused in workers; the owner uses "
                              f"{OWNER_SURFACES}.")
    key = decision_key(args)
    evidence = None if key is None else _evidence_token(args)
    if key is None or evidence is None or not consume((*key, evidence)):
        raise PermissionError(f"{RECORD_RETRY_DECISION} refused: no human approval was granted for exactly these "
                              "arguments on the evidence as it is now (approvals are one-shot and expire); nothing was "
                              "recorded.")
    return record_retry_decision(args["repo"], args["workstream"], args.get("unit"), args["assessment_card_id"],
                                 args["choice"], args["why"], actor="human", approved=evidence)


def assessment_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own assessment Card: block until its
    metadata holds a valid outcome (`retry_assessment.assessment_handoff_failures`); ``None`` for any other Card."""
    from ..orchestrator.retry_limit import load_assessment_card
    from ..verification.retry_assessment import assessment_handoff_failures, required_inventory_ids

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_assessment_card(card_id) if card_id else None
    if card is None:
        return None
    failures = assessment_handoff_failures(completion_metadata(args), required_inventory_ids(card.get("body")))
    if not failures:
        return None
    return {"action": "block", "message": (
        "BLOCKED: kanban_complete of a Retry-limit assessment Card needs metadata with exactly one outcome, its why, "
        f"a recommendation and, for complete_fix, the full inventory: {'; '.join(failures)}. Fix the metadata and "
        "retry kanban_complete.")}


def acceptance_handoff_directive(args: Any, run_id: Optional[int]) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own acceptance checking Card in run ``run_id``:
    block until its metadata is a whole result, then have Hermes store the name of this one submission with the run, over any
    the worker supplied; ``None`` for any other Card."""
    from ..orchestrator import checked_handoff

    card_id, metadata = (os.environ.get("HERMES_KANBAN_TASK") or "").strip(), completion_metadata(args)
    found = checked_handoff(card_id, metadata, run_id) if card_id else None
    if found is None:
        return None
    failures, submission = found
    return {"action": "modify", "args": {"metadata": {**metadata, **submission}}} if not failures else {
        "action": "block", "message": (
            f"BLOCKED: kanban_complete of an acceptance checking Card needs the result its Card describes: {'; '.join(failures)}. "
            "Fix the metadata and retry kanban_complete.")}


_ACCEPTANCE_OPTIONS = frozenset({"repo", "workstream", "title", "body", "unit", "acceptance_failure"})


def report_acceptance_failure(args: Mapping[str, Any], session_id: Optional[str]) -> dict[str, Any]:
    """The answer of ``factonio_spawn_build`` to a call that names ``acceptance_failure``, even as null: never a Build."""
    from ..orchestrator import request_acceptance_assessment

    if args.keys() - _ACCEPTANCE_OPTIONS:
        raise ValueError("acceptance_failure takes only repo, workstream, title, body and an optional unit beside it; nothing "
                         "was created.")
    return request_acceptance_assessment(args["repo"], args["workstream"], args["acceptance_failure"], unit=args.get("unit"),
                                         session_id=session_id)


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
