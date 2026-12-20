"""Unit `archive-card-admission`: once every worker Card of a Workstream is archived, every Card-creating path refuses
with an archived reason before any side effect (no Card, no Trail row, no Mechanical Verification, no Arena fan-out),
an unreadable board stays ``state_unknown``, and a refusal only advertises an override its entry point honours."""

from __future__ import annotations

import contextlib
import sqlite3
import sys
import unittest
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.vocabulary import workstream_archived  # noqa: E402
from tests import test_findings_ledger as ledger  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.test_retry_limit import (_amend, _cards, _db, _define_card, _open_non_code, _rows, _spawn,  # noqa: E402
                                   at_limit)
from tests.test_workstream_pause import PANEL, WS, _board, _create, _open_holds  # noqa: E402
from tests.test_workstream_pause_gate import _started  # noqa: E402
from tests.test_workstream_pause_stores import _cli, _tool  # noqa: E402

OTHER = "acme-svc-other"


def _w(cid: str, status: str, *, ws: str = WS, assignee: str = "factonio") -> dict[str, Any]:
    return {"id": cid, "status": status, "workstream": ws, "assignee": assignee}


def _snapshot() -> tuple[list[tuple[str, str]], list[str]]:
    """Every Card (id, status) on the board and every Decision Trail row id: what a refusal must leave unchanged."""
    from factonio import trail

    with _board() as conn:
        cards = [(str(r[0]), str(r[1])) for r in conn.execute("SELECT id, status FROM tasks ORDER BY id")]
    return cards, sorted(str(r["id"]) for r in trail.query_decisions(limit=5000))


def _archive_all(ws: str = ledger.WS) -> None:
    """Archive every Card of ``ws`` straight on the board: the current state, with no archive receipt in the Trail."""
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("UPDATE tasks SET status = 'archived' WHERE tenant = ?", (ws,))


class TestArchivedPredicate(unittest.TestCase):
    """The one archive rule (`workstream_archived`), shared by admission and `plan_workstream_archive`."""

    def test_only_a_nonempty_all_archived_set_of_worker_cards_is_archived(self):
        from factonio.repos.close_archive import plan_workstream_archive

        cases = {
            "no cards": ([], False),
            "all archived": ([_w("a", "archived"), _w("b", "archived")], True),
            "mixed": ([_w("a", "archived"), _w("b", "todo")], False),
            "done is not archived": ([_w("a", "done")], False),
            "unassigned hold only": ([_w("h", "archived", assignee="")], False),
            "other assignee only": ([_w("x", "archived", assignee="someone")], False),
            "hold left open": ([_w("a", "archived"), _w("h", "blocked", assignee="")], True),
            "other workstream": ([_w("a", "archived", ws=OTHER)], False),
            "other workstream live": ([_w("a", "archived"), _w("b", "todo", ws=OTHER)], True),
            "no id": ([{**_w("a", "archived"), "id": ""}], False),
            "padded workstream": ([_w("a", "archived", ws=f" {WS} ")], True),
            "non-string workstream": ([{**_w("a", "archived"), "workstream": None}], False),
        }
        for name, (tasks, expected) in cases.items():
            with self.subTest(name):
                self.assertIs(workstream_archived(WS, tasks), expected)
                self.assertIs(plan_workstream_archive(WS, tasks)["already_archived"], expected)

    def test_an_unreadable_board_is_state_unknown_never_not_archived(self):
        from factonio.foundation.store_kanban import CardStateUnknown
        from factonio.orchestrator.pause_owner import archived

        conn = sqlite3.connect(":memory:")
        conn.close()
        with self.assertRaises(CardStateUnknown) as caught:
            archived(conn, WS)
        self.assertEqual((caught.exception.blocked_by, caught.exception.workstream), ("state_unknown", WS))


