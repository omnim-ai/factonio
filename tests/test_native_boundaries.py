"""Which module may reach each native Hermes responsibility, over every production file (#770).

``-k transaction``: Hermes's Kanban write transaction is reached only by `store_kanban.board_txn`. What the callers do
through that adapter is pinned in `tests/test_native_isolation.py`.

``-k routing``: Hermes's session context, notifier profile and Card subscriptions are read only by
`foundation.kanban_subscribe`, except by the functions in `ROUTING_READERS`, each for the names it lists. Its raw
`ROUTING_HELPERS` are its own; `subscription_reads` is what it hands out.

``-k settings``: Hermes's configuration reader and the host's consent facts are reached only by the functions in
`SETTINGS_READERS`, each for the names it lists; so are the two helpers that hand a raw reader out.

``-k host_import``: the adapter, the specialist rerun, the worker answer and the settings readers import exactly the
host names reviewed in `tools/sdk_advisory_baseline.json`, which counts every import statement, lazy ones included;
`tests/check_kanban_sdk.py` measures the whole package with Hermes's own validator.

``-k accounting``: the import statements of the whole package, tools included, and its native entry point are exactly the
reviewed findings, by identity and count, on a host without the SDK too. `docs/hermes-dependencies.md` places each once.

The first three rules use one scan. It reads one file at a time, runs nothing, and refuses what it
cannot read:

- Spelling a restricted name, also in a string or in literals joined together.
- Looking a module up by name (`import_module`, ``__import__``, ``sys.modules``), unless the name is literal, this
  module's own, or an unknown root followed by the literal path of a Factonio module.
- Any use of a Hermes module, of either owner or of a module under an unknown root, except reading a literal attribute,
  comparing it, or handing it to a plain name or to a function of the same file. The scan follows that name in its scope.
- Binding a name that these rules trust (`TRUSTED`), also as a parameter or a pattern capture.

`REVIEWED` lists the exact statements exempt from all but the first rule, and why.
Not covered: code run from text or a file path (``exec``, ``importlib.util``, ``runpy``), other finders
(``pkgutil.resolve_name``), namespaces and frames (``globals()``, ``inspect``, ``gc``), and a Hermes module outside
`HERMES_CORE_PACKAGES`, or passed on after it arrived from another file, a call or another Hermes module's attribute.
Nor a settings helper taken from Factonio's own module under a computed name."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from collections import Counter
from functools import cache, partial
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Iterator
from unittest import mock

from tests import test_native_isolation as pins
from tests import test_sdk_advisory as sdk
from tests.test_architecture_invariants import HERMES_CORE_PACKAGES, ROOT, _parse, _walk

ADAPTER = "src/factonio/foundation/store_kanban.py"
# Only the adapter spells these: the host's primitive and the one function that imports it. The connection module may
# be named elsewhere only to import another of its names from it, never as an object that also carries the primitive.
TRANSACTION = re.compile(r"\b(?:write_txn|_host_txn|kanban_db_connect)\b")
ROUTING_OWNER = "src/factonio/foundation/kanban_subscribe.py"
ROUTING = re.compile(r"\b(?:\w*_notify_subs?|kanban_db_notify|session_context|\w+_session_env|"
                     r"(?:current|get_active)_profile_name)\b")
# The owner's functions that hand out those raw host calls. No other file may spell them; `subscription_reads` is public.
ROUTING_HELPERS = ("_session_env", "_notifier_profile", "_subscriptions")
OUTSIDE = re.compile(rf"{ROUTING.pattern}|\b(?:{'|'.join(ROUTING_HELPERS)})\b")
# Reads that are not routing: what each function may spell, and why it keeps its own access.
ROUTING_READERS = {
    "src/factonio/entrypoints/agent_tools.py": {
        "_session_reader": {"session_context", "get_session_env"}},  # consent: a failed read blocks, routing swallows it
    "src/factonio/config/config/workers.py": {
        "_current_profile_name": {"current_profile_name"}},  # worker detection: no name is "", not the notifier default
    "src/factonio/metrics/card_scope.py": {
        "_discover_session_scope": {"kanban_notify_subs"}},  # every Card of one chat: Hermes lists them per Card only
}
# Hermes's configuration, and what it knows of the current turn and its approver.
SETTINGS = re.compile(r"\b(?:(?:hermes_cli|gateway)\.config\w*|(?:load|read_raw|read_user)_config\w*|cfg_get|"
                      r"get_config_(?:path|value)|session_finite|tools\.approval\w*)\b")
SETTINGS_OUTSIDE = re.compile(rf"{SETTINGS.pattern}|\b(?:active_config_reader|_session_reader)\b")
CONSENT = "src/factonio/entrypoints/agent_tools.py"
SETTINGS_READERS = {
    "src/factonio/config/config/panel.py": {
        "active_config_reader": {"active_config_reader", "hermes_cli.config", "load_config_readonly"},
        "read_aux_panel": {"active_config_reader"}},  # a missing reader or a failed read: the root file decides
    "src/factonio/config/config/__init__.py": {
        "load_settings": {"active_config_reader"},  # only a failed read falls back; a missing reader raises
        "_read_aux_slot": {"active_config_reader"}},  # read once per batch of slots; either failure falls back
    ROUTING_OWNER: {  # its own import: foundation sits below config, and a failure here leaves notifications on
        "_auto_subscribe_enabled": {"hermes_cli.config", "load_config_readonly"}},
    CONSENT: {  # the shared reader, but its own answer: whatever cannot be read refuses
        "_approvals_off": {"active_config_reader"}, "_session_reader": {"_session_reader"},
        "_yolo_active": {"session_finite", "unattended_turn", "tools.approval", "is_current_session_yolo_enabled"},
        "_unattended_session": {"_session_reader", "session_finite", "finite_turn_required"},
        "_interactive_human": {"_session_reader", "tools.approval_context", "is_local_interactive_session",
                               "is_viewer_turn_with_approver"}},
}
# `guarded_resume` keys its source fingerprints by module name.
MODULE_NAME_KEYS = {"src/factonio/orchestrator/guarded_resume.py": "hermes_cli.kanban_db_connect"}
# By the digest of their exact source: an edit is refused until it is reviewed again.
REVIEWED = {
    "dashboard/plugin_api.py": {"bc536aa7e7a35e42": "loop over two literal modules: imports them early and discards them"},
    "dashboard/bootstrap.py": {
        "0ba99da6ea69da55": "bind_package: drops the entries of a package that failed to load",
        "021de82d96460a11": "resolve_package_name: returns only a name, of a package whose path is this checkout",
        "56f41d5c79f8ac7c": "load_schemas: returns only the module loaded from dashboard/schemas.py"},
    "src/factonio/foundation/lazy_exports.py": {
        "914a5b94cee03da1": "lazy_exports: imports relative to its caller's package; `_is_facade_table` checks every caller"},
    "src/factonio/orchestrator/guarded_resume.py": {
        "b880ef88f8bfc640": "_runs_source: compares the code of each function and returns a bool",
        "8dae7e5da7eecd9d": "_qualified_host: fingerprints each module; returns two functions it imports by name"},
}
# What looks a module up by name; `lazy_exports` is Factonio's own.
LOOKUPS = frozenset({"import_module", "__import__", "lazy_exports"})
TRUSTED = frozenset({"__name__", "__package__", "getattr", "globals", "hasattr", "vars"})
PLAIN_DUNDERS = frozenset({"__file__", "__name__", "__path__", "__version__"})
# The modules the scan follows: Hermes's, any under a root it cannot read, and, wherever they are read from, those `NAMED`
# for holding a lookup or an owner. A direct member of a Hermes package counts as a module, anything deeper as a value.
UNKNOWN, AMBIGUOUS = "?", "!"
NAMED = re.compile(r"\b(?:importlib|builtins|sys(?:\.modules)?|foundation|(?:store_kanban|kanban_subscribe)(?:\.\w+)?)$")
MODULE = re.compile(r"[?!]|importlib|builtins|sys|foundation|store_kanban|kanban_subscribe|hermes_\w+|"
                    r"(?:hermes_cli|agent|tools|gateway)(?:\.\w+)?")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.ClassDef, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _production(root: Path) -> dict[str, str]:
    """``{path: source}`` of the plugin shim, the package and the Dashboard below ``root``."""
    files = [root / "__init__.py", *(root / "src" / "factonio").rglob("*.py"), *(root / "dashboard").rglob("*.py")]
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in files if path.is_file()}


def _text(node: ast.AST) -> str | None:
    """The string ``node`` always evaluates to: a literal, or literals added or joined. An f-string counts as unknown."""
    parts, separator = [], ""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        parts = [node.left, node.right]
    elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "join" and len(node.args) == 1:
        parts, separator = getattr(node.args[0], "elts", []), _text(node.func.value)
    texts = [_text(part) for part in parts]
    return separator.join(texts) if texts and None not in (*texts, separator) else None


def _identifiers(node: ast.AST) -> list[str]:
    if isinstance(node, ast.alias):
        return [node.name, node.asname or ""]
    return [value for field in ("id", "attr", "name", "arg") if isinstance(value := getattr(node, field, None), str)]


def _bound(node: ast.AST) -> str | None:
    """The name ``node`` itself binds: a target, import, parameter, definition, handler or pattern capture."""
    if isinstance(node, ast.alias):
        return (node.asname or node.name).split(".")[0]
    field = {ast.Name: "id", ast.arg: "arg", ast.MatchMapping: "rest"}.get(type(node), "name")
    name = None if isinstance(getattr(node, "ctx", None), ast.Load) else getattr(node, field, None)
    return name if isinstance(name, str) else None


def _identity(dotted: str) -> str | None:
    """What the scan calls the module or member ``dotted``, or None when it does not follow it."""
    if named := NAMED.search(dotted):
        return named[0]
    root, name = dotted.split(".")[0], dotted.split(".")[-1]
    return dotted if root in HERMES_CORE_PACKAGES | {UNKNOWN} and name not in PLAIN_DUNDERS else None


def _is_local_module(name: ast.AST) -> bool:
    """Whether ``name`` is ``f"{root}.<path>"`` with the literal path of a module of this repository."""
    path = "".join(re.findall(r"^f'\{[\w.]+\}((?:\.\w+)+)'$", ast.unparse(name)))
    base = (ROOT if path.startswith(".dashboard.") else ROOT / "src" / "factonio").joinpath(*path[1:].split("."))
    return bool(path) and (base.with_suffix(".py").is_file() or (base / "__init__.py").is_file())


def _is_own_name(name: ast.AST) -> bool:
    """``__package__``, ``__name__``, or a parent of it: ``__name__.rpartition(".")[0]``."""
    return re.fullmatch(r"__package__|__name__(\.(rpartition\('\.'\)|rsplit\('\.', \d\))\[0\])?", ast.unparse(name)) is not None


def _is_facade_table(call: ast.Call) -> bool:
    """Whether a `lazy_exports` call gives its own package and a literal table of relative modules."""
    if len(call.args) != 2 or call.keywords or ast.unparse(call.args[0]) != "globals()":
        return False
    table = call.args[1]
    return isinstance(table, ast.Dict) and None not in map(_text, table.values) \
        and all(key is not None and (_text(key) or "").startswith(".") for key in table.keys)


@cache
class _Modules:
    """The followed modules one file holds, and what it does with them or looks up that the scan cannot read. Built once
    per tree that `_parse` shares: the rules only read it."""

    def __init__(self, tree: ast.AST) -> None:
        self.tree, self.nodes = tree, _walk(tree)
        self.parents = {child: node for node in self.nodes for child in ast.iter_child_nodes(node)}
        self.scopes = {tree: tree}
        for node in self.nodes:
            self.scopes.update({child: self.scope(child, node) for child in ast.iter_child_nodes(node)})
        # A name that one scope may bind for another is followed as one name in the whole file.
        self.shared = {name for node in self.nodes for name in (
            node.names if isinstance(node, (ast.Global, ast.Nonlocal)) else
            [node.target.id] if isinstance(node, ast.NamedExpr) else [])}
        self.bound: dict[tuple[ast.AST, str], list[ast.AST]] = {}
        for node in self.nodes:
            if name := _bound(node):
                self.bound.setdefault((tree if name in self.shared else self.scopes[node], name), []).append(node)
        self.names = {(tree, "__builtins__"): "builtins"}
        while any([self.bind(key, dotted) for node in self.nodes if isinstance(node, (ast.expr, ast.alias))
                   and (dotted := self.dotted(node)) for key in self.receivers(node)]):
            pass

    def scope(self, child: ast.AST, node: ast.AST) -> ast.AST:
        """The scope that evaluates ``child`` of ``node``."""
        scope, value = self.scopes[node], isinstance(child, (ast.expr, ast.keyword))
        if isinstance(node, SCOPES):  # decorators, bases and annotations run outside
            return scope if value and isinstance(node, (*FUNCTIONS, ast.ClassDef)) else node
        first = isinstance(node, ast.comprehension) and child is node.iter and node in getattr(scope, "generators", ())[:1]
        return self.scopes[scope] if first or value and isinstance(node, (ast.arguments, ast.arg)) else scope

    def key(self, node: ast.AST, name: str) -> tuple[ast.AST, str]:
        """``name`` as ``node`` sees it: with the scope that binds it. A class body hides no outer name."""
        scope = self.tree if name in self.shared else self.scopes[node]
        while scope is not self.tree and (isinstance(scope, ast.ClassDef) or (scope, name) not in self.bound):
            scope = self.scopes[scope]
        return scope, name

    def bind(self, key: tuple[ast.AST, str], dotted: str) -> bool:
        """Follow a name, as a module if any of its values is one; whether that is news."""
        known = self.names.get(key)
        if known in (dotted, AMBIGUOUS) or known and not MODULE.fullmatch(dotted):
            return False
        self.names[key] = AMBIGUOUS if known and MODULE.fullmatch(known) else dotted
        return True

    def is_table(self, node: ast.AST) -> bool:
        return isinstance(node, (ast.Attribute, ast.Call)) and self.dotted(node) == "sys.modules"

    def looked_up(self, node: ast.AST | None) -> ast.AST | None:
        """The module name that ``node`` looks up; ``node`` itself when it passes none that can be read."""
        if isinstance(node, ast.Subscript) and self.is_table(node.value):
            return node.slice
        called = "".join(_identifiers(node.func)) if isinstance(node, ast.Call) else ""
        if called in ("import_module", "__import__") or called == "get" and self.is_table(getattr(node.func, "value", node.func)):
            return next(iter([*node.args, *(word.value for word in node.keywords if word.arg == "name")]), node)
        return None

    def dotted(self, node: ast.AST) -> str | None:
        """The dotted name of the followed module, or of what is read from one, that ``node`` evaluates to."""
        if isinstance(node, ast.alias):
            origin = self.parents.get(node)
            source = f"{'.' * origin.level}{origin.module or ''}." if isinstance(origin, ast.ImportFrom) else ""
            return _identity(source + (node.name if source or node.asname else node.name.split(".")[0]))
        if isinstance(node, ast.Name):
            return self.names.get(self.key(node, node.id)) or _identity(f".{node.id}")
        if isinstance(node, ast.NamedExpr):
            return self.dotted(node.value)
        if isinstance(node, ast.Attribute):
            return _identity(f"{self.dotted(node.value)}.{node.attr}")
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr" and len(node.args) > 1:
            return _identity(f"{self.dotted(node.args[0])}.{_text(node.args[1])}")
        name = self.looked_up(node)
        if name is None or _is_own_name(name):
            return "__package__" if name else None
        dotted = _identity(_text(name) or UNKNOWN)  # `__import__` may return the parent package instead
        return AMBIGUOUS if dotted and "__import__" in _identifiers(getattr(node, "func", node)) else dotted

    def receivers(self, node: ast.AST) -> list[tuple[ast.AST, str]]:
        """The plain names given ``node``'s value: assignment targets, or a parameter of a function of this file."""
        parent = self.parents.get(node)
        if isinstance(node, ast.alias) or isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = [node] if isinstance(node, ast.alias) else getattr(parent, "targets", None) or [parent.target]
            names = [_bound(target) for target in targets]
            plain = all(names) and not isinstance(self.scopes[node], ast.ClassDef)  # a class attribute is no plain name
            return [self.key(target, name) for target, name in zip(targets, names, strict=True)] if plain else []
        call, keys = self.parents.get(parent) if isinstance(parent, ast.keyword) else parent, []
        if not isinstance(call, ast.Call) or any(isinstance(given, ast.Starred) for given in call.args):
            return []
        for function in self.bound.get(self.key(call, getattr(call.func, "id", "")), []):
            if not isinstance(function, FUNCTIONS) or function.decorator_list:
                return []
            spec = function.args
            given = [*zip([*spec.posonlyargs, *spec.args], call.args, strict=False),
                     *((arg, parent) for arg in [*spec.args, *spec.kwonlyargs] if arg.arg == getattr(parent, "arg", ""))]
            taken = [self.key(spec, arg.arg) for arg, value in given if value in (node, parent)]
            if not taken:
                return []
            keys += taken
        return keys

    def is_plain_use(self, node: ast.AST, dotted: str) -> bool:
        parent = self.parents.get(node)
        if dotted.startswith(AMBIGUOUS) or isinstance(node, ast.alias) and dotted == "sys.modules":
            return False
        reads = isinstance(parent, ast.Call) and getattr(parent.func, "id", "") in ("getattr", "hasattr", "vars")
        if isinstance(parent, ast.Attribute) or reads and node in parent.args[:1]:
            name = _text(parent.args[min(1, len(parent.args) - 1)]) if reads else parent.attr
            return name is not None and (not name.startswith("__") or name in PLAIN_DUNDERS | LOOKUPS)
        return not MODULE.fullmatch(dotted) or isinstance(parent, (ast.Expr, ast.Compare)) or bool(self.receivers(node))

    def is_lookup(self, node: ast.AST) -> bool:
        """Whether ``node`` mentions a way to look a module up, called or not."""
        named = isinstance(node, (ast.Name, ast.Attribute, ast.alias)) and not LOOKUPS.isdisjoint(_identifiers(node))
        return named or self.is_table(node) or _text(node) in LOOKUPS

    def is_plain_lookup(self, node: ast.AST) -> bool:
        """Whether that mention only imports it, or looks up a module whose name the scan can place."""
        parent = self.parents.get(node)
        if isinstance(node, ast.alias):
            return node.asname is None
        if isinstance(parent, ast.Call) and _identifiers(node) == ["lazy_exports"]:
            return parent.func is node and _is_facade_table(parent)
        if self.is_table(node):
            if isinstance(parent, ast.Compare) or isinstance(parent, ast.Subscript) and isinstance(parent.ctx, ast.Store):
                return True
            parent = self.parents.get(parent) if isinstance(parent, ast.Attribute) else parent
        name = self.looked_up(parent)
        return name is not None and not (isinstance(parent, ast.Call) and node in parent.args) and (
            _is_local_module(name) or _is_own_name(name) or not (_text(name) or ".").startswith("."))

    def hidden(self, node: ast.AST) -> str | None:
        """What ``node`` may hide from the scan."""
        if self.is_lookup(node) and not self.is_plain_lookup(node):
            return "module named at run time"
        if _bound(node) in TRUSTED:
            return "trusted name replaced"
        dotted = None if isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)) else self.dotted(node)
        return "host module out of sight" if dotted and not self.is_plain_use(node, dotted) else None


