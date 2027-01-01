"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

import filecmp
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory

from ..foundation import store_kanban as board
from ..foundation.shared_reads import lock_store
from ..foundation.store_kanban import get_root_hermes_home_path, sqlite_entry_problem, sqlite_problem
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, WORKER_PROFILE, scrub_public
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

    damaged = False


class _Damaged(LedgerUnavailable):
    """The contents are invalid, not merely inaccessible or from a different version."""

    damaged = True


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
        kind = "a symlink" if stat.S_ISLNK(info.st_mode) else "not a regular file"
        raise LedgerUnavailable(f"Expected a regular ledger file. {path.name} is {kind}.")
    return True


class NotReady(LedgerUnavailable):
    """Nobody has switched yet, or the ledger was lost. The message says what the owner does about it."""


def _require_switched(path: Path) -> None:
    try:
        path.with_name("trail.db").lstat()
    except FileNotFoundError:
        return
    raise NotReady("The old Trail is still in place. Stop work and run `hermes factonio ledger switch` in the owner's terminal.")


def _require_unused(path: Path, *, used: bool) -> None:
    if used or _has_cards() or any(_exists(path.with_name(path.name + s)) for s in ("-wal", "-shm", "-journal")):
        raise NotReady("The event ledger is missing. Restore the newest checked backup from plugin-data/factonio/backups "
                                "with `hermes factonio ledger restore <file>` in the owner's terminal.")


def require_switched() -> None:
    """Check the installation before dispatch. Domain handlers report their own store failures."""
    try:
        _require_switched(ledger_path())
    except OSError as exc:
        raise NotReady(f"{_problem(exc)} The switch could not be checked; nothing was written.") from None


def require_ready() -> None:
    """Probe the store, not every Workstream: a damaged event blocks only its dependents."""
    with page_snapshot():
        pass


def _connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    mode = "ro" if readonly else "rw"
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=_WAIT)


_lent: ContextVar[tuple[Path, sqlite3.Connection] | None] = ContextVar("ledger_snapshot", default=None)


@contextmanager
def _snapshot(path: Path, *, backup_file: bool = False) -> Iterator[sqlite3.Connection]:
    lent = _lent.get()
    if not backup_file and lent and lent[0] == path:
        yield lent[1]
        return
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
def _guard(*, create: bool = False, replace: bool = False, switching: bool = False) -> Iterator[Path | None]:
    """Hold the same inode from before open through close. Only creating it and a restore exclude other opens."""
    try:
        path = ledger_path()
        marker = path.with_suffix(".lock")
        flags = os.O_RDONLY
        if create or replace:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            flags = os.O_RDWR | os.O_CREAT
        elif not _exists(path) and not _exists(marker):
            _require_switched(path)
            _require_unused(path, used=False)
            yield None
            return
        with os.fdopen(os.open(marker, flags | os.O_NOFOLLOW, 0o600), "rb") as guard:
            fd = guard.fileno()
            # An empty guard is a home nobody used yet, or a first write that did not finish. Only who creates needs it alone.
            lock_store(fd, exclusive=replace or create and not os.fstat(fd).st_size, deadline=time.monotonic() + _WAIT)
            if not switching:
                _require_switched(path)
            if not replace and not _exists(path):
                _require_unused(path, used=bool(os.fstat(fd).st_size))
                if not create:
                    yield None
                    return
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
    if not os.access(path.parent, os.R_OK | os.W_OK | os.X_OK):
        raise LedgerUnavailable("Check ledger file permissions. The directory is not readable and writable.")
    if not os.access(path, os.R_OK | os.W_OK):
        raise LedgerUnavailable("Check ledger file permissions. ledger.db is not readable and writable.")
    for suffix in ("", "-wal", "-shm", "-journal"):
        entry = path.with_name(path.name + suffix)
        if suffix:
            # SQLite may have replaced the sidecar between stat and access. Reinspect
            # a denial, but never accept a link or relax the private mode check.
            problem, _ = sqlite_entry_problem(entry)
            if problem == "missing":
                continue
            if problem:
                raise LedgerUnavailable(f"{path.name} is {problem}")
        try:
            info = entry.lstat()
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


@contextmanager
def held_history(stream: str) -> Iterator[list[Event]]:
    """Exclude corrections until the board has committed the release of a saved wait."""
    check_stream(stream)
    with _guard() as path:
        if path is None:
            raise LedgerUnavailable("There is no recorded start.")
        with closing(_connect(path)) as db:
            db.execute("BEGIN IMMEDIATE")
            _schema(db)
            yield _events(db, stream)


@contextmanager
def page_snapshot() -> Iterator[sqlite3.Connection | None]:
    """Lend the guarded, query-only snapshot used by page watermarks."""
    with _guard() as path:
        if path is None:
            yield None
        else:
            with _snapshot(path) as db:
                token = _lent.set((path, db))
                try:
                    yield db
                finally:
                    _lent.reset(token)


