// Optimistic running-card timers in the rendered sidebar: running cards tick 1s per second from the
// `/cards` snapshot (`dataUpdatedAt`) on every duration surface (spine, card rows, drawer, round
// history), static cards never do, one shared 1s interval runs only while needed, and ticks
// re-render only the leaf timers, never their sidebar containers.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { HostNode, Mounted } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, get, makeStorage, mountPane, normText, openDrawer, selectStage, unitByKey } from './harness'

const { cardClock } = await import('../api/clock')
const { CARDS_POLL_MS } = await import('../pure/constants')

const T = 'acme-api-timers'
const ANCHOR = 1_900_000_000_000
const at = (s: number) => 1_800_000_000 + s
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, runs: 1, verdict: null, last_outcome: null, last_error: null, summary: null, completed_at: null, session_id: 'sess_t' }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
type Wire = Record<string, unknown>
const c = (o: Wire & { at?: number }): Wire => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })

// #80: round 1 Build + rejecting Code Check, a still-running round-1 Behavior Check (history), and a
// round-2 Build done with both checks running. #81: a running Build reporting exactly 0s.
const LEGACY: readonly Wire[] = [
  c({ id: 'def', phase: 'define', status: 'running', title: '[define] spec', at: 0, active_duration_seconds: 20, elapsed_seconds: 25 }),
  c({ id: 'i80a', phase: 'implement', title: '[build] Retries', pr: pr(80), at: 1, active_duration_seconds: 300, elapsed_seconds: 320 }),
  c({ id: 'd80a', phase: 'verify-diff', verdict: 'reject', title: '[verify:code] acme/api#80', pr: pr(80), parents: ['i80a'], at: 2, active_duration_seconds: 50 }),
  c({ id: 'b80a', phase: 'verify-blackbox', status: 'running', title: '[verify:behavior] acme/api#80', pr: pr(80), parents: ['i80a'], at: 2, active_duration_seconds: 100, elapsed_seconds: 110 }),
  c({ id: 'i80', phase: 'implement', title: '[build] Retries fix', pr: pr(80), at: 3, active_duration_seconds: 600, elapsed_seconds: 700 }),
  c({ id: 'd80', phase: 'verify-diff', status: 'running', title: '[verify:code] acme/api#80', pr: pr(80), parents: ['i80'], at: 4, active_duration_seconds: 30, elapsed_seconds: 40 }),
  c({ id: 'b80', phase: 'verify-blackbox', status: 'running', title: '[verify:behavior] acme/api#80', pr: pr(80), parents: ['i80'], at: 4, active_duration_seconds: null, elapsed_seconds: 45 }),
  c({ id: 'i81', phase: 'implement', status: 'running', title: '[build] Key store', pr: pr(81), at: 5, active_duration_seconds: 0, elapsed_seconds: 5 }),
]
const CANON: Readonly<Record<string, string>> = { implement: 'build', 'verify-diff': 'verify-code', 'verify-blackbox': 'verify-behavior' }
const CANONICAL = LEGACY.map(card => ({ ...card, phase: CANON[String(card['phase'])] ?? card['phase'] }))
const allDone = (cards: readonly Wire[]): Wire[] => cards.map(card => ({ ...card, status: 'done' }))
const U80 = 'pr:acme/api#80'
const U81 = 'pr:acme/api#81'

// --- fake clock: Date.now and setInterval / clearInterval -------------------------------------

interface FakeInterval { fn: () => void; ms: number }
const real = { now: Date.now, setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval }
let now = ANCHOR
let nextId = 1
const intervals = new Map<number, FakeInterval>()
const cleared: number[] = []

beforeEach(() => {
  now = ANCHOR
  intervals.clear()
  cleared.length = 0
  Date.now = () => now
  Object.assign(globalThis, {
    setInterval: (fn: () => void, ms: number) => { const id = nextId++; intervals.set(id, { fn, ms }); return id },
    clearInterval: (id: number) => { if (intervals.delete(id)) cleared.push(id) },
  })
})

afterEach(() => {
  for (const m of mounts.splice(0)) m.unmount()
  Date.now = real.now
  Object.assign(globalThis, { setInterval: real.setInterval, clearInterval: real.clearInterval })
})

/** Advance the fake clock by whole seconds, firing every live interval once per second. */
function advance(seconds: number): void {
  for (let i = 0; i < seconds; i++) {
    now += 1000
    for (const t of [...intervals.values()]) t.fn()
  }
}

