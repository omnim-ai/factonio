#!/usr/bin/env python3
"""Ratcheted Go / Rust architecture graph check (standalone, stdlib only).

Materialized by `hermes factonio harness arch-starter --stack go|rust` as `.factonio/architecture_graph_check.py`
together with `.factonio/architecture_graph_baseline.json`, which declares the rules and records the repository's
pre-existing debt. The graph comes from the toolchain itself, never from parsing sources:

- ``--source go``: ``go list -json ./...`` in ``--root`` (``GOFLAGS=-mod=readonly``, ``GOPROXY=off``). Nodes are the
  listed packages of the workspace modules (full import paths); an import is internal when it lies inside a listed
  module path, otherwise external (the standard library included). A package carrying ``Error``, ``DepsErrors`` or
  ``Incomplete`` fails closed (exit 2). Non-empty ``IgnoredGoFiles`` (build-constraint blind spots) fail unless
  ``allow_ignored_go_files`` is true; ``TestImports`` / ``XTestImports`` count only with ``include_test_imports``.
- ``--source rust``: ``cargo metadata --format-version 1 --no-deps --offline`` in ``--root``. Nodes are the
  ``workspace_members`` crates; a dependency is internal only when it is a path dependency (``source`` null) whose
  canonical ``path`` is a member's manifest directory, never by name alone, otherwise external. Normal dependencies
  always count, ``dev`` ones only with ``include_dev_deps`` and ``build`` ones only with ``include_build_deps``.

Rules (bottom -> top ``layers``; patterns are an exact name or prefix, ``/``-separated for Go packages and
``-`` / ``_``-separated for Rust crates, or ``fnmatchcase`` when containing ``*?[``):

- ADP: no NEW cycle among internal nodes (Tarjan SCCs) not contained in a baselined ``cycles`` entry.
- Layers: ``module_layers`` maps a name or prefix (longest key wins) to a layer; no NEW internal edge from a lower
  onto a higher layer, and with ``fail_on_unmapped`` no NEW unmapped node (``layer_violations``, ``[node, null]``).
- Forbidden edges: no NEW internal or external edge matching a ``{"from", "to", "reason"?}`` rule
  (``forbidden_edge_violations``).
- Pure core: no NEW import from a ``pure_core_modules`` node matching ``pure_core_forbidden_imports`` (default: the
  source's I/O packages / crates, see `DEFAULT_PURE_CORE_FORBIDDEN`) (``pure_core_violations``).

Usage:
    python3 .factonio/architecture_graph_check.py --source go|rust [--root .]
        [--baseline .factonio/architecture_graph_baseline.json] [--write-baseline] [--json]
        [--base REF | --no-base] [--sarif PATH]

Exit 0 when clean or only baselined violations remain; exit 1 on any new violation or ratchet failure; exit 2 on a
usage, config, tool, build or write error. ``--write-baseline`` atomically re-records the current violations (a
mode 0o600 regular file inside ``--root``, parent must exist) and keeps every rule key verbatim (review the diff: it may only
shrink in a healthy PR).

``--base REF`` (default ``FACTONIO_BASE_REF``; skipped when neither is set or with ``--no-base``) is a shrink-only
ratchet: the live baseline (a regular file inside ``--root``) is compared with its copy at ``merge-base(REF, HEAD)``
and fails when a recorded set grew or a committed rule was weakened, including a new ``module_layers`` key that moves
a committed key or graph node to another layer (a baseline absent there is new). git is only
invoked read-only (``--no-optional-locks``).

``--sarif PATH`` atomically writes a deterministic SARIF 2.1.0 log (mode 0o600, confined to ``--root``, parent must
exist): one error per new violation / ratchet failure and one accepted suppression per baselined violation.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence
from urllib.parse import quote

SOURCES = ("go", "rust")
SCHEMA_VERSIONS = (1,)
DEFAULT_BASELINE = ".factonio/architecture_graph_baseline.json"
SEPARATORS = {"go": ("/",), "rust": ("-", "_")}
MANIFESTS = {"go": "go.mod", "rust": "Cargo.toml"}
DEFAULT_PURE_CORE_FORBIDDEN = {
    "go": ("database/sql", "net", "net/http", "os/exec", "syscall"),
    "rust": ("diesel", "hyper", "reqwest", "rusqlite", "sqlx", "tokio"),
}
# Source knob -> (the source it applies to, its strict value): moving a knob away from it weakens the ratchet.
KNOBS = {"include_test_imports": ("go", True), "allow_ignored_go_files": ("go", False),
         "include_dev_deps": ("rust", True), "include_build_deps": ("rust", True)}
RULE_KEYS = ("layers", "module_layers", "fail_on_unmapped", "forbidden_edges", "pure_core_modules",
             "pure_core_forbidden_imports", *KNOBS)
PAIR_SETS = ("layer_violations", "forbidden_edge_violations", "pure_core_violations")
GLOB_CHARS = frozenset("*?[")
TOOL_TIMEOUT = 600


# --- graph sources (pure) ----------------------------------------------------------------------------------------

class Graph(NamedTuple):
    """Internal nodes -> internal deps / external deps, each node's repo-relative file and Go ignored files."""
    internal: dict[str, set[str]]
    external: dict[str, set[str]]
    paths: dict[str, str]
    ignored: dict[str, list[str]]


