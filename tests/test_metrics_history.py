"""Measurements as of a landing, history API and CLI, and metrics package contracts."""

from __future__ import annotations

import ast
import contextlib
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import time
import unittest
from unittest.mock import ANY
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests.test_trail import _api_client, _no_worker_env, _tools, bulk_trail_rows
from tests.test_verify_panel import _cli, _register
from tests.test_watchdog_metrics_api import _api, _pr_meta, _seed_kanban_db, _seed_unit_cards

from factonio import ledger
from factonio.metrics.history import metrics_history_payload, resolve_since
from tests._landing import landing
from tests._repo_fixtures import seed_review


def _land(i=0, age=0, stream="t1", slug="acme-api"):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(time.time() - age * 86400))
    with mock.patch("factonio.ledger.store.now_iso", return_value=ts):
        return landing(workstream=stream, repo_slug=slug, evidence={"change_id": i + 1})


class TestCaptureAndMetrics(unittest.TestCase):
    def test_compute_metrics_adds_first_pass_rate_and_history_block(self):
        from factonio.metrics import compute_metrics

        with isolated_hermes_home(stores=True) as home:
            empty = compute_metrics(home / "kanban.db")
            self.assertIsNone(empty["rework"]["first_pass_rate"])
            self.assertEqual(empty["history"], {"snapshot_count": 0, "latest_ts": None})

            _seed_kanban_db(home / "kanban.db", time.time())
            m = compute_metrics(home / "kanban.db", range_key="30d")
            for key in ("range", "workstream", "totals", "phases", "verification", "rework", "escapes",
                        "verification_panels", "trail", "history"):
                self.assertIn(key, m)
            self.assertEqual(m["rework"]["cards_with_rework"], 1)
            self.assertEqual(m["rework"]["avg_runs_per_build_card"], 1.5)
            self.assertEqual(m["rework"]["first_pass_rate"], 0.5)

    def test_rates_include_only_votes_reported_by_each_landing(self):
        with isolated_hermes_home(stores=True):
            for i, vote in enumerate(("pass", "reject", "pass", "inconclusive")):
                seed_review(f"review-{i}", {"code": f"c{i}", "behavior": f"b{i}"}, repository="acme/api",
                            head="a" * 40, change=i + 1, verdicts={"code": vote, "behavior": "pass"})
                _land(i)
            points = metrics_history_payload()["snapshots"]
            self.assertEqual([p["code_pass_rate"] for p in points], [1, 0.5, 0.667, 0.5])
            self.assertEqual([p["behavior_pass"] for p in points], [1, 2, 3, 4])
            self.assertEqual(metrics_history_payload(limit=2)["snapshots"], points[-2:])

    def test_landing_survives_kanban_db_reset(self):
        with isolated_hermes_home(stores=True) as home:
            path = home / "kanban.db"
            _seed_kanban_db(path, time.time())
            first = _land()
            before = metrics_history_payload()
            path.unlink()
            self.assertEqual(metrics_history_payload(), before)
            self.assertEqual([r["id"] for r in before["snapshots"]], [first["id"]])

    def test_failed_history_reads_return_unknown_not_an_empty_count(self):
        from unittest.mock import patch
        for error in (sqlite3.OperationalError("read"), OSError("read")):
            with self.subTest(error=error), patch("factonio.metrics.history.event_histories", side_effect=error):
                result = metrics_history_payload()
                self.assertIsNone(result["summary"]["total"])
                self.assertIsNone(result["summary"]["snapshot_count"])
                self.assertEqual(result["unreadable_workstreams"], ["*"])

    def test_history_and_trail_fail_closed_on_an_unusable_ledger_path(self):

        def directory(p: Path) -> None:
            p.mkdir()

        def dangling(p: Path) -> None:
            p.symlink_to(p.parent / "missing.db")

        def corrupt(p: Path) -> None:
            p.write_bytes(b"not sqlite" * 64)

        cases = [("absent", None, 200), ("directory", directory, 503), ("dangling symlink", dangling, 503),
                 ("corrupt", corrupt, 503)]
        if hasattr(os, "mkfifo"):
            cases.append(("fifo", os.mkfifo, 503))
        for name, make, status in cases:
            with self.subTest(name), isolated_hermes_home(fresh=True):
                path = ledger.ledger_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                if make is not None:
                    make(path)
                client = _api_client("factonio_test_history_unusable")
                r = client.get("/api/plugins/factonio/v2/trail")
                self.assertEqual(r.status_code, status, r.text)
                if status == 503:
                    unavailable = metrics_history_payload()
                    self.assertIsNone(unavailable["summary"]["total"])
                    self.assertTrue(unavailable["unreadable_workstreams"])
                    self.assertEqual(r.json()["detail"]["code"], "store_unavailable")
                else:
                    result = metrics_history_payload()
                    self.assertEqual((result["snapshots"], result["summary"]["total"]), ([], 0))
                    self.assertFalse(os.path.lexists(path))  # reads never create the store


