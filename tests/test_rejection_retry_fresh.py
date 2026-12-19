"""Issue #639 Unit 1 over HTTP: a rejection is retired only by a Build newer than its own governing round. After an
untargeted retry of the Unit finishes, a newer settled rejection on the same open Change and head (a new panel, a new
specialist roster) is the sole current actionable item, its Countersign pinned to that round; late results of the
round the retry superseded stay retired. `GET /v2/inbox`, item detail, `GET /status` attention and `GET
/v2/workstreams` list and detail agree throughout."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from typing import Any, Optional

from tests import test_v2_specialists as v2s
from tests._env import isolated_hermes_home
from tests.test_rejection_retry_repos import API, _needs, _register

WS, REPO, SLUG, UNIT = "omnim-ai-factonio-i583", "omnim-ai/factonio", "omnim-ai-factonio", "reuse-active-verify"
HEAD = "41500cd48d7bbe4c15e0ac74ea36bda1e61cd2a4"
TARGET = {"repo": REPO, "pr_number": 634, "head_sha": HEAD}
BUILD = f"## Factonio Build Card\n- Repository: `{REPO}`\n- Workstream: `{WS}`\n- Unit: `{UNIT}`\n- Default branch: `main`\n"


def _read(test: unittest.TestCase, client: Any, ws: str, kind: str, sign_kind: str
          ) -> tuple[Optional[dict[str, Any]], int]:
    """`_needs` after a fresh read (`memo.clear`), plus the item detail (`GET /v2/inbox/{item_id}`) serving the same
    lane and actions."""
    from factonio.projections import memo

    memo.clear()
    item, count = _needs(client, ws, kind, sign_kind)
    if item is not None:
        res = client.get(f"{API}/v2/inbox/{item['id']}")
        test.assertEqual(res.status_code, 200, res.text)
        served = res.json()["item"]
        test.assertEqual((served["lane"], served["needs_you"], served["actions"]),
                         (item["lane"], item["needs_you"], item["actions"]))
    return item, count


class TestFreshReviewRejection(unittest.TestCase):
    def test_a_newer_panel_after_a_finished_retry_is_the_sole_current_rejection(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli.kanban_db import SCHEMA_SQL

        from dashboard.plugin_api import router
        from factonio.trail import capture_gate_snapshot, log_decision

        app = FastAPI()
        app.include_router(router, prefix=API)
        with isolated_hermes_home() as home, closing(sqlite3.connect(home / "kanban.db")) as db, \
                TestClient(app) as client:
            db.executescript(SCHEMA_SQL)
            _register(home, REPO)

            def card(cid: str, body: str, phase: str, at: int, meta: Optional[dict[str, Any]]) -> None:
                status = "done" if meta else "running"
                db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at,started_at) "
                           "VALUES (?,?,?,'factonio',?,?,?,?,?)",
                           (cid, f"[{phase}] {cid}", body, status, WS, json.dumps([f"factonio:{phase}"]), at, at))
                db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                           "VALUES (?,'factonio',?,?,?,?,?)", (cid, "completed" if meta else status, at,
                           at + 5 if meta else None, "completed" if meta else None, json.dumps(meta) if meta else None))
                db.commit()

            def panel(panel_id: str, at: int, ids: dict[str, tuple[str, str]]) -> None:
                lanes = []
                for vendor, verdict in (("openai", "reject"), ("anthropic", "pass")):
                    code, behavior = ids[vendor]
                    lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
                    for lane, cid in (("code", code), ("behavior", behavior)):
                        body = (f"## Factonio {lane.title()} Check Card\n- Repository: `{REPO}`\n"
                                f"- Pull Request: `{REPO}#634`\n- Expected HEAD SHA: `{HEAD}`\n- Workstream: `{WS}`\n"
                                f"- Unit: `{UNIT}`\n- Verification panel: `{panel_id}` (rigor=`high`, "
                                f"vendor=`{vendor}`, model=`demo/model`)\n")
                        card(cid, body, f"verify-{lane}", at, {**TARGET, "verdict": verdict})
                log_decision("spawn_verify", workstream=WS, repo_slug=SLUG, result="spawned",
                             evidence={**TARGET, "unit": UNIT, "target_mode": "pr", "rigor": "high",
                                       "panel_id": panel_id, "panel_lanes": lanes, "vendors": ["openai", "anthropic"]})

            def read() -> tuple[Optional[dict[str, Any]], int]:
                return _read(self, client, WS, "review_rejection", "countersign")

            card("t_654ee448", BUILD, "build", 1797710271, TARGET)
            panel("vp_cef2ca580a", 1797713173, {"openai": ("t_1c90839f", "t_36ccb23a"),
                                                "anthropic": ("t_6f1ca6a9", "t_d1b12a8d")})
            capture_gate_snapshot({"ok": True, "repo": REPO, "head_sha": HEAD, "state": "OPEN", "base_branch": "main"},
                                  repo_slug=SLUG, forge="github", change_id=634)
            item, count = read()
            assert item is not None
            self.assertEqual((item["lane"], item["sign"]["enabled"], item["sign"]["pins"]["panel_id"], count),
                             ("needs_you", True, "vp_cef2ca580a", 1))
            old_pins = item["sign"]["pins"]

            card("t_30dd11d0", BUILD, "build", 1797713610, None)  # untargeted retry of the Unit: running
            item, count = read()
            assert item is not None
            self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], item["sign"]["pins"], count),
                             ("handled", False, False, old_pins, 0))
            db.execute("UPDATE tasks SET status='done' WHERE id='t_30dd11d0'")
            db.commit()
            self.assertEqual(read(), (None, 0))
            db.execute("UPDATE task_runs SET metadata=? WHERE task_id='t_d1b12a8d'",  # a late reject of the old panel
                       (json.dumps({**TARGET, "verdict": "reject"}),))
            db.commit()
            self.assertEqual(read(), (None, 0))

            fresh = {"openai": ("t_n1c90839", "t_n36ccb23"), "anthropic": ("t_n6f1ca6a", "t_nd1b12a8")}
            panel("vp_fresh123", 1797714000, fresh)  # a newer settled rejected panel at the same head
            item, count = read()
            assert item is not None
            pins = item["sign"]["pins"]
            self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count),
                             ("needs_you", True, True, 1))
            self.assertEqual((pins["panel_id"], pins["expected_head_sha"], pins["change_id"]),
                             ("vp_fresh123", HEAD, 634))
            self.assertTrue(set(pins["verify_card_ids"]) <= {c for pair in fresh.values() for c in pair})

            card("t_r3", BUILD, "build", 1797714100, None)  # the next retry retires the fresh rejection in turn
            item, count = read()
            assert item is not None
            self.assertEqual((item["lane"], item["sign"]["enabled"], item["sign"]["pins"], count),
                             ("handled", False, pins, 0))


class TestFreshSpecialistRejection(v2s._Home):
    def test_a_newer_roster_after_a_finished_retry_is_the_sole_current_rejection(self):
        from tests import test_land_gate_wiring as lg
        from factonio.metrics.workstream_summary.core import ts_seconds

        unit = "u-specialist"
        stamp = f"## Factonio Build Card\n- Repository: `{lg.REPO}`\n- Workstream: `{v2s.WS}`\n- Unit: `{unit}`\n"
        db = self.home / "kanban.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE tasks SET body=? WHERE id='t_b21'", (stamp,))
            conn.commit()

        def read() -> tuple[Optional[dict[str, Any]], int, dict[str, Any]]:
            item, count = _read(self, self._client(), v2s.WS, "specialist_rejection", "countersign_specialists")
            detail = self._client().get(f"{API}/v2/workstreams/{v2s.WS}").json()
            [unit] = [u for u in detail["units"] if u["key"] == "pr:acme/sample#21"]
            return item, count, unit["specialist_review"]

        lg._finish(lg._round(v2s.POLICY)["sdk"], "reject", "sdk")
        item, count, first = read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], count), ("needs_you", True, 1))
        rounded = ts_seconds(lg._trail_rows("spawn_verify")[0]["ts"])
        assert rounded is not None
        v2s.fx._fixtures()[1]._insert_cards(db, v2s.WS, [{"id": "t_retry", "title": "[build] retry", "status": "running",
                                                          "skill": "factonio:build", "offset": 0, "body": stamp}])
        with closing(sqlite3.connect(db)) as conn:  # created just after the roster round
            conn.execute("UPDATE tasks SET created_at=? WHERE id='t_retry'", (rounded + 0.001,))
            conn.commit()
        item, count, _ = read()
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("handled", False, False, 0))
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE tasks SET status='done' WHERE id='t_retry'")
            conn.commit()
        item, count, previous = read()
        self.assertEqual((item, count, previous["round"]["id"]), (None, 0, first["round"]["id"]))
        self.assertNotIn("countersign_specialists", [a["kind"] for a in previous["actions"]])

        lg._finish(lg._round(v2s.POLICY)["sdk"], "reject", "sdk")  # a newer roster at the same Change and head
        item, count, review = read()
        assert item is not None
        self.assertNotEqual(review["round"]["id"], previous["round"]["id"])
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("needs_you", True, True, 1))
        self.assertEqual((item["sign"]["pins"]["expected_head_sha"], item["sign"]["pins"]["specialist_reviewer_ids"]),
                         (lg.SHA, ["sdk"]))
        self.assertEqual([a["enabled"] for a in review["actions"] if a["kind"] == "countersign_specialists"], [True])


if __name__ == "__main__":
    unittest.main()
