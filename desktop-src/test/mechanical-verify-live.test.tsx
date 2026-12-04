// Sidebar always-visible Mechanical Verification: live / final timers, hook popover and the pre-verify badge.
//
// Renders the sidebar pane with a pinned `Date.now` and a recording `setInterval`, and checks: the
// stage shows `Queued` before any run and after a Retry reset, `Running` with live stage / check group /
// hook timers and the calm amber slow highlight while a live run executes, final durations once
// finished (omitted on older backends), the read-only per-hook list, the `Queued` / `Verifying`
// header badge, the 1s clock + 3s poll only while a live run is visible, and the token-only styles.
import { afterAll, beforeAll, describe, expect, test } from 'bun:test'
import type { HostNode, Mounted } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, hasCls, makeStorage, mountPane, must, normText, selectStage, unitByKey } from './harness'
import { STYLES } from '../styles/styles'

type Rec = Record<string, unknown>
const T = 'acme-api-live'
const NOW_MS = Date.parse('2027-03-01T00:10:00Z')
const at = (s: number) => Date.parse('2027-03-01T00:00:00Z') / 1000 + s
const ago = (sec: number) => new Date(NOW_MS - sec * 1000).toISOString()
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Rec & { at?: number }): Rec => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const hook = (o: Rec = {}): Rec => ({ name: 'ruff-static', kind: 'static_check', optional: false, status: 'pass', started_at: null, duration_s: 3, timeout_s: 120, ...o })
const liveGate = (o: Rec): Rec => ({
  decision_id: null, live: true, ts: ago(138), started_at: ago(138), updated_at: ago(1), repo: 'acme/api', repo_slug: 'acme-api', target_mode: 'pr', branch: null,
  base_branch: 'main', head_sha: 'abcdef0123', status: 'running', ok: false, harness_present: true, mechanical_checks: 'running', formal_spec: 'queued',
  ci_gate: { policy: 'auto', required: false, status: 'queued' }, gate_loosening: false, formal_in_sync: true, blackbox_mode: null,
  counts: { harness_passed: 5, harness_total: 7 }, duration_s: null,
  check_groups: { harness: { state: 'running', started_at: ago(138), duration_s: null }, formal: { state: 'queued', started_at: null, duration_s: null }, ci: { state: 'queued', started_at: null, duration_s: null } },
  check_group_durations: { harness: null, formal: null, ci: null },
  hooks: [
    hook(),
    hook({ name: 'mutation-core-with-a-very-long-public-hook-name', kind: 'mutation', status: 'running', started_at: ago(95), duration_s: null, timeout_s: 180 }),
    hook({ name: 'compileall', status: 'running', started_at: ago(10), duration_s: null, timeout_s: 120 }),
    hook({ name: 'mypy-core', status: 'pending', duration_s: null }),
  ],
  ...o,
})
const doneGate = (o: Rec): Rec => ({
  decision_id: 'd_aaaaaaaaaaaa', live: false, ts: '2027-03-01T00:05:00Z', repo: 'acme/api', repo_slug: 'acme-api', target_mode: 'pr', branch: null,
  base_branch: 'main', head_sha: 'ABCDEF0123456789', status: 'pass', ok: true, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true, blackbox_mode: null,
  counts: { harness_passed: 3, harness_total: 3 }, duration_s: 138.4, check_group_durations: { harness: 96, formal: 42, ci: null },
  hooks: [hook({ duration_s: 300, timeout_s: 60 }), hook({ name: 'panel-consensus-formal', kind: 'formal_spec', duration_s: 42 })],
  ...o,
})

