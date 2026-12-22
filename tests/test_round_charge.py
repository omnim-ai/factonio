"""One Retry count for every reader: the same stored board and Decision Trail through admission, the assessment, the
findings ledger, Thread Cards, the watchdog, KPIs, Insights and `/v2`."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import metrics, trail  # noqa: E402
from factonio.metrics import kpi  # noqa: E402
from factonio.metrics.unit_retries import unit_executions  # noqa: E402
from factonio.projections import insights, memo, workstreams  # noqa: E402
from factonio.runtime import watchdog  # noqa: E402
from factonio.verification import panel, retry_assessment as ra  # noqa: E402
from factonio.verification.findings_ledger import unit_builds  # noqa: E402
from tests import test_findings_ledger as fl  # noqa: E402
from tests.test_findings_ledger import REPO, SPECIALIST, WS, _board, _bodies, _register, _seed, run  # noqa: E402
from tests.test_glossary_read_compat import _card, _fail, _verdict  # noqa: E402
from tests.test_retry_limit import _spawn, assert_assessment_replayed, assert_spawn_refused  # noqa: E402
from tests.test_orchestrator_unit_guards import _tools  # noqa: E402

REJECT = run("reject", [{"rule": "r", "kind": "code", "issue": "broken"}])
TRUNCATED = {"outcome": "completed", "metadata": '{"verdict":"reject"'}


def card(cid: str, kind: str, n: int, *, header: str = "", **kw: Any) -> dict[str, Any]:
    """A Card of the Unit's one Change, so `/v2` serves the Unit as one."""
    return fl.card(cid, kind, n, header=f"{header}- Pull Request: `{REPO}#7`\n", **kw)


def specialist(cid: str, n: int, role: str = "required", **kw: Any) -> dict[str, Any]:
    return card(cid, "specialist", n, header=SPECIALIST.format(role=role), **kw)


def result(verdict: str = "reject", **change: Any) -> dict[str, Any]:
    """The specialist reviewer ``sec``'s completion, as the Merge Gate requires it."""
    return run(verdict, ["broken"], **{"reviewer_id": "sec", "head_sha": fl.SHA1, "reason": "r", **change})


@contextlib.contextmanager
def stored(cards: list[dict[str, Any]], runs: dict[str, list[dict[str, Any]]], receipts: Any = (), *, limit: int = 5
           ) -> Iterator[Path]:
    """An isolated board and Trail holding this history, all of it within the last three hours."""
    with isolated_hermes_home() as home:
        _register(home, max_retries=limit)
        now = int(time.time()) - 9000
        _seed([{**c, "created_at": now + c["created_at"]} for c in cards], runs)
        for build_id, evidence in receipts:
            trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build_id,
                               evidence=evidence)
        memo.clear()
        yield home


def lose_receipt_body(build_id: str, text: str = '{"status": "fa', decision: str = "mechanical_verify") -> None:
    """A receipt (or another ``decision``) whose stored evidence is ``text`` (the Trail is append-only, so it is written that way)."""
    with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn, conn:
        conn.execute("INSERT INTO decisions (id, ts, workstream, repo_slug, phase, card_id, actor, decision, why, "
                     "evidence_json, result) VALUES ('d_lost', '2026-01-01T00:00:00Z', ?, ?, 'verify', ?, 'system', "
                     "?, '', ?, 'fail')", (WS, REPO, build_id, decision, text))
    memo.clear()


def blocked_retries(build: dict[str, Any]) -> Optional[int]:
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        conn.row_factory = sqlite3.Row
        return watchdog._blocked_unit_retries(conn, [build], "factonio").get(build["id"])


