"""Harness `schema_version: 3`: fail-closed v2 / v3 validation, `setup_steps` / `runtime` / `watched_files` /
`cache_env` / `regenerable_dirs`, owner-approval coverage, setup execution (`check`, Mechanical Verification,
`prove-red`), gate loosening, non-blocking watched-file changes and the idempotent `harness migrate`."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _harnessed_repo, _make_repo, _write, approve_test_repo, harness_cli

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio.harness import approval as ha
from factonio.harness import markdown as hm
from factonio.harness import runtime as hr
from factonio.harness import schema as hs

PY = sys.executable
SHA = "b" * 40
PHASES = {k: ["true"] for k in hs.PHASE_KEYS}


def _v2(**kw: Any) -> dict[str, Any]:
    return {"schema_version": 2, "phases": copy.deepcopy(PHASES), "feature_map": [{"id": "a", "paths": ["x"]}], **kw}


def _v3(**kw: Any) -> dict[str, Any]:
    return {**_v2(), "schema_version": 3, **kw}


def _manifest_path(repo: Path) -> Path:
    return repo / ".factonio" / "harness.json"


def _load(repo: Path) -> dict[str, Any]:
    return json.loads(_manifest_path(repo).read_text(encoding="utf-8"))


def _save(repo: Path, data: dict[str, Any]) -> None:
    _manifest_path(repo).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _py(code: str) -> list[str]:
    return [PY, "-c", code]


class TestSchemaVersions(unittest.TestCase):
    def test_constants(self) -> None:
        self.assertEqual((hs.HARNESS_SCHEMA_VERSION, hs.SUPPORTED_HARNESS_SCHEMA_VERSIONS), (3, (2, 3)))
        self.assertEqual(hs.SUPPORTED_RUNTIME_RUNNERS, ("host",))
        self.assertEqual(hs.V3_ONLY_MANIFEST_KEYS,
                         {"runtime", "setup_steps", "watched_files", "cache_env", "regenerable_dirs"})
        self.assertTrue(hs.V3_ONLY_MANIFEST_KEYS < hs.V3_MANIFEST_KEYS)
        self.assertNotIn("setup_command", hs.V3_MANIFEST_KEYS)

    def test_v2_and_v3_validate_while_v1_and_unknown_versions_fail_closed(self) -> None:
        self.assertEqual(hs.validate_manifest(_v2(setup_command=["make"])), [])
        full = _v3(runtime={"runner": "host"}, setup_steps=[{"cwd": ".", "argv": ["make", "deps"]}],
                   watched_files=["Makefile", "ci/**"], cache_env={"UV_CACHE_DIR": "{cache_dir}/uv"},
                   regenerable_dirs=["build"], setup_timeout=30, pure_core_globs=["core/**"])
        self.assertEqual(hs.validate_manifest(full), [])
        for bad in (1, 4, "3", 3.0, True, None):
            self.assertTrue(hs.validate_manifest({**full, "schema_version": bad}), bad)
            self.assertEqual(hs.version_key_errors({**full, "schema_version": bad}), [])

    def test_v3_only_keys_on_v2_are_rejected(self) -> None:
        values = {"runtime": {"runner": "host"}, "setup_steps": [{"cwd": ".", "argv": ["x"]}],
                  "watched_files": ["a"], "cache_env": {}, "regenerable_dirs": []}
        for key, value in values.items():
            self.assertEqual(hs.validate_manifest(_v2(**{key: value})), [
                f"harness.json `{key}` requires schema_version 3 (run `hermes factonio harness migrate <repo>`)"])

    def test_setup_command_and_unknown_keys_are_rejected_on_v3(self) -> None:
        self.assertEqual(hs.version_key_errors(_v3(setup_command=["x"])), [
            "harness.json `setup_command` is not allowed in schema_version 3; declare `setup_steps`"])
        self.assertEqual(hs.version_key_errors(_v3(targets=[], extra=1)), [
            "harness.json has unknown top-level key(s) ['extra', 'targets'] for schema_version 3"])
        self.assertEqual(hs.version_key_errors(_v2(targets=[])), [])


class TestV3FieldValidation(unittest.TestCase):
    def assert_invalid(self, key: str, value: Any, needle: str) -> None:
        errors = hs.validate_manifest(_v3(**{key: value}))
        self.assertEqual(len(errors), 1, (key, value, errors))
        self.assertIn(needle, errors[0])

    def test_runtime_host_only(self) -> None:
        self.assertEqual(hs.validate_runtime({"runner": "host"}), {"runner": "host"})
        for bad in (None, {}, {"runner": "docker"}, {"runner": "host", "image": "x"}, {"runner": None}, "host",
                    {"runner": ["host"]}, {"runner": "HOST"}):
            self.assert_invalid("runtime", bad, "runtime must be {\"runner\": 'host'} with no other keys")

    def test_setup_steps(self) -> None:
        steps = [{"cwd": ".", "argv": ["  Npm", "ci "]}, {"cwd": "web/app", "argv": ["make", "x y"]}]
        self.assertEqual(hs.validate_setup_steps(steps), steps)
        self.assertIsNot(hs.validate_setup_steps(steps)[0], steps[0])
        for bad in (None, [], "make deps", [["make"]], [{"argv": ["x"]}], [{"cwd": ".", "argv": "make deps"}],
                    [{"cwd": ".", "argv": ["x"], "shell": True}], [{"cwd": ".", "argv": ["x"]}] * 33):
            self.assertRaises(ValueError, hs.validate_setup_steps, bad)
        for cwd in ("", "/abs", "../up", "a/../b", "a/", "./a", ".git", ".git/hooks", ".factonio", ".factonio/x",
                    "a*", "a\\b", None, 1, "a\nb"):
            with self.assertRaisesRegex(ValueError, r"setup_steps\[0\]\.cwd must be '\.' or a normalized"):
                hs.validate_setup_steps([{"cwd": cwd, "argv": ["x"]}])
        for argv in ([], [""], ["  "], ["a", 1], ["a\x00"], ["\ud800"], [None]):
            with self.assertRaisesRegex(ValueError, r"setup_steps\[0\]\.argv"):
                hs.validate_setup_steps([{"cwd": ".", "argv": argv}])
        self.assert_invalid("setup_steps", None, "setup_steps must be a non-empty list")

    def test_watched_files(self) -> None:
        self.assertEqual(hs.validate_watched_files([" Makefile", "ci/**", "docs/"]), ["Makefile", "ci/**", "docs/"])
        for bad in ([], None, ["../x"], ["/abs"], ["a\\b"], [""], [1], "Makefile"):
            self.assertRaises(ValueError, hs.validate_watched_files, bad)
        for bad in ([".factonio/harness.json"], [".git/config"]):
            self.assert_invalid("watched_files", bad, "must not name .git or .factonio")
        self.assertRaisesRegex(ValueError, "at most 256", hs.validate_watched_files, [f"f{i}" for i in range(257)])

    def test_cache_env_and_regenerable_dirs_use_the_foundation_validators(self) -> None:
        self.assert_invalid("cache_env", {"PATH": "{cache_dir}"}, "blocked environment variable")
        self.assert_invalid("cache_env", {"UV_CACHE_DIR": "/tmp/x"}, "cache_env.UV_CACHE_DIR value must be")
        self.assert_invalid("cache_env", None, "cache_env must be a mapping")
        self.assert_invalid("regenerable_dirs", [".git"], "must not name .git or .factonio")
        self.assert_invalid("regenerable_dirs", None, "regenerable_dirs must be a list")


class TestPureHelpers(unittest.TestCase):
    def test_normalize_setup_steps(self) -> None:
        self.assertEqual(hs.normalize_setup_steps({}), [])
        self.assertEqual(hs.normalize_setup_steps({"setup_command": ["uv", "sync"]}),
                         [{"cwd": ".", "argv": ["uv", "sync"]}])
        steps = [{"cwd": "a", "argv": ["b"]}]
        self.assertEqual(hs.normalize_setup_steps({"setup_steps": steps, "setup_command": ["ignored"]}), steps)
        self.assertRaises(ValueError, hs.normalize_setup_steps, {"setup_command": "uv sync"})
        self.assertRaises(ValueError, hs.normalize_setup_steps, {"setup_steps": None})

    def test_migrate_manifest_v2_to_v3(self) -> None:
        hooks = [{"name": "h", "kind": "static_check", "command": "x", "optional": False}]
        probes = [{"name": "p", "command": "a", "negative_command": "b", "exit_code": 1}]
        v2 = _v2(hooks=hooks, sensitivity_probes=probes, setup_command=["uv", "sync"], setup_timeout=9, repo="r")
        out = hs.migrate_manifest_v2_to_v3(v2)
        self.assertEqual(list(out), ["schema_version", "phases", "feature_map", "hooks", "sensitivity_probes",
                                     "setup_steps", "setup_timeout", "repo"])
        self.assertEqual(out["schema_version"], 3)
        self.assertEqual(out["setup_steps"], [{"cwd": ".", "argv": ["uv", "sync"]}])
        self.assertEqual((out["hooks"], out["sensitivity_probes"]), (hooks, probes))
        self.assertEqual(hs.validate_manifest(out), [])
        out["hooks"][0]["command"] = "edited"
        out["setup_steps"][0]["argv"].append("x")
        self.assertEqual((v2["hooks"][0]["command"], v2["setup_command"]), ("x", ["uv", "sync"]))
        self.assertEqual(hs.migrate_manifest_v2_to_v3(_v2()), _v3())
        self.assertEqual(hs.migrate_manifest_v2_to_v3(_v3(watched_files=["a"])), _v3(watched_files=["a"]))
        with self.assertRaisesRegex(ValueError, "cannot migrate an invalid harness.json: harness.json schema_version"):
            hs.migrate_manifest_v2_to_v3({**_v2(), "schema_version": 1})
        with self.assertRaisesRegex(ValueError, r"does not allow top-level key\(s\) \['targets'\]"):
            hs.migrate_manifest_v2_to_v3(_v2(targets=[]))

    def test_watched_file_matches(self) -> None:
        paths = ["Makefile", "ci/a.yml", "ci/b/c.yml", "src/x.py"]
        self.assertEqual(hs.watched_file_matches(["ci/**", "Makefile", "ci/**", 3, " ", ["x"]], paths),
                         ["Makefile", "ci/a.yml", "ci/b/c.yml"])
        self.assertEqual(hs.watched_file_matches([], paths), [])
        self.assertEqual(hs.watched_file_matches(["nope"], paths), [])

    def test_watched_file_warnings(self) -> None:
        warnings: list[str] = []
        self.assertEqual(hs.watched_file_warnings({"watched_file_changes": []}, warnings), [])
        self.assertEqual(warnings, [])
        many = [f"f{i}" for i in range(22)]
        self.assertEqual(hs.watched_file_warnings({"watched_file_changes": many}, warnings), many)
        self.assertTrue(warnings[0].startswith("watched_files changed vs the base (review for indirect gate "
                                               "loosening; non-blocking): f0, f1,"))
        self.assertTrue(warnings[0].endswith("f19 (+2 more)"), warnings[0])

    def test_verify_md_schema_line(self) -> None:
        self.assertIn("- Schema: `.factonio/harness.json` (schema_version 3)\n", hm.render_verify_md({}))
        self.assertIn("(schema_version 2)\n", hm.render_verify_md({"schema_version": 2}))
        text = ("# Hand\n\nprose (schema_version 2) stays\n- Schema: `.factonio/harness.json` (schema_version 2)\n"
                "- Schema: `.factonio/harness.json` (schema_version 2)\r\nmore\n")
        out = hm.update_verify_md_schema_line(text, 3)
        self.assertEqual(out, text.replace("json` (schema_version 2)\n-", "json` (schema_version 3)\n-", 1))
        self.assertEqual(hm.update_verify_md_schema_line("no header\n", 3), "no header\n")


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                          .encode("ascii")).hexdigest()


class TestApprovalCoverage(unittest.TestCase):
    def test_v2_digest_is_the_six_source_digest_byte_for_byte(self) -> None:
        v2 = _v2(setup_command=["uv", "sync"], hooks=[{"name": "h", "kind": "static_check", "command": " x "}])
        digest, commands = ha.compute_harness_command_digest(v2)
        self.assertEqual(sorted(commands), sorted(ha.COMMAND_SOURCES))
        expected = {"schema_version": 1, "setup_command": ["uv", "sync"], "doctor": ["true"], "hooks": ["x"],
                    "mutation_proofs": [], "sensitivity_probes": [], "read_only_probe_commands": []}
        self.assertEqual(digest, _digest(expected))

    def test_v3_covers_setup_steps_cache_env_and_runtime(self) -> None:
        v3 = _v3(setup_steps=[{"cwd": ".", "argv": ["make"]}], cache_env={"UV_CACHE_DIR": "{cache_dir}/uv"},
                 runtime={"runner": "host"})
        digest, commands = ha.compute_harness_command_digest(v3)
        self.assertEqual({k: commands[k] for k in ha.V3_COMMAND_SOURCES},
                         {"setup_steps": v3["setup_steps"], "cache_env": v3["cache_env"], "runtime": v3["runtime"]})
        for edit in ({"setup_steps": [{"cwd": ".", "argv": ["make", "all"]}]}, {"cache_env": {}},
                     {"runtime": None}, {"setup_steps": [{"cwd": "web", "argv": ["make"]}]}):
            self.assertNotEqual(ha.compute_harness_command_digest({**v3, **edit})[0], digest, edit)
        bare = ha.extract_harness_commands(_v3())
        self.assertEqual({k: bare[k] for k in ha.V3_COMMAND_SOURCES}, dict.fromkeys(ha.V3_COMMAND_SOURCES))
        self.assertTrue(ha.declares_v3_execution({**_v2(), "cache_env": {}}))
        self.assertFalse(ha.declares_v3_execution(_v2()) or ha.declares_v3_execution(None))
        self.assertFalse(ha.declares_v3_execution({"schema_version": True}))

    def test_required_commands_must_be_in_the_approved_set(self) -> None:
        step = {"cwd": ".", "argv": ["make"]}
        v3 = _v3(setup_steps=[step], cache_env={"A_DIR": "{cache_dir}"}, runtime={"runner": "host"})
        digest, commands = ha.compute_harness_command_digest(v3)
        keys = ha.approved_command_keys(commands)
        for entry in (step, {"cache_env": {"A_DIR": "{cache_dir}"}}, {"runtime": {"runner": "host"}}):
            self.assertIn(ha.command_key(entry), keys)
        self.assertEqual(ha.v3_required_entries(None, None, None), [])
        self.assertEqual(ha.required_commands(setup_steps=[step], cache_env={}, runtime=None),
                         [step, {"cache_env": {}}])
        self.assertIsNone(ha.required_commands(setup_steps=None))
        record = {"digest": digest, "commands": commands}
        self.assertEqual(ha.evaluate_approval_match(digest, record, required_commands=[step]), (True, None))
        other = {"cwd": ".", "argv": ["make", "evil"]}
        self.assertFalse(ha.evaluate_approval_match(digest, record, required_commands=[other])[0])
        self.assertFalse(ha.evaluate_approval_match(digest, record, required_commands=[{"cache_env": {}}])[0])


class TestRuntimeHelpers(unittest.TestCase):
    def test_resolve_cache_env_stays_inside_the_cache_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.realpath(tmp)
            out = hr.resolve_cache_env({"A_DIR": "{cache_dir}", "B_DIR": "{cache_dir}/b/c"}, tmp)
            self.assertEqual(out, {"A_DIR": real, "B_DIR": os.path.join(real, "b", "c")})
            self.assertTrue(os.path.isdir(out["B_DIR"]))
            os.symlink(tempfile.gettempdir(), os.path.join(tmp, "escape"))
            with self.assertRaisesRegex(ValueError, "cache_env E_DIR resolves outside the throwaway cache"):
                hr.resolve_cache_env({"E_DIR": "{cache_dir}/escape/x"}, tmp)
            self.assertRaises(ValueError, hr.resolve_cache_env, {"PATH": "{cache_dir}"}, tmp)
            self.assertEqual(hr.resolve_cache_env({}, tmp), {})

    def test_effective_stack_metadata_is_v3_only_and_manifest_wins(self) -> None:
        self.assertEqual(hr.effective_stack_metadata(_v2(stack=["python"])), {"cache_env": {}, "regenerable_dirs": []})
        self.assertEqual(hr.effective_stack_metadata(None), {"cache_env": {}, "regenerable_dirs": []})
        eff = hr.effective_stack_metadata(_v3(stack=["python"], cache_env={"UV_CACHE_DIR": "{cache_dir}/mine"},
                                              regenerable_dirs=["out"]))
        self.assertEqual(eff["cache_env"]["UV_CACHE_DIR"], "{cache_dir}/mine")
        self.assertEqual(eff["cache_env"]["PIP_CACHE_DIR"], "{cache_dir}/pip")
        self.assertIn("out", eff["regenerable_dirs"])
        self.assertIn("htmlcov", eff["regenerable_dirs"])
        self.assertRaises(ValueError, hr.effective_stack_metadata, _v3(cache_env={"PATH": "{cache_dir}"}))

    def test_execution_approval_kwargs(self) -> None:
        steps = [{"cwd": ".", "argv": ["x"]}]
        self.assertEqual(hr.execution_approval_kwargs(_v2(), steps), {"setup_command": ["x"]})
        self.assertEqual(hr.execution_approval_kwargs(_v2(), []), {})
        self.assertEqual(hr.execution_approval_kwargs(_v3(runtime={"runner": "host"}), []),
                         {"setup_steps": None, "cache_env": None, "runtime": {"runner": "host"}})

    def test_run_setup_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            os.symlink(root / "sub", root / "link")
            write = "import os, pathlib; pathlib.Path('out.txt').write_text(os.environ['MY_CACHE'] + '|' + os.getcwd())"
            res = hr.run_setup_steps(root, [{"cwd": "sub", "argv": _py(write)}], 30,
                                     cache_env={"MY_CACHE": "{cache_dir}/c"})
            self.assertEqual((res["ok"], res["status"], res["exit_code"], res["label"]), (True, "pass", 0, None))
            cache, cwd = (root / "sub" / "out.txt").read_text().split("|")
            self.assertEqual(os.path.realpath(cwd), os.path.realpath(root / "sub"))
            self.assertTrue(cache.endswith(os.sep + "c") and not os.path.exists(cache), cache)
            fail = hr.run_setup_steps(root, [{"cwd": ".", "argv": _py("import sys; sys.exit(3)")},
                                             {"cwd": ".", "argv": _py("open('never', 'w')")}], 30)
            self.assertEqual((fail["ok"], fail["exit_code"], fail["label"], fail["error"]),
                             (False, 3, "setup_steps[0]", None))
            self.assertFalse((root / "never").exists())
            legacy = hr.run_setup_steps(root, [{"cwd": ".", "argv": _py("import sys; sys.exit(2)")}], 30, legacy=True)
            self.assertEqual(legacy["label"], "setup_command")
            for cwd in ("link", "missing"):
                bad = hr.run_setup_steps(root, [{"cwd": ".", "argv": _py("pass")},
                                                {"cwd": cwd, "argv": _py("open('ran', 'w')")}], 30)
                self.assertEqual((bad["ok"], bad["exit_code"], bad["label"]), (False, None, "setup_steps[1]"))
                self.assertIn("setup_steps[1].cwd is not a real directory", bad["error"])
            self.assertFalse((root / "sub" / "ran").exists())
            spent = hr.run_setup_steps(root, [{"cwd": ".", "argv": _py("import time; time.sleep(0.3)")},
                                              {"cwd": ".", "argv": _py("open('late', 'w')")}], 0.2)
            self.assertEqual((spent["ok"], spent["timed_out"]), (False, True))
            self.assertFalse((root / "late").exists())

    def test_changed_files_drops_untracked_regenerable_noise_only(self) -> None:
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "build/tracked.txt", "a\n")
            base = _commit_all(repo, "tracked build file")
            _write(repo, "build/tracked.txt", "b\n")
            _write(repo, "build/new.txt", "x\n")
            _write(repo, "pkg/build/deep.txt", "x\n")
            _write(repo, "src/new.py", "x\n")
            changed = hr.changed_files(repo, base, regenerable_dirs=["build"])
            self.assertEqual(changed, ["build/tracked.txt", "src/new.py"])
            self.assertIn("build/new.txt", hr.changed_files(repo, base))

    def test_readonly_summary_accepts_v3_and_flags_invalid_v3_fields(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = _load(repo)
            _save(repo, {**data, "runtime": {"runner": "host"}, "watched_files": ["Makefile"]})
            self.assertFalse(hr.summarize_harness_readonly(repo)["has_manifest_error"])
            for bad in ({"runtime": {"runner": "docker"}}, {"setup_command": ["x"]}, {"schema_version": 2,
                                                                                     "watched_files": ["a"]}):
                _save(repo, {**data, **bad})
                self.assertTrue(hr.summarize_harness_readonly(repo)["has_manifest_error"], bad)


class TestGateLoosening(unittest.TestCase):
    def _repo(self, home: Path, **fields: Any) -> tuple[Path, str]:
        repo = _harnessed_repo(home)
        _save(repo, {**_load(repo), **fields})
        return repo, _commit_all(repo, "base harness")

    def test_v2_setup_command_to_v3_setup_steps_is_no_loosening(self) -> None:
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, base = self._repo(home, schema_version=2, setup_command=["make", "deps"])
            _save(repo, hs.migrate_manifest_v2_to_v3(_load(repo)))
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual((gate["loosened"], gate["changed_setup_command"], gate["findings"]), (False, [], []))
            edited = _load(repo)
            edited["setup_steps"] = [{"cwd": ".", "argv": ["make", "other"]}]
            _save(repo, edited)
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual(gate["changed_setup_command"], ["setup_steps"])
            self.assertIn("Gate loosening: harness.json edits the committed `setup_steps`", gate["findings"][0])
            _save(repo, {k: v for k, v in edited.items() if k != "setup_steps"})
            self.assertIn("removes the committed `setup_command`",
                          detect_harness_gate_loosening(repo, base)["findings"][0])

    def test_removed_watched_files_pattern_is_loosening_and_changes_are_non_blocking(self) -> None:
        from factonio.harness import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo, base = self._repo(home, watched_files=["Makefile", "ci/**"])
            _write(repo, "Makefile", "all:\n")
            _write(repo, "ci/x.yml", "x\n")
            _write(repo, "src/y.py", "x\n")
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual((gate["loosened"], gate["watched_file_changes"]), (False, ["Makefile", "ci/x.yml"]))
            _save(repo, {**_load(repo), "watched_files": ["Makefile"]})
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual((gate["loosened"], gate["loosened_watched_files"]), (True, ["ci/**"]))
            self.assertEqual(gate["watched_file_changes"], ["Makefile", "ci/x.yml"])
            self.assertIn("removes committed `watched_files` pattern(s) `ci/**`", gate["findings"][0])

    def test_merge_gate_unions_watched_file_changes(self) -> None:
        from factonio.harness.loosening import merge_gate

        first = {**hs.unchecked_gate(None), "checked": True, "watched_file_changes": ["b", "a"]}
        later = {**hs.unchecked_gate(None), "checked": True, "watched_file_changes": ["c", "a"]}
        self.assertEqual(merge_gate(first, later)["watched_file_changes"], ["a", "b", "c"])


class TestCheckAndAudit(unittest.TestCase):
    def _v3_repo(self, home: Path, steps: list[dict[str, Any]], **fields: Any) -> Path:
        repo = _harnessed_repo(home)
        data = _load(repo)
        data["hooks"] = [{"name": "arch", "kind": "architecture", "optional": False,
                          "command": f"{PY} -c \"import pathlib, sys; sys.exit(0 if pathlib.Path('dep').exists() else 9)\""}]
        _save(repo, {**data, "setup_steps": steps, **fields})
        _commit_all(repo, "v3 harness")
        approve_test_repo(repo)
        return repo

    def test_check_runs_approved_setup_steps_before_hooks(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = self._v3_repo(home, [{"cwd": ".", "argv": _py("open('dep', 'w')")}], watched_files=["dep"])
            res = check_harness(str(repo), run_hooks=True)
            self.assertTrue(res["ok"], res["errors"])
            self.assertEqual((res["setup"]["status"], res["schema_version"]), ("pass", 3))
            self.assertEqual(res["watched_file_changes"], ["dep"])
            self.assertTrue(any(w.startswith("watched_files changed vs the base") for w in res["warnings"]))
            os.unlink(repo / "dep")
            skipped = check_harness(str(repo), run_hooks=True, run_setup=False)
            self.assertEqual((skipped["ok"], skipped["setup"]["status"]), (False, "skipped"))
            self.assertIn("Required hook 'arch' failed", skipped["errors"])
            self.assertEqual(check_harness(str(repo))["setup"]["status"], "skipped")
            self.assertFalse((repo / "dep").exists())

    def test_failed_or_unapproved_setup_runs_nothing_else(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            marker = home / "hook-ran"
            repo = self._v3_repo(home, [{"cwd": ".", "argv": _py("import sys; sys.exit(5)")}])
            data = _load(repo)
            data["hooks"][0]["command"] = f"touch {marker}"
            _save(repo, data)
            _commit_all(repo, "marker hook")
            approve_test_repo(repo)
            res = check_harness(str(repo), run_hooks=True)
            self.assertEqual((res["ok"], res["setup"]["status"], res["hook_results"]), (False, "fail", None))
            self.assertIn("Setup failed (setup_steps[0]: exited with code 5); Doctor, hooks and read-only probes "
                          "were skipped", res["errors"])
            self.assertFalse(marker.exists())
            data["setup_steps"] = [{"cwd": ".", "argv": _py("pass")}]
            _save(repo, data)
            _commit_all(repo, "edited setup")
            res = check_harness(str(repo), run_hooks=True)
            self.assertFalse(res["ok"])
            self.assertTrue(any("not approved by the owner" in e for e in res["errors"]), res["errors"])
            self.assertEqual(res["setup"]["status"], "skipped")
            self.assertFalse(marker.exists())

    def test_hooks_run_with_the_resolved_cache_env(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = hs.migrate_manifest_v2_to_v3({**_load(repo), "schema_version": 2})
            out = home / "env.txt"
            data["hooks"] = [{"name": "env", "kind": "static_check", "optional": False,
                              "command": f"{PY} -c \"import os; open({str(out)!r}, 'w').write(os.environ['MY_CACHE_DIR'])\""}]
            _save(repo, {**data, "cache_env": {"MY_CACHE_DIR": "{cache_dir}/mine"}})
            _commit_all(repo, "cache env hook")
            approve_test_repo(repo)
            self.assertTrue(check_harness(str(repo), run_hooks=True)["ok"])
            self.assertTrue(out.read_text().endswith(os.sep + "mine"))

    def test_audit_reports_watched_changes_and_ignores_untracked_regenerable_noise(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _save(repo, {**_load(repo), "watched_files": ["Makefile"], "regenerable_dirs": ["gen"]})
            base = _commit_all(repo, "v3")
            _write(repo, "Makefile", "x\n")
            _write(repo, "gen/out.txt", "x\n")
            res = audit_harness(str(repo), base_ref=base, record_trail=False)
            self.assertEqual(res["watched_file_changes"], ["Makefile"])
            self.assertIn("Makefile", res["changed_files"])
            self.assertNotIn("gen/out.txt", res["changed_files"])
            self.assertFalse(res["gate_loosening"]["loosened"])


class TestMigrateHarness(unittest.TestCase):
    def _v2_repo(self, home: Path) -> Path:
        repo = _harnessed_repo(home)
        data = _load(repo)
        _save(repo, {**data, "schema_version": 2, "setup_command": ["make", "deps"], "setup_timeout": 30})
        md = repo / ".factonio" / "verify.md"
        text = md.read_text(encoding="utf-8").replace("schema_version 3)", "schema_version 2)")
        md.write_text(text + "\nHand-written note (schema_version 2) stays.\r\n", encoding="utf-8")
        _commit_all(repo, "v2 harness")
        approve_test_repo(repo)
        return repo

    def test_dry_run_write_idempotence_and_trail(self) -> None:
        from factonio import trail
        from factonio.harness import check_harness, detect_harness_gate_loosening, migrate_harness

        with isolated_hermes_home() as home:
            repo = self._v2_repo(home)
            base = _git(repo, "rev-parse", "HEAD")
            before_json, md = _manifest_path(repo).read_bytes(), repo / ".factonio" / "verify.md"
            before_md = md.read_bytes()
            dry = migrate_harness(str(repo), dry_run=True)
            self.assertEqual((dry["written"], dry["already_v3"], dry["verify_md_updated"]), (False, False, True))
            self.assertEqual(dry["manifest"]["setup_steps"], [{"cwd": ".", "argv": ["make", "deps"]}])
            self.assertEqual((_manifest_path(repo).read_bytes(), md.read_bytes()), (before_json, before_md))
            res = migrate_harness(str(repo), workstream="ws-mig", card_id="t_1")
            self.assertTrue(res["written"] and res["converted_setup_command"])
            self.assertIn("hermes factonio harness approve", res["approval_reminder"])
            migrated = _load(repo)
            self.assertEqual((migrated["schema_version"], "setup_command" in migrated), (3, False))
            self.assertEqual(md.read_bytes(), before_md.replace(b"json` (schema_version 2)", b"json` (schema_version 3)"))
            self.assertIn(b"Hand-written note (schema_version 2) stays.\r\n", md.read_bytes())
            self.assertFalse(detect_harness_gate_loosening(repo, base)["loosened"])
            rows = [r for r in trail.query_decisions(limit=50) if r["decision"] == "harness_migrate"]
            self.assertEqual((len(rows), rows[0]["workstream"], rows[0]["card_id"]), (1, "ws-mig", "t_1"))
            after = (_manifest_path(repo).read_bytes(), md.read_bytes())
            again = migrate_harness(str(repo))
            self.assertEqual((again["already_v3"], again["written"]), (True, False))
            self.assertEqual((_manifest_path(repo).read_bytes(), md.read_bytes()), after)
            blocked = check_harness(str(repo), run_hooks=True)
            self.assertTrue(any("not approved by the owner" in e for e in blocked["errors"]), blocked["errors"])
            approve_test_repo(repo)  # re-approved: the migrated `make deps` step now runs (and fails: no Makefile)
            self.assertEqual(check_harness(str(repo), run_hooks=True)["setup"]["status"], "fail")

    def test_invalid_or_symlinked_harness_is_refused(self) -> None:
        from factonio.harness import migrate_harness

        with isolated_hermes_home() as home:
            repo = self._v2_repo(home)
            _save(repo, {**_load(repo), "watched_files": ["a"]})
            with self.assertRaisesRegex(ValueError, "cannot migrate an invalid harness.json"):
                migrate_harness(str(repo))
            real = home / "elsewhere.json"
            real.write_bytes(_manifest_path(repo).read_bytes())
            _manifest_path(repo).unlink()
            os.symlink(real, _manifest_path(repo))
            with self.assertRaisesRegex(ValueError, "Refusing to migrate harness: harness.json must be a regular"):
                migrate_harness(str(repo))
            _manifest_path(repo).unlink()
            with self.assertRaisesRegex(ValueError, "No readable .factonio/harness.json object to migrate"):
                migrate_harness(str(repo))

    def test_cli_and_tool(self) -> None:
        from factonio.agent_tools import register_tools
        from tests._harness_fixtures import _FakeCtx

        with isolated_hermes_home() as home:
            repo = self._v2_repo(home)
            code, out, _ = harness_cli()("harness", "migrate", str(repo), "--dry-run", "--json")
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual((payload["action"], payload["written"], payload["manifest"]["schema_version"]),
                             ("migrate", False, 3))
            ctx = _FakeCtx()
            register_tools(ctx)
            handler = ctx.tools["factonio_bootstrap_verify"]["handler"]
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                refused = json.loads(handler({"action": "migrate", "repo": str(repo)}))
                preview = json.loads(handler({"action": "migrate", "repo": str(repo), "dry_run": True}))
            self.assertFalse(refused["ok"])
            self.assertIn("refused in the factonio worker profile", refused["error"])
            self.assertEqual((preview["action"], preview["written"]), ("migrate", False))
            self.assertEqual(_load(repo)["schema_version"], 2)
            self.assertFalse(json.loads(handler({"action": "migrate", "repo": str(repo), "dry_run": "yes"}))["ok"])
            code, out, _ = harness_cli()("harness", "migrate", str(repo))
            self.assertEqual(code, 0)
            self.assertIn("MIGRATED:", out)
            self.assertEqual(_load(repo)["schema_version"], 3)


class TestProveRedSetup(unittest.TestCase):
    def test_setup_runs_at_the_base_only_when_approved_and_never_counts_as_red(self) -> None:
        from factonio.harness import prove_red_before_green

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _write(repo, "flag.txt", "old\n")
            base = _commit_all(repo, "base")
            _write(repo, "flag.txt", "new\n")
            data = _load(repo)
            _save(repo, {**data, "setup_steps": [{"cwd": ".", "argv": _py("open('dep', 'w')")}]})
            _commit_all(repo, "feature")
            check = _py("import pathlib, sys; sys.exit(0 if pathlib.Path('flag.txt').read_text() == 'new\\n' else 1)")
            unapproved = prove_red_before_green(str(repo), base_ref=base, command=check)
            self.assertFalse(unapproved["ok"])
            self.assertIsNone(unapproved["head_result"])
            self.assertIn("not approved by the owner", unapproved["errors"][0])
            approve_test_repo(repo)
            res = prove_red_before_green(str(repo), base_ref=base, command=check)
            self.assertTrue(res["red_proven"], res["errors"])
            self.assertEqual(res["setup"]["status"], "pass")
            _save(repo, {**data, "setup_steps": [{"cwd": ".", "argv": _py("import sys; sys.exit(4)")}]})
            approve_test_repo(repo)
            bad = prove_red_before_green(str(repo), base_ref=base, command=check)
            self.assertEqual((bad["red_proven"], bad["base_result"], bad["setup"]["status"]), (False, None, "fail"))
            self.assertIn("setup failed at the base (setup_steps[0]: exited with code 4): a setup failure is no red "
                          "proof", bad["errors"])
            _save(repo, {**data, "setup_steps": "make"})
            self.assertRaisesRegex(ValueError, "prove-red refuses a harness with invalid setup fields",
                                   prove_red_before_green, str(repo), base_ref=base, command=check)


class TestMechanicalVerifyWatchedFiles(unittest.TestCase):
    def test_v3_setup_steps_run_and_watched_changes_reach_the_receipt_and_code_check_stamp(self) -> None:
        from factonio.harness import run_mechanical_verify_local
        from factonio.orchestrator.mechanical_verify import mechanical_verify_sections, mv_receipt

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = _load(repo)
            data["hooks"] = [{"name": "arch", "kind": "architecture", "optional": False,
                              "command": f"{PY} -c \"import pathlib, sys; sys.exit(0 if pathlib.Path('web/dep').exists() else 9)\""}]
            _write(repo, "web/.keep", "")
            _save(repo, {**data, "setup_steps": [{"cwd": "web", "argv": _py("open('dep', 'w')")}],
                         "watched_files": ["Makefile"], "runtime": {"runner": "host"}})
            _commit_all(repo, "v3 base")
            approve_test_repo(repo)
            base = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "-q", "-b", "feat")
            _write(repo, "Makefile", "all:\n")
            head = _commit_all(repo, "touch watched")
            _git(repo, "checkout", "-q", "main" if _git(repo, "branch", "--list", "main") else "master")
            res = run_mechanical_verify_local(str(repo), head_sha=head, base_ref=base)
            self.assertEqual(res["mechanical_checks"]["status"], "pass", res["public_errors"])
            self.assertEqual((res["setup"]["status"], res["watched_file_changes"]), ("pass", ["Makefile"]))
            t = {"target_mode": "local", "full_repo": "acme/svc", "head_sha": head, "pr": None, "branch": "feat",
                 "base_branch": "main", "local": True, "unit": None}
            receipt = mv_receipt(t, {"status": "skipped", "ok": True, "reasons": []},
                                 {**res, "watched_file_changes": ["Makefile", "a`b\nc", "Makefile", 3]})
            self.assertEqual(receipt["watched_file_changes"], ["Makefile", "abc"])
            gate = {"status": "pass", "decision_id": "d_1", "receipt": receipt}
            diff, blackbox = mechanical_verify_sections(gate)
            line = ("- Watched files changed vs the base (non-blocking; review them for indirect gate loosening): "
                    "`Makefile`, `abc`\n")
            self.assertIn(line, diff)
            self.assertNotIn("Watched files", blackbox)
            receipt["watched_file_changes"] = []
            self.assertNotIn("Watched files", mechanical_verify_sections(gate)[0])


if __name__ == "__main__":
    unittest.main()
