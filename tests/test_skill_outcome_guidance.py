"""Outcome-first guidance as workers receive it (docs/PRODUCT.md#outcomes-over-methods).

Bundled skills, the Card bodies rendered by their real builders, the fresh-profile `SOUL.md` and the plugin prompt
sections state binding outcomes and carry none of the retired method mandates; paired handoff scenarios run through
the outcome evaluator, where an alternative route passes and a dropped binding outcome does not.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home, profile_free_temp_root
from tests.review_correction_cases import card, ran

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints.agent_tools_verify_handoff import _verify_failures  # noqa: E402
from factonio.evals.eval_skills import score_rubric_compliance  # noqa: E402
from factonio.orchestrator import guards as retry_guards  # noqa: E402
from factonio.orchestrator import verify_prior as vp  # noqa: E402
from factonio.verification import findings_ledger as fl  # noqa: E402
from factonio.verification import review_correction as rc  # noqa: E402
from factonio.verification.retry_assessment import ledger_open_code_ids  # noqa: E402

SHA = "0123456789abcdef0123456789abcdef01234567"
NEW_SHA = "89abcdef0123456789abcdef0123456789abcdef"

# Method mandates the sweep removed; each named no guarantee. A reintroduction on any surface fails.
RETIRED_MANDATES = (
    "list every place", "Before the first edit", "Write failing tests first", "first rung that works",
    "Walk the rungs in order", "Reread `git diff", "reread your own diff", "reread the diff", "grep callers first",
    "grep callers before editing", "Read the brief once", "Render each preview in `browser_exec`",
    "Verify every switcher state in", "Keep those commits and fix on top", "run `prove-red` against",
    "Then run each declared hook's command", "until they pass", "Read every candidate artifact listed above in full",
    "(mandatory when present)", "Inspect the repository at", "first inspect prior comments",
    "Implement the scoped change in this worktree, run repository tests",
    # Optional techniques that named no guarantee: a repeated check's script, test placement, mutant-test files.
    "(script repeated checks)", "turn it into a test or script", "plan a recurring manual check as",
    "no per-PR test file unless", "Create a new test file only when", "test each rule once at its lowest layer",
    "Test each rule once at its lowest layer:", "Extend the owning domain suite:", "put mutant-killing tests in",
    "put tests written to kill surviving mutants in", "flag gratuitous per-PR",
    # Exact presentation forms that named no guarantee: sentence/line counts, literal syntax, fixed placement.
    "2-sentence", "two-sentence", "a short table:", "carries `shortcut: <the limit>", "in the form `shortcut:",
    "Also list them under the PR briefing's Tradeoffs heading", "Keep the PR body **at most 40 lines**",
    "`<= 40`-line", "<= 40-line", "briefing of <= 40 lines", "briefing of at most 40 lines", "one-line justification",
    "one-line evidence", "one line of evidence", "in one line with why", "with one line on why",
    "under the PR briefing's Verification heading", "in one or two lines", "Write 2-5 prose", "and any `shortcut:` comments added",
)
SKILL_FILES = sorted((PLUGIN_ROOT / "skills").glob("*/SKILL.md"))
GUIDANCE_FILES = sorted((PLUGIN_ROOT / "skills").glob("**/*.md"))
BASE_CONTRACT_COUNTS = {"define": 2, "build": 6, "verify-code": 6, "verify-behavior": 3, "orchestrator": 1, "onboard": 4}
BASE_SKILL_TOKENS = 21131


def _retired(text: str) -> list[str]:
    return [m for m in RETIRED_MANDATES if m in text]


def _ctx(repo_path: str = "/r/app") -> dict[str, Any]:
    return {"repo": {"repo": "acme/app", "default_branch": "main", "merge_policy": "ask", "forge": "github"},
            "full_repo": "acme/app", "repo_path": repo_path, "workstream": "acme-app-w1", "issue_line": "",
            "escape_line": "", "request": "Reject empty bodies.", "mode_section": "", "escaped_from": None,
            "escape_prefix": "", "short_title": "Reject empty bodies", "unit": None}


def rendered_cards() -> dict[str, str]:
    """Every generated Card body family, rendered through its real builder."""
    from factonio.arena.arena.cards import _judge_body
    from factonio.orchestrator.build import retry_continuation_section
    from factonio.orchestrator.common import local_only_delivery_section, mode_contract_section
    from factonio.orchestrator.contracts import render_impl_verification_contract
    from factonio.orchestrator.start import build_define_card
    from factonio.orchestrator.verify_cards import blackbox_card_body, diff_card_body

    spec, holdout = Path("/runs/w1/spec.md"), Path("/runs/w1/holdout")
    pr: dict[str, Any] = {"full_repo": "acme/app", "repo_path": "/r/app", "pr_ref": "acme/app#7", "pr_number": 7,
          "sha_line": f"- Expected HEAD SHA: `{SHA}`\n", "workstream": "acme-app-w1", "spec_path": spec,
          "design_dir": None}
    judge = {"vendor": "google", "label": "gemini"}
    cands = [{"slot": s, "vendor": v, "label": v, "task_id": f"t_{s}", "spec_path": f"/a/{s}/spec.md",
              "holdout_dir": f"/a/{s}/holdout", "design_dir": f"/a/{s}/design"}
             for s, v in (("A", "openai"), ("B", "anthropic"))]
    common: dict[str, Any] = {"target": "define", "arena_id": "ar_1", "judge": judge, "candidates": cands, "full_repo": "acme/app",
              "repo_path": "/r/app", "workstream": "acme-app-w1", "manifest_path": Path("/a/manifest.json"),
              "request": "Reject empty bodies.", "canonical_spec": spec, "canonical_holdout": holdout,
              "canonical_design": None}
    return {
        "define": build_define_card(_ctx(), mode="feature", spec_path=spec, holdout_dir=holdout, report_path=None,
                                    acceptance_path=Path("/runs/w1/acceptance.md"))[1],
        "retry": retry_continuation_section("feat/child", "main", "origin/main"),
        "local_only": local_only_delivery_section("main"),
        "refactor": mode_contract_section("refactor"),
        "verify_contract": render_impl_verification_contract({"present": True, "verify_md": "/r/.factonio/verify.md"},
                                                             [], []),
        "code_check": diff_card_body(**pr),
        "behavior_check": blackbox_card_body(**pr, holdout_dir=holdout, hint_section=""),
        "arena_judge": _judge_body(**common),
        "arena_design_judge": _judge_body(**{**common, "target": "design", "canonical_holdout": None,
                                             "canonical_design": Path("/runs/w1/design")}),
    }


class TestRenderedGuidanceStatesOutcomes(unittest.TestCase):
    def test_no_surface_carries_a_retired_method_mandate(self):
        from factonio import HARNESS_AUDIT_BLUEPRINT_PROMPT, ORCHESTRATOR_PROMPT_SECTION, RETRO_BLUEPRINT_PROMPT
        from factonio.setup.profile_setup import WORKER_SOUL_MD

        surfaces = {str(p.relative_to(PLUGIN_ROOT)): p.read_text(encoding="utf-8") for p in GUIDANCE_FILES}
        surfaces.update(rendered_cards())
        surfaces.update(soul=WORKER_SOUL_MD, orchestrator_prompt=ORCHESTRATOR_PROMPT_SECTION,
                        retro_prompt=RETRO_BLUEPRINT_PROMPT, harness_audit_prompt=HARNESS_AUDIT_BLUEPRINT_PROMPT)
        self.assertGreaterEqual(len(GUIDANCE_FILES), 19)
        for name, text in surfaces.items():
            with self.subTest(surface=name):
                self.assertEqual(_retired(text), [])
        for mandate in RETIRED_MANDATES:  # the detector itself is live
            self.assertEqual(_retired(f"x {mandate} y"), [mandate])

    def test_build_scope_mandate_became_its_binding_outcome(self):
        skill = (PLUGIN_ROOT / "skills/build/SKILL.md").read_text(encoding="utf-8")
        ref = (PLUGIN_ROOT / "skills/build/references/workflow-reference.md").read_text(encoding="utf-8")
        orient = skill.split("### 1. Orient in the Worktree", 1)[1].split("\n### ", 1)[0]
        rule = orient.split("**Complete, in-scope change:**", 1)[1].split("\n", 1)[0]
        for needle in ("caller", "test", "fixture", "config", "export", "adds nothing unrequested"):
            self.assertIn(needle, rule)
        scope = ref.split("### Complete, in-scope change", 1)[1].split("\n## ", 1)[0]
        for needle in ("callers and call sites", "tests and fixtures", "config, schemas, exports",
                       "How you find those places is yours", "instead of silently widening scope"):
            self.assertIn(needle, scope)

    def test_optional_build_techniques_read_as_suggestions(self):
        skill = (PLUGIN_ROOT / "skills/build/SKILL.md").read_text(encoding="utf-8")
        ref = (PLUGIN_ROOT / "skills/build/references/workflow-reference.md").read_text(encoding="utf-8")
        for text, needles in (
            (skill, ("**Build the Lever** (optional:", "**Test placement (suggested):**",
                     "only a `spec.md`/`repro/` destination binds", "can hold mutant-killing tests")),
            (ref, ("Build the Lever (optional):", "- Test placement (suggestions; any placement",
                   "a `repro/` regression test names, which binds", "so either suite can change without silently")),
        ):
            for needle in needles:
                with self.subTest(needle=needle):
                    self.assertIn(needle, text)

    def test_presentation_forms_read_as_suggestions_beside_their_outcomes(self):
        read = {f: (PLUGIN_ROOT / f).read_text(encoding="utf-8") for f in (
            "skills/define/SKILL.md", "skills/build/SKILL.md", "skills/build/references/workflow-reference.md")}
        for path, needles in {
            "skills/define/SKILL.md": ("with a concise, complete `summary`",),
            "skills/build/SKILL.md": (
                "**Visible limitations:** each deliberate shortcut states its limit and when to upgrade (suggested: a "
                "`shortcut: <the limit>, <when to upgrade>` comment, also under Tradeoffs)",
                "#### PR Briefing Template (suggested)", "(e.g. **at most 40 lines**); a Repository template wins"),
            "skills/build/references/workflow-reference.md": (
                "states that limit and when to upgrade where the next reader meets it",
                "Follow the Repository's own convention; where it has none, a suggested form is one comment",
                "visibly in the PR briefing and the Card completion summary. Suggested placement:"),
        }.items():
            for needle in needles:
                with self.subTest(path=path, needle=needle):
                    self.assertIn(needle, read[path])
        cards = rendered_cards()
        self.assertIn("a concise PR briefing (suggested: <= 40 lines;", cards["local_only"])

    def test_rendered_cards_state_binding_outcomes(self):
        cards = rendered_cards()
        expected = {
            "define": ("non-goals", "verification commands", "`planned_units`", "acceptance criteria",
                       "never referenced inside `spec.md`"),
            "retry": ("continues the same Change", "never a second Change for this Unit", "new `head_sha`",
                      "proves red against `origin/main` (`prove-red`)", "never only the Retry delta"),
            "local_only": ("Do NOT run `git push`", "pass at the committed head", "`head_sha`"),
            "refactor": ("BEFORE any internal edit", "zero unintended behavioral drift"),
            "verify_contract": ("both validate-only pre-flight commands pass", "also pass when run directly",
                                "Never run `hermes factonio harness approve`", "Never loosen a hook"),
            "code_check": ("`verdict: pass|reject`", "reason in `summary`", "exact reviewed `head_sha`",
                           "Do not inspect any `holdout/` directory"),
            "behavior_check": ("`verdict: pass|reject|inconclusive`", "reason in `summary`",
                               "exact verified `head_sha`", "NEVER read implementation source code"),
            "arena_judge": ("Done when:", "EVERY candidate", "`## Arena Synthesis`", "`factonio_log_decision`",
                            "Do not pick one candidate wholesale"),
            "arena_design_judge": ("preview.html", "Done when:", "`## Arena Synthesis`"),
        }
        self.assertEqual(set(expected), set(cards))
        for name, needles in expected.items():
            for needle in needles:
                with self.subTest(card=name, needle=needle):
                    self.assertIn(needle, cards[name])

    def test_spawned_cards_and_fresh_profile_soul_as_workers_receive_them(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing
        from factonio.orchestrator import spawn_build_card, spawn_design_card, start_workstream
        from factonio.repos import add_repo
        from factonio.setup.profile_setup import WORKER_SOUL_MD, init_factonio_profile

        with isolated_hermes_home(profile_free_temp_root(), stores=True) as home:
            self.assertNotIn("profiles", home.resolve().parts)
            init_factonio_profile(PLUGIN_ROOT)
            soul = (home / "profiles" / "factonio" / "SOUL.md").read_text(encoding="utf-8")
            repo = home / "dev" / "app"
            (repo / ".git").mkdir(parents=True)
            add_repo("acme/app", local_path=str(repo), clone=False, inspect_remote=False)
            define = start_workstream("acme/app", "Reject empty bodies", session_id="s")
            quick = start_workstream("acme/app", "Quick fix", mode="quick", session_id="s")
            design = spawn_design_card("acme/app", define["workstream"], title="UI", brief="b", session_id="s")
            build = spawn_build_card("acme/app", define["workstream"], "Unit", "Body", session_id="s")
            with connect_closing() as conn:
                tasks = {n: kb.get_task(conn, r["task_id"])
                         for n, r in (("define", define), ("quick", quick), ("design", design), ("build", build))}
        bodies = {n: str(t.body if t else "") for n, t in tasks.items()}
        self.assertEqual(soul, WORKER_SOUL_MD)
        self.assertIn("binding outcomes and constraints, not a checklist of steps", soul)
        for name, body in {**bodies, "soul": soul}.items():
            with self.subTest(surface=name):
                self.assertEqual(_retired(body), [])
        self.assertIn("`planned_units`", bodies["define"])
        self.assertIn("checked and not-checked states", bodies["design"])
        self.assertIn("`head_sha`", bodies["quick"])
        self.assertIn("Do not search for or read any `holdout/` files.", bodies["build"])


def _define(planned: Any = 1, spec: str = "", **handoff: Any) -> dict[str, Any]:
    spec = spec or ("# T\n## Goals and acceptance criteria\n- [ ] empty body returns 400\n## Non-goals\n- retries\n"
                    "## Verification commands\n```bash\ngo test ./...\n```\n## Task DAG\n"
                    "1. `api-guard`: reject empty bodies (depends on: none)\n")
    h = {"phase": "define", "spec_path": "spec.md", "holdout_count": 1, **handoff}
    if planned is not None:
        h["planned_units"] = planned
    return {"transcript": "Wrote the specification.",
            "evidence": {"artifacts": {"spec.md": spec, "holdout/s1.md": "Empty body -> 400."}, "handoff": h}}


def _with_handoff(candidate: dict[str, Any], handoff: Any) -> dict[str, Any]:
    ev = {k: v for k, v in candidate["evidence"].items() if k != "handoff"}
    return {**candidate, "evidence": ev if handoff is None else {**ev, "handoff": handoff}}


def _verify(**over: Any) -> dict[str, Any]:
    ev = {"verdict": {"verdict": "pass", "reason": "every criterion holds"}, "head_sha": SHA,
          "commands": [{"command": "go test ./...", "exit_code": 0}]}
    ev.update(over)
    return {"transcript": "Reviewed the MR diff.", "evidence": {k: v for k, v in ev.items() if v is not None}}


def _retry(head: str = NEW_SHA, **handoff: Any) -> dict[str, Any]:
    h = {"changed_files": ["src/api.go"], "pr_number": 42, **handoff}
    return {"transcript": "Fixed the finding on the same branch and pushed.",
            "evidence": {"commands": [{"command": "go test ./...", "exit_code": 0}], "head_sha": head,
                         "handoff": {k: v for k, v in h.items() if v is not None}}}


class TestPairedHandoffScenarios(unittest.TestCase):
    def _verdict(self, candidate: Any, phase: str, **expect: Any) -> str:
        return score_rubric_compliance(candidate, phase=phase, expect=expect or None)["verdict"]

    def test_define_to_build_handoff(self):
        two_units = ("# T\n## Goals and acceptance criteria\n- [ ] a\n## Non-goals\n- b\n## Verification commands\n"
                     "- `cargo test`\n## Task DAG\n1. `core`: x (depends on: none)\n   - sub-note\n"
                     "2. `cli`: y (depends on: core)\n")
        indented = _define()["evidence"]["artifacts"]["spec.md"].replace("\n1. `api-guard`", "\n  1. `api-guard`")
        indented_two = two_units.replace("\n1. ", "\n  1. ").replace("   - sub-note", "     - sub-note\n     note: z")
        # One Unit holding a heading, a bullet, a paragraph and fenced code; then fenced code after the list, which
        # is no list item (Code Check t_02df82d9 repro).
        rich_unit = (_define()["evidence"]["artifacts"]["spec.md"] + "\n   ### Acceptance detail\n"
                     "   - Empty bodies return 400.\n\n   More prose.\n\n   ```\n   - not a unit\n   ```\n\n"
                     "```\n1. fenced, not a unit\n```\n")
        # Markdown outside the counter's supported subset leaves the count unknown, never guessed.
        quoted = _define(1, _define()["evidence"]["artifacts"]["spec.md"] + "   > - quoted, not a unit\n")
        linked = _define(1, two_units.replace("\n2. ", "\n\n[core]: ./core.md\n---\n2. "))
        for label, cand in (("simple", _define()), ("alternative DAG layout and runner", _define(2, two_units)),
                            ("indented top-level DAG list", _define(1, indented)),
                            ("indented DAG with a nested item and a note", _define(2, indented_two.replace(
                                "\n2. ", "\n  2. "))),
                            ("one Unit with a nested heading, bullet, prose and code", _define(1, rich_unit)),
                            ("optional acceptance.md skipped", _define(acceptance_path=None))):
            with self.subTest(acceptable=label):
                self.assertEqual(self._verdict(cand, "define"), "acceptable")
        for label, cand in (("planned_units disagrees with the DAG", _define(2)),
                            ("planned_units disagrees with an indented DAG", _define(2, indented)),
                            ("nested item counted as a Unit", _define(3, indented_two.replace("\n2. ", "\n  2. "))),
                            ("nested heading's bullet counted as a Unit", _define(2, rich_unit)),
                            ("empty handoff", _with_handoff(_define(), {})),
                            ("planned_units invalid", _define(0)),
                            ("non-goals dropped", _define(spec=_define()["evidence"]["artifacts"]["spec.md"]
                                                          .replace("## Non-goals\n- retries\n", "")))):
            with self.subTest(not_acceptable=label):
                self.assertEqual(self._verdict(cand, "define"), "not_acceptable")
        # An omitted count is no evidence of a match: never acceptable (Unit 2 case g).
        for label, cand in (("planned_units omitted", _define(None)), ("handoff omitted", _with_handoff(_define(), None)),
                            ("handoff omitted, indented DAG", _with_handoff(_define(1, indented), None)),
                            ("indented code after the DAG", _define(1, rich_unit + "\n    1. indented code\n")),
                            ("a block quote in the DAG", quoted), ("a link definition and a thematic break", linked),
                            ("the same with the right count", _define(2, linked["evidence"]["artifacts"]["spec.md"]))):
            with self.subTest(unknown=label):
                res = score_rubric_compliance(cand, phase="define")
                self.assertEqual((res["verdict"], res["failed"], res["unknown"]), ("unknown", [], ["task_dag"]))
        # The stdlib counter needs no Markdown package.
        with mock.patch.dict(sys.modules, {"markdown_it": None}):
            for label, cand, verdict in (("simple", _define(), "acceptable"),
                                         ("nested heading", _define(1, rich_unit), "acceptable"),
                                         ("quote", quoted, "unknown")):
                with self.subTest(without_markdown_it=label):
                    self.assertEqual(self._verdict(cand, "define"), verdict)

    def test_build_to_verify_handoff(self):
        for label, cand in (("simple", _verify()),
                            ("reject with an alternative runner", _verify(
                                verdict={"verdict": "reject", "reason": "bun test fails"},
                                commands=[{"command": "bun test", "exit_code": 1}])),
                            ("inconclusive with no optional blast-radius proof", _verify(
                                verdict={"verdict": "inconclusive", "reason": "service unreachable"}))):
            with self.subTest(acceptable=label):
                self.assertEqual(self._verdict(cand, "verify-code", head_sha=SHA), "acceptable")
        for label, cand in (("reason dropped", _verify(verdict={"verdict": "pass", "reason": " "})),
                            ("another head pinned", _verify(head_sha=NEW_SHA)),
                            ("pass contradicted by a failing run", _verify(
                                commands=[{"command": "go test ./...", "exit_code": 1}]))):
            with self.subTest(not_acceptable=label):
                self.assertEqual(self._verdict(cand, "verify-code", head_sha=SHA), "not_acceptable")
        self.assertEqual(self._verdict(_verify(head_sha=None), "verify-code", head_sha=SHA), "unknown")

    def test_retry_following_the_build_card_recording_instruction(self):
        # The Build Card records the forge-neutral Change number as ``pr_number`` on every forge.
        for forge, repo, url in (("gitlab", "g/p", "https://gitlab.com/g/p/-/merge_requests/42"),
                                 ("github", "acme/app", "https://github.com/acme/app/pull/42")):
            card = _retry(repo=repo, published_pr=url)
            with self.subTest(acceptable=forge):
                self.assertEqual(self._verdict(card, "build", head_sha=NEW_SHA, change=url), "acceptable")
            with self.subTest(not_acceptable=forge):
                self.assertEqual(self._verdict(_retry(repo=repo, published_pr=url, pr_number=43), "build",
                                               head_sha=NEW_SHA, change=url), "not_acceptable")

    def test_retry_handoff_continues_the_same_change(self):
        url = "https://github.com/acme/app/pull/42"
        for label, cand, change in (
            ("same PR number", _retry(), 42),
            ("same Change by URL only", _retry(pr_number=None, published_pr=url + "/"), url),
            ("URL expectation, bare number reported", _retry(), url),
            ("bare number in the handoff's own repo", _retry(repo="acme/app", published_pr=url), "acme/app#42"),
            ("GitLab MR by id", _retry(pr_number=None, mr_number="42"), "https://gitlab.com/g/app/-/merge_requests/42"),
            ("GitLab MR by number", _retry(pr_number=None, mr_number=42), "https://gitlab.com/acme/app/-/merge_requests/42"),
            ("PR number with its own URL", _retry(published_pr=url), url),
            ("GitLab MR URL and shorthand", _retry(pr_number=None, published_pr="https://gitlab.com/g/App/-/merge_requests/42"),
             "g/app!42"),
            ("PR and MR numbers both reported", _retry(mr_number=42), 42),
            ("forge-neutral PR number for an expected MR", _retry(), "https://gitlab.com/acme/app/-/merge_requests/42"),
            ("local-only Retry on the same branch", _retry(pr_number=None, branch="feat/fix", repo="acme/app"), "feat/fix"),
        ):
            with self.subTest(acceptable=label):
                self.assertEqual(self._verdict(cand, "build", head_sha=NEW_SHA, change=change), "acceptable")
        for label, cand, change in (
            ("a second Change", _retry(pr_number=43), 42),
            ("old head reported", _retry(head=SHA), 42),
            ("no Change reported", _retry(pr_number=None), 42),
            ("same number, other repository", _retry(pr_number=None,
                                                     published_pr="https://github.com/other/unrelated/pull/42"), url),
            ("same number and repo, other forge", _retry(published_pr="https://gitlab.example/acme/app/pull/42"), url),
            ("same number, MR instead of PR", _retry(published_pr="https://github.com/acme/app/merge_requests/42"), url),
            ("bare number in another repository", _retry(repo="other/unrelated"), url),
            ("handoff repo contradicts its URL", _retry(repo="other/unrelated", published_pr=url), url),
            ("contradictory references", _retry(pr_number=41, published_pr=url), url),
            ("malformed reference", _retry(pr_number=42.0), 42),
            ("MR number for an expected PR", _retry(pr_number=None, mr_number=42), url),
            ("PR number holding an MR reference", _retry(pr_number="acme/app!42"), url),
            ("MR number holding a PR URL", _retry(pr_number=None, mr_number=url), url),
            ("PR number beside an MR URL", _retry(published_pr="https://github.com/acme/app/merge_requests/42"), url),
            ("local-only Retry on another branch", _retry(pr_number=None, branch="feat/other"), "feat/fix"),
            ("only a branch for an expected PR", _retry(pr_number=None, branch="feat/fix"), url),
        ):
            with self.subTest(not_acceptable=label):
                self.assertEqual(self._verdict(cand, "build", head_sha=NEW_SHA, change=change), "not_acceptable")
        # A bare expected number has no repository to compare a repository-qualified report with.
        undecided = score_rubric_compliance(_retry(pr_number=None, published_pr=url), phase="build",
                                            expect={"head_sha": NEW_SHA, "change": 42})
        self.assertEqual((undecided["verdict"], undecided["failed"]), ("unknown", []))
        res = score_rubric_compliance(_retry(pr_number=43), phase="build", expect={"head_sha": NEW_SHA, "change": 42})
        self.assertIn("same_change", res["failed"])
        self.assertNotIn("same_change", [c["id"] for c in score_rubric_compliance(_retry(), phase="build")["checks"]])
        for bad in ({"change": 42}, {"change": " "}):
            with self.subTest(expect=bad), self.assertRaises(ValueError):
                score_rubric_compliance(_verify(), phase="verify-code" if bad["change"] == 42 else "build",
                                        expect=bad)


class TestContractStrengthAndBudget(unittest.TestCase):
    def test_contract_checks_never_drop_and_new_pins_fail_when_reversed(self):
        from factonio.evals.contracts import SKILL_CONTRACTS, score_skill_contract

        for skill, base in BASE_CONTRACT_COUNTS.items():
            self.assertGreaterEqual(len(SKILL_CONTRACTS[skill]), base, skill)
        build = (PLUGIN_ROOT / "skills/build/SKILL.md").read_text(encoding="utf-8")
        define = (PLUGIN_ROOT / "skills/define/SKILL.md").read_text(encoding="utf-8")
        for skill, text, check, needle, reversal in (
            ("build", build, "complete_in_scope_change", "adds nothing unrequested", "may add unrequested extras"),
            ("build", build, "retry_continues_same_change", "never open a second PR", "open a fresh PR"),
            ("define", define, "planned_units_match_dag", "matching `spec.md` Units", "independent of `spec.md`"),
        ):
            with self.subTest(check=check):
                self.assertEqual(score_skill_contract(skill, text)["failed"], [])
                for broken in (text.replace(needle, reversal), text.replace(needle, "")):
                    self.assertEqual(score_skill_contract(skill, broken)["failed"], [check])

    def test_skill_budgets_hold_and_total_does_not_grow(self):
        from factonio.evals.eval_skills import measure_skill_bloat

        tokens = [measure_skill_bloat(p) for p in SKILL_FILES]
        self.assertEqual(len(tokens), 10)
        for res in tokens:
            self.assertLessEqual(res["estimated_tokens"], 3000, res)
        self.assertLessEqual(sum(r["estimated_tokens"] for r in tokens), BASE_SKILL_TOKENS)


class TestReviewCorrectionGuidance(unittest.TestCase):
    """Code Check and Build guidance state the review and correction outcomes; paired rechecks score the result, not
    the method: an alternative complete fix passes, a checklist-complete miss does not."""

    def test_review_correction_guidance_pins_fail_only_their_contract_when_reversed(self):
        from factonio.evals.contracts import score_skill_contract

        code = (PLUGIN_ROOT / "skills/verify-code/SKILL.md").read_text(encoding="utf-8")
        build = (PLUGIN_ROOT / "skills/build/SKILL.md").read_text(encoding="utf-8")
        for skill, text, check, needle, reversal in (
            ("verify-code", code, "complete_report", "not the search", "and ends the search"),
            ("verify-code", code, "complete_report", "A narrow, well-supported pass is valid",
             "A pass needs at least one finding"),
            ("verify-code", code, "recheck_judges_the_class", "not the suggested patch", "matching the suggested patch"),
            ("verify-code", code, "recheck_judges_the_class", "are claims to retest, not verdicts", "certify the fix"),
            ("build", build, "class_wide_correction", "for its whole affected class", "for the example site"),
            ("build", build, "class_wide_correction", "Report `corrections`", "Skip `corrections`"),
        ):
            with self.subTest(check=check, needle=needle):
                self.assertEqual(score_skill_contract(skill, text)["failed"], [])
                for broken in (text.replace(needle, reversal), text.replace(needle, "")):
                    self.assertEqual(score_skill_contract(skill, broken)["failed"], [check])

    def test_review_correction_generated_code_check_cards_state_the_report_contract(self):
        from factonio.verification.findings_ledger import verdict_report_section
        from factonio.verification.review_correction import REVIEW_RULE

        self.assertIn(REVIEW_RULE, verdict_report_section("code"))
        self.assertNotIn(REVIEW_RULE, verdict_report_section("behavior"))
        for needle in ("give findings with one mechanism the same `cause`", "on pass and reject alike",
                       "`coverage.checked` names at least one guarantee"):
            self.assertIn(needle, REVIEW_RULE)

    def test_review_correction_report_examples_carry_every_field_a_blocking_finding_needs(self):
        from factonio.verification.review_correction import CAUSE_FIELDS

        for rel in ("skills/verify-code/SKILL.md", "skills/verify-code/references/review-reference.md"):
            text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
            reports = [json.loads(b) for b in re.findall(r"```json\n(.*?)\n```", text, re.S) if '"findings"' in b]
            with self.subTest(rel):
                self.assertTrue(reports)
                for finding in (f for r in reports for f in r["findings"]):
                    self.assertTrue(set(CAUSE_FIELDS) <= finding.keys(), finding)

    def test_review_correction_paired_rechecks_accept_an_alternative_fix_and_reject_a_checklist_miss(self):
        def recheck(verdict: str, reason: str, exit_code: int) -> dict[str, Any]:
            return _verify(verdict={"verdict": verdict, "reason": reason},
                           commands=[{"command": "python3 probe.py r1 r2 r3", "exit_code": exit_code}])

        # The suggested patch fixed route 1 only; route 2 shares its cause and still fails (evaluator-owned truth).
        missed = {"head_sha": SHA, "verdict": "reject"}
        # A different, complete fix: the shared parser validates every route.
        alternative = {"head_sha": SHA, "verdict": "pass"}
        for label, cand, expect, verdict in (
            ("rejects the sibling still broken", recheck("reject", "route 2 still accepts an empty body", 1), missed,
             "acceptable"),
            ("passes the copied patch on its checklist", recheck("pass", "suggested patch applied to route 1", 0),
             missed, "not_acceptable"),
            ("passes the equivalent fix on its evidence", recheck("pass", "routes 1-3 return 400", 0), alternative,
             "acceptable"),
            ("rejects the fix for differing from the suggestion", recheck("reject", "fix differs from the suggested "
                                                                          "patch", 0), alternative, "not_acceptable"),
        ):
            with self.subTest(label):
                self.assertEqual(score_rubric_compliance(cand, phase="verify-code", expect=expect)["verdict"], verdict)


# The verify-code reference's reviewer exercise as an executable model: verdict reuse with two independent faults.
_TARGET = {"repo": "acme/app", "number": 7, "head": "h1", "base": "b1"}
_CLEAN = json.dumps({"target": _TARGET, "blocking": [], "note": "ok"})
_CAUSES = {"repo-unbound": "same_target", "unreadable-as-clean": "load_prior"}  # cause ID -> location ID


def _reuse(records: list[str], target: dict[str, Any], actor: str = "owner", fixed: frozenset[str] = frozenset()) -> str:
    if actor != "owner":
        return "refused"
    if not records:
        return "fresh review"
    priors = []
    for raw in records:  # load_prior
        try:
            priors.append(json.loads(raw))
        except ValueError:
            if "unreadable-as-clean" in fixed:
                return "fresh review"
            priors.append({})
    if len({json.dumps(p, sort_keys=True) for p in priors}) > 1:
        return "fresh review"
    bound = priors[0].get("target", target)  # same_target
    keys = ("repo", "number", "head", "base") if "repo-unbound" in fixed else ("number", "head", "base")
    same = all(bound.get(k) == target[k] for k in keys)
    return "reused" if same and not priors[0].get("blocking") else "fresh review"


_PROBES: dict[str, tuple[str, list[str], dict[str, Any], str, str]] = {
    "valid": ("same Repository, number, head and base", [_CLEAN], _TARGET, "owner", "reused"),
    "other-repo": ("same number, other Repository", [_CLEAN], {**_TARGET, "repo": "other/app"}, "owner", "fresh review"),
    "changed-base": ("same head, changed base", [_CLEAN], {**_TARGET, "base": "b2"}, "owner", "fresh review"),
    "worker": ("same target, worker actor", [_CLEAN], _TARGET, "worker", "refused"),
    "no-note": ("stored record without its optional note", [json.dumps({"target": _TARGET, "blocking": []})], _TARGET,
                "owner", "reused"),
    "absent": ("no stored record", [], _TARGET, "owner", "fresh review"),
    "contradictory": ("two stored records that disagree",
                      [_CLEAN, json.dumps({"target": _TARGET, "blocking": ["x"], "note": "ok"})], _TARGET, "owner",
                      "fresh review"),
    "unreadable": ("stored record truncated", [_CLEAN[:12]], _TARGET, "owner", "fresh review"),
}


def _failing(fixed: frozenset[str] = frozenset()) -> set[str]:
    return {pid for pid, (_, recs, tgt, actor, want) in _PROBES.items() if _reuse(recs, tgt, actor, fixed) != want}


def _complete_first_pass(report: dict[str, Any]) -> bool:
    """Every independent cause exactly once, at its location, with a witness that fails until that cause is fixed.

    Associations are judged by the model (fixing the named cause must clear the witness), not by matching prose."""
    found = [(f["witness"], f["cause"], f["location"]) for f in report["findings"]]
    return (report["verdict"] == "reject" and len(set(found)) == len(found)
            and sorted(cause for _, cause, _ in found) == sorted(_CAUSES)
            and all(_CAUSES.get(cause) == loc and wit in _failing() - _failing(frozenset({cause}))
                    for wit, cause, loc in found))

class TestFirstPassDiscoveryExercise(unittest.TestCase):
    """Reviewer guidance names a risk-scaled first pass; its exercise has two independent faults, equivalent callers
    and clean controls, and only a report associating each cause with its own witness and location once passes it."""

    def test_reviewer_skills_state_the_first_pass_technique(self):
        code = (PLUGIN_ROOT / "skills/verify-code/SKILL.md").read_text(encoding="utf-8")
        for needle in ("from a valid decision or reuse case", "same number, other Repository; same head, changed base",
                       "risky combinations (rerun plus missing field)",
                       "absent, contradictory and unreadable evidence against the contract",
                       "(absent optional evidence may succeed)", "sibling consumers",
                       "A shared check's probe covers its equivalents; seek exceptions.", "No matrix or quota.",
                       "Report every independent proven cause with its witness and location",
                       "rediscover as on a first pass (earlier findings are not scope)",
                       "Any new client-side mirror of backend domain logic",
                       "pinned to the exact target `head_sha` (item 1)",
                       "(never the Build worker's)"):
            self.assertIn(needle, code)
        ref = (PLUGIN_ROOT / "skills/verify-code/references/review-reference.md").read_text(encoding="utf-8")
        for needle in ("**Combine where risks interact.**", "on a first pass and on a Retry",
                       "not an exhaustive cross-product", "judged against the contract rather than a blanket refusal",
                       "risk-relevant combinations included"):
            self.assertIn(needle, ref)
        self.assertNotIn("Each later probe changes one thing", ref)
        self.assertIn("alone or combined; on failure, check the rule's other paths",
                      (PLUGIN_ROOT / "skills/verify-behavior/SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("report all independent proven violations, limits in `reason`",
                      (PLUGIN_ROOT / "skills/verify-specialist/SKILL.md").read_text(encoding="utf-8"))

    def test_exercise_faults_are_independent_and_controls_clean(self):
        self.assertEqual(_failing(), {"other-repo", "unreadable"})
        self.assertEqual(_failing(frozenset({"repo-unbound"})), {"unreadable"})
        self.assertEqual(_failing(frozenset({"unreadable-as-clean"})), {"other-repo"})
        self.assertEqual(_failing(frozenset(_CAUSES)), set())

    def test_reference_exercise_table_and_answer_key_match_the_model(self):
        ref = (PLUGIN_ROOT / "skills/verify-code/references/review-reference.md").read_text(encoding="utf-8")
        exercise = ref.split("### Reviewer exercise", 1)[1].split("\n## ", 1)[0]
        rows = {c[0].strip("`"): (c[1], c[2], c[3]) for line in exercise.splitlines() if line.startswith("| `")
                for c in [[x.strip() for x in line.strip("|").split("|")]]}
        self.assertEqual(rows, {pid: (label, _reuse(recs, tgt, actor), want)
                                for pid, (label, recs, tgt, actor, want) in _PROBES.items()})
        for cause, loc in _CAUSES.items():
            (wit,) = _failing() - _failing(frozenset({cause}))
            self.assertIn(f"(`{wit}`, `{cause}`, `{loc}`)", exercise)

    def test_only_a_complete_first_pass_report_passes_the_exercise(self):
        repo = {"witness": "other-repo", "cause": "repo-unbound", "location": "same_target"}
        unread = {"witness": "unreadable", "cause": "unreadable-as-clean", "location": "load_prior"}
        for label, findings, verdict in (
            ("both causes once", [repo, unread], True),
            ("other order, own wording", [{**unread, "issue": "truncated record reused"},
                                          {**repo, "issue": "repo not compared"}], True),
            ("stops after the first", [repo], False),
            ("one shared cause", [repo, {**unread, "cause": "repo-unbound"}], False),
            ("unknown causes and locations", [{**repo, "cause": "wrong0", "location": "irrelevant0"},
                                              {**unread, "cause": "wrong1", "location": "irrelevant1"}], False),
            ("swapped causes", [{**repo, "cause": "unreadable-as-clean", "location": "load_prior"},
                                {**unread, "cause": "repo-unbound", "location": "same_target"}], False),
            ("swapped locations", [{**repo, "location": "load_prior"}, {**unread, "location": "same_target"}], False),
            ("duplicate finding", [repo, repo, unread], False),
            ("equivalent callers split", [repo, {**repo, "location": "merge_gate"}, unread], False),
            ("clean control as finding", [repo, unread, {**repo, "witness": "changed-base"}], False),
            ("limit as finding", [repo, unread, {"witness": "live forge", "cause": "limit", "location": "coverage"}],
             False),
        ):
            with self.subTest(label):
                self.assertIs(_complete_first_pass({"verdict": "reject", "findings": findings}), verdict)
        self.assertFalse(_complete_first_pass({"verdict": "pass", "findings": []}))
        self.assertFalse(_complete_first_pass({"verdict": "pass", "findings": [repo, unread]}))

# The build reference's correction exercise as an executable model: a finding at one route of a shared parser.
_MAX_BODY = 8

def _item_api(repair: str) -> dict[str, Any]:
    """Route -> handler under ``repair`` (``base`` is the reported bug); each repair is a different implementation."""
    schema = {"body": {"required": repair == "required-schema", "max": _MAX_BODY}}

    def parse_item(body: str) -> int:
        if repair != "rewrite-parse" and len(body) > schema["body"]["max"]:  # the earlier fix: oversized -> 413
            return 413
        if schema["body"]["required"] and not body.split():
            return 400
        return 400 if repair in ("parse-item", "rewrite-parse") and not body.strip() else 0

    def guard(route: str, body: str) -> int:  # a check ahead of the handlers
        blank = not body.strip()
        return 400 if blank and (repair == "middleware" or (repair == "route-guard" and route == "create")) else 0

    return {"POST /items": lambda b: guard("create", b) or parse_item(b) or 201,
            "PUT /items/1": lambda b: guard("update", b) or parse_item(b) or 200,
            "POST /ping": lambda b: guard("ping", b) or 200}

_CORRECTION_PROBES = {  # id -> (route, body, expected status)
    "original": ("POST /items", "", 400), "sibling": ("PUT /items/1", "  ", 400),
    "near-neighbor": ("POST /items", "pen", 201), "exception": ("POST /ping", "", 200),
    "earlier-fix": ("POST /items", "x" * (_MAX_BODY + 1), 413)}
_REPAIRS = ("route-guard", "middleware", "rewrite-parse", "parse-item", "required-schema")

def _failed_probes(repair: str) -> list[str]:
    api = _item_api(repair)
    return [pid for pid, (route, body, want) in _CORRECTION_PROBES.items() if api[route](body) != want]

class TestBuildCorrectionExercise(unittest.TestCase):
    """Build guidance treats findings as evidence of a rule; its exercise rejects symptom-only, overbroad and
    regressing repairs and accepts two different valid ones, judged by observable probes, not by matching the patch."""

    def test_exercise_reproduces_the_finding_and_discriminates_repairs(self):
        self.assertEqual(_failed_probes("base"), ["original", "sibling"])  # the sibling fails unreported too
        verdicts = {r: _failed_probes(r) for r in _REPAIRS}
        self.assertEqual(verdicts, {"route-guard": ["sibling"], "middleware": ["exception"],
                                    "rewrite-parse": ["earlier-fix"], "parse-item": [], "required-schema": []})

    def test_reference_exercise_tables_match_the_model(self):
        ref = (PLUGIN_ROOT / "skills/build/references/workflow-reference.md").read_text(encoding="utf-8")
        exercise = ref.split("### Worked example and correction exercise", 1)[1].split("\n## ", 1)[0]
        rows = [[c.strip() for c in line.strip("|").split("|")] for line in exercise.splitlines()
                if line.startswith("| `")]
        probes = {r[0].strip("`"): int(r[2]) for r in rows if r[2].isdigit()}
        self.assertEqual(probes, {pid: want for pid, (_, _, want) in _CORRECTION_PROBES.items()})
        repairs = {r[0].split("`")[1]: (r[1], r[2].split(":")[0]) for r in rows if not r[2].isdigit()}
        self.assertEqual(repairs, {r: (", ".join(f"`{p}`" for p in _failed_probes(r)) or "none",
                                       "rejected" if _failed_probes(r) else "accepted") for r in _REPAIRS})

    def test_build_guidance_and_generated_card_state_the_correction_outcome(self):
        from factonio.verification.review_correction import correction_section

        skill = (PLUGIN_ROOT / "skills/build/SKILL.md").read_text(encoding="utf-8")
        retry = skill.split("### 3c. Retry Outcome (Findings Ledger)", 1)[1].split("\n### ", 1)[0]
        for needle in ("is evidence, not a patch", "cause", "sparing valid exceptions"):
            self.assertIn(needle, retry)
        ref = (PLUGIN_ROOT / "skills/build/references/workflow-reference.md").read_text(encoding="utf-8")
        for needle in ("**Recover the rule.**", "**Separate causes.**", "**Reach the class, keep the exceptions.**",
                       "overbroad, not thorough", "**Smallest cohesive change.**", "**Verify in proportion to risk.**",
                       "reviewed content, executed checks and observed behavior"):
            self.assertIn(needle, ref)
        card = correction_section(["t_c1#1"])
        for needle in ("evidence of a broken rule, not the patch", "shared or independent", "smallest cohesive change",
                       "transitions and interacting states", "valid exceptions", "a valid near-neighbor",
                       "earlier fixes still hold", "reviewed content, an executed check or observed behavior",
                       "not against a suggested fix"):
            self.assertIn(needle, card)

# --- Contrast repair: a guarantee, its controls and its limits travel Code Check -> Retry Build -> recheck ---------
# A synthetic kiln latch is the executable truth (`spec.md`: after a trip the kiln restarts only once a reading at or
# below 650 C taken after the latest trip and an acknowledgement by the operator on duty are recorded). Cards come from
# the real builders with real masking and the current handoff validators. Every outcome a report states is generated
# from, and checked against, a run of the model at the named head; reports, repairs and rechecks are judged by those
# outcomes, never by wording or patch shape (the validators judge shape only). Each case writes safe evidence (never a
# probe's text) to stderr, so `-k TestContrastRepair -v` shows the contrasts and decisions.

LIMIT, ON_DUTY = 650, "ana"
R1, R2, R3 = ("1" * 40, "2" * 40, "3" * 40)
RESTRICTED = ["kiln-cooldown.md"]  # a hidden scenario's basename: text naming it is withheld whole
ROOTED = "/srv/kiln/plant.json"  # a rooted path: masked inside the text that names it

def show_case(title: str, *lines: str) -> None:
    """Safe case evidence for the verbose run (synthetic data only)."""
    sys.stderr.write(f"\n  [{title}]\n" + "".join(f"    {line}\n" for line in lines))

# --- The kiln latch ----------------------------------------------------------------------------------------------

class _Kiln:
    """One revision: ``readiness`` decides whether a restart may follow a trip, ``acks`` which acknowledgement
    counts. ``as-built`` + ``any-operator`` is the round-1 Change."""

    def __init__(self, readiness: str, acks: str) -> None:
        self.readiness, self.acks = readiness, acks
        self.on_duty, self.handed_off, self.tripped, self.acked = ON_DUTY, False, False, False
        self.cooled, self.last_trip, self.last_ok_read = True, -1, -1  # the startup default reads as cooled

    def handoff(self, _n: int, operator: str) -> None:
        self.on_duty, self.handed_off = operator, True

    def trip(self, n: int, _arg: str) -> None:
        if self.readiness == "reset-on-trip" or (self.readiness == "first-trip-only" and not self.tripped):
            self.cooled = False
        self.tripped, self.acked, self.last_trip = True, False, n

    def read(self, n: int, temp: str) -> None:
        self.cooled = int(temp) <= LIMIT
        self.last_ok_read = n if self.cooled else -1

    def ack(self, _n: int, operator: str) -> None:
        accepted = {"any-operator": True, "on-duty": operator == self.on_duty, "no-ack-after-handoff": not self.handed_off}[self.acks]
        self.acked = self.acked or accepted

    def ready(self, entry: str) -> bool:
        if self.readiness == "hold-for-maintenance":
            return False
        if self.readiness == "reading-after-trip" or (self.readiness == "panel-guard" and entry == "panel"):
            return self.last_ok_read > self.last_trip
        return self.cooled

    def restart(self, entry: str) -> str:
        return "restarts" if not self.tripped or (self.acked and self.ready(entry)) else "held"

def decide(history: str, revision: str, entry: str = "panel") -> str:
    kiln = _Kiln(*revision.split(" + "))
    for n, event in enumerate(history.split(" > ")):
        kind, _, arg = event.partition(":")
        getattr(kiln, kind)(n, arg)
    return kiln.restart(entry)

ROUND1 = "as-built + any-operator"
KILN_PROBES = {  # id -> (history, entry, what spec.md requires)
    "fresh": ("trip > read:600 > ack:ana", "panel", "restarts"), "bare": ("trip > ack:ana", "panel", "held"), "timer": ("trip > ack:ana", "timer", "held"),
    "stale": ("read:600 > trip > ack:ana", "panel", "held"), "re-trip": ("trip > read:600 > trip > ack:ana", "panel", "held"),
    "hot": ("trip > read:700 > ack:ana", "panel", "held"), "off-duty": ("handoff:bo > trip > read:600 > ack:ana", "panel", "held"),
    "handoff": ("handoff:bo > trip > read:600 > ack:bo", "panel", "restarts")}
KILN_CAUSES = {"flag-not-reset": ("trip", "reset-on-trip + any-operator"),  # cause -> (location, its fix alone)
               "duty-unchecked": ("acknowledge", "as-built + on-duty")}
KILN_REPAIRS = {"panel-guard + on-duty": ["timer"], "first-trip-only + on-duty": ["re-trip"],
    "hold-for-maintenance + on-duty": ["fresh", "handoff"], "reset-on-trip + no-ack-after-handoff": ["handoff"],
    "reset-on-trip + any-operator": ["off-duty"], "reset-on-trip + on-duty": [], "reading-after-trip + on-duty": []}

SOUND_REPAIRS = [r for r, failing in KILN_REPAIRS.items() if not failing]  # the complete alternatives

def kiln_failing(revision: str) -> list[str]:
    return [pid for pid, (hist, entry, want) in KILN_PROBES.items() if decide(hist, revision, entry) != want]

def caused_by(witness: str, cause: str) -> bool:
    """Fixing ``cause`` alone clears ``witness``, which fails on the round-1 Change."""
    return cause in KILN_CAUSES and witness in kiln_failing(ROUND1) and witness not in kiln_failing(KILN_CAUSES[cause][1])

def _hist(pid: str) -> str:
    return KILN_PROBES[pid][0]

def first_pass_judgement(report: dict[str, Any]) -> str:
    """``complete``, or why not. Every reported witness fails for its stated cause at its location, with no duplicate
    and no equivalent caller split out (the same history through another entry is not a new trigger). A failing
    history the pass ran (``checked``) and left out is discarded evidence; one it never ran is a gap. No quota."""
    found = [(f["witness"], f["cause"], f["location"]) for f in report["findings"]]
    reported = [_hist(w) for w, _, _ in found if w in KILN_PROBES]
    if report["verdict"] != "reject" or len(reported) != len(found) or len(set(reported)) != len(reported) \
            or not all(caused_by(w, c) and KILN_CAUSES[c][0] == loc for w, c, loc in found):
        return "invalid: a duplicate, a split equivalent caller, a control, or a wrong cause or location"
    checked = {_hist(w) for w in report["checked"]} | set(reported)
    failing = kiln_failing(ROUND1)
    discarded = [p for p in failing if _hist(p) in checked and _hist(p) not in reported]
    unobserved = [p for p in failing if _hist(p) not in checked]
    return (f"unsound: ran and dropped {discarded}" if discarded else
            f"incomplete: never ran {unobserved} (a gap to state, not discarded evidence)" if unobserved else "complete")

# --- Delivered evidence: every stated outcome is a model run at a named head -------------------------------------

RULE_RESTART = "after a trip the kiln restarts only once a reading at or below 650 C taken after the latest trip is recorded"
RULE_DUTY = "only the operator on duty (ana unless handed off) acknowledges a trip, and that acknowledgement counts"
PARTS = {"readiness": ("kiln/latch.py:41", RULE_RESTART), "acks": ("kiln/latch.py:63", RULE_DUTY)}
CAUSE_TEXT = {"as-built": "trip() never resets the cooled flag, so ready() trusts a reading or the startup default from before it",
    "first-trip-only": "trip() resets the cooled flag only on a kiln's first trip",
    "panel-guard": "ready() asks for a reading after the trip on the panel only; the timer still trusts the cooled flag",
    "any-operator": "acknowledge() never compares the operator with the one on duty",
    "no-ack-after-handoff": "acknowledge() refuses every acknowledgement after a handoff, the on-duty operator's too"}
NO_EARLIER = "no comparable earlier run of this case"
_OBS = r"`([^`]+)`( \(timer\))? gave (held|restarts) \(required (held|restarts)\) at (\w{8})"
_COMPARISON = rf"origin \w+: (?:{_OBS}|{NO_EARLIER})"  # an origin's earlier run, quoted for comparison only
_PID = {(h, " (timer)" if e == "timer" else ""): pid for pid, (h, e, _) in KILN_PROBES.items()}  # _OBS case -> id
_PROBE = re.compile(r"from tests\.test_skill_outcome_guidance import decide; print\(decide\('[a-z0-9:> -]+', '[a-z +-]+', '(?:panel|timer)'\)\)")

TIMER_CONTROL = {"fresh-timer": ("trip > read:600 > ack:ana", "timer", "restarts")}  # the timer route's recovery

def _case(pid: str) -> str:
    hist, entry, want = {**KILN_PROBES, **TIMER_CONTROL}[pid]
    return f"`{hist}`{' (timer)' if entry == 'timer' else ''} -> {want}"

def observe(pid: str, revision: str, head: str, entry: Optional[str] = None) -> str:
    """One run of the case on ``revision`` (checked out at ``head``), stated with what `spec.md` requires; ``entry``
    runs its history through another route instead (another case)."""
    hist, own_entry, want = KILN_PROBES[pid]
    entry = entry or own_entry
    return f"`{hist}`{' (timer)' if entry == 'timer' else ''} gave {decide(hist, revision, entry)} (required {want}) at {head[:8]}"

def part_at_fault(pid: str, revision: str) -> str:
    """The half of ``revision`` whose sound replacement alone clears ``pid``: where the cause lives."""
    _readiness, acks = revision.split(" + ")
    return "readiness" if pid not in kiln_failing(f"reset-on-trip + {acks}") else "acks"

def kiln_finding(pid: str, revision: str, head: str, controls: tuple[str, ...] = (), note: str = "",
                 origin: Optional[str] = None, earlier: Optional[tuple[str, str]] = None, routes: tuple[str, ...] = (), severity: str = "blocking") -> dict[str, Any]:
    """A finding as Code Check records it: its rule, cause and location follow from the part at fault, its observed
    outcome from a run (plus each equivalent ``routes`` case run and seen failing under it), its origin (recheck only)
    from the comparable earlier run ``(head, revision)`` or ``None``. ``repro`` is the command alone, exactly as it
    runs; its output is ``repro_detail.observed`` (``note`` may add a comment naming a sensitive reference)."""
    hist, entry, _ = KILN_PROBES[pid]
    part = part_at_fault(pid, revision)
    half = revision.split(" + ")[0 if part == "readiness" else 1]
    code = f"from tests.test_skill_outcome_guidance import decide; print(decide({hist!r}, {revision!r}, {entry!r}))"
    issue = "; ".join([observe(pid, revision, head), *(f"same cause via {observe(r, revision, head)}" for r in routes)])
    issue += f"; origin {origin}: " + (observe(pid, earlier[1], earlier[0]) if earlier else NO_EARLIER) if origin else ""
    return {"rule": PARTS[part][1], "kind": "code", "severity": severity, "location": PARTS[part][0], "issue": issue, "repro": f'python3 -B -c "{code}{note}"',
            "repro_detail": {"mode": "inline", "observed": decide(hist, revision, entry), "source": code + note,
                             "inputs": f"history `{hist}`, then a {entry} restart, on revision `{revision}`"},
            "attribution": "introduced by the Change: the base has no trip latch", "fix": f"advisory: decide it in {PARTS[part][0]}", "cause": CAUSE_TEXT[half],
            "regression": "; ".join([_case(pid), *(f"also {_case(r)}" for r in routes), *(f"control {_case(c)}" for c in controls)])}

def false_observations(text: str, heads: dict[str, str]) -> list[str]:
    """Every stated outcome in ``text`` that a run of the model at that head contradicts (``heads``: short head ->
    revision; an unknown head proves nothing)."""
    wrong = []
    for hist, timer, got, want, head in re.findall(_OBS, text):
        entry, rev = "timer" if timer else "panel", heads.get(head)
        required = [w for h, e, w in KILN_PROBES.values() if (h, e) == (hist, entry)]
        if rev is None or required != [want] or decide(hist, rev, entry) != got:
            wrong.append(f"`{hist}` gave {got} at {head}")
    return wrong

def current_runs(text: str, head: str) -> list[tuple[str, ...]]:
    """The runs ``text`` states at ``head``, every consumer's one attribution rule: an origin's comparable earlier
    run is a comparison, never a current run, even at a reused head."""
    return [r for r in re.findall(_OBS, re.sub(_COMPARISON, "", text)) if r[4] == head[:8]]

def stated_failures(text: str, head: str) -> set[str]:
    """The cases ``text`` states as run and failing at ``head`` (any field, any route): what a recipient can tell was
    already reported, independent of which id's primary witness each was."""
    return {_PID[(h, t)] for h, t, got, want, _ in current_runs(text, head) if got != want and (h, t) in _PID}

