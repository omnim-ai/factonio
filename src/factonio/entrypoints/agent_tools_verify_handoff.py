"""The Verify and Retry correction handoff gates: a worker's ``kanban_complete`` on its own Code Check / Behavior Check
Card is blocked until its metadata is a complete Verdict report (`findings_ledger.verify_handoff_failures`, plus
`review_correction.review_report_failures` on a Card under the review contract), and on its own Retry Build Card until
its ``corrections`` account for every mandatory finding (`review_correction.correction_failures`)."""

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
    from ..verification.review_correction import requires_review_contract, review_report_failures

    failures = verify_handoff_failures(lane, parse_prior_findings_stamp(body), metadata,
                                       repro_detail=requires_repro_detail(body))
    return failures + (review_report_failures(metadata) if lane == "code" and requires_review_contract(body) else [])


class _CorrectionRefused(ValueError):
    """The worker can correct the report; the ledger itself did not fail."""


def record_build(card_id: str, metadata: Any) -> None:
    from .. import ledger
    from ..foundation.store_kanban import WORKSTREAM_SELECT
    from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
    from ..ledger.builds import builds, report
    from ..verification.review_correction import correction_failures, correction_handoff_message

    row = read_task_row(resolve_kanban_db_path(), card_id, f"status, {WORKSTREAM_SELECT}")
    if not row or not row["workstream"]:
        raise ValueError("Cannot identify the Build's Workstream.")
    meta = metadata if isinstance(metadata, dict) else {}

    def write(events: list[ledger.Event]) -> list[ledger.New]:
        attempt = next((a for group in builds(events).values() for a in group.attempts if a.card_id == card_id), None)
        if not attempt:
            raise ValueError("This Card has no recorded Build.")
        facts = attempt.start.data
        failures = correction_failures(meta, facts["mandatory"]) if facts["mandatory"] else []
        if failures:
            raise _CorrectionRefused(correction_handoff_message(failures))
        corrections = [{k: item[k] for k in ("finding_ids", "scope", "proof")} for item in meta.get("corrections") or []] if facts["mandatory"] else []
        return report(events, card_id, dict(_delivered(meta, facts), corrections=corrections), closed=row["status"] in INACTIVE_CARD_STATUSES)

    ledger.append(row["workstream"], write)


def _delivered(meta: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    """The commit a Build hands over and the change it is on: a pull request is known by its number, and only other work needs
    its branch. Work that an earlier change already covered has neither."""
    from ..foundation.validators import validate_branch_field, validate_full_sha
    from ..ledger.events import stored_text
    from ..metrics.workstream_closure import records_duplicate
    from ..verification.review_correction import ReviewTarget, change_refs, names_other_change, registered_repo

    base = validate_branch_field(meta.get("base_branch") or facts["base"], "base_branch")
    if records_duplicate(meta):
        return dict(head=None, branch=None, base=base, change_id=None, duplicate_of=meta["duplicate_of"])
    head = validate_full_sha(meta.get("head_sha"), "head_sha")
    repos, numbers = change_refs(meta, facts)
    if None in numbers or len(numbers) > 1:
        raise ValueError("The handoff does not identify a single pull request.")
    if ("repo" in meta and meta["repo"] is None) or (repos and repos != {registered_repo(facts)}):
        raise ValueError("The handoff names a different or malformed Repository.")
    number = next(iter(numbers), None)
    branch = None if number and meta.get("branch") is None else validate_branch_field(meta.get("branch"), "branch")
    if any(name and stored_text(name, "worker") != name for name in (branch, base)):
        raise ValueError("The branch or base cannot be safely recorded.")
    if names_other_change(meta, ReviewTarget(number, branch, base, head)):
        raise ValueError("The `change_id` is malformed or is not the Change or branch delivered.")
    result = dict(head=head, branch=branch, base=base, change_id=number)
    if number is not None:
        result.update({k: meta[k] for k in ("published_pr", "pr_url") if meta.get(k)})
    else:
        from ..trail import contains_holdout_reference
        for key in ("pr_title", "pr_body"):
            value = meta.get(key)
            if isinstance(value, str) and value.strip() and not contains_holdout_reference(value):
                result[key] = value
    return result


def verify_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """Gate Verify reports and record each checked Build handoff before closing its Card."""
    from ..verification.findings_ledger import verify_handoff_message

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_verify_card(card_id) if card_id else None
    if card is None:
        return None
    lane, body = card
    if lane == "build":
        try:
            record_build(card_id, completion_metadata(args))
        except _CorrectionRefused as exc:
            return {"action": "block", "message": str(exc)}
        except Exception as exc:
            return {"action": "block", "message": f"Cannot record the Build handoff. {scrub_public(str(exc))}"}
        return None
    failures = _verify_failures(lane, body, completion_metadata(args))
    return {"action": "block", "message": verify_handoff_message(failures)} if failures else None


def verify_handoff_gate(args: Any) -> Optional[dict[str, Any]]:
    """`verify_handoff_directive`, failing closed: any error blocks the completion."""
    try:
        return verify_handoff_directive(args)
    except Exception as exc:
        return {"action": "block", "message": f"{VERIFY_HANDOFF_PREFIX} gate failed closed: {scrub_public(str(exc))}"}
