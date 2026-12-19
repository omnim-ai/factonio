// CI freshness: the rail's expanded Unit and the Inspector each refresh a visible Workstream's due CI on their own,
// from served deadlines only, with a quiet feed and a fake clock. Responses change only after a due scoped request:
// the first yields an unavailable observation, the next passing CI. Also the shared schedule (one request for both
// panes), hide / resume, collapse, disposal, transport failure, a late reply and an older backend.
import { afterEach, beforeEach, describe, expect, jest, test } from 'bun:test'
import type { PluginContext, PluginRestOptions, QueryClient, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { byAttr, env, find, findAll, fire, get, hasCls, makeStorage, mountArea, mountAreas, normText, setLocation } from './harness'

const { CiSchedule, CI_RECHECK_MS } = await import('../api/ciRefresh')
const { utcStamp } = await import('../components/CiEvidence')

type Rec = Record<string, unknown>
const T0 = Date.UTC(2026, 11, 18, 5, 52, 54)
const WS = 'ws-ci'
const S = 'sess_ci'
const HEAD = 'a'.repeat(40)
const CAPS = ['v2_events', 'v2_inbox', 'v2_workstreams', 'v2_refresh', 'v2_meta_taxonomy']
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }
const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], workstream_statuses: [], phases: [], inbox_kinds: [], intervention_types: [],
  merge_states: [{ code: 'checking', label: 'Checking' }, { code: 'held', label: 'Held' }], stages: [] }

interface Phase { readonly freshness: Rec | null; readonly ci: string; readonly cell: [string, string]; readonly merge: string; readonly gate: string; readonly line?: string }
const RUNNING: Phase = { freshness: { state: 'fresh', last_ok_ms: T0, refresh_at_ms: T0 + 25_000 }, ci: 'running', cell: ['info', 'Running'], merge: 'checking', gate: 'running' }
const unavailable = (at: number): Phase => ({ freshness: { state: 'unavailable', last_ok_ms: T0, refresh_at_ms: at + 25_000 }, ci: 'none', cell: ['warn', ''], merge: 'checking', gate: 'pending' })
const passing = (at: number): Phase => ({ freshness: { state: 'fresh', last_ok_ms: at, refresh_at_ms: at + 180_000 }, ci: 'pass', cell: ['ok', 'Passed'], merge: 'held', gate: 'pending', line: 'CI passed · CI 1/1' })
const rejected = (at: number): Phase => ({ freshness: { state: 'fresh', last_ok_ms: at, refresh_at_ms: at + 180_000 }, ci: 'fail', cell: ['bad', 'Failed'], merge: 'held', gate: 'fail', line: 'CI rejected · CI 0/1' })

const stage = (code: string, label: string, status: string) => ({ stage: code, label, status, started_ms: null, ended_ms: null })
function unitOf(p: Phase, legacy = false, head = HEAD): Rec {
  const u: Rec = {
    key: 'pr:7', title: 'Cache build dependencies', state: 'gate_wait', spine: ['pass', 'pass', 'pass', p.gate], badge: p.merge === 'held' ? 'Held' : 'Checking', tone: 'info',
    change: { forge: 'github', change_id: 7, url: 'https://github.com/acme/runner/pull/7', head_sha: head, state: 'open', merged_ms: null },
    featured_stage: 'merge_gate', merge_state: p.merge, activity: 'running', retry_summary: null, queue_reason: null, ci_freshness: p.freshness,
    status_line: p.line ?? 'Waiting on CI · CI 0/1', active_seconds: 0, live_anchors_ms: [], need: null, fast_path: false, retry: null,
    stage_flow: [stage('build', 'Build', 'pass'), stage('mechanical_verification', 'Mechanical Verification', 'pass'), stage('ai_verification', 'AI Verification', 'pass'), stage('merge_gate', 'Merge Gate', p.gate)],
    checks: p.ci === 'none' ? [] : [{ group: 'ci', name: 'shard 5', state: p.ci, url: null, repro_command: null, duration_seconds: null }],
    merge_gate: { state: p.gate, method: 'squash', head_sha: head, snapshot_ms: T0, stale: false, ready_to_land: false, cells: [
      { key: 'ci', label: 'CI', state: p.cell[0], value: p.cell[1] || null }, { key: 'reviews', label: 'Reviews', state: 'warn', value: 'Pending' }, { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }] },
    rounds: [], panel: null, countersign: null, actions: [], wall_seconds: 10, anchor_epoch_ms: null, specialist_review: null,
  }
  if (legacy) Reflect.deleteProperty(u, 'ci_freshness')
  return u
}
const wsOf = (units: Rec[]): Rec => ({ workstream: WS, title: 'CI freshness', repo: 'acme/runner', mode: 'feature', status: 'in_progress', status_label: 'In progress', status_reason: null, tone: 'info',
  framing: { define: 'done', design: 'done' }, planned_units: 1, done_units: 0, running_count: 0, needs_you_count: 0, active: true, audit_count: 0, latest_activity_ms: T0, created_ms: T0,
  version: 'v', human_decision_count: 0, framing_steps: [], paused: false, units })

