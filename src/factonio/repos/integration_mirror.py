"""The local mirror of a fork's integration branch: which commit it should hold (read from the fork, else the upstream
default) and the one safe way to move ``refs/heads/<branch>`` there. It only ever reads remotes, and never resets, deletes
or switches a branch or worktree: a mirror it cannot fast-forward is left as it is and reported."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional

from ..foundation.git_cli import dirty_status_entries, held_ref_update, parse_worktrees_z, run_git
from ..foundation.validators import validate_branch_field, validate_git_ref_name
from ..foundation.vocabulary import contains_holdout_reference
from . import publish_rules as core
from .forge import FORGE_ERRORS, entry_checkout, repo_forge
from .git_ops import repo_host, verify_commit
from .integration_fork import resolve_integration_fork
from .repo_origin import forge_remote_path

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
LOOKUP_TIMEOUT_S = 30
_GIT_ERRORS = (OSError, subprocess.SubprocessError, ValueError)
_NO_HOOKS = ("-c", f"core.hooksPath={os.devnull}")
_FETCH = ("fetch", "--no-tags", "--no-prune", "--no-write-fetch-head", "--no-recurse-submodules", "--refmap=")
_REFLOG = "factonio: integration mirror"
_SETTLE_S = 0.5  # far longer than a `git switch` needs between writing the index and HEAD
_UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")
_IN_PROGRESS = ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START")


class IntegrationRefused(ValueError):
    """An integration branch request that changed nothing. ``kind`` is ``invalid`` (bad input), ``forbidden``,
    ``not_found``, ``conflict``, ``unavailable`` (a store) or ``forge`` (a remote that could not be read). The message never
    carries Git or forge output, which can hold credentials."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


class IntegrationHead(NamedTuple):
    """The commit the local mirror of ``branch`` must hold, already in the object store, and where it was read."""

    branch: str
    sha: str
    source: str  # "fork" | "upstream"


class MirrorResult(NamedTuple):
    synced: bool
    note: str


def validate_integration_branch(value: Any, cwd: Path) -> str:
    """``value`` when it is one exact, plain Git branch name (never trimmed, expanded or qualified)."""
    try:
        name = validate_branch_field(value, "integration_branch")
        if any(ch in name for ch in "`\"'") or not name.isprintable() or name.startswith("refs/") or len(name) > 200:
            raise ValueError("integration_branch must be a plain branch name of at most 200 characters")
        if contains_holdout_reference(name):
            raise ValueError("integration_branch must not reference an Information Barrier path")
        validate_git_ref_name(cwd, name, "integration_branch", run_git=run_git)
    except ValueError as exc:
        raise IntegrationRefused("invalid", str(exc)) from None
    return name


def _fork_default(entry: Mapping[str, Any]) -> str:
    """The fork's live default branch; its forge must still name it as the configured Repository."""
    try:
        fork = resolve_integration_fork(entry)
    except _GIT_ERRORS as exc:
        why = exc if isinstance(exc, ValueError) else "its Git remotes cannot be read"
        raise IntegrationRefused("conflict", f"the integration fork cannot be used: {why}") from None
    try:
        live = repo_forge(entry).inspect_repo(fork)
        default = validate_branch_field(live.default_branch, "fork default branch")
        actual = forge_remote_path(live.url, forge=fork.forge, host=repo_host(entry)) if live.url else None
    except FORGE_ERRORS:
        raise IntegrationRefused("forge", "the integration fork's default branch cannot be read from its forge") from None
    if actual not in (None, fork.path.lower()):
        raise IntegrationRefused("conflict", "the forge reports the integration fork under another name; the owner must "
                                             "register its current name")
    return default


