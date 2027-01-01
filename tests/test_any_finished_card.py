"""What is done to a finished Card changes no decision. Written by the reviewer: do not edit.

The promise of the whole step (`R7`, `R28`, `R32`, `R35`, `R36` of `docs/PROMISES.md`). One Workstream goes all the way, from its plan to its
landing. After every step each Card that is finished by then is edited, reassigned, archived or deleted in Hermes. Everything that is decided,
asked and refused on the way has to be the same as when nobody touches a Card. Archiving the last Card that is left is the one exception:
that puts the whole Workstream away.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from typing import Any, Callable

from factonio import ledger
from tests._promise_world import REVIEWERS, Work, World, finding, world
from tests.test_build_record import change_the_report
from tests.test_plan_record import WAYS, tamper

EVERY_WAY = (*WAYS, "report")


def disturb(card_id: str, how: str) -> None:
    if how == "report":
        change_the_report(card_id, phase="other", verdict="pass", outcome="plan_incomplete", why="Nothing.", recommendation="Nothing.",
                          findings=[], design_dir="/nowhere", has_ui=False, head_sha="0" * 40, report_path="/nowhere.md", root_cause="Nothing.")
    else:
        tamper(card_id, how)


Step = tuple[str, str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]]
ONE_RUN = re.compile(r"\b[a-z]{1,4}_[0-9a-zA-Z]{6,}\b|\b[0-9a-f]{7,64}\b|/tmp/\S+|\d{4}-\d\d-\d\d[T ]\S+|\b\d{9,}\b|\br[0-9a-z]+_[0-9a-f]+")


def _plain(said: dict[str, Any]) -> str:
    """An answer without what differs from run to run."""
    if said.get("ok", said.get("merged")):
        return "yes"
    return "no: " + re.sub(r"\b[a-z]{1,3}_[0-9a-f]{6,}\b|\b[0-9a-f]{7,64}\b|/\S+", "…", str(said.get("error")))[:160]


class Journey:
    """Every step of one Workstream: what was answered, what the page says, what waits for the owner, what was recorded and what the
    workers that are still to come are told."""

    def __init__(self, w: World, how: str | None, mode: str) -> None:
        self.w, self.how, self.touched, self.steps = w, how, set[str](), list[Step]()
        self.j: Work = w.start(mode=mode)

    def step(self, name: str, said: dict[str, Any] | None = None) -> None:
        self.w.tick()
        for card in self.j.cards() if self.how else ():
            left = [c for c in self.j.cards() if c.status != "archived" and c.assignee == card.assignee]
            if card.status == "done" and card.id not in self.touched and not (self.how == "archived" and len(left) == 1):
                self.touched.add(card.id)
                disturb(card.id, str(self.how))
        self.w.tick()
        recorded = tuple(f"{e.type} {e.data.get('kind') or e.data.get('verdict') or e.data.get('outcome') or ''}".strip()
                         for e in ledger.read(self.j.id))
        told = tuple(ONE_RUN.sub("…", f"{c.status} {c.title}\n{c.body}") for c in self.j.cards() if c.status not in ("done", "archived"))
        self.steps.append((name, _plain(said or {"ok": True}), str(self.j.shown()["status"]), tuple(sorted(a for _, a in self.w.waiting())),
                           recorded, told))

    def press(self, name: str, about: str, which: str, note: str = "") -> None:
        offers = self.w.offers(self.j.id, about)
        taken = which in offers and offers[which].press(note).taken
        self.step(name, {"ok": taken, "error": f"{which} is not offered, only {sorted(offers)}"})


def designed(t: Journey) -> None:
    planned(t, has_ui=True)


def planned(t: Journey, has_ui: bool = False) -> None:
    j = t.j
    t.step("the plan is written", j.define(has_ui=has_ui))
    t.press("the plan is approved", "plan", "approve")
    if has_ui:
        j.design()
        t.step("the design is made")
        t.press("the design is approved", "design", "approve")
    t.step("a Build starts", j.spawn_build(unit="value"))
    t.step("it is built", j.build(3, opens_pr=True))
    finish(t)


def quick(t: Journey) -> None:
    t.step("it is built", t.j.build(3, opens_pr=True))
    finish(t)


def finish(t: Journey) -> None:
    j = t.j
    j.review(code="reject")
    t.step("the review rejects it", j.agent("land"))
    t.step("it is repaired", j.repair(4))
    j.review(code="reject", issue="VALUE has a new problem")
    t.step("the repair is rejected")
    t.step("the limit holds", j.repair(5))
    t.step("the assessor reports", j.assess())
    t.press("the owner allows one more Build", "limit", "one more Build", "Compute it.")
    given = re.search(r"^- Mandatory findings:(.*)$", j.ready("build").body, re.MULTILINE)
    fixes = [{"finding_ids": [i], "scope": "app.py", "proof": "python3 -c 'import app; assert app.VALUE == 2'"}
             for i in re.findall(r"\b[a-z]_[0-9a-f]+#\d+", given[1] if given else "")]
    t.step("it is built again", j.build(2, **({"corrections": fixes} if fixes else {})))
    t.step("nothing unreviewed lands", j.agent("land"))
    j.review()
    t.step("the review passes it")
    t.step("it lands", j.agent("land"))
    t.step("nothing more is started", j.spawn_build(**({"unit": "value"} if j.unit else {})))


def many_repairs(t: Journey) -> None:
    """Rejected until the limit, each time with another finding. Then the owner takes another approach."""
    j = t.j
    t.step("the plan is written", j.define(units=("value", "other")))
    t.press("the plan is approved", "plan", "approve")
    t.step("a Build starts", j.spawn_build(unit="value"))
    t.step("it is built", j.build(3, opens_pr=True))
    for n in (0, 1):
        j.review(code="reject", behavior="reject" if n else "pass", issue=f"VALUE has problem {n}", unit="value")
        t.step(f"rejection {n}")
        t.step(f"repair {n}", j.repair(4 + n))
    t.step("the assessor reports", j.assess())
    t.press("the owner wants another approach", "limit", "another approach", "Try something else.")
    t.step("the other Unit", j.spawn_build("Other", "Set OTHER.", unit="other"))


def stacked(t: Journey) -> None:
    """The second Unit is built on the first. The first lands, the second is moved onto main, reviewed there and lands."""
    j, w = t.j, t.w
    t.step("the plan is written", j.define(units=("value", "other")))
    t.press("the plan is approved", "plan", "approve")
    t.step("a Build starts", j.spawn_build(unit="value"))
    t.step("it is built", j.build(2, opens_pr=True))
    j.review(unit="value")
    t.step("the review passes it")
    first = j.change, j.head, j.branch
    t.step("the second starts", j.spawn_build("Other", "Set OTHER.", unit="other", base_branch=j.branch, stack_parent_pr=j.change))
    j.change = None
    t.step("it is built too", j.build(2, opens_pr=True, files={"other.py": "OTHER = 1\n"}, onto=first[2]))
    t.step("its review starts", j.verify(unit="other"))
    for role in REVIEWERS:
        t.step(role, j.report(role))
    second = j.change, j.head, j.branch
    t.step("it may not land first", j.agent("land"))
    j.change, j.head, j.branch = first
    t.step("the first lands", j.agent("land"))
    moved = w.tool("factonio_restack_change", repo=w.name, change_id=second[0], parent_change_id=first[0], workstream=j.id)
    t.step("the second is moved", moved)
    j.change, j.head, j.branch = second[0], moved["new_head_sha"], second[2]
    t.step("its review was for another base", j.agent("land", allow_patch_continuity=True))
    j.review(unit="other")
    t.step("it lands", j.agent("land"))


def advised(t: Journey) -> None:
    """A required specialist rejects it. It is repaired, and everything passes."""
    j, w = t.j, t.w
    assert w.owner_types("specialists", "set", w.name, "sdk", "--name", "SDK", "--role", "required", "--brief", "Look at the SDK.",
                         "--inherit-model", "--confirm")["exit"] == 0
    t.step("the plan is written", j.define())
    t.press("the plan is approved", "plan", "approve")
    t.step("a Build starts", j.spawn_build(unit="value"))
    t.step("it is built", j.build(3, opens_pr=True))
    for verdict in ("reject", "pass"):
        t.step("a review starts", j.verify(unit="value"))
        for role in REVIEWERS:
            assert j.report(role)["ok"]
        report = {"phase": "verify-specialist", "verdict": verdict, "reviewer_id": "sdk", "head_sha": j.head, "reason": "Looked at every call.",
                  "findings": [] if verdict == "pass" else ["The SDK call is wrong."]}
        t.step("the specialist reports", w.work(j.last("specialist:sdk").id, metadata=report))
        t.step("it may not land" if verdict == "reject" else "it lands", j.agent("land"))
        if verdict == "reject":
            t.step("it is repaired", j.repair(2))


def paused(t: Journey) -> None:
    """Paused after its Build and again after its rejection."""
    j, w = t.j, t.w
    t.step("the plan is written", j.define())
    t.press("the plan is approved", "plan", "approve")
    t.step("a Build starts", j.spawn_build(unit="value"))
    t.step("it is built", j.build(3, opens_pr=True))
    assert w.owner("pause", j.id)["paused"]
    t.step("it is paused")
    t.step("it goes on with a review", {"ok": w.owner_types("resume", j.id)["exit"] == 0})
    for role in REVIEWERS:
        found = [{**finding(role, "VALUE is wrong"), "rule": "value", "kind": "code"}]
        t.step(role, j.report(role, "reject", found))
    assert w.owner("pause", j.id)["paused"]
    t.step("it is paused again")
    t.step("it goes on", {"ok": w.owner_types("resume", j.id)["exit"] == 0})
    t.step("it is repaired", j.repair(2))
    j.review(unit="value")
    t.step("it lands", j.agent("land"))


class TestAnyFinishedCard(unittest.TestCase):
    maxDiff = 6000

    def goes(self, how: str | None, mode: str, journey: Callable[[Journey], None]) -> list[Step]:
        with world(hosted=True, max_retries="1", publish_policy="auto", merge_policy="auto") as w:
            if mode == "feature":
                self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
            t = Journey(w, how, mode)
            try:
                journey(t)
            except AssertionError as exc:
                t.steps.append(("it stops", _plain({"error": exc}), "", (), (), ()))
            return t.steps

    def same(self, mode: str, journey: Callable[[Journey], None], *, succeeds: str = "it lands") -> None:
        untouched = self.goes(None, mode, journey)
        self.assertIn((succeeds, "yes"), [step[:2] for step in untouched], untouched)
        for how in EVERY_WAY:
            with self.subTest(how=how):
                for expected, got in zip(untouched, self.goes(how, mode, journey), strict=False):
                    self.assertEqual(got, expected)

    def test_planned_work(self) -> None:
        self.same("feature", planned)

    def test_planned_work_with_a_screen(self) -> None:
        self.same("feature", designed)

    def test_work_that_is_rejected_until_the_limit(self) -> None:
        self.same("feature", many_repairs, succeeds="the owner wants another approach")

    def test_a_stack(self) -> None:
        self.same("feature", stacked)

    def test_work_with_a_specialist(self) -> None:
        self.same("feature", advised)

    def test_work_that_is_paused(self) -> None:
        self.same("feature", paused)

    def test_quick_work(self) -> None:
        self.same("quick", quick)

    def test_a_workstream_stays_where_it_was_until_it_is_put_away(self) -> None:
        for how in ("edited", "reassigned", "deleted", "report"):
            with self.subTest(how=how), world(hosted=True, publish_policy="auto") as w:
                j = w.start(mode="quick")
                self.assertTrue(j.build(opens_pr=True)["ok"])
                before = j.shown()["status"]
                disturb(j.last("build").id, how)
                w.tick()
                self.assertEqual(j.shown()["status"], before)
                self.assertIn(j.id, str(w.api("GET", "/v2/workstreams")[1]))
                self.assertIn(j.id, str(w.owner("status")))

    def test_one_that_is_put_away_stays_away(self) -> None:
        with world() as w:
            j, k = w.start(mode="quick"), w.start(mode="quick", title="Other")
            self.assertTrue(j.build()["ok"])
            for card in j.cards():
                disturb(card.id, "archived")
            w.tick()
            for shown in (w.api("GET", "/v2/workstreams")[1], w.api("GET", "/cards")[1], w.owner("status")):
                self.assertNotIn(j.id, str(shown))
                self.assertIn(k.id, str(shown))

    def test_a_damaged_result_stops_its_own_workstream_only(self) -> None:
        """A result that cannot be read is never guessed, and every page may say so. The other Workstreams go on and their questions are asked."""
        from factonio.orchestrator.handoffs import check_questions

        for kind in ("design", "assessment", "report"):
            with self.subTest(kind=kind):
                w = self.enterContext(world(max_retries="2"))
                k = w.start(mode="quick", title="Elsewhere")
                self.assertTrue(k.build(files={"k.py": "K = 1\n"})["ok"])
                j = w.start(mode="quick", title="Here")
                self.assertTrue(j.build(2)["ok"])
                ledger.append(k.id, lambda _, kind=kind: [ledger.New("observation.recorded", "worker", {"kind": kind, "card_id": "t_gone"})])
                j.review(code="reject")
                w.tick()
                asked = ledger.histories("decision.asked", unanswered_by="decision.made")
                self.assertEqual([(s, e.data["kind"]) for s, events in asked.items() for e in events if e.type == "decision.asked"],
                                 [(j.id, "review_rejected")])
                check_questions()  # what looks every minute for a question that was never asked goes through all Workstreams

    def test_a_finished_investigation_stays_finished(self) -> None:
        for how in ("edited", "reassigned", "deleted", "report"):
            with self.subTest(how=how), world() as w:
                j = w.start(mode="investigate", title="Look")
                [card] = j.cards()
                named = re.search(r"`(/[^`]+\.md)`", card.body)
                assert named, card.body
                Path(named[1]).parent.mkdir(parents=True, exist_ok=True)
                Path(named[1]).write_text("# It is a constant\n", encoding="utf-8")
                said = w.work(card.id, metadata={"phase": "investigate", "report_path": named[1], "root_cause": "It is a constant."})
                self.assertTrue(said["ok"], said)
                self.assertEqual(j.shown()["status"], "done")
                disturb(card.id, how)
                w.tick()
                self.assertEqual(j.shown()["status"], "done")


if __name__ == "__main__":
    unittest.main()
