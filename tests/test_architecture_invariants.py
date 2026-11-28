"""Static architecture invariants for Factonio's production modules (AST only; nothing is imported).

Pins the layered module graph from the SOLID refactor: no internal import cycles (top-level, and
top-level plus function-local lazy imports combined), no cross-module ``_private`` imports or
``module._private`` attribute reads, the 5-layer DAG, one read-only `kanban.db` opener, one
full-SHA regex, and the `pyproject.toml` Ruff + mypy quality floor enforced by CI and the harness.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
_NON_PRODUCTION = {"tests", "tools", "docs", "skills", "desktop", "__pycache__"}


def _production_files() -> dict[str, Path]:
    """``{module name: path}``; the package ``__init__`` is ``""``, `dashboard/plugin_api.py` is dotted."""
    mods: dict[str, Path] = {}
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in _NON_PRODUCTION or any(p.startswith(".") for p in rel.parts):
            continue
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mods[".".join(parts)] = path
    return mods


MODULES = _production_files()


def _package_of(mod: str) -> list[str]:
    is_pkg = MODULES[mod].name == "__init__.py"
    parts = mod.split(".") if mod else []
    return parts if is_pkg else parts[:-1]


def _dynamic_module(node: ast.AST) -> str | None:
    """Target of ``importlib.import_module(f"{_PKG_NAME}.x")`` (the dashboard's loader), else ``None``."""
    if not (isinstance(node, ast.Call) and node.args and getattr(node.func, "attr", None) == "import_module"):
        return None
    arg = node.args[0]
    if isinstance(arg, ast.JoinedStr) and arg.values and isinstance(arg.values[-1], ast.Constant):
        tail = str(arg.values[-1].value)
        if tail.startswith("."):
            return tail[1:] if tail[1:] in MODULES else None
    return None


class _Scan(NamedTuple):
    top: set[str]
    lazy: set[str]
    private: list[str]


def _import_from_target(mod: str, node: ast.ImportFrom) -> str | None:
    """Internal module named by ``from <x> import ...`` (relative or absolute ``factonio.``), else ``None``."""
    if node.level:
        base = _package_of(mod)
        base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
        return ".".join(base + ([node.module] if node.module else []))
    if node.module and (node.module == "factonio" or node.module.startswith("factonio.")):
        return node.module[len("factonio"):].lstrip(".")
    return None


def _is_private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


class _Scanner:
    """Collects one module's internal import edges, import aliases and cross-module private accesses."""

    def __init__(self, mod: str, tree: ast.Module) -> None:
        self.mod = mod
        self.toplevel: set[int] = set()
        for stmt in tree.body:
            nodes = ast.walk(stmt) if isinstance(stmt, (ast.If, ast.Try)) else [stmt]
            self.toplevel.update(id(n) for n in nodes)
        self.top: set[str] = set()
        self.lazy: set[str] = set()
        self.private: list[str] = []
        self.aliases: dict[str, str] = {}

    def add(self, target: str, node: ast.AST) -> None:
        if target != self.mod:
            (self.top if id(node) in self.toplevel else self.lazy).add(target)

    def import_from(self, node: ast.ImportFrom) -> None:
        target = _import_from_target(self.mod, node)
        if target is None:
            return
        for alias in node.names:
            sub = f"{target}.{alias.name}" if target else alias.name
            if sub in MODULES:
                self.add(sub, node)
                self.aliases[alias.asname or alias.name] = sub
            elif target in MODULES:
                self.add(target, node)
                if _is_private(alias.name) and target != self.mod:
                    self.private.append(f"{self.mod}:{node.lineno} from {target} import {alias.name}")

    def import_(self, node: ast.Import) -> None:
        for alias in node.names:
            name = alias.name[len("factonio."):] if alias.name.startswith("factonio.") else None
            if name in MODULES:
                self.add(name, node)

    def assign(self, node: ast.Assign) -> None:
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target = _dynamic_module(node.value)
            if target is not None:
                self.add(target, node)
                self.aliases[node.targets[0].id] = target

    def attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.value, ast.Name) and node.value.id in self.aliases and _is_private(node.attr):
            self.private.append(f"{self.mod}:{node.lineno} {self.aliases[node.value.id]}.{node.attr}")


