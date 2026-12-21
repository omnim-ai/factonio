"""A live pre-tool hook still sees its Trail during another manager's cold load."""

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home


class TestHandoffRediscovery(unittest.TestCase):
    def test_registered_handoff_during_same_home_reload(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing
        from hermes_cli.plugins import PluginManager

        with isolated_hermes_home(stores=True) as home, ExitStack() as stack:
            (home / "plugins").mkdir(exist_ok=True)
            (home / "plugins" / "factonio").symlink_to(PLUGIN_ROOT, target_is_directory=True)
            (home / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG, encoding="utf-8")
            with connect_closing() as conn:
                card = kb.create_task(conn, title="[define] Ask", assignee="factonio", skills=["factonio:define"])
                claim = kb.claim_task(conn, card)
                self.assertIsNotNone(claim)
            live, other = PluginManager(), PluginManager()
            stack.callback(live.unload)
            stack.callback(other.unload)
            live.discover_and_load(force=True)
            self.assertEqual(live.failed_loads(), [])
            windows = {suffix: (threading.Event(), threading.Event()) for suffix in (".src.factonio", ".src.factonio.trail")}
            execute = SourceFileLoader.exec_module

            def pause(loader, module):
                # The old package is gone; then its replacement exists but has no exports yet.
                for suffix, (entered, resume) in windows.items():
                    if module.__name__.startswith("hermes_plugins.factonio") and module.__name__.endswith(suffix):
                        entered.set()
                        if not resume.wait(15):
                            raise TimeoutError("reload was not released")
                return execute(loader, module)

            def check():
                return live.invoke_hook("pre_tool_call", tool_name="kanban_block",
                                        args={"reason": "r", "kind": "needs_input"})

            binding = {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(claim.current_run_id)}
            with mock.patch.dict(os.environ, binding), mock.patch.object(SourceFileLoader, "exec_module", pause), \
                    ThreadPoolExecutor(1) as pool:
                reload_job = pool.submit(other.discover_and_load, force=True)
                replies = []
                try:
                    for suffix, (entered, resume) in windows.items():
                        self.assertTrue(entered.wait(15), f"did not reach import of {suffix}")
                        replies.append(check())
                        resume.set()
                finally:
                    for _, resume in windows.values():
                        resume.set()
                    reload_job.result(timeout=20)
                replies.append(check())
            self.assertEqual([[r["action"] for r in reply] for reply in replies], [["block"], ["block"], []])
            for i, reply in enumerate(replies[:2], 1):
                self.assertTrue(reply[0]["message"].startswith(f"BLOCKED: kanban_block needs_input handoff ({i} of 2): "))


if __name__ == "__main__":
    unittest.main()
