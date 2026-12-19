"""A Verify run is queryable by its id and ends in a definite state (#580): outcomes, evidence and one shared round."""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from tests._env import isolated_hermes_home, profile_free_temp_root
from tests._harness_fixtures import _commit_all, _git, _make_repo, _write
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import TWO_VENDORS, _cli, _get_task, _task_count, _tools, _trail_rows

WS = "slow-verify"


def _gated_hook(home: Path, exit_code: int = 0) -> str:
    """A required hook that logs each start, waits for ``home/release`` (20 s bound) and exits ``exit_code``."""
    log, release = home / "hook-starts", home / "release"
    return (f"echo start >> '{log}'; i=0; while [ ! -e '{release}' ] && [ $i -lt 400 ]; do sleep 0.05; "
            f"i=$((i+1)); done; exit {exit_code}")


def _slow_repo(home: Path, exit_code: int = 0) -> str:
    """Register ``acme/svc`` whose one required hook waits for release; returns the ``feature`` head."""
    from factonio.harness import bootstrap_verify_harness

    repo = _make_repo(home)
    harness = bootstrap_verify_harness(str(repo), hooks=[
        {"name": "slow", "kind": "property_test", "command": _gated_hook(home, exit_code)}])
    assert harness["written"], harness
    base = _commit_all(repo, "required hook")
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    _git(repo, "checkout", "-qb", "feature")
    _write(repo, "svc/core.py", "ANSWER = 42\n")
    head = _commit_all(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    _register_repo(repo, specs=(WS,))
    return head


def _request(head: str, **over):
    return {"repo": "acme/svc", "workstream": WS, "branch": "feature", "head_sha": head, "unit": "slow",
            "rigor": "standard", "has_ui": True, **over}


def _call(tool: str, args: dict) -> dict:
    return json.loads(_tools()[tool]["handler"](args))


def _status(run_id) -> dict:
    return _call("factonio_status", {"verify_run_id": run_id})


def _until_done(run_id, timeout: float = 30) -> dict:
    deadline = time.monotonic() + timeout
    res = _status(run_id)
    while res["state"] == "running" and time.monotonic() < deadline:
        time.sleep(0.05)
        res = _status(run_id)
    return res


def _hook_starts(home: Path) -> int:
    path = home / "hook-starts"
    return len(path.read_text().splitlines()) if path.exists() else 0


def _wait_for(predicate, timeout: float = 15) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)
    return predicate()


@contextmanager
def _home():
    with isolated_hermes_home(root=profile_free_temp_root(), stores=True) as home:
        try:
            yield home
        finally:
            (home / "release").touch()  # never leave a hook (or a background run) waiting


def _pending_gate(repo_spec, workstream, pr_number=None, **kw):
    return {"ok": False, "status": "pending", "decision_id": None, "receipt": None, "reused": False,
            "reasons": ["CI checks are still running"], "public_errors": [], "verification_mode": None,
            "workstream": workstream, "pr_number": pr_number, "head_sha": kw.get("head_sha"),
            "gate_verify_on_ci": "always"}


