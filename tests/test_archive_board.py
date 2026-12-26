"""Archive must refuse a different board even when it contains a matching tenant (#850)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_workstream_pause import _board, _register_repo, _rows, _status
from tests.test_workstream_pause_stores import _cli


class TestArchiveBoard(unittest.TestCase):
    def test_archive_cli_refuses_the_other_board_before_any_effect(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        from factonio.orchestrator import spawn_build_card
        from factonio.repos import close_archive

        with isolated_hermes_home(stores=True) as home:
            _, repo = _register_repo(home)
            started = _cli("start", repo["slug"], "Board request", "--mode", "quick")
            self.assertEqual(started["rc"], 0, started)
            ws = started["workstream"]
            one = spawn_build_card(repo["slug"], ws, "one", "body")["task_id"]
            create_board("other")
            other = Path(kb.kanban_db_path(board="other")).resolve()
            self.assertTrue(other.is_relative_to(home.resolve()))
            self.assertNotEqual(other, Path(kb.kanban_db_path()).resolve())
            with self.assertRaises(ValueError) as refused:
                spawn_build_card(repo["slug"], ws, "two", "body", board="other")
            self.assertEqual(getattr(refused.exception, "blocked_by", None), "other_board")
            with _board("other") as conn:
                two = kb.create_task(conn, title="[build] two", assignee="factonio", tenant=ws,
                                     skills=["factonio:build"])
                self.assertEqual(kb.get_task(conn, two).status, "ready")
            self.assertEqual(_status(one), "ready")
            self.assertFalse(_rows("archive_workstream", ws))

            # The CLI has no board argument: select the real second database, not a mock.
            with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(other)), \
                    mock.patch.object(close_archive, "sweep_archived_cards", wraps=close_archive.sweep_archived_cards) as sweep:
                self.assertEqual(Path(kb.kanban_db_path()).resolve(), other)
                result = _cli("archive", ws)

            with self.subTest(check="refusal"):
                self.assertEqual(result["rc"], 1, "Archive accepted the wrong board")
                self.assertEqual((result["ok"], result["refused"], result["archived"], result["already_archived"]),
                                 (False, True, False, False), result)
                self.assertEqual((result["archived_count"], result["archived_card_ids"]), (0, []))
                self.assertEqual(result.get("blocked_by"), "other_board", result)
                self.assertIn("board", result["error"].lower())
                self.assertNotIn("worktree_cleanup", result)
            with self.subTest(check="cards"), _board("other") as conn:
                self.assertEqual((_status(one), kb.get_task(conn, two).status), ("ready", "ready"))
                self.assertFalse(any(e.kind == "archived" for e in kb.list_events(conn, two)))
            with self.subTest(check="cleanup"):
                sweep.assert_not_called()
            with self.subTest(check="closure"):
                self.assertNotIn("archived", [r["result"] for r in _rows("archive_workstream", ws)])


if __name__ == "__main__":
    unittest.main()
