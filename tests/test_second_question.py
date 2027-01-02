"""Repeated worker stops, through the real worker, decision and dispatcher surfaces."""

from __future__ import annotations

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest import mock

from tests._promise_world import _host, nothing_is_asked
from tests.test_v2_trail_ledger import _unlocked
from tests.test_worker_choice import AskedCase
from factonio import ledger
from factonio.foundation import store_kanban
from factonio.foundation.vocabulary import StateUnknown
from factonio.orchestrator import guarded_resume as guard
from factonio.orchestrator.actions import receipt
from factonio.projections import worker_wait


LOOP_HOLD = find_spec("hermes_cli.kanban_triage") is not None


class TestAQuestionFromBefore(AskedCase):
    """Until #980 a question did not say how often its Card had stopped. An update finds such questions open or just answered."""

    def without_the_count(self) -> None:
        with _unlocked() as db:
            db.execute("UPDATE events SET data=json_remove(data,'$.facts.recurrences')")

    def test_it_can_still_be_answered(self) -> None:
        w, job, card = self.asking()
        self.enterContext(w.messages())
        self.without_the_count()
        self.assertEqual(w.press(w.offers(job.id, "question")["a"].action)[0], 201)
        self.assertEqual(w.card(card).status, "ready")

    def test_its_saved_answer_still_arrives(self) -> None:
        w, job, card = self.asking()
        self.enterContext(w.messages())
        with mock.patch.object(guard, "resume_saved_wait", side_effect=KeyboardInterrupt):
            self.assertEqual(w.press(w.offers(job.id, "question")["a"].action)[0], 201)
        self.assertEqual(w.card(card).status, "blocked")
        self.without_the_count()
        w.tick()
        self.assertEqual((w.card(card).status, w.said(card).count("Owner's answer:"), self.went_on(card)), ("ready", 1, 1))


