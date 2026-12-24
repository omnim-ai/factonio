"""Base-only update of one published Change (``rebase_change`` rows): Git replays its recorded head onto the moved default
branch and publishes exactly that result, so keeping a Change current starts no Build and spends no Retry.

Everything up to the push only reads and refuses. The push names one branch and the exact head it replaces, and success
is reported only after the remote shows the new head and the Decision Trail recorded it.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import get_repo, resolve_generated_rebuild_command
from ..foundation.git_cli import git_err
from ..foundation.validators import validate_default_branch
from ..trail import log_decision
from .forge import entry_checkout, repo_forge_id
from .generated import classify_restack_overlap, restack_continuity
from .git_ops import compute_patch_id, fetch_branch, remote_branch_commit, verify_commit
from .pause_gate import forge_pause_refusal
from .pr_gate import inspect_pr_gate
from .publish_verify import verify_state_outcome
from .round_scope import landing_claim
from .rebase_core import (
    COUNTED_PATH, RebaseRefused, RebaseRequest, carries_verdicts, parse_request, require_all_used, require_target,
)
from .rebase_provenance import Provenance, load_provenance
from .rebase_replay import Replay, Replayer

# Patch seams (`factonio.repos._run_git`, `tempfile`) resolve through the package facade at call time.
_facade = sys.modules[__package__]
_REMOTE = "origin"
_ERRORS = (ValueError, RuntimeError, OSError, subprocess.SubprocessError, sqlite3.Error)


@dataclass(frozen=True)
class _Target:
    """Every fact the update is bound to; read again just before the push and refused when any of it moved."""

    entry: Mapping[str, Any]
    cwd: Path
    source: Provenance
    branch: str
    base_branch: str
    base_sha: str


def _read_target(req: RebaseRequest) -> _Target:
    entry = get_repo(req.repo)
    if entry is None or repo_forge_id(entry) not in ("github", "gitlab"):
        raise RebaseRefused("the Repository is not registered with a GitHub or GitLab forge")
    paused = forge_pause_refusal(req.workstream, str(entry["repo"]), req.change_id, "rebasing")
    if paused is not None:
        raise RebaseRefused(paused["error"], **{k: paused[k] for k in ("blocked_by",) if k in paused})
    cwd = entry_checkout(entry)
    if cwd is None:
        raise RebaseRefused("the Repository's local checkout is not registered or missing")
    source = load_provenance(req, entry)
    base_branch = validate_default_branch(entry.get("default_branch") or "main")
    gate = inspect_pr_gate(req.repo, req.change_id, check_trunk_drift=False, record_trail=False, source=None)
    branch = validate_default_branch(require_target(
        gate, full_repo=str(entry["repo"]), default_branch=base_branch, expected_head=req.expected_head_sha,
        recorded_branch=source.branch))
    base_sha = remote_branch_commit(cwd, _REMOTE, base_branch)
    if base_sha is None or remote_branch_commit(cwd, _REMOTE, branch) != req.expected_head_sha:
        raise RebaseRefused("the remote's current base or Change branch could not be read at the expected head")
    return _Target(entry, cwd, source, branch, base_branch, base_sha)


def _fetch(target: _Target, head: str) -> None:
    fetched = [fetch_branch(target.cwd, _REMOTE, b) for b in (target.base_branch, target.branch)]
    if not all(fetched) or not all(verify_commit(target.cwd, sha) for sha in (target.base_sha, head)):
        raise RebaseRefused("the base and the Change could not be fetched at their current commits; request again")


def _patch_id(cwd: Path, head: str, base: str) -> Optional[str]:
    try:
        return compute_patch_id(cwd, head, base_ref=base)
    except _ERRORS:
        return None


def _verified(req: RebaseRequest, target: _Target) -> bool:
    """Whether the round governing the request's Unit passed, with no countersign, at a head with this same patch."""
    outcomes = (verify_state_outcome(str(target.entry["repo"]), req.change_id, head_sha=head,
                                     base_branch=target.base_branch, pinned=True,
                                     claim=landing_claim(req.workstream, req.card_id))
                for head in target.source.verified_heads)
    return any(o.refusal is None and not o.untracked for o in outcomes)


