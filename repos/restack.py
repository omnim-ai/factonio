"""Stacked PRs: true-base patch-ids and clean-worktree restacks of one PR or a whole stack."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import get_repo
from ..git_cli import git_err
from ..validators import normalize_repo, validate_default_branch, validate_pr_number
from .git_ops import (
    compute_patch_id,
    fetch_branch,
    fetch_pull_head,
    fetch_refspec,
    validate_git_ref,
    validate_remote,
    verify_commit,
)
from .pr_gate import inspect_pr_gate
from .registry import registered_checkout

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def inspect_pr_patch_id(
    repo_spec: str,
    pr_number: int,
    *,
    base_ref: Optional[str] = None,
    remote: str = "origin",
    fetch: bool = False,
) -> dict[str, Any]:
    """Stable patch-id of a live PR measured against its true base (``<remote>/<baseRefName>``)."""
    gate = inspect_pr_gate(repo_spec, pr_number, check_trunk_drift=False, record_trail=False)
    if not gate.get("ok"):
        return {**gate, "patch_id": None}
    out: dict[str, Any] = {
        "ok": False,
        "repo": gate["repo"],
        "pr_number": gate["pr_number"],
        "base_branch": gate.get("base_branch"),
        "default_branch": gate.get("default_branch"),
        "is_stacked": gate.get("is_stacked"),
        "head_sha": gate.get("head_sha"),
        "base_ref": None,
        "merge_base": None,
        "patch_id": None,
    }
    try:
        remote = validate_remote(remote)
        _, cwd = registered_checkout(repo_spec)
        if cwd is None:
            return {**out, "error": "local checkout not registered or missing"}
        base_branch = validate_default_branch(gate.get("base_branch") or gate.get("default_branch") or "main")
        head = validate_git_ref(str(gate.get("head_sha") or ""), "head_sha")
        if fetch:
            fetch_branch(cwd, remote, base_branch)
            if not verify_commit(cwd, head):
                if not (gate.get("head_branch") and fetch_branch(cwd, remote, str(gate["head_branch"]))):
                    fetch_pull_head(cwd, remote, int(pr_number))
        resolved_base = validate_git_ref(base_ref, "base_ref") if base_ref else f"{remote}/{base_branch}"
        if not verify_commit(cwd, head):
            return {**out, "base_ref": resolved_base, "error": f"PR head {head} is not available locally (try fetch=True)"}
        mb = _facade._run_git(["merge-base", resolved_base, head], cwd=cwd)
        if mb.returncode != 0 or not mb.stdout.strip():
            return {**out, "base_ref": resolved_base, "error": git_err(mb, "merge-base")}
        patch_id = compute_patch_id(cwd, head, base_ref=resolved_base)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return {**out, "error": str(exc)}
    return {**out, "ok": True, "base_ref": resolved_base, "merge_base": mb.stdout.strip(), "patch_id": patch_id}


def _gh_pr_view(full_repo: str, pr_number: int, fields: str) -> Optional[dict[str, Any]]:
    try:
        proc = _facade._run_gh(["pr", "view", str(int(pr_number)), "--repo", full_repo, "--json", fields])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _resolve_old_base(
    cwd: Path,
    full_repo: str,
    *,
    remote: str,
    old_base_sha: Optional[str],
    parent_pr: Optional[int],
    old_base_branch: Optional[str],
    target_base: str,
) -> tuple[Optional[str], str]:
    """Commit the PR's own commits were stacked on: explicit sha -> parent PR head -> old base branch."""
    if old_base_sha:
        ref = validate_git_ref(old_base_sha, "old_base_sha")
        sha = verify_commit(cwd, ref)
        if not sha and fetch_refspec(cwd, remote, ref):
            sha = verify_commit(cwd, ref)
        if not sha:
            raise RuntimeError(f"old_base_sha {ref!r} is not available locally")
        return sha, "old_base_sha"
    if parent_pr is not None:
        parent = _gh_pr_view(full_repo, parent_pr, "headRefOid,headRefName,baseRefName,state") or {}
        oid = str(parent.get("headRefOid") or "")
        if oid:
            sha = verify_commit(cwd, oid)
            if not sha and fetch_pull_head(cwd, remote, parent_pr):
                sha = verify_commit(cwd, oid)
            if sha:
                return sha, f"parent_pr #{int(parent_pr)}"
    if old_base_branch and old_base_branch != target_base:
        fetch_branch(cwd, remote, old_base_branch)
        sha = verify_commit(cwd, f"refs/remotes/{remote}/{old_base_branch}")
        if sha:
            return sha, f"{remote}/{old_base_branch}"
    return None, "none"


