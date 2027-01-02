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
        names = set(shell.QUALIFIED_HOSTS[0])
        if importlib.util.find_spec("hermes_cli.kanban_triage"):
            names.update((shell._PROMOTE, shell._HOLD))
        self.running = {name: hashlib.sha256(Path(str(importlib.import_module(name).__file__)).read_bytes()).hexdigest()
                        for name in names}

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
                host = shell._qualified_host()
                self.assertEqual((host.connect, host.unblock), (connect_closing, unblock_task))
                self.assertEqual(host.loop_park, shell._PROMOTE in self.running)
        with mock.patch.object(shell, "QUALIFIED_HOSTS", (other_first, other_last)):  # each digest listed, never together
            self._refused()

    def test_a_replaced_function_in_any_source_is_refused(self):
        functions = {FIRST: "unblock_task", "hermes_cli.kanban_db_connect": "write_txn", LAST: "kanban_path_is_fenced"}
        if shell._PROMOTE in self.running:
            functions.update({shell._PROMOTE: "specify_triage_task", shell._HOLD: "release_loop_park"})
        with mock.patch.object(shell, "QUALIFIED_HOSTS", (self.running,)):
            for name, function in functions.items():
                with self.subTest(name), mock.patch.object(importlib.import_module(name), function, mock.Mock()):
                    self._refused()
            shell._qualified_host()


if __name__ == "__main__":
    unittest.main()
