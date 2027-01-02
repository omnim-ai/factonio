"""Hooks that declare ``resource`` run through the host's one slot queue, whichever path starts them. Every run here is
its own process, and every suite is a real command that records its start and end and holds until told to finish."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import BIND_FILTER, PLUGIN_ROOT, isolated_hermes_home, record_start
from tests._harness_fixtures import _commit_all, _git, _make_repo, approval_stub, fake_env_runner, harness_cli
from tests.test_define_executable_tests import _task

from factonio.foundation.ports import EnvRunnerError
from factonio.harness import bootstrap_verify_harness, run_harness_hooks, run_mechanical_verify_local
from factonio.harness import runtime as hr
from factonio.harness.resource_queue import ResourceRequest
from factonio.harness.runtime_parts import hook_slots as hsl
from factonio.harness.runtime_parts import managed_job as mj
from factonio.harness.runtime_parts import resource_slots as rs
from factonio.harness.runtime_parts.host_lock import calling_hook_env, held_lock_env, host_hook_lock, host_lock_dir

WAIT_S = 60.0
# argv: marks directory, name, exit code. Names itself <branch>-<name> after the checkout's `who.txt`. Each execution n
# writes <id>.<n>.start (its slot variables), waits for <id>.release and writes <id>.<n>.end.
SUITE = """import json, os, pathlib, sys, time
marks = pathlib.Path(sys.argv[1])
me = pathlib.Path("who.txt").read_text().strip() + "-" + sys.argv[2]
n = len(list(marks.glob(me + ".*.start"))) + 1
def mark(kind):
    part = marks / f"{me}.{n}.part"
    part.write_text(json.dumps({"at": time.monotonic(), "pid": os.getpid(),
                                "env": {k: v for k, v in os.environ.items() if k.startswith("FACTONIO_RESOURCE")}}))
    part.rename(marks / f"{me}.{n}.{kind}")
mark("start")
deadline = time.monotonic() + 120
while not (marks / (me + ".release")).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
mark("end")
sys.exit(int(sys.argv[3]))
"""
# argv: mode, checkout, head commit, output path. Every progress event is appended to <output>.events as it happens.
RUN = """import json, os, sys
from unittest import mock
from factonio.harness import check_harness, run_harness_hooks, run_mechanical_verify_local
mode, repo, head, out = sys.argv[1:]
def progress(event):
    with open(out + ".events", "a") as fh:
        fh.write(json.dumps(event) + "\\n")
with mock.patch("factonio.harness.approval.evaluate_approval_match", return_value=(True, None)):  # `approval_stub`
    if mode == "build":
        res = check_harness(repo, run_hooks=True, progress_cb=progress)
    elif mode == "doctor":
        res = check_harness(repo, run_doctor=True)
    elif mode == "lint":
        res = run_harness_hooks(repo, kinds=["static_check"], progress_cb=progress)
    else:
        res = run_mechanical_verify_local(repo, head_sha=head, base_ref=head, progress_cb=progress)
with open(out + ".part", "w") as fh:
    json.dump(res, fh)
