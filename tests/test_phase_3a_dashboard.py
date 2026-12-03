"""Automated Checks (``deterministic_verify``) and CI pre-gate on the Dashboard HTTP API.

``GET /repos`` / ``PATCH /repos/{slug}`` ``gate_verify_on_ci`` (set, clear, 422 without mutating ``repos.json``)
and the read-only, barrier-scrubbed ``workstreams[tenant].deterministic_gates`` on ``GET /cards``. The Desktop
half (pure contracts, rendered pipeline, Repositories CI pre-gate field, Decision Trail pills) lives in
``desktop-src/test/phase3a-dashboard.test.tsx`` (``bun run desktop:test``).
"""

from __future__ import annotations

import json
import os
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests._phase3a import SHA, _ci, _receipt, _register, _store
from tests.test_watchdog_metrics_api import _client, _load_plugin_api

BASE = "/api/plugins/factonio"


class TestReposGateVerifyOnCiApi(unittest.TestCase):
    def _client(self, name: str):
        return _client(_load_plugin_api(name))

    def test_get_repos_exposes_default_override_and_effective_policy(self):
        from factonio.config import save_settings

        with isolated_hermes_home() as home:
            _register(home)
            client = self._client("factonio_test_p3a_repos_get")
            body = client.get(f"{BASE}/repos").json()
            self.assertEqual(body["defaults"]["gate_verify_on_ci"], "auto")
            repo = body["repos"][0]
            self.assertIsNone(repo["gate_verify_on_ci"])
            self.assertEqual(repo["effective_gate_verify_on_ci"], "auto")
            save_settings({"default_gate_verify_on_ci": "never"})
            body = client.get(f"{BASE}/repos").json()
            self.assertEqual(body["defaults"]["gate_verify_on_ci"], "never")
            self.assertEqual(body["repos"][0]["effective_gate_verify_on_ci"], "never")

    def test_patch_sets_and_clears_the_override(self):
        with isolated_hermes_home() as home:
            _register(home)
            client = self._client("factonio_test_p3a_repos_patch")
            r = client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "gate_verify_on_ci": "always"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["repo"]["gate_verify_on_ci"], r.json()["repo"]["effective_gate_verify_on_ci"]),
                             ("always", "always"))
            self.assertEqual(_store(home)["acme-sample"]["gate_verify_on_ci"], "always")
            for clear in (None, "inherit"):
                client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "gate_verify_on_ci": "never"})
                r = client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "gate_verify_on_ci": clear})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertIsNone(r.json()["repo"]["gate_verify_on_ci"])
                self.assertEqual(r.json()["repo"]["effective_gate_verify_on_ci"], "auto")
                self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])

    def test_invalid_values_are_422_and_never_touch_repos_json(self):
        with isolated_hermes_home() as home:
            _register(home)
            client = self._client("factonio_test_p3a_repos_422")
            client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "gate_verify_on_ci": "always"})
            path = home / "plugin-data" / "factonio" / "repos.json"
            before = path.read_bytes()
            for bad in ("", "  ", "sometimes", 5, True, ["auto"], {"policy": "auto"}, "auto\x00"):
                r = client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "gate_verify_on_ci": bad})
                self.assertEqual(r.status_code, 422, (bad, r.text))
                r = client.patch(f"{BASE}/repos/acme-sample", json={"confirmed": True, "merge_policy": "ask", "gate_verify_on_ci": bad})
                self.assertEqual(r.status_code, 422, (bad, r.text))
                self.assertEqual(path.read_bytes(), before, bad)

    def test_corrupted_persisted_value_fails_closed_to_unknown(self):
        from factonio.config import save_settings

        with isolated_hermes_home() as home:
            _register(home)
            path = home / "plugin-data" / "factonio" / "repos.json"
            for corrupt in ("", None, "sometimes", 3):
                data = json.loads(path.read_text(encoding="utf-8"))
                data["acme-sample"]["gate_verify_on_ci"] = corrupt
                path.write_text(json.dumps(data), encoding="utf-8")
                repo = self._client(f"factonio_test_p3a_corrupt_{corrupt!s}").get(f"{BASE}/repos").json()["repos"][0]
                self.assertIsNone(repo["gate_verify_on_ci"], corrupt)
                self.assertIsNone(repo["effective_gate_verify_on_ci"], corrupt)
            save_settings({"default_gate_verify_on_ci": ""})
            body = self._client("factonio_test_p3a_corrupt_default").get(f"{BASE}/repos").json()
            self.assertIsNone(body["defaults"]["gate_verify_on_ci"])


