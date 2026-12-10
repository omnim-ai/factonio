// The /v2 Insights tab (views/insights): capability gate, the Model routing strip from GET /v2/policy, the
// 7 days · 30 days · All time range and repo select in the route, the five tiles showing value / previous /
// delta exactly as served (never from buckets), per-bucket sparklines, the data table toggle and the
// phase-durations table. No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult, RecordedQuery } from './harness'
import { byAttr, env, find, findAll, get, makeEvent, mountArea, must, normText } from './harness'
import type { InsightsBucket, InsightsResponse, InsightsTile, PolicyResponse } from '../types/api.generated'

const { bucketCell, bucketSeries, seriesDomain, tileDelta, tileFraction, tileValue } = await import('../views/insights/tiles')

type Opts = UseQueryOptions<unknown>

const DAY = 86_400_000
const T0 = Date.UTC(2026, 11, 1)

const bucket = (i: number, o: Partial<InsightsBucket> = {}): InsightsBucket => ({
  start_ms: T0 + i * DAY, end_ms: T0 + (i + 1) * DAY, code_check: { pass: 3, total: 4 }, behavior_check: { pass: 1, total: 2 },
  escapes: { escaped: 1, verified: 10 }, retries: { retries: 1, units: 4 }, workstreams_started: i, ...o,
})

// The buckets deliberately disagree with the tiles: tile numbers must come from the tiles alone.
const BUCKETS = [bucket(0), bucket(1, { code_check: { pass: 0, total: 0 } }), bucket(2, { code_check: { pass: 4, total: 4 } })]
const tile = (key: string, label: string, value: number | null, previous: number | null, delta: number | null, numerator = 7, denominator = 9): InsightsTile =>
  ({ key, label, value, previous, delta, numerator, denominator })
const TILES = [
  tile('code_check_pass_rate', 'Code Check pass rate', 0.88, 0.8, 0.08, 22, 25),
  tile('behavior_check_pass_rate', 'Behavior Check pass rate', 0.8, 0.85, -0.05000000000000004, 20, 25),
  tile('escape_rate', 'Escape rate', null, 0.05, null, 0, 0),
  tile('avg_retries', 'Avg retries per unit', 0.28, 0.28, 0, 7, 25),
  tile('workstreams_count', 'Workstreams started', 18, 15, 3, 18, 1),
]
const INSIGHTS: InsightsResponse = {
  range: '30d', repo: null, generated_ms: T0, buckets: BUCKETS, tiles: TILES,
  phase_durations: [
    { phase: 'build', label: 'Build', median_seconds: 1800, p90_seconds: 5400, count: 12 },
    { phase: 'verify-code', label: 'Code Check', median_seconds: null, p90_seconds: null, count: 0 },
  ],
}
const field = (effective: string | null, source = 'global') => ({ value: null, inherited: effective, effective, source })
const POLICY = {
  defaults: { default_rigor: field('high') }, phase_models: {}, precedence: [], watchdog: {}, doctor: {},
  verify_panel: { source: 'global', valid: false, warning: 'rigor=high needs two vendors.', advisories: [], members: [] },
} as unknown as PolicyResponse

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_events', 'v2_insights', 'v2_policy', 'v2_repos']

function v2Env(caps = CAPS, insights: QueryResult = ok(INSIGHTS), policy: QueryResult = ok(POLICY)): void {
  const answers: Record<string, () => QueryResult> = {
    status: () => ok({ capabilities: caps, attention: null }), insights: () => insights, policy: () => policy,
    repos: () => ok({ defaults: {}, repos: [{ slug: 'omnim-ai-factonio' }, { slug: 'acme-api' }] }),
  }
  env.queryData = { v2: (o: Opts) => answers[String(o.queryKey[2])]?.() ?? LOADING }
}

function withLocation<T>(hash: string, fn: () => T): T {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { value: { hash, search: '' }, configurable: true, writable: true })
  try {
    return fn()
  } finally {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'location')
    else Object.defineProperty(globalThis, 'location', prev)
  }
}

interface Page extends Mounted { at: () => unknown }

