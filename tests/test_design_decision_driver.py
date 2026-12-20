"""The driving session's continuation after the owner's Design decision (#635), at the dispatch boundary.

`_Driver` is a disposable, controlled stand-in for the session that started the Workstream, following orchestrator
§2: on the real continuation notice (the wake) or a manual "continue", it re-reads pause and the Cards already
dispatched (`factonio_status`) and the live Design decision (`hermes factonio trail --json`), then dispatches with
the registered `factonio_spawn_build` / `factonio_spawn_design` tools. The tests observe the resulting Cards,
feedback and Trail; the negative controls prove that a blocked dispatch or one starting the wrong phase fails them.
"""

import json
import re
import unittest
from typing import Any, Callable, Optional

from tests._env import write_spec
from tests.test_design_decision_continuation import DESIGN_NAMES, WS, _Fixture
from tests.test_orchestrator_unit_guards import _call_tool, _run_cli, _tools

REPO = "acme/ui"
FEEDBACK = "Make the dark-mode toggle larger and keep the system default"
# The Workstream's plan: (Unit, waits on the Design, Units whose Build must be done first). `prefs-api` started
# before the Design; `theme-ui` also waits on the unfinished `prefs-api` Build, so only `prefs-ui` is eligible.
PLAN = (("prefs-api", False, ()), ("prefs-ui", True, ()), ("theme-ui", True, ("prefs-api",)))
NOTICE = re.compile(r"Design decision `(d_[0-9a-f]+)` \((\w+)\) on Design Card `(t_[0-9a-f]+)` of Workstream `([^`]+)`")


class _Driver:
    """Orchestrator §2 on a continuation cue: a recorded human decision is the answer, the cue authorizes nothing."""

    def __init__(self, tools: dict[str, dict[str, Any]]):
        self.tools = tools

    def call(self, name: str, **args: Any) -> dict[str, Any]:
        return _call_tool(self.tools, name, **args)

    def continue_(self, notice: Optional[str] = None, *, chat_approval: bool = False) -> list[dict[str, Any]]:
        """Act on ``notice`` (the wake) or a manual continue; ``chat_approval``: the owner approved in chat only.
        Returns every dispatch result."""
        status = self.call("factonio_status", workstream=WS)
        if status["paused"] is not False:
            return []
        cards = status["cards"]
        if notice is not None:
            found = NOTICE.search(notice)
            assert found is not None and found.group(4) == WS, notice
            cued, card_id = found.group(1), found.group(3)
        else:  # a manual continue: the Workstream's current Design Card, the one no revision replaced
            revised = {p for c in cards if c["phase"] == "design" for p in c["parents"]}
            current = [c["id"] for c in cards if c["phase"] == "design" and c["id"] not in revised]
            if len(current) != 1 or next(c for c in cards if c["id"] == current[0])["status"] != "done":
                return []
            cued, card_id = None, current[0]
        decision = self.live_decision(card_id)
        if decision is None and chat_approval:
            logged = self.call("factonio_log_decision", decision="design_approved", phase="design", workstream=WS,
                               card_id=card_id, why="The owner approved the Design in this chat")
            decision = logged["decision"]
        if decision is None or (cued is not None and decision["id"] != cued):
            return []  # no live answer, or a stale cue: ask the owner, release nothing
        if decision["decision"] in ("request_design_revision", "design_revision_requested"):
            if any(card_id in c["parents"] for c in cards if c["phase"] == "design"):
                return []  # the revision is already dispatched
            return [self.call("factonio_spawn_design", repo=REPO, workstream=WS, title="Preferences (revision)",
                              brief=f"Revise Design Card {card_id}. Owner feedback: {decision['why']}",
                              parents=[card_id])]
        return [self.call("factonio_spawn_build", repo=REPO, workstream=WS, title=unit, body=f"Build Unit {unit}.",
                          unit=unit, parents=[card_id]) for unit in self.eligible(cards)]

    def live_decision(self, card_id: str) -> Optional[dict[str, Any]]:
        code, out = _run_cli("trail", "--workstream", WS, "--json")
        assert code == 0, out
        rows = [r for r in json.loads(out)["decisions"] if r["card_id"] == card_id and r["phase"] == "design"
                and r["decision"] in DESIGN_NAMES and not r["is_superseded"]]
        return rows[0] if rows else None  # newest first

    @staticmethod
    def eligible(cards: list[dict[str, Any]]) -> list[str]:
        started = {c["unit"] for c in cards if c["phase"] == "build"}
        done = {c["unit"] for c in cards if c["phase"] == "build" and c["status"] == "done"}
        return [unit for unit, waits, after in PLAN if waits and unit not in started and set(after) <= done]


