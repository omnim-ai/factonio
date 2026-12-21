"""A WAL can disappear at access time and be back before the writer reinspects it."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any
from unittest.mock import patch


class TestTrailSidecarRace(unittest.TestCase):
    def test_transition_survives_wal_recreation(self) -> None:
        from factonio import trail

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "trail.db"
            wal = Path(f"{db}-wal")
            trail.log_decision("seed", db_path=db)
            access = os.access
            observations: list[bool] = []
            with ExitStack() as peers:
                def reader() -> sqlite3.Connection:
                    conn = peers.enter_context(closing(sqlite3.connect(db)))
                    conn.execute("SELECT 1 FROM decisions").fetchall()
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
                    row = trail.record_transition("cold", workstream="race", db_path=db)

            self.assertEqual(observations, [False, True], "WAL recreation window not exercised")
            self.assertIsNotNone(row, "record_transition dropped the decision after WAL recreation")
            assert row is not None
            saved = trail.query_decisions(workstream="race", db_path=db)
            self.assertEqual([(r["id"], r["decision"]) for r in saved], [(row["id"], "cold")])


if __name__ == "__main__":
    unittest.main()
