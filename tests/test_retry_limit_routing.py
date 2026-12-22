"""Unit `retry-limit-assessment` shells split from `tests.test_retry_limit`: Define amendment spawning (Unit
`define-amendments`), advisory-only routing and the early assessment of a repeated defect (Unit
`early-assessment`) through real spawns on an isolated board."""

from __future__ import annotations

import contextlib
import itertools
import json
import re
import os
import sqlite3
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, recurrence as rec, retry_assessment as ra  # noqa: E402
from tests import test_retry_limit as trl  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, WS, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _run_cli, _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    ACCEPTANCE, DIAGNOSIS, LINK, LINKED, REOPENED, SENTINEL, SIBLING, SPEC, UNSAFE_CORRECTIONS, _alter, _cards,
    _complete, _db, _full_fix, _rows, _spawn, _worker_tools, amendment_card, assert_safe_recurrence, at_limit,
    prior_header, repeat_board, supersede, target_stamp,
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


def _earlier_episode_decision(aid: str) -> str:
    """A bound ``complete_fix`` decision on an earlier assessment Card of ``u1`` (a copy of ``aid``'s scope and
    inventory, created before it): the governing decision, never an answer to ``aid``'s episode. Its id."""
    from factonio import trail

    old = {**card("t_as0", "build", 50), "title": "[assess] Retry limit: u1",
           "skills": json.dumps([ra.ASSESS_SKILL]), "body": re.sub(rf"(?m)^{ra.GOVERNING_LABEL} .*\n", "", _cards()[aid]["body"].replace(
               ra.TRIGGER_STAMP + "\n", ""))}
    _seed([old], {"t_as0": [run(**_full_fix(aid), **DIAGNOSIS)]})  # an ordinary limit's, from before pins
    row = trail.log_decision(ra.RETRY_LIMIT_DECISION, workstream=WS, repo_slug="acme-svc", phase="build",
                             card_id="t_as0", actor="human", why="earlier", result="recorded",
                             evidence={"schema": 1, "workstream": WS, "unit": "u1", "assessment_card_id": "t_as0",
                                       "choice": "complete_fix"})
    return str(row["id"])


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
            _complete("t_c2", {"verdict": "pass", "findings": [ADVICE], "prior_findings": [
                {"id": i, "status": "fixed", "evidence": "re-ran"} for i in ("t_c1#1", "t_c1#2")]})  # a newer report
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
                stale = _earlier_episode_decision(aid)  # governs, but answers another Card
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


