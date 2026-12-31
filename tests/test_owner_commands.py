"""Pause, resume and policies: whoever does it is who the record names. Written by the reviewer: do not edit.

`S10`, `S12`, `S16`, `R13`, `R25` and `R33` of `docs/PROMISES.md`. Stopping work is safe for anyone. Undoing a stop and changing what Factonio may
do is the owner's alone.
"""

from __future__ import annotations

import contextlib
import json
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.verification import decision_host
from tests._promise_world import Work, World, world


class TestTheOwnersOtherChoices(unittest.TestCase):
    maxDiff = 4000

    def reviewed(self) -> tuple[World, Work]:
        w: World = self.enterContext(world())
        j = w.start()
        self.assertTrue(j.build()["ok"])
        j.review()
        return w, j

    kept = 0

    def history(self, w: World) -> list[ledger.Event]:
        return [e for e in ledger.read(f"repo:{w.slug}") if e.type == "decision.made" and e.actor == "owner"]

    def changes(self, w: World) -> int:
        """What the owner decided about this Repository since the last look."""
        return len(self.history(w)) - self.kept

    def refused(self, answer: dict[str, Any]) -> None:
        self.assertNotEqual(answer["exit"], 0, answer)
        self.assertIn("owner", str(answer.get("error")).lower())

    def test_an_agent_can_stop_work_and_only_the_owner_starts_it_again(self) -> None:
        w, j = self.reviewed()
        self.assertTrue(w.agent_types("pause", j.id)["paused"], "stopping is always safe")
        self.refused(w.agent_types("resume", j.id))
        self.assertFalse(j.land().get("merged"))
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        self.assertTrue(j.land()["merged"])
        who = [e.actor for e in ledger.read(j.id) if "pause" in json.dumps([e.type, e.data])]
        self.assertTrue(who)
        self.assertNotIn("owner", who[:1], "an agent's pause is not recorded as the owner's")

    def test_only_the_owner_changes_a_policy(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        for argv in (("plan", "policy", w.name, "--set", "ask"), ("update", w.name, "--merge-policy", "auto"), ("update", w.name, "--publish-policy", "auto"),
                     ("specialists", "set", w.name, "security", "--name", "Security", "--role", "required", "--brief", "Look for secrets.", "--confirm")):
            with self.subTest(argv=argv):
                before = w.owner("list")
                self.refused(w.agent_types(*argv))
                self.refused(w.owner(*argv))
                self.assertEqual(w.owner("list"), before, "nothing changed")
                self.assertEqual(self.changes(w), 0)
                self.assertEqual(w.owner_types(*argv)["exit"], 0)
                self.assertEqual(self.changes(w), 1, "the record says that the owner changed it")
                self.kept = len(self.history(w))

    def test_the_same_setting_again_is_no_new_decision(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        for _ in range(2):
            self.assertEqual(w.owner_types("update", w.name, "--merge-policy", "auto")["exit"], 0)
        self.assertEqual(self.changes(w), 1)

    def test_a_setting_that_could_not_be_recorded_is_not_changed(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        before = w.owner("list")
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertNotEqual(w.owner_types("update", w.name, "--merge-policy", "auto")["exit"], 0)
        self.assertEqual(w.owner("list"), before)
        self.assertEqual(w.owner_types("update", w.name, "--merge-policy", "auto")["exit"], 0)
        self.assertEqual(self.changes(w), 1)

    def test_plans_and_reviewers_that_could_not_be_recorded_are_not_changed(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        for argv in (("plan", "policy", w.name, "--set", "ask"),
                     ("specialists", "set", w.name, "security", "--name", "Security", "--role", "required", "--brief", "Look for secrets.", "--confirm")):
            with self.subTest(argv=argv):
                before = w.owner("list")
                with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
                    self.assertNotEqual(w.owner_types(*argv)["exit"], 0)
                self.assertEqual(w.owner("list"), before)
                self.assertEqual(w.owner_types(*argv)["exit"], 0)
                self.assertNotEqual(w.owner("list"), before)

    def test_whoever_marks_work_done_is_who_the_record_names(self) -> None:
        script = decision_host.Caller(surface="cli", worker=False, automation=(), interactive=False)
        for who, does in (("owner", lambda w, j: w.owner_types("done", j.id)), ("orchestrator", lambda w, j: w.agent_types("done", j.id)),
                          ("orchestrator", lambda w, j: w.tool("factonio_mark_done", workstream=j.id)), ("system", lambda w, j: w.owner("done", j.id))):
            with self.subTest(who=who):
                w: World = self.enterContext(world())
                j = w.start(mode="feature")
                self.assertTrue(j.define(units=("value", "other"))["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertTrue(j.build()["ok"])
                j.review(unit="value")
                self.assertTrue(j.land()["merged"])
                self.assertNotEqual(j.shown()["status"], "done", "a Unit is left, and nobody has to build it")
                with mock.patch("factonio.runtime.decision_host.cli_caller", return_value=script) if who == "system" else contextlib.nullcontext():
                    self.assertTrue(does(w, j)["done"])
                self.assertEqual([e.actor for e in ledger.read(j.id) if e.data.get("kind") == "done"], [who])
                self.assertEqual(j.shown()["status"], "done")

    def test_work_that_is_said_to_be_paused_is_paused_and_a_failed_record_says_so(self) -> None:
        w, j = self.reviewed()
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            said = w.owner_types("pause", j.id)
        self.assertEqual(bool(said.get("paused")), not j.land().get("merged"), "never one without the other")

    def test_something_that_cannot_finish_is_told(self) -> None:
        """A publish that only this machine holds up: after an hour the owner reads it where everything else waits."""
        w: World = self.enterContext(world(hosted=True))
        j = w.start()
        j.build()
        j.review()
        assert w.forge is not None
        w.forge.set(down=True)
        j.publish()
        w.tick()
        self.assertNotIn("stuck", [about for _, about in w.waiting()], "a short outage bothers nobody")
        with w.later(hours=2):
            w.tick()
            self.assertIn("stuck", [about for _, about in w.waiting()])
            self.assertTrue(any("publish" in json.dumps(c).lower() for c in w.owner("doctor")["checks"] if not c["ok"]), "doctor names it")

    def test_a_pause_that_died_halfway_can_be_finished_and_taken_back(self) -> None:
        """The Cards are held and the process ends before the record. Nothing may start, and there must be a way out."""
        class Dies(BaseException):
            pass

        w, j = self.reviewed()
        with mock.patch.object(ledger, "append", side_effect=Dies), self.assertRaises(Dies):
            w.owner_types("pause", j.id)
        self.assertEqual([e for e in ledger.read(j.id) if e.data.get("kind") == "pause"], [])
        self.assertFalse(j.land().get("merged"))
        stuck = w.owner_types("resume", j.id)
        self.assertNotEqual(stuck["exit"], 0)
        self.assertIn(f"hermes factonio pause {j.id}", stuck["error"], "it says what to do")
        self.assertNotEqual(w.agent_types("pause", j.id)["exit"], 0, "only the owner repairs it")
        self.assertTrue(w.owner_types("pause", j.id)["paused"], "what it says works")
        self.assertEqual(j.shown()["paused"], True)
        self.assertEqual([e.actor for e in ledger.read(j.id) if e.data.get("kind") == "pause"], ["owner"])
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        self.assertTrue(j.land()["merged"])

    def test_what_a_pause_holds_is_not_stuck(self) -> None:
        """The owner stopped it. After they let it go on, it gets an hour like everything else."""
        w: World = self.enterContext(world(hosted=True))
        j = w.start()
        j.build()
        j.review()
        assert w.forge is not None
        w.forge.set(down=True)
        j.publish()
        self.assertTrue(w.agent_types("pause", j.id)["paused"])
        with w.later(hours=3):
            w.tick()
            self.assertNotIn("stuck", [about for _, about in w.waiting()])
            self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
            w.tick()
            self.assertNotIn("stuck", [about for _, about in w.waiting()])
        with w.later(hours=5):
            w.tick()
            self.assertIn("stuck", [about for _, about in w.waiting()])


if __name__ == "__main__":
    unittest.main()
