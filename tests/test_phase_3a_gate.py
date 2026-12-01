"""Phase 3a deterministic gate (Unit 2): `harness.run_phase_3a_local`, `orchestrator.run_deterministic_verify`,
automatic gating / fast path / receipt stamps in `spawn_verification_pair`, and the CLI / tool surfaces."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_blackbox_layer_a import _harnessed_repo
from tests.test_local_publish_gate import SHA, TWO_VENDORS, _FakeCtx, _get_task, _task_count, _trail_rows
from tests.test_verify_harness import _commit_all, _git, _make_repo, _write

TENANT = "t-p3a"


def _feature_repo(home: Path, *, harness: bool = True, globs: Optional[list[str]] = None) -> tuple[Path, str, str]:
    """``(repo, base_sha, head_sha)``: ``main`` plus a ``feat`` branch touching ``svc/core.py``; ``origin/main`` set."""
    repo = _harnessed_repo(home) if harness else _make_repo(home)
    if globs is not None:
        manifest = repo / ".factonio" / "harness.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["pure_core_globs"] = globs
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        _commit_all(repo, "pure core globs")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "update-ref", "refs/remotes/origin/main", base)
    _git(repo, "checkout", "-q", "-b", "feat")
    _write(repo, "svc/core.py", "X = 1\n")
    head = _commit_all(repo, "feature")
    _git(repo, "checkout", "-q", "main")
    return repo, base, head


def _harness_removal_repo(home: Path, *removed: str) -> tuple[Path, str]:
    """``(repo, head_sha)``: a harnessed ``main`` (also ``origin/main``) and a ``feat`` branch deleting ``removed``."""
    repo = _harnessed_repo(home)
    _git(repo, "update-ref", "refs/remotes/origin/main", _git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "-b", "feat")
    _write(repo, "svc/core.py", "X = 1\n")
    for name in removed:
        _git(repo, "rm", "-q", f".factonio/{name}")
    head = _commit_all(repo, "drop the harness")
    _git(repo, "checkout", "-q", "main")
    return repo, head


def _stacked_removal_repo(home: Path) -> tuple[Path, str]:
    """``(repo, head_sha)``: ``main`` (= ``origin/main``) predates the harness, ``stack-base`` (= ``origin/stack-base``)
    adds it with required hooks, and ``feat``, stacked on ``stack-base``, deletes the whole ``.factonio/``."""
    repo = _harnessed_repo(home)
    harnessed = _git(repo, "rev-parse", "HEAD")
    _git(repo, "branch", "stack-base", harnessed)
    _git(repo, "update-ref", "refs/remotes/origin/stack-base", harnessed)
    _git(repo, "reset", "-q", "--hard", "HEAD~1")
    _git(repo, "update-ref", "refs/remotes/origin/main", _git(repo, "rev-parse", "HEAD"))
    _git(repo, "checkout", "-q", "-b", "feat", "stack-base")
    _write(repo, "svc/core.py", "X = 1\n")
    _git(repo, "rm", "-r", "-q", ".factonio")
    head = _commit_all(repo, "drop the stack base's harness")
    _git(repo, "checkout", "-q", "main")
    return repo, head


_REMOVALS = (("verify.md", "harness.json"), ("verify.md",), ("harness.json",))


def _register(repo: Path, **kw: Any) -> None:
    from factonio.repos import add_repo

    add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False, **kw)


def _holdout(files: dict[str, str], tenant: str = TENANT) -> Path:
    from factonio.config import holdout_dir_path

    top = holdout_dir_path(tenant)
    for rel, text in files.items():
        _write(top, rel, text)
    return top


def _green(sha: str, **over: Any) -> dict[str, Any]:
    return {"ok": True, "head_sha": sha, "base_branch": "main", "contexts_truncated": False,
            "checks": {"passed": ["ci"], "failed": [], "pending": []}, "head_rollup_state": "SUCCESS",
            "approval_gates": [], "review_automation_running": False, **over}


class _GateStub:
    """A recording `inspect_pr_gate` stand-in."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result, self.calls = result, 0

    def __call__(self, full_repo: str, pr: int, **kw: Any) -> dict[str, Any]:
        self.calls += 1
        return dict(self.result)


class _RunnerSpy:
    """Wraps the real `run_phase_3a_local` and counts invocations."""

    def __init__(self, override: Optional[dict[str, Any]] = None) -> None:
        self.calls, self.override = 0, override

    def __call__(self, repo_spec: str, **kw: Any) -> dict[str, Any]:
        from factonio.harness import run_phase_3a_local

        self.calls += 1
        res = run_phase_3a_local(repo_spec, **kw)
        return {**res, **(self.override or {})}


def _receipt_rows(tenant: str = TENANT) -> list[dict[str, Any]]:
    return _trail_rows("deterministic_verify", tenant)


def _cli() -> Any:
    from factonio.commands import register_cli

    ctx = _FakeCtx()
    register_cli(ctx, PLUGIN_ROOT)
    entry = ctx.cli["factonio"]
    parser = argparse.ArgumentParser(prog="hermes factonio")
    entry["setup_fn"](parser)

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                entry["handler_fn"](parser.parse_args(list(argv)))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    return run


def _offline() -> Any:
    """No network: `add` registers with offline remote info instead of `gh api`."""
    from factonio.repos.registry import _offline_remote_info

    return mock.patch("factonio.repos.inspect_github_repo", side_effect=_offline_remote_info)


class _GitFault:
    """Wraps the harness `run_git` seam: git commands starting with any ``failing`` prefix exit 1 without running."""

    def __init__(self, *failing: tuple[str, ...]) -> None:
        from factonio.harness import run_git

        self.real, self.failing, self.failed = run_git, failing, []

    def __call__(self, args: list[str], **kw: Any) -> Any:
        import subprocess

        if any(tuple(args[:len(f)]) == f for f in self.failing):
            self.failed.append(tuple(args[:2]))
            return subprocess.CompletedProcess(["git", *args], 1, "", "injected failure")
        return self.real(args, **kw)

    def patch(self) -> Any:
        return mock.patch("factonio.harness.run_git", side_effect=self)


def _tools() -> dict[str, dict[str, Any]]:
    from factonio.agent_tools import register_tools

    ctx = _FakeCtx()
    register_tools(ctx)
    return ctx.tools


