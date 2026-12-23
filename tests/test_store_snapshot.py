"""`foundation/store_snapshot.py`: one committed state of a real SQLite store, whoever commits during or after the copy."""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import store_snapshot as ss  # noqa: E402
from factonio.foundation.store_kanban import StoreChangedError, open_kanban_ro  # noqa: E402


def _open(path: Path, immutable: bool) -> Optional[sqlite3.Connection]:
    return open_kanban_ro(path, strict=True, immutable=immutable, timeout=1.0)


def _rows(conn: Optional[sqlite3.Connection]) -> list[int]:
    assert conn is not None
    return [r["n"] for r in conn.execute("SELECT n FROM marks ORDER BY n")]


class TestSnapshot(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.db = self.dir / "store.db"

    def _create(self, mode: str) -> None:
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            conn.execute(f"PRAGMA journal_mode={mode}")
            conn.execute("CREATE TABLE marks (n INTEGER, filler TEXT)")
            conn.execute("INSERT INTO marks VALUES (0, ?)", ("x" * 9000,))
            conn.commit()

    def _commit(self, n: int) -> None:
        with contextlib.closing(sqlite3.connect(self.db, timeout=0.2)) as conn:  # a blocked writer fails
            conn.execute("INSERT INTO marks VALUES (?, ?)", (n, "y" * 9000))
            conn.commit()

    @contextlib.contextmanager
    def _writer(self) -> Iterator[sqlite3.Connection]:
        """A connection that stays open: a WAL store keeps its sidecars."""
        with contextlib.closing(sqlite3.connect(self.db, timeout=0.2)) as conn:
            conn.execute("INSERT INTO marks VALUES (1, 'z')")
            conn.commit()
            yield conn

    def test_an_idle_store_stays_as_captured_and_is_left_as_it_was(self) -> None:
        for mode in ("WAL", "DELETE"):
            for limit in (ss.MEMORY_MAX_BYTES, 0):  # 0: too large for memory, so a temporary file
                with self.subTest(mode=mode, limit=limit), mock.patch.object(ss, "MEMORY_MAX_BYTES", limit):
                    self.db.unlink(missing_ok=True)
                    self._create(mode)
                    before = self.db.read_bytes()
                    with contextlib.closing(sqlite3.connect(self.db)) as conn:
                        cookie = conn.execute("PRAGMA schema_version").fetchone()[0]
                    with ss.snapshot_ro(self.db, _open) as conn:
                        self.assertEqual((os.listdir(self.dir), self.db.read_bytes()), (["store.db"], before))
                        for n in (1, 2, 3):
                            self._commit(n)
                        assert conn is not None
                        self.assertEqual((_rows(conn), conn.execute("PRAGMA schema_version").fetchone()[0]), ([0], cookie))
                        with self.assertRaises(sqlite3.OperationalError):
                            conn.execute("DELETE FROM marks")
                    with self.assertRaises(sqlite3.ProgrammingError):
                        _rows(conn)
                    with ss.snapshot_ro(self.db, _open) as conn:
                        self.assertEqual(_rows(conn), [0, 1, 2, 3])
                    self.assertEqual(os.listdir(self.dir), ["store.db"])

    def test_an_active_wal_is_captured_without_joining_it_and_never_blocks_its_writer(self) -> None:
        self._create("WAL")
        with self._writer() as writer, mock.patch.object(ss, "_copy", side_effect=AssertionError("copied")):
            with ss.snapshot_ro(self.db, _open) as conn:
                writer.execute("INSERT INTO marks VALUES (2, 'z')")
                writer.commit()
                self._commit(3)
                self.assertEqual(_rows(conn), [0, 1])
            with ss.snapshot_ro(self.db, _open) as conn:
                self.assertEqual(_rows(conn), [0, 1, 2, 3])
                writer.close()  # the last one: SQLite cleans up only when no reader is connected
                self.assertEqual(os.listdir(self.dir), ["store.db"])
                self.assertEqual(_rows(conn), [0, 1, 2, 3])

    @contextlib.contextmanager
    def _after_main_copy(self, act: Any, times: int = 1) -> Iterator[Any]:
        """``act()`` runs once the main file of a WAL store was copied and before its WAL is, for ``times`` captures."""
        real, left = ss._back_up, [times]

        def back_up(source: sqlite3.Connection, copy: sqlite3.Connection) -> None:
            real(source, copy)
            if left[0]:
                left[0] -= 1
                act()

        with mock.patch.object(ss, "_back_up", side_effect=back_up) as copies:
            yield copies

    def test_a_wal_store_is_one_committed_state_whatever_a_checkpoint_does_during_the_copy(self) -> None:
        n = [10]

        def commit_and(*checkpoints: str) -> None:
            for mode in checkpoints:
                n[0] += 1
                writer.execute("UPDATE marks SET n = n + 0, filler = ?", (f"{n[0]}" * 4500,))
                writer.execute("INSERT INTO marks VALUES (?, '')", (n[0],))
                writer.commit()
                if mode:
                    writer.execute(f"PRAGMA wal_checkpoint({mode})").fetchall()

        self._create("WAL")
        with self._writer() as writer:
            for checkpoints, copies in (((), 1), (("",), 1), (("PASSIVE",), 1), (("RESTART",), 1), (("TRUNCATE",), 2),
                                        (("RESTART", ""), 2), (("TRUNCATE", ""), 2), (("RESTART", "PASSIVE", "RESTART", ""), 2)):
                with self.subTest(checkpoints=checkpoints):
                    commit_and("")
                    with self._after_main_copy(lambda c=checkpoints: commit_and(*c)) as taken, \
                            ss.snapshot_ro(self.db, _open) as conn:
                        assert conn is not None
                        self.assertEqual(_rows(conn), _rows(writer_view := _open(self.db, False)))
                        writer_view.close()  # type: ignore[union-attr]
                        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                        self.assertEqual({r[0] for r in conn.execute("SELECT DISTINCT filler FROM marks WHERE filler != ''")},
                                         {f"{n[0]}" * 4500})
                        self.assertEqual(taken.call_count, copies)

    def test_a_wal_that_is_reused_or_replaced_during_every_copy_is_never_served(self) -> None:
        self._create("WAL")
        with self._writer() as writer:
            def reuse() -> None:
                writer.execute("PRAGMA wal_checkpoint(RESTART)").fetchall()
                writer.execute("INSERT INTO marks VALUES (5, '')")
                writer.commit()

            with self._after_main_copy(reuse, 99) as copies, self.assertRaises(StoreChangedError), \
                    ss.snapshot_ro(self.db, _open):
                self.fail("served")
            self.assertEqual(copies.call_count, ss.COPY_TRIES)

        writers = [contextlib.ExitStack()]
        writers[0].enter_context(self._writer())

        def replace() -> None:
            writers.pop().close()  # the last writer leaves with its WAL and another one starts a new WAL
            writers.append(contextlib.ExitStack())
            writers[0].enter_context(self._writer())

        with self._after_main_copy(replace, 99), self.assertRaises(StoreChangedError), ss.snapshot_ro(self.db, _open):
            self.fail("served")
        writers.pop().close()

    def test_a_rolled_back_transaction_in_the_wal_is_not_served(self) -> None:
        self._create("WAL")
        with self._writer() as writer:
            writer.execute("PRAGMA cache_size = 1")
            writer.executemany("INSERT INTO marks VALUES (?, ?)", [(n, "w" * 4000) for n in range(2, 60)])
            self.assertGreater(os.path.getsize(f"{self.db}-wal"), 100_000)  # spilled before any commit
            for _ in range(2):
                with ss.snapshot_ro(self.db, _open) as conn:
                    self.assertEqual(_rows(conn), [0, 1])
                writer.rollback()

    def test_a_store_held_exclusively_is_refused_at_once_and_read_after_its_release(self) -> None:
        self._create("WAL")
        for listed in (True, False):  # whether the kernel lists its locks
            locks = ss._LOCKS if listed else self.dir / "none"
            with self.subTest(listed=listed), mock.patch.object(ss, "_HELD_S", 0.01), mock.patch.object(ss, "_LOCKS", locks):
                with contextlib.closing(sqlite3.connect(self.db)) as holder:
                    holder.execute("PRAGMA locking_mode = EXCLUSIVE")
                    holder.execute("INSERT INTO marks VALUES (0, '')")
                    holder.commit()
                    with self.assertRaises(ss.StoreHeldError), ss.snapshot_ro(self.db, _open):
                        self.fail("served")
                    with ss.snapshot_ro(self.db, _open, unreadable_absent=True) as conn:
                        self.assertIsNone(conn)
                with ss.snapshot_ro(self.db, _open) as conn:
                    self.assertEqual(set(_rows(conn)), {0})

    def test_one_listing_that_misses_a_held_lock_does_not_free_it(self) -> None:
        row = f"1: POSIX  ADVISORY  WRITE 7 00:1c:{os.stat(self.dir).st_ino} 100 200\n"
        for listings, held in (([*[""] * (ss._LISTINGS - 1), row], True), ([row], True), ([""] * ss._LISTINGS, False),
                               ([row.replace("WRITE", "READ ")] * ss._LISTINGS, False), ([row.replace("1: ", "1: -> ")] * ss._LISTINGS, False)):
            with self.subTest(listings=listings), mock.patch.object(ss, "_LOCKS") as locks:
                locks.read_text.side_effect = listings
                self.assertIs(ss._write_locked(self.dir, 120), held)
        with mock.patch.object(ss, "_LOCKS", self.dir / "none"):
            self.assertIsNone(ss._write_locked(self.dir, 120))

    def test_health_of_a_wal_store_is_read_from_its_snapshot_and_a_stuck_writer_fails_it(self) -> None:
        self._create("WAL")
        checked: list[Any] = []

        def read(busy_s: float = 0.01) -> list[int]:
            with ss.healthy_ro(self.db, _open, ss.Tries(), checked.append, busy_s) as conn:
                return _rows(conn)

        self.assertEqual(read(), [0])
        with self._writer() as writer:
            self.assertEqual(read(), [0, 1])
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                read()
            with mock.patch.object(ss, "_write_held", side_effect=[True, True, False]):
                self.assertEqual(read(5.0), [0, 1])  # one that lets go in time does not
            writer.rollback()
        self.assertNotIn(None, checked)
        self.db.unlink()
        self._create("DELETE")
        self.assertEqual((read(), checked[-1]), ([0], None))

    def test_a_capture_names_its_state_only_while_that_is_provable(self) -> None:
        for mode in ("WAL", "DELETE"):
            with self.subTest(mode=mode):
                self.db.unlink(missing_ok=True)
                self._create(mode)
                tries = ss.Tries()
                for _ in range(2):
                    with ss.snapshot_ro(self.db, _open, tries):
                        capture = tries.captured[self.db.resolve()]
                        self.assertEqual(capture.token, ss.stat_token(self.db))
                    self.assertLess(capture.at, ss.ticket())
                    self._commit(1)
                    self.assertNotEqual(capture.token, ss.stat_token(self.db))
        self.db.unlink()
        self._create("WAL")
        with self._writer(), self._after_main_copy(lambda: self._commit(2)), ss.snapshot_ro(self.db, _open, tries) as conn:
            self.assertEqual(_rows(conn), [0, 1, 2])
            self.assertIsNone(tries.captured[self.db.resolve()].token)  # the WAL grew while it was copied

    def test_a_journal_that_undoes_nothing_is_no_writer(self) -> None:
        for mode in ("WAL", "DELETE"):
            for journal in ("empty", "link"):
                with self.subTest(mode=mode, journal=journal):
                    self.db.unlink(missing_ok=True)
                    self._create(mode)
                    beside = Path(f"{self.db}-journal")
                    beside.touch() if journal == "empty" else beside.symlink_to(self.db)
                    with ss.snapshot_ro(self.db, _open) as conn:
                        self.assertEqual(_rows(conn), [0])
                    self.assertEqual(sorted(os.listdir(self.dir)), ["store.db", "store.db-journal"])
                    beside.unlink()
        self.db.unlink()
        self._create("WAL")
        beside.write_bytes(b"\xd9\xd5\x05\xf9 a journal no WAL store has")
        with self.assertRaises(sqlite3.OperationalError), ss.snapshot_ro(self.db, _open):
            self.fail("served")  # never settled by joining its WAL
        self.assertEqual(sorted(os.listdir(self.dir)), ["store.db", "store.db-journal"])

    def test_a_capture_is_placed_at_the_instant_whose_state_it_holds(self) -> None:
        for mode, step in (("WAL", "_back_up"), ("DELETE", "_live")):
            with self.subTest(mode=mode):
                self.db.unlink(missing_ok=True)
                self._create(mode)
                earlier, real, tries = [0], getattr(ss, step), ss.Tries()

                def later(*args: Any, real: Any = real, earlier: list[int] = earlier) -> Any:
                    earlier[0] = ss.ticket()  # another read captures here, before this one holds anything
                    return real(*args)

                with contextlib.closing(sqlite3.connect(self.db)) as writer:
                    writer.execute("INSERT INTO marks VALUES (1, '')")
                    if mode == "WAL":
                        writer.commit()
                    with mock.patch.object(ss, step, side_effect=later), ss.snapshot_ro(self.db, _open, tries):
                        self.assertGreater(tries.captured[self.db.resolve()].at, earlier[0])

    def test_no_read_is_placed_between_the_ticket_of_a_capture_and_the_state_it_holds(self) -> None:
        """Another read asks whether its state is still current, then a commit lands: before this capture sizes the WAL,
        or once it did, inside that size (a reused WAL keeps its length)."""
        for owner, name in ((ss.os, "fstat"), (ss, "file_token")):
            with self.subTest(before=name):
                self.db.unlink(missing_ok=True)
                self._create("WAL")
                with self._writer() as writer:
                    writer.executemany("INSERT INTO marks VALUES (1, ?)", [("w" * 4000,)] * 20)
                    writer.commit()
                    writer.execute("PRAGMA wal_checkpoint(RESTART)").fetchall()
                    writer.execute("UPDATE marks SET n = 1")
                    writer.commit()
                    self._place_beside(writer, owner, name)

    def _place_beside(self, writer: sqlite3.Connection, owner: Any, name: str) -> None:
        older, newer, placed = ss.Tries(), ss.Tries(), list[tuple[int, bool]]()
        real, asked = getattr(owner, name), threading.Thread(target=lambda: placed.append(older.instant(ss.stat_token)))
        with ss.snapshot_ro(self.db, _open, older) as conn:
            self.assertNotIn(2, _rows(conn))
        size = os.path.getsize(f"{self.db}-wal")

        def look(at: Any) -> Any:
            if not asked.ident and (isinstance(at, int) or str(at).endswith("-wal")):
                asked.start()
                asked.join(0.3)  # answered now, or only once this capture holds its state
                writer.execute("INSERT INTO marks VALUES (2, '')")
                writer.commit()
            return real(at)

        with mock.patch.object(owner, name, look), ss.snapshot_ro(self.db, _open, newer) as conn:
            self.assertIn(2, _rows(conn))
        asked.join(5)
        self.assertEqual(os.path.getsize(f"{self.db}-wal"), size)
        self.assertGreater(newer.captured[self.db.resolve()].at, placed[0][0])

    def test_each_store_that_is_still_current_counts_as_captured_now(self) -> None:
        board, trail, tries = Path("board"), Path("trail"), ss.Tries()
        early, late = ss.ticket(), ss.ticket()
        tries.captured = {board: ss.Capture("b", early), trail: ss.Capture("t", late)}
        self.assertEqual(tries.instant({board: "b", trail: "moved"}.__getitem__), (late, False))
        self.assertEqual(tries.instant({board: "moved", trail: "t"}.__getitem__), (early, False))
        placed, current = tries.instant({board: "b", trail: "t"}.__getitem__)
        self.assertTrue(current and placed > late)

    def test_a_failure_to_write_the_copy_is_neither_retried_nor_an_absent_store(self) -> None:
        self._create("WAL")

        def full(*_args: Any) -> None:
            self._commit(1)
            raise sqlite3.OperationalError("database or disk is full")

        with self._writer(), mock.patch.object(ss, "_back_up", side_effect=full) as copies:
            for absent in (False, True):
                with self.assertRaisesRegex(sqlite3.OperationalError, "full"), \
                        ss.snapshot_ro(self.db, _open, unreadable_absent=absent):
                    self.fail("served")
            self.assertEqual(copies.call_count, 2)

    def test_every_lost_capture_is_charged_once(self) -> None:
        tries, reads = ss.Tries(), []

        def read() -> None:
            reads.append(tries.left)
            if len(reads) == 1:
                tries.lost(self.db)  # one lost while capturing, then the pair turns out not to match
            raise StoreChangedError("replaced")

        with self.assertRaises(StoreChangedError):
            tries.run(read)
        self.assertEqual(reads, [3, 1])

    def test_an_open_rollback_transaction_is_never_read_nor_blocked_after_the_copy(self) -> None:
        self._create("DELETE")
        with self._writer() as writer:
            writer.execute("INSERT INTO marks VALUES (2, 'uncommitted')")
            self.assertTrue(Path(f"{self.db}-journal").exists())
            with ss.snapshot_ro(self.db, _open) as conn:
                writer.commit()
                self.assertEqual(_rows(conn), [0, 1])

    def test_a_rollback_journal_left_by_a_crash_fails_instead_of_serving_its_half_written_pages(self) -> None:
        self._create("DELETE")
        crashed = self.dir / "crashed.db"
        with self._writer() as writer:
            writer.execute("PRAGMA cache_size = 1")
            writer.execute("PRAGMA cache_spill = 1")
            writer.executemany("INSERT INTO marks VALUES (?, ?)", [(n, "w" * 4000) for n in range(2, 200)])
            shutil.copy(self.db, crashed)
            shutil.copy(f"{self.db}-journal", f"{crashed}-journal")
            writer.rollback()
        files = {p.name: p.read_bytes() for p in self.dir.glob("crashed*")}
        with self.assertRaises(sqlite3.OperationalError), ss.snapshot_ro(crashed, _open):
            self.fail("served")
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.glob("crashed*")}, files)

    def _racing(self, commits: int, *, fail: bool = False) -> Any:
        """A copy whose first ``commits`` runs lose to a commit (``fail``: and read half-written pages)."""
        real, left = ss._copy, list(range(1, commits + 1))

        def copy(conn: sqlite3.Connection) -> sqlite3.Connection:
            found = real(conn)
            if left:
                self._commit(left.pop(0))
                if fail:
                    found.close()
                    raise sqlite3.DatabaseError("database disk image is malformed")
            return found

        return mock.patch.object(ss, "_copy", side_effect=copy)

    def test_a_copy_that_lost_to_a_commit_is_taken_again(self) -> None:
        for fail in (False, True):
            with self.subTest(fail=fail):
                self.db.unlink(missing_ok=True)
                self._create("WAL")
                with self._racing(2, fail=fail) as copies, ss.snapshot_ro(self.db, _open) as conn:
                    self.assertEqual((_rows(conn), copies.call_count), ([0, 1, 2], 3))
                with self._racing(ss.COPY_TRIES, fail=fail), self.assertRaises(StoreChangedError), \
                        ss.snapshot_ro(self.db, _open):
                    self.fail("served")

    def test_a_writer_that_won_and_stays_is_captured_from_its_wal(self) -> None:
        self._create("WAL")
        back = contextlib.ExitStack()
        self.addCleanup(back.close)
        real = ss._copy

        def copy(conn: sqlite3.Connection) -> sqlite3.Connection:
            found = real(conn)
            self._commit(1)
            back.enter_context(self._writer())
            return found

        with mock.patch.object(ss, "_copy", side_effect=copy) as copies, ss.snapshot_ro(self.db, _open) as conn:
            self.assertEqual((_rows(conn), copies.call_count), ([0, 1, 1], 1))

    def test_a_write_inside_the_last_writes_clock_tick_is_waited_out(self) -> None:
        self._create("WAL")
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) < 3:
                os.utime(self.db)

        os.utime(self.db)
        with mock.patch.object(ss, "_TICK_S", 5.0), mock.patch.object(ss.time, "sleep", side_effect=sleep), \
                self.assertRaises(StoreChangedError), ss.snapshot_ro(self.db, _open):
            self.fail("served")
        self.assertEqual(slept.count(5.0), ss._TICKS * ss.COPY_TRIES)
        os.utime(self.db, (1, 1))
        with mock.patch.object(ss.time, "sleep", side_effect=AssertionError("slept")), ss.snapshot_ro(self.db, _open) as conn:
            self.assertEqual(_rows(conn), [0])

    def test_absence_and_damage_are_told_apart_from_a_change(self) -> None:
        with ss.snapshot_ro(self.db, _open) as conn:
            self.assertIsNone(conn)
        self.db.write_bytes(b"not a database" * 100)
        with self.assertRaises(sqlite3.DatabaseError) as raised, ss.snapshot_ro(self.db, _open):
            self.fail("served")
        self.assertNotIsInstance(raised.exception, StoreChangedError)
        self.db.unlink()
        self._create("WAL")
        answers = [None]

        def unsure(path: Path, immutable: bool) -> Optional[sqlite3.Connection]:
            if answers:  # what looked like no usable store was one being rewritten
                self._commit(1)
                return answers.pop()
            return _open(path, immutable)

        with ss.snapshot_ro(self.db, unsure) as conn:
            self.assertEqual(_rows(conn), [0, 1])

    def test_a_failed_copy_closes_both_databases(self) -> None:
        self._create("DELETE")
        source = _open(self.db, True)
        assert source is not None
        opened: list[sqlite3.Connection] = []
        real = sqlite3.connect

        class Broken(sqlite3.Connection):
            def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
                if "query_only" in sql:
                    raise sqlite3.OperationalError("disk full")
                return super().execute(sql, *args)

        def connect(name: str) -> sqlite3.Connection:
            opened.append(real(name, factory=Broken))
            return opened[-1]

        with mock.patch.object(ss.sqlite3, "connect", side_effect=connect), \
                self.assertRaisesRegex(sqlite3.OperationalError, "disk full"):
            ss._copy(source)
        for conn in (source, *opened):
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")
        self.assertEqual(len(opened), 1)


if __name__ == "__main__":
    unittest.main()
