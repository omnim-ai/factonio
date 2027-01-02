"""Owner answers on a real required specialist round, including a concurrent orchestrator attempt."""

from __future__ import annotations

import unittest
from typing import Any
from unittest import mock

from tests.test_specialist_rerun_api import _reviewed, rr

from factonio import ledger
from factonio.ledger import owed
from factonio.ledger.questions import Conflict, questions
from factonio.orchestrator import actions, decisions, handoffs
from tests._promise_world import actions as started
from factonio.orchestrator.common import facade
from factonio.repos.specialist_gate import specialist_review
from factonio.verification.decision_host import Caller


class SpecialistChoice(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = self.enterContext(rr.fixture())
        _reviewed(self.fx)
        handoffs.check_questions()
        [self.ask] = [q.asked for q in questions(ledger.read(rr.WS)).values() if not q.end]
        self.assertEqual(self.ask.data["kind"], "review_rejected")
        self.assertIn("PRIOR-FINDING", self.ask.data["why"])
        self.assertEqual({o["id"] for o in self.ask.data["options"]}, {"accept_review", "leave_review", "retry_sdk"})

    def answer(self, option: str) -> dict[str, Any]:
        return decisions.decide(rr.WS, self.ask.id, option, "The baseline changed.", self.ask.data["digest"],
                                Caller("desktop", False, (), True))

    def test_acceptance_is_only_for_this_target(self) -> None:
        receipt = self.answer("accept_review")
        def gate(**target: Any) -> dict[str, Any]:
            return specialist_review("acme/svc", target, live_head=self.fx.head, target_base="main")
        self.assertEqual(gate(branch="feat")["countersign_id"], receipt["decision_id"])
        self.fx.publish()
        self.assertEqual(gate(pr_number=7)["state"], "blocked")

    def test_one_attempt_one_retry(self) -> None:
        self.answer("retry_sdk")
        self.assertTrue(self.answer("retry_sdk")["replayed"])
        [attempt] = [e.data["result"] for e in started(rr.WS) if e.type == "action.settled" and "result" in e.data]
        self.assertEqual((attempt["reviewer_id"], attempt["attempt"], attempt["retries"]), ("sdk", 2, 1))
        self.assertNotEqual(attempt["card_id"], self.fx.cards["sdk"])

    def test_an_attempt_finished_meanwhile(self) -> None:
        fresh = self.fx.tool()
        self.fx.settle(card=fresh["card_id"])
        with self.assertRaises(Conflict):
            self.answer("retry_sdk")
        self.assertFalse(any(e.type == "decision.made" for e in ledger.read(rr.WS)))

    def test_a_review_that_moved_on_while_the_attempt_waited_costs_nothing(self) -> None:
        """The forge was away when the owner answered. Meanwhile somebody else's attempt finished."""
        with mock.patch.object(facade(), "review_rerun", side_effect=facade().ReviewForgeUnproven("The forge is away.")):
            self.answer("retry_sdk")
        [request] = [e for e in ledger.read(rr.WS) if e.type == "action.requested" and e.data["kind"] == "retry_specialist"]
        self.assertFalse([e for e in ledger.read(rr.WS) if e.cause == request.id and e.type == "action.settled"], "it is still owed")
        self.fx.settle(card=self.fx.tool()["card_id"])
        with mock.patch.object(facade(), "review_rerun", wraps=facade().review_rerun) as started:
            actions.run(request)
        [end] = [e.data for e in ledger.read(rr.WS) if e.cause == request.id and e.type == "action.settled"]
        self.assertEqual((end["outcome"], end["result"]), ("refused", {"error": "The review changed. No new attempt was started."}))
        started.assert_not_called()

    def test_a_started_attempt_is_found_again_after_a_crash(self) -> None:
        real = facade().review_rerun

        def stops_after_the_card(*args: Any, **how: Any) -> Any:
            real(*args, **how)
            raise facade().ReviewForgeUnproven("Stopped before the result was saved.")

        with mock.patch.object(facade(), "review_rerun", stops_after_the_card):
            self.answer("retry_sdk")
        [request] = [e for e in ledger.read(rr.WS) if e.type == "action.requested" and e.data["kind"] == "retry_specialist"]
        actions.run(request)
        [end] = [e.data for e in ledger.read(rr.WS) if e.cause == request.id and e.type == "action.settled"]
        self.assertEqual((end["outcome"], end["result"]["attempt"]), ("done", 2), end)


class PublishedAcceptance(unittest.TestCase):
    def test_the_unit_keeps_the_owners_acceptance_until_landing(self) -> None:
        from tests._promise_world import world

        with world(hosted=True) as w:
            job = w.start()
            job.build()
            job.review(code="reject")
            note = "Checked this case.\nI will cover it."
            w.press(w.offers(job.id, "rejection")["accept"].action, note=note)
            for published in (False, True):
                if published:
                    job.publish()
                w.tick()
                [unit] = w.api("GET", f"/v2/workstreams/{job.id}")[1]["units"]
                self.assertIn("Accepted by the owner", unit["review_acceptance"])
                self.assertIn("UTC\n" + note, unit["review_acceptance"])
                [item] = [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["kind"] == "decision" and i["unit_key"] == unit["key"]
                          and any(a["label"] == "Take back acceptance" and a["enabled"] for a in i["actions"])]
                self.assertFalse(item["needs_you"])
            self.assertTrue(job.land()["merged"])
            w.tick()
            self.assertFalse(w.offers(job.id, "rejection"))


class NoticeRecovery(unittest.TestCase):
    def test_after_delivery_but_before_the_receipt_a_restart_repeats_only_the_notice(self) -> None:
        from tests._promise_world import world

        with world() as w:
            j = w.start()
            j.build()
            j.review(code="reject")
            offer = w.offers(j.id, "rejection")["accept"]
            append = ledger.append
            with w.messages() as told:
                def stop_after_delivery(*args: Any, **kw: Any) -> Any:
                    if told:
                        raise ledger.LedgerUnavailable("Lost the process before settlement.")
                    return append(*args, **kw)

                with mock.patch.object(actions, "_delivered", set()), mock.patch.object(ledger, "append", stop_after_delivery):
                    w.press(offer.action, note="Known issue.")
                    self.assertEqual(len(told), 1)
                    [left] = owed.outstanding(ledger.read(j.id))
                # A new process has the store but no in-memory record of the successful host call.
                w.tick()
                w.tick()
                self.assertEqual([m["content"] for m in told], [told[0]["content"]] * 2)
            events = ledger.read(j.id)
            self.assertEqual([e.id for e in events if e.type == "decision.made"], [left.cause])
            self.assertEqual([e.cause for e in started(j.id) if e.type == "action.settled"], [left.id])