def _reviewed(source: str, path: str) -> dict[str, ast.stmt]:
    """The statements of ``source`` that `REVIEWED` lists for ``path``, by digest."""
    lines, listed = source.splitlines(), REVIEWED.get(path, {})
    digests = {hashlib.sha256("\n".join(lines[node.lineno - 1:node.end_lineno]).encode()).hexdigest()[:16]: node
               for node in (_walk(_parse(source)) if listed else ()) if isinstance(node, ast.stmt)}
    return {digest: node for digest, node in digests.items() if digest in listed}


def _reach(tree: ast.AST, restricted: re.Pattern[str], path: str = "", reviewed: Iterable[ast.stmt] = ()
           ) -> list[tuple[int, str]]:
    """``(line, what)`` of every way ``tree`` reaches, or could hide reaching, a ``restricted`` host name (prose in
    docstrings is none)."""
    modules, found = _Modules(tree), []
    exempt = {id(node) for statement in reviewed for node in _walk(statement)}
    prose = {id(node.value) for node in _walk(tree) if isinstance(node, ast.Expr)}
    for node in _walk(tree):
        names = [name for name in _identifiers(node) if restricted.search(name)]
        if isinstance(node, ast.ImportFrom) and str(node.module).startswith("hermes") and node.names[0].name == "*":
            names.append("every host name")
        text = None if id(node) in prose else _text(node)
        if text is not None and restricted.search(text) and text != MODULE_NAME_KEYS.get(path):
            names.append(repr(text))
        if id(node) not in exempt and (hidden := modules.hidden(node)) is not None:
            names.append(hidden)
        found += [(getattr(node, "lineno", 0), name) for name in names]
    return found


