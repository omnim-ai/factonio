"""Issue #639 Unit 1 over HTTP: a rejection is retired only by a Build newer than its own governing round. After an
untargeted retry of the Unit finishes, a newer settled rejection on the same open Change and head (a new panel, a new
specialist roster) is the sole current actionable item, its Countersign pinned to that round; late results of the
round the retry superseded stay retired. `GET /v2/inbox`, item detail, `GET /status` attention and `GET
/v2/workstreams` list and detail agree throughout. Cards carry the whole-second ``created_at`` Kanban stores; a
same-second tie is decided by board insertion order, never by a sub-second clock."""

from __future__ import annotations

import json
import sqlite3
import time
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
        from factonio import ledger
        pins = item["sign"]["pins"]
        asked = next(e for e in ledger.read(ws) if e.id == pins["question"])
        test.assertEqual(asked.data["digest"], pins["digest"])
        item["facts"] = asked.data["facts"]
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
        if phase == "build":
            from tests._repo_fixtures import seed_build
            from factonio.verification.panel import parse_unit_slug
            seq = self.db.execute("SELECT rowid FROM tasks WHERE id=?", (cid,)).fetchone()[0]
            seed_build(WS, cid, parse_unit_slug(body), repository=REPO, created=at, seq=seq, handoff=meta)

    def panel(self, panel_id: str, at: int, ids: dict[str, tuple[str, str]], unit: str = UNIT, number: int = 634,
              findings: dict[str, list[dict[str, Any]]] | None = None) -> None:
        from factonio.trail import log_decision

        target = {**TARGET, "pr_number": number}
        lanes = []
        for vendor, verdict in (("openai", "reject"), ("anthropic", "pass")):
            code, behavior = ids[vendor]
            lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
            for lane, cid in (("code", code), ("behavior", behavior)):
                body = (f"## Factonio {lane.title()} Check Card\n- Repository: `{REPO}`\n"
                        f"- Pull Request: `{REPO}#{number}`\n- Expected HEAD SHA: `{HEAD}`\n- Workstream: `{WS}`\n"
                        f"- Unit: `{unit}`\n- Verification panel: `{panel_id}` (rigor=`high`, "
                        f"vendor=`{vendor}`, model=`demo/model`)\n")
                self.card(cid, body, f"verify-{lane}", at, {**target, "verdict": verdict})
        from tests._repo_fixtures import seed_review
        for lane in lanes:
            seed_models = {"model": "demo/model"}
            lane.update(code_model=seed_models, behavior_model=seed_models)
        seed_review(WS, {"code": ids["openai"][0], "behavior": ids["openai"][1]}, repository=REPO, head=HEAD,
                    change=number, unit=unit, rigor="high", panel_id=panel_id, panel_lanes=lanes, vendors=list(ids))
        from tests._repo_fixtures import seed_check
        for vendor, pair in ids.items():
            for cid in pair:
                seed_check(WS, cid, "reject" if vendor == "openai" else "pass", findings=(findings or {}).get(cid))
        log_decision("spawn_verify", workstream=WS, repo_slug=SLUG, result="spawned",
                     evidence={**target, "reviewed_base_branch": "main", "unit": unit, "target_mode": "pr", "rigor": "high",
                               "panel_id": panel_id, "panel_lanes": lanes, "vendors": ["openai", "anthropic"]})

    def gate(self, number: int = 634) -> None:
        from factonio.trail import capture_gate_snapshot

        capture_gate_snapshot({"ok": True, "repo": REPO, "head_sha": HEAD, "state": "OPEN", "base_branch": "main"},
                              repo_slug=SLUG, forge="github", change_id=number)

    def status(self, cid: str, status: str) -> None:
        self.db.execute("UPDATE tasks SET status=? WHERE id=?", (status, cid))
        self.db.commit()

    def read(self) -> tuple[Optional[dict[str, Any]], int]:
        return _read(self, self.client, WS, "decision", "accept_review")


