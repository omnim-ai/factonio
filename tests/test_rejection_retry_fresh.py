"""Issue #639 Unit 1 over HTTP: a rejection is retired only by a Build newer than its own governing round. After an
untargeted retry of the Unit finishes, a newer settled rejection on the same open Change and head (a new panel, a new
specialist roster) is the sole current actionable item, its Countersign pinned to that round; late results of the
round the retry superseded stay retired. `GET /v2/inbox`, item detail, `GET /status` attention and `GET
/v2/workstreams` list and detail agree throughout. Cards carry the whole-second ``created_at`` Kanban stores; a
same-second tie is decided by board insertion order, never by a sub-second clock."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import ExitStack, closing
from typing import Any, Optional

from tests import test_v2_specialists as v2s
from tests._env import isolated_hermes_home
from tests.test_rejection_retry_repos import API, _needs, _register

WS, REPO, SLUG, UNIT = "omnim-ai-factonio-i583", "omnim-ai/factonio", "omnim-ai-factonio", "reuse-active-verify"
HEAD = "41500cd48d7bbe4c15e0ac74ea36bda1e61cd2a4"
TARGET = {"repo": REPO, "pr_number": 634, "head_sha": HEAD}
BUILD = f"## Factonio Build Card\n- Repository: `{REPO}`\n- Workstream: `{WS}`\n- Unit: `{UNIT}`\n- Default branch: `main`\n"


STATES = (("todo", True), ("ready", True), ("running", True), ("done", False), ("blocked", False))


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


class _PanelBoard(unittest.TestCase):
    """A registered ``omnim-ai/factonio`` with Change #634 open at `HEAD`: Cards are inserted with integer seconds
    and board order (rowid), as `hermes_cli.kanban_db.create_task` stores them."""

    def setUp(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli.kanban_db import SCHEMA_SQL

        from dashboard.plugin_api import router

        app = FastAPI()
        app.include_router(router, prefix=API)
        with ExitStack() as stack:
            home = stack.enter_context(isolated_hermes_home())
            self.db = stack.enter_context(closing(sqlite3.connect(home / "kanban.db")))
            self.client = stack.enter_context(TestClient(app))
            self.addCleanup(stack.pop_all().close)
        self.db.executescript(SCHEMA_SQL)
        _register(home, REPO)

    def card(self, cid: str, body: str, phase: str, at: int, meta: Optional[dict[str, Any]]) -> None:
        status = "done" if meta else "running"
        self.db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at,started_at) "
                        "VALUES (?,?,?,'factonio',?,?,?,?,?)",
                        (cid, f"[{phase}] {cid}", body, status, WS, json.dumps([f"factonio:{phase}"]), at, at))
        self.db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                        "VALUES (?,'factonio',?,?,?,?,?)", (cid, "completed" if meta else status, at,
                        at + 5 if meta else None, "completed" if meta else None, json.dumps(meta) if meta else None))
        self.db.commit()

    def panel(self, panel_id: str, at: int, ids: dict[str, tuple[str, str]]) -> None:
        from factonio.trail import log_decision

        lanes = []
        for vendor, verdict in (("openai", "reject"), ("anthropic", "pass")):
            code, behavior = ids[vendor]
            lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
            for lane, cid in (("code", code), ("behavior", behavior)):
                body = (f"## Factonio {lane.title()} Check Card\n- Repository: `{REPO}`\n"
                        f"- Pull Request: `{REPO}#634`\n- Expected HEAD SHA: `{HEAD}`\n- Workstream: `{WS}`\n"
                        f"- Unit: `{UNIT}`\n- Verification panel: `{panel_id}` (rigor=`high`, "
                        f"vendor=`{vendor}`, model=`demo/model`)\n")
                self.card(cid, body, f"verify-{lane}", at, {**TARGET, "verdict": verdict})
        log_decision("spawn_verify", workstream=WS, repo_slug=SLUG, result="spawned",
                     evidence={**TARGET, "unit": UNIT, "target_mode": "pr", "rigor": "high",
                               "panel_id": panel_id, "panel_lanes": lanes, "vendors": ["openai", "anthropic"]})

    def gate(self) -> None:
        from factonio.trail import capture_gate_snapshot

        capture_gate_snapshot({"ok": True, "repo": REPO, "head_sha": HEAD, "state": "OPEN", "base_branch": "main"},
                              repo_slug=SLUG, forge="github", change_id=634)

    def status(self, cid: str, status: str) -> None:
        self.db.execute("UPDATE tasks SET status=? WHERE id=?", (status, cid))
        self.db.commit()

    def read(self) -> tuple[Optional[dict[str, Any]], int]:
        return _read(self, self.client, WS, "review_rejection", "countersign")


FIRST = {"openai": ("t_1c90839f", "t_36ccb23a"), "anthropic": ("t_6f1ca6a9", "t_d1b12a8d")}


class TestFreshReviewRejection(_PanelBoard):
    def test_a_newer_panel_after_a_finished_retry_is_the_sole_current_rejection(self):
        self.card("t_654ee448", BUILD, "build", 1797710271, TARGET)
        self.panel("vp_cef2ca580a", 1797713173, FIRST)
        self.gate()
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], item["sign"]["pins"]["panel_id"], count),
                         ("needs_you", True, "vp_cef2ca580a", 1))
        old_pins = item["sign"]["pins"]

        self.card("t_30dd11d0", BUILD, "build", 1797713610, None)  # untargeted retry of the Unit: running
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], item["sign"]["pins"], count),
                         ("handled", False, False, old_pins, 0))
        self.status("t_30dd11d0", "done")
        self.assertEqual(self.read(), (None, 0))
        self.db.execute("UPDATE task_runs SET metadata=? WHERE task_id='t_d1b12a8d'",  # a late reject of the old panel
                        (json.dumps({**TARGET, "verdict": "reject"}),))
        self.db.commit()
        self.assertEqual(self.read(), (None, 0))

        fresh = {"openai": ("t_n1c90839", "t_n36ccb23"), "anthropic": ("t_n6f1ca6a", "t_nd1b12a8")}
        self.panel("vp_fresh123", 1797714000, fresh)  # a newer settled rejected panel at the same head
        item, count = self.read()
        assert item is not None
        pins = item["sign"]["pins"]
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count),
                         ("needs_you", True, True, 1))
        self.assertEqual((pins["panel_id"], pins["expected_head_sha"], pins["change_id"]),
                         ("vp_fresh123", HEAD, 634))
        self.assertTrue(set(pins["verify_card_ids"]) <= {c for pair in fresh.values() for c in pair})

        self.card("t_r3", BUILD, "build", 1797714100, None)  # the next retry retires the fresh rejection in turn
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], item["sign"]["pins"], count),
                         ("handled", False, pins, 0))


class TestSameSecondReviewRejection(_PanelBoard):
    """The untargeted retry shares the panel's whole second; only board insertion order separates them."""

    def _board(self, retry_first: bool) -> None:
        self.card("t_654ee448", BUILD, "build", 1797710271, TARGET)
        if retry_first:
            self.card("t_retry", BUILD, "build", 1797713173, None)
        self.panel("vp_cef2ca580a", 1797713173, FIRST)
        if not retry_first:
            self.card("t_retry", BUILD, "build", 1797713173, None)
        self.gate()
        rows = self.db.execute("SELECT id, created_at FROM tasks ORDER BY rowid").fetchall()
        self.assertEqual({at for cid, at in rows if cid != "t_654ee448"}, {1797713173})

    def test_a_retry_inserted_after_the_panel_retires_it_in_every_state(self):
        self._board(retry_first=False)
        for status, pending in STATES:
            with self.subTest(status):
                self.status("t_retry", status)
                item, count = self.read()
                if not pending:
                    self.assertEqual((item, count), (None, 0))
                    continue
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count),
                                 ("handled", False, False, 0))

    def test_a_build_inserted_before_the_panel_never_retires_it(self):
        self._board(retry_first=True)
        for status, _ in STATES:
            with self.subTest(status):
                self.status("t_retry", status)
                item, count = self.read()
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"],
                                  item["sign"]["pins"]["panel_id"], count), ("needs_you", True, True, "vp_cef2ca580a", 1))


