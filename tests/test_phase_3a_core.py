"""Phase 3a core contracts: vocabulary, the pure CI pre-gate and receipt evaluators in `formal_verification`,
the fail-closed `gate_verify_on_ci` config/registry policy, and the read-only `deterministic_verify` trail
lookups and audit semantics."""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio import formal_verification as fv
from factonio import vocabulary

SHA = "a" * 40
OTHER_SHA = "b" * 40
GREEN_GATE: dict[str, Any] = {
    "ok": True, "head_sha": SHA, "checks": {"passed": ["lint", "test"], "failed": [], "pending": []},
    "head_rollup_state": "SUCCESS", "approval_gates": [], "review_automation_running": False,
}
HOOKS = [
    {"name": "arch", "kind": "architecture", "optional": False},
    {"name": "props", "kind": "property_test", "optional": False},
]
HOOK_RESULTS = [{"name": "arch", "kind": "architecture", "ok": True, "stdout": "x"},
                {"name": "props", "kind": "property_test", "ok": True}]
LAYER_A = {"status": "pass", "ran": True, "ok": True, "harness_valid": True, "doctor_ok": True, "hooks_ok": True,
           "cqs_ok": True, "formal_specs_in_sync": True}
# Legacy script/cleanliness fields a historical schema-v1 `trail.db` receipt may still carry.
LEGACY_LAYER_A = {"scripts_ok": True, "repo_clean": True, "scripts_run": 2, "scripts_passed": 2}
SKIPPED_LAYER_A = {"status": "skipped", "ran": False, "ok": True}
FORMAL = {"status": "pass", "in_sync": True, "checked": True, "hook_count": 1, "stale_count": 0, "errors": []}


def _gate(**over: Any) -> dict[str, Any]:
    gate = copy.deepcopy(GREEN_GATE)
    gate.update(over)
    return gate


def _ci(policy: str = "auto", rigor: str = "standard", mode: str = "pr", **kw: Any) -> dict[str, Any]:
    return fv.evaluate_ci_pre_gate(policy=policy, rigor=rigor, target_mode=mode, **kw)


def _receipt(**over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "target_mode": "pr", "repo": "acme/sample", "head_sha": SHA.upper(), "pr_number": 7, "base_branch": "main",
        "base_ref": "origin/main", "harness_present": True, "local_layer_a": LAYER_A, "formal_spec": FORMAL,
        "ci_gate": _ci(), "gate_loosening": {"checked": True, "loosened": False, "findings": []},
        "required_hooks": HOOKS, "hook_results": HOOK_RESULTS,
        "scenarios": [{"name": "holdout/s1.py", "executable": True}, {"name": "holdout/s2.py", "executable": True}],
        "changed_files": ["validators.py"], "pure_core_globs": ["validators.py"], "has_ui": False,
    }
    kwargs.update(over)
    return fv.build_deterministic_verify_evidence(**kwargs)


def _validate(receipt: Any, **over: Any) -> tuple[bool, list[str]]:
    kwargs: dict[str, Any] = {"target_mode": "pr", "head_sha": SHA, "pr_number": 7}
    kwargs.update(over)
    return fv.validate_deterministic_verify_receipt(receipt, **kwargs)


class TestVocabulary(unittest.TestCase):
    def test_phase_3a_vocabulary(self):
        self.assertEqual(vocabulary.GATE_VERIFY_ON_CI_POLICIES, ("auto", "always", "never"))
        self.assertEqual(vocabulary.PHASE_3A_STATUSES, ("pass", "fail", "pending", "skipped"))
        self.assertEqual(vocabulary.DETERMINISTIC_VERIFY_DECISION, "deterministic_verify")
        from factonio import config

        self.assertIs(config.GATE_VERIFY_ON_CI_POLICIES, vocabulary.GATE_VERIFY_ON_CI_POLICIES)


class TestCiPreGate(unittest.TestCase):
    def test_skipped_matrix_needs_no_pr_gate(self):
        for policy, rigor, mode in (("never", "high", "pr"), ("auto", "standard", "pr"), ("always", "high", "local"),
                                    ("auto", "high", "local"), ("never", "standard", "local")):
            with self.subTest(policy=policy, rigor=rigor, mode=mode):
                out = _ci(policy, rigor, mode)
                self.assertEqual((out["required"], out["status"], out["ok"]), (False, "skipped", True))
                self.assertEqual(out["reasons"], [])

    def test_required_matrix_passes_on_green_ci(self):
        for policy, rigor in (("always", "standard"), ("always", "high"), ("auto", "high")):
            with self.subTest(policy=policy, rigor=rigor):
                out = _ci(policy, rigor, pr_gate_result=GREEN_GATE, expected_head_sha=SHA.upper())
                self.assertEqual(out, {"policy": policy, "required": True, "status": "pass", "ok": True,
                                       "checks_passed": 2, "checks_failed": 0, "checks_pending": 0, "reasons": []})

    def test_unknown_inputs_raise(self):
        for kwargs in ({"policy": "AUTO"}, {"policy": ""}, {"policy": None}, {"rigor": "low"}, {"rigor": 1},
                       {"target_mode": "branch"}, {"target_mode": None}):
            base = {"policy": "auto", "rigor": "standard", "target_mode": "pr", **kwargs}
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                fv.evaluate_ci_pre_gate(**base)

    def test_fail_closed_cases(self):
        cases = {
            "absent": None,
            "query failed": _gate(ok=False),
            "ok not strictly true": _gate(ok=1),
            "no head": _gate(head_sha=None),
            "short head": _gate(head_sha="abc123"),
            "truncated": _gate(contexts_truncated=True),
            "failed check": _gate(checks={"passed": [], "failed": ["test"], "pending": []}),
            "rollup failure": _gate(head_rollup_state="FAILURE"),
            "rollup error": _gate(head_rollup_state="error"),
            "malformed checks": _gate(checks={"failed": "test", "pending": []}),
            "checks not an object": _gate(checks=None),
            "failed beats pending": _gate(checks={"passed": [], "failed": ["a"], "pending": ["b"]}),
            "approval does not hide a failed check": _gate(head_rollup_state="FAILURE", approval_gates=["approve"],
                                                           checks={"passed": [], "failed": ["x"], "pending": []}),
            "approval does not hide truncation": _gate(head_rollup_state="FAILURE", approval_gates=["approve"],
                                                       contexts_truncated=True),
        }
        for label, gate in cases.items():
            with self.subTest(label):
                out = _ci("always", pr_gate_result=gate)
                self.assertEqual((out["status"], out["ok"], out["required"]), ("fail", False, True))
                self.assertTrue(out["reasons"])

    def test_head_sha_mismatch_and_invalid_expected_fail(self):
        self.assertEqual(_ci("always", pr_gate_result=GREEN_GATE, expected_head_sha=OTHER_SHA)["status"], "fail")
        self.assertEqual(_ci("always", pr_gate_result=GREEN_GATE, expected_head_sha="abc")["status"], "fail")
        self.assertEqual(_ci("always", pr_gate_result=GREEN_GATE)["status"], "pass")

    def test_pending_cases(self):
        cases = {
            "pending check": _gate(checks={"passed": [], "failed": [], "pending": ["ci"]}),
            "review automation": _gate(review_automation_running=True),
            "rollup pending": _gate(head_rollup_state="PENDING"),
        }
        for label, gate in cases.items():
            with self.subTest(label):
                out = _ci("auto", "high", pr_gate_result=gate)
                self.assertEqual((out["status"], out["ok"]), ("pending", False))

    def test_tier4_approval_gates_alone_never_fail_or_pend(self):
        for rollup in ("FAILURE", "ERROR", "PENDING"):
            with self.subTest(rollup=rollup):
                out = _ci("always", pr_gate_result=_gate(head_rollup_state=rollup, approval_gates=["deploy-approval"]))
                self.assertEqual((out["status"], out["ok"]), ("pass", True))


