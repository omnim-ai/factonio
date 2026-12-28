"""An interrupted negative control is not evidence that the check detected a fault."""

import json
import signal
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _formal, _git, _make_repo, _write, approval_stub, harness_cli

SIGNALLED = "kill -TERM $$"  # the captured shell signals itself, so the host sees -15, not a shell-encoded 143


class TestHarnessSignalExits(unittest.TestCase):
    def test_interrupted_negative_control_is_unrunnable(self):
        with isolated_hermes_home() as home:
            repo = home / "probe"
            repo.mkdir()
            status, out, err = harness_cli()(
                "harness", "prove-sensitivity", str(repo), "--cmd", "true",
                "--negative-cmd", "exec python3 -c 'import signal; signal.raise_signal(signal.SIGTERM)'", "--json",
            )
            report = json.loads(out)
            self.assertTrue(report["positive_result"]["ok"], err)
            negative = report["negative_result"]
            self.assertEqual((negative["exit_code"], negative["timed_out"]), (-signal.SIGTERM, False))
            self.assertFalse(report["sensitive"], "SIGTERM was credited as fault detection")
            self.assertEqual((status, report["ok"], report["unrunnable"], report["vacuous"]), (1, False, True, False))
            self.assertTrue(report["errors"])

    def test_every_decision_separates_interrupted_from_completed_runs(self):
        from factonio.harness.prove import mutation_proof_error, red_failure_error, sensitivity_verdict

        could_not_run = [(code, False) for code in (-1, -signal.SIGKILL, -signal.SIGTERM, 126, 127, None)]
        cases = [(run, "could not run", True) for run in could_not_run]
        cases += [((code, True), "timed out", True) for code in (None, -signal.SIGKILL, 0, 1)]
        cases += [((0, False), "zero", False)]
        cases += [((code, False), None, False) for code in (1, 2, 125, 128, 143, 255)]
        zero = {"mutation": "vacuous proof", "sensitivity": "vacuous probe", "red": "already passes at the base"}
        for (code, timed_out), why, unrunnable in cases:
            run = {"ok": False, "exit_code": code, "timed_out": timed_out}
            verdict = sensitivity_verdict({"ok": True, "exit_code": 0, "timed_out": False}, run)
            errors = {"mutation": mutation_proof_error("model", run), "red": red_failure_error(run),
                      "sensitivity": "; ".join(verdict["errors"]) or None}
            for decision, error in errors.items():
                with self.subTest(decision=decision, exit_code=code, timed_out=timed_out):
                    if why is None:
                        self.assertIsNone(error)
                    else:
                        self.assertIn(zero[decision] if why == "zero" else why, error or "")
                        self.assertIn(f"exit {code}" if why == "could not run" else "", error or "")
            with self.subTest(exit_code=code, timed_out=timed_out):
                self.assertEqual((verdict["ok"], verdict["unrunnable"], verdict["vacuous"]),
                                 (why is None, unrunnable, why == "zero"))

    def test_red_proof_needs_a_completed_base_failure(self):
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "current-only", "")
            for failure, code, proven in ((SIGNALLED, -signal.SIGTERM, False), ("exit 1", 1, True),
                                          ("exit 143", 143, True)):
                with self.subTest(failure=failure):
                    status, out, err = harness_cli()("harness", "prove-red", str(repo), "--base", "HEAD", "--cmd",
                                                     f"test -e current-only || {failure}", "--json")
                    report = json.loads(out)
                    self.assertTrue(report["head_result"]["ok"], err)
                    base = report["base_result"]
                    self.assertEqual((base["exit_code"], base["timed_out"]), (code, False))
                    self.assertEqual((status, report["ok"], report["red_proven"], report["worktree_removed"]),
                                     (0 if proven else 1, proven, proven, True))
                    self.assertEqual(bool(report["errors"]), not proven)

    def test_signalled_proof_run_stamps_nothing_and_keeps_the_saved_harness(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home, approval_stub():
            repo = _make_repo(home)
            hook = _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD"))
            probe = {"name": "probe", "command": "true", "negative_command": "exit 143"}
            saved = repo / ".factonio" / "harness.json"

            def prove(mutation: str, negative: str) -> dict[str, Any]:
                return bootstrap_verify_harness(
                    str(repo), hooks=[{**hook, "mutation_proof": {"command": mutation}}], force=True, prove=True,
                    sensitivity_probes=[{**probe, "negative_command": negative}])

            proven = prove("exit 3", "exit 143")
            self.assertTrue(proven["ok"], proven.get("error"))
            manifest = json.loads(saved.read_text(encoding="utf-8"))
            self.assertEqual((manifest["hooks"][0]["mutation_proof"]["exit_code"],
                              manifest["sensitivity_probes"][0]["exit_code"]), (3, 143))
            before = {p: p.read_bytes() for p in saved.parent.iterdir()}
            for commands, signalled, completed in (((SIGNALLED, "exit 143"), "mutation_proofs", "sensitivity_proofs"),
                                                   (("exit 3", SIGNALLED), "sensitivity_proofs", "mutation_proofs")):
                with self.subTest(signalled=signalled):
                    res = prove(*commands)
                    proof = res["proof"]
                    self.assertEqual((res["ok"], res["written"], res["rolled_back"]), (False, False, True))
                    self.assertEqual([(r["ok"], r["exit_code"]) for r in proof[signalled]],
                                     [(False, -signal.SIGTERM)])
                    self.assertEqual([r["ok"] for r in proof[completed]], [True])
                    self.assertEqual(proof["errors"], [proof[signalled][0]["error"]])
                    self.assertIn("could not run (exit -15)", proof["errors"][0])
                    self.assertNotIn("verified_at", json.dumps(res["manifest"]))
                    self.assertEqual({p: p.read_bytes() for p in saved.parent.iterdir()}, before)