def _disposition(req: RebaseRequest, target: _Target, base: str, replay: Replay) -> dict[str, Any]:
    """Patch ids and whether existing Verdicts stay eligible; refuses when a configured rebuild of overlapping generated
    files would be owed."""
    old, new, cwd = req.expected_head_sha, replay.new_head_sha, target.cwd
    overlap, checked = classify_restack_overlap(cwd, target.base_sha, old, base, also=(old, new))
    if (overlap or not checked) and resolve_generated_rebuild_command(target.entry):
        raise RebaseRefused(f"generated files changed on both sides need the Repository's rebuild, which cannot be proven; "
                            f"{COUNTED_PATH}")
    before, after = _patch_id(cwd, old, base), _patch_id(cwd, new, target.base_sha)
    carried = carries_verdicts(
        forge=repo_forge_id(target.entry), clean=not replay.resolved, open_repairs=target.source.open_repairs,
        same_patch=restack_continuity(before, after, generated_rebuilt=False, generated_overlap=bool(overlap),
                                      overlap_checked=checked),
        verified=_verified(req, target))
    return {"before_patch_id": before, "after_patch_id": after, "verdict_continuous": carried,
            "reverify_required": not carried}


def _push(target: _Target, old: str, new: str, result: dict[str, Any]) -> None:
    """Push exactly ``new`` over exactly ``old``. A failed push that left the old head in place refuses; any other end
    than the remote showing ``new`` after this push moved it raises `_Unconfirmed`."""
    ref = f"refs/heads/{target.branch}"
    result["pushed"] = None  # unknown until Git answers
    try:
        # Hooks are off: they would run in the registered checkout, which this update must leave alone.
        proc = _facade._run_git(
            ["-c", "core.hooksPath=/dev/null", "push", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
             f"--force-with-lease={ref}:{old}", _REMOTE, f"{new}:{ref}"], cwd=target.cwd, timeout=180)
        moved, problem = proc.returncode == 0 and f"+\t{new}:{ref}\t" in proc.stdout, git_err(proc, "push")
    except _ERRORS as exc:
        moved, problem = False, f"git push did not finish ({type(exc).__name__})"
    live = remote_branch_commit(target.cwd, _REMOTE, target.branch)
    if moved:
        result["pushed"] = True
    elif live == old:
        result["pushed"] = False
        raise RebaseRefused(f"{problem}; the Change is unchanged")
    if not moved or live != new:
        raise _Unconfirmed("the push was sent, but the Change's live head could not be confirmed" if moved else
                           f"{problem}, and the Change is no longer at its old head", live)


class _Unconfirmed(RuntimeError):
    def __init__(self, message: str, live_head_sha: Optional[str]) -> None:
        super().__init__(message)
        self.live_head_sha = live_head_sha


_EVIDENCE = (
    "repo", "change_id", "unit", "head_branch", "old_head_sha", "new_head_sha", "target_base", "target_base_sha",
    "merge_base_sha", "before_patch_id", "after_patch_id", "resolutions", "proof", "retry_cost", "pushed", "retargeted",
    "verdict_continuous", "reverify_required", "open_findings",
)


def _record(req: RebaseRequest, target: _Target, result: dict[str, Any], actor: Optional[str]) -> str:
    choices = len(result["resolutions"])
    row = log_decision(
        "rebase_change", workstream=req.workstream, repo_slug=str(target.entry.get("slug") or target.entry["repo"]),
        phase="gate", card_id=req.card_id, actor=actor, evidence={k: result[k] for k in _EVIDENCE},
        why=f"Change #{req.change_id} replayed onto {target.base_branch} at {target.base_sha[:12]} "
            f"({choices} conflict choice(s)); no Retry spent",
        result="continuous" if result["verdict_continuous"] else "reverify_required")
    return str(row["id"])


