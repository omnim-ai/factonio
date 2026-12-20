"""Worktree remote, age, base-ref and open-Change lookups for the audit."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Optional

from ..config.config import get_repo
from ..foundation.validators import full_sha_or_none
from .forge import FORGE_ERRORS, is_github, repo_forge, repo_identity
from .git_ops import gh_call_kwargs, gh_repo_arg, is_local_only_repo, repo_host, validate_git_ref

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def classify_remote(wt_path: Path, branch: Optional[str]) -> str:
    if not branch:
        return "detached"
    upstream = _facade._run_git_ro(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], cwd=wt_path)
    remote_ref = upstream.stdout.strip() if upstream.returncode == 0 else ""
    if not remote_ref:
        candidate = f"refs/remotes/origin/{branch}"
        if _facade._run_git_ro(["rev-parse", "--verify", "--quiet", candidate], cwd=wt_path).returncode == 0:
            remote_ref = candidate
    if not remote_ref:
        return "no-remote"
    ahead = _facade._run_git_ro(["rev-list", "--count", f"{remote_ref}..HEAD"], cwd=wt_path)
    if ahead.returncode != 0 or not ahead.stdout.strip().isdigit():
        return "no-remote"
    count = int(ahead.stdout.strip())
    return "pushed" if count == 0 else f"ahead:{count}"


def worktree_age_days(wt_path: Path, now_ts: float) -> Optional[float]:
    stamps: list[float] = []
    ct = _facade._run_git_ro(["log", "-1", "--format=%ct"], cwd=wt_path)
    if ct.returncode == 0 and ct.stdout.strip().isdigit():
        stamps.append(float(ct.stdout.strip()))
    git_dir = _facade._run_git_ro(["rev-parse", "--absolute-git-dir"], cwd=wt_path)
    if git_dir.returncode == 0 and git_dir.stdout.strip():
        try:
            stamps.append((Path(git_dir.stdout.strip()) / "index").stat().st_mtime)
        except OSError:
            pass
    if not stamps:
        try:
            stamps.append(wt_path.stat().st_mtime)
        except OSError:
            return None
    return round(max(0.0, now_ts - max(stamps)) / 86400.0, 1)


_PR_STATE_RANK = {"OPEN": 0, "MERGED": 1, "CLOSED": 2}
_PR_LIST_LIMIT = 200
_BRANCH_PR_LIMIT = 100


def _gh_pr_list(full_repo: str, *, head: Optional[str] = None, limit: int = _PR_LIST_LIMIT,
                complete: bool = False) -> tuple[Any, Optional[str]]:
    """``gh pr list`` JSON for ``full_repo`` (routed to its GitHub Enterprise host; with ``head`` only that head
    branch's pull requests), or the error message. ``complete`` refuses a listing that reached ``limit``: it may be
    truncated."""
    entry = get_repo(full_repo) or {"repo": full_repo}
    if is_local_only_repo(entry):
        return None, "local-only repository: no pull requests to look up"
    if not is_github(entry):
        return _forge_change_list(entry)
    try:
        host = repo_host(entry)
        proc = _facade._run_gh(
            ["pr", "list", "--repo", gh_repo_arg(full_repo, host), "--state", "all",
             *([f"--head={head}"] if head else []),
             "--json", "number,state,isDraft,headRefName,headRefOid,isCrossRepository,url", "--limit", str(limit)],
            **gh_call_kwargs(host, timeout=30),
        )
    except ValueError as exc:
        return None, str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"gh pr list failed: {exc}"
    if proc.returncode != 0:
        return None, f"gh pr list failed: {(proc.stderr or proc.stdout or '').strip()[:200]}"
    try:
        items = json.loads(proc.stdout or "[]")
    except ValueError:
        return None, "gh pr list returned invalid JSON"
    if complete and (not isinstance(items, list) or len(items) >= limit):
        return None, f"gh pr list reached its {limit}-pull-request limit; refusing a partial list"
    return items, None


def _forge_change_list(entry: dict[str, Any]) -> tuple[Any, Optional[str]]:
    """Every Change of a non-GitHub forge (`ForgeAdapter.list_changes`, all states) in ``gh pr list`` shape."""
    try:
        changes = repo_forge(entry).list_changes(repo_identity(entry))
    except FORGE_ERRORS as exc:
        return None, f"change listing failed: {exc}"
    return [{"number": c.change_id, "state": c.state.upper(), "isDraft": c.draft, "headRefName": c.head_branch,
             "headRefOid": c.head_sha, "isCrossRepository": c.is_cross_repository, "url": c.url}
            for c in changes], None


def list_prs_by_branch(full_repo: Optional[str]) -> tuple[dict[str, dict[str, Any]], Optional[str]]:
    if not full_repo:
        return {}, "no GitHub repository known"
    items, error = _gh_pr_list(full_repo)
    if error is not None:
        return {}, error
    by_branch: dict[str, dict[str, Any]] = {}
    for pr in items if isinstance(items, list) else []:
        if not isinstance(pr, dict) or not pr.get("headRefName"):
            continue
        head = str(pr["headRefName"])
        state = str(pr.get("state") or "").upper()
        best = by_branch.get(head)
        key = (_PR_STATE_RANK.get(state, 3), -int(pr.get("number") or 0))
        if best is None or key < (_PR_STATE_RANK.get(str(best.get("state") or "").upper(), 3), -int(best.get("number") or 0)):
            by_branch[head] = pr
    return by_branch, None


def finished_change_heads(full_repo: Optional[str], branches: Optional[Iterable[str]] = None,
                          ) -> tuple[dict[str, set[str]], Optional[str]]:
    """``{head branch: {lower-case full head SHA of each MERGED / CLOSED Change}}`` from the forge listing (on
    GitHub one ``--head`` query per ``branches`` entry, else one repository-wide query); a Change without an
    authoritative full ``headRefOid`` or from a fork (``isCrossRepository`` not ``False``) contributes nothing, and
    a branch with any ``OPEN`` Change is never finished. Fail closed: any lookup error, or a GitHub listing that
    reached its limit (possibly truncated), yields ``({}, error)``, never a partial answer."""
    if not full_repo:
        return {}, "no GitHub repository known"
    wanted = None if branches is None else set(branches)
    # shortcut: a non-GitHub forge re-lists every Change per branch; filter by source branch if sweeps grow large.
    queries: list[tuple[Optional[str], int]] = \
        [(None, _PR_LIST_LIMIT)] if wanted is None else [(b, _BRANCH_PR_LIMIT) for b in sorted(wanted)]
    prs: list[dict[str, Any]] = []
    for head, limit in queries:
        items, error = _gh_pr_list(full_repo, head=head, limit=limit, complete=True)
        if error is not None:
            return {}, error
        prs += [pr for pr in (items if isinstance(items, list) else []) if isinstance(pr, dict)
                and (wanted is None or pr.get("headRefName") in wanted)]
    live = {pr.get("headRefName") for pr in prs if str(pr.get("state") or "").upper() not in ("MERGED", "CLOSED")}
    heads: dict[str, set[str]] = {}
    for pr in prs:
        branch, oid = pr.get("headRefName"), full_sha_or_none(pr.get("headRefOid"))
        finished = str(pr.get("state") or "").upper() in ("MERGED", "CLOSED") and pr.get("isCrossRepository") is False
        if finished and isinstance(branch, str) and branch and branch not in live and oid:
            heads.setdefault(branch, set()).add(oid.lower())
    return heads, None


def resolve_base_ref(main_path: Path, default_branch: str, base_ref: Optional[str]) -> Optional[str]:
    if base_ref:
        ref = validate_git_ref(base_ref, "base_ref")
        probe = _facade._run_git_ro(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=main_path)
        if probe.returncode == 0:
            return ref
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {main_path}")
    for candidate in (f"origin/{default_branch}", default_branch):
        probe = _facade._run_git_ro(["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"], cwd=main_path)
        if probe.returncode == 0:
            return candidate
    return None
