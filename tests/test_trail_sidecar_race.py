"""A WAL can disappear at access time and be back before the writer reinspects it."""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from factonio.ledger import LedgerUnavailable


class TestTrailSidecarRace(unittest.TestCase):
    def test_transition_survives_wal_recreation(self) -> None:
        from factonio import trail

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            self.enterContext(patch("factonio.ledger.store.ledger_path", return_value=db))
            wal = Path(f"{db}-wal")
            trail.log_decision("seed")
            access = os.access
            observations: list[bool] = []
            with ExitStack() as peers:
                def reader() -> sqlite3.Connection:
                    conn = peers.enter_context(closing(sqlite3.connect(db)))
                    conn.execute("SELECT 1 FROM events").fetchall()
                    return conn

                first = reader()
                self.assertTrue(wal.is_file())

                def at_access(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
                    if path != wal or observations:
                        return access(path, mode, *args, **kwargs)
                    # Schedule the last close and next open around the real permission check.
                    first.close()
                    observations.append(access(path, mode, *args, **kwargs))
                    reader()
                    observations.append(access(path, mode, *args, **kwargs))
                    return observations[0]

                with patch("os.access", at_access):
                    row = trail.record_transition("cold", workstream="race")

            self.assertEqual(observations, [False, True], "WAL recreation window not exercised")
            self.assertIsNotNone(row, "record_transition dropped the decision after WAL recreation")
            assert row is not None
            saved = trail.query_decisions(workstream="race")
            self.assertEqual([(r["id"], r["decision"]) for r in saved], [(row["id"], "cold")])


class TestSidecarRevalidation(unittest.TestCase):
    """A failed sidecar access gets a finite, fresh reinspection: only renewed usability or absence passes."""

    def _trail(self, tmp: str, peers: ExitStack) -> Path:
        from factonio import trail

        db = Path(tmp) / "ledger.db"
        peers.enter_context(patch("factonio.ledger.store.ledger_path", return_value=db))
        trail.log_decision("seed")
        peers.enter_context(closing(sqlite3.connect(db))).execute("SELECT 1 FROM events").fetchall()
        self.assertTrue(Path(f"{db}-wal").is_file() and Path(f"{db}-shm").is_file())
        return db

    def test_explicit_append_survives_transient_shm_denial(self) -> None:
        from factonio import trail

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as peers:
            db = self._trail(tmp, peers)
            shm, access, denied = Path(f"{db}-shm"), os.access, []

            def at_access(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
                if path == shm and not denied:
                    denied.append(path)
                    return False
                return access(path, mode, *args, **kwargs)

            with patch("os.access", at_access):
                row = trail.log_decision("explicit", workstream="race")
            self.assertEqual(denied, [shm], "transient SHM denial not exercised")
            saved = trail.query_decisions(workstream="race")
            self.assertEqual([(r["id"], r["decision"]) for r in saved], [(row["id"], "explicit")])

    def test_persistent_denial_refuses_after_finite_looks_without_a_write(self) -> None:
        from factonio import trail
        from factonio.foundation.store_kanban import _ACCESS_LOOKS

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as peers:
            db = self._trail(tmp, peers)
            wal, access, looks = Path(f"{db}-wal"), os.access, []
            modes = {p: os.lstat(p).st_mode for p in (db, wal)}

            def at_access(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
                if path == wal:
                    looks.append(path)
                    return False
                return access(path, mode, *args, **kwargs)

            with patch("os.access", at_access), self.assertLogs("factonio", "WARNING") as logs:
                row = trail.record_transition("denied", workstream="race")
            self.assertIsNone(row)
            self.assertIn("ledger.db-wal is not readable and writable", "\n".join(logs.output))
            self.assertTrue(looks and len(looks) % _ACCESS_LOOKS == 0, looks)
            with patch("os.access", at_access), self.assertRaises(LedgerUnavailable) as raised:
                trail.log_decision("denied", workstream="race")
            self.assertIn("state_unknown", str(raised.exception))
            self.assertEqual(trail.query_decisions(workstream="race"), [])
            self.assertEqual({p: os.lstat(p).st_mode for p in (db, wal)}, modes)

    def test_unsafe_replacement_on_reinspection_refuses(self) -> None:
        from factonio import trail

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as peers:
            db = self._trail(tmp, peers)
            wal, access, lstat, seen = Path(f"{db}-wal"), os.access, os.lstat, []

            def at_access(path: Any, mode: int, *args: Any, **kwargs: Any) -> bool:
                if path == wal and not seen:
                    seen.append(path)
                    return False
                return access(path, mode, *args, **kwargs)

            def at_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
                st = lstat(path, *args, **kwargs)
                if path != wal or not seen:
                    return st
                # Reinspection finds a symlink where the WAL was.
                fields = list(st)
                fields[0] = stat.S_IFLNK | 0o777
                return os.stat_result(fields)

            with patch("os.access", at_access), patch("os.lstat", at_lstat), \
                    self.assertRaises(LedgerUnavailable) as raised:
                trail.log_decision("swapped", workstream="race")
            self.assertEqual(seen, [wal], "first WAL denial not exercised")
            self.assertIn("ledger.db-wal is a symlink, not a regular file", str(raised.exception))
            self.assertEqual(trail.query_decisions(workstream="race"), [])


if __name__ == "__main__":
    unittest.main()
