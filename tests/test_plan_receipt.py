"""A failed status refresh cannot take back the owner's plan receipt."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from tests import test_plan_review as pr

from factonio import ledger
from factonio.orchestrator import plan_review


class TestPlanReceipt(unittest.TestCase):
    def test_approval_survives_a_failed_plan_read_during_refresh(self) -> None:
        with pr._owner() as fx:
            fx.defined()
            fx.policy("ask")
            read = plan_review.observe_plan
            observed: list[str] = []

            def changed(repo: Any, workstream: str, events: list[ledger.Event]) -> Any:
                plan = read(repo, workstream, events)
                if workstream == pr.WS:
                    committed = [row["id"] for row in fx.decisions()]
                    if committed:
                        observed.extend(committed)
                        raise OSError("plan could not be read")
                return plan

            with mock.patch.object(plan_review, "observe_plan", changed):
                answer = fx.choose("approve")
            ids = [row["id"] for row in fx.decisions()]
            self.assertEqual(len(ids), 1)
            self.assertEqual(set(observed), set(ids), "must have reached the post-commit read")
            self.assertEqual(fx.status()["state"], "approved")
            self.assertEqual(answer.get("decision_id"), ids[0], "committed approval lost its receipt")
            self.assertTrue(answer["ok"])
            self.assertIs(answer.get("recorded"), True)
            self.assertIs(answer.get("refreshed"), False)
            self.assertNotIn("state", answer)
            self.assertNotIn("version", answer)
            self.assertIn("plan status", answer.get("next_step", ""))


if __name__ == "__main__":
    unittest.main()
