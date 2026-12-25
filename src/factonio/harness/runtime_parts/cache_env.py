"""Effective Stack Pack metadata (`cache_env`, opt-outs, slotted names, `dep_cache` trees) and the owned,
never-symlinked persistent cache directories it resolves below.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import stat
import time
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, NamedTuple, Optional, Sequence

from ..profiles import detect_stack_profiles, merge_stack_pack_metadata, stack_packs
from ...foundation.registries import manifest_cache_env_opt_outs, pack_dep_trees
from ...config.config import PLUGIN_ID, get_root_hermes_home_path
from ..schema import cache_env_subpaths, is_v3_plus_manifest, str_list


def effective_stack_metadata(manifest: Any) -> dict[str, Any]:
    """``{cache_env, slotted_cache_env, regenerable_dirs}`` of a schema-v3+ manifest: the defaults of the Stack Packs
    its ``stack`` tokens match, overridden / extended by its own declarations (`merge_stack_pack_metadata`); empty for
    any other manifest (v2 keeps its exact pre-v3 environment). ``ValueError`` on an invalid declaration (fail
    closed)."""
    if not is_v3_plus_manifest(manifest):
        return {"cache_env": {}, "slotted_cache_env": [], "regenerable_dirs": []}
    return merge_stack_pack_metadata(detect_stack_profiles(str_list(manifest.get("stack")), set()), manifest)


def effective_pack_dep_trees(manifest: Any) -> list[dict[str, Any]]:
    """The default ``dep_cache`` trees of the Stack Packs a schema-v3+ manifest's ``stack`` tokens match (`[]` for any
    other manifest)."""
    if not is_v3_plus_manifest(manifest):
        return []
    return pack_dep_trees(detect_stack_profiles(str_list(manifest.get("stack")), set()))


def effective_cache_env_opt_outs(manifest: Any) -> frozenset[str]:
    """The ``cache_env`` names a schema-v3+ manifest sets to ``null`` (`manifest_cache_env_opt_outs`); empty for any
    other manifest (v2 keeps its exact pre-v3 environment)."""
    return manifest_cache_env_opt_outs(manifest) if is_v3_plus_manifest(manifest) else frozenset()


def snapshot_cache_env(manifest: Any) -> dict[str, Any]:
    """``{cache_env, slotted_cache_env, cache_env_opt_outs}`` of ONE (approved) ``manifest`` snapshot: the keywords
    its caller passes to `run_setup_steps` / `run_harness_hooks` / `run_read_only_probes`, so none is re-read from
    disk."""
    effective = effective_stack_metadata(manifest)
    return {"cache_env": effective["cache_env"], "slotted_cache_env": effective["slotted_cache_env"],
            "cache_env_opt_outs": effective_cache_env_opt_outs(manifest)}


def without_opt_outs(env: Mapping[str, str], opt_outs: Collection[str]) -> dict[str, str]:
    """``env`` without any `effective_cache_env_opt_outs` name. Applied last, after the host allowlist and every default or
    ``cache_env`` cache variable, so neither restores an opted-out name in the subprocess."""
    return {k: v for k, v in env.items() if k not in opt_outs}


_DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC


def owned_dir_chain(base: str, rel: str, create: bool) -> None:
    """Walk the ``/`` components of ``rel`` below the directory ``base`` by ``openat`` with ``O_NOFOLLOW`` (never
    through a symlink), creating each missing one (mode ``0700``) when ``create``, else stopping at the first missing
    one; `OSError` when an existing component is a symlink, not a directory or not owned by the current uid, or (not
    ``create``) when the component holding the first missing one is not writable, so the later create would fail."""
    fd = os.open(base, _DIR_OPEN_FLAGS)
    try:
        for part in filter(None, rel.split("/")):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            try:
                child = os.open(part, _DIR_OPEN_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
                    raise OSError(errno.EACCES, "cache_env component is not writable", part) from None
                return
            os.close(fd)
            fd = child
            _require_owned_dir(os.fstat(fd), part)
    finally:
        os.close(fd)


def resolve_cache_env(cache_env: Mapping[str, str], cache_dir: str | Path) -> dict[str, str]:
    """``cache_env`` templates (`validators.validate_cache_env`) resolved below ``os.path.realpath(cache_dir)``,
    creating each directory (`_owned_dir_chain`); ``ValueError`` when any resolved path is not inside that directory,
    raised before anything is created (so a symlink escaping the cache directory never gets a directory made outside
    it), or when an entry cannot be created without writing through a symlinked, non-directory or foreign-owned
    component (e.g. a regular file or an internal symlink in its place)."""
    real = os.path.realpath(cache_dir)
    out: dict[str, str] = {}
    for key, rel in cache_env_subpaths(cache_env).items():
        path = os.path.join(real, *rel.split("/")) if rel else real
        resolved = os.path.realpath(path)
        if resolved != real and not resolved.startswith(real + os.sep):
            raise ValueError(f"cache_env {key} resolves outside the throwaway cache directory")
        try:
            owned_dir_chain(real, rel, create=True)
        except OSError as exc:
            raise ValueError(f"cache_env {key} could not be created ({exc.strerror or type(exc).__name__})") from exc
        out[key] = resolved
    return out


def parallel_unsafe_cache_env_keys() -> frozenset[str]:
    """Every registered Stack Pack's ``slotted_cache_env`` (e.g. npm / npx unpack into
    ``$NPM_CONFIG_CACHE/_npx/<hash>/`` without locking): the slotted names when a caller names no effective set."""
    return frozenset(k for pack in stack_packs() for k in pack.slotted_cache_env)


def slotted_keys(slotted: Optional[Collection[str]]) -> Collection[str]:
    return parallel_unsafe_cache_env_keys() if slotted is None else slotted


CACHE_ROOT_WARNING = "cache_env root unusable; using a throwaway cache directory"


def cache_root_path(hermes_root: Path, approval_key: str) -> Path:
    """The persistent per-repository ``{cache_dir}`` root of ``approval_key`` (``repo:<slug>`` / ``path:<path>``),
    outside every checkout."""
    digest = hashlib.sha256(approval_key.encode("utf-8")).hexdigest()[:16]
    return Path(hermes_root) / "plugin-data" / PLUGIN_ID / "caches" / digest


def _check_owned_dir(path: str | Path) -> None:
    """`OSError` unless ``path`` is a real directory (never a symlink) owned by the current uid."""
    _require_owned_dir(os.lstat(path), path)


def _require_owned_dir(st: os.stat_result, path: str | Path) -> None:
    """`OSError` unless the ``lstat`` / ``fstat`` result ``st`` of ``path`` is a directory owned by the current uid."""
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(errno.EPERM, "not a directory owned by the current user", str(path))


def owned_private_dir(path: Path) -> None:
    """Create ``path`` (mode ``0700``) unless it exists; `OSError` unless it is then `_check_owned_dir`."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    _check_owned_dir(path)


