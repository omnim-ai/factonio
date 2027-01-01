"""A run of the project's own checks is a record in the ledger. Written by the reviewer: do not edit.

`R5`, `R11` and `R12` of `docs/PROMISES.md`. What ran on which commit, for which Unit and how it ended is recorded before any reviewer
starts. The same commit is not checked twice, another commit is. The next builder hears which check failed, whatever happened to a Card.
"""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.orchestrator import command_questions
from tests._promise_world import REVIEWERS, Work, World, world
from tests.test_plan_record import WAYS, tamper
from tests.test_promises import _harness


class ChecksCase(unittest.TestCase):
    def built(self, value: int = 2, **settings: Any) -> tuple[World, Work, Path]:
        """A project whose only check wants VALUE to be 2 and counts how often it ran."""
        w: World = self.enterContext(world(**settings))
        count = w.home / "count"
        _harness(w, f"python3 -c \"import app; open('{count}', 'a').write('x'); assert app.VALUE == 2\"")
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(value, opens_pr=w.forge is not None)["ok"])
        return w, j, count

    def append(self, j: Work, run: dict[str, Any]) -> None:
        ledger.append(j.id, lambda _: [ledger.New("observation.recorded", "system", run)])

    def runs(self, j: Work) -> list[tuple[Any, ...]]:
        return [(e.data["unit"], e.data["head"], e.data["result"]) for e in ledger.read(j.id)
                if e.type == "observation.recorded" and e.data["kind"] == "checks"]


