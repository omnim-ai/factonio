"""The local mirror of a fork's integration branch: which commit it should hold (read from the fork, else the upstream
default) and the one safe way to create ``refs/heads/<branch>`` there, and to take back exactly that creation
(`LocalCreation`), or that of a Card's seed branch. It only ever reads remotes, and never moves an existing branch, index
or file: a branch that is behind is the owner's to fast-forward with Git."""

from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
import sys
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional, Sequence

from ..foundation.git_cli import dirty_status_entries, held_ref_update, parse_worktrees_z, read_ref, run_git
from ..foundation.ports import RepoIdentity
from ..foundation.validators import validate_branch_field, validate_git_ref_name
from ..foundation.vocabulary import contains_holdout_reference
from . import publish_rules as core
from .forge import FORGE_ERRORS, entry_checkout, repo_forge
from .git_ops import LocalCreation, lookup_remote_branch, new_creation, repo_host, verify_commit
from .integration_fork import resolve_integration_fork
from .repo_origin import forge_remote_path

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
LOOKUP_TIMEOUT_S = 30
_GIT_ERRORS = (OSError, subprocess.SubprocessError, ValueError)
_FETCH = ("fetch", "--no-tags", "--no-prune", "--no-write-fetch-head", "--no-recurse-submodules", "--refmap=")
_UNFINISHED = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")
_CHANGED = "it or a worktree changed meanwhile; try again"
# What a refusal says when the branch is, or may be, not where it was.
_ADDED = "was created, but a worktree was added meanwhile; check it and try again"
_OVERTAKEN = "was moved by another Git command meanwhile; try again"
_UNKNOWN = "may have been created: Git could not confirm it; check it and try again"
_IN_PROGRESS = ("rebase-merge/head-name", "rebase-merge/update-refs", "rebase-apply/head-name", "BISECT_START")