class TestRunState(unittest.TestCase):
    """The pure decision: recorded facts and executor liveness, never elapsed time."""

    RUN = "vr_" + "a" * 20
    PASS = {"ok": True, "mechanical_verify_status": "pass", "mechanical_verify_decision_id": "d1", "head_sha": "h",
            "spawned_cards": ["t1", "t2"], "verify_code_task_id": "t1", "harness_path": "/private"}
    PROOF = {"receipt": {"decision": "mechanical_verify", "result": "pass", "evidence": {"head_sha": "h"}},
             "cards": ["t1", "t2"], "round_recorded": True}

    def state(self, outcome, alive=False, evidence=None, run_id=None):
        from factonio.verification.pause import run_state

        record = {"run_id": self.RUN, "outcome": outcome}
        return run_state(run_id or self.RUN, record, owner_alive=alive, evidence=evidence or {})

    def test_unfinished_run_is_running_only_while_its_executor_lives(self):
        self.assertEqual(self.state(None, alive=True), {"ok": False, "state": "running", "run_id": self.RUN})
        self.assertEqual(self.state(None)["state"], "fail")
        self.assertEqual(self.state(None, alive=True, run_id="vr_" + "b" * 20)["state"], "fail")

    def test_pass_needs_every_piece_of_named_evidence(self):
        ok = self.state({"result": self.PASS}, evidence=self.PROOF)
        self.assertEqual((ok["state"], ok["ok"], "harness_path" in ok), ("pass", True, False))
        broken = {
            "receipt missing": {**self.PROOF, "receipt": None},
            "receipt failed": {**self.PROOF, "receipt": {**self.PROOF["receipt"], "result": "fail"}},
            "receipt other head": {**self.PROOF, "receipt": {**self.PROOF["receipt"], "evidence": {"head_sha": "x"}}},
            "card missing": {**self.PROOF, "cards": ["t1"]},
            "round unrecorded": {**self.PROOF, "round_recorded": False},
            "unreadable": {"unreadable": "disk"},
        }
        for name, evidence in broken.items():
            with self.subTest(name):
                out = self.state({"result": self.PASS}, evidence=evidence)
                self.assertEqual((out["state"], out["ok"]), ("fail", False))
                self.assertTrue(out["public_errors"])
        for name, result in {"no receipt id": {**self.PASS, "mechanical_verify_decision_id": None},
                             "no cards": {**self.PASS, "spawned_cards": []}}.items():
            with self.subTest(name):
                self.assertEqual(self.state({"result": result}, evidence=self.PROOF)["state"], "fail")

    def test_malformed_outcomes_fail_with_a_safe_error(self):
        for outcome in ({}, {"result": None}, {"result": []}, "pass", 1):
            with self.subTest(outcome=outcome):
                out = self.state(outcome)
                self.assertEqual((out["state"], out["ok"]), ("fail", False))
                self.assertTrue(out["public_errors"])
        empty = self.state({"result": {"ok": False}})
        self.assertEqual(empty["public_errors"], ["the Verify run did not pass"])


