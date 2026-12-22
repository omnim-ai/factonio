"""One Retry count for every reader: the same stored board and Decision Trail through admission, the assessment, the
findings ledger, Thread Cards, the watchdog, KPIs, Insights and `/v2`."""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import time
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import metrics, trail  # noqa: E402
from factonio.metrics import kpi  # noqa: E402
from factonio.projections import insights, memo, workstreams  # noqa: E402
from factonio.runtime import watchdog  # noqa: E402
from factonio.verification import panel  # noqa: E402
from tests import test_findings_ledger as fl  # noqa: E402
from tests.test_findings_ledger import REPO, SPECIALIST, WS, _board, _bodies, _register, _seed, run  # noqa: E402
from tests.test_glossary_read_compat import _card, _fail, _verdict  # noqa: E402
from tests.test_retry_limit import _spawn  # noqa: E402
from tests.test_orchestrator_unit_guards import _tools  # noqa: E402

REJECT = run("reject", [{"rule": "r", "kind": "code", "issue": "broken"}])
TRUNCATED = {"outcome": "completed", "metadata": '{"verdict":"reject"'}


def card(cid: str, kind: str, n: int, *, header: str = "", **kw: Any) -> dict[str, Any]:
    """A Card of the Unit's one Change, so `/v2` serves the Unit as one."""
    return fl.card(cid, kind, n, header=f"{header}- Pull Request: `{REPO}#7`\n", **kw)


def specialist(cid: str, n: int) -> dict[str, Any]:
    return card(cid, "specialist", n, header=SPECIALIST.format(role="required"))


@contextlib.contextmanager
def stored(cards: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], receipts: Any = (), *, limit: int = 5
           ) -> Iterator[None]:
    """An isolated board and Trail holding this history, all of it within the last three hours."""
    with isolated_hermes_home() as home:
        _register(home, max_retries=limit)
        now = int(time.time()) - 9000
        _seed([{**c, "created_at": now + c["created_at"]} for c in cards], runs)
        for build_id, evidence in receipts:
            trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build_id,
                               evidence=evidence)
        memo.clear()
        yield


def lose_receipt_body(build_id: str) -> None:
    """A receipt whose stored evidence is no JSON (the Trail is append-only, so it is written that way)."""
    with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn, conn:
        conn.execute("INSERT INTO decisions (id, ts, workstream, repo_slug, phase, card_id, actor, decision, why, "
                     "evidence_json, result) VALUES ('d_lost', '2026-01-01T00:00:00Z', ?, ?, 'verify', ?, 'system', "
                     "'mechanical_verify', '', '{\"status\": \"fa', 'fail')", (WS, REPO, build_id))
    memo.clear()


def readers() -> dict[str, Optional[int]]:
    """Each reader's Retries of the one Unit; ``None``: it reports no count."""
    cards = metrics.thread_cards(_board(), workstream=WS)["workstreams"][WS]["units"]["u1"]
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        conn.row_factory = sqlite3.Row
        blocked = [dict(r) for r in conn.execute("SELECT id, title, body, status, tenant AS workstream, skills, created_at "
                                                 "FROM tasks ORDER BY rowid")]
        newest = [t for t in blocked if "build" in t["skills"]][-1]
    rework = kpi._compute_kanban_metrics(_board(), range_key="7d", workstream=None, assignee="factonio", now=None)["rework"]
    units = [f.value for f in insights.load_snapshot()[0] if f.kind == "unit"]
    [(detail, _facts)] = workstreams.load_views(only=WS)
    summaries = [u["retry_summary"] for u in detail["units"]]  # a queued Build without a Change is served apart
    used = {None if s is None else s["used"] for s in summaries}
    return {
        "cards": cards["retries"],
        "watchdog": watchdog._blocked_unit_retries(_board(), [{**newest, "status": "blocked"}], "factonio").get(newest["id"]),
        "kpi": rework["total_retries"] if rework["units_total"] else None,
        "insights": int(units[0]) - 1 if units else None,
        "v2": used.pop() if len(used) == 1 else -1,
    }