class IntegrationRefused(ValueError):
    """An integration branch request that changed nothing. ``kind`` is ``invalid`` (bad input), ``forbidden``,
    ``not_found``, ``conflict``, ``unavailable`` (a store) or ``forge`` (a remote that could not be read). The message never
    carries Git or forge output, which can hold credentials."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind

    @property
    def check(self) -> str:
        """The ``check`` of a delivery this refuses: a remote or a store that could not be read is no conflict."""
        return {"forge": "remote_check_failed", "unavailable": "state_unknown"}.get(self.kind, "fork")


class IntegrationHead(NamedTuple):
    """The commit the local mirror of ``branch`` must hold, already in the object store, where it was read, and the fork's
    default branch then, which differs from ``branch``."""

    branch: str
    sha: str
    source: str  # "fork" | "upstream"
    fork_default: str


class MirrorResult(NamedTuple):
    """``created``: the receipt when this very call made the branch and it counts (``None`` for one that was there, whatever
    its commit)."""

    synced: bool
    note: str
    created: Optional[LocalCreation]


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
    except (OSError, subprocess.SubprocessError):
        raise IntegrationRefused("conflict", "Git could not check the name of the integration branch; try again") from None
    return name


def usable_fork(entry: Mapping[str, Any]) -> RepoIdentity:
    """The fork ``entry`` names, proven against the live checkout; `IntegrationRefused` when it cannot be used."""
    try:
        return resolve_integration_fork(entry)
    except _GIT_ERRORS as exc:
        why = exc if isinstance(exc, ValueError) else "its Git remotes cannot be read"
        raise IntegrationRefused("conflict", f"the integration fork cannot be used: {why}") from None


def read_fork_default(entry: Mapping[str, Any]) -> str:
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


def require_fork_default(entry: Mapping[str, Any], head: IntegrationHead) -> None:
    """Refuse unless the fork of ``entry`` is usable and its live default branch can be read and is still the one ``head``
    was read with, so that it still differs from the integration branch."""
    if read_fork_default(entry) != head.fork_default:
        raise IntegrationRefused("conflict", "the integration fork's default branch changed meanwhile; try again")


def live_head(cwd: Path, remote: str, branch: str) -> Optional[str]:
    """The commit of ``branch`` on ``remote`` now; ``None`` only when the remote positively has no such branch."""
    state, sha = lookup_remote_branch(cwd, remote, branch, LOOKUP_TIMEOUT_S)
    if state not in (core.PRESENT, core.MISSING):
        raise IntegrationRefused("forge", f"branch {branch!r} cannot be read on remote {remote!r}, so whether it exists is "
                                          "unknown")
    return sha


def fetch_commit(cwd: Path, remote: str, branch: str, sha: str) -> None:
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


Look = Callable[[], Optional[str]]


def resolve_integration_head(entry: Mapping[str, Any], branch: Any, observed: Callable[[Look], Optional[str]]) -> IntegrationHead:
    """Where the local mirror of ``branch`` belongs now: the fork's tip, or the upstream default's when the fork is
    confirmed not to have that branch. `IntegrationRefused` for a bad or default branch and for anything that cannot be
    read. Remotes are only read, and no local ref moves. ``observed`` makes the one lookup of the
    branch on the fork and returns its answer, before the fetch that can still fail."""
    cwd = entry_checkout(entry)
    if cwd is None:
        raise IntegrationRefused("conflict", "the registered checkout is missing")
    name, default = validate_integration_branch(branch, cwd), str(entry.get("default_branch") or "main")
    if name == default:
        raise IntegrationRefused("invalid", f"integration_branch must differ from the upstream default branch {default!r}")
    fork_default = read_fork_default(entry)
    if name == fork_default:
        raise IntegrationRefused("invalid", f"integration_branch must differ from the fork's default branch {name!r}")
    remote = str(entry["integration_remote"])
    sha = observed(lambda: live_head(cwd, remote, name))
    if sha is not None:
        fetch_commit(cwd, remote, name, sha)
        return IntegrationHead(name, sha, "fork", fork_default)
    seed = live_head(cwd, "origin", default)
    if seed is None:
        raise IntegrationRefused("conflict", f"the upstream default branch {default!r} does not exist on origin")
    fetch_commit(cwd, "origin", default, seed)
    return IntegrationHead(name, seed, "upstream", fork_default)


def _git_output(cwd: Path, *args: str) -> str:
    """The exact output of one Git query (a path in it may hold newlines); ``OSError`` when it fails or says nothing."""
    proc = _facade._run_git_ro(list(args), cwd=cwd)
    if proc.returncode != 0 or not proc.stdout:
        raise OSError(f"git {args[0]} failed")
    return str(proc.stdout)


def _git_path(cwd: Path, *query: str) -> Path:
    return Path(re.sub(r"\r?\n\Z", "", _git_output(cwd, "rev-parse", *query)))


Identity = tuple[int, ...]


def _identity(path: Path) -> Optional[Identity]:
    """What tells one state of a file from any later one; ``None`` without a file."""
    try:
        found = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISDIR(found.st_mode):
        return None
    return found.st_dev, found.st_ino, found.st_mode, found.st_size, found.st_mtime_ns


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
    indexes = tuple(_identity(d / "index") for d in git_dirs)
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


def _unsettled(worktree: Path) -> Optional[str]:
    """Why the state of ``worktree``, which has the branch checked out, forbids using the branch; reads only.
    ``FileExistsError`` while another Git command works in it."""
    if not worktree.is_dir():
        return "a worktree that cannot be read has it checked out"
    git_dir = _git_path(worktree, "--absolute-git-dir")
    _refuse_locks(git_dir / "index.lock", git_dir / "HEAD.lock")
    if any((git_dir / name).exists() for name in _UNFINISHED):
        return "the worktree that has it checked out has an unfinished operation"
    status = _facade._run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=worktree)
    if status.returncode != 0:
        raise OSError("git status failed")
    return "the worktree that has it checked out holds uncommitted work" if dirty_status_entries(status.stdout) else None


def _refuse_locks(*locks: Path) -> None:
    for lock in locks:
        if os.path.lexists(lock):
            raise FileExistsError(str(lock))


@contextmanager
def _held_indexes(git_dirs: Sequence[Path]) -> Iterator[None]:
    """Hold Git's ``index.lock`` of each worktree, so that no switch can start in one: a switch takes it before it writes
    a file and keeps it until its index is written. ``FileExistsError`` at once, with every lock taken here released
    again, when another Git command holds one or is changing a HEAD."""
    held: list[tuple[Path, Optional[Identity]]] = []
    try:
        for lock in (d / "index.lock" for d in git_dirs):
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            held.append((lock, _identity(lock)))
        _refuse_locks(*(d / "HEAD.lock" for d in git_dirs))
        yield
    finally:
        for lock, mine in held:
            with suppress(OSError):
                if _identity(lock) == mine:
                    lock.unlink()


def _standing(cwd: Path, ref: str, sha: str) -> tuple[Optional[str], Optional[str]]:
    """``(the commit ref is at or None without one, why sha is not ahead of it)``; ``OSError`` when Git cannot tell."""
    if _facade._run_git_ro(["symbolic-ref", "--quiet", ref], cwd=cwd).returncode == 0:
        return None, "is a symbolic ref"
    current = read_ref(cwd, ref)
    if current == "":
        return None, None
    ancestor = 128 if current is None else \
        _facade._run_git_ro(["merge-base", "--is-ancestor", current, sha], cwd=cwd).returncode
    if ancestor not in (0, 1):
        raise OSError("the branch cannot be compared")
    return current, "has commits its source lacks; they were left as they are" if ancestor else None


def _uses(cwd: Path, git_dir: Path, ref: str) -> bool:
    """Whether the worktree just added at ``git_dir`` is on ``ref``, or its HEAD cannot be read yet."""
    head = _facade._run_git_ro(["--git-dir", str(git_dir), "symbolic-ref", "--quiet", "HEAD"], cwd=cwd)
    return head.returncode != 1 and (head.returncode != 0 or head.stdout.strip() == ref)


def _only_created(cwd: Path, made: LocalCreation) -> bool:
    """Whether the reflog of the branch holds exactly the creation ``made``. One that was moved since, or deleted and made
    again, is somebody else's, even at the same commit; so is one whose reflog is empty, gone or unreadable."""
    log = _facade._run_git_ro(["reflog", "show", "--format=%H %gs", made.ref, "--"], cwd=cwd)
    return log.returncode == 0 and log.stdout.splitlines() == [f"{made.sha} {made.marker}"]