/** A fake backend: a due scoped POST advances `phases`; `post` may hold or reject it. GETs are counted, never advance. */
class Server {
  phase: Phase = RUNNING
  head = HEAD
  /** The detail read's own observation (a detail cached apart from the list), else `phase`. */
  detailPhase: Phase | null = null
  posts: { at: number; body: unknown }[] = []
  gets = 0
  hold: ((settle: () => void) => void) | null = null
  reject = false
  legacy = false
  constructor(readonly steps: ((at: number) => Phase)[] = [unavailable, passing]) {}
  rest = (path: string, o?: PluginRestOptions): unknown => {
    if (path === '/status') return STATUS
    if (path.startsWith('/v2/meta/taxonomy')) return TAXONOMY
    if (path.startsWith('/v2/events')) return { cursor: 'c1', reset: false, events: [] }  // a live, quiet feed
    if (o?.method === 'POST') return this.post(o.body)
    if (path.startsWith('/v2/workstreams/')) { this.gets++; return { ...wsOf([unitOf(this.detailPhase ?? this.phase, this.legacy, this.head)]), arenas: [], actions: [], framing_cards: [], pause: null } }
    if (path.startsWith('/v2/workstreams')) return { scope: 'session', next_cursor: null, has_more: false, total_count: 1, counts: {}, workstreams: [wsOf([unitOf(this.phase, this.legacy, this.head)])] }
    if (path.startsWith('/v2/inbox')) return { scope: 'session', version: 'i', summary: { need_you_count: 0, running_count: 0, preview: [] }, items: [] }
    return {}
  }

  private post(body: unknown): Promise<unknown> {
    const at = Date.now()
    this.posts.push({ at, body })
    if (this.reject) return Promise.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'down' } } })
    const due = typeof this.phase.freshness?.['refresh_at_ms'] === 'number' && at >= (this.phase.freshness['refresh_at_ms'] as number)
    const next = due ? this.steps.shift() : undefined
    const answer = () => { if (next !== undefined) this.phase = next(at) }
    const reply = { summaries_kicked: false, gate_refresh_kicked: next !== undefined }
    if (this.hold === null) { answer(); return Promise.resolve(reply) }
    const hold = this.hold
    return new Promise(resolve => { hold(() => { answer(); resolve(reply) }) })
  }
}

/** A stateful host cache shared by `ms` (one host query client): an invalidation marks entries stale; a read of a
 * stale entry refetches once. */
