"""Verification Stack Phase 2: stack profiles & capabilities, ratcheted scaffolding, `code_health` contract,
the verify-blackbox executable-script allowlist and `tools/code_health_check.py`."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import types
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_verify_harness import _commit_all, _git, _index_fingerprint, _make_repo, _write

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

CATEGORIES = {"typecheckers", "db_schemas", "architecture_linters", "property_frameworks", "code_health_tools",
              "formal_verifiers"}
LEGACY_PROFILE_KEYS = {"repo_path", "stack", "manifests", "entrypoints", "workflows", "ci_commands", "commands",
                       "routes", "route_sources", "cli_commands", "cli_sources", "source_files", "files_scanned",
                       "truncated"}


def _load_path(name: str, rel: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / rel)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


code_health = _load_path("_code_health_check", "tools/code_health_check.py")
arch_template = _load_path("_architecture_template", "templates/python_architecture_invariants.py")


def _cap(profile: dict[str, Any], category: str, name: str) -> dict[str, Any]:
    return next(e for e in profile["capabilities"][category] if e["name"] == name)


def _names(profile: dict[str, Any], category: str) -> list[str]:
    return [e["name"] for e in profile["capabilities"][category]]


@contextlib.contextmanager
def _which(found: bool) -> Iterator[None]:
    with mock.patch("shutil.which", side_effect=lambda b: f"/usr/bin/{b}" if found else None):
        yield


def _new_repo(root: Path, files: dict[str, str], name: str = "repo") -> Path:
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    for rel, text in files.items():
        _write(repo, rel, text)
    _commit_all(repo, "initial")
    return repo


JS_FILES = {
    "package.json": json.dumps({"name": "web", "scripts": {"test": "node --test"},
                                "devDependencies": {"fast-check": "^3", "dependency-cruiser": "^16", "typescript": "^5"}}),
    "tsconfig.json": "{}", ".dependency-cruiser.js": "module.exports = {};\n", "src/index.ts": "export const x = 1;\n",
}
GO_FILES = {
    "go.mod": "module example.com/svc\n\ngo 1.22\n\nrequire pgregory.net/rapid v1.1.0\n",
    ".golangci.yml": "linters:\n  enable:\n    - depguard\n", "main.go": "package main\n\nfunc main() {}\n",
    "main_test.go": "package main\n\nimport \"testing\"\n\nfunc FuzzParse(f *testing.F) {}\n",
}
RUST_FILES = {
    "Cargo.toml": "[workspace]\nmembers = [\"core\"]\n\n[dev-dependencies]\nproptest = \"1\"\n",
    "core/src/lib.rs": "pub fn f() {}\n",
}
LEGACY_PY = {
    "pyproject.toml": "[project]\nname = \"legacy\"\n",
    "pkg/__init__.py": "", "pkg/a.py": "from . import b\n", "pkg/b.py": "from . import a\n",
    "pkg/domain.py": "import subprocess\n\ndef f():\n    return subprocess\n",
    "tests/test_x.py": "import unittest\n",
}


class TestStackProfilesAndCapabilities(unittest.TestCase):
    def _profile(self, files: dict[str, str], *, found: bool = True) -> dict[str, Any]:
        from factonio.harness import detect_repo_profile

        with isolated_hermes_home() as home, _which(found):
            return detect_repo_profile(_new_repo(home, files))

    def test_python_profile_keeps_legacy_keys_and_detects_configured_tools(self):
        profile = self._profile({
            "pyproject.toml": "[project]\nname = \"p\"\ndependencies = [\"hypothesis>=6\", \"import-linter\"]\n\n"
                              "[tool.mypy]\nstrict = true\n",
            "app/core.py": "x = 1\n", "alembic.ini": "[alembic]\n", "migrations/001_init.sql": "CREATE TABLE t();\n",
            "tests/test_architecture_invariants.py": "", "spec.qnt": "module m {}\n",
        })
        self.assertTrue(LEGACY_PROFILE_KEYS <= set(profile))
        self.assertEqual(profile["stack_profiles"], ["python"])
        self.assertEqual(set(profile["capabilities"]), CATEGORIES)
        mypy = _cap(profile, "typecheckers", "mypy")
        self.assertEqual(set(mypy), {"name", "stack", "configured", "installed", "command", "paths"})
        self.assertEqual((mypy["stack"], mypy["configured"], mypy["installed"]), ("python", True, True))
        self.assertTrue(_cap(profile, "property_frameworks", "hypothesis")["configured"])
        self.assertTrue(_cap(profile, "architecture_linters", "import-linter")["configured"])
        self.assertEqual(_cap(profile, "architecture_linters", "python-ast-invariants")["paths"],
                         ["tests/test_architecture_invariants.py"])
        self.assertEqual(_cap(profile, "db_schemas", "alembic")["paths"], ["alembic.ini"])
        self.assertEqual(_cap(profile, "db_schemas", "sql-migrations")["paths"], ["migrations/001_init.sql"])
        self.assertTrue(_cap(profile, "formal_verifiers", "quint")["configured"])
        for entries in profile["capabilities"].values():
            self.assertEqual([e["name"] for e in entries], sorted(e["name"] for e in entries))
        self.assertNotIn("tsc", _names(profile, "typecheckers"))

    def test_js_ts_go_and_rust_profiles(self):
        js = self._profile(JS_FILES)
        self.assertEqual(js["stack_profiles"], ["js_ts"])
        self.assertTrue(_cap(js, "typecheckers", "tsc")["configured"])
        self.assertEqual(_cap(js, "architecture_linters", "dependency-cruiser")["paths"], [".dependency-cruiser.js"])
        self.assertTrue(_cap(js, "property_frameworks", "fast-check")["configured"])
        go = self._profile(GO_FILES)
        self.assertEqual(go["stack_profiles"], ["go"])
        for category, name in (("typecheckers", "go-vet"), ("architecture_linters", "depguard"),
                               ("property_frameworks", "go-fuzz"), ("property_frameworks", "rapid")):
            self.assertTrue(_cap(go, category, name)["configured"], name)
        rust = self._profile(RUST_FILES)
        self.assertEqual(rust["stack_profiles"], ["rust"])
        for category, name in (("architecture_linters", "rust-workspace"), ("property_frameworks", "proptest"),
                               ("typecheckers", "cargo-check")):
            self.assertTrue(_cap(rust, category, name)["configured"], name)

    def test_generic_fallback_and_any_stack_capabilities(self):
        profile = self._profile({"README.md": "# x\n", "prisma/schema.prisma": "model A {}\n",
                                 "supabase/migrations/1.sql": "select 1;\n", "model.tla": "---- MODULE m ----\n"},
                                found=False)
        self.assertEqual(profile["stack_profiles"], ["generic"])
        self.assertEqual(_names(profile, "db_schemas"), ["prisma", "supabase"])
        self.assertEqual(_names(profile, "formal_verifiers"), ["tlc"])
        self.assertEqual(profile["capabilities"]["typecheckers"], [])
        self.assertFalse(any(e["installed"] for entries in profile["capabilities"].values() for e in entries))

    def test_mixed_repository_matches_profiles_in_order(self):
        profile = self._profile({**JS_FILES, **GO_FILES, "pyproject.toml": "[project]\nname = \"m\"\n"})
        self.assertEqual(profile["stack_profiles"], ["python", "js_ts", "go"])


def _hooks(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {h["name"]: h for h in result["manifest"]["hooks"]}


class TestScaffoldedBootstrap(unittest.TestCase):
    def test_legacy_python_repo_ratchets_existing_debt_and_rejects_new_violations(self):
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY)
            res = bootstrap_verify_harness(str(repo), prove=True)
            self.assertTrue(res["ok"] and res["written"], res.get("error"))
            self.assertEqual(res["scaffolded_files"], [".factonio/architecture_baseline.json",
                                                       ".factonio/architecture_check.py"])
            hooks = _hooks(res)
            self.assertEqual((hooks["architecture"]["command"], hooks["architecture"]["optional"]),
                             ("python3 .factonio/architecture_check.py", False))
            self.assertTrue(hooks["property-tests"]["optional"])
            self.assertEqual({k: hooks["code-health"][k] for k in ("kind", "optional", "max_crap", "max_clone_percent",
                                                                    "changed_only")},
                             {"kind": "code_health", "optional": True, "max_crap": 10, "max_clone_percent": 5,
                              "changed_only": True})
            baseline = json.loads((repo / ".factonio" / "architecture_baseline.json").read_text(encoding="utf-8"))
            self.assertEqual(baseline["cycles"], [["pkg.a", "pkg.b"]])
            self.assertEqual(baseline["pure_core_io"], {"pkg.domain": ["subprocess"]})
            self.assertEqual((repo / ".factonio" / "architecture_check.py").read_bytes(),
                             (PLUGIN_ROOT / "templates" / "python_architecture_invariants.py").read_bytes())
            _commit_all(repo, "harness")
            self.assertTrue(check_harness(str(repo), run_hooks=True)["valid"])

            _write(repo, "pkg/c.py", "from . import d\n")
            _write(repo, "pkg/d.py", "from . import c\n")
            chk = check_harness(str(repo), run_hooks=True)
            self.assertIn("Required hook 'architecture' failed", chk["errors"])
            arch = next(r for r in chk["hook_results"]["results"] if r["name"] == "architecture")
            self.assertIn("new import cycle: pkg.c -> pkg.d", arch["stdout"])
            (repo / "pkg" / "c.py").unlink()
            (repo / "pkg" / "d.py").unlink()
            _write(repo, "pkg/domain.py", "import subprocess\nimport socket\n")
            arch = next(r for r in check_harness(str(repo), run_hooks=True)["hook_results"]["results"]
                        if r["name"] == "architecture")
            self.assertFalse(arch["ok"])
            self.assertIn("new I/O import in pure-core module pkg.domain: socket", arch["stdout"])

    def test_dry_run_writes_nothing_and_dry_run_prove_uses_a_temporary_checker(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY)
            status = _git(repo, "status", "--porcelain", "--ignored")  # also refreshes the index stat cache
            index = _index_fingerprint(repo)
            dry = bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual(dry["scaffolded_files"], [".factonio/architecture_baseline.json",
                                                       ".factonio/architecture_check.py"])
            self.assertFalse(dry["written"])
            proved = bootstrap_verify_harness(str(repo), dry_run=True, prove=True)
            self.assertTrue(proved["ok"] and proved["proof"]["ok"], proved.get("error"))
            arch = next(r for r in proved["proof"]["hooks"]["results"] if r["name"] == "architecture")
            self.assertTrue(arch["ok"])
            self.assertEqual(json.loads(proved["harness_json_content"])["hooks"][0]["command"],
                             "python3 .factonio/architecture_check.py")
            self.assertFalse((repo / ".factonio").exists())
            self.assertEqual(_index_fingerprint(repo), index)
            self.assertEqual(_git(repo, "status", "--porcelain", "--ignored"), status)

    def test_failed_proof_rolls_back_every_scaffolded_file(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY)
            broken = home / "broken_template.py"
            broken.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
            with mock.patch.object(harness, "_ARCHITECTURE_TEMPLATE", broken):
                res = harness.bootstrap_verify_harness(str(repo), prove=True)
            self.assertFalse(res["ok"])
            self.assertTrue(res["rolled_back"])
            self.assertIn("Required hook 'architecture' failed", res["error"])
            self.assertFalse((repo / ".factonio").exists())

    def test_explicit_and_existing_hooks_are_never_replaced(self):
        from factonio.harness import bootstrap_verify_harness

        explicit = [{"name": "lint", "kind": "static_check", "command": "true"}]
        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY)
            res = bootstrap_verify_harness(str(repo), hooks=explicit)
            self.assertEqual((list(_hooks(res)), res["scaffolded_files"]), (["lint"], []))
            self.assertFalse((repo / ".factonio" / "architecture_check.py").exists())
            forced = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(forced["preserved_hooks"])
            self.assertEqual((list(_hooks(forced)), forced["scaffolded_files"]), (["lint"], []))

    def test_existing_architecture_test_and_symlinked_planned_file(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _new_repo(home, {**LEGACY_PY, "tests/test_architecture_invariants.py": "import unittest\n"})
            res = bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertEqual(_hooks(res)["architecture"]["command"],
                             "python3 -m unittest tests/test_architecture_invariants.py -v")
            self.assertEqual(res["scaffolded_files"], [])
            other = _new_repo(home, LEGACY_PY, name="other")
            (other / ".factonio").mkdir()
            os.symlink(home / "elsewhere.py", other / ".factonio" / "architecture_check.py")
            with self.assertRaisesRegex(ValueError, "architecture_check.py must be a regular file"):
                bootstrap_verify_harness(str(other))
            self.assertFalse((home / "elsewhere.py").exists())

    def test_non_python_stacks_scaffold_optional_templates_and_prove(self):
        from factonio import harness

        # Doctor probes real toolchains (`cargo --version`, `go version`); only the scaffolded hooks matter here.
        no_doctor = mock.patch.object(harness, "_run_doctor", return_value={"ok": True, "ran": 0, "results": []})

        cases = {"js_ts": (JS_FILES, {"architecture-js", "property-tests-js", "code-health"}),
                 "go": (GO_FILES, {"go-vet", "architecture-go", "property-tests-go", "code-health"}),
                 "rust": (RUST_FILES, {"architecture-rust", "property-tests-rust", "code-health"}),
                 "generic": ({"README.md": "# r\n"}, {"architecture", "property-tests", "code-health"})}
        with isolated_hermes_home() as home:
            for stack, (files, names) in cases.items():
                repo = _new_repo(home, files, name=stack)
                with _which(False), no_doctor:
                    res = harness.bootstrap_verify_harness(str(repo), prove=True)
                self.assertTrue(res["ok"], (stack, res.get("error")))
                hooks = _hooks(res)
                self.assertEqual(set(hooks), names, stack)
                self.assertTrue(all(h["optional"] for h in hooks.values()), stack)
                self.assertEqual(res["scaffolded_files"], [])

    def test_configured_and_installed_native_checks_are_required(self):
        from factonio import harness
        from factonio.harness import bootstrap_verify_harness

        runnable = mock.patch.object(harness, "_toolchain_prober", return_value=(lambda argv: True, []))
        debt_free = mock.patch.object(harness, "_legacy_preflight", return_value=(lambda hook: True, []))
        with isolated_hermes_home() as home, _which(True), runnable, debt_free:
            go = _hooks(bootstrap_verify_harness(str(_new_repo(home, GO_FILES, name="go")), dry_run=True))
            js_files = {**JS_FILES, "node_modules/fast-check/package.json": "{}"}
            js = _hooks(bootstrap_verify_harness(str(_new_repo(home, js_files, name="js")), dry_run=True))
            rust = _hooks(bootstrap_verify_harness(str(_new_repo(home, RUST_FILES, name="rs")), dry_run=True))
        self.assertEqual([go[n]["optional"] for n in ("go-vet", "architecture-go", "property-tests-go")],
                         [False, False, False])
        self.assertEqual(go["property-tests-go"]["command"], "go test -run '^Fuzz' ./...")
        self.assertEqual(js["architecture-js"]["command"],
                         "npx --no-install depcruise --config .dependency-cruiser.js src")
        self.assertFalse(js["architecture-js"]["optional"] or js["property-tests-js"]["optional"])
        self.assertFalse(rust["architecture-rust"]["optional"] or rust["property-tests-rust"]["optional"])
        self.assertTrue(go["code-health"]["optional"])


JS_UNINSTALLED = {
    "package.json": json.dumps({"name": "web", "devDependencies": {"dependency-cruiser": "^16", "fast-check": "^3",
                                                                   "typescript": "^5", "jscpd": "^4"}}),
    "tsconfig.json": "{}", "src/index.ts": "export const x = 1;\n",
}
RUST_WORKSPACE = {"Cargo.toml": "[workspace]\nmembers = [\"core\"]\n", "core/src/lib.rs": "pub fn f() {}\n"}


@contextlib.contextmanager
def _fake_cargo(home: Path, exit_code: int) -> Iterator[None]:
    """A ``cargo`` first on ``PATH`` that exits ``exit_code`` for every command (1: a rustup proxy without a
    default toolchain)."""
    bindir = home / f"fake-cargo-{exit_code}"
    bindir.mkdir()
    script = bindir / "cargo"
    script.write_text("#!/bin/sh\n" + ("echo 'error: rustup could not choose a version of cargo to run' >&2\n"
                                       if exit_code else "") + f"exit {exit_code}\n", encoding="utf-8")
    script.chmod(0o755)
    with mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}"}):
        yield


def _arch_check(repo: Path) -> tuple[int, str]:
    import subprocess

    proc = subprocess.run([sys.executable, ".factonio/architecture_check.py"], cwd=repo, capture_output=True,
                          text=True, timeout=60)
    return proc.returncode, proc.stdout


class TestScaffoldingRunnability(unittest.TestCase):
    """Fix round 1: only an installed, configured and runnable native check becomes a required hook."""

    @unittest.skipIf(shutil.which("depcruise"), "a global depcruise legitimately counts as installed")
    def test_declared_but_uninstalled_js_tools_stay_optional_and_init_proves(self):
        from factonio.harness import bootstrap_verify_harness, detect_repo_profile

        with isolated_hermes_home() as home:  # real shutil.which: `npx` alone never installs a tool
            for name, extra in (("bare", {}), ("rules", {".dependency-cruiser.js": "module.exports = {};\n"})):
                repo = _new_repo(home, {**JS_UNINSTALLED, **extra}, name=name)
                profile = detect_repo_profile(repo)
                for category, tool, binary in (("architecture_linters", "dependency-cruiser", "depcruise"),
                                               ("typecheckers", "tsc", "tsc"), ("property_frameworks", "fast-check", None),
                                               ("code_health_tools", "jscpd", "jscpd")):
                    cap = _cap(profile, category, tool)
                    on_path = bool(binary and shutil.which(binary))
                    self.assertEqual((cap["configured"], cap["installed"]), (True, on_path), (name, tool))
                for kw in ({"dry_run": True, "prove": True}, {"prove": True}):
                    res = bootstrap_verify_harness(str(repo), **kw)
                    self.assertTrue(res["ok"], (name, kw, res.get("error")))
                    self.assertTrue(_hooks(res)["architecture-js"]["optional"], (name, kw))
                self.assertTrue((repo / ".factonio" / "harness.json").is_file())

    def test_repo_local_node_modules_count_as_installed_only_with_a_rules_file(self):
        from factonio import harness

        runnable = mock.patch.object(harness, "_toolchain_prober", return_value=(lambda argv: True, []))
        debt_free = mock.patch.object(harness, "_legacy_preflight", return_value=(lambda hook: True, []))
        with isolated_hermes_home() as home, _which(False), runnable, debt_free:
            local = {"node_modules/.bin/depcruise": "#!/bin/sh\n", "node_modules/fast-check/package.json": "{}"}
            bare = _new_repo(home, {**JS_UNINSTALLED, **local}, name="bare")
            rules = _new_repo(home, {**JS_UNINSTALLED, **local, ".dependency-cruiser.js": "module.exports = {};\n"},
                              name="rules")
            profile = harness.detect_repo_profile(bare)
            self.assertTrue(_cap(profile, "architecture_linters", "dependency-cruiser")["installed"])
            self.assertTrue(_cap(profile, "property_frameworks", "fast-check")["installed"])
            self.assertFalse(_cap(profile, "typecheckers", "tsc")["installed"])
            self.assertTrue(_hooks(harness.bootstrap_verify_harness(str(bare), dry_run=True))["architecture-js"]
                            ["optional"])
            self.assertFalse(_hooks(harness.bootstrap_verify_harness(str(rules), dry_run=True))["architecture-js"]
                             ["optional"])

    def test_cargo_proxy_without_a_toolchain_keeps_rust_hooks_optional_and_init_proves(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home, _fake_cargo(home, 1):
            repo = _new_repo(home, RUST_WORKSPACE)
            for kw in ({"dry_run": True, "prove": True}, {"prove": True}):
                res = bootstrap_verify_harness(str(repo), **kw)
                self.assertTrue(res["ok"], (kw, res.get("error")))
                self.assertTrue(_cap(res["profile"], "architecture_linters", "rust-workspace")["installed"])
                self.assertTrue(_hooks(res)["architecture-rust"]["optional"], kw)
                self.assertEqual(res["unrunnable_toolchains"], ["cargo --version"])
                self.assertNotIn("cargo --version", res["manifest"]["phases"]["doctor"])

    def test_runnable_cargo_makes_the_workspace_check_required(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home, _fake_cargo(home, 0):
            res = bootstrap_verify_harness(str(_new_repo(home, RUST_FILES)), prove=True)
            self.assertTrue(res["ok"], res.get("error"))
            hooks = _hooks(res)
            self.assertFalse(hooks["architecture-rust"]["optional"] or hooks["property-tests-rust"]["optional"])
            self.assertIn("cargo --version", res["manifest"]["phases"]["doctor"])
            self.assertEqual(res["unrunnable_toolchains"], [])
            no_workspace = bootstrap_verify_harness(str(_new_repo(home, {"Cargo.toml": "[package]\nname = \"c\"\n"},
                                                                  name="pkg")), dry_run=True)
            self.assertTrue(_hooks(no_workspace)["architecture-rust"]["optional"])

    def test_toolchain_probe_and_demotion_are_pure(self):
        from factonio.harness_profiles import demote_unrunnable_hooks, toolchain_probe

        self.assertEqual(toolchain_probe("cargo check --workspace"), ["cargo", "--version"])
        self.assertEqual(toolchain_probe("go test -run '^Fuzz' ./..."), ["go", "version"])
        self.assertEqual(toolchain_probe("npx --no-install depcruise --config x src"),
                         ["npx", "--no-install", "depcruise", "--version"])
        self.assertIsNone(toolchain_probe("python3 .factonio/architecture_check.py"))
        self.assertIsNone(toolchain_probe("uv run --with hypothesis python3 -m unittest"))
        calls: list[list[str]] = []

        def runs(argv: list[str]) -> bool:
            calls.append(argv)
            return False

        hooks = [{"name": n, "kind": "architecture", "command": c, "optional": o, "description": "d"}
                 for n, c, o in (("a", "cargo check --workspace", False), ("b", "cargo test", False),
                                 ("c", "go vet ./...", True), ("d", "python3 x.py", False))]
        out = demote_unrunnable_hooks(hooks, runs)
        self.assertEqual([h["optional"] for h in out], [True, True, True, False])
        self.assertEqual(calls, [["cargo", "--version"]])
        self.assertFalse(hooks[0]["optional"])


# A stand-in `dependency-cruiser`: `src/a.js <-> src/b.js` is a legacy cycle that only `--ignore-known
# <known-violations file>` baselines, while `src/new_cycle.js` is a new violation that always fails.
FAKE_DEPCRUISE = """#!/bin/sh
case " $* " in *" --version "*) echo 16.0.0; exit 0;; esac
[ -f src/new_cycle.js ] && { echo 'error no-circular: src/new_cycle.js' >&2; exit 1; }
case " $* " in *" --ignore-known .dependency-cruiser-known-violations.json src "*) exit 0;; esac
[ -f src/a.js ] && { echo 'error no-circular: src/a.js -> src/b.js -> src/a.js' >&2; exit 1; }
exit 0
"""
JS_CRUISER = {**JS_UNINSTALLED, ".dependency-cruiser.cjs": "module.exports = {forbidden: []};\n",
              "node_modules/.bin/depcruise": FAKE_DEPCRUISE}
JS_CYCLE = {"src/a.js": "require('./b');\n", "src/b.js": "require('./a');\n"}
GO_MOD = {"go.mod": "module example.com/svc\n\ngo 1.22\n"}
GO_CLEAN = "package main\n\nimport \"fmt\"\n\nfunc main() { fmt.Printf(\"%d\\n\", 1) }\n"


class TestLegacyDebtPreflight(unittest.TestCase):
    """Fix round 2: a fresh native hook failing on pre-existing debt is deferred (optional), never a failed init."""

    def _js_repo(self, home: Path, name: str, extra: dict[str, str]) -> Path:
        repo = _new_repo(home, {**JS_CRUISER, **extra}, name=name)
        (repo / "node_modules" / ".bin" / "depcruise").chmod(0o755)
        return repo

    @unittest.skipUnless(shutil.which("npx"), "the scaffolded hook runs `npx --no-install depcruise`")
    def test_dependency_cruiser_legacy_cycles_are_deferred_unless_baselined(self):
        from factonio.harness import bootstrap_verify_harness, run_harness_hooks

        known = {".dependency-cruiser-known-violations.json": "[]\n"}
        cases = {"legacy": (JS_CYCLE, True), "clean": ({}, False), "baselined": ({**JS_CYCLE, **known}, False)}
        with isolated_hermes_home() as home:
            for name, (extra, deferred) in cases.items():
                repo = self._js_repo(home, name, extra)
                for kw in ({"dry_run": True, "prove": True}, {"prove": True}):
                    res = bootstrap_verify_harness(str(repo), **kw)
                    self.assertTrue(res["ok"], (name, kw, res.get("error")))
                    self.assertEqual(_hooks(res)["architecture-js"]["optional"], deferred, (name, kw))
                    self.assertEqual(res["deferred_legacy_hooks"], ["architecture-js"] if deferred else [], name)
                if not deferred:
                    _write(repo, "src/new_cycle.js", "require('./a');\n")
                    self.assertEqual(run_harness_hooks(repo)["failed_required"], ["architecture-js"], name)
                if name == "baselined":
                    self.assertEqual(_hooks(res)["architecture-js"]["command"],
                                     "npx --no-install depcruise --config .dependency-cruiser.cjs "
                                     "--ignore-known .dependency-cruiser-known-violations.json src")

    @unittest.skipUnless(shutil.which("go"), "needs a `go` toolchain")
    def test_go_vet_legacy_debt_is_deferred_and_explicit_hooks_still_fail_closed(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home, mock.patch.dict(os.environ, {"GOTOOLCHAIN": "local", "GOFLAGS": ""}):
            legacy = _new_repo(home, {**GO_MOD, "main.go": GO_CLEAN.replace("1)", "\"x\")")}, name="legacy")
            clean = _new_repo(home, {**GO_MOD, "main.go": GO_CLEAN}, name="clean")
            for repo, deferred in ((legacy, True), (clean, False)):
                res = bootstrap_verify_harness(str(repo), prove=True)
                self.assertTrue(res["ok"], (repo.name, res.get("error")))
                self.assertEqual(_hooks(res)["go-vet"]["optional"], deferred, repo.name)
                self.assertEqual(res["deferred_legacy_hooks"], ["go-vet"] if deferred else [], repo.name)
            dry = bootstrap_verify_harness(str(legacy), dry_run=True)
            self.assertIn("pre-existing legacy debt", _hooks(dry)["go-vet"]["description"])
            explicit = [{"name": "go-vet", "kind": "static_check", "command": "go vet ./...", "optional": False}]
            res = bootstrap_verify_harness(str(legacy), hooks=explicit, force=True, prove=True)
            self.assertEqual((res["ok"], res.get("rolled_back"), res["deferred_legacy_hooks"]), (False, True, []))
            self.assertIn("Required hook 'go-vet' failed", res["error"])

    def test_deferral_is_pure_and_skips_python_shell_and_optional_hooks(self):
        from factonio.harness_profiles import defer_legacy_debt_hooks

        hooks = [{"name": n, "kind": "architecture", "command": c, "optional": o, "description": "d"}
                 for n, c, o in (("a", "go vet ./...", False), ("b", "cargo test", False), ("c", "npm test", True),
                                 ("d", "python3 .factonio/architecture_check.py", False), ("e", "sh -c 'exit 1'", False))]
        seen: list[str] = []

        def passes(hook: dict[str, Any]) -> bool:
            seen.append(hook["name"])
            return hook["name"] == "b"

        out, deferred = defer_legacy_debt_hooks(hooks, passes)
        self.assertEqual(([h["optional"] for h in out], deferred, seen),
                         ([True, False, True, False, False], ["a"], ["a", "b"]))
        self.assertFalse(hooks[0]["optional"])


    @unittest.skipUnless(shutil.which("npm") and shutil.which("node"), "the scaffolded hook runs `npm test`")
    def test_dry_run_and_preflight_never_mutate_the_real_repository(self):
        """Fix round 3: a plain dry-run runs no repo hook command; preflight and dry-run proof run in a copy."""
        from factonio import harness
        from factonio.harness import bootstrap_verify_harness

        files = {
            "package.json": json.dumps({"name": "web", "scripts": {"test": "node test.cjs"},
                                        "devDependencies": {"fast-check": "^3"}}),
            "node_modules/fast-check/package.json": "{}",
            "test.cjs": "require('fs').writeFileSync('test-results.json', '{}');\n",
        }

        def tree(repo: Path) -> dict[str, Any]:
            snap = harness._snapshot_tree(repo) or {}
            return {rel: v for rel, v in snap.items() if rel != ".git" and not rel.startswith(".git/")}

        with isolated_hermes_home() as home:
            repo = _new_repo(home, files, name="js")
            before = tree(repo)
            for kw in ({"dry_run": True}, {"dry_run": True, "prove": True}):
                res = bootstrap_verify_harness(str(repo), **kw)
                self.assertEqual((res["ok"], res["written"]), (True, False), (kw, res.get("error")))
                self.assertFalse(_hooks(res)["property-tests-js"]["optional"], kw)
                self.assertEqual(res["proof"]["ok"], True if kw.get("prove") else None, kw)
                self.assertFalse((repo / "test-results.json").exists(), kw)
                self.assertEqual(tree(repo), before, kw)
                self.assertEqual(_git(repo, "status", "--porcelain").strip(), "", kw)
            with mock.patch.object(harness, "_run_command", wraps=harness._run_command) as run:
                bootstrap_verify_harness(str(repo), dry_run=True)
            self.assertNotIn("npm test", [c.args[0] for c in run.call_args_list])
            res = bootstrap_verify_harness(str(repo))
            self.assertTrue(res["ok"] and res["written"], res.get("error"))
            self.assertEqual(res["deferred_legacy_hooks"], [])
            self.assertFalse((repo / "test-results.json").exists())
            self.assertEqual({rel for rel in tree(repo) if rel not in before},
                             {".factonio", ".factonio/harness.json", ".factonio/verify.md"})

    def test_sandbox_never_writes_through_a_symlinked_harness_dir_or_worktree_git_file(self):
        from factonio import harness
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            outside = home / "outside"
            outside.mkdir()
            repo = _new_repo(home, LEGACY_PY, name="linked")
            (repo / ".factonio").symlink_to(outside, target_is_directory=True)
            res = bootstrap_verify_harness(str(repo), dry_run=True, prove=True)
            self.assertTrue(res["ok"] and res["proof"]["ok"], res.get("error"))
            self.assertEqual(list(outside.iterdir()), [])
            (repo / ".factonio").unlink()
            worktree = home / "wt"
            _git(repo, "worktree", "add", "-q", str(worktree))
            with contextlib.ExitStack() as stack:
                copy = harness._disposable_copy(worktree, stack)
                self.assertTrue((copy / ".git").is_dir())
                self.assertFalse(os.path.lexists(copy / ".git" / "commondir"))
                self.assertEqual((copy / "pkg").is_dir(), (worktree / "pkg").is_dir())
            self.assertFalse(copy.exists())
            with contextlib.ExitStack() as stack:
                self.assertTrue((harness._disposable_copy(repo, stack) / ".git").is_dir())

    @unittest.skipUnless(shutil.which("npm") and shutil.which("node"), "the scaffolded hook runs `npm test`")
    def test_sandbox_symlinks_never_write_into_the_checkout_or_outside_it(self):
        """Fix round 4: an absolute in-repo link and a relative escaping link are both contained in the copy."""
        from factonio import harness
        from factonio.harness import bootstrap_verify_harness

        test_js = ("const fs = require('fs');\n"
                   "for (const p of ['results/report.json', 'external/report.json', 'ext.txt']) {\n"
                   "  try { fs.writeFileSync(p, 'mutated'); } catch (e) {}\n}\n")
        files = {
            "package.json": json.dumps({"name": "web", "scripts": {"test": "node test.cjs"},
                                        "devDependencies": {"fast-check": "^3"}}),
            "node_modules/fast-check/package.json": "{}", "artifacts/.keep": "", "test.cjs": test_js,
        }
        with isolated_hermes_home() as home:
            outside = home / "outside"
            outside.mkdir()
            (outside / "ext.txt").write_text("original", encoding="utf-8")
            repo = home / "js"
            repo.mkdir()
            _git(repo, "init", "-q")
            for rel, text in files.items():
                _write(repo, rel, text)
            (repo / "results").symlink_to(repo / "artifacts", target_is_directory=True)
            (repo / "external").symlink_to(Path("..") / "outside", target_is_directory=True)
            (repo / "ext.txt").symlink_to(Path("..") / "outside" / "ext.txt")
            _commit_all(repo, "initial")

            def snapshot() -> dict[str, Any]:
                tree = {rel: v for rel, v in (harness._snapshot_tree(repo) or {}).items()
                        if not rel.startswith((".git/", ".factonio")) and rel != ".git"}
                return {**tree, "outside": sorted(p.name for p in outside.iterdir()),
                        "ext": (outside / "ext.txt").read_text(encoding="utf-8")}

            before = snapshot()
            with contextlib.ExitStack() as stack:
                copy = harness._disposable_copy(repo, stack)
                for link in (p for p in copy.rglob("*") if p.is_symlink() and ".git" not in p.parts):
                    self.assertTrue(link.resolve().is_relative_to(copy.resolve()), link)
                self.assertTrue((copy / "results").is_symlink())
                self.assertFalse(os.path.lexists(copy / "external"))
                self.assertEqual((copy / "ext.txt").read_text(encoding="utf-8"), "original")
            for kw in ({"dry_run": True, "prove": True}, {"dry_run": False, "prove": False}):
                res = bootstrap_verify_harness(str(repo), **kw)
                self.assertTrue(res["ok"], (kw, res.get("error")))
                self.assertEqual(res["written"], not kw["dry_run"], kw)
                self.assertEqual(res["deferred_legacy_hooks"], [], kw)
                self.assertFalse((repo / "artifacts" / "report.json").exists(), kw)
                self.assertEqual(snapshot(), before, kw)
                self.assertEqual(_git(repo, "status", "--porcelain", "--", ".", ":!.factonio").strip(), "", kw)

    def test_linked_worktree_sandbox_has_independent_git_metadata(self):
        """Fix round 4: Git-dependent hooks see the worktree's commit; the real git dirs stay untouched."""
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY, name="main")
            worktree = home / "wt"
            _git(repo, "worktree", "add", "-q", "-b", "feature", str(worktree))
            _write(worktree, "pkg/c.py", "X = 1\n")
            _commit_all(worktree, "feature commit")
            head = _git(worktree, "rev-parse", "HEAD")
            git_dirs = [Path(_git(worktree, "rev-parse", "--path-format=absolute", f)) for f in
                        ("--git-dir", "--git-common-dir")]

            def state() -> Any:
                status = [_git(r, "--no-optional-locks", "status", "--porcelain") for r in (worktree, repo)]
                return {str(p): p.read_bytes() for d in git_dirs for p in sorted(d.rglob("*")) if p.is_file()}, status

            before = state()
            hooks = [{"name": n, "kind": "static_check", "command": c, "optional": False}
                     for n, c in (("inside", "git rev-parse --is-inside-work-tree"), ("head", "git rev-parse HEAD"),
                                  ("commit", "git add -A && git -c user.name=t -c user.email=t@e "
                                             "commit -qm sandbox && git gc -q"))]
            res = bootstrap_verify_harness(str(worktree), dry_run=True, prove=True, hooks=hooks)
            self.assertEqual((res["ok"], res["written"]), (True, False), res.get("error"))
            out = {r["name"]: r for r in res["proof"]["hooks"]["results"]}
            self.assertEqual({n: r["exit_code"] for n, r in out.items()}, {"inside": 0, "head": 0, "commit": 0})
            self.assertEqual(out["inside"]["stdout"].strip(), "true")
            self.assertEqual(out["head"]["stdout"].strip(), head)
            self.assertEqual(state(), before)
            self.assertEqual(_git(worktree, "rev-parse", "HEAD"), head)