def served() -> list[Optional[int]]:
    """The Retries of each served `/v2` Unit, the same in the list summary and in the detail (a null summary: 0)."""
    [(detail, _facts)] = workstreams.load_views(only=WS)
    summaries = [u["retry_summary"] for u in detail["units"]]
    assert summaries == [u["retry_summary"] for u in workstreams.summary_of(detail, ())["units"]]
    assert all(s is None or s["unknown"] == (s["used"] is None) for s in summaries)
    return [0 if s is None else s["used"] for s in summaries]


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
    used = set(served())  # a queued Build without a Change is served apart
    return {
        "cards": cards["retries"],
        "watchdog": blocked_retries({**newest, "status": "blocked"}),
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
            "required specialist": ([a, specialist("t_s", 20), b], {"t_s": [result()]}, []),
            "receipt": ([a, b], {}, [("t_a", {"status": "fail", "unit": "u1"})]),
            "late check of the first Build": ([a, b, {**card("t_v", "code", 60), "parents": ("t_a",)}], {"t_v": [REJECT]}, []),
        }
        for name, (cards, runs, receipts) in histories.items():
            with self.subTest(name), stored(cards, {**build, **runs}, receipts):
                self.assertEqual(readers(), dict.fromkeys(readers(), 1))
        with stored([a, card("t_v", "code", 20), b], {**build, "t_v": [run("pass")]}):
            self.assertEqual(readers(), dict.fromkeys(readers(), 0))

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
        with stored(cards, {"t_a": [run()], "t_v": [REJECT]}):  # `t_b` is reserved: no worker started yet
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("UPDATE tasks SET created_at = created_at - 864000 WHERE id IN ('t_a', 't_v')")
            out = metrics.compute_metrics(_board(), range_key="1d")["rework"]
            self.assertEqual((out["units_total"], out["total_retries"]), (1, 1))

    def test_round_charge_readers_metrics_read_the_trail_they_are_given(self):
        with stored([card("t_a", "build", 0), card("t_b", "build", 40)], {b: [run()] for b in ("t_a", "t_b")},
                    [("t_a", {"status": "fail", "unit": "u1"})]) as home:
            totals = [metrics.compute_metrics(_board(), range_key="7d", trail_db=db)["rework"]["total_retries"]
                      for db in (None, home / "absent.db", home)]
            self.assertEqual(totals, [1, None, None])  # the active Trail, a missing one, one that cannot be read

    def test_round_charge_readers_report_no_count_for_a_missing_trail(self):
        with stored([card("t_a", "build", 0), card("t_b", "build", 40)], {b: [run()] for b in ("t_a", "t_b")},
                    [("t_a", {"status": "fail", "unit": "u1"})], limit=1):
            for path in trail.trail_db_path().parent.glob("trail.db*"):
                path.unlink()
            memo.clear()
            self.assertEqual(readers(), dict.fromkeys(readers()))
            assert_spawn_refused(self, _tools(), None)

    def test_round_charge_readers_open_the_trail_once_however_many_units(self):
        opens = []
        for n in (1, 32):
            cards = [card(f"t_{i}_{j}", "build", 40 * j, unit=f"u{i}") for i in range(n) for j in range(2)]
            with stored(cards, {}):
                with mock.patch.object(trail, "_open_trail_ro", wraps=trail._open_trail_ro) as opened:
                    metrics.thread_cards(_board(), workstream=WS)
                    blocked_retries({**cards[-1], "status": "blocked", "workstream": WS})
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
                self._assert_refused(tools)
        with stored([a, b, w], {"t_a": [run()], "t_b": [run()], "t_w": [REJECT]}):
            lose_receipt_body("t_a")
            self._assert_refused(tools)

    def _assert_refused(self, tools: Any) -> None:
        out = assert_spawn_refused(self, tools, "evidence")
        self.assertIn("Retry count unknown", out["error"])
        self.assertIn("retries used: unknown", out["error"])
        self.assertEqual((out["retry_limit"]["retries_used"], out["retry_limit"]["assessment_task_id"]), (None, None))

    def test_round_charge_allowance_the_last_retry_is_allowed_and_the_real_limit_assesses_once(self):
        tools = _tools()
        with stored([card("t_a", "build", 0), card("t_v", "code", 20)], {"t_a": [run()], "t_v": [REJECT]}, limit=1):
            retry = self._assert_ledger_line(tools, "this is Retry 1 of max_retries 1")
            self.assertEqual(readers(), dict.fromkeys(readers(), 1))  # reserved before its worker starts
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (retry,))
            late = {**card("t_w", "code", 0), "created_at": int(time.time()) + 60, "parents": (retry,)}
            _seed([late], {"t_w": [REJECT]})
            assert_assessment_replayed(self, tools, used=1)

    def test_round_charge_readers_the_ledger_never_calls_an_uncharged_build_a_retry(self):
        tools = _tools()
        for check, line in ((run("inconclusive"), "this is not a Retry; max_retries 5"),
                            (REJECT, "this is Retry 1 of max_retries 5")):
            with self.subTest(line), stored([card("t_a", "build", 0), card("t_v", "code", 20)],
                                               {"t_a": [run()], "t_v": [check]}):
                self._assert_ledger_line(tools, line)

    def _assert_ledger_line(self, tools: Any, line: str) -> str:
        """The id of a new Build Card, which must be allowed and state its Retry number as ``line``."""
        out = _spawn(tools)
        self.assertIs(out["ok"], True, out)
        self.assertIn(line, _bodies()[out["task_id"]])
        return str(out["task_id"])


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

    def test_round_charge_readers_executions_match_the_count(self):
        tasks = [_card("a", unit="u"), _card("b", unit="u"), _card("l"), _card("m"), _card("never")]
        runs = {"a": [{}, {}], "l": [{}, {}, {}], "m": [{}]}
        for rows, own, want in (({"t1": [_fail("a")]}, tasks, ([1, 1, 2], False)), ({"t1": [_fail("a")]}, tasks[1:], ([1, 1, 2], False)),
                                ({"t1": []}, tasks[1:], ([1, 1], False)),  # `b` alone neither ran nor was charged
                                ({}, tasks, ([], True))):  # an unknown count is left out, never averaged as zero
            entries = panel.summarize_unit_retries(tasks, runs, implicit_unit=True, verify_rows=rows)["entry_of_card"]
            counts, unknown = unit_executions(own, runs, entries)
            self.assertEqual((sorted(counts), unknown), want)


def spawned(build_id: str, *, workstream: str = WS, **evidence: Any) -> None:
    trail.log_decision("spawn_verify", workstream=workstream, repo_slug=REPO, phase="verify", card_id=build_id,
                       evidence={"unit": "u1", **evidence}, result="spawned")


