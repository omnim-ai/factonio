"""Remote side of Publish (Git shell over `repos.publish_rules`): the one destination a remote pushes to and the live
lookup of the exact base branch on it.
"""

from __future__ import annotations

import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..config.config import get_repo, list_repos
from ..foundation.git_cli import git_err
from ..foundation.validators import is_full_sha, is_network_remote_url
from ..trail import record_remote_base
from ..trail.integration import record_sighting
from . import publish_rules as core
from .forge import entry_checkout, repo_identity
from .git_ops import lookup_remote_branch
from .integration_mirror import IntegrationRefused, read_fork_default
from .repo_origin import remote_names_repo

LOOKUP_TIMEOUT_S = 20

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
_GIT_ERRORS = (OSError, subprocess.SubprocessError, ValueError)  # ValueError: output that is not UTF-8


def base_target(entry: Mapping[str, Any], remote: str, base: str) -> dict[str, Any]:
    """The exact observation target (`trail.remote_bases`) of ``base`` on ``remote`` of a registered Repository;
    ``ValueError`` on a malformed stored forge or host."""
    ident = repo_identity(entry)
    return {"forge": ident.forge, "host": ident.host, "repo": ident.path.lower(), "checkout": str(entry.get("path") or ""),
            "remote": remote, "base": base}


def fork_target(entry: Mapping[str, Any], branch: str) -> Optional[dict[str, Any]]:
    """The observation target of ``branch`` on the integration fork ``entry`` names; ``None`` without one."""
    fork, remote = entry.get("integration_repo"), entry.get("integration_remote")
    if not (isinstance(fork, str) and fork and isinstance(remote, str) and remote):
        return None
    target = base_target({**entry, "repo": fork}, remote, branch)
    return None if target["forge"] == "local" else target


def _urls(cwd: Path, remote: str, *flags: str) -> list[str]:
    proc = _facade._run_git(["remote", "get-url", *flags, "--all", "--", remote], cwd=cwd)
    return (proc.stdout or "").splitlines() if proc.returncode == 0 else []


def _rewritten(cwd: Path, url: str) -> bool:
    """Whether Git would send ``url`` elsewhere: the longest matching ``insteadOf`` / ``pushInsteadOf`` changes it."""
    proc = _facade._run_git(["config", "-z", "--get-regexp", r"^url\..*\.(push)?insteadof$"], cwd=cwd)
    if proc.returncode not in (0, 1):  # 1: no such setting
        return True
    rules = [row.partition("\n") for row in (proc.stdout or "").split("\0") if row]
    for setting in (".insteadof", ".pushinsteadof"):
        found = [(old, key[len("url."):-len(setting)]) for key, _, old in rules
                 if key.endswith(setting) and url.startswith(old)]
        if found and (rule := max(found, key=lambda r: len(r[0])))[1] + url[len(rule[0]):] != url:
            return True
    return False


def push_destination(entry: Mapping[str, Any], cwd: Path, remote: str) -> Optional[str]:
    """The URL or path ``remote`` pushes to right now, never its name: the name follows a later configuration change.
    It may carry credentials, so it stays out of every result. ``None`` when it is ambiguous, on the network but not the
    registered Repository, or something Git would resolve once more (another remote's name, a URL it rewrites)."""
    push = _urls(cwd, remote, "--push")
    if len(push) != 1 or not push[0]:
        return None
    if is_network_remote_url(push[0]) and not remote_names_repo(push[0], repo_identity(entry)):
        return None
    return None if _urls(cwd, push[0]) or _rewritten(cwd, push[0]) else push[0]


class Pushed(NamedTuple):
    """``error``: why the push failed, else ``None``. ``refused``: that failure proves that the commit did not arrive and
    will not; without it the push may have arrived, or may still (`publish_rules.push_refused`)."""

    error: Optional[str]
    printed: str = ""
    refused: bool = False


def push_commit(cwd: Path, destination: str, remote: str, sha: str, branch: str, *options: str) -> Pushed:
    """Push exactly ``sha`` to ``branch`` on ``destination``, which the text names only as ``remote``."""
    try:
        push = _facade._run_git(["push", *options, "--", destination, f"{sha}:refs/heads/{branch}"], cwd=cwd, timeout=120)
    except subprocess.TimeoutExpired as exc:  # its text repeats the command, destination included
        return Pushed(f"git push failed: timed out after {exc.timeout} seconds")
    except (OSError, subprocess.SubprocessError) as exc:
        return Pushed(f"git push failed: {exc}", refused=isinstance(exc, OSError))  # Git was never started
    if push.returncode != 0:
        return Pushed(git_err(push, "push").replace(destination, remote),
                      refused=core.push_refused(push.returncode, f"{push.stdout or ''}\n{push.stderr or ''}"))
    return Pushed(None, push.stdout or "")