def _blocked(name: str) -> Callable[..., str]:
    return lambda args, **kw: json.dumps({"ok": False, "error": f"{name} blocked"})


class _DriverFixture(_Fixture):
    """`_Fixture` with ``acme/ui`` registered, its Specification written and ``prefs-api``'s Build started."""

    def setUp(self):
        super().setUp()
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos import add_repo

        local = self.home / "dev" / "ui"
        (local / ".git").mkdir(parents=True)
        add_repo(REPO, local_path=str(local), clone=False, inspect_remote=False)
        write_spec(WS)
        self.tools = _tools()
        self.driver = _Driver(self.tools)
        api = _call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="prefs-api",
                         body="Build Unit prefs-api.", unit="prefs-api", parents=[self.define])
        assert api["ok"] is True, api
        self.api = api["task_id"]
        with connect_closing() as conn, conn:  # it started before the Design: a later Build would settle the Design
            conn.execute("UPDATE tasks SET created_at = created_at - 60 WHERE id = ?", (self.api,))

    def cards(self, phase: str) -> list[dict[str, Any]]:
        status = _call_tool(self.tools, "factonio_status", workstream=WS)
        return [c for c in status["cards"] if c["phase"] == phase]

    def card_body(self, card_id: str) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            task = kb.get_task(conn, card_id)
        assert task is not None
        return str(task.body)

    def builds(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for card in self.cards("build"):
            out.setdefault(card["unit"], []).append(card["id"])
        return out

    def decisions(self) -> list[tuple[str, str]]:
        return [(r["decision"], r["actor"]) for r in self.rows()]

    # Scenarios: each asserts the resulting Cards, feedback and Trail; the negative controls reuse them.

    def approval_starts_only_the_eligible_waiting_unit(self) -> None:
        human = self.post(why="Approved in the sidebar").json()["decision"]
        dispatched = self.driver.continue_(self.notices()[0])
        self.assertEqual([d.get("ok") for d in dispatched], [True], dispatched)
        builds = self.builds()
        self.assertEqual({u: len(ids) for u, ids in builds.items()}, {"prefs-api": 1, "prefs-ui": 1})
        ui = next(c for c in self.cards("build") if c["unit"] == "prefs-ui")
        self.assertEqual((ui["parents"], ui["phase"]), ([self.design], "build"))
        self.assertEqual([c["id"] for c in self.cards("design")], [self.design])
        self.assertEqual(self.decisions(), [("approve_design", "human")])
        live = self.driver.live_decision(self.design)
        self.assertEqual((live or {}).get("id"), human["id"])

    def revision_starts_design_with_the_recorded_feedback(self) -> None:
        self.post("request_design_revision", why=FEEDBACK)
        notice = self.notices()[0]
        self.assertNotIn(FEEDBACK, notice)
        dispatched = self.driver.continue_(notice)
        self.assertEqual([d.get("ok") for d in dispatched], [True], dispatched)
        revisions = [c for c in self.cards("design") if c["id"] != self.design]
        self.assertEqual([(c["parents"], c["status"]) for c in revisions], [([self.design], "ready")])
        self.assertIn(FEEDBACK, self.card_body(revisions[0]["id"]))
        self.assertEqual(self.builds(), {"prefs-api": [self.api]})
        self.assertEqual(self.decisions(), [("request_design_revision", "human")])


class TestDriverContinuation(_DriverFixture):
    def test_approval_wake_starts_only_eligible_waiting_units_and_a_repeat_cue_repeats_nothing(self):
        self.approval_starts_only_the_eligible_waiting_unit()
        before = self.builds()
        for cue in (self.notices()[0], None):  # the same wake again, then a manual "continue"
            with self.subTest(cue=cue):
                self.assertEqual(self.driver.continue_(cue), [])
                self.assertEqual(self.builds(), before)
        self.assertEqual(self.decisions(), [("approve_design", "human")])

    def test_revision_wake_starts_the_design_revision_with_the_feedback_and_no_build(self):
        self.revision_starts_design_with_the_recorded_feedback()
        for cue in (self.notices()[0], None):  # already dispatched: neither the wake nor a manual continue repeats it
            with self.subTest(cue=cue):
                self.assertEqual(self.driver.continue_(cue), [])
        self.assertEqual((len(self.cards("design")), self.builds()), (2, {"prefs-api": [self.api]}))

    def test_manual_continue_uses_the_recorded_sidebar_approval_and_echoes_write_no_row(self):
        self.host.inject_message.return_value = False
        res = self.post(why="Approved while the chat was unreachable").json()
        self.assertIs(res["notified"], False)
        dispatched = self.driver.continue_()
        self.assertEqual([(d.get("ok"), d.get("unit"), d.get("phase")) for d in dispatched],
                         [(True, "prefs-ui", "build")])
        for decision in ("design_approved", "approve_design"):
            with self.subTest(echo=decision):
                echo = _call_tool(self.tools, "factonio_log_decision", decision=decision, phase="design",
                                  workstream=WS, card_id=self.design, why="owner approved")
                self.assertEqual((echo["decision"]["id"], echo["replayed"]), (res["decision"]["id"], True))
        self.assertEqual(self.decisions(), [("approve_design", "human")])
        self.assertEqual(self.driver.continue_(), [])
        self.assertEqual({u: len(ids) for u, ids in self.builds().items()}, {"prefs-api": 1, "prefs-ui": 1})

    def test_chat_only_approval_logs_one_design_approved_and_the_sidebar_then_replays_without_a_wake(self):
        self.assertEqual(self.driver.continue_(), [])  # no recorded answer: the driver asks, nothing starts
        dispatched = self.driver.continue_(chat_approval=True)
        self.assertEqual([(d.get("ok"), d.get("unit")) for d in dispatched], [(True, "prefs-ui")])
        self.assertEqual(self.decisions(), [("design_approved", "orchestrator")])
        late = self.post()
        self.assertEqual((late.status_code, late.json()["notified"]), (200, False))
        self.host.inject_message.assert_not_called()
        self.assertEqual(self.driver.continue_(chat_approval=True), [])
        self.assertEqual(self.decisions(), [("design_approved", "orchestrator")])
        self.assertEqual({u: len(ids) for u, ids in self.builds().items()}, {"prefs-api": 1, "prefs-ui": 1})

    def test_pause_dispatches_nothing_until_resumed(self):
        from factonio.orchestrator import pause_actions, pause_resume

        self.post()
        self.assertTrue(pause_actions.pause_workstream(WS)["ok"])
        self.assertEqual(self.driver.continue_(self.notices()[0]), [])
        refused = _call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="prefs-ui",
                             body="Build Unit prefs-ui.", unit="prefs-ui", parents=[self.design])
        self.assertIs(refused["ok"], False, refused)
        self.assertEqual(self.builds(), {"prefs-api": [self.api]})
        self.assertTrue(pause_resume.resume_workstream(WS)["ok"])
        self.assertEqual([d.get("unit") for d in self.driver.continue_(self.notices()[0])], ["prefs-ui"])

    def test_work_started_before_the_wake_is_consumed_is_not_repeated(self):
        self.post()
        ui = _call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="prefs-ui",
                        body="Build Unit prefs-ui.", unit="prefs-ui", parents=[self.design])
        self.assertIs(ui["ok"], True, ui)
        self.assertEqual(self.driver.continue_(self.notices()[0]), [])
        self.assertEqual(self.builds(), {"prefs-api": [self.api], "prefs-ui": [ui["task_id"]]})

    def test_a_stale_cue_for_a_superseded_decision_releases_nothing(self):
        first = self.post("request_design_revision", why=FEEDBACK).json()["decision"]
        notice = self.notices()[0]
        self.post("approve_design", supersedes_id=first["id"])
        self.assertEqual(self.driver.continue_(notice), [])
        self.assertEqual((self.builds(), len(self.cards("design"))), ({"prefs-api": [self.api]}, 1))