os.rename(out + ".part", out)
"""


def slots(name: str = "browser", count: int = 1) -> dict[str, Any]:
    return {"resource": {"name": name, "slots": count}}


class Run:
    """One hook run in its own process."""

    def __init__(self, test: "ManagedHooks", mode: str, name: str, repo: Path, head: str = "-") -> None:
        self.out = test.home / f"{mode}-{name}.json"
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT),
                                                             *filter(None, sys.path)])}
        self.proc = subprocess.Popen([sys.executable, "-c", BIND_FILTER + RUN, mode, str(repo), head, str(self.out)], env=env)
        test.addCleanup(self.proc.wait)
        test.addCleanup(self.proc.kill)

    def result(self) -> dict[str, Any]:
        self.proc.wait(WAIT_S)
        res: dict[str, Any] = json.loads(self.out.read_text())
        return res

    def events(self) -> list[tuple[str, Any]]:
        lines = Path(f"{self.out}.events").read_text().splitlines()
        return [(e["event"], e.get("name")) for e in map(json.loads, lines)]


class ManagedHooks(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home())
        self.enterContext(approval_stub())
        self.marks = self.home / "marks"
        self.marks.mkdir()
        self.script = self.home / "suite.py"
        self.script.write_text(SUITE)
        self.data = self.home / "plugin-data" / "factonio"
        self.data.mkdir(parents=True, exist_ok=True)

    def pools(self, **capacities: int) -> None:
        (self.data / "resources.json").write_text(json.dumps(capacities))

    def suite(self, name: str = "e2e", code: int = 0, **fields: Any) -> dict[str, Any]:
        return {"name": name, "kind": "custom", "command": [sys.executable, str(self.script), str(self.marks), name,
                                                             str(code)], **fields}

    def repo(self, *hooks: dict[str, Any], name: str = "svc") -> Path:
        repo = _make_repo(self.home, name)
        res = bootstrap_verify_harness(str(repo), hooks=list(hooks))
        assert res["written"], res
        (repo / "who.txt").write_text("main")
        _commit_all(repo, "harness")
        return repo

    def branch(self, repo: Path, name: str, **timeouts: int) -> tuple[Path, str]:
        """A linked Worktree on a new branch ``name`` whose hooks have ``timeouts``, and its head commit."""
        tree = self.home / f"tree-{name}"
        _git(repo, "worktree", "add", "-q", "-b", name, str(tree))
        path = tree / ".factonio" / "harness.json"
        manifest = json.loads(path.read_text())
        for hook in manifest["hooks"]:
            if hook["name"] in timeouts:
                hook["timeout"] = timeouts[hook["name"]]
        path.write_text(json.dumps(manifest))
        (tree / "who.txt").write_text(name)
        return tree, _commit_all(tree, name)

    def until(self, ready: Callable[[], Any], what: str) -> Any:
        deadline = time.monotonic() + WAIT_S
        while not (value := ready()):
            self.assertLess(time.monotonic(), deadline, f"timed out waiting for {what}")
            time.sleep(0.02)
        return value

    def mark(self, who: str, n: int = 1, kind: str = "start") -> dict[str, Any]:
        path = self.marks / f"{who}.{n}.{kind}"
        self.until(path.exists, path.name)
        rec: dict[str, Any] = json.loads(path.read_text())
        return rec

    def slot(self, who: str, n: int = 1) -> str:
        env = self.mark(who, n)["env"]
        self.assertEqual(set(env), {"FACTONIO_RESOURCE_NAME", "FACTONIO_RESOURCE_SLOTS"})
        slot: str = env["FACTONIO_RESOURCE_SLOTS"]
        return slot

    def started(self, who: str) -> bool:
        return any(self.marks.glob(f"{who}.*.start"))

    def release(self, *who: str) -> None:
        for name in who:
            (self.marks / f"{name}.release").touch()

    def queue(self, name: str = "browser") -> tuple[int, list[tuple[int, str]]]:
        """``(slots in use, waiters)`` as `hermes factonio resources --json` shows them."""
        code, out, _ = harness_cli()("resources", "--json")
        self.assertEqual(code, 0, out)
        (row,) = [r for r in json.loads(out)["resources"] if r["name"] == name]
        return row["in_use"], [(w["slots"], w["reason"]) for w in row["waiting"]]

    def until_queue(self, in_use: int, *waiting: tuple[int, str]) -> None:
        self.until(lambda: self.queue() == (in_use, list(waiting)), f"queue {in_use} {waiting}")

    def hold(self, count: int = 1) -> rs.ResourceLease:
        lease = rs.enqueue(ResourceRequest("browser", count))
        self.addCleanup(lease.close)
        self.assertTrue(lease.poll())
        return lease

    def background(self, repo: Path, **kwargs: Any) -> tuple[threading.Thread, dict[str, Any], list[tuple[str, str]]]:
        """`run_harness_hooks` in a thread: ``(thread, its result once done, its hook events)``."""
        res: dict[str, Any] = {}
        events: list[tuple[str, str]] = []
        thread = threading.Thread(daemon=True, target=lambda: res.update(run_harness_hooks(
            repo, progress_cb=lambda e: events.append((e["event"], e.get("name"))), **kwargs)))
        thread.start()
        return thread, res, events


@unittest.skipUnless(sys.platform == "linux", "managed hooks need Linux process supervision")
class TestSharedQueue(ManagedHooks):
    def test_branches_of_build_and_mechanical_verification_share_one_slot(self) -> None:
        """A holds the only browser. B waits, visibly and past its own timeout, while C lints and a direct command
        runs. Then B gets its full timeout. Both directions: Build first and Mechanical Verification first."""
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()), {"name": "lint", "kind": "static_check", "command": "true"})
        for first, second in (("build", "verify"), ("verify", "build")):
            with self.subTest(first=first):
                a, b, c = (f"{x}-{first}" for x in "abc")
                (tree_a, head_a), (tree_b, head_b) = self.branch(repo, a, e2e=120), self.branch(repo, b, e2e=4)
                tree_c, _ = self.branch(repo, c)
                run_a = Run(self, first, a, tree_a if first == "build" else repo, head_a)
                self.assertEqual(self.slot(f"{a}-e2e"), "0")
                run_b = Run(self, second, b, tree_b if second == "build" else repo, head_b)
                self.until_queue(1, (1, "capacity"))
                waited = time.monotonic()

                self.assertTrue(Run(self, "lint", c, tree_c).result()["ok"])
                direct = subprocess.Popen(self.suite("direct")["command"], cwd=tree_c)
                self.addCleanup(direct.wait)
                self.assertEqual(self.mark(f"{c}-direct")["env"], {})
                self.assertEqual(self.queue(), (1, [(1, "capacity")]))
                self.release(f"{c}-direct")
                self.assertEqual(direct.wait(WAIT_S), 0)

                time.sleep(max(0.0, waited + 5 - time.monotonic()))  # longer than B's whole timeout
                self.assertFalse(self.started(f"{b}-e2e") or run_b.out.exists())
                self.assertIn(("hook_waiting", "e2e"), run_b.events())
                self.assertNotIn("e2e", [name for event, name in run_b.events() if event != "hook_waiting"])
                self.release(f"{a}-e2e")
                self.assertEqual(self.slot(f"{b}-e2e"), "0")
                self.assertGreaterEqual(self.mark(f"{b}-e2e")["at"], self.mark(f"{a}-e2e", kind="end")["at"])
                time.sleep(1.5)
                self.release(f"{b}-e2e")
                for mode, run in ((first, run_a), (second, run_b)):
                    res = run.result()
                    entries = res["hook_results"]["results"] if mode == "build" else res["hook_results"]
                    (entry,) = [e for e in entries if e["name"] == "e2e"]
                    self.assertTrue(entry["ok"] and (res["ok"] if mode == "build" else res["mechanical_checks"]["ok"]), res)
                self.assertGreaterEqual(entry["duration_s"], 1.5)
                self.assertLess(entry["duration_s"], 4)
                self.assertEqual(self.queue(), (0, []))

    def test_branches_use_different_slots_and_the_third_reuses_a_released_one(self) -> None:
        self.pools(browser=2)
        repo = self.repo(self.suite(**slots()))
        trees = {name: self.branch(repo, name) for name in ("a", "b", "c")}
        runs = [Run(self, "build", "a", trees["a"][0]), Run(self, "verify", "b", repo, trees["b"][1])]
        first = {name: self.slot(f"{name}-e2e") for name in ("a", "b")}
        self.assertEqual(sorted(first.values()), ["0", "1"])
        runs.append(Run(self, "build", "c", trees["c"][0]))
        self.until_queue(2, (1, "capacity"))
        self.assertFalse(self.started("c-e2e"))
        self.release("b-e2e")
        self.assertEqual(self.slot("c-e2e"), first["b"])
        self.assertFalse((self.marks / "a-e2e.1.end").exists())
        self.release("a-e2e", "c-e2e")
        for run in runs:
            res = run.result()
            self.assertTrue(res["ok"] if "ok" in res else res["mechanical_checks"]["ok"], res)

    def test_branches_waiting_in_one_run_never_keep_its_other_hooks_from_running(self) -> None:
        self.pools(browser=1)
        self.release("main-lint", "main-one", "main-two")
        repo = self.repo(self.suite("one", **slots()), self.suite("two", **slots()), self.suite("lint"))
        lease = self.hold()
        with mock.patch.object(hr.os, "cpu_count", return_value=1):
            thread, res, events = self.background(repo, parallel_hooks=True)
            self.until_queue(1, (1, "capacity"), (1, "fifo"))
            self.until(lambda: ("hook_finished", "lint") in events, "lint")
        self.assertFalse(res or self.started("main-one") or self.started("main-two"))
        self.assertEqual(self.mark("main-lint")["env"], {})
        lease.close()
        thread.join(WAIT_S)
        self.assertEqual((res["ok"], [r["name"] for r in res["results"]]), (True, ["one", "two", "lint"]))

    def test_direct_command_of_a_declared_suite_bypasses_a_full_pool(self) -> None:
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()))
        lease = self.hold()
        self.release("main-e2e")
        subprocess.run(self.suite()["command"], cwd=repo, check=True, timeout=WAIT_S)
        self.assertEqual((self.mark("main-e2e")["env"], self.queue()), ({}, (1, [])))
        lease.close()

    def test_worker_loss_keeps_the_slot_until_its_job_ends_and_a_lost_waiter_leaves_the_queue(self) -> None:
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()))
        trees = {name: self.branch(repo, name)[0] for name in ("a", "b", "c")}
        lost = Run(self, "build", "a", trees["a"])
        self.slot("a-e2e")
        waiter = Run(self, "build", "b", trees["b"])
        self.until_queue(1, (1, "capacity"))
        third = Run(self, "build", "c", trees["c"])
        self.until_queue(1, (1, "capacity"), (1, "fifo"))
        for run in (lost, waiter):
            run.proc.kill()
            run.proc.wait(WAIT_S)
        self.until_queue(1, (1, "capacity"))
        time.sleep(0.5)
        self.assertFalse(self.started("c-e2e"))
        self.release("a-e2e", "c-e2e")
        self.assertTrue(third.result()["ok"])
        self.assertGreaterEqual(self.mark("c-e2e")["at"], self.mark("a-e2e", kind="end")["at"])
        self.assertFalse(self.started("b-e2e") or lost.out.exists() or waiter.out.exists())


@unittest.skipUnless(sys.platform == "linux", "managed hooks need Linux process supervision")
class TestTiming(ManagedHooks):
    def test_timing_one_grant_covers_every_attempt_and_no_other_hook_sees_slot_variables(self) -> None:
        self.pools(browser=3)
        repo = self.repo(self.suite(flake_runs=2, **slots(count=2)), self.suite("plain"))
        self.release("main-plain")
        with mock.patch.dict(os.environ, {"FACTONIO_RESOURCE_NAME": "gpu", "FACTONIO_RESOURCE_SLOTS": "7"}):
            thread, res, _ = self.background(repo)
            self.assertEqual(self.slot("main-e2e"), "0,1")
            waiting = rs.enqueue(ResourceRequest("browser", 2))
            self.addCleanup(waiting.close)
            self.release("main-e2e")
            granted = self.until(waiting.poll, "the next request")
            admitted = time.monotonic()
            self.assertEqual((granted, self.slot("main-e2e", 2)), ((0, 1), "0,1"))
            self.assertLessEqual(self.mark("main-e2e", 2, "end")["at"], admitted)
            thread.join(WAIT_S)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["results"][0]["flake_runs"]["executed"], 2)
        self.assertEqual(self.mark("main-plain")["env"], {})

    def test_timing_no_declaration_touches_no_resource_state(self) -> None:
        (self.data / "resources.json").write_text("not json")
        self.release("main-plain")
        self.assertTrue(run_harness_hooks(self.repo(self.suite("plain")))["ok"])
        self.assertEqual(self.mark("main-plain")["env"], {})
        self.assertFalse((self.data / "resource-queue").exists())

    def test_timing_command_failure_timeout_and_report_decide_the_outcome_after_admission(self) -> None:
        self.pools(browser=1)
        self.release("main-fails", "main-silent")
        report = {"parser": "junit", "path": "build/factonio/junit.xml", "thresholds": {"max_failures": 0}}
        repo = self.repo(self.suite("fails", code=3, **slots()), self.suite("slow", timeout=2, **slots()),
                         self.suite("silent", report=report, **slots()))
        res = run_harness_hooks(repo)
        fails, slow, silent = res["results"]
        self.assertEqual((fails["exit_code"], fails["timed_out"]), (3, False))
        self.assertEqual((slow["exit_code"], slow["timed_out"], slow["stderr"]), (None, True, "Timed out after 2s"))
        self.assertEqual((silent["exit_code"], silent["ok"], silent["report"]["ok"]), (0, False, False))
        self.assertEqual(res["failed_required"], ["fails", "slow", "silent"])
        self.until_queue(0)

    def test_timing_a_failed_managed_command_reaches_the_receipt_and_the_private_log(self) -> None:
        self.pools(browser=1)
        repo = self.repo({"name": "e2e", "kind": "custom", "command": "echo 'error: boom' >&2; exit 3", **slots()})
        head = _git(repo, "rev-parse", "HEAD")
        res = run_mechanical_verify_local(str(repo), head_sha=head, base_ref=head)
        (entry,) = res["hook_results"]
        self.assertEqual((entry["ok"], entry["exit_code"], entry["output_excerpt"]), (False, 3, "error: boom"))
        log = json.loads((self.data / "mv-failures" / f"{res['failure_log_ref']}.json").read_text())
        self.assertEqual([(h["name"], h["exit_code"], h["stderr"]) for h in log["hooks"]], [("e2e", 3, "error: boom\n")])

    def test_timing_a_waiting_hook_holds_no_host_lock_and_opting_out_waives_no_limit(self) -> None:
        self.pools(browser=1)
        self.release("main-e2e")
        repo, key = self.repo(self.suite(exclusive=True, **slots())), "repo:acme-svc"
        plain = self.repo(self.suite(**slots()), name="plain")
        (self.data / "unscheduled-hooks").write_text(key + "\n")
        for tree, lock in ((repo, "exclusive"), (plain, "none")):
            with self.subTest(lock=lock):
                lease = self.hold()
                thread, res, _ = self.background(tree, approval_key=key)
                self.until_queue(1, (1, "capacity"))
                with host_hook_lock(True) as held:
                    self.assertLess(held["lock_wait_s"], 5)
                lease.close()
                thread.join(WAIT_S)
                self.assertEqual((res["ok"], res["results"][0]["host"]["lock"]), (True, lock))

    def test_timing_a_failed_session_withdraws_its_waiting_hooks(self) -> None:
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()), self.suite("plain"))
        self.hold()

        def fail(*_: Any, **__: Any) -> dict[str, Any]:
            self.until_queue(1, (1, "capacity"))
            raise EnvRunnerError("runner died")

        with mock.patch.object(hr, "_execute_hook", fail):
            res = run_harness_hooks(repo, parallel_hooks=True)
        self.assertEqual((res["ok"], res["results"], self.queue()), (False, [], (1, [])))
        self.assertIn("runner died", res["error"])

    def test_timing_a_crashed_hook_withdraws_the_waiting_ones(self) -> None:
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()), self.suite("plain"))
        lease = self.hold()
        crashed: list[BaseException] = []

        def crash(*_: Any, **__: Any) -> dict[str, Any]:
            self.until_queue(1, (1, "capacity"))
            raise RuntimeError("hook crashed")

        def run() -> None:
            try:
                run_harness_hooks(repo, parallel_hooks=True)
            except RuntimeError as exc:
                crashed.append(exc)

        with mock.patch.object(hr, "_execute_hook", crash):
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            thread.join(20)
            waiting = thread.is_alive()
            lease.close()
            thread.join(WAIT_S)
        self.assertEqual((waiting, [str(exc) for exc in crashed]), (False, ["hook crashed"]))
        self.until_queue(0)

    def test_timing_waiting_keeps_the_live_snapshot_pending_and_fresh(self) -> None:
        from factonio.trail import live_progress as lp

        self.assertLess(hsl.WAIT_EVENT_S, lp.MIN_STALE_S)
        hook = {"name": "e2e", "kind": "custom", "optional": False, "timeout_s": 5}
        snap = lp.new_live_snapshot(workstream="w", repo="acme/svc", repo_slug="acme-svc", target_mode="local",
                                    pr_number=None, branch="b", base_branch="main", head_sha="a" * 40, ci_policy=None,
                                    ci_required=False, writer_pid=1, now_iso="2026-01-01T00:00:00Z")
        snap = lp.apply_progress_event(snap, {"event": "hooks_planned", "hooks": [hook]}, "2026-01-01T00:00:01Z")
        snap = lp.apply_progress_event(snap, {"event": "hook_waiting", **hook}, "2026-01-01T01:00:00Z")
        self.assertEqual((snap["hooks"][0]["status"], snap["hooks"][0]["started_at"], snap["updated_at"]),
                         ("pending", None, "2026-01-01T01:00:00Z"))
        self.assertIsNotNone(lp.normalize_live_snapshot(snap))


@unittest.skipUnless(sys.platform == "linux", "managed hooks need Linux process supervision")
class TestRefusal(ManagedHooks):
    def refused(self, repo: Path, reason: str, *names: str, **kwargs: Any) -> dict[str, Any]:
        """The run of ``repo``, whose required hooks ``names`` never started because of ``reason``."""
        res = run_harness_hooks(repo, **kwargs)
        self.assertEqual((res["ok"], res["failed_required"]), (False, list(names)))
        for entry in res["results"]:
            if entry["name"] in names:
                self.assertEqual((entry["exit_code"], entry["timed_out"], entry["duration_s"]), (None, False, 0.0))
                self.assertRegex(entry["stderr"], f"^hook did not run: cannot reserve .*{reason}")
                self.assertFalse(self.started(f"main-{entry['name']}"))
        return res

    def test_refusal_of_an_impossible_request_names_it_in_both_paths(self) -> None:
        self.pools(browser=2)
        repo = self.repo(self.suite(**slots(count=3)), self.suite("extra", optional=True, **slots("gpu")))
        why = ("cannot reserve 3 slot(s) of host resource browser: resource browser: 3 slots requested but this host "
               "provides 2")
        unknown = "cannot reserve 1 slot(s) of host resource gpu: resource gpu is not defined in the host resource policy"
        build = Run(self, "build", "x", repo).result()
        self.assertEqual((build["ok"], build["errors"]), (False, ["Required hook 'e2e' failed"]))
        for line in (f"Required hook 'e2e' (custom) failed: did not run: {why}",
                     f"Optional hook 'extra' (custom) failed: did not run: {unknown}"):
            self.assertIn(line, build["warnings"])
        verify = Run(self, "verify", "x", repo, _git(repo, "rev-parse", "HEAD"))
        res = verify.result()
        self.assertEqual((res["mechanical_checks"]["status"], res["mechanical_checks"]["hooks_ok"]), ("fail", False))
        self.assertTrue(any(e.startswith(f"Required hook 'e2e' did not run: {why}") for e in res["public_errors"]), res)
        self.assertEqual([h["name"] for h in res["required_hooks"]], ["e2e"])
        self.assertEqual(res["optional_not_run"], [f"Optional hook 'extra' did not run: {unknown}"])
        self.assertNotIn("failure_log_ref", res)
        self.assertNotIn("hook_started", [event for event, _ in verify.events()])
        self.assertFalse(list(self.marks.iterdir()))

    def test_refusal_of_an_optional_hook_warns_on_the_verification_result_and_the_checks_command(self) -> None:
        from factonio.harness import run_mechanical_checks
        from factonio.orchestrator import run_mechanical_verify
        from factonio.repos import add_repo

        with isolated_hermes_home(stores=True) as home:
            self.home = home
            repo = self.repo(self.suite("extra", optional=True, **slots()),
                             {"name": "lint", "kind": "static_check", "command": "true"})
            line = ("Optional hook 'extra' did not run: cannot reserve 1 slot(s) of host resource browser: this host has "
                    "no resource policy")
            checks = run_mechanical_checks(str(repo))
            self.assertEqual((checks["ok"], checks["warnings"]), (True, [line]))
            _git(repo, "branch", "feat")
            _git(repo, "branch", "-f", "base")
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            head = _git(repo, "rev-parse", "HEAD")
            res = run_mechanical_verify("acme/svc", "acme-svc-w", branch="feat", base_branch="base", head_sha=head)
            self.assertEqual((res["status"], res["warnings"]), ("pass", [line]), res)

    def test_refusal_of_an_optional_hook_stays_visible_on_verify_its_cards_and_a_reused_receipt(self) -> None:
        from factonio.orchestrator import spawn_verification_pair
        from factonio.repos import add_repo

        line = ("Optional hook 'extra' did not run: cannot reserve 1 slot(s) of host resource browser: this host has "
                "no resource policy")
        for denied in (True, False):
            with self.subTest(denied=denied), isolated_hermes_home(stores=True) as home:
                self.home, self.data = home, home / "plugin-data" / "factonio"
                if not denied:
                    self.data.mkdir(parents=True, exist_ok=True)
                    self.pools(browser=1)
                repo = self.repo({"name": "extra", "kind": "custom", "command": "true", "optional": True, **slots()},
                                 {"name": "lint", "kind": "static_check", "command": "true"})
                _git(repo, "branch", "feat")
                _git(repo, "branch", "-f", "base")
                add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
                record_start("acme-svc-w")
                spec = self.data / "runs" / "acme-svc-w" / "spec.md"
                spec.parent.mkdir(parents=True, exist_ok=True)
                spec.write_text("# Spec\n\n## Goals and acceptance criteria\n- [ ] works\n")

                head = _git(repo, "rev-parse", "HEAD")
                expected = [line] if denied else []
                fresh, again, reused = (spawn_verification_pair(
                    "acme/svc", "acme-svc-w", branch="feat", base_branch="base", head_sha=head, mechanical_only=only)
                    for only in (False, False, True))
                self.assertEqual((fresh["ok"], len(fresh["spawned_cards"]), fresh["mechanical_verify"]["reused"]),
                                 (True, 2, False))
                self.assertEqual((again["round_reused"], reused["reused"]), (True, True))
                for res in (fresh, again, reused):
                    self.assertEqual(res.get("warnings", []), expected)
                for card in fresh["spawned_cards"]:
                    body = str(_task(card).body)
                    self.assertEqual(body.count(f"- Not proven on this head: {line}\n"), int(denied))
                    self.assertEqual("every other declared check" in body, not denied)
                    self.assertEqual("every other required check" in body, denied)

    def test_refusal_without_a_usable_policy_or_supervision_never_starts_the_command(self) -> None:
        repo = self.repo(self.suite(**slots()))
        self.refused(repo, "this host has no resource policy", "e2e")
        (self.data / "resources.json").write_text('{"browser":1,"browser":9}')
        self.refused(repo, "not valid JSON with unique keys", "e2e")
        self.pools(browser=1)
        with mock.patch.object(hsl.sys, "platform", "darwin"):
            self.refused(repo, "need Linux", "e2e")
        with mock.patch.object(mj, "GUARDIAN", self.home / "missing.py"):
            (entry,) = run_harness_hooks(repo)["results"]
        self.assertEqual((entry["ok"], entry["stderr"]),
                         (False, "hook did not run: this host cannot supervise its processes"))
        self.assertFalse(self.started("main-e2e"))
        path = repo / ".factonio" / "harness.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "runtime": {"runner": "mise"}}))
        _commit_all(repo, "mise")
        with fake_env_runner() as rec:
            self.refused(repo, "only on the host runtime, not on mise", "e2e")
        self.assertEqual((rec["runs"], self.queue()), ([], (0, [])))

    def test_refusal_when_the_policy_changes_under_a_waiting_hook(self) -> None:
        self.pools(browser=1)
        repo = self.repo(self.suite(**slots()))
        self.hold()
        thread, res, events = self.background(repo)
        self.until(lambda: ("hook_waiting", "e2e") in events, "the wait")
        (self.data / "resources.json").unlink()
        thread.join(WAIT_S)
        self.assertEqual((res["ok"], events[-1]), (False, ("hook_finished", "e2e")))
        self.assertIn("this host has no resource policy", res["results"][0]["stderr"])
        self.assertFalse(self.started("main-e2e"))

    def test_refusal_never_falls_back_to_running_without_slots(self) -> None:
        self.pools(browser=1)
        hook = self.suite(optional=False, **slots())
        (self.home / "who.txt").write_text("main")
        entry = hr._execute_hook(hook, self.home, 5, None, (str(self.home / "caches"), None), None)
        self.assertEqual((entry["ok"], entry["stderr"]),
                         (False, "hook did not run: it holds no granted resource slots"))
        self.assertFalse(self.started("main-e2e"))

    def test_refusal_of_a_nested_request_that_would_wait_on_its_calling_hook(self) -> None:
        """The calling hook runs another Repository's declared hook: admitted while a slot is free, else refused at
        once, whether the caller holds the slot itself or only the host lock another holder may be waiting for."""
        inner = self.repo(self.suite("inner", **slots()), name="inner")
        self.release("main-inner")
        out = self.home / "nested.json"
        paths = os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT), *filter(None, sys.path)])
        nested = (f"HERMES_HOME={shlex.quote(str(self.home))} PYTHONPATH={shlex.quote(paths)} "
                  f"{shlex.join([sys.executable, '-c', RUN, 'build', str(inner), '-', str(out)])}")
        cases: list[tuple[str, int, dict[str, Any], bool]] = [
            ("held by the caller", 1, slots(), False), ("free", 2, slots(), True), ("held elsewhere", 1, {}, False)]
        for index, (label, capacity, demand, admitted) in enumerate(cases):
            with self.subTest(label):
                self.pools(browser=capacity)
                out.unlink(missing_ok=True)
                outer = self.repo({"name": "outer", "kind": "custom", "command": nested, "timeout": 60, **demand},
                                  name=f"outer-{index}")
                lease = self.hold() if not demand else None
                res = run_harness_hooks(outer)
                if lease is not None:
                    lease.close()
                self.assertTrue(res["ok"], res)
                got = json.loads(out.read_text())
                self.assertEqual(got["ok"], admitted, got)
                if not admitted:
                    self.assertIn("a run started by another hook cannot wait", got["hook_results"]["results"][0]["stderr"])
                self.until_queue(0)

    def test_refusal_of_a_nested_request_started_by_a_doctor_command(self) -> None:
        """The calling hook checks another harness, whose Doctor command runs a third Repository's declared hook."""
        inner = self.repo(self.suite("inner", **slots()), name="inner")
        self.release("main-inner")
        out, doctored = self.home / "nested.json", self.home / "doctored.json"
        paths = os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT), *filter(None, sys.path)])
        here = f"HERMES_HOME={shlex.quote(str(self.home))} PYTHONPATH={shlex.quote(paths)} "
        mid = self.repo({"name": "lint", "kind": "static_check", "command": "true"}, name="mid")
        doctor = here + shlex.join([sys.executable, "-c", RUN, "build", str(inner), "-", str(out)])
        manifest = json.loads((mid / ".factonio" / "harness.json").read_text())
        manifest["phases"]["doctor"] = [doctor]
        (mid / ".factonio" / "harness.json").write_text(json.dumps(manifest))
        _commit_all(mid, "doctor")
        nested = here + shlex.join([sys.executable, "-c", RUN, "doctor", str(mid), "-", str(doctored)])
        cases: list[tuple[str, int, dict[str, Any], bool]] = [
            ("held by the caller", 1, slots(), False), ("free", 2, slots(), True), ("held elsewhere", 1, {}, False)]
        for index, (label, capacity, demand, admitted) in enumerate(cases):
            with self.subTest(label):
                self.pools(browser=capacity)
                out.unlink(missing_ok=True)
                outer = self.repo({"name": "outer", "kind": "custom", "command": nested, "timeout": 30, **demand},
                                  name=f"outer-{index}")
                lease = self.hold() if not demand else None
                res = run_harness_hooks(outer)
                if lease is not None:
                    lease.close()
                self.assertTrue(res["ok"], res)
                self.assertTrue(json.loads(doctored.read_text())["doctor"]["ok"])
                got = json.loads(out.read_text())
                self.assertEqual(got["ok"], admitted, got)
                if admitted:
                    self.assertEqual(got["hook_results"]["results"][0]["host"]["lock"], "inherited")
                else:
                    self.assertIn("a run started by another hook cannot wait", got["hook_results"]["results"][0]["stderr"])
                self.until_queue(0)

    def test_refusal_marker_reaches_every_level_below_a_holder_and_only_there(self) -> None:
        plain, declared = self.suite(), self.suite(**slots())
        self.assertEqual(calling_hook_env(plain), {})
        marker = calling_hook_env(declared)
        self.assertEqual(list(marker), ["FACTONIO_CALLING_HOOK"])
        for inherited in (marker, held_lock_env()):
            with mock.patch.dict(os.environ, inherited):
                self.assertEqual(calling_hook_env(plain), marker)
        with mock.patch.dict(os.environ, {"FACTONIO_CALLING_HOOK": "/other", "FACTONIO_HOST_HOOK_LOCK": "/other"}):
            self.assertEqual(calling_hook_env(plain), {})
        self.assertFalse(host_lock_dir().exists())


