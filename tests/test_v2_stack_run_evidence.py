"""A completed but unreadable child run must retract the parent on the next detail GET."""

from __future__ import annotations

import http.client
import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


class TestStackRunEvidence(unittest.TestCase):
    def test_unreadable_child_completion_retracts_parent_on_detail(self) -> None:
        cards = [
            {"id": "t_00000041", "phase": "build", "status": "done", "unit": "parent",
             "target": {"pr_number": 41, "base_branch": "main", "head_sha": "a" * 40}},
            {"id": "t_00000042", "phase": "build", "status": "done", "unit": "child",
             "target": {"pr_number": 42, "stack_parent_pr": 41, "base_branch": "topic", "head_sha": "b" * 40}},
        ]
        seed = {"repos": [{"repo": "acme/api", "specialist_reviewers": []}],
                "workstreams": [{"name": "ws-stack", "repo": "acme/api", "cards": cards}]}
        command = [sys.executable, "-B", "tools/verify_fixture.py", "--seed", json.dumps(seed)]
        with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as server:
            try:
                assert server.stdout is not None
                session = json.loads(server.stdout.readline())
                base = urlsplit(session["base_url"])
                self.assertEqual(base.hostname, "127.0.0.1")
                name, value = Path(session["header_file"]).read_text().strip().split(": ", 1)

                def reason() -> object:
                    with closing(http.client.HTTPConnection("127.0.0.1", base.port, timeout=10)) as client:
                        client.request("GET", base.path + "/v2/workstreams/ws-stack", headers={name: value})
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        child, = [u for u in json.load(response)["units"] if u["key"] == "pr:acme/api#42"]
                        self.assertEqual(child["state"], "queued")
                        return child["queue_reason"]

                self.assertEqual(reason(), {
                    "kind": "stack_parent", "on": [],
                    "sentence": "Its Build passed. It's stacked on #41, which hasn't landed yet.",
                    "parent": {"ref": "#41", "url": "https://github.com/acme/api/pull/41", "unit_key": None},
                })
                # Fault only the disposable session's child. Publish its completion event in the same transaction.
                board = Path(session["home"]) / "kanban.db"
                with closing(sqlite3.connect(board.as_uri() + "?mode=rw", uri=True)) as db, db:
                    end, = db.execute("SELECT MAX(ended_at) FROM task_runs WHERE task_id='t_00000042'").fetchone()
                    newer = db.execute(
                        "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                        "VALUES ('t_00000042', 'factonio', 'done', ?, ?, 'completed', ?)",
                        (end + 1, end + 2, '{"pr_number":')).lastrowid
                    db.execute("INSERT INTO task_events (task_id, run_id, kind, created_at) "
                               "VALUES ('t_00000042', ?, 'completed', ?)", (newer, end + 2))
                self.assertEqual(reason(), {"kind": "verify_not_started", "on": [], "parent": None,
                                            "sentence": "Its Build passed. Verify hasn't started yet."})
            finally:
                server.terminate()
                server.wait(timeout=15)


if __name__ == "__main__":
    unittest.main()