class TestEarlyAssessmentFlow(unittest.TestCase):
    """Real spawns on an isolated board: one early assessment, the owner's decision and every normal safeguard."""

    def test_early_assessment_a_repeat_stops_the_next_repair_once_with_budget_left(self):
        tools = _tools()
        for second, owed in ((REOPENED, ["t_v1#1"]), (LINKED, ["t_v2#1"])):
            with self.subTest(via=second["prior_findings"][0]["status"]), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second)
                before = set(_cards())
                out = _spawn(tools)
                limit = out["retry_limit"]
                self.assertEqual({k: limit[k] for k in ("retries_used", "max_retries", "decision_id", "awaiting",
                                                        "trigger")}, {"retries_used": 1, "max_retries": 3,
                                                                      "decision_id": None, "awaiting": "assessment",
                                                                      "trigger": "repeated_defect"})
                self.assertIn("2 of 3 Retries remain", out["error"])
                self.assertIn("t_v1#1 (round 1) again in round 2", out["error"])
                self.assertEqual(set(_cards()) - before, {limit["assessment_task_id"]})
                row = _cards()[limit["assessment_task_id"]]
                self.assertTrue(row["title"].startswith("[assess] Repeated defect: u1"))
                body = row["body"]
                self.assertTrue(ra.requires_diagnosis(body))
                self.assertEqual(ra.ledger_open_code_ids(body), owed)
                for text in ("- Retry assessment: retries 1 of 3", rec.RECURRENCE_HEADING, f"Card `t_v1`, round 1, head "
                             f"`{SHA1}`", f"Card `t_v2`, round 2, head `{SHA2}`", "repair Build `t_b2`",
                             json.dumps(second["prior_findings"][0]["evidence"] if second is REOPENED
                                        else LINK["evidence"]), "`overlooked_sibling`"):
                    self.assertIn(text, body)
                again = _spawn(tools)["retry_limit"]  # a replay: the same Card, nothing spent
                self.assertEqual((again["assessment_task_id"], again["trigger"]),
                                 (limit["assessment_task_id"], "repeated_defect"))
                self.assertEqual(set(_cards()) - before, {limit["assessment_task_id"]})
                [spawned] = _rows("spawn_assessment")
                self.assertEqual((spawned["evidence"]["trigger"], spawned["evidence"]["repeats"][0]["earlier"]),
                                 ("repeated_defect", "t_v1#1"))
                self.assertEqual(_rows("spawn_build"), [])

    def test_early_assessment_needs_a_diagnosis_and_the_owners_decision_answers_only_its_episode(self):
        from factonio.entrypoints.agent_tools import make_pre_tool_call_hook

        tools, owner = _tools(), trl.TestOwnerDecision()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            full = {**_full_fix(assess_id), **DIAGNOSIS}
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": assess_id}):
                hook = make_pre_tool_call_hook(None)
                out = hook(tool_name="kanban_complete", args={"metadata": _full_fix(assess_id)})
                self.assertIn("metadata.diagnosis must be one of", out["message"])
                self.assertIsNone(hook(tool_name="kanban_complete", args={"metadata": full}))
            _complete(assess_id, full)
            self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "owner_decision")  # silence grants nothing
            self.assertEqual(owner._decide(assess_id, "complete_fix", "--confirm")[0], 0)
            fixed = _spawn(tools)
            self.assertIs(fixed["ok"], True, fixed)
            self.assertIn(ra.FIX_INVENTORY_HEADING, _cards()[fixed["task_id"]]["body"])
            _complete(fixed["task_id"], {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40})
            verify = {**card("t_v3", "code", 0, header=prior_header(linkable=None)), "created_at": 4_000_000_000,
                      "parents": (fixed["task_id"],)}
            _seed([verify], {"t_v3": [run(head_sha="3" * 40, **REOPENED)]})
            again = _spawn(tools)  # the spent choice cannot pass the next stop: the normal limit path, once
            self.assertEqual((again["retry_limit"]["trigger"], again["retry_limit"]["awaiting"]),
                             ("retry_limit", "assessment"))
            self.assertNotEqual(again["retry_limit"]["assessment_task_id"], assess_id)
            self.assertFalse(ra.requires_diagnosis(_cards()[again["retry_limit"]["assessment_task_id"]]["body"]))
            self.assertEqual(sorted(r["evidence"]["trigger"] for r in _rows("spawn_assessment")),
                             ["repeated_defect", "retry_limit"])

    def test_early_assessment_an_amended_approach_answers_its_episode_and_a_cap_is_assessed_once(self):
        tools, owner = _tools(), trl.TestOwnerDecision()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            _complete(assess_id, {"outcome": "different_approach", "why": "w", "recommendation": "r", **DIAGNOSIS})
            decision_id = json.loads(owner._decide(assess_id, "different_approach", "--confirm")[1])["decision_id"]
            self.assertEqual(_spawn(tools)["retry_limit"]["awaiting"], "amendment")
            _seed([amendment_card(decision_id, "approach", status="done")], {})
            first = _spawn(tools)
            self.assertIs(first["ok"], True, first)
            self.assertEqual(ra.parse_retry_decision_stamp(_cards()[first["task_id"]]["body"]), decision_id)
            self.assertEqual(len(_rows("spawn_assessment")), 1)
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)  # a repeat at the cap: the normal path, one Card, replay-safe
            repeat_board(REOPENED)
            first_out, second_out = _spawn(tools)["retry_limit"], _spawn(tools)["retry_limit"]
            self.assertEqual((first_out["trigger"], first_out["assessment_task_id"]),
                             ("retry_limit", second_out["assessment_task_id"]))
            self.assertEqual(len(_rows("spawn_assessment")), 1)

    def test_early_assessment_a_foreign_or_stale_report_keeps_normal_routing_in_every_lane_and_link(self):
        tools = _tools()
        cases = {"control": ((7, 7), None, 1), "local control": ((None, None), None, 1),
                 "a foreign current PR": ((7, 7), (target_stamp(7, SHA1, 0), target_stamp(8, SHA2, 1)), 0),
                 "a stale earlier head": ((7, 7), (target_stamp(7, SHA3, 0), target_stamp(7, SHA2, 1)), 0),
                 "a stale current local head": ((None, None), (target_stamp(None, SHA1, 0),
                                                               target_stamp(None, SHA3, 1)), 0)}
        for lane, second, (name, (prs, stamps, stops)) in itertools.product(
                ("code", "behavior"), (REOPENED, LINKED), cases.items()):
            with self.subTest(lane=lane, via=second["prior_findings"][0]["status"], case=name), \
                    isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs, verified=stamps)
                out = _spawn(tools)
                self.assertEqual((out.get("retry_limit") or {}).get("trigger"), "repeated_defect" if stops else None)
                self.assertEqual((len(_rows("spawn_assessment")), len(_rows("spawn_build"))), (stops, 1 - stops))

    def test_early_assessment_an_unfinished_round_or_conflicting_identity_keeps_normal_routing(self):
        tools, url = _tools(), f"https://github.com/{REPO}/pull/"
        cases: dict[str, tuple[Optional[str], dict[str, Any], int]] = {
            "control": (None, {}, 1), "an earlier Build archived after completing": ("t_b1", {"status": "archived"}, 1),
            "a cancelled earlier Build": ("t_b1", {"status": "cancelled"}, 0),
            "a blocked earlier Build": ("t_b1", {"status": "blocked"}, 0),
            "a current Build archived mid-run": ("t_b2", {"status": "archived", "outcome": "reclaimed"}, 0),
            "a current report naming two PRs": ("t_v2", {"published_pr": url + "7", "repo": REPO, "pr_number": 8}, 0),
            "an earlier report with two PR URLs": ("t_v1", {"published_pr": url + "7", "pr_url": url + "8"}, 0),
            "a current Build run naming two PRs": ("t_b2", {"published_pr": url + "8"}, 0)}
        for lane, second, (name, (card_id, change, stops)) in itertools.product(
                ("code", "behavior"), (REOPENED, LINKED), cases.items()):
            with self.subTest(lane=lane, via=second["prior_findings"][0]["status"], case=name), \
                    isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane)
                if card_id is not None:
                    _alter(card_id, **change)
                out = _spawn(tools)
                self.assertEqual((out.get("retry_limit") or {}).get("trigger"), "repeated_defect" if stops else None)
                self.assertEqual((len(_rows("spawn_assessment")), len(_rows("spawn_build"))), (stops, 1 - stops))

    def test_early_assessment_an_interrupted_report_or_conflicting_local_target_keeps_normal_routing(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        local = (None, None)
        cases: dict[str, tuple[tuple[Any, Any], list[tuple[str, dict[str, Any]]], int]] = {
            "control": ((7, 7), [], 1), "local control": (local, [], 1),
            "an archived earlier Verify that completed": (local, [("t_v1", {"status": "archived"})], 1),
            "an archived earlier report run reclaimed": ((7, 7), [("t_v1", {"status": "archived",
                                                                            "outcome": "reclaimed"})], 0),
            "a current report run cancelled": (local, [("t_v2", {"outcome": "cancelled"})], 0),
            "a current local report of another repository": (local, [("t_v2", {"repo": "other/repo"})], 0),
            "an earlier local Build completing on another head": (local, [("t_b1", {"head_sha": SHA3})], 0),
            "mixed: a reclaimed current report and a foreign earlier Build": (
                (7, 7), [("t_v2", {"status": "archived", "outcome": "reclaimed"}), ("t_b1", {"repo": "other/repo"})], 0)}
        for lane, second, (name, (prs, edits, stops)) in itertools.product(
                ("code", "behavior"), (REOPENED, LINKED), cases.items()):
            with self.subTest(lane=lane, via=second["prior_findings"][0]["status"], case=name), \
                    isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs)
                for card_id, change in edits:
                    _alter(card_id, **change)
                out = _spawn(tools)
                self.assertEqual((out.get("retry_limit") or {}).get("trigger"), "repeated_defect" if stops else None)
                self.assertEqual((len(_rows("spawn_assessment")), len(_rows("spawn_build"))), (stops, 1 - stops))
                self.assertEqual((api.unit()["retry_limit"] or {}).get("state"), "assessment" if stops else None)

    def test_early_assessment_an_archived_completed_newest_build_is_assessed_not_left_awaiting_verify(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        for limit, trigger in ((3, ra.REPEATED_DEFECT), (1, ra.RETRY_LIMIT)):
            with self.subTest(max_retries=limit), isolated_hermes_home() as home:
                _register(home, max_retries=limit)
                repeat_board(REOPENED)
                _alter("t_b2", status="archived")  # its Verify round already completed
                first, again = _spawn(tools)["retry_limit"], _spawn(tools)["retry_limit"]
                self.assertEqual((first["trigger"], first["awaiting"]), (trigger, "assessment"))
                self.assertEqual(again, first)  # a replay: the same Card, nothing spent
                self.assertEqual(ra.requires_diagnosis(_cards()[first["assessment_task_id"]]["body"]),
                                 trigger == ra.REPEATED_DEFECT)
                self.assertEqual((len(_rows("spawn_assessment")), _rows("spawn_build")), (1, []))
                self.assertEqual(api.unit()["retry_limit"]["state"], "assessment")
        with isolated_hermes_home() as home:  # archived before its round completed: no repeat, the normal budget
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            _alter("t_b2", status="archived", outcome="reclaimed")
            out = _spawn(tools)
            self.assertIs(out["ok"], True, out)
            self.assertEqual((len(_rows("spawn_build")), _rows("spawn_assessment")), (1, []))

    def test_early_assessment_a_reused_card_keeps_its_trigger_and_diagnosis_when_the_limit_changes(self):
        from factonio.entrypoints.agent_tools import make_pre_tool_call_hook
        from factonio.projections import retry_limit as rl
        from factonio.repos import update_repo
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        for first, then, trigger, says in ((1, 3, ra.RETRY_LIMIT, "Retry-limit assessment Card"),
                                           (3, 1, ra.REPEATED_DEFECT, "repeated-defect assessment Card")):
            with self.subTest(first=first, then=then), isolated_hermes_home() as home:
                _register(home, max_retries=first)
                repeat_board(REOPENED)
                created = _spawn(tools)["retry_limit"]
                card_id = created["assessment_task_id"]
                self.assertEqual(created["trigger"], trigger)
                update_repo(REPO, max_retries=then)
                out = _spawn(tools)
                again = out["retry_limit"]
                self.assertEqual((again["assessment_task_id"], again["trigger"], again["max_retries"]),
                                 (card_id, trigger, then))
                self.assertIn(f"{says} {card_id}, created before, answers it", out["error"])
                self.assertEqual(len(_rows("spawn_assessment")), 1)
                self.assertEqual(ra.requires_diagnosis(_cards()[card_id]["body"]), trigger == ra.REPEATED_DEFECT)
                with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card_id}):
                    gate = make_pre_tool_call_hook(None)(tool_name="kanban_complete",
                                                         args={"metadata": _full_fix(card_id)})
                self.assertEqual(gate is not None and "metadata.diagnosis" in gate["message"],
                                 trigger == ra.REPEATED_DEFECT)
                _complete(card_id, {**_full_fix(card_id), **DIAGNOSIS})
                [item_] = api.inbox()
                self.assertEqual(item_["intervention"]["headline"],
                                 rl.REPEAT_HEADLINE if trigger == ra.REPEATED_DEFECT else rl.HEADLINE)
                self.assertEqual(_spawn(tools)["retry_limit"]["trigger"], trigger)

    def test_early_assessment_card_shows_only_safe_correction_evidence(self):
        for listing in ([SENTINEL], None):
            with self.subTest(listing=listing), isolated_hermes_home() as home, mock.patch(
                    "factonio.orchestrator.guards.restricted_scenario_names", return_value=listing):
                _register(home, max_retries=3)
                repeat_board(REOPENED, corrections=UNSAFE_CORRECTIONS)
                limit = _spawn(_tools())["retry_limit"]
                body = _cards()[limit["assessment_task_id"]]["body"]
                assert_safe_recurrence(self, body.split(f"\n{rec.RECURRENCE_HEADING}\n", 1)[1], listing)
                headings = [line for line in body.splitlines() if line.startswith("## ")]
                self.assertEqual(headings.count("## Assessment"), 1)

    def test_early_assessment_unrelated_or_unfinished_rounds_keep_normal_routing(self):
        tools = _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board({**LINKED, "findings": [dict(SIBLING)]})  # the same wording, no evidenced link
            out = _spawn(tools)
            self.assertIs(out["ok"], True, out)
            self.assertEqual((len(_rows("spawn_build")), _rows("spawn_assessment")), (1, []))
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            _seed([{**card("t_v2b", "code", 4, status="running"), "parents": ("t_b2",)}], {})
            out = _spawn(tools)
            self.assertNotIn("retry_limit", out)
            self.assertIn("still unfinished", out["error"])
            self.assertEqual((_rows("spawn_build"), _rows("spawn_assessment")), ([], []))

    def test_early_assessment_the_served_step_and_inbox_show_the_repeat_and_the_owner_path(self):
        from factonio.projections import retry_limit as rl
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            self.assertIsNone(api.unit()["retry_limit"])  # served from the refused request that spawns its Card
            assess_id = _spawn(tools)["retry_limit"]["assessment_task_id"]
            self.assertEqual(api.unit()["retry_limit"]["state"], "assessment")
            _complete(assess_id, {**_full_fix(assess_id), **DIAGNOSIS})
            unit = api.unit()
            self.assertEqual(unit["retry_limit"]["state"], "owner_decision")
            self.assertEqual(len([a for a in unit["actions"] if a["kind"] == "record_retry_decision"]), 4)
            [item_] = api.inbox()
            brief = item_["intervention"]
            self.assertEqual(brief["headline"], rl.REPEAT_HEADLINE)
            self.assertEqual(brief["why"], "Round 2 was rejected after 1 Retry; a repeated blocking defect stopped "
                                           "the next repair before the Retry limit of 3 Retries.")


    def test_early_assessment_a_pending_episode_outlives_superseding_reports_until_its_owners_decision(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        cases = itertools.product(("code", "behavior"), (REOPENED, LINKED), ((7, 7), (None, None)), (False, True))
        for n, (lane, second, prs, done) in enumerate(cases):
            how = ("statuses", "related_prior")[n % 2]
            with self.subTest(lane=lane, via=second["prior_findings"][0]["status"], local=prs[0] is None, done=done,
                              how=how), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs)
                first = _spawn(tools)["retry_limit"]
                aid, awaiting = first["assessment_task_id"], "owner_decision" if done else "assessment"
                if done:
                    _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                for where in ("rerun", "card"):  # a rerun of the rejecting Card, then a replacement Card
                    supersede(lane, prs, how, where)
                    self.assertEqual((api.unit()["retry_limit"] or {}).get("state"), awaiting, where)
                    out = _spawn(tools)
                    self.assertEqual(out["retry_limit"], {**first, "awaiting": awaiting}, where)
                    self.assertIn(f"assessment Card {aid} of the newest Build still stops the next repair, although "
                                  "2 of 3 Retries remain", out["error"])  # no fresh link: held by its episode alone
                self.assertEqual((len(_rows("spawn_assessment")), _rows("spawn_build"), _rows("retry_limit_decision")),
                                 (1, [], []))
                self.assertEqual([t["status"] for t in _cards().values() if t["title"].startswith("[assess]")],
                                 ["done" if done else "ready"])

    def test_early_assessment_a_pending_episode_grants_one_build_only_to_its_matching_owner_decision(self):
        from factonio.repos import update_repo

        tools, owner = _tools(), trl.TestOwnerDecision()
        for lane, prs in itertools.product(("code", "behavior"), ((7, 7), (None, None))):
            with self.subTest(lane=lane, local=prs[0] is None), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(LINKED, lane=lane, prs=prs)
                aid = _spawn(tools)["retry_limit"]["assessment_task_id"]
                _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                supersede(lane, prs, "related_prior", "rerun")
                update_repo(REPO, max_retries=1)  # a collision with the normal cap: the same Card, nothing new
                capped = _spawn(tools)["retry_limit"]
                self.assertEqual((capped["assessment_task_id"], capped["trigger"], capped["awaiting"]),
                                 (aid, ra.REPEATED_DEFECT, "owner_decision"))
                update_repo(REPO, max_retries=3)
                stale = _earlier_episode_decision(aid)  # governs, and would allow a Build, but answers another Card
                held = _spawn(tools)
                self.assertEqual((held["retry_limit"]["awaiting"], held["retry_limit"]["decision_id"]),
                                 ("owner_decision", stale))
                self.assertEqual((_rows("spawn_build"), len(_rows("spawn_assessment"))), ([], 1))
                code, recorded = owner._decide(aid, "complete_fix", "--confirm")
                self.assertEqual(code, 0, recorded)
                built = _spawn(tools)
                self.assertIs(built["ok"], True, built)
                self.assertEqual(ra.parse_retry_decision_stamp(_cards()[built["task_id"]]["body"]),
                                 json.loads(recorded)["decision_id"])
                self.assertIs(_spawn(tools)["ok"], False)  # one-use: the answer is spent
                self.assertEqual((len(_rows("spawn_build")), len(_rows("spawn_assessment"))), (1, 1))


