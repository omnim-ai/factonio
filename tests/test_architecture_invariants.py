"""Static architecture invariants for Factonio's production modules (AST only; nothing is imported).

Pins the layered module graph from the SOLID refactor: no internal import cycles (top-level, and
top-level plus function-local lazy imports combined), no cross-module ``_private`` imports or
``module._private`` attribute reads, the 5-layer DAG, one read-only `kanban.db` opener, one
full-SHA regex, ratcheted Pure Core (no new I/O imports in pure-core modules) and Stable Dependencies
(no new edge onto a less stable module), and the `pyproject.toml` Ruff + mypy quality floor enforced by CI and
the harness (including the required `property-tests` and `code-health` hooks).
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
# `templates/` holds standalone reference files materialized into other repositories, never imported here.
_NON_PRODUCTION = {"tests", "tools", "docs", "skills", "desktop", "desktop-src", "scripts", "node_modules", "templates", "__pycache__"}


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


class _Tarjan:
    """Tarjan SCC state; ``out`` collects components with more than one module."""

    def __init__(self, graph: dict[str, set[str]]) -> None:
        self.graph = graph
        self.index: dict[str, int] = {}
        self.low: dict[str, int] = {}
        self.stack: list[str] = []
        self.on_stack: set[str] = set()
        self.out: list[list[str]] = []

    def visit(self, v: str) -> None:
        self.index[v] = self.low[v] = len(self.index)
        self.stack.append(v)
        self.on_stack.add(v)
        for w in sorted(self.graph.get(v, ())):
            if w not in self.index:
                self.visit(w)
                self.low[v] = min(self.low[v], self.low[w])
            elif w in self.on_stack:
                self.low[v] = min(self.low[v], self.index[w])
        if self.low[v] == self.index[v]:
            self._pop_component(v)

    def _pop_component(self, v: str) -> None:
        comp = []
        while True:
            w = self.stack.pop()
            self.on_stack.discard(w)
            comp.append(w)
            if w == v:
                break
        if len(comp) > 1:
            self.out.append(sorted(comp))


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components with more than one module (Tarjan)."""
    tarjan = _Tarjan(graph)
    for v in sorted(graph):
        if v not in tarjan.index:
            tarjan.visit(v)
    return tarjan.out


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
            "summaries": {"trail", "repos", "metrics", "verification", "arena", "harness", "orchestrator", "issues",
                          "watchdog", "store_kanban"},
            "verification": {"metrics", "arena", "harness", "repos", "orchestrator", "issues", "watchdog"},
            "formal_verification": {"verification", "metrics", "arena", "harness", "repos", "orchestrator", "issues",
                                    "watchdog", "config", "trail", "git_cli", "store_kanban", "validators"},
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
        # `trail/store.py` / `summaries/store.py` open their own `trail.db` / `summaries.db` read-only; every
        # `kanban.db` opener is `store_kanban.py`.
        holders = sorted(m for m in MODULES if "?mode=ro" in _source(m))
        self.assertEqual(holders, ["store_kanban", "summaries.store", "trail.store"])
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
    "config": 1, "trail": 1, "summaries": 1,
    "verification": 2, "formal_verification": 2, "harness": 2, "harness_profiles": 2, "arena": 2, "metrics": 2, "profile_setup": 2, "eval_skills": 2,
    "repos": 3, "watchdog": 3, "issues": 3, "orchestrator": 3, "summary_hooks": 3,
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
            [sys.executable, "-S", str(ROOT / "tools" / "eval_skills.py"), "bloat", "skills/build", "--json"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIsInstance(json.loads(proc.stdout), dict)


IO_IMPORTS = frozenset({
    "subprocess", "socket", "urllib", "http", "sqlite3", "ftplib", "smtplib", "ssl", "shutil", "tempfile",
    "fcntl", "multiprocessing", "asyncio", "webbrowser",
})
# Pure-core modules and their ratcheted legacy I/O imports: a new import fails, and so does a stale entry.
PURE_CORE_RATCHET: dict[str, frozenset[str]] = {
    "vocabulary": frozenset(),
    "validators": frozenset(),
    "trail.render": frozenset(),
    "harness_profiles": frozenset(),
    "verification": frozenset(),
    "formal_verification": frozenset(),
    "harness.schema": frozenset(),
    "harness.markdown": frozenset(),
    "summaries.core": frozenset(),
}


def _io_imports(source: str) -> set[str]:
    """Top-level names of stdlib I/O modules imported anywhere in ``source`` (lazy imports included)."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            found.add(node.module.split(".")[0])
    return found & IO_IMPORTS


class TestPureCore(unittest.TestCase):
    def test_pure_core_modules_gain_no_io_imports(self):
        for mod, allowed in PURE_CORE_RATCHET.items():
            found = _io_imports(_source(mod))
            self.assertEqual(found - allowed, set(), f"{mod}: new I/O import")
            self.assertEqual(allowed - found, set(), f"{mod}: stale ratchet entry, tighten PURE_CORE_RATCHET")

    def test_summaries_core_imports_only_vocabulary(self):
        self.assertEqual(set(SCANS["summaries.core"].top) | set(SCANS["summaries.core"].lazy), {"vocabulary"})

    def test_io_scanner_sees_lazy_and_dotted_imports(self):
        src = "import os\nfrom urllib import parse\n\ndef f():\n    import subprocess.x\n    from .sqlite3 import y\n"
        self.assertEqual(_io_imports(src), {"urllib", "subprocess"})


def _instability(graph: dict[str, set[str]]) -> dict[str, tuple[int, int]]:
    """``{module: (Ce, Ca + Ce)}`` so ``I = Ce / (Ca + Ce)`` compares without float rounding."""
    afferent = {m: 0 for m in graph}
    for deps in graph.values():
        for dep in deps:
            afferent[dep] = afferent.get(dep, 0) + 1
    return {m: (len(graph.get(m, ())), len(graph.get(m, ())) + afferent.get(m, 0)) for m in afferent}


def _sdp_violations(graph: dict[str, set[str]], sources: set[str] | None = None) -> set[tuple[str, str]]:
    """Edges ``a -> b`` (``a`` in ``sources``) onto a less stable module: ``I(b) > I(a)``."""
    inst = _instability(graph)
    return {
        (a, b) for a, deps in graph.items() if sources is None or a in sources for b in deps
        if inst[b][0] * inst[a][1] > inst[a][0] * inst[b][1]
    }


# Per-module legacy SDP violations (none left: `metrics/` split into `kpi` / `cards` behind its facade).
SDP_RATCHET: frozenset[tuple[str, str]] = frozenset()


class TestStableDependencies(unittest.TestCase):
    def setUp(self):
        self.graph = {m: set(s.top) | set(s.lazy) for m, s in SCANS.items()}

    def test_component_graph_has_zero_sdp_violations(self):
        components: dict[str, set[str]] = {}
        for mod, deps in self.graph.items():
            comp = mod.split(".")[0]
            components.setdefault(comp, set()).update(d.split(".")[0] for d in deps if d.split(".")[0] != comp)
        self.assertEqual(set(components), set(LAYERS))
        self.assertEqual(_sdp_violations(components), set())

    def test_module_graph_sdp_is_ratcheted(self):
        # Package facades (`__init__` re-export modules) depend on their own volatile submodules by design.
        non_facade = {m for m in self.graph if MODULES[m].name != "__init__.py"}
        found = _sdp_violations(self.graph, non_facade)
        self.assertEqual(found - SDP_RATCHET, set(), "new instability-inverting edge")
        self.assertEqual(SDP_RATCHET - found, set(), "stale SDP ratchet entry, tighten SDP_RATCHET")

    def test_sdp_detector_flags_a_dependency_on_a_less_stable_module(self):
        # `stable` (I = 1/3, two dependents) must not depend on `volatile` (I = 2/3): only that edge is reported.
        graph = {"x": {"stable"}, "y": {"stable"}, "stable": {"volatile"}, "volatile": {"p", "q"}, "p": set(),
                 "q": set()}
        self.assertEqual(_sdp_violations(graph), {("stable", "volatile")})
        self.assertEqual(_sdp_violations(graph, {"x", "y"}), set())


class TestQualityFloor(unittest.TestCase):
    def setUp(self):
        self.pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_ruff_selects_bugbear_and_complexity_with_a_bounded_threshold(self):
        lint = self.pyproject["tool"]["ruff"]["lint"]
        self.assertTrue({"E9", "F", "B", "C901"} <= set(lint["select"]), lint["select"])
        self.assertLessEqual(lint["mccabe"]["max-complexity"], 10)
        self.assertEqual(lint.get("ignore", []), [])
        # The only per-file ignore is FastAPI's Query(...)/Depends(...) default idiom.
        self.assertEqual(lint.get("per-file-ignores", {}), {"dashboard/plugin_api.py": ["B008"]})

    def test_mypy_files_exist_and_cover_the_typed_core(self):
        mypy = self.pyproject["tool"]["mypy"]
        files = mypy["files"]
        self.assertEqual([f for f in files if not (ROOT / f).exists()], [])
        for core in ("vocabulary.py", "validators.py", "git_cli.py", "store_kanban.py", "config.py",
                     "verification.py", "trail", "repos", "harness", "orchestrator"):
            self.assertIn(core, files)
        self.assertTrue(mypy["check_untyped_defs"])
        self.assertTrue(mypy["warn_unused_ignores"])
        self.assertIs(mypy["explicit_package_bases"], True)
        self.assertIs(mypy["warn_redundant_casts"], True)

    def test_mypy_files_cover_every_production_module_and_verification_tool(self):
        files = set(self.pyproject["tool"]["mypy"]["files"])
        top_level = {p.relative_to(ROOT).as_posix() for p in MODULES.values() if p.parent == ROOT}
        packages = {p.relative_to(ROOT).parts[0] for p in MODULES.values() if p.parent != ROOT}
        self.assertIn("__init__.py", top_level)
        self.assertTrue({"dashboard", "harness", "metrics", "orchestrator", "repos", "trail"} <= packages, packages)
        self.assertEqual(sorted(top_level - files), [])
        self.assertEqual(sorted(packages - files), [])
        self.assertIn("tools", files)
        tools = {p.relative_to(ROOT).as_posix() for p in (ROOT / "tools").glob("*.py")}
        self.assertTrue({"tools/capture_readme_media.py", "tools/check_repo_integrity.py",
                         "tools/code_health_check.py", "tools/eval_skills.py", "tools/formal_trace_check.py",
                         "tools/mutation_check.py"} <= tools, tools)
        self.assertEqual(sorted(t for t in tools if t not in files and t.split("/")[0] not in files), [])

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

    def test_property_and_code_health_hooks_are_required_and_wired_into_ci(self):
        manifest = json.loads((ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        hooks = {h["name"]: h for h in manifest["hooks"]}
        prop = hooks["property-tests"]
        self.assertEqual((prop["kind"], prop["optional"]), ("property_test", False))
        self.assertEqual(prop["command"], "uv run --with hypothesis==6.131.9 python3 -m unittest tests/property_tests.py -v")
        # Not `test_*.py`: plain `unittest discover -s tests` stays free of third-party dependencies.
        self.assertTrue((ROOT / "tests" / "property_tests.py").is_file())
        health = hooks["code-health"]
        self.assertEqual((health["kind"], health["optional"], health["command"]),
                         ("code_health", False, "python3 tools/code_health_check.py"))
        self.assertEqual((health["max_crap"], health["max_clone_percent"], health["changed_only"]), (10, 5, True))
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        for needle in ("coverage==7.8.0", 'FACTONIO_COVERAGE_JSON="$COV_DIR/coverage.json"', "--run-hooks"):
            self.assertIn(needle, ci)
        self.assertIn("harness_profiles.py", self.pyproject["tool"]["mypy"]["files"])

    def test_mutation_core_hook_and_manifest_are_required_and_wired_into_ci(self):
        manifest = json.loads((ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        hook = {h["name"]: h for h in manifest["hooks"]}["mutation-core"]
        self.assertEqual((hook["kind"], hook["optional"], hook["command"]),
                         ("mutation", False, "python3 tools/mutation_check.py"))
        self.assertEqual((hook["manifest_path"], hook["min_kill_rate"], hook["max_mutants"], hook["changed_only"]),
                         (".factonio/mutation_manifest.json", 80, 60, True))
        mutants = json.loads((ROOT / hook["manifest_path"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(t["path"] for t in mutants["targets"]),
                         sorted(MODULES[m].relative_to(ROOT).as_posix() for m in PURE_CORE_RATCHET))
        self.assertTrue((ROOT / "tests" / "test_mutation_hardening.py").is_file())
        self.assertTrue((ROOT / "tests" / "test_mutation_hardening_core.py").is_file())
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('--base "$BASE"', ci)
        self.assertIn("--run-hooks", ci)


if __name__ == "__main__":
    unittest.main()