class TestRunOutcomes(unittest.TestCase):
    def test_quick_pass_keeps_its_fields_and_reads_back_without_side_effects(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head, "unit": "api"})
            self.assertEqual((res["state"], res["ok"], res["mechanical_verify_status"]), ("pass", True, "pass"), res)
            self.assertRegex(res["run_id"], r"^vr_[0-9a-f]{20}$")
            self.assertEqual(len(res["spawned_cards"]), 2)
            self.assertIn("harness_path", res)  # the synchronous result's fields are all still there
            trail = len(_trail_rows("mechanical_verify", WS)) + len(_trail_rows("spawn_verify", WS))
            for _ in range(3):
                read = _status(res["run_id"])
                self.assertEqual((read["state"], read["ok"], read["run_id"]), ("pass", True, res["run_id"]))
                self.assertEqual(read["spawned_cards"], res["spawned_cards"])
                self.assertEqual(read["mechanical_verify_decision_id"], res["mechanical_verify_decision_id"])
                self.assertNotIn("harness_path", read)
                self.assertNotIn("repos", read)  # never the aggregate status
            self.assertEqual(_task_count(), 2)
            self.assertEqual(len(_trail_rows("mechanical_verify", WS)) + len(_trail_rows("spawn_verify", WS)), trail)

    def test_delayed_failure_ends_as_fail_with_public_errors_and_no_cards(self):
        with _home() as home:
            head = _slow_repo(home, exit_code=3)
            first = _call("factonio_spawn_verify", _request(head))
            self.assertEqual(first, {"ok": False, "state": "running", "run_id": first["run_id"]})
            self.assertEqual(_status(first["run_id"])["state"], "running")
            (home / "release").touch()
            res = _until_done(first["run_id"])
            self.assertEqual((res["state"], res["ok"], res["mechanical_verify_status"]), ("fail", False, "fail"), res)
            self.assertEqual(res["blocked_by"], "mechanical_verification")
            self.assertTrue(res["public_errors"] and all(isinstance(e, str) and e for e in res["public_errors"]))
            receipt, = _trail_rows("mechanical_verify", WS)
            self.assertEqual((receipt["result"], res["mechanical_verify_decision_id"]), ("fail", receipt["id"]))
            self.assertEqual((_task_count(), _trail_rows("spawn_verify", WS)), (0, []))

    def test_pending_ci_is_a_blocked_failure_not_running_work(self):
        with _home() as home, mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=_pending_gate):
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head})
            for out in (res, _status(res["run_id"])):
                self.assertEqual((out["state"], out["ok"], out["mechanical_verify_status"], out["blocked_by"]),
                                 ("fail", False, "pending", "mechanical_verification"), out)
                self.assertEqual(out["public_errors"], ["CI checks are still running"])
                self.assertEqual(out["spawned_cards"], [])
            self.assertEqual(_task_count(), 0)
            code, text, _ = _cli()("verify", "acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head,
                                   "--json")
            cli = json.loads(text)
            self.assertEqual((code, cli["ok"], cli["status"], "state" in cli), (1, False, "pending", False))

    def test_mechanical_only_passes_with_zero_cards(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head, "mechanical_only": True})
            read = _status(res["run_id"])
            for out in (res, read):
                self.assertEqual((out["state"], out["ok"], out["spawned_cards"], out["mechanical_only"]),
                                 ("pass", True, [], True), out)
            receipt, = _trail_rows("mechanical_verify", WS)
            self.assertEqual(read["mechanical_verify_decision_id"], receipt["id"])
            self.assertEqual(_task_count(), 0)

    def test_cli_verify_json_is_unchanged_and_synchronous(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            code, text, err = _cli()("verify", "acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head,
                                     "--unit", "api", "--json")
            res = json.loads(text)
            self.assertEqual((code, res["ok"], len(res["spawned_cards"])), (0, True, 2), err)
            self.assertFalse({"state", "run_id"} & set(res))
            code, text, _ = _cli()("verify", "acme/nope", "--workstream", WS, "--branch", "feat", "--head-sha", head,
                                   "--json")
            self.assertEqual((code, json.loads(text)["ok"]), (1, False))

    def test_refused_request_is_a_definite_failure(self):
        with _home():
            res = _call("factonio_spawn_verify", {"repo": "acme/nope", "workstream": WS, "branch": "feat",
                                                  "head_sha": "a" * 40})
            self.assertEqual((res["ok"], res["state"]), (False, "fail"), res)
            self.assertIn("not registered", res["error"])
            self.assertEqual(res["public_errors"], [res["error"]])
            self.assertEqual(_status(res["run_id"])["state"], "fail")


_CHILD = """
import sys, time
from factonio.orchestrator.verify_run import spawn_verify_run
res = spawn_verify_run(dict(repo_spec="acme/svc", workstream=sys.argv[1], branch="feature", head_sha=sys.argv[2],
                            unit="slow", rigor="standard", has_ui=True), wait=0.0)
print(res["run_id"], flush=True)
time.sleep(120)
"""


class TestRunEvidence(unittest.TestCase):
    def test_killed_executor_reads_fail_and_a_fresh_process_reads_the_same(self):
        with _home() as home:
            head = _slow_repo(home)
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
            child = subprocess.Popen([sys.executable, "-c", _CHILD, WS, head], stdout=subprocess.PIPE, env=env,
                                     text=True)
            assert child.stdout is not None
            try:
                run_id = child.stdout.readline().strip()
                self.assertTrue(_wait_for(lambda: _hook_starts(home) == 1), "the child's gate never started")
                self.assertEqual(_status(run_id)["state"], "running")
            finally:
                child.send_signal(signal.SIGKILL)
                child.wait(timeout=15)
                child.stdout.close()
            res = _status(run_id)
            self.assertEqual((res["state"], res["ok"]), ("fail", False), res)
            self.assertIn("stopped before recording an outcome", res["public_errors"][0])
            fresh = subprocess.run([sys.executable, "-c", "import json, sys\n"
                                    "from factonio.orchestrator.verify_run import verify_run_status\n"
                                    "print(json.dumps(verify_run_status(sys.argv[1])))", run_id],
                                   capture_output=True, text=True, env=env, timeout=60, check=True)
            self.assertEqual(json.loads(fresh.stdout), res)
            self.assertEqual(_task_count(), 0)

    def test_outcome_lost_after_receipt_and_cards_never_reads_pass(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            request = {"repo": "acme/svc", "workstream": WS, "branch": "feat", "head_sha": head, "unit": "api"}
            with mock.patch("factonio.orchestrator.verify_run._publish", side_effect=OSError("disk full")):
                res = _call("factonio_spawn_verify", request)
            self.assertEqual((res["state"], res["ok"]), ("fail", False), res)
            self.assertEqual((_task_count(), len(_trail_rows("mechanical_verify", WS))), (2, 1))
            self.assertEqual(_status(res["run_id"])["state"], "fail")
            passed = _call("factonio_spawn_verify", request)  # a later round at the same head passes on its own id
            self.assertEqual((passed["state"], passed["round_reused"]), ("pass", True), passed)
            self.assertEqual(_status(res["run_id"])["state"], "fail")

    def test_missing_card_makes_a_recorded_pass_unproven(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head})
            self.assertEqual(_status(res["run_id"])["state"], "pass")
            from factonio.foundation.store_kanban import resolve_kanban_db_path

            with sqlite3.connect(resolve_kanban_db_path()) as conn:
                conn.execute("DELETE FROM tasks WHERE id = ?", (res["verify_behavior_task_id"],))
            read = _status(res["run_id"])
            self.assertEqual((read["state"], read["ok"]), ("fail", False))
            self.assertIn(res["verify_behavior_task_id"], read["public_errors"][0])

    def test_invalid_unknown_and_foreign_ids_fail_without_the_aggregate(self):
        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head, "mechanical_only": True})
            for bad in (None, 7, True, "", " ", "vr_", "vr_" + "Z" * 20, res["run_id"] + "\x00", "../" + res["run_id"],
                        "vr_" + "0" * 20):
                with self.subTest(bad=bad):
                    out = _status(bad)
                    self.assertEqual((out["ok"], out["state"]), (False, "fail"))
                    self.assertTrue(out["public_errors"])
                    self.assertNotIn("repos", out)
            mixed = _call("factonio_status", {"verify_run_id": res["run_id"], "workstream": WS})
            self.assertEqual((mixed["ok"], mixed["state"]), (False, "fail"))
            other = home / "other-board" / "kanban.db"
            other.parent.mkdir()
            from hermes_cli.kanban_db_connect import connect_closing

            with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(other)}):
                with connect_closing():
                    pass
                self.assertEqual(_status(res["run_id"])["public_errors"],
                                 ["no Verify run with this id is recorded on this board"])
            code, text, _ = _cli()("status", "--verify-run-id", res["run_id"], "--json")
            self.assertEqual((code, json.loads(text)["state"]), (0, "pass"))
            code, text, _ = _cli()("status", "--verify-run-id", "nope", "--json")
            self.assertEqual((code, json.loads(text)["state"]), (1, "fail"))

    def test_pause_during_the_gate_creates_no_card(self):
        from factonio.orchestrator.pause_actions import pause_workstream

        with _home() as home:
            from hermes_cli import kanban_db as kb
            from hermes_cli.kanban_db_connect import connect_closing

            from factonio import trail

            head = _slow_repo(home)
            trail.record_transition("start_workstream", workstream=WS, phase="build", why="seed", result="spawned")
            with connect_closing() as conn:
                kb.create_task(conn, title="[build] queued", assignee="factonio", tenant=WS)
            first = _call("factonio_spawn_verify", _request(head))
            self.assertEqual(first["state"], "running", first)
            paused = pause_workstream(WS, why="hold verify")
            self.assertTrue(paused["ok"], paused)
            before = _task_count()
            (home / "release").touch()
            res = _until_done(first["run_id"])
            self.assertEqual((res["state"], res["ok"]), ("fail", False), res)
            self.assertIn("pause", res["public_errors"][0].lower())
            self.assertEqual((_task_count(), _trail_rows("spawn_verify", WS)), (before, []))


