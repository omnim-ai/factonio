"""Release the exact worker wait one saved answer addressed, at most once (`orchestrator.worker_questions` is its caller).

`resume_saved_wait` makes one attempt through Hermes's public ``unblock_task`` on its own single-use connection. A TEMP
trigger on that connection vetoes every update of ``tasks`` unless `projections.guarded_resume` proves the original
wait from facts read inside Hermes's write transaction. Order: the board writer (Hermes's ``BEGIN IMMEDIATE``), then
the Decision Trail writer (taken by the guard, no row written), both held until Hermes commits or rolls back; the
request tool takes them in the same order, so a correction is either visible to the proof or finds the wait closed.

Only the pinned Hermes sources and board schema are supported; anything else is refused before Hermes opens the board,
because its open may create, migrate or repair one.
A backup continuing the board's event history is the same board. A board removed between the checks and
Hermes's open is re-created empty and then refused
(issue #532); upgrade when Hermes gives a board an immutable id and an open that never creates.
"""

from __future__ import annotations

import hashlib
import importlib
import inspect
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from types import CodeType, FunctionType, ModuleType
from typing import Any, Callable, Iterator, NamedTuple, Optional

from ..foundation.store_kanban import (
    WORKSTREAM_SELECT,
    board_file,
    board_mark,
    continues_from,
    board_health,
    board_txn,
    open_kanban_ro,
    read_snapshot,
    resolve_kanban_db_path,
)
from ..foundation.store_kanban import host_add_comment as host_add_comment  # what `worker_questions` writes on `answer_board`
from .. import ledger
from ..projections.guarded_resume import (
    Grant,
    ResumeOutcome,
    SavedWait,
    board_refusal,
    landing_allowed,
    released_event,
    trail_refusal,
)
from ..projections.interventions import BOUND_DECISIONS
from ..trail.store import (
    SCHEMA_VERSION,
    enrich,
    query_trail_ro,
    read_trail_snapshot,
    resolve_db_path,
    trail_health,
)
from ..verification.panel_parts.stamps import parse_json_list

# SHA-256 of every Hermes source that opens the board or runs `unblock_task`, as exercised by
# `tests.test_guarded_resume`. Each entry is one complete reviewed host, never mixed with another. A changed source is
# unsupported until its difference is reviewed, that suite passes on it and its whole host is added.
_HERMES_050B618B: dict[str, str] = {
    "hermes_cli.kanban_db": "9ae254f82e7953b733b3cb02e80737276c4106fd28f9b8737b0a77449a1e2ea2",
    "hermes_cli.kanban_db_connect": "cf9dbcb4e928b704ec9b93f02a2989578f11003857a81991e1942755c20b9e70",
    "hermes_cli.sqlite_util": "803ad632ef26c311b1ceabd18b6b32195f9618ab5a19d46cebe89a6934a2d694",
    "hermes_cli.sqlite_safe_read": "310faa6338af035ba81645e04677e6d46030065ab005f06bcb1b01a054a0ff91",
    "sqlite_support": "756ba10bc0b084b7b33bb0c5b47f5f65b1ca8630d073c2fe0492edf5a60d6ae2",
    "agent.delegation_context": "91a4457268f157ec106a4888ca2c2b8b2fd339c72b6d35529a86108861846ba3",
}
QUALIFIED_HOSTS: tuple[dict[str, str], ...] = (
    _HERMES_050B618B,
    # 1.1.0 (064c0c9d): only `kanban_db.build_worker_context` differs, which no resume runs.
    {**_HERMES_050B618B,
     "hermes_cli.kanban_db": "fdce2eee58186f015e4b0aa8b765183dfb66ccde78ad830022c3ad15645c7dec"},
    # db7e4d38: beside that, only `kanban_db._claim_and_open_run` differs, which notes the model of the run. No resume runs it.
    {**_HERMES_050B618B,
     "hermes_cli.kanban_db": "e2411bc70675ba0f86606098eeeccd6788eb897f34c2b3fcae789446c4638429"},
)
# `_schema_shape` of a board those sources initialize.
QUALIFIED_SCHEMA = "42d29ec4609dcd3aa6fe8aa6198289e9a9d542350f1c996bba5b1356e48e50ee"

