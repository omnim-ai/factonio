"""What a worker hands over that is neither a Build nor a review: a design, an assessment at the repair limit, the report of an
investigation. Written by the reviewer: do not edit.

`S5`, `S7`, `R17`, `R28` of `docs/PROMISES.md`. One result per assignment, by its own worker, for the work it was asked for. What was
handed over is what the owner answers and what the next worker gets.
"""

from __future__ import annotations

import re
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.ledger.observations import assessment_assignments, handoff, investigation, observations
from tests._promise_world import Work, World, _host, world
from tests._repo_fixtures import seed_mode
from tests.test_limit_choice import LimitCase
from tests.test_plan_choice import ChoiceCase
from tests.test_plan_record import tamper


def results(j: Work, kind: str) -> list[ledger.Event]:
    return observations(ledger.read(j.id), kind)


class TestADesign(ChoiceCase):
    def drawn(self) -> tuple[World, Work, str, Path]:
        w, j = self.planned(plans="auto", has_ui=True)
        return (w, j, *j.start_design())

    def approved(self, w: World, j: Work) -> bool:
        offers = w.offers(j.id, "design")
        done = bool(offers) and self.pressed(w, offers["approve"]) == 201
        w.tick()
        return done

    def test_what_was_handed_over_is_what_is_approved_and_built(self) -> None:
        for name in ("DESIGN.md", "mockups/desktop.png"):
            for when in ("before the answer", "after it"):
                with self.subTest(changed=name, when=when):
                    w, j, card, folder = self.drawn()
                    self.assertTrue(j.hand_over_design(card, folder)["ok"])
                    file, was = folder / name, (folder / name).read_bytes()
                    if when == "after it":
                        self.assertTrue(self.approved(w, j))
                    file.write_bytes(was[:-1] + b"!")
                    if when == "before the answer":
                        self.assertFalse(self.approved(w, j))
                    refused = j.spawn_build(unit="value")
                    self.assertFalse(refused.get("ok"))
                    self.assertIn("changed after handoff. Start a new Design", refused["error"])
                    file.write_bytes(was)
                    w.tick()
                    self.assertTrue(when == "after it" or self.approved(w, j), "it is asked again")
                    self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_what_is_written_on_its_card_neither_frees_a_build_nor_moves_the_design(self) -> None:
        """Build waits for an unfinished Design, whatever its plan says about screens and whatever somebody writes on the Card."""
        for ui in (False, True):
            for body in ("Nothing.", None):
                with self.subTest(ui=ui, body=body):
                    w, j = self.planned(plans="auto", has_ui=ui)
                    card, folder = j.start_design()
                    refused = j.spawn_build(unit="value")
                    if body:
                        _host(lambda kb, conn, c=card, b=body: (conn.execute("UPDATE tasks SET body=?, title='Mine' WHERE id=?", (b, c)),
                                                                conn.commit()))
                    self.assertEqual(j.spawn_build(unit="value"), refused)
                    self.assertIn("has not completed", refused["error"])
                    self.assertTrue(j.hand_over_design(card, folder)["ok"])
                    self.assertTrue(self.approved(w, j))
                    self.assertTrue(j.spawn_build(unit="value")["ok"])
                    self.assertIn(str(folder), j.cards("build")[-1].body)

    def test_a_card_nobody_ordered_is_no_design(self) -> None:
        w, j = self.planned(plans="auto")
        _host(lambda kb, conn: kb.create_task(conn, title="[design] Mine", tenant=j.id, assignee="factonio", skills=["factonio:design"],
                                              body=f"- Repository: `{w.name}`\n"))
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_a_damaged_assignment_holds_its_own_build_only(self) -> None:
        for damage in ("by a worker", "a second time", "not complete"):
            with self.subTest(damage=damage):
                w, j, card, folder = self.drawn()
                self.assertTrue(j.hand_over_design(card, folder)["ok"])
                self.assertTrue(self.approved(w, j))
                k = w.start(mode="quick", title="Elsewhere")
                [asked] = [e.data for e in ledger.read(j.id) if e.data.get("kind") == "design_assigned"]
                wrong = {"by a worker": {**asked, "card_id": "t_0"}, "a second time": asked, "not complete": {"kind": "design_assigned", "card_id": "t_0"}}
                actor = "worker" if damage == "by a worker" else "system"
                ledger.append(j.id, lambda _, a=actor, d=wrong[damage]: [ledger.New("observation.recorded", a, d)])
                refused = j.spawn_build(unit="value")
                self.assertFalse(refused.get("ok"))
                self.assertIn("what the designer was asked", refused["error"])
                self.assertTrue(k.build()["ok"])
                w.tick()
                self.assertEqual(w.api("GET", "/v2/workstreams")[0], 200)

    def test_one_for_work_without_a_plan_is_shown_to_the_owner_too(self) -> None:
        """`design_approval` is `ask` unless the owner says otherwise. The question holds nothing up and ends with the work."""
        for answer, starts in ((None, 0), ("approve", 0), ("send back", 1)):
            with self.subTest(answer=answer):
                w: World = self.enterContext(world())
                j = w.start(mode="quick")
                self.assertTrue(j.hand_over_design(*j.start_design())["ok"])
                w.tick()
                self.assertEqual(w.waiting(), [(j.id, "design")])
                if answer:
                    self.assertEqual(self.pressed(w, w.offers(j.id, "design")[answer], "Make it blue." if answer == "send back" else ""), 201)
                    w.tick()
                    self.assertEqual(w.waiting(), [])
                self.assertEqual(len(j.cards("design")), 1 + starts)
                self.assertTrue(j.build(2)["ok"])
                if not starts:
                    j.review()
                    self.assertTrue(j.land()["merged"])
                    w.tick()
                    self.assertEqual(w.waiting(), [])

    def test_one_without_its_text_is_not_handed_over(self) -> None:
        for text in (None, "", " \n"):
            with self.subTest(text=text):
                _, j, card, folder = self.drawn()
                (folder / "DESIGN.md").unlink()
                if text is not None:
                    (folder / "DESIGN.md").write_text(text, encoding="utf-8")
                self.assertFalse(j.hand_over_design(card, folder).get("ok"))
                self.assertEqual(results(j, "design"), [])
                (folder / "DESIGN.md").write_text("# Screen\n", encoding="utf-8")
                self.assertTrue(j.hand_over_design(card, folder)["ok"], "its worker can put it right")

    def test_only_the_run_that_was_assigned_hands_it_over(self) -> None:
        w, j, card, folder = self.drawn()
        run = w.claim(card)
        with mock.patch.object(w, "claim", return_value=run + 1):
            self.assertFalse(j.hand_over_design(card, folder).get("ok"))
        self.assertEqual(results(j, "design"), [])
        self.assertTrue(j.hand_over_design(card, folder)["ok"])

    def test_one_whose_plan_was_replaced_meanwhile_ends_and_is_not_used(self) -> None:
        w, j, old, folder = self.drawn()
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
        self.assertTrue(j.define(9, goal="app.VALUE is 9.", has_ui=True)["ok"])
        self.assertTrue(j.hand_over_design(old, folder)["ok"])
        self.assertEqual(w.card(old).status, "done")
        w.tick()
        self.assertEqual(w.offers(j.id, "design"), {})
        refused = j.spawn_build(unit="value")
        self.assertFalse(refused.get("ok"))
        self.assertIn("Start a new Design", refused["error"])
        self.assertTrue(j.hand_over_design(*j.start_design())["ok"])
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_one_for_a_plan_or_a_repository_nobody_asked_for_is_refused(self) -> None:
        w, j, card, folder = self.drawn()
        self.assertTrue(j.hand_over_design(card, folder)["ok"])
        [event] = results(j, "design")
        before = [e for e in ledger.read(j.id) if e.id != event.id]
        self.assertEqual(len(handoff(before, event.data)), 1)
        for other in ({"version": "0" * 64}, {"repository": "acme/other"}):
            with self.subTest(other=other), self.assertRaises(ValueError):
                handoff(before, {**event.data, **other})

    def test_a_build_and_its_reviewers_keep_the_design_it_started_with(self) -> None:
        w, j, card, first = self.drawn()
        self.assertTrue(j.hand_over_design(card, first)["ok"])
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertIn(str(first), j.reads("build"))
        card, second = j.start_design()
        self.assertTrue(j.hand_over_design(card, second)["ok"])
        self.assertNotEqual(first, second)
        self.assertTrue(self.approved(w, j))
        self.assertTrue(j.build(2)["ok"])
        self.assertTrue(j.verify(unit="value", impl_card_id=j.cards("build")[0].id)["ok"])
        for reviewer in ("verify:code", "verify:behavior"):
            self.assertIn(str(first), j.reads(reviewer))
            self.assertNotIn(str(second), j.reads(reviewer))


