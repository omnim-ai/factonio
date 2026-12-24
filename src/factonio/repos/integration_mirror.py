"""The local mirror of a fork's integration branch: which commit it should hold (read from the fork, else the upstream
default) and the one safe way to move ``refs/heads/<branch>`` there. It only ever reads remotes, and never resets, deletes
or switches a branch or worktree: a mirror it cannot fast-forward is left as it is and reported."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional, Sequence

from ..foundation.git_cli import dirty_status_entries, held_ref_update, parse_worktrees_z, run_git
from ..foundation.ports import RepoIdentity
from ..foundation.validators import validate_branch_field, validate_git_ref_name
from ..foundation.vocabulary import contains_holdout_reference
from . import publish_rules as core
from .file_swap import FileSwap, Identity, identity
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
# A `git switch` reads the branch tip a few milliseconds before it takes ``index.lock``. The locks stay this much longer
# after a move, so that one which read the old tip just before it is refused by Git.
# shortcut: a switch suspended for longer between those two steps still ends on the old files, because Git has no lock for
# that reading; upgrade when Git checks the tip again before it writes HEAD.
_LATE_SWITCH_S = 0.05
_UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")
_CHANGED = "it or a worktree changed meanwhile; try again"
# What a refusal says when the branch is not where it was.
_MOVED = ("moved, but a worktree was added meanwhile; check it and try again",
          "was moved by another Git command meanwhile; try again")
_IN_PROGRESS = ("rebase-merge/head-name", "rebase-merge/update-refs", "rebase-apply/head-name", "BISECT_START")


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


def usable_fork(entry: Mapping[str, Any]) -> RepoIdentity:
    """The fork ``entry`` names, proven against the live checkout; `IntegrationRefused` when it cannot be used."""
    try:
        return resolve_integration_fork(entry)
    except _GIT_ERRORS as exc:
        why = exc if isinstance(exc, ValueError) else "its Git remotes cannot be read"
        raise IntegrationRefused("conflict", f"the integration fork cannot be used: {why}") from None


def _fork_default(entry: Mapping[str, Any]) -> str:
    """The fork's live default branch; its forge must still name it as the configured Repository."""
    fork = usable_fork(entry)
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


def _git_path(cwd: Path, *query: str) -> Path:
    return Path(re.sub(r"\r?\n\Z", "", _git_output(cwd, "rev-parse", *query)))


class _Worktrees(NamedTuple):
    """The main and linked worktrees at one moment. Two equal readings mean that none was added, removed, switched or
    committed in between, and that no index was written."""

    git_dirs: tuple[Path, ...]  # the main worktree's, then the linked ones' sorted
    indexes: tuple[Optional[Identity], ...]
    listing: str


def _git_dirs(common: Path) -> tuple[Path, ...]:
    """The Git directories of the main worktree, then of the linked ones, sorted. `git worktree add` makes its directory
    before it reads the branch, so one that read an earlier tip is listed, however unfinished."""
    linked = common / "worktrees"
    return common, *sorted(d for d in (linked.iterdir() if linked.exists() else ()) if d.is_dir())


def _worktrees(cwd: Path) -> _Worktrees:
    """Every worktree of ``cwd``'s repository; ``OSError`` when Git cannot read one of them. The indexes are read before
    the HEADs: a switch writes them in that order."""
    git_dirs = _git_dirs(_git_path(cwd, "--path-format=absolute", "--git-common-dir"))
    indexes = tuple(identity(d / "index") for d in git_dirs)
    listing = _git_output(cwd, "worktree", "list", "--porcelain", "-z")
    if len(parse_worktrees_z(listing)) != len(git_dirs):
        raise OSError("a worktree cannot be read")
    return _Worktrees(git_dirs, indexes, listing)


def _occupant(worktrees: _Worktrees, ref: str) -> Optional[Path]:
    """The one worktree that has ``ref`` checked out; ``OSError`` when several do, or while one holds it in an unfinished
    rebase or bisect (its HEAD then reads detached)."""
    for path in (d / name for d in worktrees.git_dirs for name in _IN_PROGRESS):
        if path.is_file() and not {ref, ref.removeprefix("refs/heads/")}.isdisjoint(
                path.read_text(encoding="utf-8", errors="replace").splitlines()):
            raise OSError("a worktree has an unfinished rebase or bisect of the branch")
    occupants = [Path(path) for path, checked_out in parse_worktrees_z(worktrees.listing) if checked_out == ref]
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


