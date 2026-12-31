"""R31: once a newer plan was asked for, the older one is not built, whatever happens to the newer plan's Card.

Written by the reviewer: do not edit. On the version before the plan was a record, seven of these ten cases built the older plan.
"""

from __future__ import annotations

import subprocess
import unittest
from typing import Any
from unittest import mock

from factonio.config.config import contract_version_path
from tests import _promise_world
from tests._promise_world import REVIEWERS, Work, World, world
from tests.test_limit_choice import LimitCase
from tests.test_plan_record import GOAL, OTHER, WAYS, PlanCase, tamper


class TestAskedForAgain(PlanCase):
    def test_the_older_plan_is_not_built(self) -> None:
        for waits in (False, True):
            for how in ("untouched", *WAYS):
                with self.subTest(waits=waits, how=how):
                    w, j = self.planned(waits=waits)
                    if waits:
                        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
                    again = w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")
                    self.assertTrue(again.get("ok"), again)
                    self.assertEqual(j.roles(), ["define", "define"])
                    if how != "untouched":
                        tamper(j.last("define").id, how)
                    w.tick()
                    refused = j.spawn_build(unit="value")
                    self.assertFalse(refused.get("ok"), refused)
                    self.assertRegex(str(refused["error"]), r"(?i)plan|define", "it says what is missing")
                    self.assertNotIn("build", j.roles())

    def test_what_was_built_from_the_older_plan_is_not_reviewed_until_the_newer_one_governs(self) -> None:
        """Neither while it is being written, nor while it waits for the owner. Then the reviewers get the newer plan."""
        w, j = self.planned(waits=True)
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build()["ok"])
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
        for state in ("being written", "waiting for the owner"):
            with self.subTest(state=state):
                if state != "being written":
                    self.assertTrue(j.define(9, goal=OTHER)["ok"])
                    w.tick()
                refused = j.verify(unit="value")
                self.assertFalse(refused.get("ok"), refused)
                self.assertRegex(str(refused["error"]), r"(?i)newest requested plan")
                self.assertEqual(j.reviewers(), [])
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        asked = j.verify(unit="value")
        self.assertTrue(asked.get("ok"), asked)
        for role in REVIEWERS:
            self.assertIn(OTHER, j.reads(role), role)
            self.assertNotIn(GOAL, j.reads(role), role)

    def test_a_plan_on_hold_governs_nothing(self) -> None:
        w, j = self.planned(waits=True)
        self.assertTrue(w.offers(j.id, "plan")["hold"].press().taken)
        w.tick()
        self.assertEqual(self.events(j, "plan.adopted"), [])
        self.assertFalse(j.spawn_build(unit="value").get("ok"))

    def test_the_worker_of_the_older_plan_hears_that_it_is_not_needed(self) -> None:
        w, j = self.planned()
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
        outdated = j.last("define").id
        w.claim(outdated)
        self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to ten.", mode="feature", title="Set value")["ok"])
        said = w.work(outdated, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})
        self.assertFalse(said.get("ok"), said)
        self.assertRegex(str(said["error"]), r"(?i)newer (plan|request)")
        self.assertNotRegex(str(said["error"]), r"(?i)try (the handoff )?again", "it can never succeed")
        self.assertEqual(len(self.events(j, "plan.submitted")), 1)


