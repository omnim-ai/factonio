"""Unit `retry-limit-assessment`: at the Retry limit no Build spawns, one read-only assessment Card decides an outcome,
and only the owner's recorded `retry_limit_decision` lets Builds continue (pure core, shells, tool, CLI, gates)."""

from __future__ import annotations

import contextlib
import inspect
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, retry_assessment as ra, retry_wake_notice as wn  # noqa: E402
from tests._repeat_fixtures import (  # noqa: E402
    BLOCKER, CONTROLS, Edit, _add, _corrects, _header, _local, _meta, _open, archive, repeat_board,
)
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _run_cli, _tools  # noqa: E402

D1, D2 = "d_" + "a" * 12, "d_" + "b" * 12
HIDDEN = "/x/plugin-data/factonio/runs/ws/holdout/u1/login.md"


def decision(did: str, choice: str, *, unit: Optional[str] = "u1", card_id: str = "t_as", **ev: Any) -> dict[str, Any]:
    return {"id": did, "decision": "retry_limit_decision", "why": "owner why",
            "evidence": {"schema": 1, "unit": unit, "choice": choice, "assessment_card_id": card_id, **ev}}


def build(stamp: Optional[str] = None, card_id: str = "b") -> dict[str, Any]:
    header = ra.retry_decision_stamp_line(stamp) if stamp else ""
    return {"id": card_id, "phase": "build", "body": f"## Factonio Build Card\n{header}\n## Unit\nwork\n- Retry decision: `{D2}`\n"}


class TestAbsentReasonAndWake(unittest.TestCase):
    """Pure helpers of the dashboard decision (no typed reason: the assessed run's recommendation) and of the wake of
    the driving session. Named to run first: fast and I/O-free, they kill `retry_assessment` and `retry_wake_notice`
    mutants early."""

    SUB = {"platform": "tui", "chat_id": "sess-1", "thread_id": None, "notifier_profile": "default"}

    def test_newest_run_id_is_the_last_runs_positive_integer_id(self):
        self.assertEqual(ra.newest_run_id([{"id": 3}, {"id": 7}]), 7)
        for runs in (None, [], [{"id": 0}], [{"id": -2}], [{"id": True}], [{"id": "7"}], [{"id": 7.0}], [{}],
                     [{"id": 7}, "x"], "runs", [{"id": 7}, {"id": None}]):
            with self.subTest(runs=runs):
                self.assertEqual(ra.newest_run_id(runs), 7 if runs == [{"id": 7}, "x"] else None)

    def test_only_one_attributable_keyed_session_in_the_owning_profile_is_woken(self):
        self.assertEqual(wn.wake_session_key("sess-1", [self.SUB], "default"), "sess-1")
        self.assertEqual(wn.wake_session_key(" sess-1 ", [self.SUB, {"platform": "telegram"}, "x"], "default"), "sess-1")
        refused = {
            "no session stamp": (None, [self.SUB], "default"),
            "blank session stamp": ("  ", [self.SUB], "default"),
            "another session's subscription": ("sess-2", [self.SUB], "default"),
            "another profile": ("sess-1", [self.SUB], "work"),
            "unknown profile": ("sess-1", [self.SUB], None),
            "legacy unowned row": ("sess-1", [{**self.SUB, "notifier_profile": None}], "default"),
            "a thread": ("sess-1", [{**self.SUB, "thread_id": "7"}], "default"),
            "ambiguous": ("sess-1", [self.SUB, {**self.SUB, "chat_id": "sess-3"}], "default"),
            "no subscription": ("sess-1", [], "default"),
            "messaging chat id": ("12345", [{**self.SUB, "platform": "telegram", "chat_id": "12345"}], "default"),
        }
        for name, args in refused.items():
            with self.subTest(name):
                self.assertIsNone(wn.wake_session_key(*args))

    def test_the_notice_names_safe_identity_and_only_the_recorded_action(self):
        row = {"decision_id": "d_" + "a" * 12, "choice": "spec_conflict", "assessment_card_id": "t_as", "workstream": WS,
               "unit": "u1"}
        text = wn.wake_notice(row)
        for needle in ("d_aaaaaaaaaaaa", "(spec_conflict)", "`t_as`", f"`{WS}`", ", Unit `u1`", wn.RESUME["spec_conflict"]):
            self.assertIn(needle, text)
        self.assertNotIn("Unit `", wn.wake_notice({**row, "unit": None}))
        for choice in ra.OUTCOMES:
            self.assertTrue(wn.wake_notice({**row, "choice": choice}).endswith(wn.RESUME[choice] + "."))