WAIT_FOR_HOST = "To deliver your answer, the worker must wait until you update Factonio to a version that recognizes this Hermes."
_WAIT_MS = 5000  # one lock wait on the board or the Trail; Hermes retries its own ``BEGIN`` a fixed number of times
# The whole `trail_health` verdict when another connection still kept readers out after its wait (SQLITE_BUSY). Matched
# exactly: any other text, even one that mentions a lock, is not proof of one.
_TRAIL_LOCKED = "unreadable (database is locked)"
_GUARD = "factonio_exact_wait"
_GUARD_ARGS = ("OLD.id", "NEW.id", "NEW.status", "NEW.current_run_id", "NEW.scheduled_until")
_TRIGGER = (f"{_GUARD} BEFORE UPDATE ON main.tasks BEGIN SELECT RAISE(ABORT, 'factonio: not the saved wait') "
            f"WHERE {_GUARD}({', '.join(_GUARD_ARGS)}) IS NOT 1; END")

_TASK_SQL = (f"SELECT id, {WORKSTREAM_SELECT}, assignee, status, skills, block_kind, block_recurrences, "
             "scheduled_until, claim_lock, claim_expires, worker_pid, current_run_id FROM tasks WHERE id = ?")
_RUNS_SQL = "SELECT id, profile, status, outcome, ended_at FROM task_runs WHERE task_id = ? ORDER BY id"
_EVENTS_SQL = "SELECT id, kind, run_id, payload FROM task_events WHERE task_id = ? ORDER BY id"
# What Hermes's open would rewrite on a board an older version left behind.
_PENDING_MIGRATION_SQL = (
    "SELECT 1 FROM task_events WHERE kind IN ('ready', 'priority', 'spawn_auto_blocked') "
    "UNION ALL SELECT 1 FROM tasks WHERE status = 'running' AND current_run_id IS NULL LIMIT 1")

Unblock = Callable[[Any, str], bool]


class _Refused(Exception):
    """Refused before or inside the attempt; ``str()`` is the outcome's reason code."""


Refused = _Refused  # the name `worker_questions` catches


class BoardFile(NamedTuple):
    """The identity of one `kanban.db`, as a `SavedWait` keeps it."""

    board: str
    generation: str
    device: int


# --- host and storage ------------------------------------------------------------------------------------------------


def _runs_source(module: ModuleType, source: bytes) -> bool:
    """Whether every top-level function ``module`` runs is the one ``source`` defines: a process that outlived a
    Hermes update, or a replaced function, runs other code than the file on disk."""
    code = compile(source, str(module.__file__), "exec", dont_inherit=True)
    functions = {c.co_name: c for c in code.co_consts  # the last of a name wins, as it does on import
                 if isinstance(c, CodeType) and c.co_flags & inspect.CO_OPTIMIZED  # no class body
                 and not c.co_name.startswith(("<", "__"))}  # nor an expression or annotations
    live = {name: inspect.unwrap(vars(module).get(name, module)) for name in functions}
    return all(isinstance(f, FunctionType) and f.__code__ == functions[name] for name, f in live.items())


def _qualified_host() -> tuple[Callable[..., Any], Unblock]:
    """Hermes's public ``(connect_closing, unblock_task)``, only from exactly the sources of one qualified host."""
    hosts = QUALIFIED_HOSTS
    for name in _HERMES_050B618B:
        module = importlib.import_module(name)
        source = Path(str(module.__file__)).read_bytes()
        digest = hashlib.sha256(source).hexdigest()
        hosts = tuple(host for host in hosts if host[name] == digest)
        if not hosts or not _runs_source(module, source):
            raise _Refused("host_unsupported")
    from hermes_cli.kanban_db import unblock_task
    from hermes_cli.kanban_db_connect import connect_closing

    return connect_closing, unblock_task


def _require_same_file(wait: SavedWait | BoardFile, conn: sqlite3.Connection | None = None) -> None:
    st = os.lstat(wait.board)
    try:
        mark = json.loads(wait.generation)
    except (ValueError, TypeError):
        raise _Refused("board_replaced") from None
    if (os.path.realpath(wait.board) != wait.board or st.st_dev != wait.device or st.st_nlink != 1
            or conn is not None and not continues_from(conn, mark)):
        raise _Refused("board_replaced")