def _transaction_reach(tree: ast.AST, path: str = "", reviewed: Iterable[ast.stmt] = ()) -> list[str]:
    return [f"{line}: {name}" for line, name in _reach(tree, TRANSACTION, path, reviewed)]


def _transaction_violations(root: Path) -> dict[str, list[str]]:
    return {path: found for path, source in _production(root).items() if path != ADAPTER
            and (found := _transaction_reach(_parse(source), path, _reviewed(source, path).values()))}


def _routing_reach(tree: ast.AST, path: str = "", reviewed: Iterable[ast.stmt] = (),
                   restricted: re.Pattern[str] = ROUTING, home: re.Pattern[str] = ROUTING) -> list[tuple[int, str]]:
    """As `_reach`, with any use of a ``home`` module and each name taken from one: they carry the same facts."""
    modules = [(node.lineno, node.module) for node in _walk(tree) if isinstance(node, ast.ImportFrom) and node.module]
    found = _reach(tree, restricted, path, reviewed) + [found for found in modules if home.search(found[1])]
    scan = _Modules(tree)
    taken = [(getattr(node, "lineno", 0), dotted) for node in scan.nodes if home.search(dotted := scan.dotted(node) or "")]
    return found + [(line, dotted.rpartition(".")[2] if home.search(dotted.rpartition(".")[0]) else dotted)
                    for line, dotted in taken]


def _settings_reach(tree: ast.AST, path: str = "", reviewed: Iterable[ast.stmt] = ()) -> list[tuple[int, str]]:
    return _routing_reach(tree, path, reviewed, SETTINGS_OUTSIDE, SETTINGS)


def _names(restricted: re.Pattern[str], text: str) -> set[str]:
    """The restricted names in what a scan reported, or the report itself when it holds none."""
    return set(restricted.findall(text) or [text])


def _excused(tree: ast.Module, readers: dict[str, set[str]]) -> dict[int, set[str]]:
    """``{line: names}`` that the reviewed functions of a file may spell, and its import of the configuration reader under
    its own name, so that every use still spells it."""
    shared = {"active_config_reader"} & {name for names in readers.values() for name in names}
    spans = [(node, readers[node.name]) for node in tree.body if isinstance(node, FUNCTIONS) and node.name in readers]
    imports = [(name, shared) for node in tree.body if isinstance(node, ast.ImportFrom) and node.level
               for name in node.names if name.asname in (None, name.name)]
    return {line: names for node, names in [*spans, *imports] for line in range(node.lineno, (node.end_lineno or 0) + 1)}


