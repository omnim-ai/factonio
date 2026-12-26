"""A matching tenant cannot close a Workstream on another board (#857)."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from tests.test_archive_board import _add, _boards, _record, _state
from tests.test_close_archive import FakeGh
from tests.test_workstream_pause import WS, _rows, _status
from tests.test_workstream_pause_stores import _cli


class TestClosureBoard(unittest.TestCase):
    def test_same_name_on_another_board_does_not_authorize_closure(self) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done
        from factonio.repos import close_archive

        for command, status in (("done", "done"), ("close-change", "ready")):
            with self.subTest(command=command), _boards() as b:
                self.assertNotEqual(b.default, b.other)
                for path in (b.default, b.other):
                    self.assertTrue(path.is_relative_to(b.home.resolve()))
                _record("start_workstream", b.default)
                owner, foreign = _add(None), _add("other", status=status)
                self.assertEqual(_status(owner), "ready")
                before = _state(b)
                gh = FakeGh({21: "OPEN"})
                with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(b.other)), \
                        mock.patch("factonio.repos._run_gh", gh), \
                        mock.patch.object(close_archive, "_close_cleanup", wraps=close_archive._close_cleanup) as cleanup:
                    self.assertEqual(_status(foreign), status)
                    self.assertEqual(_cli("archive", WS).get("blocked_by"), "other_board")
                    if command == "done":
                        result = mark_workstream_done(WS)
                    else:
                        result = _cli("close-change", "acme/svc", "21", "--workstream", WS, "--archive-workstream")
                after = _state(b)
                rows = [(r["decision"], r["result"], r["evidence"]) for name in
                        ("close_workstream", "close_change", "archive_workstream") for r in _rows(name)
                        if r["result"] in ("done", "abandoned", "superseded", "archived")]
                with self.subTest(check="authority"):
                    self.assertEqual((result["ok"], result.get("blocked_by")), (False, "other_board"), result)
                    self.assertTrue(result["refused"])
                    if command == "close-change":
                        self.assertEqual((result["rc"], result["closed"], result["archived_card_ids"]), (1, False, []))
                    else:
                        self.assertEqual((result["done"], result["already_done"]), (False, False))
                with self.subTest(check="closure evidence"):
                    self.assertEqual(rows, [])
                with self.subTest(check="boards and events"):
                    self.assertEqual(_status(owner), "ready")
                    for key in before.keys() - {"trail"}:
                        self.assertEqual(after[key], before[key])
                with self.subTest(check="forge"):
                    self.assertEqual((gh.states, gh.mutations(), gh.deletes()), ({21: "OPEN"}, [], []))
                with self.subTest(check="cleanup"):
                    cleanup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
