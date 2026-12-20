"""Unit `retry-limit-assessment` shells split from `tests.test_retry_limit`: Define amendment spawning (Unit
`define-amendments`) and advisory-only routing through real spawns on an isolated board."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sqlite3
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, retry_assessment as ra  # noqa: E402
from tests import test_retry_limit as trl  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _run_cli, _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    ACCEPTANCE, DIAGNOSIS, LINKED, SPEC, _cards, _complete, _db, _full_fix, _rows, _spawn, _worker_tools,
    amendment_card, at_limit, repeat_board, supersede,
)


def _define_card() -> dict[str, Any]:
    """The Workstream's original `feature` Define Card, with the outputs an amendment amends."""
    from factonio.config.config import acceptance_file_path, holdout_dir_path, spec_file_path

    spec_file_path(WS).write_text(SPEC, encoding="utf-8")
    acceptance_file_path(WS).write_text(ACCEPTANCE, encoding="utf-8")
    (holdout_dir_path(WS) / "s1.md").write_text("Given a user, when greeted, then hello.\n", encoding="utf-8")
    return {"id": "t_def", "title": "[define] Greet", "status": "done", "workstream": WS, "created_at": 50,
            "skills": json.dumps(["factonio:define"]), "body": "## Factonio Define Card\n- Mode: `feature`\n\n## R\nx\n"}


def _decided(tools: dict[str, Any], choice: str) -> str:
    """A Unit `u1` at its limit, its done assessment and the owner's ``choice`` on it: the decision id."""
    at_limit()
    _seed([_define_card()], {})
    assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
    meta = _full_fix(assess_id) if choice == "complete_fix" else {"outcome": choice, "why": "w", "recommendation": "r"}
    _complete(assess_id, meta)
    code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", assess_id,
                         "--choice", choice, "--why", "owner says", "--confirm", "--json")
    assert code == 0, out
    return str(json.loads(out)["decision_id"])


def _amend(tools: dict[str, Any], reason: str, **extra: Any) -> dict[str, Any]:
    return _call_tool(tools, "factonio_spawn_amendment", **{"repo": REPO, "workstream": WS, "unit": "u1",
                                                            "reason": reason, "brief": "Use approach B", **extra})


def _open_non_code(unit: str, *, build: bool = False) -> None:
    """An open ``scenario`` finding in ``unit``'s ledger (with its own Build Card when ``build``)."""
    tasks, runs = [], {}
    if build:
        tasks.append(card(f"t_b_{unit}", "build", 5, unit=unit))
        runs[f"t_b_{unit}"] = [run(pr_number=8, repo=REPO, head_sha=SHA1)]
    beh = card(f"t_beh_{unit}", "behavior", 6, unit=unit)
    beh["parents"] = (f"t_b_{unit}",) if build else ("t_b2",)
    finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o", "expected": "e"}
    runs[beh["id"]] = [run("inconclusive", [finding], head_sha=SHA1 if build else SHA2)]
    _seed([*tasks, beh], runs)


def _approve(card_id: str, *extra: str) -> tuple[int, str]:
    unit = extra or ("--unit", "u1")
    return _run_cli("retry-decision", REPO, "--workstream", WS, *unit, "--approve-promise", card_id, "--why", "ok",
                    "--confirm", "--json")


def _handoff_directive(card_id: str) -> Optional[dict[str, Any]]:
    from factonio.entrypoints import agent_tools
    from factonio.orchestrator import define_guardrails as dg

    dg.clear_define_card_cache()
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
        return agent_tools.completion_directive(None, "kanban_complete", {"summary": "amended"})