def _take_back(cwd: Path, made: LocalCreation, known: Sequence[Path]) -> None:
    """Delete the branch ``made`` here unless it is no longer that creation or a worktree beyond the ``known`` ones uses it.
    One added later cannot: Git refuses to put it on a branch that is locked or gone."""
    with held_ref_update(cwd, made.ref, "0" * len(made.sha), made.sha, message=made.marker) as commit:
        if commit is not None and _only_created(cwd, made) \
                and not any(_uses(cwd, git_dir, made.ref) for git_dir in set(_git_dirs(known[0])).difference(known)):
            commit()


def _still_absent(cwd: Path, ref: str, new: str, seen: _Worktrees) -> bool:
    """Whether ``ref`` still does not exist and, read last, the worktrees are the same and none is on it."""
    if _standing(cwd, ref, new) != (None, None):
        return False
    now = _worktrees(cwd)
    return now == seen and _occupant(now, ref) is None and _git_dirs(seen.git_dirs[0]) == seen.git_dirs


def _settle(cwd: Path, made: LocalCreation, known: Sequence[Path]) -> Optional[str]:
    """Why the creation just ``made`` does not count, ``None`` when it does."""
    added = set(_git_dirs(known[0])).difference(known)
    if added:
        _take_back(cwd, made, known)
    now = read_ref(cwd, made.ref)
    if now == made.sha:
        return _ADDED if added else None
    return {None: _UNKNOWN, "": f"was not updated: {_CHANGED}"}.get(now, _OVERTAKEN)