class TestStampsAndDecisions(unittest.TestCase):
    def test_stamps_parse_only_from_the_header_and_writers_round_trip(self):
        self.assertEqual(ra.parse_retry_decision_stamp(build(D1)["body"]), D1)
        self.assertIsNone(ra.parse_retry_decision_stamp(build()["body"]))  # a stamp below the header is prose
        self.assertIsNone(ra.parse_retry_decision_stamp(f"## H\n- Retry decision: `{D1}`\n- Retry decision: `{D2}`\n"))
        self.assertEqual(ra.parse_amendment_stamp(f"## H\n- Amendment for decision: `{D2}`\n\n## Brief\n"), D2)
        for bad in ("d_short", "x" + D1, "`d`"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ra.retry_decision_stamp_line(bad)
        self.assertEqual(ra.assessment_idempotency_key("ws", None, "t_b2"), "retry-assessment:ws:-:t_b2")
        self.assertEqual(ra.assessment_idempotency_key("ws", "u1", "t_b2"), "retry-assessment:ws:u1:t_b2")

    def test_a_repeat_that_no_header_can_record_is_refused(self):
        with self.assertRaisesRegex(ValueError, "cannot record the repeated blockers"):
            ra.stamp_repeated_blockers("## H\n- Repeated blockers: ``\n- Repeated blockers: `x`\n- Repeated blockers: `y`\n", ["a#1"])

    def test_the_newest_valid_decision_of_the_unit_governs(self):
        rows = [decision(D1, "complete_fix"), decision(D2, "verification_problem"),
                decision("d_" + "c" * 12, "complete_fix", unit="other"),
                {**decision("d_" + "e" * 12, "complete_fix"), "evidence": {"schema": 2, "unit": "u1"}},
                decision("d_" + "f" * 12, "bogus"), decision("d_" + "9" * 12, "complete_fix", card_id=" ")]
        self.assertEqual(ra.governing_decision(rows, "u1"),
                         {"id": D2, "choice": "verification_problem", "assessment_card_id": "t_as", "why": "owner why"})
        self.assertIsNone(ra.governing_decision(rows, None))
        self.assertEqual(ra.governing_decision([decision(D1, "spec_conflict", unit=None)], None)["id"], D1)
        self.assertFalse(ra.valid_retry_decision({**decision(D1, "complete_fix"), "decision": "note"}, "u1"))


class TestRetryAllowance(unittest.TestCase):
    def allowance(self, builds: list[dict[str, Any]], dec: Optional[dict[str, Any]], amended: bool = False,
                  budget: tuple[bool, str] = (False, "Retry budget exhausted"),
                  runs: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        gov = ra.governing_decision([dec], "u1") if dec else None
        return ra.retry_allowance(builds, 2, gov, amended, budget=budget, runs=runs or {})

    def test_without_a_decision_the_existing_budget_decides_and_its_refusal_is_the_limit(self):
        self.assertEqual(self.allowance([], None, budget=(True, "")),
                         {"allowed": True, "reason": "", "awaiting": None, "limit": False, "decision_id": None})
        refused = self.allowance([], None)
        self.assertEqual((refused["allowed"], refused["limit"], refused["reason"]), (False, True, "Retry budget exhausted"))

    def test_complete_fix_allows_exactly_one_stamped_build(self):
        self.assertTrue(self.allowance([build()], decision(D2, "complete_fix"))["allowed"])
        spent = self.allowance([build(), build(D2)], decision(D2, "complete_fix"))
        self.assertEqual((spent["allowed"], spent["limit"], spent["decision_id"]), (False, True, D2))
        self.assertIn("(1 of 1)", spent["reason"])

    def test_verification_problem_allows_none_and_amendment_choices_wait_for_a_done_amendment(self):
        none = self.allowance([build()], decision(D1, "verification_problem"))
        self.assertEqual((none["allowed"], none["awaiting"], none["limit"]), (False, "none", False))
        for choice in ra.AMENDMENT_CHOICES:
            with self.subTest(choice=choice):
                waiting = self.allowance([build()], decision(D1, choice))
                self.assertEqual((waiting["allowed"], waiting["awaiting"]), (False, "amendment"))
                stamped = [build(D1, f"b{n}") for n in range(3)]
                self.assertTrue(self.allowance(stamped[:2], decision(D1, choice), amended=True)["allowed"])
                spent = self.allowance(stamped, decision(D1, choice), amended=True)
                self.assertEqual((spent["allowed"], spent["limit"]), (False, True))

    def test_an_amended_approach_without_a_positive_limit_allows_nothing(self):
        gov = ra.governing_decision([decision(D1, "different_approach")], "u1")
        self.assertFalse(ra.retry_allowance([], None, gov, True, budget=(True, ""), runs={})["allowed"])
        self.assertFalse(ra.retry_allowance([], 0, gov, True, budget=(True, ""), runs={})["allowed"])

    def test_an_amended_budget_counts_stamped_builds_never_their_reruns(self):
        crashed = {"outcome": "crashed"}
        for choice in ra.AMENDMENT_CHOICES:
            with self.subTest(choice=choice):
                stamped = [build(D1, card_id) for card_id in ("b", "b2", "b3")]
                rerun = self.allowance(stamped, decision(D1, choice), True)
                self.assertEqual((rerun["allowed"], rerun["limit"], rerun["decision_id"]), (False, True, D1))
                self.assertIn("Retry budget exhausted: 2 of 2 retries used", rerun["reason"])
                spared = self.allowance(stamped[:2], decision(D1, choice), True, runs={"b": [crashed] * 9})
                self.assertTrue(spared["allowed"])
                self.assertTrue(self.allowance([build(D2)], decision(D1, choice), True, runs={"b": [crashed] * 3})["allowed"])

    def test_assessment_needs_a_done_newest_build_with_evidence_and_no_unfinished_verify(self):
        done = {"id": "b", "status": " Done "}
        self.assertTrue(ra.can_assess(done, has_evidence=True, unfinished=[]))
        self.assertFalse(ra.can_assess(None, has_evidence=True, unfinished=[]))
        self.assertFalse(ra.can_assess({"status": "running"}, has_evidence=True, unfinished=[]))
        self.assertFalse(ra.can_assess(done, has_evidence=False, unfinished=[]))
        self.assertFalse(ra.can_assess(done, has_evidence=True, unfinished=["t_v"]))
        self.assertEqual((ra.assessment_awaiting("done"), ra.assessment_awaiting("running"),
                          ra.assessment_awaiting(None)), ("owner_decision", "assessment", "assessment"))


LEDGER_BODY = ("## Factonio Retry Assessment Card\n- Unit: `u1`\n\n## Assessment\nx\n\n## Findings Ledger\nGenerated\n\n"
               "### Open: fix in this Change\n- `t_c#1` (lane `code`, round 1, head `x`, kind `code`): rule: r\n"
               "  - issue: a\n- `d_1#2` (lane `mechanical`, round 2, head `x`, kind `code`): rule: r\n\n"
               "### Open: routed to a scenario or verification fix (change no code for these)\n"
               "- `t_b#1` (lane `behavior`, round 1, head `x`, kind `scenario`): rule: r\n")


class TestQuickDirectedCore(unittest.TestCase):
    """Pure policy of a quick Workstream's owner-directed Retry decision (`decision_effect`)."""

    def allowance(self, builds: list[dict[str, Any]], choice: str, *, mode: Optional[str] = "quick",
                  rejected: bool = False, why: str = "owner why", amended: bool = False,
                  runs: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        gov = {**ra.governing_decision([decision(D1, choice)], "u1"), "why": why}
        return ra.retry_allowance(builds, 1, gov, amended, budget=(False, "spent"), runs=runs or {}, mode=mode,
                                  newest_rejected=rejected)

    def test_quick_decision_effect_and_reason_requirement_per_mode(self):
        for mode in ("feature", "bug", "refactor", "perf", "investigate", None, "Quick", ""):
            with self.subTest(mode=mode):
                self.assertEqual([ra.decision_effect(mode, c) for c in ra.OUTCOMES],
                                 ["one_build", "amendment", "amendment", "none"])
                self.assertFalse(any(ra.owner_reason_required(mode, c) for c in ra.OUTCOMES))
                self.assertEqual(ra.owner_reason_failures(mode, "spec_conflict", None), [])
        self.assertEqual([ra.decision_effect("quick", c) for c in ra.OUTCOMES],
                         ["one_build", "directed_build", "directed_build", "none"])
        self.assertEqual(set(ra.EFFECTS), {ra.decision_effect(m, c) for m in ("quick", None) for c in ra.OUTCOMES})
        for why in (None, "", "  \n", 3):
            with self.subTest(why=why):
                failure = ra.owner_reason_failures("quick", "different_approach", why)
                self.assertEqual(len(failure), 1)
                self.assertIn("why is required", failure[0])
        self.assertEqual(ra.owner_reason_failures("quick", "spec_conflict", "stream rows"), [])
        self.assertEqual(ra.owner_reason_failures("quick", "complete_fix", None), [])

    def test_quick_first_build_needs_no_amendment_and_each_further_one_a_fresh_rejection(self):
        for choice in ra.AMENDMENT_CHOICES:
            with self.subTest(choice=choice):
                first = self.allowance([build()], choice)
                self.assertEqual((first["allowed"], first["decision_id"], first["awaiting"]), (True, D1, None))
                self.assertEqual(self.allowance([build()], choice, mode="feature")["awaiting"], "amendment")
                one, two = build(D1, "b1"), build(D1, "b2")
                waiting = self.allowance([build(), one], choice)
                self.assertEqual((waiting["allowed"], waiting["awaiting"], waiting["limit"]), (False, "verify", False))
                self.assertIn("no new Verify rejection", waiting["reason"])
                self.assertTrue(self.allowance([build(), one], choice, rejected=True)["allowed"])
                self.assertFalse(self.allowance([build(), one, build(D2, "x")], choice, rejected=True)["allowed"])
                spent = self.allowance([build(), one, two], choice, rejected=True)
                self.assertEqual((spent["allowed"], spent["limit"], spent["awaiting"]), (False, True, None))
                self.assertIn("are spent", spent["reason"])

    def test_quick_an_unusable_stored_reason_authorizes_nothing(self):
        for why in ("", "   "):
            refused = self.allowance([build()], "spec_conflict", why=why, rejected=True)
            self.assertEqual((refused["allowed"], refused["awaiting"], refused["limit"]), (False, "none", False))
            self.assertIn("records no reason", refused["reason"])
        self.assertTrue(self.allowance([build()], "complete_fix", why="")["allowed"])

    def test_quick_inconclusive_waits_with_budget_left_and_reaches_the_limit_once_spent(self):
        crashed = {"outcome": "crashed"}
        for choice in ra.AMENDMENT_CHOICES:
            one, two = build(D1, "b1"), build(D1, "b2")
            cases = {  # no rejection of the newest Build in any of them
                "one Retry left": ([build(), one], {}, "owner why", ("verify", False)),
                "spent by a Retry": ([build(), one, two], {}, "owner why", (None, True)),
                # Re-runs of one Build Card never spend a Retry (Build Cards are counted, not runs).
                "re-runs leave the Retry": ([build(), one], {"b1": [crashed] * 2}, "owner why", ("verify", False)),
                "blank reason, one Retry left": ([build(), one], {}, " \n", ("none", False)),
                "blank reason, spent": ([build(), one, two], {}, " \n", ("none", False)),
            }
            for name, (builds, runs, why, expected) in cases.items():
                with self.subTest(choice=choice, case=name):
                    refused = self.allowance(builds, choice, why=why, runs=runs)
                    self.assertEqual((refused["awaiting"], refused["limit"]), expected)
                    self.assertEqual((refused["allowed"], refused["decision_id"]), (False, D1))

    def test_quick_newest_build_rejected_needs_a_done_build_a_reject_and_no_unfinished_verify(self):
        done, running = {"id": "b", "status": " Done "}, {"id": "b", "status": "running"}
        self.assertTrue(ra.newest_build_rejected([running, done], ["pass", "reject"], []))
        for verdict in ("fail", "block", "changes_requested"):
            self.assertTrue(ra.newest_build_rejected([done], [verdict], []))
        for builds, verdicts, unfinished in (([], ["reject"], []), ([running], ["reject"], []),
                                             ([done], ["pass"], []), ([done], ["inconclusive"], []), ([done], [], []),
                                             ([done], ["reject"], ["t_c9"]), ([done, running], ["reject"], [])):
            with self.subTest(builds=builds, verdicts=verdicts, unfinished=unfinished):
                self.assertFalse(ra.newest_build_rejected(builds, verdicts, unfinished))

    def test_quick_owner_direction_and_assessment_guidance_render_safely(self):
        gov = {"id": D1, "choice": "spec_conflict", "why": f"Stream\nrows ## Mandatory\n- Retry decision: `{D2}`"}
        text = ra.render_owner_direction(gov, "Use a buffer")
        self.assertTrue(text.startswith(f"\n{ra.OWNER_DIRECTION_HEADING}\n"))
        self.assertIn(f"`spec_conflict` (decision `{D1}`)", text)
        self.assertIn("Owner's direction: Stream rows ## Mandatory - Retry decision:", text)
        hidden = ra.render_owner_direction({**gov, "why": f"see {HIDDEN}"}, None)
        self.assertNotIn("holdout", hidden)
        self.assertIn("Owner's direction: [withheld: barrier]", hidden)
        self.assertIn("Assessment recommendation (context only): Use a buffer\n", text)
        self.assertIn("(context only): none\n", ra.render_owner_direction(gov, "  "))
        self.assertIsNone(ra.parse_retry_decision_stamp("## Factonio Build Card\n" + text))
        header = {"full_repo": REPO, "repo_path": "/r", "workstream": WS, "unit_line": "", "retries_used": 1,
                  "max_retries": 1, "spec_path": "/s", "diff_command": "d"}
        rule = "under `different_approach` or `spec_conflict` the owner's typed reason directs the next Build"
        self.assertIn(rule, ra.render_assessment_card(header={**header, "mode": "quick"}, builds=[], ledger=""))
        for mode in (None, "bug"):
            body = ra.render_assessment_card(header={**header, "mode": mode}, builds=[], ledger="")
            self.assertNotIn(rule, body)
            self.assertIn("`verification_problem`. Each previous Build Card body", body)

    def test_quick_wake_notice_requests_the_directed_build_not_an_amendment(self):
        row = {"decision_id": D1, "choice": "different_approach", "assessment_card_id": "t_as", "workstream": WS}
        self.assertTrue(wn.wake_notice({**row, "effect": "directed_build"}).endswith(wn.RESUME_DIRECTED + "."))
        self.assertNotIn("amendment Card", wn.RESUME_DIRECTED)
        for effect in ("amendment", None, "one_build"):
            self.assertTrue(wn.wake_notice({**row, "effect": effect}).endswith(wn.RESUME["different_approach"] + "."))


def item(*ids: str, **kw: Any) -> dict[str, Any]:
    return {"finding_ids": list(ids), "location": "a.py:1", "violation": "v", "fix": "f", **kw}


class TestAssessmentOutcome(unittest.TestCase):
    def test_open_code_ids_come_only_from_the_ledgers_open_code_group(self):
        self.assertEqual(ra.ledger_open_code_ids(LEDGER_BODY), ["t_c#1", "d_1#2"])
        self.assertEqual(ra.ledger_open_code_ids(LEDGER_BODY.replace("\n", "\r\n")), ["t_c#1", "d_1#2"])
        self.assertEqual(ra.ledger_open_code_ids("## Findings Ledger\n### Fixed in earlier rounds (keep fixed)\n"), [])
        self.assertEqual(ra.ledger_open_code_ids(None), [])
        tight = "\n## Findings Ledger\n### Open: fix in this Change\n- `a#1` (lane `code`, round 1): rule: r\n"
        self.assertEqual(ra.ledger_open_code_ids(tight), ["a#1"])
        self.assertEqual(ra.ledger_open_code_ids(tight.replace("## Findings Ledger", "## Brief")), [])
        self.assertEqual(ra.ledger_open_code_ids("\n### Open: fix in this Change\n- `a#1` (lane `x`\n"
                                                 "\n## Findings Ledger\nnone\n"), [])

    def test_exactly_one_outcome_with_a_why_and_a_complete_inventory_for_complete_fix(self):
        ids = ["t_c#1", "d_1#2"]
        ok = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [item("t_c#1"), item("d_1#2")]}
        self.assertEqual(ra.assessment_handoff_failures(ok, ids), [])
        self.assertEqual(ra.assessment_handoff_failures({"outcome": "spec_conflict", "why": "w", "recommendation": "r"},
                                                        ids), [])
        cases = {
            "metadata.outcome": [None, {}, {"outcome": "complete_fix,spec_conflict", "why": "w"}, {"why": "w"}],
            "metadata.why": [{**ok, "why": "  "}, {"outcome": "spec_conflict", "recommendation": "r"}],
            "non-empty inventory": [{"outcome": "complete_fix", "why": "w"}, {**ok, "inventory": []}],
            "miss open-code ledger ids: d_1#2": [{**ok, "inventory": [item("t_c#1")]}],
            "inventory[0] must be an object": [{**ok, "inventory": ["t_c#1", item(*ids)]}],
            "inventory[0].finding_ids": [{**ok, "inventory": [item(), item(*ids)]},
                                         {**ok, "inventory": [{**item(*ids), "finding_ids": ["t_c#1", " "]}]}],
            "inventory[0].fix": [{**ok, "inventory": [item(*ids, fix="")]}],
        }
        for needle, metas in cases.items():
            for meta in metas:
                with self.subTest(meta=meta):
                    self.assertIn(needle, " ".join(ra.assessment_handoff_failures(meta, ids)))

    def test_every_outcome_needs_a_non_blank_text_recommendation(self):
        ids = ["t_c#1"]
        for outcome in ra.OUTCOMES:
            meta = {"outcome": outcome, "why": "w", "recommendation": "r", "inventory": [item(*ids)]}
            self.assertEqual(ra.assessment_handoff_failures(meta, ids), [], outcome)
            for bad in ({"recommendation": ""}, {"recommendation": " \n"}, {"recommendation": None},
                        {"recommendation": 3}, {"recommendation": ["r"]}):
                with self.subTest(outcome=outcome, bad=bad):
                    failures = ra.assessment_handoff_failures({**meta, **bad}, ids)
                    self.assertEqual(failures, ["metadata.recommendation must be a non-blank string"])
            missing = {k: v for k, v in meta.items() if k != "recommendation"}
            self.assertEqual(ra.assessment_handoff_failures(missing, ids),
                             ["metadata.recommendation must be a non-blank string"])

    def test_the_owners_complete_fix_needs_the_full_inventory_whatever_the_outcome(self):
        ids = ["t_c#1", "d_1#2"]
        for outcome in ra.OUTCOMES[1:]:
            meta = {"outcome": outcome, "why": "w", "recommendation": "r"}
            with self.subTest(outcome=outcome):
                self.assertEqual(ra.retry_choice_failures(meta, ids, outcome), [])
                self.assertIn("non-empty inventory", " ".join(ra.retry_choice_failures(meta, ids, "complete_fix")))
                partial = {**meta, "inventory": [item("t_c#1")]}
                self.assertIn("miss open-code ledger ids: d_1#2",
                              " ".join(ra.retry_choice_failures(partial, ids, "complete_fix")))
                self.assertEqual(ra.retry_choice_failures({**meta, "inventory": [item(*ids)]}, ids, "complete_fix"), [])
        self.assertIn("metadata.outcome", " ".join(ra.retry_choice_failures({}, ids, "verification_problem")))

    def test_fix_inventory_and_assessment_card_render_scrubbed(self):
        inv = ra.render_fix_inventory([item("t_c#1", violation=f"see {HIDDEN}", fix="multi\nline")], "because\nso")
        self.assertTrue(inv.startswith(f"\n{ra.FIX_INVENTORY_HEADING}\n"))
        self.assertNotIn("holdout", inv)
        self.assertIn("[withheld: barrier]", inv)
        self.assertIn("  - fix: multi line", inv)
        self.assertIn("Owner's why: because so", inv)
        header = {"full_repo": REPO, "repo_path": "/r", "workstream": WS, "unit_line": "- Unit: `u1`\n",
                  "retries_used": 1, "max_retries": 1, "spec_path": "/s/spec.md", "diff_command": "gh pr diff 7"}
        body = ra.render_assessment_card(header=header, builds=[("t_b1", "[build] A"), ("t_b2", HIDDEN)], ledger="L")
        top = body.split("\n## ", 2)[1]
        for line in ("- Retry assessment: retries 1 of 1", "- Previous Build Card: `t_b1` ([build] A)",
                     "- Cumulative diff of the newest Change: `gh pr diff 7`", "- Unit: `u1`"):
            self.assertIn(line, body)
        self.assertNotIn("holdout", body.split("## Information Barrier")[0])
        self.assertTrue(body.endswith("L"))
        self.assertNotIn("Information Barrier", top)

    def test_newest_assessment_metadata_and_diff_command(self):
        tasks = [{"id": "a1", "title": "[assess] x", "body": "## H\n- Unit: `u1`\n", "created_at": 1},
                 {"id": "a2", "title": "[assess] y", "body": "## H\n- Unit: `u1`\n", "created_at": 2},
                 {"id": "a3", "title": "[assess] z", "body": "## H\n", "created_at": 3},
                 {"id": "b1", "title": "[build] z", "body": "## H\n- Unit: `u1`\n", "created_at": 4}]
        self.assertEqual(ra.newest_assessment(tasks, "u1")["id"], "a2")
        self.assertEqual(ra.newest_assessment(tasks, None)["id"], "a3")
        self.assertIsNone(ra.newest_assessment(None, "u1"))
        self.assertEqual(ra.assessment_metadata([{"metadata": "{}"}, {"metadata": '{"outcome": "x"}'}]), {"outcome": "x"})
        self.assertEqual(ra.assessment_metadata(None), {})
        pr = {"repo": "a/b c", "number": 7}
        self.assertEqual(ra.change_diff_command(pr, None, forge="github", repo_path="/r", default_branch="main"),
                         "gh pr diff 7 --repo 'a/b c'")
        self.assertTrue(ra.change_diff_command(pr, None, forge="gitlab", repo_path="/r", default_branch="m")
                        .startswith("glab mr diff 7"))
        local = {"head_sha": SHA1, "base_branch": None}
        self.assertEqual(ra.change_diff_command(None, local, forge="local", repo_path="/r x", default_branch="main"),
                         f"git -C '/r x' diff main...{SHA1}")
        self.assertIn("no Change", ra.change_diff_command(None, None, forge="local", repo_path="/r", default_branch="m"))

ASSESS_BODY = ("## Factonio Retry Assessment Card\n- Repository: `acme/svc` (`/r`)\n- Workstream: `ws`\n- Unit: `u1`\n"
               + LEDGER_BODY.split("\n", 2)[2])
BOUND = {"repo": {"slug": "acme-svc", "repo": "acme/svc"}, "workstream": "ws", "unit": "u1"}


def assessment(body: str = ASSESS_BODY, **meta: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(tasks, runs)``: one done assessment Card ``t_as`` with a full complete_fix inventory (``meta`` overrides)."""
    full = {"outcome": "complete_fix", "why": "w", "recommendation": "r", "inventory": [item("t_c#1", "d_1#2")], **meta}
    tasks = [{"id": "t_as", "status": "done", "skills": json.dumps(["factonio:assess"]), "body": body},
             {"id": "t_b", "status": "done", "skills": json.dumps(["factonio:build"]), "body": body}]
    return tasks, {"t_as": [{"metadata": json.dumps(full)}]}


def bound_row(did: str = D1, choice: str = "complete_fix", *, repo_slug: str = "acme-svc", **ev: Any) -> dict[str, Any]:
    return {**decision(did, choice, **{"workstream": "ws", **ev}), "repo_slug": repo_slug}


class TestDecisionBinding(unittest.TestCase):
    def failures(self, row: dict[str, Any], body: str = ASSESS_BODY, **meta: Any) -> list[str]:
        tasks, runs = assessment(body, **meta)
        return ra.decision_binding_failures(row, tasks=tasks, runs=runs, **BOUND)

    def test_a_decision_binds_only_to_its_assessments_repository_workstream_unit_card_and_choice(self):
        self.assertEqual(self.failures(bound_row()), [])
        cases = ((bound_row(repo_slug="other-unrelated"), "Repository 'other-unrelated'"),
                 (bound_row(workstream="other-ws"), "Workstream 'other-ws'"),
                 (bound_row(unit="u2"), "no schema-1 Retry-limit decision of u1"),
                 (bound_row(card_id="t_b"), "t_b is no assessment Card"),
                 (bound_row(card_id="t_gone"), "t_gone is no assessment Card"),
                 ({**bound_row(), "evidence": {**bound_row()["evidence"], "schema": 2}}, "no schema-1"))
        for row, needle in cases:
            with self.subTest(needle=needle):
                self.assertIn(needle, "; ".join(self.failures(row)))
        for stamp, other in (("`acme/svc`", "`other/unrelated`"), ("`ws`", "`other-ws`"), ("`u1`", "`u2`")):
            with self.subTest(stamp=other):
                self.assertIn("is stamped for", "; ".join(self.failures(bound_row(), ASSESS_BODY.replace(stamp, other, 1))))
        unbacked = self.failures(bound_row(), outcome="different_approach", inventory=[])
        self.assertIn("non-empty inventory", "; ".join(unbacked))
        self.assertEqual(self.failures(bound_row(choice="different_approach"), outcome="different_approach",
                                       inventory=[]), [])

    def test_a_mismatched_row_authorizes_nothing_and_an_older_bound_row_still_governs(self):
        tasks, runs = assessment()
        mismatched = [bound_row(D2, repo_slug="other-unrelated"), bound_row(D2, workstream="w2"),
                      bound_row(D2, card_id="t_b")]
        for bad in mismatched:
            with self.subTest(bad=bad):
                self.assertIsNone(ra.bound_decision([bad], tasks=tasks, runs=runs, **BOUND))
                self.assertEqual(ra.bound_decision([bound_row(), bad], tasks=tasks, runs=runs, **BOUND)["id"], D1)


# --- Shells: spawn guard, assessment Card, owner decision -----------------------------------------------------------

REVIEW = [{"rule": "r1", "kind": "code", "location": "a.py:1", "issue": "bad"}, "plain"]


def amendment_card(decision_id: str, reason: str, *, status: str = "todo", cid: str = "t_am", unit: str = "u1",
                   workstream: str = WS) -> dict[str, Any]:
    """A Define amendment Card of ``unit`` stamped for ``decision_id`` and ``reason``, as `spawn_amendment` writes."""
    amend = card(cid, "build", 20, status=status)
    amend.update(title=f"[define] [amend] {unit}: {reason}", skills=json.dumps(["factonio:define"]),
                 body=f"## Factonio Define Card\n- Workstream: `{workstream}`\n- Unit: `{unit}`\n"
                      f"{ra.amendment_stamp_lines(reason, decision_id, None if reason == 'spec_conflict' else 'e' * 64)}"
                      "\n## Brief\nx\n")
    return amend


def at_limit(*, newest_status: str = "done", verify_status: str = "done", unit: Optional[str] = "u1") -> None:
    """``max_retries: 1`` Unit ``unit`` (``None``: implicit): two Builds, each rejected by a Code Check."""
    b1, b2 = card("t_b1", "build", 0, unit=unit), card("t_b2", "build", 2, status=newest_status, unit=unit)
    tasks = [b1, card("t_c1", "code", 1, unit=unit), b2, card("t_c2", "code", 3, status=verify_status, unit=unit)]
    tasks[1]["parents"], tasks[3]["parents"] = ("t_b1",), ("t_b2",)
    _seed(tasks, {"t_b1": [run(pr_number=7, repo=REPO, head_sha=SHA1)],
                  "t_b2": [run(pr_number=7, repo=REPO, head_sha=SHA2)],
                  "t_c1": [run("reject", REVIEW, head_sha=SHA1)],
                  "t_c2": [run("reject", [{"rule": "r2", "kind": "code", "issue": "still"}], head_sha=SHA2)]})


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(os.environ["HERMES_KANBAN_DB"])
    conn.row_factory = sqlite3.Row
    return conn


def _cards() -> dict[str, dict[str, Any]]:
    with contextlib.closing(_db()) as conn:
        return {r["id"]: dict(r) for r in conn.execute("SELECT id, title, body, status, skills, workspace_kind FROM tasks")}


def _complete(card_id: str, meta: dict[str, Any], status: str = "done") -> None:
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, card_id))
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES (?, 'factonio', 'done', 1, 2, 'completed', ?)", (card_id, json.dumps(meta)))


def _rows(name: str) -> list[dict[str, Any]]:
    from factonio import trail

    return [r for r in trail.query_decisions(workstream=WS, limit=500) if r["decision"] == name]


def _spawn(tools: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix", unit="u1",
                      **extra)


def _full_fix(card_id: str) -> dict[str, Any]:
    ids = ra.ledger_open_code_ids(_cards()[card_id]["body"])
    return {"outcome": "complete_fix", "why": "one more", "recommendation": "do it", "inventory": [item(*ids)]}


class TestLimitSpawnsOneAssessment(unittest.TestCase):
    def test_limit_reached_creates_one_assessment_card_and_replays_it(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            at_limit()
            before = set(_cards())
            out = _spawn(tools)
            limit = out["retry_limit"]
            self.assertIs(out["ok"], False)
            self.assertEqual({k: limit[k] for k in ("unit", "retries_used", "max_retries", "decision_id", "awaiting")},
                             {"unit": "u1", "retries_used": 1, "max_retries": 1, "decision_id": None,
                              "awaiting": "assessment"})
            created = set(_cards()) - before
            self.assertEqual(created, {limit["assessment_task_id"]})
            again = _spawn(tools)
            self.assertEqual(again["retry_limit"]["assessment_task_id"], limit["assessment_task_id"])
            self.assertEqual(set(_cards()) - before, created)
            self.assertEqual(len(_rows("spawn_assessment")), 1)
            self.assertEqual(_rows("spawn_build"), [])
            self.assert_assessment_card(_cards()[limit["assessment_task_id"]])

    def assert_assessment_card(self, row: dict[str, Any]) -> None:
        from factonio.verification.panel import classify_phase

        self.assertTrue(row["title"].startswith("[assess] "))
        self.assertEqual((json.loads(row["skills"]), row["workspace_kind"]), (["factonio:assess"], "scratch"))
        self.assertEqual(classify_phase(row), "assess")
        for line in ("- Unit: `u1`", "- Retry assessment: retries 1 of 1", f"gh pr diff 7 --repo {REPO}",
                     "- Previous Build Card: `t_b1`", "- Previous Build Card: `t_b2`", "## Findings Ledger",
                     "Do not search for or read any `holdout/` files"):
            self.assertIn(line, row["body"])
        self.assertEqual(ra.ledger_open_code_ids(row["body"]), ["t_c1#1", "t_c1#2", "t_c2#1"])

    def test_advisory_flow_at_the_limit_an_advisory_is_never_assessed_or_inventoried(self):
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        advisory = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "could be tidier"}
        scenario = {"rule": "s", "kind": "scenario", "severity": "non-blocking", "input": "i", "observed": "o",
                    "expected": "e"}
        tools = _tools()
        for blocker in (True, False):
            with self.subTest(blocker=blocker), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                at_limit()
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c2'", (json.dumps(
                        {"verdict": "reject", "findings": [advisory, {"rule": "r2", "kind": "code", "issue": "x"}]}
                        if blocker else {"verdict": "pass", "findings": [advisory], "prior_findings": [
                            {"id": i, "status": "fixed", "evidence": "re-ran"} for i in ("t_c1#1", "t_c1#2")]}),))
                if blocker:
                    out = _spawn(tools)
                    body = _cards()[out["retry_limit"]["assessment_task_id"]]["body"]
                    self.assertEqual(ra.ledger_open_code_ids(body), ["t_c1#1", "t_c1#2", "t_c2#2"])
                    self.assertIn("`t_c2#1`", body.split(f"### {fl.GROUP_OPEN_ADVISORY}", 1)[1])
                    full_fix = _full_fix(out["retry_limit"]["assessment_task_id"])
                    self.assertEqual(full_fix["inventory"][0]["finding_ids"], ["t_c1#1", "t_c1#2", "t_c2#2"])
                    self.assertEqual(ra.assessment_handoff_failures(full_fix, ra.ledger_open_code_ids(body)), [])
                    continue
                _seed([card("t_bh", "behavior", 4)], {"t_bh": [run("inconclusive", [scenario])]})
                with self.assertRaisesRegex(ValueError, "never a Build Retry") as caught:
                    spawn_build_card(REPO, WS, "Again", "Fix", unit="u1")
                self.assertNotIsInstance(caught.exception, RetryLimitReached)
                self.assertEqual((_rows("spawn_assessment"), _rows("spawn_build")), ([], []))

    def test_a_paused_workstream_gets_no_assessment_card(self):
        from factonio import trail
        from factonio.orchestrator.pause_actions import pause_workstream

        tools = _tools()
        with isolated_hermes_home(stores=True) as home:
            _register(home, max_retries=1)
            at_limit()
            trail.log_decision("start_workstream", workstream=WS, phase="define", result="spawned")
            self.assertIs(pause_workstream(WS, why="hold")["ok"], True)
            before = set(_cards())
            out = _spawn(tools)
            self.assertIs(out["ok"], False, out)
            self.assertNotIn("retry_limit", out)
            self.assertIn("pause", out["error"])
            self.assertEqual(set(_cards()), before)
            self.assertEqual((_rows("spawn_assessment"), _rows("spawn_build")), ([], []))

    def test_nothing_to_assess_creates_nothing_and_awaits_verify(self):
        tools = _tools()
        for newest, verify in (("running", "done"), ("done", "running")):
            with self.subTest(newest=newest, verify=verify), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                at_limit(newest_status=newest, verify_status=verify)
                before = set(_cards())
                out = _spawn(tools)
                self.assertEqual((out["ok"], out["retry_limit"]["awaiting"], out["retry_limit"]["assessment_task_id"]),
                                 (False, "verify", None))
                self.assertEqual(set(_cards()), before)
                self.assertEqual(_rows("spawn_assessment"), [])

    def test_overflow_flag_and_log_decision_are_refused_with_nothing_written(self):
        from factonio.orchestrator import spawn_build_card

        self.assertNotIn("allow_retry_overflow", inspect.signature(spawn_build_card).parameters)
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            at_limit()
            before = set(_cards())
            out = _spawn(tools, allow_retry_overflow=True)
            self.assertEqual(out, {"ok": False, "error": mock.ANY})
            self.assertIn("the owner records a Retry-limit decision", out["error"])
            for name in ("retry_limit_decision", "Spawn_Assessment ", "spawn_amendment"):
                logged = _call_tool(tools, "factonio_log_decision", decision=name, why="x", workstream=WS)
                self.assertIs(logged["ok"], False, logged)
            self.assertEqual(set(_cards()), before)
            self.assertEqual((_rows("retry_limit_decision"), _rows("spawn_assessment")), ([], []))


class TestOwnerDecision(unittest.TestCase):
    def _assessed(self, tools: dict[str, Any]) -> str:
        at_limit()
        return _spawn(tools)["retry_limit"]["assessment_task_id"]

    def _decide(self, assess_id: str, choice: str, *extra: str) -> tuple[int, str]:
        return _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                        "--choice", choice, "--why", "owner says", *extra, "--json")

    def test_decision_is_refused_until_the_newest_assessment_is_done_with_a_valid_outcome(self):
        from factonio.orchestrator.retry_limit import record_retry_decision

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            assess_id = self._assessed(tools)
            code, out = self._decide(assess_id, "complete_fix", "--confirm")
            self.assertEqual(code, 1)
            self.assertIn("is not done", out)
            _complete(assess_id, {"outcome": "complete_fix", "why": "w", "inventory": [item("t_c1#1")]})
            with self.assertRaisesRegex(ValueError, "holds no valid outcome.*t_c1#2"):
                record_retry_decision(REPO, WS, "u1", assess_id, "complete_fix", "w", actor="cli")
            for bad in ({"assessment_card_id": "t_b2"}, {"unit": None}, {"choice": "retry"}, {"why": " "}):
                args = {"assessment_card_id": assess_id, "unit": "u1", "choice": "complete_fix", "why": "w", **bad}
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    record_retry_decision(REPO, WS, args["unit"], args["assessment_card_id"], args["choice"],
                                          args["why"], actor="cli")
            code, out = self._decide(assess_id, "complete_fix")  # no --confirm
            self.assertIn("needs --confirm", out)
            self.assertEqual(_rows("retry_limit_decision"), [])

    def test_complete_fix_allows_one_build_then_the_limit_flow_starts_again(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            assess_id = self._assessed(tools)
            self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "assessment")
            _complete(assess_id, _full_fix(assess_id))
            self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "owner_decision")
            code, out = self._decide(assess_id, "complete_fix", "--confirm")
            self.assertEqual(code, 0, out)
            decision_id = json.loads(out)["decision_id"]
            row = _rows("retry_limit_decision")[0]
            self.assertEqual(row["evidence"], {"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": assess_id,
                                               "choice": "complete_fix", "retries_used": 1, "max_retries": 1})
            self.assertEqual((row["actor"], row["why"]), ("cli", "owner says"))
            self.assertIn("decided once", self._decide(assess_id, "verification_problem", "--confirm")[1])
            fixed = _spawn(tools)
            self.assertIs(fixed["ok"], True, fixed)
            body = _cards()[fixed["task_id"]]["body"]
            self.assertEqual(ra.parse_retry_decision_stamp(body), decision_id)
            self.assertLess(body.index(ra.FIX_INVENTORY_HEADING), body.index("## Findings Ledger"))
            self.assertEqual(_rows("spawn_build")[0]["evidence"]["retry_decision_id"], decision_id)
            self.assert_second_build_waits_then_reassesses(tools, fixed["task_id"], decision_id)

    def test_review_correction_a_complete_fix_build_owes_corrections_for_the_assessed_ids(self):
        from factonio.entrypoints.agent_tools_verify_handoff import verify_handoff_gate
        from factonio.verification import review_correction as rc

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            assess_id = self._assessed(tools)
            _complete(assess_id, _full_fix(assess_id))
            self.assertEqual(self._decide(assess_id, "complete_fix", "--confirm")[0], 0)
            build_id = _spawn(tools)["task_id"]
            body, assessed = _cards()[build_id]["body"], ra.ledger_open_code_ids(_cards()[assess_id]["body"])
            self.assertEqual(rc.parse_mandatory_findings(body), assessed)
            self.assertEqual(ra.parse_retry_decision_stamp(body), _rows("retry_limit_decision")[0]["id"])
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": build_id}):
                inventory_only = verify_handoff_gate({"metadata": {"inventory": _full_fix(assess_id)["inventory"]}})
                done = verify_handoff_gate({"metadata": {"corrections": [
                    {"finding_ids": assessed, "scope": "the assessed class", "proof": "probe per id passes"}]}})
        assert inventory_only is not None  # the owner's inventory is no correction report
        self.assertEqual(inventory_only["action"], "block")
        self.assertIn(rc.CORRECTION_HANDOFF_PREFIX, inventory_only["message"])
        self.assertIsNone(done)

    def assert_second_build_waits_then_reassesses(self, tools: dict[str, Any], build_id: str, decision_id: str) -> None:
        before = set(_cards())
        waiting = _spawn(tools)["retry_limit"]
        self.assertEqual((waiting["awaiting"], waiting["decision_id"], waiting["assessment_task_id"]),
                         ("verify", decision_id, None))
        self.assertEqual(set(_cards()), before)
        _complete(build_id, {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40})
        verify = card("t_c3", "code", 9)
        verify["parents"] = (build_id,)
        _seed([verify], {"t_c3": [run("reject", ["again"], head_sha="3" * 40)]})
        again = _spawn(tools)["retry_limit"]
        self.assertEqual(again["awaiting"], "assessment")
        key = ra.assessment_idempotency_key(WS, "u1", build_id)
        with contextlib.closing(_db()) as conn:
            keyed = conn.execute("SELECT id FROM tasks WHERE idempotency_key = ?", (key,)).fetchone()
        self.assertEqual(keyed["id"], again["assessment_task_id"])

    def test_verification_problem_refuses_every_build_and_amendments_gate_the_rest(self):
        tools = _tools()
        for choice, awaiting in (("verification_problem", "none"), ("different_approach", "amendment")):
            with self.subTest(choice=choice), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                assess_id = self._assessed(tools)
                _complete(assess_id, {"outcome": "spec_conflict", "why": "w", "recommendation": "r"})
                self.assertEqual(self._decide(assess_id, choice, "--confirm")[0], 0)
                before = set(_cards())
                out = _spawn(tools)
                self.assertEqual((out["ok"], out["retry_limit"]["awaiting"]), (False, awaiting))
                self.assertEqual(set(_cards()), before)

    def _amended(self, tools: dict[str, Any]) -> str:
        """A done ``different_approach`` assessment, the owner's decision on it and its done amendment Card."""
        assess_id = self._assessed(tools)
        _complete(assess_id, {"outcome": "different_approach", "why": "w", "recommendation": "r"})
        decision_id = json.loads(self._decide(assess_id, "different_approach", "--confirm")[1])["decision_id"]
        _seed([amendment_card(decision_id, "approach", status="running")], {})
        self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "amendment")
        _complete("t_am", {})
        return decision_id

    def test_a_done_amendment_card_unlocks_a_fresh_budget_under_the_decision(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            decision_id = self._amended(tools)
            first = _spawn(tools)
            self.assertIs(first["ok"], True, first)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[first["task_id"]]["body"]), decision_id)
            self.assertNotIn(ra.FIX_INVENTORY_HEADING, _cards()[first["task_id"]]["body"])
            self.assertIs(_spawn(tools)["ok"], True)  # max_retries + 1 Builds under the decision
            spent = _spawn(tools)["retry_limit"]
            self.assertEqual((spent["decision_id"], spent["awaiting"]), (decision_id, "verify"))

    def test_a_repeat_stamped_build_spends_the_fresh_budget_and_its_re_runs_do_not(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            decision_id = self._amended(tools)
            first = _spawn(tools)["task_id"]
            with contextlib.closing(_db()) as conn, conn:
                for outcome in ("crashed", "crashed"):
                    conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome) "
                                 "VALUES (?, 'factonio', 'failed', 1, 2, ?)", (first, outcome))
            self.assertIs(_spawn(tools)["ok"], True)
            before = set(_cards())
            spent = _spawn(tools)
            self.assertIs(spent["ok"], False, spent)
            self.assertEqual(spent["retry_limit"]["decision_id"], decision_id)
            self.assertIn("Retry budget exhausted", spent["error"])
            self.assertEqual(set(_cards()), before)

    def test_complete_fix_is_refused_on_an_assessment_without_a_full_inventory(self):
        from factonio.orchestrator.retry_limit import record_retry_decision

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            assess_id = self._assessed(tools)
            meta = {"outcome": "different_approach", "why": "w", "recommendation": "r"}
            for inventory, needle in (([], "non-empty inventory"), ([item("t_c1#1")], "t_c1#2, t_c2#1")):
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("DELETE FROM task_runs WHERE task_id = ?", (assess_id,))
                _complete(assess_id, {**meta, "inventory": inventory})
                with self.subTest(inventory=inventory), \
                        self.assertRaisesRegex(ValueError, f"no valid outcome for complete_fix.*{needle}"):
                    record_retry_decision(REPO, WS, "u1", assess_id, "complete_fix", "w", actor="cli")
            code, out = self._decide(assess_id, "complete_fix", "--confirm")
            self.assertEqual(code, 1, out)
            self.assertEqual(_rows("retry_limit_decision"), [])
            self.assertEqual(self._decide(assess_id, "different_approach", "--confirm")[0], 0)

    def test_cli_is_refused_inside_a_kanban_worker_run(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            assess_id = self._assessed(tools)
            _complete(assess_id, _full_fix(assess_id))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                code, out = self._decide(assess_id, "complete_fix", "--confirm")
            self.assertEqual(code, 1)
            self.assertIn("owner-only", out)
            self.assertEqual(_rows("retry_limit_decision"), [])


def _mode(mode: str) -> None:
    """Record ``WS``'s start in ``mode`` (the newest start entry decides the resolved mode)."""
    from factonio import trail

    trail.log_decision("start_workstream", workstream=WS, repo_slug=REPO, phase="define", result="spawned",
                       evidence={"mode": mode})


def _reject(build_id: str, verify_id: str, n: int, verdict: str = "reject") -> None:
    """Complete ``build_id`` and verify its round with a Code Check ``verdict``."""
    head = f"{n}" * 40
    _complete(build_id, {"pr_number": 7, "repo": REPO, "head_sha": head})
    verify = card(verify_id, "code", 10 + n)
    verify["parents"] = (build_id,)
    _seed([verify], {verify_id: [run(verdict, [{"rule": "r", "kind": "code", "issue": "again"}], head_sha=head)]})


class TestQuickOwnerDirection(unittest.TestCase):
    """A quick Workstream's `different_approach` / `spec_conflict`: the owner's reason directs the next Build."""

    REASON = "Stream each row independently; never buffer."

    def _decided(self, tools: dict[str, Any], choice: str, mode: str = "quick") -> tuple[str, str]:
        _mode(mode)
        at_limit()
        assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
        _complete(assess_id, {"outcome": choice, "why": "w", "recommendation": "Use a buffer"})
        code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                             "--choice", choice, "--why", self.REASON, "--confirm", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["effect"], "directed_build" if mode == "quick" else "amendment")
        return assess_id, json.loads(out)["decision_id"]

    def assert_directed(self, build_id: str, decision_id: str) -> None:
        body = _cards()[build_id]["body"]
        self.assertEqual(ra.parse_retry_decision_stamp(body), decision_id)
        direction = body.split(f"\n{ra.OWNER_DIRECTION_HEADING}\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn(f"Owner's direction: {self.REASON}", direction)
        self.assertIn("(context only): Use a buffer", direction)
        self.assertNotIn(ra.FIX_INVENTORY_HEADING, body)

    def test_quick_choices_direct_builds_under_a_fresh_budget_gated_by_new_rejections(self):
        tools = _tools()
        for choice in ra.AMENDMENT_CHOICES:
            with self.subTest(choice=choice), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                _, decision_id = self._decided(tools, choice)
                first = _spawn(tools, idempotency_key="quick-1")
                self.assertIs(first["ok"], True, first)
                self.assertEqual(_spawn(tools, idempotency_key="quick-1")["task_id"], first["task_id"])  # replay
                self.assert_directed(first["task_id"], decision_id)
                before, assessments = set(_cards()), len(_rows("spawn_assessment"))
                waiting = _spawn(tools)
                self.assertEqual((waiting["ok"], waiting["retry_limit"]["awaiting"], waiting["retry_limit"]["decision_id"]),
                                 (False, "verify", decision_id))
                self.assertIn("needs a new Verify rejection", waiting["error"])
                _reject(first["task_id"], "t_c3", 3, verdict="pass")
                self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "verify")  # a pass funds nothing
                self.assertEqual((set(_cards()) - {"t_c3"}, len(_rows("spawn_assessment"))), (before, assessments))
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c3'",
                                 (json.dumps({"verdict": "reject", "findings": [], "head_sha": "3" * 40}),))
                retry = _spawn(tools)
                self.assertIs(retry["ok"], True, retry)
                self.assert_directed(retry["task_id"], decision_id)
                self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "verify")  # one rejection funds one
                _reject(retry["task_id"], "t_c4", 4)
                spent = _spawn(tools)["retry_limit"]
                self.assertEqual(spent["awaiting"], "assessment")  # the fresh budget is spent: assess again
                self.assertNotIn(spent["assessment_task_id"], before)
                self.assertEqual(_rows("spawn_amendment"), [])

    def test_quick_missing_reason_is_refused_and_writes_nothing(self):
        from factonio.orchestrator import retry_limit

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _mode("quick")
            at_limit()
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            _complete(assess_id, {"outcome": "spec_conflict", "why": "w", "recommendation": "Use a buffer"})
            with contextlib.closing(_db()) as conn:
                run_id = ra.newest_run_id([dict(r) for r in conn.execute(
                    "SELECT id FROM task_runs WHERE task_id = ? ORDER BY id", (assess_id,))])
            for why in (None, "", "   \n"):
                with self.subTest(why=why), self.assertRaisesRegex(ValueError, "why is required.*no Specification"):
                    retry_limit.record_dashboard_decision(REPO, WS, "u1", assess_id, "spec_conflict", why=why,
                                                          expected_run_id=run_id)
            code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                                 "--choice", "spec_conflict", "--why", "  ", "--confirm", "--json")
            self.assertEqual(code, 1, out)
            self.assertIn("why must be a non-blank string", out)
            with self.assertRaisesRegex(ValueError, "why is not accepted for verification_problem"):
                retry_limit.record_dashboard_decision(REPO, WS, "u1", assess_id, "verification_problem", why="mine",
                                                      expected_run_id=run_id)
            self.assertEqual(_rows("retry_limit_decision"), [])
            self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "owner_decision")
            row = retry_limit.record_dashboard_decision(REPO, WS, "u1", assess_id, "spec_conflict", why=" Stream. ",
                                                        expected_run_id=run_id)
            self.assertEqual((row["effect"], _rows("retry_limit_decision")[0]["why"]), ("directed_build", "Stream."))

    def test_quick_an_old_decision_without_a_usable_reason_starts_nothing(self):
        from factonio import trail

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _mode("quick")
            at_limit()
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            _complete(assess_id, {"outcome": "different_approach", "why": "w", "recommendation": "r"})
            trail.log_decision("retry_limit_decision", workstream=WS, repo_slug="acme-svc", phase="build",
                               card_id=assess_id, why="", result="recorded",
                               evidence={"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": assess_id,
                                         "choice": "different_approach"})
            before = set(_cards())
            out = _spawn(tools)
            self.assertEqual((out["ok"], out["retry_limit"]["awaiting"]), (False, "none"), out)
            self.assertEqual(set(_cards()), before)

    def test_quick_never_applies_to_specification_modes(self):
        tools = _tools()
        for mode in ("feature", "bug", "refactor", "perf"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                _, decision_id = self._decided(tools, "different_approach", mode)
                _seed([amendment_card(decision_id, "approach", status="running")], {})
                before = set(_cards())
                self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "amendment")
                self.assertEqual(set(_cards()), before)
                _complete("t_am", {})
                first = _spawn(tools)
                self.assertIs(first["ok"], True, first)
                self.assertNotIn(ra.OWNER_DIRECTION_HEADING, _cards()[first["task_id"]]["body"])
                self.assertIs(_spawn(tools)["ok"], True)  # the amended budget needs no new rejection

    def test_quick_guidance_names_the_owner_direction_on_every_surface(self):
        from factonio.entrypoints import agent_tools_retry as tool

        _, out = _run_cli("retry-decision", "--help")
        for text in (" ".join(out.split()), tool.RECORD_RETRY_DECISION_DESCRIPTION):
            self.assertIn("quick", text)
            self.assertIn("direction of the next Build", text)
        self.assertIn("directs the next Build", ra.decision_effect.__doc__ or "")
        ref = (PLUGIN_ROOT / "skills/orchestrator/references/workflow-reference.md").read_text(encoding="utf-8")
        self.assertNotIn("the amendment Card stamped `- Amendment for decision:` for `different_approach` / "
                         "`spec_conflict`", ref)
        self.assertIn("in a `quick` Workstream, whose owner reason directs that Build", ref)


