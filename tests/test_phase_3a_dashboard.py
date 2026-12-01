"""Automated Checks (``deterministic_verify``) and CI pre-gate on the Dashboard API and the Desktop UI.

API: ``GET /repos`` / ``PATCH /repos/{slug}`` ``gate_verify_on_ci`` (set, clear, 422 without mutating
``repos.json``) and the read-only, barrier-scrubbed ``workstreams[tenant].deterministic_gates`` on ``GET /cards``.
Desktop: the pure ``resolveUnitPhase3a`` / ``computeUnitFlow`` / ``resolveGateVerifyOnCi`` contracts, the rendered
vertical pipeline (``.fc-vf``), the Repositories CI pre-gate field and the Decision Trail pills, all with GLOSSARY
copy only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS
from tests.test_desktop_sidebar_ia_v2 import PRELUDE
from tests.test_phase_3a_core import SHA, _ci, _receipt, _register, _store
from tests.test_watchdog_metrics_api import _client, _load_plugin_api

BASE = "/api/plugins/factonio"
# User-facing wording only: contract identifiers such as `resolveUnitPhase3a` / `layer_a_deterministic` stay.
FORBIDDEN_COPY = re.compile(r"layer\s+a\b|layer\s+b\b|phase\s+3a\b|phase\s+3b\b", re.I)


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
            r = client.patch(f"{BASE}/repos/acme-sample", json={"gate_verify_on_ci": "always"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual((r.json()["repo"]["gate_verify_on_ci"], r.json()["repo"]["effective_gate_verify_on_ci"]),
                             ("always", "always"))
            self.assertEqual(_store(home)["acme-sample"]["gate_verify_on_ci"], "always")
            for clear in (None, "inherit"):
                client.patch(f"{BASE}/repos/acme-sample", json={"gate_verify_on_ci": "never"})
                r = client.patch(f"{BASE}/repos/acme-sample", json={"gate_verify_on_ci": clear})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertIsNone(r.json()["repo"]["gate_verify_on_ci"])
                self.assertEqual(r.json()["repo"]["effective_gate_verify_on_ci"], "auto")
                self.assertNotIn("gate_verify_on_ci", _store(home)["acme-sample"])

    def test_invalid_values_are_422_and_never_touch_repos_json(self):
        with isolated_hermes_home() as home:
            _register(home)
            client = self._client("factonio_test_p3a_repos_422")
            client.patch(f"{BASE}/repos/acme-sample", json={"gate_verify_on_ci": "always"})
            path = home / "plugin-data" / "factonio" / "repos.json"
            before = path.read_bytes()
            for bad in ("", "  ", "sometimes", 5, True, ["auto"], {"policy": "auto"}, "auto\x00"):
                r = client.patch(f"{BASE}/repos/acme-sample", json={"gate_verify_on_ci": bad})
                self.assertEqual(r.status_code, 422, (bad, r.text))
                r = client.patch(f"{BASE}/repos/acme-sample", json={"merge_policy": "ask", "gate_verify_on_ci": bad})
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
                               scenario_symptom_errors=["scenario-01 failed"], formal_spec={"status": "fail", "in_sync": False, "checked": True,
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


NODE_SCRIPT = r"""
const P = mod
const R = {}
const T = 'acme-api-checks'
const at = s => 1_800_000_000 + s
const TS = '2027-03-01T00:00:00Z'
const pr = n => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = o => ({ ...base, tenant: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const gate = o => ({ decision_id: 'd_aaaaaaaaaaaa', ts: TS, repo: 'acme-api', target_mode: 'pr', branch: null, base_branch: 'main',
  head_sha: 'a'.repeat(40), status: 'pass', ok: true, harness_present: true, local_layer_a: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true,
  counts: { harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0 },
  blackbox_mode: null, ...o })
const counts = o => ({ harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0, ...o })
const unit = (n, extra = {}) => ({ kind: 'pr', number: n, cards: [c({ id: `i${n}`, phase: 'implement', pr: pr(n), at: 1 })], ...extra })

// --- pure resolveUnitPhase3a ---------------------------------------------------------------
{
  const view = (g, u = unit(1)) => P.resolveUnitPhase3a(u, [g])
  R.pass = view(gate({ pr_number: 1, ci_gate: { policy: 'always', required: true, status: 'pass' }, counts: counts({ ci_passed: 6 }) }))
  R.fast = view(gate({ pr_number: 1, blackbox_mode: 'layer_a_deterministic' }))
  R.harnessFail = view(gate({ pr_number: 1, status: 'fail', local_layer_a: 'fail', counts: counts({ harness_passed: 2 }) }))
  R.formalFail = view(gate({ pr_number: 1, status: 'fail', formal_spec: 'fail', formal_in_sync: false, counts: counts({ formal_stale: 1 }) }))
  R.loosened = view(gate({ pr_number: 1, status: 'fail', gate_loosening: true, counts: counts({ gate_loosening_findings: 1 }) }))
  R.ciFail = view(gate({ pr_number: 1, status: 'fail', ci_gate: { policy: 'always', required: true, status: 'fail' }, counts: counts({ ci_passed: 5, ci_failed: 1 }) }))
  R.pending = view(gate({ pr_number: 1, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }))
  R.noHarness = view(gate({ pr_number: 1, harness_present: false, local_layer_a: 'skipped', formal_spec: 'skipped' }))
  const bare = o => gate({ pr_number: 1, harness_present: false, local_layer_a: 'skipped', formal_spec: 'skipped', ...o })
  R.noHarnessScriptFail = view(bare({ status: 'fail', ok: false, local_layer_a: 'fail' }))
  R.noHarnessCiFail = view(bare({ status: 'fail', ok: false, ci_gate: { policy: 'always', required: true, status: 'fail' }, counts: counts({ ci_passed: 5, ci_failed: 1 }) }))
  R.noHarnessCiPending = view(bare({ status: 'pending', ok: false, ci_gate: { policy: 'always', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }))
  R.noHarnessPassCiPending = view(bare({ ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_pending: 1 }) }))
  R.noHarnessUnknown = view(bare({ status: 'bogus' }))
  R.noHarnessSkippedCiPass = view(bare({ status: 'skipped', ci_gate: { policy: 'always', required: true, status: 'pass' }, counts: counts({ ci_passed: 6 }) }))
  R.unknown = view(gate({ pr_number: 1, status: 'bogus', local_layer_a: 'bogus' }))
  R.fastFail = view(gate({ pr_number: 1, status: 'fail', blackbox_mode: 'layer_a_deterministic' }))
  R.local = P.resolveUnitPhase3a({ kind: 'local', branch: 'feat/x', cards: [] }, [gate({ target_mode: 'local', pr_number: null, branch: 'feat/x', formal_spec: 'skipped' })])
  R.otherPr = view(gate({ pr_number: 2 }))
  R.stale = view(gate({ pr_number: 1, ts: '2020-01-01T00:00:00Z', status: 'fail' }))
  // Older backend: no deterministic_gates, the newest active /trail receipt row is the fallback (never fast).
  const ev = { target_mode: 'pr', pr_number: 1, head_sha: 'a'.repeat(40), status: 'fail', harness_present: true,
    local_layer_a: { status: 'pass' }, formal_spec: { status: 'fail', in_sync: false, hook_count: 2, stale_count: 1 },
    ci_gate: { policy: 'auto', status: 'skipped' }, gate_loosening: { checked: true, loosened: false, findings: [] },
    hook_results: [{ ok: true }, { ok: true }], blackbox_mode: 'layer_a_deterministic' }
  R.trail = P.resolveUnitPhase3a(unit(1), null, [
    { id: 'd_old', decision: 'deterministic_verify', ts: '2027-02-01T00:00:00Z', evidence: { ...ev, status: 'pass' } },
    { id: 'd_new', decision: 'deterministic_verify', ts: TS, evidence: ev },
    { id: 'd_sup', decision: 'deterministic_verify', ts: '2027-04-01T00:00:00Z', is_superseded: true, evidence: { ...ev, status: 'pass' } }])
}
// --- cross-repository isolation: acme/api#7 and acme/web#7 share one workstream ------------------
{
  const prr = (repo, n) => ({ repo, number: n, url: `https://github.com/${repo}/pull/${n}` })
  const cards = [c({ id: 'xa', phase: 'implement', pr: prr('acme/api', 7), at: 1 }), c({ id: 'xw', phase: 'implement', pr: prr('acme/web', 7), at: 2 })]
  const view = part => Object.fromEntries(part.units.map(u => [u.key, { state: u.state, badge: u.badge, checks: u.checks ? u.checks.status : null,
    fast: u.checks ? u.checks.fastPath : null, diff: u.flow.diff, bb: u.flow.bb }]))
  const meta = gates => ({ max_fix_rounds: 3, merged_prs: [], deterministic_gates: gates })
  const api = { repo: 'acme-api', repo_slug: 'acme-api', pr_number: 7 }
  R.xrepo = {
    fail: view(P.partitionWorkstreamUnits(cards, cards, meta([gate({ ...api, status: 'fail', local_layer_a: 'fail' })]), [], [])),
    pending: view(P.partitionWorkstreamUnits(cards, cards, meta([gate({ ...api, status: 'pending', ci_gate: { policy: 'always', required: true, status: 'pending' } })]), [], [])),
    fast: view(P.partitionWorkstreamUnits(cards, cards, meta([gate({ ...api, blackbox_mode: 'layer_a_deterministic' })]), [], [])),
    slashSpelling: view(P.partitionWorkstreamUnits(cards, cards, meta([gate({ repo: 'Acme/API', pr_number: 7, status: 'fail' })]), [], [])),
    repoLess: view(P.partitionWorkstreamUnits(cards, cards, meta([gate({ repo: null, pr_number: 7, status: 'fail' })]), [], [])),
    trail: view(P.partitionWorkstreamUnits(cards, cards, {}, [
      { id: 'd_x1', decision: 'deterministic_verify', ts: TS, repo_slug: 'acme-api',
        evidence: { target_mode: 'pr', pr_number: 7, head_sha: 'a'.repeat(40), status: 'fail', harness_present: true, local_layer_a: { status: 'fail' } } },
      { id: 'd_x2', decision: 'deterministic_verify', ts: TS,
        evidence: { target_mode: 'pr', repo: 'acme/web', pr_number: 7, head_sha: 'a'.repeat(40), status: 'pending', harness_present: true,
          ci_gate: { status: 'pending' } } }], [])),
  }
}
// --- pure computeUnitFlow with Automated Checks ------------------------------------------
{
  const cards = [c({ id: 'fi', phase: 'implement', pr: pr(3), at: 1 })]
  const v = g => P.resolveUnitPhase3a({ kind: 'pr', number: 3, cards }, [g])
  const flow = (g, merged = false) => P.computeUnitFlow({ cards }, [], merged, 3, v(g))
  R.flowHeld = flow(gate({ pr_number: 3, status: 'fail', local_layer_a: 'fail' }))
  R.flowWait = flow(gate({ pr_number: 3, status: 'pending', ci_gate: { status: 'pending' } }))
  R.flowFast = flow(gate({ pr_number: 3, blackbox_mode: 'layer_a_deterministic' }))
  R.flowMergedFail = flow(gate({ pr_number: 3, status: 'fail' }), true)
  R.flowNoChecks = P.computeUnitFlow({ cards }, [], false, 3)
  const lanes = [...cards, c({ id: 'fd', phase: 'verify-diff', status: 'running', pr: pr(3), parents: ['fi'], at: 2 })]
  R.flowLaneWins = P.computeUnitFlow({ cards: lanes }, [], false, 3, v(gate({ pr_number: 3, status: 'fail' })))
  const retry = [
    c({ id: 'ri1', phase: 'implement', pr: pr(4), at: 1 }),
    c({ id: 'ri2', phase: 'implement', pr: pr(4), at: 2 }),
  ]
  R.retryChecks = P.computeUnitFlow({ cards: retry }, [], false, 3, { status: 'fail', blocked: true, fastPath: false }).retry
  R.retryVerify = P.computeUnitFlow({ cards: [retry[0], c({ id: 'rd', phase: 'verify-diff', verdict: 'reject', pr: pr(4), parents: ['ri1'], at: 1.5 }), retry[1]] }, [], false, 3, null).retry
}
// --- resolveGateVerifyOnCi / ciPreGateHint -----------------------------------------------
{
  const d = { gate_verify_on_ci: 'auto', default_rigor: 'standard' }
  R.ci = {
    override: P.resolveGateVerifyOnCi({ gate_verify_on_ci: 'always', effective_gate_verify_on_ci: 'always' }, d),
    inherit: P.resolveGateVerifyOnCi({ gate_verify_on_ci: null, effective_gate_verify_on_ci: 'auto' }, d),
    invalid: P.resolveGateVerifyOnCi({ gate_verify_on_ci: null, effective_gate_verify_on_ci: null }, d),
    bogus: P.resolveGateVerifyOnCi({ gate_verify_on_ci: 'sometimes' }, d),
    olderBackend: P.resolveGateVerifyOnCi({}, d),
  }
  R.hint = {
    autoHigh: P.ciPreGateHint({ gate_verify_on_ci: '', default_rigor: 'high' }, {}, d),
    autoStd: P.ciPreGateHint({ gate_verify_on_ci: 'auto', default_rigor: '' }, {}, d),
    always: P.ciPreGateHint({ gate_verify_on_ci: 'always' }, {}, d),
    never: P.ciPreGateHint({ gate_verify_on_ci: 'never' }, {}, d),
  }
}
// --- Decision Trail pills -------------------------------------------------------------------
{
  const row = (result, ev) => ({ id: 'd_1', decision: 'deterministic_verify', phase: 'verify', result, evidence: ev })
  const ev = { pr_number: 88, head_sha: '3e2f1a0b9c8d77', local_layer_a: { status: 'pass', scripts_run: 3 }, formal_spec: { status: 'skipped' },
    ci_gate: { status: 'pending', policy: 'auto' }, blackbox_mode: 'layer_a_deterministic', target_mode: 'pr', repo: 'acme/api',
    schema_version: 1, harness_present: true, public_errors: ['holdout/x.py exploded'], changed_files: ['a.py'] }
  R.pills = P.evidencePills(row('pending', ev), 'acme/api')
  R.localPills = P.evidencePills(row('pass', { branch: 'feat/x', base_branch: 'main', head_sha: 'b7c8d9e0f1a2', local_layer_a: { status: 'pass' } }), null)
  R.scan = P.scanEvidence(row('pending', ev), null, 3)
  R.tones = ['pass', 'fail', 'pending'].map(r => [P.trailTier(row(r, ev), null), P.isAttentionDecision(row(r, ev), null)])
}
// --- rendered sidebar pipeline ---------------------------------------------------------------
{
  const cards = [
    c({ id: 'a1', phase: 'implement', title: '[implement] blocked', pr: pr(85), at: 1 }),
    c({ id: 'b1', phase: 'implement', title: '[implement] waiting', pr: pr(88), at: 2 }),
    c({ id: 'f1', phase: 'implement', title: '[implement] fast', pr: pr(84), at: 3 }),
    c({ id: 'f2', phase: 'verify-diff', status: 'running', title: '[verify-diff] fast', pr: pr(84), parents: ['f1'], at: 4 }),
  ]
  const gates = [
    gate({ pr_number: 85, status: 'fail', local_layer_a: 'fail', counts: counts({ harness_passed: 2 }) }),
    gate({ pr_number: 88, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }),
    gate({ pr_number: 84, blackbox_mode: 'layer_a_deterministic' }),
  ]
  cardsState = { data: { cards, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: [], deterministic_gates: gates } } }, isLoading: false, isError: false }
  trailState = { data: { decisions: [] }, isLoading: false, isError: false }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  let tree = expandDisclosures(m, m.render())
  // The Automated Checks breakdown (`why`) lives in the stage's detail strip: select it on each unit.
  const nUnits = findAll(tree, n => n.props.className === 'fc-sb-unit').length
  for (let i = 0; i < nUnits; i++) tree = selectStage(m, tree, i, 'checks')
  const strings = (node, out = []) => {
    if (node == null || typeof node === 'boolean') return out
    if (typeof node !== 'object') { out.push(String(node)); return out }
    if (Array.isArray(node)) { node.forEach(n => strings(n, out)); return out }
    for (const [k, v] of Object.entries(node.props || {})) {
      if (k === 'children') strings(v, out)
      else if (typeof v === 'string' || typeof v === 'number') out.push(String(v))
    }
    return out
  }
  const norm = n => text(n).replace(/\s+/g, ' ').trim()
  R.units = Object.fromEntries(findAll(tree, n => n.props.className === 'fc-sb-unit').map(h => {
    const u = h.node
    const f = find(u, n => n.props.className === 'fc-vf')?.node
    const checks = f && find(f, n => String(n.props.className || '').split(' ').includes('fc-vf-checks'))?.node
    return [u.props['data-unit'], {
      state: u.props['data-state'], open: u.props['data-open'],
      badge: norm(find(u, n => n.props.className === 'fc-sb-badge').node),
      held: f?.props['data-held'] ?? null, aria: f?.props['aria-label'] ?? null,
      nodes: f ? findAll(f, n => typeof n.props['data-node'] === 'string').map(x => [x.node.props['data-node'], x.node.props['data-state']]) : [],
      checks: checks ? { status: checks.props['data-status'], fast: checks.props['data-fast'] ?? null,
        rows: findAll(checks, n => n.props.className === 'fc-vf-ck').map(x => [x.node.props['data-check'], x.node.props['data-state'], norm(x.node)]),
        // The blocking pillar's inline `Held` callout, else the calm lead note.
        why: (() => { const w = find(u, n => String(n.props.className || '').split(' ').includes('fc-vf-ck-held')) || find(u, n => n.props.className === 'fc-vf-why'); return w ? [norm(w.node), w.node.props.role ?? null] : null })(),
        word: norm(find(checks, n => n.props.className === 'fc-vf-ck-pill').node),
        breakdown: findAll(u, n => n.props.className === 'fc-vf-ck-row').map(x => [x.node.props['data-check'], x.node.props['data-state'], find(x.node, n => n.props['data-action'] === 'toggle-check-pillar').node.props['aria-expanded'], norm(find(x.node, n => n.props.className === 'fc-vf-ck-row-btn').node)]),
        sha: (() => { const s = find(u, n => n.props.className === 'fc-sb-detail-sha'); return s ? norm(s.node) : null })() } : null,
      spinners: findAll(u, n => ['fc-vf-spin', 'fc-sb-spin'].includes(n.props.className)).length,
      sweeps: findAll(u, n => n.props.className === 'fc-vf-sweep').length,
    }]
  }))
  const all = strings(tree)
  R.jargon = all.filter(s => /layer\s*a\b|layer\s*b\b|phase\s*3a\b|phase\s*3b\b/i.test(s))
  R.rawIds = all.filter(s => /\b[td]_[0-9a-f]{6,}\b/.test(s))
}
// --- Repositories: CI pre-gate cell, defaults line and editor ---------------------------------
{
  const repo = (slug, own, eff, rigor = null) => ({ slug, repo: `acme/${slug}`, path: `/w/${slug}`, default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto',
    max_fix_rounds: 3, design_provider: null, design_approval: null, effective_design_provider: 'auto', effective_design_approval: 'ask',
    default_rigor: rigor, effective_default_rigor: rigor || 'standard', gate_verify_on_ci: own, effective_gate_verify_on_ci: eff, models: {} })
  const data = { repos: [repo('aa', null, 'auto', 'high'), repo('bb', 'always', 'always'), repo('cc', 'never', 'never'), repo('dd', null, null)],
    defaults: { merge_policy: 'auto', publish_policy: 'auto', max_fix_rounds: 3, design_provider: 'auto', design_approval: 'ask', default_rigor: 'standard', gate_verify_on_ci: 'auto' } }
  const client = { invalidateQueries: () => {} }
  const m = mountRepos({ data, client })
  let tree = m.render()
  const norm = n => text(n).replace(/\s+/g, ' ').trim()
  R.repos = {
    defaults: norm(find(tree, n => n.props['data-field'] === 'defaults').node),
    pills: findAll(tree, n => n.props['data-field'] === 'gate_verify_on_ci' && n.type === 'span').map(h => [h.node.props['data-src'], h.node.props['data-pol'] ?? null, norm(h.node), h.node.props.title]),
  }
  fire(find(tree, n => n.props['data-action'] === 'edit-repo')); tree = m.render()
  const field = () => find(tree, n => n.props.className === 'fc-field' && n.props['data-field'] === 'gate_verify_on_ci').node
  const sel = () => find(field(), n => n.type === 'select').node
  R.editor = {
    rows: findAll(tree, n => String(n.props.className || '').startsWith('fc-ed-row ')).map(h => [h.node.props.className, findAll(h.node, x => x.props.className === 'fc-field').map(x => x.node.props['data-field'])]),
    label: norm(find(field(), n => n.type === 'label').node),
    options: findAll(sel(), n => n.type === 'option').map(h => [h.node.props.value, norm(h.node)]),
    hint: norm(find(field(), n => n.props.className === 'fc-field-hint').node),
    describedBy: sel().props['aria-describedby'],
  }
  sel().props.onChange({ target: { value: 'never' } }); tree = m.render()
  R.editor.dirty = norm(find(tree, n => String(n.props.className || '').includes('fc-ed-msg')).node)
  R.editor.hintNever = norm(find(field(), n => n.props.className === 'fc-field-hint').node)
}
console.log(JSON.stringify(R))
"""


def run_node() -> dict[str, Any]:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + "const plugin = mod.default\n{\n" + NODE_SCRIPT + "\n}\n",
                              capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestAutomatedChecksDesktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_node()

    def test_node_check_passes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        subprocess.run([node, "--check", str(PLUGIN_JS)], check=True, capture_output=True, timeout=60)

    def test_resolve_pass_fast_and_local(self):
        p = self.r["pass"]
        self.assertEqual((p["status"], p["blocked"], p["fastPath"]), ("pass", False, False))
        self.assertEqual((p["harness"], p["formal"], p["ci"]), ({"state": "pass", "n": "3/3"}, {"state": "pass"},
                                                              {"state": "pass", "n": "6/6", "policy": "always"}))
        self.assertEqual((p["lead"], p["reason"], p["decisionId"]), (None, None, "d_aaaaaaaaaaaa"))
        f = self.r["fast"]
        self.assertEqual((f["fastPath"], f["harness"]["state"], f["ci"], f["lead"]),
                         (True, "fast", {"state": "skipped", "n": None, "policy": "auto"}, "Behavior Check covered by Harness"))
        self.assertEqual((self.r["local"]["lead"], self.r["local"]["reason"]), ("Local branch", "GitHub CI skipped"))
        self.assertFalse(self.r["fastFail"]["fastPath"], "a failing receipt never earns the fast-path")

    def test_resolve_fail_reasons_use_glossary_phrases(self):
        self.assertEqual([self.r[k]["lead"] for k in ("harnessFail", "formalFail", "loosened", "ciFail")], ["AI checks held"] * 4)
        self.assertEqual(self.r["harnessFail"]["reason"], "Harness failed (2/3 checks passed)")
        self.assertEqual(self.r["formalFail"]["reason"], "Formal Check out of sync (1 of 1 stale)")
        self.assertEqual(self.r["loosened"]["reason"], "Gate Loosening detected (1 finding)")
        self.assertEqual((self.r["loosened"]["harness"]), {"state": "fail", "n": None})
        self.assertEqual(self.r["ciFail"]["reason"], "GitHub CI failed (5/6 checks passed)")
        w = self.r["pending"]
        self.assertEqual((w["status"], w["blocked"], w["lead"], w["reason"], w["ci"]["n"]),
                         ("pending", True, "Waiting on GitHub CI", "2 checks pending", "4/6"))
        n = self.r["noHarness"]
        self.assertEqual((n["status"], n["harness"]["state"], n["lead"], n["reason"]),
                         ("skipped", "skipped", "No Harness in this repository", "AI checks run directly"))

    def test_no_harness_never_hides_a_failing_or_pending_receipt(self):
        def shape(key: str) -> tuple[Any, ...]:
            v = self.r[key]
            return (v["status"], v["blocked"], v["harness"]["state"], v["lead"], v["reason"])

        self.assertEqual(shape("noHarnessScriptFail"), ("fail", True, "skipped", "AI checks held", "Automated Checks failed"))
        self.assertEqual(shape("noHarnessCiFail"), ("fail", True, "skipped", "AI checks held", "GitHub CI failed (5/6 checks passed)"))
        self.assertEqual(shape("noHarnessCiPending"), ("pending", True, "skipped", "Waiting on GitHub CI", "2 checks pending"))
        self.assertEqual(shape("noHarnessPassCiPending"), ("pending", True, "skipped", "Waiting on GitHub CI", "1 check pending"))
        self.assertEqual(shape("noHarnessUnknown")[:3], ("pending", True, "skipped"))
        for key in ("noHarness", "noHarnessSkippedCiPass"):
            self.assertEqual(shape(key), ("skipped", False, "skipped", "No Harness in this repository", "AI checks run directly"))
        for key in ("noHarnessScriptFail", "noHarnessCiFail", "noHarnessCiPending", "noHarnessPassCiPending"):
            self.assertFalse(FORBIDDEN_COPY.search(f"{self.r[key]['lead']} {self.r[key]['reason']}"))

    def test_resolve_fails_closed(self):
        u = self.r["unknown"]
        self.assertEqual((u["status"], u["blocked"], u["harness"]["state"]), ("pending", True, "pending"))
        self.assertIsNone(self.r["otherPr"], "a receipt for another PR never matches")
        self.assertIsNone(self.r["stale"], "a Build newer than the receipt has not been checked yet")
        t = self.r["trail"]
        self.assertEqual((t["status"], t["decisionId"], t["fastPath"], t["harness"]["n"], t["reason"]),
                         ("fail", "d_new", False, "2/2", "Formal Check out of sync (1 of 2 stale)"))

    def test_cross_repository_same_number_units_never_share_receipts(self):
        x = self.r["xrepo"]
        api, web = "pr:acme/api#7", "pr:acme/web#7"
        clean = {"state": "done", "badge": "Passed", "checks": None, "fast": None, "diff": "pending", "bb": "pending"}
        for case in ("fail", "pending", "fast", "slashSpelling", "repoLess"):
            self.assertEqual(x[case][web], clean, case)
        self.assertEqual((x["fail"][api]["badge"], x["fail"][api]["checks"], x["fail"][api]["diff"], x["fail"][api]["bb"]),
                         ("Blocked", "fail", "held", "held"))
        self.assertEqual((x["pending"][api]["badge"], x["pending"][api]["checks"], x["pending"][api]["diff"]),
                         ("Waiting on CI", "pending", "held"))
        self.assertEqual((x["fast"][api]["checks"], x["fast"][api]["fast"], x["fast"][api]["bb"]), ("pass", True, "fast"))
        self.assertEqual(x["slashSpelling"][api]["checks"], "fail", "owner/repo and owner-repo name one repository")
        self.assertEqual(x["repoLess"][api], clean, "a receipt without a repository never attaches to a repo-scoped unit")
        self.assertEqual((x["trail"][api]["checks"], x["trail"][web]["checks"]), ("fail", "pending"))

    def test_compute_unit_flow_holds_and_fast_paths_lane_less_checks(self):
        h = self.r["flowHeld"]
        self.assertEqual((h["checks"], h["diff"], h["bb"], h["gate"]), ("fail", "held", "held", {"label": "Merge Gate", "state": "pending"}))
        self.assertEqual((self.r["flowWait"]["diff"], self.r["flowWait"]["checks"]), ("held", "pending"))
        self.assertEqual((self.r["flowFast"]["diff"], self.r["flowFast"]["bb"]), ("pending", "fast"))
        m = self.r["flowMergedFail"]
        self.assertEqual((m["diff"], m["gate"]["state"]), ("pending", "merged"), "merged units never read held")
        self.assertEqual((self.r["flowNoChecks"]["checks"], self.r["flowNoChecks"]["retry"]), (None, None))
        self.assertEqual((self.r["flowLaneWins"]["diff"], self.r["flowLaneWins"]["bb"]), ("running", "held"))
        self.assertEqual(self.r["retryChecks"], {"n": 1, "max": 3, "state": "active", "from": "checks"})
        self.assertEqual(self.r["retryVerify"], {"n": 1, "max": 3, "state": "active", "from": "verify"})

    def test_resolve_gate_verify_on_ci_and_hint(self):
        ci = self.r["ci"]
        self.assertEqual(ci["override"], {"value": "always", "inherited": False, "effective": "always"})
        self.assertEqual(ci["inherit"], {"value": None, "inherited": True, "effective": "auto"})
        self.assertEqual(ci["invalid"], {"value": None, "inherited": True, "effective": None})
        self.assertEqual(ci["bogus"], {"value": None, "inherited": True, "effective": "auto"})
        self.assertEqual(ci["olderBackend"]["effective"], "auto")
        h = self.r["hint"]
        self.assertEqual(h["autoHigh"], "High-rigor PRs wait for GitHub CI before AI checks run — this repository is high "
                                        "rigor, so its PRs wait. Local branches always skip remote CI. (inherited)")
        self.assertEqual(h["autoStd"], "High-rigor PRs wait for GitHub CI before AI checks run; this repository is standard, "
                                       "so automated checks run locally. Local branches always skip remote CI.")
        self.assertEqual(h["always"], "Every PR waits for GitHub CI before AI checks run. Local branches always skip remote CI.")
        self.assertEqual(h["never"], "Automated checks run locally only; GitHub CI is checked at the Merge Gate. Local "
                                     "branches always skip remote CI.")

    def test_trail_pills_are_ordered_scrubbed_and_toned(self):
        pills = [(p["key"], p.get("label"), p["text"], p.get("tone")) for p in self.r["pills"]]
        self.assertEqual(pills, [
            ("pr_number", None, "PR #88", None), ("harness", "Harness", "pass", "ok"), ("formal", "Formal", "skipped", "muted"),
            ("ci", "CI", "pending", "warn"), ("fast", None, "Fast-path", "info"), ("head_sha", None, "3e2f1a0", None),
        ])
        self.assertEqual(self.r["pills"][3]["title"], "GitHub CI pending · CI pre-gate auto")
        self.assertEqual(self.r["pills"][4]["title"], "Behavior Check covered by Harness")
        self.assertEqual([p["text"] for p in self.r["localPills"]], ["feat/x → main", "pass", "b7c8d9e"])
        self.assertEqual([p["key"] for p in self.r["scan"]["top"]], ["pr_number", "harness", "formal", "ci"])
        text = json.dumps(self.r["pills"])
        for leaked in ("holdout", "exploded", "a.py", "schema_version", "acme/api\"", "scripts_run"):
            self.assertNotIn(leaked, text)
        self.assertEqual(self.r["tones"], [[2, False], [1, True], [2, False]])

    def test_rendered_units_hold_wait_and_fast_path(self):
        u = self.r["units"]
        blocked = u["pr:acme/api#85"]
        self.assertEqual((blocked["state"], blocked["badge"], blocked["open"], blocked["held"]), ("attention", "Blocked", "true", "fail"))
        # The A2 spine puts the Automated Checks stage (status in `data-status`) between Build and the split.
        self.assertEqual(blocked["nodes"], [["build", "done"], ["checks", None], ["code", "held"], ["behavior", "held"], ["gate", "pending"]])
        self.assertEqual(blocked["checks"]["rows"], [["harness", "fail", "Harness 2/3 : failed"], ["formal", "pass", "Formal Passed : passed"],
                                                     ["ci", "skipped", "CI Skipped : skipped"]])
        # The inline breakdown: the blocking pillar starts expanded and carries the `Held` callout.
        self.assertEqual(blocked["checks"]["breakdown"], [["harness", "fail", "true", "Harness 2/3"], ["formal", "pass", "false", "Formal Check Passed"],
                                                          ["ci", "skipped", "false", "GitHub CI Skipped"]])
        self.assertEqual(blocked["checks"]["why"], ["Held AI checks held · Harness failed (2/3 checks passed)", "status"])
        self.assertEqual(blocked["checks"]["word"], "Blocked")
        self.assertEqual(blocked["checks"]["sha"], "Head aaaaaaa")
        self.assertIn("Automated Checks Blocked; Code Check Held; Behavior Check Held; Merge Gate Waiting", blocked["aria"])
        wait = u["pr:acme/api#88"]
        self.assertEqual((wait["state"], wait["badge"], wait["held"], wait["checks"]["word"]), ("gate_wait", "Waiting on CI", "pending", "Running"))
        self.assertEqual(wait["checks"]["rows"][2], ["ci", "pending", "CI Waiting 4/6 : waiting"])
        self.assertEqual(wait["checks"]["breakdown"][2], ["ci", "pending", "true", "GitHub CI Waiting 4/6"])
        self.assertEqual(wait["checks"]["why"], ["Held Waiting on GitHub CI · 2 checks pending", "status"])
        # Pending checks run: the Automated Checks stage wears the calm sweep.
        self.assertEqual(wait["sweeps"], 1)
        fast = u["pr:acme/api#84"]
        self.assertEqual((fast["state"], fast["held"], fast["checks"]["fast"], fast["checks"]["word"]), ("running", None, "true", "Fast-path"))
        self.assertEqual(fast["nodes"], [["build", "done"], ["checks", None], ["code", "running"], ["behavior", "fast"], ["gate", "pending"]])
        self.assertEqual(fast["checks"]["why"], ["Behavior Check covered by Harness", None])
        # A2 calm spine: the running Code tile's 1px sweep is the unit's only live cue; nothing spins.
        self.assertEqual((fast["spinners"], fast["sweeps"]), (0, 1))

    def test_rendered_copy_has_no_internal_jargon_or_raw_ids(self):
        self.assertEqual(self.r["jargon"], [])
        self.assertEqual(self.r["rawIds"], [])

    def test_repositories_ci_pre_gate_cell_defaults_and_editor(self):
        repos = self.r["repos"]
        self.assertTrue(repos["defaults"].endswith(" · rigor standard · CI pre-gate auto"), repos["defaults"])
        self.assertEqual([p[:3] for p in repos["pills"]], [
            # The `CI` label sits in the Merge Gate label column; the value cell carries the policy only.
            ["inherit", "auto", "auto (inherited)"], ["set", "always", "always"], ["set", "never", "never"], ["inherit", None, "— (inherited)"],
        ])
        self.assertEqual(repos["pills"][1][3], "CI pre-gate always: every PR waits for GitHub CI (repository override)")
        ed = self.r["editor"]
        self.assertEqual(ed["rows"][1], ["fc-ed-row fc-ed-row--4", ["design_provider", "design_approval", "default_rigor", "gate_verify_on_ci"]])
        self.assertEqual(ed["label"], "CI pre-gate")
        self.assertEqual(ed["options"], [["", "Inherit (auto)"], ["auto", "auto"], ["always", "always"], ["never", "never"]])
        self.assertTrue(ed["describedBy"].endswith("-gate_verify_on_ci-h"))
        self.assertIn("this repository is high rigor, so its PRs wait", ed["hint"])
        self.assertTrue(ed["hint"].endswith("(inherited)"))
        self.assertEqual(ed["dirty"], "1 unsaved change · CI pre-gate")
        self.assertTrue(ed["hintNever"].startswith("Automated checks run locally only"))


class TestDesktopCopyGuards(unittest.TestCase):
    def test_plugin_source_never_names_internal_layers_or_phases(self):
        src = PLUGIN_JS.read_text(encoding="utf-8")
        self.assertEqual(FORBIDDEN_COPY.findall(src), [])

    def test_v1_flow_classes_are_gone_and_tokens_only(self):
        src = PLUGIN_JS.read_text(encoding="utf-8")
        self.assertNotIn("fc-sb-flow", src)
        self.assertNotIn("UnitFlowSvg", src)
        vf = "\n".join(line for line in src.splitlines() if line.startswith(".fc-vf"))
        self.assertTrue(vf)
        self.assertNotRegex(vf, r"#[0-9a-fA-F]{3,8}\b|\b(rgb|rgba|hsl|hsla)\(|font-family:(?!\s*var\()")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
