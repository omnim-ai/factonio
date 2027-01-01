"""Branch moves under the board lock. Only the caller with the prepared worktree can send a write.
After interruption the dispatcher has read authority only, never permission to repeat the push.
"""

from __future__ import annotations

from typing import Any

from .. import ledger
from ..ledger.moves import KINDS, readable
from .git_ops import remote_branch_commit
from ..config.config import get_repo
from .forge import entry_checkout, inspect_forge_change, FORGE_ERRORS


def evidence(result: dict[str, Any]) -> dict[str, Any]:
    fields = {k: v for k, v in result.items() if k != "temp_worktree"}
    fields.setdefault("change_id", result.get("pr_number"))
    return fields


def _check_earlier(stream: str, slug: str, branch: str | None, remote: str) -> None:
    """One move of a branch at a time, whoever asked for the one before."""
    from ..ledger.events import stored_text
    if branch and any(stored_text(name, "system") != name for name in (slug, branch, remote)):
        raise ledger.LedgerUnavailable("The branch or remote cannot be recorded safely. No move was sent.")
    for events in ledger.histories("action.requested", unanswered_by="action.settled").values():
        for previous in (e for e in ledger.outstanding(events) if e.data["kind"] in KINDS):
            if not readable(previous):
                if previous.stream == stream:
                    raise ledger.LedgerUnavailable("A record of a branch move is unreadable. No move was sent.")
            elif (previous.data["slug"], previous.data["branch"]) == (slug, branch) and not reconcile(previous):
                raise ledger.LedgerUnavailable("An earlier branch move is not confirmed. Check the branch before trying again.")


def request_move(kind: str, result: dict[str, Any], *, slug: str, workstream: str | None, card_id: str | None,
                 actor: str | None, remote: str = "origin", push: bool = True, retarget: bool = False,
                 stopped: bool = False) -> ledger.Event:
    stream = workstream or f"repo:{slug}"
    branch = result.get("head_branch")
    proposal = evidence(result)
    data = {"kind": kind, "old_head": result.get("old_head_sha"), "branch": branch, "remote": remote,
            "push": push, "retarget": retarget, "proposal": proposal, "slug": slug, "workstream": workstream or "",
            "card_id": card_id, "surface": actor}
    if not stopped:
        _check_earlier(stream, slug, branch, remote)
    event = ledger.New("observation.recorded" if stopped else "action.requested", "system", data)
    return ledger.append(stream, lambda _: [event])[0]


def record_push(request: ledger.Event, result: dict[str, Any]) -> None:
    """The head is confirmed, but a retarget is still owed."""
    fact = ledger.New("observation.recorded", "system", {"kind": "move_progress", "progress": evidence(result)}, cause=request.id)
    if not ledger.append(request.stream, lambda history: [fact] if request in ledger.outstanding(history) else []):
        raise ledger.LedgerUnavailable("The move is no longer outstanding.")


def settle(request: ledger.Event, result: dict[str, Any]) -> str:
    confirmed = result["ok"]
    # Identical patches can still need a new review, for example after a generated-file overlap.
    before = result.get("before_patch_id")
    receipt = {"outcome": "done" if confirmed else "refused", "result": evidence(result),
               "new_head": result.get("new_head_sha") if result.get("pushed") else request.data["old_head"] if confirmed else None,
               "same_patch": bool(before and before == result.get("after_patch_id"))}
    end = ledger.New("action.settled", "system", receipt, cause=request.id)
    saved = ledger.append(request.stream, lambda history: [end] if request in ledger.outstanding(history) else [])
    if not saved:
        raise ledger.LedgerUnavailable("Could not confirm the branch move receipt.")
    return saved[0].id


_MOVED_ON = "The branch has moved on to another commit. That commit needs its own review."


def _not_proven(request: ledger.Event, result: dict[str, Any], why: str) -> dict[str, Any]:
    """The move is over. It carries no review, and the next move starts from what the branch holds now."""
    result.update(ok=False, pushed=False, refused=True, verdict_continuous=False, reverify_required=True, error=why)
    settle(request, result)
    return result


def _pushed(cwd: Any, spec: dict[str, Any], proposed: str) -> str | None:
    """Why the push is not proven, ``""`` when it is, ``None`` while nobody can say."""
    live = remote_branch_commit(cwd, spec["remote"], spec["branch"])
    if not live:
        return None
    if live == proposed:
        return ""
    return "The remote still holds the old head. No move confirmed." if live == spec["old_head"] else _MOVED_ON


def reconcile(request: ledger.Event) -> dict[str, Any]:
    """Observe the exact proposed commit and any requested retarget. Never rebuild or write a ref."""
    if not readable(request):
        return {}
    spec = request.data
    result = dict(spec["proposal"])
    entry = get_repo(spec["slug"])
    cwd = entry_checkout(entry)
    if not entry or cwd is None or entry["repo"].lower() != result["repo"].lower():
        return {}
    if spec["push"]:
        why = _pushed(cwd, spec, result["new_head_sha"])
        if why is None:
            return {}
        if why:
            return _not_proven(request, result, why)
        result["pushed"] = True
    return _confirmed(request, result, entry)


def _confirmed(request: ledger.Event, result: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    spec = request.data
    if spec["retarget"]:
        try:
            gate = inspect_forge_change(entry, result["change_id"])
        except FORGE_ERRORS:
            return {}
        expected = result["new_head_sha"] if spec["push"] else spec["old_head"]
        if gate.head_branch != spec["branch"] or gate.head_sha == spec["old_head"] != expected:
            return {}  # the forge can show a push a little later than the remote
        if gate.head_sha != expected:
            return _not_proven(request, result, _MOVED_ON)
        result["retargeted"] = gate.base_branch == result["target_base"]
        if not result["retargeted"]:
            result.update(error="The target base did not change. Check the branch before restacking again.")
            settle(request, result)
            return result
    result["ok"] = True
    result["decision_id"] = settle(request, result)
    return result