class TestTheReplacedPlanDoesNotComeBack(PlanCase):
    """The drafts of the older plan are still in the folder. A worker that writes nothing would hand them off as the newer plan."""

    def untouched(self, w: World, j: Work) -> dict[str, Any]:
        card = j.last("define").id
        w.claim(card)
        return w.work(card, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})

    def refused_until_it_changes(self, w: World, j: Work, *, waits: bool) -> None:
        said = self.untouched(w, j)
        self.assertFalse(said.get("ok"), said)
        self.assertRegex(str(said["error"]), r"(?i)same plan")
        self.assertEqual(len(self.events(j, "plan.submitted")), 1)
        w.tick()
        self.assertEqual(w.offers(j.id, "plan"), {}, "the owner is not shown the plan that was replaced")
        self.assertFalse(j.spawn_build(unit="value").get("ok"))
        j.edit_plan(GOAL, OTHER)
        self.assertTrue(j.hand_off(j.last("define").id)["ok"])
        w.tick()
        if waits:
            self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertIn(OTHER, j.reads("build"))

    def test_after_the_owner_sent_it_back(self) -> None:
        w, j = self.planned(waits=True)
        self.assertTrue(w.offers(j.id, "plan")["send back"].press("Make it nine.").taken)
        w.tick()
        self.refused_until_it_changes(w, j, waits=True)

    def test_after_something_else_was_asked_for(self) -> None:
        for waits in (False, True):
            with self.subTest(waits=waits):
                w, j = self.planned(waits=waits)
                self.assertTrue(w.tool("factonio_start", repo=w.name, request="Set VALUE to nine.", mode="feature", title="Set value")["ok"])
                self.refused_until_it_changes(w, j, waits=waits)


