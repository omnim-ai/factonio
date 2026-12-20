"""The I/O shell of shared host resource slots: ``<root HERMES_HOME>/plugin-data/factonio/resources.db`` (FIFO request
rows per hold and resource, one ``slots`` row per held label), each hold's job lifetime, the job-tree stop, and
`Reservation`, the handle a hook run uses to queue, take, run under and release its slots. Every decision is
`resource_slots`'s; every write is one short ``BEGIN IMMEDIATE`` transaction, never held across a sleep or a command.

Ownership lasts as long as the hook's job, not its enqueuer. Every command a hook runs starts in its own process
group and session (`git_cli.run_process_captured`), and the runner records that group in
``resource-holds/<hold>.groups`` the moment it is spawned (`git_cli.track_process_groups`). A hold is released only
with positive evidence that its job is gone: the runner's ``resource-holds/<hold>.lock`` ``flock`` is free (which
also rules out a reused pid), every recorded group is empty (an `os.killpg` probe, so also without ``/proc``) and,
where ``/proc`` exists, no process is in one of those sessions or still carries the hold id in its `HOLD_ENV`. A
clean-environment child that outlives its parent stays in the group, so it keeps the label; a timeout, heartbeat or
environment marker alone never frees one. An owner stop signals those same groups, members and marked processes
until none is left.

shortcut: a descendant that both starts its own session and clears its environment, or a process inside a container
runtime (not this host's process), is beyond this evidence, so container hooks are never stopped, only drained; and a
runner killed in the microseconds between spawning a command and recording its group leaves only the environment
marker. Upgrade to cgroups if those cases need covering.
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
from ...foundation.git_cli import track_process_groups
from ...foundation.sqlite_store import ensure_schema, immediate, open_ro, open_rw
from . import resource_slots as core
from .host_lock import HostLockGate

DB_NAME = "resources.db"
RESOURCE_ENV_PREFIX = "FACTONIO_RESOURCE_"
# Comma-separated hold ids of every managed hook a process runs inside, outermost first: how a nested hold finds the
# holds it runs within, and one more way release and stop find a hold's processes (beside its process groups).
HOLD_ENV = "FACTONIO_HOLD_IDS"
POLL_INTERVAL_S = 0.5
STOP_GRACE_S = 5.0
# Polls in a row that must find the same cycle before its victim gives up, so a hold mid-release is never blamed.
DEADLOCK_CONFIRM_POLLS = 2
BUSY_TIMEOUT_MS = 10_000
SCHEMA_VERSION = 3
# A stop recorded before its capacity edit is written: inert until `confirm_stop` activates it (`mark_stop`).
PENDING_STOP = "pending:"
LOCK_WAIT_MESSAGE = ("Waiting for the host hook lock: an exclusive hook runs or waits; the slots are taken together "
                     "with it")
CapacityFn = Callable[[], core.Capacities]
_INIT_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()

SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, hold TEXT NOT NULL, resource TEXT NOT NULL,
    needed INTEGER NOT NULL CHECK (needed >= 1), card_id TEXT, hook TEXT NOT NULL, repo TEXT NOT NULL,
    queued_at REAL NOT NULL, acquired_at REAL, within TEXT NOT NULL DEFAULT '', stop TEXT,
    stoppable INTEGER NOT NULL DEFAULT 0, lock_wait INTEGER NOT NULL DEFAULT 0 CHECK (lock_wait IN (0, 1)),
    UNIQUE (hold, resource));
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


def _groups_path(hold: str) -> Path:
    return plugin_dir() / "resource-holds" / f"{hold}.groups"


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
    this host has no ``/proc``."""
    if _environ_holds("self") is None:
        return None
    out: dict[str, list[int]] = {}
    for entry in Path("/proc").glob("[0-9]*"):
        for hold in _environ_holds(entry.name) or ():
            out.setdefault(hold, []).append(int(entry.name))
    return out


def stop_supported() -> bool:
    """Whether this host can end a hold's whole job (its process groups, `os.killpg`), so an owner stop is safe."""
    return os.name == "posix"


def _stat(pid: int | str) -> Optional[list[str]]:
    """``/proc/<pid>/stat`` fields after the command name (state first), ``None`` without one."""
    try:
        return Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rpartition(")")[2].split()
    except OSError:
        return None