def _schema_shape(conn: sqlite3.Connection) -> str:
    """Digest of every permanent schema object: each table's columns in any order (a migrated board appends them) and
    whether its ids are never reused, each index, and any trigger or view."""
    shape: list[list[Any]] = []
    for kind, name, table, sql in conn.execute("SELECT type, name, tbl_name, sql FROM main.sqlite_master").fetchall():
        text = " ".join(str(sql or "").split())
        if kind == "table":
            columns = conn.execute("SELECT name, type, \"notnull\", dflt_value, pk, hidden FROM "
                                   "pragma_table_xinfo(?, 'main')", (name,)).fetchall()
            shape.append([kind, name, "AUTOINCREMENT" in text.upper(), sorted([list(c) for c in columns], key=repr)])
        else:
            shape.append([kind, name, table, text])
    return hashlib.sha256(json.dumps(sorted(shape, key=repr)).encode("utf-8")).hexdigest()


def _require_storage(conn: sqlite3.Connection) -> None:
    if _schema_shape(conn) != QUALIFIED_SCHEMA or conn.execute(_PENDING_MIGRATION_SQL).fetchone() is not None:
        raise _Refused("storage_unsupported")


def _require_sound(conn: sqlite3.Connection) -> None:
    _require_storage(conn)
    if [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()] != ["ok"]:
        raise _Refused("storage_unsupported")


@lru_cache(maxsize=1)
def _supported(_stamps: tuple[tuple[int, int, int], ...]) -> bool:
    try:
        _qualified_host()
    except _Refused:
        return False
    return True


def host_supported() -> bool:
    """Whether this process runs a qualified Hermes, checked again when a source file changes. For display only: every
    write proves its host itself."""
    try:
        stats = [os.stat(str(getattr(find_spec(name), "origin", None))) for name in _HERMES_050B618B]
        return _supported(tuple((st.st_ino, st.st_mtime_ns, st.st_size) for st in stats))
    except (ImportError, OSError, SyntaxError, ValueError):
        return False


# --- facts -----------------------------------------------------------------------------------------------------------


def _event(row: sqlite3.Row) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload"]) if row["payload"] is not None else None
    except (TypeError, ValueError, RecursionError):
        payload = "unreadable"  # no payload rule accepts a string
    return {**dict(row), "payload": payload}


def _board_facts(conn: sqlite3.Connection, wait: SavedWait) -> dict[str, Any]:
    card = (wait.card_id,)
    task = conn.execute(_TASK_SQL, card).fetchone()
    comment = conn.execute("SELECT id, task_id FROM task_comments WHERE id = ?", (wait.comment_id,)).fetchone()
    return {"task": dict(task) if task else None, "skills": parse_json_list(task["skills"]) if task else [],
            "events": [_event(r) for r in conn.execute(_EVENTS_SQL, card).fetchall()],
            "runs": [dict(r) for r in conn.execute(_RUNS_SQL, card).fetchall()],
            "comment": dict(comment) if comment else None}


@contextmanager
def _board_snapshot(identity: SavedWait | BoardFile, *, qualify: bool = False) -> Iterator[sqlite3.Connection]:
    """One read-only snapshot of exactly the board file ``identity`` names, before and after the read; ``qualify`` also
    requires a sound, supported board first."""
    _require_same_file(identity)
    conn = open_kanban_ro(identity.board, strict=True)
    if conn is None:
        raise _Refused("board_replaced")
    with closing(conn), read_snapshot(conn):
        if qualify:
            _require_sound(conn)
        _require_same_file(identity, conn)
        yield conn
    _require_same_file(identity)


def _read_board(wait: SavedWait, *, qualify: bool = False) -> dict[str, Any]:
    with _board_snapshot(wait, qualify=qualify) as conn:
        return _board_facts(conn, wait)