def _show(value: Any) -> str:
    return ascii(value)[:80]


def _rel_or(real_root: str, path: Any, fallback: str) -> str:
    """``path`` relative to the root as POSIX, else ``fallback`` when it is not a string inside the root."""
    if not isinstance(path, str) or not os.path.isabs(path):
        return fallback
    rel = os.path.relpath(path, real_root)
    return fallback if rel == os.curdir or rel.split(os.sep)[0] == os.pardir else Path(rel).as_posix()


def parse_go_stream(text: str) -> list[dict[str, Any]]:
    """The concatenated JSON objects ``go list -json`` prints; ``ValueError`` on anything else."""
    decoder, pos = json.JSONDecoder(), 0
    out: list[dict[str, Any]] = []
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos == len(text):
            return out
        try:
            obj, pos = decoder.raw_decode(text, pos)
        except ValueError as exc:
            raise ValueError(f"go list printed invalid JSON: {str(exc)[:200]}") from None
        if not isinstance(obj, dict) or not isinstance(obj.get("ImportPath"), str):
            raise ValueError("go list printed a JSON value that is not a package object")
        out.append(obj)


def go_package_errors(packages: Iterable[Mapping[str, Any]]) -> list[str]:
    """One message per package carrying ``Error``, non-empty ``DepsErrors`` or ``Incomplete``."""
    out = []
    for pkg in packages:
        name = _show(pkg.get("ImportPath"))
        error = pkg.get("Error")
        if error:
            out.append(f"go list: package {name}: {_show(error.get('Err', error) if isinstance(error, dict) else error)}")
        elif pkg.get("DepsErrors"):
            out.append(f"go list: package {name} has dependency errors: {_show(pkg['DepsErrors'])}")
        elif pkg.get("Incomplete"):
            out.append(f"go list: package {name} is incomplete")
    return out


def _strings(value: Any) -> list[str]:
    return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []


def _go_module_paths(packages: Sequence[Mapping[str, Any]], go_mod: str) -> set[str]:
    paths = {pkg["Module"]["Path"] for pkg in packages
             if isinstance(pkg.get("Module"), dict) and isinstance(pkg["Module"].get("Path"), str)}
    words = [line.split() for line in go_mod.splitlines()]
    return paths | {w[1].strip('"') for w in words if len(w) >= 2 and w[0] == "module"}


def _within(name: str, modules: set[str]) -> bool:
    return any(name == mod or name.startswith(mod + "/") for mod in modules)


def _go_file(real_root: str, pkg: Mapping[str, Any]) -> str:
    files = sorted(_strings(pkg.get("GoFiles")) + _strings(pkg.get("TestGoFiles")))
    directory = pkg.get("Dir")
    if not files or not isinstance(directory, str):
        return MANIFESTS["go"]
    return _rel_or(real_root, os.path.join(directory, files[0]), MANIFESTS["go"])


def go_graph(packages: Sequence[Mapping[str, Any]], real_root: str, go_mod: str = "",
             include_test_imports: bool = False) -> Graph:
    """The package graph of ``go list -json ./...`` output (``go_package_errors`` must be empty)."""
    listed = [pkg for pkg in packages if not pkg.get("Standard")]
    modules = _go_module_paths(listed, go_mod) | {pkg["ImportPath"] for pkg in listed}
    graph = Graph({}, {}, {}, {})
    for pkg in listed:
        node = pkg["ImportPath"]
        imports = set(_strings(pkg.get("Imports")))
        if include_test_imports:
            imports |= set(_strings(pkg.get("TestImports"))) | set(_strings(pkg.get("XTestImports")))
        imports.discard(node)
        graph.internal[node] = {i for i in imports if _within(i, modules)}
        graph.external[node] = imports - graph.internal[node]
        graph.paths[node] = _go_file(real_root, pkg)
        if _strings(pkg.get("IgnoredGoFiles")):
            graph.ignored[node] = sorted(_strings(pkg.get("IgnoredGoFiles")))
    for deps in list(graph.internal.values()):
        for dep in deps - set(graph.internal):
            graph.internal[dep], graph.external[dep] = set(), set()
            graph.paths[dep] = MANIFESTS["go"]
    return graph


