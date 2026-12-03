"""Regression tests for pre-PR sequential/stacked Build card Delivery Unit isolation.

Backend metrics & Dashboard API (`metrics.thread_cards`, `GET /api/plugins/factonio/cards`,
`GET /api/plugins/factonio/status`): unit-scoped `counts.unresolved_attention` must not fold a
sequential pre-PR Build card into its parent Delivery Unit. The Desktop half
(`deliveryUnitKey` / `partitionWorkstreamUnits`) lives in
`desktop-src/test/pre-pr-sequential-unit.test.ts`.
"""

from __future__ import annotations

import importlib.util
import json
import time
import unittest
from pathlib import Path

from tests._env import PLUGIN_ROOT, isolated_hermes_home

def _load_plugin_api(name: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _client(mod):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/factonio")
    return TestClient(app)


def _seed_sequential_cards(db_path: Path, now_ts: float, *, child_unit: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=db_path) as conn:
        rows = [
            (
                "t_u2_impl",
                "[implement] Unit 2 registry rulesets",
                "done",
                "factonio:build",
                0,
                "- Unit: `registry-rulesets-and-clone-paths`\n",
                {"repo": "omnim-ai/factonio", "pr_number": 123},
            ),
            (
                "t_u2_diff",
                "[verify:diff] omnim-ai/factonio#123",
                "done",
                "factonio:verify-code",
                10,
                "- Unit: `registry-rulesets-and-clone-paths`\n",
                {"verdict": "reject"},
            ),
            (
                "t_u3_impl",
                "[implement] Unit 3 merge method defaults",
                "running",
                "factonio:build",
                20,
                f"- Unit: `{child_unit}`\n",
                None,
            ),
        ]
        for tid, title, status, skill, offset, body, meta in rows:
            created = now_ts - 1000 + offset
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, started_at, body)"
                " VALUES (?, ?, 'factonio', ?, 'ws-seq', 'sess_seq', ?, ?, ?, ?)",
                (tid, title, status, json.dumps([skill]), created, created, body),
            )
            if meta is not None:
                conn.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                    " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (tid, created, created + 5, json.dumps(meta)),
                )
        conn.execute(
            "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
            ("t_u2_impl", "t_u2_diff"),
        )
        conn.execute(
            "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
            ("t_u2_impl", "t_u3_impl"),
        )
        conn.commit()


class TestPrePrSequentialUnitFolding(unittest.TestCase):
    """Pre-PR sequential Build cards must not fold into a parent Delivery Unit."""

    def test_backend_api_sequential_pre_pr_unit_does_not_supersede_parent_reject(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            _seed_sequential_cards(
                home / "kanban.db", time.time(), child_unit="merge-method-and-ask-defaults"
            )
            res = metrics.thread_cards(home / "kanban.db", workstream="ws-seq")
            self.assertEqual(res["counts"]["unresolved_attention"], 1)
            client = _client(_load_plugin_api("factonio_test_seq_folding_distinct"))
            r_cards = client.get("/api/plugins/factonio/cards?workstream=ws-seq")
            self.assertEqual(r_cards.status_code, 200, r_cards.text)
            self.assertEqual(r_cards.json()["counts"]["unresolved_attention"], 1)
            r_status = client.get("/api/plugins/factonio/status")
            self.assertEqual(r_status.status_code, 200, r_status.text)
            self.assertEqual(r_status.json()["counts"]["unresolved_attention"], 1)

    def test_backend_api_same_unit_retry_still_attaches_and_supersedes(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            _seed_sequential_cards(
                home / "kanban.db", time.time(), child_unit="registry-rulesets-and-clone-paths"
            )
            res = metrics.thread_cards(home / "kanban.db", workstream="ws-seq")
            self.assertEqual(res["counts"]["unresolved_attention"], 0)


if __name__ == "__main__":
    unittest.main()
