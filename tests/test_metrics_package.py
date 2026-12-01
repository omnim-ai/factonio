"""`metrics/` subpackage facade and pure `verification.py`: re-exports, legacy names, and call-time seams."""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests._env import isolated_hermes_home

ROOT = Path(__file__).resolve().parent.parent
SUBMODULES = ("kpi", "cards", "card_summaries")
SEAMS = {
    "record_metric_snapshot", "compute_metrics", "default_kanban_db_path", "query_decisions", "summarize_trail",
    "summarize_metric_snapshots", "best_effort", "list_repos", "resolve_default_max_fix_rounds",
    "get_root_hermes_home_path", "list_arena_summaries", "workstream_modes_from_trail",
    "workstream_repos_from_trail", "merged_prs_from_trail", "deterministic_verify_from_trail", "_open_ro",
    "_table_columns", "logger", "read_summary_details",
}
OWNED = {
    "kpi": ("RANGE_SECONDS", "capture_metrics_snapshot", "card_expected_head", "compute_metrics",
            "default_kanban_db_path"),
    "cards": ("thread_cards",),
}
# Names the former ``metrics.py`` imported from other factonio modules; still the very same objects.
LEGACY_REEXPORTS = {
    "arena": ("list_arena_summaries",),
    "config": ("PLUGIN_ID", "WORKER_PROFILE", "get_root_hermes_home_path", "list_repos",
               "resolve_default_max_fix_rounds"),
    "store_kanban": ("chunked_in_query", "open_kanban_ro", "resolve_kanban_db_path", "table_columns"),
    "trail": ("BEST_EFFORT_BUDGET_S", "best_effort", "contains_holdout_reference", "deterministic_verify_from_trail",
              "merged_prs_from_trail",
              "query_decisions", "record_metric_snapshot", "summarize_metric_snapshots", "summarize_trail",
              "workstream_modes_from_trail", "workstream_repos_from_trail"),
    "validators": ("OWNER_REPO_RE", "SLUG_RE", "is_full_sha", "safe_tenant_dirname"),
    "verification": ("BLACKBOX_MODE_LAYER_A_DETERMINISTIC", "aggregate_panel_verdicts", "card_targets",
                     "card_verdict", "classify_phase", "expected_panel_lane_ids", "extract_local_target",
                     "load_panel_lanes", "load_runs_by_task", "local_branch_verification_status",
                     "local_target_from_metadata", "panel_lane", "parse_arena_tag", "parse_panel_tag",
                     "parse_workstream_mode", "summarize_panel", "text_or_none", "valid_layer_a_receipt"),
    "vocabulary": ("INCONCLUSIVE_VERDICTS", "REJECT_VERDICTS", "VERIFY_PHASES"),
}
LEGACY_PRIVATE = {
    "_card_targets": "card_targets", "_card_verdict": "card_verdict", "_extract_local_target": "extract_local_target",
    "_local_target_from_metadata": "local_target_from_metadata", "_panel_lane": "panel_lane",
    "_text_or_none": "text_or_none", "_open_ro": "open_kanban_ro", "_table_columns": "table_columns",
    "_card_expected_head": "card_expected_head", "_REJECT_VERDICTS": "REJECT_VERDICTS",
    "_INCONCLUSIVE_VERDICTS": "INCONCLUSIVE_VERDICTS", "_VERIFY_PHASES": "VERIFY_PHASES",
}
LEGACY_STDLIB = (
    "Any", "Iterable", "Mapping", "Optional", "Path", "Sequence", "closing", "datetime", "logging", "nullcontext",
    "sqlite3", "statistics", "time", "timezone",
)


def _kanban(path: Path) -> Path:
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
        self.assertFalse((ROOT / "metrics.py").exists())
        for name in ("__init__", *SUBMODULES):
            self.assertTrue((ROOT / "metrics" / f"{name}.py").is_file(), name)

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
        self.assertIs(repos.capture_metrics_snapshot, metrics.capture_metrics_snapshot)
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
            tree = ast.parse((ROOT / "metrics" / f"{mod}.py").read_text(encoding="utf-8"))
            bare = sorted({n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in SEAMS})
            self.assertEqual(bare, [], mod)
            via = {
                n.attr for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)
                and getattr(n.value.func, "id", None) == "_facade"
            }
            self.assertTrue(via, mod)
            self.assertLessEqual(via, SEAMS, mod)
            for attr in via:
                self.assertTrue(hasattr(metrics, attr), f"{mod} uses missing seam {attr}")

    def test_kpi_never_imports_arena(self):
        tree = ast.parse((ROOT / "metrics" / "kpi.py").read_text(encoding="utf-8"))
        targets = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertNotIn("arena", targets)


