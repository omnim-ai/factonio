// The CI freshness test fixture shared by both panes' suites: a fake backend whose response changes only after a due
// scoped request (by default the first yields an unavailable observation, the next passing CI), a shared host query
// cache, fake-clock helpers and the rail / Inspector readers.
import { afterEach, beforeEach, jest } from 'bun:test'
import type { PluginRestOptions, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { byAttr, env, find, findAll, get, hasCls, makeStorage, mountArea, normText, setLocation } from './harness'

export type Rec = Record<string, unknown>
export const T0 = Date.UTC(2026, 11, 18, 5, 52, 54)
export const WS = 'ws-ci'
export const S = 'sess_ci'
export const HEAD = 'a'.repeat(40)
export const CAPS = ['v2_events', 'v2_inbox', 'v2_workstreams', 'v2_refresh', 'v2_meta_taxonomy']
export const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }
export const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], workstream_statuses: [], phases: [], inbox_kinds: [], intervention_types: [],
  merge_states: [{ code: 'checking', label: 'Checking' }, { code: 'held', label: 'Held' }], stages: [] }

/** One served observation; `observed`: the snapshot's own head (default: the Unit's; null: none recorded). */
export interface Phase { readonly freshness: Rec | null; readonly ci: string; readonly cell: [string, string]; readonly merge: string; readonly gate: string; readonly line?: string; readonly observed?: string | null }
export const RUNNING: Phase = { freshness: { state: 'fresh', last_ok_ms: T0, refresh_at_ms: T0 + 25_000 }, ci: 'running', cell: ['info', 'Running'], merge: 'checking', gate: 'running' }
export const unavailable = (at: number): Phase => ({ freshness: { state: 'unavailable', last_ok_ms: T0, refresh_at_ms: at + 25_000 }, ci: 'none', cell: ['warn', ''], merge: 'checking', gate: 'pending' })
export const passing = (at: number): Phase => ({ freshness: { state: 'fresh', last_ok_ms: at, refresh_at_ms: at + 180_000 }, ci: 'pass', cell: ['ok', 'Passed'], merge: 'held', gate: 'pending', line: 'CI passed · CI 1/1' })
export const rejected = (at: number): Phase => ({ freshness: { state: 'fresh', last_ok_ms: at, refresh_at_ms: at + 180_000 }, ci: 'fail', cell: ['bad', 'Failed'], merge: 'held', gate: 'fail', line: 'CI rejected · CI 0/1' })

export const stage = (code: string, label: string, status: string) => ({ stage: code, label, status, started_ms: null, ended_ms: null })
/** A pending Merge Gate with its snapshot waits. */
const gateHint = (p: Phase): Rec => (p.gate === 'pending' ? { merge_gate: 'waiting' } : {})
export function unitOf(p: Phase, legacy = false, head = HEAD, key = 'pr:7'): Rec {
  const u: Rec = {
    key, title: 'Cache build dependencies', state: 'gate_wait', spine: ['pass', 'pass', 'pass', p.gate], badge: p.merge === 'held' ? 'Held' : 'Checking', tone: 'info',
    change: { forge: 'github', change_id: 7, url: 'https://github.com/acme/runner/pull/7', head_sha: head, state: 'open', merged_ms: null },
    featured_stage: 'merge_gate', merge_state: p.merge, activity: 'running', retry_summary: null, queue_reason: null, ci_freshness: p.freshness, stage_hints: gateHint(p),
    status_line: p.line ?? 'Waiting on CI · CI 0/1', active_seconds: 0, live_anchors_ms: [], need: null, fast_path: false, retry: null,
    stage_flow: [stage('build', 'Build', 'pass'), stage('mechanical_verification', 'Mechanical Verification', 'pass'), stage('ai_verification', 'AI Verification', 'pass'), stage('merge_gate', 'Merge Gate', p.gate)],
    checks: p.ci === 'none' ? [] : [{ group: 'ci', name: 'shard 5', state: p.ci, url: null, repro_command: null, duration_seconds: null }],
    merge_gate: { state: p.gate, method: 'squash', head_sha: head, observed_head_sha: p.observed === undefined ? head : p.observed, snapshot_ms: T0, stale: false, ready_to_land: false, cells: [
      { key: 'ci', label: 'CI', state: p.cell[0], value: p.cell[1] || null }, { key: 'reviews', label: 'Reviews', state: 'warn', value: 'Pending' }, { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }] },
    rounds: [], panel: null, countersign: null, actions: [], wall_seconds: 10, anchor_epoch_ms: null, specialist_review: null,
  }
  if (legacy) {  // an older backend: no freshness, stage hints or observed head
    Reflect.deleteProperty(u, 'stage_hints')
    Reflect.deleteProperty(u, 'ci_freshness')
    Reflect.deleteProperty(u['merge_gate'] as Rec, 'observed_head_sha')
  }
  return u
}
export const wsOf = (units: Rec[]): Rec => ({ workstream: WS, title: 'CI freshness', repo: 'acme/runner', mode: 'feature', status: 'in_progress', status_label: 'In progress', status_reason: null, tone: 'info',
  framing: { define: 'done', design: 'done' }, planned_units: 1, done_units: 0, running_count: 0, needs_you_count: 0, active: true, audit_count: 0, latest_activity_ms: T0, created_ms: T0,
  version: 'v', human_decision_count: 0, framing_steps: [], paused: false, units })