def _log_receipt(trail: Any, receipt: dict[str, Any], tenant: str = "t1", repo_slug: str = "acme-sample") -> dict[str, Any]:
    return trail.log_decision("deterministic_verify", tenant=tenant, repo_slug=repo_slug, phase="verify",
                              why="Automated checks on the exact head", evidence=receipt, result=receipt["status"])


class TestCardsDeterministicGates(unittest.TestCase):
    def test_absent_trail_is_never_created(self):
        with isolated_hermes_home() as home:
            client = _client(_load_plugin_api("factonio_test_p3a_cards_absent"))
            body = client.get(f"{BASE}/cards?tenant=t1").json()
            self.assertEqual(body["workstreams"]["t1"]["deterministic_gates"], [])
            from factonio import trail

            self.assertFalse(trail.trail_db_path().exists())
            self.assertFalse((home / "kanban.db").exists())

    def test_gates_are_read_only_typed_counts_and_barrier_clean(self):
        from factonio import trail

        with isolated_hermes_home():
            _log_receipt(trail, _receipt())
            failing = _receipt(pr_number=8, public_errors=["holdout/s1.py failed: secret output"],
                               formal_spec={"status": "fail", "in_sync": False, "checked": True,
                                                          "hook_count": 2, "stale_count": 1, "errors": ["stale"]},
                               gate_loosening={"checked": True, "loosened": True, "findings": [{"kind": "threshold"}]})
            fail_row = _log_receipt(trail, failing)
            gate = _ci(policy="always", pr_gate_result={"ok": True, "head_sha": SHA, "head_rollup_state": "PENDING",
                                                         "checks": {"passed": ["a"], "failed": [], "pending": ["b", "c"]},
                                                         "approval_gates": []}, expected_head_sha=SHA)
            _log_receipt(trail, _receipt(pr_number=9, ci_gate=gate))
            db = trail.trail_db_path()
            mtime = db.stat().st_mtime_ns
            client = _client(_load_plugin_api("factonio_test_p3a_cards_gates"))
            gates = {g["pr_number"]: g for g in client.get(f"{BASE}/cards?tenant=t1").json()["workstreams"]["t1"]
                     ["deterministic_gates"]}
            self.assertEqual(db.stat().st_mtime_ns, mtime)
            self.assertEqual(set(gates), {7, 8, 9})
            ok = gates[7]
            self.assertEqual((ok["status"], ok["local_layer_a"], ok["formal_spec"], ok["ci_gate"]["status"]),
                             ("pass", "pass", "pass", "skipped"))
            self.assertEqual((ok["head_sha"], ok["gate_loosening"], ok["formal_in_sync"], ok["blackbox_mode"]),
                             (SHA, False, True, None))
            self.assertEqual(ok["counts"], {"harness_passed": 2, "harness_total": 2, "formal_hooks": 1, "formal_stale": 0,
                                            "ci_passed": 0, "ci_failed": 0, "ci_pending": 0,
                                            "gate_loosening_findings": 0})
            self.assertEqual(ok["local_layer_a_failed"], [])
            bad = gates[8]
            self.assertEqual((bad["status"], bad["decision_id"], bad["gate_loosening"], bad["formal_in_sync"]),
                             ("fail", fail_row["id"], True, False))
            self.assertEqual((bad["counts"]["formal_stale"], bad["counts"]["formal_hooks"],
                              bad["counts"]["gate_loosening_findings"]), (1, 2, 1))
            wait = gates[9]
            self.assertEqual((wait["status"], wait["ci_gate"], wait["counts"]["ci_pending"], wait["counts"]["ci_passed"]),
                             ("pending", {"policy": "always", "required": True, "status": "pending"}, 2, 1))
            text = json.dumps(gates)
            for leaked in ("holdout", "s1.py", "secret output", "scenario-01", "validators.py", "public_errors",
                           "changed_files", '"stale"'):
                self.assertNotIn(leaked, text)

    def test_same_number_prs_in_distinct_repositories_keep_separate_receipts(self):
        from factonio import trail

        fast = {"blackbox_mode": "layer_a_deterministic", "verify_blackbox_task_id": None}
        pending = _ci(policy="always", pr_gate_result={"ok": True, "head_sha": SHA, "head_rollup_state": "PENDING",
                                                         "checks": {"passed": [], "failed": [], "pending": ["b"]},
                                                         "approval_gates": []}, expected_head_sha=SHA)
        cases = {"fail": _receipt(local_layer_a={"status": "fail"}), "pending": _receipt(ci_gate=pending), "pass": _receipt()}
        for status, api_receipt in cases.items():
            with self.subTest(status=status), isolated_hermes_home():
                web = _log_receipt(trail, _receipt(), repo_slug="acme-web")
                _log_receipt(trail, _receipt(local_layer_a={"status": "fail"}), repo_slug="acme/api")
                api = _log_receipt(trail, api_receipt, repo_slug="acme-api")
                # Unpinned by id but on the same full SHA: under a repo-blind key it would fast-path acme-web too.
                trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-api", phase="verify", why="spawned",
                                   evidence={"pr_number": 7, "head_sha": SHA, **fast}, result="spawned")
                client = _client(_load_plugin_api(f"factonio_test_p3a_xrepo_{status}"))
                cards_gates = client.get(f"{BASE}/cards?tenant=t1").json()["workstreams"]["t1"]["deterministic_gates"]
                for gates in (trail.deterministic_verify_from_trail(["t1"])["t1"], cards_gates):
                    by_repo = {g["repo_slug"]: g for g in gates}
                    self.assertEqual(set(by_repo), {"acme-api", "acme-web"})
                    self.assertEqual({g["pr_number"] for g in gates}, {7})
                    self.assertEqual((by_repo["acme-api"]["decision_id"], by_repo["acme-api"]["status"]), (api["id"], status))
                    self.assertEqual(by_repo["acme-api"]["blackbox_mode"],
                                     "layer_a_deterministic" if status == "pass" else None)
                    self.assertEqual((by_repo["acme-web"]["decision_id"], by_repo["acme-web"]["status"],
                                      by_repo["acme-web"]["blackbox_mode"]), (web["id"], "pass", None))

    def test_blackbox_mode_only_for_a_fast_path_spawn_on_the_passing_receipt(self):
        from factonio import trail

        with isolated_hermes_home():
            row = _log_receipt(trail, _receipt())
            _log_receipt(trail, _receipt(pr_number=8))
            _log_receipt(trail, _receipt(pr_number=10, local_layer_a={"status": "fail"}))
            spawn = {"blackbox_mode": "layer_a_deterministic", "verify_blackbox_task_id": None}
            trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="spawned",
                               evidence={"pr_number": 7, "phase_3a_decision_id": row["id"], **spawn}, result="spawned")
            trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="spawned",
                               evidence={"pr_number": 8, "blackbox_mode": "layer_a_and_b"}, result="spawned")
            trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="spawned",
                               evidence={"pr_number": 10, "head_sha": SHA, **spawn}, result="spawned")
            trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="spawned",
                               evidence={"pr_number": 9, "head_sha": "c" * 40, **spawn}, result="spawned")
            out = {g["pr_number"]: g["blackbox_mode"] for g in trail.deterministic_verify_from_trail(["t1"])["t1"]}
            self.assertEqual(out, {7: "layer_a_deterministic", 8: None, 10: None})

    def test_fast_path_requires_receipt_id_or_full_matching_head_sha(self):
        from factonio import trail

        fast = {"blackbox_mode": "layer_a_deterministic", "verify_blackbox_task_id": None}
        spawns: dict[int, dict[str, Any]] = {
            21: {},  # no head_sha, no receipt id
            22: {"head_sha": None},
            23: {"head_sha": ""},
            24: {"head_sha": "   "},
            25: {"head_sha": "b" * 40},  # another commit
            26: {"head_sha": SHA[:12]},  # abbreviated
            27: {"phase_3a_decision_id": "d_000000000000"},  # another receipt
            28: {"head_sha": SHA, "phase_3a_decision_id": "d_000000000000"},  # id mismatch wins over SHA
            31: {"head_sha": SHA},
            32: {"head_sha": SHA.upper()},
        }
        with isolated_hermes_home():
            rows = {pr: _log_receipt(trail, _receipt(pr_number=pr)) for pr in [*spawns, 30]}
            spawns[30] = {"phase_3a_decision_id": rows[30]["id"]}
            for pr, extra in spawns.items():
                trail.log_decision("spawn_verify", tenant="t1", repo_slug="acme-sample", phase="verify", why="spawned",
                                   evidence={"pr_number": pr, **fast, **extra}, result="spawned")
            out = {g["pr_number"]: g["blackbox_mode"] for g in trail.deterministic_verify_from_trail(["t1"])["t1"]}
        unpinned = {pr: None for pr in range(21, 29)}
        self.assertEqual(out, {**unpinned, 30: "layer_a_deterministic", 31: "layer_a_deterministic",
                               32: "layer_a_deterministic"})


