"""What a worker hands over that is neither a Build nor a review: a design, an assessment at the repair limit, the report of an
investigation. Written by the reviewer: do not edit.

`S5`, `S7`, `R17`, `R28` of `docs/PROMISES.md`. One result per assignment, by its own worker, for the work it was asked for. What was
handed over is what the owner answers and what the next worker gets.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.ledger.observations import handoff, investigation, observations
from tests._promise_world import Work, World, world
from tests._repo_fixtures import seed_mode
from tests.test_limit_choice import LimitCase
from tests.test_plan_choice import ChoiceCase


def results(j: Work, kind: str) -> list[ledger.Event]:
    return observations(ledger.read(j.id), kind)


class TestADesign(ChoiceCase):
    def drawn(self) -> tuple[World, Work, str, Path]:
        w, j = self.planned(plans="auto", has_ui=True)
        return (w, j, *j.start_design())

    def approved(self, w: World, j: Work) -> bool:
        offers = w.offers(j.id, "design")
        done = bool(offers) and self.pressed(w, offers["approve"]) == 201
        w.tick()
        return done

    def test_what_was_handed_over_is_what_is_approved_and_built(self) -> None:
        for name in ("DESIGN.md", "mockups/desktop.png"):
            for when in ("before the answer", "after it"):
                with self.subTest(changed=name, when=when):
                    w, j, card, folder = self.drawn()
                    self.assertTrue(j.hand_over_design(card, folder)["ok"])
                    file, was = folder / name, (folder / name).read_bytes()
                    if when == "after it":
                        self.assertTrue(self.approved(w, j))
                    file.write_bytes(was[:-1] + b"!")
                    if when == "before the answer":
                        self.assertFalse(self.approved(w, j))
                    refused = j.spawn_build(unit="value")
                    self.assertFalse(refused.get("ok"))
                    self.assertIn("changed after handoff. Start a new Design", refused["error"])
                    file.write_bytes(was)
                    w.tick()
                    self.assertTrue(when == "after it" or self.approved(w, j), "it is asked again")
                    self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_one_for_work_without_a_plan_is_shown_to_the_owner_too(self) -> None:
        """`design_approval` is `ask` unless the owner says otherwise. The question holds nothing up and ends with the work."""
        for answer, starts in ((None, 0), ("approve", 0), ("send back", 1)):
            with self.subTest(answer=answer):
                w: World = self.enterContext(world())
                j = w.start(mode="quick")
                self.assertTrue(j.hand_over_design(*j.start_design())["ok"])
                w.tick()
                self.assertEqual(w.waiting(), [(j.id, "design")])
                if answer:
                    self.assertEqual(self.pressed(w, w.offers(j.id, "design")[answer], "Make it blue." if answer == "send back" else ""), 201)
                    w.tick()
                    self.assertEqual(w.waiting(), [])
                self.assertEqual(len(j.cards("design")), 1 + starts)
                self.assertTrue(j.build(2)["ok"])
                if not starts:
                    j.review()
                    self.assertTrue(j.land()["merged"])
                    w.tick()
                    self.assertEqual(w.waiting(), [])

    def test_one_without_its_text_is_not_handed_over(self) -> None:
        for text in (None, "", " \n"):
            with self.subTest(text=text):
                _, j, card, folder = self.drawn()
                (folder / "DESIGN.md").unlink()
                if text is not None:
                    (folder / "DESIGN.md").write_text(text, encoding="utf-8")
                self.assertFalse(j.hand_over_design(card, folder).get("ok"))
                self.assertEqual(results(j, "design"), [])
                (folder / "DESIGN.md").write_text("# Screen\n", encoding="utf-8")
                self.assertTrue(j.hand_over_design(card, folder)["ok"], "its worker can put it right")

    def test_only_the_run_that_was_assigned_hands_it_over(self) -> None:
        w, j, card, folder = self.drawn()
        run = w.claim(card)
        with mock.patch.object(w, "claim", return_value=run + 1):
            self.assertFalse(j.hand_over_design(card, folder).get("ok"))
        self.assertEqual(results(j, "design"), [])
        self.assertTrue(j.hand_over_design(card, folder)["ok"])

    def test_one_whose_plan_was_replaced_meanwhile_ends_and_is_not_used(self) -> None:
        w, j, old, folder = self.drawn()
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
        self.assertTrue(j.define(9, goal="app.VALUE is 9.", has_ui=True)["ok"])
        self.assertTrue(j.hand_over_design(old, folder)["ok"])
        self.assertEqual(w.card(old).status, "done")
        w.tick()
        self.assertEqual(w.offers(j.id, "design"), {})
        refused = j.spawn_build(unit="value")
        self.assertFalse(refused.get("ok"))
        self.assertIn("Start a new Design", refused["error"])
        self.assertTrue(j.hand_over_design(*j.start_design())["ok"])
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_one_for_a_plan_or_a_repository_nobody_asked_for_is_refused(self) -> None:
        w, j, card, folder = self.drawn()
        self.assertTrue(j.hand_over_design(card, folder)["ok"])
        [event] = results(j, "design")
        before = [e for e in ledger.read(j.id) if e.id != event.id]
        self.assertEqual(len(handoff(before, event.data)), 1)
        for other in ({"version": "0" * 64}, {"repository": "acme/other"}):
            with self.subTest(other=other), self.assertRaises(ValueError):
                handoff(before, {**event.data, **other})

    def test_a_build_and_its_reviewers_keep_the_design_it_started_with(self) -> None:
        w, j, card, first = self.drawn()
        self.assertTrue(j.hand_over_design(card, first)["ok"])
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertIn(str(first), j.reads("build"))
        card, second = j.start_design()
        self.assertTrue(j.hand_over_design(card, second)["ok"])
        self.assertNotEqual(first, second)
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.build(2)["ok"])
        self.assertTrue(j.verify(unit="value", impl_card_id=j.cards("build")[0].id)["ok"])
        for reviewer in ("verify:code", "verify:behavior"):
            self.assertIn(str(first), j.reads(reviewer))
            self.assertNotIn(str(second), j.reads(reviewer))


class TestAnAssessment(LimitCase):
    def test_it_is_handed_over_once(self) -> None:
        w, j = self.at_limit()
        [event] = results(j, "assessment")
        events = ledger.read(j.id)
        self.assertEqual(handoff(events, event.data, closed=True), [], "a lost answer is repeated")
        changed = {**event.data, "result": {**event.data["result"], "outcome": "complete_fix"}}
        with self.assertRaises(ValueError):
            handoff(events, changed)
        before = [e for e in events if e.id != event.id]
        self.assertEqual(len(handoff(before, event.data)), 1)
        with self.assertRaises(ValueError):
            handoff(before, event.data, closed=True)

    def test_it_is_about_every_build_up_to_the_one_that_reported_last(self) -> None:
        w, j = self.at_limit()
        [event] = results(j, "assessment")
        before = [e for e in ledger.read(j.id) if e.id != event.id]
        self.assertEqual(len(event.data["builds"]), 2)
        for builds in (event.data["builds"][:1], event.data["builds"][1:], event.data["builds"][::-1]):
            with self.subTest(builds=builds), self.assertRaises(ValueError):
                handoff(before, {**event.data, "builds": builds})
        last = [e for e in before if e.type == "attempt.reported"][-1]
        with self.assertRaises(ValueError):
            handoff([e for e in before if e.id != last.id], event.data)

    def test_it_keeps_no_hidden_name(self) -> None:
        from factonio.verification.retry_assessment import assessment_data
        w, j = self.at_limit()
        card = j.cards("assess")[0]
        row = {"id": card.id, "body": card.body, "workstream": j.id, "current_run_id": 1, "created_at": 1, "seq": 1}
        ids = results(j, "assessment")[0].data["open_ids"]
        meta = {"outcome": "different_approach", "why": "See rounding-trap.md.", "recommendation": "Read rounding-trap.md.",
                "inventory": [{"finding_ids": ids, "location": "app.py:1", "violation": "As in rounding-trap.md", "fix": "Set it."}]}
        self.assertIn("rounding-trap", str(assessment_data(row, meta, [])))
        self.assertNotIn("rounding-trap", str(assessment_data(row, meta, ["rounding-trap.md"])))

    def test_it_decides_only_while_it_is_about_the_last_build(self) -> None:
        """The answer to it starts one more Build. When that one is rejected too, the old answer starts nothing again."""
        w, j = self.at_limit()
        self.assertTrue(w.offers(j.id, "limit")["one more Build"].press().taken)
        w.tick()
        self.assertTrue(j.build(6, corrections=j.corrections(j.ready("build").id))["ok"])
        j.review(code="reject", issue="VALUE has a third problem")
        w.tick()
        started = len(j.cards("build"))
        self.assertFalse(j.repair(7).get("ok"), "the limit holds again")
        self.assertEqual(len(j.cards("build")), started)


class TestAReport(unittest.TestCase):
    def looking(self) -> tuple[World, Work, str, str]:
        w: World = self.enterContext(world())
        j = w.start(mode="investigate", title="Look")
        [card] = j.cards()
        named = re.search(r"`(/[^`]+\.md)`", card.body)
        assert named, card.body
        Path(named[1]).parent.mkdir(parents=True, exist_ok=True)
        Path(named[1]).write_text("# It is a constant\n", encoding="utf-8")
        return w, j, str(card.id), named[1]

    def record(self, j: Work, actor: str, card: str, **kw: Any) -> None:
        cause = next(e.id for e in ledger.read(j.id) if e.type == "request.accepted")
        ledger.append(j.id, lambda _: [ledger.New("observation.recorded", actor, {"kind": "report", "card_id": card, "root_cause": ""}, cause=cause)])

    def test_only_its_own_worker_finishes_an_investigation(self) -> None:
        w, j, card, path = self.looking()
        self.assertNotEqual(j.shown()["status"], "done", "the file alone says nothing")
        self.record(j, "orchestrator", card)
        self.assertNotEqual(j.shown()["status"], "done")
        with self.assertRaises(ValueError):
            handoff(ledger.read(j.id), {"kind": "report", "card_id": "t_0ther", "root_cause": ""})
        self.assertTrue(w.work(card, metadata={"phase": "investigate", "report_path": path, "root_cause": "It is a constant."})["ok"])
        self.assertEqual(j.shown()["status"], "done")

    def test_a_new_request_needs_a_new_report(self) -> None:
        w, j, card, path = self.looking()
        self.assertTrue(w.work(card, metadata={"phase": "investigate", "report_path": path, "root_cause": "It is a constant."})["ok"])
        self.assertIsNotNone(investigation(ledger.read(j.id)))
        seed_mode(j.id, "investigate", "t_second")
        self.assertIsNone(investigation(ledger.read(j.id)))


if __name__ == "__main__":
    unittest.main()
