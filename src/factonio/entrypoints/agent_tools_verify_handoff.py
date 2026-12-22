"""The Verify and Retry correction handoff gates: a worker's ``kanban_complete`` on its own Code Check / Behavior Check
Card is blocked until its metadata is a complete Verdict report (`findings_ledger.verify_handoff_failures`, plus
`review_correction.review_report_failures` on a Card under the review contract and
`review_correction.related_prior_failures` on one stamped with linkable prior findings), and on its own Retry Build
Card until its ``corrections`` account for every mandatory finding (`review_correction.correction_failures`)."""

from __future__ import annotations

import os
from typing import Any, Optional

from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import VERIFY_HANDOFF_PREFIX, scrub_public
from ..verification.panel_parts.stamps import classify_phase
from .agent_tools_common import completion_metadata

_LANE_OF_PHASE = {"verify-code": "code", "verify-behavior": "behavior", "build": "build"}


def load_verify_card(card_id: str) -> Optional[tuple[str, str]]:
    """``(lane, body)`` of a Card carrying the Code Check, Behavior Check or Build skill (lane ``build``), read-only;
    ``None`` for any other Card, an absent row or an absent `kanban.db`."""
    row = read_task_row(resolve_kanban_db_path(), card_id, "body, skills")
    if row is None:
        return None
    lane = _LANE_OF_PHASE.get(classify_phase({"skills": row["skills"]}))
    return (lane, str(row["body"] or "")) if lane is not None else None


def _verify_failures(lane: str, body: str, metadata: Any) -> list[str]:
    from ..verification.findings_ledger import (
        parse_prior_findings_stamp, requires_repro_detail, verify_handoff_failures,
    )
    from ..verification.review_correction import (
        parse_linkable, related_prior_failures, requires_review_contract, review_report_failures,
    )

    failures = verify_handoff_failures(lane, parse_prior_findings_stamp(body), metadata,
                                       repro_detail=requires_repro_detail(body))
    linkable = parse_linkable(body)
    failures += related_prior_failures(metadata, linkable) if linkable is not None else []
    return failures + (review_report_failures(metadata) if lane == "code" and requires_review_contract(body) else [])


def verify_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own Verify Card or Retry Build Card stamped
    with its mandatory findings (``None`` for any other Card, an older or first Build Card included, or no Card)."""
    from ..verification.findings_ledger import verify_handoff_message
    from ..verification.review_correction import (
        correction_failures, correction_handoff_message, parse_mandatory_findings,
    )

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_verify_card(card_id) if card_id else None
    if card is None:
        return None
    lane, body = card
    if lane == "build":
        mandatory = parse_mandatory_findings(body)
        failures = [] if mandatory is None else correction_failures(completion_metadata(args), mandatory)
        return {"action": "block", "message": correction_handoff_message(failures)} if failures else None
    failures = _verify_failures(lane, body, completion_metadata(args))
    return {"action": "block", "message": verify_handoff_message(failures)} if failures else None


def verify_handoff_gate(args: Any) -> Optional[dict[str, Any]]:
    """`verify_handoff_directive`, failing closed: any error blocks the completion."""
    try:
        return verify_handoff_directive(args)
    except Exception as exc:
        return {"action": "block", "message": f"{VERIFY_HANDOFF_PREFIX} gate failed closed: {scrub_public(str(exc))}"}
