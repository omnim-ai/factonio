"""An audit verdict remains visible without putting a healthy Workstream in Attention."""

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermes_cli import kanban_db
from hermes_cli.kanban_db_connect import connect_closing

from tests._env import isolated_hermes_home


class TestWorkstreamCardAttention(unittest.TestCase):
    def test_completed_audit_is_history_not_framing_attention(self):
        with isolated_hermes_home(stores=True) as home:
            from dashboard.plugin_api import router

            with connect_closing(home / "kanban.db") as db:
                for title, verdict in (("[define] Scope", "pass"), ("[review] Audit", "reject")):
                    cid = kanban_db.create_task(db, title=title, assignee="factonio", tenant="ws-audit",
                                                session_id="ses-audit")
                    self.assertIsNotNone(kanban_db.claim_task(db, cid))
                    self.assertTrue(kanban_db.complete_task(db, cid, summary=title, metadata={"verdict": verdict}))

            app = FastAPI()
            prefix = "/api/plugins/factonio"
            app.include_router(router, prefix=prefix)
            with TestClient(app) as client:
                cards = client.get(prefix + "/cards?workstream=ws-audit")
                summaries = client.get(prefix + "/workstreams?session_id=ses-audit")
                detail = client.get(prefix + "/v2/workstreams/ws-audit")
                for response in (cards, summaries, detail):
                    self.assertEqual(response.status_code, 200, response.text)
                self.assertIn(("other", "done", "reject"), [
                    (c["phase"], c["status"], c["verdict"]) for c in cards.json()["cards"]
                ])
                summary, = summaries.json()["workstreams"]
                self.assertEqual((summary["workstream"], summary["card_count"]), ("ws-audit", 2))
                self.assertEqual(summary["framing"], {"define": "done", "design": None})
                self.assertEqual(summary["units"], [])
                self.assertEqual(summary["state"], "completed")
                self.assertEqual(summary["unresolved_attention"], 0)
                self.assertIsNone(summary["shared_attention"])
                self.assertIsNone(summary["attention_subtitle"])
                self.assertEqual(detail.json()["status"], "waiting")


if __name__ == "__main__":
    unittest.main()
