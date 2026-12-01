"""Compliance PR 1 (Part A): the deterministic zero-LLM Black-Box Layer A (`harness.run_blackbox_layer_a`,
`harness run-layer-a`, `factonio_bootstrap_verify(action="run-layer-a")`), the single-card deterministic fast path in
`spawn_verification_pair`, its downstream consumers (`local_branch_verification_status`, `compute_metrics`), the
`fast_path` tool parameter, the pinned Quint scaffold command and hyphenated-checkout `uvx mypy`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_verify_harness import TestSurfaces, _commit_all, _copy_tracked_checkout, _make_repo, _write

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

# Phase 3b-focused suite: the Phase 3a gate is stubbed to `skipped` (covered in tests/test_phase_3a_gate.py).
from tests._phase3a import start_legacy_gate_stub, stop_legacy_gate_stub

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub

SHA = "c" * 40
HAS_NODE = shutil.which("node") is not None
HAS_UVX = shutil.which("uvx") is not None
PASSING_RECEIPT = {"ran": True, "ok": True, "harness_valid": True, "doctor_ok": True, "hooks_ok": True,
                   "cqs_ok": True, "formal_specs_in_sync": True, "scripts_ok": True, "repo_clean": True,
                   "scripts_run": 1, "scripts_passed": 1}


def _harnessed_repo(home: Path) -> Path:
    from factonio.harness import bootstrap_verify_harness

    repo = _make_repo(home)
    res = bootstrap_verify_harness(str(repo), hooks=[
        {"name": "arch", "kind": "architecture", "command": "true"},
        {"name": "props", "kind": "property_test", "command": "true"},
    ])
    assert res["written"], res
    _commit_all(repo, "harness")
    return repo


def _scenarios(home: Path, files: dict[str, str]) -> Path:
    top = home / "runs" / "t-la" / "holdout"
    top.mkdir(parents=True)
    for rel, text in files.items():
        _write(top, rel, text)
    return top


def _run_cli(*argv: str) -> tuple[int, str, str]:
    return TestSurfaces("_cli")._cli()(*argv)


class TestClassifyHoldoutScript(unittest.TestCase):
    def test_runners_and_prose(self):
        from factonio.formal_verification import classify_holdout_script

        for rel, runner in (("check.py", "python"), ("a/b/check.js", "node"), ("x.mjs", "node"), ("y.cjs", "node"),
                            ("deep/dir-1/v_2.py", "python")):
            self.assertEqual(classify_holdout_script(rel), runner, rel)
        for rel in ("scenario.md", "notes.txt", "Makefile", ".py", "x.PY", "x.ts", "x.py.md"):
            self.assertIsNone(classify_holdout_script(rel), rel)

    def test_non_canonical_or_unsafe_paths_never_execute(self):
        from factonio.formal_verification import classify_holdout_script

        for rel in ("", "/abs/x.py", "~/x.py", "@x.py", "a/@b.py", "../x.py", "a/../x.py", "./x.py", "a//x.py",
                    "a/", "a\\b.py", "*.py", "x?.py", "[x].py", "a;b.py", "a&b.py", "a|b.py", "a$b.py", "a`b`.py",
                    "a'b.py", 'a"b.py', "a(b).py", "a<b.py", "a b.py", "a\tb.py", "a\nb.py", "a\x00b.py",
                    "a\x1bb.py", "{a,b}.py", None, 7, ["x.py"]):
            self.assertIsNone(classify_holdout_script(rel), repr(rel))


class TestRunBlackboxLayerA(unittest.TestCase):
    def test_passing_receipt_is_barrier_safe_fast_path_evidence(self):
        from factonio.formal_verification import evaluate_verification_fast_path
        from factonio.harness import run_blackbox_layer_a
        from factonio.vocabulary import contains_holdout_reference

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {
                "secret-flow.md": "Prose scenario: the secret-flow walkthrough.",
                "sub/boundary_secret.py": (
                    "import os, sys, tempfile\n"
                    "tmp = tempfile.gettempdir()\n"
                    "assert tmp == os.environ['TMPDIR'] and 'factonio-layer-a-' in tmp, tmp\n"
                    "assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'\n"
                    "open(os.path.join(tmp, 'scratch.txt'), 'w').write('x')\n"
                    "open(os.path.join(os.environ['HOME'], 'tmp-seen.txt'), 'w').write(tmp)\n"
                    "print('SECRET-STDOUT-MARKER'); print('SECRET-STDERR-MARKER', file=sys.stderr)\n"
                ),
            })
            res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual(set(res), {"ok", "ran", "repo", "doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync",
                                        "executable_holdouts_ok", "required_hooks", "hook_results", "layer_a_result",
                                        "holdout_scenarios", "errors"})
            la = res["layer_a_result"]
            self.assertEqual(la, {**PASSING_RECEIPT, "scripts_run": 1, "scripts_passed": 1})
            self.assertEqual(res["holdout_scenarios"], [{"name": "scenario-01", "executable": False},
                                                       {"name": "scenario-02", "executable": True}])
            self.assertEqual(res["required_hooks"], [{"name": "arch", "kind": "architecture", "optional": False},
                                                     {"name": "props", "kind": "property_test", "optional": False}])
            self.assertEqual(res["hook_results"], [{"name": "arch", "ok": True}, {"name": "props", "ok": True}])
            self.assertEqual(res["errors"], [])
            dump = json.dumps(res)
            for leak in (str(top), str(home), "secret", "boundary", "SECRET-STD", ".md", ".py"):
                self.assertNotIn(leak, dump)
            for public in (la, res["errors"], res["required_hooks"], res["hook_results"], res["repo"],
                           [s["name"] for s in res["holdout_scenarios"]]):
                self.assertFalse(contains_holdout_reference(json.dumps(public)), public)
            # The isolated TMPDIR is removed afterwards, and the repo is untouched.
            seen = Path((Path(os.environ["HOME"]) / "tmp-seen.txt").read_text())
            self.assertFalse(seen.exists())
            self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True,
                                            text=True, check=True).stdout, "")
            # The receipt is exactly the evidence the fast path consumes.
            mode = evaluate_verification_fast_path(
                enabled=True, changed_files=["validators.py"], pure_core_globs=["validators.py"],
                required_hooks=res["required_hooks"], hook_results=res["hook_results"],
                layer_a_result=la, holdout_scenarios=[s for s in res["holdout_scenarios"] if s["executable"]],
                formal_specs_in_sync=res["formal_specs_in_sync"])
            self.assertEqual(mode["diff_mode"], "fast_path", mode["diff_escalation_reasons"])

    def test_failing_script_or_repo_mutation_fails_closed(self):
        from factonio.harness import run_blackbox_layer_a

        cases = {
            "exit": ("import sys\nsys.exit(3)\n", "scenario-01 failed (exit 3)"),
            "mutation": ("open('mutated.txt', 'w').write('x')\n",
                         "the repository changed while scenario scripts ran, or its state could not be verified"),
        }
        for label, (source, error) in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo = _harnessed_repo(home)
                top = _scenarios(home, {"check_one.py": source})
                res = run_blackbox_layer_a(str(repo), holdout_dir=top)
                self.assertFalse(res["ok"])
                self.assertFalse(res["executable_holdouts_ok"])
                self.assertFalse(res["layer_a_result"]["ok"])
                self.assertFalse(res["layer_a_result"]["scripts_ok"])
                self.assertIn(error, res["errors"])
                self.assertEqual(res["layer_a_result"]["repo_clean"], label != "mutation")

    def test_timeout_is_bounded(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"slow.py": "import time\ntime.sleep(30)\n"})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top, timeout=1)
            self.assertFalse(res["ok"])
            self.assertIn("scenario-01 timed out after 1s", res["errors"])

    @unittest.skipUnless(HAS_NODE, "node is required for .mjs scenarios")
    def test_node_scripts_run_via_node(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"ok.mjs": "process.exit(0)\n", "bad.cjs": "process.exit(4)\n"})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertEqual(res["errors"], ["scenario-01 failed (exit 4)"])
            self.assertEqual((res["layer_a_result"]["scripts_run"], res["layer_a_result"]["scripts_passed"]), (2, 1))

    def test_symlinks_special_files_and_bounds_fail_closed_without_leaking(self):
        from factonio import harness
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"real_check.py": "print(1)\n"})
            os.symlink(repo / "pyproject.toml", top / "linked_secret.py")
            os.symlink(repo, top / "linked_dir")
            os.mkfifo(top / "pipe_secret")
            res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertFalse(res["ok"])
            self.assertFalse(res["executable_holdouts_ok"])
            self.assertEqual(res["holdout_scenarios"], [{"name": "scenario-01", "executable": True}])
            self.assertIn("3 scenario entry(ies) are symlinks, special files or unreadable", res["errors"])
            for leak in ("linked", "pipe", "secret", str(top)):
                self.assertNotIn(leak, json.dumps(res))
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {f"s{i}.md": "x" for i in range(harness.LAYER_A_MAX_ENTRIES + 1)})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertFalse(res["ok"])
            self.assertIn(f"scenario directory exceeds {harness.LAYER_A_MAX_ENTRIES} entries", res["errors"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read a mode-000 file")
    def test_unreadable_prose_scenario_fails_closed_without_leaking(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"real_check.py": "print(1)\n", "notes.md": "secret prose"})
            notes = top / "notes.md"
            notes.chmod(0)
            try:
                res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            finally:
                notes.chmod(0o644)
            self.assertEqual((res["ok"], res["executable_holdouts_ok"], res["layer_a_result"]["ok"]),
                             (False, False, False))
            self.assertEqual(res["holdout_scenarios"], [{"name": "scenario-01", "executable": True}])
            self.assertEqual(res["errors"], ["1 scenario entry(ies) are symlinks, special files or unreadable"])
            dump = json.dumps(res)
            for leak in ("notes", ".md", "secret", str(top), str(home)):
                self.assertNotIn(leak, dump)
            notes.chmod(0o644)
            readable = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertTrue(readable["ok"], readable["errors"])

    def test_invalid_inputs_raise_without_naming_the_directory(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"a.md": "x"})
            link = home / "linked-dir"
            os.symlink(top, link)
            for kwargs in ({"holdout_dir": top / "missing"}, {"holdout_dir": top / "a.md"}, {"holdout_dir": link},
                           {"holdout_dir": ""}, {"holdout_dir": "  "}, {"holdout_dir": True},
                           {"holdout_dir": top, "timeout": 0}, {"holdout_dir": top, "timeout": True},
                           {"holdout_dir": top, "timeout": -5}, {"holdout_dir": top, "timeout": "9"}):
                with self.subTest(kwargs), self.assertRaises(ValueError) as cm:
                    run_blackbox_layer_a(str(repo), **kwargs)
                self.assertNotIn(str(home), str(cm.exception))

    def test_failing_harness_hook_fails_the_receipt(self):
        from factonio.harness import bootstrap_verify_harness, run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[{"name": "arch", "kind": "architecture", "command": "false"}])
            _commit_all(repo, "harness")
            res = run_blackbox_layer_a(str(repo), holdout_dir=_scenarios(home, {"x.md": "x"}))
            self.assertEqual((res["ok"], res["hooks_ok"], res["layer_a_result"]["hooks_ok"]), (False, False, False))
            self.assertEqual(res["hook_results"], [{"name": "arch", "ok": False}])
            self.assertIn("Required hook 'arch' failed", res["errors"])

    def test_cli_and_tool_entrypoints(self):
        from factonio.agent_tools import _tool_bootstrap_verify

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"check_ok.py": "print('ok')\n"})
            code, out, _ = _run_cli("harness", "run-layer-a", str(repo), "--holdout-dir", str(top), "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["action"], payload["ok"]), (0, "run-layer-a", True))
            code, out, _ = _run_cli("harness", "run-layer-a", str(repo), "--holdout-dir", str(top))
            self.assertEqual(code, 0)
            self.assertIn("PASS: ", out)
            self.assertIn("(1/1 script(s) passed, 1/1 scenario(s) executable)", out)
            code, out, _ = _run_cli("harness", "run-layer-a", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            self.assertIn("requires --holdout-dir", json.loads(out)["error"])
            (top / "bad_check.py").write_text("raise SystemExit(2)\n", encoding="utf-8")
            code, out, _ = _run_cli("harness", "run-layer-a", str(repo), "--holdout-dir", str(top), "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            res = _tool_bootstrap_verify({"action": "run-layer-a", "repo": str(repo), "holdout_dir": str(top),
                                          "timeout": 30})
            self.assertEqual((res["action"], res["ok"]), ("run-layer-a", False))
            with self.assertRaisesRegex(ValueError, "requires holdout_dir"):
                _tool_bootstrap_verify({"action": "run-layer-a", "repo": str(repo)})


_MISSING_API = ("unit_scenarios_missing: no scenario directory for unit 'api' in the unit-partitioned scenario "
                "directory")
_LEGACY_LAYER_A_KEYS = {"ok", "ran", "repo", "doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync",
                        "executable_holdouts_ok", "required_hooks", "hook_results", "layer_a_result",
                        "holdout_scenarios", "errors"}
_PASS = "print('ok')\n"
_FAIL = "raise SystemExit(4)\n"


class TestUnitScopedHoldoutDirs(unittest.TestCase):
    """`holdout/<unit-slug>/`: `harness.resolve_holdout_scope`, cache-dir pruning and `run_blackbox_layer_a(unit=...)`."""

    def test_resolve_holdout_scope_modes(self):
        from factonio.harness import resolve_holdout_scope

        with isolated_hermes_home() as home:
            top = _scenarios(home, {"api/check_api.py": _PASS, "web/check_web.py": _FAIL, "shared.md": "x"})
            root = top.resolve()
            self.assertEqual(resolve_holdout_scope(top), {"root": root, "scoped_dir": root, "unit": None,
                                                          "mode": "all", "subdir": None, "errors": []})
            self.assertEqual(resolve_holdout_scope(top, unit=" API "),
                             {"root": root, "scoped_dir": root / "api", "unit": "api", "mode": "unit",
                              "subdir": "api", "errors": []})
            self.assertEqual(resolve_holdout_scope(top, unit="cli"),
                             {"root": root, "scoped_dir": None, "unit": "cli", "mode": "missing", "subdir": None,
                              "errors": [_MISSING_API.replace("'api'", "'cli'")]})
        with isolated_hermes_home() as home:
            top = _scenarios(home, {"check_flat.py": _PASS, ".pytest_cache/x": "", "__pycache__/y.pyc": "",
                                    "node_modules/z.js": ""})
            scope = resolve_holdout_scope(top, unit="api")
            self.assertEqual((scope["mode"], scope["scoped_dir"], scope["errors"]), ("flat", top.resolve(), []))

    def test_symlinks_and_special_entries_fail_closed_without_following(self):
        from factonio.harness import resolve_holdout_scope

        with isolated_hermes_home() as home:
            top = _scenarios(home, {"web/check_web.py": _PASS})
            elsewhere = home / "elsewhere"
            elsewhere.mkdir()
            os.symlink(elsewhere, top / "api")
            scope = resolve_holdout_scope(top, unit="api")
            self.assertEqual((scope["mode"], scope["scoped_dir"], scope["subdir"]), ("bad", None, None))
            self.assertEqual(scope["errors"], ["1 scenario entry(ies) are symlinks, special files or unreadable"])
        with isolated_hermes_home() as home:
            top = _scenarios(home, {"api/check_api.py": _PASS})
            os.symlink(home, top / "__pycache__")
            os.mkfifo(top / "pipe")
            scope = resolve_holdout_scope(top, unit="api")
            self.assertEqual((scope["mode"], scope["scoped_dir"]), ("bad", None))
            self.assertEqual(scope["errors"], ["2 scenario entry(ies) are symlinks, special files or unreadable"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses mode-000 permissions")
    def test_unreadable_top_level_entry_fails_closed_with_zero_scripts(self):
        from factonio.harness import resolve_holdout_scope, run_blackbox_layer_a
        from factonio.vocabulary import contains_holdout_reference

        bad = ["1 scenario entry(ies) are symlinks, special files or unreadable"]
        for locked_rel, files in (("web", {"web/check_web_secret.py": _PASS}),
                                  (".pytest_cache", {".pytest_cache/v_secret": "x"}),
                                  ("__pycache__", {"__pycache__/x_secret.pyc": "x"}),
                                  ("notes_secret.md", {"notes_secret.md": "x"})):
            with self.subTest(locked=locked_rel), isolated_hermes_home() as home:
                repo = _harnessed_repo(home)
                marker = home / "ran.txt"
                top = _scenarios(home, {"api/check_api.py": f"open({str(marker)!r}, 'w').write('x')\n", **files})
                locked = top / locked_rel
                locked.chmod(0)
                try:
                    scope = resolve_holdout_scope(top, unit="api")
                    res = run_blackbox_layer_a(str(repo), holdout_dir=top, unit="api")
                finally:
                    locked.chmod(0o755)
                self.assertEqual((scope["mode"], scope["scoped_dir"], scope["subdir"], scope["errors"]),
                                 ("bad", None, None, bad))
                self.assertEqual((res["ok"], res["executable_holdouts_ok"], res["layer_a_result"]["scripts_ok"],
                                  res["layer_a_result"]["scripts_run"], res["holdout_scenarios"], res["errors"]),
                                 (False, False, False, 0, [], bad))
                self.assertFalse(marker.exists(), "no script may run when a top-level entry is unreadable")
                dump = json.dumps(res)
                for leak in (str(top), "secret", "web", "cache", "notes"):
                    self.assertNotIn(leak, dump)
                for public in (res["layer_a_result"], res["errors"], res["unit"], res["holdout_scenarios"]):
                    self.assertFalse(contains_holdout_reference(json.dumps(public)), public)

    def test_invalid_unit_raises_before_touching_disk(self):
        from factonio.harness import resolve_holdout_scope, run_blackbox_layer_a

        with isolated_hermes_home() as home:
            missing = home / "no-such-dir"
            for bad in ("../api", "a/b", "", "  ", "a\x00b", "holdout", "a_b", 5, True, ["api"]):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^unit "):
                    resolve_holdout_scope(missing, unit=bad)
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^unit "):
                    run_blackbox_layer_a(str(missing), holdout_dir=missing, unit=bad)

    def test_walk_prunes_real_cache_dirs_but_not_symlinked_ones(self):
        from factonio.harness.layer_a import walk_scenarios

        with isolated_hermes_home() as home:
            top = _scenarios(home, {"a.py": "", "api/b.py": "", "api/__pycache__/b.pyc": "", ".pytest_cache/v": "",
                                    "node_modules/m.js": "", "api/.hidden/c.py": ""})
            self.assertEqual(walk_scenarios(top), (["a.py", "api/b.py"], []))
            os.symlink(home, top / "api" / ".cache")
            self.assertEqual(walk_scenarios(top), (["a.py", "api/b.py"],
                                                   ["1 scenario entry(ies) are symlinks, special files or unreadable"]))

    def test_unit_runs_only_its_own_scripts(self):
        from factonio.harness import run_blackbox_layer_a
        from factonio.vocabulary import contains_holdout_reference

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"api/check_api_secret.py": _PASS, "api/story.md": "x",
                                    "web/check_web_secret.py": _FAIL, "top_secret.py": _FAIL})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top, unit="api")
            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual(set(res), _LEGACY_LAYER_A_KEYS | {"unit"})
            self.assertEqual(res["unit"], "api")
            self.assertEqual((res["layer_a_result"]["scripts_run"], res["layer_a_result"]["scripts_passed"]), (1, 1))
            self.assertEqual(res["holdout_scenarios"], [{"name": "scenario-01", "executable": True},
                                                       {"name": "scenario-02", "executable": False}])
            dump = json.dumps(res)
            for leak in (str(top), "secret", "web", "story"):
                self.assertNotIn(leak, dump)
            for public in (res["layer_a_result"], res["errors"], res["unit"], res["holdout_scenarios"]):
                self.assertFalse(contains_holdout_reference(json.dumps(public)), public)
            unscoped = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertEqual(set(unscoped), _LEGACY_LAYER_A_KEYS)
            self.assertFalse(unscoped["ok"])
            self.assertEqual((unscoped["layer_a_result"]["scripts_run"], unscoped["layer_a_result"]["scripts_passed"]),
                             (3, 1))

    def test_missing_unit_in_partitioned_dir_runs_zero_scripts_and_fails_closed(self):
        from factonio.harness import run_blackbox_layer_a
        from factonio.vocabulary import contains_holdout_reference, scrub_public

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            marker = home / "ran.txt"
            top = _scenarios(home, {"web/check_web.py": f"open({str(marker)!r}, 'w').write('x')\n"})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top, unit="api")
            self.assertEqual((res["ok"], res["executable_holdouts_ok"], res["unit"]), (False, False, "api"))
            self.assertEqual(res["layer_a_result"]["scripts_run"], 0)
            self.assertEqual(res["holdout_scenarios"], [])
            self.assertEqual(res["errors"], [_MISSING_API])
            self.assertFalse(marker.exists(), "no other unit's script may run")
            self.assertFalse(contains_holdout_reference(_MISSING_API))
            self.assertEqual(scrub_public(_MISSING_API), _MISSING_API)
            self.assertNotIn("web", json.dumps(res))

    def test_flat_dir_with_unit_falls_back_to_every_scenario(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"check_one.py": _PASS, "check_two.py": _PASS, "__pycache__/x.pyc": "",
                                    ".pytest_cache/README.md": "x"})
            res = run_blackbox_layer_a(str(repo), holdout_dir=top, unit="api")
            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual((res["unit"], res["layer_a_result"]["scripts_run"], len(res["holdout_scenarios"])),
                             ("api", 2, 2))

    def test_cli_and_tool_forward_unit(self):
        from factonio.agent_tools import _tool_bootstrap_verify

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"api/check_api.py": _PASS, "web/check_web.py": _FAIL})
            base = ("harness", "run-layer-a", str(repo), "--holdout-dir", str(top))
            code, out, _ = _run_cli(*base, "--unit", "api", "--json")
            self.assertEqual((code, json.loads(out)["ok"], json.loads(out)["unit"]), (0, True, "api"))
            code, out, _ = _run_cli(*base, "--unit", "api")
            self.assertEqual(code, 0)
            self.assertIn("  unit: api", out)
            code, out, _ = _run_cli(*base, "--unit", "cli", "--json")
            self.assertEqual((code, json.loads(out)["errors"]), (1, [_MISSING_API.replace("'api'", "'cli'")]))
            code, out, _ = _run_cli(*base, "--unit", "../web", "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            self.assertIn("unit", json.loads(out)["error"])
            code, out, _ = _run_cli(*base, "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))
            self.assertNotIn("unit", json.loads(out))
            args = {"action": "run-layer-a", "repo": str(repo), "holdout_dir": str(top)}
            res = _tool_bootstrap_verify({**args, "unit": "api"})
            self.assertEqual((res["ok"], res["unit"]), (True, "api"))
            for bad in (None, "", "Web/x", 3):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    _tool_bootstrap_verify({**args, "unit": bad})


_MUTATED = "the repository changed while scenario scripts ran, or its state could not be verified"


def _git_script(*args: str) -> str:
    return f"import subprocess\nsubprocess.run({['git', *args]!r}, check=True)\n"


class TestLayerAFullTreeSnapshot(unittest.TestCase):
    """Layer A snapshots the whole tree (ignored files and git metadata included) and fails closed on any change."""

    def _assert_fails_closed(self, res: dict[str, Any], *leaks: str) -> None:
        la = res["layer_a_result"]
        self.assertEqual((res["ok"], res["executable_holdouts_ok"], la["ok"], la["repo_clean"]),
                         (False, False, False, False))
        self.assertEqual(res["errors"], [_MUTATED])
        dump = json.dumps(res)
        for leak in ("runtime.db", ".git", "refs/", "config", "probe", *leaks):
            self.assertNotIn(leak, dump)

    def _repo(self, home: Path) -> Path:
        repo = _harnessed_repo(home)
        _write(repo, ".gitignore", "runtime.db\ncache/\n")
        _commit_all(repo, "ignore runtime state")
        _write(repo, "runtime.db", "before")
        return repo

    def test_ignored_file_and_git_metadata_mutations_fail_closed(self):
        from factonio.harness import run_blackbox_layer_a

        cases = {
            "overwrite ignored file": "open('runtime.db', 'w').write('after')\n",
            "create ignored file": "import os\nos.makedirs('cache')\nopen('cache/x', 'w').write('x')\n",
            "git config": _git_script("config", "core.fileMode", "false"),
            "git update-ref": _git_script("update-ref", "refs/heads/probe", "HEAD"),
        }
        for label, source in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo = self._repo(home)
                res = run_blackbox_layer_a(str(repo), holdout_dir=_scenarios(home, {"check_one.py": source}))
                self._assert_fails_closed(res, str(repo))

    def test_untouched_ignored_state_stays_clean(self):
        from factonio.harness import run_blackbox_layer_a

        with isolated_hermes_home() as home:
            repo = self._repo(home)
            res = run_blackbox_layer_a(str(repo), holdout_dir=_scenarios(home, {"check_one.py": "x = 1\n"}))
            self.assertTrue(res["ok"], res["errors"])
            self.assertTrue(res["layer_a_result"]["repo_clean"])

    def test_linked_worktree_common_git_config_mutation_fails_closed(self):
        from factonio.harness import run_blackbox_layer_a
        from tests.test_verify_harness import _git

        with isolated_hermes_home() as home:
            main = self._repo(home)
            linked = home / "linked"
            _git(main, "worktree", "add", "-q", "-b", "linked", str(linked))
            self.assertTrue((linked / ".git").is_file())
            clean = run_blackbox_layer_a(str(linked), holdout_dir=_scenarios(home, {"check_one.py": "x = 1\n"}))
            self.assertTrue(clean["ok"], clean["errors"])
            shutil.rmtree(home / "runs")
            source = _git_script("config", "core.fileMode", "false")
            res = run_blackbox_layer_a(str(linked), holdout_dir=_scenarios(home, {"check_one.py": source}))
            self._assert_fails_closed(res, str(linked), str(main))

    def test_linked_worktree_common_git_object_write_fails_closed(self):
        from factonio.harness import run_blackbox_layer_a
        from tests.test_verify_harness import _git

        source = ("import subprocess\n"
                  "subprocess.run(['git', 'hash-object', '-w', '--stdin'], input=b'layer-a object write', check=True)\n")
        with isolated_hermes_home() as home:
            main = self._repo(home)
            linked = home / "linked"
            _git(main, "worktree", "add", "-q", "-b", "linked", str(linked))
            oid = subprocess.run(["git", "hash-object", "--stdin"], input=b"layer-a object write", cwd=linked,
                                 capture_output=True, check=True).stdout.decode().strip()
            obj = main / ".git" / "objects" / oid[:2] / oid[2:]
            read_only = _git_script("cat-file", "-e", "HEAD")
            clean = run_blackbox_layer_a(str(linked), holdout_dir=_scenarios(home, {"check_one.py": read_only}))
            self.assertTrue(clean["ok"], clean["errors"])
            self.assertTrue(clean["layer_a_result"]["repo_clean"])
            self.assertFalse(obj.exists())
            shutil.rmtree(home / "runs")
            res = run_blackbox_layer_a(str(linked), holdout_dir=_scenarios(home, {"check_one.py": source}))
            self.assertTrue(obj.exists(), "the scenario must have written into the shared common git dir")
            self._assert_fails_closed(res, str(linked), str(main), oid, "objects")

    def test_truncated_or_unreadable_snapshot_fails_closed(self):
        from unittest import mock

        from factonio import harness

        with self.subTest("cap exceeded"), isolated_hermes_home() as home:
            repo = self._repo(home)
            with mock.patch.object(harness, "_MAX_LAYER_A_SCAN", 3):
                res = harness.run_blackbox_layer_a(str(repo), holdout_dir=_scenarios(home, {"check_one.py": "x = 1\n"}))
            self._assert_fails_closed(res, str(repo))
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root can list a mode-000 directory")
        with self.subTest("unreadable directory"), isolated_hermes_home() as home:
            repo = self._repo(home)
            locked = repo / "cache"
            locked.mkdir()
            locked.chmod(0)
            try:
                res = harness.run_blackbox_layer_a(str(repo), holdout_dir=_scenarios(home, {"check_one.py": "x = 1\n"}))
            finally:
                locked.chmod(0o755)
            self._assert_fails_closed(res, str(repo))


def _eligible_fast_path(**over: Any) -> dict[str, Any]:
    return {
        "enabled": True, "changed_files": ["validators.py"], "pure_core_globs": ["validators.py"],
        "required_hooks": [{"name": "arch", "kind": "architecture", "optional": False},
                           {"name": "props", "kind": "property_test", "optional": False}],
        "hook_results": [{"name": "arch", "ok": True}, {"name": "props", "ok": True}],
        "layer_a_result": dict(PASSING_RECEIPT), "holdout_scenarios": [{"name": "scenario-01", "executable": True}],
        "has_ui": False, "formal_specs_in_sync": True, **over,
    }


def _spawn(home: Path, **kwargs: Any) -> dict[str, Any]:
    from factonio.orchestrator import spawn_verification_pair
    from tests.test_local_publish_gate import _register

    _register(home)
    return spawn_verification_pair("acme/svc", "t-la", 5, head_sha=SHA, **kwargs)


def _spawn_rows(tenant: str = "t-la") -> list[dict[str, Any]]:
    from factonio.trail import query_decisions

    return [r for r in query_decisions(tenant=tenant, phase="verify") if r["decision"] == "spawn_verify"]


class TestDeterministicSingleCard(unittest.TestCase):
    def test_clean_receipt_spawns_only_the_diff_card(self):
        from factonio.vocabulary import contains_holdout_reference
        from tests.test_local_publish_gate import _get_task
        from tests.test_verify_panel import _task_count

        with isolated_hermes_home() as home:
            res = _spawn(home, fast_path=_eligible_fast_path())
            self.assertEqual(_task_count(), 1)
            self.assertEqual((res["verify_blackbox_task_id"], res["blackbox_card_id"], res["blackbox_model"]),
                             (None, None, None))
            self.assertEqual(res["blackbox_mode"], "layer_a_deterministic")
            self.assertEqual(res["layer_a_receipt"], PASSING_RECEIPT)
            self.assertEqual(res["verification_mode"]["diff_mode"], "fast_path")
            diff = _get_task(res["verify_diff_task_id"])
            self.assertEqual(diff.title, "[verify:diff] acme/svc#5")
            self.assertIn("- Diff mode: `fast_path`", diff.body)
            self.assertNotIn("scenario-01", diff.body)
            self.assertNotIn("Layer B", diff.body)
            row = _spawn_rows()[0]
            ev = row["evidence"]
            self.assertEqual((ev["blackbox_mode"], ev["verify_blackbox_task_id"], ev["blackbox_card_id"],
                              ev["diff_mode"], ev["verify_diff_task_id"]),
                             ("layer_a_deterministic", None, None, "fast_path", res["verify_diff_task_id"]))
            self.assertEqual(ev["layer_a_receipt"], PASSING_RECEIPT)
            self.assertFalse(contains_holdout_reference(json.dumps(ev)))

    def test_anything_short_of_a_clean_standard_fast_path_keeps_both_cards(self):
        from tests.test_verify_panel import _task_count

        cases = {
            "no fast_path": {},
            "failing receipt": {"fast_path": _eligible_fast_path(layer_a_result={**PASSING_RECEIPT, "ok": False})},
            "none sub-flag": {"fast_path": _eligible_fast_path(layer_a_result={**PASSING_RECEIPT, "repo_clean": None})},
            "holdout reference": {"fast_path": _eligible_fast_path(layer_a_result={**PASSING_RECEIPT,
                                                                                    "note": "holdout/s1.md"})},
            "prose scenario": {"fast_path": _eligible_fast_path(holdout_scenarios=[{"executable": False}])},
            "full diff": {"fast_path": _eligible_fast_path(changed_files=["commands.py"])},
            "not a mapping": {"fast_path": _eligible_fast_path(layer_a_result=[True])},
        }
        for label, kwargs in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                res = _spawn(home, **kwargs)
                self.assertEqual(_task_count(), 2)
                self.assertEqual(res["blackbox_mode"], "layer_a_and_b")
                self.assertEqual(res["blackbox_card_id"], res["verify_blackbox_task_id"])
                self.assertIsNotNone(res["verify_blackbox_task_id"])
                self.assertNotIn("layer_a_receipt", res)
                ev = _spawn_rows()[0]["evidence"]
                self.assertEqual((ev["blackbox_mode"], ev["blackbox_card_id"]),
                                 ("layer_a_and_b", res["verify_blackbox_task_id"]))
                self.assertNotIn("layer_a_receipt", ev)

    def test_high_rigor_panel_never_skips_blackbox(self):
        from tests.test_verify_panel import _task_count

        with isolated_hermes_home() as home:
            res = _spawn(home, fast_path=_eligible_fast_path(), rigor="high",
                         panel_models=["openai/gpt-5", "anthropic/claude-opus-4-6"])
            self.assertEqual(_task_count(), 4)
            self.assertEqual(res["verification_mode"]["diff_mode"], "full")
            self.assertEqual((res["blackbox_mode"], res["blackbox_card_id"]),
                             ("layer_a_and_b", res["verify_blackbox_task_id"]))
            ev = _spawn_rows()[0]["evidence"]
            self.assertEqual((ev["blackbox_mode"], ev["blackbox_card_id"]),
                             ("layer_a_and_b", res["verify_blackbox_task_id"]))

    def test_tool_forwards_fast_path_raw(self):
        from factonio.agent_tools import _SPAWN_VERIFY_TOOL, _tool_spawn_verify
        from factonio.orchestrator import _FAST_PATH_KEYS
        from tests.test_local_publish_gate import _register
        from tests.test_verify_panel import _task_count

        props = _SPAWN_VERIFY_TOOL.parameters["properties"]
        self.assertEqual(set(props["fast_path"]["properties"]), set(_FAST_PATH_KEYS))
        self.assertNotIn("fast_path", _SPAWN_VERIFY_TOOL.parameters["required"])
        with isolated_hermes_home() as home:
            _register(home)
            res = _tool_spawn_verify({"repo": "acme/svc", "tenant": "t-la", "pr_number": 5, "head_sha": SHA,
                                      "fast_path": _eligible_fast_path()})
            self.assertEqual((res["blackbox_mode"], _task_count()), ("layer_a_deterministic", 1))
            for bad in ({**_eligible_fast_path(), "surprise": 1}, ["enabled"], "yes"):
                with self.assertRaises(ValueError):
                    _tool_spawn_verify({"repo": "acme/svc", "tenant": "t-la", "pr_number": 6, "fast_path": bad})
            self.assertEqual(_task_count(), 1)
            weak = _tool_spawn_verify({"repo": "acme/svc", "tenant": "t-la", "pr_number": 7,
                                       "fast_path": _eligible_fast_path(enabled="true")})
            self.assertEqual((weak["blackbox_mode"], weak["verification_mode"]["diff_mode"]), ("layer_a_and_b", "full"))


class TestDownstreamConsumers(unittest.TestCase):
    def _local(self, home: Path, *, receipt: Any = PASSING_RECEIPT, verdict: str = "pass") -> tuple[dict, Path]:
        res = _spawn_local(home, verdict=verdict)
        self.assertEqual(res["blackbox_mode"], "layer_a_deterministic")
        if receipt is not PASSING_RECEIPT:
            _supersede_with_receipt(res, receipt)
        return res, home / ".hermes" / "kanban.db"

    def test_local_status_accepts_a_valid_deterministic_receipt(self):
        from factonio.metrics import compute_metrics
        from factonio.verification import local_branch_verification_status

        with isolated_hermes_home() as home:
            res, _ = self._local(home)
            db = Path(os.environ["HERMES_KANBAN_DB"])
            status = local_branch_verification_status(db, repo="acme/svc", branch="feat", head_sha=res["sha"])
            self.assertEqual((status["verified"], status["mode"], status["consensus"], status["blackbox_mode"]),
                             (True, "standard", "pass", "layer_a_deterministic"))
            self.assertEqual(status["reason"], f"verify-diff and deterministic Black-Box Layer A passed at {res['sha']}.")
            bb = compute_metrics(db)["verification"]["blackbox"]
            self.assertEqual((bb["pass"], bb["deterministic_layer_a"], bb["inconclusive"], bb["pass_rate"]),
                             (1, 1, 0, 1.0))

    def test_local_status_and_metrics_fail_closed_on_a_bad_receipt(self):
        from factonio.metrics import compute_metrics
        from factonio.verification import local_branch_verification_status

        for label, receipt in (("failing", {**PASSING_RECEIPT, "ok": False}), ("missing", None),
                               ("holdout", {**PASSING_RECEIPT, "note": "holdout/x.md"})):
            with self.subTest(label), isolated_hermes_home() as home:
                res, _ = self._local(home, receipt=receipt)
                db = Path(os.environ["HERMES_KANBAN_DB"])
                status = local_branch_verification_status(db, repo="acme/svc", branch="feat", head_sha=res["sha"])
                self.assertEqual((status["verified"], status["consensus"], status["blackbox_mode"]),
                                 (False, "pending", "layer_a_deterministic"))
                self.assertIn("Deterministic Black-Box Layer A receipt", status["reason"])
                bb = compute_metrics(db)["verification"]["blackbox"]
                self.assertEqual((bb["pass"], bb["deterministic_layer_a"], bb["inconclusive"]), (0, 0, 1))

    def test_pending_diff_card_keeps_local_status_pending(self):
        from factonio.verification import local_branch_verification_status

        with isolated_hermes_home() as home:
            res, _ = self._local(home, verdict="")
            db = Path(os.environ["HERMES_KANBAN_DB"])
            status = local_branch_verification_status(db, repo="acme/svc", branch="feat", head_sha=res["sha"])
            self.assertEqual((status["verified"], status["consensus"]), (False, "pending"))
            self.assertEqual(status["reason"], "Local verification incomplete: missing a done explicit pass for "
                                               "verify-diff.")

    def test_metrics_cli_prints_deterministic_layer_a(self):
        with isolated_hermes_home() as home:
            self._local(home)
            code, out, _ = _run_cli("metrics")
            self.assertEqual(code, 0)
            self.assertIn("Black-Box Check: pass=1 reject=0 inconclusive=0 pass_rate=100.0% deterministic_layer_a=1",
                          out)


def _spawn_local(home: Path, *, verdict: str) -> dict[str, Any]:
    from factonio.orchestrator import spawn_verification_pair
    from tests.test_local_publish_gate import _register

    _register(home, git_repo=True)
    subprocess.run(["git", "-C", str(home / "dev" / "svc"), "branch", "feat"], check=True)
    sha = subprocess.run(["git", "-C", str(home / "dev" / "svc"), "rev-parse", "HEAD"], capture_output=True,
                         text=True, check=True).stdout.strip()
    res = spawn_verification_pair("acme/svc", "t-loc", branch="feat", head_sha=sha,
                                  fast_path=_eligible_fast_path(layer_a_result=dict(PASSING_RECEIPT)))
    _complete(res["verify_diff_task_id"], verdict)
    return {**res, "sha": sha}


def _complete(task_id: str, verdict: str) -> None:
    from tests.test_local_publish_gate import _complete as complete

    if verdict:
        complete(task_id, verdict)


def _supersede_with_receipt(res: dict[str, Any], receipt: Any) -> None:
    from factonio.trail import log_decision, query_decisions

    prior = [r for r in query_decisions(tenant="t-loc", phase="verify") if r["decision"] == "spawn_verify"][0]
    evidence = {**prior["evidence"], "layer_a_receipt": receipt}
    log_decision("spawn_verify", tenant="t-loc", phase="verify", evidence=evidence, supersedes_id=prior["id"],
                 why="re-recorded receipt")


class TestLayerAMetricsTargetMatching(unittest.TestCase):
    """`compute_metrics` counts a deterministic Layer A pass only when its target matches the named Diff card."""

    def _local(self, home: Path) -> dict[str, Any]:
        res = _spawn_local(home, verdict="")
        self.assertEqual(res["blackbox_mode"], "layer_a_deterministic")
        return res

    def _pr(self, home: Path) -> dict[str, Any]:
        res = _spawn(home, fast_path=_eligible_fast_path())
        self.assertEqual(res["blackbox_mode"], "layer_a_deterministic")
        return res

    def _assert_counts(self, *, passed: int) -> None:
        from factonio.metrics import compute_metrics

        for label, out in (("api", compute_metrics(Path(os.environ["HERMES_KANBAN_DB"]))), ("cli", _metrics_json())):
            with self.subTest(label):
                bb = out["verification"]["blackbox"]
                self.assertEqual((bb["pass"], bb["inconclusive"], bb.get("deterministic_layer_a", 0)),
                                 (passed, 1 - passed, passed))
                self.assertEqual(out["escapes"]["verified_total"], passed)

    def test_exact_local_and_pr_targets_pass(self):
        for label, make in (("local", self._local), ("pr", self._pr)):
            with self.subTest(label), isolated_hermes_home() as home:
                make(home)
                self._assert_counts(passed=1)

    def test_any_target_mismatch_is_inconclusive(self):
        cases = {
            "local": (self._local, "t-loc", {"branch": "other", "base_branch": "dev", "head_sha": "d" * 40,
                                             "verify_diff_task_id": "t_missing", "target_mode": "pr",
                                             "pr_number": 5}),
            "pr": (self._pr, "t-la", {"pr_number": 6, "verify_diff_task_id": "t_missing", "target_mode": "local",
                                      "branch": "feat"}),
        }
        for kind, (make, tenant, changes) in cases.items():
            for field, value in changes.items():
                with self.subTest(kind=kind, field=field), isolated_hermes_home() as home:
                    make(home)
                    _supersede(tenant, **{field: value})
                    self._assert_counts(passed=0)

    def test_pr_head_sha_must_match_the_diff_card_expected_head(self):
        cases = {"superseded": "d" * 40, "missing": None, "abbreviated": "c" * 12, "non-hex": "z" * 40,
                 "not a string": 7, "padded": f" {SHA}"}
        for label, value in cases.items():
            with self.subTest(label), isolated_hermes_home() as home:
                self._pr(home)
                _supersede("t-la", head_sha=value)
                self._assert_counts(passed=0)
        with self.subTest("key removed"), isolated_hermes_home() as home:
            self._pr(home)
            _supersede("t-la", drop=("head_sha",))
            self._assert_counts(passed=0)
        with self.subTest("case-insensitive exact SHA"), isolated_hermes_home() as home:
            self._pr(home)
            _supersede("t-la", head_sha=SHA.upper())
            self._assert_counts(passed=1)

    def test_pr_fast_path_without_a_full_head_sha_keeps_the_blackbox_card(self):
        from factonio.orchestrator import spawn_verification_pair
        from tests.test_local_publish_gate import _register
        from tests.test_verify_panel import _task_count

        for label, head in (("missing", None), ("abbreviated", "c" * 12)):
            with self.subTest(label), isolated_hermes_home() as home:
                _register(home)
                res = spawn_verification_pair("acme/svc", "t-la", 5, head_sha=head, fast_path=_eligible_fast_path())
                self.assertEqual((res["blackbox_mode"], _task_count()), ("layer_a_and_b", 2))
                self.assertIsNotNone(res["verify_blackbox_task_id"])

    def test_diff_card_expected_head_stamp_is_parsed_strictly(self):
        from factonio.metrics import _card_expected_head

        line = f"- Expected HEAD SHA: `{SHA}`"
        self.assertEqual(_card_expected_head({"body": f"x\n{line}\ny"}), SHA)
        self.assertEqual(_card_expected_head({"body": f"{line}\n{line}"}), SHA)
        self.assertEqual(_card_expected_head({"body": f"- Expected HEAD SHA: `{SHA.upper()}`"}), SHA)
        for body in ("", None, "- Expected HEAD SHA: `abc`", f"- Expected HEAD SHA: {SHA}",
                     f"{line}\n- Expected HEAD SHA: `{'d' * 40}`", f"  {line}", f"{line} trailing"):
            with self.subTest(body=body):
                self.assertIsNone(_card_expected_head({"body": body}))

    def test_pr_number_must_be_an_exact_int_and_tenant_must_match(self):
        for label, changes in (("bool", {"pr_number": True}), ("str", {"pr_number": "5"})):
            with self.subTest(label), isolated_hermes_home() as home:
                self._pr(home)
                _supersede("t-la", **changes)
                self._assert_counts(passed=0)
        with self.subTest("tenant"), isolated_hermes_home() as home:
            res = self._pr(home)
            _supersede("t-la", new_tenant="t-other", verify_diff_task_id=res["verify_diff_task_id"])
            from factonio.metrics import compute_metrics

            bb = compute_metrics(Path(os.environ["HERMES_KANBAN_DB"]), tenant="t-other")["verification"]["blackbox"]
            self.assertEqual((bb["pass"], bb["inconclusive"]), (0, 1))


class TestLayerAMetricsAssigneeScope(unittest.TestCase):
    """`compute_metrics(assignee=...)` scopes deterministic Layer A rows by the named Diff card's assignee."""

    def _counts(self, **kwargs: Any) -> tuple[int, int, int, int, int, int]:
        from factonio.metrics import compute_metrics

        out = compute_metrics(Path(os.environ["HERMES_KANBAN_DB"]), **kwargs)
        bb, diff = out["verification"]["blackbox"], out["verification"]["diff"]
        return (out["totals"]["cards"], diff["pass"], bb["pass"], bb["inconclusive"],
                bb.get("deterministic_layer_a", 0), out["escapes"]["verified_total"])

    def test_matching_assignee_counts_the_pass(self):
        with isolated_hermes_home() as home:
            _spawn_local(home, verdict="pass")
            self.assertEqual(self._counts(), (1, 1, 1, 0, 1, 1))
            self.assertEqual(self._counts(assignee="factonio"), (1, 1, 1, 0, 1, 1))

    def test_other_assignee_excludes_the_row_entirely(self):
        with isolated_hermes_home() as home:
            _spawn_local(home, verdict="pass")
            self.assertEqual(self._counts(assignee="does-not-exist"), (0, 0, 0, 0, 0, 0))

    def test_diff_card_reassigned_elsewhere_is_out_of_scope(self):
        import sqlite3
        from contextlib import closing

        with isolated_hermes_home() as home:
            res = _spawn_local(home, verdict="pass")
            with closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                conn.execute("UPDATE tasks SET assignee = 'someone-else' WHERE id = ?", (res["verify_diff_task_id"],))
            self.assertEqual(self._counts(), (0, 0, 0, 0, 0, 0))
            self.assertEqual(self._counts(assignee="someone-else"), (1, 1, 1, 0, 1, 1))

    def test_missing_diff_card_on_matching_assignee_stays_inconclusive(self):
        with isolated_hermes_home() as home:
            _spawn_local(home, verdict="pass")
            _supersede("t-loc", verify_diff_task_id="t_missing")
            self.assertEqual(self._counts()[2:5], (0, 1, 0))