class TestBuildCard(unittest.TestCase):
    MANAGED = "hermes factonio harness check . --run-hooks --json"
    DIRECT = "Each declared hook's command and the repository's own build, test and lint commands also pass when run directly"

    def test_build_card_names_the_managed_run_only_for_a_project_that_declares_a_resource(self) -> None:
        from factonio.orchestrator import spawn_build_card
        from factonio.repos import add_repo

        lint: dict[str, Any] = {"name": "lint", "kind": "static_check", "command": "true"}
        for participates in (True, False):
            for seed in (None, "feat/first"):  # a first Build and a Retry
                with self.subTest(participates=participates, seed=seed), isolated_hermes_home(stores=True) as home:
                    repo = _make_repo(home)
                    hook = {"name": "e2e", "kind": "custom", "command": "make secret-e2e"}
                    bootstrap_verify_harness(str(repo), hooks=[lint, {**hook, **(slots() if participates else {})}])
                    _commit_all(repo, "harness")
                    add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
                    record_start("acme-svc-w")
                    self.assertEqual(self._body(spawn_build_card, seed).count(self.MANAGED), int(participates))

    def _body(self, spawn: Any, seed: Optional[str]) -> str:
        with mock.patch("factonio.repos.seed_stacked_branch", return_value={"ok": True, "seeded": True}):
            res = spawn("acme/svc", "acme-svc-w", "Title", "Body.", **({"seed_branch": seed} if seed else {}))
        body = str(_task(res["task_id"]).body)
        self.assertIn("```sh\nhermes factonio harness check . --json\nhermes factonio harness audit . --json\n```", body)
        self.assertIn("Never run `hermes factonio harness approve`: it is owner-only", body)
        self.assertNotIn("make secret-e2e", body)
        self.assertNotEqual(self.MANAGED in body, self.DIRECT in body)
        if self.MANAGED in body:
            for needle in ("Never run their commands directly as well", "`hermes factonio resources --json`",
                           "leave the hooks to Mechanical Verification"):
                self.assertIn(needle, body)
        return body


if __name__ == "__main__":
    unittest.main()