class TestBuildReceipt(unittest.TestCase):
    def test_canonical_passing_receipt(self):
        r = _receipt()
        self.assertEqual((r["schema_version"], r["status"], r["ok"]), (1, "pass", True))
        self.assertEqual(r["head_sha"], SHA)
        self.assertEqual((r["target_mode"], r["pr_number"], r["base_branch"]), ("pr", 7, "main"))
        # Even a stale caller's `executable: true` becomes an opaque prose label.
        self.assertEqual(r["scenarios"], [{"name": "scenario-01", "executable": False},
                                          {"name": "scenario-02", "executable": False}])
        self.assertEqual(r["hook_results"][0], {"name": "arch", "kind": "architecture", "ok": True})
        self.assertEqual(set(r["local_layer_a"]), {"status", "ran", "ok", "harness_valid", "doctor_ok", "hooks_ok",
                                                   "cqs_ok", "formal_specs_in_sync", "failed_sub_checks"})
        self.assertNotIn("scenario_symptom_errors", r)
        self.assertIsNone(_receipt(scenarios=None)["scenarios"])
        self.assertIsNone(_receipt(scenarios="x")["scenarios"])
        self.assertEqual(_receipt(scenarios=[])["scenarios"], [])
        self.assertEqual(r["local_layer_a"]["failed_sub_checks"], [])
        self.assertEqual(set(r["formal_spec"]), {"status", "in_sync", "checked", "hook_count", "stale_count", "errors"})
        self.assertEqual(set(r["ci_gate"]), {"policy", "required", "status", "ok", "checks_passed", "checks_failed",
                                             "checks_pending", "reasons"})
        self.assertEqual(r["gate_loosening"], {"checked": True, "loosened": False, "findings": []})
        self.assertFalse(vocabulary.contains_holdout_reference(json.dumps(r)))

    def test_barrier_scrubbing(self):
        r = _receipt(public_errors=["hook failed in holdout/s1.py", "lint failed"],
                     gate_loosening={"checked": True, "loosened": False, "findings": [{"holdout_path": "x"}]})
        self.assertEqual(r["public_errors"], [vocabulary.HOLDOUT_REDACTED, "lint failed"])
        self.assertEqual(r["gate_loosening"]["findings"], [{}])
        self.assertEqual(r["status"], "fail")
        self.assertFalse(vocabulary.contains_holdout_reference(json.dumps(r, ensure_ascii=False)))

    def test_surviving_barrier_reference_fails_closed(self):
        with mock.patch.object(fv, "scrub_public", side_effect=lambda v: v), self.assertRaises(ValueError):
            _receipt(public_errors=["see holdout/s1.py"])
        with self.assertRaises(ValueError):
            _receipt(gate_loosening={"loosened": False, "findings": [object()]})

    def test_invalid_identity_raises(self):
        bad = (
            {"head_sha": "abc"}, {"head_sha": None}, {"head_sha": "g" * 40}, {"target_mode": "branch"},
            {"pr_number": None}, {"pr_number": True}, {"pr_number": 0}, {"pr_number": "7"}, {"repo": ""},
            {"repo": "  "}, {"repo": "acme/x\x00y"}, {"ci_gate": None}, {"base_ref": ""}, {"base_branch": "ma\nin"},
            {"target_mode": "local", "pr_number": None, "branch": "feat/x", "base_branch": None},
            {"target_mode": "local", "pr_number": None, "branch": " ", "base_branch": "main"},
            {"target_mode": "local", "pr_number": None, "branch": "feat\x1b[31m", "base_branch": "main"},
        )
        for over in bad:
            with self.subTest(over=over), self.assertRaises(ValueError):
                _receipt(**over)

    def test_local_target(self):
        r = _receipt(target_mode="local", pr_number=99, branch="feat/x", base_branch="main", ci_gate=_ci(mode="local"))
        self.assertEqual((r["target_mode"], r["pr_number"], r["branch"], r["status"]), ("local", None, "feat/x", "pass"))
        self.assertEqual(r["ci_gate"]["status"], "skipped")

    def test_non_boolean_flags_fail_closed(self):
        for flag, value in (("hooks_ok", "true"), ("doctor_ok", 1), ("cqs_ok", None), ("ran", "yes")):
            with self.subTest(flag=flag):
                r = _receipt(local_layer_a={**LAYER_A, flag: value})
                self.assertIs(r["local_layer_a"][flag], False)
                self.assertEqual((r["status"], r["ok"]), ("fail", False))

    def test_ci_short_circuit_statuses(self):
        skipped_local = {"status": "skipped"}
        failing = _ci("always", pr_gate_result=_gate(ok=False))
        pending = _ci("always", pr_gate_result=_gate(review_automation_running=True))
        self.assertEqual(_receipt(ci_gate=failing, local_layer_a=skipped_local)["status"], "fail")
        self.assertEqual(_receipt(ci_gate=pending, local_layer_a=skipped_local)["status"], "pending")
        self.assertEqual(_receipt(ci_gate={**_ci(), "status": "bogus"})["status"], "fail")
        self.assertEqual(_receipt(ci_gate={**_ci(), "ok": False})["status"], "fail")

    def test_formal_loosening_and_error_lists(self):
        self.assertEqual(_receipt(formal_spec={**FORMAL, "status": "fail"})["status"], "fail")
        self.assertEqual(_receipt(formal_spec={**FORMAL, "status": "pending"})["status"], "pending")
        self.assertEqual(_receipt(formal_spec={**FORMAL, "in_sync": False})["status"], "fail")
        self.assertEqual(_receipt(formal_spec={**FORMAL, "status": "skipped", "in_sync": False})["status"], "pass")
        self.assertEqual(_receipt(formal_spec={"status": "weird"})["formal_spec"]["status"], "fail")
        self.assertEqual(_receipt(formal_spec=None)["formal_spec"]["status"], "skipped")
        for loosening in ({"loosened": True}, {"loosened": "no"}, {"loosened": None}):
            with self.subTest(loosening=loosening):
                self.assertEqual(_receipt(gate_loosening=loosening)["status"], "fail")
        with self.assertRaises(TypeError):
            _receipt(scenario_symptom_errors=[])

    def test_unharnessed_repo_passes_with_nothing_to_run(self):
        local = SKIPPED_LAYER_A
        r = _receipt(harness_present=False, local_layer_a=local, formal_spec={"status": "skipped"}, gate_loosening=None)
        self.assertEqual((r["status"], r["harness_present"]), ("pass", False))
        self.assertEqual(_receipt(harness_present=False, local_layer_a={**local, "ok": False})["status"], "fail")
        for flag in ("repo_clean", "scripts_ok"):
            with self.subTest(legacy=flag):
                self.assertEqual(_receipt(harness_present=False, local_layer_a={**local, flag: False})["status"],
                                 "fail")
        self.assertEqual(_receipt(harness_present=True, local_layer_a=local)["status"], "fail")
        self.assertIs(_receipt(harness_present="yes")["harness_present"], False)