class TestApprovalGatedTool(unittest.TestCase):
    def setUp(self) -> None:
        from factonio.entrypoints import agent_tools

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(mock.patch.object(agent_tools, "_PENDING_ESCALATIONS", {}))
        stack.enter_context(mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []))
        self.gate, self.tools = agent_tools, _tools()
        self.hook = agent_tools.make_pre_tool_call_hook(None)
        _register(self.home, max_retries=1)
        self.assess_id = _spawn_assessment(self.tools)
        self.args = {"repo": REPO, "workstream": WS, "unit": "u1", "assessment_card_id": self.assess_id,
                     "choice": "complete_fix", "why": "owner says"}

    def _session(self, *, off: bool = False, yolo: bool = False, human: bool = True) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        for name, value in (("_approvals_off", off), ("_yolo_active", yolo), ("_interactive_human", human)):
            stack.enter_context(mock.patch.object(self.gate, name, return_value=value))
        return stack

    def _record(self, args: dict[str, Any]) -> dict[str, Any]:
        return _call_tool(self.tools, "factonio_record_retry_decision", **args)

    def test_every_call_asks_a_human_and_only_the_approved_arguments_are_recorded(self):
        with self._session():
            out = self.hook(tool_name="factonio_record_retry_decision", args=self.args)
        self.assertEqual(out["action"], "approve", out)
        self.assertIn("complete_fix", out["message"])
        self.assertIs(self._record(self.args)["ok"], False)  # pending prompts never authorize
        self.gate.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")
        self.assertIs(self._record({**self.args, "why": "other"})["ok"], False)
        recorded = self._record(self.args)
        self.assertIs(recorded["ok"], True, recorded)
        self.assertEqual(_rows("retry_limit_decision")[0]["actor"], "human")
        self.assertIs(self._record(self.args)["ok"], False)  # one-shot

    def test_workers_unattended_yolo_approvals_off_and_bad_arguments_are_blocked(self):
        for kw in ({"off": True}, {"yolo": True}, {"human": False}):
            with self.subTest(kw=kw), self._session(**kw):
                out = self.hook(tool_name="factonio_record_retry_decision", args=self.args)
                self.assertEqual(out["action"], "block")
        with self._session():
            for bad in ({"why": ""}, {"unit": 3}, {"repo": "nope/nope"}):
                out = self.hook(tool_name="factonio_record_retry_decision", args={**self.args, **bad})
                self.assertEqual(out["action"], "block", bad)
        with self._session(), mock.patch.object(self.gate, "is_worker_profile", return_value=True), \
                mock.patch("factonio.entrypoints.agent_tools_retry.is_worker_profile", return_value=True):
            out = self.hook(tool_name="factonio_record_retry_decision", args=self.args)
        self.assertIn("owner-only", out["message"])
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}):
            self.assertIn("owner-only", self._record(self.args)["error"])
        self.assertEqual(_rows("retry_limit_decision"), [])
        self.assertNotIn("factonio_record_retry_decision", _worker_tools())