class TestMilestoneHooks(unittest.TestCase):
    def test_confirmed_merge_adds_a_history_point_and_queued_merge_does_not(self):
        from factonio import trail
        from tests._repo_fixtures import HEAD_SHA, FakeGh, _pr, auto_policy_gate

        with isolated_hermes_home(stores=True) as home, _no_worker_env(), auto_policy_gate():
            (_register(home, "acme/sample") / ".git").rmdir()  # no readable checkout: the pinned formal_spec gate is skipped
            _seed_kanban_db(home / "kanban.db", time.time())
            from tests._repo_fixtures import seed_review
            for change in (12, 13):
                round_id = ledger.new_id()
                seed_review("acme-sample-i3", dict(code=f"c{change}", behavior=f"b{change}"), repository="acme/sample",
                            round_id=round_id, change=change, unit=f"u{change}", head=HEAD_SHA, verdicts=dict(code="pass", behavior="pass"))
            tools = _tools()
            queued = FakeGh(_pr(), readback={"state": "OPEN", "mergedAt": None, "baseRefName": "main", "headRefOid": HEAD_SHA})
            with mock.patch("factonio.repos._run_gh", queued):
                out = json.loads(tools["factonio_land_change"]["handler"](
                    {"repo": "acme/sample", "change_id": 12, "expected_head_sha": HEAD_SHA, "workstream": "acme-sample-i3"}))
            self.assertTrue(out["queued"])
            self.assertEqual([r["result"] for r in trail.landings()], ["queued"])
            self.assertEqual(metrics_history_payload()["snapshots"], [])

            merged = FakeGh(_pr(), readback={"state": "MERGED", "mergedAt": "2026-11-25T12:00:00Z", "baseRefName": "main", "headRefOid": HEAD_SHA})
            with mock.patch("factonio.repos._run_gh", merged):
                out = json.loads(tools["factonio_land_change"]["handler"](
                    {"repo": "acme/sample", "change_id": 12, "expected_head_sha": HEAD_SHA, "workstream": "acme-sample-i3"}))
            self.assertEqual((out["merged"], out["change_id"]), (True, 12))
            snaps = metrics_history_payload()["snapshots"]
            self.assertEqual(len(snaps), 1)
            snap = snaps[0]
            self.assertEqual(trail.landings()[0]["id"], snap["id"])
            self.assertEqual((snap["source"], snap["repo_slug"], snap["workstream"]), ("merge", "acme-sample", "acme-sample-i3"))
            self.assertEqual(trail.landings()[0]["evidence"]["change_id"], 12)
            self.assertEqual(trail.landings()[0]["evidence"]["head_sha"], HEAD_SHA)
            # Factory-wide KPIs, not scoped to the triggering workstream.
            self.assertEqual(snap["workstreams_total"], 2)  # two with recorded starts, not three board tenants
            merge_rows = [r for r in trail.landings() if r["workstream"] == "acme-sample-i3"]
            self.assertEqual([r["result"] for r in merge_rows], ["merged"])
            self.assertFalse(any(c[:2] == ["pr", "merge"] for c in merged.calls))

    def test_panel_consensus_counts_once_at_landing(self):
        from factonio.orchestrator import evaluate_verification_panel
        from tests._repo_fixtures import seed_panel, seed_check

        with isolated_hermes_home(stores=True) as home:
            _register(home)
            pid = "vp_history"
            seed_panel("t-snap", {"openai": "c1", "google": "c2"}, "b1", panel_id=pid, repository="acme/svc",
                       head="a" * 40, change=9)
            pending = evaluate_verification_panel(panel_id=pid)
            self.assertEqual(pending["consensus"], "pending")
            self.assertNotIn("metrics_snapshot_id", pending)
            self.assertEqual(metrics_history_payload()["snapshots"], [])

            for card_id in ("c1", "c2", "b1"):
                seed_check("t-snap", card_id, "pass")
            unrecorded = evaluate_verification_panel(panel_id=pid, record_trail=False)
            self.assertEqual(unrecorded["consensus"], "pass")
            self.assertEqual(metrics_history_payload()["snapshots"], [])

            ev = evaluate_verification_panel(panel_id=pid)
            self.assertEqual((ev["panel_id"], ev["consensus"], ev["has_disagreement"]), (pid, "pass", False))
            self.assertEqual(metrics_history_payload()["snapshots"], [])
            point = _land(8, stream="t-snap", slug="acme-svc")
            snaps = metrics_history_payload()["snapshots"]
            self.assertEqual([s["id"] for s in snaps], [point["id"]])
            self.assertEqual((snaps[0]["workstream"], snaps[0]["repo_slug"]), ("t-snap", "acme-svc"))
            self.assertEqual((snaps[0]["panels_total"], snaps[0]["panels_pass"]), (1, 1))

            again = evaluate_verification_panel(panel_id=pid)
            self.assertEqual(again["consensus"], "pass")
            self.assertNotIn("metrics_snapshot_id", again)
            self.assertEqual(len(metrics_history_payload()["snapshots"]), 1)

    def test_retro_and_build_decisions_do_not_create_points(self):
        from factonio import trail

        with isolated_hermes_home(stores=True) as home, _no_worker_env():
            _register(home, "acme/api")
            tools = _tools()
            handler = tools["factonio_log_decision"]["handler"]
            plain = json.loads(handler({"decision": "pivot", "why": "The first approach failed", "phase": "build",
                                        "workstream": "acme-api-i9"}))
            self.assertTrue(plain["ok"])
            self.assertNotIn("metrics_snapshot_id", plain)
            self.assertEqual(metrics_history_payload()["snapshots"], [])

            retro = json.loads(handler({
                "decision": "adopt_lint_rule", "phase": "retro", "repo": "acme/api", "workstream": "acme-api-i9",
                "why": "The same defect came back twice", "evidence": {"occurrences": 2},
            }))
            self.assertTrue(retro["ok"])
            self.assertNotIn("metrics_snapshot_id", retro)
            self.assertEqual(metrics_history_payload()["snapshots"], [])
            self.assertEqual(trail.query_decisions(phase="retro")[0]["id"], retro["decision"]["id"])

    def test_retro_prompt_mentions_landing_history(self):
        import factonio

        self.assertIn("hermes factonio metrics --history --json", factonio.RETRO_BLUEPRINT_PROMPT)
        self.assertIn("confirmed landings", factonio.RETRO_BLUEPRINT_PROMPT)
        self.assertTrue(100 < len(factonio.ORCHESTRATOR_PROMPT_SECTION) < 3000)


