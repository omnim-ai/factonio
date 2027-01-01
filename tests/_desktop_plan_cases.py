"""One set of Plan terms for Desktop and terminal. Exercise both callers against the same ledger."""

from __future__ import annotations

import unittest
from typing import Any

from tests._promise_world import world


class DesktopPlanCases(unittest.TestCase):
    def planned(self) -> tuple[Any, Any]:
        w = self.enterContext(world())
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        return w, j

    def test_a_desktop_choice_counts_only_when_bound_to_its_surface_and_target(self) -> None:
        w, j = self.planned()
        action = w.offers(j.id, "plan")["approve"].action
        for name, value in (("stream", "another"), ("question", "another"), ("digest", "0" * 64),
                            ("option", "other"), ("option", ["approve_plan"])):
            with self.subTest(pin=name):
                self.assertIn(name, action["pins"])
                self.assertGreaterEqual(w.press(dict(action, pins={**action['pins'], name: value}))[0], 400)
                self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertEqual(w.press(action)[0], 201)
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_a_human_note_neither_decides_nor_hides_a_choice(self) -> None:
        w, j = self.planned()
        held = w.offers(j.id, "plan")["hold"].action
        self.assertEqual(w.press(held, note="Not this week.")[0], 201)
        current = w.offers(j.id, "plan")["approve"].action
        self.assertFalse(w.tool("factonio_log_decision", workstream=j.id, phase="define", decision="approve_plan",
                                why="Owner said yes").get("ok"))
        self.assertEqual(current, w.offers(j.id, "plan")["approve"].action)
        self.assertFalse(j.spawn_build(unit="value").get("ok"))

    def test_both_surfaces_confirm_the_same_terms_with_their_own_intent(self) -> None:
        w, j = self.planned()
        action = w.offers(j.id, "plan")["approve"].action
        pins = action["pins"]
        self.assertEqual(w.owner_types("decide", pins["question"], "--option", pins["option"])["exit"], 0)
        self.assertEqual(w.press(action)[0], 200)
        self.assertEqual(w.offers(j.id, "plan"), {})

    def test_a_desktop_request_is_due_on_its_own_surface(self) -> None:
        for surface in ("desktop", "cli"):
            with self.subTest(surface), world() as w:
                self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                action = w.offers(j.id, "plan")["send back"].action
                pins = action["pins"]
                if surface == "desktop":
                    self.assertEqual(w.press(action, note="Add it.")[0], 201)
                else:
                    self.assertEqual(w.owner_types("decide", pins["question"], "--option", pins["option"],
                                                   "--note", "Add it.")["exit"], 0)
                self.assertEqual(j.roles(), ["define", "define"])
                self.assertIn("Add it.", j.ready("define").body)
                self.assertEqual(w.offers(j.id, "plan"), {})

    def test_pins_name_the_exact_plan_and_only_a_decidable_one(self) -> None:
        w, j = self.planned()
        first = w.offers(j.id, "plan")["approve"].action
        w.tick()
        change = w.offers(j.id, "plan")["send back"].action
        self.assertEqual(w.press(change, note="Make it nine.")[0], 201)
        self.assertTrue(j.define(9, goal="app.VALUE is 9.")["ok"])
        w.tick()
        second = w.offers(j.id, "plan")["approve"].action
        for pin in ("question", "digest"):
            self.assertNotEqual(first["pins"][pin], second["pins"][pin])
        self.assertEqual(w.press(first)[0], 409)
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "auto")["exit"], 0)
        w.tick()
        self.assertEqual(w.offers(j.id, "plan"), {})
        self.assertEqual(w.press(second)[0], 409)

    def test_the_choices_offered_in_each_state(self) -> None:
        w, j = self.planned()
        offered = w.offers(j.id, "plan")
        self.assertEqual(set(offered), {"approve", "hold", "send back"})
        self.assertEqual(w.press(offered["hold"].action)[0], 201)
        held = w.offers(j.id, "plan")
        self.assertEqual(set(held), {"approve", "send back"})
        self.assertGreaterEqual(w.press(held["send back"].action, note="see holdout/a.md")[0], 400)
        self.assertEqual(w.press(held["approve"].action)[0], 201)
        self.assertEqual(w.offers(j.id, "plan"), {})

    def test_only_the_same_confirmation_is_a_repeat(self) -> None:
        for label in ("approve", "hold", "send back"):
            with self.subTest(choice=label), world() as w:
                self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                offers = w.offers(j.id, "plan")
                action = offers[label].action
                self.assertEqual([w.press(action, note="Add it.")[0] for _ in range(2)], [201, 200])
                self.assertEqual(w.press(action, note="Other words.")[0], 409)
                for other in offers.keys() - {label}:
                    self.assertEqual(w.press(offers[other].action, note="Add it.")[0], 409)
