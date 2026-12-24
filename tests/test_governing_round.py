"""Issue #764: another Workstream's green round cannot clear our rejection."""

import unittest
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import _complete
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh, _register, _spawn_row, _verify_card


class TestGoverningRound(unittest.TestCase):
    def test_foreign_pass_does_not_clear_our_rejection(self):
        from factonio.repos import land_change

        gh = FakeGh()
        with isolated_hermes_home(stores=True) as home, mock.patch("factonio.repos._run_gh", gh):
            _register(home, checkout=False)
            stamps = f"- Unit: `index`\n- Pull Request: `{REPO}#21`\n- Expected HEAD SHA: `{SHA}`\n"

            def record(workstream: str, verdict: str) -> str:
                code = _verify_card("code", workstream, stamps)
                behavior = _verify_card("behavior", workstream, stamps)
                _spawn_row(workstream, unit="index", head_sha=SHA, base_branch="main",
                           verify_code_task_id=code, verify_behavior_task_id=behavior)
                _complete(code, "pass")
                _complete(behavior, verdict)
                return behavior

            def refusal() -> str:
                result = land_change(REPO, 21, expected_head_sha=SHA, workstream="ws-first", merge_policy="ask")
                self.assertTrue(result.get("refused"), result)
                self.assertFalse(result["merged"] or result["queued"] or gh.merge_flags(), result)
                return result["error"]

            rejected = record("ws-first", "reject")
            self.assertIn(rejected, refusal())
            record("ws-second", "pass")
            self.assertIn(rejected, refusal(), "foreign pass displaced the first Workstream's rejection")