OTHER_REPO = "other/unrelated"


class TestDecisionBindsItsAssessment(unittest.TestCase):
    """Owner consent binds to exactly the Repository, Workstream, Unit and assessment Card it was shown for."""

    def setUp(self) -> None:
        from factonio.entrypoints import agent_tools
        from factonio.repos import add_repo

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        home = stack.enter_context(isolated_hermes_home())
        for name in ("_approvals_off", "_yolo_active", "_interactive_human"):
            stack.enter_context(mock.patch.object(agent_tools, name, return_value=name == "_interactive_human"))
        _register(home, max_retries=1)
        (home / "dev" / "other" / ".git").mkdir(parents=True)
        add_repo(OTHER_REPO, local_path=str(home / "dev" / "other"), clone=False, inspect_remote=False, max_retries=1)
        self.gate, self.tools = agent_tools, _tools()

    def _assessed(self, unit: Optional[str]) -> str:
        at_limit(unit=unit)
        out = _call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix",
                         **({"unit": unit} if unit else {}))
        _complete(out["retry_limit"]["assessment_task_id"], _full_fix(out["retry_limit"]["assessment_task_id"]))
        return out["retry_limit"]["assessment_task_id"]

    def assert_refused(self, args: dict[str, Any]) -> None:
        from factonio.entrypoints.agent_tools_retry import record_approved_decision

        unit = ("--unit", args["unit"]) if args.get("unit") else ()
        code, out = _run_cli("retry-decision", args["repo"], "--workstream", args["workstream"], *unit, "--assessment",
                             args["assessment_card_id"], "--choice", args["choice"], "--why", "w", "--confirm", "--json")
        self.assertEqual(code, 1, out)
        hook = self.gate.make_pre_tool_call_hook(None)(tool_name="factonio_record_retry_decision", args=args)
        self.assertEqual(hook["action"], "block", hook)
        with self.assertRaises(ValueError):  # even with an approval for exactly these arguments
            record_approved_decision(args, consume=lambda key: True)
        self.assertEqual(_rows("retry_limit_decision"), [])

    def assert_mismatches_refused(self, unit: Optional[str]) -> None:
        assess_id = self._assessed(unit)
        args = {"repo": REPO, "workstream": WS, "unit": unit, "assessment_card_id": assess_id,
                "choice": "complete_fix", "why": "w"}
        for bad in ({"repo": OTHER_REPO}, {"workstream": "acme-svc-other"}, {"unit": "u2"},
                    {"assessment_card_id": "t_b2"}):
            with self.subTest(bad=bad):
                self.assert_refused({k: v for k, v in {**args, **bad}.items() if v is not None})
        self.assertIs(_spawn_unit(self.tools, unit)["ok"], False)

    def test_a_decision_naming_another_repository_workstream_unit_or_assessment_is_refused(self):
        self.assert_mismatches_refused("u1")

    def test_the_implicit_units_decision_is_bound_the_same_way(self):
        self.assert_mismatches_refused(None)

    def test_a_mismatched_row_already_in_the_trail_authorizes_no_build(self):
        from factonio.trail import log_decision_once

        assess_id = self._assessed("u1")
        evidence = {"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": assess_id,
                    "choice": "complete_fix"}
        for slug, ev in (("other-unrelated", {}), ("acme-svc", {"workstream": "acme-svc-other"}),
                         ("acme-svc", {"assessment_card_id": "t_b2"})):
            log_decision_once("retry_limit_decision", existing=lambda conn: None, workstream=WS, repo_slug=slug,
                              phase="build", card_id=assess_id, actor="cli", why="w", evidence={**evidence, **ev})
            refused = _spawn(self.tools)
            self.assertEqual((refused["ok"], refused["retry_limit"]["decision_id"],
                              refused["retry_limit"]["awaiting"]), (False, None, "owner_decision"), (slug, ev))
        log_decision_once("retry_limit_decision", existing=lambda conn: None, workstream=WS, repo_slug="acme-svc",
                          phase="build", card_id=assess_id, actor="cli", why="w", evidence=evidence)
        self.assertIs(_spawn(self.tools)["ok"], True)


