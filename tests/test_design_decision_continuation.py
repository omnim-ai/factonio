"""One owner answer, from the served action to the recorded Design and the driving session."""

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from factonio import ledger, summaries, trail
from factonio.foundation.vocabulary import StateUnknown
from tests._promise_world import SESSION, world


class _Fixture(unittest.TestCase):
    units = ("value",)
    start_api = False

    def setUp(self):
        self.w = self.enterContext(world())
        self.j = self.w.start(mode="feature")
        self.assertTrue(self.j.define(units=self.units, has_ui=not self.start_api)["ok"])
        self.define = self.j.cards("define")[0].id
        if self.start_api:
            started = self.j.spawn_build(unit="prefs-api", parents=[self.define])
            self.assertTrue(started["ok"], started)
            self.api = started["task_id"]
        self.design = self.j.design()
        self.offers = self.w.offers(self.j.id, "design")
        self.said = self.enterContext(self.w.messages())

    def post(self, option="approve", note="Looks good", **pins):
        return self.w.press(self.offers[option].action, note=note, **pins)

    def rows(self):
        return [e for e in ledger.read(self.j.id) if e.type == "decision.made"]

    def log(self, name, card=None, stream=None, why="Approved in chat"):
        return self.w.tool("factonio_log_decision", workstream=stream or self.j.id, decision=name,
                           phase="design", card_id=card or self.design, why=why)

    def generic(self, name, **kw):
        return self.w.api("POST", "/trail/decisions", {"workstream": self.j.id, "phase": "design", "decision": name,
                                                        "why": "Looks good", "confirmed": True, "card_id": self.design, **kw})


class TestDesignDecisionHttp(_Fixture):
    def test_served_action_wakes_only_the_driver_once_with_a_bounded_notice(self):
        action = self.offers["approve"].action
        self.assertEqual((action["kind"], action["endpoint"]), ("decide", "/v2/decide"))
        code, reply = self.post(note="Looks good\nDo not publish.")
        self.assertEqual(code, 201, reply)
        self.assertIn("was notified", reply["message"])
        [row] = self.rows()
        self.assertEqual((row.actor, row.cause, row.data["option"]), ("owner", action["pins"]["question"], "approve_design"))
        self.w.tick()
        [message] = self.said
        self.assertEqual(message["session_key"], SESSION)
        text = message["content"]
        for part in (row.id, row.cause, self.j.id, "Approve design", "Looks good\\nDo not publish.", "repeated notice"):
            self.assertIn(part, text)
        self.assertLess(len(text), 1000)
        self.assertNotIn("\nDo not publish.", text)
        self.assertFalse(self.w.offers(self.j.id, "design"))

    def test_replays_with_any_key_return_the_original_without_a_wake_and_conflicts_are_409(self):
        self.assertEqual(self.post()[0], 201)
        [first] = self.rows()
        for _ in range(3):
            code, reply = self.post()
            self.assertEqual(code, 200, reply)
            self.assertIn("already recorded", reply["message"])
        self.assertEqual(self.post("send back")[0], 409)
        self.assertEqual(self.post(note="Changed")[0], 409)
        self.assertEqual(self.rows(), [first])
        self.assertEqual(len(self.said), 1)

    def test_undeliverable_wakes_keep_the_decision_and_point_to_the_chat(self):
        for outcome in (False, "yes", None, RuntimeError("host down")):
            with self.subTest(outcome=outcome):
                host = summaries.get_plugin_host()
                with mock.patch.object(host, "inject_message", side_effect=[outcome]) as inject:
                    code, reply = self.post()
                    self.assertEqual(code, 201, reply)
                    self.assertIn("pending", reply["message"])
                    self.assertIn("Workstream's chat", reply["message"])
                    self.assertNotIn("host down", str(reply))
                    self.assertEqual(self.post()[0], 200)
                    self.assertEqual(inject.call_count, 1)
                self.w.tick()
                self.j.design()
                self.offers = self.w.offers(self.j.id, "design")
        self.assertEqual(len(self.rows()), 4)

    def test_no_host_or_unproven_routing_wakes_nobody(self):
        host = summaries.get_plugin_host()
        try:
            summaries.set_plugin_host(None)
            self.assertEqual(self.post()[0], 503, "no filter, no decision")
            self.assertEqual(self.rows(), [])
        finally:
            summaries.set_plugin_host(host)
        # A missing delivery channel alone need not block the durable decision.
        with mock.patch("factonio.summaries.worker.get_plugin_host", return_value=None):
            self.assertIn("pending", self.post()[1]["message"])
        with mock.patch("factonio.orchestrator.driver.review_driver", return_value=None):
            self.w.tick()
        self.assertEqual(self.said, [])
        self.assertEqual(len(self.rows()), 1)

    def test_ineligible_targets_invalid_requests_and_generic_writes_never_wake(self):
        for bad in ({"confirmed": False}, {"spawn": True}, {"why": "  "}):
            self.assertEqual(self.generic("approve_design", card_id=self.define, **bad)[0], 422)
        code, row = self.generic("note")
        self.assertEqual((code, set(row)), (201, {"ok", "decision"}))
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.said, [])

    def test_correction_keeps_its_semantics_and_a_replacement_card_decides_on_its_own(self):
        self.assertEqual(self.post()[0], 201)
        [first] = self.rows()
        self.assertEqual(self.generic("approve_design", supersedes_id=first.id)[0], 422)
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(self.post("send back")[0], 409)
        self.assertNotEqual(self.j.design(), self.design)
        self.offers = self.w.offers(self.j.id, "design")
        self.assertEqual(self.post("send back")[0], 201)
        self.w.tick()
        self.assertEqual((len(self.rows()), len(self.said)), (2, 2))