class TestHistoryApiAndCli(unittest.TestCase):
    def _seed(self) -> list[dict[str, Any]]:
        return [_land(0, 60), _land(1, 10), _land(2, 3, "t2", "acme-web"), _land(3, 1)]

    def test_invalid_workstream_is_refused_like_history(self):
        with isolated_hermes_home():
            for flags in ([], ["--json"]):
                args = ["metrics", "--workstream", "Bad Name", *flags]
                refused = _cli()(*args, "--history")
                self.assertEqual(refused[0], 1)
                self.assertEqual(_cli()(*args), refused)

    def test_history_cli_filters_order_limits_and_metrics_history_block(self):
        with isolated_hermes_home(stores=True) as home:
            _register(home, "acme/api")
            def history(**kw):
                args = [s for k, v in kw.items() for s in ("--" + k, str(v))]
                code, out, err = _cli()("metrics", "--history", "--json", *args)
                self.assertEqual(code, 0, err)
                return json.loads(out)
            empty = history()
            self.assertEqual(empty["snapshots"], [])
            self.assertEqual(empty["summary"]["total"], 0)
            self.assertEqual(empty["filters"]["limit"], 100)

            _seed_kanban_db(home / "kanban.db", time.time())
            seeded = self._seed()
            data = history()
            self.assertEqual(set(data), {"snapshots", "summary", "filters"})
            self.assertEqual([s["id"] for s in data["snapshots"]], [r["id"] for r in seeded])
            self.assertEqual([s["trail_decisions_total"] for s in data["snapshots"]], [18, 20, 22, 24])
            self.assertEqual(data["summary"]["total"], 4)
            self.assertEqual(data["filters"],
                             {"workstream": None, "repo": None, "source": None, "since": None, "since_ts": None, "limit": 100})

            limited = history(**{"limit": 2})
            self.assertEqual([s["id"] for s in limited["snapshots"]], [seeded[2]["id"], seeded[3]["id"]])
            self.assertEqual(limited["summary"]["total"], 4)
            self.assertEqual(
                [s["id"] for s in history(**{"repo": "acme/api"})["snapshots"]],
                [seeded[0]["id"], seeded[1]["id"], seeded[3]["id"]],
            )
            self.assertEqual(
                [s["id"] for s in history(**{"workstream": "t2"})["snapshots"]], [seeded[2]["id"]]
            )
            self.assertEqual(
                [s["id"] for s in history(**{"source": "merge", "since": "30d"})["snapshots"]],
                [seeded[i]["id"] for i in (1, 2, 3)],
            )
            iso = history(**{"since": seeded[1]["ts"]})
            self.assertEqual(len(iso["snapshots"]), 3)
            self.assertEqual(iso["filters"]["since_ts"], seeded[1]["ts"])
            self.assertEqual(len(history(**{"since": "all"})["snapshots"]), 4)
            for bad in ({"limit": 0}, {"limit": 1001}, {"since": "soon"}):
                code, out, _ = _cli()("metrics", "--history", "--json", *[s for k, v in bad.items() for s in ("--" + k, str(v))])
                self.assertEqual((code, json.loads(out)["ok"]), (1, False), bad)
            self.assertEqual(history(limit=1000), {**data, "filters": {**data["filters"], "limit": 1000}})

            m = json.loads(_cli()("metrics", "--json", "--range", "30d")[1])
            for key in ("range", "workstream", "totals", "phases", "verification", "rework", "escapes",
                        "verification_panels", "trail"):
                self.assertIn(key, m)
            self.assertEqual(m["totals"]["workstreams"], 3)
            self.assertEqual(m["rework"]["cards_with_rework"], 1)
            self.assertEqual(m["rework"]["first_pass_rate"], 0.5)
            self.assertEqual(m["history"], {"snapshot_count": 4, "latest_ts": seeded[3]["ts"]})
            self.assertEqual(json.loads(_cli()("metrics", "--json", "--workstream", "t2")[1])["history"]["snapshot_count"], 1)

    def test_cli_metrics_json_and_history(self):

        with isolated_hermes_home(stores=True) as home, _no_worker_env():
            _register(home, "acme/api")
            _seed_kanban_db(home / "kanban.db", time.time())
            run = _cli()

            code, out, _ = run("metrics", "--json")
            self.assertEqual(code, 0)
            data = json.loads(out)
            self.assertEqual(data["range"], "30d")
            self.assertEqual(data["totals"]["workstreams"], 3)
            self.assertEqual(data["history"], {"snapshot_count": 0, "latest_ts": None})

            code, out, _ = run("metrics")
            self.assertEqual(code, 0)
            self.assertIn("Factonio metrics (range=30d)", out)
            self.assertIn("first_pass_rate=50.0%", out)
            self.assertIn("History: 0 landing(s)", out)

            seeded = [_land(i, 3-i, slug="acme-api" if not i else "acme-web") for i in range(3)]
            code, out, _ = run("metrics", "--history", "--json", "--limit", "2")
            self.assertEqual(code, 0)
            hist = json.loads(out)
            self.assertEqual(hist["summary"]["total"], 3)
            self.assertEqual(len(hist["snapshots"]), 2)
            ts = [s["ts"] for s in hist["snapshots"]]
            self.assertEqual(ts, sorted(ts))

            code, out, _ = run("metrics", "--history", "--repo", "acme/api", "--json")
            self.assertEqual([s["id"] for s in json.loads(out)["snapshots"]], [seeded[0]["id"]])
            code, out, _ = run("metrics", "--history", "--since", "7d")
            self.assertEqual(code, 0)
            self.assertIn("Landings: total=3", out)
            self.assertIn("[merge]", out)
            for row in seeded:
                self.assertIn(row["id"], out)

            code, out, err = run("metrics", "--history", "--since", "whenever")
            self.assertEqual(code, 1)
            self.assertIn("Invalid since", err)
            code, out, _ = run("metrics", "--history", "--limit", "0", "--json")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["ok"])



class TestShortRangeHistoryAndCli(unittest.TestCase):
    _AGES = (0.5, 2, 5)  # days: inside 1d, inside 3d, outside both

    def _seed(self) -> list[dict[str, Any]]:
        return [_land(i, age, f"range-{i}") for i, age in enumerate(self._AGES)]

    def test_resolve_since_short_ranges_and_hint(self):
        from datetime import datetime, timezone

        from factonio.metrics.history import resolve_since

        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(resolve_since("1d", now=now), "2026-11-30T12:00:00.000000Z")
        self.assertEqual(resolve_since("3d", now=now), "2026-11-28T12:00:00.000000Z")
        with self.assertRaisesRegex(ValueError, r"Invalid since '2h': expected 1d, 3d, 7d, 30d, 90d, all, or an ISO-8601"):
            resolve_since("2h", now=now)

    def test_history_cli_since_1d_3d_and_422_hint(self):
        with isolated_hermes_home(stores=True) as home:
            _register(home, "acme/api")
            seeded = self._seed()
            for since, want in (("1d", [0]), ("3d", [0, 1]), ("7d", [0, 1, 2])):
                resp = metrics_history_payload(since=since, limit=100)
                self.assertEqual([s["id"] for s in resp["snapshots"]], [seeded[i]["id"] for i in want], since)
                self.assertEqual(resp["filters"]["since"], since)
            self.assertEqual(len(seeded), 3)
            with self.assertRaisesRegex(ValueError, "1d, 3d, 7d, 30d, 90d, all"):
                metrics_history_payload(since="24h")

    def test_cli_short_ranges_default_and_invalid(self):
        with isolated_hermes_home(stores=True) as home, _no_worker_env():
            _register(home, "acme/api")
            _seed_kanban_db(home / "kanban.db", time.time())
            self._seed()
            run = _cli()
            code, out, _ = run("metrics", "--json")
            self.assertEqual((code, json.loads(out)["range"]), (0, "30d"))
            for r in ("1d", "3d"):
                code, out, _ = run("metrics", "--range", r, "--json")
                self.assertEqual((code, json.loads(out)["range"]), (0, r))
            for flag, r, want in (("--since", "1d", 1), ("--since", "3d", 2), ("--range", "1d", 1), ("--range", "3d", 2)):
                code, out, _ = run("metrics", "--history", flag, r, "--json")
                self.assertEqual(code, 0, (flag, r))
                self.assertEqual(json.loads(out)["summary"]["total"], want, (flag, r))
            for bad in ("2d", "1D", " 1d", ""):
                code, _, _ = run("metrics", "--range", bad)
                self.assertNotEqual(code, 0, repr(bad))
            code, _, err = run("metrics", "--history", "--since", "24h")
            self.assertEqual(code, 1)
            self.assertIn("1d, 3d, 7d, 30d, 90d, all", err)
            code, out, _ = run("metrics", "--help")
            self.assertEqual(code, 0)
            self.assertIn("1d,3d,7d,30d,90d,all", out)
            self.assertIn("history: 1d, 3d, 7d, 30d, 90d, all", " ".join(out.split()))