LOCAL_WORK = "LOCAL UNCOMMITTED WORK\n"
PROBE_HOOKS = [{"name": n, "kind": "static_check", "command": c, "optional": False}
               for n, c in (("checkout", "git checkout -- tracked.txt"),
                            ("update-ref", "git update-ref refs/heads/sandbox-probe HEAD"),
                            ("toplevel", "git rev-parse --show-toplevel"))]


class TestSandboxGitLayouts(unittest.TestCase):
    """Fix round 5: one fail-closed `.git` reconstruction for every Git layout, verified before any command runs."""

    def _layouts(self, home: Path) -> dict[str, Path]:
        files = {"tracked.txt": "committed\n", "pkg/__init__.py": ""}
        plain = _new_repo(home, files, name="plain")
        _git(plain, "config", "core.worktree", str(plain))
        main = _new_repo(home, files, name="main")
        worktree = home / "wt"
        _git(main, "worktree", "add", "-q", "-b", "feature", str(worktree))
        _git(main, "config", "extensions.worktreeConfig", "true")
        _git(worktree, "config", "--worktree", "core.worktree", str(worktree))
        linked = _new_repo(home, files, name="symlinked")
        (linked / ".git").rename(home / "external.git")
        (linked / ".git").symlink_to(home / "external.git", target_is_directory=True)
        layouts = {"core.worktree": plain, "config.worktree": worktree, "symlinked .git": linked}
        for repo in layouts.values():
            _write(repo, "tracked.txt", LOCAL_WORK)
        return layouts

    @staticmethod
    def _git_state(repo: Path) -> Any:
        return (_git(repo, "for-each-ref", "--format=%(refname) %(objectname)"),
                _git(repo, "--no-optional-locks", "status", "--porcelain"),
                (repo / "tracked.txt").read_text(encoding="utf-8"))

    def test_sandbox_git_never_writes_to_the_original_checkout_in_any_layout(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            for layout, repo in self._layouts(home).items():
                before = self._git_state(repo)
                res = bootstrap_verify_harness(str(repo), dry_run=True, prove=True, hooks=PROBE_HOOKS)
                self.assertEqual((res["ok"], res["written"]), (True, False), (layout, res.get("error")))
                out = {r["name"]: r for r in res["proof"]["hooks"]["results"]}
                self.assertEqual({n: r["exit_code"] for n, r in out.items()},
                                 {"checkout": 0, "update-ref": 0, "toplevel": 0}, layout)
                self.assertNotEqual(Path(out["toplevel"]["stdout"].strip()).resolve(), repo.resolve(), layout)
                self.assertEqual((repo / "tracked.txt").read_text(encoding="utf-8"), LOCAL_WORK, layout)
                self.assertEqual(_git(repo, "for-each-ref", "refs/heads/sandbox-probe"), "", layout)
                self.assertEqual(self._git_state(repo), before, layout)

    def test_disposable_copy_builds_a_standalone_git_dir_and_fails_closed_when_uncontained(self):
        from factonio import harness

        with isolated_hermes_home() as home:
            layouts = self._layouts(home)
            _git(layouts["core.worktree"], "config", "include.path", str(home / "extra.gitconfig"))
            (home / "extra.gitconfig").write_text(f"[core]\n\tworktree = {layouts['core.worktree']}\n",
                                                  encoding="utf-8")
            for layout, repo in layouts.items():
                with contextlib.ExitStack() as stack:
                    copy = harness._disposable_copy(repo, stack)
                    git_dir = copy / ".git"
                    self.assertTrue(git_dir.is_dir() and not git_dir.is_symlink(), layout)
                    for name in ("config.worktree", "commondir", "gitdir", "worktrees"):
                        self.assertFalse(os.path.lexists(git_dir / name), (layout, name))
                    keys = set(_git(copy, "config", "--local", "--includes", "--name-only", "--list").splitlines())
                    self.assertFalse(keys & {"core.worktree", "extensions.worktreeconfig", "include.path"}, layout)
                    self.assertIn("core.bare", keys, layout)
                    self.assertEqual(_git(copy, "rev-parse", "HEAD"), _git(repo, "rev-parse", "HEAD"), layout)
            with contextlib.ExitStack() as stack, \
                    mock.patch.object(harness, "_standalone_git_config", lambda config: None), \
                    self.assertRaisesRegex(RuntimeError, "uncontained sandbox"):
                harness._disposable_copy(layouts["core.worktree"], stack)
            broken = home / "broken"
            broken.mkdir()
            (broken / ".git").write_text("gitdir: /nonexistent\n", encoding="utf-8")
            with contextlib.ExitStack() as stack, self.assertRaisesRegex(RuntimeError, "cannot be resolved"):
                harness._disposable_copy(broken, stack)


class TestPureCoreAutoDiscovery(unittest.TestCase):
    def test_core_module_added_after_init_is_checked(self):
        from factonio.harness import bootstrap_verify_harness

        files = {"pyproject.toml": "[project]\nname = \"p\"\n", "app/__init__.py": "", "app/validators.py": "X = 1\n"}
        with isolated_hermes_home() as home:
            repo = _new_repo(home, files)
            res = bootstrap_verify_harness(str(repo), prove=True)
            self.assertTrue(res["ok"], res.get("error"))
            path = repo / ".factonio" / "architecture_baseline.json"
            baseline = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual((baseline["auto_discover_pure_core"], baseline["pure_core_modules"]),
                             (True, ["app.validators"]))
            _write(repo, "app/domain.py", "import socket\n")
            code, out = _arch_check(repo)
            self.assertEqual(code, 1, out)
            self.assertIn("new I/O import in pure-core module app.domain: socket", out)
            (repo / "app" / "domain.py").unlink()
            _write(repo, "app/models.py", "from dataclasses import dataclass\n")
            self.assertEqual(_arch_check(repo)[0], 0)

            path.write_text(json.dumps({**baseline, "auto_discover_pure_core": False}), encoding="utf-8")
            _write(repo, "app/domain.py", "import socket\n")
            self.assertEqual(_arch_check(repo)[0], 0)  # pinned: only app.validators is pure core
            _write(repo, "app/validators.py", "import subprocess\n")
            code, out = _arch_check(repo)
            self.assertEqual(code, 1, out)
            self.assertIn("new I/O import in pure-core module app.validators: subprocess", out)

    def test_baseline_flag_defaults(self):
        from factonio.harness_profiles import compute_python_architecture_baseline

        sources = {"core.py": "import socket\n", "util.py": "import socket\n"}
        auto = compute_python_architecture_baseline(sources)
        self.assertEqual((auto["auto_discover_pure_core"], auto["pure_core_io"]), (True, {"core": ["socket"]}))
        pinned = compute_python_architecture_baseline(sources, pure_core_modules=["util"])
        self.assertEqual((pinned["auto_discover_pure_core"], pinned["pure_core_modules"]), (False, ["util"]))
        both = compute_python_architecture_baseline(sources, pure_core_modules=["util"], auto_discover_pure_core=True)
        self.assertEqual(both["pure_core_modules"], ["core", "util"])
        self.assertEqual(arch_template.analyze(sources, ["util"], False, True), both)


def _health(**meta: Any) -> dict[str, Any]:
    return {"name": "health", "kind": "code_health", "command": "true", **meta}


class TestCodeHealthHookContract(unittest.TestCase):
    def test_metadata_validation_is_fail_closed(self):
        from factonio.harness import validate_hooks

        ok = validate_hooks([_health(max_crap=10, max_clone_percent=0, changed_only=False)])[0]
        self.assertEqual((ok["max_crap"], ok["max_clone_percent"], ok["changed_only"]), (10, 0, False))
        self.assertEqual(validate_hooks([_health(max_crap=2.5, max_clone_percent=100)])[0]["max_crap"], 2.5)
        for bad in ({"max_crap": 0}, {"max_crap": -1}, {"max_crap": True}, {"max_crap": float("nan")},
                    {"max_crap": float("inf")}, {"max_crap": "10"}, {"max_crap": None},
                    {"max_clone_percent": -0.1}, {"max_clone_percent": 100.5}, {"max_clone_percent": False},
                    {"max_clone_percent": float("inf")}, {"max_clone_percent": "5"}, {"changed_only": 1},
                    {"changed_only": "true"}, {"changed_only": None}):
            with self.assertRaises(ValueError, msg=bad):
                validate_hooks([_health(**bad)])
        for kind in ("static_check", "architecture", "visual_diff", "property_test", "custom"):
            for key in ("max_crap", "max_clone_percent", "changed_only"):
                with self.assertRaisesRegex(ValueError, "only allowed on `code_health`"):
                    validate_hooks([{**_health(), "kind": kind, key: True if key == "changed_only" else 5}])

    def test_verify_md_round_trip(self):
        from factonio.harness import effective_hooks_and_phases, render_verify_md, split_sections, validate_hooks

        hooks = validate_hooks([_health(max_crap=7.5, max_clone_percent=3, changed_only=False)])
        md = render_verify_md({"hooks": hooks})
        self.assertIn("[max_crap: `7.5`; max_clone_percent: `3`; changed_only: `false`]", md)
        parsed, _ = effective_hooks_and_phases(None, split_sections(md))
        self.assertEqual(validate_hooks(parsed), hooks)
        bad_md = md.replace("max_crap: `7.5`", "max_crap: `ten`")
        with self.assertRaises(ValueError):
            validate_hooks(effective_hooks_and_phases(None, split_sections(bad_md))[0])

    def test_thresholds_and_base_ref_reach_the_hook_environment(self):
        from factonio.harness import check_harness, run_harness_hooks

        probe = "printf '%s|%s|%s|%s' \"$FACTONIO_MAX_CRAP\" \"$FACTONIO_MAX_CLONE_PERCENT\" " \
                "\"$FACTONIO_CHANGED_ONLY\" \"${FACTONIO_BASE_REF-unset}\""
        with isolated_hermes_home() as home:
            res = run_harness_hooks(home, hooks=[{**_health(max_crap=10, max_clone_percent=5), "command": probe}],
                                    base_ref="origin/main")
            self.assertEqual(res["results"][0]["stdout"], "10|5|1|origin/main")
            env = os.environ.copy()
            env.pop("FACTONIO_BASE_REF", None)
            with mock.patch.dict(os.environ, env, clear=True):
                res = run_harness_hooks(home, hooks=[{**_health(changed_only=False), "command": probe}])
            self.assertEqual(res["results"][0]["stdout"], "||0|unset")
            with self.assertRaises(ValueError):
                run_harness_hooks(home, hooks=[_health()], base_ref="--evil")
            repo = _make_repo(home)
            from factonio.harness import bootstrap_verify_harness

            bootstrap_verify_harness(str(repo), hooks=[{**_health(max_crap=4), "command": probe}])
            base = _commit_all(repo, "harness")
            chk = check_harness(str(repo), run_hooks=True, base_ref=base)
            self.assertTrue(chk["valid"], chk["errors"])
            self.assertEqual(chk["hook_results"]["results"][0]["stdout"], f"4||1|{base}")

    def test_gate_loosening_on_raised_removed_or_rekinded_thresholds(self):
        from factonio.harness import bootstrap_verify_harness, check_harness, detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            bootstrap_verify_harness(str(repo), hooks=[_health(max_crap=10, max_clone_percent=5)])
            _commit_all(repo, "harness")
            path = repo / ".factonio" / "harness.json"
            committed = json.loads(path.read_text(encoding="utf-8"))

            def live(**hook: Any) -> dict[str, Any]:
                path.write_text(json.dumps({**committed, "hooks": [hook]}), encoding="utf-8")
                return detect_harness_gate_loosening(repo)

            for hook in (_health(max_crap=10, max_clone_percent=5), _health(max_crap=8, max_clone_percent=0),
                         _health(max_crap=9.5, max_clone_percent=5, changed_only=False)):
                self.assertEqual(live(**hook)["loosened_code_health_hooks"], [], hook)
            for hook, why in ((_health(max_crap=11, max_clone_percent=5), "raises `max_crap` from 10 to 11"),
                              (_health(max_crap=10, max_clone_percent=7.5), "raises `max_clone_percent` from 5 to 7.5"),
                              (_health(max_clone_percent=5), "removes its committed `max_crap` (10)"),
                              (_health(max_crap=10), "removes its committed `max_clone_percent` (5)"),
                              ({**_health(), "kind": "custom"}, "changes its kind from `code_health` to 'custom'")):
                res = live(**hook)
                self.assertEqual(res["loosened_code_health_hooks"], ["health"], hook)
                self.assertTrue(any(why in f for f in res["findings"]), (why, res["findings"]))
            live(**_health(max_crap=20, max_clone_percent=5))
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["gate_loosening"]["loosened_code_health_hooks"], ["health"])


