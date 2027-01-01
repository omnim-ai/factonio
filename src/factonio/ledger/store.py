"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from ..foundation.shared_reads import lock_store
from ..foundation.store_kanban import get_root_hermes_home_path, sqlite_problem
from ..foundation.vocabulary import PLUGIN_ID, StateUnknown, now_iso
from .events import Cause, EVENT_VERSION, PREVIOUS, TYPES as TYPES, Event, New, check_stream, decode, encode

_WAIT = 5.0
_SCHEMA_VERSION = 1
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


DAMAGED_RECORD = "An entry in Factonio's record (ledger.db) cannot be read. Nothing was changed."


class LedgerUnavailable(StateUnknown):
    """The ledger cannot establish or save the facts."""


class _Damaged(LedgerUnavailable):
    """The contents are invalid, not merely inaccessible or from a different version."""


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
    # Publish only a closed database, including its schema. link never replaces an existing ledger.
    with TemporaryDirectory(dir=path.parent) as folder:
        draft = Path(folder) / path.name
        draft.touch(mode=0o600, exist_ok=False)
        with closing(_connect(draft)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
            db.commit()
            db.execute("PRAGMA journal_mode=WAL")
        os.link(draft, path)


@contextmanager
def _guard(*, create: bool = False, replace: bool = False) -> Iterator[Path | None]:
    """Hold the same inode from before open through close. Only creating it and a restore exclude other opens."""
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
                # Created: let others in, and a rule that reads the ledger while it decides what to append.
                lock_store(fd, exclusive=False, deadline=time.monotonic() + _WAIT)
            yield path
            if replace and _exists(path):  # A preview alone must not mark an unused home as used.
                _mark_used(fd)
    except (OSError, sqlite3.Error) as exc:
        raise LedgerUnavailable(_problem(exc)) from None


def _problem(exc: OSError | sqlite3.Error) -> str:
    code = getattr(exc, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or str(exc) == "database is locked":
        return "The event ledger is busy. Close other connections and try again."
    if isinstance(exc, PermissionError) or code in (sqlite3.SQLITE_PERM, sqlite3.SQLITE_READONLY):
        return "Check the read and write permissions on the event ledger and its directory."
    return f"The event ledger is {sqlite_problem(exc)}."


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
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise LedgerUnavailable("Check ledger file permissions. Only the owner should have read and write access.")


def _schema(db: sqlite3.Connection) -> None:
    version, = db.execute("PRAGMA user_version").fetchone()
    if version > _SCHEMA_VERSION:
        raise LedgerUnavailable("The ledger uses a newer schema. Upgrade Factonio before continuing.")
    sql = {row[0] for row in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
    if not sql and not version:
        raise _Damaged("The event ledger is empty.")
    if version != _SCHEMA_VERSION or sql != set(_SCHEMA):
        raise LedgerUnavailable("This version of Factonio does not recognize the ledger schema.")


def _events(db: sqlite3.Connection, stream: str) -> list[Event]:
    return _history(db.execute("SELECT * FROM events WHERE stream=? ORDER BY seq", (stream,)))


def _history(rows: Iterable[tuple]) -> list[Event]:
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
        raise _Damaged("The event ledger contains an unreadable event.") from None
    return result


def read(stream: str) -> list[Event]:
    check_stream(stream)
    with _guard() as path:
        if path is None:
            return []
        with _snapshot(path) as db:
            return _events(db, stream)


_Page = tuple[Path, frozenset[str], dict[str, list[Event]]]
_page: ContextVar[_Page | None] = ContextVar("ledger_page", default=None)


@contextmanager
def page_histories(types: tuple[str, ...], streams: dict[str, list[Event]]) -> Iterator[None]:
    """Lend a read-only page's complete stream histories to its nested batch readers."""
    token = _page.set((ledger_path(), frozenset(types), streams))
    try:
        yield
    finally:
        _page.reset(token)


def histories(event_type: str | tuple[str, ...], *, unanswered_by: str | None = None) -> dict[str, list[Event]]:
    """One snapshot of matching streams. Skip completed streams before decoding any history on a tick."""
    types = (event_type,) if isinstance(event_type, str) else event_type
    page = _page.get()
    if page is not None and unanswered_by is None and page[1].issuperset(types) and page[0] == ledger_path():
        return {name: rows for name, rows in page[2].items() if any(e.type in types for e in rows)}
    with _guard() as path:
        if path is None:
            return {}
        with _snapshot(path) as db:
            withdrawn = "decision.withdrawn" if unanswered_by == "decision.made" else None
            slots = ','.join('?' for _ in types)
            rows = db.execute("SELECT * FROM events WHERE stream IN "
                              f"(SELECT stream FROM events WHERE type IN ({slots}) AND id NOT IN "
                              "(SELECT cause FROM events WHERE type IN (?, ?) AND cause IS NOT NULL)) "
                              "ORDER BY stream, seq", (*types, unanswered_by, withdrawn))
            return {name: _history(group) for name, group in groupby(rows, key=lambda row: row[2])}


def asked_handoffs() -> set[tuple[str, str, int | None, int | None]]:
    """Handoffs already asked about, open or answered. Do not decode historic streams on idle turns."""
    with _guard() as path:
        if path is None:
            return set()
        with _snapshot(path) as db:
            return set(db.execute("SELECT stream, json_extract(data, '$.facts.card_id'), json_extract(data, '$.facts.run_id'), "
                                  "json_extract(data, '$.facts.block') FROM events WHERE type='decision.asked' AND "
                                  "json_extract(data, '$.kind') IN ('retry_limit','promise_change','worker_question','plan','design') AND id NOT IN "
                                  "(SELECT cause FROM events WHERE type='decision.withdrawn' OR "
                                  "(type='decision.made' AND json_extract(data, '$.kind') IN ('plan','design','worker_question') AND cause IS NOT NULL))"))



def new_id() -> str:
    return "e_" + secrets.token_hex(6)


def commands(kinds: Iterable[str], streams: Iterable[str] | None = None) -> list[Event]:
    """Direct decisions and attributed stops/closures, newest first. Never read notes as commands."""
    with _guard() as path:
        if path is None:
            return []
        with _snapshot(path) as db:
            names = None if streams is None else json.dumps(list(streams))
            rows = db.execute("SELECT * FROM events WHERE cause IS NULL AND "
                              "((type='decision.made' AND actor='owner') OR (type='observation.recorded' AND "
                              "(json_extract(data, '$.kind')='pause' OR (json_extract(data, '$.kind')='done' AND actor!='worker')))) "
                              "AND json_extract(data, '$.kind') IN (SELECT value FROM json_each(?)) "
                              "AND (? IS NULL OR stream IN (SELECT value FROM json_each(?))) ORDER BY seq DESC",
                              (json.dumps(list(kinds)), names, names))
            try:
                return [decode(row) for row in rows]
            except (TypeError, ValueError, RecursionError):
                raise _Damaged("The event ledger contains an unreadable command.") from None


def view_anchors(streams: Iterable[str]) -> tuple[str | None, dict[str, str | None]]:
    """Closing a Workstream or recording its plan changes only that view."""
    with _guard() as path:
        if path is None:
            return None, {}
        with _snapshot(path) as db:
            # The specialist projection rechecks the exact Change across Workstreams, including
            # publication links. A review of another Change need not evict every cached view.
            shared = db.execute("SELECT id FROM events e WHERE type NOT IN ('plan.submitted','plan.adopted',"
                                "'request.accepted','round.opened','check.reported') "
                                "AND NOT (type='action.requested' AND json_extract(data,'$.kind') IN ('review_cards','specialist_card')) "
                                "AND NOT (type='action.settled' AND EXISTS (SELECT 1 FROM events a WHERE a.id=e.cause "
                                "AND json_extract(a.data,'$.kind') IN ('review_cards','specialist_card'))) "
                                "AND NOT (cause IS NULL AND type IN "
                                "('decision.made','observation.recorded') AND ifnull(json_extract(data,'$.kind'),'') IN ('done','gate')) "
                                "ORDER BY seq DESC LIMIT 1").fetchone()
            local = db.execute("SELECT value, (SELECT id FROM events WHERE stream=value ORDER BY n DESC LIMIT 1) "
                               "FROM json_each(?)", (json.dumps(list(streams)),))
            return shared[0] if shared else None, dict(local)


def review_versions() -> dict[str, int]:
    """New publications and restored histories can change a review without a Card transition."""
    with _guard() as path:
        if path is None:
            return {}
        with _snapshot(path) as db:
            return dict(db.execute("SELECT stream, max(seq) FROM events WHERE type IN "
                                   "('decision.asked','action.settled','round.opened','check.reported','plan.submitted',"
                                   "'plan.adopted','decision.made') GROUP BY stream HAVING max(type='round.opened')"))


def latest_id(*, attention: bool = False) -> str | None:
    """Change-feed anchor, including when a backup replaces the current history."""
    with _guard() as path:
        if path is None:
            return None
        with _snapshot(path) as db:
            row = db.execute("SELECT id FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            if not row or not attention:
                return str(row[0]) if row else None
            return _attention(db, str(row[0]))


# A polling client must see the hour pass even when the dispatcher is down. Recompute deadlines only
# when the immutable history changes, not on every poll. Readers race only to replace this one tuple.
_deadlines: tuple[str, tuple[float, ...]] = ("", ())
DELAY_SECONDS = 3600


def _attention(db: sqlite3.Connection, latest: str) -> str:
    global _deadlines
    previous, due = _deadlines
    if previous != latest:
        rows = db.execute("SELECT at FROM events WHERE type='action.requested' AND id NOT IN "
                          "(SELECT cause FROM events WHERE type='action.settled' AND cause IS NOT NULL)")
        due = tuple(datetime.fromisoformat(at).timestamp() + DELAY_SECONDS for (at,) in rows)
        _deadlines = latest, due
    now = time.time()
    return f"{latest}:{sum(t <= now for t in due)}"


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
        if cause is Cause.DECISION:
            cause = next(e.id for e in reversed(written) if e.type in ("decision.made", "decision.withdrawn"))
        elif cause is PREVIOUS and written:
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
    fields = (new.identity or new_id(), stream, n, new.type, EVENT_VERSION, now_iso(), new.actor, cause, new.key, data)
    return decode(db.execute("INSERT INTO events VALUES (NULL,?,?,?,?,?,?,?,?,?,?) RETURNING *", fields).fetchone())


def _check(db: sqlite3.Connection) -> None:
    _schema(db)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise _Damaged("The event ledger failed its integrity check.")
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


_BACKUP = re.compile(r"ledger-([0-9]{19})-[0-9a-f]{8}\.db")


def _backups(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if _BACKUP.fullmatch(p.name) and _exists(p))


def _latest(copies: list[Path]) -> tuple[Path | None, float | None]:
    now = time.time_ns()
    for path in reversed(copies):
        age = now - int(path.name.split("-")[1])
        if age >= 0:
            return path, age / 3_600_000_000_000
    return None, None


def backup_age() -> float | None:
    """Hours since the newest snapshot was published, independent of later file copies."""
    try:
        copies = _backups(ledger_path().parent / "backups")
    except (OSError, LedgerUnavailable):
        return None
    return _latest(copies)[1]


def save_backup(keep: int, *, daily: bool) -> Path | None:
    with _guard() as path:
        if path is None:
            if daily:
                return None
            raise LedgerUnavailable("There is no event ledger to back up yet.")
        folder = path.parent / "backups"
        folder.mkdir(mode=0o700, exist_ok=True)
        # Serialize the age check through publication and rotation, not ledger writers.
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            lock_store(fd, exclusive=True, deadline=time.monotonic() + _WAIT)
            copies = _backups(folder)
            newest, age = _latest(copies)
            if daily and age is not None and age <= 24:
                return newest
            with TemporaryDirectory(dir=folder) as temp:
                staged = Path(temp) / "snapshot"
                _copy(path, staged)
                target = folder / f"ledger-{time.time_ns()}-{secrets.token_hex(4)}.db"
                staged.replace(target)
            for old in copies[:max(0, len(copies) + 1 - keep)]:
                old.unlink(missing_ok=True)
            return target
        finally:
            os.close(fd)


@dataclass(frozen=True)
class RestorePreview:
    at: str
    present: bool
    lost: int | None
    digest: str


def _fingerprints(db: sqlite3.Connection) -> Iterator[bytes]:
    for row in db.execute("SELECT * FROM events ORDER BY seq"):
        yield hashlib.sha256(json.dumps(row).encode()).digest()


def _review(source: Path, snapshot: Path, live: Path, db: sqlite3.Connection | None) -> RestorePreview:
    # A previous restore can leave two histories of equal length with different events.
    with _snapshot(snapshot, backup_file=source == snapshot) as backup:
        _check(backup)
        retained = dict.fromkeys(_fingerprints(backup))
    digest = hashlib.sha256()
    for event in retained:
        digest.update(event)
    digest.update(b"live")
    present = _exists(live)
    lost: int | None
    if db is not None:
        lost = 0
        digest.update(str(live.stat().st_ino).encode())
        for event in _fingerprints(db):
            digest.update(event)
            lost += event not in retained
    elif not present:
        lost = 0
    else:
        # No trustworthy rows. Bind the exact damaged file without changing its journal mode.
        lost = None
        with live.open("rb") as damaged:
            current = os.fstat(damaged.fileno())
            digest.update(str((current.st_dev, current.st_ino, current.st_ctime_ns)).encode())
            digest.update(hashlib.file_digest(damaged, "sha256").digest())
    info = source.lstat()
    digest.update(str((info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)).encode())
    stamp = _BACKUP.fullmatch(source.name)
    when = int(stamp[1]) / 1e9 if stamp else info.st_mtime
    return RestorePreview(datetime.fromtimestamp(when, timezone.utc).isoformat(), present, lost, digest.hexdigest())


def preview_restore(path: Path) -> RestorePreview:
    with _guard(replace=True) as live:
        assert live is not None
        if not _exists(path):
            raise LedgerUnavailable("The backup file is missing.")
        with _current(live, replace=False) as db:
            return _review(path, path, live, db)


def restore(path: Path, *, expected: RestorePreview | None = None) -> Path:
    """Publish a checked snapshot atomically. The returned save path is unused if the ledger was missing."""
    with _guard(replace=True) as live:
        assert live is not None
        with TemporaryDirectory(dir=live.parent) as temp:
            staged = Path(temp) / "snapshot"
            _copy(path, staged, restore=True)
            saved = live.with_name(f"replaced-{secrets.token_hex(8)}.db")
            with _current(live, replace=True) as db:
                if expected is not None and _review(path, staged, live, db) != expected:
                    raise LedgerUnavailable("The ledger or backup changed.")
                if _exists(live):
                    os.link(live, saved)
                staged.replace(live)
            return saved


def _readable(db: sqlite3.Connection) -> bool:
    """Only proven damage permits recovery without a loss count. A lock or access failure must escape."""
    try:
        db.execute("BEGIN IMMEDIATE")
        db.text_factory = bytes.decode
        _check(db)
    except (_Damaged, UnicodeDecodeError):
        return False
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
        return False
    return True


def _no_sidecars(path: Path) -> None:
    left = [path.name + suffix for suffix in ("-wal", "-shm", "-journal") if _exists(path.with_name(path.name + suffix))]
    if left and not _exists(path):
        held = f" {path.name}-wal can hold events that no backup has." if f"{path.name}-wal" in left else ""
        raise LedgerUnavailable(f"The ledger file is gone, but {', '.join(left)} remained.{held} First close every program that "
                                f"still uses the ledger. Then move what remained out of {path.parent}, keep it, and restore again.")
    if left:
        raise LedgerUnavailable("Close all ledger connections before restoring.")


@contextmanager
def _current(path: Path, *, replace: bool) -> Iterator[sqlite3.Connection | None]:
    """Under the exclusive ledger guard, never open the raw file while SQLite holds it."""
    if _exists(path):
        _private_files(path)
        with closing(_connect(path)) as db:
            if _readable(db):
                with _quiescent(path, db) if replace else nullcontext():
                    yield db
                return
    _no_sidecars(path)
    yield None


@contextmanager
def _quiescent(path: Path, db: sqlite3.Connection) -> Iterator[None]:
    # Flush any recovered WAL and refuse a connection still using it before replacing the main file.
    db.rollback()
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("BEGIN EXCLUSIVE")
    try:
        _no_sidecars(path)
        yield
    except Exception:
        db.rollback()
        db.execute("PRAGMA journal_mode=WAL")
        raise