def _reader_violations(root: Path, listed: dict[str, dict[str, set[str]]], restricted: re.Pattern[str],
                       reach: Callable[..., list[tuple[int, str]]]) -> dict[str, list[str]]:
    violations = {}
    for path, source in _production(root).items():
        tree = _parse(source)
        allowed = _excused(tree, listed.get(path, {}))
        if found := [f"{line}: {name}" for line, name in reach(tree, path, _reviewed(source, path).values())
                     if not _names(restricted, name) <= allowed.get(line, set())]:
            violations[path] = found
    return violations


def _routing_violations(root: Path) -> dict[str, list[str]]:
    found = _reader_violations(root, ROUTING_READERS, OUTSIDE, partial(_routing_reach, restricted=OUTSIDE))
    return {path: names for path, names in found.items() if path != ROUTING_OWNER}


def _settings_violations(root: Path) -> dict[str, list[str]]:
    return _reader_violations(root, SETTINGS_READERS, SETTINGS_OUTSIDE, _settings_reach)


HOST, LIB, TABLE = "from hermes_cli import kanban_db as kb\n", "import importlib\n", "import sys\n"
# A lazy import as the callers had it, then the same reach renamed, qualified, disguised or looked up at run time.
OUT_OF_BOUND = (
    "def f(conn):\n    from hermes_cli.kanban_db_connect import write_txn\n    with write_txn(conn):\n        pass",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports({'__name__': name}, {'.kanban_db': 'create_task'})",
    "from importlib import import_module\nhost = import_module(name='hermes_cli.kanban_db')\ngetattr(host, name)",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports(globals(), {name: 'create_task'})",
    "import hermes_cli.kanban_db\nhost = getattr(hermes_cli, 'kanban_db')\ngetattr(host, name)", "__import__(name)",
    "class Held:\n    from hermes_cli import kanban_db as kb\ngetattr(Held.kb, name)",
    "import hermes_cli.kanban_db\nhost = hermes_cli.kanban_db\ngetattr(host, name)",
    "from .foundation.store_kanban import board_txn\nboard_txn.__globals__[name]",
    "from hermes_cli.kanban_db_connect import connect_closing, write_txn as txn",
    "from .foundation import store_kanban\nstore_kanban._host_txn()(conn)", "from sys import modules\nmodules[name]",
    "from .foundation import store_kanban\ngetattr(store_kanban, name)", "import hermes_cli.kanban_db_connect as board",
    "import importlib as il\ngetattr(il, 'import_' + 'module')(name)", "from .foundation.store_kanban import _host_txn",
    "import factonio.foundation.store_kanban as s\ngetattr(s, name)", "from hermes_cli.kanban_db_connect import *",
    "EXPORTS = {'hermes_cli.kanban_db': 'create_task write_txn'}", "from hermes_cli.kanban_db import write_txn as txn",
    "import hermes_cli\nboard = hermes_cli.kanban_db_connect", "from hermes_cli import kanban_db_connect as board",
    "from importlib import import_module as load\nload(name)",
    *(HOST + use for use in (
        "def read(host, name):\n    return getattr(host, name)\nread(kb, name)", "getattr(kb, 'write_' + 'txn')(conn)",
        "def f(host):\n    return lambda: getattr(host, name)\nf(host=kb)", "def f(kb=getattr(kb, name)):\n    pass",
        "def f():\n    global host\n    host = kb\ngetattr(host, name)", "for host in (kb,):\n    getattr(host, name)",
        "class C:\n    def read(host):\n        pass\nread(kb)", "class Held:\n    host = kb\ngetattr(Held.host, name)",
        "import helper as getattr\ngetattr(kb, 'create_task')", "import operator\noperator.attrgetter(name)(kb)",
        "getattr(kb, '_'.join(['write', 'txn']))(conn)", "getattr(kb, f'{\"write\"}_txn')(conn)", "kb.write_txn(conn)",
        "getattr(kb, 'write_' + TAIL)(conn)", "object.__getattribute__(kb, name)", "kb.create_task.__globals__[name]",
        "[kb for kb in getattr(kb, name)]", "getattr(kb, 'write_txn')(conn)", "host = kb\ngetattr(host, name)",
        "read = getattr\nread(kb, name)", "getattr(kb, '__dict__')[name]", "kb.__getattribute__(name)", "use(a := kb)",
        "getattr((a := kb), name)", "kb.__dict__[name](conn)", "vars(kb)[name](conn)")),
    *(LIB + use for use in (
        "host = importlib.import_module('hermes_cli.kanban_db')\ngetattr(host, 'write_' + tail)(conn)",
        "host = importlib.import_module(f'{ROOT}.config')\ngetattr(host, name)", "importlib.import_module(name=target)",
        "getattr(importlib.import_module('hermes_cli.kanban_db'), name)", "load = importlib.import_module\nload(name)",
        "from other import __name__\nimportlib.import_module(__name__)", "importlib.import_module(f'{ROOT}.kanban_db')",
        "getattr(importlib.import_module('x.store_kanban'), name)", "importlib.import_module('.kanban_db', package)",
        "importlib.import_module('hermes_cli.kanban_db_connect')", "importlib.import_module(HOST + SUFFIX)",
        "importlib.import_module(f'{HOST}.kanban_db_connect')", "importlib.import_module(f'{ROOT}.foundation.{leaf}')",
        "getattr(importlib, attribute)(name)", "importlib.import_module(**target)", "importlib.import_module(*target)")),
    *(TABLE + use for use in (
        "host = sys.modules['hermes_cli.kanban_db']\ngetattr(host, name)", "getattr(sys.modules[__package__], name)",
        "import gateway as m\nm = sys\nm.modules[name]", "__package__ = name\nsys.modules[__package__]",
        "sys.modules['hermes_cli.kanban_db_connect']", "list(sys.modules.values())", "sys.modules.get(name)",
        "sys.modules[name]")),
)
# As the Code Check reported them, and a module name formatted likewise: each returns the host's primitive unspelled.
REPORTED = tuple(LIB + lookup + "\nprefix = 'write'\nselected = getattr(module, f'{prefix}_txn')\n" for lookup in (
    "package = 'hermes_cli'\nleaf = 'kanban_db'\nmodule = importlib.import_module(f'{package}.{leaf}')",
    "module_name = 'hermes_cli.kanban_db'\nmodule = importlib.import_module(module_name)")) + (
    HOST + "getattr(kb, f\"{'write_txnX':.9}\")",
    LIB + "getattr(importlib.import_module(f\"{'hermes_cliX':.10}.kanban_db\"), name)")
# Every way to pass a lookup another module's name under the spelling of this module's own.
SHADOWED = tuple(LIB + TABLE + form.format(own=own, read=f"getattr({lookup.format(own)}, name)")
    for own in ("__name__", "__package__") for lookup in ("importlib.import_module({})", "sys.modules[{}]", "sys.modules.get({})")
    for form in ("def f({own}):\n    return {read}", "async def f(*, {own}):\n    return {read}", "lambda {own}: {read}",
                 "def f({own}):\n    return lambda: {read}", "match name:\n    case str() as {own}:\n        {read}"))
