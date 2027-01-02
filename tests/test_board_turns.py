"""Hermes names a board without changing the owner’s selection."""

from __future__ import annotations

import hashlib
import threading
import unittest
from typing import Any
from unittest.mock import patch

from factonio import ledger
from factonio.config.config.settings import private_digest
from factonio.orchestrator import actions, handoffs
from factonio.verification.decision_host import terms_digest
from tests._promise_world import World, nothing_is_asked, world
from tests.test_plan_change import ChangeCase


def join_turns() -> None:
    for t in threading.enumerate():
        if t.name == "factonio-actions":
            t.join(30)
            assert not t.is_alive()


class BoardTurns(unittest.TestCase):
    def setUp(self) -> None:
        from hermes_cli import kanban_db as kb
        self.w: World = self.enterContext(world())
        kb.create_board("second")
        self.kb = kb

    def test_interrupted_landing_and_missed_question(self) -> None:
        from hermes_cli.plugins import invoke_hook
        w = self.w
        job = w.start()
        self.assertTrue(job.build(2)["ok"])
        job.review()
        lost = w.start(title="Second value")
        with nothing_is_asked():
            w.question(lost.ready("build").id)
        before = w.tip()
        w.landing_dies("before")
        w.owner_dies(*job.landing())
        # A new thread starts with its own context, not the caller's. Give that thread
        # an active board different from the one named by the hook.
        drain = actions._drain
        restored = []

        def turn(*args: Any) -> None:
            with self.kb.scoped_current_board("second"):
                drain(*args)
                restored.append(self.kb.get_current_board())

        with patch.object(actions, "_drain", turn), w.later(hours=2):
            invoke_hook("on_kanban_dispatch_tick", board="second", dry_run=False)
            join_turns()
            self.assertEqual(w.tip(), before)
            self.assertFalse(any(e.type == "decision.asked" for e in ledger.read(lost.id)))
            invoke_hook("on_kanban_dispatch_tick", board="default", dry_run=False)
            join_turns()
        self.assertEqual(restored, ["second", "second"])
        self.assertNotEqual(w.tip(), before)
        self.assertFalse(ledger.outstanding(ledger.read(job.id)))
        self.assertNotIn("lost or recreated board", str(ledger.read(job.id)))
        self.assertTrue(w.offers(lost.id, "question")["a"].press().taken)

    def test_two_turns_overlap_and_restore_even_on_error(self) -> None:
        first, release = threading.Event(), threading.Event()
        seen: list[str] = []
        restored: list[str] = []
        drain = actions._drain

        def turn(*args: Any) -> None:
            try:
                drain(*args)
            finally:
                restored.append(self.kb.get_current_board())

        def check() -> None:
            first.set()
            release.wait(10)
            seen.append(self.kb.get_current_board())
            raise ledger.LedgerUnavailable("try later")

        with patch.object(actions, "_drain", turn):
            actions.retry_actions(board="second", check_questions=check)
            try:
                self.assertTrue(first.wait(10))
                def other() -> None:
                    seen.append(self.kb.get_current_board())
                    release.set()
                actions.retry_actions(board="default", check_questions=other)
                self.assertTrue(release.wait(5), "one busy board dropped another board's tick")
            finally:
                release.set()
                join_turns()
        self.assertEqual(seen, ["default", "second"])
        self.assertEqual(restored, ["default", "default"])

    def test_named_handoff_uses_the_named_board(self) -> None:
        job = self.w.start()
        card = job.ready("build").id
        with nothing_is_asked():
            self.w.question(card)
        with self.kb.scoped_current_board("second"):
            handoffs.handoff_question(task_id=card, board="default")
            self.assertEqual(self.kb.get_current_board(), "second")
        self.assertEqual(len([e for e in ledger.read(job.id) if e.type == "decision.asked"]), 1)

    def test_watchdog_throttles_only_the_scanned_board(self) -> None:
        from factonio.runtime.watchdog import run_watchdog_tick
        from tests.test_watchdog_liveness import _FakeCtx
        ctx = _FakeCtx()
        with patch("factonio.runtime.watchdog.scan_stuck_cards", return_value=[]):
            runs = [run_watchdog_tick(ctx, board=name, now=1000)["ran"] for name in ("default", "second", "second")]
        self.assertEqual(runs, [True, True, False])

    def test_damaged_event_names_the_workstream_and_next_step(self) -> None:
        from tests.test_v2_trail_ledger import _unlocked
        w = self.w
        bad, good = w.start(title="Bad value"), w.start(title="Good value")
        self.assertTrue(w.owner("pause", bad.id)["paused"])
        with _unlocked() as conn:
            conn.execute("UPDATE events SET data='{' WHERE stream=? AND n=1", (bad.id,))
        messages = {"resume": w.owner_types("resume", bad.id)["error"],
                    "status": w.owner("status", "--workstream", bad.id)["pause_error"],
                    "trail": w.owner("trail", "--workstream", bad.id)["error"],
                    "audit": w.owner("trail", "--audit")["error"],
                    "doctor": next(c["detail"] for c in w.owner("doctor")["checks"] if c["name"] == "ledger")}
        for page in ("/v2/trail?workstream=", "/trail/audit?workstream=", "/v2/workstreams/", "/status?workstream="):
            _, body = w.api("GET", page + bad.id)
            messages[page] = str(body.get("pause_error") or body["detail"])
        for surface, text in messages.items():
            with self.subTest(surface=surface):
                self.assertIn(bad.id, text)
                self.assertIn("backup", text)
        self.assertEqual(w.api("GET", "/v2/workstreams/" + good.id)[0], 200)

    def test_corrupt_board_on_mixed_reads(self) -> None:
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        w = self.w
        job = w.start()
        board = resolve_kanban_db_path()
        for side in ("-wal", "-shm"):
            board.with_name(board.name + side).unlink(missing_ok=True)
        board.write_bytes(b"not a database" * 300)
        for page in ("/trail/audit", "/trail/audit?workstream=" + job.id, "/status", "/v2/insights", "/v2/events",
                     "/v2/workstreams/" + job.id, "/v2/inbox", "/v2/trail", "/v2/work/active", "/v2/work/all"):
            with self.subTest(page=page):
                status, body = w.api("GET", page)
                self.assertEqual(status, 503)
                self.assertIn("kanban.db", str(body))
                self.assertNotIn("ledger", str(body))
        with self.kb.scoped_current_board("second"):
            self.assertEqual(w.api("GET", "/trail/audit")[0], 200)

    def test_damaged_questions(self) -> None:
        w = self.w
        bad, good = w.start(title="Bad value"), w.start(title="Good value")
        with nothing_is_asked():
            w.question(good.ready("build").id)
        # Valid event envelope but no question origin. This tests the real decoder on both paths.
        data = dict(kind="worker_question", question="Broken?", why="test", options=[], recommended="", blocks="", digest="d")
        ledger.append(bad.id, lambda _: [ledger.New("decision.asked", "system", data)])
        before = ledger.read(bad.id)
        w.tick()
        with self.subTest(surface="turn"):
            self.assertTrue(any(e.type == "decision.asked" for e in ledger.read(good.id)))
            self.assertEqual(ledger.read(bad.id), before)
        with self.subTest(surface="inbox"):
            status, body = w.api("GET", "/v2/inbox")
            self.assertEqual(status, 200, body)
            self.assertTrue(any(i["workstream"] == good.id and i["actions"] for i in body["items"]))
            self.assertEqual(body["unreadable_workstreams"], [bad.id])
            self.assertIn(bad.id, body["warning"])
            self.assertEqual([i for i in body["items"] if i["workstream"] == bad.id], [], "no action on terms that cannot be read")
        with self.subTest(surface="owner count"):
            from factonio.projections.workstreams import StoreUnavailableError, needs_you_total
            self.assertGreater(needs_you_total(good.id), 0)
            with self.assertRaises(StoreUnavailableError):
                needs_you_total(bad.id)