/** #7's served manual Merge Gate refresh (`projections.actions.refresh_gate_action`). */
export const REFRESH_GATE = { kind: 'refresh_gate', label: 'Refresh gate', consequence_label: 'Re-reads the CI and review state of change 7 from the forge.', enabled: true,
  disabled_reason: null, method: 'POST', endpoint: '/changes/acme-runner/7/refresh-gate', pins: { expected_head_sha: HEAD, workstream: WS }, inputs: [], confirmation: 'none',
  accepts_idempotency_key: false }

/** A fake backend: a due scoped POST advances `phases`; `post` may hold or reject it. GETs are counted, never advance. */
export class Server {
  phase: Phase = RUNNING
  head = HEAD
  /** The detail read's own observation (a detail cached apart from the list), else `phase`. */
  detailPhase: Phase | null = null
  posts: { at: number; body: unknown }[] = []
  gets = 0
  hold: ((settle: () => void, fail: () => void) => void) | null = null
  reject = false
  legacy = false
  /** Due scoped requests answer these in turn (a rejection or a 202 body) without a new observation. */
  replies: ('reject' | Rec)[] = []
  /** With `manual`, the detail serves #7's pinned `refresh_gate` action; its POSTs land in `manualPosts` and settle
   * (successfully, changing nothing) when `settleManual` is called. */
  manual = false
  manualPosts: unknown[] = []
  settleManual: () => void = () => undefined
  failManual: () => void = () => undefined
  /** Serve every read's own time as its deadline (an undated, future-dated or missing observation's). */
  readClock = false
  constructor(readonly steps: ((at: number) => Phase)[] = [unavailable, passing]) {}
  rest = (path: string, o?: PluginRestOptions): unknown => {
    if (path === '/status') return STATUS
    if (path.startsWith('/v2/meta/taxonomy')) return TAXONOMY
    if (path.startsWith('/v2/events')) return { cursor: 'c1', reset: false, events: [] }  // a live, quiet feed
    if (o?.method === 'POST') return path === REFRESH_GATE.endpoint ? this.manualPost(o.body) : this.post(o.body)
    if (path.startsWith('/v2/workstreams/')) return this.detail()
    if (path.startsWith('/v2/workstreams')) return { scope: 'session', next_cursor: null, has_more: false, total_count: 1, counts: {}, workstreams: [wsOf([unitOf(this.read(this.phase), this.legacy, this.head)])] }
    if (path.startsWith('/v2/inbox')) return { scope: 'session', version: 'i', summary: { need_you_count: 0, running_count: 0, preview: [] }, items: [] }
    return {}
  }

  private detail(): Rec {
    this.gets++
    const unit = { ...unitOf(this.read(this.detailPhase ?? this.phase), this.legacy, this.head), actions: this.manual ? [{ ...REFRESH_GATE, pins: { ...REFRESH_GATE.pins, expected_head_sha: this.head } }] : [] }
    return { ...wsOf([unit]), arenas: [], actions: [], framing_cards: [], pause: null }
  }

  private read(p: Phase): Phase {
    return this.readClock && p.freshness !== null ? { ...p, freshness: { ...p.freshness, refresh_at_ms: Date.now() } } : p
  }

  private manualPost(body: unknown): Promise<unknown> {
    this.manualPosts.push(body)
    return new Promise((resolve, reject) => {
      this.settleManual = () => resolve({ ok: true, snapshot: { ok: true, head_sha: this.head }, head_sha_matches: true })
      this.failManual = () => reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'down' } } })
    })
  }

  private post(body: unknown): Promise<unknown> {
    const at = Date.now()
    this.posts.push({ at, body })
    const down = { status: 503, body: { detail: { code: 'store_unavailable', message: 'down' } } }
    if (this.reject) return Promise.reject(down)
    const due = typeof this.phase.freshness?.['refresh_at_ms'] === 'number' && at >= (this.phase.freshness['refresh_at_ms'] as number)
    const canned = due ? this.replies.shift() : undefined
    if (canned !== undefined) return canned === 'reject' ? Promise.reject(down) : Promise.resolve(canned)
    const next = due ? this.steps.shift() : undefined
    const answer = () => { if (next !== undefined) this.phase = next(at) }
    const reply = { summaries_kicked: false, gate_refresh_kicked: next !== undefined }
    if (this.hold === null) { answer(); return Promise.resolve(reply) }
    const hold = this.hold
    return new Promise((resolve, reject) => { hold(() => { answer(); resolve(reply) }, () => reject(down)) })
  }
}