def _spawn_unit(tools: dict[str, Any], unit: Optional[str]) -> dict[str, Any]:
    return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix",
                      **({"unit": unit} if unit else {}))


def _spawn_assessment(tools: dict[str, Any]) -> str:
    at_limit()
    assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
    _complete(assess_id, _full_fix(assess_id))
    return assess_id


def _worker_tools() -> set[str]:
    from factonio.entrypoints.agent_tools import register_tools
    from tests.test_orchestrator_unit_guards import _FakeCtx

    ctx = _FakeCtx()
    with mock.patch("factonio.entrypoints.agent_tools.is_worker_profile", return_value=True):
        register_tools(ctx)
    return set(ctx.tools)


class TestAssessmentCompletionGate(unittest.TestCase):
    def test_kanban_complete_on_an_assessment_card_needs_a_valid_outcome(self):
        from factonio.entrypoints.agent_tools import make_pre_tool_call_hook

        hook = make_pre_tool_call_hook(None)
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            at_limit()
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            good = _full_fix(assess_id)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": assess_id}):
                for meta in ({}, {"outcome": "complete_fix", "why": "w"}, "not json",
                             {**good, "inventory": good["inventory"][:0]}):
                    with self.subTest(meta=meta):
                        out = hook(tool_name="kanban_complete", args={"summary": "s", "metadata": meta})
                        self.assertEqual(out["action"], "block", out)
                        self.assertIn("assessment Card", out["message"])
                self.assertIsNone(hook(tool_name="kanban_complete", args={"summary": "s", "metadata": good}))
                self.assertIsNone(hook(tool_name="kanban_complete", args={"metadata": json.dumps(good)}))
                for outcome, bad in ((o, b) for o in ra.OUTCOMES for b in (None, "", "  ", 7)):
                    meta = {**good, "outcome": outcome, "recommendation": bad}
                    for sent in (meta, {k: v for k, v in meta.items() if k != "recommendation"}):
                        with self.subTest(outcome=outcome, sent=sent):
                            out = hook(tool_name="kanban_complete", args={"summary": "s", "metadata": sent})
                            self.assertIn("metadata.recommendation", (out or {}).get("message", ""))
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_b2"}):
                self.assertIsNone(hook(tool_name="kanban_complete", args={"summary": "s", "metadata": {}}))

    def test_assessment_and_verify_handoff_gates_share_one_metadata_parser(self):
        from factonio.entrypoints import agent_tools_retry, agent_tools_verify_handoff
        from factonio.entrypoints.agent_tools_common import completion_metadata

        for module in (agent_tools_retry, agent_tools_verify_handoff):
            self.assertIs(module.completion_metadata, completion_metadata)
            self.assertNotIn("json.loads", inspect.getsource(module))
        for args, expected in (({"metadata": '{"a": 1}'}, {"a": 1}), ({"metadata": {"a": 1}}, {"a": 1}),
                               ({"metadata": "not json"}, None), ({}, None), ("metadata", None)):
            with self.subTest(args=args):
                self.assertEqual(completion_metadata(args), expected)


# --- Define amendments (Unit `define-amendments`) ------------------------------------------------------------------

USE_CASE = "### Use cases\n- Starting state: s. Action: a. Expected: e.\n"
PROMISE = f"## Goals and acceptance criteria\n- [ ] greets\n{USE_CASE}\n## Non-goals\n- no wave\n"
SPEC = f"# T\n\n{PROMISE}\n## Technical approach\n- plan A\n\n## Task DAG\n1. `u1`: x (depends on: none)\n"
ACCEPTANCE = f"# A\n\n{PROMISE}\n## Verification commands\n- make test\n"
DIGEST = "e" * 64


def _handoff(spec: Optional[str], stamps: str, *, approved: bool = False) -> tuple[str, ...]:
    """The Define handoff failures of a generated amendment Card header carrying ``stamps``."""
    from factonio.orchestrator import define_guardrails as dg

    header = {"full_repo": REPO, "repo_path": "/r", "workstream": WS, "mode": "feature", "unit_line": "- Unit: `u1`\n",
              "spec_path": "/w/spec.md", "acceptance_path": "/w/a.md", "scenario_dir": "/w/h", "reason": "approach",
              "stamps": stamps, "change": "none"}
    body = ra.render_amendment_card(header=header, decision=None, assessment={}, brief="b", ledger="")
    card = dg.define_card_from_row({"id": "t_am", "title": "[define] [amend] u1", "body": body, "workstream": WS,
                                    "skills": json.dumps(["factonio:define"])}, scratch_root=Path("/s"))
    assert card is not None
    return dg.define_handoff_failures(card, dg.HandoffState(spec_text=spec, acceptance_text=ACCEPTANCE, report_ok=True,
                                                            scenario_entries=(("s1.md", "file"),),
                                                            promise_approved=approved))


