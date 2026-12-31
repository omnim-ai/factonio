"""The Define handoff gate's `use_cases_missing` check: `spec.md` and `acceptance.md` each need a plain-text `## Goals and
acceptance criteria` (no fence, `<` or `&` from the top of the file to its end) with at least one complete one-line
`USE_CASE_SHAPE` entry under a `Use cases` heading. New Define Cards also generate `acceptance.md` from `spec.md`
(`verification.define_outputs`, `tools/define_outcomes.py`): the handoff and the plan review refuse any other pair."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import interrupted_listing

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import run_files  # noqa: E402  (path set above)
from factonio.orchestrator import define_guardrails as dg  # noqa: E402  (path set above)
from factonio.verification import define_outputs as outputs  # noqa: E402  (path set above)
from factonio.verification.use_cases import USE_CASE_SHAPE, has_use_cases  # noqa: E402  (path set above)

GOALS = "## Goals and acceptance criteria\n- [ ] x\n"
CASE = "- Starting state: s. Action: a. Expected: e.\n"
COMPLETE = f"# T\n\n{GOALS}### Use cases\n{CASE}\n## Non-goals\n- n\n"
DAG = "\n## Task DAG\n1. `unit-a`: x (depends on: none)\n"


def _card(mode: str = "feature") -> dg.DefineCard:
    p = Path("/w")
    spec_mode = mode != "investigate"
    return dg.DefineCard(
        card_id="t_x", workstream="ws", mode=mode, arena=False, factory=True, workspace=None,
        spec_path=p / "spec.md" if spec_mode else None, acceptance_path=p / "acceptance.md" if spec_mode else None,
        scenario_dir=p / "holdout" if spec_mode else None, report_path=None if spec_mode else p / "report.md")


def _failures(spec: str, acceptance: str, mode: str = "feature") -> list[str]:
    state = dg.HandoffState(spec_text=spec + DAG, acceptance_text=acceptance, report_ok=True,
                            scenario_entries=(("s1.md", "file"),))
    return list(dg.define_handoff_failures(_card(mode), state))


FENCED_EXAMPLE = f"### Use cases\n{CASE}"
REFUSED = {
    "indented siblings, one label each": "### Use cases\n  - Starting state: s.\n  - Action: a.\n  - Expected: e.\n",
    "indented complete entry": f"### Use cases\n  {CASE}",
    "nested labels under a bullet": "### Use cases\n- First\n  - Starting state: s\n  - Action: a\n  - Expected: e\n",
    "backtick fenced example only": f"```markdown\n{FENCED_EXAMPLE}```\n",
    "tilde fenced example only": f"~~~\n{FENCED_EXAMPLE}~~~\n",
    "unclosed fence": f"```\n{FENCED_EXAMPLE}",
    "fence inside the use cases": f"### Use cases\n```\n{CASE}```\n",
    "html comment only": f"<!--\n{FENCED_EXAMPLE}-->\n",
    "level-two heading": f"## Use cases\n{CASE}",
    "level-seven heading": f"####### Use cases\n{CASE}",
    "heading in another case": f"### use cases\n{CASE}",
    "entry under a sub-heading": f"### Use cases\n#### Login\n{CASE}",
    "empty heading": "### Use cases\n\n",
    "missing label": "### Use cases\n- Starting state: s. Expected: e.\n",
    "misordered labels": "### Use cases\n- Action: a. Starting state: s. Expected: e.\n",
    "duplicated label": "### Use cases\n- Starting state: s. Action: a. Action: b. Expected: e.\n",
    "duplicated label in another case": "### Use cases\n- Starting state: s. Action: a. action: b. Expected: e.\n",
    "empty label value": "### Use cases\n- Starting state: . Action: a. Expected: e.\n",
    "label quoted in code only": "### Use cases\n- Starting state: s. `Action:` a. Expected: e.\n",
    "labels in lower case": "### Use cases\n- starting state: s. action: a. expected: e.\n",
    "labels in upper case": "### Use cases\n- STARTING STATE: s. ACTION: a. EXPECTED: e.\n",
    "star bullet": "### Use cases\n* Starting state: s. Action: a. Expected: e.\n",
    "unlabelled prose": "### Use cases\nStarting state, Action, Expected\n",
    "label repeated inside backticks": "### Use cases\n- Starting state: no `Action:` yet. Action: a. Expected: e.\n",
    "fenced example beside a real entry": f"```\n{FENCED_EXAMPLE}```\n### Use cases\n{CASE}",
    "comment opener inside a fence hides its close": f"```\n<!--\n```\n-->\n```\n{FENCED_EXAMPLE}#### x\n```\n",
    "closed fence holding a comment opener": f"### Use cases\n{CASE}```\n<!-- sample\n```\n",
    "comment opener before a valid entry": f"<!-- sample\n### Use cases\n{CASE}",
    "whitespace-only value": "### Use cases\n- Starting state: s. Action: \t  Expected: e.\n",
    "punctuation-only value": "### Use cases\n- Starting state: ... Action: a. Expected: e.\n",
    "whitespace and punctuation value": "### Use cases\n- Starting state: s. Action: \u00a0-- Expected: e.\n",
    "ampersand in a checkbox": f"- [ ] R&D\n### Use cases\n{CASE}",
    "less-than in a value": "### Use cases\n- Starting state: n < 3. Action: a. Expected: e.\n",
    "line separator inside the heading": f"### Use cases\u2028{CASE}",
    "hash glued to the heading title": f"### Use cases#\n{CASE}",
    "every entry incomplete": "### Use cases\n- Starting state: s. Expected: e.\n- Action: a. Starting state: s. Expected: e.\n",
    "label repeated inside a value": "### Use cases\n- Starting state: no Action: yet. Action: a. Expected: e.\n",
    "entry split over two lines": "### Use cases\n- Starting state: s. Action: a.\n  Expected: e.\n",
    "complete entries only under an empty-titled heading": f"### Use cases\n\n### ###\n{CASE}",
    "setext Use cases heading": f"Use cases\n---------\n{CASE}",
    "setext level-one Use cases heading": f"Use cases\n=========\n{CASE}",
    "prose underlined like a setext heading": f"### Use cases\nOther\n---\n{CASE}",
    **{f"entry after the empty heading {empty!r}": f"### Use cases\n\n{empty}\n{CASE}"
       for empty in ("### ", "###", "#### #", "######", "##")},
    **{f"value {value!r}": f"### Use cases\n- Starting state: {value}. Action: a. Expected: e.\n"
       for value in ("&nbsp;", "&#32;", "&#x20;", "<span></span>", "<br>")},
}
UNCLOSED_HTML = {tag: f"# T\n\n<{tag}>\n{GOALS}### Use cases\n{CASE}" for tag in ("script", "style", "pre", "textarea")}
ACCEPTED = {
    "one entry": f"### Use cases\n{CASE}",
    "two entries with blank lines": f"### Use cases\n\n{CASE}\n{CASE}\n",
    "per-Unit level-four headings": f"### Unit 1 `a`\n- [ ] y\n#### Use cases\n{CASE}### Unit 2 `b`\n#### Use cases\n{CASE}",
    "backticks in a value": "### Use cases\n- Starting state: s. Action: `kanban_complete`. Expected: e.\n",
    "trailing spaces and CRLF": f"### Use cases  \r\n{CASE.rstrip()}  \r\n",
    "closing hashes": f"### Use cases ###\n{CASE}",
    "closing hashes and trailing spaces at level four": f"#### Use cases #  \n{CASE}",
    "complete entry before an incomplete one": f"### Use cases\n{CASE}- Starting state: s. Expected: e.\n",
    "incomplete entry before a complete one": f"### Use cases\n- Starting state: s. Expected: e.\n{CASE}",
    "complete entry beside an indented line and prose": f"### Use cases\nNotes first.\n{CASE}  - Starting state: s.\n",
    "an empty block beside a complete one": f"#### Use cases\n### Unit 2\n#### Use cases\n{CASE}",
    "blank-separated --- before the entry": f"### Use cases\n\n---\n\n{CASE}",
    "blank-separated --- after the entry": f"### Use cases\n{CASE}\n---\n\n",
    "blank-separated === before the entry": f"### Use cases\n\n===\n\n{CASE}",
    "tab-separated heading": f"###\tUse cases\n{CASE}",
    "indented heading": f"  ### Use cases\n{CASE}",
    "one-space indented heading": f" ### Use cases\n{CASE}",
    "three-space indented heading": f"   ### Use cases\n{CASE}",
    "two spaces after the hashes": f"###  Use cases\n{CASE}",
}


class TestUseCasesCheck(unittest.TestCase):
    def test_missing_acceptance_use_cases_names_acceptance_only(self):
        failures = _failures(COMPLETE, f"# A\n\n{GOALS}\n## Non-goals\n- n\n")
        self.assertEqual(len(failures), 1)
        self.assertTrue(failures[0].startswith("use_cases_missing: acceptance.md needs"), failures[0])
        self.assertIn(f"`{USE_CASE_SHAPE}`", failures[0])
        self.assertNotIn("/", failures[0])

    def test_complete_use_cases_in_both_files_pass(self):
        self.assertEqual(_failures(COMPLETE, COMPLETE), [])

    def test_missing_spec_use_cases_names_spec_only(self):
        self.assertEqual([f.split(" needs")[0] for f in _failures(f"# T\n\n{GOALS}", COMPLETE)],
                         ["use_cases_missing: spec.md"])

    def test_every_other_shape_is_refused_with_the_expected_shape(self):
        for name, body in REFUSED.items():
            with self.subTest(name):
                text = f"# T\n\n{GOALS}{body}\n## Non-goals\n- n\n"
                self.assertFalse(has_use_cases(text))
                failures = _failures(text, text)
                self.assertEqual([f.split(" needs")[0] for f in failures],
                                 ["use_cases_missing: spec.md", "use_cases_missing: acceptance.md"])
                self.assertTrue(all(USE_CASE_SHAPE in f and "plain text" in f for f in failures), failures)

    def test_unclosed_html_block_around_goals_is_refused(self):
        for tag, text in UNCLOSED_HTML.items():
            with self.subTest(tag):
                self.assertFalse(has_use_cases(text))

    def test_fence_html_and_entities_after_goals_are_ignored(self):
        self.assertTrue(has_use_cases(COMPLETE + "## Technical approach\n```\n<!-- a & b\n```\n<br> &amp;\n"))

    def test_the_documented_shape_passes(self):
        for name, body in ACCEPTED.items():
            with self.subTest(name):
                self.assertTrue(has_use_cases(f"# T\n\n{GOALS}{body}\n## Non-goals\n- n\n"))

    def test_heading_must_sit_inside_goals(self):
        for text in (f"# T\n\n{GOALS}\n## Non-goals\n### Use cases\n{CASE}", f"# T\n\n### Use cases\n{CASE}",
                     f"# T\n\n## Goals\n### Use cases\n{CASE}",
                     f"# T\n\n```\n{GOALS}```\n### Use cases\n{CASE}", COMPLETE.replace("## Goals", "### Goals")):
            with self.subTest(text=text):
                self.assertFalse(has_use_cases(text))

    def test_setext_headings_and_thematic_breaks_follow_commonmark(self):
        setext_goals = f"# T\n\nGoals and acceptance criteria\n{{}}\n- [ ] x\n### Use cases\n{CASE}"
        for underline, ok in (("---", True), ("-----------------------------", True), ("===", False)):
            with self.subTest(setext_goals=underline):
                self.assertEqual(has_use_cases(setext_goals.format(underline)), ok)
        for rule in ("---", "===", "- - -", "***", "___"):
            with self.subTest(break_after_entry=rule):
                forbidden = f"# T\n\n{GOALS}### Use cases\n{CASE}\n{rule}\n\n- [ ] a < b & c\n"
                self.assertEqual([f.split(" needs")[0] for f in _failures(forbidden, forbidden)],
                                 ["use_cases_missing: spec.md", "use_cases_missing: acceptance.md"])
                valid = f"# T\n\n{GOALS}### Use cases\n\n{rule}\n\n{CASE}\n{rule}\n\n## Non-goals\n<b> &\n"
                self.assertEqual(_failures(valid, valid), [])
        underlined = f"# T\n\n{GOALS}### Use cases\n{CASE}\nNotes\n---\n- [ ] a < b & c\n"
        self.assertTrue(has_use_cases(underlined))
        self.assertFalse(has_use_cases(underlined.replace("Notes\n---", "Notes\n\n---")))

    def test_hash_lines_end_goals_as_commonmark_says(self):
        for end in ("##", "## ", "#", "##\tNotes", "  ## Notes", " ## Notes", "   ## Notes", "##  Notes", "## Notes ##  ",
                    "> ## Notes"):
            with self.subTest(heading=end):
                text = f"# T\n\n{GOALS}### Use cases\n{CASE}{end}\n- [ ] x < 3 & y\n"
                self.assertTrue(has_use_cases(text))
                self.assertEqual(_failures(text, text), [])
        for end in ("######", "### ", "#Notes", "####### Notes", "\\## Notes"):
            with self.subTest(not_a_goals_end=end):
                forbidden = f"# T\n\n{GOALS}### Use cases\n{CASE}{end}\n- [ ] x < 3 & y\n"
                self.assertFalse(has_use_cases(forbidden))
                self.assertEqual([f.split(" needs")[0] for f in _failures(forbidden, forbidden)],
                                 ["use_cases_missing: spec.md", "use_cases_missing: acceptance.md"])

    def test_empty_title_heading_ends_the_use_cases_block(self):
        for empty in ("### ", "###", "###### ##"):
            with self.subTest(empty=empty):
                text = f"# T\n\n{GOALS}### Use cases\n\n{empty}\n{CASE}\n## Non-goals\n- n\n"
                self.assertEqual([f.split(" needs")[0] for f in _failures(COMPLETE, text)],
                                 ["use_cases_missing: acceptance.md"])
                self.assertEqual([f.split(" needs")[0] for f in _failures(text, COMPLETE)], ["use_cases_missing: spec.md"])

    def test_a_later_goals_heading_never_reopens_the_section(self):
        again = "## Goals and acceptance criteria\n- [ ] a < b & c\n```\n"
        for second in (again, again.replace("## Goals and acceptance criteria", "Goals and acceptance criteria\n---")):
            with self.subTest(second=second):
                self.assertEqual(_failures(COMPLETE + second, COMPLETE + second), [])
        late = f"# T\n\n{GOALS}\n## Non-goals\n- n\n{GOALS}### Use cases\n{CASE}"
        self.assertEqual([f.split(" needs")[0] for f in _failures(COMPLETE, late)], ["use_cases_missing: acceptance.md"])
        self.assertEqual([f.split(" needs")[0] for f in _failures(late, COMPLETE)], ["use_cases_missing: spec.md"])

    def test_missing_markdown_it_refuses_as_unverifiable(self):
        from unittest import mock

        with mock.patch.dict(sys.modules, {"markdown_it": None}):
            with self.assertRaises(ImportError):
                has_use_cases(COMPLETE)
            failures = _failures(COMPLETE, COMPLETE)
        self.assertEqual([f.split(" cannot")[0] for f in failures],
                         ["use_cases_unverifiable: spec.md", "use_cases_unverifiable: acceptance.md"])
        self.assertTrue(all("`markdown_it`" in f and "markdown-it-py" in f and "/" not in f for f in failures), failures)
        self.assertEqual(_failures(COMPLETE, COMPLETE), [])

    def test_missing_files_keep_their_own_checks_and_investigate_has_none(self):
        state = dg.HandoffState(spec_text=None, acceptance_text=None, report_ok=True, scenario_entries=())
        self.assertEqual([f.split(":")[0] for f in dg.define_handoff_failures(_card(), state)],
                         ["spec_missing", "acceptance_missing", "scenarios_missing"])
        self.assertEqual(_failures("", "", mode="investigate"), [])


def _doc(title: str = "# T", goals: str = GOALS, heading: str = "### Use cases", body: str = CASE, tail: str = "") -> str:
    return f"{title}\n\n{goals}{heading}\n{body}\n## Non-goals\n- n\n{tail}"


NO_ACTION = "- Starting state: s. Expected: e.\n"
SPEC_ONLY_VARIANTS = (
    "- Starting state: s. action: a. Expected: e.\n", "- Starting state: before Action: a. Action: a. Expected: e.\n",
    "- Starting state: s. Action: a.\nExpected: e.\n", "- Starting state: s. Action: a. Expected: ...\n")
# Unit 1's amended use cases (d_8ec3987a585b), in order: (case, spec.md, acceptance.md, documents refused).
AMENDED_USE_CASES = (
    ("no use cases in acceptance.md", _doc(), _doc(heading="", body=""), ["acceptance.md"]),
    ("one complete entry in each file", _doc(), _doc(), []),
    ("only entry lacks the action label", _doc(body=NO_ACTION), _doc(body=NO_ACTION), ["spec.md", "acceptance.md"]),
    ("ampersand in the spec.md title", _doc(title="# Greet & wave"), _doc(), ["spec.md"]),
    ("less-than in an acceptance.md checkbox", _doc(), _doc(goals=f"{GOALS}- [ ] retries stay below < 3\n"),
     ["acceptance.md"]),
    ("fence, less-than and ampersand after Goals", _doc(tail="```\n<b> & c\n```\n"), _doc(tail="## Notes\n<i>&\n"), []),
    ("fence line inside Goals", _doc(goals=f"{GOALS}```\n- [ ] y\n```\n"), _doc(), ["spec.md"]),
    ("closing-hash headings", _doc(heading="### Use cases ###"), _doc(heading="### Use cases ###"), []),
    ("complete entry then an incomplete one", _doc(body=CASE + NO_ACTION), _doc(body=CASE + NO_ACTION), []),
    ("every entry incomplete", *[_doc(body=NO_ACTION + "- Action: a. Starting state: s. Expected: e.\n")] * 2,
     ["spec.md", "acceptance.md"]),
    *((f"spec.md entry {body!r}", _doc(body=body), _doc(), ["spec.md"]) for body in SPEC_ONLY_VARIANTS),
    ("level-two heading", _doc(heading="## Use cases"), _doc(), ["spec.md"]),
    ("heading only in Non-goals", _doc(heading="", body="", tail=f"### Use cases\n{CASE}"), _doc(), ["spec.md"]),
)


class TestAmendedUnitOneUseCases(unittest.TestCase):
    def test_each_amended_use_case(self):
        for name, spec, acceptance, refused in AMENDED_USE_CASES:
            with self.subTest(name):
                failures = _failures(spec, acceptance)
                self.assertEqual([f.split(" needs")[0] for f in failures], [f"use_cases_missing: {d}" for d in refused])
                self.assertTrue(all("no ``` or ~~~, `<` or `&`" in f and "at least one complete" in f
                                    for f in failures), failures)


class TestUseCasesThroughTheHook(unittest.TestCase):
    """`kanban_complete` of a real factory Define Card, through the worker `pre_tool_call` hook."""

    def test_kanban_complete_blocks_until_both_files_hold_use_cases(self):
        from factonio.entrypoints import agent_tools
        from factonio.orchestrator import start_workstream
        from tests.test_workstream_modes import _register

        with contextlib.ExitStack() as stack:
            home = stack.enter_context(isolated_hermes_home(stores=True))
            stack.enter_context(mock.patch.dict(os.environ, {"HERMES_PROFILE": ""}))
            for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK"):
                os.environ.pop(key, None)
            dg.clear_define_card_cache()
            stack.callback(dg.clear_define_card_cache)
            _register(home)
            hook = agent_tools.make_pre_tool_call_hook(None)
            res = start_workstream("acme/sample", "Request use cases", mode="feature", issue_number=101)
            from tests.test_workstream_modes import _claim as claim_workspace
            claim_workspace(res["task_id"])
            Path(res["spec_path"]).write_text(COUNT_SPEC)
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
            self.assertTrue(lines[1].startswith("- acceptance_differs:"), lines[1])
            self.assertNotIn(res["acceptance_path"], out["message"])
            Path(res["acceptance_path"]).write_text(COUNT_CONTRACT)
            self.assertIsNone(complete())


# --- acceptance.md generated from spec.md ----------------------------------------------------------------------------

# Written out, never built from the code under test: the exact contract of `COUNT_SPEC`.
COUNT_CONTRACT = """\
## Goals and acceptance criteria
- [ ] Count is one.