class TestAmendmentSpawning(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        _register(stack.enter_context(isolated_hermes_home(stores=True)), max_retries=1)
        self.tools = _tools()

    def assert_nothing_created(self, out: dict[str, Any], needle: str, before: set[str]) -> None:
        self.assertIs(out["ok"], False, out)
        self.assertIn(needle, out["error"])
        self.assertEqual(set(_cards()), before)
        self.assertEqual(_rows("spawn_amendment"), [])

    def test_decision_reasons_are_refused_without_a_decision(self):
        at_limit()
        _seed([_define_card()], {})
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "to be different_approach, not none", before)
        self.assert_nothing_created(_amend(self.tools, "spec_conflict"), "not none", before)

    def test_complete_fix_refuses_an_approach_amendment(self):
        _decided(self.tools, "complete_fix")
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "different_approach, not complete_fix", before)

    def test_different_approach_spawns_one_stamped_card_and_replays_it(self):
        decision_id = _decided(self.tools, "different_approach")
        before = set(_cards())
        first = _amend(self.tools, "approach")
        self.assertEqual({k: first[k] for k in ("ok", "reason", "decision_id", "unit", "replayed")},
                         {"ok": True, "reason": "approach", "decision_id": decision_id, "unit": "u1", "replayed": False})
        again = _amend(self.tools, "approach")
        self.assertEqual((again["task_id"], again["replayed"]), (first["task_id"], True))
        self.assertEqual(set(_cards()) - before, {first["task_id"]})
        row = _cards()[first["task_id"]]
        self.assertTrue(row["title"].startswith("[define] [amend] u1: approach"))
        self.assertEqual((json.loads(row["skills"]), row["workspace_kind"]), (["factonio:define"], "dir"))
        self.assertEqual((ra.parse_amendment_stamp(row["body"]), ra.parse_promise_digest(row["body"]),
                          ra.parse_amendment_reason(row["body"])), (decision_id, ra.promise_digest(SPEC), "approach"))
        for needle in ("- Unit: `u1`", "- Mode: `feature`", f"- Current Change: `{REPO}#7`", "## Brief\nUse approach B",
                       "## Findings Ledger", "- Outcome: `different_approach`", "Owner's why: owner says"):
            self.assertIn(needle, row["body"])
        trail = _rows("spawn_amendment")
        self.assertEqual(len(trail), 1)
        self.assertEqual(trail[0]["evidence"]["idempotency_key"], ra.amendment_idempotency_key(WS, "u1", decision_id))
        self.assert_handoff_keeps_the_promise(first["task_id"])
        self.assert_builds_continue_under_the_decision(first["task_id"], decision_id)

    def assert_handoff_keeps_the_promise(self, card_id: str) -> None:
        from factonio.config.config import holdout_dir_path, spec_file_path
        from factonio.entrypoints import agent_tools
        from factonio.orchestrator import define_guardrails as dg

        def complete() -> Optional[dict[str, Any]]:
            dg.clear_define_card_cache()
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
                return agent_tools.completion_directive(None, "kanban_complete", {"summary": "amended"})

        spec_file_path(WS).write_text(SPEC.replace("plan A", "plan B"), encoding="utf-8")
        (holdout_dir_path(WS) / "s2.md").write_text("Given approach B, then hello.\n", encoding="utf-8")
        self.assertIsNone(complete())
        spec_file_path(WS).write_text(SPEC.replace("- [ ] greets", "- [ ] greets twice"), encoding="utf-8")
        out = complete() or {}
        self.assertEqual(out.get("action"), "block", out)
        self.assertIn("- promise_changed: ", out["message"])
        self.assertIn('kind "needs_input"', out["message"])
        spec_file_path(WS).write_text(SPEC, encoding="utf-8")

    def assert_builds_continue_under_the_decision(self, card_id: str, decision_id: str) -> None:
        waiting = _spawn(self.tools)
        self.assertEqual(waiting["retry_limit"]["awaiting"], "amendment")
        self.assertIn("`factonio_spawn_amendment`", waiting["error"])
        _complete(card_id, {"phase": "define", "planned_units": 1})
        for _ in range(2):  # max_retries + 1 Builds under the decision
            built = _spawn(self.tools)
            self.assertIs(built["ok"], True, built)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[built["task_id"]]["body"]), decision_id)
        spent = _spawn(self.tools)
        self.assertEqual((spent["ok"], spent["retry_limit"]["decision_id"]), (False, decision_id))

    def test_spec_conflict_carries_no_digest_and_is_idempotent_per_decision(self):
        decision_id = _decided(self.tools, "spec_conflict")
        first = _amend(self.tools, "spec_conflict")
        self.assertIs(first["ok"], True, first)
        self.assertIsNone(first["promise_digest"])
        body = _cards()[first["task_id"]]["body"]
        self.assertEqual((ra.parse_amendment_stamp(body), ra.parse_promise_digest(body)), (decision_id, None))
        self.assertIn("The owner approved a change to the promised behaviour", body)
        self.assertEqual(_amend(self.tools, "spec_conflict")["task_id"], first["task_id"])
        self.assertIn("different_approach, not spec_conflict", _amend(self.tools, "approach")["error"])

    def test_scenario_fix_needs_an_open_non_code_finding(self):
        at_limit()
        _seed([_define_card()], {})
        before = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "scenario_fix"), "open non-code", before)
        beh = card("t_beh", "behavior", 4)
        beh["parents"] = ("t_b2",)
        finding = {"rule": "r", "kind": "scenario", "severity": "blocking", "input": "i", "observed": "o",
                   "expected": "e"}
        _seed([beh], {"t_beh": [run("inconclusive", [finding], head_sha=SHA2)]})
        out = _amend(self.tools, "scenario_fix", idempotency_key="fix-1")
        self.assertIs(out["ok"], True, out)
        body = _cards()[out["task_id"]]["body"]
        self.assertEqual((ra.parse_amendment_stamp(body), ra.parse_promise_digest(body), out["decision_id"]),
                         (None, ra.promise_digest(SPEC), None))
        self.assertIn("`t_beh#1` (lane `behavior`", body)
        self.assertEqual(_amend(self.tools, "scenario_fix", idempotency_key="fix-1")["task_id"], out["task_id"])
        self.assertNotEqual(_amend(self.tools, "scenario_fix")["task_id"], out["task_id"])

    def test_an_owner_promise_approval_lets_exactly_that_card_hand_off_a_changed_promise(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator.retry_limit import record_promise_approval

        _decided(self.tools, "different_approach")
        card_id = _amend(self.tools, "approach")["task_id"]
        _open_non_code("u1")
        other = _amend(self.tools, "scenario_fix", idempotency_key="other")["task_id"]
        changed = SPEC.replace("- [ ] greets", "- [ ] greets twice")
        spec_file_path(WS).write_text(changed, encoding="utf-8")
        self.assertIn("--approve-promise", (_handoff_directive(card_id) or {}).get("message", ""))
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
            with self.assertRaises(PermissionError):
                record_promise_approval(REPO, WS, "u1", card_id, "ok", actor="worker")
            self.assertEqual(_approve(card_id)[0], 1)
        self.assertIn("reserved", json.dumps(_call_tool(self.tools, "factonio_log_decision", decision="promise_approval",
                                                         why="w", workstream=WS, card_id=card_id)))
        self.assertEqual(_rows("promise_approval"), [])
        self.assertEqual(_approve(card_id, "--unit", "u2")[0], 1)  # bound to the Card's own Unit
        code, out = _approve(card_id)
        self.assertEqual(code, 0, out)
        row = _rows("promise_approval")[0]
        self.assertEqual((row["card_id"], row["actor"], row["evidence"]["promise_digest"]),
                         (card_id, "cli", ra.promise_digest(SPEC)))
        self.assertIsNone(_handoff_directive(card_id))
        self.assertIn("- promise_changed: ", (_handoff_directive(other) or {}).get("message", ""))
        self.assertIn("decided once", _approve(card_id)[1])
        self.assertEqual(len(_rows("promise_approval")), 1)

    def test_a_promise_approval_works_for_a_scenario_fix_without_an_assessment(self):
        from factonio.config.config import spec_file_path

        at_limit()
        _seed([_define_card()], {})
        _open_non_code("u1")
        card_id = _amend(self.tools, "scenario_fix")["task_id"]
        spec_file_path(WS).write_text(SPEC.replace("- no wave", "- no bow"), encoding="utf-8")
        self.assertIn("- promise_changed: ", (_handoff_directive(card_id) or {}).get("message", ""))
        self.assertEqual(_approve(card_id)[0], 0)
        self.assertIsNone(_handoff_directive(card_id))

    def test_only_a_digest_stamped_amendment_card_can_get_a_promise_approval(self):
        decision_id = _decided(self.tools, "spec_conflict")
        conflict = _amend(self.tools, "spec_conflict")["task_id"]
        assess_id = next(c for c, r in _cards().items() if r["title"].startswith("[assess]"))
        for target in (conflict, assess_id, "t_def", "t_missing"):
            with self.subTest(target=target):
                code, out = _approve(target)
                self.assertEqual(code, 1, out)
        _seed([amendment_card(decision_id, "approach", cid="t_forged", unit="u1", workstream="other-ws")], {})
        self.assertIn("Workstream 'other-ws'", _approve("t_forged")[1])
        self.assertEqual(_rows("promise_approval"), [])

    def test_the_same_scenario_fix_key_in_two_units_yields_two_cards(self):
        _seed([_define_card()], {})
        for unit in ("u2", "u3"):
            _open_non_code(unit, build=True)
        first = {u: _amend(self.tools, "scenario_fix", unit=u, idempotency_key="shared")["task_id"] for u in ("u2", "u3")}
        self.assertNotEqual(first["u2"], first["u3"])
        for unit in ("u3", "u2"):
            again = _amend(self.tools, "scenario_fix", unit=unit, idempotency_key="shared")
            self.assertEqual((again["task_id"], again["replayed"], again["unit"]), (first[unit], True, unit))
            self.assertEqual(ra.amendment_binding_failures(_cards()[first[unit]] | {"skills": json.dumps(
                ["factonio:define"])}, workstream=WS, unit=unit, reason="scenario_fix", decision_id=None), [])
        self.assertEqual(len(_rows("spawn_amendment")), 2)

    def test_a_replay_key_naming_another_units_card_is_refused(self):
        _seed([_define_card()], {})
        _open_non_code("u2", build=True)
        stolen = ra.amendment_idempotency_key(WS, "u2", None, "k")
        with contextlib.closing(_db()) as conn, conn:  # a Card of u1 that holds u2's key: never returned for u2
            conn.execute("INSERT INTO tasks (id, title, body, status, skills, tenant, idempotency_key, created_at) "
                         "SELECT 't_u1am', title, body, 'todo', skills, tenant, ?, 99 FROM tasks WHERE id = 't_def'",
                         (stolen,))
        before = set(_cards())
        out = _amend(self.tools, "scenario_fix", unit="u2", idempotency_key="k")
        self.assert_nothing_created(out, "not this amendment", before)

    def test_bad_arguments_a_paused_or_closed_workstream_create_nothing(self):
        from factonio import trail
        from factonio.orchestrator.pause_actions import pause_workstream

        _decided(self.tools, "different_approach")
        before = set(_cards())
        for bad, needle in (({"reason": "rewrite"}, "reason must be exactly one of"), ({"brief": " "}, "non-blank"),
                            ({"brief": "a\x00b"}, "NUL"), ({"unit": "Bad Unit"}, "unit"),
                            ({"idempotency_key": "k"}, "applies only to scenario_fix"),
                            ({"repo": "nope/nope"}, "not registered")):
            with self.subTest(bad=bad):
                args = {"repo": REPO, "workstream": WS, "unit": "u1", "reason": "approach", "brief": "b", **bad}
                self.assert_nothing_created(_call_tool(self.tools, "factonio_spawn_amendment", **args), needle, before)
        with mock.patch("factonio.orchestrator.guards.facade") as fac:
            fac.return_value._closure_snapshot.return_value = ({"ok": True, "closed": True, "reason": "done"}, [], {})
            self.assert_nothing_created(_amend(self.tools, "approach"), "is closed", before)
        trail.log_decision("start_workstream", workstream=WS, phase="define", result="spawned")
        self.assertIs(pause_workstream(WS, why="hold")["ok"], True)
        paused = set(_cards())
        self.assert_nothing_created(_amend(self.tools, "approach"), "pause", paused)
        self.assertIn("factonio_spawn_amendment", self.tools)
        self.assertNotIn("factonio_spawn_amendment", _worker_tools())


ADVICE = {"rule": "advice", "kind": "code", "severity": "non-blocking", "issue": "could be tidier"}


def advisory_board(lane: Optional[str], newest: Optional[dict[str, Optional[list[dict[str, Any]]]]] = None) -> None:
    """Two verified Builds of ``u1``; the first round's ``lane`` Verdict passed recording one advisory (``None``: no
    advisory), every later one passed with no finding unless ``newest`` replaces its runs (``None``: no such Card)."""
    tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_h1", "behavior", 2),
             card("t_b2", "build", 3), card("t_c2", "code", 4), card("t_h2", "behavior", 5)]
    runs: dict[str, Optional[list[dict[str, Any]]]] = {
        "t_b1": [run(head_sha=SHA1)], "t_b2": [run(head_sha=SHA2)], "t_c2": [run("pass", [])],
        "t_h2": [run("pass", [])], **(newest or {}),
        "t_c1": [run("pass", [ADVICE] if lane == "code" else [])],
        "t_h1": [run("pass", [ADVICE] if lane == "behavior" else [])]}
    _seed([t for t in tasks if runs[t["id"]] is not None], {k: v for k, v in runs.items() if v is not None})


