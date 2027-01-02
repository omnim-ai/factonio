"""Local Forge Adapter: Changes are branches of a local checkout and land on ``default_branch`` with plain ``git``.

There is no remote: every URL is ``None``, there are no doctor checks, and every git call goes through
`git_cli`. ``land_change`` lands only the exact verified ``expected_head_sha`` from a clean checkout on any branch: it builds
the landing commit in a throwaway detached worktree, verifies its tree against ``git merge-tree``, publishes it with
an atomic compare-and-swap of the base branch (so a concurrent writer makes it refuse instead of being overwritten),
and only then moves the caller's checkout onto the landed base branch. A failure never touches the base branch.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Optional

from ...foundation.git_cli import dirty_status_entries, parse_worktrees_z, run_git, run_git_ro
from .common import outgoing
from ...foundation.ports import (
    ChangeBase,
    ChangeId,
    ChangeMerge,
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
from ...foundation.validators import (
    SLUG_RE,
    is_local_repo_name,
    validate_branch_field,
    validate_change_id,
    validate_full_sha,
    validate_repo_path,
)
from ...foundation.vocabulary import MERGE_METHODS
from .common import land_refusal, require_ok, shell_command, validated_close, validated_land

# A local checkout can also land a pure fast-forward (`git merge --ff-only`); remote forges cannot.
LOCAL_MERGE_METHODS: tuple[str, ...] = (*MERGE_METHODS, "fast-forward")


# Repository-location variables an inherited environment (e.g. a Git hook) may export. Every git command here
# targets its explicit ``cwd`` instead, so the throwaway landing worktree never writes the caller's index or files.
_GIT_LOCATION_VARS = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                                "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX"})


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}


def _ro(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return run_git_ro(args, cwd=cwd, capture_errors=True, env=_env())


def _cwd(checkout: Optional[Path]) -> Path:
    if checkout is None:
        raise ValueError("the local forge needs the repository checkout path")
    path = Path(checkout).resolve()
    probe = _ro(["rev-parse", "--is-inside-work-tree"], path)
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        raise ValueError(f"{path} is not a git checkout")
    return path


def _rev(cwd: Path, ref: str, kind: str = "commit") -> Optional[str]:
    """The object ``ref`` peels to; ``None`` only when it does not exist (``--verify --quiet`` exits 1). Any other
    failure (spawn error, timeout, fatal git error) raises `ForgeError`: a failed probe never proves absence."""
    proc = _ro(["rev-parse", "--verify", "--quiet", f"{ref}^{{{kind}}}"], cwd)
    if proc.returncode == 1 and not proc.stdout.strip():
        return None
    oid = require_ok(proc, "git rev-parse").strip().lower()
    if not oid:
        raise ForgeError(f"git rev-parse printed no object for {ref!r}")
    return oid


def _branch_sha(cwd: Path, branch: str) -> str:
    sha = _rev(cwd, f"refs/heads/{branch}")
    if sha is None:
        raise ForgeError(f"branch {branch!r} does not exist")
    return sha


def _head_branch(cwd: Path) -> Optional[str]:
    """The checked-out branch with exactly ``refs/heads/`` removed (``--short`` can keep ``heads/`` to disambiguate
    a same-named tag); ``None`` on a detached HEAD (exit 1); `ForgeError` when the probe itself fails."""
    proc = _ro(["symbolic-ref", "--quiet", "HEAD"], cwd)
    if proc.returncode == 1:
        return None
    ref = require_ok(proc, "git symbolic-ref").strip()
    return ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") and ref != "refs/heads/" else None


def _current_branch(cwd: Path) -> str:
    branch = _head_branch(cwd)
    if branch is None:
        raise ForgeError("the checkout is not on a branch (detached HEAD)")
    return branch


def _is_ancestor(cwd: Path, ancestor: str, descendant: str) -> bool:
    return _ro(["merge-base", "--is-ancestor", ancestor, descendant], cwd).returncode == 0


def _merge_tree(cwd: Path, base: str, head: str) -> Optional[str]:
    """The conflict-free merge tree of ``base`` and ``head``; ``None`` on conflicts (``ForgeError`` on git errors)."""
    proc = _ro(["merge-tree", "--write-tree", base, head], cwd)
    if proc.returncode == 1:
        return None
    lines = require_ok(proc, "git merge-tree").splitlines()
    return lines[0].strip().lower() if lines else None


def _git(cwd: Path, args: list[str], what: str) -> str:
    return require_ok(run_git(args, cwd=cwd, timeout=120, env=_env()), what)


def _worktrees_on(cwd: Path, branch: str) -> list[Path]:
    """The (resolved) worktrees that have ``branch`` checked out."""
    proc = _ro(["worktree", "list", "--porcelain", "-z"], cwd)
    return [Path(path).resolve() for path, ref in parse_worktrees_z(require_ok(proc, "git worktree list"))
            if ref == f"refs/heads/{branch}"]


def _toplevel(cwd: Path) -> Path:
    proc = _ro(["rev-parse", "--show-toplevel"], cwd)
    return Path(require_ok(proc, "git rev-parse --show-toplevel").strip()).resolve()


def _sync_checkout(cwd: Path, base: str, base_sha: str, landed: str) -> Optional[str]:
    """Move the caller's checkout onto the already-published ``landed`` tip of ``base``: a checkout still on ``base``
    advances its index and files (``read-tree -m -u`` keeps, or refuses to clobber, local edits); any other checkout
    switches to ``base``. Returns why the checkout could not follow, else ``None``; a ``base`` advanced by another
    writer during the sync is reported, since the index and files then reflect ``landed`` instead of its tip. An
    unknown checkout branch never takes the switch path (a checkout still on ``base`` would keep a reverting index)."""
    try:
        on_base = _head_branch(cwd) == base
    except ForgeError as exc:
        return f"could not determine checkout branch: {exc}"
    try:
        if not on_base:
            _git(cwd, ["switch", "--quiet", base], "git switch")
            return None
        _git(cwd, ["read-tree", "-m", "-u", base_sha, landed], "git read-tree")
    except (ForgeError, OSError, subprocess.SubprocessError) as exc:
        return f"the checkout was not moved onto {base!r}: {exc}"
    try:
        tip = _rev(cwd, "HEAD")
    except ForgeError as exc:
        return f"the checkout was moved onto {landed}, but its HEAD could not be read back: {exc}"
    if tip != landed:
        return (f"the checkout was not moved onto {base!r}: {base!r} moved on to {tip} during the sync, so the index "
                f"and files reflect {landed} instead")
    return None


def _publish(cwd: Path, branch: str, base: str, base_sha: str, landed: str) -> Optional[str]:
    """Compare-and-swap ``base`` from ``base_sha`` to ``landed``; why nothing was published, else ``None``. A failed
    ``update-ref`` (a timeout can follow the ref update) is read back, never taken as proof of non-publication."""
    cas = run_git(["update-ref", "-m", f"factonio: land {branch}", f"refs/heads/{base}", landed, base_sha],
                  cwd=cwd, capture_errors=True, env=_env())
    if cas.returncode == 0:
        return None
    try:
        tip = _rev(cwd, f"refs/heads/{base}")
    except ForgeError as exc:
        return (f"git update-ref failed and {base!r} could not be read back, so whether {landed} was published is "
                f"unknown: {cas.stderr.strip()}; {exc}")
    if tip == landed:
        return None
    if tip == base_sha:
        return f"git update-ref failed and {base!r} stayed at {base_sha}, so nothing was published: {cas.stderr.strip()}"
    return (f"{base!r} moved from {base_sha} during the landing (now {tip}), so the new tip was kept and {landed} is "
            f"not its tip: {cas.stderr.strip()}")


def _z(proc: subprocess.CompletedProcess, what: str) -> list[str]:
    return [p for p in require_ok(proc, what).split("\0") if p]


def _occupied(root: Path, rel: str) -> bool:
    """Whether an untracked or ignored entry already sits at ``rel``: any non-directory (or symlink), or a directory
    holding untracked or ignored files (``ls-files --others`` without ``--exclude-standard`` lists both)."""
    target = root / rel
    if not os.path.lexists(target):
        return False
    if target.is_symlink() or not target.is_dir():
        return True
    return bool(_z(_ro(["ls-files", "--others", "-z", "--", f":(literal){rel}"], root), "git ls-files"))


def _blocking_parent(root: Path, rel: str, tracked: set[str]) -> Optional[str]:
    """The first untracked non-directory (or symlink) where ``rel`` needs a parent directory, else ``None``."""
    parts = rel.split("/")[:-1]
    for depth in range(1, len(parts) + 1):
        parent = "/".join(parts[:depth])
        path = root / parent
        if parent not in tracked and os.path.lexists(path) and (path.is_symlink() or not path.is_dir()):
            return parent
    return None


def _collision(cwd: Path, landed: str) -> Optional[str]:
    """The first untracked or ignored checkout path that moving the checkout from its ``HEAD`` to ``landed`` would
    overwrite (``git status`` hides ignored files, and both ``read-tree -m -u`` and ``switch`` clobber them), else
    ``None``. Non-colliding ignored files are fine."""
    root = _toplevel(cwd)
    tracked = set(_z(_ro(["ls-tree", "-r", "-z", "--full-tree", "--name-only", "HEAD"], root), "git ls-tree"))
    incoming = _z(_ro(["diff-tree", "-r", "-z", "--name-only", "--no-renames", "--diff-filter=ACMRT", "HEAD", landed],
                      root), "git diff-tree")
    for rel in incoming:
        hit = _blocking_parent(root, rel, tracked)
        if hit is None and rel not in tracked and _occupied(root, rel):
            hit = rel
        if hit is not None:
            return hit
    return None


def _delete_branch(cwd: Path, branch: str, sha: str) -> None:
    """Delete ``branch`` only while it still points at ``sha`` (atomic compare-and-delete) and no worktree has it
    checked out, so commits added after the verification are never dropped."""
    if _worktrees_on(cwd, branch):
        raise ForgeError(f"branch {branch!r} is checked out in a worktree")
    _git(cwd, ["update-ref", "-d", f"refs/heads/{branch}", sha], "git update-ref -d")


def _requested_deletion_problem(cwd: Path, req: LandReq, branch: str, sha: str) -> Optional[str]:
    """`_delete_branch` when ``req.delete_branch`` asks for it; why it failed, else ``None``."""
    if not req.delete_branch:
        return None
    try:
        _delete_branch(cwd, branch, sha)
    except (ForgeError, OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return None


def _leave_source_branch(cwd: Path, req: LandReq, branch: str, base: str, base_sha: str) -> Optional[str]:
    """On a replayed landing that deletes ``branch``, move a checkout still on it onto ``base`` (collision-checked
    first, as `_sync_checkout` overwrites untracked and ignored files) so the deletion can proceed; why it could
    not, else ``None``. Any other checkout is left alone: the replay publishes nothing."""
    if not req.delete_branch:
        return None
    try:
        if _head_branch(cwd) != branch:
            return None
        clash = _collision(cwd, base_sha)
    except (ForgeError, OSError, subprocess.SubprocessError) as exc:
        return f"the checkout was not moved onto {base!r}: {exc}"
    if clash is not None:
        return f"the checkout was not moved onto {base!r}: untracked or ignored path {clash!r} is in the way"
    return _sync_checkout(cwd, base, base_sha, base_sha)


def _holds_landed_copy(cwd: Path, method: str, sha: str, base_sha: str, tree: str) -> bool:
    """Whether ``base_sha`` already holds every change of ``sha`` that a squash or cherry-pick landing would copy
    (e.g. an earlier landing interrupted before its branch was deleted): the merge adds nothing although ``sha``
    differs from its fork point. A branch without changes of its own, a fast-forward and a merge commit (which
    records ancestry) are never a landed copy."""
    if method not in ("squash", "rebase") or tree != _rev(cwd, base_sha, "tree"):
        return False
    if method == "rebase" and _is_ancestor(cwd, base_sha, sha):
        return False
    fork = require_ok(_ro(["merge-base", base_sha, sha], cwd), "git merge-base").strip()
    return _rev(cwd, fork, "tree") != _rev(cwd, sha, "tree")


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
        if req.source_repo not in (None, req.repo):
            raise ValueError("the local forge has no cross-repository Changes")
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

    def _land_precheck(self, cwd: Path, req: LandReq, branch: str, base: str, sha: str) -> tuple[str, str]:
        """``(base_sha, expected_tree)`` once the checkout is clean on a branch, ``base`` is checked out in no other
        worktree, ``branch`` is exactly ``sha`` and lands on ``base`` without conflicts by ``req.method``; otherwise
        `ForgeError` (nothing written)."""
        if branch == base:
            raise ForgeError(f"cannot land {branch!r} onto itself")
        _current_branch(cwd)
        status = require_ok(_ro(["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd), "git status")
        if dirty_status_entries(status):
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
        if set(_worktrees_on(cwd, base)) - {_toplevel(cwd)}:
            raise ForgeError(f"{base!r} is checked out in another worktree")
        return base_sha, tree

    def _apply(self, cwd: Path, req: LandReq, branch: str, sha: str, base_sha: str) -> None:
        if req.method == "fast-forward" or (req.method == "rebase" and _is_ancestor(cwd, base_sha, sha)):
            _git(cwd, ["merge", "--ff-only", sha], "git merge --ff-only")
        elif req.method == "rebase":
            _git(cwd, ["cherry-pick", f"{base_sha}..{sha}"], "git cherry-pick")
        elif req.method == "squash":
            _git(cwd, ["merge", "--squash", sha], "git merge --squash")
            _git(cwd, ["commit", "-m", outgoing(req.commit_title or f"{branch} (squashed)")], "git commit")
        else:
            _git(cwd, ["merge", "--no-ff", "-m", outgoing(req.commit_title or f"Merge branch '{branch}'"), sha], "git merge")

    def _build_landing(self, cwd: Path, req: LandReq, branch: str, sha: str, base_sha: str, tree: str) -> str:
        """Create the landing commit in a throwaway detached worktree at ``base_sha`` and return its exact OID; no
        branch, the caller's index or its files are touched, and the worktree is always removed."""
        tmp = Path(tempfile.mkdtemp(prefix="factonio-land-"))
        work = tmp / "worktree"
        try:
            _git(cwd, ["worktree", "add", "--quiet", "--detach", str(work), base_sha], "git worktree add")
            self._apply(work, req, branch, sha, base_sha)
            landed = _rev(work, "HEAD")
            if landed is None or _rev(work, "HEAD", "tree") != tree:
                raise ForgeError(f"the landing commit does not match the verified merge of {sha}")
            return landed
        finally:
            run_git(["worktree", "remove", "--force", str(work)], cwd=cwd, capture_errors=True, env=_env())
            shutil.rmtree(tmp, ignore_errors=True)

    def _land(self, req: LandReq, cwd: Path, branch: str, base: str, sha: str) -> LandResult:
        base_sha, tree = self._land_precheck(cwd, req, branch, base, sha)
        if _holds_landed_copy(cwd, req.method, sha, base_sha, tree):  # nothing to publish: only the release remains
            problems = [_leave_source_branch(cwd, req, branch, base, base_sha),
                        _requested_deletion_problem(cwd, req, branch, sha)]
            found = "; ".join(p for p in problems if p)
            return LandResult(ok=True, change_id=branch, method=req.method, merged=True, landed_sha=base_sha,
                              error=f"landed, but {found}" if found else None)
        try:
            landed = self._build_landing(cwd, req, branch, sha, base_sha, tree)
        except (ForgeError, OSError, subprocess.SubprocessError) as exc:
            return land_refusal(req, branch, f"{exc}; {base!r} and the checkout were left untouched")
        clash = _collision(cwd, landed)
        if clash is not None:
            return land_refusal(req, branch, f"landing would overwrite the untracked or ignored path {clash!r} in the "
                                             f"checkout; {base!r} and the checkout were left untouched")
        if req.before_update:
            if _branch_sha(cwd, branch) != sha:
                raise ForgeError("The source branch moved while preparing the landing.")
            req.before_update(base_sha, landed)
        refused = _publish(cwd, branch, base, base_sha, landed)
        if refused:
            return land_refusal(req, branch, refused)
        problems = [_sync_checkout(cwd, base, base_sha, landed), _requested_deletion_problem(cwd, req, branch, sha)]
        found = "; ".join(p for p in problems if p)
        return LandResult(ok=True, change_id=branch, method=req.method, merged=True, landed_sha=landed,
                          error=f"landed, but {found}" if found else None)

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

    def source_branch_exists(
        self, repo: RepoIdentity, change_id: ChangeId, *, checkout: Optional[Path] = None,
    ) -> Optional[bool]:
        branch = validate_change_id(change_id, forge=self.id)
        return _rev(_cwd(checkout), f"refs/heads/{branch}") is not None

    def source_branch_protected(self, repo: RepoIdentity, change_id: ChangeId) -> Optional[bool]:
        return None  # Git has no branch protection to ask about

    def list_open_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, base_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        cwd = _cwd(checkout)
        base = validate_branch_field(base_branch if base_branch is not None else _current_branch(cwd), "base_branch")
        proc = _ro(["for-each-ref", f"--no-merged=refs/heads/{base}", "--format=%(refname:lstrip=2)%00%(objectname)",
                    "refs/heads"], cwd)
        rows = [line.split("\0") for line in require_ok(proc, "git for-each-ref").splitlines() if "\0" in line]
        return tuple(ChangeSummary(change_id=name, head_branch=name, base_branch=base, head_sha=oid.lower())
                     for name, oid in rows if name != base)

    def list_changes(
        self, repo: RepoIdentity, *, checkout: Optional[Path] = None, head_branch: Optional[str] = None,
    ) -> tuple[ChangeSummary, ...]:
        """Local branches keep no merged / closed history: only the open ones, all same-repository."""
        return tuple(replace(c, is_cross_repository=False) for c in self.list_open_changes(repo, checkout=checkout)
                     if head_branch in (None, c.head_branch))

    def inspect_merge(self, repo: RepoIdentity, change_id: ChangeId, *, timeout: Optional[float] = None) -> ChangeMerge:
        raise ForgeError("a local branch has no forge merge record")

    def inspect_change_base(self, repo: RepoIdentity, change_id: ChangeId) -> ChangeBase:
        raise ForgeError("a local branch has no forge diff")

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
