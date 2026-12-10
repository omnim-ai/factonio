"""Python architecture checker template (`.factonio/architecture_check.py`): `layers` / `module_layers` /
`fail_on_unmapped` / `forbidden_edges` rules, their baselined violation arrays, fail-closed rule validation and
rule-preserving `--write-baseline`, over real temp source trees."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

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

    def run(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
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


if __name__ == "__main__":
    unittest.main()