class TestValidateReceipt(unittest.TestCase):
    def test_passing_receipt_validates(self):
        self.assertEqual(_validate(_receipt()), (True, []))
        self.assertEqual(_validate(_receipt(), head_sha=SHA.upper(), base_branch="main"), (True, []))

    def test_identity_mismatches_fail(self):
        r = _receipt()
        for over in ({"head_sha": OTHER_SHA}, {"head_sha": "aaaa"}, {"pr_number": 8}, {"pr_number": None},
                     {"pr_number": "7"}, {"target_mode": "local", "branch": "x"}, {"target_mode": "bogus"},
                     {"base_branch": "dev"}):
            with self.subTest(over=over):
                ok, errors = _validate(r, **over)
                self.assertFalse(ok)
                self.assertTrue(errors)

    def test_local_target_matching(self):
        r = _receipt(target_mode="local", pr_number=None, branch="feat/x", base_branch="main", ci_gate=_ci(mode="local"))
        self.assertTrue(_validate(r, target_mode="local", pr_number=None, branch="feat/x", base_branch="main")[0])
        self.assertFalse(_validate(r, target_mode="local", pr_number=None, branch="feat/y")[0])
        self.assertFalse(_validate(r, target_mode="local", pr_number=None, branch=None)[0])

    def test_tampered_receipts_fail_closed(self):
        tampers = {
            "schema 2": lambda r: r.update(schema_version=2),
            "schema str": lambda r: r.update(schema_version="1"),
            "schema bool": lambda r: r.update(schema_version=True),
            "status fail": lambda r: r.update(status="fail"),
            "ok truthy": lambda r: r.update(ok=1),
            "string flag": lambda r: r["local_layer_a"].update(hooks_ok="true"),
            "legacy scripts not ok": lambda r: r["local_layer_a"].update(scripts_ok=False),
            "legacy repo not clean": lambda r: r["local_layer_a"].update(repo_clean=False),
            "legacy executable holdouts not ok": lambda r: r["local_layer_a"].update(executable_holdouts_ok=None),
            "legacy symptoms present": lambda r: r.update(scenario_symptom_errors=["scenario-01 failed (exit 3)"]),
            "legacy symptoms not a list": lambda r: r.update(scenario_symptom_errors=None),
            "formal fail": lambda r: r["formal_spec"].update(status="fail"),
            "formal missing": lambda r: r.pop("formal_spec"),
            "loosened": lambda r: r["gate_loosening"].update(loosened=True),
            "loosening missing": lambda r: r.pop("gate_loosening"),
            "ci missing": lambda r: r.pop("ci_gate"),
            "errors not list": lambda r: r.update(public_errors="boom"),
            "errors present": lambda r: r.update(public_errors=["boom"]),
            "barrier": lambda r: r.update(note="see holdout/scenario.md"),
            "barrier key": lambda r: r.update({"HOLDOUT": 1}),
            "unserializable": lambda r: r.update(extra=float("nan")),
        }
        for label, tamper in tampers.items():
            with self.subTest(label):
                r = copy.deepcopy(_receipt())
                tamper(r)
                ok, errors = _validate(r)
                self.assertFalse(ok)
                self.assertTrue(errors)
        self.assertEqual(_validate(None), (False, ["receipt must be an object"]))

    def test_require_ci_pass(self):
        skipped = _receipt()
        self.assertTrue(_validate(skipped)[0])
        self.assertFalse(_validate(skipped, require_ci_pass=True)[0])
        green = _receipt(ci_gate=_ci("always", pr_gate_result=GREEN_GATE))
        self.assertEqual(_validate(green, require_ci_pass=True), (True, []))


class TestDeriveFastPath(unittest.TestCase):
    def test_earned_fast_path(self):
        mode = fv.derive_fast_path_from_receipt(_receipt(scenarios=[]), rigor="standard")
        self.assertEqual(mode["diff_mode"], "fast_path", mode["diff_escalation_reasons"])
        self.assertFalse(mode["blackbox_layer_b_required"])
        self.assertTrue(mode["fast_path_enabled"])
        self.assertEqual(mode["covered_pure_core_files"], ["validators.py"])

    def test_escalations(self):
        cases = {
            "high rigor": (_receipt(), {"rigor": "high"}),
            "unknown ui": (_receipt(has_ui=None), {}),
            "ui override": (_receipt(), {"has_ui": True}),
            "unharnessed": (_receipt(harness_present=False, local_layer_a=SKIPPED_LAYER_A), {}),
            "failing receipt": (_receipt(public_errors=["x"]), {}),
            "globs override": (_receipt(), {"pure_core_globs": ["other/**"]}),
            "prose scenario": (_receipt(scenarios=[{"executable": False}]), {}),
            "stale executable scenario": (_receipt(scenarios=[{"executable": True}]), {}),
            "unclassified scenarios": (_receipt(scenarios=None), {}),
            "malformed persisted scenario": ({**_receipt(scenarios=[]), "scenarios": ["x"]}, {}),
            "forged executable persisted scenario": ({**_receipt(scenarios=[]),
                                                      "scenarios": [{"name": "scenario-01", "executable": True}]}, {}),
        }
        for label, (receipt, kw) in cases.items():
            with self.subTest(label):
                mode = fv.derive_fast_path_from_receipt(receipt, **{"rigor": "standard", **kw})
                self.assertTrue(mode["blackbox_layer_b_required"])
                if "scenario" not in label:
                    self.assertEqual(mode["diff_mode"], "full")
        with self.assertRaises(ValueError):
            fv.derive_fast_path_from_receipt(None, rigor="standard")  # type: ignore[arg-type]

    def test_tampered_pass_status_is_not_trusted(self):
        r = copy.deepcopy(_receipt())
        r["local_layer_a"]["hooks_ok"] = False
        self.assertEqual(fv.derive_fast_path_from_receipt(r, rigor="standard")["diff_mode"], "full")


