"""Advisory storage diagnostics: the read-only shell of the pure `profiles.storage_advisories`.

`harness check` reports `storage_diagnostics` as ``storage`` and `harness init` the `profiles.static_storage_advisories`
of `storage_repo_facts` as ``storage_advisories``. Nothing here ever writes to the Repository checkout (``stat`` and
``O_NOFOLLOW`` reads only); the copy-on-write probe (`dep_snapshot.probe_cow`) writes and removes one small file each,
only below the Factonio-owned ``<P>/work/`` and ``{cache_dir}``, reached component by component from ``<P>`` through
verified ``O_NOFOLLOW`` directory descriptors. No result ever feeds ``ok``, ``errors`` or
``warnings``.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

from .dep_snapshot import probe_cow
from .profiles import (
    PLAYWRIGHT_CACHE_ENV,
    lockfile_package_count,
    memory_backed_mount,
    runs_npm_install,
    storage_advisories,
    uses_playwright,
)
from .schema import normalize_setup_steps
from .work_root import owned_dir_device, work_root_device, work_root_path

LOCKFILE_CAP_BYTES = 32 * 1024 * 1024
PACKAGE_JSON_CAP_BYTES = 1024 * 1024
_READ_CHUNK = 1 << 20
MOUNTINFO = Path("/proc/self/mountinfo")
TEMP_DIRS: tuple[str, ...] = ("/tmp", "/var/tmp", "/usr/tmp")
STORAGE_FACT_KEYS: tuple[str, ...] = ("checkout_fs_matches_cache", "work_root_fs_matches_cache",
                                      "temp_is_memory_backed", "cow_clone", "js_lockfile_packages")


def read_capped_nofollow(path: Path, cap: int) -> tuple[Optional[bytes], bool]:
    """``(content, over_cap)`` of the regular file ``path`` opened read-only, ``O_NOFOLLOW`` and non-blocking (a FIFO
    never stalls): ``(None, False)`` when absent, a symlink, not a regular file or unreadable; ``(None, True)`` above
    ``cap`` bytes, never reading more than ``cap + 1`` of them."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None, False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, False
        chunks: list[bytes] = []
        total = 0
        while st.st_size <= cap and total <= cap and (chunk := os.read(fd, min(_READ_CHUNK, cap + 1 - total))):
            chunks.append(chunk)
            total += len(chunk)
        return (None, True) if st.st_size > cap or total > cap else (b"".join(chunks), False)
    except OSError:
        return None, False
    finally:
        os.close(fd)


def _json_or_none(raw: Optional[bytes]) -> Any:
    try:
        return None if raw is None else json.loads(raw)
    except (ValueError, RecursionError):
        return None


def storage_commands(manifest: Any) -> list[str]:
    """The setup commands a manifest runs: each ``setup_steps`` / ``setup_command`` argv joined by spaces (none when
    invalid) and every ``phases.launch`` command."""
    if not isinstance(manifest, dict):
        return []
    try:
        steps = [" ".join(step["argv"]) for step in normalize_setup_steps(manifest)]
    except ValueError:
        steps = []
    phases = manifest.get("phases")
    launch = phases.get("launch") if isinstance(phases, dict) else None
    return steps + ([c for c in launch if isinstance(c, str)] if isinstance(launch, list) else [])


def storage_repo_facts(root: Path, commands: list[str], cache_env: Any) -> dict[str, Any]:
    """The Repository-file facts of `profiles.storage_advisories`: the root ``package-lock.json`` ``packages`` count
    (read up to `LOCKFILE_CAP_BYTES`; above it ``js_lockfile_over_cap``), whether ``commands`` run an npm install,
    Playwright use (root ``package.json`` or ``playwright install``) and whether the effective ``cache_env``
    already declares `PLAYWRIGHT_CACHE_ENV`."""
    lockfile, over_cap = read_capped_nofollow(root / "package-lock.json", LOCKFILE_CAP_BYTES)
    package_json, _ = read_capped_nofollow(root / "package.json", PACKAGE_JSON_CAP_BYTES)
    return {
        "js_lockfile_packages": lockfile_package_count(_json_or_none(lockfile)),
        "js_lockfile_over_cap": over_cap,
        "npm_install": runs_npm_install(commands),
        "playwright": uses_playwright(_json_or_none(package_json), commands),
        "playwright_cache_configured": isinstance(cache_env, dict) and PLAYWRIGHT_CACHE_ENV in cache_env,
    }


def _readonly_temp_dir() -> Optional[str]:
    """Realpath of `tempfile`'s cached temp directory, else of the first ``TMPDIR`` / ``TEMP`` / ``TMP`` /
    `TEMP_DIRS` entry that is a writable, searchable directory per ``access`` (None when none is). Never calls
    ``tempfile.gettempdir()``: on a cold cache it creates a probe file in ``$TMPDIR``, possibly the checkout. A
    ``bytes`` / path-like cached value is ``os.fsdecode``d (None when it is no path at all)."""
    cached = tempfile.tempdir
    try:
        names = [os.fsdecode(cached)] if cached else [*(os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")), *TEMP_DIRS]
    except TypeError:
        return None
    for name in names:
        if name and os.path.isdir(name) and os.access(name, os.W_OK | os.X_OK):
            return os.path.realpath(name)
    return None


def temp_is_memory_backed(mountinfo: Path = MOUNTINFO) -> Optional[bool]:
    """Whether the system temp directory (`_readonly_temp_dir`) is on ``tmpfs`` / ``ramfs`` per ``mountinfo``
    (`memory_backed_mount`); ``None`` off Linux, when unreadable or with no usable temp directory."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        text = mountinfo.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError:
        return None
    temp = _readonly_temp_dir()
    return None if temp is None else memory_backed_mount(text, temp)


def _same_device(a: Optional[int], b: Optional[int]) -> Optional[bool]:
    return None if a is None or b is None else a == b


def checkout_device(root: Path) -> Optional[int]:
    try:
        return os.stat(root).st_dev
    except OSError:
        return None


def storage_diagnostics(root: Path, manifest: Any, cache_dir: Path, cache_env: Any) -> dict[str, Any]:
    """`harness check`'s ``storage``: whether the checkout and the throwaway checkout root ``<P>/work`` share the
    filesystem of the Repository's ``cache_dir`` (an absent directory counts as the existing owned parent it would be
    created on; an unusable one is ``None``), a memory-backed temp directory, `probe_cow` and the `storage_repo_facts`
    of ``manifest`` under its effective ``cache_env``, plus the `storage_advisories` they warrant. Either chain
    unusable: ``cow_clone`` is ``unknown`` and nothing is probed; otherwise the probe walks both from ``<P>``."""
    chain = ((cache_dir.parent.parent, 0o022), (cache_dir.parent, 0o077), (cache_dir, 0o077))
    cache_unusable, cache_dev = owned_dir_device(chain)
    work_unusable, work_dev = work_root_device()
    work = work_root_path()
    facts = {
        "checkout_fs_matches_cache": _same_device(checkout_device(root), cache_dev),
        "work_root_fs_matches_cache": _same_device(work_dev, cache_dev),
        "work_root_unusable": work_unusable,
        "temp_is_memory_backed": temp_is_memory_backed(),
        "cow_clone": "unknown" if work_unusable or cache_unusable else probe_cow(work, cache_dir, work.parent),
        **storage_repo_facts(root, storage_commands(manifest), cache_env),
    }
    return {**{key: facts[key] for key in STORAGE_FACT_KEYS}, "advisories": storage_advisories(facts)}