class TestAlternatePackageRoot(unittest.TestCase):
    def test_facade_resolves_under_an_alternate_package_root(self):
        name = "_factonio_metrics_alt_root"
        spec = importlib.util.spec_from_file_location(name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
        assert spec is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)  # bare package root: `__init__` is not executed
        try:
            alt = importlib.import_module(f"{name}.metrics")
            self.assertIs(alt.kpi._facade(), alt)
            self.assertIs(alt.cards._facade(), alt)
            with isolated_hermes_home() as home:
                db = _kanban(home / "kanban.db")
                with mock.patch.object(alt, "summarize_metric_snapshots", return_value={"total": 7}):
                    out = alt.compute_metrics(db, range_key="all", trail_db=home / "trail.db")
                self.assertEqual(out["history"]["snapshot_count"], 7)
                self.assertEqual(out["totals"]["cards"], 1)
        finally:
            for key in [k for k in sys.modules if k == name or k.startswith(name + ".")]:
                del sys.modules[key]


class TestSeamsReachEverySubmodule(unittest.TestCase):
    def test_open_ro_patch_reaches_kpi_and_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _kanban(home / "kanban.db")
            self.assertEqual(metrics.compute_metrics(db, range_key="all", trail_db=home / "t.db")["totals"]["cards"], 1)
            with mock.patch.object(metrics, "_open_ro", return_value=None) as opener:
                self.assertEqual(metrics.compute_metrics(db, range_key="all", trail_db=home / "t.db")["totals"]["cards"], 0)
                self.assertEqual(metrics.thread_cards(db, trail_db=home / "t.db")["cards"], [])
            self.assertGreaterEqual(opener.call_count, 2)

    def test_table_columns_patch_reaches_thread_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _kanban(home / "kanban.db")
            with mock.patch.object(metrics, "_table_columns", wraps=metrics.table_columns) as cols:
                cards = metrics.thread_cards(db, trail_db=home / "t.db")["cards"]
            self.assertEqual([c["id"] for c in cards], ["t1"])
            cols.assert_any_call(mock.ANY, "tasks")

    def test_compute_and_record_patches_reach_capture_snapshot(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = home / "kanban.db"
            with mock.patch.object(metrics, "compute_metrics", return_value={"k": 1}) as compute, \
                    mock.patch.object(metrics, "record_metric_snapshot", return_value={"id": "s"}) as record, \
                    mock.patch.object(metrics, "default_kanban_db_path", return_value=db) as default:
                self.assertEqual(metrics.capture_metrics_snapshot(trail_db=home / "t.db"), {"id": "s"})
            default.assert_called_once_with()
            compute.assert_called_once()
            self.assertEqual(compute.call_args.args, (db,))
            self.assertEqual(record.call_args.args, ({"k": 1},))
            with mock.patch.object(metrics, "record_metric_snapshot", side_effect=RuntimeError("boom")), \
                    self.assertLogs("factonio.metrics", level="WARNING"):
                self.assertIsNone(metrics.capture_metrics_snapshot(db, trail_db=home / "t.db"))

    def test_trail_seams_reach_kpi(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _kanban(home / "kanban.db")
            with mock.patch.object(metrics, "summarize_trail", return_value={"total": 3}), \
                    mock.patch.object(metrics, "query_decisions", side_effect=sqlite3.OperationalError("x")) as q:
                out = metrics.compute_metrics(db, range_key="all", trail_db=home / "t.db")
            self.assertEqual(out["trail"]["decision_count"], 3)
            q.assert_called_once()

    def test_registry_and_arena_seams_reach_cards(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            db = _kanban(home / "kanban.db")
            arenas = [{"arena_id": "ar_1"}]
            with mock.patch.object(metrics, "list_repos", return_value={"acme": {"repo": "o/acme", "max_fix_rounds": 4}}), \
                    mock.patch.object(metrics, "resolve_default_max_fix_rounds", return_value=2), \
                    mock.patch.object(metrics, "list_arena_summaries", return_value=arenas) as arena, \
                    mock.patch.object(metrics, "workstream_modes_from_trail", return_value={"acme": {"kind": "investigate"}}), \
                    mock.patch.object(metrics, "workstream_repos_from_trail", return_value={}), \
                    mock.patch.object(metrics, "merged_prs_from_trail", return_value={"acme": ["m"]}), \
                    mock.patch.object(metrics, "get_root_hermes_home_path", return_value=home / "root"):
                out = metrics.thread_cards(db, trail_db=home / "t.db")
            self.assertEqual(out["arenas"], arenas)
            arena.assert_called_once_with(tenants=["acme"], db_path=db)
            ws = out["workstreams"]["acme"]
            self.assertEqual((ws["kind"], ws["max_fix_rounds"], ws["merged_prs"]), ("investigate", 4, ["m"]))
            self.assertTrue(ws["report_path"].startswith(str(home / "root")))
            with mock.patch.object(metrics, "list_repos", side_effect=OSError("io")), \
                    mock.patch.object(metrics, "logger") as log:
                metrics.thread_cards(db, trail_db=home / "t.db")
            log.debug.assert_called_once()


class TestVerificationSeams(unittest.TestCase):
    _SHA = "a" * 40

    def test_open_kanban_ro_patch_reaches_both_loaders(self):
        from factonio import verification

        with isolated_hermes_home() as home:
            db = _kanban(home / "kanban.db")
            with mock.patch("factonio.verification.open_kanban_ro", return_value=None) as opener:
                self.assertEqual(verification.load_panel_lanes(db), {})
                status = verification.local_branch_verification_status(
                    db, repo="o/r", branch="b", head_sha=self._SHA)
            self.assertEqual(opener.call_count, 2)
            self.assertIn("kanban.db not found", status["reason"])
            with mock.patch("factonio.verification.open_kanban_ro", side_effect=lambda p: _broken()):
                status = verification.local_branch_verification_status(
                    db, repo="o/r", branch="b", head_sha=self._SHA)
                self.assertEqual(verification.load_panel_lanes(db), {})
            self.assertIn("kanban.db unreadable", status["reason"])

    def test_query_decisions_patch_reaches_roster_lookup(self):
        from factonio import verification

        rows = [{"decision": "spawn_verify", "evidence": {"panel_id": "vp_x", "panel_lanes": [
            {"verify_diff_task_id": "d1", "verify_blackbox_task_id": "b1"}]}}]
        with mock.patch("factonio.verification.query_decisions", return_value=rows) as q:
            self.assertEqual(verification.expected_panel_lane_ids("vp_x", [{"tenant": "t"}]), ["d1", "b1"])
        self.assertEqual(q.call_args.kwargs["tenant"], "t")
        for exc in (sqlite3.OperationalError("x"), OSError("x"), ValueError("x")):
            with mock.patch("factonio.verification.query_decisions", side_effect=exc):
                self.assertIsNone(verification.expected_panel_lane_ids("vp_x", []))

    def test_loader_reexports_are_the_store_objects(self):
        from factonio import store_kanban, trail, verification

        self.assertIs(verification.load_runs_by_task, store_kanban.load_runs_by_task)
        self.assertIs(verification.open_kanban_ro, store_kanban.open_kanban_ro)
        self.assertIs(verification.query_decisions, trail.query_decisions)
        self.assertIs(trail.query_decisions_safe, trail.decisions.query_decisions_safe)
        self.assertNotIn("query_decisions_safe", trail.__all__)

    def test_query_decisions_safe_uses_the_trail_facade_seam(self):
        from factonio import trail

        with mock.patch("factonio.trail.query_decisions", return_value=["sentinel"]) as q:
            self.assertEqual(trail.query_decisions_safe(phase="verify", limit=5), ["sentinel"])
        q.assert_called_once_with(tenant=None, phase="verify", limit=5, db_path=None, include_superseded=None)
        with mock.patch("factonio.trail.query_decisions", side_effect=sqlite3.DatabaseError("x")):
            self.assertIsNone(trail.query_decisions_safe())
        with mock.patch("factonio.trail.query_decisions", side_effect=KeyError("x")), self.assertRaises(KeyError):
            trail.query_decisions_safe()


def _broken() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn  # no `tasks` table: every query raises sqlite3.OperationalError


if __name__ == "__main__":
    unittest.main()
