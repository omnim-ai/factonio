"""Verification stops owed an owner question, including stops missed by the hook."""

from __future__ import annotations

import logging
import re
import shlex
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from .. import ledger
from ..foundation.vocabulary import StateUnknown
from ..harness import approval as ha
from ..ledger import Event, New
from ..ledger.questions import Conflict, Question, questions
from ..repos.journey_acceptance import journey_evidence
from ..verification.decision_host import Caller
from .common import facade, pinned

KINDS = ("commands", "journey_loosened")
STALE = "The commands or the change under review have changed. Check the change again."
LATER = {"id": "not_now", "label": "Not now", "consequence": "Leave the review stopped."}


def _commands(root: Path, head: str) -> dict[str, Any]:
    manifest, md, _ = ha.read_harness_at_ref(root, head, commands_only=True)
    if manifest is None and md is None:
        raise ValueError("No harness at the head under review.")
    digest, commands = ha.compute_harness_command_digest(manifest, md)
    return {"command_digest": digest, "commands": ha.display_commands(commands)}


RETRY = "The project checks could not be read. The question is still open. Please try again."


class CheckUnavailable(StateUnknown):
    """No answer was recorded because the facts could not be checked."""


def _describe(value: Any) -> str:
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_describe(v)}" for key, v in sorted(value.items()))
    if isinstance(value, list):
        return shlex.join(value) if all(isinstance(s, str) for s in value) else "; ".join(map(_describe, value))
    return str(value)


