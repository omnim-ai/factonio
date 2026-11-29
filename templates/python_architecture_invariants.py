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

Usage:
    python3 .factonio/architecture_check.py [--root .] [--baseline .factonio/architecture_baseline.json]
                                            [--write-baseline] [--json]

Exit 0 when clean or only baselined violations remain; exit 1 on any new violation; exit 2 on usage errors.
`--write-baseline` re-records the current state (review the diff: it may only shrink in a healthy PR).
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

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


def scan(tree: ast.AST, mod: str, is_pkg: bool, modules: set[str]) -> tuple[set[str], set[str]]:
    """Internal edges and top-level external import names of one module (lazy imports included)."""
    package = (mod.split(".") if mod else []) if is_pkg else mod.split(".")[:-1]
    edges: set[Optional[str]] = set()
    external: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            edges.update(resolve(a.name, modules) for a in node.names)
            external.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            edges.update(from_targets(node, package, modules))
            if not node.level and node.module:
                external.add(node.module.split(".")[0])
    return {e for e in edges if e is not None and e != mod}, external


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
    pinned = set(pure_core_modules)
    auto = not pinned if auto_discover_pure_core is None else bool(auto_discover_pure_core)
    names = {path: module_of(path) for path in sorted(sources)}
    modules = {mod for mod, _ in names.values()}
    graph: dict[str, set[str]] = {mod: set() for mod in modules}
    external: dict[str, set[str]] = {mod: set() for mod in modules}
    for path, (mod, is_pkg) in names.items():
        try:
            tree = ast.parse(sources[path])
        except (SyntaxError, ValueError):
            continue
        edges, ext = scan(tree, mod, is_pkg, modules)
        graph[mod] |= edges
        external[mod] |= ext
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
        baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    except ValueError as exc:
        print(f"architecture_check: unreadable baseline {baseline_path}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(baseline, dict):
        print(f"architecture_check: baseline {baseline_path} must be a JSON object", file=sys.stderr)
        return 2
    auto = baseline.get("auto_discover_pure_core")
    current = analyze(load_sources(root), baseline.get("pure_core_modules") or (), bool(baseline.get("enforce_sdp")),
                      auto if isinstance(auto, bool) else None)
    if args.write_baseline:
        baseline_path.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    found = new_violations(current, baseline)
    if args.json:
        print(json.dumps({"ok": not found, "violations": found, "current": current}, indent=2, sort_keys=True))
    else:
        print("\n".join(found) if found else "architecture_check: no new violations")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
