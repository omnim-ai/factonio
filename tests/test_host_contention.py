"""Timing-sensitive Mechanical Verification hooks under host contention (regression of PRs #513 / #514).

- the ``tests-python`` hook's glob-matcher complexity check (`tests.test_starter_helpers`) must not fail when the host
  stalls inside its timed block although the matcher did no extra work;
- an ``exclusive`` hook (the journey probe) of one hook run must never overlap a hook of another, concurrent hook run
  on the same host (`factonio.harness.run_harness_hooks`).
"""

from __future__ import annotations

import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


class _StalledClock(types.SimpleNamespace):
    """A ``time`` module stand-in whose monotonic clocks jump one second per reading: a host stalled by contention
    while the code under test did no extra work."""

    def __init__(self) -> None:
        super().__init__()
        self._now = time.monotonic()

    def _tick(self) -> float:
        self._now += 1.0
        return self._now

    def monotonic(self) -> float:
        return self._tick()

    def perf_counter(self) -> float:
        return self._tick()

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


SOLO_HOOK = """import pathlib, sys, time
logs = pathlib.Path(sys.argv[1])
(logs / "solo.start").write_text(repr(time.time()))
deadline = time.time() + 60
while not (logs / "release").exists() and time.time() < deadline:
    time.sleep(0.02)
(logs / "solo.end").write_text(repr(time.time()))
"""

OTHER_HOOK = """import pathlib, sys, time
logs = pathlib.Path(sys.argv[1])
(logs / "other.start").write_text(repr(time.time()))
(logs / "other.end").write_text(repr(time.time()))
"""


def _wait_for(path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    return path.exists()


class TestTimingHooksUnderHostContention(unittest.TestCase):
    def test_glob_matcher_complexity_check_survives_a_stalled_host(self) -> None:
        """The `tests-python` hook failure of PR #514 (d_27964dc37fe7): the matcher check must judge work, not time."""
        from tests import test_starter_helpers as starter

        case = starter.TestStructureCheck("test_globs_overrides_and_config_validation")
        result = unittest.TestResult()
        with mock.patch.object(starter, "time", _StalledClock(), create=True):
            case.run(result)
        problems = [text for _, text in result.failures + result.errors]
        self.assertEqual(problems, [], "a host stall alone failed the glob-matcher complexity check:\n"
                         + "\n".join(problems))

    def test_an_exclusive_hook_never_overlaps_a_hook_of_another_run_on_the_host(self) -> None:
        """The `journeys-cold-sidebar` misses of PRs #513/#514: two hook runs on one host overlapped the probe."""
        from factonio.harness import bootstrap_verify_harness, run_harness_hooks
        from tests._harness_fixtures import _commit_all, _make_repo, approval_stub

        with isolated_hermes_home() as home, approval_stub():
            logs = home / "logs"
            logs.mkdir()
            solo, other = home / "solo.py", home / "other.py"
            solo.write_text(SOLO_HOOK, encoding="utf-8")
            other.write_text(OTHER_HOOK, encoding="utf-8")
            repos = {}
            for name, script, exclusive in (("a", solo, True), ("b", other, False)):
                repo = _make_repo(home, name)
                written = bootstrap_verify_harness(str(repo), hooks=[
                    {"name": "arch", "kind": "architecture", "command": "true"}])
                self.assertTrue(written["written"], written)
                _commit_all(repo, "harness")
                path = repo / ".factonio" / "harness.json"
                manifest = json.loads(path.read_text(encoding="utf-8"))
                manifest["hooks"] = [{"name": f"timed-{name}", "kind": "custom", "exclusive": exclusive,
                                      "command": [sys.executable, str(script), str(logs)]}]
                path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
                repos[name] = repo

            results: dict[str, Any] = {}

            def run(name: str) -> None:
                results[name] = run_harness_hooks(repos[name])

            first = threading.Thread(target=run, args=("a",), daemon=True)
            first.start()
            self.assertTrue(_wait_for(logs / "solo.start", 30), "the exclusive hook never started")
            second = threading.Thread(target=run, args=("b",), daemon=True)
            second.start()
            _wait_for(logs / "other.start", 3)  # on an unserialized host the other hook starts at once
            (logs / "release").write_text("go", encoding="utf-8")
            first.join(90)
            second.join(90)
            self.assertFalse(first.is_alive() or second.is_alive(), "a hook run never finished")
            self.assertTrue(results["a"]["ok"] and results["b"]["ok"], results)
            solo_end = float((logs / "solo.end").read_text())
            other_start = float((logs / "other.start").read_text())
            self.assertGreaterEqual(other_start, solo_end,
                                    "a hook of a concurrent run started while the exclusive hook was measuring")


if __name__ == "__main__":
    unittest.main()
