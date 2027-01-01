"""A passing Verify makes the next ordinary Build free in both live reports."""

import json
import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests import test_merge_only_build as merge_only
from tests import test_specialist_rerun as reruns
from tests._env import isolated_hermes_home
from tests._repo_fixtures import build_history, record_board, seed_build
from tests.test_watchdog_metrics_api import _api, _write_registry


class TestReportBuildCharges(unittest.TestCase):
    def test_timely_pass_is_free_in_both_reports(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard.plugin_api import router

        with isolated_hermes_home(stores=True) as home:
            cutoff = int(time.time()) - 60
            with closing(sqlite3.connect(home / "kanban.db")) as db, db:
                for cid, phase, start, end in (
                    ("t_b1", "build", cutoff - 60, cutoff - 50),
                    ("t_code", "verify-code", cutoff - 40, cutoff - 1),
                    ("t_behavior", "verify-behavior", cutoff - 30, cutoff - 1),
                    ("t_b2", "build", cutoff, None),
                ):
                    db.execute(
                        "INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at, completed_at, body)"
                        " VALUES (?, ?, 'factonio', ?, 'ws-free', ?, ?, ?, '- Unit: `search`')",
                        (cid, f"[{phase.replace('-', ':')}] search", "done" if end else "ready",
                         json.dumps([f"factonio:{phase}"]), start, end),
                    )
                    if end:
                        db.execute(
                            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                            " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                            (cid, start, end, json.dumps({} if phase == "build" else {"verdict": "pass"})),
                        )

            record_board(home / "kanban.db", "ws-free")
            app = FastAPI()
            app.include_router(router, prefix="/api/plugins/factonio")
            with TestClient(app) as client:
                insights = client.get("/api/plugins/factonio/v2/insights?range=all").raise_for_status().json()
            from factonio.metrics import compute_metrics, thread_cards
            cards = thread_cards(home / "kanban.db", workstream="ws-free")
            metrics = compute_metrics(home / "kanban.db", range_key="all")
            unit = cards["workstreams"]["ws-free"]["units"]["search"]
            rework = metrics["rework"]
            tile = next(t for t in insights["tiles"] if t["key"] == "avg_retries")
            self.assertEqual((unit["card_count"], rework["units_total"], tile["denominator"]), (2, 1, 1))
            self.assertEqual((unit["retries"], rework["total_retries"], tile["numerator"]), (0, 0, 0))


API = "/api/plugins/factonio"
DAY = 86400
SELECTED = "- Selected findings: `t_x#1`\n"
REVIEWER = "- Specialist reviewer: `sdk` (role=`{}`, policy=`" + "1" * 64 + "`, brief=`" + "2" * 64 + "`)\n"


def _card(phase: str, at: int, *runs: tuple[int, Any], body: str = "", status: str = "done",
          unit: Optional[str] = "search", assignee: str = "factonio") -> dict[str, Any]:
    """A Card created at ``at``; each run is ``(end, verdict or metadata)``."""
    stamp = "" if unit is None else f"- Unit: `{unit}`\n"
    return {"phase": phase, "at": at, "runs": runs, "body": stamp + body, "status": status, "assignee": assignee}


def _seed(home: Path, workstream: Optional[str], cards: list[dict[str, Any]]) -> None:
    tasks, runs = [], {}
    with closing(sqlite3.connect(home / "kanban.db")) as db, db:
        for card in cards:
            cid = f"t_{db.execute('SELECT COUNT(*) FROM tasks').fetchone()[0]:08x}"
            db.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, f"[{card['phase'].replace('-', ':')}] x", card["assignee"], card["status"], workstream,
                 json.dumps([f"factonio:{card['phase']}"]), card["at"], card["body"]))
            for end, meta in card["runs"]:
                db.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                    " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (cid, end - 1, end, json.dumps({"verdict": meta} if isinstance(meta, str) else meta)))
            if card["assignee"] == "factonio" and card["status"] != "todo":
                tasks.append(dict(id=cid, phase=card["phase"], body=card["body"], created_at=card["at"],
                                  status=card["status"], workstream=workstream or "before-reassignment"))
                if card["phase"] == "verify-specialist":
                    tasks[-1]["pending_pair"] = True
                    tasks[-1]["reviewer"] = ("sdk", "required" if "`required`" in card["body"] else "advisory")
                runs[cid] = [dict(outcome="completed", started_at=end - 1, ended_at=end,
                                  metadata=json.dumps({"verdict": meta} if isinstance(meta, str) else meta))
                             for end, meta in card["runs"]]
    build_history(tasks, runs, persist=True)