class TestTheReplacedPlanDoesNotComeBackFromTheLimit(LimitCase):
    def test_after_the_owner_changed_the_request_or_asked_for_another_approach(self) -> None:
        for choice in ("change the request", "another approach"):
            with self.subTest(choice=choice):
                w, j = self.at_limit("feature")
                self.assertEqual(self.pressed(w, w.offers(j.id, "limit")[choice], "Make it nine.")[0], 201)
                w.tick()
                card = j.last("define").id
                w.claim(card)
                said = w.work(card, metadata={"phase": "define", "has_ui": False, "holdout_count": 1})
                self.assertFalse(said.get("ok"), said)
                self.assertRegex(str(said["error"]), r"(?i)same plan")
                self.assertFalse(j.spawn_build(unit="value").get("ok"))
                j.edit_plan("## Task DAG", "Set it in one place only.\n\n## Task DAG")
                self.assertTrue(j.hand_off(card)["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])


class TestAPlanThatCannotBeRecorded(PlanCase):
    def test_a_unit_list_that_cannot_be_read_is_refused_with_what_to_write(self) -> None:
        """It was accepted before, and Desktop said "Plan not confirmed". Now the worker can correct it while it still runs."""
        w: World = self.enterContext(world())
        j = w.start(mode="feature")
        with mock.patch.object(_promise_world, "PLAN", _promise_world.PLAN.replace(" (depends on: none)", "")):
            refused = j.define()
        self.assertFalse(refused.get("ok"), refused)
        self.assertRegex(str(refused["error"]), r"one numbered line per Unit.*\(depends on: none\)")
        self.assertEqual(self.events(j, "plan.submitted"), [])
        j.edit_plan("Set VALUE\n", "Set VALUE (depends on: none)\n")
        self.assertTrue(j.hand_off(j.last("define").id)["ok"])
        self.built_as_planned(j)


    def test_a_kept_document_that_was_altered_is_unreadable_and_not_another_plan(self) -> None:
        for waits in (False, True):
            for name in ("spec.md", "acceptance.md"):
                with self.subTest(waits=waits, name=name):
                    w, j = self.planned(waits=waits)
                    if waits:
                        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
                    [plan] = self.events(j, "plan.submitted")
                    kept = contract_version_path(j.id, plan.data["documents"][name])
                    text, mode = kept.read_text(encoding="utf-8"), kept.stat().st_mode
                    self.assertIn(GOAL, text)
                    kept.chmod(0o600)
                    kept.write_text(text.replace(GOAL, OTHER), encoding="utf-8")
                    w.tick()
                    refused = j.spawn_build(unit="value")
                    self.assertFalse(refused.get("ok"), refused)
                    self.assertRegex(str(refused["error"]), r"could not be read")
                    self.assertNotIn("build", j.roles())
                    self.assertEqual(len(self.events(j, "plan.submitted")), 1)
                    kept.write_text(text, encoding="utf-8")
                    kept.chmod(mode)
                    self.built_as_planned(j)


class TestTheSettingChangesAfterwards(PlanCase):
    def setting(self, w: World, value: str) -> None:
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", value)["exit"], 0)
        w.tick()

    def test_a_finished_plan_waits_once_plans_are_to_wait_and_the_owner_is_asked(self) -> None:
        w, j = self.planned()
        self.setting(w, "ask")
        self.assertFalse(j.spawn_build(unit="value").get("ok"), "approvals given before do not count")
        self.assertIn((j.id, "plan"), w.waiting())
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        self.built_as_planned(j)

    def test_a_waiting_plan_goes_on_once_plans_are_not_to_wait(self) -> None:
        w, j = self.planned(waits=True)
        self.assertEqual(w.waiting(), [(j.id, "plan")])
        self.setting(w, "auto")
        self.assertEqual(w.waiting(), [], "there is nothing to answer any more")
        self.built_as_planned(j)
        [governs] = self.events(j, "plan.adopted")
        self.assertEqual(governs.actor, "system", "the owner let plans go; nobody approved this one")

    def test_changes_the_owner_asked_for_are_made_whatever_the_setting_says_later(self) -> None:
        """The setting says whether plans wait for an approval. The plan that was sent back is gone in any case."""
        for later in (("auto",), ("auto", "ask")):
            with self.subTest(later=later):
                w, j = self.planned(waits=True)
                self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
                self.assertTrue(w.offers(j.id, "plan")["send back"].press("Make it nine.").taken)
                for value in later:
                    self.setting(w, value)
                self.assertEqual(w.waiting(), [], "it was answered; nothing is asked again")
                self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
                w.tick()
                self.assertEqual([r for r in j.roles() if r != "pause"], ["define", "define"])
                self.assertIn("Make it nine.", j.last("define").body)
                self.assertFalse(j.spawn_build(unit="value").get("ok"))
                self.assertTrue(j.define(9, goal=OTHER)["ok"])
                w.tick()
                if later[-1] == "ask":
                    self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertIn(OTHER, j.reads("build"))

    def test_what_is_built_is_still_reviewed_once_plans_are_to_wait(self) -> None:
        """The setting says it: work already created keeps running. A quick change never had a plan at all."""
        for mode in ("quick", "feature"):
            with self.subTest(mode=mode):
                w: World = self.enterContext(world())
                j = w.start(mode=mode)
                unit = {}
                if mode == "feature":
                    unit = {"unit": "value"}
                    self.assertTrue(j.define()["ok"])
                    self.assertTrue(j.spawn_build(**unit)["ok"])
                self.assertTrue(j.build()["ok"])
                self.setting(w, "ask")
                asked = j.verify(**unit)
                self.assertTrue(asked.get("ok"), asked)
                self.assertEqual(sorted(j.reviewers()), sorted(REVIEWERS))


class TestAChangeNobodyStartedHere(PlanCase):
    def test_a_review_without_a_plan_says_to_start_the_work_first(self) -> None:
        """Somebody opened a pull request without Factonio. There is nothing to review it against, and no approval is missing."""
        w: World = self.enterContext(world(hosted=True))
        w.start(title="Something else")
        assert w.forge is not None
        origin = str(w.forge.origin)
        subprocess.run(["git", "--git-dir", origin, "branch", "by-hand", "main"], check=True)
        head = w.forge.commit("by-hand", "app.py", "VALUE = 2\n")
        subprocess.run(["git", "fetch", "-q", origin, "by-hand:refs/remotes/origin/by-hand"], cwd=w.repo, check=True)
        made = subprocess.run(["gh", "pr", "create", "--repo", "acme/app", "--head", "by-hand", "--base", "main", "--title", "By hand",
                               "--body", "It is two."], cwd=w.repo, capture_output=True, text=True, check=True)
        asked = w.tool("factonio_spawn_verify", repo=w.name, change_id=int(made.stdout.strip().rsplit("/", 1)[1]),
                       workstream="acme-app-by-hand", expected_head_sha=head)
        self.assertFalse(asked.get("ok"), asked)
        self.assertRegex(str(asked["error"]), r"(?i)start")
        self.assertNotIn("approval", str(asked["error"]))


if __name__ == "__main__":
    unittest.main()