class TestAmendmentCore(unittest.TestCase):
    def test_promise_digest_covers_only_goals_and_non_goals(self):
        base = ra.promise_digest(SPEC)
        self.assertRegex(base or "", r"^[0-9a-f]{64}$")
        same = (SPEC.replace("plan A", "plan B"), SPEC.replace("- [ ] greets\n", "- [ ] greets  \t\n"),
                SPEC.replace("\n", "\r\n"), SPEC.replace("- no wave\n", "- no wave\n\n\n"),
                SPEC + "\n## Goals and acceptance criteria\n- [ ] later\n", SPEC.replace("# T", "# Other"))
        for text in same:
            with self.subTest(text=text):
                self.assertEqual(ra.promise_digest(text), base)
        changed = (SPEC.replace("- [ ] greets", "- [ ] greets twice"), SPEC.replace("- no wave", "- no bow"),
                   SPEC.replace("- [ ] greets", " - [ ] greets"), SPEC.replace("## Non-goals\n- no wave\n", ""),
                   SPEC.replace("Expected: e.", "Expected: f."), SPEC.replace("## Non-goals", "### Non-goals"))
        for text in changed:
            with self.subTest(text=text):
                self.assertNotEqual(ra.promise_digest(text), base)
        self.assertIsNone(ra.promise_digest("# T\n\n## Non-goals\n- n\n"))
        self.assertIsNone(ra.promise_digest("# T\n\n### Goals and acceptance criteria\n- [ ] x\n"))
        moved = SPEC.replace(PROMISE, "## Non-goals\n- no wave\n\n## Goals and acceptance criteria\n- [ ] greets\n"
                             f"{USE_CASE}")
        self.assertEqual(ra.promise_digest(moved), base)
        with mock.patch.dict(sys.modules, {"markdown_it": None}), self.assertRaises(ImportError):
            ra.promise_digest(SPEC)

    def test_amendment_stamps_round_trip_from_the_header_only(self):
        lines = ra.amendment_stamp_lines("approach", D1, DIGEST)
        self.assertEqual(lines, f"- Amendment: `approach`\n- Amendment for decision: `{D1}`\n"
                                f"- Promise digest: `{DIGEST}`\n")
        body = f"## H\n{lines}\n## Brief\n- Amendment: `spec_conflict`\n- Promise digest: `{'f' * 64}`\n"
        self.assertEqual((ra.parse_amendment_reason(body), ra.parse_amendment_stamp(body),
                          ra.parse_promise_digest(body)), ("approach", D1, DIGEST))
        self.assertEqual(ra.amendment_stamp_lines("spec_conflict", D2, None),
                         f"- Amendment: `spec_conflict`\n- Amendment for decision: `{D2}`\n")
        self.assertEqual(ra.amendment_stamp_lines("scenario_fix", None, DIGEST),
                         f"- Amendment: `scenario_fix`\n- Promise digest: `{DIGEST}`\n")
        for bad in (("approach", None, DIGEST), ("approach", D1, None), ("spec_conflict", D1, DIGEST),
                    ("scenario_fix", D1, DIGEST), ("scenario_fix", None, None), ("bogus", None, None),
                    ("approach", "d_short", DIGEST), ("approach", D1, "E" * 64)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ra.amendment_stamp_lines(*bad)
        self.assertIsNone(ra.parse_promise_digest(f"## H\n- Promise digest: `{DIGEST}`\n- Promise digest: `{DIGEST}`\n"))
        self.assertIsNone(ra.parse_amendment_reason("## H\n- Amendment: `other`\n"))
        self.assertEqual(ra.amendment_idempotency_key("ws", None, D1), f"spawn-amendment:ws:-:{D1}")
        self.assertEqual(ra.amendment_idempotency_key("ws", "u1", D1), f"spawn-amendment:ws:u1:{D1}")

    def test_each_reason_needs_its_own_precondition(self):
        def gov(choice: str) -> dict[str, Any]:
            return {"id": D1, "choice": choice}

        self.assertIsNone(ra.amendment_refusal("approach", gov("different_approach"), []))
        self.assertIsNone(ra.amendment_refusal("spec_conflict", gov("spec_conflict"), []))
        self.assertIsNone(ra.amendment_refusal("scenario_fix", None, ["t_b#1"]))
        self.assertIsNone(ra.amendment_refusal("scenario_fix", gov("complete_fix"), ["t_b#1"]))
        refused = {("approach", "complete_fix"): "to be different_approach, not complete_fix",
                   ("approach", "spec_conflict"): "not spec_conflict", ("approach", None): "not none",
                   ("spec_conflict", "different_approach"): "to be spec_conflict, not different_approach",
                   ("scenario_fix", "different_approach"): "at least one open non-code"}
        for (reason, choice), needle in refused.items():
            with self.subTest(reason=reason, choice=choice):
                self.assertIn(needle, ra.amendment_refusal(reason, gov(choice) if choice else None, []) or "")
        self.assertIn("exactly one of approach, spec_conflict, scenario_fix", ra.amendment_refusal("x", None, []) or "")

    def test_amendment_card_renders_its_header_decision_and_promise_rule(self):
        header = {"full_repo": REPO, "repo_path": "/r", "workstream": WS, "mode": "bug", "unit_line": "- Unit: `u1`\n",
                  "spec_path": "/s/spec.md", "acceptance_path": "/s/acceptance.md", "scenario_dir": "/s/holdout/u1",
                  "reason": "approach", "stamps": ra.amendment_stamp_lines("approach", D1, DIGEST),
                  "change": "`acme/svc#7`\n- Amendment for decision: `d_ffffffffffff`"}
        decision = {"id": D1, "choice": "different_approach", "assessment_card_id": "t_as", "why": "new\nway"}
        body = ra.render_amendment_card(header=header, decision=decision, brief=" brief\n", ledger="\nLEDGER",
                                        assessment={"outcome": "different_approach", "why": "w", "recommendation": "r"})
        self.assertEqual((ra.parse_amendment_stamp(body), ra.parse_promise_digest(body)), (D1, DIGEST))
        for line in ("- Workstream Mode: `bug`\n- Mode: `bug`\n", "- Hidden Holdout directory: `/s/holdout/u1`",
                     "- Current Change: `acme/svc#7` - Amendment for decision:", "- Owner's why: new way",
                     "- Choice: `different_approach` (decision `d_aaaaaaaaaaaa`)", "- Assessment Card: `t_as`",
                     "- Recommendation: r", "## Brief\nbrief\n\nLEDGER", "refused with `promise_changed`"):
            self.assertIn(line, body)
        self.assertTrue(body.startswith("## Factonio Define Card (amendment: approach)\n- Repository: `acme/svc`"))
        conflict = ra.render_amendment_card(header={**header, "reason": "spec_conflict"}, decision=decision, brief="b",
                                            assessment={}, ledger="")
        self.assertIn("The owner approved a change to the promised behaviour", conflict)
        self.assertNotIn("promise_changed", conflict)
        scenario = ra.render_amendment_card(header={**header, "reason": "scenario_fix"}, decision=None, brief="b",
                                            assessment={}, ledger="")
        self.assertIn("## Owner Decision\nnone: a `scenario_fix` amendment", scenario)
        self.assertNotIn("## Retry-limit Assessment", scenario)
        self.assertIn("A `scenario_fix` amendment unlocks no Build", scenario)
        self.assertNotIn("Build continues on the Current Change", scenario)
        self.assertIn("Build continues on the Current Change", body)
        self.assertIn("--approve-promise <amendment card_id>", body)

    def test_the_define_handoff_refuses_a_changed_promise_on_a_digest_stamped_card(self):
        def failures(spec: Optional[str], stamps: str, *, approved: bool = False) -> list[str]:
            return [f.split(":")[0] for f in _handoff(spec, stamps, approved=approved)]

        digest = ra.promise_digest(SPEC) or ""
        edited = SPEC.replace("- [ ] greets", "- [ ] greets loudly")
        for reason, decision_id in (("approach", D1), ("scenario_fix", None)):
            with self.subTest(reason=reason):
                stamps = ra.amendment_stamp_lines(reason, decision_id, digest)
                self.assertEqual(failures(SPEC.replace("plan A", "plan B"), stamps), [])
                self.assertEqual(failures(edited, stamps), ["promise_changed"])
                self.assertEqual(failures(edited, stamps, approved=True), [])
                with mock.patch.dict(sys.modules, {"markdown_it": None}):
                    self.assertIn("promise_changed", failures(SPEC, stamps))
        conflict = ra.amendment_stamp_lines("spec_conflict", D2, None)
        self.assertEqual(failures(edited, conflict), [])
        self.assertEqual(failures(edited, ""), [])  # an ordinary Define Card
        self.assertEqual(failures(None, ra.amendment_stamp_lines("approach", D1, digest)), ["spec_missing"])
        both = failures(edited.replace("Action: a. ", ""), ra.amendment_stamp_lines("approach", D1, digest))
        self.assertEqual(both, ["use_cases_missing", "promise_changed"])

    def test_duplicated_or_malformed_amendment_stamps_fail_closed(self):
        digest = ra.promise_digest(SPEC) or ""
        edited = SPEC.replace("- [ ] greets", "- [ ] greets loudly")
        good = ra.amendment_stamp_lines("approach", D1, digest)
        reason, decision, digest_line = good.splitlines(keepends=True)
        bad = {"duplicated reason": reason + good, "duplicated digest": good + digest_line,
               "both duplicated": reason + good + digest_line, "conflicting reason": good + "- Amendment: `spec_conflict`\n",
               "malformed digest": reason + decision + "- Promise digest: `xyz`\n", "no digest": reason + decision,
               "no reason": decision + digest_line, "digest on spec_conflict": f"- Amendment: `spec_conflict`\n{decision}"
               f"{digest_line}", "malformed reason": "- Amendment: `rewrite`\n" + decision + digest_line}
        for name, stamps in bad.items():
            with self.subTest(name=name):
                self.assertEqual(ra.amendment_stamps(f"## H\n{stamps}\n## Brief\n"), (True, None))
                for spec in (SPEC, edited):
                    lines = _handoff(spec, stamps, approved=True)
                    self.assertEqual([f.split(":")[0] for f in lines], ["amendment_stamps_invalid"])
                    self.assertIn('kind "needs_input"', lines[0])
        self.assertEqual(ra.amendment_stamps(f"## H\n{good}\n## Brief\n- Amendment: `x`\n"),
                         (True, ("approach", D1, digest)))
        self.assertEqual(ra.amendment_stamps("## H\n- Unit: `u1`\n\n## Brief\n- Amendment: `x`\n"), (False, None))

    def test_only_a_pending_digest_stamped_amendment_of_this_unit_can_be_approved(self):
        def refused(card: Optional[dict[str, Any]], **bound: Any) -> str:
            return "; ".join(ra.promise_approval_failures(card, **{"repo_full": REPO, "workstream": WS, "unit": "u1",
                                                                    **bound}))

        amend = amendment_card(D1, "approach")
        amend["body"] = amend["body"].replace("Card\n", f"Card\n- Repository: `{REPO}`\n", 1)
        self.assertEqual(refused(amend), "")
        self.assertEqual(refused({**amend, "status": "running"}), "")
        for status in ("done", "archived", " Done "):
            with self.subTest(status=status):
                self.assertIn("already handed off", refused({**amend, "status": status}))
        self.assertIn("no Card of Workstream", refused(None))
        self.assertIn("not stamped for Repository", refused(amend, repo_full="other/repo"))
        self.assertIn("Unit 'u1'", refused(amend, unit="u2"))
        self.assertIn(f"Workstream {WS!r}", refused(amend, workstream="w2"))
        self.assertIn("is no Define Card", refused({**amend, "skills": json.dumps(["factonio:build"]), "title": "[build] x"}))
        conflict = amendment_card(D2, "spec_conflict")
        self.assertIn("one well-formed promise digest", refused(conflict))
        self.assertIn("one well-formed promise digest", refused({**amend, "body": "## H\n- Unit: `u1`\n"}))

    def test_a_done_amendment_counts_only_for_its_decision_reason_and_unit(self):
        gov = {"id": D1, "choice": "different_approach"}
        done = amendment_card(D1, "approach", status="done")
        self.assertTrue(ra.amendment_done([done], gov, WS, "u1"))
        self.assertEqual([c["id"] for c in ra.bound_amendments([done], gov, WS, "u1")], ["t_am"])
        for name, tasks, decision, unit in (
                ("not done", [amendment_card(D1, "approach")], gov, "u1"), ("other unit", [done], gov, "u2"),
                ("no decision", [done], None, "u1"), ("complete_fix", [done], {**gov, "choice": "complete_fix"}, "u1"),
                ("other reason", [amendment_card(D1, "spec_conflict", status="done")], gov, "u1"),
                ("other decision", [amendment_card(D2, "approach", status="done")], gov, "u1"),
                ("other workstream", [amendment_card(D1, "approach", status="done", workstream="w2")], gov, "u1")):
            with self.subTest(name=name):
                self.assertFalse(ra.amendment_done(tasks, decision, WS, unit))
        self.assertTrue(ra.amendment_done([amendment_card(D2, "spec_conflict", status="done")],
                                          {"id": D2, "choice": "spec_conflict"}, WS, "u1"))
        self.assertEqual(ra.amendment_idempotency_key(WS, "u1", None), None)
        self.assertEqual(ra.amendment_idempotency_key(WS, None, None, "k"), f"spawn-amendment:{WS}:-:scenario_fix:k")
        self.assertEqual(ra.amendment_idempotency_key(WS, "u1", D1, "k"), f"spawn-amendment:{WS}:u1:{D1}")

    def test_a_promise_approval_binds_to_exactly_one_card_unit_workstream_and_digest(self):
        ev = {"schema": 1, "amendment_card_id": "t_am", "workstream": WS, "unit": "u1", "promise_digest": DIGEST}
        row = {"decision": ra.PROMISE_APPROVAL_DECISION, "card_id": "t_am", "evidence": ev}
        bound = {"card_id": "t_am", "workstream": WS, "unit": "u1", "digest": DIGEST}
        self.assertTrue(ra.promise_approved([row], **bound))
        for name, other in (("card", {"card_id": "t_x"}), ("workstream", {"workstream": "w2"}), ("unit", {"unit": "u2"}),
                            ("implicit unit", {"unit": None}), ("digest", {"digest": "f" * 64}), ("no digest", {"digest": None})):
            with self.subTest(name=name):
                self.assertFalse(ra.promise_approved([row], **{**bound, **other}))
        for name, broken in (("decision", {**row, "decision": "note"}), ("schema", {**row, "evidence": {**ev, "schema": 2}}),
                             ("row card", {**row, "card_id": "t_x"}), ("evidence", {**row, "evidence": "{}"})):
            with self.subTest(name=name):
                self.assertFalse(ra.promise_approved([broken], **bound))


def _define_card() -> dict[str, Any]:
    """The Workstream's original `feature` Define Card, with the outputs an amendment amends."""
    from factonio.config.config import acceptance_file_path, holdout_dir_path, spec_file_path

    spec_file_path(WS).write_text(SPEC, encoding="utf-8")
    acceptance_file_path(WS).write_text(ACCEPTANCE, encoding="utf-8")
    (holdout_dir_path(WS) / "s1.md").write_text("Given a user, when greeted, then hello.\n", encoding="utf-8")
    return {"id": "t_def", "title": "[define] Greet", "status": "done", "workstream": WS, "created_at": 50,
            "skills": json.dumps(["factonio:define"]), "body": "## Factonio Define Card\n- Mode: `feature`\n\n## R\nx\n"}


def _decided(tools: dict[str, Any], choice: str) -> str:
    """A Unit `u1` at its limit, its done assessment and the owner's ``choice`` on it: the decision id."""
    at_limit()
    _seed([_define_card()], {})
    assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
    meta = _full_fix(assess_id) if choice == "complete_fix" else {"outcome": choice, "why": "w", "recommendation": "r"}
    _complete(assess_id, meta)
    code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                         "--choice", choice, "--why", "owner says", "--confirm", "--json")
    assert code == 0, out
    return str(json.loads(out)["decision_id"])


def _amend(tools: dict[str, Any], reason: str, **extra: Any) -> dict[str, Any]:
    return _call_tool(tools, "factonio_spawn_amendment", **{"repo": REPO, "workstream": WS, "unit": "u1",
                                                            "reason": reason, "brief": "Use approach B", **extra})


def _open_non_code(unit: str, *, build: bool = False) -> None:
    """An open ``scenario`` finding in ``unit``'s ledger (with its own Build Card when ``build``)."""
    tasks, runs = [], {}
    if build:
        tasks.append(card(f"t_b_{unit}", "build", 5, unit=unit))
        runs[f"t_b_{unit}"] = [run(pr_number=8, repo=REPO, head_sha=SHA1)]
    beh = card(f"t_beh_{unit}", "behavior", 6, unit=unit)
    beh["parents"] = (f"t_b_{unit}",) if build else ("t_b2",)
    finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
    runs[beh["id"]] = [run("inconclusive", [finding], head_sha=SHA1 if build else SHA2)]
    _seed([*tasks, beh], runs)


def _approve(card_id: str, *extra: str) -> tuple[int, str]:
    unit = extra or ("--unit", "u1")
    return _run_cli("retry-decision", REPO, "--workstream", WS, *unit, "--approve-promise", card_id, "--why", "ok",
                    "--confirm", "--json")


def _handoff_directive(card_id: str) -> Optional[dict[str, Any]]:
    from factonio.entrypoints import agent_tools
    from factonio.orchestrator import define_guardrails as dg

    dg.clear_define_card_cache()
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
        return agent_tools.completion_directive(None, "kanban_complete", {"summary": "amended"})


