"""A disposable driver consumes real Design cues. Revision dispatch belongs to the action, not the driver."""

from unittest import mock

from factonio import ledger
from factonio.ledger.questions import questions
from tests.test_design_decision_continuation import _Fixture

FEEDBACK = "Make the dark-mode toggle larger and keep the system default"
PLAN = (("prefs-api", False, ()), ("prefs-ui", True, ()), ("theme-ui", True, ("prefs-api",)))


class _DriverFixture(_Fixture):
    units = tuple(unit for unit, _, _ in PLAN)
    start_api = True

    def status(self):
        return self.w.tool("factonio_status", workstream=self.j.id)

    def continue_(self, notice=None):
        status = self.status()
        if status["paused"] is not False:
            return []
        cards = status["cards"]
        designs = [c for c in cards if c["phase"] == "design"]
        if len(designs) != 1 or designs[0]["status"] != "done":
            return []
        answers = [q for q in questions(ledger.read(self.j.id)).values() if q.asked.data["kind"] == "design"
                   and q.asked.data["facts"]["card_id"] == designs[0]["id"]]
        if not answers or not (end := answers[-1].end) or end.data.get("option") != "approve_design":
            return []
        if notice is not None and not all(s in notice for s in (end.id, end.cause, self.j.id)):
            return []
        started = {c["unit"] for c in cards if c["phase"] == "build"}
        done = {c["unit"] for c in cards if c["phase"] == "build" and c["status"] == "done"}
        return [self.j.spawn_build(title=unit, body=f"Build Unit {unit}.", unit=unit, parents=[designs[0]["id"]])
                for unit, waits, after in PLAN if waits and unit not in started and set(after) <= done]

    def builds(self):
        out = {}
        for c in self.status()["cards"]:
            if c["phase"] == "build":
                out.setdefault(c["unit"], []).append(c["id"])
        return out

    def approval_starts_only_the_eligible_waiting_unit(self):
        self.assertEqual(self.post(note="Approved in the sidebar")[0], 201)
        [notice] = self.said
        dispatched = self.continue_(notice["content"])
        self.assertEqual([d.get("ok") for d in dispatched], [True], dispatched)
        self.assertEqual({u: len(ids) for u, ids in self.builds().items()}, {"prefs-api": 1, "prefs-ui": 1})
        cards = self.status()["cards"]
        [ui] = [c for c in cards if c["unit"] == "prefs-ui"]
        self.assertEqual((ui["parents"], ui["phase"]), ([self.design], "build"))
        self.assertEqual([c["id"] for c in cards if c["phase"] == "design"], [self.design])
        self.assertIn("Approved in the sidebar", self.w.card(ui["id"]).body)
        [live] = self.rows()
        self.assertEqual((live.data["option"], live.actor), ("approve_design", "owner"))
        self.assertIn(live.id, notice["content"])

    def revision_starts_design_with_the_recorded_feedback(self):
        self.assertEqual(self.post("send back", FEEDBACK)[0], 201)
        self.w.tick()
        revisions = [c for c in self.status()["cards"] if c["phase"] == "design" and c["id"] != self.design]
        self.assertEqual([(c["parents"], c["status"]) for c in revisions], [([self.design], "ready")])
        self.assertIn(FEEDBACK, self.w.card(revisions[0]["id"]).body)
        [notice] = self.said
        self.assertIn(FEEDBACK, notice["content"])
        self.assertEqual(self.continue_(notice["content"]), [])
        self.assertEqual(self.builds(), {"prefs-api": [self.api]})
        self.assertEqual([(r.data["option"], r.actor) for r in self.rows()], [("change_design", "owner")])


