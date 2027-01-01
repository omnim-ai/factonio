"""Starts across board switches, deleted assignments, replacement runs and process loss."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import unittest
from contextlib import contextmanager
from typing import Any, Iterator
from unittest import mock

from factonio import ledger
from factonio.foundation.store_kanban import board_txn, resolve_kanban_db_path
from factonio.ledger.plans import governing_plan
from tests._promise_world import Work, World, _host, world
from tests.test_limit_choice import LimitCase
from tests.test_plan_change import NOTE, ChangeCase
from tests.test_plan_record import OTHER, tamper


@contextmanager
def other_board() -> Iterator[None]:
    with mock.patch.dict(os.environ, HERMES_KANBAN_BOARD="other", HERMES_KANBAN_DB=str(resolve_kanban_db_path("other"))):
        _host(lambda kb, conn: None)
        yield


class TestBoard(LimitCase):
    def test_one_stop_one_start(self) -> None:
        w, j = self.at_limit("feature")
        before = set(self.cards(j))
        self.assertTrue(w.offers(j.id, "limit")["another approach"].press().taken)
        with other_board():
            w.tick()
        w.tick()
        if again := w.offers(j.id, "limit"):
            self.assertTrue(again["one more Build"].press().taken)
        self.assertEqual([role for card, role in self.cards(j).items() if card not in before], ["define"])
        self.assertNotIn("start_lost", [e.data.get("kind") for e in ledger.read(j.id)])

    def test_limit_question_stays_open(self) -> None:
        w, j = self.at_limit("feature")
        offer = w.offers(j.id, "limit")["another approach"]
        before = ledger.read(j.id)
        with other_board():
            w.tick()
        self.assertEqual(ledger.read(j.id), before)
        self.assertTrue(offer.press().taken)

    def test_worker_wait_is_not_withdrawn(self) -> None:
        with world() as w:
            j = w.start()
            w.question(j.ready("build").id)
            offer = w.offers(j.id, "question")["a"]
            with other_board():
                w.tick()
            w.tick()
            self.assertEqual([e.type for e in ledger.read(j.id) if e.type.startswith("decision.")], ["decision.asked"])
            self.assertTrue(offer.press().taken)


class TestHandoff(unittest.TestCase):
    def test_reclaimed_build(self) -> None:
        with world() as w:
            j = w.start()
            card = j.ready("build").id
            payload: dict[str, Any] = {}

            def late(card_id: str, **args: Any) -> dict[str, Any]:
                payload.update(args)
                with w.as_worker(card_id) as call:
                    self.assertTrue(_host(lambda kb, conn: kb.reclaim_task(conn, card_id)))
                    self.assertNotEqual(str(w.claim(card_id)), os.environ["HERMES_KANBAN_RUN_ID"])
                    return call("kanban_complete", summary="done", **args)

            with mock.patch.object(w, "work", late):
                said = j.build()
            self.assertFalse(said.get("ok"))
            self.assertEqual([e.type for e in ledger.read(j.id) if e.type == "attempt.reported"], [], said)
            self.assertIn("assigned worker", str(said))
            self.assertTrue(w.work(card, **payload)["ok"])


class TestStarts(ChangeCase):
    def test_restart_rolls_back(self) -> None:
        w, j = self.in_force()
        before = governing_plan(ledger.read(j.id))

        @contextmanager
        def fail(conn: Any) -> Iterator[None]:
            with board_txn(conn):
                yield
                raise sqlite3.OperationalError("commit failed")

        with mock.patch("factonio.orchestrator.start.board_txn", fail):
            said = w.tool("factonio_start", repo=w.name, mode="feature", title="Set value", request=OTHER)
        self.assertFalse(said.get("ok"))
        self.assertEqual(len(j.cards()), 1)
        now = governing_plan(ledger.read(j.id))
        self.assertEqual(now.card_id, before.card_id, said)
        self.assertEqual(now.adoption, before.adoption)
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_unconfirmed_start_is_checked_on_its_own_board(self) -> None:
        w, j = self.in_force()
        with mock.patch("factonio.orchestrator.build_delivery.open_board_ro", side_effect=ledger.LedgerUnavailable("Interrupted.")):
            said = w.tool("factonio_start", repo=w.name, mode="feature", title="Set value", request=OTHER)
        self.assertFalse(said.get("ok"))
        card = j.ready("define").id
        with other_board():
            w.tick()
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        w.tick()
        self.assertEqual(governing_plan(ledger.read(j.id)).card_id, card)
        self.assertTrue(j.define(9, goal=OTHER)["ok"])

    def test_archived_revision_stays_put(self) -> None:
        w, j = self.in_force()
        self.assertTrue(self.change(w, j).press(NOTE).taken)
        tamper(j.ready("define").id, "archived")
        w.tick()
        self.assertEqual((j.cards("define", "ready"), w.waiting()), ([], []))
        self.assertFalse(j.spawn_build(unit="value").get("ok"))

    def test_switch_preserves_plan_question(self) -> None:
        w, j = self.planned(waits=True)
        offer = w.offers(j.id, "plan")["approve"]
        with other_board():
            w.tick()
        w.tick()
        self.assertTrue(offer.press().taken)

    def test_deleted_change(self) -> None:
        w, j = self.in_force()
        self.assertTrue(self.change(w, j).press(NOTE).taken)
        tamper(j.ready("define").id, "deleted")
        self.recover(w, j)
        self.assertIn(NOTE, self.events(j, "decision.asked")[-1].data["why"])
        self.assertTrue(j.define(9, goal=OTHER)["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_one_unreadable_start_does_not_stop_the_next(self) -> None:
        from factonio.orchestrator import handoffs
        w, j = self.in_force()
        other = w.start(mode="feature", title="Update value")
        self.assertTrue(other.define()["ok"])
        for job in (j, other):
            self.assertTrue(self.change(w, job).press(NOTE).taken)
            tamper(job.ready("define").id, "deleted")
        read = handoffs.unreported_starts

        def fault(events: list[ledger.Event]) -> dict[str, str]:
            if events[0].stream == j.id:
                raise sqlite3.OperationalError("busy")
            return read(events)

        with mock.patch.object(handoffs, "unreported_starts", fault):
            w.tick()
        self.assertEqual(w.waiting(), [(other.id, "plan")])
        self.assertNotIn("start_lost", [e.data.get("kind") for e in ledger.read(j.id)])
        w.tick()
        self.assertCountEqual(w.waiting(), [(j.id, "plan"), (other.id, "plan")])

    def test_deleted_amendment(self) -> None:
        w, j = self.in_force()
        request = ledger.New("action.requested", "orchestrator", dict(kind="amendment", reason="scenario_fix", unit="value",
                                                                       version=governing_plan(ledger.read(j.id)).submission.data["version"]))
        receipt = ledger.New("action.settled", "system", {"outcome": "done", "result": {"card_id": "t_gone"}}, cause=ledger.PREVIOUS)
        ledger.append(j.id, lambda _: [request, receipt])
        self.recover(w, j)

    def recover(self, w: World, j: Work) -> None:
        for _ in range(3):
            w.tick()
        self.assertEqual(w.waiting(), [(j.id, "plan")])
        self.assertEqual(len(self.events(j, "decision.asked")), 1)
        for message in (self.typed(w, j)["error"], j.spawn_build(unit="value")["error"]):
            self.assertIn("deleted", message)
            self.assertIn("Inbox", message)
        self.assertEqual(set(w.offers(j.id, "plan")), {"send back"})
        self.assertTrue(w.offers(j.id, "plan")["send back"].press(NOTE).taken)
        self.assertIn(NOTE, j.ready("define").body)

    def test_killed_initializer(self) -> None:
        with world() as w:
            path = w.home / "empty" / "ledger.db"
            code = '''
import os, signal, sys
from pathlib import Path
from factonio.ledger import store
store.ledger_path = lambda: Path(sys.argv[1])
store._connect = lambda path: os.kill(os.getpid(), signal.SIGKILL)
store.append("factory", lambda _: [])
'''
            killed = subprocess.run([sys.executable, "-B", "-c", code, str(path)], timeout=30,
                                    env=dict(os.environ, PYTHONPATH=os.path.abspath("src")))
            self.assertEqual(killed.returncode, -signal.SIGKILL)
            with mock.patch("factonio.ledger.store.ledger_path", return_value=path):
                [event] = ledger.append("factory", lambda _: [ledger.New("note.recorded", "system", {"text": "First."})])
                self.assertEqual(ledger.read("factory"), [event])
                path.write_bytes(b"")
                with self.assertRaises(ledger.LedgerUnavailable):
                    ledger.append("factory", lambda _: [])
