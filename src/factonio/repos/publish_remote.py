"""Remote side of Publish (Git shell over `repos.publish_rules`): the one destination a remote pushes to and the live
lookup of the exact base branch on it.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..foundation.git_cli import git_err
from ..foundation.validators import is_network_remote_url
from ..trail import record_remote_base
from . import publish_rules as core
from .forge import entry_checkout, repo_identity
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


def git_read(cwd: Path, *argv: str, absent: tuple[int, ...] = ()) -> str:
    """What Git answers, ``""`` for an exit code in ``absent`` that means "there is none". Any other failure says nothing
    about the facts, so it is an ``OSError`` and never an answer."""
    proc = _facade._run_git(list(argv), cwd=cwd, timeout=30)
    if proc.returncode and proc.returncode not in absent:
        raise OSError(git_err(proc, argv[0]))
    return "" if proc.returncode else proc.stdout or ""


def _urls(cwd: Path, remote: str, *flags: str) -> list[str]:
    return git_read(cwd, "remote", "get-url", *flags, "--all", "--", remote, absent=(2,)).splitlines()


def _rewritten(cwd: Path, url: str) -> bool:
    """Whether Git would send ``url`` elsewhere: the longest matching ``insteadOf`` / ``pushInsteadOf`` changes it."""
    found_rules = git_read(cwd, "config", "-z", "--get-regexp", r"^url\..*\.(push)?insteadof$", absent=(1,))
    rules = [row.partition("\n") for row in found_rules.split("\0") if row]
    for setting in (".insteadof", ".pushinsteadof"):
        found = [(old, key[len("url."):-len(setting)]) for key, _, old in rules
                 if key.endswith(setting) and url.startswith(old)]
        if found and (rule := max(found, key=lambda r: len(r[0])))[1] + url[len(rule[0]):] != url:
            return True
    return False


def push_destination(entry: Mapping[str, Any], cwd: Path, remote: str) -> Optional[str]:
    """The URL or path ``remote`` pushes to right now, never its name: the name follows a later configuration change.
    It may carry credentials, so it stays out of every result. ``None`` when it is ambiguous, on the network but not the
    registered Repository, or something Git would resolve once more (another remote's name, a URL it rewrites).
    ``OSError`` when Git cannot say."""
    push = _urls(cwd, remote, "--push")
    if len(push) != 1 or not push[0]:
        return None
    if is_network_remote_url(push[0]) and not remote_names_repo(push[0], repo_identity(entry)):
        return None
    return None if _urls(cwd, push[0]) or _rewritten(cwd, push[0]) else push[0]


def push_commit(cwd: Path, destination: str, remote: str, sha: str, branch: str) -> tuple[Optional[str], bool]:
    """Error and whether Git definitely refused. Never include a push URL in the result."""
    from .push_messages import push_problem
    if problem := push_problem(cwd, destination, sha, branch):
        return problem, True
    try:
        push = _facade._run_git(["push", "--", destination, f"{sha}:refs/heads/{branch}"], cwd=cwd, timeout=120)
    except subprocess.TimeoutExpired as exc:
        return f"git push failed: timed out after {exc.timeout} seconds", False
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return "git push failed before confirmation", isinstance(exc, (FileNotFoundError, PermissionError))
    if not push.returncode:
        return None, False
    return git_err(push, "push").replace(destination, remote), core.push_refused(push.returncode, push.stderr or "")


def check_base(entry: Mapping[str, Any], cwd: Path, remote: str, base: str) -> tuple[str, Optional[str]]:
    """``(state, destination)`` of ``refs/heads/<base>`` on the push destination right now, recorded for the `/v2`
    reads. Read-only, bounded and never interactive; every failure is ``unknown``."""
    started_ms, ref = int(time.time() * 1000), f"refs/heads/{base}"
    state, destination = core.UNKNOWN, None
    try:
        destination = push_destination(entry, cwd, remote)
        if destination is not None:
            proc = _facade._run_git(["ls-remote", "--exit-code", "--", destination, ref], cwd=cwd, timeout=LOOKUP_TIMEOUT_S)
            state = core.lookup_state(proc.returncode, proc.stdout or "", ref)
    except _GIT_ERRORS:
        pass
    record_remote_base(base_target(entry, remote, base), state, started_ms)
    return state, destination


def recheck_base(target: Mapping[str, Any]) -> None:
    """`check_base` of a `base_target` read earlier; nothing when the Repository is registered differently since (the
    next read names its current target)."""
    started_ms, entry = int(time.time() * 1000), get_repo(target["repo"])
    if entry is None or base_target(entry, target["remote"], target["base"]) != dict(target):
        return
    cwd = entry_checkout(entry)
    if cwd is None:
        record_remote_base(target, core.UNKNOWN, started_ms)
    else:
        check_base(entry, cwd, target["remote"], target["base"])
