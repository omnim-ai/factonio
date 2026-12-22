"""The I/O shell of shared host resource slots: ``<root HERMES_HOME>/plugin-data/factonio/resources.db`` (FIFO request
rows per hold and resource, one ``slots`` row per held label), each hold's job lifetime and `Reservation`, the handle a
hook run uses to queue, take, run under and release its slots. Every decision is `resource_slots`'s; every write is
one short ``BEGIN IMMEDIATE`` transaction, never held across a sleep or a command.

Ownership lasts as long as the hook's job, not its runner. Each hold has a lock file
``resource-holds/<hold>.lock`` that the runner creates and ``flock``s, and every command the hook runs inherits that
open descriptor, not close-on-exec (`git_cli.inherit_descriptors`), so every process of the job holds the lock,
including a child that starts its own session or process group. A hold is released only when its lock can be taken:
the positive evidence that every process of its job has ended. No pid, process group or environment marker is
consulted, so a reused pid changes nothing, and releasing a slot never signals any process.

shortcut: a process that deliberately closes the descriptors it inherits (a true daemon) is outside this tracking,
so its label can be handed out while it still runs; upgrade to cgroups if hooks need to start such daemons.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import sqlite3
import stat
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from ...config.config import PLUGIN_ID, get_root_hermes_home_path, resolve_host_resources, settings_lock
from ...foundation.git_cli import inherit_descriptors
from ...foundation.sqlite_tx import immediate_transaction, read_snapshot
from . import resource_slots as core
from .host_lock import HostLockGate

DB_NAME = "resources.db"
RESOURCE_ENV_PREFIX = "FACTONIO_RESOURCE_"
# Comma-separated hold ids of every managed hook a process runs inside, outermost first: how a nested hold finds the
# holds it runs within. Trusted only for holds whose lock file the process holds open (`inherited_holds`).
HOLD_ENV = "FACTONIO_HOLD_IDS"
# Comma-separated ``<descriptor>:<hold>`` pairs: where the managed runner handed each hold's lock down to the command.
FD_ENV = "FACTONIO_HOLD_FDS"
POLL_INTERVAL_S = 0.5
# An unchanged wait is reported again this often, well inside `live_progress.MIN_STALE_S`: a long wait stays live.
WAIT_REFRESH_S = 60.0
# Polls in a row that must find the same cycle before its victim gives up, so a hold mid-release is never blamed.
DEADLOCK_CONFIRM_POLLS = 2
BUSY_TIMEOUT_MS = 10_000
SCHEMA_VERSION = 4
LOCK_WAIT_MESSAGE = ("Waiting for the host hook lock: an exclusive hook runs or waits; the slots are taken together "
                     "with it")
CapacityFn = Callable[[], core.Capacities]
_FD_ENTRY_RE = re.compile(r"([0-9]{1,9}):([0-9a-f]{32})")

SCHEMA_SQL = (
    "CREATE TABLE IF NOT EXISTS requests (id INTEGER PRIMARY KEY AUTOINCREMENT, hold TEXT NOT NULL, "
    "resource TEXT NOT NULL, needed INTEGER NOT NULL CHECK (needed >= 1), card_id TEXT, hook TEXT NOT NULL, "
    "repo TEXT NOT NULL, queued_at REAL NOT NULL, acquired_at REAL, within TEXT NOT NULL DEFAULT '', "
    "lock_wait INTEGER NOT NULL DEFAULT 0 CHECK (lock_wait IN (0, 1)), UNIQUE (hold, resource))",
    "CREATE INDEX IF NOT EXISTS requests_by_resource ON requests (resource, id)",
    "CREATE TABLE IF NOT EXISTS slots (resource TEXT NOT NULL, label TEXT NOT NULL, request_id INTEGER NOT NULL, "
    "PRIMARY KEY (resource, label))",
)
# The columns this version reads and writes: a store at SCHEMA_VERSION lacking any of them is broken, never empty.
_COLUMNS = {"requests": {"id", "hold", "resource", "needed", "card_id", "hook", "repo", "queued_at", "acquired_at",
                         "within", "lock_wait"},
            "slots": {"resource", "label", "request_id"}}
_ROWS_SQL = "SELECT r.*, s.label FROM requests r LEFT JOIN slots s ON s.request_id = r.id ORDER BY r.id, s.label"


class ResourceStoreError(RuntimeError):
    """`resources.db` or the hold lock files cannot be used: an infrastructure error, never empty capacity."""


class ResourceDeadlock(RuntimeError):
    """The hook's wait could never end: it closes a cycle of nested holds, and it gave up so the others can run."""


