"""Unit `findings-ledger`: the pure-core ledger (ids, lanes, rounds, kinds, statuses, the Behavior barrier), the generated
`## Findings Ledger` on every Retry Build Card, the complete-round precondition, the implicit Unit's Retry budget, and
the Verify handoff rules (`complete-verify-reports`; its Card and hook shell is tests/test_verify_reports.py), and the
non-code-only and recurrence rules (`non-code-findings`; shells in tests/test_non_code_findings.py)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, init_trail_store, isolated_hermes_home, write_spec

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl  # noqa: E402  (sys.path set above)
from factonio.verification.panel import summarize_unit_retries  # noqa: E402

from tests._ledger_fixtures import (  # noqa: E402,F401
    FIXED, REPO, SHA1, SHA2, SHA3, SHA4, SPECIALIST, WS, card, mechanical_failure, reviewed, reviewer, run,
    seed_numbered,
)


HIDDEN = "/home/x/plugin-data/factonio/runs/ws/holdout/u1/login.md"
# What one evidenced ``fixed`` report decides per lane when no Card states a numbered target: a specialist's status
# counts only between results of the same reviewer on one numbered Change (`_valid_decider`).
UNNUMBERED = {"code": "fixed", "behavior": "fixed", "specialist": "open"}


def receipt(rid: str, status: str, errors: list[Any], *, unit: Optional[str] = "u1", card_id: str = "",
            head: str = SHA1) -> dict[str, Any]:
    return {"id": rid, "decision": "mechanical_verify", "card_id": card_id,
            "evidence": {"status": status, "public_errors": errors, "unit": unit, "head_sha": head}}


BEHAVIOR_FINDING = {"rule": "login works", "kind": "code", "input": "POST /login", "observed": f"see {HIDDEN}",
                    "expected": "200", "script": "curl ...", "scenario": "login.md"}


def round_one() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    tasks = [card("t_b1", "build", 0), card("t_code", "code", 1), card("t_beh", "behavior", 2)]
    runs = {"t_b1": [run(head_sha=SHA1)],
            "t_code": [run("reject", [{"rule": "r1", "kind": "code", "location": "a.py:1", "issue": "bad"},
                                      "plain string finding"], head_sha=SHA1)],
            "t_beh": [run("reject", [BEHAVIOR_FINDING], head_sha=SHA1)]}
    return tasks, runs


def round_two() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    tasks, runs = round_one()
    tasks += [card("t_b2", "build", 3), card("t_code2", "code", 4), card("t_beh2", "behavior", 5)]
    runs.update({
        "t_b2": [run(head_sha=SHA2)],
        "t_code2": [run("reject", [{"rule": "r3", "kind": "code", "issue": "new"}], head_sha=SHA2,
                        prior_findings=[{"id": "t_code#1", "status": "fixed"}, {"id": "t_code#2", "status": "open"}])],
        "t_beh2": [run("pass", [], head_sha=SHA2)],
    })
    return tasks, runs


def by_id(ledger: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["id"]: e for e in ledger["entries"]}


def panel_lane(cid: str, n: int, vendor: str, panel: str = "vp_abc") -> dict[str, Any]:
    return card(cid, "code", n, header=f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n")


def status_of(tasks: list[dict[str, Any]], runs: dict[str, Any], fid: str) -> str:
    return by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))[fid]["status"]


class TestLedgerUseCases(unittest.TestCase):
    def test_round_one_lists_every_finding_open_with_behavior_symptoms_only(self):
        ledger = fl.build_findings_ledger(*round_one(), [], unit="u1")
        entries = by_id(ledger)
        self.assertEqual(list(entries), ["t_code#1", "t_code#2", "t_beh#1"])
        self.assertEqual({e["status"] for e in entries.values()}, {"open"})
        self.assertEqual({e["kind"] for e in entries.values()}, {"code"})
        self.assertEqual({e["round"] for e in entries.values()}, {1})
        self.assertEqual({e["head_sha"] for e in entries.values()}, {SHA1})
        beh = entries["t_beh#1"]
        self.assertEqual((beh["lane"], beh["rule"]), ("behavior", "login works"))
        self.assertEqual(beh["details"], {"input": "POST /login", "observed": fl.WITHHELD_BARRIER, "expected": "200"})
        self.assertEqual(entries["t_code#1"]["details"], {"location": "a.py:1", "issue": "bad"})
        self.assertEqual(entries["t_code#2"]["details"], {"finding": "plain string finding"})
        self.assertEqual(entries["t_code#2"]["rule"], fl.RULE_NOT_STATED)
        text = fl.render_findings_ledger(ledger, retry_number=1, max_retries=3)
        for leaked in ("holdout", "login.md", "curl", "script", "scenario:"):
            self.assertNotIn(leaked, text)
        self.assertIn("Counts: open code 3, open non-code 0, fixed 0; this is Retry 1 of max_retries 3.", text)

    def test_round_two_statuses_follow_the_newest_later_verdict_of_each_lane(self):
        ledger = fl.build_findings_ledger(*round_two(), [], unit="u1")
        groups = fl.ledger_groups(ledger)
        self.assertEqual([e["id"] for e in groups[fl.GROUP_OPEN_CODE]], ["t_code#2", "t_code2#1"])
        self.assertEqual([e["id"] for e in groups[fl.GROUP_FIXED]], ["t_code#1", "t_beh#1"])
        self.assertEqual(groups[fl.GROUP_OPEN_NON_CODE], [])
        self.assertEqual(by_id(ledger)["t_code2#1"]["round"], 2)
        text = fl.render_findings_ledger(ledger, retry_number=2, max_retries=3)
        order = [text.index(f"### {g}") for g in (fl.GROUP_OPEN_CODE, fl.GROUP_OPEN_NON_CODE, fl.GROUP_FIXED)]
        self.assertEqual(order, sorted(order))
        self.assertIn(f"### {fl.GROUP_OPEN_NON_CODE}\nnone\n", text)
        self.assertIn(fl.NO_UNREQUESTED_SURFACE, text)

    def test_bare_string_and_symptomless_behavior_findings_are_withheld_with_their_id(self):
        tasks = [card("t_b1", "build", 0), card("t_beh", "behavior", 1)]
        runs = {"t_beh": [run("reject", ["scenario 3 failed at step 2", {"rule": "r", "script": "x"}])]}
        entries = by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        self.assertEqual(entries["t_beh#1"]["details"], {"finding": fl.WITHHELD_UNSTRUCTURED})
        self.assertEqual(entries["t_beh#2"]["details"], {"finding": fl.WITHHELD_UNSTRUCTURED})
        self.assertEqual((entries["t_beh#2"]["rule"], entries["t_beh#1"]["round"]), ("r", 1))
        rendered = fl.render_entry(entries["t_beh#1"])
        self.assertIn("`t_beh#1` (lane `behavior`, round 1", rendered)
        self.assertNotIn("scenario 3", rendered)

    def test_unfinished_verify_cards_name_only_the_units_open_lanes(self):
        tasks, _ = round_two()
        tasks[-1] = {**tasks[-1], "status": "running"}
        tasks.append(card("t_other", "code", 9, unit="u2", status="running"))
        tasks.append(card("t_old", "code", 10, status="cancelled"))
        self.assertEqual(fl.unfinished_verify_cards(tasks, "u1"), ["t_beh2"])
        self.assertEqual(fl.unfinished_verify_cards(tasks, None), [])


class TestLedgerRules(unittest.TestCase):
    def test_kinds_fail_closed_to_code_and_route_non_code_to_their_own_group(self):
        tasks = [card("t_b1", "build", 0), card("t_beh", "behavior", 1)]
        items = [{"kind": k, "input": "i", "observed": "o", "expected": "e"}
                 for k in ("scenario", "verification", "Scenario", None, 3)]
        ledger = fl.build_findings_ledger(tasks, {"t_beh": [run("inconclusive", items)]}, [], unit="u1")
        self.assertEqual([e["kind"] for e in ledger["entries"]], ["scenario", "verification", "code", "code", "code"])
        groups = fl.ledger_groups(ledger)
        self.assertEqual(len(groups[fl.GROUP_OPEN_NON_CODE]), 2)
        self.assertEqual(len(groups[fl.GROUP_OPEN_CODE]), 3)

    def test_a_later_reject_that_does_not_list_a_finding_keeps_it_open(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2), card("t_c2", "code", 3),
                 card("t_b3", "build", 4), card("t_c3", "code", 5, status="blocked")]
        runs = {"t_c1": [run("reject", ["x"])], "t_c2": [run("reject", [])], "t_c3": [run("pass", [])]}
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_c1#1"]["status"], "open")
        runs["t_c2"] = [run("reject", [], prior_findings=[{"id": "t_c1#1", "status": "fixed"}])]
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_c1#1"]["status"], "fixed")

    def test_panel_lanes_decide_together_and_any_open_mark_wins(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2),
                 panel_lane("t_p1", 3, "openai"), panel_lane("t_p2", 4, "anthropic")]
        runs = {"t_c1": [run("reject", ["x", "y"])], "t_p1": [run("pass", [])],
                "t_p2": [run("reject", [], prior_findings=[{"id": "t_c1#1", "status": "fixed"},
                                                           {"id": "t_c1#2", "status": "open"}])]}
        entries = by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        self.assertEqual((entries["t_c1#1"]["status"], entries["t_c1#2"]["status"]), ("fixed", "open"))
        runs["t_p1"] = [run("pass", [], prior_findings=[{"id": "t_c1#1", "status": "open"}])]
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_c1#1"]["status"], "open")

    def test_a_deciding_panel_counts_its_lanes_created_before_the_findings_card(self):
        tasks = [card("t_b1", "build", 0), panel_lane("t_p1", 1, "openai"), card("t_c1", "code", 2),
                 panel_lane("t_p2", 3, "anthropic")]
        runs = {"t_c1": [run("reject", ["x"])], "t_p1": [run("pass", [])], "t_p2": [run("pass", [])]}
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "fixed")
        runs["t_p1"] = [run("pass", [], prior_findings=[{"id": "t_c1#1", "status": "open"}])]
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "open")
        runs["t_p1"] = [run("reject", [])]
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "open")
        tasks[1] = {**tasks[1], "status": "cancelled"}
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "fixed")

    def test_a_same_panel_sibling_never_decides_in_either_creation_order(self):
        for first, second in (("t_a", "t_o"), ("t_o", "t_a")):
            tasks = [card("t_b1", "build", 0), panel_lane(first, 1, "anthropic"), panel_lane(second, 2, "openai")]
            runs = {"t_a": [run("reject", [{"rule": "r", "kind": "code", "location": "a.py:1", "issue": "bad"}])],
                    "t_o": [run("pass", [], prior_findings=[{"id": "t_a#1", "status": "fixed"}])]}
            self.assertEqual(status_of(tasks, runs, "t_a#1"), "open", first)
            tasks.append(card("t_c9", "code", 3))
            runs["t_c9"] = [run("pass", [], prior_findings=[{"id": "t_a#1", "status": "fixed"}])]
            self.assertEqual(status_of(tasks, runs, "t_a#1"), "fixed", first)

    def test_re_verifying_the_same_build_decides_by_verify_card_order(self):
        for lane, header in (("code", ""), ("behavior", ""), ("specialist", reviewer("required"))):
            tasks = [card("t_b1", "build", 0), card("t_old", lane, 1, header=header),
                     card("t_new", lane, 2, header=header)]
            runs = {"t_old": [reviewed("reject", [{"rule": "r", "input": "i", "observed": "o", "expected": "e"}])],
                    "t_new": [reviewed("pass", [], prior_findings=[FIXED("t_old#1")])]}
            # a specialist finding is decided only through its recorded rounds (`rounds.binder`), which this has none
            # of: `retry_eligibility_cases.assert_specialist_status` holds its bound card-order cases
            self.assertEqual(status_of(tasks, runs, "t_old#1"), "open" if lane == "specialist" else "fixed", lane)
        tasks = [card("t_b1", "build", 0), card("t_old", "code", 1), panel_lane("t_n1", 2, "openai", "vp_new"),
                 panel_lane("t_n2", 3, "anthropic", "vp_new")]
        runs = {"t_old": [run("reject", ["bad"])], "t_n1": [run("pass", [])], "t_n2": [run("pass", [])]}
        self.assertEqual(status_of(tasks, runs, "t_old#1"), "fixed")

    def test_the_newest_card_decides_even_when_it_verifies_the_findings_older_build(self):
        tasks = [card("t_b1", "build", 0), card("t_old", "code", 1), card("t_b2", "build", 2),
                 card("t_new", "code", 3), {**card("t_late", "code", 4), "parents": ["t_b1"]}]
        runs = {"t_old": [run("reject", ["bad"])], "t_new": [run("pass", [])],
                "t_late": [run("reject", [], prior_findings=[{"id": "t_old#1", "status": "open"}])]}
        self.assertEqual(status_of(tasks, runs, "t_old#1"), "open")

    def test_a_late_card_verifying_an_older_build_never_fixes_a_newer_builds_finding(self):
        for lane, header in (("code", ""), ("behavior", ""), ("specialist", SPECIALIST.format(role="required"))):
            tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", lane, 2, header=header),
                     {**card("t_late", lane, 3, header=header), "parents": ["t_b1"]}]
            runs = {"t_new": [run("reject", [{"rule": "r", "input": "i", "observed": "o", "expected": "e"}])],
                    "t_late": [run("pass", [], prior_findings=[{"id": "t_new#1", "status": "fixed"}])]}
            ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
            self.assertEqual(by_id(ledger)["t_new#1"]["status"], "open", lane)
            self.assertEqual([(e["id"], e["round"]) for e in ledger["entries"]], [("t_new#1", 2)], lane)

    def test_a_late_older_build_pass_leaves_a_fixed_finding_fixed(self):
        for lane in ("code", "behavior"):
            tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", lane, 2),
                     card("t_fix", lane, 3), {**card("t_late", lane, 4), "parents": ["t_b1"]}]
            runs = {"t_new": [run("reject", [{"rule": "r", "input": "i", "observed": "o", "expected": "e"}])],
                    "t_fix": [run("pass", [], prior_findings=[{"id": "t_new#1", "status": "fixed"}])],
                    "t_late": [run("pass", [])]}
            self.assertEqual(status_of(tasks, runs, "t_new#1"), "fixed", lane)

    def test_a_late_card_verifying_an_older_build_reopens_a_newer_builds_finding(self):
        for lane in ("code", "behavior"):
            tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", lane, 2),
                     card("t_fix", lane, 3), {**card("t_late", lane, 4), "parents": ["t_b1"]}]
            runs = {"t_new": [run("reject", [{"rule": "r", "input": "i", "observed": "o", "expected": "e"}])],
                    "t_fix": [run("pass", [])],
                    "t_late": [run("reject", [], prior_findings=[{"id": "t_new#1", "status": "open"}])]}
            self.assertEqual(status_of(tasks, runs, "t_new#1"), "open", lane)
            runs["t_late"] = [run("reject", [])]
            self.assertEqual(status_of(tasks, runs, "t_new#1"), "open", lane)
        tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", "code", 2), card("t_fix", "code", 3),
                 {**panel_lane("t_p1", 4, "openai"), "parents": ["t_b1"]},
                 {**panel_lane("t_p2", 5, "anthropic"), "parents": ["t_b1"]}]
        runs = {"t_new": [run("reject", ["bad"])], "t_fix": [run("pass", [])], "t_p1": [run("pass", [])],
                "t_p2": [run("pass", [])]}
        self.assertEqual(status_of(tasks, runs, "t_new#1"), "fixed")
        runs["t_p2"] = [run("pass", [], prior_findings=[{"id": "t_new#1", "status": "open"}])]
        self.assertEqual(status_of(tasks, runs, "t_new#1"), "open")

    def test_only_a_genuinely_later_panel_decides_a_panel_lanes_finding(self):
        tasks = [card("t_b1", "build", 0), panel_lane("t_a", 1, "anthropic"), panel_lane("t_o", 2, "openai"),
                 card("t_b2", "build", 3), panel_lane("t_a2", 4, "anthropic", "vp_new"),
                 panel_lane("t_o2", 5, "openai", "vp_new")]
        runs = {"t_a": [run("reject", ["bad"])], "t_o": [run("pass", [])], "t_a2": [run("pass", [])],
                "t_o2": [run("pass", [])]}
        self.assertEqual(status_of(tasks, runs, "t_a#1"), "fixed")
        runs["t_o2"] = [run("pass", [], prior_findings=[{"id": "t_a#1", "status": "open"}])]
        self.assertEqual(status_of(tasks, runs, "t_a#1"), "open")
        self.assertEqual(status_of(tasks[:4], runs, "t_a#1"), "open")

    def test_head_is_the_verify_cards_target_with_verdict_metadata_only_filling_a_gap(self):
        local = f"- Local branch target: `feat` (base=`main`, head=`{SHA1}`)\n"
        tasks = [card("t_b1", "build", 0), card("t_pr", "code", 1, header=f"- Expected HEAD SHA: `{SHA1}`\n"),
                 card("t_loc", "behavior", 2, header=local), card("t_old", "code", 3),
                 card("t_bad", "code", 4, header=f"- Expected HEAD SHA: `{SHA1}`\n- Expected HEAD SHA: `{SHA2}`\n")]
        runs = {"t_pr": [run("reject", ["x"], head_sha=SHA2)], "t_loc": [run("reject", [{"input": "i"}])],
                "t_old": [run("reject", ["y"])], "t_bad": [run("reject", ["z"], head_sha=SHA2)]}
        heads = {e["id"]: e["head_sha"] for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}
        self.assertEqual(heads, {"t_pr#1": SHA1, "t_loc#1": SHA1, "t_old#1": None, "t_bad#1": SHA2})

    def test_a_verdicts_own_findings_stay_open_until_a_later_verdict(self):
        tasks = [card("t_c1", "code", 0), card("t_s1", "specialist", 1, header=SPECIALIST.format(role="required"))]
        runs = {"t_c1": [run("pass", ["non-blocking nit"])], "t_s1": [run("pass", ["advice"])]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        self.assertEqual([(e["id"], e["status"]) for e in ledger["entries"]], [("t_c1#1", "open"), ("t_s1#1", "open")])

    def test_newest_verdict_run_is_read_and_cards_without_a_verdict_are_skipped(self):
        tasks = [card("t_c1", "code", 0), card("t_c2", "code", 1)]
        runs = {"t_c1": [run("reject", ["old"]), run("reject", ["new"]), run(note="crash, no verdict")],
                "t_c2": [run(findings=["no verdict"])]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        self.assertEqual([(e["id"], e["details"]) for e in ledger["entries"]], [("t_c1#1", {"finding": "new"})])

    def test_specialist_findings_of_either_role_are_fixed_only_by_an_evidenced_status_never_a_pass(self):
        adv, req = reviewer("advisory"), reviewer("required")
        tasks = [card("t_b1", "build", 0), card("t_s1", "specialist", 1, header=req),
                 card("t_a1", "specialist", 2, header=adv), card("t_a0", "specialist", 3, header=adv),
                 card("t_b2", "build", 4), card("t_s2", "specialist", 5, header=req)]
        runs = {"t_s1": [reviewed("reject", ["leak"])], "t_a1": [reviewed("reject", ["style"])],
                "t_s2": [reviewed("pass", [])], "t_a0": [reviewed("inconclusive", ["notes only"])]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        self.assertEqual([(e["id"], e["lane"], e["status"], e["severity"]) for e in ledger["entries"]],
                         [("t_s1#1", "specialist:sec", "open", "blocking"),
                          ("t_a1#1", "specialist:sec", "open", "non-blocking")])  # a pass is no recorded fix
        for mark, want in (("open", "open"), ("fixed", "open")):
            with self.subTest(status=mark):  # without a recorded round binding it no status decides, for either role
                runs["t_s2"] = [reviewed("pass", [], prior_findings=[{**FIXED("t_s1#1"), "status": mark},
                                                                    {**FIXED("t_a1#1"), "status": mark}])]
                self.assertEqual({e["id"]: e["status"] for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")[
                    "entries"]}, {"t_s1#1": want, "t_a1#1": want})
        runs["t_s2"] = [reviewed("pass", [], prior_findings=[{"id": "t_s1#1", "status": "fixed"}])]
        self.assertEqual(status_of(tasks, runs, "t_s1#1"), "open")  # a fix without evidence decides nothing
        runs["t_s2"] = [reviewed("reject", ["still"])]
        groups = fl.ledger_groups(ledger := fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        self.assertEqual([[e["id"] for e in groups[g]] for g in (fl.GROUP_OPEN_CODE, fl.GROUP_OPEN_ADVISORY)],
                         [["t_s1#1", "t_s2#1"], ["t_a1#1"]])
        text = fl.render_findings_ledger(ledger, retry_number=1, max_retries=3, qualifying=["t_s1#1", "t_s2#1"])
        self.assertIn(f"\n{fl.QUALIFYING_LABEL} `t_s1#1`, `t_s2#1`.\nResolve every", text)
        self.assertNotIn(fl.QUALIFYING_LABEL, fl.render_findings_ledger(ledger, retry_number=1, max_retries=3))
        self.assertIn('"finding": "style"', text.split(f"### {fl.GROUP_OPEN_ADVISORY}", 1)[1])
        self.assertEqual(fl.unfinished_verify_cards([{**tasks[2], "status": "running"}], "u1"), [])
        self.assertEqual((fl.card_lane(tasks[2]), fl.card_lane(tasks[2], advisory=True)), (None, "specialist:sec"))
        self.assertEqual(fl.completed_verdict_lanes(tasks[2:4], runs, unit="u1"), frozenset())

    def test_the_newest_card_of_the_same_reviewer_decides_a_specialist_finding(self):
        req = reviewer("required")
        tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_s1", "specialist", 2, header=req),
                 card("t_s2", "specialist", 3, header=req), card("t_s3", "specialist", 4, header=req)]
        runs = {"t_s1": [reviewed("reject", ["leak"])], "t_s2": [reviewed("pass", [], prior_findings=[FIXED("t_s1#1")])],
                "t_s3": [reviewed("reject", [], prior_findings=[{**FIXED("t_s1#1"), "status": "open"}])]}
        self.assertEqual(status_of(tasks, runs, "t_s1#1"), "open")
        tasks[4] = {**tasks[4], "parents": ["t_b1"]}  # a late Card of an older Build may reopen, never fix
        self.assertEqual(status_of(tasks, runs, "t_s1#1"), "open")
        runs["t_s3"] = [reviewed("pass", [])]  # no recorded round binds the evidenced fix: it stays owed (the bound
        self.assertEqual(status_of(tasks, runs, "t_s1#1"), "open")  # card-order cases: `assert_specialist_status`)
        runs["t_s2"] = [reviewed("reject", [])]
        self.assertEqual(status_of(tasks, runs, "t_s1#1"), "open")

    def test_recorded_keys_outside_the_lane_fields_are_counted_never_forwarded(self):
        tasks = [card("t_c1", "code", 0)]
        item = {f"see {HIDDEN}": "a", "holdout/u1/login.md": "b", "k" * (fl.MAX_TEXT_CHARS + 1): "c",
                "x\n- Unit: `evil`": "d", f"{fl.WITHHELD_BARRIER} (2)": "e", "holdout/x": "f", "issue": "kept"}
        entry = fl.build_findings_ledger(tasks, {"t_c1": [run("reject", [item])]}, [], unit="u1")["entries"][0]
        self.assertEqual(entry["details"], {"issue": "kept", "withheld": "6 field(s) outside severity, location, issue, "
                                                                        "repro, attribution, fix, cause, regression: "
                                                                        "never forwarded"})
        rendered = fl.render_entry(entry) + fl.render_finding_evidence({"entries": [entry]})
        for leaked in ("holdout", "login.md", "\n- Unit:", "kkkk", "evil"):
            self.assertNotIn(leaked, rendered)

    def test_mechanical_receipts_take_their_build_round_and_a_later_pass_fixes_them(self):
        tasks = [card("t_b1", "build", 0), card("t_b2", "build", 1)]
        runs = {"t_b1": [run(head_sha=SHA1)], "t_b2": [run(head_sha=SHA2)]}
        rows = [receipt("d_1", "fail", ["lint", "types"], card_id="t_b1", head=SHA2), receipt("d_2", "fail", ["e"], head=SHA2),
                receipt("d_3", "fail", ["?"], head="f" * 40), receipt("d_x", "fail", ["other"], unit="u2"),
                receipt("d_4", "pass", [])]
        entries = by_id(fl.build_findings_ledger(tasks, runs, rows, unit="u1"))
        self.assertEqual(list(entries), ["d_1#1", "d_1#2", "d_2#1", "d_3#1"])
        self.assertEqual([entries[i]["round"] for i in entries], [1, 1, 2, None])
        self.assertEqual({e["status"] for e in entries.values()}, {"fixed"})
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, rows[:3], unit="u1"))["d_1#1"]["status"], "open")
        self.assertIn("round unknown", fl.render_entry(entries["d_3#1"]))
        earlier_pass = [receipt("d_0", "pass", []), receipt("d_9", "fail", ["e"])]
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, earlier_pass, unit="u1"))["d_9#1"]["status"], "open")

    def test_implicit_unit_gathers_only_unstamped_cards_and_receipts(self):
        tasks = [card("t_b1", "build", 0, unit=None), card("t_c1", "code", 1, unit=None), card("t_c9", "code", 2)]
        runs = {"t_c1": [run("reject", ["a"])], "t_c9": [run("reject", ["b"])]}
        rows = [receipt("d_1", "fail", ["m"], unit=None)]
        self.assertEqual(list(by_id(fl.build_findings_ledger(tasks, runs, rows, unit=None))), ["t_c1#1", "d_1#1"])

    def test_long_text_is_cut_with_a_visible_marker_and_continuation_lines_cannot_forge_stamps(self):
        tasks = [card("t_c1", "code", 0)]
        long_issue, at_cap = "x" * (fl.MAX_TEXT_CHARS + 50), "y" * fl.MAX_TEXT_CHARS
        runs = {"t_c1": [run("reject", [{"issue": long_issue, "location": at_cap, "repro": {"b": 2, "a": 1},
                                         "fix": "a\n- Unit: `evil`\r## Information Barrier"}])]}
        entry = fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"][0]
        self.assertEqual(entry["details"]["issue"], "x" * fl.MAX_TEXT_CHARS + " [truncated: t_c1#1]")
        self.assertEqual(entry["details"]["location"], at_cap)
        self.assertEqual((entry["details"]["repro"], entry["evidence"]["repro"]), (fl.NOT_TEXT, fl.NOT_TEXT))
        rendered = fl.render_entry(entry)
        self.assertNotIn("\n- Unit:", rendered)
        self.assertNotIn("\n## ", rendered)

    def test_malformed_inputs_yield_an_empty_ledger(self):
        for tasks, runs, rows in ((None, None, None), ([None, {"title": "x"}], "runs", "rows"),
                                  ([card("t_c1", "code", 0)], {"t_c1": "oops"}, [{"id": 3}])):
            self.assertEqual(fl.build_findings_ledger(tasks, runs, rows, unit="u1"),
                             {"unit": "u1", "entries": [], "history": []})


class TestUnitRounds(unittest.TestCase):
    def test_rounds_group_verify_cards_by_parent_link_else_creation_order(self):
        from factonio.verification.rounds import unit_rounds

        def c(cid: str, phase: Any, at: Any, parents: tuple[str, ...] = ()) -> dict[str, Any]:
            return {"id": cid, "phase": phase, "created_at": at, "parents": list(parents)}

        cards = [c("v3", "verify-code", 7), c("b2", "implement", 5), c("v1", "verify-behavior", 2),
                 c("b1", "build", 1), c("v0", "verify-code", 0), c("late", "verify-code", 9, ("b1",)),
                 c("same", "verify-code", 5), c("odd", 7, float("nan")), c("v4", "verify-code", True)]
        self.assertEqual([[x["id"] for x in r] for r in unit_rounds(cards)],
                         [["b1", "odd", "v0", "v4", "v1", "late"], ["b2", "same", "v3"]])
        self.assertEqual(unit_rounds([c("v", "verify-code", 2), c("u", None, 1)]),
                         [[c("u", None, 1), c("v", "verify-code", 2)]])
        self.assertEqual(unit_rounds([]), [])


class TestImplicitUnitRetrySummary(unittest.TestCase):
    def test_switch_groups_unstamped_builds_and_leaves_stamped_units_identical(self):
        tasks = [card("t_a", "build", 0), card("t_n1", "build", 1, unit=None), card("t_n2", "build", 2, unit=None)]
        runs = {"t_a": [{}, {}]}
        legacy = summarize_unit_retries(tasks, runs, max_retries=3)
        implicit = summarize_unit_retries(tasks, runs, max_retries=3, implicit_unit=True)
        self.assertEqual(list(legacy["by_unit"]), ["u1"])
        self.assertEqual(implicit["by_unit"]["u1"], legacy["by_unit"]["u1"])
        self.assertEqual(implicit["by_unit"][None]["executions"], 2)
        self.assertEqual(implicit["by_unit"][None]["unit"], None)
        self.assertEqual(summarize_unit_retries(tasks, runs, max_retries=3, implicit_unit=1)["by_unit"].keys(),
                         legacy["by_unit"].keys())


class TestNewestRoundEvidence(unittest.TestCase):
    """What the Retry limit may assess: the Unit's Build Cards and whether its newest round has any evidence."""

    def test_unit_builds_are_the_units_build_cards_in_card_order_archived_too(self):
        tasks = [card("t_b2", "build", 3, status="archived"), card("t_b1", "build", 0), card("t_c", "code", 1),
                 card("t_x", "build", 2, unit="other"), card("t_n", "build", 4, unit=None)]
        self.assertEqual([c["id"] for c in fl.unit_builds(tasks, "u1")], ["t_b1", "t_b2"])
        self.assertEqual([c["id"] for c in fl.unit_builds(tasks, None)], ["t_n"])
        self.assertEqual(fl.unit_builds(None, "u1"), [])

    def test_only_a_completed_verdict_or_receipt_of_the_newest_round_counts(self):
        tasks, runs = round_one()
        self.assertTrue(fl.newest_round_has_evidence(tasks, runs, [], unit="u1"))
        self.assertFalse(fl.newest_round_has_evidence(tasks, runs, [], unit="other"))
        running = [{**t, "status": "running"} if t["id"] != "t_b1" else t for t in tasks]
        self.assertFalse(fl.newest_round_has_evidence(running, runs, [], unit="u1"))
        newer = [*tasks, card("t_b2", "build", 3)]
        self.assertFalse(fl.newest_round_has_evidence(newer, runs, [], unit="u1"))
        self.assertTrue(fl.newest_round_has_evidence(newer, runs, [receipt("d_1", "fail", ["x"], card_id="t_b2", head=SHA2)],
                                                     unit="u1"))
        for other in (receipt("d_2", "fail", ["x"], card_id="t_b1"), receipt("d_3", "fail", ["x"], card_id="t_b2",
                                                                              unit="other")):
            with self.subTest(receipt=other["id"]):
                self.assertFalse(fl.newest_round_has_evidence(newer, runs, [other], unit="u1"))
        self.assertFalse(fl.newest_round_has_evidence(tasks[1:], runs, [], unit="u1"))  # no Build: nothing to assess
        self.assertFalse(fl.newest_round_has_evidence(tasks, None, None, unit="u1"))