IN_BOUND = (
    "def f():\n    from hermes_cli import kanban_db as kb\ndef label(kb, key):\n    return getattr(kb, key)\nlabel(row, key)",
    "from .foundation.store_kanban import board_txn, require_board_txn\nwith board_txn(conn, allow_nested=True):\n    pass",
    "def f():\n    '''Joins the host's ``write_txn``.'''\n    from hermes_cli.kanban_db_connect import connect_closing",
    "import hermes_cli\nversion = hermes_cli.__version__ if hasattr(hermes_cli, '__version__') else None\nuse(version)",
    "from hermes_cli.kanban_db import DEFAULT_BOARD, create_task\nuse(create_task, DEFAULT_BOARD, kb.create_task)",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports(globals(), {'.store': 'read alias=write'})",
    "from factonio.foundation import store_kanban as s\ns.open_kanban_ro(path)\ngetattr(s, 'board_txn')",
    *(HOST + use for use in (
        "def archive(host):\n    host.archive_task(conn)\narchive(kb)\narchive(host=kb)",
        "[getattr(kb, key) for kb in rows]\nlambda kb: getattr(kb, key)", "(host := kb).create_task(conn)",
        "getattr(kb, 'create_task')\ngetattr(other, name)", "hasattr(kb, 'edit_task') and kb.edit_task(conn)")),
    *(LIB + use for use in (
        "host = importlib.import_module('hermes_cli.kanban_db')\nhost.create_task(conn)\ngetattr(host, 'create_task')",
        "store = importlib.import_module(f'{PKG}.foundation.store_kanban')\nwith store.board_txn(conn):\n    pass",
        "importlib.import_module('json').loads(text)\ngetattr(importlib.import_module('json'), name)",
        "importlib.import_module(f'{PKG}.dashboard.bootstrap').PKG_NAME",
        "importlib.import_module(f'{PKG}.foundation.store_kanban')")),
    *(TABLE + use for use in (
        "facade = sys.modules[__package__]\nfacade.run_git()\nuse(facade.policy)\ngetattr(sys.version_info, key)",
        "sys.modules[__package__]\nsys.modules[__name__.rpartition('.')[0]]\nname in sys.modules")),
)

# The wake's own reads as they were, then each routing fact renamed, qualified, disguised or read past the host's API.
ROUTING_OUT_OF_BOUND = (
    "def f(conn, card):\n    from hermes_cli import kanban_db_notify\n    return kanban_db_notify.list_notify_subs(conn, card)",
    "def f():\n    from hermes_cli.profiles import current_profile_name\n    return current_profile_name('default')",
    "from hermes_cli.kanban_db_notify import list_notify_subs as subs", "import hermes_cli.kanban_db_notify as notify",
    "import hermes_cli.profiles as p\np.get_active_profile_name()", "from hermes_cli import profiles as p\ngetattr(p, name)",
    "from gateway.session_context import get_session_env as env", "import gateway.session_context as held",
    "from gateway import session_context", "import gateway\ngetattr(gateway, 'session_' + 'context')",
    "from gateway.session_context import bound_session_key", "from hermes_cli.kanban_db_notify import claim_unseen_events_for_sub",
    "from hermes_cli.kanban_db_notify import *",
    "import importlib\nimportlib.import_module('hermes_cli.kanban_db_notify')", "import sys\nsys.modules[name]",
    "conn.execute('SELECT chat_id FROM kanban_notify_subs')", HOST + "getattr(kb, '_'.join(['list', 'notify_subs']))(conn)",
)
ROUTING_IN_BOUND = (
    "from .foundation.kanban_subscribe import subscription_reads\nsubscriptions, profile = subscription_reads()",
    "from .foundation.store_kanban import auto_subscribe_task, resolve_calling_session_id\nauto_subscribe_task(conn, card)",
    "from hermes_cli.profiles import get_profile_dir, profile_exists\nprofile_exists(name) and get_profile_dir(name)",
    "def f(ctx):\n    \"\"\"Unlike `current_profile_name` or ``kanban_notify_subs``.\"\"\"\n    return ctx.profile_name",
    "from gateway.session_finite import unattended_turn\nunattended_turn()", "SCRUBBED = ('HERMES_SESSION_KEY',)",
    HOST + "kb.create_task(conn, session_id=session)",
    "from ..foundation import kanban_subscribe as owner\nsubscriptions, profile = owner.subscription_reads()",
)
# The owner's raw helpers taken by another module: by name, renamed, through the module, or disguised.
HELPERS_OUT_OF_BOUND = tuple(form.format(helper) for helper in ROUTING_HELPERS for form in (
    "from .foundation.kanban_subscribe import {0}\n{0}()", "from ..foundation.kanban_subscribe import {} as read\nread()",
    "from ..foundation import kanban_subscribe as owner\nowner.{}()",
    "from ..foundation import kanban_subscribe as owner\ngetattr(owner, '{}')()")) + (
    "from ..foundation import kanban_subscribe as owner\ngetattr(owner, name)()",
    "from ..foundation.kanban_subscribe import subscription_reads\nsubscription_reads.__globals__[name]()")
# What a consent reader may do with the session context, and other names of that module it may not take.
CONSENT_IN_BOUND = (
    "from gateway.session_context import get_session_env\nget_session_env(key)",
    "from gateway.session_context import get_session_env as env\nenv(key)",
    "import gateway.session_context as ctx\nctx.get_session_env(key)",
)
CONSENT_OUT_OF_BOUND = (
    "from gateway.session_context import bound_session_key", "from gateway.session_context import bound_session_key as key\nkey()",
    "import gateway.session_context as ctx\nctx.bound_session_key()", "from gateway.session_context import *",
    "from gateway import session_context as ctx\nctx.bound_session_key()",
    "import gateway.session_context\ngateway.session_context.bound_session_key()",
    "import gateway.session_context as ctx\nheld = ctx\ngetattr(held, 'bound_session_key')()",
    "import gateway.session_context as ctx\ngetattr(ctx, name)()",
    "import importlib\nimportlib.import_module('gateway.session_context').bound_session_key()",
    "from hermes_cli.profiles import current_profile_name\ncurrent_profile_name('')",
    "from ..foundation.kanban_subscribe import _session_env\n_session_env()",
)
# The settings reads as their callers had them, then each fact renamed, qualified, disguised or read by another call.
SETTINGS_OUT_OF_BOUND = (
    "def f():\n    from hermes_cli.config import load_config_readonly\n    return load_config_readonly()",
    "from hermes_cli.config import load_config_readonly as read", "import hermes_cli.config as host\nhost.load_config()",
    "from hermes_cli import config as host\ngetattr(host, name)()", "from hermes_cli import config\nconfig.cfg_get(row, 'a')",
    "import hermes_cli.config\nhermes_cli.config.read_raw_config()", "from hermes_cli.config import save_config",
    "import importlib\nimportlib.import_module('hermes_cli.config').load_config()", "from hermes_cli.config import *",
    "import hermes_cli\ngetattr(hermes_cli, 'con' + 'fig').load_config()", "from hermes_cli.config_store import ConfigStore",
    "import sys\nsys.modules['hermes_cli.config']", "from gateway.config import load_gateway_config",
    "from gateway.session_finite import unattended_turn", "from tools import approval as asked\nasked.approve_session(key)",
    "from tools.approval_context import is_local_interactive_session", "import tools.approval as asked",
    "from ..config.config import active_config_reader as read\nread()()", "from ..config import config\nconfig.active_config_reader()",
    "from .agent_tools import _session_reader", "from . import agent_tools\ngetattr(agent_tools, '_session_reader')()",
)
SETTINGS_IN_BOUND = (
    "from ..config.config import load_settings, resolve_verify_panel\nload_settings(use_root=True)",
    "from .agent_tools_policy import approval_message\napproval_message(decision)", "config = args.config\nconfig.load()",
    "def f():\n    \"\"\"Unlike ``load_config_readonly`` or `active_config_reader`.\"\"\"",
    "from hermes_cli.profiles import profile_exists\nprofile_exists(name)", HOST + "kb.create_task(conn)",
)