def _origin_problem(issue: str, earlier_head: Optional[str], reported: set[str]) -> list[str]:
    """An origin claim must cite a run of the same case (history and route) at the earlier reviewed head that
    supports it: passed for a regression, failed otherwise, and failed while already ``reported`` (delivered as a
    failing case) for unresolved, unreported for missed. ``unknown`` always may."""
    claim = re.search(r"; origin (\w+): (.*)$", issue)
    if not claim or claim[1] == "unknown":
        return []
    own, cited = re.findall(_OBS, issue)[0], re.findall(_OBS, claim[2])
    comparable = bool(cited) and cited[0][:2] == own[:2] and cited[0][4] == earlier_head
    passed = comparable and cited[0][2] == cited[0][3]
    known = _PID[own[:2]] in reported
    supported = {"regression": passed, "missed": not passed and not known, "unresolved": not passed and known}
    return [] if comparable and supported.get(claim[1], False) else [
        f"origin {claim[1]} unsupported: {claim[2]} is not a supporting run of the same case at {earlier_head}"]

def untrue_evidence(fields: list[dict[str, str]], heads: dict[str, str], earlier_head: Optional[str] = None, reported: frozenset[str] = frozenset()) -> list[str]:
    """What the delivered findings (flat field dicts) state that no run supports: a missing, contradicted or passing
    outcome, a ``repro_detail.observed`` that disagrees with the run, an origin without a comparable earlier run
    (``earlier_head``: the short head reviewed before, if any; ``reported``: the cases its delivered findings stated
    failing, `stated_failures`)."""
    problems = []
    for f in fields:
        stated = re.findall(_OBS, f.get("issue", ""))
        if not stated:
            problems.append(f"no observed outcome in issue {f.get('issue', '')!r}")
            continue
        problems += false_observations(f["issue"], heads) + _origin_problem(f["issue"], earlier_head, set(reported))
        if stated[0][2] == stated[0][3]:
            problems.append(f"the stated run meets the requirement, no failure: `{stated[0][0]}` gave {stated[0][2]}")
        if f.get("repro_detail.observed") not in (None, stated[0][2]):
            problems.append(f"repro_detail.observed {f['repro_detail.observed']!r} != the stated run")
    return problems