class TestAmendmentSpawning(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        _register(stack.enter_context(isolated_hermes_home(stores=True)), max_retries=1)
        self.tools = _tools()

    def assert_nothing_created(self, out: dict[str, Any], needle: str, before: set[str]) -> None:
        self.assertIs(out["ok"], False, out)
        self.assertIn(needle, out["error"])
        self.assertEqual(set(_cards()), before)
        self.assertEqual(_rows("spawn_amendment"), [])

    def test_decision_reasons_are_refused_without_a_decision(self):
        at_limit()
        _seed([_define_card()], {})
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "to be different_approach, not none", before)
        self.assert_nothing_created(_amend(self.tools, "spec_conflict"), "not none", before)

    def test_complete_fix_refuses_an_approach_amendment(self):
        _decided(self.tools, "complete_fix")
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "different_approach, not complete_fix", before)

    def test_different_approach_spawns_one_stamped_card_and_replays_it(self):
        decision_id = _decided(self.tools, "different_approach")
        before = set(_cards())
        first = _amend(self.tools, "approach")
        self.assertEqual({k: first[k] for k in ("ok", "reason", "decision_id", "unit", "replayed")},
                         {"ok": True, "reason": "approach", "decision_id": decision_id, "unit": "u1", "replayed": False})
        again = _amend(self.tools, "approach")
        self.assertEqual((again["task_id"], again["replayed"]), (first["task_id"], True))
        self.assertEqual(set(_cards()) - before, {first["task_id"]})
        row = _cards()[first["task_id"]]
        self.assertTrue(row["title"].startswith("[define] [amend] u1: approach"))
        self.assertEqual((json.loads(row["skills"]), row["workspace_kind"]), (["factonio:define"], "dir"))
        self.assertEqual((ra.parse_amendment_stamp(row["body"]), ra.parse_promise_digest(row["body"]),
                          ra.parse_amendment_reason(row["body"])), (decision_id, ra.promise_digest(SPEC), "approach"))
        for needle in ("- Unit: `u1`", "- Mode: `feature`", f"- Current Change: `{REPO}#7`", "## Brief\nUse approach B",
                       "## Findings Ledger", "- Outcome: `different_approach`", "Owner's why: owner says"):
            self.assertIn(needle, row["body"])
        trail = _rows("spawn_amendment")
        self.assertEqual(len(trail), 1)
        self.assertEqual(trail[0]["evidence"]["idempotency_key"], ra.amendment_idempotency_key(WS, "u1", decision_id))
        self.assert_handoff_keeps_the_promise(first["task_id"])
        self.assert_builds_continue_under_the_decision(first["task_id"], decision_id)

    def assert_handoff_keeps_the_promise(self, card_id: str) -> None:
        from factonio.config.config import holdout_dir_path, spec_file_path
        from factonio.entrypoints import agent_tools
        from factonio.orchestrator import define_guardrails as dg

        def complete() -> Optional[dict[str, Any]]:
            dg.clear_define_card_cache()
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
                return agent_tools.completion_directive(None, "kanban_complete", {"summary": "amended"})

        spec_file_path(WS).write_text(SPEC.replace("plan A", "plan B"), encoding="utf-8")
        (holdout_dir_path(WS) / "s2.md").write_text("Given approach B, then hello.\n", encoding="utf-8")
        self.assertIsNone(complete())
        spec_file_path(WS).write_text(SPEC.replace("- [ ] greets", "- [ ] greets twice"), encoding="utf-8")
        out = complete() or {}
        self.assertEqual(out.get("action"), "block", out)
        self.assertIn("- promise_changed: ", out["message"])
        self.assertIn('kind "needs_input"', out["message"])
        spec_file_path(WS).write_text(SPEC, encoding="utf-8")

    def assert_builds_continue_under_the_decision(self, card_id: str, decision_id: str) -> None:
        waiting = _spawn(self.tools)
        self.assertEqual(waiting["retry_limit"]["awaiting"], "amendment")
        self.assertIn("`factonio_spawn_amendment`", waiting["error"])
        _complete(card_id, {"phase": "define", "planned_units": 1})
        for _ in range(2):  # max_retries + 1 Builds under the decision
            built = _spawn(self.tools)
            self.assertIs(built["ok"], True, built)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[built["task_id"]]["body"]), decision_id)
        spent = _spawn(self.tools)
        self.assertEqual((spent["ok"], spent["retry_limit"]["decision_id"]), (False, decision_id))

    def test_spec_conflict_carries_no_digest_and_is_idempotent_per_decision(self):
        decision_id = _decided(self.tools, "spec_conflict")
        first = _amend(self.tools, "spec_conflict")
        self.assertIs(first["ok"], True, first)
        self.assertIsNone(first["promise_digest"])
        body = _cards()[first["task_id"]]["body"]
        self.assertEqual((ra.parse_amendment_stamp(body), ra.parse_promise_digest(body)), (decision_id, None))
        self.assertIn("The owner approved a change to the promised behaviour", body)
        self.assertEqual(_amend(self.tools, "spec_conflict")["task_id"], first["task_id"])
        self.assertIn("different_approach, not spec_conflict", _amend(self.tools, "approach")["error"])

    def test_scenario_fix_needs_an_open_non_code_finding(self):
        at_limit()
        _seed([_define_card()], {})
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "scenario_fix"), "open non-code", before)
        beh = card("t_beh", "behavior", 4)
        beh["parents"] = ("t_b2",)
        finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o",
                   "expected": "e"}
        _seed([beh], {"t_beh": [run("inconclusive", [finding], head_sha=SHA2)]})
        out = _amend(self.tools, "scenario_fix", idempotency_key="fix-1")
        self.assertIs(out["ok"], True, out)
        body = _cards()[out["task_id"]]["body"]
        self.assertEqual((ra.parse_amendment_stamp(body), ra.parse_promise_digest(body), out["decision_id"]),
                         (None, ra.promise_digest(SPEC), None))
        self.assertIn("`t_beh#1` (lane `behavior`", body)
        self.assertEqual(_amend(self.tools, "scenario_fix", idempotency_key="fix-1")["task_id"], out["task_id"])
        self.assertNotEqual(_amend(self.tools, "scenario_fix")["task_id"], out["task_id"])

    def test_an_owner_promise_approval_lets_exactly_that_card_hand_off_a_changed_promise(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.retry_limit import record_promise_approval

        _decided(self.tools, "different_approach")
        card_id = _amend(self.tools, "approach")["task_id"]
        _open_non_code("u1")
        other = _amend(self.tools, "scenario_fix", idempotency_key="other")["task_id"]
        changed = SPEC.replace("- [ ] greets", "- [ ] greets twice")
        spec_file_path(WS).write_text(changed, encoding="utf-8")
        self.assertIn("--approve-promise", (_handoff_directive(card_id) or {}).get("message", ""))
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
            with self.assertRaises(PermissionError):
                record_promise_approval(REPO, WS, "u1", card_id, "ok", actor="worker")
            self.assertEqual(_approve(card_id)[0], 1)
        self.assertIn("reserved", json.dumps(_call_tool(self.tools, "factonio_log_decision", decision="promise_approval",
                                                         why="w", workstream=WS, card_id=card_id)))
        self.assertEqual(_rows("promise_approval"), [])
        self.assertEqual(_approve(card_id, "--unit", "u2")[0], 1)  # bound to the Card's own Unit
        code, out = _approve(card_id)
        self.assertEqual(code, 0, out)
        row = _rows("promise_approval")[0]
        self.assertEqual((row["card_id"], row["actor"], row["evidence"]["promise_digest"]),
                         (card_id, "cli", ra.promise_digest(SPEC)))
        self.assertIsNone(_handoff_directive(card_id))
        self.assertIn("- promise_changed: ", (_handoff_directive(other) or {}).get("message", ""))
        self.assertIn("decided once", _approve(card_id)[1])
        self.assertEqual(len(_rows("promise_approval")), 1)

    def test_a_promise_approval_works_for_a_scenario_fix_without_an_assessment(self):
        from factonio.config.config import spec_file_path

        at_limit()
        _seed([_define_card()], {})
        _open_non_code("u1")
        card_id = _amend(self.tools, "scenario_fix")["task_id"]
        spec_file_path(WS).write_text(SPEC.replace("- no wave", "- no bow"), encoding="utf-8")
        self.assertIn("- promise_changed: ", (_handoff_directive(card_id) or {}).get("message", ""))
        self.assertEqual(_approve(card_id)[0], 0)
        self.assertIsNone(_handoff_directive(card_id))

    def test_only_a_digest_stamped_amendment_card_can_get_a_promise_approval(self):
        decision_id = _decided(self.tools, "spec_conflict")
        conflict = _amend(self.tools, "spec_conflict")["task_id"]
        assess_id = next(c for c, r in _cards().items() if r["title"].startswith("[assess]"))
        for target in (conflict, assess_id, "t_def", "t_missing"):
            with self.subTest(target=target):
                code, out = _approve(target)
                self.assertEqual(code, 1, out)
        _seed([amendment_card(decision_id, "approach", cid="t_forged", unit="u1", workstream="other-ws")], {})
        self.assertIn("Workstream 'other-ws'", _approve("t_forged")[1])
        self.assertEqual(_rows("promise_approval"), [])

    def test_the_same_scenario_fix_key_in_two_units_yields_two_cards(self):
        _seed([_define_card()], {})
        for unit in ("u2", "u3"):
            _open_non_code(unit, build=True)
        first = {u: _amend(self.tools, "scenario_fix", unit=u, idempotency_key="shared")["task_id"] for u in ("u2", "u3")}
        self.assertNotEqual(first["u2"], first["u3"])
        for unit in ("u3", "u2"):
            again = _amend(self.tools, "scenario_fix", unit=unit, idempotency_key="shared")
            self.assertEqual((again["task_id"], again["replayed"], again["unit"]), (first[unit], True, unit))
            self.assertEqual(ra.amendment_binding_failures(_cards()[first[unit]] | {"skills": json.dumps(
                ["factonio:define"])}, workstream=WS, unit=unit, reason="scenario_fix", decision_id=None), [])
        self.assertEqual(len(_rows("spawn_amendment")), 2)

    def test_a_replay_key_naming_another_units_card_is_refused(self):
        _seed([_define_card()], {})
        _open_non_code("u2", build=True)
        stolen = ra.amendment_idempotency_key(WS, "u2", None, "k")
        with contextlib.closing(_db()) as conn, conn:  # a Card of u1 that holds u2's key: never returned for u2
            conn.execute("INSERT INTO tasks (id, title, body, status, skills, tenant, idempotency_key, created_at) "
                         "SELECT 't_u1am', title, body, 'todo', skills, tenant, ?, 99 FROM tasks WHERE id = 't_def'",
                         (stolen,))
        before = set(_cards())
        out = _amend(self.tools, "scenario_fix", unit="u2", idempotency_key="k")
        self.assert_nothing_created(out, "not this amendment", before)

    def test_bad_arguments_a_paused_or_closed_workstream_create_nothing(self):
        from factonio import trail
        from factonio.orchestrator.pause_actions import pause_workstream

        _decided(self.tools, "different_approach")
        before = set(_cards())
        for bad, needle in (({"reason": "rewrite"}, "reason must be exactly one of"), ({"brief": " "}, "non-blank"),
                            ({"brief": "a\x00b"}, "NUL"), ({"unit": "Bad Unit"}, "unit"),
                            ({"idempotency_key": "k"}, "applies only to scenario_fix"),
                            ({"repo": "nope/nope"}, "not registered")):
            with self.subTest(bad=bad):
                args = {"repo": REPO, "workstream": WS, "unit": "u1", "reason": "approach", "brief": "b", **bad}
                self.assert_nothing_created(_call_tool(self.tools, "factonio_spawn_amendment", **args), needle, before)
        with mock.patch("factonio.orchestrator.guards.facade") as fac:
            fac.return_value._closure_snapshot.return_value = ({"ok": True, "closed": True, "reason": "done"}, [], {})
            self.assert_nothing_created(_amend(self.tools, "approach"), "is closed", before)
        trail.log_decision("start_workstream", workstream=WS, phase="define", result="spawned")
        self.assertIs(pause_workstream(WS, why="hold")["ok"], True)
        paused = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "pause", paused)
        self.assertIn("factonio_spawn_amendment", self.tools)
        self.assertNotIn("factonio_spawn_amendment", _worker_tools())


class TestGuidance(unittest.TestCase):
    def test_define_states_the_amendment_deliverable(self):
        skill = (PLUGIN_ROOT / "skills/define/SKILL.md").read_text(encoding="utf-8")
        section = skill.split("\n## Amendment\n", 1)[1].split("\n## ", 1)[0]
        for needle in ("`[amend]` Card", "`spec.md`, `acceptance.md` and the Unit's scenarios amended consistently",
                       "other Units' content kept", "promised behaviour unchanged unless the Card says the owner approved"):
            self.assertIn(needle, section)

    def test_guidance_states_the_limit_flow_and_drops_the_contradicting_advice(self):
        files = ("skills/orchestrator/SKILL.md", "skills/orchestrator/references/workflow-reference.md",
                 "docs/pipeline.md", "docs/cli-and-tools.md", "src/factonio/__init__.py",
                 "src/factonio/entrypoints/agent_tools_schemas.py", "skills/build/SKILL.md")
        for rel in files:
            text = (PLUGIN_ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                for retired in ("Attack the Premise on Retry 3", "Retry spiral breaker", "over budget, escalate",
                                "Attack the Premise probe", "allow_retry_overflow=True"):
                    self.assertNotIn(retired, text)
        skill = (PLUGIN_ROOT / "skills/orchestrator/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("never on silence", skill)
        assess = (PLUGIN_ROOT / "skills/assess/SKILL.md").read_text(encoding="utf-8")
        for needle in ra.OUTCOMES + ("`inventory`", "\"recommendation\"", "holdout/", "`why`"):
            self.assertIn(needle, assess)


ADVICE = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "could be tidier"}


def advisory_board(lane: Optional[str], newest: Optional[dict[str, Optional[list[dict[str, Any]]]]] = None) -> None:
    """Two verified Builds of ``u1``; the first round's ``lane`` Verdict passed recording one advisory (``None``: no
    advisory), every later one passed with no finding unless ``newest`` replaces its runs (``None``: no such Card)."""
    tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_h1", "behavior", 2),
             card("t_b2", "build", 3), card("t_c2", "code", 4), card("t_h2", "behavior", 5)]
    runs: dict[str, Optional[list[dict[str, Any]]]] = {
        "t_b1": [run(head_sha=SHA1)], "t_b2": [run(head_sha=SHA2)], "t_c2": [run("pass", [])],
        "t_h2": [run("pass", [])], **(newest or {}),
        "t_c1": [run("pass", [ADVICE] if lane == "code" else [])],
        "t_h1": [run("pass", [ADVICE] if lane == "behavior" else [])]}
    _seed([t for t in tasks if runs[t["id"]] is not None], {k: v for k, v in runs.items() if v is not None})


def _persisted() -> tuple[set[str], int, int]:
    """The board's Card ids and the Trail's Build and assessment spawn receipts."""
    return set(_cards()), len(_rows("spawn_build")), len(_rows("spawn_assessment"))


def _mechanical_failure(build_id: str = "t_b2") -> str:
    from factonio import trail

    trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build_id,
                       evidence={"status": "fail", "public_errors": ["ruff failed"], "unit": "u1"})
    return next(r["id"] for r in _rows("mechanical_verify"))


class TestAdvisoryOnlyRouting(unittest.TestCase):
    """Real spawns on an isolated board: an open advisory alone creates no Build, assessment or Trail receipt below
    or at the limit, in either built-in lane; every independent reason still routes as before."""

    def assert_refused(self, tools: dict[str, Any], advisory_id: str) -> None:
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        before = _persisted()
        with self.assertRaisesRegex(ValueError, f"only open advisories {advisory_id} remain and no repair is owed"
                                    ) as caught:
            spawn_build_card(REPO, WS, "Again", "Only advice is open", unit="u1")
        self.assertNotIsInstance(caught.exception, RetryLimitReached)
        out = _spawn(tools)
        self.assertEqual((out["ok"], "retry_limit" in out), (False, False), out)
        self.assertIn("never spends a Retry or starts an assessment", out["error"])
        self.assertEqual(_persisted(), before)

    def test_an_open_advisory_alone_spawns_nothing_in_either_lane_below_or_at_the_limit(self):
        tools = _tools()
        for lane, advisory_id in (("code", "t_c1#1"), ("behavior", "t_h1#1")):
            for limit in (3, 1):
                with self.subTest(lane=lane, limit=limit), isolated_hermes_home() as home:
                    _register(home, max_retries=limit)
                    advisory_board(lane)
                    self.assert_refused(tools, advisory_id)
                    self.assertEqual(_persisted(), ({"t_b1", "t_c1", "t_h1", "t_b2", "t_c2", "t_h2"}, 0, 0))

    def test_independent_reasons_still_route_to_a_build_or_the_one_assessment(self):
        tools = _tools()
        for limit in (3, 1):
            with self.subTest(limit=limit), isolated_hermes_home() as home:
                _register(home, max_retries=limit)
                advisory_board("code")
                receipts = [_mechanical_failure()]
                if limit == 1:  # a failed third Build spends the one Retry: its round has no Verify Card
                    _seed([card("t_b3", "build", 6), card("t_b4", "build", 7)], {})
                    receipts.append(_mechanical_failure("t_b4"))
                out = _spawn(tools)
                card_id = out["task_id"] if limit == 3 else out["retry_limit"]["assessment_task_id"]
                body = _cards()[card_id]["body"]
                self.assertEqual(ra.ledger_open_code_ids(body), [f"{receipt}#1" for receipt in receipts])
                self.assertIn("`t_c1#1`", body.split(f"### {fl.GROUP_OPEN_ADVISORY}", 1)[1])
                self.assertEqual(_persisted()[1:], (1, 0) if limit == 3 else (0, 1))
        cases = {"clean ledger": (None, None),
                 "blocking code": ("code", {"t_c2": [run("reject", [{"rule": "r", "kind": "code", "issue": "x"}])]}),
                 "legacy reject without a finding": ("code", {"t_c2": [run("reject", [])]}),
                 "newest Build unverified": ("behavior", {"t_c2": None, "t_h2": None})}
        for name, (lane, newest) in cases.items():
            with self.subTest(case=name), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                advisory_board(lane, newest)
                out = _spawn(tools)
                self.assertIs(out["ok"], True, out)
                self.assertEqual(_persisted()[1:], (1, 0))

    def test_a_superseded_reject_is_no_independent_reason(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            advisory_board("code", {"t_c2": [run("reject", [])]})
            later = card("t_c3", "code", 6)
            _seed([later], {"t_c3": [run("pass", [])]})
            self.assert_refused(tools, "t_c1#1")

    def test_an_idempotent_replay_returns_its_card_and_an_unspent_owner_decision_still_allows_one_build(self):
        from factonio.orchestrator import spawn_build_card

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            advisory_board("behavior")
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET idempotency_key = 'k-b2' WHERE id = 't_b2'")
            before = _persisted()
            self.assertEqual(spawn_build_card(REPO, WS, "Again", "x", unit="u1", idempotency_key="k-b2")["task_id"],
                             "t_b2")
            self.assertEqual((_persisted()[0], _persisted()[2]), (before[0], 0))  # no new Card, no assessment
            self.assertEqual([r["card_id"] for r in _rows("spawn_build")], ["t_b2"])  # the replay names its Card
            self.assert_refused(tools, "t_h1#1")
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            owner = TestOwnerDecision()
            decision_id = owner._amended(tools)
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c2'", (json.dumps(
                    {"verdict": "pass", "findings": [ADVICE], "prior_findings": [
                        {"id": i, "status": "fixed", "evidence": "re-ran"} for i in ("t_c1#1", "t_c1#2")]}),))
            first = _spawn(tools)
            self.assertIs(first["ok"], True, first)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[first["task_id"]]["body"]), decision_id)
            _complete(first["task_id"], {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40})
            verify = {**card("t_c3", "code", 0), "created_at": 4_000_000_000, "parents": (first["task_id"],)}
            _seed([verify], {"t_c3": [run("pass", [], head_sha="3" * 40)]})
            self.assert_refused(tools, "t_c2#1")