def tied(cid: str, kind: str, seq: Optional[int], *, header: str = "", parents: tuple[str, ...] = ()) -> dict[str, Any]:
    """A card created at the same second as every other `tied` card; ``seq`` is its Kanban rowid."""
    return {**card(cid, kind, 0, header=header), **({"seq": seq} if seq is not None else {}), "parents": list(parents)}


def tied_older_build_pass(lane: str, *, seqs: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Builds ``t_z_old`` then ``t_a_new`` (ids sort the other way), a finding on the newer Build, then a late pass
    linked to the older Build that marks it fixed; all created in the same second."""
    header = SPECIALIST.format(role="required") if lane == "specialist" else ""
    s = (lambda n: n) if seqs else (lambda n: None)
    tasks = [tied("t_z_old", "build", s(1)), tied("t_a_new", "build", s(2)),
             tied("t_m_find", lane, s(3), header=header, parents=("t_a_new",)),
             tied("t_b_late", lane, s(4), header=header, parents=("t_z_old",))]
    runs = {"t_m_find": [run("reject", [{"rule": "r", "kind": "code", "severity": "blocking", "input": "i", "observed": "o",
                                         "expected": "e"}])],
            "t_b_late": [run("pass", [], prior_findings=[{"id": "t_m_find#1", "status": "fixed"}])]}
    return tasks, runs


class TestTiedCreationTimes(unittest.TestCase):
    def test_equal_timestamps_order_cards_by_board_insertion_not_card_id(self):
        for lane in ("code", "behavior", "specialist"):
            tasks, runs = tied_older_build_pass(lane)
            for order in (tasks, tasks[::-1]):
                ledger = fl.build_findings_ledger(order, runs, [], unit="u1")
                self.assertEqual([(e["id"], e["round"], e["status"]) for e in ledger["entries"]],
                                 [("t_m_find#1", 2, "open")], lane)

    def test_without_rowids_equal_timestamps_keep_the_board_reads_input_order(self):
        for lane in ("code", "behavior", "specialist"):
            self.assertEqual(status_of(*tied_older_build_pass(lane, seqs=False), "t_m_find#1"), "open", lane)

    def test_equal_timestamp_verify_cards_decide_in_insertion_order(self):
        tasks = [tied("t_z_b1", "build", 1), tied("t_y_old", "code", 2), tied("t_a_new", "code", 3)]
        runs = {"t_y_old": [run("reject", ["bad"])],
                "t_a_new": [run("pass", [], prior_findings=[{"id": "t_y_old#1", "status": "fixed"}])]}
        later_reject = {"t_a_new": [run("reject", ["bad"])],
                        "t_y_old": [run("pass", [], prior_findings=[{"id": "t_a_new#1", "status": "fixed"}])]}
        for order in (tasks, tasks[::-1]):
            self.assertEqual(status_of(order, runs, "t_y_old#1"), "fixed")
            self.assertEqual(status_of(order, later_reject, "t_a_new#1"), "open")

    def test_unit_rounds_break_timestamp_ties_by_rowid(self):
        from factonio.verification.rounds import unit_rounds

        cards = [{"id": "a_new", "phase": "build", "created_at": 5, "seq": 2},
                 {"id": "z_old", "phase": "build", "created_at": 5, "seq": 1},
                 {"id": "b_ver", "phase": "verify-code", "created_at": 5, "seq": 3}]
        self.assertEqual([[c["id"] for c in r] for r in unit_rounds(cards)], [["z_old"], ["a_new", "b_ver"]])


class TestBehaviorBasenameBarrier(unittest.TestCase):
    FIELDS = ("rule", "input", "observed", "expected")

    def _entry(self, item: dict[str, Any], **kw: Any) -> dict[str, Any]:
        tasks = [card("t_b1", "build", 0), card("t_beh", "behavior", 1)]
        return by_id(fl.build_findings_ledger(tasks, {"t_beh": [run("reject", [item])]}, [], unit="u1", **kw))["t_beh#1"]

    def _shown(self, entry: dict[str, Any]) -> dict[str, str]:
        return {"rule": entry["rule"], **entry["details"]}

    def test_a_restricted_scenario_basename_is_withheld_standalone_or_in_prose(self):
        item = {"rule": "checkout-flow.md", "input": "ran Checkout-Flow.md step 2", "observed": "checkout-flow.md fails",
                "expected": "as in checkout-flow.md: 200", "kind": "code"}
        entry = self._entry(item, restricted_names=["checkout-flow.md", "other.md"])
        self.assertEqual(self._shown(entry), dict.fromkeys(self.FIELDS, fl.WITHHELD_BARRIER))
        rendered = fl.render_entry(entry)
        self.assertNotIn("checkout-flow", rendered.lower())
        clean = self._entry({**item, "rule": "login works", "input": "POST /login"}, restricted_names=["checkout-flow.md"])
        self.assertEqual((clean["rule"], clean["details"]["input"]), ("login works", "POST /login"))

    def test_a_basename_of_a_hidden_path_named_in_the_finding_is_withheld_everywhere(self):
        item = {"scenario": "holdout/u1/cart.md", "rule": "cart.md", "input": "run cart.md", "observed": "cart.md broke",
                "expected": "cart.md passes"}
        self.assertEqual(self._shown(self._entry(item)), dict.fromkeys(self.FIELDS, fl.WITHHELD_BARRIER))
        deep: Any = ["holdout/u1/deep.md"]
        for _ in range(50):
            deep = {"k": [deep]}
        item = {"meta": deep, "rule": "r", "input": "i", "observed": "deep.md broke", "expected": "e"}
        self.assertEqual(self._entry(item)["details"]["observed"], fl.WITHHELD_BARRIER)
        item = {"script": f"bash {HIDDEN}", "rule": "r", "input": "i", "observed": "see LOGIN.md", "expected": "e"}
        self.assertEqual(self._shown(self._entry(item)),
                         {"rule": "r", "input": "i", "observed": fl.WITHHELD_BARRIER, "expected": "e"})

    def test_an_unknown_restricted_listing_withholds_every_behavior_field(self):
        item = {"rule": "r", "input": "i", "observed": "o", "expected": "e"}
        self.assertEqual(self._shown(self._entry(item, restricted_names=None)),
                         dict.fromkeys(self.FIELDS, fl.WITHHELD_BARRIER))
        self.assertEqual(self._shown(self._entry(item)), dict(zip(self.FIELDS, "rioe", strict=True)))
        self.assertEqual(self._shown(self._entry(item, restricted_names=["", "  ", "holdout"])),
                         dict(zip(self.FIELDS, "rioe", strict=True)))


# --- Shell: `spawn_build_card` on a real Kanban board -------------------------------------------------------------


def _register(home: Path, **kw: Any) -> None:
    """Register the repository on an installed board whose Workstream ``WS`` has its start entry (Factonio creates
    no Card for a Workstream whose Cards have no Decision Trail history)."""
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail
    from factonio.repos import add_repo

    local = home / "dev" / "svc"
    (local / ".git").mkdir(parents=True, exist_ok=True)
    add_repo(REPO, local_path=str(local), clone=False, inspect_remote=False, **kw)
    with connect_closing(db_path=_board()):
        pass
    trail.log_decision("start_workstream", workstream=WS, repo_slug=REPO, phase="define", result="spawned")
    write_spec(WS)


def _board() -> Path:
    return Path(os.environ["HERMES_KANBAN_DB"])


def _seed(tasks: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=_board()) as conn:
        for t in tasks:
            conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at) "
                         "VALUES (?, ?, ?, 'factonio', ?, ?, ?, ?)",
                         (t["id"], t["title"], t["body"], t["status"], WS, t["skills"], t["created_at"]))
            for r in runs.get(t["id"], []):
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, error, "
                             "metadata) VALUES (?, 'factonio', ?, ?, ?, ?, ?, ?)",
                             (t["id"], r["outcome"], t["created_at"], r.get("ended_at", t["created_at"] + 1), r["outcome"],
                              r.get("error"), r["metadata"]))
            for parent in t.get("parents", ()):
                conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (parent, t["id"]))


def _bodies() -> dict[str, str]:
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT id, body FROM tasks")}


def _spawn_rows() -> list[dict[str, Any]]:
    from factonio import trail

    return [r for r in trail.query_decisions(workstream=WS, limit=500) if r["decision"] == "spawn_build"]


class TestRetryBuildCards(unittest.TestCase):
    def test_first_build_has_no_ledger_and_each_retry_gets_the_full_generated_ledger(self):
        from factonio import trail
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            first = spawn_build_card(REPO, f"{WS}-new", "Unit", "Do it", unit="u1")
            self.assertNotIn(fl.LEDGER_HEADING, _bodies()[first["task_id"]])
            _seed(*round_two())
            trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id="t_b2",
                               evidence={"status": "fail", "public_errors": ["ruff failed"], "unit": "u1",
                                         "head_sha": SHA2}, result="fail", why="mv")
            res = spawn_build_card(REPO, WS, "Unit", "Fix the rest", unit="u1")
            body = _bodies()[res["task_id"]]
            ledger = body[body.index(fl.LEDGER_HEADING):]
            self.assertIn("this is Retry 2 of max_retries 3", ledger)
            self.assertIn("open code 3, open non-code 0, fixed 2", ledger)
            open_code = ledger.split(f"### {fl.GROUP_OPEN_CODE}", 1)[1].split("\n### ", 1)[0]
            for fid in ("`t_code#2`", "`t_code2#1`", "#1` (lane `mechanical`, round 2"):
                self.assertIn(fid, open_code)
            self.assertIn(fl.NO_UNREQUESTED_SURFACE, body)
            self.assertNotIn("holdout", ledger)
            self.assertNotIn(HIDDEN, body)
            self.assertNotIn("login.md", body)

    def test_retry_is_refused_while_a_verify_card_of_the_unit_is_unfinished(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            tasks, runs = round_two()
            tasks[-1] = {**tasks[-1], "status": "running"}
            _seed(tasks, runs)
            before = set(_bodies())
            with self.assertRaisesRegex(ValueError, r"still unfinished: t_beh2\."):
                spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
            self.assertEqual(set(_bodies()), before)
            self.assertEqual(_spawn_rows(), [])

    def test_a_late_verify_card_keeps_the_round_of_the_build_it_is_linked_to(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            seed_numbered([card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", "code", 2),
                           {**card("t_late", "code", 3), "parents": ["t_b1"]}],
                          {"t_new": [run("reject", [{"kind": "code", "severity": "blocking", "issue": "broken"}])],
                           "t_late": [run("reject", [{"kind": "code", "severity": "blocking", "issue": "stale"}])]})
            task_id = spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")["task_id"]
            body = _bodies()[task_id]
            self.assertIn("`t_late#1` (lane `code`, round 1", body)
            self.assertIn("`t_new#1` (lane `code`, round 2", body)

    def test_tied_timestamp_retry_keeps_a_newer_builds_finding_open(self):
        from factonio.orchestrator import spawn_build_card

        for lane in ("code", "behavior", "specialist"):
            with self.subTest(lane=lane), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                tasks, runs = tied_older_build_pass(lane)
                if lane == "specialist":  # a specialist's finding is a reject's text (the `land_gate` result shape)
                    runs["t_m_find"] = [run("reject", ["leak"])]
                seed_numbered(tasks, runs)  # inserted oldest first: rowid is the true creation order
                if lane == "behavior":  # Behavior Check never drives a Retry: an independent reason carries it
                    with self.assertRaisesRegex(ValueError, r"t_m_find#1 are not bound"):
                        spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
                    mechanical_failure("t_a_new")
                task_id = spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")["task_id"]
                body = _bodies()[task_id]
                ledger = body[body.index(fl.LEDGER_HEADING):]
                self.assertIn(f"Counts: open code {2 if lane == 'behavior' else 1}, open non-code 0, fixed 0;", ledger)
                open_code = ledger.split(f"### {fl.GROUP_OPEN_CODE}", 1)[1].split("\n### ", 1)[0]
                self.assertIn("`t_m_find#1` (lane `", open_code)
                self.assertIn(", round 2,", open_code)

    def test_retry_ledger_withholds_a_restricted_scenario_basename(self):
        from factonio.config.config import holdout_dir_path
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            (holdout_dir_path(WS) / "u1").mkdir()
            (holdout_dir_path(WS) / "u1" / "checkout-flow.md").write_text("hidden\n", encoding="utf-8")
            finding = {"rule": "checkout-flow.md", "kind": "code", "input": "step 2 of checkout-flow.md",
                       "observed": "checkout-flow.md", "expected": "checkout-flow.md passes"}
            seed_numbered([card("t_b1", "build", 0), card("t_beh", "behavior", 1)], {"t_beh": [run("reject", [finding])]})
            mechanical_failure("t_b1")  # Behavior Check never drives a Retry: an independent reason carries it
            task_id = spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")["task_id"]
            body = _bodies()[task_id]
            self.assertNotIn("checkout-flow", body)
            self.assertIn(f"rule: {fl.WITHHELD_BARRIER}", body)
            for key in ("input", "observed", "expected"):
                self.assertIn(f"  - {key}: {fl.WITHHELD_BARRIER}", body)

    def test_restricted_names_come_from_a_read_only_listing_and_fail_closed(self):
        from factonio.orchestrator.guards import _run_dir, restricted_scenario_names

        with isolated_hermes_home() as home:
            self.assertEqual(restricted_scenario_names(WS), [])
            self.assertFalse(_run_dir(WS).exists())
            hidden = _run_dir(WS) / "holdout"
            (hidden / "u1" / "deep").mkdir(parents=True)
            for rel in ("top.md", "u1/a.md", "u1/deep/b.feature"):
                (hidden / rel).write_text("x\n", encoding="utf-8")
            self.assertEqual(restricted_scenario_names(WS), ["a.md", "b.feature", "top.md"])
            (hidden / "u1" / "link.md").symlink_to(home / "elsewhere.md")
            self.assertIsNone(restricted_scenario_names(WS))
            hidden.rename(home / "real")
            hidden.symlink_to(home / "real", target_is_directory=True)
            self.assertIsNone(restricted_scenario_names(WS))

    def test_retry_is_refused_when_the_parent_link_read_fails(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 1), card("t_new", "code", 2),
                   {**card("t_late", "code", 3), "parents": ["t_b1"]}],
                  {"t_new": [run("reject", ["broken"])], "t_late": [run("reject", ["stale"])]})
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("ALTER TABLE task_links RENAME COLUMN child_id TO kid")
            before = set(_bodies())
            with self.assertRaisesRegex(ValueError, r"kanban\.db is unreadable .*no such column"):
                spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
            self.assertEqual(set(_bodies()), before)
            self.assertEqual(_spawn_rows(), [])

    def test_strict_parent_reads_skip_only_a_missing_link_table(self):
        from factonio.metrics import load_card_parents

        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            self.assertEqual(load_card_parents(conn, ["t_c"]), {})
            with self.assertRaisesRegex(sqlite3.OperationalError, "no such table: task_deps"):
                load_card_parents(conn, ["t_c"], strict=True)
            conn.execute("CREATE TABLE task_deps (parent_id TEXT, child_id TEXT)")
            self.assertEqual(load_card_parents(conn, ["t_c"], strict=True), {})
            conn.execute("INSERT INTO task_deps VALUES ('t_b', 't_c')")
            self.assertEqual(load_card_parents(conn, ["t_c"], strict=True), {"t_c": ["t_b"]})
            conn.execute("CREATE TABLE task_links (parent_id TEXT, kid TEXT)")
            self.assertEqual(load_card_parents(conn, ["t_c"]), {"t_c": ["t_b"]})
            with self.assertRaisesRegex(sqlite3.OperationalError, "no such column: child_id"):
                load_card_parents(conn, ["t_c"], strict=True)

    def test_unstamped_builds_share_the_implicit_units_retry_budget(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _seed([card("t_n1", "build", 0, unit=None), card("t_n2", "build", 1, unit=None)], {})
            before = set(_bodies())
            with self.assertRaisesRegex(ValueError, r"implicit Unit .*Retry budget exhausted"):
                spawn_build_card(REPO, WS, "Again", "Do it")
            self.assertEqual(set(_bodies()), before)
            self.assertEqual(_spawn_rows(), [])

    def test_implicit_unit_retry_within_budget_carries_its_ledger(self):
        from factonio.orchestrator import spawn_build_card

        with isolated_hermes_home() as home:
            _register(home, max_retries=2)
            _seed([card("t_n1", "build", 0, unit=None), card("t_c", "code", 1, unit=None)],
                  {"t_c": [run("reject", ["broken"])]})
            with self.assertRaisesRegex(ValueError, r"t_c#1 are not bound to the Unit's reviewed Change"):
                spawn_build_card(REPO, WS, "Again", "Do it")  # an omitted Unit names no Change
            mechanical_failure("t_n1", unit=None)  # an independent reason: the ledger still carries t_c#1
            task_id = spawn_build_card(REPO, WS, "Again", "Do it")["task_id"]
            body = _bodies()[task_id]
            self.assertIn("this is Retry 1 of max_retries 2", body)
            self.assertIn("`t_c#1`", body)


# Runs that spend no Retry: a dispatcher quota wall, an operator's manual reclaim, a terminal provider refusal.
UNBUDGETED_RUNS = {
    "rate_limited": {"outcome": "rate_limited", "metadata": "{}"},
    "manual_reclaim": {"outcome": "reclaimed", "error": "manual_reclaim: operator", "metadata": "{}"},
    "provider_refused": {"outcome": "crashed", "metadata": "{}",
                         "error": "pid 42 exited on a terminal provider error (exit 78): refused"},
}


class TestRetryGuaranteesWithoutBudgetedRuns(unittest.TestCase):
    """The guarantees hold whenever the Unit has an earlier Build Card (archived or not), whatever Retry budget it spent."""

    def _earlier_build(self, outcome: str, verify_status: str,
                       build_status: str = "ready") -> tuple[list[dict[str, Any]], dict[str, Any]]:
        tasks = [card("t_b1", "build", 0, status=build_status), card("t_c", "code", 1, status=verify_status)]
        runs = {"t_b1": [UNBUDGETED_RUNS[outcome]],
                **({"t_c": [run("reject", ["broken"])]} if verify_status == "done" else {})}
        return tasks, runs

    def test_the_unit_already_has_a_build_whatever_its_runs_spent(self):
        for outcome in UNBUDGETED_RUNS:
            with self.subTest(outcome=outcome):
                tasks, runs = self._earlier_build(outcome, "done")
                entry = summarize_unit_retries(tasks, runs, implicit_unit=True)["by_unit"]["u1"]
                self.assertEqual(entry["executions"], 0)  # Retry budget accounting is unchanged
                self.assertTrue(fl.has_build_card(tasks, "u1"))
        self.assertTrue(fl.has_build_card([card("t_b1", "build", 0, status="archived")], "u1"))
        self.assertFalse(fl.has_build_card([card("t_b1", "build", 0, unit="u2")], "u1"))
        self.assertFalse(fl.has_build_card([card("t_c", "code", 0)], "u1"))
        self.assertTrue(fl.has_build_card([card("t_b1", "build", 0, status="cancelled")], "u1"))

    def test_another_build_is_refused_while_the_units_verify_is_running(self):
        from factonio.orchestrator import spawn_build_card

        for outcome in UNBUDGETED_RUNS:
            with self.subTest(outcome=outcome), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                _seed(*self._earlier_build(outcome, "running"))
                before = set(_bodies())
                with self.assertRaisesRegex(ValueError, r"still unfinished: t_c\."):
                    spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
                self.assertEqual(set(_bodies()), before)
                self.assertEqual(_spawn_rows(), [])

    def test_with_verify_done_the_new_build_carries_the_findings_ledger(self):
        from factonio.orchestrator import spawn_build_card

        for outcome in UNBUDGETED_RUNS:
            with self.subTest(outcome=outcome), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                _seed(*self._earlier_build(outcome, "done"))
                with self.assertRaisesRegex(ValueError, r"t_c#1 are not bound"):  # no completed Build report
                    spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
                mechanical_failure("t_b1")  # an independent reason
                task_id = spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")["task_id"]
                body = _bodies()[task_id]
                ledger = body[body.index(fl.LEDGER_HEADING):]
                self.assertIn("open code 2, open non-code 0, fixed 0; this is Retry 0 of max_retries 3", ledger)
                self.assertIn("`t_c#1` (lane `code`, round 1", ledger)

    def test_with_every_earlier_build_archived_a_running_verify_still_refuses_another_build(self):
        from factonio.orchestrator import spawn_build_card

        for outcome in UNBUDGETED_RUNS:
            with self.subTest(outcome=outcome), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                _seed(*self._earlier_build(outcome, "running", build_status="archived"))
                before = set(_bodies())
                with self.assertRaisesRegex(ValueError, r"still unfinished: t_c\.$"):
                    spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
                self.assertEqual(set(_bodies()), before)
                self.assertEqual(_spawn_rows(), [])

    def test_with_every_earlier_build_archived_and_verify_done_the_new_build_carries_the_ledger(self):
        from factonio.orchestrator import spawn_build_card

        for outcome in UNBUDGETED_RUNS:
            with self.subTest(outcome=outcome), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                _seed(*self._earlier_build(outcome, "done", build_status="archived"))
                with self.assertRaisesRegex(ValueError, r"t_c#1 are not bound"):  # no completed Build report
                    spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")
                mechanical_failure("t_b1")  # an independent reason
                task_id = spawn_build_card(REPO, WS, "Unit", "Fix", unit="u1")["task_id"]
                body = _bodies()[task_id]
                self.assertIn(fl.LEDGER_HEADING, body)
                ledger = body[body.index(fl.LEDGER_HEADING):]
                self.assertIn("open code 2, open non-code 0, fixed 0; this is Retry 0 of max_retries 3", ledger)
                self.assertIn("`t_c#1` (lane `code`, round 1", ledger)
                self.assertIn(fl.NO_UNREQUESTED_SURFACE, body)



class TestExplicitVerdictRuns(unittest.TestCase):
    """A Card's Verdict is its newest run carrying explicit verdict metadata; an outcome-only run never replaces it."""

    def test_a_newer_outcome_only_run_never_erases_an_earlier_explicit_reject(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1)]
        for outcome in ("inconclusive", "changes_requested", "crashed", "completed"):
            for later_meta in ("{}", "", json.dumps({"verdict": ""}), json.dumps({"findings": ["shadow"]})):
                with self.subTest(outcome=outcome, later_meta=later_meta):
                    runs = {"t_c1": [run("reject", [{"rule": "r1", "issue": "bad"}, "second"]),
                                     {"metadata": later_meta, "outcome": outcome}]}
                    entries = fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]
                    self.assertEqual([(e["id"], e["status"], e["details"]) for e in entries],
                                     [("t_c1#1", "open", {"issue": "bad"}), ("t_c1#2", "open", {"finding": "second"})])

    def test_a_newer_explicit_verdict_still_replaces_an_older_one(self):
        tasks = [card("t_c1", "code", 0)]
        runs = {"t_c1": [run("reject", ["old"]), {"metadata": "{}", "outcome": "inconclusive"},
                         run("reject", ["new"]), {"metadata": "{}", "outcome": "changes_requested"}]}
        entries = fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]
        self.assertEqual([(e["id"], e["details"]) for e in entries], [("t_c1#1", {"finding": "new"})])

    def test_an_outcome_only_run_never_turns_an_explicit_pass_into_an_open_decider(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2), card("t_c2", "code", 3)]
        runs = {"t_c1": [run("reject", ["bad"])],
                "t_c2": [run("pass", []), {"metadata": "{}", "outcome": "changes_requested"}]}
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "fixed")

    def test_without_any_explicit_metadata_the_newest_outcome_still_decides(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2), card("t_c2", "code", 3)]
        runs = {"t_c1": [run("reject", ["bad"])], "t_c2": [run("pass", [])]}
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "fixed")
        runs["t_c2"] = [{"metadata": "{}", "outcome": "completed"}, {"metadata": "{}", "outcome": "changes_requested"}]
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "open")
        runs["t_c2"] = [{"metadata": "{}", "outcome": "changes_requested"}, {"metadata": "{}", "outcome": "completed"}]
        self.assertEqual(status_of(tasks, runs, "t_c1#1"), "open")
        runs["t_c2"] = [{"metadata": json.dumps({"findings": ["outcome-only"]}), "outcome": "changes_requested"}]
        self.assertEqual(by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_c2#1"]["details"],
                         {"finding": "outcome-only"})


