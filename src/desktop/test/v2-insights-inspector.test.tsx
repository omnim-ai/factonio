// Insights inline comparison (`GET /v2/insights/detail`, `v2_insights_detail`): selecting a point by pointer, keyboard
// or table opens that metric's served comparison under its row, every contributor page by served cursor, one contributor
// in place, Close / Escape with focus restored, stale snapshots, late replies, errors and the plots-only fallback.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult, RecordedQuery } from './harness'
import { byAttr, env, find, findAll, get, hasCls, keydown, makeEvent, mountArea, must, normText, setLocation } from './harness'
import type {
  InsightsBucket, InsightsContributorResponse, InsightsDetailContributor, InsightsDetailResponse, InsightsPerformanceResponse, InsightsPerformanceSeries,
} from '../types/api.generated'

const detail = await import('../views/insights/detail')

const DAY = 86_400_000
const T0 = Date.UTC(2026, 11, 1)
const bucket = (start: number): InsightsBucket => ({
  start_ms: start, end_ms: start + DAY, code_check: { pass: 1, total: 1 }, behavior_check: { pass: 1, total: 1 },
  escapes: { escaped: 0, verified: 1 }, retries: { retries: 0, units: 1 }, workstreams_started: 1,
})
const DAILY = [0, 1, 2, 3, 4].map(i => bucket(T0 + i * DAY))
const series = (metric: string, unit: InsightsPerformanceSeries['unit'], values: number[]): InsightsPerformanceSeries => ({
  metric, unit, state: 'ok', count: 12, median: values[2] ?? null, p90: null, previous_median: null, change_pct: null,
  points: values.map((v, i) => ({ start_ms: (DAILY[i] as InsightsBucket).start_ms, end_ms: (DAILY[i] as InsightsBucket).end_ms, state: 'ok', count: 3, median: v, p90: v * 2 })),
})
const summary = (snapshot: string): InsightsPerformanceResponse => ({
  range: '30d', repo: null, generated_ms: T0 + 4 * DAY + 1, buckets: DAILY,
  tiles: [{ key: 'workstreams_count', label: 'Workstreams started', value: 5, previous: 4, delta: 1, numerator: 5, denominator: 1 }],
  phase_durations: [],
  performance: { snapshot, phase: null, route: null, phases: ['build'], routes: ['anthropic'], series: [
    series('call_seconds', 'seconds', [2, 3, 6, 8, 10]), series('output_tokens_per_call', 'tokens', [120, 240, 360, 480, 600]),
    series('mechanical_seconds', 'seconds', [200, 210, 260, 205, 190]),
  ] },
})

const worker = (key: string, card: string | null, value: number): InsightsDetailContributor =>
  ({ key, card_id: card, ended_ms: DAILY[2]!.start_ms + 3_600_000, value, phase: 'build', route: 'anthropic', model: 'claude-x' })
const FIRST = Array.from({ length: 20 }, (_, i) => worker(`k${String(i).padStart(2, '0')}`, i === 1 ? null : `t_${i}`, 600 - i * 10))
const page = (contributors: InsightsDetailContributor[], next: string | null, metric = 'output_tokens_per_call'): InsightsDetailResponse => ({
  snapshot: 'p1.a', metric, start_ms: DAILY[2]!.start_ms, end_ms: DAILY[2]!.end_ms, count: 21, median: 360, p90: 600, next_cursor: next,
  groups: [
    { by: 'phase', label: 'build', count: 21, median: 360, p90: 600, kind: null, optional: null },
    { by: 'route_model', label: 'anthropic · claude-x', count: 15, median: 420, p90: 600, kind: null, optional: null },
    { by: 'route_model', label: 'vertex · gemini', count: 6, median: 200, p90: 260, kind: null, optional: null },
  ],
  contributors,
})
const PAGE1 = page(FIRST, 'c1')
const PAGE2 = page([worker('k20', 't_20', 120)], null)
const contributor = (c: InsightsDetailContributor, o: Partial<InsightsContributorResponse> = {}): InsightsContributorResponse => ({
  snapshot: 'p1.a', metric: 'output_tokens_per_call', start_ms: DAILY[2]!.start_ms, contributor: c,
  statistics: { run_seconds: 300, call_seconds: 10, output_tokens_per_call: c.value, calls_per_run: 3, mystery: 1 },
  call_state: 'ok', tokens_per_second: 60, hooks: [],
  distributions: [{ metric: 'call_seconds', count: 3, median: 10, p90: 12, max: 12 }, { metric: 'output_tokens', count: 3, median: 600, p90: 700, max: 700 }], ...o,
})
const RECEIPTS: InsightsDetailResponse = {
  snapshot: 'p1.a', metric: 'mechanical_seconds', start_ms: DAILY[2]!.start_ms, end_ms: DAILY[2]!.end_ms, count: 2, median: 260, p90: 270, next_cursor: null,
  groups: [
    { by: 'hook', label: 'property-tests', count: 2, median: 140, p90: 150, kind: 'property_test', optional: false },
    { by: 'hook', label: 'fast-path-formal', count: 2, median: 6, p90: 6.5, kind: 'formal_spec', optional: true },
  ],
  contributors: [{ key: 'r1', card_id: null, ended_ms: DAILY[2]!.start_ms + 7_200_000, value: 270, phase: null, route: null, model: null }],
}