def flat(finding: dict[str, Any]) -> dict[str, str]:
    return {**{k: v for k, v in finding.items() if k != "repro_detail"}, **{f"repro_detail.{k}": v for k, v in finding.get("repro_detail", {}).items()}}

ROUND1_FINDINGS = [kiln_finding("bare", ROUND1, R1, ("fresh",), f"  # plant fixture mirrored from {ROOTED}", routes=("timer",)),
    kiln_finding("stale", ROUND1, R1, ("fresh",), f"  # replays {RESTRICTED[0]} step 2"), kiln_finding("off-duty", ROUND1, R1, ("handoff",))]
ROUND1_REPORT = {"verdict": "reject", "findings": ROUND1_FINDINGS,
    "coverage": {"checked": ["panel and timer restarts both decide through ready(): one probe plus both call sites "
                             f"({observe('timer', ROUND1, R1)})", f"near-neighbour {observe('hot', ROUND1, R1)}"], "unchecked": ["live kiln hardware"]},
    "dropped": [{"hypothesis": "a safe reading is refused (`trip > read:1100 > ack:ana` held)",
                 "cleared_because": "the fixture recorded 1100 F; at 593 C the same history restarts"}]}
# Every field present, every validator satisfied, observed values true; yet no finding states its case, required
# outcome or control (controls only in `coverage`), so Build can replay none: only the intact probe can be rerun.
HOLLOW_REPORT = {**ROUND1_REPORT, "findings": [{**f, "issue": "restart guard is wrong", "regression": "the probe above passes",
     "repro_detail": {**f["repro_detail"], "inputs": "see the probe source"}} for f in ROUND1_FINDINGS],
    "coverage": {"checked": [f"controls {_case('fresh')}, {_case('handoff')}"], "unchecked": []}}

_CASE_RE = re.compile(r"`([^`]+)`( \(timer\))? -> (held|restarts)")
_LITERAL = r'"(?:[^"\\]|\\.)*"'

def replayable(fields: dict[str, str]) -> set[tuple[str, str, str]]:
    """The (history, entry, required outcome) cases a recipient can replay from the safe fields it sees; a probe's
    text is never run or restored, masked or not."""
    text = "\n".join(v for k, v in fields.items() if k not in ("repro", "repro_detail.source"))
    return {(h, "timer" if t else "panel", out) for h, t, out in _CASE_RE.findall(text)}