class TestMechanicalReceiptsInTrailOrder(unittest.TestCase):
    """`mechanical_receipts` orders legacy and current receipts by Decision Trail append order (rowid), never `ts`."""

    def _append(self, rows: list[tuple[str, str, list[str]]], stamps: list[str]) -> list[str]:
        from factonio import trail

        with mock.patch("factonio.trail.decisions.now_iso", side_effect=stamps):  # the trail's own clock
            return [trail.log_decision(name, workstream=WS, repo_slug=REPO, phase="verify", card_id="t_b1", why="mv",
                                       evidence={"status": status, "public_errors": errors, "unit": "u1",
                                                 "head_sha": SHA1}, result=status)["id"]
                    for name, status, errors in rows]

    def _ledger(self) -> tuple[list[str], dict[str, dict[str, Any]]]:
        from factonio.orchestrator.guards import mechanical_receipts

        receipts = mechanical_receipts(WS)
        tasks = [card("t_b1", "build", 0)]
        ledger = fl.build_findings_ledger(tasks, {"t_b1": [run(head_sha=SHA1)]}, receipts, unit="u1")
        return [r["id"] for r in receipts], by_id(ledger)

    def test_a_tied_legacy_pass_appended_first_never_fixes_a_newer_current_failure(self):
        tie = "2026-01-01T00:00:00+00:00"
        with isolated_hermes_home():
            ids = self._append([("deterministic_verify", "pass", []), ("mechanical_verify", "fail", ["ruff"])],
                               [tie, tie])
            order, entries = self._ledger()
            self.assertEqual(order, ids)
            self.assertEqual(entries[f"{ids[1]}#1"]["status"], "open")

    def test_append_order_wins_over_a_skewed_timestamp(self):
        with isolated_hermes_home():
            ids = self._append([("mechanical_verify", "fail", ["ruff"]), ("deterministic_verify", "pass", []),
                                ("mechanical_verify", "fail", ["types"])],
                               ["2026-01-01T00:00:03+00:00", "2026-01-01T00:00:01+00:00",
                                "2026-01-01T00:00:02+00:00"])
            order, entries = self._ledger()
            self.assertEqual(order, ids)
            self.assertEqual((entries[f"{ids[0]}#1"]["status"], entries[f"{ids[2]}#1"]["status"]), ("fixed", "open"))

    def test_other_workstreams_and_decisions_are_left_out_and_an_unreadable_trail_fails_closed(self):
        from factonio import trail
        from factonio.orchestrator.guards import mechanical_receipts

        with isolated_hermes_home(fresh=True):
            self.assertEqual(mechanical_receipts(WS), [])
            for bad in ((), ("",), (" ",), ("mechanical_verify", 7)):
                with self.assertRaisesRegex(ValueError, "decisions must be non-empty strings"):
                    trail.query_decisions_in_append_order(bad, workstream=WS)  # type: ignore[arg-type]  # bad input
            self.assertFalse(trail.trail_db_path().exists())
            init_trail_store()
            trail.log_decision("mechanical_verify", workstream="other-ws", why="x", evidence={"status": "fail"})
            trail.log_decision("spawn_build", workstream=WS, why="x")
            ids = self._append([("mechanical_verify", "fail", ["ruff"])], ["2026-01-01T00:00:00+00:00"])
            self.assertEqual([r["id"] for r in mechanical_receipts(WS)], ids)
            trail.trail_db_path().write_bytes(b"not a database" * 100)
            with self.assertRaisesRegex(ValueError, "trail.db is unreadable"):
                mechanical_receipts(WS)