FIRST = {"openai": ("t_1c90839f", "t_36ccb23a"), "anthropic": ("t_6f1ca6a9", "t_d1b12a8d")}


class TestFreshReviewRejection(_PanelBoard):
    def test_a_newer_panel_after_a_finished_retry_is_the_sole_current_rejection(self):
        self.card("t_654ee448", BUILD, "build", 1797710271, TARGET)
        self.panel("vp_cef2ca580a", 1797713173, FIRST)
        self.gate()
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], item["facts"]["review"]["panel_id"], count),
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
        evidence = item["facts"]["review"]
        self.assertEqual((evidence["panel_id"], evidence["head_sha"], item["facts"]["change_id"]),
                         ("vp_fresh123", HEAD, 634))
        self.assertTrue(set(evidence["verdicts"]) <= {c for pair in fresh.values() for c in pair})

        self.card("t_r3", BUILD, "build", 1797714100, None)  # the next retry retires the fresh rejection in turn
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], item["sign"]["pins"], count),
                         ("handled", False, pins, 0))


def _stamp(unit: str, branch: Optional[str] = None) -> str:
    """`BUILD` stamped for ``unit``, optionally retrying onto the unpublished local ``branch`` at `HEAD`."""
    local = f"- Local branch target: `{branch}` (base=`main`, head=`{HEAD}`)\n" if branch else ""
    return BUILD.replace(f"- Unit: `{UNIT}`", f"- Unit: `{unit}`") + local


