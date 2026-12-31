"""A Build is a record, not a Card. Written by the reviewer: do not edit.

`R8`, `R9`, `R28`, `R35` and `R36` of `docs/PROMISES.md`. That a Build was started, what it cost and what it handed over is recorded when
it happens. From then on nobody can change the count, the cost or the change it made by editing, moving or deleting a Card, or by
changing a report.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import REQUEST, Work, World, _host, world
from tests.test_limit_choice import LimitCase
from tests.test_plan_record import WAYS, tamper


def change_the_report(card_id: str, **fields: Any) -> None:
    """Somebody changes what a finished worker reported."""
    def change(kb: Any, conn: Any) -> None:
        with conn:
            for run, meta in conn.execute("SELECT id, metadata FROM task_runs WHERE task_id=?", (card_id,)).fetchall():
                conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (json.dumps({**json.loads(meta or "{}"), **fields}), run))
    _host(change)


class BuildCase(LimitCase):
    def planned(self, **settings: Any) -> tuple[World, Work]:
        w: World = self.enterContext(world(**settings))
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        return w, j

    def of(self, j: Work, kind: str) -> list[ledger.Event]:
        return [e for e in ledger.read(j.id) if e.type == kind]


class TestTheRecord(BuildCase):
    def test_a_build_is_recorded_when_it_starts_and_when_it_is_handed_over(self) -> None:
        w, j = self.planned(max_retries="1")
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        [started] = self.of(j, "attempt.started")
        self.assertEqual({k: started.data[k] for k in ("unit", "number", "charge")}, {"unit": "value", "number": 1, "charge": 0})
        self.assertEqual(self.of(j, "attempt.reported"), [])
        self.assertTrue(j.build(3)["ok"])
        [reported] = self.of(j, "attempt.reported")
        self.assertEqual({k: reported.data[k] for k in ("unit", "head", "branch")}, {"unit": "value", "head": j.head, "branch": j.branch})
        self.assertEqual((reported.actor, reported.cause), ("worker", started.id), "it says which Build it ends")
        j.review(code="reject")
        self.assertTrue(j.repair(4)["ok"])
        self.assertEqual([(e.data["number"], e.data["charge"]) for e in self.of(j, "attempt.started")], [(1, 0), (2, 1)])
        self.assertNotIn(str(w.home), str([e.data for e in ledger.read(j.id) if e.type.startswith("attempt")]), "no path of this machine")

    def test_a_published_build_is_known_by_its_pull_request(self) -> None:
        """Most real workers name no branch then: nobody asks them to."""
        w, j = self.planned(hosted=True, publish_policy="auto")
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(opens_pr=True)["ok"])
        [reported] = self.of(j, "attempt.reported")
        self.assertEqual({k: reported.data[k] for k in ("head", "branch", "change_id")}, {"head": j.head, "branch": None, "change_id": j.change})
        j.review(unit="value")
        self.assertTrue(j.land()["merged"])

    def test_work_that_was_fixed_elsewhere_ends_without_a_change(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        card = j.ready("build").id
        w.claim(card)
        done = w.work(card, metadata={"duplicate_of": "https://github.com/acme/app/pull/7", "fix_commit": "a" * 40, "pr_opened": False,
                                      "verified_at": f"origin/main {'b' * 40}", "changed_files": []})
        self.assertTrue(done.get("ok"), done)
        [reported] = self.of(j, "attempt.reported")
        self.assertEqual((reported.data["head"], reported.data["branch"]), (None, None))
        w.tick()
        self.assertNotEqual(j.shown()["status"], "done", "nothing of this Unit landed")

    def test_a_handoff_that_names_no_change_says_what_is_missing(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        card = j.ready("build").id
        w.claim(card)
        for report, missing in ((None, "head_sha"), ({}, "head_sha"), ({"branch": "x"}, "head_sha"), ({"head_sha": "a" * 40}, "branch"),
                                ({"head_sha": "a" * 40, "pr_number": 7, "published_pr": "https://github.com/acme/app/pull/8"}, "pull request")):
            with self.subTest(report=report):
                said = w.work(card, **({} if report is None else {"metadata": report}))
                self.assertFalse(said.get("ok"), said)
                self.assertIn(missing, str(said.get("error")))
                self.assertNotIn("NoneType", str(said.get("error")))
        self.assertEqual(self.of(j, "attempt.reported"), [])
        head, branch = (subprocess.run(["git", "-C", str(w.card(card).workspace_path), *ask], capture_output=True, text=True, check=True).stdout.strip()
                        for ask in (("rev-parse", "HEAD"), ("branch", "--show-current")))
        self.assertTrue(w.work(card, metadata={"head_sha": head, "branch": branch})["ok"], "it can still hand over")

    def test_a_quick_change_is_recorded_too(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        self.assertTrue(j.build()["ok"])
        [started], [reported] = self.of(j, "attempt.started"), self.of(j, "attempt.reported")
        self.assertEqual((started.data["number"], started.data["charge"], reported.data["head"]), (1, 0, j.head))

    def test_quick_work_asked_for_twice_starts_once_and_never_pretends_to_start(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        first = j.last("build").id

        def again() -> dict[str, Any]:
            return w.tool("factonio_start", repo=w.name, request=REQUEST, mode="quick", title="Set value")

        said = again()
        self.assertEqual((said["ok"], said["task_id"], said["replayed"]), (True, first, True))
        self.assertTrue(j.build()["ok"])
        j.review()
        self.assertTrue(j.land()["merged"])
        w.tick()
        said = again()
        self.assertFalse(said.get("ok"), "nothing starts, so it must not say that something did")
        self.assertIn(first, said["error"])
        self.assertEqual((j.roles().count("build"), len(self.of(j, "attempt.started"))), (1, 1))

    def test_a_worker_hands_over_only_its_own_card(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        card = j.ready("build").id
        w.claim(card)
        said = w.work(card, task_id=j.last("define").id, metadata={"head_sha": "a" * 40, "branch": "x"})
        self.assertFalse(said.get("ok"), said)
        self.assertEqual(self.of(j, "attempt.reported"), [])

    def test_what_cannot_be_recorded_does_not_start(self) -> None:
        w, j = self.planned()
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertNotIn("build", j.roles())
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_what_cannot_be_recorded_is_not_finished(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            refused = j.build()
        self.assertFalse(refused.get("ok"), refused)
        self.assertNotEqual(j.last("build").status, "done", "the worker still runs and can hand over again")
        self.assertEqual(self.of(j, "attempt.reported"), [])

    def test_what_was_handed_over_cannot_be_changed_afterwards(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        said = w.work(j.last("build").id, metadata={"head_sha": "b" * 40, "branch": j.branch})
        self.assertFalse(said.get("ok"), said)
        [reported] = self.of(j, "attempt.reported")
        self.assertEqual(reported.data["head"], j.head)

    def test_nothing_else_starts_until_it_is_known_whether_a_build_did(self) -> None:
        w, j = self.planned(max_retries="3")
        append = ledger.append

        def lose_the_receipt(stream: str, decide: Any, **more: Any) -> Any:
            def checked(events: list[ledger.Event]) -> list[ledger.New]:
                new = list(decide(events))
                if any(n.type == "action.settled" for n in new):
                    raise ledger.LedgerUnavailable("The process is gone.")
                return new
            return append(stream, checked, **more)

        with mock.patch.object(ledger, "append", lose_the_receipt):
            self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertEqual(j.roles().count("build"), 1, "it did start, and nobody knows yet")
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertEqual((j.roles().count("build"), len(self.of(j, "attempt.started"))), (1, 1))
        w.tick()
        self.assertTrue(j.build()["ok"])
        self.assertEqual([e.data["charge"] for e in self.of(j, "attempt.started")], [0])

    def test_a_crash_before_the_card_exists_costs_nothing_and_starts_it_once(self) -> None:
        from hermes_cli import kanban_db as kb

        w, j = self.planned()
        with mock.patch.object(kb, "create_task", side_effect=OSError("The process is gone.")):
            self.assertFalse(j.spawn_build(unit="value").get("ok"))
        for _ in range(3):
            w.tick()
        if "build" not in j.roles():
            self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertEqual(j.roles().count("build"), 1)
        self.assertTrue(j.build()["ok"])
        self.assertEqual([e.data["charge"] for e in self.of(j, "attempt.started") if e.id == self.of(j, "attempt.reported")[0].cause], [0])
        self.assertTrue(j.verify(unit="value")["ok"])


class TestWhatHappensAfterwardsChangesNothing(BuildCase):
    def test_the_limit_holds_whatever_happens_to_the_cards(self) -> None:
        for which in (0, 1):
            for how in WAYS:
                with self.subTest(build=which + 1, how=how):
                    w, j = self.at_limit("feature")
                    tamper(j.cards("build")[which].id, how)
                    w.tick()
                    builds = len(self.of(j, "attempt.started"))
                    self.assertFalse(j.spawn_build(unit="value").get("ok"), "both allowed Builds were used")
                    self.assertEqual(len(self.of(j, "attempt.started")), builds)
                    self.assertIn((j.id, "limit"), w.waiting())

    def test_a_result_that_changes_later_does_not_change_the_cost(self) -> None:
        """One of two reviewers rejected, so the repair cost a Retry. Then the report is made a pass, and the other way round."""
        for before, after in (("reject", "pass"), ("pass", "reject")):
            with self.subTest(before=before, after=after):
                w, j = self.planned(max_retries="3")
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertTrue(j.build(3)["ok"])
                j.review(code=before)
                reviewer = j.last("verify:code").id
                again = j.repair(4) if before == "reject" else j.spawn_build(unit="value")
                self.assertTrue(again.get("ok"), again)
                cost = [e.data["charge"] for e in self.of(j, "attempt.started")]
                self.assertEqual(cost, [0, int(before == "reject")])
                shown = j.shown()["units"][0]["retry"]
                change_the_report(reviewer, verdict=after)
                w.tick()
                self.assertEqual(j.shown()["units"][0]["retry"], shown, "the owner sees the same count")

    def test_a_changed_report_does_not_move_the_review_to_another_commit(self) -> None:
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        change_the_report(j.last("build").id, head_sha="b" * 40, branch="somebody/else")
        [reported] = self.of(j, "attempt.reported")
        self.assertEqual((reported.data["head"], reported.data["branch"]), (j.head, j.branch))
        self.assertTrue(j.verify(unit="value")["ok"])

    def test_a_paused_change_stays_paused_whatever_happens_to_the_cards(self) -> None:
        """Landing finds the Workstream of a pull request. It may not depend on a Card, or a pause does not hold."""
        for how in ("untouched", *WAYS):
            with self.subTest(how=how):
                w, j = self.planned(hosted=True, merge_policy="auto", publish_policy="auto")
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertTrue(j.build(opens_pr=True)["ok"])
                j.review(unit="value")
                self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
                if how != "untouched":
                    for card in [*j.cards("build"), *j.cards("verify:code"), *j.cards("verify:behavior")]:
                        tamper(card.id, how)
                said = j.agent("land", workstream="")
                self.assertFalse(said.get("merged"), said)
                assert w.forge is not None
                self.assertEqual(w.forge.did("pr", "merge"), 0)

    def test_a_plan_that_has_landed_is_not_asked_about(self) -> None:
        """The owner makes plans wait. Work that is on the main branch already has nothing left to approve."""
        w, j = self.planned()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        j.review(unit="value")
        self.assertTrue(j.land()["merged"])
        w.tick()
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        w.tick()
        w.tick()
        self.assertEqual(w.waiting(), [])


if __name__ == "__main__":
    unittest.main()
