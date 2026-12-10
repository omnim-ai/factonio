"""Python architecture checker template (`.factonio/architecture_check.py`): `layers` / `module_layers` /
`fail_on_unmapped` / `forbidden_edges` rules, their baselined violation arrays, fail-closed rule validation,
rule-preserving `--write-baseline`, the `--base` shrink-only ratchet (real temp git repos) and `--sarif` output
(checked with the `sarif` Report Parser and `reports.gate_report`), over real temp source trees."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests._harness_fixtures import _commit_all, _git

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.sarif import SarifReportParser
from factonio.harness import reports
from factonio.harness.profiles import compute_python_architecture_baseline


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


if __name__ == "__main__":
    unittest.main()