### Unit `count`
#### Use cases
- Starting state: empty. Action: add one. Expected: count is one.

### Merge Gate criteria
- [ ] `forge_checks`: at least one check succeeds and none failed

## Non-goals
- No export.
### Later
Maybe.

## Verification commands
- Run: count --check
```sh
# build first
make count
```

"""
_GOALS, _REST = COUNT_CONTRACT.split("## Non-goals")
_NON_GOALS, _COMMANDS = _REST.split("## Verification commands")
COUNT_SPEC = f"""\
# Count

{_GOALS}## Non-goals{_NON_GOALS}## Technical approach
Design note A.

```py
# a comment
```

## Verification commands{_COMMANDS}## Task DAG
1. `count`: Count (depends on: none)
"""
RUN = Path("/w/run")
NAMES = (("unit-a", "dir"), ("unit-a/late-count.md", "file"))


def _generate(spec: str, names: Any = ()) -> tuple[Optional[str], list[str]]:
    contract, failures = outputs.generate_contract((spec, ""), RUN / "holdout", names)
    return contract, [line.partition(":")[0] for line in failures]


def _command() -> Any:
    spec = importlib.util.spec_from_file_location("define_outcomes_under_test", PLUGIN_ROOT / "tools" / "define_outcomes.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COMMAND = _command()


class TestGeneratedContract(unittest.TestCase):
    def test_the_contract_is_the_three_public_sections_byte_for_byte(self):
        self.assertEqual(_generate(COUNT_SPEC), (COUNT_CONTRACT, []))
        crlf = COUNT_SPEC.replace("\n", "\r\n")
        self.assertEqual(_generate(crlf), (COUNT_CONTRACT.replace("\n", "\r\n"), []))
        for old, new in (("Count is one.", "Count is two."), ("count is one.", "count is two."), ("No export.", "No import."),
                         ("Maybe.", "Never."), ("count --check", "count --verify"), ("make count", "make  count"),
                         ("- [ ] Count", "- [ ] Zero.\n- [ ] Count"), ("none failed\n", "none failed \n")):
            with self.subTest(public=new):
                self.assertEqual(_generate(COUNT_SPEC.replace(old, new)), (COUNT_CONTRACT.replace(old, new), []))

    def test_nothing_else_reaches_it(self):
        gap = "## Verification Gap Analysis\nWhy.\n\n## Task DAG"
        for old, new in (("# Count\n", "# Tally\n\nAn introduction.\n"), ("Design note A.", "Design note B.\n\n### More\nx"),
                         ("(depends on: none)", "(depends on: none)\n2. `b`: More (depends on: count)"),
                         ("## Task DAG", gap), ("## Technical approach", "## Failing Regression Test\n- exit 1\n\n## Technical approach"),
                         ("(depends on: none)\n", "(depends on: none)\n\n## Arena Synthesis\nBoth.\n")):
            with self.subTest(private=new):
                self.assertNotEqual(COUNT_SPEC.replace(old, new), COUNT_SPEC)
                self.assertEqual(_generate(COUNT_SPEC.replace(old, new)), (COUNT_CONTRACT, []))

    def test_an_uncertain_or_incomplete_source_generates_nothing(self):
        def swap(old: str, new: str) -> str:
            assert old in COUNT_SPEC, old
            return COUNT_SPEC.replace(old, new, 1)

        no_commands = COUNT_SPEC.replace(f"## Verification commands{_COMMANDS}", "")
        cases = {
            "spec_outline": (
                no_commands, COUNT_SPEC.removeprefix("# Count\n"), swap("# Count\n", "Count\n=====\n"), swap("# Count", "Text\n\n# Count"),
                swap("## Non-goals", "## Non-Goals"), swap("## Non-goals", " ## Non-goals"), swap("## Non-goals", "## Non-goals ##"),
                swap("## Non-goals", "## Non-goals\n- a\n\n## Non-goals"), swap("## Technical approach", "## Notes\nx\n\n## Technical approach"),
                no_commands.replace("## Technical approach", f"## Verification commands{_COMMANDS}## Technical approach"),
                swap("Design note A.", "# Another title"), swap("Design note A.", "Design\n---"),
                swap("# a comment", "## Verification commands"), swap("make count\n```", "make count"),
                swap("Design note A.", "<!--\n## Verification commands\n-->"), swap("Maybe.", "> ## Technical approach"),
                swap("Maybe.", "1. ## Technical approach"), swap("Maybe.", "Maybe.\u2028## Technical approach"),
                swap("Maybe.", "    ## Technical approach"), swap("Maybe.", "##Technical approach")),
            "spec_boundary_uncertain": (
                swap("Maybe.", "- a\nInternal\n---\nnotes"), swap("Maybe.", "<!--\n# Internal\n-->"), swap("Maybe.", "> a\nb\n===\nc"),
                swap("Maybe.", "Maybe.\rInternal"), swap("Design note A.", "NUL \0")),
            "spec_section_blank": (
                swap(_COMMANDS, "\n\n"), swap(_NON_GOALS, "\n### Only a heading\n"), swap(_NON_GOALS, "\n<!-- later -->\n"),
                swap(_COMMANDS, "\n```sh\n```\n"), swap(_NON_GOALS, "\n- \n"), swap("Design note A.\n\n```py\n# a comment\n```\n", "")),
            "spec_criterion_missing": (COUNT_SPEC.replace("- [ ] ", "- "), COUNT_SPEC.replace("- [ ] ", "    - [ ] ").replace(
                "#### Use", "\n#### Use"), swap("- [ ] Count is one.", "- [ ] ").replace("- [ ] `forge", "- `forge")),
            "spec_task_dag_missing": (swap("1. `count`", "1. count"), swap("1. `count`: Count (depends on: none)", "Soon.\n```\n1. `count`: x\n```"),
                                      swap("1. `count`: Count (depends on: none)", "Soon.\n\n<!--\n1. `count`: x\n-->")),
            "use_cases_missing": (swap("Expected:", "Then:"), swap("Count is one.", "Count & one.")),
        }
        for check, specs in cases.items():
            for spec in specs:
                with self.subTest(check=check, spec=spec):
                    self.assertEqual(_generate(spec), (None, [check]))
        with mock.patch.dict(sys.modules, {"markdown_it": None}):
            self.assertEqual(_generate(COUNT_SPEC), (None, ["use_cases_unverifiable"]))

    def test_only_the_exact_pair_agrees_and_private_material_never_does(self):
        def check(spec: Any, acceptance: Any) -> list[str]:
            lines = outputs.contract_failures(spec, acceptance, RUN / "holdout", NAMES)
            self.assertNotRegex("\n".join(lines), r"(?i)late-count|holdout|/w/|secret")
            return [line.partition(":")[0] for line in lines]

        spec = (COUNT_SPEC, "")
        self.assertEqual(check(spec, (COUNT_CONTRACT, "")), [])
        for text in (COUNT_CONTRACT.replace("one", "two"), COUNT_CONTRACT[:-1], COUNT_CONTRACT + "\n", "# Acceptance\n" + COUNT_CONTRACT,
                     COUNT_CONTRACT + COUNT_CONTRACT, COUNT_CONTRACT.replace("\n", "\r\n"), COUNT_CONTRACT.replace("- No export.\n", ""), COUNT_SPEC):
            self.assertEqual(check(spec, (text, "")), ["acceptance_differs"], text)
        self.assertEqual(check(spec, (None, "")), ["acceptance_missing"])
        self.assertEqual(check(spec, (None, "is blank")), ["acceptance_invalid"])
        self.assertEqual(check((None, ""), (COUNT_CONTRACT, "")), ["spec_missing"])
        self.assertEqual(check((None, "is not valid UTF-8"), (None, "")), ["spec_invalid", "acceptance_missing"])
        for leak in ("late-count.md", "unit-a/late-count.md", "holdout/secret.md", "hold\u200bout/secret.md"):
            noted = COUNT_SPEC.replace("Design note A.", f"See {leak}.")
            with self.subTest(leak=leak):
                self.assertIsNone(_generate(noted, NAMES)[0])
                self.assertTrue(check((noted, ""), (COUNT_CONTRACT, "")))
                self.assertEqual(check(spec, (f"{COUNT_CONTRACT}{leak}\n", "")), ["acceptance_references_private_material"])


class TestPrivateNames(unittest.TestCase):
    NAMES = (("s1.md", "empty"), ("unit-a", "dir"), ("unit-a/late-count.md", "file"))

    @contextlib.contextmanager
    def inventory(self) -> Iterator[Path]:
        def lowest_free() -> int:
            fd = os.open(os.devnull, os.O_RDONLY)
            os.close(fd)
            return fd

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run" / "holdout"
            (root / "unit-a").mkdir(parents=True)
            (root / "s1.md").touch()
            (root / "unit-a" / "late-count.md").write_text("Private steps.\n")
            (Path(tmp) / "empty").mkdir()
            free = lowest_free()
            yield root
            self.assertEqual(lowest_free(), free, "every descriptor is closed")

    def refused(self, root: Path) -> None:
        with self.assertRaises(OSError) as stop:
            run_files.private_names(root)
        self.assertNotIsInstance(stop.exception, FileNotFoundError)
        self.assertRegex(str(stop.exception), r"^the hidden scenario directory could not be read \([^/]+\)$")
        self.assertNotRegex(str(stop.exception), r"late-count|unit-a|s1|secret")

    def test_only_what_was_never_there_is_empty(self):
        with self.inventory() as root:
            self.assertEqual((run_files.private_names(root), run_files.scan_scenarios(root)), (self.NAMES, self.NAMES))
            for absent in (root / "unit-b", root.parent / "none", root.parent / "none" / "holdout"):
                self.assertEqual(run_files.private_names(absent), ())
            self.assertEqual(run_files.private_names(root.parents[1] / "empty"), ())
            (root.parents[1] / "linked").symlink_to(root.parent)
            self.refused(root.parents[1] / "linked" / "holdout")

    def test_an_opened_inventory_that_fails_or_moves_is_refused_never_empty_or_partial(self):
        def failing(error: OSError) -> Any:
            return lambda root: mock.Mock(side_effect=error)

        def gone(root: Path) -> Any:
            return lambda: root.rename(root.with_name("away"))

        def relinked(root: Path) -> Any:
            return lambda: (gone(root)(), root.symlink_to(root.parents[1] / "empty"))

        def replaced(root: Path) -> Any:
            return lambda: (gone(root)(), root.mkdir())

        for make in (failing(FileNotFoundError(2, "secret", "/secret")), failing(PermissionError(13, "secret", "/secret")),
                     gone, relinked, replaced):
            for at in range(1, 5):  # both directories, listed twice
                with self.subTest(make=make, at=at), self.inventory() as root:
                    with interrupted_listing(root, make(root), at) as seen:
                        self.refused(root)
                    self.assertGreaterEqual(len(seen), at)

    def test_a_changing_inventory_is_refused_or_whole(self):
        def swapped(root: Path) -> None:
            (root / "unit-a").rename(root.parent / "away")
            (root / "unit-a").symlink_to(root.parents[1] / "empty")

        def moved(root: Path) -> None:
            (root / "unit-a" / "late-count.md").rename(root / "late-count.md")

        for change in (swapped, moved, lambda root: (root / "s2.md").touch(), lambda root: (root / "s1.md").unlink()):
            for at in range(1, 5):
                with self.subTest(change=change, at=at), self.inventory() as root:
                    try:
                        with interrupted_listing(root, lambda change=change, root=root: change(root), at):
                            names = run_files.private_names(root)
                    except OSError:
                        continue
                    self.assertIn(names, (self.NAMES, run_files.scan_scenarios(root)))
        with self.inventory() as root:  # between its listing and its own opening
            real, opened = os.open, []

            def overtaken(path: Any, *args: Any, **kw: Any) -> int:
                if path == "unit-a":
                    swapped(root)
                    opened.append(path)
                return real(path, *args, **kw)

            with mock.patch.object(os, "open", overtaken), \
                    mock.patch.object(os, "supports_dir_fd", os.supports_dir_fd | {overtaken}), \
                    interrupted_listing(root.parents[1] / "empty", mock.Mock(side_effect=AssertionError("a link was followed"))):
                self.refused(root)
            self.assertEqual(opened, ["unit-a"], "swapped once, just before its own opening")


class TestContractCommand(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "secret-run"
        self.dir.mkdir()
        self.spec, self.acceptance = self.dir / "spec.md", self.dir / "acceptance.md"
        self.spec.write_bytes(COUNT_SPEC.encode())

    def run_command(self, action: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = COMMAND.main([action, str(self.dir)])
        text = out.getvalue() + err.getvalue()
        self.assertEqual((bool(err.getvalue()), "secret" in text), (code != 0, False), text)
        return code, text

    def state(self) -> dict[str, Any]:
        return {p.name: (p.lstat().st_mtime_ns, p.lstat().st_ino, p.read_bytes() if p.is_file() else None)
                for p in self.dir.rglob("*")}

    def refused(self, action: str, needle: str) -> None:
        before = self.state()
        code, text = self.run_command(action)
        self.assertEqual((code, needle in text), (1, True), text)
        self.assertEqual(self.state(), before, "a refusal writes nothing and leaves no partial file")

    def test_render_then_check_follow_every_edit(self):
        self.refused("check", "acceptance_missing")
        for _ in range(2):
            self.assertEqual(self.run_command("render")[0], 0)
            self.assertEqual(self.acceptance.read_bytes(), COUNT_CONTRACT.encode())
        before = self.state()
        self.assertEqual(self.run_command("check")[0], 0)
        self.assertEqual(self.state(), before)
        self.spec.write_text(COUNT_SPEC.replace("note A", "note B"))
        self.assertEqual(self.run_command("check")[0], 0)
        two = COUNT_SPEC.replace("is one", "is two")
        self.spec.write_text(two)
        self.refused("check", "acceptance_differs")
        self.assertEqual((self.run_command("render")[0], self.run_command("check")[0]), (0, 0))
        self.assertEqual(self.acceptance.read_text(), COUNT_CONTRACT.replace("is one", "is two"))
        self.assertEqual(self.spec.read_text(), two)
        self.assertEqual({p.name for p in self.dir.iterdir()}, {"spec.md", "acceptance.md"})
        self.acceptance.write_text(self.acceptance.read_text() + "- extra\n")
        self.refused("check", "acceptance_differs")

    def test_unsafe_or_unreadable_documents_are_refused_and_kept(self):
        self.acceptance.write_text("previous\n")
        big = COUNT_SPEC + "x" * run_files.DOCUMENT_MAX_BYTES
        for raw, needle in ((b"", "spec_missing"), (b" \n", "is blank"), (COUNT_SPEC.encode() + b"\xff", "not valid UTF-8"),
                            (COUNT_SPEC.encode() + b"\0", "NUL"), (big.encode(), "larger than 1 MiB"),
                            (COUNT_SPEC.replace(_COMMANDS, "\n").encode(), "spec_section_blank")):
            self.spec.write_bytes(raw)
            for action in ("render", "check"):
                with self.subTest(needle=needle, action=action):
                    self.refused(action, needle)
        target = self.dir.parent / "target.md"
        target.write_text(COUNT_SPEC)
        for make in (lambda p: p.symlink_to(target), os.mkfifo, os.mkdir):
            self.spec.unlink()
            make(self.spec)
            self.refused("render", "spec.md is not a readable regular file")
            if self.spec.is_dir() and not self.spec.is_symlink():
                self.spec.rmdir()
                self.spec.write_text(COUNT_SPEC)
        for make in (lambda p: p.symlink_to(target), os.mkfifo, os.mkdir):
            self.acceptance.unlink()
            make(self.acceptance)
            self.refused("render", "acceptance_unwritable")
            self.refused("check", "acceptance.md is not a readable regular file")
            if self.acceptance.is_dir() and not self.acceptance.is_symlink():
                self.acceptance.rmdir()
        self.assertEqual(target.read_text(), COUNT_SPEC)

    def test_a_failed_or_overtaken_write_keeps_the_previous_contract(self):
        self.acceptance.write_text("previous\n")
        for name in ("replace", "fsync"):
            with self.subTest(name), mock.patch.object(os, name, side_effect=OSError("/secret/disk")):
                self.refused("render", "acceptance_unwritable")
        files = COMMAND._load("foundation.run_files")
        real, reads = files.read_public_document, []

        def overtaken(directory: Path, name: str) -> Any:
            reads.append(name)
            return ("another writer's text", "") if len(reads) == 4 else real(directory, name)

        with mock.patch.object(files, "read_public_document", side_effect=overtaken):
            self.refused("render", "spec.md changed meanwhile")
        self.assertEqual(reads, ["spec.md", "acceptance.md", "spec.md", "spec.md"])

    def test_scenario_names_are_checked_without_reading_or_naming_them(self):
        private = self.dir / "holdout" / "unit-a"
        private.mkdir(parents=True)
        (private / "late-count.md").write_text("Private steps.\n")
        (private / "late-count.md").chmod(0)
        self.assertEqual(self.run_command("render")[0], 0)
        self.spec.write_text(COUNT_SPEC.replace("note A", "late-count.md"))
        for action in ("render", "check"):
            before = self.acceptance.read_bytes()
            code, text = self.run_command(action)
            self.assertEqual((code, "late-count" in text, self.acceptance.read_bytes()), (1, False, before))
        (private / "late-count.md").unlink()
        private.rmdir()
        private.parent.rmdir()
        private.parent.write_text("no directory")
        self.refused("check", "documents_unverifiable")

    def test_usage_errors_never_quote_the_arguments(self):
        for argv in ([], ["render"], ["publish", "/secret"], ["render", "/a", "/secret"], ["check", "--secret"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop:
                COMMAND.main(argv)
            self.assertEqual((stop.exception.code, "secret" in err.getvalue()), (2, False), argv)


def _set_body(card_id: str, body: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body, card_id))
        conn.commit()


def _render(directory: Path) -> int:
    with contextlib.redirect_stdout(io.StringIO()):
        return int(COMMAND.main(["render", str(directory)]))


def _render_command(body: str) -> str:
    [command] = re.findall(r"^```sh\n(.+define_outcomes\.py.+)\n```$", body, re.MULTILINE)
    return str(command)


def _claim(card_id: str) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kb.claim_task(conn, card_id) is not None


def _handoff(card_id: str) -> list[str]:
    """The failed checks of the worker's `kanban_complete` on ``card_id``, through the real hook; its whole refusal when it
    lists none (a gate that failed closed), so ``[]`` always means the hook let it through."""
    from factonio.entrypoints import agent_tools

    dg.clear_define_card_cache()
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
        out = agent_tools.completion_directive(None, "kanban_complete", {"summary": "spec written"})
    if out is None or out["action"] == "modify":  # an amendment's completion also names what it handed over
        return []
    return [line[2:].partition(":")[0] for line in out["message"].splitlines() if line.startswith("- ")] or [out["message"]]


class TestGeneratedContractOnCards(unittest.TestCase):
    """Real factory Cards, the real completion hook and the real plan review, on synthetic documents."""

    @contextlib.contextmanager
    def started(self) -> Iterator[tuple[Any, str]]:
        from tests import test_plan_review as plans

        self.addCleanup(dg.clear_define_card_cache)
        with plans._owner() as fx:
            card = fx.start()
            _claim(card)
            (fx.dir / "holdout").mkdir(exist_ok=True)
            (fx.dir / "holdout" / "s1.md").write_text("Given one, then one.\n")
            yield fx, card

    @staticmethod
    def body(card: str) -> str:
        from tests._repo_fixtures import _get_task

        return str(_get_task(card).body)

    def test_the_card_command_runs_from_an_unrelated_checkout(self):
        with self.started() as (fx, card), tempfile.TemporaryDirectory() as elsewhere:
            body = self.body(card)
            self.assertEqual(body.count(outputs.CONTRACT_STAMP), 1)
            self.assertNotIn("Also write", body)
            command = _render_command(body)
            self.assertTrue(command.startswith(f"{sys.executable} -B {PLUGIN_ROOT}/tools/define_outcomes.py render "), command)
            (Path(elsewhere) / "tools").mkdir()
            (Path(elsewhere) / "factonio.py").write_text("raise SystemExit('the target checkout was imported')\n")
            (fx.dir / "spec.md").write_text(COUNT_SPEC)
            self.assertEqual(_handoff(card), ["acceptance_missing"])
            done = subprocess.run(["sh", "-c", command], cwd=elsewhere, capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            self.assertEqual((fx.dir / "acceptance.md").read_text(), COUNT_CONTRACT)
            self.assertEqual(_handoff(card), [])

    def test_two_valid_documents_that_disagree_neither_complete_nor_become_reviewable(self):
        with self.started() as (fx, card):
            two = COUNT_CONTRACT.replace("is one", "is two")
            fx.write(COUNT_SPEC, two)
            self.assertEqual(dg.use_case_failures("acceptance.md", two), [], "each document is valid alone")
            before = {name: ((fx.dir / name).stat().st_mtime_ns, (fx.dir / name).read_text()) for name in ("spec.md", "acceptance.md")}
            self.assertEqual(_handoff(card), ["acceptance_differs"])
            fx.not_ready(self, "has not completed")
            self.assertEqual({name: ((fx.dir / name).stat().st_mtime_ns, (fx.dir / name).read_text()) for name in before}, before)
            fx.write(COUNT_SPEC, COUNT_CONTRACT)
            self.assertEqual((_handoff(card), fx.status()["state"]), ([], "auto"))
            version = fx.status()["version"]
            fx.write(COUNT_SPEC.replace("note A", "note B"), COUNT_CONTRACT)
            self.assertEqual(fx.status()["version"], version)
            self.assertEqual(_handoff(card), [])
            second = fx.status()["version"]
            self.assertNotIn(second, (None, version), "a submitted technical edit is another exact plan")
            (fx.dir / "spec.md").write_text(COUNT_SPEC.replace("one", "two"))
            self.assertEqual(_handoff(card), ["acceptance_differs"])
            self.assertEqual(fx.status()["version"], second)

    def test_a_declared_stamp_counts_in_label_position_only_and_must_be_canonical(self):
        stamp = outputs.CONTRACT_STAMP
        with self.started() as (fx, card):
            body = self.body(card)
            fx.write(COUNT_SPEC, COUNT_CONTRACT.replace("is one", "is two"))
            variants = [stamp.replace("Contract format", other) for other in (
                "Contract  format", "Contract\tformat", "contract Format", "Contract\u00a0format", "Contract_format")]
            variants += [stamp.replace("generated-v1", "generated-v2"), stamp.replace("`", ""), stamp.replace("- ", "-  "),
                         stamp.replace("- ", "* **"), f" {stamp}", stamp.replace(":", ""), stamp + stamp]
            variants += [stamp + other for other in variants[:6]]
            for variant in variants:
                with self.subTest(variant=variant):
                    _set_body(card, body.replace(stamp, variant))
                    with mock.patch.object(dg, "_read_text", side_effect=AssertionError("legacy read")), \
                            mock.patch.object(dg, "read_public_pair", side_effect=AssertionError("pair read")):
                        self.assertEqual(_handoff(card), ["contract_format_invalid"])
                    fx.not_ready(self, "has not completed")
            legacy = body.replace(stamp, "")
            missing = ["The plan could not be recorded. Define must generate its Acceptance Contract."]
            path = "- Repository: `acme/svc` (`/srv/Acceptance Contract format: x`)\n"
            for name, text, expected in (
                    ("unstamped", legacy, missing), ("prose", f"{legacy}\n{stamp}", missing),
                    ("value", re.sub(r"- Repository: .*\n", path, legacy), missing),
                    ("stamped with the label in a value", re.sub(r"- Repository: .*\n", path, body), ["acceptance_differs"]),
                    ("documents apart", body.replace("/acceptance.md`\n", "/other/acceptance.md`\n"), ["contract_format_invalid"])):
                with self.subTest(name):
                    _set_body(card, text)
                    self.assertEqual(_handoff(card), expected)

    def test_a_stamped_cards_documents_are_read_only_by_the_checked_reader(self):
        with self.started() as (fx, card), mock.patch.object(dg, "_read_text", side_effect=AssertionError("legacy read")) as legacy:
            target = fx.home / "target.md"
            target.write_text(COUNT_SPEC)
            fx.write(COUNT_SPEC, COUNT_CONTRACT)
            self.assertEqual(_handoff(card), [])
            for name, check in (("spec.md", "spec_invalid"), ("acceptance.md", "acceptance_invalid")):
                path = fx.dir / name
                good = path.read_bytes()
                for make in (lambda p: p.write_bytes(b"x" * (run_files.DOCUMENT_MAX_BYTES + 1)), lambda p: p.write_bytes(b"\xff"),
                             lambda p: p.symlink_to(target), os.mkfifo):
                    path.unlink()
                    make(path)
                    self.assertEqual(_handoff(card), [check])
                path.unlink()
                path.write_bytes(good)
            legacy.assert_not_called()

    def test_scenario_names_that_cannot_be_listed_refuse_completion_and_review(self):
        from tests._repo_fixtures import unstamp_define

        for policy, ready in (("auto", "auto"), ("ask", "awaiting")):
            with self.subTest(policy=policy), self.started() as (fx, card):
                fx.policy(policy)
                fx.write(COUNT_SPEC, COUNT_CONTRACT)
                self.assertEqual(_handoff(card), [])
                shown, private, away = fx.status(), fx.dir / "holdout", fx.dir / "away"
                self.assertEqual((shown["state"], fx.review()[0]), (ready, 0))
                private.rename(away)
                self.assertEqual(fx.status(), shown, "the review never required scenarios to exist")
                self.assertEqual(_handoff(card), ["scenarios_missing"])
                for make in (lambda p: p.write_text("Private steps.\n"), lambda p: p.symlink_to(fx.dir / "nowhere"), os.mkfifo,
                             lambda p, target=away: p.symlink_to(target)):  # a link to the healthy inventory is no inventory either
                    make(private)
                    with contextlib.redirect_stderr(io.StringIO()) as offline:
                        self.assertEqual(COMMAND.main(["check", str(fx.dir)]), 1)
                    self.assertIn("documents_unverifiable", offline.getvalue())
                    [refusal] = _handoff(card)
                    self.assertIn("define handoff gate failed closed: the hidden scenario directory could not be read", refusal)
                    self.assertNotIn(str(fx.home), refusal)
                    fx.not_ready(self, "cannot be shared safely")
                    self.assertNotRegex(fx.status()["next_step"] + fx.review()[2], r"(?i)holdout|Count is one|Private steps")
                    private.unlink()
                private.mkdir()
                for target in (away, fx.dir / "nowhere"):  # whatever a linked Unit directory points to
                    (private / "unit-a").symlink_to(target)
                    self.assertIn("could not be read", _handoff(card)[0])
                    fx.not_ready(self, "cannot be shared safely")
                    (private / "unit-a").unlink()
                private.rmdir()
                private.write_text("Private steps.\n")
                body = self.body(card)
                unstamp_define(card)
                fx.not_ready(self, "cannot be shared safely")
                self.assertEqual(_handoff(card), ["scenarios_missing"])
                _set_body(card, body)
                private.unlink()
                away.rename(private)
                self.assertEqual((fx.status(), _handoff(card)), (shown, []))

    def assert_listing_unavailable(self, fx):
        unread = fx.status()
        code, out, err = fx.review()
        self.assertEqual((unread["ok"], set(unread), code, out), (False, {"ok", "error"}, 1, ""))
        self.assertIn("the plan's state is unknown", unread["error"])
        self.assertNotRegex(unread["error"] + err, r"secret|s1\.md|Count is one")

    def test_an_interrupted_scenario_listing_refuses_until_it_is_whole_again(self):
        from tests._repo_fixtures import unstamp_define

        with self.started() as (fx, card):
            fx.write(COUNT_SPEC, COUNT_CONTRACT)
            self.assertEqual(_handoff(card), [])
            shown, private = fx.status(), fx.dir / "holdout"
            self.assertEqual((shown["state"], _handoff(card)), ("auto", []))
            for error in (FileNotFoundError(2, "gone", "/secret/s1.md"), PermissionError(13, "denied", "/secret/s1.md")):
                with self.subTest(error=error):
                    with interrupted_listing(private, mock.Mock(side_effect=error)), \
                            contextlib.redirect_stderr(io.StringIO()) as offline:
                        self.assertEqual(COMMAND.main(["check", str(fx.dir)]), 1)
                        [refusal] = _handoff(card)
                        self.assert_listing_unavailable(fx)
                        self.assertNotRegex(offline.getvalue() + refusal, r"secret|s1\.md")
                    self.assertIn("documents_unverifiable", offline.getvalue())
                    self.assertIn("define handoff gate failed closed: the hidden scenario directory could not be read", refusal)
                    self.assertEqual((fx.status(), _handoff(card)), (shown, []), "nothing but the read had failed")
            unstamp_define(card)
            self.assertEqual(fx.status(), shown)
            self.assertIn("must generate", _handoff(card)[0])
            with interrupted_listing(private, mock.Mock(side_effect=PermissionError(13, "denied", "/secret/s1.md"))):
                self.assert_listing_unavailable(fx)
                self.assertIn("define handoff gate failed closed", _handoff(card)[0])
                self.assertNotRegex(fx.review()[2], r"secret|s1\.md|Count is one")
            self.assertEqual(fx.status(), shown)

    def test_a_plan_revision_keeps_the_format_of_its_workstream(self):
        from tests._repo_fixtures import unstamp_define

        for older in (False, True):
            with self.subTest(older=older), self.started() as (fx, card):
                from tests._repo_fixtures import _complete
                fx.policy("ask")
                fx.write(COUNT_SPEC, COUNT_CONTRACT)
                self.assertEqual(_handoff(card), [])
                _complete(card, None)
                if older:
                    unstamp_define(card)
                sent = fx.request()
                self.assertTrue(sent["ok"], sent)
                revision, body = sent["revision_card_id"], self.body(sent["revision_card_id"])
                self.assertEqual((outputs.CONTRACT_STAMP in body, "Also write" in body), (True, False))
                _claim(revision)
                revised = COUNT_SPEC.replace("Design note A.", "Design note B.")
                fx.write(revised, COUNT_CONTRACT.replace("is one", "is two"))
                self.assertEqual(_handoff(revision), ["acceptance_differs"])
                fx.write(revised, COUNT_CONTRACT)
                self.assertEqual(_handoff(revision), [])
                os.utime(fx.dir / "acceptance.md", (1, 1))
                _complete(revision, None)
                shown = fx.status()
                self.assertEqual(shown["state"], "awaiting")
                self.assertEqual(_render(fx.dir), 0)
                self.assertEqual(fx.status(), shown, "file times cannot change the submitted version")

    def test_an_amendment_keeps_the_format_and_its_promise(self):
        from factonio.config.config import acceptance_file_path, holdout_dir_path, spec_file_path
        from factonio.verification import retry_assessment as ra
        from tests import test_retry_limit as limit

        self.addCleanup(dg.clear_define_card_cache)
        for stamp in (outputs.CONTRACT_STAMP, outputs.CONTRACT_STAMP.replace("v1", "v9"), ""):
            with self.subTest(stamp=stamp), isolated_hermes_home(stores=True) as home:
                limit._register(home, max_retries=1)
                tools = limit._tools()
                with mock.patch.multiple(limit, SPEC=COUNT_SPEC, ACCEPTANCE=COUNT_CONTRACT):
                    original = limit._define_card()
                original["body"] = original["body"].replace("- Mode:", f"{stamp}- Mode:")
                spec, acceptance = spec_file_path(limit.WS), acceptance_file_path(limit.WS)
                unit = holdout_dir_path(limit.WS) / "u1"
                unit.mkdir(exist_ok=True)
                (unit / "s2.md").write_text("Given one, then one.\n")
                spec.write_text(COUNT_SPEC)
                acceptance.write_text(COUNT_CONTRACT)
                with mock.patch.object(limit, "_define_card", return_value=original):
                    limit._decided(tools, "different_approach")
                made = limit._amend(tools, "approach")
                self.assertTrue(made["ok"], made)
                body = limit._cards()[made["task_id"]]["body"]
                self.assertEqual(ra.parse_promise_digest(body), ra.promise_digest(COUNT_SPEC))
                self.assertEqual(body.count(outputs.CONTRACT_STAMP), 1)
                _claim(made["task_id"])
                self.assertIn(f"- Hidden Holdout directory: `{unit}`\n", body)
                (holdout_dir_path(limit.WS) / "other").mkdir()
                (holdout_dir_path(limit.WS) / "other" / "late-count.md").write_text("Private.\n")
                two = COUNT_SPEC.replace("- Run: count", "- Run: recount")
                spec.write_text(two)
                self.assertEqual(_handoff(made["task_id"]), ["acceptance_differs"])
                done = subprocess.run(["sh", "-c", _render_command(body)], cwd=home, capture_output=True, timeout=60, check=False)
                self.assertEqual((done.returncode, _handoff(made["task_id"])), (0, []))
                spec.write_text(two.replace("note A", "late-count.md"))
                self.assertEqual(_handoff(made["task_id"]), ["spec_references_hidden_scenarios"], "another Unit's scenario")
                spec.write_text(two.replace("is one", "is two"))
                self.assertEqual(_render(spec.parent), 0)
                self.assertEqual(_handoff(made["task_id"]), ["promise_changed"], "agreement is not consent")

    def test_an_assigned_version_keeps_its_bytes_when_the_contract_is_generated_again(self):
        from factonio.orchestrator.run_documents import capture_contract

        with self.started() as (fx, _):
            fx.write(COUNT_SPEC, COUNT_CONTRACT)
            assigned, _ = capture_contract(fx.dir.name, COUNT_CONTRACT.encode(), fx.dir / "spec.md")
            (fx.dir / "spec.md").write_text(COUNT_SPEC.replace("is one", "is two"))
            self.assertEqual(_render(fx.dir), 0)
            self.assertEqual(assigned.path.read_text(), COUNT_CONTRACT)
            self.assertTrue(run_files.intact_version(fx.home, assigned.path))
            self.assertIn("is two", (fx.dir / "acceptance.md").read_text())


if __name__ == "__main__":
    unittest.main()