class TestRunPhase3aLocal(unittest.TestCase):
    def test_exact_head_in_a_throwaway_worktree_leaves_the_checkout_untouched(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            marker = home / "ran.txt"
            top = _holdout({"check_one.py": f"open({str(marker)!r}, 'w').write('x')\n", "story.md": "x"})
            before = (_git(repo, "worktree", "list", "--porcelain"), _git(repo, "status", "--porcelain"),
                      _git(repo, "rev-parse", "HEAD"))
            res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main", holdout_dir=top)
            after = (_git(repo, "worktree", "list", "--porcelain"), _git(repo, "status", "--porcelain"),
                     _git(repo, "rev-parse", "HEAD"))
            self.assertEqual(before, after)
            self.assertFalse((repo / "svc" / "core.py").exists(), "the registered checkout stays on main")
            self.assertTrue(res["harness_present"])
            duration = res["local_layer_a"].pop("duration_s")  # additive Phase 3a wall-clock timing
            self.assertTrue(isinstance(duration, float) and duration >= 0, duration)
            self.assertEqual(res["local_layer_a"], {"status": "pass", "ran": True, "ok": True, "harness_valid": True,
                                                    "doctor_ok": True, "hooks_ok": True, "cqs_ok": True,
                                                    "formal_specs_in_sync": True})
            self.assertEqual(res["scenarios"], [{"name": "scenario-01", "executable": False},
                                                {"name": "scenario-02", "executable": False}])
            self.assertFalse(marker.exists(), "Phase 3a never executes a hidden scenario")
            self.assertNotIn("scenario_symptom_errors", res)
            self.assertEqual(res["changed_files"], ["svc/core.py"])
            self.assertEqual(res["gate_loosening"], {"checked": True, "loosened": False, "findings": []})
            self.assertEqual([h["name"] for h in res["hook_results"]], ["arch", "props"])

    def test_failing_or_mutating_script_never_runs(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            marker = home / "ran.txt"
            top = _holdout({"secret_probe_name.py": f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(3)\n",
                            "secret_probe_name.sh": f"touch {str(marker)!r}\nexit 3\n"})
            res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main", holdout_dir=top)
            self.assertFalse(res["harness_present"])
            self.assertEqual((res["local_layer_a"]["status"], res["public_errors"]), ("skipped", []))
            self.assertEqual(res["scenarios"], [{"name": "scenario-01", "executable": False},
                                                {"name": "scenario-02", "executable": False}])
            self.assertFalse(marker.exists())
            blob = json.dumps(res)
            for leak in ("secret_probe_name", str(top), "holdout"):
                self.assertNotIn(leak, blob)

    def test_unharnessed_head_without_scenarios_is_skipped(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")
            self.assertEqual(res["local_layer_a"]["status"], "skipped")
            self.assertTrue(res["local_layer_a"]["ok"])
            self.assertEqual(res["formal_spec"]["status"], "skipped")
            self.assertEqual(res["gate_loosening"], {"checked": True, "loosened": False, "findings": []})
            self.assertEqual(res["public_errors"], [])

    def test_removed_harness_is_gate_loosening_and_fails_closed(self):
        from factonio.harness import run_phase_3a_local

        for removed in _REMOVALS:
            with self.subTest(removed=removed), isolated_hermes_home() as home:
                repo, head = _harness_removal_repo(home, *removed)
                res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/remotes/origin/main")
                gate = res["gate_loosening"]
                self.assertEqual((gate["checked"], gate["loosened"]), (True, True))
                for name in removed:
                    self.assertTrue(any(f".factonio/{name}" in f and "removed" in f for f in gate["findings"]),
                                    gate["findings"])
                layer_a = res["local_layer_a"]
                self.assertEqual((layer_a["status"], layer_a["ok"]), ("fail", False))
                for finding in gate["findings"]:
                    self.assertIn(finding, res["public_errors"])

    def test_missing_commit_and_unpinned_harness_fail_closed(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, _ = _feature_repo(home)
            missing = run_phase_3a_local(str(repo), head_sha="f" * 40, base_ref="refs/heads/main")
            self.assertEqual(missing["local_layer_a"]["status"], "fail")
            self.assertIn("not available", missing["public_errors"][0])
            unpinned = run_phase_3a_local(str(repo), head_sha=None)
            self.assertEqual(unpinned["local_layer_a"]["status"], "fail")
            with self.assertRaises(ValueError):
                run_phase_3a_local(str(repo), head_sha="abc123")

    def test_unharnessed_git_repo_fails_closed_when_the_exact_commit_is_unavailable(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, _ = _feature_repo(home, harness=False)
            missing = run_phase_3a_local(str(repo), head_sha="f" * 40, base_ref="refs/heads/main")
            self.assertEqual((missing["local_layer_a"]["status"], missing["local_layer_a"]["ok"]), ("fail", False))
            self.assertFalse(missing["harness_present"])
            self.assertIn("not available", missing["public_errors"][0])
            unpinned = run_phase_3a_local(str(repo), head_sha=None)
            self.assertEqual(unpinned["local_layer_a"]["status"], "fail")

    def test_worktree_add_failure_fails_closed_with_or_without_a_harness(self):
        from factonio.harness import run_phase_3a_local

        for harness in (False, True):
            with self.subTest(harness=harness), isolated_hermes_home() as home:
                repo, _, head = _feature_repo(home, harness=harness)
                fault = _GitFault(("worktree", "add"))
                with fault.patch():
                    res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")
                self.assertEqual(fault.failed, [("worktree", "add")])
                self.assertEqual((res["local_layer_a"]["status"], res["local_layer_a"]["ok"]), ("fail", False))
                self.assertIn("could not check out", res["public_errors"][0])

    def test_failing_post_checkout_hook_rolls_back_the_partial_worktree(self):
        import os
        import tempfile

        from factonio.harness import run_phase_3a_local
        from factonio.orchestrator import spawn_verification_pair

        for harness in (False, True):
            with self.subTest(harness=harness), isolated_hermes_home() as home:
                repo, _, head = _feature_repo(home, harness=harness)
                _register(repo)
                hook = repo / _git(repo, "rev-parse", "--git-path", "hooks/post-checkout").strip()
                hook.parent.mkdir(parents=True, exist_ok=True)
                hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
                os.chmod(hook, 0o755)
                before = _git(repo, "worktree", "list", "--porcelain")
                scratch = home / "phase3a-tmp"
                scratch.mkdir()
                with mock.patch.object(tempfile, "tempdir", str(scratch)):
                    res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")
                    self.assertEqual(list(scratch.iterdir()), [], "temp dir left behind")
                    spawned = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head)
                    self.assertEqual(list(scratch.iterdir()), [], "temp dir left behind")
                self.assertEqual((res["local_layer_a"]["status"], res["local_layer_a"]["ok"]), ("fail", False))
                self.assertIn("could not check out", res["public_errors"][0])
                self.assertNotIn("cleanup failed", res["public_errors"][0])
                self.assertEqual((spawned["ok"], spawned["phase_3a_status"]), (False, "fail"))
                self.assertEqual((spawned["spawned_cards"], _task_count()), ([], 0))
                self.assertEqual(_git(repo, "worktree", "list", "--porcelain"), before)

    def test_failed_worktree_teardown_fails_closed(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            fault = _GitFault(("worktree", "remove"), ("worktree", "prune"))
            with fault.patch():
                res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")
            self.assertEqual(fault.failed, [("worktree", "remove"), ("worktree", "prune")])
            self.assertIn("prunable", _git(repo, "worktree", "list", "--porcelain"), "registration was left behind")
            layer_a = res["local_layer_a"]
            self.assertEqual((layer_a["status"], layer_a["ok"]), ("fail", False))
            self.assertEqual(res["public_errors"], ["Phase 3a worktree cleanup failed."])
            _git(repo, "worktree", "prune")
            clean = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/main")
            self.assertEqual((clean["local_layer_a"]["status"], clean["local_layer_a"]["ok"]), ("skipped", True))
            self.assertNotIn("prunable", _git(repo, "worktree", "list", "--porcelain"))

    def test_non_git_directory_skips_only_without_a_harness(self):
        from factonio.harness import bootstrap_verify_harness, run_phase_3a_local

        with isolated_hermes_home() as home:
            plain = home / "plain"
            plain.mkdir()
            self.assertEqual(run_phase_3a_local(str(plain), head_sha=SHA)["local_layer_a"]["status"], "skipped")
            top = _holdout({"check.py": "pass\n"})
            res = run_phase_3a_local(str(plain), head_sha=SHA, holdout_dir=top)
            self.assertEqual((res["local_layer_a"]["status"], res["scenarios"]),
                             ("skipped", [{"name": "scenario-01", "executable": False}]))
            bootstrap_verify_harness(str(plain), hooks=[{"name": "arch", "kind": "architecture", "command": "true"}])
            harnessed = run_phase_3a_local(str(plain), head_sha=SHA)
            self.assertEqual((harnessed["local_layer_a"]["status"], harnessed["harness_present"]), ("fail", True))

    def test_unresolvable_base_ref_fails_a_harnessed_head(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            res = run_phase_3a_local(str(repo), head_sha=head, base_ref="refs/heads/nope")
            self.assertEqual(res["local_layer_a"]["status"], "fail")
            self.assertTrue(any("base ref" in e for e in res["public_errors"]))


class TestRunDeterministicVerify(unittest.TestCase):
    def test_local_pass_logs_one_pinned_receipt_and_reuses_it(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo, publish_policy="ask")
            spy = _RunnerSpy()
            first = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy)
            self.assertEqual((first["status"], first["ok"], first["reused"]), ("pass", True, False))
            self.assertEqual(first["receipt"]["ci_gate"]["status"], "skipped")
            rows = _receipt_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["phase"], rows[0]["result"], rows[0]["id"]), ("verify", "pass", first["decision_id"]))
            self.assertEqual(rows[0]["evidence"]["head_sha"], head)
            self.assertEqual((rows[0]["evidence"]["branch"], rows[0]["evidence"]["base_branch"]), ("feat", "main"))
            again = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy)
            self.assertEqual((again["reused"], again["decision_id"], spy.calls), (True, first["decision_id"], 1))
            forced = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy,
                                              force_rerun=True)
            self.assertEqual((forced["reused"], spy.calls, len(_receipt_rows())), (False, 2, 2))

    def test_new_head_sha_invalidates_the_receipt(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            spy = _RunnerSpy()
            run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy)
            _git(repo, "checkout", "-q", "feat")
            _write(repo, "svc/core.py", "X = 2\n")
            new_head = _commit_all(repo, "next")
            _git(repo, "checkout", "-q", "main")
            res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=new_head, run_layer_a_fn=spy)
            self.assertEqual((res["reused"], res["head_sha"], spy.calls), (False, new_head, 2))

    def test_local_head_drift_fails_without_running(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, base, _ = _feature_repo(home)
            _register(repo)
            spy = _RunnerSpy()
            res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=base, run_layer_a_fn=spy)
            self.assertEqual((res["status"], spy.calls), ("fail", 0))
            self.assertIn("head_drift", res["public_errors"][0])

    def test_local_branch_drift_after_a_cached_pass_fails_closed_with_zero_cards(self):
        from factonio.orchestrator import run_deterministic_verify, spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            spy = _RunnerSpy()
            first = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy)
            self.assertEqual(first["status"], "pass")
            _git(repo, "checkout", "-q", "feat")
            _write(repo, "svc/core.py", "X = 3\n")
            _commit_all(repo, "moved on")
            _git(repo, "checkout", "-q", "main")
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy)
            self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]),
                             (False, "deterministic_gate", "fail"))
            self.assertFalse(res["reused"])
            self.assertIn("head_drift", res["public_errors"][0])
            self.assertEqual((res["spawned_cards"], _task_count(), spy.calls), ([], 0, 1))
            self.assertEqual([r["result"] for r in _receipt_rows()], ["fail", "pass"])

    def test_ci_pre_gate_matrix(self):
        from factonio.orchestrator import run_deterministic_verify

        cases = [  # (policy, rigor, CI required on a PR)
            ("auto", "standard", False), ("auto", "high", True), ("always", "standard", True),
            ("always", "high", True), ("never", "standard", False), ("never", "high", False),
        ]
        for policy, rigor, required in cases:
            with self.subTest(policy=policy, rigor=rigor), isolated_hermes_home() as home:
                repo, _, head = _feature_repo(home)
                _register(repo, gate_verify_on_ci=policy)
                red = _GateStub(_green(head, checks={"passed": [], "failed": ["ci"], "pending": []}))
                spy = _RunnerSpy()
                res = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, rigor=rigor, pr_gate_fn=red,
                                               run_layer_a_fn=spy)
                self.assertEqual((red.calls, res["ci_required"]), (1, required),
                                 "a PR's actual base is always resolved from live metadata")
                self.assertEqual(res["status"], "fail" if required else "pass")
                self.assertEqual(spy.calls, 0 if required else 1, "a failing required CI skips local compute")
                local = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, rigor=rigor,
                                                 pr_gate_fn=red, run_layer_a_fn=spy)
                self.assertEqual((local["status"], local["receipt"]["ci_gate"]["status"]), ("pass", "skipped"))
                self.assertEqual(red.calls, 1, "local targets never query remote CI")

    def test_pending_ci_then_settled_ci_logs_a_fresh_receipt(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo, gate_verify_on_ci="always")
            gate = _GateStub(_green(head, checks={"passed": [], "failed": [], "pending": ["ci"]}))
            pending = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, pr_gate_fn=gate)
            self.assertEqual((pending["status"], pending["ok"]), ("pending", False))
            self.assertEqual(pending["receipt"]["local_layer_a"]["status"], "skipped")
            gate.result = _green(head)
            settled = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, pr_gate_fn=gate)
            self.assertEqual((settled["status"], settled["reused"]), ("pass", False))
            self.assertEqual([r["result"] for r in _receipt_rows()], ["pass", "pending"])

    def test_receipt_without_ci_is_upgraded_with_live_ci_without_rerunning(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            spy, gate = _RunnerSpy(), _GateStub(_green(head))
            std = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, run_layer_a_fn=spy, pr_gate_fn=gate)
            self.assertEqual((std["receipt"]["ci_gate"]["status"], gate.calls), ("skipped", 1))
            self.assertEqual(std["receipt"]["ci_gate"]["checks_passed"], 0, "a skipped CI pre-gate counts nothing")
            high = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, rigor="high", run_layer_a_fn=spy,
                                            pr_gate_fn=gate)
            self.assertEqual((high["status"], high["receipt"]["ci_gate"]["status"], spy.calls), ("pass", "pass", 1))
            self.assertNotEqual(high["decision_id"], std["decision_id"])
            self.assertEqual(len(_receipt_rows()), 2)

    def test_pr_head_sha_resolved_from_the_live_gate_and_mismatch_fails(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo, gate_verify_on_ci="always")
            res = run_deterministic_verify("acme/svc", TENANT, 7, pr_gate_fn=_GateStub(_green(head)))
            self.assertEqual((res["status"], res["head_sha"]), ("pass", head))
            other = run_deterministic_verify("acme/svc", TENANT, 7, head_sha="e" * 40,
                                             pr_gate_fn=_GateStub(_green(head)))
            self.assertEqual(other["status"], "fail")

    def test_harness_failures_fail_the_gate(self):
        from factonio.orchestrator import run_deterministic_verify

        overrides = {
            "layer_a": {"local_layer_a": {"status": "fail", "ran": True, "ok": False, "hooks_ok": False}},
            "formal": {"formal_spec": {"status": "fail", "in_sync": False, "checked": True, "hook_count": 1}},
            "gate_loosening": {"gate_loosening": {"checked": True, "loosened": True, "findings": ["loosened"]}},
        }
        for label, override in overrides.items():
            with self.subTest(label), isolated_hermes_home() as home:
                repo, _, head = _feature_repo(home)
                _register(repo)
                res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head,
                                               run_layer_a_fn=_RunnerSpy(override))
                self.assertEqual((res["status"], res["ok"]), ("fail", False))
                self.assertTrue(res["reasons"])
                self.assertEqual(_receipt_rows()[0]["result"], "fail")

    def test_receipt_and_result_are_barrier_safe(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            top = _holdout({"leaky_name_check.py": "print(open(__file__).read()); raise SystemExit(1)\n"})
            leak = {"public_errors": [f"hook printed {top}/leaky_name_check.py"]}
            res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head,
                                           run_layer_a_fn=_RunnerSpy(leak))
            self.assertEqual(res["status"], "fail")
            self.assertNotIn("scenario_symptom_errors", res)
            self.assertEqual(res["receipt"]["scenarios"], [{"name": "scenario-01", "executable": False}])
            for blob in (json.dumps(res), json.dumps(_receipt_rows()[0]["evidence"])):
                self.assertNotIn("leaky_name_check", blob)
                self.assertNotIn("holdout", blob)

    def test_invalid_inputs_raise_before_anything_runs(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            for kwargs in ({"gate_verify_on_ci": "sometimes"}, {"gate_verify_on_ci": ""}, {"rigor": "extreme"}):
                with self.subTest(**kwargs), self.assertRaises(ValueError):
                    run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, **kwargs)
            with self.assertRaises(ValueError):
                run_deterministic_verify("acme/svc", TENANT, 7, branch="feat", head_sha=head)
            self.assertEqual(_receipt_rows(), [])


