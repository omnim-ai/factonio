"""Sidebar Calm Signal Spine v2 contracts (desktop/plugin.js).

Renders the sidebar under Node with the shared SDK/React stubs and checks the v2 spine: the detail
popover opens inline beneath its stage, every running stage wears the sweep, the Automated Checks
stage is a 3-column pillar grid with a structured breakdown (blocking pillar `Held`, validated head
SHA), and the host-token-only CSS for carets, inset accent bars, neutral selection and calm copy.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

from tests._env import isolated_hermes_home
from tests.test_desktop_plugin import PLUGIN_JS
from tests.test_desktop_sidebar_ia_v2 import PRELUDE, _container, _ia_css, _rule

SCRIPT = r"""
const P = mod
const R = {}
const T = 'acme-api-spine'
const at = s => 1_800_000_000 + s
const TS = '2027-03-01T00:00:00Z'
const pr = n => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = o => ({ ...base, tenant: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const gate = o => ({ decision_id: 'd_aaaaaaaaaaaa', ts: TS, repo: 'acme-api', target_mode: 'pr', branch: null, base_branch: 'main',
  head_sha: 'ABCDEF0123456789', status: 'pass', ok: true, harness_present: true, local_layer_a: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true,
  counts: { harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0 },
  blackbox_mode: null, ...o })
const cls = n => String(n?.props?.className || '')
const SPINE = ['fc-vf-stage', 'fc-vf-split', 'fc-sb-detail']
// The spine's direct children in render order: stages (by data-node), the split and the inline popover.
const spineOrder = u => {
  const f = find(u, n => n.props.className === 'fc-vf').node
  return findAll(f, n => SPINE.includes(cls(n).split(' ')[0])).filter(h => !h.anc.some(a => SPINE.includes(cls(a).split(' ')[0]))).map(h => {
    const k = cls(h.node).split(' ')[0]
    return k === 'fc-sb-detail' ? `detail:${h.node.props['data-stage']}` : k === 'fc-vf-split' ? 'split' : h.node.props['data-node']
  })
}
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
const mountWith = (cards, gates) => {
  cardsState = { data: { cards, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: [], deterministic_gates: gates } } }, isLoading: false, isError: false }
  trailState = { data: { decisions: [] }, isLoading: false, isError: false }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}
const unitByKey = (tree, key) => find(tree, n => n.props.className === 'fc-sb-unit' && n.props['data-unit'] === key).node