class TestTheRecord(ChecksCase):
    def test_it_is_recorded_before_a_reviewer_starts_and_a_failure_starts_none(self) -> None:
        for value, result in ((2, "pass"), (3, "fail")):
            for settings in ({}, {"hosted": True, "publish_policy": "auto"}):
                with self.subTest(result=result, hosted=bool(settings)):
                    w, j, _ = self.built(value, **settings)
                    self.assertEqual(bool(j.verify(unit="value").get("ok")), result == "pass")
                    self.assertEqual(self.runs(j), [("value", j.head, result)])
                    self.assertEqual(sorted(j.reviewers()), sorted(REVIEWERS) if result == "pass" else [])
                    order = [e.type for e in ledger.read(j.id)]
                    if "round.opened" in order:
                        self.assertLess(order.index("observation.recorded"), order.index("round.opened"))

    def test_a_run_that_cannot_be_recorded_starts_no_review(self) -> None:
        w, j, count = self.built()
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertFalse(j.verify(unit="value").get("ok"))
        self.assertEqual((j.reviewers(), self.runs(j)), ([], []))
        self.assertTrue(j.verify(unit="value")["ok"])
        self.assertEqual(self.runs(j), [("value", j.head, "pass")])

    def test_the_same_commit_is_checked_once_and_the_next_one_again(self) -> None:
        w, j, count = self.built()
        j.review(code="reject", unit="value")
        ran = count.read_text()
        self.assertTrue(ran)
        j.review(unit="value")
        w.tick()
        self.assertEqual((count.read_text(), len(self.runs(j))), (ran, 1), "nothing changed, so nothing ran")
        more = {"seed_branch": j.branch, "base_branch": "main"} if j.change is None else {"change_id": j.change}
        self.assertTrue(j.spawn_build("More", "Add more.", unit="value", **more)["ok"])
        self.assertTrue(j.build(2, files={"more.py": "MORE = 1\n"})["ok"])
        self.assertTrue(j.verify(unit="value")["ok"])
        self.assertGreater(len(count.read_text()), len(ran))
        self.assertEqual([head for _, head, _ in self.runs(j)][-1], j.head)
        self.assertEqual(len(self.runs(j)), 2)

    def test_a_damaged_run_stops_landing_and_every_page_says_so(self) -> None:
        for actor, data in (("system", {"result": "maybe"}), ("system", {"result": "fail"}), ("system", {"head": "b" * 40}),
                            ("system", {"receipt": "pass"}), ("worker", {})):
            with self.subTest(actor=actor, data=data):
                w, j, _ = self.built()
                j.review(unit="value")
                w.tick()
                [good] = [e.data for e in ledger.read(j.id) if e.type == "observation.recorded" and e.data["kind"] == "checks"]
                ledger.append(j.id, lambda _, by=actor, bad={**good, **data}: [ledger.New("observation.recorded", by, bad)])
                self.assertFalse(j.land().get("merged"))
                for path in ("/v2/workstreams", f"/v2/workstreams/{j.id}", "/v2/inbox", "/v2/trail"):
                    code, body = w.api("GET", path)
                    self.assertEqual((code, body["detail"]["code"]), (503, "store_unavailable"), path)

    def test_a_damaged_run_elsewhere_does_not_stop_new_work(self) -> None:
        w, j, _ = self.built()
        bad = {"kind": "checks", "unit": None, "head": "b" * 40, "result": "maybe"}
        ledger.append(j.id, lambda _: [ledger.New("observation.recorded", "system", bad)])
        k = w.start(mode="quick", title="Elsewhere")
        self.assertTrue(k.build(files={"k.py": "K = 1\n"})["ok"])

    def test_a_damaged_run_elsewhere_stops_no_landing_and_no_question(self) -> None:
        """It stops its own Workstream, and whoever lands the same change or the same commit."""
        for settings in ({}, {"hosted": True, "publish_policy": "auto"}):
            with self.subTest(hosted=bool(settings)):
                w, j, _ = self.built(**settings)
                j.review(unit="value")
                k = w.start(mode="quick", title="Elsewhere")
                bad = {"kind": "checks", "unit": None, "head": "b" * 40, "result": "maybe"}
                self.append(k, bad)
                with self.assertLogs(level="WARNING") as said:
                    command_questions.recover()
                self.assertIn(k.id, str(said.output))
                self.assertTrue(j.land()["merged"])

    def test_a_damaged_run_elsewhere_about_the_same_change_stops_it(self) -> None:
        for about in ("change", "commit"):
            with self.subTest(about=about):
                w, j, _ = self.built(hosted=True, publish_policy="auto")
                j.review(unit="value")
                k = w.start(mode="quick", title="Elsewhere")
                bad = {"kind": "checks", "unit": None, "head": j.head if about == "commit" else "b" * 40, "result": "maybe",
                       "receipt": {"repo": w.name, "pr_number": j.change if about == "change" else 999}}
                self.append(k, bad)
                self.assertFalse(j.land().get("merged"))

    def test_the_old_trail_no_longer_holds_it(self) -> None:
        from factonio.trail.store import resolve_db_path

        w, j, _ = self.built()
        j.review(unit="value")
        with closing(sqlite3.connect(resolve_db_path(None))) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM decisions WHERE decision = 'mechanical_verify'").fetchone()[0], 0)
        self.assertTrue(j.land()["merged"])


class TestTheNextBuilder(ChecksCase):
    def test_it_hears_which_check_failed_whatever_happened_to_the_card(self) -> None:
        for how, settings in (("untouched", {}), ("untouched", {"hosted": True, "publish_policy": "auto"}), *((way, {}) for way in WAYS)):
            with self.subTest(how=how, hosted=bool(settings)):
                w, j, _ = self.built(3, **settings)
                self.assertFalse(j.verify(unit="value").get("ok"))
                if how != "untouched":
                    tamper(j.last("build").id, how)
                    w.tick()
                self.assertTrue(j.repair(2)["ok"])
                self.assertIn("Required hook 'value' failed", j.reads("build"))
                first, second = [e.data for e in ledger.read(j.id) if e.type == "attempt.started"]
                self.assertEqual((first["charge"], second["charge"]), (0, 1))
                self.assertTrue(second["mandatory"], "it has to answer for the failed check")
                self.assertTrue(j.verify(unit="value")["ok"])


if __name__ == "__main__":
    unittest.main()