# --- Verify reports: the Verdict schema, the Verify handoff rules and the Prior findings stamp -----------------

COVERAGE = {"checked": ["the diff"], "unchecked": []}
CODE = {"rule": "r", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "bad",
        "repro": "pytest -k bad -> fails", "attribution": "introduced by the PR", "fix": "check the bound"}
SYMPTOMS = {"input": "POST /x", "observed": "500", "expected": "200"}
BLOCKER, ADVISORY = ("code", "blocking"), ("code", "non-blocking")
PRIOR_A = {"t_a#1": BLOCKER, "t_a#2": BLOCKER}
PRIOR_1 = {"t_a#1": BLOCKER}


def meta(verdict: str, findings: Optional[list[Any]] = None, prior: Optional[list[Any]] = None, **extra: Any
         ) -> dict[str, Any]:
    out: dict[str, Any] = {"verdict": verdict, "findings": findings or [], "coverage": COVERAGE, **extra}
    return out if prior is None else {**out, "prior_findings": prior}


def status(fid: str, value: str) -> dict[str, str]:
    return {"id": fid, "status": value, "evidence": "ran the repro"}


def fails(lane: str, prior: Optional[dict[str, tuple[str, str]]], metadata: Any) -> list[str]:
    return fl.verify_handoff_failures(lane, prior, metadata)


class TestHandoffUseCases(unittest.TestCase):
    def test_reject_missing_a_listed_prior_id_is_blocked_naming_it(self):
        out = fails("code", PRIOR_A, meta("reject", [CODE], [status("t_a#1", "fixed")]))
        self.assertEqual(len(out), 1, out)
        self.assertIn("`t_a#2`", out[0])
        self.assertNotIn("`t_a#1`", out[0])

    def test_pass_with_a_prior_finding_reported_open_is_blocked(self):
        out = fails("code", PRIOR_A, meta("pass", [], [status("t_a#1", "fixed"), status("t_a#2", "open")]))
        self.assertEqual(out, ["pass allows no prior finding reported open (`t_a#2`)"])

    def test_behavior_inconclusive_with_one_scenario_finding_is_accepted(self):
        finding = {"rule": "r", "kind": "scenario", "severity": "non-blocking", **SYMPTOMS}
        self.assertEqual(fails("behavior", None, meta("inconclusive", [finding])), [])

    def test_behavior_reject_whose_only_finding_lacks_observed_is_blocked(self):
        finding = {"rule": "r", "kind": "code", "severity": "blocking", "input": "POST /x", "expected": "200"}
        self.assertEqual(fails("behavior", None, meta("reject", [finding])),
                         ["findings[1].observed must be a non-blank string"])

    def test_first_round_code_pass_with_empty_findings_and_coverage_is_accepted(self):
        self.assertEqual(fails("code", None, meta("pass", [], coverage={"checked": [], "unchecked": []})), [])


class TestHandoffVerdictSchema(unittest.TestCase):
    def test_code_findings_are_code_kind_objects_with_rule_and_severity(self):
        bad = [{**CODE, "kind": "scenario"}, {**CODE, "rule": "  "}, {**CODE, "severity": "major"}, "a string"]
        out = fails("code", None, meta("reject", [CODE, *bad]))
        self.assertEqual(out, ["findings[2].kind must be code", "findings[3].rule must be a non-blank string",
                               "findings[4].severity must be blocking or non-blocking",
                               "findings[5] must be an object with rule, severity and kind"])

    def test_code_findings_need_every_evidence_field_as_non_blank_text(self):
        self.assertEqual(fl.CODE_EVIDENCE, ("location", "issue", "repro", "attribution", "fix"))
        for field in fl.CODE_EVIDENCE:
            absent = {k: v for k, v in CODE.items() if k != field}
            for item in (absent, *({**CODE, field: bad} for bad in ("", "  \n", None, 7, ["a.py:1"], {"x": "y"}))):
                with self.subTest(field=field, value=item.get(field, "<absent>")):
                    self.assertEqual(fails("code", None, meta("reject", [item])),
                                     [f"findings[1].{field} must be a non-blank string"])
        bare = {"rule": "promised behavior", "severity": "blocking", "kind": "code"}
        self.assertEqual(fails("code", None, meta("reject", [bare])),
                         [f"findings[1].{k} must be a non-blank string" for k in fl.CODE_EVIDENCE])
        self.assertIn("non-blank `location`, `issue`, `repro`, `attribution` and `fix`", fl.verdict_report_section("code"))

    def test_behavior_kinds_and_symptoms(self):
        ok = [{"rule": "r", "kind": k, "severity": "non-blocking", **SYMPTOMS} for k in fl.FINDING_KINDS]
        self.assertEqual(fails("behavior", None, meta("inconclusive", ok)), [])
        self.assertEqual([fails(lane, None, meta("pass", deferred_criteria=None)) for lane in ("code", "behavior")],
                         [[], [fl.DEFERRED_CRITERIA_CONTRACT]])  # only a Behavior Check report defers criteria
        out = fails("behavior", None, meta("inconclusive", [{"rule": "r", "kind": "flaky", "severity": "blocking",
                                                             "input": 3, "observed": " ", "expected": "e"}]))
        self.assertEqual(out[:3], ["findings[1].kind must be code | scenario | verification",
                                   "findings[1].input must be a non-blank string",
                                   "findings[1].observed must be a non-blank string"])

    def test_coverage_must_hold_two_lists_of_strings(self):
        for coverage in (None, [], {"checked": []}, {"checked": ["a"], "unchecked": [1]}, {"checked": "a",
                                                                                           "unchecked": []}):
            with self.subTest(coverage=coverage):
                self.assertTrue(fails("code", None, meta("pass", coverage=coverage)))

    def test_verdict_rules_per_lane(self):
        scenario = {"rule": "r", "kind": "scenario", "severity": "blocking", **SYMPTOMS}
        cases = [
            ("code", meta("inconclusive"), ["verdict must be pass | reject"]),
            ("code", meta("reject", [{**CODE, "severity": "non-blocking"}]),
             ["reject needs at least one blocking code finding (new, or a blocking prior one reported open)"]),
            ("code", meta("pass", [CODE]), ["pass allows no blocking finding"]),
            ("code", meta("pass", [{**CODE, "severity": "non-blocking"}]), []),
            ("behavior", meta("reject", [scenario]),
             ["reject needs at least one blocking code finding (new, or a blocking prior one reported open)"]),
            ("behavior", meta("pass", [scenario]), ["pass allows no blocking finding"]),
            ("behavior", meta("inconclusive", [{**scenario, "kind": "code"}]),
             ["inconclusive allows no blocking code finding (new, or a blocking prior one reported open)",
              "inconclusive needs at least one scenario or verification finding (new, or a prior finding reported "
              "open)"]),
            ("behavior", meta("inconclusive"),
             ["inconclusive needs at least one scenario or verification finding (new, or a prior finding reported "
              "open)"]),
        ]
        for lane, metadata, expected in cases:
            with self.subTest(lane=lane, verdict=metadata["verdict"]):
                self.assertEqual(fails(lane, None, metadata), expected)

    def test_prior_findings_reported_open_count_by_their_kind(self):
        prior = {"t_b#1": BLOCKER, "t_b#2": ("verification", "non-blocking")}
        reported = [status("t_b#1", "open"), status("t_b#2", "fixed")]
        self.assertEqual(fails("behavior", prior, meta("reject", [], reported)), [])
        reported = [status("t_b#1", "fixed"), status("t_b#2", "open")]
        self.assertEqual(fails("behavior", prior, meta("inconclusive", [], reported)), [])
        self.assertEqual(fails("code", PRIOR_1, meta("reject", [], [status("t_a#1", "open")])), [])

    def test_an_open_prior_code_finding_counts_as_blocking_only_at_its_recorded_severity(self):
        refused = "reject needs at least one blocking code finding (new, or a blocking prior one reported open)"
        for lane in fl.VERIFY_LANES:
            with self.subTest(lane=lane):
                self.assertEqual(fails(lane, {"t_a#1": ADVISORY}, meta("reject", [], [status("t_a#1", "open")])),
                                 [refused])
                self.assertEqual(fails(lane, {"t_a#1": BLOCKER}, meta("reject", [], [status("t_a#1", "open")])), [])
        scenario = {"rule": "r", "kind": "scenario", "severity": "non-blocking", **SYMPTOMS}
        self.assertEqual(fails("behavior", {"t_a#1": ADVISORY},
                               meta("inconclusive", [scenario], [status("t_a#1", "open")])), [])
        self.assertEqual(fails("behavior", {"t_a#1": BLOCKER},
                               meta("inconclusive", [scenario], [status("t_a#1", "open")])),
                         ["inconclusive allows no blocking code finding (new, or a blocking prior one reported open)"])

    def test_recorded_severity_downgrades_only_an_explicit_non_blocking_finding(self):
        cases = [({"kind": "code", "severity": "non-blocking"}, "non-blocking"),
                 ({"kind": "scenario", "severity": "non-blocking"}, "non-blocking"),
                 ({"severity": "non-blocking"}, "blocking"), ({"kind": "bogus", "severity": "non-blocking"}, "blocking"),
                 ({"severity": "blocking"}, "blocking"),
                 ({"rule": "r"}, "blocking"), ({"severity": "major"}, "blocking"), ({"severity": None}, "blocking"),
                 ("non-blocking", "blocking"), (None, "blocking"), (["non-blocking"], "blocking")]
        for item, expected in cases:
            with self.subTest(item=item):
                self.assertEqual(fl.recorded_severity(item), expected)

    def test_prior_findings_list_exactly_the_cards_ids_with_valid_statuses(self):
        cases = [
            (None, [status("t_a#1", "fixed")], ["prior_findings must be empty or absent: this Card has no "
                                                "## Prior Findings section"]),
            (None, [], []),
            ({}, None, []),
            (PRIOR_1, None, ["prior_findings is missing `t_a#1`: give every id of the Card's "
                                       "## Prior Findings a status"]),
            (PRIOR_1, [status("t_a#1", "fixed"), status("t_z#9", "fixed")],
             ["prior_findings lists `t_z#9`, not in the Card's ## Prior Findings"]),
            (PRIOR_1, [status("t_a#1", "fixed"), status("t_a#1", "fixed")],
             ["prior_findings[2] lists `t_a#1` twice"]),
            (PRIOR_1, [{"id": "t_a#1", "status": "gone", "evidence": ""}],
             ["prior_findings[1].status must be fixed or open", "prior_findings[1].evidence must be a non-blank string"]),
            (PRIOR_1, "t_a#1", ['prior_findings must be a list of {"id", "status", "evidence"} objects',
                                          "prior_findings is missing `t_a#1`: give every id of the Card's "
                                          "## Prior Findings a status"]),
            (PRIOR_1, [status("t_a#1", "fixed"), {"status": "open"}],
             ["prior_findings[2] must be an object with a string id"]),
        ]
        for prior, reported, expected in cases:
            with self.subTest(prior=prior, reported=reported):
                metadata = meta("pass") if reported is None else {**meta("pass"), "prior_findings": reported}
                self.assertEqual(fails("code", prior, metadata), expected)

    def test_failure_lines_never_echo_a_recorded_value(self):
        secret = f"see {HIDDEN}"
        metadata = {"verdict": secret, "findings": [{"rule": secret, "kind": secret, "severity": secret}],
                    "coverage": {"checked": [secret], "unchecked": secret},
                    "prior_findings": [{"id": secret, "status": secret, "evidence": secret}]}
        out = fails("behavior", PRIOR_1, metadata)
        self.assertTrue(out)
        self.assertFalse([line for line in out if "holdout" in line or "login" in line], out)
        self.assertIn("prior_findings lists an id that is not a finding id, not in the Card's ## Prior Findings", out)
        message = fl.verify_handoff_message(out)
        self.assertTrue(message.startswith(f"{fl.VERIFY_HANDOFF_PREFIX} {len(out)} check(s) failed.\n"))
        self.assertEqual(len(message.splitlines()), len(out) + 2)

    def test_metadata_must_be_an_object(self):
        out = fails("code", None, None)
        self.assertEqual(out[:2], ["metadata must be a JSON object", "verdict must be pass | reject"])

    def test_documented_examples_pass_the_gate(self):
        """Every metadata example the Verify skills and references document is a complete report."""
        for lane, skill in (("code", "verify-code"), ("behavior", "verify-behavior")):
            for path in sorted((PLUGIN_ROOT / "skills" / skill).rglob("*.md")):
                blocks = re.findall(r"```json\n(.*?)```", path.read_text(encoding="utf-8"), re.S)
                for block in blocks:
                    if '"verdict"' not in block:
                        continue
                    example = json.loads(block.replace('"blocking|non-blocking"', '"non-blocking"')
                                         .replace('"fixed|open"', '"fixed"'))
                    prior = {p["id"]: BLOCKER for p in example.get("prior_findings") or []} or None
                    with self.subTest(path=path.name, verdict=example["verdict"]):
                        self.assertEqual(fails(lane, prior, example), [])


