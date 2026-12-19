"""A blocked real hook must outlive the caller's wait, not consume it."""

from __future__ import annotations

import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, wait

from tests._env import isolated_hermes_home, profile_free_temp_root
from tests._harness_fixtures import _commit_all, _git, _make_repo, _rendezvous_hook, _write
from tests._mechanical_verify import _register_repo
from tests._repo_fixtures import _get_task, _task_count, _tools, _trail_rows


class TestSpawnVerifyWait(unittest.TestCase):
    def test_slow_hook_returns_running_then_pinned_pair(self):
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home(root=profile_free_temp_root(), stores=True) as home:
            repo = _make_repo(home)
            ws = "slow-verify"
            hook = _rendezvous_hook(home, "entered", "release")
            harness = bootstrap_verify_harness(str(repo), hooks=[
                {"name": "slow", "kind": "property_test", "command": hook},
            ])
            self.assertTrue(harness["written"], harness)
            base = _commit_all(repo, "required hook")
            _git(repo, "update-ref", "refs/remotes/origin/main", base)
            _git(repo, "checkout", "-qb", "feature")
            _write(repo, "svc/core.py", "ANSWER = 42\n")
            head = _commit_all(repo, "feature")
            _git(repo, "checkout", "-q", "main")
            _register_repo(repo, specs=(ws,))
            tools = _tools()
            request = {"repo": "acme/svc", "workstream": ws, "branch": "feature", "head_sha": head,
                       "unit": "slow", "rigor": "standard", "has_ui": True}
            with ThreadPoolExecutor(max_workers=1) as caller:
                call = caller.submit(tools["factonio_spawn_verify"]["handler"], request)
                try:
                    deadline = time.monotonic() + 15
                    while not (home / "entered").exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue((home / "entered").exists(), call.result() if call.done() else "hook never started")
                    # Shorten the caller's wait, never the hook's own timeout.
                    done, _ = wait([call], timeout=4)
                    self.assertEqual(_task_count(), 0)
                    if done:
                        first = json.loads(call.result())
                        self.assertEqual(first.get("state"), "running", first)
                        self.assertTrue(first["run_id"])
                        status = tools["factonio_status"]["handler"]
                        query = {"verify_run_id": first["run_id"]}
                        self.assertEqual(json.loads(status(query))["state"], "running")
                finally:
                    (home / "release").touch()
                if not done:
                    late = json.loads(call.result(timeout=15))
                    self.assertTrue(late["ok"], late)
                    self.assertEqual((late["mechanical_verify_status"], _task_count()), ("pass", 2))
                    self.fail("factonio_spawn_verify returned nothing until the required hook was released")

            deadline = time.monotonic() + 15
            result = json.loads(status(query))
            while result["state"] == "running" and time.monotonic() < deadline:
                time.sleep(0.02)
                result = json.loads(status(query))
            self.assertEqual((result["state"], result["run_id"], result["ok"]), ("pass", first["run_id"], True), result)
            receipt, = _trail_rows("mechanical_verify", ws)
            self.assertEqual((receipt["result"], receipt["evidence"]["head_sha"]), ("pass", head))
            self.assertEqual(result["mechanical_verify_decision_id"], receipt["id"])
            spawn, = _trail_rows("spawn_verify", ws)
            self.assertEqual(spawn["evidence"]["mechanical_verify_decision_id"], receipt["id"])
            self.assertEqual(_task_count(), 2)
            for lane in ("code", "behavior"):
                key = f"verify_{lane}_task_id"
                self.assertEqual(result[key], spawn["evidence"][key])
                card = _get_task(result[key])
                self.assertIn(f"[verify:{lane}]", card.title)
                self.assertIn(head, card.body)
                self.assertIn(receipt["id"], card.body)


if __name__ == "__main__":
    unittest.main()
