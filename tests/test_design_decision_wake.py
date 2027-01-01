"""A confirmed Needs you approval must reach the Workstream's chat (#635)."""

import unittest

from factonio import ledger
from tests._promise_world import SESSION, world


class TestDesignDecisionWake(unittest.TestCase):
    def test_sidebar_approval_reaches_the_driver(self):
        with world() as w:
            job = w.start(mode="feature")
            self.assertTrue(job.define(has_ui=True)["ok"])
            card = job.design()
            code, inbox = w.api("GET", "/v2/inbox")
            self.assertEqual(code, 200, inbox)
            item = next(i for i in inbox["items"] if i["card_id"] == card and i["kind"] == "approve_design")
            action = next(a for a in item["actions"] if a["pins"]["option"] == "approve_design")
            with w.messages() as said:
                code, reply = w.press(action, note="Looks good")
            self.assertEqual(code, 201, reply)
            events = ledger.read(job.id)
            [row] = [e for e in events if e.type == "decision.made"]
            [asked] = [e for e in events if e.id == row.cause]
            self.assertEqual((row.actor, row.data["option"], asked.data["facts"]["card_id"]), ("owner", "approve_design", card))
            self.assertEqual(len(said), 1, "approval recorded but driving chat not woken once")
            self.assertEqual(said[0]["session_key"], SESSION)
            self.assertIn("was notified", reply["message"])
