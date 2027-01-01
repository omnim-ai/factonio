"""Atomic, fail-closed `close_pr` / `archive_workstream` (`repos/close_archive.py`), their CLI commands,
the archived-card read projection and the `trail --audit` resolving results."""

from __future__ import annotations

import argparse
import bisect
import contextlib
import hashlib
import io
import json
import os
import random
import sqlite3
import subprocess
import sys
import unittest
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

REPO = "acme/sample"
WS = "acme-sample-ws"
OTHER_WS = "acme-sample-other"
SHA = "c" * 40


@contextlib.contextmanager
def _no_worker_env() -> Iterator[None]:
    saved = {k: os.environ.pop(k, None) for k in ("HERMES_TENANT", "HERMES_KANBAN_TASK")}
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def _board() -> Path:
    return Path(os.environ["HERMES_KANBAN_DB"])


def _seed(cards: list[tuple[str, str, str, str, Optional[dict[str, Any]]]], *, assignee: str = "factonio") -> None:
    """Seed Hermes's real schema with ``(id, title, workstream, status, run_metadata)`` cards."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=_board()) as conn:
        for i, (card_id, title, workstream, status, meta) in enumerate(cards):
            skill = "factonio:implement" if title.startswith("[implement]") else "factonio:verify-diff"
            claim = ("lock-1", 9_999_999_999, 4242) if status == "running" else (None, None, None)
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at, claim_lock, claim_expires, "
                "worker_pid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (card_id, title, assignee, status, workstream, json.dumps([skill]), 100 + i, *claim),
            )
            if meta is not None:
                conn.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                    "VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (card_id, 100 + i, 101 + i, json.dumps(meta)),
                )


def _statuses() -> dict[str, str]:
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT id, status FROM tasks")}


def _owners() -> dict[str, Optional[str]]:
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT id, assignee FROM tasks")}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows(decision: str) -> list[dict[str, Any]]:
    from factonio import trail

    return list(reversed([r for r in trail.query_decisions(limit=500) if r["decision"] == decision]))


def _pr(number: int) -> dict[str, Any]:
    return {"repo": REPO, "pr_number": number}


class FakeGh:
    """`factonio.repos._run_gh` stand-in with a tiny live PR state machine."""

    def __init__(self, states: Optional[dict[int, str]] = None, *, close_rc: int = 0, stuck_open: bool = False,
                 ref_err: str = "", live: Optional[dict[str, Any]] = None,
                 listed: Optional[list[dict[str, Any]]] = None) -> None:
        self.states = dict(states or {21: "OPEN"})
        self.listed = listed or []  # `gh pr list --state all` rows (the archive sweep's finished-Change lookup)
        self.close_rc = close_rc
        self.stuck_open = stuck_open
        self.ref_err = ref_err  # the head ref probe's stderr; "" means the ref still exists
        self.live = {"headRefName": "feat/a", "baseRefName": "main", "isCrossRepository": False, **(live or {})}
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        if args[:3] == ["api", "--method", "GET"]:
            return subprocess.CompletedProcess(["gh", *args], int(bool(self.ref_err)), "{}", self.ref_err)
        if args[:3] == ["api", "--method", "DELETE"]:
            return subprocess.CompletedProcess(["gh", *args], 0, "", "")
        if args[:2] == ["pr", "list"]:
            heads = [a[len("--head="):] for a in args if a.startswith("--head=")]
            rows = [r for r in self.listed if not heads or r["headRefName"] == heads[0]]
            return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(rows), "")
        number = int(args[2])
        if args[:2] == ["pr", "view"]:
            out = {"state": self.states[number], "url": f"https://github.com/{REPO}/pull/{number}",
                   "headRefOid": SHA, **self.live}
            return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(out), "")
        if args[:2] == ["pr", "close"]:
            if self.close_rc == 0 and not self.stuck_open:
                self.states[number] = "CLOSED"
            return subprocess.CompletedProcess(["gh", *args], self.close_rc, "", "boom" if self.close_rc else "")
        raise AssertionError(f"unexpected gh call {args}")

    def mutations(self) -> list[list[str]]:
        return [c for c in self.calls if c[:2] == ["pr", "close"]]

    def deletes(self) -> list[list[str]]:
        return [c for c in self.calls if c[:3] == ["api", "--method", "DELETE"]]

    def probes(self) -> list[list[str]]:
        return [c for c in self.calls if c[:3] == ["api", "--method", "GET"]]


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(_no_worker_env())

    def _close(self, gh: Optional[FakeGh] = None, **kw: Any) -> tuple[dict[str, Any], FakeGh]:
        from factonio.repos import close_pr

        gh = gh or FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            res = close_pr(kw.pop("repo", REPO), kw.pop("pr_number", 21), **kw)
        return res, gh


# --- pure core ---------------------------------------------------------------------------------------------


def _task(card_id: str, status: str, workstream: str = WS, assignee: str = "factonio") -> dict[str, Any]:
    return {"id": card_id, "status": status, "workstream": workstream, "assignee": assignee}


class TestPlanWorkstreamArchive(unittest.TestCase):
    def test_partitions_running_archivable_and_ignores_foreign_rows(self):
        from factonio.repos.close_archive import plan_workstream_archive as plan

        tasks = [_task("t_a", "done"), _task("t_b", "blocked"), _task("t_c", "archived"),
                 _task("t_x", "running", workstream=OTHER_WS), _task("t_y", "running", assignee="other")]
        got = plan(WS, tasks)
        self.assertEqual(got["archivable_card_ids"], ["t_a", "t_b"])
        self.assertEqual((got["running_card_ids"], got["refused"], got["not_found"], got["already_archived"]),
                         ([], False, False, False))
        self.assertEqual(got["total_cards"], 3)

    def test_running_refuses_archived_is_idempotent_and_empty_is_not_found(self):
        from factonio.repos.close_archive import plan_workstream_archive as plan

        running = plan(WS, [_task("t_a", "done"), _task("t_r", "running")])
        self.assertEqual((running["refused"], running["running_card_ids"]), (True, ["t_r"]))
        self.assertFalse(running["already_archived"])
        done = plan(WS, [_task("t_a", "archived"), _task("t_b", "archived")])
        self.assertEqual((done["already_archived"], done["refused"], done["not_found"]), (True, False, False))
        empty = plan(WS, [_task("t_a", "done", workstream=OTHER_WS)])
        self.assertEqual((empty["not_found"], empty["already_archived"], empty["total_cards"]), (True, False, 0))


def _card(card_id: str, status: str, *, number: Optional[int] = 21, workstream: Any = WS, repo: str = REPO,
          title: str = "[implement] x", assignee: str = "factonio") -> tuple[dict[str, Any], list[dict[str, Any]]]:
    task = {"id": card_id, "title": title, "status": status, "workstream": workstream, "assignee": assignee,
            "skills": json.dumps(["factonio:implement"]), "body": "", "result": "", "created_at": 1}
    runs = [{"metadata": json.dumps({"repo": repo, "pr_number": number})}] if number else []
    return task, runs


class TestPlanPrCloseScope(unittest.TestCase):
    def test_scopes_to_the_pr_and_leaves_sibling_prs_alone(self):
        from factonio.repos.close_archive import plan_pr_close_scope as plan

        cards = [_card("t_a", "done"), _card("t_v", "blocked"), _card("t_s", "done", number=22),
                 _card("t_old", "archived"), _card("t_o", "done", assignee="someone")]
        got = plan("ACME/Sample", 21, cards, workstream=None, archive_workstream=False)
        self.assertEqual(got["archivable_card_ids"], ["t_a", "t_v"])
        self.assertEqual((got["workstream"], got["refused"], got["error"]), (WS, False, ""))
        self.assertIn(got["card_id"], ("t_a", "t_v"))
        wide = plan(REPO, 21, cards, workstream=None, archive_workstream=True)
        self.assertEqual(wide["archivable_card_ids"], ["t_a", "t_s", "t_v"])

    def test_running_in_scope_refuses_but_sibling_running_does_not(self):
        from factonio.repos.close_archive import plan_pr_close_scope as plan

        cards = [_card("t_a", "done"), _card("t_r", "running", number=22)]
        self.assertFalse(plan(REPO, 21, cards, workstream=None, archive_workstream=False)["refused"])
        wide = plan(REPO, 21, cards, workstream=None, archive_workstream=True)
        self.assertEqual((wide["refused"], wide["running_card_ids"]), (True, ["t_r"]))
        self.assertIn("t_r", wide["error"])

    def test_workstream_resolution_fails_closed(self):
        from factonio.repos.close_archive import plan_pr_close_scope as plan

        ambiguous = [_card("t_a", "done"), _card("t_b", "done", workstream=OTHER_WS)]
        got = plan(REPO, 21, ambiguous, workstream=None, archive_workstream=False)
        self.assertTrue(got["refused"])
        self.assertIn("pass workstream explicitly", got["error"])
        self.assertEqual(plan(REPO, 21, ambiguous, workstream=OTHER_WS, archive_workstream=False)["archivable_card_ids"],
                         ["t_b"])
        none = plan(REPO, 21, [_card("t_z", "done", number=99)], workstream=None, archive_workstream=True)
        self.assertTrue(none["refused"])
        self.assertIn("archive_workstream needs a workstream", none["error"])
        untracked = plan(REPO, 21, [], workstream=None, archive_workstream=False)
        self.assertEqual((untracked["refused"], untracked["archivable_card_ids"], untracked["workstream"]), (False, [], None))
        explicit = plan(REPO, 21, [_card("t_q", "done", number=7)], workstream=WS, archive_workstream=True, card_id="t_me")
        self.assertEqual((explicit["archivable_card_ids"], explicit["card_id"]), (["t_q"], "t_me"))

    def test_archived_pr_cards_keep_workstream_identity_but_are_never_mutated(self):
        from factonio.repos.close_archive import plan_pr_close_scope as plan

        cards = [_card("t_a", "archived"), _card("t_def", "done", number=None), _card("t_x", "running", number=30, workstream=OTHER_WS)]
        narrow = plan(REPO, 21, cards, workstream=None, archive_workstream=False)
        self.assertEqual((narrow["workstream"], narrow["refused"], narrow["archivable_card_ids"]), (WS, False, []))
        self.assertEqual((narrow["matched_card_ids"], narrow["card_id"]), (["t_a"], "t_a"))
        wide = plan(REPO, 21, cards, workstream=None, archive_workstream=True)
        self.assertEqual((wide["workstream"], wide["refused"], wide["error"]), (WS, False, ""))
        self.assertEqual((wide["archivable_card_ids"], wide["running_card_ids"]), (["t_def"], []))

    def test_archived_and_live_cards_in_two_workstreams_stay_ambiguous(self):
        from factonio.repos.close_archive import plan_pr_close_scope as plan

        cards = [_card("t_a", "archived"), _card("t_b", "done", workstream=OTHER_WS)]
        for wide in (False, True):
            got = plan(REPO, 21, cards, workstream=None, archive_workstream=wide)
            self.assertEqual((got["refused"], got["workstream"], got["archivable_card_ids"]), (True, None, []))
            self.assertIn("pass workstream explicitly", got["error"])
        both_archived = [_card("t_a", "archived"), _card("t_b", "archived", workstream=OTHER_WS)]
        self.assertTrue(plan(REPO, 21, both_archived, workstream=None, archive_workstream=True)["refused"])
        explicit = plan(REPO, 21, cards, workstream=WS, archive_workstream=True)
        self.assertEqual((explicit["refused"], explicit["workstream"], explicit["archivable_card_ids"]), (False, WS, []))


class TestValidateCloseInputs(unittest.TestCase):
    def _ok(self, **over: Any) -> dict[str, Any]:
        from factonio.repos.close_archive import _validate_close_pr_inputs

        kw: dict[str, Any] = dict(reason="abandoned", superseded_by_pr=None, delete_branch=False,
                                  archive_workstream=False, workstream=None, card_id=None, why=None, actor="cli")
        kw.update(over)
        return _validate_close_pr_inputs(REPO, 21, **kw)

    def test_accepts_clean_inputs(self):
        got = self._ok(reason="superseded", superseded_by_pr=22, workstream=WS, why=" moved ")
        self.assertEqual((got["pr_number"], got["superseded_by_pr"], got["workstream"], got["why"]), (21, 22, WS, "moved"))

    def test_rejects_every_bad_boundary_value(self):
        from factonio.repos.close_archive import _validate_close_pr_inputs

        base: dict[str, Any] = dict(reason="abandoned", superseded_by_pr=None, delete_branch=False,
                                    archive_workstream=False, workstream=None, card_id=None, why=None, actor="cli")
        bad_numbers = (0, -1, True, 21.0, float("nan"), float("inf"), "21", None)
        for number in bad_numbers:
            with self.subTest(pr=number), self.assertRaises(ValueError):
                _validate_close_pr_inputs(REPO, number, **base)
        cases = [
            {"reason": "merged"}, {"reason": None}, {"reason": "Abandoned"},
            {"superseded_by_pr": 22},  # abandoned forbids superseded_by_pr
            {"reason": "superseded", "superseded_by_pr": 21}, {"reason": "superseded", "superseded_by_pr": 0},
            {"reason": "superseded", "superseded_by_pr": True}, {"reason": "superseded", "superseded_by_pr": 2.5},
            {"delete_branch": "yes"}, {"delete_branch": 1}, {"archive_workstream": None},
            {"workstream": ""}, {"workstream": "a/b"}, {"workstream": "../x"}, {"workstream": "ws holdout"},
            {"card_id": ""}, {"card_id": "  "}, {"card_id": "t\x00"}, {"why": "\x00"}, {"why": 7}, {"actor": ""},
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                _validate_close_pr_inputs(REPO, 21, **{**base, **case})
        for repo in ("", "   ", None, 7, "a\x00b"):
            with self.subTest(repo=repo), self.assertRaises(ValueError):
                _validate_close_pr_inputs(repo, 21, **base)


# --- archive_workstream -----------------------------------------------------------------------------------


class TestArchiveWorkstream(_Base):
    def _seed_ws(self) -> None:
        _seed([
            ("t_def", "[define] spec", WS, "done", None),
            ("t_imp", "[implement] a", WS, "blocked", _pr(21)),
            ("t_vd", "[verify:diff] acme/sample#21", WS, "done", {"verdict": "reject"}),
            ("t_rdy", "[implement] b", WS, "ready", _pr(22)),
            ("t_old", "[implement] c", WS, "archived", None),
            ("t_sib", "[implement] other", OTHER_WS, "running", _pr(30)),
        ])

    def test_archives_every_live_card_atomically_and_leaves_live_views(self):
        from factonio.metrics import thread_cards
        from factonio.repos import archive_workstream

        self._seed_ws()
        self.assertEqual(len(thread_cards(_board(), workstream=WS)["cards"]), 4)
        res = archive_workstream(WS, why="superseded by a new plan", actor="cli")
        self.assertTrue(res["ok"] and res["archived"])
        self.assertEqual(res["archived_card_ids"], ["t_def", "t_imp", "t_rdy", "t_vd"])
        self.assertEqual((res["archived_count"], res["already_archived"], res["pr_numbers"]), (4, False, [21, 22]))
        self.assertEqual(res["repo"], REPO)
        st = _statuses()
        self.assertTrue(all(st[c] == "archived" for c in ("t_def", "t_imp", "t_rdy", "t_vd", "t_old")))
        self.assertEqual(st["t_sib"], "running", "another workstream is untouched")
        self.assertEqual(thread_cards(_board(), workstream=WS)["cards"], [])
        self.assertEqual([c["id"] for c in thread_cards(_board())["cards"]], ["t_sib"])
        with contextlib.closing(sqlite3.connect(_board())) as conn:
            events = conn.execute("SELECT task_id, payload FROM task_events WHERE kind = 'archived' ORDER BY task_id").fetchall()
        self.assertEqual([e[0] for e in events], ["t_def", "t_imp", "t_rdy", "t_vd"])
        self.assertEqual({e[1] for e in events}, {None}, "Hermes archive_task: reason/actor live in trail.db")
        rows = _rows("archive_workstream")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["phase"], row["result"], row["workstream"], row["actor"]), ("gate", "archived", WS, "cli"))
        self.assertEqual(row["evidence"]["gate"], {"check": "no_running_cards", "archived_count": 4, "running_count": 0})
        self.assertEqual(row["evidence"]["archived_card_ids"], res["archived_card_ids"])
        self.assertIn("superseded by a new plan", row["why"])

        again = archive_workstream(WS)
        self.assertEqual((again["ok"], again["archived"], again["already_archived"], again["archived_count"]),
                         (True, True, True, 0))
        self.assertEqual(len(_rows("archive_workstream")), 1, "idempotent: no duplicate trail row")

    def test_historical_metrics_keep_counting_archived_cards(self):
        from factonio.metrics import compute_metrics
        from factonio.repos import archive_workstream

        self._seed_ws()
        before = compute_metrics(_board(), range_key="all", workstream=WS)
        self.assertTrue(archive_workstream(WS)["ok"])
        after = compute_metrics(_board(), range_key="all", workstream=WS)
        self.assertEqual(after["totals"]["cards"], before["totals"]["cards"])
        self.assertEqual({k: v["count"] for k, v in after["phases"].items()},
                         {k: v["count"] for k, v in before["phases"].items()})
        self.assertEqual(after["totals"]["workstreams"], before["totals"]["workstreams"])

    def test_running_card_refuses_with_zero_writes(self):
        from factonio.repos import archive_workstream

        _seed([("t_a", "[implement] a", WS, "done", _pr(21)), ("t_r", "[implement] r", WS, "running", _pr(22))])
        before = _digest(_board())
        res = archive_workstream(WS)
        self.assertEqual((res["ok"], res["archived"], res["refused"], res["running_card_ids"]), (False, False, True, ["t_r"]))
        self.assertEqual(_digest(_board()), before)
        row = _rows("archive_workstream")[-1]
        self.assertEqual((row["result"], row["evidence"]["running_card_ids"]), ("refused", ["t_r"]))

    def test_card_turning_running_after_preflight_refuses_before_any_archive(self):
        from factonio.repos import archive_workstream, close_archive

        _seed([("t_a", "[implement] a", WS, "ready", _pr(21)), ("t_b", "[implement] b", WS, "done", _pr(22))])
        stale = close_archive._read_worker_cards(_board(), workstream=WS)
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = 't_a'")
        with mock.patch.object(close_archive, "_read_worker_cards", return_value=stale):
            res = archive_workstream(WS)
        self.assertEqual((res["refused"], res["running_card_ids"], res["archived_count"]), (True, ["t_a"], 0))
        self.assertEqual(_statuses(), {"t_a": "running", "t_b": "done"})

    def test_absent_corrupt_unknown_and_invalid_fail_closed(self):
        from factonio.repos import archive_workstream

        board = _board()
        self.assertFalse(board.exists())
        res = archive_workstream(WS)
        self.assertEqual((res["ok"], res["not_found"], res["db_error"]), (False, True, False))
        self.assertFalse(board.exists(), "never creates kanban.db")
        _seed([("t_a", "[implement] a", OTHER_WS, "done", None)])
        self.assertTrue(archive_workstream(WS)["not_found"])
        _seed([("t_z", "[implement] z", WS, "done", None)], assignee="someone-else")
        self.assertTrue(archive_workstream(WS)["not_found"], "non-Factonio cards do not count")
        for bad in ("", "a/b", "..", "x" * 200, None, 7, "ws\x00"):
            got = archive_workstream(bad)
            self.assertFalse(got["ok"], repr(bad))
            self.assertTrue(got["error"])
        board.write_bytes(b"definitely not sqlite" * 64)
        before = _digest(board)
        bad = archive_workstream(WS)
        self.assertEqual((bad["ok"], bad["db_error"], bad["not_found"]), (False, True, False))
        self.assertEqual(_digest(board), before)
        self.assertEqual(_rows("archive_workstream"), [])

    def test_running_card_refusal_leaves_failure_counters_and_assignees_untouched(self):
        from factonio.repos import archive_workstream

        _seed([("t_bl", "[implement] a", WS, "blocked", _pr(21)), ("t_r", "[implement] r", WS, "running", _pr(22))])
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("UPDATE tasks SET consecutive_failures = 3, last_failure_error = 'boom' WHERE id = 't_bl'")
        before = _digest(_board())
        res = archive_workstream(WS, record_trail=False)
        self.assertEqual((res["refused"], res["running_card_ids"], res["archived_count"]), (True, ["t_r"], 0))
        self.assertEqual(_digest(_board()), before, "zero writes")
        with contextlib.closing(sqlite3.connect(_board())) as conn:
            row = conn.execute("SELECT status, assignee, consecutive_failures, last_failure_error FROM tasks "
                               "WHERE id = 't_bl'").fetchone()
        self.assertEqual(row, ("blocked", "factonio", 3, "boom"))

    def test_archive_never_calls_assign_task(self):
        from hermes_cli import kanban_db

        from factonio.repos import archive_workstream

        _seed([("t_a", "[implement] a", WS, "ready", _pr(21)), ("t_b", "[implement] b", WS, "blocked", _pr(22))])
        with mock.patch.object(kanban_db, "assign_task", side_effect=AssertionError("assign_task called")) as assign:
            res = archive_workstream(WS)
            closed, _gh = self._close(workstream=WS)
        self.assertEqual((res["ok"], res["archived_card_ids"]), (True, ["t_a", "t_b"]), res)
        self.assertTrue(closed["ok"], closed)
        self.assertEqual(assign.call_count, 0)
        self.assertEqual(_owners(), {"t_a": "factonio", "t_b": "factonio"}, "archived cards keep Factonio identity")

    def test_mid_loop_db_error_reports_partial_archive_and_records_error_row(self):
        from factonio.repos import archive_workstream

        _seed([("t_a", "[implement] a", WS, "ready", _pr(21)), ("t_b", "[implement] b", WS, "done", _pr(22))])
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("CREATE TRIGGER fault BEFORE UPDATE OF status ON tasks WHEN NEW.id = 't_b' "
                         "AND NEW.status = 'archived' BEGIN SELECT RAISE(ABORT, 'fault'); END")
        res = archive_workstream(WS, actor="cli")
        self.assertEqual((res["ok"], res["db_error"], res["archived_count"], res["archived_card_ids"]),
                         (False, True, 1, ["t_a"]), res)
        self.assertIn("fault", res["error"])
        self.assertEqual(_statuses(), {"t_a": "archived", "t_b": "done"})
        self.assertEqual(_owners(), {"t_a": "factonio", "t_b": "factonio"})
        row = _rows("archive_workstream")[-1]
        self.assertEqual((row["result"], row["evidence"]["archived_card_ids"], row["evidence"]["archived_count"]),
                         ("error", ["t_a"], 1))
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("DROP TRIGGER fault")
        again = archive_workstream(WS)
        self.assertEqual((again["ok"], again["archived_card_ids"]), (True, ["t_b"]), again)

    def test_close_pr_mid_archive_db_error_reports_partial_archive(self):
        _seed([("t_a", "[implement] a", WS, "ready", _pr(21)), ("t_b", "[verify:diff] b", WS, "done", _pr(21))])
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("CREATE TRIGGER fault BEFORE UPDATE OF status ON tasks WHEN NEW.id = 't_b' "
                         "AND NEW.status = 'archived' BEGIN SELECT RAISE(ABORT, 'fault'); END")
        res, _gh = self._close(workstream=WS)
        self.assertEqual((res["ok"], res["db_error"], res["pr_closed"], res["archived_card_ids"], res["archived_count"]),
                         (False, True, True, ["t_a"], 1), res)
        row = _rows("close_change")[-1]
        self.assertEqual((row["result"], row["evidence"]["archived_card_ids"]), ("error", ["t_a"]))

    def _race_t_b_during_t_a_archive(self, race: Any, cards: Optional[list[Any]] = None, run: Any = None) -> dict[str, Any]:
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos import archive_workstream

        _seed(cards or [("t_a", "[implement] a", WS, "done", _pr(21)), ("t_b", "[implement] b", WS, "ready", _pr(22)),
                        ("t_c", "[implement] c", WS, "ready", None)])
        real_archive = kanban_db.archive_task

        def racing_archive(conn: sqlite3.Connection, tid: str, **kw: Any) -> bool:
            if tid == "t_a":
                with connect_closing(db_path=_board()) as other:
                    race(kanban_db, other)
            return real_archive(conn, tid, **kw)

        with mock.patch.object(kanban_db, "archive_task", side_effect=racing_archive):
            return (run or (lambda: archive_workstream(WS)))()

    def test_card_claimed_mid_loop_refuses_the_rest_and_keeps_its_claim(self):
        res = self._race_t_b_during_t_a_archive(
            lambda kdb, other: self.assertIsNotNone(kdb.claim_task(other, "t_b", expect_assignee="factonio")))
        self.assertEqual((res["ok"], res["refused"], res["running_card_ids"], res["archived_card_ids"]),
                         (False, True, ["t_b"], ["t_a"]))
        self.assertEqual(_statuses(), {"t_a": "archived", "t_b": "running", "t_c": "ready"})
        self.assertEqual(_owners(), {"t_a": "factonio", "t_b": "factonio", "t_c": "factonio"})

    def test_card_moved_away_and_running_mid_loop_is_skipped_untouched(self):
        def move_workstream(kdb: Any, other: sqlite3.Connection) -> None:
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("UPDATE tasks SET tenant = ? WHERE id = 't_b'", (OTHER_WS,))
            self.assertIsNotNone(kdb.claim_task(other, "t_b", expect_assignee="factonio"))

        def reassign(kdb: Any, other: sqlite3.Connection) -> None:
            kdb.assign_task(other, "t_b", "other-agent")
            self.assertIsNotNone(kdb.claim_task(other, "t_b", expect_assignee="other-agent"))

        for race, owner in ((move_workstream, "factonio"), (reassign, "other-agent")):
            with self.subTest(owner=owner), isolated_hermes_home():
                res = self._race_t_b_during_t_a_archive(race)
                self.assertEqual((res["ok"], res["refused"], res["archived_card_ids"]), (True, False, ["t_a", "t_c"]))
                self.assertEqual(_statuses(), {"t_a": "archived", "t_b": "running", "t_c": "archived"})
                self.assertEqual(_owners(), {"t_a": "factonio", "t_b": owner, "t_c": "factonio"})

    def _fail_after_t_a_commits(self, run: Any) -> dict[str, Any]:
        from hermes_cli import kanban_db

        _seed([("t_a", "[implement] a", WS, "done", _pr(21)), ("t_b", "[verify:diff] b", WS, "ready", _pr(21))])
        fault = sqlite3.OperationalError("postcommit disk I/O error")
        with mock.patch.object(kanban_db, "recompute_ready", side_effect=fault):
            return run()

    def test_post_commit_archive_failure_still_reports_the_committed_card(self):
        from factonio.repos import archive_workstream

        for decision, run in (("archive_workstream", lambda: archive_workstream(WS)),
                              ("close_change", lambda: self._close(workstream=WS)[0])):
            with self.subTest(decision=decision), isolated_hermes_home():
                res = self._fail_after_t_a_commits(run)
                self.assertEqual((res["ok"], res["db_error"], res["archived_card_ids"], res["archived_count"]),
                                 (False, True, ["t_a"], 1), res)
                self.assertIn("postcommit disk I/O error", res["error"])
                self.assertEqual(_statuses(), {"t_a": "archived", "t_b": "ready"})
                row = _rows(decision)[-1]
                self.assertEqual((row["result"], row["evidence"]["archived_card_ids"], row["evidence"]["archived_count"]),
                                 ("error", ["t_a"], 1))

    def test_partial_archive_resolves_only_the_archived_cards_findings(self):
        from factonio import trail
        from factonio.repos import archive_workstream

        for decision, run in (("archive_workstream", lambda: archive_workstream(WS)),
                              ("close_change", lambda: self._close(workstream=WS)[0])):
            with self.subTest(decision=decision), isolated_hermes_home():
                for card, pr in (("t_a", 21), ("t_b", None), ("t_x", 21)):
                    trail.log_decision("verify_diff", workstream=WS, repo_slug=REPO, phase="verify", card_id=card,
                                       why="Diff check rejected", result="reject",
                                       evidence={"verdict": "reject", **({"pr_number": pr} if pr else {})})
                res = self._fail_after_t_a_commits(run)
                self.assertEqual((res["db_error"], res["archived_card_ids"]), (True, ["t_a"]), res)
                open_cards = sorted(f["card_id"] for f in trail.audit_trail_evidence(workstream=WS)["findings"]
                                    if f["kind"] == "unclosed_escalation")
                self.assertEqual(open_cards, ["t_b", "t_x"], "only t_a is resolved: an error row never resolves its PR")

    def test_partial_refusal_resolves_only_the_archived_cards_findings_across_retry(self):
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio import trail
        from factonio.repos import archive_workstream

        def open_cards() -> list[str]:
            return sorted(f["card_id"] for f in trail.audit_trail_evidence(workstream=WS)["findings"]
                          if f["kind"] == "unclosed_escalation")

        def claim_t_b(kdb: Any, other: sqlite3.Connection) -> None:
            self.assertIsNotNone(kdb.claim_task(other, "t_b", expect_assignee="factonio"))

        cards = [("t_a", "[implement] a", WS, "done", _pr(21)), ("t_b", "[verify:diff] b", WS, "ready", _pr(21))]
        for decision, run in (("archive_workstream", lambda: archive_workstream(WS)),
                              ("close_change", lambda: self._close(workstream=WS)[0])):
            with self.subTest(decision=decision), isolated_hermes_home():
                for card, pr in (("t_a", None), ("t_b", None), ("t_x", 21)):
                    trail.log_decision("verify_diff", workstream=WS, repo_slug=REPO, phase="verify", card_id=card,
                                       why="Diff check rejected", result="reject",
                                       evidence={"verdict": "reject", **({"pr_number": pr} if pr else {})})
                res = self._race_t_b_during_t_a_archive(claim_t_b, cards, run)
                self.assertEqual((res["refused"], res["archived_card_ids"]), (True, ["t_a"]), res)
                row = _rows(decision)[-1]
                self.assertEqual((row["result"], row["evidence"]["archived_card_ids"]), ("refused", ["t_a"]))
                self.assertEqual(open_cards(), ["t_b", "t_x"], "a refusal resolves its archived cards, never its PR")
                if decision == "archive_workstream":
                    with connect_closing(db_path=_board()) as conn:
                        kanban_db.complete_task(conn, "t_b", summary="done", fire_lifecycle_hook=False)
                        kanban_db.assign_task(conn, "t_b", "other-agent")
                    self.assertTrue(archive_workstream(WS)["already_archived"])
                    self.assertEqual(open_cards(), ["t_b", "t_x"])

    def test_card_reassigned_mid_loop_is_skipped_untouched(self):
        res = self._race_t_b_during_t_a_archive(lambda kdb, other: kdb.assign_task(other, "t_b", "other-agent"))
        self.assertEqual((res["ok"], res["refused"], res["archived_card_ids"]), (True, False, ["t_a", "t_c"]))
        self.assertEqual(_statuses(), {"t_a": "archived", "t_b": "ready", "t_c": "archived"})
        self.assertEqual(_owners(), {"t_a": "factonio", "t_b": "other-agent", "t_c": "factonio"})

    def test_archive_helper_never_creates_db_and_clears_claim_columns(self):
        from factonio.repos.close_archive import _archive_cards

        board = _board()
        out = _archive_cards(board, workstream=WS, card_workstreams=None)
        self.assertEqual((out["archived_card_ids"], out["refused"]), ([], False))
        self.assertFalse(board.exists())
        _seed([("t_a", "[implement] a", WS, "blocked", None)])
        with contextlib.closing(sqlite3.connect(board)) as conn, conn:
            conn.execute("UPDATE tasks SET claim_lock = 'x', claim_expires = 5, worker_pid = 9 WHERE id = 't_a'")
        out = _archive_cards(board, workstream=None, card_workstreams={"t_a": WS, "t_missing": WS})
        self.assertEqual(out["archived_card_ids"], ["t_a"])
        with contextlib.closing(sqlite3.connect(board)) as conn:
            row = conn.execute("SELECT status, claim_lock, claim_expires, worker_pid FROM tasks WHERE id = 't_a'").fetchone()
        self.assertEqual(row, ("archived", None, None, None))

    def test_archiving_a_parent_promotes_its_todo_child(self):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos import archive_workstream

        _seed([("t_p", "[implement] p", WS, "blocked", None), ("t_c", "[implement] c", OTHER_WS, "todo", None)])
        with connect_closing(db_path=_board()) as conn:
            conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES ('t_p', 't_c')")
        self.assertTrue(archive_workstream(WS)["ok"])
        self.assertEqual(_statuses()["t_c"], "ready")

    def test_local_only_workstream_resolves_repo_from_its_local_branch_target(self):
        from factonio.repos import archive_workstream

        local = {"repo": REPO, "branch": "feat/local", "base_branch": "main", "head_sha": SHA}
        _seed([("t_loc", "[implement] local", WS, "done", local), ("t_def", "[define] spec", WS, "done", None)])
        res = archive_workstream(WS)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["repo"], res["pr_numbers"], res["archived_count"]), (REPO, [], 2))
        row = _rows("archive_workstream")[-1]
        self.assertEqual(row["repo_slug"], REPO)

    def test_archive_resolves_listed_card_and_pr_escalations_only(self):
        from factonio import trail
        from factonio.repos import archive_workstream

        self._seed_ws()
        for workstream, card, pr in ((WS, "t_vd", 21), (WS, "t_gone", 22), (WS, "t_unrelated", 99),
                                 (OTHER_WS, "t_sib", 30), (OTHER_WS, "t_vd", 21)):
            trail.log_decision("verify_diff", workstream=workstream, repo_slug=REPO, phase="verify", card_id=card,
                               why="Diff check rejected", evidence={"pr_number": pr, "verdict": "reject"}, result="reject")
        self.assertEqual(trail.audit_trail_evidence()["counts"]["unclosed_escalation"], 5)
        self.assertTrue(archive_workstream(WS)["ok"])
        open_rows = sorted((f["workstream"], f["card_id"]) for f in trail.audit_trail_evidence()["findings"]
                           if f["kind"] == "unclosed_escalation")
        self.assertEqual(open_rows, [(OTHER_WS, "t_sib"), (OTHER_WS, "t_vd"), (WS, "t_unrelated")])



# --- close_pr --------------------------------------------------------------------------------------------


class TestClosePr(_Base):
    def _seed_two_prs(self, *, sibling_status: str = "done") -> None:
        _seed([
            ("t_imp21", "[implement] a", WS, "done", _pr(21)),
            ("t_vd21", "[verify:diff] acme/sample#21", WS, "done", {"verdict": "reject"}),
            ("t_imp22", "[implement] b", WS, sibling_status, _pr(22)),
            ("t_def", "[define] spec", WS, "done", None),
        ])

    def test_closes_open_pr_archives_only_its_cards_and_records_one_row(self):
        from factonio.metrics import thread_cards

        self._seed_two_prs(sibling_status="running")
        res, gh = self._close(reason="superseded", superseded_by_pr=22, delete_branch=True, why="replaced")
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["pr_closed"], res["pr_already_closed"], res["state"]), (True, False, "CLOSED"))
        self.assertEqual(res["archived_card_ids"], ["t_imp21", "t_vd21"])
        self.assertEqual((res["workstream"], res["card_id"], res["head_sha"]), (WS, "t_imp21", SHA))
        self.assertEqual(gh.mutations(), [["pr", "close", "21", "--repo", REPO, "--delete-branch"]])
        st = _statuses()
        self.assertEqual((st["t_imp21"], st["t_vd21"], st["t_imp22"], st["t_def"]), ("archived", "archived", "running", "done"))
        self.assertEqual(sorted(c["id"] for c in thread_cards(_board(), workstream=WS)["cards"]), ["t_def", "t_imp22"])
        rows = _rows("close_change")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["phase"], row["result"], row["workstream"], row["card_id"]), ("merge", "superseded", WS, "t_imp21"))
        ev = row["evidence"]
        self.assertEqual((ev["change_id"], ev["superseded_by_change"], ev["reason"], ev["delete_branch"]), (21, 22, "superseded", True))
        self.assertEqual((ev["change_closed"], ev["archived_count"], ev["url"]), (True, 2, f"https://github.com/{REPO}/pull/21"))
        self.assertIn("replaced", row["why"])

    def test_abandoned_without_delete_branch_omits_superseded_by(self):
        self._seed_two_prs()
        res, gh = self._close()
        self.assertTrue(res["ok"])
        self.assertEqual(gh.mutations(), [["pr", "close", "21", "--repo", REPO]])
        ev = _rows("close_change")[-1]["evidence"]
        self.assertNotIn("superseded_by_pr", ev)
        self.assertEqual(_rows("close_change")[-1]["result"], "abandoned")

    def test_merged_pr_refuses_with_zero_mutations(self):
        self._seed_two_prs()
        before = _digest(_board())
        res, gh = self._close(gh=FakeGh({21: "MERGED"}))
        self.assertEqual((res["ok"], res["refused"], res["pr_closed"]), (False, True, False))
        self.assertEqual(gh.mutations(), [])
        self.assertEqual(_digest(_board()), before)
        self.assertEqual(_rows("close_change")[-1]["result"], "refused")

    def test_already_closed_pr_is_idempotent_and_still_archives(self):
        self._seed_two_prs()
        res, gh = self._close(gh=FakeGh({21: "CLOSED"}))
        self.assertTrue(res["ok"])
        self.assertEqual((res["pr_closed"], res["pr_already_closed"], res["archived_count"]), (True, True, 2))
        self.assertEqual((gh.mutations(), gh.probes(), gh.deletes()), ([], [], []))
        again, gh2 = self._close(gh=FakeGh({21: "CLOSED"}))
        self.assertTrue(again["ok"])
        self.assertEqual((again["archived_count"], gh2.mutations()), (0, []))

    def test_already_closed_pr_with_delete_branch_archives_only_once_its_ref_is_already_gone(self):
        probe = ["api", "--method", "GET", f"repos/{REPO}/git/ref/heads/feat/a"]
        gone = "gh: Not Found (HTTP 404)"
        self._seed_two_prs()
        for archived in (2, 0):
            res, gh = self._close(gh=FakeGh({21: "CLOSED"}, ref_err=gone), delete_branch=True)
            self.assertEqual((res["ok"], res["delete_branch"], res["archived_count"]), (True, True, archived), res)
            self.assertEqual((gh.probes(), gh.deletes(), gh.mutations()), ([probe], [], []))
            self.assertEqual(_rows("close_change")[-1]["evidence"]["delete_branch"], True)
        fork, gh = self._close(gh=FakeGh({21: "CLOSED"}, live={"isCrossRepository": True}), delete_branch=True)
        self.assertEqual((fork["ok"], gh.probes(), gh.deletes()), (True, [], []))  # a fork head is skipped, as gh does

    def test_already_closed_pr_whose_ref_may_still_exist_refuses_to_delete_and_archives_nothing(self):
        self._seed_two_prs()
        cases = (
            ({}, 1, "cannot safely delete branch 'feat/a' on an already-closed PR without an atomic head-SHA pin; "
                    "delete it manually or retry with delete_branch=False"),
            ({"ref_err": "gh: Server Error (HTTP 502)"}, 1, "cannot confirm branch 'feat/a' is gone: gh: Server Error"),
            ({"live": {"isCrossRepository": None}}, 0, "cannot tell whether its head branch belongs to a fork"),
            ({"live": {"headRefName": "main"}}, 0, "head branch 'main' is the base branch; refusing to delete it"),
            ({"live": {"headRefName": "bad..ref"}}, 0, "invalid head branch 'bad..ref'"),
        )
        for kw, probes, error in cases:
            with self.subTest(kw=kw):
                res, gh = self._close(gh=FakeGh({21: "CLOSED"}, **kw), delete_branch=True)
                self.assertEqual((res["ok"], res["closed"], res["refused"], res["pr_closed"], res["state"],
                                  res["delete_branch"], res["archived_card_ids"]),
                                 (False, False, False, True, "CLOSED", False, []), res)
                self.assertIn(f"PR #21 is closed, but {error}", res["error"])
                self.assertEqual((len(gh.probes()), gh.deletes(), gh.mutations()), (probes, [], []))
                self.assertEqual(_statuses()["t_imp21"], "done")
                row = _rows("close_change")[-1]
                self.assertEqual((row["result"], row["evidence"]["gate"]["check"]), ("error", "pr_close_partial"))
        with mock.patch("factonio.repos._run_gh", side_effect=[
                FakeGh({21: "CLOSED"})(["pr", "view", "21"]), subprocess.TimeoutExpired("gh", 30)]):
            from factonio.repos import close_pr

            timed_out = close_pr(REPO, 21, delete_branch=True)
        self.assertIn("cannot confirm branch 'feat/a' is gone: Command 'gh' timed out", timed_out["error"])
        self.assertEqual(_statuses()["t_imp21"], "done")

    def test_precheck_refusals_make_zero_gh_calls_and_zero_writes(self):
        _seed([("t_imp21", "[implement] a", WS, "running", _pr(21)), ("t_x", "[implement] x", WS, "done", _pr(22))])
        before = _digest(_board())
        res, gh = self._close()
        self.assertEqual((res["refused"], res["running_card_ids"], gh.calls), (True, ["t_imp21"], []))
        self.assertEqual(_digest(_board()), before)
        row = _rows("close_change")[-1]
        self.assertEqual((row["result"], row["evidence"]["gate"]["check"]), ("refused", "no_running_cards"))

        res, gh = self._close(pr_number=99, archive_workstream=True)
        self.assertEqual((res["refused"], gh.calls), (True, []))
        self.assertIn("needs a workstream", res["error"])
        self.assertEqual(_digest(_board()), before)

    def test_corrupt_board_refuses_before_gh(self):
        board = _board()
        board.write_bytes(b"\x00garbage" * 200)
        before = _digest(board)
        res, gh = self._close()
        self.assertEqual((res["ok"], res["refused"], res["db_error"], gh.calls), (False, True, True, []))
        self.assertEqual(_digest(board), before)

    def test_invalid_inputs_refuse_before_gh(self):
        for kw in ({"reason": "merged"}, {"pr_number": 0}, {"pr_number": True}, {"superseded_by_pr": 22},
                   {"reason": "superseded", "superseded_by_pr": 21}, {"delete_branch": "yes"}, {"repo": "not a repo"},
                   {"workstream": "../etc"}):
            with self.subTest(kw=kw):
                res, gh = self._close(**kw)
                self.assertEqual((res["ok"], res["refused"], gh.calls), (False, True, []))

    def test_archive_workstream_archives_siblings_and_refuses_on_running_sibling(self):
        self._seed_two_prs(sibling_status="running")
        res, gh = self._close(archive_workstream=True)
        self.assertEqual((res["refused"], res["running_card_ids"], gh.calls), (True, ["t_imp22"], []))
        with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
            conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = 't_imp22'")
        res, _gh = self._close(archive_workstream=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["archived_card_ids"], ["t_def", "t_imp21", "t_imp22", "t_vd21"])
        self.assertTrue(all(s == "archived" for s in _statuses().values()))

    def test_gh_failures_are_errors_and_archive_nothing(self):
        self._seed_two_prs()
        before = _statuses()
        res, _gh = self._close(gh=FakeGh(close_rc=1))
        self.assertEqual((res["ok"], res["refused"], res["pr_closed"]), (False, False, False))
        self.assertIn("boom", res["error"])
        res, _gh = self._close(gh=FakeGh(stuck_open=True))
        self.assertFalse(res["ok"])
        self.assertIn("not CLOSED", res["error"])
        res, _gh = self._close(gh=FakeGh({21: "DRAFTISH"}))
        self.assertFalse(res["ok"])
        self.assertEqual(_statuses(), before)
        self.assertEqual([r["result"] for r in _rows("close_change")], ["error", "error", "error"])

    def test_absent_board_still_closes_and_never_creates_kanban_db(self):
        res, gh = self._close()
        self.assertTrue(res["ok"])
        self.assertEqual((res["archived_count"], res["workstream"]), (0, None))
        self.assertEqual(len(gh.mutations()), 1)
        self.assertFalse(_board().exists())

    def test_identical_wide_close_retry_without_workstream_is_idempotent(self):
        self._seed_two_prs()
        gh = FakeGh()
        first, _ = self._close(gh=gh, archive_workstream=True)
        self.assertTrue(first["ok"], first)
        self.assertEqual((first["workstream"], first["archived_count"]), (WS, 4))
        again, _ = self._close(gh=gh, archive_workstream=True)
        self.assertEqual((again["ok"], again["refused"], again["error"]), (True, False, None))
        self.assertEqual((again["pr_already_closed"], again["archived_count"], again["workstream"]), (True, 0, WS))
        self.assertEqual(len(gh.mutations()), 1, "the retry never closes the PR again")
        self.assertEqual([r["result"] for r in _rows("close_change")], ["abandoned", "abandoned"])

    def test_pr_only_close_then_wide_close_infers_workstream_and_archives_the_rest(self):
        self._seed_two_prs()
        gh = FakeGh()
        first, _ = self._close(gh=gh)
        self.assertEqual(first["archived_card_ids"], ["t_imp21", "t_vd21"])
        wide, _ = self._close(gh=gh, archive_workstream=True)
        self.assertTrue(wide["ok"], wide)
        self.assertEqual((wide["workstream"], wide["pr_already_closed"]), (WS, True))
        self.assertEqual(wide["archived_card_ids"], ["t_def", "t_imp22"])
        self.assertTrue(all(s == "archived" for s in _statuses().values()))

    def test_archived_and_live_pr_cards_in_two_workstreams_refuse_before_gh(self):
        _seed([("t_imp21", "[implement] a", WS, "archived", _pr(21)),
               ("t_o21", "[implement] o", OTHER_WS, "done", _pr(21))])
        before = _digest(_board())
        res, gh = self._close(archive_workstream=True)
        self.assertEqual((res["ok"], res["refused"], gh.calls), (False, True, []))
        self.assertIn("pass workstream explicitly", res["error"])
        self.assertEqual(_digest(_board()), before)

    def _close_moving_workstream(self, card_id: str, new_workstream: str, **kw: Any) -> dict[str, Any]:
        """``close_pr`` whose ``gh pr close`` moves ``card_id`` to ``new_workstream`` via a separate connection."""
        class MovingGh(FakeGh):
            def __call__(self, args: list[str], **gh_kw: Any) -> subprocess.CompletedProcess:
                if args[:2] == ["pr", "close"]:
                    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                        conn.execute("UPDATE tasks SET tenant = ? WHERE id = ?", (new_workstream, card_id))
                return super().__call__(args, **gh_kw)

        res, gh = self._close(gh=MovingGh(), **kw)
        self.assertEqual(len(gh.mutations()), 1)
        return res

    def test_card_moved_to_another_workstream_during_gh_close_is_not_archived(self):
        self._seed_two_prs()
        for kw in ({"workstream": WS}, {}):
            with self.subTest(kw=kw):
                with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                    conn.execute("UPDATE tasks SET status = 'done', tenant = ? WHERE id IN ('t_imp21', 't_vd21')", (WS,))
                res = self._close_moving_workstream("t_vd21", OTHER_WS, **kw)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["archived_card_ids"], ["t_imp21"])
                st = _statuses()
                self.assertEqual((st["t_imp21"], st["t_vd21"]), ("archived", "done"))

    def test_workstreamless_pr_cards_archive_but_not_after_moving_into_a_workstream(self):
        _seed([("t_n1", "[implement] n1", None, "done", _pr(21)), ("t_n2", "[implement] n2", None, "done", _pr(21))])
        res = self._close_moving_workstream("t_n2", OTHER_WS)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["workstream"], res["archived_card_ids"]), (None, ["t_n1"]))
        self.assertEqual(_statuses(), {"t_n1": "archived", "t_n2": "done"})

    def test_wide_close_resolves_card_scoped_escalations_of_archived_cards(self):
        from factonio import trail

        self._seed_two_prs()
        for workstream in (WS, OTHER_WS):
            trail.log_decision("verify_diff", workstream=workstream, repo_slug=REPO, phase="verify", card_id="t_def",
                               why="Diff check rejected", evidence={"verdict": "reject"}, result="reject")
        res, _gh = self._close(archive_workstream=True)
        self.assertTrue(res["ok"], res)
        self.assertIn("t_def", res["archived_card_ids"])
        open_rows = sorted((f["workstream"], f["card_id"]) for f in trail.audit_trail_evidence()["findings"]
                           if f["kind"] == "unclosed_escalation")
        self.assertEqual(open_rows, [(OTHER_WS, "t_def")])

    def test_close_resolves_prior_pr_scoped_escalation_in_trail_audit(self):
        from factonio import trail

        self._seed_two_prs()
        trail.log_decision("verify_diff", workstream=WS, repo_slug=REPO, phase="verify", card_id="t_vd21",
                           why="Diff check rejected", evidence={"pr_number": 21, "verdict": "reject"}, result="reject")
        self.assertEqual(trail.audit_trail_evidence(workstream=WS)["counts"]["unclosed_escalation"], 1)
        res, _gh = self._close(reason="superseded", superseded_by_pr=22)
        self.assertTrue(res["ok"])
        audit = trail.audit_trail_evidence(workstream=WS)
        self.assertTrue(audit["clean"], audit["findings"])


class TestCloseViaForge(_Base):
    """`close_pr` on a nested GitLab merge request routes through its Forge Adapter with the same refusals."""

    MR = "https://gitlab.com/grp/sub/app/-/merge_requests/3"

    def setUp(self) -> None:
        from factonio.repos import add_repo
        from tests._repo_fixtures import _commit, _git, _git_env

        super().setUp()
        checkout = self.home / "work" / "gl"
        checkout.mkdir(parents=True)
        _git(checkout, "init", "-q", "-b", "main")
        with _git_env():
            _commit(checkout, {"README.md": "hi\n"}, "init")
        add_repo("https://gitlab.com/grp/sub/app", local_path=str(checkout), clone=False, inspect_remote=False)
        _seed([("t_gl3", "[implement] gl", WS, "done", {"repo": "grp/sub/app", "pr_number": 3})])

    def _gl_close(self, state: Any = "open", outcome: Any = None, **kw: Any) -> tuple[dict[str, Any], mock.Mock, mock.Mock]:
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.foundation.ports import ChangeState, CloseChangeResult
        from factonio.repos import close_pr

        live = state if isinstance(state, Exception) else ChangeState(
            forge="gitlab", change_id=3, state=state, head_sha=SHA, head_branch="feat/a", base_branch="main", url=self.MR)
        result = outcome if outcome is not None else CloseChangeResult(ok=True, change_id=3, closed=True, head_sha=SHA)
        with mock.patch.object(GitLabForgeAdapter, "inspect_change", side_effect=[live]) as inspect, \
                mock.patch.object(GitLabForgeAdapter, "close_change", side_effect=[result]) as close, \
                mock.patch("factonio.repos._run_gh", side_effect=AssertionError("gh")):
            return close_pr("grp-sub-app", 3, **kw), inspect, close

    def test_open_merge_request_closes_archives_and_records_the_forge_url(self):
        res, _inspect, close = self._gl_close(delete_branch=True)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["repo"], res["pr_closed"], res["pr_already_closed"], res["state"], res["url"]),
                         ("grp/sub/app", True, False, "CLOSED", self.MR))
        self.assertEqual(res["archived_card_ids"], ["t_gl3"])
        req = close.call_args.args[0]
        self.assertEqual((req.repo.path, req.change_id, req.reason, req.delete_branch, req.expected_head_sha),
                         ("grp/sub/app", 3, "abandoned", True, SHA))
        ev = _rows("close_change")[-1]["evidence"]
        self.assertEqual((ev["change_id"], ev["change_closed"], ev["url"]), (3, True, self.MR))

    def test_already_closed_with_delete_branch_settles_only_once_the_branch_is_gone(self):
        from factonio.foundation.ports import CloseChangeResult

        kept = CloseChangeResult(ok=True, change_id=3, closed=False, already_closed=True,
                                 error="already closed, but glab api branch failed: 403 Forbidden")
        res, _inspect, close = self._gl_close(state="closed", outcome=kept, delete_branch=True)
        self.assertEqual((res["ok"], res["pr_closed"], res["state"], res["delete_branch"], res["archived_card_ids"]),
                         (False, True, "CLOSED", False, []), res)
        self.assertEqual(res["error"], "change 3 already closed, but glab api branch failed: 403 Forbidden")
        self.assertTrue(close.call_args.args[0].delete_branch)
        self.assertEqual((_statuses()["t_gl3"], _rows("close_change")[-1]["evidence"]["gate"]["check"]),
                         ("done", "pr_close_partial"))
        gone = CloseChangeResult(ok=True, change_id=3, closed=False, already_closed=True)
        res, _inspect, close = self._gl_close(state="closed", outcome=gone, delete_branch=True)
        self.assertEqual((res["ok"], res["delete_branch"], res["archived_card_ids"], close.call_count),
                         (True, True, ["t_gl3"], 1), res)

    def test_already_closed_is_idempotent_with_zero_close_calls(self):
        from factonio.foundation.ports import CloseChangeResult

        res, _inspect, close = self._gl_close(state="closed")
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["pr_closed"], res["pr_already_closed"], close.call_count), (True, True, 0))
        racing = CloseChangeResult(ok=True, change_id=3, closed=False, already_closed=True)
        res, _inspect, close = self._gl_close(outcome=racing)
        self.assertEqual((res["ok"], res["pr_already_closed"], res["state"], close.call_count), (True, True, "CLOSED", 1))

    def test_merged_and_forge_failures_refuse_or_error_and_archive_nothing(self):
        from factonio.foundation.ports import CloseChangeResult, ForgeError

        cases = (
            ({"state": "merged"}, (False, True), "already MERGED", 0),
            ({"state": ForgeError("glab down")}, (False, False), "cannot read change 3: glab down", 0),
            ({"outcome": ForgeError("http 500")}, (False, False), "close failed: http 500", 1),
            ({"outcome": CloseChangeResult(ok=False, change_id=3, closed=False, error="nope")}, (False, False),
             "close failed: nope", 1),
        )
        for kw, flags, error, closes in cases:
            with self.subTest(kw=kw):
                res, _inspect, close = self._gl_close(**kw)
                self.assertEqual((res["ok"], res["refused"]), flags, res)
                self.assertIn(error, res["error"])
                self.assertEqual((res["pr_closed"], close.call_count), (False, closes))
                self.assertEqual(_statuses()["t_gl3"], "done")
        self.assertEqual([r["result"] for r in _rows("close_change")], ["refused", "error", "error", "error"])

    def _glab_close(self, delete_rc: int, *, state: str = "opened",
                    branch_present: bool = True) -> tuple[dict[str, Any], list[tuple[str, str]]]:
        """`close_pr` through the real GitLab adapter close; only the ``glab`` transport is faked."""
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.foundation.ports import ChangeState
        from factonio.repos import close_pr

        mr = {"iid": 3, "state": state, "sha": SHA, "source_project_id": 42, "source_branch": "feat/a"}
        calls: list[tuple[str, str]] = []

        def glab(args: list[str], **_kw: Any) -> subprocess.CompletedProcess:
            method, endpoint = args[2], args[3]
            calls.append((method, endpoint))
            if method == "PUT":
                mr["state"] = "closed"
            if method == "DELETE" and delete_rc:
                return subprocess.CompletedProcess(args, delete_rc, "", "403 Forbidden: protected source branch")
            if method == "GET" and "/repository/branches/" in endpoint and not branch_present:
                return subprocess.CompletedProcess(args, 1, "", "glab: 404 Branch Not Found (HTTP 404)")
            return subprocess.CompletedProcess(args, 0, json.dumps(mr) if method == "GET" else "{}", "")

        live = ChangeState(forge="gitlab", change_id=3, state="closed" if state == "closed" else "open",
                           head_sha=SHA, head_branch="feat/a",
                           base_branch="main", url=self.MR)
        with mock.patch.object(GitLabForgeAdapter, "inspect_change", side_effect=[live]), \
                mock.patch("factonio.adapters.forges.gitlab.run_glab", side_effect=glab), \
                mock.patch("factonio.repos._run_gh", side_effect=AssertionError("gh")):
            return close_pr("grp-sub-app", 3, delete_branch=True), calls

    def test_branch_delete_failure_after_close_is_an_error_that_archives_nothing(self):
        res, calls = self._glab_close(delete_rc=1)
        self.assertEqual([m for m, _e in calls], ["GET", "PUT", "DELETE", "GET"])
        self.assertEqual(calls[2][1], "projects/42/repository/branches/feat%2Fa")
        self.assertEqual((res["ok"], res["closed"], res["refused"], res["pr_closed"], res["state"], res["delete_branch"]),
                         (False, False, False, True, "CLOSED", False), res)
        self.assertEqual(res["error"], "change 3 closed, but glab api branch failed: 403 Forbidden: protected source branch")
        self.assertEqual((res["archived_card_ids"], _statuses()["t_gl3"]), ([], "done"))
        row = _rows("close_change")[-1]
        self.assertEqual((row["result"], row["evidence"]["gate"]["check"], row["evidence"]["change_closed"],
                          row["evidence"]["archived_card_ids"]), ("error", "pr_close_partial", True, []))
        self.assertIn("403 Forbidden: protected source branch", row["why"])

    def test_clean_close_with_branch_delete_archives(self):
        res, calls = self._glab_close(delete_rc=0)
        self.assertEqual([m for m, _e in calls], ["GET", "PUT", "DELETE", "GET"])
        self.assertEqual((res["ok"], res["closed"], res["pr_closed"], res["delete_branch"], res["error"]),
                         (True, True, True, True, None), res)
        self.assertEqual(res["archived_card_ids"], ["t_gl3"])
        self.assertEqual(_rows("close_change")[-1]["result"], "abandoned")

    def test_already_closed_branch_is_probed_never_deleted_and_archives_only_once_gone(self):
        branch = ("GET", "projects/42/repository/branches/feat%2Fa")
        res, calls = self._glab_close(delete_rc=0, state="closed")
        self.assertEqual(calls[1:], [branch])
        self.assertEqual((res["ok"], res["closed"], res["pr_closed"], res["state"], res["delete_branch"],
                          res["archived_card_ids"], _statuses()["t_gl3"]),
                         (False, False, True, "CLOSED", False, [], "done"), res)
        self.assertEqual(res["error"], "change 3 already closed, but cannot safely delete branch 'feat/a' on an "
                         "already-closed MR without an atomic head-SHA pin; delete it manually or retry with "
                         "delete_branch=False")
        row = _rows("close_change")[-1]
        self.assertEqual((row["result"], row["evidence"]["gate"]["check"], row["evidence"]["change_closed"]),
                         ("error", "pr_close_partial", True))
        res, calls = self._glab_close(delete_rc=0, state="closed", branch_present=False)
        self.assertEqual(calls[1:], [branch])
        self.assertEqual((res["ok"], res["pr_already_closed"], res["delete_branch"], res["archived_card_ids"]),
                         (True, True, True, ["t_gl3"]), res)

    def test_local_forge_refuses_before_any_forge_call(self):
        from factonio.repos import add_repo, close_pr
        from tests._repo_fixtures import _commit, _git, _git_env

        checkout = self.home / "work" / "loc"
        checkout.mkdir(parents=True)
        _git(checkout, "init", "-q", "-b", "main")
        with _git_env():
            _commit(checkout, {"README.md": "hi\n"}, "init")
        add_repo("local/loc", local_path=str(checkout))
        with mock.patch("factonio.repos.close_archive.repo_forge", side_effect=AssertionError("forge")):
            res = close_pr("local-loc", 3)
        self.assertEqual((res["ok"], res["refused"]), (False, True))
        self.assertEqual(_rows("close_change")[-1]["evidence"]["gate"]["check"], "local_only")


class _LookupWatch:
    """What each decision's resolver lookup reaches in the real index, noted before any filter can discard it.
    Building the index is not a lookup; reading it outside every lookup is noted under ``None``."""

    def __init__(self, audit: Any) -> None:
        self.audit = audit
        self.at: Optional[str] = None  # the decision being looked up
        self.positioning = False
        self.reached: list[tuple[Optional[str], str]] = []  # (decision, workstream of the bucket or resolver)
        self.visits: Counter[Optional[str]] = Counter()
        self.examined: Counter[Optional[str]] = Counter()  # turns: reads of one candidate in a row are one turn
        self.last: Any = None
        self.compared: Counter[Optional[str]] = Counter()

    def see(self, r: Any) -> Any:
        self.reached.append((self.at, r.scope[0]))
        self.visits[self.at] += not self.positioning
        return _watched_row(self, r)

    def read(self, r: Any, ws: str) -> None:
        """A field of ``r`` is read, wherever the lookup now keeps it."""
        if not self.positioning and self.last != (self.at, id(r)):
            self.last = (self.at, id(r))
            self.reached.append((self.at, ws))
            self.examined[self.at] += 1

    @contextlib.contextmanager
    def patches(self) -> Iterator[None]:
        audit = self.audit
        index, findings, same, bisected = (audit._active_resolvers, audit._row_findings, audit._same_target,
                                           bisect.bisect_right)

        def looking_up(raw: Any, *a: Any) -> Any:
            self.at = raw["id"]
            try:
                return findings(raw, *a)
            finally:
                self.at = None

        def position(*a: Any, **kw: Any) -> int:  # finding the first later row examines no candidate
            self.positioning = True
            try:
                return bisected(*a, **kw)
            finally:
                self.positioning = False

        def comparing(*a: Any) -> bool:
            self.compared[self.at] += 1
            return same(*a)

        with mock.patch.object(audit, "_active_resolvers", lambda *a: _WatchedIndex(self, index(*a))), \
                mock.patch.object(audit, "_row_findings", looking_up), \
                mock.patch.object(audit, "_same_target", comparing), \
                mock.patch.object(bisect, "bisect_right", position):
            yield


def _watched_row(watch: _LookupWatch, r: Any) -> Any:
    """The same resolver, still its own tuple type, whose reads are noted: a private copy of a bucket holds these."""
    ws = r.scope[0]

    class Row(type(r)):
        def __getattribute__(self, name: str) -> Any:
            if name in type(r)._fields:
                watch.read(r, ws)
            return super().__getattribute__(name)

        def __getitem__(self, i: Any) -> Any:
            watch.read(r, ws)
            return super().__getitem__(i)

        def __iter__(self) -> Iterator[Any]:
            watch.read(r, ws)
            return super().__iter__()

    return Row(*r)


class _WatchedRows(Sequence[Any]):
    """One bucket or a slice of it. Not a ``list``: C code cannot copy or scan it past the watch."""

    def __init__(self, watch: _LookupWatch, rows: Any) -> None:
        self.watch, self.rows, self.kind = watch, rows, getattr(rows, "kind", None)

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self) -> Iterator[Any]:
        return map(self.watch.see, self.rows)

    def __getitem__(self, i: Any) -> Any:
        return _WatchedRows(self.watch, self.rows[i]) if isinstance(i, slice) else self.watch.see(self.rows[i])


class _WatchedIndex(Mapping[str, Any]):
    def __init__(self, watch: _LookupWatch, index: dict[str, Any]) -> None:
        self.watch, self.index = watch, {ws: _WatchedRows(watch, rows) for ws, rows in index.items()}

    def __len__(self) -> int:
        return len(self.index)

    def __iter__(self) -> Iterator[str]:
        for ws in self.index:
            self.watch.reached.append((self.watch.at, ws))
            yield ws

    def __getitem__(self, ws: str) -> Any:
        self.watch.reached.append((self.watch.at, ws))
        return self.index[ws]


class TestResolvingResults(unittest.TestCase):
    def test_archiving_rows_cover_listed_cards_and_only_successful_ones_their_prs(self):
        from factonio.trail.audit import _archived_scope

        ev = {"archived_card_ids": ["t_a", "", 7, " "], "change_ids": [21, True, 0, -3, "22", 23]}
        self.assertEqual(_archived_scope("archive_workstream", " Archived ", ev),
                         (frozenset({"t_a"}), frozenset({21, 23})))
        for result in ("superseded", " Abandoned "):
            self.assertEqual(_archived_scope("close_change", result, {"archived_card_ids": ["t_a", ""]}),
                             (frozenset({"t_a"}), frozenset()))
        for decision in ("archive_workstream", "close_change"):  # a partial error / refused row: its cards, never its PRs
            self.assertEqual(_archived_scope(decision, " Error ", ev), (frozenset({"t_a"}), frozenset()))
            self.assertEqual(_archived_scope(decision, " Refused ", ev), (frozenset({"t_a"}), frozenset()))
            for result in ("error", "refused"):  # a partial row listing no archived card resolves nothing
                self.assertEqual(_archived_scope(decision, result, {**ev, "archived_card_ids": []}),
                                 (frozenset(), frozenset()))
        for decision, result, evidence in (("close_change", "archived", ev), ("other", "refused", ev),
                                           ("other", "error", ev), ("archive_workstream", "pending", ev),
                                           ("other", "superseded", ev),
                                           ("archive_workstream", "archived", None),
                                           ("archive_workstream", "archived", {"archived_card_ids": "t_a", "change_ids": 21})):
            self.assertEqual(_archived_scope(decision, result, evidence), (frozenset(), frozenset()))

    def test_historical_close_pr_and_pr_numbers_are_read_only_archiving_scope(self):
        from factonio.trail.audit import _archived_scope

        legacy = {"archived_card_ids": ["t_a"], "pr_numbers": [21, True, 0, "22"]}
        self.assertEqual(_archived_scope("archive_workstream", "archived", legacy),
                         (frozenset({"t_a"}), frozenset({21})))
        for result in ("superseded", "abandoned"):
            self.assertEqual(_archived_scope("close_pr", result, legacy), (frozenset({"t_a"}), frozenset({21})))
        self.assertEqual(_archived_scope("close_pr", "error", legacy), (frozenset({"t_a"}), frozenset()))
        self.assertEqual(_archived_scope("close_pr", "archived", legacy), (frozenset(), frozenset()))
        # An explicit canonical key wins even when malformed: never masked by the legacy list (fail closed).
        self.assertEqual(_archived_scope("close_change", "abandoned", {**legacy, "change_ids": None}),
                         (frozenset({"t_a"}), frozenset()))

    def test_close_and_archive_results_resolve_escalations(self):
        from factonio.trail.audit import _RESOLVING_RESULTS
        from factonio.foundation.vocabulary import CLOSE_CHANGE_REASONS

        self.assertEqual(CLOSE_CHANGE_REASONS, ("superseded", "abandoned"))
        self.assertTrue({"superseded", "abandoned", "archived"} <= _RESOLVING_RESULTS)

    @staticmethod
    def _unclosed(audit_result: dict[str, Any]) -> list[str]:
        return [f["decision_id"] for f in audit_result["findings"] if f["kind"] == "unclosed_escalation"]

    @staticmethod
    def _naive_unclosed() -> list[str]:
        """Oracle: every active escalation checked against the flat list of all active resolvers (no index)."""
        from factonio import trail
        from factonio.trail import audit
        from factonio.trail.store import row_to_dict

        with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT rowid AS _seq, * FROM decisions ORDER BY ts ASC, rowid ASC").fetchall()
        superseded = {r["supersedes_id"] for r in rows if r["supersedes_id"]}
        active = [r for r in rows if r["id"] not in superseded]
        resolvers = [audit._resolver(r) for r in active
                     if str(r["result"]).strip().lower() in audit._RESOLVING_RESULTS
                     or (str(r["decision"]).strip() in audit._ARCHIVING_RESULTS
                         and str(r["result"]).strip().lower() in audit._PARTIAL_ARCHIVE_RESULTS)]
        out = []
        for raw in active:
            row = row_to_dict(raw)
            result_l = str(row["result"] or "").strip().lower()
            if audit.is_non_enacting_kind(row["decision"], row["evidence"]) or result_l in audit._RESOLVING_RESULTS:
                continue
            if not (audit.phase_family(row["phase"]) == "escape" or result_l in audit._ESCALATION_RESULTS):
                continue
            matches = audit._same_target if result_l == "fail" else audit._scope_resolves
            ws = audit._audit_scope(row)[0]
            if not any((r.ts, r.seq) > (raw["ts"], raw["_seq"]) and r.scope[0] == ws and matches(row, row["evidence"], r)
                       for r in resolvers):
                out.append(row["id"])
        return out

    def test_indexed_audit_matches_a_naive_oracle_on_seeded_random_trails(self):
        from factonio import trail

        workstreams = [None, "", WS, OTHER_WS]
        cards = [None, "t_a", "t_b", "t_c"]
        results = ["fail", "reject", "blocked", "pass", "merged", "published", "resolved", "archived", "error",
                   "refused", "superseded", "spawned"]
        for seed in range(12):
            with self.subTest(seed=seed), isolated_hermes_home(), _no_worker_env():
                rng = random.Random(seed)
                ids: list[str] = []
                for _ in range(60):
                    evidence: dict[str, Any] = {"note": "seeded"}
                    target = rng.choice(["pr", "branch", "none"])
                    if target == "pr":
                        evidence[rng.choice(["pr_number", "change_id"])] = rng.choice([21, 22])
                    elif target == "branch":
                        evidence["branch"] = rng.choice(["feat", "fix"])
                        if rng.random() < 0.5:
                            evidence["base_branch"] = rng.choice(["main", "dev"])
                    if rng.random() < 0.3:
                        evidence["archived_card_ids"] = rng.sample(cards[1:], rng.randint(1, 2))
                        evidence["change_ids"] = [rng.choice([21, 22])]
                    supersedes = rng.choice(ids) if ids and rng.random() < 0.1 else None
                    row = trail.log_decision(
                        rng.choice(["verify_diff", "merge_pr", "archive_workstream", "close_change"]),
                        workstream=rng.choice(workstreams), repo_slug=rng.choice([REPO, "acme/other"]),
                        phase=rng.choice(["verify", "escape", "merge"]), card_id=rng.choice(cards),
                        why="seeded property row", evidence=evidence, result=rng.choice(results),
                        supersedes_id=supersedes)
                    ids.append(row["id"])
                expected = self._naive_unclosed()
                self.assertTrue(expected, "the seed exercises at least one unclosed escalation")
                self.assertEqual(self._unclosed(trail.audit_trail_evidence()), expected)

    def test_escalation_lookup_scans_only_its_own_workstreams_resolvers(self):
        from factonio import trail
        from factonio.trail import audit

        n, k = 12, 3
        failures: list[dict[str, Any]] = []
        with isolated_hermes_home(), _no_worker_env():
            for i in range(n):
                ws = f"ws-{i}"
                failures.append(trail.log_decision(
                    "mechanical_verify", workstream=ws, repo_slug=REPO, phase="verify", card_id=f"t_{i}",
                    why="blocked", evidence={"pr_number": 1}, result="fail"))
                for _ in range(k):  # later passes for another PR: each is a same-workstream candidate that never closes
                    trail.log_decision("verify_diff", workstream=ws, repo_slug=REPO, phase="verify", card_id=f"t_{i}",
                                       why="passed", evidence={"pr_number": 2}, result="pass")
            owner = {row["id"]: row["workstream"] for row in failures}
            local = Counter({row["id"]: k for row in failures})  # each failure's own later passes

            def check(expected: list[str]) -> None:
                watch = _LookupWatch(audit)
                with watch.patches(), mock.patch.object(audit, "_scope_resolves", wraps=audit._scope_resolves) as scope:
                    self.assertEqual(self._unclosed(trail.audit_trail_evidence()), expected)
                self.assertEqual({d for d, _ in watch.reached}, set(owner), "the observer saw every failure's lookup")
                self.assertEqual([(d, ws) for d, ws in watch.reached if owner.get(d) != ws], [],
                                 "a lookup reaches only its own workstream's resolvers")
                self.assertEqual(watch.visits - local, Counter(), "a lookup visits each local candidate at most once")
                self.assertEqual(watch.examined - local, Counter(),
                                 "a lookup examines each local candidate in one pass, copied or not")
                self.assertEqual(watch.compared - local, Counter(), "a lookup compares each local candidate at most once")
                self.assertEqual(scope.call_count, 0, "a failure is matched by its exact target only")

            ids = list(owner)
            check(ids)
            # A real later pass for one workstream's own PR closes that failure alone, at the cost of its one extra row.
            trail.log_decision("verify_diff", workstream="ws-5", repo_slug=REPO, phase="verify", card_id="t_5",
                               why="passed", evidence={"pr_number": 1}, result="pass")
            local[ids[5]] += 1
            check(ids[:5] + ids[6:])


# --- CLI ------------------------------------------------------------------------------------------------


class _Ctx:
    def __init__(self) -> None:
        self.cli: dict[str, Any] = {}

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"setup_fn": setup_fn, "handler_fn": handler_fn}


def _cli(*argv: str) -> tuple[int, str, str]:
    from factonio.entrypoints.commands import register_cli

    ctx = _Ctx()
    register_cli(ctx, PLUGIN_ROOT)
    parser = argparse.ArgumentParser(prog="hermes factonio")
    ctx.cli["factonio"]["setup_fn"](parser)
    out, err, code = io.StringIO(), io.StringIO(), 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            ctx.cli["factonio"]["handler_fn"](parser.parse_args(list(argv)))
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, out.getvalue(), err.getvalue()


class TestCli(_Base):
    def test_close_pr_cli_json_before_and_after_and_exit_codes(self):
        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21))])
        gh = FakeGh({21: "OPEN"})
        with mock.patch("factonio.repos._run_gh", gh):
            code, out, _ = _cli("close-change", REPO, "21", "--reason", "superseded", "--superseded-by", "22",
                                "--delete-branch", "--why", "replaced", "--json")
            self.assertEqual(code, 0, out)
            res = json.loads(out)
            self.assertEqual((res["ok"], res["archived_card_ids"], res["superseded_by_pr"]), (True, ["t_imp21"], 22))
            self.assertEqual(_rows("close_change")[-1]["actor"], "cli")
            code, out, _ = _cli("--json", "close-change", REPO, "21")
            self.assertEqual((code, json.loads(out)["pr_already_closed"]), (0, True))
            code, out, err = _cli("close-change", REPO, "21", "--superseded-by", "5")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("Refused", err)
        gh2 = FakeGh({21: "MERGED"})
        with mock.patch("factonio.repos._run_gh", gh2):
            code, out, _ = _cli("close-change", REPO, "21", "--json")
        self.assertEqual((code, json.loads(out)["refused"]), (1, True))

    def test_archive_cli_text_json_and_refusal(self):
        _seed([("t_a", "[implement] a", WS, "done", _pr(21)), ("t_r", "[implement] r", OTHER_WS, "running", None)])
        code, out, _ = _cli("archive", WS)
        self.assertEqual((code, out.strip()), (0, f"Archived 1 Card(s) in Workstream {WS}."))
        code, out, _ = _cli("--json", "archive", WS)
        self.assertEqual((code, json.loads(out)["already_archived"]), (0, True))
        code, out, _ = _cli("archive", OTHER_WS, "--json")
        self.assertEqual((code, json.loads(out)["running_card_ids"]), (1, ["t_r"]))
        code, _out, err = _cli("archive", "no-such-ws")
        self.assertEqual(code, 1)
        self.assertIn("No Factonio cards", err)
        self.assertEqual(_rows("archive_workstream")[0]["actor"], "cli")

# --- implicit worktree cleanup (`worktree_cleanup`) ------------------------------------------------------------

CLEANUP_KEYS = {"removed", "detached", "pruned_metadata", "branches_deleted", "held", "errors"}
BRANCH = "acme/t_0a1b-build-x"
WT = ".worktrees/t_0a1b"
DEAD = ".worktrees/t_0e"


class _Checkout:
    """A registered real-git checkout with owned `.worktrees/t_<hex>` worktrees; every git argv is recorded."""

    def __init__(self, home: Path, repo: str = "acme/sample") -> None:
        from factonio.repos import add_repo, git_ops
        from tests._repo_fixtures import _commit, _git

        self.git, self.commit, self.real, self.calls = _git, _commit, git_ops.run_git_default, []
        self.path = home / "work" / "sample"
        self.path.mkdir(parents=True)
        _git(self.path, "init", "-q", "-b", "main")
        _commit(self.path, {"README.md": "hi\n", ".gitignore": ".env\n"}, "init")
        (self.path / ".git" / "info" / "exclude").write_text(".worktrees/\n", encoding="utf-8")
        add_repo(repo, local_path=str(self.path), clone=False, inspect_remote=False)
        self.git(self.path, "worktree", "add", "-q", "--detach", str(self.path / DEAD), "main")
        import shutil

        shutil.rmtree(self.path / DEAD)  # a dead owned registration

    def run_git(self, args: list[str], **kw: Any) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        return self.real(args, **kw)

    def worktree(self, rel: str = WT, branch: str = BRANCH) -> tuple[Path, str]:
        path = self.path / rel
        self.git(self.path, "worktree", "add", "-q", "-b", branch, str(path), "main")
        return path, self.commit(path, {f"{path.name}.txt": "work\n"}, "work")

    def sha(self, branch: str = BRANCH) -> str:
        return self.git(self.path, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")

    def admin(self) -> set[str]:
        admin = self.path / ".git" / "worktrees"
        return {p.name for p in admin.iterdir()} if admin.is_dir() else set()

    def assert_safe(self, case: unittest.TestCase, out: dict[str, Any], home: Path) -> None:
        """Exact six keys, path-free labels, never `--force` and never a repository-wide `git worktree prune`."""
        case.assertEqual(set(out), CLEANUP_KEYS)
        case.assertNotIn(str(home), json.dumps(out))
        case.assertFalse([c for c in self.calls if "--force" in c or "-f" in c or c[:2] == ["worktree", "prune"]])


def _empty(**over: Any) -> dict[str, Any]:
    return {**{k: [] for k in CLEANUP_KEYS}, **over}


def _workspace(card_id: str, path: Path, branch: str) -> None:
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        conn.execute("UPDATE tasks SET workspace_kind = 'dir', workspace_path = ?, branch_name = ? WHERE id = ?",
                     (str(path), branch, card_id))


class _CleanupBase(_Base):
    REPO_SPEC = "acme/sample"

    def setUp(self) -> None:
        from tests._repo_fixtures import _git_env

        super().setUp()
        self.enterContext(_git_env())
        self.co = _Checkout(self.home, self.REPO_SPEC)
        self.enterContext(mock.patch("factonio.repos._run_git", self.co.run_git))


class TestCloseWorktreeCleanup(_CleanupBase):
    def test_confirmed_close_releases_worktrees_and_compare_deletes_the_branch_once(self):
        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21))])
        path, sha = self.co.worktree()
        res, _gh = self._close(gh=FakeGh(live={"headRefName": BRANCH, "headRefOid": sha}), delete_branch=True)
        self.assertEqual((res["ok"], res["closed"], res["archived_card_ids"]), (True, True, ["t_imp21"]), res)
        out = res["worktree_cleanup"]
        self.co.assert_safe(self, out, self.home)
        self.assertEqual(out, _empty(removed=[{"worktree": WT, "branch": BRANCH}],
                                     branches_deleted=[{"branch": BRANCH, "sha": sha}],
                                     pruned_metadata=[{"worktree": DEAD, "admin": "t_0e"}]))
        self.assertEqual((path.exists(), self.co.sha(), self.co.admin()), (False, "", set()))
        self.assertIn(["update-ref", "--no-deref", "-m", "factonio: housekeeping (close)", "-d", f"refs/heads/{BRANCH}",
                       sha], self.co.calls)
        (row,) = _rows("close_change")
        self.assertEqual(row["evidence"]["worktree_cleanup"], out)
        again, _gh = self._close(gh=FakeGh({21: "CLOSED"}, live={"headRefName": BRANCH, "headRefOid": sha}))
        self.assertEqual((again["ok"], again["pr_already_closed"], again["worktree_cleanup"]), (True, True, _empty()))

    def test_already_closed_detaches_ignored_data_byte_identical_and_deletes_the_branch(self):
        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21))])
        path, sha = self.co.worktree()
        (path / ".env").write_bytes(b"SECRET=1\n")
        before = {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}
        res, _gh = self._close(gh=FakeGh({21: "CLOSED"}, live={"headRefName": BRANCH, "headRefOid": sha.upper()}))
        self.assertEqual((res["ok"], res["pr_already_closed"]), (True, True), res)
        out = res["worktree_cleanup"]
        self.co.assert_safe(self, out, self.home)
        self.assertEqual([(d["worktree"], d["branch"], d["sha"]) for d in out["detached"]], [(WT, BRANCH, sha)])
        self.assertEqual((out["removed"], out["branches_deleted"], out["errors"]), ([], [{"branch": BRANCH, "sha": sha}], []))
        self.assertEqual({p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}, before)
        self.assertEqual((self.co.git(path, "rev-parse", "HEAD"), self.co.sha()), (sha, ""))
        self.assertEqual(_rows("close_change")[-1]["evidence"]["worktree_cleanup"], out)

    def test_a_fork_or_unknown_provenance_head_never_touches_the_same_named_local_branch(self):
        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21))])
        path, sha = self.co.worktree()
        for cross in (True, None):
            with self.subTest(cross=cross):
                live = {"headRefName": BRANCH, "headRefOid": sha, "isCrossRepository": cross}
                res, _gh = self._close(gh=FakeGh({21: "CLOSED"}, live=live))
                self.assertTrue(res["ok"], res)
                self.co.assert_safe(self, res["worktree_cleanup"], self.home)
                self.assertEqual((res["worktree_cleanup"]["removed"], res["worktree_cleanup"]["branches_deleted"]),
                                 ([], []))
                self.assertEqual((path.is_dir(), self.co.sha(), self.co.git(path, "symbolic-ref", "HEAD")),
                                 (True, sha, f"refs/heads/{BRANCH}"))
        self.assertEqual(self.co.admin(), {"t_0a1b"})  # the dead owned registration was still pruned

    def test_refused_errored_or_local_only_close_carries_no_worktree_cleanup(self):
        from factonio.repos import add_repo, close_pr

        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21)), ("t_run", "[implement] r", WS, "running", None)])
        path, sha = self.co.worktree()
        live = {"headRefName": BRANCH, "headRefOid": sha}
        cases = [({"gh": FakeGh({21: "MERGED"}, live=live)}, "refused"), ({"gh": FakeGh(close_rc=1, live=live)}, "error"),
                 ({"gh": FakeGh(live=live), "archive_workstream": True}, "refused")]
        for kw, result in cases:
            with self.subTest(result=result):
                res, _gh = self._close(**kw)
                self.assertFalse(res["ok"], res)
                self.assertNotIn("worktree_cleanup", res)
                self.assertEqual(_rows("close_change")[-1]["result"], result)
                self.assertNotIn("worktree_cleanup", _rows("close_change")[-1]["evidence"])
        loc = self.home / "work" / "loc"
        loc.mkdir()
        self.co.git(loc, "init", "-q", "-b", "main")
        add_repo("local/loc", local_path=str(loc))
        res = close_pr("local-loc", 3)
        self.assertEqual((res["refused"], "worktree_cleanup" in res), (True, False))
        self.assertEqual((path.is_dir(), self.co.sha(), self.co.admin()), (True, sha, {"t_0a1b", "t_0e"}))

    def test_a_raising_cleanup_is_reported_and_never_flips_the_close(self):
        _seed([("t_imp21", "[implement] a", WS, "done", _pr(21))])
        with mock.patch("factonio.repos.close_archive.housekeep_branch", side_effect=RuntimeError("boom")), \
                mock.patch("factonio.repos._run_gh", FakeGh(live={"headRefName": BRANCH})):
            code, out, _err = _cli("close-change", REPO, "21", "--json")
        res = json.loads(out)
        self.assertEqual((code, res["ok"], res["closed"], res["archived_card_ids"]), (0, True, True, ["t_imp21"]))
        self.assertEqual(res["worktree_cleanup"],
                         _empty(errors=[{"worktree": None, "branch": None, "error": "RuntimeError: boom"}]))
        self.assertEqual(_rows("close_change")[-1]["evidence"]["worktree_cleanup"], res["worktree_cleanup"])


class TestGitLabCloseWorktreeCleanup(_CleanupBase):
    REPO_SPEC = "https://gitlab.com/grp/sub/app"

    def test_gitlab_close_releases_only_a_same_project_head(self):
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.foundation.ports import ChangeState, CloseChangeResult
        from factonio.repos import close_pr

        _seed([("t_gl3", "[implement] gl", WS, "done", {"repo": "grp/sub/app", "pr_number": 3})])
        path, sha = self.co.worktree()
        for cross in (True, None, False):
            live = ChangeState(forge="gitlab", change_id=3, state="closed", head_sha=sha, head_branch=BRANCH,
                               base_branch="main", is_cross_repository=cross)
            with self.subTest(cross=cross), \
                    mock.patch.object(GitLabForgeAdapter, "inspect_change", side_effect=[live]), \
                    mock.patch.object(GitLabForgeAdapter, "close_change", side_effect=[
                        CloseChangeResult(ok=True, change_id=3, closed=True, head_sha=sha)]), \
                    mock.patch("factonio.repos._run_gh", side_effect=AssertionError("gh")):
                res = close_pr("grp-sub-app", 3)
            self.assertTrue(res["ok"], res)
            out = res["worktree_cleanup"]
            self.co.assert_safe(self, out, self.home)
            self.assertEqual(out["branches_deleted"], [{"branch": BRANCH, "sha": sha}] if cross is False else [])
            self.assertEqual((path.exists(), bool(self.co.sha())), (cross is not False, cross is not False))
            self.assertEqual(_rows("close_change")[-1]["evidence"]["worktree_cleanup"], out)

    def test_gitlab_cleanup_uses_the_closed_readback_head_not_the_precheck_head(self):
        """Real adapter, faked ``glab`` only: an MR moved A -> B during close holds the local work at A; an
        unmoved one (the control) releases it."""
        from factonio.repos import close_pr

        _seed([("t_gl3", "[implement] gl", WS, "done", {"repo": "grp/sub/app", "pr_number": 3})])
        path, sha_a = self.co.worktree()
        for closed_sha in ("b" * 40, sha_a):
            mr = {"iid": 3, "state": "opened", "sha": sha_a, "source_branch": BRANCH, "target_branch": "main",
                  "source_project_id": 42, "target_project_id": 42}

            def glab(args: list[str], mr: dict[str, Any] = mr, closed_sha: str = closed_sha,
                     **_kw: Any) -> subprocess.CompletedProcess:
                method, endpoint = args[2], args[3]
                if method == "PUT":
                    mr.update(state="closed", sha=closed_sha)
                body = "[]" if endpoint.split("?")[0].endswith(("/discussions", "/pipelines")) else json.dumps(mr)
                return subprocess.CompletedProcess(args, 0, "{}" if endpoint.endswith("/approvals") else body, "")

            with self.subTest(moved=closed_sha != sha_a), \
                    mock.patch("factonio.adapters.forges.gitlab.run_glab", side_effect=glab), \
                    mock.patch("factonio.repos._run_gh", side_effect=AssertionError("gh")):
                res = close_pr("grp-sub-app", 3)
                self.assertEqual((res["ok"], res["closed"], res["state"], res["head_sha"]),
                                 (True, True, "CLOSED", closed_sha), res)
                out = res["worktree_cleanup"]
                self.co.assert_safe(self, out, self.home)
                released = closed_sha == sha_a
                self.assertEqual((bool(out["removed"]), out["branches_deleted"]),
                                 (released, [{"branch": BRANCH, "sha": sha_a}] if released else []))
                self.assertEqual((path.is_dir(), self.co.sha()), (not released, "" if released else sha_a))


class TestArchiveWorktreeCleanup(_CleanupBase):
    def test_sweep_releases_merged_or_finished_work_holds_local_only_and_retries_on_rerun(self):
        from factonio.repos import archive_workstream

        merged, merged_sha = self.co.worktree(".worktrees/t_0a", "acme/t_0a-x")
        self.co.git(self.co.path, "merge", "-q", "--ff-only", "acme/t_0a-x")
        closed, closed_sha = self.co.worktree(".worktrees/t_0b", "acme/t_0b-y")
        local, local_sha = self.co.worktree(".worktrees/t_0c", "acme/t_0c-z")
        _seed([("t_a", "[implement] a", WS, "done", _pr(21)), ("t_b", "[implement] b", WS, "blocked", _pr(22)),
               ("t_c", "[implement] c", WS, "archived", None), ("t_o", "[implement] o", OTHER_WS, "done", None)])
        for card, path, branch in (("t_a", merged, "acme/t_0a-x"), ("t_b", closed, "acme/t_0b-y"),
                                   ("t_c", local, "acme/t_0c-z"), ("t_o", local, "acme/t_0c-z")):
            _workspace(card, path, branch)
        gh = FakeGh(listed=[{"number": 22, "state": "CLOSED", "headRefName": "acme/t_0b-y", "headRefOid": closed_sha,
                             "isCrossRepository": False, "url": "u"}])
        with mock.patch("factonio.repos._run_gh", gh):
            res = archive_workstream(WS)
        self.assertEqual((res["ok"], res["archived"], res["archived_card_ids"]), (True, True, ["t_a", "t_b"]), res)
        out = res["worktree_cleanup"]
        self.co.assert_safe(self, out, self.home)
        unmerged = "not merged into base and no merged/closed Change"
        self.assertEqual(out, _empty(
            removed=[{"worktree": ".worktrees/t_0a", "branch": "acme/t_0a-x"},
                     {"worktree": ".worktrees/t_0b", "branch": "acme/t_0b-y"}],
            branches_deleted=[{"branch": "acme/t_0a-x", "sha": merged_sha}, {"branch": "acme/t_0b-y", "sha": closed_sha}],
            pruned_metadata=[{"worktree": DEAD, "admin": "t_0e"}],
            held=[{"worktree": ".worktrees/t_0c", "branch": "acme/t_0c-z", "reason": unmerged},
                  {"worktree": None, "branch": "acme/t_0c-z", "reason": unmerged}]))
        self.assertEqual((merged.exists(), closed.exists(), local.is_dir(), self.co.sha("acme/t_0c-z")),
                         (False, False, True, local_sha))
        (row,) = _rows("archive_workstream")
        self.assertEqual(row["evidence"]["worktree_cleanup"], out)
        self.co.git(self.co.path, "merge", "-q", "--no-edit", "acme/t_0c-z")  # the held work lands later
        with mock.patch("factonio.repos._run_gh", gh):
            rerun = archive_workstream(WS)
            self.assertEqual((rerun["ok"], rerun["already_archived"]), (True, True))
            self.assertEqual(rerun["worktree_cleanup"], _empty(
                removed=[{"worktree": ".worktrees/t_0c", "branch": "acme/t_0c-z"}],
                branches_deleted=[{"branch": "acme/t_0c-z", "sha": local_sha}]))
            self.assertEqual(archive_workstream(WS)["worktree_cleanup"], _empty())
        self.assertEqual((len(_rows("archive_workstream")), local.exists(), self.co.admin()), (1, False, set()))
        self.co.assert_safe(self, rerun["worktree_cleanup"], self.home)

    def test_unresolvable_repo_or_missing_checkout_is_one_error_and_archive_still_succeeds(self):
        import shutil

        from factonio.repos import archive_workstream

        _seed([("t_a", "[implement] a", WS, "done", None), ("t_b", "[implement] b", OTHER_WS, "done", _pr(21))])
        res = archive_workstream(WS)
        self.assertEqual((res["ok"], res["archived"], res["repo"]), (True, True, None))
        self.assertEqual(res["worktree_cleanup"], _empty(errors=[{
            "worktree": None, "branch": None, "error": "the workstream's repository is unresolvable or not registered"}]))
        shutil.rmtree(self.co.path)
        res = archive_workstream(OTHER_WS)
        self.assertEqual((res["ok"], res["archived"], len(res["worktree_cleanup"]["errors"])), (True, True, 1), res)
        self.assertIn("checkout is missing", res["worktree_cleanup"]["errors"][0]["error"])
        self.assertEqual(_rows("archive_workstream")[-1]["evidence"]["worktree_cleanup"], res["worktree_cleanup"])

    def test_a_raising_sweep_is_reported_and_never_flips_the_archive(self):
        _seed([("t_a", "[implement] a", WS, "done", _pr(21))])
        with mock.patch("factonio.repos.close_archive.sweep_archived_cards", side_effect=RuntimeError("boom")):
            code, out, _err = _cli("archive", WS, "--json")
        res = json.loads(out)
        self.assertEqual((code, res["ok"], res["archived"], res["archived_card_ids"]), (0, True, True, ["t_a"]))
        self.assertEqual(res["worktree_cleanup"]["errors"],
                         [{"worktree": None, "branch": None, "error": "RuntimeError: boom"}])
        self.assertEqual(_rows("archive_workstream")[-1]["evidence"]["worktree_cleanup"], res["worktree_cleanup"])

    def test_refused_archive_carries_no_worktree_cleanup(self):
        from factonio.repos import archive_workstream

        _seed([("t_a", "[implement] a", WS, "done", _pr(21)), ("t_r", "[implement] r", WS, "running", None)])
        res = archive_workstream(WS)
        self.assertEqual((res["refused"], "worktree_cleanup" in res), (True, False))
        self.assertNotIn("worktree_cleanup", _rows("archive_workstream")[-1]["evidence"])


class TestOrchestratorGuardrail(unittest.TestCase):
    def test_skill_forbids_raw_gh_pr_close_and_reference_has_full_syntax(self):
        skill = (PLUGIN_ROOT / "skills" / "orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        ref = (PLUGIN_ROOT / "skills" / "orchestrator" / "references" / "workflow-reference.md").read_text(encoding="utf-8")
        for needle in ("never raw `gh pr close`", "hermes factonio close-change", "hermes factonio archive <workstream>"):
            self.assertIn(needle, skill)
        for needle in ("--reason superseded|abandoned", "--superseded-by <N>", "--delete-branch", "--archive-workstream",
                       "hermes factonio archive <workstream> [--repo <repo>] [--why"):
            self.assertIn(needle, ref)

    def test_no_new_llm_tool(self):
        plugin_yaml = (PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8")
        tools = (PLUGIN_ROOT / "src/factonio/entrypoints/agent_tools.py").read_text(encoding="utf-8")
        for name in ("factonio_close_pr", "factonio_archive"):
            self.assertNotIn(name, plugin_yaml)
            self.assertNotIn(name, tools)


if __name__ == "__main__":
    unittest.main()