def _record_restack(result: dict[str, Any], *, repo_slug: str, tenant: Optional[str],
                    card_id: Optional[str], actor: Optional[str]) -> None:
    from ..trail import record_transition

    if result.get("conflict"):
        outcome = "conflict"
    elif not result.get("ok"):
        outcome = "error"
    else:
        outcome = "continuous" if result.get("verdict_continuous") else "reverify_required"
    why = result.get("error") or (
        f"PR #{result.get('pr_number')} restacked onto {result.get('target_base')}: "
        + ("patch-id unchanged" if result.get("verdict_continuous") else "patch-id changed; re-verify")
    )
    keys = (
        "pr_number", "head_branch", "old_head_sha", "new_head_sha", "old_base_branch", "target_base",
        "old_base_commit", "old_base_source", "rebase_mode", "before_patch_id", "after_patch_id",
        "verdict_continuous", "reverify_required", "conflict", "conflict_files", "pushed", "retargeted", "dry_run",
    )
    record_transition(
        "restack_pr",
        tenant=tenant or "",
        repo_slug=repo_slug,
        phase="gate",
        card_id=card_id or "",
        actor=actor,
        why=str(why)[:500],
        evidence={k: result.get(k) for k in keys},
        result=outcome,
    )


def _validate_restack_args(
    pr_number: int,
    parent_pr: Optional[int],
    remote: str,
    new_base: Optional[str],
    verified_head_sha: Optional[str],
    old_base_sha: Optional[str],
) -> tuple[int, Optional[int], str, Optional[str], Optional[str], Optional[str]]:
    pr_number = validate_pr_number(pr_number)
    if parent_pr is not None:
        parent_pr = validate_pr_number(parent_pr, "parent_pr")
    remote = validate_remote(remote)
    if new_base is not None:
        new_base = validate_default_branch(new_base)
    if verified_head_sha is not None:
        verified_head_sha = validate_git_ref(verified_head_sha, "verified_head_sha")
    if old_base_sha is not None:
        old_base_sha = validate_git_ref(old_base_sha, "old_base_sha")
    return pr_number, parent_pr, remote, new_base, verified_head_sha, old_base_sha


def _fetch_restack_refs(
    cwd: Path, remote: str, *, target_base: str, target_ref: str, head_branch: str, old_head: str, pr_number: int,
) -> Optional[str]:
    if not fetch_branch(cwd, remote, target_base) and not verify_commit(cwd, f"refs/remotes/{target_ref}"):
        return f"cannot fetch {remote} {target_base}"
    if not verify_commit(cwd, old_head):
        if not fetch_branch(cwd, remote, head_branch) or not verify_commit(cwd, old_head):
            fetch_pull_head(cwd, remote, pr_number)
    if not verify_commit(cwd, old_head):
        return f"PR head {old_head} is not available locally after fetch"
    return None


