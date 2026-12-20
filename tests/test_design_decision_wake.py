"""A confirmed Needs you approval must reach the Workstream's chat (#635)."""

import sys
import unittest
from unittest.mock import Mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


class TestDesignDecisionWake(unittest.TestCase):
    def test_sidebar_approval_reaches_the_driver(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli import kanban_db as kb, kanban_db_notify as notify
        from hermes_cli.kanban_db_connect import connect_closing
        from hermes_cli.profiles import current_profile_name

        from dashboard.plugin_api import router
        from factonio import summaries, trail

        api = "/api/plugins/factonio"
        ws, driver = "acme-ui-i635", "design-owner-chat"
        app = FastAPI()
        app.include_router(router, prefix=api)
        with isolated_hermes_home(stores=True) as home, TestClient(app) as client:
            with connect_closing() as conn:
                for phase, event in (("define", "start_workstream"), ("design", "spawn_design")):
                    cid = kb.create_task(conn, title=f"[{phase}] Preferences", tenant=ws, assignee="factonio",
                                         created_by="factonio", session_id=driver, skills=[f"factonio:{phase}"])
                    notify.add_notify_sub(conn, task_id=cid, platform="tui", chat_id=driver,
                                          notifier_profile=current_profile_name("default"))
                    trail.log_decision(event, workstream=ws, repo_slug="acme-ui", card_id=cid, phase=phase,
                                       result="spawned", evidence={"board": str(home / "kanban.db")})
                    self.assertIsNotNone(kb.claim_task(conn, cid))
                    self.assertTrue(kb.complete_task(conn, cid, summary="Ready", metadata={"phase": phase},
                                                     fire_lifecycle_hook=False))
            host = Mock()
            host.inject_message.return_value = True
            self.addCleanup(summaries.set_plugin_host, summaries.get_plugin_host())
            summaries.set_plugin_host(host)
            inbox = client.get(api + "/v2/inbox")
            self.assertEqual(inbox.status_code, 200, inbox.text)
            item = next(i for i in inbox.json()["items"] if i["card_id"] == cid and i["kind"] == "approve_design")
            action = next(a for a in item["actions"] if a["kind"] == "approve_design")
            response = client.post(api + action["endpoint"], json={**action["pins"], "why": "Looks good",
                                                                   "confirmed": True, "idempotency_key": "click-635"})
            self.assertEqual(response.status_code, 201, response.text)
            row = response.json()["decision"]
            self.assertEqual((row["actor"], row["decision"], row["card_id"]), ("human", "approve_design", cid))
            self.assertEqual(host.inject_message.call_count, 1, "approval recorded but driving chat not woken once")
            self.assertEqual(host.inject_message.call_args.kwargs.get("session_key"), driver)
            self.assertIs(response.json()["notified"], True)


if __name__ == "__main__":
    unittest.main()
