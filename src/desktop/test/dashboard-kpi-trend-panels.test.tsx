// The Settings Verification Panel status, sparkline geometry, and the sidebar's verification panels
// (fail-closed consensus, panel strip and footer, vendor badges, inconclusive tones, card drawer rows,
// missing expected lanes).
import { afterEach, describe, expect, test } from 'bun:test'
import type { Hit, HostNode, QueryAnswer, QueryResult } from './harness'
import { cls, env, find, findAll, get, mountArea, mountPage, must, normText } from './harness'
import { sparkPath, sparkPoints, verdictTone } from '../pure/formatters'
import { computeWorkstreamPanels } from '../pure/panels'

type Rec = Record<string, unknown>

afterEach(() => {
  env.queryData = {}
})

// --- tree readers -------------------------------------------------------------------------------

const clsIs = (c: string) => (n: HostNode): boolean => n.props['className'] === c
const clsStarts = (c: string) => (n: HostNode): boolean => cls(n).startsWith(c)
const prop = (n: HostNode, k: string): unknown => n.props[k] ?? null
const opt = <T,>(hit: Hit | null, f: (n: HostNode) => T): T | null => (hit === null ? null : f(hit.node))
const textOf = (tree: unknown, pred: (n: HostNode) => boolean): string | null => opt(find(tree, pred), normText)

function readMember(m: HostNode) {
  const vendor = find(m, clsIs('fc-vendor'))
  return {
    idx: normText(get(m, clsIs('fc-vp-idx'))),
    label: normText(get(m, clsIs('fc-mono'))),
    vendor: opt(vendor, normText),
    dup: opt(vendor, n => prop(n, 'data-dup')),
  }
}

const readWarn = (w: HostNode) => ({ role: prop(w, 'role'), text: normText(w), advisories: findAll(w, n => n.type === 'li').map(h => normText(h.node)) })

function readVpParts(v: HostNode) {
  return {
    rigor: opt(find(v, clsStarts('fc-tag fc-rigor')), n => ({ rigor: prop(n, 'data-rigor'), text: normText(n) })),
    ready: opt(find(v, clsIs('fc-ready')), n => ({ tone: prop(n, 'data-tone'), text: normText(n) })),
    src: opt(find(v, clsStarts('fc-vp-src')), n => ({ text: normText(n), source: prop(n, 'data-source'), title: prop(n, 'title') })),
    scope: textOf(v, clsIs('fc-vp-scope')),
    emptyTip: opt(find(v, clsIs('fc-src-label')), n => prop(n, 'title')),
    warn: opt(find(v, clsIs('fc-vp-warn')), readWarn),
    empty: textOf(v, clsIs('fc-vp-empty')),
  }
}

function readVp(tree: unknown) {
  const v = find(tree, clsStarts('fc-card fc-vp'))
  if (v === null) return null
  return {
    state: prop(v.node, 'data-state'),
    busy: prop(v.node, 'aria-busy'),
    label: prop(v.node, 'aria-label'),
    skel: find(v.node, clsIs('fc-vp-skel')) !== null,
    text: normText(v.node),
    members: findAll(v.node, clsIs('fc-vp-member')).map(h => readMember(h.node)),
    ...readVpParts(v.node),
  }
}

// The code pass-rate series the sparkline geometry tests draw.
const DIFF = [0.78, 0.8, 0.79, 0.82, 0.83, 0.81, 0.84, 0.85, 0.84, 0.86, 0.87, 0.86, 0.88, 0.88]

// --- Settings fixtures ---------------------------------------------------------------------------