EXTRA_FAILING_FLAGS: tuple[tuple[str, Any], ...] = (
    ("executable_holdouts_ok", False), ("executable_holdouts_ok", None), ("executable_holdouts_ok", "true"),
    ("scripts_ok", False), ("scripts_ok", None), ("repo_clean", False), ("repo_clean", None), ("repo_clean", "yes"),
    ("custom_ok", False), ("custom_ok", None), ("custom_ok", 1), ("custom_ok", "yes"), ("custom_ok", []),
)
EXECUTION_FLAGS = ("ran", "ok", "harness_valid", "doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync")


def _without(*flags: str) -> dict[str, Any]:
    """A passing receipt whose persisted `local_layer_a` has ``flags`` deleted (forged / incomplete evidence)."""
    r = copy.deepcopy(_receipt())
    for flag in flags:
        r["local_layer_a"].pop(flag)
    return r


class TestLayerAFailClosed(unittest.TestCase):
    """Failing or missing Layer A evidence can never build, validate or earn a fast path as passing."""

    def _assert_blocked(self, r: dict[str, Any]) -> None:
        self.assertFalse(_validate(r)[0])
        mode = fv.derive_fast_path_from_receipt(r, rigor="standard")
        self.assertFalse(mode["fast_path_enabled"])
        self.assertEqual(mode["diff_mode"], "full")
        self.assertTrue(mode["blackbox_layer_b_required"])

    def test_failing_extra_flags_survive_projection(self):
        for harness_present in (True, False):
            for flag, value in EXTRA_FAILING_FLAGS:
                with self.subTest(flag=flag, value=value, harness_present=harness_present):
                    r = _receipt(harness_present=harness_present, local_layer_a={**LAYER_A, flag: value})
                    self.assertEqual((r["status"], r["ok"]), ("fail", False))
                    self.assertEqual(r["local_layer_a"]["status"], "fail")
                    self.assertEqual(len(r["local_layer_a"]["failed_sub_checks"]), 1)
                    self.assertFalse(vocabulary.contains_holdout_reference(json.dumps(r)))
                    self._assert_blocked(r)
                    forged = copy.deepcopy(r)
                    forged.update(status="pass", ok=True)
                    forged["local_layer_a"]["status"] = "pass"
                    self._assert_blocked(forged)

    def test_passing_extra_flags_still_pass(self):
        r = _receipt(local_layer_a={**LAYER_A, **LEGACY_LAYER_A, "custom_ok": True})
        self.assertEqual((r["status"], r["local_layer_a"]["failed_sub_checks"]), ("pass", []))
        self.assertEqual(_validate(r), (True, []))

    def test_present_failed_sub_checks_must_be_an_empty_list(self):
        for value in (None, "", "x", "bad", {}, 0, ["[redacted]"], ["custom_ok"]):
            with self.subTest(value=value):
                r = copy.deepcopy(_receipt())
                r["local_layer_a"]["failed_sub_checks"] = value
                ok, errors = _validate(r)
                self.assertFalse(ok)
                self.assertTrue(any("sub-check" in e or "failed_sub_checks" in e for e in errors), errors)
                self._assert_blocked(r)

    def test_schema_v1_receipt_may_omit_failed_sub_checks(self):
        r = _without("failed_sub_checks")
        self.assertEqual(set(r["local_layer_a"]), {"status", *fv.LOCAL_LAYER_A_FLAGS})
        self.assertEqual(_validate(r), (True, []))
        mode = fv.derive_fast_path_from_receipt(r, rigor="standard")
        self.assertTrue(mode["fast_path_enabled"])
        self.assertEqual(mode["diff_mode"], "fast_path")

    def test_omitted_failed_sub_checks_still_needs_canonical_flags_and_no_failing_extra(self):
        for flag in fv.LOCAL_LAYER_A_FLAGS:
            with self.subTest(missing=flag):
                self._assert_blocked(_without("failed_sub_checks", flag))
            with self.subTest(false=flag):
                r = _without("failed_sub_checks")
                r["local_layer_a"][flag] = False
                self._assert_blocked(r)
        for flag, value in EXTRA_FAILING_FLAGS:
            with self.subTest(extra=flag, value=value):
                r = _without("failed_sub_checks")
                r["local_layer_a"][flag] = value
                self._assert_blocked(r)

    def test_harnessed_receipt_requires_every_canonical_flag(self):
        for flag in fv.LOCAL_LAYER_A_FLAGS:
            with self.subTest(missing=flag):
                ok, errors = _validate(_without(flag))
                self.assertFalse(ok)
                self.assertTrue(any(flag in e for e in errors), errors)
                self._assert_blocked(_without(flag))
        self._assert_blocked(_without(*EXECUTION_FLAGS))
        minimal = copy.deepcopy(_receipt())
        minimal["local_layer_a"] = {"status": "pass", "scripts_ok": True, "repo_clean": True, "failed_sub_checks": []}
        self._assert_blocked(minimal)
        self.assertEqual(_receipt(local_layer_a={"status": "pass", "scripts_ok": True, "repo_clean": True})["status"],
                         "fail")

    def test_present_failing_custom_flag_in_persisted_receipt_fails(self):
        r = copy.deepcopy(_receipt())
        r["local_layer_a"]["custom_ok"] = None
        self._assert_blocked(r)

    def test_unharnessed_receipt_needs_no_script_flags(self):
        local = SKIPPED_LAYER_A
        r = _receipt(harness_present=False, local_layer_a=local, formal_spec={"status": "skipped"}, gate_loosening=None)
        self.assertEqual(_validate(r), (True, []))

    def test_boolean_pr_number_never_matches(self):
        r = copy.deepcopy(_receipt(pr_number=1))
        self.assertEqual(_validate(r, pr_number=1), (True, []))
        r["pr_number"] = True
        ok, errors = _validate(r, pr_number=1)
        self.assertFalse(ok)
        self.assertTrue(any("pr_number" in e for e in errors), errors)
        self.assertFalse(_validate(_receipt(pr_number=1), pr_number=True)[0])


def _historical(symptoms: Any = (), **legacy: Any) -> dict[str, Any]:
    """A passing receipt as an older Factonio persisted it: legacy script/cleanliness fields included."""
    r = copy.deepcopy(_receipt(scenarios=[]))
    r["local_layer_a"].update({**LEGACY_LAYER_A, **legacy})
    r["scenario_symptom_errors"] = list(symptoms)
    return r