def _start_time(pid: int) -> str:
    """The process's boot-relative start time (``/proc``), ``"-"`` when unknown: tells a reused pid apart."""
    fields = _stat(pid)
    return fields[19] if fields is not None and len(fields) > 19 else "-"


def _parent(pid: int) -> int:
    fields = _stat(pid)
    try:
        return int(fields[1]) if fields is not None else 0
    except (ValueError, IndexError):
        return 0


def _groups(hold: str) -> Optional[list[tuple[int, str]]]:
    """The ``(pgid, leader start time)`` groups recorded for ``hold`` (``[]`` when none were), ``None`` when the
    record is unreadable (then nothing proves the job gone)."""
    try:
        text = _groups_path(hold).read_text(encoding="ascii")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError):
        return None
    out: list[tuple[int, str]] = []
    for line in text.splitlines():
        pgid, _, born = line.partition(" ")
        if not pgid.isdigit():
            return None
        out.append((int(pgid), born or "-"))
    return out


def _group_alive(pgid: int, born: str) -> bool:
    """Whether the recorded group may still have a member. A process now carrying the leader's pid with another start
    time means the old group is empty (the number is never reused while the group lives); any doubt counts as alive."""
    if born != "-" and _start_time(pgid) not in ("-", born):
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _session_members(sessions: set[int]) -> list[int]:
    """Live pids (``/proc``) whose process group or session is one of ``sessions``: members a group probe misses."""
    if not sessions or _stat("self") is None:
        return []
    out = []
    for entry in Path("/proc").glob("[0-9]*"):
        fields = _stat(entry.name)
        with contextlib.suppress(ValueError, IndexError):
            if fields is not None and fields[0] != "Z" and (int(fields[2]) in sessions or int(fields[3]) in sessions):
                out.append(int(entry.name))
    return out


def _job_left(hold: str, marks: Optional[Mapping[str, list[int]]]) -> bool:
    """Whether anything of ``hold``'s job may still run: an unreadable group record, a live recorded group, a member
    of one of its sessions, or (``marks``: `proc_marks`) a process carrying the hold id."""
    groups = _groups(hold)
    if groups is None:
        return True
    live = {pgid for pgid, born in groups if _group_alive(pgid, born)}
    return bool(live) or bool(_session_members({pgid for pgid, _ in groups})) or bool(marks and marks.get(hold))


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
        if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:  # an earlier pre-release layout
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
    """The ``holds`` with positive evidence of release: runner gone and nothing of the job left (`_job_left`)."""
    gone: list[tuple[str, Optional[int]]] = []
    try:
        for hold in holds:
            free, fd = _runner_gone(hold)
            if free:
                gone.append((hold, fd))
            elif fd is not None:
                os.close(fd)
        marks = proc_marks() if gone else {}
        out = [hold for hold, _ in gone if not _job_left(hold, marks)]
        for hold in out:
            for path in (_groups_path(hold), _lock_path(hold)):
                with contextlib.suppress(OSError):
                    path.unlink()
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
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'slots'").fetchone() is None:
                return []  # a store still being set up (or rebuilt) has no holds yet: none is created before its tables
            rows = _rows(conn)
    except sqlite3.Error as exc:
        raise ResourceStoreError(f"{DB_NAME} is unreadable: {type(exc).__name__}") from exc
    alive = {h for h in {r["hold"] for r in rows} if not _runner_gone_ro(h)}
    marks = proc_marks() if len(alive) < len({r["hold"] for r in rows}) else {}
    return [r for r in rows if r["hold"] in alive or _job_left(r["hold"], marks)]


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


def stop_key(new: core.Capacities) -> str:
    """The inert stop value of an edit to ``new`` capacity (`mark_stop`), the same for every retry of that edit."""
    return PENDING_STOP + ";".join(f"{name}={','.join(labels)}" for name, labels in sorted(new.items()))


def mark_stop(old: core.Capacities, new: core.Capacities) -> str:
    """The first step of an owner stop, taken before the capacity edit is written (so a store failure changes
    nothing): record, inert, a stop of every hold the edit from ``old`` to ``new`` displaces
    (`resource_slots.displaced`). Returns its `stop_key` for `confirm_stop` / `cancel_stop`. Call only after
    `stop_refusal` returned ``None`` for the same edit, under the owner's settings lock."""
    key = stop_key(new)
    removed = core.removed_labels(old, new)
    if removed:
        with _write() as conn:
            holds = list(core.displaced(_rows(conn), removed))
            conn.executemany("UPDATE requests SET stop = ? WHERE hold = ? AND stop IS NULL", [(key, h) for h in holds])
    return key