type Opts = UseQueryOptions<unknown>
type Q = Record<string, unknown>
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const fail = (status: number, code: string, message: string, data?: unknown): QueryResult =>
  ({ data, isError: true, error: { status, body: { detail: { code, message } } }, refetch: () => Promise.resolve() })
const CAPS = ['v2_events', 'v2_insights', 'v2_insights_performance', 'v2_insights_detail']

let refetches = 0
function v2Env(answer: (q: Q) => QueryResult, opts: { caps?: string[]; summary?: () => QueryResult } = {}): void {
  refetches = 0
  const answers: Record<string, (o: Opts) => QueryResult> = {
    status: () => ok({ capabilities: opts.caps ?? CAPS, attention: null }),
    insights: () => ({ ...(opts.summary?.() ?? ok(summary('p1.a'))), refetch: () => { refetches++; return Promise.resolve() } }),
    'insights-detail': o => answer(o.queryKey[3] as Q),
  }
  env.queryData = { v2: (o: Opts) => answers[String(o.queryKey[2])]?.(o) ?? LOADING }
}
/** The usual answers: the two pages of the selected bucket, each contributor, and the Verification receipts. */
const served = (q: Q): QueryResult => {
  if (q['metric'] === 'mechanical_seconds') return ok(q['key'] === 'r1' ? contributor(RECEIPTS.contributors[0]!, { metric: 'mechanical_seconds', call_state: null, tokens_per_second: null, distributions: [], statistics: { mechanical_seconds: 270, formal_seconds: 6 }, hooks: [
    { name: 'property-tests', kind: 'property_test', optional: false, seconds: 150 }, { name: 'fast-path-formal', kind: 'formal_spec', optional: true, seconds: 6 }] }) : RECEIPTS)
  if (typeof q['key'] === 'string' && q['key'] !== '') return ok(contributor(must([...FIRST, ...PAGE2.contributors].find(c => c.key === q['key'])), q['key'] === 'k01' ? { call_state: 'expired', tokens_per_second: null, distributions: [] } : {}))
  return ok(q['cursor'] === 'c1' ? PAGE2 : PAGE1)
}

function mount(): Mounted & { at: () => unknown } {
  const m = mountArea('page')
  setLocation('#/factonio?tab=insights')
  return { ...m, at: () => { m.render(); return m.render() } }
}
const detailQueries = (): RecordedQuery[] => env.queries.filter(q => q.key[2] === 'insights-detail' && q.enabled)
/** The detail request parameter `name` of each enabled detail read. */
const sent = (name: string) => detailQueries().map(q => (q.key[3] as Q)[name])
const click = (n: HostNode) => (n.props['onClick'] as (e: unknown) => unknown)(makeEvent())
const row = (tree: unknown, metric: string) => get(tree, n => n.type === 'article' && n.props['data-metric'] === metric, metric)
const hit = (tree: unknown, metric: string, i: number) => must(findAll(row(tree, metric), hasCls('fc2-ins-hit'))[i]).node
const panel = (tree: unknown) => get(tree, hasCls('fc2-ins-detail'), 'comparison')
const act = (tree: unknown, action: string) => get(tree, byAttr('data-action', action), action)
const crow = (tree: unknown, key: string) => get(tree, n => hasCls('fc2-ins-crow')(n) && n.props['data-key'] === key, key)
const kv = (n: unknown) => {
  const dds = findAll(n, x => x.type === 'dd').map(h => normText(h.node))
  return findAll(n, x => x.type === 'dt').map((h, i) => `${normText(h.node)}: ${dds[i] ?? ''}`)
}

afterEach(() => { env.queryData = {} })