def plugin_dir() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID


def resources_db_path() -> Path:
    return plugin_dir() / DB_NAME


def _lock_path(hold: str) -> Path:
    return plugin_dir() / "resource-holds" / f"{hold}.lock"


def resource_env(labels: Mapping[str, tuple[str, ...]]) -> dict[str, str]:
    """``FACTONIO_RESOURCE_<NAME>`` = comma-separated labels of each allocation actually held."""
    return {RESOURCE_ENV_PREFIX + name.upper(): ",".join(held) for name, held in labels.items()}


def hold_env(holds: Mapping[str, int]) -> dict[str, str]:
    """`HOLD_ENV` and `FD_ENV` for a command run within ``holds`` (``{hold: descriptor}``, outermost first, each lock
    passed down at that descriptor); ``{}`` for none."""
    if not holds:
        return {}
    return {HOLD_ENV: ",".join(holds), FD_ENV: ",".join(f"{fd}:{hold}" for hold, fd in holds.items())}


def _holds_lock(fd: int, hold: str) -> bool:
    """Whether ``fd`` is open on ``hold``'s lock file (same device and inode) and is the job's own locked copy: the
    lock is held, and taking it again through ``fd`` is a no-op only for the holder (anyone else is refused)."""
    try:
        opened, lock = os.fstat(fd), os.lstat(_lock_path(hold))
    except OSError:
        return False
    if (opened.st_dev, opened.st_ino) != (lock.st_dev, lock.st_ino) or _job_ended(hold):
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def inherited_holds() -> dict[str, int]:
    """``{hold: descriptor}`` of the holds this process runs within, in `HOLD_ENV` order (outermost first). A hold is
    kept only when `FD_ENV` names a descriptor for it that `_holds_lock`; every other entry is ignored, so a forged
    or stale value grants nothing. Reads no process table and no store."""
    named: dict[str, int] = {}
    for entry in os.environ.get(FD_ENV, "").split(","):
        match = _FD_ENTRY_RE.fullmatch(entry)
        if match is not None:
            named.setdefault(match[2], int(match[1]))
    out: dict[str, int] = {}
    for hold in os.environ.get(HOLD_ENV, "").split(","):
        fd = named.get(hold)
        if fd is not None and hold not in out and _holds_lock(fd, hold):
            out[hold] = fd
    return out


