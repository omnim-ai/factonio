"""A new Code Check must use today's scenario listing, not the one at rejection."""

import unittest

from tests._env import isolated_hermes_home
from tests.test_verify_reports import (
    CODE, WS, _bodies, _register, _seed, _spawn, round_one, run, start_legacy_gate_stub, stop_legacy_gate_stub,
)

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub


class TestPriorPrivacy(unittest.TestCase):
    def test_denied_stat_is_not_an_absent_directory(self):
        from unittest.mock import patch
        from factonio.orchestrator.guards import restricted_scenario_names

        with isolated_hermes_home(), patch("pathlib.Path.lstat", side_effect=PermissionError):
            self.assertIsNone(restricted_scenario_names(WS))

    def test_scenario_added_after_rejection(self):
        from factonio.orchestrator.guards import _run_dir, restricted_scenario_names

        name = "refund-twice.md"
        for listing in ([], [name], None):
            with self.subTest(listing=listing), isolated_hermes_home() as home:
                _register(home)
                tasks, runs = round_one()
                runs["t_code"] = [run("reject", [dict(CODE, rule=f"Check {name}"),
                                                 dict(CODE, extra={"file": name})])]
                _seed(tasks, runs)
                self.assertEqual(restricted_scenario_names(WS), [])
                hidden = _run_dir(WS) / "holdout"
                hidden.mkdir(parents=True, exist_ok=True)
                if listing:
                    (hidden / name).write_text("private case\n")
                elif listing is None:
                    (hidden / "broken.md").symlink_to(home / "missing")
                self.assertEqual(restricted_scenario_names(WS), listing)
                cards = _spawn()
                bodies = _bodies()
                code = bodies[cards["verify_code_task_id"]]
                behavior = bodies[cards["verify_behavior_task_id"]]
                self.assertIn("`t_code#1`", code)
                self.assertIn("`t_code#2`", code)
                self.assertNotIn("t_beh#1", code)
                self.assertIn("`t_beh#1`", behavior)
                if listing is None:
                    self.assertNotIn("login works", behavior)
                else:
                    self.assertIn("login works", behavior)
                self.assertNotIn("t_code#1", behavior)
                if listing == []:
                    self.assertIn(name, code)
                else:
                    self.assertNotIn(name, code)
                    self.assertNotIn("Check refund", code)
                    if listing is None:
                        self.assertNotIn("check the bound", code)
                self.assertNotIn("curl ...", behavior)
                self.assertNotIn("check the bound", behavior)
                self.assertIn("NEVER run `git diff`", behavior)
                self.assertNotIn("git diff ", behavior)
                self.assertNotIn("- Diff mode:", behavior)


