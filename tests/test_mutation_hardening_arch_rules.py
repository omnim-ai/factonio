"""Zero-I/O mutation-hardening tests for the dependency-rule surface of `harness_profiles`: the adopt-first
`architecture_linters` capability rows and the Rust workspace hint on `deps-rust`.

Listed for `src/factonio/harness/profiles.py` in `.factonio/mutation_manifest.json`: the `mutation-core` hook reruns
this module once per injected mutant, so it stays pure in-memory (stdlib `unittest` + `factonio` pure modules only).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any, Optional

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


if __name__ == "__main__":
    unittest.main()
