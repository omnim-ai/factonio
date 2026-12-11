"""Harness gates and baselines.

Gate loosening, committed schema v1 / v2 bases, fail-closed `formal_spec` drift and commit checks, read-only probes, `prove-red` /
`mutation_proof` / `prove`, `visual_diff` byte-identical commands with declarative `max_diff`, and frozen baselines
(blob hashes, regular files only, symlink safety). The harness core lives in `tests/test_verify_harness.py`.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import (
    HAND_VERIFY_MD, TemplateRepoTestCase, _commit_all, _FakeCtx, _formal, _git, _index_fingerprint, _make_repo, _write,
    as_v2_manifest, harness_cli, start_approval_stub,
)

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

setUpModule = start_approval_stub


def _cli(*argv: str) -> tuple[int, str, str]:
    return harness_cli()(*argv)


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
    path = repo / ".factonio" / "harness.json"
    manifest = as_v2_manifest(json.loads(path.read_text(encoding="utf-8")), schema_version=1)
    manifest["hooks"][0]["kind"] = "invariant"
    manifest["hooks"][1].update(kind="invariant", covers=["api/**"], sync_commit="HEAD")
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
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
            chk = harness.check_harness(str(repo), run_doctor=True, run_hooks=True, run_read_only_probes=True)
            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any("schema_version 1 is deprecated" in e and "schema_version: 2" in e for e in chk["errors"]))
            self.assertTrue(any("'invariant' is deprecated in schema v2" in e for e in chk["errors"]))
            self.assertIsNone(chk["doctor"])
            self.assertIsNone(chk["hook_results"])
            self.assertIn("Skipped Doctor commands, hooks and read-only probes: harness.json is malformed", chk["warnings"])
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


class TestV1BaseToV4HeadTransition(unittest.TestCase):
    """A committed v1 base is read cleanly by gate-loosening comparison against the live (migrated) v4 harness."""

    def _migrate(self, repo: Path) -> dict[str, Any]:
        from factonio.harness import migrate_manifest
        manifest = {**json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8")), "schema_version": 2}
        manifest["hooks"][0]["kind"] = "static_check"
        manifest["hooks"][1] = {"name": "model", "kind": "architecture", "command": "true", "optional": False}
        return _rewrite_manifest(repo, **migrate_manifest(manifest))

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
            _commit_all(repo, "migrate to schema v4")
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
        from tests._repo_fixtures import FakeGh, _git_env, _make_origin, _pr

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
            self.assertEqual(bad["blocker_category"], "ci_failed")
            self.assertTrue(any(b.startswith("formal_spec gate: Stale required formal_spec 'model'")
                                for b in bad["blocker_categories"]["ci_failed"]))
            self.assertTrue(bad["formal_spec_gate"]["blocking"])
            self.assertIsNone(gate("b" * 40)["formal_spec_gate"])  # head not in the local checkout
            self.assertIsNone(gate(stale, state="MERGED")["formal_spec_gate"])


class TestReadOnlyProbes(unittest.TestCase):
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
        from factonio.harness import check_harness, run_read_only_probes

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
                res = run_read_only_probes(repo)
                self.assertEqual(res["ran"], len(commands))
                if reason is None:
                    self.assertTrue(res["ok"], res["errors"])
                    continue
                self.assertFalse(res["ok"])
                self.assertTrue(any(reason in e for e in res["errors"]), res["errors"])
                chk = check_harness(str(repo), run_read_only_probes=True)
                self.assertEqual((chk["valid"], chk["read_only_probes_results"]["ok"]), (False, False))
        with isolated_hermes_home() as home:
            repo = self._repo(home, ["git --no-optional-locks status --porcelain"])
            chk = check_harness(str(repo), run_read_only_probes=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["read_only_probes_results"]["passed"], 1)
            self.assertIsNone(check_harness(str(repo))["read_only_probes_results"])
            code, out, _ = _cli("harness", "check", str(repo), "--run-read-only-probes")
            self.assertEqual(code, 0, out)
            self.assertIn("Read-Only Probe: [OK  ] queries: git --no-optional-locks status --porcelain", out)

    def test_cli_and_tool_fail_on_mutation(self):
        from factonio.entrypoints.agent_tools import register_tools

        with isolated_hermes_home() as home:
            repo = self._repo(home, ["touch stray.txt"])
            code, out, _ = _cli("harness", "check", str(repo), "--run-read-only-probes", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["read_only_probes_results"]["ok"])
            (repo / "stray.txt").unlink()
            ctx = _FakeCtx()
            register_tools(ctx)
            res = json.loads(ctx.tools["factonio_bootstrap_verify"]["handler"](
                {"action": "check", "repo": str(repo), "run_read_only_probes": True}))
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
        from factonio.entrypoints.agent_tools import register_tools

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
                {"action": "prove-red", "repo": str(repo), "base_ref": base, "cmd": "sh check.sh"}))
            self.assertEqual((res["ok"], "`hermes factonio harness prove-red" in res["error"]), (False, True))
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
            self.assertEqual([r for r in rows if "repo_path" in r["evidence"]], [])

            dry = bootstrap_verify_harness(str(repo), hooks=[hook], dry_run=True, prove=True)
            self.assertTrue(dry["ok"])
            self.assertIn('"verified_commit"', dry["harness_json_content"])


class TestFixRound1Regressions(unittest.TestCase):
    """Panel vp_1a0a04d332: raw-byte read-only probe digests, post-run scan truncation, post-execution formal_spec staleness,
    verify.md deprecated hooks on regeneration, and prove-red `.git` overlay / prune ordering."""

    def _probe_repo(self, home: Path, commands: list[str], **extra: Any) -> Path:
        return TestReadOnlyProbes()._repo(home, commands, **extra)

    def test_read_only_probe_hashes_raw_bytes(self):
        from factonio.harness import run_read_only_probes

        for label, first, second in (
            ("crlf vs lf stdout", r"x\r\n", r"x\n"),
            ("invalid utf-8 stdout", r"\377", r"\376"),
            ("invalid utf-8 stderr", r"\377", r"\376"),
        ):
            with self.subTest(label=label), isolated_hermes_home() as home:
                flag = home / "probe-flag"
                redirect = " >&2" if "stderr" in label else ""
                cmd = (f"if [ -e '{flag}' ]; then printf '{second}'{redirect}; "
                       f"else : > '{flag}'; printf '{first}'{redirect}; fi")
                res = run_read_only_probes(self._probe_repo(home, [cmd]))
                self.assertFalse(res["ok"])
                self.assertTrue(res["results"][0]["output_diverged"])
                runs = res["results"][0]["runs"]
                self.assertNotEqual(runs[0]["stdout_sha256"] + runs[0]["stderr_sha256"],
                                    runs[1]["stdout_sha256"] + runs[1]["stderr_sha256"])

    def test_read_only_probe_fails_closed_on_post_run_scan_truncation(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = self._probe_repo(home, ["mkdir -p build && for i in $(seq 1 40); do : > build/f$i; done"],
                                  watch_paths=["**/*.lock"])
            with mock.patch.object(harness, "_MAX_LIVE_SCAN", 20):
                self.assertFalse(harness._snapshot_probe_state(repo, ["**/*.lock"], True)["truncated"])
                res = harness.run_read_only_probes(repo)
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
    """Panel vp_6a811fdb2f: read-only probe inventory truncation, full `.factonio/` rollback on failed `init --prove`, and
    `formal_spec` freshness of covered files hidden by `assume-unchanged` / `skip-worktree`."""

    def test_read_only_probe_hashes_dirty_files_past_4000_tracked_files(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = TestReadOnlyProbes()._repo(home, ["printf q > z-target.txt"])
            for i in range(4005):
                (repo / f"a{i:04d}.txt").write_bytes(b"")
            _write(repo, "z-target.txt", "orig\n")
            _commit_all(repo, "many files")
            (repo / "z-target.txt").write_text("dirty\n", encoding="utf-8")
            snap = harness._snapshot_probe_state(repo, [], True, racy_since=int(time.time()) + 2)  # none racy
            self.assertIsNone(snap["inventory_error"])
            self.assertEqual((list(snap["files"]), snap["watched"]), (["z-target.txt"], {}))
            res = harness.run_read_only_probes(repo)
            self.assertFalse(res["ok"])
            self.assertEqual(res["results"][0]["state_changes"]["run_1"], ["z-target.txt"])
            self.assertFalse(any("4000" in e for e in res["errors"]), res["errors"])
            chk = harness.check_harness(str(repo), run_read_only_probes=True)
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
    """Panel vp_5415ffc78b: dedicated read-only probe inventory, root/permission-safe `.factonio/` rollback, and fail-closed
    hidden covered-file probes."""

    def test_read_only_probe_catches_mutations_to_skip_dir_hidden_and_dangling_tracked_paths(self):
        from factonio.harness import run_read_only_probes

        cases = (
            ("dirty build file", "build/config.txt", "printf q > build/config.txt"),
            ("dirty env file", "env/config.py", "printf q > env/config.py"),
            ("assume-unchanged vendor file", "vendor/pkg.py", "printf x >> vendor/pkg.py"),
            ("dirty dangling symlink", "api/dangling", "ln -sfn missing-3 api/dangling"),
        )
        for label, rel, command in cases:
            with self.subTest(case=label), isolated_hermes_home() as home:
                repo = TestReadOnlyProbes()._repo(home, [command])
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
                res = run_read_only_probes(repo)
                self.assertFalse(res["ok"], res["results"])
                self.assertIn(rel, res["results"][0]["state_changes"]["run_1"])

    def test_read_only_probe_non_git_inventory_keeps_skip_dirs_and_dangling_symlinks(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            root = home / "plain"
            (root / "vendor").mkdir(parents=True)
            (root / "vendor" / "pkg.py").write_text("x\n", encoding="utf-8")
            os.symlink("missing", root / "dangling")
            files, truncated = harness._read_only_probe_files(root)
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
    """Panel vp_e05a56bd8b: Read-only probe fingerprints include permission bits, and required `formal_spec` freshness sees
    exec-bit flips even under `core.filemode=false`."""

    def test_read_only_probe_chmod_of_hidden_or_ignored_executable_fails_closed(self):
        from factonio.harness import run_read_only_probes

        for label in ("ignored watched", "assume-unchanged tracked"):
            with self.subTest(case=label), isolated_hermes_home() as home:
                extra = {"watch_paths": ["watched.sh"]} if label.startswith("ignored") else {}
                repo = TestReadOnlyProbes()._repo(home, ["chmod 644 watched.sh"], **extra)
                _write(repo, "watched.sh", "#!/bin/sh\n")
                os.chmod(repo / "watched.sh", 0o755)
                if label.startswith("ignored"):
                    _write(repo, ".gitignore", "build/\nwatched.sh\n")
                    _commit_all(repo, "ignore watched.sh")
                else:
                    _commit_all(repo, "tracked executable")
                    _git(repo, "update-index", "--assume-unchanged", "watched.sh")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                res = run_read_only_probes(repo)
                self.assertFalse(res["ok"], res["results"])
                self.assertIn("watched.sh", res["results"][0]["state_changes"]["run_1"])
                self.assertEqual(os.lstat(repo / "watched.sh").st_mode & 0o777, 0o644)

    def test_read_only_probe_chmod_of_watched_directory_fails_closed(self):
        from factonio.harness import run_read_only_probes

        with isolated_hermes_home() as home:
            repo = TestReadOnlyProbes()._repo(home, ["chmod 700 build"], watch_paths=["build"])
            (repo / "build").mkdir()
            os.chmod(repo / "build", 0o755)
            res = run_read_only_probes(repo)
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
    """Panel vp_4ae44850db: unreadable read-only probe subtrees fail closed, hidden exec-bit freshness uses Git's owner-execute
    bit, failed `git diff` / `git status` probes fail closed, and padded deprecated hook kinds refuse regeneration."""

    def _locked_build_repo(self, home: Path, command: str) -> Path:
        repo = TestReadOnlyProbes()._repo(home, [command], watch_paths=["build/**"])
        build = repo / "build"
        build.mkdir()
        (build / "data").write_text("orig\n", encoding="utf-8")
        return repo

    def test_read_only_probe_unreadable_watched_subtree_fails_closed(self):
        from factonio.harness import run_read_only_probes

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
                    res = run_read_only_probes(repo)
                    self.assertIs(res["ok"], ok, res["errors"])
                    code, out, _ = _cli("harness", "check", str(repo), "--run-read-only-probes", "--json")
                    self.assertEqual(code, 0 if ok else 1, out)
                    if locked:
                        self.assertTrue(any("unreadable directory" in e for e in res["errors"]), res["errors"])
                        os.chmod(build, 0o700)
                        self.assertIn(b"changed", (build / "data").read_bytes())
                finally:
                    os.chmod(build, 0o700)

    def test_read_only_probe_non_git_inventory_flags_unreadable_directory(self):
        from factonio import harness

        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions")
        with isolated_hermes_home() as home:
            root = home / "plain"
            (root / "locked").mkdir(parents=True)
            (root / "locked" / "f.txt").write_text("x\n", encoding="utf-8")
            self.assertEqual(harness._read_only_probe_files(root)[1], False)
            os.chmod(root / "locked", 0)
            try:
                self.assertEqual(harness._read_only_probe_files(root)[1], True)
            finally:
                os.chmod(root / "locked", 0o700)

    def test_read_only_probe_unreadable_file_fails_closed(self):
        from factonio.harness import run_read_only_probes

        if os.geteuid() == 0:
            self.skipTest("root bypasses file permissions")
        with isolated_hermes_home() as home:
            repo = TestReadOnlyProbes()._repo(home, ["true"], watch_paths=["build/**"])
            (repo / "build").mkdir()
            secret = repo / "build" / "secret"
            secret.write_text("x\n", encoding="utf-8")
            os.chmod(secret, 0)
            try:
                res = run_read_only_probes(repo)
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


_UNRAN_PROOF = {"ran": False, "ok": None, "doctor": None, "hooks": None, "mutation_proofs": None,
                "sensitivity_proofs": None, "evidence_survived": None, "errors": []}


@contextlib.contextmanager
def _scratch_tempdir(home: Path):
    """Route tempfile.mkdtemp into a private dir so proof temp roots can be counted exactly."""
    scratch = home / "proof-tmp"
    scratch.mkdir()
    with mock.patch.object(tempfile, "tempdir", str(scratch)):
        yield scratch


class TestHarnessProof(TemplateRepoTestCase):
    def test_prove_false_reports_unran_proof_and_keeps_fields(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = self.template.clone(home)
            dry = harness.bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual(dry["proof"], _UNRAN_PROOF)
            self.assertIn("verify_md_content", dry)
            res = harness.bootstrap_verify_harness(str(repo))
            self.assertEqual(res["proof"], _UNRAN_PROOF)
            for key in ("ok", "written", "refused", "existing", "would_overwrite", "overwritten", "preserved_hooks",
                        "manifest", "profile", "trail_decision_id"):
                self.assertIn(key, res)
            self.assertTrue(res["ok"] and res["written"])
            refused = harness.bootstrap_verify_harness(str(repo))
            self.assertTrue(refused["refused"])
            self.assertEqual(refused["proof"], _UNRAN_PROOF)

    def test_prove_success_writes_harness_and_cleans_proof_root(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = self.template.clone(home)
            hooks = [{"name": "inv", "kind": "static_check", "command": "true"},
                     {"name": "soft", "kind": "visual_diff", "command": "exit 4", "optional": True}]
            res = harness.bootstrap_verify_harness(str(repo), hooks=hooks, prove=True, workstream="t-p", card_id="c1")
            self.assertTrue(res["ok"], res.get("error"))
            self.assertTrue(res["written"])
            proof = res["proof"]
            self.assertEqual((proof["ran"], proof["ok"], proof["evidence_survived"], proof["errors"]),
                             (True, True, True, []))
            self.assertTrue(proof["doctor"]["ok"])
            self.assertGreaterEqual(proof["doctor"]["ran"], 1)
            # The proof runs required hooks only: the optional (failing) `soft` hook never runs.
            self.assertEqual((proof["hooks"]["ran"], proof["hooks"]["failed_required"]), (1, []))
            self.assertEqual([r["name"] for r in proof["hooks"]["results"]], ["inv"])
            self.assertTrue((repo / ".factonio" / "harness.json").is_file())
            self.assertEqual(list(scratch.iterdir()), [])
            rows = query_decisions(phase="harness")
            self.assertEqual([r["result"] for r in rows], ["written"])
            self.assertTrue(rows[0]["evidence"]["proof"]["ok"])

    def test_prove_failure_on_fresh_repo_leaves_nothing_behind(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = self.template.clone(home)
            res = harness.bootstrap_verify_harness(
                str(repo), hooks=[{"name": "gate", "kind": "static_check", "command": "exit 3"}], prove=True
            )
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertTrue(res["rolled_back"])
            self.assertIn("Harness proof failed", res["error"])
            self.assertEqual((res["proof"]["ran"], res["proof"]["ok"]), (True, False))
            self.assertEqual(res["proof"]["hooks"]["failed_required"], ["gate"])
            self.assertTrue(res["proof"]["evidence_survived"])
            self.assertTrue(any("'gate'" in e for e in res["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
            self.assertEqual(list(scratch.iterdir()), [])
            rows = query_decisions(phase="harness")
            self.assertEqual([r["result"] for r in rows], ["proof_failed"])
            self.assertEqual(rows[0]["evidence"]["proof"]["failed_required_hooks"], ["gate"])

    def test_prove_failure_restores_existing_harness_bytes(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            repo = self.template.clone(home)
            first = harness.bootstrap_verify_harness(str(repo), hooks=[{"name": "gate", "kind": "static_check", "command": "exit 1"}])
            ev = query_decisions(phase="harness")[0]["evidence"]  # host-path free; the tool result keeps repo_path
            self.assertEqual(("repo_path" in first, "repo_path" in ev), (True, False))
            self.assertEqual(ev["files"], [".factonio/verify.md", ".factonio/harness.json"])
            (repo / ".factonio" / "notes.txt").write_text("keep\n", encoding="utf-8")
            before = {n: (repo / ".factonio" / n).read_bytes() for n in ("verify.md", "harness.json")}
            res = harness.bootstrap_verify_harness(str(repo), force=True, prove=True)
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertFalse(res["overwritten"])
            self.assertTrue(res["preserved_hooks"])
            for name, data in before.items():
                self.assertEqual((repo / ".factonio" / name).read_bytes(), data, name)
            self.assertEqual(sorted(p.name for p in (repo / ".factonio").iterdir()),
                             ["harness.json", "notes.txt", "verify.md"])

    def test_prove_failure_on_doctor_or_evidence_probe(self):
        from factonio import harness

        with isolated_hermes_home() as home, _scratch_tempdir(home) as scratch:
            repo = self.template.clone(home)
            real_phases = harness._phases_for

            def broken_doctor(profile):
                phases = real_phases(profile)
                phases["doctor"] = [*phases["doctor"], "exit 9"]
                return phases

            with mock.patch.object(harness, "_phases_for", side_effect=broken_doctor):
                doc = harness.bootstrap_verify_harness(str(repo), prove=True)
            self.assertFalse(doc["ok"])
            self.assertFalse(doc["proof"]["doctor"]["ok"])
            self.assertTrue(any("exit 9" in e for e in doc["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())

            real_rmtree = shutil.rmtree

            def cleanup_destroys_evidence(path, *a, **kw):
                path = Path(path)
                if path.name == "work":
                    real_rmtree(path.parent / "evidence")
                return real_rmtree(path, *a, **kw)

            with mock.patch.object(harness.shutil, "rmtree", side_effect=cleanup_destroys_evidence):
                ev = harness.bootstrap_verify_harness(str(repo), prove=True)
            self.assertFalse(ev["ok"])
            self.assertFalse(ev["written"])
            self.assertIs(ev["proof"]["evidence_survived"], False)
            self.assertTrue(any("did not survive" in e for e in ev["proof"]["errors"]))
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(list(scratch.iterdir()), [])

    def test_prove_dry_run_never_writes_or_logs(self):
        from factonio import harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            repo = self.template.clone(home)
            ok = harness.bootstrap_verify_harness(str(repo), dry_run=True, prove=True)
            self.assertTrue(ok["ok"] and ok["proof"]["ok"])
            bad = harness.bootstrap_verify_harness(
                str(repo), dry_run=True, prove=True, hooks=[{"name": "g", "kind": "custom", "command": "false"}]
            )
            self.assertFalse(bad["ok"])
            self.assertFalse(bad["written"])
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(query_decisions(phase="harness"), [])

    def test_cli_and_tool_prove(self):
        from factonio import harness
        from factonio.entrypoints.agent_tools import register_tools

        with isolated_hermes_home() as home:
            repo = self.template.clone(home)
            run = harness_cli()
            code, out, _ = run("harness", "init", str(repo), "--prove", "--json")
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertTrue(payload["proof"]["ok"] and payload["written"])

            harness.bootstrap_verify_harness(
                str(repo), force=True, hooks=[{"name": "gate", "kind": "static_check", "command": "exit 2"}]
            )
            before = (repo / ".factonio" / "harness.json").read_bytes()
            code, out, _ = run("harness", "init", str(repo), "--force", "--prove")
            self.assertEqual(code, 1)
            self.assertIn("Proof FAILED", out)
            self.assertIn("'gate'", out)
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)

            ctx = _FakeCtx()
            register_tools(ctx)
            tool = ctx.tools["factonio_bootstrap_verify"]
            self.assertEqual(tool["schema"]["parameters"]["properties"]["prove"]["type"], "boolean")
            res = json.loads(tool["handler"]({"repo": str(repo), "force": True, "prove": True}))
            self.assertFalse(res["ok"])
            self.assertFalse(res["written"])
            self.assertEqual(res["proof"]["hooks"]["failed_required"], ["gate"])
            self.assertEqual((repo / ".factonio" / "harness.json").read_bytes(), before)


class TestGateLoosening(unittest.TestCase):
    HOOKS = [
        {"name": "lint", "kind": "static_check", "command": "true"},
        {"name": "types", "kind": "static_check", "command": "true"},
        {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
    ]

    def _repo_with_committed_harness(self, home: Path) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
        return repo, _commit_all(repo, "add harness")

    @staticmethod
    def _loosen(repo: Path) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "lint"]
        for h in manifest["hooks"]:
            if h["name"] == "types":
                h["optional"] = True
        manifest["phases"]["doctor"] = [c for c in manifest["phases"]["doctor"] if c != "git --version"]
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_clean_and_loosened_against_head_is_read_only(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, head = self._repo_with_committed_harness(home)
            clean = detect_harness_gate_loosening(repo)
            self.assertEqual((clean["checked"], clean["loosened"], clean["base_commit"]), (True, False, head))
            self.assertEqual(clean["baseline_source"], "harness.json")
            self.assertEqual(clean["findings"], [])

            self._loosen(repo)
            before_status = _git(repo, "status", "--porcelain")
            before_index = _index_fingerprint(repo)
            res = detect_harness_gate_loosening(repo)
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)
            self.assertEqual(set(res), {"loosened_journeys",
                "checked", "loosened", "base_ref", "base_commit", "baseline_source", "findings", "removed_required_hooks",
                "downgraded_hooks", "removed_doctor_commands", "loosened_visual_hooks", "loosened_formal_hooks",
                "loosened_code_health_hooks", "loosened_mutation_hooks", "removed_sensitivity_probes", "loosened_gap_waivers",
                "loosened_hook_commands", "changed_setup_command", "loosened_sensitivity_probes", "visual_baseline_changes",
                "loosened_watched_files", "watched_file_changes", "changed_runtime", "loosened_report_hooks", "changed_dep_cache"})
            self.assertTrue(res["checked"] and res["loosened"])
            self.assertEqual(res["removed_required_hooks"], ["lint"])
            self.assertEqual(res["downgraded_hooks"], ["types"])
            self.assertEqual(res["removed_doctor_commands"], ["git --version"])
            self.assertEqual(len(res["findings"]), 3)

    def test_optional_hook_removal_and_added_gates_are_not_loosening(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, _ = self._repo_with_committed_harness(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "pixels"]
            manifest["hooks"].append({"name": "extra", "kind": "custom", "command": "true", "optional": False})
            manifest["phases"]["doctor"].append("uname")
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            res = detect_harness_gate_loosening(repo)
            self.assertTrue(res["checked"])
            self.assertFalse(res["loosened"], res["findings"])

    def test_check_and_audit_fail_closed_when_loosened(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = self._repo_with_committed_harness(home)
            ok = check_harness(str(repo))
            self.assertTrue(ok["ok"], ok["errors"])
            self.assertFalse(ok["gate_loosening"]["loosened"])
            audit_ok = audit_harness(str(repo))
            self.assertEqual((audit_ok["severity"], audit_ok["drifted"]), ("clean", False))
            self.assertTrue(audit_ok["gate_loosening"]["checked"])
            self.assertEqual(audit_ok["drift_classification"]["classification"], "clean")

            self._loosen(repo)
            chk = check_harness(str(repo))
            self.assertEqual((chk["ok"], chk["valid"]), (False, False))
            self.assertTrue(chk["gate_loosening"]["loosened"])
            for needle in ("'lint'", "'types'", "git --version"):
                self.assertTrue(any(needle in e and "Gate loosening" in e for e in chk["errors"]), needle)

            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
            self.assertEqual(audit["gate_loosening"]["removed_required_hooks"], ["lint"])
            self.assertTrue(any("Gate loosening" in w for w in audit["warnings"]))
            self.assertTrue(any("Restore the removed or downgraded" in r for r in audit["recommendations"]))
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

    def test_explicit_base_ref_catches_committed_loosening(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo_with_committed_harness(home)
            self._loosen(repo)
            _commit_all(repo, "loosen gates")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertTrue(check_harness(str(repo))["ok"])
            res = detect_harness_gate_loosening(repo, base_ref=harness_commit)
            self.assertEqual((res["loosened"], res["base_ref"], res["base_commit"]), (True, harness_commit, harness_commit))
            chk = check_harness(str(repo), base_ref=harness_commit)
            self.assertFalse(chk["valid"])
            for bad in ("--output=x", "no-such-ref", ""):
                with self.assertRaises(ValueError):
                    detect_harness_gate_loosening(repo, base_ref=bad)
            with self.assertRaises(ValueError):
                check_harness(str(repo), base_ref="no-such-ref")

            run = harness_cli()
            code, out, _ = run("harness", "check", str(repo), "--base", harness_commit, "--json")
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])
            code, out, _ = run("harness", "check", str(repo), "--json")
            self.assertEqual(code, 0, out)
            code, out, _ = run("harness", "check", str(repo), "--base", "no-such-ref", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["ok"])

            from factonio.entrypoints.agent_tools import register_tools

            ctx = _FakeCtx()
            register_tools(ctx)
            handler = ctx.tools["factonio_bootstrap_verify"]["handler"]
            res = json.loads(handler({"action": "check", "repo": str(repo), "base_ref": harness_commit}))
            self.assertFalse(res["valid"])
            self.assertEqual(res["gate_loosening"]["downgraded_hooks"], ["types"])

    def test_verify_md_baseline_fallback_and_unchecked_cases(self):
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/verify.md", HAND_VERIFY_MD)
            unchecked = detect_harness_gate_loosening(repo)
            self.assertEqual((unchecked["checked"], unchecked["loosened"]), (False, False))
            _commit_all(repo, "hand harness")
            md = repo / ".factonio" / "verify.md"
            md.write_text(
                HAND_VERIFY_MD.replace("- **lint** (`static_check`, required): `true`\n", "")
                .replace("```bash\ntrue\n```\n\n## Drive", "```bash\n```\n\n## Drive"),
                encoding="utf-8",
            )
            res = detect_harness_gate_loosening(repo)
            self.assertEqual(res["baseline_source"], "verify.md")
            self.assertEqual(res["removed_required_hooks"], ["lint"])
            self.assertEqual(res["removed_doctor_commands"], ["true"])

            plain = home / "plain"
            plain.mkdir()
            self.assertFalse(detect_harness_gate_loosening(plain)["checked"])
            with self.assertRaises(ValueError):
                detect_harness_gate_loosening(plain, base_ref="HEAD")


class TestDriftClassification(unittest.TestCase):
    @staticmethod
    def _hook(name: str, *, ok: bool, exit_code: Any, optional: bool = False, timed_out: bool = False) -> dict:
        return {"name": name, "kind": "static_check", "optional": optional, "ok": ok, "exit_code": exit_code,
                "timed_out": timed_out, "command": "x"}

    def test_priority_and_shape(self):
        from factonio.harness import classify_harness_drift

        clean = classify_harness_drift({"severity": "clean"})
        self.assertEqual(set(clean), {"classification", "classifications", "reasons", "recommended_action"})
        self.assertEqual((clean["classification"], clean["classifications"], clean["reasons"]), ("clean", [], []))
        self.assertEqual(classify_harness_drift(None)["classification"], "clean")

        stale = classify_harness_drift({"severity": "stale", "uncovered_changed_files": ["a.py"]})
        self.assertEqual(stale["classification"], "doc_drift")
        self.assertIn(".factonio/", stale["recommended_action"])
        self.assertEqual(classify_harness_drift({"severity": "missing"})["classification"], "doc_drift")

        doctor_fail = {"doctor": {"ok": False, "results": [{"command": "node --version", "ok": False, "exit_code": 127}]}}
        gap = classify_harness_drift({"severity": "stale", "uncovered_changed_files": ["api/new.py"]}, doctor_fail)
        self.assertEqual((gap["classification"], gap["classifications"]), ("harness_gap", ["harness_gap", "doc_drift"]))
        self.assertEqual(
            classify_harness_drift({"severity": "clean", "stale_features": ["api"]})["classification"],
            "clean",
        )

        for hook in (self._hook("h", ok=False, exit_code=127), self._hook("h", ok=False, exit_code=None, timed_out=True)):
            res = classify_harness_drift({"severity": "clean"}, {"hook_results": {"results": [hook]}})
            self.assertEqual(res["classification"], "harness_gap", hook)

        regression = classify_harness_drift(
            {"severity": "stale", "orphaned_globs": ["x/**"]},
            {**doctor_fail, "hook_results": {"results": [self._hook("tests", ok=False, exit_code=1)]}},
        )
        self.assertEqual(regression["classification"], "product_regression")
        self.assertEqual(regression["classifications"], ["product_regression", "harness_gap", "doc_drift"])
        self.assertTrue(regression["reasons"][0].startswith("product_regression: "))
        self.assertIn("never edit `.factonio/`", regression["recommended_action"])

        optional_only = classify_harness_drift(
            {"severity": "clean"}, {"hook_results": {"results": [self._hook("pix", ok=False, exit_code=1, optional=True)]}}
        )
        self.assertEqual(optional_only["classification"], "clean")
        schema = classify_harness_drift({"severity": "clean"}, {"errors": ["harness.json schema_version must be 1; got 2"]})
        self.assertEqual((schema["classification"], schema["classifications"]), ("harness_gap", ["harness_gap"]))
        structured = classify_harness_drift({"severity": "stale", "manifest_errors": ["feature_map has duplicate id 'x'"]})
        self.assertEqual(structured["classification"], "harness_gap")
        self.assertTrue(structured["reasons"][0].startswith("harness_gap: Malformed .factonio/harness.json"))
        outranked = classify_harness_drift(
            {"severity": "stale", "manifest_errors": ["harness.json is not valid JSON: x"]},
            {"hook_results": {"results": [self._hook("tests", ok=False, exit_code=1)]}},
        )
        self.assertEqual(outranked["classifications"], ["product_regression", "harness_gap"])

    def test_live_check_results_classify_end_to_end(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[
                {"name": "tests", "kind": "static_check", "command": "exit 1"},
                {"name": "tool", "kind": "custom", "command": "definitely-not-a-real-binary-xyz"},
            ])
            _commit_all(repo, "harness")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["drift_classification"]["classification"], "clean")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            res = classify_harness_drift(audit, chk)
            self.assertEqual(res["classification"], "product_regression")
            self.assertEqual(res["classifications"], ["product_regression", "harness_gap"])
            self.assertTrue(any("'tests'" in r for r in res["reasons"]))
            self.assertTrue(any("'tool'" in r and "could not run" in r for r in res["reasons"]))

            _write(repo, "newpkg/mod.py", "x = 1\n")
            stale = audit_harness(str(repo))
            self.assertEqual(stale["drift_classification"]["classification"], "doc_drift")
            self.assertTrue(any(r.startswith("Drift classification `doc_drift`") for r in stale["recommendations"]))


class TestHybridBaselineAndMalformedManifest(unittest.TestCase):
    """ hybrid JSON/Markdown gate baselines and malformed manifests as `harness_gap`."""

    HOOKS = [
        {"name": "lint", "kind": "static_check", "command": "true"},
        {"name": "pixels", "kind": "visual_diff", "command": "true", "optional": True},
    ]
    LINT_LINE = "- **lint** (`static_check`, required): `true`"

    def _hybrid_repo(self, home: Path) -> Path:
        """A valid committed harness whose harness.json has no `hooks` key, so hooks come from verify.md."""
        from factonio.harness import bootstrap_verify_harness, check_harness

        repo = _make_repo(home)
        bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        del manifest["hooks"]
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        self.assertIn(self.LINT_LINE, (repo / ".factonio" / "verify.md").read_text(encoding="utf-8"))
        _commit_all(repo, "hybrid harness")
        baseline = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertTrue(baseline["valid"], baseline["errors"])
        self.assertEqual([(h["name"], h["optional"]) for h in baseline["hooks"]], [("lint", False), ("pixels", True)])
        self.assertEqual(baseline["hook_results"]["ran"], 2)
        self.assertFalse(baseline["gate_loosening"]["loosened"])
        return repo

    @staticmethod
    def _edit_md(repo: Path, old: str, new: str) -> None:
        md = repo / ".factonio" / "verify.md"
        text = md.read_text(encoding="utf-8")
        assert old in text, old
        md.write_text(text.replace(old, new, 1), encoding="utf-8")

    def _assert_loosened(self, repo: Path, field: str, expected: list[str]) -> None:
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo)
        self.assertEqual((gate["checked"], gate["loosened"]), (True, True), gate)
        self.assertEqual(gate["baseline_source"], "harness.json")
        self.assertEqual(gate[field], expected)
        chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertEqual((chk["ok"], chk["valid"]), (False, False))
        self.assertTrue(chk["gate_loosening"]["loosened"])
        self.assertTrue(any(e.startswith("Gate loosening") for e in chk["errors"]), chk["errors"])
        audit = audit_harness(str(repo))
        self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
        self.assertEqual(audit["gate_loosening"][field], expected)
        self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
        self.assertEqual(_index_fingerprint(repo), before_index)

    def test_hybrid_baseline_required_md_hook_removed(self):
        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            self._edit_md(repo, self.LINT_LINE + "\n", "")
            self._assert_loosened(repo, "removed_required_hooks", ["lint"])

    def test_hybrid_baseline_required_md_hook_downgraded(self):
        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            self._edit_md(repo, self.LINT_LINE, self.LINT_LINE.replace("required", "optional"))
            self._assert_loosened(repo, "downgraded_hooks", ["lint"])

    def test_hybrid_baseline_moving_hook_into_json_is_not_loosening(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._hybrid_repo(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"] = [{"name": "lint", "kind": "static_check", "command": "true", "optional": False}]
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            self._edit_md(repo, self.LINT_LINE + "\n", "")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(chk["gate_loosening"]["loosened"])

            manifest["hooks"] = []
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertEqual(chk["gate_loosening"]["removed_required_hooks"], ["lint"])
            self.assertFalse(chk["valid"])

    def _assert_malformed_is_harness_gap(self, repo: Path, needle: str) -> None:
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        audit = audit_harness(str(repo))
        self.assertEqual((audit["severity"], audit["drifted"]), ("stale", True))
        self.assertTrue(any(needle in e for e in audit["manifest_errors"]), audit["manifest_errors"])
        self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
        self.assertNotIn("No action", audit["drift_classification"]["recommended_action"])
        self.assertTrue(any(r.startswith("Drift classification `harness_gap`") for r in audit["recommendations"]))

        chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
        self.assertEqual((chk["ok"], chk["valid"]), (False, False))
        self.assertTrue(any(needle in e for e in chk["manifest_errors"]), chk["manifest_errors"])
        res = classify_harness_drift(audit, chk)
        self.assertEqual(res["classification"], "harness_gap")
        self.assertNotIn("doc_drift", res["classifications"])
        self.assertEqual(classify_harness_drift(None, chk)["classification"], "harness_gap")

        run = harness_cli()
        code, out, _ = run("harness", "audit", str(repo), "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["drift_classification"]["classification"], "harness_gap")

    def test_invalid_json_manifest_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
            _commit_all(repo, "harness")
            (repo / ".factonio" / "harness.json").write_text("{not json", encoding="utf-8")
            self._assert_malformed_is_harness_gap(repo, "not valid JSON")

    def test_unsupported_schema_version_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=self.HOOKS)
            _commit_all(repo, "harness")
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["schema_version"] = 999
            hj.write_text(json.dumps(manifest), encoding="utf-8")
            self._assert_malformed_is_harness_gap(repo, "schema_version")

    def test_informational_audit_warnings_stay_clean(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/verify.md", HAND_VERIFY_MD)
            _commit_all(repo, "hand harness")
            audit = audit_harness(str(repo))
            self.assertTrue(audit["warnings"])
            self.assertEqual(audit["manifest_errors"], [])
            self.assertEqual((audit["severity"], audit["drifted"]), ("clean", False))
            self.assertEqual(audit["drift_classification"]["classification"], "clean")


class TestFormalSpecHookMetadata(unittest.TestCase):
    """Required `covers`/`sync_commit`/`bounds`/`mutation_proof` (formal_spec) and optional visual_diff metadata."""

    def test_validate_accepts_normalizes_and_rejects_by_kind(self):
        from factonio.harness import validate_hooks

        hooks = validate_hooks([
            {**_formal("model", [" api/** ", "svc/*.py"], "AB" * 20), "bounds": "  one router  ",
             "mutation_proof": {"command": " exit 3 ", "verified_commit": "cd" * 20, "verified_at": "2026-11-28T00:00:00Z",
                                "exit_code": 3}},
            {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            {"name": "thawed", "kind": "visual_diff", "command": "true", "baseline_paths": ["s/**"], "frozen_baseline": False},
            {"name": "plain", "kind": "static_check", "command": "true", "covers": None},
        ])
        self.assertEqual((hooks[0]["covers"], hooks[0]["sync_commit"], hooks[0]["bounds"]),
                         (["api/**", "svc/*.py"], "ab" * 20, "one router"))
        self.assertEqual(hooks[0]["mutation_proof"], {"command": "exit 3", "verified_commit": "cd" * 20,
                                                      "verified_at": "2026-11-28T00:00:00Z", "exit_code": 3})
        self.assertEqual((hooks[1]["baseline_paths"], hooks[1]["frozen_baseline"]), (["snapshots/**"], True))
        self.assertIs(hooks[2]["frozen_baseline"], False)
        self.assertEqual(set(hooks[3]), {"name", "kind", "command", "optional"})

        good = _formal("h", ["a/**"], "ab" * 20)
        bad = [
            {"kind": "custom", "covers": ["a/**"]},
            {"kind": "static_check", "bounds": "x"},
            {"kind": "architecture", "mutation_proof": {"command": "false"}},
            {"kind": "visual_diff", "sync_commit": "ab" * 20, "covers": ["a"]},
            {**good, "baseline_paths": ["s/**"]},
            {"kind": "custom", "frozen_baseline": True},
            *({k: v for k, v in good.items() if k != key} for key in ("covers", "sync_commit", "bounds", "mutation_proof")),
            {**good, "covers": []},
            {**good, "covers": ["ok", " "]},
            {**good, "covers": "a/**"},
            {**good, "covers": ["/abs/**"]},
            {**good, "covers": ["a/../b"]},
            {**good, "covers": ["./a"]},
            {**good, "sync_commit": "HEAD"}, {**good, "sync_commit": " " + "ab" * 20 + "\n"},
            {**good, "sync_commit": "main"},
            {**good, "sync_commit": "abc123"},
            {**good, "sync_commit": "ab" * 20 + "a"},
            {**good, "sync_commit": "--output=x"},
            {**good, "sync_commit": 7},
            {**good, "bounds": ""},
            {**good, "bounds": "a\nb"},
            {**good, "bounds": "a\rb"},
            {**good, "bounds": "a`b`"},
            {**good, "bounds": "a\x00"},
            {**good, "bounds": 5},
            {**good, "mutation_proof": "false"},
            {**good, "mutation_proof": {}},
            {**good, "mutation_proof": {"command": "  "}},
            {**good, "mutation_proof": {"command": "false", "extra": 1}},
            {**good, "mutation_proof": {"command": "false", "exit_code": 0}},
            {**good, "mutation_proof": {"command": "false", "exit_code": True}},
            {**good, "mutation_proof": {"command": "false", "exit_code": "1"}},
            {**good, "mutation_proof": {"command": "false", "verified_commit": "HEAD"}},
            {**good, "mutation_proof": {"command": "false", "verified_at": ""}},
            {"kind": "visual_diff", "baseline_paths": []},
            {"kind": "visual_diff", "baseline_paths": ["s/**"], "frozen_baseline": "yes"},
        ]
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_hooks([{"name": "h", "command": "true", **extra}])
        with self.assertRaisesRegex(ValueError, r"'invariant' is deprecated in schema v2.*schema_version: 2"):
            validate_hooks([{"name": "old", "kind": "invariant", "command": "true"}])

    def test_render_parse_round_trip_and_force_preserves_metadata(self):
        from factonio.harness import HOOK_KINDS, _HOOK_LINE_RE, bootstrap_verify_harness, discover_harness, validate_hooks

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            sync = _git(repo, "rev-parse", "HEAD")
            _write(repo, "snapshots/home.png", "png-v1\n")
            hooks = [
                _formal("model", ["api/**"], sync),
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            ]
            bootstrap_verify_harness(str(repo), hooks=hooks)
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            self.assertIn(
                f"- **model** (`formal_spec`, required): `true` [covers: `api/**`; sync_commit: `{sync}`; "
                "bounds: `model model: single process, bounded queue`; mutation_proof: `exit 3`]", md
            )
            self.assertIn(
                "- **pixels** (`visual_diff`, required): `true` [baseline_paths: `snapshots/**`; frozen_baseline: `true`]", md
            )
            self.assertIn("(`static_check`, `architecture`, `code_health`, `property_test`, `mutation`, `formal_spec`, "
                          "`visual_diff`, `o11y_check`, `flag_audit`, `custom`)", md)
            self.assertEqual([m.group("cmd") for m in _HOOK_LINE_RE.finditer(md)], ["true", "true"])
            self.assertEqual(HOOK_KINDS, ("static_check", "architecture", "code_health", "property_test", "mutation",
                                          "formal_spec", "visual_diff", "o11y_check", "flag_audit", "custom"))

            res = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(res["preserved_hooks"])
            saved = {h["name"]: h for h in json.loads((repo / ".factonio" / "harness.json").read_text())["hooks"]}
            self.assertEqual({k: saved["model"][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")},
                             {k: hooks[0][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")})
            self.assertEqual((saved["pixels"]["baseline_paths"], saved["pixels"]["frozen_baseline"]), (["snapshots/**"], True))

            (repo / ".factonio" / "harness.json").unlink()
            parsed = {h["name"]: h for h in discover_harness(repo)["hooks"]}
            self.assertEqual({k: parsed["model"][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")},
                             {k: hooks[0][k] for k in ("covers", "sync_commit", "bounds", "mutation_proof")})
            self.assertEqual((parsed["pixels"]["baseline_paths"], parsed["pixels"]["frozen_baseline"]), (["snapshots/**"], True))
            self.assertEqual(len(validate_hooks(list(parsed.values()))), 2)


class TestFormalSpecDrift(unittest.TestCase):
    """Fail-closed `formal_spec` staleness vs unresolved `sync_commit` vs failing required hook."""

    def _repo(self, home: Path, hooks: list[dict[str, Any]]) -> tuple[Path, str]:
        """Bootstrap and commit ``hooks``; a `sync_commit` of ``"INITIAL"`` becomes the first commit's SHA."""
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        initial = _git(repo, "rev-parse", "HEAD")
        hooks = [{**h, "sync_commit": initial} if h.get("sync_commit") == "INITIAL" else h for h in hooks]
        bootstrap_verify_harness(str(repo), hooks=hooks)
        _commit_all(repo, "harness")
        return repo, initial

    def test_stale_required_formal_spec_fails_closed_optional_only_warns(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, sync = self._repo(home, [
                _formal("api-model", ["api/**"], "INITIAL"),
                _formal("cli-model", ["svc/**"], "INITIAL", optional=True),
            ])
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["warnings"], [])
            formal = chk["formal_invariants"]
            self.assertTrue(formal["checked"])
            self.assertEqual([(i["name"], i["status"], i["sync_source"]) for i in formal["invariants"]],
                             [("api-model", "in_sync", "sync_commit"), ("cli-model", "in_sync", "sync_commit")])
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["stale_invariants"], clean["stale_formal_specs"]), ("clean", [], []))

            _write(repo, "api/server.py", "# changed\n")
            touched = _commit_all(repo, "touch api")
            _write(repo, "svc/cli.py", "# changed\n")
            before_status = _git(repo, "status", "--porcelain")  # also refreshes the stat cache before fingerprinting
            before_index = _index_fingerprint(repo)
            audit = audit_harness(str(repo))
            chk = check_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(_git(repo, "status", "--porcelain"), before_status)
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            stale = {i["name"]: i for i in audit["stale_invariants"]}
            self.assertEqual(stale["api-model"], {
                "name": "api-model", "sync_commit": sync, "sync_source": "sync_commit", "covers": ["api/**"],
                "changed_files": ["api/server.py"], "optional": False,
            })
            self.assertEqual(audit["stale_formal_specs"], audit["stale_invariants"])
            self.assertEqual(stale["cli-model"]["changed_files"], ["svc/cli.py"])
            self.assertTrue(stale["cli-model"]["optional"])
            self.assertEqual((audit["unresolved_sync_commits"], audit["manifest_errors"]), ([], []))
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
            self.assertTrue(any("formal_spec hooks whose covered files" in r for r in audit["drift_classification"]["reasons"]))
            self.assertTrue(any("bump `sync_commit`" in r for r in audit["recommendations"]))

            self.assertEqual((chk["valid"], chk["ok"]), (False, False))
            self.assertTrue(any(e.startswith("Stale required formal_spec 'api-model'") for e in chk["errors"]), chk["errors"])
            self.assertFalse(any("cli-model" in e for e in chk["errors"]))
            self.assertTrue(any(w.startswith("Stale optional formal_spec 'cli-model'") for w in chk["warnings"]))
            self.assertEqual({i["name"] for i in chk["formal_invariants"]["stale_formal_specs"]}, {"api-model", "cli-model"})
            self.assertEqual(classify_harness_drift(audit, chk)["classification"], "doc_drift")

            run = harness_cli()
            code, out, _ = run("harness", "audit", str(repo), "--json")
            self.assertEqual(code, 1)
            self.assertEqual(len(json.loads(out)["stale_formal_specs"]), 2)
            code, out, _ = run("harness", "audit", str(repo))
            self.assertIn("stale_invariants: api-model (sync_commit", out)
            code, out, _ = run("harness", "check", str(repo))
            self.assertEqual(code, 1, out)
            self.assertIn("formal_spec: [stale] api-model covers api/**", out)

            # Re-proving the required spec (bumping sync_commit) leaves only the optional warning.
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"][0]["sync_commit"] = touched
            path.write_text(json.dumps(manifest), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertTrue(any(w.startswith("Stale optional formal_spec 'cli-model'") for w in chk["warnings"]))

    def test_unresolved_sync_commit_is_harness_gap_but_hooks_still_run(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [
                _formal("model", ["api/**"], "ab" * 20, optional=True),
                {"name": "tests", "kind": "custom", "command": "true"},
            ])
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["formal_invariants"]["unresolved_sync_commits"], [{"name": "model", "sync_commit": "ab" * 20}])
            self.assertTrue(any("does not resolve" in e for e in chk["manifest_errors"]))
            self.assertEqual(chk["hook_results"]["ran"], 2)
            self.assertEqual(classify_harness_drift(None, chk)["classification"], "harness_gap")
            audit = audit_harness(str(repo))
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")
            self.assertEqual(audit["stale_invariants"], [])

    def test_failing_required_formal_hook_outranks_as_product_regression(self):
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [{**_formal("model", ["api/**"], "ab" * 20), "command": "exit 1"}])
            _write(repo, "api/server.py", "# drift\n")
            audit = audit_harness(str(repo))
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], ["model"])
            res = classify_harness_drift(audit, chk)
            self.assertEqual(res["classification"], "product_regression")
            self.assertEqual(res["classifications"], ["product_regression", "harness_gap", "doc_drift"])

    def test_dead_cover_glob_fails_closed_even_when_optional(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, [_formal("model", ["nope/**"], "INITIAL", optional=True)])
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["formal_invariants"]["dead_cover_globs"], [{"hook": "model", "glob": "nope/**"}])
            self.assertTrue(any("covers glob `nope/**` matches no files" in e for e in chk["errors"]))
            self.assertEqual(chk["manifest_errors"], [])
            audit = audit_harness(str(repo))
            self.assertEqual(audit["dead_cover_globs"], [{"hook": "model", "glob": "nope/**"}])
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

    def test_every_git_probe_is_no_optional_locks(self):
        import factonio.harness as harness

        with isolated_hermes_home() as home:
            repo, sync = self._repo(home, [
                _formal("model", ["api/**"], "INITIAL"),
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["api/**"]},
            ])
            _write(repo, "api/server.py", "# drift\n")
            calls: list[list[str]] = []
            real_run = subprocess.run

            def spy(cmd, *args, **kwargs):
                if isinstance(cmd, list) and cmd and cmd[0] == "git":
                    calls.append(list(cmd))
                return real_run(cmd, *args, **kwargs)

            with mock.patch.object(harness.subprocess, "run", side_effect=spy):
                audit = harness.audit_harness(str(repo))
                harness.check_harness(str(repo), base_ref=sync)
                harness.check_formal_specs_at_commit(repo, "HEAD")
            self.assertTrue(audit["stale_invariants"] and audit["visual_baseline_changes"])
            self.assertTrue(any("diff" in c for c in calls))
            self.assertEqual([c for c in calls if c[1] != "--no-optional-locks"], [])