def _metrics(window: str, workstream: str | None = None):
    from factonio.metrics import compute_metrics, default_kanban_db_path
    return compute_metrics(default_kanban_db_path(), range_key=window, workstream=workstream)


def _units(workstream: str):
    from factonio.metrics import default_kanban_db_path, thread_cards
    return thread_cards(default_kanban_db_path(), workstream=workstream)["workstreams"][workstream]["units"]


def _get(path: str) -> Any:
    from factonio.projections import memo
    memo.clear()
    res = _api().get(f"{API}/{path}")
    assert res.status_code == 200, res.text
    return res.json()


def _tile(payload: dict[str, Any]) -> dict[str, Any]:
    return next(t for t in payload["tiles"] if t["key"] == "avg_retries")


def _rework(*retries: int, runs: Optional[float] = 1.0) -> dict[str, Any]:
    """The rework block of Units that cost ``retries``, worked out by hand from the Specification."""
    n, total, some = len(retries), sum(retries), sum(1 for r in retries if r)
    return {"avg_runs_per_build_card": runs, "cards_with_rework": some, "first_pass_rate": round((n - some) / n, 3) if n else None,
            "units_total": n, "units_with_retries": some, "total_retries": total,
            "avg_retries_per_unit": round(total / n, 2) if n else None,
            "avg_executions_per_unit": round((n + total) / n, 2) if n else None}


def _round(at: int, code: int, behavior: int, *, verdict: str = "pass") -> list[dict[str, Any]]:
    """Both Verify lanes of a Build created at ``at``, ended at ``code`` and ``behavior``."""
    return [_card("verify-code", at + 1, (code, "pass")), _card("verify-behavior", at + 2, (behavior, verdict))]


