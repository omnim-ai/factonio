"""Which Hermes the guarded release accepts: every source from one reviewed host, running the code on disk."""

from __future__ import annotations

import hashlib
import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.orchestrator import guarded_resume as shell

FIRST, LAST = "hermes_cli.kanban_db", "agent.delegation_context"


class TestQualifiedHost(unittest.TestCase):
    def setUp(self) -> None:
        self.running = {name: hashlib.sha256(Path(str(importlib.import_module(name).__file__)).read_bytes()).hexdigest()
                        for name in shell.QUALIFIED_HOSTS[0]}

    def _refused(self) -> None:
        with self.assertRaises(shell._Refused) as caught:
            shell._qualified_host()
        self.assertEqual(str(caught.exception), "host_unsupported")

    def test_sources_known_only_from_different_hosts_are_refused(self):
        from hermes_cli.kanban_db import unblock_task
        from hermes_cli.kanban_db_connect import connect_closing

        other_first, other_last = ({**self.running, name: "0" * 64} for name in (FIRST, LAST))
        for hosts in ((other_first, self.running), (self.running, other_last)):
            with mock.patch.object(shell, "QUALIFIED_HOSTS", hosts):
                self.assertEqual(shell._qualified_host(), (connect_closing, unblock_task))
        with mock.patch.object(shell, "QUALIFIED_HOSTS", (other_first, other_last)):  # each digest listed, never together
            self._refused()

    def test_a_replaced_function_in_any_source_is_refused(self):
        functions = {FIRST: "unblock_task", "hermes_cli.kanban_db_connect": "write_txn", LAST: "kanban_path_is_fenced"}
        with mock.patch.object(shell, "QUALIFIED_HOSTS", (self.running,)):
            for name, function in functions.items():
                with self.subTest(name), mock.patch.object(importlib.import_module(name), function, mock.Mock()):
                    self._refused()
            shell._qualified_host()


if __name__ == "__main__":
    unittest.main()