def counted(tasks: list[dict[str, Any]], runs: Any, *rows: dict[str, Any], **kw: Any) -> dict[Any, Any]:
    """``{Unit: charged Build ids}`` of pure Cards and Trail rows."""
    trail_rows: dict[str, list[dict[str, Any]]] = {str(t["workstream"]): [] for t in tasks}
    for row in rows:
        trail_rows.setdefault(row.get("workstream", WS), []).append(row)
    units = panel.summarize_unit_retries(tasks, runs, verify_rows=trail_rows, **kw)["by_unit"]
    return {key: entry["charged_ids"] for key, entry in units.items()}


def row(build_id: str, **evidence: Any) -> dict[str, Any]:
    return {"decision": "spawn_verify", "card_id": build_id, "evidence": {"unit": "u1", **evidence}}


class TestOneOwner(unittest.TestCase):
    """Each recorded rejection belongs to exactly one Build, or proves none."""

    A, B, C = (fl.card(i, "build", n) for i, n in (("t_a", 0), ("t_b", 40), ("t_c", 80)))
    V = fl.card("t_v", "code", 20)
    RUNS = {"t_v": [REJECT]}

    def test_round_charge_evidence_a_parent_link_charges_without_the_checks_own_unit_stamp(self):
        for kind in ("code", "behavior"):
            cards = [c for i in range(4) for c in (
                fl.card(f"t_b{i}", "build", 40 * i, status="ready" if i == 3 else "done"),
                fl.card(f"t_o{i}", "build", 40 * i + 10, unit="u2", header=f"- Pull Request: `{REPO}#8`\n"),
                {**fl.card(f"t_v{i}", kind, 40 * i + 20, unit=None), "parents": [f"t_b{i}"]})]
            runs = {f"t_v{i}": [REJECT] for i in range(4)}
            with self.subTest(kind):
                self.assertEqual(counted(cards, runs), {"u1": ["t_b1", "t_b2", "t_b3"], "u2": []})
                self.assertEqual(counted(cards[:4], runs), {"u1": ["t_b1"], "u2": []})

    def test_round_charge_readers_and_admission_count_parent_linked_checks_without_a_stamp(self):
        for kind in ("code", "behavior"):
            cards = [c for i in range(4) for c in (
                card(f"t_b{i}", "build", 40 * i), {**card(f"t_v{i}", kind, 40 * i + 20, unit=None), "parents": (f"t_b{i}",)})]
            runs = {**{f"t_b{i}": [run()] for i in range(4)}, **{f"t_v{i}": [REJECT] for i in range(4)}}
            with self.subTest(kind), stored(cards, runs, limit=3):
                self.assertEqual(readers(), dict.fromkeys(readers(), 3))
                out = _spawn(_tools())
                self.assertEqual((out["ok"], out["retry_limit"]["retries_used"]), (False, 3), out)

    def test_round_charge_evidence_a_check_is_never_spent_in_two_units_or_twice(self):
        x, y = fl.card("t_x", "build", 10, unit=None), fl.card("t_y", "build", 50, unit=None)
        loose = fl.card("t_v", "code", 20, unit=None)
        for check in (loose, {**loose, "parents": ["t_a"]}):
            self.assertEqual(counted([self.A, x, check, self.B, y], self.RUNS, row("t_a", verify_code_task_id="t_v"),
                                     implicit_unit=True), {"u1": ["t_b"], None: []})
        both = [row(b, verify_code_task_id="t_v") for b in ("t_a", "t_b")]
        self.assertEqual(counted([self.A, self.B, self.C], self.RUNS, *both), {"u1": None})  # a run-only check
        self.assertEqual(counted([self.A, self.B, self.C, {**self.V, "created_at": 190}], self.RUNS, *both), {"u1": None})
        self.assertEqual(counted([self.A, self.B, self.C], {"t_v": [run("pass")]}, *both), {"u1": []})
        self.assertEqual(counted([self.A, self.B, self.C, {**self.V, "parents": ["t_a"]}], self.RUNS, *both), {"u1": ["t_b"]})

    def test_round_charge_evidence_a_round_recorded_without_its_build_binds_by_time_only_a_check_off_the_board(self):
        unnamed = {**row("", verify_code_task_id="t_v"), "ts": "1970-01-01T00:01:50Z"}  # while `t_a` was the newest
        self.assertEqual(counted([self.A, self.B], self.RUNS, unnamed), {"u1": ["t_b"]})
        self.assertEqual(counted([self.A, self.B], {}, unnamed), {"u1": None})
        self.assertEqual(counted([self.A, self.B, {**self.V, "created_at": 190}], self.RUNS, unnamed), {"u1": []})
        self.assertEqual(counted([self.A, self.B], self.RUNS, {**unnamed, "ts": "never"}), {"u1": None})

    def test_round_charge_evidence_an_unattributable_rejection_is_unknown_never_free(self):
        w1, w2 = fl.card("t_w1", "build", 10, unit="u2"), fl.card("t_w2", "build", 50, unit="u2")
        loose = fl.card("t_v", "code", 20, unit=None)
        self.assertEqual(counted([self.A, w1, loose, self.B, w2], self.RUNS), {"u1": None, "u2": None})
        self.assertEqual(counted([self.A, w1, loose, self.B, w2], {"t_v": [run("pass")]}), {"u1": [], "u2": []})
        self.assertEqual(counted([self.A, {**loose, "created_at": 105}, w1, self.B, w2], self.RUNS),
                         {"u1": ["t_b"], "u2": []})  # only u1 had a Build yet
        self.assertEqual(counted([{**loose, "created_at": 90}, self.A, w1, self.B, w2], self.RUNS), {"u1": [], "u2": []})
        lost = {"decision": "mechanical_verify", "card_id": "", "ts": "1970-01-01T00:02:00Z", "evidence": {}}
        self.assertEqual(counted([self.A, w1, self.B, w2], {}, lost), {"u1": None, "u2": None})
        self.assertEqual(counted([self.A, self.B, w1, w2], {}, {**lost, "ts": "1970-01-01T00:01:45Z"}),
                         {"u1": None, "u2": []})

    def test_round_charge_evidence_another_workstreams_rows_never_charge_whatever_is_read_together(self):
        other = {**fl.card("t_x", "build", 60), "workstream": "ws-other"}
        fail = {"decision": "mechanical_verify", "card_id": "t_a", "evidence": {"status": "fail", "unit": "u1"}}
        for found in (fail, row("t_a", verify_code_task_id="t_v")):
            foreign = {**found, "workstream": "ws-other"}
            for cards, key in (([self.A, self.B], "u1"), ([self.A, self.B, other], (WS, "u1"))):
                with self.subTest(decision=found["decision"], cards=len(cards)):
                    self.assertEqual(counted(cards, self.RUNS, foreign)[key], [])
                    self.assertEqual(counted(cards, self.RUNS, found)[key], ["t_b"])
        named = row("t_x", verify_code_task_id="t_v")  # its own Build, but this Workstream's check: a lost record
        self.assertEqual(counted([self.A, self.V, self.B, other], self.RUNS, {**named, "workstream": "ws-other"}),
                         {(WS, "u1"): ["t_b"], ("ws-other", "u1"): None})

    def test_round_charge_evidence_a_row_cannot_make_another_card_a_check(self):
        advisory = fl.card("t_v", "specialist", 20, header=SPECIALIST.format(role="advisory"))
        required = fl.card("t_v", "specialist", 20, header=SPECIALIST.format(role="required"))
        define = {**self.V, "skills": '["factonio:define"]', "title": "[define] t_v"}
        legacy = {**self.V, "skills": "[]", "title": "check"}
        cancelled = {**self.V, "status": "cancelled"}
        link = row("t_a", verify_code_task_id="t_v")
        reject = {"t_v": [result()]}
        for name, check, alone, linked in (("Code Check", self.V, ["t_b"], ["t_b"]), ("Define", define, [], []),
                                           ("advisory", advisory, [], []), ("legacy", legacy, [], ["t_b"])):
            with self.subTest(name):
                self.assertEqual((counted([self.A, check, self.B], reject), counted([self.A, check, self.B], reject, link)),
                                 ({"u1": alone}, {"u1": linked}))
        self.assertEqual(counted([self.A, cancelled, self.B], {}, link), {"u1": []})  # never ran: nothing was lost
        entry = {"id": "sec", "card_id": "t_v", "role": "required"}
        for check, change, charged in ((required, {}, ["t_b"]), (required, {"id": "perf"}, None), (advisory, {}, None),
                                       (required, {"role": "advisory"}, None), (advisory, {"role": "advisory"}, []),
                                       (legacy, {}, ["t_b"]), (legacy, {"id": "perf"}, None), (legacy, {"role": "advisory"}, [])):
            with self.subTest(check["title"], change=change):
                self.assertEqual(counted([self.A, check, self.B], reject, row("t_a", specialists={"reviewers": [
                    {**entry, **change}]})), {"u1": charged})

    def test_round_charge_evidence_a_specialist_result_for_another_head_is_unproven(self):
        pin, stamp = "1" * 40, SPECIALIST.format(role="required")
        pinned = fl.card("t_v", "specialist", 20, header=f"{stamp}- Expected HEAD SHA: `{pin}`\n")
        local = fl.card("t_v", "specialist", 20, header=f"{stamp}- Local branch target: `b` (base=`main`, head=`{pin}`)\n")
        rostered = row("t_a", head_sha=pin, specialists={"reviewers": [{"id": "sec", "card_id": "t_v", "role": "required"}]})
        unpinned = fl.card("t_v", "specialist", 20, header=stamp)
        for name, check, rows in (("header", pinned, ()), ("local target", local, ()), ("roster", unpinned, (rostered,))):
            for verdict, head, charged in (("reject", pin.upper(), ["t_b"]), ("pass", pin, []), ("reject", "2" * 40, None),
                                           ("pass", "2" * 40, None), ("reject", None, None)):
                with self.subTest(name, verdict=verdict, head=head):
                    runs = {"t_v": [result(verdict, head_sha=head)]}
                    self.assertEqual(counted([self.A, check, self.B], runs, *rows), {"u1": charged})
        for found, charged in ((run(), None), ({"outcome": "changes_requested", "metadata": None}, None),
                               ({"outcome": "crashed", "metadata": None}, [])):  # no result of its reviewer
            self.assertEqual(counted([self.A, unpinned, self.B], {"t_v": [found]}), {"u1": charged})

    def test_round_charge_evidence_a_projected_verdict_or_an_archived_record_that_is_unreadable_is_unknown(self):
        for verdict, charged in ((None, None), ("pass", []), ("inconclusive", []), (" Reject ", ["t_b"]), (["reject"], None),
                                 ("rejct", None), ("", None)):
            with self.subTest(verdict=verdict):
                self.assertEqual(counted([self.A, {**self.V, "verdict": verdict}, self.B], {}), {"u1": charged})
        archived = {**self.V, "status": "archived"}
        for times, charged in (({}, None), ({"started_at": 121, "completed_at": None}, None),
                               ({"started_at": None, "completed_at": 125}, None), ({"started_at": None, "completed_at": None}, [])):
            with self.subTest(times=times):
                self.assertEqual(counted([self.A, {**archived, **times}, self.B], {}), {"u1": charged})

    def test_round_charge_evidence_visits_grow_near_linearly_with_the_history(self):
        from factonio.verification import rounds

        visits = []
        for n in (20, 40, 80):
            cards = [fl.card(f"t_{i}_{kind}", kind, 2 * i + j) for i in range(n) for j, kind in enumerate(("build", "code"))]
            with mock.patch.object(rounds, "card_age_key", wraps=rounds.card_age_key) as key:
                charged = counted(cards, {t["id"]: [REJECT] for t in cards if t["id"].endswith("code")})
            self.assertEqual(charged, {"u1": [f"t_{i}_build" for i in range(1, n)]})
            visits.append(key.call_count)
        self.assertLess(visits[2], 2.6 * visits[1])
        self.assertLess(visits[1], 2.6 * visits[0])