class TestSpawnGate(unittest.TestCase):
    def test_fail_and_pending_spawn_zero_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo, gate_verify_on_ci="always")
            for checks, status in (({"passed": [], "failed": ["ci"], "pending": []}, "fail"),
                                   ({"passed": [], "failed": [], "pending": ["ci"]}, "pending")):
                with self.subTest(status):
                    res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head,
                                                  pr_gate_fn=_GateStub(_green(head, checks=checks)))
                    self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]),
                                     (False, "deterministic_gate", status))
                    self.assertEqual(res["spawned_cards"], [])
                    self.assertIsNone(res["verify_diff_task_id"])
                    self.assertEqual(res["phase_3a_receipt"]["status"], status)
                    self.assertTrue(res["phase_3a_reasons"])
                    self.assertEqual(_task_count(), 0)
            self.assertEqual(_trail_rows("spawn_verify", TENANT), [])

    def test_high_rigor_panel_is_gated_too(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            red = _GateStub(_green(head, checks={"passed": [], "failed": ["ci"], "pending": []}))
            res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor="high", panel_models=TWO_VENDORS,
                                          pr_gate_fn=red)
            self.assertEqual((res["ok"], res["phase_3a_status"], _task_count()), (False, "fail", 0))
            ok = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor="high", panel_models=TWO_VENDORS,
                                         pr_gate_fn=_GateStub(_green(head)))
            self.assertTrue(ok["ok"], ok)
            self.assertEqual(len(ok["spawned_cards"]), 4)
            for lane in ok["panel"]["lanes"]:
                for key in ("verify_diff_task_id", "verify_blackbox_task_id"):
                    self.assertIn("## Phase 3a Deterministic Gate Receipt", _get_task(lane[key]).body)

    def test_layer_a_failure_blocks_with_actionable_public_errors(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            bad = {"local_layer_a": {"status": "fail", "ran": True, "ok": False, "hooks_ok": False},
                   "public_errors": ["Required hook 'arch' failed"]}
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head,
                                          run_layer_a_fn=_RunnerSpy(bad))
            self.assertEqual((res["ok"], res["blocked_by"], _task_count()), (False, "deterministic_gate", 0))
            self.assertEqual(res["public_errors"], ["Required hook 'arch' failed"])

    def test_deterministic_only_logs_a_receipt_without_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head, deterministic_only=True)
            self.assertEqual((res["ok"], res["status"], res["deterministic_only"]), (True, "pass", True))
            self.assertEqual((res["spawned_cards"], _task_count()), ([], 0))
            self.assertEqual(res["phase_3a_decision_id"], _receipt_rows()[0]["id"])

    def test_pass_stamps_receipt_on_both_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head)
            self.assertTrue(res["ok"], res)
            did = res["phase_3a_decision_id"]
            diff = _get_task(res["verify_diff_task_id"]).body
            bb = _get_task(res["verify_blackbox_task_id"]).body
            for body in (diff, bb):
                self.assertIn("## Phase 3a Deterministic Gate Receipt", body)
                self.assertIn(f"`{did}`", body)
                self.assertIn(f"pinned to head `{head}`", body)
            self.assertIn("### Phase 3a Deterministic Gate (Passed — Do Not Re-Run)", diff)
            self.assertIn("Do NOT re-run unit tests, `ruff`, `mypy`", diff)
            stamp = diff[diff.index("## Phase 3a Deterministic Gate Receipt"):]
            self.assertNotIn(".factonio", stamp)
            self.assertNotIn("holdout", stamp)
            self.assertIn("### Phase 3a Deterministic Gate (Passed — Layer B Only)", bb)
            self.assertIn("Execute ONLY Layer B", bb)
            self.assertNotIn("--run-hooks", bb, "Phase 3a already proved the hooks on this head")
            row = _trail_rows("spawn_verify", TENANT)[0]
            self.assertEqual(row["evidence"]["phase_3a_decision_id"], did)
            self.assertEqual(row["evidence"]["phase_3a"]["status"], "pass")
            self.assertEqual(sorted(res["spawned_cards"]), sorted([res["verify_diff_task_id"],
                                                                   res["verify_blackbox_task_id"]]))

    def test_earned_fast_path_skips_blackbox_automatically(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head, has_ui=False)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["verification_mode"]["diff_mode"], "fast_path")
            self.assertEqual((res["blackbox_mode"], res["verify_blackbox_task_id"]), ("layer_a_deterministic", None))
            self.assertEqual(res["spawned_cards"], [res["verify_diff_task_id"]])
            self.assertEqual(_task_count(), 1)
            unknown_ui = spawn_verification_pair("acme/svc", TENANT + "-ui", branch="feat", head_sha=head)
            self.assertEqual(unknown_ui["blackbox_mode"], "layer_a_and_b", "unknown has_ui never earns the fast path")

    def test_caller_fast_path_still_wins(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head, has_ui=False,
                                          fast_path={"enabled": False})
            self.assertEqual((res["verification_mode"]["diff_mode"], res["blackbox_mode"]), ("full", "layer_a_and_b"))

    def test_unharnessed_pass_stamps_only_what_was_proven(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register(repo)
            _holdout({"check.py": "pass\n"})
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head)
            self.assertTrue(res["ok"], res)
            diff = _get_task(res["verify_diff_task_id"]).body
            bb = _get_task(res["verify_blackbox_task_id"]).body
            self.assertIn("No verification harness: Phase 3a proved no tests", diff)
            self.assertNotIn("Do Not Re-Run", diff)
            self.assertIn("Nothing deterministic was proven locally; run Layer A and Layer B as usual.", bb)
            self.assertNotIn("script", bb.split("## Phase 3a Deterministic Gate Receipt")[1])
            self.assertIn(f"`phase_3a_receipt: {res['phase_3a_decision_id']}`", bb)

    def test_removed_harness_spawns_zero_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        for removed in _REMOVALS:
            with self.subTest(removed=removed), isolated_hermes_home() as home:
                repo, head = _harness_removal_repo(home, *removed)
                _register(repo)
                res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head)
                self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]),
                                 (False, "deterministic_gate", "fail"))
                self.assertEqual((res["spawned_cards"], _task_count()), ([], 0))
                self.assertTrue(any("removed" in e for e in res["public_errors"]), res["public_errors"])
                self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"])

    def test_never_harnessed_repo_still_spawns(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head)
            self.assertTrue(res["ok"], res)
            self.assertEqual(len(res["spawned_cards"]), 2)

    def test_unavailable_commit_on_an_unharnessed_repo_spawns_zero_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha="f" * 40,
                                          pr_gate_fn=_GateStub(_green("f" * 40)))
            self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]),
                             (False, "deterministic_gate", "fail"))
            self.assertEqual((res["spawned_cards"], _task_count()), ([], 0))
            self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"])

    def test_unpinned_mock_checkout_is_skipped_without_receipt(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            plain = home / "dev" / "svc"
            plain.mkdir(parents=True)
            _register(plain)
            res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=SHA, pr_gate_fn=_GateStub(_green(SHA)))
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["phase_3a_status"], "pass")
            self.assertNotIn("Do Not Re-Run", _get_task(res["verify_diff_task_id"]).body)


