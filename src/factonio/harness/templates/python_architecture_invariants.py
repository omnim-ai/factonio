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
                                            [--write-baseline] [--json] [--base REF | --no-base] [--sarif PATH]

Exit 0 when clean or only baselined violations remain; exit 1 on any new violation or ratchet failure; exit 2 on
usage errors. `--write-baseline` re-records the current state and keeps every rule key verbatim (review the diff:
it may only shrink in a healthy PR).

`--base REF` (default ``FACTONIO_BASE_REF``; skipped when neither is set or with ``--no-base``) is a shrink-only
ratchet: the live baseline (a regular file inside ``--root``) is compared with its copy at
``merge-base(REF, HEAD)`` and fails when a baselined set grew or a committed rule was weakened (a baseline absent
there is new). git is only invoked read-only (``--no-optional-locks``).

`--sarif PATH` atomically writes a deterministic SARIF 2.1.0 log (mode 0o600, confined to ``--root``, parent must
exist): one error per new violation / ratchet failure and one accepted suppression per baselined violation.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import fnmatch
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional
from urllib.parse import quote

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


Subject = tuple[Optional[str], ...]  # the modules (or module + I/O name) a violation is about
Item = tuple[str, Subject, str, bool]  # (SARIF rule id, subject, message, baselined)