def _store_exists(path: Path) -> bool:
    """``False`` only when no ``path`` exists (no holders yet); ``True`` for a regular file. Anything else at ``path``
    (a directory, symlink, socket) or a failed lookup is `ResourceStoreError`: an unusable store, never an empty one."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ResourceStoreError(f"{DB_NAME} is unavailable: {type(exc).__name__}") from exc
    if not stat.S_ISREG(mode):
        raise ResourceStoreError(f"{DB_NAME} is unavailable: not a regular file")
    return True


def _connect() -> sqlite3.Connection:
    """Writable connection to the private (``0600``) store, its tables set up in one ``BEGIN IMMEDIATE`` transaction
    only when it is still blank, so racing first writers simply wait for each other. Any other layout this version
    does not read (older, newer, version-less or incomplete) is refused untouched: its rows may name holds that are
    still live, so it is never rebuilt."""
    path = resources_db_path()
    conn: Optional[sqlite3.Connection] = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _store_exists(path):
            os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        conn.row_factory = sqlite3.Row
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            with immediate_transaction(conn):
                problem = _schema_state(conn)
                if problem == "blank":
                    for statement in SCHEMA_SQL:
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                elif problem is not None:
                    raise ResourceStoreError(f"{DB_NAME} is unusable: {problem}")
    except (OSError, sqlite3.Error, ResourceStoreError) as exc:
        if conn is not None:
            conn.close()
        if isinstance(exc, ResourceStoreError):
            raise
        raise ResourceStoreError(f"{DB_NAME} is unavailable: {type(exc).__name__}") from exc
    return conn


@contextlib.contextmanager
def _capacity_lock() -> Iterator[None]:
    """Hold the lock every ``settings.resources`` save takes (`config.settings_lock`), so capacity can't change between
    reading it and committing the grant decided on it. Taken before the store's own lock, the order a save uses.
    `ResourceStoreError` when it can't be taken: capacity that may change underneath authorizes no grant.

    shortcut: an edit of ``config.yaml`` by hand takes no lock, so one made while a poll runs may count only from the
    next poll; upgrade if hand edits must be exact too."""
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(settings_lock())
        except (OSError, RuntimeError) as exc:
            raise ResourceStoreError(f"cannot lock the host settings: {type(exc).__name__}") from exc
        yield


@contextlib.contextmanager
def _write() -> Iterator[sqlite3.Connection]:
    """One reaped ``BEGIN IMMEDIATE`` transaction; any SQLite failure is a `ResourceStoreError`."""
    with closing(_connect()) as conn:
        try:
            with immediate_transaction(conn):
                problem = _schema_state(conn)
                if problem is not None:
                    raise ResourceStoreError(f"{DB_NAME} is unusable: {problem}")
                _reap(conn)
                yield conn
        except sqlite3.Error as exc:
            raise ResourceStoreError(f"{DB_NAME} write failed: {type(exc).__name__}") from exc


def _job_ended(hold: str, *, forget: bool = False) -> bool:
    """Whether ``hold``'s lock is free (or gone): no process of its job holds it any more. ``forget`` removes a
    free lock file while holding it. Any doubt (an unopenable file) counts as still running."""
    try:
        fd = os.open(_lock_path(hold), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    else:
        if forget:
            with contextlib.suppress(OSError):
                _lock_path(hold).unlink()
        return True
    finally:
        os.close(fd)


def _reap(conn: sqlite3.Connection) -> None:
    holds = [str(r[0]) for r in conn.execute("SELECT DISTINCT hold FROM requests").fetchall()]
    dead = [(h,) for h in holds if _job_ended(h, forget=True)]
    conn.executemany("DELETE FROM slots WHERE request_id IN (SELECT id FROM requests WHERE hold = ?)", dead)
    conn.executemany("DELETE FROM requests WHERE hold = ?", dead)


def _rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(_ROWS_SQL).fetchall()]


def _schema_state(conn: sqlite3.Connection) -> Optional[str]:
    """Inside a read transaction: ``None`` for this version's complete layout, ``"blank"`` for a store `_connect`
    created but has not set up yet (no version, no table: it can hold no rows), else what is wrong with it."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    columns: dict[str, set[str]] = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        columns[str(table)] = {str(c[0]) for c in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
    if not version and not columns:
        return "blank"
    if version != SCHEMA_VERSION:
        return f"schema version {version} is not {SCHEMA_VERSION}"
    for table, needed in _COLUMNS.items():
        if not needed <= columns.get(table, set()):
            return f"the {table} table is missing or incomplete"
    return None


def live_rows() -> list[dict[str, Any]]:
    """Read-only snapshot of every live hold's rows (`mode=ro`, nothing written, schema and rows read in one
    transaction); ``[]`` only for an absent or never set up store and `ResourceStoreError` for an unusable,
    unreadable, incomplete or incompatible one (never an idle reading of a broken store)."""
    path = resources_db_path()
    if not _store_exists(path):
        return []
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None,
                                     timeout=BUSY_TIMEOUT_MS / 1000)) as conn:
            conn.row_factory = sqlite3.Row
            with read_snapshot(conn):
                problem = _schema_state(conn)
                if problem == "blank":
                    return []
                if problem is not None:
                    raise ResourceStoreError(f"{DB_NAME} is unusable: {problem}")
                rows = _rows(conn)
    except sqlite3.Error as exc:
        raise ResourceStoreError(f"{DB_NAME} is unreadable: {type(exc).__name__}") from exc
    ended = {h for h in {r["hold"] for r in rows} if _job_ended(h)}
    return [r for r in rows if r["hold"] not in ended]


