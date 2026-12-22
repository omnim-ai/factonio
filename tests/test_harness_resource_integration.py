"""Real-process shared resource slot scenarios (#475) in disposable Hermes homes: commands that record their own
start, end and slot labels, so every assertion is on observed job behavior. Focused filters (each nonempty):
``python3 -m unittest discover -s tests -p 'test_harness_resource*.py' -k ResourceBatch`` (ordered batches),
``-k ResourceContention`` (cross-process FIFO, pool saturation, direct control) and ``-k ResourceRecovery``
(capacity drain, worker loss, nested deadlocks, standalone refusal)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _harnessed_repo, approval_stub
from tests.test_harness_resource_slots import write_resources

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import runtime as hr  # noqa: E402
from factonio.harness.runtime_parts import resource_store as store  # noqa: E402

# Writes `<me>.start` (start time and FACTONIO_RESOURCE_BROWSER), optionally waits for `<me>.go`, sleeps, writes
# `<me>.end`; exits argv[3].
JOB = """import os, pathlib, sys, time
logs, me, code = pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
def mark(name, value):  # whole or absent: a reader never sees a half-written marker
    (logs / (name + ".tmp")).write_text(repr(value))
    os.replace(logs / (name + ".tmp"), logs / name)
mark(me + ".start", (time.time(), os.environ.get("FACTONIO_RESOURCE_BROWSER")))
gate = logs / (me + ".go")
deadline = time.time() + 30
while sys.argv[4] == "gated" and not gate.exists() and time.time() < deadline:
    time.sleep(0.02)