class TestLayerATempDirCleanup(unittest.TestCase):
    """The isolated scenario ``TMPDIR`` is always removed, and a failed removal fails the receipt closed."""

    @staticmethod
    def _leftovers(before: set[str]) -> set[str]:
        import tempfile

        return {p.name for p in Path(tempfile.gettempdir()).glob("factonio-layer-a-*")} - before

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores directory permissions")
    def test_read_only_tmpdir_is_removed(self):
        import tempfile

        from factonio.harness import run_blackbox_layer_a

        source = ("import os\n"
                  "tmp = os.environ['TMPDIR']\n"
                  "open(os.path.join(tmp, 'secret.txt'), 'w').write('x')\n"
                  "sub = os.path.join(tmp, 'sub')\n"
                  "os.mkdir(sub)\n"
                  "open(os.path.join(sub, 'nested.txt'), 'w').write('y')\n"
                  "os.chmod(sub, 0o500)\n"
                  "os.chmod(tmp, 0o500)\n"
                  "open(os.path.join(os.environ['HOME'], 'tmp-seen.txt'), 'w').write(tmp)\n")
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"check_perm.py": source})
            before = {p.name for p in Path(tempfile.gettempdir()).glob("factonio-layer-a-*")}
            res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            self.assertTrue(res["ok"], res["errors"])
            self.assertTrue(res["layer_a_result"]["repo_clean"])
            seen = Path((Path(os.environ["HOME"]) / "tmp-seen.txt").read_text())
            self.assertFalse(os.path.lexists(seen))
            self.assertEqual(self._leftovers(before), set())

    def test_failed_removal_fails_closed_without_naming_the_directory(self):
        import tempfile
        from unittest import mock

        from factonio import harness
        from factonio.harness import run_blackbox_layer_a

        real = shutil.rmtree
        seen: list[str] = []

        def flaky(path: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path).name.startswith("factonio-layer-a-"):
                seen.append(str(path))
                raise OSError("simulated teardown failure")
            real(path, *args, **kwargs)

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            top = _scenarios(home, {"check_ok.py": "print(1)\n"})
            before = {p.name for p in Path(tempfile.gettempdir()).glob("factonio-layer-a-*")}
            try:
                with mock.patch.object(harness.shutil, "rmtree", side_effect=flaky):
                    res = run_blackbox_layer_a(str(repo), holdout_dir=top)
            finally:
                for path in seen:
                    real(path, ignore_errors=True)
            self.assertEqual(len(seen), 1)
            self.assertFalse(res["ok"])
            self.assertFalse(res["executable_holdouts_ok"])
            self.assertFalse(res["layer_a_result"]["ok"])
            self.assertFalse(res["layer_a_result"]["repo_clean"])
            self.assertFalse(res["layer_a_result"]["scripts_ok"])
            self.assertEqual(res["errors"], ["Temporary directory cleanup failed."])
            self.assertNotIn(seen[0], json.dumps(res))
            self.assertNotIn("factonio-layer-a-", json.dumps(res))
            self.assertEqual(self._leftovers(before), set())

    def test_tmpdir_replaced_by_a_symlink_is_unlinked_not_followed(self):
        from factonio.harness import _remove_temp_dir

        with isolated_hermes_home() as home:
            target = home / "outside"
            target.mkdir()
            (target / "keep.txt").write_text("k")
            os.chmod(target, 0o500)
            link = home / "factonio-layer-a-link"
            os.symlink(target, link)
            try:
                self.assertTrue(_remove_temp_dir(link))
                self.assertFalse(os.path.lexists(link))
                self.assertEqual((target / "keep.txt").read_text(), "k")
                self.assertEqual(os.stat(target).st_mode & 0o777, 0o500)
            finally:
                os.chmod(target, 0o700)