class TestSecondQuestion(AskedCase):
    def setUp(self) -> None:
        self.w, self.job, self.card = self.asking()
        self.enterContext(self.w.messages())
        self.first = self.w.offers(self.job.id, "question")["a"].action
        self.assertEqual(self.w.press(self.first)[0], 201)
        self.original = self.w.card(self.card)

    def inbox(self) -> dict[str, Any]:
        code, page = self.w.api("GET", "/v2/inbox")
        self.assertEqual(code, 200)
        [item] = [i for i in page["items"] if i["card_id"] == self.card]
        return dict(item)

    def chat(self, key: str) -> dict[str, Any]:
        code, item = self.w.api("GET", f"/v2/questions/{key}")
        self.assertEqual(code, 200)
        return dict(item)

    def ask_again(self, text: str = "Which file?", status: str = "triage") -> tuple[dict[str, Any], dict[str, Any]]:
        self.w.question(self.card, text)
        self.assertEqual(self.w.card(self.card).status, status)
        item = self.inbox()
        self.assertEqual([a["pins"]["option"] for a in item["actions"] if a["enabled"]], ["a", "b"])
        key = item["actions"][0]["pins"]["question"]
        chat = self.chat(key)
        self.assertEqual(chat["actions"], item["actions"])
        [cli] = self.w.owner("questions")["questions"]
        self.assertEqual((cli["question_id"], cli["question"], chat["sentence"], item["intervention"]["headline"]),
                         (key, text, text, text))
        return item["actions"][0], chat["actions"][1]

    def check_releases(self, count: int) -> None:
        card = self.w.card(self.card)
        self.assertEqual((card.title, card.body, card.assignee), (self.original.title, self.original.body, self.original.assignee))
        events = _host(lambda kb, db: list(map(tuple, db.execute(
            "SELECT kind,payload FROM task_events WHERE task_id=? AND kind IN "
            "('unblocked','specified','triage_escalation_recovered') ORDER BY id", (self.card,)))))
        expected = ["unblocked"]
        for number in range(1, count + 1):
            if not LOOP_HOLD:
                expected.append("specified")
            elif number % 2:
                expected.extend(["triage_escalation_recovered", "specified"])
            else:
                expected.append("unblocked")
        self.assertEqual(events, [(kind, None) for kind in expected])
        self.assertEqual(self.w.said(self.card).count("Owner's answer:"), count + 1)
        answers = [e for e in ledger.read(self.job.id) if e.type == "decision.made" and e.data["kind"] == "worker_question"]
        self.assertEqual(len(answers), count + 1)
        self.assertEqual(len({e.cause for e in answers}), count + 1)

    def test_second_and_third_in_inbox_chat_and_terminal(self) -> None:
        old = self.first
        for number, surface in enumerate(("inbox", "chat", "terminal"), 1):
            # Explicit recovery clears the counter on 1.1.3, so question three is a fresh block.
            status = "blocked" if LOOP_HOLD and number == 2 else "triage"
            inbox, chat = self.ask_again(f"Which file for {surface}?", status)
            key = inbox["pins"]["question"]
            self.assertNotEqual(key, old["pins"]["question"])
            self.assertEqual(self.chat(old["pins"]["question"])["actions"], [])
            self.assertEqual(self.w.press(old)[0], 200)
            self.assertEqual(self.w.card(self.card).status, status)
            if surface == "terminal":
                self.assertEqual(self.w.owner_types("decide", key, "--option", "b")["exit"], 0)
            else:
                old = inbox if surface == "inbox" else chat
                self.assertEqual([self.w.press(old)[0] for _ in range(2)], [201, 200])
            self.assertEqual(self.w.card(self.card).status, "ready")
            self.check_releases(number)

    def test_two_screens_choose_different_answers_at_once(self) -> None:
        pair = self.ask_again()
        start = Barrier(2)

        def press(action: dict[str, Any]) -> int:
            start.wait(10)
            return self.w.press(action)[0]

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(press, pair)), [201, 409])
        self.w.tick()
        self.check_releases(1)
        self.assertEqual(self.w.card(self.card).status, "ready")

    def test_parent_holds_the_saved_answer_not_another_question(self) -> None:
        _, chat = self.ask_again()
        parent = self.w.start(title="Prepare input").ready("build").id
        _host(lambda kb, db: kb.link_tasks(db, parent, self.card))
        code, reply = self.w.press(chat)
        self.assertEqual((code, reply["delivery"], self.w.card(self.card).status), (201, "pending", "todo"))
        self.w.tick()
        for message in (reply["message"], self.chat(chat["pins"]["question"])["sentence"], self.inbox()["sentence"]):
            self.assertIn("parent", message.lower())
        self.check_releases(1)
        _host(lambda kb, db: kb.complete_task(db, parent, summary="Prepared"))
        _host(lambda kb, db: kb.recompute_ready(db))
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.assertIn("resumed", self.chat(chat["pins"]["question"])["sentence"])
        self.w.tick()  # the separate session notification
        self.assertEqual(self.w.press(chat)[1]["delivery"], "done")
        self.check_releases(1)

    def test_pause_keeps_the_answer_without_releasing(self) -> None:
        inbox, _ = self.ask_again()
        self.assertTrue(self.w.owner("pause", self.job.id)["paused"])
        code, result = self.w.press(inbox)
        self.assertEqual(code, 201)
        self.assertIn("paused", result["message"].lower())
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "triage")
        self.assertEqual(self.made(self.job).count("a"), 2)
        self.assertIn("paused", self.inbox()["sentence"].lower())
        self.assertEqual(self.w.owner_types("resume", self.job.id)["exit"], 0)
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.check_releases(1)

    def test_missed_hook_and_crash_after_comment(self) -> None:
        with nothing_is_asked():
            self.w.question(self.card, "Where next?")
        self.w.tick()
        item = self.inbox()
        self.assertEqual(len(item["actions"]), 2)
        with mock.patch.object(guard, "resume_saved_wait", side_effect=KeyboardInterrupt):
            self.assertEqual(self.w.press(item["actions"][0])[0], 201)
        self.assertEqual(self.w.card(self.card).status, "triage")
        self.assertEqual(self.w.said(self.card).count("Where next?"), 1)
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.w.tick()
        self.check_releases(1)

    def test_no_second_release_after_a_crash_or_an_unrelated_promotion(self) -> None:
        inbox, _ = self.ask_again()
        other = self.w.start(title="Unrelated work").ready("build").id
        _host(lambda kb, db: db.execute("UPDATE tasks SET status='todo' WHERE id=?", (other,)))
        resume = guard.resume_saved_wait

        def interrupted(wait: Any) -> None:
            resume(wait)
            raise KeyboardInterrupt

        with mock.patch.object(guard, "resume_saved_wait", interrupted):
            self.assertEqual(self.w.press(inbox)[0], 201)
        self.assertEqual((self.w.card(self.card).status, self.w.card(other).status), ("todo", "todo"))
        self.check_releases(1)
        self.w.tick()
        self.assertIn("readiness", self.inbox()["sentence"])
        _host(lambda kb, db: kb.recompute_ready(db))
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.check_releases(1)

    def test_changed_wait_has_no_button_even_before_the_next_turn(self) -> None:
        inbox, _ = self.ask_again()
        _host(lambda kb, db: kb.add_comment(db, self.card, "reviewer", "Still waiting."))
        def change(sql: str) -> None:
            _host(lambda kb, db: db.execute(sql, (self.card,)))

        for table, field, wrong, original, where in (
                ("tasks", "worker_pid", "7", "NULL", "id=?"),
                ("task_runs", "status", "'running'", "'blocked'", "task_id=?"),
                ("tasks", "block_recurrences", "9", "2", "id=?"),
                ("task_events", "payload", "json_set(payload,'$.limit',3)", "json_set(payload,'$.limit',2)",
                 "task_id=? AND kind='block_loop_detected'")):
            with self.subTest(field):
                self.assertEqual(len(self.inbox()["actions"]), 2)
                change(f"UPDATE {table} SET {field}={wrong} WHERE {where}")
                self.assertEqual(self.inbox()["actions"], [])
                self.assertIn("check", self.inbox()["intervention"]["why"].lower())
                self.assertEqual(self.chat(inbox["pins"]["question"])["actions"], [])
                self.assertEqual(self.w.owner("questions")["questions"], [])
                change(f"UPDATE {table} SET {field}={original} WHERE {where}")
        change("UPDATE tasks SET claim_lock='busy' WHERE id=?")
        self.assertEqual(self.w.press(inbox)[0], 409)
        self.check_releases(0)

    def test_a_board_that_cannot_be_read_offers_nothing_and_loses_nothing(self) -> None:
        inbox, _ = self.ask_again()
        key = inbox["pins"]["question"]
        unread = mock.patch.object(worker_wait, "open_board_ro", side_effect=OSError("disk"))
        with unread:
            self.assertEqual(self.inbox()["actions"], [])
            self.assertEqual(self.w.api("GET", f"/v2/questions/{key}")[0], 503)
            said = self.w.owner("questions")
            self.assertEqual((said["ok"], said["blocked_by"], said["exit"], "questions" in said), (False, "state_unknown", 1, False))
        self.assertEqual(len(self.inbox()["actions"]), 2, "the question comes back with the board")
        with mock.patch.object(guard, "resume_saved_wait", side_effect=KeyboardInterrupt):
            self.assertEqual(self.w.press(inbox)[0], 201)
        with unread:
            self.assertIn("cannot check the pause yet", self.w.press(inbox)[1]["message"])
        self.w.tick()
        self.check_releases(1)

    def test_an_answer_that_waits_on_another_board_says_so_and_breaks_nothing(self) -> None:
        inbox, _ = self.ask_again()
        with mock.patch.object(guard, "resume_saved_wait", side_effect=KeyboardInterrupt):
            self.assertEqual(self.w.press(inbox)[0], 201)
        elsewhere = store_kanban.WorkstreamOnOtherBoard(self.job.id, "shop", "default")
        gate = store_kanban.gate_state
        with mock.patch.object(store_kanban, "gate_state", side_effect=lambda conn, stream: self.raises(elsewhere) if stream == self.job.id else gate(conn, stream)):
            self.assertIn("waiting on board shop", self.inbox()["sentence"])
            self.assertIn("waiting on board shop", self.w.press(inbox)[1]["message"])
        self.w.tick()
        self.check_releases(1)

    def raises(self, error: Exception) -> Any:
        raise error

    def test_a_saved_answer_is_never_reported_as_lost(self) -> None:
        """The answer is in the ledger. Only reading it back fails."""
        with mock.patch.object(ledger, "read", side_effect=StateUnknown("The ledger is busy.", self.job.id)):
            self.assertEqual(receipt(self.job.id, "e_saved", False), {"message": "Decision recorded.", "delivery": None})

    def test_guard_vetoes_text_edits_in_the_release_transaction(self) -> None:
        inbox, _ = self.ask_again()

        host = guard._qualified_host()

        def edit(db: Any, card: str, **kwargs: Any) -> bool:
            return host.specify(db, card, title="Wrong title", body="Wrong body", assignee="other", **kwargs)

        with mock.patch.object(guard, "_qualified_host", return_value=host._replace(specify=edit)):
            self.assertEqual(self.w.press(inbox)[1]["delivery"], "pending")
        self.assertEqual(self.w.card(self.card).status, "triage")
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.check_releases(1)

    def test_guard_rechecks_the_stop_after_preflight(self) -> None:
        inbox, _ = self.ask_again()
        host = guard._qualified_host()

        def race(db: Any, card: str, **kwargs: Any) -> bool:
            _host(lambda kb, other: other.execute("UPDATE tasks SET worker_pid=7 WHERE id=?", (card,)))
            return host.specify(db, card, **kwargs)

        with mock.patch.object(guard, "_qualified_host", return_value=host._replace(specify=race)):
            self.assertEqual(self.w.press(inbox)[1]["delivery"], "refused")
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "triage")
        self.assertEqual(self.inbox()["actions"], [])

    def released_as_1_1_3_does(self, first: str = "status='todo'", reset: str = "block_kind=NULL, block_recurrences=0", *, known: bool = True) -> Any:
        """Hermes v1.1.3's own steps with a Card that it parked, on whatever Hermes runs here: CI has an older one."""
        def specify(db: Any, card: str, **_: Any) -> bool:
            from hermes_cli import kanban_db as kb
            with kb.write_txn(db):
                db.execute(f"UPDATE tasks SET {first} WHERE id=? AND status='triage'", (card,))
                db.execute(f"UPDATE tasks SET {reset} WHERE id=?", (card,))
                kb._append_event(db, card, "triage_escalation_recovered", None)
                kb._append_event(db, card, "specified", None)
            kb.recompute_ready(db)
            return True

        host = guard._qualified_host()
        return mock.patch.object(guard, "_qualified_host", return_value=host._replace(specify=specify, loop_park=known))

    def test_the_counter_that_a_newer_hermes_resets_first(self) -> None:
        inbox, _ = self.ask_again()
        with self.released_as_1_1_3_does():
            self.assertEqual(self.w.press(inbox)[0], 201)
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.w.tick()
        self.assertEqual(self.w.press(inbox)[1]["delivery"], "done")
        events = _host(lambda kb, db: [r[0] for r in db.execute("SELECT kind FROM task_events WHERE task_id=? AND kind IN "
                                                                "('specified','triage_escalation_recovered')", (self.card,))])
        self.assertEqual((events, self.w.said(self.card).count("Owner's answer:")), (["triage_escalation_recovered", "specified"], 2))

    def test_any_other_change_to_the_counter_is_refused(self) -> None:
        inbox, _ = self.ask_again()
        for change in ({"reset": "block_kind=NULL, block_recurrences=1"}, {"reset": "block_kind='capability', block_recurrences=0"},
                       {"reset": "status='ready', block_kind=NULL, block_recurrences=0"}, {"reset": "title='Other', block_kind=NULL, block_recurrences=0"},
                       {"first": "status='todo', block_recurrences=0"}, {"first": "status='ready'"}, {"known": False}):
            with self.subTest(change), self.released_as_1_1_3_does(**change):
                self.w.press(inbox)
                self.assertEqual(self.w.card(self.card).status, "triage")
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.check_releases(1)

    @unittest.skipUnless(LOOP_HOLD, "Hermes before 1.1.3 has no restore_loop_triage")
    def test_hermes_restores_the_same_stop_after_the_answer(self) -> None:
        inbox, _ = self.ask_again()
        host = guard._qualified_host()
        restored = []

        def race(db: Any, card: str, **kwargs: Any) -> bool:
            # A pre-fix automatic writer leaked the held Card into todo. Hermes restores it without an event.
            _host(lambda kb, other: other.execute("UPDATE tasks SET status='todo' WHERE id=?", (card,)))
            _host(lambda kb, other: kb.recompute_ready(other))
            restored.append(self.w.card(card).status)
            return host.specify(db, card, **kwargs)

        resume = guard.resume_saved_wait
        outcomes = []

        def observe(wait: Any) -> guard.ResumeOutcome:
            outcome = resume(wait)
            outcomes.append(outcome)
            return outcome

        with mock.patch.object(guard, "_qualified_host", return_value=host._replace(specify=race)), \
                mock.patch.object(guard, "resume_saved_wait", observe):
            code, _ = self.w.press(inbox)
        self.assertEqual((code, restored, self.w.card(self.card).status), (201, ["triage"], "ready"))
        event = _host(lambda kb, db: db.execute("SELECT id FROM task_events WHERE task_id=? AND kind='specified'", (self.card,)).fetchone())
        self.assertEqual(outcomes, [guard.ResumeOutcome("released", "released", "todo", event[0])])
        self.w.tick()
        self.w.tick()
        self.assertEqual(self.w.press(inbox)[1]["delivery"], "done")
        self.check_releases(1)

    @unittest.skipUnless(LOOP_HOLD, "Hermes before 1.1.3 has no restore_loop_triage")
    def test_guard_does_not_restore_another_parked_card(self) -> None:
        inbox, _ = self.ask_again()
        other = self.w.start(title="Unrelated work").ready("build").id
        for turn in range(2):
            self.w.claim(other)
            self.assertTrue(_host(lambda kb, db: kb.block_task(db, other, reason="Missing tool", kind="capability")))
            if not turn:
                self.assertTrue(_host(lambda kb, db: kb.unblock_task(db, other)))
        self.assertEqual(self.w.card(other).status, "triage")
        _host(lambda kb, db: db.execute("UPDATE tasks SET status='todo' WHERE id=?", (other,)))
        # Hermes tries to restore the other hold during recompute. Only that second transaction rolls back.
        self.assertEqual(self.w.press(inbox)[1]["delivery"], "pending")
        self.assertEqual((self.w.card(self.card).status, self.w.card(other).status), ("todo", "todo"))
        self.check_releases(1)
        _host(lambda kb, db: kb.recompute_ready(db))
        self.w.tick()
        self.assertEqual((self.w.card(self.card).status, self.w.card(other).status), ("ready", "triage"))
        self.check_releases(1)

    @unittest.skipUnless(LOOP_HOLD, "Hermes before 1.1.3 has no separate triage modules")
    def test_changed_triage_source_keeps_the_answer_and_explains_the_wait(self) -> None:
        from hermes_cli.kanban_triage import hold, promote

        inbox, _ = self.ask_again()
        self.assertTrue(guard.host_supported())
        for module in (promote, hold):
            with self.subTest(module.__name__), tempfile.TemporaryDirectory() as tmp:
                copy = Path(tmp) / "changed.py"
                copy.write_bytes(Path(module.__file__).read_bytes() + b"\n# changed\n")
                with mock.patch.object(module, "__file__", str(copy)), mock.patch.object(module.__spec__, "origin", str(copy)):
                    self.assertFalse(guard.host_supported())
                    with self.assertRaisesRegex(guard.Refused, "host_unsupported"):
                        guard._qualified_host()
                    self.assertIn(guard.WAIT_FOR_HOST, self.w.press(inbox)[1]["message"])
                    self.w.tick()
                    self.assertEqual((self.w.card(self.card).status, self.w.said(self.card).count("Owner's answer:")), ("triage", 1))
        self.w.tick()
        self.assertEqual(self.w.card(self.card).status, "ready")
        self.check_releases(1)

    def test_another_triage_reason_never_uses_an_old_question(self) -> None:
        inbox, _ = self.ask_again()
        # A different person explicitly specifies this Card in Hermes, outside Factonio.
        if LOOP_HOLD:
            from hermes_cli.kanban_triage.promote import specify_triage_task
            self.assertTrue(_host(lambda kb, db: specify_triage_task(db, self.card, allow_loop_parked=True)))
        else:
            self.assertTrue(_host(lambda kb, db: kb.specify_triage_task(db, self.card)))
        for _ in range(2):
            self.w.claim(self.card)
            self.assertTrue(_host(lambda kb, db: kb.block_task(db, self.card, reason="Which file?", kind="capability")))
            if self.w.card(self.card).status == "blocked":
                self.assertTrue(_host(lambda kb, db: kb.unblock_task(db, self.card)))
        self.assertEqual(self.w.card(self.card).status, "triage")
        self.assertEqual(self.chat(inbox["pins"]["question"])["actions"], [])
        self.assertEqual(self.w.press(inbox)[0], 409)
        self.w.tick()
        self.assertNotIn('"kind": "decide"', json.dumps(self.w.asks(self.job.id)))
        self.assertEqual((self.w.card(self.card).status, self.made(self.job)), ("triage", ["a"]))
