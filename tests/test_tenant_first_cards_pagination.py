"""Regression repro for flat cross-tenant LIMIT 100 session pagination truncation on GET /cards.

Reproduces the observed bug on a >100-card multi-workstream session and a >100-card single-tenant
workstream through the public FastAPI HTTP surface:
  1. Older workstreams outside the newest 100 cross-tenant cards vanish from the session.
  2. A completed 2-unit workstream whose earlier PR unit + [define] fall past rank 100 gets clipped
     to 1 visible PR unit against planned_units=2 (producing false 1/2 units / Waiting demotion).
  3. A single-tenant GET /cards?tenant=<t>&session_id=<sid> clips large (>100-card) workstreams.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))


def _api_client() -> TestClient:
    spec = importlib.util.spec_from_file_location("factonio_repro_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/factonio")
    return TestClient(app)


def _init_kanban_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            assignee TEXT,
            status TEXT NOT NULL DEFAULT 'ready',
            tenant TEXT,
            session_id TEXT,
            skills TEXT,
            model_override TEXT,
            provider_override TEXT,
            block_kind TEXT,
            created_at REAL,
            started_at REAL,
            completed_at REAL,
            result TEXT,
            body TEXT,
            last_failure_error TEXT
        );
        CREATE TABLE IF NOT EXISTS task_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            started_at REAL,
            ended_at REAL,
            outcome TEXT,
            metadata TEXT,
            summary TEXT,
            error TEXT
        );
        CREATE TABLE IF NOT EXISTS task_links (
            parent_id TEXT NOT NULL,
            child_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS kanban_notify_subs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id TEXT NOT NULL,
            platform TEXT,
            chat_id TEXT,
            thread_id TEXT,
            notifier_profile TEXT,
            delivery_mode TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_tenant ON tasks(tenant);
        CREATE INDEX IF NOT EXISTS idx_tasks_session_id ON tasks(session_id);
        """
    )
    return conn


def _insert_card(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    title: str,
    tenant: str,
    session_id: str,
    skill: str,
    created_at: float,
    status: str = "done",
    body: str = "",
    run_meta: dict[str, Any] | None = None,
    parents: tuple[str, ...] = (),
) -> None:
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, started_at, "
        "completed_at, body) VALUES (?, ?, 'factonio', ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            task_id,
            title,
            status,
            tenant,
            session_id,
            json.dumps([skill]),
            created_at,
            created_at + 1.0,
            created_at + 5.0 if status == "done" else None,
            body,
        ),
    )
    if run_meta is not None:
        conn.execute(
            "INSERT INTO task_runs (task_id, started_at, ended_at, outcome, metadata) VALUES (?, ?, ?, 'completed', ?)",
            (task_id, created_at + 1.0, created_at + 5.0, json.dumps(run_meta)),
        )
    for parent_id in parents:
        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (parent_id, task_id))


def _record_merged_pr(tenant: str, pr_number: int) -> None:
    from factonio import trail

    trail.log_decision(
        "merge_pr",
        tenant=tenant,
        repo_slug="omnim-ai-factonio",
        phase="merge",
        card_id=f"t_merge_{pr_number}",
        actor="orchestrator",
        why=f"Merged PR #{pr_number}",
        evidence={
            "repo": "omnim-ai/factonio",
            "pr_number": pr_number,
            "url": f"https://github.com/omnim-ai/factonio/pull/{pr_number}",
        },
        result="merged",
    )