def _metrics_json() -> dict[str, Any]:
    code, out, err = _run_cli("metrics", "--json")
    assert code == 0, err
    return json.loads(out)


def _supersede(tenant: str, *, new_tenant: str = "", drop: tuple[str, ...] = (), **changes: Any) -> None:
    from factonio.trail import log_decision, query_decisions

    prior = [r for r in query_decisions(tenant=tenant, phase="verify") if r["decision"] == "spawn_verify"][0]
    evidence = {k: v for k, v in {**prior["evidence"], **changes}.items() if k not in drop}
    log_decision("spawn_verify", tenant=new_tenant or tenant, phase="verify", evidence=evidence,
                 supersedes_id=prior["id"], why="re-recorded target")


MALFORMED_FLAG_VALUES: tuple[Any, ...] = (0, 1, "yes", "true", [], {}, False, None)
STRICT_LAYER_A_FLAGS: tuple[str, ...] = ("cqs_ok", "doctor_ok", "hooks_ok", "formal_specs_in_sync", "scripts_ok",
                                         "repo_clean", "ran", "ok", "harness_valid", "executable_holdouts_ok",
                                         "custom_ok")


def _malformed_receipts() -> list[tuple[str, Any, dict[str, Any]]]:
    return [(flag, value, {**PASSING_RECEIPT, flag: value})
            for flag in STRICT_LAYER_A_FLAGS for value in MALFORMED_FLAG_VALUES]


