"""Pausing, resuming and marking done go by the record. Written by the reviewer: do not edit.

`R27`, `R33` and `R34` of `docs/PROMISES.md`. What is done to a finished Card while work is paused, or before the owner marks it done, changes
neither what starts again nor what is still open.
"""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.ledger import store
from factonio.orchestrator.pause import listed_states
from tests._promise_world import REVIEWERS, Work, World, _host, world
from tests.test_any_finished_card import EVERY_WAY, disturb
from tests.test_plan_record import tamper

STAGES = {"built": None, "rejected": "reject", "passed": "pass"}


def ends_without_a_word(card: str) -> None:
    """Somebody dragged the Card to Done in Hermes. Its worker never handed anything over."""

    def end(_: Any, conn: Any) -> None:
        with conn:
            conn.execute("UPDATE tasks SET status='done' WHERE id=?", (card,))

    _host(end)


class RecordCase(unittest.TestCase):
    def at(self, w: World, stage: str) -> Work:
        """Planned work whose Build is finished, and reviewed unless ``stage`` is ``built``."""
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(3 if stage == "rejected" else 2, opens_pr=True)["ok"])
        if verdict := STAGES[stage]:
            j.review(unit="value", code=verdict)
        w.tick()
        return j

    def disturb_all(self, j: Work, how: str) -> None:
        finished = [c.id for c in j.cards() if c.status == "done"]
        for card in finished[:-1] if how == "archived" else finished:  # archiving all of them puts the Workstream away
            disturb(card, how)


class TestResuming(RecordCase):
    def resumed(self, stage: str, how: str | None) -> tuple[Any, ...]:
        """What the owner's resume says, what it starts and what waits afterwards."""
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, stage)
            self.assertTrue(w.owner("pause", j.id)["paused"])
            if how:
                self.disturb_all(j, how)
            before = len(ledger.read(j.id))
            said = w.owner_types("resume", j.id)
            w.tick()
            new = [(e.type, e.data.get("kind")) for e in ledger.read(j.id)[before:]]
            return said["exit"], new, sorted(about for _, about in w.waiting()), j.shown()["status"]

    def test_it_goes_on_from_what_was_recorded(self) -> None:
        for stage in STAGES:
            untouched = self.resumed(stage, None)
            self.assertEqual(untouched[0], 0)
            self.assertEqual("round.opened" in [t for t, _ in untouched[1]], stage == "built", "only an unreviewed Build gets a review")
            for how in EVERY_WAY:
                with self.subTest(stage=stage, how=how):
                    self.assertEqual(self.resumed(stage, how), untouched)

    def test_a_rejection_still_waits_for_the_owner_and_gets_no_second_review(self) -> None:
        for how in EVERY_WAY:
            with self.subTest(how=how), world(hosted=True, merge_policy="auto", publish_policy="auto") as w:
                j = self.at(w, "rejected")
                self.assertTrue(w.owner("pause", j.id)["paused"])
                self.disturb_all(j, how)
                self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
                w.tick()
                self.assertEqual([e.data["unit"] for e in ledger.read(j.id) if e.type == "round.opened"], ["value"])
                self.assertIn("accept", w.offers(j.id, "rejection"))
                self.assertFalse(j.agent("land").get("merged"))


    def test_a_repair_that_was_put_away_does_not_hold_the_work_up(self) -> None:
        """Its Card was archived or deleted before it handed anything over. The rejection it came from waits for the owner again."""
        for way in ("archived", "deleted"):
            with self.subTest(way=way), world(hosted=True, publish_policy="auto", max_retries="3") as w:
                j = self.at(w, "rejected")
                self.assertTrue(j.spawn_build("Again", "Fix it.", unit="value")["ok"])
                self.assertTrue(w.owner("pause", j.id)["paused"])
                tamper(j.last("build").id, way)
                self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
                w.tick()
                self.assertEqual(len([e for e in ledger.read(j.id) if e.type == "round.opened"]), 1, "the same commit is not reviewed again")

    def test_a_build_that_ended_without_a_handoff_is_not_passed_over(self) -> None:
        with world(hosted=True, publish_policy="auto", max_retries="3") as w:
            j = self.at(w, "rejected")
            self.assertTrue(j.spawn_build("Again", "Fix it.", unit="value")["ok"])
            self.assertTrue(w.owner("pause", j.id)["paused"])
            ends_without_a_word(j.last("build").id)
            said = w.owner_types("resume", j.id)
            self.assertNotEqual(said["exit"], 0)
            self.assertIn("recorded no target or head", said["error"])