def live_board() -> dict[str, dict[str, Any]]:
    """`resource_slots.board` of this host's capacity and one live snapshot (read-only). ``ValueError`` for an invalid
    ``settings.resources``, `ResourceStoreError` for an unreadable store."""
    capacities = resolve_host_resources()
    return core.board(live_rows(), capacities)


def waiting_card_ids() -> frozenset[str]:
    """Kanban Card ids whose live run is queued for a slot right now (read-only)."""
    return frozenset(r["card_id"] for r in live_rows() if r["acquired_at"] is None and r["card_id"])


class Reservation:
    """One hook run's claim: queued (its FIFO places) on creation, `poll`-ed for its slots, run under `running`, then
    `close`-d. ``labels`` holds the granted allocation. With a ``gate`` (a scheduled hook that does not inherit the
    host hook lock) the slots and the host lock are taken together or not at all, so no slot is held while waiting
    for the lock: `take_host` hands the lock to the run."""

    def __init__(self, claims: Mapping[str, int], hook: str, repo: str, *,
                 gate: Optional[HostLockGate] = None) -> None:
        self.hold = uuid.uuid4().hex
        self._within = inherited_holds()
        self.chain = tuple(self._within)
        self.labels: dict[str, tuple[str, ...]] = {}
        self.gate = gate
        self._host: Optional[tuple[int, float]] = None
        self._first = sorted(claims.items())[0]
        self._message: Optional[str] = None
        self._told = 0.0  # monotonic time of the last reported wait
        self._cycles = 0
        self._fd: Optional[int] = None
        path = _lock_path(self.hold)
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._discard()
            raise ResourceStoreError(f"cannot create the hold lock: {type(exc).__name__}") from exc
        card = (os.environ.get("HERMES_KANBAN_TASK") or "").strip() or None
        try:
            with _write() as conn:
                conn.executemany(
                    "INSERT INTO requests (hold, resource, needed, card_id, hook, repo, queued_at, within) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(self.hold, name, count, card, hook, repo, time.time(), ",".join(self.chain))
                     for name, count in sorted(claims.items())])
        except BaseException:
            self._discard()
            raise

    def _unlock(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _discard(self) -> None:
        """A failed queueing: no row names this hold, so the lock file it created goes with the descriptor."""
        created = self._fd is not None
        self._unlock()
        if created:
            with contextlib.suppress(OSError):
                _lock_path(self.hold).unlink()

    def env(self) -> dict[str, str]:
        """The held `resource_env` plus the `hold_env` of this hold within its chain."""
        own = {self.hold: self._fd} if self._fd is not None else {}
        return {**resource_env(self.labels), **hold_env({**self._within, **own})}

    def take_host(self) -> Optional[tuple[int, float]]:
        """The host hook lock `poll` took with the slots (``(descriptor, first try)`` for `host_hook_lock`), now the
        caller's to close; ``None`` without a ``gate``."""
        host, self._host = self._host, None
        return host

    def poll(self, capacities_fn: CapacityFn = resolve_host_resources) -> Optional[list[dict[str, Any]]]:
        """Take every claimed slot (and, with a ``gate``, the host hook lock) now if `resource_slots.admission`
        allows (``None``), else the wait event when its message changed or `WAIT_REFRESH_S` passed since the last one
        (``[]`` otherwise). A hook whose slots are free but whose lock is not is marked ``lock_wait`` (holds behind
        it may pass it).
        `ResourceDeadlock` once the same cycle names this hold on `DEADLOCK_CONFIRM_POLLS` polls in a row;
        `ResourceStoreError` when the store is unusable; `HostLockUnavailable` when the lock cannot be opened.
        Capacity is read and the grant committed under one `_capacity_lock`."""
        with _capacity_lock():
            try:
                capacities: Optional[core.Capacities] = capacities_fn()
            except ValueError:
                capacities = None
            refused = self._try_take(capacities)
        if refused is None:
            return None
        wait, victim = refused
        self._cycles = self._cycles + 1 if victim is not None and victim[0] == self.hold else 0
        if victim is not None and self._cycles >= DEADLOCK_CONFIRM_POLLS:
            raise ResourceDeadlock(victim[1])
        event = {"resource": self._first[0], "needed": self._first[1], "message": LOCK_WAIT_MESSAGE} if wait is None \
            else {"resource": wait.resource, "needed": wait.needed, "message": core.wait_message(wait)}
        now = time.monotonic()
        if event["message"] == self._message and now - self._told < WAIT_REFRESH_S:
            return []
        self._message, self._told = str(event["message"]), now
        return [event]

    def _try_take(self, capacities: Optional[core.Capacities]
                  ) -> Optional[tuple[Optional[core.Wait], Optional[tuple[str, str]]]]:
        """`poll`'s one store transaction: commit the grant (``None``), else ``(what it waits for, deadlock victim)``;
        it waits for the host hook lock when that is ``None``."""
        with _write() as conn:
            rows = _rows(conn)
            mine = [r for r in rows if r["hold"] == self.hold]
            if not mine:
                raise ResourceStoreError(f"{DB_NAME} lost this hook's queue place")
            decision = core.admission(rows, self.hold, capacities)
            lock_wait = self._lock_wait(decision.labels is not None)
            if decision.labels is not None and not lock_wait:
                conn.executemany("INSERT INTO slots (resource, label, request_id) SELECT ?, ?, id FROM requests "
                                 "WHERE hold = ? AND resource = ?",
                                 [(name, label, self.hold, name) for name, held in decision.labels.items() for label in held])
                conn.execute("UPDATE requests SET acquired_at = ?, lock_wait = 0 WHERE hold = ?", (time.time(), self.hold))
                self.labels, self._message, self._cycles = decision.labels, None, 0
                return None
            if bool(mine[0]["lock_wait"]) != lock_wait:
                conn.execute("UPDATE requests SET lock_wait = ? WHERE hold = ?", (int(lock_wait), self.hold))
            if lock_wait:
                return None, None
            return decision.waits[0], core.deadlock_victim(rows, capacities) if capacities is not None else None

    def _lock_wait(self, slots_free: bool) -> bool:
        """With a ``gate``: take the host hook lock when the slots are free (whether that left the hook waiting for
        the lock), else give up the turnstile so a hook waiting for slots never holds off others."""
        if self.gate is None:
            return False
        if not slots_free:
            self.gate.release_turnstile()
            return False
        fd = self.gate.try_take()
        if fd is not None:
            self._host = (fd, self.gate.since or time.monotonic())
        return fd is None

    def wait(self, on_wait: Callable[[dict[str, Any]], None], capacities_fn: CapacityFn = resolve_host_resources) -> None:
        """Block (in the caller's thread, never an execution worker) until `poll` grants the slots."""
        while True:
            events = self.poll(capacities_fn)
            if events is None:
                return
            for event in events:
                on_wait(event)
            time.sleep(POLL_INTERVAL_S)

    @contextlib.contextmanager
    def running(self) -> Iterator[None]:
        """While the hook runs: each command it starts inherits this hold's lock (and those of the holds it runs
        within), so the slots stay held until every process of the job has ended."""
        fds = (*self._within.values(), *((self._fd,) if self._fd is not None else ()))
        with inherit_descriptors(fds):
            yield

    def close(self) -> None:
        """Give up the claim: an untaken host lock and the runner's copy of the hold lock go, and the rows go now when
        no process of the job holds that lock any more (else the next writer reaps them once none does). Store errors
        are swallowed: the lock file is the evidence, so a later writer still frees the slots. Never signals."""
        host = self.take_host()
        if host is not None:
            os.close(host[0])
        if self.gate is not None:
            self.gate.release_turnstile()
        self._unlock()
        with contextlib.suppress(ResourceStoreError):
            with _write():
                pass
