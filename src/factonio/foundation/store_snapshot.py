"""One committed state of a SQLite store that stays readable however long the caller works and whoever commits meanwhile.

`store_kanban.guarded_ro` reads an idle store in place and can only discard what it read once a writer changed the file.
`snapshot_ro` settles that before the caller pays for anything, on a private copy that SQLite itself opens. It never
joins a WAL store: a reader that is still connected when the last writer closes makes SQLite leave that writer's
``-wal`` / ``-shm`` behind. The source is never created, written, checkpointed or locked (a rollback-journal store is
locked shared, as any reader does, for the length of its copy), so its writers behave as if nobody read.

Why a copy of a WAL store is one committed state: only a checkpoint changes the main file, and only with frames of the
current WAL. The main file is copied first and the WAL after it, and both count only if the WAL is still the same file
with the same header. SQLite writes a new random salt there before it reuses a WAL, so an unchanged header means that
the copied WAL still holds every page a checkpoint may have been writing into the main file. SQLite then recovers the
pair, checksums included, up to the last commit."""

from __future__ import annotations

import itertools
import os
import sqlite3
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext, suppress
from pathlib import Path
from typing import BinaryIO, NamedTuple, Optional, TypeVar

from .store_kanban import StoreChangedError, file_token, open_kanban_ro, sqlite_idle, sqlite_problem

COPY_TRIES = 3
MEMORY_MAX_BYTES = 256 << 20  # a larger copy lives in SQLite's own unnamed temporary file, removed on close
_TICK_S = 0.012  # file timestamps may be this coarse: two writes inside one tick can look like one
_TICKS = 8
_POLL_S = 0.002
_HELD_S = 3.0  # how long a read waits for a connection that holds a whole WAL store exclusively
_WAL_HEADER, _CHUNK = 32, 1 << 20
# The bytes SQLite locks for writing: the main file of an exclusive holder, the ``-shm`` of a WAL store's writer.
_EXCLUSIVE_LOCK, _WAL_WRITE_LOCK = 0x40000002, 120
_LOCKS, _LISTINGS = Path("/proc/locks"), 8

Opener = Callable[[Path, bool], Optional[sqlite3.Connection]]
FileToken = Optional[tuple[int, int, int, int]]
_T = TypeVar("_T")
_TICKETS, _ORDER = itertools.count(1), threading.RLock()


def ticket() -> int:
    """The next instant in this process's one order of events (`Capture`, `Tries.instant`). Whoever holds `_ORDER` across
    a ticket and a look at a store saw that store at that instant, as far as every other ticket can tell."""
    with _ORDER:
        return next(_TICKETS)


class Capture(NamedTuple):
    """Which state a snapshot holds: the `stat_token` naming exactly that state (``None``: not provable) and an instant
    (`ticket`) at which it was the store's newest. ``missing``: there was no such file."""

    token: Optional[str]
    at: int
    missing: bool = False


class StoreHeldError(sqlite3.OperationalError):
    """Another connection holds the store exclusively and did not let go."""


def contended(exc: BaseException) -> bool:
    """Whether a read failed only because others were using a store, not because of the store itself."""
    return isinstance(exc, StoreChangedError) or isinstance(exc.__cause__, StoreHeldError)


class Tries:
    """The captures one read may lose to writers before it fails: one budget for every store it pins. ``captured`` holds
    each pinned store's `Capture` by its real path."""

    def __init__(self, count: int = COPY_TRIES) -> None:
        self.left = count
        self.captured: dict[Path, Capture] = {}

    def lost(self, path: Path) -> None:
        self.left -= 1
        if self.left <= 0:
            raise StoreChangedError(f"{path.name} changed during every copy")

    def run(self, read: Callable[[], _T]) -> _T:
        """``read()``, repeated while it raises `StoreChangedError` and captures are left. Each lost capture costs one:
        those `lost` counted are not charged again."""
        while True:
            try:
                return read()
            except StoreChangedError:
                self.left -= self.left > 0
                if self.left <= 0:
                    raise

    def instant(self, token: Callable[[Path], str]) -> tuple[int, bool]:
        """``(the read's place among others, whether every captured state is still its store's newest)``. The place is
        the earliest over the stores of the last `ticket` at which each captured state was known to be the newest: now
        while it still is, else its capture (also when that cannot be told). ``token`` (`stat_token`) is asked after the
        ticket is drawn, so no later state can have an earlier one."""
        with _ORDER:
            now = ticket()
            current = [c.token is not None and token(path) == c.token for path, c in self.captured.items()]
        return min(now if still else c.at for still, c in zip(current, self.captured.values(), strict=True)), all(current)


