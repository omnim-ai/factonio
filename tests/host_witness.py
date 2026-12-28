"""A second disposable plugin, which tells `check_sdk_host` what happens in the process that runs Factonio.

``tests/check_sdk_host.py`` installs this file beside the examined plugin. Hermes loads both the same way and runs both in
one process, its own or the plugin host. The probe calls the one tool here around each examined call: ``start`` begins to
record, ``stop`` returns what was attempted since, whether or not it succeeded or left anything behind. Two things are
stood in for, in this process only: the summary drainer, which would call a model, and the network, which is refused.
Nothing of Factonio is imported before the examined plugin has loaded.
"""

from __future__ import annotations

import contextlib
import importlib
import itertools
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Iterator
from functools import cache, wraps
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
WORKER = ("HERMES_PROFILE", "HERMES_SESSION_SOURCE", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_TENANT")
COUNTS = ("calls", "duration_sum", "output_sum", "ambiguous_output", "lost", "unclassified", "conflicts")
UNWATCHED, CONNECT = "a database opened past sqlite3.connect", sqlite3.connect

# The ``writes`` suite's own record, see `Log`: how SQLite's authorizer names a step, and which steps only read.
CREATED = {getattr(sqlite3, f"SQLITE_{verb}_{kind}"): f"{verb} {kind.replace('_', ' ')}" for verb in ("CREATE", "DROP") for kind in (
    "INDEX", "TABLE", "TEMP_INDEX", "TEMP_TABLE", "TEMP_TRIGGER", "TEMP_VIEW", "TRIGGER", "VIEW", "VTABLE")}
STEPS = {sqlite3.SQLITE_INSERT: "INSERT", sqlite3.SQLITE_UPDATE: "UPDATE", sqlite3.SQLITE_DELETE: "DELETE", **CREATED}
ONLY_READ = {*SQL_READS} - {sqlite3.SQLITE_TRANSACTION}
# Pragmas that read whatever they are given, that read when they are given nothing, and that set only their own connection.
ASKING = ("table_info", "table_xinfo", "integrity_check", "database_list", "function_list")
ASKING_BARE = ("page_size", "page_count", "schema_version", "journal_mode", "busy_timeout")
OWN_SETTINGS = ("busy_timeout", "synchronous", "wal_autocheckpoint", "journal_size_limit", "foreign_keys", "secure_delete", "cell_size_check")
BEGINS = {"BEGIN": "BEGIN", "BEGIN IMMEDIATE": "BEGIN IMMEDIATE"}  # as these two are written, and no other way
THERE = ("CREATE TABLE IF NOT EXISTS ", "CREATE INDEX IF NOT EXISTS ")  # SQLite asks nothing about one that exists, and does nothing
FRAMED = ("execute", "executescript", "commit", "rollback", "__exit__")  # the calls whose use is reviewed. Another shows by its name
OTHERS, OUTSIDE = ("blobopen", "backup", "deserialize", "load_extension"), "outside a call"

_recording: list[str] | None = None
_journal: list[dict[str, Any]] | None = None  # what the followed connections do, once the ``writes`` suite asked for it
_ticks, _numbers = itertools.count(1), itertools.count(1)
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


def _note(event: str, **facts: Any) -> None:
    with open(Path(os.environ["HERMES_HOME"]) / NOTES, "a", encoding="utf-8") as notes:
        notes.write(json.dumps({"event": event, "pid": os.getpid(), "parent_pid": os.getppid(), **facts}) + "\n")


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if _recording is not None and (found := attempt(event, args)):
        _recording.append(found)
    if event in NETWORK:
        _note("network")
        raise OSError("this fixture has no network")


def _statement(action: int, first: Any, *_: Any) -> int:
    if action not in SQL_READS and not (action == sqlite3.SQLITE_PRAGMA and first in PRAGMA_READS):
        _record(f"sql {SQL_NAMES.get(action, action)} {first}")
    return sqlite3.SQLITE_OK


def _transaction(statement: str) -> None:
    if statement.upper().startswith(("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "COMMIT", "END")):
        _record(f"sql {statement}")


def _step(action: int, first: Any, second: Any, statement: str) -> str:
    """One step that SQLite asked about, or nothing if it only reads. Never a value or the name of a file."""
    if action in STEPS:
        return f"{STEPS[action]} {first}"
    if action == sqlite3.SQLITE_ALTER_TABLE:
        return f"ALTER TABLE {second}"
    if action == sqlite3.SQLITE_TRANSACTION:
        return BEGINS.get(statement, "BEGIN in another form") if first == "BEGIN" else str(first)
    if action == sqlite3.SQLITE_PRAGMA:
        return "" if first in ASKING or first in (ASKING_BARE if second is None else OWN_SETTINGS) else f"PRAGMA {first}"
    return "" if action in ONLY_READ else f"SQLite action {action}"


def _told(entry: dict[str, Any]) -> dict[str, Any]:
    """One call in the words of the report. A step on SQLite's own tables only says how a schema changes, where it does. In a script,
    a step that was asked about more than once says how often: that is as much as can be told of its statements."""
    asked, statement = entry["asked"], entry["statement"]
    steps: dict[str, int] = {}
    for ask, refused in asked:
        if word := _step(*ask[:3], statement):
            steps[word + " refused" * refused] = max(steps.get(word + " refused" * refused, 0), asked.count([ask, refused]))
    if any(ask[0] in CREATED or ask[0] == sqlite3.SQLITE_ALTER_TABLE for ask, _ in asked):
        steps = {word: often for word, often in steps.items() if " sqlite_" not in word and word != f"SQLite action {sqlite3.SQLITE_REINDEX}"}
    did = ", ".join(f"{word} x{often}" if often > 1 and entry["call"] == "executescript" else word for word, often in steps.items())
    if not asked and entry["call"] == "execute" and not statement.startswith(THERE):
        did = "a statement that SQLite asked nothing about"
    kept = {name: value for name, value in entry.items() if name not in ("asked", "statement")}  # which may hold values
    return {**kept, "did": did if entry["call"] in FRAMED or not did and entry["call"] == OUTSIDE else f"{entry['call']}: {did}"}


class Log:
    """What one connection was asked to do: one entry for each call of a method, noted before the call begins, with every step for which
    SQLite then asked leave. Nothing is rebuilt from the text of a statement, and no callback of the examined code can end it."""

    def __init__(self, database: Any) -> None:
        self.number, self.store = next(_numbers), os.fsdecode(database).removeprefix("file://").partition("?")[0]
        self.asks: Any = None  # the examined code's own authorizer
        self.running: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def within(self, call: str, statement: Any = "") -> Iterator[None]:
        entry = {"connection": self.number, "thread": threading.get_ident(), "store": self.store, "call": call, "statement": str(statement),
                 "asked": [], "start": next(_ticks), "end": None, "failed": ""}
        if _journal is not None:
            _journal.append(entry)
        self.running.append(entry)
        try:
            yield
        except BaseException as exc:
            entry["failed"] = type(exc).__name__
            raise
        finally:
            self.running.remove(entry)
            entry["end"] = next(_ticks)

    def asked(self, *ask: Any) -> Any:
        """SQLite's authorizer. The step is noted first, as refused until the examined code's own has let it pass."""
        own = [entry for entry in self.running if entry["thread"] == threading.get_ident()]
        if not own:
            with self.within(OUTSIDE):
                return self.asked(*ask)
        noted = [ask, self.asks is not None]
        own[-1]["asked"].append(noted)
        answer = sqlite3.SQLITE_OK if self.asks is None else self.asks(*ask)
        noted[1] = answer != sqlite3.SQLITE_OK
        return answer


def _framed(kind: type, name: str) -> Any:
    real = getattr(kind, name)

    @wraps(real)
    def call(self: Any, *args: Any, **kwargs: Any) -> Any:
        with getattr(self, "connection", self).log.within(name, args[0] if args and name.startswith("execute") else ""):
            return real(self, *args, **kwargs)

    return call


@cache
def _followed(kind: type) -> type:
    """This class of connection or cursor, with each call that can write in its connection's `Log`."""
    calls = {name: _framed(kind, name) for name in (*FRAMED, "executemany", *OTHERS) if hasattr(kind, name)}
    if issubclass(kind, sqlite3.Connection):
        calls["cursor"] = lambda self, factory=sqlite3.Cursor: kind.cursor(self, _followed(factory))
        calls["set_authorizer"] = lambda self, authorizer_callback: setattr(self.log, "asks", authorizer_callback)
    return type("Followed", (kind,), calls)


def _follow(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    """Without kept statements, because SQLite asks about one only when it is prepared."""
    kind = _followed(kwargs.get("factory", sqlite3.Connection))
    connection: Any = CONNECT(*args, **{**kwargs, "factory": kind, "cached_statements": 0})
    connection.log = Log(args[0] if args else kwargs["database"])
    sqlite3.Connection.set_authorizer(connection, connection.log.asked)
    return connection  # type: ignore[no-any-return]


def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    if _journal is not None:
        connection = _follow(*args, **kwargs)
    else:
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


def _start_writes() -> dict[str, Any]:
    """`_start`, and follow every connection that is opened until `_stop_writes`."""
    global _journal
    _journal = []
    return _start()


def _stop_writes() -> dict[str, Any]:
    global _journal
    journal, _journal = _journal, None
    return {"journal": None if journal is None else [_told(entry) for entry in journal], **_stop()}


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


def _observe() -> dict[str, Any]:
    """Note each time Factonio's native callback asks who the worker is, and each item its observer is offered. Says which
    of the worker's variables this process has, and never what they hold."""
    module = _module("metrics.worker_observation")
    binding, offer = module.worker_binding, module.OBSERVER.offer

    def bound(*args: Any) -> Any:
        found = binding(*args)
        _note("asked", identity=found is not None)
        return found

    def offered(item: Any) -> None:
        _note("offered", kind=type(item[1]).__name__)
        offer(item)

    module.worker_binding, module.OBSERVER.offer = bound, offered
    return {"variables": sorted(name for name in WORKER if os.environ.get(name))}


def _settle() -> dict[str, Any]:
    """What the store holds of each run, once the observer has nothing left to write. By the store's own key and with its board
    and Card, because a run number alone does not say whose run it is."""
    observer, store = _module("metrics.worker_observation").OBSERVER, _module("metrics.observation_store")
    observer.flush(20.0)
    written = observer.queue.empty() and (observer.thread is None or not observer.thread.is_alive())
    observer.stopping = False
    path, keys = store.observations_db_path(), []
    if path.is_file():
        connection = CONNECT(f"{path.as_uri()}?mode=ro", uri=True)
        keys = [row[0] for row in connection.execute("SELECT run_key FROM runs")]
        connection.close()
    state, found = store.read_run_summaries(keys)
    return {"written": written, "state": state, "read": len(found) == len(keys),
            "runs": {key: {**{name: getattr(run, name) for name in COUNTS}, "complete": run.complete, "source": [key, run.board, run.task_id, run.run_id]}
                     for key, run in found.items()}}


ACTIONS = {"prepare": _prepare, "start": _start, "stop": _stop, "start_writes": _start_writes, "stop_writes": _stop_writes, "start_run": _start_run, "end_run": _end_run,
           "without_trace": _without_trace, "observe": _observe, "settle": _settle}


def handle(args: dict[str, Any], **_: Any) -> str:
    return json.dumps({"pid": os.getpid(), **ACTIONS[args["do"]]()})


def register(ctx: Any) -> None:
    sys.addaudithook(_audit)
    sqlite3.connect = _connect
    ctx.register_tool(name="witness", toolset="witness", handler=handle, schema={
        "name": "witness", "description": "Synthetic.", "parameters": {"type": "object", "properties": {"do": {"type": "string"}}}})
