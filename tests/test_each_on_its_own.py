"""What goes wrong with one Workstream, question or action waits for its own next turn. Every other one goes on in this turn."""

from __future__ import annotations

import os
import subprocess
import unittest
from contextlib import contextmanager
from typing import Any, Iterator
from unittest import mock

from factonio import ledger
from factonio.foundation.store_kanban import resolve_kanban_db_path
from factonio.orchestrator import actions, decisions, handoffs, worker_questions
from tests._promise_world import Work, World, _host, nothing_is_asked, world
from tests.test_plan_typed import TypedCase

TELEGRAM_GROUP = "-1001234567"  # a chat Hermes can start work from, whose key cannot receive an answer


@contextmanager
def other_board() -> Iterator[None]:
    with mock.patch.dict(os.environ, HERMES_KANBAN_BOARD="other", HERMES_KANBAN_DB=str(resolve_kanban_db_path("other"))):
        _host(lambda kb, conn: None)
        yield


def fails_for(stream: str, real: Any, error: Exception) -> Any:
    def call(subject: Any, *args: Any, **kw: Any) -> Any:
        if (subject if isinstance(subject, str) else subject.asked.stream) == stream:
            raise error
        return real(subject, *args, **kw)
    return call


def stuck(look: Any, error: Exception, only: str = "") -> Any:
    def call(action: Any) -> Any:
        if only in ("", action.stream):
            raise error
        return look(action)
    return call


class OwnCase(TypedCase):
    def asked(self, stream: str, kind: str) -> int:
        return sum(e.type == "decision.asked" and e.data["kind"] == kind for e in ledger.read(stream))

    def lost_question(self, w: World, title: str) -> Work:
        """Its worker stopped with a question, and the process was gone before the owner was asked."""
        j = w.start(title=title)
        with nothing_is_asked():
            w.question(j.ready("build").id)
        self.assertEqual(self.asked(j.id, "worker_question"), 0)
        return j


class TestQuestions(OwnCase):
    def test_a_session_that_cannot_be_answered(self) -> None:
        w: World = self.enterContext(world())
        other = self.lost_question(w, "Other value")
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        made = w.tool_from(TELEGRAM_GROUP, "factonio_start", repo=w.name, request="Set VALUE to 2.", mode="feature", title="From a group")
        self.assertTrue(made.get("ok"), made)
        group = Work(w, made["workstream"], made)
        self.assertTrue(group.define()["ok"])
        w.tick()
        self.assertEqual(self.asked(other.id, "worker_question"), 1, "the other Workstream is not held up")
        self.assertEqual(self.asked(group.id, "plan"), 1, "the owner is asked, though no session hears the answer")
        self.assertTrue(w.offers(group.id, "plan")["approve"].press().taken)

    def test_any_error_stops_only_its_own_workstream(self) -> None:
        for error in (RuntimeError("a host bug"), KeyError("card_id"), subprocess.TimeoutExpired("git", 30)):
            with self.subTest(error=error), world() as w:
                broken, other = self.lost_question(w, "First value"), self.lost_question(w, "Other value")
                with mock.patch.object(handoffs, "starting_session", fails_for(broken.id, handoffs.starting_session, error)):
                    w.tick()
                self.assertEqual(self.asked(other.id, "worker_question"), 1)
                self.assertEqual(self.asked(broken.id, "worker_question"), 0)
                w.tick()
                self.assertEqual(self.asked(broken.id, "worker_question"), 1, "its own next turn asks")

    def test_an_error_in_an_open_question_does_not_stop_what_is_due(self) -> None:
        w: World = self.enterContext(world())
        broken = w.start(title="First value")
        w.question(broken.ready("build").id)
        other = self.lost_question(w, "Other value")
        with mock.patch.object(decisions, "check_question", fails_for(broken.id, decisions.check_question, RuntimeError("a host bug"))):
            w.tick()
        self.assertEqual(self.asked(other.id, "worker_question"), 1)
        self.assertTrue(w.offers(broken.id, "question")["a"].press().taken, "it stays open")

    def test_an_error_in_one_plan_does_not_stop_another(self) -> None:
        w: World = self.enterContext(world())
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        plans = [w.start(mode="feature", title=title) for title in ("First value", "Other value")]
        with nothing_is_asked():
            for j in plans:
                j.define()
        broken, other = plans
        self.assertEqual([self.asked(j.id, "plan") for j in plans], [0, 0])
        with mock.patch.object(handoffs, "review_facts", fails_for(broken.id, handoffs.review_facts, RuntimeError("a host bug"))):
            w.tick()
        self.assertEqual([self.asked(j.id, "plan") for j in plans], [0, 1])
        w.tick()
        self.assertEqual([self.asked(j.id, "plan") for j in plans], [1, 1])


    def test_what_lives_on_another_board_is_left_to_it_without_a_word(self) -> None:
        w: World = self.enterContext(world())
        j, lost = w.start(title="First value"), self.lost_question(w, "Other value")
        w.question(j.ready("build").id)
        before = [ledger.read(s.id) for s in (j, lost)]
        with other_board(), self.assertNoLogs("factonio.orchestrator", "WARNING"):
            w.tick()
        self.assertEqual([ledger.read(s.id) for s in (j, lost)], before)
        w.tick()
        self.assertEqual(self.asked(lost.id, "worker_question"), 1)
        self.assertTrue(w.offers(j.id, "question")["a"].press().taken)


