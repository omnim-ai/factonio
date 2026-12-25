"""No Git command a test process starts may leave automatic maintenance running behind it."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from factonio.foundation.git_cli import minimal_subprocess_env
from tests._env import isolated_hermes_home
from tests._repo_fixtures import _git_env


def _traced(trace: Path) -> tuple[set[str], list[list[str]]]:
    """The Git commands Trace2 recorded in ``trace``, and the argv of every child process one of them started."""
    events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    return ({event["name"] for event in events if event["event"] == "cmd_name"},
            [event["argv"] for event in events if event["event"] == "child_start"])


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestGitMaintenanceIsolation(unittest.TestCase):
    def _commit_push_and_fetch(self, root: Path, *, reduced_env: bool) -> tuple[set[str], list[list[str]]]:
        trace = root / "trace.jsonl"
        traced = {"GIT_TRACE2_EVENT": str(trace)}
        env = minimal_subprocess_env(traced) if reduced_env else {**os.environ, **traced}

        def git(cwd: Path, *args: str) -> None:
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, env=env,
                           check=True, capture_output=True, timeout=60)

        fresh, bare, clone = root / "fresh", root / "bare.git", root / "clone"
        git(root, "init", "-q", "-b", "main", str(fresh))
        git(root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(fresh, "commit", "-q", "--allow-empty", "-m", "one")
        git(fresh, "push", "-q", str(bare), "main")
        git(root, "clone", "-q", str(bare), str(clone))
        git(clone, "commit", "-q", "--allow-empty", "-m", "two")
        git(clone, "push", "-q", "origin", "main")
        git(fresh, "fetch", "-q", str(bare), "main")
        return _traced(trace)

    def test_commit_push_and_fetch_start_no_maintenance(self):
        for home in (contextlib.nullcontext, isolated_hermes_home):
            for reduced_env in (False, True):
                with self.subTest(home=home.__name__, reduced_env=reduced_env), home(), _git_env(), \
                        tempfile.TemporaryDirectory() as tmp:
                    commands, children = self._commit_push_and_fetch(Path(tmp), reduced_env=reduced_env)
                    self.assertLessEqual({"commit", "push", "receive-pack", "fetch"}, commands)
                    self.assertEqual([argv for argv in children if {"maintenance", "gc"} & set(argv)], [])


if __name__ == "__main__":
    unittest.main()
