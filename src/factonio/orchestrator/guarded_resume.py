"""Release the exact worker wait one saved answer addressed, at most once (`orchestrator.worker_questions` is its caller).

`resume_saved_wait` calls Hermes's public ``unblock_task`` or ``specify_triage_task`` on a single-use connection. A TEMP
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
    promotion_allowed,
    landing_allowed,
    released_event,
)
from ..projections.worker_wait import board_facts as _board_facts, history_refusal, terms_digest as terms_digest
from contextlib import ExitStack
from ..ledger.store import held_history

# SHA-256 of every Hermes source that opens the board or runs `unblock_task`, as exercised by
# `tests.test_guarded_resume`. Each entry is one complete reviewed host, never mixed with another. A changed source is
# unsupported until its difference is reviewed, that suite passes on it and its whole host is added.
_HERMES_050B618B: dict[str, str] = {
    "hermes_cli.kanban_db": "9ae254f82e7953b733b3cb02e80737276c4106fd28f9b8737b0a77449a1e2ea2",
    "hermes_cli.kanban_db_schedule": "5fc29ac5e043f7b31d19f4d472b46a223cd1bea5d7cd9381ec266c4b656c9ded",
    "hermes_cli.kanban_db_connect": "cf9dbcb4e928b704ec9b93f02a2989578f11003857a81991e1942755c20b9e70",
    "hermes_cli.sqlite_util": "803ad632ef26c311b1ceabd18b6b32195f9618ab5a19d46cebe89a6934a2d694",
    "hermes_cli.sqlite_safe_read": "310faa6338af035ba81645e04677e6d46030065ab005f06bcb1b01a054a0ff91",
    "sqlite_support": "756ba10bc0b084b7b33bb0c5b47f5f65b1ca8630d073c2fe0492edf5a60d6ae2",
    "agent.delegation_context": "91a4457268f157ec106a4888ca2c2b8b2fd339c72b6d35529a86108861846ba3",
}
_HOLD = "hermes_cli.kanban_triage.hold"
_PROMOTE = "hermes_cli.kanban_triage.promote"
_HERMES_DB7E4D38 = {**_HERMES_050B618B,
                     "hermes_cli.kanban_db": "e2411bc70675ba0f86606098eeeccd6788eb897f34c2b3fcae789446c4638429"}
QUALIFIED_HOSTS: tuple[dict[str, str], ...] = (
    _HERMES_050B618B,
    # 1.1.0 (064c0c9d): only `kanban_db.build_worker_context` differs, which no resume runs.
    {**_HERMES_050B618B,
     "hermes_cli.kanban_db": "fdce2eee58186f015e4b0aa8b765183dfb66ccde78ad830022c3ad15645c7dec"},
    _HERMES_DB7E4D38,
    # 1.1.2 (d8778557) and 1.1.3 (2973acab). recompute_ready also runs wake_due_scheduled.
    {**_HERMES_DB7E4D38,
     "hermes_cli.kanban_db_schedule": "7946d9af41f7a9a12372499cf9445b156ed957977c8299627fe6608e23b8cbbf"},
    {**_HERMES_050B618B,
     "hermes_cli.kanban_db": "189eea8eca44f6cae931df8a4509243f4436f651f00dd05a08da8f23b7912b95",
     "hermes_cli.kanban_db_schedule": "94372f2890de09588a7718a6c77afa576f226dae27b70d29224dba7832cc08e4",
     _HOLD: "3c409d0273f119488a748aaea15425d387ba4929ba429bb3dc18ad7f4f0374f3",
     _PROMOTE: "f42ca587bbef776b1bd9521ce8ba7f25018c64bd68eba826db05ae0d5599c47c"},
)
# `_schema_shape` of a board those sources initialize.
QUALIFIED_SCHEMA = "42d29ec4609dcd3aa6fe8aa6198289e9a9d542350f1c996bba5b1356e48e50ee"

WAIT_FOR_HOST = "To deliver your answer, the worker must wait until you update Factonio to a version that recognizes this Hermes."
_WAIT_MS = 5000  # one lock wait on the board or the Trail; Hermes retries its own ``BEGIN`` a fixed number of times
_GUARD = "factonio_exact_wait"
_GUARD_ARGS = ("OLD.id", "NEW.id", "NEW.status", "NEW.current_run_id", "NEW.scheduled_until",
               "OLD.title IS NEW.title AND OLD.body IS NEW.body AND OLD.assignee IS NEW.assignee "
               "AND OLD.skills IS NEW.skills AND NEW.claim_lock IS NULL AND NEW.claim_expires IS NULL AND NEW.worker_pid IS NULL",
               "NEW.block_kind", "NEW.block_recurrences")
_TRIGGER = (f"{_GUARD} BEFORE UPDATE ON main.tasks BEGIN SELECT RAISE(ABORT, 'factonio: not the saved wait') "
            f"WHERE {_GUARD}({', '.join(_GUARD_ARGS)}) IS NOT 1; END")
# What Hermes's open would rewrite on a board an older version left behind.
_PENDING_MIGRATION_SQL = (
    "SELECT 1 FROM task_events WHERE kind IN ('ready', 'priority', 'spawn_auto_blocked') "
    "UNION ALL SELECT 1 FROM tasks WHERE status = 'running' AND current_run_id IS NULL LIMIT 1")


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


class _Host(NamedTuple):
    connect: Callable[..., Any]
    unblock: Callable[..., bool]
    specify: Callable[..., bool]
    loop_park: bool


def _qualified_host() -> _Host:
    """Only load version-specific modules after matching the common sources, including kanban_db."""
    hosts = QUALIFIED_HOSTS
    checked: dict[str, ModuleType] = {}
    try:
        while hosts:
            name = next((key for key in hosts[0] if key not in checked), None)
            if name is None:
                break
            module = importlib.import_module(name)
            source = Path(str(module.__file__)).read_bytes()
            digest = hashlib.sha256(source).hexdigest()
            hosts = tuple(host for host in hosts if host.get(name) == digest)
            if not hosts or not _runs_source(module, source):
                raise _Refused("host_unsupported")
            checked[name] = module
    except (ImportError, OSError, SyntaxError) as exc:
        raise _Refused("host_unsupported") from exc
    if not hosts:
        raise _Refused("host_unsupported")
    from hermes_cli.kanban_db import unblock_task
    from hermes_cli.kanban_db_connect import connect_closing

    db = checked["hermes_cli.kanban_db"]
    promote = checked.get(_PROMOTE, db)
    if _HOLD in checked:
        hold = checked[_HOLD]
        if (db.restore_loop_triage is not hold.restore_loop_triage or db.is_loop_parked is not hold.is_loop_parked
                or promote.release_loop_park is not hold.release_loop_park or promote.is_loop_parked is not hold.is_loop_parked):
            raise _Refused("host_unsupported")
    return _Host(connect_closing, unblock_task, promote.specify_triage_task, _PROMOTE in checked)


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
        # A missing optional module is normal on older hosts. Qualification still requires every matched pin.
        stamps = []
        for name in dict.fromkeys(key for host in QUALIFIED_HOSTS for key in host):
            try:
                spec = find_spec(name)
            except ModuleNotFoundError:
                spec = None
            if spec and spec.origin:
                st = os.stat(spec.origin)
                stamps.append((st.st_ino, st.st_mtime_ns, st.st_size))
        return _supported(tuple(stamps))
    except (ImportError, OSError, SyntaxError, ValueError):
        return False


# --- facts -----------------------------------------------------------------------------------------------------------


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


def _require_trail(history: list[ledger.Event], wait: SavedWait) -> None:
    refusal = history_refusal(history, wait)
    if refusal is not None:
        raise _Refused(refusal)


def _preflight(wait: SavedWait) -> _Host:
    """Every check that needs no Hermes connection, so an unsupported or stale attempt never opens one."""
    host = _qualified_host()
    _require_same_file(wait)
    board_health(Path(wait.board))
    refusal = board_refusal(wait, _read_board(wait, qualify=True))
    if refusal is not None:
        raise _Refused(refusal)
    _proof(wait)
    return host


def _proof(wait: SavedWait, locks: ExitStack | None = None) -> None:
    """Distinguish a reader lock from damaged proof, and a contended correction from either."""
    try:
        _require_trail(ledger.read(wait.workstream), wait)
    except ledger.LedgerUnavailable as exc:
        raise _Refused(_ledger_refusal(exc)) from exc
    if locks is not None:
        _require_trail(locks.enter_context(held_history(wait.workstream)), wait)


def _ledger_refusal(exc: ledger.LedgerUnavailable) -> str:
    code = getattr(exc.__context__, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "trail_locked"
    if exc.damaged or code in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
        return "ledger_damaged"
    return "trail_unsupported"


# --- saving the answer a later release needs ---------------------------------------------------------------------------


@contextmanager
def answer_board() -> Iterator[tuple[sqlite3.Connection, BoardFile]]:
    """Factonio's board in one Hermes write transaction and its identity: a clean exit commits, an exception rolls
    back. Host, file and schema are proven as for a release (`Refused`), before Hermes opens the board."""
    connect = _qualified_host().connect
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
            _require_trail(ledger.read(wait.workstream), wait)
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
        self.reset_pending = False
        self.refusal: Optional[str] = None
        self._conn: Optional[sqlite3.Connection] = None
        self._trail = ExitStack()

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

    def _prove(self, old_id: Any, new_id: Any, landing: Any, run_pointer: Any, schedule: Any, unchanged: Any,
               kind: Any, count: Any) -> None:
        wait, conn = self.wait, self._conn
        if conn is None or not conn.in_transaction:
            raise _Refused("guard_unproven")
        if (old_id, new_id, run_pointer, schedule, unchanged) != (wait.card_id, wait.card_id, None, None, 1):
            raise _Refused("unexpected_update")
        _require_same_file(wait, conn)
        board = _board_facts(conn, wait)
        task = board["task"]
        if self.grant is not None and self.reset_pending:
            self._prove_reset(board, landing, kind, count)
            return
        if (kind, count) != (task["block_kind"], task["block_recurrences"]):
            raise _Refused("unexpected_update")
        if self.grant is not None:
            # specify_triage_task commits before its board-wide recompute_ready. Veto unrelated writes:
            # that second transaction can roll back without undoing the release.
            if not promotion_allowed(wait, board, self.grant, landing):
                raise _Refused("unexpected_update")
            return
        # A person can now unblock a triaged Card too. Never let a call chosen for a blocked
        # Card cross that boundary if another run parked it after preflight.
        expected = "triage" if wait.recurrences > 1 else "blocked"
        refusal = board_refusal(wait, board) if task["status"] == expected else "not_waiting"
        if refusal is not None:
            raise _Refused(refusal)
        if not landing_allowed(wait, board, landing):
            raise _Refused("unexpected_update")
        _proof(wait, self._trail)
        last = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'task_events'").fetchone()
        # The receipt names specified, not the preceding triage_escalation_recovered.
        self.grant = Grant(landing, int(last[0]) + (2 if self.reset_pending else 1), self.reset_pending)

    def _prove_reset(self, board: dict[str, Any], landing: Any, kind: Any, count: Any) -> None:
        """release_loop_park clears only this loop's counter, before either audit event."""
        task = board["task"]
        prior = dict(board, task=dict(task, status="triage"))
        if ((task["status"], landing, kind, count) != ("todo", "todo", None, 0)
                or board_refusal(self.wait, prior) is not None):
            raise _Refused("unexpected_update")
        self.reset_pending = False

    def release_trail(self) -> None:
        self._trail.close()


# --- the attempt -----------------------------------------------------------------------------------------------------


def _attempt(wait: SavedWait, guard: _Guard) -> bool:
    host = _preflight(wait)
    triage = wait.recurrences > 1  # proven against the block event and status in preflight and again by the trigger
    release = host.specify if triage else host.unblock
    with host.connect(db_path=Path(wait.board)) as conn:
        guard.reset_pending = triage and host.loop_park
        guard.arm(conn)
        try:
            if host.loop_park:
                return release(conn, wait.card_id, allow_loop_parked=True)
            return release(conn, wait.card_id)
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
    except ledger.LedgerUnavailable as exc:
        # Opening the board also reads the ledger's switch cutoff, before the proof.
        failure = _ledger_refusal(exc)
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
