"""Logical worktree sizes and the built-in regenerable path list."""

from __future__ import annotations

import fnmatch
import os
import stat
import time
from pathlib import Path
from typing import Callable, NamedTuple, Optional, Sequence

from ..foundation.validators import validate_full_sha
from ..harness.schema import pruned_path_filter


# Ignored paths that tooling regenerates on demand. Any other ignored file (``.env``, local
# databases, data dumps) is unique local data and holds the worktree like a tracked edit.
# Only consulted for ignored (``!!``) entries, so a tracked ``uv.lock`` edit still holds.
_REGENERABLE_IGNORED_DIRS: tuple[str, ...] = (
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv", "venv",
    "build", "dist", ".tox", ".eggs", "*.egg-info",
    "target", ".next", ".nuxt", ".turbo", ".gradle", ".kotlin", ".svelte-kit", ".parcel-cache", ".cache",
    "coverage", "htmlcov", ".nox", ".zig-cache", "zig-out", ".dart_tool", ".angular", ".vite",
)
_REGENERABLE_IGNORED_FILES: tuple[str, ...] = (
    "*.pyc", ".coverage", ".DS_Store", "uv.lock", "*.tsbuildinfo", ".eslintcache", ".stylelintcache",
)


def human_size(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes)))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"


SIZE_MAX_ENTRIES = 250_000
SIZE_MAX_SECONDS = 3.0
SIZE_NOTE = ("sizes are logical (apparent) bytes; copy-on-write clones (btrfs/XFS/APFS) and hardlinks may share "
             "physical extents")


class SizeReport(NamedTuple):
    """Logical bytes below a directory: outside / inside regenerable directories, and whether the walk read everything
    within its budget (``False``: both are lower bounds)."""

    local: int
    regenerable: int
    exact: bool


class _SizeWalk:
    """The running totals and budget of one `logical_size` walk."""

    def __init__(self, is_regenerable: Callable[[str], bool], max_entries: int, max_seconds: float,
                 clock: Callable[[], float]) -> None:
        self.is_regenerable, self.max_entries, self.clock = is_regenerable, max_entries, clock
        self.deadline = clock() + max_seconds
        self.entries, self.totals, self.exact, self.spent = 0, [0, 0], True, False
        self.seen: set[tuple[int, int]] = set()

    def add(self, entry: os.DirEntry[str], rel: str, regen: int, stack: list[tuple[str, str, int]]) -> bool:
        """Count ``entry`` (queueing a directory); False once the budget is spent. The totals become lower bounds
        (``exact`` false) then and when ``entry`` cannot be ``lstat``ed."""
        if self.out_of_budget(1):
            return False
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            self.exact = False
            return True
        if stat.S_ISDIR(st.st_mode):
            child = f"{rel}/{entry.name}" if rel else entry.name
            stack.append((entry.path, child, regen or int(self.is_regenerable(child))))
        elif st.st_nlink <= 1 or self._first_link(st):
            self.totals[regen] += st.st_size
        return True

    def out_of_budget(self, entries: int = 0) -> bool:
        """Count ``entries`` more; whether the entry or time budget is spent (``exact`` false from then on)."""
        self.entries += entries
        if self.entries > self.max_entries or self.clock() > self.deadline:
            self.exact, self.spent = False, True
        return self.spent

    def _first_link(self, st: os.stat_result) -> bool:
        ident = (st.st_dev, st.st_ino)
        first = ident not in self.seen
        self.seen.add(ident)
        return first


def logical_size(path: Path, is_regenerable: Callable[[str], bool] = lambda rel: False, *,
                 max_entries: int = SIZE_MAX_ENTRIES, max_seconds: float = SIZE_MAX_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> SizeReport:
    """Iterative ``scandir`` walk (never following a symlink) summing every non-directory's ``st_size``; an inode
    with ``st_nlink > 1`` counts once. A directory whose ``/``-separated relative path ``is_regenerable`` (and all
    below it) counts as regenerable. Stops after ``max_entries`` entries or ``max_seconds`` of ``clock``; an unreadable
    directory or entry is skipped and makes the report inexact."""
    walk = _SizeWalk(is_regenerable, max_entries, max_seconds, clock)
    walk.exact = _is_real_dir(path)  # a symlinked root is never walked
    stack: list[tuple[str, str, int]] = [(str(path), "", 0)] if walk.exact else []
    while stack and not walk.out_of_budget():
        current, rel, regen = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if not walk.add(entry, rel, regen, stack):
                        break
        except OSError:
            walk.exact = False
    return SizeReport(walk.totals[0], walk.totals[1], walk.exact)


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def dir_size_bytes(path: Path, regenerable: Sequence[str] = ()) -> SizeReport:
    """`logical_size` of a worktree: a directory is regenerable when `_match_regenerable_ignored` accepts its name or
    the Repository's effective ``regenerable_dirs`` (`pruned_path_filter`) cover it."""
    pruned = pruned_path_filter((), regenerable)
    return logical_size(path, lambda rel: match_regenerable_ignored(rel + "/") is not None or pruned(rel + "/"))


def full_sha(value: Optional[str]) -> Optional[str]:
    """``value`` as a full commit id (`validate_full_sha`), else None: only one reaches ``git show`` as a revision."""
    try:
        return validate_full_sha(value, "head_sha")
    except ValueError:
        return None


def _matches_any(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def match_regenerable_ignored(rel: str) -> Optional[tuple[str, tuple[str, ...]]]:
    """Pure path classifier: ``("dir" | "file", matched_parts)`` or ``None``.

    Git reports an opaque ignored directory with a trailing "/" but an ignored symlink (even one
    pointing at a directory) without it, so directory patterns only match directory segments and
    file patterns only match a non-directory leaf (an ignored ``uv.lock/`` can hold unique data).
    """
    is_dir = rel.endswith("/")
    parts = tuple(p for p in rel.strip("/").split("/") if p)
    if not parts or any(p in (".", "..") for p in parts):
        return None
    dir_parts = parts if is_dir else parts[:-1]
    for i, part in enumerate(dir_parts):
        if _matches_any(part, _REGENERABLE_IGNORED_DIRS):
            return "dir", parts[: i + 1]
    if not is_dir and _matches_any(parts[-1], _REGENERABLE_IGNORED_FILES):
        return "file", parts
    return None
