"""Plans and designs on the one decision path. Written by the reviewer: do not edit.

`S3`, `S5`, `R13` to `R17` and `R33` of `docs/PROMISES.md`. Every answer takes a note, reaches whoever has to act on it, and
starts exactly what it said.
"""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import SESSION, Offer, Work, World, world

NOTE = "Keep it small."


class ChoiceCase(unittest.TestCase):
    maxDiff = 4000

    def planned(self, *, plans: str = "ask", has_ui: bool = False) -> tuple[World, Work]:
        """A finished plan, where plans wait for the owner or not."""
        w: World = self.enterContext(world())
        if plans == "ask":
            self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        j = w.start(mode="feature")
        self.assertTrue(j.define(has_ui=has_ui)["ok"])
        return w, j

    def pressed(self, w: World, offer: Offer, note: str = "") -> int:
        return w.press(offer.action, **({"note": note} if note else {}))[0]

    def one_question(self, w: World, j: Work, about: str, choices: set[str]) -> dict[str, Offer]:
        offers = w.offers(j.id, about)
        self.assertEqual(set(offers), choices)
        self.assertEqual({o.action["kind"] for o in offers.values()}, {"decide"})
        self.assertEqual(len({o.action["pins"]["question"] for o in offers.values()}), 1)
        self.assertEqual([topic for _, topic in w.waiting()].count(about), 1)
        return offers

    def notes(self, offers: dict[str, Offer]) -> dict[str, bool]:
        """Which answers cannot be given without saying why."""
        return {name: i["required"] for name, o in offers.items() for i in o.action["inputs"] if i["name"] == "note"}

    def work(self, j: Work) -> list[str]:
        """The Cards that are work, without the one that marks a pause."""
        return [role for role in j.roles() if role != "pause"]

    def waiting_for(self, kind: str) -> tuple[World, Work]:
        """A finished plan or design that waits for the owner."""
        w, j = self.planned(has_ui=kind == "design")
        if kind == "design":
            self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
            w.tick()
            j.design()
        return w, j

    def made(self, j: Work) -> list[str]:
        return [str(e.data["option"]) for e in ledger.read(j.id) if e.type == "decision.made"]


class TestPlans(ChoiceCase):
    def test_a_plan_is_one_question_and_only_sending_it_back_needs_a_reason(self) -> None:
        w, j = self.planned()
        offers = self.one_question(w, j, "plan", {"approve", "hold", "send back"})
        self.assertEqual(self.notes(offers), {"approve": False, "hold": False, "send back": True})
        self.assertNotEqual(self.pressed(w, offers["send back"]), 201)
        self.assertEqual(self.made(j), [])

    def test_an_approval_with_a_note_reaches_the_session_and_the_build(self) -> None:
        w, j = self.planned()
        with w.messages() as told:
            self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"], NOTE), 201)
            for _ in range(2):
                w.tick()
        self.assertEqual(len([m for m in told if NOTE in m["content"]]), 1, "whoever waits for it is told once")
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertIn(NOTE, j.reads("build"))

    def test_a_plan_on_hold_can_still_be_approved_or_sent_back(self) -> None:
        w, j = self.planned()
        self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["hold"], "After the release."), 201)
        w.tick()
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertLessEqual({"approve", "send back"}, set(w.offers(j.id, "plan")))
        self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_a_plan_sent_back_starts_one_new_plan_with_the_reason(self) -> None:
        w, j = self.planned()
        back = w.offers(j.id, "plan")["send back"]
        self.assertEqual([self.pressed(w, back, NOTE), self.pressed(w, back, NOTE)], [201, 200])
        for _ in range(2):
            w.tick()
        self.assertEqual(j.roles(), ["define", "define"])
        self.assertIn(NOTE, j.reads("define"))
        self.assertEqual(w.offers(j.id, "plan"), {})

    def test_a_plan_sent_back_during_a_pause_starts_when_it_ends(self) -> None:
        w, j = self.planned()
        back = w.offers(j.id, "plan")["send back"]
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.assertEqual(self.pressed(w, back, NOTE), 201)
        w.tick()
        self.assertEqual(self.work(j), ["define"])
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual(self.work(j), ["define", "define"])

    def test_a_plan_changed_after_it_was_shown_is_asked_about_again(self) -> None:
        w, j = self.planned()
        shown = w.offers(j.id, "plan")["approve"]
        j.edit_plan("No other constant changes.", "OTHER may change.")
        self.assertEqual(self.pressed(w, shown), 409)
        self.assertEqual(self.made(j), [])
        w.tick()
        again = self.one_question(w, j, "plan", {"approve", "hold", "send back"})["approve"]
        self.assertNotEqual(again.action["pins"]["question"], shown.action["pins"]["question"])
        self.assertEqual(self.pressed(w, again), 201)
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_the_terminal_answers_the_same_question(self) -> None:
        w, j = self.planned()
        pins = w.offers(j.id, "plan")["approve"].action["pins"]
        self.assertEqual(w.owner_types("decide", pins["question"], "--option", pins["option"])["exit"], 0)
        self.assertEqual(w.offers(j.id, "plan"), {})
        self.assertTrue(j.spawn_build(unit="value")["ok"])


