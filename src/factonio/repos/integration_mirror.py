"""The local mirror of a fork's integration branch: which commit it should hold (read from the fork, else the upstream
default) and the one safe way to move ``refs/heads/<branch>`` there. It only ever reads remotes, and never resets, deletes
or switches a branch or worktree: a mirror it cannot fast-forward is left as it is and reported."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..foundation.git_cli import dirty_status_entries, run_git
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
            _facade._run_git(["fetch", "--no-tags", "--no-prune", "--no-write-fetch-head", "--no-recurse-submodules",
                              "--refmap=", "--", remote, f"refs/heads/{branch}"], cwd=cwd, timeout=120)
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


def _holds_in_progress(worktree: Path, ref: str) -> bool:
    """Whether a rebase or bisect started from ``ref`` is unfinished in ``worktree`` (its HEAD then reads detached)."""
    git_dir = Path(re.sub(r"\r?\n\Z", "", _git_output(worktree, "rev-parse", "--absolute-git-dir")))
    held = [(git_dir / name).read_text(encoding="utf-8", errors="replace").strip()
            for name in _IN_PROGRESS if (git_dir / name).is_file()]
    return any(name in (ref, ref.removeprefix("refs/heads/")) for name in held)


def _occupant(cwd: Path, ref: str) -> Optional[Path]:
    """The worktree that has ``ref`` checked out; ``OSError`` while one holds it in an unfinished rebase or bisect."""
    worktree, occupant = cwd, None
    for line in _git_output(cwd, "worktree", "list", "--porcelain", "-z").split("\0"):
        key, _, value = line.partition(" ")
        if key == "worktree":
            worktree = Path(value)
            if worktree.is_dir() and _holds_in_progress(worktree, ref):
                raise OSError("a worktree has an unfinished rebase or bisect of the branch")
        elif key == "branch" and value == ref:
            occupant = worktree
    return occupant


def _move(cwd: Path, ref: str, sha: str, current: Optional[str]) -> Optional[str]:
    """Create or fast-forward ``ref`` from exactly ``current``; why it did not, else ``None``."""
    worktree = _occupant(cwd, ref)
    if worktree is None:
        proc = _facade._run_git([*_NO_HOOKS, "update-ref", "--no-deref", "-m", "factonio: integration mirror", ref, sha,
                                 current or "0" * len(sha)], cwd=cwd)
        return None if proc.returncode == 0 else "it moved meanwhile or its name conflicts with another branch"
    if current is None or not worktree.is_dir():
        return "a worktree that cannot be updated has it checked out"
    status = _facade._run_git_ro(["status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=worktree)
    if status.returncode != 0 or dirty_status_entries(status.stdout or ""):
        return "the worktree that has it checked out holds uncommitted work"
    proc = _facade._run_git([*_NO_HOOKS, "merge", "--ff-only", "--no-overwrite-ignore", "--no-autostash", sha],
                            cwd=worktree, timeout=60)
    return None if proc.returncode == 0 and verify_commit(cwd, ref) == sha else "its worktree could not be fast-forwarded"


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