class TestSharedRound(unittest.TestCase):
    def test_equivalent_tool_and_cli_requests_share_one_run_and_roster(self):
        with _home() as home:
            head = _slow_repo(home)
            first = _call("factonio_spawn_verify", _request(head))
            self.assertEqual(first["state"], "running")
            again = _call("factonio_spawn_verify", _request(head, rigor=None))
            self.assertEqual(again, first)
            cli_out = {}

            def cli():
                cli_out["res"] = _cli()("verify", "acme/svc", "--workstream", WS, "--branch", "feature",
                                        "--head-sha", head, "--unit", "slow", "--rigor", "standard", "--has-ui",
                                        "--json")

            from factonio.orchestrator import verify_run

            with mock.patch.object(verify_run, "_wait", wraps=verify_run._wait) as waiting:
                thread = threading.Thread(target=cli)
                thread.start()
                self.assertTrue(_wait_for(lambda: waiting.called), "the CLI request never joined the run")
            self.assertEqual(waiting.call_args.args[:3], (first["run_id"], None, None))
            self.assertEqual((_task_count(), _hook_starts(home)), (0, 1))
            (home / "release").touch()
            thread.join(30)
            code, text, err = cli_out["res"]
            joined = json.loads(text)
            done = _until_done(first["run_id"])
            self.assertEqual((code, joined["ok"], joined["round_reused"]), (0, True, True), err)
            self.assertEqual(done["state"], "pass")
            self.assertEqual(joined["spawned_cards"], done["spawned_cards"])
            self.assertEqual((_task_count(), _hook_starts(home)), (2, 1))
            self.assertEqual((len(_trail_rows("spawn_verify", WS)), len(_trail_rows("mechanical_verify", WS))),
                             (1, 1))

    def test_another_unit_or_head_runs_independently(self):
        with _home() as home:
            head = _slow_repo(home)
            first = _call("factonio_spawn_verify", _request(head))
            other = _call("factonio_spawn_verify", _request(head, unit="other"))
            self.assertEqual((first["state"], other["state"]), ("running", "running"))
            self.assertNotEqual(first["run_id"], other["run_id"])
            self.assertTrue(_wait_for(lambda: _hook_starts(home) == 2))
            (home / "release").touch()
            results = [_until_done(r["run_id"]) for r in (first, other)]
            self.assertEqual([r["state"] for r in results], ["pass", "pass"], results)
            self.assertEqual((_task_count(), len(_trail_rows("mechanical_verify", WS))), (4, 2))

    def test_high_rigor_run_records_one_panel_with_specialists(self):
        from factonio.config.config import list_repos, save_repos_store, save_settings

        with _home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            save_settings({"verify_panel": TWO_VENDORS})
            repos = list_repos()
            repos["acme-svc"]["specialist_reviewers"] = [
                {"id": "maint", "name": "Maintenance", "role": "required", "brief": "Flag duplication.", "model": None}]
            save_repos_store(repos)
            res = _call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WS, "branch": "feat",
                                                  "head_sha": head, "rigor": "high"})
            read = _status(res["run_id"])
            self.assertEqual((read["state"], read["rigor"]), ("pass", "high"), read)
            spawn, = _trail_rows("spawn_verify", WS)
            self.assertEqual(read["panel"]["panel_id"], spawn["evidence"]["panel_id"])
            self.assertEqual(len(read["panel"]["lanes"]), 2)
            self.assertEqual(len(read["spawned_cards"]), 4)
            reviewer, = read["specialists"]["reviewers"]
            self.assertEqual(read["specialist_cards"], [reviewer["card_id"]])
            self.assertIn("[specialist", _get_task(reviewer["card_id"]).title)
            self.assertEqual(_task_count(), 5)
            self.assertEqual(_status(res["run_id"]), read)
            self.assertEqual(_task_count(), 5)


if __name__ == "__main__":
    unittest.main()
