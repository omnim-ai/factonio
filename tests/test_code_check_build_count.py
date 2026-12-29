"""The Verify CLI must not turn a Build count into a Retry verdict."""

import json
import unittest

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, known_workstream
from tests.test_findings_ledger import REPO, WS, _bodies, _seed, card, run


class TestCodeCheckBuildCount(unittest.TestCase):
    def test_second_build_after_timely_pass_is_not_a_retry(self):
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            known_workstream(WS)
            _seed([card("t_b1", "build", 0), card("t_c1", "code", 1),
                   card("t_v1", "behavior", 2), card("t_b2", "build", 5)],
                  {"t_b1": [run(head_sha=base)], "t_c1": [run("pass", [], head_sha=base)],
                   "t_v1": [run("pass", [], head_sha=base)], "t_b2": [run(head_sha=head)]})
            cli = _cli()
            rc, out, err = cli("status", "--workstream", WS, "--json")
            self.assertEqual(rc, 0, (out, err))
            ws = json.loads(out)["workstreams"][WS]
            self.assertEqual(ws["units"]["u1"]["retries"], 0)
            self.assertEqual(ws["retry_explanation"]["units"]["u1"][-1]["reason"], "round_passed")
            rc, out, err = cli("verify", REPO, "--workstream", WS, "--unit", "u1", "--branch", "feat",
                               "--head-sha", head, "--rigor", "standard", "--json")
            self.assertEqual(rc, 0, (out, err))
            body = _bodies()[json.loads(out)["verify_code_task_id"]]
        section = next(s for s in body.split("\n## ") if "2 Build Cards" in s)
        self.assertIn("blocking `code` finding with rule `no unrequested public surface`", section)
        self.assertNotIn("retry", section.casefold())
