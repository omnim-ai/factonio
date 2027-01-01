"""The plan is a record, not a Card and not a file. Written by the reviewer: do not edit.

`S3`, `R14`, `R31`, `R32`, `R35` and `R36` of `docs/PROMISES.md`. What Define finished is recorded when it hands off. From then on
nobody can change which plan governs by editing, moving or deleting a Card, or by editing the documents made from it.
"""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import REVIEWERS, Work, World, _host, world

GOAL = "app.VALUE is 2."
OTHER = "app.VALUE is 9."
WAYS = ("edited", "reassigned", "archived", "deleted")


def tamper(card_id: str, how: str) -> None:
    """What a person or a clean-up can do to a finished Card in Hermes."""

    def change(kb: Any, conn: Any) -> None:
        if how == "archived":
            assert kb.archive_task(conn, card_id)
        elif how == "deleted":
            assert kb.delete_task(conn, card_id)
        else:
            column, value = ("body", "Nothing to see here.") if how == "edited" else ("assignee", "somebody-else")
            with conn:
                conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, card_id))

    _host(change)


class PlanCase(unittest.TestCase):
    maxDiff = 4000

    def planned(self, *, waits: bool = False) -> tuple[World, Work]:
        """A finished plan; ``waits``: for the owner."""
        w: World = self.enterContext(world())
        if waits:
            self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        return w, j

    def events(self, j: Work, *kinds: str) -> list[ledger.Event]:
        return [e for e in ledger.read(j.id) if e.type in kinds]

    def built_as_planned(self, j: Work) -> None:
        """The Build and its reviewers are given exactly what was recorded."""
        made = j.spawn_build(unit="value")
        self.assertTrue(made.get("ok"), made)
        self.assertTrue(j.build()["ok"])
        asked = j.verify(unit="value")
        self.assertTrue(asked.get("ok"), asked)
        for role in ("build", *REVIEWERS):
            self.assertIn(GOAL, j.reads(role), role)
            self.assertNotIn(OTHER, j.reads(role), role)


class TestTheRecord(PlanCase):
    def test_a_finished_plan_is_recorded_with_what_it_promises(self) -> None:
        w, j = self.planned()
        [plan] = self.events(j, "plan.submitted")
        self.assertEqual(plan.actor, "worker")
        self.assertIn("value", str(plan.data["units"]))
        self.assertIn(GOAL, str(plan.data["criteria"]))
        [governs] = self.events(j, "plan.adopted")
        self.assertEqual((governs.actor, governs.data["version"]), ("system", plan.data["version"]), "no owner approved it")
        self.assertGreater(governs.seq, plan.seq)
        self.assertNotIn(str(w.home), str([plan.data, governs.data]), "no path of this machine")

    def test_where_plans_wait_it_governs_from_the_owners_answer_on(self) -> None:
        w, j = self.planned(waits=True)
        [plan] = self.events(j, "plan.submitted")
        self.assertEqual(self.events(j, "plan.adopted"), [])
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        [answer] = self.events(j, "decision.made")
        [governs] = self.events(j, "plan.adopted")
        self.assertEqual((governs.cause, governs.data["version"]), (answer.id, plan.data["version"]))
        self.built_as_planned(j)

    def test_a_plan_that_cannot_be_recorded_is_not_finished(self) -> None:
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The disk is full.")):
            self.assertFalse(j.define().get("ok"))
        self.assertNotEqual(j.last("define").status, "done")
        self.assertEqual(self.events(j, "plan.submitted", "plan.adopted"), [])
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertTrue(w.work(j.last("define").id, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})["ok"])
        self.built_as_planned(j)

    def test_a_handoff_that_hermes_did_not_take_is_recorded_once(self) -> None:
        """The record is written first. The worker hands off again, and that is the same plan."""
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        with mock.patch("hermes_cli.kanban_db.complete_task", side_effect=OSError("The board is locked.")):
            self.assertFalse(j.define().get("ok"))
        self.assertNotEqual(j.last("define").status, "done")
        self.assertTrue(w.work(j.last("define").id, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})["ok"])
        self.assertEqual((len(self.events(j, "plan.submitted")), len(self.events(j, "plan.adopted"))), (1, 1))
        self.built_as_planned(j)


class TestNothingElseIsThePlan(PlanCase):
    def test_what_happens_to_the_card_afterwards_changes_nothing(self) -> None:
        for waits in (False, True):
            for how in ("edited", "reassigned", "deleted"):  # archiving the only Card closes the Workstream
                with self.subTest(waits=waits, how=how):
                    w, j = self.planned(waits=waits)
                    tamper(j.last("define").id, how)
                    w.tick()
                    if waits:
                        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
                    self.built_as_planned(j)

    def test_a_document_edited_by_hand_is_not_the_plan(self) -> None:
        """The documents are made from the record. The owner approves what was recorded, and that is what gets built."""
        for waits in (False, True):
            with self.subTest(waits=waits):
                w, j = self.planned(waits=waits)
                shown = w.offers(j.id, "plan")["approve"] if waits else None
                j.edit_plan(GOAL, OTHER)
                w.tick()
                if shown:
                    self.assertTrue(shown.press().taken, "it is still the plan that was shown")
                self.built_as_planned(j)
                self.assertEqual(len(self.events(j, "plan.submitted")), 1)

    def test_once_a_newer_plan_is_wanted_the_older_one_never_comes_back(self) -> None:
        for how in WAYS:
            with self.subTest(how=how):
                w, j = self.planned(waits=True)
                old = w.offers(j.id, "plan")
                self.assertTrue(old["send back"].press("Say what happens at zero.").taken)
                w.tick()
                self.assertEqual(j.roles(), ["define", "define"])
                tamper(j.last("define").id, how)
                w.tick()
                self.assertFalse(j.spawn_build(unit="value").get("ok"), "the plan that was sent back is built")
                self.assertFalse(old["approve"].press().taken)
                self.assertNotIn("approve", w.offers(j.id, "plan"))
                self.assertEqual(self.events(j, "plan.adopted"), [])

    def test_the_newer_plan_governs_once_it_is_finished(self) -> None:
        w, j = self.planned(waits=True)
        self.assertTrue(w.offers(j.id, "plan")["send back"].press("Make it nine.").taken)
        w.tick()
        self.assertTrue(j.define(9, goal=OTHER)["ok"])
        w.tick()
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        first, second = self.events(j, "plan.submitted")
        self.assertNotEqual(first.data["version"], second.data["version"])
        self.assertEqual([e.data["version"] for e in self.events(j, "plan.adopted")], [second.data["version"]])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertIn(OTHER, j.reads("build"))
        self.assertNotIn(GOAL, j.reads("build"))


if __name__ == "__main__":
    unittest.main()
