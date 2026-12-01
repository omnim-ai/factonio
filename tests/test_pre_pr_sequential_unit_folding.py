"""Regression tests for pre-PR sequential/stacked Build card Delivery Unit isolation.

Covers both public boundaries:
1. Desktop ESM (`desktop/plugin.js`): `deliveryUnitKey` / `partitionWorkstreamUnits` /
   `flowHasRunningNode` on the sequential-unit-on-merged-PR scenario and sibling edge cases.
2. Backend metrics & Dashboard API (`metrics.thread_cards`, `GET /api/plugins/factonio/cards`,
   `GET /api/plugins/factonio/status`): unit-scoped `counts.unresolved_attention` must not
   fold a sequential pre-PR Build card into its parent Delivery Unit.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS, SMOKE_SCRIPT

_CUT = "const mod = await import(process.env.FC_PLUGIN_URL)"
_PRELUDE = SMOKE_SCRIPT[: SMOKE_SCRIPT.index(_CUT)] + _CUT + "\n"
_REPO_ROOT = PLUGIN_JS.parent.parent

_DESKTOP_REPRO_SCRIPT = r"""
{
  const P = mod
  const NOW = 1_800_000_000
  const pr = n => ({ repo: 'omnim-ai/factonio', number: n, url: `https://github.com/omnim-ai/factonio/pull/${n}` })
  const card = (id, phase, o = {}) => ({
    id, phase, status: 'done', created_at: NOW - 1000 + (o.at ?? 0),
    title: `[${phase}] ${id}`, parents: [], ...o,
  })

  const u1 = card('t_u1_impl', 'implement', { unit: 'unit-1-foundation', pr: pr(121), at: 1 })
  const u1d = card('t_u1_diff', 'verify-diff', { unit: 'unit-1-foundation', pr: pr(121), verdict: 'pass', parents: ['t_u1_impl'], at: 2 })
  const u1b = card('t_u1_bb', 'verify-blackbox', { unit: 'unit-1-foundation', pr: pr(121), verdict: 'pass', parents: ['t_u1_impl'], at: 3 })

  const u2a = card('t_u2_r0', 'implement', { unit: 'registry-rulesets-and-clone-paths', pr: pr(123), at: 10 })
  const u2b = card('t_u2_r1', 'implement', { unit: 'registry-rulesets-and-clone-paths', pr: pr(123), parents: ['t_u2_r0'], at: 20 })
  const u2c = card('t_0c552844', 'implement', { unit: 'registry-rulesets-and-clone-paths', pr: pr(123), parents: ['t_u2_r1'], at: 30 })
  const u2d = card('t_u2_diff', 'verify-diff', { unit: 'registry-rulesets-and-clone-paths', pr: pr(123), verdict: 'pass', parents: ['t_0c552844'], at: 31 })
  const u2b2 = card('t_u2_bb', 'verify-blackbox', { unit: 'registry-rulesets-and-clone-paths', pr: pr(123), verdict: 'pass', parents: ['t_0c552844'], at: 32 })

  const u3 = card('t_c482dc49', 'implement', {
    status: 'running', unit: 'merge-method-and-ask-defaults',
    pr: null, local_target: null, parents: ['t_0c552844'],
    active_duration_seconds: 1410, at: 40,
  })

  const cards = [u1, u1d, u1b, u2a, u2b, u2c, u2d, u2b2, u3]
  const byId = new Map(cards.map(c => [c.id, c]))
  const meta = {
    max_fix_rounds: 5,
    merged_prs: [
      { repo: 'omnim-ai/factonio', number: 121 },
      { repo: 'omnim-ai/factonio', number: 123 },
    ],
  }
  const part = P.partitionWorkstreamUnits(cards, cards, meta, [], [])
  const unit2 = part.units.find(u => u.key === 'pr:omnim-ai/factonio#123')
  const unit3 = part.units.find(u => u.key === 'card:t_c482dc49')

  const sameUnitRetry = card('t_u2_retry', 'implement', {
    status: 'running', unit: 'registry-rulesets-and-clone-paths',
    pr: null, local_target: null, parents: ['t_0c552844'], at: 41,
  })
  const unstampedSeq = card('t_legacy_u3', 'implement', {
    status: 'running', unit: null, pr: null, local_target: null,
    parents: ['t_legacy_u2'], at: 42,
  })
  const unstampedParent = card('t_legacy_u2', 'implement', {
    unit: null, pr: pr(123), at: 10,
  })

  const out = {
    u3Key: P.deliveryUnitKey(u3, byId),
    unitCount: part.units.length,
    unit2: unit2 ? {
      fixRounds: unit2.fixRounds,
      flowImpl: unit2.flow.impl,
      flowDiff: unit2.flow.diff,
      flowBb: unit2.flow.bb,
      flowGate: unit2.flow.gate.state,
      hasRunning: [unit2.flow.impl, unit2.flow.diff, unit2.flow.bb].includes('running'),
      state: unit2.state,
      isComplete: unit2.isComplete,
    } : null,
    unit3: unit3 ? {
      kind: unit3.kind,
      state: unit3.state,
      flowImpl: unit3.flow.impl,
      fixRounds: unit3.fixRounds,
    } : null,
    sameUnitRetryKey: P.deliveryUnitKey(sameUnitRetry, new Map([[u2c.id, u2c], [sameUnitRetry.id, sameUnitRetry]])),
    unstampedSeqKey: P.deliveryUnitKey(unstampedSeq, new Map([[unstampedParent.id, unstampedParent], [unstampedSeq.id, unstampedSeq]])),
  }
  console.log(JSON.stringify(out))
}
"""


def _load_plugin_api(name: str):
    spec = importlib.util.spec_from_file_location(name, _REPO_ROOT / "dashboard" / "plugin_api.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _client(mod):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(mod.router, prefix="/api/plugins/factonio")
    return TestClient(app)


def _seed_sequential_cards(db_path: Path, now_ts: float, *, child_unit: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=db_path) as conn:
        rows = [
            (
                "t_u2_impl",
                "[implement] Unit 2 registry rulesets",
                "done",
                "factonio:build",
                0,
                "- Unit: `registry-rulesets-and-clone-paths`\n",
                {"repo": "omnim-ai/factonio", "pr_number": 123},
            ),
            (
                "t_u2_diff",
                "[verify:diff] omnim-ai/factonio#123",
                "done",
                "factonio:verify-code",
                10,
                "- Unit: `registry-rulesets-and-clone-paths`\n",
                {"verdict": "reject"},
            ),
            (
                "t_u3_impl",
                "[implement] Unit 3 merge method defaults",
                "running",
                "factonio:build",
                20,
                f"- Unit: `{child_unit}`\n",
                None,
            ),
        ]
        for tid, title, status, skill, offset, body, meta in rows:
            created = now_ts - 1000 + offset
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at, started_at, body)"
                " VALUES (?, ?, 'factonio', ?, 'ws-seq', 'sess_seq', ?, ?, ?, ?)",
                (tid, title, status, json.dumps([skill]), created, created, body),
            )
            if meta is not None:
                conn.execute(
                    "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata)"
                    " VALUES (?, 'factonio', 'completed', ?, ?, 'completed', ?)",
                    (tid, created, created + 5, json.dumps(meta)),
                )
        conn.execute(
            "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
            ("t_u2_impl", "t_u2_diff"),
        )
        conn.execute(
            "INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
            ("t_u2_impl", "t_u3_impl"),
        )
        conn.commit()


class TestPrePrSequentialUnitFolding(unittest.TestCase):
    """Pre-PR sequential Build cards must not fold into a parent Delivery Unit."""

    def test_desktop_sequential_pre_pr_unit_stays_separate_from_merged_parent_pr(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        env = {**os.environ, "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run(
            [node, "--input-type=module"],
            input=_PRELUDE + _DESKTOP_REPRO_SCRIPT,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data["u3Key"], "card:t_c482dc49")
        self.assertEqual(data["unitCount"], 3)
        self.assertEqual(
            data["unit2"],
            {
                "fixRounds": 2,
                "flowImpl": "done",
                "flowDiff": "done",
                "flowBb": "done",
                "flowGate": "merged",
                "hasRunning": False,
                "state": "merged",
                "isComplete": True,
            },
        )
        self.assertEqual(
            data["unit3"],
            {"kind": "card", "state": "running", "flowImpl": "running", "fixRounds": 0},
        )
        self.assertEqual(data["sameUnitRetryKey"], "pr:omnim-ai/factonio#123")
        self.assertEqual(data["unstampedSeqKey"], "card:t_legacy_u3")

    def test_backend_api_sequential_pre_pr_unit_does_not_supersede_parent_reject(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            _seed_sequential_cards(
                home / "kanban.db", time.time(), child_unit="merge-method-and-ask-defaults"
            )
            res = metrics.thread_cards(home / "kanban.db", tenant="ws-seq")
            self.assertEqual(res["counts"]["unresolved_attention"], 1)
            client = _client(_load_plugin_api("factonio_test_seq_folding_distinct"))
            r_cards = client.get("/api/plugins/factonio/cards?tenant=ws-seq")
            self.assertEqual(r_cards.status_code, 200, r_cards.text)
            self.assertEqual(r_cards.json()["counts"]["unresolved_attention"], 1)
            r_status = client.get("/api/plugins/factonio/status")
            self.assertEqual(r_status.status_code, 200, r_status.text)
            self.assertEqual(r_status.json()["counts"]["unresolved_attention"], 1)

    def test_backend_api_same_unit_retry_still_attaches_and_supersedes(self):
        from factonio import metrics

        with isolated_hermes_home() as home:
            _seed_sequential_cards(
                home / "kanban.db", time.time(), child_unit="registry-rulesets-and-clone-paths"
            )
            res = metrics.thread_cards(home / "kanban.db", tenant="ws-seq")
            self.assertEqual(res["counts"]["unresolved_attention"], 0)


if __name__ == "__main__":
    unittest.main()