const MODELS = {
  models: {
    define: { provider: 'anthropic', model: 'claude-x', source: 'auxiliary.factonio_define' },
    design: { provider: 'anthropic', model: 'claude-design-m', source: 'auxiliary.factonio_design' },
    build: { provider: 'openai', model: 'gpt-y', source: 'auxiliary.factonio_build' },
    verify: { provider: '', model: 'solo-model', source: 'auxiliary.factonio_verify' },
    watchdog: {},
  },
  cross_model_warning: 'Verification uses the same model as Implementation!',
}
const PANEL_OK = {
  entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'google/gemini-3-pro', vendor: 'google', index: 1 }],
  vendors: ['openai', 'google'], distinct_vendor_count: 2, duplicate_vendors: [], unknown_vendor_models: [], valid: true, warning: null,
  source: 'settings.verify_panel', advisories: [],
}
const PANEL_BAD = {
  entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'openai/o4-mini', vendor: 'openai', index: 1 }, { label: 'mystery-model', vendor: null, index: 2 }],
  vendors: ['openai'], distinct_vendor_count: 1, duplicate_vendors: ['openai'], unknown_vendor_models: ['mystery-model'], valid: false,
  warning: 'rigor=high verify panel collapses to a single vendor family (openai).', source: 'auxiliary.factonio_verify_panel',
  advisories: ['Ignored 1 malformed panel entry.'],
}
const PANEL_NONE = {
  entries: [], vendors: [], distinct_vendor_count: 0, duplicate_vendors: [], unknown_vendor_models: [], valid: false,
  warning: 'rigor=high requires a verification panel of at least 2 models from distinct vendor families, but no verify_panel is configured.',
  source: 'unset', advisories: [],
}
// The harness `QueryResult` omits `error`; the views read it off the real query object.
const q = (o: Rec): QueryResult => o as QueryResult
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

interface DashRun { tree: unknown; settings: unknown }

/** Settings → Plugins → Factonio and the `/factonio` Insights tab, both reading one `/models` fixture. */
function dash(models: QueryAnswer): DashRun {
  env.queryData = { models }
  const settings = mountArea('settings').render()
  return { tree: mountPage('insights').render(), settings }
}

const read = (r: DashRun) => ({ vp: readVp(r.settings) })
const populatedDash = () => dash(ok({ ...MODELS, verify_panel: PANEL_OK, default_rigor: 'standard' }))
const singleDash = () => dash(ok({ ...MODELS, verify_panel: PANEL_BAD, default_rigor: 'high' }))
const emptyDash = () => dash(ok({ ...MODELS, verify_panel: PANEL_NONE, default_rigor: 'standard' }))
const loadingDash = () => dash(LOADING)
const errorNoDataDash = () => dash(q({ data: undefined, isLoading: false, isError: true, error: new Error('500') }))
const errorStaleDash = () => dash(ok({ ...MODELS }))
const partialDash = () => dash(ok({ ...MODELS, verify_panel: null }))

// --- Settings: Verification Panel status --------------------------------------------------------

