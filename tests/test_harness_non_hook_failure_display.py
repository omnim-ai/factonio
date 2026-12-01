"""Regression test for failing Harness display when all hooks pass (N/N) but a non-hook sub-check fails.

Exercises the public GET /cards HTTP API (``deterministic_gates``) and the Desktop plugin ESM
entrypoint (``resolveUnitPhase3a``, ``checkValues``, ``checkPillarRows``) on:
1. A failing receipt where all 19 hooks pass (``hooks_ok: true``) while ``cqs_ok: false``.
2. An older-backend summary omitting sub-check causes while ``harness_passed == harness_total == 19``.
3. A raw ``/trail`` receipt fallback where ``local_layer_a`` is the full object with ``doctor_ok: false``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS, SMOKE_SCRIPT
from tests.test_watchdog_metrics_api import _client, _load_plugin_api

_CUT = "const mod = await import(process.env.FC_PLUGIN_URL)"
PRELUDE = SMOKE_SCRIPT[: SMOKE_SCRIPT.index(_CUT)] + _CUT + "\n"

BASE = "/api/plugins/factonio"
SHA = "a" * 40


def _build_non_hook_fail_receipt() -> dict[str, Any]:
    from factonio import formal_verification as fv

    hooks = [{"name": f"hook-{i}", "kind": "static_check", "optional": False} for i in range(19)]
    hook_results = [{"name": f"hook-{i}", "kind": "static_check", "ok": True} for i in range(19)]
    ci_gate = fv.evaluate_ci_pre_gate(policy="auto", rigor="standard", target_mode="pr")
    return fv.build_deterministic_verify_evidence(
        target_mode="pr",
        repo="acme/sample",
        head_sha=SHA,
        pr_number=42,
        base_branch="main",
        base_ref="origin/main",
        harness_present=True,
        local_layer_a={
            "status": "fail",
            "ran": True,
            "ok": False,
            "harness_valid": True,
            "doctor_ok": True,
            "hooks_ok": True,
            "cqs_ok": False,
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


def _eval_desktop(gate_summary: dict[str, Any]) -> dict[str, Any]:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    script = f"""
const P = mod
const unit = {{ kind: 'pr', number: 42, repo: 'acme/sample', cards: [] }}
const gateSummary = {json.dumps(gate_summary)}
const legacySummary = {{ ...gateSummary }}
delete legacySummary.local_layer_a_failed

const rawTrailRow = {{
  id: 'd_raw000000001',
  decision: 'deterministic_verify',
  ts: '2027-03-01T00:00:00Z',
  repo_slug: 'acme-sample',
  evidence: {{
    target_mode: 'pr',
    pr_number: 42,
    head_sha: {'a' * 40!r},
    status: 'fail',
    harness_present: true,
    local_layer_a: {{
      status: 'fail',
      ran: true,
      ok: false,
      harness_valid: true,
      doctor_ok: false,
      hooks_ok: true,
      cqs_ok: true,
      formal_specs_in_sync: true,
      scripts_ok: true,
      repo_clean: true,
      scripts_run: 0,
      scripts_passed: 0,
    }},
    formal_spec: {{ status: 'pass', in_sync: true, hook_count: 1, stale_count: 0 }},
    ci_gate: {{ policy: 'auto', status: 'skipped' }},
    gate_loosening: {{ checked: true, loosened: false, findings: [] }},
    hook_results: Array.from({{ length: 19 }}, (_, i) => ({{ name: `h${{i}}`, ok: true }})),
  }},
}}

const inspect = (checks) => ({{
  checks,
  values: checks ? P.checkValues(checks) : null,
  rows: checks ? P.checkPillarRows(checks) : null,
}})

