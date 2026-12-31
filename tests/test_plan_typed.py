"""Define writes one `definition.json`, and everything else about the plan is made from it. Written by the reviewer: do not edit.

`R1`, `R14`, `R30`, `R32` and `R39` of `docs/PROMISES.md`. The worker declares each promise, who owns it and what depends on what.
Factonio checks that when the worker hands off, records those facts and writes both documents itself. No heading, list or wording
of a document decides anything, and nothing reads a document back.
"""

from __future__ import annotations

import json
import re
import unittest
from typing import Any, Callable

from tests._promise_world import CHECKS_PASS, Work, World, plan, world
from tests.test_plan_record import GOAL, OTHER, PlanCase

HANDOFF = {"phase": "define", "has_ui": False, "holdout_count": 1}


class TypedCase(PlanCase):
    def started(self, mode: str = "feature") -> tuple[World, Work]:
        w: World = self.enterContext(world())
        return w, w.start(mode=mode)

    def hands_off(self, w: World, j: Work, written: Any, *, scenario: str = "Given the old value. Then it is 2.\n",
                  report: dict[str, Any] | None = None) -> dict[str, Any]:
        """The Define worker writes the plan and one hidden scenario for each Unit, and nothing else."""
        card, folder = j.last("define").id, j.folder()
        w.claim(card)
        (folder / "definition.json").write_text(written if isinstance(written, str) else json.dumps(written), encoding="utf-8")
        units = [u["id"] for u in written["units"]] if isinstance(written, dict) and isinstance(written.get("units"), list) else ["value"]
        for unit in units:
            file = folder / "holdout" / (f"{unit}.md" if len(units) == 1 else f"{unit}/first.md")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(scenario, encoding="utf-8")
        return w.work(card, metadata=report or {**HANDOFF, "holdout_count": len(units)})


class TestWhatIsRecorded(TypedCase):
    def test_the_facts_come_from_the_definition_and_not_from_the_report_or_a_document(self) -> None:
        w, j = self.started()
        written = plan(units=("value", "other"))
        written["units"][1]["depends_on"] = ["value"]
        report = {**HANDOFF, "holdout_count": 9, "planned_units": 7, "has_ui": True, "units": [{"slug": "made-up", "title": "No", "depends_on": []}]}
        said = self.hands_off(w, j, written, report=report)
        self.assertTrue(said.get("ok"), said)
        [event] = self.events(j, "plan.submitted")
        self.assertEqual([(u["id"], u["title"], list(u["depends_on"])) for u in event.data["units"]],
                         [("value", "Set VALUE", []), ("other", "Set OTHER", ["value"])])
        self.assertEqual([(c["id"], c["kind"], c["outcome"]) for c in event.data["criteria"]],
                         [("value-set", "local", GOAL), ("other-set", "local", "other.OTHER is 2."), ("checks-pass", "forge_checks", CHECKS_PASS)])
        self.assertIs(event.data["has_ui"], False)
        self.assertFalse(j.spawn_build(unit="made-up").get("ok"))
        self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_factonio_writes_both_documents_and_what_was_there_before_does_not_matter(self) -> None:
        w, j = self.started()
        folder = j.folder()
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("spec.md", "acceptance.md"):
            (folder / name).write_text(f"# By hand\n\n{OTHER}\n", encoding="utf-8")
        self.assertTrue(self.hands_off(w, j, plan())["ok"])
        for name in ("spec.md", "acceptance.md"):
            text = (folder / name).read_text(encoding="utf-8")
            self.assertIn(GOAL, text, name)
            self.assertNotIn("By hand", text, name)
        self.built_as_planned(j)

    def test_a_plan_with_a_screen_needs_a_design_because_the_definition_says_so(self) -> None:
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, {**plan(), "has_ui": True})["ok"])
        refused = j.spawn_build(unit="value")
        self.assertFalse(refused.get("ok"), refused)
        self.assertIn("Design", str(refused["error"]))

    def test_only_what_people_are_promised_makes_an_amendment_ask_the_owner(self) -> None:
        """Another approach or another command is no other promise. The outcome, a use case, the scope or a non-goal is."""
        from tests.test_limit_choice import LimitCase

        class Limit(LimitCase):
            def runTest(self) -> None: ...

        def case(d: dict[str, Any]) -> None:
            d["criteria"][0]["cases"][0]["expected"] = "It is 3."

        same: dict[str, Callable[[dict[str, Any]], None]] = {
            "approach": lambda d: d.update(approach="Compute the value instead."),
            "command": lambda d: d["criteria"][0].update(checks=['python3 -c "import app; print(app.VALUE)"'])}
        other: dict[str, Callable[[dict[str, Any]], None]] = {
            "outcome": lambda d: d["criteria"][0].update(outcome=OTHER), "use case": case,
            "scope": lambda d: d["criteria"][0].update(scope={"workstream": True}),
            "non-goal": lambda d: d.update(non_goals=["Another constant may change."])}
        for name, change in {**same, **other}.items():
            with self.subTest(changed=name):
                limit = Limit()
                self.addCleanup(limit.doCleanups)
                w, j = limit.at_limit("feature")
                self.assertEqual(limit.pressed(w, w.offers(j.id, "limit")["another approach"], "Compute it.")[0], 201)
                w.tick()
                amended = json.loads((j.folder() / "definition.json").read_text(encoding="utf-8"))
                change(amended)
                said = self.hands_off(w, j, amended)
                self.assertEqual(bool(said.get("ok")), name in same, said)