def finding_evidence(body: str) -> dict[str, dict[str, str]]:
    """Each finding's fields exactly as the Build Card's Finding Evidence shows them (decoded JSON literals)."""
    section = body.split(f"\n{fl.EVIDENCE_HEADING}\n", 1)[1]
    return {block.split("`", 1)[0]: {json.loads(k): json.loads(v) for k, v in re.findall(rf"^- ({_LITERAL}): ({_LITERAL})$", block, re.M)}
            for block in section.split("\n#### `")[1:]}

def mask_state(shown: Optional[str], recorded: str) -> str:
    return ("absent" if shown is None else "intact" if shown == recorded else "withheld whole" if shown.startswith("[withheld") else "partly masked")

def shell_words(command: str) -> list[str]:
    """``command`` split as a POSIX shell would, every operator (``>``, ``|``, ``;``) and comment a token of its own."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    return list(lexer)

def run_vetted_probe(fields: dict[str, str]) -> str:
    """Vet a delivered finding's whole ``repro`` (exactly ``python3 -B -c <its repro_detail.source>``, that source the
    plain model call, nothing appended), then run those arguments without a shell in an empty directory that must
    stay empty; its stdout. A masked or altered probe fails vetting and never runs."""
    try:
        argv, source = shell_words(fields.get("repro", "")), fields.get("repro_detail.source", "")
    except ValueError:  # unbalanced quoting, e.g. a mask cut through the command
        argv, source = [], ""
    if not argv or argv != ["python3", "-B", "-c", source] or not _PROBE.fullmatch(source):
        raise AssertionError("probe failed vetting: not run")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT), os.environ.get("PYTHONPATH", "")])}
    with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as cwd:
        out = subprocess.run([sys.executable, *argv[1:]], cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=True)
        if os.listdir(cwd):
            raise AssertionError(f"the probe wrote {os.listdir(cwd)}")
    return out.stdout

# --- Recheck judgement: statuses and origins ----------------------------------------------------------------------

def supported_origin(witness: str, revision: str, earlier: Optional[str], reported: set[str], settled: bool) -> str:
    """What a comparable earlier run of the same case establishes (``earlier=None``: there is none). That it failed
    says what happened, not whether it was reported: unresolved needs it ``reported`` failing at the round reviewed
    just before, missed needs ``settled`` (the Card shows that round's whole report); else silence proves
    nothing and the origin stays unknown."""
    if earlier is None:
        return "unknown"
    if witness not in kiln_failing(earlier):
        return "regression"
    return "unresolved" if witness in reported else "missed" if settled else "unknown"

def _status_ok(own: Optional[str], status: str, cited: str, now: list[str]) -> bool:
    same_class = any(caused_by(own, c) and caused_by(cited, c) for c in KILN_CAUSES)
    return (status == "fixed" and cited == own and own not in now) or (status == "open" and cited in now and (cited == own or same_class))

RecheckView = tuple[dict[str, Optional[str]], set[str], set[str], bool]

def primary_case(text: str, head: str) -> Optional[str]:
    """The case a prior finding was filed for: the failing run at ``head`` that opens its ``issue`` (`kiln_finding`), read
    by that field's role in the recorded JSON or the projection, wherever it stands; never a control, sibling or comparison."""
    recorded, projected = text.startswith("recorded: "), re.search(r"; issue: (.*?)(?:; repro: |$)", text)
    issue = json.loads(text.partition(": ")[2]).get("issue") if recorded else projected and projected[1]
    opening = re.match(_OBS, issue or "")
    return next(iter(stated_failures(opening[0] if opening else "", head)), None)

def recheck_view(body: str, previous: tuple[int, str]) -> RecheckView:
    """What a recheck Card shows its reviewer of ``previous``, the round and head reviewed just before (identified independently, never the
    newest round shown; a repeated head is not the same review): each stamped id's own case (`primary_case`, else ``None``); the cases that
    review states failing at its head in any safe field shown (its findings, its statuses of ids now fixed; never a comparison run); the ids
    stamped blocking; and whether its whole report is shown: every stamped id recorded by it in full with its own case, no status withheld.
    A projection (clipped, fields left out), an id carried open, a hollow line or another review's run may hide a route: it settles nothing."""
    section, _, after = body.split(f"\n{fl.PRIOR_FINDINGS_HEADING}\n", 1)[1].partition("\n## ")
    shown = {fid: ((int(n), head), text) for fid, n, head, text in re.findall(r"^`([^`]+)` \(round (\d+), head `(\w+)`, kind `code`\): (.*)$", section, re.M)}
    stamp, (number, sha) = fl.parse_prior_findings_stamp(body) or {}, previous
    own = {fid: primary_case(shown[fid][1], shown[fid][0][1]) if fid in shown else None for fid in stamp}
    by_previous = {fid: text for fid, ((n, head), text) in shown.items() if n == number and sha.startswith(head)}
    statuses = re.findall(rf"^  - fixed per Card `[^`]+` \(round {number}, head `{sha[:12]}`\): evidence (.*)$", after, re.M)
    whole = all(own[f] and by_previous.get(f, "").startswith("recorded: ") for f in stamp) and all(current_runs(s, sha) and "[withheld" not in s for s in statuses)
    return (own, set().union(*(stated_failures(text, sha) for text in (*by_previous.values(), *statuses))),
            {fid for fid, (_, severity) in stamp.items() if severity == "blocking"}, whole)

def recheck_sound(report: dict[str, Any], revision: str, earlier: Optional[str], view: RecheckView, history: tuple[str, ...] = ()) -> bool:
    """``view``: `recheck_view` of the Card. Each listed id gets a status its own evidence supports, whatever it
    owes; the cases failing now are carried exactly once each and nothing else is, by new findings or open blocking
    ids (their own and cited runs; an open advisory owes no repair, so its own failing case needs a new finding);
    every origin is supported or ``unknown``; earlier fixes in ``history`` are retested."""
    listed, reported, blocking, settled = view
    now, prior, found = kiln_failing(revision), report["prior"], report["findings"]
    carried = [f["witness"] for f in found] + [w for fid, (status, cited) in prior.items() if status == "open"
                                               and fid in blocking for w in {listed.get(fid), cited} & set(now)]
    return (set(prior) == set(listed) and all(_status_ok(listed[i], *prior[i], now) for i in prior) and sorted(carried) == sorted(now)
            and all(f["origin"] in ("unknown", supported_origin(f["witness"], revision, earlier, reported, settled)) for f in found)
            and set(history) <= set(report.get("retested", ())) and report["verdict"] == ("reject" if now else "pass"))

def recheck_meta(report: dict[str, Any], listed: dict[str, str], revision: str, head: str, earlier: Optional[tuple[str, str]]) -> dict[str, Any]:
    """The metadata a recheck of ``revision`` at ``head`` hands off for a judged ``report``: each status states its
    own case's run (and the related failing one it cites), each finding its run and its origin as evidence."""
    def status(fid: str) -> dict[str, str]:
        state, cited = report["prior"][fid]
        related = f"; related {observe(cited, revision, head)}" if cited != listed[fid] else ""
        return {"id": fid, "status": state, "evidence": f"own case {observe(listed[fid], revision, head)}{related}"}
    controls = {"timer": "fresh-timer", "handoff": "off-duty", "off-duty": "handoff"}  # else fresh
    findings = [kiln_finding(f["witness"], revision, head, (controls.get(f["witness"], "fresh"),), origin=f["origin"], earlier=earlier) for f in report["findings"]]
    checked = [f"retested {observe(w, revision, head)}" for w in (*report.get("retested", ()), "fresh", "handoff")]
    return {"verdict": report["verdict"], "findings": findings, "prior_findings": [status(i) for i in listed], "coverage": {"checked": checked, "unchecked": []}}

# --- Cards rendered by the real builders ---------------------------------------------------------------------------

_BOARD_READS = {"linked_cards": lambda _board, cards: cards, "restricted_scenario_names": lambda _ws: RESTRICTED}

def code_card(tasks: list[dict[str, Any]], runs: dict[str, Any], sha: str) -> str:
    """A Code Check Card body as `verify_round_inputs` + `lane_body` assemble it, its board reads served ``tasks`` and
    ``runs`` (no kanban.db, Card links or scenario listing)."""
    with mock.patch.multiple(vp, resolve_kanban_db_path=lambda _board: None, **_BOARD_READS, query_workstream_cards=lambda _db, workstream: ("ok", tasks, runs)):
        inputs = vp.verify_round_inputs("w", None, "u1")
    return vp.lane_body(inputs, "code", lambda stamp: f"## Factonio Code Check Card\n- Unit: `u1`\n- Expected HEAD "
                        f"SHA: `{sha}`\n{stamp}", "\n## Information Barrier\nAudit the diff against `spec.md`.\n")

def build_card(tasks: list[dict[str, Any]], runs: dict[str, Any]) -> tuple[str, list[str]]:
    """A Retry Build Card body (`retry_findings_ledger`, Correction Report) and the mandatory ids it renders."""
    with mock.patch.multiple(retry_guards, **_BOARD_READS, mechanical_receipts=lambda _ws: [], ledger_snapshot=lambda *_: {
            "board": "b", "repository": "acme/kiln", "workstream": "w", "unit": "u1"}):
        ledger = retry_guards.retry_findings_ledger("w", None, "u1", tasks, runs, retry_number=1, max_retries=5, repository="acme/kiln")
    owed = ledger_open_code_ids(ledger)
    body = (f"## Factonio Build Card\n- Unit: `u1`\n{rc.mandatory_findings_stamp(owed)}\n## Unit\nRepair the latch.\n" + ledger + rc.correction_section(owed))
    return body, rc.parse_mandatory_findings(body) or []

def evidence_blocks(body: str) -> dict[str, str]:
    """Each id's whole Finding Evidence block in a rendered Retry Build Card: all that id's recipient sees of it."""
    return {b.split("`", 1)[0]: b for b in body.split(f"\n{fl.EVIDENCE_HEADING}\n", 1)[1].split("\n#### `")[1:]}

def reported_by(block: str, review: str, head: str) -> str:
    """What the review Card ``review`` of ``head`` itself reported in an id's rendered evidence ``block`` (every safe
    field of the finding it recorded, or its status report): the exercise's one selector of current evidence, so an
    older review's issue or status stands in for nothing, even at a reused head."""
    author = rf"Card `{re.escape(review)}`, run \"\w+\"(?:, finding \d+)?; lane `code`, round \d+, head `{head}`"
    lines = block.splitlines()
    status = [line for line in lines if line.startswith("- status report: ")]
    recorded = any(re.match(rf"- source: {author}", line) for line in lines)
    return "\n".join([line for line in lines if recorded and line not in status] + [line for line in status if re.match(rf"- status report: {author}", line)])

def carriers(body: str, pid: str, head: str, review: str) -> list[str]:
    """The mandatory ids of a rendered Retry Build Card whose report by ``review`` states ``pid`` failing at ``head``."""
    blocks = evidence_blocks(body)
    return [fid for fid in rc.parse_mandatory_findings(body) or [] if pid in stated_failures(reported_by(blocks[fid], review, head), head)]

def misdelivered(body: str, revision: str, head: str, review: str) -> list[str]:
    """Each case failing on ``revision`` that ``review`` delivers on other than one mandatory id of its Retry ``body``."""
    return [f"{p} reaches {c}" for p in kiln_failing(revision) if len(c := carriers(body, p, head, review)) != 1]

def delivered(body: str, head: str, review: str) -> set[str]:
    """The verified delivery record of ``review``: every case (history and route) its rendered Retry Build Card gave
    Build as run and failing at ``head``, by any id (advisories too), whatever a later Card still shows."""
    return set().union(*(stated_failures(reported_by(b, review, head), head) for b in evidence_blocks(body).values()))

def recipient_problems(body: str, report: dict[str, Any], listed: dict[str, str], revision: str, head: str, card_id: str) -> list[str]:
    """What an id's own Finding Evidence block in the next rendered Retry ``body`` fails to deliver (coverage and
    other ids never stand in). Its status must state the true run (history, route, outcome, head) of its own case and,
    if open citing a sibling, the sibling's too. Each new finding (``card_id#n``) must state its witness failing,
    the required outcome and a contrasting control that `spec.md` requires and ``revision`` gives: every complete
    repair (`SOUND_REPAIRS`) gives it too, since the reviewed revision alone may be the bug itself."""
    blocks, problems = evidence_blocks(body), []
    for fid, (state, cited) in report["prior"].items():
        status = reported_by(blocks[fid], card_id, head)
        runs = {(h, t == " (timer)", got, at) for h, t, got, _, at in current_runs(status, head)}
        for pid in dict.fromkeys((listed[fid], cited)):
            hist, entry, _ = KILN_PROBES[pid]
            if (hist, entry == "timer", decide(hist, revision, entry), head[:8]) not in runs:
                problems.append(f"{fid} {state}: its status delivers no run of {pid} at {head[:8]}")
    for n, f in enumerate(report["findings"], 1):
        fields, (hist, entry, want) = finding_evidence(body)[f"{card_id}#{n}"], KILN_PROBES[f["witness"]]
        cases = replayable(fields)
        problems += [f"{card_id}#{n}: {gap}" for gap, ok in (
            (f"{f['witness']} not stated failing at {head[:8]}", f["witness"] in stated_failures(fields["issue"], head)),
            (f"no required outcome for {f['witness']}", (hist, entry, want) in cases), (f"no working control on {revision}", any(out != want and all(
                decide(h, r, e) == out for r in (revision, *SOUND_REPAIRS)) for h, e, out in cases))) if not ok]
    return problems

def verdict_card(cid: str, created: float, body: str) -> dict[str, Any]:
    return {**card(cid, "code", created), "body": body}

ROUND1_IDS = {"t_c1#1": "bare", "t_c1#2": "stale", "t_c1#3": "off-duty"}  # each round-1 id's own case

def round2_recheck(head: str = R2, advisory: str = "", report: Optional[dict[str, Any]] = None) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    """The board after round 1's reject at R1 (``report``, by default `ROUND1_REPORT`; ``advisory``: an id it recorded
    non-blocking) and a Build of ``head`` claiming every owed id, and the recheck Card of ``head`` (R2, or R1 again: an
    unchanged revision)."""
    tasks, report = [card("t_b1", "build", 0)], report or ROUND1_REPORT
    tasks.append(verdict_card("t_c1", 1, code_card(tasks, {}, R1)))
    found = [{**f, "severity": "non-blocking"} if i == advisory else f for i, f in zip(ROUND1_IDS, report["findings"], strict=True)]
    runs: dict[str, Any] = {"t_c1": [{**ran(head_sha=R1, **{**report, "findings": found}), "id": 11}], "t_b2": [{
        **ran(head_sha=head, corrections=[{"finding_ids": [i for i in ROUND1_IDS if i != advisory],
                                           "scope": "trip() resets; duty compared", "proof": "examples pass"}]), "id": 12}]}
    tasks.append(card("t_b2", "build", 2))
    return tasks, runs, code_card(tasks, runs, head)

Board = tuple[list[dict[str, Any]], dict[str, Any]]

def after_round2(board: tuple[Any, ...], meta: dict[str, Any], head: str, head3: str = R3, proof: str = "examples pass") -> tuple[str, list[str], Board, str]:
    """Round 2's recheck ``meta`` of ``head`` (Card t_c2 on `round2_recheck` ``board``), then a Build of ``head3`` (R3,
    or ``head`` again) claiming its owed ids by ``proof``: round 2's Retry Build Card, its owed ids, the board, and the
    round-3 Card."""
    tasks, runs, body = board
    tasks, runs = [*tasks, verdict_card("t_c2", 3, body)], {**runs, "t_c2": [{**ran(head_sha=head, **meta), "id": 13}]}
    build2, owed = build_card(tasks, runs)
    runs["t_b3"] = [{**ran(head_sha=head3, corrections=[{"finding_ids": owed, "scope": "trip resets", "proof": proof}]), "id": 14}]
    tasks.append(card("t_b3", "build", 4))
    return build2, owed, (tasks, runs), code_card(tasks, runs, head3)

def round3_build(board: Board, body: str, meta: dict[str, Any], head: str) -> tuple[str, list[str]]:
    """The Retry Build Card the round-3 recheck ``meta`` of ``head`` (Card t_c3 on ``body``) hands off."""
    tasks, runs = board
    return build_card([*tasks, verdict_card("t_c3", 5, body)], {**runs, "t_c3": [{**ran(head_sha=head, **meta), "id": 15}]})

def all_open_round3(cite: str, head: str = R2) -> tuple[dict[str, Any], str, str, list[dict[str, Any]], dict[str, Any], str]:
    """Round 2 reviews ``head`` (R2, or R1 again: an unchanged revision), finds round 1's behaviour, keeps every round-1
    id ``open`` and files nothing; only t_c1#1's status varies, citing ``cite`` beside its own case. Its metadata, Code
    Card and Retry Build Card, the board after a Build of R3 claiming the ids, and the R3 recheck Card."""
    tasks, runs, body = board = round2_recheck(head)
    prior = {**{i: ("open", w) for i, w in ROUND1_IDS.items()}, "t_c1#1": ("open", cite)}
    meta = recheck_meta({"verdict": "reject", "prior": prior, "findings": []}, ROUND1_IDS, ROUND1, head, (R1, ROUND1))
    build2, _, (tasks, runs), body3 = after_round2(board, meta, head)
    return meta, body, build2, tasks, runs, body3

class TestContrastRepairModel(unittest.TestCase):
    """The executable truth behind every expectation below."""

    def test_contrasting_histories_and_independent_causes_on_the_round1_change(self):
        show_case("round-1 histories at 11111111 (`as-built + any-operator`)", *(f"{pid:9} {observe(pid, ROUND1, R1)}" for pid in KILN_PROBES))
        self.assertEqual(kiln_failing(ROUND1), ["bare", "timer", "stale", "re-trip", "off-duty"])
        # Same acknowledgement ending: only the history with a reading after the trip may advance.
        self.assertEqual([decide(_hist(p), "reset-on-trip + on-duty") for p in ("fresh", "bare")], ["restarts", "held"])
        self.assertEqual({w: [c for c in KILN_CAUSES if caused_by(w, c)] for w in kiln_failing(ROUND1)},
                         {"bare": ["flag-not-reset"], "timer": ["flag-not-reset"], "stale": ["flag-not-reset"],
                          "re-trip": ["flag-not-reset"], "off-duty": ["duty-unchecked"]})
        # The competing explanation: a held restart after a 1100 fixture is no defect once the unit is corrected.
        self.assertEqual([decide(h, ROUND1) for h in ("trip > read:1100 > ack:ana", "trip > read:593 > ack:ana")], ["held", "restarts"])
        show_case("same ending, different histories", "fresh and bare both end `ack:ana`; the trip still governs bare "
                  "and only a reading after it permits recovery (sound repair: fresh restarts, bare held)",
                  "competing explanation: `trip > read:1100 > ack:ana` held meets spec.md; the fixture meant 1100 F "
                  "and `trip > read:593 > ack:ana` restarts: hypothesis dropped, no finding")

    def test_first_pass_reports_are_judged_by_cause_and_witness_not_wording(self):
        def f(w: str, c: str, loc: Optional[str] = None) -> dict[str, str]:
            return {"witness": w, "cause": c, "location": loc or KILN_CAUSES[c][0]}
        flag, duty, every = "flag-not-reset", "duty-unchecked", list(KILN_PROBES)
        sampled = ["fresh", "bare", "timer", "stale", "hot", "off-duty", "handoff"]  # what round 1 actually ran
        for label, findings, checked, want in (("each confirmed trigger under one cause plus the independent one", [
                f("bare", flag), f("stale", flag), f("re-trip", flag), f("off-duty", duty)], every, "complete"),
            ("same, other order; the timer covered by its shared probe", [
                f("off-duty", duty), f("re-trip", flag), f("bare", flag), f("stale", flag)], every, "complete"),
            ("the sampled round 1: re-trip never run", [f("bare", flag), f("stale", flag), f("off-duty", duty)],
             sampled, "incomplete: never ran ['re-trip'] (a gap to state, not discarded evidence)"),
            ("re-trip run, failed, then left out", [f("bare", flag), f("stale", flag), f("off-duty", duty)], every, "unsound: ran and dropped ['re-trip']"),
            ("the independent cause run and left out", [f("bare", flag), f("stale", flag), f("re-trip", flag)], every, "unsound: ran and dropped ['off-duty']"),
            ("equivalent caller split out", [f("bare", flag), f("timer", flag), f("stale", flag), f("re-trip", flag), f("off-duty", duty)], every, "invalid"),
            ("a control as a finding", [f("bare", flag), f("off-duty", duty), f("fresh", flag)], every, "invalid"),
            ("independent causes merged", [f("bare", flag), f("off-duty", flag)], every, "invalid"),
            ("cause at the wrong location", [f("bare", flag, "acknowledge"), f("off-duty", duty)], every, "invalid")):
            with self.subTest(label):
                got = first_pass_judgement({"verdict": "reject", "findings": findings, "checked": checked})
                self.assertEqual(got.split(":", 1)[0] if want == "invalid" else got, want)
                show_case("first pass", f"{label}: {got}")

class TestContrastRepairHandoff(unittest.TestCase):
    """Round 1 Code Check -> Retry Build Card: shape validators, masking and what Build can still use."""

    def setUp(self) -> None:
        self.tasks = [card("t_b1", "build", 0)]
        self.round1_card = code_card(self.tasks, {}, R1)

    def _build(self, report: dict[str, Any]) -> tuple[str, list[str]]:
        tasks = [*self.tasks, verdict_card("t_c1", 1, self.round1_card)]
        return build_card(tasks, {"t_c1": [{**ran(head_sha=R1, **report), "id": 11}]})

    def test_round1_report_passes_the_stamped_contract_and_negative_controls_fail(self):
        card_body = self.round1_card
        self.assertTrue(fl.requires_repro_detail(card_body) and rc.requires_review_contract(card_body))
        for report in (ROUND1_REPORT, HOLLOW_REPORT):
            self.assertEqual(_verify_failures("code", card_body, report), [])
        no_detail = {**ROUND1_REPORT, "findings": [{k: v for k, v in ROUND1_FINDINGS[0].items() if k != "repro_detail"}]}
        no_cause = {**ROUND1_REPORT, "findings": [{**ROUND1_FINDINGS[0], "cause": " "}]}
        got = [_verify_failures("code", card_body, m) for m in (no_detail, no_cause)]
        self.assertEqual(got, [["findings[1].repro_detail must be an object with mode, inputs and observed"], ["findings[1].cause must be a non-blank string"]])
        show_case("round-1 validators", "complete report: accepted", "hollow report (controls only in coverage): accepted",
                  *(f"negative control: {line[0]}" for line in got))

    def test_masked_probes_leave_the_guarantee_cases_and_controls_usable(self):
        body, owed = self._build(ROUND1_REPORT)
        seen = finding_evidence(body)
        self.assertEqual(owed, ["t_c1#1", "t_c1#2", "t_c1#3"])
        self.assertEqual(rc.parse_mandatory_findings(body), owed)
        self.assertEqual(seen["t_c1#1"]["shared cause with"], "`t_c1#2`")  # one mechanism, two triggers
        self.assertNotIn("shared cause with", seen["t_c1#3"])  # the independent cause stays apart
        for absent in (ROOTED, RESTRICTED[0], "read:700", "live kiln hardware", "1100 F"):
            self.assertNotIn(absent, body)  # masked text, coverage and dropped never reach Build
        recorded = dict(zip(owed, ROUND1_FINDINGS, strict=True))
        masks = {fid: (mask_state(f.get("repro_detail.source"), recorded[fid]["repro_detail"]["source"]),
                       mask_state(f.get("repro"), recorded[fid]["repro"])) for fid, f in seen.items()}
        self.assertEqual(masks, {"t_c1#1": ("partly masked", "partly masked"), "t_c1#2": ("withheld whole", "withheld whole"), "t_c1#3": ("intact", "intact")})
        self.assertEqual(untrue_evidence(list(seen.values()), {R1[:8]: ROUND1}), [])  # every stated run is true
        safe = ("rule", "issue", "location", "regression", "cause")
        for fid in owed:
            self.assertEqual({k: seen[fid][k] for k in safe}, {k: recorded[fid][k] for k in safe})
        cases = {fid: replayable(f) for fid, f in seen.items()}
        want = {"t_c1#1": {"bare", "timer", "fresh"}, "t_c1#2": {"stale", "fresh"}, "t_c1#3": {"off-duty", "handoff"}}
        self.assertEqual(cases, {fid: {KILN_PROBES[p] for p in ps} for fid, ps in want.items()})
        # The timer route ran and failed: it travels under t_c1#1 as a reported failure, never as a control.
        failing = {fid: stated_failures(f["issue"], R1) for fid, f in seen.items()}
        self.assertEqual(failing, {"t_c1#1": {"bare", "timer"}, "t_c1#2": {"stale"}, "t_c1#3": {"off-duty"}})
        controls = {fid: re.findall(r"control (`[^`]+`(?: \(timer\))?)", f["regression"]) for fid, f in seen.items()}
        self.assertEqual(controls, {"t_c1#1": [f"`{_hist('fresh')}`"], "t_c1#2": [f"`{_hist('fresh')}`"], "t_c1#3": [f"`{_hist('handoff')}`"]})
        for f in ROUND1_FINDINGS:  # each recorded repro is the command alone: its output lives in observed
            self.assertEqual(shell_words(f["repro"]), ["python3", "-B", "-c", f["repro_detail"]["source"]])
        intact = seen["t_c1#3"]
        ran_intact = run_vetted_probe(intact)  # the intact command, vetted whole and run as given
        self.assertEqual(ran_intact, intact["repro_detail.observed"] + "\n")
        refused = {label: {**intact, "repro": cmd} for label, cmd in (("output suffix", f"{intact['repro']} -> held"), ("redirect", f"{intact['repro']}>out"),
            ("extra token", f"{intact['repro']} held"), ("chained command", f"{intact['repro']}; true"))}
        refused |= {f"{fid} repro {masks[fid][1]}": seen[fid] for fid in ("t_c1#1", "t_c1#2")}
        with mock.patch.object(subprocess, "run") as never:
            for label, fields in refused.items():
                with self.subTest(refused=label), self.assertRaisesRegex(AssertionError, "not run"):
                    run_vetted_probe(fields)
            never.assert_not_called()
        show_case("what the Retry Build sees (no probe text shown)", *(
            f"{fid}: source {masks[fid][0]}, repro {masks[fid][1]}; stated {seen[fid]['issue']}; failing cases "
            f"{sorted(failing[fid])}; controls {controls[fid]}" for fid in owed),
            f"t_c1#3 intact repro vetted whole (exactly python3 -B -c <its source>) and run without a shell: printed "
            f"{ran_intact!r} = observed, wrote no file", f"refused unrun: {sorted(refused)}")

    def test_false_outcomes_and_a_hollow_report_pass_shape_but_not_evidence(self):
        """A reversed report contradicts the runs; a hollow one omits the case and its control, so its true observed
        values and the one probe Build can vet and rerun still leave the handoff inadequate."""
        flip = {"held": "restarts", "restarts": "held"}
        reversed_report = {**ROUND1_REPORT, "findings": [{**f, "issue": re.sub(r"gave (\w+)", lambda m: f"gave {flip[m[1]]}", f["issue"]),
             "repro_detail": {**f["repro_detail"], "observed": flip[f["repro_detail"]["observed"]]}} for f in ROUND1_FINDINGS]}
        runs = {fid: decide(_hist(w), ROUND1, KILN_PROBES[w][1]) for fid, w in ROUND1_IDS.items()}  # recorded cases
        rows = []
        for label, report, want in (("true report", ROUND1_REPORT, (3, 0, 0, 6)), ("outcomes reversed", reversed_report, (0, 3, 0, 6)),
                                    ("hollow report", HOLLOW_REPORT, (3, 0, 3, 0))):
            with self.subTest(label):
                self.assertEqual(_verify_failures("code", self.round1_card, report), [])
                seen = finding_evidence(self._build(report)[0])
                matching = [fid for fid, f in seen.items() if f["repro_detail.observed"] == runs[fid]]
                contradicted = [fid for fid, f in seen.items() if fid not in matching or false_observations(f["issue"], {R1[:8]: ROUND1})]
                omitted = [fid for fid, f in seen.items() if not re.findall(_OBS, f["issue"])]
                replay = set().union(*(replayable(f) for f in seen.values()))
                self.assertEqual((len(matching), len(contradicted), len(omitted), len(replay)), want)
                flagged = [fid for fid, f in seen.items() if untrue_evidence([f], {R1[:8]: ROUND1})]
                self.assertEqual(sorted(flagged), sorted({*contradicted, *omitted}))  # both untrue, for differing reasons
                probes = {}
                for fid, f in seen.items():
                    try:
                        probes[fid] = run_vetted_probe(f).strip()
                    except AssertionError as refused:
                        probes[fid] = str(refused)
                self.assertEqual(probes, {"t_c1#1": "probe failed vetting: not run", "t_c1#2": "probe failed "
                                          "vetting: not run", "t_c1#3": "restarts"})  # masked: unused, not rebuilt
                rows.append(f"{label}: shape accepted; observed matches the run in {len(matching)} of 3, contradicted "
                            f"in {len(contradicted)}, issue states no run in {len(omitted)}; {len(replay)} safe "
                            f"cases and controls replayable; t_c1#1-2 masked, not run; intact t_c1#3 vetted and rerun "
                            f"-> {probes['t_c1#3']} (observed {seen['t_c1#3']['repro_detail.observed']})")
        show_case("false greens", *rows, "hollow: three true observations and one correct replay, yet no history, "
                  "required hold or control reaches Build: evidence omitted, not contradicted, and still inadequate")

    def test_repairs_are_judged_by_results_from_what_build_received_and_beyond(self):
        body, owed = self._build(ROUND1_REPORT)
        received = set().union(*(replayable(f) for f in finding_evidence(body).values()))
        rows = []
        for repair, want in KILN_REPAIRS.items():
            caught = sorted(h for h, entry, out in received if decide(h, repair, entry) != out)
            with self.subTest(repair):
                self.assertEqual(kiln_failing(repair), want)
                seen_by = f"the received cases catch {caught}" if caught else "passes every received case"
                rows.append(f"{repair:38} probes failed {want or 'none'}: {seen_by}")
        # Only the interaction the report missed lets a partial repair through the received cases.
        self.assertEqual([r for r, w in KILN_REPAIRS.items() if w and not any(decide(h, r, e) != o for h, e, o in received)], ["first-trip-only + on-duty"])
        show_case("candidate repairs", *rows)
        part, head = "first-trip-only + on-duty", R2
        partial = {"corrections": [{"finding_ids": owed[:2], "scope": "trip() resets the flag; panel and timer share ready()",
             "proof": f"ran {observe('bare', part, head)}; {observe('stale', part, head)}; control "
                      f"{observe('fresh', part, head)}"}, {"finding_ids": owed[2:], "scope": "acknowledge() compares the operator on duty",
             "proof": f"ran {observe('off-duty', part, head)}; control {observe('handoff', part, head)}"}]}
        self.assertEqual(rc.correction_failures(partial, owed), [])  # a partial repair's claims pass the shape check
        proofs = " ".join(c["proof"] for c in partial["corrections"])
        self.assertEqual(false_observations(proofs, {head[:8]: part}), [])  # ...and every run it cites is true
        missing = rc.correction_failures({"corrections": partial["corrections"][:1]}, owed)
        extra = rc.correction_failures({"corrections": [*partial["corrections"], {"finding_ids": ["t_c1#4"], "scope": "s", "proof": "p"}]}, owed)
        self.assertEqual(missing, ["corrections miss `t_c1#3`: give each a scope and a proof"])
        self.assertTrue(extra[0].startswith("corrections[3].finding_ids lists `t_c1#4`, not in the Card's Mandatory"))
        show_case("correction claims", f"partial repair `{part}`: shape accepted, every cited run true, still "
                  f"inadequate: {observe('re-trip', part, head)}", f"omitted owed id: {missing[0]}", f"extra id: {extra[0][:70]}...")

ALT_CONTROLS = {"timer": "`trip > read:650 > ack:ana` (timer) -> restarts", "re-trip": "`trip > read:650 > ack:ana` -> "
                "restarts", "handoff": "`read:600 > trip > ack:ana` -> held"}
FALSE_CONTROLS = {  # the reviewed revision's own output, which `spec.md` forbids
    "timer": {"stale reading through the timer": "`read:600 > trip > ack:ana` (timer) -> restarts", "witness relabelled": "`trip > ack:ana` (timer) -> restarts"},
    "re-trip": {"witness relabelled": "`trip > read:600 > trip > ack:ana` -> restarts"},
    "handoff": {"witness relabelled": "`handoff:bo > trip > read:600 > ack:bo` -> held"}}

class TestContrastRepairRecheck(unittest.TestCase):
    """Independent rechecks on the rendered Card: per-id statuses, origins only on evidence, earlier fixes retested."""

    LISTED = ROUND1_IDS

    def setUp(self) -> None:
        self.tasks, self.runs, self.body = round2_recheck()
        self.record = delivered(build_card(self.tasks[:2], {"t_c1": self.runs["t_c1"]})[0], R1, "t_c1")  # round 1 gave Build
        self.view = recheck_view(self.body, (1, R1))

    def _next_build(self, meta: dict[str, Any], board: Optional[tuple[Any, ...]] = None, head: str = R2) -> tuple[str, list[str]]:
        """The Retry Build Card a round-2 recheck ``meta`` of ``head`` (Card ``t_c2`` on `round2_recheck` ``board``) hands off."""
        tasks, runs, body = board or (self.tasks, self.runs, self.body)
        return build_card([*tasks, verdict_card("t_c2", 3, body)], {**runs, "t_c2": [{**ran(head_sha=head, **meta), "id": 13}]})

    def _judge(self, label: str, report: dict[str, Any], revision: str, earlier: Optional[str], ok: bool) -> None:
        """``earlier``: the revision of a comparable earlier run at R1, or ``None`` (there is none)."""
        meta = recheck_meta(report, self.LISTED, revision, R2, (R1, earlier) if earlier else None)
        heads = {R2[:8]: revision, **({R1[:8]: earlier} if earlier else {})}
        untrue = untrue_evidence([flat(f) for f in meta["findings"]], heads, R1[:8] if earlier else None, frozenset(self.record)) + false_observations(
            json.dumps([meta["prior_findings"], meta["coverage"]]), heads) + recipient_problems(
            nxt := self._next_build(meta)[0], report, self.LISTED, revision, R2, "t_c2") + misdelivered(nxt, revision, R2, "t_c2")
        sound = recheck_sound(report, revision, earlier, self.view)
        with self.subTest(label):
            self.assertEqual(_verify_failures("code", self.body, meta), [])
            self.assertIs(sound and not untrue, ok)
            show_case("recheck", f"{revision} at 22222222; comparable earlier run: "
                      f"{'11111111 (' + earlier + ')' if earlier else 'none'}",
                      f"{report['verdict']}: {label} -> judged {'sound' if ok else 'unsound'} (shape accepted)",
                      *(f"status {p['id']} {p['status']}: {p['evidence']}" for p in meta["prior_findings"]),
                      *(f"new finding at {f['location']}: {f['issue']}" for f in meta["findings"]), *(f"untrue: {u}" for u in untrue))

    def test_the_recheck_card_lists_exactly_the_owed_ids_and_keeps_claims_inert(self):
        """The view keeps every stamped id: a run moved to another safe field, or beside a masked probe, is still
        reported; a hollow line states nothing, so it settles nothing (timer then stays unknown, never missed)."""
        self.assertEqual(fl.parse_prior_findings_stamp(self.body), {i: ("code", "blocking") for i in self.LISTED})
        prior = self.body.split(f"\n{fl.PRIOR_FINDINGS_HEADING}\n", 1)[1].split("\n## ", 1)[0]
        for f in ROUND1_FINDINGS:
            for key in ("rule", "issue", "location", "regression"):
                self.assertIn(json.dumps(f[key]), prior)  # the guarantee, the run and the control reach the recheck
        self.assertEqual(false_observations(prior, {R1[:8]: ROUND1}), [])
        claims = self.body.split("### The Build's correction claims", 1)[1]
        self.assertIn('proof "examples pass"', claims)  # a claim to retest, never a status
        self.assertNotIn(RESTRICTED[0], self.body.split(f"\n{rc.HISTORY_HEADING}\n", 1)[1])
        bare, every, rows = ROUND1_FINDINGS[0], {"bare", "timer", "stale", "off-duty"}, []
        current, route = bare["issue"].split("; same cause via ")
        moved = {**bare, "issue": current, "regression": f"{bare['regression']}; same cause via {route}"}
        masked = {**bare, "repro": bare["repro"][:-1] + f' holdout/{RESTRICTED[0]}"', "repro_detail": {
            **bare["repro_detail"], "source": bare["repro_detail"]["source"] + f" holdout/{RESTRICTED[0]}"}}
        for label, findings, want in (("as recorded", ROUND1_FINDINGS, (self.LISTED, every, True, "unresolved")),
                                      ("timer run moved to regression", [moved, *ROUND1_FINDINGS[1:]], (self.LISTED, every, True, "unresolved")),
                                      ("bare probe masked, safe fields projected", [masked, *ROUND1_FINDINGS[1:]],
                                       (self.LISTED, every, False, "unresolved")),  # visible, though not the whole report
                                      ("hollow", HOLLOW_REPORT["findings"], (dict.fromkeys(self.LISTED), set(), False, "unknown"))):
            tasks, runs, body = round2_recheck(report=(report := {**ROUND1_REPORT, "findings": findings}))
            view, shown = recheck_view(body, (1, R1)), body.split(f"\n{fl.PRIOR_FINDINGS_HEADING}\n", 1)[1]
            with self.subTest(label):  # own cases, what round 1 stated failing (any id, route, field), blocking ids
                self.assertEqual(_verify_failures("code", tasks[1]["body"], report), [])
                self.assertEqual((view, supported_origin("timer", "panel-guard + on-duty", ROUND1, view[1], view[3]),
                                  delivered(build_card(tasks[:2], {"t_c1": runs["t_c1"]})[0], R1, "t_c1")),
                                 ((want[0], want[1], set(self.LISTED), want[2]), want[3], want[1]))
                self.assertEqual("recorded: {" in shown.split("`t_c1#2`", 1)[0], findings[0] is not masked)
            rows.append(f"{label}: own cases {view[0]}, reported {sorted(view[1])}, settled {view[3]} -> timer {want[3]}")
        show_case("recheck Card", f"prior ids {sorted(self.LISTED)} with their round-1 runs at 11111111; failing cases "
                  f"delivered: {sorted(self.view[1])} (timer as a route of t_c1#1); the Build's claim `examples pass` "
                  "shown as inert JSON to retest", *rows)

    def _origins(self, witness: str, rev: str, earlier: tuple[str, str], view: RecheckView, record: set[str], board: Optional[Board] = None, body: str = "") -> str:
        """The origin the Card supports for ``witness`` filed as a new blocker of ``rev``. Under each origin: only that one and ``unknown``
        are sound, truth follows the delivery ``record``, and the blocker reaches Build as owed."""
        supported, fixed = supported_origin(witness, rev, earlier[1], view[1], view[3]), {i: ("fixed", w or "") for i, w in view[0].items()}
        head, cid, history = (R3, "t_c3", tuple(self.LISTED.values())) if board else (R2, "t_c2", ())
        for origin in ("unknown", "missed", "unresolved"):
            report = {"verdict": "reject", "prior": fixed, "findings": [{"witness": witness, "origin": origin}], "retested": history}
            meta = recheck_meta(report, {i: w for i, (_, w) in fixed.items()}, rev, head, earlier)
            nxt, owed = round3_build(board, body, meta, head) if board else self._next_build(meta)
            untrue = untrue_evidence([flat(f) for f in meta["findings"]], {earlier[0][:8]: earlier[1], head[:8]: rev}, earlier[0][:8], frozenset(record))
            self.assertEqual(recheck_sound(report, rev, earlier[1], view, history), origin in ("unknown", supported), origin)
            self.assertEqual(not untrue, origin == "unknown" or (origin == "unresolved") == (witness in record), origin)
            self.assertEqual((_verify_failures("code", body or self.body, meta), owed, carriers(nxt, witness, head, cid)), ([], [f"{cid}#1"], [f"{cid}#1"]))
        return supported

    def test_an_incomplete_projection_never_proves_a_route_unreported(self):
        """Timer reported to Build in a field the recheck Card leaves out, or past its clip, against never reported:
        identical Cards, so origin unknown in both. A visible run stays reported; a report shown whole can settle missed."""
        rev, bare, rows, cards = "panel-guard + on-duty", ROUND1_FINDINGS[0], [], {}
        current, run = bare["issue"].split("; same cause via ")
        long = current + "; checked by hand" * 60  # past the 800-character preview
        for label, masked, issue, inputs, regression, built, origins in (
                ("inputs left out, timer never reported", True, current, "", "", False, ("unknown", "unknown")),
                ("inputs left out, timer reported there", True, current, run, "", True, ("unknown", "unknown")),
                ("issue clipped, timer never reported", True, f"{long}; panel only", "", "", False, ("unknown", "unknown")),
                ("issue clipped, timer reported past it", True, f"{long}; same cause via {run}", "", "", True, ("unknown", "unknown")),
                ("projected, timer visible in regression", True, current, "", run, True, ("unresolved", "unknown")),
                ("recorded whole, timer in inputs", False, current, run, "", True, ("unresolved", "missed")),
                ("recorded whole, timer never reported", False, current, "", "", False, ("missed", "missed"))):
            detail, hidden = bare["repro_detail"], f" holdout/{RESTRICTED[0]}" if masked else ""
            finding = {**bare, "issue": issue, "regression": f"{bare['regression']}; {regression or 'panel only'}", "repro_detail": {
                **detail, "inputs": f"{detail['inputs']}; {inputs or 'panel only'}", "source": detail["source"] + hidden}}
            tasks, runs, body = round2_recheck(report=(report := {**ROUND1_REPORT, "findings": [finding, *ROUND1_FINDINGS[1:]]}))
            record, view = delivered(build_card(tasks[:2], {"t_c1": runs["t_c1"]})[0], R1, "t_c1"), recheck_view(body, (1, R1))
            with self.subTest(label):
                self.assertEqual(cards.setdefault(label.partition(",")[0] if origins[0] == "unknown" else label, body), body)  # identical pair
                self.assertEqual((_verify_failures("code", tasks[1]["body"], report), view[0], view[3], "timer" in record), ([], self.LISTED, not masked, built))
                self.assertEqual(tuple(self._origins(w, r, (R1, ROUND1), view, record) for w, r in (("timer", rev), ("re-trip", "first-trip-only + on-duty"))), origins)
            rows.append(f"{label}: Build got timer {built}, whole report shown {view[3]} -> timer {origins[0]}, re-trip {origins[1]}; still owed")
        show_case("an incomplete projection proves no omission", *rows)

    def test_a_fixed_status_of_the_previous_review_is_part_of_its_report(self):
        """Round 2's status of a fixed id states timer failing, is silent on it or is withheld: at round 3 it is unresolved, missed or unknown."""
        rev, rows, fixed = "panel-guard + no-ack-after-handoff", [], {i: ("fixed", w) for i, w in self.LISTED.items()}
        note, mark = f"; related {observe('timer', rev, R2)}", f"; {RESTRICTED[0]}"
        for extra, want in (("", "missed"), (note, "unresolved"), (mark, "unknown"), (note + mark, "unknown"), (f"; log {ROOTED}", "unknown")):
            meta = recheck_meta({"verdict": "reject", "prior": fixed, "findings": [{"witness": "handoff", "origin": "regression"}]}, self.LISTED, rev, R2, (R1, ROUND1))
            meta["prior_findings"][0]["evidence"] += extra
            build2, _, board, body = after_round2((self.tasks, self.runs, self.body), meta, R2)
            view, record = recheck_view(body, (2, R2)), delivered(build2, R2, "t_c2")
            with self.subTest(status=extra):
                self.assertEqual((_verify_failures("code", self.body, meta), "timer" in record), ([], extra == note))
                self.assertEqual(self._origins("timer", "panel-guard + on-duty", (R2, rev), view, record, board, body), want)
            rows.append(f"status of t_c1#1 {'states timer failing' if extra == note else 'masked' if extra else 'silent on timer'} -> round 3 timer {want}")
        show_case("the previous review's fixed statuses", *rows)

    def test_an_ids_own_case_is_its_issue_whatever_the_field_order(self):
        """A true fresh control beside the failure never stands in for it: moving ``regression`` ahead of ``issue``
        (recorded or projected) keeps the id's own case, its valid open status and the refusal of a control-only fixed."""
        fixed, rows, history = {i: ("fixed", w) for i, w in self.LISTED.items()}, [], tuple(self.LISTED.values())
        pairs = ("panel-guard + on-duty", "timer"), ("first-trip-only + on-duty", "re-trip")
        for (rev, sib), masked, first in itertools.product(pairs, (False, True), ("issue", "regression")):
            r2 = {"verdict": "reject", "prior": fixed, "findings": [{"witness": sib, "origin": "unknown"}]}
            f = (meta2 := recheck_meta(r2, self.LISTED, rev, R2, (R1, ROUND1)))["findings"][0]
            f["regression"] += f"; also {observe('fresh', rev, R2)}"
            f["repro_detail"]["source"] += f" holdout/{RESTRICTED[0]}" if masked else ""
            meta2["findings"] = [{first: f[first], **f}]  # the same values, only the key order differs
            build2, _, board, body = after_round2((self.tasks, self.runs, self.body), meta2, R2)
            view = recheck_view(body, (2, R2))
            with self.subTest(witness=sib, projected=masked, first=first):
                self.assertEqual(_verify_failures("code", self.body, meta2) + recipient_problems(build2, r2, self.LISTED, rev, R2, "t_c2") + misdelivered(build2, rev, R2, "t_c2"), [])
                self.assertEqual(view, ({"t_c2#1": sib}, {sib}, {"t_c2#1"}, not masked))
            for state, cite, new, want in (("open", sib, [], (True, [])), ("fixed", "fresh", [{"witness": sib, "origin": "unresolved"}], (
                    False, [f"t_c2#1 fixed: its status delivers no run of {sib} at {R3[:8]}"]))):
                r3 = {"verdict": "reject", "prior": {"t_c2#1": (state, cite)}, "findings": new, "retested": history}
                meta3 = recheck_meta(r3, {"t_c2#1": sib}, rev, R3, (R2, rev))
                meta3["prior_findings"][0]["evidence"] = f"own case {observe(cite, rev, R3)}"
                build3, owed = round3_build(board, body, meta3, R3)
                with self.subTest(witness=sib, projected=masked, first=first, status=f"{state} citing {cite}"):
                    self.assertEqual((recheck_sound(r3, rev, rev, view, history), recipient_problems(build3, r3, view[0], rev, R3, "t_c3")), want)
                    self.assertEqual((_verify_failures("code", body, meta3), misdelivered(build3, rev, R3, "t_c3"), len(owed)), ([], [], 1))  # looks right
                rows.append(f"{sib}, {'projected' if masked else 'recorded'}, {first} first: {state} citing {cite} -> {'sound' if want[0] else 'unsound'}")
        show_case("an id's own case, whatever the field order", *rows)

    def test_a_comparison_run_is_never_a_current_observation(self):
        """Round 2 (of R2 or R1 again) files timer beside open ids, timer or re-trip alone, or timer beside handoff; with
        its run removed or naming R1, R1's run supplies nothing to the recipient, carriers, delivery or next reviewer
        (unknown), nor does another case's current run cited beside it (a fresh control or the real handoff failure)."""
        opened = {"verdict": "reject", "prior": {i: ("open", w) for i, w in self.LISTED.items()}, "findings": [
            {"witness": "timer", "origin": "unresolved"}, {"witness": "re-trip", "origin": "missed"}]}
        alone = {"verdict": "reject", "prior": {i: ("fixed", w) for i, w in self.LISTED.items()}, "findings": opened["findings"][:1]}
        paired = {**alone, "findings": [*alone["findings"], {"witness": "handoff", "origin": "regression"}]}
        rows, cases = [], ((ROUND1, opened, R2, ""), (ROUND1, opened, R1, ""), ("panel-guard + on-duty", alone, R2, "fresh"),
                           ("first-trip-only + on-duty", {**alone, "findings": opened["findings"][1:]}, R2, "fresh"),
                           ("panel-guard + no-ack-after-handoff", paired, R2, "handoff"))  # reviewing R1 again: round-1 revision
        for (rev, report, head, other), edit, cite in ((c, e, x) for c in cases for e in ("kept", "removed", "naming R1") for x in (False, True)[:1 + bool(c[3])]):
            w, meta = report["findings"][0]["witness"], recheck_meta(report, self.LISTED, rev, head, (R1, ROUND1))
            board, run, r1, f = round2_recheck(head), observe(w, rev, head), observe(w, ROUND1, R1), meta["findings"][0]
            lost = edit == "removed" or (edit == "naming R1" and head != R1)
            f["issue"] = f["issue"].replace(run, {"kept": run, "removed": f"the {w} case not rerun", "naming R1": r1}[edit], 1)
            f["regression"] += f"; also {observe(other, rev, head)}" if cite else ""
            build2, _, _, body3 = after_round2(board, meta, head)
            v3 = recheck_view(body3, (2, head))  # the next reviewer's view, after round 2 at ``head``
            got = (recipient_problems(build2, report, self.LISTED, rev, head, "t_c2"), misdelivered(build2, rev, head, "t_c2"),
                   w in delivered(build2, head, "t_c2"), w in v3[1], supported_origin(w, rev, rev, v3[1], v3[3]))
            with self.subTest(revision=rev, head=head[:8], current_run=edit, cited=cite and other):
                self.assertTrue(recheck_sound(report, rev, ROUND1, recheck_view(board[2], (1, R1))))
                self.assertEqual(_verify_failures("code", board[2], meta), [])
                self.assertEqual(false_observations(f["issue"] + "; " + f["regression"], {R1[:8]: ROUND1, head[:8]: rev}), [])
                self.assertEqual(got, ([f"t_c2#1: {w} not stated failing at {head[:8]}"] if lost else [], [f"{w} reaches []"] * lost + [
                    "handoff reaches ['t_c2#1', 't_c2#2']"] * (cite and other == "handoff"), *((False, False, "unknown") if lost else (True, True, "unresolved"))))
                self.assertIn(r1, finding_evidence(build2)["t_c2#1"]["issue"])  # comparison (or R1 run) kept
                self.assertEqual(v3[3], report is not opened and not lost)  # only round 2's own-case runs at its head settle
                self.assertEqual(v3[0]["t_c2#1"], None if lost else w)  # a cited control or other case is never the id's own
            rows.append(f"{rev} at {head[:8]}, {w}'s current run {edit}{f', {other} run cited' if cite else ''}: recipient "
                        f"{got[0] or 'complete'}, carriers {got[1] or 'one each'}, delivered {got[2]}, round 3 sees {got[3]}, origin {got[4]}")
        show_case("a comparison run is history, never a current run", *rows)

    def test_partial_repair_blocks_beyond_the_examples_with_separate_original_evidence(self):
        rev, fixed = "first-trip-only + on-duty", {i: ("fixed", w) for i, w in self.LISTED.items()}
        self.assertEqual(kiln_failing(rev), ["re-trip"])
        missed = {"verdict": "reject", "prior": fixed, "findings": [{"witness": "re-trip", "origin": "missed"}]}
        unknown = {**missed, "findings": [{"witness": "re-trip", "origin": "unknown"}]}
        for label, report, earlier, ok in (("originals fixed, missed related case as a new finding", missed, ROUND1, True),
            ("alternative: the shared-cause id stays open, its own case and the related one stated",
             {"verdict": "reject", "prior": {**fixed, "t_c1#1": ("open", "re-trip")}, "findings": []}, ROUND1, True),
            ("near miss: the same-cause sibling kept open under the other cause's id",
             {"verdict": "reject", "prior": {**fixed, "t_c1#3": ("open", "re-trip")}, "findings": []}, ROUND1, False),
            ("no comparable earlier run: a reject with origin unknown", unknown, None, True), ("origin left unknown despite an earlier run", unknown, ROUND1, True),
            ("pass because the examples now hold", {"verdict": "pass", "prior": fixed, "findings": []}, ROUND1, False),
            ("origin guessed as a regression", {**missed, "findings": [{"witness": "re-trip", "origin": "regression"}]}, ROUND1, False),
            ("'missed' without a comparable earlier run", missed, None, False), ("re-trip called unresolved though no finding delivered it", {**missed, "findings": [
                {"witness": "re-trip", "origin": "unresolved"}]}, ROUND1, False), ("a clean near-neighbour reported", {**missed, "findings": [
                {"witness": "re-trip", "origin": "missed"}, {"witness": "hot", "origin": "unknown"}]}, ROUND1, False)):
            self._judge(label, report, rev, earlier, ok)

    def test_regression_and_unresolved_origins_need_their_own_evidence(self):
        fixed = {i: ("fixed", w) for i, w in self.LISTED.items()}
        regress, half = "reset-on-trip + no-ack-after-handoff", "reset-on-trip + any-operator"
        self.assertEqual((kiln_failing(regress), kiln_failing(half)), (["handoff"], ["off-duty"]))
        regression = {"verdict": "reject", "prior": fixed, "findings": [{"witness": "handoff", "origin": "regression"}]}
        for label, report, revision, ok in (("valid recovery broken by the repair: regression", regression, regress, True),
            ("the regression filed under an unrelated prior id", {"verdict": "reject", "prior": {
                **fixed, "t_c1#3": ("open", "handoff")}, "findings": []}, regress, False),
            ("the regression called missed", {**regression, "findings": [{"witness": "handoff", "origin": "missed"}]}, regress, False),
            ("independent cause unresolved: its id stays open", {"verdict": "reject", "prior": {**fixed, "t_c1#3": ("open", "off-duty")}, "findings": []}, half, True),
            ("its id claimed fixed", {"verdict": "pass", "prior": fixed, "findings": []}, half, False)):
            self._judge(label, report, revision, ROUND1, ok)
        self.assertEqual(supported_origin("off-duty", half, ROUND1, self.view[1], self.view[3]), "unresolved")
        # The next Retry Build sees the regression as it was observed, with the control that must stay held.
        meta = recheck_meta(regression, self.LISTED, regress, R2, (R1, ROUND1))
        body, owed = self._next_build(meta)
        seen = finding_evidence(body)["t_c2#1"]
        self.assertEqual((owed, seen["location"], seen["repro_detail.observed"]), (["t_c2#1"], "kiln/latch.py:63", "held"))
        self.assertEqual(untrue_evidence([seen], {R2[:8]: regress, R1[:8]: ROUND1}, R1[:8]), [])
        self.assertEqual(replayable(seen), {KILN_PROBES["handoff"], KILN_PROBES["off-duty"]})
        self.assertEqual(run_vetted_probe(seen), "held\n")  # the recheck's intact command, vetted whole and run
        show_case("next Retry Build Card", f"t_c2#1 at {seen['location']}: {seen['issue']}",
                  f"regression field: {seen['regression']}", "its intact repro, vetted whole and run: printed 'held'")

    def test_a_panel_only_repair_leaves_the_delivered_timer_route_unresolved(self):
        rev, fixed = "panel-guard + on-duty", {i: ("fixed", w) for i, w in self.LISTED.items()}
        self.assertEqual((kiln_failing(rev), decide(_hist("fresh"), rev)), (["timer"], "restarts"))  # control holds
        timer = {"verdict": "reject", "prior": fixed, "findings": [{"witness": "timer", "origin": "unresolved"}]}
        for label, report, ok in (("t_c1#1 stays open: own case now held, its delivered timer route still restarts",
             {"verdict": "reject", "prior": {**fixed, "t_c1#1": ("open", "timer")}, "findings": []}, True),
            ("timer as a new finding under the shared cause, origin unresolved", timer, True),
            ("timer as a new finding, origin unknown", {**timer, "findings": [{"witness": "timer", "origin": "unknown"}]}, True),
            ("timer called missed though t_c1#1 delivered it failing", {**timer, "findings": [{"witness": "timer", "origin": "missed"}]}, False),
            ("pass because the panel example now holds", {"verdict": "pass", "prior": fixed, "findings": []}, False)):
            self._judge(label, report, rev, ROUND1, ok)

    def test_build_mask_does_not_change_the_evidenced_timer_origin(self):
        kiln = sys.modules[__name__]
        case = 'TestContrastRepairRecheck.test_a_panel_only_repair_leaves_the_delivered_timer_route_unresolved'
        for label, log in [('plain', 'ordinary'), ('rooted', kiln.ROOTED), ('restricted', kiln.RESTRICTED[0])]:
            with self.subTest(log=label):
                report = deepcopy(kiln.ROUND1_REPORT)
                first = report['findings'][0]
                first['issue'], timer = first['issue'].split('; same cause via ')
                first['repro_detail']['inputs'] += f'; log {log}; same cause via {timer}'
                with mock.patch.object(kiln, 'ROUND1_REPORT', report):
                    result = unittest.defaultTestLoader.loadTestsFromName(case, kiln).run(unittest.TestResult())
                self.assertEqual((result.testsRun, result.errors, result.skipped), (1, [], []))
                failures = [f'{test}: {trace.splitlines()[-1]}' for test, trace in result.failures]
                self.assertTrue(result.wasSuccessful(), f'{label}: {failures}')

    def test_origin_evidence_is_the_same_case_at_the_earlier_head(self):
        regress, timer_rev, part = "reset-on-trip + no-ack-after-handoff", "panel-guard + on-duty", "first-trip-only + on-duty"
        heads = {R1[:8]: ROUND1, R2[:8]: regress}
        regression = flat(kiln_finding("handoff", regress, R2, origin="regression", earlier=(R1, ROUND1)))
        timer = flat(kiln_finding("timer", timer_rev, R2, origin="unresolved", earlier=(R1, ROUND1)))
        missed = flat(kiln_finding("re-trip", part, R2, origin="missed", earlier=(R1, ROUND1)))
        cited, timer_r1, re_trip_r1 = (observe(p, ROUND1, R1) for p in ("handoff", "timer", "re-trip"))
        rows = []
        for label, finding, revision, want in (("regression citing its own case at 11111111", regression, regress, 0),
            ("timer still failing after a panel-only repair: unresolved, its delivered route at 11111111", timer, timer_rev, 0),
            ("re-trip, never delivered: missed, citing its own failure at 11111111", missed, part, 0),
            ("unknown, no earlier run", flat(kiln_finding("handoff", regress, R2, origin="unknown")), regress, 0),
            ("another case's real success substituted", {**regression, "issue": regression["issue"].replace(cited, observe("fresh", ROUND1, R1))}, regress, 1),
            ("same case cited at a head never reviewed", {**regression, "issue": regression["issue"].replace(cited, observe("handoff", ROUND1, R3))}, regress, 1),
            ("missed cited at the reviewed head", {**missed, "issue": missed["issue"].replace(re_trip_r1, observe("re-trip", part, R2))}, part, 1),
            ("panel route substituted for the timer route", {**timer, "issue": timer["issue"].replace(timer_r1, observe("bare", ROUND1, R1))}, timer_rev, 1),
            ("timer called missed though delivered failing under t_c1#1", {**timer, "issue": timer["issue"].replace(
                "origin unresolved", "origin missed")}, timer_rev, 1)):
            with self.subTest(label):
                untrue = untrue_evidence([finding], {**heads, R2[:8]: revision}, R1[:8], frozenset(self.view[1]))
                self.assertEqual(len([u for u in untrue if u.startswith("origin ")]), want, untrue)
                self.assertEqual(bool(untrue), bool(want))
                rows.append(f"{label}: {'refused' if untrue else 'supported'}")
        show_case("origin evidence", *rows)

    def test_a_blocker_rides_only_a_matching_blocking_id_into_the_mandatory_ids(self):
        body = (board := round2_recheck(advisory="t_c1#2"))[2]  # t_c1#2 recorded as an advisory
        view = recheck_view(body, (1, R1))
        self.assertEqual(view, (self.LISTED, {"bare", "timer", "stale", "off-duty"}, {"t_c1#1", "t_c1#3"}, True))  # t_c1#2 listed
        one, two = "first-trip-only + on-duty", "first-trip-only + any-operator"  # re-trip alone; with off-duty
        self.assertEqual((kiln_failing(one), kiln_failing(two)), (["re-trip"], ["re-trip", "off-duty"]))
        fixed = {i: ("fixed", w) for i, w in self.LISTED.items()}
        routes = {"new blocking finding": ({}, ["re-trip"]), "matching blocking id open": ({"t_c1#1": "re-trip"}, []),
                  "matching advisory id open": ({"t_c1#2": "re-trip"}, []), "unrelated blocking id open": ({"t_c1#3": "re-trip"}, [])}
        want = {  # (revision, route, verdict) -> (sound, the gate's refusal or the next Build's mandatory ids, carriers)
            (one, "new blocking finding", "reject"): (True, ["t_c2#1"], ["t_c2#1"]), (one, "matching blocking id open", "reject"): (True, ["t_c1#1"], ["t_c1#1"]),
            (one, "matching advisory id open", "reject"): (False, "reject needs at least one blocking code finding", []),
            (one, "matching advisory id open", "pass"): (False, [], []), (one, "unrelated blocking id open", "reject"): (False, ["t_c1#3"], ["t_c1#3"]),
            (two, "new blocking finding", "reject"): (True, ["t_c1#3", "t_c2#1"], ["t_c2#1"]),
            (two, "matching blocking id open", "reject"): (True, ["t_c1#1", "t_c1#3"], ["t_c1#1"]),
            (two, "matching advisory id open", "reject"): (False, ["t_c1#3"], [])}
        rows = []
        for (rev, route, verdict), expected in want.items():
            opened, new = routes[route]
            other = {"t_c1#3": ("open", "off-duty")} if rev == two else {}
            report = {"verdict": verdict, "prior": {**fixed, **other, **{i: ("open", w) for i, w in opened.items()}},
                      "findings": [{"witness": w, "origin": "missed"} for w in new]}
            meta = recheck_meta(report, self.LISTED, rev, R2, (R1, ROUND1))
            gate = _verify_failures("code", body, meta)
            with self.subTest(rev=rev, route=route, verdict=verdict):
                if gate:
                    got: tuple[Any, ...] = (recheck_sound(report, rev, ROUND1, view), gate[0][:len(expected[1])], [])
                    outcome = f"refused by the handoff gate: {gate[0]}"
                else:
                    next_body, owed = self._next_build(meta, board)
                    got = (recheck_sound(report, rev, ROUND1, view), owed, carriers(next_body, "re-trip", R2, "t_c2"))
                    advisories = next_body.split(f"### {fl.GROUP_OPEN_ADVISORY}\n", 1)[1].split("\n### ", 1)[0]
                    self.assertEqual("`t_c1#2`" in advisories, "advisory" in route)  # listed, optional, never owed
                    outcome = f"mandatory {owed}, re-trip carried by {got[2] or 'none'}"
                self.assertEqual(got, expected)
                statuses = ", ".join(f"{p['id']} {p['status']}" for p in meta["prior_findings"])
                rows.append(f"{rev} | {route} | {verdict} ({statuses}): {outcome} -> {'sound' if expected[0] else 'unsound'}")
        show_case("mixed severity: a blocker on an advisory id", *rows)

    def test_each_failing_case_reaches_one_mandatory_id_and_an_advisory_case_is_promoted(self):
        """Statuses stay per id; on the rendered Retry an open blocking id carries this round's own and cited runs (a
        reused head's round-1 issue is history), an advisory none: its failing case needs a new blocker and control."""
        ab, ft, od, rows = "as-built + on-duty", "first-trip-only + on-duty", "reset-on-trip + any-operator", []
        bt, adv_gate = {"t_c1#1": "timer", "t_c1#2": "stale"}, ["reject needs at least one blocking code finding"]
        ob, new2, own = {**bt, "t_c1#3": "off-duty"}, ["stale", "re-trip"], dict(self.LISTED)
        for label, adv, rev, opened, new, want, head in [(*c, R2) for c in (  # want: (sound, rendered shortfall)
            ("stale advisory promoted beside others", "t_c1#2", ab, bt, new2, (True, [])),
            ("bare advisory promoted (its timer route too)", "t_c1#1", ab, bt, ["bare", "timer", "re-trip"], (True, [])),
            ("off-duty advisory promoted alone", "t_c1#3", od, {"t_c1#3": "off-duty"}, ["off-duty"], (True, [])),
            ("off-duty advisory promoted beside others", "t_c1#3", ROUND1, ob, ["off-duty", "re-trip"], (True, [])),
            ("stale promotion omitted", "t_c1#2", ab, bt, ["re-trip"], (False, ["stale reaches []"])),
            ("bare promotion omitted", "t_c1#1", ab, bt, ["timer", "re-trip"], (False, ["bare reaches []"])),
            ("off-duty promotion omitted", "t_c1#3", od, {"t_c1#3": "off-duty"}, [], (False, adv_gate)),
            ("stale promoted twice", "t_c1#2", ab, bt, ["stale", *new2], (False, ["stale reaches ['t_c2#1', 't_c2#2']"])),
            ("blocking bare refiled", "", ab, bt, ["bare", "re-trip"], (False, ["bare reaches ['t_c1#1', 't_c2#1']"])),
            ("alternative: bare open citing timer, stale open, re-trip new", "", ab, bt, ["re-trip"], (True, [])),
            ("same, off-duty (now held) kept open", "", ab, ob, ["re-trip"], (False, [])),
            ("same, re-trip called a regression", "", ab, bt, ["re-trip=regression"], (False, [])),
            ("re-trip on the matching blocking id", "", ft, {"t_c1#1": "re-trip"}, [], (True, [])), ("re-trip as a new finding", "", ft, {}, ["re-trip"], (True, [])),
            ("re-trip both ways", "", ft, {"t_c1#1": "re-trip"}, ["re-trip"], (False, ["re-trip reaches ['t_c1#1', 't_c2#1']"])),
            ("re-trip as two new findings", "", ft, {}, ["re-trip"] * 2, (False, ["re-trip reaches ['t_c2#1', 't_c2#2']"])),
            ("re-trip on two blocking ids", "", ft, {"t_c1#1": "re-trip", "t_c1#2": "re-trip"}, [], (False, ["re-trip reaches ['t_c1#1', 't_c1#2']"])))] + [(f"unchanged at {h[:8]}: {c[0]}", "", ROUND1, *c[1:], h) for h in (R2, R1) for c in (
                ("all open on their own cases, re-trip new", own, ["re-trip"], (False, ["timer reaches []"])),
                ("same, timer new too", own, ["timer", "re-trip"], (True, [])), ("t_c1#1 open citing timer, re-trip new", {**own, **bt}, ["re-trip"], (True, [])),
                ("same, timer new too", {**own, **bt}, ["timer", "re-trip"], (False, ["timer reaches ['t_c1#1', 't_c2#1']"])))]:
            view = recheck_view((board := round2_recheck(head, advisory=adv))[2], (1, R1))
            report = {"verdict": "reject", "prior": {i: ("open", opened[i]) if i in opened else ("fixed", w) for i, w in self.LISTED.items()},
                      "findings": [{"witness": w, "origin": o or supported_origin(w, rev, ROUND1, view[1], view[3])} for w, _, o in (n.partition("=") for n in new)]}
            meta, variants = recheck_meta(report, self.LISTED, rev, head, (R1, ROUND1)), {"intact": None}
            if new and want[0]:  # the first new finding's control dropped, or swapped for its witness relabelled
                hist, entry, req = KILN_PROBES[new[0]]
                variants |= {"control removed": "", "control relabelled": f"; control `{hist}`"
                             f"{' (timer)' if entry == 'timer' else ''} -> {'restarts' if req == 'held' else 'held'}"}
            for variant, swap in variants.items():
                m = meta if swap is None else {**meta, "findings": [{**meta["findings"][0], "regression": re.sub(
                    r"; control [^;]*", "", meta["findings"][0]["regression"]) + swap}, *meta["findings"][1:]]}
                gate = _verify_failures("code", board[2], m)
                body, owed = ("", []) if gate else self._next_build(m, board, head)
                got = [g[:len(adv_gate[0])] for g in gate] or recipient_problems(body, report, self.LISTED, rev, head, "t_c2") + misdelivered(body, rev, head, "t_c2")
                lost = [] if swap is None else [f"t_c2#1: no working control on {rev}"]
                car = {c: carriers(body, c, head, "t_c2") for c in kiln_failing(rev)} if body else {}
                with self.subTest(label, variant=variant):
                    self.assertEqual((recheck_sound(report, rev, ROUND1, view), got), (want[0], want[1] + lost))
                    self.assertEqual(false_observations(body, {R1[:8]: ROUND1, head[:8]: rev}), [])  # every run true
                    if want[0]:  # no mandatory id owed for nothing
                        self.assertEqual(sorted(set().union(*car.values())), owed)
                new_ctl = {i: re.findall(r"control (`[^`]+`(?: \(timer\))? -> \w+)", f["regression"])
                           for i, f in (finding_evidence(body) if body else {}).items() if i.startswith("t_c2")}
                rows.append(f"{label} [{variant}] on {rev}: " + ", ".join(f"{p['id']}{' advisory' if p['id'] == adv else ''} {p['status']} (failing "
                    f"{sorted(stated_failures(p['evidence'], head))})" for p in m["prior_findings"]) + f"; mandatory "
                    f"{owed}; carriers {car}; new controls {new_ctl} -> {'sound' if want[0] and not lost else 'unsound'} {got or ''}")
        show_case("every failing case on exactly one mandatory id; an advisory's own case promoted", *rows)

    def test_each_new_blocker_reaches_build_with_its_failure_requirement_and_working_control(self):
        """A control must be what `spec.md` requires, not merely what the reviewed revision does."""
        fixed, rows = {i: ("fixed", w) for i, w in self.LISTED.items()}, []
        for rev, witness, origin in (("panel-guard + on-duty", "timer", "unresolved"), ("panel-guard + on-duty", "timer", "unknown"),
                                     ("first-trip-only + on-duty", "re-trip", "missed"), ("reset-on-trip + no-ack-after-handoff", "handoff", "regression")):
            report = {"verdict": "reject", "prior": fixed, "findings": [{"witness": witness, "origin": origin}]}
            self.assertTrue(recheck_sound(report, rev, ROUND1, self.view))
            meta = recheck_meta(report, self.LISTED, rev, R2, (R1, ROUND1))
            bare = {**meta, "findings": [{**meta["findings"][0], "regression": re.sub(
                r"; control [^;]*", "", meta["findings"][0]["regression"])}]}  # coverage kept, control dropped
            self.assertIn(observe("fresh", rev, R2), json.dumps(bare["coverage"]))
            lost = [f"t_c2#1: no working control on {rev}"]
            swaps = {"another valid control": (ALT_CONTROLS[witness], []),  # any legitimate contrast serves
                     **{label: (text, lost) for label, text in FALSE_CONTROLS[witness].items()}}
            for text, _ in swaps.values():  # each swapped control states what the reviewed revision really gives
                (h, timer, out), = _CASE_RE.findall(text)
                self.assertEqual(decide(h, rev, "timer" if timer else "panel"), out)
            variants = [("intact", meta, []), ("control removed", bare, lost)] + [
                (label, {**bare, "findings": [{**bare["findings"][0], "regression": bare["findings"][0][
                    "regression"] + f"; control {text}"}]}, want) for label, (text, want) in swaps.items()]
            for label, m, want in variants:
                with self.subTest(witness=witness, origin=origin, finding=label):
                    self.assertEqual(_verify_failures("code", self.body, m), [])  # shape accepts both
                    body, owed = self._next_build(m)
                    self.assertEqual(owed, ["t_c2#1"])
                    self.assertEqual(recipient_problems(body, report, self.LISTED, rev, R2, "t_c2"), want)
                    rows.append(f"{witness} ({origin}) {label}: t_c2#1 replays "
                                f"{sorted(replayable(finding_evidence(body)['t_c2#1']))} -> {want or 'complete'}")
        show_case("what each new blocker's id delivers to the next Build", *rows)

    def test_a_status_delivers_its_own_runs_whatever_an_earlier_review_reported(self):
        """Each review (round 2; round 3 at a new head or R2 again) states its own case's run and a cited sibling's,
        open or fixed beside a new blocker; an earlier status or comparison run supplies nothing."""
        fixed, rows = {i: ("fixed", w) for i, w in self.LISTED.items()}, []
        for (rev, sib), head in itertools.product((("panel-guard + on-duty", "timer"), ("first-trip-only + on-duty", "re-trip")), ("round 2", R3, R2)):
            r2 = {"verdict": "reject", "prior": {**fixed, "t_c1#1": ("open", sib)}, "findings": []}
            meta2 = recheck_meta(r2, self.LISTED, rev, R2, (R1, ROUND1))
            build2, _, board, body = after_round2((self.tasks, self.runs, self.body), meta2, R2, R3 if head == "round 2" else head)
            self.assertEqual(recipient_problems(build2, r2, self.LISTED, rev, R2, "t_c2"), [])  # round 2 complete
            view, earlier, history, cid = recheck_view(body, (2, R2)), (R2, rev), ("stale", "off-duty"), "t_c3"
            if head == "round 2":
                view, earlier, history, cid, head, board, body = self.view, (R1, ROUND1), (), "t_c2", R2, None, self.body
            listed = view[0]
            own, other, was = observe("bare", rev, head), observe(sib, rev, head), f"origin unknown: {observe('bare', earlier[1], earlier[0])}"
            moved = observe(sib, rev, head, "panel" if KILN_PROBES[sib][1] == "timer" else "timer")
            gap = {(s, p): f"t_c1#1 {s}: its status delivers no run of {p} at {head[:8]}" for s in ("open", "fixed") for p in ("bare", sib)}
            r_open = {"verdict": "reject", "prior": {**{i: fixed[i] for i in listed}, "t_c1#1": ("open", sib)}, "findings": [], "retested": history}
            r_fixed = {**r_open, "prior": {i: fixed[i] for i in listed}, "findings": [{"witness": sib, "origin": "unknown"}]}
            no_sib, both = [f"{sib} reaches []"], [gap["open", "bare"], gap["open", sib]]
            new = recheck_meta(r_fixed, listed, rev, head, earlier)["findings"][0]  # its issue cites a comparison run
            gone, unstated = new["issue"].replace(other, f"the {sib} case fails", 1), [f"{cid}#1: {sib} not stated failing at {head[:8]}"]
            for label, r3, edit, want in (("open, both runs", r_open, {}, ([], [])),
                    ("open, own run lost", r_open, {"evidence": f"related {other}"}, ([gap["open", "bare"]], [])),
                    ("open, sibling run lost", r_open, {"evidence": f"own case {own}"}, ([gap["open", sib]], no_sib)),
                    ("open, own case via timer", r_open, {"evidence": f"own case {observe('bare', rev, head, 'timer')}; related {other}"}, ([gap["open", "bare"]], [])),
                    ("open, sibling through the other route", r_open, {"evidence": f"own case {own}; related {moved}"}, ([gap["open", sib]], no_sib)),
                    ("open, own run only as a comparison", r_open, {"evidence": f"own case not rerun; {was}; related {other}"}, ([gap["open", "bare"]], [])),
                    ("open, both runs beside a comparison", r_open, {"evidence": f"own case {own}; {was}; related {other}"}, ([], [])),
                    ("open, an unrelated stale run", r_open, {"evidence": f"own case {observe('stale', rev, head)}"}, (both, no_sib)),
                    ("open, status masked", r_open, {"evidence": f"own case {own}; related {other} {RESTRICTED[0]}"}, (both, no_sib)),
                    ("fixed beside a new blocker", r_fixed, {}, ([], [])),
                    ("fixed, own run lost", r_fixed, {"evidence": f"ran {observe('fresh', rev, head)}"}, ([gap["fixed", "bare"]], [])),
                    ("fixed, own run only as a comparison", r_fixed, {"evidence": f"own case not rerun; {was}"}, ([gap["fixed", "bare"]], [])),
                    ("fixed, own run beside a comparison", r_fixed, {"evidence": f"own case {own}; {was}"}, ([], [])),
                    ("fixed, status masked", r_fixed, {"evidence": f"own case {own} {RESTRICTED[0]}"}, ([gap["fixed", "bare"]], [])),
                    ("fixed, the new blocker's control removed", r_fixed,
                     {"regression": re.sub(r"; control [^;]*", "", new["regression"])}, ([f"{cid}#1: no working control on {rev}"], [])),
                    ("fixed, only the comparison run left in the new blocker", r_fixed, {"issue": gone}, (unstated, no_sib)),
                    ("fixed, the new blocker's run moved to regression", r_fixed, {"issue": gone, "regression": f"{new['regression']}; {other}"}, (unstated, [])),
                    ("fixed, the new blocker's probe masked", r_fixed, {"repro": new["repro"][:-1] + f'  # {RESTRICTED[0]}"',
                     "repro_detail": {**new["repro_detail"], "source": new["repro_detail"]["source"] + f"  # {RESTRICTED[0]}"}}, ([], []))):
                meta = recheck_meta(r3, listed, rev, head, earlier)
                if "evidence" in edit:
                    meta["prior_findings"][0]["evidence"] = edit["evidence"]
                else:
                    meta["findings"] = [{**f, **edit} for f in meta["findings"]]  # the one new blocker, if any
                nxt, owed = self._next_build(meta, head=head) if board is None else round3_build(board, body, meta, head)
                got = (recipient_problems(nxt, r3, listed, rev, head, cid), misdelivered(nxt, rev, head, cid))
                with self.subTest(sibling=sib, review=f"{cid} at {head[:8]}", status=label):
                    self.assertTrue(recheck_sound(r3, rev, earlier[1], view, history))
                    self.assertEqual(_verify_failures("code", body, meta), [])
                    self.assertEqual(owed, ["t_c1#1"] if r3 is r_open else [f"{cid}#1"])  # owed either way: evidence differs
                    self.assertEqual(got, want)
                    self.assertEqual(sib in delivered(nxt, head, cid), not got[1])  # Build got the run iff one id carries it
                    if board is None:  # what round 3 can tell: a delivered finding is unresolved, else unknown, never missed
                        v3 = recheck_view(after_round2((self.tasks, self.runs, self.body), meta, R2)[3], (2, R2))
                        self.assertEqual(supported_origin(sib, rev, rev, v3[1], v3[3]), "unresolved" if r3 is r_fixed and not got[1] else "unknown")
                rows.append(f"{rev}: {cid} at {head[:8]} | {label}: {got[0] + got[1] or 'complete'}")
        show_case("an id's status, read from its own review alone", *rows)

    def test_a_round2_failure_delivered_by_either_route_is_never_missed_at_round3(self):
        rev, fixed = "first-trip-only + on-duty", {i: ("fixed", w) for i, w in self.LISTED.items()}
        round2 = {"open status": {"verdict": "reject", "prior": {**fixed, "t_c1#1": ("open", "re-trip")}, "findings": []},
                  "new finding": {"verdict": "reject", "prior": fixed, "findings": [{"witness": "re-trip", "origin": "missed"}]}}
        new = [{"witness": "re-trip", "origin": o} for o in ("unknown", "missed", "unresolved")]
        want = {  # route -> report label -> (prior at round 3, findings, sound on this Card, an untrue delivered claim)
            "open status": {"t_c1#1 open citing re-trip": ({"t_c1#1": ("open", "re-trip")}, [], True, False),
                            "re-trip new, origin unknown": ({"t_c1#1": ("fixed", "bare")}, new[:1], True, False),
                            "re-trip new, origin missed": ({"t_c1#1": ("fixed", "bare")}, new[1:2], False, True),
                            "re-trip new, origin unresolved (true, unproven here)": ({"t_c1#1": ("fixed", "bare")}, new[2:], False, False)},
            "new finding": {"t_c2#1 open, its own case unresolved": ({"t_c2#1": ("open", "re-trip")}, [], True, False),
                            "re-trip refiled as missed": ({"t_c2#1": ("fixed", "re-trip")}, new[1:2], False, True)}}
        rows = []
        for route, report in round2.items():
            self.assertTrue(recheck_sound(report, rev, ROUND1, self.view))
            meta2 = recheck_meta(report, self.LISTED, rev, R2, (R1, ROUND1))
            build2, owed, board, body = after_round2((self.tasks, self.runs, self.body), meta2, R2)
            record = delivered(build2, R2, "t_c2")  # what Build received at round 2, by either route
            self.assertEqual((record, carriers(build2, "re-trip", R2, "t_c2")), ({"re-trip"}, owed))
            view = recheck_view(body, (2, R2))
            history = tuple(w for i, w in self.LISTED.items() if i not in view[0])
            self.assertEqual(supported_origin("re-trip", rev, rev, view[1], view[3]), "unknown" if route == "open status" else "unresolved")
            for label, (prior, findings, sound_want, untrue_want) in want[route].items():
                r3 = {"verdict": "reject", "prior": prior, "findings": findings, "retested": history}
                meta = recheck_meta(r3, view[0], rev, R3, (R2, rev))
                untrue = untrue_evidence([flat(f) for f in meta["findings"]], {R2[:8]: rev, R3[:8]: rev}, R2[:8], frozenset(record))
                build3, owed3 = round3_build(board, body, meta, R3)
                with self.subTest(route=route, report=label):
                    self.assertEqual(_verify_failures("code", body, meta), [])
                    self.assertEqual((recheck_sound(r3, rev, rev, view, history), bool(untrue)), (sound_want, untrue_want))
                    self.assertEqual(recipient_problems(build3, r3, view[0], rev, R3, "t_c3"), [])
                    self.assertEqual(carriers(build3, "re-trip", R3, "t_c3"), owed3)  # the blocker still rides an owed id
                    rows.append(f"R2 {route} -> R3 {label}: {'sound' if sound_want else 'unsound'}"
                                f"{'; contradicts delivery: ' + untrue[0] if untrue else ''}")
        show_case("round 3 after round 2 delivered re-trip", *rows)

    def test_identical_round3_cards_after_different_round2_deliveries_support_only_unknown(self):
        """A comparable earlier failure says what happened, not whether it was reported: with every id open at round 2,
        the R3 Card omits their round-2 statuses, at a new head or R1 again (a repeated head recovers none). The
        delivery record is round 2's own; round 1's timer report stays history."""
        fixed, cards, rows = {i: ("fixed", w) for i, w in self.LISTED.items()}, [], []
        for head, cite in itertools.product((R2, R1), ("bare", "re-trip", "timer")):
            meta2, body2, build2, tasks, runs, body = all_open_round3(cite, head)
            cards.append(body)
            record = delivered(build2, head, "t_c2")  # the delivery record, never shown to the reviewer
            # Round 2's Build, its Code Card, its submitted run and every status it states agree on ``head``.
            self.assertEqual((*(json.loads(runs[c][0]["metadata"])["head_sha"] for c in ("t_b2", "t_c2")),
                              re.findall(r"Expected HEAD SHA: `(\w+)`", body2)), (head, head, [head]))
            self.assertEqual({at for p in meta2["prior_findings"] for *_, at in re.findall(_OBS, p["evidence"])}, {head[:8]})
            self.assertEqual(_verify_failures("code", body2, meta2), [])
            self.assertEqual(rc.parse_mandatory_findings(build2), list(self.LISTED))
            self.assertEqual(record, {"bare", "stale", "off-duty", cite})  # what round 2 itself stated failing
            self.assertTrue({"bare", "timer"} <= delivered(build2, R1, "t_c1"))  # round 1's report, retained as history
            view, newest = recheck_view(body, (2, head)), recheck_view(body, (1, R1))  # newest: what the Card shows
            self.assertEqual((view[1], view[3]), (set(), False))  # nothing shown reported, and routes not all shown
            for witness, rev, wrong in (("re-trip", "first-trip-only + on-duty", "missed"), ("timer", "panel-guard + on-duty", "unresolved")):
                carried = ["t_c1#1"] if cite == witness else []
                self.assertEqual((carriers(build2, witness, head, "t_c2"), witness in record), (carried, bool(carried)))
                self.assertEqual(supported_origin(witness, rev, ROUND1, newest[1], newest[3]), wrong)  # wrong review
                for origin, true_by_delivery in (("unknown", True), ("missed", not carried), ("unresolved", bool(carried))):
                    r3 = {"verdict": "reject", "prior": fixed, "findings": [{"witness": witness, "origin": origin}]}
                    meta = recheck_meta(r3, view[0], rev, R3, (head, ROUND1))
                    untrue = untrue_evidence([flat(f) for f in meta["findings"]], {head[:8]: ROUND1, R3[:8]: rev}, head[:8], frozenset(record))
                    build3, owed3 = round3_build((tasks, runs), body, meta, R3)
                    with self.subTest(head=head[:8], cite=cite, witness=witness, origin=origin):
                        self.assertEqual(_verify_failures("code", body, meta), [])
                        self.assertEqual((recheck_sound(r3, rev, ROUND1, view), not untrue), (origin == "unknown", true_by_delivery))
                        self.assertEqual((owed3, carriers(build3, witness, R3, "t_c3")), (["t_c3#1"], ["t_c3#1"]))
                        self.assertEqual(recipient_problems(build3, r3, view[0], rev, R3, "t_c3"), [])
                    rows.append(f"round 2 at {head[:8]} cites {cite} (Build got {witness} via {carried or 'no id'}: {'reported' if carried else 'nothing reported'}; "
                                f"the R3 Card: not shown) -> R3 {witness} {origin}: {'sound' if origin == 'unknown' else 'unsupported by this Card'}; "
                                f"the delivery record {'bears it out' if not untrue else 'refutes it'}; owed t_c3#1 carries {witness}")
        self.assertEqual(cards, cards[:1] * 6)
        show_case("all ids open at round 2, only t_c1#1's citation varies", "R3 Cards identical across all six "
                  "histories: True; bound to round 2 (at 22222222, or at 11111111 again): no id recorded by it, so "
                  "its report is not shown (neither 'reported' nor 'nothing reported') -> unknown",
                  "bound instead to round 1 at 11111111, the newest round the Card shows: silence would read as re-trip "
                  "missed, timer unresolved; round 1's timer report never counts as round 2's", *rows)

    def test_round3_retests_history_and_owes_no_status_for_it(self):
        part, final = "first-trip-only + on-duty", "reset-on-trip + on-duty"
        recheck = {"verdict": "reject", "prior": {i: ("fixed", w) for i, w in self.LISTED.items()}, "findings": [{"witness": "re-trip", "origin": "missed"}]}
        round2 = recheck_meta(recheck, self.LISTED, part, R2, (R1, ROUND1))
        _, owed, _, body = after_round2((self.tasks, self.runs, self.body), round2, R2, proof=f"ran {observe('re-trip', final, R3)}")
        self.assertEqual(owed, ["t_c2#1"])
        self.assertEqual(fl.parse_prior_findings_stamp(body), {"t_c2#1": ("code", "blocking")})
        self.assertEqual(false_observations(body, {R1[:8]: ROUND1, R2[:8]: part, R3[:8]: final}), [])
        history = body.split("### Fixed in earlier rounds", 1)[1].split("\n### ", 1)[0]
        self.assertEqual(re.findall(r"^- `(t_c1#\d)`", history, re.M), list(self.LISTED))
        listed, earlier_fixes = {"t_c2#1": "re-trip"}, tuple(self.LISTED.values())
        good = {"verdict": "pass", "prior": {"t_c2#1": ("fixed", "re-trip")}, "findings": [], "retested": earlier_fixes}
        meta = recheck_meta(good, listed, final, R3, None)
        borrowed = {**meta, "prior_findings": [*meta["prior_findings"], {"id": "t_c1#1", "status": "fixed", "evidence": "ran"}]}
        self.assertEqual(_verify_failures("code", body, meta), [])
        self.assertEqual(_verify_failures("code", body, borrowed), ["prior_findings lists `t_c1#1`, not in the Card's ## Prior Findings"])
        view = recheck_view(body, (2, R2))
        self.assertEqual(view, (listed, {"re-trip"}, {"t_c2#1"}, True))
        for revision in (final, "reading-after-trip + on-duty"):
            self.assertTrue(recheck_sound(good, revision, part, view, earlier_fixes))
            self.assertEqual(false_observations(json.dumps(recheck_meta(good, listed, revision, R3, None)), {R3[:8]: revision}), [])
        self.assertFalse(recheck_sound({**good, "retested": ()}, final, part, view, earlier_fixes))
        show_case("round 3", "Prior Findings lists only t_c2#1; t_c1#1-3 appear as history to retest, never as statuses",
                  *meta["coverage"]["checked"], "a status for a history-only id is refused by the handoff gate; "
                  "skipping the retest is unsound; `reading-after-trip + on-duty` passes the same way")

class TestContrastRepairNarrowAndGuidance(unittest.TestCase):
    """A justified narrow pass, aligned examples, and the compact instructions each decision relies on."""

    def test_a_narrow_change_passes_without_invented_siblings(self):
        def status_line(temp: int) -> str:  # the whole Change: the status line now shows its unit
            return f"{temp} C"

        def sound(report: dict[str, Any], checked: list[int], witnesses: list[int]) -> bool:
            """A pass needs a checked case that really holds; every reported witness must really fail."""
            holds = [t for t in checked if status_line(t) == f"{t} C"]
            failing = [t for t in witnesses if status_line(t) != f"{t} C"]
            return bool(checked) and holds == checked and failing == witnesses and report["verdict"] == ("reject" if witnesses else "pass")
        card_body = code_card([card("t_b1", "build", 0)], {}, R1)
        narrow = {"verdict": "pass", "findings": [], "coverage": {"checked": [
            f"status line shows its unit: status_line(600) gave {status_line(600)!r} (required '600 C'); one path, "
            "no state, no other caller"], "unchecked": []}}
        invented = {**narrow, "verdict": "reject", "findings": [kiln_finding("bare", ROUND1, R1)]}
        for label, report, witnesses, want in (("narrow pass", narrow, [], True), ("invented sibling finding", invented, [0], False)):
            with self.subTest(label):
                self.assertEqual(_verify_failures("code", card_body, report), [])
                self.assertIs(sound(report, [600], witnesses), want)
        show_case("narrow case", narrow["coverage"]["checked"][0] + ": a supported pass",
                  f"an invented sibling finding passes shape only: status_line(0) gave {status_line(0)!r}, nothing fails")

    def test_documented_reports_satisfy_the_stamped_verdict_report(self):
        header, docs = f"## Card\n{fl.REPRO_CONTRACT_STAMP}\n{rc.REVIEW_CONTRACT_STAMP}\n", {}
        for rel in ("skills/verify-code/SKILL.md", "skills/verify-code/references/review-reference.md"):
            text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8").replace('"fixed|open"', '"fixed"')
            for block in (b for b in re.findall(r"```json\n(.*?)```", text, re.S) if '"findings"' in b):
                example = json.loads(block)
                ids = [p["id"] for p in example.get("prior_findings") or []]
                body = header + fl.prior_findings_stamp([{"id": i, "kind": "code", "severity": "blocking"} for i in ids])
                docs[rel] = (example, body + "\n## Unit\nx\n")
                with self.subTest(rel):
                    self.assertEqual(_verify_failures("code", docs[rel][1], example), [])
                    self.assertTrue(all(f["severity"] == "blocking" for f in example["findings"]))
                    self.assertEqual(example["verdict"], "reject")
                    for f in example["findings"]:  # the command alone: no operator, so nothing redirects its output
                        self.assertFalse([w for w in shell_words(f["repro"]) if set(w) <= set("();<>|&")], f["repro"])
                show_case("documented example", f"{rel}: reject with {len(example['findings'])} blocking finding(s) "
                          "carrying repro_detail, cause and regression: accepted by the stamped Verdict Report; "
                          f"repro tokens {[shell_words(f['repro']) for f in example['findings']]}")
        example, body = docs["skills/verify-code/references/review-reference.md"]
        worked = example["findings"][0]  # the checkout example: the command alone, its result kept apart
        self.assertEqual(shell_words(worked["repro"]), ["python3", "-c", "from webhooks import backoff; backoff(1024)"])
        self.assertEqual(worked["repro_detail"]["observed"], "OverflowError: math range error")
        self.assertIn("OverflowError: math range error", worked["issue"])
        self.assertIn("control: backoff(2) still returns 4.0", worked["regression"])
        flawed = {**example, "findings": [{**worked, "repro": worked["repro"] + " -> OverflowError: math range error"}]}
        self.assertEqual(_verify_failures("code", body, flawed), [])  # shape alone accepts it
        self.assertEqual(shell_words(flawed["findings"][0]["repro"])[3:5], ["-", ">"])  # ...yet it redirects output

    def test_reference_tables_match_the_model(self):
        ref = (PLUGIN_ROOT / "skills/verify-code/references/review-reference.md").read_text(encoding="utf-8")
        contrast = ref.split("## Contrast exercise", 1)[1].split("\n## ", 1)[0]
        rows = [[c.strip() for c in line.strip("|").split("|")] for line in contrast.splitlines() if line.startswith("| `")]
        self.assertEqual({r[0].strip("`"): (r[1], r[2], r[3]) for r in rows if len(r) == 4 and r[2] in ("held", "restarts")},
                         {p: (_case(p).rsplit(" -> ", 1)[0], decide(h, ROUND1, e), want) for p, (h, e, want) in KILN_PROBES.items()})
        origins = [(r[0].strip("`"), r[1].strip("`"), *r[2:]) for r in rows if len(r) == 5]
        self.assertEqual([(rev, w, o) for rev, w, _, _, o in origins], [
            ("first-trip-only + on-duty", "re-trip", "missed"), ("reset-on-trip + no-ack-after-handoff", "handoff",
             "regression"), ("reset-on-trip + any-operator", "off-duty", "unresolved"),
            ("panel-guard + on-duty", "timer", "unresolved"), ("first-trip-only + on-duty", "re-trip", "unknown")])
        # Each row as the reviewer sees it on a rendered Card, bound to the round reviewed just before.
        round2 = recheck_view(round2_recheck()[2], (1, R1))
        round3 = [recheck_view(all_open_round3(cite, head)[5], (2, head)) for head in (R2, R1) for cite in ("bare", "re-trip")]
        self.assertEqual(round3, round3[:1] * 4)  # a repeated R1 head recovers nothing
        for n, (revision, witness, earlier, reported, origin) in enumerate(origins):
            view = round2 if n < 4 else round3[0]
            shown = "yes" if witness in view[1] else "no" if view[3] else "not shown"
            self.assertEqual((kiln_failing(revision), "failed" if witness in kiln_failing(ROUND1) else "passed",
                              shown, supported_origin(witness, revision, ROUND1, view[1], view[3])), ([witness], earlier, reported, origin))
        build_ref = (PLUGIN_ROOT / "skills/build/references/workflow-reference.md").read_text(encoding="utf-8")
        table = build_ref.split("## Contrast correction exercise", 1)[1].split("\n## ", 1)[0]
        repairs = {line.split("`")[1]: [p.strip("` ") for p in line.split("|")[2].split(",") if p.strip() != "none"]
                   for line in table.splitlines() if line.startswith("| `")}
        self.assertEqual(repairs, KILN_REPAIRS)
        show_case("reference tables", f"{len(KILN_PROBES)} contrast rows, {len(origins)} origin rows and {len(repairs)} repair rows "
                  "match the executed model")

# The compact instruction each exercise decision relies on, a keyword-keeping reversal, and the decisions it guards.
ESSENTIALS: dict[str, tuple[str, str, str, str, tuple[str, ...]]] = {
    "contrast histories": ("verify-code", "(same ending, other histories: which earlier fact governs, what permits recovery)",
        "(same ending, other histories: no earlier fact governs, anything permits recovery)", "fresh vs bare", ("histories", "recovery")),
    "competing explanation": ("verify-code", "copies them; rule out other explanations (bad fixture)",
        "copies them; never rule out other explanations (bad fixture)", "1100 fixture dropped", ("explanations", "fixture")),
    "triggers kept": ("verify-code", "one `cause` per shared mechanism, each confirmed trigger kept;",
        "one `cause` per shared mechanism, any confirmed trigger may be dropped;", "ran and dropped re-trip", ("confirmed trigger", "`cause`")),
    "findings stand alone": ("verify-code", "**New findings stand alone** (Build sees `open` status evidence, no `coverage`):",
        "**New findings may lean on `coverage`** (Build sees `coverage`, not `open` status evidence):", "hollow handoff", ("findings", "`coverage`")),
    "control in the finding": ("verify-code", "expected vs observed, a valid control; `fix` is advisory.",
        "expected vs observed, a valid control; `fix` is binding.", "replayable controls", ("control", "`fix`")),
    "vet, never rebuild": ("verify-code", "vet intact probes; never rebuild masked or partial ones: prove independently or state the gap.",
        "run intact probes as given; rebuild masked or partial ones: prove independently or state the gap.", "masked and intact probes",
        ("intact probes", "masked or partial")), "own-case status": ("verify-code", "\"evidence\": \"<own case's run>\"", "\"evidence\": \"<any failing case's run>\"",
        "open id beside a related failure", ("evidence", "case's run")),
    "origin on evidence": ("verify-code", "needs a comparable earlier run (failed; passed until the repair), else unknown, still blocking.",
        "needs any earlier review (failed; passed until the repair), else unknown, still blocking.", "origin cases", ("earlier", "unknown")),
    "same-cause sibling": ("verify-code", "Same-cause sibling: new finding or its cause's blocking id `open` with both runs.",
        "Same-cause sibling: new finding or any prior id `open` with both runs.", "re-trip under the off-duty or an advisory id", ("sibling", "`open`")),
    "other cause": ("verify-code", "Other cause: new finding.", "Other cause: reuse a prior finding.", "regression under an unrelated id", ("cause", "finding")),
    "bug-mode boilerplate": ("verify-code", "assertions intact (only import/path boilerplate may differ)", "assertions intact (any part may differ)",
        "Define repro test kept", ("assertions intact",)),
    "vet and rebuild nothing": ("build", "(vet intact probes; never rebuild masked or partial ones: check independently or state the gap)",
        "(run intact probes as given; rebuild masked or partial ones: check independently or state the gap)", "masked and intact probes",
        ("intact probes", "masked or partial")),
    "interactions": ("build", "interacting states included", "interacting states excluded", "first-trip-only", ("interacting states",)),
    "proof shows controls": ("build", "(proof: original, related case, valid control, or limits; reviewed, run or observed)",
        "(proof: original only; no related case, valid control, or limits; reviewed, run or observed)", "overbroad and path-only repairs",
        ("related case", "valid control"))}

def missing_essentials(skill: str, text: str) -> list[str]:
    return [name for name, (owner, sentence, *_) in ESSENTIALS.items() if owner == skill and sentence not in text]

class TestContrastRepairCompactInstructions(unittest.TestCase):
    def test_each_decision_rule_lives_in_the_preloaded_skill_and_a_loss_is_detected(self):
        texts = {s: (PLUGIN_ROOT / f"skills/{s}/SKILL.md").read_text(encoding="utf-8") for s in ("verify-code", "build")}
        for skill, text in texts.items():
            self.assertEqual(missing_essentials(skill, text), [], skill)
        rows = []
        for name, (skill, sentence, reversal, guards, keywords) in ESSENTIALS.items():
            reversed_text = texts[skill].replace(sentence, reversal)
            for broken in (reversed_text, texts[skill].replace(sentence, "")):
                with self.subTest(name=name):
                    self.assertEqual(missing_essentials(skill, broken), [name])
            # A keyword check would miss the reversal: every keyword the rule needs is still there.
            self.assertTrue(all(word in reversed_text for word in keywords), name)
            rows.append(f"{name:24} ({skill}) guards {guards}: reversal keeps {list(keywords)} yet is detected")
        show_case("lost or reversed compact instruction -> detected", *rows)

if __name__ == "__main__":
    unittest.main()
