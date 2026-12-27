"""The pure contract of a Retry decision's first action (`verification.retry_wake_notice`), without any I/O.

`tests.test_retry_limit` runs it: that suite is the module's mutation target. The stores, Git and process cases are
`tests.test_retry_continuation`'s.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_findings_ledger import REPO, WS  # its import puts src/ on the path
from factonio.foundation.retry_decision import DECIDE_AGAIN, Ended, archived_build, decide_again, decided_before, governing_rows
from factonio.verification import retry_wake_notice as rn

DECISION = "d_0123456789ab"
PINS: dict[str, Any] = {
    "workstream": WS, "unit": "u1", "choice": "complete_fix", "gaps": [], "board": ["b", 1], "origin": ["d_s"],
    "repo": {"slug": "acme-svc", "repo": REPO, "path": "/r"}, "mode": "feature", "effect": "one_build",
    "assessment": {"card_id": "t_a", "run_id": 7}, "proof": "p", "reviewed": False, "owed": ["t_c#1", "t_d#1"],
    "accepted": {"body": "x", "outcome": {"outcome": "verification_problem", "recommendation": "  Re-run\n it "}}, "build": {"card_id": "t_b", "run_id": 3}, "round": "d_r", "evidence": "e",
    "target": {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": "a" * 40},
    "route": {"base_branch": "main", "seed_branch": "feat/x", "stack_parent_pr": None}, "integration": None, "spec": "absent"}
REVIEWED: dict[str, Any] = {
    "effect": "one_build", "mode": "feature", "build_card_id": "t_b", "build_run_id": 3, "reviewed_head_sha": "a" * 40,
    "change": {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": "c" * 40}}


ADMITTED = rn.admission(PINS, "t_1", "manual")


def judge(cards: Any, pins: Any = PINS, decision: str = DECISION, spawned: Any = (), section: str = "", admitted: Any = None,
          marked: Any = None) -> Any:
    """The outcome alone; ``marked`` ``None``: the assessment Card is gone, so only the rest of the history speaks."""
    return rn.committed_action(rn.History(cards, marked, spawned, admitted), pins, decision, [section])[0]


class TestActionOwedCore(unittest.TestCase):
    def test_a_missing_pin_is_unproven_and_a_changed_one_is_stale(self):
        self.assertEqual((rn.unproven(PINS), rn.continuation_step(PINS, PINS)), (None, None))
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "accepted", "proof", "build", "target", "route", "round",
                     "evidence", "spec", "workstream", "choice"):
            with self.subTest(missing=name):
                self.assertEqual(rn.unproven({**PINS, name: None}).disposition, "unproven")
        self.assertIn("board gone", rn.unproven({**PINS, "gaps": ["board gone"]}).detail)
        self.assertIsNone(rn.unproven({**PINS, "unit": None}), "the implicit Unit is no gap")
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "accepted", "proof", "build", "target", "route",
                     "integration", "round", "evidence", "spec"):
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

    def test_a_fact_that_was_never_pinned_did_not_change(self):
        partial = {k: v for k, v in PINS.items() if k not in ("target", "integration")}
        self.assertIsNone(rn.continuation_step(partial, PINS))
        self.assertEqual(rn.continuation_step({**PINS, "integration": None}, {**PINS, "integration": "b"}).disposition, "stale")

    def test_only_a_reviewed_decision_outlives_a_later_run_of_its_assessment(self):
        pins, later = {**PINS, "reviewed": True}, {**PINS, "assessment": {"card_id": "t_a", "run_id": 8}}
        self.assertTrue(rn.rerun_only(pins, later))
        for name, then, now in (("unreviewed", PINS, later), ("unchanged", pins, PINS), ("edited too", pins, {**later, "accepted": "x"}),
                                ("another Card", pins, {**PINS, "assessment": {"card_id": "t_z", "run_id": 8}}),
                                ("moved too", pins, {**later, "target": "x"}), ("gone", pins, {**PINS, "assessment": None})):
            with self.subTest(name):
                self.assertFalse(rn.rerun_only(then, now))

    def test_every_dead_end_names_a_way_that_exists(self):
        gap = {**PINS, "gaps": ["x"]}
        self.assertEqual(rn.way_on(PINS, ended=True), DECIDE_AGAIN)
        for pins, by_hand, again in ((PINS, True, True), (gap, False, True), ({**PINS, "reviewed": True}, True, False),
                                     ({**gap, "reviewed": True}, False, True)):
            text = rn.way_on(pins)
            self.assertEqual((text.startswith("restore"), DECIDE_AGAIN in text), (by_hand, again))
        self.assertEqual(rn.way_on(gap), DECIDE_AGAIN, "no repair makes an incomplete decision count")

    def test_an_archived_build_is_reconciled_and_never_run_or_assessed_again(self):
        gap, kept = {**PINS, "gaps": ["x"]}, decide_again("t_b")
        for pins, ended, want in ((gap, False, kept), ({**gap, "reviewed": True}, False, kept), (PINS, True, kept),
                                  (PINS, False, f"restore what was reviewed and request the action by hand; or {kept}"),
                                  ({**PINS, "reviewed": True}, False, "restore what was reviewed and request the action by hand")):
            self.assertEqual(rn.way_on(pins, ended=ended, archived="t_b"), want)
        said = decided_before(Ended("d_1", ("the round",)), "t_a", "t_b")
        for part in ("the round", "keep the archived Build Card t_b archived", "have the PM reconcile the delivery", "neither starts by itself"):
            self.assertIn(part, said)
        for never in (DECIDE_AGAIN, "Ready", "run the assessment"):
            self.assertNotIn(never, said + rn.way_on(PINS, archived="t_b"))
        cards = [{"id": "t_b", "status": "done"}, {"id": "t_c", "status": "archived"}]
        self.assertEqual([archived_build(Ended("d_1", (), None, b), cards) for b in ("t_b", "t_c", None)], [None, "t_c", None])

    def test_only_a_build_effect_may_be_a_build(self):
        self.assertEqual(rn.FIRST_ACTION, {"one_build": "build", "directed_build": "build", "amendment": "amendment",
                                           "none": "handoff"})
        body = (f"## Factonio Build Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `{WS}`\n- Unit: `u1`\n"
                "- Retry decision: `" + DECISION + "`\n- Mandatory findings: `t_d#1` `t_c#1`\n- Default branch: `main`\n"
                "- Seed branch: `feat/x`\n"
                + rn.continuation_stamp_line("manual", f"feat/x@{'a' * 40}") + "\n## Unit\nx\n\n## Fix Inventory\nfix it\n")
        card = {"id": "t_1", "body": body, "skills": '["factonio:build"]', "created_at": 1, "seq": 1,
                "branch_name": "svc/retry-" + DECISION[2:10]}
        for effect, choice, want in (("one_build", "complete_fix", "queued"), ("directed_build", "spec_conflict", "queued"),
                                     ("amendment", "spec_conflict", "conflict"), ("none", "verification_problem", "conflict")):
            with self.subTest(effect):
                found = judge([card], {**PINS, "effect": effect, "choice": choice}, DECISION, [], "", ADMITTED)
                self.assertEqual((found.disposition, found.card_id), (want, "t_1"))
        for changed in ({"unit": None}, {"unit": "u2"}, {"workstream": "other"}, {"target": {**PINS["target"], "head_sha": "b" * 40}}):
            with self.subTest(changed=changed):
                self.assertEqual(judge([card], {**PINS, **changed}, DECISION, []).disposition, "conflict")
        self.assertIsNone(judge([card], PINS, "d_ffffffffffff", []))

        def judged(made: dict[str, Any], pins: dict[str, Any] = PINS, section: str = "## Fix Inventory\nfix it\n") -> Any:
            return judge([made], pins, DECISION, [], section, {**rn.admission(pins, "t_1", "manual"), "observed_at": "t"})
        self.assertEqual(judged(card).reason, "first_action")
        for admitted in (None, {}, *({**ADMITTED, k: v} for k, v in (("card_id", "t_2"), ("origin", "automatic"), ("base_branch", "release"),
                                                                     ("delivery", f"feat/x@{'b' * 40}")))):
            with self.subTest(admitted=admitted):
                self.assertEqual(judge([card], PINS, DECISION, [], "", admitted, ["t_1"]).reason, "other_action")
        gap = judged(card, {**PINS, "gaps": ["spec.md was unreadable"]})
        self.assertEqual((gap.disposition, gap.reason, DECIDE_AGAIN in gap.release), ("conflict", "other_action", True))
        for old, new in (("Seed branch: `feat/x`", "Seed branch: `main`"), ("Default branch: `main`", "Default branch: `other`"),
                         ("`t_d#1` `t_c#1`", "`t_d#1`"), ("`t_d#1` `t_c#1`", "`t_d#1` `t_d#1`"), ("fix it", "fix other"),
                         ("- Unit: `u1`", "- Unit: `u1`\n- Unit: `u1`")):
            with self.subTest(damaged=new):
                self.assertEqual(judged({**card, "body": body.replace(old, new)}).reason, "other_action")
        self.assertEqual(judged({**card, "branch_name": "svc/retry-other"}).reason, "other_action")
        hosted = {**PINS, "target": {**PINS["target"], "pr_number": 7, "branch": None}, "route": {**PINS["route"], "seed_branch": None}}
        change = {**card, "body": body.replace("- Seed branch: `feat/x`\n", "").replace("`feat/x@", f"`{REPO}#7@")}
        self.assertEqual(judged(change, hosted).reason, "first_action")
        self.assertEqual(judged({**change, "branch_name": None}, hosted).reason, "other_action", "it starts at the reviewed commit too")
        none_owed = {**card, "body": body.replace("- Mandatory findings: `t_d#1` `t_c#1`\n", "")}
        self.assertEqual([judged(none_owed, {**PINS, "owed": []}).reason, judged(none_owed).reason], ["first_action", "other_action"])
        bound = {**card, "body": body.replace("- Seed", "- Integration base branch: `integ` (local; fork `me/svc`)\n- Seed")}
        self.assertEqual([judged(bound, {**PINS, "route": {**PINS["route"], "base_branch": b}}).reason for b in ("integ", "main")],
                         ["first_action", "other_action"])
        erased = {**card, "body": body.replace("- Retry decision:", "- Earlier decision:")}
        self.assertEqual(judged(erased).reason, "other_action", "its admission outlives its text")
        for known in ({"idempotency_key": rn.first_action_key(DECISION)},
                      {"idempotency_key": f"spawn-amendment:{WS}:u1:{DECISION}"}):
            self.assertEqual(judged({**erased, **known}).reason, "other_action", "its key outlives its text")
            for spawned, marked in (([], ["t_1"]), (["t_1"], [])):  # each record alone, without the Card's text or admission
                self.assertEqual(judge([{**erased, **known}], spawned=spawned, marked=marked).reason, "other_action")
        self.assertEqual(judge([erased], PINS, DECISION, ["t_1"]).reason, "other_action")
        self.assertEqual(judge([card], PINS, DECISION, ["t_1", "t_9"]).card_id, "t_9", "one of them is lost")
        for effect, found, want in (("directed_build", judged(card), True), ("amendment", judged(card), True),
                                    ("one_build", judged(card), False), ("directed_build", judged(erased, PINS), False),
                                    ("directed_build", judge([card]), False), ("amendment", judge([card]), False)):
            self.assertIs(rn.allows_later_build(found, {**PINS, "effect": effect}), want)
        self.assertEqual(judge([card], PINS, DECISION, [], "", ADMITTED).reason, "first_action")
        unstamped = {**card, "body": body.replace("- Retry continuation:", "- Note:")}
        self.assertEqual(judge([unstamped], PINS, DECISION, [], "", ADMITTED).reason, "other_action")
        verify = {**card, "skills": '["factonio:verify-code"]'}
        self.assertEqual(judge([verify], PINS, DECISION, [], "", ADMITTED).reason, "other_action")
        self.assertEqual(judge([], PINS, "d_ffffffffffff", ["t_9"]).reason, "card_missing")
        for cards, marked, want in (([], [], None), ([], ["t_1"], "card_missing"), ([], None, "card_missing"), ([card], ["t_1"], "first_action"),
                                    ([card], [], "other_action"), ([card], ["t_1", "t_9"], "card_missing")):
            with self.subTest("only the board tells a rollback from a deleted Card", cards=len(cards), marked=marked):
                self.assertEqual(getattr(judge(cards, admitted=ADMITTED, marked=marked), "reason", None), want)

    def test_a_delivery_is_the_reviewed_one_only_at_its_whole_identity(self):
        local, sha = PINS["target"], "a" * 40
        hosted, now = {**local, "pr_number": 7, "branch": None}, rn.LiveDelivery
        for target, live, says in ((local, now(sha, "main"), None), (hosted, now(sha, "main"), None), (local, now("b" * 40, "main"), "moved off"),
                                   (local, now(None, "main"), "now: missing"), (local, now(sha, None), "base branch of the reviewed delivery is missing"),
                                   (hosted, now("b" * 40, "main"), "no longer at its reviewed head and base"), (hosted, now(sha, "release"), "on release"),
                                   (hosted, now(sha, "main", "merged"), "not open")):
            with self.subTest(live=live):
                drift = rn.observed_drift({**PINS, "target": target}, live)
                self.assertEqual(drift is None, says is None)
                if drift:
                    self.assertTrue(says in drift["detail"] and sha in drift["detail"], drift)
                    self.assertEqual((drift["reviewed"], drift["observed"]), ({"head_sha": sha, "base_branch": "main"}, live._asdict()))
        self.assertIsNone(rn.observed_drift(PINS, None)["observed"], "a delivery nobody could read is not called unchanged")

    def test_only_another_round_is_called_a_newer_one(self):
        for other, says in (("d_s", "a newer Verify round exists"), (None, "no recorded round proves the delivery any more")):
            self.assertEqual(rn.pin_changes(PINS, {**PINS, "round": other}), [says])

    def test_an_incomplete_decision_and_one_whose_assessment_ran_again_govern_nothing(self):
        gap, blank = {**PINS, "gaps": ["x"]}, {k: v for k, v in PINS.items() if k != "assessment"}
        for schema in (1, 2):
            for name, pins, run, ended in (("complete", PINS, 7, None), ("unpinned", None, 8, None), ("incomplete", gap, 7, ("x",)),
                                           ("no assessment", blank, 7, ("no recorded assessment",)), ("re-run", PINS, 8, () if schema == 1 else None)):
                with self.subTest(name, schema=schema):
                    row = {"id": "d_1", "evidence": {"schema": schema, "assessment_card_id": "t_a"}}
                    kept, stopped = governing_rows([row], {} if pins is None else {"d_1": pins}, lambda _, run=run: run, rn.pin_gaps)
                    self.assertEqual((kept, stopped), ([row], {}) if ended is None else (
                        [], {"t_a": Ended("d_1", ended, None, pins["build"]["card_id"])}))
        self.assertEqual(decided_before(None, "t_a"), "")
        for ended, says in ((Ended("d_1"), "ran again after it"), (Ended("d_1", ("the round",)), "(the round), which no later repair completes")):
            for part in (says, DECIDE_AGAIN, "d_1"):
                self.assertIn(part, decided_before(ended, "t_a"))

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
        for ended in (rn.Outcome("stale", "r", "d"), rn.Outcome("conflict", "r", "d", card_id="t_1")):
            again = rn.retired(ended.key)
            self.assertEqual((again and again.key, again and again.card_id), (ended.key, ended.card_id))
        for open_key in ("", "held:paused:-", "retrying:transient:-", "escalated:transient:-", "queued:first_action:t_1"):
            self.assertIsNone(rn.retired(open_key))
        self.assertEqual(rn.schedule(rn.Outcome("held", "paused", "d"), 0, 10.0), 70.0)
        for final in ("queued", "handoff", "stale", "unproven", "conflict"):
            self.assertIsNone(rn.schedule(rn.Outcome(final, "r", "d"), 0, 10.0))

    def test_the_target_counts_only_timely_independent_progress(self):
        queued, hit = rn.Outcome("queued", "r", "d"), lambda *a: rn.timely(*a)
        self.assertEqual([hit(queued, "automatic", s) for s in (0, 120.0, 120.001, -1.0, None)],
                         [True, True, False, False, False])
        self.assertEqual([hit(queued, o, 1.0) for o in ("manual", "unknown")], [False, False])
        self.assertFalse(hit(rn.Outcome("held", "r", "d", eligible=False), "automatic", 1.0))
        self.assertEqual([hit(rn.Outcome(d, "r", "d"), "automatic", 1.0) for d in rn.RESULTS],
                         [d in ("queued", "held") for d in rn.RESULTS])

    def test_a_card_second_is_read_as_late_as_it_can_be_and_disputed_clocks_prove_nothing(self):
        for recorded, now, created, observed, want in (
                (10.5, 13.25, None, None, 2.75), (10.5, 10.5, None, None, 0.0), (10.5, 10.4, None, None, None),
                (10.5, 200.0, 129.0, 129.2, 119.5), (10.5, 200.0, 130.0, 130.1, 120.5), (10.5, 10.75, 10.0, 10.6, 0.25),
                (10.5, 200.0, 9.0, 12.0, None), (10.0, 200.0, 9.0, 12.0, None), (10.5, 20.0, 21.0, 19.0, None), (10.5, 20.0, 20.0, 20.0, 9.5),
                (10.5, 200.0, 100.0, 131.5, 121.0), (10.5, 200.0, 100.0, None, None), (10.5, 200.0, 100.0, 9.5, None),
                (10.5, 200.0, 100.0, 201.0, None)):
            with self.subTest(recorded=recorded, now=now, created=created, observed=observed):
                self.assertEqual(rn.elapsed(recorded, now, created, observed), want)

    def test_only_the_active_run_of_a_running_card_is_running(self):
        card, run = {"status": "running", "current_run_id": 4}, {"id": 4, "started_at": 5, "ended_at": None}
        self.assertTrue(rn.is_running(card, run))
        for changed, other in (({"status": "ready"}, {}), ({"current_run_id": 3}, {}), ({"current_run_id": None}, {"id": None}),
                               ({}, {"started_at": None}), ({}, {"ended_at": 6})):
            with self.subTest(card=changed, run=other):
                self.assertFalse(rn.is_running({**card, **changed}, {**run, **other}))
        self.assertFalse(rn.is_running({**card, "current_run_id": None}, {}))

    def test_only_the_amendment_of_the_choice_settles_an_amendment(self):
        line = rn.continuation_stamp_line("automatic", f"feat/x@{'a' * 40}")

        def amendment(reason: str, decision: str = DECISION, stamps: str = line, change: str = "a") -> dict[str, Any]:
            digest = "" if reason == "spec_conflict" else f"- Promise digest: `{'c' * 64}`\n"
            return {"id": "t_2", "skills": '["factonio:define"]', "created_at": 2, "seq": 2, "workstream": WS,
                    "body": f"## Factonio Define Card (amendment: {reason})\n- Repository: `{REPO}` (`/r`)\n"
                            f"- Workstream: `{WS}`\n- Unit: `u1`\n- Amendment: `{reason}`\n"
                            f"- Amendment for decision: `{decision}`\n{digest}{stamps}"
                            f"- Current Change: `feat/x@{change * 40}`\n\n## Brief\nx\n"}
        for choice, reason in rn.AMENDMENT_REASON.items():
            pins = {**PINS, "effect": "amendment", "choice": choice}
            other = "spec_conflict" if reason == "approach" else "approach"
            for card, want in ((amendment(reason), "queued"), (amendment(other), "conflict"),
                               (amendment(reason, change="b"), "conflict"),
                               (amendment(reason, stamps=""), "conflict")):
                with self.subTest(choice=choice, want=want):
                    admitted = rn.admission(pins, "t_2", "automatic")
                    self.assertEqual(judge([card], pins, DECISION, [], "", admitted).disposition, want)
            self.assertIsNone(judge([amendment(reason, "d_ffffffffffff")], pins, DECISION, []))
            for effect, wrong in (("none", choice), ("amendment", "complete_fix")):
                self.assertEqual(judge([amendment(reason)], {**pins, "effect": effect, "choice": wrong}, DECISION,
                                                    []).disposition, "conflict")

    def test_the_oldest_stamped_card_is_the_first_action(self):
        def stamped(cid: str, seq: int) -> dict[str, Any]:
            return {"id": cid, "body": f"## C\n- Retry decision: `{DECISION}`\n", "created_at": 5, "seq": seq}
        self.assertEqual(judge([stamped("t_new", 2), stamped("t_old", 1)]).card_id, "t_old", "in one second, by board order")
        self.assertIsNone(judge([], marked=[]))

    def test_the_texts_name_the_unit_the_delivery_and_what_verification_owes(self):
        hosted = {**PINS, "unit": None, "target": {**PINS["target"], "branch": None, "pr_number": 7}}
        self.assertEqual([rn.target_label(REPO, p["target"]) for p in (PINS, hosted)],
                         [f"feat/x@{'a' * 40}", f"{REPO}#7@{'a' * 40}"])
        self.assertEqual([rn.change_label(REPO, p["target"]) for p in (PINS, hosted)], [f"`feat/x@{'a' * 40}`", f"`{REPO}#7`"])
        self.assertEqual([rn.continued_unit(p) for p in (PINS, hosted)], ["Unit `u1`", "the Workstream's implicit Unit"])
        for text in (rn.first_action_brief(hosted, DECISION), rn.render_continuation(hosted, DECISION)):
            for needle in (DECISION, "t_b", f"{REPO}#7@{'a' * 40}"):
                self.assertIn(needle, text)
        pins = {**PINS, "findings": [{"id": "t_c#1"}], "receipts": ["d_m"]}
        full = rn.verification_handoff(pins)
        self.assertEqual((full["affected_findings"], full["affected_receipts"], full["affected_round"], full["repair_needed"]),
                         ([{"id": "t_c#1"}], ["d_m"], "d_r", "Re-run it"))
        self.assertIsNone(full["assessment_context"])
        for said, context in (({"outcome": "complete_fix", "recommendation": "Change the code"},
                               {"outcome": "complete_fix", "recommendation": "Change the code"}),
                              ({"outcome": "verification_problem", "recommendation": None}, None)):
            bare = rn.verification_handoff({**PINS, "accepted": {"outcome": said}})
            self.assertEqual((bare["affected_findings"], bare["affected_receipts"], bare["assessment_context"]), ([], [], context))
            self.assertTrue(bare["repair_needed"].startswith("correct the verification evidence"), bare)

    def test_an_outcome_is_identified_by_its_disposition_reason_and_card(self):
        self.assertEqual([rn.Outcome("held", "paused", "d", card_id=c).key for c in (None, "t_1")],
                         ["held:paused:-", "held:paused:t_1"])
