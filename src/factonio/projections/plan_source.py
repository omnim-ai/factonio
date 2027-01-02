"""Read the public documents of a recorded plan, never the editable Define outputs."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

from ..config.config import PLAN_APPROVAL_INVALID, contract_version_path, get_root_hermes_home_path, stored_plan_approval
from ..foundation.run_files import DOCUMENT_MAX_BYTES, SEAL_BYTES, document_text, read_private, unseal
from ..ledger import Event
from ..ledger.plans import governing_plan, pending_start
from ..verification.definition import Definition, decode_definition
from ..verification.plan_review import (
    ACCEPTANCE_NAME, DEFINE, SPEC_NAME, SYNTHESIS, Checkpoint, Document, NotReady, OwnerChoice, Plan,
    PlanNotFound, PlanUnavailable, Producer, Revision, Target, policy_command,
)


def plan_excerpt(plan: Plan) -> str:
    """Keep goals, Units and use cases on separate lines. Exclude private material and machine identifiers."""
    from ..verification.plan_review import inert_lines
    from ..trail.reader_text import clip, excerpt

    lines = inert_lines(excerpt(plan.promise, plan.scenarios, None))
    lines = [re.sub(r"^\s*(?:#+|[-*](?:\s+\[[ xX]\])?)\s+", "", line) for line in lines]
    return re.sub(r"[0-9a-fA-F]{40,}", "…", "\n".join(clip(line, 600) for line in lines if line.strip()))


def recorded_document(stream: str, name: str, digest: str) -> Document:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid plan fingerprint.")
    raw = read_private(get_root_hermes_home_path(), contract_version_path(stream, digest), DOCUMENT_MAX_BYTES + SEAL_BYTES)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("The recorded document is damaged.")
    return Document(name, document_text(unseal(raw)), digest)


def recorded_definition(event: Event) -> Definition:
    doc = recorded_document(event.stream, "definition.json", event.data["documents"]["definition.json"])
    return decode_definition((doc.text or "").encode())


def promise_mark(submission: Event, definition: Definition) -> str:
    from ..ledger.events import valid_mark
    from ..ledger.plans import before_marks
    from ..verification.retry_assessment import promise_digest

    if before_marks(submission):
        return promise_digest(definition)
    mark = submission.data.get("promise_mark")
    if not isinstance(mark, str) or not valid_mark(mark):
        raise ValueError("The original promise cannot be compared. Request a fresh plan.")
    return mark


def _checkpoint(repo: Mapping[str, Any], choices: tuple[OwnerChoice, ...]) -> Checkpoint:
    setting = stored_plan_approval(repo)
    if setting.policy == PLAN_APPROVAL_INVALID:
        raise PlanUnavailable("The Repository's stored plan approval setting is invalid, so Design and Build wait. The "
                              f"owner sets it with `{policy_command(str(repo['repo']))} --set ask` or `--set auto`.")
    return Checkpoint(setting.policy, setting.period, choices)


def _plan_names(workstream: str) -> list[str] | None:
    """An interrupted read means state unknown; unusable inputs need a new plan."""
    from ..foundation.run_files import ScenariosUnusable
    from ..trail.readers import checked_names

    try:
        return checked_names(contract_version_path(workstream, "").parent.parent / "holdout")
    except ScenariosUnusable:
        return None


def observe_plan(repo: Mapping[str, Any], workstream: str, events: list[Event]) -> Plan:
    if pending_start(events):
        raise PlanUnavailable("A new start is not confirmed yet. Try again after the next board check.")
    record = governing_plan(events)
    if not record.origin or record.origin.data["repo"] != repo["slug"] or not record.request:
        raise PlanNotFound("That Repository has no such Workstream.")
    target = Target(record.origin.data["board"], str(repo["repo"]), workstream)
    choices = tuple(OwnerChoice(end.id, end.data["option"], asked.data["facts"]["version"],
                                asked.data["facts"]["period"], end.data["note"])
                    for asked, end in record.decisions if asked.data["repo"] == repo["slug"])
    checkpoint = _checkpoint(repo, choices)
    kind = record.request.data.get("kind")
    subject = record.submission or record.returned
    if not subject:
        revision = None
        if record.direct:
            reason = "No Define result exists for this Workstream; only a completed Define can be reviewed."
        elif record.origin.data["mode"] == "investigate":
            reason = "This Workstream is a report-only investigation; it has no Specification to review."
        elif kind == "define_arena":
            reason = (f"Define Arena synthesis Card {record.card_id} has not completed. Wait for its synthesis."
                      if record.card_id else "A Define Arena has not been judged yet; wait for its synthesis, then check the status again.")
        elif kind == "plan":
            revision = Revision(record.card_id or "", str(record.request.cause))
            reason = (f"Define Card {record.card_id} revises this plan as the owner requested (decision "
                      f"{record.request.cause}) and has not completed. Wait for the revision. If the Card was deleted, "
                      "check the Inbox after the next board check." if record.card_id else
                      "The owner requested changes. No Define Card delivers the request yet. Factonio will try again.")
        else:
            reason = (f"The newest Define Card {record.card_id} has not completed. Finish it, or ask the Workstream's "
                      "driving session for a new Define result, then check the status again.")
            reason += " If the amendment Card was deleted, check the Inbox after the next board check." if kind == "amendment" else ""
        return Plan(target, NotReady(reason, revision), checkpoint=checkpoint, direct=record.direct,
                    request=record.origin.data["request"])
    data = subject.data
    if record.returned and not (kind == "amendment" and record.request.data.get("version") == data["version"] or
                                kind == "plan" and any(c.row_id == record.request.cause and c.choice == "change_plan" and
                                                       c.version == data["version"] for c in choices)):
        raise PlanUnavailable("The change request does not match the recorded plan.")
    producer = Producer(data["card_id"], data["run_id"], SYNTHESIS if kind == "define_arena" else DEFINE)
    docs = tuple(recorded_document(workstream, name, data["documents"][name]) for name in (SPEC_NAME, ACCEPTANCE_NAME))
    from ..trail.reader_text import references_scenario

    names = _plan_names(workstream)
    if names is None or any(references_scenario(doc.text or "", names) for doc in docs):
        return Plan(target, NotReady("The plan cannot be shared safely. Ask for a new Define result."), checkpoint=checkpoint)
    from ..verification.definition import unit_acceptance_view
    from ..verification.retry_assessment import promise_text

    digest = data["documents"]["definition.json"]
    text = recorded_document(workstream, "definition.json", digest).text or ""
    definition = decode_definition(text.encode())
    return Plan(target, producer, docs, names, checkpoint, data["version"], record.adoption is not None, data["has_ui"],
                definition_text=text, definition_digest=digest, units=tuple(u.id for u in definition.units),
                promise=promise_text(definition), lost_revision=record.lost_revision,
                promise_digest=promise_mark(subject, definition), acceptance_for=lambda unit: unit_acceptance_view(definition, unit))