class TestStackedPrBase(unittest.TestCase):
    """A PR is judged against its own live base branch, never the repository default, under every CI policy."""

    def test_stacked_pr_deleting_its_base_harness_fails_closed_under_every_policy(self):
        from factonio.orchestrator import spawn_verification_pair

        for policy, rigor in (("never", "standard"), ("auto", "standard"), ("always", "standard")):
            with self.subTest(policy=policy), isolated_hermes_home() as home:
                repo, head = _stacked_removal_repo(home)
                _register(repo, gate_verify_on_ci=policy)
                gate = _GateStub(_green(head, base_branch="stack-base"))
                res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor=rigor, pr_gate_fn=gate)
                self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]),
                                 (False, "deterministic_gate", "fail"))
                receipt = res["phase_3a_receipt"]
                self.assertEqual((receipt["gate_loosening"]["checked"], receipt["gate_loosening"]["loosened"]),
                                 (True, True))
                self.assertEqual((receipt["base_branch"], receipt["base_ref"]), ("stack-base", "origin/stack-base"))
                self.assertEqual((res["spawned_cards"], _task_count(), gate.calls), ([], 0, 1))
                self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"])

    def test_same_head_against_the_older_default_branch_passes(self):
        """Sensitivity control: only the actual base makes the deletion visible."""
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, head = _stacked_removal_repo(home)
            _register(repo, gate_verify_on_ci="never")
            res = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head,
                                           pr_gate_fn=_GateStub(_green(head, base_branch="main")))
            self.assertEqual((res["status"], res["base_branch"]), ("pass", "main"))
            self.assertFalse(res["receipt"]["gate_loosening"]["loosened"])

    def test_unresolvable_pr_base_fails_closed_with_zero_cards(self):
        from factonio.orchestrator import spawn_verification_pair

        def boom(full_repo: str, pr: int, **kw: Any) -> dict[str, Any]:
            raise RuntimeError("gh unavailable")

        for policy in ("never", "auto", "always"):
            with isolated_hermes_home() as home:
                repo, head = _stacked_removal_repo(home)
                _register(repo, gate_verify_on_ci=policy)
                gates = {
                    "query failed": _GateStub({"ok": False, "error": "gh failed"}),
                    "query raised": boom,
                    "missing base": _GateStub(_green(head, base_branch=None)),
                    "empty base": _GateStub(_green(head, base_branch="")),
                    "padded base": _GateStub(_green(head, base_branch=" stack-base")),
                    "non-string base": _GateStub(_green(head, base_branch=["stack-base"])),
                }
                for label, gate in gates.items():
                    with self.subTest(policy=policy, gate=label):
                        spy = _RunnerSpy()
                        res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, pr_gate_fn=gate,
                                                      run_layer_a_fn=spy)
                        self.assertEqual((res["ok"], res["blocked_by"]), (False, "deterministic_gate"))
                        self.assertEqual((res["spawned_cards"], _task_count(), spy.calls), ([], 0, 0))
                        if policy != "always":  # a required CI pre-gate on a failed query already fails first
                            self.assertEqual(res["phase_3a_status"], "fail")
                            self.assertTrue(any("base_unresolved" in e for e in res["public_errors"]),
                                            res["public_errors"])
                        self.assertNotEqual(res["phase_3a_status"], "pass")

    def test_unpinned_pr_with_unresolvable_base_fails_closed(self):
        from factonio.orchestrator import run_deterministic_verify

        with isolated_hermes_home() as home:
            repo, head = _stacked_removal_repo(home)
            _register(repo, gate_verify_on_ci="never")
            spy = _RunnerSpy()
            res = run_deterministic_verify("acme/svc", TENANT, 7, run_layer_a_fn=spy,
                                           pr_gate_fn=_GateStub(_green(head, base_branch=None)))
            self.assertEqual((res["status"], res["ok"], spy.calls), ("fail", False, 0))
            self.assertTrue(any("base_unresolved" in e for e in res["public_errors"]), res)

    def test_retargeted_pr_never_reuses_a_receipt_from_another_base(self):
        from factonio.orchestrator import run_deterministic_verify, spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, head = _stacked_removal_repo(home)
            _register(repo, gate_verify_on_ci="never")
            spy, gate = _RunnerSpy(), _GateStub(_green(head, base_branch="main"))
            first = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, run_layer_a_fn=spy, pr_gate_fn=gate)
            self.assertEqual((first["status"], first["receipt"]["base_branch"]), ("pass", "main"))
            again = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, run_layer_a_fn=spy, pr_gate_fn=gate)
            self.assertEqual((again["reused"], again["decision_id"], spy.calls), (True, first["decision_id"], 1))
            gate.result = _green(head, base_branch="stack-base")
            res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, run_layer_a_fn=spy, pr_gate_fn=gate)
            self.assertFalse(res["reused"])
            self.assertEqual((res["ok"], res["phase_3a_status"], spy.calls), (False, "fail", 2))
            self.assertEqual(res["phase_3a_receipt"]["base_branch"], "stack-base")
            self.assertTrue(res["phase_3a_receipt"]["gate_loosening"]["loosened"])
            self.assertEqual((res["spawned_cards"], _task_count()), ([], 0))

    def test_a_pr_receipt_without_a_base_branch_is_never_reused(self):
        from factonio.formal_verification import build_deterministic_verify_evidence, evaluate_ci_pre_gate
        from factonio.orchestrator import run_deterministic_verify
        from factonio.trail import log_decision
        from factonio.vocabulary import DETERMINISTIC_VERIFY_DECISION

        with isolated_hermes_home() as home:
            repo, head = _stacked_removal_repo(home)
            _register(repo, gate_verify_on_ci="never")
            ci = evaluate_ci_pre_gate(policy="never", rigor="standard", target_mode="pr")
            legacy = build_deterministic_verify_evidence(target_mode="pr", repo="acme/svc", head_sha=head, ci_gate=ci,
                                                         pr_number=7, base_ref="origin/main",
                                                         local_layer_a={"status": "skipped", "ok": True,
                                                                        "scripts_ok": True, "repo_clean": True},
                                                         gate_loosening={"checked": True, "loosened": False})
            self.assertEqual((legacy["status"], legacy["base_branch"]), ("pass", None))
            log_decision(DETERMINISTIC_VERIFY_DECISION, tenant=TENANT, repo_slug="acme/svc", phase="verify",
                         card_id="", actor="test", evidence=legacy, result="pass", why="legacy receipt")
            spy = _RunnerSpy()
            res = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=head, run_layer_a_fn=spy,
                                           pr_gate_fn=_GateStub(_green(head, base_branch="stack-base")))
            self.assertEqual((res["reused"], res["status"], spy.calls), (False, "fail", 1))