@contextlib.contextmanager
def denied_reads(table: str, times: int, *, column: Optional[str] = None) -> Iterator[list[int]]:
    """SQLite refuses the first ``times`` reads of ``table`` (of its ``column``)."""
    connect, denied = sqlite3.connect, []

    def authorize(action: int, name: Optional[str], field: Optional[str], *_: Any) -> int:
        if action == sqlite3.SQLITE_READ and name == table and column in (None, field) and len(denied) < times:
            denied.append(1)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def opened(*args: Any, **kw: Any) -> sqlite3.Connection:
        conn = connect(*args, **kw)
        conn.set_authorizer(authorize)
        return conn

    with mock.patch.object(sqlite3, "connect", opened):
        yield denied


class TestStoreFaults(unittest.TestCase):
    """What the stores cannot say is unknown to admission and to the statistics, never a free Retry."""

    CARDS = (card("t_a", "build", 0), card("t_b", "build", 40), card("t_w", "code", 60))
    RUNS = {"t_a": [run()], "t_b": [run()], "t_v": [REJECT], "t_w": [REJECT]}

    def test_round_charge_allowance_a_failed_parent_read_refuses_and_reports_no_count(self):
        tools, late = _tools(), {**card("t_v", "code", 50), "parents": ("t_a",)}
        with stored([*self.CARDS[:2], late], self.RUNS, limit=1):
            before = set(_bodies())
            with denied_reads("task_links", 1) as denied:
                out = _spawn(tools)
            self.assertEqual((out["ok"], len(denied)), (False, 1), out)
            self.assertNotIn("exhausted", out["error"])
            self.assertEqual(set(_bodies()), before)
            with denied_reads("task_links", 10 ** 6):
                out = kpi._compute_kanban_metrics(_board(), range_key="7d", workstream=None, assignee="factonio", now=None)
            self.assertEqual((out["rework"]["total_retries"], out["rework"]["units_with_retries"]), (None, None))
            self.assertEqual((out["totals"]["cards"], out["verification"]["code"]["reject"]), (3, 1))  # what was read stays
            self.assertIn("exhausted", _spawn(tools)["error"])  # healthy: the late check spent the only Retry

    def test_round_charge_allowance_an_unreadable_round_membership_refuses(self):
        tools, reviewer = _tools(), {"id": "sec", "card_id": "t_gone", "role": "required"}
        roster = [{"specialists": {"reviewers": [{**reviewer, **change}]}} for change in (
            {}, {"role": ["required"]}, {"role": None}, {"role": "req"}, {"card_id": ["t_gone"]}, {"id": 7})]
        for evidence in ({"verify_code_task_id": "t_gone"}, {"verify_code_task_id": ["t_gone"]},
                         {"verify_diff_task_id": 42, "verify_code_task_id": None}, {"verify_behavior_task_id": " "},
                         {"panel_lanes": [{"verify_code_task_id": 42}]}, {"specialists": {"reviewers": None}}, *roster):
            with self.subTest(evidence=evidence), stored(list(self.CARDS), self.RUNS, limit=1):
                spawned("t_a", **evidence)
                assert_spawn_refused(self, tools, "evidence")
        for evidence in ({"specialists": {"reviewers": [{**reviewer, "role": "advisory"}]}}, {"verify_behavior_task_id": None},
                         {"specialists": {"reviewers": [{**reviewer, "card_id": None}]}}):
            with self.subTest(evidence=evidence), stored(list(self.CARDS), self.RUNS, limit=1):
                spawned("t_a", **evidence)
                self.assertIs(_spawn(tools)["ok"], True)

    def test_round_charge_allowance_a_never_run_cancelled_build_is_not_the_free_baseline(self):
        did = "d_" + "a" * 12
        stamp = ra.retry_decision_stamp_line(did) + "\n"
        a, v = fl.card("t_a", "build", 0), fl.card("t_v", "code", 20)
        x = fl.card("t_x", "build", 30, header=stamp, status="cancelled")
        b, w, c = fl.card("t_b", "build", 40, header=stamp), fl.card("t_w", "code", 50), fl.card("t_c", "build", 60, header=stamp)
        for cards, allowed in (([a, v, b], True), ([a, v, x, b], True), ([a, v, b, w, c], False), ([a, v, x, b, w, c], False)):
            with self.subTest([t["id"] for t in cards]):
                entry = panel.summarize_unit_retries(cards, {"t_v": [REJECT], "t_w": [REJECT]}, verify_rows={WS: []})["by_unit"]["u1"]
                out = ra.retry_allowance(unit_builds(cards, "u1"), 1, {"id": did, "choice": "different_approach"}, True, entry=entry)
                self.assertEqual((out["allowed"], out["limit"]), (allowed, not allowed), out)

    def test_round_charge_readers_metrics_read_one_board_revision(self):
        cards = [card("t_a", "build", 0), card("t_v", "code", 20), card("t_b", "build", 40)]
        with stored(cards, {"t_a": [run()], "t_v": [run("pass")], "t_b": [run()]}), \
                contextlib.closing(sqlite3.connect(_board())) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            read = kpi.metric_runs

            def raced(conn: sqlite3.Connection, ids: list[Any]) -> Any:
                found = read(conn, ids)
                with writer:
                    writer.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_v'", (REJECT["metadata"],))
                return found

            def shown() -> tuple[int, int, int]:
                out = kpi._compute_kanban_metrics(_board(), range_key="7d", workstream=None, assignee="factonio", now=None)
                code = out["verification"]["code"]
                return code["pass"], code["reject"], out["rework"]["total_retries"]

            with mock.patch.object(kpi, "metric_runs", raced):
                self.assertEqual(shown(), (1, 0, 0))  # wholly before the commit
            self.assertEqual(shown(), (0, 1, 1))