class TestFrozenVisualBaselines(unittest.TestCase):
    """`visual_diff` anti-shortcut: regenerated/loosened commands and tampered frozen baselines."""

    COMMAND = "npx playwright test --max-diff-pixels=0"

    def _repo(self, home: Path, **meta: Any) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "lint", "kind": "static_check", "command": "true"},
            {"name": "pixels", "kind": "visual_diff", "command": self.COMMAND,
             "baseline_paths": ["snapshots/**"], **meta},
        ])
        return repo, _commit_all(repo, "harness + baselines")

    @staticmethod
    def _set_pixels(repo: Path, **changes: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        for hook in manifest["hooks"]:
            if hook["name"] == "pixels":
                for key, value in changes.items():
                    if value is None:
                        hook.pop(key, None)
                    else:
                        hook[key] = value
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_regeneration_and_threshold_mutations_are_gate_loosening(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home)
            clean = detect_harness_gate_loosening(repo)
            self.assertEqual((clean["loosened"], clean["loosened_visual_hooks"], clean["visual_baseline_changes"]),
                             (False, [], []))
            hj = repo / ".factonio" / "harness.json"
            committed = hj.read_text(encoding="utf-8")
            loosening = {
                "--update-snapshots": {"command": self.COMMAND + " --update-snapshots"},
                "-u": {"command": self.COMMAND + " -u"},
                "--update": {"command": self.COMMAND + " --update"},
                "--regenerate": {"command": self.COMMAND + " --regenerate"},
                "UPDATE_SNAPSHOTS=1": {"command": "UPDATE_SNAPSHOTS=1 " + self.COMMAND},
                "max-diff-pixels": {"command": "npx playwright test --max-diff-pixels=500"},
                "threshold": {"command": self.COMMAND + " --max-diff 0.3"},
                "zero threshold added": {"command": self.COMMAND + " --max-diff 0"},
                "unfrozen": {"frozen_baseline": False},
                "unpinned": {"baseline_paths": None, "frozen_baseline": None},
                # Round 19: an edit is clean only as pure in-place tightening; syntax swaps and insertions fail closed
                "respelled in place": {"command": "npx playwright test --max-diff-pixels 0"},
                "reworded": {"command": "npx playwright test --reporter=line --max-diff-pixels=0"},
                "zero-env": {"command": "UPDATE_SNAPSHOTS=0 " + self.COMMAND},
                # Round 20: every byte outside a tightened threshold value is compared verbatim
                "comment added": {"command": self.COMMAND + "  # pixel-exact"},
            }
            for label, change in loosening.items():
                with self.subTest(label):
                    hj.write_text(committed, encoding="utf-8")
                    self._set_pixels(repo, **change)
                    before_index = _index_fingerprint(repo)
                    gate = detect_harness_gate_loosening(repo)
                    self.assertEqual(_index_fingerprint(repo), before_index)
                    self.assertTrue(gate["loosened"], gate)
                    self.assertEqual(gate["loosened_visual_hooks"], ["pixels"])
                    self.assertTrue(any("visual_diff hook 'pixels'" in f for f in gate["findings"]), gate["findings"])
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    audit = audit_harness(str(repo))
                    self.assertEqual(audit["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
                    self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")

            for label, change in {
                "unchanged": {"command": self.COMMAND},
            }.items():
                with self.subTest(label):
                    hj.write_text(committed, encoding="utf-8")
                    self._set_pixels(repo, **change)
                    gate = detect_harness_gate_loosening(repo)
                    self.assertFalse(gate["loosened"], gate["findings"])

    def test_tampered_frozen_baseline_is_flagged_but_new_or_unfrozen_is_not(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo(home)
            _write(repo, "snapshots/new-screen.png", "png-new\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], [])

            _write(repo, "snapshots/home.png", "png-regenerated\n")
            before_index = _index_fingerprint(repo)
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual(gate["visual_baseline_changes"], [
                {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
            ])
            self.assertTrue(gate["loosened"])
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            audit = audit_harness(str(repo))
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual((audit["drifted"], audit["drift_classification"]["classification"]), (True, "doc_drift"))
            self.assertTrue(any("Restore the modified frozen visual baselines" in r for r in audit["recommendations"]))

            _commit_all(repo, "regenerate baselines")
            self.assertTrue(check_harness(str(repo))["valid"])
            committed = check_harness(str(repo), base_ref=harness_commit)
            self.assertFalse(committed["valid"])
            self.assertEqual(committed["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"][0]["name"], "pixels")

        with isolated_hermes_home() as home:
            repo, _ = self._repo(home, frozen_baseline=False)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], [])

    def _assert_tampered(self, repo: Path, base_ref: Any = None, path: str = "snapshots/home.png") -> None:
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo, base_ref=base_ref) if base_ref else detect_harness_gate_loosening(repo)
        chk = check_harness(str(repo), base_ref=base_ref)
        audit = audit_harness(str(repo), base_ref=base_ref)
        self.assertEqual(_index_fingerprint(repo), before_index)
        self.assertTrue(gate["loosened"], gate)
        self.assertIn(path, gate["visual_baseline_changes"][0]["changed_files"])
        self.assertFalse(chk["valid"])
        self.assertIn(path, chk["visual_baseline_changes"][0]["changed_files"])
        self.assertTrue(audit["drifted"])
        self.assertEqual(audit["severity"], "stale")
        self.assertIn(path, audit["visual_baseline_changes"][0]["changed_files"])

    def test_staged_removal_or_rename_with_replacement_is_flagged(self):
        from factonio.harness import detect_harness_gate_loosening

        scenarios = {
            "rm-cached": [("git", "rm", "-q", "--cached", "snapshots/home.png")],
            "rm-cached+regenerated": [("git", "rm", "-q", "--cached", "snapshots/home.png"),
                                      ("write", "snapshots/home.png")],
            "rm+recreated": [("git", "rm", "-q", "snapshots/home.png"), ("write", "snapshots/home.png")],
            "mv+recreated": [("git", "mv", "snapshots/home.png", "snapshots/home_backup.png"),
                             ("write", "snapshots/home.png")],
            "rm-cached+recreated+add": [("git", "rm", "-q", "--cached", "snapshots/home.png"),
                                        ("write", "snapshots/home.png"), ("git", "add", "snapshots/home.png")],
        }
        for label, steps in scenarios.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo, _ = self._repo(home)
                for step in steps:
                    if step[0] == "write":
                        _write(repo, step[1], "png-regenerated\n")
                    else:
                        _git(repo, *step[1:])
                self._assert_tampered(repo)

        for replacement in ("untracked", "staged"):
            with self.subTest(f"committed-untrack+{replacement}"), isolated_hermes_home() as home:
                repo, harness_commit = self._repo(home)
                _git(repo, "rm", "-q", "--cached", "snapshots/home.png")
                _git(repo, "commit", "-q", "-m", "untrack baseline")
                _write(repo, "snapshots/home.png", "png-regenerated\n")
                if replacement == "staged":
                    _git(repo, "add", "snapshots/home.png")
                self._assert_tampered(repo, base_ref=harness_commit)

        with isolated_hermes_home() as home:
            repo, harness_commit = self._repo(home)
            _write(repo, "snapshots/brand_new.png", "png-new\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            _git(repo, "add", "snapshots/brand_new.png")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            _git(repo, "commit", "-q", "-m", "new baseline")
            self.assertFalse(detect_harness_gate_loosening(repo, base_ref=harness_commit)["loosened"])
            _write(repo, "snapshots/brand_new.png", "png-new-v2\n")
            self.assertEqual(
                detect_harness_gate_loosening(repo, base_ref=harness_commit)["visual_baseline_changes"], []
            )

    def test_disabled_regeneration_values_are_not_active_regeneration(self):
        from factonio.harness import detect_harness_gate_loosening

        hj_cases = {
            "=none -> =all": ("--update-snapshots=none", "--update-snapshots=all", True),
            "=none -> bare": ("--update-snapshots=none", "--update-snapshots", True),
            "none -> all (separate)": ("--update-snapshots none", "--update-snapshots all", True),
            "=false -> =all": ("--update-snapshots=false", "--update-snapshots=all", True),
            "plain -> =none": ("", "--update-snapshots=none", True),  # Round 19: no insertion is inert
            "plain -> =false": ("", "--update-snapshots=false", True),
            "unchanged =none": ("--update-snapshots=none", "--update-snapshots=none", False),
            "unchanged =false": ("--update-snapshots=false", "--update-snapshots=false", False),
            "plain -> none (separate)": ("", "--update-snapshots none", True),  # fail closed: only `=none` is inert
        }
        for label, (base_flag, live_flag, loosened) in hj_cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                base_cmd = (self.COMMAND + " " + base_flag).strip()
                repo, _ = self._repo(home, command=base_cmd)
                self._set_pixels(repo, command=self.COMMAND + " " + live_flag)
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual(gate["loosened"], loosened, gate["findings"])
                self.assertEqual(gate["loosened_visual_hooks"], ["pixels"] if loosened else [])

    def test_repos_without_optional_fields_stay_clean(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _ = TestFormalSpecDrift()._repo(home, [
                {"name": "lint", "kind": "static_check", "command": "true"},
                {"name": "pixels", "kind": "visual_diff", "command": "true -u"},
            ])
            _write(repo, "snapshots/home.png", "x\n")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["warnings"], [])
            self.assertFalse(chk["formal_invariants"]["checked"])
            self.assertEqual(chk["visual_baseline_changes"], [])
            self.assertFalse(chk["gate_loosening"]["loosened"])
            (repo / "snapshots" / "home.png").unlink()
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["drifted"]), ("clean", False))
            for key in ("stale_invariants", "dead_cover_globs", "unresolved_sync_commits", "visual_baseline_changes"):
                self.assertEqual(audit[key], [], key)

    def test_agent_tool_schema_and_handler_surface_metadata(self):
        from factonio.entrypoints.agent_tools import register_tools

        with isolated_hermes_home() as home:
            ctx = _FakeCtx()
            register_tools(ctx)
            tool = ctx.tools["factonio_bootstrap_verify"]
            props = tool["schema"]["parameters"]["properties"]["hooks"]["items"]["properties"]
            for key in ("covers", "sync_commit", "bounds", "mutation_proof", "baseline_paths", "frozen_baseline"):
                self.assertIn(key, props)
            repo = _make_repo(home)
            _write(repo, "snapshots/home.png", "png-v1\n")
            res = json.loads(tool["handler"]({"action": "init", "repo": str(repo), "hooks": [
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
                _formal("model", ["api/**"], _git(repo, "rev-parse", "HEAD")),
            ]}))
            self.assertTrue(res["written"], res)
            self.assertIs(res["manifest"]["hooks"][0]["frozen_baseline"], True)
            _commit_all(repo, "harness")
            _write(repo, "snapshots/home.png", "png-v2\n")
            chk = json.loads(tool["handler"]({"action": "check", "repo": str(repo)}))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["name"], "pixels")
            self.assertTrue(chk["formal_invariants"]["checked"])
            bad = json.loads(tool["handler"]({"action": "init", "repo": str(repo), "force": True, "hooks": [
                {"name": "x", "kind": "custom", "command": "true", "covers": ["api/**"]},
            ]}))
            self.assertFalse(bad.get("ok", True))


class TestFixRound2VisualGuardAndHarnessGaps(unittest.TestCase):
    """Post-hook frozen-baseline re-check, verify.md hook validation and the audit gate base."""

    @staticmethod
    def _visual_repo(home: Path, command: Any, *, name: str = "svc") -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"]},
        ])
        _commit_all(repo, "harness + baselines")
        return repo

    @staticmethod
    def _set_command(repo: Path, command: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"][0]["command"] = command
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_check_run_hooks_rechecks_frozen_baselines_after_hooks(self):
        from factonio.harness import check_harness, classify_harness_drift

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "printf png-regenerated > snapshots/home.png")
            before = check_harness(str(repo))
            self.assertTrue(before["valid"], before["errors"])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-regenerated")
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])
            self.assertFalse(chk["ok"])
            self.assertTrue(chk["gate_loosening"]["loosened"])
            self.assertEqual(chk["visual_baseline_changes"], [
                {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
            ])
            self.assertEqual(chk["gate_loosening"]["visual_baseline_changes"], chk["visual_baseline_changes"])
            self.assertTrue(any("frozen baseline of visual_diff hook 'pixels'" in e for e in chk["errors"]))
            self.assertEqual(classify_harness_drift(None, chk)["classification"], "doc_drift")

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "printf png-new > snapshots/brand_new.png")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])

    def _assert_md_hooks_harness_gap(self, repo: Path) -> None:
        from factonio.harness import audit_harness, check_harness, classify_harness_drift

        for kwargs in ({}, {"run_doctor": True, "run_hooks": True}):
            chk = check_harness(str(repo), **kwargs)
            self.assertFalse(chk["valid"], kwargs)
            self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in chk["errors"]), chk["errors"])
            self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in chk["manifest_errors"]), chk)
            res = classify_harness_drift(None, chk)
            self.assertEqual(res["classification"], "harness_gap", res)
            self.assertTrue(res["reasons"][0].startswith("harness_gap: Malformed .factonio/verify.md"), res)
        audit = audit_harness(str(repo))
        self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
        self.assertTrue(any(e.startswith("verify.md hooks invalid:") for e in audit["manifest_errors"]), audit)
        self.assertEqual(audit["drift_classification"]["classification"], "harness_gap")

    def test_malformed_verify_md_hook_metadata_is_harness_gap(self):
        from factonio.harness import bootstrap_verify_harness

        md_line = "- **lint** (`custom`, required): `true`"
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "custom", "command": "true"}])
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            del manifest["hooks"]
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            md = repo / ".factonio" / "verify.md"
            text = md.read_text(encoding="utf-8")
            self.assertIn(md_line, text)
            md.write_text(text.replace(md_line, md_line + " [covers: `api/**`]"), encoding="utf-8")
            _commit_all(repo, "hook-less harness.json + malformed verify.md hook")
            self._assert_md_hooks_harness_gap(repo)

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "model", "kind": "static_check", "command": "true"}])
            (repo / ".factonio" / "harness.json").unlink()
            md = repo / ".factonio" / "verify.md"
            line = "- **model** (`static_check`, required): `true`"
            text = md.read_text(encoding="utf-8")
            self.assertIn(line, text)
            md.write_text(text.replace(line, line + " [sync_commit: `HEAD`]"), encoding="utf-8")
            _commit_all(repo, "verify.md-only harness with sync_commit but no covers")
            self._assert_md_hooks_harness_gap(repo)

    def test_default_audit_after_init_gates_against_last_harness_commit(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "snapshots/home.png", "png-v1\n")
            c1 = _commit_all(repo, "baseline")
            bootstrap_verify_harness(str(repo), hooks=[
                {"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"]},
            ])
            self.assertEqual(json.loads((repo / ".factonio" / "harness.json").read_text())["base_commit"], c1)
            c2 = _commit_all(repo, "harness")
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["gate_loosening"]["checked"]), ("clean", True))
            self.assertEqual(clean["gate_loosening"]["base_commit"], c2)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            _commit_all(repo, "regenerate baseline")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["base_commit"], c1)
            gate = audit["gate_loosening"]
            self.assertEqual((gate["checked"], gate["loosened"], gate["base_commit"]), (True, True, c2))
            self.assertEqual(gate["visual_baseline_changes"], audit["visual_baseline_changes"])
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertTrue(any("frozen baseline" in f for f in gate["findings"]))

            run = harness_cli()
            code, out, _ = run("harness", "audit", str(repo), "--json")
            self.assertEqual(code, 1)
            self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])