@contextmanager
def _held_indexes(git_dirs: Sequence[Path]) -> Iterator[None]:
    """Hold Git's ``index.lock`` of each worktree, so that no switch can start in one: a switch takes it before it writes
    a file and keeps it until its index is written. ``FileExistsError`` at once, with every lock taken here released
    again, when another Git command holds one or is changing a HEAD."""
    held: list[tuple[Path, Optional[Identity]]] = []
    try:
        for lock in (d / "index.lock" for d in git_dirs):
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            held.append((lock, identity(lock)))
        for lock in (d / "HEAD.lock" for d in git_dirs):
            if os.path.lexists(lock):
                raise FileExistsError(str(lock))
        yield
    finally:
        for lock, mine in held:
            with suppress(OSError):
                if identity(lock) == mine:
                    lock.unlink()


@contextmanager
def _storage(worktree: Path, git_dir: Path) -> Iterator[tuple[Path, Path, list[Path]]]:
    """Private directories for the index, in ``git_dir``, and for the files, on the worktree's own file system so that a
    file moves whole (``OSError`` without one); and the ones to delete afterwards."""
    device = worktree.stat().st_dev
    parent = next((d for d in (git_dir, worktree.parent) if d.stat().st_dev == device), None)
    if parent is None:
        raise OSError("no private storage on the worktree's file system")
    made: list[Path] = []
    try:
        for place in (git_dir, parent):
            made.append(Path(tempfile.mkdtemp(prefix=".factonio-mirror-", dir=place)))
        yield made[0], made[1], made
    finally:
        for folder in made:
            shutil.rmtree(folder, ignore_errors=True)


class _Update(NamedTuple):
    """The fast-forward of one checked-out branch, with its private directories."""

    worktree: Path
    git_dir: Path
    indexes: Path
    files: Path
    old: str
    new: str

    def git(self, index: str, *args: str, tree: Optional[Path] = None) -> bool:
        """Run Git on the private ``index``, for the files of the worktree or of the private ``tree``."""
        top = tree or self.worktree
        env = {"GIT_DIR": str(self.git_dir), "GIT_WORK_TREE": str(top), "GIT_INDEX_FILE": str(self.indexes / index)}
        return _facade._run_git([*_NO_HOOKS, "-c", "core.fsmonitor=false", *args], cwd=top, timeout=60,
                                env=env).returncode == 0

    def blocked(self) -> Optional[str]:
        """Why the worktree cannot take the update as it is now; reads only."""
        if any((self.git_dir / name).exists() for name in _UNFINISHED):
            return "the worktree that has it checked out has an unfinished operation"
        status = _facade._run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=self.worktree)
        if status.returncode != 0 or dirty_status_entries(status.stdout or ""):
            return "the worktree that has it checked out holds uncommitted work"
        if _ignored_in_the_way(self.worktree, self.old, self.new) or not (
                self.git("before", "update-index", "-q", "--refresh")
                and self.git("before", "read-tree", "-n", "-m", "-u", self.old, self.new)):
            return "a file in its worktree is in the way"
        return None

    def _swap_files(self, swap: FileSwap, tree: Path, originals: Mapping[str, Optional[Identity]]) -> None:
        """Move each changed file of the worktree to its state in ``tree``: every removal first, as a new file may need the
        place of a removed one."""
        for path, original in originals.items():
            if not os.path.lexists(tree / path):
                swap.remove(self.worktree / path, original)
        for path, original in originals.items():
            if os.path.lexists(tree / path):
                swap.replace(self.worktree / path, original, tree / path)

    def install(self, swap: FileSwap, commit: Callable[[], bool]) -> Optional[str]:
        """Prepare the changed files apart, then move files, index and branch; why not, with ``swap`` to undo."""
        tree, index = self.files / "tree", self.git_dir / "index"
        tree.mkdir()
        for name in ("before", "after"):
            shutil.copy2(index, self.indexes / name)
        refused = self.blocked()
        if refused is not None:
            return refused
        # In the empty tree Git writes exactly the files it would change, through their attributes and filters.
        if not self.git("after", "read-tree", "-m", "-u", self.old, self.new, tree=tree):
            return "Git could not prepare its files (a filter may have failed)"
        paths = sorted(_paths(self.worktree, "diff-tree", "-r", "-z", "--no-renames", "--name-only", self.old, self.new))
        originals = {path: identity(self.worktree / path) for path in paths}
        refused = self.blocked()  # after the identities: an edit from here on no longer matches them
        if refused is not None:
            return refused
        self._swap_files(swap, tree, originals)
        if not (self.git("after", "update-index", "--ignore-submodules", "--refresh") and swap.originals_unchanged()):
            return "a file in its worktree changed meanwhile, or would read as modified afterwards"
        swap.exchange(index, self.indexes / "after", self.indexes / "original")
        return None if commit() else "it could not be fast-forwarded"


