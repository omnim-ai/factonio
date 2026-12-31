"""Check every Workstream that built, published or verified a Change before a forge write."""

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import ExitStack, closing, contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from .. import ledger
from ..config.config import get_repo, kanban_spawn_lock
from ..foundation.store_kanban import CardStateUnknown, forge_gate_refusal, resolve_kanban_db_path, task_workstream
from ..foundation.vocabulary import StateUnknown
from ..ledger.plans import governing_plan
from ..trail import read_trail_snapshot
from ..trail.audit import ACTIVE_DV_SQL
from ..trail.store import (
    WorkstreamUnrecorded, query_trail_ro, resolve_db_path, row_to_dict, trail_db_exists, trail_health,
)
from ..verification.panel import card_targets, parse_unit_slug
from ..verification.rounds import RoundSubject, SubjectClaim
from .build_records import board_builds, board_checks, recorded_target
from .round_scope import read_landing_round

_READ_ERRORS = (StateUnknown, sqlite3.Error, OSError, ValueError, subprocess.SubprocessError)


def records_change(task: Mapping[str, Any], runs: list[dict[str, Any]], repo: Optional[str], change: Any) -> bool:
    """Whether a Build Card recorded ``change`` (a branch name, or a Change number) of ``repo``: in its trusted stamp
    or handoff, or as its worktree branch. A Build that recorded no repository matches any, and one whose recorded
    target cannot be parsed matches too (its Workstream is then checked: fail closed)."""
    try:
        handoff, pr, target = recorded_target(task, runs)
    except (TypeError, ValueError):
        return True
    recorded = {str(r).lower() for r in (target["repo"], handoff.get("repo"), (pr or {}).get("repo")) if r}
    if repo is not None and recorded and repo.lower() not in recorded:
        return False
    if isinstance(change, str):
        return change in {target["branch"], handoff.get("branch"), task.get("branch_name")}
    return change in {target["pr_number"], (pr or {}).get("number"), handoff.get("pr_number")}


def _active_rows(repo: str, decision: str) -> list[dict[str, Any]]:
    """Every active ``decision`` row of ``repo`` (any spelling its rows carry), newest first; `CardStateUnknown` when
    `trail.db` is missing or unhealthy (`trail_health`: a row there may link the Change). Never creates it."""
    entry = get_repo(repo)
    spellings = sorted({str((entry or {}).get("slug") or ""), repo, repo.lower()} - {""})
    path = resolve_db_path(None)
    problem = trail_health(path, write_probe=False)
    if problem is not None:
        raise CardStateUnknown(f"the Decision Trail {path.name} is {problem}")
    sql = ACTIVE_DV_SQL.format(decisions="?", where=f"AND d.repo_slug IN ({', '.join('?' * len(spellings))})")
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return [row_to_dict(r) for r in conn.execute(sql, [decision, *spellings])]


def _published(repo: Optional[str], change: Any) -> tuple[set[str], set[str]]:
    """``(Workstreams, branches)`` named by every active ``publish_change`` row of ``repo`` that created Change number
    ``change``; `CardStateUnknown` when the Repository registry or `trail.db` cannot be read (a row there may link it).
    """
    if isinstance(change, bool) or not isinstance(change, int) or not repo:
        return set(), set()
    try:
        from ..ledger.publications import publications
        rows = publications([repo, repo.lower(), str((get_repo(repo) or {}).get("slug"))])
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the Decision Trail publish records are unreadable ({exc})") from None
    links = [r["evidence"] | {"workstream": r["workstream"]} for r in rows
             if isinstance(r["evidence"], dict) and r["evidence"].get("change_id") == change]
    return ({str(e["workstream"]) for e in links if e["workstream"]},
            {e["branch"] for e in links if isinstance(e.get("branch"), str)})


def recording_workstreams(repo: Optional[str], change: Any) -> list[str]:
    """Every Workstream whose Build Card (any status) recorded ``change`` of ``repo``, or, for a Change number, that
    a ``publish_change`` row creating it names or whose Build recorded that row's branch (`_published`), sorted;
    `CardStateUnknown` when the board or the Trail is missing, unreadable or corrupt (a record there may name it)."""
    named, branches = _published(repo, change)
    try:
        builds, runs = board_builds()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is unreadable ({exc})") from None
    targets = [change, *sorted(branches)]
    return sorted(named | {task_workstream(b) for b in builds
                           if any(records_change(b, list(runs.get(b["id"]) or []), repo, t) for t in targets)})


def _check_target(card: Mapping[str, Any], runs: list[dict[str, Any]]) -> tuple[str, Any]:
    """``(repository, branch or Change number)`` a Check Card judges, as the delivery gate reads it."""
    try:
        pr, local = card_targets(dict(card), runs)
    except (TypeError, ValueError):
        return "", None  # the gate reads no target in it either
    target = local or pr or {}
    return str(target.get("repo") or "").lower(), target.get("branch", target.get("number"))


def _other_unit(subject: Optional[RoundSubject], workstream: str, unit: Any) -> bool:
    return subject is not None and (workstream not in ("", subject.workstream) or unit not in (None, subject.unit))


def _verifiers(repo: str, change: Any, claim: Optional[SubjectClaim]) -> set[str]:
    """Workstreams whose rounds or Check Cards can vouch for the Change, excluding other Units."""
    full = str((get_repo(repo) or {}).get("repo") or repo).lower()
    named = isinstance(change, str)
    found = read_landing_round(repo, {"branch" if named else "pr_number": change}, claim)
    if not found.readable:
        raise CardStateUnknown("the Verification records are unreadable")
    subject = found.subject if found.refusal is None else None
    cards, runs = board_checks()
    targets = [(card, _check_target(card, list(runs.get(card["id"]) or []))) for card in cards]
    foreign = frozenset(str(c["id"]) for c in cards if _other_unit(subject, task_workstream(c), parse_unit_slug(c["body"])))
    rounds = [r for r in (_active_rows(repo, "spawn_verify") if trail_db_exists(resolve_db_path(None)) else [])
              if isinstance(r["evidence"], dict) and not _other_unit(subject, str(r["workstream"] or ""), r["evidence"].get("unit"))]
    branches = {change}
    if not named:
        own = [] if found.linked else [r for r in rounds if r["evidence"].get("pr_number") == change][:1]
        checks = [] if own or found.linked else [c for c, target in targets if target == (full, change) and c["id"] not in foreign]
        if own or checks:
            return _names(own, checks)
        branches = _published(repo, change)[1]
    return _names([r for r in rounds if r["evidence"].get("branch") in branches],
                  [c for c, (where, name) in targets if where == full and name in branches and c["id"] not in foreign])


def _names(rounds: list[dict[str, Any]], cards: list[dict[str, Any]]) -> set[str]:
    return {str(r["workstream"]) for r in rounds if r["workstream"]} | {task_workstream(c) for c in cards} - {""}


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