class TestReadersAgree(unittest.TestCase):
    def test_round_charge_readers_give_one_count_for_the_same_history(self):
        build = {b: [run()] for b in ("t_a", "t_b")}
        a, b = card("t_a", "build", 0), card("t_b", "build", 40)
        histories: dict[str, tuple[list[dict[str, Any]], dict[str, Any], list[Any]]] = {
            "Code Check": ([a, card("t_v", "code", 20), b], {"t_v": [REJECT]}, []),
            "archived check": ([a, card("t_v", "code", 20, status="archived"), b], {"t_v": [REJECT]}, []),
            "required specialist": ([a, specialist("t_s", 20), b], {"t_s": [run("reject", ["broken"], reviewer_id="sec", reason="r")]}, []),
            "receipt": ([a, b], {}, [("t_a", {"status": "fail", "unit": "u1"})]),
            "late check of the first Build": ([a, b, {**card("t_v", "code", 60), "parents": ("t_a",)}], {"t_v": [REJECT]}, []),
        }
        for name, (cards, runs, receipts) in histories.items():
            with self.subTest(name), stored(cards, {**build, **runs}, receipts):
                self.assertEqual(readers(), dict.fromkeys(readers(), 1))
        with stored([a, card("t_v", "code", 20), b], {**build, "t_v": [run("pass")]}):
            self.assertEqual(readers(), {**dict.fromkeys(readers(), 0), "v2": None})  # `/v2`: null for a clean Unit

    def test_round_charge_readers_report_no_count_for_unreadable_evidence(self):
        cards = [card("t_a", "build", 0), card("t_v", "code", 20), card("t_b", "build", 40)]
        runs = {b: [run(), run()] for b in ("t_a", "t_b")}  # re-runs: `/v2` would otherwise serve a zero summary
        for name, check in (("check", TRUNCATED), ("receipt", run("pass"))):
            with self.subTest(name), stored(cards, {**runs, "t_v": [check]}):
                if name == "receipt":
                    lose_receipt_body("t_a")
                self.assertEqual(readers(), dict.fromkeys(readers()))

    def test_round_charge_readers_metrics_window_keeps_a_charge_decided_before_it(self):
        cards = [card("t_a", "build", 0), card("t_v", "code", 20), card("t_b", "build", 40)]
        with stored(cards, {"t_a": [run()], "t_v": [REJECT], "t_b": [run()]}):
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("UPDATE tasks SET created_at = created_at - 864000 WHERE id IN ('t_a', 't_v')")
            rework = kpi._compute_kanban_metrics(_board(), range_key="1d", workstream=None, assignee="factonio", now=None)["rework"]
            self.assertEqual((rework["units_total"], rework["total_retries"]), (1, 1))

    def test_round_charge_readers_open_the_trail_once_however_many_units(self):
        opens = []
        for n in (1, 32):
            cards = [card(f"t_{i}_{j}", "build", 40 * j, unit=f"u{i}") for i in range(n) for j in range(2)]
            with stored(cards, {}):
                with mock.patch.object(trail, "_open_trail_ro", wraps=trail._open_trail_ro) as opened:
                    metrics.thread_cards(_board(), workstream=WS)
                    watchdog._blocked_unit_retries(_board(), [{**cards[-1], "status": "blocked", "workstream": WS}], "factonio")
                    insights.load_snapshot()
                    workstreams.load_views(only=WS)
                opens.append(opened.call_count)
        self.assertEqual(opens[0], opens[1])


class TestAdmission(unittest.TestCase):
    def test_round_charge_allowance_unreadable_evidence_refuses_without_a_card_or_an_assessment(self):
        tools = _tools()
        a, v, b = card("t_a", "build", 0), card("t_v", "code", 20), card("t_b", "build", 40)
        w = card("t_w", "code", 60)
        cases: dict[str, tuple[list[Any], dict[str, Any], int]] = {
            "newest check": ([a, v], {"t_v": [TRUNCATED]}, 5),
            "earlier check, newest Build rejected": ([a, v, b, w], {"t_v": [TRUNCATED], "t_w": [REJECT]}, 5),
            "at a limit of 1": ([a, v, b, w], {"t_v": [TRUNCATED], "t_w": [REJECT]}, 1),
        }
        for name, (cards, runs, limit) in cases.items():
            with self.subTest(name), stored(cards, {"t_a": [run()], "t_b": [run()], **runs}, limit=limit):
                self._assert_refused(tools, set(_bodies()))
        with stored([a, b, w], {"t_a": [run()], "t_b": [run()], "t_w": [REJECT]}):
            lose_receipt_body("t_a")
            self._assert_refused(tools, {"t_a", "t_b", "t_w"})

    def _assert_refused(self, tools: Any, before: set[str]) -> None:
        out = _spawn(tools)
        self.assertIs(out["ok"], False, out)
        self.assertIn("Retry count unknown", out["error"])
        self.assertIn("retries used: unknown", out["error"])
        self.assertEqual({k: out["retry_limit"][k] for k in ("retries_used", "assessment_task_id", "awaiting")},
                         {"retries_used": None, "assessment_task_id": None, "awaiting": "evidence"})
        self.assertEqual(set(_bodies()), before)

    def test_round_charge_allowance_the_last_retry_is_allowed_and_the_real_limit_assesses_once(self):
        tools = _tools()
        with stored([card("t_a", "build", 0), card("t_v", "code", 20)], {"t_a": [run()], "t_v": [REJECT]}, limit=1):
            retry = _spawn(tools)
            self.assertIs(retry["ok"], True, retry)
            self.assertIn("this is Retry 1 of max_retries 1", _bodies()[retry["task_id"]])
            self.assertEqual(readers(), dict.fromkeys(readers(), 1))  # reserved before its worker starts
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (retry["task_id"],))
            late = {**card("t_w", "code", 0), "created_at": int(time.time()) + 60, "parents": (retry["task_id"],)}
            _seed([late], {"t_w": [REJECT]})
            first, again = _spawn(tools), _spawn(tools)
            self.assertEqual((first["ok"], first["retry_limit"]["retries_used"]), (False, 1), first)
            self.assertIsNotNone(first["retry_limit"]["assessment_task_id"])
            self.assertEqual(first["retry_limit"]["assessment_task_id"], again["retry_limit"]["assessment_task_id"])

    def test_round_charge_readers_the_ledger_never_calls_an_uncharged_build_a_retry(self):
        tools = _tools()
        for check, line in ((run("inconclusive"), "this is not a Retry; max_retries 5"),
                            (REJECT, "this is Retry 1 of max_retries 5")):
            with self.subTest(line), stored([card("t_a", "build", 0), card("t_v", "code", 20)],
                                               {"t_a": [run()], "t_v": [check]}):
                out = _spawn(tools)
                self.assertIs(out["ok"], True, out)
                self.assertIn(line, _bodies()[out["task_id"]])