def _fast_forward_worktree(worktree: Path, git_dir: Path, ref: str, new: str, old: str) -> Optional[str]:
    """Fast-forward ``ref`` and the clean ``worktree`` on it together, or leave both as they were. The caller holds the
    worktree's index; Git's own locks keep it on ``ref``."""
    with held_ref_update(worktree, ref, new, old, message=_REFLOG) as commit:
        if commit is None or not _on_ref(worktree, git_dir, ref):
            return "its worktree is being changed or no longer has it checked out"
        failure: Optional[str] = "its worktree could not be updated"
        with _storage(worktree, git_dir) as (indexes, files, temporary):
            swap = FileSwap(worktree, files / "originals")
            try:
                with suppress(*_GIT_ERRORS):
                    failure = _Update(worktree, git_dir, indexes, files, old, new).install(swap, commit)
            finally:
                if failure is not None and not swap.undo():
                    temporary.clear()
                    failure = (f"its worktree could not be put back completely; the originals are in {files.name}, in its "
                               "Git directory or next to it")
        return failure


def _standing(cwd: Path, ref: str, sha: str) -> tuple[Optional[str], Optional[str]]:
    """``(the commit ref is at, why it cannot be moved forward to sha)``."""
    if _facade._run_git_ro(["symbolic-ref", "--quiet", ref], cwd=cwd).returncode == 0:
        return None, "is a symbolic ref"
    current = verify_commit(cwd, ref)
    if current is not None and _facade._run_git_ro(["merge-base", "--is-ancestor", current, sha], cwd=cwd).returncode != 0:
        return current, "has commits its source lacks; they were left as they are"
    return current, None


def _uses(cwd: Path, git_dir: Path, ref: str, new: str, old: Optional[str]) -> bool:
    """Whether the worktree just added at ``git_dir`` needs ``ref`` at ``new``: it is on ``ref`` with the files of ``new``,
    or on (perhaps not yet written) ``ref`` that did not exist before."""
    head = _facade._run_git_ro(["--git-dir", str(git_dir), "symbolic-ref", "--quiet", "HEAD"], cwd=cwd)
    if head.returncode == 1 or (head.returncode == 0 and head.stdout.strip() != ref):
        return False
    if old is None:
        return True
    files = _facade._run_git_ro(["--git-dir", str(git_dir), "diff-index", "--cached", "--quiet", new, "--"], cwd=cwd)
    return files.returncode == 0


def _take_back(cwd: Path, ref: str, new: str, old: Optional[str], added: set[Path]) -> None:
    """Move ``ref`` from ``new`` back to ``old``, unless one of the ``added`` worktrees uses ``new``. `git worktree add`
    writes its index and then the branch, to the commit it read: while the branch is locked here, one without an index
    still has that write ahead, which leaves branch and files at one commit or fails and removes the worktree."""
    with held_ref_update(cwd, ref, old or "0" * len(new), new, message=_REFLOG) as commit:
        if commit is not None and not any(_uses(cwd, git_dir, ref, new, old) for git_dir in added):
            commit()


