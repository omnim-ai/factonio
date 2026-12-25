"""Contract tests: Build and Code Check skills respect brownfield and external Repositories."""

from __future__ import annotations

import re
import sys
import unittest

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

BUILD = "skills/build/SKILL.md"
BUILD_REF = "skills/build/references/workflow-reference.md"
CODE = "skills/verify-code/SKILL.md"
CODE_REF = "skills/verify-code/references/review-reference.md"

STACKS = ("Rails", "Django", "React", "Go", "Rust")
RULES = ("Pure Core vs Thin Shell", "DB-level constraints", "git `-z` plumbing")
RETIRED_PROSE = re.compile(
    r"(?i:black-?box|diff check|diff verification|fix[- ]rounds?|work units?|verify panel)|"
    r"\bImplementation\b|\bDefinition\b|\b[Rr]epo(?:s|'s)?\b"
)
CODE_SPAN = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
FENCED_BLOCK = re.compile(r"^```.*?^```[^\n]*$", re.M | re.S)
SKILL_VIEW = re.compile(r'skill_view\(name="([^"]*)"')


def _read(rel: str) -> str:
    return (PLUGIN_ROOT / rel).read_text(encoding="utf-8")


def _section(text: str, heading: str, end: str = "\n### ") -> str:
    return text.split(heading, 1)[1].split(end, 1)[0]


def _brownfield(text: str) -> str:
    return text.split("**Brownfield/external Repositories:**", 1)[1].split("\n\n", 1)[0]


class TestBuildSkillDebias(unittest.TestCase):
    def test_orient_lets_target_repository_conventions_govern(self):
        orient = _section(_read(BUILD), "### 1. Orient in the Worktree")
        rule = _brownfield(orient)
        for needle in ("target Repository's", "`AGENTS.md`", "contributing guides", "idioms govern",
                       "where relevant to the diff and stack", "Factonio-internal", *RULES, *STACKS):
            self.assertIn(needle, rule)

    def test_reference_expands_stack_idioms_and_rule_applicability(self):
        orient = _section(_read(BUILD_REF), "\n## Orient (long form)", "\n## ")
        brown = _section(orient, "### Brownfield and external Repositories")
        for needle in ("`AGENTS.md`", "contributing guides", "where relevant to the diff and stack", *RULES):
            self.assertIn(needle, brown)
        for stack in STACKS:
            self.assertRegex(brown, rf"\n\| {stack} \|", stack)
        self.assertIn("only when the diff shells out to `git`", brown)
        contract = _section(_read(BUILD_REF), "\n## Pre-PR verification contract (long form)", "\n## ")
        self.assertIn("applied where relevant to the diff and Repository stack", contract)

    def test_reference_covers_parallel_worktree_ports_and_agents_setup(self):
        orient = _section(_read(BUILD_REF), "\n## Orient (long form)", "\n## ")
        par = _section(orient, "### Parallel Worktrees and clean-Worktree setup")
        for needle in ("`:0`", "`PORT=0`", "env-driven port", "never hardcode a localhost port",
                       "Clean-Worktree setup in `AGENTS.md`", "gitignored", "dependency-install", "test commands"):
            self.assertIn(needle, par)


class TestCodeCheckSkillDebias(unittest.TestCase):
    def test_checklist_respects_target_repository_idioms(self):
        checklist = _section(_read(CODE), "## Review Checklist", "\n## ")
        rule = _brownfield(checklist)
        for needle in ("target Repository's own `AGENTS.md`", "contributing guides", "idioms",
                       "items 12-13", "DB-level constraints", "Pure Core vs Thin Shell", "git `-z` plumbing",
                       "only if `.factonio/` exists", "where relevant to the diff and stack",
                       "never rejecting idiomatic", "Factonio-internal", *STACKS):
            self.assertIn(needle, rule)
        self.assertLess(checklist.index("**Brownfield/external Repositories:**"), checklist.index("1. **Exact HEAD"))

    def test_reference_lists_real_findings_and_false_positives_per_stack(self):
        ref = _read(CODE_REF)
        brown = _section(ref, "### Brownfield and external Repositories", "\n## ")
        self.assertIn("| Stack | Real finding | False-positive rejection to avoid |", brown)
        for stack in (*STACKS, "Kotlin"):
            self.assertRegex(brown, rf"\n\| {stack} \|", stack)
        for needle in ("Item 12 (DB-level constraints)", "Item 13 (Pure Core vs Thin Shell)", "git `-z` plumbing",
                       "only when `.factonio/` exists", "`AGENTS.md`"):
            self.assertIn(needle, brown)
        self.assertLess(ref.index("### DB/Schema invariants, adapters, ratchets"), ref.index(brown))


class TestDebiasBudgetsAndGlossary(unittest.TestCase):
    def test_skills_keep_headroom(self):
        from factonio.evals.eval_skills import CHARS_PER_TOKEN, DEFAULT_SOFT_TOKENS, measure_skill_bloat

        for rel in (BUILD, CODE):
            with self.subTest(skill=rel):
                res = measure_skill_bloat(PLUGIN_ROOT / rel)
                self.assertEqual(res["status"], "ok", res)
                self.assertLessEqual(res["estimated_tokens"], DEFAULT_SOFT_TOKENS)
                self.assertLessEqual(res["chars"], DEFAULT_SOFT_TOKENS * CHARS_PER_TOKEN)

    def test_glossary_prose_and_no_foreign_skill_view(self):
        self.assertTrue(RETIRED_PROSE.search(CODE_SPAN.sub("", "the per-repo Blackbox pass")))
        for rel in (BUILD, BUILD_REF, CODE, CODE_REF):
            text = _read(rel)
            with self.subTest(path=rel):
                self.assertEqual(RETIRED_PROSE.findall(CODE_SPAN.sub("", text)), [])
                if rel.endswith("SKILL.md"):
                    own = "factonio:" + rel.split("/")[1]
                    names = SKILL_VIEW.findall(FENCED_BLOCK.sub("", text))
                    self.assertTrue(names)
                    self.assertEqual([n for n in names if n != own], [])


if __name__ == "__main__":
    unittest.main()
