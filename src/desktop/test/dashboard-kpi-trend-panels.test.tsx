// Dashboard polish (v0.2.0): the Verification Panels KPI card, the Settings Verification Panel status,
// the /metrics/history Trends strip (inline SVG sparklines, keyboard/pointer readout, empty / loading /
// error / partial states), and the sidebar's verification panels (fail-closed consensus, panel strip and
// footer, vendor badges, inconclusive tones, card drawer rows, missing expected lanes).
import { afterEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { Hit, HostNode, Mounted, QueryAnswer, QueryResult } from './harness'
import {
  byAttr, cls, env, expandDisclosures, find, findAll, fire, get, keydown, makeStorage, mountArea, mountPage,
  mountPane, must, normText, openDrawer, revealCard, selectStage, text, unitNode,
} from './harness'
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
const isNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v && 'type' in v
const flat = (v: unknown): unknown[] => (Array.isArray(v) ? v.flatMap(flat) : [v])
const kids = (n: HostNode): HostNode[] => flat(n.props['children']).filter(isNode)
const textOf = (tree: unknown, pred: (n: HostNode) => boolean): string | null => opt(find(tree, pred), normText)

function readBar(b: HostNode) {
  return { role: prop(b, 'role'), label: prop(b, 'aria-label'), segs: kids(b).map(s => [prop(s, 'data-tone'), (s.props['style'] as Rec)['flex']]) }
}

function readKpi(tree: unknown) {
  const k = find(tree, clsStarts('fc-card fc-kpi-vp'))
  if (k === null) return null
  return {
    flag: prop(k.node, 'data-flag'),
    text: normText(k.node),
    flagText: textOf(k.node, clsIs('fc-kpi-flag')),
    bar: opt(find(k.node, clsIs('fc-kpi-bar')), readBar),
    grid: opt(find(tree, clsStarts('fc-grid')), n => prop(n, 'className')),
  }
}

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

function readSvg(svg: HostNode) {
  const all = (t: string) => findAll(svg, x => x.type === t).map(h => h.node)
  return {
    viewBox: prop(svg, 'viewBox'),
    par: prop(svg, 'preserveAspectRatio'),
    hidden: prop(svg, 'aria-hidden'),
    paths: all('path').map(p => [prop(p, 'className'), String(prop(p, 'd'))] as const),
    circles: all('circle').map(c => [prop(c, 'className'), prop(c, 'cx'), prop(c, 'cy'), prop(c, 'r')]),
    lines: all('line').map(l => [prop(l, 'className'), prop(l, 'y1'), prop(l, 'strokeDasharray')]),
    hover: opt(find(svg, clsIs('fc-spark-hover')), n => prop(n, 'visibility')),
  }
}

function readSpark(n: HostNode) {
  const plot = get(n, clsIs('fc-spark-plot'))
  const delta = get(n, clsIs('fc-spark-delta'))
  const read = get(n, clsIs('fc-spark-read'))
  return {
    metric: String(prop(n, 'data-metric')),
    title: normText(get(n, clsIs('fc-k'))),
    value: normText(get(n, clsIs('fc-spark-v'))),
    delta: { tone: prop(delta, 'data-tone'), text: normText(delta), arrow: find(delta, x => x.type === 'svg') !== null },
    plot: { tabIndex: prop(plot, 'tabIndex'), role: prop(plot, 'role'), label: prop(plot, 'aria-label') },
    svg: must(opt(find(n, x => x.type === 'svg' && x.props['className'] === 'fc-spark-svg'), readSvg), 'spark svg'),
    legend: textOf(n, clsIs('fc-spark-legend')),
    read: { live: prop(read, 'aria-live'), text: normText(read) },
  }
}

function readTrendBox(sec: HostNode) {
  return {
    alert: opt(find(sec, byAttr('role', 'alert')), a => ({ text: normText(a), retry: find(a, byAttr('data-action', 'retry-history')) !== null })),
    empty: opt(find(sec, clsIs('fc-trail-state')), b => ({ title: normText(get(b, x => x.type === 'h3')), cmd: normText(get(b, clsIs('fc-trend-cmd'))) })),
    skeletons: opt(find(sec, clsIs('fc-trend-skel')), k => kids(k).length) ?? 0,
  }
}

function readTrend(tree: unknown) {
  const sec = must(find(tree, n => n.type === 'section' && n.props['className'] === 'fc-trend'), 'Trends section').node
  const sub = find(sec, clsIs('fc-sec-sub'))
  return {
    state: prop(sec, 'data-state'),
    busy: prop(sec, 'aria-busy'),
    stale: prop(sec, 'data-stale'),
    labelledBy: prop(sec, 'aria-labelledby'),
    heading: normText(get(sec, n => n.type === 'h2')),
    sub: opt(sub, normText),
    subTitle: opt(sub, n => prop(n, 'title')),
    srcs: findAll(sec, n => n.props['className'] === 'fc-trail-pill' && find(n, clsIs('fc-trail-k')) !== null).map(h => normText(h.node)),
    cards: findAll(sec, clsIs('fc-card fc-spark')).map(h => readSpark(h.node)),
    ...readTrendBox(sec),
  }
}

type Spark = ReturnType<typeof readSpark>
const byMetric = (cards: readonly Spark[]): Record<string, Spark> => Object.fromEntries(cards.map(c => [c.metric, c]))
const pick = (cards: readonly Spark[], metric: string): Spark => must(byMetric(cards)[metric], metric)

// --- dashboard fixtures -------------------------------------------------------------------------

const TREND_TS = (i: number) => `2026-11-${String(1 + i * 2).padStart(2, '0')}T12:00:00.000000+00:00`
const SNAP_SRC = ['merge', 'merge', 'retro', 'merge', 'panel_consensus', 'merge', 'merge', 'retro', 'merge', 'panel_consensus', 'merge', 'merge', 'panel_consensus', 'merge']
const DIFF = [0.78, 0.8, 0.79, 0.82, 0.83, 0.81, 0.84, 0.85, 0.84, 0.86, 0.87, 0.86, 0.88, 0.88]
const BB = [0.7, 0.72, 0.73, 0.72, 0.75, 0.76, 0.75, 0.78, 0.79, 0.78, 0.8, 0.81, 0.8, 0.82]
const ESC = [0.15, 0.14, 0.14, 0.13, 0.12, 0.12, 0.11, 0.11, 0.1, 0.1, 0.09, 0.09, 0.08, 0.08]
const WS = [4, 4, 5, 6, 6, 7, 8, 8, 9, 10, 10, 11, 12, 12]
const DONE = [12, 14, 17, 19, 21, 29, 34, 36, 39, 48, 52, 55, 58, 61]
const SNAPS: Rec[] = DIFF.map((d, i) => ({
  id: `ms_${String(i).padStart(12, '0')}`, ts: TREND_TS(i), source: SNAP_SRC[i], code_pass_rate: d,
  behavior_pass_rate: BB[i], escape_rate: ESC[i], workstreams_total: WS[i], cards_done: DONE[i],
}))

function bySource(snaps: readonly Rec[]): Record<string, number> {
  const out: Record<string, number> = {}
  for (const s of snaps) out[String(s['source'])] = (out[String(s['source'])] ?? 0) + 1
  return out
}

const HISTORY = (snaps: readonly Rec[]) => ({
  snapshots: snaps,
  summary: { total: snaps.length, snapshot_count: snaps.length, first_ts: snaps[0]?.['ts'] ?? null, latest_ts: snaps[snaps.length - 1]?.['ts'] ?? null, by_source: bySource(snaps) },
  filters: { since: '30d', limit: 100 },
})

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
const POLISH_METRICS = (vp: unknown) => ({
  range: '30d', workstream: null,
  totals: { cards: 9, done: 7, running: 1, blocked: 1, triage: 0, workstreams: 3 },
  phases: {},
  verification: { code: { pass: 4, reject: 1, inconclusive: 0, pass_rate: 0.8 }, behavior: { pass: 3, reject: 1, inconclusive: 1, pass_rate: 0.6 } },
  rework: { avg_runs_per_build_card: 1.2, cards_with_rework: 1, first_pass_rate: 0.8 },
  escapes: { count: 0, verified_total: 4, escape_rate: 0 },
  ...(vp === undefined ? {} : { verification_panels: vp }),
})
const vpCounts = (total: number, pass: number, reject: number, inconclusive: number, pending: number, disagreements: number) =>
  ({ total, pass, reject, inconclusive, pending, disagreements })

// The harness `QueryResult` omits `error` / `refetch`; the views read them off the real query object.
const q = (o: Rec): QueryResult => o as QueryResult
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

interface DashRun { m: Mounted; tree: unknown; settings: unknown; history: UseQueryOptions<unknown>[] }

/** Overview tab of `/factonio` plus Settings → Plugins → Factonio, both reading one fixture set. */
function dash(metrics: QueryAnswer, models: QueryAnswer, history: QueryResult): DashRun {
  const seen: UseQueryOptions<unknown>[] = []
  env.queryData = { metrics, models, 'metrics-history': opts => { seen.push(opts); return history } }
  const settings = mountArea('settings').render()
  const m = mountPage('overview')
  seen.length = 0
  return { m, tree: m.render(), settings, history: seen }
}

const read = (r: DashRun) => ({ kpi: readKpi(r.tree), vp: readVp(r.settings), trend: readTrend(r.tree) })
const populatedDash = () => dash(ok(POLISH_METRICS(vpCounts(5, 2, 1, 1, 1, 2))), ok({ ...MODELS, verify_panel: PANEL_OK, default_rigor: 'standard' }), ok(HISTORY(SNAPS)))
const singleDash = () => dash(ok(POLISH_METRICS(vpCounts(3, 3, 0, 0, 0, 0))), ok({ ...MODELS, verify_panel: PANEL_BAD, default_rigor: 'high' }), ok(HISTORY(SNAPS.slice(-1))))
const emptyDash = () => dash(ok(POLISH_METRICS(vpCounts(0, 0, 0, 0, 0, 0))), ok({ ...MODELS, verify_panel: PANEL_NONE, default_rigor: 'standard' }), ok(HISTORY([])))
const loadingDash = () => dash(LOADING, LOADING, LOADING)
const errorNoDataDash = (refetches: string[] = []) => dash(
  ok(POLISH_METRICS(undefined)),
  q({ data: undefined, isLoading: false, isError: true, error: new Error('500') }),
  q({ data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":"trail.db is locked"}'), refetch: () => refetches.push('h') }),
)
const errorStaleDash = () => dash(
  ok(POLISH_METRICS(vpCounts(1, 0, 0, 0, 1, 0))),
  ok({ ...MODELS }),
  q({ data: HISTORY(SNAPS.slice(0, 4)), isLoading: false, isError: true, error: new Error('fetch failed'), dataUpdatedAt: Date.now() - 4 * 60000 }),
)
// Partial / null KPI values and unsorted snapshots never crash the strip.
const PARTIAL = [
  { id: 'ms_c', ts: '2026-11-20T00:00:00Z', source: 'retro', code_pass_rate: null, behavior_pass_rate: 0.5, escape_rate: null, workstreams_total: 3, cards_done: null },
  { id: 'ms_a', ts: '2026-11-10T00:00:00Z', source: 'merge', code_pass_rate: 0.9, behavior_pass_rate: null, escape_rate: 0.25, workstreams_total: null, cards_done: 4 },
  { id: 'ms_b', ts: '2026-11-15T00:00:00Z', source: 'merge' },
]
const partialDash = () => dash(ok(POLISH_METRICS(null)), ok({ ...MODELS, verify_panel: null }), ok({ snapshots: PARTIAL, summary: {}, filters: {} }))

// --- Verification Panels KPI card -------------------------------------------------------------

describe('Verification Panels KPI card', () => {
  test('populated: six-card grid, amber disagreement flag and a segmented outcome bar', () => {
    const k = must(read(populatedDash()).kpi, 'KPI card')
    expect(k.grid).toBe('fc-grid fc-grid--6')
    expect(k.flag).toBe('disagree')
    expect(k.flagText).toBe('2 panel disagreements')
    expect(k.bar).toEqual({ role: 'img', label: '2 pass, 1 reject, 1 inconclusive, 1 pending', segs: [['ok', 2], ['bad', 1], ['warn', 1], ['pending', 1]] })
    expect(k.text).toContain('5 panels')
    expect(k.text).toContain('2 pass 1 reject 1 inconcl. 1 pending')
  })

  test('no amber flag without disagreements and zero counts are omitted from the bar', () => {
    const one = must(read(singleDash()).kpi, 'KPI card')
    expect(one.flag).toBeNull()
    expect(must(one.bar).segs).toEqual([['ok', 3]])
  })

  test('stale, empty, missing, loading states', () => {
    expect(read(errorStaleDash()).kpi?.text).toBe('Verification Panels 1 panel 0 pass 0 reject 0 inconcl. 1 pending')
    for (const [state, run] of [['empty', emptyDash], ['errorNoData', errorNoDataDash], ['partial', partialDash]] as const) {
      const k = must(read(run()).kpi, `${state} KPI card`)
      expect([state, k.text]).toEqual([state, 'Verification Panels 0 No panels yet · repositories with high rigor run one'])
      expect([state, k.bar]).toEqual([state, null])
    }
    expect(read(loadingDash()).kpi?.text).toBe('Verification Panels — Loading')
  })
})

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

describe('Trends strip query and placement', () => {
  test('one 30s-polled /metrics/history query placed between the KPIs and Phase Durations', async () => {
    const r = populatedDash()
    const h = must(r.history[0], 'history query')
    expect({ key: h.queryKey, interval: h.refetchInterval }).toEqual({ key: ['factonio', 'metrics-history', '30d'], interval: 30000 })
    await h.queryFn({ queryKey: h.queryKey, signal: new AbortController().signal })
    expect(r.m.rests[r.m.rests.length - 1]?.path).toBe('/metrics/history?since=30d&limit=100')
    expect(findAll(r.tree, n => n.type === 'h2').map(x => normText(x.node))).toEqual(['Last 30 days', 'Trends', 'Phase Durations'])
  })
})

describe('Overview KPIs when GET /metrics fails', () => {
  const metricsAlertOf = (tree: unknown) => opt(find(tree, byAttr('data-alert', 'metrics')), n => ({ cls: prop(n, 'className'), role: prop(n, 'role'), stale: prop(n, 'data-stale'), text: normText(n) }))
  const sections = (tree: unknown) => findAll(tree, n => n.type === 'h2').map(x => normText(x.node))
  const failing = (data: unknown, error: Error, refetches: string[]) => dash(q({ data, isLoading: false, isError: true, error, dataUpdatedAt: Date.now() - 6 * 60000, refetch: () => refetches.push('m') }), ok({ ...MODELS }), ok(HISTORY(SNAPS)))

  test('initial failure: an error alert with Retry replaces the stuck KPI tiles and durations', () => {
    const refetches: string[] = []
    const r = failing(undefined, new Error('503: {"detail":"trail.db unreadable"}'), refetches)
    expect(metricsAlertOf(r.tree)).toEqual({ cls: 'fc-alert fc-trail-alert', role: 'alert', stale: null, text: 'Couldn’t refresh KPIs (HTTP 503). The metrics endpoint could not be loaded. Retry' })
    expect([find(r.tree, clsStarts('fc-grid')), readKpi(r.tree), sections(r.tree)]).toEqual([null, null, ['Last 30 days', 'Trends']])
    expect(normText(r.tree)).not.toContain('Loading')
    fire(find(r.tree, byAttr('data-action', 'retry-metrics')))
    expect(refetches).toEqual(['m'])
    expect(metricsAlertOf(failing(undefined, new Error('Failed to fetch'), []).tree)?.text).toBe('Couldn’t refresh KPIs. The metrics endpoint could not be loaded. Retry')
  })

  test('failed refresh: cached KPI tiles and durations stay beneath a non-destructive stale alert', () => {
    const r = failing(POLISH_METRICS(vpCounts(1, 0, 0, 0, 1, 0)), new Error('502: bad gateway'), [])
    expect(metricsAlertOf(r.tree)).toEqual({ cls: 'fc-alert fc-trail-alert', role: 'alert', stale: 'true', text: 'Couldn’t refresh KPIs (HTTP 502). Showing data from 6 min ago. Retry' })
    expect(readKpi(r.tree)?.text).toBe('Verification Panels 1 panel 0 pass 0 reject 0 inconcl. 1 pending')
    expect(sections(r.tree)).toEqual(['Last 30 days', 'Trends', 'Phase Durations'])
    expect(metricsAlertOf(populatedDash().tree)).toBeNull()
  })
})

describe('Trends strip populated inline SVG', () => {
  test('section header: state, heading, latest date, window tooltip and source pills', () => {
    const t = readTrend(populatedDash().tree)
    expect([t.state, t.labelledBy, t.heading]).toEqual(['populated', 'fc-trend-h', 'Trends'])
    expect(t.busy).toBeNull()
    expect(t.alert).toBeNull()
    // The latest date lives once in the header; the window is its tooltip.
    expect(t.sub).toMatch(/^14 snapshots · Latest · \w+ \d+$/)
    expect(String(t.subTitle)).toMatch(/^\w+ \d+ – \w+ \d+$/)
    expect(t.srcs).toEqual(['merge 9', 'retro 2', 'panel consensus 3'])
    expect(t.cards.map(c => c.metric)).toEqual(['pass', 'escape', 'throughput'])
  })

  test('pass-rate card: two series, end dot, baseline and accessible plot', () => {
    const p = pick(readTrend(populatedDash().tree).cards, 'pass')
    expect(p.title).toBe('Verification Pass Rate')
    expect(p.value).toBe('88% Behavior 82%')
    expect(p.delta).toEqual({ tone: 'ok', text: '+10 pts', arrow: true })
    expect([p.svg.viewBox, p.svg.par, p.svg.hidden, p.svg.hover]).toEqual(['0 0 240 56', 'none', 'true', 'hidden'])
    expect(p.svg.paths.map(([c]) => c)).toEqual(['fc-spark-line fc-spark-line--2', 'fc-spark-line'])
    const line = must(p.svg.paths[1])[1]
    expect(line).toStartWith('M4,30.2 L21.8,28 ')
    expect(line).toEndWith(' L236,19.2')
    expect(p.svg.circles).toEqual([['fc-spark-end', 236, 19.2, 2.75]])
    expect(p.svg.lines[0]).toEqual(['fc-spark-base', 50, null]) // baseline at H - PB
    expect(p.plot).toEqual({ tabIndex: 0, role: 'group', label: 'Verification Pass Rate: 14 snapshots, latest 88%. Use left and right arrow keys to read each snapshot.' })
    expect(p.legend).toBe('Code Check Behavior Check')
    expect(p.read).toEqual({ live: 'polite', text: 'Hover or use ← → to read a snapshot' })
  })

  test('escape and throughput cards: area fill, good-direction deltas, one primary series', () => {
    const cards = readTrend(populatedDash().tree).cards
    const e = pick(cards, 'escape')
    expect(e.legend).toBe('Escaped regressions')
    expect(e.delta).toEqual({ tone: 'ok', text: '−7 pts', arrow: true }) // escape going down is good
    expect(e.svg.paths.map(([c]) => c)).toEqual(['fc-spark-area', 'fc-spark-line'])
    expect(must(e.svg.paths[0])[1]).toEndWith(' L236,50 L4,50 Z')
    const w = pick(cards, 'throughput')
    expect(w.value).toBe('12 61 cards done')
    expect(w.delta).toEqual({ tone: 'ok', text: '+8', arrow: true })
    // One primary series; `cards done` appears once (headline), never a second line.
    expect(w.svg.paths.map(([c]) => c)).toEqual(['fc-spark-line'])
    expect(w.legend).toBe('Workstreams')
    expect(w.read.text).toBe('Hover or use ← → to read a snapshot')
    for (const c of cards) {
      expect([c.metric, c.read.text.includes('Latest')]).toEqual([c.metric, false])
      expect([c.metric, Boolean(c.legend)]).toEqual([c.metric, true])
    }
  })
})

describe('Trends strip keyboard and pointer readout', () => {
  const plotOf = (tree: unknown, metric: string): HostNode =>
    get(get(tree, n => n.props['className'] === 'fc-card fc-spark' && n.props['data-metric'] === metric), clsIs('fc-spark-plot'), `${metric} plot`)
  const handler = (n: HostNode, name: string) => n.props[name] as (e: unknown) => void
  const card = (tree: unknown, metric: string) => pick(readTrend(tree).cards, metric)

  test('Home / arrows / End scrub the pass-rate chart and clamp at the ends', () => {
    const r = populatedDash()
    let tree = r.tree
    const key = (k: string) => {
      const res = keydown(plotOf(tree, 'pass'), k)
      tree = r.m.render()
      return res.prevented
    }
    expect(key('Home')).toBe(true)
    const home = card(tree, 'pass')
    expect(home.svg.hover).toBe('visible')
    expect(home.svg.circles).toContainEqual(['fc-spark-hot', 4, 30.2, 3.25])
    expect(home.read.text).toMatch(/^\w+ \d+ merge Code 78% Behavior 70%$/)
    key('ArrowRight')
    expect(card(tree, 'pass').read.text).toMatch(/^\w+ \d+ merge Code 80% Behavior 72%$/)
    key('ArrowLeft')
    key('ArrowLeft')
    expect(card(tree, 'pass').read.text).toMatch(/Code 78% Behavior 70%$/)
    key('End')
    expect(card(tree, 'pass').read.text).toMatch(/^\w+ \d+ merge Code 88% Behavior 82%$/)
    expect(key('a')).toBe(false)
  })

  test('focus shows and blur hides the hover marker; pointer scrubs and leave resets', () => {
    const r = populatedDash()
    handler(plotOf(r.tree, 'escape'), 'onFocus')({})
    let tree = r.m.render()
    expect(card(tree, 'escape').svg.hover).toBe('visible')
    handler(plotOf(tree, 'escape'), 'onBlur')({})
    tree = r.m.render()
    expect(card(tree, 'escape').svg.hover).toBe('hidden')
    handler(plotOf(tree, 'throughput'), 'onPointerMove')({ clientX: 10, currentTarget: { getBoundingClientRect: () => ({ left: 0, width: 240 }) } })
    tree = r.m.render()
    expect(card(tree, 'throughput').read.text).toMatch(/4 workstreams 12 done$/)
    handler(plotOf(tree, 'throughput'), 'onPointerLeave')({ currentTarget: {} })
    tree = r.m.render()
    expect(card(tree, 'throughput').read.text).toBe('Hover or use ← → to read a snapshot')
  })
})

describe('Trends strip edge states', () => {
  test('a single snapshot draws a centred dot and a dashed baseline, never a 1-point path', () => {
    const t = readTrend(singleDash().tree)
    expect(t.sub).toMatch(/^1 snapshot · Latest · \w+ \d+$/)
    expect(t.cards).toHaveLength(3)
    for (const c of t.cards) {
      expect([c.metric, c.delta]).toEqual([c.metric, { tone: 'flat', text: 'first snapshot', arrow: false }])
      expect([c.metric, c.svg.paths]).toEqual([c.metric, []])
      expect(c.svg.circles).toHaveLength(1)
      const [klass, cx, cy, rad] = must(c.svg.circles[0])
      expect([klass, cx, rad]).toEqual(['fc-spark-end', 120, 3.5])
      expect(c.svg.lines).toEqual([['fc-spark-base', cy, '2 3']])
    }
  })

  test('empty, loading and error states', () => {
    const e = readTrend(emptyDash().tree)
    expect(e.state).toBe('empty')
    expect(e.empty).toEqual({ title: 'Snapshots appear automatically as PRs merge', cmd: 'hermes factonio metrics --snapshot' })
    expect(e.cards).toEqual([])
    const lo = readTrend(loadingDash().tree)
    expect([lo.state, lo.busy, lo.sub, lo.skeletons]).toEqual(['loading', 'true', 'Loading snapshots…', 3])
    expect(lo.cards).toEqual([])
    const refetches: string[] = []
    const er = errorNoDataDash(refetches)
    const et = readTrend(er.tree)
    expect(et.state).toBe('error')
    expect(et.alert).toEqual({ text: 'Couldn’t refresh snapshots (HTTP 503). The history endpoint could not be loaded. Retry', retry: true })
    expect(et.cards).toEqual([])
    fire(find(er.tree, byAttr('data-action', 'retry-history')))
    expect(refetches).toEqual(['h'])
    const st = readTrend(errorStaleDash().tree)
    expect([st.state, st.stale]).toEqual(['populated', 'true'])
    expect(st.alert?.text).toBe('Couldn’t refresh snapshots. Showing data from 4 min ago. Retry')
    expect(st.cards).toHaveLength(3)
  })

  test('partial / null KPIs and unsorted snapshots do not crash', () => {
    const t = readTrend(partialDash().tree)
    expect(t.state).toBe('populated')
    expect(t.sub).toMatch(/^3 snapshots · /)
    expect(pick(t.cards, 'pass').value).toBe('— Behavior 50%')
    expect(pick(t.cards, 'escape').value).toBe('—')
    expect(pick(t.cards, 'throughput').value).toBe('3 — cards done')
    for (const c of t.cards) {
      expect([c.metric, c.delta.tone]).toEqual([c.metric, 'flat'])
      for (const [, d] of c.svg.paths) expect([c.metric, d.includes('NaN'), d.includes('undefined')]).toEqual([c.metric, false, false])
    }
    // Snapshots are re-sorted oldest -> newest before plotting.
    expect(t.sub).toMatch(/Latest · \w+ 20$/)
  })
})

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

// --- sidebar verification panels ----------------------------------------------------------------

const WS_DIS = 'omnim-ai-factonio-workstream-card-index'
const WS_PEND = 'omnim-ai-factonio-watchdog-liveness'
const WS_REC = 'omnim-ai-factonio-recorded-panel'
const WS_MISS = 'omnim-ai-factonio-shrunk-panel'
// The same disagreeing panel plus a still-running Behavior lane: a mixed-phase panel keeps the full strip.
const WS_DISM = 'omnim-ai-factonio-mixed-panel'
const PR214 = { repo: 'omnim-ai/factonio', number: 214, url: 'https://github.com/omnim-ai/factonio/pull/214' }
const REASON = 'migration drops idx_cards_workstream without a backfill; rollback leaves orphaned rows'
const google = { panel_vendor: 'google', provider: 'google', model: 'gemini-3-pro' }
const openai = { panel_vendor: 'openai', provider: 'openai', model: 'gpt-5.4' }
const anthropic = { panel_vendor: 'anthropic', provider: 'anthropic', model: 'claude-opus-5-5' }
const PANEL_CARDS = [
  card({ id: 't_imp', workstream: WS_DIS, phase: 'implement', status: 'done', title: '[implement] index migration', pr: PR214, change: { forge: 'github', change_id: 214, url: PR214.url }, created_at: 100 }),
  lane({ id: 't_8f2a', workstream: WS_DIS, panel_id: 'vp_9a4c1e', ...google, verdict: 'reject', pr: PR214, title: '[verify-diff] lane google', summary: REASON }),
  lane({ id: 't_8f2b', workstream: WS_DIS, panel_id: 'vp_9a4c1e', ...openai, verdict: 'pass', pr: PR214, title: '[verify-diff] lane openai' }),
  lane({ id: 't_8f2c', workstream: WS_DIS, panel_id: 'vp_9a4c1e', ...anthropic, verdict: 'inconclusive', pr: PR214, title: '[verify-diff] lane anthropic', summary: 'Could not reproduce locally', created_at: 501 }),
  card({ id: 't_w1', workstream: WS_PEND, phase: 'implement', status: 'done', title: '[implement] liveness', created_at: 100 }),
  lane({ id: 't_w2', workstream: WS_PEND, panel_id: 'vp_c20d55', ...openai, verdict: 'pass', title: '[verify-blackbox] lane openai', phase: 'verify-blackbox' }),
  lane({ id: 't_w3', workstream: WS_PEND, panel_id: 'vp_c20d55', ...google, verdict: null, status: 'running', title: '[verify-blackbox] lane google', phase: 'verify-blackbox' }),
  lane({ id: 't_r1', workstream: WS_REC, panel_id: 'vp_3f71b0', panel_vendor: 'openai', verdict: 'pass' }),
  lane({ id: 't_r2', workstream: WS_REC, panel_id: 'vp_3f71b0', panel_vendor: 'google', verdict: 'pass' }),
  lane({ id: 't_r3', workstream: WS_REC, panel_id: 'vp_3f71b0', panel_vendor: 'openai', verdict: 'pass', phase: 'verify-blackbox' }),
  lane({ id: 't_r4', workstream: WS_REC, panel_id: 'vp_3f71b0', panel_vendor: 'google', verdict: 'pass', phase: 'verify-blackbox' }),
  lane({ id: 't_m0', workstream: WS_MISS, panel_id: 'vp_5e0d12', panel_vendor: 'openai', verdict: 'pass' }),
  lane({ id: 't_m1', workstream: WS_MISS, panel_id: 'vp_5e0d12', panel_vendor: 'google', verdict: 'pass' }),
  card({ id: 't_ximp', workstream: WS_DISM, phase: 'implement', status: 'done', title: '[implement] index migration', created_at: 100 }),
  lane({ id: 't_9f2a', workstream: WS_DISM, panel_id: 'vp_9a4c2f', ...google, verdict: 'reject', title: '[verify-diff] lane google', summary: REASON }),
  lane({ id: 't_9f2b', workstream: WS_DISM, panel_id: 'vp_9a4c2f', ...openai, verdict: 'pass', title: '[verify-diff] lane openai' }),
  lane({ id: 't_9f2c', workstream: WS_DISM, panel_id: 'vp_9a4c2f', ...anthropic, verdict: 'inconclusive', title: '[verify-diff] lane anthropic', summary: 'Could not reproduce locally', created_at: 501 }),
  lane({ id: 't_9f2d', workstream: WS_DISM, panel_id: 'vp_9a4c2f', ...openai, verdict: null, status: 'running', title: '[verify-blackbox] lane openai', phase: 'verify-blackbox', created_at: 502 }),
]
const MISS_LANES = ['t_m0', 't_m1', 't_m2', 't_m3'].map(task_id => ({ task_id, status: 'done', verdict: 'pass' }))
const PANEL_TRAIL = { decisions: [consensusRow(WS_REC, 'vp_3f71b0', 'pass'), consensusRow(WS_MISS, 'vp_5e0d12', 'pass', { lanes: MISS_LANES })], summary: { total: 2 }, filters: {} }

const isPanelStrip = (n: HostNode): boolean => { const c = cls(n).split(/\s+/); return c.includes('fc-sb-panel') && !c.includes('fc-sb-arena') }
const isPanelFoot = clsIs('fc-sb-panel-foot')
const isAnyPanel = (n: HostNode): boolean => isPanelStrip(n) || isPanelFoot(n)
const RAW_ID = /\b(?:vp|ar|t)_[a-z0-9_]+\b/gi
const section = (tree: unknown, workstream: string): Hit | null => find(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream)
const articles = (ns: readonly HostNode[]): HostNode[] => ns.filter(ch => ch.type === 'article')

/** The panel's host list: the lane cards rendered beside it, then the strip / footer itself. */
function hostCards(st: Hit) {
  const ws = kids(must(st.anc[st.anc.length - 1], 'panel host'))
  return {
    cardsOrder: ws.map(ch => String(ch.props['className'] ?? ch.type).split(' ')[0]),
    cardIds: articles(ws).map(ch => ch.props['data-id']),
    cardPrChips: articles(ws).map(ch => findAll(ch, n => n.type === 'a').length),
  }
}

const bodyOrder = (sec: HostNode) => kids(get(sec, clsIs('fc-sb-ws-body'))).map(ch => ch.props['className'] ?? ch.type)
const nested = (st: HostNode) => ({ vendors: findAll(st, clsIs('fc-sb-vendors')).length, strips: findAll(st, clsIs('fc-sb-strip-bar')).length, callouts: findAll(st, clsIs('fc-sb-callout')).length })
const panelAttrs = (st: HostNode) => ({ label: prop(st, 'aria-label'), role: prop(st, 'role'), consensus: prop(st, 'data-consensus'), disagree: prop(st, 'data-disagree') })

// Every lane card renders above the panel: the flat inline footer replaces the full strip.
function readFoot(tree: unknown, workstream: string) {
  const sec = section(tree, workstream)
  const st = sec === null ? null : find(sec.node, isPanelFoot)
  if (sec === null || st === null) return null
  const detail = find(sec.node, clsIs('fc-sb-detail-f'))
  return {
    ...panelAttrs(st.node),
    ...hostCards(st),
    inline: prop(st.node, 'data-inline'),
    summary: normText(get(st.node, clsIs('fc-sb-panel-foot-sum'))),
    recheck: find(st.node, byAttr('data-action', 're-evaluate')) !== null,
    prLinks: findAll(st.node, n => n.type === 'a').map(h => [normText(h.node), h.node.props['href']]),
    nested: nested(st.node),
    rawIds: text(st.node).match(RAW_ID) ?? [],
    footPr: detail === null ? 0 : findAll(detail.node, n => n.type === 'a').length,
    bodyOrder: bodyOrder(sec.node),
  }
}

function readCallout(c: HostNode) {
  return {
    tone: prop(c, 'data-tone'), kind: prop(c, 'data-kind'), role: prop(c, 'role'), text: normText(c),
    title: prop(get(c, clsIs('fc-sb-callout-body')), 'title'), quote: find(c, n => n.type === 'q') !== null,
  }
}

interface StripInit { compact: unknown; open: unknown; expanded: unknown; bar: string; body: boolean }

function readStrip(tree: unknown, workstream: string, init: Record<string, StripInit>) {
  const sec = section(tree, workstream)
  const st = sec === null ? null : find(sec.node, isPanelStrip)
  if (sec === null || st === null) return null
  const bar = get(st.node, clsIs('fc-sb-strip-bar'))
  const tag = get(bar, clsIs('fc-sb-tag'))
  return {
    ...panelAttrs(st.node),
    ...hostCards(st),
    init: init[workstream] ?? null,
    tone: prop(st.node, 'data-tone'),
    tag: { tone: prop(tag, 'data-tone'), text: normText(tag) },
    summary: normText(get(bar, clsIs('fc-sb-strip-sum'))),
    rawIds: text(st.node).match(RAW_ID) ?? [],
    vendors: findAll(st.node, clsIs('fc-sb-vendor')).map(h => [h.node.props['data-verdict'], normText(h.node), h.node.props['title']]),
    callout: opt(find(st.node, clsIs('fc-sb-callout')), readCallout),
    bodyOrder: bodyOrder(sec.node),
  }
}

function cardTop(tree: unknown, id: string) {
  const a = get(tree, n => n.type === 'article' && n.props['data-id'] === id, id)
  const dot = get(a, clsIs('fc-sb-dot'))
  return {
    attn: prop(a, 'data-attn'),
    dot: prop(dot, 'data-status'),
    dotLabel: prop(dot, 'aria-label'),
    vendor: opt(find(get(a, clsIs('fc-sb-card-top')), clsIs('fc-sb-vendor')), v => ({ text: normText(v), title: prop(v, 'title') })),
    verdictTone: opt(find(a, n => n.props['data-verdict'] !== undefined && n.props['data-verdict'] !== null), n => prop(n, 'data-tone')),
  }
}

const unitCount = (tree: unknown): number => findAll(tree, clsIs('fc-sb-unit')).length

// Panel strips live in a unit's Code / Behavior detail strip: open one where none shows yet.
function openPanels(m: Mounted, tree: unknown): unknown {
  let t = tree
  for (let i = 0; i < unitCount(t); i++) {
    if (find(must(unitNode(t, i)).node, isAnyPanel) !== null) continue
    for (const stage of ['code', 'behavior']) {
      t = expandDisclosures(m, selectStage(m, t, i, stage), { cards: true })
      if (find(must(unitNode(t, i)).node, isAnyPanel) !== null) break
    }
  }
  return t
}

const workstreamsOf = (tree: unknown): string[] => findAll(tree, n => n.type === 'section').map(h => String(h.node.props['data-workstream']))

// Record each panel strip's default fold state, then expand folded (clean-pass) strips to read their body.
function unfoldStrips(m: Mounted, tree: unknown, init: Record<string, StripInit>): unknown {
  let t = tree
  for (const workstream of workstreamsOf(t)) {
    const st = opt(section(t, workstream), s => find(s, isPanelStrip))
    if (st === null || st === undefined) continue
    const bar = get(st.node, clsIs('fc-sb-strip-bar'))
    init[workstream] = { compact: prop(st.node, 'data-compact'), open: prop(st.node, 'data-open'), expanded: prop(bar, 'aria-expanded'), bar: normText(bar), body: find(st.node, clsIs('fc-sb-strip-body')) !== null }
    if (st.node.props['data-open'] !== 'false') continue
    fire(find(st.node, byAttr('data-action', 'toggle-strip')))
    t = m.render()
  }
  return t
}

function drawerFields(tree: unknown, id: string): Record<string, string> {
  const dl = get(get(tree, n => n.type === 'article' && n.props['data-id'] === id), n => n.type === 'dl', `${id} drawer`)
  return Object.fromEntries(findAll(dl, n => n.type === 'dd').map(h => [String(h.node.props['data-field']), normText(h.node)]))
}

function readDrawer(tree: unknown, id: string) {
  const dl = get(get(tree, n => n.type === 'article' && n.props['data-id'] === id), n => n.type === 'dl')
  const dd = (f: string) => get(dl, n => n.type === 'dd' && n.props['data-field'] === f, f)
  return {
    order: findAll(dl, n => n.type === 'dd').map(h => h.node.props['data-field']),
    fields: drawerFields(tree, id),
    labels: findAll(dl, n => n.type === 'dt').map(h => normText(h.node)),
    panelTone: prop(get(dd('panel'), clsIs('fc-sb-tag')), 'data-tone'),
    peers: findAll(dd('peers'), clsIs('fc-sb-vendor')).map(h => h.node.props['data-verdict']),
  }
}

function headerOpenPill(tree: unknown) {
  const p = get(get(tree, clsIs('fc-sb-head')), n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === 'open', 'Active pill')
  return { hot: prop(p, 'data-hot'), dot: find(p, clsIs('fc-sb-hot')) !== null }
}

const flowsOf = (tree: unknown): Record<string, unknown> => Object.fromEntries(findAll(tree, n => n.type === 'section').map(h =>
  [String(h.node.props['data-workstream']), opt(find(h.node, clsIs('fc-vf')), n => prop(n, 'aria-label'))]))

function mountPanels(trail: QueryResult): Mounted {
  env.queryData = { cards: ok({ cards: PANEL_CARDS }), trail }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

function sidebarScenario() {
  const m = mountPanels(ok(PANEL_TRAIL))
  const init: Record<string, StripInit> = {}
  let tree = unfoldStrips(m, openPanels(m, expandDisclosures(m, m.render(), { cards: true })), init)
  const S = {
    flows: flowsOf(tree), header: headerOpenPill(tree),
    dis: readFoot(tree, WS_DIS), disStrip: readStrip(tree, WS_DIS, init), disFull: readStrip(tree, WS_DISM, init),
    pend: readStrip(tree, WS_PEND, init), pendFoot: readFoot(tree, WS_PEND), rec: readStrip(tree, WS_REC, init), miss: readStrip(tree, WS_MISS, init),
  }
  tree = openDrawer(m, tree, 't_m0')
  const missDrawer = drawerFields(tree, 't_m0')
  const cards: Record<string, ReturnType<typeof cardTop>> = {}
  for (const id of ['t_8f2a', 't_8f2b', 't_8f2c', 't_w3', 't_imp']) {
    tree = revealCard(m, tree, id)
    cards[id] = cardTop(tree, id)
  }
  tree = openDrawer(m, tree, 't_8f2a')
  const drawer = readDrawer(tree, 't_8f2a')
  tree = openDrawer(m, tree, 't_imp')
  return { ...S, missDrawer, cards, drawer, nonPanelDrawer: Object.keys(drawerFields(tree, 't_imp')) }
}

let cached: ReturnType<typeof sidebarScenario> | null = null
const sidebar = () => (cached ??= sidebarScenario())

describe('sidebar panel strip, footer and disagreement callout', () => {
  test('a fully rendered panel goes flat: one hairline footer with summary, Re-check and the unit PR link', () => {
    const dis = must(sidebar().dis, 'disagreeing panel footer')
    // Every lane card of the panel renders above it, so the strip goes flat (no vendor chips, nested strip or callouts).
    expect(dis.bodyOrder).toEqual(['fc-sb-unit'])
    expect(dis.cardsOrder).toEqual(['fc-sb-card', 'fc-sb-card', 'fc-sb-card', 'fc-sb-panel-foot'])
    expect(dis.cardIds).toEqual(['t_8f2c', 't_8f2b', 't_8f2a'])
    expect(sidebar().disStrip).toBeNull()
    expect([dis.inline, dis.role]).toEqual(['true', 'group'])
    expect(dis.label).toBe('Verification panel: reject, 3 of 3 lanes, lanes disagree')
    expect([dis.consensus, dis.disagree]).toEqual(['reject', 'true'])
    expect(dis.summary).toBe('Vendors disagree')
    expect(dis.recheck).toBe(true)
    expect(dis.prLinks).toEqual([['#214', 'https://github.com/omnim-ai/factonio/pull/214']])
    expect(dis.nested).toEqual({ vendors: 0, strips: 0, callouts: 0 })
    expect(dis.rawIds).toEqual([])
    // Lane cards on the unit's own PR drop their PR chip, and the popover footer never repeats the link.
    expect([dis.cardPrChips, dis.footPr]).toEqual([[0, 0, 0], 0])
  })

  test('a mixed-phase panel keeps the full diagnostic strip with short model chips and a vendor disagree callout', () => {
    const full = must(sidebar().disFull, 'mixed-phase strip')
    expect(full.cardsOrder).toEqual(['fc-sb-card', 'fc-sb-card', 'fc-sb-card', 'fc-sb-panel'])
    expect(full.cardIds).toEqual(['t_9f2c', 't_9f2b', 't_9f2a'])
    expect(full.role).toBe('group')
    expect(full.label).toBe('Verification panel: reject, 3 of 4 lanes, lanes disagree')
    expect([full.consensus, full.disagree, full.tone]).toEqual(['reject', 'true', 'reject'])
    // The consensus tag reads Title Case; `data-consensus` keeps the wire value.
    expect(full.tag).toEqual({ tone: 'reject', text: 'Rejected' })
    // Non-clean outcomes start expanded; the raw vp_* id lives only in the card drawer.
    const init = must(full.init)
    expect([init.compact, init.open, init.expanded, init.body]).toEqual(['false', 'true', 'true', true])
    expect(full.summary).toBe('Vendors disagree')
    expect(init.bar).not.toContain('vp_')
    expect(full.rawIds).toEqual([])
    expect(full.vendors.map(v => v.slice(0, 2))).toEqual([['reject', 'gemini-3-pro · code check'], ['pass', 'gpt-5.4 · code check'], ['inconclusive', 'claude-opus-5-5 · code check'], ['pending', 'gpt-5.4 · behavior check']])
    expect(full.vendors[0]?.[2]).toBe('code check · google/gemini-3-pro: reject')
    const co = must(full.callout)
    expect([co.tone, co.kind, co.role]).toEqual(['warn', 'disagree', 'note'])
    // The rejected lane card beside the strip already quotes the reason, so the strip points at it.
    expect(co.quote).toBe(false)
    expect(co.text).toBe('Disagree google reject vs openai pass, anthropic inconclusive · reason above')
    expect(co.title).toBe(`google reject vs openai pass, anthropic inconclusive: “${REASON}”`)
  })

  test('a pending panel footer reads flat; a recorded clean pass folds to a 1-line summary', () => {
    const s = sidebar()
    expect(s.pend).toBeNull()
    const pend = must(s.pendFoot, 'pending footer')
    expect([pend.inline, pend.consensus, pend.disagree]).toEqual(['true', 'pending', 'false'])
    expect(pend.summary).toBe('Pending · 1 of 2 lanes')
    expect(pend.cardIds).toEqual(['t_w3', 't_w2'])
    expect(pend.nested).toEqual({ vendors: 0, strips: 0, callouts: 0 })
    expect(pend.prLinks).toEqual([])
    const rec = must(s.rec, 'recorded strip')
    expect(rec.tag).toEqual({ tone: 'pass', text: 'Passed' })
    const init = must(rec.init)
    expect([init.compact, init.open, init.expanded, init.body]).toEqual(['true', 'false', 'false', false])
    expect(init.bar).toBe('Panel Pass · 4 of 4 lanes agree Passed')
    // Mixed diff + black-box lanes name the phase on each chip.
    expect(rec.vendors.map(v => v[1])).toEqual(['claude-sonnet-4-5 · code check', 'claude-sonnet-4-5 · code check', 'claude-sonnet-4-5 · behavior check', 'claude-sonnet-4-5 · behavior check'])
  })

  test('pipeline flows: rejected Code Check and a short panel reads inconclusive', () => {
    const flows = sidebar().flows
    expect(flows[WS_DIS]).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Rejected; Behavior Check Queued; Merge Gate Waiting')
    // A panel short of expected lanes reads inconclusive (amber), never a silent pass.
    expect(String(flows[WS_MISS])).toContain('Code Check Inconclusive')
  })

  test('while /trail loads a pass is never claimed and the pane only queries /cards and /trail', () => {
    const m = mountPanels(LOADING)
    const tree = openPanels(m, expandDisclosures(m, m.render()))
    expect(must(readStrip(tree, WS_REC, {})).consensus).toBe('pending')
    m.render()
    const keys = (k: string) => env.queries.filter(x => x.key[1] === k)
    expect(keys('workstreams').filter(x => x.enabled).map(x => x.key.join('/'))).toEqual(['factonio/workstreams/sess_demo'])
    expect(keys('trail').map(x => x.key.join('/'))).toEqual(['factonio/trail/200'])
    expect(env.queries.filter(x => x.key[1] !== 'workstreams' && x.key[1] !== 'trail').map(x => x.key.join('/'))).toEqual([])
  })
})

describe('sidebar card vendor badges and inconclusive tone', () => {
  test('lane cards carry a short model badge, attention and verdict tones', () => {
    const c = sidebar().cards
    expect(c['t_8f2a']?.vendor).toEqual({ text: 'gemini-3-pro', title: 'google/gemini-3-pro' })
    expect([c['t_8f2a']?.attn, c['t_8f2a']?.dot, c['t_8f2a']?.verdictTone]).toEqual(['bad', 'reject', 'reject'])
    expect([c['t_8f2b']?.attn, c['t_8f2b']?.verdictTone]).toEqual(['false', 'pass'])
    const inc = must(c['t_8f2c'])
    // An inconclusive verdict tag is amber (`warn`).
    expect([inc.attn, inc.dot, inc.dotLabel, inc.verdictTone]).toEqual(['warn', 'inconclusive', 'Status: inconclusive', 'warn'])
    expect(c['t_imp']?.vendor).toBeNull()
    expect(c['t_w3']?.dot).toBe('running')
  })

  test('the inconclusive lane and the unresolved reject light the Active pill hot dot', () => {
    expect(sidebar().header).toEqual({ hot: 'true', dot: true })
  })
})

describe('card drawer panel rows', () => {
  test('a lane drawer lists Panel, Lane and Peers after Model', () => {
    const d = sidebar().drawer
    expect(d.order.slice(0, 4)).toEqual(['model', 'panel', 'lane', 'peers'])
    expect(d.labels.slice(0, 4)).toEqual(['Model', 'Panel', 'Lane', 'Peers'])
    expect(d.labels.slice(1, 4).every(l => l.length <= 7)).toBe(true)
    expect(d.fields['panel']).toBe('vp_9a4c1e reject')
    expect(d.panelTone).toBe('reject')
    expect(d.fields['lane']).toBe('gemini-3-pro lane 1/3')
    expect(d.fields['peers']).toBe('gpt-5.4 claude-opus-5-5')
    expect(d.peers).toEqual(['pass', 'inconclusive'])
    for (const f of ['panel', 'lane', 'vendor', 'peers']) expect(sidebar().nonPanelDrawer).not.toContain(f)
    expect(Object.keys(d.fields)).not.toContain('missing')
    expect(Object.keys(d.fields)).not.toContain('vendor')
  })
})

describe('sidebar surfaces missing expected lanes', () => {
  test('the strip, callout and drawer name the missing lanes; a clean pass has no callout', () => {
    const s = sidebar()
    const miss = must(s.miss, 'missing-lanes strip')
    expect(miss.consensus).toBe('inconclusive')
    expect(miss.tag).toEqual({ tone: 'warn', text: 'Inconclusive' })
    expect(miss.summary).toBe('Missing lanes · 2 of 4 lanes decided')
    expect(miss.label).toBe('Verification panel: inconclusive, 2 of 4 lanes, expected lanes missing')
    const init = must(miss.init)
    expect([init.compact, init.open]).toEqual(['false', 'true'])
    expect(init.bar).not.toContain('t_m2')
    const co = must(miss.callout)
    expect([co.tone, co.kind, co.role]).toEqual(['warn', 'missing', 'note'])
    expect(co.text).toBe('Missing 2 expected lane(s) missing: t_m2, t_m3')
    expect(co.title).toBe('2 expected lane(s) missing: t_m2, t_m3; the panel cannot pass without every lane')
    expect(s.missDrawer['panel']).toBe('vp_5e0d12 inconclusive')
    expect(s.missDrawer['missing']).toBe('2 expected lane(s) missing: t_m2, t_m3')
    expect(must(s.rec).callout).toBeNull()
    expect(must(s.rec).summary).toBe('Pass · 4 of 4 lanes agree')
  })
})