class TestUnavailableGitBaseRef(unittest.TestCase):
    """A comparison base that cannot be resolved in Git fails closed before any harness-presence branch."""

    def _assert_blocked(self, res: dict[str, Any], ref: str) -> None:
        self.assertEqual((res["ok"], res["blocked_by"], res["phase_3a_status"]), (False, "deterministic_gate", "fail"))
        layer_a = res["phase_3a_receipt"]["local_layer_a"]
        self.assertEqual((layer_a["status"], layer_a["ok"]), ("fail", False))
        self.assertTrue(any("base_unresolved" in e and ref in e for e in res["public_errors"]), res["public_errors"])
        self.assertEqual((res["spawned_cards"], _task_count()), ([], 0))
        self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"], "no passing receipt is persisted")

    def test_pr_whose_base_remote_ref_is_missing_fails_closed_under_every_policy(self):
        from factonio.orchestrator import spawn_verification_pair

        for policy, rigor in (("never", "standard"), ("auto", "standard"), ("always", "standard")):
            with self.subTest(policy=policy), isolated_hermes_home() as home:
                repo, head = _stacked_removal_repo(home)
                _git(repo, "update-ref", "-d", "refs/remotes/origin/stack-base")
                _register(repo, gate_verify_on_ci=policy)
                spy = _RunnerSpy()
                gate = _GateStub(_green(head, base_branch="stack-base"))
                res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor=rigor, pr_gate_fn=gate,
                                              run_layer_a_fn=spy)
                self.assertEqual(spy.calls, 1)
                self._assert_blocked(res, "origin/stack-base")
                again = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor=rigor, pr_gate_fn=gate)
                self.assertEqual((again["ok"], again["spawned_cards"], _task_count()), (False, [], 0))

    def test_local_missing_base_branch_fails_closed_harnessed_or_not(self):
        from factonio.orchestrator import spawn_verification_pair

        for label in ("harness deleted", "never harnessed"):
            with self.subTest(head=label), isolated_hermes_home() as home:
                if label == "harness deleted":
                    repo, head = _harness_removal_repo(home, "verify.md", "harness.json")
                else:
                    repo, _, head = _feature_repo(home, harness=False)
                _register(repo)
                res = spawn_verification_pair("acme/svc", TENANT, branch="feat", base_branch="missing-local-base",
                                              head_sha=head)
                self._assert_blocked(res, "refs/heads/missing-local-base")

    def test_cli_verify_with_missing_local_base_exits_non_zero_with_zero_cards(self):
        run = _cli()
        with isolated_hermes_home() as home, _offline():
            repo, head = _harness_removal_repo(home, "verify.md", "harness.json")
            _register(repo)
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, "--branch", "feat",
                               "--base-branch", "missing-local-base", "--head-sha", head, "--json")
            payload = json.loads(out)
            self.assertNotEqual(code, 0)
            self.assertEqual((payload["phase_3a_status"], payload["spawned_cards"], _task_count()), ("fail", [], 0))
            self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"])

    def test_runner_without_a_base_ref_fails_closed_in_a_git_checkout(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            res = run_phase_3a_local(str(repo), head_sha=head, base_ref=None)
            self.assertEqual((res["local_layer_a"]["status"], res["local_layer_a"]["ok"]), ("fail", False))
            self.assertTrue(any("base_unresolved" in e for e in res["public_errors"]), res["public_errors"])

    def test_resolvable_never_harnessed_repository_still_skips_and_spawns(self):
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register(repo)
            res = spawn_verification_pair("acme/svc", TENANT, branch="feat", base_branch="main", head_sha=head)
            self.assertEqual((res["ok"], res["phase_3a_status"]), (True, "pass"))
            self.assertEqual((len(res["spawned_cards"]), _task_count()), (2, 2))
            rows = _receipt_rows()
            self.assertEqual([r["result"] for r in rows], ["pass"])
            receipt = rows[0]["evidence"]
            self.assertEqual(receipt["local_layer_a"]["status"], "skipped")
            self.assertEqual(receipt["gate_loosening"], {"checked": True, "loosened": False, "findings": []})


_UNIT_LAYOUT = {"api/check_api.py": "print('api')\n", "web/check_web.py": "print('web')\n",
                "web/check_web_two.py": "print('web 2')\n"}


def _bb_holdout_line(body: str) -> str:
    return next(line for line in body.splitlines() if line.startswith("- Hidden holdout directory:"))


class TestUnitScopedPhase3a(unittest.TestCase):
    """`holdout/<unit-slug>/` through `run_phase_3a_local`, unit-scoped receipts and Behavior Check card scoping."""

    def test_local_runner_scopes_the_inventory_to_the_unit(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            top = _holdout({**_UNIT_LAYOUT, "web/check_web_fail.py": "raise SystemExit(5)\n"})
            kw = {"head_sha": head, "base_ref": "refs/heads/main", "holdout_dir": top}
            res = run_phase_3a_local(str(repo), unit="api", **kw)
            self.assertEqual(res["local_layer_a"]["status"], "pass", res)
            self.assertEqual(res["scenarios"], [{"name": "scenario-01", "executable": False}])
            missing = run_phase_3a_local(str(repo), unit="cli", **kw)
            self.assertEqual((missing["local_layer_a"]["status"], missing["scenarios"], missing["public_errors"]),
                             ("pass", None, []))
            for blob in (json.dumps(res), json.dumps(missing)):
                for leak in (str(top), "check_web", "holdout"):
                    self.assertNotIn(leak, blob)
            everything = run_phase_3a_local(str(repo), **kw)
            self.assertEqual((everything["local_layer_a"]["status"], len(everything["scenarios"])), ("pass", 4))
            unpinned = run_phase_3a_local(str(repo), unit="cli", base_ref="refs/heads/main", holdout_dir=top)
            self.assertEqual((unpinned["local_layer_a"]["status"], unpinned["scenarios"]), ("fail", None))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root bypasses mode-000 permissions")
    def test_local_runner_leaves_unreadable_top_level_entries_unclassified(self):
        from factonio.harness import run_phase_3a_local

        for locked_rel in ("web", "__pycache__", "notes_secret.md"):
            with self.subTest(locked=locked_rel), isolated_hermes_home() as home:
                repo, _, head = _feature_repo(home)
                marker = home / "ran.txt"
                top = _holdout({"api/check_api.py": f"open({str(marker)!r}, 'w').write('x')\n",
                                "web/check_web_secret.py": "print('web')\n", "__pycache__/x_secret.pyc": "x",
                                "notes_secret.md": "x"})
                locked = top / locked_rel
                locked.chmod(0)
                try:
                    res = run_phase_3a_local(str(repo), unit="api", head_sha=head, base_ref="refs/heads/main",
                                             holdout_dir=top)
                finally:
                    locked.chmod(0o755)
                self.assertEqual((res["local_layer_a"]["status"], res["scenarios"], res["public_errors"]),
                                 ("pass", None, []))
                self.assertFalse(marker.exists(), "no hidden scenario ever runs")
                for leak in (str(top), "secret", "web", "notes", "holdout"):
                    self.assertNotIn(leak, json.dumps(res))

    def test_local_runner_validates_unit_before_any_repo_or_disk_access(self):
        from factonio.harness import run_phase_3a_local

        with isolated_hermes_home() as home:
            for bad in ("../api", "a/b", "", "holdout-a", 7, False):
                with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^unit "):
                    run_phase_3a_local(str(home / "no-such-repo"), head_sha="x", holdout_dir=home / "nope", unit=bad)

    def test_receipts_are_reused_only_for_the_same_unit(self):
        from factonio.orchestrator import run_deterministic_verify
        from factonio.trail import find_deterministic_verify_receipt

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            _holdout(_UNIT_LAYOUT)
            spy = _RunnerSpy()

            def run(unit: Optional[str]) -> dict[str, Any]:
                return run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy,
                                                unit=unit)

            api = run("api")
            self.assertEqual((api["status"], api["unit"], api["reused"], spy.calls), ("pass", "api", False, 1))
            self.assertEqual((api["receipt"]["unit"], len(api["receipt"]["scenarios"])), ("api", 1))
            self.assertEqual((run("api")["reused"], spy.calls), (True, 1))
            web = run("web")
            self.assertEqual((web["reused"], web["unit"], len(web["receipt"]["scenarios"]), spy.calls),
                             (False, "web", 2, 2))
            unscoped = run(None)
            self.assertEqual((unscoped["reused"], spy.calls), (False, 3))
            self.assertNotIn("unit", unscoped)
            self.assertIsNone(unscoped["receipt"]["unit"])
            self.assertEqual(len(unscoped["receipt"]["scenarios"]), 3)
            self.assertEqual((run(None)["reused"], run("api")["reused"], run("web")["reused"], spy.calls),
                             (True, True, True, 3))
            self.assertEqual({r["evidence"]["unit"] for r in _receipt_rows()}, {"api", "web", None})
            self.assertIn("(unit api)", next(r["why"] for r in _receipt_rows() if r["evidence"]["unit"] == "api"))
            look = {"tenant": TENANT, "repo_slug": "acme/svc", "target_mode": "local", "head_sha": head,
                    "branch": "feat"}
            for unit, decision in (("api", api["decision_id"]), ("web", web["decision_id"]),
                                   (None, unscoped["decision_id"])):
                self.assertEqual(find_deterministic_verify_receipt(**look, unit=unit)["id"], decision)
            self.assertIsNone(find_deterministic_verify_receipt(**look, unit="cli"))
            with self.assertRaises(ValueError):
                find_deterministic_verify_receipt(**look, unit="../api")

    def test_unit_scoped_receipt_is_never_reused_for_another_unit_or_unscoped(self):
        from factonio.orchestrator import run_deterministic_verify
        from factonio.trail import find_deterministic_verify_receipt

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            _holdout(_UNIT_LAYOUT)
            spy = _RunnerSpy()
            run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy, unit="api")
            look = {"tenant": TENANT, "repo_slug": "acme/svc", "target_mode": "local", "head_sha": head,
                    "branch": "feat"}
            self.assertIsNone(find_deterministic_verify_receipt(**look))
            self.assertIsNone(find_deterministic_verify_receipt(**look, unit="web"))
            missing = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy,
                                               unit="cli")
            self.assertEqual((missing["status"], missing["ok"], missing["unit"], spy.calls), ("pass", True, "cli", 2))
            self.assertIsNone(missing["receipt"]["scenarios"], "an unresolvable unit scope stays unclassified")
            with self.assertRaises(ValueError):
                run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=spy,
                                         unit="API/x")
            self.assertEqual((spy.calls, len(_receipt_rows())), (2, 2))

    def test_behavior_check_cards_point_at_the_unit_directory(self):
        from factonio.config import holdout_dir_path
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            _holdout(_UNIT_LAYOUT)
            root = holdout_dir_path(TENANT)
            for unit, expected in (("api", root / "api"), ("cli", root), (None, root)):
                with self.subTest(unit=unit):
                    res = spawn_verification_pair("acme/svc", TENANT, branch="feat", head_sha=head,
                                                  unit=unit, has_ui=True)
                    self.assertTrue(res["ok"], res)
                    bb = _get_task(res["verify_blackbox_task_id"]).body
                    self.assertEqual(_bb_holdout_line(bb), f"- Hidden holdout directory: `{expected}`")
                    diff = _get_task(res["verify_diff_task_id"]).body
                    self.assertNotIn("Hidden holdout directory", diff)
                    self.assertNotIn(str(root), diff)

    def test_panel_and_pr_behavior_cards_are_scoped_too(self):
        from factonio.config import holdout_dir_path
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            _holdout(_UNIT_LAYOUT)
            res = spawn_verification_pair("acme/svc", TENANT, 7, head_sha=head, rigor="high", panel_models=TWO_VENDORS,
                                          pr_gate_fn=_GateStub(_green(head)), unit="web")
            self.assertTrue(res["ok"], res)
            self.assertEqual((res["unit"], res["phase_3a"]["unit"], len(res["spawned_cards"])), ("web", "web", 4))
            for lane in res["panel"]["lanes"]:
                bb = _get_task(lane["verify_blackbox_task_id"]).body
                self.assertEqual(_bb_holdout_line(bb), f"- Hidden holdout directory: `{holdout_dir_path(TENANT) / 'web'}`")
                diff = _get_task(lane["verify_diff_task_id"]).body
                self.assertNotIn("Hidden holdout directory", diff)
                self.assertNotIn(str(holdout_dir_path(TENANT)), diff)

    def test_cli_verify_and_spawn_tool_forward_unit(self):
        run = _cli()
        tools = _tools()
        with isolated_hermes_home() as home, _offline():
            repo, _, head = _feature_repo(home)
            _register(repo)
            _holdout(_UNIT_LAYOUT)
            base = ("verify", "acme/svc", "--tenant", TENANT, "--branch", "feat", "--head-sha", head,
                    "--deterministic-only")
            code, out, _ = run(*base, "--unit", "api", "--json")
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual((payload["unit"], payload["receipt"]["unit"]), ("api", "api"))
            code, out, _ = run(*base, "--unit", "api")
            self.assertEqual(code, 0)
            self.assertIn("  unit: api", out)
            code, out, _ = run(*base, "--unit", "cli", "--json")
            self.assertEqual((code, json.loads(out)["receipt"]["scenarios"]), (0, None))
            code, out, _ = run(*base, "--unit", "../api", "--json")
            self.assertEqual(code, 1)
            self.assertIn("unit", json.loads(out)["error"])
            spawn = tools["factonio_spawn_verify"]["handler"]
            res = json.loads(spawn({"repo": "acme/svc", "tenant": TENANT, "branch": "feat", "head_sha": head,
                                    "deterministic_only": True, "unit": "web"}))
            self.assertEqual((res["status"], res["unit"], len(res["receipt"]["scenarios"])), ("pass", "web", 2))
            schema = tools["factonio_bootstrap_verify"]["schema"]["parameters"]["properties"]
            self.assertEqual(schema["unit"]["type"], "string")

    def test_define_card_instructs_unit_subdirectories(self):
        from factonio.orchestrator import _build_define_card

        ctx = {"full_repo": "acme/svc", "repo_path": "/r", "tenant": TENANT, "issue_line": "", "escape_line": "",
               "request": "x", "mode_section": "", "escaped_from": None, "escape_prefix": "", "short_title": "x"}
        _, body = _build_define_card(ctx, kind="feature", spec_path=Path("/s/spec.md"), holdout_dir=Path("/h/holdout"),
                                     report_path=None, acceptance_path=Path("/s/acceptance.md"))
        self.assertIn("A multi-unit Task DAG (>1 unit) puts each unit's scenarios in `/h/holdout/<unit-slug>/`", body)
        self.assertIn("`units[].slug`) so Behavior Check scopes to that unit", body)
        self.assertIn("Hidden scenarios are prose `.md` files only, never executable scripts", body)
        self.assertNotIn("prefers executable", body)