INUSE_LOCK = ".inuse.lock"
LOCK_RETRY_S = 0.2
# ``(check, deadline)`` of a bounded lock wait: ``check`` runs between tries and raises to give up; the wait ends with
# `CacheRootBusy` at the `time.monotonic` ``deadline``.
BoundedWait = tuple[Callable[[], None], float]


class CacheRootBusy(Exception):
    """Another process kept a cache root's `INUSE_LOCK` until the `BoundedWait` deadline."""


def _lock_shared(fd: int, wait: Optional[BoundedWait]) -> None:
    if wait is None:
        fcntl.flock(fd, fcntl.LOCK_SH)
        return
    check, deadline = wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            pass
        check()
        left = deadline - time.monotonic()
        if left <= 0:
            raise CacheRootBusy("another process kept the Repository's tool cache locked")
        time.sleep(min(left, LOCK_RETRY_S))


def hold_inuse_lock(root: str, wait: Optional[BoundedWait] = None) -> Optional[int]:
    """A descriptor holding a shared ``flock`` on ``root``'s `INUSE_LOCK` (created ``0600``, ``O_NOFOLLOW``, waiting
    while `cache_gc` prunes, only as ``wait`` allows when given) once it is still the regular file named there, else
    ``None``: the root was pruned (renamed away) meanwhile or the lock is unusable."""
    lock = os.path.join(root, INUSE_LOCK)
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return None
    try:
        _lock_shared(fd, wait)
        held, named = os.fstat(fd), os.lstat(lock)
        if stat.S_ISREG(held.st_mode) and (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino):
            return fd
    except OSError:
        pass
    except BaseException:
        os.close(fd)
        raise
    os.close(fd)
    return None


def revalidate_cache_root(cache_root: str) -> None:
    """``ValueError`` unless ``cache_root`` (and, for a persistent root, its ``caches/`` parent) is still
    `_check_owned_dir`: an earlier command may have replaced it after `cache_root_scope` validated it."""
    parts = [cache_root]
    if Path(cache_root).parent == cache_root_path(get_root_hermes_home_path(), "").parent:
        parts.insert(0, os.path.dirname(cache_root))
    try:
        for part in parts:
            _check_owned_dir(part)
    except OSError as exc:
        raise ValueError("the cache_env root was replaced; nothing was resolved below it") from exc


class DepCacheRequest(NamedTuple):
    """The facts `dep_snapshot.setup_with_dep_cache` needs for one setup, gathered here so the copy-on-write shell
    never imports this module: the checkout ``root`` and its ``steps``; the raw ``dep_cache``, its Stack Packs'
    default ``pack_trees`` and the effective ``regenerable_dirs`` (``dep_cache`` is ``None`` when off or not schema
    v3); the ``runner`` id and raw ``runtime``; the ``store`` (``{cache_dir}/deps``, ``None`` when this run's cache
    root fell back to a throwaway directory: ``store_unusable``); the ``approval_key``; the step
    ``env`` and the approved ``{cache_dir}`` template of each of its ``cache_env`` names; the ``(started, timeout)``
    wall ``budget``; ``run_command(argv, cwd, timeout)`` for probes in the step's session and environment; whether
    that session is a ``container``; the read-only ``git(root, args, timeout=)`` probe; ``is_real_dir(root, rel)``;
    the symlink-safe ``remove(path)``; and ``state()``, the `setup_state_snapshot` the setup mutation guards
    compare (``None`` when unreadable)."""

    root: Path
    steps: Sequence[Mapping[str, Any]]
    dep_cache: Any
    pack_trees: list[dict[str, Any]]
    regenerable_dirs: list[str]
    runner: str
    runtime: Any
    store: Optional[Path]
    approval_key: str
    env: dict[str, str]
    cache_env: dict[str, Optional[str]]
    budget: tuple[float, int | float]
    run_command: Callable[[list[str], Path, float], dict[str, Any]]
    container: bool
    git: Callable[..., Any]
    is_real_dir: Callable[[Path, str], bool]
    remove: Callable[[Path], bool]
    state: Callable[[], Optional[tuple[Any, ...]]]