def stat_token(path: Path) -> str:
    """``os.stat`` token of a SQLite file and its WAL; an empty WAL (a reader just opened it) reads as absent. The
    ctime moves on a permission change too, so a store that became unreadable never matches its earlier token."""
    parts = []
    for p in (path, Path(f"{path}-wal")):
        try:
            st = os.stat(p)
        except (FileNotFoundError, NotADirectoryError):
            st = None
        parts.append(f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}" if st is not None and st.st_size
                     else "0")
    return "|".join(parts)


@contextmanager
def snapshot_ro(path: Path, opener: Opener, tries: Optional[Tries] = None, *, unreadable_absent: bool = False
                ) -> Iterator[Optional[sqlite3.Connection]]:
    """``opener(path, immutable)``'s store (``None``: absent) as one committed state no later commit changes.
    `StoreChangedError` once ``tries`` are spent with no such state proven, always before the caller's first read.
    ``unreadable_absent``: a WAL store that cannot be opened at all (held, denied or damaged) is ``None`` too."""
    conn = _acquire(path, opener, tries or Tries(), unreadable_absent)
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


@contextmanager
def healthy_ro(path: Path, opener: Opener, tries: Tries, check: Callable[[Optional[sqlite3.Connection]], None],
               busy_s: float) -> Iterator[Optional[sqlite3.Connection]]:
    """`snapshot_ro` of a store that also passes ``check(pinned)`` (`store_kanban.store_health`; its error is raised).
    A WAL store is checked on its snapshot (``pinned``), because the check's own connection could leave sidecars or
    checkpoint the store; that it takes a write is `_write_held`'s answer within ``busy_s``. Any other store is checked
    first, as an owner's action checks it. Only for what is shown: whatever changes a store takes its real lock."""
    if not (wal := _wal_format(path)):
        check(None)
    with snapshot_ro(path, opener, tries) as conn:
        if wal and conn is not None:
            check(conn)
            if not _released(lambda: _write_held(path), busy_s):
                raise StoreHeldError("database is locked")
        yield conn


def _wal_format(path: Path) -> bool:
    """Whether the store at ``path`` is in WAL mode, without joining or creating a WAL."""
    try:
        if (conn := open_kanban_ro(path, strict=True, nolock=True)) is not None:
            with closing(conn):
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error as exc:  # without locks SQLite refuses that format before it creates anything
        return getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_CANTOPEN
    return False


def _write_locked(path: Path, first_byte: int) -> Optional[bool]:
    """Whether a connection of any process holds SQLite's write lock at ``first_byte`` of ``path``; ``None`` where the
    kernel does not list locks. The list comes in pages, so one listing can miss a lock while others come and go: only
    `_LISTINGS` in a row without it mean that it is free. Asking SQLite would take a lock itself, and closing a
    descriptor of the file would drop this process's own. shortcut: only the inode is compared (btrfs reports another
    device number there); compare the device too if a store on another file system ever shares one."""
    try:
        inode = str(os.stat(path).st_ino)
        return any(_lists_write(_LOCKS.read_text(encoding="ascii"), inode, first_byte) for _ in range(_LISTINGS))
    except FileNotFoundError:
        return False if _LOCKS.exists() else None
    except OSError:
        return None


def _lists_write(locks: str, inode: str, first_byte: int) -> bool:
    rows = (line.split() for line in locks.splitlines())
    return any(r[1] == "POSIX" and r[3] == "WRITE" and r[5].rsplit(":", 1)[-1] == inode and int(r[6]) <= first_byte
               and (r[7] == "EOF" or int(r[7]) >= first_byte) for r in rows if len(r) == 8)