def _lines(commands: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for key, value in sorted(commands.items()):
        if value is None:
            continue
        entries = value if isinstance(value, list) and key != "setup_command" else [value]
        label = key.replace("_", " ").capitalize()
        lines.extend(f"{label}: {_describe(entry)}" for entry in entries)
    return lines


def _command_text(slug: str, facts: dict[str, Any], grants: list[dict[str, Any]]) -> str:
    commands = facts["commands"]
    lines = ["Review stopped before these commands could run:", *_lines(commands)]
    hidden = ha.commands_digest(commands) != facts["command_digest"]
    if grants:
        from difflib import ndiff

        previous = grants[-1]["commands"]
        lines.append("\nChanges since your last approval:")
        changes = [("Added — " if line.startswith("+ ") else "Removed — ") + line[2:]
                   for line in ndiff(_lines(previous), _lines(commands)) if line[:2] in ("+ ", "- ")]
        lines.extend(changes or ["The difference is in hidden details."])
        hidden |= grants[-1]["display_digest"] != grants[-1]["digest"]
    else:
        lines.append("\nYou haven’t approved any commands for this project yet.")
    text, shortened = re.subn(r"(?i)[0-9a-f]{40,}", "<hidden>", "\n".join(lines))
    if hidden or shortened:
        text += f"\nSome details are hidden here; to see all commands for the checkout, run:\nhermes factonio harness approve {slug} --dry-run"
    return text


def _terms(kind: str, slug: str, facts: dict[str, Any], grants: list[dict[str, Any]], *, journey_only: bool) -> dict[str, Any]:
    if kind == "commands":
        title = f"Approve the commands for {slug}?"
        why = _command_text(slug, facts, grants)
        choice: dict[str, Any] = {"id": "approve_commands", "label": "Approve commands", "consequence": "Approve only these commands. Run nothing now."}
    else:
        title = f"Accept a weaker user-journey check for {slug}?"
        why = "Review stopped because these checks got weaker:\n" + "\n".join(
            f"{item['journey']} ({item['hook']}): {item['reason']}" for item in facts["loosened_journeys"])
        if facts.get("allowed_paths"):
            why += "\nFiles included with this change:\n" + "\n".join(facts["allowed_paths"])
        choice = {"id": "accept_loosening", "label": "Accept the weaker check", "needs_note": True,
                  "consequence": "Accept only these findings and named companion files for this change."}
    options = [choice, LATER]
    if kind == "journey_loosened" and not journey_only:
        why += " Other checks also changed, so accepting this journey alone cannot clear the review."
        options = [LATER]
    return {"question": title, "why": why, "options": options,
            "recommended": None, "blocks": "Mechanical Verification"}


def _root(slug: str, target: dict[str, Any]) -> Path:
    repo = facade().get_repo(slug) or {}
    if repo.get("repo") != target["repository"] or not repo.get("path"):
        raise ValueError("Cannot confirm the Repository under review.")
    return Path(repo["path"]).expanduser()


def _current(root: Path, target: dict[str, Any], local: bool) -> bool:
    head = target["head_sha"]
    if not target["pr_number"]:
        try:
            if ha.resolve_commit(root, "refs/heads/" + target["branch"], "branch") != head:
                return False
            return not target["base_sha"] or ha.resolve_commit(root, target["base_ref"], "base") == target["base_sha"]
        except ha.MissingRef:
            return False
    if local:
        return True
    from ..repos import live_repair_head, read_remote_branch

    repo = facade().get_repo(target["repository"])
    if not repo:
        raise OSError("Cannot read the project settings.")
    if live_repair_head(repo, target["pr_number"], target["base_branch"]) != head:
        return False
    return not target["base_sha"] or read_remote_branch(root, "origin", target["base_branch"]) == target["base_sha"]


def same_check(facts: dict[str, Any], live: dict[str, Any]) -> bool:
    fields = ("command_digest",) if "command_digest" in live else (
        "repo", "head_sha", "base_sha", "approval_digest", "findings_digest")
    return all(live.get(k) and facts.get(k) == live[k] for k in fields)


def check(q: Question, *, local: bool) -> None:
    data = q.asked.data
    target, facts = data["target"], data["check"]
    try:
        ledger.check_location(ha.require_outside_git)
        root = _root(data["repo"], target)
        same = _current(root, target, local)
        if same and data["kind"] == "commands":
            if data["live"]:
                same = ha.compute_harness_command_digest(*ha.read_live_harness(root))[0] == facts["command_digest"]
            if not local:
                same = same and same_check(facts, _commands(root, target["head_sha"]))
        elif same and not local:
            same = same_check(facts, journey_evidence(data["repo"], ref=target["head_sha"], base_ref=target["base_sha"], proposal=True))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise CheckUnavailable(RETRY, q.asked.stream) from exc
    if not same:
        ledger.append(q.asked.stream, lambda events: [New("decision.withdrawn", "system", {"reason": STALE}, cause=q.asked.id)]
                      if questions(events).get(q.asked.id) == q else [])
        raise Conflict(STALE)


def authorize(q: Question, choice: dict[str, str], events: list[Event]) -> dict[str, Any]:
    check(q, local=False)
    return dict(q.asked.data["check"])


def _same_review(old: dict[str, Any], target: dict[str, Any]) -> bool:
    # Distinct branches can share a command grant. A newer head of the same review supersedes it.
    return (old["pr_number"], old["branch"]) != (target["pr_number"], target["branch"]) or old["head_sha"] == target["head_sha"]


def _previous(q: Question, target: dict[str, Any], key: str) -> list[New]:
    if not q.end:
        return [New("observation.recorded", "system", {"kind": "check_wait", "target": target}, cause=q.asked.id, key=key)]
    if q.end.data.get("option") == "not_now" and not q.end.data.get("revoked"):
        return [New("observation.recorded", "system", {"kind": "check_resolved"}, key=key)]
    return []


def _ask(row: dict[str, Any]) -> None:
    ev, slug, name = row["evidence"], row["repo_slug"], row["workstream"]
    kind = ev["owner_check"]
    stream = f"repo:{slug}" if kind == "commands" else name
    key = "check:" + row["id"]
    target = {k: ev.get(k) for k in ("head_sha", "branch", "pr_number", "base_sha", "base_ref", "base_branch", "unit")}
    target.update(repository=ev["repo"], workstream=name, card_id=row["card_id"], session=ev.get("check_session"))
    root = _root(slug, target)
    ledger.check_location(ha.require_outside_git)
    if kind == "commands":
        facts = _commands(root, target["head_sha"])
        live = ha.compute_harness_command_digest(*ha.read_live_harness(root))[0] == facts["command_digest"]
    else:
        facts = journey_evidence(slug, ref=target["head_sha"], base_ref=target["base_sha"], proposal=True)
        live = False
    current = _current(root, target, True)  # Git is never called while the ledger is held for writing

    def offer(events: list[Event]) -> list[New]:
        if key in {e.key for e in events}:
            return []
        grants = ha.grants_from(events, initial=ha.initial_grants().get(stream))
        skip = New("observation.recorded", "system", {"kind": "check_resolved"}, key=key)
        if facts.get("command_digest") in ha.grant_digests(grants) or not current:
            return [skip]
        writes = []
        for q in reversed(list(questions(events).values())):
            data = q.asked.data
            if data["kind"] != kind or data["repo"] != slug:
                continue
            if same_check(data["check"], facts) and _same_review(data["target"], target):
                if previous := _previous(q, target, key):
                    return previous
                break
            if not q.end:
                writes.append(New("decision.withdrawn", "system", {"reason": STALE}, cause=q.asked.id))
        terms = _terms(kind, slug, facts, grants, journey_only=ev.get("journey_only") is True)
        data = {**terms, "kind": kind, "repo": slug, "session": target["session"], "target": target, "check": facts, "live": live}
        writes.append(New("decision.asked", "system", pinned(data), key=key))
        return writes

    ledger.append(stream, offer)


def stopped(row: dict[str, Any]) -> None:
    if row["evidence"].get("owner_check") not in KINDS or not row["workstream"]:
        return
    try:
        _ask(row)
    except (ValueError, OSError, subprocess.SubprocessError, ledger.LedgerUnavailable, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning("Cannot ask about verification %s yet: %s", row["id"], exc)


def recover(histories: dict[str, list[Event]] | None = None) -> None:
    from ..ledger import checks

    if histories is None:
        histories = ledger.histories(("observation.recorded", "decision.asked"))
    seen = {e.key for events in histories.values() for e in events}  # a question about commands is in its Repository's own history
    for stream, events in histories.items():
        try:
            failed = [run for run in checks.runs(events) if run.data["result"] == "fail" and "check:" + run.id not in seen]
        except ledger.LedgerUnavailable as exc:  # it stops its own Workstream only
            logging.getLogger(__name__).warning("Cannot check the stopped verifications of %s: %s", stream, exc)
            continue
        for run in failed:
            stopped(checks.summary(run))


def record(stream: str, events: list[Event], q: Question | None, made: dict[str, Any], facts: dict[str, Any],
           caller: Caller, command: dict[str, Any] | None, result: dict[str, Any]) -> list[New] | None:
    option = made["option"]
    if option == "accept_loosening":
        made["evidence"] = facts if q else facts["evidence"]
    elif option == "approve_commands" or (command and command.get("revoked")):
        cmd = command or {}
        grant = None
        if option == "approve_commands":
            commands = facts["commands"]
            made["command_digest"] = facts["command_digest"]
            grant = {"commands": commands, "display_digest": ha.commands_digest(commands), "digest": facts["command_digest"],
                     "actor": "cli" if caller.surface == "cli" else "human", "approved_at": ha.approval_time(),
                     "ref": cmd.get("ref"), "commit": cmd.get("commit")}
            made["grant"] = grant
        else:
            made.update(revoked=True, repository=cmd["repository"])
        result.update(ha.grant_change(ha.grants_from(events, initial=ha.initial_grants().get(stream)), grant))
        if not q and result["approval_change"] == "unchanged":
            return None
    if not q:
        return []
    sessions = {t["session"] for t in (q.asked.data["target"], *q.waiting) if t["session"]}
    return [New("action.requested", "system", {"kind": "tell_session", "session": session, "question_id": q.asked.id,
                                                "question": q.asked.data["question"], "label": q.option(option)["label"]},
                cause=ledger.events.Cause.DECISION) for session in sorted(sessions)]