def _transcript(cmd: str) -> list[dict[str, Any]]:
    return [{"tool": "terminal", "args": {"command": cmd}}]


class TestBlackboxScriptAllowlist(unittest.TestCase):
    ALLOWED = ("python3 holdout/props.py", "python3 holdout/sub/props.py --seed 3",
               "uv run --with hypothesis python3 holdout/props.py",
               "uv run --with hypothesis==6.131.9 python3 holdout/props.py", "node holdout/check.mjs",
               "node holdout/check.js", "node holdout/check.cjs", "python3 $PWD/holdout/props.py",
               "python3 /home/u/.hermes/plugin-data/factonio/runs/t1/holdout/props.py")
    DENIED = ("python3 holdout/../src/app.py", "python3 src/app.py", "python3 holdout/*.py", "python3 holdout/p?.py",
              "python3 ~/holdout/p.py", "python3 holdout/p.py @args", "python3 @holdout/p.py",
              "python3 holdout/p.py ../secret", "python3 -c 'print(1)'", "python3 -m holdout.props",
              "python3 'holdout\\p.py'", "python3 holdout/p.txt", "python3 holdout", "node -e 1",
              "node --eval 1 holdout/x.mjs", "node --import x holdout/x.mjs", "node holdout/x.mjs --require=y",
              "node holdout/x.mjs -r y", "node holdout/x.ts", "node src/app.js", "python3 /tmp/holdout/p.py",
              "/runs/t/holdout/pytest", "/runs/t/holdout/echo hi", "uv run --with ../x python3 holdout/p.py")

    def test_verify_blackbox_may_execute_only_normalized_hidden_scripts(self):
        from factonio.eval_skills import audit_barrier_leaks

        for cmd in self.ALLOWED:
            res = audit_barrier_leaks(_transcript(cmd), phase="verify-blackbox")
            self.assertTrue(res["clean"], (cmd, res["findings"]))
        for cmd in self.DENIED:
            self.assertFalse(audit_barrier_leaks(_transcript(cmd), phase="verify-blackbox")["clean"], cmd)

    def test_holdout_blind_phases_never_run_hidden_scripts(self):
        from factonio.eval_skills import _TRUSTED_BIN_DIRS, audit_barrier_leaks

        self.assertEqual(_TRUSTED_BIN_DIRS, frozenset({"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"}))
        for phase in ("implement", "design", "verify-diff"):
            for cmd in (*self.ALLOWED, *self.DENIED):
                res = audit_barrier_leaks(_transcript(cmd), phase=phase)
                self.assertFalse(res["clean"], (phase, cmd))
            for cmd in self.ALLOWED[:7]:
                rules = {f["rule"] for f in audit_barrier_leaks(_transcript(cmd), phase=phase)["findings"]}
                self.assertEqual(rules, {"holdout_access"}, (phase, cmd))


