"""Throwaway checkout root: per-run private directories under ``<root HERMES_HOME>/plugin-data/factonio/work/``.

Keeping Mechanical Verification and ``prove-red`` clones on the same filesystem as the persistent ``{cache_dir}``
lets package managers (``uv``, ``pnpm``, ``bun``, ``yarn``) hardlink or clone from their caches instead of copying.
Each run directory is paired with a ``<name>.lock`` its owner holds an exclusive ``flock`` on for the whole run, so a
later run sweeps only directories whose owner died (the kernel drops the lock with the process; PID reuse cannot
fool it). An unusable root falls back to the system temp directory; nothing is created through it.

Mechanical Verification instead reuses one of a Repository's ``work/mv-slots/<sha256(key)[:16]>/slot-<n>/`` slots
(`slot_run_dir`), so build tools keyed on the checkout path (Cargo fingerprints) find their earlier work; a slot is
held by an ``flock`` on its sibling ``slot-<n>.lock`` and is emptied before use and again before that lock is
released. `sweep_stale` never looks inside ``mv-slots/``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path
from ..foundation.vocabulary import WORK_ROOT_WARNING as WORK_ROOT_WARNING
LOCK_SUFFIX = ".lock"
_ALLOC_ATTEMPTS = 3
SLOT_COUNT = 8
_LOCK_NAME = re.compile(r"[a-z]+-[0-9]+-[a-z0-9_]+\.lock")
# The symlink-safe tree remover (`mechanical_checks.remove_temp_dir`): True only when nothing is left. Injected so
# this low-level module stays free of the volatile harness runtime.
Remover = Callable[[Path], bool]


class RunDir(NamedTuple):
    """A private run directory, its held owner-lock fd (``None`` on the fallback), its ``root_kind`` (``"work"`` or
    ``"temp_fallback"``, `vocabulary.CHECKOUT_ROOT_KINDS`) and whether it is a reusable `slot_run_dir` slot."""
    path: Path
    owner_lock_fd: Optional[int]
    root_kind: str
    slot: bool = False


def work_root_path() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "work"


def work_root_spellings() -> tuple[str, ...]:
    """Every spelling of the work root a public message could carry: as given, its realpath and the macOS
    ``/private`` alias of either (``/var`` -> ``/private/var`` and back)."""
    work = str(work_root_path())
    out: list[str] = []
    for path in (work, os.path.realpath(work)):
        out.append(path)
        if path.startswith("/private/"):
            out.append(path[len("/private"):])
        elif path.startswith(("/var/", "/tmp/", "/etc/")):
            out.append("/private" + path)
    return tuple(dict.fromkeys(out))


def _require_owned_dir(path: Path, forbidden_bits: int) -> None:
    """`OSError` unless ``path`` (``lstat``, never followed) is a real directory owned by the current uid, with none
    of ``forbidden_bits`` set, that the current user can write and enter. Never changes its permissions."""
    st = os.lstat(path)
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & forbidden_bits
            or not os.access(path, os.W_OK | os.X_OK)):
        raise PermissionError(f"unusable throwaway checkout root component: {path.name}")


def _usable_work_root() -> Path:
    """``<P>/work`` once ``<P>`` has no group/other write bits (``0755``, what other Factonio writers create, is fine)
    and ``work/`` has no group/other bits at all, both owned, writable, real directories (each created ``0700`` when
    absent, ``<P>`` checked before ``work/`` is created in it); `OSError` otherwise, before anything is written below
    an unusable component."""
    work = work_root_path()
    os.makedirs(work.parent.parent, mode=0o700, exist_ok=True)
    for part, forbidden_bits in ((work.parent, 0o022), (work, 0o077)):
        with contextlib.suppress(FileExistsError):
            os.mkdir(part, 0o700)
        _require_owned_dir(part, forbidden_bits)
    return work


def _same_file(fd: int, path: str) -> bool:
    try:
        held, named = os.fstat(fd), os.lstat(path)
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino)


def _locked_run_dir(work: Path, prefix: str) -> RunDir:
    """Create and ``flock`` ``work/<name>.lock`` (``O_EXCL | O_NOFOLLOW``, ``0600``, close-on-exec) BEFORE its paired
    ``0700`` directory, so a sweeper never sees an unlocked live directory. The lock is re-checked to still be the
    named file after locking (a sweeper may have unlinked it in between)."""
    import fcntl

    for _ in range(_ALLOC_ATTEMPTS):
        fd, lock_path = tempfile.mkstemp(prefix=f"{prefix}-{os.getpid()}-", suffix=LOCK_SUFFIX, dir=work)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)  # a sweeper holds a fresh lock only to unlink it
            if _same_file(fd, lock_path):
                path = Path(lock_path[:-len(LOCK_SUFFIX)])
                os.mkdir(path, 0o700)
                return RunDir(path, fd, "work")
        except BaseException:
            with contextlib.suppress(OSError):
                if _same_file(fd, lock_path):
                    os.unlink(lock_path)
            os.close(fd)
            raise
        os.close(fd)
    raise OSError("could not hold a throwaway checkout owner lock")


def sweep_stale(work: Path, remove: Remover) -> list[str]:
    """Remove (``remove``) every run directory below ``work`` whose owner lock is free (its process ended), then that
    lock; a held lock (a live run) is never touched, nor is anything but a regular ``<prefix>-<pid>-<random>.lock``
    file. Returns the swept run directory names; best effort, never raises."""
    import fcntl

    swept: list[str] = []
    try:
        entries = sorted(e.name for e in os.scandir(work) if _LOCK_NAME.fullmatch(e.name))
    except OSError:
        return swept
    for name in entries:
        lock_path = os.path.join(work, name)
        try:
            fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            continue
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                continue  # a live owner holds it
            run = work / name[:-len(LOCK_SUFFIX)]
            if remove(run) and _same_file(fd, lock_path):
                os.unlink(lock_path)
                swept.append(run.name)
        except OSError:
            continue
        finally:
            os.close(fd)
    return swept


def private_run_dir(prefix: str, remove: Remover) -> RunDir:
    """A fresh private ``<prefix>-<pid>-<random>`` run directory (mode ``0700``) under `work_root_path`, after
    `sweep_stale` with ``remove``, with its owner lock held; on ANY failure a system temp directory with
    ``root_kind="temp_fallback"`` (the caller reports `WORK_ROOT_WARNING` once)."""
    try:
        work = _usable_work_root()
        sweep_stale(work, remove)
        return _locked_run_dir(work, prefix)
    except (OSError, ImportError):
        return RunDir(Path(tempfile.mkdtemp(prefix=f"{prefix}-{os.getpid()}-")), None, "temp_fallback")


def slot_key_name(key: str) -> str:
    """The ``<prefix>-slots/`` subdirectory name of a Repository ``key``: ``sha256(key)[:16]`` (hex)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _private_subdir(parent: Path, name: str) -> Path:
    """``parent/name``, created ``0700`` when absent; `OSError` unless it is an owned real directory with no
    group/other bits."""
    path = parent / name
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    _require_owned_dir(path, 0o077)
    return path


