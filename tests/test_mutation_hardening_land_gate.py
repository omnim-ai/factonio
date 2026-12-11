"""Zero-I/O mutation-hardening tests for the pure-core `verification.land_gate`: the fail-closed land / publish
authorization tables (`land_authorization`, `publish_authorization`), the live Merge Gate refusals (`merge_refusal`,
`gate_refusal`, `base_refusal`) and the `VerifyOutcome` record.

Listed for `src/factonio/verification/land_gate.py` in `.factonio/mutation_manifest.json`: the `mutation-core` hook
reruns this module once per injected mutant, so it stays pure in-memory (stdlib `unittest` + `factonio` pure modules
only). End-to-end land / publish behavior lives in the `repos` suites; the Quint model in `test_formal_verification`.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from factonio.verification import land_gate as lg  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
GREEN: dict[str, Any] = {
    "ci_status": "green", "conflict": False, "head_status": "exact", "verify_state": "pass", "rigor": "standard",
    "panel_consensus": "none", "merge_policy": "auto", "approval": "none",
}
PUBLISHABLE: dict[str, Any] = {"head_status": "exact", "local_verified": True, "publish_policy": "auto",
                               "approval": "none"}


def land(**overrides: Any) -> lg.GateDecision:
    return lg.land_authorization(**{**GREEN, **overrides})


def publish(**overrides: Any) -> lg.GateDecision:
    return lg.publish_authorization(**{**PUBLISHABLE, **overrides})


class TestLandAuthorization(unittest.TestCase):
    def test_all_green_auto_lands(self):
        self.assertEqual(land(), lg.GateDecision(True, "ok", "every land-gate rule passes"))
        self.assertEqual(land(verify_state="countersigned"), lg.GateDecision(True, "ok", "every land-gate rule passes"))

    def test_merge_gate_must_be_green(self):
        for ci in ("pending", "failing", "error"):
            self.assertEqual(land(ci_status=ci), lg.GateDecision(False, "merge_gate",
                                                                  f"the Merge Gate is {ci}, not green"))
        for bad in ("GREEN", "", None, 1, ["green"]):
            self.assertEqual(land(ci_status=bad), lg.GateDecision(False, "merge_gate",
                                                                   "the Merge Gate is unknown, not green"), bad)

    def test_conflict_must_be_exactly_false(self):
        refusal = lg.GateDecision(False, "conflict", "the Change conflicts with (or must be rebased onto) its base")
        for bad in (True, None, 0, "", "false"):
            self.assertEqual(land(conflict=bad), refusal, bad)

    def test_head_must_be_exact(self):
        refusal = lg.GateDecision(False, "head_mismatch", "the live head differs from the verified head")
        for bad in ("stale", "EXACT", None):
            self.assertEqual(land(head_status=bad), refusal, bad)

    def test_non_pass_verdicts_refuse(self):
        for state in ("missing", "pending", "reject", "inconclusive", "stale_head"):
            self.assertEqual(land(verify_state=state),
                             lg.GateDecision(False, "verify_state", f"the Verify verdict is {state}"))
        self.assertEqual(land(verify_state="PASS"), lg.GateDecision(False, "verify_state",
                                                                     "the Verify verdict is unknown"))

    def test_any_non_standard_rigor_needs_panel_pass(self):
        for rigor in ("high", "bogus", None):
            for consensus in ("reject", "inconclusive", "pending", "none"):
                self.assertEqual(land(rigor=rigor, panel_consensus=consensus), lg.GateDecision(
                    False, "panel_consensus",
                    f"a high-rigor Change needs pass Verification Panel consensus; it is {consensus}"))
            self.assertTrue(land(rigor=rigor, panel_consensus="pass").allowed)
        self.assertEqual(land(rigor="high", panel_consensus="PASS").reason,
                         "a high-rigor Change needs pass Verification Panel consensus; it is unknown")
        self.assertTrue(land(rigor="standard", panel_consensus="reject").allowed)

    def test_merge_policy_ask_or_unknown_needs_an_exact_head_approval(self):
        for policy, label in (("ask", "ask"), ("bogus", "unknown"), (None, "unknown")):
            self.assertEqual(land(merge_policy=policy), lg.GateDecision(
                False, "merge_policy",
                f"{label} policy requires an explicit human approval to land at the exact head"))
            self.assertEqual(land(merge_policy=policy, approval="stale_head"), lg.GateDecision(
                False, "merge_policy", "the human approval to land names another head; approve the exact head again"))
            self.assertEqual(land(merge_policy=policy, approval="EXACT_HEAD").check, "merge_policy")
            self.assertEqual(land(merge_policy=policy, approval="exact_head").check, "ok")
        self.assertTrue(land(merge_policy="auto", approval="stale_head").allowed)

    def test_rules_refuse_in_order(self):
        worst = {"ci_status": "failing", "conflict": True, "head_status": "stale", "verify_state": "reject",
                 "rigor": "high", "panel_consensus": "reject", "merge_policy": "ask", "approval": "none"}
        seen = []
        for key in ("ci_status", "conflict", "head_status", "verify_state", "panel_consensus", "approval"):
            decision = lg.land_authorization(**worst)
            seen.append(decision.check)
            worst[key] = {"ci_status": "green", "conflict": False, "head_status": "exact", "verify_state": "pass",
                          "panel_consensus": "pass", "approval": "exact_head"}[key]
        seen.append(lg.land_authorization(**worst).check)
        self.assertEqual(tuple(seen), lg.LAND_CHECKS)


class TestPublishAuthorization(unittest.TestCase):
    def test_verified_exact_head_auto_publishes(self):
        self.assertEqual(publish(), lg.GateDecision(True, "ok", "every publish-gate rule passes"))

    def test_head_drift_then_local_verification(self):
        self.assertEqual(publish(head_status="stale", local_verified=False), lg.GateDecision(
            False, "head_drift", "the local branch moved off the verified head"))
        for bad in (False, None, 1, "true"):
            self.assertEqual(publish(local_verified=bad), lg.GateDecision(
                False, "local_verification", "the exact head is not locally verified"), bad)

    def test_publish_policy_ask_or_unknown_needs_an_exact_head_approval(self):
        for policy, label in (("ask", "ask"), ("never", "unknown")):
            self.assertEqual(publish(publish_policy=policy), lg.GateDecision(
                False, "publish_policy",
                f"{label} policy requires an explicit human approval to publish at the exact head"))
            self.assertEqual(publish(publish_policy=policy, approval="stale_head").reason,
                             "the human approval to publish names another head; approve the exact head again")
            self.assertTrue(publish(publish_policy=policy, approval="exact_head").allowed)
        self.assertEqual(lg.PUBLISH_CHECKS, ("head_drift", "local_verification", "publish_policy", "ok"))


class TestMergeRefusal(unittest.TestCase):
    REFUSED = {"ok": False, "merged": False, "queued": False, "refused": True}

    def refusal(self, gate: dict[str, Any], *, expected: Any = SHA, continuity: bool = False,
                stacked: bool = False) -> Any:
        return lg.merge_refusal(gate, 7, expected_head_sha=expected, allow_patch_continuity=continuity,
                                allow_stacked_merge=stacked)

    def test_ready_exact_head_passes(self):
        gate = {"head_sha": SHA, "ready_to_merge": True, "is_stacked": False}
        self.assertIsNone(self.refusal(gate))
        self.assertIsNone(self.refusal(gate, expected=None))
        self.assertIsNone(self.refusal({**gate, "is_stacked": True}, stacked=True))

    def test_stacked_pr_refuses_first(self):
        gate = {"head_sha": OTHER, "ready_to_merge": False, "is_stacked": True, "base_branch": "feat/a",
                "default_branch": "main"}
        self.assertEqual(self.refusal(gate), {**self.REFUSED, "error": (
            "PR #7 is stacked on 'feat/a' (default branch 'main'); merge the stack bottom-up and restack, or pass "
            "allow_stacked_merge=True to merge into the parent branch deliberately"), "gate": gate})

    def test_head_mismatch_needs_proven_patch_continuity(self):
        gate = {"head_sha": OTHER, "ready_to_merge": True}
        error = f"HEAD mismatch: expected {SHA}, live PR is at {OTHER}"
        self.assertEqual(self.refusal(gate), {**self.REFUSED, "error": error, "gate": gate, "patch_continuity": None})
        unproven = {**gate, "patch_continuity": {"continuous": False, "reason": "patch-id mismatch"}}
        self.assertEqual(self.refusal(unproven)["error"], error)
        self.assertEqual(self.refusal(unproven, continuity=True)["error"],
                         f"{error} (patch continuity not proven: patch-id mismatch)")
        errored = {**gate, "patch_continuity": {"continuous": False, "error": "git failed"}}
        self.assertEqual(self.refusal(errored, continuity=True)["patch_continuity"], errored["patch_continuity"])
        self.assertTrue(self.refusal(errored, continuity=True)["error"].endswith("(patch continuity not proven: "
                                                                                 "git failed)"))
        self.assertEqual(self.refusal({**gate, "patch_continuity": "yes"}, continuity=True)["error"], error)
        proven = {**gate, "patch_continuity": {"continuous": True}}
        self.assertIsNone(self.refusal(proven, continuity=True))
        self.assertEqual(self.refusal(proven)["error"], error)

    def test_unready_gate_lists_its_blockers(self):
        gate = {"head_sha": SHA, "ready_to_merge": False, "blockers": ["checks pending", "conflicts"]}
        self.assertEqual(self.refusal(gate), {**self.REFUSED, "error": "PR failed merge gate: checks pending; conflicts",
                                              "gate": gate})
        self.assertEqual(self.refusal({"head_sha": SHA})["error"], "PR failed merge gate: ")


class TestForgeGateRefusals(unittest.TestCase):
    def test_base_refusal(self):
        self.assertIsNone(lg.base_refusal({"base_branch": "dev"}, None))
        self.assertIsNone(lg.base_refusal({"base_branch": "main"}, "main"))
        self.assertEqual(lg.base_refusal({"base_branch": "dev"}, "main"),
                         "Destination mismatch: landing was approved onto 'main', but the change now lands onto "
                         "'dev'; request a new approval")

    def test_gate_refusal_in_order(self):
        ready = {"ok": True, "head_sha": SHA, "ready_to_merge": True, "is_stacked": False, "change_id": "feat/x"}
        self.assertIsNone(lg.gate_refusal(ready, SHA, False))
        self.assertEqual(lg.gate_refusal({**ready, "ok": False, "error": "boom"}, SHA, False), "boom")
        self.assertEqual(lg.gate_refusal({**ready, "ok": False}, SHA, False), "Merge Gate inspection failed")
        self.assertEqual(lg.gate_refusal(ready, OTHER, False), f"HEAD mismatch: expected {OTHER}, live change is at {SHA}")
        stacked = {**ready, "is_stacked": True, "base_branch": "feat/a", "default_branch": "main"}
        self.assertEqual(lg.gate_refusal(stacked, SHA, False),
                         "Change feat/x is stacked on 'feat/a' (default branch 'main'); land the stack bottom-up, or "
                         "pass allow_stacked_merge=True")
        self.assertIsNone(lg.gate_refusal(stacked, SHA, True))
        self.assertEqual(lg.gate_refusal({**ready, "ready_to_merge": False, "blockers": ["a", "b"]}, SHA, False),
                         "Change failed the Merge Gate: a; b")
        self.assertEqual(lg.gate_refusal({**ready, "ready_to_merge": False}, SHA, False),
                         "Change failed the Merge Gate: ")


class TestVerifyOutcome(unittest.TestCase):
    def test_countersignable_needs_a_refusal_and_a_failing_set(self):
        self.assertFalse(lg.VerifyOutcome(None).countersignable)
        self.assertFalse(lg.VerifyOutcome(None, verdicts={"t1": "reject"}).countersignable)
        self.assertFalse(lg.VerifyOutcome("no").countersignable)
        self.assertTrue(lg.VerifyOutcome("no", verdicts={"t1": "reject"}).countersignable)
        self.assertTrue(lg.VerifyOutcome("no", panel_id="p1").countersignable)
        self.assertEqual(lg.VerifyOutcome("no", verdicts={"t2": "reject", "t1": "inconclusive"}).failing_card_ids,
                         ["t1", "t2"])

    def test_records_are_frozen(self):
        for record, attr in ((lg.VerifyOutcome("no"), "refusal"), (lg.GateDecision(True, "ok", ""), "allowed")):
            with self.assertRaises(AttributeError):
                setattr(record, attr, None)

    def test_held_refusal(self):
        self.assertEqual(lg.held_refusal(lg.VerifyOutcome("refused")), "refused")
        self.assertEqual(lg.held_refusal(lg.VerifyOutcome("refused", hold="held")), "refused; held")
        self.assertIsNone(lg.held_refusal(lg.VerifyOutcome(None)))


if __name__ == "__main__":
    unittest.main()