class TestReaderDelivery(unittest.TestCase):
    FILE = "refund-twice.md"
    FINDING = f"The rule in {FILE} was missed"
    ANSWER = f"Compare {FILE} first"

    def listing(self, stream, state):
        from factonio.orchestrator.guards import _run_dir, restricted_scenario_names

        hidden = _run_dir(stream) / "holdout"
        self.assertEqual(restricted_scenario_names(stream), [])
        if state != []:
            hidden.mkdir(exist_ok=True)
            (hidden / self.FILE).touch()
            self.assertEqual(restricted_scenario_names(stream), [self.FILE])
            if state is None:
                (hidden / "broken").symlink_to(hidden / "missing")
        self.assertEqual(restricted_scenario_names(stream), state)

    def test_next_build_and_history_after_an_answer(self):
        import json
        from unittest.mock import patch
        from factonio.orchestrator import decisions
        from tests._promise_world import world

        receipt = decisions._receipt
        for state in ([], [self.FILE], None):
            with self.subTest(state=state), world(max_retries="1") as w:
                j = w.start()
                j.build(3)
                j.review(code="reject")
                self.assertTrue(j.repair(4)["ok"])
                j.review(code="reject", issue=self.FINDING)
                self.assertFalse(j.repair(5).get("ok"))
                self.assertTrue(j.assess()["ok"])
                offer = w.offers(j.id, "limit")["one more Build"]
                before = {c.id for c in j.cards()}

                def after_commit(*args, stream=j.id, listing=state, **kwargs):
                    # Delivery is synchronous. Change only the directory after the real commit, before delivery.
                    history = json.dumps(w._entries(stream))
                    self.assertIn(self.ANSWER, history)
                    self.assertIn(self.FINDING, history)
                    self.assertIn("wrong constant", history)
                    self.listing(stream, listing)
                    return receipt(*args, **kwargs)

                with w.messages(), patch.object(decisions, "_receipt", after_commit):
                    status, payload = w.press(offer.action, note=self.ANSWER)
                    self.assertEqual(status, 201)
                    self.assertNotEqual(payload["delivery"], "refused")
                    w.tick()
                [card] = [c for c in j.cards("build") if c.id not in before]
                for shown in (card.body, json.dumps(w._entries(j.id))):
                    if state == []:
                        self.assertIn(self.ANSWER, shown)
                        self.assertIn(self.FINDING, shown)
                    else:
                        self.assertNotIn(self.FILE, shown)
                        self.assertNotIn("Compare refund", shown)
                        self.assertIn("[withheld: barrier]", shown)
                for path in ("/v2/inbox", "/v2/workstreams", f"/v2/workstreams/{j.id}"):
                    status, page = w.api("GET", path)
                    self.assertIn(status, (200, 503) if state is None else (200,))
                    if state != []:
                        self.assertNotIn(self.FILE, json.dumps(page))

    def test_next_repair_after_rejection(self):
        from tests._promise_world import world
        for state in ([], [self.FILE], None):
            with self.subTest(state=state), world() as w:
                j = w.start()
                j.build(3)
                j.review(code="reject", issue=self.FINDING)
                self.listing(j.id, state)
                before = {c.id for c in j.cards()}
                onto = {"seed_branch": j.branch, "base_branch": "main"} if j.change is None else {"change_id": j.change}
                made = j.spawn_build("Set VALUE again", "Fix what the review found.", **onto)
                self.assertTrue(made["ok"], made)
                [card] = [c for c in j.cards("build") if c.id not in before]
                if state == []:
                    self.assertIn(self.FINDING, card.body)
                else:
                    self.assertNotIn(self.FILE, card.body)
                    self.assertIn("[withheld: barrier]", card.body)

    def test_worker_tool_reply_and_exception_follow_the_same_listing(self):
        import json
        from tests._promise_world import world
        from factonio.entrypoints.agent_tools import ToolSpec, _json_tool_handler

        text = f"/home/owner/{self.FILE} DB_PASSWORD=do-not-show"

        def fail(args):
            raise ValueError(text)

        for state in ([], [self.FILE], None):
            with self.subTest(state=state), world() as w:
                stream = w.start().id
                self.listing(stream, state)
                for handler in (fail, lambda args: {"ok": True, "message": text}):
                    run_tool = _json_tool_handler(ToolSpec("test", "", {}, handler))
                    out = run_tool({"workstream": stream})
                    self.assertIsInstance(json.loads(out), dict)
                    self.assertNotIn("do-not-show", out)
                    if state == []:
                        self.assertIn("«redacted-secret»", str(json.loads(out)))
                    else:
                        self.assertNotIn(self.FILE, out)
                        self.assertIn("[withheld: barrier]", out)

    def test_tool_never_returns_a_rewritten_action_key(self):
        import json
        from tests._promise_world import world
        from factonio.entrypoints.agent_tools import ToolSpec, _json_tool_handler

        with world() as w:
            stream = w.start().id
            key = "k43782c5364065c3678af"
            payload = {"ok": True, "choices": [{"request_key": key}]}
            run_tool = _json_tool_handler(ToolSpec("test", "", {}, lambda args: payload))
            self.assertEqual(json.loads(run_tool({"workstream": stream})), payload)
            self.listing(stream, [self.FILE])
            payload["choices"][0]["request_key"] = self.FILE
            rejected = json.loads(run_tool({"workstream": stream}))
            self.assertFalse(rejected["ok"])
            self.assertIn("action", rejected["error"])
            self.assertNotIn(self.FILE, str(rejected))

    def test_hook_output_before_length_limit(self):
        from factonio.harness.mechanical_checks import failing_hook_diagnostics
        for listing in ([], [self.FILE], None):
            text = "a" * 180 + f" /home/owner/{self.FILE} password=do-not-show"
            shown = failing_hook_diagnostics({"stderr": text}, hidden=listing)["output_excerpt"]
            if listing == []:
                self.assertEqual(shown, text[:200])
            else:
                self.assertEqual(shown, "[withheld: barrier]")
        text = "a" * 180 + " DB_PASSWORD=do-not-show" + "x" * 250
        shown = failing_hook_diagnostics({"stderr": text}, hidden=())["output_excerpt"]
        self.assertNotIn("do-not", shown)
        self.assertNotIn("[with", shown)
        multi = 'example\nDB_PASSWORD=TAIL'
        self.assertEqual(failing_hook_diagnostics({"stderr": multi}, hidden=())["output_excerpt"],
                         "DB_PASSWORD=«redacted-secret»")

    def test_local_prose_and_secret_on_first_card(self):
        from tests._promise_world import world
        with world() as w:
            prose = "Redirect guests from /admin to /login. See https://example.com/docs and /home/owner/a. token: be a header"
            j = w.start(request=prose + "\nDB_PASSWORD=do-not-show")
            [card] = j.cards("build")
            self.assertIn(prose, card.body)
            self.assertNotIn("do-not-show", card.body)