def _flagged(violations: Callable[[Path], dict[str, list[str]]], path: str, source: str) -> list[str]:
    """The files that ``violations`` flags in a tree holding only ``source`` at ``path``."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")
        return list(violations(Path(tmp)))


class TestTransactionOwner(unittest.TestCase):
    def flagged(self, path: str, source: str) -> list[str]:
        return _flagged(_transaction_violations, path, source)

    def test_transaction_primitive_is_reached_only_by_the_kanban_adapter(self) -> None:
        self.assertEqual(_transaction_violations(ROOT), {})
        self.assertLessEqual({"__init__.py", ADAPTER, "src/factonio/__init__.py", "src/factonio/arena/arena/__init__.py",
                              *MODULE_NAME_KEYS, *REVIEWED}, set(_production(ROOT)))

    def test_transaction_adapter_hands_out_only_the_open_transaction(self) -> None:
        body = _parse(_production(ROOT)[ADAPTER]).body
        self.assertEqual([getattr(node, "name", ast.unparse(node)) for node in body if _transaction_reach(node)],
                         ["_host_txn", "require_board_txn", "board_txn"])

    def test_transaction_scan_flags_every_out_of_bound_spelling(self) -> None:
        for source in OUT_OF_BOUND:
            with self.subTest(source=source):
                self.assertEqual(self.flagged("src/factonio/orchestrator/start.py", source), ["src/factonio/orchestrator/start.py"])

    def test_transaction_scan_covers_the_shim_nested_packages_and_the_dashboard(self) -> None:
        for path in ("__init__.py", "src/factonio/__init__.py", "src/factonio/arena/arena/__init__.py",
                     "src/factonio/new/deep/store_kanban.py", *REVIEWED):
            with self.subTest(path=path):
                self.assertEqual(self.flagged(path, OUT_OF_BOUND[0]), [path])

    def test_transaction_scan_passes_the_adapter_other_host_names_and_prose(self) -> None:
        for source in IN_BOUND:
            with self.subTest(source=source):
                self.assertEqual(self.flagged("src/factonio/orchestrator/start.py", source), [])

    def test_transaction_scan_flags_the_reported_lookups_in_every_file(self) -> None:
        for path in ("src/factonio/orchestrator/start.py", *REVIEWED):
            for source in (*REPORTED, *SHADOWED):
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.flagged(path, source), [path])

    def test_transaction_scan_exempts_only_the_exact_reviewed_statements(self) -> None:
        moved = "src/factonio/orchestrator/start.py"
        for path, reasons in REVIEWED.items():
            source = _production(ROOT)[path]
            sites, lines = _reviewed(source, path), source.splitlines()
            self.assertEqual(set(sites), set(reasons), path)
            changes = [("another lookup", path, source + REPORTED[1]), ("another file", moved, source)]
            for digest, site in sites.items():
                end = site.end_lineno or 0
                edited = [*lines[:end - 1], lines[end - 1] + "  # edited", *lines[end:]]
                changes.append((reasons[digest], path, "\n".join(edited)))
            for change, target, text in changes:
                with self.subTest(path=path, change=change):
                    self.assertEqual(self.flagged(target, text), [target])


class TestRoutingOwner(unittest.TestCase):
    CALLER = "src/factonio/orchestrator/design_decision.py"

    def flagged(self, path: str, source: str) -> list[str]:
        return _flagged(_routing_violations, path, source)

    def test_routing_facts_are_read_only_by_their_owner_and_the_reviewed_readers(self) -> None:
        self.assertEqual(_routing_violations(ROOT), {})

    def test_routing_owner_reaches_each_host_fact_in_one_place(self) -> None:
        body = _parse(_production(ROOT)[ROUTING_OWNER]).body
        self.assertEqual({getattr(node, "name", ast.unparse(node)) for node in body if _routing_reach(node)},
                         set(ROUTING_HELPERS))

    def test_routing_scan_flags_every_out_of_bound_read_in_every_layer(self) -> None:
        for path in (self.CALLER, "__init__.py", "dashboard/new/reads.py", ADAPTER, *ROUTING_READERS):
            for source in ROUTING_OUT_OF_BOUND:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.flagged(path, source), [path])

    def test_routing_scan_passes_the_owner_other_host_names_and_prose(self) -> None:
        for source in ROUTING_IN_BOUND:
            with self.subTest(source=source):
                self.assertEqual(self.flagged(self.CALLER, source), [])

    def test_routing_reader_is_excused_only_in_its_function_and_for_its_names(self) -> None:
        for path, readers in ROUTING_READERS.items():
            source = _production(ROOT)[path]
            for name, allowed in readers.items():
                with self.subTest(path=path, reader=name):
                    function = next(node for node in _parse(source).body if getattr(node, "name", "") == name)
                    spelled = {found for _, text in _routing_reach(function) for found in ROUTING.findall(text)}
                    self.assertEqual(spelled, allowed, "a stale or missing exception")
                    self.assertEqual(self.flagged(self.CALLER, source), [self.CALLER], "another file")
                    self.assertEqual(self.flagged(path, source.replace(f"def {name}(", "def renamed(")), [path])
                    extra = f"def {name}():\n    from hermes_cli.kanban_db_notify import list_notify_subs"
                    self.assertEqual(self.flagged(path, extra), [path], "another fact")

    def test_routing_consent_reader_takes_only_get_session_env_from_the_session_context(self) -> None:
        path, approved = CONSENT, CONSENT_IN_BOUND[0]
        for reader in ROUTING_READERS[path]:
            for body, found in [*((body, []) for body in CONSENT_IN_BOUND),
                                *((prefix + body, [path]) for body in CONSENT_OUT_OF_BOUND for prefix in ("", approved + "\n"))]:
                with self.subTest(reader=reader, body=body):
                    # A star import is legal only in a module, but the scan parses it anywhere.
                    self.assertEqual(self.flagged(path, f"def {reader}():\n" + textwrap.indent(body, "    ")), found)

    def test_routing_helpers_are_reached_only_by_their_owner(self) -> None:
        for path in (self.CALLER, "src/factonio/x.py", *ROUTING_READERS):
            for source in HELPERS_OUT_OF_BOUND:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.flagged(path, source), [path])
        self.assertEqual(self.flagged(ROUTING_OWNER, _production(ROOT)[ROUTING_OWNER]), [])


class TestRoutingWakeReads(unittest.TestCase):
    """The order in which the wake reads a driver's facts, on a real board (`design_decision._driver_key`)."""

    @contextlib.contextmanager
    def driver(self) -> Iterator[tuple[str, list[str]]]:
        """A Card its TUI session drives; yields its id and the reads as they happen."""
        from hermes_cli import kanban_db, kanban_db_notify, profiles
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.orchestrator import design_decision

        events: list[str] = []
        list_subs, open_board = kanban_db_notify.list_notify_subs, design_decision.open_kanban_ro

        def opened(*args: Any, **kwargs: Any) -> Any:
            events.append("open")
            self.conn = open_board(*args, **kwargs)
            return self.conn

        def listed(conn: Any, card: str) -> Any:
            self.assertIs(conn, self.conn)
            events.append("subscriptions")
            return list_subs(conn, card)

        def profile(default: str) -> str:
            with self.assertRaises(sqlite3.ProgrammingError, msg="the board is closed by now"):
                self.conn.execute("SELECT 1")
            events.append(f"profile or {default}")
            return default

        with pins.isolated_hermes_home(stores=True):
            with connect_closing() as conn:
                card = str(kanban_db.create_task(conn, title="[define] Pin", session_id="driver"))
                kanban_db_notify.add_notify_sub(conn, task_id=card, platform="tui", chat_id="driver",
                                                notifier_profile="default")
            with mock.patch.object(design_decision, "open_kanban_ro", opened), \
                    mock.patch.object(kanban_db_notify, "list_notify_subs", listed), \
                    mock.patch.object(profiles, "current_profile_name", profile):
                yield card, events

    def test_routing_wake_reads_subscriptions_then_closes_then_the_profile(self) -> None:
        from factonio.orchestrator import design_decision

        with self.driver() as (card, events):
            self.assertEqual(design_decision._driver_key(card), "driver")
            self.assertEqual(events, ["open", "subscriptions", "profile or default"])
            events.clear()
            self.assertIsNone(design_decision._driver_key("t_missing"))
            self.assertEqual(events, ["open", "subscriptions"], "no Card, no profile read")

    def test_routing_wake_on_an_unsupported_host_opens_no_board(self) -> None:
        import hermes_cli

        from factonio.orchestrator import design_decision

        for module in ("hermes_cli.kanban_db_notify", "hermes_cli.profiles"):
            with self.subTest(module), self.driver() as (card, events), mock.patch.dict(sys.modules, {module: None}), \
                    mock.patch.object(hermes_cli, module.rpartition(".")[2]):
                delattr(hermes_cli, module.rpartition(".")[2])
                with self.assertRaises(ImportError):
                    design_decision._driver_key(card)
                self.assertEqual(events, [])