class TestDesigns(ChoiceCase):
    def test_a_design_waits_for_the_owner_also_where_plans_do_not(self) -> None:
        for plans in ("ask", "auto"):
            with self.subTest(plans=plans):
                w, j = self.planned(plans=plans, has_ui=True)
                if plans == "ask":
                    self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
                self.assertFalse(j.spawn_build(unit="value").get("ok"), "its design comes first")
                j.design()
                self.assertFalse(j.spawn_build(unit="value").get("ok"), "the design waits")
                offers = self.one_question(w, j, "design", {"approve", "send back"})
                self.assertEqual(self.notes(offers), {"approve": False, "send back": True})
                with w.messages() as told:
                    self.assertEqual(self.pressed(w, offers["approve"], NOTE), 201)
                    w.tick()
                self.assertEqual(len([m for m in told if NOTE in m["content"]]), 1)
                self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_a_design_sent_back_starts_one_new_design_with_the_reason(self) -> None:
        w, j = self.planned(has_ui=True)
        self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
        j.design()
        self.assertEqual(self.pressed(w, w.offers(j.id, "design")["send back"], "Show the unit too."), 201)
        for _ in range(2):
            w.tick()
        self.assertEqual(j.roles(), ["define", "design", "design"])
        self.assertIn("Show the unit too.", j.reads("design"))
        self.assertFalse(j.spawn_build(unit="value").get("ok"))

    def test_no_agent_can_record_a_design_approval(self) -> None:
        w, j = self.planned(has_ui=True)
        self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
        card = j.design()
        for decision in ("approve_design", "request_design_revision", "approve_plan"):
            said = w.tool("factonio_log_decision", decision=decision, phase="design", workstream=j.id, card_id=card,
                          why="He said yes in chat.")
            self.assertFalse(said.get("ok"), said)
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        self.assertEqual(set(w.offers(j.id, "design")), {"approve", "send back"})