class TestAnAssessment(LimitCase):
    def test_it_is_handed_over_once(self) -> None:
        from factonio.config.config.settings import private_digest

        w = self.enterContext(world(max_retries="1"))
        with mock.patch.object(w, "work", wraps=w.work) as sent:
            _, j = self.at_limit(w=w)
        [event] = results(j, "assessment")
        events = ledger.read(j.id)
        assignment = assessment_assignments(events)[event.data["card_id"]]
        self.assertEqual(sent.call_args.args[0], event.data["card_id"])
        meta = sent.call_args.kwargs["metadata"]  # replay the original inventory in the order actually submitted
        mark = private_digest([assignment, meta])
        self.assertEqual(handoff(events, event.data, closed=True, original_mark=mark), [], "a lost answer is repeated")
        changed = {**event.data, "result": {**event.data["result"], "outcome": "complete_fix"}}
        with self.assertRaises(ValueError):
            handoff(events, changed, original_mark=private_digest([assignment, dict(meta, outcome="complete_fix")]))
        with self.assertRaises(ValueError):
            handoff(events, event.data, closed=True)
        before = [e for e in events if e.id != event.id]
        self.assertEqual(len(handoff(before, event.data)), 1)
        with self.assertRaises(ValueError):
            handoff(before, event.data, closed=True)

    def test_it_is_about_every_build_up_to_the_one_that_reported_last(self) -> None:
        w, j = self.at_limit()
        [event] = results(j, "assessment")
        before = [e for e in ledger.read(j.id) if e.id != event.id]
        self.assertEqual(len(event.data["builds"]), 2)
        for builds in (event.data["builds"][:1], event.data["builds"][1:], event.data["builds"][::-1]):
            with self.subTest(builds=builds), self.assertRaises(ValueError):
                handoff(before, {**event.data, "builds": builds})
        last = [e for e in before if e.type == "attempt.reported"][-1]
        with self.assertRaises(ValueError):
            handoff([e for e in before if e.id != last.id], event.data)

    def test_it_keeps_no_hidden_name(self) -> None:
        from factonio.entrypoints.agent_tools_retry import public_words
        from factonio.verification.retry_assessment import assessment_data
        w, j = self.at_limit()
        card = j.cards("assess")[0]
        row = {"id": card.id, "body": card.body, "workstream": j.id, "current_run_id": 1, "created_at": 1, "seq": 1}
        ids = results(j, "assessment")[0].data["open_ids"]
        meta = {"outcome": "different_approach", "why": "See rounding-trap.md.", "recommendation": "Read rounding-trap.md.",
                "inventory": [{"finding_ids": ids, "location": "app.py:1", "violation": "As in rounding-trap.md", "fix": "Set it."}]}
        self.assertIn("rounding-trap", str(assessment_data(row, meta, public_words(meta, []))))
        self.assertNotIn("rounding-trap", str(assessment_data(row, meta, public_words(meta, ["rounding-trap.md"]))))

    def test_it_decides_only_while_it_is_about_the_last_build(self) -> None:
        """The answer to it starts one more Build. When that one is rejected too, the old answer starts nothing again."""
        w, j = self.at_limit()
        self.assertTrue(w.offers(j.id, "limit")["one more Build"].press().taken)
        w.tick()
        self.assertTrue(j.build(6, corrections=j.corrections(j.ready("build").id))["ok"])
        j.review(code="reject", issue="VALUE has a third problem")
        w.tick()
        started = len(j.cards("build"))
        self.assertFalse(j.repair(7).get("ok"), "the limit holds again")
        self.assertEqual(len(j.cards("build")), started)