@unittest.skipIf(sys.platform == "win32", "POSIX flock")
class TestHistoryContractFixes(unittest.TestCase):
    def test_history_summary_reports_snapshot_count_independent_of_limit(self):

        with isolated_hermes_home(stores=True) as home, _no_worker_env():
            _register(home, "acme/api")
            run = _cli()
            self.assertEqual(metrics_history_payload()["summary"]["snapshot_count"], 0)
            code, out, _ = run("metrics", "--history", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["summary"]["snapshot_count"], 0)

            for i in range(5):
                _land(i)
            _land(5, stream="t2")

            payload = metrics_history_payload(workstream="t1", limit=2)
            self.assertEqual((len(payload["snapshots"]), payload["summary"]["snapshot_count"]), (2, 5))
            self.assertEqual(metrics_history_payload(limit=2)["summary"]["snapshot_count"], 6)
            code, out, _ = run("metrics", "--history", "--json", "--workstream", "t1", "--limit", "2")
            self.assertEqual(code, 0)
            cli = json.loads(out)
            self.assertEqual((len(cli["snapshots"]), cli["summary"]["snapshot_count"], cli["summary"]["total"]), (2, 5, 5))

    def test_out_of_range_iso_offsets_are_rejected_cleanly(self):

        boundary = ("0001-01-01T00:00:00+02:00", "9999-12-31T23:59:59-02:00")
        with isolated_hermes_home(stores=True) as home, _no_worker_env():
            _register(home, "acme/api")
            _land()
            run = _cli()
            for since in (*boundary, "99999999999d"):
                with self.assertRaisesRegex(ValueError, "Invalid since"):
                    resolve_since(since)
                code, out, err = run("metrics", "--history", "--since", since)
                self.assertEqual(code, 1, since)
                self.assertIn("Invalid since", err)
                self.assertNotIn("Traceback", out + err)
                code, out, _ = run("metrics", "--history", "--since", since, "--json")
                self.assertEqual(code, 1)
                self.assertFalse(json.loads(out)["ok"])
            self.assertEqual(resolve_since("0001-01-01T00:00:00Z"), "0001-01-01T00:00:00.000000Z")
            self.assertEqual(len(metrics_history_payload()["snapshots"]), 1)




class TestTrailReadPathsKeepJournalMode(unittest.TestCase):
    """GET reads open an existing `ledger.db` with ``mode=ro``: never re-journaled, migrated or created."""

    def _delete_journal_store(self, ) -> Path:
        import sqlite3


        from tests._landing import landing
        landing(workstream="ws-u", repo_slug="acme/api", phase="merge",
                           evidence={"change_id": 7}, result="merged")
        path = ledger.ledger_path()
        conn = sqlite3.connect(str(path))
        try:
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
        with isolated_hermes_home(stores=True) as home:
            _seed_unit_cards(home / "kanban.db", [{"id": "t_1", "unit": "auth", "runs": [_pr_meta(7)]}], now)
            path = self._delete_journal_store()
            before, files = path.read_bytes(), set(path.parent.iterdir())
            client = _api()
            for url in ("/v2/insights?range=all", "/v2/workstreams", "/v2/trail?workstream=ws-u"):
                with self.subTest(url=url):
                    resp = client.get(f"/api/plugins/factonio{url}")
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self._assert_untouched(path, before, files)
            body = json.loads(_cli()("metrics", "--json", "--range", "all")[1])
            self.assertEqual(len(metrics_history_payload()["snapshots"]), 1)
            self._assert_untouched(path, before, files)
            self.assertEqual(body["history"]["snapshot_count"], 1)

# --- `metrics/` package facade and pure `verification.py`: re-exports, legacy names, call-time seams --------

SUBMODULES = ("kpi", "cards", "card_summaries")
SEAMS = {
    "compute_metrics", "default_kanban_db_path", "query_decisions", "query_decisions_by_name",
    "summarize_trail",
    "list_repos", "resolve_default_max_retries",
    "get_root_hermes_home_path", "list_arena_summaries", "workstream_modes_from_trail",
    "workstream_repos_from_trail", "merged_prs_from_trail", "check_summaries", "governing_decisions_from_trail",
    "published_changes_from_trail", "read_live_check_progress", "_open_ro", "_table_columns", "logger", "read_summary_details",
    "read_gate_snapshots_for_targets",
}
OWNED = {
    "history": ("metrics_history_payload",),
    "kpi": ("RANGE_SECONDS", "card_expected_head", "compute_metrics",
            "default_kanban_db_path"),
    "cards": ("change_gate_targets", "status_counts", "thread_cards"),
}
# Names the former ``metrics.py`` imported from other factonio modules; still the very same objects.
LEGACY_REEXPORTS = {
    "arena.arena": ("list_arena_summaries",),
    "config.config": ("PLUGIN_ID", "WORKER_PROFILE", "get_root_hermes_home_path", "list_repos",
               "resolve_default_max_retries"),
    "foundation.store_kanban": ("chunked_in_query", "load_runs_by_task", "open_kanban_ro", "resolve_kanban_db_path", "table_columns"),
    "trail": ("contains_holdout_reference", "check_summaries",
              "merged_prs_from_trail", "governing_decisions_from_trail", "published_changes_from_trail",
              "query_decisions", "query_decisions_by_name", "read_gate_snapshots_for_targets", "read_live_check_progress",
              "summarize_trail", "workstream_modes_from_trail", "workstream_repos_from_trail"),
    "foundation.validators": ("OWNER_REPO_RE", "SLUG_RE", "is_full_sha", "safe_workstream_dirname"),
    "verification.panel": ("BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY", "aggregate_panel_verdicts", "card_targets",
                     "classify_phase", "extract_local_target", "local_target_from_metadata", "parse_arena_tag", "parse_panel_tag",
                     "parse_workstream_mode", "summarize_panel", "text_or_none", "valid_mechanical_checks_receipt"),
    "foundation.vocabulary": ("INCONCLUSIVE_VERDICTS", "REJECT_VERDICTS", "VERIFY_PHASES"),
}
LEGACY_PRIVATE = {
    "_card_targets": "card_targets", "_extract_local_target": "extract_local_target",
    "_local_target_from_metadata": "local_target_from_metadata",
    "_text_or_none": "text_or_none", "_open_ro": "open_kanban_ro", "_table_columns": "table_columns",
    "_card_expected_head": "card_expected_head", "_REJECT_VERDICTS": "REJECT_VERDICTS",
    "_INCONCLUSIVE_VERDICTS": "INCONCLUSIVE_VERDICTS", "_VERIFY_PHASES": "VERIFY_PHASES",
}
LEGACY_STDLIB = (
    "Any", "Iterable", "Mapping", "Optional", "Path", "Sequence", "closing", "datetime", "logging", "nullcontext",
    "sqlite3", "statistics", "time", "timezone",
)


def _minimal_kanban(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT, tenant TEXT, session_id TEXT, "
        "skills TEXT, model_override TEXT, provider_override TEXT, block_kind TEXT, created_at REAL, "
        "started_at REAL, completed_at REAL, consecutive_failures INTEGER, result TEXT, body TEXT);"
        "CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, started_at REAL, ended_at REAL, "
        "outcome TEXT, metadata TEXT);"
    )
    conn.execute(
        "INSERT INTO tasks (id, title, assignee, status, tenant, created_at, body) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("t1", "[implement] x", "factonio", "done", "acme", 1.0, ""),
    )
    conn.commit()
    conn.close()
    return path