class TestRetirementFollowsTheUnitsBuilds(_PanelBoard):
    """A Build retires its own Unit's rejection however its target groups it: completion metadata naming the original
    Change (t_77acb4bf#1) or an unpublished branch shared with another Unit (t_5910ec8e#1)."""

    def complete(self, cid: str, meta: dict[str, Any]) -> None:
        self.db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                        "VALUES (?,'factonio','completed',1797713700,1797713705,'completed',?)", (cid, json.dumps(meta)))
        self.status(cid, "done")

    def lanes(self) -> tuple[dict[str, tuple[str, bool, bool]], int]:
        """``({unit key: (lane, needs_you, Countersign enabled)} of every review rejection, Needs you count)``; Inbox,
        item detail, Workstream list and detail and `GET /status` agree after a fresh read."""
        from factonio.projections import memo

        from factonio.orchestrator.handoffs import check_questions
        check_questions()
        memo.clear()
        items = [i for i in self.client.get(f"{API}/v2/inbox").json()["items"] if i["workstream"] == WS]
        count = sum(1 for i in items if i["needs_you"])
        detail = self.client.get(f"{API}/v2/workstreams/{WS}").json()["needs_you_count"]
        listed = [w["needs_you_count"] for w in self.client.get(f"{API}/v2/workstreams").json()["workstreams"]
                  if w["workstream"] == WS]
        status = self.client.get(f"{API}/status").json()["attention"]["need_you_count"]
        self.assertEqual((detail, listed, status), (count, [count], count))
        out = {}
        for item in (i for i in items if i["kind"] == "decision"):
            served = self.client.get(f"{API}/v2/inbox/{item['id']}").json()["item"]
            [sign] = [a["enabled"] for a in served["actions"] if a["pins"].get("option") == "accept_review"]
            out[item["unit_key"]] = (served["lane"], served["needs_you"], sign)
        return out, count

    def test_a_finished_retry_stays_retired_after_its_completion_names_the_original_change(self):
        self.card("t_654ee448", BUILD, "build", 1797710271, TARGET)
        self.panel("vp_cef2ca580a", 1797713173, FIRST)
        self.gate()
        key = f"pr:{REPO}#634"
        self.assertEqual(self.lanes(), ({key: ("needs_you", True, True)}, 1))
        self.card("t_30dd11d0", BUILD, "build", 1797713610, None)
        self.assertEqual(self.lanes(), ({key: ("handled", False, False)}, 0))
        from factonio.entrypoints.agent_tools_verify_handoff import record_build
        self.status("t_30dd11d0", "running")
        record_build("t_30dd11d0", TARGET)
        self.status("t_30dd11d0", "done")
        self.assertEqual(self.lanes(), ({}, 0))
        self.complete("t_30dd11d0", TARGET)  # the board catches up with the recorded handoff
        self.assertEqual(self.lanes(), ({}, 0))
        units = [u["key"] for u in self.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]]
        self.assertEqual(units, [key])  # it joined that Change's delivery group

    def _walk(self, branches: tuple[str, str]) -> None:
        units = {634: UNIT, 635: "u-second", 636: "u-control"}
        for n, (number, unit) in enumerate(units.items()):
            self.card(f"t_b{number}", _stamp(unit), "build", 1797710000 + n, {**TARGET, "pr_number": number})
            ids = {v: (f"t_{v[:2]}c{number}", f"t_{v[:2]}b{number}") for v in ("openai", "anthropic")}
            self.panel(f"vp_{number}", 1797711000 + n, ids, unit, number)
            self.gate(number)
        keys = {number: f"pr:{REPO}#{number}" for number in units}
        actionable = ("needs_you", True, True)
        self.assertEqual(self.lanes(), ({k: actionable for k in keys.values()}, 3))
        self.card("t_r635", _stamp("u-second", branches[1]), "build", 1797712000, None)
        self.assertEqual(self.lanes(), ({keys[634]: actionable, keys[635]: ("handled", False, False),
                                         keys[636]: actionable}, 2))  # another Unit's Build never retires #634
        self.card("t_r634", _stamp(UNIT, branches[0]), "build", 1797712001, None)
        self.assertEqual(self.lanes(), ({keys[634]: ("handled", False, False), keys[635]: ("handled", False, False),
                                         keys[636]: actionable}, 1))
        for cid in ("t_r634", "t_r635"):
            self.status(cid, "done")
        self.assertEqual(self.lanes(), ({keys[636]: actionable}, 1))

    def test_units_retrying_onto_one_shared_branch_each_retire_only_their_own_rejection(self):
        self._walk(("retry-from-main", "retry-from-main"))

    def test_units_retrying_onto_distinct_branches_each_retire_only_their_own_rejection(self):
        self._walk(("retry-a", "retry-b"))


class TestSameSecondReviewRejection(_PanelBoard):
    """The untargeted retry shares the panel's whole second; only board insertion order separates them."""

    def _board(self, retry_first: bool) -> None:
        self.card("t_654ee448", BUILD, "build", 1797710271, TARGET)
        if retry_first:
            self.card("t_retry", BUILD, "build", 1797713173, None)
        self.panel("vp_cef2ca580a", 1797713173, FIRST)
        from factonio.orchestrator.handoffs import check_questions
        check_questions()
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
                                  item["facts"]["review"]["panel_id"], count), ("needs_you", True, True, "vp_cef2ca580a", 1))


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

        from tests import test_land_gate_wiring as lg
        from tests._repo_fixtures import seed_build

        with connect_closing() as conn:
            cid = kb.create_task(conn, title="[build] retry", body=self.stamp, assignee="factonio", tenant=v2s.WS,
                                 skills=["factonio:build"])
            at, seq = conn.execute("SELECT created_at, rowid FROM tasks WHERE id=?", (cid,)).fetchone()
        seed_build(v2s.WS, cid, SPECIALIST_UNIT, repository=lg.REPO, created=at, seq=seq)
        return cid

    def status(self, cid: str, status: str) -> None:
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, cid))
            conn.commit()

    def read(self) -> tuple[Optional[dict[str, Any]], int, dict[str, Any]]:
        item, count = _read(self, self._client(), v2s.WS, "decision", "accept_review")
        detail = self._client().get(f"{API}/v2/workstreams/{v2s.WS}").json()
        [unit] = [u for u in detail["units"] if u["key"] == "pr:acme/sample#21"]
        return item, count, unit["specialist_review"]