class TestStrictLayerABooleanFlags(unittest.TestCase):
    """Every Layer A boolean sub-flag must be exactly ``True``: truthy or falsy non-bools never earn the fast path."""

    def test_fast_path_and_receipt_validation_fail_closed(self):
        from factonio.formal_verification import evaluate_verification_fast_path
        from factonio.verification import valid_layer_a_receipt

        self.assertEqual(evaluate_verification_fast_path(**_eligible_fast_path())["diff_mode"], "fast_path")
        self.assertTrue(valid_layer_a_receipt(PASSING_RECEIPT))
        for flag, value, receipt in _malformed_receipts():
            with self.subTest(flag=flag, value=value):
                mode = evaluate_verification_fast_path(**_eligible_fast_path(layer_a_result=receipt))
                self.assertEqual((mode["diff_mode"], mode["blackbox_layer_b_required"]), ("full", True))
                self.assertTrue(any("Layer A" in r for r in mode["diff_escalation_reasons"]), mode)
                self.assertFalse(valid_layer_a_receipt(receipt))

    def test_spawn_keeps_both_cards(self):
        from factonio.agent_tools import _tool_spawn_verify
        from factonio.orchestrator import spawn_verification_pair
        from tests.test_local_publish_gate import _register
        from tests.test_verify_panel import _task_count

        with isolated_hermes_home() as home:
            _register(home)
            for pr, (flag, value, receipt) in enumerate(_malformed_receipts(), start=10):
                with self.subTest(flag=flag, value=value):
                    before = _task_count()
                    fast_path = _eligible_fast_path(layer_a_result=receipt)
                    res = (_tool_spawn_verify({"repo": "acme/svc", "tenant": "t-la", "pr_number": pr, "head_sha": SHA,
                                               "fast_path": fast_path})
                           if pr % 2 else spawn_verification_pair("acme/svc", "t-la", pr, head_sha=SHA,
                                                                  fast_path=fast_path))
                    self.assertEqual(_task_count() - before, 2)
                    self.assertEqual(res["blackbox_mode"], "layer_a_and_b")
                    self.assertIsNotNone(res["verify_blackbox_task_id"])
                    self.assertNotIn("layer_a_receipt", res)
                    ev = _spawn_rows()[0]["evidence"]
                    self.assertEqual((ev["pr_number"], ev["blackbox_mode"]), (pr, "layer_a_and_b"))
                    self.assertNotIn("layer_a_receipt", ev)

    def test_local_status_and_metrics_count_malformed_receipts_inconclusive(self):
        from factonio.metrics import compute_metrics
        from factonio.verification import local_branch_verification_status

        with isolated_hermes_home() as home:
            res = _spawn_local(home, verdict="pass")
            self.assertEqual(res["blackbox_mode"], "layer_a_deterministic")
            db = Path(os.environ["HERMES_KANBAN_DB"])
            for i, (flag, value, receipt) in enumerate(_malformed_receipts()):
                with self.subTest(flag=flag, value=value):
                    _supersede_with_receipt(res, receipt)
                    status = local_branch_verification_status(db, repo="acme/svc", branch="feat", head_sha=res["sha"])
                    self.assertEqual((status["verified"], status["consensus"]), (False, "pending"))
                    bb = compute_metrics(db)["verification"]["blackbox"]
                    self.assertEqual((bb["pass"], bb.get("deterministic_layer_a", 0), bb["inconclusive"]), (0, 0, 1))
                    if i % len(STRICT_LAYER_A_FLAGS) == 0:
                        cli = _metrics_json()["verification"]["blackbox"]
                        self.assertEqual((cli["pass"], cli.get("deterministic_layer_a", 0), cli["inconclusive"]),
                                         (0, 0, 1))


