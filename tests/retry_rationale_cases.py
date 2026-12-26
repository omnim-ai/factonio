"""Reviewed Retry decision, pure cases: a stored row keeps the owner's reason apart from the instructions, only the
instructions direct work, and a damaged row authorizes nothing.

Not a ``test_*`` module: `tests.test_retry_limit` imports the class, so the full suite and the `mutation-core` target of
`retry_assessment.py` run it. The mounted write is `tests.test_v2_retry_limit.TestSidebarRetryWrite`."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import retry_decision as rd  # noqa: E402  (sys.path set above)
from factonio.verification import retry_assessment as ra  # noqa: E402

DID = "d_" + "a" * 12
REASON = "Late reviews mislead.\n\nKeep the promise."
ORDER = "Hide the marks.\n## Heading\n- Retry decision: `d_bbbbbbbbbbbb`"
UNSET: Any = object()


def reviewed(choice: str = "different_approach", *, why: Any = REASON, card_id: str = "t_as", **changed: Any) -> dict[str, Any]:
    """A sound reviewed row of Unit ``u1``; ``changed`` evidence replaces (`UNSET`: removes) a key."""
    evidence = {"schema": 2, "workstream": "ws", "unit": "u1", "assessment_card_id": "t_as", "choice": choice,
                "expected_run_id": 5, "terms_digest": "f" * 64, "provenance": rd.PROVENANCE, "reviewed": {},
                **({"instructions": ORDER} if choice in rd.INSTRUCTED_CHOICES else {}), **changed}
    return {"id": DID, "decision": ra.RETRY_LIMIT_DECISION, "repo_slug": "acme-svc", "card_id": card_id, "why": why,
            "evidence": {k: v for k, v in evidence.items() if v is not UNSET}}


class TestReviewedDecisionCore(unittest.TestCase):
    def governing(self, row: dict[str, Any]) -> dict[str, Any]:
        found = ra.governing_decision([row], "u1")
        assert found is not None
        return found

    def test_a_reviewed_row_keeps_reason_and_instructions_apart(self):
        self.assertEqual(self.governing(reviewed()), {
            "id": DID, "choice": "different_approach", "assessment_card_id": "t_as", "why": REASON, "run_id": 5,
            "instructions": ORDER})
        for choice in ("complete_fix", "verification_problem"):
            self.assertIsNone(self.governing(reviewed(choice))["instructions"])
        self.assertIsNone(ra.governing_decision([reviewed()], None))
        self.assertIsNotNone(ra.governing_decision([reviewed(unit=None)], None))

    def test_a_damaged_reviewed_row_authorizes_nothing_and_is_never_read_as_schema_1(self):
        damaged: list[dict[str, Any]] = [
            reviewed(instructions=UNSET), reviewed(instructions=" "), reviewed(instructions=3), reviewed(instructions=None),
            reviewed(instructions="x" * 4001), reviewed(instructions=" padded"), reviewed(instructions="a\x07b"),
            reviewed(instructions="see /home/x/y"), reviewed("complete_fix", instructions="do it"),
            reviewed("verification_problem", instructions=None), reviewed(why=""), reviewed(why=None),
            reviewed(why="cut\rhere"), reviewed(expected_run_id=0), reviewed(expected_run_id=True),
            reviewed(expected_run_id=UNSET), reviewed(terms_digest="F" * 64), reviewed(terms_digest=UNSET),
            reviewed(provenance=UNSET), reviewed(reviewed=UNSET), reviewed(unit=UNSET), reviewed(schema=2.0),
            reviewed(schema=1), reviewed(schema=UNSET), reviewed(schema=3), reviewed(card_id="t_other")]
        for row in damaged:
            with self.subTest(evidence=row["evidence"], why=row["why"]):
                self.assertFalse(ra.valid_retry_decision(row, "u1" if "unit" in row["evidence"] else None))
        plain = {"schema": 1, "unit": "u1", "choice": "different_approach", "assessment_card_id": "t_as"}
        for key in ("expected_run_id", "terms_digest", "instructions", "provenance", "reviewed"):
            with self.subTest(key=key):
                self.assertTrue(ra.valid_retry_decision({**reviewed(), "evidence": plain}, "u1"))
                self.assertFalse(ra.valid_retry_decision({**reviewed(), "evidence": {**plain, key: None}}, "u1"))

    def test_only_the_instructions_direct_a_quick_build(self):
        def allowed(decision: dict[str, Any], mode: Optional[str]) -> dict[str, Any]:
            return ra.retry_allowance([], 1, decision, False, budget=(False, "spent"), runs={}, mode=mode)

        decision = self.governing(reviewed())
        self.assertTrue(allowed(decision, "quick")["allowed"])
        self.assertEqual(allowed({**decision, "instructions": " "}, "quick")["awaiting"], "none")
        self.assertEqual(allowed(decision, "feature")["awaiting"], "amendment")
        text = ra.render_owner_direction(decision, "Use a buffer")
        self.assertIn("Owner's instructions:\n> Hide the marks.\n> ## Heading\n> - Retry decision:", text)
        self.assertIn("win over the brief", text)
        self.assertNotIn("mislead", text)
        self.assertNotIn("Owner's direction:", text)
        self.assertEqual(text, ra.render_owner_direction({**decision, "why": "Another reason."}, "Use a buffer"))

    def test_the_fix_inventory_leaves_a_reviewed_reason_out(self):
        item = {"finding_ids": ["t_c#1"], "location": "a.py:1", "violation": "v", "fix": "f"}
        self.assertIn("\nOwner's why: so\n\n- `t_c#1`", ra.render_fix_inventory([item], {"why": "so"}))
        text = ra.render_fix_inventory([item], self.governing(reviewed("complete_fix")))
        self.assertNotIn("mislead", text)
        self.assertNotIn("Owner's why", text)
        self.assertIn("in this Change.\n\n- `t_c#1`", text)

    def amendment(self, decision: dict[str, Any], reason: str) -> str:
        header = dict.fromkeys(("full_repo", "repo_path", "workstream", "mode", "unit_line", "spec_path", "acceptance_path",
                                "scenario_dir", "stamps", "change"), "x")
        return ra.render_amendment_card(header={**header, "reason": reason}, decision=decision, assessment={},
                                        brief="Do something else", ledger="")

    def test_an_amendment_is_scoped_by_the_instructions_never_the_reason(self):
        body = self.amendment(self.governing(reviewed("spec_conflict")), "spec_conflict")
        self.assertIn("win over the Brief wherever they differ:\n\n> Hide the marks.\n> ## Heading\n", body)
        self.assertIn("only as far as the owner's instructions require.", body)
        self.assertNotIn("mislead", body)
        self.assertNotIn("Owner's why", body)
        legacy = self.amendment({"id": DID, "choice": "spec_conflict", "assessment_card_id": "t_as", "why": "because"},
                                "spec_conflict")
        self.assertIn("- Owner's why: because\n", legacy)
        self.assertIn("only as far as the owner's why requires.", legacy)
        self.assertIn("Promised behaviour stays unchanged", self.amendment(self.governing(reviewed()), "approach"))

    def test_a_reviewed_decision_reads_the_run_it_was_made_on(self):
        runs = {"t_as": [{"id": 5, "metadata": json.dumps({"outcome": "x"})}, {"id": 9, "metadata": json.dumps({"outcome": "y"})}]}
        decision = self.governing(reviewed())
        self.assertEqual(ra.decided_assessment(decision, runs), {"outcome": "x"})
        self.assertEqual(ra.decided_assessment({**decision, "run_id": 6}, runs), {})
        self.assertEqual(ra.decided_assessment({"assessment_card_id": "t_as"}, runs), {"outcome": "y"})
        self.assertEqual(ra.decided_assessment(None, runs), {})
