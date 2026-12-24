"""The checks every forge write runs first: publish, land and restack refuse while their Workstream is paused (#476),
refuse ``state_unknown`` while its state cannot be established, and refuse ``integration_unavailable`` for a
Workstream bound to an integration branch (#741), whose deliveries must never reach these direct paths.

The Workstream is the caller's explicit one, else every Workstream whose Build Card recorded the target (its branch
or Change) and, for a Change number, every Workstream a ``publish_change`` Trail row that created that Change names or
whose Build Card recorded that row's branch (a local-first Build records only its branch). Each is checked through
the creation gate's own state read (`store_kanban.forge_gate_refusal`). Reads only: nothing here records, holds or
creates anything.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.store_kanban import CardStateUnknown, forge_gate_refusal, task_workstream
from ..foundation.validators import DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST
from ..foundation.vocabulary import StateUnknown
from ..trail.audit import ACTIVE_DV_SQL
from ..trail.decisions import workstream_repos_on_conn
from ..trail.integration import binding_rows_on, verified_before_binding, workstreams_naming_branch
from ..trail.store import (
    query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, trail_health,
)
from ..verification.delivery_target import UNBOUND, DeliveryBinding, recorded_binding
from .build_records import board_builds, recorded_target
from .git_ops import repo_host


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


def _publish_rows(repo: str) -> list[dict[str, Any]]:
    """Every active ``publish_change`` row of ``repo`` (any spelling its rows carry); `CardStateUnknown` when
    `trail.db` is missing or unhealthy (`trail_health`: a row there may link the Change). Never creates it."""
    entry = get_repo(repo)
    spellings = sorted({str((entry or {}).get("slug") or ""), repo, repo.lower()} - {""})
    path = resolve_db_path(None)
    problem = trail_health(path, write_probe=False)
    if problem is not None:
        raise CardStateUnknown(f"the Decision Trail {path.name} is {problem}")
    sql = ACTIVE_DV_SQL.format(decisions="?", where=f"AND d.repo_slug IN ({', '.join('?' * len(spellings))})")
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return [row_to_dict(r) for r in conn.execute(sql, ["publish_change", *spellings])]


def _published(repo: Optional[str], change: Any) -> tuple[set[str], set[str]]:
    """``(Workstreams, branches)`` named by every active ``publish_change`` row of ``repo`` that created Change number
    ``change``; `CardStateUnknown` when the Repository registry or `trail.db` cannot be read (a row there may link it).
    """
    if isinstance(change, bool) or not isinstance(change, int) or not repo:
        return set(), set()
    try:
        rows = _publish_rows(repo)
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise CardStateUnknown(f"the Decision Trail publish records are unreadable ({exc})") from None
    links = [r["evidence"] | {"workstream": r["workstream"]} for r in rows
             if isinstance(r["evidence"], dict) and r["evidence"].get("change_id") == change
             and r["evidence"].get("target") != "integration"]  # a fork numbers its own Changes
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


def fork_context(entry: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    """The canonical fork settings a binding records and is later compared with; ``None`` when ``entry`` names no fork
    on a forge or its stored settings are unusable."""
    if entry is None:
        return None
    names = [entry.get(key) for key in ("integration_remote", "integration_repo")]
    try:
        forge, host = resolve_repo_forge_id(entry), repo_host(entry)
    except ValueError:
        return None
    if forge == "local" or not all(isinstance(name, str) and name for name in names):
        return None
    default = DEFAULT_GITLAB_HOST if forge == "gitlab" else DEFAULT_GITHUB_HOST
    return {"forge": forge, "host": host or default, "upstream": str(entry.get("repo") or "").lower(),
            "remote": str(names[0]), "repo": str(names[1]).lower()}


def recorded_workstream(workstream: str) -> tuple[DeliveryBinding, str]:
    """``(binding, Repository slug or "")`` the Decision Trail records, without the board's state check; an unreadable
    Trail or registry is ``unknown``."""
    path, rows, slug = resolve_db_path(None), list[dict[str, Any]](), ""
    try:
        if trail_db_exists(path):
            with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
                slug = workstream_repos_on_conn(conn, [workstream], any_decision=True).get(workstream, "")
                rows = binding_rows_on(conn, workstream)
        entry = get_repo(slug) if slug else None
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", workstream, reason=str(exc)), ""
    return recorded_binding(workstream, rows, fork_context(entry)), slug


def workstream_binding(workstream: str) -> DeliveryBinding:
    """The recorded binding of ``workstream``; ``unknown`` when its board or Trail state cannot be established."""
    try:
        forge_gate_refusal(workstream, "delivering")  # raises on a lost or unproven history; a pause is refused later
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", workstream, reason=str(exc))
    return recorded_workstream(workstream)[0]


def branch_owners(repo: Optional[str], branch: Any) -> list[str]:
    """The Workstreams of ``repo`` whose integration branch is ``branch`` now: delivering it is delivering their work."""
    entry = get_repo(repo) if repo and isinstance(branch, str) else None
    if entry is None:
        return []
    return [name for name in workstreams_naming_branch(str(entry["slug"]), branch)
            if recorded_workstream(name)[0].branch == branch]


def governing_binding(named: Optional[str], repo: Optional[str], change: Any) -> DeliveryBinding:
    """The integration binding governing ``change`` of ``repo``: the ``named`` Workstream's when it is bound, else that
    of any Workstream recorded for the Change or bound to that very branch, so naming another Workstream (or none) never
    hides a binding. ``unknown`` wins over ``unbound``. A missing ``change`` checks only ``named``."""
    try:
        found = _change_bindings(named, repo, change)
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        return DeliveryBinding("unknown", getattr(exc, "workstream", None) or named, reason=str(exc))
    unbound = next((b for b in found if b.decision), UNBOUND)
    return next((b for state in ("bound", "unknown") for b in found if b.state == state), unbound)


def _change_bindings(named: Optional[str], repo: Optional[str], change: Any) -> list[DeliveryBinding]:
    names = [named] if named else []
    if change:
        names += [*recording_workstreams(repo, change), *branch_owners(repo, change)]
    return [workstream_binding(name) for name in dict.fromkeys(names)]


def _stale_proof(named: Optional[str], repo: Optional[str], change: Any) -> Optional[str]:
    """The unbound Workstream whose Verification of ``change`` predates its newest integration branch change."""
    targets = [change, *sorted(_published(repo, change)[1])]
    return next((str(b.workstream) for b in _change_bindings(named, repo, change)
                 if b.decision and verified_before_binding(str(b.workstream), targets)), None)


def _binding_refusal(named: Optional[str], repo: Optional[str], change: Any, action: str) -> Optional[dict[str, Any]]:
    bind = governing_binding(named, repo, change)
    if bind.state == "unbound":
        stale = _stale_proof(named, repo, change) if bind.decision and action in ("publishing", "landing") else None
        return None if stale is None else {
            "workstream": stale, "blocked_by": "verification_outdated",
            "error": f"Workstream {stale!r} changed its integration branch after this work was verified, so {action} it "
                     "needs a new Verification round"}
    if bind.state == "unknown":
        return {"workstream": bind.workstream, "blocked_by": "state_unknown",
                "error": f"state_unknown: the integration branch cannot be established ({bind.reason})"}
    return {"workstream": bind.workstream, "blocked_by": "integration_unavailable",
            "error": f"Workstream {bind.workstream!r} delivers through integration branch {bind.branch!r}: {action} it "
                     "is not available yet, and it never falls back to direct delivery"}


def forge_pause_refusal(workstream: Optional[str], repo: Optional[str], change: Any, action: str
                        ) -> Optional[dict[str, Any]]:
    """``{workstream, error}`` when ``action`` on ``change`` of ``repo`` is refused because its Workstream is paused,
    plus ``blocked_by`` when its state cannot be established (``state_unknown``), it is bound to an integration
    branch (``integration_unavailable``) or that branch changed since the work was verified
    (``verification_outdated``); else ``None``."""
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    try:
        for name in [named] if named else recording_workstreams(repo, change):
            refusal = forge_gate_refusal(name, action)
            if refusal is not None:
                return {"workstream": name, "error": refusal}
    except StateUnknown as exc:
        return {"workstream": exc.workstream or named, "error": str(exc), "blocked_by": exc.blocked_by}
    return _binding_refusal(named, repo, change, action)