class TestDamage(OwnCase):
    def test_a_damaged_record_stops_neither_the_turn_nor_the_pause_of_another(self) -> None:
        from tests.test_v2_trail_ledger import _unlocked

        w: World = self.enterContext(world())
        bad, good = w.start(title="Bad value"), w.start(title="Good value")
        with _unlocked() as conn:
            conn.execute("UPDATE events SET data='{' WHERE stream=? AND n=(SELECT max(n) FROM events WHERE stream=?)", (bad.id, bad.id))
        with self.assertLogs("factonio.orchestrator.actions", "WARNING"):
            self.assertEqual(list(actions.turn_histories("request.accepted")), [good.id], "a turn goes on with what it can read")
        self.assertEqual(w.owner("pause", good.id)["exit"], 0)
        refused = w.owner("pause", bad.id)
        self.assertNotEqual(refused["exit"], 0)
        self.assertIn("unreadable", refused["error"])


class TestActions(OwnCase):
    def test_a_stuck_command_stops_neither_the_answer_nor_the_others(self) -> None:
        """Git that never answers, or any other fault, while an answer is carried out."""
        for error in (subprocess.TimeoutExpired("git", 30), RuntimeError("a host bug")):
            with self.subTest(error=error), world() as w:
                both = [w.start(title=title) for title in ("First value", "Other value")]
                for j in both:
                    w.question(j.ready("build").id)
                broken, other = both
                look = worker_questions.WorkerRelease.look
                with mock.patch.object(worker_questions.WorkerRelease, "look", stuck(look, error)):
                    for j in both:
                        got = w.offers(j.id, "question")["a"].press()
                        self.assertTrue(got.taken, got)
                self.assertEqual([len(j.cards("build", "blocked")) for j in both], [1, 1])
                with mock.patch.object(worker_questions.WorkerRelease, "look", stuck(look, error, broken.id)):
                    w.tick()
                self.assertEqual([len(j.cards("build", "ready")) for j in both], [0, 1])

    def test_the_wrong_board_uses_up_no_attempt(self) -> None:
        """Hermes ticks every board, the default one first. A landing that was cut off is finished on its own board's turn."""
        w: World = self.enterContext(world())
        j = w.start()
        self.assertTrue(j.build(2)["ok"])
        j.review()
        before = w.tip()
        w.landing_dies("before")
        w.owner_dies(*j.landing())
        self.assertEqual([e.data["kind"] for e in ledger.outstanding(ledger.read(j.id))], ["land"])
        with w.later(hours=2):  # by now it is tried once in two minutes, not on every turn
            with other_board():
                w.tick()
            self.assertEqual(w.tip(), before)
            w.tick()
        self.assertNotEqual(w.tip(), before)
        self.assertEqual(ledger.outstanding(ledger.read(j.id)), [])


if __name__ == "__main__":
    unittest.main()
