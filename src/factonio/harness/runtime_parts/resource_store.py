"""The I/O shell of shared host resource slots: ``<root HERMES_HOME>/plugin-data/factonio/resources.db`` (FIFO request
rows per hold and resource, one ``slots`` row per held label), each hold's liveness evidence, the job-tree stop, and
`Reservation`, the handle a hook run uses to queue, take, run under and release its slots. Every decision is
`resource_slots`'s; every write is one short ``BEGIN IMMEDIATE`` transaction, never held across a sleep or a command.

Ownership lasts as long as the hook's job, not its enqueuer: a hold is released only with positive evidence that the
runner is gone (its ``resource-holds/<hold>.lock`` ``flock`` is free, which also rules out a reused pid) and, where
``/proc`` exists, that no process still carries the hold id in its `HOLD_ENV` (the hook's command and every
descendant, a TERM-resistant or late child included). shortcut: without ``/proc`` (not Linux) only the runner's
lock is evidence, so a descendant that outlives its runner there can overlap the next holder; targeted owner stops
are refused there for the same reason. Upgrade with a process-group or pidfd registry if those hosts need it.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import signal
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from ...config.config import PLUGIN_ID, get_root_hermes_home_path, resolve_host_resources
from ...foundation.sqlite_store import ensure_schema, immediate, open_ro, open_rw
from . import resource_slots as core

DB_NAME = "resources.db"
RESOURCE_ENV_PREFIX = "FACTONIO_RESOURCE_"
# Comma-separated hold ids of every managed hook a process runs inside, outermost first: how a nested hold finds the
# holds it runs within, and how release and stop find a hold's processes.
HOLD_ENV = "FACTONIO_HOLD_IDS"
POLL_INTERVAL_S = 0.5
STOP_GRACE_S = 5.0
# Polls in a row that must find the same cycle before its victim gives up, so a hold mid-release is never blamed.
DEADLOCK_CONFIRM_POLLS = 2
BUSY_TIMEOUT_MS = 10_000
SCHEMA_VERSION = 2
CapacityFn = Callable[[], core.Capacities]
_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, hold TEXT NOT NULL, resource TEXT NOT NULL,
    needed INTEGER NOT NULL CHECK (needed >= 1), card_id TEXT, hook TEXT NOT NULL, repo TEXT NOT NULL,
    queued_at REAL NOT NULL, acquired_at REAL, within TEXT NOT NULL DEFAULT '', stop TEXT,
    stoppable INTEGER NOT NULL DEFAULT 0, UNIQUE (hold, resource));
CREATE INDEX IF NOT EXISTS requests_by_resource ON requests (resource, id);
CREATE TABLE IF NOT EXISTS slots (
    resource TEXT NOT NULL, label TEXT NOT NULL, request_id INTEGER NOT NULL, PRIMARY KEY (resource, label));
PRAGMA user_version = {SCHEMA_VERSION};
"""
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


def _environ_holds(pid: str) -> Optional[list[str]]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return None
    for var in raw.split(b"\0"):
        if var.startswith(HOLD_ENV.encode() + b"="):
            return [h for h in var.split(b"=", 1)[1].decode("ascii", "replace").split(",") if h]
    return []


def proc_marks() -> Optional[dict[str, list[int]]]:
    """``{hold: pids}`` of every process of this user whose environment names a hold in `HOLD_ENV`; ``None`` when
    this host has no ``/proc`` to prove a job tree gone."""
    if _environ_holds("self") is None:
        return None
    out: dict[str, list[int]] = {}
    for entry in Path("/proc").glob("[0-9]*"):
        for hold in _environ_holds(entry.name) or ():
            out.setdefault(hold, []).append(int(entry.name))
    return out


def stop_supported() -> bool:
    """Whether this host can find and end a hold's whole job tree (`proc_marks`), so an owner stop is safe."""
    return _environ_holds("self") is not None