def _held(path: Path) -> bool:
    """Whether another connection holds the whole WAL store exclusively, as every other reader would find it.
    shortcut: where the kernel lists no locks, a WAL without its ``-shm`` is taken for such a holder's; ask the kernel
    there too (``F_GETLK`` in a child process) if a store restored without its ``-shm`` must stay readable."""
    if not os.path.lexists(f"{path.resolve()}-wal"):
        return False
    held = _write_locked(path, _EXCLUSIVE_LOCK)
    return not os.path.lexists(f"{path.resolve()}-shm") if held is None else held


def _write_held(path: Path) -> bool:
    """Whether a connection holds the WAL store's write lock. shortcut: ``False`` where the kernel lists no locks, so
    there a stuck writer does not make the shown pause state unknown; see `_held` for the upgrade."""
    return _held(path) or bool(_write_locked(Path(f"{path.resolve()}-shm"), _WAL_WRITE_LOCK))


def _released(held: Callable[[], bool], wait_s: float) -> bool:
    deadline = time.monotonic() + wait_s
    while held():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_S)
    return True


def _acquire(path: Path, opener: Opener, tries: Tries, unreadable_absent: bool) -> Optional[sqlite3.Connection]:
    while True:
        found = _capture(path, opener, unreadable_absent)
        if found is not None:
            conn, tries.captured[path.resolve()] = found
            return conn
        tries.lost(path)  # and again at once: right after a writer closed is when the next one is furthest away


def _capture(path: Path, opener: Opener, unreadable_absent: bool) -> Optional[tuple[Optional[sqlite3.Connection], Capture]]:
    """The store and which state of it that is, or ``None`` when a writer interfered."""
    real = path.resolve()
    if not _released(lambda: _held(path), _HELD_S):
        if unreadable_absent:
            return None, Capture(None, ticket())
        raise StoreHeldError("database is locked")
    settled = _settled(path)
    before, token, at = file_token(path), stat_token(real) if settled else None, ticket()
    try:
        held, conn = _copied(path, opener, before, settled)
    except (sqlite3.Error, PermissionError) as exc:
        if sqlite_problem(exc) == "corrupt" and file_token(path) != before:
            return None  # what failed was a file being rewritten, not a damaged store
        if unreadable_absent and not _readable(path):
            return None, Capture(None, at)
        raise
    if held is not None:
        return conn, Capture(token if stat_token(real) == token else None, held, before is None)
    if conn is not None:
        conn.close()
    return None


def _copied(path: Path, opener: Opener, before: FileToken, settled: bool
            ) -> tuple[Optional[int], Optional[sqlite3.Connection]]:
    """``(the `ticket` at which what was copied was the store's newest state, the store)``, ``None`` for the first when
    it is not one committed state; ``before``: the main file's token before anything was opened, so a checkpoint since
    then has moved it."""
    with _open_wal(path) as wal:
        if wal is not None and len(header := wal.read(_WAL_HEADER)) == _WAL_HEADER:
            return _recovered(path, opener, wal, header, before)
        if _journaled(path):
            if _wal_format(path):
                return None, None  # its WAL is never joined
            source = _live(opener(path, False))
            return ticket(), _copy(source) if source is not None else None  # no commit until the copy ends
        if not settled:
            return None, None
        at, source = ticket(), opener(path, before is not None)
        found = _copy(source) if source is not None else None
        return at if file_token(path) == before else None, found


def _journaled(path: Path) -> bool:
    """A rollback journal with content: an empty one, or a link (which SQLite never follows), undoes nothing."""
    try:
        journal = os.lstat(f"{path.resolve()}-journal")
    except FileNotFoundError:
        return False
    return stat.S_ISREG(journal.st_mode) and journal.st_size > 0


@contextmanager
def _open_wal(path: Path) -> Iterator[Optional[BinaryIO]]:
    """The store's ``-wal`` (``None``: there is none), unbuffered: every read asks the file again. SQLite takes no lock
    on this file, so closing it drops none."""
    try:
        wal = open(f"{path.resolve()}-wal", "rb", buffering=0)
    except FileNotFoundError:
        wal = None
    with wal if wal is not None else nullcontext():
        yield wal