describe('Settings Verification Panel status', () => {
  test('ready two-vendor panel: rigor, readiness, config source tooltip and members', () => {
    const r = populatedDash()
    const ok2 = must(readVp(r.settings), 'Verification panel status')
    expect(ok2.label).toBe('Verification panel and rigor status')
    expect(ok2.scope).toBe('Standard rigor uses the Verify phase model below; high rigor runs this multi-vendor Verification Panel.')
    expect(ok2.state).toBe('ready')
    expect(ok2.rigor).toEqual({ rigor: 'standard', text: 'standard' })
    expect(ok2.ready).toEqual({ tone: 'ok', text: 'Ready · 2 vendors' })
    // The raw config key lives only in the tooltip; visible copy says `Panel config`.
    expect(ok2.src).toEqual({ text: 'Panel config', source: 'settings.verify_panel', title: 'Config source: settings.verify_panel' })
    expect(ok2.text).not.toContain('settings.verify_panel')
    // `openai/…` already names its vendor, so the redundant vendor pill is stripped.
    expect(ok2.members).toEqual([
      { idx: '1', label: 'openai/gpt-5.4', vendor: null, dup: null },
      { idx: '2', label: 'google/gemini-3-pro', vendor: null, dup: null },
    ])
    expect(readVp(r.tree)).toBeNull() // VerifyPanelStatus lives on the Settings page only
    expect(ok2.warn).toBeNull()
  })

  test('incomplete single-vendor panel flags duplicates, unknown vendors and advisories', () => {
    const bad = must(read(singleDash()).vp, 'Verification panel status')
    expect(bad.state).toBe('incomplete')
    expect(bad.rigor).toEqual({ rigor: 'high', text: 'high' })
    expect(bad.ready).toEqual({ tone: 'warn', text: 'Incomplete' })
    expect(bad.members.map(m => m.dup)).toEqual(['true', 'true', 'true'])
    expect(bad.members[2]?.vendor).toBe('unknown')
    const warn = must(bad.warn, 'panel warning')
    expect(warn.role).toBe('status')
    expect(warn.text).toContain('collapses to a single vendor family')
    expect(warn.advisories).toEqual(['Ignored 1 malformed panel entry.'])
  })

  test('unconfigured panel hides the unset source and keeps the config key in a tooltip', () => {
    const none = must(read(emptyDash()).vp, 'Verification panel status')
    expect(none.ready).toEqual({ tone: 'muted', text: 'Unconfigured' })
    expect(none.src).toBeNull()
    expect(none.empty).toContain('No panel members')
    expect(none.empty).not.toContain('settings.verify_panel')
    expect(none.emptyTip).toBe('settings.verify_panel')
    expect(must(none.warn).text).toContain('no verify_panel is configured')
  })

  test('loading skeleton; query error or older backend renders nothing', () => {
    const lo = must(read(loadingDash()).vp, 'loading status')
    expect([lo.busy, lo.skel, lo.state]).toEqual(['true', true, 'loading'])
    // Query error or an older backend without verify_panel renders nothing (ModelsQueryStatus covers it).
    expect(read(errorNoDataDash()).vp).toBeNull()
    expect(read(errorStaleDash()).vp).toBeNull()
    expect(read(partialDash()).vp).toBeNull()
  })
})

// --- Trends strip (/metrics/history) ----------------------------------------------------------

describe('sparkline math and verdictTone', () => {
  test('verdictTone maps verdicts to tones', () => {
    const tones = Object.fromEntries(['pass', 'reject', 'fail', 'inconclusive', 'INCONCLUSIVE', 'weird', null].map(v => [String(v), verdictTone(v)]))
    expect(tones).toEqual({ pass: 'pass', reject: 'reject', fail: 'reject', inconclusive: 'warn', INCONCLUSIVE: 'warn', weird: null, null: null })
  })

  test('sparkPoints / sparkPath over the 14-snapshot series, flat and gapped data', () => {
    expect(sparkPoints([0.5], 0, 1)).toEqual([[120, 28]]) // n=1: centred x, y(v) mid-plot
    const pts = sparkPoints(DIFF, 0.6, 1).map(p => must(p))
    expect(pts).toHaveLength(14)
    expect(pts[0]).toEqual([4, 30.2])
    expect(pts[13]).toEqual([236, 19.2])
    const xs = pts.map(([x]) => x)
    expect(xs).toEqual([...xs].sort((a, b) => a - b))
    expect(pts.every(([, y]) => y >= 6 && y <= 50)).toBe(true)
    expect(sparkPoints([3, 3], 3, 3)).toEqual([[4, 50], [236, 50]]) // hi == lo never divides by zero
    expect(sparkPath(sparkPoints([0.1, null, 0.3, 0.4], 0, 1))).toBe('M4,45.6 M158.7,36.8 L236,32.4') // a missing value breaks the line
    const path14 = sparkPath(sparkPoints(DIFF, 0.6, 1))
    expect(path14).toStartWith('M4,30.2 L')
    expect(path14.split(' L').length - 1).toBe(13)
  })
})

// --- computeWorkstreamPanels fixtures --------------------------------------------------------