class TestHistoricalReceiptReadCompat(unittest.TestCase):
    """Schema-v1 receipts persisted with the retired script fields still parse, and any failing one fails closed."""

    def test_passing_historical_receipt_still_validates_and_earns_the_fast_path(self):
        from factonio import trail

        r = _historical()
        self.assertEqual(_validate(r), (True, []))
        self.assertEqual(fv.phase_3a_blocking_reasons(r), ([], []))
        mode = fv.derive_fast_path_from_receipt(r, rigor="standard")
        self.assertEqual((mode["diff_mode"], mode["blackbox_layer_b_required"]), ("fast_path", False))
        with isolated_hermes_home() as home:
            db = home / "trail.db"
            _log(trail, db, r)
            [gate] = trail.deterministic_verify_from_trail(["t1"], db_path=db)["t1"]
        self.assertEqual((gate["status"], gate["ok"], gate["local_layer_a"], gate["scenario_symptom_error_count"]),
                         ("pass", True, "pass", 0))

    def test_failing_legacy_fields_fail_closed(self):
        cases = {
            "scripts_ok false": {"scripts_ok": False},
            "repo_clean false": {"repo_clean": False},
            "repo_clean non-bool": {"repo_clean": 1},
            "executable_holdouts_ok false": {"executable_holdouts_ok": False},
            "symptoms present": {"symptoms": ["scenario-01 failed (exit 3)"]},
        }
        for label, legacy in cases.items():
            for harness_present in (True, False):
                with self.subTest(label, harness_present=harness_present):
                    r = _historical(**legacy)
                    r["harness_present"] = harness_present
                    ok, errors = _validate(r)
                    self.assertFalse(ok)
                    self.assertTrue(errors)
                    mode = fv.derive_fast_path_from_receipt(r, rigor="standard")
                    self.assertEqual((mode["diff_mode"], mode["blackbox_layer_b_required"]), ("full", True))


class TestLayerAFailClosedPersisted(unittest.TestCase):
    """The same invariants after a real SQLite `trail.db` round trip (log -> find -> validate / derive)."""

    def _reuse(self, receipt: dict[str, Any], pr_number: int = 7) -> tuple[bool, dict[str, Any]]:
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            _log(trail, db, receipt)
            found = trail.find_deterministic_verify_receipt(tenant="t1", repo_slug="acme-sample", target_mode="pr",
                                                            head_sha=SHA, pr_number=pr_number, db_path=db)
        self.assertIsNotNone(found)
        evidence = found["evidence"]
        ok = fv.validate_deterministic_verify_receipt(evidence, target_mode="pr", head_sha=SHA, pr_number=pr_number)[0]
        return ok, fv.derive_fast_path_from_receipt(evidence, rigor="standard")

    def test_passing_receipt_is_reusable(self):
        ok, mode = self._reuse(_receipt())
        self.assertTrue(ok)
        self.assertEqual(mode["diff_mode"], "fast_path")

    def test_extra_failing_flags_are_not_reusable(self):
        for flag, value in EXTRA_FAILING_FLAGS:
            with self.subTest(flag=flag, value=value):
                built = _receipt(local_layer_a={**LAYER_A, flag: value})
                forged = {**copy.deepcopy(built), "status": "pass", "ok": True}
                for receipt in (built, forged):
                    ok, mode = self._reuse(receipt)
                    self.assertFalse(ok)
                    self.assertEqual(mode["diff_mode"], "full")
                    self.assertFalse(mode["fast_path_enabled"])

    def test_incomplete_layer_a_is_not_reusable(self):
        cases = {f"missing {flag}": _without(flag) for flag in fv.LOCAL_LAYER_A_FLAGS}
        cases["missing all execution flags"] = _without(*EXECUTION_FLAGS)
        cases["missing failed_sub_checks and a flag"] = _without("failed_sub_checks", "hooks_ok")
        cases["non-list failed_sub_checks"] = copy.deepcopy(_receipt())
        cases["non-list failed_sub_checks"]["local_layer_a"]["failed_sub_checks"] = None
        for label, receipt in cases.items():
            with self.subTest(label):
                ok, mode = self._reuse(receipt)
                self.assertFalse(ok)
                self.assertFalse(mode["fast_path_enabled"])

    def test_receipt_omitting_failed_sub_checks_is_reusable(self):
        ok, mode = self._reuse(_without("failed_sub_checks"))
        self.assertTrue(ok)
        self.assertEqual(mode["diff_mode"], "fast_path")

    def test_boolean_pr_number_is_not_reusable(self):
        forged = {**copy.deepcopy(_receipt(pr_number=1)), "pr_number": True}
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            _log(trail, db, forged)
            found = trail.find_deterministic_verify_receipt(tenant="t1", repo_slug="acme-sample", target_mode="pr",
                                                            head_sha=SHA, pr_number=1, db_path=db)
        if found is not None:
            self.assertFalse(fv.validate_deterministic_verify_receipt(found["evidence"], target_mode="pr",
                                                                      head_sha=SHA, pr_number=1)[0])


def _write_root_config(home: Path, text: str) -> None:
    (home / "config.yaml").write_text(text, encoding="utf-8")


def _register(home: Path, **kw: Any) -> dict[str, Any]:
    from factonio.repos import add_repo

    local = home / "dev" / "sample"
    (local / ".git").mkdir(parents=True, exist_ok=True)
    return add_repo("acme/sample", local_path=str(local), clone=False, inspect_remote=False, **kw)


def _store(home: Path) -> dict[str, Any]:
    return json.loads((home / "plugin-data" / "factonio" / "repos.json").read_text(encoding="utf-8"))


