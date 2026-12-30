"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

import os
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from ..foundation.shared_reads import lock_store
from ..foundation.store_kanban import get_root_hermes_home_path, sqlite_problem
from ..foundation.vocabulary import PLUGIN_ID, StateUnknown, now_iso
from .events import EVENT_VERSION, PREVIOUS, TYPES as TYPES, Event, New, check_stream, decode, encode

_WAIT = 5.0
_SCHEMA = (
    """CREATE TABLE events (
    seq INTEGER PRIMARY KEY CHECK(seq > 0), id TEXT NOT NULL UNIQUE,
    stream TEXT NOT NULL, n INTEGER NOT NULL, type TEXT NOT NULL, v INTEGER NOT NULL,
    at TEXT NOT NULL, actor TEXT NOT NULL, cause TEXT, key TEXT UNIQUE, data TEXT NOT NULL,
    UNIQUE(stream, n)) STRICT""",
    # REPLACE can bypass delete triggers. Reject every possible conflict before SQLite deletes anything.
    """CREATE TRIGGER no_replace BEFORE INSERT ON events WHEN EXISTS (
    SELECT 1 FROM events WHERE seq = NEW.seq OR id = NEW.id OR key = NEW.key
    OR (stream = NEW.stream AND n = NEW.n))
    BEGIN SELECT RAISE(ABORT, 'Cannot replace an event'); END""",
    "CREATE TRIGGER no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'Cannot edit an event'); END",
    "CREATE TRIGGER no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'Cannot delete an event'); END",
)


class LedgerUnavailable(StateUnknown):
    """The ledger cannot establish or save the facts."""


class KeyReused(ValueError):
    """A different event already owns this key."""


def ledger_path() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "ledger.db"


def _exists(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise LedgerUnavailable("Expected a regular ledger file.")
    return True


def _connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    mode = "ro" if readonly else "rw"
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=_WAIT)