class TestSettingsOwner(unittest.TestCase):
    CALLER = "src/factonio/orchestrator/design_decision.py"

    def flagged(self, path: str, source: str) -> list[str]:
        return _flagged(_settings_violations, path, source)

    def test_settings_are_read_only_by_the_reviewed_readers(self) -> None:
        self.assertEqual(_settings_violations(ROOT), {})

    def test_settings_scan_flags_every_out_of_bound_read_in_every_layer(self) -> None:
        for path in (self.CALLER, "__init__.py", "dashboard/new/reads.py", "src/factonio/config/config/workers.py",
                     *SETTINGS_READERS):
            for source in SETTINGS_OUT_OF_BOUND:
                with self.subTest(path=path, source=source):
                    self.assertEqual(self.flagged(path, source), [path])

    def test_settings_scan_passes_other_host_names_and_prose(self) -> None:
        for source in SETTINGS_IN_BOUND:
            with self.subTest(source=source):
                self.assertEqual(self.flagged(self.CALLER, source), [])

    def test_settings_reader_is_excused_only_in_its_function_and_for_its_names(self) -> None:
        for path, readers in SETTINGS_READERS.items():
            source = _production(ROOT)[path]
            self.assertEqual(self.flagged(path, source), [], path)
            self.assertEqual(self.flagged(self.CALLER, source), [self.CALLER], "another file")
            for name, allowed in readers.items():
                with self.subTest(path=path, reader=name):
                    function = next(node for node in _parse(source).body if getattr(node, "name", "") == name)
                    spelled = {found for _, text in _settings_reach(function) for found in _names(SETTINGS_OUTSIDE, text)}
                    self.assertEqual(spelled, allowed, "a stale or missing exception")
                    if allowed != {name}:  # what `_session_reader` reads is for the routing rule
                        self.assertEqual(self.flagged(path, source.replace(f"def {name}(", "def renamed(")), [path])
                    for extra in ("from hermes_cli.config import save_config", "from tools.approval import approve_session"):
                        self.assertEqual(self.flagged(path, f"def {name}():\n    {extra}"), [path], "another fact")


class TestSettingsReads(unittest.TestCase):
    """Why the readers keep separate answers: one fault, or one fact, means something else to each."""

    def test_settings_one_failed_read_is_answered_by_each_reader(self) -> None:
        from factonio.config.config import load_settings
        from factonio.entrypoints.agent_tools import _approvals_off
        from factonio.foundation.kanban_subscribe import _auto_subscribe_enabled

        def rigor() -> str:
            try:
                return str(load_settings()["default_rigor"])
            except ImportError:
                return "no reader"

        suite = pins.TestSettings()
        active = {**json.loads(pins._settings_yaml(default_rigor="active")), "approvals": {"mode": "manual"},
                  "kanban": {"auto_subscribe_on_create": False}}
        with suite.homes(json.dumps(active), pins._settings_yaml(default_rigor="root")):
            for name, fault, expected in (
                    ("readable", contextlib.nullcontext(), ("active", False, False)),
                    ("unreadable", mock.patch(suite.READER, side_effect=OSError("unreadable")), ("root", True, True)),
                    ("empty", mock.patch(suite.READER, return_value=None), ("root", True, True)),
                    ("no reader", mock.patch.dict(sys.modules, {"hermes_cli.config": None}), ("no reader", True, True)),
                    ("readable again", contextlib.nullcontext(), ("active", False, False))):
                with self.subTest(name), fault:
                    self.assertEqual((rigor(), _auto_subscribe_enabled(), _approvals_off()), expected,
                                     "(settings, notifications on, approvals off)")

    def test_settings_a_session_that_can_be_notified_is_no_human_to_ask(self) -> None:
        from factonio.entrypoints import agent_tools
        from factonio.foundation.kanban_subscribe import resolve_calling_session_id

        quiet = dict.fromkeys(("HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION", "HERMES_EXEC_ASK"), "")
        with pins.isolated_hermes_home(), mock.patch.dict("os.environ", {**quiet, "HERMES_SESSION_KEY": "driver"}):
            self.assertEqual((resolve_calling_session_id(), agent_tools._interactive_human()), ("driver", False))
            with mock.patch.dict("os.environ", {"HERMES_INTERACTIVE": "1"}):
                self.assertIs(agent_tools._interactive_human(), True)
                with mock.patch("gateway.session_context.get_session_env", side_effect=RuntimeError("host")):
                    self.assertEqual((resolve_calling_session_id(), agent_tools._interactive_human()), (None, False))
                    with self.assertRaises(RuntimeError):
                        agent_tools._unattended_session()


RERUN, ANSWER = "src/factonio/orchestrator/specialist_rerun.py", "src/factonio/orchestrator/worker_answer.py"
COUNTED = (ADAPTER, RERUN, ANSWER, *SETTINGS_READERS)


def _host_imports(source: str) -> Counter[str]:
    """How often ``source`` imports each Hermes name, as the reviewed findings spell it; a literal lookup counts too."""
    tree, found = _parse(source), Counter[str]()
    modules = _Modules(tree)
    for node in _walk(tree):
        names = [_text(looked) if (looked := modules.looked_up(node)) else None]
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [f"{node.module}.{alias.name}" for alias in node.names]
        found.update(name for name in names if name and name.split(".")[0] in HERMES_CORE_PACKAGES)
    return found


def _reviewed_imports(path: str) -> Counter[str]:
    findings = json.loads((ROOT / "tools" / "sdk_advisory_baseline.json").read_text(encoding="utf-8"))["sdk_findings"]
    rows = [(*key.partition(":")[0].split(" "), count) for key, count in findings.items() if key.startswith(f"{path} ")]
    return Counter({name: count for _, name, count in rows})


class TestHostImports(unittest.TestCase):
    def test_host_import_counts_are_the_reviewed_ones(self) -> None:
        for path in COUNTED:
            with self.subTest(path=path):
                self.assertEqual(_host_imports(_production(ROOT)[path]), _reviewed_imports(path))
        self.assertEqual(_reviewed_imports(ADAPTER)["hermes_cli.kanban_db"], 2, "the reviewed list is read")

    def test_host_import_scan_counts_every_spelling_and_repetition(self) -> None:
        module, member = "hermes_cli.kanban_db", "hermes_cli.kanban_db.add_comment"
        for line, name in (("from hermes_cli import kanban_db", module), ("from hermes_cli import kanban_db as board", module),
                           ("import hermes_cli.kanban_db as board", module), ("import hermes_cli.kanban_db", module),
                           ("from hermes_cli.kanban_db import add_comment as post", member),
                           ("import importlib; importlib.import_module('hermes_cli.kanban_db')", module),
                           ("__import__('hermes_cli.' + 'kanban_db')", module)):
            for path in COUNTED:
                with self.subTest(line=line, path=path):
                    source = _production(ROOT)[path]
                    extra = f"\n\ndef late():\n    def nested():\n        {line}\n        {line}\n"
                    self.assertEqual(_host_imports(source + extra) - _host_imports(source), Counter({name: 2}))
        self.assertEqual(_host_imports("from ..foundation.store_kanban import open_board\nimport sqlite3\n"), Counter())


