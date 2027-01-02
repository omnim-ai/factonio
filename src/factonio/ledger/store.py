"""Append-only SQLite event ledger for the root Hermes home."""

from __future__ import annotations

import errno
import filecmp
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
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
from ..foundation.vocabulary import PLUGIN_ID, WORKER_PROFILE, StateUnknown, now_iso
from .events import Cause, EVENT_VERSION, PREVIOUS, TYPES as TYPES, Event, New, check_stream, decode, encode, event_key, same_event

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


def regular_file(path: Path) -> bool:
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
    trail = path.with_name("trail.db")
    if regular_file(trail):
        if era := era_on_disk(path):
            if returning(trail, era):
                raise NotReady("The Trail is back. Run `hermes factonio ledger switch-back` again to finish the return.")
            raise late(trail)
        raise NotReady("The old Trail is still in place. Stop work and run `hermes factonio ledger switch` in the owner's terminal.")


def _require_unused(path: Path, *, used: bool) -> None:
    if used or era_on_disk(path) or any(regular_file(path.with_name(path.name + s)) for s in ("-wal", "-shm", "-journal")):
        raise NotReady(loss_message(path))
    if has_cards():
        if _backups(path.parent / "backups"):
            raise NotReady(loss_message(path))
        if any(regular_file(p) for p in path.parent.glob("switch-e_*/returned")):
            raise NotReady("The returned Trail is missing. To leave the old Cards behind, run `hermes factonio ledger switch`.")
        raise NotReady("The ledger is missing and only Cards remain. Restore it if used before. For old Cards run `hermes factonio ledger switch`.")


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
        elif not regular_file(path) and not regular_file(marker):
            _require_switched(path)
            _require_unused(path, used=False)
            yield None
            return
        with os.fdopen(os.open(marker, flags | os.O_NOFOLLOW, 0o600), "rb") as guard:
            fd = guard.fileno()
            # An empty guard is a home nobody used yet, or a first write that did not finish. Only who creates needs it alone.
            _lock(fd, replace, create and not os.fstat(fd).st_size)
            if not switching:
                _require_switched(path)
            if not replace and not regular_file(path):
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
            if replace and regular_file(path):  # A preview alone must not mark an unused home as used.
                _mark_used(fd)
    except (OSError, sqlite3.Error) as exc:
        raise LedgerUnavailable(_problem(exc)) from None


def _lock(fd: int, replace: bool, first_write: bool) -> None:
    deadline = time.monotonic() + _WAIT
    if replace:
        try:
            lock_store(fd, exclusive=True, deadline=deadline - 2)
            return
        except sqlite3.OperationalError:
            print("Waiting for another process to release the ledger lock.", file=sys.stderr, flush=True)
    lock_store(fd, exclusive=replace or first_write, deadline=deadline)


def _problem(exc: OSError | sqlite3.Error) -> str:
    code = getattr(exc, "sqlite_errorcode", 0) & 255
    if code == sqlite3.SQLITE_FULL or getattr(exc, "errno", None) == errno.ENOSPC or "disk full" in str(exc).lower():
        return "The disk is full. Free space on the disk that holds Factonio's data and try again."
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
        if (entry := path.with_name(path.name + suffix)) != path:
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
        try:
            check_stream(row[2])
        except (ValueError, UnboundLocalError):  # decoding the first row can fail before SQLite yields it
            raise _Damaged(DAMAGED_RECORD) from None
        raise _Damaged(f"The ledger contains an unreadable event for {row[2]}. Check your ledger backups before restoring one.", row[2]) from None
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
        return db is not None and db.execute("SELECT 1 FROM events WHERE key IN (?,?)", (event_key(key), key)).fetchone() is not None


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
    if (key := event_key(new.key)) is not None:
        row = db.execute("SELECT * FROM events WHERE key IN (?,?)", (key, new.key)).fetchone()
        if row:
            prior = decode(row)
            if (prior.stream, prior.type, prior.actor, prior.cause) != (stream, new.type, new.actor, cause) or not same_event(prior, new):
                raise KeyReused("Another event already uses this key.")
            return prior
    fields = (new.identity or new_id(), stream, n, new.type, EVENT_VERSION, now_iso(), new.actor, cause, key, data)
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
    if not regular_file(source):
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
    era = era_on_disk(ledger_path())
    copies = []
    for path in sorted(folder.iterdir()) if folder.exists() else ():
        try:
            if _BACKUP.fullmatch(path.name) and regular_file(path):
                with _snapshot(path, backup_file=True) as db:
                    first = _era(db)
                    if (first.id if first else None) == era:
                        copies.append(path)
        except (OSError, sqlite3.Error, LedgerUnavailable):
            continue  # An unreadable copy never counts toward freshness or rotation.
    return copies


