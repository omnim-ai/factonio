"""Read-only HTTP projections of recorded landings, gate checks and close and archive receipts."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import sqlite3
import sys
import time
import unittest.mock
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


def _api_client() -> TestClient:
    spec = importlib.util.spec_from_file_location("factonio_hist_repro_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py")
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
        """
    )
    return conn


def _insert_card(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    title: str,
    workstream: str,
    session_id: str,
    skill: str,
    created_at: float,
    status: str = "done",
    run_meta: dict[str, Any] | None = None,
    parents: tuple[str, ...] = (),
) -> None:
    conn.execute(
        """
        INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, started_at, completed_at, body)
        VALUES (?, ?, 'factonio', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (task_id, title, status, workstream, session_id, json.dumps([skill]), created_at, created_at, created_at + 1.0, ""),
    )
    if run_meta is not None:
        conn.execute(
            """
            INSERT INTO task_runs (task_id, started_at, ended_at, outcome, metadata, summary)
            VALUES (?, ?, ?, 'completed', ?, 'ok')
            """,
            (task_id, created_at, created_at + 1.0, json.dumps(run_meta)),
        )
    for pid in parents:
        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", (pid, task_id))


def _seed_historical_workstream(home: Path, workstream: str, session_id: str, pr_number: int) -> None:
    now = time.time() - 3600.0
    pr_url = f"https://github.com/omnim-ai/factonio/pull/{pr_number}"
    with contextlib.closing(_init_kanban_db(home / "kanban.db")) as conn:
        _insert_card(
            conn,
            task_id="t_hist_build",
            title=f"[implement] Historical PR #{pr_number}",
            workstream=workstream,
            session_id=session_id,
            skill="factonio:implement",
            created_at=now,
            status="done",
            run_meta={"published_pr": pr_url},
        )
        _insert_card(
            conn,
            task_id="t_hist_verify",
            title=f"[verify:diff] Historical PR #{pr_number}",
            workstream=workstream,
            session_id=session_id,
            skill="factonio:verify-diff",
            created_at=now + 10.0,
            status="blocked",
            run_meta={"published_pr": pr_url, "verdict": "reject"},
            parents=("t_hist_build",),
        )
        conn.commit()
    repos_path = home / "plugin-data" / "factonio" / "repos.json"
    repos_path.parent.mkdir(parents=True, exist_ok=True)
    repos_path.write_text(
        json.dumps({"repos": {"omnim-ai-factonio": {"repo": "omnim-ai/factonio", "forge": "github", "slug": "omnim-ai-factonio"}}}),
        encoding="utf-8",
    )


class TestHistoricalMergePrReadOnlyCompat(unittest.TestCase):
    WS = "omnim-ai-factonio-historical-203"
    SID = "sess_hist_203"

    def test_historical_merge_pr_settles_workstream_and_projects_governing_trail_read_only(self) -> None:
        from factonio import trail

        with isolated_hermes_home() as home:
            _seed_historical_workstream(home, self.WS, self.SID, 203)
            trail.log_decision("merge_pr", workstream=self.WS, repo_slug="omnim-ai-factonio", phase="merge",
                why="Merged PR #203 before Wave 1.", result="merged",
                evidence={
                    "pr_number": 203,
                    "repo": "omnim-ai/factonio",
                    "url": "https://github.com/omnim-ai/factonio/pull/203",
                    "repo_path": "/srv/private/checkout",
                },
            )
            from factonio import ledger
            self.assertEqual(trail.merged_prs_from_trail([self.WS]).get(self.WS, []), [])
            from tests._landing import landing
            landing(workstream=self.WS, repo_slug="omnim-ai/factonio", evidence={
                "change_id": 203, "repo": "omnim-ai/factonio", "url": "https://github.com/omnim-ai/factonio/pull/203",
                "repo_path": "/srv/private/checkout"})
            before_bytes = ledger.ledger_path().read_bytes()
            client = _api_client()
            from tests.test_watchdog_metrics_api import _cards
            from tests.test_tenant_first_cards_pagination import _summaries
            cards = _cards(workstream=self.WS)
            ws_meta = cards["workstreams"][self.WS]
            self.assertEqual(ws_meta["merged_prs"], [{"repo": "omnim-ai/factonio", "number": 203, "ts": unittest.mock.ANY}])
            gov_merge = [r for r in ws_meta["governing_trail"] if r["decision"] == "land_change"]
            self.assertEqual(len(gov_merge), 1, ws_meta["governing_trail"])
            self.assertEqual(
                gov_merge[0]["evidence"],
                {"change_id": 203, "repo": "omnim-ai/factonio", "url": "https://github.com/omnim-ai/factonio/pull/203"},
            )
            self.assertNotIn("/srv/private", json.dumps(cards))
            ws_summary = _summaries(self.SID)[self.WS]
            self.assertEqual(ws_summary["state"], "completed")
            self.assertEqual(ws_summary["unresolved_attention"], 0)
            self.assertTrue(ws_summary["units"][0]["merged"])

            status_resp = client.get("/api/plugins/factonio/status")
            self.assertEqual(status_resp.status_code, 200, status_resp.text)
            self.assertEqual(status_resp.json()["counts"]["unresolved_attention"], 0)
            self.assertEqual(ledger.ledger_path().read_bytes(), before_bytes, "reads must never mutate ledger.db")

    def test_change_gate_folds_under_key_signal_and_stays_in_all(self) -> None:
        from factonio import trail

        with isolated_hermes_home():
            trail.log_decision(
                "change_gate",
                workstream=self.WS,
                repo_slug="omnim-ai-factonio",
                phase="gate",
                actor="orchestrator",
                why="Routine gate check.",
                result="pass",
                evidence={"pr_number": 203, "head_sha": "a" * 40},
            )
            client = _api_client()

            self.assertEqual(trail.query_decisions(workstream=self.WS, signal="key"), [])
            row, = trail.query_decisions(workstream=self.WS, signal="all")
            self.assertEqual(row["decision"], "change_gate")
            response = client.get(f"/api/plugins/factonio/v2/trail?workstream={self.WS}&q=pr_gate")
            self.assertEqual(response.status_code, 200, response.text)
            item, = response.json()["items"]
            self.assertEqual((item["id"], item["code"], item["importance"]), (row["id"], "change_gate", "routine"))

    def test_close_and_archive_receipts_close_audit_escalations(self) -> None:
        from factonio.ledger import closures
        from tests._repo_fixtures import seed_review

        with isolated_hermes_home():
            client = _api_client()
            for change in (217, 218):
                seed_review(self.WS, {"code": f"t_esc_{change}", "behavior": f"t_b_{change}"},
                            repository="omnim-ai/factonio", head="b" * 40, change=change, unit=str(change),
                            verdicts={"code": "reject"})
            url = f"/api/plugins/factonio/trail/audit?workstream={self.WS}"
            self.assertEqual(client.get(url).json()["counts"]["unclosed_escalation"], 2)
            row = dict(repo_slug="omnim-ai-factonio", why="Partial close", phase="merge", result="refused",
                       evidence={"change_id": 217, "archived_card_ids": ["t_esc_217"], "change_ids": [217, 218]})
            closures.settle(closures.request(self.WS, "close_change", "owner"), row, "refused")
            self.assertEqual([r["card_id"] for r in client.get(url).json()["findings"]], ["t_esc_218"])
            closures.settle(closures.request(self.WS, "archive_workstream", "owner"),
                            dict(row, result="archived", why="Archived", evidence={"archived_card_ids": [], "change_ids": [218]}))
            audit_resp = client.get(f"/api/plugins/factonio/trail/audit?workstream={self.WS}")
            self.assertEqual(audit_resp.status_code, 200, audit_resp.text)
            self.assertTrue(audit_resp.json()["clean"], audit_resp.json()["findings"])

    def test_retired_pr_decisions_cannot_be_forged_or_superseded_via_http(self) -> None:
        from factonio import trail

        with isolated_hermes_home():
            hist = trail.log_decision(
                "merge_pr",
                workstream=self.WS,
                repo_slug="omnim-ai-factonio",
                phase="merge",
                why="Historical landing.",
                result="merged",
                evidence={"pr_number": 203},
            )
            client = _api_client()
            for name in ("merge_pr", "MERGE_PR", "publish_pr", "pr_gate", "restack_pr", "close_pr"):
                resp = client.post(
                    "/api/plugins/factonio/trail/decisions",
                    json={"decision": name, "phase": "merge", "why": "spoof", "result": "merged", "confirmed": True},
                )
                self.assertEqual(resp.status_code, 422, (name, resp.status_code, resp.text))
            sup_resp = client.post(
                "/api/plugins/factonio/trail/decisions",
                json={
                    "decision": "note",
                    "phase": "merge",
                    "why": "try to hide historical merge", "workstream": self.WS,
                    "supersedes_id": hist["id"],
                    "confirmed": True,
                },
            )
            self.assertEqual(sup_resp.status_code, 422, sup_resp.text)


if __name__ == "__main__":
    unittest.main()