class TestAnAssessorThatWasPutAway(ChoiceCase):
    """Its Card is archived or deleted before it reported. The owner can drag an archived one back, a deleted one is gone."""

    def test_it_answers_for_everything_that_is_still_wrong(self) -> None:
        w, j, assessor = self.waiting("1", behavior="reject")
        card = j.ready("assess")
        ids = sorted(set(re.findall(r"\bt_[0-9a-f]+#\d+", card.body)))
        self.assertGreater(len(ids), 1)
        tamper_body = "UPDATE tasks SET body='Nothing is wrong.' WHERE id=?"
        _host(lambda kb, conn: (conn.execute(tamper_body, (assessor,)), conn.commit()))

        def report(listed: list[str]) -> dict[str, Any]:
            return w.work(assessor, metadata={"outcome": "complete_fix", "why": "It is computed.", "recommendation": "Compute it.",
                                              "inventory": [{"finding_ids": listed, "location": "app.py:1", "violation": "Wrong.", "fix": "Set it."}]})

        refused = report(ids[:1])
        self.assertFalse(refused.get("ok"))
        self.assertIn(ids[1], str(refused))
        self.assertTrue(report(ids)["ok"])

    def test_a_card_nobody_asked_for_reports_nothing(self) -> None:
        w, j, assessor = self.waiting("1")

        def copy(kb: Any, conn: Any) -> str:
            old = kb.get_task(conn, assessor)
            return str(kb.create_task(conn, title=old.title, body=old.body, tenant=j.id, assignee="factonio", skills=old.skills))

        with self.assertRaisesRegex(AssertionError, "No recorded assessment assignment"):
            said = w.work(_host(copy), metadata={"outcome": "different_approach", "why": "Because.", "recommendation": "Do it."})
            self.assertTrue(said.get("ok"), said)
        self.assertEqual(results(j, "assessment"), [])

    def test_only_factonio_assigns(self) -> None:
        w, j, assessor = self.waiting("1")
        events = ledger.read(j.id)
        self.assertEqual(list(assessment_assignments(events)), [assessor])
        [asked] = [e for e in events if e.data.get("kind") == "assessment_assigned"]
        for actor in ("worker", "orchestrator", "owner"):
            with self.assertRaises(ledger.LedgerUnavailable):
                assessment_assignments([replace(e, actor=actor) if e == asked else e for e in events])

    def waiting(self, max_retries: str, behavior: str = "pass", named: bool = True) -> tuple[World, Work, str]:
        """Rejected at the limit, or twice for the same reason with Retries left. The assessor has not started."""
        w: World = self.enterContext(world(hosted=True, publish_policy="auto", merge_policy="auto", max_retries=max_retries))
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(3, opens_pr=True)["ok"])
        for n in (4, 5):
            build = {"impl_card_id": j.cards("build")[-1].id} if named else {}  # most reviews name the Build they are for
            j.review(code="reject", behavior=behavior, issue="VALUE is wrong", unit="value", **build)
            w.tick()
            if not j.repair(n).get("ok"):
                break
        [assessor] = j.cards("assess")
        return w, j, assessor.id

    def asks_again(self, w: World, j: Work) -> list[str]:
        w.tick()
        self.assertFalse(j.spawn_build(unit="value").get("ok"), "the wait itself goes on")
        return [c.id for c in j.cards("assess") if c.status != "archived"]

    def test_a_deleted_one_is_replaced(self) -> None:
        for retries in ("1", "5"):
            with self.subTest(retries=retries):
                w, j, assessor = self.waiting(retries)
                tamper(assessor, "deleted")
                [another] = self.asks_again(w, j)
                self.assertNotEqual(another, assessor)
                self.assertEqual(self.asks_again(w, j), [another], "one is enough")
                self.assertTrue(j.assess()["ok"])
                w.tick()
                self.assertIn("another approach", w.offers(j.id, "limit"))

    def test_an_archived_one_can_come_back_and_report(self) -> None:
        w, j, assessor = self.waiting("5")
        for _ in range(2):
            tamper(assessor, "archived")
            self.assertEqual(self.asks_again(w, j), [])
            self.drag_back(assessor)
            self.assertEqual(self.asks_again(w, j), [assessor])
        self.assertTrue(j.assess()["ok"])
        w.tick()
        self.assertIn("another approach", w.offers(j.id, "limit"))

    def test_one_question_at_a_time_and_never_none(self) -> None:
        """While the assessor works nothing waits for the owner. Without one, the rejection does."""
        for named in (False, True):
            for how in ("archived", "deleted"):
                with self.subTest(how=how, named=named):
                    w, j, assessor = self.waiting("5", named=named)
                    w.tick()
                    self.assertEqual(w.waiting(), [])
                    for _ in range(2):
                        tamper(assessor, how)
                        for _ in range(3):
                            w.tick()
                        self.assertEqual(w.waiting(), [(j.id, "rejection")])
                        if how == "deleted":
                            [assessor] = self.asks_again(w, j)
                        else:
                            self.drag_back(assessor)
                        w.tick()
                        self.assertEqual(w.waiting(), [])
                    self.assertTrue(j.assess()["ok"])
                    w.tick()
                    self.assertEqual(w.waiting(), [(j.id, "limit")])

    def test_a_repair_that_was_deleted_gives_the_question_back(self) -> None:
        """Who archives a repair does not want to be asked again; `test_rejection_retry_stamps` holds that."""
        w: World = self.enterContext(world(hosted=True, publish_policy="auto", max_retries="5"))
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(3, opens_pr=True)["ok"])
        j.review(code="reject", unit="value", impl_card_id=j.cards("build")[-1].id)
        for _ in range(2):
            w.tick()
            self.assertEqual(w.waiting(), [(j.id, "rejection")])
            self.assertTrue(j.spawn_build(unit="value", change_id=j.change)["ok"])
            w.tick()
            self.assertEqual(w.waiting(), [], "a repair is on its way")
            tamper(j.cards("build")[-1].id, "deleted")
            w.tick()
        w.tick()
        self.assertEqual(w.press(w.offers(j.id, "rejection")["accept"].action, note="Known and harmless.")[0], 201)

    def test_another_unit_still_asks(self) -> None:
        w: World = self.enterContext(world(hosted=True, publish_policy="auto", max_retries="1"))
        j = w.start(mode="feature")
        self.assertTrue(j.define(units=("value", "other"))["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(3, opens_pr=True)["ok"])
        j.review(code="reject", unit="value")
        self.assertTrue(j.repair(4)["ok"])
        j.review(code="reject", issue="VALUE has a new problem", unit="value")
        self.assertFalse(j.repair(5).get("ok"))
        w.tick()
        self.assertEqual(w.waiting(), [], "the assessor of the first Unit works")
        before = [e.id for e in ledger.read(j.id) if e.type.startswith("decision.")]
        j.change = None
        self.assertTrue(j.spawn_build("Other", "Set OTHER.", unit="other")["ok"])
        self.assertTrue(j.build(2, opens_pr=True, files={"other.py": "OTHER = 1\n"})["ok"])
        j.review(code="reject", unit="other")
        w.tick()
        self.assertEqual(w.waiting(), [(j.id, "rejection")])
        [asked] = [e for e in ledger.read(j.id) if e.type.startswith("decision.") and e.id not in before]
        self.assertEqual(asked.data["facts"]["unit"], "other", "nothing more is written about the first Unit")

    def drag_back(self, card: str) -> None:
        _host(lambda kb, conn: (conn.execute("UPDATE tasks SET status='ready' WHERE id=?", (card,)), conn.commit()))

    def test_damage_stops_only_its_own_work(self) -> None:
        for actor, kind in (("system", "assessment_assigned"), ("worker", "assessment")):
            with self.subTest(kind=kind):
                self.damaged(actor, kind)

    def damaged(self, actor: str, kind: str) -> None:
        w, j, assessor = self.waiting("5")
        other = w.start(title="Elsewhere")
        self.assertTrue(other.build(opens_pr=True, files={"b.py": "B = 1\n"})["ok"])
        other.review()
        ledger.append(j.id, lambda _: [ledger.New("observation.recorded", actor, {"kind": kind, "card_id": assessor})])
        w.tick()
        self.assertRegex(str(j.spawn_build(unit="value")), "Cannot read what the assessor was asked|handoff in the record is unreadable")
        self.assertEqual(w.api("GET", "/v2/workstreams")[0], 200)
        self.assertEqual(w.api("GET", "/v2/inbox")[0], 200)
        self.assertTrue(other.agent("land")["merged"])


class TestAReport(unittest.TestCase):
    def looking(self) -> tuple[World, Work, str, str]:
        w: World = self.enterContext(world())
        j = w.start(mode="investigate", title="Look")
        [card] = j.cards()
        named = re.search(r"`(/[^`]+\.md)`", card.body)
        assert named, card.body
        Path(named[1]).parent.mkdir(parents=True, exist_ok=True)
        Path(named[1]).write_text("# It is a constant\n", encoding="utf-8")
        return w, j, str(card.id), named[1]

    def record(self, j: Work, actor: str, card: str, **kw: Any) -> None:
        cause = next(e.id for e in ledger.read(j.id) if e.type == "request.accepted")
        ledger.append(j.id, lambda _: [ledger.New("observation.recorded", actor, {"kind": "report", "card_id": card, "root_cause": ""}, cause=cause)])

    def test_only_its_own_worker_finishes_an_investigation(self) -> None:
        w, j, card, path = self.looking()
        self.assertNotEqual(j.shown()["status"], "done", "the file alone says nothing")
        self.record(j, "orchestrator", card)
        self.assertNotEqual(j.shown()["status"], "done")
        with self.assertRaises(ValueError):
            handoff(ledger.read(j.id), {"kind": "report", "card_id": "t_0ther", "root_cause": ""})
        self.assertTrue(w.work(card, metadata={"phase": "investigate", "report_path": path, "root_cause": "It is a constant."})["ok"])
        self.assertEqual(j.shown()["status"], "done")

    def test_a_new_request_needs_a_new_report(self) -> None:
        w, j, card, path = self.looking()
        self.assertTrue(w.work(card, metadata={"phase": "investigate", "report_path": path, "root_cause": "It is a constant."})["ok"])
        self.assertIsNotNone(investigation(ledger.read(j.id)))
        seed_mode(j.id, "investigate", "t_second")
        self.assertIsNone(investigation(ledger.read(j.id)))


if __name__ == "__main__":
    unittest.main()
