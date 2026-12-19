"""`GET /v2/insights/detail` (`projections/performance.py`, `projections/insights.py`): strict snapshot,
point, cursor and key tokens; contributor pages whose union equals the summary point under ties; phase, route/model
and hook breakdowns; single-contributor statistics, call distributions, throughput and hooks; stale snapshots after
a scoped mutation; retention; and the read-only, scoped read path."""

from __future__ import annotations

import json
import time
import unittest
from contextlib import ExitStack
from typing import Any, Optional
from unittest import mock
from urllib.parse import urlencode

from tests._env import isolated_hermes_home
from tests._mechanical_verify import MECHANICAL_CHECKS, _receipt
from tests.test_insights_performance_summary import (_UNEXECUTED, _formal_receipt, _observe, _seed_card, _series,
                                                     _summary, _unexecuted)
from tests.test_watchdog_metrics_api import _api, _kanban_conn, _write_registry

from factonio.metrics import observation as obs  # noqa: E402
from factonio.metrics import observation_store as store  # noqa: E402
from factonio.projections import insights, memo  # noqa: E402
from factonio.projections import performance as pf  # noqa: E402

URL = "/api/plugins/factonio/v2/insights"
DAY_S = 86_400


def _worker(identity: str, ended_s: float, wall: float, summary: Optional[obs.RunSummary] = None,
            phase: str = "build", route: str = "anthropic") -> tuple[pf.WorkerRun, Optional[obs.RunSummary], str]:
    return pf.WorkerRun(identity, "ws", phase, ended_s - wall, ended_s, None), summary, route


def _calls(*pairs: tuple[Optional[float], Optional[int]]) -> list[obs.CallRow]:
    return [obs.CallRow(1.0 + i, d, o, "anthropic", "m", o is None, False) for i, (d, o) in enumerate(pairs)]


def _numbers(value: Any) -> list[float]:
    if isinstance(value, dict):
        return [x for v in value.values() for x in _numbers(v)]
    if isinstance(value, list):
        return [x for v in value for x in _numbers(v)]
    return [value] if isinstance(value, (int, float)) and not isinstance(value, bool) else []


