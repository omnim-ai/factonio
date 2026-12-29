"""The Verify and Retry correction handoff gates: a worker's ``kanban_complete`` on its own Code Check / Behavior Check
Card is blocked until its metadata is a complete Verdict report (`findings_ledger.verify_handoff_failures`, plus
`review_correction.review_report_failures` on a Card under the review contract), and on its own Retry Build Card until
its ``corrections`` account for every mandatory finding (`review_correction.correction_failures`). And what a checked
handoff of a Define amendment Card adds to it (`amendment_submission`)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Optional

from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import VERIFY_HANDOFF_PREFIX, scrub_public
from ..verification.panel_parts.stamps import classify_phase
from .agent_tools_common import completion_metadata

if TYPE_CHECKING:
    from ..verification.define_outputs import DefineCard, Read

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
    from ..verification.review_correction import requires_review_contract, review_report_failures

    failures = verify_handoff_failures(lane, parse_prior_findings_stamp(body), metadata,
                                       repro_detail=requires_repro_detail(body))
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


def amendment_submission(args: Any, card: DefineCard, document: Optional[Read], run_id: Optional[int]) -> Optional[dict[str, Any]]:
    """The last step of an amendment Card's checked Define handoff: keep the exact contract ``document`` and have Hermes
    store the name of this one submission with the run it completes, over any the worker supplied. Blocks when either
    cannot be done; ``None`` for any other Define Card (no ``document``)."""
    if document is None:
        return None
    from ..orchestrator.run_documents import ContractNotRetained, retain_submission
    from ..verification.define_outputs import SUBMISSION_KEY

    supplied = args.get("metadata") if isinstance(args, Mapping) else None
    metadata = {} if supplied is None else completion_metadata(args)
    if not isinstance(metadata, Mapping):
        return {"action": "block", "message": "BLOCKED: kanban_complete metadata must be a JSON object."}
    try:
        name = retain_submission(card, document, run_id)
    except ContractNotRetained as exc:
        return {"action": "block", "message": f"BLOCKED: {exc}"}
    return {"action": "modify", "args": {"metadata": {**metadata, SUBMISSION_KEY: name}}}