def observe_base(entry: Mapping[str, Any], cwd: Path, remote: str, base: str) -> tuple[str, Optional[str], Optional[str]]:
    """``(state, commit, destination)`` of ``refs/heads/<base>`` on the push destination right now. Read-only, bounded and
    never interactive; every failure is ``unknown``. Nothing is recorded."""
    state, sha, destination = core.UNKNOWN, None, None
    try:
        destination = push_destination(entry, cwd, remote)
        if destination is not None:
            state, sha = lookup_remote_branch(cwd, destination, base, LOOKUP_TIMEOUT_S)
    except _GIT_ERRORS:
        pass
    return state, sha, destination


def check_base(entry: Mapping[str, Any], cwd: Path, remote: str, base: str) -> tuple[str, Optional[str]]:
    """``(state, destination)`` of `observe_base`, recorded for the `/v2` reads."""
    started_ms = int(time.time() * 1000)
    state, sha, destination = observe_base(entry, cwd, remote, base)
    record_remote_base(base_target(entry, remote, base), state, started_ms, sha)
    return state, destination


def recheck_base(target: Mapping[str, Any]) -> None:
    """`check_base` of a `base_target` or `fork_target` read earlier; nothing when the Repository is registered
    differently since (the next read names its current target)."""
    started_ms, entry = int(time.time() * 1000), get_repo(target["repo"])
    if entry is None or base_target(entry, target["remote"], target["base"]) != dict(target):
        _recheck_fork(target, started_ms)
        return
    cwd = entry_checkout(entry)
    if cwd is None:
        record_remote_base(target, core.UNKNOWN, started_ms)
    else:
        check_base(entry, cwd, target["remote"], target["base"])


def _recheck_fork(target: Mapping[str, Any], started_ms: int) -> None:
    """Observe an integration branch on its fork. One seen there is first recorded in the Trail, because a publication
    creates only a branch that nobody ever saw; when that fails, the observation stays ``unknown``. The fork's default branch
    is recorded with it: no delivery may use that one, nor run while it cannot be read."""
    for slug, entry in list_repos().items():
        try:
            if not isinstance(entry, Mapping) or fork_target(entry, target["base"]) != dict(target):
                continue
        except ValueError:  # another Repository's malformed registration
            continue
        cwd, state, sha, default = entry_checkout(entry), core.UNKNOWN, None, None
        if cwd is not None:
            state, sha, _ = observe_base({**entry, "repo": target["repo"]}, cwd, target["remote"], target["base"])
            with suppress(IntegrationRefused):
                default = read_fork_default(entry)
        fork = {k: target[k] for k in ("forge", "host", "remote", "repo")}
        if sha is not None and not record_sighting(repo_slug=str(slug), branch=target["base"], fork=fork, sha=sha):
            state, sha = core.UNKNOWN, None
        record_remote_base(target, state, started_ms, sha, default)
        return


def contained_commits(entry: Mapping[str, Any], heads: str | frozenset[str], commits: Iterable[str]) -> frozenset[str]:
    """Those of ``commits`` that one of ``heads`` contains, from one Git call in the checkout of ``entry`` whatever their number.
    What the checkout lacks proves nothing and is not proven to be contained; the others are then asked about without it."""
    asked, cwd = frozenset(commits), entry_checkout(entry)
    tips = frozenset([heads]) if isinstance(heads, str) else heads
    if cwd is None or not asked or not tips or not all(is_full_sha(sha) for sha in (*tips, *asked)):
        return frozenset()
    outside = _rev_list(cwd, *sorted(asked), *(f"^{tip}" for tip in sorted(tips)))
    if outside is None and (known := present_commits(entry, tips | asked)) != tips | asked:
        asked, tips = asked & known, tips & known
        outside = _rev_list(cwd, *sorted(asked), *(f"^{tip}" for tip in sorted(tips))) if asked and tips else None
    return frozenset() if outside is None else asked - outside


def present_commits(entry: Mapping[str, Any], commits: Iterable[str]) -> frozenset[str]:
    """Those of ``commits`` that the checkout of ``entry`` has, from one Git call."""
    asked, cwd = frozenset(sha for sha in commits if is_full_sha(sha)), entry_checkout(entry)
    if cwd is None or not asked:
        return frozenset()
    return asked & (_rev_list(cwd, "--no-walk", "--ignore-missing", *sorted(asked)) or frozenset())


def _rev_list(cwd: Path, *args: str) -> Optional[frozenset[str]]:
    try:
        proc = _facade._run_git_ro(["--no-replace-objects", "rev-list", *args, "--"], cwd=cwd)
    except _GIT_ERRORS:
        return None
    return frozenset((proc.stdout or "").split()) if proc.returncode == 0 else None