def _readable(path: Path) -> bool:
    """Whether the main file opens as a SQLite database and its WAL can be read, without joining it."""
    try:
        with _open_wal(path):
            source = open_kanban_ro(path, strict=True, immutable=True)
            if source is not None:
                with closing(source):
                    source.execute("PRAGMA schema_version").fetchone()
        return True
    except (sqlite3.Error, PermissionError):
        return False


def _recovered(path: Path, opener: Opener, wal: BinaryIO, header: bytes, before: FileToken
               ) -> tuple[Optional[int], Optional[sqlite3.Connection]]:
    """The last commit of a store whose WAL holds frames (`_copied`), from private copies of its two files; the module
    docstring says why the checks below suffice."""
    with tempfile.TemporaryDirectory(prefix="factonio-store-", ignore_cleanup_errors=True) as work:
        private = Path(work) / "store.db"
        source = open_kanban_ro(path, strict=True, immutable=True)
        if source is None:
            return None, None
        with closing(source), closing(sqlite3.connect(private)) as copy:
            copy.execute("PRAGMA synchronous = OFF")
            _back_up(source, copy)
        with _ORDER:  # a commit may land in the frames being copied: no other ticket falls before the last of them
            at, held = ticket(), os.fstat(wal.fileno())
            now = file_token(Path(f"{path.resolve()}-wal"))
            if now is None or now[:2] != (held.st_dev, held.st_ino) or (file_token(path) or ())[:2] != (before or ())[:2]:
                return None, None
            _copy_wal(wal, held.st_size, Path(f"{private}-wal"))
        wal.seek(0)
        if wal.read(_WAL_HEADER) != header:
            return None, None
        return at, _live(opener(private, False))  # open files outlive the directory; SQLite's go with the connection


def _copy_wal(wal: BinaryIO, size: int, to: Path) -> None:
    """The first ``size`` bytes: every frame a checkpoint wrote so far is before them; later ones are later commits."""
    wal.seek(0)
    with open(to, "wb") as out:
        while size > 0 and (chunk := wal.read(min(size, _CHUNK))):
            size -= out.write(chunk)


def _settled(path: Path) -> bool:
    """Wait out the clock tick of the last write, so that any later write moves the tokens; ``False`` while writes keep
    coming. An open WAL is captured either way, so for one a single tick is enough."""
    for tick in range(_TICKS):
        try:
            newest = os.stat(path).st_mtime
        except OSError:
            return True
        with suppress(OSError):
            newest = max(newest, os.stat(f"{path.resolve()}-wal").st_mtime)
        if not 0 <= time.time() - newest < _TICK_S:
            return True
        if tick and not sqlite_idle(path):
            return False
        time.sleep(_TICK_S)
    return False


def _live(conn: Optional[sqlite3.Connection]) -> Optional[sqlite3.Connection]:
    """``conn`` inside a started read transaction (without a WAL it blocks commits: `_copy` at once)."""
    if conn is None:
        return None
    try:
        conn.execute("BEGIN")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()  # a deferred transaction starts here
    except BaseException:
        conn.close()
        raise
    return conn


def _copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    """A private read-only copy of ``conn``'s database with its schema cookie; ``conn`` is closed."""
    with closing(conn):
        size = int(conn.execute("SELECT page_count * page_size FROM pragma_page_count, pragma_page_size").fetchone()[0])
        copy = sqlite3.connect(":memory:" if size <= MEMORY_MAX_BYTES else "")
        try:
            _back_up(conn, copy)
            copy.execute("PRAGMA query_only = ON")
            copy.row_factory = conn.row_factory
        except BaseException:
            copy.close()
            raise
    return copy


def _back_up(source: sqlite3.Connection, copy: sqlite3.Connection) -> None:
    cookie = int(source.execute("PRAGMA schema_version").fetchone()[0])
    source.backup(copy)
    copy.execute(f"PRAGMA schema_version = {cookie}")  # the backup bumps it
