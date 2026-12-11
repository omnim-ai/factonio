"""Python architecture checker template (`.factonio/architecture_check.py`): `layers` / `module_layers` /
`fail_on_unmapped` / `forbidden_edges` rules, their baselined violation arrays, fail-closed rule validation,
rule-preserving `--write-baseline`, the `--base` shrink-only ratchet (real temp git repos) and `--sarif` output
(checked with the `sarif` Report Parser and `reports.gate_report`), over real temp source trees.

Also the Go / Rust graph checker template (`.factonio/architecture_graph_check.py`) over stubbed `go list` /
`cargo metadata` output (and a real `go list` / `cargo metadata` when the toolchain runs), the pure
`harness.arch_starter` kit and the non-clobbering `prove.scaffold_arch_starter` writer."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.sarif import SarifReportParser
from factonio.foundation.registries import validate_report_config
from factonio.harness import arch_starter as starter
from factonio.harness import prove, reports
from factonio.harness.profiles import compute_python_architecture_baseline
from factonio.harness.schema import validate_hooks


def _load() -> types.ModuleType:
    path = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates" / "python_architecture_invariants.py"
    spec = importlib.util.spec_from_file_location("_arch_rules_template", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


arch = _load()

SOURCES = {
    "app/__init__.py": "",
    "app/domain/__init__.py": "",
    "app/domain/model.py": "import json\n\n\ndef lazy():\n    import app.adapters.db\n",
    "app/domain/rules.py": "from app.domain import model\n",
    "app/adapters/__init__.py": "",
    "app/adapters/db.py": "import sqlite3\nfrom app.domain import model\nimport app.domain.rules\n",
    "app/adapters/web.py": "import app.adapters.db\nimport app.cli\n",
    "app/cli.py": "",
}
LAYERS = {"layers": ["domain", "adapters"], "module_layers": {"app.domain": "domain", "app.adapters": "adapters"}}


class _Repo:
    def __init__(self, test: unittest.TestCase, sources: dict[str, str]) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="arch-rules-")
        test.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.baseline = self.root / "baseline.json"
        for rel, text in sources.items():
            self.write(rel, text)

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def set_baseline(self, data: Any) -> None:
        self.baseline.write_text(json.dumps(data), encoding="utf-8")

    def run(self, *extra: str, base_env: Optional[str] = None) -> tuple[int, str, str]:
        """Runs the CLI with ``FACTONIO_BASE_REF`` unset (or set to ``base_env``) so the caller's env never leaks."""
        env = {k: v for k, v in os.environ.items() if k != "FACTONIO_BASE_REF"}
        env.update({} if base_env is None else {"FACTONIO_BASE_REF": base_env})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = arch.main(["--root", str(self.root), "--baseline", str(self.baseline), *extra])
        return code, out.getvalue(), err.getvalue()

    def recorded(self) -> dict[str, Any]:
        self.run("--write-baseline")
        return json.loads(self.baseline.read_text(encoding="utf-8"))


class TestRuleFreeBaselineCompatibility(unittest.TestCase):
    def test_rule_free_baseline_output_is_unchanged(self):
        repo = _Repo(self, SOURCES)
        data = repo.recorded()
        sources = {p: (repo.root / p).read_text(encoding="utf-8") for p in arch.source_paths(repo.root)}
        self.assertEqual(data, compute_python_architecture_baseline(sources))
        self.assertEqual(data, arch.analyze(sources))
        self.assertFalse({"layer_violations", "forbidden_edge_violations", *arch.RULE_KEYS} & set(data))
        code, out, err = repo.run("--json")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"ok": True, "violations": [], "current": data})

    def test_scan_records_first_import_lines_for_edges_and_io(self):
        scanned = arch.scan_sources({"a.py": "import os\n\ndef f():\n    import b\nimport b\nimport socket\n",
                                     "b.py": "import socket\nimport socket\n", "c.py": "def ("})
        self.assertEqual(scanned.edge_sites, {("a", "b"): ("a.py", 4)})
        self.assertEqual(scanned.io_sites, {("a", "socket"): ("a.py", 6), ("b", "socket"): ("b.py", 1)})
        self.assertEqual(scanned.paths, {"a": "a.py", "b": "b.py", "c": "c.py"})
        self.assertEqual(scanned.graph, {"a": {"b"}, "b": set(), "c": set()})


class TestLayerRules(unittest.TestCase):
    def test_upward_imports_fail_including_lazy_ones(self):
        repo = _Repo(self, SOURCES)
        repo.set_baseline({**repo.recorded(), **LAYERS})
        code, out, _ = repo.run()
        self.assertEqual(code, 1, out)
        self.assertEqual(out.splitlines(), [
            "new layer violation: app.domain.model (layer domain) imports app.adapters.db (higher layer adapters)"])

    def test_same_layer_downward_and_unmapped_edges_pass(self):
        repo = _Repo(self, {k: v for k, v in SOURCES.items() if k != "app/domain/model.py"})
        repo.write("app/domain/model.py", "import app.cli\n")
        repo.set_baseline({**repo.recorded(), **LAYERS})
        self.assertEqual(repo.run(), (0, "architecture_check: no new violations\n", ""))

    def test_longest_module_layers_key_wins(self):
        rules = arch.parse_rules({"layers": ["core", "app"], "module_layers": {"pkg": "app", "pkg.core": "core"}})
        self.assertEqual(arch.layer_of("pkg.core.x", rules.module_layers), "core")
        self.assertEqual(arch.layer_of("pkg.corex", rules.module_layers), "app")
        self.assertIsNone(arch.layer_of("pk", rules.module_layers))
        graph = {"pkg.core.x": {"pkg.web"}, "pkg.web": {"pkg.core.x"}}
        found = arch.rule_violations(graph, rules)
        self.assertEqual([(a, b) for a, b, _ in found["layer_violations"]], [("pkg.core.x", "pkg.web")])

    def test_fail_on_unmapped_reports_every_unmapped_module(self):
        repo = _Repo(self, {k: v for k, v in SOURCES.items() if k != "app/domain/model.py"})
        repo.set_baseline({**repo.recorded(), **LAYERS, "fail_on_unmapped": True})
        code, out, _ = repo.run()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), ["new unmapped module: app matches no module_layers entry",
                                            "new unmapped module: app.cli matches no module_layers entry"])


class TestForbiddenEdges(unittest.TestCase):
    def test_prefix_and_glob_patterns_with_reason(self):
        rules = arch.parse_rules({"forbidden_edges": [
            {"from": "app.domain", "to": "app.adapters", "reason": "domain stays pure"},
            {"from": "app.*.web", "to": "app.cl?"}]})
        graph = {"app.domain.model": {"app.adapters.db"}, "app.adapters.web": {"app.cli", "app.adapters.db"},
                 "app.domainx": {"app.adapters"}, "app.adapters.db": set(), "app.cli": set(), "app.adapters": set()}
        found = arch.rule_violations(graph, rules)
        self.assertEqual(list(found), ["forbidden_edge_violations"])
        self.assertEqual([m for _, _, m in found["forbidden_edge_violations"]], [
            "forbidden edge: app.adapters.web -> app.cli (rule app.*.web -> app.cl?)",
            "forbidden edge: app.domain.model -> app.adapters.db (rule app.domain -> app.adapters): domain stays pure"])

    def test_cli_reports_new_forbidden_edges(self):
        repo = _Repo(self, SOURCES)
        rule = {"from": "app.adapters.web", "to": "app.cli", "reason": "web must not reach the CLI"}
        repo.set_baseline({**repo.recorded(), "forbidden_edges": [rule]})
        code, out, _ = repo.run("--json")
        self.assertEqual(code, 1)
        report = json.loads(out)
        self.assertEqual(report["violations"], ["new forbidden edge: app.adapters.web -> app.cli (rule app.adapters.web"
                                                " -> app.cli): web must not reach the CLI"])
        self.assertEqual(report["current"]["forbidden_edge_violations"], [["app.adapters.web", "app.cli"]])
        self.assertNotIn("layer_violations", report["current"])


class TestIncrementalAdoption(unittest.TestCase):
    def test_write_baseline_records_violations_and_preserves_rules_verbatim(self):
        repo = _Repo(self, SOURCES)
        rules = {**LAYERS, "fail_on_unmapped": True,
                 "forbidden_edges": [{"from": "app.adapters.web", "to": "app.cli"}]}
        repo.set_baseline({**repo.recorded(), **rules, "enforce_sdp": False})
        data = repo.recorded()
        self.assertEqual({k: data[k] for k in rules}, rules)
        self.assertEqual(data["layer_violations"], [["app", None], ["app.cli", None],
                                                    ["app.domain.model", "app.adapters.db"]])
        self.assertEqual(data["forbidden_edge_violations"], [["app.adapters.web", "app.cli"]])
        self.assertTrue(repo.baseline.read_text(encoding="utf-8").endswith("}\n"))
        self.assertEqual(repo.run()[0], 0)
        repo.write("app/domain/extra.py", "import app.adapters.web\n")
        code, out, _ = repo.run()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), ["new layer violation: app.domain.extra (layer domain) imports "
                                            "app.adapters.web (higher layer adapters)"])

    def test_violation_arrays_recorded_only_for_declared_rules(self):
        repo = _Repo(self, SOURCES)
        repo.set_baseline({"forbidden_edges": [], "layer_violations": [["x", None]]})
        data = repo.recorded()
        self.assertEqual((data["forbidden_edges"], data["forbidden_edge_violations"]), ([], []))
        self.assertNotIn("layer_violations", data)


