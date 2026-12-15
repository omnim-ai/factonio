"""Workstream pause and safe resume (#476 Unit 1): pure core, reserved Trail decisions, the board hold through the
real Kanban dispatcher, spawn refusals, exactly-once resume, stale-evidence invalidation, owner-only CLI and the
plugin hooks. Every test runs in `isolated_hermes_home(stores=True)` with temporary git repositories only."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from functools import partial
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub  # noqa: E402

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub

WS, OTHER = "acme-svc-ws", "acme-svc-other"
SHA_A, SHA_B = "a" * 40, "b" * 40
PANEL = ["openai/gpt-5", "anthropic/claude-opus-4-6"]


def _create(conn: Any, title: str, *, ws: str = WS, skill: str = "factonio:build", **kw: Any) -> str:
    from hermes_cli import kanban_db as kb

    return kb.create_task(conn, title=title, assignee="factonio", tenant=ws, skills=[skill], **kw)


@contextlib.contextmanager
def _board() -> Iterator[Any]:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        yield conn


def _status(task_id: str) -> str:
    from hermes_cli import kanban_db as kb

    with _board() as conn:
        task = kb.get_task(conn, task_id)
        assert task is not None
        return task.status


def _rows(decision: str, ws: str = WS) -> list[dict[str, Any]]:
    from factonio import trail

    return [r for r in trail.query_decisions(workstream=ws, limit=500) if r["decision"] == decision]


def _dispatch(spawned: list[str], ticks: int = 3) -> None:
    from hermes_cli import kanban_db_dispatch as kbd

    def spawn(task: Any, workspace: str, board: Any = None) -> int:
        spawned.append(task.id)
        return 0

    with _board() as conn, mock.patch("hermes_cli.kanban_db_dispatch._profile_exists_fn", return_value=None):
        for _ in range(ticks):
            kbd.dispatch_once(conn, spawn_fn=spawn)


def _run_concurrently(*fns: Any) -> list[Any]:
    """Run ``fns`` in parallel threads; return their results in order and re-raise the first worker exception."""
    results: list[Any] = [None] * len(fns)
    errors: list[BaseException] = []

    def run(i: int, fn: Any) -> None:
        try:
            results[i] = fn()
        except BaseException as exc:  # re-raised in the test thread below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    if errors:
        raise errors[0]
    return results


def _register_repo(home: Path) -> tuple[Path, dict[str, Any]]:
    from factonio.repos import add_repo

    repo = _make_repo(home / "dev")
    res = add_repo(local_path=str(repo), clone=False, inspect_remote=False)
    return repo, res["repo"]


def _verify_card(conn: Any, repo: dict[str, Any], branch: str, sha: str, unit: Optional[str] = None) -> str:
    unit_line = f"- Unit: `{unit}`\n" if unit else ""
    body = (f"## Factonio Code Check Card (local branch target)\n- Repository: `{repo['repo']}` (`{repo['path']}`)\n"
            f"- Local branch target: `{branch}` (base=`main`, head=`{sha}`)\n- Workstream: `{WS}`\n{unit_line}\n"
            "## Information\n")
    return _create(conn, f"[verify:code] {branch}", skill="factonio:verify-code", body=body)


def _fake_round(entry: dict[str, Any], kw: dict[str, Any]) -> dict[str, Any]:
    """What a real `spawn_verification_pair` leaves: a Code Check and a Behavior Check, then the ``spawn_verify``
    row naming both."""
    from factonio import trail

    with _board() as conn:
        code = _verify_card(conn, entry, kw["branch"], kw["head_sha"], kw.get("unit"))
        behavior = _create(conn, f"[verify:behavior] {kw['branch']}", skill="factonio:verify-behavior")
    trail.record_transition("spawn_verify", workstream=WS, repo_slug=entry["slug"], phase="verify",
                            card_id=kw.get("impl_card_id") or "", why="round", result="spawned", evidence={
                                "branch": kw["branch"], "head_sha": kw["head_sha"], "unit": kw.get("unit"),
                                "verify_code_task_id": code, "verify_behavior_task_id": behavior})
    return {"ok": True, "verify_code_task_id": code, "verify_behavior_task_id": behavior}


class TestPauseCore(unittest.TestCase):
    def test_latest_pause_or_resume_row_decides(self):
        from factonio.verification.pause import pause_state

        self.assertEqual(pause_state([]), {"paused": False, "decision": None})
        pause, resume = {"decision": "pause_workstream", "id": "p"}, {"decision": "resume_workstream", "id": "r"}
        self.assertTrue(pause_state([{"decision": "note"}, pause, resume])["paused"])
        self.assertEqual(pause_state([resume, pause]), {"paused": False, "decision": resume})

    def test_resume_plan_releases_current_and_invalidates_moved_heads(self):
        from factonio.verification.pause import INVALIDATED_REASON, resume_plan

        plan = resume_plan({"readable": True, "pending_decisions": 2, "held": [
            {"card_id": "t_b", "phase": "build", "target_head": None, "current_head": None},
            {"card_id": "t_v1", "phase": "verify-code", "target_head": SHA_A, "current_head": SHA_A},
            {"card_id": "t_v2", "phase": "verify-behavior", "target_head": SHA_A, "current_head": SHA_B}],
            "blocked": [{"card_id": "t_x", "block_reason": "workstream_paused: feat@" + SHA_A},
                        {"card_id": "t_y", "block_reason": "needs a human"}]})
        self.assertFalse(plan["state_unknown"])
        self.assertEqual(plan["released"], ["t_b", "t_v1"])
        self.assertEqual(plan["invalidated"], [{"card_id": "t_v2", "reason": INVALIDATED_REASON}])
        self.assertEqual((plan["unblock"], plan["pending_decisions"]), (["t_x"], 2))
        self.assertTrue(any("approved none" in s for s in plan["next_steps"]))

    def test_only_head_bound_cards_with_a_recorded_head_are_checked(self):
        from factonio.verification.pause import resume_plan

        held = [{"card_id": "t_b", "phase": "build", "target_head": SHA_A, "current_head": SHA_B},
                {"card_id": "t_v", "phase": "verify-code", "target_head": None, "current_head": None}]
        plan = resume_plan({"readable": True, "pending_decisions": 0, "held": held})
        self.assertEqual((plan["released"], plan["invalidated"], plan["state_unknown"]), (["t_b", "t_v"], [], False))
        self.assertEqual(resume_plan({"readable": False, "unreadable": "board gone", "pending_decisions": 0})["unknown"],
                         ["board gone"])

    def test_resume_plan_starts_missing_verification_once(self):
        from factonio.verification.pause import resume_plan

        builds = [{"card_id": "t_1", "branch": "f1", "current_head": SHA_A, "repo": "r"},
                  {"card_id": "t_2", "branch": "f2", "current_head": SHA_B, "repo": "r"},
                  {"card_id": "t_3", "branch": None, "pr_number": None, "current_head": None}]
        plan = resume_plan({"readable": True, "pending_decisions": 0, "finished_builds": builds,
                            "verified": [{"repo": "R", "branch": "f2", "unit": None, "head_sha": SHA_B.upper()}]})
        self.assertEqual([s["card_id"] for s in plan["start"]], ["t_1"])
        self.assertEqual(plan["start"][0]["head_sha"], SHA_A)
        self.assertEqual(len(plan["next_steps"]), 1)

    def test_verification_identity_is_repository_target_unit_and_head(self):
        from factonio.verification.pause import resume_plan, verification_key

        build = {"card_id": "t_a", "repo": "acme/svc", "branch": "f", "unit": "unit-a", "current_head": SHA_A}
        same = {"repo": "ACME/svc", "branch": "f", "unit": "unit-a", "head_sha": SHA_A}
        for name, other in (("other unit", {"unit": "unit-b"}), ("no unit", {"unit": None}),
                            ("other repo", {"repo": "acme/web"}), ("other branch", {"branch": "g"}),
                            ("other head", {"head_sha": SHA_B}), ("pr target", {"branch": None, "pr_number": 7})):
            with self.subTest(name):
                plan = resume_plan({"readable": True, "pending_decisions": 0, "finished_builds": [build],
                                    "verified": [{**same, **other}]})
                self.assertEqual([s["card_id"] for s in plan["start"]], ["t_a"])
        plan = resume_plan({"readable": True, "pending_decisions": 0, "finished_builds": [build], "verified": [same]})
        self.assertEqual(plan["start"], [])
        self.assertEqual(verification_key({"pr_number": 7, "repo": "R", "unit": "u"}, SHA_A), ("r", "pr", 7, "u", SHA_A))
        for fact, head in (({"branch": "f"}, "short"), ({"branch": ""}, SHA_A), ({"pr_number": True}, SHA_A)):
            self.assertIsNone(verification_key(fact, head))

    def test_only_created_cards_or_a_failed_gate_settle_a_start(self):
        from factonio.verification.pause import start_outcome

        for res, outcome in (({"ok": True}, "started"), ({"ok": 1}, "retry"),
                             ({"ok": False, "mechanical_verify_status": "fail"}, "refused"),
                             ({"ok": False, "mechanical_verify_status": "pending"}, "retry"),
                             ({"ok": False, "blocked_by": "mechanical_verification", "error": "CI pending"}, "retry")):
            with self.subTest(res=res):
                self.assertEqual(start_outcome(res), outcome)

    def test_an_incomplete_resume_refuses_like_a_pause_except_its_own_finish(self):
        from factonio.verification.pause import RESUME_INCOMPLETE, gate_refusal, pause_status

        pause, resume = {"decision": "pause_workstream", "id": "p"}, {"decision": "resume_workstream", "id": "r"}
        self.assertEqual([pause_status(None, True), pause_status(pause, False), pause_status(resume, True),
                          pause_status(resume, False)], [None, "Paused", RESUME_INCOMPLETE, None])
        self.assertIn("is paused (decision p)", str(gate_refusal(WS, pause, hold_open=False, action="x", resume_of="p")))
        self.assertIn("incomplete resume (decision r)", str(gate_refusal(WS, resume, hold_open=True, action="x")))
        self.assertIn("incomplete resume", str(gate_refusal(WS, resume, hold_open=True, action="x", resume_of="o")))
        for row, hold_open, resume_of in ((resume, True, "r"), (resume, False, None), (None, True, None)):
            self.assertIsNone(gate_refusal(WS, row, hold_open=hold_open, action="x", resume_of=resume_of))

    def test_a_round_counts_only_with_every_required_card(self):
        from factonio.verification.pause import round_card_ids

        lanes = [{"verify_code_task_id": "c1", "verify_behavior_task_id": "b1"},
                 {"verify_code_task_id": "c2", "verify_behavior_task_id": "b2"}]
        for evidence, ids in (
                ({"verify_code_task_id": "c", "verify_behavior_task_id": "b"}, ["c", "b"]),
                ({"verify_code_task_id": "c", "verify_behavior_task_id": None, "blackbox_mode": "mechanical_only"},
                 ["c"]),
                ({"verify_code_task_id": "c", "verify_behavior_task_id": None}, None),
                ({"verify_code_task_id": None, "verify_behavior_task_id": "b"}, None),
                ({"verify_code_task_id": "c1", "verify_behavior_task_id": "b1", "panel_lanes": lanes},
                 ["c1", "b1", "c2", "b2"]),
                ({"panel_lanes": [lanes[0], {"verify_code_task_id": "c2"}]}, None),
                ({"panel_lanes": [lanes[0], "junk"]}, None)):
            with self.subTest(evidence=evidence):
                self.assertEqual(round_card_ids(evidence), ids)
        pair = {"verify_code_task_id": "c", "verify_behavior_task_id": "b"}
        required, advisory = {"role": "required", "card_id": "s1"}, {"role": "advisory", "card_id": None}
        for roster, ids in (({"reviewers": [required, advisory]}, ["c", "b", "s1"]),
                            ({"reviewers": [{**required, "card_id": None}, advisory]}, None),
                            ({"reviewers": [required, "junk"]}, None), ({"reviewers": None}, None), ("junk", None)):
            with self.subTest(roster=roster):
                self.assertEqual(round_card_ids({**pair, "specialists": roster}), ids)

    def test_any_unknown_fact_refuses(self):
        from factonio.verification.pause import resume_plan

        for facts in ({"readable": False, "pending_decisions": 0},
                      {"readable": True, "pending_decisions": None},
                      {"readable": True, "pending_decisions": -1},
                      {"readable": True, "pending_decisions": 0, "held": [
                          {"card_id": "t", "phase": "verify-code", "target_head": SHA_A, "current_head": None}]},
                      {"readable": True, "pending_decisions": 0, "finished_builds": [
                          {"card_id": "t", "branch": "f", "current_head": "nope"}]}):
            with self.subTest(facts=facts):
                self.assertTrue(resume_plan(facts)["state_unknown"])

    def test_forge_operations_keep_only_sent_writes_after_the_start(self):
        from factonio.verification.pause import forge_operations

        rows = [{"decision": "publish_change", "result": "published", "ts": "2026-01-02", "card_id": "t_1",
                 "evidence": {"url": "https://x/pull/1", "head_sha": SHA_A}},
                {"decision": "land_change", "result": "refused", "ts": "2026-01-03", "evidence": {}},
                {"decision": "restack_change", "result": "continuous", "ts": "2026-01-03",
                 "evidence": {"new_head_sha": SHA_B}},
                {"decision": "publish_change", "result": "published", "ts": "2025-12-31", "evidence": {}},
                {"decision": "land_change", "result": "merged", "ts": "2026-01-01", "evidence": {}},
                {"decision": "note", "result": "published", "ts": "2026-01-04", "evidence": {}}]
        self.assertEqual(forge_operations(rows, "2026-01-01"), [
            {"card_id": None, "kind": "restack_change", "url": None, "head_sha": SHA_B},
            {"card_id": "t_1", "kind": "publish_change", "url": "https://x/pull/1", "head_sha": SHA_A},
            {"card_id": None, "kind": "land_change", "url": None, "head_sha": None}])


class TestPauseDecisionsReserved(unittest.TestCase):
    def test_names_are_reserved_and_classified(self):
        from factonio import trail
        from factonio.projections import taxonomy

        for name in ("pause_workstream", " Resume_Workstream "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "reserved"):
                trail.validate_user_decision(name)
        self.assertEqual(taxonomy.classify("pause_workstream"),
                         taxonomy.Classification("pause_workstream", "Workstream paused", "lifecycle", "key"))
        self.assertEqual(taxonomy.classify_result("resumed"), ("Resumed", "info"))

    def test_the_note_tool_cannot_write_either_name(self):
        from factonio import trail

        with isolated_hermes_home(stores=True):
            for name in ("pause_workstream", "resume_workstream"):
                with self.assertRaises(ValueError):
                    trail.log_decision(name, workstream=WS, reject_reserved=True)
            self.assertEqual(_rows("pause_workstream"), [])


class TestPauseRealDispatchBoundary(unittest.TestCase):
    """Each pause guarantee through the real Hermes dispatcher (`dispatch_once`) and the real reconciliation hook."""

    def _rounds(self, rounds: int) -> list[str]:
        from factonio.orchestrator import pause_reconcile as R

        spawned: list[str] = []
        for _ in range(rounds):
            R.on_dispatch_tick(board=None)
            _dispatch(spawned, ticks=1)
        return spawned

    def test_queued_card_stays_held_over_multiple_ticks(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            self.assertEqual(A.pause_workstream(WS)["held"], [queued])
            for tick in range(4):
                with self.subTest(tick=tick):
                    self.assertEqual(self._rounds(1), [])
                    self.assertEqual(_status(queued), "todo")
            self.assertEqual(len(_rows("pause_workstream")), 1)

    def test_card_whose_dependency_finishes_while_paused_stays_held(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                running = _create(conn, "[build] running")
                kb.claim_task(conn, running)
                child = _create(conn, "[build] child", parents=[running])
            res = A.pause_workstream(WS)
            self.assertEqual(([r["card_id"] for r in res["running"]], res["held"]), ([running], [child]))
            with _board() as conn:
                kb.complete_task(conn, running, result="ok", summary="kept its local commit", force=True)
            self.assertEqual(self._rounds(3), [])
            self.assertEqual((_status(running), _status(child)), ("done", "todo"))

    def test_card_unblocked_while_paused_stays_held(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                blocked = _create(conn, "[build] blocked")
                kb.block_task(conn, blocked, reason="ask", kind="needs_input")
            self.assertEqual(A.pause_workstream(WS)["held"], [blocked])
            with _board() as conn:
                kb.unblock_task(conn, blocked)
            self.assertEqual(self._rounds(3), [])
            self.assertEqual(_status(blocked), "todo")

    def test_card_created_while_paused_is_held(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _create(conn, "[build] seed")
            A.pause_workstream(WS)
            with _board() as conn:
                late = _create(conn, "[build] late")
            self.assertEqual(_status(late), "ready")
            self.assertEqual(self._rounds(3), [])
            self.assertEqual(_status(late), "todo")

    def test_pause_persists_across_a_store_reopen_in_a_fresh_process(self):
        from factonio.orchestrator import pause_actions as A

        script = (
            "import json\nfrom unittest import mock\n"
            "from hermes_cli import kanban_db_dispatch as kbd\nfrom hermes_cli.kanban_db_connect import connect_closing\n"
            "from factonio.orchestrator import pause as P, pause_reconcile as R\nspawned = []\n"
            "R.on_dispatch_tick(board=None)\n"
            "with connect_closing() as conn, mock.patch.object(kbd, '_profile_exists_fn', return_value=None):\n"
            "    for _ in range(3):\n"
            "        kbd.dispatch_once(conn, spawn_fn=lambda t, w, board=None: spawned.append(t.id) or 0)\n"
            "print(json.dumps({'spawned': spawned, 'paused': P.latest_state(%r)['paused']}))\n" % WS)
        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
                other = _create(conn, "[build] other", ws=OTHER)
            A.pause_workstream(WS)
            with _board() as conn:
                late = _create(conn, "[build] late")
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
            out = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=120,
                                 check=True)
            self.assertEqual(json.loads(out.stdout.strip().splitlines()[-1]), {"spawned": [other], "paused": True})
            self.assertEqual((_status(queued), _status(late)), ("todo", "todo"))

    def test_another_workstream_dispatches_in_the_same_tick(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
                other = _create(conn, "[build] other", ws=OTHER)
            A.pause_workstream(WS)
            self.assertEqual(self._rounds(1), [other])
            self.assertEqual((_status(queued), _status(other)), ("todo", "running"))

    def test_a_claim_that_slipped_through_is_parked_without_a_failure(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause as P, pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                seed = _create(conn, "[build] seed")
            A.pause_workstream(WS)
            with _board() as conn:
                late = _create(conn, "[build] late")
                claimed = kb.claim_task(conn, late)
                assert claimed is not None
            P.on_task_claimed(task_id=late, run_id=claimed.current_run_id)
            with _board() as conn:
                task = kb.get_task(conn, late)
                assert task is not None
                self.assertEqual((task.status, task.consecutive_failures), ("todo", 0))
            self.assertEqual(_status(seed), "todo")


class TestSpawnRefusalsWhilePaused(unittest.TestCase):
    def test_every_spawn_path_refuses_with_no_card(self):
        from factonio.arena import arena
        from factonio.orchestrator import pause_actions as A, spawn_build_card, spawn_design_card, spawn_verification_pair

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            with _board() as conn:
                _create(conn, "[build] seed")
            decision = A.pause_workstream(WS)["decision_id"]
            calls = {
                "build": lambda: spawn_build_card(entry["slug"], WS, "u", "body"),
                "design": lambda: spawn_design_card(entry["slug"], WS),
                "verify": lambda: spawn_verification_pair(entry["slug"], WS, branch="f", head_sha=SHA_A),
                "arena": lambda: arena.spawn_arena(entry["slug"], WS, "request", candidate_models=PANEL),
            }
            with _board() as conn:
                before = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            for name, call in calls.items():
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, f"paused \\(decision {decision}\\)"):
                    call()
            with _board() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], before)
            self.assertEqual(_rows("spawn_build") + _rows("spawn_verify"), [])

    def test_an_arena_whose_derived_workstream_is_paused_refuses(self):
        from factonio.arena import arena
        from factonio.foundation.validators import make_workstream
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            derived = make_workstream(entry["slug"], label="request")
            with _board() as conn:
                _create(conn, "[build] seed", ws=derived)
            decision = A.pause_workstream(derived)["decision_id"]
            with _board() as conn:
                before = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            with self.assertRaisesRegex(ValueError, f"paused \\(decision {decision}\\)"):
                arena.spawn_arena(entry["slug"], None, "request", candidate_models=PANEL)
            with _board() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], before)

    def test_verify_cli_refuses_and_exits_1(self):
        from factonio.entrypoints.commands_workstreams import handle_verify
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            with _board() as conn:
                _create(conn, "[build] seed")
            A.pause_workstream(WS)
            args = argparse.Namespace(repo=entry["slug"], workstream=WS, pr_number=None, branch="f", head_sha=SHA_A,
                                      base_branch=None, impl_card_id=None, run_hint=None, rigor=None,
                                      gate_verify_on_ci=None, mechanical_only=False, has_ui=None, unit=None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
                handle_verify(args, True, PLUGIN_ROOT)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("is paused", json.loads(out.getvalue())["error"])


def _claim(conn: Any, task_id: str) -> tuple[str, int]:
    from hermes_cli import kanban_db as kb

    claimed = kb.claim_task(conn, task_id)
    assert claimed is not None
    return task_id, int(claimed.current_run_id)


def _count() -> int:
    """Work Cards (the pause's own hold Card has no assignee)."""
    with _board() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks WHERE COALESCE(assignee, '') != ''").fetchone()[0])


class TestOneCardCreationPoint(unittest.TestCase):
    """`create_workstream_task` is the only Card creation point: it needs `kanban_spawn_lock` and refuses a paused or
    resume-incomplete Workstream there, so a pause recorded between any spawn path's preflight and its Cards creates
    zero Cards."""

    def test_creation_needs_the_spawn_lock_of_its_own_board(self):
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation.store_kanban import (
            CardCreationRefused,
            create_workstream_task,
            open_board,
            resolve_kanban_db_path,
        )

        with isolated_hermes_home(stores=True) as home:
            with _board() as conn:
                with self.assertRaisesRegex(CardCreationRefused, "kanban_spawn_lock"):
                    create_workstream_task(conn, workstream=WS, title="[build] unlocked", assignee="factonio")
                with kanban_spawn_lock(home / "other" / "kanban.db"), \
                        self.assertRaisesRegex(CardCreationRefused, "kanban_spawn_lock"):
                    create_workstream_task(conn, workstream=WS, title="[build] another board's lock",
                                           assignee="factonio")
            with kanban_spawn_lock(resolve_kanban_db_path(None)), _board() as conn, \
                    self.assertRaisesRegex(CardCreationRefused, "open_board"):
                create_workstream_task(conn, workstream=WS, title="[build] create-capable", assignee="factonio")
            self.assertEqual(_count(), 0)
            with kanban_spawn_lock(resolve_kanban_db_path(None)), open_board() as conn:
                create_workstream_task(conn, workstream=WS, title="[build] locked", assignee="factonio")
            self.assertEqual(_count(), 1)

    def test_only_the_pause_hold_is_exempt_and_an_unreadable_or_missing_gate_refuses(self):
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as sk
        from factonio.foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX
        from factonio.orchestrator import pause_actions as A

        hold = {"title": "[pause] x", "initial_status": "blocked", "idempotency_key": f"{PAUSE_HOLD_KEY_PREFIX}d_x:9"}
        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _create(conn, "[build] seed")
            decision = A.pause_workstream(WS)["decision_id"]
            before = _count()
            with kanban_spawn_lock(sk.resolve_kanban_db_path(None)), sk.open_board() as conn:
                with self.assertRaisesRegex(sk.CardCreationRefused, f"paused \\(decision {decision}\\)"):
                    sk.create_workstream_task(conn, workstream=WS, title="[build] late", assignee="factonio")
                for bad in ({"assignee": "factonio"}, {"initial_status": "ready"}, {"idempotency_key": "other"}):
                    with self.subTest(bad=bad), self.assertRaisesRegex(sk.CardCreationRefused, "hold exemption"):
                        sk.create_workstream_task(conn, workstream=WS, pause_hold=True, **{**hold, **bad})
                self.assertEqual(_count(), before)
                self.assertTrue(sk.create_workstream_task(conn, workstream=WS, pause_hold=True, **hold))
                for gate, error in (([], "no pause gate"), ([mock.Mock(side_effect=OSError("disk"))], "cannot be read")):
                    with self.subTest(error=error), mock.patch.object(sk, "_CARD_GATE", gate), \
                            self.assertRaisesRegex(sk.CardCreationRefused, error):
                        sk.create_workstream_task(conn, workstream=OTHER, title="[build] other", assignee="factonio")
            self.assertEqual(_count(), before)

    def test_a_failed_pause_state_read_raises_the_retryable_state_unknown_error(self):
        """Regression (Code Check rejects t_74893a9d, t_6ae9666b): it was a plain refusal resume treated as final."""
        import sqlite3

        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as sk
        from factonio.orchestrator import pause as P

        with isolated_hermes_home(stores=True):
            with kanban_spawn_lock(sk.resolve_kanban_db_path(None)), sk.open_board() as conn, \
                    mock.patch.object(P, "latest_pause_rows", side_effect=sqlite3.OperationalError("busy")), \
                    self.assertRaisesRegex(sk.CardStateUnknown, "state_unknown") as caught:
                sk.create_workstream_task(conn, workstream=WS, title="[build] x", assignee="factonio")
            self.assertIsInstance(caught.exception, sk.CardCreationRefused)  # spawn paths keep their refusal text
            self.assertEqual(_count(), 0)

    def test_only_start_creates_a_missing_trail_and_only_with_its_entry_before_its_first_card(self):
        from factonio import trail
        from factonio.orchestrator import pause_actions as A, spawn_build_card, start_workstream

        with isolated_hermes_home(stores=True) as home:
            entry = _register_repo(home)[1]
            path = trail.trail_db_path()
            path.unlink()  # a fresh install: an initialized board, no Factonio Card, no trail.db
            for refused in (lambda: A.pause_workstream(WS), lambda: A.resume_workstream(WS)):
                self.assertEqual(refused()["blocked_by"], "state_unknown")
            with self.assertRaisesRegex(ValueError, "state_unknown"):
                spawn_build_card(entry["slug"], WS, "u", "body")
            self.assertEqual((_count(), path.exists()), (0, False))
            started = start_workstream(entry["slug"], "Fresh", mode="quick")
            rows = trail.query_decisions(limit=50)
            self.assertEqual([(r["decision"], r["card_id"]) for r in rows], [("start_workstream", started["task_id"])])
            self.assertEqual(_count(), 1)
            path.unlink()  # its Cards are on the board, its Trail entries are gone: lost state, never "never paused"
            ws = started["workstream"]
            with self.assertRaisesRegex(ValueError, "state_unknown"):
                spawn_build_card(entry["slug"], ws, "u", "body")
            with self.assertRaisesRegex(ValueError, "state_unknown"):
                start_workstream(entry["slug"], "Again", mode="quick")
            self.assertEqual((A.pause_workstream(ws)["blocked_by"], _count(), path.exists()), ("state_unknown", 1, False))

    def test_a_missing_or_unreadable_trail_refuses_every_card_including_a_workstreams_first(self):
        """Regression (Behavior Check reject t_920c004a): no first-Card exception."""
        from factonio import trail
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as sk

        for damage in ("missing", "directory", "garbage"):
            with self.subTest(damage=damage), isolated_hermes_home(stores=True):
                with _board() as conn:
                    _create(conn, "[build] seed")
                path = trail.trail_db_path()
                path.unlink()
                if damage == "directory":
                    path.mkdir()
                elif damage == "garbage":
                    path.write_bytes(b"not a database" * 100)
                with kanban_spawn_lock(sk.resolve_kanban_db_path(None)), sk.open_board() as conn:
                    for ws in (WS, OTHER):  # OTHER has no Card on the board
                        with self.assertRaisesRegex(sk.CardCreationRefused, "state_unknown"):
                            sk.create_workstream_task(conn, workstream=ws, title="[build] late", assignee="factonio")
                self.assertEqual(_count(), 1)
                self.assertEqual(os.path.lexists(path), damage != "missing", "the Trail is never created")

    @contextlib.contextmanager
    def _paused_at_lock(self, module: Any, ws: str = WS) -> Iterator[None]:
        """Record the owner's pause right before ``module`` takes `kanban_spawn_lock`: after every preflight."""
        from factonio.config import config
        from factonio.orchestrator import pause_actions as A

        real = config.kanban_spawn_lock

        @contextlib.contextmanager
        def pause_then_lock(path: Any) -> Iterator[None]:
            self.assertTrue(A.pause_workstream(ws)["ok"])
            with real(path):
                yield

        with mock.patch.object(module, "kanban_spawn_lock", pause_then_lock):
            yield

    def _refused_with_no_card(self, call: Any, ws: str = WS) -> None:
        before = _count()
        with self.assertRaisesRegex(ValueError, "is paused \\(decision d_"):
            call()
        self.assertEqual((_count(), _rows("pause_workstream", ws)[0]["result"]), (before, "paused"))

    def test_a_pause_between_preflight_and_creation_creates_no_build_design_or_start_card(self):
        from factonio.foundation.validators import make_workstream
        from factonio.orchestrator import build, design, spawn_build_card, spawn_design_card, start, start_workstream

        paths = {
            "build": (build, lambda slug: spawn_build_card(slug, WS, "u", "body")),
            "design": (design, lambda slug: spawn_design_card(slug, WS)),
            "start": (start, lambda slug: start_workstream(slug, "request", issue_number=7)),
        }
        for name, (module, call) in paths.items():
            with self.subTest(path=name), isolated_hermes_home(stores=True) as home:
                _repo, entry = _register_repo(home)
                ws = make_workstream(entry["slug"], issue_number=7) if name == "start" else WS
                with _board() as conn:
                    _create(conn, "[build] seed", ws=ws)
                with self._paused_at_lock(module, ws):
                    self._refused_with_no_card(partial(call, entry["slug"]), ws)
                self.assertEqual(_rows("spawn_build", ws) + _rows("spawn_design", ws) + _rows("start_workstream", ws),
                                 [])

    def test_start_records_its_trail_entry_before_its_first_card(self):
        from factonio import trail
        from factonio.orchestrator import start_workstream

        with isolated_hermes_home(stores=True) as home:
            entry = _register_repo(home)[1]
            real, seen = trail.log_decision, []

            def log(*args: Any, **kwargs: Any) -> Any:
                with _board() as other:  # what any other reader of the board sees while the row is written
                    seen.append(other.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
                return real(*args, **kwargs)

            with mock.patch("factonio.trail.log_decision", side_effect=log):
                started = start_workstream(entry["slug"], "Ordered", mode="quick")
            [row] = _rows("start_workstream", started["workstream"])
            self.assertEqual((seen, _count(), row["card_id"]), ([0], 1, started["task_id"]))

    def test_an_unreadable_or_missing_trail_refuses_a_workstreams_first_build_card(self):
        """Regression (Behavior Check reject t_920c004a): with a corrupt trail.db, `start --mode quick` created a
        ready Build Card for a Workstream that had no Card yet."""
        from factonio import trail
        from factonio.orchestrator import start_workstream

        for damage in ("garbage", "missing"):
            with self.subTest(damage=damage), isolated_hermes_home(stores=True) as home:
                entry = _register_repo(home)[1]
                with _board() as conn:
                    _create(conn, "[build] elsewhere", ws=OTHER)
                path = trail.trail_db_path()
                path.unlink()
                if damage == "garbage":
                    path.write_bytes(b"not a database" * 100)
                with self.assertRaisesRegex(ValueError, "state_unknown"):
                    start_workstream(entry["slug"], "Add beta", mode="quick")
                self.assertEqual((_count(), os.path.lexists(path)), (1, damage == "garbage"))

    def test_a_pause_during_arena_preparation_creates_no_card(self):
        """Regression (Code Check reject t_e55fb3e5): the pause lands right after the real validation returns."""
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                self._arena_paused_after_validation(explicit)

    def _arena_paused_after_validation(self, explicit: bool) -> None:
        from factonio.arena import arena
        from factonio.foundation.validators import make_workstream
        from factonio.orchestrator import pause_actions as A

        real = arena.validate_spawn_arena
        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            ws = WS if explicit else make_workstream(entry["slug"], label="request")
            with _board() as conn:
                _create(conn, "[build] seed", ws=ws)

            def validate_then_pause(*args: Any, **kwargs: Any) -> Any:
                spec = real(*args, **kwargs)
                self.assertTrue(A.pause_workstream(ws)["ok"])
                return spec

            with mock.patch.object(arena, "validate_spawn_arena", side_effect=validate_then_pause):
                self._refused_with_no_card(lambda: arena.spawn_arena(
                    entry["slug"], ws if explicit else None, "request", candidate_models=PANEL), ws)
            self.assertEqual(_rows("spawn_arena", ws), [])
            self.assertEqual(list((home / "plugin-data").rglob("manifest.json")), [])

    def test_a_pause_before_a_deferred_arena_judge_creates_no_card(self):
        from hermes_cli import kanban_db as kb

        from factonio.arena import arena

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            res = arena.spawn_arena(entry["slug"], WS, "request", candidate_models=PANEL, auto_judge=False)
            with _board() as conn:
                for card in res["candidate_task_ids"]:
                    kb.complete_task(conn, card, result="ok", summary="done", force=True)
            with self._paused_at_lock(arena):
                self._refused_with_no_card(lambda: arena.evaluate_arena(
                    arena_id=res["arena_id"], spawn_judge=True, judge_model="google/gemini-2.5-pro"))
            self.assertIsNone(arena.evaluate_arena(arena_id=res["arena_id"])["judge"])

    def test_a_pause_during_the_gate_creates_no_specialist_card(self):
        from factonio import orchestrator
        from factonio.config.config import list_repos, save_repos_store
        from factonio.orchestrator import pause_actions as A
        from tests._mechanical_verify import skipped_mechanical_verify

        reviewer = {"id": "maint", "name": "Maintainability", "role": "required", "brief": "Flag duplication.",
                    "model": None}
        with isolated_hermes_home(stores=True) as home:
            repo, entry = _register_repo(home)
            _git(repo, "checkout", "-q", "-b", "feat", "main")
            (repo / "f.txt").write_text("1")
            head = _commit_all(repo, "f")
            _git(repo, "checkout", "-q", "main")
            repos = list_repos()
            repos[entry["slug"]]["specialist_reviewers"] = [reviewer]
            save_repos_store(repos)
            with _board() as conn:
                _create(conn, "[build] seed")

            def gate(*args: Any, **kwargs: Any) -> dict[str, Any]:
                self.assertTrue(A.pause_workstream(WS)["ok"])
                return skipped_mechanical_verify(*args, **kwargs)

            with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=gate):
                self._refused_with_no_card(lambda: orchestrator.spawn_verification_pair(
                    entry["slug"], WS, branch="feat", head_sha=head, base_branch="main"))
            self.assertEqual(_rows("spawn_verify"), [])


class TestResumeIsIdempotent(unittest.TestCase):
    def test_concurrent_and_repeated_resume_record_one_row(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            A.pause_workstream(WS)
            results = _run_concurrently(*[partial(A.resume_workstream, WS)] * 4)
            again = A.resume_workstream(WS)
            self.assertEqual(len(_rows("resume_workstream")), 1)
            self.assertEqual(sorted(r["already_resumed"] for r in results), [False, True, True, True])
            self.assertEqual({r["decision_id"] for r in [*results, again]}, {_rows("resume_workstream")[0]["id"]})
            self.assertEqual(_status(queued), "ready")
            self.assertTrue(A.pause_workstream(WS)["ok"])
            self.assertEqual(len(_rows("pause_workstream")), 2)  # a new pause after a resume is a new row

    def test_a_crash_after_the_resume_row_stays_incomplete_until_the_owner_resumes_again(self):
        from factonio.orchestrator import pause_actions as A, pause_reconcile as R, spawn_build_card
        from factonio.orchestrator.panel import workstream_status

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with mock.patch.object(A, "release_holds", side_effect=RuntimeError("crash")), \
                    self.assertRaisesRegex(RuntimeError, "crash"):
                A.resume_workstream(WS)
            with _board() as conn:
                late = _create(conn, "[build] created after the crash")
            for _ in range(3):
                R.on_dispatch_tick()
                R.on_task_completed(task_id=late)
            self.assertEqual((len(_rows("resume_workstream")), _status(queued), _status(late)), (1, "todo", "todo"))
            st = workstream_status(workstream=WS)
            self.assertEqual((st["paused"], st["resume_incomplete"], st["pause_status"]),
                             (False, True, "Resume incomplete"))
            with self.assertRaisesRegex(ValueError, "incomplete resume"):
                spawn_build_card(entry["slug"], WS, "u", "body")
            again = A.resume_workstream(WS)
            self.assertEqual((again["already_resumed"], again["resume_incomplete"]), (True, False))
            self.assertEqual((_status(queued), _status(late), len(_rows("resume_workstream"))), ("ready", "ready", 1))
            self.assertIsNone(workstream_status(workstream=WS)["pause_status"])

    def test_a_crash_before_the_hold_card_is_repaired(self):
        from factonio.orchestrator import pause_actions as A, pause_reconcile as R

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            with mock.patch.object(A, "hold_cards", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
                A.pause_workstream(WS)
            self.assertEqual((len(_rows("pause_workstream")), _status(queued)), (1, "ready"))
            R.on_dispatch_tick()
            self.assertEqual(_status(queued), "todo")

    @staticmethod
    def _pause_blocked_cards() -> tuple[list[str], str]:
        from hermes_cli import kanban_db as kb

        with _board() as conn:
            cards = [_create(conn, f"[build] stopped {i}") for i in range(2)]
            other = _create(conn, "[build] owner question")
            for card in cards:
                kb.block_task(conn, card, kind="needs_input", reason=f"workstream_paused: feat@{SHA_A}")
            kb.block_task(conn, other, kind="needs_input", reason="needs the owner's choice")
        return cards, other

    def test_a_crash_between_unblocks_is_finished_only_by_the_next_resume(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R

        real = kb.unblock_task
        with isolated_hermes_home(stores=True):
            cards, other = self._pause_blocked_cards()
            A.pause_workstream(WS)
            calls: list[str] = []

            def crash_on_second(conn: Any, task_id: str) -> bool:
                calls.append(task_id)
                if len(calls) == 2:
                    raise RuntimeError("crash between unblocks")
                return real(conn, task_id)

            with mock.patch.object(kb, "unblock_task", side_effect=crash_on_second), \
                    self.assertRaisesRegex(RuntimeError, "between unblocks"):
                A.resume_workstream(WS)
            with _board() as conn:
                self.assertTrue(P.open_hold_ids(conn, WS))  # the hold outlives an unfinished unblock
            self.assertEqual(sorted(_status(c) for c in cards), ["blocked", "todo"])
            R.on_dispatch_tick()  # ticks never finish the resume
            self.assertEqual(sorted(_status(c) for c in cards), ["blocked", "todo"])
            again = A.resume_workstream(WS)
            self.assertEqual([_status(c) for c in [*cards, other]], ["ready", "ready", "blocked"])
            self.assertEqual((again["already_resumed"], again["resume_incomplete"]), (True, False))
            with _board() as conn:
                self.assertEqual(P.open_hold_ids(conn, WS), [])


class TestOneBoardLockDecides(unittest.TestCase):
    """Pause, resume, the claim hook and tick reconciliation decide from the pause / resume row read under the board
    lock, so none acts on a row another one has already superseded."""

    def test_a_tick_that_read_the_pause_before_a_resume_finished_does_not_re_hold(self):
        from factonio.orchestrator import pause_actions as A, pause_reconcile as R
        from factonio.orchestrator.panel import workstream_status

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                card = _create(conn, "[build] queued")
            A.pause_workstream(WS)
            read, proceed, errors = threading.Event(), threading.Event(), []
            real = R.all_latest_pause_rows

            def slow_first_read() -> Any:
                rows = real()
                if not read.is_set():
                    read.set()
                    proceed.wait(20)
                return rows

            def tick() -> None:
                try:
                    R.reconcile_holds()
                except BaseException as exc:  # surfaced below
                    errors.append(exc)

            with mock.patch.object(R, "all_latest_pause_rows", side_effect=slow_first_read):
                thread = threading.Thread(target=tick)
                thread.start()
                self.assertTrue(read.wait(20))  # the tick has read the pause row and has not locked yet
                res = A.resume_workstream(WS)
                proceed.set()
                thread.join(20)
            self.assertEqual((errors, res["resume_incomplete"]), ([], False))
            self.assertEqual((_status(card), workstream_status(workstream=WS)["pause_status"]), ("ready", None))

    def test_every_pause_or_resume_row_that_decides_is_read_under_the_board_lock(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R

        locked: dict[str, list[bool]] = {"latest": [], "all": []}
        real_latest, real_all = P.latest_pause_rows, R.all_latest_pause_rows

        def latest(*args: Any, **kw: Any) -> Any:
            locked["latest"].append(bool(getattr(P._LOCAL, "held", False)))
            return real_latest(*args, **kw)

        def every(*args: Any, **kw: Any) -> Any:
            locked["all"].append(bool(getattr(P._LOCAL, "held", False)))
            return real_all(*args, **kw)

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                running = _create(conn, "[build] running")
                run_id = kb.claim_task(conn, running).current_run_id
                _create(conn, "[build] queued")
            with mock.patch.object(P, "latest_pause_rows", side_effect=latest), \
                    mock.patch.object(R, "all_latest_pause_rows", side_effect=every):
                A.pause_workstream(WS)
                self.assertTrue(P.park_claim(running, run_id))
                R.reconcile_holds()
                A.resume_workstream(WS)
            self.assertTrue(locked["latest"] and all(locked["latest"]), locked)
            self.assertEqual(locked["all"], [False, True])  # the unlocked read is only the never-paused hint


class TestPauseIsBoardScoped(unittest.TestCase):
    """Regression (Code Check rejects t_6ae9666b, t_74893a9d): a pause held another board that resume never
    released. The pause entry records its board; holds live and are released only there."""

    def test_holds_are_created_and_released_only_on_the_pause_board(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as sk
        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R

        with isolated_hermes_home(stores=True):
            create_board("other")
            with _board() as conn:
                held = _create(conn, "[build] board A")
            with connect_closing(board="other") as conn:
                elsewhere = _create(conn, "[build] board B")
            paused = A.pause_workstream(WS)
            [row] = _rows("pause_workstream")
            self.assertEqual(row["evidence"]["board"], os.path.realpath(sk.resolve_kanban_db_path(None)))
            again = A.pause_workstream(WS, board="other")
            self.assertEqual((again["already_paused"], again["decision_id"]), (True, paused["decision_id"]))
            self.assertEqual(R.reconcile_holds(board="other"), {"held": []})
            with connect_closing(board="other") as conn:
                self.assertEqual((P.open_hold_ids(conn, WS), kb.get_task(conn, elsewhere).status), ([], "ready"))
                run_id = kb.claim_task(conn, elsewhere).current_run_id
            self.assertFalse(P.park_claim(elsewhere, run_id, board="other"))
            with kanban_spawn_lock(sk.resolve_kanban_db_path("other")), sk.open_board("other") as conn, \
                    self.assertRaisesRegex(sk.CardCreationRefused, "is paused"):
                sk.create_workstream_task(conn, workstream=WS, title="[build] late", assignee="factonio")
            wrong = A.resume_workstream(WS, board="other")
            self.assertEqual((wrong["ok"], _rows("resume_workstream"), _status(held)), (False, [], "todo"))
            self.assertIn("board", wrong["error"])
            done = A.resume_workstream(WS)
            self.assertEqual((done["ok"], done["resume_incomplete"], _status(held)), (True, False, "ready"))
            self.assertEqual(_rows("resume_workstream")[0]["evidence"]["board"], row["evidence"]["board"])
            self.assertEqual(R.reconcile_holds(board="other"), {"held": []})
            with connect_closing(board="other") as conn:
                self.assertEqual(P.open_hold_ids(conn, WS), [])
            moved = A.pause_workstream(WS, board="other")  # after a finished resume any board may pause anew
            [row] = [r for r in _rows("pause_workstream") if r["id"] == moved["decision_id"]]
            self.assertEqual((moved["already_paused"], row["evidence"]["board"]),
                             (False, os.path.realpath(sk.resolve_kanban_db_path("other"))))
            self.assertEqual((R.reconcile_holds(), _status(held)), ({"held": []}, "ready"))

    def test_an_unfinished_resume_on_its_board_refuses_creation_everywhere(self):
        from hermes_cli.kanban_db_boards import create_board

        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as sk
        from factonio.orchestrator import pause_actions as A
        from factonio.orchestrator.panel import workstream_status

        with isolated_hermes_home(stores=True):
            create_board("other")
            with _board() as conn:
                _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with mock.patch.object(A, "release_holds", side_effect=RuntimeError("crash")), \
                    self.assertRaisesRegex(RuntimeError, "crash"):
                A.resume_workstream(WS)
            with kanban_spawn_lock(sk.resolve_kanban_db_path("other")), sk.open_board("other") as conn, \
                    self.assertRaisesRegex(sk.CardCreationRefused, "incomplete resume"):
                sk.create_workstream_task(conn, workstream=WS, title="[build] late", assignee="factonio")
            self.assertFalse(A.pause_workstream(WS, board="other")["ok"])
            self.assertEqual(len(_rows("pause_workstream")), 1)
            self.assertEqual(workstream_status(workstream=WS, board="other")["pause_status"], "Resume incomplete")


class TestResumeInvalidatesStaleEvidence(unittest.TestCase):
    def test_moved_head_is_archived_current_head_released_and_missing_verification_started(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A
        from factonio.verification.pause import INVALIDATED_REASON

        with isolated_hermes_home(stores=True) as home:
            repo, entry = _register_repo(home)
            heads = {}
            for branch in ("feat/a", "feat/b", "feat/c"):
                _git(repo, "checkout", "-q", "-b", branch, "main")
                (repo / f"{branch[-1]}.txt").write_text("1")
                heads[branch] = _commit_all(repo, branch)
            with _board() as conn:
                build = _create(conn, "[build] c", body="## Factonio Build Card\n- Unit: `api-guards`\n")
                kb.claim_task(conn, build)
                stale = _verify_card(conn, entry, "feat/a", heads["feat/a"])
                current = _verify_card(conn, entry, "feat/b", heads["feat/b"])
            A.pause_workstream(WS)
            _git(repo, "checkout", "-q", "feat/a")
            (repo / "a.txt").write_text("2")
            _commit_all(repo, "a2")
            _git(repo, "checkout", "-q", "main")
            with _board() as conn:
                kb.complete_task(conn, build, result="ok", summary="done", force=True, metadata={
                    "branch": "feat/c", "head_sha": heads["feat/c"], "base_branch": "main", "repo": entry["repo"]})
            calls: list[dict[str, Any]] = []

            def spawn(repo_spec: str, ws: str, **kw: Any) -> dict[str, Any]:
                calls.append({"repo": repo_spec, "ws": ws, **kw})
                return _fake_round(entry, kw)

            with mock.patch("factonio.orchestrator.spawn_verification_pair", side_effect=spawn):
                res = A.resume_workstream(WS)
                again = A.resume_workstream(WS)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["invalidated"], [{"card_id": stale, "reason": INVALIDATED_REASON}])
            self.assertIn(current, res["released"])
            self.assertEqual((_status(stale), _status(current)), ("archived", "ready"))
            self.assertEqual([(c["branch"], c["head_sha"], c["impl_card_id"], c["unit"]) for c in calls],
                             [("feat/c", heads["feat/c"], build, "api-guards")])
            self.assertEqual([c["phase"] for c in res["started"]], ["verify-code", "verify-behavior"])
            self.assertEqual((again["already_resumed"], again["started"]), (True, []))

    def test_unresolvable_head_refuses_and_stays_paused(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True) as home:
            _repo, entry = _register_repo(home)
            with _board() as conn:
                held = _verify_card(conn, entry, "gone/branch", SHA_A)
            A.pause_workstream(WS)
            res = A.resume_workstream(WS)
            self.assertEqual((res["ok"], res["blocked_by"], res["paused"]), (False, "state_unknown", True))
            self.assertEqual((_rows("resume_workstream"), _status(held)), ([], "todo"))
            self.assertIn("is paused", str(self._spawn_refusal(entry)))

    def test_unreadable_trail_refuses_resume(self):
        from factonio.orchestrator import pause as P, pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with mock.patch.object(P, "latest_pause_rows", side_effect=OSError("disk")):
                res = A.resume_workstream(WS)
            self.assertEqual((res["ok"], res.get("blocked_by")), (False, "state_unknown"))

    def test_a_missing_board_refuses_pause_resume_hooks_and_creation_without_creating_it(self):
        """Regression (Code Check reject t_606f147f): resume used to re-create a missing kanban.db, record its
        decision and let a ready Build Card through."""
        from factonio.foundation import store_kanban as sk
        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R

        with isolated_hermes_home(stores=True) as home:
            entry = _register_repo(home)[1]
            with _board() as conn:
                seed = _create(conn, "[build] seed")
            paused = A.pause_workstream(WS)
            board = sk.resolve_kanban_db_path(None)
            moved = board.with_name("kanban.db.away")
            board.rename(moved)
            rows = _rows("pause_workstream") + _rows("resume_workstream")
            for res in (A.resume_workstream(WS), A.pause_workstream(OTHER)):
                self.assertEqual((res["ok"], res["blocked_by"]), (False, "state_unknown"), res)
                self.assertIn("kanban.db is missing", res["error"])
            R.reconcile_holds()
            R.on_task_completed(task_id=seed)
            self.assertFalse(P.park_claim(seed, 1))
            self.assertIn("state_unknown: the board kanban.db is missing", str(self._spawn_refusal(entry)))
            self.assertFalse(os.path.lexists(board), "a missing kanban.db is never created")
            self.assertEqual(_rows("pause_workstream") + _rows("resume_workstream"), rows)
            moved.rename(board)
            self.assertEqual((_status(seed), P.latest_state(WS)["decision"]["id"]), ("todo", paused["decision_id"]))

    def test_a_missing_trail_keeps_a_paused_workstream_held_and_refuses_resume(self):
        """Regression (Code Check reject t_606f147f): a deleted trail.db read as "never paused", so resume reported
        ``already_resumed`` and a ready Build Card was created while the hold Card stayed open."""
        from factonio import trail
        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R

        with isolated_hermes_home(stores=True) as home:
            entry = _register_repo(home)[1]
            with _board() as conn:
                seed = _create(conn, "[build] seed")
            A.pause_workstream(WS)
            [hold] = self._open_holds()
            trail.trail_db_path().rename(trail.trail_db_path().with_name("trail.db.away"))
            res = A.resume_workstream(WS)
            self.assertEqual((res["ok"], res["blocked_by"], res["paused"]), (False, "state_unknown", True), res)
            self.assertEqual(A.pause_workstream(WS)["blocked_by"], "state_unknown")
            self.assertIn("state_unknown", str(self._spawn_refusal(entry)))
            with _board() as conn:
                late = _create(conn, "[build] late")  # a raw writer the Factonio gates do not cover
            self.assertEqual(R.reconcile_holds(), {"held": [WS]})  # the open hold still holds it
            self.assertEqual((_status(seed), _status(late), self._open_holds()), ("todo", "todo", [hold]))
            self.assertFalse(trail.trail_db_path().exists(), "a missing trail.db is never created")
            with _board() as conn:
                claimed = _claim(conn, _create(conn, "[build] slipped"))
            self.assertTrue(P.park_claim(claimed[0], claimed[1]))

    @staticmethod
    def _open_holds() -> list[str]:
        with _board() as conn:
            return [r[0] for r in conn.execute("SELECT id FROM tasks WHERE idempotency_key LIKE 'factonio-pause:%' "
                                               "AND status NOT IN ('done', 'archived')")]

    @staticmethod
    def _held_check_then_crash(home: Path) -> tuple[Path, dict[str, Any], str]:
        """A held Code Check at the head of ``feat/v``, then a resume that crashes right after its row."""
        from factonio.orchestrator import pause_actions as A

        repo, entry = _register_repo(home)
        _git(repo, "checkout", "-q", "-b", "feat/v", "main")
        (repo / "v.txt").write_text("1")
        with _board() as conn:
            check = _verify_card(conn, entry, "feat/v", _commit_all(repo, "v1"))
        A.pause_workstream(WS)
        with mock.patch.object(A, "finish_resume", side_effect=RuntimeError("crash")), \
                contextlib.suppress(RuntimeError):
            A.resume_workstream(WS)
        assert _status(check) == "todo"
        return repo, entry, check

    def test_a_rerun_discards_a_held_check_whose_branch_moved_after_the_resume_row(self):
        from factonio.orchestrator import pause_actions as A
        from factonio.verification.pause import INVALIDATED_REASON

        with isolated_hermes_home(stores=True) as home:
            repo, _entry, check = self._held_check_then_crash(home)
            (repo / "v.txt").write_text("2")
            _commit_all(repo, "v2")
            res = A.resume_workstream(WS)
            self.assertEqual((_status(check), res["resume_incomplete"], res["already_resumed"]), ("archived", False, True))
            self.assertEqual(res["invalidated"], [{"card_id": check, "reason": INVALIDATED_REASON}])
            self.assertNotIn(check, res["released"])

    def test_a_rerun_with_an_unresolvable_held_head_refuses_and_stays_incomplete(self):
        from factonio.orchestrator import pause_actions as A
        from factonio.orchestrator.panel import workstream_status

        with isolated_hermes_home(stores=True) as home:
            repo, _entry, check = self._held_check_then_crash(home)
            _git(repo, "checkout", "-q", "main")
            _git(repo, "branch", "-q", "-D", "feat/v")
            res = A.resume_workstream(WS)
            self.assertEqual((res["ok"], res["blocked_by"], res["resume_incomplete"]), (False, "state_unknown", True))
            self.assertEqual((_status(check), workstream_status(workstream=WS)["pause_status"]),
                             ("todo", "Resume incomplete"))
            self.assertEqual(len(_rows("resume_workstream")), 1)

    def test_a_branch_moving_while_verification_starts_is_discarded_at_release(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True) as home:
            repo, entry = _register_repo(home)
            heads = {}
            for branch in ("feat/v", "feat/c"):
                _git(repo, "checkout", "-q", "-b", branch, "main")
                (repo / f"{branch[-1]}.txt").write_text("1")
                heads[branch] = _commit_all(repo, branch)
            _git(repo, "checkout", "-q", "feat/v")
            with _board() as conn:
                check = _verify_card(conn, entry, "feat/v", heads["feat/v"])
                build = _create(conn, "[build] c")
                kb.claim_task(conn, build)
            A.pause_workstream(WS)
            with _board() as conn:
                kb.complete_task(conn, build, result="ok", summary="done", force=True, metadata={
                    "branch": "feat/c", "head_sha": heads["feat/c"], "base_branch": "main", "repo": entry["repo"]})

            def spawn(repo_spec: str, ws: str, **kw: Any) -> dict[str, Any]:
                (repo / "v.txt").write_text("2")  # the held check's branch moves after the plan released it
                _commit_all(repo, "v2")
                return _fake_round(entry, kw)

            with mock.patch("factonio.orchestrator.spawn_verification_pair", side_effect=spawn):
                res = A.resume_workstream(WS)
            self.assertEqual((_status(check), res["resume_incomplete"]), ("archived", False))
            self.assertEqual([i["card_id"] for i in res["invalidated"]], [check])

    @staticmethod
    def _spawn_refusal(entry: dict[str, Any]) -> Any:
        from factonio.orchestrator import spawn_build_card

        try:
            spawn_build_card(entry["slug"], WS, "u", "b")
        except ValueError as exc:
            return exc
        return None


class TestResumeRecoversExactlyOnce(unittest.TestCase):
    """A Build finishes during the pause; resume must start its Verification once, for its live head, whatever
    crashes in between, and never for a head that moved or under another Unit's check."""

    @contextlib.contextmanager
    def _paused_with_finished_build(self) -> Iterator[dict[str, Any]]:
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True) as home:
            repo, entry = _register_repo(home)
            _git(repo, "checkout", "-q", "-b", "feat/c", "main")
            (repo / "c.txt").write_text("1")
            head = _commit_all(repo, "c")
            _git(repo, "checkout", "-q", "main")
            with _board() as conn:
                build = _create(conn, "[build] c", body="## Factonio Build Card\n- Unit: `unit-a`\n")
                kb.claim_task(conn, build)
                queued = _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with _board() as conn:
                kb.complete_task(conn, build, result="ok", summary="done", force=True, metadata={
                    "branch": "feat/c", "head_sha": head, "base_branch": "main", "repo": entry["repo"]})
            calls: list[dict[str, Any]] = []

            def spawn(repo_spec: str, ws: str, **kw: Any) -> dict[str, Any]:
                calls.append({"repo": repo_spec, "ws": ws, **kw})
                return _fake_round(entry, kw)

            with mock.patch("factonio.orchestrator.spawn_verification_pair", side_effect=spawn):
                yield {"repo": repo, "entry": entry, "head": head, "build": build, "queued": queued, "calls": calls}

    @staticmethod
    def _ticks(n: int = 3) -> None:
        from factonio.orchestrator import pause_reconcile as R

        for _ in range(n):
            R.on_dispatch_tick(board=None)

    def _crash_resume_before_finish(self) -> None:
        from factonio.orchestrator import pause_actions as A

        with mock.patch.object(A, "finish_resume", side_effect=RuntimeError("crash")), \
                self.assertRaisesRegex(RuntimeError, "crash"):
            A.resume_workstream(WS)
        self.assertEqual(len(_rows("resume_workstream")), 1)

    def test_ticks_never_finish_a_resume_and_the_next_resume_starts_once(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            self._crash_resume_before_finish()
            self._ticks()
            self.assertEqual((ctx["calls"], _status(ctx["queued"])), ([], "todo"))
            again = A.resume_workstream(WS)
            self.assertEqual([(c["head_sha"], c["unit"], c["impl_card_id"]) for c in ctx["calls"]],
                             [(ctx["head"], "unit-a", ctx["build"])])
            self.assertEqual((again["already_resumed"], again["resume_incomplete"], _status(ctx["queued"])),
                             (True, False, "ready"))
            self.assertEqual([c["phase"] for c in again["started"]], ["verify-code", "verify-behavior"])
            third = A.resume_workstream(WS)
            self.assertEqual((third["already_resumed"], third["started"], len(ctx["calls"])), (True, [], 1))

    def test_a_crash_after_the_start_before_release_starts_nothing_twice(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            with mock.patch.object(A, "release_holds", side_effect=RuntimeError("crash")), \
                    self.assertRaisesRegex(RuntimeError, "crash"):
                A.resume_workstream(WS)
            self._ticks()
            self.assertEqual((len(ctx["calls"]), _status(ctx["queued"])), (1, "todo"))
            A.resume_workstream(WS)
            self.assertEqual((len(ctx["calls"]), _status(ctx["queued"])), (1, "ready"))

    def test_concurrent_finishers_start_one_verification(self):
        from factonio.orchestrator import pause_actions as A, pause_reconcile as R

        with self._paused_with_finished_build() as ctx:
            self._crash_resume_before_finish()
            _run_concurrently(*(partial(A.resume_workstream, WS), R.reconcile_holds) * 2)
            self.assertEqual((len(ctx["calls"]), _status(ctx["queued"])), (1, "ready"))

    def test_another_units_check_at_the_same_commit_does_not_suppress_verification(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            _fake_round(ctx["entry"], {"branch": "feat/c", "head_sha": ctx["head"], "unit": "unit-b"})
            res = A.resume_workstream(WS)
            self.assertEqual([(c["unit"], c["head_sha"]) for c in ctx["calls"]], [("unit-a", ctx["head"])])
            self.assertEqual([c["phase"] for c in res["started"]], ["verify-code", "verify-behavior"])

    def test_a_partial_round_at_the_same_identity_does_not_count_as_started(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            kw = {"branch": "feat/c", "head_sha": ctx["head"], "unit": "unit-a"}
            first = _fake_round(ctx["entry"], kw)
            with _board() as conn:  # its Behavior Check is gone: that round is no longer complete
                kb.archive_task(conn, first["verify_behavior_task_id"])
            A.resume_workstream(WS)
            self.assertEqual([c["head_sha"] for c in ctx["calls"]], [ctx["head"]])

    def test_a_head_move_before_the_rerun_verifies_only_the_current_head(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            self._crash_resume_before_finish()
            _git(ctx["repo"], "checkout", "-q", "feat/c")
            (ctx["repo"] / "c.txt").write_text("2")
            moved = _commit_all(ctx["repo"], "c2")
            _git(ctx["repo"], "checkout", "-q", "main")
            res = A.resume_workstream(WS)
            self._ticks()
            A.resume_workstream(WS)
            self.assertEqual(([c["head_sha"] for c in ctx["calls"]], _status(ctx["queued"])), ([moved], "ready"))
            self.assertEqual((res["resume_incomplete"], len(res["started"])), (False, 2))

    def test_a_finished_resume_replays_nothing_after_archival_and_head_move(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            first = A.resume_workstream(WS)
            self.assertEqual(len(first["started"]), 2)
            with _board() as conn:
                for card in first["started"]:
                    kb.archive_task(conn, card["card_id"])
            _git(ctx["repo"], "checkout", "-q", "feat/c")
            (ctx["repo"] / "c.txt").write_text("2")
            _commit_all(ctx["repo"], "c2")
            again = A.resume_workstream(WS)
            self._ticks()
            self.assertEqual((again["already_resumed"], again["started"], len(ctx["calls"])), (True, [], 1))

    def test_a_pause_after_an_interrupted_resume_carries_its_start_to_the_next_resume(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            self._crash_resume_before_finish()
            self.assertTrue(A.pause_workstream(WS)["ok"])
            self.assertEqual((ctx["calls"], _status(ctx["queued"])), ([], "todo"))
            A.resume_workstream(WS)
            self._ticks()
            A.resume_workstream(WS)
            self.assertEqual([c["head_sha"] for c in ctx["calls"]], [ctx["head"]])
            self.assertEqual(_status(ctx["queued"]), "ready")

    @staticmethod
    def _gate(result: dict[str, Any]) -> Any:
        return mock.patch("factonio.orchestrator.spawn_verification_pair", return_value=result)

    PENDING = {"ok": False, "blocked_by": "mechanical_verification", "mechanical_verify_status": "pending",
               "error": "CI still pending"}

    def test_a_pending_gate_keeps_the_resume_incomplete_until_a_later_resume_starts_it_once(self):
        from factonio.orchestrator import pause_actions as A
        from factonio.orchestrator.panel import workstream_status

        with self._paused_with_finished_build() as ctx:
            with self._gate(self.PENDING) as pending:
                first = A.resume_workstream(WS)
                self._ticks()
            self.assertEqual((first["started"], first["resume_incomplete"], pending.call_count), ([], True, 1))
            self.assertTrue(any("run resume again" in n for n in first["next_steps"]), first["next_steps"])
            self.assertEqual((_status(ctx["queued"]), workstream_status(workstream=WS)["pause_status"]),
                             ("todo", "Resume incomplete"))
            repeat = A.resume_workstream(WS)  # the gate is eligible now
            self.assertEqual([(c["head_sha"], c["unit"]) for c in ctx["calls"]], [(ctx["head"], "unit-a")])
            self.assertEqual((repeat["already_resumed"], repeat["resume_incomplete"], _status(ctx["queued"])),
                             (True, False, "ready"))
            again = A.resume_workstream(WS)
            self._ticks()
            self.assertEqual((again["started"], len(ctx["calls"])), ([], 1))

    def test_a_failed_gate_is_final_and_never_retried(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            with self._gate({"ok": False, "mechanical_verify_status": "fail", "error": "checks failed"}) as failed:
                res = A.resume_workstream(WS)
                self._ticks()
                A.resume_workstream(WS)
            self.assertEqual(failed.call_count, 1)
            self.assertTrue(any("was refused: checks failed" in n for n in res["next_steps"]), res["next_steps"])
            self._ticks()
            self.assertEqual(ctx["calls"], [])

    def test_a_raised_start_is_retried_and_a_validation_refusal_is_final(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            with mock.patch("factonio.orchestrator.spawn_verification_pair", side_effect=OSError("forge down")):
                self.assertTrue(A.resume_workstream(WS)["resume_incomplete"])
            self._ticks()
            self.assertEqual(ctx["calls"], [])
            A.resume_workstream(WS)
            self.assertEqual([c["head_sha"] for c in ctx["calls"]], [ctx["head"]])
        with self._paused_with_finished_build() as ctx:
            with mock.patch("factonio.orchestrator.spawn_verification_pair",
                            side_effect=ValueError("not registered")) as refused:
                res = A.resume_workstream(WS)
                self._ticks()
            self.assertEqual((refused.call_count, ctx["calls"]), (1, []))
            self.assertTrue(any("refused: not registered" in n for n in res["next_steps"]), res["next_steps"])

    def test_a_stale_resume_finish_keeps_a_newer_pauses_hold(self):
        from factonio.orchestrator import pause as P, pause_actions as A

        with self._paused_with_finished_build() as ctx:
            first = A.resume_workstream(WS)
            old = _rows("resume_workstream")[0]
            self.assertTrue(A.pause_workstream(WS)["ok"])
            A.finish_resume(WS, old, [], None)  # a slow finish that read the resume row before this pause
            with _board() as conn:
                self.assertTrue(P.open_hold_ids(conn, WS))
            self.assertEqual((_status(ctx["queued"]), len(first["started"]), len(ctx["calls"])), ("todo", 2, 1))

    def test_a_pause_during_the_start_is_reported_by_the_resume(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            def pause_meanwhile(repo_spec: str, ws: str, **kw: Any) -> dict[str, Any]:
                self.assertTrue(A.pause_workstream(WS)["ok"])
                return {"ok": False, "error": "paused meanwhile"}

            with mock.patch("factonio.orchestrator.spawn_verification_pair", side_effect=pause_meanwhile):
                res = A.resume_workstream(WS)
            newer = A.pause_workstream(WS)  # already paused: names the pause that superseded this resume
            self.assertEqual((res["paused"], res["paused_by"], _status(ctx["queued"])),
                             (True, newer["decision_id"], "todo"))
            self.assertEqual(len(_rows("pause_workstream")), 2)

    def test_each_branch_head_is_resolved_once_per_resume_pass(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            with _board() as conn:  # two held checks of the finished Build's branch
                for _ in range(2):
                    _verify_card(conn, ctx["entry"], "feat/c", ctx["head"])
            with mock.patch.object(A, "live_head", wraps=A.live_head) as heads:
                res = A.resume_workstream(WS)
            self.assertEqual(res["resume_incomplete"], False)
            self.assertEqual(heads.call_count, 2)  # one branch, two passes (plan, then the re-check at release)

    def test_a_pending_start_survives_a_new_pause_and_starts_once_after_it(self):
        from factonio.orchestrator import pause_actions as A

        with self._paused_with_finished_build() as ctx:
            with self._gate(self.PENDING):
                A.resume_workstream(WS)
                time.sleep(1.1)  # Kanban stamps whole seconds: the Build finished before this second pause
                self.assertTrue(A.pause_workstream(WS)["ok"])
            self._ticks()  # paused: nothing starts
            self.assertEqual(ctx["calls"], [])
            res = A.resume_workstream(WS)
            self._ticks()
            A.resume_workstream(WS)
            self.assertEqual([c["phase"] for c in res["started"]], ["verify-code", "verify-behavior"])
            self.assertEqual([c["head_sha"] for c in ctx["calls"]], [ctx["head"]])


class TestVerificationRechecksThePause(unittest.TestCase):
    """The real `spawn_verification_pair`: a pause recorded while the Mechanical Verification gate runs creates no
    Card (standard and Panel), and an interrupted round is completed by the next resume without duplicates."""

    PANEL = ["openai/gpt-5", "anthropic/claude-opus-4-6"]

    @staticmethod
    def _verify_cards() -> list[dict[str, Any]]:
        with _board() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT id, title, status FROM tasks WHERE title LIKE '[verify:%' AND status != 'archived' "
                "ORDER BY rowid").fetchall()]

    @contextlib.contextmanager
    def _feature(self) -> Iterator[dict[str, Any]]:
        with isolated_hermes_home(stores=True) as home:
            repo, entry = _register_repo(home)
            _git(repo, "checkout", "-q", "-b", "feat", "main")
            (repo / "f.txt").write_text("1")
            head = _commit_all(repo, "f")
            _git(repo, "checkout", "-q", "main")
            with _board() as conn:
                build = _create(conn, "[build] feature")
            yield {"entry": entry, "head": head, "build": build}

    def test_a_pause_recorded_during_the_gate_creates_no_card(self):
        from factonio import orchestrator
        from factonio.orchestrator import pause_actions as A
        from tests._mechanical_verify import skipped_mechanical_verify

        for rigor, panel in (("standard", None), ("high", self.PANEL)):
            with self.subTest(rigor=rigor), self._feature() as ctx:
                def gate(*args: Any, **kwargs: Any) -> dict[str, Any]:
                    self.assertTrue(A.pause_workstream(WS)["ok"])  # the owner pauses while the gate runs
                    return skipped_mechanical_verify(*args, **kwargs)

                with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=gate), \
                        self.assertRaisesRegex(ValueError, "is paused"):
                    orchestrator.spawn_verification_pair(ctx["entry"]["slug"], WS, branch="feat", head_sha=ctx["head"],
                                                         base_branch="main", rigor=rigor, panel_models=panel)
                self.assertEqual((self._verify_cards(), _rows("spawn_verify")), ([], []))

    def test_an_interrupted_round_stays_due_and_the_next_resume_creates_only_the_missing_cards(self):
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A, verify as V

        real = V.create_verify_card

        def crash_on_behavior(ctx: Any, conn: Any, **kw: Any) -> str:
            if kw["skill"] == "factonio:verify-behavior":
                raise OSError("crash after the Code Check Card")
            return real(ctx, conn, **kw)

        with self._feature() as ctx:
            with _board() as conn:
                kb.claim_task(conn, ctx["build"])
            A.pause_workstream(WS)
            with _board() as conn:
                kb.complete_task(conn, ctx["build"], result="ok", summary="done", force=True, metadata={
                    "branch": "feat", "head_sha": ctx["head"], "base_branch": "main", "repo": ctx["entry"]["repo"]})
            with mock.patch.object(V, "create_verify_card", side_effect=crash_on_behavior):
                first = A.resume_workstream(WS)
            self.assertEqual((first["resume_incomplete"], [c["title"][:13] for c in self._verify_cards()]),
                             (True, ["[verify:code]"]))
            second = A.resume_workstream(WS)
            third = A.resume_workstream(WS)
            cards = self._verify_cards()
            self.assertEqual(sorted(c["title"].split()[0] for c in cards), ["[verify:behavior]", "[verify:code]"])
            self.assertEqual({c["card_id"] for c in second["started"]}, {c["id"] for c in cards})
            self.assertEqual((second["resume_incomplete"], third["started"], len(_rows("spawn_verify"))),
                             (False, [], 1))

    @contextlib.contextmanager
    def _paused_finished_feature(self) -> Iterator[dict[str, Any]]:
        """`_feature` whose Build finished while the Workstream was paused, with a queued Card held."""
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A

        with self._feature() as ctx:
            with _board() as conn:
                kb.claim_task(conn, ctx["build"])
                ctx["queued"] = _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with _board() as conn:
                kb.complete_task(conn, ctx["build"], result="ok", summary="done", force=True, metadata={
                    "branch": "feat", "head_sha": ctx["head"], "base_branch": "main", "repo": ctx["entry"]["repo"]})
            yield ctx

    def test_a_failed_pause_read_at_creation_keeps_the_verification_due_and_the_hold(self):
        """Regression (Code Check rejects t_74893a9d, t_6ae9666b): the read failed, a second read succeeded, the
        start was classed a final refusal and resume released the hold with no Verification."""
        import sqlite3

        from factonio.orchestrator import pause as P, pause_actions as A, pause_reconcile as R, verify as V

        real = V.create_verify_card

        def failed_read(ctx: Any, conn: Any, **kw: Any) -> str:
            with mock.patch.object(P, "latest_pause_rows", side_effect=sqlite3.OperationalError("busy")):
                return real(ctx, conn, **kw)

        with self._paused_finished_feature() as ctx:
            with mock.patch.object(V, "create_verify_card", side_effect=failed_read):
                first = A.resume_workstream(WS)
            self.assertEqual((first["resume_incomplete"], first["started"], self._verify_cards()), (True, [], []))
            self.assertFalse(any("nothing retries it" in n for n in first["next_steps"]), first["next_steps"])
            R.reconcile_holds()
            self.assertEqual(_status(ctx["queued"]), "todo")
            second = A.resume_workstream(WS)
            self.assertEqual((second["resume_incomplete"], _status(ctx["queued"])), (False, "ready"))
            self.assertEqual(sorted(c["title"].split()[0] for c in self._verify_cards()),
                             ["[verify:behavior]", "[verify:code]"])

    def test_a_missing_required_specialist_keeps_resume_incomplete_and_the_next_creates_only_it(self):
        """Regression (Code Check reject t_6ae9666b): the built-in pair alone counted as a started round."""
        from factonio.config.config import list_repos, save_repos_store
        from factonio.orchestrator import pause_actions as A, verify as V

        real = V.create_verify_card

        def no_specialist(ctx: Any, conn: Any, **kw: Any) -> str:
            if kw["skill"] == "factonio:verify-specialist":
                raise OSError("disk full on the required specialist")
            return real(ctx, conn, **kw)

        def cards() -> list[str]:
            with _board() as conn:
                return [r[0] for r in conn.execute("SELECT title FROM tasks WHERE (title LIKE '[verify:%' OR title "
                                                   "LIKE '[specialist:%') AND status != 'archived' ORDER BY rowid")]

        with self._paused_finished_feature() as ctx:
            repos = list_repos()
            repos[ctx["entry"]["slug"]]["specialist_reviewers"] = [
                {"id": "maint", "name": "Maintainability", "role": "required", "brief": "Flag duplication.",
                 "model": None},
                {"id": "style", "name": "Style", "role": "advisory", "brief": "Note naming.", "model": None}]
            save_repos_store(repos)
            with mock.patch.object(V, "create_verify_card", side_effect=no_specialist):
                first = A.resume_workstream(WS)
            self.assertEqual((first["resume_incomplete"], _status(ctx["queued"])), (True, "todo"))
            before = cards()
            self.assertEqual(sorted(t.split()[0] for t in before), ["[verify:behavior]", "[verify:code]"])
            second = A.resume_workstream(WS)
            after = cards()
            self.assertEqual(after[:2], before)
            self.assertEqual(sorted(t.split()[0] for t in after[2:]), ["[specialist:maint]", "[specialist:style]"])
            self.assertEqual((second["resume_incomplete"], _status(ctx["queued"])), (False, "ready"))
            self.assertEqual((A.resume_workstream(WS)["started"], cards()), ([], after))

    def test_a_seeded_panel_round_creates_only_its_missing_lanes(self):
        from factonio import orchestrator
        from factonio.orchestrator import verify as V

        real, calls = V.create_verify_card, []

        def crash_on_third(ctx: Any, conn: Any, **kw: Any) -> str:
            calls.append(kw["title"])
            if len(calls) == 3:
                raise OSError("crash part-way through the Panel")
            return real(ctx, conn, **kw)

        with self._feature() as ctx:
            def spawn() -> dict[str, Any]:
                return orchestrator.spawn_verification_pair(
                    ctx["entry"]["slug"], WS, branch="feat", head_sha=ctx["head"], base_branch="main", rigor="high",
                    panel_models=self.PANEL, impl_card_id=ctx["build"], resume_of="d_resume")

            with mock.patch.object(V, "create_verify_card", side_effect=crash_on_third), self.assertRaises(OSError):
                spawn()
            partial = self._verify_cards()
            res = spawn()
            lanes = res["panel"]["lanes"]
            ids = [lane[k] for lane in lanes for k in ("verify_code_task_id", "verify_behavior_task_id")]
            self.assertEqual((len(partial), len(set(ids)), len(self._verify_cards())), (2, 4, 4))
            self.assertTrue({c["id"] for c in partial} <= set(ids))
            self.assertEqual(spawn()["panel"]["panel_id"], res["panel"]["panel_id"])  # replay: same Cards, same panel
            self.assertEqual(len(self._verify_cards()), 4)
            other = orchestrator.spawn_verification_pair(  # keyed by the round, never by the resume
                ctx["entry"]["slug"], WS, branch="feat", head_sha=ctx["head"], base_branch="main", rigor="high",
                panel_models=self.PANEL, impl_card_id=ctx["build"], resume_of="d_another_resume")
            self.assertEqual((other["panel"]["panel_id"], len(self._verify_cards())), (res["panel"]["panel_id"], 4))

    def test_re_pausing_an_interrupted_resume_then_resuming_keeps_one_card_per_lane(self):
        """Regression (Code Check reject t_e55fb3e5): pause, interrupted resume, pause again, resume."""
        from hermes_cli import kanban_db as kb

        from factonio.orchestrator import pause_actions as A, verify as V

        real = V.create_verify_card

        def crash_on_behavior(ctx: Any, conn: Any, **kw: Any) -> str:
            if kw["skill"] == "factonio:verify-behavior":
                raise OSError("crash after the Code Check Card")
            return real(ctx, conn, **kw)

        with self._feature() as ctx:
            with _board() as conn:
                kb.claim_task(conn, ctx["build"])
            A.pause_workstream(WS)
            with _board() as conn:
                kb.complete_task(conn, ctx["build"], result="ok", summary="done", force=True, metadata={
                    "branch": "feat", "head_sha": ctx["head"], "base_branch": "main", "repo": ctx["entry"]["repo"]})
            with mock.patch.object(V, "create_verify_card", side_effect=crash_on_behavior):
                self.assertTrue(A.resume_workstream(WS)["resume_incomplete"])
            self.assertTrue(A.pause_workstream(WS)["ok"])
            done = A.resume_workstream(WS)
            cards = self._verify_cards()
            self.assertEqual(sorted(c["title"].split()[0] for c in cards), ["[verify:behavior]", "[verify:code]"])
            self.assertEqual((done["resume_incomplete"], len(_rows("resume_workstream")), len(_rows("spawn_verify"))),
                             (False, 2, 1))
            self.assertEqual(A.resume_workstream(WS)["started"], [])
            self.assertEqual(len(self._verify_cards()), 2)


class TestResumeGrantsNoApproval(unittest.TestCase):
    def test_resume_writes_no_approval_and_reports_pending(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _create(conn, "[build] queued")
            A.pause_workstream(WS)
            with mock.patch.object(A, "_pending_decisions", return_value=2):
                res = A.resume_workstream(WS)
            self.assertEqual(res["pending_decisions"], 2)
            self.assertTrue(any("approved none" in s for s in res["next_steps"]))
            from factonio import trail

            names = {r["decision"] for r in trail.query_decisions(workstream=WS, limit=500)}
            self.assertEqual(names, {"pause_workstream", "resume_workstream"})


class TestOwnerOnlyAndCli(unittest.TestCase):
    def test_worker_context_refuses_with_no_state_change(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                for fn in (A.pause_workstream, A.resume_workstream):
                    res = fn(WS)
                    self.assertFalse(res["ok"])
                    self.assertIn("owner-only", res["error"])
            self.assertEqual((_rows("pause_workstream"), _status(queued)), ([], "ready"))

    def test_bad_input_and_unknown_workstream_refuse(self):
        from factonio.orchestrator import pause_actions as A

        with isolated_hermes_home(stores=True):
            for ws, why in (("../x", None), ("", None), (WS, 5), (WS, "a\x00b"), (WS, "x" * 4001)):
                with self.subTest(ws=ws, why=why):
                    self.assertFalse(A.pause_workstream(ws, why=why)["ok"])
            self.assertIn("unknown workstream", A.pause_workstream("no-cards")["error"])

    def test_cli_json_and_exit_codes(self):
        import argparse as ap

        from factonio.entrypoints.commands import handle_cli, setup_parser

        parser = ap.ArgumentParser()
        setup_parser(parser)

        def run(*argv: str) -> tuple[int, Any]:
            out = io.StringIO()
            code = 0
            with contextlib.redirect_stdout(out):
                try:
                    handle_cli(parser.parse_args([*argv, "--json"]), PLUGIN_ROOT)
                except SystemExit as exc:
                    code = int(exc.code or 0)
            return code, json.loads(out.getvalue())

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                _create(conn, "[build] queued")
            code_p, paused = run("pause", WS, "--why", "check")
            code_r, resumed = run("resume", WS)
            code_x, refused = run("resume", "no/such")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                code_w, worker = run("pause", WS)
        self.assertEqual((code_p, paused["paused"], len(paused["held"])), (0, True, 1))
        self.assertEqual((code_r, resumed["paused"], resumed["already_resumed"]), (0, False, False))
        self.assertEqual((code_x, refused["ok"]), (1, False))
        self.assertEqual((code_w, worker["ok"]), (1, False))
        self.assertIn("owner-only", worker["error"])

    def test_status_reports_the_pause_read_only(self):
        from factonio.orchestrator import pause_actions as A
        from factonio.orchestrator.panel import workstream_status

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            self.assertFalse(workstream_status(workstream=WS)["paused"])
            decision = A.pause_workstream(WS)["decision_id"]
            st = workstream_status(workstream=WS)
            self.assertEqual((st["paused"], st["pause"]["decision_id"], st["pause"]["held"]), (True, decision, [queued]))
            self.assertEqual(st["pause"]["review_href"], f"/v2/workstreams/{WS}")
            self.assertEqual(len(_rows("pause_workstream")), 1)

    def test_status_text_ordinary_then_paused(self):
        from factonio.entrypoints.commands_workstreams import handle_status
        from factonio.orchestrator import pause_actions as A

        def text() -> list[str]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                handle_status(argparse.Namespace(workstream=WS), False, PLUGIN_ROOT)
            return out.getvalue().splitlines()

        with isolated_hermes_home(stores=True):
            with _board() as conn:
                queued = _create(conn, "[build] queued")
            ordinary = text()
            decision = A.pause_workstream(WS)["decision_id"]
            paused = text()
        self.assertTrue(ordinary[0].startswith("Factonio Cards: running=0 ready=1 "), ordinary)
        self.assertTrue(any(ln.startswith("CI pre-gate (default_gate_verify_on_ci): ") for ln in ordinary), ordinary)
        self.assertTrue(any(ln.startswith("Merge method (default_merge_method): ") for ln in ordinary), ordinary)
        self.assertFalse([ln for ln in ordinary if ln.startswith(("Paused", "Warning"))], ordinary)
        self.assertRegex(next(ln for ln in ordinary if queued in ln), rf"^  {queued} \| ready +\| .+ \| \[build\] queued")
        self.assertIn(f"Paused (decision {decision}): 0 running, 1 held, 0 waiting for your decision. "
                      f"Resume: hermes factonio resume {WS}", paused)
        self.assertLess(paused.index(next(ln for ln in paused if ln.startswith("Paused"))),
                        paused.index(next(ln for ln in paused if queued in ln)), "the pause line precedes the Cards")

    def test_status_text_warnings_and_panels(self):
        from factonio.entrypoints.commands_workstreams import _print_status

        res: dict[str, Any] = {
            "counts": dict.fromkeys(("running", "ready", "blocked", "triage", "done"), 0), "workstream": WS,
            "settings_publish_policy_error": "bad policy", "settings_gate_verify_on_ci_error": "bad ci",
            "settings_merge_method_error": "bad merge", "pause_error": "trail unreadable", "cards": [],
            "panels": [{"panel_id": "p1", "consensus": "pending", "completed_count": 1, "lane_count": 3}],
        }
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            _print_status(res)
        self.assertEqual(out.getvalue().splitlines()[1:], [
            "Warning: bad policy", "Warning: bad ci", "Warning: bad merge", "Warning: trail unreadable",
            "  Panel p1: pending (1/3 lanes done)"])
        res.update(pause_error=None, pause={"status": "Resume incomplete", "decision_id": "d_r", "running": [],
                                             "held": ["t_1"], "pending_decisions": None})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            _print_status(res)
        self.assertIn("Resume incomplete (decision d_r): 0 running, 1 held, unknown waiting for your decision. "
                      f"Resume: hermes factonio resume {WS}", out.getvalue().splitlines())


class TestPluginHooks(unittest.TestCase):
    def test_hooks_are_registered_and_tolerate_failures(self):
        from factonio.orchestrator import pause as P, pause_reconcile as R

        with mock.patch.object(R, "reconcile_holds", side_effect=RuntimeError("boom")):
            self.assertIsNone(R.on_dispatch_tick(board=None))
        self.assertIsNone(R.on_dispatch_tick(dry_run=True))
        self.assertIsNone(P.on_task_claimed(task_id=None))

    def test_the_current_board_slug_resolves_to_the_pinned_board(self):
        from factonio.orchestrator import pause as P

        with mock.patch("hermes_cli.kanban_db.get_current_board", return_value="default"):
            self.assertEqual([P.hook_board(b) for b in ("default", None, "", 3, "other")],
                             [None, None, None, None, "other"])


if __name__ == "__main__":
    unittest.main()
