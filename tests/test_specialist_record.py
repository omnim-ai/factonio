"""A specialist's result is a record, not a Card. Written by the reviewer: do not edit.

`R6`, `R7`, `R22`, `R28`, `R32`, `R35` and `R36` of `docs/PROMISES.md`, for the reviewers the owner adds to a Repository. They follow the
rules of the Code Check and the Behavior Check (`test_review_record`): a result exists only as its worker handed it over.
"""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import REVIEWERS, Work, World, _host, world
from tests.test_build_record import change_the_report
from tests.test_plan_record import WAYS, tamper

AGENT_LANDS = {"hosted": True, "merge_policy": "auto", "publish_policy": "auto"}
FOUND = "The SDK call is wrong."


class SpecialistCase(unittest.TestCase):
    def started(self, *, role: str = "required", builtin: bool = True, units: tuple[str, ...] = ("value",), **settings: Any) -> tuple[World, Work]:
        """A review with a specialist is under way; the two built-in checks passed."""
        w: World = self.enterContext(world(**{**AGENT_LANDS, **settings}))
        made = w.owner_types("specialists", "set", w.name, "sdk", "--name", "SDK", "--role", role, "--brief", "Look at the SDK.",
                             "--inherit-model", "--confirm")
        self.assertEqual(made["exit"], 0, made)
        j = w.start(mode="feature")
        self.assertTrue(j.define(units=units)["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(opens_pr=True)["ok"])
        self.assertTrue(j.verify(unit="value")["ok"])
        for reviewer in REVIEWERS if builtin else ():
            self.assertTrue(j.report(reviewer)["ok"])
        return w, j

    def report(self, j: Work, verdict: str = "pass", **change: Any) -> dict[str, Any]:
        """What `specialist_card_body` asks for."""
        full = {"phase": "verify-specialist", "verdict": verdict, "reviewer_id": "sdk", "head_sha": j.head, "reason": "Looked at every call.",
                "findings": [] if verdict == "pass" else [FOUND]}
        return {k: v for k, v in {**full, **change}.items() if v is not None}

    def hands_over(self, w: World, j: Work, verdict: str = "pass", **change: Any) -> dict[str, Any]:
        return w.work(j.last("specialist:sdk").id, metadata=self.report(j, verdict, **change))

    def reviewed(self, verdict: str, **more: Any) -> tuple[World, Work]:
        w, j = self.started(**more)
        self.assertTrue(self.hands_over(w, j, verdict)["ok"])
        w.tick()
        return w, j

    def results(self, j: Work) -> list[ledger.Event]:
        return [e for e in ledger.read(j.id) if e.type == "check.reported" and e.data["lane"] == "specialist:sdk"]

    def again(self, w: World, j: Work) -> dict[str, Any]:
        """Another attempt of this reviewer alone."""
        status = w.owner("specialists", "status", w.name, "--change", str(j.change), "--workstream", j.id)["specialist_review"]
        [reviewer] = status["reviewers"]
        return w.tool("factonio_rerun_specialist", repo=w.name, workstream=j.id, unit="value", reviewer_id="sdk", change_id=j.change,
                      round_id=status["round"]["id"], expected_attempt=reviewer["controlling_attempt"], why="It looked at the wrong call.")


class TestTheRecord(SpecialistCase):
    def test_a_result_is_recorded_when_it_is_handed_over(self) -> None:
        for verdict in ("pass", "reject", "inconclusive"):
            with self.subTest(verdict=verdict):
                w, j = self.started()
                [opened] = [e for e in ledger.read(j.id) if e.type == "round.opened"]
                self.assertEqual(self.results(j), [])
                self.assertTrue(self.hands_over(w, j, verdict)["ok"])
                [said] = self.results(j)
                self.assertEqual((said.actor, said.cause, said.data["verdict"]), ("worker", opened.id, verdict))
                self.assertEqual(FOUND in json.dumps(said.data), verdict != "pass")

    def test_an_incomplete_result_is_refused_and_can_be_handed_over_again(self) -> None:
        w, j = self.started()
        for name, wrong in (("verdict", {"verdict": None}), ("verdict", {"verdict": "fine"}), ("reviewer_id", {"reviewer_id": "other"}),
                            ("head_sha", {"head_sha": "b" * 40}), ("reason", {"reason": " "}), ("findings", {"findings": None}),
                            ("findings", {"verdict": "reject", "findings": []})):
            with self.subTest(wrong=wrong):
                said = self.hands_over(w, j, **wrong)
                self.assertFalse(said.get("ok"), said)
                self.assertIn(name, str(said.get("error")), "it says what is missing")
        self.assertEqual(self.results(j), [])
        self.assertTrue(self.hands_over(w, j).get("ok"))
        self.assertTrue(j.agent("land")["merged"])

    def test_what_cannot_be_recorded_does_not_end(self) -> None:
        w, j = self.started()
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertFalse(self.hands_over(w, j).get("ok"))
        self.assertNotEqual(j.last("specialist:sdk").status, "done")
        self.assertTrue(self.hands_over(w, j)["ok"])
        self.assertTrue(j.agent("land")["merged"])


class TestWhatHappensAfterwardsChangesNothing(SpecialistCase):
    def test_no_changed_report_or_card_turns_a_result_round(self) -> None:
        for verdict in ("reject", "pass"):
            for how in ("report", *WAYS):
                with self.subTest(was=verdict, how=how):
                    w, j = self.reviewed(verdict)
                    card = j.last("specialist:sdk").id
                    if how == "report":
                        change_the_report(card, verdict="pass" if verdict == "reject" else "reject", findings=[] if verdict == "reject" else [FOUND])
                    else:
                        tamper(card, how)
                    w.tick()
                    self.assertEqual(bool(j.agent("land").get("merged")), verdict == "pass")

    def test_a_card_that_was_closed_by_hand_is_no_pass(self) -> None:
        w, j = self.started()
        card, report = j.last("specialist:sdk").id, self.report(j)
        _host(lambda kb, conn: kb.complete_task(conn, card, summary="Closed by hand.", metadata=report))
        w.tick()
        self.assertFalse(j.agent("land").get("merged"))

    def test_the_next_builder_hears_it_and_the_repair_costs_one(self) -> None:
        for how in ("untouched", "report", *WAYS):
            with self.subTest(how=how):
                w, j = self.reviewed("reject", max_retries="3")
                card = j.last("specialist:sdk").id
                if how == "report":
                    change_the_report(card, verdict="pass", findings=[])
                elif how != "untouched":
                    tamper(card, how)
                w.tick()
                self.assertTrue(j.spawn_build(unit="value", change_id=j.change)["ok"])
                self.assertIn(FOUND, j.reads("build"))
                self.assertEqual([e.data["charge"] for e in ledger.read(j.id) if e.type == "attempt.started"], [0, 1])


class TestWhoseResultCounts(SpecialistCase):
    def test_only_a_required_one_holds_the_landing(self) -> None:
        for role, lands in (("required", False), ("advisory", True)):
            with self.subTest(role=role):
                _, j = self.reviewed("reject", role=role)
                self.assertEqual(bool(j.agent("land").get("merged")), lands)

    def test_a_repair_after_it_costs_one_only_when_it_is_required(self) -> None:
        for role, charge in (("required", 1), ("advisory", 0)):
            with self.subTest(role=role):
                _, j = self.reviewed("reject", role=role, max_retries="3")
                self.assertTrue(j.spawn_build(unit="value", change_id=j.change)["ok"])
                self.assertEqual([e.data["charge"] for e in ledger.read(j.id) if e.type == "attempt.started"], [0, charge])

    def test_the_next_builder_hears_only_the_attempt_that_counts(self) -> None:
        other = "Another call is wrong."
        for verdict, found, charge in (("reject", [other], 1), ("pass", [], 0)):
            with self.subTest(second=verdict):
                w, j = self.reviewed("reject", max_retries="3")
                self.assertTrue(self.again(w, j)["ok"])
                self.assertTrue(self.hands_over(w, j, verdict, findings=found)["ok"])
                w.tick()
                self.assertTrue(j.spawn_build(unit="value", change_id=j.change)["ok"])
                self.assertNotIn(FOUND, j.reads("build"))
                self.assertEqual(other in j.reads("build"), verdict == "reject")
                self.assertEqual([e.data["charge"] for e in ledger.read(j.id) if e.type == "attempt.started"], [0, charge])

    def test_what_is_recorded_while_another_attempt_is_prepared_stops_it(self) -> None:
        """What it may cost was read before. Somebody else may have used the last Retry in between."""
        from factonio.orchestrator import specialist_rerun
        w, j = self.reviewed("reject", max_retries="1")
        cards, real = len(j.cards()), specialist_rerun.build_rerun_evidence

        def meanwhile(**kw: Any) -> Any:
            ledger.append(j.id, lambda _: [ledger.New("note.recorded", "owner", {"text": "Something else happened."})])
            return real(**kw)

        with mock.patch.object(specialist_rerun, "build_rerun_evidence", side_effect=meanwhile):
            self.assertFalse(self.again(w, j).get("ok"))
        self.assertEqual((len(j.cards()), ledger.outstanding(ledger.read(j.id))), (cards, []))
        self.assertTrue(self.again(w, j)["ok"])

    def test_one_that_has_not_answered_holds_it_too(self) -> None:
        _, j = self.started()
        self.assertFalse(j.agent("land").get("merged"))

    def test_another_attempt_replaces_it_and_costs_one_retry_once(self) -> None:
        for how in ("untouched", *WAYS):
            with self.subTest(how=how):
                w, j = self.reviewed("reject", max_retries="1")
                first = j.last("specialist:sdk").id
                self.assertTrue(self.again(w, j)["ok"])
                self.assertFalse(j.agent("land").get("merged"), "the new attempt has not answered")
                if how != "untouched":
                    tamper(first, how)
                self.assertTrue(self.hands_over(w, j)["ok"])
                w.tick()
                self.assertEqual([e.data["verdict"] for e in self.results(j)], ["reject", "pass"])
                self.assertFalse(self.again(w, j).get("ok"), "the only Retry is used")
                self.assertTrue(j.agent("land")["merged"])

    def test_one_whose_worker_is_gone_can_be_asked_again(self) -> None:
        """Whether a worker is still at work is the board's to say. That its Card is gone is no result, and no reason to wait for ever."""
        for how in ("archived", "deleted"):
            with self.subTest(how=how):
                w, j = self.started(max_retries="1")
                first = j.last("specialist:sdk").id
                w.claim(first)
                self.assertFalse(self.again(w, j).get("ok"), "it is at work")
                tamper(first, how)
                w.tick()
                self.assertFalse(j.agent("land").get("merged"), "nobody has answered")
                self.assertTrue(self.again(w, j)["ok"])
                self.assertFalse(w.work(first, metadata=self.report(j)).get("ok"), "the first one is replaced")
                self.assertTrue(self.hands_over(w, j)["ok"])
                w.tick()
                self.assertEqual([e.data["verdict"] for e in self.results(j)], ["pass"])
                self.assertFalse(self.again(w, j).get("ok"), "the only Retry is used")
                self.assertTrue(j.agent("land")["merged"])

    def test_one_that_a_pause_holds_back_is_still_awaited(self) -> None:
        w, j = self.started(max_retries="1")
        card = j.last("specialist:sdk").id
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.assertNotIn(w.card(card).status, ("ready", "running"))
        seen = w.owner("specialists", "status", w.name, "--change", str(j.change), "--workstream", j.id)["specialist_review"]["reviewers"]
        self.assertEqual([r["state"] for r in seen], ["pending"])
        self.assertFalse(self.again(w, j).get("ok"))
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertFalse(j.agent("land").get("merged"), "nobody has answered yet")

    def test_an_attempt_that_is_not_confirmed_stops_its_own_change_and_nothing_else(self) -> None:
        w, j = self.reviewed("reject", max_retries="2")
        k = w.start(mode="quick", title="Elsewhere")
        self.assertTrue(k.build(opens_pr=True, files={"k.py": "K = 1\n"})["ok"])
        self.assertTrue(k.verify()["ok"])
        for reviewer in REVIEWERS:
            self.assertTrue(k.report(reviewer)["ok"])
        self.assertTrue(w.work(k.last("specialist:sdk").id, metadata=self.report(k))["ok"])
        w.tick()
        real = ledger.append

        def append(stream: str, write: Any, *args: Any, **kw: Any) -> Any:
            def checked(events: list[ledger.Event]) -> list[ledger.New]:
                new = list(write(events))
                if stream == j.id and any(e.type == "action.settled" for e in new):
                    raise ledger.LedgerUnavailable("The record is gone.")
                return new
            return real(stream, checked, *args, **kw)

        with mock.patch.object(ledger, "append", side_effect=append):
            self.assertFalse(self.again(w, j).get("ok"))
        self.assertEqual([e.data["kind"] for e in ledger.outstanding(ledger.read(j.id))], ["specialist_card"])
        for path in ("/v2/workstreams", "/v2/inbox", "/v2/trail", "/v2/insights?range=24h", f"/v2/workstreams/{j.id}", f"/v2/workstreams/{k.id}"):
            self.assertEqual(w.api("GET", path)[0], 200, path)
        self.assertFalse(j.agent("land").get("merged"))
        self.assertTrue(k.agent("land")["merged"])
        w.tick()
        self.assertEqual(ledger.outstanding(ledger.read(j.id)), [])
        self.assertTrue(self.hands_over(w, j)["ok"])
        w.tick()
        self.assertTrue(j.agent("land")["merged"])

    def test_every_unit_in_a_change_needs_its_own(self) -> None:
        """The first Unit's specialist rejected. A second Unit on the same pull request does not carry it along."""
        w, j = self.reviewed("reject", units=("value", "other"))
        first = j.last("specialist:sdk").id
        j.unit = "other"
        self.assertTrue(j.spawn_build("Other", "Set OTHER.", unit="other", change_id=j.change)["ok"])
        self.assertTrue(j.build(9, files={"other.py": "OTHER = 9\n"})["ok"])
        for unit, lands in (("other", False), ("value", True)):  # both are reviewed at this commit, one after the other
            self.assertTrue(j.verify(unit=unit)["ok"])
            for reviewer in REVIEWERS:
                self.assertTrue(j.report(reviewer)["ok"])
            self.assertFalse(j.agent("land").get("merged"), "its specialist has not answered")
            self.assertTrue(self.hands_over(w, j)["ok"])
            w.tick()
            self.assertEqual(bool(j.agent("land").get("merged")), lands)
        self.assertNotEqual(j.last("specialist:sdk").id, first)

    def test_a_second_unit_cannot_hide_what_a_specialist_rejected_at_the_same_commit(self) -> None:
        w, j = self.reviewed("pass", units=("value", "other"))
        j.unit = "other"
        self.assertTrue(j.spawn_build("Other", "Set OTHER.", unit="other", change_id=j.change).get("ok"))
        self.assertTrue(j.build(9, files={"other.py": "OTHER = 9\n"})["ok"])
        for unit, verdict in (("value", "reject"), ("other", "pass")):
            self.assertTrue(j.verify(unit=unit)["ok"])
            for reviewer in REVIEWERS:
                self.assertTrue(j.report(reviewer)["ok"])
            self.assertTrue(self.hands_over(w, j, verdict)["ok"])
            w.tick()
        for named in ({}, {"card_id": j.last(REVIEWERS[0]).id}):
            self.assertFalse(j.agent("land", **named).get("merged"))
        self.assertFalse(j.land().get("merged"))


if __name__ == "__main__":
    unittest.main()