class TestOneSnapshot(unittest.TestCase):
    """One response, one revision per store: a commit during a read is wholly in it or wholly absent."""

    CARDS = (card("t_a", "build", 0), card("t_b", "build", 40))
    RUNS = {"t_a": [run()], "t_b": [run()]}

    def _fail_first_build(self) -> None:
        trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id="t_a",
                           evidence={"status": "fail", "unit": "u1"}, result="fail")

    def _assert_one_revision(self, module: Any, reader: str, show: Any, commit: Any, before: Any, after: Any) -> None:
        """``commit`` lands right before ``module.reader`` reads."""
        read, pending = getattr(module, reader), [commit]

        def raced(*args: Any, **kw: Any) -> Any:
            if pending:
                pending.pop()()
            return read(*args, **kw)

        self.assertEqual(show(), before)
        with mock.patch.object(module, reader, raced):
            self.assertIn(show(), (before, after))
        self.assertEqual(show(), after)

    def test_round_charge_readers_kpis_never_mix_two_trail_revisions(self):
        def show() -> tuple[int, int]:
            out = metrics.compute_metrics(_board(), range_key="7d")
            return out["trail"]["decision_count"], out["rework"]["total_retries"]

        with stored(list(self.CARDS), self.RUNS):
            self._assert_one_revision(kpi, "_trail_metrics", show, self._fail_first_build, (1, 0), (2, 1))

    def test_round_charge_readers_cards_never_mix_two_trail_revisions(self):
        from factonio.metrics import cards

        def show() -> tuple[int, int]:
            data = metrics.thread_cards(_board(), workstream=WS)["workstreams"][WS]
            return len(data["governing_trail"]), data["units"]["u1"]["retries"]

        with stored([*self.CARDS, card("t_v", "code", 60)], {**self.RUNS, "t_v": [REJECT]}):
            self._assert_one_revision(cards, "workstream_closure_marks_from_trail", show,
                                      lambda: spawned("t_a", verify_code_task_id="t_v"), (0, 0), (1, 1))

    def test_round_charge_readers_insights_never_mix_two_trail_revisions(self):
        def show() -> tuple[Any, list[float]]:
            memo.clear()
            facts, repos, _ = insights.load_snapshot()
            return repos[WS], [f.value for f in facts if f.kind == "unit"]

        def commit() -> None:
            self._fail_first_build()
            trail.log_decision("start_workstream", workstream=WS, repo_slug="acme/other", phase="define", result="spawned")

        builds = [fl.card("t_a", "build", 0), fl.card("t_b", "build", 40)]  # no Change: the Trail alone says whose they are
        with stored(builds, self.RUNS):
            self._assert_one_revision(insights, "_read_trail", show, commit, (REPO, [1.0]), ("acme/other", [2.0]))

    def test_round_charge_readers_insights_report_a_failed_evidence_read_and_recover(self):
        from tests.test_v2_insights import _tile
        from tests.test_v2_workstreams import API, _client

        with stored(list(self.CARDS), self.RUNS):
            self._fail_first_build()
            _, client = _client()

            def show() -> tuple[int, Any]:
                got = client.get(API + "/v2/insights", params={"range": "7d"})
                return got.status_code, _tile(got.json(), "avg_retries")["value"] if got.status_code == 200 else None

            memo.clear()
            with denied_reads("decisions", 1, column="evidence_json") as denied:
                self.assertEqual((show(), len(denied)), ((503, None), 1))
            self.assertEqual(show(), (200, 1.0))  # no memo clearing and no write in between