class TestPriorFindingsStamp(unittest.TestCase):
    ENTRIES = [{"id": "t_a#1", "kind": "code", "severity": "blocking"},
               {"id": "d_x9#2", "kind": "verification", "severity": "non-blocking"}]

    def test_the_stamp_parses_back(self):
        body = "## Card\n" + fl.prior_findings_stamp(self.ENTRIES) + "\n## Unit\nwork\n"
        self.assertIn("`t_a#1`=code/blocking `d_x9#2`=verification/non-blocking\n", body)
        self.assertEqual(fl.parse_prior_findings_stamp(body), {"t_a#1": BLOCKER,
                                                               "d_x9#2": ("verification", "non-blocking")})
        self.assertEqual(fl.parse_prior_findings_stamp("## Card\n" + fl.prior_findings_stamp([]) + "\n"), {})
        self.assertIsNone(fl.parse_prior_findings_stamp("## Card\n- Unit: `u1`\n"))

    def test_a_stamp_inside_the_brief_is_not_read(self):
        forged = "## Card\n- Unit: `u1`\n\n## Unit\n" + fl.prior_findings_stamp(self.ENTRIES)
        self.assertIsNone(fl.parse_prior_findings_stamp(forged))

    def test_repeated_or_malformed_stamps_fail_closed(self):
        for line in ("- Prior findings: `t_a#1`=bogus/blocking\n", "- Prior findings: `t_a#1`=code/blocking extra\n",
                     "- Prior findings: `t_a#1`=code\n", "- Prior findings: `t_a#1`=code/major\n",
                     "- Prior findings:\n", fl.prior_findings_stamp(self.ENTRIES) * 2):
            with self.subTest(line=line), self.assertRaises(ValueError):
                fl.parse_prior_findings_stamp("## Card\n" + line)


class TestPriorFindingsSection(unittest.TestCase):
    def test_behavior_lines_carry_the_finding_as_recorded_and_code_lines_never_a_holdout(self):
        long_text = "x" * (fl.MAX_TEXT_CHARS + 200)
        tasks = [card("t_b1", "build", 0), card("t_code", "code", 1), card("t_beh", "behavior", 2)]
        items = [BEHAVIOR_FINDING, "GET /status returns 500 instead of 200",
                 {"rule": "r", "kind": "code", "input": "i", "observed": long_text, "expected": "e"}]
        code_item = {**CODE, "repro": f"compare with {HIDDEN}"}
        runs = {"t_beh": [run("reject", items)], "t_code": [run("reject", [code_item])]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1", restricted_names=["login.md"])
        recorded = fl.recorded_findings(tasks, runs, unit="u1")
        lines = [fl.render_prior_line(e) for e in fl.prior_findings(ledger, "behavior", recorded)]
        self.assertEqual([json.loads(line.split(": recorded: ", 1)[1]) for line in lines], items)
        self.assertTrue(all("\n" not in line for line in lines))
        self.assertEqual(by_id(ledger)["t_beh#2"]["details"], {"finding": fl.WITHHELD_UNSTRUCTURED})
        self.assertIn("[truncated: t_beh#3]", by_id(ledger)["t_beh#3"]["details"]["observed"])
        code_line = fl.render_prior_line(fl.prior_findings(ledger, "code", recorded)[0])
        self.assertNotIn("holdout", code_line)
        self.assertIn(f"repro: {fl.WITHHELD_BARRIER}; attribution: introduced by the PR", code_line)

    def test_round_two_inputs_are_the_open_entries_of_each_lane(self):
        tasks, runs = round_two()
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        recorded = fl.recorded_findings(tasks, runs, unit="u1")
        code = fl.prior_findings(ledger, "code", recorded)
        self.assertEqual([e["id"] for e in code], ["t_code#2", "t_code2#1"])
        self.assertEqual([e["recorded"] for e in code], ["plain string finding", {"rule": "r3", "kind": "code",
                                                                                  "issue": "new"}])
        self.assertEqual([e["severity"] for e in code], ["blocking", "blocking"])  # legacy: none recorded
        self.assertEqual(fl.prior_findings(ledger, "behavior", recorded), [])
        self.assertEqual(recorded["t_beh#1"], BEHAVIOR_FINDING)
        with self.assertRaises(KeyError):
            fl.prior_findings(ledger, "code", {})
        self.assertEqual(fl.completed_verdict_lanes(tasks, runs, unit="u1"), frozenset({"code", "behavior"}))
        self.assertEqual(fl.completed_verdict_lanes(tasks, runs, unit="u2"), frozenset())
        self.assertEqual((fl.build_card_count(tasks, "u1"), fl.build_card_count(tasks, None)), (2, 0))
        running = [{**t, "status": "running"} if t["id"] in ("t_beh", "t_beh2") else t for t in tasks]
        self.assertEqual(fl.completed_verdict_lanes(running, runs, unit="u1"), frozenset({"code"}))

    def test_each_line_starts_with_the_id_and_unknowns_are_named(self):
        recorded = {"rule": "r\n  one", "issue": "multi\nline\u2028x"}
        entry = {"id": "t_a#1", "lane": "code", "head_sha": SHA1, "round": 2, "kind": "code", "rule": "r one",
                 "details": {"issue": "multi line"}, "recorded": recorded}
        self.assertEqual(fl.render_prior_line(entry), f"`t_a#1` (round 2, head `{SHA1[:12]}`, kind `code`): "
                                                      f"recorded: {json.dumps(recorded)}")
        bare = {**entry, "head_sha": None, "round": None, "recorded": "legacy"}
        self.assertEqual(fl.render_prior_line(bare),
                         '`t_a#1` (round unknown, head `unknown`, kind `code`): recorded: "legacy"')
        zero = fl.render_prior_line({**bare, "round": 0})
        self.assertIn("(round 0,", zero)
        section = fl.render_prior_findings([entry, bare])
        self.assertTrue(section.startswith(f"\n{fl.PRIOR_FINDINGS_HEADING}\n"))
        self.assertEqual([line for line in section.splitlines() if line.startswith("`")],
                         [fl.render_prior_line(entry), fl.render_prior_line(bare)])
        self.assertTrue(fl.render_prior_findings([]).endswith("\n\nnone\n"))


# --- Non-code findings: never a Build Retry; recurrences and their fix records (shells: test_non_code_findings) ---

NC_SCENARIO = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
NC_CODE = {"rule": "c", "kind": "code", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}


def nc_first_round(finding: dict[str, Any] = NC_SCENARIO, verdict: str = "inconclusive"
                   ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Round 1: Code Check `pass`, Behavior Check `t_b1` with one finding."""
    tasks = [card("t_i1", "build", 0), card("t_c1", "code", 1), card("t_b1", "behavior", 2)]
    return tasks, {"t_c1": [run("pass", [])], "t_b1": [run(verdict, [finding])]}


def nc_reverified(*marks: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Round 1 plus one re-verifying Behavior Check `t_b<n>` per mark, each reporting `t_b1#1` with that status."""
    tasks, runs = nc_first_round()
    for n, mark in enumerate(marks, start=2):
        tasks.append(card(f"t_b{n}", "behavior", n + 1))
        runs[f"t_b{n}"] = [run("inconclusive" if mark == "open" else "pass", [], prior_findings=[status("t_b1#1", mark)])]
    return tasks, runs


def nc_fix_row(*tokens: Any, unit: Optional[str] = "u1", fix: Any = "rewrote the scenario", **over: Any) -> dict[str, Any]:
    evidence = {**({"unit": unit} if unit is not None else {}), "resolves": list(tokens), "fix": fix}
    return {"id": "d_fix", "decision": "verification_fix", "evidence": {**evidence, **over}}


class TestAdvisoryOnlyFacts(unittest.TestCase):
    """The facts the Retry guard decides an advisory-only request on (the decision: tests/test_retry_limit.py)."""

    PANEL = "- Verification panel: `vp_a` (rigor=`high`, vendor=`{}`, model=`m`)\n"

    def test_the_newest_rounds_governing_verdicts_must_all_pass(self):
        base = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2)]

        def passed(*later: tuple[str, str, str, str], status: str = "done") -> bool:
            tasks = [*base, *(card(cid, lane, n, header=hdr, status=status)
                              for n, (cid, lane, _, hdr) in enumerate(later, start=3))]
            runs = {"t_c1": [run("reject", [CODE])],
                    **{cid: [run(verdict, [])] for cid, _, verdict, _ in later}}
            return fl.newest_round_passed(tasks, runs, unit="u1")

        self.assertTrue(passed(("t_c2", "code", "pass", ""), ("t_h2", "behavior", "pass", "")))
        self.assertFalse(passed())  # nothing verified the newest Build yet
        self.assertFalse(passed(("t_c2", "code", "pass", ""), status="running"))
        self.assertFalse(passed(("t_c2", "code", "pass", ""), ("t_h2", "behavior", "inconclusive", "")))
        self.assertFalse(passed(("t_c2", "code", "reject", "")))  # a legacy reject recording no finding
        self.assertTrue(passed(("t_c2", "code", "reject", ""), ("t_c3", "code", "pass", "")))  # superseded
        self.assertFalse(passed(("t_c2", "code", "pass", ""), ("t_c3", "code", "reject", "")))
        dissent = (("t_pa", "code", "pass", self.PANEL.format("openai")),
                   ("t_pb", "code", "reject", self.PANEL.format("google")))
        self.assertFalse(passed(*dissent))
        self.assertFalse(passed(*reversed(dissent)))
        self.assertTrue(passed(*((cid, lane, "pass", hdr) for cid, lane, _, hdr in dissent)))
        self.assertFalse(fl.newest_round_passed([card("t_c1", "code", 1)], {"t_c1": [run("pass", [])]}, unit="u1"))
        self.assertFalse(fl.newest_round_passed(base, {"t_c1": [run("pass", [])]}, unit="u1"))  # older round only


class TestRecurrences(unittest.TestCase):
    def test_a_first_occurrence_is_never_a_recurrence(self):
        self.assertEqual(fl.non_code_recurrences(*nc_first_round(), unit="u1"), [])

    def test_each_later_same_lane_verdict_listing_it_open_is_one_token(self):
        self.assertEqual(fl.non_code_recurrences(*nc_reverified("open"), unit="u1"), ["t_b1#1@t_b2"])
        self.assertEqual(fl.non_code_recurrences(*nc_reverified("open", "fixed", "open"), unit="u1"),
                         ["t_b1#1@t_b2", "t_b1#1@t_b4"])
        self.assertEqual(fl.non_code_recurrences(*nc_reverified("fixed"), unit="u1"), [])

    def test_code_findings_other_lanes_and_other_units_never_recur(self):
        tasks, runs = nc_first_round(NC_CODE, "reject")
        tasks.append(card("t_b2", "behavior", 3))
        runs["t_b2"] = [run("reject", [], prior_findings=[status("t_b1#1", "open")])]
        self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), [])
        tasks, runs = nc_first_round()
        tasks.append(card("t_c2", "code", 3))
        runs["t_c2"] = [run("reject", [], prior_findings=[status("t_b1#1", "open")])]
        self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), [])
        self.assertEqual(fl.non_code_recurrences(*nc_reverified("open"), unit="u2"), [])

    def test_only_a_completed_later_verdict_makes_a_recurrence(self):
        tasks, runs = nc_reverified("open")
        for state in ("running", "blocked", "ready", "cancelled"):
            tasks[-1] = {**tasks[-1], "status": state}
            with self.subTest(state=state):
                self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), [])
        tasks[-1] = {**tasks[-1], "status": "archived"}
        self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), ["t_b1#1@t_b2"])

    def test_a_same_panel_sibling_never_makes_a_recurrence(self):
        tasks, runs = nc_first_round()
        panel = "- Verification panel: `vp_a` (rigor=`high`, vendor=`{}`, model=`m`)\n"
        tasks[2] = card("t_b1", "behavior", 2, header=panel.format("x"))
        tasks.append(card("t_b2", "behavior", 3, header=panel.format("y")))
        runs["t_b2"] = [run("inconclusive", [], prior_findings=[status("t_b1#1", "open")])]
        self.assertEqual(fl.non_code_recurrences(tasks, runs, unit="u1"), [])


class TestFixRecords(unittest.TestCase):
    def test_only_exact_tokens_with_a_non_blank_fix_of_the_same_unit_resolve(self):
        self.assertEqual(fl.resolved_recurrences([nc_fix_row("t_b1#1@t_b2", "t_b1#1@t_b3 ")], "u1"),
                         {"t_b1#1@t_b2", "t_b1#1@t_b3 "})
        for row in (nc_fix_row("t_b1#1@t_b2", fix=" "), nc_fix_row("t_b1#1@t_b2", fix=None),
                    nc_fix_row("t_b1#1@t_b2", unit="u2"), nc_fix_row("t_b1#1@t_b2", unit=None),
                    nc_fix_row(resolves="t_b1#1@t_b2"), {**nc_fix_row("t_b1#1@t_b2"), "decision": "note"},
                    {"decision": "verification_fix", "evidence": "{}"}, "row"):
            with self.subTest(row=row):
                self.assertEqual(fl.resolved_recurrences([row], "u1"), frozenset())
        self.assertEqual(fl.resolved_recurrences([nc_fix_row("x", 3, None)], "u1"), {"x"})
        self.assertEqual(fl.resolved_recurrences(None, "u1"), frozenset())

    def test_an_omitted_unit_resolves_for_the_implicit_unit(self):
        self.assertEqual(fl.resolved_recurrences([nc_fix_row("t_b1#1@t_b2", unit=None)], None), {"t_b1#1@t_b2"})
        self.assertEqual(fl.resolved_recurrences([nc_fix_row("t_b1#1@t_b2")], None), frozenset())



# --- Advisory status and grouping (zero I/O; the use cases live in tests/test_verify_reports.py advisory_flow) ----

ADVICE = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "tidier"}


def stamped(cid: str, n: int, ids: list[str], kind: str = "code", header: str = "") -> dict[str, Any]:
    tokens = " ".join(f"`{i}`=code/blocking" for i in ids) or "none"
    return card(cid, kind, n, header=f"{header}- Prior findings: {tokens}\n")