def containing(event_id: str) -> dict[str, list[Event]]:
    """Resolve a deep link without opening unrelated histories."""
    with page_snapshot() as db:
        if db is None:
            return {}
        row = db.execute("SELECT stream FROM events WHERE id=?", (event_id,)).fetchone()
        return {row[0]: _events(db, row[0])} if row else {}


def read(stream: str) -> list[Event]:
    check_stream(stream)
    page = _page.get()
    if page is not None and page[0] == ledger_path() and stream in page[2]:
        return list(page[2][stream])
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


def _matches(rows: list[Event], types: tuple[str, ...], unanswered_by: str | None) -> bool:
    if unanswered_by is None:
        return any(e.type in types for e in rows)
    withdrawn = "decision.withdrawn" if unanswered_by == "decision.made" else None
    answered = {e.cause for e in rows if e.type in (unanswered_by, withdrawn)}
    return any(e.type in types and e.id not in answered for e in rows)


def histories(event_type: str | tuple[str, ...], *, unanswered_by: str | None = None,
              damaged: set[str] | None = None) -> dict[str, list[Event]]:
    """One snapshot of matching streams, without decoding finished ones. Only a report that collects ``damaged`` streams
    may leave one out."""
    types = (event_type,) if isinstance(event_type, str) else event_type
    page = _page.get()
    if page is not None and page[1].issuperset(types) and page[0] == ledger_path():
        return {name: rows for name, rows in page[2].items() if _matches(rows, types, unanswered_by)}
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
            result = {}
            for name, group in groupby(rows, key=lambda row: row[2]):
                try:
                    result[name] = _history(group)
                except _Damaged:
                    if damaged is None:
                        raise
                    damaged.add(name)
            return result


def delivery_histories(stream: str) -> dict[str, list[Event]]:
    """One Workstream plus the histories behind cross-Workstream Change receipts.

    Other streams can publish, land or close a Change. Keep their facts but not their
    notes. Check sequence and cause in SQLite before leaving those rows out.
    """
    with page_snapshot() as db:
        if db is None:
            return {}
        others = _delivery_facts(db, """SELECT stream FROM events WHERE stream<>? AND (
            (type='action.requested' AND json_extract(data,'$.kind') IN ('publish','land','close_change'))
            OR (type='observation.recorded' AND json_extract(data,'$.kind')='absorbed'))""", (stream,))
        return {stream: _events(db, stream), **others}


def review_histories(db: sqlite3.Connection | None) -> dict[str, list[Event]]:
    """Who built, reviewed or published a Change in any Workstream, without the notes of the others."""
    return {} if db is None else _delivery_facts(db, """SELECT stream FROM events WHERE type IN ('round.opened','attempt.reported')
        OR (type='action.requested' AND json_extract(data,'$.kind')='publish')""", ())


def _delivery_facts(db: sqlite3.Connection, related: str, params: tuple[str, ...]) -> dict[str, list[Event]]:
    result: dict[str, list[Event]] = {}
    rows = db.execute(f"""WITH ordered AS (
        SELECT e.*, row_number() OVER (PARTITION BY stream ORDER BY seq) AS position
        FROM events e WHERE stream IN ({related})
    ), checked AS (SELECT e.*, (e.n=e.position AND (e.cause IS NULL OR EXISTS (
        SELECT 1 FROM events c WHERE c.id=e.cause AND c.stream=e.stream AND c.seq<e.seq))) AS valid
        FROM ordered e) SELECT * FROM checked WHERE type<>'note.recorded' OR NOT valid ORDER BY seq""", params)
    try:
        for row in rows:
            if not row[-1]:
                raise ValueError
            event = decode(row[:-2])
            result.setdefault(event.stream, []).append(event)
    except (TypeError, ValueError, RecursionError):
        raise _Damaged(DAMAGED_RECORD) from None
    return result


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



def key_used(key: str) -> bool:
    with page_snapshot() as db:
        return db is not None and db.execute("SELECT 1 FROM events WHERE key=?", (key,)).fetchone() is not None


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


def streams_with(held: str, told: Mapping[str, tuple[str, tuple[str, ...]]]) -> tuple[set[str], set[str]]:
    """In one pass and without decoding a history: those with an event ``held``, and those with one of ``told``
    (``{type: (field, values)}``) or with an unreadable event, which only a full read can refuse."""
    found, given = "0", list[str]()
    for kind, (field, values) in told.items():
        found += f" OR type = ? AND json_extract(data, ?) IN ({','.join('?' for _ in values)})"
        given += [kind, f"$.{field}", *values]
    with page_snapshot() as db:
        rows = [] if db is None else db.execute("SELECT stream, max(type = ?), max(CASE WHEN json_valid(data) THEN "
                                                f"{found} ELSE 1 END) FROM events GROUP BY stream", (held, *given)).fetchall()
    return {name for name, yes, _ in rows if yes}, {name for name, _, yes in rows if yes}