// --- blocked Automated Checks: grid, inline breakdown, Held callout, head SHA ------------------------
{
  const cards = [
    c({ id: 'a1', phase: 'implement', title: '[implement] blocked', pr: pr(85), at: 1 }),
    c({ id: 'b1', phase: 'implement', title: '[implement] waiting', pr: pr(88), at: 2 }),
    c({ id: 'm1', phase: 'implement', title: '[implement] bad sha', pr: pr(86), at: 3 }),
  ]
  const gates = [
    gate({ pr_number: 85, status: 'fail', local_layer_a: 'fail', counts: { harness_passed: 2, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0 } }),
    gate({ pr_number: 88, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: { harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 4, ci_failed: 0, ci_pending: 2, gate_loosening_findings: 0 } }),
    gate({ pr_number: 86, status: 'fail', local_layer_a: 'pass', formal_spec: 'pass', ci_gate: { policy: 'auto', status: 'skipped' }, head_sha: 'holdout/s3.md' }),
  ]
  const m = mountWith(cards, gates)
  let tree = expandDisclosures(m, m.render())
  const blocked = unitByKey(tree, 'pr:acme/api#85')
  const grid = find(blocked, n => n.props.className === 'fc-vf-ck-grid')
  const ckStage = find(blocked, n => cls(n).split(' ').includes('fc-vf-checks')).node
  const breakdown = u => findAll(u, n => n.props.className === 'fc-vf-ck-row').map(h => {
    const btn = find(h.node, n => n.props['data-action'] === 'toggle-check-pillar').node
    return { check: h.node.props['data-check'], state: h.node.props['data-state'], expanded: btn.props['aria-expanded'], chev: !!find(btn, n => cls(n).split(' ').includes('fc-sb-chev')), text: normText(btn), sub: (() => { const s = find(h.node, n => n.props.className === 'fc-vf-ck-row-sub'); return s ? normText(s.node) : null })() }
  })
  const held = u => findAll(u, n => cls(n).split(' ').includes('fc-vf-ck-held')).map(h => ({ kind: h.node.props['data-kind'], role: h.node.props.role ?? null, tone: h.node.props['data-tone'] ?? null, prefix: normText(find(h.node, n => n.props.className === 'fc-sb-kind').node), text: normText(h.node), pillar: h.anc.map(a => a.props?.['data-check']).filter(Boolean).pop() ?? null }))
  R.blocked = {
    order: spineOrder(blocked),
    list: !!find(blocked, n => n.props.className === 'fc-vf-ck-list'),
    grid: grid ? findAll(grid.node, n => n.props.className === 'fc-vf-ck').map(h => [h.node.props['data-check'], h.node.props['data-state'], normText(h.node)]) : null,
    pill: normText(find(ckStage, n => n.props.className === 'fc-vf-ck-pill').node),
    breakdown: breakdown(blocked),
    held: held(blocked),
    sha: (() => { const s = find(blocked, n => n.props.className === 'fc-sb-detail-sha'); return s ? normText(s.node) : null })(),
    pr: findAll(find(blocked, n => n.props.className === 'fc-sb-detail-f').node, n => n.type === 'a').map(h => normText(h.node)),
  }
  // A pillar row toggles its one-line summary.
  fire(find(blocked, n => n.props['data-action'] === 'toggle-check-pillar' && n.props['data-check'] === 'formal')); tree = m.render()
  R.blocked.afterToggle = breakdown(unitByKey(tree, 'pr:acme/api#85'))
  // Collapsing the blocking pillar hides its Held callout; expanding it again restores it.
  fire(find(unitByKey(tree, 'pr:acme/api#85'), n => n.props['data-action'] === 'toggle-check-pillar' && n.props['data-check'] === 'harness')); tree = m.render()
  const collapsed = unitByKey(tree, 'pr:acme/api#85')
  R.blocked.collapsed = { rows: breakdown(collapsed), held: held(collapsed), controls: find(collapsed, n => n.props['data-action'] === 'toggle-check-pillar' && n.props['data-check'] === 'harness').node.props['aria-controls'] ?? null }
  fire(find(collapsed, n => n.props['data-action'] === 'toggle-check-pillar' && n.props['data-check'] === 'harness')); tree = m.render()
  R.blocked.reopened = held(unitByKey(tree, 'pr:acme/api#85')).map(h => h.pillar)
  // Pending CI: the checks stage runs (sweep + data-running) and the CI pillar holds the unit.
  tree = selectStage(m, tree, 'pr:acme/api#88', 'checks')
  const wait = unitByKey(tree, 'pr:acme/api#88')
  const waitStage = find(wait, n => cls(n).split(' ').includes('fc-vf-checks')).node
  R.wait = {
    running: waitStage.props['data-running'] ?? null,
    sweep: findAll(waitStage, n => n.props.className === 'fc-vf-sweep-wrap').map(h => [h.node.props['aria-hidden'], !!find(h.node, x => x.props.className === 'fc-vf-sweep')]),
    pill: normText(find(waitStage, n => n.props.className === 'fc-vf-ck-pill').node),
    held: held(wait),
    expanded: breakdown(wait).filter(r => r.expanded === 'true').map(r => r.check),
    tones: [waitStage.props['data-tone'], find(waitStage, n => n.props.className === 'fc-vf-ck-pill').node.props['data-tone'], find(wait, n => n.props.className === 'fc-sb-detail').node.props['data-tone']],
  }
  R.blocked.tones = [ckStage.props['data-tone'], find(ckStage, n => n.props.className === 'fc-vf-ck-pill').node.props['data-tone']]
  // A malformed receipt head_sha never reaches the sidebar; blocked with no failing pillar → one stage-level Held.
  tree = selectStage(m, tree, 'pr:acme/api#86', 'checks')
  const bad = unitByKey(tree, 'pr:acme/api#86')
  R.badSha = { sha: !!find(bad, n => n.props.className === 'fc-sb-detail-sha'), leaks: strings(bad).filter(s => /holdout|s3\.md/i.test(s)), held: held(bad) }
}