class TestFacadeSurface(unittest.TestCase):
    def test_monolith_is_gone_and_package_has_every_submodule(self):
        self.assertFalse((PLUGIN_ROOT / "metrics.py").exists())
        for name in ("__init__", *SUBMODULES):
            self.assertTrue((PLUGIN_ROOT / "src/factonio/metrics" / f"{name}.py").is_file(), name)

    def test_owned_names_are_the_submodule_objects(self):
        from factonio import metrics

        for sub, names in OWNED.items():
            for name in names:
                self.assertIs(getattr(metrics, name), getattr(getattr(metrics, sub), name), name)

    def test_reexports_keep_identity_and_all_is_exact(self):
        from factonio import metrics, repos

        for module_name, names in LEGACY_REEXPORTS.items():
            source = importlib.import_module(f"factonio.{module_name}")
            for name in names:
                self.assertIs(getattr(metrics, name), getattr(source, name), name)
        public = {n for names in LEGACY_REEXPORTS.values() for n in names}
        public |= {n for names in OWNED.values() for n in names} | {"logger"}
        self.assertEqual(sorted(metrics.__all__), sorted(public))
        self.assertFalse(hasattr(repos, "capture_metrics_snapshot"))
        namespace: dict = {}
        exec("from factonio.metrics import *", namespace)
        self.assertIn("thread_cards", namespace)
        self.assertNotIn("sqlite3", namespace)

    def test_legacy_private_and_stdlib_names_stay_importable(self):
        from factonio import metrics

        for alias, name in LEGACY_PRIVATE.items():
            self.assertIs(getattr(metrics, alias), getattr(metrics, name), alias)
        for name in LEGACY_STDLIB:
            self.assertTrue(hasattr(metrics, name), name)
        self.assertEqual(metrics.logger.name, "factonio.metrics")

    def test_submodules_reach_seams_only_through_the_facade(self):
        """A bare seam name in a submodule would bind at import time and escape `mock.patch`."""
        from factonio import metrics

        for mod in SUBMODULES:
            tree = ast.parse((PLUGIN_ROOT / "src/factonio/metrics" / f"{mod}.py").read_text(encoding="utf-8"))
            bare = sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in SEAMS})
            self.assertEqual(bare, [], mod)
            via = {
                n.attr for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)
                and getattr(n.value.func, "id", None) == "_facade"
            }
            self.assertEqual(bool(via), mod != "kpi", mod)
            self.assertLessEqual(via, SEAMS, mod)
            for attr in via:
                self.assertTrue(hasattr(metrics, attr), f"{mod} uses missing seam {attr}")

    def test_kpi_never_imports_arena(self):
        tree = ast.parse((PLUGIN_ROOT / "src/factonio/metrics" / "kpi.py").read_text(encoding="utf-8"))
        targets = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertNotIn("arena", targets)


class TestAlternatePackageRoot(unittest.TestCase):
    def test_facade_resolves_under_an_alternate_package_root(self):
        name = "_factonio_metrics_alt_root"
        spec = importlib.util.spec_from_file_location(name, PLUGIN_ROOT / "src/factonio/__init__.py", submodule_search_locations=[str(PLUGIN_ROOT / "src/factonio")])
        assert spec is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(sys.modules[name])  # install the package's own board scope
        try:
            alt = importlib.import_module(f"{name}.metrics")
            self.assertIs(alt.kpi.ledger, importlib.import_module(f"{name}.ledger"))
            self.assertIs(alt.cards._facade(), alt)
            with isolated_hermes_home() as home:
                db = _minimal_kanban(home / "kanban.db")
                for i in range(7):
                    _land(i)
                out = alt.compute_metrics(db, range_key="all")
                self.assertEqual(out["history"]["snapshot_count"], 7)
                self.assertEqual(out["totals"]["cards"], 1)
        finally:
            for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
                del sys.modules[key]


class TestSeamsReachEverySubmodule(unittest.TestCase):
    def test_open_ro_patch_reaches_kpi_and_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _minimal_kanban(home / "kanban.db")
            self.assertEqual(metrics.compute_metrics(db, range_key="all")["totals"]["cards"], 1)
            with mock.patch("factonio.metrics.kpi.open_kanban_ro", return_value=None) as opener:
                self.assertEqual(metrics.compute_metrics(db, range_key="all")["totals"]["cards"], 0)
                opener.assert_called_once_with(db, strict=True)
            with mock.patch.object(metrics, "_open_ro", return_value=None) as opener:
                self.assertEqual(metrics.thread_cards(db)["cards"], [])
                opener.assert_called_once()

    def test_table_columns_patch_reaches_thread_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _minimal_kanban(home / "kanban.db")
            with mock.patch.object(metrics, "_table_columns", wraps=metrics.table_columns) as cols:
                cards = metrics.thread_cards(db)["cards"]
            self.assertEqual([c["id"] for c in cards], ["t1"])
            cols.assert_any_call(mock.ANY, "tasks")

    def test_ledger_seam_reaches_kpi(self):
        from factonio import metrics

        with isolated_hermes_home() as home, mock.patch.object(ledger, "histories", return_value={}) as read:
            self.assertEqual(metrics.compute_metrics(home / "kanban.db")["trail"]["decision_count"], 0)
            read.assert_called_once_with(tuple(ledger.TYPES), damaged=set())

    def test_registry_and_arena_seams_reach_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _minimal_kanban(home / "kanban.db")
            arenas = [{"arena_id": "ar_1"}]
            from tests._repo_fixtures import seed_mode, seed_report
            seed_mode("acme", "investigate", "t_define")
            seed_report("acme", "t_define")
            with mock.patch.object(metrics, "list_repos", return_value={"acme": {"repo": "o/acme", "max_fix_rounds": 4}}), \
                    mock.patch.object(metrics, "resolve_default_max_retries", return_value=2), \
                    mock.patch.object(metrics, "list_arena_summaries", return_value=arenas) as arena, \
                    mock.patch.object(metrics, "workstream_repos_from_trail", return_value={}), \
                    mock.patch.object(metrics, "merged_prs_from_trail", return_value={"acme": ["m"]}), \
                    mock.patch.object(metrics, "get_root_hermes_home_path", return_value=home / "root"):
                out = metrics.thread_cards(db)
            self.assertEqual(out["arenas"], arenas)
            arena.assert_called_once_with(workstreams=["acme"], db_path=db)
            ws = out["workstreams"]["acme"]
            self.assertEqual((ws["mode"], ws["max_retries"], ws["merged_prs"]), ("investigate", 4, ["m"]))
            self.assertEqual((ws["report_exists"], "report_path" in ws), (True, False))
            with mock.patch.object(metrics, "list_repos", side_effect=OSError("io")), \
                    mock.patch.object(metrics, "logger") as log:
                metrics.thread_cards(db)
            log.debug.assert_called_once()


