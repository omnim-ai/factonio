"""Copy-on-write ``dep_cache`` snapshots: the thin shell around the pure `dep_policy`.

A setup step that a ``dep_cache`` tree matches is served from a sealed snapshot in the persistent per-approval store
``{cache_dir}/deps/`` (hit), or runs normally and is sealed afterwards (miss). Materializing and sealing use true
copy-on-write only (Linux ``FICLONE`` per regular file, macOS ``clonefile``); there is no byte-copy path anywhere in
this module, so anything that cannot be cloned falls back to running the step. Every failure fails closed: the
partial directory is removed, the step runs as usual and the receipt names a fixed `dep_policy.REASONS` code.

Store layout (``deps/`` is ``0700``): ``.store.lock`` (shared by hit / seal, exclusive by eviction), ``<key>.lock``
(shared while hydrating, exclusive while sealing), ``<key>/`` (a ``0500`` container of ``meta.json`` ``0400`` and
``tree/``, whose files and directories keep their modes plus the owner's write bits, so a hit is owner-writable as
cloned), ``<key>.used`` (its mtime is the last use), ``.tmp-<random>/`` staging and ``.cow-probe`` (4 KiB, published
through a hard link of a ``.cow-probe.<random>`` file).
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import fcntl
import hashlib
import json
import os
import platform
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Sequence, Union

from ..foundation.validators import validate_dep_cache
from .dep_policy import (
    SCHEMA_TAG, Bypass, Plan, bypass_receipt, digest, effective_trees, entry_verdict, env_digest, eviction_plan,
    normalize_dep_cache_receipt, snapshot_key, summarize_outcomes, symlink_chain_verdict,
)

FICLONE = getattr(fcntl, "FICLONE", 0x40049409)
CLONE_NOFOLLOW = 1
PROBE_BYTES = 4096
PROBE_TIMEOUT_S = 10
PROBE_MAX_OUTPUT = 128
META_MAX_BYTES = 64 * 1024
MAX_TREE_DEPTH = 256
SCAN_CHUNK = 1 << 20
# shortcut: an outside-tree inventory past this many entries refuses the seal (`step_side_effects`); raise it when
# repositories with larger ignored trees beside a cached one need seals.
MAX_INVENTORY_ENTRIES = 250_000
# shortcut: the pre-step inventory may spend at most this share of the remaining setup budget (else the step runs
# unsealed); tune it if large checkouts miss seals under tight setup timeouts.
INVENTORY_BUDGET_SHARE = 0.25
_UNSUPPORTED = frozenset({errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", errno.EOPNOTSUPP), errno.ENOSYS, errno.ENOTTY,
                          errno.EINVAL})
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# O_NONBLOCK: opening a FIFO never waits for a writer (callers reject it by fstat); regular-file reads are unchanged
_READ_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
META_KEYS = frozenset({"schema", "key", "tree", "file_count", "dir_count", "symlink_count", "logical_bytes",
                       "created_at"})
StepResult = tuple[dict[str, Any], Optional[str]]
# The symlink-safe tree remover (`mechanical_checks.remove_temp_dir`: `make_tree_writable` then `rmtree`), injected
# through the request so this module imports nothing but `dep_policy`.
Remover = Callable[[Path], bool]
Outcome = tuple[str, Optional[str]]
Failed = Optional[tuple[Optional[int], dict[str, Any], Optional[str]]]
_SKIPPED_STEP: dict[str, Any] = {"exit_code": 0, "ok": True, "timed_out": False, "stdout": "", "stderr": ""}


class DepCacheError(Exception):
    """A fail-closed dep-cache refusal carrying one fixed `dep_policy.REASONS` code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def os_reason(exc: OSError) -> str:
    """The reason code of a failed clone: ``cross_device`` (``EXDEV``), ``cow_unsupported`` (no reflink support),
    else ``cow_failed``."""
    if exc.errno == errno.EXDEV:
        return "cross_device"
    return "cow_unsupported" if exc.errno in _UNSUPPORTED else "cow_failed"


# --- copy-on-write primitives --------------------------------------------------------------------------------------

def _ficlone(src_fd: int, dst_fd: int) -> None:
    fcntl.ioctl(dst_fd, FICLONE, src_fd)


def clonefile(src: str, dst: str) -> None:
    """macOS ``clonefile(src, dst, CLONE_NOFOLLOW)`` of a file or a whole tree (`OSError` with the C ``errno``)."""
    try:
        fn = ctypes.CDLL(None, use_errno=True).clonefile
    except AttributeError:
        raise OSError(errno.ENOSYS, "clonefile is unavailable") from None
    if fn(os.fsencode(src), os.fsencode(dst), CLONE_NOFOLLOW) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _cow_platform() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    raise DepCacheError("cow_unsupported")