class TestFreshSpecialistRejection(_SpecialistBoard):
    def test_a_newer_roster_after_a_finished_retry_is_the_sole_current_rejection(self):
        from tests import test_land_gate_wiring as lg

        lg._finish(v2s._review.specialist_round(v2s.POLICY, unit=SPECIALIST_UNIT, reviewed_base_branch="main")["sdk"], "reject", "sdk")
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

        lg._finish(v2s._review.specialist_round(v2s.POLICY, unit=SPECIALIST_UNIT, reviewed_base_branch="main")["sdk"], "reject", "sdk")  # a newer roster at the same Change and head
        item, count, review = self.read()
        assert item is not None
        self.assertNotEqual(review["round"]["id"], previous["round"]["id"])
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("needs_you", True, True, 1))
        ev = item["facts"]["review"]
        self.assertEqual((ev["head_sha"], [r["id"] for r in ev["reviewers"]]), (v2s.SHA, ["sdk"]))
        self.assertEqual([a["enabled"] for a in item["actions"] if a["pins"].get("option") == "accept_review"], [True])

    def test_a_finished_retry_stays_retired_after_its_completion_names_the_original_change(self):
        from tests import test_land_gate_wiring as lg

        lg._finish(v2s._review.specialist_round(v2s.POLICY, unit=SPECIALIST_UNIT, reviewed_base_branch="main")["sdk"], "reject", "sdk")
        item, count, first = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["sign"]["enabled"], count), ("needs_you", True, 1))
        retry = self.retry()
        self.status(retry, "running")
        item, count, _ = self.read()
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], count), ("handled", False, False, 0))
        from factonio.entrypoints.agent_tools_verify_handoff import record_build
        record_build(retry, {"repo": lg.REPO, "pr_number": 21, "head_sha": lg.SHA})
        self.status(retry, "done")
        self.assertEqual(self.read()[:2], (None, 0))
        with closing(sqlite3.connect(self.db)) as conn:  # its completion metadata names the original Change
            conn.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                         "VALUES (?,'factonio','completed',?,?,'completed',?)", (retry, int(time.time()),
                         int(time.time()), json.dumps({"repo": lg.REPO, "pr_number": 21, "head_sha": lg.SHA})))
            conn.commit()
        v2s._snapshot()
        item, count, review = self.read()
        self.assertEqual((item, count, review["round"]["id"]), (None, 0, first["round"]["id"]))
        self.assertNotIn("countersign_specialists", [a["kind"] for a in review["actions"]])
        units = [u["key"] for u in self._client().get(f"{API}/v2/workstreams/{v2s.WS}").json()["units"]]
        self.assertNotIn(f"card:{retry}", units)  # it joined Change #21's delivery group


class TestSameSecondSpecialistRejection(_SpecialistBoard):
    """The retry and the roster's specialist Cards are created in one whole second (the Kanban clock is held there);
    only board insertion order separates them."""

    def _board(self, retry_first: bool) -> str:
        from unittest import mock

        from tests import test_land_gate_wiring as lg

        second = float(int(time.time()))
        with mock.patch("hermes_cli.kanban_db.time.time", return_value=second + 0.5):
            retry = self.retry() if retry_first else ""
            cards = v2s._review.specialist_round(v2s.POLICY, unit=SPECIALIST_UNIT, reviewed_base_branch="main")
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
                signs = [a["enabled"] for a in (item or {}).get("actions", []) if a["pins"].get("option") == "accept_review"]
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
                self.assertEqual([a["enabled"] for a in item["actions"] if a["pins"].get("option") == "accept_review"], [True])


if __name__ == "__main__":
    unittest.main()