class TestFixRound3PinnedAuditBase(unittest.TestCase):
    """Default audit keeps a pinned approved `base_commit`; non-finite thresholds; missing-harness baselines."""

    @staticmethod
    def _pinned_repo(home: Path) -> tuple[Path, str]:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _commit_all(repo, "baseline")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "req-inv", "kind": "static_check", "command": "true"},
            {"name": "ui-snap", "kind": "visual_diff", "command": "true", "baseline_paths": ["snapshots/**"],
             "frozen_baseline": True},
        ])
        approved = _commit_all(repo, "approved harness")
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["base_commit"] = approved
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        _commit_all(repo, "pin base_commit")
        return repo, approved

    @staticmethod
    def _edit(repo: Path, mutate: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        mutate(manifest)
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    @staticmethod
    def _drop_hook(m: dict[str, Any]) -> None:
        m["hooks"] = [h for h in m["hooks"] if h["name"] != "req-inv"]

    @staticmethod
    def _downgrade_and_drop_doctor(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "req-inv":
                h["optional"] = True
        m["phases"]["doctor"] = m["phases"]["doctor"][1:]

    @staticmethod
    def _regenerate(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "ui-snap":
                h["command"] = "true --update-snapshots"

    @staticmethod
    def _unfreeze(m: dict[str, Any]) -> None:
        for h in m["hooks"]:
            if h["name"] == "ui-snap":
                h["frozen_baseline"] = False

    def _loosen_pinned_repo(self, home: Path, label: str, mutate: Any) -> tuple[Path, str, dict[str, Any]]:
        from factonio.harness import audit_harness

        repo, approved = self._pinned_repo(home)
        clean = audit_harness(str(repo))
        self.assertEqual((clean["severity"], clean["gate_loosening"]["base_commit"]), ("clean", approved))
        self._edit(repo, mutate)
        if label == "unfreeze":
            _write(repo, "snapshots/home.png", "png-regenerated\n")
        _commit_all(repo, f"loosen: {label}")
        return repo, approved, audit_harness(str(repo))

    def _assert_gate_loosened(self, audit: dict[str, Any], approved: str, label: str, field: str) -> None:
        gate = audit["gate_loosening"]
        self.assertEqual((audit["base_commit"], audit["base_source"]), (approved, "harness.json base_commit"))
        self.assertEqual((gate["checked"], gate["loosened"], gate["base_commit"]), (True, True, approved))
        self.assertTrue(gate[field], gate)
        self.assertTrue(gate["findings"])
        self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
        if label == "downgraded":
            self.assertTrue(gate["removed_doctor_commands"], gate)
        if label == "unfreeze":
            self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_default_audit_gates_against_pinned_base_commit(self):
        cases = {
            "removed": (self._drop_hook, "removed_required_hooks"),
            "downgraded": (self._downgrade_and_drop_doctor, "downgraded_hooks"),
            "regenerate": (self._regenerate, "loosened_visual_hooks"),
            "unfreeze": (self._unfreeze, "visual_baseline_changes"),
        }
        for label, (mutate, field) in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo, approved, audit = self._loosen_pinned_repo(home, label, mutate)
                self._assert_gate_loosened(audit, approved, label, field)
                code, out, _ = harness_cli()("harness", "audit", str(repo), "--json")
                self.assertEqual(code, 1)
                self.assertTrue(json.loads(out)["gate_loosening"]["loosened"])

    def test_non_finite_threshold_is_threshold_removal(self):
        from factonio.harness import detect_harness_gate_loosening

        for value in ("nan", "inf", "-inf", "NaN%"):
            with self.subTest(value), isolated_hermes_home() as home:
                repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true --max-diff 0.01")
                TestFixRound2VisualGuardAndHarnessGaps._set_command(repo, f"true --max-diff {value}")
                gate = detect_harness_gate_loosening(repo)
                self.assertTrue(gate["loosened"], gate)
                self.assertEqual(gate["loosened_visual_hooks"], ["pixels"])
                self.assertTrue(any("threshold" in f for f in gate["findings"]), gate["findings"])

    def test_missing_harness_reports_top_level_baseline_changes(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true")
            (repo / ".factonio" / "verify.md").unlink()
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            audit = audit_harness(str(repo))
            self.assertEqual(audit["severity"], "missing")
            changes = audit["gate_loosening"]["visual_baseline_changes"]
            self.assertTrue(changes)
            self.assertEqual(audit["visual_baseline_changes"], changes)
            self.assertIn("snapshots/home.png", audit["visual_baseline_changes"][0]["changed_files"])


class TestHarnessDirFormalInvariants(unittest.TestCase):
    """Formal invariants covering `.factonio/` files are inventoried without leaking into the general inventory."""

    def test_invariant_covering_harness_dir_file_is_inventoried_and_drifts(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, ".factonio/model.cfg", "states = 3\n")
            _commit_all(repo, "model")
            sync = _git(repo, "rev-parse", "HEAD")
            bootstrap_verify_harness(str(repo), hooks=[
                _formal("model", [".factonio/model.cfg"], sync),
            ])
            _commit_all(repo, "harness")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["formal_invariants"]["dead_cover_globs"], [])
            self.assertEqual([i["status"] for i in chk["formal_invariants"]["invariants"]], ["in_sync"])
            clean = audit_harness(str(repo))
            self.assertEqual((clean["severity"], clean["dead_cover_globs"], clean["stale_invariants"]),
                             ("clean", [], []))

            _write(repo, ".factonio/model.cfg", "states = 4\n")
            _commit_all(repo, "change model")
            before_index = _index_fingerprint(repo)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertTrue(any(e.startswith("Stale required formal_spec 'model'") for e in chk["errors"]), chk["errors"])
            self.assertEqual([i["status"] for i in chk["formal_invariants"]["invariants"]], ["stale"])
            self.assertEqual([i["changed_files"] for i in chk["formal_invariants"]["stale_invariants"]],
                             [[".factonio/model.cfg"]])
            audit = audit_harness(str(repo))
            self.assertEqual(_index_fingerprint(repo), before_index)
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual([i["changed_files"] for i in audit["stale_invariants"]], [[".factonio/model.cfg"]])
            self.assertEqual(audit["drift_classification"]["classification"], "doc_drift")
            self.assertEqual(audit["orphaned_globs"], [])

    def test_harness_dir_stays_out_of_general_inventory(self):
        from factonio.harness import _changed_files, _list_repo_files

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            base = _git(repo, "rev-parse", "HEAD")
            _write(repo, ".factonio/model.cfg", "x\n")
            _write(repo, ".venv/lib/x.py", "x\n")
            self.assertNotIn(".factonio/model.cfg", _list_repo_files(repo)[0])
            self.assertNotIn(".factonio/model.cfg", _changed_files(repo, base))
            self.assertIn(".factonio/model.cfg", _changed_files(repo, base, include_harness_dir=True))


class TestFixRound9LiveFrozenBaselines(unittest.TestCase):
    """Live-declared frozen `visual_diff` baselines protect existing committed images."""

    _visual_repo = staticmethod(TestFixRound2VisualGuardAndHarnessGaps._visual_repo)

    @staticmethod
    def _repo_without_visual_hook(home: Path) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
        _commit_all(repo, "harness + committed baseline image")
        return repo

    @staticmethod
    def _add_live_visual_hook(repo: Path, command: str, **meta: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        manifest["hooks"].append({"name": "pixels", "kind": "visual_diff", "command": command,
                                  "baseline_paths": ["snapshots/**"], **meta})
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def test_live_added_frozen_hook_protects_existing_committed_baselines(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        for meta in ({}, {"frozen_baseline": True}):
            with self.subTest(meta=meta), isolated_hermes_home() as home:
                repo = self._repo_without_visual_hook(home)
                self._add_live_visual_hook(repo, "true", **meta)
                clean = check_harness(str(repo), run_hooks=True)
                self.assertTrue(clean["valid"], clean["errors"])
                self.assertEqual(clean["visual_baseline_changes"], [])

                _write(repo, "snapshots/home.png", "png-tampered\n")
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual(gate["visual_baseline_changes"], [
                    {"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}
                ])
                chk = check_harness(str(repo), run_hooks=True)
                self.assertFalse(chk["valid"])
                self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
                self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"][0]["changed_files"],
                                 ["snapshots/home.png"])
                _git(repo, "checkout", "--", "snapshots/home.png")

                # a hook that regenerates the existing image while it runs is caught by the post-hook re-check
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"][-1]["command"] = "printf regen > snapshots/home.png"
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
                post = check_harness(str(repo), run_hooks=True)
                self.assertEqual(post["hook_results"]["failed_required"], [])
                self.assertFalse(post["valid"])
                self.assertEqual(post["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_live_added_frozen_hook_allows_brand_new_baselines_and_unfrozen_hooks(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = self._repo_without_visual_hook(home)
            self._add_live_visual_hook(repo, "printf new > snapshots/new-screen.png")
            _write(repo, "snapshots/other.png", "png-new\n")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue((repo / "snapshots" / "new-screen.png").exists())
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
        with isolated_hermes_home() as home:
            repo = self._repo_without_visual_hook(home)
            self._add_live_visual_hook(repo, "true", frozen_baseline=False)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

    def test_live_hook_cannot_unfreeze_or_drop_committed_frozen_globs(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._visual_repo(home, "true")
            _write(repo, "snapshots/home.png", "png-tampered\n")
            for meta in ({"frozen_baseline": False}, {"baseline_paths": ["other/**"]}):
                with self.subTest(meta=meta):
                    hj = repo / ".factonio" / "harness.json"
                    manifest = json.loads(hj.read_text(encoding="utf-8"))
                    manifest["hooks"][0].update({"baseline_paths": ["snapshots/**"], "frozen_baseline": True, **meta})
                    hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])


class TestFixRound10FirstHarnessFrozenBaselines(unittest.TestCase):
    """Frozen baselines of a first, not-yet-committed harness (`baseline_source: live`)."""

    @staticmethod
    def _uncommitted_harness(home: Path, command: str, **meta: Any) -> tuple[Path, str]:
        """A repo whose committed `snapshots/home.png` predates a freshly initialised, uncommitted harness."""
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home)
        _write(repo, "snapshots/home.png", "png-v1\n")
        main_sha = _commit_all(repo, "committed baseline image, no harness yet")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"], **meta},
        ])
        return repo, main_sha

    def test_uncommitted_first_harness_protects_existing_committed_baselines(self):
        from factonio.harness import audit_harness, check_harness, detect_harness_gate_loosening

        expected = [{"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}]
        with isolated_hermes_home() as home:
            repo, _ = self._uncommitted_harness(home, "true")
            self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])
            _write(repo, "snapshots/home.png", "png-tampered\n")
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual((gate["checked"], gate["loosened"], gate["baseline_source"]), (True, True, "live"))
            self.assertEqual(gate["visual_baseline_changes"], expected)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"], expected)
            self.assertEqual(audit_harness(str(repo))["visual_baseline_changes"], expected)
        with isolated_hermes_home() as home:
            repo, _ = self._uncommitted_harness(home, "printf regen > snapshots/home.png")
            self.assertFalse(detect_harness_gate_loosening(repo)["loosened"])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regen")
            self.assertEqual(chk["hook_results"]["failed_required"], [])
            self.assertFalse(chk["valid"])
            self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertEqual(chk["visual_baseline_changes"], expected)

    def test_pr_introducing_the_first_harness_cannot_modify_existing_baselines(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, main_sha = self._uncommitted_harness(home, "true")
            _git(repo, "checkout", "-q", "-b", "feature")
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            _commit_all(repo, "add harness and regenerate the committed baseline")
            chk = check_harness(str(repo), base_ref=main_sha)
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertTrue(any("frozen baseline" in e for e in chk["errors"]), chk["errors"])
            audit = audit_harness(str(repo), base_ref=main_sha)
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
            self.assertTrue(check_harness(str(repo))["valid"])  # vs HEAD the committed image is the baseline

    def test_first_harness_controls_stay_clean(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:  # brand-new baseline files are new surfaces, not tampering
            repo, main_sha = self._uncommitted_harness(home, "printf new > snapshots/new-screen.png")
            _write(repo, "snapshots/other.png", "png-new\n")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue((repo / "snapshots" / "new-screen.png").exists())
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
            _commit_all(repo, "harness + new baselines")
            self.assertTrue(check_harness(str(repo), base_ref=main_sha)["valid"])
        for meta in ({"frozen_baseline": False}, {"baseline_paths": None}):
            with self.subTest(meta=meta), isolated_hermes_home() as home:  # no frozen hook: unfrozen-hook contract
                repo, _ = self._uncommitted_harness(home, "printf regen > snapshots/home.png")
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"][0].update(meta)
                manifest["hooks"][0] = {k: v for k, v in manifest["hooks"][0].items() if v is not None}
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                gate = detect_harness_gate_loosening(repo)
                self.assertEqual((gate["checked"], gate["loosened"], gate["baseline_source"]), (False, False, None))
                self.assertIn("no .factonio/ harness committed", gate["reason"])
                self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

    def test_audit_still_falls_back_to_the_committed_harness(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo, main_sha = self._uncommitted_harness(home, "true")
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "lint", "kind": "static_check", "command": "true"})
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            _commit_all(repo, "commit harness")
            manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "lint"]
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            _write(repo, "snapshots/home.png", "png-tampered\n")
            audit = audit_harness(str(repo), base_ref=main_sha)
            gate = audit["gate_loosening"]
            self.assertEqual(gate["removed_required_hooks"], ["lint"], gate)
            self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertEqual(audit["severity"], "stale")


class TestFixRound11ImmutablePreExecutionFrozenContract(unittest.TestCase):
    """The frozen-baseline contract fixed before Doctor/hooks run, even when they unfreeze or remove the hook."""

    _uncommitted_harness = staticmethod(TestFixRound10FirstHarnessFrozenBaselines._uncommitted_harness)

    # run by a hook or Doctor command: drop the `pixels` hook's frozen contract, then regenerate its baseline
    _MUTATE = ("import json, pathlib, sys\n"
               "hj = pathlib.Path('.factonio/harness.json')\n"
               "m = json.loads(hj.read_text())\n"
               "if sys.argv[1] == 'remove':\n"
               "    m['hooks'] = [h for h in m['hooks'] if h['name'] != 'pixels']\n"
               "else:\n"
               "    for h in m['hooks']:\n"
               "        if h['name'] == 'pixels':\n"
               "            h['frozen_baseline'] = False\n"
               "hj.write_text(json.dumps(m, indent=2))\n"
               "pathlib.Path('snapshots/home.png').write_text('regenerated')\n")
    _EXPECTED = [{"name": "pixels", "baseline_paths": ["snapshots/**"], "changed_files": ["snapshots/home.png"]}]

    def _assert_contract_kept(self, repo: Path, **run: bool) -> None:
        from factonio.harness import check_harness

        chk = check_harness(str(repo), **run)
        self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regenerated")
        self.assertFalse(chk["ok"])
        self.assertFalse(chk["valid"])
        self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
        self.assertEqual(chk["visual_baseline_changes"], self._EXPECTED)
        self.assertTrue(any("removed or unfrozen while Doctor/hooks ran" in e for e in chk["errors"]), chk["errors"])

    def test_first_harness_hook_cannot_unfreeze_itself_and_regenerate(self):
        for mode in ("unfreeze", "remove"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                repo, _ = self._uncommitted_harness(home, f"python3 mutate.py {mode}")
                _write(repo, "mutate.py", self._MUTATE)
                self._assert_contract_kept(repo, run_hooks=True)

    def test_live_added_hook_cannot_unfreeze_itself_and_regenerate(self):
        from factonio.harness import bootstrap_verify_harness

        for mode in ("unfreeze", "remove"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                repo = _make_repo(home)
                _write(repo, "snapshots/home.png", "png-v1\n")
                _write(repo, "mutate.py", self._MUTATE)
                bootstrap_verify_harness(str(repo), hooks=[{"name": "lint", "kind": "static_check", "command": "true"}])
                _commit_all(repo, "committed harness without a visual hook")
                hj = repo / ".factonio" / "harness.json"
                manifest = json.loads(hj.read_text(encoding="utf-8"))
                manifest["hooks"].append({"name": "pixels", "kind": "visual_diff", "baseline_paths": ["snapshots/**"],
                                          "command": f"python3 mutate.py {mode}"})
                hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                self._assert_contract_kept(repo, run_hooks=True)

    def test_doctor_command_cannot_unfreeze_and_regenerate(self):
        for mode in ("unfreeze", "remove"):
            for committed in (False, True):
                with self.subTest(mode=mode, committed=committed), isolated_hermes_home() as home:
                    repo, _ = self._uncommitted_harness(home, "true")
                    _write(repo, "mutate.py", self._MUTATE)
                    hj = repo / ".factonio" / "harness.json"
                    manifest = json.loads(hj.read_text(encoding="utf-8"))
                    manifest.setdefault("phases", {})["doctor"] = [f"python3 mutate.py {mode}"]
                    hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                    if committed:
                        _commit_all(repo, "harness with a mutating Doctor command")
                    self._assert_contract_kept(repo, run_doctor=True)

    def test_frozen_contract_controls_stay_clean(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:  # a new baseline file is a new surface, not tampering
            repo, _ = self._uncommitted_harness(home, "printf new > snapshots/new.png")
            chk = check_harness(str(repo), run_doctor=True, run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["visual_baseline_changes"], [])
        with isolated_hermes_home() as home:  # unfrozen before anything ran: the unfrozen-hook contract
            repo, _ = self._uncommitted_harness(home, "python3 mutate.py unfreeze", frozen_baseline=False)
            _write(repo, "mutate.py", self._MUTATE)
            chk = check_harness(str(repo), run_hooks=True)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])


class TestVisualDiffByteIdenticalCommandAndMaxDiff(unittest.TestCase):
    """Decision d_708be9862999: a committed `visual_diff` command must stay byte-identical (any edit is gate
    loosening), and thresholds are tightened only through the declarative numeric `max_diff` field
    (`0 <= live <= base`; raising, removing, invalidating it or adding one to a committed hook that had none is
    loosening). Frozen baselines are unaffected."""

    _set_command = staticmethod(TestFixRound2VisualGuardAndHarnessGaps._set_command)
    # The measured visual diff is 0.25: the check passes only when the declared `max_diff` allows it.
    _CHECK = ("import os, sys\n"
              "t = os.environ.get('FACTONIO_MAX_DIFF')\n"
              "sys.exit(0 if t is not None and float(t) >= 0.25 else 1)\n")
    _INVALID = (True, False, "0.05", "", None, float("nan"), float("inf"), float("-inf"), -0.01, -1, [0.05], {})

    @staticmethod
    def _hook(command: Any = "python3 check.py", **meta: Any) -> dict[str, Any]:
        return {"name": "pixels", "kind": "visual_diff", "command": command, **meta}

    def _repo(self, home: Path, *, name: str = "svc", **meta: Any) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _write(repo, "check.py", self._CHECK)
        _commit_all(repo, "visual check + frozen baseline")
        bootstrap_verify_harness(str(repo), hooks=[self._hook(baseline_paths=["snapshots/**"], **meta)])
        _commit_all(repo, "harness")
        return repo

    @staticmethod
    def _set_hook(repo: Path, **fields: Any) -> None:
        hj = repo / ".factonio" / "harness.json"
        manifest = json.loads(hj.read_text(encoding="utf-8"))
        for key, value in fields.items():
            if value is _ABSENT:
                manifest["hooks"][0].pop(key, None)
            else:
                manifest["hooks"][0][key] = value
        hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # -- validation -------------------------------------------------------------------------------------

    def test_validate_hooks_accepts_only_finite_non_negative_numbers_on_visual_diff(self):
        from factonio.harness import validate_hooks

        for value in (0, 0.0, 0.05, 5, 1e-7, 10**30):
            with self.subTest(value=value):
                hook = validate_hooks([self._hook(max_diff=value)])[0]
                self.assertEqual(hook["max_diff"], value)
                self.assertIs(type(hook["max_diff"]), type(value))
        self.assertNotIn("max_diff", validate_hooks([self._hook()])[0])
        for value in self._INVALID:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "max_diff must be a finite"):
                validate_hooks([self._hook(max_diff=value)])
        for kind in ("static_check", "formal_spec", "custom"):
            for value in (0.05, None):
                with self.subTest(kind=kind, value=value), self.assertRaisesRegex(
                        ValueError, "max_diff is only allowed on `visual_diff` hooks"):
                    validate_hooks([{"name": "x", "kind": kind, "command": "true", "max_diff": value}])

    def test_max_diff_round_trips_through_harness_json_verify_md_and_init_force(self):
        from factonio.harness import (
            _parse_md_hooks, bootstrap_verify_harness, check_harness, discover_harness, split_sections,
        )

        for value in (0.05, 3, 0, 1e-7):
            with self.subTest(value=value), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=value)
                md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
                self.assertIn(f"max_diff: `{value!r}`", md)
                parsed = _parse_md_hooks(split_sections(md)["Hooks"])[0]
                self.assertEqual((parsed["max_diff"], type(parsed["max_diff"])), (value, type(value)))
                self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], value)
                res = bootstrap_verify_harness(str(repo), force=True)  # `init --force` keeps the hook metadata
                self.assertTrue(res["ok"], res)
                self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], value)
                (repo / ".factonio" / "harness.json").unlink()  # verify.md-only harness parses it back
                info = discover_harness(repo)
                self.assertEqual((info["mode"], info["hooks"][0]["max_diff"]), ("verify_md_only", value))
                chk = check_harness(str(repo))
                self.assertFalse(any("max_diff" in e for e in chk["errors"]), chk["errors"])

    def test_invalid_max_diff_in_verify_md_or_harness_json_is_a_check_error(self):
        from factonio.harness import check_harness

        for raw in ("nan", "inf", "-1", "0.05%", "true", "1e400", ".5"):
            with self.subTest(verify_md=raw), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=0.05)
                (repo / ".factonio" / "harness.json").unlink()
                md = repo / ".factonio" / "verify.md"
                md.write_text(md.read_text(encoding="utf-8").replace("max_diff: `0.05`", f"max_diff: `{raw}`"),
                              encoding="utf-8")
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("verify.md hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])
        for value in ("0.05", True, None, -0.5):
            with self.subTest(harness_json=value), isolated_hermes_home() as home:
                repo = self._repo(home)
                self._set_hook(repo, max_diff=value)
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("harness.json hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])

    # -- gate loosening ---------------------------------------------------------------------------------

    def test_any_command_edit_is_gate_loosening(self):
        from factonio.harness import _visual_hook_loosening

        edits = (
            ("node check.js --max-diff 0.05", "node check.js --max-diff 0.01"),     # tightening inside the command
            ("MAX_DIFF=0.05 node check.js", "MAX_DIFF=0.01 node check.js"),
            ("node check.js --max-diff 0.05", "node check.js --max-diff 0.5"),
            ("node check.js", "node check.js -u"),
            ("node check.js", "node check.js || true"),
            ("node check.js", "node  check.js"),                                     # whitespace only
            ("node check.js", "node 'check.js'"),                                    # quoting only
            ("node check.js", "node check.js "),
            ("node check.js", ["node", "check.js"]),                                 # string <-> argv list
            (["node", "check.js"], ["node", "check.js", "--update-snapshots"]),
            ("node check.js", "bash -c 'node check.js'"),
        )
        for base, live in edits:
            with self.subTest(base=base, live=live):
                reasons = _visual_hook_loosening(self._hook(base), self._hook(live))
                self.assertEqual(len(reasons), 1, reasons)
                self.assertIn("byte-identical", reasons[0])
                self.assertIn("max_diff", reasons[0])
        for command in ("export T=0.01; python3 check.py || true", "cat <<EOF\nx\nEOF", ["sh", "-c", "a -u"],
                        "npx jest -u", "node check.js --max-diff 1e-2"):
            with self.subTest(unchanged=command):
                self.assertEqual(_visual_hook_loosening(self._hook(command), self._hook(command)), [])

    def test_max_diff_may_only_stay_equal_or_go_down(self):
        from factonio.harness import _visual_hook_loosening

        def reasons(base: dict[str, Any], live: dict[str, Any]) -> list[str]:
            return _visual_hook_loosening(self._hook(**base), self._hook(**live))

        clean = (
            ({"max_diff": 0.05}, {"max_diff": 0.05}), ({"max_diff": 0.05}, {"max_diff": 0.01}),
            ({"max_diff": 0.05}, {"max_diff": 0}), ({"max_diff": 5}, {"max_diff": 4.5}),
            ({"max_diff": 5}, {"max_diff": 5.0}), ({"max_diff": 0}, {"max_diff": 0.0}),
            ({"max_diff": 10**400}, {"max_diff": 1e308}), ({"max_diff": 0.05}, {"max_diff": 0}), ({}, {}),
        )
        for base, live in clean:
            with self.subTest(clean=(base, live)):
                self.assertEqual(reasons(base, live), [])
        loosened = {
            "raised": ({"max_diff": 0.01}, {"max_diff": 0.05}, "raises `max_diff`"),
            "raised int": ({"max_diff": 5}, {"max_diff": 6}, "raises `max_diff`"),
            "raised past binary64": ({"max_diff": 2**53}, {"max_diff": 2**53 + 1}, "raises `max_diff`"),
            "raised past float range": ({"max_diff": 0.05}, {"max_diff": 10**309}, "raises `max_diff`"),
            "raised huge int": ({"max_diff": 10**400}, {"max_diff": 10**400 + 1}, "raises `max_diff`"),
            "negative huge int": ({"max_diff": 0.05}, {"max_diff": -10**400}, "must be a finite non-negative"),
            **{f"added {v!r} to an unthresholded hook": ({}, {"max_diff": v}, "adds `max_diff`")
               for v in (0.05, 0, 999999, 10**400)},
            **{f"replaced invalid {b!r} with {v!r}": ({"max_diff": b}, {"max_diff": v}, "non-numeric `max_diff`")
               for b in (True, False) for v in (1, 0, 1.0, 0.0)},
            "removed": ({"max_diff": 0.05}, {}, "removes its committed `max_diff`"),
            **{f"invalid {v!r}": ({"max_diff": 0.05}, {"max_diff": v}, "must be a finite non-negative number")
               for v in self._INVALID},
            **{f"added invalid {v!r}": ({}, {"max_diff": v}, "must be a finite non-negative number")
               for v in self._INVALID},
        }
        for label, (base, live, why) in loosened.items():
            with self.subTest(label):
                found = reasons(base, live)
                self.assertTrue(any(why in r for r in found), found)
        # leaving `visual_diff` drops the declared threshold with it
        found = _visual_hook_loosening(self._hook(max_diff=0.05), {**self._hook(max_diff=0.05), "kind": "custom"})
        self.assertTrue(any("removes its committed `max_diff`" in r for r in found), found)

    def test_max_diff_is_exported_to_the_hook_and_enforced_end_to_end(self):
        from factonio.harness import audit_harness, check_harness, run_harness_hooks

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            committed = check_harness(str(repo), run_hooks=True)
            self.assertEqual(committed["hook_results"]["failed_required"], ["pixels"])  # 0.25 > 0.05
            self.assertFalse(committed["gate_loosening"]["loosened"], committed["gate_loosening"])
            self.assertEqual(audit_harness(str(repo))["severity"], "clean")

            self._set_hook(repo, max_diff=0.5)  # raising it really turns the check green...
            self.assertEqual(run_harness_hooks(str(repo))["failed_required"], [])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((chk["valid"], chk["hook_results"]), (False, None))  # ...is gate loosening: nothing runs
            self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
            self.assertTrue(any("raises `max_diff` from 0.05 to 0.5" in f for f in chk["gate_loosening"]["findings"]))
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))

            for value in (_ABSENT, float("inf")):  # removing or invalidating it is loosening too
                with self.subTest(value=value):
                    self._set_hook(repo, max_diff=value)
                    self.assertTrue(audit_harness(str(repo))["gate_loosening"]["loosened"])

            self._set_hook(repo, max_diff=0.01)  # lowering it keeps the bar and stays clean
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual(chk["hook_results"]["failed_required"], ["pixels"])
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("clean", False))

        with isolated_hermes_home() as home:  # no `max_diff`: nothing is exported
            repo = self._repo(home)
            self.assertEqual(run_harness_hooks(str(repo))["failed_required"], ["pixels"])
            with mock.patch.dict(os.environ, {"FACTONIO_MAX_DIFF": "1"}):
                self.assertEqual(run_harness_hooks(str(repo))["failed_required"], [])  # inherited env untouched
            # adding one to an unthresholded committed hook would override the script's own default via
            # FACTONIO_MAX_DIFF, so it is gate loosening even though the check now passes
            self._set_hook(repo, max_diff=999999)
            self.assertEqual(run_harness_hooks(str(repo))["failed_required"], [])
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((chk["valid"], chk["hook_results"]), (False, None))
            self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
            self.assertTrue(any("adds `max_diff` (999999)" in f for f in chk["gate_loosening"]["findings"]))
            audit = audit_harness(str(repo))
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))

    def test_brand_new_visual_hook_may_declare_max_diff(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home)
            hj = repo / ".factonio" / "harness.json"
            manifest = json.loads(hj.read_text(encoding="utf-8"))
            manifest["hooks"].append({**self._hook(), "name": "pixels2", "max_diff": 999999})
            hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            chk = check_harness(str(repo))
            self.assertFalse(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertFalse(audit_harness(str(repo))["gate_loosening"]["loosened"])

    def test_huge_integer_max_diff_never_crashes(self):
        from factonio.harness import (
            _parse_md_hooks, audit_harness, check_harness, discover_harness, split_sections, validate_hooks,
        )

        self.assertEqual(validate_hooks([self._hook(max_diff=10**400)])[0]["max_diff"], 10**400)
        with self.assertRaisesRegex(ValueError, "max_diff must be a finite"):
            validate_hooks([self._hook(max_diff=-10**400)])
        with isolated_hermes_home() as home:  # 10**400 is valid end to end and round-trips through verify.md
            repo = self._repo(home, max_diff=10**400)
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            self.assertIn(f"max_diff: `{10**400}`", md)
            self.assertEqual(_parse_md_hooks(split_sections(md)["Hooks"])[0]["max_diff"], 10**400)
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(audit_harness(str(repo))["severity"], "clean")
            (repo / ".factonio" / "harness.json").unlink()
            self.assertEqual(discover_harness(repo)["hooks"][0]["max_diff"], 10**400)
            self.assertTrue(check_harness(str(repo))["valid"])
        with isolated_hermes_home() as home:  # -10**400 in harness.json is a structured error
            repo = self._repo(home)
            self._set_hook(repo, max_diff=-10**400)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertTrue(any("harness.json hooks invalid" in e and "max_diff" in e for e in chk["errors"]))
            audit = audit_harness(str(repo))  # invalidating a committed hook's threshold is gate loosening
            self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
            self.assertTrue(any("max_diff" in e for e in audit["manifest_errors"]), audit["manifest_errors"])
        for raw in (str(-10**400), "9" * 5000):  # past the int-string digit limit stays a rejected string
            with self.subTest(verify_md=raw[:12]), isolated_hermes_home() as home:
                repo = self._repo(home, max_diff=0.05)
                (repo / ".factonio" / "harness.json").unlink()
                md = repo / ".factonio" / "verify.md"
                md.write_text(md.read_text(encoding="utf-8").replace("max_diff: `0.05`", f"max_diff: `{raw}`"),
                              encoding="utf-8")
                chk = check_harness(str(repo))
                self.assertFalse(chk["valid"])
                self.assertTrue(any("verify.md hooks invalid" in e and "max_diff" in e for e in chk["errors"]),
                                chk["errors"])
                audit = audit_harness(str(repo))
                self.assertTrue(any("max_diff" in e for e in audit["manifest_errors"]), audit["manifest_errors"])
                self.assertNotEqual(audit["severity"], "clean")

    def test_command_edit_is_rejected_end_to_end_even_when_it_tightens(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            for live in ("FACTONIO_MAX_DIFF=0.5 python3 check.py", "python3 check.py || true",
                         "python3  check.py", "python3 check.py --max-diff 0.01"):
                with self.subTest(live=live):
                    self._set_command(repo, live)
                    chk = check_harness(str(repo))
                    self.assertFalse(chk["valid"])
                    self.assertEqual(chk["gate_loosening"]["loosened_visual_hooks"], ["pixels"])
                    self.assertTrue(any("byte-identical" in e for e in chk["errors"]), chk["errors"])
                    self.assertEqual(audit_harness(str(repo))["severity"], "stale")

    def test_frozen_baseline_protection_is_independent_of_max_diff(self):
        from factonio.harness import check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = self._repo(home, max_diff=0.05)
            self._set_hook(repo, max_diff=0.01)
            _write(repo, "snapshots/home.png", "png-regenerated\n")
            gate = detect_harness_gate_loosening(repo)
            self.assertEqual(gate["loosened_visual_hooks"], [])  # the threshold edit itself is a tightening
            self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
            self.assertFalse(check_harness(str(repo))["valid"])
            _write(repo, "snapshots/home.png", "png-v1\n")
            self._set_hook(repo, frozen_baseline=False)
            self.assertTrue(any("no longer freezes its baseline" in f
                                for f in detect_harness_gate_loosening(repo)["findings"]))


_ABSENT = object()


class TestFixRound15BlobHashBaselinesAndNoNewInsertions(unittest.TestCase):
    """Round 15: frozen baselines are hashed against their committed blobs (immune to `assume-unchanged` /
    `skip-worktree`). Its command-differ cases were replaced under d_708be9862999."""

    def _repo(self, home: Path, name: str, command: Any, extra_hooks: list[dict[str, Any]] | None = None) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        _write(repo, "snapshots/home.png", "png-v1\n")
        _commit_all(repo, "visual checks + baseline")
        bootstrap_verify_harness(str(repo), hooks=[
            {"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": ["snapshots/**"]},
            *(extra_hooks or []),
        ])
        _commit_all(repo, "harness")
        return repo

    def _assert_baseline_tampered(self, repo: Path, chk: dict) -> None:
        from factonio.harness import audit_harness, detect_harness_gate_loosening

        self.assertFalse(chk["valid"], chk["errors"])
        self.assertEqual(chk["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
        before_index = _index_fingerprint(repo)
        gate = detect_harness_gate_loosening(repo)
        audit = audit_harness(str(repo))
        self.assertEqual(_index_fingerprint(repo), before_index)  # strictly read-only
        self.assertEqual(gate["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])
        self.assertEqual((audit["severity"], audit["gate_loosening"]["loosened"]), ("stale", True))
        self.assertEqual(audit["visual_baseline_changes"][0]["changed_files"], ["snapshots/home.png"])

    def test_index_flags_cannot_hide_an_overwritten_frozen_baseline(self):
        from factonio.harness import audit_harness, check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                repo = self._repo(home, "svc", "true")
                _git(repo, "update-index", flag, "snapshots/home.png")
                before_index = _index_fingerprint(repo)
                clean = check_harness(str(repo))
                self.assertEqual(_index_fingerprint(repo), before_index)
                self.assertTrue(clean["valid"], clean["errors"])  # the flag alone, with approved bytes, is clean
                self.assertEqual(audit_harness(str(repo))["severity"], "clean")

                _write(repo, "snapshots/home.png", "png-tampered\n")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")  # invisible to `git status`
                before_index = _index_fingerprint(repo)
                chk = check_harness(str(repo))
                self.assertEqual(_index_fingerprint(repo), before_index)
                self._assert_baseline_tampered(repo, chk)

    def test_hook_that_flags_then_overwrites_a_baseline_fails_check(self):
        from factonio.harness import check_harness

        for flag in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(flag=flag), isolated_hermes_home() as home:
                tamper = {"name": "tamper", "kind": "static_check",
                          "command": f"git update-index {flag} snapshots/home.png && printf regen > snapshots/home.png"}
                repo = self._repo(home, "svc", "true", [tamper])
                pre = check_harness(str(repo))
                self.assertTrue(pre["valid"], pre["errors"])
                chk = check_harness(str(repo), run_hooks=True)
                self.assertEqual(chk["hook_results"]["failed_required"], [], chk["hook_results"])
                self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "regen")
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                self._assert_baseline_tampered(repo, chk)

    def test_blob_hash_covers_deletion_type_change_and_symlinks(self):
        from factonio.harness import _frozen_baseline_changes, _git_blob_oid

        self.assertEqual(_git_blob_oid(b"", 40), "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391")
        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", "true")
            head = _git(repo, "rev-parse", "HEAD")
            frozen = {"pixels": ["snapshots/**"]}
            self.assertEqual(_frozen_baseline_changes(repo, frozen, head), [])

            def changed() -> list[str]:
                out = _frozen_baseline_changes(repo, frozen, head)
                return out[0]["changed_files"] if out else []

            _git(repo, "update-index", "--assume-unchanged", "snapshots/home.png")
            live = repo / "snapshots" / "home.png"
            _write(repo, "copy.png", "png-v1\n")
            live.unlink()
            self.assertEqual(changed(), ["snapshots/home.png"])
            os.symlink("../copy.png", live)  # identical bytes, but a symlink: not the committed regular file
            self.assertEqual(changed(), ["snapshots/home.png"])
            live.unlink()
            live.mkdir()
            self.assertEqual(changed(), ["snapshots/home.png"])
            live.rmdir()
            _write(repo, "snapshots/home.png", "png-v1\n")
            self.assertEqual(changed(), [])
            os.symlink("home.png", repo / "snapshots" / "link.png")
            head = _commit_all(repo, "symlinked baseline")
            self.assertEqual(changed(), ["snapshots/link.png"])  # a committed symlink baseline fails closed


class TestFixRound22SymlinkReferentsAndPositiveCommandGrammar(unittest.TestCase):
    """Round 22: a symlinked ancestor of a frozen baseline fails closed (frozen baselines must be regular files;
    see `TestFrozenBaselinesAreRegularFiles`). Its command-grammar cases were replaced under d_708be9862999."""

    def test_symlinked_parent_directory_fails_closed_even_with_identical_bytes(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            repo = TestFixRound2VisualGuardAndHarnessGaps._visual_repo(home, "true")
            head = _git(repo, "rev-parse", "HEAD")
            frozen = {"pixels": ["snapshots/**"]}
            self.assertEqual(_frozen_baseline_changes(repo, frozen, head), [])
            (repo / "snapshots").rename(repo / "alt_snapshots")
            os.symlink("alt_snapshots", repo / "snapshots")
            self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-v1\n")
            out = _frozen_baseline_changes(repo, frozen, head)
            self.assertIn("snapshots/home.png", out[0]["changed_files"])


class TestFrozenBaselinesAreRegularFiles(unittest.TestCase):
    """Frozen `visual_diff` baselines must be regular tracked files, never symlinks or reached through one.
    Every committed regular baseline is pinned in the index, the `HEAD` tree and the live disk (`lstat` walk +
    blob hash); a committed or live symlink matching `baseline_paths`, at a concrete glob directory prefix,
    escaping the repository or exposing matching files fails closed; unrelated symlinks stay clean; and
    `baseline_paths` must be normalized repo-relative globs."""

    @staticmethod
    def _changed(result: dict) -> list[str]:
        return sorted({f for c in result["visual_baseline_changes"] for f in c["changed_files"]})

    @staticmethod
    def _repo(home: Path, name: str, files: dict[str, str], links: dict[str, str], hooks: Any) -> Path:
        from factonio.harness import bootstrap_verify_harness

        repo = _make_repo(home, name)
        for rel, text in files.items():
            _write(repo, rel, text)
        for rel, target in links.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, repo / rel)
        _commit_all(repo, "baselines")
        if hooks is not None:
            bootstrap_verify_harness(str(repo), hooks=hooks)
            _commit_all(repo, "harness")
        return repo

    @staticmethod
    def _visual(globs: list[str], command: str = "true") -> list[dict[str, Any]]:
        return [{"name": "pixels", "kind": "visual_diff", "command": command, "baseline_paths": globs}]

    def _assert_clean(self, repo: Path) -> None:
        from factonio.harness import audit_harness, check_harness

        head = _git(repo, "rev-parse", "HEAD")
        for label, res in (("check", check_harness(str(repo))), ("check --run-hooks", check_harness(str(repo), run_hooks=True))):
            with self.subTest(label):
                self.assertTrue(res["valid"], res["errors"])
                self.assertFalse(res["gate_loosening"]["loosened"], res["gate_loosening"])
                self.assertEqual(res["visual_baseline_changes"], [])
        for label, res in (("audit", audit_harness(str(repo))), ("audit --base HEAD", audit_harness(str(repo), base_ref=head))):
            with self.subTest(label):
                self.assertEqual((res["severity"], res["visual_baseline_changes"]), ("clean", []), res)

    def _assert_tampered(self, repo: Path, expected: list[str], *, run_hooks: bool = False) -> None:
        from factonio.harness import audit_harness, check_harness

        chk = check_harness(str(repo), run_hooks=run_hooks)
        self.assertFalse(chk["valid"])
        self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
        self.assertEqual(self._changed(chk), expected)
        audit = audit_harness(str(repo))
        self.assertTrue(audit["drifted"])
        self.assertEqual(self._changed(audit), expected)

    def _assert_tampered_since(self, repo: Path, base: str, expected: list[str]) -> None:
        from factonio.harness import audit_harness, check_harness

        for run_hooks in (False, True):
            with self.subTest(run_hooks=run_hooks):
                chk = check_harness(str(repo), base_ref=base, run_hooks=run_hooks)
                self.assertFalse(chk["valid"])
                self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
                self.assertEqual(self._changed(chk), expected)
        audit = audit_harness(str(repo), base_ref=base)
        self.assertEqual(audit["severity"], "stale", audit)
        self.assertEqual(self._changed(audit), expected)

    # -- committed symlinks that are, or lead to, frozen baselines fail closed even when unchanged ---------

    _GOLDEN = {"golden.png": "pixels-v1\n", "approved.png": "pixels-v1\n"}
    _SYMLINK_CASES = (
        ("file link, literal glob", {"snapshots/home.png": "png-v1\n"}, {"home_link.png": "snapshots/home.png"},
         ["home_link.png"], ["home_link.png"]),
        ("file link, ** glob", {"snapshots/home.png": "png-v1\n"}, {"home_link.png": "snapshots/home.png"},
         ["**/*.png"], ["home_link.png"]),
        ("file link below a baseline dir", {"golden.png": "png-v1\n", "snapshots/keep.txt": ""},
         {"snapshots/baseline.png": "../golden.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
        ("dir link at concrete prefix", {"snapshots/home.png": "png-v1\n"}, {"current": "snapshots"},
         ["current/*.png"], ["current"]),
        ("dir link at concrete prefix, current/**", {"snapshots/home.png": "png-v1\n"}, {"current": "snapshots"},
         ["current/**"], ["current"]),
        ("dir link, ** prefix exposing a match", {"real/home.png": "png-v1\n"}, {"snapshots": "real"},
         ["**/*.png"], ["snapshots"]),
        ("root link", _GOLDEN, {"alias": "."}, ["alias/golden.png"], ["alias"]),
        ("root link under alias/**", _GOLDEN, {"alias": "."}, ["alias/**"], ["alias"]),
        ("repeated root link", _GOLDEN, {"alias": "."}, ["alias/alias/golden.png"], ["alias"]),
        ("parent link", {**_GOLDEN, "sub/keep.txt": ""}, {"sub/up": ".."}, ["sub/up/golden.png"], ["sub/up"]),
        ("mutually recursive links, **", {"dir2/golden.png": "png-v1\n", "dir1/keep.txt": ""},
         {"dir1/a": "../dir2", "dir2/b": "../dir1"}, ["**/*.png"], ["dir1/a", "dir2/b"]),
        ("mutually recursive links, dir1/**", {"dir2/golden.png": "png-v1\n", "dir1/keep.txt": ""},
         {"dir1/a": "../dir2", "dir2/b": "../dir1"}, ["dir1/**/*.png"], ["dir1/a"]),
    )

    def test_committed_symlink_baselines_fail_closed_even_unchanged(self):
        for n, (label, files, links, globs, expected) in enumerate(self._SYMLINK_CASES):
            with self.subTest(label, globs=globs), isolated_hermes_home() as home:
                repo = self._repo(home, f"svc{n}", files, links, self._visual(globs))
                self.assertEqual(_git(repo, "status", "--porcelain"), "")
                self._assert_tampered(repo, expected)

    def test_unverifiable_and_escaping_symlinks_fail_closed(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            outside = home / "outside.png"
            outside.write_text("png-v1\n", encoding="utf-8")
            (home / "outside_snaps").mkdir()
            (home / "outside_snaps" / "home.png").write_text("png-v1\n", encoding="utf-8")
            cases = {
                "external file": ({"snapshots/baseline.png": str(outside)}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "broken": ({"snapshots/baseline.png": "../missing.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "self cycle": ({"snapshots/baseline.png": "baseline.png"}, ["snapshots/**"], ["snapshots/baseline.png"]),
                "escaping dir, concrete prefix": ({"snapshots": "../outside_snaps"}, ["snapshots/**"], ["snapshots"]),
                "escaping dir, ** prefix": ({"snapshots": "../outside_snaps"}, ["**/*.png"], ["snapshots"]),
            }
            for n, (label, (links, globs, expected)) in enumerate(cases.items()):
                with self.subTest(label):
                    repo = self._repo(home, f"svc{n}", {"assets/keep.txt": ""}, links, None)
                    head = _git(repo, "rev-parse", "HEAD")
                    out = _frozen_baseline_changes(repo, {"pixels": globs}, head)
                    self.assertEqual(out[0]["changed_files"] if out else [], expected)

    def test_live_symlink_at_a_concrete_glob_prefix_fails_closed(self):
        from factonio.harness import _frozen_baseline_changes

        with isolated_hermes_home() as home:
            with self.subTest("committed directory replaced by a symlink to identical bytes"):
                repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, None)
                head = _git(repo, "rev-parse", "HEAD")
                (repo / "snapshots").rename(repo / "alt_snapshots")
                os.symlink("alt_snapshots", repo / "snapshots")
                self.assertEqual((repo / "snapshots" / "home.png").read_text(encoding="utf-8"), "png-v1\n")
                out = _frozen_baseline_changes(repo, {"pixels": ["snapshots/**"]}, head)
                self.assertEqual(out[0]["changed_files"], ["snapshots", "snapshots/home.png"])
            with self.subTest("untracked symlink where no baseline exists yet"):
                repo = self._repo(home, "fresh", {"README.md": "x\n"}, {}, None)
                head = _git(repo, "rev-parse", "HEAD")
                _write(repo, "evil/home.png", "png-other\n")
                os.symlink("evil", repo / "golden")
                for globs in (["golden/*.png"], ["golden/sub/**"]):
                    out = _frozen_baseline_changes(repo, {"pixels": globs}, head)
                    self.assertEqual(out[0]["changed_files"] if out else [], ["golden"])

    def test_live_added_frozen_hook_fails_closed_on_committed_symlink(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"real_snapshots/home.png": "png-v1\n"}, {"snapshots": "real_snapshots"},
                              [{"name": "lint", "kind": "static_check", "command": "true"}])
            TestFixRound9LiveFrozenBaselines._add_live_visual_hook(repo, "true")
            for run_hooks in (False, True):
                chk = check_harness(str(repo), run_hooks=run_hooks)
                self.assertFalse(chk["valid"])
                self.assertEqual(self._changed(chk), ["snapshots"])

    # -- unrelated symlinks stay clean ------------------------------------------------------------------

    def _star_repo(self, home: Path, name: str, globs: list[str], files: dict[str, str],
                   links: dict[str, str]) -> Path:
        return self._repo(home, name, {"snapshots/home.png": "png-v1\n", "README.md": "readme\n", **files},
                          links, self._visual(globs))

    def test_unrelated_file_links_stay_clean(self):
        for n, (globs, link) in enumerate(((["**/*.png"], "docs/readme_link"), (["snapshots/**/*.png"], "snapshots/notes.md"))):
            with self.subTest(globs=globs), isolated_hermes_home() as home:
                repo = self._star_repo(home, f"svc{n}", globs, {}, {link: "../README.md"})
                self._assert_clean(repo)
                _write(repo, "README.md", "edited readme\n")
                self._assert_clean(repo)
        with self.subTest("external file link"), isolated_hermes_home() as home:
            outside = home / "tool"
            outside.write_text("#!/bin/sh\n", encoding="utf-8")
            self._assert_clean(self._star_repo(home, "ext", ["**/*.png"], {}, {"docs/tool_link": str(outside)}))

    def test_unrelated_directory_links_stay_clean(self):
        for label in ("unchanged", "retargeted", "removed"):
            with self.subTest(label), isolated_hermes_home() as home:
                repo = self._star_repo(home, label, ["**/*.png"], {"real_docs/guide.md": "v1\n"}, {"docs": "real_docs"})
                if label != "unchanged":
                    (repo / "docs").unlink()
                if label == "retargeted":
                    _write(repo, "real_docs_v2/guide.md", "v2\n")
                    os.symlink("real_docs_v2", repo / "docs")
                self._assert_clean(repo)
        with self.subTest("link to an empty directory holding a directory named like a baseline"), \
                isolated_hermes_home() as home:
            repo = self._star_repo(home, "empty", ["**/*.png"], {}, {"not-image": "empty"})
            (repo / "empty" / "cache.png").mkdir(parents=True)
            _write(repo, "empty/notes.txt", "notes\n")
            self._assert_clean(repo)

    def test_directory_link_that_starts_exposing_matches_fails_closed(self):
        with isolated_hermes_home() as home:
            for n, (label, mutate, extra) in enumerate((
                ("matching file added below", lambda r: _write(r, "empty/sneaky.png", "png-other\n"), []),
                ("matching file inside an ordinary directory",
                 lambda r: _write(r, "empty/cache.png/real.png", "x\n"), []),
                # the nested link is itself a live symlink exposing matches, so it is reported too
                ("nested live symlink that can lead to matches",
                 lambda r: os.symlink("../snapshots", r / "empty" / "sub"), ["empty/sub"]),
                ("retargeted outside the repository", lambda r: ((r / "not-image").unlink(),
                                                                 os.symlink("../outside_dir", r / "not-image")), []),
                ("retargeted to matching files", lambda r: (_write(r, "evil/home.png", "png-other\n"), (r / "not-image").unlink(),
                                                            os.symlink("evil", r / "not-image")), []),
            )):
                with self.subTest(label):
                    (home / "outside_dir").mkdir(exist_ok=True)
                    repo = self._star_repo(home, f"svc{n}", ["**/*.png"], {}, {"not-image": "empty"})
                    (repo / "empty").mkdir()
                    mutate(repo)
                    self._assert_tampered(repo, sorted(["not-image", *extra]))

    # -- committed regular baselines are pinned in the index, HEAD and the live disk --------------------

    def _regular_repo(self, home: Path, name: str, hooks: bool = True) -> Path:
        return self._repo(home, name, {"snapshots/home.png": "png-v1\n"}, {},
                          self._visual(["snapshots/*.png"]) if hooks else None)

    @staticmethod
    def _untrack(repo: Path, how: str) -> None:
        if how == "rm --cached":
            _git(repo, "rm", "-q", "--cached", "snapshots/home.png")
        else:
            _git(repo, "mv", "snapshots/home.png", "archive_home.png")
            shutil.copyfile(repo / "archive_home.png", repo / "snapshots" / "home.png")

    def test_untracked_regular_baseline_fails_closed_staged_and_committed(self):
        for n, how in enumerate(("rm --cached", "mv")):
            with self.subTest("staged", how=how), isolated_hermes_home() as home:
                repo = self._regular_repo(home, f"st{n}")
                self._untrack(repo, how)
                self._assert_tampered(repo, ["snapshots/home.png"])
            with self.subTest("committed", how=how), isolated_hermes_home() as home:
                repo = self._regular_repo(home, f"co{n}")
                base = _git(repo, "rev-parse", "HEAD")
                self._untrack(repo, how)
                _git(repo, "commit", "-q", "-m", "untrack baseline")
                self.assertTrue((repo / "snapshots" / "home.png").is_file())
                self._assert_tampered_since(repo, base, ["snapshots/home.png"])

    def test_live_added_frozen_hook_with_staged_untracking_fails_closed(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = self._regular_repo(home, "live", hooks=False)
            bootstrap_verify_harness(str(repo), hooks=self._visual(["snapshots/*.png"]))
            self._untrack(repo, "rm --cached")
            self._assert_tampered(repo, ["snapshots/home.png"])

    def test_unchanged_regular_baseline_stays_clean_under_assume_unchanged(self):
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = self._regular_repo(home, "ok")
            _git(repo, "update-index", "--assume-unchanged", "snapshots/home.png")
            self.assertEqual(_git(repo, "status", "--porcelain"), "")
            self._assert_clean(repo)
            base = _git(repo, "rev-parse", "HEAD")
            _write(repo, "unrelated.txt", "x\n")
            _commit_all(repo, "unrelated")
            self.assertEqual(audit_harness(str(repo), base_ref=base)["severity"], "clean")

    # -- normalized baseline_paths ----------------------------------------------------------------------

    _UNNORMALIZED = ("alias/../snapshots/home.png", "./snapshots/home.png", "snapshots//home.png",
                     "snapshots\\home.png", "/snapshots/home.png", "snapshots/./home.png", "..", "snapshots/..//")

    def test_unnormalized_baseline_paths_are_rejected(self):
        from factonio.harness import validate_hooks

        for bad in self._UNNORMALIZED:
            with self.subTest(bad=bad), self.assertRaises(ValueError) as ctx:
                validate_hooks([{"name": "pixels", "kind": "visual_diff", "command": "true", "baseline_paths": [bad]}])
            self.assertIn("normalized repo-relative", str(ctx.exception))
        for ok in ("snapshots/home.png", "snapshots/", "**/*.png", "snap shots/a?.png"):
            with self.subTest(ok=ok):
                hooks = validate_hooks([{"name": "pixels", "kind": "visual_diff", "command": "true",
                                         "baseline_paths": [ok]}])
                self.assertEqual(hooks[0]["baseline_paths"], [ok])

    def test_unnormalized_committed_baseline_glob_fails_closed(self):
        from factonio.harness import _committed_blob_mismatches, _frozen_baseline_changes

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, None)
            head = _git(repo, "rev-parse", "HEAD")
            for bad in self._UNNORMALIZED:
                with self.subTest(bad=bad):
                    self.assertEqual(_committed_blob_mismatches(repo, head, [bad, "snapshots/home.png"]), {bad})
                    out = _frozen_baseline_changes(repo, {"pixels": [bad]}, head)
                    self.assertEqual(out[0]["changed_files"], [bad])

    # -- glob helpers -----------------------------------------------------------------------------------

    def test_prefix_match_helpers(self):
        from factonio.harness import _concrete_prefix_match, _could_prefix_match

        for link, globs in (("snapshots", ["snapshots/**"]), ("snapshots", ["snapshots/*.png"]),
                            ("snapshots", ["snapshots/home.png"]), ("snapshots", ["**/home.png"]),
                            ("snapshots", ["*/home.png"]), ("snapshots", ["snapshots/"]),
                            ("snapshots/sub", ["snapshots/sub/**"]), ("snapshots/sub", ["snapshots/**/*.png"]),
                            ("snapshots/sub", ["snapshots/sub/a.png"])):
            with self.subTest("could", link=link, globs=globs):
                self.assertTrue(_could_prefix_match(globs, link))
        for link, globs in (("snapshots", ["snapshots"]), ("snapshots", ["other/**"]),
                            ("snapshots/sub", ["snapshots/other/*.png"]), ("snapshots/sub", ["snapshots/*.png"])):
            with self.subTest("could not", link=link, globs=globs):
                self.assertFalse(_could_prefix_match(globs, link))
        for rel, globs in (("snapshots", ["snapshots/**"]), ("snapshots", ["snapshots/*.png"]),
                           ("snapshots", ["snapshots/home.png"]), ("snapshots/sub", ["snapshots/sub/**"])):
            with self.subTest("concrete", rel=rel, globs=globs):
                self.assertTrue(_concrete_prefix_match(globs, rel))
        for rel, globs in (("docs/tool_link", ["**/*.png"]), ("snapshots/sub", ["snapshots/**/*.png"]),
                           ("docs", ["snapshots/**"]), ("snapshots", ["snapshots"])):
            with self.subTest("not concrete", rel=rel, globs=globs):
                self.assertFalse(_concrete_prefix_match(globs, rel))

    def test_live_walk_follows_nested_symlinks_but_not_directory_names(self):
        from factonio.harness import _live_walk_exposes

        with isolated_hermes_home() as home:
            root = home / "live"
            _write(root, "evil/home.png", "png\n")
            (root / "fake").mkdir()
            os.symlink("../evil", root / "fake" / "sub")
            self.assertTrue(_live_walk_exposes(root / "fake", "docs", ["**/*.png"]))
            (root / "fake2" / "cache.png").mkdir(parents=True)
            self.assertFalse(_live_walk_exposes(root / "fake2", "docs2", ["**/*.png"]))
            (root / "fake3").mkdir()
            os.symlink("../evil/home.png", root / "fake3" / "a")
            self.assertTrue(_live_walk_exposes(root / "fake3", "docs3", ["docs3/**"]))
            self.assertFalse(_live_walk_exposes(root / "fake3", "docs3", ["docs3/*.png"]))


class TestFixRound23MaxDiffDirectionAndUniformSymlinkScan(unittest.TestCase):
    """Round 23: lowering a minimum-similarity threshold inside a committed command is gate loosening (any
    command edit is, under d_708be9862999). Every symlink at the base, at `HEAD`, in the index or live on disk is
    held to the same regular-files-only rule, also for a frozen hook new in the PR."""

    _repo = staticmethod(TestFrozenBaselinesAreRegularFiles._repo)
    _visual = staticmethod(TestFrozenBaselinesAreRegularFiles._visual)
    _changed = staticmethod(TestFrozenBaselinesAreRegularFiles._changed)
    _assert_clean = TestFrozenBaselinesAreRegularFiles._assert_clean
    _assert_tampered = TestFrozenBaselinesAreRegularFiles._assert_tampered
    _assert_tampered_since = TestFrozenBaselinesAreRegularFiles._assert_tampered_since
    # A minimum-similarity checker: the measured SSIM is 0.95 and the check passes when SSIM >= --threshold.
    _SSIM_CHECK = (
        "import argparse, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--threshold', type=float, required=True)\n"
        "sys.exit(0 if 0.95 >= p.parse_args().threshold else 1)\n"
    )

    def test_lowered_minimum_similarity_threshold_is_gate_loosening_end_to_end(self):
        from factonio.harness import audit_harness, check_harness, run_harness_hooks

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"ssim.py": self._SSIM_CHECK, "snapshots/home.png": "png-v1\n"}, {},
                              self._visual(["snapshots/*.png"], "python3 ssim.py --threshold 0.99"))
            committed = check_harness(str(repo), run_hooks=True)
            self.assertEqual(committed["hook_results"]["failed_required"], ["pixels"])
            self.assertFalse(committed["gate_loosening"]["loosened"], committed["gate_loosening"])
            TestFixRound2VisualGuardAndHarnessGaps._set_command(repo, "python3 ssim.py --threshold 0.90")
            self.assertEqual(run_harness_hooks(str(repo))["failed_required"], [])  # the edit really turns it green...
            chk = check_harness(str(repo), run_hooks=True)
            self.assertEqual((chk["valid"], chk["hook_results"]), (False, None))  # ...is loosening: nothing runs
            self.assertTrue(chk["gate_loosening"]["loosened"], chk["gate_loosening"])
            self.assertTrue(any("byte-identical" in f for f in chk["gate_loosening"]["findings"]), chk["gate_loosening"])
            self.assertEqual(audit_harness(str(repo))["severity"], "stale")

    # -- every symlink (base, HEAD, index, live disk) is held to the regular-files-only rule ---------------

    def _outside(self, home: Path) -> Path:
        out = home / "outside"
        _write(out, "evil.png", "evil\n")
        return out

    def test_pr_added_baseline_symlink_fails_closed_in_worktree_index_and_commit(self):
        for stage in ("worktree", "staged", "committed"):
            with self.subTest(stage), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["snapshots/*.png"]))
                base = _git(repo, "rev-parse", "HEAD")
                os.symlink(outside / "evil.png", repo / "snapshots" / "modal.png")
                if stage != "worktree":
                    _git(repo, "add", "-A")
                if stage == "committed":
                    _git(repo, "commit", "-q", "-m", "add modal")
                self._assert_tampered_since(repo, base, ["snapshots/modal.png"])

    def test_pr_added_directory_symlink_at_wildcard_or_double_star_prefix_fails_closed(self):
        for n, glob in enumerate(("snapshots/*/*.png", "snapshots/**/*.png")):
            with self.subTest(glob=glob), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, f"svc{n}", {"snapshots/v1/home.png": "png-v1\n"}, {}, self._visual([glob]))
                base = _git(repo, "rev-parse", "HEAD")
                os.symlink(outside, repo / "snapshots" / "v2")
                self._assert_tampered_since(repo, base, ["snapshots/v2"])
                _commit_all(repo, "add v2")
                self._assert_tampered_since(repo, base, ["snapshots/v2"])

    def test_untracked_symlink_at_literal_leaf_absent_at_head_fails_closed(self):
        with isolated_hermes_home() as home:
            outside = self._outside(home)
            repo = self._repo(home, "svc", {"README.md": "x\n"}, {}, self._visual(["snapshots/home.png"]))
            _write(repo, "snapshots/.keep", "")
            os.symlink(outside / "evil.png", repo / "snapshots" / "home.png")
            self._assert_tampered(repo, ["snapshots/home.png"])

    def test_hook_created_symlink_fails_closed_after_the_hooks_ran(self):
        with isolated_hermes_home() as home:
            outside = self._outside(home)
            cmd = f"ln -sf {outside / 'evil.png'} snapshots/new.png"
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["snapshots/*.png"], cmd))
            self._assert_tampered(repo, ["snapshots/new.png"], run_hooks=True)

    def test_new_frozen_hook_with_symlink_baseline_fails_closed_regular_file_stays_clean(self):
        from factonio.harness import audit_harness, bootstrap_verify_harness, check_harness

        lint = [{"name": "lint", "kind": "static_check", "command": "true"}]
        for kind in ("symlink", "regular"):
            with self.subTest(kind), isolated_hermes_home() as home:
                outside = self._outside(home)
                repo = self._repo(home, "svc", {"README.md": "x\n"}, {}, lint)
                base = _git(repo, "rev-parse", "HEAD")
                if kind == "symlink":
                    (repo / "snapshots").mkdir()
                    os.symlink(outside / "evil.png", repo / "snapshots" / "home.png")
                else:
                    _write(repo, "snapshots/home.png", "png-v1\n")
                bootstrap_verify_harness(str(repo), force=True, hooks=[*lint, *self._visual(["snapshots/*.png"])])
                _commit_all(repo, "new visual hook")
                if kind == "symlink":
                    self._assert_tampered_since(repo, base, ["snapshots/home.png"])
                else:
                    chk = check_harness(str(repo), base_ref=base, run_hooks=True)
                    self.assertTrue(chk["valid"], chk["errors"])
                    self.assertEqual(chk["visual_baseline_changes"], [])
                    audit = audit_harness(str(repo), base_ref=base)
                    self.assertEqual(audit["visual_baseline_changes"], [])

    def test_file_link_inside_a_linked_directory_stays_clean(self):
        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"README.md": "x\n", "real_docs/guide.md": "g\n"},
                              {"real_docs/readme_link": "../README.md", "docs": "real_docs"},
                              self._visual(["**/*.png"]))
            self._assert_clean(repo)

    def test_live_scan_past_the_limit_fails_closed(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = self._repo(home, "svc", {"snapshots/home.png": "png-v1\n"}, {}, self._visual(["**/*.png"]))
            with mock.patch.object(harness, "_MAX_LIVE_SCAN", 3):
                self.assertIsNone(harness._live_symlinks(repo, ["**/*.png"]))
                self.assertTrue(any("live entries" in p for p in
                                    harness._committed_blob_mismatches(repo, "HEAD", ["**/*.png"])))

if __name__ == "__main__":
    unittest.main()
