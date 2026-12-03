"""Local Forge Adapter: Changes are branches of a local checkout and land on ``default_branch`` with plain ``git``.

There is no remote: every URL is ``None``, there are no doctor checks, and every git call goes through
`git_cli`. ``land_change`` lands only the exact verified ``expected_head_sha`` from a clean checkout on any branch
(switching to the base branch first), verifies the landed tree against ``git merge-tree``, and on any failure rolls the
base branch back and restores the original checkout.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from ...git_cli import is_git_repo, run_git, run_git_ro
from ...ports import (
    ChangeId,
    ChangeState,
    ChangeSummary,
    CloseChangeReq,
    CloseChangeResult,
    CreateChangeReq,
    DoctorCheck,
    ForgeCardSnippets,
    ForgeError,
    IssueSummary,
    LandReq,
    LandResult,
    RepoIdentity,
    RepoMetadata,
)
from ...validators import (
    SLUG_RE,
    is_local_repo_name,
    validate_branch_field,
    validate_change_id,
    validate_full_sha,
    validate_repo_path,
)
from ...vocabulary import MERGE_METHODS
from .common import land_refusal, require_ok, shell_command, validated_close, validated_land

# A local checkout can also land a pure fast-forward (`git merge --ff-only`); remote forges cannot.
LOCAL_MERGE_METHODS: tuple[str, ...] = (*MERGE_METHODS, "fast-forward")


def _cwd(checkout: Optional[Path]) -> Path:
    if checkout is None:
        raise ValueError("the local forge needs the repository checkout path")
    path = Path(checkout).resolve()
    if not is_git_repo(path):
        raise ValueError(f"{path} is not a git checkout")
    return path


def _rev(cwd: Path, ref: str, kind: str = "commit") -> Optional[str]:
    proc = run_git_ro(["rev-parse", "--verify", "--quiet", f"{ref}^{{{kind}}}"], cwd=cwd, capture_errors=True)
    return proc.stdout.strip().lower() if proc.returncode == 0 and proc.stdout.strip() else None


def _branch_sha(cwd: Path, branch: str) -> str:
    sha = _rev(cwd, f"refs/heads/{branch}")
    if sha is None:
        raise ForgeError(f"branch {branch!r} does not exist")
    return sha


def _head_branch(cwd: Path) -> Optional[str]:
    """The checked-out branch with exactly ``refs/heads/`` removed (``--short`` can keep ``heads/`` to disambiguate
    a same-named tag); ``None`` on a detached HEAD."""
    proc = run_git_ro(["symbolic-ref", "--quiet", "HEAD"], cwd=cwd, capture_errors=True)
    ref = proc.stdout.strip() if proc.returncode == 0 else ""
    return ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") and ref != "refs/heads/" else None


def _current_branch(cwd: Path) -> str:
    branch = _head_branch(cwd)
    if branch is None:
        raise ForgeError("the checkout is not on a branch (detached HEAD)")
    return branch


def _is_ancestor(cwd: Path, ancestor: str, descendant: str) -> bool:
    return run_git_ro(["merge-base", "--is-ancestor", ancestor, descendant], cwd=cwd, capture_errors=True).returncode == 0


def _merge_tree(cwd: Path, base: str, head: str) -> Optional[str]:
    """The conflict-free merge tree of ``base`` and ``head``; ``None`` on conflicts (``ForgeError`` on git errors)."""
    proc = run_git_ro(["merge-tree", "--write-tree", base, head], cwd=cwd, capture_errors=True)
    if proc.returncode == 1:
        return None
    lines = require_ok(proc, "git merge-tree").splitlines()
    return lines[0].strip().lower() if lines else None


def _git(cwd: Path, args: list[str], what: str) -> str:
    return require_ok(run_git(args, cwd=cwd, timeout=120), what)


def _is_clean(cwd: Path) -> bool:
    proc = run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=no"], cwd=cwd, capture_errors=True)
    return proc.returncode == 0 and not proc.stdout


def _rollback(cwd: Path, base: str, base_sha: str, start: str, ours: Optional[str] = None) -> str:
    """Undo a failed landing: reset ``base`` (only while it is checked out, never another branch, and only while its
    tip is ``base_sha`` or ``ours``, the commit this landing made) and switch back to ``start``; returns what was
    restored, or the manual recovery needed when the readback disagrees or ``base`` moved under us."""
    for args in (["cherry-pick", "--abort"], ["merge", "--abort"]):
        run_git(args, cwd=cwd, capture_errors=True)
    tip = _rev(cwd, f"refs/heads/{base}")
    if tip is None or tip not in (base_sha, ours):
        return (f"ROLLBACK INCOMPLETE: {base!r} moved from {base_sha} to {tip}, a commit this landing did not make, "
                f"so it was left untouched; reconcile it and check out {start!r} by hand")
    if _head_branch(cwd) == base:
        run_git(["reset", "--hard", base_sha], cwd=cwd, capture_errors=True)
    if start != base and _head_branch(cwd) == base and _is_clean(cwd):
        run_git(["switch", "--quiet", start], cwd=cwd, capture_errors=True)
    if _rev(cwd, f"refs/heads/{base}") == base_sha and _head_branch(cwd) == start and _is_clean(cwd):
        return f"{base!r} was reset to {base_sha}"
    return (f"ROLLBACK INCOMPLETE: restore {base!r} to {base_sha} and check out {start!r} by hand "
            "(`git status` shows the leftover state)")


def _delete_branch(cwd: Path, branch: str, sha: str) -> None:
    """Delete ``branch`` only while it still points at ``sha`` (atomic compare-and-delete) and no worktree has it
    checked out, so commits added after the verification are never dropped."""
    proc = run_git_ro(["worktree", "list", "--porcelain", "-z"], cwd=cwd, capture_errors=True)
    if f"branch refs/heads/{branch}" in require_ok(proc, "git worktree list").split("\0"):
        raise ForgeError(f"branch {branch!r} is checked out in a worktree")
    _git(cwd, ["update-ref", "-d", f"refs/heads/{branch}", sha], "git update-ref -d")


class LocalForgeAdapter:
    id = "local"
    default_host: Optional[str] = None
    workflow_globs: tuple[str, ...] = ()

    # --- identity & URLs -----------------------------------------------------------------------------------
    def parse_spec(self, spec: str, *, host: Optional[str] = None) -> RepoIdentity:
        if host is not None:
            raise ValueError("the local forge has no host")
        if not is_local_repo_name(spec):
            raise ValueError(f"local repositories are named 'local/<name>'; got {spec!r}")
        path = validate_repo_path(f"local/{spec.split('/', 1)[1]}", max_segments=2)
        slug = SLUG_RE.sub("-", path.replace("/", "-").lower()).strip("-")[:64]
        return RepoIdentity(forge=self.id, host=None, path=path, slug=slug, local_only=True)

    def repo_url(self, repo: RepoIdentity) -> Optional[str]:
        return None

    def change_url(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        return None

    def issue_url(self, repo: RepoIdentity, number: int) -> Optional[str]:
        return None

    def parse_origin_url(self, url: str) -> Optional[RepoIdentity]:
        return None

    # --- repository ----------------------------------------------------------------------------------------
    def inspect_repo(self, repo: RepoIdentity, *, checkout: Optional[Path] = None) -> RepoMetadata:
        return RepoMetadata(default_branch=_current_branch(_cwd(checkout)), visibility="local",
                            has_required_checks=False)

    def clone_repo(self, repo: RepoIdentity, dest: Path) -> None:
        raise ForgeError(f"{repo.path} is a local repository with no remote to clone")

    # --- changes -------------------------------------------------------------------------------------------
    def inspect_change(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
        base_branch: Optional[str] = None,
    ) -> ChangeState:
        cwd = _cwd(checkout)
        branch = str(validate_change_id(change_id, forge=self.id))
        base = validate_branch_field(base_branch if base_branch is not None else _current_branch(cwd), "base_branch")
        head, base_sha = _branch_sha(cwd, branch), _branch_sha(cwd, base)
        merged = _is_ancestor(cwd, head, base_sha)
        mergeable = None if merged else _merge_tree(cwd, base_sha, head) is not None
        return ChangeState(forge=self.id, change_id=branch, state="merged" if merged else "open", head_sha=head,
                           head_branch=branch, base_branch=base, mergeable=mergeable)

    def create_change(self, req: CreateChangeReq) -> ChangeSummary:
        """A local Change already exists as its branch: confirm it is exactly ``head_sha`` and describe it."""
        cwd = _cwd(req.checkout)
        branch = str(validate_change_id(req.head_branch, forge=self.id, field="head_branch"))
        base = validate_branch_field(req.base_branch, "base_branch")
        sha = validate_full_sha(req.head_sha, "head_sha")
        _branch_sha(cwd, base)
        head = _branch_sha(cwd, branch)
        if head != sha:
            raise ForgeError(f"HEAD drift: branch {branch!r} is at {head}, not {sha}")
        return ChangeSummary(change_id=branch, head_branch=branch, base_branch=base, head_sha=head, title=req.title,
                             draft=req.draft)

    def land_change(self, req: LandReq) -> LandResult:
        try:
            branch, sha = validated_land(req, self.id, methods=LOCAL_MERGE_METHODS)
            if req.base_branch is None:
                raise ValueError("base_branch is required to land a local change")
            base = validate_branch_field(req.base_branch, "base_branch")
            return self._land(req, _cwd(req.checkout), str(branch), base, sha)
        except (ValueError, ForgeError) as exc:
            return land_refusal(req, req.change_id, str(exc))

    def _land_precheck(self, cwd: Path, req: LandReq, branch: str, base: str, sha: str) -> tuple[str, str, str]:
        """``(start_branch, base_sha, expected_tree)`` once the checkout is clean on a branch, ``branch`` is exactly
        ``sha`` and lands on ``base`` without conflicts by ``req.method``; otherwise `ForgeError` (nothing written)."""
        if branch == base:
            raise ForgeError(f"cannot land {branch!r} onto itself")
        start = _current_branch(cwd)
        status = require_ok(run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=no"], cwd=cwd,
                                       capture_errors=True), "git status")
        if status:
            raise ForgeError("the checkout has uncommitted changes")
        head, base_sha = _branch_sha(cwd, branch), _branch_sha(cwd, base)
        if head != sha:
            raise ForgeError(f"HEAD drift: branch {branch!r} is at {head}, not {sha}")
        if _is_ancestor(cwd, sha, base_sha):
            raise ForgeError(f"{branch!r} is already merged into {base!r}")
        if req.method == "fast-forward" and not _is_ancestor(cwd, base_sha, sha):
            raise ForgeError(f"{branch!r} is not a fast-forward of {base!r}")
        tree = _merge_tree(cwd, base_sha, sha)
        if tree is None:
            raise ForgeError(f"{branch!r} does not merge cleanly into {base!r}")
        return start, base_sha, tree

    def _apply(self, cwd: Path, req: LandReq, branch: str, sha: str, base_sha: str) -> None:
        if req.method == "fast-forward" or (req.method == "rebase" and _is_ancestor(cwd, base_sha, sha)):
            _git(cwd, ["merge", "--ff-only", sha], "git merge --ff-only")
        elif req.method == "rebase":
            _git(cwd, ["cherry-pick", f"{base_sha}..{sha}"], "git cherry-pick")
        elif req.method == "squash":
            _git(cwd, ["merge", "--squash", sha], "git merge --squash")
            _git(cwd, ["commit", "-m", req.commit_title or f"{branch} (squashed)"], "git commit")
        else:
            _git(cwd, ["merge", "--no-ff", "-m", req.commit_title or f"Merge branch '{branch}'", sha], "git merge")

    def _land(self, req: LandReq, cwd: Path, branch: str, base: str, sha: str) -> LandResult:
        start, base_sha, tree = self._land_precheck(cwd, req, branch, base, sha)
        ours: Optional[str] = None
        try:
            if start != base:
                _git(cwd, ["switch", "--quiet", base], "git switch")
            if _rev(cwd, "HEAD") != base_sha:
                raise ForgeError(f"{base!r} moved from {base_sha} after the precheck")
            self._apply(cwd, req, branch, sha, base_sha)
            ours = _rev(cwd, f"refs/heads/{base}")
            if _rev(cwd, "HEAD", "tree") != tree or _current_branch(cwd) != base:
                raise ForgeError(f"landed tree on {base!r} does not match the verified merge of {sha}")
        except (ForgeError, OSError, subprocess.SubprocessError) as exc:
            return land_refusal(req, branch, f"{exc}; {_rollback(cwd, base, base_sha, start, ours)}")
        landed = _rev(cwd, "HEAD")
        error = None
        if req.delete_branch:
            try:
                _delete_branch(cwd, branch, sha)
            except ForgeError as exc:
                error = f"landed, but {exc}"
        return LandResult(ok=True, change_id=branch, method=req.method, merged=True, landed_sha=landed, error=error)

    def close_change(self, req: CloseChangeReq) -> CloseChangeResult:
        """A local Change closes by deleting its branch (``delete_branch`` must be set); a missing branch is
        already closed."""
        try:
            branch, sha = validated_close(req, self.id)
            return self._close(_cwd(req.checkout), req, str(branch), sha)
        except (ValueError, ForgeError) as exc:
            return CloseChangeResult(ok=False, change_id=req.change_id, closed=False, error=str(exc))

    def _close(self, cwd: Path, req: CloseChangeReq, branch: str, sha: Optional[str]) -> CloseChangeResult:
        head = _rev(cwd, f"refs/heads/{branch}")
        if head is None:
            return CloseChangeResult(ok=True, change_id=branch, closed=False, already_closed=True)
        if sha is not None and head != sha:
            raise ForgeError(f"HEAD drift: branch {branch!r} is at {head}, not {sha}")
        if not req.delete_branch:
            raise ForgeError("a local change closes by deleting its branch; pass delete_branch=True")
        _delete_branch(cwd, branch, head)
        return CloseChangeResult(ok=True, change_id=branch, closed=True, head_sha=head)

    def retarget_change(self, repo: RepoIdentity, change_id: ChangeId, base_branch: str) -> None:
        """Local branches carry no target; only the inputs are validated."""
        validate_change_id(change_id, forge=self.id)
        validate_branch_field(base_branch, "base_branch")

    def list_open_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, base_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        cwd = _cwd(checkout)
        base = validate_branch_field(base_branch if base_branch is not None else _current_branch(cwd), "base_branch")
        proc = run_git_ro(["for-each-ref", f"--no-merged=refs/heads/{base}", "--format=%(refname:lstrip=2)%00%(objectname)",
                           "refs/heads"], cwd=cwd, capture_errors=True)
        rows = [line.split("\0") for line in require_ok(proc, "git for-each-ref").splitlines() if "\0" in line]
        return tuple(ChangeSummary(change_id=name, head_branch=name, base_branch=base, head_sha=oid.lower())
                     for name, oid in rows if name != base)

    def fetch_change_refspec(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[str]:
        return None

    def list_open_issues(self, repo: RepoIdentity, *, limit: int = 100) -> tuple[IssueSummary, ...]:
        return ()

    # --- operator surfaces ---------------------------------------------------------------------------------
    def card_snippets(
        self, repo: RepoIdentity, *, change_id: Optional[ChangeId] = None, branch: Optional[str] = None,
        base_branch: Optional[str] = None,
    ) -> ForgeCardSnippets:
        name = branch if branch is not None else change_id
        if name is None:
            return ForgeCardSnippets()
        clean = str(validate_change_id(name, forge=self.id, field="branch"))
        base = None if base_branch is None else validate_branch_field(base_branch, "base_branch")
        return ForgeCardSnippets(
            view_diff=shell_command("git", ["diff", f"{base}...{clean}"]) if base else "",
            checkout=shell_command("git", ["switch", clean]),
        )

    def doctor_checks(self) -> tuple[DoctorCheck, ...]:
        return ()