describe('inline comparison presentation (served values only)', () => {
  test('breakdowns keep served order per kind; labels, contributors, call states, distributions and pages read as served', () => {
    expect(detail.breakdowns([...PAGE1.groups, ...RECEIPTS.groups]).map(b => [b.title, b.rows.map(r => r.label)]))
      .toEqual([['Phase', ['build']], ['Route · Model', ['anthropic · claude-x', 'vertex · gemini']], ['Check', ['property-tests', 'fast-path-formal']]])
    expect(RECEIPTS.groups.map(detail.groupLabel)).toEqual(['property-tests · property_test', 'fast-path-formal · formal_spec, optional'])
    expect([detail.contributorName({ card_id: 't_1' }, 'workers'), detail.contributorName({ card_id: null }, 'workers'), detail.contributorName({ card_id: null }, 'checks')])
      .toEqual(['t_1', 'Unlinked run', 'Unlinked receipt'])
    expect([detail.unlinkedNote({ card_id: 't_1' }, 'checks'), detail.callStateNote('ok'), detail.callStateNote(null)]).toEqual([null, null, null])
    expect(detail.callStateNote('expired')).toContain('retention period')
    expect(detail.distributionRow({ metric: 'call_seconds', count: 3, median: 2, p90: 4.25, max: 6 })).toEqual(['Each call’s duration', 'median 2s · P90 4.3s · max 6s · 3 calls'])
    expect(detail.distributionRow({ metric: 'output_tokens', count: 0, median: null, p90: null, max: null })).toEqual(['Each call’s output', 'No complete series'])
    expect(detail.distributionRow({ metric: 'other' as 'call_seconds', count: 1, median: 1, p90: 1, max: 1 })).toBeNull()
    expect([detail.throughputText(60), detail.throughputText(null)]).toEqual(['60 output tokens per measured second', 'Not measured: needs complete output and duration pairs with measured time.'])
    expect([detail.pageText(0, 20, 21), detail.pageText(20, 1, 21), detail.pageText(0, 0, 0)]).toEqual(['Contributing Cards 1–20 of 21', 'Contributing Cards 21–21 of 21', 'No contributing Cards'])
    expect([detail.endedText(T0 + 3_660_000), detail.workerText({ phase: null, route: null, model: null })]).toEqual(['2026-12-01 01:01 UTC', null])
    expect([detail.isDetailPage(PAGE1), detail.isDetailPage({}), detail.isContributor(contributor(worker('a', null, 1))), detail.isContributor(PAGE1)]).toEqual([true, false, true, false])
  })
})