class TestFailClosedRules(unittest.TestCase):
    BAD = [
        ({"layers": "domain"}, "layers must be a list"),
        ({"layers": None}, "layers must be a list"),
        ({"layers": ["a", "a"]}, "unique"),
        ({"layers": ["a", ""]}, "non-empty"),
        ({"layers": ["a", "  "]}, "non-empty"),
        ({"layers": ["a", 1]}, "non-empty"),
        ({"module_layers": {"x": "a"}}, "module_layers requires layers"),
        ({"layers": ["a"], "module_layers": ["x"]}, "module_layers must be an object"),
        ({"layers": ["a"], "module_layers": {"x": "b"}}, "unknown layer 'b'"),
        ({"layers": ["a"], "module_layers": {"x.*": "a"}}, "without \\*\\?\\["),
        ({"layers": ["a"], "module_layers": {"x[1]": "a"}}, "without"),
        ({"layers": ["a"], "module_layers": {"": "a"}}, "without"),
        ({"layers": ["a"], "fail_on_unmapped": "yes"}, "fail_on_unmapped must be true or false"),
        ({"layers": ["a"], "fail_on_unmapped": None}, "fail_on_unmapped must be"),
        ({"fail_on_unmapped": True}, "fail_on_unmapped requires layers"),
        ({"forbidden_edges": {"from": "a", "to": "b"}}, "forbidden_edges must be a list"),
        ({"forbidden_edges": ["a->b"]}, "forbidden_edges\\[0\\] must be an object"),
        ({"forbidden_edges": [{"from": "a", "to": "b", "why": "x"}]}, "only from, to"),
        ({"forbidden_edges": [{"from": "a"}]}, "forbidden_edges\\[0\\] needs non-empty"),
        ({"forbidden_edges": [{"from": "a", "to": ""}]}, "needs non-empty"),
        ({"forbidden_edges": [{"from": "a", "to": "b\x00"}]}, "needs non-empty"),
        ({"forbidden_edges": [{"from": "a", "to": "b", "reason": 3}]}, "string reason"),
        ({"layer_violations": None}, "layer_violations must be a list"),
        ({"layer_violations": [["a"]]}, "layer_violations must be"),
        ({"layer_violations": [[None, "a"]]}, "layer_violations must be"),
        ({"forbidden_edge_violations": [["a", None]]}, "forbidden_edge_violations must be"),
        ({"forbidden_edge_violations": "a"}, "forbidden_edge_violations must be"),
    ]

    def test_malformed_rules_raise(self):
        for bad, pattern in self.BAD:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, pattern):
                arch.parse_rules(bad)

    def test_malformed_rules_exit_2_without_writing(self):
        repo = _Repo(self, SOURCES)
        for bad, _ in self.BAD:
            for extra in ((), ("--write-baseline",), ("--json",)):
                with self.subTest(bad=bad, extra=extra):
                    repo.set_baseline(bad)
                    code, out, err = repo.run(*extra)
                    self.assertEqual((code, out), (2, ""))
                    self.assertTrue(err.startswith("architecture_check: "), err)
                    self.assertEqual(json.loads(repo.baseline.read_text(encoding="utf-8")), bad)

    def test_valid_rules_parse(self):
        rules = arch.parse_rules({"layers": [], "forbidden_edges": [], "layer_violations": [["a", None], ["a", "b"]],
                                  "forbidden_edge_violations": [["a", "b"]]})
        self.assertEqual((rules.layers, rules.module_layers, rules.fail_on_unmapped, rules.forbidden_edges),
                         ((), {}, False, ()))
        self.assertEqual(rules.allowed, {"layer_violations": frozenset({("a", None), ("a", "b")}),
                                         "forbidden_edge_violations": frozenset({("a", "b")})})
        self.assertEqual(arch.parse_rules({"layers": ["a"], "fail_on_unmapped": False}).fail_on_unmapped, False)
        empty = arch.parse_rules({})
        self.assertEqual((empty.layers, empty.forbidden_edges), (None, None))
        self.assertEqual(arch.rule_violations({"a": {"b"}, "b": set()}, empty), {})


class _GitRepo(_Repo):
    """A committed source tree with the baseline at ``baseline.json`` (``HEAD`` is the ratchet base)."""

    def __init__(self, test: unittest.TestCase, sources: dict[str, str], baseline: Any = None) -> None:
        super().__init__(test, sources)
        _git(self.root, "init", "-q")
        if baseline is not None:
            self.set_baseline(baseline)
        _commit_all(self.root, "base")

    def sarif(self, *extra: str) -> tuple[int, str, Optional[dict[str, Any]]]:
        code, out, err = self.run("--sarif", str(self.root / "out.sarif"), *extra)
        path = self.root / "out.sarif"
        return code, out + err, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


RECORDED: dict[str, Any] = {
    "schema_version": 1, "cycles": [["a", "b", "c"]], "auto_discover_pure_core": True,
    "pure_core_modules": ["app.domain", "app.core.x"], "pure_core_io": {"app.domain": ["socket"]},
    "enforce_sdp": True, "sdp_violations": [["a", "b"]], "layers": ["low", "mid", "high"],
    "module_layers": {"app.domain": "low", "app.web": "high"}, "fail_on_unmapped": True,
    "forbidden_edges": [{"from": "app.domain", "to": "app.web", "reason": "pure"}],
    "layer_violations": [["app.x", None]], "forbidden_edge_violations": [["app.domain.m", "app.web"]],
}
MODULES = {"a", "b", "c", "app.domain", "app.core.x", "app.core.y", "app.web"}


class TestRatchetCore(unittest.TestCase):
    GROWTH = [
        ({"cycles": [["a", "b", "d"]]}, "cycles grew: a -> b -> d"),
        ({"pure_core_io": {"app.domain": ["socket", "ssl"]}}, "pure_core_io grew: app.domain: ssl"),
        ({"pure_core_io": {"app.core.x": ["socket"]}}, "pure_core_io grew: app.core.x: socket"),
        ({"sdp_violations": [["a", "b"], ["b", "c"]]}, 'sdp_violations grew: ["b", "c"]'),
        ({"layer_violations": [["app.x", None], ["app.y", None]]}, 'layer_violations grew: ["app.y", null]'),
        ({"forbidden_edge_violations": [["app.domain.m", "app.web"], ["app.domain.n", "app.web"]]},
         'forbidden_edge_violations grew: ["app.domain.n", "app.web"]'),
    ]
    WEAKENING = [
        ({"enforce_sdp": False}, "enforce_sdp weakened from true to false"),
        ({"fail_on_unmapped": False}, "fail_on_unmapped weakened from true to false"),
        ({"auto_discover_pure_core": False}, "auto_discover_pure_core turned off, dropping covered module app.core.y"),
        ({"pure_core_modules": ["app.domain"]}, "pure_core_modules dropped app.core.x, which still exists"),
        ({"layers": ["low", "high"]}, 'layers dropped or reordered: ["low", "mid", "high"] -> ["low", "high"]'),
        ({"layers": ["mid", "low", "high"]}, "layers dropped or reordered"),
        ({"module_layers": {"app.domain": "low"}}, "module_layers entry app.web removed or re-pointed from high"),
        ({"module_layers": {"app.domain": "mid", "app.web": "high"}}, "module_layers entry app.domain removed"),
        ({"forbidden_edges": [{"from": "app.domain", "to": "app.web"}]},
         'forbidden_edges rule removed: {"from": "app.domain", "reason": "pure", "to": "app.web"}'),
    ]

    def test_unchanged_shrunk_or_strengthened_baseline_passes(self):
        self.assertEqual(arch.ratchet_failures(RECORDED, RECORDED, MODULES), [])
        shrunk = {**RECORDED, "cycles": [["a", "b"]], "pure_core_io": {}, "sdp_violations": [], "layer_violations": [],
                  "forbidden_edge_violations": [], "layers": ["base", "low", "mid", "top", "high"],
                  "module_layers": {**RECORDED["module_layers"], "app.core": "mid"},
                  "forbidden_edges": [*RECORDED["forbidden_edges"], {"from": "a", "to": "b"}],
                  "pure_core_modules": ["app.domain", "app.core.x", "app.core.y"]}
        self.assertEqual(arch.ratchet_failures(RECORDED, shrunk, MODULES), [])
        gone = {**RECORDED, "pure_core_modules": ["app.domain"]}
        self.assertEqual(arch.ratchet_failures(RECORDED, gone, MODULES - {"app.core.x"}), [])
        pinned = {**RECORDED, "auto_discover_pure_core": False, "pure_core_modules": sorted(MODULES & {
            "app.domain", "app.core.x", "app.core.y"})}
        self.assertEqual(arch.ratchet_failures(RECORDED, pinned, MODULES), [])

    def test_growth_and_weakening_each_fail(self):
        for change, message in self.GROWTH + self.WEAKENING:
            with self.subTest(change=change):
                failures = arch.ratchet_failures(RECORDED, {**RECORDED, **change}, MODULES)
                self.assertEqual(len(failures), 1, failures)
                self.assertTrue(failures[0].startswith(f"baseline ratchet: {message}"), failures)

    def test_absent_base_passes_and_deleted_live_fails(self):
        self.assertEqual(arch.ratchet_failures(None, RECORDED, MODULES), [])
        self.assertEqual(arch.ratchet_failures(None, None, MODULES), [])
        self.assertEqual(arch.ratchet_failures(RECORDED, None, MODULES),
                         ["baseline ratchet: the live baseline was deleted"])
        removed = {k: v for k, v in RECORDED.items() if k not in ("layers", "module_layers", "fail_on_unmapped")}
        self.assertEqual(len(arch.ratchet_failures(RECORDED, removed, MODULES)), 4)

    def test_parse_baseline_fails_closed(self):
        for text, pattern in [("{", "not valid JSON"), ("[]", "must be a JSON object"), ('{"a": NaN}', "NaN"),
                              ('{"cycles": [[1]]}', "cycles must be"), ('{"cycles": null}', "cycles must be"),
                              ('{"pure_core_io": {"m": "socket"}}', "pure_core_io must"),
                              ('{"pure_core_modules": [""]}', "pure_core_modules must"),
                              ('{"sdp_violations": [["a"]]}', "sdp_violations must"), ('{"layers": 1}', "layers")]:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, f"^label.*{pattern}"):
                arch.parse_baseline(text, "label")
        self.assertEqual(arch.parse_baseline(json.dumps(RECORDED), "label"), RECORDED)