const cards = [
  c({ id: 'q1', phase: 'implement', title: '[implement] pre-verify', pr: pr(140), at: 1 }),
  c({ id: 'l1', phase: 'implement', title: '[implement] live', pr: pr(142), at: 2 }),
  c({ id: 'p1', phase: 'implement', title: '[implement] passed', pr: pr(139), at: 3 }),
  c({ id: 'p2', phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] passed', pr: pr(139), parents: ['p1'], at: 400 }),
  c({ id: 'p3', phase: 'verify-blackbox', verdict: 'pass', title: '[verify-blackbox] passed', pr: pr(139), parents: ['p1'], at: 401 }),
  c({ id: 'g1', phase: 'implement', title: '[implement] legacy', pr: pr(137), at: 4 }),
  c({ id: 'r1', phase: 'implement', title: '[implement] retry', pr: pr(143), at: 5 }),
  c({ id: 'r2', phase: 'verify-diff', verdict: 'reject', title: '[verify-diff] retry', pr: pr(143), parents: ['r1'], at: 310 }),
  c({ id: 'r3', phase: 'implement', title: '[implement] retry again', pr: pr(143), parents: ['r1'], at: 320 }),
]
const gates = [
  liveGate({ pr_number: 142 }),
  doneGate({ pr_number: 139 }),
  doneGate({ pr_number: 137, decision_id: 'd_bbbbbbbbbbbb', duration_s: null, check_group_durations: undefined, hooks: undefined }),
  doneGate({ pr_number: 143, decision_id: 'd_cccccccccccc', status: 'fail', mechanical_checks: 'fail' }),
]
const UNITS = { pre: 140, live: 142, passed: 139, legacy: 137, retry: 143 } as const
type UnitName = keyof typeof UNITS

// --- views -----------------------------------------------------------------------------------------

const textOf = (n: HostNode, k: string): string | null => {
  const h = find(n, byCls(k))
  return h ? normText(h.node) : null
}
const slowOf = (n: HostNode) => n.props['data-slow'] ?? null
const hasCue = (n: HostNode) => find(n, byCls('fc-vf-slow-cue')) !== null

function stageView(u: HostNode) {
  const s = must(find(u, hasCls('fc-vf-checks')), 'Mechanical Verification stage').node
  return {
    status: s.props['data-status'], tone: s.props['data-tone'], running: s.props['data-running'] ?? null, slow: slowOf(s),
    pill: textOf(s, 'fc-vf-ck-pill'), meta: textOf(s, 'fc-vf-meta'), sweeps: findAll(s, n => /sweep/.test(String(n.props['className'] ?? ''))).length,
    // Spine nodes (each with its Raster Scan count) and each cell's cue: a Raster Scan or its static icon.
    nodes: findAll(s, byCls('fc-vf-node')).filter(h => h.anc.at(-1) === s).map(h => findAll(h.node, byCls('fc-mtx')).length),
    icons: findAll(s, byCls('fc-vf-ck')).map(({ node: h }) => (find(h, byCls('fc-mtx')) ? 'mtx' : find(h, byCls('fc-sb-i'))?.node.props['data-icon'] ?? null)),
    label: must(find(s, byAttr('data-action', 'select-stage')), 'stage trigger').node.props['aria-label'],
    cells: findAll(s, byCls('fc-vf-ck')).map(({ node: h }) => [h.props['data-check'], h.props['data-state'], textOf(h, 'v'), textOf(h, 'fc-vf-ck-dur'), slowOf(h)]),
  }
}

function popView(u: HostNode) {
  const d = must(find(u, byCls('fc-sb-detail')), 'detail strip').node
  const list = find(d, byCls('fc-vf-hooks'))
  return {
    stage: d.props['data-stage'], title: textOf(d, 'fc-sb-detail-t'),
    rows: findAll(d, byCls('fc-vf-ck-row')).map(({ node: h }) => [h.props['data-check'], h.props['data-state'], textOf(h, 'fc-vf-ck-row-val'), slowOf(h), hasCue(h)]),
    subs: findAll(d, byCls('fc-vf-ck-row-sub')).map(h => normText(h.node)),
    groups: findAll(d, byCls('fc-vf-ck-row-main')).map(({ node: g }) => ['fc-vf-ck-row-name', 'fc-vf-slow-cue', 'fc-vf-ck-row-val'].filter(k => find(g, byCls(k)) !== null)),
    hooksHeading: textOf(d, 'fc-vf-hooks-h'),
    hooksList: list ? [list.node.type, list.node.props['aria-label']] : null,
    hooks: findAll(d, byCls('fc-vf-hook')).map(({ node: h }) => [h.type, h.props['data-state'], textOf(h, 'fc-vf-hook-name'), textOf(h, 'fc-vf-hook-dur'), slowOf(h), hasCue(h)]),
    sha: textOf(d, 'fc-sb-detail-sha'),
    buttons: findAll(d, n => n.type === 'button').map(h => h.node.props['data-action']),
  }
}

function unitView(u: HostNode) {
  const b = must(find(u, byCls('fc-sb-badge')), 'unit badge').node
  return {
    head: [b.props['data-tone'] ?? null, normText(b), u.props['data-state'], u.props['data-open']],
    stage: stageView(u),
    pop: popView(u),
    aria: String(must(find(u, byCls('fc-vf')), 'spine').node.props['aria-label']),
  }
}

// --- rendering ---------------------------------------------------------------------------------------

const intervals: number[] = []
const cleared: number[] = []
const realNow = Date.now
const realSetInterval = globalThis.setInterval
const realClearInterval = globalThis.clearInterval

function mountWith(g: Rec[]): Mounted {
  env.queryData = {
    cards: { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: g } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const cardsIntervals = () => env.queries.filter(q => q.key[1] === 'workstreams').map(q => q.interval)
const key = (n: number) => `pr:acme/api#${n}`

interface Rendered {
  order: unknown[]
  queries: unknown[]
  intervals: number[]
  units: Record<UnitName, ReturnType<typeof unitView>>
  preOpened: string[]
  after: { queries: unknown[]; intervals: number[]; cleared: number[] }
  hidden: { queries: unknown[]; intervals: number[] }
}

function spineOrder(tree: unknown): unknown[] {
  const spine = must(find(unitByKey(tree, key(140)), byCls('fc-vf')), 'spine').node
  const top = (n: HostNode) => String(n.props['className'] ?? '').split(' ')[0] === 'fc-vf-stage'
  return findAll(spine, top).filter(h => !h.anc.some(top)).map(h => h.node.props['data-node'])
}

function renderAll(): Rendered {
  const m = mountWith(gates)
  let tree = m.render()
  tree = expandDisclosures(m, tree)
  const order = spineOrder(tree)
  const queries = cardsIntervals()
  const ticks = [...intervals]
  const units = {} as Record<UnitName, ReturnType<typeof unitView>>
  for (const [name, n] of Object.entries(UNITS) as [UnitName, number][]) {
    tree = selectStage(m, tree, key(n), 'checks')
    units[name] = unitView(unitByKey(tree, key(n)))
  }
  tree = selectStage(m, tree, key(140), 'checks')
  fire(find(unitByKey(tree, key(140)), n => n.props['data-action'] === 'toggle-check-group' && n.props['data-check'] === 'formal'))
  tree = m.render()
  const preOpened = popView(unitByKey(tree, key(140))).subs
  // Leaving the live run (the workstream no longer reports it) stops the clock and the fast poll.
  env.queryData['cards'] = { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: gates.slice(1) } } }, isLoading: false, isError: false }
  m.render()
  m.render()
  const after = { queries: cardsIntervals(), intervals: [...intervals], cleared: [...cleared] }
  // A hidden pane: no clock and no poll, even with a live run.
  intervals.length = 0
  env.paneVisible = false
  const h = mountWith(gates)
  h.render()
  h.render()
  const hidden = { queries: cardsIntervals(), intervals: [...intervals] }
  env.paneVisible = true
  return { order, queries, intervals: ticks, units, preOpened, after, hidden }
}

