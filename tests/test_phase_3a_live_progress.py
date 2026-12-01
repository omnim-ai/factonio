"""Live Phase 3a progress snapshots, receipt timings and the ``GET /cards`` live merge.

Pure contracts: `formal_verification` timing normalization (``duration_s`` / ``timeout_s``), `trail.live_progress`
snapshot normalization, progress events, staleness and the receipt-vs-live merge. Shells: atomic snapshot files
(read-only reads, symlink / malformed / dead-writer / stale fail-closed), harness ``progress_cb`` emission, and the
`orchestrator.run_deterministic_verify` lifecycle (published while running, always removed, timings persisted).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_phase_3a_core import LAYER_A, SHA, _ci, _receipt
from tests.test_phase_3a_gate import TENANT, _feature_repo, _register
from tests.test_verify_harness import _make_repo

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    from factonio.trail.live_progress import iso_utc

    return iso_utc(dt)


def _snap(**over: Any) -> dict[str, Any]:
    from factonio.trail.live_progress import new_live_snapshot

    kw: dict[str, Any] = {"tenant": "t1", "repo": "acme-sample", "repo_slug": "acme-sample", "target_mode": "pr",
                          "pr_number": 7, "branch": None, "base_branch": "main", "head_sha": SHA, "ci_policy": "auto",
                          "ci_required": False, "writer_pid": os.getpid(), "now_iso": _iso(NOW)}
    kw.update(over)
    return new_live_snapshot(**kw)


def _planned(*hooks: tuple[str, str, bool, int]) -> dict[str, Any]:
    return {"event": "hooks_planned",
            "hooks": [{"name": n, "kind": k, "optional": o, "timeout_s": t} for n, k, o, t in hooks]}


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


class TestReceiptTimings(unittest.TestCase):
    def test_valid_timings_are_kept_and_rounded(self):
        hooks = [{"name": "arch", "kind": "architecture", "ok": True, "duration_s": 1.23456, "timeout_s": 120},
                 {"name": "props", "kind": "property_test", "ok": True, "duration_s": 0, "timeout_s": 600}]
        rec = _receipt(duration_s=12.3456, hook_results=hooks, local_layer_a={**LAYER_A, "duration_s": 9.5},
                       formal_spec={"status": "pass", "in_sync": True, "checked": True, "hook_count": 1,
                                    "stale_count": 0, "errors": [], "duration_s": 2},
                       ci_gate={**_ci(), "duration_s": 0.25})
        self.assertEqual(rec["duration_s"], 12.346)
        self.assertEqual((rec["local_layer_a"]["duration_s"], rec["formal_spec"]["duration_s"],
                          rec["ci_gate"]["duration_s"]), (9.5, 2.0, 0.25))
        self.assertEqual(rec["hook_results"], [
            {"name": "arch", "kind": "architecture", "ok": True, "duration_s": 1.235, "timeout_s": 120},
            {"name": "props", "kind": "property_test", "ok": True, "duration_s": 0.0, "timeout_s": 600}])
        self.assertEqual(rec["status"], "pass")

    def test_invalid_or_absent_timings_are_omitted_and_legacy_receipts_are_unchanged(self):
        legacy = _receipt()
        for key in ("local_layer_a", "formal_spec", "ci_gate"):
            self.assertNotIn("duration_s", legacy[key])
        self.assertNotIn("duration_s", legacy)
        for bad in (float("nan"), float("inf"), -1, -0.001, True, False, "3", None, [1], {"s": 1}):
            hooks = [{"name": "arch", "kind": "architecture", "ok": True, "duration_s": bad, "timeout_s": bad},
                     {"name": "props", "kind": "property_test", "ok": True}]
            rec = _receipt(duration_s=bad, hook_results=hooks, local_layer_a={**LAYER_A, "duration_s": bad},
                           ci_gate={**_ci(), "duration_s": bad})
            self.assertNotIn("duration_s", rec, bad)
            self.assertNotIn("duration_s", rec["local_layer_a"], bad)
            self.assertNotIn("duration_s", rec["ci_gate"], bad)
            self.assertEqual(rec["hook_results"][0], {"name": "arch", "kind": "architecture", "ok": True}, bad)
            self.assertEqual({k: v for k, v in rec.items()}, {**legacy, "hook_results": rec["hook_results"]}, bad)
        for bad_timeout in (0, -5, 1.5, 120.0, True, "120"):
            hooks = [{"name": "arch", "kind": "architecture", "ok": True, "timeout_s": bad_timeout}]
            self.assertNotIn("timeout_s", _receipt(hook_results=hooks)["hook_results"][0], bad_timeout)

    def test_validate_accepts_timed_and_legacy_but_rejects_malformed_timings(self):
        from factonio.formal_verification import validate_deterministic_verify_receipt

        kw = {"target_mode": "pr", "head_sha": SHA, "pr_number": 7}
        hooks = [{"name": "arch", "kind": "architecture", "ok": True, "duration_s": 1.0, "timeout_s": 60},
                 {"name": "props", "kind": "property_test", "ok": True}]
        timed = _receipt(duration_s=3.0, hook_results=hooks, local_layer_a={**LAYER_A, "duration_s": 2.0})
        self.assertEqual(validate_deterministic_verify_receipt(timed, **kw), (True, []))
        self.assertTrue(validate_deterministic_verify_receipt(_receipt(), **kw)[0])
        tampered = [
            {**timed, "duration_s": -1},
            {**timed, "duration_s": "3"},
            {**timed, "local_layer_a": {**timed["local_layer_a"], "duration_s": True}},
            {**timed, "formal_spec": {**timed["formal_spec"], "duration_s": -0.5}},
            {**timed, "ci_gate": {**timed["ci_gate"], "duration_s": None}},
            {**timed, "hook_results": [{**hooks[0], "timeout_s": 0}, hooks[1]]},
            {**timed, "hook_results": [{**hooks[0], "timeout_s": 1.5}, hooks[1]]},
            {**timed, "hook_results": [{**hooks[0], "duration_s": [1]}, hooks[1]]},
        ]
        for receipt in tampered:
            ok, errors = validate_deterministic_verify_receipt(receipt, **kw)
            self.assertFalse(ok, receipt)
            self.assertTrue(any("duration_s" in e or "timeout_s" in e for e in errors), errors)

    def test_timings_never_change_the_fast_path(self):
        from factonio.formal_verification import derive_fast_path_from_receipt

        hooks = [{"name": "arch", "kind": "architecture", "ok": True, "duration_s": 1.0, "timeout_s": 60},
                 {"name": "props", "kind": "property_test", "ok": True, "duration_s": 0.0, "timeout_s": 60}]
        timed = _receipt(duration_s=3.0, hook_results=hooks, local_layer_a={**LAYER_A, "duration_s": 0.0})
        self.assertEqual(derive_fast_path_from_receipt(timed, rigor="standard"),
                         derive_fast_path_from_receipt(_receipt(), rigor="standard"))


class TestLiveSnapshotCore(unittest.TestCase):
    def test_keys_are_distinct_per_tenant_repo_and_target(self):
        from factonio.trail.live_progress import live_check_key

        keys = {
            live_check_key("t1", "acme-api", "pr", 7), live_check_key("t1", "acme-web", "pr", 7),
            live_check_key("t2", "acme-api", "pr", 7), live_check_key("t1", "acme-api", "pr", 8),
            live_check_key("t1", "acme-api", "local", "7"), live_check_key("t1", "acme-api", "local", "feat"),
            live_check_key("t1", "acme-web", "local", "feat"),
        }
        self.assertEqual(len(keys), 7)
        self.assertEqual(live_check_key("t1", "acme/api", "pr", 7), live_check_key("t1", "acme-api", "pr", 7))
        self.assertRegex(live_check_key("t1", "acme-api", "pr", 7), r"^[0-9a-f]{64}$")

    def test_normalize_fails_closed(self):
        from factonio.trail.live_progress import normalize_live_snapshot

        good = _snap()
        self.assertEqual(normalize_live_snapshot(good), good)
        bad_cases = [
            None, [], {**good, "schema_version": 2}, {**good, "schema_version": True}, {**good, "writer_pid": 0},
            {**good, "writer_pid": True}, {**good, "tenant": ""}, {**good, "tenant": "holdout-x"},
            {**good, "repo": " x"}, {**good, "repo_slug": ""}, {**good, "target_mode": "branch"},
            {**good, "pr_number": 0}, {**good, "pr_number": True}, {**good, "target_mode": "local", "branch": None},
            {**good, "head_sha": "abc"}, {**good, "started_at": "yesterday"}, {**good, "updated_at": None},
            {**good, "ci_policy": "sometimes"}, {**good, "ci_required": 1}, {**good, "harness_present": None},
            {**good, "active_timeout_s": 0}, {**good, "pillars": {}},
            {**good, "pillars": {**good["pillars"], "ci": {"state": "done", "started_at": None, "duration_s": None}}},
            {**good, "pillars": {**good["pillars"], "ci": {"state": "pass", "started_at": None, "duration_s": -1}}},
            {**good, "hooks": "x"}, {**good, "hooks": [{"name": "a"}]},
            {**good, "hooks": [{"name": "holdout/s1.py", "kind": None, "optional": False, "status": "pending"}]},
            {**good, "hooks": [{"name": "a\x00", "kind": None, "optional": False, "status": "pending"}]},
            {**good, "hooks": [{"name": "a", "kind": "bogus", "optional": False, "status": "pending"}]},
            {**good, "hooks": [{"name": "a", "kind": None, "optional": False, "status": "pending", "timeout_s": 1.5}]},
            {**good, "hooks": [{"name": "a", "kind": None, "optional": False, "status": "pending"}] * 2},
        ]
        for raw in bad_cases:
            self.assertIsNone(normalize_live_snapshot(raw), raw)

    def test_progress_events_drive_hooks_and_the_formal_pillar(self):
        from factonio.trail.live_progress import apply_progress_event, live_gate_entry, set_pillar

        t0, t1, t2 = _iso(NOW), _iso(NOW + timedelta(seconds=5)), _iso(NOW + timedelta(seconds=9))
        snap = apply_progress_event(_snap(), _planned(("arch", "architecture", False, 120),
                                                      ("model", "formal_spec", False, 600),
                                                      ("lint", "static_check", True, 30)), t0)
        self.assertTrue(snap["harness_present"])
        self.assertEqual([h["status"] for h in snap["hooks"]], ["pending"] * 3)
        self.assertEqual(snap["pillars"]["formal"]["state"], "queued")
        snap = apply_progress_event(snap, {"event": "hook_started", "name": "model"}, t1)
        self.assertEqual((snap["pillars"]["formal"]["state"], snap["pillars"]["formal"]["started_at"]), ("running", t1))
        self.assertEqual((snap["hooks"][1]["status"], snap["hooks"][1]["started_at"], snap["active_timeout_s"]),
                         ("running", t1, 600))
        snap = apply_progress_event(snap, {"event": "hook_finished", "name": "model", "ok": True, "duration_s": 4.0}, t2)
        self.assertEqual(snap["pillars"]["formal"], {"state": "pass", "started_at": t1, "duration_s": 4.0})
        self.assertIsNone(snap["active_timeout_s"])
        snap = apply_progress_event(snap, {"event": "hook_finished", "name": "arch", "ok": False, "duration_s": 1}, t2)
        snap = apply_progress_event(snap, {"event": "hook_started", "name": "unknown"}, t2)
        snap = apply_progress_event(snap, "garbage", t2)
        self.assertEqual([h["status"] for h in snap["hooks"]], ["fail", "pass", "pending"])
        snap = set_pillar(snap, "harness", "running", t2)
        snap = set_pillar(snap, "ci", "pass", t2, 0.5)
        entry = live_gate_entry(snap)
        self.assertEqual((entry["live"], entry["status"], entry["ok"], entry["decision_id"], entry["duration_s"]),
                         (True, "running", False, None, None))
        self.assertEqual((entry["ts"], entry["started_at"], entry["updated_at"]), (t0, t0, t2))
        self.assertEqual((entry["local_layer_a"], entry["formal_spec"], entry["ci_gate"]),
                         ("running", "pass", {"policy": "auto", "required": False, "status": "pass"}))
        self.assertEqual(entry["pillar_durations"], {"harness": None, "formal": 4.0, "ci": 0.5})
        self.assertEqual(entry["counts"]["harness_total"], 2)
        self.assertEqual(entry["counts"]["harness_passed"], 1)
        self.assertEqual(entry["counts"]["formal_hooks"], 1)
        self.assertEqual(set(entry["hooks"][0]), {"name", "kind", "optional", "status", "started_at", "duration_s",
                                                  "timeout_s"})

    def test_failed_formal_hook_fails_the_pillar_and_no_formal_hooks_skip_it(self):
        from factonio.trail.live_progress import apply_progress_event

        t0 = _iso(NOW)
        snap = apply_progress_event(_snap(), _planned(("m1", "formal_spec", False, 60), ("m2", "formal_spec", False, 60)), t0)
        snap = apply_progress_event(snap, {"event": "hook_finished", "name": "m1", "ok": True, "duration_s": 1}, t0)
        self.assertEqual(snap["pillars"]["formal"]["state"], "running")
        snap = apply_progress_event(snap, {"event": "hook_finished", "name": "m2", "ok": False, "duration_s": 2}, t0)
        self.assertEqual((snap["pillars"]["formal"]["state"], snap["pillars"]["formal"]["duration_s"]), ("fail", 3.0))
        skipped = apply_progress_event(_snap(), _planned(("arch", "architecture", False, 60)), t0)
        self.assertEqual(skipped["pillars"]["formal"]["state"], "skipped")

    def test_staleness_window(self):
        from factonio.trail.live_progress import is_stale_snapshot, max_stale_s

        self.assertEqual(max_stale_s(_snap()), 180)
        self.assertEqual(max_stale_s({**_snap(), "active_timeout_s": 600}), 660)
        self.assertEqual(max_stale_s({**_snap(), "active_timeout_s": 5000}), 1800)
        running = {**_snap(), "hooks": [{"name": "a", "status": "running", "timeout_s": 300}]}
        self.assertEqual(max_stale_s(running), 360)
        fresh = _snap()
        self.assertFalse(is_stale_snapshot(fresh, NOW + timedelta(seconds=180), writer_alive=True))
        self.assertTrue(is_stale_snapshot(fresh, NOW + timedelta(seconds=181), writer_alive=True))
        self.assertTrue(is_stale_snapshot(fresh, NOW, writer_alive=False))
        self.assertTrue(is_stale_snapshot({**fresh, "updated_at": "nope"}, NOW, writer_alive=True))

    def test_merge_prefers_the_newer_of_receipt_and_live_run(self):
        from factonio.trail.live_progress import live_gate_entry, merge_live_gates

        receipt = {"live": False, "repo_slug": "acme-sample", "target_mode": "pr", "pr_number": 7, "branch": None,
                   "ts": _iso(NOW), "status": "pass"}
        other = {**receipt, "pr_number": 8}
        live_new = live_gate_entry(_snap(now_iso=_iso(NOW + timedelta(seconds=1))))
        live_old = live_gate_entry(_snap(now_iso=_iso(NOW - timedelta(seconds=1))))
        self.assertEqual(merge_live_gates([receipt, other], [live_new]), [live_new, other])
        self.assertEqual(merge_live_gates([receipt, other], [live_old]), [receipt, other])
        same = live_gate_entry(_snap())
        self.assertEqual(merge_live_gates([receipt], [same]), [same])
        other_repo = live_gate_entry(_snap(repo_slug="acme-web", repo="acme-web"))
        self.assertEqual(merge_live_gates([receipt], [other_repo]), [receipt, other_repo])
        local = live_gate_entry(_snap(target_mode="local", pr_number=None, branch="feat"))
        self.assertEqual(merge_live_gates([receipt], [local]), [receipt, local])


class TestLiveSnapshotFiles(unittest.TestCase):
    def test_write_read_roundtrip_and_reads_never_create_the_directory(self):
        from factonio.trail.live_progress import live_checks_dir, read_live_check_progress, write_live_check_progress

        with isolated_hermes_home():
            self.assertEqual(read_live_check_progress(["t1"]), {"t1": []})
            self.assertFalse(live_checks_dir().exists())
            path = write_live_check_progress(_snap(now_iso=_iso(datetime.now(timezone.utc))))
            self.assertEqual(path.parent, live_checks_dir())
            self.assertEqual(list(live_checks_dir().iterdir()), [path])
            out = read_live_check_progress(["t1", "t2", "holdout-x", "", None])
            self.assertEqual(set(out), {"t1", "t2"})
            self.assertEqual(len(out["t1"]), 1)
            self.assertEqual((out["t1"][0]["live"], out["t1"][0]["pr_number"]), (True, 7))
            self.assertEqual(out["t2"], [])
            with self.assertRaises(ValueError):
                write_live_check_progress({**_snap(), "hooks": [{"name": "holdout/s1.py"}]})

    def test_same_number_targets_in_distinct_repos_and_tenants_never_overwrite(self):
        from factonio.trail.live_progress import live_checks_dir, read_live_check_progress, write_live_check_progress

        with isolated_hermes_home():
            now = _iso(datetime.now(timezone.utc))
            for tenant, repo in (("t1", "acme-api"), ("t1", "acme-web"), ("t2", "acme-api")):
                write_live_check_progress(_snap(tenant=tenant, repo=repo, repo_slug=repo, now_iso=now))
            self.assertEqual(len(list(live_checks_dir().iterdir())), 3)
            out = read_live_check_progress(["t1", "t2"])
            self.assertEqual(sorted(g["repo_slug"] for g in out["t1"]), ["acme-api", "acme-web"])
            self.assertEqual([g["repo_slug"] for g in out["t2"]], ["acme-api"])

    def test_reads_fail_closed_on_irregular_files(self):
        from factonio.trail.live_progress import (
            live_check_key,
            live_checks_dir,
            read_live_check_progress,
            write_live_check_progress,
        )

        with isolated_hermes_home() as home:
            now = datetime.now(timezone.utc)
            path = write_live_check_progress(_snap(now_iso=_iso(now)))
            d = live_checks_dir()
            # malformed JSON, NaN, wrong name, symlink, and a valid snapshot stored under another target's key
            (d / f"{'1' * 64}.json").write_text("{", encoding="utf-8")
            (d / f"{'2' * 64}.json").write_text('{"x": NaN}', encoding="utf-8")
            (d / "notes.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            outside = home / "outside.json"
            outside.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            key = live_check_key("t1", "acme-sample", "pr", 99)
            os.symlink(outside, d / f"{key}.json")
            (d / f"{'3' * 64}.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            self.assertEqual(len(read_live_check_progress(["t1"])["t1"]), 1)
            self.assertEqual(read_live_check_progress(["t1"], pid_alive=lambda pid: False), {"t1": []})
            self.assertEqual(read_live_check_progress(["t1"], now=now + timedelta(seconds=181)), {"t1": []})

    def test_symlinked_live_directory_is_ignored_and_never_written(self):
        from factonio.trail.live_progress import live_checks_dir, read_live_check_progress, write_live_check_progress

        with isolated_hermes_home() as home:
            real = home / "elsewhere"
            real.mkdir()
            live_checks_dir().parent.mkdir(parents=True, exist_ok=True)
            os.symlink(real, live_checks_dir())
            with self.assertRaises(OSError):
                write_live_check_progress(_snap(now_iso=_iso(datetime.now(timezone.utc))))
            self.assertEqual(read_live_check_progress(["t1"]), {"t1": []})

    def test_dead_writer_pid_is_never_running(self):
        from factonio.trail.live_progress import read_live_check_progress, write_live_check_progress

        with isolated_hermes_home():
            write_live_check_progress(_snap(writer_pid=_dead_pid(), now_iso=_iso(datetime.now(timezone.utc))))
            self.assertEqual(read_live_check_progress(["t1"]), {"t1": []})

    def test_tracker_clears_only_its_own_snapshot_and_never_raises(self):
        from factonio.trail.live_progress import LiveCheckTracker, live_checks_dir, write_live_check_progress

        target = {"tenant": "t1", "repo": "acme-sample", "repo_slug": "acme-sample", "target_mode": "pr",
                  "pr_number": 7, "branch": None, "base_branch": None, "head_sha": None, "ci_policy": "auto",
                  "ci_required": True}
        with isolated_hermes_home():
            tracker = LiveCheckTracker.start(**target)
            tracker.pillar("ci", "running")
            tracker.pillar("ci", "pass")
            self.assertIsNotNone(tracker.snapshot["pillars"]["ci"]["duration_s"])
            tracker.progress({"event": "hooks_planned", "hooks": "not a list"})
            tracker.progress(None)  # type: ignore[arg-type]  # malformed events are ignored, never raised
            # a newer run of the same target took over the file: this tracker must not delete it
            newer = {**tracker.snapshot, "started_at": _iso(datetime.now(timezone.utc) + timedelta(seconds=1))}
            path = write_live_check_progress(newer)
            tracker.clear()
            self.assertTrue(path.exists())
            path.unlink()
            tracker.publish()
            tracker.clear()
            self.assertEqual(list(live_checks_dir().iterdir()), [])
            with mock.patch("factonio.trail.live_progress.write_live_check_progress", side_effect=OSError("disk")):
                LiveCheckTracker.start(**target).clear()


class TestHarnessProgress(unittest.TestCase):
    def test_run_harness_hooks_emits_public_events_and_timings(self):
        from factonio.harness import run_harness_hooks

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            hooks = [{"name": "ok-hook", "kind": "architecture", "command": "true", "timeout": 30},
                     {"name": "bad-hook", "kind": "static_check", "command": "false", "optional": True}]
            events: list[dict[str, Any]] = []
            res = run_harness_hooks(repo, hooks=hooks, timeout=45, progress_cb=events.append)
            self.assertEqual([e["event"] for e in events],
                             ["hooks_planned", "hook_started", "hook_finished", "hook_started", "hook_finished"])
            self.assertEqual(events[0]["hooks"], [
                {"name": "ok-hook", "kind": "architecture", "optional": False, "timeout_s": 30},
                {"name": "bad-hook", "kind": "static_check", "optional": True, "timeout_s": 45}])
            self.assertEqual((events[2]["ok"], events[4]["ok"]), (True, False))
            for event in events:
                self.assertNotIn("command", json.dumps(event))
                self.assertNotIn("stdout", event)
            self.assertEqual([r["timeout_s"] for r in res["results"]], [30, 45])
            self.assertTrue(all(isinstance(r["duration_s"], float) and r["duration_s"] >= 0 for r in res["results"]))

            def boom(event: dict[str, Any]) -> None:
                raise RuntimeError("display broke")

            again = run_harness_hooks(repo, hooks=hooks, timeout=45, progress_cb=boom)
            self.assertEqual((again["ok"], again["ran"], again["passed"]), (True, 2, 1))


class _Observer:
    """A ``**kwargs`` runner that records the live ``GET /cards`` view while the real Phase 3a local run executes."""

    def __init__(self) -> None:
        self.seen: list[list[dict[str, Any]]] = []
        self.got_progress_cb = False

    def __call__(self, repo_spec: str, **kw: Any) -> dict[str, Any]:
        from factonio.harness import run_phase_3a_local
        from factonio.trail import read_live_check_progress

        self.got_progress_cb = callable(kw.get("progress_cb"))
        inner = kw.get("progress_cb")

        def spy(event: dict[str, Any]) -> None:
            if inner is not None:
                inner(event)
            self.seen.append(read_live_check_progress([TENANT])[TENANT])

        return run_phase_3a_local(repo_spec, **{**kw, "progress_cb": spy})


class TestOrchestratorLifecycle(unittest.TestCase):
    def test_live_snapshot_is_published_while_running_and_removed_after(self):
        from factonio.orchestrator import run_deterministic_verify
        from factonio.trail.live_progress import live_checks_dir

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            observer = _Observer()
            res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=observer)
            self.assertEqual(res["status"], "pass")
            self.assertTrue(observer.got_progress_cb)
            self.assertTrue(observer.seen and all(len(view) == 1 for view in observer.seen))
            last = observer.seen[-1][0]
            self.assertEqual((last["live"], last["status"], last["target_mode"], last["branch"], last["head_sha"]),
                             (True, "running", "local", "feat", head))
            self.assertEqual((last["local_layer_a"], last["ci_gate"]["status"]), ("running", "skipped"))
            self.assertEqual({h["name"]: h["status"] for h in last["hooks"]}, {"arch": "pass", "props": "pass"})
            self.assertEqual(list(live_checks_dir().iterdir()), [])
            receipt = res["receipt"]
            self.assertIsInstance(receipt["duration_s"], float)
            self.assertIsInstance(receipt["local_layer_a"]["duration_s"], float)
            self.assertNotIn("duration_s", receipt["ci_gate"])  # the CI pre-gate is not required here
            self.assertTrue(all(isinstance(h["duration_s"], float) and h["timeout_s"] > 0
                                for h in receipt["hook_results"]))

    def test_fixed_signature_runner_never_receives_progress_cb(self):
        from factonio.orchestrator import run_deterministic_verify

        calls: list[dict[str, Any]] = []

        def fixed(repo_spec, *, head_sha, base_ref, holdout_dir, timeout):  # no progress_cb, no **kwargs
            calls.append({"head_sha": head_sha})
            from factonio.harness import run_phase_3a_local

            return run_phase_3a_local(repo_spec, head_sha=head_sha, base_ref=base_ref, holdout_dir=holdout_dir,
                                      timeout=timeout)

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            res = run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head, run_layer_a_fn=fixed)
            self.assertEqual((res["status"], len(calls)), ("pass", 1))
            self.assertIsInstance(res["receipt"]["local_layer_a"]["duration_s"], float)

    def test_snapshot_is_removed_when_the_run_raises(self):
        from factonio.orchestrator import run_deterministic_verify
        from factonio.trail.live_progress import live_checks_dir

        with isolated_hermes_home() as home:
            repo, _, head = _feature_repo(home)
            _register(repo)
            with mock.patch("factonio.orchestrator._p3a_log", side_effect=RuntimeError("trail down")):
                with self.assertRaises(RuntimeError):
                    run_deterministic_verify("acme/svc", TENANT, branch="feat", head_sha=head)
            self.assertTrue(live_checks_dir().is_dir())
            self.assertEqual(list(live_checks_dir().iterdir()), [])

    def test_required_ci_pre_gate_is_timed(self):
        from factonio.orchestrator import run_deterministic_verify

        def pending_gate(full_repo: str, pr: int, **kw: Any) -> dict[str, Any]:
            return {"ok": True, "head_sha": SHA, "base_branch": "main", "head_rollup_state": "PENDING",
                    "checks": {"passed": [], "failed": [], "pending": ["ci"]}, "approval_gates": []}

        with isolated_hermes_home() as home:
            repo, _, _ = _feature_repo(home)
            _register(repo)
            res = run_deterministic_verify("acme/svc", TENANT, 7, head_sha=SHA, gate_verify_on_ci="always",
                                           pr_gate_fn=pending_gate)
            self.assertEqual(res["status"], "pending")
            self.assertIsInstance(res["receipt"]["ci_gate"]["duration_s"], float)
            self.assertIsInstance(res["receipt"]["duration_s"], float)


if __name__ == "__main__":
    unittest.main()
