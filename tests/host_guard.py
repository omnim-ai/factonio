"""A disposable plugin for the ``writes`` suite of `check_sdk_host`. It runs Factonio's own guarded release, natively.

It is installed beside the unmodified package, so both run in one process, and its one tool calls that package's
`resume_saved_wait`. ``during`` names what happens to one attempt at the edges of Hermes's two public functions, which are
still the ones that run: the decision, the guard and the transaction are the package's and Hermes's own. Other clients are
real connections that use Hermes's public board operations.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

NATIVE = "hermes_plugins.factonio.src.factonio"  # what Hermes calls the package when it loads natively
CROWD = 4
TOLD = {"BEGIN": 0, "COMMIT": 0, "ROLLBACK": 0, "UPDATE": 1, "INSERT": 2, "DELETE": 2}  # and where each names its table
Hook = Callable[..., Any]


def _guard() -> Any:
    package = NATIVE if NATIVE in sys.modules else "factonio"
    return importlib.import_module(f"{package}.orchestrator.guarded_resume")


def told(statement: str, tried: list[str]) -> None:
    """Add a statement that writes or bounds a transaction, by its verb and table and never by its values. SQLite names one
    again for each trigger it runs, and Hermes repeats a refused ``BEGIN``: one after its equal is left out."""
    words = statement.replace("(", " ").split()
    verb = words[0].upper() if words else ""
    if verb in TOLD:
        found = f"{verb} {words[TOLD[verb]]}" if TOLD[verb] else verb
        tried += [found] if tried[-1:] != [found] else []


@contextlib.contextmanager
def unscanned() -> Iterator[None]:
    """A block or claim fires a hook, and the first in a plugin host would load every plugin there once more."""
    os.environ["HERMES_SAFE_MODE"] = "1"
    try:
        yield
    finally:
        del os.environ["HERMES_SAFE_MODE"]


class Client:
    """Another client of the same board, on a connection of its own for each operation."""

    def __init__(self, board: str) -> None:
        self.board = Path(board)

    def do(self, name: str, *args: Any, **kw: Any) -> Any:
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        with unscanned(), connect_closing(db_path=self.board) as conn:
            if not (done := getattr(kanban_db, name)(conn, *args, **kw)):
                raise RuntimeError(f"the other client could not {name}")
            return done

    def release(self, card: str) -> None:
        self.do("unblock_task", card)

    def replace(self, card: str) -> None:
        """The Card waits again, for something else."""
        self.release(card)
        self.do("block_task", card, reason="Which cases?", kind="capability")

    def ask_again(self, card: str) -> None:
        """The Card waits for an answer again, in a newer run."""
        self.replace(card)
        self.release(card)
        run = self.do("claim_task", card).current_run_id
        self.do("block_task", card, reason="Which cases?", kind="needs_input", expected_run_id=run)

    @contextlib.contextmanager
    def writing(self) -> Iterator[None]:
        """Hold the board's writer and write nothing."""
        from hermes_cli.kanban_db_connect import connect_closing, write_txn

        with connect_closing(db_path=self.board) as conn, write_txn(conn):
            yield


def _deny(*wanted: Any) -> Hook:
    """Let SQLite refuse one action on the attempt's own connection."""
    return lambda conn: conn.set_authorizer(lambda *seen: sqlite3.SQLITE_DENY if seen[:len(wanted)] == wanted else sqlite3.SQLITE_OK)


def _lose(_: Any) -> None:
    raise ConnectionError("synthetic: the reply was lost")