class TestGateVerifyOnCiConfig(unittest.TestCase):
    def test_defaults_and_manifest(self):
        import hermes_yaml as yaml

        from factonio.config import DEFAULT_SETTINGS

        self.assertEqual(DEFAULT_SETTINGS["default_gate_verify_on_ci"], "auto")
        schema = yaml.safe_load((PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8"))["config_schema"]
        entry = schema["default_gate_verify_on_ci"]
        self.assertEqual((entry["type"], entry["choices"], entry["default"]), ("str", ["auto", "always", "never"], "auto"))

    def test_global_default_resolution(self):
        from factonio.config import resolve_default_gate_verify_on_ci, save_settings

        with isolated_hermes_home() as home:
            self.assertEqual(resolve_default_gate_verify_on_ci(), "auto")
            self.assertFalse((home / "config.yaml").exists())
            save_settings({"default_rigor": "high"})
            self.assertEqual(resolve_default_gate_verify_on_ci(), "auto")
            save_settings({"default_gate_verify_on_ci": "always"})
            self.assertEqual(resolve_default_gate_verify_on_ci(), "always")
            for bad in (None, "", " ", "sometimes", 1, True):
                with self.subTest(bad=bad):
                    save_settings({"default_gate_verify_on_ci": bad})
                    with self.assertRaises(ValueError):
                        resolve_default_gate_verify_on_ci()
            for corrupt in ("plugins: [\n", "plugins: 3\n", "plugins:\n  entries:\n    factonio:\n      settings: x\n"):
                with self.subTest(corrupt=corrupt):
                    _write_root_config(home, corrupt)
                    with self.assertRaises(ValueError):
                        resolve_default_gate_verify_on_ci()

    def test_precedence_and_fail_closed_persisted_values(self):
        from factonio.config import list_repos, resolve_gate_verify_on_ci, save_settings

        with isolated_hermes_home() as home:
            self.assertEqual(resolve_gate_verify_on_ci(), "auto")
            save_settings({"default_gate_verify_on_ci": "never"})
            self.assertEqual(resolve_gate_verify_on_ci(repo={"slug": "legacy"}), "never")
            self.assertEqual(resolve_gate_verify_on_ci(repo={"gate_verify_on_ci": "always"}), "always")
            self.assertEqual(resolve_gate_verify_on_ci(repo={"gate_verify_on_ci": "always"}, override="auto"), "auto")
            for bad in (None, "", "sometimes", 0):
                with self.subTest(repo_value=bad), self.assertRaises(ValueError):
                    resolve_gate_verify_on_ci(repo={"slug": "x", "gate_verify_on_ci": bad})
            for bad in ("", "sometimes", 1):
                with self.subTest(override=bad), self.assertRaises(ValueError):
                    resolve_gate_verify_on_ci(override=bad)

            _register(home, gate_verify_on_ci="always")
            self.assertEqual(resolve_gate_verify_on_ci(repo_slug="acme-sample"), "always")
            self.assertEqual(resolve_gate_verify_on_ci(repo_slug="acme/sample"), "always")
            self.assertEqual(resolve_gate_verify_on_ci(repo_slug="missing-repo"), "never")
            for bad in (None, ""):
                with self.subTest(repos_json=bad):
                    repos = list_repos()
                    repos["acme-sample"]["gate_verify_on_ci"] = bad
                    save_settings({"repos": repos})
                    with self.assertRaises(ValueError):
                        resolve_gate_verify_on_ci(repo_slug="acme-sample")
                    self.assertEqual(resolve_gate_verify_on_ci(repo_slug="acme-sample", override="never"), "never")


class TestGateVerifyOnCiRegistry(unittest.TestCase):
    def test_editable_and_clearable(self):
        from factonio.repos import _CLEARABLE_REPO_FIELDS, EDITABLE_REPO_FIELDS

        self.assertIn("gate_verify_on_ci", EDITABLE_REPO_FIELDS)
        self.assertIn("gate_verify_on_ci", _CLEARABLE_REPO_FIELDS)

    def test_update_sets_clears_and_rejects_before_side_effects(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            _register(home)
            self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])
            res = update_repo("acme-sample", gate_verify_on_ci=" Always ")
            self.assertEqual((res["repo"]["gate_verify_on_ci"], res["updated_fields"]), ("always", ["gate_verify_on_ci"]))
            self.assertEqual(_store(home)["acme-sample"]["gate_verify_on_ci"], "always")
            for clear in (None, "inherit", "INHERIT"):
                with self.subTest(clear=clear):
                    update_repo("acme-sample", gate_verify_on_ci="never")
                    update_repo("acme-sample", gate_verify_on_ci=clear)
                    self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])
            update_repo("acme-sample", gate_verify_on_ci="never")
            before = _store(home)
            for bad in ("", "  ", "default", "sometimes", 1, True, ["auto"], {"v": "auto"}):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    update_repo("acme-sample", merge_policy="ask", gate_verify_on_ci=bad)
            self.assertEqual(_store(home), before)

    def test_add_repo_sets_preserves_and_validates_first(self):
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            local = home / "dev" / "sample"
            with mock.patch("factonio.repos._run_gh") as gh, self.assertRaises(ValueError):
                add_repo("acme/sample", local_path=str(local), gate_verify_on_ci="")
            gh.assert_not_called()
            self.assertFalse(local.exists())
            self.assertFalse((home / "plugin-data" / "factonio" / "repos.json").exists())

            self.assertEqual(_register(home, gate_verify_on_ci="never")["repo"]["gate_verify_on_ci"], "never")
            self.assertEqual(_register(home)["repo"]["gate_verify_on_ci"], "never")
            self.assertNotIn("gate_verify_on_ci", _register(home, gate_verify_on_ci=None)["repo"])
            self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])

    def test_dashboard_patch_maps_invalid_values_to_422(self):
        from fastapi import HTTPException

        from factonio.dashboard import plugin_api

        with isolated_hermes_home() as home:
            _register(home)
            for bad in ("", 3, "sometimes"):
                with self.subTest(bad=bad), self.assertRaises(HTTPException) as ctx:
                    plugin_api.patch_repo("acme-sample", payload={"gate_verify_on_ci": bad}, profile=None)
                self.assertEqual(ctx.exception.status_code, 422)
            plugin_api.patch_repo("acme-sample", payload={"gate_verify_on_ci": "always"}, profile=None)
            self.assertEqual(_store(home)["acme-sample"]["gate_verify_on_ci"], "always")
            plugin_api.patch_repo("acme-sample", payload={"gate_verify_on_ci": None}, profile=None)
            self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])


def _log(trail: Any, db: Path, receipt: dict[str, Any], **kw: Any) -> dict[str, Any]:
    kw.setdefault("tenant", "t1")
    kw.setdefault("repo_slug", "acme-sample")
    kw.setdefault("phase", "verify")
    kw.setdefault("why", "Phase 3a deterministic gate on the exact head")
    return trail.log_decision("deterministic_verify", evidence=receipt, result=receipt["status"], db_path=db, **kw)


