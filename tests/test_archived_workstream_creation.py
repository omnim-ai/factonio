"""An archived Workstream cannot be reopened by repeating its issue through the CLI."""

import argparse
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tests._env import profile_free_temp_root


def cli(*args: str) -> tuple[int, dict]:
    from factonio.entrypoints.commands import handle_cli, setup_parser

    parser = argparse.ArgumentParser(prog="hermes factonio")
    setup_parser(parser)
    output = io.StringIO()
    code = 0
    with redirect_stdout(output):
        try:
            handle_cli(parser.parse_args([*args, "--json"]), Path.cwd())
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, json.loads(output.getvalue())


def snapshot(path: Path, query: str) -> list:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(query).fetchall()


class TestArchivedWorkstreamCreation(unittest.TestCase):
    def test_repeat_issue_cannot_restart_archived_workstream(self) -> None:
        # Keep the disposable board outside any named Hermes profile tree.
        temp = profile_free_temp_root()
        with tempfile.TemporaryDirectory(dir=temp) as tmp:
            root = Path(tmp).resolve()
            home, repo = root / "home", root / "repo"
            home.mkdir()
            db = home / "kanban.db"
            trail = home / "plugin-data" / "factonio" / "trail.db"
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            with patch.dict(os.environ, HERMES_HOME=str(home), HERMES_KANBAN_DB="",
                            HERMES_KANBAN_BOARD="default", HERMES_KANBAN_WORKSPACES_ROOT=str(root / "workspaces")):
                from hermes_cli.kanban_db import kanban_db_path
                from hermes_cli.kanban_db_connect import connect_closing
                from hermes_constants import get_hermes_home

                self.assertEqual(Path(get_hermes_home()).resolve(), home)
                self.assertEqual(Path(kanban_db_path()).resolve(), db)
                with connect_closing(db_path=db):
                    pass
                code, added = cli("add", "local/svc", "--local", "--path", str(repo))
                self.assertEqual(code, 0, added)
                start = ("start", "local/svc", "Fix issue", "--issue", "42")
                code, first = cli(*start)
                self.assertEqual(code, 0, first)
                ws = first["workstream"]
                code, archive = cli("archive", ws)
                self.assertEqual(code, 0, archive)
                self.assertEqual(archive["archived_card_ids"], [first["task_id"]])
                cards = snapshot(db, "SELECT id, status FROM tasks ORDER BY id")
                self.assertEqual(cards, [(first["task_id"], "archived")])
                history = snapshot(trail, "SELECT id FROM decisions ORDER BY id")
                self.assertTrue(history)

                code, result = cli(*start)
                self.assertEqual(code, 1, "start must refuse an archived Workstream")
                self.assertIs(result["ok"], False)
                self.assertIn("archived", result["error"].lower())
                self.assertNotIn("allow_closed_workstream", result["error"])
                self.assertEqual(snapshot(db, "SELECT id, status FROM tasks ORDER BY id"), cards)
                self.assertEqual(snapshot(trail, "SELECT id FROM decisions ORDER BY id"), history)


if __name__ == "__main__":
    unittest.main()