class TestRecordedReportExists(unittest.TestCase):
    """Only a handoff for this investigation counts, regardless of files or Card text."""

    def _exists(self, home: Path, db: Path, body: str = "") -> bool:
        from factonio import metrics

        with mock.patch.object(metrics, "get_root_hermes_home_path", return_value=home / "root"):
            if body:
                with contextlib.closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("UPDATE tasks SET body = ?", (body,))
            ws = metrics.thread_cards(db)["workstreams"]["acme"]
        self.assertNotIn("report_path", ws)
        return ws["report_exists"]

    def test_only_the_recorded_report_counts(self):
        from tests._repo_fixtures import seed_mode, seed_report

        with isolated_hermes_home() as home:
            db = _minimal_kanban(home / "kanban.db")
            seed_mode("acme", "investigate", "t_define")
            real_runs = home / "real-runs"
            run = real_runs / "acme"
            run.mkdir(parents=True)
            (home / "root" / "plugin-data" / "factonio").mkdir(parents=True)
            # A symlinked runs root is the trusted anchor (macOS /tmp -> /private/tmp): it resolves.
            (home / "root" / "plugin-data" / "factonio" / "runs").symlink_to(real_runs, target_is_directory=True)
            outside = home / "elsewhere.md"
            outside.write_text("# forged\n", encoding="utf-8")
            self.assertFalse(self._exists(home, db))  # warm-up: one-off lazy imports/handles are not a per-call leak
            fds = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
            forged = f"- Mode: `investigate`\n- Investigation report path: `{outside}`\n"
            self.assertFalse(self._exists(home, db, forged))  # a card-stamped path is never consulted
            report = run / "investigation.md"
            report.write_text("", encoding="utf-8")
            self.assertFalse(self._exists(home, db))
            report.write_text("# Root cause\n", encoding="utf-8")
            self.assertFalse(self._exists(home, db), "a file alone is not a handoff")
            report.unlink()
            report.symlink_to(outside)
            self.assertFalse(self._exists(home, db))
            report.unlink()
            report.mkdir()
            self.assertFalse(self._exists(home, db))
            report.rmdir()
            os.mkfifo(report)
            self.assertFalse(self._exists(home, db))
            report.unlink()
            run.rename(home / "moved")
            (home / "moved" / "investigation.md").write_text("# Root cause\n", encoding="utf-8")
            run.symlink_to(home / "moved", target_is_directory=True)
            self.assertFalse(self._exists(home, db))
            with self.assertRaisesRegex(ValueError, "not assigned"):
                seed_report("acme", "t_other")
            self.assertFalse(self._exists(home, db))
            seed_report("acme", "t_define")
            self.assertTrue(self._exists(home, db))
            run.unlink()
            self.assertTrue(self._exists(home, db, "edited after handoff"))
            if fds is not None:
                self.assertEqual(len(os.listdir("/proc/self/fd")), fds)


class TestVerificationSeams(unittest.TestCase):
    _SHA = "a" * 40

    def test_panel_and_local_review_need_no_board(self):
        from factonio.orchestrator import evaluate_verification_panel
        from factonio.repos.round_scope import round_records
        from tests._repo_fixtures import _register, seed_panel

        with isolated_hermes_home() as home:
            _register(home)
            rid = seed_panel("t", {"anthropic": "c", "openai": "d"}, "b", panel_id="vp_x", repository="acme/svc",
                             branch="feature", head=self._SHA, verdicts=dict.fromkeys("cdb", "pass"))
            with mock.patch("factonio.foundation.store_kanban.open_kanban_ro", side_effect=OSError) as opener:
                self.assertTrue(round_records("acme/svc", "acme-svc", None)[1][rid].passed)
                self.assertTrue(evaluate_verification_panel(panel_id="vp_x", record_trail=False)["merge_allowed"])
            opener.assert_not_called()

    def test_unavailable_records_stop_roster_lookup(self):
        from factonio import ledger
        from factonio.orchestrator import evaluate_verification_panel

        with mock.patch.object(ledger, "read", side_effect=ledger.LedgerUnavailable("unreadable")) as read:
            with self.assertRaisesRegex(ledger.LedgerUnavailable, "unreadable"):
                evaluate_verification_panel(panel_id="vp_x", workstream="t")
        read.assert_called_once_with("t")

    def test_loader_reexports_are_the_store_objects(self):
        from factonio.foundation import store_kanban
        from factonio import metrics, trail

        self.assertIs(metrics._open_ro, store_kanban.open_kanban_ro)
        self.assertIs(metrics.query_decisions, trail.query_decisions)
        self.assertIs(trail.query_decisions_safe, trail.decisions.query_decisions_safe)
        self.assertNotIn("query_decisions_safe", trail.__all__)

    def test_query_decisions_safe_uses_the_supplied_reader(self):
        from factonio import trail

        q = mock.Mock(return_value=["sentinel"])
        self.assertEqual(trail.query_decisions_safe(query_fn=q, phase="verify", limit=5), ["sentinel"])
        q.assert_called_once_with(phase="verify", limit=5)
        q.side_effect = ledger.LedgerUnavailable("x")
        self.assertIsNone(trail.query_decisions_safe(query_fn=q))
        q.side_effect = KeyError("x")
        with self.assertRaises(KeyError):
            trail.query_decisions_safe(query_fn=q)


def _broken() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn  # no `tasks` table: every query raises sqlite3.OperationalError



# Ported verbatim from the Define `repro/test_merged_pr_verify_parent_folding.py` (module imports shared).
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


def _seed_merged_verify_parent_cards(
    db_path: Path,
    workstream: str,
    *,
    child_status: str = "blocked",
    child_block_kind: str | None = "transient",
    child_result: str | None = "Build failed before opening PR",
    verify_verdict: str = "pass",
    child_body: str = "",
) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    now_ts = time.time()
    rows: list[dict[str, Any]] = [
        {
            "id": "t_b5f745bb",
            "title": "[build] Unit 2",
            "status": "done",
            "skill": "factonio:build",
            "offset": 0,
            "meta": {"repo": "omnim-ai/factonio", "pr_number": 192},
        },
        {
            "id": "t_22df9d0f",
            "title": "[verify:code] omnim-ai/factonio#192",
            "status": "done",
            "skill": "factonio:verify-code",
            "offset": 10,
            "meta": {"verdict": verify_verdict},
        },
        {
            "id": "t_4a95dc08",
            "title": "[verify:behavior] omnim-ai/factonio#192",
            "status": "done",
            "skill": "factonio:verify-behavior",
            "offset": 15,
            "meta": {"verdict": "pass"},
        },
        {
            "id": "t_87e621d3",
            "title": "[build] Unit 3",
            "status": child_status,
            "block_kind": child_block_kind,
            "result": child_result,
            "skill": "factonio:build",
            "offset": 60,
            "body": child_body,
        },
    ]
    links = [
        ("t_b5f745bb", "t_22df9d0f"),
        ("t_b5f745bb", "t_4a95dc08"),
        ("t_22df9d0f", "t_87e621d3"),
        ("t_4a95dc08", "t_87e621d3"),
    ]
    with connect_closing(db_path=db_path) as conn:
        for row in rows:
            created = now_ts - 1000 + row["offset"]
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills,"
                " block_kind, result, created_at, started_at, body)"
                " VALUES (?, ?, 'factonio', ?, ?, 'sess_repro_vp', ?, ?, ?, ?, ?, ?)",
                (
                    row["id"],
                    row["title"],
                    row["status"],
                    workstream,
                    json.dumps([row["skill"]]),
                    row.get("block_kind"),
                    row.get("result"),
                    created,
                    created,
                    row.get("body", ""),
                ),
            )
            meta = row.get("meta")
            if meta is not None:
                conn.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                    " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (row["id"], created, created + 5, json.dumps(meta)),
                )
        for parent_id, child_id in links:
            conn.execute(
                "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                (parent_id, child_id),
            )
        conn.commit()