def _require_trail(conn: sqlite3.Connection, wait: SavedWait) -> None:
    """Raise unless the Decision Trail on ``conn`` has the current schema and proves the wait's request."""
    version = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
    if version is None or version[0] != SCHEMA_VERSION:
        raise _Refused("trail_unsupported")
    marks = ", ".join("?" for _ in BOUND_DECISIONS)
    requests = conn.execute(f"SELECT * FROM decisions WHERE card_id = ? AND decision IN ({marks}) ORDER BY rowid",
                            (wait.card_id, *BOUND_DECISIONS)).fetchall()
    stamp = hashlib.sha256(os.fsencode(wait.board)).hexdigest()
    boards = [e.data.get("board") for e in ledger.read(wait.workstream) if e.type == "request.accepted"]
    refusal = trail_refusal(wait, {
        "boards": [{"decision": "request.accepted", "evidence": {"board": wait.board if board == stamp else None}}
                   for board in boards],
        "requests": enrich(conn, requests)})
    if refusal is not None:
        raise _Refused(refusal)


def _trail_path() -> Path:
    path = resolve_db_path(None)
    problem = trail_health(path, write_probe=False)
    if problem is not None:
        raise _Refused("trail_locked" if problem == _TRAIL_LOCKED else "trail_unsupported")
    return path


def _preflight(wait: SavedWait) -> tuple[Callable[..., Any], Unblock]:
    """Every check that needs no Hermes connection, so an unsupported or stale attempt never opens one."""
    host = _qualified_host()
    _require_same_file(wait)
    board_health(Path(wait.board))
    refusal = board_refusal(wait, _read_board(wait, qualify=True))
    if refusal is not None:
        raise _Refused(refusal)
    with closing(query_trail_ro(_trail_path())) as trail, read_trail_snapshot(trail):
        _require_trail(trail, wait)
    return host


# --- saving the answer a later release needs ---------------------------------------------------------------------------


@contextmanager
def answer_board() -> Iterator[tuple[sqlite3.Connection, BoardFile]]:
    """Factonio's board in one Hermes write transaction and its identity: a clean exit commits, an exception rolls
    back. Host, file and schema are proven as for a release (`Refused`), before Hermes opens the board."""
    connect, _ = _qualified_host()
    real = os.path.realpath(resolve_kanban_db_path())
    reader = open_kanban_ro(real, strict=True)
    if reader is None:
        raise _Refused("board_replaced")
    with closing(reader):
        file = BoardFile(real, json.dumps(board_mark(reader)), os.lstat(real).st_dev)
    with _board_snapshot(file, qualify=True):
        pass
    with connect(db_path=Path(real)) as conn, board_txn(conn):
        _require_same_file(file, conn)
        _require_storage(conn)
        yield conn, file


def wait_refusal(conn: sqlite3.Connection, wait: SavedWait) -> Optional[str]:
    """Why ``wait`` could not be released from the board on ``conn`` and the Decision Trail now, or ``None``. The Trail
    read is over on return, so an append may follow on any journal mode."""
    refusal = board_refusal(wait, _board_facts(conn, wait))
    if refusal is None:
        try:
            with closing(query_trail_ro(_trail_path())) as trail:
                _require_trail(trail, wait)
        except _Refused as exc:
            return str(exc)
    return refusal


# --- the guard -------------------------------------------------------------------------------------------------------