class Attempt:
    """One attempt, or several at once, and what each did on its own connection."""

    def __init__(self, wait: dict[str, Any], during: str, rows: str, trail: str) -> None:
        self.guard, self.during, self.rows, self.trail = _guard(), during, rows, trail
        self.wait = self.guard.SavedWait(**wait)
        self.client, self.pids = Client(wait["board"]), set[int]()
        self.tried: list[list[str]] = []
        self.between: Any = None
        self.ready, self.holding = threading.Event(), threading.Event()
        self.waited: Any = None
        self.crowd = threading.Barrier(CROWD)

    def look(self) -> None:
        """The stores once the other client is done and before the attempt goes on."""
        spec = importlib.util.spec_from_file_location("host_rows", self.rows)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.between = module.look(self.wait.board, self.trail)

    def other(self, name: str) -> Hook:
        def change(_: Any) -> None:
            getattr(self.client, name)(self.wait.card_id)
            self.look()

        return change

    def moved(self, copied: bool) -> Hook:
        """Take the board's file away, or put an equal copy in its place."""
        def change(_: Any = None) -> None:
            board = Path(self.wait.board)
            board.rename(board.with_suffix(".kept"))
            if copied:
                board.with_suffix(".copy").rename(board)
            self.look()

        return change

    def meet(self, _: Any) -> None:
        """Go on once the other writer has the board."""
        self.ready.set()
        self.holding.wait(60)

    @property
    def edges(self) -> dict[str, Hook]:
        """Where this attempt is disturbed: before Hermes opens the board, just before and just after its release."""
        insert, commit = (sqlite3.SQLITE_INSERT, "task_events"), (sqlite3.SQLITE_TRANSACTION, "COMMIT")
        return {
            "": {}, "a crowd": {"before": lambda _: self.crowd.wait(60)}, "a writer": {"before": self.meet},
            "a writer that stays": {"before": self.meet}, "released": {"before": self.other("release")}, "replaced": {"before": self.other("replace")},
            "asked again": {"before": self.other("ask_again")}, "no event": {"before": _deny(*insert)}, "no commit": {"before": _deny(*commit)},
            "a lost reply": {"after": _lose}, "removed": {"opening": self.moved(copied=False)}, "swapped": {"opening": self.moved(copied=True)},
            "swapped when open": {"before": self.moved(copied=True)}}[self.during]

    def host(self, real: Callable[[], Any]) -> Callable[[], Any]:
        """The package's own qualified host, with this attempt's edges around what it returned."""
        edges = self.edges

        def at(edge: str, conn: Any = None) -> None:
            if edge in edges:
                edges[edge](conn)

        def qualified() -> Any:
            connect, unblock = real()

            @contextlib.contextmanager
            def connecting(**kw: Any) -> Any:
                at("opening")
                with connect(**kw) as conn:
                    tried: list[str] = []
                    self.tried.append(tried)
                    self.pids.add(os.getpid())
                    conn.set_trace_callback(lambda statement: told(statement, tried))
                    yield conn

            def calling(conn: Any, card: str) -> bool:
                at("before", conn)
                answered = bool(unblock(conn, card))
                at("after", conn)
                return answered

            return connecting, calling

        return qualified

    def held(self, pool: ThreadPoolExecutor) -> Any:
        """The attempt has passed every check and meets another writer, who leaves before it gives up, or after."""
        running = pool.submit(self.guard.resume_saved_wait, self.wait)
        self.ready.wait(60)
        with self.client.writing():
            self.holding.set()
            with contextlib.suppress(TimeoutError):
                running.result(1 if self.during == "a writer" else 60)
            self.waited = self.ready.is_set() and not running.done()
            self.look()
        return running.result(60)

    def outcomes(self) -> list[Any]:
        with ThreadPoolExecutor(CROWD) as pool:
            if self.during.startswith("a writer"):
                return [self.held(pool)]
            return list(pool.map(self.guard.resume_saved_wait, [self.wait] * (CROWD if self.during == "a crowd" else 1)))

    def made(self) -> dict[str, Any]:
        real, patience = self.guard._qualified_host, self.guard._WAIT_MS
        self.guard._qualified_host = self.host(real)
        if self.during == "a writer that stays":
            self.guard._WAIT_MS = 50  # Hermes tries several times; how long each try waits decides nothing
        try:
            said = self.outcomes()
        finally:
            self.guard._qualified_host, self.guard._WAIT_MS = real, patience
        return {"said": [{name: getattr(outcome, name) for name in ("state", "reason", "landing", "event_id")} for outcome in said],
                "tried": self.tried, "ran_in": sorted(self.pids), "between": self.between, "waited": self.waited}


def handle(args: dict[str, Any], **_: Any) -> str:
    if args["do"] == "release":  # what the guard prevents: Hermes's own release, which knows no wait
        Client(args["wait"]["board"]).release(args["wait"]["card_id"])
        found: dict[str, Any] = {}
    elif args["do"] == "facts":
        found = {"qualified": _guard().host_supported(), "origin": _guard().__file__}
    else:
        found = Attempt(args["wait"], args["during"], args["rows"], args["trail"]).made()
    return json.dumps({"pid": os.getpid(), "parent_pid": os.getppid(), **found}, default=repr)


def register(ctx: Any) -> None:
    ctx.register_tool(name="guard", toolset="guard", handler=handle, schema={
        "name": "guard", "description": "Synthetic.", "parameters": {"type": "object", "properties": {
            name: {"type": kind} for name, kind in {"do": "string", "wait": "object", "during": "string", "rows": "string", "trail": "string"}.items()}}})