class TestMergedPrVerifyParentFolding(unittest.TestCase):
    """A pre-PR Build child of a merged PR's verify cards must not fold into the merged PR unit."""

    def test_blocked_pre_pr_child_of_merged_pr_verify_cards_counts_as_unresolved_attention(self):
        from factonio import metrics

        with isolated_hermes_home(stores=True) as home:
            workstream = "ws-merged-vp"
            _seed_merged_verify_parent_cards(home / "kanban.db", workstream)
            from tests._landing import landing
            landing(
                workstream=workstream,
                repo_slug="omnim-ai/factonio",
                evidence={"repo": "omnim-ai/factonio", "change_id": 192},
                result="merged",
            )
            res = metrics.thread_cards(home / "kanban.db", workstream=workstream)
            self.assertEqual(res["workstreams"][workstream]["merged_prs"], [{"repo": "omnim-ai/factonio", "number": 192, "ts": ANY}])
            self.assertEqual(res["counts"]["unresolved_attention"], 1)

            client = _client(_load_plugin_api("factonio_repro_merged_vp"))
            r_status = client.get("/api/plugins/factonio/status")
            self.assertEqual(r_status.status_code, 200, r_status.text)
            self.assertEqual(r_status.json()["counts"]["unresolved_attention"], 1)

    def test_open_pr_verify_parent_fix_round_still_inherits_and_supersedes_reject(self):
        from factonio import metrics

        with isolated_hermes_home(stores=True) as home:
            workstream = "ws-open-vp"
            _seed_merged_verify_parent_cards(
                home / "kanban.db",
                workstream,
                child_status="running",
                child_block_kind=None,
                child_result=None,
                verify_verdict="reject",
            )
            res = metrics.thread_cards(home / "kanban.db", workstream=workstream)
            self.assertEqual(res["workstreams"][workstream]["merged_prs"], [])
            self.assertEqual(res["counts"]["unresolved_attention"], 0)



def _mp_card(cid: str, phase: str, *, pr: int | None = None, parents: tuple[str, ...] = (), **extra: Any) -> dict[str, Any]:
    card: dict[str, Any] = {"id": cid, "phase": phase, "status": "done", "workstream": "ws", "parents": list(parents), **extra}
    if pr is not None:
        card["pr"] = {"repo": "Acme/API", "number": pr}
    return card


class TestMergedPrParentInheritanceCore(unittest.TestCase):
    """Pure-core parity with desktop ``canUseInheritedKey``: targetless Build never joins a merged PR unit."""

    MERGED = ({"repo": "acme/api", "number": 9},)

    def _key(self, card_id: str, cards: list[dict[str, Any]], merged: Any = ()) -> str:
        from factonio.metrics.cards import _card_unit_key

        by_id = {c["id"]: c for c in cards}
        return _card_unit_key(by_id[card_id], by_id, merged_prs=merged)

    def _board(self, build: str, code: str, unit: str | None = None, **kid: Any) -> list[dict[str, Any]]:
        stamp = {"unit": unit} if unit else {}
        kid.setdefault("parents", ("vc",))
        return [
            _mp_card("b", build, pr=9, created_at=1, **stamp),
            _mp_card("vc", code, pr=9, created_at=2, verdict="pass", parents=("b",), **stamp),
            _mp_card("k", build, created_at=3, **{"status": "running", **stamp, **kid}),
        ]

    def test_verify_and_build_parents_across_eras_and_stamps(self):
        for build in ("implement", "build"):
            for code in ("verify-diff", "verify-code"):
                for unit in (None, "u1"):
                    for parents in (("vc",), ("b",)):
                        with self.subTest(build=build, code=code, unit=unit, parents=parents):
                            cards = self._board(build, code, unit, parents=parents)
                            legacy = "card:k" if parents == ("b",) and not unit else "pr:acme/api#9"
                            self.assertEqual(self._key("k", cards), legacy)
                            self.assertEqual(self._key("k", cards, self.MERGED), "card:k")
                            self.assertEqual(self._key("k", cards, iter(self.MERGED)), "card:k")
                            self.assertEqual(self._key("k", cards, [{"repo": "acme/api", "number": 8}]), legacy)

    def test_targetless_verify_settles_and_verify_of_child_joins_child(self):
        cards = self._board("build", "verify-code") + [
            _mp_card("tv", "verify-behavior", created_at=4, status="blocked", parents=("b",)),
            _mp_card("kv", "verify-code", created_at=5, verdict="reject", parents=("k",)),
        ]
        self.assertEqual(self._key("tv", cards, self.MERGED), "pr:acme/api#9")
        self.assertEqual(self._key("kv", cards, self.MERGED), "card:k")

    def test_multi_hop_and_multi_parent_fall_through(self):
        base = self._board("build", "verify-code")[:2] + [
            _mp_card("o", "verify-code", pr=10, created_at=1, verdict="reject"),
            _mp_card("h", "verify-code", created_at=2, parents=("b",)),
            _mp_card("d", "verify-code", created_at=2),
        ]

        def with_parents(*parents: str) -> list[dict[str, Any]]:
            return base + [_mp_card("k", "build", created_at=3, status="running", parents=parents)]

        self.assertEqual(self._key("k", with_parents("h"), self.MERGED), "card:k")
        self.assertEqual(self._key("k", with_parents("h")), "pr:acme/api#9")
        self.assertEqual(self._key("k", with_parents("vc", "o"), self.MERGED), "pr:acme/api#10")
        self.assertEqual(self._key("k", with_parents("o", "vc"), self.MERGED), "pr:acme/api#10")
        self.assertEqual(self._key("k", with_parents("d", "vc", "h"), self.MERGED), "card:k")
        self.assertEqual(self._key("k", with_parents("d", "o")), "pr:acme/api#10")

    def test_deep_and_cyclic_chains_stay_iterative(self):
        chain = [_mp_card(f"t_{i}", "verify-code", parents=(f"t_{i + 1}",)) for i in range(3000)]
        chain.append(_mp_card("t_3000", "build", pr=9))
        chain.insert(0, _mp_card("kid", "build", parents=("t_0",)))
        self.assertEqual(self._key("kid", chain), "pr:acme/api#9")
        self.assertEqual(self._key("kid", chain, self.MERGED), "card:kid")
        self.assertEqual(self._key("t_0", chain, self.MERGED), "pr:acme/api#9")
        cyc = [_mp_card("x", "build", parents=("y",)), _mp_card("y", "verify-code", parents=("x",))]
        self.assertEqual((self._key("x", cyc, self.MERGED), self._key("y", cyc, self.MERGED)), ("card:x", "card:x"))

    def test_unresolved_attention_counts_blocked_triage_needs_input_children(self):
        from factonio.metrics.cards import _unresolved_attention_count

        kids = ({"status": "blocked", "block_kind": "transient"}, {"status": "triage"}, {"status": "blocked", "block_kind": "needs_input"})
        for build in ("implement", "build"):
            for kid in kids:
                for parents in (("vc",), ("b",)):
                    with self.subTest(build=build, kid=kid, parents=parents):
                        cards = self._board(build, "verify-code", "u1", parents=parents, **kid)
                        merged = {"ws": self.MERGED}
                        self.assertEqual(_unresolved_attention_count(cards, merged_prs_by_workstream=merged), 1)
        open_retry = self._board("build", "verify-code")
        open_retry[1]["verdict"] = "reject"
        self.assertEqual(_unresolved_attention_count(open_retry, merged_prs_by_workstream={"ws": ()}), 0)
        self.assertEqual(_unresolved_attention_count(open_retry, merged_prs_by_workstream={"ws": self.MERGED}), 0)


