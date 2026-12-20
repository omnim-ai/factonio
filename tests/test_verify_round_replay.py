"""An ordinary Verify replay must return the original round, not just reuse its gate."""

import json
import unittest

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, _task_count, _trail_rows


class TestVerifyRoundReplay(unittest.TestCase):
    def test_standard_local_cli_replay(self) -> None:
        workstream = "verify-replay"
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(workstream,))
            args = ("verify", "acme/svc", "--workstream", workstream, "--unit", "export",
                    "--branch", "feat", "--base-branch", "main", "--head-sha", head,
                    "--rigor", "standard", "--json")
            rounds = []
            for hint in ("Check the exported rows.", "Preview the exported rows locally."):
                code, out, err = _cli()(*args, "--run-hint", hint)
                self.assertEqual(code, 0, (out, err))
                result = json.loads(out)
                self.assertIs(result["ok"], True)
                self.assertEqual(result["head_sha"], head)
                pair = (result["verify_code_task_id"], result["verify_behavior_task_id"])
                self.assertTrue(all(pair))
                self.assertNotEqual(*pair)
                rounds.append(pair)
                self.assertEqual(_task_count(), 2, "one pinned standard round must have only two Cards")
            self.assertEqual(rounds[0], rounds[1])
            self.assertEqual(len(_trail_rows("spawn_verify", workstream)), 1)