class _Guard:
    """The veto of one attempt on one connection. ``grant`` is set only by a proof made inside Hermes's transaction;
    ``refusal`` says why there is none. `release_trail` ends the Trail exclusion once that transaction is over."""

    def __init__(self, wait: SavedWait) -> None:
        self.wait = wait
        self.grant: Optional[Grant] = None
        self.refusal: Optional[str] = None
        self._conn: Optional[sqlite3.Connection] = None
        self._trail: Optional[sqlite3.Connection] = None

    def arm(self, conn: sqlite3.Connection) -> None:
        """Install the trigger on a fresh connection to the saved board and prove it is exactly in force."""
        attached = {str(r[1]) for r in conn.execute("PRAGMA database_list").fetchall()} - {"main", "temp"}
        if conn.in_transaction or attached or board_file(conn) != self.wait.board:
            raise _Refused("board_replaced")
        _require_same_file(self.wait, conn)
        _require_storage(conn)
        conn.execute(f"PRAGMA busy_timeout={_WAIT_MS}")
        conn.create_function(_GUARD, len(_GUARD_ARGS), self._allow)  # never deterministic: SQLite may not cache it
        conn.execute(f"CREATE TEMP TRIGGER {_TRIGGER}")
        installed = [tuple(r) for r in conn.execute("SELECT type, name, tbl_name, sql FROM temp.sqlite_master")]
        functions = [tuple(r) for r in conn.execute("SELECT builtin, type, narg FROM pragma_function_list WHERE name = ?",
                                                    (_GUARD,))]
        if (installed != [("trigger", _GUARD, "tasks", f"CREATE TRIGGER {_TRIGGER}")]
                or functions != [(0, "s", len(_GUARD_ARGS))] or conn.in_transaction
                or conn.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER) is not True):
            raise _Refused("guard_unproven")
        self._conn = conn

    def _allow(self, *update: Any) -> int:
        """The SQL function: ``1`` for the one proven release, else ``0`` with the reason kept. Any failure to prove
        it is a veto, so nothing escapes into SQLite."""
        try:
            self._prove(*update)
        except _Refused as exc:
            self.refusal = str(exc)
        except Exception:
            self.refusal = "proof_unavailable"
        return 1 if self.refusal is None else 0

    def _prove(self, old_id: Any, new_id: Any, landing: Any, run_pointer: Any, schedule: Any) -> None:
        wait, conn = self.wait, self._conn
        if conn is None or self.grant is not None or not conn.in_transaction:
            raise _Refused("guard_unproven")
        if (old_id, new_id, run_pointer, schedule) != (wait.card_id, wait.card_id, None, None):
            raise _Refused("unexpected_update")
        _require_same_file(wait, conn)
        board = _board_facts(conn, wait)
        refusal = board_refusal(wait, board)
        if refusal is not None:
            raise _Refused(refusal)
        if not landing_allowed(wait, board, landing):
            raise _Refused("unexpected_update")
        self._trail = sqlite3.connect(f"{_trail_path().resolve().as_uri()}?mode=rw", uri=True, timeout=_WAIT_MS / 1000)
        self._trail.row_factory = sqlite3.Row
        self._trail.execute("BEGIN IMMEDIATE")  # excludes a correction from any other board too, until released
        _require_trail(self._trail, wait)
        last = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'task_events'").fetchone()
        self.grant = Grant(landing=landing, event_id=int(last[0]) + 1)

    def release_trail(self) -> None:
        if self._trail is not None:
            self._trail.close()  # rolls back: nothing was written


# --- the attempt -----------------------------------------------------------------------------------------------------


def _attempt(wait: SavedWait, guard: _Guard) -> bool:
    connect, unblock = _preflight(wait)
    with connect(db_path=Path(wait.board)) as conn:
        guard.arm(conn)
        try:
            return unblock(conn, wait.card_id)
        finally:
            guard.release_trail()


def resume_saved_wait(wait: SavedWait) -> ResumeOutcome:
    """Release ``wait`` once if it is still exactly the Card's current wait (`ResumeOutcome`). Never records an answer,
    adds a comment, starts a worker, retries or retargets; a later call proves everything again from ``wait``."""
    if type(wait) is not SavedWait:
        return ResumeOutcome("refused", "evidence_malformed")
    guard, answered, failure = _Guard(wait), False, "not_waiting"
    try:
        answered = _attempt(wait, guard)
    except _Refused as exc:
        failure = str(exc)
    except Exception:  # Hermes, SQLite or the filesystem: whether anything committed is settled below, never assumed
        failure = "unavailable"
    if guard.grant is None:  # the guard let no update through, so nothing was released
        return ResumeOutcome("unknown", "unguarded") if answered else ResumeOutcome("refused", guard.refusal or failure)
    return _settle(wait, guard.grant, answered)


def _settle(wait: SavedWait, grant: Grant, answered: bool) -> ResumeOutcome:
    """What a granted attempt did, from a fresh read of the board. Without Hermes's own answer a matching event may be
    another client's, so it stays ``unknown``; the wait still standing proves the rollback."""
    try:
        board = _read_board(wait)
    except Exception:  # an unreadable board proves neither side
        return ResumeOutcome("unknown", "readback_unavailable")
    if answered and released_event(wait, board, grant):
        return ResumeOutcome("released", "released", grant.landing, grant.event_id)
    if board_refusal(wait, board) is None:
        return ResumeOutcome("refused", "rolled_back")
    return ResumeOutcome("unknown", "release_unconfirmed")
