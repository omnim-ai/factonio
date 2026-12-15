"""The Define handoff gate's `use_cases_missing` check: `spec.md` and `acceptance.md` each need a `Use cases` heading
(level 3 or deeper) inside `## Goals and acceptance criteria` with at least one complete use case."""

from __future__ import annotations

import contextlib
import os
import sys
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.orchestrator import define_guardrails as dg  # noqa: E402  (path set above)
from factonio.verification.use_cases import has_use_cases  # noqa: E402  (path set above)

GOALS = "## Goals and acceptance criteria\n- [ ] x\n"
CASE = "- Starting state: s. Action: a. Expected: e.\n"
COMPLETE = f"# T\n\n{GOALS}### Use cases\n{CASE}\n## Non-goals\n- n\n"
DAG = "\n## Task DAG\n1. `unit-a`: x (depends on: none)\n"


def _card(mode: str = "feature") -> dg.DefineCard:
    p = Path("/w")
    spec_mode = mode != "investigate"
    return dg.DefineCard(
        card_id="t_x", workstream="ws", mode=mode, arena=False, factory=True, workspace=None, scratch=p,
        spec_path=p / "spec.md" if spec_mode else None, acceptance_path=p / "acceptance.md" if spec_mode else None,
        scenario_dir=p / "holdout" if spec_mode else None, report_path=None if spec_mode else p / "report.md")


def _failures(spec: str, acceptance: str, mode: str = "feature") -> list[str]:
    state = dg.HandoffState(spec_text=spec + DAG, acceptance_text=acceptance, report_ok=True,
                            scenario_entries=(("s1.md", "file"),))
    return list(dg.define_handoff_failures(_card(mode), state))


class TestUseCasesCheck(unittest.TestCase):
    def test_missing_acceptance_use_cases_names_acceptance_only(self):
        failures = _failures(COMPLETE, f"# A\n\n{GOALS}\n## Non-goals\n- n\n")
        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0].startswith("use_cases_missing: acceptance.md has no `Use cases` heading"))
        self.assertNotIn("/", failures[0].replace("Starting state:", ""))

    def test_complete_use_cases_in_both_files_pass(self):
        self.assertEqual(_failures(COMPLETE, COMPLETE), [])

    def test_missing_spec_use_cases_names_spec_only(self):
        self.assertEqual([f.split(" has ")[0] for f in _failures(f"# T\n\n{GOALS}", COMPLETE)],
                         ["use_cases_missing: spec.md"])

    def test_incomplete_or_misordered_use_case_does_not_count(self):
        for case in ("- Starting state: s. Expected: e.\n", "- Action: a. Starting state: s. Expected: e.\n",
                     "- Starting state: s.\n- Action: a.\n- Expected: e.\n", "Starting state, Action, Expected\n"):
            with self.subTest(case=case):
                text = f"# T\n\n{GOALS}### Use cases\n{case}"
                self.assertFalse(has_use_cases(text))
                self.assertEqual([f.split(":")[0] for f in _failures(text, text)], ["use_cases_missing"] * 2)

    def test_heading_must_be_level_three_or_deeper_inside_goals(self):
        outside = f"# T\n\n{GOALS}\n## Non-goals\n### Use cases\n{CASE}"
        for text in (f"# T\n\n{GOALS}## Use cases\n{CASE}", outside, f"# T\n\n### Use cases\n{CASE}",
                     f"# T\n\n{GOALS}### Use cases\n### Other\n{CASE}", f"# T\n\n{GOALS}### Use cases\n"):
            with self.subTest(text=text):
                self.assertFalse(has_use_cases(text))
        nested = f"# T\n\n{GOALS}### Unit 1 `a`\n- [ ] y\n#### Use cases\n##### Login\nStarting state: s\n\n" \
                 "Action: a\n\nExpected: e\n\n### Unit 2 `b`\n"
        multiline = f"# T\n\n{GOALS}### Use cases\n- First\n  - Starting state: s\n  - Action: a\n  - Expected: e\n"
        incomplete_then_complete = f"# T\n\n{GOALS}### Use cases\n- Starting state: s. Expected: e.\n{CASE}"
        for text in (nested, multiline, incomplete_then_complete, COMPLETE.replace("Use cases", "use cases")):
            with self.subTest(text=text):
                self.assertTrue(has_use_cases(text))

    def test_missing_files_keep_their_own_checks_and_investigate_has_none(self):
        state = dg.HandoffState(spec_text=None, acceptance_text=None, report_ok=True, scenario_entries=())
        self.assertEqual([f.split(":")[0] for f in dg.define_handoff_failures(_card(), state)],
                         ["spec_missing", "acceptance_missing", "scenarios_missing"])
        self.assertEqual(_failures("", "", mode="investigate"), [])


class TestUseCasesThroughTheHook(unittest.TestCase):
    """`kanban_complete` of a real factory Define Card, through the worker `pre_tool_call` hook."""

    def test_kanban_complete_blocks_until_both_files_hold_use_cases(self):
        from unittest import mock

        from factonio.entrypoints import agent_tools
        from factonio.orchestrator import start_workstream
        from tests.test_workstream_modes import _register

        with contextlib.ExitStack() as stack:
            home = stack.enter_context(isolated_hermes_home())
            stack.enter_context(mock.patch.dict(os.environ, {"HERMES_PROFILE": ""}))
            for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK"):
                os.environ.pop(key, None)
            dg.clear_define_card_cache()
            stack.callback(dg.clear_define_card_cache)
            _register(home)
            hook = agent_tools.make_pre_tool_call_hook(None)
            res = start_workstream("acme/sample", "Request use cases", mode="feature", issue_number=101)
            Path(res["spec_path"]).write_text(COMPLETE + DAG)
            Path(res["acceptance_path"]).write_text(f"# A\n\n{GOALS}\n## Non-goals\n- n\n")
            Path(res["holdout_dir"]).mkdir(parents=True, exist_ok=True)
            (Path(res["holdout_dir"]) / "s1.md").write_text("Given ... When ... Then ...\n")

            def complete() -> Any:
                with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": res["task_id"]}):
                    return hook(tool_name="kanban_complete", args={"summary": "spec written"})

            out = complete()
            assert out is not None
            self.assertEqual(out["action"], "block")
            lines = out["message"].splitlines()
            self.assertIn("1 check(s) failed.", lines[0])
            self.assertTrue(lines[1].startswith("- use_cases_missing: acceptance.md "), lines[1])
            self.assertNotIn(res["acceptance_path"], out["message"])
            Path(res["acceptance_path"]).write_text(COMPLETE)
            self.assertIsNone(complete())


if __name__ == "__main__":
    unittest.main()
