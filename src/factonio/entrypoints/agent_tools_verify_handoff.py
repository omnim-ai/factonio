"""The Verify and Retry correction handoff gates: a worker's ``kanban_complete`` on its own Code Check / Behavior Check
Card is blocked until its metadata is a complete Verdict report (`findings_ledger.verify_handoff_failures`, plus
`review_correction.review_report_failures` on a Card under the review contract), and on its own Retry Build Card until
its ``corrections`` account for every mandatory finding (`review_correction.correction_failures`)."""

from __future__ import annotations

import os
from typing import Any, Callable, Optional, Sequence

from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import VERIFY_HANDOFF_PREFIX, scrub_public
from ..verification.panel_parts.stamps import classify_phase
from .agent_tools_common import completion_metadata

_LANE_OF_PHASE = {"verify-code": "code", "verify-behavior": "behavior", "verify-specialist": "specialist", "build": "build", "design": "design"}


def load_verify_card(card_id: str) -> Optional[tuple[str, str]]:
    """``(lane, body)`` of a Card carrying the Code Check, Behavior Check or Build skill (lane ``build``), read-only;
    ``None`` for any other Card, an absent row or an absent `kanban.db`."""
    row = read_task_row(resolve_kanban_db_path(), card_id, "body, skills")
    if row is None:
        return None
    lane = _LANE_OF_PHASE.get(classify_phase({"skills": row["skills"]}))
    return (lane, str(row["body"] or "")) if lane is not None else None


def assigned_run(card: dict[str, Any], label: str) -> int:
    run = card["current_run_id"]
    if not card["workstream"] or not run or str(run) != os.environ.get("HERMES_KANBAN_RUN_ID"):
        raise ValueError(f"Only the assigned worker can hand over this {label}.")
    return int(run)


def record_check(card_id: str, lane: str, metadata: Any) -> None:
    from .. import ledger
    from ..foundation.store_kanban import WORKSTREAM_SELECT
    from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
    from ..orchestrator.guards import restricted_scenario_names
    from ..verification.findings_ledger import verify_handoff_failures, verify_handoff_message
    from ..verification.review_correction import review_report_failures
    from ..verification.review_record import assigned_check, handoff

    row = read_task_row(resolve_kanban_db_path(), card_id, f"status, current_run_id, {WORKSTREAM_SELECT}")
    if not row or not row["workstream"]:
        raise ValueError("Cannot identify the review's Workstream.")
    stream = row["workstream"]
    hidden, folders = restricted_scenario_names(stream), host_folders()
    closed = row["status"] in INACTIVE_CARD_STATUSES
    if not closed:
        assigned_run(row, "check")

    def write(events: list[ledger.Event]) -> list[ledger.New]:
        assigned = assigned_check(events, card_id)
        if not assigned or assigned[1].lane.partition(":")[0] != lane:
            raise ValueError("No recorded review delivered this check.")
        round_, check = assigned
        data = round_.opened.data
        if lane == "specialist":
            from ..verification.review_record import specialist_errors
            wrong = specialist_errors(check.lane, data["head"], metadata if isinstance(metadata, dict) else {})
            if wrong:
                raise _CorrectionRefused("Missing or invalid specialist fields: " + ", ".join(wrong))
            _check_specialist_target(data, metadata)
        else:
            listed = data["prior"][lane]
            prior = None if listed is None else {k: (v[0], v[1]) for k, v in listed.items()}
            failures = verify_handoff_failures(lane, prior, metadata, repro_detail=True)
            failures.extend(review_report_failures(metadata) if lane == "code" else [])
            if failures:
                raise _CorrectionRefused(verify_handoff_message(failures))
        if str(metadata.get("head_sha")).lower() != data["head"].lower():
            raise ValueError("The check must report the commit it was assigned.")
        if metadata.get("pr_number") not in (None, data["pr_number"]) or (
                data["branch"] and metadata.get("branch") not in (None, data["branch"])):
            raise ValueError("The check names another change.")
        return handoff(round_, check, _review_facts(lane, metadata, hidden, folders), closed=closed)

    ledger.append(stream, write)


def host_folders() -> tuple[str, ...]:
    from ..config.config import list_repos
    from ..projections.watermark import host_roots

    try:
        return host_roots(list_repos())
    except (OSError, ValueError):  # a damaged Repository record must not keep a worker from reporting
        return host_roots({})


