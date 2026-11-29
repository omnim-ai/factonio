"""Sidebar IA v2 pure core and style contracts (desktop/plugin.js).

Runs the exported derivation helpers (``deliveryUnitKey``, ``isSupersededVerdict``,
``isUnresolvedVerdict``, ``isUnitMerged``, ``computeUnitRounds``, ``computeUnitFlow``,
``partitionWorkstreamUnits``) under Node with the same in-memory SDK/React stubs as
``tests/test_desktop_plugin.py``, and lints the IA v2 CSS / SVG for the binding
DESIGN.md rules (token-only paint, reduced motion, approved polish tweaks).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS, SMOKE_SCRIPT

_CUT = "const mod = await import(process.env.FC_PLUGIN_URL)"
PRELUDE = SMOKE_SCRIPT[: SMOKE_SCRIPT.index(_CUT)] + _CUT + "\n"

CORE_SCRIPT = r"""
{
const P = mod
const NOW = 1_800_000_000
const pr = n => ({ repo: 'Acme/Api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const card = (id, phase, o = {}) => ({ id, phase, status: 'done', created_at: NOW - 1000 + (o.at ?? 0), title: `[${phase}] ${id}`, parents: [], ...o })
const out = {}

// --- partition: PR, local branch, parent inheritance, pre-PR, unlinked -------------------
{
  const cards = [
    card('def', 'define'),
    card('i1', 'implement', { pr: pr(7), at: 1 }),
    card('d1', 'verify-diff', { pr: { repo: 'acme/api', number: 7 }, at: 2 }),
    card('b1', 'verify-blackbox', { parents: ['i1'], at: 3 }),
    card('loc', 'implement', { local_target: { branch: 'feat/x' }, at: 4 }),
    card('pre', 'implement', { at: 5 }),
    card('prev', 'verify-diff', { parents: ['pre'], at: 6 }),
    card('orph', 'verify-blackbox', { at: 7 }),
    card('cyc1', 'verify-diff', { parents: ['cyc2'], at: 8 }),
    card('cyc2', 'verify-diff', { parents: ['cyc1'], at: 9 }),
  ]
  const byId = new Map(cards.map(c => [c.id, c]))
  out.keys = Object.fromEntries(cards.map(c => [c.id, P.deliveryUnitKey(c, byId)]))
  out.keysObjIndex = P.deliveryUnitKey(cards[3], Object.fromEntries(byId))
  const part = P.partitionWorkstreamUnits(cards, cards, {}, [], [])
  out.part = {
    shared: part.sharedCards.map(c => c.id),
    units: part.units.map(u => [u.key, u.cards.map(c => c.id)]),
    prs: part.prs.map(p => [p.number, p.state]),
    summary: part.summaryText,
    maxFixRounds: part.maxFixRounds,
  }
}

// --- unit-scoped supersession ----------------------------------------------------------
{
  const rej = card('r', 'verify-blackbox', { pr: pr(1), verdict: 'reject', at: 10 })
  const other = card('o', 'verify-blackbox', { pr: pr(2), verdict: 'pass', at: 20 })
  const otherImpl = card('oi', 'implement', { pr: pr(2), at: 30 })
  const ws = [card('i', 'implement', { pr: pr(1) }), rej, other, otherImpl]
  out.crossPr = { superseded: P.isSupersededVerdict(rej, P.partitionWorkstreamUnits(ws, ws, {}, [], []).units[0].cards), unresolved: P.isUnresolvedVerdict(rej, ws, 'reject'), bucket: P.statusBucket(rej, ws) }
  const fix = card('f', 'implement', { pr: pr(1), at: 40, status: 'running' })
  const ws2 = [...ws, fix]
  out.fixRound = { unresolved: P.isUnresolvedVerdict(rej, ws2, 'reject'), bucket: P.statusBucket(rej, ws2), counts: P.statusCounts(ws2, new Map([['', ws2]])) }
  const sameAt = card('s', 'implement', { pr: pr(1), at: 10 })
  out.notStrictlyNewer = P.isSupersededVerdict({ ...rej, id: 'zz' }, [{ ...sameAt, id: 'aa' }])
  const a = card('pa', 'verify-diff', { pr: pr(3), verdict: 'reject', panel_id: 'vp_1', at: 1 })
  const b = card('pb', 'verify-diff', { pr: pr(3), verdict: 'pass', panel_id: 'vp_1', at: 2 })
  const c2 = card('pc', 'verify-diff', { pr: pr(3), verdict: 'pass', panel_id: 'vp_2', at: 3 })
  out.panel = { peer: P.isSupersededVerdict(a, [a, b]), nextPanel: P.isSupersededVerdict(a, [a, b, c2]) }
  const inc = card('inc', 'verify-diff', { pr: pr(4), verdict: 'inconclusive', at: 1 })
  const bbLater = card('bbl', 'verify-blackbox', { pr: pr(4), verdict: 'pass', at: 2 })
  out.inconclusive = { otherPhase: P.isSupersededVerdict(inc, [inc, bbLater]), warnUnresolved: P.isUnresolvedVerdict(inc, [inc, bbLater], 'warn') }
  out.passNeverSuperseded = P.isSupersededVerdict(bbLater, [bbLater, card('later', 'implement', { pr: pr(4), at: 9 })])
  out.badInputs = [P.isSupersededVerdict(null, []), P.isSupersededVerdict(rej, null), P.isUnresolvedVerdict(rej, null, 'reject')]
}

// --- merged: merged_prs, /trail fallback, superseded rows, repo mismatch -----------------
{
  const u = { number: 7, repo: 'acme/api' }
  const row = o => ({ decision: 'merge_pr', result: 'merged', evidence: { pr_number: 7 }, ...o })
  out.merged = {
    metaObj: P.isUnitMerged(u, { merged_prs: [{ repo: 'Acme/API', number: 7 }] }, []),
    metaNum: P.isUnitMerged(u, { merged_prs: [7] }, []),
    metaOtherRepo: P.isUnitMerged(u, { merged_prs: [{ repo: 'acme/web', number: 7 }] }, []),
    trail: P.isUnitMerged(u, {}, [row({})]),
    trailNoMeta: P.isUnitMerged(u, undefined, [row({ evidence: { pr_number: '7' } })]),
    trailSuperseded: P.isUnitMerged(u, {}, [row({ is_superseded: true })]),
    trailFailed: P.isUnitMerged(u, {}, [row({ result: 'blocked' })]),
    trailOtherRepo: P.isUnitMerged(u, {}, [row({ evidence: { pr_number: 7, repo: 'acme/web' } })]),
    noNumber: P.isUnitMerged({ number: null }, { merged_prs: [7] }, []),
    neither: P.isUnitMerged(u, null, null),
  }
}

// --- rounds + flow -----------------------------------------------------------------------
{
  const i1 = card('i1', 'implement', { pr: pr(9), at: 1 })
  const d1 = card('d1', 'verify-diff', { pr: pr(9), verdict: 'pass', parents: ['i1'], at: 2 })
  const b1 = card('b1', 'verify-blackbox', { pr: pr(9), verdict: 'reject', parents: ['i1'], at: 3 })
  const i2 = card('i2', 'implement', { pr: pr(9), at: 4, status: 'running' })
  const rounds = P.computeUnitRounds([b1, i2, d1, i1])
  out.rounds = rounds.map(r => [r.label, r.implCard?.id, r.verifyCards.map(c => c.id)])
  out.roundsEmpty = [P.computeUnitRounds([]).length, P.computeUnitRounds(null).length]
  const unit = { cards: [i1, d1, b1, i2] }
  out.flowFreshRound = P.computeUnitFlow(unit, [], false, 3)
  const d2 = card('d2', 'verify-diff', { pr: pr(9), verdict: 'pass', parents: ['i2'], at: 6 })
  const b2 = card('b2', 'verify-blackbox', { pr: pr(9), status: 'running', parents: ['i2'], at: 6 })
  const i2d = { ...i2, status: 'done' }
  out.flowVerifying = P.computeUnitFlow({ cards: [i1, d1, b1, i2d, d2, b2] }, [], false, null)
  out.flowMerged = P.computeUnitFlow({ cards: [i1, d1, b1, i2d, d2, { ...b2, status: 'done', verdict: 'pass' }] }, [], true, 3)
  out.flowFirstPass = P.computeUnitFlow({ cards: [i1, d1] }, [], false, 3)
  out.flowLocal = P.computeUnitFlow({ kind: 'local', publishReady: true, cards: [i1] }, [], false, 0)
  out.flowNaN = P.computeUnitFlow({ cards: [i1, i2] }, [], false, NaN).fixLoop
}

// --- workstream meta: max_fix_rounds / merged_prs fallbacks -------------------------------
{
  const ws = [card('i', 'implement', { pr: pr(5) }), card('d', 'verify-diff', { pr: pr(5), verdict: 'pass', at: 1 }), card('b', 'verify-blackbox', { pr: pr(5), verdict: 'pass', at: 2 })]
  const trail = [{ decision: 'merge_pr', result: 'merged', evidence: { pr_number: 5 } }]
  const legacy = P.partitionWorkstreamUnits(ws, ws, undefined, trail, [])
  out.legacy = { merged: legacy.units[0].merged, state: legacy.units[0].state, max: legacy.maxFixRounds, gate: legacy.units[0].flow.gate, chip: legacy.prs[0].state }
  const meta = P.partitionWorkstreamUnits(ws, ws, { max_fix_rounds: 4, merged_prs: [] }, [], [])
  out.meta = { merged: meta.units[0].merged, max: meta.maxFixRounds, complete: meta.units[0].isComplete, state: meta.units[0].state }
  const junk = P.partitionWorkstreamUnits(ws, ws, { max_fix_rounds: '3', merged_prs: 'x' }, null, null)
  out.junk = { max: junk.maxFixRounds, merged: junk.units[0].merged }
}
console.log(JSON.stringify(out))
}
"""


def run_core() -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + CORE_SCRIPT, capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node core script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestSidebarIaV2Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_core()

    def test_delivery_unit_keys_are_structural(self):
        k = self.r["keys"]
        self.assertIsNone(k["def"])  # shared framing phase
        self.assertEqual(k["i1"], "pr:acme/api#7")  # repo lower-cased
        self.assertEqual(k["d1"], "pr:acme/api#7")
        self.assertEqual(k["b1"], "pr:acme/api#7")  # targetless verify inherits via parents
        self.assertEqual(k["loc"], "local:feat/x")
        self.assertEqual(k["pre"], "card:pre")
        self.assertEqual(k["prev"], "card:pre")
        self.assertEqual(k["orph"], "unlinked")
        self.assertEqual((k["cyc1"], k["cyc2"]), ("unlinked", "unlinked"))  # parent cycles terminate
        self.assertEqual(self.r["keysObjIndex"], "pr:acme/api#7")

    def test_partition_groups_units_chronologically(self):
        p = self.r["part"]
        self.assertEqual(p["shared"], ["def"])
        self.assertEqual(p["units"], [
            ["pr:acme/api#7", ["i1", "d1", "b1"]],
            ["local:feat/x", ["loc"]],
            ["card:pre", ["pre", "prev"]],
            ["unlinked", ["orph", "cyc1", "cyc2"]],
        ])
        self.assertEqual(p["prs"], [[7, "open"]])
        self.assertIsNone(p["maxFixRounds"])
        self.assertTrue(p["summary"].startswith("1 PR · 1 local · 2 pre-PR"), p["summary"])

    def test_supersession_is_unit_scoped(self):
        self.assertEqual(self.r["crossPr"], {"superseded": False, "unresolved": True, "bucket": "attention"})
        fx = self.r["fixRound"]
        self.assertEqual((fx["unresolved"], fx["bucket"]), (False, "done"))
        counts = fx["counts"]
        self.assertEqual(counts["active"] + counts["attention"] + counts["done"], counts["all"])
        self.assertFalse(self.r["notStrictlyNewer"])

    def test_panel_peers_never_supersede_each_other(self):
        self.assertEqual(self.r["panel"], {"peer": False, "nextPanel": True})

    def test_inconclusive_needs_same_phase_or_fix_round(self):
        self.assertEqual(self.r["inconclusive"], {"otherPhase": False, "warnUnresolved": True})
        self.assertFalse(self.r["passNeverSuperseded"])
        self.assertEqual(self.r["badInputs"], [False, False, True])

    def test_is_unit_merged_prefers_meta_and_falls_back_to_trail(self):
        m = self.r["merged"]
        self.assertTrue(m["metaObj"])
        self.assertTrue(m["metaNum"])
        self.assertFalse(m["metaOtherRepo"])
        self.assertTrue(m["trail"])
        self.assertTrue(m["trailNoMeta"])
        self.assertFalse(m["trailSuperseded"])
        self.assertFalse(m["trailFailed"])
        self.assertFalse(m["trailOtherRepo"])
        self.assertFalse(m["noNumber"])
        self.assertFalse(m["neither"])

    def test_compute_unit_rounds(self):
        self.assertEqual(self.r["rounds"], [["Round 1", "i1", ["d1", "b1"]], ["Fix 1", "i2", []]])
        self.assertEqual(self.r["roundsEmpty"], [0, 0])

    def test_compute_unit_flow_resets_checks_on_new_fix_round(self):
        f = self.r["flowFreshRound"]
        self.assertEqual((f["impl"], f["diff"], f["bb"]), ("running", "pending", "pending"))
        self.assertEqual(f["fixLoop"], {"count": 1, "max": 3, "state": "active"})
        self.assertEqual(f["gate"], {"label": "Gate", "state": "pending"})
        v = self.r["flowVerifying"]
        self.assertEqual((v["impl"], v["diff"], v["bb"]), ("done", "done", "running"))
        self.assertEqual(v["fixLoop"], {"count": 1, "max": None, "state": "active"})  # no /N without max_fix_rounds
        m = self.r["flowMerged"]
        self.assertEqual(m["gate"], {"label": "Merged", "state": "merged"})
        self.assertEqual(m["fixLoop"]["state"], "muted")
        self.assertEqual(self.r["flowFirstPass"]["fixLoop"]["state"], "hidden")
        self.assertEqual(self.r["flowLocal"]["gate"], {"label": "Publish", "state": "ready"})
        self.assertEqual(self.r["flowNaN"], {"count": 1, "max": None, "state": "active"})

    def test_older_backend_meta_fallbacks(self):
        self.assertEqual(self.r["legacy"], {"merged": True, "state": "merged", "max": None, "gate": {"label": "Merged", "state": "merged"}, "chip": "merged"})
        self.assertEqual(self.r["meta"], {"merged": False, "max": 4, "complete": True, "state": "done"})
        self.assertEqual(self.r["junk"], {"max": None, "merged": False})


def _ia_css() -> str:
    src = PLUGIN_JS.read_text(encoding="utf-8")
    start = src.index("/* Sidebar IA v2 (DESIGN.md")
    end = src.index("\n`", start)
    return src[start:end]


def _rule(css: str, selector: str) -> str:
    """All declarations of every rule whose selector list contains exactly ``selector``."""
    bodies = [
        body for sels, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in (s.strip() for s in sels.split(","))
    ]
    if not bodies:
        raise AssertionError(f"missing rule {selector}")
    return " ".join(bodies)


class TestSidebarIaV2Styles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = PLUGIN_JS.read_text(encoding="utf-8")
        cls.css = _ia_css()

    def test_ia_css_uses_theme_tokens_only(self):
        self.assertNotRegex(self.css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.css, r"\b(rgb|rgba|hsl|hsla)\(")
        self.assertIn("--fc-sb-accent-text: color-mix(in srgb, var(--ui-accent) 70%, var(--ui-text-primary))", self.css)

    def test_flow_svg_has_no_inline_paint_or_marker_ids(self):
        start = self.src.index("function UnitFlowSvg")
        flow_src = self.src[self.src.index("// Architecture-diagram grammar"): self.src.index("const FRAME_LINK", start)]
        self.assertNotRegex(flow_src, r"\b(fill|stroke)\s*:\s*['\"]")
        self.assertNotIn("marker", flow_src)
        self.assertNotRegex(flow_src, r"\bid\s*:")
        self.assertNotRegex(flow_src, r"[\u21bb\u2713\u2715\u2717\u25cb]")

    def test_reduced_motion_disables_every_ia_animation(self):
        animated = set(re.findall(r"([.\w\-\[\]=\"\s]+?)\s*\{[^}]*\banimation:\s*fc-sb", self.css))
        self.assertTrue(animated, "expected IA v2 animations")
        rm = self.css[self.css.index("@media (prefers-reduced-motion: reduce)"):]
        for sel in (".fc-sb-spin", ".fc-sb-flow-spin", ".fc-sb-flow-loop .arc"):
            self.assertRegex(rm, re.escape(sel) + r"\s*\{[^}]*animation:\s*none")
        for sel in animated:
            cls = re.findall(r"\.fc-sb-[\w-]+", sel)[0]
            self.assertIn(cls, rm, f"{sel.strip()} animates without a reduced-motion fallback")

    def test_polish_fix_round_cues_are_amber(self):
        self.assertIn("var(--fc-sb-warn-text)", _rule(self.css, ".fc-sb-prround"))
        self.assertIn("'fc-sb-tag fc-sb-fixtag', 'data-tone': 'warn'", self.src)
        self.assertIn("var(--fc-sb-warn)", _rule(self.css, '.fc-sb-flow-loop[data-state="active"] .arc'))

    def test_polish_publish_cta_is_solid_accent(self):
        pub = _rule(self.css, ".fc-sb .fc-sb-pub")
        self.assertIn("background: var(--ui-accent)", pub)
        self.assertIn("var(--ui-text-primary)", _rule(self.css, ".fc-sb-pub-note"))

    def test_polish_barrier_contrast_and_centered_label(self):
        text = _rule(self.css, ".fc-sb-flow-barrier text")
        self.assertIn("text-anchor: middle", text)
        self.assertIn("var(--ui-text-primary)", text)
        self.assertIn("var(--ui-text-primary)", _rule(self.css, ".fc-sb-flow-barrier line"))

    def test_polish_narrow_pane_branch_cap_and_short_panel_summary(self):
        self.assertIn("max-width: 38%", _rule(self.css, ".fc-sb-branch"))
        self.assertIn("text-overflow: ellipsis", _rule(self.css, ".fc-sb-branch"))
        self.assertIn("return 'Vendors disagree'", self.src)
        self.assertNotIn("Diff check · Vendors disagree", self.src)

    def test_polish_superseded_history_rows_use_muted_x_icon(self):
        self.assertIn("sup ? jsx(SbIcon, { name: 'x', className: 'fc-sb-i--sup' }", self.src)
        self.assertIn("var(--ui-text-tertiary)", _rule(self.css, ".fc-sb-i--sup"))


if __name__ == "__main__":
    unittest.main()
