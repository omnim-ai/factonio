"""The `harness/` package: facade parity, call-time seam resolution and alternate package roots."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

SUBMODULES = ("schema", "markdown", "runtime", "detect", "cqs", "loosening", "check", "layer_a", "phase_3a", "prove",
              "audit")

PUBLIC = (
    "CODE_HEALTH_META_KEYS", "DEFAULT_HOOK_TIMEOUT", "EXTRA_SECTIONS", "FORMAL_SPEC_META_KEYS",
    "FORMAL_SPEC_OPTIONAL_META_KEYS", "HARNESS_DIR_NAME", "HARNESS_JSON_NAME", "HARNESS_SCHEMA_VERSION", "HOOK_KINDS",
    "HOOK_META_KEYS", "LAYER_A_MAX_ENTRIES", "MAX_DEPTH", "MAX_FILE_BYTES", "MAX_OUTPUT_CHARS", "MAX_SCAN_FILES",
    "MUTATION_META_KEYS", "MUTATION_PROOF_KEYS", "PHASE_KEYS", "REQUIRED_SECTIONS", "SCAN_EXTS",
    "SCHEMA_MIGRATION_HINT", "SENSITIVITY_PROBE_KEYS", "SKIP_DIRS", "SOURCE_EXTS", "VERIFY_MD_NAME",
    "VISUAL_META_KEYS", "audit_harness", "bootstrap_verify_harness", "check_formal_specs_at_commit", "check_harness",
    "classify_harness_drift", "detect_harness_gate_loosening", "detect_repo_profile", "discover_harness",
    "effective_hooks_and_phases", "glob_matches", "prove_probe_sensitivity", "prove_red_before_green",
    "render_verify_md", "resolve_holdout_scope", "run_blackbox_layer_a", "run_cqs_checks", "run_harness_hooks", "run_phase_3a_local", "show_harness",
    "split_sections", "summarize_harness_readonly", "validate_hooks", "validate_sensitivity_probes",
    "verify_formal_trace", "DEFAULT_SETUP_TIMEOUT", "MAX_SETUP_TIMEOUT", "normalize_setup_receipt",
    "validate_setup_command", "validate_setup_timeout",
)
# Legacy private name on the facade -> (submodule, public name it aliases).
LEGACY_PRIVATE = {
    "_ARCHITECTURE_TEMPLATE": ("prove", "ARCHITECTURE_TEMPLATE"), "_GATE_LIST_KEYS": ("schema", "GATE_LIST_KEYS"),
    "_HOOK_LINE_RE": ("markdown", "HOOK_LINE_RE"),
    "_MAX_LIVE_SCAN": ("schema", "MAX_LIVE_SCAN"), "_TEST_DIRS": ("schema", "TEST_DIRS"),
    "_any_match": ("schema", "any_match"), "_changed_files": ("runtime", "changed_files"),
    "_committed_blob_mismatches": ("loosening", "committed_blob_mismatches"),
    "_concrete_prefix_match": ("schema", "concrete_prefix_match"),
    "_could_prefix_match": ("schema", "could_prefix_match"), "_cqs_repo_files": ("cqs", "cqs_repo_files"),
    "_feature_map_errors": ("schema", "feature_map_errors"),
    "_frozen_baseline_changes": ("loosening", "frozen_baseline_changes"),
    "_git_blob_oid": ("loosening", "git_blob_oid"), "_git_ro": ("runtime", "git_ro_default"),
    "_is_ci_verification_command": ("detect", "is_ci_verification_command"),
    "_list_repo_files": ("runtime", "list_repo_files"), "_live_symlinks": ("loosening", "live_symlinks"),
    "_live_walk_exposes": ("loosening", "live_walk_exposes"), "_merge_gate": ("loosening", "merge_gate"),
    "_mutation_loosening": ("loosening", "mutation_loosening"), "_parse_md_hooks": ("markdown", "parse_md_hooks"),
    "_phases_for": ("detect", "phases_for"), "_remove_temp_dir": ("layer_a", "remove_temp_dir"),
    "_run_command": ("runtime", "run_command_default"), "_run_doctor": ("runtime", "run_doctor_default"),
    "_snapshot_cqs_state": ("cqs", "snapshot_cqs_state"), "_snapshot_tree": ("runtime", "snapshot_tree"),
    "_toolchain_prober": ("prove", "toolchain_prober"), "_unchecked_gate": ("schema", "unchecked_gate"),
    "_visual_hook_loosening": ("loosening", "visual_hook_loosening"), "_walk_files": ("runtime", "walk_files"),
}
# Seams the submodules must read from the facade at call time (never through a direct import or global).
SEAMS = ("_git_ro", "_run_command", "_run_doctor", "_toolchain_prober", "_phases_for", "_ARCHITECTURE_TEMPLATE",
         "_MAX_LIVE_SCAN", "run_git", "shutil", "subprocess")
SEAM_TARGETS = {LEGACY_PRIVATE[s][1] for s in SEAMS if s in LEGACY_PRIVATE}


def _completed(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], 0, stdout, "")


class TestFacadeParity(unittest.TestCase):
    def test_public_names_and_all(self):
        from factonio import harness

        self.assertEqual(sorted(harness.__all__), sorted(PUBLIC))
        for name in PUBLIC:
            self.assertTrue(hasattr(harness, name), name)

    def test_legacy_private_names_alias_their_submodule_definitions(self):
        from factonio import harness

        self.assertEqual(len(LEGACY_PRIVATE), 32)
        for name, (sub, target) in LEGACY_PRIVATE.items():
            module = importlib.import_module(f"factonio.harness.{sub}")
            self.assertIs(getattr(harness, name), getattr(module, target), name)

    def test_reexports_are_the_source_objects(self):
        from factonio import git_cli, harness, vocabulary

        self.assertIs(harness.HOOK_KINDS, vocabulary.HOOK_KINDS)
        self.assertIs(harness.run_git, git_cli.run_git)
        self.assertIs(harness.shutil, importlib.import_module("shutil"))
        self.assertIs(harness.subprocess, subprocess)
        self.assertEqual(sorted(p.stem for p in (PLUGIN_ROOT / "harness").glob("*.py")),
                         sorted((*SUBMODULES, "__init__")))
        self.assertFalse((PLUGIN_ROOT / "harness.py").exists())

    def test_architecture_template_resolves_from_the_package(self):
        from factonio import harness

        expected = PLUGIN_ROOT / "templates" / "python_architecture_invariants.py"
        self.assertEqual(harness._ARCHITECTURE_TEMPLATE, expected.resolve())
        self.assertTrue(harness._ARCHITECTURE_TEMPLATE.is_file())


class TestSeamsResolveAtCallTime(unittest.TestCase):
    def test_git_ro_seam_reaches_every_submodule(self):
        from factonio import harness
        from factonio.harness import cqs, runtime

        sha = "a" * 40
        with mock.patch.object(harness, "_git_ro", return_value=_completed(sha)) as probe:
            self.assertEqual(runtime.head_commit(Path("/nonexistent")), sha)
            self.assertEqual(cqs.cqs_repo_files(Path("/nonexistent"), True), ([sha], False))
        self.assertEqual(probe.call_count, 2)

    def test_run_command_seam_reaches_run_doctor(self):
        from factonio import harness

        fake = {"ok": True, "exit_code": 0}
        with mock.patch.object(harness, "_run_command", return_value=fake) as run:
            res = harness._run_doctor(Path("/nonexistent"), ["true", "false"], 5)
        self.assertEqual(res, {"ok": True, "ran": 2, "results": [fake, fake]})
        self.assertEqual(run.call_count, 2)

    def test_max_live_scan_and_shutil_seams(self):
        from factonio import harness
        from factonio.harness import cqs, runtime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a.txt", "b.txt", "c.txt"):
                (root / name).write_text("x", encoding="utf-8")
            self.assertEqual(cqs.watched_files(root, ["*.txt"]), ({"a.txt", "b.txt", "c.txt"}, False))
            with mock.patch.object(harness, "_MAX_LIVE_SCAN", 1):
                self.assertTrue(cqs.watched_files(root, ["*.txt"])[1])
            (root / "d").mkdir()
            fake_shutil = types.SimpleNamespace(rmtree=mock.Mock())
            with mock.patch.object(harness, "shutil", fake_shutil):
                runtime.remove_path(root / "d")
            fake_shutil.rmtree.assert_called_once_with(root / "d")
            self.assertTrue((root / "d").is_dir())

    def test_submodules_never_bind_a_seam_directly(self):
        """Every seam use inside a function body goes through `facade()`; no submodule imports a seam default."""
        offenders = []
        for sub in SUBMODULES:
            tree = ast.parse((PLUGIN_ROOT / "harness" / f"{sub}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    offenders += [f"{sub}: imports {a.name}" for a in node.names if a.name in SEAM_TARGETS]
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for stmt in node.body:
                        offenders += [f"{sub}.{node.name}: bare {n.id}" for n in ast.walk(stmt)
                                      if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                                      and (n.id in SEAMS or n.id in SEAM_TARGETS)]
        self.assertEqual(offenders, [])


class TestAlternatePackageRoot(unittest.TestCase):
    def test_facade_follows_the_package_it_was_imported_under(self):
        pkg_name = "_factonio_facade_probe"
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(PLUGIN_ROOT)]
        sys.modules[pkg_name] = pkg
        try:
            alt = importlib.import_module(f"{pkg_name}.harness")
            from factonio import harness

            self.assertIsNot(alt, harness)
            self.assertIs(alt.runtime.facade(), alt)
            sha = "b" * 40
            with mock.patch.object(alt, "_git_ro", return_value=_completed(sha)):
                self.assertEqual(alt.runtime.head_commit(Path("/nonexistent")), sha)
        finally:
            for name in [m for m in sys.modules if m == pkg_name or m.startswith(pkg_name + ".")]:
                del sys.modules[name]


if __name__ == "__main__":
    unittest.main()