function mountInsights(query = ''): Page {
  const m = mountArea('page')
  return { ...m, at: () => withLocation(`#/factonio?tab=insights${query}`, () => { m.render(); return m.render() }) }
}

const lastInsights = (): RecordedQuery => must(env.queries.filter(q => q.key[1] === 'v2' && q.key[2] === 'insights').at(-1), 'insights query')
async function requestOf(m: Mounted, q: RecordedQuery): Promise<string> {
  m.rests.length = 0
  await q.fn?.({} as never)
  return must(m.rests.find(r => !r.path.startsWith('/v2/events')), 'request').path
}
const click = (n: HostNode) => (n.props['onClick'] as (e: unknown) => unknown)(makeEvent())
const tileNode = (tree: unknown, key: string): HostNode => get(tree, n => n.type === 'article' && n.props['data-key'] === key, key)
const fieldText = (n: HostNode, f: string) => normText(get(n, byAttr('data-field', f), f))
const rangeSeg = (tree: unknown) => get(tree, byAttr('aria-label', 'Range'))

beforeEach(() => { env.navigations.length = 0 })
afterEach(() => { env.queryData = {} })

describe('insights tile presentation (pure)', () => {
  test('served values: rates as %, avg_retries as retries per unit, counts as integers, null as —', () => {
    expect(['code_check_pass_rate', 'escape_rate'].map(k => tileValue(k, 0.875))).toEqual(['88%', '88%'])
    expect([tileValue('avg_retries', 0.28), tileValue('workstreams_count', 18), tileValue('mystery', 1.234), tileValue('escape_rate', null), tileValue('avg_retries', Number.NaN)])
      .toEqual(['0.28 retries per unit', '18', '1.23', '—', '—'])
    expect([tileDelta('code_check_pass_rate', 0.08), tileDelta('behavior_check_pass_rate', -0.05000000000000004), tileDelta('avg_retries', 0), tileDelta('workstreams_count', 3), tileDelta('escape_rate', null)])
      .toEqual(['+8 pts', '−5 pts', '±0.00', '+3', '—'])
    expect([tileFraction(TILES[0] as InsightsTile), tileFraction(TILES[3] as InsightsTile), tileFraction(TILES[4] as InsightsTile)]).toEqual(['22 of 25', '7 retries over 25 units', null])
  })

  test('each sparkline point reads only its own bucket; unknown keys have no series', () => {
    expect(bucketSeries('code_check_pass_rate', BUCKETS)).toEqual([0.75, null, 1])
    expect(bucketSeries('escape_rate', BUCKETS)).toEqual([0.1, 0.1, 0.1])
    expect(bucketSeries('avg_retries', BUCKETS)).toEqual([0.25, 0.25, 0.25])
    expect(bucketSeries('workstreams_count', BUCKETS)).toEqual([0, 1, 2])
    expect(bucketSeries('behavior_check_pass_rate', [bucket(0, { behavior_check: { pass: 0, total: 0 } })])).toEqual([null])
    expect(bucketSeries('mystery', BUCKETS)).toBeNull()
    expect([seriesDomain('escape_rate', [0.02, null, 0.04]), seriesDomain('code_check_pass_rate', [0.75, null, 1]), seriesDomain('behavior_check_pass_rate', [0.96, 0.99])])
      .toEqual([[0, 0.1], [0.7, 1], [0.9, 1]])
    expect([seriesDomain('escape_rate', [null]), seriesDomain('code_check_pass_rate', [0.4, 0.55]), seriesDomain('workstreams_count', [0, 7, null]), seriesDomain('avg_retries', [0.25])])
      .toEqual([[0, 0.1], [0, 0.6], [0, 7], [0, 1]])
    expect(bucketCell({ key: 'code_check_pass_rate' }, BUCKETS[1] as InsightsBucket)).toBe('—')
  })
})

