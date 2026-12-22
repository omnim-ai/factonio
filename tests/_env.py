"""Shared clean-room HERMES_HOME fixture helper for Factonio tests.

Never touches the operator's real ~/.hermes or kanban.db.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
# `config.yaml` enabling the Factonio plugin under the host's default per-plugin load deadline (10 s), so the
# clean-load test still fails on a slow plugin load.
PLUGIN_CONFIG = "plugins:\n  enabled:\n    - factonio\n"
# Behavior-test fixtures only (owner decision d_11e29d4bb344): a loaded CI runner can overrun the 10 s deadline,
# which skips the plugin (no tools, no hooks); the host's maximum keeps the deadline-bounded load path.
BEHAVIOR_PLUGIN_CONFIG = PLUGIN_CONFIG + "  load_timeout_seconds: 600\n"


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def isolate_test_process() -> Path:
    """Start this test process from CI's environment, whoever launched it (CI, an owner shell or a Kanban worker):
    drop every inherited ``HERMES_*`` variable (the delegated-child fence, worker task/profile pins, the real
    ``HERMES_HOME``) and point ``HOME`` / ``HERMES_HOME`` at a disposable directory removed at exit. A ``TMPDIR``
    inside the real Hermes root (a worker's scratch dir) moves out too, so no test can reach the real ``~/.hermes``.
    Only this process's ``os.environ`` changes, never the caller's; tests of worker or owner-only behaviour set the
    markers they assert on themselves. Returns the disposable directory."""
    real_homes = {Path.home() / ".hermes"}
    if os.environ.get("HERMES_HOME"):
        active = Path(os.environ["HERMES_HOME"])
        real_homes.add(active.parent.parent if active.parent.name == "profiles" else active)
    roots = [p.resolve() for p in real_homes]
    # An inherited TMPDIR counts even when missing: gettempdir() then silently falls back elsewhere.
    temps = [Path(tempfile.gettempdir()), Path(os.environ.get("TMPDIR") or tempfile.gettempdir())]
    relocate = any(_is_within(t.resolve(), root) for t in temps for root in roots)
    candidates = [Path(tempfile.gettempdir())]
    if relocate:
        cache = (Path.home() / ".cache").resolve()
        candidates = [cache, Path("/tmp")] if not any(_is_within(cache, root) for root in roots) else [Path("/tmp")]
    for index, temp in enumerate(candidates):
        try:
            proc = Path(tempfile.mkdtemp(prefix="suite-proc-", dir=temp))
            break
        except OSError:  # missing or read-only: try the next candidate; the last one's error propagates
            if index == len(candidates) - 1:
                raise
    owner = os.getpid()
    atexit.register(lambda: os.getpid() == owner and shutil.rmtree(proc, ignore_errors=True))
    for key in [k for k in os.environ if k.startswith("HERMES_")]:
        del os.environ[key]
    (proc / "home" / ".hermes").mkdir(parents=True)
    os.environ["HOME"] = str(proc / "home")
    os.environ["HERMES_HOME"] = str(proc / "home" / ".hermes")
    if relocate:
        (proc / "tmp").mkdir()
        os.environ["TMPDIR"] = str(proc / "tmp")
        tempfile.tempdir = None
    return proc


def _join_gate_refresher() -> None:
    """Wait for a background Merge Gate refresher kicked by ``GET /cards`` inside this home: it persists its
    snapshot under ``HERMES_HOME``, so outliving the fixture races the temp-dir cleanup (or writes elsewhere)."""
    for name, module in list(sys.modules.items()):
        if name.endswith("repos.gate_refresh"):
            worker = getattr(module, "_WORKER", {}).get("thread")
            if worker is not None:
                worker.join()


ANYIO_WORKER = "AnyIO worker thread"  # TestClient runs sync routes on it; it exits when its request loop closes


def leaked_threads(before: set[Any], timeout: float = 10.0) -> list[str]:
    """Names of the threads started since ``before`` (thread idents) that are still alive: each `ANYIO_WORKER` is
    first joined (its stop is asynchronous to the request returning); any other new thread counts at once."""
    new = [t for t in threading.enumerate() if t.ident not in before]
    for thread in new:
        if thread.name == ANYIO_WORKER:
            thread.join(timeout)
    return sorted(t.name for t in new if t.name != ANYIO_WORKER or t.is_alive())


def profile_free_temp_root() -> Path:
    """A temp root with no ``profiles`` path segment: a HERMES_HOME under ``<hermes-root>/profiles/<name>/...``
    (e.g. a worker's scratch TMPDIR) can resolve to that live root, so fresh-profile tests must not use one."""
    for root in (Path(tempfile.gettempdir()), Path.home() / ".cache"):
        if root.is_dir() and "profiles" not in root.resolve().parts:
            return root
    raise RuntimeError("no temp root without a `profiles` path segment; set TMPDIR to one")


def descendant_fence() -> Path | None:
    """The root a Kanban worker's descendant fence (``HERMES_DELEGATED_CHILD_CONTEXT``) covers, or ``None``. Hermes
    opens every board below it, and the one ``HERMES_KANBAN_DB`` pins, read-only."""
    fence = os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT", "")
    return Path(fence).expanduser().resolve() if fence and fence != "1" else None


def unfenced_temp_root() -> Path | None:
    """``None`` (the default temp directory) unless the `descendant_fence` covers it; then ``~/.cache``,
    ``/var/tmp`` or ``/tmp`` (the first writable one without a ``profiles`` segment), so a disposable `kanban.db` can be created while the
    worker's own variables and fence stay in force."""
    fence = descendant_fence()
    if fence is None or not Path(tempfile.gettempdir()).resolve().is_relative_to(fence):
        return None
    for candidate in (Path.home() / ".cache", Path("/var/tmp"), Path("/tmp")):
        resolved = candidate.resolve()
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK) and "profiles" not in resolved.parts \
                and not resolved.is_relative_to(fence):
            return candidate
    return None


@contextlib.contextmanager
def isolated_hermes_home(root: Path | None = None, *, stores: bool = False, fresh: bool = False) -> Iterator[Path]:
    """Run inside a brand-new temporary HERMES_HOME (under ``root`` when given, else `unfenced_temp_root`) with
    isolated Kanban env vars: a home
    whose empty `trail.db` exists (Trail writers append only to an existing one; only Workstream start creates it),
    with ``stores`` an installed one whose empty `kanban.db` exists too (Factonio creates a Card only on both), or with
    ``fresh`` a fresh install with neither store."""
    with tempfile.TemporaryDirectory(prefix="factonio-test-home-", dir=root or unfenced_temp_root()) as tmp:
        fake_user_home = Path(tmp)
        home = fake_user_home / ".hermes"
        home.mkdir(parents=True, exist_ok=True)
        kanban_db = home / "kanban.db"
        ws_root = home / "kanban" / "workspaces"
        ws_root.mkdir(parents=True, exist_ok=True)

        keys = [
            "HOME",
            "HERMES_HOME",
            "HERMES_PROFILE",
            "HERMES_KANBAN_DB",
            "HERMES_KANBAN_BOARD",
            "HERMES_KANBAN_WORKSPACES_ROOT",
            "HERMES_KANBAN_TASK",
            "HERMES_KANBAN_WORKSPACE",
            "HERMES_KANBAN_RUN_ID",
            "XDG_CACHE_HOME",  # the projection store then lives under the fake HOME, never a real user cache
            *(k for k in os.environ if k.startswith("HERMES_SESSION_")),
        ]
        saved = {k: os.environ.get(k) for k in keys}
        os.environ["HOME"] = str(fake_user_home)
        os.environ["HERMES_HOME"] = str(home)
        if descendant_fence() is None:
            os.environ["HERMES_KANBAN_DB"] = str(kanban_db)
        else:  # Hermes fences the pinned board; unpinned, the default board resolves to this same file
            os.environ.pop("HERMES_KANBAN_DB", None)
        os.environ["HERMES_KANBAN_BOARD"] = "default"
        os.environ["HERMES_KANBAN_WORKSPACES_ROOT"] = str(ws_root)
        os.environ.pop("HERMES_PROFILE", None)
        os.environ.pop("HERMES_KANBAN_TASK", None)
        os.environ.pop("HERMES_KANBAN_WORKSPACE", None)
        os.environ.pop("HERMES_KANBAN_RUN_ID", None)
        os.environ.pop("XDG_CACHE_HOME", None)
        for k in list(os.environ):
            if k.startswith("HERMES_SESSION_"):
                os.environ.pop(k, None)

        # Reset Hermes's cached HERMES_HOME override / kanban init cache if loaded.
        try:
            from hermes_cli import kanban_db_connect as kdc

            kdc._INITIALIZED_PATHS.clear()
        except Exception:
            pass
        try:
            from hermes_cli import projects_db as pdb

            pdb._INITIALIZED_PATHS.clear()
        except Exception:
            pass

        # Test seam: the owner-only `/proc` ancestry probe would see the Kanban worker running this suite.
        try:
            with mock.patch("factonio.config.config._ancestor_environs", return_value=[]):
                if stores:
                    init_land_stores()
                elif not fresh:
                    init_trail_store()
                yield home
        finally:
            _join_gate_refresher()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def init_trail_store(db_path: Path | None = None, *, absent: bool = False) -> Path:
    """Create the active home's (or ``db_path``'s) empty `trail.db` (schema only), as Workstream start does on a
    fresh install, and return its path; an existing store is left as it is, unless ``absent`` (nothing before created
    one) makes it an ``AssertionError``."""
    from factonio.trail.store import connect, resolve_db_path

    path = resolve_db_path(db_path)
    if absent and os.path.lexists(path):
        raise AssertionError(f"{path.name} already exists: a read or refused write created it")
    connect(db_path, create=True).close()
    return path


def init_land_stores() -> None:
    """Create the active home's empty `kanban.db` and `trail.db` (schemas only)."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing():
        pass
    init_trail_store()


def write_spec(*workstreams: str) -> list[Path]:
    """Supply each Workstream's `spec.md` in the current HERMES_HOME: Verify refuses a round whose linked Specification
    is missing, so a fixture requesting a valid round writes the document a Define or direct start would have."""
    from factonio.config.config import spec_file_path

    paths = [spec_file_path(ws) for ws in workstreams]
    for path in paths:
        path.write_text("# Fixture\n\n## Goals and acceptance criteria\n\n- The fixture's change behaves.\n",
                        encoding="utf-8")
    return paths


WORKER_ORIGINS = ("workspace", "ancestor")


@contextlib.contextmanager
def worker_origin(kind: str) -> Iterator[None]:
    """A Kanban worker origin that `is_worker_profile` alone misses: ``workspace`` (only ``HERMES_KANBAN_WORKSPACE``
    is set) or ``ancestor`` (a clean env under a worker-marked ancestor process)."""
    env = {"HERMES_KANBAN_WORKSPACE": "/w"} if kind == "workspace" else {}
    ancestors = [{"HERMES_KANBAN_TASK": "t_parent"}] if kind == "ancestor" else []
    with mock.patch.dict(os.environ, env), mock.patch("factonio.config.config._ancestor_environs",
                                                      return_value=ancestors):
        yield
