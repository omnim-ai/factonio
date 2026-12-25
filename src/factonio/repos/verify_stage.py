"""Thin shell (read-only): which stage a Verify request is (`verification.delivery_target.verify_stage`), from the
recorded binding and the commits the registered checkout holds now, and whether a recorded round still proves it.

A bound stage compares local branches only. ``origin/<integration branch>`` is never read: a branch of that name upstream
is somebody else's. The combined stage also needs the local default branch to be at the upstream's live tip."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import resolve_rigor
from ..foundation.store_kanban import CardStateUnknown, resolve_kanban_db_path
from ..trail.integration import binding_rows_on
from ..verification.delivery_target import (
    DeliveryBinding, VerifyStage, recorded_binding, route_problem, verify_stage,
)
from .git_ops import remote_branch_commit, verify_commit
from .pause_gate import branch_owners, fork_context, recorded_workstream, recording_workstreams


def local_tip(cwd: Path, branch: str) -> Optional[str]:
    """The commit of the local ``branch``, never that of a tag or remote-tracking branch of the same name."""
    return verify_commit(cwd, f"refs/heads/{branch}")


def _governing(workstream: str, repo: str, branch: Optional[str]) -> DeliveryBinding:
    """The binding governing a round of ``workstream``. A local ``branch`` built for, or owned by, other Workstreams only is
    theirs: a bound (or unknown) one of them governs it, and a bound ``workstream`` cannot verify it as its own Unit."""
    bind = recorded_workstream(workstream)[0]
    if branch is None or bind.state == "unknown" or branch == bind.branch:
        return bind
    # Without a board there is no Build of anybody's; one that cannot be read still refuses.
    built = recording_workstreams(repo, branch) if resolve_kanban_db_path().exists() else []
    owners = dict.fromkeys([*built, *branch_owners(repo, branch)])
    if workstream in owners:
        return bind
    if bind.state == "bound" and owners:
        raise ValueError(f"branch {branch!r} is the work of Workstream {next(iter(owners))!r}, not of {workstream!r}")
    others = (recorded_workstream(name)[0] for name in owners)
    return next((b for b in others if b.state != "unbound"), bind)


def _require_upstream(cwd: Path, default: str, sha: str) -> None:
    live = remote_branch_commit(cwd, "origin", default)
    if live is None:
        raise ValueError(f"the live tip of the upstream default branch {default!r} cannot be read from origin")
    if live != sha:
        raise ValueError(f"the local default branch {default!r} is at {sha[:12]}, but upstream is at {live[:12]}. While the "
                         f"checkout is idle, bring local {default!r} to {live}, then verify again")


def resolve_stage(repo: Mapping[str, Any], workstream: str, target: Optional[Mapping[str, str]],
                  unit: Optional[str]) -> VerifyStage:
    """The stage of a Verify request of the registered ``repo`` (``target``: its local ``branch`` and ``base_branch``,
    ``None`` for a numbered Change), a bound one with its base commit. `CardStateUnknown` when the binding cannot be
    established, ``ValueError`` when the request does not match it or its base cannot be used."""
    branch, base = (None, None) if target is None else (target["branch"], target["base_branch"])
    bind = _governing(workstream, str(repo["repo"]), branch)
    if bind.state == "unknown":
        raise CardStateUnknown(f"the integration branch cannot be established ({bind.reason})", workstream)
    default = str(repo.get("default_branch") or "main")
    stage = verify_stage(bind, workstream=workstream, repo_slug=str(repo["slug"]), default_branch=default, branch=branch,
                         base_branch=base, unit=unit)
    if not stage.bound:
        return stage
    cwd = Path(str(repo["path"])).expanduser()
    sha = local_tip(cwd, str(base))
    if sha is None:
        raise ValueError(f"the local base branch {base!r} does not exist in the registered checkout")
    if stage.stage == "combined":
        _require_upstream(cwd, default, sha)
    return replace(stage, base_sha=sha)


def stage_moved(repo: Mapping[str, Any], workstream: str, stage: VerifyStage) -> Optional[str]:
    """Why ``stage`` no longer holds: the binding, or a bound stage's local base commit, changed since it was resolved."""
    bind = recorded_workstream(workstream)[0]
    if bind.state == "unknown":
        return f"the integration branch cannot be established ({bind.reason})"
    if bind.consent_revision != stage.binding_revision:
        return "the integration branch of its Workstream changed meanwhile"
    cwd = Path(str(repo["path"])).expanduser()
    if stage.bound and local_tip(cwd, str(stage.base_branch)) != stage.base_sha:
        return f"the local base branch {stage.base_branch!r} moved meanwhile"
    return None


def stage_rigor(stage: VerifyStage, repo_slug: str, rigor: Optional[str]) -> str:
    """The effective rigor: an explicit ``rigor`` never lowers a bound stage below the Repository's."""
    asked = resolve_rigor(repo_slug=repo_slug, override=rigor)
    return "high" if stage.bound and resolve_rigor(repo_slug=repo_slug) == "high" else asked


def current_stage(repo: Mapping[str, Any], workstream: str, target: Mapping[str, str], unit: Optional[str]) -> VerifyStage:
    """The stage a recorded round of ``target`` must prove now; raises like `resolve_stage`."""
    bind = recorded_workstream(workstream)[0]
    if bind.state == "unbound":
        return VerifyStage(binding_revision=bind.consent_revision)
    return resolve_stage(repo, workstream, target, unit)


def fork_unit_round(repo: Mapping[str, Any], row: Mapping[str, Any], target_base: Any, trail_conn: Any = None) -> bool:
    """Whether the ``spawn_verify`` ``row`` is a fork Unit's round against ``target_base`` under the binding its Workstream
    has now: the only round that owes no specialist review. ``trail_conn``: the caller's lent `trail.db` snapshot."""
    evidence, workstream = row["evidence"], str(row.get("workstream") or "")
    if evidence.get("stage") != "unit" or evidence.get("base_branch") != target_base:
        return False
    bind = recorded_workstream(workstream)[0] if trail_conn is None else \
        recorded_binding(workstream, binding_rows_on(trail_conn, workstream), fork_context(repo))
    if bind.state != "bound":
        return False
    try:
        now = verify_stage(bind, workstream=workstream, repo_slug=str(repo.get("slug") or ""),
                           default_branch=str(repo.get("default_branch") or "main"), branch=evidence.get("branch"),
                           base_branch=target_base, unit=evidence.get("unit"))
    except ValueError:
        return False
    return now.stage == "unit" and route_problem(evidence, now) is None