class TestTrailReceipts(unittest.TestCase):
    def test_find_is_read_only_and_exact(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            find = dict(tenant="t1", repo_slug="acme-sample", target_mode="pr", head_sha=SHA, pr_number=7, db_path=db)
            self.assertIsNone(trail.find_deterministic_verify_receipt(**find))
            self.assertFalse(db.exists())

            older = _log(trail, db, _receipt())
            newest = _log(trail, db, _receipt(public_errors=["lint failed"]))
            _log(trail, db, _receipt(pr_number=8))
            _log(trail, db, _receipt(head_sha=OTHER_SHA))
            _log(trail, db, _receipt(), tenant="t2")
            _log(trail, db, _receipt(), repo_slug="other-repo")
            found = trail.find_deterministic_verify_receipt(**find)
            self.assertEqual(found["id"], newest["id"])
            self.assertEqual(found["evidence"]["status"], "fail")

            fix = trail.log_decision("deterministic_verify", tenant="t1", repo_slug="acme-sample", phase="verify",
                                     why="correction", evidence=_receipt(), result="pass", supersedes_id=newest["id"],
                                     db_path=db)
            self.assertEqual(trail.find_deterministic_verify_receipt(**find)["id"], fix["id"])
            self.assertNotEqual(older["id"], fix["id"])
            self.assertIsNone(trail.find_deterministic_verify_receipt(**{**find, "base_branch": "dev"}))
            self.assertEqual(trail.find_deterministic_verify_receipt(**{**find, "head_sha": SHA.upper(),
                                                                        "base_branch": "main"})["id"], fix["id"])

    def test_find_matches_the_unit_strictly(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            find = dict(tenant="t1", repo_slug="acme-sample", target_mode="pr", head_sha=SHA, pr_number=7, db_path=db)
            legacy = _log(trail, db, _receipt())
            api = _log(trail, db, {**_receipt(), "unit": "api"})
            unscoped = _log(trail, db, {**_receipt(), "unit": None})
            self.assertEqual(trail.find_deterministic_verify_receipt(**find, unit="api")["id"], api["id"])
            self.assertEqual(trail.find_deterministic_verify_receipt(**find, unit=" API ")["id"], api["id"])
            self.assertEqual(trail.find_deterministic_verify_receipt(**find)["id"], unscoped["id"])
            self.assertIsNone(trail.find_deterministic_verify_receipt(**find, unit="web"))
            only_api = home / "only-api.db"
            _log(trail, only_api, {**_receipt(), "unit": "api"})
            self.assertIsNone(trail.find_deterministic_verify_receipt(**{**find, "db_path": only_api}))
            self.assertNotEqual(legacy["id"], unscoped["id"])
            only_legacy = home / "only-legacy.db"
            old = _log(trail, only_legacy, _receipt())
            self.assertEqual(trail.find_deterministic_verify_receipt(**{**find, "db_path": only_legacy})["id"], old["id"])
            self.assertIsNone(trail.find_deterministic_verify_receipt(**{**find, "db_path": only_legacy}, unit="api"))
            for bad in ("", "a/b", "../api", "holdout-x", 3, True):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    trail.find_deterministic_verify_receipt(**find, unit=bad)

    def test_find_local_target_and_validation(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            local = _receipt(target_mode="local", pr_number=None, branch="feat/x", base_branch="main",
                             ci_gate=_ci(mode="local"))
            row = _log(trail, db, local)
            kw = dict(tenant="t1", repo_slug="acme-sample", target_mode="local", head_sha=SHA, db_path=db)
            self.assertEqual(trail.find_deterministic_verify_receipt(branch="feat/x", **kw)["id"], row["id"])
            self.assertIsNone(trail.find_deterministic_verify_receipt(branch="feat/y", **kw))
            self.assertIsNone(trail.find_deterministic_verify_receipt(
                tenant="t1", repo_slug="acme-sample", target_mode="pr", head_sha=SHA, pr_number=7, db_path=db))
            bad = ({"target_mode": "x"}, {"head_sha": "abc"}, {"branch": ""}, {"branch": None}, {"tenant": ""},
                   {"repo_slug": " "}, {"branch": "feat/x", "base_branch": ""}, {"branch": "a\x00b"})
            for over in bad:
                with self.subTest(over=over), self.assertRaises(ValueError):
                    trail.find_deterministic_verify_receipt(**{**kw, "branch": "feat/x", **over})
            with self.assertRaises(ValueError):
                trail.find_deterministic_verify_receipt(**{**kw, "target_mode": "pr", "pr_number": 0})

    def test_find_resolves_registered_repo_slug(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            _register(home)
            db = home / "trail.db"
            row = _log(trail, db, _receipt(), repo_slug="acme/sample")
            self.assertEqual(row["repo_slug"], "acme-sample")
            for slug in ("acme-sample", "acme/sample"):
                found = trail.find_deterministic_verify_receipt(tenant="t1", repo_slug=slug, target_mode="pr",
                                                                head_sha=SHA, pr_number=7, db_path=db)
                self.assertEqual(found["id"], row["id"], slug)

    def test_gate_summaries_are_public_typed_and_newest_per_target(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            self.assertEqual(trail.deterministic_verify_from_trail(["t1"], db_path=db), {})
            self.assertFalse(db.exists())
            _log(trail, db, _receipt(public_errors=["lint"]))
            newest_pr = _log(trail, db, _receipt())
            local = _receipt(target_mode="local", pr_number=None, branch="holdout-branch", base_branch="main",
                             ci_gate=_ci(mode="local"))
            _log(trail, db, local)
            _log(trail, db, _receipt(), tenant="holdout-tenant")
            trail.log_decision("deterministic_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="x",
                               evidence={"status": "pass", "target_mode": "pr", "pr_number": 9}, result="pass",
                               db_path=db)
            out = trail.deterministic_verify_from_trail(["t1", "t2", "holdout-tenant", "", None], db_path=db)
            self.assertEqual(set(out), {"t1", "t2"})
            self.assertEqual(out["t2"], [])
            by_target = {(g["target_mode"], g["pr_number"] or g["branch"]): g for g in out["t1"]}
            self.assertEqual(set(by_target), {("pr", 7), ("local", vocabulary.HOLDOUT_REDACTED)})
            pr_gate = by_target[("pr", 7)]
            self.assertEqual(pr_gate["decision_id"], newest_pr["id"])
            self.assertEqual({k: pr_gate[k] for k in ("status", "ok", "harness_present", "local_layer_a",
                                                      "formal_spec", "gate_loosening", "scenario_count")},
                             {"status": "pass", "ok": True, "harness_present": True, "local_layer_a": "pass",
                              "formal_spec": "pass", "gate_loosening": False, "scenario_count": 2})
            self.assertEqual(pr_gate["scenario_symptom_error_count"], 0)
            self.assertEqual(pr_gate["ci_gate"], {"policy": "auto", "required": False, "status": "skipped"})
            text = json.dumps(out)
            self.assertFalse(vocabulary.contains_holdout_reference(text))
            for leaked in ("changed_files", "validators.py", "public_errors", "scenario-01"):
                self.assertNotIn(leaked, text)

    def test_unreadable_trail_yields_empty(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            bad = home / "trail.db"
            bad.mkdir()
            self.assertEqual(trail.deterministic_verify_from_trail(["t1"], db_path=bad), {})
            self.assertIsNone(trail.find_deterministic_verify_receipt(
                tenant="t1", repo_slug="r", target_mode="pr", head_sha=SHA, pr_number=1, db_path=bad))


class TestTrailAuditSemantics(unittest.TestCase):
    def _kinds(self, audit: dict[str, Any], decision_id: str) -> list[str]:
        return [f["kind"] for f in audit["findings"] if f["decision_id"] == decision_id]

    def test_blocking_receipt_is_not_enacting_loosening_and_escalates_until_pass(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            blocked = _log(trail, db, _receipt(gate_loosening={"checked": True, "loosened": True,
                                                               "findings": ["skip_test added"]}),
                           why="Phase 3a blocked the PR: gate_loosening / skip_test detected")
            pending = _log(trail, db, _receipt(ci_gate=_ci("always", pr_gate_result=_gate(
                review_automation_running=True)), local_layer_a={"status": "skipped"}), why="CI pending; skip_gate")
            self.assertEqual((blocked["result"], pending["result"]), ("fail", "pending"))
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
            self.assertEqual(self._kinds(audit, blocked["id"]), ["unclosed_escalation"])
            self.assertEqual(self._kinds(audit, pending["id"]), [])
            attention = trail.query_decisions(tenant="t1", signal="attention", db_path=db)
            self.assertIn(blocked["id"], [r["id"] for r in attention])

            passed = _log(trail, db, _receipt())
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
            self.assertEqual(self._kinds(audit, blocked["id"]), [])
            self.assertEqual(self._kinds(audit, passed["id"]), [])
            attention = [r["id"] for r in trail.query_decisions(tenant="t1", signal="attention", db_path=db)]
            self.assertIn(blocked["id"], attention)
            self.assertNotIn(passed["id"], attention)

    def test_truthy_override_key_is_still_flagged(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = _log(trail, db, {**_receipt(public_errors=["x"]), "skip_gate": True})
            self.assertIn("gate_loosening", self._kinds(trail.audit_trail_evidence(tenant="t1", db_path=db), row["id"]))

    def test_fail_result_escalates_for_any_decision(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = trail.log_decision("verify_diff", tenant="t1", phase="verify", why="diff rejected",
                                     evidence={"pr_number": 5}, result="fail", db_path=db)
            self.assertIn("unclosed_escalation",
                          self._kinds(trail.audit_trail_evidence(tenant="t1", db_path=db), row["id"]))
            trail.log_decision("merge_pr", tenant="t1", phase="merge", why="merged", evidence={"pr_number": 5},
                               result="merged", db_path=db)
            self.assertEqual(self._kinds(trail.audit_trail_evidence(tenant="t1", db_path=db), row["id"]), [])


class TestTrailAuditGateLooseningOverrides(unittest.TestCase):
    """Only a receipt's structured, non-enacting `gate_loosening` check result is exempt (persisted trail.db)."""

    def _audit_kinds(self, receipt: dict[str, Any], result: str) -> list[str]:
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = trail.log_decision("deterministic_verify", tenant="t1", repo_slug="acme-sample", phase="verify",
                                     why="Phase 3a deterministic gate", evidence=receipt, result=result, db_path=db)
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
        return [f["kind"] for f in audit["findings"] if f["decision_id"] == row["id"]]

    def test_scalar_truthy_override_is_flagged_on_every_result(self):
        for result in ("pass", "fail", "pending"):
            for value in (True, 1, "yes"):
                with self.subTest(result=result, value=value):
                    minimal = {"pr_number": 7, "gate_loosening": value}
                    self.assertIn("gate_loosening", self._audit_kinds(minimal, result))
                    full = {**_receipt(), "status": result, "gate_loosening": value}
                    self.assertIn("gate_loosening", self._audit_kinds(full, result))

    def test_passing_receipt_reporting_loosening_is_flagged(self):
        for check in ({"checked": True, "loosened": True, "findings": ["skip_test added"]},
                      {"checked": True, "loosened": "yes", "findings": []}, {"checked": True, "findings": []}):
            with self.subTest(check=check):
                receipt = {**_receipt(), "gate_loosening": check}
                self.assertIn("gate_loosening", self._audit_kinds(receipt, "pass"))

    def test_structured_clean_or_blocking_check_is_exempt(self):
        clean = {"checked": True, "loosened": False, "findings": []}
        loosened = {"checked": True, "loosened": True, "findings": ["skip_test added"]}
        self.assertEqual(self._audit_kinds(_receipt(gate_loosening=clean), "pass"), [])
        for result in ("fail", "pending"):
            for check in (clean, loosened):
                with self.subTest(result=result, check=check):
                    receipt = {**_receipt(), "status": result, "gate_loosening": check}
                    self.assertNotIn("gate_loosening", self._audit_kinds(receipt, result))


class TestTrailAuditFailTargetScope(unittest.TestCase):
    """A `fail` escalation closes only on a later pass/merged/published row for the exact same target."""

    def _unclosed(self, failing: dict[str, Any], resolving: dict[str, Any], **resolve_kw: Any) -> bool:
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = _log(trail, db, failing)
            self.assertEqual(row["result"], "fail")
            kw: dict[str, Any] = {"tenant": "t1", "repo_slug": "acme-sample", "phase": "verify", "why": "resolved"}
            kw.update(resolve_kw)
            trail.log_decision(kw.pop("decision", "deterministic_verify"), evidence=resolving,
                               result=kw.pop("result", "pass"), db_path=db, **kw)
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
        return "unclosed_escalation" in [f["kind"] for f in audit["findings"] if f["decision_id"] == row["id"]]

    def _local(self, branch: str, base: str = "main", **over: Any) -> dict[str, Any]:
        return _receipt(target_mode="local", pr_number=None, branch=branch, base_branch=base,
                        ci_gate=_ci(mode="local"), **over)

    def test_pr_targets(self):
        failing = _receipt(public_errors=["lint failed"])
        self.assertTrue(self._unclosed(failing, _receipt(pr_number=8)))
        self.assertFalse(self._unclosed(failing, _receipt(pr_number=7)))
        self.assertFalse(self._unclosed(failing, {"pr_number": 7}, decision="merge_pr", phase="merge",
                                        result="merged"))
        self.assertTrue(self._unclosed(failing, {**_receipt(), "pr_number": True}))
        self.assertTrue(self._unclosed(failing, {**_receipt(), "pr_number": "7"}))
        self.assertTrue(self._unclosed(failing, _receipt(), repo_slug="other-repo"))
        self.assertTrue(self._unclosed(failing, {"pr_number": 7}, decision="note", result="resolved"))

    def test_shared_card_does_not_close_a_different_target(self):
        failing = _receipt(public_errors=["lint failed"])
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = _log(trail, db, failing, card_id="c1")
            _log(trail, db, _receipt(pr_number=8), card_id="c1")
            kinds = [f["kind"] for f in trail.audit_trail_evidence(tenant="t1", db_path=db)["findings"]
                     if f["decision_id"] == row["id"]]
        self.assertIn("unclosed_escalation", kinds)

    def test_local_branch_targets(self):
        failing = self._local("feat-a", public_errors=["lint failed"])
        self.assertTrue(self._unclosed(failing, self._local("feat-b")))
        self.assertFalse(self._unclosed(failing, self._local("feat-a")))
        self.assertTrue(self._unclosed(failing, self._local("feat-a", base="dev")))
        self.assertTrue(self._unclosed(failing, _receipt(pr_number=7, branch="feat-a")))

    def test_targetless_fail_closes_only_on_same_card(self):
        failing = {"verdict": "fail"}
        self.assertTrue(self._unclosed(failing | {"status": "fail"}, {"pr_number": 8}))
        from factonio import trail

        with isolated_hermes_home() as home:
            db = home / "trail.db"
            row = trail.log_decision("verify_diff", tenant="t1", repo_slug="acme-sample", phase="verify", why="x",
                                     evidence=failing, result="fail", card_id="c1", db_path=db)
            trail.log_decision("verify_diff", tenant="t1", repo_slug="acme-sample", phase="verify", why="y",
                               evidence={"verdict": "pass"}, result="pass", card_id="c2", db_path=db)
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
            self.assertIn(row["id"], [f["decision_id"] for f in audit["findings"]])
            trail.log_decision("verify_diff", tenant="t1", repo_slug="acme-sample", phase="verify", why="z",
                               evidence={"verdict": "pass"}, result="pass", card_id="c1", db_path=db)
            audit = trail.audit_trail_evidence(tenant="t1", db_path=db)
            self.assertNotIn("unclosed_escalation",
                             [f["kind"] for f in audit["findings"] if f["decision_id"] == row["id"]])


if __name__ == "__main__":
    unittest.main()