def _rebase_failure(wt: Path, rebased: Any) -> dict[str, Any]:
    unmerged = _facade._run_git(["diff", "--name-only", "--diff-filter=U"], cwd=wt)
    files = [line for line in unmerged.stdout.splitlines() if line.strip()]
    _facade._run_git(["rebase", "--abort"], cwd=wt, timeout=60)
    output = (rebased.stderr or rebased.stdout or "").strip()
    conflict = bool(files) or "conflict" in output.lower()
    last_line = (output.splitlines() or ["unknown"])[-1]
    return {
        "conflict": conflict,
        "conflict_files": files,
        "error": ("rebase conflict: " if conflict else "rebase failed: ") + last_line,
    }


def _restack_publish(
    finish: Callable[..., dict[str, Any]],
    result: dict[str, Any],
    wt: Path,
    *,
    head_branch: str,
    old_head: str,
    new_head: str,
    remote: str,
    push: bool,
    retarget: bool,
    dry_run: bool,
    pr_number: int,
    full_repo: str,
    old_base_branch: Any,
    target_base: str,
) -> Optional[dict[str, Any]]:
    if not dry_run and push and not result["noop"]:
        pushed = _facade._run_git(
            ["push", f"--force-with-lease=refs/heads/{head_branch}:{old_head}", remote,
             f"{new_head}:refs/heads/{head_branch}"],
            cwd=wt, timeout=180,
        )
        if pushed.returncode != 0:
            return finish(error=git_err(pushed, "push --force-with-lease"))
        result["pushed"] = True
    if not dry_run and retarget and old_base_branch != target_base:
        edit = _facade._run_gh(
            ["pr", "edit", str(pr_number), "--repo", full_repo, "--base", target_base], timeout=60
        )
        if edit.returncode != 0:
            detail = (edit.stderr or edit.stdout or f"gh exit {edit.returncode}").strip()
            return finish(error=f"gh pr edit --base {target_base} failed: {detail}")
        result["retargeted"] = True
    return None


def _restack_in_worktree(
    finish: Callable[..., dict[str, Any]],
    result: dict[str, Any],
    cwd: Path,
    wt: Path,
    *,
    old_head: str,
    old_base_commit: Optional[str],
    target_ref: str,
    head_branch: str,
    remote: str,
    push: bool,
    retarget: bool,
    dry_run: bool,
    pr_number: int,
    full_repo: str,
    old_base_branch: Any,
    target_base: str,
) -> dict[str, Any]:
    added = _facade._run_git(["worktree", "add", "--detach", str(wt), old_head], cwd=cwd, timeout=120)
    if added.returncode != 0:
        return finish(error=git_err(added, "worktree add"))
    rebase_args = ["-c", "rebase.updateRefs=false", "-c", "rebase.autoStash=false", "rebase", "--no-autosquash"]
    if old_base_commit:
        result["rebase_mode"] = "onto"
        rebase_args += ["--onto", target_ref, old_base_commit]
    else:
        result["rebase_mode"] = "plain"
        rebase_args.append(target_ref)
    rebased = _facade._run_git(rebase_args, cwd=wt, timeout=300)
    if rebased.returncode != 0:
        return finish(**_rebase_failure(wt, rebased))
    new_head = verify_commit(wt, "HEAD")
    if not new_head:
        return finish(error="cannot resolve rebased HEAD")
    result["new_head_sha"] = new_head
    result["noop"] = new_head == old_head
    try:
        result["after_patch_id"] = compute_patch_id(wt, new_head, base_ref=target_ref)
    except (ValueError, RuntimeError) as exc:
        result["after_patch_note"] = str(exc)
    continuous = bool(
        result["before_patch_id"] and result["after_patch_id"]
        and result["before_patch_id"] == result["after_patch_id"]
    )
    result.update(verdict_continuous=continuous, reverify_required=not continuous)

    stop = _restack_publish(
        finish, result, wt, head_branch=head_branch, old_head=old_head, new_head=new_head, remote=remote,
        push=push, retarget=retarget, dry_run=dry_run, pr_number=pr_number, full_repo=full_repo,
        old_base_branch=old_base_branch, target_base=target_base,
    )
    if stop is not None:
        return stop
    return finish(ok=True)


