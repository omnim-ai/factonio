#!/usr/bin/env python3
"""Ratcheted Python architecture invariants (standalone, stdlib only).

Materialized by `hermes factonio harness init` as `.factonio/architecture_check.py` together with
`.factonio/architecture_baseline.json`, which records the repository's pre-existing debt:

- ADP: no NEW import cycle (top-level and function-local imports combined; Tarjan SCCs). A current cycle
  passes only when it is contained in a baselined cycle.
- Pure Core: modules listed in ``pure_core_modules`` gain no NEW I/O import (subprocess, socket, sqlite3, ...).
  With ``auto_discover_pure_core`` (the default when no module was pinned) every module named like a pure core
  (``domain``, ``core``, ``validators``, ...) is checked too, including ones added after the baseline.
- SDP (only when ``enforce_sdp`` is true): no NEW edge onto a less stable module (``I = Ce / (Ca + Ce)``).
- Layers (only when ``layers`` is declared, bottom -> top): ``module_layers`` maps an exact dotted module or prefix
  (longest key wins) to a layer; no NEW import from a lower onto a higher layer, and with ``fail_on_unmapped`` no
  NEW module that no key maps. Baselined pairs live in ``layer_violations`` (``[module, null]`` when unmapped).
- Forbidden edges (only when ``forbidden_edges`` is declared): no NEW import matching a ``{"from", "to",
  "reason"?}`` rule (exact/prefix pattern, or ``fnmatchcase`` with ``*?[``); baselined in
  ``forbidden_edge_violations``. A malformed rule config exits 2.

Usage:
    python3 .factonio/architecture_check.py [--root .] [--baseline .factonio/architecture_baseline.json]
                                            [--write-baseline] [--json]

Exit 0 when clean or only baselined violations remain; exit 1 on any new violation; exit 2 on usage errors.
`--write-baseline` re-records the current state and keeps every rule key verbatim (review the diff: it may only
shrink in a healthy PR).
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional

IO_IMPORTS = frozenset({
    "subprocess", "socket", "urllib", "http", "sqlite3", "ftplib", "smtplib", "ssl", "shutil", "tempfile",
    "fcntl", "multiprocessing", "asyncio", "webbrowser",
})
PURE_CORE_NAMES = frozenset({"domain", "core", "validators", "vocabulary", "models", "rules", "policy"})
SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".factonio", ".worktrees", "node_modules", ".venv", "venv", "env", "__pycache__",
    ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", ".nox", "dist", "build", "target", "vendor", ".next",
    ".nuxt", "coverage", ".cache", "site-packages",
})
TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})
MAX_DEPTH = 8
DEFAULT_BASELINE = ".factonio/architecture_baseline.json"
RULE_KEYS = ("layers", "module_layers", "fail_on_unmapped", "forbidden_edges")
GLOB_CHARS = frozenset("*?[")
Site = tuple[str, int]  # (repo-relative path, first import line)


def source_paths(root: Path) -> list[str]:
    """Repo-relative production ``.py`` files (no test, hidden, vendored or build directories)."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
                             and not d.endswith(".egg-info") and depth < MAX_DEPTH)
        out += [(Path(dirpath) / f).relative_to(root).as_posix() for f in filenames if f.endswith(".py")]
    return sorted(p for p in out if p.split("/", 1)[0] not in TEST_DIRS)


def module_of(path: str) -> tuple[str, bool]:
    parts = path[:-3].split("/")
    if parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    is_pkg = parts[-1] == "__init__"
    return ".".join(parts[:-1] if is_pkg else parts), is_pkg


def resolve(name: str, modules: set[str]) -> Optional[str]:
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        if ".".join(parts[:end]) in modules:
            return ".".join(parts[:end])
    return None


def from_targets(node: ast.ImportFrom, package: list[str], modules: set[str]) -> list[Optional[str]]:
    if node.level:
        base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
        target = ".".join(base + ([node.module] if node.module else []))
    else:
        target = node.module or ""
    subs = [f"{target}.{a.name}" if target else a.name for a in node.names]
    return [sub if sub in modules else resolve(target, modules) if target else None for sub in subs]


def _first_line(seen: dict[str, int], names: Iterable[str], line: int) -> None:
    for name in names:
        seen[name] = min(line, seen.get(name, line))


