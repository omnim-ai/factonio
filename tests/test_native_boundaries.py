"""Which module may reach each native Hermes responsibility, over every production file (#770).

``-k transaction``: Hermes's Kanban write transaction is reached only by `store_kanban.board_txn`. What the callers do
through that adapter is pinned in `tests/test_native_isolation.py`. The scan reads one file at a time, runs nothing, and
refuses what it cannot read:

- Spelling the primitive, also in a string or in literals joined together.
- Looking a module up by name (`import_module`, ``__import__``, ``sys.modules``), unless the name is literal, this
  module's own, or an unknown root followed by the literal path of a Factonio module.
- Any use of a Hermes module, or of one under an unknown root, except reading a literal attribute, comparing it, or
  handing it to a plain name or to a function of the same file. The scan then follows that name too.

`REVIEWED` lists the exact statements exempt from the last two rules, and why.

Not covered: code run from text or a file path (``exec``, ``importlib.util``, ``runpy``), other finders
(``pkgutil.resolve_name``), namespaces and frames (``globals()``, ``inspect``, ``gc``), and a Hermes module that is
outside `HERMES_CORE_PACKAGES`, is imported in a class body, or arrives from another file, from a call's result or as an
attribute of another Hermes module and is then passed on."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterable, Iterator
from unittest import mock

from tests import test_native_isolation as pins
from tests.test_architecture_invariants import HERMES_CORE_PACKAGES, ROOT, _parse, _walk

ADAPTER = "src/factonio/foundation/store_kanban.py"
CONNECT_MODULE = "hermes_cli.kanban_db_connect"
# Only the adapter spells these: the host's primitive and the one function that imports it. The connection module may
# be named elsewhere only to import another of its names from it, never as an object that also carries the primitive.
TRANSACTION = re.compile(r"\b(?:write_txn|_host_txn|kanban_db_connect)\b")
# `guarded_resume` keys its source fingerprints by module name.
MODULE_NAME_KEYS = {"src/factonio/orchestrator/guarded_resume.py": CONNECT_MODULE}
# Statements that look a module up by a name this scan cannot read, by the digest of their exact source: an edit is
# refused until it is reviewed again. The rest of each file has no exemption.
REVIEWED = {
    "dashboard/plugin_api.py": {
        "bc536aa7e7a35e42": "loop over two literal modules: imports them early and discards them"},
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
OWN_NAMES = frozenset({"__name__", "__package__"})
PLAIN_DUNDERS = frozenset({"__file__", "__name__", "__path__", "__version__"})
# The modules the scan follows: Hermes's, those that hold a lookup, and any under a root it cannot read. Of what is
# imported from Hermes, a package's direct member counts as a module and anything deeper as a function or value.
UNKNOWN = "?"
FOLLOWED = HERMES_CORE_PACKAGES | {"importlib", "sys", "builtins", UNKNOWN}
MODULE = re.compile(r"\?|importlib|sys|builtins|hermes_yaml|hermes_constants|(?:hermes_cli|agent|tools|gateway)(?:\.\w+)?")


def _production(root: Path) -> dict[str, str]:
    """``{path: source}`` of the plugin shim, the package and the Dashboard below ``root``."""
    files = [root / "__init__.py", *(root / "src" / "factonio").rglob("*.py"), *(root / "dashboard").rglob("*.py")]
    return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in files if path.is_file()}


def _joined(parts: list[str | None], separator: str | None = "") -> str | None:
    known = [part for part in parts if part is not None]
    return separator.join(known) if separator is not None and len(known) == len(parts) else None


def _text(node: ast.AST) -> str | None:
    """The string ``node`` always evaluates to: a literal, or literals added, interpolated or joined."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.FormattedValue):
        return _text(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _joined([_text(node.left), _text(node.right)])
    if isinstance(node, ast.JoinedStr):
        return _joined([_text(value) for value in node.values])
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join" \
            and len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple)):
        return _joined([_text(item) for item in node.args[0].elts], _text(node.func.value))
    return None


def _identifiers(node: ast.AST) -> list[str]:
    if isinstance(node, ast.alias):
        return [node.name, node.asname or ""]
    return [value for field in ("id", "attr", "name", "arg") if isinstance(value := getattr(node, field, None), str)]


def _is_local_module(name: ast.AST) -> bool:
    """Whether ``name`` is ``f"{root}.<path>"`` with the literal path of a module of this repository."""
    if not isinstance(name, ast.JoinedStr) or len(name.values) != 2 or not isinstance(name.values[0], ast.FormattedValue):
        return False
    path = _text(name.values[1]) or ""
    if not re.fullmatch(r"(?:\.\w+)+", path):
        return False
    base = (ROOT if path.startswith(".dashboard.") else ROOT / "src" / "factonio").joinpath(*path[1:].split("."))
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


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


class _Modules:
    """The followed modules one file holds, and what it does with them or looks up that the scan cannot read."""

    def __init__(self, tree: ast.AST) -> None:
        self.nodes = _walk(tree)
        self.parents = {child: node for node in self.nodes for child in ast.iter_child_nodes(node)}
        self.functions = [node for node in self.nodes if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.names = {"__builtins__": "builtins"}
        for node in self.nodes:
            if isinstance(node, ast.alias):
                self.bind_import(node, self.parents.get(node))
        while any([self.bind(name, dotted) for node in self.nodes if isinstance(node, ast.expr)
                   and (dotted := self.dotted(node)) for name in self.receivers(node)]):
            pass

    def bind(self, name: str, dotted: str) -> bool:
        """Follow ``name``, as a module if any of its values is one; whether that is news."""
        known = self.names.get(name)
        if dotted.split(".")[0] not in FOLLOWED or known and (MODULE.fullmatch(known) or not MODULE.fullmatch(dotted)):
            return False
        self.names[name] = dotted
        return True

    def bind_import(self, alias: ast.alias, statement: ast.AST | None) -> None:
        if isinstance(statement, ast.Import):
            top = alias.name.split(".")[0]
            self.bind(alias.asname or top, alias.name if alias.asname else top)
        elif alias.name == "store_kanban":  # the adapter holds `_host_txn`
            self.bind(alias.asname or alias.name, UNKNOWN)
        elif isinstance(statement, ast.ImportFrom) and not statement.level:
            self.bind(alias.asname or alias.name, f"{statement.module}.{alias.name}")

    def is_table(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "modules" and self.dotted(node.value) == "sys"

    def looked_up(self, node: ast.AST | None) -> ast.AST | None:
        """The module name that ``node`` looks up; ``node`` itself when it passes none that can be read."""
        if isinstance(node, ast.Subscript):
            return node.slice if self.is_table(node.value) else None
        if not isinstance(node, ast.Call):
            return None
        called = _identifiers(node.func)
        if called[-1:] in (["import_module"], ["__import__"]) \
                or called == ["get"] and self.is_table(getattr(node.func, "value", node)):
            return next(iter([*node.args, *(word.value for word in node.keywords if word.arg == "name")]), node)
        return None

    def dotted(self, node: ast.AST) -> str | None:
        """The dotted name of the followed module, or of what is read from one, that ``node`` evaluates to."""
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            owner = self.dotted(node.value)
            return f"{owner}.{node.attr}" if owner else None
        name = self.looked_up(node)
        if name is None or _is_own_name(name):
            return None
        dotted = _text(name) or UNKNOWN
        return dotted if dotted.split(".")[0] in FOLLOWED else None

    def receivers(self, node: ast.AST) -> list[str]:
        """The plain names given ``node``'s value: assignment targets, or a parameter of a function of this file."""
        parent = self.parents.get(node)
        if parent and isinstance(self.parents.get(parent), ast.ClassDef):  # a class attribute is no plain name
            return []
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            names = [target.id for target in targets if isinstance(target, ast.Name)]
            return names if len(names) == len(targets) else []
        call = self.parents.get(parent) if isinstance(parent, ast.keyword) else parent
        if not isinstance(call, ast.Call) or any(isinstance(given, ast.Starred) for given in call.args):
            return []
        specs = [function.args for function in self.functions if function.name == getattr(call.func, "id", "")]
        if isinstance(parent, ast.keyword):
            return [arg.arg for spec in specs for arg in [*spec.args, *spec.kwonlyargs] if arg.arg == parent.arg]
        return [arg.arg for spec in specs for arg, given in zip([*spec.posonlyargs, *spec.args], call.args, strict=False)
                if given is node]

    def is_plain_use(self, node: ast.AST, dotted: str) -> bool:
        parent = self.parents.get(node)
        if isinstance(parent, ast.Attribute):
            return not parent.attr.startswith("__") or parent.attr in PLAIN_DUNDERS | LOOKUPS
        if isinstance(parent, ast.Call) and node in parent.args[:1] and _identifiers(parent.func) in (["getattr"], ["vars"]):
            name = _text(parent.args[1]) if len(parent.args) > 1 else None
            return name is not None and name not in LOOKUPS | {"modules"} \
                and (not name.startswith("__") or name in PLAIN_DUNDERS)
        return not MODULE.fullmatch(dotted) or isinstance(parent, (ast.Expr, ast.Compare)) or bool(self.receivers(node))

    def is_lookup(self, node: ast.AST) -> bool:
        """Whether ``node`` mentions a way to look a module up, called or not."""
        if isinstance(node, (ast.Name, ast.Attribute, ast.alias)) and not LOOKUPS.isdisjoint(_identifiers(node)):
            return True
        return self.is_table(node) or _text(node) in LOOKUPS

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
        if name is None or isinstance(parent, ast.Call) and node in parent.args:
            return False
        return _is_local_module(name) or _is_own_name(name) or not (_text(name) or ".").startswith(".")

    def hidden(self, node: ast.AST) -> str | None:
        """What ``node`` may hide from the scan."""
        if self.is_lookup(node) and not self.is_plain_lookup(node):
            return "module named at run time"
        if isinstance(node, ast.alias) and node.name == "modules" and self.names.get(node.asname or node.name) == "sys.modules":
            return "module table renamed"
        if not isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
            dotted = self.dotted(node)
            return "host module out of sight" if dotted and not self.is_plain_use(node, dotted) else None
        return "own module name replaced" if isinstance(node, ast.Name) and node.id in OWN_NAMES else None


def _reviewed(source: str, path: str) -> dict[str, ast.stmt]:
    """The statements of ``source`` that `REVIEWED` lists for ``path``, by digest."""
    lines, listed = source.splitlines(), REVIEWED.get(path, {})
    statements = [node for node in _walk(_parse(source)) if isinstance(node, ast.stmt)] if listed else []
    digests = {hashlib.sha256("\n".join(lines[node.lineno - 1:node.end_lineno]).encode()).hexdigest()[:16]: node
               for node in statements}
    return {digest: node for digest, node in digests.items() if digest in listed}


def _transaction_reach(tree: ast.AST, path: str = "", reviewed: Iterable[ast.stmt] = ()) -> list[str]:
    """Every way ``tree`` reaches, or could hide reaching, Hermes's write transaction (prose in docstrings is none)."""
    modules, found = _Modules(tree), []
    exempt = {id(node) for statement in reviewed for node in _walk(statement)}
    prose = {id(node.value) for node in _walk(tree) if isinstance(node, ast.Expr)}
    for node in _walk(tree):
        names = [name for name in _identifiers(node) if TRANSACTION.search(name)]
        if isinstance(node, ast.ImportFrom) and str(node.module).startswith("hermes") and node.names[0].name == "*":
            names.append("every host name")
        text = None if id(node) in prose else _text(node)
        if text is not None and TRANSACTION.search(text) and text != MODULE_NAME_KEYS.get(path):
            names.append(repr(text))
        if id(node) not in exempt and (hidden := modules.hidden(node)) is not None:
            names.append(hidden)
        found += [f"{getattr(node, 'lineno', 0)}: {name}" for name in names]
    return found


def _transaction_violations(root: Path) -> dict[str, list[str]]:
    return {path: found for path, source in _production(root).items()
            if path != ADAPTER
            and (found := _transaction_reach(_parse(source), path, _reviewed(source, path).values()))}


# A lazy import as the callers had it, then the same reach renamed, qualified or disguised.
OUT_OF_BOUND = (
    "def f(conn):\n    from hermes_cli.kanban_db_connect import write_txn\n    with write_txn(conn):\n        pass",
    "from hermes_cli.kanban_db_connect import connect_closing, write_txn as txn",
    "from hermes_cli.kanban_db import write_txn as txn",
    "from hermes_cli.kanban_db_connect import *",
    "import hermes_cli.kanban_db_connect as board",
    "from hermes_cli import kanban_db_connect as board",
    "import hermes_cli\nboard = hermes_cli.kanban_db_connect",
    "from hermes_cli import kanban_db as kb\nkb.write_txn(conn)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, 'write_txn')(conn)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, 'write_' + 'txn')(conn)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, '_'.join(['write', 'txn']))(conn)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, f'{\"write\"}_txn')(conn)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, 'write_' + TAIL)(conn)",
    "from hermes_cli import kanban_db as kb\nvars(kb)[name](conn)",
    "from hermes_cli import kanban_db as kb\nkb.__dict__[name](conn)",
    "import importlib\nimportlib.import_module('hermes_cli.kanban_db_connect')",
    "import importlib\nimportlib.import_module(f'{HOST}.kanban_db_connect')",
    "import importlib\nimportlib.import_module(HOST + SUFFIX)",
    "import sys\nsys.modules['hermes_cli.kanban_db_connect']",
    "EXPORTS = {'hermes_cli.kanban_db': 'create_task write_txn'}",
    "from .foundation.store_kanban import _host_txn",
    "from .foundation import store_kanban\nstore_kanban._host_txn()(conn)",
    # The module comes from a lookup, or is renamed, and the attribute is then named at run time.
    "import importlib\nhost = importlib.import_module('hermes_cli.kanban_db')\ngetattr(host, 'write_' + tail)(conn)",
    "from importlib import import_module\nhost = import_module(name='hermes_cli.kanban_db')\ngetattr(host, name)",
    "import importlib\ngetattr(importlib.import_module('hermes_cli.kanban_db'), name)",
    "import sys\nhost = sys.modules['hermes_cli.kanban_db']\ngetattr(host, name)",
    "import importlib\nhost = importlib.import_module(f'{ROOT}.config')\ngetattr(host, name)",
    "from hermes_cli import kanban_db as kb\nhost = kb\ngetattr(host, name)",
    "import hermes_cli.kanban_db\nhost = hermes_cli.kanban_db\ngetattr(host, name)",
    "from hermes_cli import kanban_db as kb\ndef read(host, name):\n    return getattr(host, name)\nread(kb, name)",
    "from .foundation import store_kanban\ngetattr(store_kanban, name)",
    # The read itself is renamed or goes around `getattr`.
    "from hermes_cli import kanban_db as kb\nread = getattr\nread(kb, name)",
    "from hermes_cli import kanban_db as kb\nimport operator\noperator.attrgetter(name)(kb)",
    "from hermes_cli import kanban_db as kb\nkb.__getattribute__(name)",
    "from hermes_cli import kanban_db as kb\nobject.__getattribute__(kb, name)",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, '__dict__')[name]",
    "from hermes_cli import kanban_db as kb\nkb.create_task.__globals__[name]",
    "from hermes_cli import kanban_db as kb\nclass Held:\n    host = kb\ngetattr(Held.host, name)",
    "from hermes_cli import kanban_db as kb\nfor host in (kb,):\n    getattr(host, name)",
    # The lookup is renamed, given its name some other way, or not called here at all.
    "from importlib import import_module as load\nload(name)",
    "import importlib\nload = importlib.import_module\nload(name)",
    "import importlib as il\ngetattr(il, 'import_' + 'module')(name)",
    "import importlib\ngetattr(importlib, attribute)(name)",
    "import importlib\nimportlib.import_module(name=target)",
    "import importlib\nimportlib.import_module(*target)",
    "import importlib\nimportlib.import_module(**target)",
    "import importlib\nimportlib.import_module('.kanban_db', package)",
    "import importlib\nimportlib.import_module(f'{ROOT}.kanban_db')",
    "import importlib\nimportlib.import_module(f'{ROOT}.foundation.{leaf}')",
    "__import__(name)",
    "import sys\nsys.modules[name]",
    "import sys\nsys.modules.get(name)",
    "import sys\nlist(sys.modules.values())",
    "from sys import modules\nmodules[name]",
    "import sys\n__package__ = name\nsys.modules[__package__]",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports({'__name__': name}, {'.kanban_db': 'create_task'})",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports(globals(), {name: 'create_task'})",
)
# As the Code Check reported them: both return the host's primitive, and neither spells it or its module.
REPORTED = (
    "import importlib\npackage = 'hermes_cli'\nleaf = 'kanban_db'\nmodule = importlib.import_module(f'{package}.{leaf}')\n"
    "prefix = 'write'\nselected = getattr(module, f'{prefix}_txn')\n",
    "import importlib\nmodule_name = 'hermes_cli.kanban_db'\nmodule = importlib.import_module(module_name)\n"
    "prefix = 'write'\nselected = getattr(module, f'{prefix}_txn')\n",
)
IN_BOUND = (
    "from .foundation.store_kanban import board_txn, require_board_txn\nwith board_txn(conn, allow_nested=True):\n    pass",
    "def f():\n    '''Joins the host's ``write_txn``.'''\n    from hermes_cli.kanban_db_connect import connect_closing",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, 'create_task')\ngetattr(other, name)",
    "import importlib\nimportlib.import_module(f'{PKG}.foundation.store_kanban')",
    "import importlib\nstore = importlib.import_module(f'{PKG}.foundation.store_kanban')\nwith store.board_txn(conn):\n    pass",
    "import importlib\nimportlib.import_module(f'{PKG}.dashboard.bootstrap').PKG_NAME",
    "import importlib\nhost = importlib.import_module('hermes_cli.kanban_db')\nhost.create_task(conn)\ngetattr(host, 'create_task')",
    "import importlib\nimportlib.import_module('json').loads(text)\ngetattr(importlib.import_module('json'), name)",
    "from hermes_cli import kanban_db as kb\ndef archive(host):\n    host.archive_task(conn)\narchive(kb)\narchive(host=kb)",
    "from hermes_cli.kanban_db import DEFAULT_BOARD, create_task\nuse(create_task, DEFAULT_BOARD, kb.create_task)",
    "import sys\nsys.modules[__package__]\nsys.modules[__name__.rpartition('.')[0]]\nname in sys.modules",
    "from .foundation.lazy_exports import lazy_exports\nlazy_exports(globals(), {'.store': 'read alias=write'})",
)


class TestTransactionOwner(unittest.TestCase):
    @contextlib.contextmanager
    def tree(self, path: str, source: str) -> Iterator[Path]:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
            yield Path(tmp)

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
            with self.subTest(source=source), self.tree("src/factonio/orchestrator/start.py", source) as root:
                self.assertEqual(list(_transaction_violations(root)), ["src/factonio/orchestrator/start.py"])

    def test_transaction_scan_covers_the_shim_nested_packages_and_the_dashboard(self) -> None:
        for path in ("__init__.py", "src/factonio/__init__.py", "src/factonio/arena/arena/__init__.py",
                     "src/factonio/new/deep/store_kanban.py", *REVIEWED):
            with self.subTest(path=path), self.tree(path, OUT_OF_BOUND[0]) as root:
                self.assertEqual(list(_transaction_violations(root)), [path])

    def test_transaction_scan_passes_the_adapter_other_host_names_and_prose(self) -> None:
        for source in IN_BOUND:
            with self.subTest(source=source), self.tree("src/factonio/orchestrator/start.py", source) as root:
                self.assertEqual(_transaction_violations(root), {})

    def test_transaction_scan_flags_the_reported_lookups_in_every_file(self) -> None:
        for path in ("src/factonio/orchestrator/start.py", *REVIEWED):
            for source in REPORTED:
                with self.subTest(path=path, source=source), self.tree(path, source) as root:
                    self.assertEqual(list(_transaction_violations(root)), [path])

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
                with self.subTest(path=path, change=change), self.tree(target, text) as root:
                    self.assertEqual(list(_transaction_violations(root)), [target])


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
