"""A rejected review on the one decision path: accept it, leave it, take an acceptance back. Written by the reviewer: do not edit.

`S12`, `R10`, `R13` to `R17` and `R23` of `docs/PROMISES.md`. Accepting says that the owner answers for this round at this revision. It
publishes nothing, lands nothing and waives no other check.
"""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import Offer, Work, World, world

WHY = "Known and harmless."
PLACES: tuple[tuple[str, bool, bool], ...] = (("local", False, False), ("hosted, not published", True, False), ("hosted, published", True, True))


class RejectedCase(unittest.TestCase):
    maxDiff = 4000

    def rejected(self, *, hosted: bool = False, published: bool = False) -> tuple[World, Work]:
        w: World = self.enterContext(world(hosted=hosted, **({"publish_policy": "auto"} if published else {})))
        j = w.start()
        self.assertTrue(j.build(opens_pr=published)["ok"])
        j.review(code="reject")
        return w, j

    def pressed(self, w: World, offer: Offer, note: str = "") -> int:
        return w.press(offer.action, **({"note": note} if note else {}))[0]

    def made(self, j: Work) -> list[str]:
        return [str(e.data["option"]) for e in ledger.read(j.id) if e.type == "decision.made"]


class TestARejectedReview(RejectedCase):
    def test_it_is_one_question_wherever_the_change_is(self) -> None:
        for place, hosted, published in PLACES:
            with self.subTest(place=place):
                w, j = self.rejected(hosted=hosted, published=published)
                self.assertEqual([about for _, about in w.waiting()], ["rejection"])
                offers = w.offers(j.id, "rejection")
                self.assertEqual(set(offers), {"accept", "leave"})
                self.assertEqual({o.action["kind"] for o in offers.values()}, {"decide"})
                self.assertEqual({n: i["required"] for n, o in offers.items() for i in o.action["inputs"]}, {"accept": True, "leave": False})
                self.assertIn("VALUE is wrong", json.dumps(w.owner("questions")), "the owner reads what was found")
                self.assertNotEqual(self.pressed(w, offers["accept"]), 201, "not without a reason")
                with w.messages() as told:
                    self.assertEqual([self.pressed(w, offers["accept"], WHY), self.pressed(w, offers["accept"], WHY)], [201, 200])
                    for _ in range(2):
                        w.tick()
                self.assertEqual(len([m for m in told if WHY in m["content"]]), 1, "the session that runs the work is told once")
                self.assertNotIn("rejection", [about for _, about in w.waiting()])
                self.assertEqual(self.made(j), ["accept_review"])

    def test_accepting_lets_it_go_on_and_does_nothing_by_itself(self) -> None:
        for place, hosted, published in PLACES:
            with self.subTest(place=place):
                w, j = self.rejected(hosted=hosted, published=published)
                tip = w.tip()
                self.assertFalse(j.land().get("merged") if not hosted or published else j.publish().get("published"))
                self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
                w.tick()
                self.assertEqual(w.tip(), tip)
                if w.forge is not None and not published:
                    self.assertEqual(w.forge.opened(), [], "accepting is not publishing")
                    self.assertTrue(j.publish()["published"])
                self.assertTrue(j.land()["merged"], "the acceptance goes with the revision it was given for")

    def test_what_the_reviewer_said_stays_as_it_was(self) -> None:
        w, j = self.rejected()
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
        w.tick()
        self.assertEqual(j.verdict_shown("verify:code"), "reject")

    def test_it_can_be_taken_back_until_the_change_landed(self) -> None:
        w, j = self.rejected()
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
        back = w.offers(j.id, "rejection")["take back"]
        self.assertEqual(self.pressed(w, back, "I read it again."), 201)
        self.assertFalse(j.land().get("merged"))
        again = w.offers(j.id, "rejection")
        self.assertEqual(set(again), {"accept", "leave"})
        self.assertEqual(self.pressed(w, again["accept"], "It is fine after all."), 201)
        late = w.offers(j.id, "rejection")["take back"]
        self.assertTrue(j.land()["merged"])
        self.assertEqual(self.pressed(w, late, "Too late."), 409)

    def test_leaving_it_quiets_it_and_allows_nothing(self) -> None:
        w, j = self.rejected()
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["leave"], "Fix it first."), 201)
        self.assertEqual(w.waiting(), [])
        self.assertFalse(j.land().get("merged"))
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201, "the owner can still accept it later")
        self.assertTrue(j.land()["merged"])