class TestTheListOfPauses(RecordCase):
    """A list of Workstreams asks for the pause of each row. It reads only the histories that can hold one."""

    def test_it_reads_only_what_was_ever_held(self) -> None:
        with world() as w:
            quiet = [w.start(mode="quick", title=f"Quiet {n}") for n in range(3)]
            held, back = w.start(mode="quick", title="Held"), w.start(mode="quick", title="Back")
            for j in (held, back):
                self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
            self.assertEqual(w.owner_types("resume", back.id)["exit"], 0)
            names = [j.id for j in (*quiet, held, back)]
            with mock.patch.object(store, "_history", wraps=store._history) as read:
                shown = listed_states(names)
            self.assertEqual(shown, {**{j.id: False for j in quiet}, held.id: True, back.id: False})
            self.assertEqual(read.call_count, 2)

    def test_what_cannot_be_read_is_unknown_and_never_running(self) -> None:
        with world() as w:
            held, other = w.start(mode="quick", title="Held"), w.start(mode="quick", title="Other")
            self.assertEqual(w.owner_types("pause", held.id)["exit"], 0)
            with closing(sqlite3.connect(ledger.ledger_path())) as db, db:
                guards = db.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall()
                for name, _ in guards:
                    db.execute(f"DROP TRIGGER {name}")
                self.assertEqual(db.execute("UPDATE events SET data='{damaged' WHERE stream=? AND json_extract(data, '$.kind')='pause'",
                                            (held.id,)).rowcount, 1)
                for _, sql in guards:
                    db.execute(sql)
            self.assertEqual(listed_states([held.id, other.id]), {held.id: None, other.id: False})


class TestBringingBackFromTheArchive(RecordCase):
    """On the Hermes board an archived Card can be dragged back. Then its Workstream goes on, however it was archived."""

    def put_away(self, w: World, j: Work, how: str) -> dict[str, str]:
        before = {c.id: c.status for c in j.cards()}
        if how == "command":
            self.assertEqual(w.owner_types("archive", j.id, "--why", "Not now.")["exit"], 0)
        else:
            j.archive()
        w.tick()
        self.assertEqual(w.api("GET", "/v2/workstreams")[1]["workstreams"], [])
        self.assertIn("is archived", w.tool("factonio_spawn_build", repo=w.name, workstream=j.id, title="More", body="More.")["error"])
        return before

    def drag_back(self, before: dict[str, str]) -> None:
        def drag(kb: Any, conn: Any) -> None:
            with conn:
                conn.executemany("UPDATE tasks SET status=? WHERE id=?", [(s, c) for c, s in before.items()])

        _host(drag)

    def test_it_goes_on_where_it_was(self) -> None:
        for how in ("command", "by hand"):
            for stage in ("passed", "built", "in review"):
                with self.subTest(how=how, stage=stage), world(hosted=True, publish_policy="auto", merge_policy="auto") as w:
                    j = self.at(w, "passed" if stage == "passed" else "built")
                    if stage == "in review":
                        self.assertTrue(j.verify(unit="value")["ok"])
                        w.tick()
                    shown = {k: j.shown()[k] for k in ("status", "units")}
                    before = self.put_away(w, j, how)
                    self.drag_back(before)
                    w.tick()
                    self.assertEqual({k: j.shown()[k] for k in shown}, shown)
                    if stage == "built":
                        self.assertTrue(j.verify(unit="value")["ok"])
                    for role in REVIEWERS if stage != "passed" else ():
                        self.assertTrue(j.report(role)["ok"])
                    self.assertTrue(j.agent("land")["merged"])

    def test_what_waited_for_the_owner_waits_again(self) -> None:
        for about in ("rejection", "limit", "question"):
            with self.subTest(about=about), world(hosted=True, publish_policy="auto", max_retries="1") as w:
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                if about == "question":
                    w.question(j.ready("build").id)
                else:
                    self.assertTrue(j.build(3, opens_pr=True)["ok"])
                    j.review(code="reject", unit="value")
                if about == "limit":
                    self.assertTrue(j.repair(4)["ok"])
                    j.review(code="reject", issue="VALUE has another problem", unit="value")
                    self.assertFalse(j.repair(5).get("ok"))
                    self.assertTrue(j.assess()["ok"])
                w.tick()
                self.assertEqual(w.waiting(), [(j.id, about)])
                for _ in range(2):
                    before = self.put_away(w, j, "command")
                    self.assertEqual(w.waiting(), [])
                    self.drag_back(before)
                    for _ in range(3):
                        w.tick()
                    self.assertEqual(w.waiting(), [(j.id, about)])

    def test_work_whose_cards_were_all_deleted_can_be_put_away(self) -> None:
        """It is listed, so the owner must be able to take it off the list."""
        for mode in ("quick", "feature"):
            with self.subTest(mode=mode), world(hosted=True, publish_policy="auto") as w:
                j = w.start(mode=mode)
                for card in w.cards(j.id):
                    tamper(card.id, "deleted")
                self.assertEqual([i["workstream"] for i in w.api("GET", "/v2/workstreams")[1]["workstreams"]], [j.id])
                self.assertEqual(w.owner_types("archive", j.id)["exit"], 0)
                self.assertEqual(w.api("GET", "/v2/workstreams")[1]["workstreams"], [])
                known = len(ledger.read(j.id))
                self.assertEqual(w.owner_types("archive", j.id)["exit"], 0)
                self.assertEqual(len(ledger.read(j.id)), known)
                self.assertNotEqual(w.owner_types("archive", "nobody-started-this")["exit"], 0)

    def test_work_is_listed_on_the_board_that_accepted_it_only(self) -> None:
        import os
        from unittest import mock

        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        for mode in ("quick", "feature"):
            with self.subTest(mode=mode), world(hosted=True, publish_policy="auto") as w:
                j = w.start(mode=mode)
                create_board("other")
                with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(kb.kanban_db_path(board="other"))):
                    self.assertEqual(w.api("GET", "/v2/workstreams")[1]["workstreams"], [])
                self.assertEqual([i["workstream"] for i in w.api("GET", "/v2/workstreams")[1]["workstreams"]], [j.id])

    def test_it_stays_away_when_its_cards_are_deleted(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "passed")
            for card in self.put_away(w, j, "command"):
                tamper(card, "deleted")
            w.tick()
            self.assertEqual(w.api("GET", "/v2/workstreams")[1]["workstreams"], [])
            self.assertIn("is archived", w.tool("factonio_spawn_build", repo=w.name, workstream=j.id, title="More", body="More.")["error"])


