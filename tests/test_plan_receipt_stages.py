"""The owner's receipt before, during and after a ledger write, delivery and display."""

import contextlib
import json
import unittest
from unittest import mock

from tests import test_plan_review as pr
from factonio import ledger, orchestrator, trail
from factonio.orchestrator import actions, plan_revision
from factonio.trail import store

WHY = "Add a rollback step."


class TestReceiptStages(unittest.TestCase):
    @contextlib.contextmanager
    def waiting(self):
        with pr._owner() as fx:
            fx.defined()
            fx.policy("ask")
            self.question = fx.question().id
            yield fx

    @contextlib.contextmanager
    def torn(self, fx, stage):
        """Change the Trail mid-query, on the chosen read only."""
        read = store.workstream_rows_on_conn
        hits = []
        reads = 0

        def changed(conn, stream, decisions):
            nonlocal reads
            found = read(conn, stream, decisions)
            if stream == pr.WS and "spawn_revision" in decisions and not conn.in_transaction:
                reads += 1
                recorded = fx.decisions()
                if recorded:
                    current = "delivery" if recorded[0]["option"] == "change_plan" and not fx.revisions() else "refresh"
                else:
                    current = "display" if reads == 1 else "choice"
                if current == stage and not hits:
                    hits.append(stage)
                    trail.log_decision("note", workstream=stream, phase="define", why="Unrelated.")
                    from factonio.foundation.shared_reads import StoreChangedError
                    raise StoreChangedError("Trail changed during an immutable read")
            return found
        with mock.patch.object(store, "workstream_rows_on_conn", changed):
            yield hits

    def submit(self, fx, choice, *, text=False, **kw):
        args = ("--note", WHY) if choice == "change_plan" else ()
        code, out, err = fx.owner("decide", self.question, "--option", choice, *args, *(() if text else ("--json",)), **kw)
        if text:
            return code, out.rpartition("(anything else cancels): ")[2] + err
        result = json.loads(out)
        self.assertEqual(code, 0 if result["ok"] else 1)
        return result

    def receipt(self, answer, **ids):
        self.assertIn(f"hermes factonio plan status acme/svc {pr.WS}", answer.pop("next_step"))
        self.assertEqual(answer, {"ok": True, "recorded": True, "refreshed": False, "workstream": pr.WS, "replayed": False, **ids})

    def test_a_read_that_fails_before_the_write_records_nothing(self):
        for stage in ("display", "choice"):
            for choice in ("approve_plan", "hold_plan", "change_plan"):
                with self.subTest(stage=stage, choice=choice), self.waiting() as fx:
                    with self.torn(fx, stage) as hits:
                        answer = self.submit(fx, choice, typed=AssertionError("asked") if stage == "display" else None)
                    self.assertEqual(hits, [stage])
                    self.assertEqual(set(answer), {"ok", "error"}, answer)
                    self.assertFalse(answer["ok"])
                    self.assertIn("recorded nothing", answer["error"])
                    self.assertEqual((fx.decisions(), fx.revisions(), fx.status()["state"]), ([], [], "awaiting"))

    def test_a_status_read_that_fails_after_the_write_keeps_the_receipt(self):
        for choice, state in (("approve_plan", "approved"), ("hold_plan", "held")):
            with self.subTest(choice=choice), self.waiting() as fx:
                with self.torn(fx, "refresh") as hits:
                    answer = self.submit(fx, choice)
                [row] = fx.decisions()
                self.assertEqual(hits, ["refresh"])
                self.receipt(answer, decision_id=row["id"])
                self.assertEqual(fx.status()["state"], state)
                again = self.submit(fx, choice)
                self.assertEqual((again["decision_id"], again["state"], again["replayed"]), (row["id"], state, True))
            with self.subTest(choice=choice, output="text"), self.waiting() as fx:
                with self.torn(fx, "refresh"):
                    code, text = self.submit(fx, choice, text=True)
                [row] = fx.decisions()
                self.assertEqual(code, 0)
                for part in (f"Decision {row['id']} recorded", "could not be refreshed", "plan status acme/svc"):
                    self.assertIn(part, text)
                for unread in (state, "awaiting", "version:"):
                    self.assertNotIn(unread, text)

    def test_an_interrupted_status_read_keeps_the_receipt(self):
        with self.waiting() as fx:
            real = orchestrator.current_plan

            def interrupted(*args):
                if fx.decisions():
                    raise KeyboardInterrupt
                return real(*args)
            with mock.patch.object(orchestrator, "current_plan", interrupted):
                answer = self.submit(fx, "approve_plan")
            self.receipt(answer, decision_id=fx.decisions()[0]["id"])

    def test_a_request_whose_delivery_cannot_be_checked_stays_recorded_and_is_finished_once(self):
        for text in (True, False):
            with self.subTest(text=text), self.waiting() as fx:
                with self.torn(fx, "delivery") as hits:
                    result = self.submit(fx, "change_plan", text=text)
                [row] = fx.decisions()
                self.assertEqual((hits, fx.revisions()), (["delivery"], []))
                if text:
                    self.assertEqual(result[0], 0)
                    self.assertIn(f"Decision {row['id']} recorded", result[1])
                    self.assertIn("Delivery to Define has not been confirmed", result[1])
                else:
                    self.assertEqual((result["ok"], result["recorded"], result["decision_id"], result["delivery"]),
                                     (True, True, row["id"], "unconfirmed"))
                self.assertEqual(fx.status()["state"], "changes_requested")
                self.assertIn("different answer", fx.request("Something else.")["error"])
                [owed] = ledger.outstanding(ledger.read(pr.WS))
                actions.run(owed)
                done = self.submit(fx, "change_plan")
                self.assertEqual((done["decision_id"], done["revision_card_id"]), (row["id"], fx.revisions()[0][0]))
                self.assertEqual((len(fx.decisions()), len(fx.revisions())), (1, 1))

    def test_an_interrupted_or_broken_delivery_keeps_the_decision_id(self):
        with self.waiting() as fx:
            with mock.patch.object(plan_revision.RevisionAction, "perform", side_effect=KeyboardInterrupt):
                answer = self.submit(fx, "change_plan")
            [row] = fx.decisions()
            self.assertEqual((answer["delivery"], answer["recorded"], answer["decision_id"]), ("unconfirmed", True, row["id"]))
            [owed] = ledger.outstanding(ledger.read(pr.WS))
            with mock.patch.object(plan_revision.RevisionAction, "perform", side_effect=RuntimeError("a host bug")), \
                    self.assertRaises(RuntimeError) as escaped:
                actions.after_commit(owed)
            self.assertIn(row["id"], "".join(escaped.exception.__notes__))
            actions.run(owed)
            self.assertEqual(self.submit(fx, "change_plan")["decision_id"], row["id"])

    def test_a_delivered_request_keeps_both_ids_when_only_the_status_read_fails(self):
        for text in (False, True):
            with self.subTest(text=text), self.waiting() as fx:
                with self.torn(fx, "refresh") as hits:
                    answer = self.submit(fx, "change_plan", text=text)
                [row], [(card, _)] = fx.decisions(), fx.revisions()
                self.assertEqual(hits, ["refresh"])
                if text:
                    self.assertEqual(answer[0], 0)
                    for part in (f"Decision {row['id']} recorded", f"Define Card {card}", "could not be refreshed"):
                        self.assertIn(part, answer[1])
                else:
                    self.receipt(answer, decision_id=row["id"], revision_card_id=card)
                self.assertEqual(fx.status()["state"], "not_ready")

    def test_a_status_read_between_the_recording_and_the_delivery_never_stops_the_delivery(self):
        with self.waiting() as fx:
            with mock.patch.object(actions, "run"):
                answer = self.submit(fx, "change_plan")
            self.assertTrue(answer["recorded"])
            with self.torn(fx, "delivery") as hits:
                self.assertFalse(fx.status()["ok"])
            self.assertEqual(hits, ["delivery"])
            [owed] = ledger.outstanding(ledger.read(pr.WS))
            actions.run(owed)
            done = self.submit(fx, "change_plan")
            self.assertEqual((done["ok"], done["revision_card_id"]), (True, fx.revisions()[0][0]))

    def test_a_write_that_may_have_landed_is_neither_a_receipt_nor_a_denial(self):
        for landed in (True, False):
            with self.subTest(landed=landed), self.waiting() as fx:
                real = ledger.append

                def lost(*args, real=real, landed=landed, **kwargs):
                    if landed:
                        real(*args, **kwargs)
                    raise ledger.LedgerUnavailable("/secret/ledger.db is locked")
                with mock.patch.object(ledger, "append", lost):
                    answer = self.submit(fx, "approve_plan")
                self.assertEqual((set(answer), len(fx.decisions())), ({"ok", "error"}, int(landed)))
                self.assertIn("could not be confirmed as recorded", answer["error"])
                self.assertIn("plan status", answer["error"])
                self.assertNotIn("secret", answer["error"])
                self.assertNotIn("recorded nothing", answer["error"])
