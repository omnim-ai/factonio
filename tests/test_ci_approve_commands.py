"""CI may approve the commands of a checkout only in a home that it just made."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class TestCiApproval(unittest.TestCase):
    def home(self) -> Path:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name) / "home"
        (home / "plugins").mkdir(parents=True)
        (home / "config.yaml").write_text("plugins:\n  enabled: [factonio]\n")
        return home

    def approve(self, home: Path | None, **more: str) -> tuple[int, dict[str, object]]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
        env.update({"HERMES_HOME": str(home), "HERMES_KANBAN_DB": f"{home}/kanban.db"} if home else {}, **more)
        done = subprocess.run([sys.executable, "tools/ci_approve_commands.py", "."], cwd=REPO, env=env, capture_output=True, text=True)
        self.assertTrue(done.stdout, done.stderr)
        return done.returncode, json.loads(done.stdout)

    def test_a_new_home_approves_exactly_this_checkouts_commands(self) -> None:
        home = self.home()
        code, out = self.approve(home)
        self.assertEqual((code, out["approved"]), (0, True), out)
        self.assertEqual(out["approved_digest"], out["digest"])
        code, again = self.approve(home)
        self.assertEqual((code, again["ok"]), (1, False), "it is not new any more")

    def test_any_other_home_is_refused_and_stays_as_it_was(self) -> None:
        used = self.home()
        (used / "plugin-data").mkdir()
        profile = self.home() / "profiles" / "builder"
        profile.mkdir(parents=True)
        for name, home in (("no home", None), ("in use", used), ("a profile of another home", profile), ("outside", REPO)):
            with self.subTest(name):
                before = sorted(p.name for p in home.iterdir()) if home else []
                code, out = self.approve(home)
                self.assertEqual((code, out["ok"]), (1, False), out)
                self.assertIn("Only the owner approves commands there.", str(out["error"]))
                self.assertEqual(sorted(p.name for p in home.iterdir()) if home else [], before)

    def test_a_worker_is_refused_in_a_new_home_too(self) -> None:
        home = self.home()
        done = subprocess.run([sys.executable, "tools/ci_approve_commands.py", "."], cwd=REPO, capture_output=True, text=True, env={
            **os.environ, "HERMES_HOME": str(home), "HERMES_KANBAN_DB": f"{home}/kanban.db", "HERMES_KANBAN_TASK": "t_1"})
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((home / "plugin-data").exists())


if __name__ == "__main__":
    unittest.main()