def scan(tree: ast.AST, mod: str, is_pkg: bool, modules: set[str]) -> tuple[dict[str, int], dict[str, int]]:
    """Internal edges and top-level external import names of one module (lazy imports included), each mapped to
    its first import line."""
    package = (mod.split(".") if mod else []) if is_pkg else mod.split(".")[:-1]
    edges: dict[str, int] = {}
    external: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            targets = [resolve(a.name, modules) for a in node.names]
            names = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            targets = from_targets(node, package, modules)
            names = [node.module.split(".")[0]] if not node.level and node.module else []
        else:
            continue
        _first_line(edges, [t for t in targets if t is not None and t != mod], node.lineno)
        _first_line(external, names, node.lineno)
    return edges, external


class Scan(NamedTuple):
    """Import graph of the sources; ``*_sites`` locate the first import of each edge / pure-core I/O name."""
    graph: dict[str, set[str]]
    external: dict[str, set[str]]
    paths: dict[str, str]
    edge_sites: dict[tuple[str, str], Site]
    io_sites: dict[tuple[str, str], Site]


def scan_sources(sources: Mapping[str, str]) -> Scan:
    names = {path: module_of(path) for path in sorted(sources)}
    modules = {mod for mod, _ in names.values()}
    found = Scan({mod: set() for mod in modules}, {mod: set() for mod in modules}, {}, {}, {})
    for path, (mod, is_pkg) in names.items():
        found.paths.setdefault(mod, path)
        try:
            tree = ast.parse(sources[path])
        except (SyntaxError, ValueError):
            continue
        edges, ext = scan(tree, mod, is_pkg, modules)
        found.graph[mod].update(edges)
        found.external[mod].update(ext)
        for dep, line in sorted(edges.items()):
            found.edge_sites.setdefault((mod, dep), (path, line))
        for name, line in sorted(ext.items()):
            if name in IO_IMPORTS:
                found.io_sites.setdefault((mod, name), (path, line))
    return found


def cycles(graph: Mapping[str, set[str]]) -> list[list[str]]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    out: list[list[str]] = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = stack[stack.index(v):]
            del stack[stack.index(v):]
            if len(comp) > 1:
                out.append(sorted(comp))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return sorted(out)


def sdp_violations(graph: Mapping[str, set[str]]) -> list[list[str]]:
    afferent: dict[str, int] = {m: 0 for m in graph}
    for deps in graph.values():
        for dep in deps:
            afferent[dep] = afferent.get(dep, 0) + 1
    out = []
    for a in sorted(graph):
        ce_a = len(graph[a])
        for b in sorted(graph[a]):
            ce_b = len(graph.get(b, ()))
            if ce_b * (ce_a + afferent[a]) > ce_a * (ce_b + afferent.get(b, 0)):
                out.append([a, b])
    return out


def analyze(sources: Mapping[str, str], pure_core_modules: Iterable[str] = (), enforce_sdp: bool = False,
            auto_discover_pure_core: Optional[bool] = None) -> dict[str, Any]:
    """Current architecture state in the baseline JSON shape; ``auto_discover_pure_core`` defaults to
    "no module pinned"."""
    return summarize(scan_sources(sources), pure_core_modules, enforce_sdp, auto_discover_pure_core)


def summarize(scanned: Scan, pure_core_modules: Iterable[str] = (), enforce_sdp: bool = False,
              auto_discover_pure_core: Optional[bool] = None) -> dict[str, Any]:
    pinned = set(pure_core_modules)
    auto = not pinned if auto_discover_pure_core is None else bool(auto_discover_pure_core)
    graph, external = scanned.graph, scanned.external
    modules = set(graph)
    discovered = {m for m in modules if set(m.split(".")) & PURE_CORE_NAMES} if auto else set()
    pure = sorted((pinned & modules) | discovered)
    pure_io = {m: sorted(external[m] & IO_IMPORTS) for m in pure if external[m] & IO_IMPORTS}
    return {"schema_version": 1, "cycles": cycles(graph), "auto_discover_pure_core": auto, "pure_core_modules": pure,
            "pure_core_io": pure_io, "enforce_sdp": bool(enforce_sdp), "sdp_violations": sdp_violations(graph)}