class TestItHoldsWhenThingsGoWrong(ChoiceCase):
    KINDS = {"plan": ("define", {"approve", "hold", "send back"}), "design": ("design", {"approve", "send back"})}

    def test_a_crash_at_any_moment_starts_one_revision(self) -> None:
        """The ledger stops taking writes at the nth one, as when the process dies there. Then everything works again."""
        real = ledger.append
        for kind, (role, choices) in self.KINDS.items():
            for nth in range(1, 6):
                with self.subTest(kind=kind, nth=nth):
                    w, j = self.waiting_for(kind)
                    recorded, cards, done = len(self.made(j)), len(j.cards(role)), 0

                    def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                        nonlocal done
                        done += 1
                        if done >= nth:
                            raise ledger.LedgerUnavailable("The process is gone.")
                        return real(*args, **kw)
                    with mock.patch.object(ledger, "append", append):
                        self.pressed(w, w.offers(j.id, kind)["send back"], NOTE)
                        w.tick()
                    for _ in range(3):
                        w.tick()
                    self.assertEqual(len(j.cards(role)) - cards, len(self.made(j)) - recorded, "one Card for one recorded answer")
                    if len(self.made(j)) == recorded:
                        self.assertEqual(set(w.offers(j.id, kind)), choices, "an answer that was not kept can be given again")

    def test_a_question_that_could_not_be_asked_is_asked_later(self) -> None:
        for kind, (_, choices) in self.KINDS.items():
            with self.subTest(kind=kind):
                gone = mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The process is gone."))
                if kind == "plan":
                    w: World = self.enterContext(world())
                    self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
                    j = w.start(mode="feature")
                    with gone:
                        j.define()
                else:
                    w, j = self.planned(has_ui=True)
                    self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["approve"]), 201)
                    w.tick()
                    with gone:
                        j.design()
                for _ in range(2):
                    w.tick()
                self.assertEqual(set(w.offers(j.id, kind)), choices)
                self.assertEqual([about for _, about in w.waiting()].count(kind), 1)

    def test_an_edit_to_what_the_owner_was_shown_is_noticed_by_the_next_turn(self) -> None:
        """A change of the goals is asked about again. Acceptance that no longer fits what Define finished cannot be approved at all."""
        for name, again in (("spec.md", {"approve", "hold", "send back"}), ("acceptance.md", set())):
            with self.subTest(name=name):
                w, j = self.planned()
                old = w.offers(j.id, "plan")["approve"]
                w.tick()
                self.assertEqual(w.offers(j.id, "plan")["approve"].action["pins"], old.action["pins"], "nothing changed, nothing asked")
                file = j.folder() / name
                file.write_text(file.read_text(encoding="utf-8") + "\nOne more condition.\n", encoding="utf-8")
                w.tick()
                now = w.offers(j.id, "plan")
                self.assertEqual(set(now), again)
                self.assertNotIn(old.action["pins"]["question"], [o.action["pins"]["question"] for o in now.values()])
                self.assertEqual(self.pressed(w, old), 409)

    def test_whoever_runs_the_work_hears_when_the_revision_ends(self) -> None:
        for kind, (role, _) in self.KINDS.items():
            with self.subTest(kind=kind):
                w, j = self.waiting_for(kind)
                first = j.cards("define")[0].id
                self.assertEqual(self.pressed(w, w.offers(j.id, kind)["send back"], NOTE), 201)
                w.tick()
                self.assertEqual((w.hears(j.last(role).id), w.hears(first)), ([SESSION], [SESSION]))

    def test_holding_a_plan_says_that_it_still_waits(self) -> None:
        w, j = self.waiting_for("plan")
        self.assertEqual({n: o.action.get("still_waits") for n, o in w.offers(j.id, "plan").items()},
                         {"approve": None, "hold": True, "send back": None}, "no screen has to know which answer keeps it open")
        self.assertEqual(self.pressed(w, w.offers(j.id, "plan")["hold"]), 201)
        self.assertEqual(([about for _, about in w.waiting()], j.shown()["status"]), (["plan"], "needs_you"))

    def test_a_note_cannot_name_hidden_scenarios_whatever_it_answers(self) -> None:
        """The next worker reads the note, and must not learn what its work is checked against."""
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                w, j = self.waiting_for(kind)
                (j.folder() / "holdout").mkdir(exist_ok=True)
                (j.folder() / "holdout" / "late-count.md").write_text("Private steps.\n", encoding="utf-8")
                w.tick()
                code, said = w.press(w.offers(j.id, kind)["send back"].action, note="Make late-count.md pass.")
                self.assertEqual(code, 422)
                self.assertNotIn("late-count", json.dumps(said))
                self.assertEqual(self.pressed(w, w.offers(j.id, kind)["send back"], NOTE), 201)

    def test_the_screens_say_who_waits_and_about_what(self) -> None:
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                w, j = self.waiting_for(kind)
                card = j.last("define" if kind == "plan" else "design").id
                question = w.offers(j.id, kind)["approve"].action["pins"]["question"]
                [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"]]
                self.assertEqual((item["card_id"], item["workstream"]), (card, j.id))
                self.assertIn(kind, item["sentence"].lower())
                code, opened = w.api("GET", f"/v2/questions/{question}")
                self.assertEqual((code, opened["sentence"]), (200, item["sentence"]))
                self.assertEqual(j.shown()["status"], "needs_you")

    def test_a_plan_that_cannot_be_read_does_not_hold_up_the_others(self) -> None:
        w, j = self.planned()
        k = w.start(mode="feature", title="Another one")
        self.assertTrue(k.define()["ok"])
        for broken, other in ((j, k), (k, j)):
            with self.subTest(broken=broken.id):
                shown = w.offers(other.id, "plan")["approve"].action["pins"]["question"]
                file = other.folder() / "spec.md"
                broken.folder().chmod(0)
                try:
                    file.write_text(file.read_text(encoding="utf-8") + "\nOne more condition.\n", encoding="utf-8")
                    w.tick()
                    now = w.offers(other.id, "plan")
                finally:
                    broken.folder().chmod(0o700)
                self.assertIn("approve", now, "it is asked again")
                self.assertNotEqual(now["approve"].action["pins"]["question"], shown)

    def test_what_the_owner_reads_is_written_for_a_person(self) -> None:
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                w, j = self.waiting_for(kind)
                [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"]]
                why = item["intervention"]["why"]
                self.assertNotRegex(why, r"[0-9a-f]{40}", "no codes")
                if kind == "plan":
                    self.assertIn("app.VALUE is 2.", why)
                    self.assertGreater(why.count("\n"), 2, "the plan's own lines, not one long paragraph")
                else:
                    self.assertIn("DESIGN.md", why, "which files to look at")

    def test_a_hiccup_does_not_take_the_question_away(self) -> None:
        """The plan's folder cannot be read for a moment. That says nothing about the plan."""
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                w, j = self.waiting_for(kind)
                shown = w.offers(j.id, kind)["approve"]
                j.folder().chmod(0)
                try:
                    w.tick()
                    self.assertEqual(self.pressed(w, shown), 503)
                finally:
                    j.folder().chmod(0o700)
                w.tick()
                self.assertEqual(w.offers(j.id, kind)["approve"].action["pins"], shown.action["pins"])
                self.assertEqual(self.pressed(w, w.offers(j.id, kind)["approve"]), 201)


if __name__ == "__main__":
    unittest.main()