class TestArchivedWorkstreamRefusesEverySurface(unittest.TestCase):
    """CLI and agent tools: Build (with and without the closed override, repeated), Design (and Design off), Verify
    (full and Mechanical-only), Arena candidates and deferred judge, pause and resume refuse with zero writes."""

    def assert_refused(self, res: dict[str, Any], before: Any, cli: bool) -> None:
        self.assertIs(res["ok"], False, res)
        self.assertIn("archived", res["error"].lower())
        self.assertNotIn("allow_closed_workstream", res["error"])
        self.assertNotEqual(res.get("blocked_by"), "state_unknown", res)
        if cli:
            self.assertEqual(res["rc"], 1, res)
        self.assertEqual(_snapshot(), before)

    @contextlib.contextmanager
    def _archived(self) -> Iterator[dict[str, Any]]:
        from factonio.orchestrator.guards import workstream_closure_status

        with _started() as ctx:
            spawned = _tool("spawn_arena", repo=ctx["slug"], workstream=WS, request="r", candidate_models=PANEL,
                            auto_judge=False)
            self.assertTrue(spawned["ok"], spawned)
            closure = {k: workstream_closure_status(WS)[k] for k in ("closed", "reason")}
            archived = _cli("archive", WS)
            self.assertEqual((archived["rc"], archived["ok"]), (0, True), archived)
            self.assertIn(ctx["queued"], archived["archived_card_ids"])
            self.assertEqual({k: workstream_closure_status(WS)[k] for k in ("closed", "reason")}, closure)
            yield {**ctx, "arena_id": spawned["arena_id"]}

    def test_every_card_creating_surface_refuses_before_any_side_effect(self):
        from factonio import orchestrator as O

        with self._archived() as ctx:
            slug, verify = ctx["slug"], ("verify", ctx["slug"], "--workstream", WS, "--branch", "feat", "--head-sha",
                                         ctx["head"])
            surfaces = {
                "spawn_build": (False, lambda: _tool("spawn_build", repo=slug, workstream=WS, title="t", body="b")),
                "spawn_build override": (False, lambda: _tool("spawn_build", repo=slug, workstream=WS, title="t",
                                                              body="b", allow_closed_workstream=True)),
                "spawn_build replay key": (False, lambda: _tool("spawn_build", repo=slug, workstream=WS, title="t",
                                                                body="b", idempotency_key="again-1")),
                "spawn_design": (False, lambda: _tool("spawn_design", repo=slug, workstream=WS, provider="hermes",
                                                      allow_closed_workstream=True)),
                "design off": (False, lambda: _tool("spawn_design", repo=slug, workstream=WS, provider="off")),
                "verify": (True, lambda: _cli(*verify)),
                "verify mechanical-only": (True, lambda: _cli(*verify, "--mechanical-only")),
                "arena": (False, lambda: _tool("spawn_arena", repo=slug, workstream=WS, request="r",
                                               candidate_models=PANEL, auto_judge=False)),
                "arena judge": (False, lambda: _tool("evaluate_arena", workstream=WS, spawn_judge=True)),
                "pause": (True, lambda: _cli("pause", WS)),
                "resume": (True, lambda: _cli("resume", WS)),
            }
            before = _snapshot()
            for name, (cli, run) in surfaces.items():
                for attempt in (1, 2):  # repetition never reopens it
                    with self.subTest(surface=name, attempt=attempt), \
                            mock.patch.object(O, "run_mechanical_verify", wraps=O.run_mechanical_verify) as mv:
                        self.assert_refused(run(), before, cli)
                        mv.assert_not_called()
            status = _cli("status", "--workstream", WS)
            self.assertEqual(status["rc"], 0, status)
            self.assertTrue(_tool("evaluate_arena", workstream=WS)["ok"])  # reading stays allowed
            self.assertEqual(_snapshot(), before)

    def test_pause_then_archive_then_resume_creates_no_hold_and_records_nothing(self):
        from factonio.orchestrator import pause_actions as A

        with _started() as ctx:
            self.assertTrue(A.pause_workstream(WS)["ok"])
            self.assertEqual(len(_open_holds()), 1)
            archived = _cli("archive", WS)
            self.assertEqual((archived["rc"], archived["ok"]), (0, True), archived)
            self.assertEqual(_open_holds(), [])
            before = _snapshot()
            for name, run in (("resume", lambda: _cli("resume", WS)), ("pause", lambda: _cli("pause", WS)),
                              ("build", lambda: _tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t",
                                                      body="b"))):
                with self.subTest(name):
                    self.assert_refused(run(), before, name != "build")
            self.assertEqual(_open_holds(), [])

    def test_a_partial_archive_and_other_workstreams_keep_normal_admission(self):
        from hermes_cli import kanban_db as kb

        with _started() as ctx:
            with _board() as conn:
                live = _create(conn, "[define] still live", skill="factonio:define")
                kb.archive_task(conn, ctx["queued"])
                _create(conn, "[define] other", ws=OTHER, skill="factonio:define")
            res = _tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t", body="b")
            self.assertTrue(res["ok"], res)
            with _board() as conn:
                for card in (live, res["task_id"]):
                    kb.archive_task(conn, card)
            refused = _tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t", body="b")
            self.assertIn("archived", refused["error"])
            other = _tool("spawn_build", repo=ctx["slug"], workstream=OTHER, title="t", body="b")
            self.assertTrue(other["ok"], other)