def view_anchors(streams: Iterable[str]) -> tuple[str | None, dict[str, str | None]]:
    """Closing a Workstream or recording its plan changes only that view."""
    with _guard() as path:
        if path is None:
            return None, {}
        with _snapshot(path) as db:
            # The specialist projection rechecks the exact Change across Workstreams, including
            # publication links. A review of another Change need not evict every cached view.
            shared = db.execute("SELECT id FROM events e WHERE type NOT IN ('plan.submitted','plan.adopted',"
                                "'request.accepted','round.opened','check.reported','note.recorded') "
                                "AND NOT (type='action.requested' AND json_extract(data,'$.kind') IN ('review_cards','specialist_card')) "
                                "AND NOT (type='action.settled' AND EXISTS (SELECT 1 FROM events a WHERE a.id=e.cause "
                                "AND json_extract(a.data,'$.kind') IN ('review_cards','specialist_card'))) "
                                "AND NOT (cause IS NULL AND type IN "
                                "('decision.made','observation.recorded') AND ifnull(json_extract(data,'$.kind'),'') IN ('done','gate','transition')) "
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
            # A local note moves the stream and history cursors, not the global attention clock.
            scope = "WHERE type!='note.recorded' OR stream='factory' OR stream LIKE 'repo:%'" if attention else ""
            row = db.execute(f"SELECT id FROM events {scope} ORDER BY seq DESC LIMIT 1").fetchone()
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


# Offline change of record. Never consult Card text or read rows from the retired Trail.
def _cards(conn: sqlite3.Connection) -> Iterator[tuple[str, str]]:
    yield from conn.execute("SELECT id, status FROM tasks WHERE assignee=? OR created_by=?", (WORKER_PROFILE, PLUGIN_ID))


@contextmanager
def _boards() -> Iterator[dict[str, sqlite3.Connection]]:
    """The ledger is home-wide. Changing the selected board must not hide work or reset the cutoff."""
    with ExitStack() as stack:
        result = {}
        for slug in (None, *board.board_slugs()):
            key = board.board_id(slug)
            if key in result:
                continue
            conn = board.open_kanban_ro(board.resolve_kanban_db_path(slug), strict=True, whole_board=True)
            if conn is not None:
                stack.enter_context(closing(conn))
                stack.enter_context(board.read_snapshot(conn))
                result[key] = conn
        yield result


def _has_cards() -> bool:
    with _boards() as boards:
        return any(next(_cards(conn), None) is not None for conn in boards.values())


def _era(first: Event) -> Event | None:
    return first if first.type == "decision.made" and first.data["kind"] == "new_era" else None


def current_era() -> Event | None:
    # Never decode another stream to decide which Cards belong to this board.
    with page_snapshot() as db:
        if db is None:
            return None
        row = db.execute("SELECT * FROM events WHERE seq=1 AND stream='factory' AND type='decision.made'").fetchone()
        return _era(_history([row])[0]) if row else None


def _check_db(conn: sqlite3.Connection) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone() or conn.execute(
            "PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise LedgerUnavailable("A database did not pass the switch integrity check.")


def _save_database(conn: sqlite3.Connection, target: Path) -> None:
    target.touch(mode=0o600, exist_ok=False)
    with closing(_connect(target)) as dest:
        conn.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
        _check_db(dest)


def _checked_restore(source: Path, target: Path) -> None:
    shutil.copyfile(source, target)
    target.chmod(0o600)
    if not filecmp.cmp(source, target, shallow=False):
        raise LedgerUnavailable("The restored file differs from its backup.")
    if target.suffix == ".db":
        with closing(_connect(target, readonly=True)) as restored:
            _check_db(restored)


@dataclass
class Cutoff:
    live: Path
    primary: str
    boards: dict[str, sqlite3.Connection]
    histories: dict[str, list[Event]]
    first: Event | None

    @property
    def trail(self) -> Path:
        return self.live.with_name("trail.db")

    def active(self) -> list[str]:
        """What is not finished, as the owner knows it: a paused Workstream is one Card that only holds the others."""
        rows = [row for conn in self.boards.values() for row in conn.execute(
            "SELECT title, id, status FROM tasks WHERE assignee=? OR created_by=?", (WORKER_PROFILE, PLUGIN_ID))]
        return [f"{scrub_public(title)} (Card {card})" for title, card, status in rows if status not in INACTIVE_CARD_STATUSES]

    def _backup(self, folder: Path) -> None:
        folder.mkdir(mode=0o700)
        with closing(_connect(self.trail, readonly=True)) as old:
            _save_database(old, folder / self.trail.name)
        for key, conn in self.boards.items():
            _save_database(conn, folder / ("kanban.db" if key == self.primary else f"kanban-{key}.db"))
        if _exists(self.live):
            _copy(self.live, folder / self.live.name)
        registry = self.live.with_name("repos.json")
        if _exists(registry):
            shutil.copyfile(registry, folder / registry.name)
        with TemporaryDirectory(dir=folder.parent) as empty:
            for source in folder.iterdir():
                _checked_restore(source, Path(empty) / source.name)

    def _prepare(self, decision: New) -> Event:
        with TemporaryDirectory(dir=self.live.parent) as temp:
            staged = Path(temp) / self.live.name
            self._backup(Path(temp) / "backup")
            _initialize(staged)
            with closing(_connect(staged)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                [first] = _write(db, "factory", set(), [decision])
            _no_sidecars(staged)
            folder = self.live.parent / f"switch-{first.id}"
            folder.mkdir(mode=0o700)
            (Path(temp) / "backup").rename(folder / "backup")
            with _current(self.live, replace=True) as prior:
                if prior is None and _exists(self.live):
                    raise LedgerUnavailable("The previous ledger cannot be read.")
                staged.replace(self.live)
            return first

    def commit(self, decision: New) -> dict[str, str]:
        if decision.data["option"] == "switch-back":
            return self._switch_back(decision)
        # Interrupted before: go on from there, or prepare again if the board or a setting has changed since.
        first = self.first if self.first and self.first.data["digest"] == decision.data["digest"] else self._prepare(decision)
        folder = self.live.parent / f"switch-{first.id}"
        backup, archive = folder / "backup", folder / self.trail.name
        if not _exists(backup / self.trail.name) or _exists(archive):
            raise LedgerUnavailable("Check the switch backup and archive before continuing.")
        if self.trail.stat().st_mode & 0o222:
            with closing(_connect(self.trail)) as old:
                old.execute("PRAGMA journal_mode=DELETE")
                old.execute("BEGIN EXCLUSIVE")
                _no_sidecars(self.trail)
                self.trail.chmod(0o400)
        self.trail.rename(archive)
        return {"archive": str(archive), "backup": str(backup)}

    def _switch_back(self, decision: New) -> dict[str, str]:
        assert self.first
        folder = self.live.parent / f"switch-{self.first.id}"
        saved = self.live.with_name(f"replaced-{new_id()}.db")
        with TemporaryDirectory(dir=self.live.parent) as temp:
            restored = Path(temp) / self.trail.name
            _checked_restore(folder / self.trail.name, restored)
            _copy(self.live, saved)
            with closing(_connect(saved)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                _write(db, "factory", {e.id for e in self.histories["factory"]}, [decision])
            prior = folder / "backup" / self.live.name
            staged = Path(temp) / self.live.name
            if _exists(prior):
                _copy(prior, staged, restore=True)
            with _current(self.live, replace=True) as current:
                if current is None:
                    raise LedgerUnavailable("The current ledger cannot be read.")
                if not _exists(self.trail):
                    restored.rename(self.trail)
                if staged.exists():
                    staged.replace(self.live)
                else:
                    self.live.unlink()
        return {"replaced": str(saved)}


def _require_archive(live: Path, first: Event | None, old: bool) -> None:
    if not first:
        raise LedgerUnavailable("There is no completed switch to take back.")
    archive = live.parent / f"switch-{first.id}" / "trail.db"
    if not _exists(archive) or archive.stat().st_mode & 0o222:
        raise LedgerUnavailable("Cannot verify the read-only Trail archive.")
    if old:  # Interrupted between returning the Trail and retiring the ledger. Never overwrite new work.
        trail = live.with_name("trail.db")
        _no_sidecars(trail)
        if not filecmp.cmp(archive, trail, shallow=False):
            raise LedgerUnavailable("The returned Trail has changed. Check the backup before continuing.")


@contextmanager
def locked(action: str) -> Iterator[Cutoff]:
    with _guard(replace=True, switching=True) as live:
        assert live is not None
        old = _exists(live.with_name("trail.db"))
        histories = {}
        if _exists(live):
            _private_files(live)
            with _snapshot(live) as db:
                _check_db(db)
                histories = {name: _events(db, name) for name, in db.execute("SELECT DISTINCT stream FROM events")}
        else:
            _no_sidecars(live)
        first = _era(histories["factory"][0]) if "factory" in histories else None
        if action == "switch" and not old:
            raise LedgerUnavailable("Already switched." if first else "No old Trail. This installation needs no switch.")
        if action == "switch-back":
            _require_archive(live, first, old)
        with _boards() as boards:
            primary = board.board_id()
            if primary not in boards:
                raise LedgerUnavailable("Cannot switch without the board.")
            yield Cutoff(live, primary, boards, histories, first)
