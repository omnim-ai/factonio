"""Owner commands are answers, including when issued before anyone needs to ask."""

from __future__ import annotations

from typing import Any

from .. import ledger
from ..harness import approval as ha
from ..ledger.questions import all_questions, questions
from ..repos.journey_acceptance import journey_acceptances, journey_evidence
from ..foundation.validators import require_clean_str
from ..verification.decision_host import Caller
from .common import digest_of
from . import command_questions, decisions


def _owner(caller: Caller) -> None:
    if ha.in_worker_context() or not decisions.command_owner(caller):
        raise ha.HarnessOwnerOnlyError(ha.OWNER_ONLY_ERROR + " Use the owner's interactive terminal or Desktop.")
    ledger.check_location(ha.require_outside_git)


def approve_harness(repo_spec: str, *, caller: Caller, ref: str | None = None, revoke: bool = False,
                    expected_digest: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    _owner(caller)
    out = ha.approval_target(repo_spec, ref=ref, revoke=revoke, expected_digest=expected_digest,
                             actor="cli" if caller.surface == "cli" else "human", dry_run=dry_run)
    commands = out.get("commands", {})
    out = ledger.events.recorded(out)
    if not out["ok"]:
        return out
    stream = ha.approval_stream(out["approval_key"])
    events = ledger.read(stream)
    if dry_run:
        return {**out, **ha.grant_change(ha.grants_from(events, initial=ha.initial_grants().get(stream)), None if revoke else {**out, "approved_at": ha.approval_time()})}
    data = {"kind": "commands", "revoked": revoke, "repository": out["repo"], "command_digest": out["approved_digest"],
            "commands": out.get("commands", {}), "commit": out.get("commit"), "ref": ref}
    identity, digest = "", digest_of(data)
    for q in questions(events).values():
        if q.end or q.asked.data["kind"] != "commands":
            continue
        if revoke or ha.commands_match(q.asked.data["check"]["command_digest"], commands):
            identity, digest = q.asked.id, q.asked.data["digest"]
            break
        if not ref and q.asked.data["live"]:
            command_questions.check(q, local=True)
    option = ("not_now" if identity else "revoke_commands") if revoke else "approve_commands"
    return {**out, **decisions.decide(stream, identity, option, "", digest, caller, command=data)}


def accept_journey_loosening_change(repo: str, *, caller: Caller, ref: str, base_ref: str, why: str,
                                    allowed_paths: Any = None) -> dict[str, Any]:
    _owner(caller)
    require_clean_str(why, "why", non_empty=True)
    if len(why) > 4000:
        raise ValueError("why must be at most 4000 characters")
    note = why
    from ..config.config.settings import digest_matches
    live = journey_evidence(repo, ref=ref, base_ref=base_ref, allowed_paths=allowed_paths)
    evidence = live.facts
    full, head = evidence["repo"], evidence["head_sha"]
    accepted = next((c for c in journey_acceptances(full, head) if c["base_sha"] == evidence["base_sha"]
                     and digest_matches(c["findings_digest"], live.findings)), None)
    if accepted:
        identity = accepted["decision_id"]
    else:
        data = {"kind": "journey_loosened", "evidence": evidence}
        stream, question, digest = ha.resolve_approval_key(full), "", digest_of(data)
        for q in all_questions():
            if not q.end and live.matches(q.asked.data.get("check", {})):
                stream, question, digest = q.asked.stream, q.asked.id, q.asked.data["digest"]
                break
        identity = decisions.decide(stream, question, "accept_loosening", note, digest, caller, command=data)["decision_id"]
    approval = approve_harness(full, caller=caller, ref=head, expected_digest=evidence["approval_digest"])
    keys = ("base_sha", "head_sha", "findings_digest", "loosened_journeys", "allowed_paths")
    acceptance = {"decision_id": identity, "status": "existing" if accepted else "written",
                  **{k: evidence[k] for k in keys if k in evidence}}
    return {**approval, "journey_acceptance": acceptance}
