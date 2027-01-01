"""What landed is a record, not a Card. Written by the reviewer: do not edit.

`R34` and `R36` of `docs/PROMISES.md`. A Workstream is done when each Unit of its plan landed. Where it landed makes no difference, and
neither does anything that happens to a Card afterwards.
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from typing import Any

from tests._promise_world import Work, World, _git, _host, plan, world
from tests.test_plan_record import WAYS, tamper
from tests.test_plan_typed import TypedCase


class LandedCase(TypedCase):
    def started(self, mode: str = "feature", *, hosted: bool = False, units: tuple[str, ...] = ("value",)) -> tuple[World, Work]:
        settings: dict[str, Any] = {"publish_policy": "auto"} if hosted else {}
        w: World = self.enterContext(world(hosted=hosted, **settings))
        j = w.start(mode=mode)
        if mode == "feature":
            self.assertTrue(j.define(units=units)["ok"])
            self.assertTrue(j.spawn_build(unit="value")["ok"])
        return w, j

    def lands(self, w: World, j: Work, *, hosted: bool) -> None:
        self.assertTrue(j.build(opens_pr=hosted)["ok"])
        j.review()
        self.assertTrue(j.land()["merged"])
        w.tick()

    def next_unit_lands(self, w: World, j: Work, unit: str) -> None:
        j.unit, j.change = unit, None
        self.assertTrue(j.spawn_build(unit=unit)["ok"])
        self.assertTrue(j.build(9, opens_pr=True)["ok"])
        j.review(unit=unit)
        self.assertTrue(j.land()["merged"])
        w.tick()

    def status(self, j: Work) -> str:
        return str(j.shown()["status"])


class TestWhoseChangeItIs(LandedCase):
    def test_a_pause_holds_however_the_change_is_named(self) -> None:
        """A published Build hands over its pull request and no branch. An agent that names only the branch still meets the pause, on
        the first Build and on a repair, also when the worker never handed over."""
        for built in ("first", "repair", "cut off"):
            with self.subTest(built=built):
                w: World = self.enterContext(world(hosted=True, merge_policy="auto", publish_policy="auto"))
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                if built == "cut off":
                    card = j.ready("build").id
                    w.claim(card)
                    tree = Path(w.card(card).workspace_path)
                    j.head, j.branch = (_git(tree, *ask).strip() for ask in (("rev-parse", "HEAD"), ("branch", "--show-current")))
                    _host(lambda kb, conn, card=card: kb.complete_task(conn, card, summary="Finished after an interruption.", metadata={}))
                else:
                    self.assertTrue(j.build(3, opens_pr=True)["ok"])
                if built == "repair":
                    j.review(code="reject")
                    self.assertTrue(j.repair(2)["ok"])
                self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
                w.tick()
                said = j.agent("publish", workstream="")
                self.assertFalse(said.get("published"), said)
                self.assertRegex(str(said.get("error")), r"is paused")


class TestDone(LandedCase):
    def test_landed_work_is_done_wherever_it_landed_and_stays_done(self) -> None:
        for mode in ("quick", "feature"):
            for hosted in (False, True):
                for how in ("untouched", *WAYS):
                    with self.subTest(mode=mode, hosted=hosted, how=how):
                        w, j = self.started(mode, hosted=hosted)
                        self.lands(w, j, hosted=hosted)
                        if how != "untouched":
                            tamper(j.last("build").id, how)
                            w.tick()
                        self.assertEqual(self.status(j), "done")
                        self.assertEqual(w.waiting(), [])

    def test_landed_work_counts_when_somebody_else_finished_its_card(self) -> None:
        """A worker was cut off after it opened the pull request, and the orchestrator closed its Card."""
        w, j = self.started("feature", hosted=True)
        card = j.ready("build").id
        w.claim(card)
        tree = Path(w.card(card).workspace_path)
        (tree / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        _git(tree, "commit", "-qam", "feat: value")
        j.head, j.branch = (_git(tree, *ask).strip() for ask in (("rev-parse", "HEAD"), ("branch", "--show-current")))
        _git(tree, "push", "-q", "origin", j.branch)
        url = subprocess.run(["gh", "pr", "create", "--head", j.branch, "--base", "main", "--title", "feat: value", "--body", "Sets VALUE."],
                             capture_output=True, text=True, check=True).stdout.strip()
        j.change = int(url.rsplit("/", 1)[1])
        report = {"repo": w.name, "pr_number": j.change, "published_pr": url, "head_sha": j.head, "completed_by": "orchestrator"}
        _host(lambda kb, conn: kb.complete_task(conn, card, summary="Finished after an interruption.", metadata=report))
        w.tick()
        j.review(unit="value")
        self.assertTrue(j.land()["merged"])
        w.tick()
        self.assertEqual(self.status(j), "done")

    def test_landed_work_counts_while_the_newer_plan_promises_it_the_same(self) -> None:
        """The owner changes the plan after the first of two Units landed. What landed is not built again unless its own promise changed."""
        def other(d: dict[str, Any]) -> None:
            d["criteria"][1]["outcome"] = "other.OTHER is 9."

        def approach(d: dict[str, Any]) -> None:
            d["approach"] = "Edit the constant by hand."

        def itself(d: dict[str, Any]) -> None:
            d["criteria"][0]["outcome"] = "app.VALUE is 9."

        def excluded(d: dict[str, Any]) -> None:
            d["non_goals"] = ["No other file changes."]

        for change, counts in ((other, True), (approach, True), (itself, False), (excluded, False)):
            with self.subTest(changed=change.__name__):
                w, j = self.started("feature", hosted=True, units=("value", "other"))
                self.lands(w, j, hosted=True)
                self.assertTrue(w.offers(j.id, "plan in force")["change"].press("Not like this.").taken)
                w.tick()
                written = plan(units=("value", "other"))
                change(written)
                self.assertTrue(self.hands_off(w, j, written)["ok"])
                w.tick()
                self.assertNotEqual(self.status(j), "done", "a Unit is left")
                self.next_unit_lands(w, j, "other")
                self.assertEqual(self.status(j) == "done", counts)

    def test_a_follow_up_that_did_not_land_leaves_it_open_whatever_lands_next(self) -> None:
        w, j = self.started("feature", hosted=True, units=("value", "other"))
        self.lands(w, j, hosted=True)
        j.change = None
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(5, opens_pr=True)["ok"])
        self.next_unit_lands(w, j, "other")
        self.assertNotEqual(self.status(j), "done", "the newer change of the first Unit is still open")

    def test_a_follow_up_that_was_cut_off_leaves_it_open(self) -> None:
        w, j = self.started("feature", hosted=True)
        self.lands(w, j, hosted=True)
        self.assertTrue(j.spawn_build(unit="value", allow_closed_workstream=True)["ok"])
        card = j.ready("build").id
        w.claim(card)
        _host(lambda kb, conn: kb.complete_task(conn, card, summary="Finished after an interruption.", metadata={}))
        w.tick()
        self.assertNotEqual(self.status(j), "done", "nobody knows what became of it")

    def test_the_last_landing_does_not_finish_work_whose_newer_plan_waits_for_the_owner(self) -> None:
        w, j = self.started("feature", hosted=True)
        self.assertTrue(j.build(opens_pr=True)["ok"])
        j.review()
        self.assertTrue(w.offers(j.id, "plan in force")["change"].press("Make it nine.").taken)
        w.tick()
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
        written = plan()
        written["approach"] = "Edit the constant by hand."
        self.assertTrue(self.hands_off(w, j, written)["ok"])
        w.tick()
        self.assertTrue(j.land()["merged"], "the owner may still land what was reviewed")
        w.tick()
        self.assertNotEqual(self.status(j), "done")
        self.assertTrue(w.waiting(), "the newer plan still asks")

    def test_a_follow_up_that_turned_out_to_be_covered_changes_nothing(self) -> None:
        w, j = self.started("feature", hosted=True)
        self.lands(w, j, hosted=True)
        self.assertTrue(j.spawn_build(unit="value", allow_closed_workstream=True)["ok"])
        card = j.ready("build").id
        w.claim(card)
        w.tick()
        self.assertNotEqual(self.status(j), "done", "it runs")
        self.assertTrue(w.work(card, metadata={"duplicate_of": "https://github.com/acme/app/pull/7", "fix_commit": "a" * 40, "pr_opened": False,
                                               "verified_at": f"origin/main {'b' * 40}", "changed_files": []})["ok"])
        w.tick()
        self.assertEqual(self.status(j), "done")

    def test_a_plan_with_a_unit_left_is_not_done_whatever_happens_to_the_cards(self) -> None:
        for how in ("untouched", *WAYS):
            with self.subTest(how=how):
                w, j = self.started("feature", hosted=True, units=("value", "other"))
                self.lands(w, j, hosted=True)
                if how != "untouched":
                    tamper(j.last("build").id, how)
                    w.tick()
                self.assertNotEqual(self.status(j), "done")
                self.assertTrue(j.spawn_build(unit="other")["ok"], "the Unit that is left can start")

    def test_a_reviewed_change_that_did_not_land_is_not_done(self) -> None:
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                w, j = self.started("feature", hosted=hosted)
                self.assertTrue(j.build(opens_pr=hosted)["ok"])
                j.review()
                w.tick()
                self.assertNotEqual(self.status(j), "done")

    def test_more_work_asked_for_afterwards_opens_it_again(self) -> None:
        for hosted in (False, True):
            with self.subTest(hosted=hosted):
                w, j = self.started("feature", hosted=hosted)
                self.lands(w, j, hosted=hosted)
                self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature",
                                       title=j.cards("define")[0].title.partition("] ")[2])["ok"])
                w.tick()
                self.assertNotEqual(self.status(j), "done")


if __name__ == "__main__":
    unittest.main()