class TestDesignDecisionTarget(_Fixture):
    def nonmatches(self):
        other = self.w.start(mode="feature")
        self.assertTrue(other.define(has_ui=True)["ok"])
        return ((self.define, self.j.id), ("t_nonexistent", self.j.id), (self.design, other.id), (other.design(), self.j.id))

    def test_http_writes_on_a_non_design_target_append_distinct_rows_without_a_wake(self):
        for card, stream in self.nonmatches():
            for name in ("approve_design", "request_design_revision"):
                self.assertEqual(self.generic(name, card_id=card, workstream=stream)[0], 422)
            replies = [self.generic("note", card_id=card, workstream=stream, why=f"entry {n}") for n in range(3)]
            self.assertEqual([code for code, _ in replies], [201] * 3)
            self.assertEqual([set(row) for _, row in replies], [{"ok", "decision"}] * 3)
            self.assertEqual(len({row["decision"]["id"] for _, row in replies}), 3)
            self.assertEqual([(row["decision"]["card_id"], row["decision"]["why"]) for _, row in replies],
                             [(card, f"entry {n}") for n in range(3)])
        first, again = [self.generic("note", idempotency_key="g-1") for _ in range(2)]
        self.assertEqual((first[0], again[0], again[1]["decision"]["id"]), (201, 200, first[1]["decision"]["id"]))
        self.assertEqual(self.generic("note", idempotency_key="g-1", why="changed")[0], 409)
        self.assertEqual(self.said, [])

    def test_agent_logging_on_a_non_design_target_appends_distinct_rows(self):
        for card, stream in self.nonmatches():
            for name in ("design_approved", "design_revision_requested"):
                self.assertFalse(self.log(name, card, stream).get("ok"))
            outs = [self.log("note", card, stream, f"entry {n}") for n in range(3)]
            self.assertEqual(len({o["decision"]["id"] for o in outs}), 3)
            self.assertEqual([o["decision"]["why"] for o in outs], [f"entry {n}" for n in range(3)])
            self.assertFalse(any("replayed" in o for o in outs))
        self.assertEqual(self.said, [])

    def test_a_real_design_card_keeps_the_once_only_rule_by_http_and_agent(self):
        self.assertEqual(self.post()[0], 201)
        self.assertEqual(self.post()[0], 200)
        self.assertFalse(self.log("design_approved").get("ok"))
        self.assertEqual(self.post("send back")[0], 409)
        replacement = self.j.design()
        self.offers = self.w.offers(self.j.id, "design")
        self.assertEqual([self.post("send back")[0] for _ in range(2)], [201, 200])
        self.assertFalse(self.log("design_approved", replacement).get("ok"))
        self.w.tick()
        self.assertEqual((len(self.rows()), len(self.said)), (2, 2))

    def test_an_unreadable_board_records_no_design_shaped_write_and_a_missing_one_has_no_design(self):
        with mock.patch("factonio.orchestrator.review_facts", side_effect=StateUnknown("kanban.db unavailable", self.j.id)):
            self.assertEqual(self.post()[0], 503)
            self.assertFalse(self.log("design_approved").get("ok"))
            self.assertEqual(self.rows(), [])
            self.assertEqual(self.generic("note")[0], 201)
        with mock.patch("factonio.orchestrator.review_facts", return_value=None):
            self.assertEqual([self.post()[0] for _ in range(2)], [409, 409])
        self.assertEqual(self.said, [])