SPECIALIST_UNIT = "u-specialist"


class _SpecialistBoard(v2s._Home):
    """`v2s._Home` with its Build of Change #21 stamped for ``u-specialist``; every Card comes from
    `hermes_cli.kanban_db.create_task` (whole-second ``created_at``, board order by rowid)."""

    def setUp(self) -> None:
        from tests import test_land_gate_wiring as lg

        super().setUp()
        self.stamp = (f"## Factonio Build Card\n- Repository: `{lg.REPO}`\n- Workstream: `{v2s.WS}`\n"
                      f"- Unit: `{SPECIALIST_UNIT}`\n")
        self.db = self.home / "kanban.db"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE tasks SET body=? WHERE id='t_b21'", (self.stamp,))
            conn.commit()

    def retry(self) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return kb.create_task(conn, title="[build] retry", body=self.stamp, assignee="factonio", tenant=v2s.WS,
                                  skills=["factonio:build"])

    def status(self, cid: str, status: str) -> None:
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, cid))
            conn.commit()

    def read(self) -> tuple[Optional[dict[str, Any]], int, dict[str, Any]]:
        item, count = _read(self, self._client(), v2s.WS, "specialist_rejection", "countersign_specialists")
        detail = self._client().get(f"{API}/v2/workstreams/{v2s.WS}").json()
        [unit] = [u for u in detail["units"] if u["key"] == "pr:acme/sample#21"]
        return item, count, unit["specialist_review"]