def loss_message(live: Path, reason: str = "The event ledger is missing.") -> str:
    for copy in reversed(_backups(live.parent / "backups")):
        try:
            with _snapshot(copy, backup_file=True) as db:
                _check(db)
            return f"{reason} Run `hermes factonio ledger restore {copy.name}` in the owner's terminal."
        except (OSError, sqlite3.Error, LedgerUnavailable):
            continue
    return f"{reason} There is no checked local backup from this era. Recover an off-disk copy from this era before continuing."


def _publish(path: Path, folder: Path) -> Path:
    folder.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temp:
        staged = Path(temp) / "snapshot"
        _copy(path, staged)
        target = folder / f"ledger-{time.time_ns()}-{secrets.token_hex(4)}.db"
        staged.replace(target)
        return target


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
            target = _publish(path, folder)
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
        first = _era(backup)
        active = _era(db) if db else None
        era = era_on_disk(live)
        if (first.id if first else None) != era or db and (active.id if active else None) != era:
            raise LedgerUnavailable(loss_message(live, "That backup belongs to a different era. It would undo the switch."))
        retained = dict.fromkeys(_fingerprints(backup))
    digest = hashlib.sha256()
    for event in retained:
        digest.update(event)
    digest.update(b"live")
    present = regular_file(live)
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
        if not regular_file(path):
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
                if _review(path, staged, live, db) != expected and expected is not None:
                    raise LedgerUnavailable("The ledger or backup changed.")
                if regular_file(live):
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


def no_sidecars(path: Path) -> None:
    left = [path.name + suffix for suffix in ("-wal", "-shm", "-journal") if regular_file(path.with_name(path.name + suffix))]
    if left and not regular_file(path):
        held = f" {path.name}-wal can hold events that no backup has." if f"{path.name}-wal" in left else ""
        raise LedgerUnavailable(f"The ledger file is gone, but {', '.join(left)} remained.{held} First close every program that "
                                f"still uses the ledger. Then move what remained out of {path.parent}, keep it, and restore again.")
    if left:
        raise LedgerUnavailable("Close all ledger connections before restoring.")


@contextmanager
def _current(path: Path, *, replace: bool) -> Iterator[sqlite3.Connection | None]:
    """Under the exclusive ledger guard, never open the raw file while SQLite holds it."""
    if regular_file(path):
        _private_files(path)
        with closing(_connect(path)) as db:
            if _readable(db):
                with _quiescent(path, db) if replace else nullcontext():
                    yield db
                return
    no_sidecars(path)
    yield None


@contextmanager
def _quiescent(path: Path, db: sqlite3.Connection) -> Iterator[None]:
    # Flush any recovered WAL and refuse a connection still using it before replacing the main file.
    db.rollback()
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("BEGIN EXCLUSIVE")
    try:
        no_sidecars(path)
        yield
    except Exception:
        db.rollback()
        db.execute("PRAGMA journal_mode=WAL")
        raise


def _era(db: sqlite3.Connection) -> Event | None:
    row = db.execute("SELECT * FROM events WHERE seq=1 AND stream='factory' AND type='decision.made'").fetchone()
    first = _history([row])[0] if row else None
    return first if first and first.data.get("kind") == "new_era" else None


def current_era() -> Event | None:
    with page_snapshot() as db:
        return _era(db) if db else None