const BASE = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const card = (o: Rec): Rec => ({ ...BASE, ...o })
const lane = (o: Rec): Rec => card({ status: 'done', phase: 'verify-diff', title: '[verify-diff] lane', created_at: 500, ...o })
const dec = (o: Rec): Rec => ({ workstream: 'omnim-ai-factonio-wave-2-watchdog-liveness', repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const consensusRow = (workstream: string, panelId: string, result: string, evidence: Rec = {}, extra: Rec = {}): Rec => dec({
  id: `d_vpc_${panelId}_${result}`, ts: '2026-11-25T17:00:00.000000Z', workstream, phase: 'verify', actor: 'orchestrator', decision: 'verify_panel_consensus',
  why: 'panel', result, evidence: { panel_id: panelId, has_disagreement: false, disagreement_summary: null, ...evidence }, ...extra,
})

const T0 = 'acme-api-panel'
const two = (a: Rec, b: Rec): Rec[] => [
  lane({ id: 't_l1', workstream: T0, panel_id: 'vp_aa', panel_vendor: 'openai', provider: 'openai', model: 'gpt-5.4', ...a }),
  lane({ id: 't_l2', workstream: T0, panel_id: 'vp_aa', panel_vendor: 'google', provider: 'google', model: 'gemini-3-pro', ...b }),
]
const cw = (cards: unknown, trail: unknown) => computeWorkstreamPanels(cards as never, trail)
const first = (cards: unknown, trail: unknown) => must(cw(cards, trail)[0], 'panel')

describe('computeWorkstreamPanels fail-closed consensus', () => {
  test('a pass needs the recorded consensus; disagreements carry a dissent', () => {
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), []).consensus).toBe('pending')
    const rec = first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass')])
    expect([rec.consensus, rec.vendors]).toEqual(['pass', ['openai', 'google']])
    const rj = first(two({ verdict: 'pass' }, { verdict: 'reject', summary: 'migration drops idx_cards_workstream without a backfill' }), [])
    expect([rj.consensus, rj.hasDisagreement]).toEqual(['reject', true])
    expect(rj.dissent).toEqual({ lead: 'google reject vs openai pass', quote: 'migration drops idx_cards_workstream without a backfill' })
    const inc = first(two({ verdict: 'pass' }, { verdict: 'inconclusive', summary: 'No browser available' }), [])
    expect([inc.consensus, inc.hasDisagreement, inc.dissent?.lead]).toEqual(['inconclusive', true, 'google inconclusive vs openai pass'])
  })

  test('pending lanes, recorded reject, single vendor, superseded rows, ordering and empty inputs', () => {
    const pe = first(two({ verdict: 'pass' }, { status: 'running', verdict: null }), [])
    expect([pe.consensus, pe.hasDisagreement, pe.decided, pe.lanes.length]).toEqual(['pending', false, 1, 2])
    const summary = 'Panel lanes disagree -- pass: verify-diff/openai; reject: verify-diff/google.'
    const rr = first(two({ verdict: 'pass' }, { status: 'running', verdict: null }), [consensusRow(T0, 'vp_aa', 'reject', { has_disagreement: true, disagreement_summary: summary })])
    expect([rr.consensus, rr.recorded, rr.hasDisagreement]).toEqual(['reject', 'reject', true])
    expect(rr.dissent).toEqual({ lead: summary, quote: null })
    // Degenerate single-vendor panel stays inconclusive even with a recorded pass.
    const sv = [lane({ id: 't_s1', panel_id: 'vp_sv', panel_vendor: 'openai', verdict: 'pass' }), lane({ id: 't_s2', panel_id: 'vp_sv', panel_vendor: 'openai', verdict: 'pass' })]
    expect(first(sv, [consensusRow(T0, 'vp_sv', 'pass')]).consensus).toBe('inconclusive')
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass', {}, { is_superseded: true })]).consensus).toBe('pending')
    const newer = lane({ id: 't_n1', panel_id: 'vp_bb', panel_vendor: 'openai', verdict: null, status: 'running', created_at: 900 })
    expect(cw([...two({ verdict: 'pass' }, { verdict: 'pass' }), newer], []).map(p => p.id)).toEqual(['vp_bb', 'vp_aa'])
    expect(cw([card({ id: 't_x', workstream: T0, phase: 'implement', status: 'done' })], [])).toEqual([])
    expect(cw(null, null)).toEqual([])
  })
})