def _counted(dep: Mapping[str, Any], include_dev: bool, include_build: bool) -> bool:
    kind = dep.get("kind")
    return kind is None or (kind == "dev" and include_dev) or (kind == "build" and include_build)


def _dep_dir(real_root: str, dep: Mapping[str, Any]) -> str:
    """A path dependency's canonical directory; ``""`` for a registry / git (``source`` set) or path-less one."""
    path = dep.get("path")
    if dep.get("source") is not None or not isinstance(path, str) or not path:
        return ""
    return os.path.realpath(os.path.join(real_root, path))


def cargo_graph(meta: Any, real_root: str, include_dev: bool = False, include_build: bool = False) -> Graph:
    """The workspace crate graph of ``cargo metadata --format-version 1 --no-deps`` output."""
    if not isinstance(meta, dict) or not isinstance(meta.get("packages"), list) \
            or not isinstance(meta.get("workspace_members"), list):
        raise ValueError("cargo metadata printed no packages / workspace_members")
    members = set(_strings(meta["workspace_members"]))
    crates = [p for p in meta["packages"] if isinstance(p, dict) and p.get("id") in members]
    if any(not isinstance(p.get("name"), str) or not isinstance(p.get("dependencies"), list) for p in crates):
        raise ValueError("cargo metadata printed a workspace package without a name or dependencies list")
    by_dir = {os.path.realpath(os.path.dirname(os.path.join(real_root, p["manifest_path"]))): p["name"]
              for p in crates if isinstance(p.get("manifest_path"), str) and p["manifest_path"]}
    graph = Graph({}, {}, {}, {})
    for crate in crates:
        name = crate["name"]
        internal, external = graph.internal.setdefault(name, set()), graph.external.setdefault(name, set())
        for dep in crate["dependencies"]:
            if isinstance(dep, dict) and isinstance(dep.get("name"), str) and _counted(dep, include_dev, include_build):
                target = by_dir.get(_dep_dir(real_root, dep))
                if target is None:
                    external.add(dep["name"])
                elif target != name:
                    internal.add(target)
        graph.paths[name] = _rel_or(real_root, crate.get("manifest_path"), MANIFESTS["rust"])
    return graph


# --- rules (pure) ------------------------------------------------------------------------------------------------

class Rules(NamedTuple):
    """Validated rule keys; ``layers`` is ``None`` when no layer rule is declared."""
    source: str
    layers: Optional[tuple[str, ...]]
    module_layers: dict[str, str]
    fail_on_unmapped: bool
    forbidden_edges: tuple[dict[str, str], ...]
    pure_core_modules: tuple[str, ...]
    pure_core_forbidden: tuple[str, ...]
    knobs: dict[str, bool]
    cycles: tuple[frozenset[str], ...]
    allowed: dict[str, frozenset[tuple[str, Optional[str]]]]


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and value != "" and value == value.strip() and "\x00" not in value


def _is_names(value: Any) -> bool:
    return isinstance(value, list) and all(_is_name(x) for x in value)


def _names(doc: Mapping[str, Any], key: str, default: Iterable[str] = ()) -> tuple[str, ...]:
    value = doc.get(key, list(default))
    if not _is_names(value):
        raise ValueError(f"{key} must be a list of non-empty names or patterns")
    return tuple(value)


def _layers(doc: Mapping[str, Any]) -> Optional[tuple[str, ...]]:
    if "layers" not in doc:
        return None
    layers = doc["layers"]
    if not _is_names(layers) or len(set(layers)) != len(layers):
        raise ValueError("layers must be a list of unique non-empty layer names (bottom -> top)")
    return tuple(layers)


