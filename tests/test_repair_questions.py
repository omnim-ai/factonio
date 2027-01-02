"""The dispatcher can recover a lost handoff without asking the forge on every turn."""

import importlib.util
import sys
import types
import unittest
from unittest import mock

from tests._promise_world import SESSION, _host
from tests.test_limit_choice import LimitCase, ledger


class TestRepairHandoff(LimitCase):
    def test_triage_returns_to_the_queue_but_cannot_pass_an_unfinished_parent(self):
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.amend("app.VALUE is 3.")

        def triage(kb, conn):
            parent = kb.create_task(conn, title="Before the amendment")
            kb.link_tasks(conn, parent, card)
            with conn:
                conn.execute("UPDATE tasks SET status='triage' WHERE id=?", (card,))

        _host(triage)
        self.assertEqual(w.card(card).status, "triage")
        self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["keep"], "Keep two.")[0], 201)
        w.tick()
        self.assertEqual(w.card(card).status, "todo")
        self.assertFalse(_host(lambda kb, conn: kb.promote_task(conn, card, actor="owner"))[0])
        self.assertEqual(w.said(card).count("Keep two."), 1)
        self.assertFalse(w.offers(j.id, "promise"))

    def second_change(self):
        """One Card asks to change the promise, is answered, and asks again: Hermes parks it in triage."""
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.amend("app.VALUE is 3.")
        self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["keep"], "Keep two.")[0], 201)
        w.tick()
        self.assertEqual(w.card(card).status, "ready")
        w.claim(card)
        j.edit_plan("app.VALUE is 3.", "app.VALUE is 4.")
        self.assertFalse(j.hand_off(card).get("ok"))
        headline = "May the promise become: app.VALUE is 4."
        self.assertTrue(w.work(card, "factonio_request_intervention", kind="blocker", headline=headline, why="It is computed.").get("ok"))
        self.assertTrue(w.work(card, "kanban_block", reason=headline, kind="needs_input").get("ok"))
        self.assertEqual(w.card(card).status, "triage")
        return w, j, card

    def answered_again(self, w, j, card):
        self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["keep"], "Keep two again.")[0], 201)
        w.tick()
        w.tick()
        self.assertEqual((w.card(card).status, w.said(card).count("Keep two again.")), ("ready", 1))

    def test_a_second_change_of_the_promise_on_one_card_is_answered(self):
        self.answered_again(*self.second_change())

    @unittest.skipIf(importlib.util.find_spec("hermes_cli.kanban_triage"), "this Hermes has the real one")
    def test_a_second_change_is_answered_where_hermes_holds_the_card_for_a_person(self):
        """Hermes v1.1.3: the function lives in another module and refuses without `allow_loop_parked`. CI has an older one."""
        from hermes_cli import kanban_db

        w, j, card = self.second_change()
        real, asked = kanban_db.specify_triage_task, []

        def specify(conn, task, *, allow_loop_parked=False):
            asked.append(allow_loop_parked)
            return allow_loop_parked and real(conn, task)

        package, module = types.ModuleType("hermes_cli.kanban_triage"), types.ModuleType("hermes_cli.kanban_triage.promote")
        module.specify_triage_task = specify
        with mock.patch.dict(sys.modules, {package.__name__: package, module.__name__: module}), mock.patch.object(kanban_db, "specify_triage_task"):
            del kanban_db.specify_triage_task
            self.answered_again(w, j, card)
        self.assertEqual(asked, [True])

    def test_a_missing_subscription_is_repaired_on_replay_without_redirecting_it(self):
        w, j = self.at_limit()
        before = self.cards(j)
        with mock.patch("hermes_cli.kanban_db_notify.add_notify_sub", side_effect=OSError("lost subscription")):
            self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["one more Build"])[0], 201)
        [card] = set(self.cards(j)) - set(before)
        self.assertEqual(w.hears(card), [])
        with mock.patch.dict("os.environ", {"HERMES_SESSION_KEY": "an-observer"}):
            w.tick()
            w.tick()
        self.assertEqual(set(self.cards(j)) - set(before), {card})
        self.assertEqual(w.hears(card), [SESSION])

    def test_a_replay_does_not_turn_wakes_back_on(self):
        w, j = self.at_limit()
        before = self.cards(j)
        real = ledger.append

        def fail_settlement(*args, **kwargs):
            if set(self.cards(j)) - set(before):
                raise ledger.LedgerUnavailable("Lost settlement")
            return real(*args, **kwargs)

        with mock.patch.object(ledger, "append", fail_settlement):
            self.pressed(w, w.offers(j.id, "limit")["another approach"])
        [card] = set(self.cards(j)) - set(before)
        self.assertEqual(w.hears(card), [SESSION])

        def quiet(kb, conn):
            with conn:
                conn.execute("UPDATE kanban_notify_subs SET delivery_mode='notify' WHERE task_id=?", (card,))

        _host(quiet)
        w.tick()
        self.assertEqual(_host(lambda kb, c: [tuple(r) for r in c.execute(
            "SELECT chat_id, delivery_mode FROM kanban_notify_subs WHERE task_id=?", (card,))]), [(SESSION, "notify")])
        self.assertEqual([e.data["outcome"] for e in ledger.read(j.id) if e.type == "action.settled"
                          and e.data.get("result", {}).get("card_id") == card], ["done"])

    def test_amendment_with_private_text_must_be_rewritten_before_blocking(self):
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.ready("define").id
        w.claim(card)
        private = "app.VALUE is DB_PASSWORD=Kx9fWq7mZtPv2"
        j.edit_plan("app.VALUE is 2.", private)
        self.assertIn("Remove private details", j.hand_off(card)["error"])
        self.assertTrue(w.work(card, "factonio_request_intervention", kind="blocker", headline="Change the goal?",
                               why="It is computed.")["ok"])
        for _ in range(3):
            refusal = w.work(card, "kanban_block", reason="Change the goal?", kind="needs_input")
            self.assertIn("Remove private details", refusal["error"])
            self.assertNotIn(private, str(refusal))
        self.assertEqual(w.card(card).status, "running")
        self.assertFalse(w.offers(j.id, "promise"))
        self.assertNotIn(private, str(ledger.read(j.id)))
        j.edit_plan(private, "app.VALUE is 3.")
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("Lost handoff")):
            self.assertTrue(w.work(card, "kanban_block", reason="Change the goal?", kind="needs_input")["ok"])
        for _ in range(2):
            w.tick()
        self.assertEqual(set(w.offers(j.id, "promise")), {"approve", "keep"})
        self.assertEqual([about for _, about in w.waiting()].count("promise"), 1)

    def test_amendment_with_a_local_path_can_ask_about_a_changed_promise(self):
        w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.ready("define").id
        w.claim(card)
        private = "app.VALUE is in /home/worker/private/source.py."
        j.edit_plan("app.VALUE is 2.", private)
        self.assertIn("promise_changed", j.hand_off(card)["error"])
        self.assertTrue(w.work(card, "factonio_request_intervention", kind="blocker", headline="Change the goal?",
                               why="It is computed.")["ok"])
        self.assertEqual(w.card(card).status, "running")
        self.assertFalse(w.offers(j.id, "promise"))
        self.assertNotIn(private, str(ledger.read(j.id)))
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("Lost handoff")):
            self.assertTrue(w.work(card, "kanban_block", reason="Change the goal?", kind="needs_input")["ok"])
        for _ in range(2):
            w.tick()
        self.assertEqual(set(w.offers(j.id, "promise")), {"approve", "keep"})
        self.assertEqual([about for _, about in w.waiting()].count("promise"), 1)
        self.assertIn(private, str(ledger.read(j.id)))