def classify(current: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[Item]:
    """Every ADP / Pure Core / SDP violation in ``current``, marked baselined when ``baseline`` allows it."""
    allowed_cycles = [set(c) for c in baseline.get("cycles") or []]
    items: list[Item] = [("adp-cycle", tuple(c), f"import cycle: {' -> '.join(c)}",
                          any(set(c) <= allowed for allowed in allowed_cycles)) for c in current["cycles"]]
    allowed_io = baseline.get("pure_core_io") or {}
    items += [("pure-core-io", (mod, name), f"I/O import in pure-core module {mod}: {name}",
               name in set(allowed_io.get(mod) or [])) for mod, names in sorted(current["pure_core_io"].items())
              for name in sorted(set(names))]
    if baseline.get("enforce_sdp"):
        allowed_sdp = {tuple(e) for e in baseline.get("sdp_violations") or []}
        items += [("sdp", (a, b), f"SDP violation: {a} -> {b} (depends on a less stable module)",
                   (a, b) in allowed_sdp) for a, b in current["sdp_violations"]]
    return items


def new_violations(current: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[str]:
    """Violations in ``current`` that the ratchet ``baseline`` does not already allow."""
    return [f"new {message}" for _, _, message, baselined in classify(current, baseline) if not baselined]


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


def _rule_id(key: str, target: Optional[str]) -> str:
    if key == "forbidden_edge_violations":
        return "forbidden-edge"
    return "layer-unmapped-module" if target is None else "layer-upward-import"


def classify_rules(found: Mapping[str, list[Violation]], rules: Rules) -> list[Item]:
    return [(_rule_id(key, b), (a, b), message, (a, b) in rules.allowed[key])
            for key, items in sorted(found.items()) for a, b, message in items]


def new_rule_violations(found: Mapping[str, list[Violation]], rules: Rules) -> list[str]:
    return [f"new {message}" for _, _, message, baselined in classify_rules(found, rules) if not baselined]


# --- shrink-only baseline ratchet (pure) ------------------------------------------------------------------------

PAIR_SETS = ("sdp_violations", "layer_violations", "forbidden_edge_violations")


def _pair_set(doc: Mapping[str, Any], key: str) -> set[tuple[Any, ...]]:
    return {tuple(pair) for pair in doc.get(key) or []}


def _grown(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    """Entries of the live baselined sets that the base copy does not allow."""
    base_cycles = [set(c) for c in base.get("cycles") or []]
    out = [f"cycles grew: {' -> '.join(c)}" for c in live.get("cycles") or []
           if not any(set(c) <= allowed for allowed in base_cycles)]
    base_io = base.get("pure_core_io") or {}
    out += [f"pure_core_io grew: {mod}: {name}" for mod, names in sorted((live.get("pure_core_io") or {}).items())
            for name in sorted(set(names) - set(base_io.get(mod) or []))]
    for key in PAIR_SETS:
        out += [f"{key} grew: {json.dumps(list(pair))}" for pair in sorted(_pair_set(live, key) - _pair_set(base, key),
                                                                         key=repr)]
    return out


def _auto(doc: Mapping[str, Any]) -> bool:
    auto = doc.get("auto_discover_pure_core")
    return auto if isinstance(auto, bool) else not doc.get("pure_core_modules")


def _weakened_pure_core(base: Mapping[str, Any], live: Mapping[str, Any], modules: set[str]) -> list[str]:
    kept = set(live.get("pure_core_modules") or [])
    discovered = {m for m in modules if set(m.split(".")) & PURE_CORE_NAMES} if _auto(base) and not _auto(live) else set()
    out = [f"auto_discover_pure_core turned off, dropping covered module {m}" for m in sorted(discovered - kept)]
    dropped = (set(base.get("pure_core_modules") or []) & modules) - kept
    return out + [f"pure_core_modules dropped {m}, which still exists" for m in sorted(dropped)]


def _weakened_rules(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    out = [f"{flag} weakened from true to false" for flag in ("enforce_sdp", "fail_on_unmapped")
           if base.get(flag) is True and live.get(flag) is not True]
    old_layers, new_layers = base.get("layers") or [], live.get("layers") or []
    if [layer for layer in new_layers if layer in old_layers] != old_layers:
        out.append(f"layers dropped or reordered: {json.dumps(old_layers)} -> {json.dumps(new_layers)}")
    new_map = live.get("module_layers") or {}
    out += [f"module_layers entry {key} removed or re-pointed from {layer}"
            for key, layer in sorted((base.get("module_layers") or {}).items()) if new_map.get(key) != layer]
    new_edges = live.get("forbidden_edges") or []
    return out + [f"forbidden_edges rule removed: {json.dumps(rule, sort_keys=True)}"
                  for rule in base.get("forbidden_edges") or [] if rule not in new_edges]


def ratchet_failures(base: Optional[Mapping[str, Any]], live: Optional[Mapping[str, Any]],
                     modules: set[str]) -> list[str]:
    """Why the ``live`` baseline grew or weakened against its ``base`` copy (``None``: absent); ``modules`` is the
    current module set. A baseline absent at the base is new and always passes."""
    if base is None:
        return []
    if live is None:
        return ["baseline ratchet: the live baseline was deleted"]
    found = _grown(base, live) + _weakened_pure_core(base, live, modules) + _weakened_rules(base, live)
    return [f"baseline ratchet: {message}" for message in found]


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def _is_names(value: Any) -> bool:
    return isinstance(value, list) and all(_is_name(x) for x in value)


def check_recorded(doc: Mapping[str, Any]) -> None:
    """`ValueError` unless the recorded ADP / Pure Core / SDP keys have their baseline shape."""
    cycles, io = doc.get("cycles", []), doc.get("pure_core_io", {})
    if not isinstance(cycles, list) or not all(_is_names(c) for c in cycles):
        raise ValueError("cycles must be a list of module lists")
    if not isinstance(io, dict) or not all(_is_names(names) for names in io.values()):
        raise ValueError("pure_core_io must map modules to lists of import names")
    if not _is_names(doc.get("pure_core_modules", [])):
        raise ValueError("pure_core_modules must be a list of modules")
    _pairs(doc, "sdp_violations", False)


def parse_baseline(text: str, label: str) -> dict[str, Any]:
    """A ratchet-checked baseline: a JSON object (no ``NaN``) with well-formed recorded sets and rules."""
    try:
        doc = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label} is not valid JSON: {str(exc)[:200]}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{label} must be a JSON object")
    try:
        check_recorded(doc)
        parse_rules(doc)
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from None
    return doc


# --- SARIF 2.1.0 (pure) -----------------------------------------------------------------------------------------

SARIF_RULES = {
    "adp-cycle": "No new import cycle (Acyclic Dependencies Principle).",
    "baseline-ratchet": "The architecture baseline only shrinks against the merge-base.",
    "forbidden-edge": "No new import matching a forbidden_edges rule.",
    "layer-unmapped-module": "Every module maps to a layer (fail_on_unmapped).",
    "layer-upward-import": "No new import from a lower onto a higher layer.",
    "pure-core-io": "No new I/O import in a pure-core module.",
    "sdp": "No new dependency onto a less stable module (Stable Dependencies Principle).",
}
SARIF_RULE_IDS = sorted(SARIF_RULES)


class Finding(NamedTuple):
    rule: str
    path: str
    line: int
    message: str
    baselined: bool


def locate(scanned: Scan, rule: str, subject: Subject) -> Site:
    """First import line of the violating edge / I/O import, else line 1 of the module's file."""
    first = str(subject[0])
    sites = scanned.io_sites if rule == "pure-core-io" else scanned.edge_sites
    targets = subject[1:] if rule == "adp-cycle" else subject[1:2]
    keys = [(first, target) for target in targets if target is not None]
    return next((sites[key] for key in keys if key in sites), (scanned.paths[first], 1))


def findings(scanned: Scan, items: list[Item], failures: list[str], baseline_rel: str) -> list[Finding]:
    out = [Finding(rule, *locate(scanned, rule, subject), message if old else f"new {message}", old)
           for rule, subject, message, old in items]
    return out + [Finding("baseline-ratchet", baseline_rel, 1, message, False) for message in failures]


def _sarif_result(finding: Finding) -> dict[str, Any]:
    location = {"artifactLocation": {"uri": quote(finding.path, safe="/")}, "region": {"startLine": finding.line}}
    result: dict[str, Any] = {"ruleId": finding.rule, "ruleIndex": SARIF_RULE_IDS.index(finding.rule),
                              "level": "error", "message": {"text": finding.message},
                              "locations": [{"physicalLocation": location}]}
    if finding.baselined:
        result["suppressions"] = [{"kind": "external", "status": "accepted",
                                   "justification": "recorded in the architecture baseline"}]
    return result


def _sarif_key(result: dict[str, Any]) -> tuple[str, str, int, str]:
    location = result["locations"][0]["physicalLocation"]
    return (result["ruleId"], location["artifactLocation"]["uri"], location["region"]["startLine"],
            result["message"]["text"])


def sarif_log(found: Iterable[Finding]) -> dict[str, Any]:
    rules = [{"id": rule, "name": rule, "shortDescription": {"text": SARIF_RULES[rule]},
              "defaultConfiguration": {"level": "error"}} for rule in SARIF_RULE_IDS]
    driver = {"name": "factonio-architecture-check", "rules": rules}
    results = sorted((_sarif_result(f) for f in found), key=_sarif_key)
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": driver}, "results": results}]}


def sarif_text(log: Mapping[str, Any]) -> str:
    return json.dumps(log, indent=2, sort_keys=True) + "\n"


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


# --- thin shell ---------------------------------------------------------------------------------------------------

def _git(root: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                          timeout=120)


def _inside(real_root: str, path: str) -> str:
    """Root-relative POSIX path of ``path`` (parent resolved); `ValueError` when it leaves the root."""
    parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    name = os.path.basename(os.path.abspath(path))
    rel = os.path.relpath(os.path.join(parent, name), real_root)
    if name in ("", os.curdir, os.pardir) or rel.split(os.sep)[0] == os.pardir:
        raise ValueError(f"{path!r} is outside the root {real_root!r}")
    return Path(rel).as_posix()


def read_live(real_root: str, rel: str) -> Optional[dict[str, Any]]:
    """The live baseline (``None`` when absent); never follows a symlinked final component."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(os.path.join(real_root, rel), flags)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"{rel} must be a regular file")
    with os.fdopen(fd, "rb") as handle:
        return parse_baseline(handle.read().decode("utf-8"), rel)


def read_base(real_root: str, ref: str, rel: str) -> Optional[dict[str, Any]]:
    """The baseline at ``merge-base(ref, HEAD)``, ``None`` when the file does not exist there."""
    if not ref or ref.startswith("-"):
        raise ValueError(f"base ref must be non-empty and not start with '-': {ref!r}")
    merge_base = _git(real_root, "merge-base", ref, "HEAD")
    if merge_base.returncode != 0:
        raise ValueError(f"git merge-base {ref} HEAD failed: {merge_base.stderr.strip()[-300:]}")
    spec = f"{merge_base.stdout.strip()}:./{rel}"
    if _git(real_root, "cat-file", "-e", spec).returncode != 0:
        return None
    shown = _git(real_root, "show", spec)
    if shown.returncode != 0:
        raise ValueError(f"git show {spec} failed: {shown.stderr.strip()[-300:]}")
    return parse_baseline(shown.stdout, f"{rel} at {ref}")


def _open_parent(real_root: str, path: str) -> tuple[int, str]:
    """An ``O_NOFOLLOW`` directory fd for the existing parent of ``path`` inside the root, and the file name."""
    _inside(real_root, path)
    parent = os.path.dirname(os.path.abspath(path))
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    if not os.path.samestat(os.fstat(fd), os.stat(os.path.realpath(parent))):
        os.close(fd)
        raise ValueError(f"{path!r}: its parent directory changed while opening it")
    return fd, os.path.basename(os.path.abspath(path))


def _refuse_non_regular(name: str, dir_fd: int) -> None:
    try:
        mode = os.lstat(name, dir_fd=dir_fd).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"{name!r} exists and is not a regular file (symlinks are refused)")


def write_sarif(real_root: str, path: str, text: str) -> None:
    """Atomically replace ``path`` (inside the root, parent must exist) with ``text``, mode 0o600."""
    dir_fd, name = _open_parent(real_root, path)
    tmp = f".{name}.{os.getpid()}.tmp"
    try:
        _refuse_non_regular(name, dir_fd)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600, dir_fd=dir_fd)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text)
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise
    finally:
        os.close(dir_fd)


class Inputs(NamedTuple):
    baseline: dict[str, Any]
    rules: Rules
    ratchet: Optional[tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]]]]  # (rel, base, live)


def load_inputs(args: argparse.Namespace, real_root: str, baseline_path: Path) -> Inputs:
    ref = None if args.no_base or args.write_baseline else args.base
    if ref is None:
        baseline = load_baseline(baseline_path)
        return Inputs(baseline, parse_rules(baseline), None)
    rel = _inside(real_root, str(baseline_path))
    live = read_live(real_root, rel)
    base = read_base(real_root, ref, rel)
    baseline = live if live is not None else {}
    return Inputs(baseline, parse_rules(baseline), (rel, base, live))


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ratcheted ADP / Pure Core / SDP / layer architecture check.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--baseline", default=None, help=f"default: <root>/{DEFAULT_BASELINE}")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or None,
                        help="shrink-only ratchet against merge-base(REF, HEAD) (default: FACTONIO_BASE_REF)")
    parser.add_argument("--no-base", action="store_true", help="skip the baseline ratchet")
    parser.add_argument("--sarif", default=None, help="write a SARIF 2.1.0 log to PATH (inside --root)")
    return parser.parse_args(argv)


def _print(args: argparse.Namespace, found: list[str], current: Mapping[str, Any]) -> int:
    if args.json:
        print(json.dumps({"ok": not found, "violations": found, "current": current}, indent=2, sort_keys=True))
    else:
        print("\n".join(found) if found else "architecture_check: no new violations")
    return 1 if found else 0


def _fail(exc: BaseException) -> int:
    print(f"architecture_check: {exc}", file=sys.stderr)
    return 2


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    root = Path(args.root).resolve()
    real_root = os.path.realpath(root)
    baseline_path = Path(args.baseline) if args.baseline else root / DEFAULT_BASELINE
    try:
        inputs = load_inputs(args, real_root, baseline_path)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return _fail(exc)
    baseline, rules = inputs.baseline, inputs.rules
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
    rel, base, live = inputs.ratchet or ("", None, None)
    failures = ratchet_failures(base, live, set(scanned.graph))
    items = classify(current, baseline) + classify_rules(found_rules, rules)
    if args.sarif:
        try:
            write_sarif(real_root, args.sarif, sarif_text(sarif_log(findings(scanned, items, failures, rel))))
        except (ValueError, OSError) as exc:
            return _fail(exc)
    found = [f"new {message}" for _, _, message, old in items if not old] + failures
    return _print(args, found, {**current, **recorded_rule_violations(found_rules)})


if __name__ == "__main__":
    sys.exit(main())
