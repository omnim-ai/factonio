"""What `plan review --choice` reports when one of its reads or writes fails: before the choice is written, while it is, in
the delivery of a request for changes, or only in the status read after it. Each failed read is a real one: an unrelated
note lands in the Trail inside the guarded query of exactly that stage."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import test_plan_review as pr

from factonio import trail
from factonio.orchestrator import plan_choice, plan_revision
from factonio.trail import store

WHY = "Add a rollback step."
NOTHING = "This attempt recorded nothing."
UNASKED = AssertionError("asked to confirm")


@contextlib.contextmanager
def _torn(when: Callable[[list[str], str], bool]) -> Iterator[list[str]]:
    """Tear every idle Trail read for which ``when(the Workstream's recorded row names, stage)`` holds, by committing a
    note in the middle of it. ``stage`` is ``choice`` or ``delivery`` under that operation's locks, else ``display``."""
    stage, torn = ["display"], list[str]()
    read = store.workstream_rows_on_conn

    def rows(conn: sqlite3.Connection, workstream: str, decisions: tuple[str, ...]) -> Any:
        found = read(conn, workstream, decisions)
        names = [row["decision"] for row in found]
        if workstream == pr.WS and "plan_decision" in decisions and not conn.in_transaction and when(names, stage[-1]):
            torn.append(stage[-1])
            trail.log_decision("note", workstream=workstream, phase="define", why="Unrelated.")
        return found

    def staged(name: str, real: Any) -> Any:
        @contextlib.contextmanager
        def lock(*args: Any, **kwargs: Any) -> Iterator[None]:
            with real(*args, **kwargs):
                stage.append(name)
                try:
                    yield
                finally:
                    stage.pop()
        return lock
    with mock.patch.object(store, "workstream_rows_on_conn", rows), \
            mock.patch.object(plan_choice, "plan_approval_lock", staged("choice", plan_choice.plan_approval_lock)), \
            mock.patch.object(plan_revision, "plan_approval_lock", staged("delivery", plan_revision.plan_approval_lock)):
        yield torn


class TestReceiptStages(unittest.TestCase):
    @contextlib.contextmanager
    def waiting(self) -> Iterator[Any]:
        with pr._owner() as fx:
            fx.defined()
            fx.policy("ask")
            yield fx

    def said(self, fx: Any, choice: str, why: Optional[str] = None, **kw: Any) -> tuple[int, str]:
        """The exit code and everything a command without ``--json`` prints after its confirmation prompt."""
        code, out, err = fx.owner("review", "acme/svc", pr.WS, "--choice", choice, *(("--why", why) if why else ()), **kw)
        return code, out.rpartition("(anything else cancels): ")[2] + err

    def receipt(self, answer: dict[str, Any], **ids: Any) -> None:
        """A confirmed recording whose status could not be read: exactly this, and nothing about the plan now."""
        self.assertIn(f"hermes factonio plan status acme/svc {pr.WS}", answer.pop("next_step"))
        self.assertEqual(answer, {"ok": True, "recorded": True, "refreshed": False, **ids})

    def test_a_read_that_fails_before_the_write_records_nothing(self) -> None:
        for stage in ("display", "choice"):
            for choice, why in (("approve", None), ("hold", None), ("request-changes", WHY)):
                with self.subTest(stage=stage, choice=choice), self.waiting() as fx:
                    argv = ("--why", why) if why else ()
                    with _torn(lambda names, at, stage=stage: at == stage) as torn:
                        answer = fx.choose(choice, *argv, typed=UNASKED if stage == "display" else None)
                    self.assertEqual(torn, [stage])
                    self.assertEqual(set(answer), {"ok", "error"}, answer)
                    self.assertFalse(answer["ok"])
                    self.assertIn(NOTHING, answer["error"])
                    self.assertEqual((fx.decisions(), fx.revisions(), fx.status()["state"]), ([], [], "awaiting"))

    def test_a_status_read_that_fails_after_the_write_keeps_the_receipt(self) -> None:
        for choice, state in (("approve", "approved"), ("hold", "held")):
            with self.subTest(choice=choice), self.waiting() as fx:
                with _torn(lambda names, at: at == "display" and "plan_decision" in names) as torn:
                    answer = fx.choose(choice)
                [row] = fx.decisions()
                self.assertEqual(torn, ["display"])
                self.receipt(answer, decision_id=row["id"])
                self.assertEqual(fx.status()["state"], state)
                again = fx.choose(choice, typed=UNASKED)
                self.assertEqual((again["decision_id"], again["state"]), (row["id"], state))
            with self.subTest(choice=choice, output="text"), self.waiting() as fx:
                with _torn(lambda names, at: at == "display" and "plan_decision" in names):
                    code, text = self.said(fx, choice)
                [row] = fx.decisions()
                self.assertEqual(code, 0)
                for part in (f"Decision {row['id']} recorded", "could not be refreshed", "plan status acme/svc"):
                    self.assertIn(part, text)
                for unread in (state, "awaiting", "version:"):
                    self.assertNotIn(unread, text)

    def test_an_interrupted_status_read_keeps_the_receipt(self) -> None:
        with self.waiting() as fx:
            from factonio import orchestrator
            real = orchestrator.current_plan

            def interrupted(*args: Any) -> Any:
                if fx.decisions():
                    raise KeyboardInterrupt
                return real(*args)
            with mock.patch.object(orchestrator, "current_plan", interrupted):
                answer = fx.choose("approve")
            self.receipt(answer, decision_id=fx.decisions()[0]["id"])

    def test_a_request_whose_delivery_cannot_be_checked_stays_recorded_and_is_finished_once(self) -> None:
        for as_json in (True, False):
            with self.subTest(as_json=as_json), self.waiting() as fx:
                with _torn(lambda names, at: at == "delivery") as torn:
                    code, text = (1, json.dumps(fx.request(WHY))) if as_json else self.said(fx, "request-changes", WHY)
                [row] = fx.decisions()
                self.assertEqual((torn, code, fx.revisions()), (["delivery"], 1, []))
                self.assertIn(f"recorded (decision {row['id']}), but no Define Card delivers it yet", text)
                if as_json:
                    answer = json.loads(text)
                    self.assertEqual({k: v for k, v in answer.items() if k != "error"},
                                     {"ok": False, "recorded": True, "decision_id": row["id"]})
                self.assertEqual(fx.status()["state"], "changes_requested")
                self.assertIn("already requested changes", fx.request("Something else.")["error"])
                done = fx.request(WHY, typed=UNASKED)
                self.assertEqual((done["decision_id"], done["revision_card_id"]), (row["id"], fx.revisions()[0][0]))
                self.assertEqual((len(fx.decisions()), len(fx.revisions())), (1, 1))

    def test_an_interrupted_or_broken_delivery_keeps_the_decision_id(self) -> None:
        with self.waiting() as fx:
            with mock.patch.object(plan_revision, "_deliver", side_effect=KeyboardInterrupt):
                answer = fx.request(WHY)
            [row] = fx.decisions()
            self.assertEqual((answer["ok"], answer["recorded"], answer["decision_id"]), (False, True, row["id"]))
            self.assertIn(row["id"], answer["error"])
            with mock.patch.object(plan_revision, "_deliver", side_effect=RuntimeError("a host bug")), \
                    self.assertRaises(RuntimeError) as escaped:
                fx.request(WHY, typed=UNASKED)
            self.assertIn(row["id"], "".join(escaped.exception.__notes__))
            self.assertEqual(fx.request(WHY, typed=UNASKED)["decision_id"], row["id"])

    def test_a_delivered_request_keeps_both_ids_when_only_the_status_read_fails(self) -> None:
        with self.waiting() as fx:
            with _torn(lambda names, at: at == "display" and "spawn_revision" in names) as torn:
                answer = fx.request(WHY)
            [row], [(card, _)] = fx.decisions(), fx.revisions()
            self.assertEqual(torn, ["display"])
            self.receipt(answer, decision_id=row["id"], revision_card_id=card)
            self.assertEqual(fx.status()["state"], "not_ready")
        with self.waiting() as fx:
            with _torn(lambda names, at: at == "display" and "spawn_revision" in names):
                code, text = self.said(fx, "request-changes", WHY)
            [row], [(card, _)] = fx.decisions(), fx.revisions()
            self.assertEqual(code, 0)
            for part in (f"Decision {row['id']} recorded", f"Define Card {card}", "could not be refreshed"):
                self.assertIn(part, text)

    def test_a_status_read_between_the_recording_and_the_delivery_never_stops_the_delivery(self) -> None:
        with self.waiting() as fx:
            with _torn(lambda names, at: at == "display" and names[-1] == "plan_decision"):
                answer = fx.request(WHY)
            self.assertEqual((answer["ok"], answer["revision_card_id"]), (True, fx.revisions()[0][0]))

    def test_a_write_that_may_have_landed_is_neither_a_receipt_nor_a_denial(self) -> None:
        for landed in (True, False):
            with self.subTest(landed=landed), self.waiting() as fx:
                real = plan_choice.log_decision_once

                def lost(*args: Any, real: Any = real, landed: bool = landed, **kwargs: Any) -> Any:
                    if landed:
                        real(*args, **kwargs)
                    raise sqlite3.OperationalError("/secret/trail.db is locked")
                with mock.patch.object(plan_choice, "log_decision_once", lost):
                    answer = fx.choose("approve")
                self.assertEqual((set(answer), len(fx.decisions())), ({"ok", "error"}, int(landed)))
                self.assertIn("could not be confirmed as recorded", answer["error"])
                self.assertIn("plan status", answer["error"])
                self.assertNotIn("secret", answer["error"])
                self.assertNotIn("recorded nothing", answer["error"])


if __name__ == "__main__":
    unittest.main()