describe('Insights inline comparison', () => {
  test('no detail read until a point is selected; a pointer selection marks every row and opens only that metric’s served comparison', async () => {
    v2Env(served)
    const m = mount()
    let tree = m.at()
    expect(detailQueries()).toEqual([])
    click(hit(tree, 'output_tokens_per_call', 2))
    tree = m.at()
    expect(findAll(tree, hasCls('fc2-ins-selband')).length).toBe(3)
    const workers = get(tree, n => n.props['data-section'] === 'workers')
    expect(findAll(workers, n => n.type === 'article' || hasCls('fc2-ins-detail')(n)).map(h => String(h.node.props['data-metric'])))
      .toEqual(['call_seconds', 'output_tokens_per_call', 'output_tokens_per_call'])
    expect(detailQueries().map(q => q.key[3])).toEqual([{ range: '30d', repo: '', phase: '', route: '', snapshot: 'p1.a', metric: 'output_tokens_per_call', start_ms: DAILY[2]!.start_ms }])
    m.rests.length = 0
    await must(detailQueries()[0]).fn?.({} as never)
    expect(m.rests.map(r => r.path)).toEqual([`/v2/insights/detail?range=30d&snapshot=p1.a&metric=output_tokens_per_call&start_ms=${DAILY[2]!.start_ms}`])
    const p = panel(tree)
    expect(normText(get(p, hasCls('fc2-ins-dhead')))).toBe('2026-12-03 · Output tokens per call View hourly Close')
    expect(normText(get(p, byAttr('data-field', 'detail-summary')))).toBe('21 runs · median 360 tokens · P90 600 tokens')
    expect(findAll(p, hasCls('fc2-ins-groups')).map(h => normText(h.node)))
      .toEqual(['Phase Runs Median P90 build 21 360 tokens 600 tokens', 'Route · Model Runs Median P90 anthropic · claude-x 15 420 tokens 600 tokens vertex · gemini 6 200 tokens 260 tokens'])
    expect(normText(get(p, byAttr('data-field', 'page')))).toBe('Contributing Cards 1–20 of 21 · highest first')
    expect(normText(get(crow(p, 'k00'), n => n.type === 'button'))).toBe('t_0 600 tokens')
    expect(normText(get(crow(p, 'k01'), n => n.type === 'button'))).toBe('Unlinked run 590 tokens')
  })

  test('every contributor page is reachable by served cursor; Previous returns without refetching through other pages', () => {
    v2Env(served)
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(act(m.at(), 'detail-next'))
    let tree = m.at()
    expect(detailQueries().map(q => q.key[3])).toEqual([{ range: '30d', repo: '', phase: '', route: '', snapshot: 'p1.a', metric: 'output_tokens_per_call', start_ms: DAILY[2]!.start_ms, cursor: 'c1' }])
    expect([normText(get(tree, byAttr('data-field', 'page'))), find(tree, byAttr('data-action', 'detail-next')), findAll(tree, hasCls('fc2-ins-crow')).length]).toEqual(['Contributing Cards 21–21 of 21 · highest first', null, 1])
    // Statistics and breakdowns are the served bucket totals on every page, never summed from pages.
    expect(normText(get(tree, byAttr('data-field', 'detail-summary')))).toBe('21 runs · median 360 tokens · P90 600 tokens')
    click(act(tree, 'detail-prev'))
    tree = m.at()
    expect([normText(get(tree, byAttr('data-field', 'page'))), find(tree, byAttr('data-action', 'detail-prev')), sent('cursor')]).toEqual(['Contributing Cards 1–20 of 21 · highest first', null, [undefined]])
  })

  test('output per call rising at steady throughput: both contributors open in place with their call distributions and 60 tokens per measured second', () => {
    v2Env(served)
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(get(crow(m.at(), 'k00'), n => n.type === 'button'))
    let tree = m.at()
    expect(get(crow(tree, 'k00'), n => n.type === 'button').props['aria-expanded']).toBe('true')
    expect(sent('key').filter(Boolean)).toEqual(['k00'])
    expect(kv(crow(tree, 'k00'))).toEqual([
      'Worker: build · anthropic · claude-x', 'Run duration: 5m 0s', 'Model call duration: 10s', 'Output tokens per call: 600 tokens', 'Calls per run: 3 calls',
      'Each call’s duration: median 10s · P90 12s · max 12s · 3 calls', 'Each call’s output: median 600 tokens · P90 700 tokens · max 700 tokens · 3 calls',
      'Throughput: 60 output tokens per measured second',
    ])
    click(get(crow(tree, 'k19'), n => n.type === 'button'))
    tree = m.at()
    expect([get(crow(tree, 'k00'), n => n.type === 'button').props['aria-expanded'], kv(crow(tree, 'k19')).at(-1)]).toEqual(['false', 'Throughput: 60 output tokens per measured second'])
  })

  test('an unlinked run with expired calls explains both; its summary values stay', () => {
    v2Env(served)
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(get(crow(m.at(), 'k01'), n => n.type === 'button'))
    const c = crow(m.at(), 'k01')
    expect(normText(get(c, byAttr('data-field', 'unlinked')))).toBe('No exact Card is evidenced for this run, so it is counted here without a Card link.')
    expect(normText(get(c, byAttr('data-field', 'call-state')))).toBe('Call details passed the retention period and were removed; the run values above remain.')
    expect(kv(c)).toContain('Run duration: 5m 0s')
    expect(kv(c).at(-1)).toBe('Throughput: Not measured: needs complete output and duration pairs with measured time.')
  })

  test('one slow hook among stable checks: the hook breakdown and an unlinked receipt show each named check time, never a combined Formal total', () => {
    v2Env(served)
    const m = mount()
    click(hit(m.at(), 'mechanical_seconds', 2))
    const p = panel(m.at())
    expect(normText(get(p, hasCls('fc2-ins-groups')))).toBe('Check Receipts Median P90 property-tests · property_test 2 2m 20s 2m 30s fast-path-formal · formal_spec, optional 2 6s 6.5s')
    click(get(crow(p, 'r1'), n => n.type === 'button'))
    const c = crow(m.at(), 'r1')
    expect(normText(get(c, byAttr('data-field', 'unlinked')))).toBe('This receipt is not tied to one exact Card, so it is counted here without a Card link.')
    expect(normText(get(c, byAttr('data-table', 'hooks')))).toBe('Check Kind Required Time property-tests property_test Required 2m 30s fast-path-formal formal_spec Optional 6s')
    expect([kv(c), find(c, byAttr('data-field', 'call-state'))]).toEqual([['Mechanical wall time: 4m 30s', 'Formal hook time · sum: 6s'], null])
  })

  test('keyboard: arrows select and open; Escape closes and focuses the plot; a table median opens it, focuses its heading, and Close focuses that cell', () => {
    v2Env(served)
    const m = mount()
    const slider = () => get(row(m.at(), 'call_seconds'), n => n.type === 'svg')
    expect(keydown(slider(), 'End').prevented).toBe(true)
    expect(panel(m.at()).props['data-metric']).toBe('call_seconds')
    expect(keydown(slider(), 'ArrowLeft').prevented).toBe(true)
    expect(normText(get(panel(m.at()), n => n.type === 'h5'))).toBe('2026-12-04 · Model call duration')
    expect(keydown(slider(), 'Escape').prevented).toBe(true)
    let tree = m.at()
    expect([find(tree, hasCls('fc2-ins-detail')), find(tree, hasCls('fc2-ins-selband')), m.focusLog.at(-1)]).toEqual([null, null, 'Model call duration per period'])
    click(act(tree, 'toggle-perf-table'))
    click(get(m.at(), byAttr('aria-label', 'Compare Mechanical wall time, 2026-12-02')))
    tree = m.at()
    expect([panel(tree).props['data-metric'], m.focusLog.at(-1)]).toEqual(['mechanical_seconds', 'fc2-ins-detail-mechanical_seconds'])
    keydown(panel(tree), 'Escape')
    m.at()
    expect(m.focusLog.at(-1)).toBe('Compare Mechanical wall time, 2026-12-02')
    click(get(m.at(), byAttr('aria-label', 'Compare Output tokens per call, 2026-12-05')))
    click(act(m.at(), 'clear-selection'))
    m.at()
    expect(m.focusLog.at(-1)).toBe('Compare Output tokens per call, 2026-12-05')
    // Focus returns once: hiding and showing the table again never moves focus to that cell.
    const focuses = m.focusLog.length
    click(act(m.at(), 'toggle-perf-table'))
    click(act(m.at(), 'toggle-perf-table'))
    m.at()
    expect(m.focusLog.length).toBe(focuses)
  })

  test('a stale snapshot abandons its pages and contributor, offers one summary refresh, and the new snapshot restarts at page one', () => {
    let snapshot = 'p1.a'
    v2Env(q => (q['snapshot'] === 'p1.a' && (q['cursor'] === 'c1' || q['key'] === 'k20') ? fail(409, 'stale_snapshot', 'The selection changed; refresh.', PAGE2) : served(q)),
      { summary: () => ok(summary(snapshot)) })
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(act(m.at(), 'detail-next'))
    let tree = m.at()
    expect([findAll(tree, hasCls('fc2-ins-crow')).length, find(tree, byAttr('data-field', 'detail-summary')), get(tree, byAttr('data-state', 'stale')).props['role']]).toEqual([0, null, 'status'])
    click(act(tree, 'detail-refresh'))
    tree = m.at()
    expect([refetches, detailQueries()]).toEqual([1, []])
    snapshot = 'p1.b'
    tree = m.at()
    expect(detailQueries().map(q => [(q.key[3] as Q)['snapshot'], (q.key[3] as Q)['cursor']])).toEqual([['p1.b', undefined]])
    expect([normText(get(tree, byAttr('data-field', 'page'))), refetches]).toEqual(['Contributing Cards 1–20 of 21 · highest first', 1])
  })

  for (const [mode, failed] of [['cursor', false], ['cursor', true], ['contributor', false], ['contributor', true], ['first page', true]] as const) {
    test(`after a ${mode} 409 the superseded snapshot stays quarantined until a new summary (${failed ? 'failed' : 'pending'} refresh)`, () => {
      let snapshot = 'p1.a'
      let summaryFailed = false
      v2Env(q => (q['snapshot'] === 'p1.a' && (mode === 'first page' || q['cursor'] === 'c1' || q['key'] === 'k00') ? fail(409, 'stale_snapshot', 'stale', PAGE1) : served(q)),
        { summary: () => (summaryFailed ? fail(503, 'store_unavailable', 'Summary refresh failed', summary(snapshot)) : ok(summary(snapshot))) })
      const m = mount()
      click(hit(m.at(), 'output_tokens_per_call', 2))
      if (mode === 'cursor') click(act(m.at(), 'detail-next'))
      if (mode === 'contributor') click(get(crow(m.at(), 'k00'), n => n.type === 'button'))
      click(act(m.at(), 'detail-refresh'))
      summaryFailed = failed
      const quarantined = () => {
        const tree = m.at()
        return [findAll(tree, hasCls('fc2-ins-crow')).length, find(tree, hasCls('fc2-ins-kept')), get(panel(tree), byAttr('data-state', 'stale')).props['role'], detailQueries()]
      }
      expect(quarantined()).toEqual([0, null, 'status', []])
      // Reopening the point or picking another one of the same snapshot reads and shows nothing of it either.
      click(act(m.at(), 'clear-selection'))
      click(hit(m.at(), 'output_tokens_per_call', 2))
      expect(quarantined()).toEqual([0, null, 'status', []])
      click(act(m.at(), 'detail-refresh'))
      expect([refetches, quarantined()]).toEqual([2, [0, null, 'status', []]])
      summaryFailed = false
      snapshot = 'p1.b'
      const tree = m.at()
      expect(detailQueries().map(q => [(q.key[3] as Q)['snapshot'], (q.key[3] as Q)['cursor'], (q.key[3] as Q)['key']])).toEqual([['p1.b', undefined, undefined]])
      expect([normText(get(tree, byAttr('data-field', 'page'))), find(tree, byAttr('data-state', 'stale')), refetches]).toEqual(['Contributing Cards 1–20 of 21 · highest first', null, 2])
    })
  }

  for (const mode of ['cursor', 'contributor'] as const) {
    for (const away of ['close and reopen', 'another point', 'another metric'] as const) {
      test(`a ${mode} 409 quarantines its snapshot at once, before any Refresh: ${away} shows and reads nothing of it`, () => {
        let snapshot = 'p1.a'
        v2Env(q => (q['snapshot'] === 'p1.a' && (q['cursor'] === 'c1' || q['key'] === 'k00') ? fail(409, 'stale_snapshot', 'stale') : served(q)),
          { summary: () => ok(summary(snapshot)) })
        const m = mount()
        click(hit(m.at(), 'output_tokens_per_call', 2))
        if (mode === 'cursor') click(act(m.at(), 'detail-next'))
        else click(get(crow(m.at(), 'k00'), n => n.type === 'button'))
        expect(get(m.at(), byAttr('data-state', 'stale')).props['role']).toBe('status')
        if (away === 'close and reopen') { click(act(m.at(), 'clear-selection')); click(hit(m.at(), 'output_tokens_per_call', 2)) }
        if (away === 'another point') click(hit(m.at(), 'output_tokens_per_call', 3))
        if (away === 'another metric') click(hit(m.at(), 'call_seconds', 2))
        let tree = m.at()
        expect([findAll(tree, hasCls('fc2-ins-crow')).length, get(panel(tree), byAttr('data-state', 'stale')).props['role'], detailQueries(), refetches]).toEqual([0, 'status', [], 0])
        click(act(tree, 'detail-refresh'))
        snapshot = 'p1.b'
        tree = m.at()
        expect([find(tree, byAttr('data-state', 'stale')), sent('snapshot'), refetches]).toEqual([null, ['p1.b'], 1])
      })
    }
  }

  for (const field of ['phase', 'route'] as const) {
    for (const mode of ['cursor', 'contributor', 'first page'] as const) {
      test(`a ${mode} 409 in scope A, then another in ${field} scope B: back in A its cached pages stay hidden, with no Refresh`, () => {
        let snapshot = 'p1.a'
        const stale = (q: Q) => (mode === 'cursor' ? q['cursor'] === 'c1' : mode === 'contributor' ? q['key'] === 'k00' : q['start_ms'] === DAILY[2]!.start_ms)
        v2Env(q => (stale(q) ? fail(409, 'stale_snapshot', 'stale') : served(q)), { summary: () => ok(summary(snapshot)) })
        const m = mount()
        const scope = (value: string, snap: string) => {
          snapshot = snap
          ;(get(m.at(), byAttr('name', field)).props['onChange'] as (e: unknown) => void)({ target: { value } })
        }
        const goStale = () => {
          click(hit(m.at(), 'output_tokens_per_call', 3)) // a successful first page, cached before the 409
          click(hit(m.at(), 'output_tokens_per_call', 2))
          if (mode === 'cursor') click(act(m.at(), 'detail-next'))
          if (mode === 'contributor') click(get(crow(m.at(), 'k00'), n => n.type === 'button'))
          expect(get(panel(m.at()), byAttr('data-state', 'stale')).props['role']).toBe('status')
        }
        goStale()
        // Any 409 drops every cached detail and refetches every summary before use.
        expect([m.client.removed, m.client.invalidated]).toEqual([['factonio/v2/insights-detail'], ['factonio/v2/insights']])
        scope(field === 'phase' ? 'build' : 'anthropic', 'p1.b')
        goStale()
        expect(m.client.removed.length).toBe(2)
        scope('', 'p1.a')
        click(hit(m.at(), 'output_tokens_per_call', 3))
        const tree = m.at()
        expect([findAll(tree, hasCls('fc2-ins-crow')).length, get(panel(tree), byAttr('data-state', 'stale')).props['role'], detailQueries(), refetches]).toEqual([0, 'status', [], 0])
      })
    }
  }

  test('late replies never replace a newer selection or scope: each read is keyed by scope, snapshot, metric and point', () => {
    v2Env(q => (q['start_ms'] === DAILY[3]!.start_ms ? LOADING : served(q)))
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(hit(m.at(), 'output_tokens_per_call', 3))
    let tree = m.at()
    expect([get(panel(tree), byAttr('data-state', 'loading')) !== null, find(tree, hasCls('fc2-ins-crow'))]).toEqual([true, null])
    expect(sent('start_ms')).toEqual([DAILY[3]!.start_ms])
    const phase = get(tree, byAttr('name', 'phase'))
    ;(phase.props['onChange'] as (e: unknown) => void)({ target: { value: 'build' } })
    tree = m.at()
    expect([find(tree, hasCls('fc2-ins-detail')), find(tree, hasCls('fc2-ins-selband')), detailQueries()]).toEqual([null, null, []])
  })

  test('loading, retryable errors, an empty point and a failed refresh over shown details are distinct', () => {
    let retried = 0
    const answers: Record<string, QueryResult> = {
      [DAILY[0]!.start_ms]: { ...fail(503, 'store_unavailable', 'The Insights store is temporarily unavailable; retry.'), refetch: () => { retried++; return Promise.resolve() } },
      [DAILY[1]!.start_ms]: ok({ ...PAGE1, count: 0, median: null, p90: null, groups: [], contributors: [], next_cursor: null }),
      [DAILY[2]!.start_ms]: fail(503, 'store_unavailable', 'Refresh failed', PAGE1),
      [DAILY[3]!.start_ms]: LOADING,
    }
    v2Env(q => must(answers[String(q['start_ms'])]))
    const m = mount()
    const open = (i: number) => { click(hit(m.at(), 'output_tokens_per_call', i)); return panel(m.at()) }
    const failed = open(0)
    expect([normText(get(failed, byAttr('data-state', 'error'))), get(failed, byAttr('data-state', 'error')).props['role']]).toEqual(['The Insights store is temporarily unavailable; retry. Retry', 'alert'])
    click(act(failed, 'detail-retry'))
    expect(retried).toBe(1)
    expect(normText(get(open(1), byAttr('data-field', 'detail-empty')))).toBe('No samples in this period.')
    const kept = open(2)
    expect([normText(get(kept, hasCls('fc2-ins-kept'))), findAll(kept, hasCls('fc2-ins-crow')).length]).toEqual(['Showing earlier details; refreshing them failed. Retry', 20])
    expect(normText(get(open(3), byAttr('data-state', 'loading')))).toBe('Loading this period…')
  })

  test('without v2_insights_detail the plots, selection and hourly view stay usable and no detail is read', () => {
    v2Env(served, { caps: CAPS.filter(c => c !== 'v2_insights_detail') })
    const m = mount()
    click(hit(m.at(), 'call_seconds', 1))
    const tree = m.at()
    expect([findAll(tree, hasCls('fc2-ins-selband')).length, normText(get(tree, byAttr('data-field', 'detail-unsupported'))), detailQueries()])
      .toEqual([3, 'Comparing the samples of a period needs a newer Factonio backend.', []])
    expect(find(tree, byAttr('data-action', 'view-hourly'))).not.toBeNull()
  })

  test('a failed summary narrowed by a worker filter offers to clear it, so a vanished choice is never retried forever', () => {
    let failing = false
    v2Env(served, { summary: () => (failing ? fail(422, 'invalid_request', 'phase is not one of the served choices.') : ok(summary('p1.a'))) })
    const m = mount()
    ;(get(m.at(), byAttr('name', 'phase')).props['onChange'] as (e: unknown) => void)({ target: { value: 'build' } })
    failing = true
    const tree = m.at()
    expect(normText(get(tree, byAttr('data-state', 'error')))).toBe('phase is not one of the served choices.')
    click(act(tree, 'clear-filters'))
    failing = false
    const back = m.at()
    expect([get(back, byAttr('name', 'phase')).props['value'], find(back, byAttr('data-action', 'clear-filters'))]).toEqual(['', null])
  })
})