def _clone_regular_at(src_dir: int, dst_dir: int, name: str, st: os.stat_result, dst_name: str = "") -> None:
    """FICLONE the regular file ``name`` of ``src_dir`` (opened ``O_NOFOLLOW``) to a new ``dst_name`` (default
    ``name``, opened ``O_CREAT | O_EXCL``) of ``dst_dir``, keeping its mode and timestamps."""
    src = os.open(name, _READ_FLAGS, dir_fd=src_dir)
    try:
        dst = os.open(dst_name or name, _CREATE_FLAGS, 0o600, dir_fd=dst_dir)
        try:
            _ficlone(src, dst)
            os.fchmod(dst, stat.S_IMODE(st.st_mode))
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
        finally:
            os.close(dst)
    finally:
        os.close(src)


def _kind(mode: int) -> str:
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    return "symlink" if stat.S_ISLNK(mode) else "special"


class Tally:
    """Counts of one verified tree walk; every entry passes `dep_policy.entry_verdict`, the links together pass
    `dep_policy.symlink_chain_verdict` (`verify_chains`; `DepCacheError` otherwise) and the logical bytes stay within
    ``max_bytes`` (``size_cap``)."""

    def __init__(self, tree_rel: str, max_bytes: Optional[int]) -> None:
        self.tree_rel, self.max_bytes = tree_rel, max_bytes
        self.files = self.dirs = self.symlinks = self.bytes = 0
        self.links: dict[str, str] = {}

    def check(self, kind: str, rel: str, target: Optional[str], size: int) -> None:
        reason = entry_verdict(kind, rel, target, self.tree_rel)
        if reason is not None:
            raise DepCacheError(reason)
        if kind == "dir":
            self.dirs += 1
        elif kind == "symlink":
            self.symlinks += 1
            self.links[rel] = str(target)
        else:
            self.files += 1
            self.bytes += size
            if self.max_bytes is not None and self.bytes > self.max_bytes:
                raise DepCacheError("size_cap")

    def verify_chains(self) -> None:
        reason = symlink_chain_verdict(self.links, self.tree_rel)
        if reason is not None:
            raise DepCacheError(reason)

    def counts(self) -> dict[str, int]:
        return {"file_count": self.files, "dir_count": self.dirs, "symlink_count": self.symlinks,
                "logical_bytes": self.bytes}


def _entries(dir_fd: int) -> list[tuple[str, os.stat_result]]:
    with os.scandir(dir_fd) as it:
        return sorted((e.name, e.stat(follow_symlinks=False)) for e in it)


def _clone_dir_linux(src_dir: int, dst_dir: int, rel: str, tally: Tally, depth: int) -> None:
    if depth > MAX_TREE_DEPTH:
        raise DepCacheError("cow_failed")
    for name, st in _entries(src_dir):
        child = f"{rel}/{name}" if rel else name
        kind = _kind(st.st_mode)
        target = os.readlink(name, dir_fd=src_dir) if kind == "symlink" else None
        tally.check(kind, child, target, st.st_size)
        if kind == "file":
            _clone_regular_at(src_dir, dst_dir, name, st)
        elif kind == "symlink":
            os.symlink(str(target), name, dir_fd=dst_dir)
        else:
            os.mkdir(name, 0o700, dir_fd=dst_dir)
            with _open_dir(name, src_dir) as sub_src, _open_dir(name, dst_dir) as sub_dst:
                _clone_dir_linux(sub_src, sub_dst, child, tally, depth + 1)
                os.fchmod(sub_dst, stat.S_IMODE(st.st_mode))