class TestAdvisoryStatusHardening(unittest.TestCase):
    def _status(self, later: list[tuple[dict[str, Any], dict[str, Any]]], first: Optional[list[Any]] = None
                ) -> dict[str, str]:
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1)]
        runs = {"t_c1": [run("reject", first or [ADVICE, CODE])]}
        for task, run_ in later:
            tasks.append(task)
            runs[task["id"]] = [run_]
        return {e["id"]: e["status"] for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}

    def test_a_stamped_card_fixes_only_a_listed_id_with_one_evidenced_fixed_status(self):
        both = ["t_c1#1", "t_c1#2"]
        cases = [([status("t_c1#1", "fixed"), status("t_c1#2", "fixed")], ("fixed", "fixed")),
                 ([status("t_c1#1", "fixed"), status("t_c1#2", "open")], ("fixed", "open")),
                 ([status("t_c1#1", "open"), status("t_c1#2", "fixed")], ("open", "fixed")),
                 ([{"id": "t_c1#1", "status": "fixed", "evidence": ""}, status("t_c1#2", "fixed")], ("open", "fixed")),
                 ([status("t_c1#2", "fixed")], ("open", "fixed"))]
        for reported, expected in cases:
            with self.subTest(reported=reported):
                got = self._status([(stamped("t_c2", 2, both), run("pass", [], prior_findings=reported))])
                self.assertEqual((got["t_c1#1"], got["t_c1#2"]), expected)

    def test_unlisted_or_malformed_stamps_decide_nothing_but_an_open_mark(self):
        closed = (stamped("t_c2", 2, ["t_c1#1", "t_c1#2"]),
                  run("pass", [], prior_findings=[status("t_c1#1", "fixed"), status("t_c1#2", "fixed")]))
        later = [(stamped("t_c3", 3, []), run("reject", [CODE], prior_findings=[status("t_c1#2", "fixed")]))]
        self.assertEqual(self._status([closed, *later])["t_c1#1"], "fixed")
        reopened = [(stamped("t_c3", 3, []), run("pass", [], prior_findings=[status("t_c1#1", "open")]))]
        self.assertEqual(self._status([closed, *reopened])["t_c1#1"], "open")
        bad = card("t_c2", "code", 2, header="- Prior findings: `t_c1#1`=code/blocking `t_c1#1`=code/blocking\n")
        self.assertEqual(self._status([(bad, run("pass", [], prior_findings=[status("t_c1#1", "fixed")]))])["t_c1#1"],
                         "open")

    def test_an_unstamped_pass_fixes_all_but_an_advisory(self):
        got = self._status([(card("t_c2", "code", 2), run("pass", []))])
        self.assertEqual((got["t_c1#1"], got["t_c1#2"]), ("open", "fixed"))

    def test_only_built_in_lanes_have_advisories(self):
        sec = "- Specialist reviewer: `sec` (role=`required`, policy=`none`, brief=`" + "a" * 64 + "`)\n"
        tasks = [card("t_b1", "build", 0), card("t_sp", "specialist", 1, header=sec), card("t_c1", "code", 2)]
        runs = {"t_sp": [run("pass", [ADVICE])], "t_c1": [run("pass", [ADVICE])]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        self.assertEqual([(e["id"], e["severity"]) for e in ledger["entries"]],
                         [("t_sp#1", "blocking"), ("t_c1#1", "non-blocking")])
        groups = fl.ledger_groups(ledger)
        self.assertEqual(([e["id"] for e in groups[fl.GROUP_OPEN_CODE]], [e["id"] for e in groups[fl.GROUP_OPEN_ADVISORY]]),
                         (["t_sp#1"], ["t_c1#1"]))
        self.assertEqual([fl.is_advisory(lane, ADVICE) for lane in ("code", "behavior", "specialist:sec", "mechanical")],
                         [True, True, False, False])
        self.assertFalse(fl.ledger_groups({"entries": [{**ledger["entries"][1], "lane": "specialist:sec"}]})[
            fl.GROUP_OPEN_ADVISORY])


def _fix(fid: str, evidence: Any = "ran the repro", value: str = "fixed") -> dict[str, Any]:
    return {"id": fid, "status": value, **({} if evidence is None else {"evidence": evidence})}


ADVISORY_RESOLUTIONS = {  # reported prior_findings for the advisory t_x1#1 -> its status (stamped and legacy alike)
    "omitted": ([], "open"), "missing_evidence": ([_fix("t_x1#1", None)], "open"),
    "blank_evidence": ([_fix("t_x1#1", " \t")], "open"), "non_text_evidence": ([_fix("t_x1#1", 7)], "open"),
    "duplicate_fixed": ([_fix("t_x1#1"), _fix("t_x1#1")], "open"),
    "contradictory": ([_fix("t_x1#1"), _fix("t_x1#1", value="open")], "open"),
    "valid_open": ([_fix("t_x1#1", value="open")], "open"), "valid_fixed": ([_fix("t_x1#1")], "fixed")}


class TestLegacyAdvisoryResolution(unittest.TestCase):
    """Only one evidenced ``fixed`` status closes an advisory, whether or not the deciding Card is stamped, in both
    built-in lanes, for single Verdicts and panels; the open advisory keeps its original id on the next Card."""

    def _ledger(self, lane: str, later: list[tuple[dict[str, Any], dict[str, Any]]]) -> tuple[dict[str, str], list]:
        tasks = [card("t_b1", "build", 0), card("t_x1", lane, 1)]
        runs = {"t_x1": [run("reject", [ADVICE, CODE])]}
        for task, run_ in later:
            tasks.append(task)
            runs[task["id"]] = [run_]
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        nxt = fl.prior_findings(ledger, lane, fl.recorded_findings(tasks, runs, unit="u1"))
        return {e["id"]: e["status"] for e in ledger["entries"]}, [e["id"] for e in nxt]

    @staticmethod
    def _decider(lane: str, cid: str, n: int, stamp: bool, header: str = "") -> dict[str, Any]:
        return card(cid, lane, n, header=header + ("- Prior findings: `t_x1#1`=code/non-blocking\n" if stamp else ""))

    def test_one_evidenced_fixed_status_is_the_only_closure_stamped_or_legacy(self):
        for lane in ("code", "behavior"):
            for stamp in (False, True):
                for case, (reported, expected) in ADVISORY_RESOLUTIONS.items():
                    with self.subTest(lane=lane, stamped=stamp, case=case):
                        got, nxt = self._ledger(lane, [(self._decider(lane, "t_x2", 2, stamp),
                                                        run("pass", [], prior_findings=reported))])
                        self.assertEqual(got["t_x1#1"], expected)
                        self.assertEqual("t_x1#1" in nxt, expected == "open")
                        # the blocker beside it keeps its pre-existing rule: a legacy pass closes it, a stamp
                        # not listing it decides nothing
                        self.assertEqual(got["t_x1#2"], "open" if stamp else "fixed")

    def test_legacy_non_advisory_marks_keep_their_recorded_meaning(self):
        for lane in ("code", "behavior"):
            for reported, expected in (([_fix("t_x1#2", None)], "fixed"), ([_fix("t_x1#2"), _fix("t_x1#2")], "fixed"),
                                       ([_fix("t_x1#2", value="open")], "open")):
                with self.subTest(lane=lane, reported=reported):
                    got, _ = self._ledger(lane, [(card("t_x2", lane, 2), run("reject", [CODE],
                                                                              prior_findings=reported))])
                    self.assertEqual(got["t_x1#2"], expected)

    def test_a_panel_closes_an_advisory_only_when_every_lane_reports_an_evidenced_fix(self):
        tag = "- Verification panel: `vp_q` (rigor=`high`, vendor=`{}`, model=`m`)\n"
        for lane in ("code", "behavior"):
            for stamp in (False, True):
                for other, expected in (([_fix("t_x1#1")], "fixed"), ([_fix("t_x1#1", " ")], "open"),
                                        ([_fix("t_x1#1"), _fix("t_x1#1")], "open"), ([], "open")):
                    with self.subTest(lane=lane, stamped=stamp, other=other):
                        got, nxt = self._ledger(lane, [
                            (self._decider(lane, "t_p1", 2, stamp, tag.format("a")),
                             run("pass", [], prior_findings=[_fix("t_x1#1")])),
                            (self._decider(lane, "t_p2", 3, stamp, tag.format("b")),
                             run("pass", [], prior_findings=other))])
                        self.assertEqual((got["t_x1#1"], "t_x1#1" in nxt), (expected, expected == "open"))

    def test_an_already_resolved_advisory_stays_fixed_until_a_later_open_mark(self):
        for lane in ("code", "behavior"):
            fixed = (self._decider(lane, "t_x2", 2, True), run("pass", [], prior_findings=[_fix("t_x1#1")]))
            for later, expected in (((card("t_x3", lane, 3), run("pass", [])), "fixed"),
                                    ((card("t_x3", lane, 3, header="- Prior findings: none\n"), run("pass", [])),
                                     "fixed"),
                                    ((card("t_x3", lane, 3), run("pass", [], prior_findings=[_fix("t_x1#1", value="open")])),
                                     "open")):
                with self.subTest(lane=lane, later=later[0]["body"]):
                    got, nxt = self._ledger(lane, [fixed, later])
                    self.assertEqual((got["t_x1#1"], "t_x1#1" in nxt), (expected, expected == "open"))

REPRO_OK = {"mode": "checkout", "inputs": "a.py", "observed": "exit 1"}


class TestRetryEvidenceRules(unittest.TestCase):
    """The pure evidence rules behind the generated Finding Evidence and the ``repro_detail`` handoff contract."""

    def test_repro_detail_failures_name_fields_only(self):
        missing = ".{} must be a non-blank string".format
        mode = ".mode must be checkout | inline | trace"
        cases = [(REPRO_OK, []), ({**REPRO_OK, "mode": "inline", "source": "print(1)"}, []),
                 ({**REPRO_OK, "mode": "inline"}, [missing("source")]),
                 ({**REPRO_OK, "mode": "trace"}, [missing("reason")]),
                 ({**REPRO_OK, "mode": "trace", "reason": "no db"}, []),
                 ({**REPRO_OK, "source": "x", "reason": "y"}, []), ({**REPRO_OK, "source": " "}, [missing("source")]),
                 ({**REPRO_OK, "inputs": ""}, [missing("inputs")]), ({**REPRO_OK, "observed": 3}, [missing("observed")]),
                 ({**REPRO_OK, "mode": ["inline"]}, [mode]), ({}, [mode, missing("inputs"), missing("observed")]),
                 ({**REPRO_OK, "file": "/etc/passwd", "url": "u"},
                  [" has 2 unsupported field(s); only mode, inputs, observed, source, reason (text, no file or URL)"]),
                 ("probe.sh", [" must be an object with mode, inputs and observed"])]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(fl.repro_detail_failures(value), expected)

    def test_code_evidence_expands_repro_detail_or_states_why_it_is_unavailable(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_s1", "specialist", 2,
                                                                         header=SPECIALIST.format(role="required"))]
        items = [{**CODE, "repro_detail": REPRO_OK}, CODE, {**CODE, "severity": "non-blocking"},
                 {**CODE, "repro_detail": {"mode": "inline", "inputs": "i", "observed": "o"}}]
        runs = {"t_c1": [run("reject", items)], "t_s1": [run("reject", [{"issue": "x", "repro_detail": REPRO_OK}])]}
        ev = {e["id"]: e["evidence"] for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}
        self.assertEqual({k: v for k, v in ev["t_c1#1"].items() if k.startswith("repro")},
                         {"repro": CODE["repro"], "repro_detail.mode": "checkout", "repro_detail.inputs": "a.py",
                          "repro_detail.observed": "exit 1"})
        self.assertEqual(ev["t_c1#2"]["repro_detail"], fl.REPRO_NOT_RECORDED)
        self.assertNotIn("repro_detail", ev["t_c1#3"])
        self.assertEqual(ev["t_c1#4"]["repro_detail"],
                         "unavailable: malformed (repro_detail.source must be a non-blank string)")
        self.assertEqual(ev["t_s1#1"], {"rule": fl.RULE_NOT_STATED, "issue": "x", "withheld": "1 field(s) outside "
                                        "severity, location, issue, repro, attribution, fix, message: never forwarded"})

    def test_status_reports_come_only_from_completed_later_same_lane_verdicts(self):
        prior = "- Prior findings: `t_c1#1`=code/blocking\n"
        tasks = [card("t_c0", "code", 0, header=prior), card("t_c1", "code", 1), card("t_bh", "behavior", 2),
                 card("t_c2", "code", 3, header=prior), card("t_c3", "code", 4, header=prior, status="running"),
                 card("t_c4", "code", 5, header=prior), card("t_c5", "code", 6, header=prior),
                 card("t_bh2", "behavior", 7, header="- Prior findings: `t_bh#1`=code/blocking\n")]
        runs = {"t_c0": [run("reject", [CODE], prior_findings=[status("t_c1#1", "open")])],
                "t_c1": [run("reject", [CODE])], "t_bh": [run("reject", [{"rule": "r", "kind": "code", **SYMPTOMS}])],
                "t_c2": [run("reject", [], prior_findings=[status("t_c1#1", "open"), "x", {"id": "t_c9#1"}])],
                "t_c3": [run("reject", [], prior_findings=[status("t_c1#1", "fixed")])],
                "t_c4": [run("reject", [], prior_findings=[{"id": "t_c1#1", "status": "maybe", "evidence": " "}])],
                "t_c5": [{**run("reject", [], prior_findings="not a list"), "id": 7}],
                "t_bh2": [{**run("pass", [], prior_findings=[status("t_bh#1", "fixed")]), "id": 8}]}
        entries = by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        reports = [(r["card_id"], r["status"], r["evidence"]) for r in entries["t_c1#1"]["status_reports"]]
        self.assertEqual(reports, [("t_c2", "open", "ran the repro"),
                                   ("t_c4", "unavailable", "unavailable: no evidence recorded")])
        self.assertEqual(entries["t_bh#1"]["status_reports"],
                         [{"card_id": "t_bh2", "run_id": "8", "lane": "behavior", "round": 1, "head_sha": None,
                           "status": "fixed", "evidence": fl.WITHHELD_BEHAVIOR_STATUS, "relation": "bound",
                           "observed": None}])
        self.assertEqual((entries["t_c1#1"]["source"], entries["t_c0#1"]["source"]["run_id"]),
                         ({"card_id": "t_c1", "run_id": None, "ordinal": 1}, None))
        runs["t_c2"] = [{**run("reject", [], prior_findings=[status("t_c1#1", "open")] * 2), "id": 0}]
        again = by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_c1#1"]["status_reports"][0]
        self.assertEqual((again["run_id"], again["status"]), ("0", "ambiguous"))

    def test_rendered_evidence_is_inert_and_states_what_is_unknown(self):
        self.assertEqual(fl.inert_literal("é\u2028\x85\x9b\ud800\n"), '"é\\u2028\\u0085\\u009b\\ud800\\n"')
        self.assertEqual(json.loads(fl.inert_literal("é\u2028\ud800")), "é\u2028\ud800")
        self.assertIn(f"\n{fl.EVIDENCE_HEADING}\n", fl.render_findings_ledger({"entries": []}, retry_number=1,
                                                                             max_retries=1))
        self.assertTrue(fl.render_finding_evidence({"entries": []}).endswith("- Snapshot: unknown\n\nnone\n"))
        implicit = fl.render_finding_evidence({"entries": []}, {"board": "b", "repository": "o/r", "workstream": "w"})
        self.assertIn('- Snapshot: board "b", repository "o/r", Workstream "w", the implicit Unit\n', implicit)
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1)]
        ledger = fl.build_findings_ledger(tasks, {"t_b1": [run(head_sha=SHA1)], "t_c1": [{**run("reject", [CODE]),
                                                                                          "id": 3}]},
                                          [receipt("d_1", "fail", ["lint"], head="x")], unit="u1")
        text = fl.render_finding_evidence(ledger)
        self.assertIn('- source: Card `t_c1`, run "3", finding 1; lane `code`, round 1, head `unknown`\n', text)
        self.assertIn("- source: Mechanical receipt `d_1`, error 1; lane `mechanical`, round unknown, head `unknown`\n",
                      text)
        self.assertEqual(text.count("- status reports: none recorded"), 2)
        ledger["entries"][0]["status_reports"] = [{"card_id": "t_c2", "run_id": None, "lane": "code", "round": 2,
                                                   "head_sha": SHA2, "status": "open", "evidence": "e"}]
        text = fl.render_finding_evidence(ledger)
        self.assertIn(f'- status report: Card `t_c2`, run unknown (no run id recorded); lane `code`, round 2, head '
                      f'`{SHA2}`: `open`, evidence "e"\n', text)
        self.assertEqual(text.count("- status reports: none recorded"), 1)

    def test_the_repro_detail_contract_binds_only_stamped_code_check_cards(self):
        stamped = f"## Factonio Card\n{fl.REPRO_CONTRACT_STAMP}\n\n## Unit\nx\n"
        self.assertTrue(fl.requires_repro_detail(stamped))
        self.assertTrue(fl.requires_repro_detail("## H\n- Verdict report contract: `other`\n"))
        self.assertFalse(fl.requires_repro_detail(f"## H\n- Unit: `u1`\n\n## Unit\n{fl.REPRO_CONTRACT_STAMP}\n"))
        self.assertFalse(fl.requires_repro_detail(None))
        self.assertIn("`repro_detail`", fl.verdict_report_section("code"))
        self.assertNotIn("repro_detail", fl.verdict_report_section("behavior"))
        line = "findings[1].repro_detail must be an object with mode, inputs and observed"
        reject = meta("reject", [CODE, "legacy string"])
        self.assertEqual(fl.verify_handoff_failures("code", None, reject), ["findings[2] must be an object with rule, "
                                                                            "severity and kind"])
        self.assertIn(line, fl.verify_handoff_failures("code", None, reject, repro_detail=True))
        for lane, item in (("code", {**CODE, "repro_detail": REPRO_OK}), ("code", {**CODE, "severity": "non-blocking"}),
                           ("behavior", {**CODE, **SYMPTOMS}), ("code", {**CODE, "kind": "scenario"})):
            with self.subTest(lane=lane, item=item):
                self.assertNotIn(line, fl.verify_handoff_failures(lane, None, meta("reject", [item]),
                                                                  repro_detail=True))
        self.assertIn("findings[1].repro_detail.inputs must be a non-blank string", fl.verify_handoff_failures(
            "code", None, meta("pass", [{**CODE, "severity": "non-blocking", "repro_detail": {**REPRO_OK, "inputs": ""}}]),
            repro_detail=True))