class TestRatchetCli(unittest.TestCase):
    def setUp(self):
        self.repo = _GitRepo(self, SOURCES, {})
        self.repo.recorded()
        _commit_all(self.repo.root, "baseline")
        self.data = json.loads(self.repo.baseline.read_text(encoding="utf-8"))
        self.grown = {**self.data, "cycles": [*self.data["cycles"], ["x", "y"]]}

    def test_skipped_without_base_and_with_no_base(self):
        self.repo.set_baseline(self.grown)
        self.assertEqual(self.repo.run()[0], 0)
        self.assertEqual(self.repo.run("--no-base", base_env="HEAD")[0], 0)
        self.assertEqual(self.repo.run("--no-base", "--base", "HEAD")[0], 0)
        self.assertEqual(self.repo.run(base_env="")[0], 0)

    def test_env_default_and_explicit_base_detect_growth(self):
        self.repo.set_baseline(self.grown)
        expected = (1, "baseline ratchet: cycles grew: x -> y\n", "")
        self.assertEqual(self.repo.run(base_env="HEAD"), expected)
        self.assertEqual(self.repo.run("--base", "HEAD"), expected)
        code, out, _ = self.repo.run("--base", "HEAD", "--json")
        self.assertEqual((code, json.loads(out)["violations"]), (1, ["baseline ratchet: cycles grew: x -> y"]))

    def test_unchanged_new_and_merge_base_baselines_pass(self):
        self.assertEqual(self.repo.run("--base", "HEAD"), (0, "architecture_check: no new violations\n", ""))
        _git(self.repo.root, "rm", "-q", "baseline.json")
        _commit_all(self.repo.root, "drop")
        self.repo.set_baseline(self.grown)
        self.assertEqual(self.repo.run("--base", "HEAD")[0], 0, "absent at the merge-base: a new baseline")
        self.repo.baseline.unlink()
        _git(self.repo.root, "checkout", "-q", "-b", "feature", "HEAD~1")
        self.repo.set_baseline(self.grown)
        _commit_all(self.repo.root, "feature")
        code, out, _ = self.repo.run("--base", "main")
        self.assertEqual((code, out), (1, "baseline ratchet: cycles grew: x -> y\n"), "compared at the merge-base")

    def test_deleted_live_baseline_fails(self):
        self.repo.baseline.unlink()
        code, out, _ = self.repo.run("--base", "HEAD")
        self.assertEqual(code, 1)
        self.assertIn("baseline ratchet: the live baseline was deleted", out.splitlines())

    def test_weakened_rule_fails(self):
        self.repo.set_baseline({**self.data, **LAYERS})
        self.repo.recorded()
        _commit_all(self.repo.root, "layers")
        self.assertEqual(self.repo.run("--base", "HEAD")[0], 0)
        self.repo.set_baseline({**json.loads(self.repo.baseline.read_text(encoding="utf-8")), "layers": ["domain"],
                                "module_layers": {"app.domain": "domain"}})
        code, out, _ = self.repo.run("--base", "HEAD")
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [
            'baseline ratchet: layers dropped or reordered: ["domain", "adapters"] -> ["domain"]',
            "baseline ratchet: module_layers entry app.adapters removed or re-pointed from adapters"])

    def test_errors_exit_2_without_sarif(self):
        outside = tempfile.TemporaryDirectory(prefix="arch-outside-")
        self.addCleanup(outside.cleanup)
        link = self.repo.root / "link.json"
        link.symlink_to(self.repo.baseline)
        cases = [(("--base", "no-such-ref"), "merge-base no-such-ref HEAD failed"),
                 (("--base=-x",), "must be non-empty and not start with '-'"), (("--base", ""), "must be non-empty"),
                 (("--base", "HEAD", "--baseline", str(Path(outside.name) / "b.json")), "outside the root"),
                 (("--base", "HEAD", "--baseline", str(link)), "Errno"),
                 (("--base", "HEAD", "--baseline", str(self.repo.root / "app")), "must be a regular file")]
        for extra, pattern in cases:
            with self.subTest(extra=extra):
                code, out, err = self.repo.run("--sarif", str(self.repo.root / "out.sarif"), *extra)
                self.assertEqual((code, out), (2, ""), err)
                self.assertRegex(err, f"^architecture_check: .*{pattern}")
                self.assertFalse((self.repo.root / "out.sarif").exists())

    def test_unparseable_base_copy_exits_2(self):
        self.repo.baseline.write_text("{", encoding="utf-8")
        _commit_all(self.repo.root, "broken")
        self.repo.set_baseline(self.data)
        code, _, err = self.repo.run("--base", "HEAD")
        self.assertEqual(code, 2)
        self.assertIn("baseline.json at HEAD is not valid JSON", err)

    def test_write_baseline_never_runs_the_ratchet(self):
        tree = _Repo(self, SOURCES)
        self.assertEqual(tree.run("--write-baseline", base_env="HEAD")[0], 0)
        self.assertEqual(tree.run(base_env="HEAD")[0], 2, "not a git repository")


def _parsed(log: dict[str, Any]) -> dict[str, Any]:
    return dict(SarifReportParser().parse(json.dumps(log).encode()).metrics)