// --- inline placement for every stage, running sweeps, framing strip ---------------------------
{
  const cards = [
    c({ id: 'def', phase: 'define', status: 'running', title: '[define] spine', at: 0 }),
    c({ id: 'i1', phase: 'implement', title: '[implement] one', pr: pr(7), at: 1 }),
    c({ id: 'd1', phase: 'verify-diff', status: 'running', title: '[verify-diff] one', pr: pr(7), parents: ['i1'], at: 2 }),
    c({ id: 'b1', phase: 'verify-blackbox', status: 'running', title: '[verify-blackbox] one', pr: pr(7), parents: ['i1'], at: 3 }),
    c({ id: 'i2', phase: 'implement', status: 'running', title: '[implement] two', pr: pr(9), at: 4 }),
    c({ id: 'r1', phase: 'implement', title: '[implement] three', pr: pr(11), at: 5 }),
    c({ id: 'r2', phase: 'verify-diff', verdict: 'reject', title: '[verify-diff] three', pr: pr(11), parents: ['r1'], at: 6 }),
    c({ id: 'r3', phase: 'implement', title: '[implement] three again', pr: pr(11), at: 7 }),
  ]
  const m = mountWith(cards, [])
  let tree = expandDisclosures(m, m.render())
  R.place = {}
  for (const stage of ['build', 'code', 'behavior', 'gate', 'history']) {
    const key = stage === 'history' ? 'pr:acme/api#11' : 'pr:acme/api#7'
    tree = selectStage(m, expandDisclosures(m, tree), key, stage)
    const u = unitByKey(tree, key)
    R.place[stage] = { order: spineOrder(u), siblings: findAll(u, n => n.props.className === 'fc-sb-unit-body').map(h => [].concat(h.node.props.children).filter(Boolean).map(x => cls(x).split(' ')[0])) }
  }
  const u7 = unitByKey(tree, 'pr:acme/api#7')
  const u9 = unitByKey(tree, 'pr:acme/api#9')
  const runOf = (u, pred) => { const h = find(u, pred); return h ? [h.node.props['data-running'] ?? null, findAll(h.node, n => n.props.className === 'fc-vf-sweep-wrap').length] : null }
  R.running = {
    code: runOf(u7, n => n.props['data-node'] === 'code'),
    behavior: runOf(u7, n => n.props['data-node'] === 'behavior'),
    build7: runOf(u7, n => n.props['data-node'] === 'build'),
    gate7: runOf(u7, n => n.props['data-node'] === 'gate'),
    build9: runOf(u9, n => n.props['data-node'] === 'build'),
    bareSweeps: findAll(tree, n => n.props.className === 'fc-vf-sweep').filter(h => cls(h.anc[h.anc.length - 1]) !== 'fc-vf-sweep-wrap').length,
  }
  const frame = find(tree, n => n.props.className === 'fc-sb-frame')
  R.frame = frame ? [frame.node.props['data-running'] ?? null, findAll(frame.node, n => n.props.className === 'fc-vf-sweep-wrap').length] : null
  // Every card row inside the Build, Code and Behavior popovers keeps its toggle-card chevron.
  R.chevrons = {}
  for (const stage of ['build', 'code', 'behavior']) {
    tree = selectStage(m, tree, 'pr:acme/api#7', stage)
    const det = () => find(unitByKey(tree, 'pr:acme/api#7'), n => n.props.className === 'fc-sb-detail').node
    const toggles = () => findAll(det(), n => n.props['data-action'] === 'toggle-card').map(h => [h.node.props['aria-expanded'], !!find(h.node, x => cls(x).split(' ').includes('fc-sb-chev'))])
    const before = toggles()
    fire(find(det(), n => n.props['data-action'] === 'toggle-card')); tree = m.render()
    const opened = toggles()
    fire(find(det(), n => n.props['data-action'] === 'toggle-card')); tree = m.render()
    R.chevrons[stage] = { before, opened, closed: toggles() }
  }
  // The calm stage word on a selected Build popover title.
  tree = selectStage(m, tree, 'pr:acme/api#9', 'build')
  R.buildTitle = normText(find(unitByKey(tree, 'pr:acme/api#9'), n => n.props.className === 'fc-sb-detail-t').node)
}
// --- the framing strip runs for a running Define, a running Design and a pending investigation report ---
{
  const frameOf = (kind, cards) => {
    cardsState = { data: { cards, workstreams: { [T]: { kind, max_fix_rounds: 3, merged_prs: [], deterministic_gates: [] } } }, isLoading: false, isError: false }
    trailState = { data: { decisions: [] }, isLoading: false, isError: false }
    const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
    const f = find(m.render(), n => n.props.className === 'fc-sb-frame')
    return f ? [f.node.props['data-running'] ?? null, findAll(f.node, n => n.props.className === 'fc-vf-sweep-wrap').map(h => [h.node.props['aria-hidden'], !!find(h.node, x => x.props.className === 'fc-vf-sweep')])] : null
  }
  R.frames = {
    define: frameOf('feature', [c({ id: 'fd', phase: 'define', status: 'running', title: '[define] x' })]),
    design: frameOf('feature', [c({ id: 'fd', phase: 'define', title: '[define] x' }), c({ id: 'fg', phase: 'design', status: 'running', title: '[design] x', at: 1 })]),
    report: frameOf('investigate', [c({ id: 'fd', phase: 'define', status: 'running', title: '[define] x' })]),
    queued: frameOf('feature', [c({ id: 'fd', phase: 'define', title: '[define] x' }), c({ id: 'fg', phase: 'design', status: 'queued', title: '[design] x', at: 1 })]),
  }
}
console.log(JSON.stringify(R))
"""


def run_script() -> dict:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not installed")
    with isolated_hermes_home():
        env = {"PATH": os.environ.get("PATH", ""), "FC_PLUGIN_URL": PLUGIN_JS.resolve().as_uri()}
        proc = subprocess.run([node, "--input-type=module"], input=PRELUDE + "const plugin = mod.default\n{\n" + SCRIPT + "\n}\n", capture_output=True, text=True, timeout=120, env=env)
    if proc.returncode != 0:
        raise AssertionError(f"node script failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


class TestCalmSpineV2Rendered(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_script()

    def test_blocked_checks_open_inline_beneath_their_stage(self):
        b = self.r["blocked"]
        self.assertEqual(b["order"], ["build", "checks", "detail:checks", "split", "gate"])

    def test_checks_stage_is_a_three_pillar_grid_with_a_title_case_pill(self):
        b = self.r["blocked"]
        self.assertFalse(b["list"])
        self.assertEqual(b["grid"], [["harness", "fail", "Harness 2/3 : failed"], ["formal", "pass", "Formal Passed : passed"], ["ci", "skipped", "CI Skipped : skipped"]])
        self.assertEqual(b["pill"], "Blocked")

    def test_checks_breakdown_rows_have_chevrons_and_the_blocking_pillar_holds(self):
        b = self.r["blocked"]
        self.assertEqual([(r["check"], r["state"], r["expanded"], r["chev"], r["text"]) for r in b["breakdown"]], [
            ("harness", "fail", "true", True, "Harness 2/3"), ("formal", "pass", "false", True, "Formal Check Passed"), ("ci", "skipped", "false", True, "GitHub CI Skipped")])
        # The blocking pillar's expanded content is its `Held` callout, not a second summary line.
        self.assertIsNone(b["breakdown"][0]["sub"])
        self.assertEqual(b["held"], [{"kind": "held", "role": "status", "tone": "bad", "prefix": "Held", "text": "Held AI checks held · Harness failed (2/3 checks passed)", "pillar": "harness"}])
        toggled = {r["check"]: (r["expanded"], r["sub"]) for r in b["afterToggle"]}
        self.assertEqual(toggled["formal"], ("true", "Formal specs in sync with this commit"))
        self.assertEqual(toggled["harness"][0], "true")

    def test_collapsing_the_blocking_pillar_hides_its_held_callout(self):
        b = self.r["blocked"]
        rows = {r["check"]: r["expanded"] for r in b["collapsed"]["rows"]}
        self.assertEqual(rows["harness"], "false")
        self.assertEqual(b["collapsed"]["held"], [])
        self.assertIsNone(b["collapsed"]["controls"])
        self.assertEqual(b["reopened"], ["harness"])

    def test_footer_shows_validated_short_head_sha_and_one_pr_link(self):
        b = self.r["blocked"]
        self.assertEqual(b["sha"], "Head abcdef0")
        self.assertEqual(b["pr"], ["#85"])
        bad = self.r["badSha"]
        self.assertFalse(bad["sha"])
        self.assertEqual(bad["leaks"], [])

    def test_blocked_without_a_failing_pillar_falls_back_to_one_stage_held_callout(self):
        held = self.r["badSha"]["held"]
        self.assertEqual(len(held), 1)
        self.assertEqual((held[0]["kind"], held[0]["role"], held[0]["prefix"], held[0]["pillar"]), ("held", "status", "Held", None))

    def test_pending_checks_run_with_a_wrapped_sweep_and_ci_holds(self):
        w = self.r["wait"]
        self.assertEqual(w["running"], "true")
        self.assertEqual(w["sweep"], [["true", True]])
        self.assertEqual(w["pill"], "Running")
        self.assertEqual(w["expanded"], ["ci"])
        self.assertEqual([(h["pillar"], h["tone"], h["role"]) for h in w["held"]], [("ci", "warn", "status")])
        # Running checks read blue (`run`) on the stage, its pill and its popover, like every running stage.
        self.assertEqual(w["tones"], ["run", "run", "run"])
        self.assertEqual(self.r["blocked"]["tones"], ["bad", "bad"])

    def test_every_stage_detail_opens_inline_directly_beneath_its_stage(self):
        p = self.r["place"]
        self.assertEqual(p["build"]["order"], ["build", "detail:build", "split", "gate"])
        self.assertEqual(p["history"]["order"], ["build", "detail:history", "split", "gate"])
        self.assertEqual(p["code"]["order"], ["build", "split", "detail:code", "gate"])
        self.assertEqual(p["behavior"]["order"], ["build", "split", "detail:behavior", "gate"])
        self.assertEqual(p["gate"]["order"], ["build", "split", "gate", "detail:gate"])
        # The unit body holds only the spine: no detail strip beneath it any more.
        for stage in p:
            self.assertEqual(p[stage]["siblings"], [["fc-vf"]], stage)

    def test_every_running_stage_wears_a_wrapped_sweep(self):
        r = self.r["running"]
        self.assertEqual(r["code"], ["true", 1])
        self.assertEqual(r["behavior"], ["true", 1])
        self.assertEqual(r["build9"], ["true", 1])
        self.assertEqual(r["build7"], [None, 0])
        self.assertEqual(r["gate7"], [None, 0])
        self.assertEqual(r["bareSweeps"], 0, "every sweep sits inside its overflow-clipping wrap")
        self.assertEqual(self.r["frame"], ["true", 1])

    def test_framing_strip_runs_for_define_design_and_a_pending_report(self):
        f = self.r["frames"]
        for step in ("define", "design", "report"):
            self.assertEqual(f[step], ["true", [["true", True]]], step)
        self.assertEqual(f["queued"], [None, []])

    def test_card_rows_in_every_stage_popover_keep_a_toggling_chevron(self):
        for stage, ch in self.r["chevrons"].items():
            self.assertTrue(ch["before"], stage)
            self.assertTrue(all(chev for _, chev in ch["before"]), stage)
            self.assertEqual(ch["before"][0][0], "false", stage)
            self.assertEqual(ch["opened"][0][0], "true", stage)
            self.assertEqual(ch["closed"][0][0], "false", stage)

    def test_detail_titles_use_title_case_words(self):
        self.assertEqual(self.r["buildTitle"], "Build · Running")


class TestCalmSpineV2Styles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = _ia_css()
        cls.sheet = PLUGIN_JS.read_text(encoding="utf-8")

    def test_inline_detail_has_an_upward_caret_and_an_inset_accent_bar(self):
        d = _rule(self.css, ".fc-sb-detail")
        self.assertIn("position: relative", d)
        self.assertIn("overflow: visible", d)
        self.assertIn("border: 1px solid", d)
        self.assertNotIn("border-left: 2.5px", self.css.split(".fc-sb-detail-h")[0].split(".fc-sb-detail {")[1])
        self.assertIn("margin-left: 0", _rule(self.css, ".fc-vf > .fc-sb-detail"))
        bar = _rule(self.css, ".fc-sb-detail::before")
        for decl in ("position: absolute", "left: 0", "top: 4px", "bottom: 4px", "width: 2.5px"):
            self.assertIn(decl, bar)
        self.assertIn("background: var(--fc-tone)", _rule(self.css, '.fc-sb-detail[data-tone="bad"]::before'))
        caret = _rule(self.css, ".fc-sb-detail::after")
        for decl in ("top: -5px", "left: 20px", "width: 8px", "height: 8px", "transform: rotate(45deg)", "border-left: 1px solid", "border-top: 1px solid",
                     "background: var(--fc-detail-bg)", "clip-path: polygon(0 0, 100% 0, 100% 25%, 25% 100%, 0 100%)", "pointer-events: none"):
            self.assertIn(decl, caret)
        self.assertNotIn("background: inherit", caret)
        self.assertIn("--fc-detail-bg: linear-gradient(var(--ui-bg-card, transparent), var(--ui-bg-card, transparent)), var(--ui-bg-elevated, var(--ui-bg-sidebar))", d)
        self.assertIn("background: var(--fc-detail-bg)", d)
        self.assertIn("margin: 5px 0 1px", _rule(self.css, ".fc-vf > .fc-sb-detail"))
        self.assertIn("left: 22%", _rule(self.css, '.fc-sb-detail[data-stage="code"]::after'))
        self.assertIn("left: 72%", _rule(self.css, '.fc-sb-detail[data-stage="behavior"]::after'))
        narrow = _container(self.css, "@container fc-sb (max-width: 270px) {\n  .fc-sb-detail")
        self.assertIn("left: 20px", _rule(narrow, '.fc-sb-detail[data-stage="behavior"]::after'))

    def test_sweep_wrap_clips_the_sweep_and_reduced_motion_stops_it(self):
        w = _rule(self.css, ".fc-vf-sweep-wrap")
        for decl in ("position: absolute", "inset: 0", "overflow: hidden", "pointer-events: none"):
            self.assertIn(decl, w)
        self.assertIn("position: relative", _rule(self.css, ".fc-sb-frame"))
        self.assertIn("animation: fc-sb-breath", _rule(self.css, '.fc-vf-stage[data-running="true"]::before'))
        self.assertIn("animation: fc-sb-breath", _rule(self.css, '.fc-vf-tile[data-running="true"]::before'))
        start = self.css.index("@media (prefers-reduced-motion: reduce)")
        motion = self.css[start:self.css.index("\n}", start)]
        for sel in ('.fc-vf-stage[data-running="true"]::before', '.fc-sb-frame[data-running="true"] .fc-sb-sdot', ".fc-vf-sweep-wrap .fc-vf-sweep::after"):
            self.assertIn(sel, motion)

    def test_checks_grid_stacks_at_265px_and_tints_only_failing_or_pending_pillars(self):
        self.assertIn("grid-template-columns: repeat(3, minmax(0, 1fr))", _rule(self.css, ".fc-vf-ck-grid"))
        narrow = _container(self.css, "@container fc-sb (max-width: 265px)")
        self.assertIn("grid-template-columns: minmax(0, 1fr)", _rule(narrow, ".fc-vf-ck-grid"))
        self.assertIn("background:", _rule(self.css, '.fc-vf-ck[data-state="fail"]'))
        self.assertIn("background:", _rule(self.css, '.fc-vf-ck[data-state="pending"]'))
        self.assertNotIn("background", _rule(self.css, ".fc-vf-checks"))
        self.assertNotIn(".fc-vf-checks[data-tone", self.css)

    def test_neutral_selection_and_light_mode_contrast(self):
        sel = _rule(self.css, '.fc-vf-stage:has(> .fc-vf-btn[aria-pressed="true"])')
        self.assertIn("background: color-mix(in srgb, var(--ui-text-primary) 5.5%, var(--ui-bg-card))", sel)
        self.assertIn("var(--fc-tone", sel)
        self.assertNotIn("--ui-row-active-background", sel)
        self.assertIn("color-mix(in srgb, var(--ui-text-primary) 26%, transparent)", _rule(self.css, ".fc-vf::before"))
        self.assertIn("color-mix(in srgb, var(--ui-text-primary) 24%, transparent)", _rule(self.css, '.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks)'))
        self.assertIn("color-mix(in srgb, var(--ui-success) 48%, transparent)", _rule(self.css, '.fc-vf-tile[data-tone="ok"]'))

    def test_calm_prefixes_and_zero_overflow_rules(self):
        self.assertNotIn("text-transform", _rule(self.sheet, ".fc-sb-kind"))
        self.assertIn("margin: 0;", _rule(self.sheet, ".fc-sb-card-foot") + ";")
        self.assertNotIn("-3px", _rule(self.sheet, ".fc-sb-card-foot"))
        refrow = _rule(self.css, ".fc-sb-unit-refrow")
        self.assertIn("flex: 0 1 auto", refrow)
        self.assertIn("min-width: 0", refrow)
        self.assertIn("flex: 0 1 auto; min-width: 0", refrow)
        # Callouts inside a popover (the Held callout included) are borderless with a 2px left accent.
        callout = _rule(self.css, ".fc-sb-detail .fc-sb-callout")
        self.assertIn("border: 0", callout)
        self.assertIn("border-left: 2px solid var(--dt-destructive)", callout)
        self.assertIn("border-left-color: var(--fc-sb-warn)", _rule(self.css, '.fc-sb-detail .fc-sb-callout[data-tone="warn"]'))
        foot = _rule(self.css, ".fc-sb-panel-foot")
        self.assertIn("border-top: 1px solid var(--ui-stroke-tertiary)", foot)
        self.assertIn("border: 0", foot)

    def test_v2_css_stays_token_only(self):
        self.assertNotRegex(self.css, r"#[0-9a-fA-F]{3,8}\b")
        self.assertNotRegex(self.css, r"\b(rgb|rgba|hsl|hsla)\(")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