// Expected-lane membership: a recorded/spawned 4-lane panel shrunk to its 2 diff lanes.
const FOUR = ['openai', 'google', 'openai', 'google'].map((v, i) => lane({ id: `t_${i}`, workstream: T0, panel_id: 'vp_m4', panel_vendor: v, phase: i < 2 ? 'verify-diff' : 'verify-blackbox', verdict: 'pass' }))
const rec4 = (result = 'pass', ev: Rec = {}) => consensusRow(T0, 'vp_m4', result, {
  lanes: FOUR.map(c => ({ task_id: c['id'], phase: c['phase'], vendor: c['panel_vendor'], status: 'done', verdict: 'pass' })),
  lane_fingerprint: FOUR.map(c => [c['id'], 'pass']), ...ev,
})
const SPAWN4 = dec({
  id: 'd_sv_m4', ts: '2026-11-25T16:00:00.000000Z', workstream: T0, phase: 'verify', actor: 'orchestrator', decision: 'spawn_verify', why: 'panel', result: 'spawned',
  evidence: { panel_id: 'vp_m4', panel_lanes: [
    { vendor: 'openai', label: 'openai', verify_diff_task_id: 't_0', verify_blackbox_task_id: 't_2' },
    { vendor: 'google', label: 'google', verify_diff_task_id: 't_1', verify_blackbox_task_id: 't_3' },
  ] },
})
const DIFF2 = FOUR.slice(0, 2)

describe('computeWorkstreamPanels missing expected lanes', () => {
  test('from the recorded consensus (object and string lanes) and a count-only shortfall', () => {
    const cases = { recordedLanes: [rec4()], recordedStringLanes: [consensusRow(T0, 'vp_m4', 'pass', { lanes: ['t_0', 't_1', 't_2', 't_3'] })] }
    for (const [key, trail] of Object.entries(cases)) {
      const p = first(DIFF2, trail)
      // Never the stale recorded pass.
      expect([key, p.consensus, p.missingLaneIds, p.expectedLaneCount, p.reason, p.lanes.length])
        .toEqual([key, 'inconclusive', ['t_2', 't_3'], 4, '2 expected lane(s) missing: t_2, t_3', 2])
    }
    const cnt = first(DIFF2, [consensusRow(T0, 'vp_m4', 'pass', { expected_lane_count: 4 })])
    expect([cnt.consensus, cnt.missingLaneIds, cnt.expectedLaneCount, cnt.reason]).toEqual(['inconclusive', [], 4, '2 expected lane(s) missing'])
  })

  test('from spawn_verify, with or without a recorded consensus', () => {
    for (const [key, trail] of Object.entries({ spawned: [SPAWN4, consensusRow(T0, 'vp_m4', 'pass')], spawnedNoConsensus: [SPAWN4] })) {
      const p = first(DIFF2, trail)
      expect([key, p.consensus, p.missingLaneIds, p.expectedLaneCount]).toEqual([key, 'inconclusive', ['t_2', 't_3'], 4])
    }
  })

  test('a reject beats missing lanes', () => {
    const cases = { rejectWins: first([DIFF2[0], { ...DIFF2[1], verdict: 'reject' }], [rec4()]), recordedRejectWins: first(DIFF2, [rec4('reject')]) }
    for (const [key, p] of Object.entries(cases)) expect([key, p.consensus, p.missingLaneIds, p.reason]).toEqual([key, 'reject', ['t_2', 't_3'], null])
  })

  test('full and grown lane sets', () => {
    const full = first(FOUR, [SPAWN4, rec4()])
    expect([full.consensus, full.missingLaneIds, full.expectedLaneCount, full.reason]).toEqual(['pass', [], 4, null])
    // A recorded pass covers only the lanes it evaluated; a new lane waits for re-evaluation.
    const grown = [...FOUR, lane({ id: 't_9', workstream: T0, panel_id: 'vp_m4', panel_vendor: 'openai', verdict: 'pass' })]
    expect(first(grown, [rec4()]).consensus).toBe('pending')
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass')]).expectedLaneCount).toBeNull()
  })
})
