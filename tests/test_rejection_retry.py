"""Issue #639: a stamped, untargeted retry must retire its rejected PR panel."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from typing import Any

from tests._env import isolated_hermes_home


class TestRejectionRetry(unittest.TestCase):
    def test_running_unseeded_retry_after_split_panel(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli.kanban_db import SCHEMA_SQL

        from dashboard.plugin_api import router
        from factonio.repos import add_repo
        from factonio.trail import capture_gate_snapshot, log_decision

        ws, repo, slug = "omnim-ai-factonio-i583", "omnim-ai/factonio", "omnim-ai-factonio"
        unit, panel = "reuse-active-verify", "vp_cef2ca580a"
        head = "41500cd48d7bbe4c15e0ac74ea36bda1e61cd2a4"
        target = {"repo": repo, "pr_number": 634, "head_sha": head}
        stamp = f"- Workstream: `{ws}`\n- Unit: `{unit}`\n"
        build = f"## Factonio Build Card\n- Repository: `{repo}`\n{stamp}- Default branch: `main`\n"
        spawn: dict[str, Any] = {"unit": unit, "base_branch": "main", "parents": [], "seed_branch": None, "branch_seeded": False}
        api = "/api/plugins/factonio"
        app = FastAPI()
        app.include_router(router, prefix=api)
        with isolated_hermes_home() as home, closing(sqlite3.connect(home / "kanban.db")) as db, TestClient(app) as client:
            db.executescript(SCHEMA_SQL)
            local = home / "checkout"
            (local / ".git").mkdir(parents=True)
            add_repo(repo, local_path=str(local), clone=False, inspect_remote=False, max_retries=5)

            def card(cid: str, title: str, body: str, phase: str, at: int, meta: dict[str, Any] | None) -> None:
                status = "done" if meta else "running"
                db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at,started_at) "
                           "VALUES (?,?,?,'factonio',?,?,?,?,?)",
                           (cid, title, body, status, ws, json.dumps([f"factonio:{phase}"]), at, at))
                db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                           "VALUES (?,'factonio',?,?,?,?,?)", (cid, "completed" if meta else status, at,
                           at + 5 if meta else None, "completed" if meta else None, json.dumps(meta) if meta else None))
                db.commit()

            def record(name: str, evidence: dict[str, Any], cid: str | None = None) -> None:
                log_decision(name, workstream=ws, repo_slug=slug, card_id=cid, result="spawned", evidence=evidence)

            card("t_654ee448", "[build] Reuse active Verify", build, "build", 1797710271, target)
            record("spawn_build", spawn, "t_654ee448")
            lanes = []
            for vendor, verdict, code, behavior in (("openai", "reject", "t_1c90839f", "t_36ccb23a"),
                                                     ("anthropic", "pass", "t_6f1ca6a9", "t_d1b12a8d")):
                lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
                for lane, cid in (("code", code), ("behavior", behavior)):
                    body = (f"## Factonio {lane.title()} Check Card\n- Repository: `{repo}`\n"
                            f"- Pull Request: `{repo}#634`\n- Expected HEAD SHA: `{head}`\n{stamp}"
                            f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`demo/model`)\n")
                    card(cid, f"[verify:{lane}] {repo}#634 [panel:{vendor}]", body, f"verify-{lane}",
                         1797713173, {**target, "verdict": verdict})
            from tests._repo_fixtures import seed_check, seed_review
            for lane in lanes:
                lane.update(code_model={}, behavior_model={})
            seed_review(ws, {"code": "t_1c90839f", "behavior": "t_36ccb23a"}, repository=repo, unit=unit, head=head,
                        change=634, rigor="high", panel_id=panel, vendors=["openai", "anthropic"], panel_lanes=lanes)
            for lane in lanes:
                for kind in ("code", "behavior"):
                    seed_check(ws, lane[f"verify_{kind}_task_id"], "reject" if lane["vendor"] == "openai" else "pass")
            capture_gate_snapshot({"ok": True, "repo": repo, "head_sha": head, "state": "OPEN", "base_branch": "main"},
                                  repo_slug=slug, forge="github", change_id=634)

            def rejection() -> tuple[dict[str, Any], dict[str, Any]]:
                from tests.test_rejection_retry_repos import _needs
                from factonio import ledger
                item, _ = _needs(client, ws, "decision", "accept_review")
                assert item
                sign = item["sign"]
                asked = next(e for e in ledger.read(ws) if e.id == sign["pins"]["question"])
                self.assertEqual(asked.data["facts"]["review"]["panel_id"], panel)
                return item, sign

            item, sign = rejection()
            self.assertEqual((item["lane"], sign["enabled"]), ("needs_you", True))
            detail = client.get(f"{api}/v2/workstreams/{ws}").json()
            self.assertEqual(detail["units"][0]["panel"]["dissent_lead"], "openai reject vs anthropic pass")
            card("t_30dd11d0", "[build] Retry: fix panel findings on PR #634 (#583)", build, "build", 1797713610, None)
            record("spawn_build", spawn, "t_30dd11d0")
            item, sign = rejection()
            self.assertEqual((item["lane"], item["needs_you"], sign["enabled"]), ("handled", False, False))
            self.assertIn("Retry", sign["disabled_reason"])
            self.assertIn(sign["disabled_reason"], item["lane_reason"])


if __name__ == "__main__":
    unittest.main()