def _func(src: str) -> Any:
    import ast

    return code_health.functions(ast.parse(src))[0]


DISPATCH = "def f(k):\n" + "".join(
    f"    {'if' if i == 0 else 'elif'} k == {i}:\n        return {i}\n" for i in range(12)) + "    else:\n        return -1\n"


class TestCodeHealthCheckAnalysis(unittest.TestCase):
    def test_complexity_matches_ruff_counting(self):
        src = ("def f(xs):\n    def g():\n        return 1\n    for x in xs:\n        if x and g():\n            pass\n"
               "        elif x:\n            pass\n    try:\n        pass\n    except ValueError:\n        pass\n"
               "    except OSError:\n        pass\n    else:\n        pass\n    while xs:\n        break\n"
               "    match xs:\n        case 1:\n            pass\n        case _:\n            pass\n"
               "    return [y for y in xs if y]\n")
        # 1 + nested def + for + if + elif + 2 handlers + try-else + while + 2 cases (bool ops / comprehensions: 0)
        self.assertEqual(code_health.complexity(_func(src)), 11)

    def test_flat_dispatch_is_the_only_exemption(self):
        report = code_health.analyze_source("m.py", DISPATCH, max_crap=10)
        self.assertEqual(([e["function"] for e in report["exempt"]], report["violations"]), (["f"], []))
        self.assertEqual(report["checked"][0]["complexity"], 13)
        looped = DISPATCH.replace("        return 3\n", "        for _ in k:\n            pass\n        return 3\n")
        nested = DISPATCH.replace("        return 3\n", "        if k:\n            return 3\n")
        mixed = DISPATCH + "    if k:\n        pass\n"
        boolean = DISPATCH.replace("k == 5:", "k == 5 or k == 50:")
        for src in (looped, nested, mixed.replace("    else:\n        return -1\n", "") + "    return 0\n", boolean):
            report = code_health.analyze_source("m.py", src, max_crap=10)
            self.assertEqual([v["function"] for v in report["violations"]], ["f"], src)

    def test_crap_uses_function_coverage_when_measured(self):
        src = "def f(a, b, c):\n    if a:\n        return 1\n    if b:\n        return 2\n    if c:\n        return 3\n    return 4\n"
        statements = [2, 3, 4, 5, 6, 7, 8]
        full = code_health.analyze_source("m.py", src, max_crap=10,
                                          file_cov={"executed_lines": statements, "missing_lines": []})
        self.assertEqual((full["checked"][0]["crap"], full["violations"]), (4.0, []))
        none = code_health.analyze_source("m.py", src, max_crap=10,
                                          file_cov={"executed_lines": [], "missing_lines": statements})
        self.assertEqual(none["checked"][0]["crap"], 20.0)
        self.assertEqual([v["function"] for v in none["violations"]], ["f"])
        self.assertEqual(code_health.analyze_source("m.py", src, max_crap=10)["checked"][0]["crap"], 4.0)
        untouched = code_health.analyze_source("m.py", src, max_crap=1, changed={20})
        self.assertEqual(untouched["checked"], [])

    def test_coverage_json_paths_and_diff_parsing(self):
        with isolated_hermes_home() as home:
            report = home / "coverage.json"
            report.write_text(json.dumps({"files": {"a.py": {"executed_lines": [1]},
                                                    str(home / "b" / "c.py"): {"executed_lines": [2]},
                                                    "/elsewhere/x.py": {}}}), encoding="utf-8")
            loaded = code_health.load_coverage(str(report), home)
            self.assertEqual(sorted(loaded), ["a.py", "b/c.py"])
        diff = ("diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1,0 +2,3 @@\n+a\n@@ -9 +12 @@\n-x\n+y\n"
                "diff --git a/gone.py b/gone.py\n--- a/gone.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-z\n")
        self.assertEqual(code_health.hunk_lines(diff), {2, 3, 4, 12})
        self.assertEqual(code_health.hunk_lines("@@ -1 +0,0 @@\n-z\n"), set())
        self.assertEqual(code_health.jscpd_command(["-x.py"], 5)[-2:], ["--", "-x.py"])
        self.assertEqual(code_health.jscpd_command(["a.py"], 5)[:3], ["npx", "--yes", "jscpd@4.0.5"])
        self.assertIn("--threshold", code_health.jscpd_command(["a.py"], 5))