class TestTenantFirstCardsPaginationRepro(unittest.TestCase):
    def test_multi_workstream_over_100_cards_preserves_all_workstreams_and_units(self) -> None:
        session_id = "sess_pagination_repro"
        vanished_tenant = "omnim-ai-factonio-older-vanished"
        two_unit_tenant = "omnim-ai-factonio-collapsed-two-units"
        newest_tenant = "omnim-ai-factonio-newest-active"
        base_ts = time.time() - 10_000.0

        with isolated_hermes_home() as home:
            db_path = home / "kanban.db"
            with contextlib.closing(_init_kanban_db(db_path)) as conn:
                # 1) Older completed workstream (45 cards, ranks #135..#91 -> completely outside top 100).
                for i in range(45):
                    _insert_card(
                        conn,
                        task_id=f"t_old_{i:03d}",
                        title=f"[build] Older unit card {i}",
                        tenant=vanished_tenant,
                        session_id=session_id,
                        skill="factonio:build",
                        created_at=base_ts + i,
                        body=f"- Repository: `omnim-ai/factonio`\n- Unit: `old-u`\nPR #101",
                        run_meta={"published_pr": "https://github.com/omnim-ai/factonio/pull/101"},
                    )

                # 2) Two-unit completed workstream: [define] (planned_units=2) + PR #176 (ranks outside top 100)
                #    and PR #177 (6 newest cards inside top 100).
                _insert_card(
                    conn,
                    task_id="t_two_define",
                    title="[define] Show Workstream Status in Collapsed Sidebar",
                    tenant=two_unit_tenant,
                    session_id=session_id,
                    skill="factonio:define",
                    created_at=base_ts + 50,
                    body="- Repository: `omnim-ai/factonio`\n- Mode: `feature`",
                    run_meta={"phase": "define", "planned_units": 2},
                )
                for i in range(18):
                    is_verify = i % 3 != 0
                    _insert_card(
                        conn,
                        task_id=f"t_176_{i:02d}",
                        title=f"[{'verify:code' if is_verify else 'build'}] PR #176 card {i}",
                        tenant=two_unit_tenant,
                        session_id=session_id,
                        skill="factonio:verify-code" if is_verify else "factonio:build",
                        created_at=base_ts + 60 + i,
                        body="- Repository: `omnim-ai/factonio`\n- Unit: `planned-units-backend`\n",
                        run_meta={
                            "published_pr": "https://github.com/omnim-ai/factonio/pull/176",
                            **({"verdict": "pass"} if is_verify else {}),
                        },
                    )
                for i in range(6):
                    is_verify = i % 2 == 1
                    _insert_card(
                        conn,
                        task_id=f"t_177_{i:02d}",
                        title=f"[{'verify:code' if is_verify else 'build'}] PR #177 card {i}",
                        tenant=two_unit_tenant,
                        session_id=session_id,
                        skill="factonio:verify-code" if is_verify else "factonio:build",
                        created_at=base_ts + 500 + i,
                        body="- Repository: `omnim-ai/factonio`\n- Unit: `sidebar-collapsed-workstream-ui`\n",
                        run_meta={
                            "published_pr": "https://github.com/omnim-ai/factonio/pull/177",
                            **({"verdict": "pass"} if is_verify else {}),
                        },
                    )

                # 3) Newest workstream (95 cards) pushes t_old_* and t_two_define/t_176_* past rank 100.
                for i in range(95):
                    _insert_card(
                        conn,
                        task_id=f"t_new_{i:03d}",
                        title=f"[build] Newest workstream card {i}",
                        tenant=newest_tenant,
                        session_id=session_id,
                        skill="factonio:build",
                        created_at=base_ts + 600 + i,
                        status="running" if i == 94 else "done",
                        body="- Repository: `omnim-ai/factonio`\n- Unit: `newest-u`\n",
                        run_meta={"published_pr": "https://github.com/omnim-ai/factonio/pull/210"},
                    )
                conn.commit()

            _record_merged_pr(vanished_tenant, 101)
            _record_merged_pr(two_unit_tenant, 176)
            _record_merged_pr(two_unit_tenant, 177)

            client = _api_client()

            # Legacy GET /cards?session_id=<sid> must not drop older workstreams or clip PR #176.
            legacy = client.get(f"/api/plugins/factonio/cards?session_id={session_id}")
            self.assertEqual(legacy.status_code, 200, legacy.text)
            legacy_body = legacy.json()
            self.assertIn(vanished_tenant, legacy_body["workstreams"])
            self.assertIn(two_unit_tenant, legacy_body["workstreams"])
            two_unit_prs = {
                c["pr"]["number"]
                for c in legacy_body["cards"]
                if c.get("tenant") == two_unit_tenant and isinstance(c.get("pr"), dict)
            }
            self.assertEqual(two_unit_prs, {176, 177})

            # Tier-1 lightweight summary GET /workstreams?session_id=<sid> must expose all 3 workstreams
            # accurately with zero raw cards[] / mechanical_verifications payloads.
            summary = client.get(f"/api/plugins/factonio/workstreams?session_id={session_id}")
            self.assertEqual(summary.status_code, 200, summary.text)
            summary_body = summary.json()
            self.assertNotIn("cards", summary_body)
            by_tenant = {w["tenant"]: w for w in summary_body["workstreams"]}
            self.assertEqual(set(by_tenant), {vanished_tenant, two_unit_tenant, newest_tenant})
            two = by_tenant[two_unit_tenant]
            self.assertNotIn("mechanical_verifications", two)
            self.assertEqual(two["planned_units"], 2)
            self.assertTrue(two["closed"])
            self.assertEqual(two["state"], "completed")
            self.assertEqual(len(two["units"]), 2)
            self.assertTrue(all(u["merged"] and u["is_complete"] for u in two["units"]))

    def test_single_tenant_detail_fetch_returns_over_100_cards_unclipped(self) -> None:
        session_id = "sess_large_single"
        tenant = "omnim-ai-factonio-large-single"
        base_ts = time.time() - 5_000.0

        with isolated_hermes_home() as home:
            db_path = home / "kanban.db"
            with contextlib.closing(_init_kanban_db(db_path)) as conn:
                for i in range(128):
                    _insert_card(
                        conn,
                        task_id=f"t_big_{i:03d}",
                        title=f"[build] Card {i}",
                        tenant=tenant,
                        session_id=session_id,
                        skill="factonio:build",
                        created_at=base_ts + i,
                        body="- Repository: `omnim-ai/factonio`\n- Unit: `big-u`\n",
                    )
                conn.commit()

            client = _api_client()
            resp = client.get(f"/api/plugins/factonio/cards?tenant={tenant}&session_id={session_id}")
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(len(body["cards"]), 128)


if __name__ == "__main__":
    unittest.main()