/** A stateful host cache shared by `ms` (one host query client): an invalidation marks entries stale; a read of a
 * stale entry refetches once. */
export function hostCache(...ms: Mounted[]): void {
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

export async function flush(): Promise<void> { for (let i = 0; i < 20; i++) await Promise.resolve() }
export async function settle(m: Mounted, n = 6): Promise<unknown> {
  for (let i = 0; i < n; i++) { m.render(); await flush() }
  return m.render()
}
/** Whether a timer callback ran since `until` last rendered (noted by `watchTimers`). */
let timerRan = false
/** Advance fake time to `T0 + ms` in 1 s steps, rendering the first step and each step a timer fired in: nothing
 * changes in the idle steps between, and rendering them made the long waits time out on a loaded machine. */
export async function until(m: Mounted, ms: number): Promise<unknown> {
  timerRan = true
  while (Date.now() < T0 + ms) {
    jest.advanceTimersByTime(Math.min(1000, T0 + ms - Date.now()))
    if (!timerRan) continue
    timerRan = false
    await settle(m, 2)
  }
  return settle(m)
}

export const scoped = (s: Server) => s.posts.filter(p => (p.body as Rec | undefined)?.['workstream'] === WS)
export const text = (n: HostNode | null) => (n === null ? null : normText(n))

export function mountInspector(s: Server): Mounted {
  const m = mountArea('page', { storage: makeStorage(), rest: s.rest })
  hostCache(m)
  setLocation(`#/factonio?tab=work&ws=${WS}&unit=pr%3A7&stage=merge_gate`)
  return m
}
export const inspector = (tree: unknown) => {
  const panel = get(tree, byAttr('id', 'fc2-stage-panel'))
  const head = get(tree, hasCls('fc2-insp-head'))
  const step = get(tree, byAttr('id', 'fc2-step-merge_gate'))
  return {
    badge: text(get(head, hasCls('fc2-badge'))), time: text(find(panel, hasCls('fc2-ci-time'))?.node ?? null), note: text(find(panel, hasCls('fc2-ci-note'))?.node ?? null),
    cells: findAll(panel, hasCls('fc2-cell')).map(h => normText(h.node)), step: text(step),
    runningMarks: findAll([step, panel], byAttr('data-glyph', 'running')).length,
    facts: text(find(panel, hasCls('fc2-kv'))?.node ?? null),
  }
}

/** Storage of an owner who opened these units' spines (a unit starts closed). */
export const unitsOpened = (...keys: string[]) => makeStorage({ 'rail.disclosure': keys.map(k => ({ id: `${WS}\u0000${k}`, open: true })) })

export function mountRail(s: Server): Mounted {
  ;(globalThis as Rec)['ResizeObserver'] = class { constructor(private readonly cb: (e: unknown[]) => void) {} observe() { this.cb([{ contentRect: { width: 260 } }]) } disconnect() { /* none */ } }
  const m = mountArea('pane', { focused: S, storage: unitsOpened('pr:7'), rest: s.rest })
  hostCache(m)
  setLocation('')
  return m
}
export const rail = (tree: unknown) => {
  const row = get(tree, n => n.type === 'li' && n.props['data-unit'] === 'pr:7', 'unit pr:7')
  const gate = find(row, byAttr('data-stage', 'merge_gate'))
  const toggle = find(row, n => n.props['data-action'] === 'stage' && n.props['data-stage'] === 'merge_gate')
  return { badge: text(get(row, hasCls('fc2-urow-badge'))), time: text(find(row, hasCls('fc2-ci-time'))?.node ?? null),
    note: text(find(row, hasCls('fc2-ci-note'))?.node ?? null), gate: gate === null ? null : text(gate.node), open: row.props['data-open'],
    gateOpen: toggle?.node.props['aria-expanded'] ?? null, facts: text(find(row, hasCls('fc2-facts'))?.node ?? null) }
}

/** Note every callback the timer function `name` runs, for `until`. */
function watchTimers(name: 'setTimeout' | 'setInterval'): void {
  const start = globalThis[name] as (fn: () => void, ms?: number) => unknown
  Object.assign(globalThis, { [name]: (fn: () => void, ms?: number) => start(() => { timerRan = true; fn() }, ms) })
}

// The harness's own `document` (any `ResizeObserver`, the unwatched timers): restored after each test, so later files keep them.
const HOST_GLOBALS = ['document', 'ResizeObserver', 'setTimeout', 'setInterval'].map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)] as const)
/** Each test of the calling file starts at `T0` on a fake clock and gets the host globals back afterwards. */
export function ciClockPerTest(): void {
  beforeEach(() => { jest.useFakeTimers(); jest.setSystemTime(T0); watchTimers('setTimeout'); watchTimers('setInterval') })
  afterEach(() => {
    jest.useRealTimers()
    env.queryData = {}
    for (const [k, d] of HOST_GLOBALS) {
      if (d === undefined) Reflect.deleteProperty(globalThis, k)
      else Object.defineProperty(globalThis, k, d)
    }
  })
}