class TestRecordedEvidence(unittest.TestCase):
    """One validator: what a record cannot say readably, or says twice in conflict, is unknown."""

    A, B = card("t_a", "build", 0), card("t_b", "build", 40)
    W = card("t_w", "code", 60)
    RUNS = {"t_a": [run()], "t_b": [run()], "t_w": [REJECT]}

    def _next_build(self, tools: Any) -> tuple[Any, Any]:
        """``(retries used, what the refusal awaits)`` of the next Build at a limit of 1; an allowed one: ``ok``."""
        used = readers()["cards"]
        before = set(_bodies())
        out = _spawn(tools)
        if out["ok"]:
            return used, "ok"
        if out["retry_limit"]["awaiting"] == "evidence":
            self.assertEqual(set(_bodies()), before)
        return used, out["retry_limit"]["awaiting"]

    def test_round_charge_evidence_a_recorded_panel_rejection_charges_once_whatever_the_board_says_now(self):
        tools = _tools()
        lanes = [card(f"t_l{i}", "code", 20 + i, header=f"- Verification panel: `vp_1` (rigor=`high`, vendor=`{v}`)\n")
                 for i, v in enumerate("xy")]
        for board in ("pass", "reject"):
            for verdict, consensus, want in (("pass", "pass", 0), ("reject", "reject", 1), ("pass", "reject", 1)):
                if (board, consensus) == ("reject", "pass"):
                    continue
                runs = {**self.RUNS, "t_l0": [run(board)], "t_l1": [run("pass")]}
                with self.subTest(board=board, consensus=consensus, lane=verdict), \
                        stored([self.A, *lanes, self.B, self.W], runs, limit=1):
                    trail.log_decision("verify_panel_consensus", workstream=WS, repo_slug=REPO, phase="verify", result=consensus,
                                       evidence={"panel_id": "vp_1", "lanes": [{"task_id": "t_l0", "verdict": verdict},
                                                                              {"task_id": "t_l1", "verdict": "pass"}]})
                    self.assertEqual(readers(), dict.fromkeys(readers(), want))
                    self.assertEqual(self._next_build(tools), (want, "assessment" if want else "ok"))

    def test_round_charge_evidence_a_record_that_is_no_object_is_unknown(self):
        tools = _tools()
        for text, want in (("[]", None), ("null", None), ('"x"', None), ("7", None), ("{}", None), ('{"verify', None),
                           ('{"unit": "u1"}', 0)):
            for decision in ("spawn_verify", "mechanical_verify", "verify_panel_consensus"):
                if want == 0 and decision != "spawn_verify":
                    continue
                with self.subTest(text, decision=decision), stored([self.A, self.B, self.W], self.RUNS, limit=1):
                    lose_receipt_body("t_a", text, decision)
                    self.assertEqual(self._next_build(tools), (want, "ok" if want == 0 else "evidence"))

    def test_round_charge_evidence_contradictory_membership_is_unknown_in_either_order(self):
        tools = _tools()
        required, advisory = ({"id": i, "card_id": "t_gone", "role": r} for i, r in (("sec", "required"), ("perf", "advisory")))
        for reviewers, want in (([advisory, required], "evidence"), ([required, advisory], "evidence"),
                                ([required], "evidence"), ([advisory], "ok")):
            with self.subTest(reviewers=reviewers), stored([self.A, self.B, self.W], self.RUNS, limit=1):
                spawned("t_a", specialists={"reviewers": reviewers})
                self.assertEqual(self._next_build(tools), (0 if want == "ok" else None, want))

    def test_round_charge_evidence_a_unit_is_read_by_the_slug_rule_of_a_card(self):
        tools = _tools()
        for unit, want in (("u1", (1, "assessment")), ("U1", (1, "assessment")), ("u2", (0, "ok")), (None, (1, "assessment")),
                           ("", (None, "evidence")), ("bad unit", (None, "evidence")), (["u1"], (None, "evidence")),
                           (7, (None, "evidence"))):
            for decision in ("mechanical_verify", "spawn_verify"):
                with self.subTest(unit=unit, decision=decision), \
                        stored([self.A, self.B, card("t_v", "code", 50), self.W], {**self.RUNS, "t_v": [REJECT]}, limit=1):
                    trail.log_decision(decision, workstream=WS, repo_slug=REPO, phase="verify", card_id="t_a", evidence={
                        "unit": unit, **({"status": "fail"} if decision == "mechanical_verify" else {"verify_code_task_id": "t_v"})})
                    self.assertEqual(self._next_build(tools), want)

    def test_round_charge_evidence_a_specialist_result_the_merge_gate_calls_malformed_is_unknown(self):
        cards = [self.A, specialist("t_s", 20), self.B]
        for verdict in ("reject", "pass"):
            for change in ({"reviewer_id": None}, {"reviewer_id": "perf"}, {"head_sha": "2" * 40}, {"reason": " "}, {}):
                with self.subTest(verdict=verdict, change=change):
                    rows = row("t_a", head_sha=fl.SHA1, specialists={"policy_revision": None, "reviewers": [
                        {"id": "sec", "card_id": "t_s", "role": "required", "brief_sha256": "a" * 64}]})
                    want = None if change else ["t_b"] if verdict == "reject" else []
                    self.assertEqual(counted(cards, {"t_s": [result(verdict, **change)]}, rows), {"u1": want})
        dropped = json.loads(result()["metadata"])
        del dropped["reviewer_id"]
        for found in (result("block"), {"outcome": "completed", "metadata": json.dumps(dropped)}):
            self.assertEqual(counted(cards, {"t_s": [found]}), {"u1": None})

    def test_round_charge_evidence_a_roster_that_contradicts_the_cards_stamp_is_unknown(self):
        cards, entry = [self.A, specialist("t_s", 20), self.B], {"id": "sec", "card_id": "t_s", "role": "required"}
        for policy, brief, want in ((None, "a" * 64, ["t_b"]), ("b" * 64, "a" * 64, None), (None, "b" * 64, None)):
            with self.subTest(policy=policy, brief=brief):
                rows = row("t_a", specialists={"policy_revision": policy, "reviewers": [{**entry, "brief_sha256": brief}]})
                self.assertEqual(counted(cards, {"t_s": [result()]}, rows), {"u1": want})


