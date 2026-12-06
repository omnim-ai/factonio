#!/usr/bin/env python3
"""On-demand C4 Level 3 component map of Factonio's production Python (stdlib only; `python3 -S` safe).

Reads `LAYER_ORDER`, `MODULE_LAYERS` and `PURE_CORE_RATCHET` from `tests/test_architecture_invariants.py` via AST
(nothing is imported or executed), scans production imports exactly as that suite does (top-level, lazy and
`importlib.import_module(f"{_PKG_NAME}.x")` edges) and fails closed on unmapped components, import cycles and upward
layer edges. Renders the transitive-reduction backbone, upper-layer wiring, lower-layer hub fan-in, a component
inventory and, when `depcruise` is available, the Desktop UI layers; `--focus` maps one component's internals.

Exit 0 on success, 1 on an invalid spec, an architecture violation, a required Desktop scan failure or an unwritable
`--out`, 2 on a usage error or an unknown `--focus` component. Nothing is written unless every check passes.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any

INVARIANTS_PATH = "tests/test_architecture_invariants.py"
# (directory, module prefix): `src/factonio/__init__.py` is the package root `""`; `dashboard/x.py` is `dashboard.x`.
PRODUCTION_ROOTS = (("src/factonio", ()), ("dashboard", ("dashboard",)))
ROOT_COMPONENT = "__init__"
SPEC_NAMES = ("LAYER_ORDER", "MODULE_LAYERS", "PURE_CORE_RATCHET")
DEPCRUISE_ARGS = ("--config", ".dependency-cruiser.cjs", "--output-type", "json", "src/desktop")
DESKTOP_LAYER_ORDER = ("index.tsx", "views/", "components/", "api/", "pure/", "styles/", "types/")
DESKTOP_TIMEOUT_S = 300
_PACKAGE = "factonio"
_DESKTOP_PREFIX = "src/desktop/"


class ArchError(ValueError):
    """Invalid input or an architecture violation (exit 1); one message line per finding."""


class DesktopError(ArchError):
    """The Desktop `depcruise` scan is unavailable or failed."""


class FocusError(Exception):
    """`--focus` names no production component (exit 2)."""


@dataclass(frozen=True)
class LayerSpec:
    layer_order: tuple[str, ...]
    module_layers: Mapping[str, str]
    pure_core: Mapping[str, frozenset[str]]

    def rank(self, component: str) -> int:
        return self.layer_order.index(self.module_layers[component])


@dataclass(frozen=True)
class SourceFile:
    module: str  # dotted module name; the package `__init__.py` is ""
    path: str  # repository-relative POSIX path
    text: str

    @property
    def is_package(self) -> bool:
        return PurePosixPath(self.path).name == "__init__.py"


@dataclass(frozen=True)
class ModuleScan:
    top: frozenset[str]
    lazy: frozenset[str]

    @property
    def deps(self) -> frozenset[str]:
        return self.top | self.lazy


@dataclass(frozen=True)
class ComponentInfo:
    name: str
    layer: str
    files: int
    loc: int
    fan_in: int
    fan_out: int
    pure_core_modules: tuple[str, ...]
    summary: str


def display(name: str) -> str:
    """External name of a module or component: the package root `""` is `__init__`."""
    return name or ROOT_COMPONENT


def component_of(module: str) -> str:
    return module.split(".")[0]


# --- Layer spec (AST only) ---------------------------------------------------------------------------------------


def _bindings(tree: ast.Module) -> dict[str, ast.expr]:
    found: dict[str, ast.expr] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            found[stmt.target.id] = stmt.value
        elif isinstance(stmt, ast.Assign):
            found.update((t.id, stmt.value) for t in stmt.targets if isinstance(t, ast.Name))
    return found


def _str(node: ast.expr | None, what: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise ArchError(f"{what}: expected a string literal")


def _strs(node: ast.expr, what: str) -> list[str]:
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        raise ArchError(f"{what}: expected a literal collection of strings")
    return [_str(elt, what) for elt in node.elts]


def _parse_layer_order(node: ast.expr) -> tuple[str, ...]:
    names = [] if isinstance(node, ast.Set) else _strs(node, "LAYER_ORDER")
    if not names or len(set(names)) != len(names) or not all(n.strip() for n in names):
        raise ArchError("LAYER_ORDER must be a non-empty tuple of unique, non-blank layer names")
    return tuple(names)


def _fromkeys_call(node: ast.expr) -> ast.Call:
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "fromkeys"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "dict"
            and len(node.args) == 2 and not node.keywords):
        return node
    raise ArchError('MODULE_LAYERS: a ** spread must be dict.fromkeys((...), "Layer")')


def _layer_entries(key: ast.expr | None, value: ast.expr) -> list[tuple[str, str]]:
    if key is None:
        call = _fromkeys_call(value)
        layer = _str(call.args[1], "MODULE_LAYERS layer")
        return [(mod, layer) for mod in _strs(call.args[0], "MODULE_LAYERS modules")]
    return [(_str(key, "MODULE_LAYERS key"), _str(value, "MODULE_LAYERS layer"))]


def _parse_module_layers(node: ast.expr, layer_order: tuple[str, ...]) -> dict[str, str]:
    if not isinstance(node, ast.Dict):
        raise ArchError("MODULE_LAYERS must be a dict literal")
    layers: dict[str, str] = {}
    for key, value in zip(node.keys, node.values, strict=True):
        for mod, layer in _layer_entries(key, value):
            if mod in layers:
                raise ArchError(f"MODULE_LAYERS maps {display(mod)!r} twice")
            if layer not in layer_order:
                raise ArchError(f"MODULE_LAYERS maps {display(mod)!r} to unknown layer {layer!r}")
            layers[mod] = layer
    if not layers:
        raise ArchError("MODULE_LAYERS is empty")
    return layers


def _frozenset_members(node: ast.expr, mod: str) -> frozenset[str]:
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "frozenset"
            and len(node.args) <= 1 and not node.keywords):
        return frozenset(_strs(node.args[0], f"PURE_CORE_RATCHET[{mod!r}]")) if node.args else frozenset()
    raise ArchError(f"PURE_CORE_RATCHET[{mod!r}] must be frozenset() or frozenset({{...}})")


def _parse_ratchet(node: ast.expr) -> dict[str, frozenset[str]]:
    if not isinstance(node, ast.Dict):
        raise ArchError("PURE_CORE_RATCHET must be a dict literal")
    ratchet: dict[str, frozenset[str]] = {}
    for key, value in zip(node.keys, node.values, strict=True):
        mod = _str(key, "PURE_CORE_RATCHET key")
        ratchet[mod] = _frozenset_members(value, mod)
    return ratchet


def _parse(text: str, path: str) -> ast.Module:
    try:
        return ast.parse(text, filename=path)
    except (SyntaxError, ValueError) as exc:
        raise ArchError(f"{path} does not parse: {exc}") from exc


def parse_layer_spec(source: str) -> LayerSpec:
    """The layer spec bound at top level of ``source`` (fails closed on a missing, malformed or empty binding)."""
    found = _bindings(_parse(source, INVARIANTS_PATH))
    missing = [name for name in SPEC_NAMES if name not in found]
    if missing:
        raise ArchError(f"{INVARIANTS_PATH} does not define {', '.join(missing)}")
    order = _parse_layer_order(found["LAYER_ORDER"])
    return LayerSpec(order, _parse_module_layers(found["MODULE_LAYERS"], order),
                     _parse_ratchet(found["PURE_CORE_RATCHET"]))


# --- Import scan (mirrors tests/test_architecture_invariants.py) -------------------------------------------------


def _package_of(src: SourceFile) -> list[str]:
    parts = src.module.split(".") if src.module else []
    return parts if src.is_package else parts[:-1]


def _from_target(src: SourceFile, node: ast.ImportFrom) -> str | None:
    if node.level:
        base = _package_of(src)
        base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
        return ".".join(base + ([node.module] if node.module else []))
    if node.module and (node.module == _PACKAGE or node.module.startswith(f"{_PACKAGE}.")):
        return node.module[len(_PACKAGE):].lstrip(".")
    return None


def _from_targets(src: SourceFile, node: ast.ImportFrom, modules: Container[str]) -> list[str]:
    target = _from_target(src, node)
    if target is None:
        return []
    found: list[str] = []
    for alias in node.names:
        sub = f"{target}.{alias.name}" if target else alias.name
        if sub in modules:
            found.append(sub)
        elif target in modules:
            found.append(target)
    return found


def _dynamic_target(node: ast.expr, modules: Container[str]) -> str | None:
    """Target of ``importlib.import_module(f"{_PKG_NAME}.x")`` (the Dashboard's loader), else ``None``."""
    if not (isinstance(node, ast.Call) and node.args and getattr(node.func, "attr", None) == "import_module"):
        return None
    arg = node.args[0]
    if isinstance(arg, ast.JoinedStr) and arg.values and isinstance(arg.values[-1], ast.Constant):
        tail = str(arg.values[-1].value)
        if tail.startswith(".") and tail[1:] in modules:
            return tail[1:]
    return None


def _node_targets(src: SourceFile, node: ast.AST, modules: Container[str]) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        return _from_targets(src, node, modules)
    if isinstance(node, ast.Import):
        names = [a.name[len(_PACKAGE):].lstrip(".") for a in node.names
                 if a.name == _PACKAGE or a.name.startswith(f"{_PACKAGE}.")]
        return [name for name in names if name in modules]
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        target = _dynamic_target(node.value, modules)
        return [] if target is None else [target]
    return []


def _toplevel_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for stmt in tree.body:
        nodes: Iterable[ast.AST] = ast.walk(stmt) if isinstance(stmt, (ast.If, ast.Try)) else [stmt]
        ids.update(id(n) for n in nodes)
    return ids


def scan_module(src: SourceFile, modules: Container[str]) -> ModuleScan:
    """Internal import edges of one module: ``top`` (module level, incl. top-level if/try) and ``lazy``."""
    tree = _parse(src.text, src.path)
    toplevel = _toplevel_ids(tree)
    top: set[str] = set()
    lazy: set[str] = set()
    for node in ast.walk(tree):
        for target in _node_targets(src, node, modules):
            if target != src.module:
                (top if id(node) in toplevel else lazy).add(target)
    return ModuleScan(frozenset(top), frozenset(lazy))


# --- Graph validation and analytics ------------------------------------------------------------------------------


class _Tarjan:
    """Tarjan SCC state; ``out`` collects strongly connected components with more than one node."""

    def __init__(self, graph: Mapping[str, Iterable[str]]) -> None:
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


def find_cycles(graph: Mapping[str, Iterable[str]]) -> list[list[str]]:
    """Strongly connected components with more than one node, each sorted (Tarjan)."""
    tarjan = _Tarjan(graph)
    for v in sorted(graph):
        if v not in tarjan.index:
            tarjan.visit(v)
    return sorted(tarjan.out)


def component_graph(scans: Mapping[str, ModuleScan]) -> dict[str, set[str]]:
    """``{component: components it imports}`` (self-edges dropped); every scanned component is a key."""
    graph: dict[str, set[str]] = {}
    for mod, scan in scans.items():
        comp = component_of(mod)
        graph.setdefault(comp, set()).update(c for c in map(component_of, scan.deps) if c != comp)
    return graph


def _upward_edges(spec: LayerSpec, scans: Mapping[str, ModuleScan]) -> list[str]:
    ranks = {comp: spec.rank(comp) for comp in spec.module_layers}
    found: list[str] = []
    for mod, scan in sorted(scans.items()):
        for dep in sorted(scan.deps):
            src, dst = ranks.get(component_of(mod), -1), ranks.get(component_of(dep), -1)
            if min(src, dst) >= 0 and dst > src:
                found.append(f"upward layer edge: {display(mod)} ({spec.layer_order[src]}) -> "
                             f"{display(dep)} ({spec.layer_order[dst]})")
    return found


def validate_graph(spec: LayerSpec, scans: Mapping[str, ModuleScan]) -> list[str]:
    """Unmapped components, module- and component-level cycles (top-level + lazy) and upward layer edges."""
    components = component_graph(scans)
    errors = [f"unmapped production component: {display(c)} (add it to MODULE_LAYERS)"
              for c in sorted(components) if c not in spec.module_layers]
    module_graph = {mod: scan.deps for mod, scan in scans.items()}
    errors += [f"import cycle between modules: {', '.join(map(display, c))}" for c in find_cycles(module_graph)]
    errors += [f"import cycle between components: {', '.join(map(display, c))}" for c in find_cycles(components)]
    return errors + _upward_edges(spec, scans)


def _reachable(graph: Mapping[str, Iterable[str]], start: str) -> set[str]:
    seen: set[str] = set()
    stack = list(graph.get(start, ()))
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(graph.get(node, ()))
    return seen


def transitive_reduction(graph: Mapping[str, Iterable[str]]) -> list[tuple[str, str]]:
    """Edges ``(u, v)`` of a DAG kept iff ``v`` is unreachable from every other direct dependency of ``u``."""
    reach = {node: _reachable(graph, node) for node in graph}
    return sorted((u, v) for u, deps in graph.items() for v in deps
                  if not any(v in reach.get(w, ()) for w in deps if w != v))


def upper_layer_wiring(spec: LayerSpec, graph: Mapping[str, Iterable[str]]) -> list[tuple[str, str]]:
    """Direct edges between upper-layer components (rank >= 2; every layer when there are fewer than three)."""
    floor = 2 if len(spec.layer_order) >= 3 else 0
    return sorted((u, v) for u, deps in graph.items() for v in deps if min(spec.rank(u), spec.rank(v)) >= floor)


def _callers(graph: Mapping[str, Iterable[str]]) -> dict[str, set[str]]:
    callers: dict[str, set[str]] = {node: set() for node in graph}
    for src, deps in graph.items():
        for dep in deps:
            callers.setdefault(dep, set()).add(src)
    return callers


def hub_fan_in(spec: LayerSpec, graph: Mapping[str, Iterable[str]]) -> list[dict[str, Any]]:
    """Lower-layer (rank < 2) components by afferent fan-in, most-depended-on first."""
    callers = _callers(graph)
    hubs = [c for c in graph if spec.rank(c) < 2]
    return [{"component": display(c), "layer": spec.module_layers[c], "fan_in": len(callers[c]),
             "callers": sorted(map(display, callers[c]))}
            for c in sorted(hubs, key=lambda c: (-len(callers[c]), display(c)))]


def _summary_source(component: str, files: Sequence[SourceFile]) -> SourceFile:
    """The root / single-file / package `__init__.py` module, else the lexicographically first file."""
    own = [src for src in files if src.module == component]
    return own[0] if own else min(files, key=lambda src: src.path)


def _first_doc_line(src: SourceFile) -> str:
    doc = ast.get_docstring(_parse(src.text, src.path)) or ""
    return next((line.strip() for line in doc.splitlines() if line.strip()), "")


def component_inventory(spec: LayerSpec, sources: Sequence[SourceFile],
                        graph: Mapping[str, Iterable[str]]) -> list[ComponentInfo]:
    by_component: dict[str, list[SourceFile]] = {}
    for src in sources:
        by_component.setdefault(component_of(src.module), []).append(src)
    callers = _callers(graph)
    inventory: list[ComponentInfo] = []
    for comp, files in sorted(by_component.items(), key=lambda item: display(item[0])):
        pure = tuple(sorted(display(m) for m in spec.pure_core if component_of(m) == comp))
        inventory.append(ComponentInfo(
            display(comp), spec.module_layers[comp], len(files), sum(len(f.text.splitlines()) for f in files),
            len(callers.get(comp, ())), len(set(graph.get(comp, ()))), pure, _first_doc_line(_summary_source(comp, files)),
        ))
    return inventory


def analyze(spec: LayerSpec, sources: Sequence[SourceFile]) -> dict[str, ModuleScan]:
    """Scan every production module and fail closed on any architecture violation."""
    names = {src.module for src in sources}
    scans = {src.module: scan_module(src, names) for src in sources}
    errors = validate_graph(spec, scans)
    if errors:
        raise ArchError("\n".join(errors))
    return scans


def _pairs(edges: Iterable[tuple[str, str]]) -> list[list[str]]:
    return sorted([display(u), display(v)] for u, v in edges)


def build_map(spec: LayerSpec, sources: Sequence[SourceFile], scans: Mapping[str, ModuleScan],
              desktop: Mapping[str, Any]) -> dict[str, Any]:
    graph = component_graph(scans)
    layers = [{"name": name, "rank": rank,
               "components": sorted(display(c) for c in graph if spec.module_layers[c] == name)}
              for rank, name in enumerate(spec.layer_order)]
    return {
        "mode": "map",
        "layers": layers,
        "components": [asdict(info) for info in component_inventory(spec, sources, graph)],
        "edges": {"direct": _pairs((u, v) for u, deps in graph.items() for v in deps),
                  "backbone": _pairs(transitive_reduction(graph)),
                  "upper_layer_wiring": _pairs(upper_layer_wiring(spec, graph))},
        "hubs": hub_fan_in(spec, graph),
        "pure_core_ratchet": {display(mod): sorted(allowed) for mod, allowed in spec.pure_core.items()},
        "desktop": dict(desktop),
    }


def resolve_component(name: str, components: Container[str]) -> str:
    """Component key for ``name``; ``__init__`` and ``""`` both name the package root."""
    key = "" if name in ("", ROOT_COMPONENT) else name
    if key not in components:
        raise FocusError(f"unknown component {name!r}")
    return key


def build_focus(spec: LayerSpec, sources: Sequence[SourceFile], scans: Mapping[str, ModuleScan],
                name: str) -> dict[str, Any]:
    """One component's internal submodule DAG plus its immediate external callers and callees."""
    graph = component_graph(scans)
    comp = resolve_component(name, graph)
    internal: list[dict[str, str]] = []
    callers: list[list[str]] = []
    callees: list[list[str]] = []
    for mod, scan in scans.items():
        for dep in scan.deps:
            src_in, dst_in = component_of(mod) == comp, component_of(dep) == comp
            if src_in and dst_in:
                internal.append({"from": display(mod), "to": display(dep), "kind": "top" if dep in scan.top else "lazy"})
            elif src_in or dst_in:
                (callees if src_in else callers).append([display(mod), display(dep)])
    info = next(c for c in component_inventory(spec, sources, graph) if c.name == display(comp))
    return {
        "mode": "focus", "component": info.name, "layer": info.layer, "summary": info.summary,
        "internal_modules": sorted(display(m) for m in scans if component_of(m) == comp),
        "internal_edges": sorted(internal, key=lambda e: (e["from"], e["to"])),
        "external_callers": {"components": sorted({display(component_of(m)) for m, _ in callers}),
                             "modules": sorted(callers)},
        "external_callees": {"components": sorted({display(component_of(d)) for _, d in callees}),
                             "modules": sorted(callees)},
    }


# --- Desktop UI (depcruise JSON) ---------------------------------------------------------------------------------


def _is_desktop_production(path: str) -> bool:
    return (path.startswith(_DESKTOP_PREFIX) and not path.startswith(f"{_DESKTOP_PREFIX}test/")
            and not path.endswith((".test.ts", ".test.tsx")) and "node_modules/" not in path)


def desktop_layer(path: str) -> str:
    head, sep, _ = path[len(_DESKTOP_PREFIX):].partition("/")
    return f"{head}/" if sep else head


def _desktop_order(layer: str) -> tuple[int, str]:
    order = DESKTOP_LAYER_ORDER
    return (order.index(layer) if layer in order else len(order), layer)


def _resolved_deps(entry: Mapping[str, Any]) -> list[str]:
    deps = entry.get("dependencies", [])
    if not isinstance(deps, list) or not all(isinstance(d, dict) and isinstance(d.get("resolved"), str) for d in deps):
        raise DesktopError("depcruise JSON: dependencies must be a list of {resolved: str} objects")
    return [d["resolved"] for d in deps]


def parse_depcruise(payload: Any) -> dict[str, Any]:
    """Production `src/desktop/` layers (file counts) and layer-to-layer edges from `depcruise` JSON."""
    modules = payload.get("modules") if isinstance(payload, dict) else None
    if not isinstance(modules, list) or not all(isinstance(m, dict) and isinstance(m.get("source"), str)
                                                for m in modules):
        raise DesktopError("depcruise JSON: expected {modules: [{source: str, ...}]}")
    files: dict[str, int] = {}
    edges: set[tuple[str, str]] = set()
    for entry in modules:
        if not _is_desktop_production(entry["source"]):
            continue
        layer = desktop_layer(entry["source"])
        files[layer] = files.get(layer, 0) + 1
        edges.update((layer, desktop_layer(d)) for d in _resolved_deps(entry) if _is_desktop_production(d))
    return {"status": "ok",
            "layers": [{"layer": layer, "files": files[layer]} for layer in sorted(files, key=_desktop_order)],
            "edges": sorted(([a, b] for a, b in edges if a != b),
                            key=lambda e: (_desktop_order(e[0]), _desktop_order(e[1])))}


def _depcruise_bin(root: Path) -> str | None:
    local = root / "node_modules" / ".bin" / "depcruise"
    return str(local) if local.is_file() and os.access(local, os.X_OK) else shutil.which("depcruise")


def run_depcruise(root: Path) -> dict[str, Any]:
    exe = _depcruise_bin(root)
    if exe is None:
        raise DesktopError("depcruise not found (run `bun install`)")
    for rel, present in ((".dependency-cruiser.cjs", (root / ".dependency-cruiser.cjs").is_file()),
                         ("src/desktop/", (root / "src" / "desktop").is_dir())):
        if not present:
            raise DesktopError(f"{rel} not found")
    try:
        proc = subprocess.run([exe, *DEPCRUISE_ARGS], cwd=root, capture_output=True, text=True,
                              timeout=DESKTOP_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DesktopError(f"depcruise did not run: {exc}") from exc
    if proc.returncode != 0:
        detail = next(iter(proc.stderr.strip().splitlines()), "no stderr")
        raise DesktopError(f"depcruise exited {proc.returncode}: {detail}")
    try:
        return parse_depcruise(json.loads(proc.stdout))
    except json.JSONDecodeError as exc:
        raise DesktopError(f"depcruise printed invalid JSON: {exc}") from exc


def scan_desktop(root: Path, mode: str) -> dict[str, Any]:
    """``mode`` ``off`` skips, ``auto`` skips with a stderr warning on failure, ``require`` fails closed."""
    if mode == "off":
        return {"status": "skipped", "reason": "disabled by --no-desktop"}
    try:
        return run_depcruise(root)
    except DesktopError as exc:
        if mode == "require":
            raise
        print(f"warning: Desktop UI scan skipped: {exc}", file=sys.stderr)
        return {"status": "skipped", "reason": str(exc)}


# --- Markdown rendering ------------------------------------------------------------------------------------------


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _table(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> list[str]:
    if not rows:
        return ["_None._", ""]
    lines = [f"| {' | '.join(headers)} |", f"|{'---|' * len(headers)}"]
    return lines + [f"| {' | '.join(_cell(c) for c in row)} |" for row in rows] + [""]


def _mermaid(groups: Sequence[tuple[str, Sequence[str]]], edges: Sequence[tuple[str, str, str]]) -> list[str]:
    """`flowchart TB` with one subgraph per group; ``edges`` are ``(from, arrow, to)`` with stable index node IDs."""
    ids = {name: f"n{i}" for i, name in enumerate(sorted({n for _, names in groups for n in names}))}
    lines = ["```mermaid", "flowchart TB"]
    for index, (title, names) in enumerate(groups):
        lines.append(f'  subgraph g{index}["{title.replace(chr(34), "#quot;")}"]')
        lines += [f'    {ids[name]}["{name}"]' for name in names]
        lines.append("  end")
    lines += [f"  {ids[a]} {arrow} {ids[b]}" for a, arrow, b in edges]
    return [*lines, "```", ""]


def _inventory(report: Mapping[str, Any]) -> list[str]:
    lines = ["## Component Inventory", ""]
    headers = ("Component", "Files", "LOC", "Fan-in", "Fan-out", "Pure Core modules", "Summary")
    for layer in reversed(report["layers"]):
        rows = [[c["name"], c["files"], c["loc"], c["fan_in"], c["fan_out"], ", ".join(c["pure_core_modules"]),
                 c["summary"]] for c in report["components"] if c["layer"] == layer["name"]]
        lines += [f"### {layer['name']}", "", *_table(headers, rows)]
    return lines


def _desktop_section(desktop: Mapping[str, Any]) -> list[str]:
    lines = ["## Desktop UI Layers", ""]
    if desktop.get("status") != "ok":
        return [*lines, f"_Skipped: {desktop.get('reason', 'unavailable')}._", ""]
    names = [layer["layer"] for layer in desktop["layers"]]
    lines += _mermaid([("src/desktop", names)], [(a, "-->", b) for a, b in desktop["edges"]])
    return lines + _table(("Layer", "Files"), [[layer["layer"], layer["files"]] for layer in desktop["layers"]])


def render_markdown(report: Mapping[str, Any]) -> str:
    groups = [(layer["name"], layer["components"]) for layer in reversed(report["layers"])]
    edges = report["edges"]
    hubs = [[h["component"], h["layer"], h["fan_in"], ", ".join(h["callers"])] for h in report["hubs"]]
    lines = [
        "# Factonio Component Map (C4 Level 3)", "",
        "Generated on demand by `python3 tools/generate_arch_map.py`; do not commit.", "",
        "## Backbone Spine", "", "Transitive reduction of the component import DAG.", "",
        *_mermaid(groups, [(a, "-->", b) for a, b in edges["backbone"]]),
        "## Upper-Layer Direct Wiring", "", *_table(("From", "To"), edges["upper_layer_wiring"]),
        "## Lower-Layer Hub Fan-In", "", *_table(("Hub", "Layer", "Fan-in", "Callers"), hubs),
        *_inventory(report), *_desktop_section(report["desktop"]),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


def render_focus_markdown(focus: Mapping[str, Any]) -> str:
    edges = [(e["from"], "-->" if e["kind"] == "top" else "-.->", e["to"]) for e in focus["internal_edges"]]
    lines = [
        f"# Component Focus: {focus['component']}", "",
        f"Layer: {focus['layer']}. {focus['summary']}".rstrip(), "",
        "## Internal Modules", "", "Solid arrows are top-level imports, dotted arrows lazy imports.", "",
        *_mermaid([(focus["component"], focus["internal_modules"])], edges),
        "## External Callers", "", *_table(("Caller", "Imports"), focus["external_callers"]["modules"]),
        "## External Callees", "", *_table(("Module", "Imports"), focus["external_callees"]["modules"]),
    ]
    return "\n".join(lines).rstrip("\n") + "\n"


# --- Thin shell ----------------------------------------------------------------------------------------------------


def _source_file(root: Path, rel: Path, base: Path, prefix: tuple[str, ...]) -> SourceFile:
    path = root / rel
    try:
        if not path.resolve().is_relative_to(root):
            raise ArchError(f"{rel.as_posix()} resolves outside the repository")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ArchError(f"cannot read {rel.as_posix()}: {exc}") from exc
    parts = [*prefix, *rel.relative_to(base).with_suffix("").parts]
    return SourceFile(".".join(parts[:-1] if parts[-1] == "__init__" else parts), rel.as_posix(), text)


def _walk_error(exc: OSError) -> None:
    raise ArchError(f"cannot list {exc.filename}: {exc.strerror or exc}") from exc


def _discover_under(root: Path, base: Path, prefix: tuple[str, ...]) -> list[SourceFile]:
    found: list[SourceFile] = []
    for dirpath, dirnames, filenames in os.walk(root / base, onerror=_walk_error):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "__pycache__")
        for name in dirnames:
            if (Path(dirpath) / name).is_symlink():
                raise ArchError(f"{(rel_dir / name).as_posix()} is a symlinked directory; production code must not "
                                "be reached through symlinks")
        found += [_source_file(root, rel_dir / name, base, prefix) for name in filenames
                  if name.endswith(".py") and not name.startswith(".")]
    return found


def discover_sources(root: Path) -> list[SourceFile]:
    """Production `.py` files under `PRODUCTION_ROOTS` (dot-prefixed paths and `__pycache__` skipped); the root
    `__init__.py` shim is not scanned. `src/factonio/` must be a real directory.

    Unlistable or symlinked production directories raise `ArchError` rather than silently dropping a subtree."""
    found: list[SourceFile] = []
    for base, prefix in PRODUCTION_ROOTS:
        path = root / base
        if path.is_symlink() or (not prefix and not path.is_dir()):
            raise ArchError(f"{base} must be a real directory holding the production package")
        if path.is_dir():
            found += _discover_under(root, Path(base), prefix)
    return sorted(found, key=lambda src: src.path)


def _read_spec(root: Path) -> LayerSpec:
    try:
        source = (root / INVARIANTS_PATH).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ArchError(f"cannot read {INVARIANTS_PATH} under {root}: {exc}") from exc
    return parse_layer_spec(source)


def _dumps(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def render(args: argparse.Namespace) -> str:
    root = Path(args.repo).resolve()
    spec = _read_spec(root)
    sources = discover_sources(root)
    scans = analyze(spec, sources)
    mode = "off" if args.no_desktop else "require" if args.require_desktop else "auto"
    if args.focus is not None:
        focus = build_focus(spec, sources, scans, args.focus)
        if mode == "require":
            scan_desktop(root, mode)
        return _dumps(focus) if args.json else render_focus_markdown(focus)
    report = {**build_map(spec, sources, scans, scan_desktop(root, mode)), "repo": str(root)}
    return _dumps(report) if args.json else render_markdown(report)


def write_output(text: str, out: str | None) -> int:
    """Print ``text`` or replace ``out`` atomically (a failed write leaves no partial file)."""
    if out is None:
        sys.stdout.write(text)
        return 0
    target = Path(out)
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except OSError as exc:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        print(f"error: cannot write {out}: {exc}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parent.parent),
                        help="repository root (default: this checkout)")
    parser.add_argument("--out", help="write the output to this path instead of stdout")
    parser.add_argument("--focus", metavar="COMPONENT",
                        help="map one component's internal modules and external callers/callees (Desktop is scanned only "
                             "under --require-desktop)")
    parser.add_argument("--json", action="store_true", help="emit deterministic sorted JSON instead of Markdown")
    desktop = parser.add_mutually_exclusive_group()
    desktop.add_argument("--no-desktop", action="store_true", help="skip the Desktop UI depcruise scan")
    desktop.add_argument("--require-desktop", action="store_true",
                         help="fail (exit 1) unless the Desktop UI depcruise scan succeeds")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        text = render(args)
    except FocusError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ArchError as exc:
        print("\n".join(f"error: {line}" for line in str(exc).splitlines()), file=sys.stderr)
        return 1
    return write_output(text, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