class TestPerformanceDetailCore(unittest.TestCase):
    def test_performance_detail_request_tokens_are_strict(self):
        token = "p2.1000." + "a" * 32 + "." + "c" * 16
        self.assertEqual((pf.snapshot_cut(token, 1000), pf.snapshot_scope(token)), (1000, "c" * 16))
        malformed = ("", "p2.1000", "p1.1000." + "a" * 32, "p2.1000." + "a" * 32, "p3" + token[2:],
                     "p2.01000." + "a" * 32 + "." + "c" * 16, token.upper(), token + "c", token[:-1],
                     "p2.-1." + "a" * 32 + "." + "c" * 16, " " + token, token + "\n")
        for bad in (*malformed, token.replace("1000", "1001")):  # and a future cut
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pf.snapshot_cut(bad, 1000)
        self.assertEqual([pf.snapshot_scope(bad) for bad in malformed], [None] * len(malformed))
        self.assertEqual((pf.start_ms("0"), pf.start_ms("1796810400000")), (0, 1_796_810_400_000))
        for bad in ("", "01", "-1", "+1", "1.0", " 1", "1e3", "１", "0x10", "9" * 17):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pf.start_ms(bad)
        key = pf.contributor_key("t1#1")
        self.assertTrue(pf.valid_key(key) and key != pf.contributor_key("t1#2") and "t1" not in key)
        self.assertFalse(any(pf.valid_key(k) for k in ("", key.upper(), key + "0", "t1#1")))

    def test_performance_detail_page_union_equals_summary_under_ties(self):
        values = [30.0] * 17 + [10.0] * 15 + [20.0] * 13  # 45 runs, three tied values, one bucket
        runs = [_worker(f"t{i}#1", 1_000 + i, v, _summary(1, output=7, seconds=1.0)) for i, v in enumerate(values)]
        point = (0, 2_000_000)
        contributors = pf.ordered(pf.worker_contributors(runs, "run_seconds", point, 2_000_000))
        observations = [o for run, summary, _ in runs for o in pf.run_observations(run, summary)]
        summary_point = pf.series("run_seconds", "seconds", observations, pf.Window([point], 2_000_000, None),
                                  False)["points"][0]
        snapshot, seen, cursor, pages = "p1.2000000." + "b" * 32, [], None, 0
        while True:
            offset = pf.cursor_offset(cursor, (snapshot, "run_seconds", 0), contributors) if cursor else 0
            page = pf.detail_page(contributors, snapshot=snapshot, metric="run_seconds", point=point, offset=offset)
            self.assertEqual({k: page[k] for k in ("count", "median", "p90")},
                             {k: summary_point[k] for k in ("count", "median", "p90")})
            seen += page["contributors"]
            pages += 1
            cursor = page["next_cursor"]
            if cursor is None:
                break
        self.assertEqual((pages, len(seen), len({r["key"] for r in seen})), (3, 45, 45))
        self.assertEqual(sorted(r["value"] for r in seen), sorted(values))
        self.assertEqual(seen, sorted(seen, key=lambda r: (-r["value"], r["key"])))
        self.assertEqual({r["card_id"] for r in seen}, {f"t{i}" for i in range(45)})
        bound = (snapshot, "run_seconds", 0)
        good = pf.detail_page(contributors, snapshot=snapshot, metric="run_seconds", point=point, offset=0)["next_cursor"]
        self.assertEqual(pf.cursor_offset(good, bound, contributors), 20)
        for bad in ("", "0." + "0" * 24, good.replace("20.", "21."), good.replace("20.", "40."), good[:-1] + "x",
                    f"60.{good.split('.')[1]}", good + " "):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pf.cursor_offset(bad, bound, contributors)
        for other in ((snapshot[:-1] + "c", "run_seconds", 0), (snapshot, "call_seconds", 0), (snapshot, "run_seconds", 1)):
            with self.subTest(other=other), self.assertRaises(ValueError):
                pf.cursor_offset(good, other, contributors)

    def test_performance_detail_worker_breakdowns_sort_by_median_then_label(self):
        runs = [_worker("a#1", 100, 40, phase="build"), _worker("b#1", 101, 10, phase="design", route="openai"),
                _worker("c#1", 102, 30, phase="design"), _worker("d#1", 103, 99, phase="build"),
                _worker("e#1", 104, 5, phase="build")]
        contributors = pf.worker_contributors(runs, "run_seconds", (0, 1_000_000), 1_000_000)
        groups = pf.worker_groups(contributors)
        self.assertEqual([(g["by"], g["label"], g["count"], g["median"]) for g in groups],
                         [("phase", "build", 3, 40.0), ("phase", "design", 2, 20.0),
                          ("route_model", "anthropic / unknown", 4, 35.0), ("route_model", "openai / unknown", 1, 10.0)])
        self.assertEqual({(g["kind"], g["optional"]) for g in groups}, {(None, None)})
        self.assertEqual(sum(g["count"] for g in groups if g["by"] == "phase"), 5)
        self.assertEqual(pf.worker_contributors(runs, "run_seconds", (0, 1_000_000), 101_999), contributors[:2])
        self.assertEqual(pf.worker_contributors(runs, "output_tokens_per_call", (0, 1_000_000), 1_000_000), [])

    def test_performance_detail_same_throughput_tells_longer_output_from_slower_processing(self):
        short = _summary(1, output=120, seconds=2.0)
        long = _summary(1, output=600, seconds=10.0)
        self.assertEqual((pf.tokens_per_second(short), pf.tokens_per_second(long)), (60.0, 60.0))
        for summary in (None, _summary(0), _summary(2, output=10, seconds=1.0, lost=1),
                        _summary(2, output=10, seconds=1.0, output_calls=1), _summary(1, output=10, seconds=0.0)):
            with self.subTest(summary=summary):
                self.assertIsNone(pf.tokens_per_second(summary))

    def test_performance_detail_call_distributions_need_a_complete_retained_series(self):
        calls = _calls((2.0, 120), (10.0, 600), (4.0, 300))
        self.assertEqual(pf.call_distributions("ok", calls), [
            {"metric": "call_seconds", "count": 3, "median": 4.0, "p90": 10.0, "max": 10.0},
            {"metric": "output_tokens", "count": 3, "median": 300.0, "p90": 600.0, "max": 600.0}])
        self.assertEqual([d["metric"] for d in pf.call_distributions("ok", _calls((2.0, None), (1.0, 5)))],
                         ["call_seconds"])
        self.assertEqual([d["metric"] for d in pf.call_distributions("ok", _calls((None, 7), (1.0, 5)))],
                         ["output_tokens"])
        for state in ("partial", "expired", "unavailable", "empty"):
            self.assertEqual(pf.call_distributions(state, calls), [])

    def test_performance_detail_throughput_and_distributions_are_gaps_when_they_overflow(self):
        self.assertIsNone(pf.tokens_per_second(_summary(1, output=10_000_000, seconds=1e-320)))
        self.assertEqual(pf.tokens_per_second(_summary(1, output=100, seconds=2.0)), 50.0)
        self.assertEqual(pf._group("hook", "f", [1e308, 1e308])["median"], 1e308)
        self.assertEqual(pf.call_distributions("ok", _calls((1e308, 1), (1e308, 1)))[0]["median"], 1e308)

    def test_performance_detail_overlapping_formal_hooks_stay_named_and_apart(self):
        receipt = pf.receipt_fact("decision:d", 5, "pass", _formal_receipt())._replace(link=("ws", "t1"))
        self.assertEqual([(h.name, h.kind, h.optional, h.seconds) for h in receipt.hooks],
                         [("arch", "architecture", False, None), ("props", "property_test", False, None),
                          ("f1", "formal_spec", False, 11.0), ("f2", "formal_spec", True, 17.0)])
        cards = [{"id": "t1", "workstream": "ws"}]
        board = pf.card_board(cards, {"ws": "acme-api"}, "acme-api")
        [formal] = pf.receipt_contributors([receipt], board, "formal_seconds", (0, 10), 10)
        self.assertEqual((formal.value, formal.card_id, formal.phase, formal.route), (28.0, "t1", None, None))
        self.assertEqual(pf.card_board(cards, {"ws": "acme-api"}, None), board)
        for other, repos, scope in (([{"id": "t1", "workstream": "other"}], {"other": "acme-api"}, "acme-api"),
                                    (cards, {"ws": "acme-web"}, "acme-api"),  # attributed elsewhere
                                    (cards, {"ws": None}, "acme-api"),  # conflicting or unproven
                                    (cards, {"ws": None}, None), (cards, {}, None)):
            with self.subTest(repos=repos, scope=scope):
                self.assertEqual(pf.receipt_contributors([receipt], pf.card_board(other, repos, scope),
                                                         "formal_seconds", (0, 10), 10)[0].card_id, None)
        self.assertEqual([(g["label"], g["median"], g["optional"]) for g in pf.hook_groups([formal], "formal_seconds")],
                         [("f2", 17.0, True), ("f1", 11.0, False)])
        payload = pf.contributor_payload(formal, snapshot="s", metric="formal_seconds", start=0, call_state=None,
                                         calls=[])
        self.assertEqual(payload["statistics"], {"mechanical_seconds": 20.0, "formal_seconds": 28.0})
        self.assertEqual([h["seconds"] for h in payload["hooks"]], [11.0, 17.0])
        self.assertEqual((payload["call_state"], payload["distributions"], payload["tokens_per_second"]), (None, [], None))
        [wall] = pf.receipt_contributors([receipt], board, "mechanical_seconds", (0, 10), 10)
        self.assertEqual(len(pf.contributor_payload(wall, snapshot="s", metric="mechanical_seconds", start=0,
                                                    call_state=None, calls=[])["hooks"]), 4)
        dup = _formal_receipt()
        dup["optional_hook_results"] = [{**dup["optional_hook_results"][0], "name": "f1"}]
        self.assertEqual(pf.receipt_hooks(dup), ())
        failed = pf.receipt_hooks(_formal_receipt(formal=((11.0, True), (17.0, False))))
        self.assertEqual([h.name for h in failed], ["arch", "props", "f1"])

    def test_performance_detail_hooks_are_only_executed_passing_checks(self):
        names = {"failed hook": "f1", "skipped optional Formal hook": "f2", "not-run hook": "f2"}
        for label in _UNEXECUTED:
            with self.subTest(label=label):
                hooks = [h.name for h in pf.receipt_hooks(_unexecuted(label))]
                self.assertEqual(hooks, [h for h in ("arch", "props", "f1", "f2") if h != names.get(label)])
        for change in ({"status": "skipped"}, {"status": "pending"}, {"status": "fail"}, {"ran": "yes"}):
            with self.subTest(change=change):
                receipt = _formal_receipt()
                receipt["optional_hook_results"][0].update(change)
                self.assertEqual([h.name for h in pf.receipt_hooks(receipt)], ["arch", "props", "f1"])

    def test_performance_detail_snapshot_digests_receipt_hook_facts(self):
        board = {("ws", "t1")}
        receipt = pf.receipt_fact("decision:d", 150, "pass", _formal_receipt())._replace(link=("ws", "t1"))
        late = pf.receipt_fact("decision:late", 180, "pass", _formal_receipt())
        window = pf.Window([(100, 200)], 160, 100)

        def token(*receipts: pf.Receipt, links: frozenset[tuple[str, str]] = frozenset(board)) -> str:
            seen = [o for r in (*receipts, late) for o in pf.receipt_observations(r)]
            return pf.snapshot(["24h"], window, seen, ["ok"], {r.identity: pf.receipt_facet(r, set(links))
                                                                for r in (*receipts, late)})

        last = receipt.hooks[-1]
        changes: list[dict[str, Any]] = [{"name": "f3"}, {"kind": "x"}, {"optional": False}, {"seconds": 1.0}]
        for change in changes:
            with self.subTest(change=change):
                changed = receipt._replace(hooks=(*receipt.hooks[:-1], last._replace(**change)))
                self.assertNotEqual(token(changed), token(receipt))
        self.assertNotEqual(token(receipt, links=frozenset()), token(receipt))  # the exact Card link
        late_renamed = late._replace(hooks=())  # past the time cut: its facets never enter the digest
        self.assertEqual(pf.snapshot(["24h"], window, pf.receipt_observations(late_renamed), ["ok"],
                                     {late.identity: pf.receipt_facet(late_renamed, board)}),
                         pf.snapshot(["24h"], window, pf.receipt_observations(late), ["ok"],
                                     {late.identity: pf.receipt_facet(late, board)}))

    def test_performance_detail_wire_models_reject_hostile_payloads(self):
        from dashboard import schemas, schemas_insights

        self.assertEqual(schemas_insights._Wire.model_config, schemas._Wire.model_config)
        self.assertIs(schemas.InsightsDetailResponse.__module__, schemas.InsightsResponse.__module__)
        row = {"key": "k" + "0" * 32, "card_id": None, "ended_ms": 1, "value": 2.0, "phase": None, "route": None,
               "model": None}
        page = {"snapshot": "s", "metric": "run_seconds", "start_ms": 0, "end_ms": 10, "count": 1, "median": 2.0,
                "p90": 2.0, "groups": [], "contributors": [row], "next_cursor": None}
        schemas.InsightsDetailResponse.model_validate(page)
        for bad in ({"contributors": [row] * 21, "count": 21}, {"count": 0, "median": None, "p90": None},
                    {"contributors": [row, {**row, "value": 3.0}], "count": 2}, {"end_ms": 0},
                    {"contributors": [{**row, "value": float("nan")}]}, {"contributors": [{**row, "extra": 1}]},
                    {"groups": [{"by": "card", "label": "x", "count": 0, "median": None, "p90": None, "kind": None,
                                 "optional": None}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schemas.InsightsDetailResponse.model_validate({**page, **bad})
        one = {"snapshot": "s", "metric": "run_seconds", "start_ms": 0, "contributor": row, "statistics": {"x": None},
               "call_state": "expired", "distributions": [], "tokens_per_second": None, "hooks": []}
        schemas.InsightsContributorResponse.model_validate(one)
        dist = {"metric": "call_seconds", "count": 1, "median": 1.0, "p90": 1.0, "max": 1.0}
        for bad in ({"call_state": "fresh"}, {"tokens_per_second": float("inf")}, {"statistics": {"x": "1"}},
                    {"distributions": [{**dist, "max": None}]}, {"distributions": [{**dist, "metric": "x"}]},
                    {"hooks": [{"name": "h", "kind": "k", "optional": 0, "seconds": None}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schemas.InsightsContributorResponse.model_validate({**one, **bad})


# --- route ---------------------------------------------------------------------------------------------------------


def _log(receipt: dict[str, Any], *, repo_slug: str = "acme-api", card_id: str = "", ws: str = "ws-api") -> str:
    """Log one Mechanical Verification decision; its receipt contributor key."""
    from factonio import trail
    from factonio.foundation.vocabulary import MECHANICAL_VERIFY_DECISION

    row = trail.log_decision(MECHANICAL_VERIFY_DECISION, workstream=ws, repo_slug=repo_slug, phase="verify",
                             card_id=card_id, actor="orchestrator", evidence=receipt, result=receipt["status"], why="mv")
    return pf.contributor_key(f"decision:{row['id']}")


class TestPerformanceDetailRoute(unittest.TestCase):
    """The summary fixture's previous full UTC hour: acme/api runs t1 (1 call: 2 s, 100 tokens) and t2 (9 calls:
    10 s, 900 tokens each), a retried t1 attempt that predates observation, an acme/web run, and receipts with
    overlapping Formal hooks (one logged for Card t1)."""

    def setUp(self) -> None:
        memo.clear()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        self.now = time.time()
        base = self.base = (self.now // 3600) * 3600 - 3600
        db = self.db = self.home / "kanban.db"
        _write_registry(self.home, {"acme-api": {"repo": "acme/api"}, "acme-web": {"repo": "acme/web"}}, None)
        _seed_card(db, "t1", "ws-api", "acme/api", "factonio:build", [(1, base + 60, base + 600, True),
                                                                       (3, base - 7200, base - 5400, False)])
        _seed_card(db, "t2", "ws-api", "acme/api", "factonio:verify-code", [(2, base + 100, base + 1200, True)])
        _seed_card(db, "w1", "ws-web", "acme/web", "factonio:build", [(4, base + 100, base + 900, True)])
        _observe(db, "t1", 1, "ws-api", [(base + 300, 2.0, 100)], self.now)
        _observe(db, "t2", 2, "ws-api", [(base + 200 + 60 * i, 10.0, 900) for i in range(9)], self.now,
                 provider="openai")
        _observe(db, "w1", 4, "ws-web", [(base + 500, 4.0, 5000)], self.now)
        _log(_formal_receipt(), card_id="t1")
        _log(_formal_receipt(mechanical=30.0, formal=((5.0, True), (6.0, True)), total=11.0), card_id="nope")
        _log(_formal_receipt(mechanical=99.0, repo="acme/web"), repo_slug="acme-web", ws="ws-web")

    def _summary(self, scope: str = "range=24h&repo=acme-api") -> dict[str, Any]:
        res = _api().get(f"{URL}?performance=1&{scope}")
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def _get(self, **params: Any) -> Any:
        return _api().get(f"{URL}/detail?{urlencode(params)}")

    def _detail(self, metric: str, scope: Optional[dict[str, str]] = None, start: Optional[float] = None,
                **extra: Any) -> dict[str, Any]:
        """One detail request against a fresh summary snapshot; ``start`` (seconds) defaults to the seeded hour, and
        receipts (logged now) sit in the current hour."""
        scope = {"range": "24h", "repo": "acme-api"} if scope is None else scope
        if start is None:
            start = self.base + 3600 if metric in ("mechanical_seconds", "formal_seconds") else self.base
        summary = self._summary(urlencode(scope))["performance"]
        res = self._get(**scope, snapshot=summary["snapshot"], metric=metric, start_ms=int(start * 1000), **extra)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def test_performance_detail_point_matches_the_summary_with_cards_and_breakdowns(self):
        summary = self._summary()["performance"]
        point = next(p for p in _series(summary, "output_tokens_per_call")["points"]
                     if p["start_ms"] == int(self.base * 1000))
        data = self._detail("output_tokens_per_call")
        self.assertEqual(sorted(data), ["contributors", "count", "end_ms", "groups", "median", "metric", "next_cursor",
                                        "p90", "snapshot", "start_ms"])
        self.assertEqual({k: data[k] for k in ("count", "median", "p90", "end_ms")},
                         {"count": 2, "median": 500.0, "p90": 900.0, "end_ms": point["end_ms"]})
        self.assertEqual({k: point[k] for k in ("count", "median", "p90")}, {"count": 2, "median": 500.0, "p90": 900.0})
        self.assertEqual([(c["card_id"], c["value"], c["phase"], c["route"], c["model"]) for c in data["contributors"]],
                         [("t2", 900.0, "verify-code", "openai", "claude-opus-4"),
                          ("t1", 100.0, "build", "anthropic", "claude-opus-4")])
        self.assertEqual([(g["by"], g["label"], g["count"], g["median"]) for g in data["groups"]],
                         [("phase", "verify-code", 1, 900.0), ("phase", "build", 1, 100.0),
                          ("route_model", "openai / claude-opus-4", 1, 900.0),
                          ("route_model", "anthropic / claude-opus-4", 1, 100.0)])
        self.assertIsNone(data["next_cursor"])
        for metric in ("step_seconds", "call_seconds", "calls_per_run"):  # unrounded samples, as the summary
            summary_point = next(p for p in _series(summary, metric)["points"] if p["start_ms"] == point["start_ms"])
            got = self._detail(metric)
            self.assertEqual({k: got[k] for k in ("count", "median", "p90")},
                             {k: summary_point[k] for k in ("count", "median", "p90")}, metric)
        narrowed = self._detail("run_seconds", {"range": "24h", "repo": "acme-api", "phase": "build"})
        self.assertEqual([c["value"] for c in narrowed["contributors"]], [540.0])
        empty = self._get(range="24h", repo="acme-api", snapshot=summary["snapshot"], metric="run_seconds",
                          start_ms=int(self.base * 1000) - 3_600_000 * 3).json()
        self.assertEqual((empty["count"], empty["median"], empty["groups"], empty["contributors"]), (0, None, [], []))
        text = json.dumps(data)
        for word in ("sess-", "req", "t1#", "decision", str(self.home)):
            self.assertNotIn(word, text)

    def test_performance_detail_contributor_statistics_distributions_and_throughput(self):
        data = self._detail("output_tokens_per_call")
        heavy = self._detail("output_tokens_per_call", key=data["contributors"][0]["key"])
        self.assertEqual(sorted(heavy), ["call_state", "contributor", "distributions", "hooks", "metric", "snapshot",
                                         "start_ms", "statistics", "tokens_per_second"])
        self.assertEqual(heavy["contributor"], data["contributors"][0])
        self.assertEqual(heavy["statistics"], {"step_seconds": round(1100 / 9, 3), "output_tokens_per_call": 900.0,
                                               "call_seconds": 10.0, "calls_per_run": 9.0, "run_seconds": 1100.0})
        self.assertEqual((heavy["call_state"], heavy["tokens_per_second"], heavy["hooks"]), ("ok", 90.0, []))
        self.assertEqual(heavy["distributions"], [
            {"metric": "call_seconds", "count": 9, "median": 10.0, "p90": 10.0, "max": 10.0},
            {"metric": "output_tokens", "count": 9, "median": 900.0, "p90": 900.0, "max": 900.0}])
        light = self._detail("output_tokens_per_call", key=data["contributors"][1]["key"])
        self.assertEqual((light["tokens_per_second"], light["distributions"][1]["max"]), (50.0, 100.0))
        retried = {"range": "24h", "repo": "acme-api", "route": "unknown"}
        [old] = self._detail("run_seconds", retried, self.base - 7200)["contributors"]
        self.assertEqual((old["card_id"], old["route"], old["model"]), ("t1", "unknown", "unknown"))
        self.assertNotEqual(old["key"], data["contributors"][1]["key"])  # same Card, a distinct attempt
        old_detail = self._detail("run_seconds", retried, self.base - 7200, key=old["key"])
        self.assertEqual((old_detail["call_state"], old_detail["distributions"], old_detail["statistics"]),
                         ("unavailable", [], {"step_seconds": None, "output_tokens_per_call": None,
                                              "call_seconds": None, "calls_per_run": None, "run_seconds": 1800.0}))

    def test_performance_detail_verification_hooks_and_card_links(self):
        formal = self._detail("formal_seconds")
        self.assertEqual([(c["value"], c["card_id"]) for c in formal["contributors"]], [(28.0, "t1"), (11.0, None)])
        self.assertEqual([(g["by"], g["label"], g["kind"], g["optional"], g["count"], g["median"])
                          for g in formal["groups"]],
                         [("hook", "f2", "formal_spec", True, 2, 11.5), ("hook", "f1", "formal_spec", False, 2, 8.0)])
        one = self._detail("formal_seconds", key=formal["contributors"][0]["key"])
        self.assertEqual(one["statistics"], {"mechanical_seconds": 20.0, "formal_seconds": 28.0})
        self.assertEqual(one["hooks"], [{"name": "f1", "kind": "formal_spec", "optional": False, "seconds": 11.0},
                                        {"name": "f2", "kind": "formal_spec", "optional": True, "seconds": 17.0}])
        self.assertEqual((one["call_state"], one["distributions"], one["tokens_per_second"]), (None, [], None))
        wall = self._detail("mechanical_seconds")
        self.assertEqual([c["value"] for c in wall["contributors"]], [30.0, 20.0])
        self.assertEqual({g["label"] for g in wall["groups"]}, {"f1", "f2"})  # untimed arch / props are no samples

    def test_performance_detail_unexecuted_checks_never_appear_as_timings(self):
        skipped = _receipt(repo="acme/api", mechanical_checks={**MECHANICAL_CHECKS, "duration_s": 20.0})
        skipped["harness_present"] = False  # the t_9f1cb056 HTTP probe's skipped-checks receipt
        skipped["mechanical_checks"] = {**skipped["mechanical_checks"], "status": "skipped", "ran": False,
                                        "duration_s": 999.0}
        _log(skipped)
        unrun = _formal_receipt(total=11.0)  # its skipped optional f2 is no execution, so Formal is f1 alone
        unrun["optional_hook_results"][0].update(skipped=True, duration_s=999.0)
        _log(unrun, card_id="t2")
        wall = self._detail("mechanical_seconds")
        self.assertEqual([c["value"] for c in wall["contributors"]], [30.0, 20.0, 20.0])
        self.assertEqual([(g["label"], g["count"], g["median"]) for g in wall["groups"]],
                         [("f2", 2, 11.5), ("f1", 3, 11.0)])
        formal = self._detail("formal_seconds")
        self.assertEqual(sorted(((c["value"], c["card_id"] or "") for c in formal["contributors"]), reverse=True),
                         [(28.0, "t1"), (11.0, "t2"), (11.0, "")])
        self.assertEqual([(g["label"], g["count"]) for g in formal["groups"]], [("f2", 2), ("f1", 3)])
        for metric, data in (("mechanical_seconds", wall), ("formal_seconds", formal)):
            for row in data["contributors"]:
                one = self._detail(metric, key=row["key"])
                self.assertNotIn(999.0, [h["seconds"] for h in one["hooks"]])
                if row["card_id"] == "t2":
                    self.assertEqual([h["name"] for h in one["hooks"]], ["f1"] if metric == "formal_seconds"
                                     else ["arch", "props", "f1"])
        self.assertNotIn(999, _numbers([wall, formal]))  # values only: random hex keys may contain "999"

    def test_performance_detail_invalid_requests_are_422(self):
        snap = self._summary()["performance"]["snapshot"]
        start = int(self.base * 1000)
        ok = {"range": "24h", "repo": "acme-api", "snapshot": snap, "metric": "run_seconds", "start_ms": start}
        key = self._detail("run_seconds")["contributors"][0]["key"]
        cases = [{k: v for k, v in ok.items() if k != "snapshot"}, {**ok, "snapshot": ""}, {**ok, "snapshot": "x"},
                 {**ok, "snapshot": f"p2.{int(time.time() * 1000) + 60_000}.{snap.split('.', 2)[2]}"},
                 {**ok, "metric": "tokens"}, {k: v for k, v in ok.items() if k != "metric"},
                 {**ok, "start_ms": start + 1}, {**ok, "start_ms": f"0{start}"}, {**ok, "start_ms": ""},
                 {k: v for k, v in ok.items() if k != "start_ms"}, {**ok, "performance": "1"}, {**ok, "cursor": ""},
                 {**ok, "cursor": "20." + "0" * 24}, {**ok, "cursor": "x", "key": key}, {**ok, "key": "t1"},
                 {**ok, "key": ""}, {**ok, "repo": "unknown"}, {**ok, "phase": "design"}, {**ok, "day": "2999-01-01"},
                 {**ok, "phase": "design", "key": key}, {**ok, "route": "nope"}, {**ok, "route": "nope", "key": key},
                 {**ok, "cursor": "21." + "0" * 24},
                 {**ok, "range": "1d"}, {**ok, "extra": "1"}]
        for params in cases:
            with self.subTest(params=params):
                res = self._get(**params)
                self.assertEqual(res.status_code, 422, res.text)
                self.assertEqual(res.json()["detail"]["code"], "invalid_request")
                self.assertNotIn("2999", res.text)
        res = _api().get(f"{URL}/detail?{urlencode(ok)}&metric=run_seconds")
        self.assertEqual(res.status_code, 422)
        self.assertEqual(self._get(**ok, profile="other").status_code, 200)

    def test_performance_detail_scoped_mutation_is_409_and_unrelated_writes_are_not(self):
        snap = self._summary()["performance"]["snapshot"]
        params = {"range": "24h", "repo": "acme-api", "snapshot": snap, "metric": "run_seconds",
                  "start_ms": int(self.base * 1000)}
        _observe(self.db, "w1", 4, "ws-web", [(self.base + 600, 1.0, 10)], self.now)  # another repository
        _log(_formal_receipt(mechanical=1.0, repo="acme/web"), repo_slug="acme-web", ws="ws-web")
        self.assertEqual(self._get(**params).status_code, 200)
        self.assertEqual(self._get(**{**params, "phase": "design"}).status_code, 422)  # still a current snapshot
        self.assertEqual(self._get(**{**params, "repo": "acme-web"}).status_code, 409)  # scope is pinned
        _observe(self.db, "t1", 1, "ws-api", [(self.base + 400, 4.0, 300)], self.now)  # late arrival in scope
        for extra in ({}, {"phase": "design"}):  # superseded before any choice membership
            res = self._get(**params, **extra)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "stale_snapshot"))
        self.assertEqual(self._get(**{**params, "snapshot": self._summary()["performance"]["snapshot"]}).status_code,
                         200)

    def _sql(self, path: Any, sql: str, *args: Any) -> None:
        import sqlite3

        with sqlite3.connect(path) as conn:
            conn.execute(sql, args)

    def _relabel(self, dimension: str) -> None:
        """Change one detail-visible input of a scoped contributor, never an observed value (receipt hook facts are
        append-only rows: `test_performance_detail_snapshot_digests_receipt_hook_facts`)."""
        if dimension == "phase":  # the Code Check repro: a contributing Card's skill (an unobserved run: an observed
            with _kanban_conn(self.db) as conn:  # run's stored summary would then contradict it and become a gap)
                conn.execute("UPDATE tasks SET skills = ? WHERE id = 'p1'", (json.dumps(["factonio:design"]),))
                conn.execute("INSERT INTO task_events (task_id, run_id, kind, created_at) VALUES ('p1', 60, 'updated', "
                             "?)", (int(self.now),))
        elif dimension in ("route", "model"):
            self._sql(store.observations_db_path(), f"UPDATE runs SET {dimension} = 'other' WHERE task_id = 't1'")
        else:  # the board now holds the Card a receipt logged: its Card link appears
            with _kanban_conn(self.db) as conn:
                conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, skills, body, created_at) VALUES "
                             "('nope', 'x', 'factonio', 'done', 'ws-api', ?, '', ?)",
                             (json.dumps(["factonio:build"]), int(self.now)))
                conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('nope', 'created', ?)",
                             (int(self.now),))

    def test_performance_detail_snapshot_pins_every_detail_visible_input(self):
        worker = ("run_seconds", self.base)
        verify = ("formal_seconds", self.base + 3600)
        cases = [("phase", worker, lambda d: [g["label"] for g in d["groups"] if g["by"] == "phase"]),
                 ("route", worker, lambda d: [c["route"] for c in d["contributors"]]),
                 ("model", worker, lambda d: [c["model"] for c in d["contributors"]]),
                 ("card", verify, lambda d: [c["card_id"] for c in d["contributors"]])]
        _seed_card(self.db, "p1", "ws-api", "acme/api", "factonio:build", [(60, self.base + 60, self.base + 400, False)])
        memo.clear()  # direct fixture inserts emit no host task events
        for dimension, (metric, start), shown in cases:
            with self.subTest(dimension=dimension):
                old = self._summary()["performance"]
                params = {"range": "24h", "repo": "acme-api", "snapshot": old["snapshot"], "metric": metric,
                          "start_ms": int(start * 1000)}
                before = self._get(**params).json()
                self._relabel(dimension)
                res = self._get(**params)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "stale_snapshot"))
                new = self._summary()["performance"]
                self.assertEqual(new["series"], old["series"])  # no observed value changed
                after = self._get(**{**params, "snapshot": new["snapshot"]}).json()
                self.assertNotEqual(shown(after), shown(before))

    def _vanished_choice(self, dimension: str, choice: str) -> None:
        """Every acme/api run of ``choice`` (t1 and 21 observed `many` runs, so its point has a second page) leaves
        it after a served page: old-snapshot page, continuation and key reads are 409, malformed ones still 422, and
        the current snapshot makes it an unknown choice (422)."""
        _seed_card(self.db, "many", "ws-api", "acme/api", "factonio:build",
                   [(10 + i, self.base + 100, self.base + 160 + i, True) for i in range(21)])
        for i in range(21):
            _observe(self.db, "many", 10 + i, "ws-api", [(self.base + 150, 3.0, 50)], self.now)
        scope = {"range": "24h", "repo": "acme-api", dimension: choice}
        params = {**scope, "snapshot": self._summary(urlencode(scope))["performance"]["snapshot"],
                  "metric": "run_seconds", "start_ms": int(self.base * 1000)}
        first = self._get(**params).json()
        reads = [{}, {"cursor": first["next_cursor"]}, {"key": first["contributors"][0]["key"]}]
        self.assertEqual([self._get(**params, **extra).status_code for extra in reads], [200] * 3)
        if dimension == "phase":
            with _kanban_conn(self.db) as conn:
                conn.execute("UPDATE tasks SET skills = ? WHERE id IN ('t1', 'many')",
                             (json.dumps(["factonio:design"]),))
                conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t1', 'updated', ?)",
                             (int(self.now),))
        else:
            self._sql(store.observations_db_path(), "UPDATE runs SET route = 'openai' WHERE task_id IN ('t1', 'many')")
        current = self._summary("range=24h&repo=acme-api")["performance"]
        self.assertNotIn(choice, current[f"{dimension}s"])
        for extra in reads:
            with self.subTest(extra=extra):
                res = self._get(**params, **extra)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "stale_snapshot"))
                self.assertNotIn("contributor", res.text)
        malformed = ({"cursor": "x"}, {"cursor": "21." + "0" * 24}, {"key": "t1"}, {"start_ms": "01"},
                     {"metric": "tokens"}, {**reads[1], **reads[2]}, {"performance": "1"})
        for extra in malformed:
            with self.subTest(extra=extra):
                res = self._get(**{**params, **extra})
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
        for extra in reads:
            with self.subTest(extra=extra, snapshot="current"):
                res = self._get(**{**params, "snapshot": current["snapshot"]}, **extra)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))

    def test_performance_detail_vanished_phase_is_409_before_choice_membership(self):
        self._vanished_choice("phase", "build")

    def test_performance_detail_vanished_route_is_409_before_choice_membership(self):
        self._vanished_choice("route", "anthropic")

    def test_performance_detail_unrelated_scope_writes_keep_offered_choices_and_blank_controls_are_422(self):
        """A late observation on the openai verify-code run (outside every selection below) leaves page, continuation
        and key reads of the old snapshot 200 and unchanged; blank ``phase`` / ``route`` are 422 on an old or
        superseded snapshot, never 409."""
        _seed_card(self.db, "many", "ws-api", "acme/api", "factonio:build",
                   [(10 + i, self.base + 100, self.base + 200 + i, True) for i in range(21)])
        for i in range(21):
            _observe(self.db, "many", 10 + i, "ws-api", [(self.base + 150, 2.0, 100)], self.now)
        selections = ({"phase": "build"}, {"route": "anthropic"}, {"phase": "build", "route": "anthropic"})
        olds = []
        for selection in selections:
            scope = {"range": "24h", "repo": "acme-api", **selection}
            params = {**scope, "snapshot": self._summary(urlencode(scope))["performance"]["snapshot"],
                      "metric": "run_seconds", "start_ms": int(self.base * 1000)}
            first = self._get(**params).json()
            reads = [{}, {"cursor": first["next_cursor"]}, {"key": first["contributors"][0]["key"]}]
            olds.append((scope, params, reads, [self._get(**params, **extra).json() for extra in reads]))
        _observe(self.db, "t2", 2, "ws-api", [(self.base + 901, 3.0, 200)], self.now, provider="openai")
        for scope, params, reads, before in olds:
            new = self._summary(urlencode(scope))["performance"]
            self.assertNotEqual(new["snapshot"], params["snapshot"])  # the filter-independent scope moved
            for extra, body in zip(reads, before, strict=True):
                with self.subTest(scope=scope, extra=extra):
                    res = self._get(**params, **extra)
                    self.assertEqual((res.status_code, res.json()), (200, body))
        _observe(self.db, "t1", 1, "ws-api", [(self.base + 400, 4.0, 300)], self.now)  # supersedes every selection
        for scope, params, reads, _ in olds:
            self.assertEqual(self._get(**params).status_code, 409)
            for extra in reads:
                for blank in ({"phase": ""}, {"route": ""}, {"phase": " "}):
                    with self.subTest(scope=scope, extra=extra, blank=blank):
                        res = self._get(**{**params, **extra, **blank})
                        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))

    def _card_ids(self, scope: dict[str, str]) -> set[Any]:
        """Every ``card_id`` of every page and single-contributor response of ``scope``, plus the raw JSON text."""
        found: set[Any] = set()
        texts = []
        for metric, start in (("run_seconds", self.base), ("output_tokens_per_call", self.base),
                              ("mechanical_seconds", self.base + 3600), ("formal_seconds", self.base + 3600)):
            page = self._detail(metric, scope, start)
            texts.append(json.dumps(page))
            for row in page["contributors"]:
                one = self._detail(metric, scope, start, key=row["key"])
                texts.append(json.dumps(one))
                found |= {row["card_id"], one["contributor"]["card_id"]}
        self.assertNotIn("w1", "".join(texts))
        return found

    def test_performance_detail_receipt_card_links_need_the_scope_s_explicit_attribution(self):
        _seed_card(self.db, "c1", "ws-mixed", "acme/api", "factonio:build", [(40, self.base - 900, self.base - 800, False)])
        _seed_card(self.db, "c2", "ws-mixed", "acme/web", "factonio:build", [(41, self.base - 900, self.base - 800, False)])
        _seed_card(self.db, "u1", "ws-unproven", "acme/api", "factonio:build",
                   [(42, self.base - 900, self.base - 800, False)])
        with _kanban_conn(self.db) as conn:
            conn.execute("UPDATE tasks SET body = '' WHERE id = 'u1'")  # no repository evidence at all
        _log(_formal_receipt(mechanical=77.0), ws="ws-web", card_id="w1")  # contradicts acme/web: a gap, no value
        _log(_formal_receipt(mechanical=66.0), ws="ws-mixed", card_id="c1")  # conflicting attribution
        _log(_formal_receipt(mechanical=55.0), ws="ws-unproven", card_id="u1")  # unproven attribution
        memo.clear()  # direct fixture inserts emit no host task events
        page = self._detail("mechanical_seconds")
        links = {c["value"]: c["card_id"] for c in page["contributors"]}
        self.assertEqual(links, {66.0: None, 55.0: None, 30.0: None, 20.0: "t1"})  # still in scope
        for row in page["contributors"]:
            one = self._detail("mechanical_seconds", key=row["key"])
            self.assertEqual(one["contributor"]["card_id"], row["card_id"])
        self.assertEqual(self._card_ids({"range": "24h", "repo": "acme-api"}), {"t1", "t2", None})

    def test_performance_detail_summary_or_receipt_contradicting_the_board_is_a_gap(self):
        self._sql(store.observations_db_path(), "UPDATE runs SET phase = 'verify-code' WHERE task_id = 't1'")
        self.assertEqual([c["card_id"] for c in self._detail("output_tokens_per_call")["contributors"]], ["t2"])
        [run] = [c for c in self._detail("run_seconds")["contributors"] if c["card_id"] == "t1"]
        self.assertEqual((run["value"], run["phase"], run["route"], run["model"]), (540.0, "build", "unknown", "unknown"))
        one = self._detail("run_seconds", key=run["key"])
        self.assertEqual((one["call_state"], one["distributions"], one["tokens_per_second"]), ("unavailable", [], None))
        self.assertEqual(one["statistics"]["output_tokens_per_call"], None)
        _log(_formal_receipt(mechanical=44.0), card_id="w1")  # a ws-web Card logged under ws-api
        wall = self._detail("mechanical_seconds")
        self.assertEqual([c["value"] for c in wall["contributors"]], [30.0, 20.0])
        self.assertNotIn("w1", json.dumps(wall))

    def test_performance_detail_repo_omitted_never_exposes_unattributed_receipts(self):
        everywhere = {"range": "24h"}
        shown = ("count", "median", "p90", "groups", "contributors")
        before = {m: {k: self._detail(m, everywhere)[k] for k in shown} for m in ("mechanical_seconds", "formal_seconds")}
        keys = []
        for slug in ("unregistered", "acme-api"):
            for repo in (None, "", 42, {}, [], "not-a-repository"):
                receipt = _formal_receipt(mechanical=123.0)
                receipt["repo"] = repo
                keys.append(_log(receipt, repo_slug=slug, ws="unregistered-workstream"))
        snapshot = self._summary("range=24h")["performance"]["snapshot"]
        for metric, old in before.items():
            with self.subTest(metric=metric):
                got = self._detail(metric, everywhere)
                self.assertEqual({k: got[k] for k in shown}, old)  # no contributor, hook sample or count added
                self.assertNotIn(123.0, [c["value"] for c in got["contributors"]])
                self.assertFalse(set(keys) & {c["key"] for c in got["contributors"]})
                for key in keys:
                    res = self._get(**everywhere, snapshot=snapshot, metric=metric,
                                    start_ms=int((self.base + 3600) * 1000), key=key)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (404, "not_found"))

    def test_performance_detail_unknown_or_out_of_scope_contributor_is_404(self):
        web = self._detail("run_seconds", {"range": "24h", "repo": "acme-web"})["contributors"][0]["key"]
        api_snap = self._summary()["performance"]["snapshot"]
        start = int(self.base * 1000)
        for key in (web, pf.contributor_key("t1#99"), "k" + "0" * 32):
            with self.subTest(key=key):
                res = self._get(range="24h", repo="acme-api", snapshot=api_snap, metric="run_seconds", start_ms=start,
                                key=key)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (404, "not_found"))
        t1 = self._detail("run_seconds", {"range": "24h", "repo": "acme-api", "phase": "build"})["contributors"][0]
        res = self._get(range="24h", repo="acme-api", phase="verify-code",
                        snapshot=self._summary("range=24h&repo=acme-api&phase=verify-code")["performance"]["snapshot"],
                        metric="run_seconds", start_ms=start, key=t1["key"])
        self.assertEqual(res.status_code, 404)

    def test_performance_detail_pages_reach_every_contributor_via_the_route(self):
        runs = [(10 + i, self.base + 100, self.base + 100 + (i % 3) * 60 + 60, False) for i in range(23)]
        _seed_card(self.db, "many", "ws-api", "acme/api", "factonio:build", runs)
        scope = {"range": "24h", "repo": "acme-api"}
        summary = self._summary(urlencode(scope))["performance"]
        point = next(p for p in _series(summary, "run_seconds")["points"] if p["start_ms"] == int(self.base * 1000))
        params = {**scope, "snapshot": summary["snapshot"], "metric": "run_seconds", "start_ms": point["start_ms"]}
        first = self._get(**params).json()
        second = self._get(**params, cursor=first["next_cursor"]).json()
        rows = first["contributors"] + second["contributors"]
        self.assertEqual((len(first["contributors"]), second["next_cursor"], len(rows), point["count"]),
                         (20, None, 25, 25))
        self.assertEqual(len({r["key"] for r in rows}), 25)
        self.assertEqual(first["groups"], second["groups"])
        self.assertEqual(sorted(r["value"] for r in rows), sorted([540.0, 1100.0, *(60.0 + (i % 3) * 60 for i in range(23))]))
        self.assertEqual({r["card_id"] for r in rows}, {"t1", "t2", "many"})
        self.assertEqual(self._get(**params, cursor=first["next_cursor"].replace("20.", "40.")).status_code, 422)

    def test_performance_detail_expired_calls_keep_summaries(self):
        old = self.now - 40 * DAY_S
        _seed_card(self.db, "o1", "ws-api", "acme/api", "factonio:build", [(50, old - 600, old, True)])
        _observe(self.db, "o1", 50, "ws-api", [(old - 300, 2.0, 120)], old + 60)
        scope = {"range": "all", "repo": "acme-api"}
        summary = self._summary(urlencode(scope))["performance"]
        start = next(p["start_ms"] for p in _series(summary, "output_tokens_per_call")["points"]
                     if p["start_ms"] <= old * 1000 < p["end_ms"])
        params = {**scope, "snapshot": summary["snapshot"], "metric": "output_tokens_per_call", "start_ms": start}
        [row] = [r for r in self._get(**params).json()["contributors"] if r["card_id"] == "o1"]
        res = self._get(**params, key=row["key"])
        self.assertEqual(res.status_code, 200, res.text)
        one = res.json()
        self.assertEqual((one["call_state"], one["distributions"], one["tokens_per_second"]), ("expired", [], 60.0))
        self.assertEqual(one["statistics"]["output_tokens_per_call"], 120.0)

    def test_performance_detail_reads_are_read_only_and_call_detail_is_one_run(self):
        files = sorted(p for p in self.home.rglob("*") if p.is_file() and not p.name.endswith(("-wal", "-shm")))
        before = [(p, p.read_bytes()) for p in files]
        with mock.patch.object(insights, "read_run_calls", wraps=store.read_run_calls) as calls:
            data = self._detail("call_seconds")
            self.assertEqual(calls.call_count, 0)
            self._detail("call_seconds", key=data["contributors"][0]["key"])
            self.assertEqual(calls.call_count, 1)
        self.assertEqual([(p, p.read_bytes()) for p in files], before)
        status = _api().get("/api/plugins/factonio/status").json()
        self.assertIn("v2_insights_detail", status["capabilities"])

    def test_performance_detail_unreadable_observations_are_not_numbers(self):
        snap_before = self._summary()["performance"]["snapshot"]
        store.observations_db_path().write_bytes(b"damaged" * 1000)
        summary = self._summary()["performance"]
        self.assertNotEqual(summary["snapshot"], snap_before)
        start = int(self.base * 1000)
        res = self._get(range="24h", repo="acme-api", snapshot=snap_before, metric="call_seconds", start_ms=start)
        self.assertEqual(res.status_code, 409)
        data = self._get(range="24h", repo="acme-api", snapshot=summary["snapshot"], metric="call_seconds",
                         start_ms=start).json()
        self.assertEqual((data["count"], data["contributors"]), (0, []))
        wall = self._get(range="24h", repo="acme-api", snapshot=summary["snapshot"], metric="run_seconds",
                         start_ms=start).json()
        one = self._get(range="24h", repo="acme-api", snapshot=summary["snapshot"], metric="run_seconds",
                        start_ms=start, key=wall["contributors"][0]["key"]).json()
        self.assertEqual((one["call_state"], one["statistics"]["calls_per_run"]), ("unavailable", None))


    def test_performance_detail_shares_the_summary_strict_repository_scope(self):
        _seed_card(self.db, "prefix", "acme-api-prefix-only", "acme/api", "factonio:build",
                   [(30, self.base + 100, self.base + 200, False)])
        with _kanban_conn(self.db) as conn:
            conn.execute("UPDATE tasks SET body = '' WHERE id = 'prefix'")  # only the Workstream name names the repo
        point = next(p for p in _series(self._summary()["performance"], "run_seconds")["points"]
                     if p["start_ms"] == int(self.base * 1000))
        data = self._detail("run_seconds")
        self.assertEqual((data["count"], point["count"]), (2, 2))
        self.assertEqual({c["card_id"] for c in data["contributors"]}, {"t1", "t2"})

    def _race(self) -> None:
        with _kanban_conn(self.db) as conn:  # another repository's Card: moves the watermark, not the selection
            conn.execute("INSERT INTO task_events (task_id, run_id, kind, created_at) VALUES ('w1', 4, 'completed', ?)",
                         (int(self.now),))

    def test_performance_detail_a_moving_store_retries_then_is_503(self):
        snap = self._summary()["performance"]["snapshot"]
        params = {"range": "24h", "repo": "acme-api", "snapshot": snap, "metric": "run_seconds",
                  "start_ms": int(self.base * 1000)}
        real, raced = insights._read_trail, []

        def once(*args: Any) -> Any:
            if not raced:
                raced.append(1)
                self._race()
            return real(*args)

        memo.clear()
        with mock.patch.object(insights, "_read_trail", side_effect=once) as spy:
            res = self._get(**params)
        self.assertEqual((res.status_code, spy.call_count), (200, 2), res.text)

        def churn(*args: Any) -> Any:
            self._race()
            return real(*args)

        memo.clear()
        with mock.patch.object(insights, "_read_trail", side_effect=churn) as spy:
            res = self._get(**params)
        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
        self.assertEqual(spy.call_count, insights.PAIRED_READ_ATTEMPTS)

    def test_performance_detail_overflowing_formal_receipt_gaps_only_itself(self):
        huge = _formal_receipt(formal=((1e308, True), (1e308, True)), total=1e308)  # finite, the Formal sum overflows
        for _ in range(2):  # two samples per hook: a naive median of the pair overflows
            _log(huge)
            _log({**huge, "repo": "acme/web"}, repo_slug="acme-web", ws="ws-web")
        for scope in ({"range": "24h", "repo": "acme-web"}, {"range": "24h"}, {"range": "all", "repo": "acme-api"}):
            for metric in ("mechanical_seconds", "formal_seconds"):
                with self.subTest(scope=scope, metric=metric):
                    start = None if scope["range"] == "24h" else next(
                        p["start_ms"] for p in _series(self._summary(urlencode(scope))["performance"], metric)["points"]
                        if p["count"]) / 1000
                    self._detail(metric, scope, start)
        formal = self._detail("formal_seconds")
        self.assertEqual([c["value"] for c in formal["contributors"]], [28.0, 11.0])  # the Formal gap is no sample
        wall = self._detail("mechanical_seconds")
        self.assertEqual([c["value"] for c in wall["contributors"]], [30.0, 20.0, 20.0, 20.0])  # wall time kept
        self.assertEqual({g["label"]: g["median"] for g in wall["groups"]}, {"f1": 5e307, "f2": 5e307})  # ½·11 + ½·1e308
        for row in wall["contributors"]:
            one = self._detail("mechanical_seconds", key=row["key"])
            self.assertEqual(one["statistics"]["mechanical_seconds"], row["value"])
            self.assertIn(one["statistics"]["formal_seconds"], (None, 28.0, 11.0))
            self.assertTrue(all(h["seconds"] in (None, 5.0, 6.0, 11.0, 17.0, 1e308) for h in one["hooks"]))


if __name__ == "__main__":
    unittest.main()
