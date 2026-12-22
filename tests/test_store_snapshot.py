"""`foundation/store_snapshot.py`: one committed state of a real SQLite store, whoever commits during or after the copy."""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import sys
import tempfile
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

    def test_an_active_wal_is_joined_not_copied_and_never_blocks_its_writer(self) -> None:
        self._create("WAL")
        with self._writer() as writer, mock.patch.object(ss, "_copy", side_effect=AssertionError("copied")):
            with ss.snapshot_ro(self.db, _open) as conn:
                writer.execute("INSERT INTO marks VALUES (2, 'z')")
                writer.commit()
                self._commit(3)
                self.assertEqual(_rows(conn), [0, 1])
            with ss.snapshot_ro(self.db, _open) as conn:
                self.assertEqual(_rows(conn), [0, 1, 2, 3])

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
            with self.subTest(fail=fail), mock.patch.object(ss, "_WATCH_S", 0.01):
                self.db.unlink(missing_ok=True)
                self._create("WAL")
                with self._racing(2, fail=fail) as copies, ss.snapshot_ro(self.db, _open) as conn:
                    self.assertEqual((_rows(conn), copies.call_count), ([0, 1, 2], 3))
                with self._racing(ss.COPY_TRIES, fail=fail), self.assertRaises(StoreChangedError), \
                        ss.snapshot_ro(self.db, _open):
                    self.fail("served")

    def test_a_writer_that_keeps_winning_is_joined_once_it_is_back(self) -> None:
        self._create("WAL")
        back = contextlib.ExitStack()
        self.addCleanup(back.close)
        real = ss._writer_present

        def present(path: Path) -> bool:
            if copies.called and not real(path):
                back.enter_context(self._writer())
            return real(path)

        with self._racing(ss.COPY_TRIES) as copies, mock.patch.object(ss, "_writer_present", side_effect=present), \
                ss.snapshot_ro(self.db, _open) as conn:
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

        with mock.patch.object(ss, "_WATCH_S", 0.01), ss.snapshot_ro(self.db, unsure) as conn:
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