def _replay(req: RebaseRequest, target: _Target, result: dict[str, Any]) -> Optional[Replay]:
    """The proven replay with its disposition in ``result``, or ``None`` when the Change is already on the base."""
    scope = (str(target.entry["repo"]).lower(), str(req.change_id), target.branch, req.expected_head_sha, target.base_sha)
    with _facade.tempfile.TemporaryDirectory(prefix="factonio-rebase-") as tmp:
        git = Replayer(target.cwd, Path(tmp).resolve(), target.base_sha, scope, req.choices)
        base, commits = git.commits(req.expected_head_sha)
        result["merge_base_sha"] = base
        if not commits:
            raise RebaseRefused("the base already contains this Change's head; there is nothing to update")
        if base == target.base_sha:
            require_all_used(req.choices, ())
            return None
        replay = git.replay(base, commits)
    result.update(new_head_sha=replay.new_head_sha, resolutions=replay.resolved,
                  proof={"kind": "resolved_replay" if replay.resolved else "clean_replay", "steps": replay.steps},
                  **_disposition(req, target, base, replay))
    return replay


def _update(req: RebaseRequest, result: dict[str, Any], actor: Optional[str]) -> None:
    target = _read_target(req)
    repairs = target.source.open_repairs
    result.update(unit=target.source.unit, head_branch=target.branch, target_base=target.base_branch,
                  target_base_sha=target.base_sha, open_findings=list(repairs))
    owed = f"the Unit still owes repairs ({', '.join(repairs)}), which a conflict choice cannot make; {COUNTED_PATH}"
    if repairs and req.choices:
        raise RebaseRefused(owed)
    _fetch(target, req.expected_head_sha)
    try:
        replay = _replay(req, target, result)
    except RebaseRefused as exc:
        if repairs and exc.fields.get("conflict"):
            raise RebaseRefused(owed) from None
        raise
    if replay is None:
        current = repo_forge_id(target.entry) == "github" and not repairs and _verified(req, target)
        result.update(ok=True, noop=True, new_head_sha=req.expected_head_sha, verdict_continuous=current,
                      reverify_required=not current)
        return
    if _read_target(req) != target:
        raise RebaseRefused("the base, the Change or its records moved during the replay; request again")
    _push(target, req.expected_head_sha, replay.new_head_sha, result)
    try:
        result["decision_id"] = _record(req, target, result, actor)
    except Exception as exc:  # any store failure: the push stands, so it must be reported, never retried
        raise _Unconfirmed(f"the Change moved, but the Decision Trail did not record it ({type(exc).__name__})",
                           replay.new_head_sha) from None
    result["ok"] = True


def rebase_change(args: Mapping[str, Any], *, actor: Optional[str] = None) -> dict[str, Any]:
    """Update one open, unstacked, same-repository Change onto its moved default base without a Build or a Retry.

    ``args`` is the tool call (`rebase_core.parse_request`; ``ValueError`` when malformed). ``ok`` is true only for a
    confirmed and recorded update, or a ``noop``. A refusal published nothing; ``conflict`` lists the files that need a
    choice; ``unconfirmed`` means the push may stand and must be reconciled from the reported commits, not repeated.
    """
    req = parse_request(args)
    result: dict[str, Any] = {
        "ok": False, "repo": req.repo, "change_id": req.change_id, "workstream": req.workstream, "card_id": req.card_id,
        "unit": None, "head_branch": None, "old_head_sha": req.expected_head_sha, "new_head_sha": None,
        "target_base": None, "target_base_sha": None, "merge_base_sha": None, "noop": False, "conflict": False,
        "conflicts": [], "resolutions": [], "proof": None, "before_patch_id": None, "after_patch_id": None,
        "pushed": False, "retargeted": False, "verdict_continuous": False, "reverify_required": True,
        "open_findings": [], "retry_cost": 0, "decision_id": None,
    }
    try:
        _update(req, result, actor)
    except _Unconfirmed as exc:
        result.update(unconfirmed=True, live_head_sha=exc.live_head_sha, verdict_continuous=False, reverify_required=True,
                      error=f"{exc}. Do not repeat the request: compare the live head with new_head_sha, then Verify the "
                            "live head or ask the owner")
    except _ERRORS as exc:
        result.update(new_head_sha=None, resolutions=[], proof=None, before_patch_id=None, after_patch_id=None,
                      verdict_continuous=False, reverify_required=True, refused=True, error=str(exc))
        result.update(exc.fields if isinstance(exc, RebaseRefused) else {})
    return result