class TestFreshSpecialistRejection(_SpecialistBoard):
    def test_a_newer_roster_after_a_finished_retry_is_the_sole_current_rejection(self):
        from tests import test_land_gate_wiring as lg

        lg._finish(lg._round(v2s.POLICY)["sdk"], "reject", "sdk")
        item, count, first = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], count), ("needs_you", True, 1))
        retry = self.retry()
        item, count, _ = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("handled", False, False, 0))
        self.status(retry, "done")
        item, count, previous = self.read()
        self.assertEqual((item, count, previous["round"]["id"]), (None, 0, first["round"]["id"]))
        self.assertNotIn("countersign_specialists", [a["kind"] for a in previous["actions"]])

        lg._finish(lg._round(v2s.POLICY)["sdk"], "reject", "sdk")  # a newer roster at the same Change and head
        item, count, review = self.read()
        assert item is not None
        self.assertNotEqual(review["round"]["id"], previous["round"]["id"])
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("needs_you", True, True, 1))
        self.assertEqual((item["sign"]["pins"]["expected_head_sha"], item["sign"]["pins"]["specialist_reviewer_ids"]),
                         (lg.SHA, ["sdk"]))
        self.assertEqual([a["enabled"] for a in review["actions"] if a["kind"] == "countersign_specialists"], [True])


class TestSameSecondSpecialistRejection(_SpecialistBoard):
    """The retry and the roster's specialist Cards are created in one whole second (the Kanban clock is held there);
    only board insertion order separates them."""

    def _board(self, retry_first: bool) -> str:
        import time
        from unittest import mock

        from tests import test_land_gate_wiring as lg

        second = float(int(time.time()))
        with mock.patch("hermes_cli.kanban_db.time.time", return_value=second + 0.5):
            retry = self.retry() if retry_first else ""
            cards = lg._round(v2s.POLICY)
            retry = retry or self.retry()
        lg._finish(cards["sdk"], "reject", "sdk")
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("SELECT id, created_at FROM tasks WHERE id != 't_b21' ORDER BY rowid").fetchall()
        self.assertEqual(({at for _, at in rows}, [cid for cid, _ in rows].index(retry)),
                         ({int(second)}, 0 if retry_first else len(rows) - 1))
        return retry

    def test_a_retry_inserted_after_the_roster_retires_it_in_every_state(self):
        retry = self._board(retry_first=False)
        for status, pending in STATES:
            with self.subTest(status):
                self.status(retry, status)
                item, count, review = self.read()
                signs = [a["enabled"] for a in review["actions"] if a["kind"] == "countersign_specialists"]
                if not pending:
                    self.assertEqual((item, count, signs), (None, 0, []))
                    continue
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count, signs),
                                 ("handled", False, False, 0, [False]))

    def test_a_build_inserted_before_the_roster_never_retires_it(self):
        retry = self._board(retry_first=True)
        for status, _ in STATES:
            with self.subTest(status):
                self.status(retry, status)
                item, count, review = self.read()
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count),
                                 ("needs_you", True, True, 1))
                self.assertEqual([a["enabled"] for a in review["actions"]
                                  if a["kind"] == "countersign_specialists"], [True])


if __name__ == "__main__":
    unittest.main()
