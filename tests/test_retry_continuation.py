"""Unit `retry-continuation` (#849): a recorded Retry-limit decision starts its one first action without a chat.

The pure contract, then the production drain on real disposable stores, a real Git checkout and fresh processes, starting
from a decision that is already committed (`tests._retry_world`). It performs no owner action and removes no worker guard;
the recorders and the registered host tick are `tests.test_retry_continuation_owner`'s.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
import unittest
from functools import partial
from typing import Any, Optional
from unittest import mock

from tests import _retry_world as world
from tests._env import isolated_hermes_home, worker_origin
from tests._harness_fixtures import _git
from tests._repo_fixtures import _set_repo_field
from tests._retry_world import BRANCH, SESSION, WHY, drain_in_new_process, observations, retry_world, rows, trail
from tests.test_findings_ledger import REPO, WS
from factonio.orchestrator import retry_continuation as rc  # the imports above put src/ on the path
from factonio.trail import retry_continuations as rq
from factonio.verification import retry_wake_notice as rn

PINS: dict[str, Any] = {
    "workstream": WS, "unit": "u1", "choice": "complete_fix", "gaps": [], "board": ["b", 1], "origin": ["d_s"],
    "repo": {"slug": "acme-svc", "repo": REPO, "path": "/r"}, "mode": "feature", "effect": "one_build",
    "assessment": {"card_id": "t_a", "run_id": 7}, "build": {"card_id": "t_b", "run_id": 3}, "round": "d_r", "evidence": "e",
    "target": {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": "a" * 40},
    "route": {"base_branch": "main", "seed_branch": "feat/x", "stack_parent_pr": None}, "integration": None}
FINDINGS = "SELECT body, session_id, status FROM tasks WHERE id = ?"


class TestContinuationCore(unittest.TestCase):
    def test_a_missing_pin_is_unproven_and_a_changed_one_is_stale(self):
        self.assertEqual((rn.unproven(PINS), rn.continuation_step(PINS, PINS)), (None, None))
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "build", "target", "route", "round", "evidence",
                     "workstream", "choice"):
            with self.subTest(missing=name):
                self.assertEqual(rn.unproven({**PINS, name: None}).disposition, "unproven")
        self.assertIn("board gone", rn.unproven({**PINS, "gaps": ["board gone"]}).detail)
        self.assertIsNone(rn.unproven({**PINS, "unit": None}), "the implicit Unit is no gap")
        for name in ("board", "origin", "repo", "mode", "effect", "assessment", "build", "target", "route", "integration",
                     "round", "evidence"):
            with self.subTest(changed=name):
                step = rn.continuation_step(PINS, {**PINS, name: "other"})
                self.assertEqual((step.disposition, rn.schedule(step, 0, 1.0)), ("stale", None))

    def test_only_a_build_effect_may_be_a_build(self):
        self.assertEqual(rn.FIRST_ACTION, {"one_build": "build", "directed_build": "build", "amendment": "amendment",
                                           "none": "handoff"})
        body = (f"## Factonio Build Card\n- Repository: `{REPO}` (`/r`)\n- Workstream: `{WS}`\n- Unit: `u1`\n"
                "- Retry decision: `d_0123456789ab`\n"
                + rn.continuation_stamp_line("manual", f"feat/x@{'a' * 40}") + "\n## Unit\nx\n")
        card = {"id": "t_1", "body": body, "skills": '["factonio:build"]', "created_at": 1, "seq": 1}
        for effect, choice, want in (("one_build", "complete_fix", "queued"), ("directed_build", "spec_conflict", "queued"),
                                     ("amendment", "spec_conflict", "conflict"), ("none", "verification_problem", "conflict")):
            with self.subTest(effect):
                found = rn.existing_action([card], {**PINS, "effect": effect, "choice": choice}, "d_0123456789ab", [])
                self.assertEqual((found.disposition, found.card_id), (want, "t_1"))
        for changed in ({"unit": None}, {"unit": "u2"}, {"workstream": "other"}, {"target": {**PINS["target"], "head_sha": "b" * 40}}):
            with self.subTest(changed=changed):
                self.assertEqual(rn.existing_action([card], {**PINS, **changed}, "d_0123456789ab", []).disposition, "conflict")
        self.assertIsNone(rn.existing_action([card], PINS, "d_ffffffffffff", []))
        self.assertEqual(rn.existing_action([], PINS, "d_ffffffffffff", ["t_9"]).reason, "card_missing")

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
        self.assertEqual(rn.schedule(rn.Outcome("held", "paused", "d"), 0, 10.0), 70.0)
        for final in ("queued", "handoff", "stale", "unproven", "conflict"):
            self.assertIsNone(rn.schedule(rn.Outcome(final, "r", "d"), 0, 10.0))

    def test_the_target_counts_only_timely_independent_progress(self):
        queued, hit = rn.Outcome("queued", "r", "d"), lambda *a: rn.timely(*a)
        self.assertEqual([hit(queued, "automatic", s) for s in (0, 120.0, 120.001, -1.0, None)],
                         [True, True, False, False, False])
        self.assertEqual([hit(queued, o, 1.0) for o in ("manual", "unknown")], [False, False])
        self.assertEqual([hit(rn.Outcome(d, "r", "d"), "automatic", 1.0) for d in rn.RESULTS],
                         [d in ("queued", "held", "handoff") for d in rn.RESULTS])


class WorldCase(unittest.TestCase):
    def assert_one_action(self, w: world.RetryWorld, before: set[str]) -> dict[str, Any]:
        """Exactly one Card followed the decision, and further checks in this and a new process change nothing."""
        new = w.cards() - before
        self.assertEqual(len(new), 1, new)
        state = (w.branches(), len(observations(w.decision_id)), rows("SELECT * FROM kanban_notify_subs"))
        w.make_due()
        self.assertEqual((rc.drain(None), drain_in_new_process()), ([], []))
        self.assertEqual((w.cards() - before, w.branches(), len(observations(w.decision_id)),
                          rows("SELECT * FROM kanban_notify_subs")), (new, *state))
        return {"id": min(new), **rows(FINDINGS, min(new))[0]}

    def last(self, w: world.RetryWorld) -> dict[str, Any]:
        return observations(w.decision_id)[-1]["evidence"]


class TestFirstAction(WorldCase):
    def test_every_choice_starts_exactly_its_own_first_action_after_a_restart(self):
        for kwargs, phase, needles in (
            ({}, "build", ("## Fix Inventory", "re-read a on every request")),
            ({"unit": None, "mode": "quick", "choice": "different_approach"}, "build", ("## Owner Direction", WHY)),
            ({"mode": "quick", "choice": "spec_conflict"}, "build", ("## Owner Direction", WHY)),
            ({"choice": "different_approach"}, "define", ("- Amendment: `approach`", "- Promise digest:")),
            ({"unit": None, "choice": "spec_conflict"}, "define", ("- Amendment: `spec_conflict`",)),
        ):
            with self.subTest(**kwargs), retry_world(**kwargs) as w:
                before, tips = w.cards(), w.branches()
                w.commit()
                self.assertEqual((w.cards(), observations(w.decision_id)), (before, []), "recording starts nothing")
                self.assertEqual(drain_in_new_process(), ["queued"])
                card = self.assert_one_action(w, before)
                header = card["body"].split("\n## ", 1)[0]
                self.assertIn(f"## Factonio {phase.title()} Card", header)
                self.assertEqual(f"- Unit: `{w.unit}`" in header, w.unit is not None)
                self.assertIn(f"- Retry continuation: `automatic` of `{BRANCH}@{w.head}`\n", header)
                self.assertIn(w.decision_id, header)
                for needle in needles:
                    self.assertIn(needle, card["body"])
                new = {k: v for k, v in w.branches().items() if k not in tips}
                self.assertEqual(list(new.values()), [w.head] if phase == "build" else [], "from the reviewed tip")
                seen = self.last(w)
                self.assertEqual((seen["disposition"], seen["origin"], seen["within_target"], seen["action"]["card_id"],
                                  seen["action"]["status"], seen["action"]["running"], seen["reviewed_delivery"]),
                                 ("queued", "automatic", True, card["id"], "ready", False, f"{BRANCH}@{w.head}"))

    def test_a_verification_problem_is_one_pm_handoff_and_never_a_card(self):
        with retry_world(unit=None, choice="verification_problem") as w:
            before, tips = w.cards(), w.branches()
            w.commit()
            self.assertEqual(drain_in_new_process(), ["handoff"])
            w.make_due()
            self.assertEqual((rc.drain(None), w.cards(), w.branches()), ([], before, tips))
            (row,) = observations(w.decision_id)
            hand = row["evidence"]["handoff"]
            self.assertEqual((row["card_id"], row["result"], hand["addressed_to"]), (w.assessment_id, "needs_input", rn.PM))
            self.assertEqual((len(hand["affected_findings"]), hand["repair_needed"]), (2, "Re-run the check with a cold cache"))
            self.assertIn(f"Verify `{BRANCH}@{w.head}` again", hand["recheck"])

    def test_a_hosted_change_is_continued_only_while_it_is_open_at_its_reviewed_head_and_base(self):
        moved = ({"head_sha": "d" * 40}, {"baseRefName": "release"}, {"state": "CLOSED"})
        for fields in ({}, *moved):
            with self.subTest(fields=fields), retry_world(hosted=True) as w:
                before, tips = w.cards(), w.branches()
                w.commit()
                w.publish(**fields)
                out = rc.drain(None)
                self.assertEqual(w.branches(), tips, "a Change is updated, never replaced by a branch")
                if fields:
                    self.assertEqual(([o.reason for o in out], w.cards()), (["delivery_moved"], before))
                    continue
                self.assertEqual([o.disposition for o in out], ["queued"])
                (new,) = w.cards() - before
                body = rows(FINDINGS, new)[0]["body"]
                self.assertIn(f"- Retry continuation: `automatic` of `{REPO}#7@{w.head}`\n", body)
                self.assertNotIn("gh pr create", body)

    def test_completion_reports_go_only_to_the_proven_driver(self):
        for driver, routed in (("local", True), ("tui", True), ("none", False), ("ambiguous", False)):
            with self.subTest(driver), retry_world(driver=driver) as w, \
                    mock.patch.dict("os.environ", {"HERMES_SESSION_CHAT_ID": "somebody-else"}):
                before = w.cards()
                w.commit()
                self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                (new,) = w.cards() - before
                subs = rows("SELECT platform, chat_id FROM kanban_notify_subs WHERE task_id = ?", new)
                self.assertEqual(subs, [{"platform": driver, "chat_id": SESSION}] if routed else [])
                self.assertEqual(rows(FINDINGS, new)[0]["session_id"], SESSION if routed else None)
                self.assertEqual(self.last(w)["action"]["completion_routing"], "recorded" if routed else "none proven")


class TestInterruptionAndOverlap(WorldCase):
    def test_a_crash_after_any_step_is_recovered_without_a_second_action(self):
        for step, cards, branches in (("claim", 0, 0), ("seed", 0, 1), ("card", 1, 1)):
            with self.subTest(step), retry_world() as w:
                before, tips = w.cards(), w.branches()
                w.commit()
                drain_in_new_process(crash_after=step)
                self.assertEqual((len(w.cards() - before), len(w.branches()) - len(tips), observations(w.decision_id)),
                                 (cards, branches, []))
                self.assertEqual(drain_in_new_process(), [], "the interrupted claim is leased")
                w.make_due()
                self.assertEqual(drain_in_new_process(), ["queued"])
                self.assertEqual(len(w.branches()) - len(tips), 1)
                seen, (made,) = self.last(w), w.cards() - before
                self.assertEqual((seen["origin"], seen["action"]["completion_routing"]), ("automatic", "recorded"))
                self.assertEqual(rows("SELECT chat_id FROM kanban_notify_subs WHERE task_id = ?", made), [{"chat_id": SESSION}])
                self.assertEqual(w.charged(), 2, "its one Build is one more charged Retry")
                self.assert_one_action(w, before)

    def manual(self, w: world.RetryWorld, key: Optional[str] = None) -> dict[str, Any]:
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import spawn_amendment

        if w.choice != "complete_fix":
            return spawn_amendment(REPO, WS, w.unit, "approach", "By hand")
        return spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit, idempotency_key=key)

    def test_a_manual_request_first_is_the_first_action_even_archived(self):
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        for choice in ("complete_fix", "different_approach"):
            for archived in (False, True):
                with self.subTest(choice=choice, archived=archived), retry_world(choice=choice) as w:
                    before = w.cards()
                    w.commit()
                    made = self.manual(w, "my-key")["task_id"]
                    self.assertIn(f"- Retry continuation: `manual` of `{BRANCH}@{w.head}`\n", rows(FINDINGS, made)[0]["body"])
                    if archived:
                        with connect_closing() as conn:
                            self.assertTrue(kanban_db.archive_task(conn, made))
                    self.assertEqual(drain_in_new_process(), ["queued"])
                    seen = self.last(w)
                    self.assertEqual((seen["action"]["card_id"], seen["origin"], seen["within_target"]), (made, "manual", False))
                    self.assert_one_action(w, before)

    def test_a_manual_request_after_the_automatic_action_gets_no_second_one(self):
        for choice in ("complete_fix", "different_approach"):
            with self.subTest(choice), retry_world(choice=choice) as w:
                before = w.cards()
                w.commit()
                rc.drain(None)
                (made,) = w.cards() - before
                with contextlib.suppress(ValueError):
                    out = self.manual(w, "late-key")
                    self.assertEqual((out["task_id"], out["replayed"]), (made, True))
                self.assertEqual(w.cards() - before, {made})

    def test_concurrent_drains_and_manual_requests_make_one_card(self):
        for choice in ("complete_fix", "different_approach"):
            with self.subTest(choice), retry_world(choice=choice) as w:
                before, tips, start = w.cards(), w.branches(), threading.Barrier(4)
                w.commit()
                item = rq.retry_continuation(w.decision_id)
                assert item is not None

                steps = [partial(rc.reconcile, item, None), partial(rc.reconcile, item, None),
                         partial(self.manual, w, "k1"), partial(self.manual, w, "k2")]
                threads = [threading.Thread(target=together, args=(start, s)) for s in steps]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(60)
                w.make_due()
                drain_in_new_process()
                self.assertEqual(len(w.cards() - before), 1)
                self.assertEqual(len(w.branches()) - len(tips), 1 if choice == "complete_fix" else 0)
                self.assertEqual(len([o for o in observations(w.decision_id) if o["result"] == "spawned"]), 1)

    def test_a_contradicting_manual_target_is_refused_and_leaves_the_action_owed(self):
        from factonio.orchestrator import spawn_build_card

        with retry_world() as w:
            _git(w.repo, "branch", "other", "main")
            before, tips = w.cards(), w.branches()
            w.commit()
            with self.assertRaisesRegex(ValueError, "seed_branch contradicts the delivery"):
                spawn_build_card(REPO, WS, "By hand", "Fix", unit="u1", seed_branch="other", base_branch="main")
            self.assertEqual((w.cards(), w.branches()), (before, tips))
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])

    def test_a_card_that_vanished_is_no_permission_to_repeat_it(self):
        with retry_world() as w:
            before = w.cards()
            w.commit()
            made = self.manual(w)["task_id"]
            world.edit("DELETE FROM tasks WHERE id = ?", made)
            self.assertEqual([(o.disposition, o.reason) for o in rc.drain(None)], [("conflict", "card_missing")])
            self.assertEqual((w.cards(), w.schedule()["due_at"]), (before, None))


class TestStaleAuthority(WorldCase):
    def assert_starts_nothing(self, w: world.RetryWorld, reason: str) -> dict[str, Any]:
        before, tips = w.cards(), w.branches()
        self.assertEqual([o.reason for o in rc.drain(None)], [reason])
        self.assertEqual((w.cards(), w.branches(), w.schedule()["due_at"]), (before, tips, None))
        self.assertIs(self.last(w)["within_target"], False)
        return self.last(w)

    def test_a_rerun_of_the_same_assessment_card_transfers_no_authority(self):
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        with retry_world() as w:
            w.commit()
            w.rerun()
            builds = w.builds()
            with self.assertRaises(RetryLimitReached):  # not by hand either
                spawn_build_card(REPO, WS, "By hand", "Fix", unit="u1")
            self.assertEqual(w.builds(), builds)
            self.assert_starts_nothing(w, "evidence_changed")

    def test_changed_deliveries_reviews_and_registrations_start_nothing(self):
        def rewind(w: world.RetryWorld) -> None:
            _git(w.repo, "branch", "-f", BRANCH, "main")

        def verified_again(w: world.RetryWorld) -> None:
            from factonio import trail as store

            store.log_decision("spawn_verify", workstream=WS, repo_slug="acme-svc", phase="verify", card_id=w.build_id,
                               result="spawned", evidence={"unit": "u1", "branch": BRANCH, "base_branch": "main",
                                                           "head_sha": w.head})

        def build_ran_again(w: world.RetryWorld) -> None:
            world._complete(w.build_id, {"repo": REPO, "branch": BRANCH, "base_branch": "main", "head_sha": w.head})

        cases = {
            "an advanced branch": (lambda w: w.advance("a = 9\n"), "delivery_moved"),
            "a rewound branch": (rewind, "delivery_moved"),
            "a missing branch": (lambda w: _git(w.repo, "branch", "-D", BRANCH), "delivery_moved"),
            "a newer round": (verified_again, "evidence_changed"),
            "a newer Build run on the same head": (build_ran_again, "evidence_changed"),
            "an edited assessment": (lambda w: world.edit("UPDATE tasks SET body = body || 'x' WHERE id = ?", w.assessment_id),
                                     "evidence_changed"),
            "another registered Repository": (lambda w: _set_repo_field("acme-svc", repo="acme/other"), "repository_changed"),
            "another mode": (lambda w: world._mode("quick"), "evidence_changed"),
        }
        for name, (change, reason) in cases.items():
            with self.subTest(name), retry_world() as w:
                w.commit()
                change(w)
                self.assert_starts_nothing(w, reason)

    def test_evidence_that_changes_while_recording_is_never_pinned_in_place_of_what_was_accepted(self):
        with retry_world() as w:
            w.commit(before_append=w.rerun)
            self.assertIn("changed while the decision was recorded", self.assert_starts_nothing(w, "missing_proof") and
                          observations(w.decision_id)[-1]["why"])

    def test_a_board_drains_only_its_own_decisions(self):
        with retry_world() as w:
            w.commit()
            self.assertIsNone(rq.claim("/another/kanban.db", time.time(), 1.0))
            self.assertFalse(rq.due_now("/another/kanban.db", time.time()))
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])


class TestWaitsAndFailures(WorldCase):
    def test_a_pause_is_a_visible_hold_and_its_release_starts_only_the_amendment(self):
        with retry_world(choice="different_approach") as w:
            w.commit()
            pause_id = w.pause()
            before = w.cards()
            self.assertEqual(drain_in_new_process(), ["held"])
            for _ in range(2):
                w.make_due()
                self.assertEqual([o.disposition for o in rc.drain(None)], ["held"])
            self.assertEqual((w.cards(), len(observations(w.decision_id))), (before, 1), "one row per transition")
            seen = self.last(w)
            self.assertEqual((seen["reason"], seen["responsible"], seen["within_target"]), ("paused", rn.OWNER, True))
            self.assertIn("resumes", seen["release"])
            self.assertGreater(seen["next_check_at"], time.time())
            w.resume(pause_id)
            w.make_due()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
            card = self.assert_one_action(w, before)
            self.assertIn("- Promise digest:", card["body"])
            self.assertEqual([o["evidence"]["disposition"] for o in observations(w.decision_id)], ["held", "queued"])

    def test_a_plan_that_waits_for_the_owner_is_a_hold(self):
        with retry_world() as w:
            w.commit()
            _set_repo_field("acme-svc", plan_approval="ask")
            before = w.cards()
            self.assertEqual([(o.disposition, o.reason, o.responsible) for o in rc.drain(None)],
                             [("held", "plan_approval", rn.OWNER)])
            self.assertEqual(w.cards(), before)

    def test_an_unreadable_forge_is_retried_escalated_once_and_recovers(self):
        with retry_world(hosted=True) as w:
            before, ok = w.cards(), dict(w.forge.views)
            w.commit()
            w.forge.views.clear()
            seen = []
            for _ in range(rn.ESCALATE_AFTER + 1):
                w.make_due()
                seen += [o.disposition for o in rc.drain(None)]
            self.assertEqual(seen, ["retrying"] * (rn.ESCALATE_AFTER - 1) + ["escalated"] * 2)
            self.assertEqual((w.cards(), [o["result"] for o in observations(w.decision_id)]), (before, ["retrying", "escalated"]))
            self.assertEqual((self.last(w)["responsible"], self.last(w)["within_target"]), (rn.PM, False))
            w.forge.views.update(ok)
            w.make_due()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
            self.assert_one_action(w, before)

    def test_one_failing_decision_never_keeps_the_others_from_their_turn(self):
        with retry_world() as w:
            w.commit()
            real, calls = rc.reconcile, []

            def first_fails(item: Any, board: Any) -> Any:
                calls.append(item.decision_id)
                if len(calls) == 1:
                    raise sqlite3.OperationalError("disk I/O error")
                return real(item, board)
            enroll_many(1)
            with mock.patch.object(rc, "reconcile", first_fails), self.assertLogs("factonio.retry_continuation", "WARNING"):
                rc.drain(None)
            self.assertEqual(len(set(calls)), 2)


def enroll_many(count: int, *, settled: bool = False, due_at: float = 1.0) -> list[str]:
    """``count`` more recorded decisions of the default board with incomplete evidence, as `log_decision_once` writes them."""
    import os

    from factonio import trail as store
    from factonio.foundation.store_kanban import resolve_kanban_db_path

    board, ids = os.path.realpath(resolve_kanban_db_path(None)), []
    for n in range(count):
        ids.append(store.new_decision_id())
        store.log_decision_once("retry_limit_decision", row_id=ids[-1], workstream=WS, card_id=f"t_{n}", actor="human", why="w",
                                existing=lambda conn: rq.enroll_on(conn, ids[-1], board, {"workstream": WS}, due_at))
    if settled:
        with contextlib.closing(sqlite3.connect(store.trail_db_path())) as conn, conn:
            conn.executemany("UPDATE retry_continuations SET due_at = NULL WHERE decision_id = ?", [(i,) for i in ids])
    return ids


class TestStoreAndIdleWork(unittest.TestCase):
    def test_the_schedule_and_its_decision_commit_or_roll_back_together(self):
        from factonio import trail as store

        def broken(conn: sqlite3.Connection) -> None:
            rq.enroll_on(conn, "d_0123456789ab", "/b", {}, 1.0)
            raise RuntimeError("power cut")

        with isolated_hermes_home(stores=True):
            (kept,) = enroll_many(1)
            with self.assertRaisesRegex(RuntimeError, "power cut"):
                store.log_decision_once("retry_limit_decision", existing=broken, row_id="d_0123456789ab", workstream=WS, why="w")
            self.assertEqual([r["decision_id"] for r in trail("SELECT decision_id FROM retry_continuations")], [kept])
            with contextlib.closing(sqlite3.connect(store.trail_db_path())) as conn:
                conn.execute("PRAGMA foreign_keys = ON")
                for sql in ("UPDATE retry_continuations SET pins_json = '{}'", "UPDATE retry_continuations SET board = 'x'",
                            "DELETE FROM retry_continuations"):
                    with self.assertRaises(sqlite3.IntegrityError):
                        conn.execute(sql)
                with self.assertRaises(sqlite3.IntegrityError), conn:  # a schedule without its decision
                    conn.execute("INSERT INTO retry_continuations(decision_id, board, pins_json) VALUES ('d_x', 'b', '{}')")

    def test_due_rows_take_turns_longest_due_first(self):
        import os

        with isolated_hermes_home(stores=True):
            late, early = enroll_many(1, due_at=5.0) + enroll_many(1, due_at=2.0)
            board = os.path.realpath(os.environ["HERMES_KANBAN_DB"])
            got = [rq.claim(board, 10.0 + n, 90.0) for n in range(3)]
            self.assertEqual([g and g.decision_id for g in got], [early, late, None])
            self.assertEqual(rq.claim(board, 101.0, 90.0).decision_id, early, "a lease that ended is due again")

    def test_a_batch_is_finite_and_the_next_one_continues(self):
        with isolated_hermes_home(stores=True):
            enroll_many(rc.BATCH + 2)
            self.assertEqual([len(rc.drain(None)) for _ in range(3)], [rc.BATCH, 2, 0])

    def test_an_idle_tick_is_one_indexed_read_whatever_the_history_holds(self):
        import os

        from factonio import trail as store

        with isolated_hermes_home(stores=True):
            self.assertEqual(idle_work(), idle_work_after(lambda: enroll_many(300, settled=True)))
            with contextlib.closing(sqlite3.connect(store.trail_db_path())) as conn:
                plan = conn.execute("EXPLAIN QUERY PLAN SELECT 1 FROM retry_continuations WHERE board = ? AND due_at <= ? LIMIT 1",
                                    (os.environ["HERMES_KANBAN_DB"], 1.0)).fetchall()
            self.assertIn("idx_retry_continuations_due", str(plan))

    def test_dry_runs_and_workers_drain_nothing(self):
        with isolated_hermes_home(stores=True):
            enroll_many(1)
            rc.on_dispatch_tick(dry_run=True, board=None)
            with worker_origin("workspace"):
                rc.on_dispatch_tick(dry_run=False, board=None)
                join_drain()
            self.assertEqual(trail("SELECT id FROM decisions WHERE decision = 'retry_continuation'"), [])

    def test_a_missing_or_older_trail_owes_nothing(self):
        with isolated_hermes_home(fresh=True):
            self.assertFalse(rq.due_now("/b", time.time()))
            self.assertIsNone(rq.retry_continuation("d_x"))


def together(start: threading.Barrier, step: Any) -> None:
    start.wait()
    with contextlib.suppress(ValueError, OSError):  # the loser of the race is refused
        step()


def join_drain() -> None:
    for t in [t for t in threading.enumerate() if t.name == rc.THREAD_NAME]:
        t.join(60)


def idle_work() -> dict[str, Any]:
    """What one tick without due work does: SQL statements, SQLite page reads, threads, processes and store bytes."""
    import os

    from factonio.trail import store, trail_db_path

    statements: list[str] = []
    real = store.query_trail_ro

    def traced(path: Any) -> sqlite3.Connection:
        conn = real(path)
        conn.set_trace_callback(statements.append)
        return conn
    files = (str(trail_db_path()), os.environ["HERMES_KANBAN_DB"])
    before, threads = [os.stat(f).st_mtime_ns for f in files], threading.active_count()
    with mock.patch.object(rq, "query_trail_ro", traced), mock.patch("subprocess.Popen", side_effect=AssertionError("a process")):
        rc.on_dispatch_tick(dry_run=False, board=None)
    return {"statements": len(statements), "threads": threading.active_count() - threads,
            "stores_written": [os.stat(f).st_mtime_ns for f in files] != before}


def idle_work_after(change: Any) -> dict[str, Any]:
    change()
    return idle_work()


if __name__ == "__main__":
    unittest.main()