function hostCache(...ms: Mounted[]): void {
  const cache = new Map<string, { data: unknown; fetching: boolean; stale: boolean }>()
  env.queryData = { v2: (o: UseQueryOptions<unknown>): QueryResult => {
    if (o.enabled === false) return { data: undefined, isLoading: false, isError: false }
    const k = JSON.stringify(o.queryKey)
    const was = cache.get(k)
    if (was === undefined || (was.stale && !was.fetching)) {
      const e = { data: was?.data, fetching: true, stale: false }
      cache.set(k, e)
      Promise.resolve(o.queryFn({} as never)).then(data => { if (cache.get(k) === e) cache.set(k, { data, fetching: false, stale: false }) }, () => { if (cache.get(k) === e) cache.set(k, { ...e, fetching: false }) })
    }
    const e = cache.get(k) as { data: unknown; fetching: boolean }
    return { data: e.data, isLoading: e.data === undefined, isError: false, isFetching: e.fetching } as QueryResult
  } }
  for (const m of ms) {
    Object.assign(m.client, { invalidateQueries: ({ queryKey }: { queryKey: readonly unknown[] }) => {
      m.client.invalidated.push(queryKey.join('/'))
      const prefix = JSON.stringify(queryKey).slice(0, -1)
      for (const [k, e] of cache) if (k.startsWith(prefix)) cache.set(k, { ...e, stale: true })
      return Promise.resolve()
    } })
  }
}

async function flush(): Promise<void> { for (let i = 0; i < 20; i++) await Promise.resolve() }
async function settle(m: Mounted, n = 6): Promise<unknown> {
  for (let i = 0; i < n; i++) { m.render(); await flush() }
  return m.render()
}
/** Advance fake time to `T0 + ms` in 1 s steps, rendering each step. */
async function until(m: Mounted, ms: number): Promise<unknown> {
  while (Date.now() < T0 + ms) {
    jest.advanceTimersByTime(Math.min(1000, T0 + ms - Date.now()))
    await settle(m, 2)
  }
  return settle(m)
}

const scoped = (s: Server) => s.posts.filter(p => (p.body as Rec | undefined)?.['workstream'] === WS)
const text = (n: HostNode | null) => (n === null ? null : normText(n))

function mountInspector(s: Server): Mounted {
  const m = mountArea('page', { storage: makeStorage(), rest: s.rest })
  hostCache(m)
  setLocation(`#/factonio?tab=work&ws=${WS}&unit=pr%3A7&stage=merge_gate`)
  return m
}
const inspector = (tree: unknown) => {
  const panel = get(tree, byAttr('id', 'fc2-stage-panel'))
  const head = get(tree, hasCls('fc2-insp-head'))
  return {
    badge: text(get(head, hasCls('fc2-badge'))), time: text(find(panel, hasCls('fc2-ci-time'))?.node ?? null), note: text(find(panel, hasCls('fc2-ci-note'))?.node ?? null),
    cells: findAll(panel, hasCls('fc2-cell')).map(h => normText(h.node)), step: text(get(tree, byAttr('id', 'fc2-step-merge_gate'))),
    spins: findAll(panel, n => n.props['data-kind'] === 'spin' || hasCls('fc2-spin')(n)).length,
  }
}

function mountRail(s: Server): Mounted {
  ;(globalThis as Rec)['ResizeObserver'] = class { constructor(private readonly cb: (e: unknown[]) => void) {} observe() { this.cb([{ contentRect: { width: 260 } }]) } disconnect() { /* none */ } }
  const m = mountArea('pane', { focused: S, storage: makeStorage(), rest: s.rest })
  hostCache(m)
  setLocation('')
  return m
}
const rail = (tree: unknown) => {
  const row = get(tree, n => n.type === 'li' && n.props['data-unit'] === 'pr:7', 'unit pr:7')
  const gate = find(row, byAttr('data-stage', 'merge_gate'))
  const toggle = find(row, n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate')
  return { badge: text(get(row, hasCls('fc2-urow-badge'))), time: text(find(row, hasCls('fc2-ci-time'))?.node ?? null),
    note: text(find(row, hasCls('fc2-ci-note'))?.node ?? null), gate: gate === null ? null : text(gate.node), open: row.props['data-open'],
    gateOpen: toggle?.node.props['aria-expanded'] ?? null }
}

let doc: (EventTarget & { visibilityState: string }) | null = null
// The harness's own `document` (and any `ResizeObserver`): restored after each test, so later files keep them.
const HOST_GLOBALS = ['document', 'ResizeObserver'].map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)] as const)
beforeEach(() => { jest.useFakeTimers(); jest.setSystemTime(T0) })
afterEach(() => {
  jest.useRealTimers()
  env.queryData = {}
  for (const [k, d] of HOST_GLOBALS) {
    if (d === undefined) Reflect.deleteProperty(globalThis, k)
    else Object.defineProperty(globalThis, k, d)
  }
  doc = null
})

