"""An owner can accept an inconclusive local round before opening a GitHub PR."""

import json
import unittest
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import (
    PublishFixture, PublishGh, _cli, _complete, _git_env, _trail_rows, known_workstream,
)


class TestBranchCountersignPublish(unittest.TestCase):
    def test_github_inconclusive_behavior_then_publish(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = PublishFixture(home, verified_base=None)
            repo, branch = "acme/sample", "feat/x"
            known_workstream("t-pub")
            body = f"- Repository: `{repo}`\n- Local branch target: `{branch}` (base=`main`, head=`{fx.sha}`)\n"
            with connect_closing() as conn:
                code, behavior = [
                    kb.create_task(conn, title=f"[verify:{kind}] {repo}@{branch}", body=body,
                                   assignee="factonio", tenant="t-pub", skills=[f"factonio:verify-{kind}"])
                    for kind in ("code", "behavior")
                ]
            _complete(code, "pass")
            _complete(behavior, "inconclusive")
            cli = _cli()
            rc, out, err = cli("list", "--json")
            self.assertEqual(rc, 0, out + err)
            entry = json.loads(out)["repos"]["acme-sample"]
            self.assertEqual((entry.get("forge", "github"), entry["publish_policy"]), ("github", "ask"))
            target = (repo, branch, "--expected-head-sha", fx.sha, "--json")
            publish = ("publish-change", *target, "--title", "Review feature", "--workstream", "t-pub")
            gh = PublishGh(head=fx.sha)
            with mock.patch("factonio.repos._run_gh", gh):
                rc, out, err = cli(*publish)
                self.assertEqual(rc, 1, out + err)
                refusal = json.loads(out)
                self.assertEqual((refusal["check"], refusal["verification"]["consensus"]),
                                 ("local_verification", "inconclusive"))
                self.assertIn(behavior, refusal["error"])
                self.assertIsNone(fx.origin_ref(branch))
                self.assertEqual(gh.calls, [])

                rc, out, err = cli("countersign", *target, "--card", behavior, "--confirm",
                                   "--why", "Owner reviewed the inconclusive behavior check")
                self.assertEqual(rc, 0, out + err)
                decision = json.loads(out)["countersign"]
                row, = _trail_rows("countersign_rejection", workstream="t-pub")
                self.assertEqual((row["id"], row["result"]), (decision["id"], "countersigned"))
                ev = row["evidence"]
                self.assertEqual((ev["repo"], ev["forge"], ev["change_id"], ev["head_sha"], ev["base_branch"],
                                  ev["verify_card_ids"]), (repo, "github", branch, fx.sha, "main", [behavior]))
                self.assertIsNone(fx.origin_ref(branch))
                self.assertEqual(gh.calls, [])

                rc, out, err = cli(*publish)
                self.assertEqual(rc, 0, out + err)
                result = json.loads(out)
                self.assertEqual((result["published"], result["change_id"]), (True, gh.number))
                self.assertEqual(fx.origin_ref(branch), fx.sha)
                self.assertEqual([call[:2] for call in gh.calls], [["pr", "create"], ["pr", "view"]])
