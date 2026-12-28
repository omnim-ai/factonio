"""Atomic observations of remote base branches (outside `trail.db`): one file per exact target under
`<root HERMES_HOME>/plugin-data/factonio/publish-bases/`, written by the live Publish check and the background refresh,
read by the `/v2` Workstream reads. A target is ``{forge, host, repo, checkout, remote, base}``: the same branch name
on another Repository, host, checkout or remote is another observation. What a state means is decided by
`repos.publish_rules`.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path
from ..foundation.validators import is_full_sha
from .live_progress import atomic_write_json, read_regular_json, real_dir

TARGET_KEYS: tuple[str, ...] = ("forge", "host", "repo", "checkout", "remote", "base")
STATES = frozenset({"present", "missing", "unknown"})
KEEP_S = 86_400  # an older observation is long expired: dropped on the next write
_NAME_RE = re.compile(r"[0-9a-f]{64}\.json")

Observation = dict[str, Any]


def base_key(target: Mapping[str, Any]) -> str:
    """The SHA-256 file key of one exact target (pure)."""
    return hashlib.sha256(json.dumps([target[k] for k in TARGET_KEYS]).encode("utf-8")).hexdigest()


def remote_bases_dir() -> Path:
    """The observation directory (never created by a read)."""
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "publish-bases"


def _load(path: Path) -> Optional[Observation]:
    raw = read_regular_json(path)
    state = raw.get("state") if isinstance(raw, dict) else None
    if not isinstance(raw, dict) or not isinstance(state, str) or state not in STATES or type(raw.get("started_ms")) is not int:
        return None
    sha, default = raw.get("sha"), raw.get("fork_default")
    return {"state": state, "started_ms": raw["started_ms"], "sha": sha if state == "present" and is_full_sha(sha) else None,
            "fork_default": default if isinstance(default, str) and default.strip() else None}


def read_remote_bases() -> dict[str, Observation]:
    """Every stored observation ``{state, started_ms, sha, fork_default}`` by `base_key` (``sha``: the commit seen;
    ``fork_default``: the default branch the integration fork had then; each ``None`` when not recorded); corrupt or irregular
    files are skipped."""
    directory = remote_bases_dir()
    if not real_dir(directory):
        return {}
    try:
        names = [n for n in os.listdir(directory) if _NAME_RE.fullmatch(n)]
    except OSError:
        return {}
    return {n[:-5]: found for n in names if (found := _load(directory / n)) is not None}


def record_remote_base(target: Mapping[str, Any], state: str, started_ms: int, sha: Optional[str] = None,
                       fork_default: Optional[str] = None) -> bool:
    """Store what a check begun at ``started_ms`` observed, unless a check begun later is already stored (a late
    result never replaces a newer one, in this process or another). ``False`` when it was not stored."""
    if state not in STATES:
        raise ValueError(f"state must be one of {', '.join(sorted(STATES))}; got {state!r}")
    directory, key = remote_bases_dir(), base_key(target)
    try:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(directory.with_name("publish-bases.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            held, now_ms = _load(directory / f"{key}.json"), int(time.time() * 1000)
            if held is not None and started_ms <= held["started_ms"] <= now_ms \
                    and (started_ms < held["started_ms"] or state == "present"):
                return False
            atomic_write_json(directory, f"{key}.json", {"state": state, "started_ms": started_ms, "sha": sha,
                                                         "fork_default": fork_default}, prefix=".base-")
            _prune(directory, now_ms / 1000 - KEEP_S)
        finally:
            os.close(fd)
    except OSError:
        return False
    return True


def _prune(directory: Path, before: float) -> None:
    for name in os.listdir(directory):
        with suppress(OSError):
            if os.lstat(directory / name).st_mtime < before:
                os.unlink(directory / name)