class TestSarifOutput(unittest.TestCase):
    def test_new_and_baselined_violations_with_suppressions(self):
        repo = _GitRepo(self, SOURCES)
        data = {**repo.recorded(), **LAYERS, "forbidden_edges": [{"from": "app.adapters.web", "to": "app.cli"}]}
        repo.set_baseline({**data, "layer_violations": [["app.domain.model", "app.adapters.db"]]})
        repo.write("app/domain/extra.py", "import app.adapters.web\n")
        code, out, log = repo.sarif()
        assert log is not None
        self.assertEqual(code, 1, out)
        run = log["runs"][0]
        self.assertEqual((log["version"], len(log["runs"]), run["tool"]["driver"]["name"]),
                         ("2.1.0", 1, "factonio-architecture-check"))
        ids = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
        self.assertEqual(ids, sorted(["adp-cycle", "pure-core-io", "sdp", "layer-upward-import",
                                      "layer-unmapped-module", "forbidden-edge", "baseline-ratchet"]))
        rows = [(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                 r["locations"][0]["physicalLocation"]["region"]["startLine"], "suppressions" in r)
                for r in run["results"]]
        self.assertEqual(rows, [("adp-cycle", "app/adapters/db.py", 2, True),
                                ("forbidden-edge", "app/adapters/web.py", 2, False),
                                ("layer-upward-import", "app/domain/extra.py", 1, False),
                                ("layer-upward-import", "app/domain/model.py", 5, True)])
        self.assertTrue(all(ids[r["ruleIndex"]] == r["ruleId"] and r["level"] == "error" for r in run["results"]))
        self.assertEqual(run["results"][0]["suppressions"], [{"justification": "recorded in the architecture baseline",
                                                               "kind": "external", "status": "accepted"}])
        self.assertEqual(len(out.splitlines()), 2)
        metrics = _parsed(log)
        self.assertEqual((metrics["error_count"], metrics["suppressed_count"]), (2, 2))

    def test_ratchet_failures_are_errors_at_the_baseline_path(self):
        repo = _GitRepo(self, SOURCES, {})
        repo.recorded()
        _commit_all(repo.root, "baseline")
        data = json.loads(repo.baseline.read_text(encoding="utf-8"))
        repo.set_baseline({**data, "cycles": [*data["cycles"], ["x", "y"]], "sdp_violations": [["x", "y"]]})
        code, _, log = repo.sarif("--base", "HEAD")
        assert log is not None
        self.assertEqual(code, 1)
        ratchet = [r for r in log["runs"][0]["results"] if r["ruleId"] == "baseline-ratchet"]
        self.assertEqual([(r["message"]["text"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                           r["locations"][0]["physicalLocation"]["region"]["startLine"]) for r in ratchet],
                         [("baseline ratchet: cycles grew: x -> y", "baseline.json", 1),
                          ('baseline ratchet: sdp_violations grew: ["x", "y"]', "baseline.json", 1)])
        self.assertEqual((_parsed(log)["error_count"], _parsed(log)["suppressed_count"]), (2, 1))

    def test_cycle_and_sdp_locations(self):
        repo = _Repo(self, {"a.py": "\nimport b\n", "b.py": "import a\nimport c\n", "c.py": "", "d.py": "import a\n",
                            "e.py": "import a\n"})
        repo.set_baseline({"enforce_sdp": True})
        code, out, _ = repo.run("--sarif", str(repo.root / "out.sarif"))
        log = json.loads((repo.root / "out.sarif").read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        rows = [(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                 r["locations"][0]["physicalLocation"]["region"]["startLine"], r["message"]["text"])
                for r in log["runs"][0]["results"]]
        self.assertEqual(rows, [("adp-cycle", "a.py", 2, "new import cycle: a -> b"),
                                ("sdp", "a.py", 2, "new SDP violation: a -> b (depends on a less stable module)")])
        self.assertEqual(out.splitlines(), [m for *_, m in rows])

    def test_uri_encoding_keeps_messages_readable(self):
        name = "app/domain/we ird#1%?.py"
        repo = _Repo(self, {"app/__init__.py": "", "app/domain/__init__.py": "", name: "\nimport socket\n"})
        repo.set_baseline({"layers": ["x"], "fail_on_unmapped": True})
        code, out, _ = repo.run("--sarif", str(repo.root / "out.sarif"))
        log = json.loads((repo.root / "out.sarif").read_text(encoding="utf-8"))
        self.assertEqual(code, 1)
        found = {(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                  r["locations"][0]["physicalLocation"]["region"]["startLine"], r["message"]["text"])
                 for r in log["runs"][0]["results"]}
        self.assertIn(("pure-core-io", "app/domain/we%20ird%231%25%3F.py", 2,
                       "new I/O import in pure-core module app.domain.we ird#1%?: socket"), found)
        self.assertIn(("layer-unmapped-module", "app/domain/we%20ird%231%25%3F.py", 1,
                       "new unmapped module: app.domain.we ird#1%? matches no module_layers entry"), found)
        self.assertIn(("layer-unmapped-module", "app/__init__.py", 1,
                       "new unmapped module: app matches no module_layers entry"), found)
        self.assertEqual(_parsed(log)["error_count"], len(out.splitlines()))

    def test_deterministic_private_atomic_write_and_report_gate(self):
        repo = _GitRepo(self, SOURCES)
        repo.recorded()
        (repo.root / "build" / "factonio").mkdir(parents=True)
        rel = "build/factonio/architecture-python.sarif"
        target = repo.root / rel
        first = repo.run("--sarif", str(target), "--base", "HEAD")
        data = target.read_bytes()
        target.chmod(0o644)
        self.assertEqual(repo.run("--sarif", str(target), "--base", "HEAD"), first)
        self.assertEqual((first[0], target.read_bytes()), (0, data))
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertTrue(data.endswith(b"}\n"))
        self.assertEqual(json.loads(data), json.loads(json.dumps(json.loads(data), sort_keys=True)))
        self.assertEqual(sorted(os.listdir(target.parent)), ["architecture-python.sarif"])
        config = reports.report_config({"kind": "architecture", "report": {"parser": "sarif", "path": rel}})
        assert config is not None
        gated = reports.gate_report(repo.root, config, timed_out=False)
        self.assertTrue(gated["ok"], gated)
        self.assertEqual((gated["metrics"]["error_count"], gated["metrics"]["suppressed_count"]), (0, 1))

    def test_unsafe_sarif_paths_exit_2_writing_nothing(self):
        repo = _Repo(self, SOURCES)
        outside = tempfile.TemporaryDirectory(prefix="arch-outside-")
        self.addCleanup(outside.cleanup)
        (repo.root / "out").mkdir()
        (repo.root / "dirlink").symlink_to(repo.root / "out")
        (repo.root / "escape").symlink_to(outside.name)
        victim = repo.root / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        (repo.root / "out" / "link.sarif").symlink_to(victim)
        cases = [(str(Path(outside.name) / "x.sarif"), "outside the root"),
                 (str(repo.root / "escape" / "x.sarif"), "outside the root"),
                 (str(repo.root / "dirlink" / "x.sarif"), "Errno"),
                 (str(repo.root / "missing" / "x.sarif"), "Errno"),
                 (str(repo.root / "out" / "link.sarif"), "not a regular file"),
                 (str(repo.root / "out"), "not a regular file")]
        for path, pattern in cases:
            with self.subTest(path=path):
                code, out, err = repo.run("--sarif", path)
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, f"^architecture_check: .*{pattern}")
        with mock.patch.object(arch.os, "replace", side_effect=OSError("replace failed")):
            code, _, err = repo.run("--sarif", str(repo.root / "out" / "x.sarif"))
        self.assertEqual((code, err), (2, "architecture_check: replace failed\n"), "the temp file is removed")
        self.assertEqual(sorted(os.listdir(repo.root / "out")), ["link.sarif"])
        self.assertEqual((os.listdir(outside.name), victim.read_text(encoding="utf-8")), ([], "keep"))

    def test_malformed_rules_write_no_sarif(self):
        repo = _Repo(self, SOURCES)
        repo.set_baseline({"layers": "x"})
        self.assertEqual(repo.run("--sarif", str(repo.root / "out.sarif"))[0], 2)
        self.assertFalse((repo.root / "out.sarif").exists())


# -- Go / Rust architecture graph check (`.factonio/architecture_graph_check.py`) and `harness arch-starter` --------

def _load_graph() -> types.ModuleType:
    path = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates" / "architecture_graph_check.py"
    spec = importlib.util.spec_from_file_location("_arch_graph_template", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


graph = _load_graph()
GO_MOD = "example.com/app"
_STUB = """import json, os, sys
with open(os.environ["ARCH_STUB_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "GOFLAGS": os.environ.get("GOFLAGS"),
                         "GOPROXY": os.environ.get("GOPROXY")}) + "\\n")
with open(os.environ["ARCH_STUB_OUT"], encoding="utf-8") as fh:
    sys.stdout.write(fh.read())
sys.stderr.write("stub stderr\\n")
sys.exit(int(os.environ.get("ARCH_STUB_EXIT", "0")))
"""


def _pkg(rel: str, imports: tuple[str, ...] = (), **extra: Any) -> dict[str, Any]:
    return {"ImportPath": f"{GO_MOD}/{rel}", "Dir": f"@ROOT@/{rel}", "GoFiles": ["b.go", "a.go"],
            "Module": {"Path": GO_MOD}, "Imports": list(imports), **extra}


GO_PACKAGES = [
    _pkg("internal/domain", ("fmt", "net/http"), TestImports=["testing", f"{GO_MOD}/internal/testutil"],
         IgnoredGoFiles=["z_windows.go", "x_plan9.go"]),
    _pkg("internal/testutil", (f"{GO_MOD}/internal/domain",)),
    _pkg("cmd/app", (f"{GO_MOD}/internal/domain", "github.com/spf13/cobra", "os/exec")),
]


CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"


def _dep(name: str, kind: Optional[str] = None, path: Optional[str] = None) -> dict[str, Any]:
    """A real-`cargo metadata`-shaped dependency: a path one (``source`` null) or a crates.io one (``path`` null)."""
    return {"name": name, "kind": kind, "rename": None, "source": None if path else CRATES_IO, "path": path}


def _crate(name: str, *deps: tuple[str, Optional[str]]) -> dict[str, Any]:
    """A workspace member at ``@ROOT@/<name>``; ``app-*`` deps are path deps on sibling members."""
    return {"id": f"path+file:///@ROOT@/{name}#0.1.0", "name": name, "manifest_path": f"@ROOT@/{name}/Cargo.toml",
            "dependencies": [_dep(dep, kind, f"@ROOT@/{dep}" if dep.startswith("app-") else None)
                             for dep, kind in deps]}


def _member(name: str, *deps: dict[str, Any]) -> dict[str, Any]:
    return {"id": f"path+file:///@ROOT@/crates/{name}#0.1.0", "name": name,
            "manifest_path": f"@ROOT@/crates/{name}/Cargo.toml", "dependencies": list(deps)}


def _workspace(*crates: dict[str, Any]) -> dict[str, Any]:
    return {"packages": list(crates), "workspace_members": [c["id"] for c in crates]}


# `serde` is a local member path-depending on `app`, while `app` depends on crates.io `serde` (real cargo shape).
NAME_COLLISION = _workspace(_member("serde", _dep("app", path="@ROOT@/crates/app")), _member("app", _dep("serde")))


CRATES = [_crate("app-core", ("serde", None), ("tokio", None), ("app-testkit", "dev")),
          _crate("app-db", ("app-core", None), ("rusqlite", None), ("cc", "build")),
          _crate("app-web", ("app-db", None), ("app-core", None), ("reqwest", None)),
          _crate("app-testkit", ("app-core", None))]
CARGO_META = {"packages": [*CRATES, {"id": "registry+serde#1.0", "name": "serde", "dependencies": []}],
              "workspace_members": [c["id"] for c in CRATES]}
RUST_LAYERS = {"layers": ["core", "db", "web"],
               "module_layers": {"app-core": "core", "app-db": "db", "app-web": "web", "app-testkit": "web"}}


class _GraphRepo:
    """A temp root whose `go` / `cargo` is a stub printing ``payload`` (``@ROOT@`` -> the real root)."""

    def __init__(self, test: unittest.TestCase, source: str, payload: Any) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="arch-graph-")
        test.addCleanup(tmp.cleanup)
        self.source, self.root = source, Path(os.path.realpath(tmp.name)) / "repo"
        self.bin, self.out, self.log = self.root.parent / "bin", self.root.parent / "stub.out", self.root.parent / "log"
        self.baseline = self.root / ".factonio" / "architecture_graph_baseline.json"
        self.baseline.parent.mkdir(parents=True)
        self.bin.mkdir()
        tool = self.bin / ("go" if source == "go" else "cargo")
        tool.write_text(f"#!{sys.executable}\n{_STUB}", encoding="utf-8")
        tool.chmod(0o755)
        self.set_payload(payload)

    def set_payload(self, payload: Any) -> None:
        text = "".join(json.dumps(p, indent=1) + "\n" for p in payload) if self.source == "go" else json.dumps(payload)
        self.out.write_text(text.replace("@ROOT@", str(self.root)), encoding="utf-8")

    def set_baseline(self, data: Any) -> None:
        self.baseline.write_text(json.dumps(data), encoding="utf-8")

    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def run(self, *extra: str, base_env: Optional[str] = None, tool_exit: int = 0,
            path: Optional[str] = None) -> tuple[int, str, str]:
        env = {k: v for k, v in os.environ.items() if k not in ("FACTONIO_BASE_REF", "GOFLAGS", "GOPROXY")}
        env.update({"PATH": path if path is not None else f"{self.bin}{os.pathsep}{env.get('PATH', '')}",
                    "ARCH_STUB_OUT": str(self.out), "ARCH_STUB_LOG": str(self.log), "ARCH_STUB_EXIT": str(tool_exit)})
        env.update({} if base_env is None else {"FACTONIO_BASE_REF": base_env})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = graph.main(["--source", self.source, "--root", str(self.root), *extra])
        return code, out.getvalue(), err.getvalue()

    def recorded(self) -> dict[str, Any]:
        self.run("--write-baseline")
        return json.loads(self.baseline.read_text(encoding="utf-8"))


class TestArchStarterCore(unittest.TestCase):
    """`harness/arch_starter.py`: the pure kit rendering, pinned exactly (mutation suite)."""

    def test_stacks_template_names_and_unknown_stacks(self):
        self.assertEqual(starter.ARCH_STARTER_STACKS, ("go", "rust"))
        for stack in starter.ARCH_STARTER_STACKS:
            self.assertEqual(starter.arch_starter_template_names(stack), ("architecture_graph_check.py",))
        for bad in ("python", "Go", "", None, ["go"]):
            for fn in (starter.arch_starter_template_names, starter.arch_starter_baseline,
                       starter.arch_starter_suggested_hook, lambda s: starter.render_arch_starter(s, "x")):
                with self.subTest(bad=bad, fn=fn), self.assertRaises(ValueError) as caught:
                    fn(bad)
                self.assertEqual(str(caught.exception), f"--stack must be one of go, rust; got {bad!r}")

    def test_baselines_are_empty_schema_v1_rule_sets(self):
        empty = {"schema_version": 1, "layers": [], "module_layers": {}, "fail_on_unmapped": False,
                 "forbidden_edges": [], "pure_core_modules": [], "cycles": [], "layer_violations": [],
                 "forbidden_edge_violations": [], "pure_core_violations": []}
        self.assertEqual(starter.arch_starter_baseline("go"), {
            **empty, "source": "go", "include_test_imports": False, "allow_ignored_go_files": False,
            "pure_core_forbidden_imports": ["database/sql", "net", "net/http", "os/exec", "syscall"]})
        self.assertEqual(starter.arch_starter_baseline("rust"), {
            **empty, "source": "rust", "include_dev_deps": False, "include_build_deps": False,
            "pure_core_forbidden_imports": ["diesel", "hyper", "reqwest", "rusqlite", "sqlx", "tokio"]})
        for stack in starter.ARCH_STARTER_STACKS:
            baseline = starter.arch_starter_baseline(stack)
            self.assertEqual(baseline["pure_core_forbidden_imports"], list(graph.DEFAULT_PURE_CORE_FORBIDDEN[stack]))
            self.assertEqual(set(baseline) - {"schema_version", "source", *graph.PAIR_SETS, "cycles"},
                             {k for k in graph.RULE_KEYS if graph.KNOBS.get(k, (stack,))[0] == stack})
            graph.parse_rules(baseline, stack)
            baseline["pure_core_forbidden_imports"].append("mutated")
            self.assertNotIn("mutated", starter.arch_starter_baseline(stack)["pure_core_forbidden_imports"])

    def test_suggested_hook_is_valid_sarif_gated_architecture_input(self):
        self.assertEqual(starter.arch_starter_suggested_hook("go"), {
            "name": "architecture-go", "kind": "architecture",
            "command": "mkdir -p build/factonio && python3 .factonio/architecture_graph_check.py --source go "
                       "--sarif build/factonio/architecture-go.sarif",
            "optional": False,
            "description": "Gate the ratcheted go architecture graph: no new cycle, upward layer edge, forbidden edge "
                           "or pure-core I/O import.",
            "report": {"parser": "sarif", "path": "build/factonio/architecture-go.sarif"}})
        for stack in starter.ARCH_STARTER_STACKS:
            with self.subTest(stack=stack):
                hook = starter.arch_starter_suggested_hook(stack)
                self.assertEqual(hook["command"], f"mkdir -p build/factonio && python3 .factonio/architecture_graph_"
                                                  f"check.py --source {stack} --sarif build/factonio/architecture-"
                                                  f"{stack}.sarif")
                [valid] = validate_hooks([hook])
                self.assertEqual((valid["name"], valid["kind"], valid["optional"], valid["report"]["parser"]),
                                 (f"architecture-{stack}", "architecture", False, "sarif"))
                self.assertIsNotNone(validate_report_config(hook["report"], hook_kind="architecture"))

    def test_render_copies_the_script_verbatim_with_a_sorted_baseline(self):
        kit = starter.render_arch_starter("rust", "#!/usr/bin/env python3\n")
        self.assertEqual(list(kit), ["files", "suggested_hook", "run_check", "next_steps"])
        self.assertEqual(kit["files"], [
            {"path": ".factonio/architecture_graph_check.py", "role": "script", "content": "#!/usr/bin/env python3\n"},
            {"path": ".factonio/architecture_graph_baseline.json", "role": "baseline",
             "content": json.dumps(starter.arch_starter_baseline("rust"), indent=2, sort_keys=True) + "\n"}])
        self.assertEqual((kit["suggested_hook"], kit["run_check"]), (
            starter.arch_starter_suggested_hook("rust"), "python3 .factonio/architecture_graph_check.py --source rust"))
        self.assertEqual(kit["next_steps"], [
            "Declare layers, module_layers, forbidden_edges and pure_core_modules in "
            ".factonio/architecture_graph_baseline.json.",
            "From the repository root record the existing debt: python3 .factonio/architecture_graph_check.py "
            "--source rust --write-baseline (review the diff).",
            "Check for new violations: python3 .factonio/architecture_graph_check.py --source rust (exit 0 clean, 1 "
            "new violation or ratchet failure, 2 tool / config error).",
            "Ask the owner to declare the suggested_hook in a schema-v4 .factonio/harness.json and approve it; then "
            "hermes factonio harness check . --run-hooks gates the SARIF log."])
        for bad in ("", " \n", None):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError,
                                                               "^missing arch starter template architecture_graph"):
                starter.render_arch_starter("go", bad)