def _persisted() -> tuple[set[str], int, int]:
    """The board's Card ids and the Trail's Build and assessment spawn receipts."""
    return set(_cards()), len(_rows("spawn_build")), len(_rows("spawn_assessment"))


def _mechanical_failure(build_id: str = "t_b2") -> str:
    from factonio import trail

    trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id=build_id,
                       evidence={"status": "fail", "public_errors": ["ruff failed"], "unit": "u1"})
    return next(r["id"] for r in _rows("mechanical_verify"))


class TestAdvisoryOnlyRouting(unittest.TestCase):
    """Real spawns on an isolated board: an open advisory alone creates no Build, assessment or Trail receipt below
    or at the limit, in either built-in lane; every independent reason still routes as before."""

    def assert_refused(self, tools: dict[str, Any], advisory_id: str) -> None:
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        before = _persisted()
        with self.assertRaisesRegex(ValueError, f"only open advisories {advisory_id} remain and no repair is owed"
                                    ) as caught:
            spawn_build_card(REPO, WS, "Again", "Only advice is open", unit="u1")
        self.assertNotIsInstance(caught.exception, RetryLimitReached)
        out = _spawn(tools)
        self.assertEqual((out["ok"], "retry_limit" in out), (False, False), out)
        self.assertIn("never spends a Retry or starts an assessment", out["error"])
        self.assertEqual(_persisted(), before)

    def test_an_open_advisory_alone_spawns_nothing_in_either_lane_below_or_at_the_limit(self):
        tools = _tools()
        for lane, advisory_id in (("code", "t_c1#1"), ("behavior", "t_h1#1")):
            for limit in (3, 1):
                with self.subTest(lane=lane, limit=limit), isolated_hermes_home() as home:
                    _register(home, max_retries=limit)
                    advisory_board(lane)
                    self.assert_refused(tools, advisory_id)
                    self.assertEqual(_persisted(), ({"t_b1", "t_c1", "t_h1", "t_b2", "t_c2", "t_h2"}, 0, 0))

    def test_independent_reasons_still_route_to_a_build_or_the_one_assessment(self):
        tools = _tools()
        for limit in (3, 1):
            with self.subTest(limit=limit), isolated_hermes_home() as home:
                _register(home, max_retries=limit)
                advisory_board("code")
                receipt = _mechanical_failure()
                out = _spawn(tools)
                card_id = out["task_id"] if limit == 3 else out["retry_limit"]["assessment_task_id"]
                body = _cards()[card_id]["body"]
                self.assertEqual(ra.ledger_open_code_ids(body), [f"{receipt}#1"])
                self.assertIn("`t_c1#1`", body.split(f"### {fl.GROUP_OPEN_ADVISORY}", 1)[1])
                self.assertEqual(_persisted()[1:], (1, 0) if limit == 3 else (0, 1))
        cases = {"clean ledger": (None, None),
                 "blocking code": ("code", {"t_c2": [run("reject", [{"rule": "r", "kind": "code", "issue": "x"}])]}),
                 "legacy reject without a finding": ("code", {"t_c2": [run("reject", [])]}),
                 "newest Build unverified": ("behavior", {"t_c2": None, "t_h2": None})}
        for name, (lane, newest) in cases.items():
            with self.subTest(case=name), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                advisory_board(lane, newest)
                out = _spawn(tools)
                self.assertIs(out["ok"], True, out)
                self.assertEqual(_persisted()[1:], (1, 0))

    def test_a_superseded_reject_is_no_independent_reason(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            advisory_board("code", {"t_c2": [run("reject", [])]})
            later = card("t_c3", "code", 6)
            _seed([later], {"t_c3": [run("pass", [])]})
            self.assert_refused(tools, "t_c1#1")

    def test_an_idempotent_replay_returns_its_card_and_an_unspent_owner_decision_still_allows_one_build(self):
        from factonio.orchestrator import spawn_build_card

        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            advisory_board("behavior")
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET idempotency_key = 'k-b2' WHERE id = 't_b2'")
            before = _persisted()
            self.assertEqual(spawn_build_card(REPO, WS, "Again", "x", unit="u1", idempotency_key="k-b2")["task_id"],
                             "t_b2")
            self.assertEqual((_persisted()[0], _persisted()[2]), (before[0], 0))  # no new Card, no assessment
            self.assertEqual([r["card_id"] for r in _rows("spawn_build")], ["t_b2"])  # the replay names its Card
            self.assert_refused(tools, "t_h1#1")
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            owner = trl.TestOwnerDecision()
            decision_id = owner._amended(tools)
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c2'", (json.dumps(
                    {"verdict": "pass", "findings": [ADVICE], "prior_findings": [
                        {"id": i, "status": "fixed", "evidence": "re-ran"} for i in ("t_c1#1", "t_c1#2")]}),))
            first = _spawn(tools)
            self.assertIs(first["ok"], True, first)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[first["task_id"]]["body"]), decision_id)
            _complete(first["task_id"], {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40})
            verify = {**card("t_c3", "code", 0), "created_at": 4_000_000_000, "parents": (first["task_id"],)}
            _seed([verify], {"t_c3": [run("pass", [], head_sha="3" * 40)]})
            self.assert_refused(tools, "t_c2#1")


