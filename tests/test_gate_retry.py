"""A passed Unit with one advisory still owes repair of CI at its live head."""

import unittest
from unittest import mock

from tests._repo_fixtures import Gh, _check, _pr_node
from tests.test_findings_ledger import REPO, WS, _bodies
from tests.test_non_code_findings import CODE, HEAD, FindingRetryCase
from tests.test_orchestrator_unit_guards import _call_tool


class TestGateRetry(FindingRetryCase):
    def test_failed_check_after_pass_admits_one_free_build(self):
        with self.factory(max_retries=1):
            lanes = self.verify(self.build())
            self.reviewed(lanes, code=[{**CODE, "severity": "non-blocking"}])
            node = _pr_node(7, head_sha=HEAD, url=f"https://github.com/{REPO}/pull/7",
                            isCrossRepository=False, headRepository={"nameWithOwner": REPO},
                            contexts=[_check("unit-linux", "FAILURE")], rollup_state="FAILURE",
                            mergeStateStatus="BLOCKED")
            forge = Gh({7: node})
            with mock.patch("factonio.repos._run_gh", forge):
                gate = _call_tool(self.tools, "factonio_change_gate", repo=REPO, workstream=WS, change_id=7)
                self.assertTrue(gate["ok"], gate)
                self.assertEqual((gate["state"], gate["head_sha"], gate["blocker_category"]),
                                 ("OPEN", HEAD, "ci_failed"))
                self.assertTrue(gate["checks"]["failed"])
                before = forge.graphql_calls()
                request = dict(repo=REPO, workstream=WS, unit="u1", title="Repair", body="Continue this Unit")
                result = _call_tool(self.tools, "factonio_spawn_build", **request)
                self.assertTrue(result["ok"], result.get("error"))
                self.assertGreater(forge.graphql_calls(), before)
                self.assertIn("unit-linux", _bodies()[result["task_id"]])
                status = _call_tool(self.tools, "factonio_status", workstream=WS)
                unit = status["workstreams"][WS]["units"]["u1"]
                self.assertEqual((unit["card_count"], unit["retries"], unit["retries_remaining"]), (2, 0, 1))

                # The earlier pass cannot pay for another Build on the unverified replacement.
                self.delivered(result, head="b" * 40)
                again = _call_tool(self.tools, "factonio_spawn_build", **request)
                self.assertTrue(again["ok"], again)
                self.assertNotEqual(result["task_id"], again["task_id"])
                status = _call_tool(self.tools, "factonio_status", workstream=WS)
                unit = status["workstreams"][WS]["units"]["u1"]
                self.assertEqual((unit["card_count"], unit["retries"], unit["retries_remaining"]), (3, 1, 0))
                stopped = _call_tool(self.tools, "factonio_spawn_build", **request)
                self.assertFalse(stopped["ok"], stopped)
                self.assertEqual(stopped["retry_limit"]["retries_used"], 1)


if __name__ == "__main__":
    unittest.main()