class TestReportedCharges(unittest.TestCase):
    """Status, Metrics and Insights count the same charge for the same history."""

    def test_every_round_costs_its_next_build_the_same_in_both_reports(self):
        def cases(t: int) -> dict[str, tuple[int, list[dict[str, Any]]]]:
            """``{name: (Retries, the Cards between and after a first Build created at t)}``; the second Build is at t+100."""
            again, done = t + 100, (t + 120, {})
            second = _card("build", again, done)
            passed = _round(t, again, again)
            return {
                "both passed in the second it was created": (0, [*passed, second]),
                "one pass a second late": (1, [*_round(t, again, again + 1), second]),
                "findings were selected": (1, [*passed, _card("build", again, done, body=SELECTED)]),
                "no Verify": (1, [second]),
                "a lane without a recorded verdict": (1, [passed[0], _card("verify-behavior", t + 2, (again, {})), second]),
                "a lane that never ran": (1, [passed[0], _card("verify-behavior", t + 2), second]),
                "inconclusive": (1, [*_round(t, again, again, verdict="inconclusive"), second]),
                "rejected": (1, [*_round(t, again, again, verdict="reject"), second]),
                "rejected, then passed": (1, [_card("verify-code", t + 1, (t + 5, "reject")), *passed, second]),
                "only a specialist passed": (1, [_card("verify-specialist", t + 1, (t + 5, "pass"), body=REVIEWER.format("required")), second]),
                "a required specialist rejected": (
                    1, [*passed, _card("verify-specialist", t + 3, (t + 5, {"verdict": "reject", "findings": ["Review failed."]}),
                                       body=REVIEWER.format("required")), second]),
                "an advisory specialist rejected": (
                    0, [*passed, _card("verify-specialist", t + 3, (t + 5, {"verdict": "reject", "findings": ["Review failed."]}),
                                       body=REVIEWER.format("advisory")), second]),
                "a cancelled Build that never ran between": (0, [*passed, _card("build", t + 50, status="cancelled"), second]),
                "a Build that only says it is merge-only": (
                    1, [*_round(t, t + 9, t + 9), _card("build", t + 90, (t + 95, {"merge_only": True}), body="- Merge-only old head: `x`\n"), second]),
                "another Unit's passes": (1, [*({**c, "body": "- Unit: `other`\n"} for c in passed), second]),
                "a pass on another assignee's Card": (1, [*({**c, "assignee": "someone"} for c in passed), second]),
                "one free, then one charged": (1, [*passed, second, *_round(again, t + 190, t + 190, verdict="reject"),
                                                   _card("build", t + 200, (t + 220, {}))]),
            }

        today = int(time.time()) // DAY * DAY
        names = list(cases(0))
        with isolated_hermes_home(stores=True) as home:
            days = {name: today - (len(names) - i) * DAY for i, name in enumerate(names)}
            for i, name in enumerate(names):
                _seed(home, f"ws-{i}", [_card("build", days[name], (days[name] + 1, {})), *cases(days[name])[name][1]])
            insights = _get("v2/insights?range=all")
            buckets = {b["start_ms"] // 1000: b["retries"] for b in insights["buckets"]}
            for i, name in enumerate(names):
                with self.subTest(name):
                    want = cases(0)[name][0]
                    self.assertEqual(_units(f"ws-{i}")["search"]["retries"], want)
                    self.assertEqual(_metrics("all", f"ws-{i}")["rework"], _rework(want))
                    self.assertEqual(buckets[days[name]], {"retries": want, "units": 1})
            expected = [n for n, _ in cases(0).values()]
            tile = _tile(insights)
            self.assertEqual((tile["numerator"], tile["denominator"], tile["value"]),
                             (sum(expected), len(expected), sum(expected) / len(expected)))
            self.assertEqual(_metrics("all")["rework"], _rework(*expected))

    def test_repeated_runs_and_a_creation_tie_change_no_charge(self):
        t = int(time.time()) - 1000
        with isolated_hermes_home(stores=True) as home:
            # Every Card of the round shares its second, so only the board's order says which Build it reviewed.
            _seed(home, "ws", [_card("build", t, (t, {}), (t, {})), _card("verify-code", t, (t, "reject"), (t, "pass")),
                               _card("build", t, (t + 1, {}), (t + 2, {}), (t + 3, {})), _card("verify-code", t, (t, "pass")),
                               _card("build", t, (t + 4, {}), body=SELECTED)])
            self.assertEqual(_metrics("all")["rework"], _rework(2, runs=2.0))
            tile = _tile(_get("v2/insights?range=all"))
            self.assertEqual((tile["numerator"], tile["denominator"]), (2, 1))


class TestReportPopulations(unittest.TestCase):
    """What came before a window decides the charges inside it and is never counted there."""

    def _history(self, home: Path, now: int) -> None:
        """Four Units that spent one Retry ten days ago; one day ago each got a third Build after its second passed."""
        old, new = now - 10 * DAY, now - DAY
        for ws, late, third in (("on-time", 0, [(new + 9, {})]), ("late", 1, [(new + 9, {})]), (None, 1, [(new + 9, {})]),
                                ("queued", 0, [])):
            _seed(home, ws, [_card("build", old, (old + 1, {})), *_round(old, old + 9, old + 9, verdict="reject"),
                             _card("build", old + 10, (old + 11, {}), (old + 12, {})), *_round(old + 10, new, new + late),
                             _card("build", new, *third)])

    def test_metrics_reads_the_round_before_its_window_and_not_the_spend(self):
        with isolated_hermes_home(stores=True) as home:
            self._history(home, int(time.time()))
            self.assertEqual(_metrics("7d", "on-time")["rework"], _rework(0))
            self.assertEqual(_metrics("7d", "late")["rework"], _rework(1))
            # Delivery counts even before a worker runs; no duration or run is invented.
            self.assertEqual(_metrics("7d", "queued")["rework"], _rework(0, runs=None))
            week = _metrics("7d")
            self.assertEqual(week["rework"], _rework(0, 1, 1, 0), "a reassigned Build has its history too")
            self.assertEqual((week["totals"]["cards"], week["phases"]["build"]["count"], week["phases"]["verify-code"]["count"]),
                             (4, 4, 0), "evidence is never counted")
            self.assertEqual(_metrics("all")["rework"], _rework(1, 2, 2, 1, runs=round(15 / 11, 2)))

    def test_insights_dates_a_unit_once_by_its_first_build(self):
        with isolated_hermes_home(stores=True) as home:
            self._history(home, int(time.time()))
            week = _get("v2/insights?range=7d")
            self.assertEqual(_tile(week), {"key": "avg_retries", "label": "Avg retries per unit", "value": None, "previous": 1.5,
                                           "delta": None, "numerator": 0, "denominator": 0})
            month = _get("v2/insights?range=30d")
            self.assertEqual((_tile(month)["numerator"], _tile(month)["denominator"]), (6, 4))
            self.assertEqual([b["retries"] for b in month["buckets"] if b["retries"]["units"]], [{"retries": 6, "units": 4}])
            for key, plain in (("7d", week), ("30d", month)):
                paired = _get(f"v2/insights?range={key}&performance=1")
                self.assertEqual([paired[k] for k in ("buckets", "tiles")], [plain[k] for k in ("buckets", "tiles")])

    def test_units_stay_apart_by_workstream_repository_and_stamp(self):
        t = int(time.time()) - 1000
        meta = {"repo": "acme/api", "pr_number": 1}
        with isolated_hermes_home(stores=True) as home:
            _write_registry(home, {"acme-api": {"repo": "acme/api"}, "acme-web": {"repo": "acme/web"}}, None)
            _seed(home, "ws-a", [_card("build", t, (t + 1, meta)), *_round(t, t + 9, t + 9), _card("build", t + 10, (t + 11, meta))])
            _seed(home, "ws-b", [_card("build", t, (t + 1, {**meta, "repo": "acme/web"})), _card("build", t + 10, status="ready"),
                                 _card("build", t, (t + 1, {}), (t + 2, {}), (t + 3, {}), unit=None),
                                 _card("build", t, status="todo", unit=None), _card("build", t, status="todo", unit="unstarted"),
                                 _card("build", t, (t + 1, {}), unit="theirs", assignee="someone")])
            # Two delivered repairs no longer have Cards. Multiple runs alone do not cost Retries.
            for i in (1, 2):
                seed_build("ws-b", f"removed-{i}", None, repository="acme/web", created=t + i, seq=20 + i)
            self.assertEqual(_metrics("all")["rework"], _rework(0, 1, 2, runs=round(6 / 4, 2)))
            for repo, want in (("acme-api", (0, 1)), ("acme-web", (3, 2))):
                tile = _tile(_get(f"v2/insights?range=all&repo={repo}"))
                self.assertEqual((tile["numerator"], tile["denominator"]), want, repo)

    def test_reads_repeat_without_a_write_or_a_query_per_unit(self):
        from factonio import metrics

        def dump(home: Path) -> list[str]:
            out = []
            for store in ("kanban.db", "plugin-data/factonio/ledger.db"):
                with closing(sqlite3.connect(home / store)) as db:
                    out += list(db.iterdump())
            return out

        def queries(home: Path) -> int:
            seen: list[str] = []
            opener = metrics._open_ro

            def traced(path: Path) -> Any:
                conn = opener(path)
                conn.set_trace_callback(seen.append)
                return conn

            with mock.patch.object(metrics, "_open_ro", traced):
                metrics.compute_metrics(home / "kanban.db", range_key="7d")
            return len(seen)

        with isolated_hermes_home(stores=True) as home:
            now = int(time.time())
            self._history(home, now)
            before, few = dump(home), queries(home)
            reads = (lambda: _metrics("7d"), lambda: _get("v2/insights?range=30d"), lambda: _get("v2/insights?range=30d&performance=1"))
            first = [read() for read in reads]
            for read, was in zip(reads, first, strict=True):
                again = read()
                self.assertEqual([again.get(k) for k in ("rework", "tiles", "buckets")], [was.get(k) for k in ("rework", "tiles", "buckets")])
            self.assertEqual(dump(home), before)
            for n in range(12):
                _seed(home, f"more-{n}", [_card("build", now - 9 * DAY, (now - 9 * DAY, {})), _card("build", now - DAY, (now, {}))])
            self.assertEqual(queries(home), few)

    def test_empty_and_refused_requests_answer_as_before(self):
        with isolated_hermes_home(stores=True) as home:
            self.assertEqual(_metrics("all")["rework"], _rework(runs=None))
            self.assertIsNone(_tile(_get("v2/insights?range=all"))["value"])
            with self.assertRaisesRegex(ValueError, "Unsupported range"):
                _metrics("24h")
            refused = _api().get(f"{API}/v2/insights?range=90d")
            self.assertEqual((refused.status_code, refused.json()["detail"]["code"]), (422, "invalid_request"))
            (home / "kanban.db").write_bytes(b"not a database, not a database, not a database")
            broken = _api().get(f"{API}/v2/insights?range=all")
            self.assertEqual((broken.status_code, broken.json()["detail"]["code"]), (503, "store_unavailable"))
            self.assertIsNone(_metrics("all")["rework"]["total_retries"])


class TestSpecialistBuildCharges(unittest.TestCase):
    """The limit and both reports count accepted reruns, not the Cards left on the board."""

    def _reported(self, workstream: str) -> tuple[int, int]:
        """``(Retries, Units)``, the same in both reports."""
        rework, tile = _metrics("all", workstream)["rework"], _tile(_get("v2/insights?range=all"))
        counted = rework["total_retries"], rework["units_total"]
        self.assertEqual((tile["numerator"], tile["denominator"]), counted)
        self.assertEqual(rework["avg_executions_per_unit"], 1 + counted[0])
        return counted

    def _review(self, fx: Any, *verdicts: str) -> None:
        reruns.TestSharedRetries._reviewed(self, fx, *verdicts)  # type: ignore[arg-type]

    def _spent(self) -> int:
        return int(_units(reruns.WS)[reruns.UNIT]["retries"])

    def test_a_timely_replacement_frees_the_build_but_costs_one_retry(self):
        for verdicts, charge in ((("reject",), 1), (("reject", "pass"), 0), (("reject", "reject", "pass"), 0), (("reject", "reject"), 1)):
            with self.subTest(verdicts=verdicts), reruns.fixture(max_retries=5) as fx:
                self._review(fx, *verdicts)
                spent = len(verdicts) - 1
                self.assertEqual(self._reported(reruns.WS), (spent, 1))
                self.assertTrue(reruns._build()["ok"])
                self.assertEqual((self._reported(reruns.WS), self._spent()), ((charge + spent, 1), charge + spent))

    def test_later_evidence_cannot_change_a_charge(self):
        with self.subTest("late"), reruns.fixture(max_retries=5) as fx:
            self._review(fx, "reject")
            reruns._archive(reruns._build()["task_id"])
            fx.settle(card=fx.tool()["card_id"])
            self.assertEqual(self._reported(reruns.WS), (2, 1))
        for name in ("missing", "torn"):
            with self.subTest(name), reruns.fixture(max_retries=5) as fx:
                self._review(fx, "reject", "pass")
                reruns._build()
                self.assertEqual(self._reported(reruns.WS), (1, 1))
                with reruns.damaged_round(name):
                    from factonio.projections import memo
                    memo.clear()
                    self.assertEqual(_api().get(f"{API}/v2/insights?range=all").status_code, 503)
                    self.assertIsNone(_metrics("all", reruns.WS)["rework"]["total_retries"])
                self.assertEqual(self._reported(reruns.WS), (1, 1))

    def test_the_recorded_answer_outlives_both_cards(self):
        with reruns.fixture(max_retries=5) as fx:
            self._review(fx, "reject", "pass")
            build = reruns._build()["task_id"]
            with closing(sqlite3.connect(fx.home / "kanban.db")) as db, db:
                self.assertEqual(db.execute("UPDATE tasks SET body = '' WHERE id = ?", (build,)).rowcount, 1)
            self.assertEqual(self._reported(reruns.WS), (1, 1))
            passed = reruns._rows()[0]["card_id"]
            for card in (passed, build):
                reruns._archive(card)
                reruns._delete(card)
                self.assertEqual((self._reported(reruns.WS), self._spent()), ((1, 1), 1))

    def test_a_proven_merge_only_build_neither_counts_nor_splits_the_round(self):
        from factonio.orchestrator import spawn_build_card

        with merge_only.fixture(merge_only.CONFLICT, tasks=merge_only.round_cards(), runs=merge_only.verified) as fx:
            build_history(merge_only.round_cards(), merge_only.verified(fx.head), persist=True, repository=merge_only.REPO)
            fx.move_base(merge_only.TRUNK)
            card, head = merge_only.ask(fx)["task_id"], merge_only.integrate(fx)
            merge_only.finish(card, head)
            seed_build(merge_only.WS, card, "u1", repository=merge_only.REPO, created=0, seq=0,
                       handoff={"head_sha": head, "pr_number": merge_only.PR})
            self.assertEqual(self._reported(merge_only.WS), (0, 1))
            self.assertTrue(spawn_build_card(merge_only.REPO, merge_only.WS, "more", "more", unit="u1")["ok"])
            self.assertEqual((self._reported(merge_only.WS), merge_only.retries()), ((0, 1), 0))
            from factonio import ledger
            with mock.patch("factonio.verification.retry_charges.replacements", side_effect=ledger.LedgerUnavailable("gone")):
                unavailable = _metrics("all")["rework"]
                for field in ("units_total", "total_retries", "first_pass_rate", "avg_retries_per_unit"):
                    self.assertIsNone(unavailable[field], field)


class TestRecoveredEvidence(unittest.TestCase):
    """Neither a cheaper figure nor a cached error may escape an incomplete read."""

    MODES = ("v2/insights?range=all", "v2/insights?range=all&performance=1")

    def _recovers(self, workstream: str, spent: int, *reads: str) -> None:
        """Each of ``reads`` fails during one cold Insights request, in either mode; no store changes afterwards."""
        from factonio.projections import insights, memo
        from factonio.projections.watermark import read_watermark

        client, mark = _api(), read_watermark()

        def counted(path: str) -> tuple[int, int]:
            payload = client.get(f"{API}/{path}").raise_for_status().json()
            return _tile(payload)["numerator"], _tile(payload)["denominator"]

        for read in reads:
            for first, other in (self.MODES, self.MODES[::-1]):
                with self.subTest(read=read, first=first), mock.patch("time.time", return_value=time.time()):
                    memo.clear()  # a cold start; nothing is cleared between the requests below
                    from factonio import ledger
                    error = ledger.LedgerUnavailable("unavailable") if read == "factonio.ledger.histories" else sqlite3.OperationalError("disk I/O error")
                    with mock.patch(read, side_effect=error) as failed:
                        self.assertEqual(client.get(f"{API}/{first}").status_code, 503)
                    failed.assert_called()
                    after = [counted(first), counted(other)]
                    rework = _metrics("all", workstream)["rework"]
                    after.extend([(rework["total_retries"], rework["units_total"]), counted(first)])
                    expected = (spent, 1)
                    self.assertEqual(after, [expected] * 4)
                    with mock.patch.object(insights, "_read_stores", side_effect=AssertionError("read again")):
                        self.assertEqual([counted(first), counted(other)], [expected] * 2, "a complete read is kept")
                    self.assertEqual(read_watermark(), mark)

    def test_a_failed_replacement_read_charges_only_the_request_it_failed(self):
        with reruns.fixture(max_retries=5) as fx:
            reruns.TestSharedRetries._reviewed(self, fx, "reject", "pass")  # type: ignore[arg-type]
            self.assertTrue(reruns._build()["ok"])
            self._recovers(reruns.WS, 1, "factonio.verification.retry_charges.replacements", "factonio.verification.retry_charges.reviews")

    def test_a_board_with_an_empty_ledger_is_read_once(self):
        from factonio.projections import insights, memo

        with isolated_hermes_home(stores=True) as home:
            from factonio import ledger
            self.assertEqual(ledger.read("factory"), [])
            self.assertEqual(list((home / "plugin-data/factonio").glob("*.db")), [ledger.ledger_path()])
            for mode in self.MODES:
                memo.clear()
                with self.subTest(mode), mock.patch.object(insights, "_read_stores", wraps=insights._read_stores) as read:
                    for _ in range(2):
                        self.assertEqual(_api().get(f"{API}/{mode}").status_code, 200)
                    self.assertEqual(read.call_count, 1)

    def test_a_failed_merge_only_read_charges_only_the_request_it_failed(self):
        from factonio.orchestrator import spawn_build_card

        with merge_only.fixture(merge_only.CONFLICT, tasks=merge_only.round_cards(), runs=merge_only.verified) as fx:
            build_history(merge_only.round_cards(), merge_only.verified(fx.head), persist=True, repository=merge_only.REPO)
            fx.move_base(merge_only.TRUNK)
            card, head = merge_only.ask(fx)["task_id"], merge_only.integrate(fx)
            merge_only.finish(card, head)
            seed_build(merge_only.WS, card, "u1", repository=merge_only.REPO, created=0, seq=0,
                       handoff={"head_sha": head, "pr_number": merge_only.PR})
            self.assertTrue(spawn_build_card(merge_only.REPO, merge_only.WS, "more", "more", unit="u1")["ok"])
            self._recovers(merge_only.WS, 0, "factonio.ledger.histories")