// --- mounting -----------------------------------------------------------------------------------

const mounts: Mounted[] = []
interface Snapshot { cards: readonly unknown[]; anchor?: number; isError?: boolean }

function serve(s: Snapshot): void {
  env.queryData = {
    cards: { data: { cards: s.cards, workstreams: { [T]: { mode: 'feature', max_fix_rounds: 3, merged_prs: [] } } }, isLoading: false, isError: s.isError ?? false, dataUpdatedAt: s.anchor ?? ANCHOR },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
}

function mount(cards: readonly unknown[]): { m: Mounted; tree: unknown } {
  env.paneVisible = true
  serve({ cards })
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_t' })
  mounts.push(m)
  return { m, tree: expandDisclosures(m, m.render()) }
}

/** Advance, then re-render only what the tick dirtied (as React would). */
function tickTo(m: Mounted, seconds: number): unknown {
  advance(seconds)
  return m.renderDirty()
}

// --- surface readers ----------------------------------------------------------------------------

const unitNode = (tree: unknown, key: string): HostNode => unitByKey(tree, key)
const spineNode = (tree: unknown, key: string, node: string) => get(unitNode(tree, key), byAttr('data-node', node), `${key} ${node}`)
const buildDur = (tree: unknown, key: string) => normText(find(spineNode(tree, key, 'build'), byCls('fc-vf-meta'))?.node)
const cellDur = (tree: unknown, stage: string) => normText(find(spineNode(tree, U80, stage), byCls('fc-vf-cell-dur'))?.node)
const article = (tree: unknown, id: string) => get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`)
function rowDur(tree: unknown, id: string): [string, unknown] {
  const d = get(article(tree, id), byCls('fc-sb-dur'), `${id} duration`)
  return [normText(d), d.props['title']]
}
const drawerField = (tree: unknown, id: string, field: string) => normText(get(article(tree, id), byAttr('data-field', field), `${id} ${field}`))
const histDur = (tree: unknown, id: string) => normText(get(get(tree, n => n.props['className'] === 'fc-sb-hrow' && n.props['data-id'] === id, `hist ${id}`), byCls('fc-sb-dur')))

function spineView(tree: unknown) {
  return { build80: buildDur(tree, U80), build81: buildDur(tree, U81), code: cellDur(tree, 'code'), behavior: cellDur(tree, 'behavior') }
}

const activeIntervals = () => [...intervals.values()]

for (const [era, CARDS] of [['legacy', LEGACY], ['canonical', CANONICAL]] as const) {
  describe(`running card timers tick every second (${era} phases)`, () => {
    test('spine: Build (from 0s), Code and Behavior cells tick; a done Build stays static', () => {
      const { m, tree } = mount(CARDS)
      expect(spineView(tree)).toEqual({ build80: '10m 0s', build81: '0s', code: '30s', behavior: '45s' })
      const label = spineNode(tree, U81, 'build')
      expect(find(label, byAttr('data-stage', 'build'))?.node.props['aria-label']).toBe('Build Running, 0s')
      const t1 = tickTo(m, 1)
      expect(spineView(t1)).toEqual({ build80: '10m 0s', build81: '1s', code: '31s', behavior: '46s' })
      const t3 = tickTo(m, 2)
      expect(spineView(t3)).toEqual({ build80: '10m 0s', build81: '3s', code: '33s', behavior: '48s' })
      // The screen-reader label stays on the snapshot duration.
      expect(find(spineNode(t3, U81, 'build'), byAttr('data-stage', 'build'))?.node.props['aria-label']).toBe('Build Running, 0s')
    })

    test('card rows tick text and tooltip in stage popovers and the framing strip', () => {
      const { m, tree: t0 } = mount(CARDS)
      let tree = expandDisclosures(m, selectStage(m, t0, U80, 'code'))
      expect(rowDur(tree, 'd80')).toEqual(['30s', 'Active 30s · Wall 40s'])
      expect(rowDur(tree, 'def')).toEqual(['20s', 'Active 20s · Wall 25s'])
      tree = tickTo(m, 2)
      expect(rowDur(tree, 'd80')).toEqual(['32s', 'Active 32s · Wall 42s'])
      expect(rowDur(tree, 'def')).toEqual(['22s', 'Active 22s · Wall 27s'])
      tree = expandDisclosures(m, selectStage(m, tree, U80, 'behavior'))
      expect(rowDur(tree, 'b80')).toEqual(['47s', 'Active — · Wall 47s'])
      tree = expandDisclosures(m, selectStage(m, tree, U80, 'build'))
      expect(rowDur(tree, 'i80')).toEqual(['10m 0s', 'Active 10m 0s · Wall 11m 40s'])
      tree = tickTo(m, 5)
      expect(rowDur(tree, 'i80')).toEqual(['10m 0s', 'Active 10m 0s · Wall 11m 40s'])
    })

    test('the drawer Active and Wall fields tick for a running card only', () => {
      const { m, tree: t0 } = mount(CARDS)
      let tree = openDrawer(m, t0, 'd80')
      expect([drawerField(tree, 'd80', 'active'), drawerField(tree, 'd80', 'wall')]).toEqual(['30s', '40s'])
      tree = tickTo(m, 3)
      expect([drawerField(tree, 'd80', 'active'), drawerField(tree, 'd80', 'wall')]).toEqual(['33s', '43s'])
      tree = openDrawer(m, tree, 'b80')
      expect([drawerField(tree, 'b80', 'active'), drawerField(tree, 'b80', 'wall')]).toEqual(['—', '48s'])
      tree = openDrawer(m, tree, 'i80')
      tree = tickTo(m, 4)
      expect([drawerField(tree, 'i80', 'active'), drawerField(tree, 'i80', 'wall')]).toEqual(['10m 0s', '11m 40s'])
    })

    test('round history rows tick while running and stay static otherwise', () => {
      const { m, tree: t0 } = mount(CARDS)
      let tree = expandDisclosures(m, selectStage(m, t0, U80, 'history'))
      expect([histDur(tree, 'b80a'), histDur(tree, 'd80a'), histDur(tree, 'i80a')]).toEqual(['1m 40s', '50s', '5m 0s'])
      tree = tickTo(m, 2)
      expect([histDur(tree, 'b80a'), histDur(tree, 'd80a'), histDur(tree, 'i80a')]).toEqual(['1m 42s', '50s', '5m 0s'])
    })
  })
}

describe('pausing, re-anchoring and the shared interval', () => {
  test('one shared 1s interval serves every running timer and stops when none tick', () => {
    const { m } = mount(LEGACY)
    expect(activeIntervals().map(t => t.ms)).toEqual([1000])
    expect(cardClock.subscriberCount()).toBeGreaterThan(3)
    serve({ cards: allDone(LEGACY) })
    m.render()
    expect(activeIntervals()).toEqual([])
    expect(cardClock.subscriberCount()).toBe(0)
    expect(cleared.length).toBe(1)
    advance(5)
    const tree = expandDisclosures(m, m.render())
    expect(spineView(tree)).toEqual({ build80: '10m 0s', build81: '0s', code: '30s', behavior: '45s' })
  })

  test('hiding the pane, a refresh error or a missing anchor freezes at the snapshot with no interval', () => {
    const { m } = mount(LEGACY)
    tickTo(m, 3)
    env.paneVisible = false
    let tree = m.render()
    expect(activeIntervals()).toEqual([])
    expect(spineView(tree)).toEqual({ build80: '10m 0s', build81: '0s', code: '30s', behavior: '45s' })
    env.paneVisible = true
    tree = m.render()
    expect(activeIntervals().length).toBe(1)
    // Resuming catches up with the clock at once.
    expect(spineView(tree).build81).toBe('3s')
    serve({ cards: LEGACY, isError: true })
    tree = m.render()
    expect(activeIntervals()).toEqual([])
    expect(spineView(tree).code).toBe('30s')
    serve({ cards: LEGACY, anchor: 0 })
    tree = m.render()
    expect(activeIntervals()).toEqual([])
    advance(2)
    expect(spineView(m.render()).code).toBe('30s')
  })

  test('unmounting clears the interval and every subscription', () => {
    const { m } = mount(CANONICAL)
    expect(activeIntervals().length).toBe(1)
    m.unmount()
    expect(activeIntervals()).toEqual([])
    expect(cardClock.subscriberCount()).toBe(0)
  })

  test('a poll refresh re-anchors on the fresh snapshot without jumping back', () => {
    const { m } = mount(LEGACY)
    expect(spineView(tickTo(m, 5)).code).toBe('35s')
    // The 15s poll lands 500ms after the last tick with the server's newer durations.
    now += 500
    serve({ cards: LEGACY.map(card => (card['id'] === 'd80' ? { ...card, active_duration_seconds: 35, elapsed_seconds: 45 } : card)), anchor: now })
    let tree = m.render()
    expect(spineView(tree).code).toBe('35s')
    expect(activeIntervals().length).toBe(1)
    now -= 500
    tree = tickTo(m, 1)
    expect(spineView(tree).code).toBe('35s')
    tree = tickTo(m, 1)
    expect(spineView(tree).code).toBe('36s')
  })

  test('GET /cards keeps its 15s poll for running cards without live Mechanical Verification', () => {
    const { m } = mount(LEGACY)
    m.render()
    const q = env.queries.find(x => x.key[1] === 'workstreams')
    expect(q?.interval).toBe(CARDS_POLL_MS)
    expect(CARDS_POLL_MS).toBe(15000)
  })
})

describe('ticks re-render only the leaf timers', () => {
  const CONTAINERS = ['FactonioSidebar', 'LiveVisibleThreadCardsPane', 'ThreadCardsPane', 'Workstream', 'DeliveryUnit', 'UnitPipeline', 'UnitDetail', 'CardRow', 'CardDrawer', 'RoundHistoryGroup', 'HistRow']
  const counts = (m: Mounted) => Object.fromEntries([...CONTAINERS, 'CardDuration', 'CardRowDuration'].map(n => [n, m.renderCounts.get(n) ?? 0]))

  test('three 1s ticks re-render CardDuration / CardRowDuration and no container', () => {
    const { m, tree: t0 } = mount(LEGACY)
    let tree = openDrawer(m, expandDisclosures(m, selectStage(m, t0, U80, 'code')), 'd80')
    tree = m.renderDirty()
    const before = counts(m)
    for (const n of ['ThreadCardsPane', 'Workstream', 'DeliveryUnit', 'UnitPipeline', 'UnitDetail', 'CardRow', 'CardDrawer', 'CardDuration', 'CardRowDuration']) expect([n, before[n]! > 0]).toEqual([n, true])
    for (let i = 1; i <= 3; i++) tree = tickTo(m, 1)
    const after = counts(m)
    for (const n of CONTAINERS) expect([n, after[n]! - before[n]!]).toEqual([n, 0])
    expect(after['CardDuration']! - before['CardDuration']!).toBeGreaterThanOrEqual(3 * 4)
    expect(after['CardRowDuration']! - before['CardRowDuration']!).toBeGreaterThanOrEqual(3 * 2)
    // The re-rendered leaves land in the tree the containers still hold.
    expect(rowDur(tree, 'd80')).toEqual(['33s', 'Active 33s · Wall 43s'])
    expect([drawerField(tree, 'd80', 'active'), drawerField(tree, 'd80', 'wall')]).toEqual(['33s', '43s'])
    expect(spineView(tree)).toEqual({ build80: '10m 0s', build81: '3s', code: '33s', behavior: '48s' })
  })

  test('a static timer never re-renders on ticks', () => {
    const { m } = mount([...allDone(LEGACY).filter(card => card['id'] !== 'i81'), LEGACY[LEGACY.length - 1]!])
    m.renderDirty()
    const before = m.renderCounts.get('CardDuration') ?? 0
    for (let i = 0; i < 3; i++) tickTo(m, 1)
    // Only the running #81 Build timer re-renders: once per tick.
    expect((m.renderCounts.get('CardDuration') ?? 0) - before).toBe(3)
  })
})

describe('stacked lab rows tick per lane', () => {
  // #82: a high-Rigor Code Verification Panel (one done, two running lanes, one not started) beside a
  // standard-Rigor running Behavior Check.
  const lane = (id: string, vendor: string, o: Wire) => c({ id, phase: 'verify-code', panel_id: 'vp_82', panel_vendor: vendor, title: `[verify:code] ${vendor}`, pr: pr(82), parents: ['i82'], at: 2, ...o })
  const PANEL: readonly Wire[] = [
    c({ id: 'i82', phase: 'build', title: '[build] Panel', pr: pr(82), at: 1, active_duration_seconds: 90 }),
    lane('a82', 'anthropic', { provider: 'anthropic', model: 'claude-opus-5', verdict: 'pass', active_duration_seconds: 384 }),
    lane('o82', 'openai', { provider: 'openai-codex', model: 'gpt-6.1-sol', status: 'running', active_duration_seconds: 252, elapsed_seconds: 300 }),
    lane('g82', 'google', { provider: 'vertex', model: 'google/gemini-4-neon', status: 'running', active_duration_seconds: null, elapsed_seconds: 185 }),
    lane('q82', 'xai', { model: null, status: 'ready', elapsed_seconds: 40 }),
    c({ id: 'b82', phase: 'verify-behavior', status: 'running', provider: 'openai', model: 'gpt-6', title: '[verify:behavior] acme/api#82', pr: pr(82), parents: ['i82'], at: 2, active_duration_seconds: 10 }),
  ]
  const rows = (tree: unknown) => ['code', 'behavior'].map(stage => findAll(spineNode(tree, 'pr:acme/api#82', stage), byCls('fc-vf-mark')).map(r => normText(r.node)))

  test('each running lane ticks its own timer; done and unstarted lanes stay static; containers never re-render', () => {
    const { m, tree } = mount(PANEL)
    expect(rows(tree)).toEqual([['claude-opus-5 ✓ 6m 24s', 'gemini-4-neon … 3m 5s', 'gpt-6.1-sol … 4m 12s', 'xai …'], ['gpt-6 … 10s']])
    m.renderDirty()
    const CONTAINERS = ['ThreadCardsPane', 'Workstream', 'DeliveryUnit', 'UnitPipeline']
    const before = Object.fromEntries(CONTAINERS.map(n => [n, m.renderCounts.get(n) ?? 0]))
    const durBefore = m.renderCounts.get('CardDuration') ?? 0
    let t = tree
    for (let i = 0; i < 3; i++) t = tickTo(m, 1)
    expect(rows(t)).toEqual([['claude-opus-5 ✓ 6m 24s', 'gemini-4-neon … 3m 8s', 'gpt-6.1-sol … 4m 15s', 'xai …'], ['gpt-6 … 13s']])
    for (const n of CONTAINERS) expect([n, (m.renderCounts.get(n) ?? 0) - before[n]!]).toEqual([n, 0])
    // Only the three running lane timers (openai, google, Behavior) re-render, never the static lanes.
    expect((m.renderCounts.get('CardDuration') ?? 0) - durBefore).toBe(3 * 3)
  })
})

describe('unstarted cards never show their wall-clock age', () => {
  test('a todo framing ledger row reads waiting and a todo card row reads —; tooltips keep Active — · Wall', () => {
    const { m, tree: t0 } = mount([
      c({ id: 'udef', phase: 'define', status: 'todo', title: '[define] spec', at: 0, elapsed_seconds: 43 }),
      c({ id: 'ui', phase: 'implement', status: 'done', title: '[build] x', pr: pr(90), at: 1, active_duration_seconds: 60, elapsed_seconds: 70 }),
      c({ id: 'ud', phase: 'verify-diff', status: 'todo', title: '[verify:code] acme/api#90', pr: pr(90), parents: ['ui'], at: 2, elapsed_seconds: 43 }),
    ])
    expect(rowDur(t0, 'udef')).toEqual(['waiting', 'Active — · Wall 43s'])
    const tree = expandDisclosures(m, selectStage(m, t0, 'pr:acme/api#90', 'code'))
    expect(rowDur(tree, 'ud')).toEqual(['—', 'Active — · Wall 43s'])
    expect(rowDur(tickTo(m, 3), 'udef')).toEqual(['waiting', 'Active — · Wall 43s'])
  })

  test('an unstarted round-history row reads —', () => {
    const { m, tree: t0 } = mount([
      c({ id: 'h1', phase: 'implement', title: '[build] x', pr: pr(91), at: 1, active_duration_seconds: 60 }),
      c({ id: 'hd', phase: 'verify-diff', verdict: 'reject', title: '[verify:code] acme/api#91', pr: pr(91), parents: ['h1'], at: 2, active_duration_seconds: 50 }),
      c({ id: 'hb', phase: 'verify-blackbox', status: 'todo', title: '[verify:behavior] acme/api#91', pr: pr(91), parents: ['h1'], at: 2, elapsed_seconds: 43 }),
      c({ id: 'h2', phase: 'implement', status: 'running', title: '[build] y', pr: pr(91), parents: ['hd'], at: 3, active_duration_seconds: 5, elapsed_seconds: 6 }),
    ])
    const tree = expandDisclosures(m, selectStage(m, t0, 'pr:acme/api#91', 'history'))
    expect([histDur(tree, 'hb'), histDur(tree, 'hd')]).toEqual(['—', '50s'])
  })
})