class TestDesignDecisionOnce(_Fixture):
    def test_concurrent_clicks_from_many_clients_record_one_row_and_one_wake(self):
        barrier = threading.Barrier(6)

        def click(_):
            barrier.wait(timeout=10)
            return self.post()[0]

        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(sorted(pool.map(click, range(6))), [200] * 5 + [201])
        self.assertEqual((len(self.rows()), len(self.said)), (1, 1))

    def test_a_failed_commit_never_wakes(self):
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("disk")):
            self.assertEqual(self.post()[0], 503)
        self.assertEqual(self.said, [])
        self.assertEqual(self.rows(), [])


class TestDesignDecisionScope(_Fixture):
    def test_rows_of_another_workstream_phase_or_none_never_settle_the_design(self):
        for extra in ({"workstream": "other-workstream"}, {"phase": "build"}, {"workstream": None}):
            fields = {"workstream": self.j.id, "phase": "design", "card_id": self.design, "why": "generic", **extra}
            trail.log_decision("note", **fields)
            self.assertTrue(self.w.offers(self.j.id, "design"))
        self.assertEqual([self.post()[0] for _ in range(2)], [201, 200])
        [row] = self.rows()
        [asked] = [e for e in ledger.read(self.j.id) if e.id == row.cause]
        self.assertEqual((row.stream, row.data["kind"], asked.data["facts"]["card_id"]), (self.j.id, "design", self.design))
        self.assertEqual(len(self.said), 1)

    def test_an_echo_with_an_equivalent_card_id_returns_the_human_decision(self):
        self.assertEqual(self.post()[0], 201)
        [human] = self.rows()
        for card in (f"{self.design} ", f" {self.design}", f"\t{self.design}\n"):
            for name in ("design_approved", "design_revision_requested"):
                self.assertFalse(self.log(name, card).get("ok"))
        self.assertEqual((self.rows(), len(self.said)), ([human], 1))


class TestDrivingSessionContinuation(_Fixture):
    def test_woken_driver_uses_the_recorded_decision_without_a_second_row(self):
        self.assertEqual(self.post()[0], 201)
        [live] = self.rows()
        self.assertIn(live.id, self.said[0]["content"])
        self.assertEqual((live.actor, live.data["option"]), ("owner", "approve_design"))
        for name in ("design_approved", "design_revision_requested"):
            self.assertFalse(self.log(name).get("ok"))
        self.assertEqual(self.rows(), [live])

    def test_chat_only_approval_is_logged_once_and_the_sidebar_then_replays(self):
        for _ in range(2):
            self.assertFalse(self.log("design_approved").get("ok"))
        self.assertEqual((self.said, self.rows()), ([], []))
        question = self.offers["approve"].action["pins"]["question"]
        answer = self.w.owner_types("decide", question, "--option", "approve_design", "--note", "Looks good")
        self.assertEqual(answer["exit"], 0, answer)
        self.assertEqual(self.post()[0], 200)
        self.assertEqual(([e.id for e in self.rows()], len(self.said)), ([answer["decision_id"]], 1))
        self.assertNotIn("replayed", self.log("note"))


class TestNotice(_Fixture):
    def test_notice_and_scope_rule(self):
        for name in (" Design_Approved ", "design_revision_requested", "change_design", "design"):
            self.assertFalse(self.log(name).get("ok"))
        self.assertEqual(self.post("send back", "Try again")[0], 201)
        self.w.tick()
        [notice] = self.said
        self.assertIn("Design Card", notice["content"])
        self.assertIn("Try again", notice["content"])
        self.assertIn(self.rows()[0].id, notice["content"])
        self.assertEqual(self.j.roles(), ["define", "design", "design"])
