"""A second disposable plugin, which tells `check_sdk_host` what happens in the process that runs Factonio.

``tests/check_sdk_host.py`` installs this file beside the examined plugin. Hermes loads both the same way and runs both in
one process, its own or the plugin host. The probe calls the one tool here around each examined call: ``start`` begins to
record, ``stop`` returns what was attempted since, whether or not it succeeded or left anything behind. Two things are
stood in for, in this process only: the summary drainer, which would call a model, and the network, which is refused.
Nothing of Factonio is imported before the examined plugin has loaded.
"""

from __future__ import annotations

import importlib
import itertools
import json
import os
import sqlite3
import sys
import threading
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
# How a statement is told in the journal: by what SQLite's authorizer asks about it, so nothing here parses SQL.
ROWS = {sqlite3.SQLITE_INSERT: "INSERT", sqlite3.SQLITE_UPDATE: "UPDATE", sqlite3.SQLITE_DELETE: "DELETE"}
SCHEMA = {getattr(sqlite3, f"SQLITE_{verb}_{kind}"): f"{verb} {kind.replace('_', ' ')}" for verb in ("CREATE", "DROP") for kind in (
    "INDEX", "TABLE", "TEMP_INDEX", "TEMP_TABLE", "TEMP_TRIGGER", "TEMP_VIEW", "TRIGGER", "VIEW", "VTABLE")}
REINDEX = "REINDEX"
SETTINGS = ("database_list", "schema_version", "page_count", "integrity_check", "journal_mode", "journal_size_limit", "synchronous", "wal_autocheckpoint",
            "foreign_keys", "secure_delete", "cell_size_check", "table_xinfo", "function_list", *PRAGMA_READS)  # asked or set at each open
