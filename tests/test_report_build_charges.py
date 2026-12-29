"""A passing Verify makes the next ordinary Build free in both live reports."""

import json
import sqlite3
import time
import unittest
from contextlib import closing

from tests._env import isolated_hermes_home


class TestReportBuildCharges(unittest.TestCase):
    def test_timely_pass_is_free_in_both_reports(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard.plugin_api import router

        with isolated_hermes_home(stores=True) as home:
            cutoff = int(time.time()) - 60
            with closing(sqlite3.connect(home / "kanban.db")) as db, db:
                for cid, phase, start, end in (
                    ("t_b1", "build", cutoff - 60, cutoff - 50),
                    ("t_code", "verify-code", cutoff - 40, cutoff - 1),
                    ("t_behavior", "verify-behavior", cutoff - 30, cutoff - 1),
                    ("t_b2", "build", cutoff, None),
                ):
                    db.execute(
                        "INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at, completed_at, body)"
                        " VALUES (?, ?, 'factonio', ?, 'ws-free', ?, ?, ?, '- Unit: `search`')",
                        (cid, f"[{phase.replace('-', ':')}] search", "done" if end else "ready",
                         json.dumps([f"factonio:{phase}"]), start, end),
                    )
                    if end:
                        db.execute(
                            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                            " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                            (cid, start, end, json.dumps({} if phase == "build" else {"verdict": "pass"})),
                        )

            app = FastAPI()
            app.include_router(router, prefix="/api/plugins/factonio")
            with TestClient(app) as client:
                cards, metrics, insights = (
                    client.get("/api/plugins/factonio/" + path).raise_for_status().json()
                    for path in ("cards?workstream=ws-free", "metrics?range=all", "v2/insights?range=all")
                )
            unit = cards["workstreams"]["ws-free"]["units"]["search"]
            rework = metrics["rework"]
            tile = next(t for t in insights["tiles"] if t["key"] == "avg_retries")
            self.assertEqual((unit["card_count"], rework["units_total"], tile["denominator"]), (2, 1, 1))
            self.assertEqual((unit["retries"], rework["total_retries"], tile["numerator"]), (0, 0, 0))
