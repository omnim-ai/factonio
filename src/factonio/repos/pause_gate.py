"""Check every Workstream that built, published or verified a Change before a forge write."""

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import ExitStack, contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from .. import ledger
from ..config.config import get_repo, kanban_spawn_lock
from ..foundation.store_kanban import CardStateUnknown, forge_gate_refusal, resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown
from ..ledger.plans import governing_plan
from ..trail.common import WorkstreamUnrecorded
from ..verification.rounds import SubjectClaim
from ..ledger.changes import CHANGE_EVENTS, claimants
from .round_scope import read_landing_round, reviewing_streams

_READ_ERRORS = (StateUnknown, sqlite3.Error, OSError, ValueError, subprocess.SubprocessError)


def recording_workstreams(repo: Optional[str], change: Any) -> list[str]:
    """All claimants, including branch-only Builds linked by an unnamed publication."""
    entry = (get_repo(repo) or {}) if repo else {}
    scope = {str(r).lower() for r in (repo, entry.get("slug"), entry.get("repo")) if r}
    return sorted(claimants(ledger.histories(CHANGE_EVENTS), scope, change))


def _verifiers(repo: str, change: Any, claim: Optional[SubjectClaim]) -> set[str]:
    """Check every possible reviewer when a claim does not narrow the subject."""
    target = {"branch" if isinstance(change, str) else "pr_number": change}
    found = read_landing_round(repo, target, claim)
    if not found.readable:
        raise CardStateUnknown("the Verification records are unreadable")
    if not found.refusal:
        return {found.subject.workstream} if found.subject else set()
    return reviewing_streams(repo, change)


def _check_owners(owners: Sequence[str], verified: set[str], seen: set[str], action: str) -> Optional[dict[str, Any]]:
    for name in [*owners, *sorted(verified)]:
        if name in seen:
            continue
        seen.add(name)
        try:
            refusal = forge_gate_refusal(name, action)
        except WorkstreamUnrecorded:
            if name in verified:
                continue  # only reviewed this work and has no pause history
            raise
        if refusal is not None:
            return {"workstream": name, "error": refusal}
    return None


def newer_plan_refusal(repo: str, change: Any, claim: SubjectClaim) -> Optional[str]:
    """Why an agent may not land ``change`` now: a newer plan was asked for and is not in force yet. The owner still can."""
    for name in sorted({*filter(None, (claim.workstream,)), *recording_workstreams(repo, change), *_verifiers(repo, change, claim)}):
        plan = governing_plan(ledger.read(name))
        if plan.request and not plan.direct and not plan.adoption:
            return (f"A newer plan was requested for Workstream {name}. Until it is in force, an agent cannot land work that was "
                    "reviewed against the older one. The owner still can.")
    return None


def forge_pause_refusal(workstream: Optional[str], repo: Optional[str], change: Any, action: str, *,
                        source: Any = None, claim: Optional[SubjectClaim] = None) -> Optional[dict[str, Any]]:
    """Check the named owner first, then all recorded owners, including those of a live source branch."""
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    try:
        if named and (refusal := forge_gate_refusal(named, action)) is not None:
            return {"workstream": named, "error": refusal}
        seen = {named} if named else set()
        targets = [change]
        if repo and isinstance(change, int) and isinstance(source, str) and source:
            targets.append(source)
        for target in targets:
            if not target:
                continue
            owners = recording_workstreams(repo, target)
            verified = set[str]()
            if repo and not (named and isinstance(change, str)):
                subject = (claim or SubjectClaim(named)) if target == change else None
                verified = _verifiers(repo, target, subject).difference(owners)
            if (blocked := _check_owners(owners, verified, seen, action)) is not None:
                return blocked
    except StateUnknown as exc:
        return {"workstream": exc.workstream or named, "error": str(exc), "blocked_by": exc.blocked_by}
    except _READ_ERRORS as exc:
        return {"workstream": named, "blocked_by": "state_unknown", "error": f"Cannot establish the Workstream state: {exc}"}
    return None


def live_source_refusal(workstream: Optional[str], repo: str, change: int, action: str, gate: Mapping[str, Any]
                        ) -> Optional[dict[str, Any]]:
    """`forge_pause_refusal` of rewriting numbered ``change``, for the owners of the live branch its Merge Gate ``gate``
    read too (``{}``: not read yet)."""
    return forge_pause_refusal(workstream, repo, change, action, source=gate.get("head_branch"))


def live_head_refusal(claim: SubjectClaim, change: Any, pinned: Optional[str], gate: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Recheck pause at the live head. The gate itself refuses a mismatch with the pinned head."""
    head, repo = gate.get("head_sha"), gate.get("repo")
    if pinned is not None and head != pinned:
        return None
    refusal = forge_pause_refusal(claim.workstream, repo, change, "landing", source=gate.get("head_branch"), claim=claim)
    return None if refusal is None else {**refusal, "check": refusal.get("blocked_by") or "workstream_paused"}


@contextmanager
def delivery_held(refuse: Optional[Callable[[], Optional[dict[str, Any]]]]) -> Iterator[Optional[dict[str, Any]]]:
    """Keep the board locked from the final pause check through the forge write."""
    with ExitStack() as held:
        try:
            held.enter_context(kanban_spawn_lock(resolve_kanban_db_path()))
        except (StateUnknown, OSError) as exc:
            yield {"check": "state_unknown", "blocked_by": "state_unknown", "error": f"Cannot lock the board: {exc}"}
        else:
            yield None if refuse is None else refuse()