def _create(cwd: Path, made: LocalCreation, seen: _Worktrees) -> Optional[str]:
    """Create the branch as ``made``; why that does not count, else ``None``. Every index in ``seen`` is held. The branch is
    locked before the last look at the worktrees, and the look after the commit finds one added around the commit itself."""
    with _held_indexes(seen.git_dirs):
        with held_ref_update(cwd, made.ref, made.sha, "0" * len(made.sha), message=made.marker) as commit:
            if commit is None:
                return "was not updated: it appeared meanwhile, its name conflicts with another branch, or Git did not " \
                       "answer in time"
            created = commit() if _still_absent(cwd, made.ref, made.sha, seen) else False
            if not created:
                return _UNKNOWN if created is None else f"was not updated: {_CHANGED}"
        try:
            return _settle(cwd, made, seen.git_dirs)
        except _GIT_ERRORS:  # it was created, whatever cannot be read now
            return _UNKNOWN


def _behind(ref: str, sha: str, checked_out: bool) -> str:
    """The owner's way out for a branch that is behind. Factonio never moves one: a `git switch` that already read the old
    commit but holds no lock yet cannot be seen, and would end on the old files."""
    state, command, place = ("a worktree has it checked out", f"git merge --ff-only {sha}", "that worktree") if checked_out \
        else ("no worktree has it checked out", f"git fetch . {shlex.quote(f'{sha}:{ref}')}", "the registered checkout")
    return (f"was not updated: it is behind, and {state}. While the registered checkout and all its worktrees are idle "
            f"(no other Git command runs), run `{command}` in {place}, then try again")


def _refusal(cwd: Path, branch: str, sha: str) -> tuple[Optional[str], Optional[LocalCreation]]:
    """``(why branch cannot serve as the mirror at sha, its creation when it was made just now)``."""
    ref = f"refs/heads/{branch}"
    seen = _worktrees(cwd)
    current, unfit = _standing(cwd, ref, sha)
    if unfit is not None:
        return unfit, None
    worktree = _occupant(seen, ref)
    unsettled = None if worktree is None else _unsettled(worktree)
    if unsettled is not None:
        return f"was not updated: {unsettled}", None
    if current is not None:
        return None if current == sha else _behind(ref, sha, worktree is not None), None
    if worktree is not None:
        return "was not updated: a worktree has it checked out without a commit", None
    made = new_creation(branch, sha)
    return _create(cwd, made, seen), made


def refresh_local_mirror(cwd: Path, branch: str, sha: str) -> MirrorResult:
    """Make sure that the local ``branch`` is at ``sha``, a commit already in the object store: use it when it is there, or
    create it when it does not exist. An existing branch is never moved. One that is behind (checked out or not) or has
    commits of its own, uncommitted work or an unfinished operation in the worktree that has it checked out, another Git
    command at work and concurrent movement return ``synced=False`` with the reason and leave everything as it is, except
    that a branch just created stays when a worktree added meanwhile uses it. Never waits for another command, and never
    raises for a Git failure."""
    created = None
    try:
        failure, created = _refusal(cwd, branch, sha)
    except FileExistsError:
        failure = "was not updated: another Git command is at work in a worktree, or left its index.lock or HEAD.lock behind"
    except _GIT_ERRORS:
        failure = "was not updated: Git could not read or update it"
    return MirrorResult(failure is None, f"local branch {branch!r} {failure or ('was created' if created else 'is current')}",
                        created if failure is None else None)


def withdraw_local_mirror(cwd: Path, made: LocalCreation) -> bool:
    """Take back the local branch ``made`` here, a mirror or a Card's seed, when what it was made for was not recorded;
    whether it is gone. It stays when a worktree has it checked out, when it was moved or made again since or that cannot be
    ruled out, and while another Git command is at work. Never raises for a Git failure."""
    try:
        seen = _worktrees(cwd)
        if _occupant(seen, made.ref) is None:
            with _held_indexes(seen.git_dirs):
                if _worktrees(cwd) == seen:
                    _take_back(cwd, made, seen.git_dirs)
        return read_ref(cwd, made.ref) == ""
    except _GIT_ERRORS:
        return False