def confirm_stop(key: str, reason: str) -> int:
    """Activate the stops recorded under ``key`` (`mark_stop`, including those an earlier failed attempt of the
    same edit left): each runner ends its job tree and requeues it. Returns how many holds were asked (``0`` once
    they all were, so a retried save stops nothing again)."""
    if not resources_db_path().is_file():
        return 0
    with _write() as conn:
        holds = {str(r["hold"]) for r in _rows(conn) if r["stop"] == key}
        conn.execute("UPDATE requests SET stop = ? WHERE stop = ?", (reason, key))
    return len(holds)


def cancel_stop(key: str) -> None:
    """Drop the inert stops of ``key`` when its edit was not written; best effort (they never act on their own, and
    a retry of the same edit confirms them)."""
    with contextlib.suppress(ResourceStoreError), _write() as conn:
        conn.execute("UPDATE requests SET stop = NULL WHERE stop = ?", (key,))


def stop_refusal(rows: list[dict[str, Any]], old: core.Capacities, new: core.Capacities) -> Optional[str]:
    """Why an owner stop of this edit is unsafe (nothing may change), else ``None``."""
    holds = core.displaced(rows, core.removed_labels(old, new))
    if holds and not stop_supported():
        return "This host cannot end a hook's process groups, so it can only let removed slots finish."
    if any(not r["stoppable"] for r in rows if r["hold"] in holds):
        return "A hook on a removed slot runs in a container runtime, so it can only finish."
    return None


def _signal_job(hold: str, sig: int) -> int:
    """Signal what is left of ``hold``'s job: each live recorded group (`os.killpg`), every other member of their
    sessions and each process still marked with ``hold`` (pids signalled through a pidfd where there is one); how
    many groups and processes were left. Nothing outside the job is signalled."""
    groups = _groups(hold) or []
    live = [pgid for pgid, born in groups if _group_alive(pgid, born)]
    for pgid in live:
        with contextlib.suppress(OSError):
            os.killpg(pgid, sig)
    pids = set(_session_members({pgid for pgid, _ in groups})) | set((proc_marks() or {}).get(hold, []))
    pids.discard(os.getpid())
    for pid in pids:
        with contextlib.suppress(OSError):
            if hasattr(os, "pidfd_open"):
                fd = os.pidfd_open(pid)
                try:
                    signal.pidfd_send_signal(fd, sig)
                finally:
                    os.close(fd)
            else:
                os.kill(pid, sig)
    return len(live) + len(pids)


def end_job_tree(hold: str, done: Optional[threading.Event] = None) -> None:
    """SIGTERM, then after `STOP_GRACE_S` SIGKILL, what is left of ``hold``'s job (`_signal_job`) until nothing is
    and (when given) ``done`` is set, so a command the hook starts after the stop ends too."""
    deadline = time.monotonic() + STOP_GRACE_S
    while True:
        left = _signal_job(hold, signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL)
        if not left and (done is None or done.is_set()):
            return
        time.sleep(0.1)