_FLAGS_OK = {"ran": True, "ok": False, "harness_valid": True, "doctor_ok": True, "hooks_ok": True, "cqs_ok": True,
             "formal_specs_in_sync": True, "scripts_ok": True, "repo_clean": True}


def _raw_gate(pr: int, local: Any, harness_present: bool = True) -> dict[str, Any]:
    return {"target_mode": "pr", "pr_number": pr, "head_sha": SHA, "status": "fail", "harness_present": harness_present,
            "local_layer_a": local, "gate_loosening": {"checked": True, "loosened": False, "findings": []},
            "hook_results": [{"name": "h", "ok": True}]}


class TestCardsLayerAFailures(unittest.TestCase):
    """`local_layer_a_failed` and `counts.scripts_*` on GET /cards gate summaries: allowlisted tokens only."""

    CASES: tuple[tuple[Any, bool, list[str]], ...] = (
        ({**_FLAGS_OK, "status": "fail", "cqs_ok": False}, True, ["cqs"]),
        ({**_FLAGS_OK, "status": "fail", "ran": False, "cqs_ok": False}, True, ["not_run"]),
        ({**_FLAGS_OK, "status": "fail", "repo_clean": 0, "scripts_ok": None, "harness_valid": "true",
          "doctor_ok": False, "formal_specs_in_sync": [], "cqs_ok": 1}, True,
         ["harness_valid", "doctor", "cqs", "formal_specs_in_sync", "scripts", "repo_clean"]),
        ({**_FLAGS_OK, "status": "fail", "doctor_ok": False, "scripts_ok": False, "failed_sub_checks": ["cqs"]}, False,
         ["scripts", "other"]),
        ({**_FLAGS_OK, "status": "fail", "failed_sub_checks": ["doctor_ok", "doctor", "scripts", "repo_clean",
                                                                "executable_holdouts_ok", "secret_path.py", 3, None]},
         True, ["doctor", "scripts", "repo_clean", "other"]),
        ({**_FLAGS_OK, "status": "fail", "failed_sub_checks": "holdout/s1.py"}, True, ["other"]),
        ({**_FLAGS_OK, "status": "fail", "failed_sub_checks": None}, True, ["other"]),
        ({**_FLAGS_OK, "status": "fail", "failed_sub_checks": []}, True, []),
        ({**_FLAGS_OK, "status": "fail", "lint_ok": False}, True, ["other"]),
        ({**_FLAGS_OK, "status": "fail", "lint_ok": True, "note": False}, True, []),
        ({**_FLAGS_OK, "status": "fail", "ok": False, "hooks_ok": False}, True, []),
        ({"status": "fail"}, True, []),
        ({**_FLAGS_OK, "status": "pass", "cqs_ok": False}, True, []),
        ({**_FLAGS_OK, "status": "skipped", "doctor_ok": False}, True, []),
        ("fail", True, []),
    )

    def _gates(self, receipts: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        from factonio import trail

        for receipt in receipts:
            _log_receipt(trail, receipt)
        return {g["pr_number"]: g for g in trail.deterministic_verify_from_trail(["t1"])["t1"]}

    def test_tokens_are_allowlisted_ordered_and_fail_closed(self):
        with isolated_hermes_home():
            gates = self._gates([_raw_gate(i + 1, local, present) for i, (local, present, _) in enumerate(self.CASES)])
            for i, (local, present, want) in enumerate(self.CASES):
                self.assertEqual(gates[i + 1]["local_layer_a_failed"], want, (local, present))
            text = json.dumps(gates)
            for leaked in ("lint_ok", "secret_path", "executable_holdouts_ok", "holdout", "doctor_ok", "cqs_ok"):
                self.assertNotIn(leaked, text)

    def test_script_counts_only_when_scripts_ran_and_clamped(self):
        cases = (({"scripts_run": 3, "scripts_passed": 1}, {"scripts_passed": 1, "scripts_run": 3}),
                 ({"scripts_run": 2, "scripts_passed": 5}, {"scripts_passed": 2, "scripts_run": 2}),
                 ({"scripts_run": 2, "scripts_passed": "2"}, {"scripts_passed": 0, "scripts_run": 2}),
                 ({"scripts_run": 0, "scripts_passed": 0}, {}),
                 ({"scripts_run": -1, "scripts_passed": 1}, {}),
                 ({"scripts_run": True, "scripts_passed": True}, {}),
                 ({"scripts_run": 2.0}, {}),
                 ({}, {}))
        with isolated_hermes_home():
            gates = self._gates([_raw_gate(i + 1, {**_FLAGS_OK, "status": "fail", **extra}) for i, (extra, _) in enumerate(cases)])
            for i, (extra, want) in enumerate(cases):
                got = {k: v for k, v in gates[i + 1]["counts"].items() if k.startswith("scripts_")}
                self.assertEqual(got, want, extra)
                self.assertEqual((gates[i + 1]["counts"]["harness_passed"], gates[i + 1]["counts"]["harness_total"]), (1, 1))


def _live_snapshot(started: Any, **over: Any) -> dict[str, Any]:
    from factonio.trail.live_progress import apply_progress_event, iso_utc, new_live_snapshot, set_pillar

    now = iso_utc(started)
    kw: dict[str, Any] = {"tenant": "t1", "repo": "acme-sample", "repo_slug": "acme-sample", "target_mode": "pr",
                          "pr_number": 7, "branch": None, "base_branch": "main", "head_sha": SHA, "ci_policy": "auto",
                          "ci_required": False, "writer_pid": os.getpid(), "now_iso": now}
    kw.update(over)
    snap = new_live_snapshot(**kw)
    snap = set_pillar(snap, "ci", "skipped", now)
    snap = set_pillar(snap, "harness", "running", now)
    snap = apply_progress_event(snap, {"event": "hooks_planned", "hooks": [
        {"name": "arch", "kind": "architecture", "optional": False, "timeout_s": 120},
        {"name": "model", "kind": "formal_spec", "optional": False, "timeout_s": 600}]}, now)
    return apply_progress_event(snap, {"event": "hook_started", "name": "arch"}, now)


class TestCardsAutomatedChecksTimings(unittest.TestCase):
    def test_completed_receipts_expose_timings_and_legacy_receipts_null_them(self):
        from factonio import trail

        timed_hooks = [{"name": "arch", "kind": "architecture", "ok": True, "duration_s": 1.5, "timeout_s": 120,
                        "stdout": "secret output", "command": "pytest holdout/s1.py"},
                       {"name": "props", "kind": "property_test", "ok": False, "duration_s": 2.25, "timeout_s": 600}]
        with isolated_hermes_home():
            _log_receipt(trail, _receipt(pr_number=7, duration_s=10.5, hook_results=timed_hooks,
                                         local_layer_a={"status": "pass", "duration_s": 8.0},
                                         ci_gate={**_ci(), "duration_s": 0.5}))
            _log_receipt(trail, _receipt(pr_number=8))
            client = _client(_load_plugin_api("factonio_test_p3a_cards_timings"))
            gates = {g["pr_number"]: g for g in client.get(f"{BASE}/cards?tenant=t1").json()["workstreams"]["t1"]
                     ["deterministic_gates"]}
            timed, legacy = gates[7], gates[8]
            self.assertEqual((timed["live"], timed["duration_s"]), (False, 10.5))
            self.assertEqual(timed["pillar_durations"], {"harness": 8.0, "formal": None, "ci": 0.5})
            self.assertEqual(timed["hooks"], [
                {"name": "arch", "kind": "architecture", "optional": False, "status": "pass", "duration_s": 1.5,
                 "timeout_s": 120},
                {"name": "props", "kind": "property_test", "optional": False, "status": "fail", "duration_s": 2.25,
                 "timeout_s": 600}])
            self.assertEqual((legacy["live"], legacy["duration_s"]), (False, None))
            self.assertEqual(legacy["pillar_durations"], {"harness": None, "formal": None, "ci": None})
            self.assertEqual([(h["name"], h["status"], h["duration_s"], h["timeout_s"]) for h in legacy["hooks"]],
                             [("arch", "pass", None, None), ("props", "pass", None, None)])
            text = json.dumps(gates)
            for leaked in ("secret output", "pytest", "holdout", "s1.py", "stdout", "command"):
                self.assertNotIn(leaked, text)

    def test_live_run_overrides_an_older_receipt_and_a_newer_receipt_wins(self):
        from datetime import datetime, timedelta, timezone

        from factonio import trail
        from factonio.trail.live_progress import live_checks_dir, write_live_check_progress

        with isolated_hermes_home():
            client = _client(_load_plugin_api("factonio_test_p3a_cards_live"))
            body = client.get(f"{BASE}/cards?tenant=t1").json()
            self.assertEqual(body["workstreams"]["t1"]["deterministic_gates"], [])
            self.assertFalse(live_checks_dir().exists())
            _log_receipt(trail, _receipt(pr_number=7))
            _log_receipt(trail, _receipt(pr_number=8))
            now = datetime.now(timezone.utc)  # after the receipts above, before the final one below
            write_live_check_progress(_live_snapshot(now))
            write_live_check_progress(_live_snapshot(now - timedelta(hours=1), pr_number=8))  # orphaned + older
            write_live_check_progress(_live_snapshot(now, repo="acme-web", repo_slug="acme-web"))
            gates = client.get(f"{BASE}/cards?tenant=t1").json()["workstreams"]["t1"]["deterministic_gates"]
            by_key = {(g["repo_slug"], g["pr_number"]): g for g in gates}
            self.assertEqual(set(by_key), {("acme-sample", 7), ("acme-sample", 8), ("acme-web", 7)})
            live = by_key[("acme-sample", 7)]
            self.assertEqual((live["live"], live["status"], live["ok"], live["decision_id"], live["duration_s"]),
                             (True, "running", False, None, None))
            self.assertEqual((live["local_layer_a"], live["formal_spec"], live["ci_gate"]["status"]),
                             ("running", "queued", "skipped"))
            self.assertEqual([(h["name"], h["status"]) for h in live["hooks"]], [("arch", "running"), ("model", "pending")])
            self.assertEqual(live["pillars"]["harness"]["state"], "running")
            self.assertEqual((by_key[("acme-sample", 8)]["live"], by_key[("acme-sample", 8)]["status"]), (False, "pass"))
            self.assertTrue(by_key[("acme-web", 7)]["live"])
            # the run finished: its newer receipt beats the leftover snapshot
            _log_receipt(trail, _receipt(pr_number=7, local_layer_a={"status": "fail"}))
            client2 = _client(_load_plugin_api("factonio_test_p3a_cards_live_after"))
            gates = client2.get(f"{BASE}/cards?tenant=t1").json()["workstreams"]["t1"]["deterministic_gates"]
            by_key = {(g["repo_slug"], g["pr_number"]): g for g in gates}
            self.assertEqual((by_key[("acme-sample", 7)]["live"], by_key[("acme-sample", 7)]["status"]), (False, "fail"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
