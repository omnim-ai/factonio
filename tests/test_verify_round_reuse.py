"""Equivalent CLI/tool requests must share one active Verify roster (#583)."""

from __future__ import annotations

import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import TWO_VENDORS, _cli, _tools, _trail_rows


class TestVerifyRoundReuse(unittest.TestCase):
    def test_concurrent_cli_and_tool_share_one_round(self):
        for rigor in ("standard", "high"):
            for partial in (False, True):
                with self.subTest(rigor=rigor, partial=partial), isolated_hermes_home(stores=True) as home:
                    self.check_round(home, rigor, partial)

    def check_round(self, home, rigor, partial):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.config.config import list_repos, save_repos_store, save_settings

        ws = "ws-reuse"
        repo, _, head = _feature_repo(home, harness=False)
        _register_repo(repo, specs=(ws,))
        save_settings({"verify_panel": TWO_VENDORS})
        repos = list_repos()
        repos["acme-svc"]["specialist_reviewers"] = [
            {"id": "maint", "name": "Maintenance", "role": "required", "brief": "Flag duplication.", "model": None}
        ]
        save_repos_store(repos)
        cli = _cli()
        spawn = _tools()["factonio_spawn_verify"]["handler"]
        request = {"repo": "acme/svc", "workstream": ws, "unit": "api", "branch": "feat",
                   "head_sha": head, "rigor": rigor}
        start = threading.Barrier(2, timeout=30)

        def submit(via_cli):
            start.wait()
            if via_cli:
                code, text, err = cli("verify", "acme/svc", "--workstream", ws, "--unit", "api", "--branch", "feat",
                                      "--head-sha", head, "--rigor", rigor, "--json")
                self.assertEqual(code, 0, (text, err))
            else:
                text = spawn(dict(request))
            result = json.loads(text)
            self.assertTrue(result.get("ok"), result)
            return result

        if partial:
            seed = json.loads(spawn(dict(request)))
            self.assertTrue(seed.get("ok"), seed)
            done, running = seed["verify_code_task_id"], seed["verify_behavior_task_id"]
            with connect_closing() as conn:
                self.assertIsNotNone(kb.claim_task(conn, done))
                self.assertTrue(kb.complete_task(conn, done, summary="Reviewed", metadata={"verdict": "pass"}))
                self.assertEqual(kb.claim_task(conn, running).status, "running")
                finished_run = kb.latest_run(conn, done)
                self.assertEqual(finished_run.metadata["verdict"], "pass")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, (True, False)))

        rows = _trail_rows("spawn_verify", ws)
        with connect_closing() as conn:
            tasks = kb.list_tasks(conn, tenant=ws, include_archived=True)
            if partial:
                self.assertEqual(kb.get_task(conn, done).status, "done")
                self.assertEqual(kb.get_task(conn, running).status, "running")
                self.assertEqual(kb.latest_run(conn, done), finished_run)
        expected = 5 if rigor == "high" else 3
        self.assertEqual((len(tasks), len(rows)), (expected, 1), "board Cards and spawn_verify rows")
        evidence = rows[0]["evidence"]
        lanes = evidence["panel_lanes"] if rigor == "high" else [evidence]
        builtins = [lane[key] for lane in lanes for key in ("verify_code_task_id", "verify_behavior_task_id")]
        specialists = [reviewer["card_id"] for reviewer in evidence["specialists"]["reviewers"]]
        self.assertEqual(len(specialists), 1)
        self.assertCountEqual([task.id for task in tasks], builtins + specialists)
        self.assertEqual(sum(r.get("round_reused") is True for r in results), 2 if partial else 1)
        for result in results + ([seed] if partial else []):
            self.assertEqual(result["spawned_cards"], builtins)
            self.assertEqual(result["specialist_cards"], specialists)
            self.assertEqual(result["verify_code_task_id"], builtins[0])
            self.assertEqual(result["verify_behavior_task_id"], builtins[1])
            if rigor == "high":
                self.assertTrue(evidence["panel_id"])
                self.assertEqual(result["panel"]["panel_id"], evidence["panel_id"])
                self.assertEqual([lane[key] for lane in result["panel"]["lanes"]
                                  for key in ("verify_code_task_id", "verify_behavior_task_id")], builtins)
            else:
                self.assertIsNone(result["panel"])


if __name__ == "__main__":
    unittest.main()