@contextmanager
def _snapshot(path: Path, *, backup_file: bool = False) -> Iterator[sqlite3.Connection]:
    # Let the last connection to the live ledger clean up the WAL, even if it was a reader.
    with closing(_connect(path, readonly=backup_file)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        _schema(db)
        yield db


def _initialize(path: Path) -> None:
    # SQLite copies the database permissions to its WAL and shared memory files.
    path.touch(mode=0o600, exist_ok=False)
    with closing(_connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute("PRAGMA user_version=1")


@contextmanager
def _guard(*, create: bool = False, replace: bool = False) -> Iterator[Path | None]:
    """Hold the same inode from before open through close. Only first use and restore exclude other opens."""
    try:
        path = ledger_path()
        marker = path.with_suffix(".lock")
        flags = os.O_RDONLY
        if create or replace:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            flags = os.O_RDWR | os.O_CREAT
        elif not _exists(path) and not _exists(marker):
            yield None
            return
        with os.fdopen(os.open(marker, flags | os.O_NOFOLLOW, 0o600), "rb") as guard:
            fd = guard.fileno()
            lock_store(fd, exclusive=replace or not os.fstat(fd).st_size, deadline=time.monotonic() + _WAIT)
            if not os.fstat(fd).st_size:
                if not create and not replace and not _exists(path):
                    yield None  # An unsuccessful first restore did not create a ledger.
                    return
                if create and not _exists(path):
                    _initialize(path)
            if not replace:
                _private_files(path)
            if create:
                _mark_used(fd)
            yield path
            if replace:
                _mark_used(fd)
    except (OSError, sqlite3.Error) as exc:
        raise LedgerUnavailable(f"The event ledger is {sqlite_problem(exc)}.") from None


def _mark_used(fd: int) -> None:
    # The lock file outlives the ledger and its sidecars. One byte distinguishes loss from first use.
    if not os.fstat(fd).st_size:
        os.write(fd, b"1")
        os.fsync(fd)


def _private_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            if not suffix:
                raise
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise LedgerUnavailable("The event ledger needs private files.")


def _schema(db: sqlite3.Connection) -> None:
    sql = {row[0] for row in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
    if db.execute("PRAGMA user_version").fetchone() != (1,) or sql != set(_SCHEMA):
        raise LedgerUnavailable("The event ledger is damaged or needs another version of Factonio.")


def _events(db: sqlite3.Connection, stream: str) -> list[Event]:
    rows = db.execute("SELECT * FROM events WHERE stream=? ORDER BY seq", (stream,))
    seen: set[str] = set()
    result: list[Event] = []
    try:
        for row in rows:
            event = decode(row)
            if event.n != len(result) + 1 or event.cause is not None and event.cause not in seen:
                raise ValueError
            seen.add(event.id)
            result.append(event)
    except (TypeError, ValueError, RecursionError):
        raise LedgerUnavailable("The event ledger contains an unreadable event.") from None
    return result


def read(stream: str) -> list[Event]:
    check_stream(stream)
    with _guard() as path:
        if path is None:
            return []
        with _snapshot(path) as db:
            return _events(db, stream)


def histories(event_type: str, *, unanswered_by: str | None = None) -> dict[str, list[Event]]:
    """One snapshot of matching streams. Skip completed streams before decoding any history on a tick."""
    with _guard() as path:
        if path is None:
            return {}
        with _snapshot(path) as db:
            names = db.execute("SELECT DISTINCT stream FROM events WHERE type=? AND id NOT IN "
                               "(SELECT cause FROM events WHERE type=? AND cause IS NOT NULL)",
                               (event_type, unanswered_by))
            return {name: _events(db, name) for (name,) in names}


def latest_id() -> str | None:
    """Change-feed anchor, including when a backup replaces the current history."""
    with _guard() as path:
        if path is None:
            return None
        with _snapshot(path) as db:
            row = db.execute("SELECT id FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            return str(row[0]) if row else None


def append(stream: str, build: Callable[[list[Event]], Iterable[New]]) -> list[Event]:
    check_stream(stream)
    with _guard(create=True) as path:
        assert path is not None
        with closing(_connect(path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _schema(db)
            history = _events(db, stream)
            known = {event.id for event in history}
            try:
                pending = list(build(history))
            except (OSError, sqlite3.Error) as exc:
                # Raise the rule's own failure outside the store error boundary.
                failure = exc
                db.rollback()
            else:
                return _write(db, stream, known, pending)
    raise failure


def _write(db: sqlite3.Connection, stream: str, known: set[str], pending: list[New]) -> list[Event]:
    written: list[Event] = []
    for new in pending:
        cause = new.cause
        if cause is PREVIOUS and written:
            cause = written[-1].id
        if cause is not None and (not isinstance(cause, str) or cause not in known):
            raise ValueError("An event must follow its cause in the same stream.")
        event = _insert(db, stream, len(known) + 1, new, cause)
        written.append(event)
        known.add(event.id)
    return written


def _insert(db: sqlite3.Connection, stream: str, n: int, new: New, cause: str | None) -> Event:
    data = encode(new.type, new.actor, new.data, new.key)
    if new.key is not None:
        row = db.execute("SELECT * FROM events WHERE key=?", (new.key,)).fetchone()
        if row:
            prior = decode(row)
            if (prior.stream, prior.type, prior.actor, prior.cause, row[-1]) != (stream, new.type, new.actor, cause, data):
                raise KeyReused("Another event already uses this key.")
            return prior
    fields = ("e_" + secrets.token_hex(6), stream, n, new.type, EVENT_VERSION, now_iso(), new.actor, cause, new.key, data)
    return decode(db.execute("INSERT INTO events VALUES (NULL,?,?,?,?,?,?,?,?,?,?) RETURNING *", fields).fetchone())


def _check(db: sqlite3.Connection) -> None:
    _schema(db)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise LedgerUnavailable("The event ledger failed its integrity check.")
    for (stream,) in db.execute("SELECT DISTINCT stream FROM events"):
        _events(db, stream)


def present() -> bool:
    """Doctor distinguishes an unused home from a lost ledger without creating one."""
    with _guard() as path:
        if path is None:
            return False
        with _snapshot(path) as db:
            _check(db)
            return True


def _copy(source: Path, target: Path, *, restore: bool = False) -> None:
    if not _exists(source):
        raise FileNotFoundError
    target.touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + _WAIT

    def progress(status: int, remaining: int, total: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() >= deadline:
            raise sqlite3.OperationalError("database is locked")

    with _snapshot(source, backup_file=restore) as src, closing(_connect(target)) as dest:
        src.backup(dest, pages=128, progress=progress)
        dest.execute("PRAGMA journal_mode=WAL" if restore else "PRAGMA journal_mode=DELETE")
        _check(dest)


def save_backup(keep: int) -> Path:
    with _guard() as path:
        if path is None:
            raise LedgerUnavailable("There is no event ledger to back up yet.")
        folder = path.parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=folder) as temp:
            staged = Path(temp) / "snapshot"
            _copy(path, staged)
            target = folder / f"ledger-{time.time_ns()}-{secrets.token_hex(4)}.db"
            staged.replace(target)
        for old in sorted(folder.glob("ledger-*-????????.db"))[:-keep]:
            old.unlink(missing_ok=True)
        return target


def restore(path: Path) -> Path:
    """Publish a checked snapshot atomically. The returned save path is unused if the ledger was missing."""
    with _guard(replace=True) as live:
        assert live is not None
        with TemporaryDirectory(dir=live.parent) as temp:
            staged = Path(temp) / "snapshot"
            _copy(path, staged, restore=True)
            saved = live.with_name(f"replaced-{secrets.token_hex(8)}.db")
            with _quiescent(live):
                if _exists(live):
                    os.link(live, saved)
                staged.replace(live)
            return saved


@contextmanager
def _quiescent(path: Path) -> Iterator[None]:
    # Flush any recovered WAL and refuse a connection still using it before replacing the main file.
    with closing(_connect(path)) if _exists(path) else nullcontext() as db:
        if db is not None:
            try:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("BEGIN EXCLUSIVE")
            except sqlite3.DatabaseError as exc:
                if sqlite_problem(exc) != "corrupt":
                    raise
        if any(_exists(path.with_name(path.name + suffix)) for suffix in ("-wal", "-shm", "-journal")):
            raise LedgerUnavailable("Close all ledger connections before restoring.")
        yield