class TestQuintScaffoldCommand(unittest.TestCase):
    def test_capability_uses_the_pinned_typescript_backend(self):
        from factonio import formal_verification as fv
        from factonio.harness_profiles import CAPABILITY_SPECS, LOCAL_INSTALL_PATHS, detect_capabilities
        from factonio.vocabulary import QUINT_BACKEND, QUINT_PACKAGE, QUINT_RUN_COMMAND

        self.assertEqual(QUINT_RUN_COMMAND, "npx --yes @informalsystems/quint@0.35.0 run --backend typescript")
        self.assertEqual((fv.QUINT_PACKAGE, fv.QUINT_BACKEND), (QUINT_PACKAGE, QUINT_BACKEND))
        spec = {s.name: s for s in CAPABILITY_SPECS}["quint"]
        self.assertEqual((spec.binary, spec.command, spec.deps), ("quint", QUINT_RUN_COMMAND, ("@informalsystems/quint",)))
        self.assertIn("node_modules/.bin/quint", LOCAL_INSTALL_PATHS)
        self.assertIn("node_modules/@informalsystems/quint/package.json", LOCAL_INSTALL_PATHS)

        def caps(files: set[str], which: Any, local: tuple[str, ...] = (), manifests: Any = None) -> list[dict]:
            return detect_capabilities(files, manifests=manifests or {}, stack_profiles=["generic"], which=which,
                                       local_installs=local)["formal_verifiers"]

        npx_only = caps({"spec.qnt"}, lambda b: "/usr/bin/npx" if b == "npx" else None)
        self.assertEqual([(c["name"], c["configured"], c["installed"], c["command"]) for c in npx_only],
                         [("quint", True, False, QUINT_RUN_COMMAND)])
        local = caps(set(), lambda b: None, ("node_modules/.bin/quint",))
        self.assertEqual([(c["name"], c["configured"], c["installed"]) for c in local], [("quint", False, True)])
        dep = caps(set(), lambda b: None, (), {"package_json": {"devDependencies": {"@informalsystems/quint": "0.35.0"}}})
        self.assertEqual([(c["name"], c["configured"]) for c in dep], [("quint", True)])
        self.assertEqual(caps(set(), lambda b: None), [])


