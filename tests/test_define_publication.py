"""The working views are disposable. Neither the handoff nor recovery trusts them."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests._promise_world import world
from tests._repo_fixtures import definition


class TestPublication(unittest.TestCase):
    def test_existing_views_are_repaired_after_a_failed_publication(self):
        from factonio import ledger
        from factonio.ledger.plans import governing_plan
        from factonio.orchestrator import plan_submission

        with world() as w:
            j = w.start(mode="feature")
            folder = j.folder()
            copies = [folder / name for name in ("spec.md", "acceptance.md")]
            for path in copies:
                path.write_text("An older view.")
            with mock.patch.object(plan_submission, "replace_public_documents", side_effect=OSError("busy")) as write:
                self.assertTrue(j.define()["ok"])
                write.assert_called()
            before = governing_plan(ledger.read(j.id)).submission
            self.assertIsNotNone(before)
            self.assertTrue(all(path.read_text() == "An older view." for path in copies))
            (folder / "definition.json").write_text("invalid")
            w.tick()
            self.assertEqual(governing_plan(ledger.read(j.id)).submission, before)
            for path in copies:
                self.assertIn("app.VALUE is 2.", path.read_text())

    def test_an_older_plan_is_never_published_over_a_newer_one(self):
        from factonio import ledger
        from factonio.orchestrator.plan_submission import repair_views

        with world() as w:
            j = w.start(mode="feature")
            self.assertTrue(j.define()["ok"])
            [older] = [e for e in ledger.read(j.id) if e.type == "plan.submitted"]
            j.replan(9, "app.VALUE is 9.")
            self.assertEqual(repair_views(j.id, older, None), ())
            for name in ("spec.md", "acceptance.md"):
                self.assertIn("app.VALUE is 9.", (j.folder() / name).read_text())

    def test_one_safe_read_and_the_mode_required_by_the_card(self):
        from factonio.orchestrator import define_guardrails as guard

        with world() as w:
            j = w.start(mode="bug")
            card = j.ready("define")
            folder = j.folder()
            (folder / "holdout").mkdir(exist_ok=True)
            (folder / "holdout" / "private-edge.md").write_text("Check a boundary.")
            draft = folder / "definition.json"
            for fields, reason in (({}, "regression"), ({"regression": "private-edge.md"}, "private"),
                                   ({"regression": "The command fails on base."}, None)):
                draft.write_text(json.dumps(definition(**fields)))
                with mock.patch.object(guard, "read_public_document", wraps=guard.read_public_document) as read:
                    result = w.work(card.id, metadata={"phase": "define"})
                read.assert_called_once_with(folder, "definition.json")
                if reason:
                    self.assertFalse(result.get("ok"), result)
                    self.assertIn(reason, result["error"])
                    self.assertNotIn("private-edge.md", result["error"])
                else:
                    self.assertTrue(result.get("ok"), result)