def _live_head(cwd: Path, remote: str, branch: str) -> Optional[str]:
    """The commit of ``branch`` on ``remote`` now; ``None`` only when the remote positively has no such branch."""
    ref = f"refs/heads/{branch}"
    try:
        proc = _facade._run_git(["ls-remote", "--exit-code", "--", remote, ref], cwd=cwd, timeout=LOOKUP_TIMEOUT_S)
        state = core.lookup_state(proc.returncode, proc.stdout or "", ref)
    except _GIT_ERRORS:
        state = core.UNKNOWN
    if state == core.MISSING:
        return None
    if state != core.PRESENT:
        raise IntegrationRefused("forge", f"branch {branch!r} cannot be read on remote {remote!r}, so whether it exists is "
                                          "unknown")
    return next(sha for sha, name in (line.split("\t") for line in proc.stdout.splitlines()) if name == ref).lower()


def _fetch_commit(cwd: Path, remote: str, branch: str, sha: str) -> None:
    """Bring exactly ``sha`` into the object store. No ref, tag or ``FETCH_HEAD`` is written."""
    try:
        if verify_commit(cwd, sha) != sha:
            _facade._run_git([*_FETCH, "--", remote, f"refs/heads/{branch}"], cwd=cwd, timeout=120)
        found = verify_commit(cwd, sha)
    except _GIT_ERRORS:
        found = None
    if found != sha:
        raise IntegrationRefused("forge", f"the tip of branch {branch!r} on remote {remote!r} could not be fetched, or it "
                                          "moved meanwhile; try again")


def resolve_integration_head(entry: Mapping[str, Any], branch: Any) -> IntegrationHead:
    """Where the local mirror of ``branch`` belongs now: the fork's tip, or the upstream default's when the fork is
    confirmed not to have that branch. `IntegrationRefused` for a bad or default branch and for anything that cannot be
    read. Remotes are only read, and no local ref moves."""
    cwd = entry_checkout(entry)
    if cwd is None:
        raise IntegrationRefused("conflict", "the registered checkout is missing")
    name, default = validate_integration_branch(branch, cwd), str(entry.get("default_branch") or "main")
    if name == default:
        raise IntegrationRefused("invalid", f"integration_branch must differ from the upstream default branch {default!r}")
    if name == _fork_default(entry):
        raise IntegrationRefused("invalid", f"integration_branch must differ from the fork's default branch {name!r}")
    remote = str(entry["integration_remote"])
    sha = _live_head(cwd, remote, name)
    if sha is not None:
        _fetch_commit(cwd, remote, name, sha)
        return IntegrationHead(name, sha, "fork")
    seed = _live_head(cwd, "origin", default)
    if seed is None:
        raise IntegrationRefused("conflict", f"the upstream default branch {default!r} does not exist on origin")
    _fetch_commit(cwd, "origin", default, seed)
    return IntegrationHead(name, seed, "upstream")


def _git_output(cwd: Path, *args: str) -> str:
    """The exact output of one Git query (a path in it may hold newlines); ``OSError`` when it fails or says nothing."""
    proc = _facade._run_git_ro(list(args), cwd=cwd)
    if proc.returncode != 0 or not proc.stdout:
        raise OSError(f"git {args[0]} failed")
    return str(proc.stdout)


def _git_dir(worktree: Path) -> Path:
    return Path(re.sub(r"\r?\n\Z", "", _git_output(worktree, "rev-parse", "--absolute-git-dir")))


def _holds_in_progress(worktree: Path, ref: str) -> bool:
    """Whether a rebase or bisect started from ``ref`` is unfinished in ``worktree`` (its HEAD then reads detached)."""
    git_dir = _git_dir(worktree)
    held = [(git_dir / name).read_text(encoding="utf-8", errors="replace").strip()
            for name in _IN_PROGRESS if (git_dir / name).is_file()]
    return any(name in (ref, ref.removeprefix("refs/heads/")) for name in held)


def _occupant(cwd: Path, ref: str) -> Optional[Path]:
    """The one worktree that has ``ref`` checked out; ``OSError`` when several do, or while one holds it in an unfinished
    rebase or bisect."""
    occupants = []
    for path, checked_out in parse_worktrees_z(_git_output(cwd, "worktree", "list", "--porcelain", "-z")):
        worktree = Path(path)
        if worktree.is_dir() and _holds_in_progress(worktree, ref):
            raise OSError("a worktree has an unfinished rebase or bisect of the branch")
        if checked_out == ref:
            occupants.append(worktree)
    if len(occupants) > 1:
        raise OSError("several worktrees have the branch checked out")
    return occupants[0] if occupants else None


