"""A second disposable plugin, which tells `check_sdk_host` what happens in the process that runs Factonio.

``tests/check_sdk_host.py`` installs this file beside the examined plugin. Hermes loads both the same way and runs both in
one process, its own or the plugin host. The probe calls the one tool here around each examined call: ``start`` begins to
record, ``stop`` returns what was attempted since, whether or not it succeeded or left anything behind. Two things are
stood in for, in this process only: the summary drainer, which would call a model, and the network, which is refused.
Nothing of Factonio is imported before the examined plugin has loaded.
"""

from __future__ import annotations

import importlib
import json
import os
import sqlite3
import sys
import threading
from functools import wraps
from pathlib import Path
from typing import Any

NOTES = "trial-notes.jsonl"
NATIVE = "hermes_plugins.factonio.src.factonio"  # what Hermes calls the package when it loads natively
DOMAIN = {"orchestrator": ("workstream_status", "evaluate_verification_panel"), "arena.arena": ("evaluate_arena",),
          "orchestrator.verify_runs": ("read_verify_run",)}
CHANGES = ("os.", "shutil.", "tempfile.", "subprocess.", "socket.connect", "socket.sendto", "socket.getaddrinfo", "pty.spawn")
READS = ("os.listdir", "os.scandir", "os.walk", "os.fwalk", "os.listxattr", "os.getxattr", "os.add_dll_directory")
NETWORK = ("socket.connect", "socket.getaddrinfo")
WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
SQL_READS = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
             sqlite3.SQLITE_TRANSACTION)  # `_transaction` tells a write transaction from a read one
SQL_NAMES = {sqlite3.SQLITE_INSERT: "insert", sqlite3.SQLITE_UPDATE: "update", sqlite3.SQLITE_DELETE: "delete"}
PRAGMA_READS = ("table_info", "busy_timeout")
TRANSPORT = "plugin-host-rpc"  # the thread that Hermes's plugin host starts to serve each request
UNWATCHED, CONNECT = "a database opened past sqlite3.connect", sqlite3.connect

_recording: list[str] | None = None
_runs: dict[str, threading.Event] = {}


def attempt(event: str, args: tuple[Any, ...]) -> str | None:
    """What this audit event would change outside the process, if anything."""
    if event == "open":
        return f"open {args[0]}" if (args[2] or 0) & WRITING else None
    if event == "os.mkdir":
        return None if os.path.isdir(args[0]) else event  # it changes nothing where a directory already is
    if event.startswith("_thread.start"):
        name = getattr(getattr(args[0], "__self__", None), "name", "unnamed")
        return None if name == TRANSPORT else f"thread {name}"
    if event == "sqlite3.connect":
        return UNWATCHED  # until `_connect` watches its statements
    return event if event.startswith(CHANGES) and event not in READS else None


def _record(text: str) -> None:
    if _recording is not None:
        _recording.append(text)


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if _recording is not None and (found := attempt(event, args)):
        _recording.append(found)
    if event in NETWORK:
        with open(Path(os.environ["HERMES_HOME"]) / NOTES, "a", encoding="utf-8") as notes:
            notes.write(json.dumps({"event": "network", "pid": os.getpid(), "parent_pid": os.getppid()}) + "\n")
        raise OSError("this fixture has no network")


def _statement(action: int, first: Any, *_: Any) -> int:
    if action not in SQL_READS and not (action == sqlite3.SQLITE_PRAGMA and first in PRAGMA_READS):
        _record(f"sql {SQL_NAMES.get(action, action)} {first}")
    return sqlite3.SQLITE_OK


def _transaction(statement: str) -> None:
    if statement.upper().startswith(("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "COMMIT", "END")):
        _record(f"sql {statement}")


def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    connection = CONNECT(*args, **kwargs)
    connection.set_authorizer(_statement)
    connection.set_trace_callback(_transaction)
    if _recording is not None:
        _recording.remove(UNWATCHED)
    return connection


def _package() -> str:
    return NATIVE if NATIVE in sys.modules else "factonio"


def _module(name: str) -> Any:
    return importlib.import_module(f"{_package()}.{name}")


def _spied(module: Any, name: str) -> None:
    original = getattr(module, name)

    @wraps(original)
    def call(*args: Any, **kwargs: Any) -> Any:
        _record(f"domain {name}")
        return original(*args, **kwargs)

    setattr(module, name, call)


def _prepare() -> dict[str, Any]:
    """Watch the loaded Factonio: which domain function a call reaches, its Arena listeners and its summary job."""
    for module, names in DOMAIN.items():
        for name in names:
            _spied(_module(module), name)
    _module("foundation.host_bindings").ARENA_EVALUATE_LISTENERS.append(lambda _: _record("Arena listener"))
    _module("summaries.worker").kick_drainer = lambda **_: _record("summary job")
    return {"package": _package(), "origin": _module("orchestrator").__file__}


def _start() -> dict[str, Any]:
    global _recording
    _recording = []
    return {}


def _stop() -> dict[str, Any]:
    global _recording
    seen, _recording = _recording, None
    tools = _module("entrypoints.agent_tools")
    return {"seen": seen, "approvals": len(tools._PENDING_ESCALATIONS) + len(tools._AUTHORIZED_ESCALATIONS)}


def _start_run() -> dict[str, Any]:
    """A run in Factonio's own process-local store, held open until ``end_run``. No Verify starts: its work is synthetic."""
    runs, released = _module("orchestrator.verify_runs"), threading.Event()
    runs.VERIFY_WAIT_S = 0.01

    def operation() -> dict[str, Any]:
        released.wait(60)
        return {"ok": True, "change_id": 7, "lanes": [1, None]}

    run_id = runs.VERIFY_RUNS.start(runs.calling_scope(), "synthetic", operation)["verify_run_id"]
    _runs[run_id] = released
    return {"run": run_id}


def _end_run() -> dict[str, Any]:
    name = _module("orchestrator.verify_runs").RUN_THREAD_NAME
    for released in _runs.values():
        released.set()
    for thread in threading.enumerate():
        if thread.name == name:
            thread.join(60)
    return {}


def _without_trace() -> dict[str, Any]:
    """One of each effect that a comparison of stores alone would miss, because nothing of it remains."""
    home = Path(os.environ["HERMES_HOME"])
    (home / "scratch").touch()
    (home / "scratch").unlink()
    connection = sqlite3.connect(home / "kanban.db", isolation_level=None)
    connection.execute("BEGIN IMMEDIATE")
    connection.execute("UPDATE tasks SET status = 'done'")
    connection.execute("ROLLBACK")
    connection.close()
    thread = threading.Thread(target=int, name="synthetic")
    thread.start()
    thread.join()
    _module("foundation.host_bindings").ARENA_EVALUATE_LISTENERS[-1]({})
    _module("summaries.worker").kick_drainer()
    return {}


ACTIONS = {"prepare": _prepare, "start": _start, "stop": _stop, "start_run": _start_run, "end_run": _end_run,
           "without_trace": _without_trace}


def handle(args: dict[str, Any], **_: Any) -> str:
    return json.dumps({"pid": os.getpid(), **ACTIONS[args["do"]]()})


def register(ctx: Any) -> None:
    sys.addaudithook(_audit)
    sqlite3.connect = _connect
    ctx.register_tool(name="witness", toolset="witness", handler=handle, schema={
        "name": "witness", "description": "Synthetic.", "parameters": {"type": "object", "properties": {"do": {"type": "string"}}}})