def _empty_slot(path: Path, remove: Remover, forbidden_bits: int) -> bool:
    """Restore ``0700`` on the real (never followed) owned directory ``path`` with none of ``forbidden_bits`` set and
    ``remove`` every child entry; True only when it is empty afterwards."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & forbidden_bits:
            return False
        os.fchmod(fd, 0o700)
        for name in os.listdir(fd):
            remove(path / name)
        return not os.listdir(fd)
    except OSError:
        return False
    finally:
        os.close(fd)


def _slot_ready(fd: int, key_dir: Path, n: int, remove: Remover) -> bool:
    """Whether ``fd`` is an owned private regular lock file now ``flock``ed by us and ``slot-<n>/`` (created ``0700``
    when absent) an owned directory without group/other bits that is empty after wiping it."""
    import fcntl

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return False
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # busy: a live run holds this slot
        with contextlib.suppress(FileExistsError):
            os.mkdir(key_dir / f"slot-{n}", 0o700)
        return _empty_slot(key_dir / f"slot-{n}", remove, 0o077)
    except OSError:
        return False


def _held_slot(key_dir: Path, n: int, remove: Remover) -> Optional[RunDir]:
    """Slot ``n`` of ``key_dir`` with its lock held and its directory empty, else None (nothing held)."""
    try:
        fd = os.open(key_dir / f"slot-{n}{LOCK_SUFFIX}", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return None
    try:
        if _slot_ready(fd, key_dir, n, remove):
            return RunDir(key_dir / f"slot-{n}", fd, "work", slot=True)
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    return None


def slot_run_dir(prefix: str, key: str, remove: Remover, slots: int = SLOT_COUNT) -> RunDir:
    """The lowest free, empty reusable slot ``work/<prefix>-slots/<slot_key_name(key)>/slot-<n>/`` (``n < slots``)
    with its ``slot-<n>.lock`` ``flock`` held; every component is an owned real ``0700`` directory, never written
    through otherwise. No usable slot (all busy, unusable, or not empty after wiping) -> `private_run_dir`."""
    try:
        key_dir = _private_subdir(_private_subdir(_usable_work_root(), f"{prefix}-slots"), slot_key_name(key))
        for n in range(slots):
            run = _held_slot(key_dir, n, remove)
            if run is not None:
                return run
    except (OSError, ImportError):
        pass
    return private_run_dir(prefix, remove)


def release_run_dir(run: RunDir, remove: Remover) -> bool:
    """Remove (``remove``) ``run``'s directory, then unlink and release its owner lock; the lock is kept (so the next
    sweep retries) when the directory could not be removed. True only when the directory is gone. A slot instead
    keeps its directory and lock file: every child is removed BEFORE the lock is released; True only when empty."""
    if run.slot:
        try:
            return _empty_slot(run.path, remove, 0)
        finally:
            if run.owner_lock_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(run.owner_lock_fd)
    removed = remove(run.path)
    if run.owner_lock_fd is not None:
        lock_path = f"{run.path}{LOCK_SUFFIX}"
        with contextlib.suppress(OSError):
            if removed and _same_file(run.owner_lock_fd, lock_path):
                os.unlink(lock_path)
        with contextlib.suppress(OSError):
            os.close(run.owner_lock_fd)
    return removed