def _scan(mod: str) -> _Scan:
    """Internal import edges (``top`` / ``lazy``) and cross-module private name accesses."""
    tree = ast.parse(MODULES[mod].read_text(encoding="utf-8"))
    scanner = _Scanner(mod, tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            scanner.import_from(node)
        elif isinstance(node, ast.Import):
            scanner.import_(node)
        elif isinstance(node, ast.Assign):
            scanner.assign(node)
    # Aliases are complete only after every import is seen, so attribute reads are a second pass.
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            scanner.attribute(node)
    return _Scan(scanner.top, scanner.lazy, scanner.private)


SCANS = {mod: _scan(mod) for mod in MODULES}


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components with more than one module (Tarjan)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[list[str]] = []
    counter = [0]

    def visit(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                out.append(sorted(comp))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return out


def _source(name: str) -> str:
    return MODULES[name].read_text(encoding="utf-8")


class TestImportGraph(unittest.TestCase):
    def test_scanner_sees_every_production_module(self):
        for name in ("vocabulary", "validators", "git_cli", "store_kanban", "verification", "metrics",
                     "orchestrator", "repos", "trail", "dashboard.plugin_api", ""):
            self.assertIn(name, MODULES)
        self.assertIn("metrics", SCANS["dashboard.plugin_api"].top, "dynamic import_module edges are scanned")

    def test_no_top_level_import_cycles(self):
        self.assertEqual(_cycles({m: set(s.top) for m, s in SCANS.items()}), [])

    def test_no_cycles_including_lazy_imports(self):
        combined = {m: set(s.top) | set(s.lazy) for m, s in SCANS.items()}
        self.assertEqual(_cycles(combined), [])

    def test_cycle_detector_reports_a_lazy_cycle(self):
        self.assertEqual(_cycles({"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}}), [["a", "b", "c"]])

    def test_no_cross_module_private_imports(self):
        found = [p for s in SCANS.values() for p in s.private]
        self.assertEqual(found, [])

    def test_leaf_layer_imports_only_the_leaf_layer(self):
        allowed = {
            "vocabulary": set(),
            "git_cli": set(),
            "validators": {"vocabulary"},
            "store_kanban": {"vocabulary"},
        }
        for mod, deps in allowed.items():
            edges = set(SCANS[mod].top) | set(SCANS[mod].lazy)
            self.assertEqual(edges - deps, set(), mod)

    def test_layer_dependencies_point_down(self):
        forbidden = {
            "config": {"trail", "metrics", "verification", "arena", "harness", "repos", "orchestrator", "issues"},
            "trail": {"repos", "metrics", "verification", "arena", "harness", "orchestrator", "issues", "watchdog"},
            "verification": {"metrics", "arena", "harness", "repos", "orchestrator", "issues", "watchdog"},
            "arena": {"orchestrator", "metrics", "repos", "issues"},
            "metrics": {"orchestrator", "repos", "issues", "watchdog"},
            "harness": {"orchestrator", "metrics", "repos", "issues", "arena"},
            "repos": {"orchestrator", "issues", "watchdog"},
        }
        for mod, bad in forbidden.items():
            edges = set(SCANS[mod].top) | set(SCANS[mod].lazy)
            self.assertEqual(edges & bad, set(), mod)


class TestSingleSources(unittest.TestCase):
    def test_single_kanban_read_only_opener(self):
        # `trail/store.py` opens its own `trail.db` read-only; every `kanban.db` opener is `store_kanban.py`.
        holders = sorted(m for m in MODULES if "?mode=ro" in _source(m))
        self.assertEqual(holders, ["store_kanban", "trail.store"])
        self.assertIn('f"{path.resolve().as_uri()}?mode=ro"', _source("store_kanban"))
        raw_uri = [m for m in MODULES if re.search(r"""f["']file:""", _source(m))]
        self.assertEqual(raw_uri, [], "kanban.db URIs must come from Path.as_uri() in store_kanban")

    def test_single_full_sha_regex(self):
        definers = []
        for mod in MODULES:
            for node in ast.walk(ast.parse(_source(mod))):
                is_compile = isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and getattr(
                    node.value.func, "attr", None
                ) == "compile"
                if is_compile:
                    for target in node.targets:
                        if isinstance(target, ast.Name) and re.fullmatch(r"_?(FULL_)?SHA_RE", target.id):
                            definers.append(f"{mod}.{target.id}")
        self.assertEqual(definers, ["validators.FULL_SHA_RE"])
        hex40 = re.compile(r"\[0-9a-f(?:A-F)?\]\{40\}")
        offenders = [m for m in MODULES if m not in ("validators", "eval_skills") and hex40.search(_source(m))]
        # eval_skills keeps a rubric *text detector* (`\b[0-9a-f]{40}\b|head_sha`), not a validator.
        self.assertEqual(offenders, [])

    def test_single_git_and_gh_subprocess_seam(self):
        raw_argv = re.compile(r"""\[\s*["'](?:git|gh)["']\s*,""")
        offenders = [m for m in MODULES if m != "git_cli" and raw_argv.search(_source(m))]
        self.assertEqual(offenders, [], "git/gh argv must be built by git_cli")


# Strict 5-layer DAG (spec "Shape A"): a module may import only from its own layer or below.
LAYERS: dict[str, int] = {
    "vocabulary": 0, "validators": 0, "git_cli": 0, "store_kanban": 0,
    "config": 1, "trail": 1,
    "verification": 2, "harness": 2, "arena": 2, "metrics": 2, "profile_setup": 2, "eval_skills": 2,
    "repos": 3, "watchdog": 3, "issues": 3, "orchestrator": 3,
    "commands": 4, "agent_tools": 4, "dashboard": 4, "": 4,
}


def _layer(mod: str) -> int:
    return LAYERS[mod.split(".")[0]]


class TestLayeredDag(unittest.TestCase):
    def test_every_production_module_has_a_layer(self):
        self.assertEqual(sorted(m for m in MODULES if m.split(".")[0] not in LAYERS), [])

    def test_imports_never_point_up_a_layer(self):
        upward = sorted(
            f"{mod} (L{_layer(mod)}) -> {dep} (L{_layer(dep)})"
            for mod, scan in SCANS.items()
            for dep in scan.top | scan.lazy
            if _layer(dep) > _layer(mod)
        )
        self.assertEqual(upward, [])

    def test_eval_skills_standalone_import_closure_is_stdlib_only(self):
        # `python3 -S` drops site-packages, so any non-stdlib import in eval_skills' closure fails here.
        proc = subprocess.run(
            [sys.executable, "-S", str(ROOT / "tools" / "eval_skills.py"), "bloat", "skills/implement", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsInstance(json.loads(proc.stdout), dict)


class TestQualityFloor(unittest.TestCase):
    def setUp(self):
        self.pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_ruff_selects_bugbear_and_complexity_with_a_bounded_threshold(self):
        lint = self.pyproject["tool"]["ruff"]["lint"]
        self.assertTrue({"E9", "F", "B", "C901"} <= set(lint["select"]), lint["select"])
        self.assertLessEqual(lint["mccabe"]["max-complexity"], 15)
        self.assertEqual(lint.get("ignore", []), [])
        # The only per-file ignore is FastAPI's Query(...)/Depends(...) default idiom.
        self.assertEqual(lint.get("per-file-ignores", {}), {"dashboard/plugin_api.py": ["B008"]})

    def test_mypy_files_exist_and_cover_the_typed_core(self):
        mypy = self.pyproject["tool"]["mypy"]
        files = mypy["files"]
        self.assertEqual([f for f in files if not (ROOT / f).exists()], [])
        for core in ("vocabulary.py", "validators.py", "git_cli.py", "store_kanban.py", "config.py",
                     "verification.py", "trail", "repos"):
            self.assertIn(core, files)
        self.assertTrue(mypy["check_untyped_defs"])
        self.assertTrue(mypy["warn_unused_ignores"])

    def test_ci_and_required_harness_hooks_run_the_floor_without_extra_arguments(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        for cmd in ("uvx ruff check .", "uvx mypy"):
            self.assertRegex(ci, rf"(?m)^\s+run: {re.escape(cmd)}$")
        self.assertNotIn("--select", ci)
        manifest = json.loads((ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        hooks = {h["name"]: h for h in manifest["hooks"]}
        for name, cmd in (("ruff-static", "uvx ruff check ."), ("mypy-core", "uvx mypy")):
            self.assertEqual(hooks[name]["command"], cmd)
            self.assertEqual(hooks[name]["kind"], "static_check")
            self.assertFalse(hooks[name]["optional"])
            self.assertIn(cmd, manifest["phases"]["drive"])


if __name__ == "__main__":
    unittest.main()