@contextlib.contextmanager
def _open_dir(path: Union[str, Path], dir_fd: Optional[int] = None) -> Iterator[int]:
    fd = os.open(path, _DIR_FLAGS, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def verify_walk(dir_fd: int, rel: str, tally: Tally, depth: int = 0) -> None:
    """lstat-only walk (never following a symlink) feeding every entry below ``dir_fd`` to ``tally``."""
    if depth > MAX_TREE_DEPTH:
        raise DepCacheError("cow_failed")
    for name, st in _entries(dir_fd):
        child = f"{rel}/{name}" if rel else name
        kind = _kind(st.st_mode)
        tally.check(kind, child, os.readlink(name, dir_fd=dir_fd) if kind == "symlink" else None, st.st_size)
        if kind == "dir":
            with _open_dir(name, dir_fd) as sub:
                verify_walk(sub, child, tally, depth + 1)


def clone_tree(src: Path, dst: Path, tree_rel: str, max_bytes: Optional[int], remove: Remover) -> Tally:
    """Materialize the real directory ``src`` as the new directory ``dst`` through true copy-on-write only
    (`_cow_platform`), verifying every entry and then every symlink chain (`Tally`); ``dst`` is removed
    (``remove``) on any failure, which is re-raised."""
    tally = Tally(tree_rel, max_bytes)
    try:
        if _cow_platform() == "darwin":
            clonefile(str(src), str(dst))
            with _open_dir(dst) as top:
                verify_walk(top, "", tally)
        else:
            with _open_dir(src) as top_src:
                mode = stat.S_IMODE(os.fstat(top_src).st_mode)
                os.mkdir(dst, 0o700)
                with _open_dir(dst) as top_dst:
                    _clone_dir_linux(top_src, top_dst, "", tally, 0)
                    os.fchmod(top_dst, mode)
        tally.verify_chains()
    except BaseException:
        if os.path.lexists(dst):
            remove(dst)
        raise
    return tally


def _published_probe(store: Path) -> Path:
    """The store's ``.cow-probe`` of `PROBE_BYTES` zero bytes: written to a unique ``.cow-probe.<random>`` file and
    hard-linked into place, so concurrent cold-store runs never race on a partial probe (a losing link is dropped);
    `OSError` unless it then is a regular file of that size."""
    src = store / ".cow-probe"
    if not os.path.lexists(src):
        tmp = store / f".cow-probe.{secrets.token_hex(8)}"
        fd = os.open(tmp, _CREATE_FLAGS, 0o600)
        try:
            try:
                os.write(fd, bytes(PROBE_BYTES))
            finally:
                os.close(fd)
            with contextlib.suppress(FileExistsError):
                os.link(tmp, src)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    st = os.lstat(src)
    if not stat.S_ISREG(st.st_mode) or st.st_size != PROBE_BYTES:
        raise OSError(errno.EIO, "the dep_cache store's .cow-probe is not a 4 KiB regular file")
    return src


def probe_store_cow(store: Path, scratch: Path) -> None:
    """Clone the store's `_published_probe` to ``scratch`` (on the checkout's filesystem, removed at once):
    `DepCacheError` (`os_reason`) when copy-on-write does not work between the two."""
    try:
        src = _published_probe(store)
        if _cow_platform() == "darwin":
            clonefile(str(src), str(scratch))
        else:
            with _open_dir(src.parent) as sdir, _open_dir(scratch.parent) as ddir:
                _clone_regular_at(sdir, ddir, src.name, os.lstat(src), scratch.name)
    except OSError as exc:
        raise DepCacheError(os_reason(exc)) from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(scratch)


CowProbe = Literal["supported", "unsupported", "cross_device", "unknown"]
_COW_PROBE_VERDICTS: dict[str, CowProbe] = {"cross_device": "cross_device", "cow_unsupported": "unsupported"}


def _open_owned_dir(name: Union[str, Path], dir_fd: Optional[int], forbidden_bits: int) -> int:
    """A descriptor of the directory ``name`` (``O_NOFOLLOW``), `PermissionError` unless its ``fstat`` shows the
    current uid and none of ``forbidden_bits``: the checked inode is the one held."""
    fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    st = os.fstat(fd)
    if st.st_uid != os.getuid() or st.st_mode & forbidden_bits:
        os.close(fd)
        raise PermissionError(errno.EACCES, "not a private owned directory")
    return fd


@contextlib.contextmanager
def _owned_chain(root: Path, anchor: Optional[Path]) -> Iterator[int]:
    """A verified descriptor of ``root``: without ``anchor`` ``root`` itself is private (no group/other bits); with
    it ``anchor`` has no group/other write bits and every component below it, walked one ``openat`` at a time with
    ``O_NOFOLLOW``, is private, so no ancestor symlink or loose directory is ever traversed. `ValueError` when
    ``root`` is not strictly below ``anchor``."""
    parts = () if anchor is None else root.relative_to(anchor).parts
    if anchor is not None and (not parts or ".." in parts):
        raise ValueError("probe root is not below its anchor")
    fd = _open_owned_dir(root if anchor is None else anchor, None, 0o022 if parts else 0o077)
    try:
        for part in parts:
            parent, fd = fd, -1
            try:
                fd = _open_owned_dir(part, parent, 0o077)
            finally:
                os.close(parent)
        yield fd
    finally:
        if fd >= 0:
            os.close(fd)


def _probe_at(src_dir: int, dst_dir: int, cache_root: Path, work_root: Path) -> CowProbe:
    name = f".factonio-cow-probe-{secrets.token_hex(8)}"
    try:
        try:
            fd = os.open(name, _CREATE_FLAGS, 0o600, dir_fd=src_dir)
            try:
                os.write(fd, bytes(PROBE_BYTES))
            finally:
                os.close(fd)
            if _cow_platform() == "darwin":
                # shortcut: clonefile re-resolves the paths, safe only because every verified component is
                # owner-only (just this uid could swap one); move to clonefileat once a macOS runner exists.
                clonefile(str(cache_root / name), str(work_root / name))
            else:
                _clone_regular_at(src_dir, dst_dir, name, os.lstat(name, dir_fd=src_dir))
            return "supported"
        finally:
            for dir_fd in (src_dir, dst_dir):
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=dir_fd)
    except DepCacheError:
        return "unsupported"
    except OSError as exc:
        return _COW_PROBE_VERDICTS.get(os_reason(exc), "unknown")