class TestAdvisoryOnlyRetry(unittest.TestCase):
    """`advisory_only_retry`: open advisories alone never justify a Retry; any independent reason keeps it."""

    def refused(self, ids: tuple[str, ...] = ("t_c1#1",), builds: Optional[list[dict[str, Any]]] = None, *,
                passed: bool = True, unfinished: tuple[str, ...] = (), dec: Optional[dict[str, Any]] = None
                ) -> list[str]:
        gov = ra.governing_decision([dec], "u1") if dec else None
        return ra.advisory_only_retry(list(ids), [build()] if builds is None else builds, round_passed=passed,
                                      unfinished=list(unfinished), decision=gov)

    def test_open_advisories_alone_are_refused_and_independent_reasons_keep_the_request(self):
        self.assertEqual(self.refused(("t_c1#1", "t_h1#2")), ["t_c1#1", "t_h1#2"])
        self.assertEqual(self.refused(()), [])  # a clean ledger or one owing a repair: no advisory-only refusal
        self.assertEqual(self.refused(passed=False), [])  # unverified newest Build or a non-pass Verdict
        self.assertEqual(self.refused(unfinished=("t_c3",)), [])  # its own guard refuses instead
        self.assertEqual(self.refused(builds=[], passed=False), [])  # a Unit's first Build
        for choice in ("complete_fix", "different_approach", "spec_conflict", "verification_problem"):
            with self.subTest(choice=choice):
                self.assertEqual(self.refused(dec=decision(D1, choice)), [])  # the owner's unspent decision
                self.assertEqual(self.refused(builds=[build(), build(D1, "b2")], dec=decision(D1, choice)),
                                 ["t_c1#1"])  # once a Build is stamped with it, advisories alone owe nothing
                self.assertEqual(self.refused(builds=[build(D2, "b2")], dec=decision(D1, choice)), [])


# --- Repeated blocker below the Retry limit: the same assessment, one Retry early ------------------------------------


class TestEarlyAssessment(unittest.TestCase):
    def setUp(self) -> None:
        self.tools = _tools()

    def board(self, *edits: Edit, lane: str = "code") -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        _register(stack.enter_context(isolated_hermes_home()), max_retries=3)
        repeat_board(*edits, lane=lane)
        return stack

    def assert_waits(self, awaiting: str = "assessment", used: int = 1, decision_id: Optional[str] = None,
                     blocker: str = "t_v1#1") -> str:
        """One request is refused below the limit with no Build; the assessment id it waits on."""
        builds = len(_rows("spawn_build"))
        out = _spawn(self.tools)
        self.assertIs(out["ok"], False, out)
        self.assertEqual({**out["retry_limit"], "assessment_task_id": None},
                         {"unit": "u1", "retries_used": used, "max_retries": 3, "assessment_task_id": None,
                          "decision_id": decision_id, "awaiting": awaiting}, out)
        self.assertIn(f"same blocking findings open ({blocker}); this is no exhausted limit", out["error"])
        self.assertEqual(len(_rows("spawn_build")), builds)
        return str(out["retry_limit"]["assessment_task_id"])

    def assert_builds(self, decision_id: Optional[str] = None) -> str:
        """One request creates exactly one Build Card and no assessment; its id."""
        before, assessments = set(_cards()), len(_rows("spawn_assessment"))
        out = _spawn(self.tools)
        self.assertIs(out["ok"], True, out)
        self.assertEqual((set(_cards()) - before, len(_rows("spawn_assessment"))), ({out["task_id"]}, assessments))
        self.assertEqual(ra.parse_retry_decision_stamp(_cards()[out["task_id"]]["body"]), decision_id)
        return str(out["task_id"])

    def decide(self, assess_id: str, choice: str) -> str:
        code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                             "--choice", choice, "--why", "owner says", "--confirm", "--json")
        self.assertEqual(code, 0, out)
        return str(json.loads(out)["decision_id"])

    def test_early_assessment_wait_keeps_one_assessment_from_the_repeat_to_the_owner(self):
        for lane in ("code", "behavior"):
            with self.subTest(lane=lane), self.board(lane=lane):
                before = set(_cards())
                assess_id = self.assert_waits()
                self.assertEqual(self.assert_waits(), assess_id)
                row = _cards()[assess_id]
                self.assertEqual((row["title"], ra.parse_repeated_blockers(row["body"])),
                                 ("[assess] Repeated blocker: u1", ["t_v1#1"]))
                self.assertIn("- Retry assessment: retries 1 of 3\n", row["body"])
                self.assertIn("A completed repair left the same blocking findings open (`t_v1#1`)", row["body"])
                self.assertEqual(ra.ledger_open_code_ids(row["body"]), ["t_v1#1"])
                _complete(assess_id, _full_fix(assess_id))
                self.assertEqual(self.assert_waits("owner_decision"), assess_id)
                self.assertNotIn("Desktop Inbox", _spawn(self.tools)["error"])
                _seed([card("t_v3", lane, 4, status="running")], {})  # no recheck, running or done, ends the wait
                self.assertEqual(self.assert_waits("owner_decision"), assess_id)
                _complete("t_v3", {"verdict": "reject", "findings": [BLOCKER], "head_sha": SHA2,
                                   "prior_findings": _open("t_v1#1", status="fixed")})
                self.assertEqual(self.assert_waits("owner_decision"), assess_id)
                self.assertEqual((set(_cards()) - before, len(_rows("spawn_assessment"))), ({assess_id, "t_v3"}, 1))

    def test_early_assessment_wait_follows_recorded_links_across_rounds_panels_and_local_branches(self):
        third = (_meta("t_v2", verdict="pass", prior_findings=[]), _header("t_v2", "- Prior findings: none"),
                 _add("t_b3", "build", 5, pr_number=7, repo=REPO, head_sha="3" * 40, corrections=_corrects("t_v1#1")),
                 _add("t_v3", "code", 6, "t_b3", verdict="reject", prior_findings=_open("t_v1#1"), head_sha="3" * 40))
        panel = (_add("t_v2b", "code", 4, "t_b2", verdict="pass", head_sha=SHA2), *(_header(
            cid, "- Verification panel: `vp_abc` (rigor=`high`, vendor=`v`, model=`m`)") for cid in ("t_v2", "t_v2b")))
        local = (_local("t_b1", "f/one"), _local("t_b2", "f/two"), _header("t_b2", "- Seed branch: `f/one`"),
                 _header("t_v2", f"- Repository: `{REPO}` (`/r`)\n- Local branch target: `f/two` (base=`main`, head=`{SHA2}`)"))
        stamped = (_header("t_v2", f"- Pull Request: `{REPO}#7`"), _meta("t_v2", pr_number=7, repo="svc"))
        for name, edits, used in (("a repair two rounds later", third, 2), ("a split panel", panel, 1),
                                  ("a seeded local Retry", local, 1), ("a stamped check target", stamped, 1)):
            with self.subTest(name), self.board(*edits):
                self.assertIn(self.assert_waits(used=used), _cards())

    def recheck_clears_the_repeat(self) -> None:
        _seed([{**card("t_v3", "code", 40), "parents": ("t_b2",)}], {"t_v3": [run(
            "reject", [BLOCKER], prior_findings=_open("t_v1#1", status="fixed"), head_sha=SHA2)]})

    def assert_release(self, assess_id: str) -> None:
        """Only the owner's decision on the finished ``assess_id`` ends its wait, with one decision-stamped Build."""
        _complete(assess_id, _full_fix(assess_id))  # an archived Card is restored to Ready and finishes
        self.assertEqual(self.assert_waits("owner_decision"), assess_id)
        self.assertEqual((_rows("spawn_build"), len(_rows("spawn_assessment"))), ([], 1))
        decision_id = self.decide(assess_id, "complete_fix")
        archive(assess_id)  # a recorded decision keeps its effect
        self.assert_builds(decision_id)

    def test_early_assessment_wait_outlives_archival_of_its_assessment(self):
        for finished in (True, False):
            with self.subTest(finished=finished), self.board():
                assess_id = self.assert_waits()
                if finished:
                    _complete(assess_id, _full_fix(assess_id))
                archive(assess_id)
                if not finished:
                    self.assertEqual(self.assert_waits(), assess_id)
                self.recheck_clears_the_repeat()
                self.assertEqual(self.assert_waits(), assess_id)  # archived is neither an outcome nor a decision
                self.assertIn("if it is archived, restore it to Ready", _spawn(self.tools)["error"])
                self.assertEqual(_run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                                          "--choice", "complete_fix", "--why", "w", "--confirm", "--json")[0], 1)
                self.assert_release(assess_id)

    def test_early_assessment_wait_is_kept_on_a_reused_limit_assessment(self):
        for archived in (False, True):
            with self.subTest(archived=archived), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board()
                assess_id = _spawn(self.tools)["retry_limit"]["assessment_task_id"]
                body = _cards()[assess_id]["body"]
                self.assertEqual(ra.parse_repeated_blockers(body), [])
                if archived:
                    archive(assess_id)
                _register(home, max_retries=3)
                self.assertEqual(self.assert_waits(), assess_id)
                kept = _cards()[assess_id]["body"]
                self.assertEqual(kept.replace("- Repeated blockers: `t_v1#1`\n", "", 1), body)
                self.recheck_clears_the_repeat()
                self.assertEqual(self.assert_waits(), assess_id)
                self.assertEqual(_cards()[assess_id]["body"], kept)
                self.assert_release(assess_id)

    def test_early_assessment_release_needs_the_owners_decision_on_that_assessment(self):
        from factonio import trail

        with self.board():
            assess_id = self.assert_waits()
            _complete(assess_id, _full_fix(assess_id))
            trail.log_decision("retry_limit_decision", workstream=WS, repo_slug="acme-svc", phase="build", why="w",
                               evidence={"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": "t_b2",
                                         "choice": "complete_fix"})
            self.assertEqual(self.assert_waits("owner_decision"), assess_id)  # bound to no assessment: grants nothing
            decision_id = self.decide(assess_id, "complete_fix")
            build_id = self.assert_builds(decision_id)
            inventory = _cards()[build_id]["body"].split(ra.FIX_INVENTORY_HEADING, 1)[1].split("\n## ", 1)[0]
            self.assertIn("- `t_v1#1` at a.py:1: v", inventory)
            spent = _spawn(self.tools)["retry_limit"]
            self.assertEqual((spent["awaiting"], spent["retries_used"], spent["decision_id"]), ("verify", 2, decision_id))
            self.assertEqual((len(_rows("spawn_build")), len(_rows("spawn_assessment"))), (1, 1))

    def test_early_assessment_release_keeps_each_choices_own_effect_and_no_standing_permission(self):
        with self.board():
            assess_id = self.assert_waits()
            _complete(assess_id, {"outcome": "verification_problem", "why": "w", "recommendation": "r"})
            self.decide(assess_id, "verification_problem")
            self.assertEqual(_spawn(self.tools)["retry_limit"]["awaiting"], "none")
            self.assertEqual(_rows("spawn_build"), [])
        with self.board():
            assess_id = self.assert_waits()
            _complete(assess_id, {"outcome": "different_approach", "why": "w", "recommendation": "r"})
            decision_id = self.decide(assess_id, "different_approach")
            self.assertEqual(_spawn(self.tools)["retry_limit"]["awaiting"], "amendment")
            _seed([amendment_card(decision_id, "approach", status="done")], {})
            build_id = self.assert_builds(decision_id)
            _complete(build_id, {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40, "corrections": _corrects("t_v1#1")})
            _seed([{**card("t_v3", "code", 30), "parents": (build_id,)}], {"t_v3": [run(
                "reject", [], prior_findings=_open("t_v1#1"), head_sha="3" * 40)]})
            again = self.assert_waits(used=2, decision_id=decision_id)  # the older decision still has Builds left
            self.assertNotEqual(again, assess_id)

    def test_early_assessment_control_without_a_confirmed_repeat_repairs_as_usual(self):
        for name, edits in CONTROLS.items():
            with self.subTest(name), self.board(*edits):
                self.assert_builds()

    def test_early_assessment_control_keeps_the_advisory_refusal_and_the_ordinary_limit(self):
        with self.board(_meta("t_v1", findings=[ADVICE]), _meta("t_v2", verdict="pass")):
            before = _persisted()
            self.assertIn("only open advisories t_v1#1 remain", _spawn(self.tools)["error"])
            self.assertEqual(_persisted(), before)
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            repeat_board(_meta("t_v2", findings=[BLOCKER], prior_findings=[]))
            out = _spawn(self.tools)
            self.assertIn("Retry budget exhausted: 1 of 1", out["error"])
            body = _cards()[out["retry_limit"]["assessment_task_id"]]["body"]
            self.assertEqual((ra.parse_repeated_blockers(body), len(_rows("spawn_assessment"))), ([], 1))
            self.assertIn("The Unit reached its Retry limit.", body)


PURE_CORE_CASES = (TestStampsAndDecisions, TestRetryAllowance, TestQuickDirectedCore, TestAssessmentOutcome,
                   TestDecisionBinding, TestAmendmentCore, TestAdvisoryOnlyRetry)


def _cases(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for item in suite:
        yield from _cases(item) if isinstance(item, unittest.TestSuite) else (item,)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: Optional[str]) -> unittest.TestSuite:
    """The zero-I/O cases first, so a failfast mutation run (`mutation-core`) kills a pure-core mutant before the
    slower shell cases run."""
    first = [loader.loadTestsFromTestCase(case) for case in PURE_CORE_CASES]
    rest = [test for test in _cases(tests) if not isinstance(test, PURE_CORE_CASES)]
    return unittest.TestSuite([*first, unittest.TestSuite(rest)])


if __name__ == "__main__":
    unittest.main()