class _KeyReadFails(sqlite3.Connection):
    """A connection whose idempotency-key lookups fail, as a locked or corrupt index would: every other read works."""

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:  # type: ignore[override]
        if "idempotency_key = ?" in sql:
            raise sqlite3.OperationalError("database disk image is malformed")
        return super().execute(sql, *args)


@contextlib.contextmanager
def key_read_fails() -> Any:
    real = sqlite3.connect
    with mock.patch("sqlite3.connect", lambda *a, **kw: real(*a, **{"factory": _KeyReadFails, **kw})):
        yield


def _held(test: unittest.TestCase, out: dict[str, Any], says: str) -> None:
    test.assertIs(out["ok"], False, out)
    test.assertIn(says, out["error"])
    test.assertIn("No Build Card", out["error"])


class TestUnknownEpisodeEvidence(unittest.TestCase):
    """Only the owner's decision answers a pending assessment: an unreadable or inconsistent key read or an archived
    assessment Card is never a proven absence of the episode, also after its recurrence link is gone."""

    CASES = tuple(itertools.product(("code", "behavior"), ((7, 7), (None, None)), (False, True)))

    def _pending(self, tools: dict[str, Any], lane: str, prs: Any, done: bool) -> tuple[dict[str, Any], str]:
        repeat_board(LINKED, lane=lane, prs=prs)
        first = _spawn(tools)["retry_limit"]
        aid = first["assessment_task_id"]
        if done:
            _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
        supersede(lane, prs, "related_prior", "rerun")  # the link that opened the episode is gone
        return first, ("owner_decision" if done else "assessment")

    def _nothing_spent(self, cards: int) -> None:
        self.assertEqual((_rows("spawn_build"), len(_rows("spawn_assessment")), _rows("retry_limit_decision")),
                         ([], 1, []))
        self.assertEqual(len(_cards()), cards)

    def test_an_unreadable_key_read_holds_and_the_recovered_read_shows_the_same_waiting_episode(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        for lane, prs, done in self.CASES:
            with self.subTest(lane=lane, local=prs[0] is None, done=done), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                first, awaiting = self._pending(tools, lane, prs, done)
                cards = len(_cards())
                with key_read_fails():
                    _held(self, _spawn(tools), "cannot be read")
                self._nothing_spent(cards)
                self.assertEqual(api.unit()["retry_limit"]["state"], awaiting)
                self.assertEqual(_spawn(tools)["retry_limit"], {**first, "awaiting": awaiting})
                self._nothing_spent(cards)

    def test_an_archived_unanswered_assessment_still_holds_without_a_duplicate(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        for lane, prs, done in self.CASES:
            with self.subTest(lane=lane, local=prs[0] is None, done=done), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                first, _ = self._pending(tools, lane, prs, done)
                aid = first["assessment_task_id"]
                trl._alter(aid, status="archived")
                cards = len(_cards())
                for _ in range(2):
                    out = _spawn(tools)
                    _held(self, out, f"assessment Card {aid} of the newest Build still stops the next repair")
                    self.assertEqual(out["retry_limit"]["assessment_task_id"], aid)
                self._nothing_spent(cards)
                self.assertEqual(api.unit()["retry_limit"]["state"], "assessment")

    def test_a_key_held_by_a_card_outside_the_snapshot_is_inconsistent_and_holds(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            first, _ = self._pending(tools, "code", (7, 7), False)
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET tenant = 'elsewhere' WHERE id = ?", (first["assessment_task_id"],))
            _held(self, _spawn(tools), "cannot be read")
            self.assertEqual((_rows("spawn_build"), len(_rows("spawn_assessment"))), ([], 1))

    def test_after_recovery_only_the_matching_complete_fix_grants_one_stamped_build(self):
        tools, owner = _tools(), trl.TestOwnerDecision()
        for lane, prs in itertools.product(("code", "behavior"), ((7, 7), (None, None))):
            with self.subTest(lane=lane, local=prs[0] is None), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = self._pending(tools, lane, prs, True)[0]["assessment_task_id"]
                stale = trl._earlier_episode_decision(aid)  # governs, but answers another Card
                with key_read_fails():
                    _held(self, _spawn(tools), "cannot be read")
                held = _spawn(tools)["retry_limit"]
                self.assertEqual((held["awaiting"], held["decision_id"]), ("owner_decision", stale))
                code, recorded = owner._decide(aid, "complete_fix", "--confirm")
                self.assertEqual(code, 0, recorded)
                with key_read_fails():
                    _held(self, _spawn(tools), "cannot be read")  # unknown evidence spends no decision either
                self.assertEqual(_rows("spawn_build"), [])
                built = _spawn(tools)
                self.assertIs(built["ok"], True, built)
                self.assertEqual(ra.parse_retry_decision_stamp(_cards()[built["task_id"]]["body"]),
                                 json.loads(recorded)["decision_id"])
                self.assertIs(_spawn(tools)["ok"], False)
                self.assertEqual((len(_rows("spawn_build")), len(_rows("spawn_assessment"))), (1, 1))
