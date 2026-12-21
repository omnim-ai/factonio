"""A worker pause check must leave an already mapped SQLite WAL transaction intact."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from tests._env import isolated_hermes_home

# A fresh interpreter, not a fork sharing SQLite state. Probe conflicting POSIX
# locks before opening SQLite: never let the peer rebuild an unprotected mapping.
_PEER = r"""
import errno, fcntl, sqlite3, sys

path = sys.argv[1]
missing = []
with open(path + '-shm', 'r+b') as shm, open(path, 'r+b') as db:
    for file, label, mode, start, length in (
        (shm, 'DMS', fcntl.LOCK_EX, 128, 1),
        (shm, 'writer', fcntl.LOCK_SH, 120, 1),
        (shm, 'reader', fcntl.LOCK_EX, 123, 5),
        (db, 'database', fcntl.LOCK_EX, 0x40000002, 510),
    ):
        try:
            fcntl.lockf(file, mode | fcntl.LOCK_NB, length, start)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
        else:
            missing.append(label)
if missing:
    sys.exit('missing SQLite locks: ' + ', '.join(missing))

conn = sqlite3.connect(path, timeout=0)
try:
    if conn.execute('SELECT value FROM wal_marker').fetchall() != [('before',)]:
        sys.exit('peer did not read the previous commit')
    try:
        conn.execute('BEGIN IMMEDIATE')
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
    else:
        sys.exit('peer acquired a second writer')
finally:
    conn.close()
"""


class TestStoreHealthWal(unittest.TestCase):
    def _peer(self, path: Path, initial: os.stat_result) -> None:
        shm = Path(f"{path}-shm")
        current = shm.stat()
        self.assertTrue(os.path.samestat(initial, current))
        self.assertEqual(current.st_size, initial.st_size)
        result = subprocess.run([sys.executable, "-B", "-c", _PEER, str(path)],
                                capture_output=True, text=True, timeout=15)
        if result.returncode:
            self.fail(f"{path.name}: {result.stderr.strip()} (peer exit {result.returncode})")
        current = shm.stat()
        self.assertTrue(os.path.samestat(initial, current))
        self.assertEqual(current.st_size, initial.st_size)

    def test_worker_pause_check_preserves_wal_transaction(self) -> None:
        import factonio
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home(stores=True) as home:
            ctx = Mock()
            with patch.object(factonio, "set_plugin_host"), patch.object(factonio, "set_plugin_llm"):
                factonio.register(ctx)
            guard = next(c.args[1] for c in ctx.register_hook.call_args_list if c.args[0] == "pre_tool_call")
            # A real Card without Trail history distinguishes a successful Trail
            # snapshot from a board refusal or a guard that never ran.
            with connect_closing() as board:
                card = kanban_db.create_task(board, title="[build] WAL", tenant="acme-wal", assignee="factonio")
            worker = {"HERMES_KANBAN_TASK": card, "HERMES_TENANT": "acme-wal", "HERMES_KANBAN_BUSY_TIMEOUT_MS": "50"}
            for path, reason in ((home / "kanban.db", "kanban.db is unreadable (database is locked)"),
                                 (home / "plugin-data/factonio/trail.db", "has Cards but no Decision Trail entries")):
                with self.subTest(store=path.name), closing(sqlite3.connect(path)) as writer:
                    self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                    writer.execute("CREATE TABLE wal_marker(value TEXT)")
                    writer.execute("INSERT INTO wal_marker VALUES ('before')")
                    writer.commit()
                    writer.execute("BEGIN IMMEDIATE")
                    writer.execute("UPDATE wal_marker SET value = 'after'")
                    initial = Path(f"{path}-shm").stat()
                    self.assertGreater(initial.st_size, 128)
                    self._peer(path, initial)
                    with patch.dict(os.environ, worker):
                        result = guard(tool_name="terminal", args={"command": "git push origin HEAD"})
                    self.assertEqual(result["action"], "block")
                    self.assertIn("state_unknown", result["message"])
                    self.assertIn(reason, result["message"])
                    self._peer(path, initial)
                    self.assertTrue(writer.in_transaction)
                    writer.commit()
                    with closing(sqlite3.connect(path)) as reader:
                        self.assertEqual(reader.execute("SELECT value FROM wal_marker").fetchall(), [("after",)])


if __name__ == "__main__":
    unittest.main()