class TestWhichUnitIsMeant(TypedCase):
    def test_a_plan_of_one_unit_need_not_name_it_and_is_done_when_it_landed(self) -> None:
        for named in ({"unit": "value"}, {}):
            with self.subTest(named=named):
                w: World = self.enterContext(world(hosted=True, publish_policy="auto"))
                j = w.start(mode="feature")
                self.assertTrue(j.define()["ok"])
                j.unit = named.get("unit")
                self.assertTrue(j.spawn_build(**named)["ok"])
                self.assertTrue(j.build(3, opens_pr=True)["ok"])
                j.review(code="reject", **named)
                self.assertTrue(j.repair(2)["ok"], "its repair finds the review")
                j.review(**named)
                self.assertTrue(j.land()["merged"])
                w.tick()
                self.assertEqual(j.shown()["status"], "done")

    def test_a_plan_of_several_units_has_to_be_told_which_one(self) -> None:
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, plan(units=("value", "other")))["ok"])
        j.unit = None
        said = j.spawn_build()
        self.assertFalse(said.get("ok"), said)
        self.assertRegex(said["error"], r"Name the Unit to build\. The plan has value, other\.")
        self.assertNotIn("build", j.roles())

    def test_work_outside_the_plan_never_finishes_it(self) -> None:
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, plan(units=("value", "other")))["ok"])
        self.assertFalse(j.spawn_build(unit="extra").get("ok"))
        self.assertNotIn("build", j.roles())