let r: Rendered

beforeAll(() => {
  Date.now = () => NOW_MS
  globalThis.setInterval = ((_fn: () => void, ms?: number) => { intervals.push(ms ?? 0); return intervals.length }) as unknown as typeof setInterval
  globalThis.clearInterval = ((id?: number) => { cleared.push(id ?? 0) }) as unknown as typeof clearInterval
  try {
    r = renderAll()
  } finally {
    Date.now = realNow
    globalThis.setInterval = realSetInterval
    globalThis.clearInterval = realClearInterval
  }
})

afterAll(() => {
  env.paneVisible = true
})

describe('rendered Mechanical Verification stage', () => {
  test('always sits between Build and the unified Verify card', () => {
    expect(r.order).toEqual(['build', 'checks', 'verify', 'gate'])
  })

  test('a pre-verify unit reads Queued with muted check groups and no timers', () => {
    const u = r.units.pre
    expect(u.head).toEqual([null, 'Queued', 'queued', 'true'])
    const s = u.stage
    expect([s.status, s.tone, s.running, s.slow, s.pill, s.meta, s.sweeps, s.nodes, s.icons]).toEqual(['queued', 'wait', null, null, 'Queued', null, 0, [], ['ring', 'ring']])
    expect(s.cells).toEqual([['harness', 'queued', 'Queued', null, null], ['formal', 'queued', 'Queued', null, null]])
    expect(u.aria).toContain('Mechanical Verification Queued')
    const p = u.pop
    expect([p.stage, p.title]).toEqual(['checks', 'Mechanical Verification · Queued'])
    expect(p.rows.map(row => row.slice(0, 3))).toEqual([['harness', 'queued', 'Queued'], ['formal', 'queued', 'Queued']])
    expect([p.hooksList, p.hooks, p.sha]).toEqual([null, [], null])
  })

  test('expanding a queued check group row reads Waiting to start', () => {
    // No queued check group starts expanded.
    expect(r.units.pre.pop.subs).toEqual([])
    expect(r.preOpened).toEqual(['Waiting to start'])
  })

  test('a live run reads Running with live timers and the Verifying badge', () => {
    const u = r.units.live
    expect(u.head).toEqual(['info', 'Verifying', 'running', 'true'])
    const s = u.stage
    expect([s.status, s.tone, s.running, s.pill, s.meta, s.sweeps, s.nodes]).toEqual(['running', 'run', 'true', 'Running', '2m 18s', 0, [1]])
    // The running Harness cell scans in place of its ring; the queued Formal cell keeps its static ring.
    expect(s.icons).toEqual(['mtx', 'ring'])
    // A running stage past 60s wears the calm amber highlight.
    expect(s.slow).toBe('true')
    expect(s.label).toBe('Mechanical Verification Running, 2m 18s, slow')
    expect(s.cells).toEqual([['harness', 'running', '5/7', '2m 18s', 'true'], ['formal', 'queued', 'Queued', null, null]])
    expect(u.aria).toContain('Mechanical Verification Running')
  })

  test('the live popover lists hooks with timers and slow cues', () => {
    const p = r.units.live.pop
    expect(p.title).toBe('Mechanical Verification · Running')
    expect(p.rows[0]).toEqual(['harness', 'running', '5/7 · 2m 18s', 'true', true])
    // Name, Slow cue and value share one wrapping group so a narrow pane reflows the timing, not the name.
    expect(p.groups[0]).toEqual(['fc-vf-ck-row-name', 'fc-vf-slow-cue', 'fc-vf-ck-row-val'])
    expect(p.hooksHeading).toBe('Hooks')
    expect(p.hooksList).toEqual(['ul', 'Mechanical Verification hooks'])
    expect(p.hooks).toEqual([
      ['li', 'pass', 'ruff-static', '3s', null, false],
      ['li', 'running', 'mutation-core-with-a-very-long-public-hook-name', '1m 35s', 'true', true],
      ['li', 'running', 'compileall', '10s', null, false],
      ['li', 'pending', 'mypy-core', null, null, false],
    ])
    expect(p.sha).toBe('Head abcdef0')
  })

  test('Mechanical Verification stays read-only', () => {
    const allowed = new Set(['toggle-check-group', 'close-detail', 'open-history'])
    for (const name of Object.keys(UNITS) as UnitName[]) {
      expect(r.units[name].pop.buttons.filter(b => !allowed.has(String(b)))).toEqual([])
    }
  })

  test('a finished run shows final durations and is never slow', () => {
    const u = r.units.passed
    expect(u.head.slice(0, 3)).toEqual(['ok', 'Passed', 'done'])
    const s = u.stage
    expect([s.status, s.running, s.slow, s.pill, s.meta, s.sweeps, s.nodes, s.icons]).toEqual(['pass', null, null, 'Passed', '2m 18s', 0, [], ['check', 'check']])
    expect(s.cells).toEqual([['harness', 'pass', '3/3', '1m 36s', null], ['formal', 'pass', 'Passed', '42s', null]])
    const p = u.pop
    expect(p.hooks.map(h => h.slice(1))).toEqual([['pass', 'ruff-static', '5m 0s', null, false], ['pass', 'panel-consensus-formal', '42s', null, false]])
    expect(p.rows.map(row => row[3])).toEqual([null, null])
  })

  test('an older backend without timings omits timers and hooks', () => {
    const u = r.units.legacy
    const s = u.stage
    expect([s.pill, s.meta, s.slow]).toEqual(['Passed', null, null])
    expect(s.cells.map(cell => cell[3])).toEqual([null, null])
    expect([u.pop.hooksList, u.pop.hooks]).toEqual([null, []])
    expect(u.pop.rows.map(row => row[2])).toEqual(['3/3', 'Passed'])
    expect(JSON.stringify(u)).not.toContain('—')
  })

  test('a Retry reset reads Queued without stale results or SHA', () => {
    const u = r.units.retry
    expect([u.stage.status, u.stage.pill, u.stage.meta]).toEqual(['queued', 'Queued', null])
    expect(u.pop.sha).toBeNull()
    expect(u.head[1]).toBe('Queued')
  })

  test('the 1s clock and 3s poll run only while a live run is visible', () => {
    expect(r.queries).toEqual([3000])
    expect(r.intervals).toEqual([1000])
    expect(r.after.queries).toEqual([15000])
    // Once idle the clock stops (its interval is cleared) and no new one starts.
    expect(r.after.intervals).toEqual([1000])
    expect(r.after.cleared).toEqual([1])
    expect(r.hidden.intervals).toEqual([])
    expect(r.hidden.queries).toEqual([false])
  })

  test('no barrier strings reach the checks surfaces', () => {
    const all = JSON.stringify(Object.values(r.units))
    expect(['holdout', 'stdout', 'command', '/tmp/'].filter(bad => all.includes(bad))).toEqual([])
  })
})

