"""`fast-path-formal`: the Quint model of `formal_verification.evaluate_verification_fast_path`
(`.factonio/formal/fast_path*.{qnt,json,jsonl}`), `tools/formal_trace_check.py --self-trace-fast-path` /
`--emit-fast-path-trace`, its isolation from CI's panel-scoped `$FACTONIO_FORMAL_TRACE_JSONL`, both negative
controls, and the committed `fast-path-formal` hook + `fast-path-trace-sensitivity` probe."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_verification_stack_phase4 import HAS_NPX, _run_tool, tool
from tests.test_verify_harness import _commit_all, _copy_tracked_checkout, _git

from factonio import formal_verification as fv

FORMAL = PLUGIN_ROOT / ".factonio" / "formal"
CONFIG_REL = ".factonio/formal/fast_path_trace.json"
PANEL_CONFIG_REL = ".factonio/formal/panel_consensus_trace.json"
SYNC_COMMIT = "074cc2e14fec278affec86320303f7b323a6194b"
ARTIFACTS = ("fast_path.qnt", "fast_path_broken.qnt", "fast_path_trace.json", "fast_path_invalid_trace.jsonl")
# The env a CI step exports for the panel hook; it must never leak into the fast-path replay.
CLEAN_ENV = {"FACTONIO_FORMAL_TRACE_JSONL": "", "FACTONIO_FAST_PATH_TRACE_JSONL": ""}
FINAL_MODES = {
    "earned_fast_path_skips_layer_b": ("fast_path", False),
    "prose_holdout_keeps_diff_fast_path_requires_layer_b": ("fast_path", True),
    "subflag_bad_and_high_rigor_escalate_to_full": ("full", True),
    "duplicate_hook_clears_rungs_and_escalates": ("full", True),
    "high_risk_file_escalates_even_when_glob_covered": ("full", True),
}


def _config() -> dict[str, Any]:
    return fv.validate_trace_config(json.loads((PLUGIN_ROOT / CONFIG_REL).read_text(encoding="utf-8")))


def _records() -> list[dict[str, Any]]:
    return [json.loads(line) for line in tool.emit_fast_path_traces().splitlines()]


def _manifest() -> dict[str, Any]:
    return json.loads((PLUGIN_ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))


class TestFastPathTraceEmission(unittest.TestCase):
    def test_emitted_traces_match_the_config_schema(self):
        cfg = _config()
        parsed = fv.parse_and_validate_trace(tool.emit_fast_path_traces(), allowed_events=cfg["event_actions"],
                                             state_vars=cfg["state_vars"])
        self.assertEqual((parsed["trace_count"], parsed["record_count"]), (5, 46))
        self.assertEqual(list(parsed["traces"]), [name for name, _ in tool.FAST_PATH_SCENARIOS])
        for records in parsed["traces"].values():
            self.assertEqual(records[0]["event"], "init")
            self.assertEqual(set(records[-1]["state"]), set(cfg["state_vars"]))
        self.assertEqual((cfg["module"], cfg["set_vars"], cfg["invariants"]), ("fast_path", ["active_rungs"],
                                                                                ["safety_inv"]))
        self.assertNotIn("passed_rungs", cfg["state_vars"])
        self.assertIn("run trace_5_Test = init", fv.generate_quint_trace_replay(parsed, cfg))

    def test_final_states_cover_escalation_and_earned_fast_path(self):
        final = {r["trace_id"]: r["state"] for r in _records()}
        self.assertEqual({k: (v["diff_mode"], v["blackbox_layer_b_required"]) for k, v in final.items()}, FINAL_MODES)
        self.assertTrue(all(v["blackbox_layer_a_required"] for v in final.values()))
        dup = final["duplicate_hook_clears_rungs_and_escalates"]
        self.assertEqual((dup["active_rungs"], dup["hook_evidence_ok"], dup["missing_required_hook_count"]),
                         ([], False, 1))
        events = {(r["event"], json.dumps(r.get("args", {}), sort_keys=True)) for r in _records()}
        for needle in ('"outcome": "fail"', '"outcome": "missing"', '"outcome": "duplicate"', '"status": "not_clean"',
                       '"status": "subflag_bad"', '"scope": "high_risk"', '"scope": "uncovered"', '"level": "bogus"'):
            self.assertTrue(any(needle in args for _, args in events), needle)

    def test_states_are_the_real_evaluate_verification_fast_path_outputs(self):
        records = {r["trace_id"]: r for r in _records() if r["seq"] == 7}
        earned = records["earned_fast_path_skips_layer_b"]["state"]
        real = fv.evaluate_verification_fast_path(
            enabled=True, rigor="standard", changed_files=["validators.py", "formal_verification.py"],
            pure_core_globs=["validators.py", "vocabulary.py", "formal_verification.py"],
            required_hooks=[{"name": "h1", "kind": "architecture", "optional": False},
                            {"name": "h2", "kind": "property_test", "optional": False}],
            hook_results=[{"name": "h1", "ok": True}, {"name": "h2", "ok": True}],
            layer_a_result={"ran": True, "ok": True, "scripts_ok": True},
            holdout_scenarios=[{"executable": True}, {"executable": True}])
        self.assertEqual({k: earned[k] for k in ("fast_path_enabled", "diff_mode", "blackbox_layer_a_required",
                                                 "blackbox_layer_b_required", "active_rungs")},
                         {k: real[k] for k in ("fast_path_enabled", "diff_mode", "blackbox_layer_a_required",
                                               "blackbox_layer_b_required", "active_rungs")})
        init = _records()[0]["state"]
        default = fv.evaluate_verification_fast_path()
        self.assertEqual((init["diff_mode"], init["fast_path_enabled"], init["blackbox_layer_b_required"]),
                         (default["diff_mode"], default["fast_path_enabled"], default["blackbox_layer_b_required"]))

    def test_forged_trace_differs_from_real_code_only_in_the_claimed_outputs(self):
        forged = [json.loads(line) for line in (FORMAL / "fast_path_invalid_trace.jsonl").read_text(
            encoding="utf-8").splitlines()]
        self.assertEqual(len(forged), 7)
        last = forged[-1]["state"]
        self.assertEqual((last["layer_a_status"], last["diff_mode"], last["blackbox_layer_b_required"]),
                         ("subflag_bad", "fast_path", False))
        cfg = _config()
        fv.parse_and_validate_trace("\n".join(json.dumps(r) for r in forged), allowed_events=cfg["event_actions"],
                                    state_vars=cfg["state_vars"])


class TestFastPathCliContract(unittest.TestCase):
    def _source(self, *argv: str, env: dict[str, str]) -> Any:
        with mock.patch.dict(os.environ, env):
            return tool._trace_source(tool.build_parser().parse_args(list(argv)))

    def test_ci_panel_trace_env_never_hijacks_the_fast_path_replay(self):
        panel = {**CLEAN_ENV, "FACTONIO_FORMAL_TRACE_JSONL": "/ci/panel_trace.jsonl"}
        self.assertEqual(self._source("--self-trace-fast-path", env=panel), "<self-trace-fast-path>")
        own = {**panel, "FACTONIO_FAST_PATH_TRACE_JSONL": "/ci/fast_path.jsonl"}
        self.assertEqual(self._source("--self-trace-fast-path", env=own), "/ci/fast_path.jsonl")
        self.assertEqual(self._source("--self-trace-panel", env=own), "/ci/panel_trace.jsonl")
        self.assertEqual(self._source("--trace", "t.jsonl", env=own), "t.jsonl")
        self.assertEqual(self._source(env=own), "/ci/panel_trace.jsonl")
        self.assertEqual(self._source("--self-trace-panel", env=CLEAN_ENV), "<self-trace-panel>")
        self.assertIsNone(self._source(env=CLEAN_ENV))

    def test_trace_sources_are_mutually_exclusive(self):
        for argv in (("--trace", "x.jsonl", "--self-trace-fast-path"), ("--self-trace-panel", "--self-trace-fast-path"),
                     ("--trace", "x.jsonl", "--self-trace-panel", "--self-trace-fast-path")):
            code, res = _run_tool("--config", CONFIG_REL, *argv, env=CLEAN_ENV)
            self.assertEqual(code, 2, (argv, res))
            self.assertIn("mutually exclusive", res["errors"][0])

    def test_emit_fast_path_trace_writes_the_real_traces(self):
        with tempfile.TemporaryDirectory(prefix="factonio-fast-path-") as tmp:
            out = Path(tmp) / "fast_path.jsonl"
            code, res = _run_tool("--emit-fast-path-trace", str(out), env=CLEAN_ENV)
            self.assertEqual((code, res["ok"], res["trace_count"], res["record_count"], res["module"]),
                             (0, True, 5, 46, "formal_verification.evaluate_verification_fast_path"), res)
            self.assertEqual(out.read_text(encoding="utf-8"), tool.emit_fast_path_traces())
            both = Path(tmp) / "panel.jsonl"
            code, _ = _run_tool("--emit-panel-trace", str(both), "--emit-fast-path-trace", str(out), env=CLEAN_ENV)
            self.assertEqual(code, 0)
            self.assertEqual(both.read_text(encoding="utf-8"), tool.emit_panel_traces())


@unittest.skipUnless(HAS_NPX, "npx (Node 22) is required to run Quint")
class TestFastPathQuint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="factonio-fast-path-")
        patcher = mock.patch.object(tempfile, "tempdir", self._tmp)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def test_model_check_and_real_traces_pass_under_the_ci_panel_env(self):
        panel = Path(self._tmp) / "panel_trace.jsonl"
        panel.write_text(tool.emit_panel_traces(), encoding="utf-8")
        code, res = _run_tool("--config", CONFIG_REL, "--self-trace-fast-path",
                              env={**CLEAN_ENV, "FACTONIO_FORMAL_TRACE_JSONL": str(panel)})
        self.assertEqual(code, 0, res)
        self.assertEqual((res["module"], res["model_check"]["ok"], res["model_check"]["invariants"]),
                         ("fast_path", True, ["safety_inv"]))
        tv = res["trace_validation"]
        self.assertEqual((tv["ok"], tv["trace_path"], tv["trace_count"], tv["record_count"]),
                         (True, "<self-trace-fast-path>", 5, 46))
        self.assertEqual([s["name"] for s in res["steps"]], ["parse", "typecheck", "run", "test"])

    def test_fast_path_env_override_is_replayed(self):
        out = Path(self._tmp) / "fast_path.jsonl"
        out.write_text(tool.emit_fast_path_traces(), encoding="utf-8")
        code, res = _run_tool("--config", CONFIG_REL, "--self-trace-fast-path", "--skip-model-check",
                              env={**CLEAN_ENV, "FACTONIO_FAST_PATH_TRACE_JSONL": str(out)})
        self.assertEqual((code, res["trace_validation"]["trace_path"]), (0, str(out)), res)
        panel = Path(self._tmp) / "panel.jsonl"
        panel.write_text(tool.emit_panel_traces(), encoding="utf-8")
        code, res = _run_tool("--config", CONFIG_REL, "--self-trace-fast-path", "--skip-model-check",
                              env={**CLEAN_ENV, "FACTONIO_FAST_PATH_TRACE_JSONL": str(panel)})
        self.assertEqual(code, 1, res)
        self.assertTrue(any("unknown event 'add_lane'" in e for e in res["errors"]), res["errors"])

    def test_negative_controls_and_non_vacuity_exit_one(self):
        code, res = _run_tool("--config", CONFIG_REL, "--spec", ".factonio/formal/fast_path_broken.qnt", "--module",
                              "fast_path_broken", env=CLEAN_ENV)
        self.assertEqual((code, res["model_check"]["exit_code"]), (1, 1), res)
        self.assertTrue(any("Invariant violated" in e for e in res["errors"]), res["errors"])
        code, res = _run_tool("--config", CONFIG_REL, "--skip-model-check", "--trace",
                              ".factonio/formal/fast_path_invalid_trace.jsonl", env=CLEAN_ENV)
        self.assertEqual((code, res["trace_validation"]["exit_code"]), (1, 1), res)
        self.assertTrue(any("QNT508" in e for e in res["errors"]), res["errors"])
        # The simulation genuinely reaches an earned Layer-B skip, so `safety_inv` is not vacuous.
        code, res = _run_tool("--config", CONFIG_REL, "--invariant", "never_skips_layer_b", env=CLEAN_ENV)
        self.assertEqual((code, res["model_check"]["exit_code"]), (1, 1), res)


class TestFastPathFormalDogfood(unittest.TestCase):
    def test_required_hook_probe_and_artifacts(self):
        from factonio.harness import validate_hooks, validate_sensitivity_probes

        manifest = _manifest()
        hook = {h["name"]: h for h in validate_hooks(manifest["hooks"])}["fast-path-formal"]
        self.assertEqual((hook["kind"], hook["optional"], hook["covers"], hook["sync_commit"], hook["trace_config"],
                          hook["timeout"]), ("formal_spec", False, ["formal_verification.py"], SYNC_COMMIT,
                                             CONFIG_REL, 600))
        self.assertEqual(hook["command"], f"python3 tools/formal_trace_check.py --config {CONFIG_REL} "
                                          "--self-trace-fast-path --json")
        self.assertIn("--max-steps 12", hook["bounds"])
        proof = hook["mutation_proof"]
        self.assertIn("fast_path_broken.qnt", proof["command"])
        self.assertEqual(proof["exit_code"], 1)
        probe = {p["name"]: p for p in validate_sensitivity_probes(manifest["sensitivity_probes"])}[
            "fast-path-trace-sensitivity"]
        self.assertIn("--self-trace-fast-path", probe["command"])
        self.assertIn("fast_path_invalid_trace.jsonl", probe["negative_command"])
        self.assertEqual(probe["exit_code"], 1)
        md = (PLUGIN_ROOT / ".factonio" / "verify.md").read_text(encoding="utf-8")
        self.assertIn("**fast-path-formal** (`formal_spec`, required)", md)
        self.assertIn(f"trace_config: `{CONFIG_REL}`", md)
        feature = {f["id"]: f for f in manifest["feature_map"]}["formal-verification"]
        self.assertIn(hook["command"], feature["commands"])
        self.assertIn(hook["command"], manifest["phases"]["drive"])
        for name in ARTIFACTS:
            self.assertTrue((FORMAL / name).is_file(), name)
            self.assertIn(name, " ".join(feature["scenarios"]))

    @unittest.skipUnless(HAS_NPX, "npx (Node 22) is required to run Quint")
    def test_committed_probe_and_mutation_proof_fail_for_real(self):
        from factonio.harness import prove_probe_sensitivity

        manifest = _manifest()
        probe = {p["name"]: p for p in manifest["sensitivity_probes"]}["fast-path-trace-sensitivity"]
        with mock.patch.dict(os.environ, CLEAN_ENV):
            res = prove_probe_sensitivity(str(PLUGIN_ROOT), command=probe["command"],
                                          negative_command=probe["negative_command"], timeout=probe["timeout"])
        self.assertTrue(res["sensitive"], res["errors"])
        self.assertEqual(res["negative_result"]["exit_code"], probe["exit_code"])
        proof = {h["name"]: h for h in manifest["hooks"]}["fast-path-formal"]["mutation_proof"]
        code, receipt = _run_tool(*proof["command"].split()[2:-1], env=CLEAN_ENV)
        self.assertEqual((code, receipt["model_check"]["ok"]), (proof["exit_code"], False), receipt)

    def test_formal_verification_py_is_in_sync_with_the_model(self):
        proc = subprocess.run(["git", "--no-optional-locks", "cat-file", "-e", f"{SYNC_COMMIT}^{{commit}}"],
                              cwd=PLUGIN_ROOT, capture_output=True, check=False)
        if proc.returncode != 0:
            self.skipTest("sync_commit is not in this checkout's history (shallow clone)")
        diff = subprocess.run(["git", "--no-optional-locks", "diff", "--name-only", SYNC_COMMIT, "--",
                               "formal_verification.py"], cwd=PLUGIN_ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(diff.stdout.strip(), "")

    def test_changing_formal_verification_py_without_bumping_sync_commit_fails_closed(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _copy_tracked_checkout(PLUGIN_ROOT, home / "dogfood" / "factonio")
            if subprocess.run(["git", "cat-file", "-e", f"{SYNC_COMMIT}^{{commit}}"], cwd=repo,
                              capture_output=True, check=False).returncode != 0:
                self.skipTest("sync_commit is not in this checkout's history (shallow clone)")
            base = _git(repo, "rev-parse", "HEAD")
            self.assertEqual(check_harness(str(repo))["formal_invariants"]["stale_formal_specs"], [])
            with (repo / "formal_verification.py").open("a", encoding="utf-8") as fh:
                fh.write("\n# fast-path behavior drift without a model update\n")
            _commit_all(repo, "drift formal_verification.py")
            chk = check_harness(str(repo), base_ref=base)
            self.assertFalse(chk["valid"])
            self.assertEqual([s["name"] for s in chk["formal_invariants"]["stale_formal_specs"]], ["fast-path-formal"])
            self.assertTrue(any("Stale required formal_spec 'fast-path-formal'" in e for e in chk["errors"]))
            audit = audit_harness(str(repo))
            self.assertTrue(audit["drifted"])
            self.assertEqual([s["name"] for s in audit["stale_formal_specs"]], ["fast-path-formal"])


if __name__ == "__main__":
    unittest.main()