# How Hermes words its two findings about a package that registers natively. They name no import.
NATIVE_ENTRY = ("Export a module-level hermes_sdk.Plugin as 'plugin' instead of register(ctx)",
                "__init__.py export plugin = hermes_sdk.Plugin() instead of legacy register(ctx)")


_unchanged_imports = cache(_host_imports)  # each control changes one or two files of the whole package


def _inspected() -> dict[str, str]:
    """Inspect the working tree, including new modules and excluding unstaged deletions."""
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "*.py"],
                            cwd=ROOT, capture_output=True, text=True, check=True)
    paths = [PurePosixPath(name) for name in listed.stdout.split("\0") if name and (ROOT / name).is_file()]
    return {str(path): (ROOT / path).read_text(encoding="utf-8") for path in paths
            if not any(part == "tests" or part.startswith(".") for part in path.parts[:-1])}


def _findings(sources: dict[str, str]) -> Counter[str]:
    """What the validator reports for ``sources``, without line numbers, read from the source alone."""
    found = Counter({f"{path} {name}{sdk.ONLY}": count for path, source in sources.items()
                     for name, count in _unchanged_imports(source).items()})
    entry = {_bound(node) for node in _parse(sources["__init__.py"]).body for node in _walk(node)}
    found.update(NATIVE_ENTRY if "register" in entry and "plugin" not in entry else ())
    return found


def _reconcile(found: Counter[str], reviewed: Counter[str]) -> None:
    """Fail unless both hold the same findings equally often, by the comparison the advisory report uses."""
    result = sdk.advisory.compare(found, reviewed)
    if result.new or result.gone:
        raise AssertionError(f"not reviewed: {list(result.new)}; reviewed but gone: {list(result.gone)}")


def _misplaced(inventory: str, reviewed: Counter[str]) -> set[str]:
    """The groups of the inventory whose count is not that of their files, and the files not listed exactly once."""
    counts, listed, wrong = Counter[str](), Counter[str](), set()
    for finding, count in reviewed.items():
        path = finding.split(" ")[0]
        counts[path if path.endswith(".py") else "__init__.py"] += count
    for group, files, count in re.findall(r"^\| \*\*(.+?):\*\* (.+?) \| (\d+) \|$", inventory, re.MULTILINE):
        paths = re.findall(r"`([^`]+)`", files)
        listed.update(paths)
        if sum(counts[path] for path in paths) != int(count):
            wrong.add(group)
    return wrong | {path for path in counts.keys() | listed.keys() if (path in counts, listed[path]) != (True, 1)}


class TestAccounting(unittest.TestCase):
    REVIEWED = Counter(sdk.REVIEWED["sdk_findings"])
    IMPORT = "    from hermes_cli import kanban_db\n"
    HOME, OTHER = "src/factonio/orchestrator/guards.py", "src/factonio/orchestrator/start.py"

    def setUp(self) -> None:
        self.sources = _inspected()
        self.assertEqual(self.sources[self.HOME].count(self.IMPORT), 1)

    def refused(self, sources: dict[str, str]) -> tuple[str, int]:
        """Why `_reconcile` refuses these sources, and how far their total is from the reviewed one."""
        found = _findings(sources)
        with self.assertRaises(AssertionError) as caught:
            _reconcile(found, self.REVIEWED)
        return str(caught.exception), found.total() - self.REVIEWED.total()

    def finding(self, path: str) -> str:
        return f"{path} hermes_cli.kanban_db{sdk.ONLY}"

    def test_accounting_the_package_agrees_with_the_reviewed_findings(self) -> None:
        _reconcile(_findings(self.sources), self.REVIEWED)

    def test_accounting_refuses_a_reviewed_finding_the_package_no_longer_has(self) -> None:
        source = self.sources[self.HOME].replace(self.IMPORT, "")
        self.assertEqual(self.refused({**self.sources, self.HOME: source}),
                         (f"not reviewed: []; reviewed but gone: {[self.finding(self.HOME)]}", -1))

    def test_accounting_refuses_one_more_occurrence_of_a_reviewed_finding(self) -> None:
        source = self.sources[self.HOME].replace(self.IMPORT, self.IMPORT * 2)
        self.assertEqual(self.refused({**self.sources, self.HOME: source}),
                         (f"not reviewed: {[self.finding(self.HOME)]}; reviewed but gone: []", 1))

    def test_accounting_refuses_a_finding_moved_to_another_file_at_an_equal_total(self) -> None:
        moved = {self.HOME: self.sources[self.HOME].replace(self.IMPORT, ""),
                 self.OTHER: f"{self.sources[self.OTHER]}\n\ndef late():\n{self.IMPORT}"}
        self.assertEqual(self.refused({**self.sources, **moved}),
                         (f"not reviewed: {[self.finding(self.OTHER)]}; reviewed but gone: {[self.finding(self.HOME)]}", 0))

    def test_accounting_counts_the_native_entry_point(self) -> None:
        source = "from hermes_sdk import Plugin\nplugin = Plugin()\n"
        self.assertEqual(self.refused({**self.sources, "__init__.py": source}),
                         (f"not reviewed: []; reviewed but gone: {sorted(NATIVE_ENTRY)}", -2))

    def test_accounting_inventory_places_every_reviewed_finding_once(self) -> None:
        text = (ROOT / "docs" / "hermes-dependencies.md").read_text(encoding="utf-8")
        self.assertEqual(_misplaced(text, self.REVIEWED), set())
        self.assertEqual(_misplaced(text, self.REVIEWED + Counter([self.finding(self.OTHER)])), {self.OTHER})
        self.assertEqual(_misplaced(text, self.REVIEWED - Counter([self.finding(self.HOME)])), {"Board access", self.HOME})
        self.assertEqual(_misplaced(text.replace(f"`{self.HOME}`", f"`{self.OTHER}`"), self.REVIEWED),
                         {"Board access", self.HOME, self.OTHER})


class TestTransactionMissingOnTheHost(unittest.TestCase):
    """A Hermes without the primitive is refused ahead of each caller's side effects (`require_board_txn`)."""

    @contextlib.contextmanager
    def unsupported(self) -> Iterator[mock.Mock]:
        """Such a host; yields its board opener, which would be the first write."""
        from hermes_cli import kanban_db_connect

        opener = kanban_db_connect.connect_closing
        with pins._no_write_primitive(), \
                mock.patch.object(kanban_db_connect, "connect_closing", wraps=opener) as opened:
            yield opened

    def refusal(self, act: Any) -> str:
        try:
            return str(act())
        except ImportError as exc:
            return str(exc)

    def test_transaction_missing_refuses_before_any_document_or_board_open(self) -> None:
        # A deferred judge and a plan revision each open the board once, to check their request, before that point.
        for name, opens in {"arena": 0, "deferred judge": 1, "define start": 0, "direct start": 0,
                            "plan revision": 1}.items():
            with self.subTest(admission=name), pins.ADMISSIONS[name][0]() as admission:
                files = pins._run_tree()
                with self.unsupported() as opened, \
                        mock.patch("factonio.orchestrator.plan_revision.start_card_plan") as planned:
                    self.assertIn("write_txn", self.refusal(admission.error))
                planned.assert_not_called()
                self.assertEqual((opened.call_count, pins._run_tree()), (opens, files))

    def test_transaction_missing_refuses_an_intervention_before_its_board_is_looked_up(self) -> None:
        suite = pins.TestAdmissionIntervention()
        with suite.worker(), self.unsupported() as opened:
            self.assertIn("write_txn", self.refusal(suite.ask))
            with mock.patch.dict("os.environ", {"HERMES_KANBAN_DB": str(pins._db().with_name("gone.db"))}):
                self.assertIn("write_txn", self.refusal(suite.ask))
            opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