@dataclass
class Cutoff:
    live: Path
    primary: str
    boards: dict[str, sqlite3.Connection]
    histories: dict[str, list[Event]]
    first: Event | None
    previous: Path
    keep: Callable[[Cutoff, Path, str], None]
    retire: Callable[[Event, Path], Path]
    return_trail: Callable[[Cutoff, New], dict[str, str]]

    @property
    def trail(self) -> Path:
        return self.live.with_name("trail.db")

    def _backup(self, folder: Path, trail: str) -> None:
        folder.mkdir(mode=0o700)
        self.keep(self, folder, trail)
        if regular_file(self.previous):
            _copy(self.previous, folder / self.live.name)
        with TemporaryDirectory(dir=folder.parent) as empty:
            for source in folder.iterdir():
                checked_restore(source, Path(empty) / source.name, trail)

    def save_return(self, snapshot: Path, decision: New) -> None:
        _copy(self.live, snapshot)
        with closing(_connect(snapshot)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            _write(db, "factory", {e.id for e in self.histories["factory"]}, [decision])

    def commit(self, decision: New) -> dict[str, str]:
        if decision.data["option"] == "switch-back":
            return self.return_trail(self, decision)
        with TemporaryDirectory(dir=self.live.parent) as temp:
            staged = Path(temp) / self.live.name
            self._backup(Path(temp) / "backup", decision.data["trail"])
            _initialize(staged)
            with closing(_connect(staged)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                [first] = _write(db, "factory", set(), [decision])
            no_sidecars(staged)
            folder = self.live.parent / f"switch-{first.id}"
            folder.mkdir(mode=0o700)
            (Path(temp) / "backup").rename(folder / "backup")
            # Stage the first checked snapshot too. There must be no window with a new era but no backup.
            snapshot = _publish(staged, self.live.parent / "backups")
            with _current(self.live, replace=True) as prior:
                if prior is None and regular_file(self.live):
                    raise LedgerUnavailable("The previous ledger cannot be read.")
                if first.data["trail"] == "missing":
                    archive = self.retire(first, folder)
                staged.replace(self.live)
            if first.data["trail"] != "missing":
                archive = self.retire(first, folder)
            return {"archive": str(archive), "backup": str(folder / "backup"), "snapshot": str(snapshot)}


def returning(trail: Path, era: str) -> bool:
    receipt = trail.parent / f"switch-{era}" / "returning"
    return regular_file(trail) and regular_file(receipt) and receipt.read_text() == str(trail.stat().st_ino)


def era_on_disk(live: Path) -> str | None:
    active = [p.name.removeprefix("switch-") for p in live.parent.glob("switch-e_*")
              if (regular_file(p / "trail.db") or regular_file(p / "missing")) and not regular_file(p / "returned")]
    if len(active) > 1:
        raise LedgerUnavailable("Several archives are active. Check the switch folders before restoring.")
    return active[0] if active else None


def late(trail: Path) -> NotReady:
    return NotReady(f"An older process put {trail} back after the switch. Stop that process and move that file away "
                    "with its side files. Keep them separately, then retry.")


@contextmanager
def boards() -> Iterator[dict[str, sqlite3.Connection]]:
    with ExitStack() as stack:
        result = {}
        for slug in (None, *board.board_slugs()):
            key = board.board_id(slug)
            if key not in result:
                conn = board.open_kanban_ro(board.resolve_kanban_db_path(slug), strict=True, whole_board=True)
                if conn is not None:
                    stack.enter_context(closing(conn))
                    stack.enter_context(board.read_snapshot(conn))
                    result[key] = conn
        yield result


def cards(conn: sqlite3.Connection) -> Iterator[sqlite3.Row]:
    yield from conn.execute(f"SELECT title, id, status, {board.WORKSTREAM_SELECT} FROM tasks WHERE assignee=? OR created_by=? ORDER BY id",
                            (WORKER_PROFILE, PLUGIN_ID))


def has_cards() -> bool:
    with boards() as all_boards:
        return any(next(cards(conn), None) is not None for conn in all_boards.values())


def finish_return(live: Path, first: Event) -> None:
    # The old process may already be appending. Never compare or overwrite its returned inode.
    folder = live.parent / f"switch-{first.id}"
    with TemporaryDirectory(dir=live.parent) as temp, _current(live, replace=True) as current:
        if current is None:
            raise LedgerUnavailable("The current ledger cannot be read.")
        staged = Path(temp) / live.name
        if first.data["previous"]:
            _copy(folder / "backup" / live.name, staged, restore=True)
        (folder / "returned").touch(mode=0o600)
        if first.data["previous"]:
            staged.replace(live)
        else:
            os.truncate(live.with_suffix(".lock"), 0)
            live.unlink()


def checked_restore(source: Path, target: Path, trail: str) -> None:
    shutil.copyfile(source, target)
    target.chmod(0o600)
    if not filecmp.cmp(source, target, shallow=False):
        raise LedgerUnavailable("The restored file differs from its backup.")
    if target.suffix == ".db" and (target.name != "trail.db" or target.stat().st_size and trail != "damaged"):
        with closing(_connect(target, readonly=True)) as restored:
            if restored.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise LedgerUnavailable("A database did not pass the switch integrity check.")


@contextmanager
def switch_files() -> Iterator[tuple[Path, Event | None]]:
    with _guard(replace=True, switching=True) as live:
        assert live is not None
        first = None
        if regular_file(live):
            _private_files(live)
            with _snapshot(live) as db:
                first = _era(db)
        else:
            no_sidecars(live)
        yield live, first


def switch_histories(previous: Path) -> dict[str, list[Event]]:
    if not regular_file(previous):
        return {}
    with _snapshot(previous, backup_file=previous != ledger_path()) as db:
        _check(db)
        return {name: _events(db, name) for name, in db.execute("SELECT DISTINCT stream FROM events")}