def _unchanged(cwd: Path, ref: str, new: str, old: Optional[str], seen: _Worktrees, worktree: Optional[Path]) -> bool:
    """Whether ``ref`` still may move from ``old`` to ``new`` and, read last, the worktrees and its occupant are the same."""
    if _standing(cwd, ref, new) != (old, None):
        return False
    now = _worktrees(cwd)
    return now == seen and _occupant(now, ref) == worktree


def _settle(cwd: Path, ref: str, new: str, old: Optional[str], added: set[Path]) -> Optional[str]:
    """Why the move of ``ref`` just made does not count, ``None`` when it does."""
    if added:
        _take_back(cwd, ref, new, old, added)
    if added or old is not None:
        time.sleep(_LATE_SWITCH_S)
    now = verify_commit(cwd, ref)
    if now == new:
        return _MOVED[0] if added else None
    return _CHANGED if now == old else _MOVED[1]


def _move_unoccupied(cwd: Path, ref: str, new: str, old: Optional[str], seen: _Worktrees) -> Optional[str]:
    """Create or fast-forward ``ref``, which no worktree has checked out; why it did not, else ``None``. The caller holds
    every index in ``seen``. The branch is locked before the last look at the worktrees, so only a worktree added around
    the commit itself can still have read ``old``, and the look after it finds that one."""
    common = seen.git_dirs[0]
    with held_ref_update(cwd, ref, new, old or "0" * len(new), message=_REFLOG) as commit:
        if commit is None:
            return "it moved meanwhile, or its name conflicts with another branch"
        if not (_unchanged(cwd, ref, new, old, seen, None) and _git_dirs(common) == seen.git_dirs and commit()):
            return _CHANGED
        added = set(_git_dirs(common)).difference(seen.git_dirs)
    return _settle(cwd, ref, new, old, added)


def _move(cwd: Path, ref: str, sha: str, current: Optional[str], seen: _Worktrees) -> Optional[str]:
    """Create or fast-forward ``ref`` from ``current`` while no worktree can be switched; why it did not, else ``None``.
    An unoccupied branch is moved only with every worktree's index held, a checked-out one with its own."""
    worktree = _occupant(seen, ref)
    if worktree is None:
        with _held_indexes(seen.git_dirs):
            return _move_unoccupied(cwd, ref, sha, current, seen)
    if current is None or not worktree.is_dir():
        return "a worktree that cannot be updated has it checked out"
    git_dir = _git_path(worktree, "--absolute-git-dir")
    with _held_indexes((git_dir,)):
        if not _unchanged(cwd, ref, sha, current, seen, worktree):
            return _CHANGED
        return _fast_forward_worktree(worktree, git_dir, ref, sha, current)


def refresh_local_mirror(cwd: Path, branch: str, sha: str) -> MirrorResult:
    """Create or fast-forward the local ``branch`` to ``sha``, a commit already in the object store. Local commits the
    target lacks, uncommitted work in a worktree that has the branch checked out, another Git command at work in a
    worktree and concurrent movement leave everything as it is and return ``synced=False`` with the reason; so does a
    worktree added meanwhile, except that a branch it already uses at ``sha`` stays there. Never waits for another
    command, and never raises for a Git failure."""
    ref = f"refs/heads/{branch}"
    try:
        seen = _worktrees(cwd)
        current, unfit = _standing(cwd, ref, sha)
        if unfit is not None:
            return MirrorResult(False, f"local branch {branch!r} {unfit}")
        if current == sha:
            return MirrorResult(True, f"local branch {branch!r} is current")
        failure = _move(cwd, ref, sha, current, seen)
    except FileExistsError:
        failure = "another Git command is at work in a worktree, or left its index.lock or HEAD.lock behind"
    except _GIT_ERRORS:
        failure = "Git could not read or update it"
    if failure in _MOVED:
        return MirrorResult(False, f"local branch {branch!r} {failure}")
    if failure is not None:
        return MirrorResult(False, f"local branch {branch!r} was not updated: {failure}")
    return MirrorResult(True, f"local branch {branch!r} {'was created' if current is None else 'was fast-forwarded'}")