class TestDriverContinuation(_DriverFixture):
    def test_approval_wake_starts_only_eligible_waiting_units_and_a_repeat_cue_repeats_nothing(self):
        self.approval_starts_only_the_eligible_waiting_unit()
        before = self.builds()
        self.assertEqual(self.continue_(self.said[0]["content"]), [])
        self.assertEqual(self.continue_(), [])
        self.assertEqual(self.builds(), before)
        self.assertEqual(len(self.rows()), 1)

    def test_revision_wake_starts_the_design_revision_with_the_feedback_and_no_build(self):
        self.revision_starts_design_with_the_recorded_feedback()
        self.assertEqual(self.post("send back", FEEDBACK)[0], 200)
        self.w.tick()
        self.assertEqual((len(self.j.cards("design")), len(self.rows()), len(self.said)), (2, 1, 1))

    def test_manual_continue_uses_the_recorded_sidebar_approval_and_echoes_write_no_row(self):
        with self.w.messages(accepted=False):
            self.assertEqual(self.post()[0], 201)
        self.assertEqual(self.said, [])
        self.assertFalse(self.log("design_approved").get("ok"))
        self.assertEqual([r["ok"] for r in self.continue_()], [True])
        self.assertEqual(set(self.builds()), {"prefs-api", "prefs-ui"})
        self.assertEqual((self.continue_(), len(self.rows())), ([], 1))

    def test_chat_only_approval_logs_one_design_approved_and_the_sidebar_then_replays_without_a_wake(self):
        self.assertFalse(self.log("design_approved").get("ok"))
        self.assertEqual((self.continue_(), self.rows(), self.said), ([], [], []))
        pins = self.offers["approve"].action["pins"]
        result = self.w.owner_types("decide", pins["question"], "--option", pins["option"], "--note", "Looks good")
        self.assertEqual(result["exit"], 0, result)
        self.assertEqual([r["ok"] for r in self.continue_()], [True])
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(([e.id for e in self.rows()], len(self.said)), ([result["decision_id"]], 1))

    def test_pause_dispatches_nothing_until_resumed(self):
        self.assertEqual(self.post()[0], 201)
        self.assertTrue(self.w.owner("pause", self.j.id)["paused"])
        self.assertEqual(self.continue_(self.said[0]["content"]), [])
        self.assertEqual(self.continue_(), [])
        self.assertEqual(self.builds(), {"prefs-api": [self.api]})
        self.assertEqual(self.w.owner_types("resume", self.j.id)["exit"], 0)
        self.assertEqual([r["ok"] for r in self.continue_()], [True])
        self.assertEqual(set(self.builds()), {"prefs-api", "prefs-ui"})

    def test_work_started_before_the_wake_is_consumed_is_not_repeated(self):
        self.assertEqual(self.post()[0], 201)
        started = self.j.spawn_build(unit="prefs-ui", parents=[self.design])
        self.assertTrue(started["ok"], started)
        self.assertEqual(self.continue_(self.said[0]["content"]), [])
        self.assertEqual(self.builds(), {"prefs-api": [self.api], "prefs-ui": [started["task_id"]]})

    def test_a_stale_cue_for_a_superseded_decision_releases_nothing(self):
        self.assertEqual(self.post()[0], 201)
        self.j.design()
        self.assertEqual(self.continue_(self.said[0]["content"]), [])
        self.assertEqual(self.builds(), {"prefs-api": [self.api]})
        self.assertFalse(self.j.spawn_build(unit="prefs-ui").get("ok"))


class TestDriverNegativeControls(_DriverFixture):
    def test_a_blocked_build_dispatch_fails_the_approval_scenario(self):
        with mock.patch.object(self.j, "spawn_build", return_value={"ok": False}), self.assertRaises(AssertionError):
            self.approval_starts_only_the_eligible_waiting_unit()

    def test_an_approval_that_starts_design_fails_the_approval_scenario(self):
        def wrong(**kw):
            return self.w.tool("factonio_spawn_design", repo=self.w.name, workstream=self.j.id, title="Wrong")
        with mock.patch.object(self.j, "spawn_build", wrong), self.assertRaises(AssertionError):
            self.approval_starts_only_the_eligible_waiting_unit()

    def test_a_blocked_design_dispatch_fails_the_revision_scenario(self):
        with mock.patch("factonio.orchestrator.design.spawn_design_locked", return_value={"ok": False}), self.assertRaises(AssertionError):
            self.revision_starts_design_with_the_recorded_feedback()

    def test_a_revision_that_starts_build_fails_the_revision_scenario(self):
        post = self.post

        def wrong(*args):
            response = post()
            self.j.spawn_build(unit="prefs-ui", parents=[self.design])
            return response

        with mock.patch.object(self, "post", wrong), self.assertRaises(AssertionError):
            self.revision_starts_design_with_the_recorded_feedback()
        self.assertEqual(set(self.builds()), {"prefs-api", "prefs-ui"})
