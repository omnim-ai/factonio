"""A quick Retry decision must not wait for an impossible Define amendment (#692)."""

import json
import unittest
from pathlib import Path
from typing import Any

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, _commit, _complete, _get_task, _git, _git_env, _task_count, _tools


class TestQuickRetryDecision(unittest.TestCase):
    def test_owner_reason_unlocks_one_build_without_an_amendment(self) -> None:
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), isolated_hermes_home(stores=True) as home:
                self.check_choice(home, choice)

    def check_choice(self, home: Path, choice: str) -> None:
        repo, _, head = _feature_repo(home, harness=False)
        _register_repo(repo, max_retries=1)
        run = _cli()
        spawn = _tools()["factonio_spawn_build"]["handler"]

        def cli(*args: str) -> dict[str, Any]:
            code, out, err = run(*args, "--json")
            self.assertEqual(code, 0, (out, err))
            return json.loads(out)

        start = cli("start", "acme/svc", "Preserve all rows", "--mode", "quick", "--unit", "rows")
        ws = start["workstream"]
        target = ("acme/svc", "--workstream", ws, "--unit", "rows")
        request = {"repo": "acme/svc", "workstream": ws, "unit": "rows", "title": "Repair", "body": "Fix rows"}

        def reject(build: str, sha: str) -> None:
            _complete(build, None, branch="feat", base_branch="main", head_sha=sha, repo="acme/svc")
            pair = cli("verify", *target, "--branch", "feat", "--base-branch", "main", "--head-sha", sha,
                       "--impl-card-id", build, "--rigor", "standard")
            _complete(pair["verify_code_task_id"], "reject", head_sha=sha,
                      findings=[{"rule": "keep rows", "kind": "code", "issue": "last row missing"}])
            _complete(pair["verify_behavior_task_id"], "pass", head_sha=sha, findings=[])

        reject(start["task_id"], head)
        retry = json.loads(spawn(request))
        self.assertTrue(retry["ok"], retry)
        _git(repo, "checkout", "-q", "feat")
        with _git_env():
            second = _commit(repo, {"svc/core.py": "X = 2\n"}, "retry")
        _git(repo, "checkout", "-q", "main")
        reject(retry["task_id"], second)
        refused = json.loads(spawn(request))
        self.assertFalse(refused["ok"], refused)
        limit = refused["retry_limit"]
        self.assertEqual(limit["awaiting"], "assessment", limit)
        assessment = limit["assessment_task_id"]
        _complete(assessment, None, outcome=choice, why="The last row is lost", recommendation="Use a buffer")
        self.assertEqual(json.loads(spawn(request))["retry_limit"]["awaiting"], "owner_decision")
        reason = "Stream each row independently, including the last one."
        before = _task_count()
        decision = cli("retry-decision", *target, "--assessment", assessment, "--choice", choice,
                       "--why", reason, "--confirm")
        resumed = json.loads(spawn(request))
        self.assertTrue(resumed["ok"], resumed.get("error"))
        body = _get_task(resumed["task_id"]).body
        self.assertIn(f"- Retry decision: `{decision['decision_id']}`", body.split("\n## ", 1)[0])
        self.assertIn(reason, body)
        self.assertFalse(json.loads(spawn(request))["ok"])
        self.assertEqual(_task_count(), before + 1)