class TestArchiveWinsAndClosureAdviceIsTruthful(unittest.TestCase):
    """Retry and amendment entry points: archive precedes the Retry limit, the assessment, the amendment ledger and
    ordinary closure; ordinary closure advertises ``allow_closed_workstream`` only where it is honoured."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        ledger._register(stack.enter_context(isolated_hermes_home(stores=True)), max_retries=1)
        self.tools = _tools()

    def _closed(self) -> Any:
        return mock.patch("factonio.orchestrator.guards.facade", **{
            "return_value._closure_snapshot.side_effect": lambda ws, board, trail_db: (
                {"ok": True, "closed": True, "reason": "marked_done"}, *self._tasks_runs(ws, board))})

    @staticmethod
    def _tasks_runs(ws: str, board: Any) -> tuple[Any, Any]:
        from factonio.foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path

        return query_workstream_cards(resolve_kanban_db_path(board), workstream=ws)[1:]

    def assert_archived(self, out: dict[str, Any], before: Any) -> None:
        self.assertIs(out["ok"], False, out)
        self.assertIn("archived", out["error"])
        self.assertNotIn("allow_closed_workstream", out["error"])
        self.assertNotIn("retry_limit", out)
        self.assertEqual(_snapshot(), before)

    def test_a_build_at_the_retry_limit_spawns_no_assessment(self):
        at_limit()
        _archive_all()
        before = _snapshot()
        for extra in ({}, {"allow_closed_workstream": True}):
            with self.subTest(**extra):
                self.assert_archived(_spawn(self.tools, **extra), before)
        self.assertEqual((_rows("spawn_assessment"), _rows("spawn_build")), ([], []))

    def test_an_eligible_scenario_fix_amendment_is_refused_without_advice(self):
        at_limit()
        ledger._seed([_define_card()], {})
        _open_non_code("u1", build=True)
        _archive_all()
        before = _snapshot()
        for extra in ({}, {"allow_closed_workstream": True}, {"idempotency_key": "fix-1"}):
            with self.subTest(**extra):
                self.assert_archived(_amend(self.tools, "scenario_fix", **extra), before)
        self.assertEqual(_rows("spawn_amendment"), [])

    def test_archive_wins_over_ordinary_closure_and_its_override(self):
        at_limit()
        _archive_all()
        before = _snapshot()
        with self._closed():
            self.assert_archived(_spawn(self.tools, allow_closed_workstream=True), before)
        self.assertEqual(_rows("spawn_build"), [])

    def test_ordinary_closure_advertises_only_honoured_overrides(self):
        _open_non_code("u1", build=True)
        before = set(_cards())
        with self._closed():
            for extra in ({}, {"allow_closed_workstream": True}):
                with self.subTest(**extra):
                    amend = _amend(self.tools, "scenario_fix", **extra)
                    self.assertIs(amend["ok"], False, amend)
                    self.assertIn("is closed (marked_done)", amend["error"])
                    self.assertNotIn("allow_closed_workstream", amend["error"])
            self.assertEqual((set(_cards()), _rows("spawn_amendment")), (before, []))
            build = _call_tool(self.tools, "factonio_spawn_build", repo=ledger.REPO, workstream=ledger.WS, title="t",
                               body="b", unit="u2")
            self.assertIn("pass allow_closed_workstream=True", build["error"])
            build = _call_tool(self.tools, "factonio_spawn_build", repo=ledger.REPO, workstream=ledger.WS, title="t",
                               body="b", unit="u2", allow_closed_workstream=True)
        self.assertIs(build["ok"], True, build)
        self.assertEqual([r["evidence"].get("closed_workstream_override") for r in _rows("spawn_build")], [True])


if __name__ == "__main__":
    unittest.main()