class TestServedCount(unittest.TestCase):
    """`/v2` serves the recorded count, whichever of the Unit's Cards are still on the board."""

    def test_round_charge_readers_v2_counts_all_recorded_evidence_of_either_unit_style(self):
        for unit in ("u1", None):
            a, b = card("t_a", "build", 0, unit=unit), card("t_b", "build", 40, unit=unit)
            check = card("t_v", "code", 20, unit=unit)
            histories: dict[str, tuple[dict[str, Any], dict[str, Any], Optional[int]]] = {
                "done": (check, REJECT, 1), "archived": ({**check, "status": "archived"}, REJECT, 1),
                "archived, unreadable": ({**check, "status": "archived"}, TRUNCATED, None), "pass": (check, run("pass"), 0),
                "required specialist": (specialist("t_v", 20, unit=unit), result(), 1),
                "advisory specialist": (specialist("t_v", 20, "advisory", unit=unit), result(), 0),
            }
            for name, (found, verdict, want) in histories.items():
                with self.subTest(name, unit=unit), stored([a, found, b], {"t_a": [run(), run()], "t_v": [verdict], "t_b": [run()]}):
                    self.assertEqual(served(), [want])
                    rework = metrics.compute_metrics(_board(), range_key="7d")["rework"]
                    self.assertEqual(rework["total_retries"], want)  # the statistics charge an unstamped Build too

    def test_round_charge_readers_v2_counts_archived_builds_from_their_visible_checks(self):
        for kind, stamped, linked, n in (("code", True, True, 4), ("behavior", True, True, 4), ("code", False, True, 4),
                                         ("code", True, True, 2), ("code", True, False, 4)):
            for status in ("archived", "done"):
                cards = [c for i in range(n) for c in (
                    card(f"t_b{i}", "build", 40 * i, status=status),
                    {**card(f"t_v{i}", kind, 40 * i + 20, unit="u1" if stamped else None),
                     "parents": (f"t_b{i}",) if linked else ()})]
                runs = {c["id"]: [REJECT if "v" in c["id"] else run()] for c in cards}
                with self.subTest(kind, stamped=stamped, linked=linked, n=n, status=status), stored(cards, runs, limit=3):
                    self.assertEqual(set(served()), {n - 1})
                    self.assertEqual(readers()["cards"], n - 1)

    def test_round_charge_readers_v2_never_serves_an_unknown_count_as_zero(self):
        roleless = {**card("t_s", "specialist", 65), "parents": ("t_b",)}
        for status, linked in (("archived", True), ("done", True), ("done", False)):
            cards = [card("t_a", "build", 0, status=status), {**card("t_v", "code", 20), "parents": ("t_a",) if linked else ()},
                     card("t_b", "build", 40, status=status), {**card("t_w", "code", 60), "parents": ("t_b",) if linked else ()},
                     roleless]
            runs = {"t_a": [run()], "t_b": [run()], "t_v": [REJECT], "t_w": [run("pass")], "t_s": [result()]}
            with self.subTest(status=status, linked=linked), stored(cards, runs, limit=3):
                self.assertEqual((set(served()), readers()["cards"]), ({None}, None))

    def test_round_charge_readers_v2_step_reads_linked_checks_without_a_stamp(self):
        for unit in ("u1", None):
            for peer, state in (("done", "not_started"), ("running", "verify")):
                cards = [card("t_a", "build", 0), card("t_v", "code", 20), card("t_b", "build", 40),
                         {**card("t_w", "code", 60, unit=unit), "parents": ("t_b",)},
                         {**card("t_x", "behavior", 61, unit=unit, status=peer), "parents": ("t_b",)}]
                runs = {"t_a": [run()], "t_b": [run()], "t_v": [REJECT], "t_w": [REJECT],
                        "t_x": [run("pass")] if peer == "done" else []}
                with self.subTest(unit=unit, peer=peer), stored(cards, runs, limit=1):
                    [(detail, _)] = workstreams.load_views(only=WS)
                    self.assertEqual([u["retry_limit"]["state"] for u in detail["units"]], [state])
                    self.assertEqual(_spawn(_tools())["retry_limit"]["awaiting"], "assessment" if peer == "done" else "verify")


if __name__ == "__main__":
    unittest.main()