class TestQuickFinalCheck(unittest.TestCase):
    def test_quick_spent_inconclusive_reassesses_once(self) -> None:
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), isolated_hermes_home(stores=True) as home:
                self.check_final_round(home, choice)

    def check_final_round(self, home: Path, choice: str) -> None:
        from factonio import trail

        repo, _, head = _feature_repo(home, harness=False)
        _register_repo(repo, max_retries=1)
        run = _cli()
        spawn = _tools()["factonio_spawn_build"]["handler"]

        def cli(*args: str) -> dict[str, Any]:
            code, out, err = run(*args, "--json")
            self.assertEqual(code, 0, (out, err))
            return json.loads(out)

        start = cli("start", "acme/svc", "Preserve all rows", "--mode", "quick", "--unit", "rows")
        ws = start["workstream"]
        request = {"repo": "acme/svc", "workstream": ws, "unit": "rows", "title": "Repair", "body": "Fix rows"}

        def verify(build_id: str, n: int, verdict: str) -> None:
            sha = head
            if n > 1:
                _git(repo, "checkout", "-q", "feat")
                with _git_env():
                    sha = _commit(repo, {"svc/core.py": f"X = {n}\n"}, f"round {n}")
                _git(repo, "checkout", "-q", "main")
            _complete(build_id, None, branch="feat", base_branch="main", head_sha=sha, repo="acme/svc")
            pair = cli("verify", "acme/svc", "--workstream", ws, "--unit", "rows", "--branch", "feat",
                       "--base-branch", "main", "--head-sha", sha, "--impl-card-id", build_id, "--rigor", "standard")
            findings = [{"rule": "keep rows", "kind": "code", "issue": "last row missing"}] if verdict == "reject" else []
            _complete(pair["verify_code_task_id"], verdict, head_sha=sha, findings=findings)
            _complete(pair["verify_behavior_task_id"], "pass", head_sha=sha, findings=[])

        def build() -> str:
            result = json.loads(spawn(request))
            self.assertTrue(result["ok"], result)
            return result["task_id"]

        verify(start["task_id"], 1, "reject")
        verify(build(), 2, "reject")
        previous = json.loads(spawn(request))["retry_limit"]["assessment_task_id"]
        _complete(previous, None, outcome=choice, why="The last row is lost", recommendation="Use a buffer")
        # Prior owner choice in the disposable history; no live owner action or approval.
        trail.log_decision("retry_limit_decision", workstream=ws, repo_slug="acme-svc", phase="build",
                           card_id=previous, why="Stream each row independently.", result="recorded",
                           evidence={"schema": 1, "workstream": ws, "unit": "rows", "assessment_card_id": previous,
                                     "choice": choice})
        verify(build(), 3, "reject")
        verify(build(), 4, "inconclusive")
        before = _task_count()
        first, replay = (json.loads(spawn(request)) for _ in range(2))
        self.assertEqual([first["ok"], replay["ok"]], [False, False])
        limits = [result["retry_limit"] for result in (first, replay)]
        self.assertEqual([r["awaiting"] for r in limits], ["assessment", "assessment"])
        current = limits[0]["assessment_task_id"]
        self.assertTrue(current and current != previous)
        self.assertEqual(limits[1]["assessment_task_id"], current)
        self.assertTrue(_get_task(current).title.startswith("[assess]"))
        self.assertEqual(_task_count(), before + 1)

    def test_quick_inconclusive_final_round_waits_for_verify_then_for_the_owner(self) -> None:
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), isolated_hermes_home(stores=True) as home:
                self.check_final_steps(home, choice)

    def check_final_steps(self, home: Path, choice: str) -> None:
        repo, _, head = _feature_repo(home, harness=False)
        _register_repo(repo, max_retries=1)
        run, spawn = _cli(), _tools()["factonio_spawn_build"]["handler"]

        def cli(*args: str) -> dict[str, Any]:
            code, out, err = run(*args, "--json")
            self.assertEqual(code, 0, (out, err))
            return json.loads(out)

        start = cli("start", "acme/svc", "Preserve all rows", "--mode", "quick", "--unit", "rows")
        target = ("acme/svc", "--workstream", start["workstream"], "--unit", "rows")
        request = {"repo": "acme/svc", "workstream": start["workstream"], "unit": "rows", "title": "Repair",
                   "body": "Fix rows"}

        def built(build_id: str, n: int) -> str:
            _git(repo, "checkout", "-q", "feat")
            with _git_env():
                sha = _commit(repo, {"svc/core.py": f"X = {n}\n"}, f"round {n}") if n > 1 else head
            _git(repo, "checkout", "-q", "main")
            _complete(build_id, None, branch="feat", base_branch="main", head_sha=sha, repo="acme/svc")
            return sha

        def pair(build_id: str, sha: str) -> dict[str, Any]:
            return cli("verify", *target, "--branch", "feat", "--base-branch", "main", "--head-sha", sha,
                       "--impl-card-id", build_id, "--rigor", "standard")

        def rejected(build_id: str, n: int) -> None:
            sha = built(build_id, n)
            lanes = pair(build_id, sha)
            _complete(lanes["verify_code_task_id"], "reject", head_sha=sha,
                      findings=[{"rule": "keep rows", "kind": "code", "issue": "last row missing"}])
            _complete(lanes["verify_behavior_task_id"], "pass", head_sha=sha, findings=[])

        def build() -> str:
            result = json.loads(spawn(request))
            self.assertTrue(result["ok"], result)
            return result["task_id"]

        def refused(awaiting: str, created: int = 0) -> Any:
            before = _task_count()
            result = json.loads(spawn(request))
            self.assertEqual((result["ok"], result["retry_limit"]["awaiting"]), (False, awaiting), result)
            self.assertEqual(_task_count(), before + created)
            return result["retry_limit"]["assessment_task_id"]

        rejected(start["task_id"], 1)
        rejected(build(), 2)
        previous = refused("assessment", created=1)
        _complete(previous, None, outcome=choice, why="The last row is lost", recommendation="Use a buffer")
        cli("retry-decision", *target, "--assessment", previous, "--choice", choice, "--why", "Stream each row.",
            "--confirm")
        rejected(build(), 3)
        final = build()
        self.assertIsNone(refused("verify"))  # still running
        sha = built(final, 4)
        self.assertIsNone(refused("verify"))  # done, no evidence of its round
        lanes = pair(final, sha)
        _complete(lanes["verify_code_task_id"], "inconclusive", head_sha=sha, findings=[])
        self.assertIsNone(refused("verify"))  # one lane unfinished
        _complete(lanes["verify_behavior_task_id"], "pass", head_sha=sha, findings=[])
        current = refused("assessment", created=1)
        self.assertNotIn(current, (None, previous))
        self.assertEqual(refused("assessment"), current)
        _complete(current, None, outcome=choice, why="Still unproven", recommendation="Narrow the change")
        self.assertEqual([refused("owner_decision") for _ in range(2)], [current, current])


if __name__ == "__main__":
    unittest.main()
