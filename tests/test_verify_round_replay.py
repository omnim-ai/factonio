"""An ordinary Verify replay must return the original round, not just reuse its gate."""

import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo, skipped_mechanical_verify
from tests._repo_fixtures import _cli, _complete, _get_task, _register, _set_repo_field, _task_count, _tools, _trail_rows


class TestVerifyRoundReplay(unittest.TestCase):
    def test_standard_local_cli_replay(self) -> None:
        workstream = "verify-replay"
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(workstream,))
            args = ("verify", "acme/svc", "--workstream", workstream, "--unit", "export",
                    "--branch", "feat", "--base-branch", "main", "--head-sha", head,
                    "--rigor", "standard", "--json")
            rounds = []
            for hint in ("Check the exported rows.", "Preview the exported rows locally."):
                code, out, err = _cli()(*args, "--run-hint", hint)
                self.assertEqual(code, 0, (out, err))
                result = json.loads(out)
                self.assertIs(result["ok"], True)
                self.assertEqual(result["head_sha"], head)
                pair = (result["verify_code_task_id"], result["verify_behavior_task_id"])
                self.assertTrue(all(pair))
                self.assertNotEqual(*pair)
                rounds.append(pair)
                self.assertEqual(_task_count(), 2, "one pinned standard round must have only two Cards")
            self.assertEqual(rounds[0], rounds[1])
            self.assertEqual(len(_trail_rows("spawn_verify", workstream)), 1)


# --- Round admission: replay, high-rigor precedence, races and scope ----------------------------------------------

WS, SHA, NEW_SHA = "t-replay", "c" * 40, "d" * 40
TWO_VENDORS = ["anthropic/claude-opus-4-6", "openai/gpt-5"]
SPECIALISTS = [{"id": "sec", "name": "Security", "role": "required", "brief": "REQUIRED-BRIEF check auth.",
                "model": None}]
REPO_ROOT = Path(__file__).resolve().parents[1]
CHILD = """
import json, sys
from unittest import mock

def gate(repo_spec, workstream, pr_number=None, **kw):  # tests._mechanical_verify.skipped_mechanical_verify
    return {"ok": True, "status": "skipped", "mechanical_verify_status": "skipped", "decision_id": None,
            "receipt": None, "reused": False, "reasons": [], "public_errors": [], "verification_mode": None,
            "workstream": workstream, "pr_number": pr_number, "head_sha": kw.get("head_sha"),
            "gate_verify_on_ci": kw.get("gate_verify_on_ci")}

with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=gate), \\
        mock.patch("factonio.config.config._ancestor_environs", return_value=[]):
    from factonio.orchestrator import spawn_verification_pair
    print(json.dumps(spawn_verification_pair("acme/svc", sys.argv[1], 5, head_sha=sys.argv[2], session_id="child")))
"""


def _live_count() -> int:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks WHERE status != 'archived'").fetchone()[0])


def _statuses(ids: list[str]) -> list[str]:
    return [_get_task(i).status for i in ids]


def _claim(task_id: str) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kb.claim_task(conn, task_id, claimer="test-worker") is not None, task_id