def _paths(cwd: Path, *args: str) -> set[str]:
    """The paths one NUL-separated Git listing prints; ``OSError`` when it fails."""
    proc = _facade._run_git_ro(list(args), cwd=cwd)
    if proc.returncode != 0:
        raise OSError(f"git {args[0]} failed")
    return set(filter(None, str(proc.stdout).split("\0")))


def _on_ref(worktree: Path, git_dir: Path, ref: str) -> bool:
    """Whether the update held in ``worktree`` also holds its HEAD, on ``ref``."""
    head = _facade._run_git_ro(["symbolic-ref", "--quiet", "HEAD"], cwd=worktree)
    return (git_dir / "HEAD.lock").exists() and head.returncode == 0 and head.stdout.strip() == ref


def _ignored_in_the_way(worktree: Path, old: str, new: str) -> bool:
    """Whether a file ``new`` adds would replace an ignored one, which `git read-tree -u` overwrites."""
    ignored = {PurePosixPath(p) for p in _paths(worktree, "ls-files", "-z", "--others", "--ignored", "--exclude-standard")}
    taken = ignored.union(*(p.parents for p in ignored))
    added = [PurePosixPath(p) for p in _paths(worktree, "diff-tree", "-r", "-z", "--no-renames", "--name-only",
                                              "--diff-filter=A", old, new)]
    return any(p in taken or not ignored.isdisjoint(p.parents) for p in added)


def _unsettled_for(index: Path) -> float:
    """How long until ``index`` has been unchanged for `_SETTLE_S`."""
    return min(_SETTLE_S, max(0.0, index.stat().st_mtime + _SETTLE_S - time.time()))


@contextmanager
def _held_index(git_dir: Path) -> Iterator[Callable[[], None]]:
    """Hold the worktree's ``index.lock``, a copy of its index, so no other Git command can start changing the worktree;
    yields the call that puts the copy in place. A switch writes the index just before HEAD, so one that has just written
    it gets the time to finish."""
    index, lock = git_dir / "index", git_dir / "index.lock"
    lock.open("xb").close()
    held = [lock]

    def publish() -> None:
        lock.replace(index)
        held.clear()  # the name is free again: another command may own the next lock

    try:
        shutil.copy2(index, lock)
        time.sleep(_unsettled_for(index))
        yield publish
    finally:
        for left in held:
            left.unlink(missing_ok=True)


def _fast_forward_worktree(worktree: Path, ref: str, new: str, old: str) -> Optional[str]:
    """Fast-forward ``ref`` and the clean ``worktree`` on it together, while Git's own locks keep it on ``ref``."""
    git_dir = _git_dir(worktree)

    def tree(*args: str) -> bool:
        return _facade._run_git([*_NO_HOOKS, *args], cwd=worktree, timeout=60,
                                env={"GIT_INDEX_FILE": str(git_dir / "index.lock")}).returncode == 0

    with _held_index(git_dir) as publish, held_ref_update(worktree, ref, new, old, message=_REFLOG) as commit:
        if commit is None or not _on_ref(worktree, git_dir, ref):
            return "its worktree is being changed or no longer has it checked out"
        if any((git_dir / name).exists() for name in _UNFINISHED):
            return "the worktree that has it checked out has an unfinished operation"
        status = _facade._run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=worktree)
        if status.returncode != 0 or dirty_status_entries(status.stdout or ""):
            return "the worktree that has it checked out holds uncommitted work"
        if _ignored_in_the_way(worktree, old, new) or not (
                tree("update-index", "-q", "--refresh") and tree("read-tree", "-m", "-u", old, new)):
            return "its worktree could not be fast-forwarded"
        if not commit():
            tree("read-tree", "-m", "-u", new, old)
            return "it could not be fast-forwarded"
        publish()
    return None


