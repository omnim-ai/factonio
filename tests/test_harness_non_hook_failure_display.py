"""Regression test for failing Harness display when all hooks pass (N/N) but a non-hook sub-check fails.

Exercises the public GET /cards HTTP API (``mechanical_verifications``) on a failing receipt where all 19 hooks
pass (``hooks_ok: true``) while ``read_only_probes_ok: false``, plus a historical schema-v1 receipt carrying script counts.
The Desktop half (``resolveUnitMechanicalVerify``, ``checkValues``, ``checkCheckGroupRows``) lives in
``src/desktop/test/mechanical-verify-dashboard.test.tsx``.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests.test_watchdog_metrics_api import _client, _load_plugin_api

BASE = "/api/plugins/factonio"
SHA = "a" * 40


def _build_non_hook_fail_receipt() -> dict[str, Any]:
    from factonio import formal_verification as fv

    hooks = [{"name": f"hook-{i}", "kind": "static_check", "optional": False} for i in range(19)]
    hook_results = [{"name": f"hook-{i}", "kind": "static_check", "ok": True} for i in range(19)]
    ci_gate = fv.evaluate_ci_pre_gate(policy="auto", rigor="standard", target_mode="pr")
    return fv.build_mechanical_verify_evidence(
        target_mode="pr",
        repo="acme/sample",
        head_sha=SHA,
        pr_number=42,
        base_branch="main",
        base_ref="origin/main",
        harness_present=True,
        mechanical_checks={
            "status": "fail",
            "ran": True,
            "ok": False,
            "harness_valid": True,
            "doctor_ok": True,
            "hooks_ok": True,
            "read_only_probes_ok": False,
            "formal_specs_in_sync": True,
            "scripts_ok": True,
            "repo_clean": True,
            "scripts_run": 2,
            "scripts_passed": 2,
        },
        formal_spec={"status": "pass", "in_sync": True, "checked": True, "hook_count": 1, "stale_count": 0, "errors": []},
        ci_gate=ci_gate,
        gate_loosening={"checked": True, "loosened": False, "findings": []},
        required_hooks=hooks,
        hook_results=hook_results,
        scenarios=[],
        changed_files=["app.py"],
        pure_core_globs=[],
        has_ui=False,
    )


class TestHarnessNonHookFailureDisplay(unittest.TestCase):
    def test_backend_cards_exposes_allowlisted_mechanical_checks_failures_and_script_counts(self):
        from factonio import trail

        with isolated_hermes_home():
            receipt = _build_non_hook_fail_receipt()
            # Post-#129 receipts no longer carry script counts; historical schema-v1 receipts still do.
            historical = {
                **receipt,
                "pr_number": 43,
                "mechanical_checks": {
                    "status": "fail",
                    "ran": True,
                    "ok": False,
                    "harness_valid": True,
                    "doctor_ok": True,
                    "hooks_ok": True,
                    "read_only_probes_ok": True,
                    "formal_specs_in_sync": True,
                    "scripts_ok": False,
                    "repo_clean": False,
                    "scripts_run": 2,
                    "scripts_passed": 1,
                },
            }
            for evidence in (receipt, historical):
                trail.log_decision(
                    "mechanical_verify",
                    workstream="t1",
                    repo_slug="acme-sample",
                    phase="verify",
                    why="Mechanical Verification on exact head",
                    evidence=evidence,
                    result=evidence["status"],
                )
            client = _client(_load_plugin_api("factonio_test_repro_non_hook_fail"))
            body = client.get(f"{BASE}/cards?workstream=t1").json()
            gates = {g["pr_number"]: g for g in body["workstreams"]["t1"]["mechanical_verifications"]}
            self.assertEqual(sorted(gates), [42, 43])
            gate = gates[42]

            self.assertEqual(gate["status"], "fail")
            self.assertEqual(gate["mechanical_checks"], "fail")
            self.assertEqual(gate["counts"]["harness_passed"], 19)
            self.assertEqual(gate["counts"]["harness_total"], 19)
            self.assertNotIn("scripts_passed", gate["counts"])
            self.assertNotIn("scripts_run", gate["counts"])
            self.assertEqual(gate.get("mechanical_checks_failed"), ["read_only_probes"])

            old = gates[43]
            self.assertEqual(old["status"], "fail")
            self.assertEqual(old["counts"]["harness_passed"], 19)
            self.assertEqual(old["counts"]["harness_total"], 19)
            self.assertEqual(old["counts"].get("scripts_passed"), 1)
            self.assertEqual(old["counts"].get("scripts_run"), 2)
            self.assertEqual(old.get("mechanical_checks_failed"), ["scripts", "repo_clean"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
