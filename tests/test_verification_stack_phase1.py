"""Verification Stack Phase 1: schema v2 deprecation, fail-closed `formal_spec`, CQS, prove-red, mutation proofs."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_verify_harness import (
    TestSurfaces,
    _commit_all,
    _formal,
    _git,
    _index_fingerprint,
    _make_repo,
    _write,
)

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))


def _cli(*argv: str) -> tuple[int, str, str]:
    return TestSurfaces()._cli()(*argv)


def _rewrite_manifest(checkout: Path, /, **changes: Any) -> dict[str, Any]:
    path = checkout / ".factonio" / "harness.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(changes)
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _v1_harness(repo: Path) -> str:
    """Commit a schema v1 harness (`invariant` hooks, one with legacy `covers`) and return its commit."""
    from factonio.harness import bootstrap_verify_harness

    bootstrap_verify_harness(str(repo), hooks=[
        {"name": "lint", "kind": "static_check", "command": "true"},
        {"name": "model", "kind": "static_check", "command": "true"},
        {"name": "extra", "kind": "custom", "command": "true", "optional": True},
    ])
    manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
    manifest["schema_version"] = 1
    manifest["hooks"][0]["kind"] = "invariant"
    manifest["hooks"][1].update(kind="invariant", covers=["api/**"], sync_commit="HEAD")
    _rewrite_manifest(repo, **manifest)
    return _commit_all(repo, "v1 harness")


class TestSchemaV1FailsClosed(unittest.TestCase):
    """Decision d_878d99b03add: live schema v1 manifests and `invariant` hooks fail closed with a migration error."""

    def test_live_v1_manifest_fails_check_audit_hooks_init_and_summary(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _v1_harness(repo)
            info = harness.discover_harness(repo)
            self.assertIn("schema_version 1 is deprecated", info["schema_error"])
            chk = harness.check_harness(str(repo), run_doctor=True, run_hooks=True, run_cqs=True)
            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any("schema_version 1 is deprecated" in e and "schema_version: 2" in e for e in chk["errors"]))
            self.assertTrue(any("'invariant' is deprecated in schema v2" in e for e in chk["errors"]))
            self.assertIsNone(chk["doctor"])
            self.assertIsNone(chk["hook_results"])
            self.assertIn("Skipped Doctor commands, hooks and CQS checks: harness.json is malformed", chk["warnings"])
            self.assertEqual(harness.classify_harness_drift(None, chk)["classification"], "harness_gap")
            audit = harness.audit_harness(str(repo))
            self.assertEqual((audit["drifted"], audit["drift_classification"]["classification"]), (True, "harness_gap"))
            with self.assertRaisesRegex(ValueError, "deprecated"):
                harness.run_harness_hooks(repo)
            with self.assertRaisesRegex(ValueError, "Refusing to regenerate over a deprecated harness"):
                harness.bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(harness.summarize_harness_readonly(repo)["has_manifest_error"])
            code, out, _ = _cli("harness", "check", str(repo), "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["valid"])

    def test_verify_md_only_invariant_hook_fails_closed(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
            (repo / ".factonio" / "harness.json").unlink()
            md = repo / ".factonio" / "verify.md"
            md.write_text(md.read_text(encoding="utf-8").replace("(`static_check`, required)", "(`invariant`, required)"),
                          encoding="utf-8")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertFalse(chk["valid"])
            self.assertTrue(any(e.startswith("verify.md hooks invalid:") and "deprecated" in e for e in chk["errors"]))


class TestV1BaseToV2HeadTransition(unittest.TestCase):
    """A committed v1 base is read cleanly by gate-loosening comparison against the live v2 harness."""

    def _migrate(self, repo: Path) -> dict[str, Any]:
        manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        manifest["schema_version"] = 2
        manifest["hooks"][0]["kind"] = "static_check"
        manifest["hooks"][1] = {"name": "model", "kind": "architecture", "command": "true", "optional": False}
        return _rewrite_manifest(repo, **manifest)

    def test_migration_is_clean_but_dropped_or_downgraded_gates_still_fail(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            v1 = _v1_harness(repo)
            self._migrate(repo)
            gate = detect_harness_gate_loosening(repo, v1)
            self.assertEqual((gate["checked"], gate["loosened"], gate["findings"]), (True, False, []))
            chk = check_harness(str(repo), base_ref=v1, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            _commit_all(repo, "migrate to schema v2")
            chk = check_harness(str(repo), base_ref=v1, run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(audit_harness(str(repo), base_ref=v1)["gate_loosening"]["loosened"])
            code, out, _ = _cli("harness", "check", str(repo), "--base", v1, "--json")
            self.assertEqual(code, 0, out)

            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            for label, mutate in (
                ("removed", lambda m: m["hooks"].pop(0)),
                ("downgraded", lambda m: m["hooks"][1].update(optional=True)),
                ("doctor dropped", lambda m: m["phases"]["doctor"].pop(0)),
            ):
                with self.subTest(label=label):
                    changed = json.loads(json.dumps(manifest))
                    mutate(changed)
                    _rewrite_manifest(repo, **changed)
                    chk = check_harness(str(repo), base_ref=v1)
                    self.assertFalse(chk["valid"])
                    self.assertTrue(chk["gate_loosening"]["loosened"])
                    self.assertTrue(audit_harness(str(repo), base_ref=v1)["gate_loosening"]["loosened"])
            _rewrite_manifest(repo, **manifest)


class TestFormalSpecGateLoosening(unittest.TestCase):
    def test_dropping_covers_or_changing_kind_is_loosening(self):
        from factonio.harness import bootstrap_verify_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**", "svc/**"], sync, optional=True)])
            _commit_all(repo, "harness")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            for label, hook in (
                ("dropped glob", {**manifest["hooks"][0], "covers": ["api/**"]}),
                ("kind changed", {"name": "model", "kind": "static_check", "command": "true", "optional": True}),
            ):
                with self.subTest(label=label):
                    _rewrite_manifest(repo, hooks=[hook])
                    gate = detect_harness_gate_loosening(repo)
                    self.assertEqual(gate["loosened_formal_hooks"], ["model"])
                    self.assertFalse(check_harness(str(repo))["valid"])
            _rewrite_manifest(repo, hooks=[{**manifest["hooks"][0], "covers": ["api/**", "svc/**", "tests/**"]}])
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])


class TestCheckFormalSpecsAtCommit(unittest.TestCase):
    def test_read_only_commit_targeted_gate(self):
        from factonio.harness import bootstrap_verify_harness, check_formal_specs_at_commit

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            none = check_formal_specs_at_commit(repo, "HEAD")
            self.assertEqual((none["checked"], none["blocking"], none["findings"]), (True, False, []))
            sync = _git(repo, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(repo), hooks=[
                _formal("api-model", ["api/**"], sync),
                _formal("cli-model", ["svc/**"], sync, optional=True),
            ])
            clean_sha = _commit_all(repo, "harness")
            clean = check_formal_specs_at_commit(repo, clean_sha)
            self.assertEqual((clean["ok"], clean["blocking"], clean["head_sha"]), (True, False, clean_sha))
            self.assertEqual(clean["formal_specs"], ["api-model"])

            _write(repo, "svc/cli.py", "# optional drift\n")
            optional_only = _commit_all(repo, "touch svc")
            self.assertFalse(check_formal_specs_at_commit(repo, optional_only)["blocking"])
            _write(repo, "api/server.py", "# drift\n")
            stale_sha = _commit_all(repo, "touch api")
            _write(repo, "api/server.py", "# uncommitted, ignored at a commit\n")
            before_status = _git(repo, "status", "--porcelain")  # also refreshes the stat cache before fingerprinting
            before_index = _index_fingerprint(repo)
            stale = check_formal_specs_at_commit(repo, stale_sha)
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)
            self.assertTrue(stale["blocking"])
            self.assertEqual(stale["stale_formal_specs"][0]["changed_files"], ["api/server.py"])
            self.assertFalse(check_formal_specs_at_commit(repo, clean_sha)["blocking"])

            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            for label, hook, key in (
                ("dead covers", _formal("api-model", ["nope/**"], stale_sha), "dead_cover_globs"),
                ("unresolved", _formal("api-model", ["api/**"], "ab" * 20), "unresolved_sync_commits"),
                ("invalid", {**_formal("api-model", ["api/**"], stale_sha), "bounds": None}, None),
            ):
                with self.subTest(label=label):
                    _rewrite_manifest(repo, hooks=[hook, manifest["hooks"][1]])
                    sha = _commit_all(repo, label)
                    res = check_formal_specs_at_commit(repo, sha)
                    self.assertTrue(res["blocking"], res)
                    if key:
                        self.assertTrue(res[key])
            with self.assertRaises(ValueError):
                check_formal_specs_at_commit(repo, "f" * 40)
            with self.assertRaises(ValueError):
                check_formal_specs_at_commit(repo, "--output=x")


class TestPrGateFormalSpecGate(unittest.TestCase):
    def test_stale_required_formal_spec_at_pr_head_is_tier3_blocker(self):
        from factonio.harness import bootstrap_verify_harness
        from factonio.repos import add_repo, inspect_pr_gate
        from tests.test_pr_gate_and_git import FakeGh, _git_env, _make_origin, _pr

        with isolated_hermes_home() as home, _git_env():
            _, local, _ = _make_origin(home)
            add_repo("acme/sample", local_path=str(local), clone=False, inspect_remote=False)
            sync = _git(local, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(local), hooks=[_formal("model", ["a.txt"], sync)])
            clean = _commit_all(local, "harness")
            (local / "a.txt").write_text("changed\n", encoding="utf-8")
            stale = _commit_all(local, "touch a.txt")

            def gate(head: str, **fields: Any) -> dict[str, Any]:
                with mock.patch("factonio.repos._run_gh", FakeGh(_pr(headRefOid=head, **fields))):
                    return inspect_pr_gate("acme/sample", 12, check_trunk_drift=False, record_trail=False)

            ok = gate(clean)
            self.assertTrue(ok["ready_to_merge"], ok["blockers"])
            self.assertEqual((ok["formal_spec_gate"]["checked"], ok["formal_spec_gate"]["blocking"]), (True, False))
            bad = gate(stale)
            self.assertFalse(bad["ready_to_merge"])
            self.assertEqual(bad["blocker_tier"], 3)
            self.assertTrue(any(b.startswith("formal_spec gate: Stale required formal_spec 'model'")
                                for b in bad["blocker_tiers"]["3"]))
            self.assertTrue(bad["formal_spec_gate"]["blocking"])
            self.assertIsNone(gate("b" * 40)["formal_spec_gate"])  # head not in the local checkout
            self.assertIsNone(gate(stale, state="MERGED")["formal_spec_gate"])


class TestCqsChecks(unittest.TestCase):
    """`read_only: true` feature commands must be pure, repeatable queries."""

    def _repo(self, home: Path, commands: list[str], **extra: Any) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, ".gitignore", "build/\n")
        bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
        manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        manifest["feature_map"].append({"id": "queries", "surface": "CLI", "paths": ["svc/**"], "read_only": True,
                                        "commands": commands, **extra})
        _rewrite_manifest(repo, **manifest)
        _commit_all(repo, "harness")
        return repo

    def test_pure_queries_pass_and_violations_fail_closed(self):
        from factonio.harness import check_harness, run_cqs_checks

        cases = (
            ("pure", ["git log -1 --format=%H", "cat svc/cli.py"], {}, None),
            ("writes tracked file", ["echo x >> svc/cli.py"], {}, "svc/cli.py"),
            ("creates untracked file", ["touch new.txt"], {}, "new.txt"),
            ("touches index", ["git update-index --chmod=+x svc/cli.py"], {}, "git index"),
            ("diverges", ["date +%s%N"], {}, "different exit codes or output"),
            ("fails", ["exit 3"], {}, "exited 3"),
            ("ignored write unwatched", ["mkdir -p build && echo x > build/out.txt"], {}, None),
            ("ignored write watched", ["mkdir -p build && date +%N > build/out.txt; true"],
             {"watch_paths": ["build/**"]}, "build/out.txt"),
        )
        for label, commands, extra, reason in cases:
            with self.subTest(label=label), isolated_hermes_home() as home:
                repo = self._repo(home, commands, **extra)
                res = run_cqs_checks(repo)
                self.assertEqual(res["ran"], len(commands))
                if reason is None:
                    self.assertTrue(res["ok"], res["errors"])
                    continue
                self.assertFalse(res["ok"])
                self.assertTrue(any(reason in e for e in res["errors"]), res["errors"])
                chk = check_harness(str(repo), run_cqs=True)
                self.assertEqual((chk["valid"], chk["cqs_results"]["ok"]), (False, False))
        with isolated_hermes_home() as home:
            repo = self._repo(home, ["git --no-optional-locks status --porcelain"])
            chk = check_harness(str(repo), run_cqs=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["cqs_results"]["passed"], 1)
            self.assertIsNone(check_harness(str(repo))["cqs_results"])
            code, out, _ = _cli("harness", "check", str(repo), "--run-cqs")
            self.assertEqual(code, 0, out)
            self.assertIn("CQS: [OK  ] queries: git --no-optional-locks status --porcelain", out)

    def test_cli_and_tool_fail_on_mutation(self):
        from factonio.agent_tools import register_tools
        from tests.test_verify_harness import _FakeCtx

        with isolated_hermes_home() as home:
            repo = self._repo(home, ["touch stray.txt"])
            code, out, _ = _cli("harness", "check", str(repo), "--run-cqs", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["cqs_results"]["ok"])
            (repo / "stray.txt").unlink()
            ctx = _FakeCtx()
            register_tools(ctx)
            res = json.loads(ctx.tools["factonio_bootstrap_verify"]["handler"](
                {"action": "check", "repo": str(repo), "run_cqs": True}))
            self.assertFalse(res["valid"])

    def test_feature_map_read_only_validation(self):
        from factonio.harness import _feature_map_errors

        base = {"id": "f", "paths": ["a/**"]}
        bad = [
            {**base, "read_only": "yes"},
            {**base, "read_only": True},
            {**base, "read_only": True, "commands": []},
            {**base, "read_only": True, "commands": [" "]},
            {**base, "commands": ["true"], "watch_paths": ["a/**"]},
            {**base, "read_only": True, "commands": ["true"], "watch_paths": ["../x"]},
            {**base, "read_only": True, "commands": ["true"], "watch_paths": []},
        ]
        for feat in bad:
            with self.subTest(feat=feat):
                self.assertTrue(_feature_map_errors([feat]))
        self.assertEqual(_feature_map_errors([{**base, "read_only": True, "commands": ["true"],
                                               "watch_paths": ["build/**"]}, {**base, "id": "g", "read_only": False}]), [])


class TestProveRedBeforeGreen(unittest.TestCase):
    def _repo(self, home: Path) -> tuple[Path, str]:
        repo = _make_repo(home)
        _write(repo, "feature.txt", "old\n")
        base = _commit_all(repo, "base behavior")
        _write(repo, "feature.txt", "new\n")
        _write(repo, "check.sh", "grep -q new feature.txt\n")
        _commit_all(repo, "fix + regression test")
        return repo, base

    def _worktrees(self, repo: Path) -> int:
        return _git(repo, "worktree", "list", "--porcelain").count("worktree ")

    def test_red_proof_requires_green_head_and_real_base_failure(self):
        from factonio.harness import prove_red_before_green

        with isolated_hermes_home() as home:
            repo, base = self._repo(home)
            res = prove_red_before_green(str(repo), base_ref=base, command="sh check.sh", test_files=["check.sh"])
            self.assertTrue(res["red_proven"], res["errors"])
            self.assertEqual((res["ok"], res["base_result"]["exit_code"], res["worktree_removed"]), (True, 1, True))
            self.assertEqual(res["test_files"], ["check.sh"])

            # Without the overlay the base lacks check.sh and falls through to a missing tool (exit 127).
            missing = prove_red_before_green(str(repo), base_ref=base,
                                             command="test -f check.sh && sh check.sh || factonio-missing-tool-xyz")
            self.assertFalse(missing["red_proven"])
            self.assertIn("could not run", " ".join(missing["errors"]))
            vacuous = prove_red_before_green(str(repo), base_ref=base, command="true")
            self.assertIn("already passes at the base", " ".join(vacuous["errors"]))
            red_head = prove_red_before_green(str(repo), base_ref=base, command="exit 1")
            self.assertIsNone(red_head["base_result"])
            self.assertIn("does not pass on the current checkout", " ".join(red_head["errors"]))
            slow = prove_red_before_green(str(repo), base_ref=base, command="test -f check.sh || sleep 5", timeout=1)
            self.assertIn("timed out", " ".join(slow["errors"]))
            self.assertEqual(self._worktrees(repo), 1)
            self.assertEqual(_git(repo, "status", "--porcelain"), "")

            for bad in (["../x"], ["missing.sh"], ["*.sh"], ["api"], "check.sh"):
                with self.subTest(test_files=bad), self.assertRaises(ValueError):
                    prove_red_before_green(str(repo), base_ref=base, command="true", test_files=bad)  # type: ignore[arg-type]
            os.symlink("check.sh", repo / "link.sh")
            with self.assertRaises(ValueError):
                prove_red_before_green(str(repo), base_ref=base, command="true", test_files=["link.sh"])
            for kwargs in ({"base_ref": "no-such-ref"}, {"base_ref": "-x"}, {"base_ref": base, "timeout": 0}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    prove_red_before_green(str(repo), **{"command": "true", **kwargs})

    def test_cli_and_tool(self):
        from factonio.agent_tools import register_tools
        from tests.test_verify_harness import _FakeCtx

        with isolated_hermes_home() as home:
            repo, base = self._repo(home)
            code, out, _ = _cli("harness", "prove-red", str(repo), "--base", base, "--cmd", "sh check.sh",
                                "--test-file", "check.sh", "--json")
            self.assertEqual(code, 0, out)
            self.assertTrue(json.loads(out)["red_proven"])
            code, out, _ = _cli("harness", "prove-red", str(repo), "--base", base, "--cmd", "true")
            self.assertEqual(code, 1)
            self.assertIn("NOT PROVEN", out)
            code, _, err = _cli("harness", "prove-red", str(repo), "--cmd", "true")
            self.assertEqual(code, 1)
            ctx = _FakeCtx()
            register_tools(ctx)
            res = json.loads(ctx.tools["factonio_bootstrap_verify"]["handler"](
                {"action": "prove-red", "repo": str(repo), "base_ref": base, "cmd": "sh check.sh",
                 "test_files": ["check.sh"]}))
            self.assertTrue(res["red_proven"], res)
            self.assertEqual(self._worktrees(repo), 1)


class TestMutationProof(unittest.TestCase):
    def test_init_prove_runs_mutation_proofs_and_records_receipts(self):
        from factonio.harness import bootstrap_verify_harness, check_harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            hook = _formal("model", ["api/**"], sync)
            res = bootstrap_verify_harness(str(repo), hooks=[hook], prove=True)
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual([m["exit_code"] for m in res["proof"]["mutation_proofs"]], [3])
            saved = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))["hooks"][0]
            self.assertEqual({k: saved["mutation_proof"][k] for k in ("command", "verified_commit", "exit_code")},
                             {"command": "exit 3", "verified_commit": sync, "exit_code": 3})
            self.assertTrue(saved["mutation_proof"]["verified_at"])
            self.assertIn("mutation_proof: `exit 3`", (repo / ".factonio" / "verify.md").read_text(encoding="utf-8"))
            _commit_all(repo, "proven harness")
            self.assertTrue(check_harness(str(repo))["valid"])

            before = {p: p.read_bytes() for p in (repo / ".factonio").iterdir()}
            for command, why in (("true", "vacuous proof"), ("exit 127", "could not run"), ("exit 126", "could not run")):
                with self.subTest(command=command):
                    bad = {**hook, "mutation_proof": {"command": command}}
                    res = bootstrap_verify_harness(str(repo), hooks=[bad], force=True, prove=True)
                    self.assertEqual((res["ok"], res["written"], res["rolled_back"]), (False, False, True))
                    self.assertIn(why, res["error"])
                    self.assertEqual({p: p.read_bytes() for p in (repo / ".factonio").iterdir()}, before)
            rows = [r for r in query_decisions(phase="harness") if r.get("result") == "proof_failed"]
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["evidence"]["proof"]["failed_mutation_proofs"], ["model"])

            dry = bootstrap_verify_harness(str(repo), hooks=[hook], dry_run=True, prove=True)
            self.assertTrue(dry["ok"])
            self.assertIn('"verified_commit"', dry["harness_json_content"])


class TestFixRound1Regressions(unittest.TestCase):
    """Panel vp_1a0a04d332: raw-byte CQS digests, post-run scan truncation, post-execution formal_spec staleness,
    verify.md deprecated hooks on regeneration, and prove-red `.git` overlay / prune ordering."""

    def _cqs_repo(self, home: Path, commands: list[str], **extra: Any) -> Path:
        return TestCqsChecks()._repo(home, commands, **extra)

    def test_cqs_hashes_raw_bytes(self):
        from factonio.harness import run_cqs_checks

        for label, first, second in (
            ("crlf vs lf stdout", r"x\r\n", r"x\n"),
            ("invalid utf-8 stdout", r"\377", r"\376"),
            ("invalid utf-8 stderr", r"\377", r"\376"),
        ):
            with self.subTest(label=label), isolated_hermes_home() as home:
                flag = home / "cqs-flag"
                redirect = " >&2" if "stderr" in label else ""
                cmd = (f"if [ -e '{flag}' ]; then printf '{second}'{redirect}; "
                       f"else : > '{flag}'; printf '{first}'{redirect}; fi")
                res = run_cqs_checks(self._cqs_repo(home, [cmd]))
                self.assertFalse(res["ok"])
                self.assertTrue(res["results"][0]["output_diverged"])
                runs = res["results"][0]["runs"]
                self.assertNotEqual(runs[0]["stdout_sha256"] + runs[0]["stderr_sha256"],
                                    runs[1]["stdout_sha256"] + runs[1]["stderr_sha256"])

    def test_cqs_fails_closed_on_post_run_scan_truncation(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = self._cqs_repo(home, ["mkdir -p build && for i in $(seq 1 40); do : > build/f$i; done"],
                                  watch_paths=["**/*.lock"])
            with mock.patch.object(harness, "_MAX_LIVE_SCAN", 20):
                self.assertFalse(harness._snapshot_cqs_state(repo, ["**/*.lock"], True)["truncated"])
                res = harness.run_cqs_checks(repo)
            self.assertFalse(res["ok"])
            self.assertTrue(any("watch_paths scan exceeded 20 entries" in e for e in res["errors"]), res["errors"])

    def test_doctor_editing_covered_file_makes_required_formal_spec_stale(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD"))])
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            manifest["phases"]["doctor"] = ["echo '# drift' >> api/server.py"]
            _rewrite_manifest(repo, **manifest)
            _commit_all(repo, "harness")
            self.assertTrue(check_harness(str(repo))["valid"])
            chk = check_harness(str(repo), run_doctor=True)
            self.assertTrue(chk["doctor"]["ok"])
            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any("Stale required formal_spec 'model'" in e for e in chk["errors"]), chk["errors"])
            self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "stale")
            self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"], ["api/server.py"])

    def test_regeneration_refuses_deprecated_verify_md_hooks(self):
        from factonio.harness import bootstrap_verify_harness

        for mode in ("verify_md_only", "hybrid"):
            for kwargs in ({"force": True}, {"dry_run": True}):
                with self.subTest(mode=mode, **kwargs), isolated_hermes_home() as home:
                    repo = _make_repo(home)
                    bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check",
                                                                "command": "true"}])
                    hjson = repo / ".factonio" / "harness.json"
                    if mode == "verify_md_only":
                        hjson.unlink()
                    else:
                        manifest = json.loads(hjson.read_text(encoding="utf-8"))
                        manifest.pop("hooks")
                        hjson.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                    md = repo / ".factonio" / "verify.md"
                    md.write_text(md.read_text(encoding="utf-8").replace("(`static_check`, required)",
                                                                         "(`invariant`, required)"), encoding="utf-8")
                    before = {p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}
                    with self.assertRaisesRegex(ValueError, "Refusing to regenerate over a deprecated harness"):
                        bootstrap_verify_harness(str(repo), **kwargs)
                    self.assertEqual({p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}, before)

    def test_prove_red_rejects_git_overlay_from_linked_worktree(self):
        from factonio.harness import prove_red_before_green

        with isolated_hermes_home() as home:
            repo, base = TestProveRedBeforeGreen()._repo(home)
            linked = home / "linked"
            _git(repo, "worktree", "add", "-q", str(linked), "HEAD")
            self.assertTrue((linked / ".git").is_file())
            for bad in ([".git"], [".git/config"]):
                with self.subTest(test_files=bad), self.assertRaisesRegex(ValueError, "git metadata"):
                    prove_red_before_green(str(linked), base_ref=base, command="sh check.sh", test_files=bad)
            res = prove_red_before_green(str(linked), base_ref=base, command="sh check.sh", test_files=["check.sh"])
            self.assertTrue(res["red_proven"], res["errors"])
            self.assertEqual(_git(repo, "worktree", "list", "--porcelain").count("worktree "), 2)

    def test_prove_red_prunes_after_failed_worktree_remove(self):
        from factonio import harness

        real_run_git = harness.run_git

        def failing_remove(args: list[str], **kwargs: Any) -> Any:
            if args[:2] == ["worktree", "remove"]:
                return real_run_git(["rev-parse", "--verify", "no-such-ref-xyz"], **kwargs)
            return real_run_git(args, **kwargs)

        with isolated_hermes_home() as home:
            repo, base = TestProveRedBeforeGreen()._repo(home)
            with mock.patch.object(harness, "run_git", failing_remove):
                res = harness.prove_red_before_green(str(repo), base_ref=base, command="sh check.sh",
                                                     test_files=["check.sh"])
            self.assertTrue(res["red_proven"], res["errors"])
            self.assertTrue(res["worktree_removed"])
            listing = _git(repo, "worktree", "list", "--porcelain")
            self.assertEqual(listing.count("worktree "), 1, listing)
            self.assertNotIn("prunable", listing)


class TestFixRound2Regressions(unittest.TestCase):
    """Panel vp_6a811fdb2f: CQS inventory truncation, full `.factonio/` rollback on failed `init --prove`, and
    `formal_spec` freshness of covered files hidden by `assume-unchanged` / `skip-worktree`."""

    def test_cqs_fails_closed_when_repo_inventory_is_truncated(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = TestCqsChecks()._repo(home, ["printf q > z-target.txt"])
            for i in range(4005):
                (repo / f"a{i:04d}.txt").write_bytes(b"")
            _write(repo, "z-target.txt", "orig\n")
            _commit_all(repo, "many files")
            (repo / "z-target.txt").write_text("dirty\n", encoding="utf-8")
            snap = harness._snapshot_cqs_state(repo, [], True)
            self.assertTrue(snap["inventory_truncated"])
            self.assertNotIn("z-target.txt", snap["files"])
            res = harness.run_cqs_checks(repo)
            self.assertFalse(res["ok"])
            self.assertEqual(res["results"][0]["state_changes"], {"run_1": [], "run_2": []})
            self.assertTrue(any("repository inventory exceeded 4000 files" in e for e in res["errors"]), res["errors"])
            chk = harness.check_harness(str(repo), run_cqs=True)
            self.assertFalse(chk["valid"])

    def _tree(self, top: Path) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            for name in [*dirnames, *filenames]:
                path = Path(dirpath) / name
                rel = path.relative_to(top).as_posix()
                if path.is_symlink():
                    out[rel] = ("link", os.readlink(path))
                elif path.is_dir():
                    out[rel] = ("dir",)
                else:
                    out[rel] = ("file", path.read_bytes())
        return out

    def test_failed_prove_restores_entire_factonio_tree(self):
        from factonio.harness import bootstrap_verify_harness

        mutate = ("printf corrupted > .factonio/model.cfg; rm -f .factonio/keep.txt; mkdir -p .factonio/new/sub; "
                  ": > .factonio/new/sub/x; rm -f .factonio/link; ln -s elsewhere .factonio/link; ")
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            hook = _formal("model", ["api/**"], sync)
            self.assertTrue(bootstrap_verify_harness(str(repo), hooks=[hook], prove=True)["ok"])
            hdir = repo / ".factonio"
            (hdir / "model.cfg").write_bytes(b"model v1\n\x00\xff")
            (hdir / "keep.txt").write_text("keep\n", encoding="utf-8")
            (hdir / "specs").mkdir()
            (hdir / "specs" / "a.tla").write_text("---- MODULE a ----\n", encoding="utf-8")
            os.symlink("model.cfg", hdir / "link")
            before = self._tree(hdir)
            for label, tail, timeout in (("vacuous", "exit 0", None), ("unrunnable", "exit 127", None),
                                         ("timed out", "sleep 5", 1)):
                with self.subTest(proof=label):
                    bad = {**hook, "mutation_proof": {"command": mutate + tail}}
                    if timeout:
                        bad["timeout"] = timeout
                    res = bootstrap_verify_harness(str(repo), hooks=[bad], force=True, prove=True)
                    self.assertEqual((res["ok"], res["rolled_back"]), (False, True), res.get("error"))
                    self.assertEqual(self._tree(hdir), before)

    def test_failed_prove_removes_factonio_dir_that_did_not_exist(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bad = _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD"),
                          mutation_proof={"command": "mkdir -p .factonio/x && : > .factonio/x/y"})
            res = bootstrap_verify_harness(str(repo), hooks=[bad], prove=True)
            self.assertEqual((res["ok"], res["rolled_back"]), (False, True))
            self.assertFalse(os.path.lexists(repo / ".factonio"))

    def test_hidden_covered_file_changes_make_required_formal_spec_stale(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                repo = _make_repo(home)
                _write(repo, "api/link", "")
                (repo / "api" / "link").unlink()
                os.symlink("server.py", repo / "api" / "link")
                sync = _commit_all(repo, "symlink")
                bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
                _commit_all(repo, "harness")
                _git(repo, "update-index", flag, "api/server.py", "api/link")
                chk = check_harness(str(repo), run_hooks=True)
                self.assertTrue(chk["valid"], chk["errors"])
                self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "in_sync")

                server = repo / "api" / "server.py"
                original = server.read_bytes()
                for label in ("modified", "deleted"):
                    with self.subTest(change=label):
                        if label == "modified":
                            server.write_bytes(original + b"# drift\n")
                        else:
                            server.unlink()
                        self.assertEqual(_git(repo, "status", "--porcelain"), "")
                        chk = check_harness(str(repo), run_hooks=True)
                        self.assertEqual((chk["valid"], chk["ok"]), (False, False))
                        self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "stale")
                        self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"],
                                         ["api/server.py"])
                        self.assertTrue(any("Stale required formal_spec 'model'" in e for e in chk["errors"]))
                        server.write_bytes(original)

                (repo / "api" / "link").unlink()
                os.symlink("cli.py", repo / "api" / "link")
                chk = check_harness(str(repo), run_hooks=True)
                self.assertFalse(chk["valid"])
                self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"], ["api/link"])


class TestFixRound3Regressions(unittest.TestCase):
    """Panel vp_5415ffc78b: dedicated CQS inventory, root/permission-safe `.factonio/` rollback, and fail-closed
    hidden covered-file probes."""

    def test_cqs_catches_mutations_to_skip_dir_hidden_and_dangling_tracked_paths(self):
        from factonio.harness import run_cqs_checks

        cases = (
            ("dirty build file", "build/config.txt", "printf q > build/config.txt"),
            ("dirty env file", "env/config.py", "printf q > env/config.py"),
            ("assume-unchanged vendor file", "vendor/pkg.py", "printf x >> vendor/pkg.py"),
            ("dirty dangling symlink", "api/dangling", "ln -sfn missing-3 api/dangling"),
        )
        for label, rel, command in cases:
            with self.subTest(case=label), isolated_hermes_home() as home:
                repo = TestCqsChecks()._repo(home, [command])
                if rel == "api/dangling":
                    os.symlink("missing-1", repo / rel)
                else:
                    _write(repo, rel, "orig\n")
                _git(repo, "add", "-f", rel)
                _git(repo, "commit", "-q", "-m", "tracked")
                if label.startswith("assume-unchanged"):
                    _git(repo, "update-index", "--assume-unchanged", rel)
                elif rel == "api/dangling":
                    (repo / rel).unlink()
                    os.symlink("missing-2", repo / rel)
                else:
                    (repo / rel).write_text("dirty\n", encoding="utf-8")
                res = run_cqs_checks(repo)
                self.assertFalse(res["ok"], res["results"])
                self.assertIn(rel, res["results"][0]["state_changes"]["run_1"])

    def test_cqs_non_git_inventory_keeps_skip_dirs_and_dangling_symlinks(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            root = home / "plain"
            (root / "vendor").mkdir(parents=True)
            (root / "vendor" / "pkg.py").write_text("x\n", encoding="utf-8")
            os.symlink("missing", root / "dangling")
            files, truncated = harness._cqs_repo_files(root, False)
            self.assertEqual((files, truncated), (["dangling", "vendor", "vendor/pkg.py"], False))

    def _proof_repo(self, home: Path) -> tuple[Path, dict[str, Any]]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        hook = _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD"))
        self.assertTrue(bootstrap_verify_harness(str(repo), hooks=[hook], prove=True)["ok"])
        hdir = repo / ".factonio"
        (hdir / "specs").mkdir()
        (hdir / "specs" / "a.tla").write_text("---- MODULE a ----\n", encoding="utf-8")
        os.chmod(hdir, 0o755)
        os.chmod(hdir / "specs", 0o755)
        return repo, hook

    def test_failed_prove_rollback_handles_replaced_or_chmodded_factonio_root(self):
        from factonio.harness import bootstrap_verify_harness

        cases = (
            ("root symlinked outside", "rm -rf .factonio && ln -s {outside} .factonio && exit 0"),
            ("root replaced by file", "rm -rf .factonio && printf poison > .factonio && exit 0"),
            ("root chmod 700", "chmod 700 .factonio && exit 0"),
            ("subdir read-only", "printf x > .factonio/specs/a.tla && chmod 500 .factonio/specs && exit 0"),
        )
        for label, command in cases:
            with self.subTest(case=label), isolated_hermes_home() as home:
                repo, hook = self._proof_repo(home)
                outside = home / "outside"
                outside.mkdir()
                hdir = repo / ".factonio"
                before = TestFixRound2Regressions()._tree(hdir)
                modes = {p: os.lstat(hdir / p).st_mode for p in ("", "specs", "specs/a.tla")}
                bad = {**hook, "mutation_proof": {"command": command.format(outside=outside)}}
                res = bootstrap_verify_harness(str(repo), hooks=[bad], force=True, prove=True)
                self.assertEqual((res["ok"], res["rolled_back"]), (False, True), res.get("error"))
                self.assertFalse(hdir.is_symlink())
                self.assertTrue(hdir.is_dir())
                self.assertEqual(TestFixRound2Regressions()._tree(hdir), before)
                self.assertEqual({p: os.lstat(hdir / p).st_mode for p in modes}, modes)
                self.assertEqual(list(outside.iterdir()), [])

    def _hidden_repo(self, home: Path) -> Path:
        from factonio.harness import bootstrap_verify_harness, check_harness

        repo = _make_repo(home)
        sync = _git(repo, "rev-parse", "HEAD")
        bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
        _commit_all(repo, "harness")
        _git(repo, "update-index", "--assume-unchanged", "api/server.py")
        self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])
        return repo

    def _assert_stale(self, repo: Path) -> dict[str, Any]:
        from factonio.harness import check_harness

        chk = check_harness(str(repo), run_hooks=True)
        self.assertEqual((chk["valid"], chk["ok"]), (False, False), chk["errors"])
        self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "stale")
        self.assertTrue(any("Stale required formal_spec 'model'" in e for e in chk["errors"]))
        return chk

    def test_unreadable_hidden_covered_file_fails_closed_as_stale(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = self._hidden_repo(home)
            server = repo / "api" / "server.py"
            os.chmod(server, 0)
            try:
                if os.access(server, os.R_OK):
                    self.skipTest("running as a user that bypasses file permissions")
                chk = self._assert_stale(repo)
                self.assertIn("api/server.py", chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"])
                self.assertTrue(audit_harness(str(repo))["drifted"])
            finally:
                os.chmod(server, 0o644)

    def test_hidden_covered_file_behind_symlinked_parent_fails_closed_as_stale(self):
        import shutil

        with isolated_hermes_home() as home:
            repo = self._hidden_repo(home)
            outside = home / "outside-api"
            shutil.copytree(repo / "api", outside)
            shutil.rmtree(repo / "api")
            os.symlink(outside, repo / "api")
            self.assertEqual((repo / "api" / "server.py").read_bytes(), (outside / "server.py").read_bytes())
            chk = self._assert_stale(repo)
            self.assertIn("api/server.py", chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"])

    def test_failed_hidden_path_probe_fails_closed(self):
        from factonio import harness

        real = harness._git_ro

        def broken(root: Path, args: list[str], **kw: Any) -> Any:
            if args[:2] == ["ls-files", "-v"]:
                return real(root, ["ls-files", "--definitely-not-an-option"], **kw)
            return real(root, args, **kw)

        with isolated_hermes_home() as home:
            repo = self._hidden_repo(home)
            with mock.patch.object(harness, "_git_ro", side_effect=broken):
                chk = self._assert_stale(repo)
            self.assertTrue(any("git ls-files -v failed" in w for w in chk["warnings"]), chk["warnings"])


class TestFixRound4Regressions(unittest.TestCase):
    """Panel vp_c166a3177a: mutation-proof `ok` status and trail evidence, hidden executable-mode changes, and
    mode-preserving prove-red overlays."""

    def test_mutation_proof_ok_status_and_persisted_failed_proofs(self):
        from factonio.harness import bootstrap_verify_harness
        from factonio.trail.decisions import get_decision

        cases = (("vacuous zero", "exit 0", None), ("environment failure", "exit 127", None),
                 ("timeout", "sleep 5", 1))
        for label, command, timeout in cases:
            with self.subTest(case=label), isolated_hermes_home() as home:
                repo = _make_repo(home)
                sync = _git(repo, "rev-parse", "HEAD")
                bad = _formal("bad", ["api/**"], sync, mutation_proof={"command": command})
                if timeout:
                    bad["timeout"] = timeout
                res = bootstrap_verify_harness(str(repo), hooks=[_formal("good", ["api/**"], sync), bad], prove=True)
                self.assertEqual((res["ok"], res["rolled_back"]), (False, True))
                status = {m["name"]: m["ok"] for m in res["proof"]["mutation_proofs"]}
                self.assertIs(status["good"], True)
                self.assertIs(status["bad"], False)
                evidence = get_decision(res["trail_decision_id"])["evidence"]
                self.assertEqual(evidence["proof"]["failed_mutation_proofs"], ["bad"])

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            res = bootstrap_verify_harness(str(repo), hooks=[_formal("good", ["api/**"], _git(repo, "rev-parse", "HEAD"))],
                                           prove=True)
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual([(m["exit_code"], m["ok"]) for m in res["proof"]["mutation_proofs"]], [(3, True)])

    def test_hidden_executable_mode_change_makes_required_formal_spec_stale(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                repo = _make_repo(home)
                script = repo / "api" / "run.sh"
                _write(repo, "api/run.sh", "#!/bin/sh\n")
                os.chmod(script, 0o755)
                server = repo / "api" / "server.py"
                os.chmod(server, 0o644)
                sync = _commit_all(repo, "script")
                self.assertIn("100755", _git(repo, "ls-files", "-s", "api/run.sh"))
                bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
                _commit_all(repo, "harness")
                _git(repo, "update-index", flag, "api/run.sh", "api/server.py")
                self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

                for rel, path, mode, original in (("api/run.sh", script, 0o644, 0o755),
                                                  ("api/server.py", server, 0o755, 0o644)):
                    with self.subTest(path=rel, mode=oct(mode)):
                        os.chmod(path, mode)
                        self.assertEqual(_git(repo, "status", "--porcelain"), "")
                        chk = TestFixRound3Regressions()._assert_stale(repo)
                        self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"], [rel])
                        os.chmod(path, original)
                        self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

                no_flag = flag.replace("--", "--no-", 1)
                _git(repo, "update-index", no_flag, "api/run.sh", "api/server.py")
                os.chmod(script, 0o644)
                self.assertNotEqual(_git(repo, "status", "--porcelain"), "")
                chk = TestFixRound3Regressions()._assert_stale(repo)
                self.assertIn("api/run.sh", chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"])

    def test_prove_red_overlay_preserves_executable_mode(self):
        from factonio.harness import prove_red_before_green

        with isolated_hermes_home() as home:
            repo, base = TestProveRedBeforeGreen()._repo(home)
            _write(repo, "check_exec.sh", "#!/bin/sh\ngrep -q new feature.txt\n")
            os.chmod(repo / "check_exec.sh", 0o755)
            _commit_all(repo, "executable regression test")
            res = prove_red_before_green(str(repo), base_ref=base, command="./check_exec.sh",
                                         test_files=["check_exec.sh"])
            self.assertTrue(res["red_proven"], res["errors"])
            self.assertEqual(res["base_result"]["exit_code"], 1)


class TestFixRound5Regressions(unittest.TestCase):
    """Panel vp_e05a56bd8b: CQS fingerprints include permission bits, and required `formal_spec` freshness sees
    exec-bit flips even under `core.filemode=false`."""

    def test_cqs_chmod_of_hidden_or_ignored_executable_fails_closed(self):
        from factonio.harness import run_cqs_checks

        for label in ("ignored watched", "assume-unchanged tracked"):
            with self.subTest(case=label), isolated_hermes_home() as home:
                extra = {"watch_paths": ["watched.sh"]} if label.startswith("ignored") else {}
                repo = TestCqsChecks()._repo(home, ["chmod 644 watched.sh"], **extra)
                _write(repo, "watched.sh", "#!/bin/sh\n")
                os.chmod(repo / "watched.sh", 0o755)
                if label.startswith("ignored"):
                    _write(repo, ".gitignore", "build/\nwatched.sh\n")
                    _commit_all(repo, "ignore watched.sh")
                else:
                    _commit_all(repo, "tracked executable")
                    _git(repo, "update-index", "--assume-unchanged", "watched.sh")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                res = run_cqs_checks(repo)
                self.assertFalse(res["ok"], res["results"])
                self.assertIn("watched.sh", res["results"][0]["state_changes"]["run_1"])
                self.assertEqual(os.lstat(repo / "watched.sh").st_mode & 0o777, 0o644)

    def test_cqs_chmod_of_watched_directory_fails_closed(self):
        from factonio.harness import run_cqs_checks

        with isolated_hermes_home() as home:
            repo = TestCqsChecks()._repo(home, ["chmod 700 build"], watch_paths=["build"])
            (repo / "build").mkdir()
            os.chmod(repo / "build", 0o755)
            res = run_cqs_checks(repo)
            self.assertFalse(res["ok"], res["results"])
            self.assertIn("build", res["results"][0]["state_changes"]["run_1"])

    def test_exec_bit_flip_under_core_filemode_false_makes_required_formal_spec_stale(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            script = repo / "api" / "check.sh"
            _write(repo, "api/check.sh", "#!/bin/sh\n")
            os.chmod(script, 0o755)
            sync = _commit_all(repo, "script")
            self.assertIn("100755", _git(repo, "ls-files", "-s", "api/check.sh"))
            bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
            _commit_all(repo, "harness")
            _git(repo, "config", "core.filemode", "false")
            self.assertTrue(_git(repo, "ls-files", "-v", "api/check.sh").startswith("H "))
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "in_sync")

            os.chmod(script, 0o644)
            self.assertEqual(_git(repo, "status", "--porcelain"), "")
            chk = TestFixRound3Regressions()._assert_stale(repo)
            self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"], ["api/check.sh"])

            os.chmod(script, 0o755)
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "in_sync")


class TestFixRound6Regressions(unittest.TestCase):
    """Panel vp_4ae44850db: unreadable CQS subtrees fail closed, hidden exec-bit freshness uses Git's owner-execute
    bit, failed `git diff` / `git status` probes fail closed, and padded deprecated hook kinds refuse regeneration."""

    def _locked_build_repo(self, home: Path, command: str) -> Path:
        repo = TestCqsChecks()._repo(home, [command], watch_paths=["build/**"])
        build = repo / "build"
        build.mkdir()
        (build / "data").write_text("orig\n", encoding="utf-8")
        return repo

    def test_cqs_unreadable_watched_subtree_fails_closed(self):
        from factonio.harness import run_cqs_checks

        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions")
        for label, command, locked, ok in (
            ("readable pure query", "cat build/data", False, True),
            ("readable mutation", "printf changed >> build/data", False, False),
            ("locked mutation", "chmod 700 build; printf changed >> build/data; chmod 000 build", True, False),
        ):
            with self.subTest(case=label), isolated_hermes_home() as home:
                repo = self._locked_build_repo(home, command)
                build = repo / "build"
                try:
                    if locked:
                        os.chmod(build, 0)
                    res = run_cqs_checks(repo)
                    self.assertIs(res["ok"], ok, res["errors"])
                    code, out, _ = _cli("harness", "check", str(repo), "--run-cqs", "--json")
                    self.assertEqual(code, 0 if ok else 1, out)
                    if locked:
                        self.assertTrue(any("unreadable directory" in e for e in res["errors"]), res["errors"])
                        os.chmod(build, 0o700)
                        self.assertIn(b"changed", (build / "data").read_bytes())
                finally:
                    os.chmod(build, 0o700)

    def test_cqs_non_git_inventory_flags_unreadable_directory(self):
        from factonio import harness

        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions")
        with isolated_hermes_home() as home:
            root = home / "plain"
            (root / "locked").mkdir(parents=True)
            (root / "locked" / "f.txt").write_text("x\n", encoding="utf-8")
            self.assertEqual(harness._cqs_repo_files(root, False)[1], False)
            os.chmod(root / "locked", 0)
            try:
                self.assertEqual(harness._cqs_repo_files(root, False)[1], True)
            finally:
                os.chmod(root / "locked", 0o700)

    def test_cqs_unreadable_file_fails_closed(self):
        from factonio.harness import run_cqs_checks

        if os.geteuid() == 0:
            self.skipTest("root bypasses file permissions")
        with isolated_hermes_home() as home:
            repo = TestCqsChecks()._repo(home, ["true"], watch_paths=["build/**"])
            (repo / "build").mkdir()
            secret = repo / "build" / "secret"
            secret.write_text("x\n", encoding="utf-8")
            os.chmod(secret, 0)
            try:
                res = run_cqs_checks(repo)
            finally:
                os.chmod(secret, 0o600)
            self.assertFalse(res["ok"])
            self.assertTrue(any("could not read build/secret" in e for e in res["errors"]), res["errors"])

    def test_hidden_owner_exec_bit_removal_makes_required_formal_spec_stale(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                repo = _make_repo(home)
                script = repo / "api" / "run.sh"
                _write(repo, "api/run.sh", "#!/bin/sh\n")
                os.chmod(script, 0o755)
                sync = _commit_all(repo, "script")
                self.assertIn("100755", _git(repo, "ls-files", "-s", "api/run.sh"))
                bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
                _commit_all(repo, "harness")
                _git(repo, "update-index", flag, "api/run.sh")
                self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])
                os.chmod(script, 0o655)
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                chk = TestFixRound3Regressions()._assert_stale(repo)
                self.assertEqual(chk["formal_invariants"]["stale_formal_specs"][0]["changed_files"], ["api/run.sh"])
                os.chmod(script, 0o755)
                self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

    def test_failed_diff_or_status_probe_fails_closed(self):
        from factonio import harness

        real = harness._git_ro
        for probe in ("diff", "status"):
            def broken(root: Path, args: list[str], probe: str = probe, **kw: Any) -> Any:
                if probe in args and (probe != "diff" or "--name-only" in args):
                    return real(root, [probe, "--definitely-not-an-option"], **kw)
                return real(root, args, **kw)

            with self.subTest(probe=probe), isolated_hermes_home() as home:
                repo = _make_repo(home)
                sync = _git(repo, "rev-parse", "HEAD")
                harness.bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
                _commit_all(repo, "harness")
                self.assertTrue(harness.check_harness(str(repo), run_hooks=True)["valid"])
                with mock.patch.object(harness, "_git_ro", side_effect=broken):
                    chk = harness.check_harness(str(repo), run_hooks=True)
                self.assertEqual((chk["valid"], chk["ok"]), (False, False), chk["errors"])
                self.assertEqual(chk["formal_invariants"]["invariants"][0]["status"], "stale")
                self.assertTrue(chk["errors"])
                self.assertTrue(any(f"git {probe} failed" in w for w in chk["warnings"]), chk["warnings"])

    def test_padded_deprecated_kind_refuses_regeneration(self):
        from factonio.harness import bootstrap_verify_harness

        for kwargs in ({"force": True}, {"dry_run": True}):
            with self.subTest(**kwargs), isolated_hermes_home() as home:
                repo = _make_repo(home)
                bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
                manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
                manifest["hooks"][0]["kind"] = " invariant "
                _rewrite_manifest(repo, **manifest)
                before = {p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}
                with self.assertRaisesRegex(ValueError, "Refusing to regenerate over a deprecated harness") as ctx:
                    bootstrap_verify_harness(str(repo), **kwargs)
                self.assertIn("schema_version: 2", str(ctx.exception))
                self.assertEqual({p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}, before)


class TestFixRound7Regressions(unittest.TestCase):
    """verify-diff t_ee27b2c7: an incomplete pre-proof snapshot refuses before any write or proof, and padded
    non-deprecated hook kinds fail closed on every live and committed path instead of skipping their gate."""

    def test_unreadable_harness_subtree_refuses_prove_before_writing_or_running(self):
        from factonio.harness import bootstrap_verify_harness

        if os.geteuid() == 0:
            self.skipTest("root bypasses permissions")
        for locked_rel in ("locked", "secret.dat"):
            with self.subTest(locked=locked_rel), isolated_hermes_home() as home:
                repo = _make_repo(home)
                bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
                hdir = repo / ".factonio"
                (hdir / "locked").mkdir()
                (hdir / "locked" / "irreplaceable.dat").write_bytes(b"precious\n")
                (hdir / "secret.dat").write_bytes(b"secret\n")
                before = {p.relative_to(hdir).as_posix(): (p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                          for p in hdir.rglob("*")}
                marker = home / "proof-ran"
                locked = hdir / locked_rel
                os.chmod(locked, 0)
                try:
                    with self.assertRaisesRegex(ValueError, "cannot snapshot"):
                        bootstrap_verify_harness(str(repo), force=True, prove=True, hooks=[
                            {"name": "sentinel", "kind": "static_check", "command": f"touch {marker}; false"}])
                    self.assertEqual(stat_mode(locked), 0)
                finally:
                    os.chmod(locked, 0o700 if locked.is_dir() else 0o600)
                os.chmod(locked, before[locked_rel][0] & 0o7777)
                self.assertFalse(marker.exists())
                after = {p.relative_to(hdir).as_posix(): (p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                         for p in hdir.rglob("*")}
                self.assertEqual(after, before)

    def test_special_file_under_harness_dir_refuses_prove(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
            os.mkfifo(repo / ".factonio" / "pipe")
            before = (repo / ".factonio" / "harness.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "cannot snapshot"):
                bootstrap_verify_harness(str(repo), force=True, prove=True)
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)

    def test_padded_kind_rejected_by_validate_hooks(self):
        from factonio.harness import validate_hooks

        for kind in (" formal_spec ", "static_check\n", "\tcustom"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "kind must be one of"):
                validate_hooks([{"name": "x", "kind": kind, "command": "true"}])
        with self.assertRaisesRegex(ValueError, "deprecated in schema v2"):
            validate_hooks([{"name": "x", "kind": " invariant ", "command": "true"}])

    def test_padded_formal_spec_fails_closed_live_and_at_commit(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            harness.bootstrap_verify_harness(str(repo), hooks=[_formal("model", ["api/**"], sync)])
            base = _commit_all(repo, "harness")
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            manifest["hooks"][0]["kind"] = " formal_spec "
            _rewrite_manifest(repo, **manifest)
            _write(repo, "api/server.py", "# drift\n")
            head = _commit_all(repo, "padded kind + drift")

            self.assertEqual(harness.discover_harness(repo)["hooks"][0]["kind"], " formal_spec ")  # raw discovery
            with self.assertRaisesRegex(ValueError, "kind must be one of"):
                harness.run_harness_hooks(repo)
            chk = harness.check_harness(str(repo), run_hooks=True)
            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any("kind must be one of" in e for e in chk["errors"]), chk["errors"])
            self.assertFalse(harness.check_harness(str(repo), base_ref=base)["valid"])
            self.assertTrue(harness.audit_harness(str(repo))["drifted"])
            self.assertTrue(harness.summarize_harness_readonly(repo)["has_manifest_error"])
            self.assertTrue(harness.detect_harness_gate_loosening(repo, base)["loosened"])
            at = harness.check_formal_specs_at_commit(repo, head)
            self.assertEqual((at["ok"], at["blocking"]), (False, True), at)
            self.assertTrue(any("non-canonical kind" in f for f in at["findings"]), at["findings"])
            with self.assertRaisesRegex(ValueError, "kind must be one of"):
                harness.bootstrap_verify_harness(str(repo), force=True, hooks=manifest["hooks"])
            code, out, _ = _cli("harness", "check", str(repo), "--json")
            self.assertEqual(code, 1, out)

    def test_padded_deprecated_kind_still_raises_deprecation(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            harness.bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            manifest["hooks"][0]["kind"] = " invariant "
            _rewrite_manifest(repo, **manifest)
            with self.assertRaisesRegex(ValueError, "deprecated"):
                harness.bootstrap_verify_harness(str(repo), force=True)
            chk = harness.check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertTrue(any("deprecated in schema v2" in e for e in chk["errors"]), chk["errors"])
            head = _commit_all(repo, "padded deprecated")
            self.assertFalse(any("non-canonical" in f for f in harness.check_formal_specs_at_commit(repo, head)["findings"]))


class TestFixRound8Regressions(unittest.TestCase):
    """verify-diff t_c4f263d8: a symlinked/non-directory `.factonio` or symlinked harness file refuses before any
    write or proof, so a failed proof can never overwrite an external link target."""

    SENTINEL = staticmethod(lambda marker: [{"name": "sentinel", "kind": "static_check",
                                              "command": f"touch {marker}; false"}])

    def _external_harness(self, home: Path) -> tuple[Path, dict[str, bytes]]:
        ext = home / "external-harness"
        ext.mkdir()
        files = {"harness.json": b'{"external": true}\n', "verify.md": b"# external\n"}
        for name, data in files.items():
            (ext / name).write_bytes(data)
        return ext, files

    def test_symlinked_harness_dir_refuses_before_write_or_proof(self):
        from factonio.harness import bootstrap_verify_harness

        for prove in (True, False):
            with self.subTest(prove=prove), isolated_hermes_home() as home:
                repo = _make_repo(home)
                ext, files = self._external_harness(home)
                (repo / ".factonio").symlink_to(ext, target_is_directory=True)
                marker = home / "proof-ran"
                with self.assertRaisesRegex(ValueError, "must be a real directory"):
                    bootstrap_verify_harness(str(repo), force=True, prove=prove, hooks=self.SENTINEL(marker))
                self.assertFalse(marker.exists())
                self.assertEqual(os.readlink(repo / ".factonio"), str(ext))
                self.assertEqual({p.name: p.read_bytes() for p in ext.iterdir()}, files)

    def test_regular_file_harness_dir_refuses_untouched(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            (repo / ".factonio").write_bytes(b"not a dir\n")
            for prove in (True, False):
                with self.subTest(prove=prove), self.assertRaisesRegex(ValueError, "must be a real directory"):
                    bootstrap_verify_harness(str(repo), force=True, prove=prove)
            self.assertEqual((repo / ".factonio").read_bytes(), b"not a dir\n")

    def test_symlinked_harness_file_refuses_before_write_or_proof(self):
        from factonio.harness import bootstrap_verify_harness

        for name in ("harness.json", "verify.md"):
            with self.subTest(name=name), isolated_hermes_home() as home:
                repo = _make_repo(home)
                bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
                ext, files = self._external_harness(home)
                hdir = repo / ".factonio"
                other = "verify.md" if name == "harness.json" else "harness.json"
                other_before = (hdir / other).read_bytes()
                (hdir / name).unlink()
                (hdir / name).symlink_to(ext / name)
                marker = home / "proof-ran"
                with self.assertRaisesRegex(ValueError, f"{name} must be a regular file"):
                    bootstrap_verify_harness(str(repo), force=True, prove=True, hooks=self.SENTINEL(marker))
                self.assertFalse(marker.exists())
                self.assertTrue((hdir / name).is_symlink())
                self.assertEqual((hdir / other).read_bytes(), other_before)
                self.assertEqual({p.name: p.read_bytes() for p in ext.iterdir()}, files)

    def test_directory_in_place_of_harness_file_refuses(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            (repo / ".factonio" / "verify.md").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "verify.md must be a regular file"):
                bootstrap_verify_harness(str(repo), force=True)
            self.assertFalse((repo / ".factonio" / "harness.json").exists())

    def test_strict_snapshot_rejects_symlinked_or_file_root(self):
        from factonio.harness import _snapshot_tree

        with isolated_hermes_home() as home:
            ext, _ = self._external_harness(home)
            link = home / "link"
            link.symlink_to(ext, target_is_directory=True)
            for top in (link, ext / "verify.md"):
                with self.subTest(top=top.name), self.assertRaises(OSError):
                    _snapshot_tree(top, strict=True)
            self.assertEqual(_snapshot_tree(link, strict=False)[""][0], "link")


class TestFixRound9Regressions(unittest.TestCase):
    """verify-diff t_7368ad3a: an argv-list `mutation_proof.command` round-trips through verify.md losslessly."""

    VACUOUS = ["python3", "-c", "import sys; sys.exit(0)"]
    GENUINE = ["python3", "-c", "x = 'a b'; import sys; sys.exit(3)"]

    def _md_only_prove(self, repo: Path, command: list[str]) -> dict[str, Any]:
        from factonio.harness import bootstrap_verify_harness, discover_harness

        hook = _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD"), mutation_proof={"command": command})
        bootstrap_verify_harness(str(repo), hooks=[hook], force=True)
        (repo / ".factonio" / "harness.json").unlink()
        parsed = discover_harness(repo)["hooks"]
        self.assertEqual(parsed[0]["mutation_proof"], {"command": command})
        return bootstrap_verify_harness(str(repo), hooks=parsed, force=True, prove=True)

    def test_argv_round_trips_through_verify_md(self):
        from factonio.harness import _parse_md_hooks, render_verify_md, split_sections, validate_hooks

        tricky = ["sh", "-c", 'printf "%s|%s" "$HOME" \'(a; b)\' && exit 4', "--", "a b", "\"q\"", "$VAR", "ü"]
        for command in (self.VACUOUS, self.GENUINE, tricky, "exit 3", "[ -f x ] || exit 3"):
            with self.subTest(command=command):
                hook = validate_hooks([_formal("model", ["api/**"], "ab" * 20, mutation_proof={"command": command})])
                md = render_verify_md({"repo": "svc", "hooks": hook})
                parsed = validate_hooks(_parse_md_hooks(split_sections(md)["Hooks"]))
                self.assertEqual(parsed[0]["mutation_proof"]["command"], command)

    def test_unrenderable_mutation_commands_are_rejected(self):
        from factonio.harness import validate_hooks

        for command in ('["python3", "-c", "x"]', "exit 3\nexit 0", "echo `id`", ["sh", "-c", "a\rb"],
                        ["echo", "`x`"], ["a\x00b"]):
            with self.subTest(command=command), self.assertRaises(ValueError):
                validate_hooks([_formal("model", ["api/**"], "ab" * 20, mutation_proof={"command": command})])

    def test_md_only_vacuous_argv_proof_stays_rejected(self):
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            res = self._md_only_prove(repo, self.VACUOUS)
            self.assertEqual((res["ok"], res["written"]), (False, False))
            self.assertEqual([m["exit_code"] for m in res["proof"]["mutation_proofs"]], [0])
            self.assertIn("vacuous proof", res["error"])

    def test_md_only_genuine_argv_proof_records_exit_3(self):
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            res = self._md_only_prove(repo, self.GENUINE)
            self.assertTrue(res["ok"], res.get("error"))
            self.assertEqual([m["exit_code"] for m in res["proof"]["mutation_proofs"]], [3])
            saved = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))["hooks"][0]
            self.assertEqual((saved["mutation_proof"]["command"], saved["mutation_proof"]["exit_code"]),
                             (self.GENUINE, 3))


def stat_mode(path: Path) -> int:
    return os.lstat(path).st_mode & 0o7777


if __name__ == "__main__":
    unittest.main()