# CC 13: six `if`s and six loops, so even the static floor (CRAP = CC) exceeds max_crap 10.
COMPLEX = "def busy(a, b, c, d, e, f):\n" + "".join(
    f"    if {v}:\n        a += 1\n    for _ in range(2):\n        b += 1\n" for v in "abcdef") + "    return a\n"


def _run_tool(*argv: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = code_health.main([*argv, "--json", "--no-dry"])
    return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}


class TestCodeHealthCheckCli(unittest.TestCase):
    def test_changed_functions_only_read_only_and_fail_closed(self):
        with isolated_hermes_home() as home:
            repo = _new_repo(home, {"pkg/legacy.py": COMPLEX, "tests/test_big.py": COMPLEX, "README.md": "x\n"})
            _git(repo, "branch", "-M", "main")
            self.assertEqual(_run_tool("--root", str(repo))[0], 0)  # empty diff against HEAD
            _git(repo, "checkout", "-q", "-b", "feature")
            _write(repo, "pkg/legacy.py", COMPLEX + "\n\ndef tiny():\n    return 1\n")
            _write(repo, "tests/test_big.py", COMPLEX + "\n# touched\n")
            _commit_all(repo, "touch")
            status = _git(repo, "status", "--porcelain", "--ignored")
            index = _index_fingerprint(repo)
            code, report = _run_tool("--root", str(repo), "--base", "main")
            self.assertEqual(code, 0, report)
            self.assertEqual([c["function"] for c in report["checked"]], ["tiny"])
            _write(repo, "pkg/new.py", COMPLEX)
            code, report = _run_tool("--root", str(repo), "--base", "main")
            self.assertEqual(code, 1)
            self.assertEqual([(v["path"], v["function"]) for v in report["violations"]], [("pkg/new.py", "busy")])
            self.assertEqual(_run_tool("--root", str(repo), "--all")[0], 1)
            (repo / "pkg" / "new.py").unlink()
            self.assertEqual(_index_fingerprint(repo), index)
            self.assertEqual(_git(repo, "status", "--porcelain", "--ignored"), status)
            self.assertEqual(_run_tool("--root", str(repo), "--base", "no-such-ref")[0], 2)
            with mock.patch.dict(os.environ, {"FACTONIO_BASE_REF": "--output=x"}):
                self.assertEqual(_run_tool("--root", str(repo))[0], 2)
            self.assertEqual(_run_tool("--root", str(home / "not-a-repo"))[0], 2)

    def test_unicode_quoted_and_tab_filenames_stay_in_the_changed_scope(self):
        """Git quotes such paths in ``+++ b/...`` headers; NUL-delimited names keep them in the CRAP / DRY scope."""
        for name in ("café.py", 'my "file".py', "tab\tmod.py"):
            for initial in ({}, {f"pkg/{name}": "x = 1\n"}):  # added, then modified
                with self.subTest(name=name, modified=bool(initial)), isolated_hermes_home() as home:
                    repo = _new_repo(home, {"README.md": "x\n", **initial})
                    _write(repo, f"pkg/{name}", COMPLEX)
                    _commit_all(repo, "complex")
                    changed = _run_tool("--root", str(repo), "--base", "HEAD~1")
                    whole = _run_tool("--root", str(repo), "--all")
                    for code, report in (changed, whole):
                        self.assertEqual(code, 1, report)
                        self.assertEqual([(v["path"], v["function"]) for v in report["violations"]],
                                         [(f"pkg/{name}", "busy")])
                    self.assertEqual(changed[1]["files"], [f"pkg/{name}"])

    def test_environment_configures_the_hook(self):
        with isolated_hermes_home() as home:
            repo = _new_repo(home, {"pkg/m.py": "x = 1\n"})
            _write(repo, "pkg/m.py", COMPLEX)
            env = {"FACTONIO_BASE_REF": "HEAD", "FACTONIO_MAX_CRAP": "100", "FACTONIO_CHANGED_ONLY": "1"}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(_run_tool("--root", str(repo))[0], 0)
            with mock.patch.dict(os.environ, {**env, "FACTONIO_MAX_CRAP": "5"}):
                self.assertEqual(_run_tool("--root", str(repo))[0], 1)

    def test_files_and_skip_dry_target_explicit_files_and_fail_closed(self):
        """Fix round 5: `--files` checks every function of the named files; `--skip-dry` aliases `--no-dry`."""
        with isolated_hermes_home() as home:
            _write(home, "pkg/flat.py", DISPATCH)
            _write(home, "pkg/busy.py", COMPLEX)

            def tool(*argv: str) -> tuple[int, dict[str, Any]]:
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    code = code_health.main([*argv, "--json"])
                return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}

            code, report = tool("--root", str(home), "--files", "pkg/flat.py", "--skip-dry")
            self.assertEqual((code, report["files"], report["base"]), (0, ["pkg/flat.py"], None), report)
            self.assertEqual(([e["function"] for e in report["exempt"]], report["dry"]["ran"]), (["f"], False))
            code, report = tool("--root", str(home), "--files", str(home / "pkg" / "busy.py"), "pkg/flat.py",
                                "--skip-dry")
            self.assertEqual((code, report["files"]), (1, ["pkg/busy.py", "pkg/flat.py"]), report)
            self.assertEqual([(v["path"], v["function"]) for v in report["violations"]], [("pkg/busy.py", "busy")])
            self.assertEqual(tool("--root", str(home), "--files", "pkg/busy.py", "--skip-dry", "--max-crap", "100")[0],
                             0)
            for bad in ("pkg/missing.py", "pkg"):
                self.assertEqual(tool("--root", str(home), "--files", bad, "--skip-dry"), (2, {}), bad)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                code_health.parse_args(["--files"])
            self.assertTrue(code_health.parse_args(["--no-dry"]).no_dry)
            self.assertEqual(code_health.parse_args(["--skip-dry"]).no_dry, True)
            defaults = code_health.parse_args([])
            self.assertEqual((defaults.files, defaults.no_dry, defaults.root), (None, False, "."))
            with mock.patch.object(code_health, "dry_check", return_value={"ran": True, "ok": False, "files": 2}) as dry:
                code, report = tool("--root", str(home), "--files", "pkg/flat.py", "pkg/busy.py", "--max-crap", "100",
                                    "--max-clone-percent", "5")
            self.assertEqual((code, report["dry"]["ok"]), (1, False))
            dry.assert_called_once_with(home.resolve(), ["pkg/busy.py", "pkg/flat.py"], 5.0)

    @unittest.skipUnless(shutil.which("npx"), "the DRY clone check runs npx --yes jscpd@4.0.5")
    def test_dry_clone_check_rejects_duplicated_changed_files(self):
        block = "".join(f"def f{i}(a, b):\n    total = a + b * {i}\n    total = total - {i} + a * b\n"
                        f"    return total if total > {i} else total * 2\n\n\n" for i in range(12))
        with isolated_hermes_home() as home:
            repo = _new_repo(home, {"README.md": "x\n"})
            _write(repo, "pkg/one.py", block)
            _write(repo, "pkg/two.py", block)
            report = code_health.dry_check(repo, ["pkg/one.py", "pkg/two.py"], 5)
            self.assertTrue(report["ran"])
            self.assertFalse(report["ok"], report)
            self.assertTrue(code_health.dry_check(repo, ["pkg/one.py"], 5)["ok"])
            with contextlib.redirect_stdout(io.StringIO()):
                files = ["--root", str(repo), "--max-clone-percent", "5", "--files"]
                self.assertEqual(code_health.main([*files, "pkg/one.py", "pkg/two.py", "--json"]), 1)
                self.assertEqual(code_health.main([*files, "pkg/one.py", "--json"]), 0)
            self.assertEqual(sorted(p.name for p in repo.iterdir()), [".git", "README.md", "pkg"])


