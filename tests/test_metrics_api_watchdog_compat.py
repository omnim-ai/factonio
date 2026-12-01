"""Glossary Alignment PR 1, Unit 2 (`metrics-api-watchdog-compat`): `Unit`, unified `Retry` and read-only
`Workstream` closure projections in `metrics`, the Dashboard API, the repo registry and the watchdog."""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from tests.test_watchdog_metrics_api import _client, _load_plugin_api, _write_registry

IMPL_SKILLS = json.dumps(["factonio:implement"])


def _unit_body(unit: Optional[str], extra: str = "") -> str:
    return (f"- Unit: `{unit}`\n" if unit is not None else "") + extra + "Implement the thing.\n"


def _seed(db: Path, cards: list[dict[str, Any]], now: float) -> None:
    """Implement cards: ``{id, tenant, status, unit|body, runs: [metadata...], created, failures}``."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=db) as conn:
        for i, c in enumerate(cards):
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, body,"
                " consecutive_failures, result) VALUES (?, ?, 'factonio', ?, ?, 'sess_u', ?, ?, ?, ?, ?)",
                (c["id"], c.get("title", f"[implement] {c['id']}"), c.get("status", "done"), c.get("tenant", "ws-u"),
                 c.get("skills", IMPL_SKILLS), c.get("created", now - 5000 + i),
                 c.get("body", _unit_body(c.get("unit"))), c.get("failures", 0), c.get("result")),
            )
            for meta in c.get("runs", []):
                conn.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                    " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (c["id"], now - 4000, now - 3900, json.dumps(meta)),
                )
        conn.commit()


def _pr_meta(number: int, repo: str = "acme/api") -> dict[str, Any]:
    return {"repo": repo, "pr_number": number}


class TestThreadCardUnitFields(unittest.TestCase):
    def test_cards_carry_unit_and_retries_without_breaking_legacy(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [
                {"id": "t_a", "unit": "auth-flow", "runs": [{}, {}, {}]},
                {"id": "t_legacy", "body": "plain legacy body\n", "runs": [{}]},
                {"id": "t_bad", "body": "- Unit: `Bad Slug`\n"},
                {"id": "t_conflict", "body": "- Unit: `a`\n- Unit: `b`\n"},
                {"id": "t_hold", "body": "- Unit: `holdout`\n", "runs": [{}, {}]},
            ], now)
            cards = {c["id"]: c for c in metrics.thread_cards(db, tenant="ws-u")["cards"]}
            self.assertEqual((cards["t_a"]["unit"], cards["t_a"]["retries"], cards["t_a"]["runs"]), ("auth-flow", 2, 3))
            self.assertEqual((cards["t_legacy"]["unit"], cards["t_legacy"]["retries"]), (None, 0))
            self.assertEqual((cards["t_bad"]["unit"], cards["t_bad"]["retries"]), (None, 0))
            self.assertIsNone(cards["t_conflict"]["unit"])
            self.assertEqual((cards["t_hold"]["unit"], cards["t_hold"]["retries"]), (None, 1))

    def test_cards_api_surfaces_unit_and_workstream_units(self):
        now = time.time()
        with isolated_hermes_home() as home:
            _seed(home / "kanban.db", [{"id": "t_a", "unit": "u1", "runs": [{}, {}]}], now)
            client = _client(_load_plugin_api("factonio_test_unit2_cards_api"))
            body = client.get("/api/plugins/factonio/cards?tenant=ws-u").json()
            self.assertEqual(body["cards"][0]["unit"], "u1")
            self.assertEqual(body["cards"][0]["retries"], 1)
            ws = body["workstreams"]["ws-u"]
            self.assertEqual(ws["units"]["u1"]["retries"], 1)
            self.assertEqual((ws["closed"], ws["closed_reason"]), (False, None))


class TestWorkstreamUnitProjection(unittest.TestCase):
    REPOS = {"acme-api": {"repo": "acme/api", "slug": "acme-api", "max_retries": 2, "max_fix_rounds": 5}}

    def _merge(self, number: int, tenant: str = "ws-u") -> None:
        from factonio import trail

        trail.log_decision("merge_pr", tenant=tenant, repo_slug="acme/api", phase="merge",
                           evidence={"pr_number": number}, result="merged")

    def test_units_unify_repeat_build_cards_and_runs(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, self.REPOS, None)
            _seed(db, [
                {"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]},
                {"id": "t_2", "unit": "auth", "status": "archived", "runs": [_pr_meta(7), {}]},
                {"id": "t_3", "unit": "auth", "status": "cancelled"},  # never ran: excluded
                {"id": "t_4", "unit": "billing", "status": "running", "runs": [_pr_meta(8)]},
                {"id": "t_5", "body": "legacy\n", "runs": [_pr_meta(9)]},
            ], now)
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["max_fix_rounds"], ws["max_retries"]), (2, 2))
            self.assertEqual(set(ws["units"]), {"auth", "billing"})
            self.assertEqual(ws["units"]["auth"], {
                "card_ids": ["t_1", "t_2"], "card_count": 2, "run_count": 3, "executions": 3, "retries": 2,
                "max_retries": 2, "retries_remaining": 0, "budget_exhausted": True,
            })
            self.assertEqual(
                {k: ws["units"]["billing"][k] for k in ("retries", "retries_remaining", "budget_exhausted")},
                {"retries": 0, "retries_remaining": 2, "budget_exhausted": False},
            )
            self.assertEqual((ws["closed"], ws["closed_reason"]), (False, None))

    def test_closed_when_every_unit_merged_and_nothing_active(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, self.REPOS, None)
            _seed(db, [
                {"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]},
                {"id": "t_2", "body": "legacy\n", "runs": [_pr_meta(9)]},
            ], now)
            self._merge(7)
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["closed"], ws["closed_reason"]), (False, None))  # PR 9 not merged yet
            self._merge(9)
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["closed"], ws["closed_reason"]), (True, "all_units_merged"))
            self.assertEqual(ws["units"]["auth"]["retries"], 0)

    def test_no_stamps_no_units_and_read_only(self):
        from factonio import metrics, trail

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [{"id": "t_1", "body": "legacy\n", "runs": [{}]}], now)
            before = db.read_bytes()
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["units"], ws["closed"], ws["max_retries"]), ({}, False, None))
            self.assertEqual(db.read_bytes(), before)
            self.assertFalse(trail.trail_db_path().exists())
            self.assertFalse((home / "config.yaml").exists())
            self.assertFalse((home / "plugin-data" / "factonio" / "repos.json").exists())

    def test_unreadable_tenant_query_fails_closed(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, self.REPOS, None)
            _seed(db, [{"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]}], now)
            self._merge(7)
            for state in ("unreadable", "missing"):
                with self.subTest(state=state), \
                        mock.patch("factonio.metrics.cards.query_tenant_cards", return_value=(state, [], {})):
                    ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
                    self.assertEqual((ws["closed"], ws["closed_reason"], ws["units"]), (False, None, {}))
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["closed"], ws["closed_reason"]), (True, "all_units_merged"))

    def test_closure_and_merges_independent_of_card_page(self):
        from factonio import metrics, trail

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [
                {"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]},
                {"id": "t_2", "unit": "billing", "runs": [_pr_meta(8)]},
                {"id": "t_3", "unit": "search", "runs": [_pr_meta(9)]},
            ], now)
            for number in (7, 8, 9):  # tenant-less rows: correlated only through a card's PR
                trail.log_decision("merge_pr", repo_slug="acme/api", phase="merge",
                                   evidence={"pr_number": number}, result="merged")
            expected = [{"repo": "acme/api", "number": n} for n in (7, 8, 9)]
            for limit in (1, 2, 100):
                with self.subTest(limit=limit):
                    out = metrics.thread_cards(db, tenant="ws-u", limit=limit)
                    self.assertEqual(len(out["cards"]), min(limit, 3))
                    ws = out["workstreams"]["ws-u"]
                    self.assertEqual((ws["closed"], ws["closed_reason"]), (True, "all_units_merged"))
                    self.assertEqual(sorted(ws["merged_prs"], key=lambda m: m["number"]), expected)
                    self.assertEqual(set(ws["units"]), {"auth", "billing", "search"})

    def test_retry_limit_independent_of_card_page(self):
        now = time.time()
        stamp = "- Repository: `acme/api` (`/src/api`)\n"
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, {"acme-api": {"repo": "acme/api", "slug": "acme-api", "max_retries": 2}}, None)
            _seed(db, [
                {"id": "t_1", "tenant": "ws-retry", "unit": "auth", "runs": [_pr_meta(10), _pr_meta(10)]},
                {"id": "t_2", "tenant": "ws-retry", "unit": "auth", "runs": [_pr_meta(10)]},
                {"id": "t_3", "tenant": "ws-retry", "status": "blocked", "body": _unit_body("auth", stamp)},
            ], now)
            client = _client(_load_plugin_api("factonio_test_unit2_cards_retry_page"))
            for limit in (1, 100):
                with self.subTest(limit=limit):
                    body = client.get(f"/api/plugins/factonio/cards?tenant=ws-retry&limit={limit}").json()
                    self.assertEqual(body["cards"][0]["id"], "t_3")
                    self.assertIsNone(body["cards"][0]["pr"])
                    ws = body["workstreams"]["ws-retry"]
                    self.assertEqual((ws["max_retries"], ws["max_fix_rounds"]), (2, 2))
                    auth = ws["units"]["auth"]
                    self.assertEqual((auth["executions"], auth["retries"]), (4, 3))
                    self.assertEqual((auth["max_retries"], auth["retries_remaining"], auth["budget_exhausted"]),
                                     (2, 0, True))

    def test_local_target_retry_limit_independent_of_card_page(self):
        from factonio import metrics

        now = time.time()
        handoff = {"publish_policy": "ask", "repo": "acme/api", "branch": "feat/auth",
                   "base_branch": "main", "head_sha": "a" * 40}
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, {"acme-api": {"repo": "acme/api", "slug": "acme-api", "max_fix_rounds": 7}}, None)
            _seed(db, [
                {"id": "t_local", "tenant": "zz-local", "unit": "auth", "runs": [handoff], "created": now - 500},
                {"id": "t_newer", "tenant": "zz-local", "body": "Plain follow-up.\n", "created": now - 100},
            ], now)
            before = db.read_bytes()
            pages = {limit: metrics.thread_cards(db, tenant="zz-local", limit=limit) for limit in (1, 100)}
            self.assertEqual([c["id"] for c in pages[1]["cards"]], ["t_newer"])
            local = {c["id"]: c for c in pages[100]["cards"]}["t_local"]
            self.assertIsNone(local["pr"])
            self.assertEqual(local["local_target"]["repo"], "acme/api")
            ws = pages[1]["workstreams"]["zz-local"]
            self.assertEqual(ws, pages[100]["workstreams"]["zz-local"])
            self.assertEqual((ws["max_fix_rounds"], ws["max_retries"], ws["units"]["auth"]["max_retries"]), (7, 7, 7))
            self.assertEqual(db.read_bytes(), before)

    def test_snapshot_rows_keep_both_card_targets(self):
        from factonio.metrics import cards as metric_cards

        now = time.time()
        handoff = {"repo": "acme/api", "branch": "feat/x", "head_sha": "b" * 40}
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [
                {"id": "t_pr", "tenant": "zz-t", "runs": [_pr_meta(7)]},
                {"id": "t_loc", "tenant": "zz-t", "runs": [handoff]},
            ], now)
            snapshot = metric_cards._tenant_snapshot(db, "zz-t", "factonio")
            assert snapshot is not None
            rows = {r["id"]: r for r in snapshot[0]}
            self.assertEqual((rows["t_pr"]["pr"]["number"], rows["t_pr"]["local_target"]), (7, None))
            self.assertIsNone(rows["t_loc"]["pr"])
            self.assertEqual(rows["t_loc"]["local_target"]["head_sha"], "b" * 40)

    def test_investigation_mode_and_closure_independent_of_card_page(self):
        from factonio import metrics, trail

        now = time.time()
        define = json.dumps(["factonio:define"])
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            report = home / "plugin-data" / "factonio" / "runs" / "ws-inv" / "investigation.md"
            report.parent.mkdir(parents=True)
            report.write_text("# Findings\n", encoding="utf-8")
            _seed(db, [
                {"id": "t_old", "tenant": "ws-inv", "skills": define, "title": "[define] [investigate] why slow",
                 "body": "- Mode: `investigate`\nInvestigate.\n", "created": now - 500},
                {"id": "t_new", "tenant": "ws-inv", "skills": define, "title": "[define] follow-up",
                 "body": "Plain follow-up.\n", "created": now - 100},
            ], now)
            pages = {limit: metrics.thread_cards(db, tenant="ws-inv", limit=limit) for limit in (1, 100)}
            self.assertEqual([c["id"] for c in pages[1]["cards"]], ["t_new"])
            self.assertEqual(len(pages[100]["cards"]), 2)
            ws = pages[1]["workstreams"]["ws-inv"]
            self.assertEqual(ws, pages[100]["workstreams"]["ws-inv"])
            self.assertEqual((ws["kind"], ws["read_only"], ws["report_path"], ws["report_exists"]),
                             ("investigate", True, str(report), True))
            self.assertEqual((ws["closed"], ws["closed_reason"]), (True, "investigation_complete"))
            self.assertEqual(pages[1]["cards"][0]["workstream_kind"], "investigate")

            trail.log_decision("start_workstream", tenant="ws-inv", evidence={"kind": "feature"})
            pages = {limit: metrics.thread_cards(db, tenant="ws-inv", limit=limit) for limit in (1, 100)}
            ws = pages[1]["workstreams"]["ws-inv"]
            self.assertEqual(ws, pages[100]["workstreams"]["ws-inv"])
            self.assertEqual((ws["kind"], ws["read_only"], ws["report_path"], ws["report_exists"]),
                             ("feature", False, None, False))
            self.assertFalse(ws["closed"])

    def test_retry_limit_from_body_repository_stamp_only(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, {"acme-api": {"repo": "acme/api", "max_retries": 3}}, None)
            _seed(db, [
                {"id": "t_1", "tenant": "ws-x", "unit": "auth", "body": _unit_body("auth", "- Repository: `acme/api`\n")},
                {"id": "t_2", "tenant": "ws-x", "body": "- Repository: `ghost/nope`\n"},
                {"id": "t_3", "tenant": "ws-x", "body": "Repository: `acme/api` mentioned in prose\n"},
            ], now)
            for limit in (1, 100):
                ws = metrics.thread_cards(db, tenant="ws-x", limit=limit)["workstreams"]["ws-x"]
                self.assertEqual(ws["max_retries"], 3)
            _seed(db, [{"id": "t_9", "tenant": "ws-y", "body": "- Repository: `ghost/nope`\n"}], now)
            self.assertIsNone(metrics.thread_cards(db, tenant="ws-y")["workstreams"]["ws-y"]["max_retries"])

    def test_missing_db_for_queried_tenant(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = home / "nope" / "kanban.db"
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["closed"], ws["units"]), (False, {}))
            self.assertFalse(db.parent.exists())

    def test_retry_limit_precedence_and_fail_closed(self):
        from factonio import metrics

        now = time.time()
        cases = [
            ({"max_retries": 4, "max_fix_rounds": 2}, None, 4),
            ({"max_fix_rounds": 2}, None, 2),
            ({}, {"default_max_retries": 6, "default_max_fix_rounds": 2}, 6),
            ({}, {"default_max_fix_rounds": 2}, 2),
            ({"max_retries": None, "max_fix_rounds": 2}, None, None),
            ({"max_retries": 0}, None, None),
            ({}, {"default_max_retries": "x", "default_max_fix_rounds": 2}, None),
        ]
        for overrides, settings, expected in cases:
            with self.subTest(overrides=overrides, settings=settings), isolated_hermes_home() as home:
                db = home / "kanban.db"
                _write_registry(home, {"acme-api": {"repo": "acme/api", **overrides}}, settings)
                _seed(db, [{"id": "t_1", "unit": "auth", "runs": [_pr_meta(7), {}]}], now)
                ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
                self.assertEqual((ws["max_fix_rounds"], ws["max_retries"]), (expected, expected))
                unit = ws["units"]["auth"]
                self.assertEqual(unit["max_retries"], expected)
                if expected is None:
                    self.assertEqual((unit["retries_remaining"], unit["budget_exhausted"]), (None, None))

    def test_corrupt_config_fails_closed(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _write_registry(home, {"acme-api": {"repo": "acme/api"}}, None)
            (home / "config.yaml").write_text("plugins: [unclosed\n", encoding="utf-8")
            _seed(db, [{"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]}], now)
            ws = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]
            self.assertEqual((ws["max_fix_rounds"], ws["max_retries"], ws["units"]["auth"]["max_retries"]),
                             (None, None, None))
            self.assertEqual((home / "config.yaml").read_text(encoding="utf-8"), "plugins: [unclosed\n")


class TestReworkUnits(unittest.TestCase):
    def test_repeat_build_cards_count_as_unit_retries(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [
                {"id": "t_a1", "unit": "auth", "runs": [{}]},
                {"id": "t_a2", "unit": "auth", "runs": [{}, {}]},
                {"id": "t_b1", "tenant": "ws-v", "unit": "auth", "runs": [{}]},  # same slug, other tenant
                {"id": "t_l1", "body": "legacy\n", "runs": [{}]},
                {"id": "t_l2", "body": "legacy\n"},  # never ran: not a Unit
                {"id": "t_s1", "unit": "solo", "status": "todo"},  # stamped but never ran: not counted
            ], now)
            rework = metrics.compute_metrics(db, range_key="all", now=now)["rework"]
            self.assertEqual(rework, {
                "avg_runs_per_implement_card": round(5 / 4, 2),
                "cards_with_rework": 1,
                "first_pass_rate": round(2 / 3, 3),
                "units_total": 3,
                "units_with_retries": 1,
                "total_retries": 2,
                "avg_retries_per_unit": round(2 / 3, 2),
                "avg_executions_per_unit": round(5 / 3, 2),
            })

    def test_legacy_only_board_matches_per_card_counts(self):
        from factonio import metrics

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [
                {"id": "t_1", "body": "x\n", "runs": [{}, {}]},
                {"id": "t_2", "body": "x\n", "runs": [{}]},
                {"id": "t_3", "body": "x\n"},
            ], now)
            rework = metrics.compute_metrics(db, range_key="all", now=now)["rework"]
            self.assertEqual((rework["avg_runs_per_implement_card"], rework["cards_with_rework"],
                              rework["first_pass_rate"]), (1.5, 1, 0.5))
            self.assertEqual((rework["units_total"], rework["total_retries"]), (2, 1))

    def test_queued_repeat_build_cards_count_as_one_unit_with_a_retry(self):
        from factonio import metrics

        now = time.time()
        cases = [
            ([{"id": "t_q1", "unit": "auth", "status": "ready"}, {"id": "t_q2", "unit": "auth", "status": "ready"}],
             {"units_total": 1, "units_with_retries": 1, "total_retries": 1, "cards_with_rework": 1,
              "avg_executions_per_unit": 2, "avg_runs_per_implement_card": None}),
            ([{"id": "t_q1", "unit": "auth", "status": "ready"}],
             {"units_total": 0, "units_with_retries": 0, "total_retries": 0, "cards_with_rework": 0,
              "avg_executions_per_unit": None}),
            ([{"id": "t_c1", "unit": "auth", "status": "cancelled"}, {"id": "t_q2", "unit": "auth", "status": "ready"}],
             {"units_total": 0, "units_with_retries": 0, "total_retries": 0, "cards_with_rework": 0}),
        ]
        for cards, expected in cases:
            with self.subTest(cards=[c["id"] for c in cards]), isolated_hermes_home() as home:
                db = home / "kanban.db"
                _seed(db, cards, now)
                rework = metrics.compute_metrics(db, range_key="all", now=now)["rework"]
                self.assertEqual({k: rework[k] for k in expected}, expected)
                units = metrics.thread_cards(db, tenant="ws-u")["workstreams"]["ws-u"]["units"]
                self.assertEqual(sum(u["retries"] for u in units.values()), rework["total_retries"])

    def test_empty_board_has_additive_keys(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            rework = metrics.compute_metrics(home / "kanban.db", range_key="all")["rework"]
            self.assertEqual(rework, {
                "avg_runs_per_implement_card": None, "cards_with_rework": 0, "first_pass_rate": None,
                "units_total": 0, "units_with_retries": 0, "total_retries": 0,
                "avg_retries_per_unit": None, "avg_executions_per_unit": None,
            })


class TestLayerACanonicalKeys(unittest.TestCase):
    def _rows(self, evidence: dict[str, Any]) -> list[dict[str, Any]]:
        from factonio import metrics
        from factonio.metrics import kpi

        row = {"decision": "spawn_verify", "tenant": "ws", "evidence": {"blackbox_mode": "layer_a_deterministic",
                                                                         **evidence}}
        with mock.patch.object(metrics, "query_decisions", return_value=[row]):
            return kpi._layer_a_rows(tenant=None, since=None, trail_db=None)

    def test_rows_skip_canonical_behavior_task(self):
        self.assertEqual(len(self._rows({"verify_code_task_id": "t_d"})), 1)
        self.assertEqual(self._rows({"verify_code_task_id": "t_d", "verify_behavior_task_id": "t_b"}), [])
        self.assertEqual(self._rows({"verify_diff_task_id": "t_d", "verify_blackbox_task_id": "t_b"}), [])

    def test_row_verified_and_diff_cards_read_canonical_keys(self):
        from factonio.metrics import kpi

        sha = "a" * 40
        card = {"id": "t_d", "title": "[verify:diff] x", "assignee": "factonio", "tenant": "ws",
                "skills": json.dumps(["factonio:verify-diff"]), "result": None,
                "body": f"- Local branch target: `feat` (base=`main`, head=`{sha}`)\n"}
        receipt = {"ran": True, "ok": True}
        base = {"layer_a_receipt": receipt, "branch": "feat", "base_branch": "main", "head_sha": sha,
                "_row_tenant": "ws"}
        diff_cards = {"t_d": card}
        self.assertTrue(kpi._layer_a_row_verified({**base, "verify_code_task_id": "t_d"}, diff_cards))
        self.assertTrue(kpi._layer_a_row_verified({**base, "verify_diff_task_id": "t_d"}, diff_cards))
        self.assertFalse(kpi._layer_a_row_verified({**base, "verify_code_task_id": "t_x"}, diff_cards))
        for key in ("behavior_card_id", "blackbox_card_id"):
            self.assertFalse(kpi._layer_a_row_verified({**base, "verify_code_task_id": "t_d", key: "t_b"},
                                                       diff_cards), key)
        self.assertTrue(kpi._in_assignee_scope({"verify_code_task_id": "t_d"}, diff_cards, "factonio"))
        self.assertFalse(kpi._in_assignee_scope({"verify_code_task_id": "t_d"}, diff_cards, "other"))

    def test_diff_card_lookup_by_canonical_id(self):
        from factonio.metrics import kpi

        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            _seed(db, [{"id": "t_d", "body": "x\n"}, {"id": "t_e", "body": "y\n"}], now)
            found = kpi._layer_a_diff_cards(db, [{"verify_code_task_id": "t_d"}, {"verify_diff_task_id": "t_e"},
                                                 {"verify_code_task_id": ""}, {"verify_code_task_id": 5}])
            self.assertEqual(set(found), {"t_d", "t_e"})


class TestDashboardRetryLimitsAndBuildPhase(unittest.TestCase):
    def _repos(self, home: Path, repos: dict, settings: Optional[dict], name: str) -> dict:
        _write_registry(home, repos, settings)
        return _client(_load_plugin_api(name)).get("/api/plugins/factonio/repos").json()

    def test_repo_defaults_and_serialized_limits(self):
        repos = {
            "a": {"repo": "acme/a", "max_retries": 7, "max_fix_rounds": 2},
            "b": {"repo": "acme/b", "max_fix_rounds": 2},
            "c": {"repo": "acme/c"},
            "d": {"repo": "acme/d", "max_retries": 0, "max_fix_rounds": 2},
        }
        with isolated_hermes_home() as home:
            body = self._repos(home, repos, {"default_max_retries": 5, "default_max_fix_rounds": 4}, "ft_u2_repos")
            self.assertEqual(set(body["defaults"]), {
                "merge_policy", "merge_method", "publish_policy", "max_fix_rounds", "design_provider", "design_approval",
                "default_rigor", "overlap_rebase_policy", "gate_verify_on_ci",
            })
            self.assertEqual(body["defaults"]["max_fix_rounds"], 5)
            got = {r["slug"]: r["max_fix_rounds"] for r in body["repos"]}
            self.assertEqual(got, {"a": 7, "b": 2, "c": 5, "d": None})

    def test_invalid_and_corrupt_defaults_fail_closed(self):
        with isolated_hermes_home() as home:
            body = self._repos(home, {"c": {"repo": "acme/c"}}, {"default_max_retries": None}, "ft_u2_repos_null")
            self.assertEqual((body["defaults"]["max_fix_rounds"], body["repos"][0]["max_fix_rounds"]), (None, None))
        with isolated_hermes_home() as home:
            body = self._repos(home, {"c": {"repo": "acme/c"}}, None, "ft_u2_repos_absent")
            self.assertEqual((body["defaults"]["max_fix_rounds"], body["repos"][0]["max_fix_rounds"]), (3, 3))
            self.assertFalse((home / "config.yaml").exists())

    def test_trail_decision_accepts_build_alias(self):
        from factonio import trail

        url = "/api/plugins/factonio/trail/decisions"
        ok = {"decision": "approve_build", "why": "Looks right", "confirmed": True}
        with isolated_hermes_home():
            client = _client(_load_plugin_api("ft_u2_trail_build"))
            for bad in ("BUILD", "Build", "bogus", "verify-code", " build"):
                with self.subTest(phase=bad):
                    self.assertEqual(client.post(url, json={**ok, "phase": bad}).status_code, 422)
            self.assertFalse(trail.trail_db_path().exists())
            res = client.post(url, json={**ok, "phase": "build"})
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual(res.json()["decision"]["phase"], "implement")
            res = client.post(url, json={**ok, "phase": "implement"})
            self.assertEqual(res.json()["decision"]["phase"], "implement")
            rows = trail.query_decisions(phase="build")
            self.assertEqual(len(rows), 2)


class TestRegistryRetryAliases(unittest.TestCase):
    def _add(self, home: Path, **kw: Any) -> dict:
        from factonio.repos import add_repo

        local = home / "dev" / "sample"
        (local / ".git").mkdir(parents=True, exist_ok=True)
        return add_repo("acme/sample", local_path=str(local), clone=False, inspect_remote=False, **kw)["repo"]

    def _seed_existing(self, home: Path, entry: dict) -> None:
        store = home / "plugin-data" / "factonio" / "repos.json"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps({"acme-sample": {"slug": "acme-sample", "repo": "acme/sample", **entry}}))

    def _store(self, home: Path) -> str:
        return (home / "plugin-data" / "factonio" / "repos.json").read_text(encoding="utf-8")

    def test_settings_default_max_retries_on_add(self):
        with isolated_hermes_home() as home:
            _write_registry(home, None, {"default_max_retries": 6, "default_max_fix_rounds": 2})
            self.assertEqual(self._add(home)["max_fix_rounds"], 6)
        with isolated_hermes_home() as home:
            _write_registry(home, None, {"default_max_fix_rounds": 2})
            self.assertEqual(self._add(home)["max_fix_rounds"], 2)

    def _effective(self, home: Path, name: str) -> tuple[int, int]:
        """(resolver limit, ``GET /repos`` ``max_fix_rounds``) for the seeded repo."""
        from factonio import config

        body = _client(_load_plugin_api(name)).get("/api/plugins/factonio/repos").json()
        served = {r["slug"]: r["max_fix_rounds"] for r in body["repos"]}["acme-sample"]
        return config.resolve_repo_max_retries(config.get_repo("acme/sample")), served

    def _stored(self, home: Path) -> dict:
        return json.loads(self._store(home))["acme-sample"]

    def test_existing_max_retries_wins_and_explicit_arg_wins(self):
        with isolated_hermes_home() as home:
            self._seed_existing(home, {"max_retries": 4, "max_fix_rounds": 2})
            entry = self._add(home)
            self.assertEqual((entry["max_fix_rounds"], entry["max_retries"]), (4, 4))
            self.assertEqual(self._effective(home, "ft_u2_add_passive"), (4, 4))
            entry = self._add(home, max_fix_rounds=5)
            self.assertEqual(entry["max_fix_rounds"], 5)
            self.assertNotIn("max_retries", self._stored(home))
            self.assertEqual(self._effective(home, "ft_u2_add_explicit"), (5, 5))

    def test_update_explicit_limit_clears_stale_max_retries(self):
        from factonio.repos import update_repo

        with isolated_hermes_home() as home:
            self._seed_existing(home, {"max_retries": 4, "max_fix_rounds": 2})
            update_repo("acme-sample", merge_policy="ask")
            self.assertEqual((self._stored(home)["max_retries"], self._stored(home)["merge_policy"]), (4, "ask"))
            self.assertEqual(self._effective(home, "ft_u2_upd_unrelated"), (4, 4))
            for bad in (0, -1, "bad", True, None):
                with self.subTest(bad=bad):
                    before = self._store(home)
                    with self.assertRaises(ValueError):
                        update_repo("acme-sample", max_fix_rounds=bad)
                    self.assertEqual(self._store(home), before)
            update_repo("acme-sample", max_fix_rounds=6)
            self.assertEqual(self._stored(home)["max_fix_rounds"], 6)
            self.assertNotIn("max_retries", self._stored(home))
            self.assertEqual(self._effective(home, "ft_u2_upd_explicit"), (6, 6))

    def test_invalid_explicit_add_keeps_max_retries(self):
        with isolated_hermes_home() as home:
            self._seed_existing(home, {"max_retries": 4})
            for bad in (0, -1, "bad", True):
                with self.subTest(bad=bad):
                    before = self._store(home)
                    with self.assertRaises(ValueError):
                        self._add(home, max_fix_rounds=bad)
                    self.assertEqual(self._store(home), before)

    def test_patch_explicit_limit_takes_effect(self):
        from factonio import config

        with isolated_hermes_home() as home:
            self._seed_existing(home, {"max_retries": 4, "max_fix_rounds": 2})
            client = _client(_load_plugin_api("ft_u2_patch_limit"))
            url = "/api/plugins/factonio/repos/acme-sample"
            before = self._store(home)
            res = client.patch(url, json={"max_fix_rounds": 0})
            self.assertEqual(res.status_code, 422, res.text)
            self.assertEqual(self._store(home), before)
            res = client.patch(url, json={"merge_policy": "ask"})
            self.assertEqual((res.status_code, res.json()["repo"]["max_fix_rounds"]), (200, 4))
            self.assertEqual(self._stored(home)["max_retries"], 4)
            res = client.patch(url, json={"max_fix_rounds": 8})
            self.assertEqual((res.status_code, res.json()["repo"]["max_fix_rounds"]), (200, 8), res.text)
            served = {r["slug"]: r["max_fix_rounds"] for r in client.get("/api/plugins/factonio/repos").json()["repos"]}
            self.assertEqual(served["acme-sample"], 8)
            self.assertEqual(config.resolve_repo_max_retries(config.get_repo("acme/sample")), 8)
            self.assertNotIn("max_retries", self._stored(home))

    def test_invalid_aliases_fail_closed_without_writes(self):
        for existing, settings in (
            ({"max_retries": None}, None),
            ({"max_retries": 0, "max_fix_rounds": 2}, None),
            ({"max_retries": True}, None),
            ({}, {"default_max_retries": "3"}),
            ({}, {"default_max_fix_rounds": 0}),
            ({}, {"default_max_retries": None, "default_max_fix_rounds": 2}),
        ):
            with self.subTest(existing=existing, settings=settings), isolated_hermes_home() as home:
                self._seed_existing(home, existing)
                _write_registry(home, None, settings)
                before = self._store(home)
                with self.assertRaisesRegex(ValueError, "max_retries.* must be an integer >= 1"):
                    self._add(home)
                self.assertEqual(self._store(home), before)

    def test_corrupt_config_fails_closed_only_when_inheriting(self):
        with isolated_hermes_home() as home:
            self._seed_existing(home, {})
            (home / "config.yaml").write_text("plugins: [unclosed\n", encoding="utf-8")
            before = self._store(home)
            with self.assertRaisesRegex(ValueError, "pass max_fix_rounds explicitly"):
                self._add(home)
            self.assertEqual(self._store(home), before)
            self.assertEqual(self._add(home, max_fix_rounds=2)["max_fix_rounds"], 2)
            self.assertEqual((home / "config.yaml").read_text(encoding="utf-8"), "plugins: [unclosed\n")

    def test_refresh_reapplies_existing_max_retries(self):
        from factonio.repos import registry

        options = ("auto", "auto", 3)
        refresh = registry._refresh_inherited_options
        kw = {"merge_policy": None, "publish_policy": registry._UNSET}
        self.assertEqual(refresh({"max_retries": 5, "max_fix_rounds": 2}, options, max_fix_rounds=registry._UNSET, **kw)[2], 5)
        self.assertEqual(refresh({"max_fix_rounds": 2}, options, max_fix_rounds=registry._UNSET, **kw)[2], 2)
        self.assertEqual(refresh({}, options, max_fix_rounds=registry._UNSET, **kw)[2], 3)
        self.assertEqual(refresh({"max_retries": 5}, ("auto", "auto", 9), max_fix_rounds=9, **kw)[2], 9)
        with self.assertRaises(ValueError):
            refresh({"max_retries": -1}, options, max_fix_rounds=registry._UNSET, **kw)


class TestWatchdogUnitRetries(unittest.TestCase):
    def _scan(self, db: Path, now: float, **kw: Any) -> dict[str, dict]:
        from factonio import watchdog

        findings = watchdog.scan_stuck_cards(db, now=now, pid_alive_fn=lambda pid: False,
                                             runs_root=db.parent / "no-runs", **kw)
        return {f["task_id"]: f for f in findings}

    def _board(self, db: Path, now: float) -> None:
        _seed(db, [
            {"id": "t_u1", "unit": "auth", "runs": [{}, {}], "created": now - 9000},
            {"id": "t_u2", "unit": "auth", "status": "blocked", "runs": [{}], "failures": 1, "result": "stuck",
             "created": now - 8000},
            {"id": "t_l", "body": "legacy\n", "status": "blocked", "runs": [{}], "failures": 1,
             "created": now - 8000},
            {"id": "t_v", "unit": "solo", "status": "blocked", "runs": [{}], "failures": 0, "created": now - 8000},
        ], now)

    def test_unit_retries_reach_the_cap(self):
        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            self._board(db, now)
            before = db.read_bytes()
            found = self._scan(db, now, max_fix_rounds=2)
            self.assertEqual(found["t_u2"]["kind"], "fix_cap_reached")
            self.assertEqual(found["t_u2"]["reason"],
                             "Blocked after 1 consecutive failures, 2 Unit retries (cap 2): stuck")
            self.assertNotEqual(found.get("t_l", {}).get("kind"), "fix_cap_reached")
            self.assertNotEqual(found.get("t_v", {}).get("kind"), "fix_cap_reached")
            self.assertNotEqual(self._scan(db, now, max_fix_rounds=3).get("t_u2", {}).get("kind"), "fix_cap_reached")
            self.assertEqual(db.read_bytes(), before)

    def test_legacy_reason_unchanged(self):
        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            self._board(db, now)
            found = self._scan(db, now, max_fix_rounds=1)
            self.assertEqual(found["t_l"]["reason"], "Blocked after 1 consecutive failures (cap 1): no reason")

    def test_unknown_limit_fails_closed(self):
        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            self._board(db, now)
            for bad in (None, 0, True, "3"):
                with self.subTest(limit=bad):
                    found = self._scan(db, now, max_fix_rounds=bad)
                    self.assertEqual(found["t_u2"]["kind"], "fix_cap_reached")
                    self.assertIn("Retry limit unknown", found["t_u2"]["reason"])
                    self.assertEqual(found["t_l"]["kind"], "fix_cap_reached")
                    self.assertNotEqual(found.get("t_v", {}).get("kind"), "fix_cap_reached")

    def test_unreadable_tenant_query_falls_back_to_failures(self):
        now = time.time()
        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            self._board(db, now)
            with mock.patch("factonio.watchdog.query_tenant_cards", return_value=("unreadable", [], {})):
                found = self._scan(db, now, max_fix_rounds=2)
            self.assertNotEqual(found.get("t_u2", {}).get("kind"), "fix_cap_reached")

    def test_tick_resolves_default_max_retries(self):
        from factonio import watchdog
        from tests.test_watchdog_metrics_api import _FakeCtx

        now = time.time()
        cases = (({"default_max_retries": 5, "default_max_fix_rounds": 1}, False),
                 ({"default_max_fix_rounds": 1}, True), (None, False), ({"default_max_retries": 0}, True))
        for settings, capped in cases:
            with self.subTest(settings=settings), isolated_hermes_home() as home:
                db = home / "kanban.db"
                _seed(db, [{"id": "t_l", "body": "x\n", "status": "blocked", "runs": [{}], "failures": 1,
                            "created": now - 60}], now)
                _write_registry(home, None, settings)
                out = watchdog.run_watchdog_tick(_FakeCtx(), now=now, db_path_override=db,
                                                 pid_alive_fn=lambda pid: False, runs_root=home / "no-runs")
                kinds = {a["task_id"]: a["kind"] for a in out["alerts"]}
                self.assertEqual(kinds.get("t_l") == "fix_cap_reached", capped)


class TestTrailReadPathsKeepJournalMode(unittest.TestCase):
    """GET reads open an existing `trail.db` with ``mode=ro``: never re-journaled, migrated or created."""

    def _delete_journal_store(self, *, drop_snapshots: bool = False) -> Path:
        import sqlite3

        from factonio import trail

        trail.log_decision("merge_pr", tenant="ws-u", repo_slug="acme/api", phase="merge",
                           evidence={"pr_number": 7}, result="merged")
        trail.record_metric_snapshot({"trail": {}}, source="manual", tenant="ws-u")
        path = trail.trail_db_path()
        conn = sqlite3.connect(str(path))
        try:
            if drop_snapshots:  # a pre-v2 store: read paths must not migrate it
                conn.execute("DROP TABLE metric_snapshots")
                conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.assertEqual(conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0], "delete")
        finally:
            conn.close()
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(f"{path}{suffix}").exists(), suffix)
        return path

    def _assert_untouched(self, path: Path, before: bytes, files: set[Path]) -> None:
        import sqlite3

        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(set(path.parent.iterdir()), files)
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        finally:
            conn.close()

    def test_get_endpoints_preserve_delete_journal_bytes(self):
        now = time.time()
        with isolated_hermes_home() as home:
            _seed(home / "kanban.db", [{"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]}], now)
            path = self._delete_journal_store()
            before, files = path.read_bytes(), set(path.parent.iterdir())
            client = _client(_load_plugin_api("ft_u2_trail_ro"))
            for url in ("/metrics?range=all", "/metrics?range=all&tenant=ws-u", "/cards?tenant=ws-u",
                        "/cards", "/metrics/history", "/trail?tenant=ws-u"):
                with self.subTest(url=url):
                    resp = client.get(f"/api/plugins/factonio{url}")
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self._assert_untouched(path, before, files)
            body = client.get("/api/plugins/factonio/metrics?range=all").json()
            self.assertEqual(body["history"]["snapshot_count"], 1)

    def test_pre_v2_store_reads_snapshots_as_empty_without_migrating(self):
        from factonio import trail

        with isolated_hermes_home():
            path = self._delete_journal_store(drop_snapshots=True)
            before, files = path.read_bytes(), set(path.parent.iterdir())
            self.assertEqual(trail.query_metric_snapshots(), [])
            self.assertEqual(trail.summarize_metric_snapshots()["total"], 0)
            self._assert_untouched(path, before, files)


if __name__ == "__main__":
    unittest.main()