class TestQuickDirectedRepeat(unittest.TestCase):
    """A repeated-defect assessment answered by a quick Workstream's owner direction (#695): the direction grants
    the first Build without an amendment, only in `quick`, and never bypasses a later hold."""

    REASON = "Escape every joined path through the one shared helper."

    def _directed(self, tools: dict[str, Any], mode: Optional[str]) -> tuple[str, dict[str, Any]]:
        if mode is not None:
            trl._mode(mode)
        repeat_board(REOPENED)
        aid = _spawn(tools)["retry_limit"]["assessment_task_id"]
        _complete(aid, {"outcome": "different_approach", "why": "w", "recommendation": "Use a buffer", **DIAGNOSIS})
        code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", aid,
                             "--choice", "different_approach", "--why", self.REASON, "--confirm", "--json")
        self.assertEqual(code, 0, out)
        return aid, json.loads(out)

    def test_only_a_quick_owner_direction_starts_the_repair_without_an_amendment(self):
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        for mode in ("quick", "feature", None):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                _, decided = self._directed(tools, mode)
                before = set(_cards())
                if mode != "quick":  # a Specification mode or no start evidence: the amendment still governs
                    self.assertEqual(decided["effect"], "amendment")
                    out = _spawn(tools)
                    self.assertEqual((out["ok"], out["retry_limit"]["awaiting"]), (False, "amendment"), out)
                    self.assertEqual((set(_cards()), _rows("spawn_build")), (before, []))
                    self.assertEqual(api.unit()["retry_limit"]["state"], "amendment")
                    continue
                self.assertEqual(decided["effect"], "directed_build")
                self.assertEqual(api.unit()["retry_limit"]["state"], "build_allowed")
                first = _spawn(tools, idempotency_key="quick-repeat-1")
                self.assertIs(first["ok"], True, first)
                self.assertEqual(_spawn(tools, idempotency_key="quick-repeat-1")["task_id"], first["task_id"])
                body = _cards()[first["task_id"]]["body"]
                self.assertEqual(ra.parse_retry_decision_stamp(body), decided["decision_id"])
                self.assertIn(f"Owner's direction: {self.REASON}", body.split(ra.OWNER_DIRECTION_HEADING, 1)[1])
                waiting = _spawn(tools)  # a second Build needs a new rejection of the directed one
                self.assertEqual((waiting["ok"], waiting["retry_limit"]["awaiting"]), (False, "verify"), waiting)
                self.assertIn("needs a new Verify rejection", waiting["error"])
                self.assertEqual(api.unit()["retry_limit"]["state"], "verify")
                self.assertEqual(set(_cards()) - before, {first["task_id"]})
                self.assertEqual(({r["card_id"] for r in _rows("spawn_build")}, len(_rows("spawn_assessment")),
                                  _rows("spawn_amendment")), ({first["task_id"]}, 1, []))  # a replay creates none

    def test_a_new_repeat_under_a_directed_decision_holds_through_an_unfinished_reverify(self):
        from tests.retry_repeat_evidence_cases import _bound
        from tests.test_v2_retry_limit import _Api

        api, tools = _Api(), _tools()
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            aid, decided = self._directed(tools, "quick")
            build_id = _spawn(tools)["task_id"]
            _complete(build_id, {"pr_number": 7, "repo": REPO, "head_sha": SHA3})
            header = target_stamp(7, SHA3, 2) + _bound(prior_header())
            _seed([{**card("t_v3", "code", 0, header=header), "created_at": 4_000_000_000, "parents": (build_id,)}],
                  {"t_v3": [run(head_sha=SHA3, **REOPENED)]})
            again = _spawn(tools)["retry_limit"]  # the direction does not answer a new repeat: a new assessment
            self.assertEqual((again["trigger"], again["awaiting"], again["decision_id"]),
                             (ra.REPEATED_DEFECT, "assessment", decided["decision_id"]))
            held_id = again["assessment_task_id"]
            self.assertNotEqual(held_id, aid)
            _seed([{**card("t_v3n", "code", 1, status="running", header=header), "created_at": 4_000_000_100,
                    "parents": (build_id,)}], {})
            for _ in range(2):  # an unfinished re-verify neither hides the hold nor spends anything
                self.assertEqual(api.unit()["retry_limit"]["state"], "assessment")
                held = _spawn(tools)
                self.assertEqual(held["retry_limit"]["assessment_task_id"], held_id, held)
                self.assertEqual((held["retry_limit"]["trigger"], held["retry_limit"]["awaiting"]),
                                 (ra.REPEATED_DEFECT, "assessment"))
                self.assertNotIn("needs a new Verify rejection", held["error"])
            self.assertEqual(({r["card_id"] for r in _rows("spawn_build")}, len(_rows("spawn_assessment")),
                              len(_rows("retry_limit_decision"))), ({build_id}, 2, 1))