class TestSurfaces(unittest.TestCase):
    def test_tool_schemas(self):
        tools = _tools()
        verify = tools["factonio_spawn_verify"]["schema"]["parameters"]["properties"]
        self.assertEqual(verify["deterministic_only"]["type"], "boolean")
        self.assertEqual(verify["gate_verify_on_ci"]["enum"], ["auto", "always", "never"])
        add = tools["factonio_add_repo"]["schema"]["parameters"]["properties"]
        self.assertEqual(add["gate_verify_on_ci"]["enum"], ["auto", "always", "never"])
        update = tools["factonio_update_repo"]["schema"]["parameters"]["properties"]
        self.assertEqual(update["gate_verify_on_ci"]["enum"], ["auto", "always", "never", "inherit"])
        self.assertNotIn("skip_phase_3a", verify)

    def test_add_update_status_tools(self):
        from factonio.config import get_repo

        tools = _tools()
        with isolated_hermes_home() as home, _offline():
            repo, _, head = _feature_repo(home)
            add = tools["factonio_add_repo"]["handler"]
            json.loads(add({"repo": "acme/svc", "local_path": str(repo), "clone": False, "gate_verify_on_ci": "always"}))
            self.assertEqual(get_repo("acme/svc")["gate_verify_on_ci"], "always")
            upd = tools["factonio_update_repo"]["handler"]
            json.loads(upd({"repo": "acme/svc", "gate_verify_on_ci": "never"}))
            self.assertEqual(get_repo("acme/svc")["gate_verify_on_ci"], "never")
            json.loads(upd({"repo": "acme/svc", "gate_verify_on_ci": "inherit"}))
            self.assertNotIn("gate_verify_on_ci", get_repo("acme/svc"))
            bad = json.loads(upd({"repo": "acme/svc", "gate_verify_on_ci": ""}))
            self.assertIn("error", bad)
            status = json.loads(tools["factonio_status"]["handler"]({}))
            self.assertEqual(status["settings_gate_verify_on_ci"], "auto")
            spawn = tools["factonio_spawn_verify"]["handler"]
            res = json.loads(spawn({"repo": "acme/svc", "tenant": TENANT, "branch": "feat", "head_sha": head,
                                    "deterministic_only": True}))
            self.assertEqual((res["status"], res["spawned_cards"]), ("pass", []))
            rejected = json.loads(spawn({"repo": "acme/svc", "tenant": TENANT, "branch": "feat", "head_sha": head,
                                         "deterministic_only": "yes"}))
            self.assertIn("error", rejected)

    def test_cli_add_update_list_status_verify(self):
        from factonio.config import get_repo

        run = _cli()
        with isolated_hermes_home() as home, _offline():
            repo, base, head = _feature_repo(home)
            code, _, _ = run("add", "acme/svc", "--path", str(repo), "--no-clone", "--gate-verify-on-ci", "never")
            self.assertEqual(code, 0)
            self.assertEqual(get_repo("acme/svc")["gate_verify_on_ci"], "never")
            code, out, _ = run("update", "acme/svc", "--gate-verify-on-ci", "always")
            self.assertEqual((code, get_repo("acme/svc")["gate_verify_on_ci"]), (0, "always"))
            self.assertIn("CI pre-gate: always", out)
            code, out, _ = run("list")
            self.assertIn("ci_pre_gate=always", out)
            code, out, _ = run("status", "--json")
            self.assertEqual(json.loads(out)["settings_gate_verify_on_ci"], "auto")
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, "--branch", "feat", "--head-sha", head,
                               "--deterministic-only", "--json")
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual((payload["status"], payload["spawned_cards"]), ("pass", []))
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, "--branch", "feat", "--head-sha", base,
                               "--deterministic-only")
            self.assertEqual(code, 1)
            self.assertIn("Phase 3a: fail", out)
            self.assertIn("head_drift", out)
            code, _, err = run("update", "acme/svc", "--gate-verify-on-ci", "sometimes")
            self.assertNotEqual(code, 0)

    def test_cli_list_resolves_the_effective_ci_pre_gate_fail_closed(self):
        from factonio.config import save_settings

        run = _cli()
        with isolated_hermes_home() as home, _offline():
            repo, _, _ = _feature_repo(home)
            self.assertEqual(run("add", "acme/svc", "--path", str(repo), "--no-clone")[0], 0)
            code, out, _ = run("list")
            self.assertEqual(code, 0)
            self.assertIn("ci_pre_gate=auto", out)
            code, out, _ = run("list", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["repos"]["acme-svc"]["effective_gate_verify_on_ci"], "auto")
            save_settings({"default_gate_verify_on_ci": "never"})
            self.assertIn("ci_pre_gate=never", run("list")[1])
            for bad in (None, "", "strict"):
                with self.subTest(default=bad):
                    save_settings({"default_gate_verify_on_ci": bad})
                    code, out, err = run("list")
                    self.assertEqual(code, 1)
                    self.assertIn("default_gate_verify_on_ci", err)
                    self.assertNotIn("ci_pre_gate=", out)
                    code, out, _ = run("list", "--json")
                    payload = json.loads(out)
                    self.assertEqual((code, payload["ok"]), (1, False))
                    self.assertIsNone(payload["repos"]["acme-svc"]["effective_gate_verify_on_ci"])
                    self.assertTrue(any("default_gate_verify_on_ci" in e for e in payload["errors"]))

    def test_cli_verify_ui_flags_drive_the_earned_fast_path(self):
        run = _cli()
        with isolated_hermes_home() as home, _offline():
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register(repo)
            target = ("--branch", "feat", "--head-sha", head, "--json")
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, *target, "--deterministic-only")
            self.assertEqual(code, 0, out)
            receipt_id = json.loads(out)["decision_id"]
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, *target, "--no-ui")
            self.assertEqual(code, 0, out)
            fast = json.loads(out)
            self.assertEqual((fast["phase_3a_decision_id"], fast["phase_3a"]["reused"]), (receipt_id, True))
            self.assertEqual((fast["verification_mode"]["diff_mode"], fast["blackbox_mode"]),
                             ("fast_path", "layer_a_deterministic"))
            self.assertEqual((fast["spawned_cards"], _task_count()), ([fast["verify_diff_task_id"]], 1))
            for flags in (("--has-ui",), ()):
                with self.subTest(flags=flags):
                    before = _task_count()
                    code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, *target, *flags)
                    full = json.loads(out)
                    self.assertEqual((code, full["phase_3a_decision_id"]), (0, receipt_id))
                    self.assertEqual((full["verification_mode"]["diff_mode"], full["blackbox_mode"]),
                                     ("full", "layer_a_and_b"))
                    self.assertEqual((len(full["spawned_cards"]), _task_count() - before), (2, 2))
            code, out, _ = run("verify", "acme/svc", "--tenant", TENANT, "--branch", "feat", "--head-sha", head,
                               "--no-ui")
            self.assertEqual(code, 0, out)
            self.assertIn("Verification: diff_mode=fast_path blackbox_mode=layer_a_deterministic", out)
            code, _, err = run("verify", "acme/svc", "--tenant", TENANT, *target, "--no-ui", "--has-ui")
            self.assertEqual(code, 2)
            self.assertIn("not allowed with", err)

    def test_no_new_top_level_tool(self):
        manifest = (PLUGIN_ROOT / "plugin.yaml").read_text(encoding="utf-8")
        self.assertNotIn("factonio_verify", manifest.replace("factonio_verify_", "").replace("factonio_spawn_verify", ""))


if __name__ == "__main__":
    unittest.main()
