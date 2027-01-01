"""The owner changes their mind about a plan that is in force, also where plans do not wait. Written by the reviewer: do not edit.

`S4`, `R31` and `R14` of `docs/PROMISES.md`. Nobody is asked anything: the owner starts it, on the Workstream's page or in their own
terminal, and says what should be different.
"""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import REVIEWERS, Offer, Work, World, world
from tests.test_plan_record import GOAL, OTHER, PlanCase, tamper

NOTE = "Make it nine."


class ChangeCase(PlanCase):
    def in_force(self, *, waits: bool = False) -> tuple[World, Work]:
        """A plan that governs: adopted at once, or approved by the owner."""
        w, j = self.planned(waits=waits)
        if waits:
            self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
            w.tick()
        return w, j

    def change(self, w: World, j: Work) -> Offer:
        return w.offers(j.id, "plan in force")["change"]

    def pressed(self, w: World, offer: Offer, note: str = NOTE) -> int:
        """The status of a press, where the reason is not one the driver knows by name."""
        return w.press(offer.action, note=note)[0]

    def typed(self, w: World, j: Work, note: str = NOTE) -> dict[str, Any]:
        return w.owner_types("plan", "change", w.name, j.id, "--note", note)

    def decided(self, j: Work) -> list[ledger.Event]:
        return [e for e in self.events(j, "decision.made") if e.data["option"] == "change_plan"]

    def asked_define(self, w: World, j: Work) -> None:
        """Exactly one Define Card has the owner's words, and nothing starts from the older plan."""
        w.tick()
        self.assertEqual(j.roles().count("define"), 2)
        self.assertIn(NOTE, j.last("define").body)
        [made] = self.decided(j)
        self.assertEqual((made.actor, made.data["note"]), ("owner", NOTE))
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertEqual(w.offers(j.id, "plan in force"), {}, "it was said once; the newer plan is being written")


class TestTheOwnerChangesTheirMind(ChangeCase):
    def test_on_the_page_or_in_the_terminal_whether_plans_wait_or_not(self) -> None:
        for waits in (False, True):
            for where in ("desktop", "terminal"):
                with self.subTest(waits=waits, where=where):
                    w, j = self.in_force(waits=waits)
                    self.assertEqual(w.waiting(), [], "an offer is not a question")
                    if where == "desktop":
                        self.assertTrue(self.change(w, j).press(NOTE).taken)
                    else:
                        self.assertEqual(self.typed(w, j)["exit"], 0)
                    self.asked_define(w, j)
                    self.assertTrue(j.define(9, goal=OTHER)["ok"])
                    w.tick()
                    if waits:
                        self.assertFalse(j.spawn_build(unit="value").get("ok"), "the newer plan waits, as every plan does here")
                        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
                    self.assertTrue(j.spawn_build(unit="value")["ok"])
                    self.assertIn(OTHER, j.reads("build"))
                    self.assertNotIn(GOAL, j.reads("build"))

    def test_after_something_was_built_the_work_is_kept_and_reviewed_against_the_newer_plan(self) -> None:
        w, j = self.in_force()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        self.assertTrue(self.change(w, j).press(NOTE).taken)
        self.asked_define(w, j)
        self.assertFalse(j.verify(unit="value").get("ok"), "a review waits for the newer plan")
        self.assertTrue(j.define(9, goal=OTHER)["ok"])
        self.assertTrue(j.verify(unit="value")["ok"])
        for role in REVIEWERS:
            self.assertIn(OTHER, j.reads(role), role)

    def test_define_hears_it_at_once_although_a_build_is_open(self) -> None:
        """The kept plan is what the Build reads, so nothing has to finish first."""
        w, j = self.in_force()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(self.change(w, j).press(NOTE).taken)
        w.tick()
        self.assertEqual(j.roles().count("define"), 2)
        self.assertTrue(j.build()["ok"], "it finishes what it has")
        self.assertIn(GOAL, j.reads("build"))
        self.asked_define(w, j)

    def test_an_agent_lands_nothing_until_the_newer_plan_is_in_force_and_the_owner_still_can(self) -> None:
        for who in ("agent", "owner"):
            with self.subTest(who=who):
                w: World = self.enterContext(world(hosted=True, merge_policy="auto", publish_policy="auto"))
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertTrue(j.build(opens_pr=True)["ok"])
                j.review(unit="value")
                self.assertTrue(self.change(w, j).press(NOTE).taken)
                w.tick()
                if who == "owner":
                    self.assertTrue(j.land()["merged"])
                    continue
                for named in ({}, {"workstream": ""}):  # leaving out the name does not help
                    said = j.agent("land", **named)
                    self.assertFalse(said.get("merged"), said)
                    self.assertRegex(str(said.get("error")), r"newer plan")
                self.assertTrue(j.define(9, goal=OTHER)["ok"])
                w.tick()

    def test_it_needs_a_note(self) -> None:
        w, j = self.in_force()
        self.assertEqual(self.change(w, j).press().why, "needs a note")
        self.assertNotEqual(w.owner_types("plan", "change", w.name, j.id)["exit"], 0)
        self.assertEqual(self.decided(j), [])
        self.assertEqual(j.roles().count("define"), 1)

    def test_a_note_that_names_a_hidden_scenario_is_refused(self) -> None:
        w, j = self.in_force()
        self.assertIn(self.pressed(w, self.change(w, j), "See holdout/value.md."), (400, 409, 422))
        self.assertNotEqual(self.typed(w, j, "See holdout/value.md.")["exit"], 0)
        self.assertEqual(self.decided(j), [])

    def test_nobody_else_can_do_it(self) -> None:
        w, j = self.in_force()
        for answer in (w.agent_types("plan", "change", w.name, j.id, "--note", NOTE), w.owner("plan", "change", w.name, j.id, "--note", NOTE)):
            self.assertNotEqual(answer["exit"], 0, answer)
            self.assertIn("owner", str(answer.get("error")).lower())
        self.assertEqual(self.decided(j), [])
        self.assertEqual(j.roles().count("define"), 1)