def _parent(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def _holds_lock_open(pid: int, hold: str) -> bool:
    want = str(_lock_path(hold))
    try:
        return any(os.readlink(fd) == want for fd in Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        return False


def hold_chain() -> tuple[str, ...]:
    """The hold ids this process runs within, from the inherited `HOLD_ENV`, kept only when ``/proc`` proves them:
    the ancestors carrying the same value lead to the runner that holds the last hold's lock file open and itself
    runs within the rest. A forged or stale value (or a host without ``/proc``) yields ``()``, never trusted."""
    claimed = tuple(h for h in os.environ.get(HOLD_ENV, "").split(",") if h)
    pid = os.getppid()
    for _ in range(64):
        if not claimed or pid <= 1:
            return ()
        env = _environ_holds(str(pid))
        if env is None:
            return ()
        if tuple(env) != claimed:
            return claimed if tuple(env) == claimed[:-1] and _holds_lock_open(pid, claimed[-1]) else ()
        pid = _parent(pid)
    return ()


def _connect() -> sqlite3.Connection:
    """Writable connection to the private (``0600``) store, its schema set up once per process under the guard."""
    path = resources_db_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
        conn = open_rw(path, busy_ms=BUSY_TIMEOUT_MS)
    except (OSError, sqlite3.Error) as exc:
        raise ResourceStoreError(f"{DB_NAME} is unavailable: {type(exc).__name__}") from exc
    try:
        ensure_schema(conn, path, SCHEMA_SQL, ready=_INITIALIZED, thread_lock=_INIT_LOCK,
                      deadline=time.monotonic() + BUSY_TIMEOUT_MS / 1000, on_timeout=sqlite3.OperationalError)
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:  # #504's pre-release layout
            with immediate(conn):
                conn.execute("DROP TABLE IF EXISTS slots")
                conn.execute("DROP TABLE IF EXISTS requests")
            conn.executescript(SCHEMA_SQL)
    except BaseException as exc:
        conn.close()
        if isinstance(exc, sqlite3.Error):
            raise ResourceStoreError(f"{DB_NAME} is unavailable: {type(exc).__name__}") from exc
        raise
    return conn


@contextlib.contextmanager
def _write() -> Iterator[sqlite3.Connection]:
    """One reaped ``BEGIN IMMEDIATE`` transaction; any SQLite failure is a `ResourceStoreError`."""
    with closing(_connect()) as conn:
        try:
            with immediate(conn):
                _reap(conn)
                yield conn
        except sqlite3.Error as exc:
            raise ResourceStoreError(f"{DB_NAME} write failed: {type(exc).__name__}") from exc


def _runner_gone(hold: str) -> tuple[bool, Optional[int]]:
    """``(gone, fd)``: whether no runner holds ``hold``'s lock (``fd`` keeps that free lock until the caller closes
    it, so the rows go before anyone else could look)."""
    try:
        fd = os.open(_lock_path(hold), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return True, None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False, None
    return True, fd


def _released(holds: list[str]) -> list[str]:
    """The ``holds`` with positive evidence of release: runner gone and (with ``/proc``) no marked process left."""
    gone: list[tuple[str, Optional[int]]] = []
    try:
        for hold in holds:
            free, fd = _runner_gone(hold)
            if free:
                gone.append((hold, fd))
            elif fd is not None:
                os.close(fd)
        marks = proc_marks() if gone else {}
        out = [hold for hold, _ in gone if marks is None or not marks.get(hold)]
        for hold in out:
            with contextlib.suppress(OSError):
                _lock_path(hold).unlink()
        return out
    finally:
        for _, fd in gone:
            if fd is not None:
                os.close(fd)


def _reap(conn: sqlite3.Connection) -> None:
    holds = [str(r[0]) for r in conn.execute("SELECT DISTINCT hold FROM requests").fetchall()]
    dead = _released(holds)
    conn.executemany("DELETE FROM slots WHERE request_id IN (SELECT id FROM requests WHERE hold = ?)", [(h,) for h in dead])
    conn.executemany("DELETE FROM requests WHERE hold = ?", [(h,) for h in dead])


def _rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(_ROWS_SQL).fetchall()]


def live_rows() -> list[dict[str, Any]]:
    """Read-only snapshot of every live hold's rows (`mode=ro`, nothing written); ``[]`` for an absent store and
    `ResourceStoreError` for an unreadable one (never an idle reading of a broken store)."""
    path = resources_db_path()
    if not path.is_file():
        return []
    try:
        with closing(open_ro(path, timeout_s=BUSY_TIMEOUT_MS / 1000)) as conn:
            rows = _rows(conn)
    except sqlite3.Error as exc:
        raise ResourceStoreError(f"{DB_NAME} is unreadable: {type(exc).__name__}") from exc
    alive = {h for h in {r["hold"] for r in rows} if not _runner_gone_ro(h)}
    marks = proc_marks() if len(alive) < len({r["hold"] for r in rows}) else {}
    return [r for r in rows if r["hold"] in alive or (marks is not None and marks.get(r["hold"]))]


def _runner_gone_ro(hold: str) -> bool:
    free, fd = _runner_gone(hold)
    if fd is not None:
        os.close(fd)
    return free


def live_board() -> dict[str, dict[str, Any]]:
    """`resource_slots.board` of this host's capacity and one live snapshot (read-only). ``ValueError`` for an invalid
    ``settings.resources``, `ResourceStoreError` for an unreadable store."""
    capacities = resolve_host_resources()
    return core.board(live_rows(), capacities)


def waiting_card_ids() -> frozenset[str]:
    """Kanban Card ids whose live run is queued for a slot right now (read-only)."""
    return frozenset(r["card_id"] for r in live_rows() if r["acquired_at"] is None and r["card_id"])


def owner_stop(old: core.Capacities, new: core.Capacities, reason: str) -> int:
    """Ask every hold displaced by the edit from ``old`` to ``new`` (`resource_slots.displaced`) to stop with
    ``reason``; its runner ends its job tree and requeues it. Returns how many holds were asked. Call only after
    `stop_refusal` returned ``None`` for the same edit, under the owner's settings lock."""
    removed = core.removed_labels(old, new)
    if not removed or not resources_db_path().is_file():
        return 0
    with _write() as conn:
        holds = list(core.displaced(_rows(conn), removed))
        conn.executemany("UPDATE requests SET stop = ? WHERE hold = ? AND stop IS NULL", [(reason, h) for h in holds])
    return len(holds)


def stop_refusal(rows: list[dict[str, Any]], old: core.Capacities, new: core.Capacities) -> Optional[str]:
    """Why an owner stop of this edit is unsafe (nothing may change), else ``None``."""
    holds = core.displaced(rows, core.removed_labels(old, new))
    if holds and not stop_supported():
        return "This host cannot find a hook's whole process tree (no /proc), so it can only let removed slots finish."
    if any(not r["stoppable"] for r in rows if r["hold"] in holds):
        return "A hook on a removed slot runs in a container runtime, so it can only finish."
    return None


def _signal_marked(hold: str, sig: int) -> int:
    """Signal each process still marked with ``hold`` (re-checked through a pidfd, so a reused pid never is); how many
    were left."""
    left = 0
    for pid in (proc_marks() or {}).get(hold, []):
        if pid == os.getpid():
            continue
        left += 1
        with contextlib.suppress(OSError):
            if hasattr(os, "pidfd_open"):
                fd = os.pidfd_open(pid)
                try:
                    if hold in (_environ_holds(str(pid)) or ()):
                        signal.pidfd_send_signal(fd, sig)
                finally:
                    os.close(fd)
            else:
                os.kill(pid, sig)
    return left


def end_job_tree(hold: str, done: Optional[threading.Event] = None) -> None:
    """SIGTERM, then after `STOP_GRACE_S` SIGKILL, every process marked with ``hold`` until none is left and (when
    given) ``done`` is set, so a child the hook starts after the stop ends too. Only marked processes are signalled."""
    deadline = time.monotonic() + STOP_GRACE_S
    while True:
        left = _signal_marked(hold, signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL)
        if not left and (done is None or done.is_set()):
            return
        time.sleep(0.1)


class Reservation:
    """One hook run's claim: queued (its FIFO places) on creation, `poll`-ed for its slots, run under `running`, then
    `close`-d. ``labels`` holds the granted allocation; ``stopped`` the owner's stop reason once one arrives."""

    def __init__(self, claims: Mapping[str, int], hook: str, repo: str, *, stoppable: bool) -> None:
        self.hold = uuid.uuid4().hex
        self.chain = hold_chain()
        self.labels: dict[str, tuple[str, ...]] = {}
        self.stopped: Optional[str] = None
        self._message: Optional[str] = None
        self._cycles = 0
        path = _lock_path(self.hold)
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._fd: Optional[int] = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                              0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ResourceStoreError(f"cannot create the hold lock: {type(exc).__name__}") from exc
        card = (os.environ.get("HERMES_KANBAN_TASK") or "").strip() or None
        try:
            with _write() as conn:
                conn.executemany(
                    "INSERT INTO requests (hold, resource, needed, card_id, hook, repo, queued_at, within, stoppable) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [(self.hold, name, count, card, hook, repo, time.time(), ",".join(self.chain), int(stoppable))
                     for name, count in sorted(claims.items())])
        except BaseException:
            self._unlock()
            raise

    def _unlock(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def env(self) -> dict[str, str]:
        """The held `resource_env` plus `HOLD_ENV` naming this hold within its chain."""
        return {**resource_env(self.labels), HOLD_ENV: ",".join((*self.chain, self.hold))}

    def poll(self, capacities_fn: CapacityFn = resolve_host_resources) -> Optional[list[dict[str, Any]]]:
        """Take every claimed slot now if `resource_slots.admission` allows (``None``), else the wait events whose
        message changed since the last poll (``[]`` when unchanged). `ResourceDeadlock` once the same cycle names this
        hold on `DEADLOCK_CONFIRM_POLLS` polls in a row; `ResourceStoreError` when the store is unusable."""
        try:
            capacities: Optional[core.Capacities] = capacities_fn()
        except ValueError:
            capacities = None
        with _write() as conn:
            rows = _rows(conn)
            if not any(r["hold"] == self.hold for r in rows):
                raise ResourceStoreError(f"{DB_NAME} lost this hook's queue place")
            decision = core.admission(rows, self.hold, capacities)
            if decision.labels is not None:
                now = time.time()
                conn.executemany("INSERT INTO slots (resource, label, request_id) SELECT ?, ?, id FROM requests "
                                 "WHERE hold = ? AND resource = ?",
                                 [(name, label, self.hold, name) for name, held in decision.labels.items() for label in held])
                conn.execute("UPDATE requests SET acquired_at = ? WHERE hold = ?", (now, self.hold))
                self.labels, self._message, self._cycles = decision.labels, None, 0
                return None
            victim = core.deadlock_victim(rows, capacities) if capacities is not None else None
        self._cycles = self._cycles + 1 if victim is not None and victim[0] == self.hold else 0
        if victim is not None and self._cycles >= DEADLOCK_CONFIRM_POLLS:
            raise ResourceDeadlock(victim[1])
        wait = decision.waits[0]
        message = core.wait_message(wait)
        if message == self._message:
            return []
        self._message = message
        return [{"resource": wait.resource, "needed": wait.needed, "message": message}]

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
        """While the hook runs: watch for the owner's stop; on one, record it in ``stopped`` and end the job tree
        (`end_job_tree`) until the run returns."""
        done = threading.Event()
        thread = threading.Thread(target=self._watch, args=(done,), name="factonio-resource-stop", daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()

    def _watch(self, done: threading.Event) -> None:
        path = resources_db_path()
        while not done.wait(POLL_INTERVAL_S):
            try:
                with closing(open_ro(path, timeout_s=BUSY_TIMEOUT_MS / 1000)) as conn:
                    row = conn.execute("SELECT stop FROM requests WHERE hold = ? AND stop IS NOT NULL LIMIT 1",
                                       (self.hold,)).fetchone()
            except sqlite3.Error:
                continue  # a locked store: the next poll reads it
            if row is not None:
                self.stopped = str(row["stop"])
                end_job_tree(self.hold, done)
                return

    def requeue(self) -> None:
        """After an owner stop: end what is left of the job tree, give the slots back and wait again at the same
        FIFO places (each request keeps its id); ``stopped`` is cleared."""
        end_job_tree(self.hold)
        with _write() as conn:
            conn.execute("DELETE FROM slots WHERE request_id IN (SELECT id FROM requests WHERE hold = ?)", (self.hold,))
            conn.execute("UPDATE requests SET acquired_at = NULL, stop = NULL WHERE hold = ?", (self.hold,))
        self.labels, self.stopped, self._message = {}, None, None

    def close(self) -> None:
        """Give up the claim: the runner's lock goes, and the rows go now when nothing of the job is left (else the
        next writer reaps them once its last marked process exits). Store errors are swallowed: the lock file is
        the evidence, so a later writer still frees the slots."""
        self._unlock()
        with contextlib.suppress(ResourceStoreError):
            with _write():
                pass