class TestArchitectureTemplateCli(unittest.TestCase):
    def test_write_baseline_check_and_json_modes(self):
        with isolated_hermes_home() as home:
            repo = _new_repo(home, LEGACY_PY)
            baseline = home / "baseline.json"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(arch_template.main(["--root", str(repo), "--baseline", str(baseline), "--json"]), 1)
            self.assertIn("new import cycle: pkg.a -> pkg.b", json.loads(out.getvalue())["violations"])
            self.assertEqual(arch_template.main(["--root", str(repo), "--baseline", str(baseline),
                                                 "--write-baseline"]), 0)
            from factonio.harness_profiles import compute_python_architecture_baseline

            from factonio.harness import SKIP_DIRS, _walk_files
            from factonio.harness_profiles import python_source_paths

            # The template's walk and the baseline the harness computes at init scan the same files.
            self.assertEqual(arch_template.SKIP_DIRS, SKIP_DIRS)
            self.assertEqual(arch_template.source_paths(repo), python_source_paths(_walk_files(repo)[0]))
            sources = {p: (repo / p).read_text(encoding="utf-8") for p in arch_template.source_paths(repo)}
            self.assertEqual(json.loads(baseline.read_text(encoding="utf-8")),
                             compute_python_architecture_baseline(sources))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(arch_template.main(["--root", str(repo), "--baseline", str(baseline)]), 0)
            data = json.loads(baseline.read_text(encoding="utf-8"))
            baseline.write_text(json.dumps({**data, "enforce_sdp": True, "sdp_violations": []}), encoding="utf-8")
            # `app.core` (I = 1/3: two dependents) imports `app.volatile` (I = 2/3): an instability inversion.
            _write(repo, "app/a.py", "import app.core\n")
            _write(repo, "app/b.py", "import app.core\n")
            _write(repo, "app/core.py", "import app.volatile\n")
            _write(repo, "app/volatile.py", "import app.x\nimport app.y\n")
            _write(repo, "app/x.py", "")
            _write(repo, "app/y.py", "")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = arch_template.main(["--root", str(repo), "--baseline", str(baseline)])
            self.assertEqual(code, 1)
            self.assertIn("new SDP violation: app.core -> app.volatile", out.getvalue())
            baseline.write_text("[1]", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(arch_template.main(["--root", str(repo), "--baseline", str(baseline)]), 2)
                baseline.write_text("{", encoding="utf-8")
                self.assertEqual(arch_template.main(["--root", str(repo), "--baseline", str(baseline)]), 2)


class TestPhase2SkillContracts(unittest.TestCase):
    def _skill(self, name: str) -> str:
        return (PLUGIN_ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")

    def test_define_requires_core_vs_shell_and_verification_rung(self):
        text = self._skill("define")
        for needle in ("Core vs. Shell (Humble Object)", "Deep-module guardrail", "Verification Rung",
                       "`DB/Schema constraint -> Types -> Architecture -> Code Health -> Use-Case Property Test -> "
                       "Formal Spec`", "Executable boundary scripts", "public CLI / HTTP / use-case boundaries"):
            self.assertIn(needle, text)

    def test_verify_diff_adds_phase2_checks_and_keeps_contracts(self):
        text = self._skill("verify-diff")
        for needle in ("Deterministic Rungs First", "DB/Schema invariants", "No shadow policy in adapters",
                       "Gate & ratchet integrity", "Gate-Integrity Audit", "MUST KILL", "Certainty Ladder", "dropped"):
            self.assertIn(needle, text)

    def test_verify_blackbox_runs_hidden_scripts_and_reports_only_behavior(self):
        text = self._skill("verify-blackbox")
        for needle in ("python3 <script>.py", "uv run --with hypothesis python3 <script>.py", "node <script>.mjs",
                       "any nonzero exit", "never paste the script source"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