def _await_switches(cwd: Path) -> None:
    """Give a `git switch` that read a branch just before it moved the time to finish: until its end it holds
    ``index.lock``, then writes the index and HEAD.
    shortcut: waits at most two seconds, so a longer checkout can still end on files of the old commit; upgrade when Git
    offers a lock for checking a branch out."""
    common = Path(re.sub(r"\r?\n\Z", "", _git_output(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")))
    git_dirs, deadline = [common, *common.glob("worktrees/*")], time.monotonic() + 4 * _SETTLE_S
    while time.monotonic() < deadline and any(
            (d / "index.lock").exists() or ((d / "index").exists() and _unsettled_for(d / "index")) for d in git_dirs):
        time.sleep(0.02)


def _undo_if_outrun(cwd: Path, ref: str, new: str, old: str) -> Optional[str]:
    """After ``ref`` moved while no worktree was seen on it: one that checked it out just before the move still holds the
    files of ``old``, so put ``ref`` back under it."""
    _await_switches(cwd)
    names = ("--name-only", "-z", "--no-renames")
    changed = _paths(cwd, "diff-tree", "-r", *names, old, new)
    for _ in range(5):
        worktree = _occupant(cwd, ref)
        if worktree is None or not changed or not changed <= _paths(worktree, "diff-index", "--cached", *names, new):
            return None
        with held_ref_update(worktree, ref, old, new, message=_REFLOG) as commit:
            if commit is not None and _on_ref(worktree, _git_dir(worktree), ref) and commit():
                return "a worktree checked it out meanwhile"
        time.sleep(0.1)  # another Git command holds that worktree
    raise OSError("the branch could not be put back")


def _move(cwd: Path, ref: str, sha: str, current: Optional[str]) -> Optional[str]:
    """Create or fast-forward ``ref`` from ``current``; why it did not, else ``None``."""
    worktree = _occupant(cwd, ref)
    if worktree is not None:
        if current is None or not worktree.is_dir():
            return "a worktree that cannot be updated has it checked out"
        return _fast_forward_worktree(worktree, ref, sha, current)
    # A fetch, unlike `update-ref`, refuses a branch any worktree has checked out and anything but a fast-forward.
    proc = _facade._run_git([*_NO_HOOKS, *_FETCH, "--", ".", f"{sha}:{ref}"], cwd=cwd)
    if proc.returncode != 0 or verify_commit(cwd, ref) != sha:
        return "it moved or was checked out meanwhile, or its name conflicts with another branch"
    return None if current is None else _undo_if_outrun(cwd, ref, sha, current)


def refresh_local_mirror(cwd: Path, branch: str, sha: str) -> MirrorResult:
    """Create or fast-forward the local ``branch`` to ``sha``, a commit already in the object store. Local commits the
    target lacks, uncommitted work in a worktree that has the branch checked out, and concurrent movement leave
    everything as it is and return ``synced=False`` with the reason. Never raises for a Git failure."""
    ref = f"refs/heads/{branch}"
    try:
        if _facade._run_git_ro(["symbolic-ref", "--quiet", ref], cwd=cwd).returncode == 0:
            return MirrorResult(False, f"local branch {branch!r} is a symbolic ref")
        current = verify_commit(cwd, ref)
        if current == sha:
            return MirrorResult(True, f"local branch {branch!r} is current")
        if current is not None and _facade._run_git_ro(["merge-base", "--is-ancestor", current, sha],
                                                       cwd=cwd).returncode != 0:
            return MirrorResult(False, f"local branch {branch!r} has commits its source lacks; they were left as they are")
        failure = _move(cwd, ref, sha, current)
    except _GIT_ERRORS:
        failure = "Git could not read or update it"
    if failure is not None:
        return MirrorResult(False, f"local branch {branch!r} was not updated: {failure}")
    return MirrorResult(True, f"local branch {branch!r} {'was created' if current is None else 'was fast-forwarded'}")
