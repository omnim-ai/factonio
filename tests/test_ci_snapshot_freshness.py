"""An expired same-HEAD CI observation must not look live on the Dashboard."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tests._env import isolated_hermes_home


class TestCiSnapshotFreshness(unittest.TestCase):
    def test_expired_running_check_after_build(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        from dashboard.plugin_api import router
        from factonio.repos import add_repo
        from factonio.trail.gate_snapshots import capture_gate_snapshot, is_gate_snapshot_due

        api = "/api/plugins/factonio"
        head = "a" * 40
        url = "https://github.com/acme/sample/pull/7"
        observed = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=2)
        with isolated_hermes_home(stores=True) as home:
            repo = home / "dev" / "sample"
            (repo / ".git").mkdir(parents=True)
            add_repo("acme/sample", local_path=str(repo), clone=False, inspect_remote=False)
            with connect_closing(db_path=home / "kanban.db") as conn, \
                    patch("time.time", return_value=observed.timestamp() - 60):
                task = kanban_db.create_task(conn, title="[build] Sample", assignee="factonio", tenant="ws-ci",
                                             skills=["factonio:build"], initial_status="running")
                self.assertTrue(kanban_db.complete_task(conn, task, summary="Built", metadata={
                    "repo": "acme/sample", "pr_number": 7, "head_sha": head,
                }, fire_lifecycle_hook=False))
                for lane in ("code", "behavior"):
                    check = kanban_db.create_task(conn, title=f"[verify:{lane}] #7", assignee="factonio",
                                                  tenant="ws-ci", skills=[f"factonio:verify-{lane}"],
                                                  initial_status="running", parents=[task])
                    self.assertTrue(kanban_db.complete_task(conn, check, summary="Verified", metadata={
                        "repo": "acme/sample", "pr_number": 7, "head_sha": head, "verdict": "pass",
                    }, fire_lifecycle_hook=False))
            snapshot = capture_gate_snapshot({
                "ok": True, "repo": "acme/sample", "url": url, "state": "OPEN", "head_sha": head,
                "head_rollup_state": "PENDING", "check_details": [
                    {"name": "shard 5", "status": "running", "optional": False, "duration_s": None},
                ],
            }, repo_slug="acme-sample", forge="github", change_id=7, url=url, now=observed)
            self.assertIsNotNone(snapshot)
            self.assertTrue(is_gate_snapshot_due(snapshot, datetime.now(timezone.utc), head_sha=head))
            app = FastAPI()
            app.include_router(router, prefix=api)
            with TestClient(app) as client:
                response = client.get(f"{api}/v2/workstreams/ws-ci")
            self.assertEqual(response.status_code, 200, response.text)
            unit, = response.json()["units"]
            gate = unit["merge_gate"]
            self.assertEqual((gate["head_sha"], gate["snapshot_ms"]), (head, int(observed.timestamp() * 1000)))
            self.assertFalse(gate["stale"], "the snapshot is pinned to this Build and HEAD")
            self.assertEqual((unit.get("ci_freshness") or {}).get("state"), "expired",
                             f"expired CI presented without warning: {gate['state']} / {unit['status_line']}")


if __name__ == "__main__":
    unittest.main()