class BoardStarts(ChangeCase):
    def test_interrupted_start_checked_inside_named_turn(self) -> None:
        from hermes_cli import kanban_db as kb
        from factonio.ledger.plans import governing_plan
        from tests.test_plan_record import OTHER

        w, job = self.in_force()
        kb.create_board("second")
        with patch("factonio.orchestrator.build_delivery.open_board_ro", side_effect=ledger.LedgerUnavailable("Interrupted.")):
            self.assertFalse(w.tool("factonio_start", repo=w.name, mode="feature", title="Set value", request=OTHER).get("ok"))
        card = job.ready("define").id
        drain = actions._drain

        def turn(*args: Any) -> None:
            with kb.scoped_current_board("second"):
                drain(*args)

        with patch.object(actions, "_drain", turn):
            actions.retry_actions(board="default", check_questions=handoffs.check_questions)
            join_turns()
        self.assertEqual(governing_plan(ledger.read(job.id)).card_id, card)


class SpecialistTerms(unittest.TestCase):
    def test_only_a_private_reason_fingerprint_enters_the_receipt(self) -> None:
        from tests.test_specialist_rerun_api import rr, _reviewed
        with rr.fixture() as fx:
            _reviewed(fx)
            why = "Look in /home/me/log"
            self.assertTrue(fx.tool(why=why, idempotency_key="again")["ok"])
            [saved] = [r.data for r, _ in ledger.attempts(ledger.read(rr.WS), "specialist_card")]
            terms = rr.sr.parse_request(fx.request(why=why), why_mark=private_digest(why)).terms(fx.unit, "acme-svc")
            self.assertIn(why, str(saved))
            self.assertNotEqual(saved["terms"], terms_digest(dict(terms, why_sha256=hashlib.sha256(why.encode()).hexdigest())))
            self.assertEqual(saved["terms"], private_digest(dict(terms, why_sha256=private_digest(why))))
