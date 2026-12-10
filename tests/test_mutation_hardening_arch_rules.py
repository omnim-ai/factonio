"""Zero-I/O mutation-hardening tests for the dependency-rule surface of `harness_profiles`: the adopt-first
`architecture_linters` capability rows, the Rust workspace hint on `deps-rust` and the SARIF-reporting `architecture` /
`architecture-js` starter hooks.

Listed for `src/factonio/harness/profiles.py` in `.factonio/mutation_manifest.json`: the `mutation-core` hook reruns
this module once per injected mutant, so it stays pure in-memory (stdlib `unittest` + `factonio` pure modules only).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from factonio.harness import profiles as hp  # noqa: E402

# (name, stack, binary, command, patterns, deps, installs) of every adopt-first architecture linter row.
ARCH_LINTER_ROWS: tuple[tuple[str, str, str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    ("go-arch-lint", "go", "go-arch-lint", "go-arch-lint check", (".go-arch-lint.yml", ".go-arch-lint.yaml"), (), ()),
    ("cargo-modules", "rust", "cargo-modules", "cargo modules dependencies --lib --acyclic", (), (), ()),
    ("netarchtest", "dotnet", "dotnet", "dotnet test", (), (), ()),
    ("archunitnet", "dotnet", "dotnet", "dotnet test", (), (), ()),
    ("deptrac", "php", "deptrac", "vendor/bin/deptrac analyse", ("deptrac.yaml", "deptrac.yml", "depfile.yaml"),
     ("qossmic/deptrac", "qossmic/deptrac-shim", "deptrac/deptrac"), ("vendor/bin/deptrac",)),
    ("phpat", "php", "phpstan", "vendor/bin/phpstan analyse", (), ("phpat/phpat",), ("vendor/bin/phpstan",)),
    ("packwerk", "ruby", "packwerk", "bundle exec packwerk check", ("packwerk.yml",), (), ()),
    ("boundary", "elixir", "mix", "mix compile --warnings-as-errors", (), (), ()),
)
# Probe evidence: (name, manifests that configure it, manifests that must not).
PROBES: tuple[tuple[str, dict[str, Any], dict[str, Any]], ...] = (
    ("netarchtest", {"dotnet_proj": '<PackageReference Include="netarchtest.rules" />'},
     {"dotnet_proj": '<PackageReference Include="NetArchTest.Rulesx" />', "gemfile": "NetArchTest.Rules"}),
    ("archunitnet", {"dotnet_proj": '<PackageReference Include="TngTech.ArchUnitNET" />'},
     {"dotnet_proj": '<PackageReference Include="TngTech.ArchUnitNETx" />', "mix_exs": "TngTech.ArchUnitNET"}),
    ("packwerk", {"gemfile": 'gem "Packwerk"'}, {"gemfile": 'gem "rails"', "mix_exs": "packwerk"}),
    ("boundary", {"mix_exs": "{:boundary, \"~> 0.10\"}"},
     {"mix_exs": "{:boundaryx, \"~> 1\"} boundary", "gemfile": ":boundary"}),
)


def _spec(name: str) -> hp.CapabilitySpec:
    (spec,) = (s for s in hp.CAPABILITY_SPECS if s.category == "architecture_linters" and s.name == name)
    return spec


def _which_none(_binary: str) -> Optional[str]:
    return None


class TestArchitectureLinterRowsHardening(unittest.TestCase):
    def test_rows_are_exact_and_probe_only_where_declared(self) -> None:
        for name, stack, binary, command, patterns, deps, installs in ARCH_LINTER_ROWS:
            with self.subTest(tool=name):
                spec = _spec(name)
                self.assertEqual((spec.stack, spec.binary, spec.command, spec.patterns, spec.deps, spec.installs,
                                  spec.gradle_task), (stack, binary, command, patterns, deps, installs, None))
                self.assertEqual(spec.probe is not None, name in {p[0] for p in PROBES})
        self.assertTrue({"vendor/bin/deptrac", "vendor/bin/phpstan"} <= set(hp.LOCAL_INSTALL_PATHS))

    def test_probes_match_only_their_manifest_evidence(self) -> None:
        for name, positive, negative in PROBES:
            probe = _spec(name).probe
            assert probe is not None
            with self.subTest(tool=name):
                self.assertTrue(probe(positive))
                self.assertFalse(probe(negative))
                self.assertFalse(probe({}))

    def test_detection_lists_evidence_and_local_installs_without_path_adoption(self) -> None:
        caps = hp.detect_capabilities({"deptrac.yaml", "src/App.php"}, manifests={}, stack_profiles=["php"],
                                      which=_which_none, local_installs=("vendor/bin/phpstan",))
        self.assertEqual([(e["name"], e["configured"], e["installed"], e["paths"])
                          for e in caps["architecture_linters"]],
                         [("deptrac", True, False, ["deptrac.yaml"]), ("phpat", False, True, [])])
        go = hp.detect_capabilities({".go-arch-lint.yaml"}, manifests={}, stack_profiles=["go"], which=_which_none)
        self.assertEqual([e["name"] for e in go["architecture_linters"]], ["go-arch-lint"])
        self.assertEqual(hp.toolkit_metadata({"stack_profiles": ["go"], "capabilities": go})["go"]["adopted"],
                         ["go-arch-lint"])
        rust = hp.detect_capabilities(set(), manifests={}, stack_profiles=["rust"],
                                      which=lambda b: "/bin/x" if b == "cargo-modules" else None)
        self.assertEqual(rust["architecture_linters"], [{
            "name": "cargo-modules", "stack": "rust", "configured": False, "installed": True,
            "command": "cargo modules dependencies --lib --acyclic", "paths": []}])
        self.assertNotIn("adopted", hp.toolkit_metadata({"stack_profiles": ["rust"], "capabilities": rust})["rust"])


class TestRustWorkspaceHintHardening(unittest.TestCase):
    TEXTS = {"crap_check.py": "C", "clippy.toml": "K", "deny.toml": "D"}
    BASE = "cargo-deny bans, licenses and sources (crate-boundary wrappers in deny.toml)."

    def _deps(self, *configured: str) -> dict[str, Any]:
        entries = [{"name": n, "configured": True, "installed": True} for n in configured]
        hooks, _ = hp._rust_hooks({"capabilities": {"architecture_linters": entries}}, self.TEXTS)
        (deps,) = (h for h in hooks if h["name"] == "deps-rust")
        return deps

    def test_workspace_appends_one_fixed_sentence_and_keeps_the_command(self) -> None:
        plain, workspace = self._deps(), self._deps("rust-workspace")
        self.assertEqual((plain["description"], workspace["description"]), (self.BASE, self.BASE + hp.RUST_WORKSPACE_HINT))
        self.assertEqual(hp.RUST_WORKSPACE_HINT,
                         " Cargo workspace: ban member-crate edges with the commented workspace recipe"
                         " (`deny = [{ crate, wrappers }]`) in the deny.toml starter.")
        self.assertEqual(workspace["command"], plain["command"])
        self.assertEqual(workspace["command"], "cargo deny --config .factonio/deny.toml check bans licenses sources")
        adopted = self._deps("rust-workspace", "cargo-deny")
        self.assertEqual(adopted["command"], "cargo deny check bans licenses sources")
        self.assertTrue(adopted["description"].startswith(self.BASE + hp.RUST_WORKSPACE_HINT + " Configured"))


PY_SARIF = "build/factonio/architecture-python.sarif"
PY_ARCH_DESC = ("Ratcheted ADP (no new cycles) + Pure Core (no new I/O imports) + optional layers / forbidden edges vs "
                "architecture_baseline.json, which may only shrink vs FACTONIO_BASE_REF (SARIF report).")
JS_TEXTS = {n: f"<{n}>" for n in hp.JS_STARTERS}
MK, RAW, JS_SARIF = "mkdir -p build/factonio && ", "build/factonio/depcruise.json", "build/factonio/architecture-js.sarif"
CONVERT = f" > {RAW} && python3 .factonio/depcruise_to_sarif.py {RAW} {JS_SARIF}"
JS_ARCH_DESC = "dependency-cruiser rules (ratcheted by the known-violations baseline)."
READY_NOTE = " Configured and installed here: make it required once it passes on this repository."


def _cruiser(**cap: Any) -> dict[str, Any]:
    return {"name": "dependency-cruiser", "configured": True, "installed": True, **cap}


class TestArchitectureSarifWiringHardening(unittest.TestCase):
    def test_python_planned_architecture_hook_is_required_and_reports_sarif(self) -> None:
        self.assertEqual((hp.ARCHITECTURE_SARIF, hp.ARCHITECTURE_COMMAND), (
            PY_SARIF, f"mkdir -p build/factonio && python3 .factonio/architecture_check.py --sarif {PY_SARIF}"))
        hooks, planned = hp._python_hooks({}, set(), {}, "T", {"crap_check.py": "C"})
        self.assertEqual(hooks[0], {"name": "architecture", "kind": "architecture", "command": hp.ARCHITECTURE_COMMAND,
                                    "optional": False, "description": PY_ARCH_DESC,
                                    "report": {"parser": "sarif", "path": PY_SARIF}})
        self.assertEqual(planned[hp.ARCHITECTURE_CHECK], "T")
        own, own_planned = hp._python_hooks({}, {hp.ARCHITECTURE_TEST}, {}, None, {"crap_check.py": "C"})
        self.assertEqual(own[0], {"name": "architecture", "kind": "architecture", "optional": False,
                                  "command": "python3 -m unittest tests/test_architecture_invariants.py -v",
                                  "description": "Repository architecture invariants test."})
        self.assertNotIn(hp.ARCHITECTURE_CHECK, own_planned)

    def test_reports_are_omitted_when_the_sarif_parser_is_unregistered(self) -> None:
        with mock.patch.object(hp.REPORT_PARSER_REGISTRY, "has", return_value=False):
            hooks, _ = hp._python_hooks({}, set(), {}, "T", {"crap_check.py": "C"})
            arch = hp._js_arch_hook({}, set(), {}, JS_TEXTS)
        self.assertNotIn("report", hooks[0])
        self.assertNotIn("report", arch)
        self.assertEqual(hooks[0]["command"], hp.ARCHITECTURE_COMMAND)

    def test_js_starters_register_the_converter(self) -> None:
        self.assertEqual(hp.JS_STARTERS, ("crap_check.py", "baseline_ratchet.py", "oxlintrc.json",
                                          "oxlint-complexity.json", "dependency-cruiser.cjs",
                                          "dependency-cruiser-known-violations.json", "depcruise_to_sarif.py"))
        self.assertIs(hp.STACK_STARTERS["js_ts"], hp.JS_STARTERS)

    def test_js_starter_branch_converts_json_to_sarif_then_ratchets(self) -> None:
        planned: dict[str, str] = {}
        arch = hp._js_arch_hook(_cruiser(paths=[]), {"lib/a.js", "x/src/b.js"}, planned, JS_TEXTS)
        known = ".factonio/dependency-cruiser-known-violations.json"
        self.assertEqual(arch, {
            "name": "architecture-js", "kind": "architecture", "optional": True, "description": JS_ARCH_DESC,
            "command": f"{MK}npx --no-install depcruise --config .factonio/dependency-cruiser.cjs --ignore-known "
                       f"{known} --output-type json .{CONVERT} && python3 .factonio/baseline_ratchet.py {known}",
            "report": {"parser": "sarif", "path": JS_SARIF}})
        self.assertEqual(planned, {f".factonio/{n}": f"<{n}>" for n in (
            "dependency-cruiser.cjs", "dependency-cruiser-known-violations.json", "depcruise_to_sarif.py",
            "baseline_ratchet.py")})
        src = hp._js_arch_hook({}, {"src/a.ts"}, {}, JS_TEXTS)
        self.assertIn(f"--output-type json src{CONVERT} && python3 ", src["command"])

    def test_js_adopted_branch_keeps_the_rules_file_and_optional_ratchet(self) -> None:
        cfg = ".dependency-cruiser.cjs"
        planned: dict[str, str] = {}
        ratcheted = hp._js_arch_hook(_cruiser(paths=[cfg, "other.cjs"]), {hp.KNOWN_VIOLATIONS, "src/a.js"}, planned,
                                     JS_TEXTS)
        self.assertEqual(ratcheted["command"], f"{MK}npx --no-install depcruise --config {cfg} --ignore-known "
                         f"{hp.KNOWN_VIOLATIONS} --output-type json src{CONVERT} && python3 "
                         f".factonio/baseline_ratchet.py {hp.KNOWN_VIOLATIONS}")
        self.assertEqual(sorted(planned), [".factonio/baseline_ratchet.py", ".factonio/depcruise_to_sarif.py"])
        self.assertEqual((ratcheted["optional"], ratcheted["description"], ratcheted["report"]),
                         (True, JS_ARCH_DESC + READY_NOTE, {"parser": "sarif", "path": JS_SARIF}))
        planned = {}
        plain = hp._js_arch_hook(_cruiser(paths=[cfg], installed=False), {"src/a.js"}, planned, JS_TEXTS)
        self.assertEqual(plain["command"], f"{MK}npx --no-install depcruise --config {cfg} --output-type json src"
                         f"{CONVERT}")
        self.assertEqual((list(planned), plain["description"]), ([".factonio/depcruise_to_sarif.py"], JS_ARCH_DESC))
        with self.assertRaisesRegex(ValueError, r"templates/depcruise_to_sarif\.py is required"):
            hp._js_arch_hook(_cruiser(paths=[cfg]), set(), {}, {})

    def test_js_hooks_place_the_architecture_hook_and_its_starters(self) -> None:
        hooks, planned = hp._js_hooks({}, {"src/a.ts"}, JS_TEXTS)
        self.assertEqual(hooks[4], hp._js_arch_hook({}, {"src/a.ts"}, {}, JS_TEXTS))
        self.assertEqual(planned, {f".factonio/{n}": f"<{n}>" for n in hp.JS_STARTERS})


if __name__ == "__main__":
    unittest.main()