def _check_specialist_target(data: dict[str, Any], metadata: dict[str, Any]) -> None:
    """Check optional claims before reducing the report to the five public fields."""
    from ..verification.review_correction import ReviewTarget, contradicts_change

    target = ReviewTarget(data["pr_number"], data["branch"], data["base"], data["head"].lower())
    if contradicts_change(metadata, data, target):
        raise _CorrectionRefused("The check names another change.")


def _review_facts(lane: str, meta: dict[str, Any], restricted: list[str] | None, folders: Sequence[str]) -> dict[str, Any]:
    from ..foundation.private_text import review_text as words
    from ..foundation.vocabulary import barrier_text, hidden_names
    from ..ledger.events import stored_text

    hidden = hidden_names(meta, restricted)

    def review_text(value: str, names: Any) -> str:
        return words(value, names, folders)

    def safe(value: Any, mask: Callable[..., str] = barrier_text) -> Any:
        if isinstance(value, str):
            # Mask the whole reference before storage can split a path at a space.
            return stored_text(mask(value, hidden), "worker")
        if isinstance(value, list):
            return [safe(item, mask) for item in value]
        if isinstance(value, dict):
            return {k: safe(v, mask) for k, v in value.items() if isinstance(k, str) and safe(k) == k}
        return value

    if lane == "specialist":
        return {k: safe(meta[k], review_text) for k in ("verdict", "reviewer_id", "head_sha", "reason", "findings")}
    facts: dict[str, Any] = {k: safe(meta[k]) for k in ("coverage", "disclosed_limits", "deferred_criteria", "inconclusive_cause",
             "mechanical_verify_decision_id", "mechanical_verify_receipt") if k in meta}
    facts["verdict"] = meta["verdict"]
    symptoms = {"kind", "severity", "rule", "input", "observed", "expected"}
    facts["findings"] = [dict(safe({k: v for k, v in f.items() if k in symptoms} if lane == "behavior" else f, review_text),
                              kind=f["kind"], severity=f["severity"]) for f in meta["findings"]]
    facts["prior_findings"] = [dict(id=p["id"], status=p["status"], evidence=safe(p.get("evidence"), review_text))
                               for p in meta.get("prior_findings") or []]
    return facts


class _CorrectionRefused(ValueError):
    """The worker can correct the report; the ledger itself did not fail."""


def record_build(card_id: str, metadata: Any) -> None:
    from .. import ledger
    from ..foundation.store_kanban import WORKSTREAM_SELECT
    from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
    from ..ledger.builds import builds, report
    from ..verification.review_correction import correction_failures, correction_handoff_message

    row = read_task_row(resolve_kanban_db_path(), card_id, f"status, current_run_id, {WORKSTREAM_SELECT}")
    if not row or not row["workstream"]:
        raise ValueError("Cannot identify the Build's Workstream.")
    if row["status"] not in INACTIVE_CARD_STATUSES:
        assigned_run(row, "Build")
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
        from ..foundation.vocabulary import contains_holdout_reference
        for key in ("pr_title", "pr_body"):
            value = meta.get(key)
            if isinstance(value, str) and value.strip() and not contains_holdout_reference(value):
                result[key] = value
    return result


def verify_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """Gate Verify reports and record each checked Build handoff before closing its Card."""
    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_verify_card(card_id) if card_id else None
    if card is None:
        return None
    lane, _ = card
    try:
        if lane == "design":
            from ..orchestrator.plan_design import record_design
            record_design(card_id, int(os.environ.get("HERMES_KANBAN_RUN_ID") or 0))
        elif lane == "build":
            record_build(card_id, completion_metadata(args))
        else:
            record_check(card_id, lane, completion_metadata(args))
    except _CorrectionRefused as exc:
        return {"action": "block", "message": str(exc)}
    except Exception as exc:
        label = {"build": "Build", "design": "Design"}.get(lane, "review")
        return {"action": "block", "message": f"Cannot record the {label} handoff. {scrub_public(str(exc))}"}
    return None


def verify_handoff_gate(args: Any) -> Optional[dict[str, Any]]:
    """`verify_handoff_directive`, failing closed: any error blocks the completion."""
    try:
        return verify_handoff_directive(args)
    except Exception as exc:
        return {"action": "block", "message": f"{VERIFY_HANDOFF_PREFIX} gate failed closed: {scrub_public(str(exc))}"}
