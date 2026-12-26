"""The pure contract of a Retry decision's first action (`verification.retry_wake_notice`), without any I/O.

`tests.test_retry_limit` runs it: that suite is the module's mutation target. The stores, Git and process cases are
`tests.test_retry_continuation`'s.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_findings_ledger import REPO, WS  # its import puts src/ on the path
from factonio.verification import retry_wake_notice as rn

DECISION = "d_0123456789ab"
PINS: dict[str, Any] = {
    "workstream": WS, "unit": "u1", "choice": "complete_fix", "gaps": [], "board": ["b", 1], "origin": ["d_s"],
    "repo": {"slug": "acme-svc", "repo": REPO, "path": "/r"}, "mode": "feature", "effect": "one_build",
    "assessment": {"card_id": "t_a", "run_id": 7}, "build": {"card_id": "t_b", "run_id": 3}, "round": "d_r", "evidence": "e",
    "target": {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": "a" * 40},
    "route": {"base_branch": "main", "seed_branch": "feat/x", "stack_parent_pr": None}, "integration": None, "spec": "absent"}
REVIEWED: dict[str, Any] = {
    "effect": "one_build", "mode": "feature", "build_card_id": "t_b", "build_run_id": 3, "reviewed_head_sha": "a" * 40,
    "change": {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": "c" * 40}}


class TestActionOwedCore(unittest.TestCase):
    def test_a_missing_pin_is_unproven_and_a_changed_one_is_stale(self):
        self.assertEqual((rn.unproven(PINS), rn.continuation_step(PINS, PINS)), (None, None))
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "build", "target", "route", "round", "evidence",
                     "spec", "workstream", "choice"):
            with self.subTest(missing=name):
                self.assertEqual(rn.unproven({**PINS, name: None}).disposition, "unproven")
        self.assertIn("board gone", rn.unproven({**PINS, "gaps": ["board gone"]}).detail)
        self.assertIsNone(rn.unproven({**PINS, "unit": None}), "the implicit Unit is no gap")
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "build", "target", "route", "integration",
                     "round", "evidence", "spec"):
            with self.subTest(changed=name):
                step = rn.continuation_step(PINS, {**PINS, name: "other"})
                self.assertEqual((step.disposition, rn.schedule(step, 0, 1.0)), ("stale", None))

    def test_evidence_that_contradicts_the_reviewed_terms_is_a_gap(self):
        change = REVIEWED["change"]
        hosted = {**PINS, "target": {**PINS["target"], "pr_number": 7, "branch": None}}
        for pins, reviewed in ((PINS, None), (PINS, REVIEWED), (PINS, {**REVIEWED, "change": {**change, "base_branch": None}}),
                               (hosted, {**REVIEWED, "change": {**change, "pr_number": 7}})):
            self.assertEqual(rn.reviewed_gaps(pins, reviewed), [])
        for name, changed in (("effect", {"effect": "amendment"}), ("mode", {"mode": "quick"}), ("Build", {"build_card_id": "t_x"}),
                              ("Build", {"build_run_id": 4}), ("delivery", {"reviewed_head_sha": "b" * 40}),
                              ("delivery", {"change": {**change, "branch": "other"}}),
                              ("delivery", {"change": {**change, "pr_number": 7}}),
                              ("base", {"change": {**change, "base_branch": "release"}})):
            with self.subTest(changed=changed):
                self.assertEqual(rn.reviewed_gaps(PINS, {**REVIEWED, **changed}), [f"the {name} is not the one the owner reviewed"])
        self.assertEqual(len(rn.reviewed_gaps({}, REVIEWED)), 5, "missing evidence confirms nothing")

    def test_only_a_build_effect_may_be_a_build(self):
        self.assertEqual(rn.FIRST_ACTION, {"one_build": "build", "directed_build": "build", "amendment": "amendment",
                                           "none": "handoff"})
        body = (f"## Factonio Build Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `{WS}`\n- Unit: `u1`\n"
                "- Retry decision: `" + DECISION + "`\n"
                + rn.continuation_stamp_line("manual", f"feat/x@{'a' * 40}") + "\n## Unit\nx\n")
        card = {"id": "t_1", "body": body, "skills": '["factonio:build"]', "created_at": 1, "seq": 1}
        for effect, choice, want in (("one_build", "complete_fix", "queued"), ("directed_build", "spec_conflict", "queued"),
                                     ("amendment", "spec_conflict", "conflict"), ("none", "verification_problem", "conflict")):
            with self.subTest(effect):
                found = rn.existing_action([card], {**PINS, "effect": effect, "choice": choice}, DECISION, [])
                self.assertEqual((found.disposition, found.card_id), (want, "t_1"))
        for changed in ({"unit": None}, {"unit": "u2"}, {"workstream": "other"}, {"target": {**PINS["target"], "head_sha": "b" * 40}}):
            with self.subTest(changed=changed):
                self.assertEqual(rn.existing_action([card], {**PINS, **changed}, DECISION, []).disposition, "conflict")
        self.assertIsNone(rn.existing_action([card], PINS, "d_ffffffffffff", []))
        unstamped = {**card, "body": body.replace("- Retry continuation:", "- Note:")}
        self.assertEqual(rn.existing_action([unstamped], PINS, DECISION, []).reason, "other_action")
        verify = {**card, "skills": '["factonio:verify-code"]'}
        self.assertEqual(rn.existing_action([verify], PINS, DECISION, []).reason, "other_action")
        self.assertEqual(rn.existing_action([], PINS, "d_ffffffffffff", ["t_9"]).reason, "card_missing")

    def test_the_action_of_incomplete_pins_was_requested_by_hand(self):
        def card(phase: str) -> dict[str, Any]:
            return {"id": "t_1", "body": f"## C\n- Retry decision: `{DECISION}`\n", "skills": f'["factonio:{phase}"]',
                    "created_at": 1, "seq": 1}
        for effect, phase in (("one_build", "build"), ("directed_build", "build"), ("amendment", "define")):
            pins = {**PINS, "effect": effect, "gaps": ["the evidence changed"]}
            for made, want in ((phase, ("queued", rn.MANUAL_ACTION)), ("verify-code", ("conflict", "other_action"))):
                with self.subTest(effect=effect, made=made):
                    found = rn.existing_action([card(made)], pins, DECISION, [])
                    self.assertEqual((found.disposition, found.reason, found.card_id), (*want, "t_1"))
        self.assertIsNone(rn.existing_action([], {**PINS, "gaps": ["x"]}, DECISION, []))

    def test_only_a_route_that_failed_is_still_owed(self):
        queued, held = rn.Outcome("queued", "first_action", "d", card_id="t_1"), rn.Outcome("held", "paused", "d")
        for outcome, routing in ((queued, "recorded"), (queued, "none proven"), (queued, "missed"), (queued, None), (held, "failed")):
            self.assertEqual(rn.routed(outcome, routing, 1), outcome)
        owed = [rn.routed(queued, "failed", n) for n in (rn.ESCALATE_AFTER - 1, rn.ESCALATE_AFTER)]
        self.assertEqual([(o.disposition, o.reason, o.responsible, rn.result_of(o), rn.schedule(o, 1, 0.0)) for o in owed],
                         [("queued", rn.ROUTE_RETRYING, "Factonio", rn.RESULTS["queued"], rn.RETRY_BASE_S),
                          ("queued", rn.ROUTE_ESCALATED, rn.PM, "escalated", rn.ESCALATED_RECHECK_S)])
        self.assertEqual([rn.result_of(rn.Outcome(d, "r", "d")) for d in rn.RESULTS], list(rn.RESULTS.values()))
        self.assertEqual({d for d in rn.RESULTS if rn.replaces_escalation(rn.Outcome(d, "r", "d"))},
                         {"queued", "handoff", "escalated"})

    def test_a_stamp_is_read_from_the_header_only(self):
        line = rn.continuation_stamp_line("automatic", "o/r#7@abc")
        self.assertEqual(rn.parse_continuation_stamp("## C\n" + line), ("automatic", "o/r#7@abc"))
        for body in ("## C\n\n## Unit\n" + line, "## C\n" + line + line, "## C\n" + line.replace("automatic", "owner"), None):
            self.assertIsNone(rn.parse_continuation_stamp(body))
        for label in ("a`b", "a\nb", ""):
            with self.assertRaises(ValueError):
                rn.continuation_stamp_line("manual", label)

    def test_transient_failures_back_off_then_reach_the_pm_and_holds_keep_their_cadence(self):
        waits = [rn.schedule(rn.failure("x", n), n, 0.0) for n in range(1, 7)]
        self.assertEqual(waits, [30.0, 60.0, 120.0, 240.0, 3600.0, 3600.0])
        self.assertEqual([rn.failure("x", n).responsible for n in (4, 5)], ["Factonio", rn.PM])
        for count in (1024, 1025, 10 ** 6):
            self.assertEqual(rn.schedule(rn.failure("x", count), count, 0.0), 3600.0, "an outage of any length")
            self.assertEqual(rn.schedule(rn.routed(rn.Outcome("queued", "r", "d"), "failed", count), count, 0.0), 3600.0)
        self.assertEqual([rn.outcome_card(rn.Outcome("queued", "r", "d", card_id=c).key) for c in (None, "t_1")], [None, "t_1"])
        self.assertIsNone(rn.outcome_card(""), "nothing was checked yet")
        self.assertEqual(rn.schedule(rn.Outcome("held", "paused", "d"), 0, 10.0), 70.0)
        for final in ("queued", "handoff", "stale", "unproven", "conflict"):
            self.assertIsNone(rn.schedule(rn.Outcome(final, "r", "d"), 0, 10.0))

    def test_the_target_counts_only_timely_independent_progress(self):
        queued, hit = rn.Outcome("queued", "r", "d"), lambda *a: rn.timely(*a)
        self.assertEqual([hit(queued, "automatic", s) for s in (0, 120.0, 120.001, -1.0, None)],
                         [True, True, False, False, False])
        self.assertEqual([hit(queued, o, 1.0) for o in ("manual", "unknown")], [False, False])
        self.assertEqual([hit(rn.Outcome(d, "r", "d"), "automatic", 1.0) for d in rn.RESULTS],
                         [d in ("queued", "held") for d in rn.RESULTS])

    def test_only_the_amendment_of_the_choice_settles_an_amendment(self):
        line = rn.continuation_stamp_line("automatic", f"feat/x@{'a' * 40}")

        def amendment(reason: str, decision: str = DECISION, stamps: str = line) -> dict[str, Any]:
            digest = "" if reason == "spec_conflict" else f"- Promise digest: `{'c' * 64}`\n"
            return {"id": "t_2", "skills": '["factonio:define"]', "created_at": 2, "seq": 2, "workstream": WS,
                    "body": f"## Factonio Define Card (amendment: {reason})\n- Repository: `{REPO}` (`/r`)\n"
                            f"- Workstream: `{WS}`\n- Unit: `u1`\n- Amendment: `{reason}`\n"
                            f"- Amendment for decision: `{decision}`\n{digest}{stamps}\n## Brief\nx\n"}
        for choice, reason in rn.AMENDMENT_REASON.items():
            pins = {**PINS, "effect": "amendment", "choice": choice}
            other = "spec_conflict" if reason == "approach" else "approach"
            for card, want in ((amendment(reason), "queued"), (amendment(other), "conflict"),
                               (amendment(reason, stamps=""), "conflict")):
                with self.subTest(choice=choice, want=want):
                    self.assertEqual(rn.existing_action([card], pins, DECISION, []).disposition, want)
            self.assertIsNone(rn.existing_action([amendment(reason, "d_ffffffffffff")], pins, DECISION, []))
            for effect, wrong in (("none", choice), ("amendment", "complete_fix")):
                self.assertEqual(rn.existing_action([amendment(reason)], {**pins, "effect": effect, "choice": wrong}, DECISION,
                                                    []).disposition, "conflict")

    def test_the_oldest_stamped_card_is_the_first_action(self):
        def stamped(cid: str, seq: int) -> dict[str, Any]:
            return {"id": cid, "body": f"## C\n- Retry decision: `{DECISION}`\n", "created_at": 5, "seq": seq}
        self.assertEqual(rn.first_action_card([stamped("t_new", 2), stamped("t_old", 1)], DECISION)["id"], "t_old")
        self.assertIsNone(rn.first_action_card([], DECISION))

    def test_the_texts_name_the_unit_the_delivery_and_what_verification_owes(self):
        hosted = {**PINS, "unit": None, "target": {**PINS["target"], "branch": None, "pr_number": 7}}
        self.assertEqual([rn.target_label(REPO, p["target"]) for p in (PINS, hosted)],
                         [f"feat/x@{'a' * 40}", f"{REPO}#7@{'a' * 40}"])
        self.assertEqual([rn.continued_unit(p) for p in (PINS, hosted)], ["Unit `u1`", "the Workstream's implicit Unit"])
        for text in (rn.first_action_brief(hosted, DECISION), rn.render_continuation(hosted, DECISION)):
            for needle in (DECISION, "t_b", f"{REPO}#7@{'a' * 40}"):
                self.assertIn(needle, text)
        pins = {**PINS, "findings": [{"id": "t_c#1"}], "receipts": ["d_m"]}
        full = rn.verification_handoff(pins, "  Re-run\n it ")
        self.assertEqual((full["affected_findings"], full["affected_receipts"], full["affected_round"], full["repair_needed"]),
                         ([{"id": "t_c#1"}], ["d_m"], "d_r", "Re-run it"))
        bare = rn.verification_handoff(PINS, None)
        self.assertEqual((bare["affected_findings"], bare["affected_receipts"], bare["repair_needed"]),
                         ([], [], "see the assessment Card"))

    def test_an_outcome_is_identified_by_its_disposition_reason_and_card(self):
        self.assertEqual([rn.Outcome("held", "paused", "d", card_id=c).key for c in (None, "t_1")],
                         ["held:paused:-", "held:paused:t_1"])