def _panel_body(vendor: str) -> str:
    return f"- Verification panel: `vp_abc123` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n\n## Unit\nx\n"


class TestCardVendorField(unittest.TestCase):
    """The Card projection emits an additive, barrier-scrubbed ``vendor`` (panel stamp first, else inferred)."""

    INFERRED = (
        ("anthropic", "claude-opus-4-5", "anthropic"),
        ("openai", "gpt-5", "openai"),
        ("vertex", "gemini-2.5-pro", "google"),
        ("openrouter", "openai/gpt-5", "openai"),
        ("nous", "anthropic/claude-sonnet-4", "anthropic"),
        ("bedrock", "us.anthropic.claude-3-7-sonnet", "anthropic"),
        ("openrouter", "mystery-model", None),
        ("auto", None, None),
        (None, None, None),
        ("", "", None),
    )

    def test_unassigned_cards_infer_vendor_and_fail_closed(self):
        from factonio.metrics import cards

        for provider, model, want in self.INFERRED:
            with self.subTest(provider=provider, model=model):
                self.assertEqual(cards._barrier_str(cards.infer_model_vendor(provider, model)), want)
        with isolated_hermes_home(stores=True) as home:
            self._seed(home / "kanban.db", time.time())
            for tainted in ("holdout/x", "my-holdout/vendor"):
                with mock.patch.object(cards, "infer_model_vendor", return_value=tainted):
                    rows = cards.thread_cards(home / "kanban.db", workstream="ws-v")["cards"]
                    self.assertEqual([row["vendor"] for row in rows], [None] * 6)

    def _seed(self, db: Path, now: float) -> None:
        from tests.test_watchdog_metrics_api import _kanban_conn

        verify = json.dumps(["factonio:verify-code"])
        rows = [
            ("t_std", verify, "vertex", "gemini-2.5-pro", "## Unit\nx\n"),
            ("t_router", verify, "openrouter", "openai/gpt-5", ""),
            ("t_lane", verify, "anthropic", "claude-opus-4-5", _panel_body("openai")),
            ("t_taint", verify, "anthropic", "claude-opus-4-5", _panel_body("holdout")),
            ("t_unknown", verify, None, None, ""),
            ("t_build", json.dumps(["factonio:build"]), "bedrock", "us.anthropic.claude-3-7-sonnet", ""),
        ]
        with _kanban_conn(db) as conn:
            for i, (tid, skills, provider, model, body) in enumerate(rows):
                conn.execute(
                    "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, body,"
                    " provider_override, model_override) VALUES (?, ?, 'factonio', 'running', 'ws-v', 'sess_v', ?, ?, ?, ?, ?)",
                    (tid, f"[card] {tid}", skills, now - 100 + i, body, provider, model),
                )

    def test_cards_projection_emits_vendor_and_preserves_existing_fields(self):
        from factonio import metrics

        want = {
            "t_std": ("google", None, "vertex", "gemini-2.5-pro"),
            "t_router": ("openai", None, "openrouter", "openai/gpt-5"),
            # Neither a plausible nor a tainted stamp creates a panel assignment.
            "t_lane": ("anthropic", None, "anthropic", "claude-opus-4-5"),
            "t_taint": ("anthropic", None, "anthropic", "claude-opus-4-5"),
            "t_unknown": (None, None, None, None),
            "t_build": ("anthropic", None, "bedrock", "us.anthropic.claude-3-7-sonnet"),
        }
        with isolated_hermes_home(stores=True) as home:
            self._seed(home / "kanban.db", time.time())
            direct = {c["id"]: c for c in metrics.thread_cards(home / "kanban.db", workstream="ws-v")["cards"]}
        for tid, (vendor, panel_vendor, provider, model) in want.items():
            with self.subTest(card=tid):
                card = direct[tid]
                self.assertEqual(
                    (card["vendor"], card["panel_vendor"], card["provider"], card["model"]),
                    (vendor, panel_vendor, provider, model),
                )
        self.assertNotIn("holdout", json.dumps(direct["t_taint"]).lower())


class TestSingleSnapshotHistoryAndUnwindowedKpi(unittest.TestCase):
    def test_history_payload_reads_one_connection_and_never_tears_under_a_concurrent_append(self):
        from factonio.metrics import history

        with isolated_hermes_home(stores=True):
            for i in range(3):
                _land(i)
            with mock.patch.object(ledger, "histories", wraps=ledger.histories) as op:
                payload = metrics_history_payload(limit=1000)
            self.assertEqual(op.call_count, 1)
            self.assertEqual(payload["summary"]["total"], len(payload["snapshots"]))
            self.assertEqual(payload["summary"]["latest"]["id"], payload["snapshots"][-1]["id"])
            real = history._point

            def append_then_summarize(*args: Any, **kwargs: Any) -> dict[str, Any]:
                if args[0]["id"] == payload["snapshots"][-1]["id"]:
                    _land(9)
                return real(*args, **kwargs)

            with mock.patch.object(history, "_point", side_effect=append_then_summarize):
                payload = metrics_history_payload(limit=1000)
            self.assertEqual(payload["summary"]["total"], len(payload["snapshots"]))
            self.assertEqual(payload["summary"]["latest"]["id"], payload["snapshots"][-1]["id"])
            self.assertEqual(metrics_history_payload()["summary"]["total"], len(payload["snapshots"]) + 1)

    def test_mechanical_checks_kpi_rows_survive_over_500_newer_verify_rows(self):
        from factonio import trail
        from factonio.metrics import kpi

        with isolated_hermes_home(stores=True) as home:
            seed_review("ws", {"code": "t_d"}, repository="acme/api", head="a" * 40, change=7, verdicts={"code": "pass"},
                        mechanical_checks_receipt=dict(ran=True, ok=True, hooks_ok=True))
            bulk_trail_rows(ledger.ledger_path(), 600, workstream="ws")
            self.assertEqual(trail.query_decisions(workstream="ws", phase="verify", limit=500)[-1]["decision"], "change_gate")
            result = kpi.compute_metrics(home / "kanban.db", workstream="ws", range_key="all")
            self.assertEqual(result["verification"]["behavior"]["mechanical_only"], 1)
            self.assertEqual(result["verification"]["code"]["pass"], 1)


if __name__ == "__main__":
    unittest.main()