// --- styles ------------------------------------------------------------------------------------------

const CSS = STYLES.slice(STYLES.indexOf('/* Sidebar Signal Spine (DESIGN.md'))

/** All declarations of every rule whose selector list contains exactly `selector`. */
function rule(selector: string): string {
  const bodies: string[] = []
  for (const [, sels = '', body = ''] of CSS.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (sels.split(',').some(s => s.trim() === selector)) bodies.push(body)
  }
  if (bodies.length === 0) throw new Error(`missing rule ${selector}`)
  return bodies.join(' ')
}

describe('Mechanical Verification styles', () => {
  test('the slow highlight uses amber tokens without touching calm spine invariants', () => {
    expect(STYLES.includes('/* Sidebar Signal Spine (DESIGN.md')).toBe(true)
    expect(rule('.fc-vf-ck[data-slow="true"]')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-vf-hook[data-slow="true"]')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-vf-checks[data-slow="true"] .fc-vf-meta')).toContain('--fc-sb-warn-text')
    expect(rule('.fc-vf-checks')).not.toContain('background')
    expect(CSS).not.toContain('.fc-vf-checks[data-tone')
    expect(rule('.fc-sb .fc-vf-checks[data-slow="true"]')).not.toContain('background')
    expect(rule('.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks):not(.fc-vf-verify)')).toContain('border-style: dashed')
  })

  test('a slow run turns its stage tint, spine Raster Scan and slow cell Raster Scan amber; other cells stay blue', () => {
    // The slow stage retones itself, so its border tint and spine node (both `var(--fc-tone)`) inherit amber.
    expect(rule('.fc-sb .fc-vf-checks[data-slow="true"]')).toContain('--fc-tone: var(--fc-sb-warn)')
    expect(rule('.fc-vf-stage[data-running="true"]')).toContain('var(--fc-tone, var(--fc-sb-run))')
    expect(rule('.fc-mtx')).toContain('color: var(--fc-tone, var(--fc-sb-run))')
    // Cells pin their own colour: running / pending cells blue, the slow cell amber (declared last, same specificity).
    expect(rule('.fc-vf-ck[data-state="running"] .fc-mtx')).toContain('color: var(--fc-sb-run)')
    expect(rule('.fc-vf-ck[data-state="pending"] .fc-mtx')).toContain('color: var(--fc-sb-run)')
    expect(rule('.fc-vf-ck[data-slow="true"] .fc-mtx')).toContain('color: var(--fc-sb-warn)')
    expect(CSS.indexOf('.fc-vf-ck[data-slow="true"] .fc-mtx')).toBeGreaterThan(CSS.indexOf('.fc-vf-ck[data-state="running"] .fc-mtx'))
  })

  test('a slow stage turns its running and pending cell Raster Scans amber even when the cell itself is not slow', () => {
    // Class + attribute count: the stage-slow selectors must outrank the blue running / pending cell pins.
    const weight = (sel: string) => (sel.match(/[.[]/g) ?? []).length
    for (const state of ['running', 'pending']) {
      const slowSel = `.fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="${state}"] .fc-mtx`
      const runSel = `.fc-vf-ck[data-state="${state}"] .fc-mtx`
      expect(rule(slowSel)).toContain('color: var(--fc-sb-warn)')
      expect(rule(slowSel)).not.toContain('--fc-sb-run')
      expect(weight(slowSel)).toBeGreaterThan(weight(runSel))
    }
    // Queued and finished cells keep their static icons: no stage-slow rule retones them.
    expect(CSS).not.toContain('.fc-vf-checks[data-slow="true"] .fc-vf-ck[data-state="queued"]')
    expect(CSS).not.toMatch(/\.fc-vf-checks\[data-slow="true"\] \.fc-vf-ck \.fc-sb-i/)
  })

  test('the hook list is compact, scrollable and ellipsizes long names', () => {
    const hooks = rule('.fc-vf-hooks')
    for (const decl of ['max-height: 180px', 'overflow-y: auto', 'list-style: none']) expect(hooks).toContain(decl)
    const name = rule('.fc-vf-hook-name')
    for (const decl of ['min-width: 0', 'text-overflow: ellipsis', 'overflow: hidden']) expect(name).toContain(decl)
    expect(rule('.fc-vf-hook-dur')).toContain('flex: none')
    expect(rule('.fc-vf-slow-cue')).toContain('flex: none')
    expect(rule('.fc-vf-ck-dur')).toContain('tabular-nums')
  })

  test('a narrow popover wraps check group timing below the name instead of truncating it', () => {
    const main = rule('.fc-vf-ck-row-main')
    for (const decl of ['flex: 1 1 auto', 'min-width: 0', 'flex-wrap: wrap']) expect(main).toContain(decl)
    const name = rule('.fc-vf-ck-row-name')
    expect(name).toContain('flex: 0 0 auto')
    expect(name).not.toContain('flex: 0 1')
    expect(name).toContain('max-width: 100%')
    expect(rule('.fc-vf-ck-row-val')).toContain('margin-left: auto')
  })

  test('CSS stays token-only', () => {
    expect(CSS).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(CSS).not.toMatch(/\b(rgb|rgba|hsl|hsla)\(/)
  })
})