describe('Insights inline comparison: guards, selection lifetime and left reads', () => {
  test('an answer with an element the view cannot read is rejected and shows an error, never a crash or endless loading', () => {
    const bad = (o: Q) => ({ ...PAGE1, ...o })
    const rejected = [bad({ groups: [null] }), bad({ contributors: [PAGE1.contributors[0], null] }), bad({ contributors: [{ ...worker('a', null, 1), key: 7 }] }),
      bad({ groups: [{ ...PAGE1.groups[0], median: '360' }] }), bad({ next_cursor: 1 })]
    expect([detail.isDetailPage(PAGE1), detail.isDetailPage(RECEIPTS), ...rejected.map(detail.isDetailPage)]).toEqual([true, true, false, false, false, false, false])
    const c = contributor(worker('a', null, 1))
    const badC = [{ ...c, hooks: [null] }, { ...c, distributions: [null] }, { ...c, distributions: [{ metric: 'call_seconds', count: 1 }] }, { ...c, contributor: null },
      { ...c, contributor: { ...c.contributor, ended_ms: '1' } }, { ...c, statistics: { run_seconds: 'slow' } }]
    expect([detail.isContributor(c), ...badC.map(detail.isContributor)]).toEqual([true, false, false, false, false, false, false])
    v2Env(q => (q['key'] === 'k00' ? ok(badC[0]) : q['start_ms'] === DAILY[3]!.start_ms ? ok(rejected[1]) : served(q)))
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 3))
    const failed = get(panel(m.at()), byAttr('data-state', 'error'))
    expect([failed.props['role'], find(failed, byAttr('data-action', 'detail-retry')) !== null, find(panel(m.at()), byAttr('data-state', 'loading'))]).toEqual(['alert', true, null])
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(get(crow(m.at(), 'k00'), n => n.type === 'button'))
    expect(get(crow(m.at(), 'k00'), byAttr('data-state', 'error')).props['role']).toBe('alert')
  })

  test('a scope change clears the selection: back in the earlier scope no comparison reopens', () => {
    v2Env(served)
    const m = mount()
    const phase = (value: string) => (get(m.at(), byAttr('name', 'phase')).props['onChange'] as (e: unknown) => void)({ target: { value } })
    click(hit(m.at(), 'output_tokens_per_call', 2))
    expect(panel(m.at()).props['data-metric']).toBe('output_tokens_per_call')
    phase('build')
    m.at()
    phase('')
    const tree = m.at()
    expect([find(tree, hasCls('fc2-ins-detail')), find(tree, hasCls('fc2-ins-selband')), detailQueries()]).toEqual([null, null, []])
  })

  for (const [field, value] of [['phase', 'build'], ['route', 'anthropic']] as const) {
    test(`hourly: a ${field} change clears the hourly selection for good; Back restores only the day's origin selection`, () => {
      v2Env(served)
      const m = mount()
      const choose = (v: string) => (get(m.at(), byAttr('name', field)).props['onChange'] as (e: unknown) => void)({ target: { value: v } })
      const heading = () => normText(get(panel(m.at()), n => n.type === 'h5'))
      click(hit(m.at(), 'output_tokens_per_call', 2))
      click(act(m.at(), 'view-hourly'))
      expect(find(m.at(), hasCls('fc2-ins-detail'))).toBeNull()
      click(hit(m.at(), 'call_seconds', 3))
      expect(heading()).toBe('2026-12-04 · Model call duration')
      choose(value)
      expect(find(m.at(), hasCls('fc2-ins-detail'))).toBeNull()
      choose('')
      env.queries = []
      const tree = m.at()
      expect([find(tree, hasCls('fc2-ins-detail')), find(tree, hasCls('fc2-ins-selband')), detailQueries()]).toEqual([null, null, []])
      click(act(tree, 'zoom-back'))
      expect([heading(), sent('day')]).toEqual(['2026-12-03 · Output tokens per call', [undefined]])
    })
  }

  test('leaving the hourly view by any range choice, even the origin’s own, never revives the origin selection', () => {
    v2Env(served)
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    click(act(m.at(), 'view-hourly'))
    click(get(m.at(), n => n.props['data-value'] === '30d'))
    env.queries = []
    const tree = m.at()
    expect([find(tree, hasCls('fc2-ins-detail')), find(tree, byAttr('data-action', 'zoom-back')), detailQueries()]).toEqual([null, null, []])
  })

  test('a refresh shifting the buckets keeps the comparison on its period; once that period is gone it closes', () => {
    let buckets = DAILY
    v2Env(served, { summary: () => ok({ ...summary('p1.a'), buckets }) })
    const m = mount()
    click(hit(m.at(), 'output_tokens_per_call', 2))
    buckets = [...DAILY.slice(1), bucket(T0 + 5 * DAY)]
    let tree = m.at()
    expect([normText(get(panel(tree), n => n.type === 'h5')), sent('start_ms'), get(row(tree, 'call_seconds'), n => n.type === 'svg').props['aria-valuenow']])
      .toEqual(['2026-12-03 · Output tokens per call', [DAILY[2]!.start_ms], 1])
    buckets = [3, 4, 5, 6, 7].map(i => bucket(T0 + i * DAY))
    tree = m.at()
    expect([find(tree, hasCls('fc2-ins-detail')), find(tree, hasCls('fc2-ins-selband')), detailQueries()]).toEqual([null, null, []])
    buckets = DAILY
    expect(find(m.at(), hasCls('fc2-ins-detail'))).toBeNull()
  })

  test('a 409 answering a read the user already left still supersedes its snapshot', async () => {
    v2Env(q => (q['start_ms'] === DAILY[2]!.start_ms ? LOADING : served(q)))
    const stale = { status: 409, body: { detail: { code: 'stale_snapshot', message: 'stale' } } }
    const m = mountArea('page', { rest: path => { if (path.includes(`start_ms=${DAILY[2]!.start_ms}`)) throw stale; return {} } })
    setLocation('#/factonio?tab=insights')
    m.render()
    click(hit(m.render(), 'output_tokens_per_call', 2))
    m.render()
    const left = must(detailQueries()[0])
    click(hit(m.render(), 'output_tokens_per_call', 3))
    m.render()
    expect([sent('start_ms'), m.client.removed]).toEqual([[DAILY[3]!.start_ms], []])
    expect(await Promise.resolve(left.fn?.({} as never)).then(() => 'ok', (e: unknown) => e)).toBe(stale)
    m.render()
    const tree = m.render()
    expect([m.client.removed, m.client.invalidated, get(panel(tree), byAttr('data-state', 'stale')).props['role'], detailQueries()])
      .toEqual([['factonio/v2/insights-detail'], ['factonio/v2/insights'], 'status', []])
  })
})