def _try_claim(task_id: str) -> bool:
    """A dispatcher's claim: ``False`` when Hermes refuses it."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return kb.claim_task(conn, task_id, claimer="dispatcher") is not None


def _ready_count() -> int:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'ready'").fetchone()[0])


def _log_round(evidence: dict[str, Any], decision: str = "spawn_verify") -> dict[str, Any]:
    from factonio import trail

    return trail.log_decision(decision, workstream=WS, repo_slug="acme-svc", phase="verify", why="probe",
                              evidence=evidence, result="spawned")


def _gate(**over: Any) -> Any:
    return lambda *a, **kw: {**skipped_mechanical_verify(*a, **kw), **over}


class TestVerifyRoundAdmission(unittest.TestCase):
    """Every caller of one Change, head and Unit agrees on one Verify round (`verification.round_replay`)."""

    def setUp(self) -> None:
        patcher = mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=skipped_mechanical_verify)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _home(self, *, specialists: bool = False) -> Any:
        ctx = isolated_hermes_home(stores=True)
        home = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        _register(home, specs=(WS,))
        if specialists:
            _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
        return home

    def _verify(self, pr: Any = 5, **kw: Any) -> dict[str, Any]:
        from factonio.orchestrator import spawn_verification_pair

        return spawn_verification_pair("acme/svc", kw.pop("workstream", WS), pr, head_sha=kw.pop("head", SHA),
                                       session_id=kw.pop("session", "s"), **kw)

    def _tool(self, **args: Any) -> dict[str, Any]:
        handler = _tools()["factonio_spawn_verify"]["handler"]
        return json.loads(handler({"repo": "acme/svc", "workstream": WS, "change_id": 5, "head_sha": SHA, **args}))

    def test_cli_and_tool_replay_one_round(self) -> None:
        self._home()
        first = self._tool(run_hint="Preview the rows.")
        self.assertIs(first["ok"], True)
        self.assertNotIn("round_reused", first)
        cli = _cli()
        code, out, err = cli("verify", "acme/svc", "--change", "5", "--workstream", WS, "--head-sha", SHA.upper(),
                             "--run-hint", "Check the rows.", "--json")
        self.assertEqual(code, 0, (out, err))
        again = json.loads(out)
        self.assertIs(again["round_reused"], True)
        self.assertEqual(again["head_sha"].lower(), first["head_sha"])
        for key in ("verify_code_task_id", "verify_behavior_task_id", "blackbox_mode", "rigor", "spawned_cards",
                    "code_model", "behavior_model", "panel", "pr_number"):
            self.assertEqual(again[key], first[key], key)
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))
        code, out, _ = cli("verify", "acme/svc", "--change", "5", "--workstream", WS, "--head-sha", SHA)
        self.assertEqual(code, 0)
        self.assertIn("Reused the existing Verify round", out)
        self.assertNotIn("Spawned:", out)
        self.assertEqual(_task_count(), 2)

    def test_panel_late_standard_returns_panel_and_high_replays(self) -> None:
        self._home(specialists=True)
        high = self._verify(rigor="high", panel_models=TWO_VENDORS)
        cards = _task_count()
        self.assertEqual(cards, 5, "two panel pairs plus one specialist")
        late = self._verify(rigor="standard", run_hint="other preview")
        self.assertIs(late["round_reused"], True)
        self.assertEqual(late["rigor"], "high")
        self.assertEqual(late["panel"]["panel_id"], high["panel"]["panel_id"])
        self.assertEqual([lane["verify_code_task_id"] for lane in late["panel"]["lanes"]],
                         [lane["verify_code_task_id"] for lane in high["panel"]["lanes"]])
        self.assertEqual(sorted(late["spawned_cards"]), sorted(high["spawned_cards"]))
        self.assertEqual(late["specialist_cards"], high["specialist_cards"])
        replay = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual(replay["panel"]["panel_id"], high["panel"]["panel_id"])
        self.assertEqual([lane["label"] for lane in replay["panel"]["lanes"]],
                         [lane["label"] for lane in high["panel"]["lanes"]])
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (cards, 1))

    def test_panel_upgrade_supersedes_wholly_queued_standard(self) -> None:
        self._home(specialists=True)
        std = self._verify(rigor="standard")
        old = [std["verify_code_task_id"], std["verify_behavior_task_id"], *std["specialist_cards"]]
        high = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertNotIn("round_reused", high)
        self.assertEqual(sorted(high["superseded_cards"]), sorted(old))
        self.assertEqual(_statuses(old), ["archived"] * 3)
        self.assertEqual(_live_count(), 5, "only the panel lanes and one set of specialists stay dispatchable")
        rows = _trail_rows("spawn_verify", WS)
        self.assertEqual(rows[0]["evidence"]["supersedes"], [rows[1]["id"]])
        late = self._verify(rigor="standard")
        self.assertEqual(late["panel"]["panel_id"], high["panel"]["panel_id"])
        self.assertEqual(len(_trail_rows("spawn_verify", WS)), 2)

    def test_panel_upgrade_refuses_a_claimed_standard_round(self) -> None:
        self._home()
        std = self._verify(rigor="standard")
        _claim(std["verify_code_task_id"])
        with self.assertRaisesRegex(ValueError, "already claimed or running.*Verify again"):
            self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual(_statuses([std["verify_code_task_id"], std["verify_behavior_task_id"]]), ["running", "ready"])
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_panel_upgrade_failures_keep_the_queued_pair(self) -> None:
        from factonio import trail

        self._home()
        std = self._verify(rigor="standard")
        pair = [std["verify_code_task_id"], std["verify_behavior_task_id"]]
        with mock.patch("factonio.orchestrator.run_mechanical_verify",
                        side_effect=_gate(ok=False, status="fail", reasons=["CI pre-gate failed"])):
            blocked = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual((blocked["ok"], blocked["blocked_by"]), (False, "mechanical_verification"))
        with self.assertRaisesRegex(ValueError, "single vendor family"):
            self._verify(rigor="high", panel_models=["openrouter/anthropic/claude-opus-4-6", "anthropic/claude-x"])
        self.assertEqual(_statuses(pair), ["ready", "ready"])
        self.assertEqual(_task_count(), 2)
        with mock.patch.object(trail, "log_decision", side_effect=OSError("trail refused")):
            with self.assertRaises(OSError):
                self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual((_task_count(), _statuses(pair)), (2, ["ready", "ready"]))
        self.assertEqual(len(_trail_rows("spawn_verify", WS)), 1)

    def test_panel_upgrade_after_settled_standard_keeps_its_verdicts(self) -> None:
        self._home()
        std = self._verify(rigor="standard")
        _complete(std["verify_code_task_id"], "reject")
        _complete(std["verify_behavior_task_id"], "pass")
        high = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertNotIn("superseded_cards", high)
        self.assertEqual(_statuses([std["verify_code_task_id"], std["verify_behavior_task_id"]]), ["done", "done"])
        self.assertEqual(_task_count(), 6)

    def test_race_concurrent_admissions_create_one_round(self) -> None:
        self._home()
        barrier, results, errors = threading.Barrier(2), [], []

        def gate(*a: Any, **kw: Any) -> dict[str, Any]:
            barrier.wait(timeout=30)  # both callers pass their gates before either takes the spawn lock
            return skipped_mechanical_verify(*a, **kw)

        def call(session: str) -> None:
            try:
                results.append(self._verify(session=session, run_hint=f"hint {session}"))
            except Exception as exc:  # surfaced by the assertion below
                errors.append(exc)

        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=gate):
            threads = [threading.Thread(target=call, args=(s,)) for s in ("s1", "s2")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=60)
        self.assertEqual(errors, [])
        self.assertEqual(len({(r["verify_code_task_id"], r["verify_behavior_task_id"]) for r in results}), 1)
        self.assertEqual(sorted(bool(r.get("round_reused")) for r in results), [False, True])
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_race_cross_process_replay(self) -> None:
        self._home()
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
        child = subprocess.Popen([sys.executable, "-c", CHILD, WS, SHA], cwd=REPO_ROOT, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        mine = self._verify(session="parent")
        out, err = child.communicate(timeout=120)
        self.assertEqual(child.returncode, 0, err)
        theirs = json.loads(out.strip().splitlines()[-1])
        self.assertEqual(theirs["verify_code_task_id"], mine["verify_code_task_id"])
        self.assertEqual(sorted(bool(r.get("round_reused")) for r in (mine, theirs)), [False, True])
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_scope_distinct_targets_heads_and_units(self) -> None:
        self._home()
        first = self._verify()
        others = [self._verify(head=NEW_SHA), self._verify(pr=6), self._verify(unit="other-unit"),
                  self._verify(pr=None, branch="feat/x", base_branch="main")]
        for res in others:
            self.assertNotIn("round_reused", res)
            self.assertNotEqual(res["verify_code_task_id"], first["verify_code_task_id"])
        self.assertEqual(self._verify(head=SHA.upper())["verify_code_task_id"], first["verify_code_task_id"])
        self.assertEqual(_task_count(), 10)

    def test_scope_settled_rejection_replays_unchanged(self) -> None:
        self._home()
        first = self._verify()
        _complete(first["verify_code_task_id"], "reject")
        _complete(first["verify_behavior_task_id"], "pass")
        again = self._verify(run_hint="try again")
        self.assertIs(again["round_reused"], True)
        self.assertEqual(again["verify_code_task_id"], first["verify_code_task_id"])
        self.assertEqual(_statuses([first["verify_code_task_id"], first["verify_behavior_task_id"]]), ["done", "done"])
        self.assertEqual(_task_count(), 2)

    def test_scope_retry_build_starts_a_fresh_round(self) -> None:
        from factonio.orchestrator import spawn_build_card

        self._home()
        builds = [spawn_build_card("acme/svc", WS, f"Unit {i}", "Do it")["task_id"] for i in (1, 2)]
        for build in builds:
            _complete(build, None, pr_number=5, repo="acme/svc", head_sha=SHA)
        first = self._verify(impl_card_id=builds[0])
        self.assertIs(self._verify(impl_card_id=builds[0])["round_reused"], True)
        retry = self._verify(impl_card_id=builds[1])
        self.assertNotIn("round_reused", retry)
        self.assertNotEqual(retry["verify_code_task_id"], first["verify_code_task_id"])

    def test_scope_partial_or_retired_evidence(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        self._home()
        self._verify(pr=9)  # keeps the Workstream live once the first round is archived
        first = self._verify()
        with connect_closing() as conn:
            kb.archive_task(conn, first["verify_behavior_task_id"])
        with self.assertRaisesRegex(ValueError, "only partly on the board"):
            self._verify()
        self.assertEqual(_live_count(), 3)
        with connect_closing() as conn:
            kb.archive_task(conn, first["verify_code_task_id"])
        fresh = self._verify()
        self.assertNotIn("round_reused", fresh)
        self.assertEqual(_live_count(), 4)

    def test_scope_unreadable_history_starts_nothing(self) -> None:
        import sqlite3

        from factonio.foundation.store_kanban import CardStateUnknown

        self._home()
        self._verify()
        with mock.patch("factonio.orchestrator.verify_replay.query_decisions_by_name",
                        side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaisesRegex(CardStateUnknown, "recorded Verify rounds cannot be read"):
                self._verify(run_hint="again")
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_scope_history_beyond_a_recent_page_and_mechanical_only(self) -> None:
        from factonio import trail

        self._home()
        first = self._verify()
        for i in range(520):
            trail.log_decision("note", workstream=WS, repo_slug="acme-svc", phase="verify", why=f"n{i}",
                               evidence={}, result="noted")
        self.assertEqual(self._verify()["verify_code_task_id"], first["verify_code_task_id"])
        only = self._verify(mechanical_only=True)
        self.assertEqual((only["spawned_cards"], _task_count()), ([], 2))


    def test_race_claim_after_the_eligibility_read_refuses_the_upgrade(self) -> None:
        from factonio.orchestrator import verify_replay

        self._home()
        std = self._verify(rigor="standard")
        pair = [std["verify_code_task_id"], std["verify_behavior_task_id"]]
        real = verify_replay.select_round

        def racing(*a: Any, **kw: Any) -> Any:
            out = real(*a, **kw)
            _claim(pair[1])  # a dispatcher claim lands after the final eligibility read, before any write
            return out

        with mock.patch.object(verify_replay, "select_round", side_effect=racing):
            with self.assertRaisesRegex(ValueError, "already claimed or running.*Verify again"):
                self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual(_statuses(pair), ["ready", "running"], "the claimed lane is never archived")
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_race_claims_during_the_upgrade_cannot_start_replaced_cards(self) -> None:
        from factonio.orchestrator import verify as module

        self._home()
        std = self._verify(rigor="standard")
        pair = [std["verify_code_task_id"], std["verify_behavior_task_id"]]
        real, claims = module.spawn_panel_verify, []

        def racing(*a: Any, **kw: Any) -> Any:
            claims.append(_try_claim(pair[0]))  # before the panel exists
            out = real(*a, **kw)
            claims.append(_try_claim(pair[1]))  # after the panel committed, before the standard Cards retire
            return out

        with mock.patch.object(module, "spawn_panel_verify", side_effect=racing):
            high = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual(claims, [False, False])
        self.assertEqual(sorted(high["superseded_cards"]), sorted(pair))
        self.assertEqual(_statuses(pair), ["archived", "archived"])
        self.assertEqual((_live_count(), _ready_count(), _task_count()), (4, 4, 6))

    def test_race_archive_failure_leaves_one_dispatchable_round(self) -> None:
        from hermes_cli import kanban_db as kb

        self._home()
        std = self._verify(rigor="standard")
        pair = [std["verify_code_task_id"], std["verify_behavior_task_id"]]
        real, calls = kb.archive_task, []

        def flaky(conn: Any, task_id: str, **kw: Any) -> Any:
            calls.append(task_id)
            if len(calls) == 2:
                raise OSError("archive write refused")
            return real(conn, task_id, **kw)

        with mock.patch.object(kb, "archive_task", side_effect=flaky):
            high = self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertIs(high["ok"], True)
        self.assertEqual((high["superseded_cards"], high["supersede_incomplete"]["held_cards"]), ([pair[0]], [pair[1]]))
        self.assertEqual(_statuses(pair), ["archived", "todo"])
        self.assertFalse(_try_claim(pair[1]), "a replaced Card left behind stays held, never dispatchable")
        self.assertEqual(_ready_count(), 4, "only the four panel lanes can run")
        for kw in ({"rigor": "high", "panel_models": TWO_VENDORS}, {}):
            again = self._verify(**kw)
            self.assertIs(again["round_reused"], True)
            self.assertEqual(again["panel"]["panel_id"], high["panel"]["panel_id"])
        self.assertEqual((len(_trail_rows("spawn_verify", WS)), _ready_count()), (2, 4))

    def test_panel_upgrade_lane_failure_keeps_the_queued_pair(self) -> None:
        from factonio.orchestrator import verify as module

        self._home()
        std = self._verify(rigor="standard")
        pair = [std["verify_code_task_id"], std["verify_behavior_task_id"]]
        real, made = module._create_verify_card, []

        def flaky(*a: Any, **kw: Any) -> Any:
            made.append(kw["lane"])
            if len(made) == 3:
                raise OSError("lane write refused")
            return real(*a, **kw)

        with mock.patch.object(module, "_create_verify_card", side_effect=flaky):
            with self.assertRaises(OSError):
                self._verify(rigor="high", panel_models=TWO_VENDORS)
        self.assertEqual((_statuses(pair), _task_count(), _ready_count()), (["ready", "ready"], 2, 2))
        self.assertEqual(len(_trail_rows("spawn_verify", WS)), 1)

    def test_scope_malformed_or_contradictory_rosters_refuse(self) -> None:
        from factonio.verification.panel_parts.stamps import BEHAVIOR_TASK_KEYS

        for variant in ("missing", "duplicate", "swapped"):
            with self.subTest(variant=variant), isolated_hermes_home(stores=True) as home:
                _register(home, specs=(WS,))
                first = self._verify()
                code, behavior = first["verify_code_task_id"], first["verify_behavior_task_id"]
                ev = dict(_trail_rows("spawn_verify", WS)[0]["evidence"])
                for key in (*BEHAVIOR_TASK_KEYS, "blackbox_card_id"):
                    ev.pop(key, None)
                if variant != "missing":
                    ev["verify_behavior_task_id"] = ev["blackbox_card_id"] = code
                if variant == "swapped":
                    ev["verify_code_task_id"] = behavior
                _log_round(ev)
                with self.assertRaisesRegex(ValueError, "roster|contradicts"):
                    self._verify()
                self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 2))

    def test_scope_legacy_review_base_comes_from_its_receipt(self) -> None:
        self._home()
        self._verify()
        ev = dict(_trail_rows("spawn_verify", WS)[0]["evidence"])
        ev.pop("review_base", None)
        receipt = _log_round({"status": "pass", "head_sha": SHA, "base_branch": "main", "repo": "acme/svc",
                              "pr_number": 5}, decision="mechanical_verify")
        legacy = _log_round({**ev, "mechanical_verify_decision_id": receipt["id"]})
        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=_gate(base_branch="main")):
            same = self._verify()
        self.assertEqual((same["round_reused"], same["spawn_verify_decision_id"]), (True, legacy["id"]))
        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=_gate(base_branch="release")):
            retargeted = self._verify()
        self.assertNotIn("round_reused", retargeted)
        self.assertNotEqual(retargeted["verify_code_task_id"], same["verify_code_task_id"])
        _log_round(ev)  # a legacy row whose base no receipt establishes
        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=_gate(base_branch="main")):
            with self.assertRaisesRegex(ValueError, "review base"):
                self._verify()
        self.assertEqual(_task_count(), 4)

    def test_scope_retry_build_after_an_unbound_round(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.orchestrator import spawn_build_card

        self._home()
        early = spawn_build_card("acme/svc", WS, "Build", "Do it")["task_id"]
        _complete(early, None, pr_number=5, repo="acme/svc", head_sha=SHA)
        first = self._verify()
        self.assertIs(self._verify(impl_card_id=early)["round_reused"], True, "that Build finished before the round")
        _complete(first["verify_code_task_id"], "reject")
        _complete(first["verify_behavior_task_id"], "pass")
        retry = spawn_build_card("acme/svc", WS, "Retry Build", "Fix same-head review")["task_id"]
        _complete(retry, None, pr_number=5, repo="acme/svc", head_sha=SHA)
        fresh = self._verify(impl_card_id=retry)
        self.assertNotIn("round_reused", fresh)
        self.assertNotEqual(fresh["verify_code_task_id"], first["verify_code_task_id"])
        self.assertEqual(_trail_rows("spawn_verify", WS)[0]["card_id"], retry)
        with connect_closing() as conn:
            self.assertIn(retry, kb.parent_ids(conn, fresh["verify_code_task_id"]))
        again = self._verify(impl_card_id=retry)
        self.assertEqual((again["round_reused"], again["verify_code_task_id"]), (True, fresh["verify_code_task_id"]))

    def test_scope_unreadable_contract_refuses_and_an_amended_one_is_fresh(self) -> None:
        from factonio.config.config import spec_file_path

        self._home()
        first = self._verify()
        spec, real = spec_file_path(WS), Path.read_bytes

        def failing(path: Path) -> bytes:
            if path == spec:
                raise OSError("document read failed")
            return real(path)

        with mock.patch.object(Path, "read_bytes", failing):
            with self.assertRaisesRegex(ValueError, "could not be read"):
                self._verify()
        self.assertEqual((_task_count(), len(_trail_rows("spawn_verify", WS))), (2, 1))
        self.assertIs(self._verify()["round_reused"], True)
        spec.write_text(spec.read_text() + "\n- [ ] An amended criterion.\n")
        amended = self._verify()
        self.assertNotIn("round_reused", amended)
        self.assertEqual(_statuses([first["verify_code_task_id"], first["verify_behavior_task_id"]]),
                         ["archived", "archived"])

    def test_scope_scenario_repair_starts_a_fresh_round(self) -> None:
        self._home()
        first = self._verify()
        _complete(first["verify_code_task_id"], "pass")
        _complete(first["verify_behavior_task_id"], "fail")
        _log_round({"unit": None, "resolves": ["t_x#1@t_y"], "fix": "Rewrote the scenario."}, "verification_fix")
        again = self._verify()
        self.assertNotIn("round_reused", again)
        self.assertNotEqual(again["verify_code_task_id"], first["verify_code_task_id"])
        self.assertEqual(_statuses([first["verify_code_task_id"]]), ["done"])

class TestRoundSelection(unittest.TestCase):
    """The pure rule (`verification.round_replay`) over recorded rounds and board facts."""

    REQUEST = {"key": ("acme-svc", "pr", 5, None, SHA), "head": SHA, "unit": None, "target": ("pr", "acme/svc#5"),
               "review_base": "main", "impl_card_id": None, "rigor": "standard", "panel": None, "behavior": "full",
               "specialists": None, "contract_sha256": "c1"}

    def _round(self, state: str, decision: str = "d_1", **ev: Any) -> dict[str, Any]:
        return {"decision_id": decision, "state": state, "card_ids": ["t_1"], "ts": "2026-01-02T00:00:00.000000Z",
                "evidence": {"rigor": "standard", "contract_sha256": "c1", **ev}}

    def _card(self, phase: str, status: str = "ready", **kw: Any) -> dict[str, Any]:
        return {"status": status, "phase": phase, "target": ("pr", "acme/svc#5"), "head": SHA, "unit": None,
                "panel_id": None, **kw}

    def test_card_and_round_states(self) -> None:
        from factonio.verification.round_replay import card_state, round_state

        self.assertEqual([card_state(c) for c in (None, {"status": "archived"}, {"status": "done"},
                                                  {"status": "ready"}, {"status": "ready", "claim_lock": "w"},
                                                  {"status": "todo", "started_at": 1}, {"status": "blocked"})],
                         ["absent", "archived", "done", "queued", "active", "active", "active"])
        code, behavior = self._card("verify-code"), self._card("verify-behavior")
        ev = {"verify_code_task_id": "a", "verify_behavior_task_id": "b"}
        good = {"a": code, "b": behavior}
        never_started = {"reviewers": [{"id": "sec", "role": "required", "card_id": None}]}
        cases = [
            ({}, good, "unreadable"),
            (ev, {}, "absent"),
            (ev, {"a": self._card("verify-code", "archived")}, "retired"),
            ({"verify_code_task_id": "a"}, good, "malformed"),
            ({"verify_code_task_id": "a", "verify_behavior_task_id": "a"}, good, "malformed"),
            ({**ev, "specialists": never_started}, good, "malformed"),
            ({**ev, "rigor": "high", "panel_lanes": [ev]}, good, "malformed"),
            (ev, {**good, "b": self._card("verify-behavior", "archived")}, "partial"),
            ({"verify_code_task_id": "b", "verify_behavior_task_id": "a"}, good, "contradictory"),
            (ev, {**good, "b": self._card("verify-behavior", head=NEW_SHA)}, "contradictory"),
            (ev, {**good, "b": self._card("verify-behavior", unit="other")}, "contradictory"),
            (ev, {**good, "b": self._card("verify-behavior", target=("pr", "acme/svc#6"))}, "contradictory"),
            (ev, {**good, "b": self._card("verify-behavior", panel_id="vp_x")}, "contradictory"),
            (ev, good, "queued"),
            (ev, {**good, "a": self._card("verify-code", "done")}, "active"),
            (ev, {"a": self._card("verify-code", "done"), "b": self._card("verify-behavior", "done")}, "settled"),
            ({"verify_code_task_id": "a", "blackbox_mode": "mechanical_only"}, {"a": code}, "queued"),
            ({"verify_code_task_id": "a", "verify_behavior_task_id": "b", "blackbox_mode": "mechanical_only"}, good,
             "malformed"),
        ]
        for evidence, cards, state in cases:
            with self.subTest(evidence=evidence, cards=cards):
                self.assertEqual(round_state(evidence, cards, self.REQUEST), state)

    def test_selection_table(self) -> None:
        from factonio.verification.round_replay import select_round

        high = {"rigor": "high", "panel_lanes": [{"label": "a"}, {"label": "b"}]}
        req_high = {**self.REQUEST, "rigor": "high", "panel": (("a", None, None, None), ("b", None, None, None))}
        mech = {"blackbox_mode": "mechanical_only"}
        cases = [
            (self.REQUEST, [], "create"),
            (self.REQUEST, [self._round("settled")], "reuse"),
            (self.REQUEST, [self._round("retired"), self._round("absent")], "create"),
            (self.REQUEST, [self._round("queued", **high)], "reuse"),
            (self.REQUEST, [self._round("partial")], "refuse"),
            (self.REQUEST, [self._round("malformed")], "refuse"),
            (self.REQUEST, [self._round("contradictory")], "refuse"),
            (self.REQUEST, [self._round("base_unknown")], "refuse"),
            (self.REQUEST, [self._round("queued", **mech)], "create"),
            (self.REQUEST, [self._round("active", **mech)], "refuse"),
            ({**self.REQUEST, "behavior": "mechanical_only"}, [self._round("active")], "reuse"),
            ({**self.REQUEST, "specialists": ("r1", ("sec",))}, [self._round("queued", **high)], "refuse"),
            (req_high, [self._round("active", **high)], "reuse"),
            (req_high, [self._round("queued")], "create"),
            (req_high, [self._round("active")], "refuse"),
            (req_high, [self._round("settled")], "create"),
            ({**req_high, "panel": (("c", None, None, None),)}, [self._round("queued", **high)], "create"),
            ({**self.REQUEST, "contract_sha256": "new"}, [self._round("settled", contract_sha256="old")], "create"),
            ({**self.REQUEST, "contract_sha256": "new"}, [self._round("active", contract_sha256="old")], "refuse"),
            ({**self.REQUEST, "contract_sha256": "same"}, [self._round("active", contract_sha256="same")], "reuse"),
            (self.REQUEST, [self._round("settled", contract_sha256=None)], "create"),
            (self.REQUEST, [self._round("active", contract_sha256=None)], "refuse"),
            (self.REQUEST, [self._round("queued", zero_scope=True)], "create"),
            ({**self.REQUEST, "zero_scope": True}, [self._round("active")], "reuse"),
            ({**self.REQUEST, "repaired_at": "2026-01-03T00:00:00.000000Z"}, [self._round("settled")], "create"),
            ({**self.REQUEST, "repaired_at": "2026-01-01T00:00:00.000000Z"}, [self._round("settled")], "reuse"),
            (self.REQUEST, [self._round("queued", "d_2", **high, supersedes=["d_1"]), self._round("partial")], "reuse"),
            (self.REQUEST, [self._round("retired", "d_2", **high, supersedes=["d_1"]), self._round("partial")],
             "refuse"),
        ]
        for request, rounds, action in cases:
            with self.subTest(request=request, rounds=rounds):
                self.assertEqual(select_round(request, rounds)["action"], action)
        out = select_round(req_high, [self._round("queued"), self._round("settled")])
        self.assertEqual([r["state"] for r in out["supersede"]], ["queued"])

    def test_identity_build_and_review_base(self) -> None:
        from factonio.verification.round_replay import classify, matches

        row = {"id": "d_1", "repo_slug": "ACME-svc", "card_id": "t_b", "ts": "2026-01-02T00:00:00.000000Z",
               "evidence": {"pr_number": 5, "head_sha": SHA.upper(), "review_base": "main", "verify_code_task_id": "a",
                            "blackbox_mode": "mechanical_only"}}
        self.assertTrue(matches(self.REQUEST, row))
        for change in ({"key": ("acme-svc", "pr", 5, "u", SHA)}, {"key": ("acme-svc", "pr", 5, None, NEW_SHA)}):
            self.assertFalse(matches({**self.REQUEST, **change}, row), change)
        self.assertFalse(matches(self.REQUEST, {**row, "evidence": {"pr_number": 5, "head_sha": SHA[:12]}}))
        facts = {"cards": {"a": {**self._card("verify-code"), "created_seq": 10}}, "receipts": {}, "build_done_seq": None}

        def state(request: dict[str, Any], r: dict[str, Any], **over: Any) -> Any:
            out = classify(r, {**facts, **over}, {**self.REQUEST, **request})
            return None if out is None else out["state"]

        self.assertEqual([state({}, row), state({"impl_card_id": "t_b"}, row), state({"impl_card_id": "t_x"}, row),
                          state({"review_base": "release"}, row)], ["queued", "queued", None, None])
        unbound = {**row, "card_id": ""}
        self.assertEqual([state({"impl_card_id": "t_x"}, unbound, build_done_seq=s) for s in (5, 15, None)],
                         ["queued", None, None])
        legacy = {**row, "evidence": {k: v for k, v in row["evidence"].items() if k != "review_base"}}
        legacy["evidence"]["mechanical_verify_decision_id"] = "d_r"
        receipt = {"decision": "mechanical_verify", "evidence": {"pr_number": 5, "head_sha": SHA, "base_branch": "main"}}
        self.assertEqual([state({}, legacy, receipts={"d_r": receipt}), state({"review_base": "release"}, legacy,
                                                                              receipts={"d_r": receipt}),
                          state({}, legacy), state({}, legacy, receipts={"d_r": {**receipt, "decision": "note"}}),
                          state({}, legacy, cards={}, receipts={})],
                         ["queued", None, "base_unknown", "base_unknown", "absent"])