@unittest.skipUnless(HAS_UVX, "uvx is required for the mypy floor")
class TestHyphenatedCheckout(unittest.TestCase):
    def test_mypy_and_static_hooks_pass_from_a_hyphenated_checkout(self):
        from factonio.harness import check_harness, run_harness_hooks

        with isolated_hermes_home() as home:
            repo = _copy_tracked_checkout(PLUGIN_ROOT, home / "work" / "factonio-audit")
            env = {k: v for k, v in os.environ.items() if k != "MYPY_CACHE_DIR"}
            proc = subprocess.run(["uvx", "mypy"], cwd=repo, capture_output=True, text=True, env=env, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Success: no issues found", proc.stdout)
            static = run_harness_hooks(repo, kinds=["static_check"])
            self.assertTrue(static["ok"], static["failed_required"])
            self.assertIn("mypy-core", [r["name"] for r in static["results"] if r["ok"]])
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])


class TestSquashMergeProvenance(unittest.TestCase):
    """`verified_commit` receipts are provenance (a squash merge may orphan them); `sync_commit` must resolve."""

    def _repo(self, home: Path, *, sync: str) -> tuple[Path, str, str]:
        from factonio.harness import bootstrap_verify_harness
        from tests.test_verify_harness import _formal, _git

        repo = _make_repo(home)
        initial = _git(repo, "rev-parse", "HEAD")
        # A pre-squash feature commit that the squash merge leaves unreachable, then garbage-collected.
        _git(repo, "checkout", "-q", "-b", "feature")
        _write(repo, "api/extra.py", "x = 1\n")
        orphan = _commit_all(repo, "pre-squash proof commit")
        _git(repo, "checkout", "-q", "-")
        _git(repo, "branch", "-q", "-D", "feature")
        _git(repo, "reflog", "expire", "--expire=now", "--all")
        _git(repo, "gc", "-q", "--prune=now")
        self.assertNotEqual(subprocess.run(["git", "cat-file", "-e", f"{orphan}^{{commit}}"], cwd=repo,
                                           capture_output=True, check=False).returncode, 0)
        receipt = {"verified_commit": orphan, "verified_at": "2026-11-29T00:00:00Z", "exit_code": 1}
        hook = _formal("model", ["api/**"], initial if sync == "INITIAL" else sync,
                       mutation_proof={"command": "exit 1", **receipt})
        res = bootstrap_verify_harness(str(repo), hooks=[hook], sensitivity_probes=[
            {"name": "probe", "command": "true", "negative_command": "false", **receipt}])
        self.assertTrue(res["written"], res)
        _commit_all(repo, "harness")
        manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["hooks"][0]["mutation_proof"]["verified_commit"], orphan)
        self.assertEqual(manifest["sensitivity_probes"][0]["verified_commit"], orphan)
        return repo, initial, orphan

    def test_orphaned_verified_commit_stays_valid_with_reachable_sync_commit(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _, _ = self._repo(home, sync="INITIAL")
            chk = check_harness(str(repo))
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["formal_invariants"]["unresolved_sync_commits"], [])
            audit = audit_harness(str(repo))
            self.assertEqual((audit["drifted"], audit["severity"]), (False, "clean"), audit)

    def test_unreachable_sync_commit_fails_closed(self):
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo, _, orphan = self._repo(home, sync="d" * 40)
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["formal_invariants"]["unresolved_sync_commits"], [{"name": "model", "sync_commit": "d" * 40}])
            self.assertTrue(any("does not resolve to a commit" in e for e in chk["manifest_errors"]))
            audit = audit_harness(str(repo))
            self.assertEqual((audit["drifted"], audit["drift_classification"]["classification"]), (True, "harness_gap"))
            self.assertEqual(audit["unresolved_sync_commits"], [{"name": "model", "sync_commit": "d" * 40}])
            self.assertNotIn(orphan, json.dumps(audit["unresolved_sync_commits"]))


if __name__ == "__main__":
    unittest.main()