class TestDriverNegativeControls(_DriverFixture):
    """The scenarios fail when the dispatch they need is blocked or starts the wrong phase."""

    def swap(self, name: str, handler: Callable[..., str]) -> None:
        self.tools[name] = {**self.tools[name], "handler": handler}

    def test_a_blocked_build_dispatch_fails_the_approval_scenario(self):
        self.swap("factonio_spawn_build", _blocked("factonio_spawn_build"))
        with self.assertRaises(AssertionError):
            self.approval_starts_only_the_eligible_waiting_unit()

    def test_an_approval_that_starts_design_fails_the_approval_scenario(self):
        self.swap("factonio_spawn_build", self.tools["factonio_spawn_design"]["handler"])
        with self.assertRaises(AssertionError):
            self.approval_starts_only_the_eligible_waiting_unit()

    def test_a_blocked_design_dispatch_fails_the_revision_scenario(self):
        self.swap("factonio_spawn_design", _blocked("factonio_spawn_design"))
        with self.assertRaises(AssertionError):
            self.revision_starts_design_with_the_recorded_feedback()

    def test_a_revision_that_starts_build_fails_the_revision_scenario(self):
        build = self.tools["factonio_spawn_build"]["handler"]
        self.swap("factonio_spawn_design", lambda args, **kw: build(
            {**args, "body": args.get("brief"), "unit": "prefs-ui"}, **kw))
        with self.assertRaises(AssertionError):
            self.revision_starts_design_with_the_recorded_feedback()


if __name__ == "__main__":
    unittest.main()