class TestMarkingDone(RecordCase):
    def done(self, w: World, j: Work) -> bool:
        return bool(w.owner_types("done", j.id).get("done"))

    def test_what_somebody_merged_or_closed_on_github_can_be_marked_done(self) -> None:
        for stage in ("built", "rejected", "passed"):
            for ended in ("merged", "closed"):
                with self.subTest(stage=stage, ended=ended), world(hosted=True, publish_policy="auto") as w:
                    j = self.at(w, stage)
                    assert w.forge is not None
                    w.forge.merged_by_hand(j.change) if ended == "merged" else w.forge.pr(j.change, state="CLOSED")
                    w.forge.set(down=True)
                    said = w.owner_types("done", j.id)
                    self.assertFalse(said.get("done"), "nobody could ask GitHub")
                    self.assertIn(f"The forge could not be read for #{j.change}", said["error"])
                    w.forge.set(down=False)
                    self.assertTrue(self.done(w, j))
                    self.assertEqual(j.shown()["status"], "done")

    def test_what_was_reopened_on_github_is_open_again(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "passed")
            assert w.forge is not None
            w.forge.pr(j.change, state="CLOSED")
            self.assertTrue(self.done(w, j))
            w.forge.pr(j.change, state="OPEN")
            self.assertFalse(self.done(w, j))
            self.assertNotEqual(j.shown()["status"], "done")

    def test_what_factonio_closed_and_somebody_reopened_is_open_again(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "built")
            assert w.forge is not None
            self.assertTrue(w.owner_types("close-change", w.name, str(j.change))["closed"])
            self.assertTrue(self.done(w, j))
            w.forge.pr(j.change, state="OPEN")
            self.assertFalse(self.done(w, j))
            self.assertNotEqual(j.shown()["status"], "done")
            w.forge.pr(j.change, state="CLOSED")
            self.assertTrue(self.done(w, j))
            w.forge.pr(j.change, state="OPEN")
            self.assertTrue(j.review(code="reject")["ok"], "a new review shows that it is open, without a look by Done")
            w.tick()
            self.assertEqual(j.verdict_shown("verify:code"), "reject")
            self.assertEqual(w.waiting(), [(j.id, "rejection")])

    def test_resuming_starts_the_review_of_a_reopened_change_and_of_no_closed_one(self) -> None:
        for reopened in (True, False):
            with self.subTest(reopened=reopened), world(hosted=True, publish_policy="auto") as w:
                j = self.at(w, "built")
                assert w.forge is not None
                self.assertTrue(w.owner_types("close-change", w.name, str(j.change))["closed"])
                self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
                if reopened:
                    w.forge.pr(j.change, state="OPEN")
                w.forge.set(down=True)
                said = w.owner_types("resume", j.id)
                self.assertIn(f"The forge could not be read for #{j.change}", said["error"])
                w.forge.set(down=False)
                self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
                self.assertEqual(bool(j.reviewers()), reopened)

    def test_done_ends_with_new_work_even_when_its_card_is_gone(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "passed")
            self.assertTrue(j.land()["merged"])
            self.assertTrue(self.done(w, j))
            self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
            self.assertTrue(j.define(9, goal="app.VALUE is 9.", units=("nine",))["ok"])
            w.tick()
            self.assertNotEqual(j.shown()["status"], "done")
            tamper(j.last("define").id, "deleted")
            self.assertNotEqual(j.shown()["status"], "done", "a new plan waits for its Build")

    def test_a_worker_cannot_mark_work_done(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "built")
            assert w.forge is not None
            w.forge.pr(j.change, state="CLOSED")
            cards = [c.id for c in j.cards()]
            for actor in ("worker", "orchestrator"):
                ledger.append(j.id, lambda _, actor=actor: [
                    ledger.New("observation.recorded", "system", {"kind": "change_seen", "repo": "acme/app", "change_id": j.change, "state": "closed"}),
                    ledger.New("observation.recorded", actor, {"kind": "done", "card_ids": cards})])
                self.assertEqual(j.shown()["status"] == "done", actor == "orchestrator")

    def test_a_build_that_was_put_away_before_it_handed_over_holds_nothing(self) -> None:
        for way in ("archived", "deleted"):
            with self.subTest(way=way), world(hosted=True, publish_policy="auto") as w:
                j = self.at(w, "passed")
                self.assertTrue(j.land()["merged"])
                self.assertTrue(j.spawn_build("More", "Another try.", unit="value", allow_closed_workstream=True)["ok"])
                self.assertFalse(self.done(w, j), "its worker is still there")
                ends_without_a_word(j.last("build").id)
                self.assertFalse(self.done(w, j), "what it did is not known")
                tamper(j.last("build").id, way)
                self.assertTrue(self.done(w, j))

    def test_an_open_change_is_never_done(self) -> None:
        for stage in STAGES:
            for how in EVERY_WAY:
                with self.subTest(stage=stage, how=how), world(hosted=True, publish_policy="auto") as w:
                    j = self.at(w, stage)
                    self.disturb_all(j, how)
                    w.tick()
                    self.assertFalse(w.owner("done", j.id).get("done"))
                    self.assertNotEqual(j.shown()["status"], "done")

    def test_what_landed_is_done_whatever_happened_to_its_cards(self) -> None:
        for how in EVERY_WAY:
            with self.subTest(how=how), world(hosted=True, publish_policy="auto") as w:
                j = self.at(w, "passed")
                self.assertTrue(j.land()["merged"])
                w.tick()
                self.disturb_all(j, how)
                w.tick()
                self.assertEqual(j.shown()["status"], "done")
                self.assertTrue(w.owner("done", j.id)["done"])

    def test_a_damaged_end_proves_nothing_and_stops_nobody_else(self) -> None:
        for kind in ("done", "close_change", "archive_workstream"):
            with self.subTest(kind=kind), world(hosted=True, publish_policy="auto") as w:
                a, b = self.at(w, "passed"), w.start(title="Elsewhere")
                self.assertTrue(b.build(opens_pr=True, files={"b.py": "B = 1\n"})["ok"])
                b.review()
                w.tick()
                if kind == "done":
                    ledger.append(a.id, lambda _: [ledger.New("observation.recorded", "orchestrator", {"kind": "done"})])
                else:
                    ledger.append(a.id, lambda _, kind=kind: [ledger.New("action.requested", "owner", {"kind": kind}),
                                                              ledger.New("action.settled", "system", {"outcome": "done"}, cause=ledger.PREVIOUS)])
                self.assertTrue(b.land()["merged"])
                self.assertTrue(self.done(w, b))
                self.assertFalse(self.done(w, a))
                self.assertEqual({j.id: j.shown()["status"] == "done" for j in (a, b)}, {a.id: False, b.id: True})

    def test_done_is_recorded_or_it_is_not_done(self) -> None:
        with world(hosted=True, publish_policy="auto") as w:
            j = self.at(w, "passed")
            self.assertTrue(j.land()["merged"])
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
                self.assertFalse(w.owner_types("done", j.id).get("done"))
            self.assertTrue(w.owner_types("done", j.id)["done"])
            self.assertTrue([e for e in ledger.read(j.id) if e.actor == "owner" and "done" in str(e.data.get("kind"))], "who said so is on record")


if __name__ == "__main__":
    unittest.main()
