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
# `git maintenance run --auto` detaches from the Git command that started it, so it can still hold
# `objects/maintenance.lock` while a test compares or removes that repository.
# A fixture with its own global Git configuration writes this into it.
NO_GIT_MAINTENANCE = "[maintenance]\n\tauto = false\n[gc]\n\tauto = 0\n[receive]\n\tautogc = false\n"


# Put before the code of a child process that runs Factonio without Hermes around it.
BIND_FILTER = f"import sys; sys.path.append({str(PLUGIN_ROOT / 'tools')!r}); from hermes_filter import bind_filter; bind_filter()\n"


def bind_filter(host: Any = None) -> None:
    """Hermes's own secret filter, bound as the tools bind it. Hermes has a package `tools` too, so this one is found by its directory."""
    if str(PLUGIN_ROOT / "tools") not in sys.path:
        sys.path.append(str(PLUGIN_ROOT / "tools"))
    from hermes_filter import bind_filter as bind

    bind(host)


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def isolate_test_process() -> Path:
    """Start this test process from CI's environment, whoever launched it (CI, an owner shell or a Kanban worker):
    drop every inherited ``HERMES_*`` variable (the delegated-child fence, worker task/profile pins, the real
    ``HERMES_HOME``) and point ``HOME`` / ``HERMES_HOME`` at a disposable directory removed at exit. A ``TMPDIR``
    inside the real Hermes root (a worker's scratch dir) moves out too, so no test can reach the real ``~/.hermes``.
    ``GIT_CONFIG_GLOBAL`` names a file there that turns automatic Git maintenance off: unlike ``GIT_CONFIG_COUNT`` it
    reaches a push's receiver and product code's reduced environments, and it outlives a test's own ``HOME``.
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
    (proc / "gitconfig").write_text(NO_GIT_MAINTENANCE, encoding="utf-8")
    os.environ["GIT_CONFIG_GLOBAL"] = str(proc / "gitconfig")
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


def _join_verify_runs() -> None:
    """Wait for a Verify the spawn tool left running past its reply: it writes to this home's stores."""
    for thread in threading.enumerate():
        if thread.name == "factonio-verify-run":
            thread.join()


def _join_base_refreshers() -> None:
    """Wait for the remote base checks a ``POST /v2/refresh`` left running: they record what they saw in this home."""
    for thread in threading.enumerate():
        if thread.name == "factonio-base-refresher":
            thread.join()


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


def _adapter_gh(args: list[str], **kwargs: Any) -> Any:
    """The GitHub adapter's ``gh`` inside `isolated_hermes_home`: a test double installed as ``factonio.repos._run_gh``
    serves it too, so a landing under that double never reaches the live tool through the adapter."""
    from factonio.foundation.git_cli import run_gh
    from factonio.repos import _run_gh
    from factonio.repos.push_messages import run_gh_default

    if _run_gh is run_gh_default:
        return run_gh(args, **kwargs)
    return _run_gh(args, **{k: v for k, v in kwargs.items() if k == "timeout" or (k == "host" and v is not None)})


@contextlib.contextmanager
def isolated_hermes_home(root: Path | None = None, *, stores: bool = False, fresh: bool = False) -> Iterator[Path]:
    """Run inside a brand-new temporary HERMES_HOME (under ``root`` when given) with isolated Kanban env vars: a home
    whose empty `ledger.db` exists and no old `trail.db`, as after the switch,
    with ``stores`` an installed one whose empty `kanban.db` exists too (Factonio creates a Card only on both), or with
    ``fresh`` a fresh install with neither store."""
    with tempfile.TemporaryDirectory(prefix="factonio-test-home-", dir=root) as tmp:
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
        os.environ["HERMES_KANBAN_DB"] = str(kanban_db)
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
            with mock.patch("factonio.config.config._ancestor_environs", return_value=[]), \
                    mock.patch("factonio.adapters.forges.github.run_gh", _adapter_gh):
                if stores:
                    init_land_stores()
                elif not fresh:
                    init_ledger_store()
                yield home
        finally:
            for turn in [t for t in threading.enumerate() if t.name == "factonio-actions"]:
                turn.join(30)  # a dispatcher turn finishes in this home, before it goes and before the next one is set
            _join_gate_refresher()
            _join_verify_runs()
            _join_base_refreshers()
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def init_ledger_store(*, absent: bool = False) -> Path:
    """Create the active home's empty `ledger.db`, as Workstream start does on a fresh install, and return its path; an
    existing one is left as it is, unless ``absent`` (nothing before created one) makes it an ``AssertionError``."""
    from factonio import ledger
    from factonio.ledger.store import ledger_path

    path = ledger_path()
    if absent and os.path.lexists(path):
        raise AssertionError(f"{path.name} already exists: a read or refused write created it")
    ledger.append("factory", lambda _: [])
    return path


def init_land_stores() -> None:
    """Create the active home's empty `kanban.db` and `ledger.db` (schemas only)."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing():
        pass
    init_ledger_store()


def record_start(stream: str, repository: str | None = None, *, define: str | None = None) -> None:
    """The ledger part of a seeded start. No extra board rows: many fixtures count or supply their own Cards."""
    from factonio import ledger
    from factonio.config.config import get_repo, list_repos
    from factonio.ledger.plans import governing_plan
    from factonio.orchestrator.run_documents import board_id

    if not define and governing_plan(ledger.read(stream)).origin:
        return
    if repository is None:
        [entry] = list_repos().values()
    else:
        found = get_repo(repository)
        assert found, repository
        entry = found
    request = dict(repo=entry["slug"], repository=entry["repo"], board=board_id(), mode="feature" if define else "quick",
                   request="The fixture's change behaves.", title=stream, skip_define=not define, card_id=define)
    from factonio.config.config.settings import private_digest
    request["request_mark"] = private_digest(request["request"])
    ledger.append(stream, lambda _: [ledger.New("request.accepted", "orchestrator", request)])


def write_spec(*workstreams: str, repository: str | None = None) -> list[Path]:
    """Seed direct starts and the specifications linked by their reviews. A file alone is not a start."""
    from factonio.config.config import spec_file_path

    paths = [spec_file_path(ws) for ws in workstreams]
    for stream, path in zip(workstreams, paths, strict=True):
        record_start(stream, repository)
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
