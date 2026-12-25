"""Which module may reach each native Hermes responsibility, over every production file (#770).

``-k transaction``: Hermes's Kanban write transaction is reached only by `store_kanban.board_txn`. The scan is static
and names what it cannot resolve, so an access spelled dynamically is refused rather than missed. What the callers do
through that adapter is pinned in `tests/test_native_isolation.py`."""

from __future__ import annotations

import ast
import contextlib
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests import test_native_isolation as pins
from tests.test_architecture_invariants import ROOT, _hermes_imports, _parse, _root_name, _walk

ADAPTER = "src/factonio/foundation/store_kanban.py"
CONNECT_MODULE = "hermes_cli.kanban_db_connect"
# Only the adapter spells these: the host's primitive and the one function that imports it. The connection module may
# be named elsewhere only to import another of its names from it, never as an object that also carries the primitive.
TRANSACTION = re.compile(r"\b(?:write_txn|_host_txn|kanban_db_connect)\b")
# `guarded_resume` keys its source fingerprints by module name.
MODULE_NAME_KEYS = {"src/factonio/orchestrator/guarded_resume.py": CONNECT_MODULE}
# These import a module whose name is a variable: a table of names this scan reads as text.
VARIABLE_IMPORTS = frozenset({"dashboard/plugin_api.py", "src/factonio/foundation/lazy_exports.py",
                              "src/factonio/orchestrator/guarded_resume.py"})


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


def _dynamic(node: ast.AST, hosts: dict[str, str], variable_import: bool) -> str | None:
    """How ``node`` reaches a name this scan cannot read, on a Hermes module or through an import."""
    if isinstance(node, ast.Attribute):
        return "host namespace" if node.attr == "__dict__" and _root_name(node) in hosts else None
    if not isinstance(node, ast.Call) or not node.args:
        return None
    called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    if called in ("getattr", "vars") and _root_name(node.args[0]) in hosts \
            and (called == "vars" or _text(node.args[1]) is None):
        return "host attribute named at run time"
    if called in ("import_module", "__import__") and _text(node.args[0]) is None \
            and not isinstance(node.args[0], ast.JoinedStr) and not variable_import:
        return "module named at run time"
    return None


def _transaction_reach(tree: ast.AST, path: str = "") -> list[str]:
    """Every way ``tree`` reaches, or could hide reaching, Hermes's write transaction (prose in docstrings is none)."""
    hosts, found = _hermes_imports(tree)[0], []
    prose = {id(node.value) for node in _walk(tree) if isinstance(node, ast.Expr)}
    for node in _walk(tree):
        names = [name for name in _identifiers(node) if TRANSACTION.search(name)]
        if isinstance(node, ast.ImportFrom) and str(node.module).startswith("hermes") and node.names[0].name == "*":
            names.append("every host name")
        text = None if id(node) in prose else _text(node)
        if text is not None and TRANSACTION.search(text) and text != MODULE_NAME_KEYS.get(path):
            names.append(repr(text))
        if (hidden := _dynamic(node, hosts, path in VARIABLE_IMPORTS)) is not None:
            names.append(hidden)
        found += [f"{getattr(node, 'lineno', 0)}: {name}" for name in names]
    return found


def _transaction_violations(root: Path) -> dict[str, list[str]]:
    return {path: found for path, source in _production(root).items()
            if path != ADAPTER and (found := _transaction_reach(_parse(source), path))}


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
)
IN_BOUND = (
    "from .foundation.store_kanban import board_txn, require_board_txn\nwith board_txn(conn, allow_nested=True):\n    pass",
    "def f():\n    '''Joins the host's ``write_txn``.'''\n    from hermes_cli.kanban_db_connect import connect_closing",
    "from hermes_cli import kanban_db as kb\ngetattr(kb, 'create_task')\ngetattr(other, name)",
    "import importlib\nimportlib.import_module(f'{PKG}.foundation.store_kanban')",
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
                              *MODULE_NAME_KEYS, *VARIABLE_IMPORTS}, set(_production(ROOT)))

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
                     "src/factonio/new/deep/store_kanban.py", *VARIABLE_IMPORTS):
            with self.subTest(path=path), self.tree(path, OUT_OF_BOUND[0]) as root:
                self.assertEqual(list(_transaction_violations(root)), [path])

    def test_transaction_scan_passes_the_adapter_other_host_names_and_prose(self) -> None:
        for source in IN_BOUND:
            with self.subTest(source=source), self.tree("src/factonio/orchestrator/start.py", source) as root:
                self.assertEqual(_transaction_violations(root), {})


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