TRANSPORT = "plugin-host-rpc"  # the thread that Hermes's plugin host starts to serve each request
WORKER = ("HERMES_PROFILE", "HERMES_SESSION_SOURCE", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_TENANT")
COUNTS = ("calls", "duration_sum", "output_sum", "ambiguous_output", "lost", "unclassified", "conflicts")
UNWATCHED, CONNECT = "a database opened past sqlite3.connect", sqlite3.connect

_recording: list[str] | None = None
_journal: list[dict[str, Any]] = []
_numbers = itertools.count(1)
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


def _word(action: int, first: Any, second: Any) -> str:
    """What SQLite asks about one step of a statement, unless it only reads. Never a value or a file's name."""
    if action in ROWS or action in SCHEMA:
        return f"{ROWS.get(action) or SCHEMA[action]} {first}"
    if action == sqlite3.SQLITE_TRANSACTION:
        return str(first)
    if action == sqlite3.SQLITE_PRAGMA:
        return "" if first in SETTINGS else f"PRAGMA {first}"
    if action in SQL_READS:
        return ""
    names = {sqlite3.SQLITE_SAVEPOINT: f"SAVEPOINT {first}", sqlite3.SQLITE_ALTER_TABLE: f"ALTER TABLE {second}", sqlite3.SQLITE_REINDEX: REINDEX}
    return names.get(action, f"SQLite action {action}")


class Log:
    """Every statement of one connection, in the journal that all of them share: one entry each time it runs or is refused."""

    def __init__(self, database: Any) -> None:
        self.number, self.store = next(_numbers), os.fsdecode(database).removeprefix("file://").partition("?")[0]
        self.asks: Any = None  # another authorizer or trace, which is called and never takes the place of this one
        self.tells: Any = None
        self.words: list[str] | None = None  # of the statement that SQLite now prepares
        self.outer: list[str] | None = None  # and of the one for which Python first begins a transaction
        self.last, self.many = "", False  # what ran last, and whether one statement now runs for many rows of values

    def add(self, word: str) -> None:
        if _recording is not None and word:
            _journal.append({"connection": self.number, "thread": threading.get_ident(), "store": self.store, "did": word})

    def asked(self, action: int, first: Any, second: Any, *more: Any) -> int:
        _statement(action, first)
        word, answer = _word(action, first, second), sqlite3.SQLITE_OK if self.asks is None else self.asks(action, first, second, *more)
        if answer != sqlite3.SQLITE_OK:  # so it never runs
            self.add(f"{word or 'a read'} refused")
            self.words = None
        else:
            if action == sqlite3.SQLITE_TRANSACTION:
                self.outer, self.words = self.words, None
            self.words = [*(self.words or []), word]
        return int(answer)

    def ran(self, statement: str) -> None:
        """SQLite calls this as a statement starts, and again for each trigger that it runs. One that was not prepared for this is
        no new one, unless it runs for many rows of values, where each row and each trigger counts. A statement about which
        SQLite asks nothing, such as making what is already there, does nothing."""
        _transaction(statement)
        if self.tells is not None:
            self.tells(statement)
        if self.words is not None:
            self.last, self.words, self.outer = self.told(statement, self.words), self.outer, None
        elif not self.many:
            return
        self.add(self.last)

    @staticmethod
    def told(statement: str, words: list[str]) -> str:
        """One statement's own words. Those about SQLite's tables only say how it changes a schema, where it does."""
        own = [word for word in dict.fromkeys(words) if word]
        if any(word.startswith((*SCHEMA.values(), "ALTER TABLE")) for word in own):
            own = [word for word in own if word != REINDEX and " sqlite_" not in word]
        if own == ["BEGIN"] and statement.upper().rstrip("; ").split()[1:2] not in (["IMMEDIATE"], ["EXCLUSIVE"]):
            return "BEGIN DEFERRED"
        return ", ".join(own)


class Cursor(sqlite3.Cursor):
    def executemany(self, *args: Any) -> Any:
        log = self.connection.log  # type: ignore[attr-defined]
        log.many = True
        try:
            return super().executemany(*args)
        finally:
            log.many = False


class Watched:
    """Before a connection's own class: it stays watched, also when the examined code or a fault sets an authorizer or a trace."""

    log: Log  # it does not know the connection, which so still closes with its last reference

    def set_authorizer(self, authorizer_callback: Any) -> None:
        self.log.asks = authorizer_callback

    def set_trace_callback(self, trace_callback: Any) -> None:
        self.log.tells = trace_callback

    def cursor(self, factory: Any = Cursor) -> Any:
        return super().cursor(factory)  # type: ignore[misc]

    def executemany(self, *args: Any) -> Any:
        return self.cursor().executemany(*args)


@cache
def _watched(kind: type[sqlite3.Connection]) -> type[sqlite3.Connection]:
    return type("Watched", (Watched, kind), {})


def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    kind = _watched(kwargs.get("factory", sqlite3.Connection))
    connection: Any = CONNECT(*args, **{**kwargs, "factory": kind, "cached_statements": 0})  # so that each run is prepared, and asked about
    connection.log = Log(args[0] if args else kwargs["database"])
    sqlite3.Connection.set_authorizer(connection, connection.log.asked)
    sqlite3.Connection.set_trace_callback(connection, connection.log.ran)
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
    _journal.clear()
    return {}


def _stop() -> dict[str, Any]:
    global _recording
    seen, _recording = _recording, None
    tools = _module("entrypoints.agent_tools")
    return {"seen": seen, "journal": [*_journal], "approvals": len(tools._PENDING_ESCALATIONS) + len(tools._AUTHORIZED_ESCALATIONS)}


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


ACTIONS = {"prepare": _prepare, "start": _start, "stop": _stop, "start_run": _start_run, "end_run": _end_run,
           "without_trace": _without_trace, "observe": _observe, "settle": _settle}


def handle(args: dict[str, Any], **_: Any) -> str:
    return json.dumps({"pid": os.getpid(), **ACTIONS[args["do"]]()})


def register(ctx: Any) -> None:
    sys.addaudithook(_audit)
    sqlite3.connect = _connect
    ctx.register_tool(name="witness", toolset="witness", handler=handle, schema={
        "name": "witness", "description": "Synthetic.", "parameters": {"type": "object", "properties": {"do": {"type": "string"}}}})