class TestWhatItCovers(RejectedCase):
    def test_a_repair_or_new_work_ends_the_question(self) -> None:
        for name in ("repair", "commit"):
            with self.subTest(name=name):
                w, j = self.rejected()
                accept = w.offers(j.id, "rejection")["accept"]
                if name == "repair":
                    self.assertTrue(j.repair(3)["ok"])
                else:
                    j.advance(9)
                self.assertEqual(self.pressed(w, accept, WHY), 409)
                self.assertEqual(self.made(j), [])

    def test_it_covers_no_later_round(self) -> None:
        w, j = self.rejected()
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
        self.assertTrue(j.repair(3)["ok"])
        j.review(code="reject", issue="Another problem")
        self.assertFalse(j.land().get("merged"))
        self.assertEqual(set(w.offers(j.id, "rejection")), {"accept", "leave"})

    def test_it_waives_no_forge_check(self) -> None:
        w, j = self.rejected(hosted=True, published=True)
        assert w.forge is not None and j.change is not None
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
        w.forge.pr(j.change, checks={"ci": "FAILURE"})
        self.assertFalse(j.land().get("merged"))
        self.assertEqual(w.forge.did("pr", "merge"), 0)


class TestItHoldsWhenThingsGoWrong(RejectedCase):
    def test_a_crash_at_any_moment_accepts_once_or_not_at_all(self) -> None:
        """The ledger stops taking writes at the nth one, as when the process dies there. Then everything works again."""
        real = ledger.append
        for nth in range(1, 5):
            with self.subTest(nth=nth):
                w, j = self.rejected()
                accept, done = w.offers(j.id, "rejection")["accept"], 0

                def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                    nonlocal done
                    done += 1
                    if done >= nth:
                        raise ledger.LedgerUnavailable("The process is gone.")
                    return real(*args, **kw)
                with w.messages() as told:
                    with mock.patch.object(ledger, "append", append):
                        self.pressed(w, accept, WHY)
                        w.tick()
                    for _ in range(2):
                        w.tick()
                kept = self.made(j) == ["accept_review"]
                self.assertEqual(len([m for m in told if WHY in m["content"]]), int(kept), "whoever waits hears it, once")
                if not kept:
                    self.assertEqual(self.made(j), [])
                    self.assertFalse(j.land().get("merged"))
                    self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
                self.assertTrue(j.land()["merged"])

    def test_a_question_that_could_not_be_asked_is_asked_later(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        self.assertTrue(j.build()["ok"])
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The process is gone.")):
            j.review(code="reject")
        for _ in range(2):
            w.tick()
        self.assertEqual(set(w.offers(j.id, "rejection")), {"accept", "leave"})
        self.assertEqual([about for _, about in w.waiting()], ["rejection"])

    def test_a_repository_or_forge_that_is_away_keeps_the_question(self) -> None:
        """A read that fails says nothing about the change."""
        for place, hosted, published in PLACES:
            with self.subTest(place=place):
                w, j = self.rejected(hosted=hosted, published=published)
                accept, git = w.offers(j.id, "rejection")["accept"], w.repo / ".git"
                if published and w.forge is not None:
                    w.forge.set(down=True)
                else:
                    git.rename(git.with_name(".git-away"))
                try:
                    w.tick()
                    self.assertEqual(self.pressed(w, accept, WHY), 503, "the owner is told to try again")
                finally:
                    if published and w.forge is not None:
                        w.forge.set(down=False)
                    else:
                        git.with_name(".git-away").rename(git)
                w.tick()
                self.assertEqual(w.offers(j.id, "rejection")["accept"].action["pins"], accept.action["pins"])
                self.assertEqual(self.pressed(w, accept, WHY), 201)

    def test_an_open_question_costs_no_forge_call(self) -> None:
        w, j = self.rejected(hosted=True, published=True)
        assert w.forge is not None
        w.tick()
        calls = len(w.forge.load()["calls"])
        for _ in range(3):
            w.tick()
        self.assertEqual(len(w.forge.load()["calls"]), calls)

    def test_an_acceptance_that_cannot_be_read_lands_nothing(self) -> None:
        w, j = self.rejected()
        self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")["accept"], WHY), 201)
        w.tick()
        path = ledger.ledger_path()
        path.chmod(0)
        try:
            self.assertFalse(j.land().get("merged"))
        finally:
            path.chmod(0o600)
        self.assertTrue(j.land()["merged"])


class TestWhatTheOwnerReads(RejectedCase):
    def test_it_is_written_for_a_person_and_the_screens_agree(self) -> None:
        for place, hosted, published in PLACES:
            with self.subTest(place=place):
                w, j = self.rejected(hosted=hosted, published=published)
                [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"]]
                why = item["intervention"]["why"]
                self.assertNotRegex(why, r"[0-9a-f]{40}", "no codes")
                for part in ("VALUE is wrong", "app.py", j.head[:7]):
                    self.assertIn(part, why)
                self.assertGreater(why.count("\n"), 1, "one line for each thing, not one long paragraph")
                self.assertEqual(item["workstream"], j.id)
                self.assertIn(item["card_id"], {None, *j.verdicts}, "a round is several Cards, so it may name none")
                self.assertEqual(j.shown()["status"], "needs_you")
                question = w.offers(j.id, "rejection")["accept"].action["pins"]["question"]
                code, opened = w.api("GET", f"/v2/questions/{question}")
                self.assertEqual((code, opened["sentence"]), (200, item["sentence"]))


    def the_item(self, w: World) -> dict[str, Any]:
        [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["kind"] == "decision"]
        return dict(item)

    def test_it_names_the_check_and_the_round(self) -> None:
        w, j = self.rejected(hosted=True, published=True)
        self.assertEqual(self.the_item(w)["context"], "Code Check · Rejected")
        self.assertTrue(j.repair(4)["ok"])
        j.review(code="reject", issue="VALUE has a new problem")
        w.tick()
        self.assertEqual(self.the_item(w)["context"], "Code Check · Rejected · Round 2")

    def test_it_names_both_checks(self) -> None:
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        j.define()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        j.build(3)
        j.review(code="reject", behavior="reject")
        self.assertEqual(self.the_item(w)["context"], "Code Check · Rejected; Behavior Check · Rejected")

    def test_an_answer_says_who_when_why_and_what_it_means(self) -> None:
        for choice, says, means in (("leave", "Left by the owner", "Not accepted. Landing remains blocked."), ("accept", "Accepted by the owner", "")):
            with self.subTest(choice=choice):
                w, j = self.rejected()
                self.assertEqual(self.pressed(w, w.offers(j.id, "rejection")[choice], WHY), 201)
                w.tick()
                said = str(self.the_item(w)["lane_reason"])
                self.assertRegex(said, rf"^{says} · \d{{4}}-\d\d-\d\d \d\d:\d\d UTC\. ")
                self.assertIn(means, said)
                self.assertIn(WHY, said)

    def test_a_change_that_landed_on_the_forge_asks_nothing(self) -> None:
        """The owner merged it on GitHub. A second Unit is still open, so the work itself goes on."""
        w: World = self.enterContext(world(hosted=True, publish_policy="auto"))
        j = w.start(mode="feature")
        j.define(units=("value", "name"))
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        j.build(opens_pr=True)
        j.review(code="reject")
        accept = w.offers(j.id, "rejection")["accept"]
        assert w.forge is not None
        w.forge.merged_by_hand(41)
        self.assertEqual(self.pressed(w, accept, WHY), 409, "the forge is asked before an answer counts")
        w.tool("factonio_change_gate", repo=w.name, change_id=41)
        w.tick()
        self.assertEqual((w.offers(j.id, "rejection"), w.waiting(), self.made(j)), ({}, [], []))


class TestWhoMayAccept(RejectedCase):
    def test_the_owners_terminal_answers_the_same_question(self) -> None:
        w, j = self.rejected()
        pins = w.offers(j.id, "rejection")["accept"].action["pins"]
        self.assertEqual(w.owner_types("decide", pins["question"], "--option", pins["option"], "--note", WHY)["exit"], 0)
        self.assertEqual(w.waiting(), [])
        self.assertTrue(j.land()["merged"])

    def test_a_terminal_that_may_be_an_agents_accepts_nothing(self) -> None:
        w, j = self.rejected()
        pins = w.offers(j.id, "rejection")["accept"].action["pins"]
        self.assertNotEqual(w.owner("decide", pins["question"], "--option", pins["option"], "--note", WHY)["exit"], 0)
        [card] = [c for c, verdict in j.verdicts.items() if verdict == "reject"]
        old = w.owner("countersign", w.name, j.branch, "--expected-head-sha", j.head, "--workstream", j.id, "--card", card, "--why", WHY, "--confirm")
        self.assertNotEqual(old["exit"], 0)
        self.assertEqual(self.made(j), [])
        self.assertFalse(j.land().get("merged"))


if __name__ == "__main__":
    unittest.main()