console.log(JSON.stringify({{
  fromCards: inspect(P.resolveUnitPhase3a(unit, [gateSummary])),
  fromLegacy: inspect(P.resolveUnitPhase3a(unit, [legacySummary])),
  fromTrail: inspect(P.resolveUnitPhase3a(unit, null, [rawTrailRow])),
}}))
"""
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run(
            [node, "--input-type=module"],
            input=PRELUDE + "const plugin = mod.default\n{\n" + script + "\n}\n",
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
        )
    if proc.returncode != 0:
        raise AssertionError(f"node script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestHarnessNonHookFailureDisplay(unittest.TestCase):
    def test_backend_cards_exposes_allowlisted_layer_a_failures_and_script_counts(self):
        from factonio import trail

        with isolated_hermes_home():
            receipt = _build_non_hook_fail_receipt()
            # Post-#129 receipts no longer carry script counts; historical schema-v1 receipts still do.
            historical = {
                **receipt,
                "pr_number": 43,
                "local_layer_a": {
                    "status": "fail",
                    "ran": True,
                    "ok": False,
                    "harness_valid": True,
                    "doctor_ok": True,
                    "hooks_ok": True,
                    "cqs_ok": True,
                    "formal_specs_in_sync": True,
                    "scripts_ok": False,
                    "repo_clean": False,
                    "scripts_run": 2,
                    "scripts_passed": 1,
                },
            }
            for evidence in (receipt, historical):
                trail.log_decision(
                    "deterministic_verify",
                    tenant="t1",
                    repo_slug="acme-sample",
                    phase="verify",
                    why="Automated checks on exact head",
                    evidence=evidence,
                    result=evidence["status"],
                )
            client = _client(_load_plugin_api("factonio_test_repro_non_hook_fail"))
            body = client.get(f"{BASE}/cards?tenant=t1").json()
            gates = {g["pr_number"]: g for g in body["workstreams"]["t1"]["deterministic_gates"]}
            self.assertEqual(sorted(gates), [42, 43])
            gate = gates[42]

            self.assertEqual(gate["status"], "fail")
            self.assertEqual(gate["local_layer_a"], "fail")
            self.assertEqual(gate["counts"]["harness_passed"], 19)
            self.assertEqual(gate["counts"]["harness_total"], 19)
            self.assertNotIn("scripts_passed", gate["counts"])
            self.assertNotIn("scripts_run", gate["counts"])
            self.assertEqual(gate.get("local_layer_a_failed"), ["cqs"])

            old = gates[43]
            self.assertEqual(old["status"], "fail")
            self.assertEqual(old["counts"]["harness_passed"], 19)
            self.assertEqual(old["counts"]["harness_total"], 19)
            self.assertEqual(old["counts"].get("scripts_passed"), 1)
            self.assertEqual(old["counts"].get("scripts_run"), 2)
            self.assertEqual(old.get("local_layer_a_failed"), ["scripts", "repo_clean"])

    def test_desktop_never_shows_contradictory_n_of_n_display(self):
        gate_summary = {
            "decision_id": "d_aaaaaaaaaaaa",
            "ts": "2027-03-01T00:00:00Z",
            "repo": "acme/sample",
            "repo_slug": "acme-sample",
            "target_mode": "pr",
            "pr_number": 42,
            "branch": None,
            "base_branch": "main",
            "head_sha": SHA,
            "status": "fail",
            "ok": False,
            "harness_present": True,
            "local_layer_a": "fail",
            "local_layer_a_failed": ["cqs"],
            "formal_spec": "pass",
            "ci_gate": {"policy": "auto", "required": False, "status": "skipped"},
            "gate_loosening": False,
            "formal_in_sync": True,
            "counts": {
                "harness_passed": 19,
                "harness_total": 19,
                "formal_hooks": 1,
                "formal_stale": 0,
                "ci_passed": 0,
                "ci_failed": 0,
                "ci_pending": 0,
                "gate_loosening_findings": 0,
                "scripts_passed": 2,
                "scripts_run": 2,
            },
            "blackbox_mode": None,
        }
        rendered = _eval_desktop(gate_summary)
        for label, view in rendered.items():
            checks = view["checks"]
            values = view["values"]
            harness_row = view["rows"][0]
            self.assertEqual(checks["harness"]["state"], "fail", label)
            self.assertIsNone(checks["harness"]["n"], label)
            self.assertEqual(values["harness"], "Failed", label)
            self.assertEqual(harness_row["value"], "Failed", label)
            self.assertNotIn("19/19", str(checks["reason"] or ""), label)
            self.assertNotIn("19 of 19 hooks passed", harness_row["detail"], label)

        self.assertIn("Code quality check failed", rendered["fromCards"]["checks"]["reason"])
        self.assertIn("Doctor failed", rendered["fromTrail"]["checks"]["reason"])
        self.assertIn("all 19 hooks passed", rendered["fromLegacy"]["checks"]["reason"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