class TestWhatEachWorkerIsGiven(TypedCase):
    def test_a_units_behavior_check_hears_nothing_about_the_other_units(self) -> None:
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, plan(units=("value", "other")))["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        self.assertTrue(j.verify(unit="value")["ok"])
        behavior = j.reads("verify:behavior")
        for told in (GOAL, CHECKS_PASS, "No other constant changes."):
            self.assertIn(told, behavior)
        for private in ("other.OTHER", "other-set", "Edit the constant.", "depends on", "Task DAG"):
            self.assertNotIn(private, behavior)
        for role in ("build", "verify:code"):
            self.assertIn("Edit the constant.", j.reads(role), role)

    def test_the_card_says_what_to_write_and_how_to_check_it(self) -> None:
        w, j = self.started()
        body = j.last("define").body
        self.assertIn(str(j.folder() / "definition.json"), body)
        self.assertRegex(body, r"define_outcomes\.py\S* (validate|check|render)")
        self.assertNotRegex(body, r"(?i)(write|edit) [^.\n]*`[^`\n]*(spec|acceptance)\.md`", "Factonio writes those")


class TestWhatIsRefused(TypedCase):
    def test_a_plan_that_is_not_whole_says_where_and_never_repeats_what_was_written(self) -> None:
        marker = "Zanzibar"

        def broken(change: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
            written = plan(units=("value", "other"))
            written["approach"] = f"{marker}."
            change(written)
            return written

        cases: dict[str, tuple[Any, str]] = {
            "not json": (f"{{{marker}", r"definition"),
            "no scope": (broken(lambda d: d["criteria"][0].pop("scope")), r"criteria\[0\]"),
            "unknown unit": (broken(lambda d: d["units"][0].update(depends_on=["nowhere"])), r"units\[0\]"),
            "a cycle": (broken(lambda d: [u.update(depends_on=[o["id"]]) for u, o in zip(d["units"], reversed(d["units"]), strict=False)]), r"cycle"),
            "a unit without a promise": (broken(lambda d: d["criteria"].pop(1)), r"units\[1\]"),
            "a field nobody knows": (broken(lambda d: d.update(notes=marker)), r"definition"),
            "a hidden scenario": (broken(lambda d: d.update(approach=f"{marker}: see holdout/value.md.")), r"private"),
        }
        for name, (written, where) in cases.items():
            with self.subTest(name=name):
                w, j = self.started()
                said = self.hands_off(w, j, written)
                self.assertFalse(said.get("ok"), said)
                self.assertRegex(str(said["error"]), where)
                self.assertNotIn(marker, str(said["error"]))
                self.assertEqual(self.events(j, "plan.submitted"), [])
                self.assertFalse(j.spawn_build(unit="value").get("ok"))
                self.assertTrue(self.hands_off(w, j, plan())["ok"], "it can be corrected while the worker still runs")

    def test_without_a_definition_there_is_no_plan_however_good_the_documents_look(self) -> None:
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, plan())["ok"])
        good = {name: (j.folder() / name).read_text(encoding="utf-8") for name in ("spec.md", "acceptance.md")}
        w, j = self.started()
        card = j.last("define").id
        w.claim(card)
        folder = j.folder()
        (folder / "holdout").mkdir(parents=True, exist_ok=True)
        (folder / "holdout" / "value.md").write_text("Given the old value. Then it is 2.\n", encoding="utf-8")
        for name, text in good.items():
            (folder / name).write_text(text, encoding="utf-8")
        said = w.work(card, metadata=HANDOFF)
        self.assertFalse(said.get("ok"), said)
        self.assertIn("definition.json", str(said["error"]))
        self.assertEqual(self.events(j, "plan.submitted"), [])

    def test_a_promise_keeps_its_name_from_plan_to_plan(self) -> None:
        """Reviews and findings name a promise by its ID. The same promise under another name, or an old name for another, misleads."""
        w, j = self.started()
        self.assertTrue(self.hands_off(w, j, plan(units=("value", "other")))["ok"])
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Only VALUE.", mode="feature", title="Set value")["ok"])
        self.assertEqual(j.roles(), ["define", "define"])
        renamed = plan()
        renamed["criteria"][0]["id"] = "renamed"
        said = self.hands_off(w, j, renamed)
        self.assertFalse(said.get("ok"), said)
        self.assertRegex(str(said["error"]), r"criteria\[0\]")
        self.assertTrue(self.hands_off(w, j, plan())["ok"])
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="VALUE and a name.", mode="feature", title="Set value")["ok"])
        reused = plan(units=("value", "name"))
        reused["criteria"][1]["id"] = "other-set"
        said = self.hands_off(w, j, reused)
        self.assertFalse(said.get("ok"), said)
        self.assertRegex(str(said["error"]), r"criteria\[1\]")


class TestNoPathReadsADocument(unittest.TestCase):
    def test_the_markdown_readers_are_gone(self) -> None:
        from tests._env import PLUGIN_ROOT

        source = {p: p.read_text(encoding="utf-8") for root in ("src/factonio", "dashboard", "tools") for p in (PLUGIN_ROOT / root).rglob("*.py")}
        for name in ("generate_contract", "contract_failures", "plan_units", "parse_task_dag", "CONTRACT_STAMP", "spec_failures",
                     "use_case_failures", "has_use_cases"):
            self.assertEqual([str(p.relative_to(PLUGIN_ROOT)) for p, text in source.items() if re.search(rf"\b{name}\b", text)], [], name)


if __name__ == "__main__":
    unittest.main()