def probe_cow(work_root: Path, cache_root: Path, anchor: Optional[Path] = None) -> CowProbe:
    """Whether a copy-on-write clone works from ``cache_root`` (``{cache_dir}``) to ``work_root`` (``<P>/work``): one
    `PROBE_BYTES` file created in ``cache_root`` and cloned to ``work_root`` through `_owned_chain` descriptors
    (walked from ``anchor``, ``<P>``, when given), both probe files removed whatever happens. A root or component
    absent, a symlink, foreign or too loose: ``unknown`` with nothing written. A failed clone maps through
    `os_reason`; no CoW on this platform is ``unsupported``."""
    with contextlib.ExitStack() as stack:
        try:
            src_dir, dst_dir = (stack.enter_context(_owned_chain(r, anchor)) for r in (cache_root, work_root))
        except (OSError, ValueError):
            return "unknown"
        return _probe_at(src_dir, dst_dir, cache_root, work_root)


# --- verification of a staged snapshot ------------------------------------------------------------------------------

def path_spellings(root: Path) -> list[str]:
    """Every spelling of the checkout path a dependency tree could bake in: as given, its realpath and the macOS
    ``/private`` alias of either."""
    out: list[str] = []
    for path in (str(root), os.path.realpath(root)):
        out.append(path)
        out.append(path[len("/private"):] if path.startswith("/private/") else "/private" + path)
    return list(dict.fromkeys(p for p in out if len(p) > 1))


def case_insensitive(path: Path) -> bool:
    """Whether ``path``'s volume folds case: its case-swapped spelling names the same directory."""
    swapped = str(path).swapcase()
    if swapped == str(path):
        return False
    try:
        return os.path.samestat(os.stat(path), os.stat(swapped))
    except OSError:
        return False


def _file_has(dir_fd: int, name: str, needles: Sequence[bytes], fold: bool) -> bool:
    keep = max(len(n) for n in needles) - 1
    fd = os.open(name, _READ_FLAGS, dir_fd=dir_fd)
    try:
        tail = b""
        while chunk := os.read(fd, SCAN_CHUNK):
            window = tail + (chunk.lower() if fold else chunk)
            if any(n in window for n in needles):
                return True
            tail = window[-keep:] if keep else b""
    finally:
        os.close(fd)
    return False


def grant_owner_write(dir_fd: int) -> None:
    """Add the owner's read/write bits to every regular file and read/write/search bits to every directory below the
    staged ``dir_fd`` (already verified and bounded by `clone_tree`), so every hydrated tree is owner-writable as
    cloned, with no chmod walk on a hit."""
    for name, st in _entries(dir_fd):
        if stat.S_ISREG(st.st_mode):
            os.chmod(name, stat.S_IMODE(st.st_mode) | stat.S_IRUSR | stat.S_IWUSR, dir_fd=dir_fd)
        elif stat.S_ISDIR(st.st_mode):
            os.chmod(name, stat.S_IMODE(st.st_mode) | stat.S_IRWXU, dir_fd=dir_fd)
            with _open_dir(name, dir_fd) as sub:
                grant_owner_write(sub)


def scan_baked(dir_fd: int, needles: Sequence[bytes], fold: bool, depth: int = 0) -> None:
    """`DepCacheError` ``baked_path`` when a regular file below ``dir_fd`` contains any of ``needles``."""
    if depth > MAX_TREE_DEPTH:
        raise DepCacheError("cow_failed")
    for name, st in _entries(dir_fd):
        if stat.S_ISREG(st.st_mode) and _file_has(dir_fd, name, needles, fold):
            raise DepCacheError("baked_path")
        if stat.S_ISDIR(st.st_mode):
            with _open_dir(name, dir_fd) as sub:
                scan_baked(sub, needles, fold, depth + 1)


# --- the store ------------------------------------------------------------------------------------------------------

def _owned_dir(path: Path, forbidden: int) -> None:
    """Create ``path`` ``0700`` unless it exists; `OSError` unless it then (``lstat``, never followed) is a real
    directory owned by the current uid, with none of the ``forbidden`` mode bits, that the user can write and enter.
    Never changes its permissions."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & forbidden \
            or not os.access(path, os.W_OK | os.X_OK):
        raise PermissionError(errno.EPERM, "unusable dep_cache store component")


def store_dir(deps: Path) -> Path:
    """``deps`` (``<P>/caches/<id>/deps``) once ``<P>`` (``plugin-data/factonio``) has no group/other write bits and
    ``caches/``, ``{cache_dir}`` and ``deps/`` have no group/other bits at all, each a writable real directory owned
    by the current uid (created ``0700``, each checked before anything is created in it, like the work root);
    `DepCacheError` ``store_unusable`` otherwise, before anything is written below an unusable component."""
    root = deps.parent
    try:
        os.makedirs(root.parent.parent.parent, mode=0o700, exist_ok=True)
        for part, forbidden in ((root.parent.parent, 0o022), (root.parent, 0o077), (root, 0o077), (deps, 0o077)):
            _owned_dir(part, forbidden)
    except OSError as exc:
        raise DepCacheError("store_unusable") from exc
    return deps


@contextlib.contextmanager
def flocked(path: Path, mode: int) -> Iterator[int]:
    """``flock(mode | LOCK_NB)`` on ``path`` (created ``0600``, never through a symlink) held until exit;
    `DepCacheError` ``lock_busy`` when another process holds a conflicting lock."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise DepCacheError("store_unusable") from exc
    try:
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except OSError as exc:
            raise DepCacheError("lock_busy") from exc
        yield fd
    finally:
        os.close(fd)


