"""Start a Retry at the reviewed commit and undo only our own unused branch on failure."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Iterator, NamedTuple, Optional, Sequence

from ..foundation.git_cli import held_ref_update, parse_worktrees_z
from ..foundation.validators import validate_default_branch
from .git_ops import fetch_refspec, verify_commit

_facade = sys.modules[__package__]
_GIT_ERRORS = (OSError, subprocess.SubprocessError, ValueError)
_IN_PROGRESS = ("rebase-merge/head-name", "rebase-merge/update-refs", "rebase-apply/head-name", "BISECT_START")


class LocalCreation(NamedTuple):
    """The receipt of one creation of a local ``branch`` at ``sha``: ``marker``, its reflog message, is of no other one."""

    branch: str
    sha: str
    marker: str

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.branch}"


def seed_reviewed_branch(repo_path: str, project_slug: str, token: str, head_sha: str,
                         created: list[LocalCreation]) -> str:
    """The local branch of a decision's first Build, at exactly the reviewed commit wherever the reviewed branch or Change is
    now; a commit this checkout lacks is fetched by its id. An interrupted request that comes back takes the branch it had
    made; one made now adds its receipt to ``created``. ``ValueError`` (no Card) when it cannot be made: no other start
    stands in for it, and a branch of that name at another commit stays as it is."""
    cwd, name = Path(repo_path).expanduser(), validate_default_branch(f"{project_slug}/retry-{token}")
    try:
        if verify_commit(cwd, head_sha) is None and not (
                fetch_refspec(cwd, "origin", head_sha) and verify_commit(cwd, head_sha)):
            raise ValueError("the checkout lacks that commit and origin did not give it")
        if verify_commit(cwd, f"refs/heads/{name}") == head_sha:
            return name
        made = LocalCreation(name, head_sha, f"factonio:create:{uuid.uuid4().hex}")
        with held_ref_update(cwd, made.ref, head_sha, "0" * len(head_sha), message=made.marker) as commit:
            done = False if commit is None else commit()
        if done is not False:
            created.append(made)  # Also keep the receipt if Git cannot confirm the write.
        if not done:
            raise ValueError(f"local branch {name!r} " + (
                "could not be created" if done is False else "may have been created: Git could not confirm it"))
    except _GIT_ERRORS as exc:
        raise ValueError(f"No Build was created: local branch {name!r} could not start at the reviewed commit {head_sha}: "
                         f"{exc}") from None
    return name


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


def withdraw_seed(cwd: Path, made: LocalCreation) -> None:
    """Take back our branch when its Card was not recorded. Leave it alone if checked out, moved, recreated,
    or if another Git command or an unreadable checkout prevents us from ruling those out."""
    try:
        seen = _worktrees(cwd)
        if _occupant(seen, made.ref) is None:
            with _held_indexes(seen.git_dirs):
                if _worktrees(cwd) == seen:
                    _take_back(cwd, made, seen.git_dirs)
    except _GIT_ERRORS:
        pass  # best effort: the original failure takes precedence
