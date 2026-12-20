"""One head, multiple rounds: inspection and the two consent-gated delivery paths."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, _complete, _git_env, known_workstream
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh, _cli, _register, _spawn_row

PANEL = "vp_1234567890"
BRANCH = "feat/x"


def record_round(sha: str, *, local: bool = False, panel: bool = False, behavior: str = "pass") -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    known_workstream("t-m")
    target = f"@{BRANCH}" if local else "#21"
    header = f"- Repository: `{REPO}`\n- Expected HEAD SHA: `{sha}`\n"
    if local:
        header += f"- Local branch target: `{BRANCH}` (base=`main`, head=`{sha}`)\n"
    lanes = []
    for vendor in (["openai", "anthropic"] if panel else [""]):
        stamp = f"- Verification panel: `{PANEL}` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n" if panel else ""
        with connect_closing() as conn:
            code, check = [kb.create_task(conn, title=f"[verify:{kind}] {REPO}{target}", body=header + stamp,
                                          assignee="factonio", tenant="t-m", skills=[f"factonio:verify-{kind}"])
                           for kind in ("code", "behavior")]
        _complete(code, "reject" if vendor == "openai" else "pass", head_sha=sha)
        _complete(check, behavior, head_sha=sha)
        lanes.append({"verify_code_task_id": code, "verify_behavior_task_id": check, "vendor": vendor})
    _spawn_row(pr_number=None if local else 21, target_mode="local" if local else "pr",
               branch=BRANCH if local else None, base_branch="main" if local else None, head_sha=sha,
               rigor="high" if panel else "standard", panel_id=PANEL if panel else None,
               panel_lanes=lanes if panel else [], blackbox_mode="full",
               verify_code_task_id=lanes[0]["verify_code_task_id"],
               verify_behavior_task_id=lanes[0]["verify_behavior_task_id"])


class TestSameHeadVerification(unittest.TestCase):
    def test_rounds_at_one_head(self) -> None:
        from factonio.repos import land_change, publish_pr

        gh = FakeGh()
        with isolated_hermes_home(stores=True) as home, mock.patch("factonio.repos._run_gh", gh):
            _register(home, checkout=False)
            record_round(SHA, panel=True)
            before = land_change(REPO, 21, expected_head_sha=SHA, merge_policy="ask")
            self.assertIn(PANEL, before["error"])
            record_round(SHA)
            with self.subTest(surface="change-gate"):
                rc, raw, err = _cli("change-gate", REPO, "21", "--verified-sha", SHA, "--json")
                gate = json.loads(raw)
                self.assertEqual(gate["head_sha"], SHA, err)
                self.assertEqual((rc, gate["ready_to_merge"]), (1, False))
                self.assertIn(PANEL, str(gate["blockers"]))
            with self.subTest(surface="land-change"):
                after = land_change(REPO, 21, expected_head_sha=SHA, merge_policy="ask")
                self.assertFalse(after["merged"])
                self.assertFalse(any(c[:2] == ["pr", "merge"] for c in gh.calls))
                self.assertIn(PANEL, after["error"])

        with self.subTest(surface="publish-change"), isolated_hermes_home(stores=True) as home, _git_env():
            fx = PublishFixture(home, verified_base=None)
            record_round(fx.sha, local=True, behavior="inconclusive")
            with mock.patch("factonio.repos._run_gh", side_effect=AssertionError("unexpected forge call")):
                first = publish_pr(REPO, BRANCH, expected_head_sha=fx.sha, title="test", publish_policy="ask")
                self.assertEqual(first["check"], "local_verification")
                record_round(fx.sha, local=True)
                rerun = publish_pr(REPO, BRANCH, expected_head_sha=fx.sha, title="test", publish_policy="ask")
            self.assertIsNone(fx.origin_ref(BRANCH))
            self.assertFalse(rerun["pushed"])
            self.assertEqual(rerun["check"], "publish_policy", rerun["error"])
            self.assertTrue(rerun["verification"]["verified"])