def new_violations(current: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[str]:
    """Violations in ``current`` that the ratchet ``baseline`` does not already allow."""
    allowed_cycles = [set(c) for c in baseline.get("cycles") or []]
    found = [f"new import cycle: {' -> '.join(c)}" for c in current["cycles"]
             if not any(set(c) <= allowed for allowed in allowed_cycles)]
    allowed_io = baseline.get("pure_core_io") or {}
    for mod, names in sorted(current["pure_core_io"].items()):
        extra = sorted(set(names) - set(allowed_io.get(mod) or []))
        found += [f"new I/O import in pure-core module {mod}: {name}" for name in extra]
    if baseline.get("enforce_sdp"):
        allowed_sdp = {tuple(e) for e in baseline.get("sdp_violations") or []}
        found += [f"new SDP violation: {a} -> {b} (depends on a less stable module)"
                  for a, b in current["sdp_violations"] if (a, b) not in allowed_sdp]
    return found


class Rules(NamedTuple):
    """Validated rule keys; ``layers`` / ``forbidden_edges`` are ``None`` when the rule is not declared."""
    layers: Optional[tuple[str, ...]]
    module_layers: dict[str, str]
    fail_on_unmapped: bool
    forbidden_edges: Optional[tuple[dict[str, str], ...]]
    allowed: dict[str, frozenset[tuple[str, Optional[str]]]]


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and value != "" and value == value.strip() and "\x00" not in value


def _show(value: Any) -> str:
    return ascii(value)[:80]


def _layers(baseline: Mapping[str, Any]) -> Optional[tuple[str, ...]]:
    if "layers" not in baseline:
        return None
    layers = baseline["layers"]
    if not isinstance(layers, list) or not all(_is_name(x) for x in layers) or len(set(layers)) != len(layers):
        raise ValueError("layers must be a list of unique non-empty layer names (bottom -> top)")
    return tuple(layers)


def _module_layers(baseline: Mapping[str, Any], layers: Optional[tuple[str, ...]]) -> dict[str, str]:
    mapping = baseline.get("module_layers", {})
    if "module_layers" in baseline and layers is None:
        raise ValueError("module_layers requires layers")
    if not isinstance(mapping, dict):
        raise ValueError("module_layers must be an object mapping a dotted module or prefix to a layer")
    for key, layer in mapping.items():
        if not _is_name(key) or GLOB_CHARS & set(key):
            raise ValueError(f"module_layers key {_show(key)} must be a dotted module or prefix without *?[")
        if layer not in (layers or ()):
            raise ValueError(f"module_layers[{_show(key)}] names unknown layer {_show(layer)}")
    return dict(mapping)


def _fail_on_unmapped(baseline: Mapping[str, Any], layers: Optional[tuple[str, ...]]) -> bool:
    value = baseline.get("fail_on_unmapped", False)
    if not isinstance(value, bool):
        raise ValueError("fail_on_unmapped must be true or false")
    if value and layers is None:
        raise ValueError("fail_on_unmapped requires layers")
    return value


def _forbidden_edges(baseline: Mapping[str, Any]) -> Optional[tuple[dict[str, str], ...]]:
    if "forbidden_edges" not in baseline:
        return None
    rules = baseline["forbidden_edges"]
    if not isinstance(rules, list):
        raise ValueError("forbidden_edges must be a list of {from, to, reason?} objects")
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict) or set(rule) - {"from", "to", "reason"}:
            raise ValueError(f"forbidden_edges[{i}] must be an object with only from, to and an optional reason")
        if not (_is_name(rule.get("from")) and _is_name(rule.get("to")) and isinstance(rule.get("reason", ""), str)):
            raise ValueError(f"forbidden_edges[{i}] needs non-empty string from/to patterns and a string reason")
    return tuple(rules)


def _is_pair(pair: Any, nullable: bool) -> bool:
    return (isinstance(pair, list) and len(pair) == 2 and _is_name(pair[0])
            and (_is_name(pair[1]) or (nullable and pair[1] is None)))


def _pairs(baseline: Mapping[str, Any], key: str, nullable: bool) -> frozenset[tuple[str, Optional[str]]]:
    pairs = baseline.get(key, [])
    if not isinstance(pairs, list) or not all(_is_pair(p, nullable) for p in pairs):
        raise ValueError(f"{key} must be a list of [from, to] module pairs" + (" ([module, null] when unmapped)"
                                                                               if nullable else ""))
    return frozenset((p[0], p[1]) for p in pairs)


def parse_rules(baseline: Mapping[str, Any]) -> Rules:
    """Validate the optional rule keys of ``baseline``; ``ValueError`` names the first malformed one."""
    layers = _layers(baseline)
    allowed = {"layer_violations": _pairs(baseline, "layer_violations", True),
               "forbidden_edge_violations": _pairs(baseline, "forbidden_edge_violations", False)}
    return Rules(layers, _module_layers(baseline, layers), _fail_on_unmapped(baseline, layers),
                 _forbidden_edges(baseline), allowed)


