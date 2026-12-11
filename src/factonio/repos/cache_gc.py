"""Read-only status and owner-only pruning of the persistent caches and throwaway checkouts below ``<P>``
(``<root HERMES_HOME>/plugin-data/factonio``).

``caches/<id>/`` (`runtime.cache_root_path`) holds ``.inuse.lock`` (shared-``flock``ed by every `cache_root_scope`),
``slot-<n>.lock``, the ``cache_env`` tool cache directories and the ``deps/`` snapshot store (`dep_snapshot`).
``work/`` (`work_root`) holds ``<prefix>-<pid>-<random>/`` run directories, each with an owner-held ``.lock``, and
the reusable ``mv-slots/<id>/slot-<n>/`` checkout slots. An ``<id>`` is ``sha256(approval_key)[:16]``; an orphan is
one matching no registered Repository's ``repo:<slug>``.

Nothing here follows a symlink: ``<P>``, ``caches/`` and ``work/`` must be writable real directories owned by the
current uid without group/other write bits (``work/``: no group/other bits at all, as `work_root` requires), else that
area is refused. Pruning takes every lock of an entry exclusively without
blocking (a busy entry is reported and kept), renames the entry to ``caches/.trash-<random>`` /
``work/.trash-<random>`` (same filesystem) while still holding them, then removes it with `remove_temp_dir`.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional

from ..config.config import PLUGIN_ID, get_repo, get_root_hermes_home_path, in_worker_context, list_repos
from ..harness import (
    CACHE_SLOTS, INUSE_LOCK, cache_root_path, discover_harness, effective_stack_metadata, fchmod_nofollow,
    remove_temp_dir,
)
from ..harness.dep_snapshot import store_entries
from ..harness.schema import cache_env_subpaths
from ..harness.work_root import SLOT_COUNT
from .registry import RepoNotFoundError
from .worktree_size import SIZE_NOTE, human_size, logical_size

SELECTORS = ("deps", "orphans", "work", "tool_caches")
OWNER_ONLY_ERROR = ("`hermes factonio cache prune` is owner-only: run it outside the factonio worker profile and "
                    "outside any Kanban worker run (HERMES_KANBAN_TASK).")
UNSAFE_RMTREE_ERROR = "refusing cache prune: shutil.rmtree is not protected against symlink attacks on this platform"
MV_SLOTS = "mv-slots"
_ROOT_ID = re.compile(r"[0-9a-f]{16}")
_DEP_KEY = re.compile(r"[0-9a-f]{64}")
_RUN_DIR = re.compile(r"[a-z]+-[0-9]+-[a-z0-9_]+")
_TRASH = ".trash-"


class Candidate(NamedTuple):
    """One prunable entry: its selector ``kind``, owning Repository slug (or None), display ``name``, path, the
    lock files that must all be held exclusively before it goes, and files unlinked with it."""

    kind: str
    repo: Optional[str]
    name: str
    path: Path
    locks: tuple[Path, ...] = ()
    leftovers: tuple[Path, ...] = ()
    dir_locks: tuple[Path, ...] = ()


def plugin_data_dir() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID


def _safe_dir(path: Path, forbidden: int = 0o022) -> bool:
    """Whether ``path`` (``lstat``, never followed) is a real directory owned by the current uid, with none of the
    ``forbidden`` mode bits, that the user can write and enter."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & forbidden
            and os.access(path, os.W_OK | os.X_OK))


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _names(path: Path) -> list[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def area(name: str) -> tuple[Path, Optional[str]]:
    """``(<P>/<name>, refusal)``: a refusal unless ``<P>`` is absent or `_safe_dir`, and the area is absent or
    `_safe_dir` too (``work/`` with no group/other bits at all)."""
    path = plugin_data_dir() / name
    forbidden = 0o077 if name == "work" else 0o022
    if all(not os.path.lexists(p) or _safe_dir(p, bits) for p, bits in ((path.parent, 0o022), (path, forbidden))):
        return path, None
    return path, (f"{name}/ (or plugin-data/factonio/) is a symlink, not a directory, owned by another user, not "
                  "writable or open to group/other; refusing it")


def _inode(path: Path) -> Optional[tuple[int, int]]:
    """``(st_dev, st_ino)`` of ``path`` itself (``lstat``, never followed), None when it cannot be read."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _flock_at(fd: int, path: Path) -> bool:
    """Whether a non-blocking exclusive ``flock`` on ``fd`` succeeded while ``fd`` is still the inode at ``path``:
    a lock file or directory unlinked or replaced since it was opened protects nothing that now lives there."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    st = os.fstat(fd)
    return _inode(path) == (st.st_dev, st.st_ino)


def _hold(stack: contextlib.ExitStack, path: Path, create: bool) -> bool:
    """Whether this call now holds (until ``stack`` closes) a non-blocking exclusive ``flock`` (`_flock_at`) on
    ``path`` (opened ``O_NOFOLLOW``, created ``0600`` when ``create``). A lock file that does not exist (``create``
    false) has no holder; one held by another process, replaced or that cannot be opened is busy (fail closed)."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (os.O_CREAT if create else 0), 0o600)
    except FileNotFoundError:
        return not create
    except OSError:
        return False
    stack.callback(os.close, fd)
    return _flock_at(fd, path)


def _hold_dir(stack: contextlib.ExitStack, path: Path) -> bool:
    """`_hold` for a directory a holder ``flock``s itself (an ``mv-slots`` ``slot-<n>/``): opened ``O_DIRECTORY |
    O_NOFOLLOW`` and never created; an absent one has no holder, one that cannot be opened is busy."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    stack.callback(os.close, fd)
    return _flock_at(fd, path)


def _hold_all(stack: contextlib.ExitStack, cand: Candidate, create: bool) -> bool:
    """Whether every lock file and locked directory of ``cand`` is now held (until ``stack`` closes)."""
    return all(_hold(stack, lock, create) for lock in cand.locks) and all(_hold_dir(stack, d) for d in cand.dir_locks)


def is_busy(locks: Iterable[Path]) -> bool:
    """Whether any of ``locks`` is held by another process (probed without creating anything)."""
    with contextlib.ExitStack() as stack:
        return not all(_hold(stack, lock, create=False) for lock in locks)


def _root_id(slug: str) -> str:
    return cache_root_path(get_root_hermes_home_path(), f"repo:{slug}").name


def _repo_ids(entries: Iterable[tuple[str, dict[str, Any]]]) -> list[tuple[str, str]]:
    return [(slug, _root_id(slug)) for slug, _ in entries]


def registered_repos(repo_spec: Optional[str] = None) -> list[tuple[str, dict[str, Any]]]:
    """``(slug, entry)`` of ``repo_spec`` (`RepoNotFoundError` unless registered), else of every registered
    Repository."""
    if repo_spec:
        entry = get_repo(repo_spec)
        if entry is None:
            raise RepoNotFoundError(f"Repository {repo_spec!r} is not registered")
        return [(str(entry["slug"]), entry)]
    return [(str(info.get("slug") or slug), info) for slug, info in sorted(list_repos().items())
            if isinstance(info, dict)]


# --- candidates per selector ----------------------------------------------------------------------------------------

def _trash(base: Path, kind: str) -> list[Candidate]:
    return [Candidate(kind, None, name, base / name) for name in _names(base)
            if name.startswith(_TRASH) and _is_dir(base / name)]


def _root_locks(root: Path) -> tuple[Path, ...]:
    """Every lock a user of the cache root ``root`` may hold: `INUSE_LOCK` and each ``slot-<n>.lock``."""
    return (root / INUSE_LOCK, *(root / f"slot-{n}.lock" for n in range(CACHE_SLOTS)))


def _orphans(caches: Path, repos: list[tuple[str, str]], known: set[str]) -> list[Candidate]:
    roots = [Candidate("orphans", None, name, caches / name,
                       _root_locks(caches / name) + ((caches / name / "deps" / ".store.lock",)
                                                     if _safe_dir(caches / name / "deps") else ()))
             for name in _names(caches) if _ROOT_ID.fullmatch(name) and name not in known and _is_dir(caches / name)]
    return roots + _trash(caches, "orphans")


def _tool_caches(caches: Path, repos: list[tuple[str, str]], known: set[str]) -> list[Candidate]:
    out = []
    for slug, root_id in repos:
        root = caches / root_id
        if _safe_dir(root):
            out += [Candidate("tool_caches", slug, name, root / name, _root_locks(root))
                    for name in _names(root) if name != "deps" and _is_dir(root / name)]
    return out


def _deps(caches: Path, repos: list[tuple[str, str]], known: set[str]) -> list[Candidate]:
    out = []
    for slug, root_id in repos:
        deps = caches / root_id / "deps"
        if _safe_dir(deps.parent) and _safe_dir(deps):
            out += [_dep_candidate(slug, deps, name) for name in _names(deps)
                    if (_DEP_KEY.fullmatch(name) or name.startswith(".tmp-")) and _is_dir(deps / name)]
    return out


def _dep_candidate(slug: str, deps: Path, name: str) -> Candidate:
    """A sealed entry (also under its own ``<key>.lock``, dropped with its ``.used`` stamp) or a ``.tmp-`` staging
    leftover, each under the root's `INUSE_LOCK` (taken first, as `cache_root_scope` does) and the store lock: no
    seal is running then, nor a ``cache_env`` tool cache that may resolve below ``deps/<name>``."""
    locks = (deps.parent / INUSE_LOCK, deps / ".store.lock")
    if name.startswith(".tmp-"):
        return Candidate("deps", slug, name, deps / name, locks)
    lock = deps / f"{name}.lock"
    return Candidate("deps", slug, name, deps / name, (*locks, lock), (deps / f"{name}.used", lock))


def _work(work: Path, repos: list[tuple[str, str]], known: set[str]) -> list[Candidate]:
    runs = [Candidate("work", None, name, work / name, (work / f"{name}.lock",), (work / f"{name}.lock",))
            for name in _names(work) if _RUN_DIR.fullmatch(name) and _is_dir(work / name)]
    slots = work / MV_SLOTS
    keyed = [Candidate("work", None, f"{MV_SLOTS}/{name}", slots / name,
                       tuple(slots / name / f"slot-{n}.lock" for n in range(SLOT_COUNT)),
                       dir_locks=tuple(slots / name / f"slot-{n}" for n in range(SLOT_COUNT)))
             for name in (_names(slots) if _safe_dir(slots) else [])
             if _ROOT_ID.fullmatch(name) and name not in known and _is_dir(slots / name)]
    return runs + keyed + _trash(work, "work")


_CANDIDATES: dict[str, Callable[[Path, list[tuple[str, str]], set[str]], list[Candidate]]] = {
    "deps": _deps, "orphans": _orphans, "work": _work, "tool_caches": _tool_caches,
}


def _measured(path: Path) -> dict[str, Any]:
    size = logical_size(path)
    total = size.local + size.regenerable
    return {"bytes": total, "human": human_size(total), "exact": size.exact}


# --- status ---------------------------------------------------------------------------------------------------------

def _iso(ts: Optional[float]) -> Optional[str]:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _cache_env_dirs(entry: dict[str, Any]) -> dict[str, list[str]]:
    """``{top-level cache directory: [cache_env names resolving below it]}`` of the Repository's effective
    ``cache_env`` (read-only manifest discovery; ``{}`` when it cannot be read or is invalid)."""
    try:
        manifest = discover_harness(str(entry.get("path") or ""))["manifest"]
        subpaths = cache_env_subpaths(effective_stack_metadata(manifest)["cache_env"])
    except (OSError, ValueError, TypeError):
        return {}
    out: dict[str, list[str]] = {}
    for key, rel in sorted(subpaths.items()):
        out.setdefault(rel.split("/")[0], []).append(key)
    return out


def _deps_status(deps: Path, usable: bool) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    if usable and _safe_dir(deps):
        with contextlib.suppress(OSError):
            entries = store_entries(deps)
    total = sum(int(e["bytes"]) for e in entries)
    return {"count": len(entries), "bytes": total, "human": human_size(total),
            "last_used": _iso(max((float(e["last_used"]) for e in entries), default=None))}


def _slot_busy(base: Path, n: int, dir_locks: bool) -> bool:
    """Whether slot ``n`` of ``base`` is held: its ``slot-<n>.lock`` or (``dir_locks``, an ``mv-slots`` key) its
    ``slot-<n>/`` directory (probed without creating either)."""
    with contextlib.ExitStack() as stack:
        return not (_hold(stack, base / f"slot-{n}.lock", create=False)
                    and (not dir_locks or _hold_dir(stack, base / f"slot-{n}")))


def _busy_slots(base: Path, count: int, usable: bool, dir_locks: bool = False) -> list[int]:
    return [n for n in range(count) if _slot_busy(base, n, dir_locks)] if usable and _safe_dir(base) else []


def _repo_status(slug: str, entry: dict[str, Any], root_id: str, caches: Optional[Path],
                 work: Optional[Path]) -> dict[str, Any]:
    """One Repository's cache root (``caches`` / ``work`` are None when refused): nothing below a refused area or an
    unusable root is read."""
    root = (caches or Path()) / root_id
    usable = caches is not None and _safe_dir(root)
    slots = (work or Path()) / MV_SLOTS
    keys = _cache_env_dirs(entry) if usable else {}
    return {
        "slug": slug, "repo": entry.get("repo"),
        "cache_root": {"id": root_id, "exists": caches is not None and os.path.lexists(root), "usable": usable,
                       "in_use": usable and is_busy([root / INUSE_LOCK])},
        "cache_env": [{"name": name, "keys": keys.get(name, []), **_measured(root / name)}
                      for name in (_names(root) if usable else []) if name != "deps" and _is_dir(root / name)],
        "deps": _deps_status(root / "deps", usable),
        "busy_slots": {"cache": _busy_slots(root, CACHE_SLOTS, usable),
                       "mv": _busy_slots(slots / root_id, SLOT_COUNT, work is not None and _safe_dir(slots),
                                         dir_locks=True)},
    }


def cache_status(repo_spec: Optional[str] = None) -> dict[str, Any]:
    """Strictly read-only report of the persistent caches per Repository (cache root id, whether it is usable and in
    use, logical bytes per ``cache_env`` directory, dependency snapshots, busy cache / checkout slots) plus orphan
    cache roots and stale ``work/`` entries (both with their busy flag). A refused ``caches/`` or ``work/`` is
    reported (``ok`` false) and never read."""
    repos = registered_repos(repo_spec)
    known = {root_id for _, root_id in _repo_ids(registered_repos())}
    caches, caches_err = area("caches")
    work, work_err = area("work")
    ids = _repo_ids(repos)
    return {
        "ok": caches_err is None and work_err is None, "size_basis": "logical", "note": SIZE_NOTE,
        "caches": {"usable": caches_err is None, "error": caches_err,
                   "orphans": [] if caches_err else _flagged(_orphans(caches, ids, known))},
        "work": {"usable": work_err is None, "error": work_err,
                 "stale": [] if work_err else [c for c in _flagged(_work(work, ids, known)) if not c["busy"]]},
        "repos": [_repo_status(slug, entry, _root_id(slug), None if caches_err else caches, None if work_err else work)
                  for slug, entry in repos],
    }


def _busy(cand: Candidate) -> bool:
    with contextlib.ExitStack() as stack:
        return not _hold_all(stack, cand, create=False)


def _flagged(candidates: list[Candidate]) -> list[dict[str, Any]]:
    return [{"name": c.name, "busy": _busy(c), **_measured(c.path)} for c in candidates]


# --- prune ----------------------------------------------------------------------------------------------------------

class _Prune:
    """One prune run's outcome; removal of the renamed-away entries happens after their locks are released."""

    def __init__(self, dry_run: bool) -> None:
        self.dry_run = dry_run
        self.removed: list[dict[str, Any]] = []
        self.busy: list[dict[str, Any]] = []
        self.errors: list[dict[str, Any]] = []
        self.trash: list[tuple[dict[str, Any], Path]] = []

    def take(self, cand: Candidate, base: Path) -> None:
        """Rename ``cand`` into ``base/.trash-<random>`` once every one of its locks is held exclusively (else it is
        ``busy`` and kept, as is one replaced meanwhile; one already gone is skipped), unlinking its leftovers while
        still holding them; a dry run only reports it. A ``.trash-<random>`` this run staged itself (``--deps`` then ``--orphans``) is skipped, never counted twice."""
        inode = _inode(cand.path)
        if inode is None or any(cand.path == aside for _, aside in self.trash):
            return
        item: dict[str, Any] = {"kind": cand.kind, "repo": cand.repo, "name": cand.name, **_measured(cand.path)}
        with contextlib.ExitStack() as stack:  # held only around the rename: a waiting `cache_root_scope` blocks
            if not _hold_all(stack, cand, create=not self.dry_run) or _inode(cand.path) != inode:
                self.busy.append(item)
                return
            if not self.dry_run and not self._move(item, cand, base):
                return
        self.removed.append(item)

    def _move(self, item: dict[str, Any], cand: Candidate, base: Path) -> bool:
        """Rename ``cand`` into ``base/.trash-<random>`` (then queued for removal) and unlink its leftovers; False
        (an error recorded) when the rename failed and it stays. A leftover that cannot go is an error too."""
        aside = base / f"{_TRASH}{secrets.token_hex(8)}"
        try:
            if _is_dir(cand.path):  # moving a directory to a new parent needs its own write bit (a 0500 container)
                fchmod_nofollow(cand.path, "", 0o700, directory=True, add=True)
            os.rename(cand.path, aside)
        except OSError as exc:
            self.errors.append({**item, "error": exc.strerror or type(exc).__name__})
            return False
        self.trash.append((item, aside))
        for leftover in cand.leftovers:
            try:
                os.unlink(leftover)
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.errors.append({**item, "error": f"renamed to {aside.name}; {leftover.name} could not be "
                                                    f"removed: {exc.strerror or type(exc).__name__}"})
        return True

    def finish(self) -> None:
        for item, aside in self.trash:
            if not remove_temp_dir(aside):
                self.errors.append({**item, "error": f"renamed to {aside.name} but could not be removed"})


def prune_caches(repo_spec: Optional[str], selectors: Iterable[str], *, dry_run: bool = False) -> dict[str, Any]:
    """Owner-only (``ValueError`` in worker context): remove the ``selectors`` (`SELECTORS`) entries whose locks can
    all be taken exclusively without blocking: ``deps`` snapshots and ``tool_caches`` (``cache_env`` directories) of
    ``repo_spec`` (default: every registered Repository), ``orphans`` cache roots and ``work`` stale run directories /
    unregistered ``mv-slots`` (both global), each area's leftover ``.trash-*`` included. ``dry_run`` reports what would
    go and creates, renames or removes nothing. A refused ``caches/`` or ``work/`` is an error, untouched."""
    if in_worker_context():
        raise ValueError(OWNER_ONLY_ERROR)
    wanted = set(selectors)
    chosen = [s for s in SELECTORS if s in wanted]
    if not chosen:
        raise ValueError(f"cache prune needs at least one selector: {', '.join(SELECTORS)}")
    if not getattr(shutil.rmtree, "avoids_symlink_attacks", False):
        raise ValueError(UNSAFE_RMTREE_ERROR)
    ids = _repo_ids(registered_repos(repo_spec))
    known = {root_id for _, root_id in _repo_ids(registered_repos())}
    job = _Prune(dry_run)
    for selector in chosen:
        base, err = area("work" if selector == "work" else "caches")
        if err:
            job.errors.append({"kind": selector, "repo": None, "name": base.name, "error": err})
            continue
        for cand in _CANDIDATES[selector](base, ids, known):
            job.take(cand, base)
    job.finish()
    reclaimed = sum(int(item["bytes"]) for item in job.removed)
    return {"ok": not job.errors, "dry_run": dry_run, "selectors": chosen, "removed": job.removed, "busy": job.busy,
            "errors": job.errors, "reclaimed_bytes": reclaimed, "reclaimed_human": human_size(reclaimed),
            "reclaimed_exact": all(item["exact"] for item in job.removed), "size_basis": "logical"}
