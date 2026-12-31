"""A worker's question on the one decision path. Written by the reviewer: do not edit.

`S6`, `S7`, `R13` and `R15` of `docs/PROMISES.md`: on a quiet day, and when a process dies, a store cannot be read, Hermes was updated, or
somebody else already let the Card go on. The owner can always answer, the answer is never lost, and the
worker goes on once.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
import unittest
from typing import Any, Iterator
from unittest import mock

from factonio import ledger
from factonio.foundation.store_kanban import resolve_kanban_db_path
from factonio.orchestrator import guarded_resume
from tests._promise_world import SESSION, Offer, Work, World, _host, world

NOTE = "Because the old one is used elsewhere."


@contextlib.contextmanager
def unknown_hermes() -> Iterator[None]:
    """Hermes was updated to a version that Factonio has not checked yet."""
    guarded_resume._supported.cache_clear()
    try:
        with mock.patch.object(guarded_resume, "QUALIFIED_HOSTS", ()):
            yield
    finally:
        guarded_resume._supported.cache_clear()


class AskedCase(unittest.TestCase):
    maxDiff = 4000

    def asking(self) -> tuple[World, Work, str]:
        w: World = self.enterContext(world())
        return (w, *self.asks(w))

    def asks(self, w: World, title: str = "Set VALUE") -> tuple[Work, str]:
        j = w.start(title=title)
        card = j.ready("build").id
        w.question(card)
        return j, card

    def pressed(self, w: World, offer: Offer, note: str = NOTE) -> int:
        return w.press(offer.action, **({"note": note} if note else {}))[0]

    def made(self, j: Work) -> list[str]:
        return [str(e.data["option"]) for e in ledger.read(j.id) if e.type == "decision.made"]

    def went_on(self, card: str) -> int:
        """How often the host let this Card go on."""
        return int(_host(lambda kb, conn: conn.execute("SELECT count(*) FROM task_events WHERE task_id=? AND kind='unblocked'", (card,)).fetchone()[0]))

    def goes_on_once(self, w: World, card: str, option: str = "Option b") -> None:
        for _ in range(2):
            w.tick()
        said = w.said(card)
        self.assertEqual((w.card(card).status, self.went_on(card), said.count(NOTE), option in said), ("ready", 1, 1, True))


class TestAQuietDay(AskedCase):
    def test_an_answer_with_a_note_reaches_the_worker_and_it_goes_on_once(self) -> None:
        w, j, card = self.asking()
        offers = w.offers(j.id, "question")
        self.assertEqual((set(offers), {o.action["kind"] for o in offers.values()}), ({"a", "b"}, {"decide"}))
        self.assertEqual(w.waiting(), [(j.id, "question")])
        self.assertEqual([self.pressed(w, offers["b"], NOTE), self.pressed(w, offers["b"], NOTE)], [201, 200])
        w.tick()
        self.assertEqual(w.card(card).status, "ready")
        said = w.said(card)
        self.assertEqual((said.count(NOTE), "Option b" in said, "Option a" in said), (1, True, False))
        self.assertEqual(self.pressed(w, offers["a"]), 409)
        self.assertEqual(j.roles(), ["build"], "the same Card goes on; no other one starts")

    def test_a_blocker_without_options_can_be_answered_too(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        card = j.ready("build").id
        self.assertTrue(w.work(card, "factonio_request_intervention", kind="blocker", headline="The disk is full.", why="No space.")["ok"])
        self.assertTrue(w.work(card, "kanban_block", reason="The disk is full.", kind="needs_input")["ok"])
        [action] = [a for a in w.asks(j.id) if a["kind"] == "decide"]
        self.assertEqual(w.press(action, note="I made room.")[0], 201)
        w.tick()
        self.assertEqual(w.card(card).status, "ready")
        self.assertIn("I made room.", w.said(card))

    def test_a_pause_holds_the_worker_until_it_ends(self) -> None:
        w, j, card = self.asking()
        answer = w.offers(j.id, "question")["a"]
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.assertEqual(self.pressed(w, answer), 201)
        w.tick()
        self.assertNotEqual(w.card(card).status, "ready")
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual(w.card(card).status, "ready")

    def test_after_a_long_pause_the_first_turn_lets_the_worker_go_on(self) -> None:
        w, j, card = self.asking()
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
        now = time.time
        with mock.patch("time.time", lambda: now() + 6 * 3600):  # an answer that waited for hours is tried less often
            w.tick()
            self.assertEqual(self.went_on(card), 0)
            self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
            w.tick()
        self.assertEqual(self.went_on(card), 1)

    def test_the_question_on_the_card_is_the_one_in_the_terminal(self) -> None:
        w, j, card = self.asking()
        shown: Any = w.owner("questions")
        self.assertIn("Which constant?", json.dumps(shown))
        self.assertEqual(len(shown["questions"]), 1)


class TestItHoldsWhenThingsGoWrong(AskedCase):
    def test_a_crash_at_any_moment_answers_once_or_not_at_all(self) -> None:
        """The ledger stops taking writes at the nth one, as when the process dies there. Then everything works again."""
        real = ledger.append
        for nth in range(1, 6):
            with self.subTest(nth=nth):
                w, j, card = self.asking()
                answer, done = w.offers(j.id, "question")["b"], 0

                def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                    nonlocal done
                    done += 1
                    if done >= nth:
                        raise ledger.LedgerUnavailable("The process is gone.")
                    return real(*args, **kw)
                with mock.patch.object(ledger, "append", append):
                    self.pressed(w, answer)
                    w.tick()
                w.tick()
                if not self.made(j):
                    self.assertEqual((w.card(card).status, self.went_on(card), w.said(card).count(NOTE)), ("blocked", 0, 0))
                    self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
                with w.messages():
                    self.goes_on_once(w, card)
                self.assertEqual(self.made(j), ["b"])
                ends = {e.data["outcome"] for e in ledger.read(j.id) if e.type == "action.settled"}
                code, again = w.press(answer.action, note=NOTE)
                self.assertEqual((ends, code, again["delivery"]), ({"done"}, 200, "done"), "a Card that went on is never reported as one that did not")

    def test_a_card_that_could_not_be_let_go_on_gets_the_answer_once(self) -> None:
        """The answer is on the Card, and the process dies before the host lets it go on."""
        w, j, card = self.asking()
        with mock.patch.object(guarded_resume, "resume_saved_wait", return_value=guarded_resume.ResumeOutcome("refused", "unavailable")):
            self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
            w.tick()
        self.assertEqual((w.card(card).status, w.said(card).count(NOTE)), ("blocked", 1))
        self.goes_on_once(w, card)

    def test_an_answer_never_reaches_a_later_question(self) -> None:
        """The answer had to wait, somebody else let the Card go on, and its worker stopped with something new."""
        w, j, card = self.asking()
        answer = w.offers(j.id, "question")["b"]
        with unknown_hermes():
            self.assertEqual(self.pressed(w, answer), 201)
            self.assertTrue(_host(lambda kb, conn: kb.unblock_task(conn, card)))
            w.question(card, "Which file?")
        for _ in range(2):
            w.tick()
        # Hermes holds a Card that stops a second time in triage. No answer lets it go on from there yet (S6).
        self.assertEqual((w.card(card).status, self.went_on(card), w.said(card).count(NOTE)), ("triage", 1, 0))
        self.assertEqual(w.press(answer.action, note=NOTE)[1]["delivery"], "refused", "the owner reads that it came too late")
        self.assertEqual(w.waiting(), [(j.id, "question")], "the new question still waits for the owner")

    def test_a_question_that_could_not_be_asked_is_asked_later(self) -> None:
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The process is gone.")):
            w, j, card = self.asking()
        for _ in range(2):
            w.tick()
        self.assertEqual(set(w.offers(j.id, "question")), {"a", "b"})
        self.assertEqual([about for _, about in w.waiting()], ["question"])

    def test_after_a_hermes_update_the_owner_can_still_answer_and_the_answer_is_kept(self) -> None:
        w, j, card = self.asking()
        with unknown_hermes():
            w.tick()
            offers = w.offers(j.id, "question")
            self.assertEqual(set(offers), {"a", "b"}, "an update must not hide the question")
            self.assertEqual(self.pressed(w, offers["b"]), 201)
            for _ in range(2):
                w.tick()
            self.assertEqual((w.card(card).status, self.went_on(card), w.said(card).count(NOTE)), ("blocked", 0, 0), "nothing is done that was not checked")
            shown = json.dumps(w.api("GET", "/v2/inbox")[1]) + json.dumps(j.shown())
            self.assertIn("Hermes", shown, "the screens say why the worker has not gone on")
            self.assertTrue([c for c in w.owner("doctor")["checks"] if not c["ok"] and "Hermes" in json.dumps(c) and "answer" in json.dumps(c).lower()], "doctor says it too")
        self.goes_on_once(w, card)

    def test_an_answer_that_waits_long_for_a_hermes_version_is_told(self) -> None:
        """Nothing Factonio does can end that wait, so the owner has to know what does."""
        w, j, card = self.asking()
        with unknown_hermes():
            self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
            w.tick()
            self.assertNotIn("stuck", [about for _, about in w.waiting()], "not at once")
            with w.later(hours=2):
                w.tick()
                self.assertEqual(w.waiting(), [(j.id, "stuck")])
                [told] = [i["sentence"] for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"]]
                self.assertIn("Letting the worker continue with your answer has been waiting since", told)
                self.assertIn("until you update Factonio", told)
        with w.later(hours=9):
            self.goes_on_once(w, card)
            self.assertNotIn("stuck", [about for _, about in w.waiting()], "it goes away by itself")

    def test_a_board_that_cannot_be_read_keeps_the_question(self) -> None:
        w, j, card = self.asking()
        answer, board = w.offers(j.id, "question")["b"], resolve_kanban_db_path()
        board.chmod(0)
        try:
            self.assertEqual(self.pressed(w, answer), 503, "the owner is told to try again")
        finally:
            board.chmod(0o600)
        self.assertEqual(self.made(j), [])
        with mock.patch("factonio.orchestrator.worker_questions.open_board_ro", side_effect=sqlite3.OperationalError("disk I/O error")):
            w.tick()  # the dispatcher reads its board, and the look at this Card fails
        w.tick()
        self.assertEqual(w.offers(j.id, "question")["b"].action["pins"], answer.action["pins"])
        self.assertEqual(self.pressed(w, answer), 201)
        self.goes_on_once(w, card)

    def test_a_card_that_somebody_else_let_go_on_is_not_answered(self) -> None:
        w, j, card = self.asking()
        answer = w.offers(j.id, "question")["b"]
        self.assertTrue(_host(lambda kb, conn: kb.unblock_task(conn, card)))
        self.assertEqual(self.pressed(w, answer), 409)
        w.tick()
        self.assertEqual((w.offers(j.id, "question"), w.waiting(), self.made(j)), ({}, [], []))
        self.assertEqual((self.went_on(card), w.said(card).count(NOTE)), (1, 0))

    def test_whoever_runs_the_work_hears_when_the_worker_finishes(self) -> None:
        """Also when the subscription to this Card was lost. The one to the first Card says who runs the work."""
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        j.define()
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        card = j.ready("build").id
        w.question(card)
        _host(lambda kb, conn: (conn.execute("DELETE FROM kanban_notify_subs WHERE task_id=?", (card,)), conn.commit()))
        self.assertEqual(w.hears(card), [])
        self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
        self.goes_on_once(w, card)
        self.assertEqual(w.hears(card), [SESSION])

    def test_only_the_card_that_asked_goes_on(self) -> None:
        w, j, card = self.asking()
        k, other = self.asks(w, "Another one")
        self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
        self.goes_on_once(w, card)
        self.assertEqual((w.card(other).status, self.went_on(other)), ("blocked", 0))
        self.assertEqual(set(w.offers(k.id, "question")), {"a", "b"})


class TestWhatTheOwnerReads(AskedCase):
    def test_the_screens_and_the_terminal_say_the_same(self) -> None:
        w, j, card = self.asking()
        [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"]]
        self.assertEqual((item["card_id"], item["workstream"], j.shown()["status"]), (card, j.id, "needs_you"))
        shown = json.dumps(item)
        for part in ("Which constant?", "Two exist.", "Takes option a.", "Takes option b.", "It is named."):
            self.assertIn(part, shown)
        question = w.offers(j.id, "question")["a"].action["pins"]["question"]
        code, opened = w.api("GET", f"/v2/questions/{question}")
        self.assertEqual((code, opened["sentence"]), (200, item["sentence"]))


class TestWhoMayAnswer(AskedCase):
    def test_neither_an_agent_nor_a_worker_can(self) -> None:
        w, j, card = self.asking()
        answer = w.offers(j.id, "question")["b"]
        pins = answer.action["pins"]
        argv = ("decide", pins["question"], "--option", pins["option"], "--note", NOTE)
        for said in (w.owner(*argv), w.agent_types(*argv)):
            self.assertNotEqual(said["exit"], 0)
        with w.as_worker(card):
            self.assertEqual(self.pressed(w, answer), 403)
        w.tick()
        self.assertEqual((self.made(j), w.card(card).status, self.went_on(card)), ([], "blocked", 0))
        self.assertEqual(w.owner_types(*argv)["exit"], 0)
        self.goes_on_once(w, card)


if __name__ == "__main__":
    unittest.main()