class TestGraphSources(unittest.TestCase):
    def test_go_stream_is_concatenated_package_objects(self):
        self.assertEqual(graph.parse_go_stream(' {"ImportPath": "a"}\n{"ImportPath": "b"}{"ImportPath": "c"}\n'),
                         [{"ImportPath": "a"}, {"ImportPath": "b"}, {"ImportPath": "c"}])
        self.assertEqual(graph.parse_go_stream(" \n"), [])
        for text, pattern in (('{"ImportPath": "a"} {', "invalid JSON"), ("[]", "not a package object"),
                              ('{"Dir": "x"}', "not a package object"), ('{"ImportPath": 1}', "not a package")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, pattern):
                graph.parse_go_stream(text)

    def test_go_package_errors_fail_closed(self):
        self.assertEqual(graph.go_package_errors([{"ImportPath": "a", "Error": None, "DepsErrors": [],
                                                   "Incomplete": False}]), [])
        self.assertEqual(graph.go_package_errors([
            {"ImportPath": "a", "Error": {"Err": "no Go files"}}, {"ImportPath": "b", "Error": "boom"},
            {"ImportPath": "c", "DepsErrors": [{"Err": "x"}]}, {"ImportPath": "d", "Incomplete": True}]), [
            "go list: package 'a': 'no Go files'", "go list: package 'b': 'boom'",
            "go list: package 'c' has dependency errors: [{'Err': 'x'}]", "go list: package 'd' is incomplete"])

    def test_go_graph_splits_internal_external_tests_and_ignored_files(self):
        root = "/r"
        packages = json.loads(json.dumps(GO_PACKAGES).replace("@ROOT@", root))
        packages.append({"ImportPath": "fmt", "Standard": True, "Imports": ["errors"]})
        found = graph.go_graph(packages, root)
        dom, util, cmd = (f"{GO_MOD}/{p}" for p in ("internal/domain", "internal/testutil", "cmd/app"))
        self.assertEqual(found.internal, {dom: set(), util: {dom}, cmd: {dom}})
        self.assertEqual(found.external, {dom: {"fmt", "net/http"}, util: set(),
                                          cmd: {"github.com/spf13/cobra", "os/exec"}})
        self.assertEqual(found.paths, {dom: "internal/domain/a.go", util: "internal/testutil/a.go",
                                       cmd: "cmd/app/a.go"})
        self.assertEqual(found.ignored, {dom: ["x_plan9.go", "z_windows.go"]})
        tests = graph.go_graph(packages, root, include_test_imports=True)
        self.assertEqual((tests.internal[dom], tests.external[dom]), ({util}, {"fmt", "net/http", "testing"}))
        self.assertEqual(graph.cycles(tests.internal), [[dom, util]])

    def test_go_graph_module_from_go_mod_and_unlisted_internal_targets(self):
        packages = [{"ImportPath": "m/a", "Dir": "/elsewhere/a", "GoFiles": ["a.go"],
                     "Imports": ["m/b", "m/a", "mx/c"], "XTestImports": ["m/c"]}]
        alone = graph.go_graph(packages, "/r")
        self.assertEqual((alone.internal, alone.external), ({"m/a": set()}, {"m/a": {"m/b", "mx/c"}}),
                         "without a module path only listed packages are internal")
        found = graph.go_graph(packages, "/r", '// x\nmodule "m"\n\ngo 1.22\n', include_test_imports=True)
        self.assertEqual(found.internal, {"m/a": {"m/b", "m/c"}, "m/b": set(), "m/c": set()})
        self.assertEqual(found.external["m/a"], {"mx/c"})
        self.assertEqual(found.paths, {"m/a": "go.mod", "m/b": "go.mod", "m/c": "go.mod"})

    def test_cargo_graph_members_dependency_kinds_and_manifests(self):
        meta = json.loads(json.dumps(CARGO_META).replace("@ROOT@", "/r"))
        found = graph.cargo_graph(meta, "/r")
        self.assertEqual(found.internal, {"app-core": set(), "app-db": {"app-core"}, "app-web": {"app-core", "app-db"},
                                          "app-testkit": {"app-core"}})
        self.assertEqual(found.external, {"app-core": {"serde", "tokio"}, "app-db": {"rusqlite"}, "app-web": {"reqwest"},
                                          "app-testkit": set()})
        self.assertEqual(found.paths["app-db"], "app-db/Cargo.toml")
        self.assertEqual(graph.cargo_graph(meta, "/r", include_dev=True).internal["app-core"], {"app-testkit"})
        self.assertEqual(graph.cargo_graph(meta, "/r", include_build=True).external["app-db"], {"rusqlite", "cc"})
        self.assertEqual(graph.cargo_graph(meta, "/other").paths["app-db"], "Cargo.toml")
        for bad in ([], {"packages": []}, {"packages": {}, "workspace_members": []},
                    {"packages": [{"id": "x", "dependencies": []}], "workspace_members": ["x"]},
                    {"packages": [{"id": "x", "name": "x"}], "workspace_members": ["x"]}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cargo metadata printed"):
                graph.cargo_graph(bad, "/r")

    def test_cargo_graph_classifies_by_source_and_member_path_never_by_name(self):
        def build(meta: dict[str, Any]) -> Any:
            return graph.cargo_graph(json.loads(json.dumps(meta).replace("@ROOT@", "/r")), "/r")

        found = build(NAME_COLLISION)
        self.assertEqual((found.internal, found.external),
                         ({"app": set(), "serde": {"app"}}, {"app": {"serde"}, "serde": set()}))
        self.assertEqual(graph.cycles(found.internal), [])
        own = build(_workspace(_member("serde", _dep("serde"))))
        self.assertEqual((own.internal, own.external), ({"serde": set()}, {"serde": {"serde"}}),
                         "a member's crates.io namesake is an external edge, not a dropped self-loop")
        git = {**_dep("serde", path="@ROOT@/crates/serde"), "source": "git+https://example.com/serde#abc"}
        for label, dep, internal in (
                ("non-member path dep", _dep("serde", path="@ROOT@/vendor/serde"), set()),
                ("source wins over path", git, set()),
                ("synthetic dep without source or path", {"name": "serde", "kind": None}, set()),
                ("renamed path dep", {**_dep("serde", path="@ROOT@/crates/serde/"), "rename": "s"}, {"serde"}),
                ("root-relative path dep", _dep("serde", path="crates/x/../serde"), {"serde"}),
                ("target named by member dir", _dep("alias", path="@ROOT@/crates/serde"), {"serde"})):
            with self.subTest(label):
                found = build(_workspace(_member("serde"), _member("app", dep)))
                self.assertEqual((found.internal["app"], found.external["app"]),
                                 (internal, set() if internal else {"serde"}))
        self_dep = build(_workspace(_member("app", _dep("app", path="@ROOT@/crates/app"))))
        self.assertEqual((self_dep.internal, self_dep.external), ({"app": set()}, {"app": set()}))

    def test_patterns_use_the_source_separators(self):
        go, rust = graph.SEPARATORS["go"], graph.SEPARATORS["rust"]
        self.assertTrue(graph.matches("net/http", "net", go))
        self.assertFalse(graph.matches("network", "net", go))
        self.assertTrue(graph.matches("app_core", "app", rust) and graph.matches("app-core", "app", rust))
        self.assertFalse(graph.matches("apple", "app", rust))
        self.assertTrue(graph.matches("x/internal/y", "*/internal/*", go))
        self.assertEqual(graph.layer_of("app-core-x", {"app": "web", "app-core": "core"}, rust), "core")
        self.assertIsNone(graph.layer_of("other", {"app": "web"}, rust))


class TestGraphCli(unittest.TestCase):
    def test_go_tool_is_invoked_read_only_and_offline(self):
        repo = _GraphRepo(self, "go", GO_PACKAGES)
        code, out, err = repo.run("--json")
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(json.loads(out)["violations"], [
            f"new build-constraint blind spot: package {GO_MOD}/internal/domain ignores x_plan9.go, z_windows.go "
            "(set allow_ignored_go_files: true to accept)"])
        self.assertEqual(repo.calls(), [{"argv": ["list", "-json", "./..."], "cwd": str(repo.root),
                                         "GOFLAGS": "-mod=readonly", "GOPROXY": "off"}])
        repo.set_baseline({"allow_ignored_go_files": True})
        self.assertEqual(repo.run(), (0, "architecture_graph_check: no new violations\n", ""))

    def test_cargo_tool_invocation_and_default_pure_core_set(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        self.assertEqual(repo.run()[0], 0)
        self.assertEqual(repo.calls()[0]["argv"], ["metadata", "--format-version", "1", "--no-deps", "--offline"])
        repo.set_baseline({"pure_core_modules": ["app-core", "app-db"]})
        self.assertEqual(repo.run()[1].splitlines(), ["new forbidden import in pure-core module app-core: tokio",
                                                      "new forbidden import in pure-core module app-db: rusqlite"])
        repo.set_baseline({"pure_core_modules": ["app-db"], "pure_core_forbidden_imports": ["app-c*"]})
        self.assertEqual(repo.run()[1], "new forbidden import in pure-core module app-db: app-core\n")

    def test_crates_io_namesake_of_a_member_is_no_cycle_but_still_a_forbidden_target(self):
        repo = _GraphRepo(self, "rust", NAME_COLLISION)
        self.assertEqual(repo.run(), (0, "architecture_graph_check: no new violations\n", ""))
        repo.set_baseline({"forbidden_edges": [{"from": "app", "to": "serde"}], "pure_core_modules": ["app"],
                           "pure_core_forbidden_imports": ["serde"]})
        self.assertEqual(repo.run(), (1, "new forbidden edge: app -> serde (rule app -> serde)\n"
                                         "new forbidden import in pure-core module app: serde\n", ""))

    def test_tool_and_build_errors_exit_2(self):
        repo = _GraphRepo(self, "go", [_pkg("a", DepsErrors=[{"Err": "missing"}]), _pkg("b", Incomplete=True)])
        code, out, err = repo.run("--write-baseline")
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith(f"architecture_graph_check: go list: package '{GO_MOD}/a' has dependency"), err)
        self.assertIn(f"package '{GO_MOD}/b' is incomplete", err)
        self.assertFalse(repo.baseline.exists())
        repo.set_payload(GO_PACKAGES)
        code, _, err = repo.run(tool_exit=1)
        self.assertEqual((code, err), (2, "architecture_graph_check: go list -json ./... failed (exit 1): stub stderr\n"))
        code, _, err = repo.run(path=str(repo.root))
        self.assertEqual((code, err), (2, "architecture_graph_check: go is not on PATH\n"))
        repo.out.write_text("{oops", encoding="utf-8")
        self.assertIn("go list printed invalid JSON", repo.run()[2])
        rust = _GraphRepo(self, "rust", CARGO_META)
        rust.out.write_text('{"packages": NaN}', encoding="utf-8")
        self.assertIn("cargo metadata printed invalid JSON", rust.run()[2])
        rust.set_payload({"packages": []})
        self.assertEqual(rust.run()[0], 2)

    def test_layers_forbidden_edges_cycles_and_dev_deps(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        rules = {**RUST_LAYERS, "forbidden_edges": [{"from": "app-web", "to": "app-db", "reason": "use core"},
                                                    {"from": "app_*", "to": "x"}]}
        repo.set_baseline(rules)
        self.assertEqual(repo.run()[1].splitlines(), [
            "new forbidden edge: app-web -> app-db (rule app-web -> app-db): use core"])
        repo.set_baseline({**rules, "include_dev_deps": True, "fail_on_unmapped": True,
                           "module_layers": {k: v for k, v in RUST_LAYERS["module_layers"].items() if k != "app-db"}})
        self.assertEqual(repo.run()[1].splitlines(), [
            "new import cycle: app-core -> app-testkit",
            "new forbidden edge: app-web -> app-db (rule app-web -> app-db): use core",
            "new unmapped module: app-db matches no module_layers entry",
            "new layer violation: app-core (layer core) imports app-testkit (higher layer web)"])

    def test_write_baseline_records_debt_preserves_rules_and_ratchets_new_debt(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        rules = {**RUST_LAYERS, "include_dev_deps": True, "pure_core_modules": ["app-core"],
                 "forbidden_edges": [{"from": "app-web", "to": "app-db"}], "unknown": 1}
        repo.set_baseline(rules)
        data = repo.recorded()
        self.assertEqual({k: data[k] for k in rules if k != "unknown"}, {k: v for k, v in rules.items()
                                                                       if k != "unknown"})
        self.assertNotIn("unknown", data)
        self.assertEqual((data["schema_version"], data["source"], data["cycles"]), (1, "rust", [["app-core",
                                                                                                "app-testkit"]]))
        self.assertEqual((data["layer_violations"], data["forbidden_edge_violations"], data["pure_core_violations"]),
                         ([["app-core", "app-testkit"]], [["app-web", "app-db"]], [["app-core", "tokio"]]))
        self.assertEqual(repo.run(), (0, "architecture_graph_check: no new violations\n", ""))
        meta = copy.deepcopy(CARGO_META)
        meta["packages"][1]["dependencies"].append({"name": "sqlx", "kind": None})
        repo.set_payload(meta)
        repo.set_baseline({**data, "pure_core_modules": ["app-core", "app-db"]})
        self.assertEqual(repo.run()[1].splitlines(), ["new forbidden import in pure-core module app-db: rusqlite",
                                                      "new forbidden import in pure-core module app-db: sqlx"])

    def test_starter_baseline_round_trips_byte_identically(self):
        for source, payload in (("go", [_pkg("a", ("fmt",))]), ("rust", CARGO_META)):
            with self.subTest(source=source):
                repo = _GraphRepo(self, source, payload)
                text = starter.render_arch_starter(source, "x")["files"][1]["content"]
                repo.baseline.write_text(text, encoding="utf-8")
                self.assertEqual(repo.run("--write-baseline")[0], 0)
                self.assertEqual(repo.baseline.read_text(encoding="utf-8"), text)
                self.assertEqual(repo.run()[0], 0)

    BAD = [({"schema_version": 2}, "schema_version must be 1"), ({"schema_version": True}, "schema_version must be 1"),
           ({"source": "rust"}, "does not match --source go"), ({"layers": "a"}, "layers must be a list"),
           ({"module_layers": {"a": "x"}}, "module_layers requires layers"),
           ({"layers": ["x"], "module_layers": {"a*": "x"}}, "without"), ({"fail_on_unmapped": True}, "requires layers"),
           ({"forbidden_edges": [{"from": "a"}]}, "needs non-empty"), ({"pure_core_modules": "a"}, "pure_core_modules"),
           ({"pure_core_forbidden_imports": [""]}, "pure_core_forbidden_imports"),
           ({"include_test_imports": 1}, "include_test_imports must be true or false"),
           ({"allow_ignored_go_files": "yes"}, "allow_ignored_go_files must be"),
           ({"cycles": [["a", 1]]}, "cycles must be"), ({"pure_core_violations": [["a", None]]}, "pure_core_violations"),
           ({"layer_violations": [[None, "a"]]}, "layer_violations")]

    def test_malformed_baselines_exit_2_without_writing(self):
        repo = _GraphRepo(self, "go", GO_PACKAGES)
        for bad, pattern in self.BAD + [("[]", "must be a JSON object"), ('{"a": NaN}', "NaN")]:
            for extra in ((), ("--write-baseline",)):
                with self.subTest(bad=bad, extra=extra):
                    text = bad if isinstance(bad, str) else json.dumps(bad)
                    repo.baseline.write_text(text, encoding="utf-8")
                    code, out, err = repo.run(*extra)
                    self.assertEqual((code, out), (2, ""))
                    self.assertRegex(err, f"^architecture_graph_check: .*{pattern}")
                    self.assertEqual(repo.baseline.read_text(encoding="utf-8"), text)

    def test_non_regular_baselines_exit_2_and_a_missing_one_is_empty(self):
        repo = _GraphRepo(self, "go", [_pkg("app")])
        fifo, dangling = repo.root.parent / "fifo", repo.root.parent / "dangling.json"
        os.mkfifo(fifo)
        dangling.symlink_to(repo.root.parent / "absent.json")
        for path in (repo.root, fifo, dangling):
            for extra in (("--no-base",), ("--no-base", "--json"), ("--write-baseline",)):
                with self.subTest(path=path.name, extra=extra):
                    code, out, err = repo.run(*extra, "--baseline", str(path))
                    self.assertEqual((code, out), (2, ""))
                    self.assertEqual(err, f"architecture_graph_check: {path} exists and is not a regular file\n")
        self.assertFalse(dangling.exists())
        code, out, err = repo.run("--no-base", "--json", "--baseline", str(repo.root.parent / "missing.json"))
        self.assertEqual((code, err, json.loads(out)["ok"]), (0, "", True))


RATCHET_BASE: dict[str, Any] = {
    "schema_version": 1, "source": "rust", "cycles": [["a", "b", "c"]], **RUST_LAYERS, "fail_on_unmapped": True,
    "forbidden_edges": [{"from": "a", "to": "b", "reason": "r"}], "pure_core_modules": ["app-core", "app-db"],
    "include_dev_deps": True, "include_build_deps": True, "include_test_imports": True,
    "layer_violations": [["x", None]], "forbidden_edge_violations": [["a", "b"]], "pure_core_violations": [["a", "t"]]}


class TestGraphRatchet(unittest.TestCase):
    GROWTH = [({"cycles": [["a", "b", "d"]]}, "cycles grew: a -> b -> d"),
              ({"layer_violations": [["x", None], ["y", "z"]]}, 'layer_violations grew: ["y", "z"]'),
              ({"forbidden_edge_violations": [["a", "c"]]}, 'forbidden_edge_violations grew: ["a", "c"]'),
              ({"pure_core_violations": [["a", "t"], ["a", "u"]]}, 'pure_core_violations grew: ["a", "u"]')]
    WEAKENING = [({"fail_on_unmapped": False}, "fail_on_unmapped weakened from true to false"),
                 ({"include_dev_deps": False}, "include_dev_deps weakened from true to false"),
                 ({"include_build_deps": None}, "include_build_deps weakened from true to false"),
                 ({"include_test_imports": False}, "include_test_imports weakened from true to false"),
                 ({"allow_ignored_go_files": True}, "allow_ignored_go_files weakened from false to true"),
                 ({"layers": ["core", "web"]}, 'layers dropped or reordered: ["core", "db", "web"] -> ["core", "web"]'),
                 ({"module_layers": {**RUST_LAYERS["module_layers"], "app-db": "web"}},
                  "module_layers entry app-db removed or re-pointed from db"),
                 ({"module_layers": {**RUST_LAYERS["module_layers"], "app-db-pool": "web"}},
                  "module_layers moves app-db-pool from committed layer db to web"),
                 ({"forbidden_edges": []}, 'forbidden_edges rule removed: {"from": "a", "reason": "r", "to": "b"}'),
                 ({"pure_core_modules": ["app-db"]}, "pure_core_modules dropped app-core"),
                 ({"pure_core_forbidden_imports": ["tokio"]}, "pure_core_forbidden_imports dropped diesel")]

    def test_unchanged_shrunk_or_strengthened_baseline_passes(self):
        self.assertEqual(graph.ratchet_failures(RATCHET_BASE, RATCHET_BASE, "rust"), [])
        stronger = {**RATCHET_BASE, "cycles": [["a", "b"]], "layer_violations": [], "forbidden_edge_violations": [],
                    "pure_core_violations": [], "layers": ["base", "core", "db", "web"], "allow_ignored_go_files": False,
                    "pure_core_modules": ["app-core", "app-db", "x"], "forbidden_edges": [
                        *RATCHET_BASE["forbidden_edges"], {"from": "c", "to": "d"}],
                    "pure_core_forbidden_imports": [*graph.DEFAULT_PURE_CORE_FORBIDDEN["rust"], "mio"]}
        self.assertEqual(graph.ratchet_failures(RATCHET_BASE, stronger, "rust"), [])
        self.assertEqual(graph.ratchet_failures(None, RATCHET_BASE, "rust"), [])
        self.assertEqual(graph.ratchet_failures(RATCHET_BASE, None, "rust"),
                         ["baseline ratchet: the live baseline was deleted"])
        loose = {"include_dev_deps": False, "allow_ignored_go_files": True}
        self.assertEqual(graph.ratchet_failures(loose, {}, "go"), [], "nothing was strict at the base")

    def test_growth_and_weakening_each_fail(self):
        for change, message in self.GROWTH + self.WEAKENING:
            with self.subTest(change=change):
                failures = graph.ratchet_failures(RATCHET_BASE, {**RATCHET_BASE, **change}, "rust")
                self.assertEqual(failures[:1], [f"baseline ratchet: {message}"])
                self.assertEqual(len(failures), 5 if "pure_core_forbidden_imports" in change else 1, failures)

    def test_cli_compares_against_the_merge_base(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        repo.set_baseline({**RUST_LAYERS, "pure_core_modules": ["app-core"]})
        repo.recorded()
        _git(repo.root, "init", "-q")
        _commit_all(repo.root, "baseline")
        data = json.loads(repo.baseline.read_text(encoding="utf-8"))
        self.assertEqual(repo.run("--base", "HEAD"), (0, "architecture_graph_check: no new violations\n", ""))
        repo.set_baseline({**data, "pure_core_modules": [], "pure_core_violations": [["app-web", "x"]]})
        expected = ['baseline ratchet: pure_core_violations grew: ["app-web", "x"]',
                    "baseline ratchet: pure_core_modules dropped app-core"]
        self.assertEqual(repo.run(base_env="HEAD")[1].splitlines(), expected)
        self.assertEqual(repo.run("--base", "HEAD", "--no-base")[0], 0)
        code, _, log = _sarif(repo, "--base", "HEAD")
        rows = [(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"], r["message"]["text"])
                for r in log["runs"][0]["results"]]
        self.assertEqual((code, rows), (1, [("baseline-ratchet", ".factonio/architecture_graph_baseline.json", m)
                                            for m in sorted(expected)]))
        repo.baseline.unlink()
        self.assertIn("baseline ratchet: the live baseline was deleted", repo.run("--base", "HEAD")[1])
        for extra, pattern in ((("--base", "nope"), "merge-base nope HEAD failed"), (("--base=-x",), "not start")):
            with self.subTest(extra=extra):
                code, out, err = repo.run(*extra)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(pattern, err)

    def test_new_module_layers_keys_may_not_move_a_committed_subtree_to_another_layer(self):
        same = {**RUST_LAYERS["module_layers"], "app-db-pool": "db", "tool": "web"}
        self.assertEqual(graph.ratchet_failures(RATCHET_BASE, {**RATCHET_BASE, "module_layers": same}, "rust",
                                                ["app-db-pool", "tool"]), [], "same layer or previously unmapped")
        glob = {**RATCHET_BASE, "module_layers": {**RUST_LAYERS["module_layers"], "app-d*b": "web"}}
        self.assertEqual(graph.ratchet_failures(RATCHET_BASE, glob, "rust", ["app-core", "app-db"]),
                         ["baseline ratchet: module_layers moves app-db from committed layer db to web"])

    def test_cli_rejects_a_descendant_override_that_shadows_a_new_layer_violation(self):
        dom, web = f"{GO_MOD}/internal/domain", f"{GO_MOD}/web"
        repo = _GraphRepo(self, "go", [_pkg("internal/domain"), _pkg("web")])
        repo.set_baseline({"layers": ["core", "web"], "module_layers": {f"{GO_MOD}/internal": "core", web: "web"}})
        repo.recorded()
        _git(repo.root, "init", "-q")
        _commit_all(repo.root, "baseline")
        committed = json.loads(repo.baseline.read_text(encoding="utf-8"))

        def ratchet(key: str, layer: str) -> tuple[int, list[str], str]:
            repo.set_baseline({**committed, "module_layers": {**committed["module_layers"], key: layer}})
            code, out, err = repo.run("--base", "HEAD", "--json")
            return code, json.loads(out)["violations"], err

        repo.set_payload([_pkg("internal/domain", (web,)), _pkg("web")])
        self.assertEqual(ratchet(dom, "web"), (1, [f"baseline ratchet: module_layers moves {dom} from committed "
                                                    "layer core to web"], ""))
        repo.set_payload([_pkg("internal/domain"), _pkg("web"), _pkg("cmd")])
        for key, layer in ((dom, "core"), (f"{GO_MOD}/cmd", "web")):
            with self.subTest(key=key):
                self.assertEqual(ratchet(key, layer), (0, [], ""), "same layer or a previously unmapped prefix")

    def test_write_baseline_errors_exit_2_without_a_traceback(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        locked = repo.root / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o700)
        outside = repo.root.parent / "outside.json"
        (repo.root / "link.json").symlink_to(outside)
        for target, pattern in ((repo.root / "missing" / "baseline.json", "No such file or directory"),
                                (locked / "baseline.json", "Permission denied"),
                                (repo.root / "link.json", "not a regular file"),
                                (outside, "is outside the root")):
            with self.subTest(target=target.name):
                code, out, err = repo.run("--baseline", str(target), "--write-baseline")
                self.assertEqual((code, out, "Traceback" in err), (2, "", False))
                self.assertTrue(err.startswith("architecture_graph_check: "), err)
                self.assertIn(pattern, err)
        self.assertEqual((os.listdir(locked), outside.exists()), ([], False))
        self.assertEqual(repo.run("--write-baseline")[0], 0)
        self.assertEqual(stat.S_IMODE(repo.baseline.stat().st_mode), 0o600)


def _sarif(repo: _GraphRepo, *extra: str) -> tuple[int, str, dict[str, Any]]:
    target = repo.root / "build" / "arch.sarif"
    target.parent.mkdir(exist_ok=True)
    code, out, err = repo.run("--sarif", str(target), *extra)
    return code, out + err, json.loads(target.read_text(encoding="utf-8"))


class TestGraphSarif(unittest.TestCase):
    def test_new_and_baselined_violations_gate_through_the_sarif_parser(self):
        repo = _GraphRepo(self, "go", GO_PACKAGES)
        dom, cmd = f"{GO_MOD}/internal/domain", f"{GO_MOD}/cmd/app"
        repo.set_baseline({"pure_core_modules": [f"{GO_MOD}/internal"], "pure_core_violations": [[dom, "net/http"]],
                           "forbidden_edges": [{"from": f"{GO_MOD}/cmd", "to": "github.com/spf13"}]})
        code, out, log = _sarif(repo)
        self.assertEqual(code, 1, out)
        run = log["runs"][0]
        self.assertEqual((log["version"], run["tool"]["driver"]["name"]), ("2.1.0", "factonio-architecture-graph-check"))
        ids = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
        self.assertEqual(ids, ["adp-cycle", "baseline-ratchet", "forbidden-edge", "go-ignored-files",
                               "layer-unmapped-module", "layer-upward-import", "pure-core-import"])
        rows = [(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"], "suppressions" in r,
                 ids[r["ruleIndex"]] == r["ruleId"]) for r in run["results"]]
        self.assertEqual(rows, [("forbidden-edge", "cmd/app/a.go", False, True),
                                ("go-ignored-files", "internal/domain/a.go", False, True),
                                ("pure-core-import", "internal/domain/a.go", True, True)])
        self.assertEqual(run["results"][0]["message"]["text"],
                         f"new forbidden edge: {cmd} -> github.com/spf13/cobra (rule {GO_MOD}/cmd -> github.com/spf13)")
        self.assertEqual(run["results"][2]["suppressions"], [{"justification": "recorded in the architecture graph "
                                                              "baseline", "kind": "external", "status": "accepted"}])
        metrics = _parsed(log)
        self.assertEqual((metrics["error_count"], metrics["suppressed_count"]), (2, 1))

    def test_deterministic_private_write_and_report_gate(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        repo.set_baseline({"pure_core_modules": ["app-core"]})
        repo.recorded()
        rel = "build/factonio/architecture-rust.sarif"
        (repo.root / "build" / "factonio").mkdir(parents=True)
        first = repo.run("--sarif", str(repo.root / rel))
        data = (repo.root / rel).read_bytes()
        self.assertEqual((first, repo.run("--sarif", str(repo.root / rel)), (repo.root / rel).read_bytes()),
                         ((0, "architecture_graph_check: no new violations\n", ""), first, data))
        self.assertEqual(stat.S_IMODE((repo.root / rel).stat().st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(repo.root / "build" / "factonio")), ["architecture-rust.sarif"])
        config = reports.report_config({"kind": "architecture", "report": {"parser": "sarif", "path": rel}})
        assert config is not None
        gated = reports.gate_report(repo.root, config, timed_out=False)
        self.assertTrue(gated["ok"], gated)
        self.assertEqual((gated["metrics"]["error_count"], gated["metrics"]["suppressed_count"]), (0, 1))
        self.assertIn('"uri": "app-core/Cargo.toml"', data.decode())

    def test_unsafe_sarif_paths_exit_2_writing_nothing(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        outside = tempfile.TemporaryDirectory(prefix="arch-outside-")
        self.addCleanup(outside.cleanup)
        victim = repo.root / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        (repo.root / "link.sarif").symlink_to(victim)
        (repo.root / "escape").symlink_to(outside.name)
        for path, pattern in ((str(Path(outside.name) / "x.sarif"), "outside the root"),
                              (str(repo.root / "escape" / "x.sarif"), "outside the root"),
                              (str(repo.root / "missing" / "x.sarif"), "Errno"),
                              (str(repo.root / "link.sarif"), "not a regular file")):
            with self.subTest(path=path):
                code, out, err = repo.run("--sarif", path)
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, f"^architecture_graph_check: .*{pattern}")
        self.assertEqual((os.listdir(outside.name), victim.read_text(encoding="utf-8")), ([], "keep"))

    def test_intermediate_symlinks_below_the_root_are_refused(self):
        repo = _GraphRepo(self, "rust", CARGO_META)
        (repo.root / "real" / "sub").mkdir(parents=True)
        (repo.root / "alias").symlink_to("real")
        (repo.root / "real" / "self").symlink_to(".")
        for args in (("--sarif", "alias/sub/nested.sarif"), ("--sarif", "real/self/sub/nested.sarif"),
                     ("--baseline", "alias/sub/base.json", "--write-baseline")):
            with self.subTest(args=args):
                code, out, err = repo.run(*(str(repo.root / a) if "/" in a else a for a in args))
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, "^architecture_graph_check: .*Errno")
        self.assertEqual(os.listdir(repo.root / "real" / "sub"), [])
        self.assertEqual(repo.run("--sarif", str(repo.root / "real" / "sub" / "nested.sarif"))[0], 0)


def _cargo_runs() -> bool:
    try:
        return subprocess.run(["cargo", "--version"], capture_output=True, timeout=60, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@unittest.skipUnless(_cargo_runs(), "no runnable cargo toolchain")
class TestRealCargoMetadata(unittest.TestCase):
    def test_a_member_named_like_a_crates_io_dependency(self):
        tmp = tempfile.TemporaryDirectory(prefix="arch-cargo-")
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name))
        package = '[package]\nname = "{}"\nversion = "{}"\nedition = "2021"\n\n[dependencies]\n{}\n'
        files = {"Cargo.toml": '[workspace]\nmembers = ["crates/serde", "crates/app"]\nresolver = "2"\n',
                 "crates/serde/Cargo.toml": package.format("serde", "99.0.0", 'app = { path = "../app" }'),
                 "crates/app/Cargo.toml": package.format("app", "0.1.0", 'serde = "1"'),
                 "crates/serde/src/lib.rs": "", "crates/app/src/lib.rs": ""}
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        baseline = root / "baseline.json"
        baseline.write_text(json.dumps({"forbidden_edges": [{"from": "app", "to": "serde"}]}), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "FACTONIO_BASE_REF"}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            code = graph.main(["--source", "rust", "--root", str(root), "--baseline", str(baseline), "--json"])
        self.assertEqual((code, err.getvalue()), (1, ""))
        self.assertEqual(json.loads(out.getvalue())["violations"], ["new forbidden edge: app -> serde (rule app -> "
                                                                    "serde)"])


@unittest.skipUnless(shutil.which("go"), "go is not on PATH")
class TestRealGoList(unittest.TestCase):
    def test_a_real_module_end_to_end(self):
        tmp = tempfile.TemporaryDirectory(prefix="arch-go-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name))
        files = {"go.mod": "module example.com/real\n\ngo 1.21\n",
                 "domain/model.go": 'package domain\n\nimport "os/exec"\n\nvar Cmd = exec.Command\n',
                 "adapters/db.go": 'package adapters\n\nimport "example.com/real/domain"\n\nvar X = domain.Cmd\n',
                 "domain/model_test.go": 'package domain\n\nimport "testing"\n\nfunc TestX(t *testing.T) {}\n'}
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        baseline = root / "baseline.json"
        baseline.write_text(json.dumps({"layers": ["domain", "adapters"], "fail_on_unmapped": True, "module_layers": {
            "example.com/real/domain": "domain", "example.com/real/adapters": "adapters"},
            "pure_core_modules": ["example.com/real/domain"]}), encoding="utf-8")

        def run(*extra: str) -> tuple[int, str, str]:
            out, err = io.StringIO(), io.StringIO()
            env = {k: v for k, v in os.environ.items() if k not in ("FACTONIO_BASE_REF", "GOFLAGS", "GOWORK")}
            with mock.patch.dict(os.environ, {**env, "GOWORK": "off"}, clear=True), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = graph.main(["--source", "go", "--root", str(root), "--baseline", str(baseline), *extra])
            return code, out.getvalue(), err.getvalue()

        self.assertEqual(run(), (1, "new forbidden import in pure-core module example.com/real/domain: os/exec\n", ""))
        self.assertEqual(run("--write-baseline")[0], 0)
        self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["pure_core_violations"],
                         [["example.com/real/domain", "os/exec"]])
        self.assertEqual(run("--sarif", str(root / "out.sarif"))[0], 0)
        log = json.loads((root / "out.sarif").read_text(encoding="utf-8"))
        self.assertEqual([(r["ruleId"], r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"])
                          for r in log["runs"][0]["results"]], [("pure-core-import", "domain/model.go")])
        (root / "domain" / "bad.go").write_text('package domain\n\nimport "example.com/nope"\n', encoding="utf-8")
        code, out, err = run()
        self.assertEqual((code, out), (2, ""))
        self.assertIn("go list -json ./... failed", err)


class TestScaffoldArchStarter(unittest.TestCase):
    def setUp(self) -> None:
        self._home = isolated_hermes_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.repo = self.home / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")

    def test_writes_both_files_then_refuses_without_touching_them(self):
        harness = self.repo / ".factonio" / "harness.json"
        harness.parent.mkdir()
        harness.write_text("{}\n", encoding="utf-8")
        res = prove.scaffold_arch_starter(str(self.repo), stack="go")
        self.assertEqual(list(res), ["ok", "written", "dry_run", "repo", "repo_path", "stack", "files", "run_check",
                                     "next_steps", "suggested_hook"])
        kit = starter.render_arch_starter("go", TEMPLATE_GRAPH.read_text(encoding="utf-8"))
        self.assertEqual((res["ok"], res["written"], res["dry_run"], res["stack"], res["repo_path"]),
                         (True, True, False, "go", str(self.repo.resolve())))
        self.assertEqual((res["files"], res["run_check"], res["next_steps"], res["suggested_hook"]),
                         ([{"path": f["path"], "role": f["role"]} for f in kit["files"]], kit["run_check"],
                          kit["next_steps"], kit["suggested_hook"]))
        for f in kit["files"]:
            self.assertEqual((self.repo / f["path"]).read_text(encoding="utf-8"), f["content"])
        self.assertEqual(harness.read_text(encoding="utf-8"), "{}\n")
        before = (self.repo / ".factonio" / "architecture_graph_baseline.json").read_bytes()
        again = prove.scaffold_arch_starter(str(self.repo), stack="rust")
        self.assertEqual((again["ok"], again["refused"], again["written"], again["existing"]), (
            False, True, False, [".factonio/architecture_graph_check.py", ".factonio/architecture_graph_baseline.json"]))
        self.assertEqual((self.repo / ".factonio" / "architecture_graph_baseline.json").read_bytes(), before)

    def test_dry_run_one_existing_target_and_symlinked_factonio_write_nothing(self):
        res = prove.scaffold_arch_starter(str(self.repo), stack="rust", dry_run=True)
        self.assertEqual((res["ok"], res["written"], res["files"]),
                         (True, False, starter.render_arch_starter("rust", TEMPLATE_GRAPH.read_text("utf-8"))["files"]))
        self.assertFalse((self.repo / ".factonio").exists())
        (self.repo / ".factonio").mkdir()
        (self.repo / ".factonio" / "architecture_graph_baseline.json").symlink_to(self.home / "missing")
        res = prove.scaffold_arch_starter(str(self.repo), stack="go")
        self.assertEqual((res["refused"], res["existing"]), (True, [".factonio/architecture_graph_baseline.json"]))
        self.assertEqual(os.listdir(self.repo / ".factonio"), ["architecture_graph_baseline.json"])
        shutil.rmtree(self.repo / ".factonio")
        (self.home / "elsewhere").mkdir()
        (self.repo / ".factonio").symlink_to(self.home / "elsewhere")
        res = prove.scaffold_arch_starter(str(self.repo), stack="go")
        self.assertEqual((res["refused"], res["existing"], res["error"]),
                         (True, [".factonio"], ".factonio is a symlink or not a directory: .factonio"))
        self.assertEqual(os.listdir(self.home / "elsewhere"), [])
        with self.assertRaisesRegex(ValueError, "--stack must be one of go, rust"):
            prove.scaffold_arch_starter(str(self.repo), stack="python")

    def test_a_failed_write_rolls_back_everything(self):
        real = prove._write_new
        calls: list[str] = []

        def flaky(dir_fd: int, name: str, content: str, created: list[str]) -> None:
            calls.append(name)
            if len(calls) == 2:
                raise OSError("disk full")
            real(dir_fd, name, content, created)

        with mock.patch.object(prove, "_write_new", flaky), self.assertRaisesRegex(OSError, "disk full"):
            prove.scaffold_arch_starter(str(self.repo), stack="go")
        self.assertFalse((self.repo / ".factonio").exists())

    def test_the_suggested_hook_runs_and_its_sarif_gates(self):
        res = prove.scaffold_arch_starter(str(self.repo), stack="rust")
        stub = _GraphRepo(self, "rust", CARGO_META)
        stub.set_payload(json.loads(json.dumps(CARGO_META).replace("@ROOT@", str(self.repo.resolve()))))
        env = {**os.environ, "PATH": f"{stub.bin}{os.pathsep}{os.environ.get('PATH', '')}",
               "ARCH_STUB_OUT": str(stub.out), "ARCH_STUB_LOG": str(stub.log)}
        env.pop("FACTONIO_BASE_REF", None)
        proc = subprocess.run(["sh", "-c", res["suggested_hook"]["command"]], cwd=str(self.repo), env=env,
                              capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr),
                         (0, "architecture_graph_check: no new violations\n", ""))
        config = reports.report_config(res["suggested_hook"])
        assert config is not None
        gated = reports.gate_report(self.repo, config, timed_out=False)
        self.assertTrue(gated["ok"], gated)
        self.assertEqual(gated["metrics"]["error_count"], 0)


TEMPLATE_GRAPH = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates" / "architecture_graph_check.py"


if __name__ == "__main__":
    unittest.main()