UNSEEN_OBSERVED = {"run_id": None, "head_sha": fl.UNSEEN_HEAD, "fields": {},
                   "classification": {"kind": fl.UNSEEN_HEAD, "severity": fl.UNSEEN_HEAD}}
UNSAFE_TAIL = " /home/private/raw.png AUTHORIZATION=Bearer_SYNTHETIC_TAIL https://x.test/p ../../etc/passwd ghp_abcdefghijkl"


class TestRetryEvidenceSafety(unittest.TestCase):
    """retry_evidence: explicit safe fields only, and status bound to the source run it was reported on."""

    def test_retry_evidence_withholds_unsupported_fields_and_late_unsafe_text_on_every_surface(self):
        late = "safe start " + "p" * 900 + UNSAFE_TAIL
        nested = {"attachments": {"raw": "x" * 900 + UNSAFE_TAIL}, "extra": ["/srv/raw.png"]}
        code, symptoms = {**CODE, "issue": late, **nested}, {"input": "GET /x", "observed": late, "expected": "200"}
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_bh", "behavior", 2),
                 card("t_s1", "specialist", 3, header=SPECIALIST.format(role="required")),
                 card("t_c2", "code", 4, header="- Prior findings: `t_c1#1`=code/blocking\n")]
        runs = {"t_c1": [run("reject", [code])], "t_bh": [run("reject", [{**code, **symptoms}])],
                "t_s1": [run("reject", [{"issue": late, "message": late, **nested}, late])],
                "t_c2": [run("reject", [], prior_findings=[{"id": "t_c1#1", "status": "open", "evidence": late}])]}
        rows = [receipt("d_1", "fail", [late, {"message": late, **nested}])]
        ledger = fl.build_findings_ledger(tasks, runs, rows, unit="u1", restricted_names=[])
        text = fl.render_findings_ledger(ledger, retry_number=1, max_retries=3)
        for unsafe in ("/home/private", "raw.png", "SYNTHETIC_TAIL", "x.test", "etc/passwd", "ghp_", "x" * 900):
            self.assertNotIn(unsafe, text)
        entries = by_id(ledger)
        self.assertEqual(set(entries), {"t_c1#1", "t_bh#1", "t_s1#1", "t_s1#2", "d_1#1", "d_1#2"})
        safe = "safe start " + "p" * 900 + " " + fl.WITHHELD_SENSITIVE  # an unquoted path runs to its line's end
        for fid, key in (("t_c1#1", "issue"), ("t_bh#1", "observed"), ("t_s1#1", "message"), ("t_s1#2", "finding"),
                         ("d_1#1", "finding"), ("d_1#2", "message")):
            with self.subTest(fid=fid):
                self.assertEqual(entries[fid]["evidence"][key], safe)
                self.assertTrue(entries[fid]["details"][key].endswith(f" [truncated: {fid}]"))
        self.assertEqual(entries["t_c1#1"]["status_reports"][0]["evidence"], safe)
        self.assertEqual(set(entries["t_bh#1"]["evidence"]), {"rule", "input", "observed", "expected"})
        for fid in ("t_c1#1", "t_s1#1", "d_1#2"):
            self.assertTrue(entries[fid]["evidence"]["withheld"].startswith("2 field(s) outside "), fid)
        self.assertEqual(fl._barrier("token_count: 5, GET /cards, src/a.py:3, a..b, $PWD/src, " + SHA1),
                         f"{fl.WITHHELD_SENSITIVE} GET /cards, src/a.py:3, a..b, $PWD/src, {SHA1}")
        for long in ("a-b.://" * 30000, "tokentoken" * 30000, "x/.." * 50000, "eyJ" * 70000):  # linear, never stuck
            self.assertLessEqual(len(fl._barrier(long)), len(long))

    def test_retry_evidence_run_seen_reads_only_board_run_ids_and_timestamps(self):
        from factonio.verification.rounds import run_seen

        sel, old, older, unended = {"id": 9, "ended_at": 110}, {"id": 5, "ended_at": 105}, {"id": 3, "ended_at": 103}, {}
        cases = [((sel, [], {}), ("bound", None)), ((sel, [older, old], {"created_at": 111, "id": 12}), ("bound", None)),
                 ((sel, [older, old], {"created_at": 106, "id": 12}), ("earlier", old)),
                 ((sel, [older, old], {"created_at": 104, "id": 12}), ("earlier", older)),
                 ((sel, [older, old, unended], {"created_at": 103, "id": 12}), ("earlier", None)),
                 ((sel, [older, old], {"created_at": 120, "id": 7}), ("earlier", old)),  # its own run started first
                 ((sel, [old], {"created_at": 110, "id": 12}), ("unknown", None)),  # a tie decides nothing
                 ((sel, [old], {"id": 12}), ("unknown", None)), (({"id": 9}, [old], {"created_at": 120}), ("unknown", None)),
                 (({"id": 9, "ended_at": True}, [old], {"created_at": 120}), ("unknown", None)),
                 (({"id": 9, "ended_at": float("nan")}, [old], {"created_at": 120}), ("unknown", None)),
                 (({"id": "9", "ended_at": 110}, [old], {"created_at": 120, "id": 7}), ("bound", None)),
                 ((sel, [old, unended], {"created_at": 120.5, "id": None}), ("bound", None)),
                 ((sel, [{"id": 5}], {"created_at": 120, "id": 7}), ("earlier", {"id": 5})),  # no timestamps: by id
                 ((sel, [{"id": 4}, {"id": 5}], {"id": 7}), ("earlier", None)), ((sel, [{"id": 8}], {"id": 7}), ("earlier", None))]
        cases += [((sel, [older, old], {"created_at": 105, "id": 12}), ("earlier", None)),  # a tied end: ambiguous
                  ((sel, [older, unended], {"created_at": 106, "id": 12}), ("earlier", None))]  # a missing end too
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(run_seen(*args, lambda runs: runs[-1]), expected)
        govern = run_seen(sel, [older, old], {"created_at": 106, "id": 12}, lambda runs: runs[0])
        self.assertEqual(govern, ("earlier", older))  # the Card's selection rule picks among what was there

    def _rerun(self, lane: str, *, ended: Any = 110, reporter_run: Any = 7, hidden: tuple[str, ...] = ()
               ) -> dict[str, Any]:
        """t_a run 5 records FIRST, t_b (run 7) reports t_a#1 fixed, then t_a reruns as run 9: DIFFERENT at #1."""
        tasks = [card("t_b1", "build", 0), card("t_a", lane, 1),
                 card("t_b", lane, 6, header="- Prior findings: `t_a#1`=code/blocking\n")]
        first = {"rule": "r", "kind": "code", "severity": "blocking", **CODE, "issue": "FIRST", **SYMPTOMS,
                 "input": "FIRST"}
        different = {**first, "issue": "DIFFERENT", "input": "DIFFERENT"}
        runs = {"t_a": [{**run("reject", [first]), "id": 5, "ended_at": 105},
                        {**run("reject", [different, first]), "id": 9, "ended_at": ended}],
                "t_b": [{**run("pass", [], prior_findings=[status("t_a#1", "fixed")]), "id": reporter_run,
                         "ended_at": 107}]}
        return by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1", restricted_names=list(hidden)))

    def test_retry_evidence_never_binds_an_earlier_runs_status_to_a_rerun_finding(self):
        for lane, key in (("code", "issue"), ("behavior", "input")):
            with self.subTest(lane=lane):
                entries = self._rerun(lane)
                e = entries["t_a#1"]
                self.assertEqual((e["evidence"][key], e["status"], e["source"]["run_id"]), ("DIFFERENT", "open", "9"))
                report = e["status_reports"][0]
                self.assertEqual((report["run_id"], report["status"], report["relation"]), ("7", "fixed", "earlier"))
                self.assertEqual((report["observed"]["run_id"], report["observed"]["fields"][key]), ("5", "FIRST"))
                self.assertEqual(entries["t_a#2"]["status"], "open")  # FIRST moved to #2 and nobody reported on it
                text = fl.render_finding_evidence({"entries": [e]})
                self.assertIn("  - reported on: an earlier run of Card `t_a` (run \"5\"), not this finding's run; it "
                              "decides nothing for this finding\n", text)
                self.assertIn(f'  - observed "{key}": "FIRST"', text)
                self.assertIn(e, fl.ledger_groups({"entries": list(entries.values())})[fl.GROUP_OPEN_CODE])
                seen = self._rerun(lane, hidden=("first",))["t_a#1"]["status_reports"][0]["observed"]["fields"][key]
                self.assertEqual(seen, fl.WITHHELD_BARRIER)  # the earlier run too, in every lane

    def test_retry_evidence_binds_a_report_made_after_the_rerun_and_fails_closed_when_unknown(self):
        bound = self._rerun("code", ended=104, reporter_run=11)  # the rerun ended before t_b was created
        self.assertEqual((bound["t_a#1"]["status"], bound["t_a#1"]["status_reports"][0]["relation"]), ("fixed", "bound"))
        for ended, reporter in ((None, 11), (106, 11), ("110", 11), (104, 3)):
            with self.subTest(ended=ended, reporter=reporter):
                e = self._rerun("code", ended=ended, reporter_run=reporter)["t_a#1"]
                expected = "earlier" if reporter == 3 else "unknown"
                self.assertEqual((e["status"], e["status_reports"][0]["relation"]), ("open", expected))
                self.assertEqual(e["status_reports"][0]["evidence"], "ran the repro")  # the known fact stays
        unknown = fl.render_finding_evidence({"entries": [self._rerun("code", ended=None, reporter_run=11)["t_a#1"]]})
        self.assertIn("  - reported on: unknown: Card `t_a` recorded several reports and which one it saw is not "
                      "established, not this finding's run; it decides nothing for this finding\n", unknown)
        tasks = [card("t_b1", "build", 0), card("t_a", "code", 1),
                 card("t_b", "code", 2, header="- Prior findings: `t_a#1`=code/blocking\n")]
        single = {"t_a": [run("reject", [CODE])], "t_b": [run("pass", [], prior_findings=[status("t_a#1", "fixed")])]}
        self.assertEqual(status_of(tasks, single, "t_a#1"), "fixed")  # one recorded report: nothing to confuse

    def test_retry_evidence_barrier_withholds_any_rooted_path_and_whole_credentials_but_keeps_http_routes(self):
        w = fl.WITHHELD_SENSITIVE
        cases = [("x /data/private/S.json y\nnext", f"x {w}\nnext"), ('see "/srv2/a b" ok', f'see "{w}" ok'),
                 ("C:/Users/p/S.json,\nC:\\x\\y and\n\\\\host\\share\\f", f"{w}\n{w}\n{w}"),
                 ("PATH=x:/data/p", f"PATH={w}"), ("`/opt/x` (/data)", f"`{w}` ({w}"), ("route /v2/cards", f"route {w}"),
                 ("GET /v2/cards?x=1 then POST /login, DELETE /cards/7", "GET /v2/cards?x=1 then POST /login, DELETE "
                  "/cards/7"), ("GET /home/u/x", f"GET {w}"), ("a/b and/or 3/4 $PWD/src src/a.py:3", "a/b and/or 3/4 "
                                                                                          "$PWD/src src/a.py:3"),
                 ('password="first SECRET_TAIL" next', f"{w} next"), ("Bearer abc next", f"{w} next"),
                 ('{"password": "first SECRET_TAIL"} next', '{"' + w + "} next"),
                 ("Authorization: Basic abc next", f"{w} next"), ("token => 5 next", f"{w} next"),
                 ("secret_key := 'a b' next", f"{w} next"), ("api_key='a b' next", f"{w} next"),
                 ('safe \\"password\\": \\"a SECRET_TAIL\\" more', f"safe \\\"{w}"),  # escaped: rest withheld
                 ('safe password="a SECRET_TAIL more', f"safe {w}"), ("safe password=`a SECRET_TAIL` more", f"safe {w}"),
                 ("safe secret:\n  SECRET_TAIL more", f"safe {w}"), ('safe secret="a\\"b SECRET_TAIL" more', f"safe {w}"),
                 ("safe token=a\"b SECRET_TAIL\" more", f"safe {w}"), ("safe passwd=\n", f"safe {w}")]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(fl._barrier(text), expected)
        for long in ("/" * 200000, "password=" + "a" * 200000 + '"', "GET " * 50000, "\\" * 100000):  # linear
            self.assertLessEqual(len(fl._barrier(long)), len(long))

    def _legacy(self, lane: str, runs_a: list[Any], *, reporter: tuple[int, int] = (6, 7)) -> dict[str, Any]:
        """``t_a``'s ``runs_a`` (``(id, ended_at, verdict form, issue)``), then ``t_b`` (created ``100 + n``, run id)
        reporting ``t_a#1`` fixed with proof for FIRST."""
        def a_run(rid: int, ended: Any, form: str, issue: str) -> dict[str, Any]:
            item = {**CODE, "issue": issue, **SYMPTOMS, "input": issue}
            data = run(None if form == "outcome" else form, [item])
            return {**data, "id": rid, "ended_at": ended, "outcome": "changes_requested" if form == "outcome" else
                    "completed"}
        extra = SPECIALIST.format(role="required") if lane == "specialist" else ""
        tasks = [card("t_b1", "build", 0), card("t_a", lane, 1, header=extra),
                 card("t_b", lane, reporter[0], header=extra + "- Prior findings: `t_a#1`=code/blocking\n")]
        runs = {"t_a": [a_run(*r) for r in runs_a],
                "t_b": [{**run("pass", [], prior_findings=[status("t_a#1", "fixed")]), "id": reporter[1],
                         "ended_at": 100 + reporter[0] + 1}]}
        return by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_a#1"]

    def test_retry_evidence_history_holds_only_ids_past_the_selected_runs_findings(self):
        tasks = [card("t_b1", "build", 0), card("t_a", "code", 1),
                 card("t_b", "code", 6, header="- Prior findings: `t_a#1`=code/blocking `t_a#2`=code/blocking\n")]
        runs = {"t_a": [{**run("reject", [CODE, {**CODE, "issue": "TWO"}]), "id": 5, "ended_at": 105},
                        {**run("reject", [CODE]), "id": 9, "ended_at": 150}],
                "t_b": [{**run("reject", [], prior_findings=[status("t_a#1", "open"), status("t_a#2", "open")]),
                         "id": 7, "ended_at": 160}]}
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        self.assertEqual(([e["id"] for e in ledger["entries"]], [h["id"] for h in ledger["history"]]),
                         (["t_a#1"], ["t_a#2"]))  # one record per id: the rerun's finding, or history, never both
        self.assertEqual(ledger["history"][0]["status_reports"][0]["observed"]["fields"]["issue"], "TWO")

    def test_retry_evidence_an_outcome_only_verdict_run_stays_the_run_an_earlier_report_saw(self):
        key = {"code": "issue", "behavior": "input"}
        first, rerun = (5, 105, "outcome", "FIRST"), (9, 110, "reject", "DIFFERENT")
        for lane in ("code", "behavior"):
            with self.subTest(lane=lane):
                e = self._legacy(lane, [first, rerun])  # t_b is created at 106, between the two runs
                report = e["status_reports"][0]
                self.assertEqual((e["evidence"][key[lane]], e["status"], e["source"]["run_id"]), ("DIFFERENT", "open", "9"))
                self.assertEqual((report["status"], report["relation"], report["observed"]["run_id"],
                                  report["observed"]["fields"][key[lane]]), ("fixed", "earlier", "5", "FIRST"))
                many = self._legacy(lane, [(3, 103, "outcome", "ZERO"), first, (8, 108, "inconclusive", "MID"), rerun])
                self.assertEqual((many["status"], many["status_reports"][0]["observed"]["run_id"]), ("open", "5"))
                after = self._legacy(lane, [first, rerun], reporter=(11, 12))  # created after the rerun ended: valid
                self.assertEqual((after["status"], after["status_reports"][0]["relation"]), ("fixed", "bound"))
                untimed = self._legacy(lane, [(5, None, "outcome", "FIRST"), (9, None, "reject", "DIFFERENT")])
                self.assertEqual((untimed["status"], untimed["status_reports"][0]["observed"]["run_id"]), ("open", "5"))
                tied = self._legacy(lane, [first, (9, 106, "reject", "DIFFERENT")], reporter=(6, 10))
                self.assertEqual((tied["status"], tied["status_reports"][0]["relation"]), ("open", "unknown"))
                governs = self._legacy(lane, [(5, 105, "reject", "FIRST"), (9, 110, "outcome", "DIFFERENT")])
                self.assertEqual((governs["evidence"][key[lane]], governs["status"], governs["source"]["run_id"],
                                  governs["status_reports"][0]["relation"]), ("FIRST", "fixed", "5", "bound"))

    def test_retry_evidence_history_keeps_the_run_live_selection_gave_the_reader_whatever_reruns_follow(self):
        actual, fallback, rerun = (5, 105, "reject", "ACTUAL"), (6, 110, "outcome", "NON_GOVERNING"), \
            (30, 150, "reject", "CURRENT")
        orderings = {"explicit, fallback, reader, explicit": ([actual, fallback, rerun], "ACTUAL"),
                     "fallbacks around the explicit": ([(4, 104, "outcome", "OLD"), actual, fallback, rerun], "ACTUAL"),
                     "repeated reruns": ([actual, fallback, (30, 150, "reject", "RERUN"), (31, 160, "outcome", "LATER"),
                                          (32, 170, "reject", "CURRENT")], "ACTUAL"),
                     "explicit after a fallback": ([fallback, (7, 111, "reject", "ACTUAL"), rerun], "ACTUAL"),
                     "only fallbacks before": ([(4, 104, "outcome", "OLD"), fallback, rerun], "NON_GOVERNING"),
                     "unknown end": ([actual, (6, None, "outcome", "NON_GOVERNING"), rerun], None),
                     "tied end": ([actual, (6, 120, "outcome", "NON_GOVERNING"), rerun], None)}
        for lane, key in (("code", "issue"), ("behavior", "input"), ("specialist", "issue")):
            for name, (runs_a, seen) in orderings.items():
                with self.subTest(lane=lane, ordering=name):
                    if seen == "ACTUAL":  # with only the runs its reader saw, the report decides ACTUAL's finding
                        before = self._legacy(lane, [r for r in runs_a if r[1] < 120], reporter=(20, 21))
                        self.assertEqual((before["evidence"][key], before["status"]), ("ACTUAL", UNNUMBERED[lane]))
                    e = self._legacy(lane, runs_a, reporter=(20, 21))  # t_b created at 120, run 21
                    report = e["status_reports"][0]
                    self.assertEqual((e["evidence"][key], e["status"], report["relation"]), ("CURRENT", "open", "earlier"))
                    self.assertEqual(report["observed"]["fields"].get(key), seen)
                    if seen is None:
                        self.assertEqual(report["observed"], UNSEEN_OBSERVED)

    def _revisions(self, lane: str, *, header: str = "", first: Any = SHA1, ended: int = 105, rerun: bool = True
                   ) -> dict[str, Any]:
        """``t_a`` run 5 (head ``first``) records ACTUAL, reader ``t_b`` run 7 (head 2…) reports it fixed, then (with
        ``rerun``) ``t_a`` reruns as run 9 (head 3…) with CURRENT; ``header`` is ``t_a``'s extra Card header."""
        extra = SPECIALIST.format(role="required") if lane == "specialist" else ""
        tasks = [card("t_b1", "build", 0), card("t_a", lane, 1, header=extra + header),
                 card("t_b", lane, 6, header=extra + "- Prior findings: `t_a#1`=code/blocking\n")]
        def found(label: str) -> list[dict[str, Any]]:
            return [{**CODE, **SYMPTOMS, "issue": label, "input": label}]

        actual = run("reject", found("ACTUAL"), **({"head_sha": first} if first else {}))
        runs = {"t_a": [{**actual, "id": 5, "ended_at": ended},
                        {**run("reject", found("CURRENT"), head_sha=SHA3), "id": 9, "ended_at": 150}][:2 if rerun else 1],
                "t_b": [{**run("pass", [], head_sha=SHA2, prior_findings=[status("t_a#1", "fixed")]), "id": 7,
                         "ended_at": 107}]}
        return by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))["t_a#1"]

    def test_retry_evidence_history_keeps_the_earlier_runs_own_revision_beside_the_reader_and_current_heads(self):
        key = {"code": "issue", "behavior": "input", "specialist": "issue"}
        for lane in key:
            with self.subTest(lane=lane):
                before = self._revisions(lane, rerun=False)  # what a recipient got before the rerun: ACTUAL at 1…
                self.assertEqual((before["evidence"][key[lane]], before["status"], before["head_sha"]),
                                 ("ACTUAL", UNNUMBERED[lane], SHA1))
                e = self._revisions(lane)
                report = e["status_reports"][0]
                self.assertEqual((e["evidence"][key[lane]], e["status"], e["source"]["run_id"], e["head_sha"]),
                                 ("CURRENT", "open", "9", SHA3))
                self.assertEqual((report["run_id"], report["head_sha"], report["relation"]), ("7", SHA2, "earlier"))
                seen = report["observed"]
                self.assertEqual((seen["run_id"], seen["head_sha"], seen["fields"][key[lane]]), ("5", SHA1, "ACTUAL"))
                text = fl.render_finding_evidence({"entries": [e]})
                self.assertIn(f"head `{SHA3}`", text.split("- status report:")[0])
                self.assertIn(f"`{SHA2}`: `fixed`", text)
                self.assertIn(f"  - reported on: an earlier run of Card `t_a` (run \"5\"), not this finding's run; it "
                              f"decides nothing for this finding\n  - earlier run head: `{SHA1}`\n", text)

    def test_retry_evidence_an_earlier_runs_revision_follows_the_live_rule_and_never_borrows_another_head(self):
        stamp = f"- Expected HEAD SHA: `{SHA4}`\n"
        cases = {"metadata only": ({}, SHA1), "the Card's target wins": ({"header": stamp}, SHA4),
                 "target, no metadata": ({"header": stamp, "first": None}, SHA4),
                 "conflicting stamps fall back": ({"header": stamp + f"- Expected HEAD SHA: `{SHA2}`\n"}, SHA1),
                 "missing": ({"first": None}, fl.NO_HEAD), "malformed": ({"first": "1" * 12}, fl.NO_HEAD),
                 "upper-case": ({"first": "A" * 40}, "a" * 40),
                 "conflicting stamps, no metadata": ({"header": stamp + f"- Expected HEAD SHA: `{SHA2}`\n",
                                                      "first": None}, fl.NO_HEAD),
                 "unknown run": ({"ended": 106}, fl.UNSEEN_HEAD)}  # tied with the reader's creation: not established
        for lane in ("code", "behavior", "specialist"):
            for name, (kwargs, head) in cases.items():
                with self.subTest(lane=lane, case=name):
                    e = self._revisions(lane, **kwargs)
                    self.assertEqual(e["status_reports"][0]["observed"]["head_sha"], head)
                    text = fl.render_finding_evidence({"entries": [e]})
                    shown = f"`{head}`" if len(head) == 40 else head
                    self.assertIn(f"  - earlier run head: {shown}\n", text)