class Reservation:
    """One hook run's claim: queued (its FIFO places) on creation, `poll`-ed for its slots, run under `running`, then
    `close`-d. ``labels`` holds the granted allocation; ``stopped`` the owner's stop reason once one arrives. With a
    ``gate`` (a scheduled hook that does not inherit the host hook lock) the slots and the host lock are taken
    together or not at all, so no slot is held while waiting for the lock: `take_host` hands the lock to the run."""

    def __init__(self, claims: Mapping[str, int], hook: str, repo: str, *, stoppable: bool,
                 gate: Optional[HostLockGate] = None) -> None:
        self.hold = uuid.uuid4().hex
        self.chain = hold_chain()
        self.labels: dict[str, tuple[str, ...]] = {}
        self.stopped: Optional[str] = None
        self.gate = gate
        self._host: Optional[tuple[int, float]] = None
        self._first = sorted(claims.items())[0]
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

    def take_host(self) -> Optional[tuple[int, float]]:
        """The host hook lock `poll` took with the slots (``(descriptor, first try)`` for `host_hook_lock`), now the
        caller's to close; ``None`` without a ``gate``."""
        host, self._host = self._host, None
        return host

    def poll(self, capacities_fn: CapacityFn = resolve_host_resources) -> Optional[list[dict[str, Any]]]:
        """Take every claimed slot (and, with a ``gate``, the host hook lock) now if `resource_slots.admission`
        allows (``None``), else the wait events whose message changed since the last poll (``[]`` when unchanged).
        A hook whose slots are free but whose lock is not is marked ``lock_wait`` (holds behind it may pass it).
        `ResourceDeadlock` once the same cycle names this hold on `DEADLOCK_CONFIRM_POLLS` polls in a row;
        `ResourceStoreError` when the store is unusable; `HostLockUnavailable` when the lock cannot be opened."""
        try:
            capacities: Optional[core.Capacities] = capacities_fn()
        except ValueError:
            capacities = None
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
            victim = core.deadlock_victim(rows, capacities) if capacities is not None and not lock_wait else None
        self._cycles = self._cycles + 1 if victim is not None and victim[0] == self.hold else 0
        if victim is not None and self._cycles >= DEADLOCK_CONFIRM_POLLS:
            raise ResourceDeadlock(victim[1])
        wait = None if lock_wait else decision.waits[0]
        event = {"resource": self._first[0], "needed": self._first[1], "message": LOCK_WAIT_MESSAGE} if wait is None \
            else {"resource": wait.resource, "needed": wait.needed, "message": core.wait_message(wait)}
        if event["message"] == self._message:
            return []
        self._message = str(event["message"])
        return [event]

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

    def _record_group(self, pgid: int) -> None:
        """Append a command's process group to this hold's record, before the command's output is read."""
        fd = os.open(_groups_path(self.hold), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        try:
            os.write(fd, f"{pgid} {_start_time(pgid)}\n".encode("ascii"))
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def running(self) -> Iterator[None]:
        """While the hook runs: record each command's process group, and watch for the owner's stop; on one, record
        it in ``stopped`` and end the job tree (`end_job_tree`) until the run returns."""
        done = threading.Event()
        thread = threading.Thread(target=self._watch, args=(done,), name="factonio-resource-stop", daemon=True)
        thread.start()
        try:
            with track_process_groups(self._record_group):
                yield
        finally:
            done.set()
            thread.join()

    def _watch(self, done: threading.Event) -> None:
        path = resources_db_path()
        while not done.wait(POLL_INTERVAL_S):
            try:
                with closing(open_ro(path, timeout_s=BUSY_TIMEOUT_MS / 1000)) as conn:
                    row = conn.execute("SELECT stop FROM requests WHERE hold = ? AND stop IS NOT NULL AND "
                                       "substr(stop, 1, ?) != ? LIMIT 1",
                                       (self.hold, len(PENDING_STOP), PENDING_STOP)).fetchone()
            except sqlite3.Error:
                continue  # a locked store: the next poll reads it
            if row is not None:
                self.stopped = str(row["stop"])
                end_job_tree(self.hold, done)
                return

    def requeue(self) -> None:
        """After an owner stop: end what is left of the job tree, give the slots back and wait again at the same
        FIFO places (each request keeps its id); ``stopped`` is cleared and the ended groups forgotten."""
        end_job_tree(self.hold)
        with contextlib.suppress(FileNotFoundError):
            _groups_path(self.hold).unlink()
        with _write() as conn:
            conn.execute("DELETE FROM slots WHERE request_id IN (SELECT id FROM requests WHERE hold = ?)", (self.hold,))
            conn.execute("UPDATE requests SET acquired_at = NULL, stop = NULL WHERE hold = ?", (self.hold,))
        self.labels, self.stopped, self._message = {}, None, None

    def close(self) -> None:
        """Give up the claim: an untaken host lock and the runner's lock go, and the rows go now when nothing of the
        job is left (else the next writer reaps them once it is). Store errors are swallowed: the lock file and the
        group record are the evidence, so a later writer still frees the slots."""
        host = self.take_host()
        if host is not None:
            os.close(host[0])
        if self.gate is not None:
            self.gate.release_turnstile()
        self._unlock()
        with contextlib.suppress(ResourceStoreError):
            with _write():
                pass