describe('CI freshness', () => {
  test('the Inspector alone rechecks a quiet Change: fresh, expired at the served deadline, requesting, unavailable, then passing', async () => {
    const s = new Server()
    let release: () => void = () => undefined
    const m = mountInspector(s)
    let v = inspector(await settle(m))
    expect([v.badge, v.time, v.note, v.cells, scoped(s).length]).toEqual(['Checking', `Last checked ${utcStamp(T0, false)}`, null, ['CI Running', 'Reviews Pending', 'Branch Up to date'], 1])
    v = inspector(await until(m, 24_000))
    expect([v.badge, v.cells[0]]).toEqual(['Checking', 'CI Running'])
    // The served deadline passes: expired at once, though the 60 s throttle (the opening request) holds the POST.
    v = inspector(await until(m, 25_000))
    expect([v.badge, v.note, v.cells, v.step, scoped(s).length]).toEqual(['CI data expired', null, ['CI Last: Running', 'Reviews Last: Pending', 'Branch Last: Up to date'], 'Merge Gate Unconfirmed', 1])
    s.hold = settleIt => { release = settleIt }
    v = inspector(await until(m, 70_000))
    expect([scoped(s).map(p => p.at - T0), v.badge, v.note]).toEqual([[0, 60_000], 'CI data expired \u00b7 Requesting refresh', 'Requesting Workstream refresh\u2026'])
    s.hold = null
    release()
    v = inspector(await settle(m))
    expect([v.badge, v.note]).toEqual(['CI data expired', null])  // acknowledged: request copy gone, evidence unchanged
    // The persisted unavailable observation shows by the next re-read (within 60 s), keeping the last success time.
    v = inspector(await until(m, 60_000 + 2 * CI_RECHECK_MS + 1000))
    expect([v.badge, v.note, v.time, v.cells[0]]).toEqual(['CI unavailable', 'Could not read CI.', `Last checked ${utcStamp(T0, false)}`, 'CI'])
    v = inspector(await until(m, 160_000))
    expect([scoped(s).length, v.badge, v.note, v.cells[0], v.step]).toEqual([3, 'Held', null, 'CI Passed', 'Merge Gate waiting'])
    expect(v.time).toBe(`Last checked ${utcStamp(scoped(s)[2]?.at ?? 0, false)}`)
    // Passing CI is fresh for 180 s: no further request, bounded re-reads only while due.
    const gets = s.gets
    await until(m, 299_000)
    expect([scoped(s).length, s.gets - gets, s.posts.every(p => (p.body as Rec)['workstream'] === WS)]).toEqual([3, 0, true])
  })

  test('the expanded rail Unit alone rechecks it; a transport failure keeps the last success, retries and recovers', async () => {
    const s = new Server()
    const m = mountRail(s)
    let r = rail(await settle(m))
    expect([r.open, r.badge, r.time]).toEqual(['true', 'Checking', null])
    fire(find(m.render(), n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate'))
    r = rail(await settle(m))
    expect([r.time, scoped(s).length]).toEqual([`Last checked ${utcStamp(T0, false)}`, 0])
    s.reject = true
    r = rail(await until(m, 25_000))
    // Routine rechecks keep the opened gate detail (its served status is unchanged).
    expect([scoped(s).map(p => p.at - T0), r.badge, r.note, r.time, r.gateOpen]).toEqual([[25_000], 'CI refresh failed', 'Could not refresh.', `Last checked ${utcStamp(T0, false)}`, 'true'])
    s.reject = false
    r = rail(await until(m, 85_000))
    expect(scoped(s).map(p => p.at - T0)).toEqual([25_000, 85_000])
    r = rail(await until(m, 101_000))
    expect(r.badge).toBe('CI unavailable')
    // The served Merge Gate went running → pending at the same revision: the opened detail stays open.
    r = rail(await settle(m))
    expect([r.gateOpen, r.note, r.time]).toEqual(['true', 'Could not read CI.', `Last checked ${utcStamp(T0, false)}`])
    r = rail(await until(m, 200_000))
    expect([scoped(s).length, r.badge, r.note, r.time]).toEqual([3, 'Held', null, `Last checked ${utcStamp(scoped(s)[2]?.at ?? 0, false)}`])
  })

  test('the rail row qualifies the list summary it renders, never a detail read cached apart from it', async () => {
    const s = new Server()
    s.phase = unavailable(T0 - 1_000)
    s.detailPhase = RUNNING
    const r = rail(await settle(mountRail(s)))
    expect([r.open, r.badge, r.note]).toEqual(['true', 'CI unavailable', null])
  })

  test('collapsing the last expanded Unit stops its demand; expanding re-evaluates overdue work at once', async () => {
    const s = new Server()
    const m = mountRail(s)
    await settle(m)
    fire(find(m.render(), byAttr('data-action', 'toggle-unit')))
    expect(rail(await settle(m)).open).toBe('false')
    await until(m, 200_000)
    expect([scoped(s).length, jest.getTimerCount() <= 1]).toEqual([0, true])
    fire(find(m.render(), byAttr('data-action', 'toggle-unit')))
    await settle(m)
    await until(m, 201_000)
    expect(scoped(s).map(p => Math.floor((p.at - T0) / 1000))).toEqual([200])
  })

  test('both panes at once: one request schedule and one announcement per Change; running, fail and pending rechecks keep disclosure, selection and focus', async () => {
    const s = new Server([rejected, passing])
    const storage = makeStorage()
    ;(globalThis as Rec)['ResizeObserver'] = class { constructor(private readonly cb: (e: unknown[]) => void) {} observe() { this.cb([{ contentRect: { width: 260 } }]) } disconnect() { /* none */ } }
    const [pane, page] = mountAreas(['pane', 'page'], { focused: S, storage, rest: s.rest }) as [Mounted, Mounted]
    hostCache(pane, page)
    const hash = `#/factonio?tab=work&ws=${WS}&unit=pr%3A7&stage=merge_gate`
    setLocation(hash)
    const both = { render: () => [pane.render(), page.render()] } as unknown as Mounted
    const gateRow = (n: HostNode) => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate'
    const heralds = (trees: unknown) => findAll(trees, n => n.props['data-ci-herald'] === 'pr:7').map(h => [h.node.props['role'], normText(h.node)])
    const look = (trees: unknown) => {
      const [r, i] = trees as [unknown, unknown]
      return { gateOpen: rail(r).gateOpen, gate: get(r, n => n.type === 'li' && n.props['data-stage'] === 'merge_gate').props['data-status'], unitOpen: rail(r).open,
        selected: get(i, byAttr('id', 'fc2-step-merge_gate')).props['aria-selected'], heralds: heralds(trees), inRail: heralds(r).length }
    }
    await settle(both)
    const focused = [[...pane.focusLog], [...page.focusLog]]  // what opening the Inspector focused
    fire(find(pane.render(), gateRow))  // the owner opens the rail's Merge Gate detail while CI runs (closed by default)
    let v = look(await settle(both))
    expect(v).toEqual({ gateOpen: 'true', gate: 'running', unitOpen: 'true', selected: 'true', heralds: [['status', 'Cache build dependencies: Waiting on CI · CI 0/1']], inRail: 1 })
    expect(look(await until(both, 25_000)).heralds).toEqual([['status', 'Cache build dependencies: CI data expired']])
    // The first due wake past the Inspector's opening request (0 s) posts once for both panes; CI is rejected.
    v = look(await until(both, 100_000))
    expect([scoped(s).map(p => p.at - T0), v]).toEqual([[0, 60_000],
      { gateOpen: 'true', gate: 'fail', unitOpen: 'true', selected: 'true', heralds: [['status', 'Cache build dependencies: CI rejected · CI 0/1']], inRail: 1 }])
    // Settled evidence expires at 240 s; the next request passes CI: the stage goes fail → pending, still open.
    v = look(await until(both, 290_000))
    expect([scoped(s).map(p => p.at - T0), v]).toEqual([[0, 60_000, 240_000],
      { gateOpen: 'true', gate: 'pending', unitOpen: 'true', selected: 'true', heralds: [['status', 'Cache build dependencies: CI passed · CI 1/1']], inRail: 1 }])
    expect([[pane.focusLog, page.focusLog], globalThis.location.hash, s.posts.length, storage.data['rail.disclosure']])
      .toEqual([focused, hash, 3, [{ id: `${WS}\u0000pr:7\u0000merge_gate`, open: true, status_at_toggle: `head:${HEAD}` }]])
    // Another revision restores the default (closed while pending) and drops the choice.
    s.head = 'b'.repeat(40)
    await until(both, 440_000)
    v = look(await settle(both))
    expect([v.gateOpen, storage.data['rail.disclosure']]).toEqual(['false', []])
    // The rail leaves: the Inspector takes the one announcement over.
    pane.unmount()
    expect(heralds(await settle(page))).toEqual([['status', 'Cache build dependencies: CI passed · CI 1/1']])
  })

  test('an untouched rail Merge Gate keeps what it shows through rechecks of its revision: open while failing then passing, closed while running then failing', async () => {
    const status = (m: Mounted) => get(m.render(), n => n.type === 'li' && n.props['data-stage'] === 'merge_gate').props['data-status']
    const failing = new Server([passing])
    failing.phase = rejected(T0 - 170_000)  // fresh until 10 s
    const a = mountRail(failing)
    expect([rail(await settle(a)).gateOpen, status(a)]).toEqual(['true', 'fail'])  // open by default while failing
    expect([rail(await until(a, 60_000)).gateOpen, status(a), scoped(failing).map(p => p.at - T0)]).toEqual(['true', 'pending', [10_000]])
    a.unmount()
    jest.setSystemTime(T0)
    const running = new Server([rejected])
    const b = mountRail(running)
    expect([rail(await settle(b)).gateOpen, status(b)]).toEqual(['false', 'running'])
    expect([rail(await until(b, 60_000)).gateOpen, status(b), scoped(running).map(p => p.at - T0)]).toEqual(['false', 'fail', [25_000]])
  })

  test('an observation time outside the Date range is no known time: the Inspector renders without Last checked', async () => {
    const s = new Server()
    s.phase = { ...RUNNING, freshness: { state: 'fresh', last_ok_ms: 1e100, refresh_at_ms: T0 + 25_000 } }
    const v = inspector(await settle(mountInspector(s)))
    expect([v.badge, v.time, v.cells[0]]).toEqual(['Checking', null, 'CI Running'])
  })

  test('an older backend without ci_freshness: CI unconfirmed, no time and no scheduled request', async () => {
    const s = new Server()
    s.legacy = true
    const m = mountInspector(s)
    const v = inspector(await until(m, 400_000))
    expect([v.badge, v.time, v.note, v.cells[0], scoped(s).length]).toEqual(['CI unconfirmed', null, 'Observation time unknown.', 'CI Last: Running', 1])
  })
})

describe('CI freshness schedule', () => {
  const ctxOf = (posts: number[], answer: () => Promise<unknown> = () => Promise.resolve({})) => ({
    rest: (_path: string, o?: PluginRestOptions) => { if (o?.method === 'POST') posts.push(Date.now() - T0); return answer() },
    onDispose: (fn: () => void) => { disposers.push(fn) },
  }) as unknown as PluginContext
  const disposers: (() => void)[] = []
  const client = (reads: string[]) => ({ invalidateQueries: ({ queryKey }: { queryKey: readonly unknown[] }) => { reads.push(queryKey.join('/')); return Promise.resolve() } }) as unknown as QueryClient
  const sub = (due: number | null, seen: unknown[] = []) => ({ at: due, demand: true, listener: (c: unknown) => { seen.push(c) } })

  test('two panes share one schedule and one request; one leaving keeps it, the last leaving stops it', async () => {
    const posts: number[] = []
    const reads: string[] = []
    const ctx = ctxOf(posts)
    const schedule = new CiSchedule(WS)
    const env1 = { ctx, client: client(reads), status: STATUS }
    const a = sub(T0 + 25_000)
    const b = sub(T0 + 30_000)
    const leaveA = schedule.subscribe(a)
    const leaveB = schedule.subscribe(b)
    schedule.update(env1)
    jest.advanceTimersByTime(25_000)
    await flush()
    expect(posts).toEqual([25_000])
    leaveA()
    jest.advanceTimersByTime(5_000 + CI_RECHECK_MS)
    await flush()
    expect([posts, reads.length]).toEqual([[25_000], 2])  // b due at 30 s: requests throttled, one re-read at 45 s
    leaveB()
    jest.advanceTimersByTime(600_000)
    await flush()
    expect([posts, reads.length, jest.getTimerCount()]).toEqual([[25_000], 2, 0])
  })

  test('a hidden document runs no loop; becoming visible reconsiders overdue work; a late reply after leaving is ignored', async () => {
    doc = Object.assign(new EventTarget(), { visibilityState: 'hidden' })
    Object.defineProperty(globalThis, 'document', { value: doc, configurable: true, writable: true })
    const posts: number[] = []
    let answer: (v: unknown) => void = () => undefined
    const ctx = ctxOf(posts, () => new Promise(r => { answer = r }))
    const schedule = new CiSchedule(WS)
    const seen: { request: { requesting: boolean } }[] = []
    const own = sub(T0 + 1_000, seen)
    const leave = schedule.subscribe(own)
    schedule.update({ ctx, client: client([]), status: STATUS })
    jest.advanceTimersByTime(120_000)
    expect([posts, jest.getTimerCount()]).toEqual([[], 0])
    doc.visibilityState = 'visible'
    doc.dispatchEvent(new Event('visibilitychange'))
    jest.advanceTimersByTime(1)
    expect(posts.map(p => Math.floor(p / 1000))).toEqual([120])
    expect(seen.at(-1)?.request.requesting).toBe(true)
    leave()
    const count = seen.length
    answer({})
    await flush()
    expect([seen.length, jest.getTimerCount()]).toEqual([count, 0])
  })

  test('without v2_refresh it only re-reads while due: no request is invented', async () => {
    const posts: number[] = []
    const reads: string[] = []
    const ctx = ctxOf(posts)
    const schedule = new CiSchedule(WS)
    schedule.subscribe(sub(T0))
    schedule.update({ ctx, client: client(reads), status: { ...STATUS, capabilities: ['v2_workstreams'] } })
    jest.advanceTimersByTime(4 * CI_RECHECK_MS)
    await flush()
    expect([posts, reads.length]).toEqual([[], 6])  // a streak's first wake only (would) request
  })

  test('re-reads stay at least CI_RECHECK_MS apart while a throttled request waits; requests keep the 60 s throttle', async () => {
    const { requestWorkstreamRefresh } = await import('../api/v2')
    const posts: number[] = []
    const reads: number[] = []
    const ctx = ctxOf(posts)
    requestWorkstreamRefresh(ctx, STATUS, WS, T0)  // the Inspector's opening request
    const schedule = new CiSchedule(WS)
    schedule.subscribe(sub(T0 + 25_000))
    const timed = { invalidateQueries: ({ queryKey }: { queryKey: readonly unknown[] }) => { if (queryKey.includes('workstream')) reads.push(Date.now() - T0); return Promise.resolve() } }
    schedule.update({ ctx, client: timed as unknown as QueryClient, status: STATUS })
    for (let t = 0; t < 130; t++) { jest.advanceTimersByTime(1000); await flush() }
    expect([posts, reads]).toEqual([[0, 60_000, 120_000], [40_000, 55_000, 70_000, 85_000, 100_000, 115_000, 130_000]])
  })

  test('a late rejection never qualifies newer evidence; a watching pane alone drops a failure its evidence superseded', async () => {
    const posts: number[] = []
    let fail: (e: unknown) => void = () => undefined
    const ctx = ctxOf(posts, () => new Promise((_r, reject) => { fail = reject }))
    const schedule = new CiSchedule(WS)
    const seen: { request: { requesting: boolean; failed: boolean } }[] = []
    const asks = sub(T0, seen)
    const leaveAsks = schedule.subscribe(asks)
    schedule.update({ ctx, client: client([]), status: STATUS })
    jest.advanceTimersByTime(1)
    expect([posts.map(t => Math.floor(t / 1000)), seen.at(-1)?.request]).toEqual([[0], { requesting: true, failed: false }])
    asks.at = T0 + 180_000  // a newer served observation lands while the request is out
    schedule.update({ ctx, client: client([]), status: STATUS })
    fail({ status: 503 })
    await flush()
    expect(seen.at(-1)?.request).toEqual({ requesting: false, failed: false })
    // A failure about evidence still shown stands; once only a watching pane remains, its newer evidence drops it.
    jest.setSystemTime(T0 + 200_000)
    const watching: { request: { failed: boolean } }[] = []
    const watcher = { ...sub(T0 + 180_000, watching), demand: false }
    const leaveWatcher = schedule.subscribe(watcher)
    jest.advanceTimersByTime(1)
    fail({ status: 503 })
    await flush()
    expect([posts.length, watching.at(-1)?.request.failed]).toEqual([2, true])
    leaveAsks()
    expect(watching.at(-1)?.request.failed).toBe(true)
    watcher.at = T0 + 400_000
    schedule.update({ ctx, client: client([]), status: STATUS })
    expect(watching.at(-1)?.request.failed).toBe(false)
    leaveWatcher()
  })

  test('panes with mixed evidence: a rejection qualifies only the pane still showing what it was about, a joining pane with that evidence too', async () => {
    const posts: number[] = []
    let fail: (e: unknown) => void = () => undefined
    const ctx = ctxOf(posts, () => new Promise((_r, reject) => { fail = reject }))
    const schedule = new CiSchedule(WS)
    type Seen = { request: { requesting: boolean; failed: boolean } }[]
    const railSeen: Seen = []
    const inspSeen: Seen = []
    const lateSeen: Seen = []
    const railPane = sub(T0, railSeen)
    const inspPane = sub(T0, inspSeen)
    schedule.subscribe(railPane)
    schedule.subscribe(inspPane)
    schedule.update({ ctx, client: client([]), status: STATUS })
    jest.advanceTimersByTime(1)
    inspPane.at = T0 + 180_000  // the Inspector's read lands newer evidence while the request is out; the rail's lags
    schedule.update({ ctx, client: client([]), status: STATUS })
    fail({ status: 503 })
    await flush()
    schedule.subscribe(sub(T0, lateSeen))  // another pane showing the evidence the rejection was about
    expect([posts.length, railSeen.at(-1)?.request, inspSeen.at(-1)?.request, lateSeen.at(-1)?.request.failed])
      .toEqual([1, { requesting: false, failed: true }, { requesting: false, failed: false }, true])
    railPane.at = T0 + 180_000  // the rail catches up: the failure no pane shows any more is gone
    schedule.update({ ctx, client: client([]), status: STATUS })
    expect([railSeen.at(-1)?.request.failed, inspSeen.at(-1)?.request.failed]).toEqual([false, false])
  })

  test('disposal stops every schedule of the plugin context', async () => {
    const { ciScheduleFor } = await import('../api/ciRefresh')
    const posts: number[] = []
    const ctx = ctxOf(posts)
    const schedule = ciScheduleFor(ctx, WS)
    expect(ciScheduleFor(ctx, WS)).toBe(schedule)
    schedule.subscribe(sub(T0 + 5_000))
    schedule.update({ ctx, client: client([]), status: STATUS })
    for (const d of disposers.splice(0)) d()
    jest.advanceTimersByTime(60_000)
    expect([posts, jest.getTimerCount()]).toEqual([[], 0])
  })
})
