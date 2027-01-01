"""One owner-only Inbox item, even after it has left the queue."""
from __future__ import annotations

import json
import unittest
from typing import Any

from tests._promise_world import SESSION, world


class QuestionCard(unittest.TestCase):
    def setUp(self) -> None:
        self.w = self.enterContext(world())
        self.job = self.w.start()
        ask = self.w.tool("factonio_ask_owner", workstream=self.job.id, question="Which format?", why="The export needs one.",
                          options=[{"id": k, "label": k.upper(), "consequence": f"Export as {k}."} for k in ("csv", "json")],
                          recommended="csv", blocks="Export")
        self.question = ask["question_id"]
        self.assertEqual(ask["directive"], f'::decision{{question="{self.question}"}}')
        self.path = f"/v2/questions/{self.question}"

    def read(self) -> dict[str, Any]:
        code, item = self.w.api("GET", self.path)
        self.assertEqual(code, 200, item)
        self.assertNotIn(SESSION, json.dumps(item))
        return item

    def closed(self) -> dict[str, Any]:
        item = self.read()
        self.assertFalse(item["needs_you"])
        self.assertEqual(item["actions"], [])
        return item

    def test_only_the_owner_gets_the_inbox_item(self) -> None:
        self.assertIn(self.read(), self.w.api("GET", "/v2/inbox")[1]["items"])
        for unknown in ("e_000000000000", "e_12345oops"):
            self.assertEqual(self.w.api("GET", f"/v2/questions/{unknown}")[0], 404)
        with self.w.as_worker(self.job.ready("build").id):
            self.assertEqual(self.w.api("GET", self.path)[0], 403)

    def test_delivery_is_separate_from_the_choice(self) -> None:
        self.w.owner("pause", self.job.id)
        item = self.read()
        self.assertIn("paused", item["sentence"])
        with self.w.messages() as sent:
            self.assertEqual(self.w.press(item["actions"][1], note="Private note.")[0], 201)
            saved = self.closed()
            self.assertEqual(saved["intervention"]["answer"], {"option_id": "json", "label": "JSON"})
            self.assertNotIn("Private note.", json.dumps(saved))
            self.assertIn("paused", saved["sentence"])
            self.assertEqual(sent, [])
            self.w.owner_types("resume", self.job.id)
            self.w.tick()
            self.assertIn("was notified", self.closed()["sentence"])
            self.assertEqual(len(sent), 1)

    def test_withdrawn(self) -> None:
        self.w.tool("factonio_ask_owner", workstream=self.job.id, withdraw=self.question, why="Export cancelled.")
        self.assertIn("Export cancelled.", self.closed()["sentence"])

    def test_finished(self) -> None:
        self.job.build()
        self.job.review()
        self.assertTrue(self.job.land()["merged"])
        self.assertTrue(self.w.owner_types("done", self.job.id)["done"])
        self.assertIn("finished", self.closed()["sentence"])