def layer_of(mod: str, module_layers: Mapping[str, str]) -> Optional[str]:
    keys = [k for k in module_layers if mod == k or mod.startswith(k + ".")]
    return module_layers[max(keys, key=len)] if keys else None


def matches(mod: str, pattern: str) -> bool:
    if GLOB_CHARS & set(pattern):
        return fnmatch.fnmatchcase(mod, pattern)
    return mod == pattern or mod.startswith(pattern + ".")


Violation = tuple[str, Optional[str], str]  # (from, to or None for an unmapped module, message)


def _layer_violations(graph: Mapping[str, set[str]], rules: Rules, layers: tuple[str, ...]) -> list[Violation]:
    layer = {m: layer_of(m, rules.module_layers) for m in graph}
    out: list[Violation] = [(m, None, f"unmapped module: {m} matches no module_layers entry")
                            for m in sorted(graph) if rules.fail_on_unmapped and layer[m] is None]
    for a in sorted(graph):
        for b in sorted(graph[a]):
            la, lb = layer[a], layer.get(b)
            if la is not None and lb is not None and layers.index(lb) > layers.index(la):
                out.append((a, b, f"layer violation: {a} (layer {la}) imports {b} (higher layer {lb})"))
    return out


def _forbidden_violations(graph: Mapping[str, set[str]], rules: tuple[dict[str, str], ...]) -> list[Violation]:
    out: list[Violation] = []
    for a, b in sorted((src, dst) for src in graph for dst in graph[src]):
        rule = next((r for r in rules if matches(a, r["from"]) and matches(b, r["to"])), None)
        if rule is not None:
            reason = f": {rule['reason']}" if rule.get("reason") else ""
            out.append((a, b, f"forbidden edge: {a} -> {b} (rule {rule['from']} -> {rule['to']}){reason}"))
    return out


def rule_violations(graph: Mapping[str, set[str]], rules: Rules) -> dict[str, list[Violation]]:
    """Current violations of each declared rule, keyed by its baseline array name."""
    out: dict[str, list[Violation]] = {}
    if rules.layers is not None:
        out["layer_violations"] = _layer_violations(graph, rules, rules.layers)
    if rules.forbidden_edges is not None:
        out["forbidden_edge_violations"] = _forbidden_violations(graph, rules.forbidden_edges)
    return out


def recorded_rule_violations(found: Mapping[str, list[Violation]]) -> dict[str, list[list[Optional[str]]]]:
    return {key: [[a, b] for a, b, _ in items] for key, items in found.items()}


def new_rule_violations(found: Mapping[str, list[Violation]], rules: Rules) -> list[str]:
    return [f"new {message}" for key, items in sorted(found.items()) for a, b, message in items
            if (a, b) not in rules.allowed[key]]


def load_baseline(path: Path) -> dict[str, Any]:
    try:
        baseline = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError as exc:
        raise ValueError(f"unreadable baseline {path}: {exc}") from exc
    if not isinstance(baseline, dict):
        raise ValueError(f"baseline {path} must be a JSON object")
    return baseline


def load_sources(root: Path) -> dict[str, str]:
    return {p: (root / p).read_text(encoding="utf-8", errors="replace") for p in source_paths(root)}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Ratcheted ADP / Pure Core / SDP architecture check.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--baseline", default=None, help=f"default: <root>/{DEFAULT_BASELINE}")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    baseline_path = Path(args.baseline) if args.baseline else root / DEFAULT_BASELINE
    try:
        baseline = load_baseline(baseline_path)
        rules = parse_rules(baseline)
    except ValueError as exc:
        print(f"architecture_check: {exc}", file=sys.stderr)
        return 2
    auto = baseline.get("auto_discover_pure_core")
    scanned = scan_sources(load_sources(root))
    current = summarize(scanned, baseline.get("pure_core_modules") or (), bool(baseline.get("enforce_sdp")),
                        auto if isinstance(auto, bool) else None)
    found_rules = rule_violations(scanned.graph, rules)
    if args.write_baseline:
        kept = {key: baseline[key] for key in RULE_KEYS if key in baseline}
        recorded = {**current, **kept, **recorded_rule_violations(found_rules)}
        baseline_path.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    found = new_violations(current, baseline) + new_rule_violations(found_rules, rules)
    current = {**current, **recorded_rule_violations(found_rules)}
    if args.json:
        print(json.dumps({"ok": not found, "violations": found, "current": current}, indent=2, sort_keys=True))
    else:
        print("\n".join(found) if found else "architecture_check: no new violations")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
