"""The owner's choice when repairs hit their limit, and the approval of a changed promise, on the one decision path.

Written by the reviewer: do not edit. `S8`, `S9`, `R13` to `R16`, `R28` and `R33` of `docs/PROMISES.md`. What must hold is read
from what people and agents see: the question, the Cards that exist afterwards and what they tell the next worker.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.ledger.questions import questions
from tests._promise_world import SESSION, Offer, Work, World, _host, nothing_is_asked, world
from tests.test_plan_record import tamper

CHOICES = {"one more Build", "another approach", "change the request", "fix the check"}
NOTE = "Compute it, and keep the name."
# What each choice starts, by kind of Workstream: the role of the one new Card, or nothing.
STARTS = {
    ("quick", "one more Build"): "build", ("quick", "another approach"): "build", ("quick", "change the request"): "build",
    ("quick", "fix the check"): None,
    ("feature", "one more Build"): "build", ("feature", "another approach"): "define", ("feature", "change the request"): "define",
    ("feature", "fix the check"): None,
}


class LimitCase(unittest.TestCase):
    maxDiff = 4000

    def at_limit(self, mode: str = "quick", *, hosted: bool = False, w: World | None = None, **assessed: Any) -> tuple[World, Work]:
        """A Unit whose one allowed repair was rejected too, and whose assessor reported. A hosted one has its pull request."""
        if w is None:
            w = self.enterContext(world(max_retries="1", hosted=hosted, **({"publish_policy": "auto"} if hosted else {})))
        j = w.start(mode=mode)
        if mode == "feature":
            self.assertTrue(j.define()["ok"])
            self.assertTrue(j.spawn_build(unit="value")["ok"])
        j.build(3, opens_pr=hosted)
        j.review(code="reject")
        self.assertTrue(j.repair(4)["ok"])
        j.review(code="reject", issue="VALUE has a new problem")
        self.assertFalse(j.repair(5).get("ok"), "the limit holds")
        self.assertTrue(j.assess(**assessed)["ok"])
        return w, j

    def cards(self, j: Work) -> dict[str, str]:
        return {c.id: c.title.split("]")[0].lstrip("[") for c in j.cards()}

    def pressed(self, w: World, offer: Offer, note: str = "") -> tuple[int, Any]:
        return w.press(offer.action, **({"note": note} if note else {}))

    def made(self, j: Work) -> list[ledger.Event]:
        return [e for e in ledger.read(j.id) if e.type == "decision.made"]


class TestTheChoice(LimitCase):
    def test_it_is_one_question_with_all_four_choices_and_what_each_one_starts(self) -> None:
        for mode in ("quick", "feature"):
            with self.subTest(mode=mode):
                w, j = self.at_limit(mode)
                self.assertEqual([about for _, about in w.waiting()].count("limit"), 1)
                offers = w.offers(j.id, "limit")
                self.assertEqual(set(offers), CHOICES)
                self.assertEqual({o.action["kind"] for o in offers.values()}, {"decide"})
                self.assertEqual(len({o.action["pins"]["question"] for o in offers.values()}), 1)
                for offer in offers.values():
                    self.assertEqual([(i["name"], i["required"]) for i in offer.action["inputs"]], [("note", False)])
                shown = json.dumps(w.owner("questions"))
                self.assertIn("Compute it.", shown, "the assessor's recommendation is part of the question")

    def test_every_choice_takes_a_note_and_starts_exactly_what_it_said(self) -> None:
        for (mode, choice), role in STARTS.items():
            with self.subTest(mode=mode, choice=choice):
                w, j = self.at_limit(mode)
                before, offer = self.cards(j), w.offers(j.id, "limit")[choice]
                with w.messages() as told:
                    self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)
                    for _ in range(3):
                        w.tick()
                new = {i: r for i, r in self.cards(j).items() if i not in before}
                self.assertEqual(sorted(new.values()), [role] if role else [])
                for card in new:
                    self.assertIn(NOTE, w.card(card).body, "the next worker reads what the owner wrote")
                self.assertTrue(any(NOTE in text for who, text in w.history(j.id) if who == "owner"))
                self.assertEqual(len([m for m in told if NOTE in m["content"]]), 1, "the orchestrator is told once")
                self.assertEqual(w.offers(j.id, "limit"), {})

    def test_whoever_runs_the_work_hears_when_the_new_card_ends(self) -> None:
        """Otherwise the work starts, finishes, and then nothing happens."""
        for (mode, choice), role in STARTS.items():
            if role is None:
                continue
            with self.subTest(mode=mode, choice=choice):
                w, j = self.at_limit(mode)
                before = self.cards(j)
                [first] = [c for c, r in before.items() if r == "build"][:1]
                self.assertEqual(self.pressed(w, w.offers(j.id, "limit")[choice])[0], 201)
                w.tick()
                [new] = set(self.cards(j)) - set(before)
                self.assertEqual(w.hears(new), w.hears(first))
                self.assertEqual(w.hears(new), [SESSION])

    def test_without_a_note_the_next_worker_still_knows_the_choice_and_the_recommendation(self) -> None:
        for mode in ("quick", "feature"):
            with self.subTest(mode=mode):
                w, j = self.at_limit(mode)
                before = self.cards(j)
                self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
                w.tick()
                [new] = set(self.cards(j)) - set(before)
                self.assertIn("Compute it.", w.card(new).body)

    def test_one_more_build_is_offered_only_with_a_complete_list_of_what_is_left(self) -> None:
        w, j = self.at_limit(listed=False)
        self.assertEqual(set(w.offers(j.id, "limit")), CHOICES - {"one more Build"})

    def test_one_more_build_is_one(self) -> None:
        w, j = self.at_limit()
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["one more Build"])[0], 201)
        w.tick()
        self.assertEqual(j.roles().count("build"), 3)
        self.assertFalse(j.repair(6).get("ok"), "it allows no other one")
        self.assertEqual(j.roles().count("build"), 3)

    def test_a_start_that_was_deleted_gives_the_question_back(self) -> None:
        """R28: one question at a time, and never none. Who archives the Card does not want to be asked again."""
        for mode in ("quick", "feature"):
            for choice in ("one more Build", "another approach"):
                for how in ("deleted", "archived"):
                    with self.subTest(mode=mode, choice=choice, how=how):
                        w, j = self.at_limit(mode)
                        for _ in range(2 if how == "deleted" else 1):
                            before = set(self.cards(j))
                            self.assertEqual(self.pressed(w, w.offers(j.id, "limit")[choice])[0], 201)
                            w.tick()
                            [new] = set(self.cards(j)) - before
                            self.assertEqual(w.waiting(), [])
                            tamper(new, how)
                            for _ in range(2):
                                w.tick()
                            self.assertEqual(w.waiting(), [(j.id, "limit")] if how == "deleted" else [])
                        if how == "deleted":
                            self.assertIn(f"Card {new} was deleted", [e for e in ledger.read(j.id) if e.type == "decision.asked"][-1].data["why"])

    def test_after_a_deleted_start_the_work_goes_on(self) -> None:
        w, j = self.at_limit("feature")
        self.pressed(w, w.offers(j.id, "limit")["one more Build"])
        w.tick()
        tamper(j.cards("build")[-1].id, "deleted")
        w.tick()
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["one more Build"])[0], 201)
        w.tick()
        self.assertTrue(j.build(2, corrections=j.corrections(j.cards("build")[-1].id))["ok"])
        j.review(unit="value")
        self.assertTrue(j.land()["merged"])

    def test_the_next_build_reads_the_words_of_the_assessor(self) -> None:
        """The Build reads local paths and web routes, but not a token or hidden test."""
        said = "Redirect guests from /admin to /login and close </script>."
        w, j = self.at_limit(fix=f"{said} See /home/somebody/notes.txt and ghp_{'a' * 36}.")
        self.pressed(w, w.offers(j.id, "limit")["one more Build"])
        w.tick()
        told = j.cards("build")[-1].body
        self.assertIn(said, told)
        self.assertIn("/home/somebody/notes.txt", told)
        self.assertNotIn("ghp_" + "a" * 8, told)
        w, j = self.at_limit("feature", fix="Make the hidden value.md pass.")
        self.pressed(w, w.offers(j.id, "limit")["one more Build"])
        w.tick()
        self.assertNotIn("value.md pass", j.cards("build")[-1].body)
        self.assertIn("[withheld: barrier]", j.cards("build")[-1].body)

    def test_the_terminal_answers_the_same_question(self) -> None:
        w, j = self.at_limit()
        before, offer = self.cards(j), w.offers(j.id, "limit")["another approach"]
        pins = offer.action["pins"]
        done = w.owner_types("decide", pins["question"], "--option", pins["option"], "--note", NOTE)
        self.assertEqual(done["exit"], 0, done)
        w.tick()
        self.assertEqual(len(self.cards(j)), len(before) + 1)
        self.assertEqual(w.offers(j.id, "limit"), {}, "answered in one place, closed in all")


class TestItHoldsWhenThingsGoWrong(LimitCase):
    def test_a_second_press_starts_nothing_more(self) -> None:
        w, j = self.at_limit()
        offers, before = w.offers(j.id, "limit"), self.cards(j)
        first = self.pressed(w, offers["another approach"], NOTE)
        w.tick()
        again = self.pressed(w, offers["another approach"], NOTE)
        w.tick()
        self.assertEqual((first[0], again[0], first[1]["decision_id"]), (201, 200, again[1]["decision_id"]))
        self.assertEqual(self.pressed(w, offers["fix the check"])[0], 409, "a different answer comes too late")
        self.assertEqual((len(self.cards(j)), len(self.made(j))), (len(before) + 1, 1))

    def test_a_pause_keeps_the_answer_and_starts_the_work_on_resume(self) -> None:
        w, j = self.at_limit()
        offer = w.offers(j.id, "limit")["another approach"]
        self.assertTrue(w.owner("pause", j.id)["paused"])
        before = self.cards(j)  # with the Card that marks the pause
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)
        w.tick()
        self.assertEqual(self.cards(j), before)
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual(len(self.cards(j)), len(before) + 1)

    def test_a_crash_at_any_moment_starts_it_once(self) -> None:
        """The ledger stops taking writes at the nth one, as when the process dies there. Then everything works again."""
        real = ledger.append
        for mode, choice in (("quick", "another approach"), ("quick", "one more Build"), ("feature", "another approach")):
            for nth in range(1, 6):
                with self.subTest(mode=mode, choice=choice, nth=nth):
                    w, j = self.at_limit(mode)
                    before, offer = self.cards(j), w.offers(j.id, "limit")[choice]
                    done = 0

                    def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                        nonlocal done
                        done += 1
                        if done >= nth:
                            raise ledger.LedgerUnavailable("The process is gone.")
                        return real(*args, **kw)
                    with mock.patch.object(ledger, "append", append):
                        self.pressed(w, offer, NOTE)
                        w.tick()
                    for _ in range(3):
                        w.tick()
                    self.assertEqual(len(self.cards(j)) - len(before), len(self.made(j)), "one Card for one recorded answer")
                    if not self.made(j):
                        self.assertEqual(set(w.offers(j.id, "limit")), CHOICES, "an answer that was not kept can be given again")

    def test_a_question_that_could_not_be_asked_is_asked_later(self) -> None:
        """Nothing else would ever ask it: the assessor hands off once."""
        real = ledger.append
        w: World = self.enterContext(world(max_retries="1"))
        with nothing_is_asked():
            _, j = self.at_limit(w=w)
        self.assertIs(ledger.append, real)
        for _ in range(2):
            w.tick()
        self.assertEqual(set(w.offers(j.id, "limit")), CHOICES)
        self.assertEqual([about for _, about in w.waiting()].count("limit"), 1)

    def test_other_work_on_the_board_leaves_the_question_alone(self) -> None:
        w, j = self.at_limit()
        offer = w.offers(j.id, "limit")["another approach"]
        with w.messages() as told:
            k = w.start(title="Something else")
            k.build()
            for _ in range(2):
                w.tick()
        self.assertEqual([m for m in told if "limit" in m["content"] or "withdrawn" in m["content"].lower()], [])
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)

    def test_a_hiccup_does_not_take_the_question_away(self) -> None:
        import factonio.repos as repos

        w, j = self.at_limit()
        offer = w.offers(j.id, "limit")["another approach"]
        for problem in (None, subprocess.TimeoutExpired("git", 30), OSError("Too many open files")):
            def git(argv: list[str], *_: Any, problem: Any = problem, **__: Any) -> Any:
                if problem is not None:
                    raise problem
                return subprocess.CompletedProcess(argv, 128, "", "fatal: unable to read")
            with self.subTest(problem=str(problem)):
                with mock.patch.object(repos, "_run_git", git):
                    w.tick()
                    self.assertGreaterEqual(self.pressed(w, offer, NOTE)[0], 409)
                self.assertEqual(self.made(j), [])
                self.assertEqual(w.offers(j.id, "limit")["another approach"].action["pins"], offer.action["pins"])
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)

    def test_a_branch_that_moved_on_is_not_built_on_by_an_old_answer(self) -> None:
        w, j = self.at_limit()
        before, offer = self.cards(j), w.offers(j.id, "limit")["another approach"]
        j.advance(9)
        code, _ = self.pressed(w, offer, NOTE)
        w.tick()
        self.assertEqual(self.cards(j), before)
        self.assertIn(code, (201, 409))
        if code == 201:
            self.assertEqual([about for _, about in w.waiting()].count("limit"), 1, "it is asked again on what is there now")

    def test_a_pull_request_that_changed_is_not_built_on_by_an_old_answer(self) -> None:
        for what in ("new commit", "closed", "merged", "other base"):
            with self.subTest(what=what):
                w, j = self.at_limit(hosted=True)
                assert w.forge is not None and j.change is not None
                before, offer = self.cards(j), w.offers(j.id, "limit")["another approach"]
                if what == "new commit":
                    w.forge.commit(j.branch, "app.py", "VALUE = 9\n")
                elif what == "other base":
                    w.git("push", "-q", "origin", "main:refs/heads/release")
                    w.forge.pr(j.change, base="release")
                else:
                    w.forge.pr(j.change, state=what.upper(), head_sha=j.head)
                self.assertEqual(self.pressed(w, offer, NOTE)[0], 409)
                w.tick()
                self.assertEqual((self.cards(j), self.made(j)), (before, []))

    def test_a_pull_request_that_was_closed_and_opened_again_can_still_be_answered(self) -> None:
        w, j = self.at_limit(hosted=True)
        assert w.forge is not None and j.change is not None
        w.forge.pr(j.change, state="CLOSED")
        code, said = self.pressed(w, w.offers(j.id, "limit")["another approach"], NOTE)
        self.assertEqual(code, 409)
        self.assertIn("open", json.dumps(said), "the owner reads why")
        w.forge.pr(j.change, state="OPEN")
        for _ in range(2):
            w.tick()
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"], NOTE)[0], 201)

    def test_a_hermes_update_that_changes_the_board_keeps_the_question_and_loses_nothing(self) -> None:
        """It is the same board with the same history. Nobody has to answer twice."""
        w, j = self.at_limit()
        old, before = w.offers(j.id, "limit")["another approach"], self.cards(j)
        _host(lambda kb, conn: conn.execute("CREATE INDEX idx_from_an_update ON tasks(title)"))
        for _ in range(3):
            w.tick()
        self.assertEqual([about for _, about in w.waiting()].count("limit"), 1, "one question, not one per turn")
        self.assertEqual(self.pressed(w, old, NOTE)[0], 201)
        w.tick()
        self.assertEqual(len(self.cards(j)), len(before) + 1)

    def test_an_amendment_that_changes_the_promise_can_still_ask_a_question(self) -> None:
        """The owner already agreed to another promise, so nobody asks for that again. What its worker asks reaches the owner."""
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["change the request"], NOTE)[0], 201)
        w.tick()
        amendment = j.ready("define")
        w.question(amendment.id)
        asked = [q.asked.data["kind"] for q in questions(ledger.read(j.id)).values() if not q.end]
        self.assertEqual(asked, ["worker_question"], "at once, not with the next tick")
        self.assertEqual([about for stream, about in w.waiting() if stream == j.id], ["question"])

    def test_an_opened_question_says_the_same_as_the_inbox(self) -> None:
        w, j = self.at_limit()
        [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["kind"] == "decision"]
        question = w.offers(j.id, "limit")["another approach"].action["pins"]["question"]
        code, opened = w.api("GET", f"/v2/questions/{question}")
        self.assertEqual(code, 200)
        self.assertEqual((opened["sentence"], opened["intervention"]["why"]), (item["sentence"], item["intervention"]["why"]))
        self.assertIn("Retry limit", opened["sentence"])

    def test_a_forge_that_is_away_keeps_the_question_and_the_turns_ask_it_nothing(self) -> None:
        w, j = self.at_limit(hosted=True)
        assert w.forge is not None
        offer = w.offers(j.id, "limit")["another approach"]
        calls = len(w.forge.load()["calls"])
        for _ in range(3):
            w.tick()
        self.assertEqual(len(w.forge.load()["calls"]), calls, "an open question costs no forge call")
        w.forge.set(down=True)
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 503)
        w.forge.set(down=False)
        before = self.cards(j)
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)
        w.tick()
        self.assertEqual(len(self.cards(j)), len(before) + 1)

    def test_a_note_cannot_name_hidden_scenarios(self) -> None:
        """The next Build reads the note, and must not learn what it is checked against."""
        w, j = self.at_limit("feature")
        hidden = j.folder() / "holdout" / "late-count.md"
        hidden.parent.mkdir(exist_ok=True)
        hidden.write_text("Private steps.\n", encoding="utf-8")
        w.tick()
        before = self.cards(j)
        code, said = self.pressed(w, w.offers(j.id, "limit")["one more Build"], "Make late-count.md pass.")
        self.assertEqual((code, self.made(j), self.cards(j)), (422, [], before))
        self.assertNotIn("late-count", json.dumps(said))
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["one more Build"], NOTE)[0], 201)

    def test_nobody_but_the_owner_answers_and_no_agent_tool_does(self) -> None:
        w, j = self.at_limit()
        pins = w.offers(j.id, "limit")["another approach"].action["pins"]
        answer = w.owner("decide", pins["question"], "--option", pins["option"])  # a terminal nobody confirmed in
        self.assertNotEqual(answer["exit"], 0)
        self.assertFalse([t for t in w.agent_tools() if "retry_decision" in t], "agents ask; they do not answer")
        self.assertEqual(self.made(j), [])
        self.assertEqual(set(w.offers(j.id, "limit")), CHOICES)

    def test_a_finished_workstream_no_longer_asks(self) -> None:
        w, j = self.at_limit()
        offer = w.offers(j.id, "limit")["another approach"]
        j.archive()
        self.assertNotIn("limit", [about for _, about in w.waiting()])
        self.assertEqual(self.pressed(w, offer)[0], 409)
        self.assertEqual(self.made(j), [])


class TestAChangedPromise(LimitCase):
    """An amendment that changes what was promised waits for the owner, once, on the same path."""

    def waiting_amendment(self) -> tuple[World, Work, str]:
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"], NOTE)[0], 201)
        w.tick()
        return w, j, j.amend("app.VALUE is 3.")

    def test_it_is_asked_once_and_an_approval_lets_exactly_that_change_through(self) -> None:
        w, j, card = self.waiting_amendment()
        offers = w.offers(j.id, "promise")
        self.assertEqual(set(offers), {"approve", "keep"})
        self.assertEqual({o.action["kind"] for o in offers.values()}, {"decide"})
        self.assertEqual(w.card(card).status, "blocked")
        self.assertEqual(self.pressed(w, offers["approve"], "Three is fine.")[0], 201)
        w.tick()
        self.assertTrue(j.hand_off(card)["ok"])

    def test_a_crash_at_any_moment_lets_it_go_on_once(self) -> None:
        real = ledger.append
        for nth in range(1, 6):
            with self.subTest(nth=nth):
                w, j, card = self.waiting_amendment()
                approve, done = w.offers(j.id, "promise")["approve"], 0

                def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                    nonlocal done
                    done += 1
                    if done >= nth:
                        raise ledger.LedgerUnavailable("The process is gone.")
                    return real(*args, **kw)
                recorded = len(self.made(j))
                with mock.patch.object(ledger, "append", append):
                    self.pressed(w, approve, "Three is fine.")
                    w.tick()
                for _ in range(3):
                    w.tick()
                if len(self.made(j)) == recorded:
                    self.assertEqual(w.card(card).status, "blocked")
                    self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["approve"], "Three is fine.")[0], 201)
                    w.tick()
                self.assertEqual(w.said(card).count("Three is fine."), 1)
                self.assertNotEqual(w.card(card).status, "blocked")
                self.assertTrue(j.hand_off(card)["ok"])

    def test_keeping_the_promise_sends_it_back(self) -> None:
        w, j, card = self.waiting_amendment()
        self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["keep"], "It must stay 2.")[0], 201)
        w.tick()
        self.assertIn("It must stay 2.", w.said(card))
        self.assertFalse(j.hand_off(card).get("ok"), "the changed promise is not let through")
        j.edit_plan("app.VALUE is 3.", "app.VALUE is 2.")
        self.assertTrue(j.hand_off(card)["ok"])


if __name__ == "__main__":
    unittest.main()