def restack_pr(
    repo_spec: str,
    pr_number: int,
    *,
    new_base: Optional[str] = None,
    old_base_sha: Optional[str] = None,
    parent_pr: Optional[int] = None,
    verified_head_sha: Optional[str] = None,
    remote: str = "origin",
    push: bool = True,
    retarget: bool = True,
    dry_run: bool = False,
    tenant: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
) -> dict[str, Any]:
    """Rebase an open PR onto ``new_base`` in a throwaway linked worktree and report verdict continuity.

    The registered checkout is never checked out or modified: the rebase runs in a temporary
    ``git worktree add --detach`` that is always removed. With a known old base commit
    (``old_base_sha`` -> ``parent_pr`` head -> ``<remote>/<old base>``) the rebase is
    ``--onto <remote>/<new_base> <old_base>``, which replays only the PR's own commits even when the
    parent was squash-merged and its branch deleted. ``verdict_continuous`` is true when the stable
    patch-id before (vs. the old base) equals the patch-id after (vs. the new base).
    """
    pr_number, parent_pr, remote, new_base, verified_head_sha, old_base_sha = _validate_restack_args(
        pr_number, parent_pr, remote, new_base, verified_head_sha, old_base_sha,
    )

    gate = inspect_pr_gate(repo_spec, pr_number, check_trunk_drift=False, record_trail=False)
    entry, cwd = registered_checkout(repo_spec)
    full_repo = str(gate.get("repo") or (entry or {}).get("repo") or normalize_repo(repo_spec)[0])
    repo_slug = str((entry or {}).get("slug") or normalize_repo(full_repo)[1])
    result: dict[str, Any] = {
        "ok": False,
        "repo": full_repo,
        "pr_number": pr_number,
        "head_branch": gate.get("head_branch"),
        "old_head_sha": gate.get("head_sha"),
        "new_head_sha": None,
        "old_base_branch": gate.get("base_branch"),
        "target_base": None,
        "old_base_commit": None,
        "old_base_source": None,
        "rebase_mode": None,
        "before_patch_id": None,
        "after_patch_id": None,
        "verdict_continuous": False,
        "reverify_required": True,
        "conflict": False,
        "conflict_files": [],
        "pushed": False,
        "retargeted": False,
        "dry_run": bool(dry_run),
        "noop": False,
    }

    def finish(**updates: Any) -> dict[str, Any]:
        result.update(updates)
        _record_restack(result, repo_slug=repo_slug, tenant=tenant, card_id=card_id, actor=actor)
        return result

    if not gate.get("ok"):
        return finish(error=str(gate.get("error") or "PR gate inspection failed"))
    if str(gate.get("state") or "").upper() != "OPEN":
        return finish(error=f"PR #{pr_number} is {gate.get('state')}; only OPEN PRs can be restacked")
    if cwd is None:
        return finish(error="local checkout not registered or missing")
    try:
        head_branch = validate_default_branch(str(gate.get("head_branch") or ""))
        old_head = validate_git_ref(str(gate.get("head_sha") or ""), "head_sha")
        target_base = validate_default_branch(new_base or gate.get("default_branch") or "main")
    except ValueError as exc:
        return finish(error=str(exc))
    old_base_branch = gate.get("base_branch")
    result["target_base"] = target_base
    target_ref = f"{remote}/{target_base}"

    fetch_error = _fetch_restack_refs(
        cwd, remote, target_base=target_base, target_ref=target_ref, head_branch=head_branch,
        old_head=old_head, pr_number=pr_number,
    )
    if fetch_error is not None:
        return finish(error=fetch_error)

    try:
        old_base_commit, source = _resolve_old_base(
            cwd, full_repo, remote=remote, old_base_sha=old_base_sha, parent_pr=parent_pr,
            old_base_branch=str(old_base_branch) if old_base_branch else None, target_base=target_base,
        )
    except (ValueError, RuntimeError) as exc:
        return finish(error=str(exc))
    result.update(old_base_commit=old_base_commit, old_base_source=source)

    before_ref = old_base_commit or (f"{remote}/{old_base_branch}" if old_base_branch else target_ref)
    try:
        result["before_patch_id"] = compute_patch_id(cwd, verified_head_sha or old_head, base_ref=before_ref)
    except (ValueError, RuntimeError) as exc:
        result["before_patch_note"] = str(exc)

    tmp_root = Path(_facade.tempfile.mkdtemp(prefix="factonio-restack-"))
    wt = tmp_root / "wt"
    result["temp_worktree"] = str(wt)
    try:
        return _restack_in_worktree(
            finish, result, cwd, wt, old_head=old_head, old_base_commit=old_base_commit, target_ref=target_ref,
            head_branch=head_branch, remote=remote, push=push, retarget=retarget, dry_run=dry_run,
            pr_number=pr_number, full_repo=full_repo, old_base_branch=old_base_branch, target_base=target_base,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return finish(error=str(exc))
    finally:
        if wt.exists():
            _facade._run_git(["worktree", "remove", "--force", str(wt)], cwd=cwd, timeout=120)
        shutil.rmtree(tmp_root, ignore_errors=True)
        _facade._run_git(["worktree", "prune"], cwd=cwd)


def restack_stack(
    repo_spec: str,
    *,
    parent_pr: Optional[int] = None,
    from_branch: Optional[str] = None,
    new_base: Optional[str] = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Restack every open PR targeting ``from_branch`` (default: the parent PR's head branch).

    With ``parent_pr``, the parent's head commit becomes each child's ``old_base_sha`` and the
    parent's base branch is the default ``new_base`` (where the parent landed).
    """
    if parent_pr is not None:
        parent_pr = validate_pr_number(parent_pr, "parent_pr")
    if from_branch is not None:
        from_branch = validate_default_branch(from_branch)
    if new_base is not None:
        new_base = validate_default_branch(new_base)
    entry = get_repo(repo_spec)
    full_repo = str(entry["repo"]) if entry else normalize_repo(repo_spec)[0]
    out: dict[str, Any] = {
        "ok": False, "repo": full_repo, "parent_pr": parent_pr, "from_branch": from_branch,
        "new_base": new_base, "results": [],
    }
    if parent_pr is not None:
        parent = _gh_pr_view(full_repo, parent_pr, "headRefOid,headRefName,baseRefName,state")
        if parent is None:
            return {**out, "error": f"cannot read parent PR #{parent_pr}"}
        from_branch = from_branch or (str(parent.get("headRefName") or "") or None)
        new_base = new_base or (str(parent.get("baseRefName") or "") or None)
        if parent.get("headRefOid") and not kwargs.get("old_base_sha"):
            kwargs["old_base_sha"] = str(parent["headRefOid"])
        out.update(from_branch=from_branch, new_base=new_base, parent_head_sha=parent.get("headRefOid"))
    if not from_branch:
        raise ValueError("restack_stack needs parent_pr or from_branch")
    proc = _facade._run_gh([
        "pr", "list", "--repo", full_repo, "--base", from_branch, "--state", "open",
        "--json", "number,headRefName,headRefOid,baseRefName", "--limit", "100",
    ])
    if proc.returncode != 0:
        return {**out, "error": f"gh pr list failed: {(proc.stderr or proc.stdout or '').strip()[:200]}"}
    try:
        children = json.loads(proc.stdout or "[]")
    except ValueError:
        return {**out, "error": "gh pr list returned invalid JSON"}
    numbers = sorted(int(c["number"]) for c in children if isinstance(c, dict) and c.get("number"))
    results = [
        restack_pr(repo_spec, n, new_base=new_base, parent_pr=parent_pr, **kwargs) for n in numbers
    ]
    return {**out, "ok": all(r.get("ok") for r in results), "results": results}