def _module_layers(doc: Mapping[str, Any], layers: Optional[tuple[str, ...]]) -> dict[str, str]:
    mapping = doc.get("module_layers", {})
    if not isinstance(mapping, dict):
        raise ValueError("module_layers must be an object mapping a package / crate or prefix to a layer")
    for key, layer in mapping.items():
        if not _is_name(key) or GLOB_CHARS & set(key):
            raise ValueError(f"module_layers key {_show(key)} must be a package / crate or prefix without *?[")
        if layer not in (layers or ()):
            raise ValueError(f"module_layers[{_show(key)}] names unknown layer {_show(layer)}")
    return dict(mapping)


def _bool(doc: Mapping[str, Any], key: str) -> bool:
    value = doc.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def _forbidden_edges(doc: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    rules = doc.get("forbidden_edges", [])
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


def _pairs(doc: Mapping[str, Any], key: str) -> frozenset[tuple[str, Optional[str]]]:
    nullable = key == "layer_violations"
    pairs = doc.get(key, [])
    if not isinstance(pairs, list) or not all(_is_pair(p, nullable) for p in pairs):
        raise ValueError(f"{key} must be a list of [from, to] pairs" + (" ([node, null] when unmapped)"
                                                                         if nullable else ""))
    return frozenset((p[0], p[1]) for p in pairs)


def _header(doc: Mapping[str, Any], source: str) -> None:
    version = doc.get("schema_version", 1)
    if type(version) is not int or version not in SCHEMA_VERSIONS:
        raise ValueError(f"schema_version must be 1, got {_show(version)}")
    if doc.get("source", source) != source:
        raise ValueError(f"baseline source {_show(doc.get('source'))} does not match --source {source}")


def parse_rules(doc: Mapping[str, Any], source: str) -> Rules:
    """Validate ``doc`` (a baseline) for ``source``; ``ValueError`` names the first malformed key."""
    _header(doc, source)
    layers = _layers(doc)
    if "module_layers" in doc and layers is None:
        raise ValueError("module_layers requires layers")
    if _bool(doc, "fail_on_unmapped") and layers is None:
        raise ValueError("fail_on_unmapped requires layers")
    cycles = doc.get("cycles", [])
    if not isinstance(cycles, list) or not all(_is_names(c) for c in cycles):
        raise ValueError("cycles must be a list of node lists")
    return Rules(source, layers, _module_layers(doc, layers), _bool(doc, "fail_on_unmapped"), _forbidden_edges(doc),
                 _names(doc, "pure_core_modules"),
                 _names(doc, "pure_core_forbidden_imports", DEFAULT_PURE_CORE_FORBIDDEN[source]),
                 {knob: _bool(doc, knob) for knob in KNOBS}, tuple(frozenset(c) for c in cycles),
                 {key: _pairs(doc, key) for key in PAIR_SETS})


def matches(name: str, pattern: str, seps: tuple[str, ...]) -> bool:
    if GLOB_CHARS & set(pattern):
        return fnmatch.fnmatchcase(name, pattern)
    return name == pattern or any(name.startswith(pattern + sep) for sep in seps)


def layer_of(name: str, module_layers: Mapping[str, str], seps: tuple[str, ...]) -> Optional[str]:
    keys = [k for k in module_layers if matches(name, k, seps)]
    return module_layers[max(keys, key=len)] if keys else None


# --- checks (pure) -----------------------------------------------------------------------------------------------

def _pop_component(v: str, stack: list[str], on_stack: set[str], out: list[list[str]]) -> None:
    comp = stack[stack.index(v):]
    del stack[stack.index(v):]
    on_stack.difference_update(comp)
    if len(comp) > 1:
        out.append(sorted(comp))


def cycles(graph: Mapping[str, set[str]]) -> list[list[str]]:
    """Every strongly connected component of more than one node (iterative Tarjan, sorted)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[list[str]] = []
    for root in sorted(graph):
        if root in index:
            continue
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(sorted(graph.get(root, ()))))]
        while work:
            v, children = work[-1]
            w = next(children, None)
            if w is None:
                work.pop()
                if low[v] == index[v]:
                    _pop_component(v, stack, on_stack, out)
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[v])
            elif w not in index:
                index[w] = low[w] = len(index)
                stack.append(w)
                on_stack.add(w)
                work.append((w, iter(sorted(graph.get(w, ())))))
            elif w in on_stack:
                low[v] = min(low[v], index[w])
    return sorted(out)


Violation = tuple[str, Optional[str], str]  # (from, to or None for an unmapped node, message)


def _layer_violations(graph: Graph, rules: Rules, layers: tuple[str, ...]) -> list[Violation]:
    seps = SEPARATORS[rules.source]
    layer = {n: layer_of(n, rules.module_layers, seps) for n in graph.internal}
    out: list[Violation] = [(n, None, f"unmapped module: {n} matches no module_layers entry")
                            for n in sorted(graph.internal) if rules.fail_on_unmapped and layer[n] is None]
    for a in sorted(graph.internal):
        for b in sorted(graph.internal[a]):
            la, lb = layer[a], layer.get(b)
            if la is not None and lb is not None and layers.index(lb) > layers.index(la):
                out.append((a, b, f"layer violation: {a} (layer {la}) imports {b} (higher layer {lb})"))
    return out


def _edges(graph: Graph) -> list[tuple[str, str]]:
    return sorted((a, b) for a in graph.internal for b in graph.internal[a] | graph.external.get(a, set()))


def _forbidden_violations(graph: Graph, rules: Rules) -> list[Violation]:
    seps = SEPARATORS[rules.source]
    out: list[Violation] = []
    for a, b in _edges(graph):
        rule = next((r for r in rules.forbidden_edges if matches(a, r["from"], seps) and matches(b, r["to"], seps)),
                    None)
        if rule is not None:
            reason = f": {rule['reason']}" if rule.get("reason") else ""
            out.append((a, b, f"forbidden edge: {a} -> {b} (rule {rule['from']} -> {rule['to']}){reason}"))
    return out


def _pure_core_violations(graph: Graph, rules: Rules) -> list[Violation]:
    seps = SEPARATORS[rules.source]
    return [(a, b, f"forbidden import in pure-core module {a}: {b}") for a, b in _edges(graph)
            if any(matches(a, m, seps) for m in rules.pure_core_modules)
            and any(matches(b, p, seps) for p in rules.pure_core_forbidden)]


def rule_violations(graph: Graph, rules: Rules) -> dict[str, list[Violation]]:
    """Current violations of every rule, keyed by its baseline array name."""
    layers = rules.layers
    return {"layer_violations": _layer_violations(graph, rules, layers) if layers is not None else [],
            "forbidden_edge_violations": _forbidden_violations(graph, rules),
            "pure_core_violations": _pure_core_violations(graph, rules)}


def recorded(graph: Graph, found: Mapping[str, list[Violation]]) -> dict[str, Any]:
    """The recorded (baselined) sets of the current state."""
    return {"cycles": cycles(graph.internal), **{key: [[a, b] for a, b, _ in items] for key, items in found.items()}}


Item = tuple[str, tuple[str, Optional[str]], str, bool]  # (SARIF rule id, (from, to), message, baselined)
RULE_IDS = {"forbidden_edge_violations": "forbidden-edge", "pure_core_violations": "pure-core-import"}


def classify(graph: Graph, found: Mapping[str, list[Violation]], rules: Rules) -> list[Item]:
    """Every current violation, marked baselined when the baseline allows it (ignored Go files never are)."""
    items: list[Item] = [("adp-cycle", (c[0], c[1]), f"import cycle: {' -> '.join(c)}",
                          any(set(c) <= allowed for allowed in rules.cycles)) for c in cycles(graph.internal)]
    for key, violations in sorted(found.items()):
        default = "layer-unmapped-module" if key == "layer_violations" else ""
        items += [(RULE_IDS.get(key) or (default if b is None else "layer-upward-import"), (a, b), message,
                   (a, b) in rules.allowed[key]) for a, b, message in violations]
    if not rules.knobs["allow_ignored_go_files"]:
        items += [("go-ignored-files", (pkg, None), f"build-constraint blind spot: package {pkg} ignores "
                   f"{', '.join(files)} (set allow_ignored_go_files: true to accept)", False)
                  for pkg, files in sorted(graph.ignored.items())]
    return items


# --- shrink-only baseline ratchet (pure) -------------------------------------------------------------------------

def _pair_set(doc: Mapping[str, Any], key: str) -> set[tuple[Any, ...]]:
    return {tuple(pair) for pair in doc.get(key) or []}


def _grown(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    base_cycles = [set(c) for c in base.get("cycles") or []]
    out = [f"cycles grew: {' -> '.join(c)}" for c in live.get("cycles") or []
           if not any(set(c) <= allowed for allowed in base_cycles)]
    for key in PAIR_SETS:
        out += [f"{key} grew: {json.dumps(list(pair))}" for pair in sorted(_pair_set(live, key) - _pair_set(base, key),
                                                                         key=repr)]
    return out


def _dropped(base: Mapping[str, Any], live: Mapping[str, Any], key: str, default: Iterable[str]) -> list[str]:
    kept = set(live.get(key, list(default)))
    return [f"{key} dropped {name}" for name in sorted(set(base.get(key, list(default))) - kept)]


def _weakened_flags(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    strict = {"fail_on_unmapped": True, **{knob: value for knob, (_, value) in KNOBS.items()}}
    return [f"{flag} weakened from {json.dumps(value)} to {json.dumps(not value)}" for flag, value in strict.items()
            if base.get(flag, False) is value and live.get(flag, False) is not value]


def _reassigned_layers(old_map: Mapping[str, str], new_map: Mapping[str, str], seps: tuple[str, ...],
                       nodes: Iterable[str]) -> list[str]:
    """Committed entries stay, and no new (more specific or glob) key may move a committed key or graph node to
    another layer than the committed mapping gives it."""
    out = [f"module_layers entry {key} removed or re-pointed from {layer}"
           for key, layer in sorted(old_map.items()) if new_map.get(key) != layer]
    for name in sorted((set(new_map) | set(nodes)) - {key for key in old_map if new_map.get(key) != old_map[key]}):
        committed, now = layer_of(name, old_map, seps), layer_of(name, new_map, seps)
        if committed is not None and now != committed:
            out.append(f"module_layers moves {name} from committed layer {committed} to {now}")
    return out


def _weakened_rules(base: Mapping[str, Any], live: Mapping[str, Any], source: str, nodes: Iterable[str]) -> list[str]:
    out: list[str] = []
    old_layers, new_layers = base.get("layers") or [], live.get("layers") or []
    if [layer for layer in new_layers if layer in old_layers] != old_layers:
        out.append(f"layers dropped or reordered: {json.dumps(old_layers)} -> {json.dumps(new_layers)}")
    out += _reassigned_layers(base.get("module_layers") or {}, live.get("module_layers") or {}, SEPARATORS[source],
                              nodes)
    new_edges = live.get("forbidden_edges") or []
    out += [f"forbidden_edges rule removed: {json.dumps(rule, sort_keys=True)}"
            for rule in base.get("forbidden_edges") or [] if rule not in new_edges]
    out += _dropped(base, live, "pure_core_modules", ())
    return out + _dropped(base, live, "pure_core_forbidden_imports", DEFAULT_PURE_CORE_FORBIDDEN[source])


def ratchet_failures(base: Optional[Mapping[str, Any]], live: Optional[Mapping[str, Any]], source: str,
                     nodes: Iterable[str] = ()) -> list[str]:
    """Why the ``live`` baseline grew or weakened against its ``base`` copy (``None``: absent) for the graph's
    internal ``nodes``. A baseline absent at the base is new and always passes."""
    if base is None:
        return []
    if live is None:
        return ["baseline ratchet: the live baseline was deleted"]
    found = _grown(base, live) + _weakened_flags(base, live) + _weakened_rules(base, live, source, nodes)
    return [f"baseline ratchet: {message}" for message in found]


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def parse_baseline(text: str, label: str, source: str) -> dict[str, Any]:
    """A ratchet-checked baseline: a JSON object (no ``NaN``) with well-formed rules and recorded sets."""
    try:
        doc = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{label} is not valid JSON: {str(exc)[:200]}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{label} must be a JSON object")
    try:
        parse_rules(doc, source)
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from None
    return doc


# --- SARIF 2.1.0 (pure) ------------------------------------------------------------------------------------------

SARIF_RULES = {
    "adp-cycle": "No new dependency cycle (Acyclic Dependencies Principle).",
    "baseline-ratchet": "The architecture graph baseline only shrinks against the merge-base.",
    "forbidden-edge": "No new dependency matching a forbidden_edges rule.",
    "go-ignored-files": "No Go file hidden by build constraints (allow_ignored_go_files).",
    "layer-unmapped-module": "Every package / crate maps to a layer (fail_on_unmapped).",
    "layer-upward-import": "No new dependency from a lower onto a higher layer.",
    "pure-core-import": "No new forbidden import in a pure-core package / crate.",
}
SARIF_RULE_IDS = sorted(SARIF_RULES)


class Finding(NamedTuple):
    rule: str
    path: str
    message: str
    baselined: bool


def findings(graph: Graph, items: list[Item], failures: list[str], baseline_rel: str, source: str) -> list[Finding]:
    out = [Finding(rule, graph.paths.get(subject[0], MANIFESTS[source]), message if old else f"new {message}", old)
           for rule, subject, message, old in items]
    return out + [Finding("baseline-ratchet", baseline_rel, message, False) for message in failures]


def _sarif_result(finding: Finding) -> dict[str, Any]:
    location = {"artifactLocation": {"uri": quote(finding.path, safe="/")}, "region": {"startLine": 1}}
    result: dict[str, Any] = {"ruleId": finding.rule, "ruleIndex": SARIF_RULE_IDS.index(finding.rule),
                              "level": "error", "message": {"text": finding.message},
                              "locations": [{"physicalLocation": location}]}
    if finding.baselined:
        result["suppressions"] = [{"kind": "external", "status": "accepted",
                                   "justification": "recorded in the architecture graph baseline"}]
    return result


def _sarif_key(result: dict[str, Any]) -> tuple[str, str, str]:
    uri = result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    return result["ruleId"], uri, result["message"]["text"]


def sarif_log(found: Iterable[Finding]) -> dict[str, Any]:
    rules = [{"id": rule, "name": rule, "shortDescription": {"text": SARIF_RULES[rule]},
              "defaultConfiguration": {"level": "error"}} for rule in SARIF_RULE_IDS]
    driver = {"name": "factonio-architecture-graph-check", "rules": rules}
    results = sorted((_sarif_result(f) for f in found), key=_sarif_key)
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
            "runs": [{"tool": {"driver": driver}, "results": results}]}


def sarif_text(log: Mapping[str, Any]) -> str:
    return json.dumps(log, indent=2, sort_keys=True) + "\n"


# --- thin shell --------------------------------------------------------------------------------------------------

def _run(argv: list[str], cwd: str, env: Mapping[str, str]) -> str:
    try:
        proc = subprocess.run(argv, cwd=cwd, env=dict(env), capture_output=True, text=True, timeout=TOOL_TIMEOUT)
    except FileNotFoundError:
        raise ValueError(f"{argv[0]} is not on PATH") from None
    except subprocess.TimeoutExpired:
        raise ValueError(f"{' '.join(argv)} timed out after {TOOL_TIMEOUT}s") from None
    if proc.returncode != 0:
        raise ValueError(f"{' '.join(argv)} failed (exit {proc.returncode}): {proc.stderr.strip()[-500:]}")
    return proc.stdout


def go_env(environ: Mapping[str, str]) -> dict[str, str]:
    """``environ`` (``PATH`` and Go cache variables kept) forced read-only and offline."""
    return {**environ, "GOFLAGS": "-mod=readonly", "GOPROXY": "off"}


def _read_text(path: str) -> str:
    with contextlib.suppress(OSError):
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    return ""


def load_graph(source: str, real_root: str, knobs: Mapping[str, bool]) -> Graph:
    if source == "go":
        packages = parse_go_stream(_run(["go", "list", "-json", "./..."], real_root, go_env(os.environ)))
        errors = go_package_errors(packages)
        if errors:
            raise ValueError("; ".join(errors[:20]))
        return go_graph(packages, real_root, _read_text(os.path.join(real_root, "go.mod")),
                        knobs["include_test_imports"])
    out = _run(["cargo", "metadata", "--format-version", "1", "--no-deps", "--offline"], real_root, os.environ)
    try:
        meta = json.loads(out, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"cargo metadata printed invalid JSON: {str(exc)[:200]}") from None
    return cargo_graph(meta, real_root, knobs["include_dev_deps"], knobs["include_build_deps"])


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


def read_live(real_root: str, rel: str, source: str) -> Optional[dict[str, Any]]:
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
        return parse_baseline(handle.read().decode("utf-8"), rel, source)


def read_base(real_root: str, ref: str, rel: str, source: str) -> Optional[dict[str, Any]]:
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
    return parse_baseline(shown.stdout, f"{rel} at {ref}", source)


def _root_parts(real_root: str, path: str) -> list[str]:
    """Lexical components of ``path`` below its shortest ancestor resolving to the root (never ``..``)."""
    _inside(real_root, path)
    parts = Path(os.path.abspath(path)).parts
    for end in range(1, len(parts)):
        if os.path.realpath(os.path.join(*parts[:end])) == real_root:
            return list(parts[end:])
    raise ValueError(f"{path!r} is outside the root {real_root!r}")


def _open_parent(real_root: str, path: str) -> tuple[int, str]:
    """A directory fd for the parent of ``path``, walked from the root one ``O_NOFOLLOW`` component at a time."""
    *dirs, name = _root_parts(real_root, path)
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(real_root, flags)
    for part in dirs:
        try:
            child = os.open(part, flags, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd, name


def _refuse_non_regular(name: str, dir_fd: int) -> None:
    try:
        mode = os.lstat(name, dir_fd=dir_fd).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"{name!r} exists and is not a regular file (symlinks are refused)")


def write_atomic(real_root: str, path: str, text: str) -> None:
    """Atomically replace ``path`` (inside the root, parent must exist, no symlinks) with ``text``, mode 0o600."""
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


def load_baseline(path: Path, source: str) -> dict[str, Any]:
    if not os.path.lexists(path):
        return {}
    if not path.is_file():
        raise ValueError(f"{path} exists and is not a regular file")
    return parse_baseline(path.read_text(encoding="utf-8"), str(path), source)


class Inputs(NamedTuple):
    baseline: dict[str, Any]
    rules: Rules
    ratchet: Optional[tuple[str, Optional[dict[str, Any]], Optional[dict[str, Any]]]]  # (rel, base, live)


def load_inputs(args: argparse.Namespace, real_root: str, baseline_path: Path) -> Inputs:
    ref = None if args.no_base or args.write_baseline else args.base
    if ref is None:
        baseline = load_baseline(baseline_path, args.source)
        return Inputs(baseline, parse_rules(baseline, args.source), None)
    rel = _inside(real_root, str(baseline_path))
    live = read_live(real_root, rel, args.source)
    base = read_base(real_root, ref, rel, args.source)
    baseline = live if live is not None else {}
    return Inputs(baseline, parse_rules(baseline, args.source), (rel, base, live))


def _parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Ratcheted Go / Rust architecture graph check (cycles, layers, "
                                                 "forbidden edges, pure core).")
    parser.add_argument("--source", required=True, choices=SOURCES,
                        help="go: go list -json ./...; rust: cargo metadata --no-deps --offline")
    parser.add_argument("--root", default=".")
    parser.add_argument("--baseline", default=None, help=f"default: <root>/{DEFAULT_BASELINE}")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or None,
                        help="shrink-only ratchet against merge-base(REF, HEAD) (default: FACTONIO_BASE_REF)")
    parser.add_argument("--no-base", action="store_true", help="skip the baseline ratchet")
    parser.add_argument("--sarif", default=None, help="write a SARIF 2.1.0 log to PATH (inside --root)")
    return parser.parse_args(argv)


def _fail(exc: BaseException) -> int:
    print(f"architecture_graph_check: {exc}", file=sys.stderr)
    return 2


def _write_baseline(real_root: str, path: Path, baseline: Mapping[str, Any], source: str,
                    current: Mapping[str, Any]) -> int:
    kept = {key: baseline[key] for key in RULE_KEYS if key in baseline}
    doc = {"schema_version": 1, "source": source, **kept, **current}
    try:
        write_atomic(real_root, str(path), json.dumps(doc, indent=2, sort_keys=True) + "\n")
    except (ValueError, OSError) as exc:
        return _fail(exc)
    return 0


def _report(args: argparse.Namespace, found: list[str], current: Mapping[str, Any]) -> int:
    if args.json:
        print(json.dumps({"ok": not found, "violations": found, "current": current}, indent=2, sort_keys=True))
    else:
        print("\n".join(found) if found else "architecture_graph_check: no new violations")
    return 1 if found else 0


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    real_root = os.path.realpath(args.root)
    baseline_path = Path(args.baseline) if args.baseline else Path(real_root) / DEFAULT_BASELINE
    try:
        inputs = load_inputs(args, real_root, baseline_path)
        graph = load_graph(args.source, real_root, inputs.rules.knobs)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return _fail(exc)
    found_rules = rule_violations(graph, inputs.rules)
    current = recorded(graph, found_rules)
    if args.write_baseline:
        return _write_baseline(real_root, baseline_path, inputs.baseline, args.source, current)
    rel, base, live = inputs.ratchet or ("", None, None)
    failures = ratchet_failures(base, live, args.source, graph.internal)
    items = classify(graph, found_rules, inputs.rules)
    if args.sarif:
        try:
            write_atomic(real_root, args.sarif, sarif_text(sarif_log(findings(graph, items, failures, rel,
                                                                              args.source))))
        except (ValueError, OSError) as exc:
            return _fail(exc)
    found = [f"new {message}" for _, _, message, old in items if not old] + failures
    return _report(args, found, current)


if __name__ == "__main__":
    sys.exit(main())