VARIANTS = {"code": [("code", "blocking"), ("code", "non-blocking")],
            "behavior": [("code", "blocking"), ("code", "non-blocking"), ("scenario", "blocking"),
                         ("verification", "blocking")],
            "specialist": [("code", "blocking"), ("code", "non-blocking")]}


def classified(lane: str, originals: list[Any], current: Optional[list[Any]], marks: tuple[str, ...] = ("fixed", "open"),
               ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``t_a`` run 5 (head 1…, ended 105) records ``originals``; reader ``t_b`` (created 106, run 7, head 2…) reports
    ``t_a#n`` with ``marks``; with ``current`` (else no rerun) ``t_a`` reruns as run 9 (head 3…, ended 150)."""
    extra = SPECIALIST.format(role="required") if lane == "specialist" else ""
    stamp = " ".join(f"`t_a#{n}`=code/blocking" for n in range(1, len(marks) + 1))
    tasks = [card("t_b1", "build", 0), card("t_a", lane, 1, header=extra),
             card("t_b", lane, 6, header=f"{extra}- Prior findings: {stamp}\n")]
    reports = [{"id": f"t_a#{n}", "status": m, "evidence": f"PROOF-{n}"} for n, m in enumerate(marks, start=1)]
    runs = {"t_a": [{**run("reject", originals, head_sha=SHA1), "id": 5, "ended_at": 105}]
            + ([{**run("reject" if current else "pass", current, head_sha=SHA3), "id": 9, "ended_at": 150}]
               if current is not None else []),
            "t_b": [{**run("reject", [], head_sha=SHA2, prior_findings=reports), "id": 7, "ended_at": 107}]}
    return tasks, runs


def orig(lane: str, label: str, kind: str, severity: str) -> dict[str, Any]:
    return {**CODE, **SYMPTOMS, "issue": label, "input": label, "kind": kind, "severity": severity,
            "attachments": {"raw": "/srv/PRIVATE-ATTACHMENT.png"}, "script": "PRIVATE-SCRIPT"}


class TestRetryEvidenceClassification(unittest.TestCase):
    """retry_evidence: each earlier observation keeps its own run's validated kind and severity beside its own run,
    head and safe fields, apart from the current findings, whatever replaced, removed or reordered them."""

    def test_retry_evidence_every_permitted_field_survives_the_rerun_unchanged_and_apart_from_current_findings(self):
        for lane, variants in VARIANTS.items():
            for first in variants:
                second = variants[-1] if first != variants[-1] else variants[0]
                originals = [orig(lane, "ONE", *first), orig(lane, "TWO", *second)]
                before = by_id(fl.build_findings_ledger(*classified(lane, originals, None), [], unit="u1"))
                for size in range(4):  # zero and one: fewer; two: equal; three: more
                    with self.subTest(lane=lane, first=first, current=size):
                        current = [{**CODE, **SYMPTOMS, "issue": f"CUR{k}", "input": f"CUR{k}"} for k in range(size)]
                        tasks, runs = classified(lane, originals, current)
                        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
                        after = {**by_id(ledger), **{h["id"]: h for h in ledger["history"]}}
                        ids = [f"t_a#{n}" for n in range(1, size + 1)]
                        self.assertEqual(([e["id"] for e in ledger["entries"]], [h["id"] for h in ledger["history"]]),
                                         (ids, [f"t_a#{n}" for n in range(size + 1, 3)]))
                        self.assertEqual({(e["kind"], e["severity"], e["status"]) for e in ledger["entries"]},
                                         {("code", "blocking", "open")} if size else set())  # fixed ONE never moves
                        groups = fl.ledger_groups(ledger)
                        self.assertEqual([len(groups[g]) for g in groups], [size, 0, 0, 0])
                        for n in (1, 2):
                            old = before[f"t_a#{n}"]
                            (was,), (now,) = old["status_reports"], after[f"t_a#{n}"]["status_reports"]
                            seen = now["observed"]
                            recorded = dict(zip(("kind", "severity"), (first, second)[n - 1], strict=True))
                            self.assertEqual((seen["run_id"], seen["head_sha"], seen["fields"], seen["classification"]),
                                             (old["source"]["run_id"], old["head_sha"], old["evidence"], recorded))
                            if lane in fl.VERIFY_LANES:  # a specialist's entry is blocking by policy, not by record
                                self.assertEqual({"kind": old["kind"], "severity": old["severity"]}, recorded)
                            self.assertEqual({k: v for k, v in now.items() if k not in ("relation", "observed")},
                                             {k: v for k, v in was.items() if k not in ("relation", "observed")})
                            self.assertEqual((was["relation"], now["relation"]), ("bound", "earlier"))
                        text = fl.render_findings_ledger(ledger, retry_number=1, max_retries=3)
                        for n, (kind, severity) in ((1, first), (2, second)):
                            block = text.split(f"#### `t_a#{n}`", 1)[1].split("#### ", 1)[0]
                            self.assertIn(f"  - earlier run classification: kind `{kind}`, severity `{severity}`\n",
                                          block)
                        for private in ("PRIVATE-ATTACHMENT", "PRIVATE-SCRIPT", "/srv/") + (
                                ("PROOF-",) if lane == "behavior" else ()):
                            self.assertNotIn(private, text)

    def test_retry_evidence_a_missing_or_invalid_classification_is_unavailable_never_a_default_or_a_replacement(self):
        nr, bad, lost = fl.CLASS_NOT_RECORDED, fl.CLASS_INVALID, "unavailable: that run recorded no finding 3"
        cases = [("behavior", {"rule": "r", **SYMPTOMS}, (nr, nr)),  # legacy: no kind, no severity
                 ("behavior", {**SYMPTOMS, "kind": "SECRET-KIND", "severity": "non-blocking"}, (bad, "non-blocking")),
                 ("behavior", {**SYMPTOMS, "kind": "scenario", "severity": ["SECRET-SEV"]}, ("scenario", bad)),
                 ("code", {**CODE, "kind": "scenario"}, (bad, "blocking")),  # not a Code Check kind
                 ("code", {**CODE, "kind": {"SECRET": 1}, "severity": "major"}, (bad, bad)),  # severity is text
                 ("specialist", "a legacy string finding", (nr, nr)),
                 ("specialist", {"issue": "x", "kind": "verification"}, ("verification", nr))]
        for lane, item, expected in cases:
            with self.subTest(lane=lane, item=item):
                replacement = {**CODE, **SYMPTOMS, "kind": "code", "severity": "non-blocking"}
                tasks, runs = classified(lane, [item], [replacement], marks=("open", "open", "open"))
                ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
                entry, history = by_id(ledger)["t_a#1"], {h["id"]: h for h in ledger["history"]}
                self.assertEqual(entry["status_reports"][0]["observed"]["classification"],
                                 dict(zip(("kind", "severity"), expected, strict=True)))
                self.assertEqual(history["t_a#3"]["status_reports"][0]["observed"]["classification"],
                                 {"kind": lost, "severity": lost})  # an ordinal that run never recorded
                text = fl.render_finding_evidence(ledger)
                self.assertNotIn("SECRET", text)
                shown = ", ".join(f"{k} `{v}`" if not v.startswith("unavailable") else f"{k} ({v})"
                                  for k, v in zip(("kind", "severity"), expected, strict=True))
                self.assertIn(f"  - earlier run classification: {shown}\n", text)
        tied = classified("behavior", [orig("behavior", "ONE", "scenario", "blocking")], [CODE])
        tied[1]["t_a"][0]["ended_at"] = 106  # ended as the reader was created: which run it saw is not established
        report = by_id(fl.build_findings_ledger(*tied, [], unit="u1"))["t_a#1"]["status_reports"][0]
        self.assertEqual((report["relation"], report["observed"]), ("earlier", UNSEEN_OBSERVED))

    def test_retry_evidence_reordered_findings_keep_each_observation_on_its_own_ordinal(self):
        one, two = orig("behavior", "ONE", "scenario", "blocking"), orig("behavior", "TWO", "code", "non-blocking")
        tasks, runs = classified("behavior", [one, two], [{**two, "kind": "verification", "severity": "blocking"}, one])
        entries = by_id(fl.build_findings_ledger(tasks, runs, [], unit="u1"))
        got = [(entries[f"t_a#{n}"]["evidence"]["input"], entries[f"t_a#{n}"]["kind"],
                entries[f"t_a#{n}"]["status_reports"][0]["observed"]["fields"]["input"],
                entries[f"t_a#{n}"]["status_reports"][0]["observed"]["classification"]) for n in (1, 2)]
        self.assertEqual(got, [("TWO", "verification", "ONE", {"kind": "scenario", "severity": "blocking"}),
                               ("ONE", "scenario", "TWO", {"kind": "code", "severity": "non-blocking"})])



# retry_evidence cases kept apart for this file's size cap; imported so this suite (the mutation-core one) runs them.
from tests.findings_ledger_review_cases import (  # noqa: E402,F401
    TestRetryEvidenceEarlierSlot, TestRetryEvidencePanelVotes, TestRetryEvidenceReadBinding,
    TestRetryEvidenceRestrictedNames, TestRetryEvidenceSeverityProjection, TestRetryEvidenceUnorderableRuns,
)
from tests.retry_eligibility_cases import TestRetryEligibilityBinding  # noqa: E402,F401
from tests.review_correction_cases import (  # noqa: E402,F401
    TestReviewCorrectionCorrections, TestReviewCorrectionHistory, TestReviewCorrectionHistoryBarrier,
    TestReviewCorrectionReportContract, TestReviewCorrectionSharedCause,
)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: Optional[str]) -> unittest.TestSuite:
    """The pure eligibility cases first, so a failfast `mutation-core` run of `rounds.py` kills there quickly."""
    rest = [suite for suite in tests if not isinstance(suite, unittest.TestSuite)
            or not any(isinstance(t, TestRetryEligibilityBinding) for t in suite)]
    return unittest.TestSuite([loader.loadTestsFromTestCase(TestRetryEligibilityBinding), *rest])


if __name__ == "__main__":
    unittest.main()