class TestItHoldsWhenThingsGoWrong(ChangeCase):
    def test_pressed_twice_it_is_one_request(self) -> None:
        w, j = self.in_force()
        offer = self.change(w, j)
        (code, first), (again, second) = (w.press(offer.action, note=NOTE) for _ in range(2))
        self.assertLess(max(code, again), 300, "the owner is told that it was recorded, both times")
        self.assertEqual(first["decision_id"], second["decision_id"])
        self.asked_define(w, j)
        self.assertEqual(self.pressed(w, offer, "Make it ten."), 409, "a different request is not swallowed as a repeat")
        self.assertEqual(len(self.decided(j)), 1)

    def test_a_button_for_an_older_plan_changes_nothing(self) -> None:
        w, j = self.in_force()
        offer = self.change(w, j)
        j.replan(9, OTHER)
        w.tick()
        defines = j.roles().count("define")
        self.assertEqual(offer.press(NOTE).why, "terms moved")
        w.tick()
        self.assertEqual((self.decided(j), j.roles().count("define")), ([], defines))
        self.assertTrue(self.change(w, j).press(NOTE).taken, "the plan that is in force now can be changed")

    def test_two_workers_never_write_one_draft(self) -> None:
        """The work was started twice, and the worker of the older plan has not stopped yet."""
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        older = j.last("define").id
        w.claim(older)
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to two.", mode="feature", title="Set value")["ok"])
        self.assertTrue(j.define()["ok"])
        w.tick()
        self.assertTrue(self.change(w, j).press(NOTE).taken)
        w.tick()
        self.assertEqual(j.roles().count("define"), 2, "it waits for the worker that still writes there")
        tamper(older, "archived")
        w.tick()
        self.assertEqual(j.roles().count("define"), 3)
        self.assertIn(NOTE, j.last("define").body)

    def test_a_crash_after_it_was_recorded_delivers_it_once(self) -> None:
        w, j = self.in_force()
        real = ledger.append

        def once_recorded(stream: str, *args: Any, **kw: Any) -> Any:
            if self.decided(j):
                raise ledger.LedgerUnavailable("The process is gone.")
            return real(stream, *args, **kw)

        offer = self.change(w, j)
        with mock.patch.object(ledger, "append", once_recorded):
            self.pressed(w, offer)
        self.assertEqual(len(self.decided(j)), 1)
        for _ in range(3):
            w.tick()
        self.asked_define(w, j)

    def test_what_cannot_be_recorded_did_not_happen(self) -> None:
        w, j = self.in_force()
        offer = self.change(w, j)
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertGreaterEqual(self.pressed(w, offer), 500)
        w.tick()
        self.assertEqual((self.decided(j), j.roles().count("define")), ([], 1))
        self.built_as_planned(j)

    def test_while_paused_it_is_recorded_and_delivered_on_resume(self) -> None:
        w, j = self.in_force()
        self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
        self.assertEqual(self.typed(w, j)["exit"], 0)
        w.tick()
        self.assertEqual(j.roles().count("define"), 1)
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        self.asked_define(w, j)

    def test_it_is_offered_only_for_a_plan_in_force(self) -> None:
        w, j = self.planned(waits=True)
        self.assertEqual(w.offers(j.id, "plan in force"), {}, "a plan that waits is sent back by answering its question")
        self.assertNotEqual(self.typed(w, j)["exit"], 0)
        self.assertEqual(self.decided(j), [])
        w, j = self.in_force()
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
        self.assertEqual(w.offers(j.id, "plan in force"), {}, "a newer plan is being written")
        quick = w.start(title="Small fix")
        self.assertEqual(w.offers(quick.id, "plan in force"), {}, "it has no plan")
        self.assertNotEqual(self.typed(w, quick)["exit"], 0)

    def test_finished_work_is_not_planned_again(self) -> None:
        w, j = self.in_force()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        self.assertTrue(j.verify(unit="value")["ok"])
        for role in REVIEWERS:
            self.assertTrue(j.report(role)["ok"])
        self.assertTrue(j.land()["merged"])
        self.assertTrue(w.owner_types("done", j.id)["done"])
        self.assertEqual(w.offers(j.id, "plan in force"), {})
        self.assertNotEqual(self.typed(w, j)["exit"], 0)
        self.assertEqual(self.decided(j), [])


if __name__ == "__main__":
    unittest.main()