def read_meta(container: Path, key: str, tree_rel: Optional[str]) -> dict[str, Any]:
    """The validated ``meta.json`` of an entry, `DepCacheError` ``entry_corrupt`` when unreadable, a symlink,
    oversized or not exactly this key's record (of tree ``tree_rel`` unless ``None``)."""
    try:
        fd = os.open(container / "meta.json", _READ_FLAGS)
        try:
            raw = os.read(fd, META_MAX_BYTES + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
        finally:
            os.close(fd)
        meta = json.loads(raw) if len(raw) <= META_MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        meta = None
    if not isinstance(meta, dict) or set(meta) != META_KEYS or meta["schema"] != SCHEMA_TAG or meta["key"] != key \
            or (tree_rel is not None and meta["tree"] != tree_rel) \
            or not all(type(meta[k]) is int and meta[k] >= 0 for k in META_KEYS - {"schema", "key", "tree"}):
        raise DepCacheError("entry_corrupt")
    return meta


def _write_meta(container: Path, meta: Mapping[str, Any]) -> None:
    fd = os.open(container / "meta.json", _CREATE_FLAGS, 0o400)
    try:
        os.write(fd, json.dumps(dict(meta), sort_keys=True).encode("ascii"))
    finally:
        os.close(fd)


def _identity(path: Path) -> tuple[int, int]:
    """``(st_dev, st_ino)`` of ``path`` itself (never followed): a sealed entry replaced by a later seal differs."""
    st = os.lstat(path)
    return st.st_dev, st.st_ino


def _touch(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        os.utime(path)


def _discard(store: Path, entry: Path, remove: Remover) -> None:
    """Move ``entry`` aside to ``.tmp-<random>`` (same filesystem) and ``remove`` it."""
    aside = store / f".tmp-{secrets.token_hex(8)}"
    with contextlib.suppress(OSError):
        os.rename(entry, aside)
        remove(aside)


def store_entries(store: Path) -> list[dict[str, Any]]:
    """``{key, last_used, bytes}`` of every sealed entry (a readable ``meta.json``; ``last_used`` is the mtime of
    ``<key>.used``, else of the entry)."""
    out = []
    for name in sorted(os.listdir(store)):
        entry = store / name
        if len(name) != 64 or not stat.S_ISDIR(os.lstat(entry).st_mode):
            continue
        try:
            meta = read_meta(entry, name, None)
            used = os.lstat(store / f"{name}.used").st_mtime if os.path.lexists(store / f"{name}.used") \
                else os.lstat(entry).st_mtime
        except (DepCacheError, OSError):
            continue
        out.append({"key": name, "last_used": used, "bytes": meta["logical_bytes"]})
    return out


def evict(store: Path, sealed: str, caps: Mapping[str, int], remove: Remover) -> list[str]:
    """Non-blocking least-recently-used eviction under an exclusive ``.store.lock`` (skipped when any hit or seal
    holds it); never the just ``sealed`` key. The evicted keys."""
    try:
        with flocked(store / ".store.lock", fcntl.LOCK_EX):
            victims = eviction_plan(store_entries(store), {sealed}, caps["max_entries"], caps["max_bytes"],
                                    time.time())
            for key in victims:
                _discard(store, store / key, remove)
                for suffix in (".used", ".lock"):
                    with contextlib.suppress(OSError):
                        os.unlink(store / f"{key}{suffix}")
            return victims
    except DepCacheError:
        return []


# --- one cacheable setup step ---------------------------------------------------------------------------------------

def _lockfile_digest(cwd: Path, rel: str) -> str:
    """SHA-256 of the regular file ``rel`` below ``cwd``, reached by exact-case names (`os.listdir` of each parent,
    so case-insensitive volumes behave like Linux) through real directories only, opened non-blocking (a FIFO never
    stalls setup); `DepCacheError` ``lockfile_missing`` otherwise."""
    parts = rel.split("/")
    try:
        fd = os.open(cwd, _DIR_FLAGS)
        try:
            for part in parts[:-1]:
                if part not in os.listdir(fd):
                    raise FileNotFoundError(part)
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            if parts[-1] not in os.listdir(fd):
                raise FileNotFoundError(parts[-1])
            file_fd = os.open(parts[-1], _READ_FLAGS, dir_fd=fd)
        finally:
            os.close(fd)
        try:
            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                raise FileNotFoundError(rel)
            sha = hashlib.sha256()
            while chunk := os.read(file_fd, SCAN_CHUNK):
                sha.update(chunk)
        finally:
            os.close(file_fd)
    except OSError as exc:
        raise DepCacheError("lockfile_missing") from exc
    return sha.hexdigest()


def probe_line(result: Mapping[str, Any]) -> str:
    """The first stdout line of a passed probe; `DepCacheError` ``probe_failed`` for a nonzero exit, a timeout, more
    than `PROBE_MAX_OUTPUT` bytes or a non-printable character."""
    out = result.get("stdout")
    if result.get("ok") is not True or result.get("exit_code") != 0 or result.get("timed_out") is not False \
            or not isinstance(out, str) or len(out.encode("utf-8", "surrogateescape")) > PROBE_MAX_OUTPUT \
            or not out.replace("\n", "").isprintable():
        raise DepCacheError("probe_failed")
    return out.split("\n")[0]


Signature = tuple[Any, ...]


def _signature(st: os.stat_result, target: Optional[str]) -> Signature:
    """What a change to one outside-tree entry alters: a directory's kind and mode (a child added or removed shows as
    its own entry), else its kind, mode, size, inode, mtime and ctime (no ``utime`` restores a ctime) and link
    target."""
    kind = _kind(st.st_mode)
    if kind == "dir":
        return kind, st.st_mode
    return kind, st.st_mode, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, target


def _inside(path: str, rel: str) -> bool:
    return path == rel or path.startswith(rel + "/")


def _inventory_walk(dir_fd: int, prefix: str, rel: str, out: dict[str, Signature], deadline: float,
                    depth: int = 0) -> None:
    """lstat-only walk adding every entry below ``dir_fd`` (checkout path ``prefix``, ``""`` at the root) outside
    ``rel`` and the top-level ``.git`` to ``out``; `OSError` past ``deadline`` (`time.monotonic`), `MAX_TREE_DEPTH`
    or `MAX_INVENTORY_ENTRIES`."""
    if depth > MAX_TREE_DEPTH or time.monotonic() > deadline:
        raise OSError(errno.ETIMEDOUT, "outside-tree inventory too deep or out of time")
    for name, st in _entries(dir_fd):
        path = f"{prefix}/{name}" if prefix else name
        if _inside(path, rel) or path == ".git":
            continue
        out[path] = _signature(st, os.readlink(name, dir_fd=dir_fd) if stat.S_ISLNK(st.st_mode) else None)
        if len(out) > MAX_INVENTORY_ENTRIES:
            raise OSError(errno.EFBIG, "outside-tree inventory too large")
        if stat.S_ISDIR(st.st_mode):
            with _open_dir(name, dir_fd) as sub:
                _inventory_walk(sub, path, rel, out, deadline, depth + 1)


Inventory = tuple[tuple[Any, ...], dict[str, Signature]]


def outside_inventory(root: Path, rel: str, state: Callable[[], Optional[tuple[Any, ...]]],
                      deadline: float) -> Optional[Inventory]:
    """What a step must leave untouched for its tree ``rel`` to be sealed: the setup mutation guards' ``state()``
    (git refs, ``HEAD``, index, git dirs, tracked bytes, ``.factonio/``) and the `_signature` of every checkout entry
    outside ``rel`` and ``.git`` (an empty directory, an ignored file or a write beneath an ignored directory
    included). ``None`` when it cannot be established by ``deadline``."""
    try:
        before = state()
        if before is None:
            return None
        out: dict[str, Signature] = {}
        with _open_dir(root) as top:
            _inventory_walk(top, "", rel, out, deadline)
    except OSError:
        return None
    return before, out


def _tracked(git: Callable[..., Any], root: Path, rel: str) -> bool:
    """Whether ``rel`` is tracked at ``HEAD`` (also when git fails: fail closed)."""
    proc = git(root, ["ls-tree", "-z", "--name-only", "HEAD", "--", rel], timeout=60)
    return proc.returncode != 0 or bool(proc.stdout)


class DepCacheRun:
    """One setup run's `dep_cache`: the planned trees, the store, the once-per-run copy-on-write pre-probe and the
    per-tree outcomes behind the receipt."""

    def __init__(self, req: Any, plans: list[Plan], store: Path, config: Mapping[str, Any]) -> None:
        self.req, self.plans, self.store, self.config = req, plans, store, config
        self.by_step = {p.step: p for p in plans}
        self.outcomes: list[Outcome] = []
        self.probe: Optional[str] = None
        self.probed = False

    def remaining(self) -> float:
        started, timeout = self.req.budget
        return timeout - (time.monotonic() - started)

    def probe_timeout(self) -> float:
        """A probe's timeout: `PROBE_TIMEOUT_S` capped by the setup budget; `DepCacheError` ``probe_failed`` once
        that budget is spent (nothing runs)."""
        left = min(PROBE_TIMEOUT_S, self.remaining())
        if left <= 0:
            raise DepCacheError("probe_failed")
        return left

    def key(self, plan: Plan) -> str:
        cwd = self.req.root / plan.cwd
        lockfiles = sorted([rel, _lockfile_digest(cwd, rel)] for rel in plan.lockfiles)
        probes = [[list(argv), probe_line(self.req.run_command(list(argv), cwd, self.probe_timeout()))]
                  for argv in plan.probes]
        return snapshot_key({
            "approval_key": self.req.approval_key, "runner": self.req.runner,
            "runtime_digest": digest(self.req.runtime), "env_digest": env_digest(self.req.env, self.req.cache_env),
            "steps": [{"cwd": s["cwd"], "argv": list(s["argv"])} for s in self.req.steps[:plan.step + 1]],
            "dir": plan.dir, "lockfiles": lockfiles, "probes": probes,
            "platform": [sys.platform, platform.machine(), " ".join(platform.libc_ver())],
        })

    def pre_probe(self, target: Path) -> None:
        if not self.probed:
            self.probed = True
            try:
                probe_store_cow(self.store, target.parent / f".{target.name}.factonio-probe-{secrets.token_hex(8)}")
            except DepCacheError as exc:
                self.probe = exc.reason
        if self.probe is not None:
            raise DepCacheError(self.probe)

    def run(self, idx: int, run_step: Callable[[int], StepResult]) -> StepResult:
        plan = self.by_step.get(idx)
        if plan is None:
            return run_step(idx)
        res, error, outcome = self.cached_step(plan, run_step)
        self.outcomes.append(outcome)
        return res, error

    def cached_step(self, plan: Plan, run_step: Callable[[int], StepResult]) -> tuple[dict[str, Any], Optional[str],
                                                                                      Outcome]:
        target = self.req.root / plan.rel
        if self.remaining() <= 0 or not self.req.is_real_dir(self.req.root, plan.cwd) \
                or not self.req.is_real_dir(self.req.root, os.path.dirname(plan.rel) or "."):
            return (*run_step(plan.step), ("bypassed", None))
        try:
            key = self.prepare(plan, target)
            with flocked(self.store / ".store.lock", fcntl.LOCK_SH):
                res, error, outcome = self.hit_or_miss(plan, target, key, run_step)
        except DepCacheError as exc:
            return (*run_step(plan.step), ("bypassed", exc.reason))
        if outcome[0] == "miss_sealed":  # once this run's shared store lock is released
            evict(self.store, key, self.config, self.req.remove)
        return res, error, outcome

    def prepare(self, plan: Plan, target: Path) -> str:
        if os.path.lexists(target):
            raise DepCacheError("target_exists")
        if _tracked(self.req.git, self.req.root, plan.rel):
            raise DepCacheError("tracked_tree")
        key = self.key(plan)
        self.pre_probe(target)
        return key

    def hit_or_miss(self, plan: Plan, target: Path, key: str, run_step: Callable[[int], StepResult]
                    ) -> tuple[dict[str, Any], Optional[str], Outcome]:
        try:
            hit = self.hydrate(plan, target, key)
        except DepCacheError as exc:
            return (*run_step(plan.step), ("fallback", exc.reason))
        if hit:
            return dict(_SKIPPED_STEP), None, ("hit", None)
        share = max(self.remaining(), 0) * INVENTORY_BUDGET_SHARE  # the step keeps the rest of the budget
        before = outside_inventory(self.req.root, plan.rel, self.req.state, time.monotonic() + share)
        res, error = run_step(plan.step)
        if error is not None or res.get("ok") is not True:
            return res, error, ("miss_not_cacheable", None)
        if before is None or before != outside_inventory(self.req.root, plan.rel, self.req.state,
                                                         time.monotonic() + max(self.remaining(), 0)):
            return res, error, ("miss_not_cacheable", "step_side_effects")
        return res, error, self.seal(plan, target, key)

    def hydrate(self, plan: Plan, target: Path, key: str) -> bool:
        """Materialize a sealed entry at ``target`` (False: no entry); `DepCacheError` after removing any partial
        tree, dropping an ``entry_corrupt`` entry, and ``cow_failed`` when the setup budget ran out before the
        clone could be published (the fallback step then reports the spent budget)."""
        entry = self.store / key
        if not os.path.lexists(entry):
            return False
        ident: Optional[tuple[int, int]] = None
        try:
            with flocked(self.store / f"{key}.lock", fcntl.LOCK_SH):
                ident = _identity(entry)
                meta = read_meta(entry, key, plan.rel)
                staging = target.parent / f".{target.name}.factonio-hydrate-{secrets.token_hex(8)}"
                tally = self.clone_entry(entry / "tree", staging, plan.rel)
                try:
                    if {k: meta[k] for k in tally.counts()} != tally.counts():
                        raise DepCacheError("entry_corrupt")
                    if os.path.lexists(target):
                        raise DepCacheError("target_exists")
                    if self.remaining() <= 0:
                        raise DepCacheError("cow_failed")
                    os.rename(staging, target)
                except BaseException:
                    self.req.remove(staging)
                    raise
        except OSError as exc:
            raise DepCacheError(os_reason(exc)) from exc
        except DepCacheError as exc:
            if exc.reason == "entry_corrupt" and ident is not None:
                self.drop(entry, key, ident)
            raise
        _touch(self.store / f"{key}.used")
        return True

    def clone_entry(self, src: Path, staging: Path, tree_rel: str) -> Tally:
        try:
            return clone_tree(src, staging, tree_rel, None, self.req.remove)
        except DepCacheError as exc:
            if exc.reason in ("unsafe_symlink", "special_file"):
                raise DepCacheError("entry_corrupt") from exc
            raise

    def drop(self, entry: Path, key: str, ident: tuple[int, int]) -> None:
        """Discard the corrupt ``entry`` read as ``ident`` (`_identity`) once no other process hydrates or seals it;
        a valid replacement another run sealed meanwhile (a new directory) is kept."""
        with contextlib.suppress(DepCacheError, OSError), flocked(self.store / f"{key}.lock", fcntl.LOCK_EX):
            if _identity(entry) == ident:
                _discard(self.store, entry, self.req.remove)

    def seal(self, plan: Plan, target: Path, key: str) -> Outcome:
        """Publish a verified copy-on-write snapshot of ``target`` as entry ``key`` (atomic rename under the
        exclusive ``<key>.lock``); an entry another run sealed first is kept as is."""
        try:
            with flocked(self.store / f"{key}.lock", fcntl.LOCK_EX):
                if not os.path.lexists(self.store / key):
                    self.stage(plan, target, key)
        except DepCacheError as exc:
            return "miss_not_cacheable", exc.reason
        except OSError as exc:
            return "miss_not_cacheable", os_reason(exc)
        _touch(self.store / f"{key}.used")
        return "miss_sealed", None

    def stage(self, plan: Plan, target: Path, key: str) -> None:
        staging = self.store / f".tmp-{secrets.token_hex(8)}"
        os.mkdir(staging, 0o700)
        try:
            tally = clone_tree(target, staging / "tree", plan.rel, self.config["max_bytes"], self.req.remove)
            fold = case_insensitive(self.req.root)
            needles = [os.fsencode(p.lower() if fold else p) for p in path_spellings(self.req.root)]
            with _open_dir(staging / "tree") as top:
                os.fchmod(top, stat.S_IMODE(os.fstat(top).st_mode) | stat.S_IRWXU)
                grant_owner_write(top)
                scan_baked(top, needles, fold)
            _write_meta(staging, {"schema": SCHEMA_TAG, "key": key, "tree": plan.rel, **tally.counts(),
                                  "created_at": int(time.time())})
            os.chmod(staging, 0o500)
            os.rename(staging, self.store / key)
        except BaseException:
            self.req.remove(staging)
            raise


def _run_all(steps: Sequence[Any], run: Callable[[int], StepResult]) -> Failed:
    for idx in range(len(steps)):
        res, error = run(idx)
        if error is not None or res.get("ok") is not True:
            return idx, res, error
    return None


def setup_with_dep_cache(req: Any, run_step: Callable[[int], StepResult]) -> tuple[Failed, dict[str, Any]]:
    """Run ``req.steps`` (a `runtime.DepCacheRequest`) in order through ``run_step(idx) -> (command result,
    precondition error)``, stopping at the first failure, with every planned step served from (hit) or sealed into
    (miss) the persistent snapshot store: ``(failed step or None, fixed-key dep_cache receipt)``. A container
    runtime, an unusable store or an ambiguous plan bypasses the cache for the whole run; nothing here byte-copies."""
    try:
        config = validate_dep_cache(req.dep_cache)
    except ValueError:  # an invalid manifest never reaches setup; nothing is cached either way
        config = None
    plans = effective_trees(config, req.pack_trees, req.steps, req.regenerable_dirs) if config else []
    count = len(plans) if isinstance(plans, list) else 0
    if config is not None and (req.container or isinstance(plans, Bypass)):
        reason = "container_runtime" if req.container or not isinstance(plans, Bypass) else plans.reason
        return _run_all(req.steps, run_step), bypass_receipt(reason, count)
    if not isinstance(plans, list) or not plans or config is None:
        return _run_all(req.steps, run_step), normalize_dep_cache_receipt(None)
    try:
        if req.store is None:  # this run's cache root fell back to a throwaway directory
            raise DepCacheError("store_unusable")
        cache = DepCacheRun(req, plans, store_dir(req.store), config)
    except DepCacheError as exc:
        return _run_all(req.steps, run_step), bypass_receipt(exc.reason, count)
    return _run_all(req.steps, lambda idx: cache.run(idx, run_step)), summarize_outcomes(cache.outcomes, count)