class TestBinding(unittest.TestCase):
    trail: dict[str, Any] = {}

    def _charged(self, tasks: list[dict[str, Any]], runs: Any) -> Any:
        rows = {"t1": [r for found in self.trail.values() for r in found]}
        return panel.summarize_unit_retries(tasks, runs, max_retries=3, verify_rows=rows)["by_unit"]["u"]["charged_ids"]

    def test_round_charge_evidence_one_check_rejects_one_build_and_only_of_its_own_unit(self):
        a, b, c = (_card(i, unit="u", created=n) for i, n in (("a", 0), ("b", 2), ("c", 6)))
        late, runs = _card("v", phase="verify-diff", unit="u", created=4), {"v": [_verdict("reject")]}
        row = _fail("a", "spawn_verify", evidence={"verify_code_task_id": "v", "unit": "u"})
        for rows, parents, charged in (({}, ["a"], ["b"]), ({"spawn_verify": [row]}, [], ["b"]),
                                        ({"spawn_verify": [row]}, ["b"], ["c"]), ({}, [], ["c"])):
            with self.subTest(rows=rows, parents=parents):
                self.trail = rows
                self.assertEqual(self._charged([a, b, {**late, "parents": parents}, c], runs), charged)
        self.trail, (x, w, y) = {}, ({**c, "created_at": 1} for c in (a, late, b))
        self.assertEqual((self._charged([x, w, y], runs), self._charged([x, y, w], runs)), (["b"], []))  # read order
        self.trail = {"spawn_verify": [row]}
        other = {**late, "body": "- Unit: `w`\n"}
        self.assertEqual(self._charged([a, other, b], runs), [])  # the check's own stamp wins
        self.assertEqual(self._charged([a, {**late, "body": ""}, b], runs), ["b"])  # unstamped: the row's
        self.trail = {"spawn_verify": [{**row, "evidence": {"verify_code_task_id": "v", "unit": "w"}}]}
        self.assertEqual(self._charged([a, b], runs), [])


class TestStoredMetadata(unittest.TestCase):
    def test_round_charge_evidence_survives_the_v2_run_reader(self):
        from factonio.projections.workstream_reads import load_runs

        conn = sqlite3.connect(":memory:")
        conn.executescript("CREATE TABLE tasks (id TEXT, tenant TEXT); CREATE TABLE task_runs (id INTEGER PRIMARY KEY, "
                           "task_id TEXT, started_at INTEGER, ended_at INTEGER, outcome TEXT, metadata TEXT);"
                           "INSERT INTO tasks VALUES ('t_1', 'ws-a');")
        stored_as = {'{"verdict":"rej': '{"verdict":"rej', '["reject"]': '["reject"]', "{}": "{}", '{"big": 1}': "{}",
                     '{"verdict": null}': '{"verdict":null,"reviewer_id":null}', None: None,
                     '{"verdict": "pass", "reviewer_id": "sec", "big": 1}': '{"verdict":"pass","reviewer_id":"sec"}'}
        conn.executemany("INSERT INTO task_runs (task_id, metadata) VALUES ('t_1', ?)", [(m,) for m in stored_as])
        self.assertEqual([r["metadata"] for r in load_runs(conn, ["ws-a"])[0]["t_1"]], list(stored_as.values()))


if __name__ == "__main__":
    unittest.main()