time.sleep(float(sys.argv[5]))
mark(me + ".end", time.time())
sys.exit(code)
"""
CAPS = staticmethod(lambda: {"browser": ("0",)})


# `approval_stub` for a nested run's child process, inline: importing the `tests` package there would isolate the
# child into a fresh HERMES_HOME (`tests._env.isolate_test_process`), away from the outer run's slot store.
NESTED_APPROVAL_STUB = ("from unittest import mock\n"
                        "with mock.patch('factonio.harness.approval.evaluate_approval_match', return_value=(True, None)):")


class Jobs:
    def __init__(self, home: Path) -> None:
        self.dir = home / "jobs"
        self.dir.mkdir()
        self.script = home / "job.py"
        self.script.write_text(JOB, encoding="utf-8")

    def hook(self, name: str, batch: Optional[int] = None, *, browser: bool = True, code: int = 0, gated: bool = False,
             sleep: float = 0.05, **kw: Any) -> dict[str, Any]:
        command = [sys.executable, str(self.script), str(self.dir), name, str(code), "gated" if gated else "-", str(sleep)]
        return {"name": name, "kind": "custom", "command": command, **({"batch": batch} if batch else {}),
                **({"resources": {"browser": 1}} if browser else {}), **kw}

    def go(self, name: str) -> None:
        (self.dir / f"{name}.go").write_text("")

    def start(self, name: str) -> Optional[tuple[float, Optional[str]]]:
        path = self.dir / f"{name}.start"
        return eval(path.read_text()) if path.exists() else None  # noqa: S307 - our own repr

    def end(self, name: str) -> Optional[float]:
        path = self.dir / f"{name}.end"
        return float(path.read_text()) if path.exists() else None

    def wait_started(self, name: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while self.start(name) is None:
            if time.monotonic() > deadline:
                raise AssertionError(f"{name} never started")
            time.sleep(0.02)


def v5_repo(home: Path, hooks: list[dict[str, Any]]) -> Path:
    repo = _harnessed_repo(home)
    path = repo / ".factonio" / "harness.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "schema_version": 5, "hooks": hooks},
                               indent=2) + "\n", encoding="utf-8")
    _commit_all(repo, "v5 claims")
    return repo


def until(predicate: Callable[[], Any], timeout: float = 30) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := predicate()):
        if time.monotonic() > deadline:
            raise AssertionError("condition never held")
        time.sleep(0.02)
    return value


def fast(case: unittest.TestCase) -> None:
    for patcher in (mock.patch.object(store, "POLL_INTERVAL_S", 0.02), mock.patch.object(hr, "POLL_INTERVAL_S", 0.02),
                    approval_stub()):
        patcher.start()
        case.addCleanup(patcher.stop)


def in_thread(fn: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(fn()), daemon=True)
    thread.start()
    return thread, out


class TestResourceBatchOrdering(unittest.TestCase):
    def setUp(self) -> None:
        fast(self)

    def test_only_the_current_batch_waits_and_releases_before_the_next_acquires(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("pw2", 2), jobs.hook("pw1", 1), jobs.hook("lint", 1, browser=False)])
            build = store.Reservation({"browser": 1}, "build", "branch-a")
            self.assertIsNone(build.poll(CAPS))
            events: list[dict[str, Any]] = []
            thread, out = in_thread(lambda: hr.run_harness_hooks(repo, parallel_hooks=True, progress_cb=events.append))
            jobs.wait_started("lint")
            until(lambda: any(e.get("event") == "hook_waiting" and e["name"] == "pw1" for e in events))
            self.assertEqual([r["hook"] for r in store.live_rows() if r["acquired_at"] is None], ["pw1"])  # not pw2
            self.assertIsNone(jobs.start("pw1"))
            build.close()
            thread.join(60)
            res = out[0]
            self.assertTrue(res["ok"], res)
            self.assertLessEqual(jobs.end("pw1"), jobs.start("pw2")[0])
            self.assertEqual((jobs.start("pw1")[1], jobs.start("pw2")[1]), ("0", "0"))
            pw1 = next(r for r in res["results"] if r["name"] == "pw1")
            self.assertEqual(pw1["resources"], {"browser": ["0"]})
            self.assertGreater(pw1["resource_wait_s"], 0)
            self.assertLess(pw1["duration_s"], pw1["resource_wait_s"] + 5)
            self.assertEqual(store.live_rows(), [])

    def test_a_required_failure_lets_the_waiting_peer_finish_and_never_queues_later_batches(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", 1, browser=False, code=1), jobs.hook("pw", 1),
                                  jobs.hook("opt", 1, browser=False, code=1, optional=True), jobs.hook("later", 2)])
            other = store.Reservation({"browser": 1}, "other", "branch-b")
            self.assertIsNone(other.poll(CAPS))
            thread, out = in_thread(lambda: hr.run_harness_hooks(repo, parallel_hooks=True))
            jobs.wait_started("lint")
            until(lambda: any(r["hook"] == "pw" for r in store.live_rows()))
            other.close()
            thread.join(60)
            res = out[0]
            self.assertEqual((res["ok"], res["failed_required"], res["not_run"]), (False, ["lint"], ["later"]), res)
            self.assertEqual(sorted(r["name"] for r in res["results"]), ["lint", "opt", "pw"])
            self.assertIsNotNone(jobs.end("pw"))
            self.assertIsNone(jobs.start("later"))
            self.assertEqual(store.live_rows(), [])  # no phantom waiter for another Workstream

    def test_mechanical_checks_keep_blocked_claimed_hooks_out_of_results(self):
        from factonio.harness import run_mechanical_checks

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", 1, browser=False, code=1), jobs.hook("pw", 2)])
            res = run_mechanical_checks(str(repo))
            self.assertEqual((res["ok"], res["not_run_hooks"]), (False, ["pw"]))
            self.assertEqual([h["name"] for h in res["required_hooks"]], ["lint", "pw"])
            self.assertEqual([h["name"] for h in res["hook_results"]], ["lint"])


class TestResourceContention(unittest.TestCase):
    def setUp(self) -> None:
        fast(self)

    def test_waiters_never_fill_the_pool_so_unclaimed_lint_runs_past_them(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("pw1"), jobs.hook("pw2"), jobs.hook("pw3"), jobs.hook("lint", browser=False)])
            build = store.Reservation({"browser": 1}, "build", "branch-a")
            self.assertIsNone(build.poll(CAPS))
            with mock.patch.object(hr, "MAX_PARALLEL_HOOKS", 2), mock.patch.object(hr.os, "cpu_count", return_value=8):
                thread, out = in_thread(lambda: hr.run_harness_hooks(repo, parallel_hooks=True))
                jobs.wait_started("lint")  # three waiters, a two-worker pool: lint still started
                self.assertEqual([jobs.start(n) for n in ("pw1", "pw2", "pw3")], [None, None, None])
                build.close()
                thread.join(60)
            res = out[0]
            self.assertTrue(res["ok"], res)
            spans = sorted((jobs.start(n)[0], jobs.end(n)) for n in ("pw1", "pw2", "pw3"))
            for (_, end), (start, _) in zip(spans, spans[1:], strict=False):
                self.assertLessEqual(end, start)  # one slot: never overlapping
            self.assertEqual(jobs.start("pw1")[0], spans[0][0])  # FIFO in declaration order

    def test_a_claim_queued_behind_a_full_local_pool_keeps_its_place_without_a_slot_and_starts_when_a_worker_frees(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n          port: 1\n")
            caps = {"browser": ("0",), "port": ("0",)}
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint1", browser=False, gated=True), jobs.hook("lint2", browser=False, gated=True),
                                  jobs.hook("pw", gated=True)])
            with mock.patch.object(hr, "MAX_PARALLEL_HOOKS", 2), mock.patch.object(hr.os, "cpu_count", return_value=8):
                thread, out = in_thread(lambda: hr.run_harness_hooks(repo, parallel_hooks=True))
                jobs.wait_started("lint1")
                jobs.wait_started("lint2")  # both workers busy: the wave's claim is queued but cannot start
                later = store.Reservation({"browser": 1}, "later", "other")
                unrelated = store.Reservation({"port": 1}, "unrelated", "other")
                try:
                    # the documented cost: a later claim waits behind it while the slot is idle
                    self.assertEqual(later.poll(lambda: caps)[0]["message"], "Waiting for browser resource: 1 ahead in the queue")
                    for _ in range(5):
                        self.assertEqual(later.poll(lambda: caps), [])  # still the same wait
                        self.assertEqual([(r["hook"], r["label"]) for r in store.live_rows() if r["resource"] == "browser"],
                                         [("pw", None), ("later", None)])  # queued, holding nothing
                    self.assertIsNone(unrelated.poll(lambda: caps))  # another resource is not held up
                    self.assertIsNone(jobs.start("pw"))
                    jobs.go("lint1")  # one local worker frees: the head of the queue starts, and only it
                    jobs.wait_started("pw")
                    self.assertEqual((jobs.start("pw")[1], jobs.end("lint2")), ("0", None))
                    self.assertIsNotNone(later.poll(lambda: caps))
                    jobs.go("pw")
                    until(lambda: later.poll(lambda: caps) is None)  # then the next in line, while lint2 still runs
                    self.assertEqual((later.labels, jobs.end("lint2")), ({"browser": ("0",)}, None))
                finally:
                    for name in ("lint1", "lint2", "pw"):
                        jobs.go(name)
                    thread.join(60)
                    later.close()
                    unrelated.close()
            self.assertTrue(out[0]["ok"], out)

    def test_a_long_slot_wait_keeps_the_live_run_over_the_earlier_pass_until_it_completes(self):
        from datetime import timedelta

        from factonio.trail import live_progress as lp

        pass_ = {"live": False, "repo_slug": "acme-svc", "target_mode": "pr", "pr_number": 7, "branch": None,
                 "ts": "2026-01-01T00:00:00.000000Z", "status": "pass"}
        with isolated_hermes_home() as home, mock.patch.object(store, "WAIT_REFRESH_S", 0.05):
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("e2e")])
            other = store.Reservation({"browser": 1}, "build", "branch-a")
            self.assertIsNone(other.poll(CAPS))
            tracker = lp.LiveCheckTracker.start(workstream="ws", repo="acme/svc", repo_slug="acme-svc", target_mode="pr",
                                                pr_number=7, branch=None, base_branch="main", head_sha="a" * 40,
                                                ci_policy="auto", ci_required=False)

            def shown(later_s: float = 0) -> Any:
                """The one displayed check, read ``later_s`` after the last published report."""
                updated = lp.parse_iso_utc(tracker.snapshot["updated_at"])
                assert updated is not None
                live = lp.read_live_check_progress(["ws"], now=updated + timedelta(seconds=later_s))["ws"]
                [gate] = lp.merge_live_gates([pass_], live)
                return gate

            thread, out = in_thread(lambda: hr.run_harness_hooks(repo, progress_cb=tracker.progress))
            until(lambda: any(h["waiting_message"] for h in shown().get("hooks") or []))
            first = shown()
            until(lambda: shown()["updated_at"] > first["updated_at"])  # an unchanged wait still reports
            self.assertEqual((shown()["hooks"], jobs.start("e2e")), (first["hooks"], None))
            self.assertEqual((shown(lp.MIN_STALE_S + 1)["status"], shown(lp.MIN_STALE_S + 1)["live"]), ("running", True))
            other.close()
            thread.join(60)
            self.assertTrue(out[0]["ok"], out)
            tracker.clear()
            self.assertEqual(shown(), pass_)  # completed: its own receipt decides from here

    def test_an_explicit_reversed_subset_queues_and_runs_in_manifest_order(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            first, middle, last = jobs.hook("first"), jobs.hook("middle"), jobs.hook("last")
            repo = v5_repo(home, [first, middle, last])
            build = store.Reservation({"browser": 1}, "build", "branch-a")
            self.assertIsNone(build.poll(CAPS))
            thread, out = in_thread(lambda: hr.run_harness_hooks(repo, hooks=[last, first], parallel_hooks=True))
            waiting = lambda: [r["hook"] for r in store.live_rows() if r["acquired_at"] is None]  # noqa: E731
            until(lambda: len(waiting()) == 2)
            self.assertEqual(waiting(), ["first", "last"])  # FIFO places taken in manifest order, across the gap
            build.close()
            thread.join(60)
            res = out[0]
            self.assertTrue(res["ok"], res)
            self.assertEqual([r["name"] for r in res["results"]], ["first", "last"])
            self.assertLessEqual(jobs.end("first"), jobs.start("last")[0])
            self.assertIsNone(jobs.start("middle"))

    def test_two_slots_run_two_distinct_labels_and_the_third_waits(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: ['9222', '9223']\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook(n, gated=True) for n in ("a", "b", "c")])
            with mock.patch.object(hr.os, "cpu_count", return_value=8):
                thread, out = in_thread(lambda: hr.run_harness_hooks(repo, parallel_hooks=True))
                jobs.wait_started("a")
                jobs.wait_started("b")
                self.assertEqual({jobs.start("a")[1], jobs.start("b")[1]}, {"9222", "9223"})
                self.assertIsNone(jobs.start("c"))
                jobs.go("a")
                jobs.wait_started("c")
                self.assertEqual(jobs.start("c")[1], jobs.start("a")[1])
                jobs.go("b")
                jobs.go("c")
                thread.join(60)
            self.assertTrue(out[0]["ok"], out[0])

    def test_build_and_verification_in_other_processes_share_one_queue_and_direct_commands_bypass_it(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("verify")])
            code = ("import sys; sys.path.insert(0, sys.argv[1]);"
                    "from factonio.harness.runtime_parts.resource_store import Reservation;"
                    "r = Reservation({'browser': 1}, 'build', 'branch-a');"
                    "r.wait(lambda e: None, lambda: {'browser': ('0',)});"
                    "print('held', flush=True); sys.stdin.read(); r.close()")
            build = subprocess.Popen([sys.executable, "-c", code, str(PLUGIN_ROOT / "src")], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
            assert build.stdout is not None and build.stdin is not None
            self.assertEqual(build.stdout.readline().strip(), "held")
            thread, out = in_thread(lambda: hr.run_harness_hooks(repo))
            until(lambda: any(r["hook"] == "verify" and r["acquired_at"] is None for r in store.live_rows()))
            direct = subprocess.run(jobs.hook("direct")["command"], timeout=60)  # the documented direct command
            self.assertEqual((direct.returncode, jobs.start("direct")[1]), (0, None))
            self.assertIsNone(jobs.start("verify"))
            build.stdin.close()
            build.wait(30)
            build.stdout.close()
            thread.join(60)
            self.assertTrue(out[0]["ok"], out[0])

    def test_an_unclaimed_run_never_needs_a_working_store(self):
        with isolated_hermes_home() as home:
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", browser=False)])
            store.resources_db_path().parent.mkdir(parents=True, exist_ok=True)
            store.resources_db_path().write_bytes(b"broken" * 100)
            self.assertTrue(hr.run_harness_hooks(repo)["ok"])
            claimed = v5_repo(home / "claimed", [jobs.hook("pw")])
            res = hr.run_harness_hooks(claimed)
            self.assertEqual((res["ok"], res["results"]), (False, []))
            self.assertIn("shared resource slots unavailable", res["error"])
            self.assertIsNone(jobs.start("pw"))


class TestResourceRecovery(unittest.TestCase):
    def setUp(self) -> None:
        fast(self)

    def test_removing_busy_slots_drains_them_and_they_count_toward_the_limit_until_released(self):
        from factonio.projections.repos import save_resources

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: ['0', '1']\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("pw", gated=True)])
            keep = store.Reservation({"browser": 1}, "keep", "other")
            self.assertIsNone(keep.poll(lambda: {"browser": ("0", "1")}))
            drain = store.Reservation({"port": 1}, "drain", "other")  # a port the owner retired earlier
            self.assertIsNone(drain.poll(lambda: {"port": ("4107",)}))
            thread, out = in_thread(lambda: hr.run_harness_hooks(repo))
            jobs.wait_started("pw")
            self.assertEqual(jobs.start("pw")[1], "1")
            edit = {"resources": {"browser": ["0"]}}
            preview = save_resources({**edit, "confirmed": False})
            self.assertEqual((preview["ok"], preview["confirm"]["affected"]), (False, [{"name": "browser", "labels": ["1"]}]))
            self.assertIn("'1'", (home / "config.yaml").read_text())  # a preview writes nothing
            saved = save_resources({**edit, "revision": preview["confirm"]["revision"], "confirmed": True})
            browser = next(i for i in saved["resources"]["items"] if i["name"] == "browser")
            self.assertEqual((saved["ok"], browser["slots"], browser["in_use"], browser["retiring"]), (True, ["0"], 2, ["1"]))
            keep.close()  # label 0 is free, but the draining label 1 still fills the new limit of one
            later = store.Reservation({"browser": 1}, "later", "x")
            try:
                self.assertEqual(later.poll(lambda: {"browser": ("0",)})[0]["message"],
                                 "Waiting for browser resource: 1 removed slot is still in use; it frees up as those "
                                 "hooks end")
                self.assertIsNone(jobs.end("pw"))
                jobs.go("pw")  # the drained job runs to completion, never stopped
                thread.join(60)
                pw = out[0]["results"][0]
                self.assertEqual((pw["ok"], pw["resources"]), (True, {"browser": ["1"]}), pw)
                self.assertIsNotNone(jobs.end("pw"))
                self.assertIsNone(later.poll(lambda: {"browser": ("0",)}))
                self.assertEqual(later.labels, {"browser": ("0",)})
                self.assertEqual(sorted(r["hook"] for r in store.live_rows()), ["drain", "later"])  # removed: gone
            finally:
                later.close()
                drain.close()

    def test_a_nested_run_that_needs_its_outer_hooks_slot_fails_instead_of_hanging(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            inner = v5_repo(home, [jobs.hook("nested")])
            nested = ("import sys, json; sys.path.insert(0, sys.argv[1]);"
                      "from factonio.harness.runtime_parts import resource_store as s; s.POLL_INTERVAL_S = 0.02;"
                      f"{NESTED_APPROVAL_STUB}\n"
                      "    from factonio.harness.runtime import run_harness_hooks; import factonio.harness.runtime as r\n"
                      "    r.POLL_INTERVAL_S = 0.02\n"
                      "    res = run_harness_hooks(sys.argv[2])\n"
                      "print(json.dumps(res['results'][0].get('deadlock')))")
            outer = {"name": "outer", "kind": "custom", "resources": {"browser": 1},
                     "command": [sys.executable, "-c", nested, str(PLUGIN_ROOT / "src"), str(inner)]}
            outer_repo = v5_repo(home / "outer", [outer])
            env = {"PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT)])}
            with mock.patch.dict(os.environ, env):
                res = hr.run_harness_hooks(outer_repo)
            out = res["results"][0]
            self.assertTrue(out["ok"], out)
            self.assertIn("Shared resources would deadlock: outer", out["stdout"])
            self.assertIsNone(jobs.start("nested"))

    def test_an_exclusive_hooks_nested_claim_passes_a_claimant_waiting_for_the_host_lock(self):
        # A holds the exclusive host lock and its command runs a nested managed hook claiming the only browser; B,
        # a shared claimant queued first, must not take the slot and then wait for A's lock (a mixed-lock cycle)
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            inner = v5_repo(home, [jobs.hook("nested")])
            nested = ("import sys, json, pathlib, time; sys.path.insert(0, sys.argv[1]);"
                      "gate = pathlib.Path(sys.argv[3]); gate.with_suffix('.held').write_text('')\n"
                      "while not gate.exists(): time.sleep(0.02)\n"
                      "from factonio.harness.runtime_parts import resource_store as s; s.POLL_INTERVAL_S = 0.02\n"
                      f"{NESTED_APPROVAL_STUB}\n"
                      "    from factonio.harness.runtime import run_harness_hooks; import factonio.harness.runtime as r\n"
                      "    r.POLL_INTERVAL_S = 0.02\n"
                      "    res = run_harness_hooks(sys.argv[2])\n"
                      "print(json.dumps(res['results'][0]['ok']))")
            outer = {"name": "outer", "kind": "custom", "exclusive": True,
                     "command": [sys.executable, "-c", nested, str(PLUGIN_ROOT / "src"), str(inner), str(home / "go")]}
            a_repo = v5_repo(home / "a", [outer])
            b_repo = v5_repo(home / "b", [jobs.hook("b")])
            env = {"PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT)])}
            with mock.patch.dict(os.environ, env):
                a, a_out = in_thread(lambda: hr.run_harness_hooks(a_repo))
                until(lambda: (home / "go.held").exists())  # A's command runs under the exclusive lock
                b, b_out = in_thread(lambda: hr.run_harness_hooks(b_repo))
                until(lambda: any(r["hook"] == "b" for r in store.live_rows()))
                time.sleep(0.2)  # B polls several times
                self.assertEqual([r["hook"] for r in store.live_rows() if r["acquired_at"] is not None], [])
                (home / "go").write_text("")
                a.join(60)
                b.join(60)
            self.assertFalse(a.is_alive() or b.is_alive(), "the runs deadlocked")
            outer_res, b_res = a_out[0]["results"][0], b_out[0]["results"][0]
            self.assertEqual((outer_res["ok"], outer_res["stdout"].strip()), (True, "true"), outer_res)
            self.assertEqual((b_res["ok"], b_res["resources"]), (True, {"browser": ["0"]}), b_res)
            self.assertLess(jobs.end("nested"), jobs.start("b")[0])  # the nested hook ran first, then B
            self.assertEqual(b_res["host"]["lock"], "shared")

    def test_a_lost_runner_with_a_live_child_never_overlaps_and_recovers_after_it_exits(self):
        # the runner's hook command starts a child in a new session that outlives the command and the runner until released
        with isolated_hermes_home() as home:
            release = home / "release"
            child_code = (f"import os, pathlib, time; os.setsid(); go = pathlib.Path({str(release)!r}); end = time.time() + 60\n"
                          "while not go.exists() and time.time() < end: time.sleep(0.02)")
            launch = (f"import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', {child_code!r}], close_fds=False, "
                      "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)")
            code = ("import os, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]);"
                    "from factonio.foundation.git_cli import run_process_captured;"
                    "from factonio.harness.runtime_parts.resource_store import Reservation;"
                    "r = Reservation({'browser': 1}, 'h', 'r'); r.poll(lambda: {'browser': ('0',)})\n"
                    "with r.running(): out = run_process_captured([sys.executable, '-c', sys.argv[2]], Path.cwd(), 30, {})\n"
                    "print(out['stdout'].strip(), flush=True); os._exit(0)")
            out = subprocess.run([sys.executable, "-c", code, str(PLUGIN_ROOT / "src"), launch], capture_output=True,
                                 text=True, timeout=60)
            child = int(out.stdout.strip())
            later = store.Reservation({"browser": 1}, "b", "svc")
            try:
                self.assertIsNotNone(later.poll(CAPS))  # the child still uses label 0
                release.touch()
                until(lambda: later.poll(CAPS) is None, timeout=30)
                with self.assertRaises(ProcessLookupError):
                    os.kill(child, 0)
            finally:
                release.touch()
                later.close()

    def test_standalone_run_hooks_refuses_loosened_claims_and_invalid_plans_before_any_command(self):
        from factonio.harness import harness_run_hooks

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [{**jobs.hook("pw"), "resources": {"browser": 2}}])
            path = repo / ".factonio" / "harness.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            owned = {"root": repo, "approval_key": "k", "label": "svc"}
            with mock.patch("factonio.harness.check.owned_worktree", return_value=owned), \
                    mock.patch("factonio.harness.check.owned_label", return_value="svc"):
                path.write_text(json.dumps({**data, "hooks": [jobs.hook("pw")]}), encoding="utf-8")
                res = harness_run_hooks(repo)
                self.assertEqual((res["ok"], res["refused"]), (False, True), res)
                self.assertEqual(res["gate_loosening"][0].split(" (vs")[0],
                                 "Gate loosening: hook 'pw' lowers `resources.browser` from 2 to 1")
                path.write_text(json.dumps({**data, "schema_version": 4}), encoding="utf-8")
                res = harness_run_hooks(repo)
                self.assertEqual((res["ok"], res["refused"]), (False, True), res)
                self.assertIn("requires a schema_version 5 harness.json", res["error"])
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    harness_run_hooks(repo, names=["nope"])
            self.assertIsNone(jobs.start("pw"))
            self.assertEqual(store.live_rows(), [])

    def test_a_committed_claim_follows_its_command_through_renames_and_aliases(self):
        from factonio.harness import harness_run_hooks
        from factonio.harness.loosening import detect_harness_gate_loosening

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 2\n")
            jobs = Jobs(home)
            e2e = {**jobs.hook("e2e", optional=True), "resources": {"browser": 2}}
            twin = jobs.hook("twin", browser=False)  # committed unclaimed with the same command: its own floor only
            twin["command"] = e2e["command"]
            repo = v5_repo(home, [jobs.hook("lint", browser=False), e2e, twin])
            _git(repo, "update-ref", "refs/heads/main", "HEAD")
            path = repo / ".factonio" / "harness.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            lint, _, twin = data["hooks"]
            renamed = {k: v for k, v in e2e.items() if k != "resources"} | {"name": "ui"}

            def findings(hooks: list[dict[str, Any]]) -> list[str]:
                path.write_text(json.dumps({**data, "hooks": hooks}), encoding="utf-8")
                return [f.split(" (vs")[0] for f in detect_harness_gate_loosening(repo, "main")["findings"]]

            ui = "Gate loosening: hook 'ui' runs the committed command of hook 'e2e' but "
            self.assertEqual(findings([lint, renamed, twin]), [ui + "removes its committed `resources.browser` (2)"])
            self.assertEqual(findings([lint, e2e, twin, renamed]), [ui + "removes its committed `resources.browser` (2)"])
            self.assertEqual(findings([lint, {**renamed, "resources": {"browser": 1}}, twin]),
                             [ui + "lowers `resources.browser` from 2 to 1"])
            for claim in (2, 3):  # an unchanged or raised claim under the new name is no loosening
                self.assertEqual(findings([lint, {**renamed, "resources": {"browser": claim}}, twin]), [], claim)
            self.assertEqual(findings([lint, e2e, twin]), [])
            owned = {"root": repo, "approval_key": "k", "label": "svc"}
            path.write_text(json.dumps({**data, "hooks": [lint, renamed, twin]}), encoding="utf-8")
            with mock.patch("factonio.harness.check.owned_worktree", return_value=owned), \
                    mock.patch("factonio.harness.check.owned_label", return_value="svc"):
                res = harness_run_hooks(repo, ["ui"], base_ref="main")  # the selected subset cannot mask it
            self.assertEqual((res["ok"], res["refused"], res["ran"]), (False, True, 0), res)
            self.assertIn(ui + "removes its committed `resources.browser` (2)", res["error"])
            self.assertEqual((jobs.start("e2e"), jobs.start("ui"), store.live_rows()), (None, None, []))


def printed(action: str, res: dict[str, Any]) -> list[str]:
    from factonio.entrypoints.commands_harness import print_harness

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        print_harness(action, res)
    return buf.getvalue().splitlines()


class TestResourceClaimRange(unittest.TestCase):
    """A claim the store cannot record is refused with its whole plan; any other one above capacity waits."""

    def setUp(self) -> None:
        fast(self)

    def test_an_unrepresentable_claim_refuses_the_plan_before_anything_runs_or_queues(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home, approval_stub():
            write_resources(home, "        resources:\n          browser: 1\n          db: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", browser=False),
                                  {**jobs.hook("pw"), "resources": {"browser": 1, "db": 2 ** 63}}])
            res = check_harness(str(repo), run_hooks=True)
            self.assertEqual((res["ok"], res["hook_results"]), (False, None), res)
            self.assertIn("resources.db is too large: at most 9223372036854775807", " ".join(res["errors"]))
            for names in (None, ["lint"]):  # a valid-looking subset cannot mask it
                with self.assertRaisesRegex(ValueError, "resources.db is too large"):
                    hr.run_harness_hooks(repo, names=names)
            self.assertEqual((jobs.start("lint"), jobs.start("pw"), store.resources_db_path().exists()), (None, None, False))

    def test_the_board_names_a_claim_as_the_runner_does(self):
        from factonio.harness import harness_resources

        with isolated_hermes_home() as home:
            repo = v5_repo(home, [{"name": " pw ", "command": "true", "resources": {"browser": 1}}])
            with mock.patch("factonio.harness.check.owned_worktree", return_value={"root": repo}), \
                    mock.patch("factonio.harness.check.owned_label", return_value="svc"):
                self.assertEqual(harness_resources(repo)["claims"], {"pw": {"browser": 1}})

    def test_a_multi_resource_claim_above_capacity_waits_without_holding_the_slot_it_could_take(self):
        with isolated_hermes_home():
            capacity = lambda: {"browser": ("0",), "db": ("0",)}  # noqa: E731
            for count in (4097, 2 ** 63 - 1):
                with self.subTest(count=count):
                    big = store.Reservation({"browser": 1, "db": count}, "big", "svc")
                    [event] = big.poll(capacity)
                    self.assertEqual((event["resource"], event["needed"], big.labels), ("db", count, {}))
                    small = store.Reservation({"browser": 1}, "small", "svc")
                    self.assertIsNone(small.poll(capacity))
                    self.assertEqual(small.labels, {"browser": ("0",)})
                    small.close()
                    big.close()
                    self.assertEqual(store.live_rows(), [])


class TestResourceCliOutput(unittest.TestCase):
    """The human-readable `harness run-hooks` / `harness resources` output of real results."""

    def setUp(self) -> None:
        fast(self)

    def owned(self, repo: Path) -> Any:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("factonio.harness.check.owned_worktree",
                                       return_value={"root": repo, "approval_key": "k"}))
        stack.enter_context(mock.patch("factonio.harness.check.owned_label", return_value="svc"))
        return stack

    def test_run_hooks_lists_held_slots_failures_not_run_hooks_and_refusals(self):
        from factonio.harness import harness_run_hooks

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("pw", 1, code=3), jobs.hook("later", 2, browser=False)])
            with self.owned(repo):
                res = harness_run_hooks(repo)
                lines = printed("run-hooks", res)
                self.assertEqual(lines[0], "FAIL: svc hooks")
                self.assertRegex(lines[1], r"^  \[FAIL\] pw \(exit 3; [\d.]+s; held browser=0 after [\d.]+s wait\)$")
                self.assertEqual(lines[2:], ["  [NOT RUN] later"])
                pw = {**res["results"][0], "ok": True}
                again = printed("run-hooks", {**res, "ok": True, "results": [pw], "not_run": [], "warnings": ["slow cache"]})
                self.assertEqual(again[0], "OK: svc hooks")
                self.assertRegex(again[1], r"^  \[OK  \] pw \(exit 3; [\d.]+s; held browser=0 after [\d.]+s wait\)$")
                self.assertEqual(again[2:], ["  Warning: slow cache"])
                path = repo / ".factonio" / "harness.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                path.write_text(json.dumps({**data, "hooks": [jobs.hook("pw", 1, code=3, browser=False),
                                                              *data["hooks"][1:]]}), encoding="utf-8")
                res = harness_run_hooks(repo)
            lines = printed("run-hooks", res)
            self.assertEqual(len(lines), 1, lines)
            self.assertRegex(lines[0], r"^REFUSED: svc hooks: gate loosening vs HEAD, nothing was run: Gate loosening: "
                                       r"hook 'pw' removes its committed `resources.browser` \(1\) \(vs [0-9a-f]+\)$")
            self.assertEqual(printed("run-hooks", {"repo": "svc", "ok": True, "results": [
                {"name": "lint", "ok": True, "exit_code": 0, "duration_s": 0.1}]}),
                ["OK: svc hooks", "  [OK  ] lint (exit 0; 0.1s)"])

    def test_resources_lists_capacity_holders_retiring_slots_the_queue_claims_and_errors(self):
        from factonio.harness import harness_resources

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 2\n")
            repo = v5_repo(home, [{"name": "pw", "kind": "custom", "command": "true", "resources": {"browser": 1}}])
            with self.owned(repo):
                self.assertEqual(printed("resources", harness_resources(repo)),
                                 ["browser: 0 of 2 slots in use, 0 queued", "claim: pw browser=1"])
                caps = lambda: {"browser": ("0", "1")}  # noqa: E731
                with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_a"}):
                    a = store.Reservation({"browser": 1}, "a", "svc")
                b = store.Reservation({"browser": 1}, "b", "other")
                self.assertIsNone(a.poll(caps))
                self.assertIsNone(b.poll(caps))
                with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_c"}):
                    c = store.Reservation({"browser": 1}, "c", "svc")
                d = store.Reservation({"browser": 1}, "d", "svc")
                write_resources(home, "        resources:\n          browser: 1\n")  # label 1 now retires
                try:
                    self.assertEqual(printed("resources", harness_resources(repo)), [
                        "browser: 2 of 1 slots in use, 2 queued", "  slot 0: svc a (card t_a)",
                        "  slot 1: other b (retiring)", "  queued: svc c needs 1 (card t_c)", "  queued: svc d needs 1",
                        "claim: pw browser=1"])
                    write_resources(home, "        resources: 3\n")
                    res = harness_resources(repo)
                    self.assertFalse(res["ok"])
                    lines = printed("resources", res)
                    self.assertTrue(lines[0].startswith("FAIL: svc resources: "), lines)
                    self.assertEqual(lines[1:], ["claim: pw browser=1"])
                finally:
                    for r in (a, b, c, d):
                        r.close()


class TestRunnerErrorsNeverPass(unittest.TestCase):
    """A runner error (here an unusable slot store, before or between completions) fails `check --run-hooks` and
    `init --force --prove` like a failed required hook, with rollback; valid unclaimed and optional-failure runs pass."""

    def setUp(self) -> None:
        fast(self)

    @staticmethod
    def broken() -> None:
        store.resources_db_path().parent.mkdir(parents=True, exist_ok=True)
        store.resources_db_path().write_bytes(b"broken" * 100)

    def test_check_run_hooks_fails_on_a_runner_error_and_passes_its_controls(self):
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            claimed = v5_repo(home / "claimed", [jobs.hook("pw")])
            partial = v5_repo(home / "partial", [jobs.hook("lint", 1, browser=False), jobs.hook("e2e", 2)])
            unclaimed = v5_repo(home / "unclaimed", [jobs.hook("unit", browser=False)])
            optional = v5_repo(home / "optional", [jobs.hook("flaky", code=1, optional=True), jobs.hook("ok", browser=False)])
            res = check_harness(str(optional), run_hooks=True)  # valid store: an optional failure stays a warning
            self.assertEqual((res["ok"], res["hook_results"]["ran"]), (True, 2), res["errors"])
            self.assertTrue(any("Optional hook 'flaky'" in w for w in res["warnings"]), res["warnings"])
            self.broken()
            for repo, ran in ((claimed, 0), (partial, 1)):
                with self.subTest(repo=repo.parent.name):
                    res = check_harness(str(repo), run_hooks=True)
                    self.assertEqual((res["ok"], res["hook_results"]["ok"], res["hook_results"]["ran"],
                                      res["hook_results"]["failed_required"]), (False, False, ran, []))
                    self.assertTrue(any(e.startswith("Hook run failed: shared resource slots unavailable")
                                        for e in res["errors"]), res["errors"])
            self.assertIsNone(jobs.start("pw"))
            self.assertIsNone(jobs.start("e2e"))
            self.assertIsNotNone(jobs.start("lint"))
            res = check_harness(str(unclaimed), run_hooks=True)  # no claim: the broken store is never touched
            self.assertTrue(res["ok"], res["errors"])

    def test_init_force_prove_rolls_back_and_records_a_failed_proof_on_a_runner_error(self):
        from factonio.harness import bootstrap_verify_harness
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("pw")])
            before = {p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}
            self.broken()
            res = bootstrap_verify_harness(str(repo), force=True, prove=True)
            self.assertEqual((res["ok"], res["written"], res["rolled_back"]), (False, False, True), res)
            self.assertIn("Hook run failed: shared resource slots unavailable", res["error"])
            self.assertEqual({p.name: p.read_bytes() for p in (repo / ".factonio").iterdir()}, before)
            self.assertIsNone(jobs.start("pw"))
            results = [r.get("result") for r in query_decisions(phase="harness")]
            self.assertIn("proof_failed", results)
            self.assertNotIn("overwritten", results)
            store.resources_db_path().unlink()  # control: a usable store proves the same plan
            res = bootstrap_verify_harness(str(repo), force=True, prove=True)
            self.assertTrue(res["ok"] and res["proof"]["ok"], res.get("error"))
            self.assertIsNotNone(jobs.start("pw"))


class TestEveryHookAccountedOnRunErrors(unittest.TestCase):
    """A runner or slot-store error names every selected hook that never completed, once, in manifest order, as
    ``not_run`` (Mechanical ``not_run_hooks`` and the saved receipt too), never as a result, with the error kept."""

    def setUp(self) -> None:
        fast(self)

    def plan(self, home: Path, jobs: Jobs) -> Path:
        return v5_repo(home, [jobs.hook("lint", 1, browser=False), jobs.hook("browser", 2), jobs.hook("later", 3)])

    def assert_accounted(self, res: dict[str, Any], done: list[str], unfinished: list[str], error: str) -> None:
        self.assertEqual((res["ok"], res["ran"], [r["name"] for r in res["results"]], res.get("not_run")),
                         (False, len(done), done, unfinished), res)
        self.assertTrue(res["error"].startswith(error), res["error"])

    def test_a_store_error_after_lint_names_browser_and_later_as_not_run_everywhere(self):
        from factonio.harness import run_mechanical_checks, run_mechanical_verify_local
        from factonio.orchestrator.mechanical_verify import mv_receipt
        from tests._harness_fixtures import approve_test_repo

        for parallel in (False, True):
            with self.subTest(parallel=parallel), isolated_hermes_home() as home:
                write_resources(home, "        resources:\n          browser: 1\n")
                jobs = Jobs(home)
                repo = self.plan(home, jobs)
                TestRunnerErrorsNeverPass.broken()
                res = hr.run_harness_hooks(repo, parallel_hooks=parallel)
                self.assert_accounted(res, ["lint"], ["browser", "later"], "shared resource slots unavailable")
                self.assertEqual((jobs.start("browser"), jobs.start("later")), (None, None))  # never started
                self.assertIsNotNone(jobs.end("lint"))
                mechanical = run_mechanical_checks(str(repo))
                self.assertEqual((mechanical["ok"], mechanical["not_run_hooks"]), (False, ["browser", "later"]))
                self.assertEqual([h["name"] for h in mechanical["hook_results"]], ["lint"])
        with isolated_hermes_home() as home:  # the pinned verification and its saved receipt
            write_resources(home, "        resources:\n          browser: 1\n")
            repo = self.plan(home, Jobs(home))
            head = str(hr.head_commit(repo))
            approve_test_repo(repo)
            TestRunnerErrorsNeverPass.broken()
            mv = run_mechanical_verify_local(str(repo), head_sha=head, base_ref=head)
            self.assertEqual((mv["mechanical_checks"]["status"], mv["not_run_hooks"]), ("fail", ["browser", "later"]))
            self.assertEqual([h["name"] for h in mv["hook_results"]], ["lint"])
            self.assertIn("Not run (the hook run stopped on an error): browser, later", mv["public_errors"])
            self.assertFalse(any("earlier batch" in e for e in mv["public_errors"]), mv["public_errors"])
            saved = mv_receipt({"target_mode": "local", "full_repo": "acme/svc", "head_sha": head, "pr": None,
                                "branch": "b", "base_branch": "main", "unit": None},
                               {"status": "pass", "ok": True, "ran": True}, mv)
            self.assertEqual((saved["status"], saved["not_run_hooks"]), ("fail", ["browser", "later"]))

    def test_zero_completions_and_a_runner_error_name_every_unfinished_hook(self):
        from factonio.foundation.ports import EnvRunnerError

        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("browser", 1), jobs.hook("lint", 2, browser=False), jobs.hook("later", 3)])
            TestRunnerErrorsNeverPass.broken()
            self.assert_accounted(hr.run_harness_hooks(repo), [], ["browser", "lint", "later"],
                                  "shared resource slots unavailable")
            self.assertEqual([jobs.start(n) for n in ("browser", "lint", "later")], [None, None, None])
        with isolated_hermes_home() as home:  # a session failure on the second hook, after lint completed
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = self.plan(home, jobs)
            real = hr._execute_hook

            def failing(hook: dict[str, Any], *args: Any, **kwargs: Any) -> dict[str, Any]:
                if hook["name"] == "browser":
                    raise EnvRunnerError("runtime died")
                return real(hook, *args, **kwargs)

            with mock.patch.object(hr, "_execute_hook", failing):
                res = hr.run_harness_hooks(repo)
            self.assert_accounted(res, ["lint"], ["browser", "later"], "Harness runtime session failed (runtime died)")
            self.assertIsNone(jobs.start("later"))

    def test_controls_a_healthy_run_and_a_batch_stop_keep_their_accounting(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            res = hr.run_harness_hooks(self.plan(home, jobs), parallel_hooks=True)
            self.assertEqual((res["ok"], res["ran"], [r["name"] for r in res["results"]], "not_run" in res),
                             (True, 3, ["lint", "browser", "later"], False), res)
        with isolated_hermes_home() as home:  # a required failure: only later batches, with no run error
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", 1, browser=False, code=1), jobs.hook("browser", 2),
                                  jobs.hook("later", 3)])
            res = hr.run_harness_hooks(repo)
            self.assertEqual((res["ok"], res["failed_required"], res["not_run"], "error" in res),
                             (False, ["lint"], ["browser", "later"], False), res)
            self.assertEqual(hr.not_run_reason(res), "a required hook failed in an earlier batch")


class TestExportedRunnerParity(unittest.TestCase):
    """The exported `run_harness_hooks` itself, not only `harness run-hooks`, refuses before any work a corrupt
    complete plan, a substituted command under a declared name and a weakened unselected committed claim."""

    def setUp(self) -> None:
        fast(self)

    def test_duplicate_batch_or_resources_keys_never_fall_back_to_a_markdown_pass(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            lint = jobs.hook("lint", 1)
            repo = v5_repo(home, [lint])
            path = repo / ".factonio" / "harness.json"
            text = path.read_text(encoding="utf-8")
            for key, value in (("batch", "1"), ("resources", json.dumps({"browser": 1}))):
                with self.subTest(key=key):
                    path.write_text(text.replace(f'"{key}": ', f'"{key}": {value}, "{key}": ', 1), encoding="utf-8")
                    twice = f"a hook declares `{key}` more than once"
                    self.assertEqual(hr.discover_harness(repo)["manifest"], None)
                    for hooks in (None, [lint]):  # the discovered plan, or explicit hooks run against it
                        with self.assertRaisesRegex(ValueError, twice):
                            hr.run_harness_hooks(repo, hooks=hooks)
                    self.assertIsNone(jobs.start("lint"))
            path.write_text(text, encoding="utf-8")  # control: the same plan without the duplicate runs lint once
            res = hr.run_harness_hooks(repo)
            self.assertEqual((res["ok"], res["ran"], [r["name"] for r in res["results"]]), (True, 1, ["lint"]), res)

    def test_an_explicit_copy_of_a_claimed_command_under_an_unclaimed_name_never_runs(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 2\n")
            jobs = Jobs(home)
            lint, e2e = jobs.hook("lint", browser=False, code=1), {**jobs.hook("e2e"), "resources": {"browser": 2}}
            repo = v5_repo(home, [lint, e2e])
            copy = {k: v for k, v in e2e.items() if k != "resources"} | {"name": "lint"}
            with self.assertRaisesRegex(ValueError, "'lint' must run exactly the command"):
                hr.run_harness_hooks(repo, hooks=[copy])
            self.assertEqual((jobs.start("e2e"), jobs.start("lint"), store.resources_db_path().exists()),
                             (None, None, False))
            res = hr.run_harness_hooks(repo, hooks=[lint])  # control: the declared lint itself runs, and fails
            self.assertEqual((res["ok"], res["failed_required"]), (False, ["lint"]), res)
            res = hr.run_harness_hooks(repo, hooks=[e2e])  # and the declared e2e under its claim
            self.assertEqual((res["ok"], res["results"][0]["resources"]), (True, {"browser": ["0", "1"]}), res)

    def test_an_unclaimed_harness_keeps_its_approved_ad_hoc_hooks(self):
        with isolated_hermes_home() as home:
            jobs = Jobs(home)
            repo = v5_repo(home, [jobs.hook("lint", browser=False, code=1)])
            ad_hoc = {**jobs.hook("other", browser=False), "name": "lint"}
            res = hr.run_harness_hooks(repo, hooks=[ad_hoc])  # no claim to weaken: the v3/v4 contract holds
            self.assertEqual((res["ok"], res["ran"]), (True, 1), res)

    def test_a_named_subset_refuses_a_lowered_unselected_committed_claim_before_any_work(self):
        with isolated_hermes_home() as home:
            write_resources(home, "        resources:\n          browser: 2\n")
            jobs = Jobs(home)
            lint, e2e = jobs.hook("lint", browser=False), {**jobs.hook("e2e"), "resources": {"browser": 2}}
            repo = v5_repo(home, [lint, e2e])
            _git(repo, "update-ref", "refs/heads/main", "HEAD")
            path = repo / ".factonio" / "harness.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            lowered = "Gate loosening: hook 'e2e' lowers `resources.browser` from 2 to 1"
            path.write_text(json.dumps({**data, "hooks": [lint, {**e2e, "resources": {"browser": 1}}]}),
                            encoding="utf-8")
            for base in ("main", None):
                with self.subTest(base=base), self.assertRaisesRegex(ValueError, f"nothing was run: {lowered}"):
                    hr.run_harness_hooks(repo, names=["lint"], base_ref=base)
            self.assertEqual((jobs.start("lint"), store.resources_db_path().exists()), (None, False))
            for claim in (2, 3):  # controls: an unchanged or raised claim leaves the valid subset runnable
                with self.subTest(claim=claim):
                    path.write_text(json.dumps({**data, "hooks": [lint, {**e2e, "resources": {"browser": claim}}]}),
                                    encoding="utf-8")
                    res = hr.run_harness_hooks(repo, names=["lint"], base_ref="main")
                    self.assertEqual((res["ok"], [r["name"] for r in res["results"]]), (True, ["lint"]), res)
            self.assertEqual(store.resources_db_path().exists(), False)  # the subset never touched the store

class TestHolderRepositoryLabels(unittest.TestCase):
    """Slot holders and waiters are shown under their registered repository, never the checkout directory:
    Mechanical Verification runs every repository from a private copy named ``wt``."""

    def setUp(self) -> None:
        fast(self)

    def test_a_build_and_a_mechanical_verification_of_two_repositories_show_their_own_names(self):
        from factonio.harness import run_mechanical_verify_local
        from factonio.harness.approval import approval_label
        from factonio.projections.repos import resources_board
        from factonio.repos import add_repo

        with isolated_hermes_home() as home, mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": ""}):
            write_resources(home, "        resources:\n          browser: 1\n")
            jobs = Jobs(home)
            web = v5_repo(home / "web", [jobs.hook("hold", gated=True)])
            api = v5_repo(home / "api", [jobs.hook("e2e")])
            add_repo("acme/web", local_path=str(web), clone=False, inspect_remote=False)
            add_repo("acme/api", local_path=str(api), clone=False, inspect_remote=False)
            self.assertEqual((approval_label("repo:acme-web"), approval_label(f"path:{web}"), approval_label("x")),
                             ("acme/web", web.name, None))  # a path key shows its directory name, never the path
            build, built = in_thread(lambda: hr.run_harness_hooks(web, approval_key="repo:acme-web"))
            jobs.wait_started("hold")
            head = str(hr.head_commit(api))
            verify, verified = in_thread(lambda: run_mechanical_verify_local("acme/api", head_sha=head, base_ref=head))
            rows = until(lambda: (r := store.live_rows()) and len(r) == 2 and r)
            self.assertEqual(sorted((r["hook"], r["repo"], r["card_id"], r["acquired_at"] is None) for r in rows),
                             [("e2e", "acme/api", None, True), ("hold", "acme/web", None, False)])
            board = resources_board({"resources": {"browser": 1}})
            item = board["items"][0]
            self.assertEqual((item["slots"][0]["holder"]["repo"], [q["repo"] for q in item["queue"]]),
                             ("acme/web", ["acme/api"]))
            self.assertNotIn(str(home), json.dumps(board))
            self.assertNotIn('"wt"', json.dumps(board))
            jobs.go("hold")
            build.join(60)
            verify.join(120)
            self.assertTrue(built[0]["ok"], built)
            self.assertEqual([h["name"] for h in verified[0]["hook_results"]], ["e2e"], verified[0])
            self.assertIsNotNone(jobs.start("e2e"))

if __name__ == "__main__":
    unittest.main()