describe('Insights surface', () => {
  test('an older backend without v2_insights shows the capability notice and never queries', () => {
    v2Env(['v2_events'])
    const tree = mountInsights().at()
    expect(normText(get(tree, byAttr('data-state', 'unsupported')))).toContain('Insights needs a newer Factonio backend.')
    expect(env.queries.some(q => q.key[2] === 'insights')).toBe(false)
  })

  test('tiles show value / previous / delta exactly as served, in served order, never from buckets', async () => {
    v2Env()
    const m = mountInsights()
    const tree = m.at()
    expect(findAll(tree, n => n.type === 'article').map(h => h.node.props['data-key'])).toEqual(TILES.map(t => t.key))
    const read = (key: string) => { const t = tileNode(tree, key); return [fieldText(t, 'value'), fieldText(t, 'delta'), fieldText(t, 'previous')] }
    expect(read('code_check_pass_rate')).toEqual(['88%', '+8 pts', 'vs 80% the previous 30 days'])
    expect(read('behavior_check_pass_rate')).toEqual(['80%', '−5 pts', 'vs 85% the previous 30 days'])
    expect(read('escape_rate')).toEqual(['—', '—', 'vs 5% the previous 30 days'])
    expect(read('avg_retries')).toEqual(['0.28 retries per unit', '±0.00', 'vs 0.28 retries per unit the previous 30 days'])
    expect(read('workstreams_count')).toEqual(['18', '+3', 'vs 15 the previous 30 days'])
    expect(normText(tileNode(tree, 'code_check_pass_rate'))).toContain('22 of 25')
    expect(await requestOf(m, lastInsights())).toBe('/v2/insights?range=30d')
  })

  test('per-tile sparklines plot one point per bucket and break at a bucket without data', () => {
    v2Env()
    const tree = mountInsights().at()
    const svg = get(tileNode(tree, 'code_check_pass_rate'), n => n.type === 'svg')
    expect([svg.props['role'], svg.props['data-points']]).toEqual(['img', 3])
    const d = String(get(svg, n => n.type === 'path').props['d'])
    expect(d.match(/M/g)?.length).toBe(2)
    expect(find(svg, n => n.type === 'circle')).not.toBeNull()
  })

  test('range 7 days · 30 days · All time (no 90d) and the repo select write the route and refetch', async () => {
    v2Env()
    const m = mountInsights()
    let tree = m.at()
    expect(findAll(rangeSeg(tree), n => n.type === 'button').map(h => [h.node.props['data-value'], normText(h.node), h.node.props['aria-pressed']]))
      .toEqual([['7d', '7 days', 'false'], ['30d', '30 days', 'true'], ['all', 'All time', 'false']])
    click(get(rangeSeg(tree), byAttr('data-value', '7d')))
    tree = m.at()
    const repo = get(tree, byAttr('name', 'repo'))
    expect(findAll(repo, n => n.type === 'option').map(h => h.node.props['value'])).toEqual(['', 'omnim-ai-factonio', 'acme-api'])
    ;(repo.props['onChange'] as (e: unknown) => void)({ target: { value: 'acme-api' } })
    tree = m.at()
    expect(env.navigations).toEqual(['/factonio?tab=insights&range=7d', '/factonio?tab=insights&repo=acme-api&range=7d'])
    expect(normText(get(tree, byAttr('id', 'fc2-ins-scope-h')))).toBe('Last 7 days · acme-api')
    expect(await requestOf(m, lastInsights())).toBe('/v2/insights?range=7d&repo=acme-api')
  })

  test('a deep link restores range and repo; an unknown range falls back to 30 days', async () => {
    v2Env()
    const m = mountInsights('&range=all&repo=omnim-ai-factonio')
    const tree = m.at()
    expect(normText(get(tree, byAttr('id', 'fc2-ins-scope-h')))).toBe('All time · omnim-ai-factonio')
    expect(await requestOf(m, lastInsights())).toBe('/v2/insights?range=all&repo=omnim-ai-factonio')
    const bad = mountInsights('&range=90d')
    bad.at()
    expect(await requestOf(bad, lastInsights())).toBe('/v2/insights?range=30d')
  })

  test('the data table toggle shows the buckets as an accessible table; phase durations from phase_durations', () => {
    v2Env()
    const m = mountInsights()
    let tree = m.at()
    const toggle = get(tree, byAttr('data-action', 'toggle-table'))
    expect([toggle.props['aria-expanded'], normText(toggle), find(tree, byAttr('data-table', 'buckets'))]).toEqual(['false', 'Show the data table', null])
    click(toggle)
    tree = m.at()
    const table = get(tree, byAttr('data-table', 'buckets'))
    expect(findAll(get(table, n => n.type === 'thead'), n => n.type === 'th').map(h => normText(h.node))).toEqual(['Period', ...TILES.map(t => t.label)])
    const rows = findAll(get(table, n => n.type === 'tbody'), n => n.type === 'tr').map(h => findAll(h.node, n => n.type === 'td').map(c => normText(c.node)))
    expect(rows).toEqual([
      ['75%', '50%', '10%', '0.25 retries per unit', '0'],
      ['—', '50%', '10%', '0.25 retries per unit', '1'],
      ['100%', '50%', '10%', '0.25 retries per unit', '2'],
    ])
    expect(normText(get(tree, byAttr('data-action', 'toggle-table')))).toBe('Hide the data table')
    const phases = get(tree, byAttr('data-table', 'phases'))
    expect(findAll(get(phases, n => n.type === 'tbody'), n => n.type === 'tr').map(h => normText(h.node))).toEqual(['Build 30m 0s 1h 30m 12', 'Code Check — — 0'])
  })

  test('Model routing: effective rigor, panel validity and its warning; it links to Factory policy', () => {
    v2Env()
    const tree = mountInsights().at()
    const strip = get(tree, byAttr('aria-labelledby', 'fc2-ins-routing-h'))
    expect(normText(strip)).toContain('Rigor high (from global)')
    expect(normText(get(strip, byAttr('data-field', 'verify_panel')))).toBe('Verification Panel Not valid')
    expect(normText(get(strip, byAttr('role', 'status')))).toBe('rigor=high needs two vendors.')
    click(get(strip, byAttr('data-action', 'open-policy')))
    expect(env.navigations).toEqual(['/factonio?tab=repos&section=policy'])
    v2Env(CAPS, ok(INSIGHTS), ok({ ...POLICY, defaults: { default_rigor: field(null, 'invalid') }, verify_panel: { ...POLICY.verify_panel, valid: true, warning: null } }))
    const valid = get(mountInsights().at(), byAttr('aria-labelledby', 'fc2-ins-routing-h'))
    expect([normText(get(valid, byAttr('data-field', 'default_rigor'))), normText(get(valid, byAttr('data-field', 'verify_panel')))]).toEqual(['Rigor — (invalid value)', 'Verification Panel Valid'])
    v2Env(['v2_insights'])
    expect(find(mountInsights().at(), byAttr('aria-labelledby', 'fc2-ins-routing-h'))).toBeNull()
  })

  test('loading, error (V2 message), empty and a paused refresh over cached tiles', () => {
    v2Env(CAPS, LOADING)
    expect(find(mountInsights().at(), n => n.props['data-state'] === 'loading' && n.props['aria-busy'] === 'true')).not.toBeNull()
    v2Env(CAPS, { data: undefined, isError: true, error: new Error('422: {"detail":{"code":"invalid_request","message":"range must be one of 7d, 30d, all."}}') } as QueryResult)
    expect(findAll(mountInsights().at(), byAttr('data-state', 'error')).map(h => normText(h.node))).toContain('range must be one of 7d, 30d, all.')
    v2Env(CAPS, ok({ ...INSIGHTS, tiles: [] }))
    expect(normText(get(mountInsights().at(), byAttr('data-state', 'empty')))).toBe('No factory activity in this range yet.')
    v2Env(CAPS, { data: INSIGHTS, isError: true, error: new Error('network') } as QueryResult)
    const stale = mountInsights().at()
    expect([findAll(stale, n => n.type === 'article').length, find(stale, n => normText(n) === 'Live updates paused · retrying' && n.props['role'] === 'status') !== null]).toEqual([5, true])
  })
})
