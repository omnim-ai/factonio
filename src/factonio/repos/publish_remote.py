"""Remote side of Publish (Git shell over `repos.publish_rules`): the live lookup of the exact base branch on
the configured push destination, the lock that keeps publications of one branch apart, the push receipt and the one
SHA-pinned removal of a branch this push created.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ..config.config import file_lock, get_repo, repos_store_file
from ..foundation.validators import is_network_remote_url
from ..trail import record_remote_base
from ..trail.store import decode_evidence, query_trail_ro, resolve_db_path
from . import publish_rules as core
from .forge import entry_checkout, repo_identity
from .repo_origin import remote_names_repo
from .roster_index import repo_spellings

LOOKUP_TIMEOUT_S = 20
DELETE_TIMEOUT_S = 60

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
_GIT_ERRORS = (OSError, subprocess.SubprocessError, ValueError)  # ValueError: output that is not UTF-8


def base_target(entry: Mapping[str, Any], remote: str, base: str) -> dict[str, Any]:
    """The exact observation target (`trail.remote_bases`) of ``base`` on ``remote`` of a registered Repository;
    ``ValueError`` on a malformed stored forge or host."""
    ident = repo_identity(entry)
    return {"forge": ident.forge, "host": ident.host, "repo": ident.path.lower(), "checkout": str(entry.get("path") or ""),
            "remote": remote, "base": base}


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


_BRANCH_LOCKS: dict[str, threading.RLock] = {}
_BRANCH_LOCKS_GUARD = threading.Lock()
_FLOCKED: set[str] = set()  # read and changed only while holding the path's own lock above


@contextmanager
def publication_lock(entry: Mapping[str, Any], branch: str) -> Iterator[None]:
    """Keep other threads and processes from publishing ``branch`` of the Repository until this publication has settled
    it. Re-entrant per thread; ``OSError`` when the lock file is unusable."""
    ident = repo_identity(entry)
    name = hashlib.sha256(json.dumps([ident.forge, ident.host, ident.path.lower(), branch]).encode("utf-8")).hexdigest()
    path = repos_store_file().with_name("publish-locks") / f"{name}.lock"
    key = str(path)
    with _BRANCH_LOCKS_GUARD:
        lock = _BRANCH_LOCKS.setdefault(key, threading.RLock())
    with lock:
        if key in _FLOCKED:
            yield
            return
        with file_lock(path):
            _FLOCKED.add(key)
            try:
                yield
            finally:
                _FLOCKED.discard(key)


@dataclass(frozen=True)
class PushedBranch:
    """The receipt of one successful push, carried through Change creation."""

    entry: Mapping[str, Any]
    cwd: Path
    remote: str
    destination: str  # `push_destination` the base was checked on and the branch pushed to; never public
    branch: str
    base: str
    sha: str
    ownership: str  # `core.push_ownership`

    def _adopted_reason(self) -> Optional[str]:
        """Why a recorded publication of this exact branch and SHA may need it, else ``None``. Superseded rows count: the
        Change they opened still exists. The caller holds `publication_lock`, so no other publication can add one."""
        sql = "SELECT result, evidence_json FROM decisions WHERE decision = 'publish_change' AND repo_slug IN (?, ?, ?)"
        try:
            with closing(query_trail_ro(resolve_db_path(None))) as conn:
                rows = [(r[0], decode_evidence(r[1])) for r in conn.execute(sql, repo_spellings(self.entry))]
        except (sqlite3.Error, OSError, ValueError):
            return "the Decision Trail could not be read to rule out another publication of it"
        if any(ev.get("branch") == self.branch and ev.get("head_sha") == self.sha and core.may_have_change(result, ev)
               for result, ev in rows):
            return "another publication of the same commit may have opened a Change for it"
        return None

    def roll_back(self, creation_certain: bool) -> dict[str, str]:
        """``{status, reason}`` of the pushed branch once no Change was created: removed by one compare-and-delete at
        exactly ``sha`` when `core.retained_reason` allows it and no other publication may need it, never retried or
        forced."""
        reason = core.retained_reason(self.ownership, creation_certain) or self._adopted_reason()
        if reason is not None:
            return {"status": core.RETAINED, "reason": reason}
        ref = f"refs/heads/{self.branch}"
        try:
            if push_destination(self.entry, self.cwd, self.remote) != self.destination:
                return {"status": core.RETAINED, "reason": "the remote's push destination changed after the push"}
            proc = _facade._run_git(["push", "--porcelain", f"--force-with-lease={ref}:{self.sha}", "--", self.destination,
                                     f":{ref}"], cwd=self.cwd, timeout=DELETE_TIMEOUT_S)
        except _GIT_ERRORS:
            return {"status": core.FAILED, "reason": "the deletion did not complete"}
        if core.deletion_confirmed(proc.returncode, proc.stdout or "", self.branch):
            return {"status": core.DELETED, "reason": "this attempt created it and it was unchanged"}
        reason = "it changed after the push" if "(stale info)" in (proc.stdout or "") else "the remote did not confirm the deletion"
        return {"status": core.FAILED, "reason": reason}
