// Decision History on the /factonio Decisions tab (TrailSection): query keys and polling, loading,
// signal presets / search / grouped phase filter, rows, importance and evidence pills, the evidence
// inspector and supersession chain, filters and no-match, Build vocabulary, jump-to-correction, the
// audit attention banner, routine folding, the Log Human Decision modal, empty / error states and the
// `?workstream=` deep link. Ported from the Python TestDesktopPlugin `test_trail_dashboard_*` suite.
import { afterAll, afterEach, beforeAll, describe, expect, test } from 'bun:test'
import type { QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'
import type { FakeQueryClient, Hit, HostNode, QueryResult, RestCall, RestHandler } from './harness'
import { Hooks, byAttr, deferred, env, expand, find, findAll, fire, get, hasCls, makeClient, normText, registerPlugin, tick, walk } from './harness'

type Rec = Record<string, unknown>

// --- fixtures (the approved design/preview.html sample ledger, API order: newest first) ----------

const W2 = 'omnim-ai-factonio-wave-2-watchdog-liveness'
const ACME_T = 'acme-api-i42'
const dec = (o: Rec): Rec => ({ workstream: W2, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const TRAIL: Rec[] = [
  dec({ id: 'd_f012c8a47b99', ts: '2026-11-25T16:40:00.000000Z', phase: 'merge', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'pr_merged', why: 'Squash-merged PR #12 after GraphQL readback confirmed all four gate tiers green.', evidence: { pr_number: 12, head_sha: '5d178304', tests_passed: 114 }, result: 'merged' }),
  dec({ id: 'd_7e30f91b5c04', ts: '2026-11-25T16:25:00.000000Z', phase: 'escape', card_id: 't_1658b10a', actor: 'orchestrator', decision: 'escape_gap_opened', why: 'A liveness bug from #9 reached main despite a passing verify.', evidence: { escaped_from: 'omnim-ai/factonio#9', card_id: 't_1658b10a' }, result: 'recorded' }),
  dec({ id: 'd_c4f08e2a91b7', ts: '2026-11-25T16:12:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'verify_carryover', why: 'Reused the prior verify-diff pass after git patch-id matched the unchanged hunks.', evidence: { pr_number: 12, head_sha: '5d178304', patch_id: '91e4f0a2c7b1', tests_passed: 114, tests_failed: 0 }, result: 'pass', supersedes_id: 'd_9a1e4c0b2f31' }),
  dec({ id: 'd_2d67a4e8f012', ts: '2026-11-25T15:58:00.000000Z', phase: 'watchdog', card_id: 't_caf57a3b', actor: 'watchdog', decision: 'stall_detected', why: 'Worker 48219 is alive but has made no side effect for 27 minutes.', evidence: { card_id: 't_caf57a3b', worker_pid: 48219, side_effect_age_s: 1620 }, result: 'stalled' }),
  dec({ id: 'd_9a1e4c0b2f31', ts: '2026-11-25T15:41:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'change_gate_wait', why: 'Held the PR gate: e2e-linux failed once on a known-flaky timeout.', evidence: { pr_number: 12, head_sha: '5d178304', failing_check: 'e2e-linux', nested: { a: 1 } }, result: 'inconclusive', superseded_by: ['d_c4f08e2a91b7'], is_superseded: true }),
  dec({ id: 'd_11aa82b90c3e', ts: '2026-11-25T15:02:00.000000Z', workstream: ACME_T, repo_slug: 'acme-api', phase: 'implement', card_id: 't_77d0e3a1', actor: 'worker', decision: 'spawn_implement', why: 'Spawned the implement worker for issue #42.', evidence: { card_id: 't_77d0e3a1', pr_number: 7 }, result: 'spawned' }),
  dec({ id: 'd_6f19b3d28e45', ts: '2026-11-25T14:38:00.000000Z', phase: 'design', card_id: 't_8bee4979', actor: 'human', decision: 'design_approved', why: 'Approved the Decision Trail UI.', evidence: { card_id: 't_8bee4979', design_provider: 'claude-design' }, result: 'approved' }),
  dec({ id: 'd_4b81e2c0a119', ts: '2026-11-25T14:05:00.123456Z', phase: 'define', card_id: 't_5a2c91e0', actor: 'worker', decision: 'attack_the_premise_pivot', why: 'Pivoted to a dedicated append-only trail.db.', evidence: { card_id: 't_5a2c91e0', rejected: 'kanban.db table' }, result: 'pivot' }),
]
const TRAIL_SUMMARY = { total: 8, active: 7, superseded: 1, by_phase: {}, by_actor: {}, by_workstream: { [W2]: 7, [ACME_T]: 1 }, latest_ts: TRAIL[0]?.['ts'] }
const TRAIL_DATA = { decisions: TRAIL, summary: TRAIL_SUMMARY, filters: { workstream: null, repo: null, phase: null, card_id: null, limit: 200 } }
const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const repo = (slug: string, full: string, o: Rec): Rec => ({
  slug, repo: full, forge: 'github', host: null, url: `https://github.com/${full}`, path: `/home/tozes/dev/${slug}`, max_retries: 3, design_provider: null, design_approval: null,
  effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, ...o,
})
const TRAIL_REPOS = [
  repo('omnim-ai-factonio', 'omnim-ai/factonio', { default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', generated_rebuild_command: null }),
  repo('acme-api', 'acme/api', { default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_approval: 'auto', has_required_checks: true }),
]
const AUDIT_CLEAN = { ok: true, clean: true, inspected: 8, active_inspected: 7, counts: {}, findings: [], filters: {} }
const AUDIT_FINDINGS = {
  ok: true, clean: false, inspected: 8, active_inspected: 7, counts: { gate_loosening: 1, missing_evidence: 1, weak_evidence: 1 }, filters: {},
  findings: [
    { kind: 'gate_loosening', decision_id: 'd_f012c8a47b99', severity: 'high', message: 'A required hook was removed without a human countersign.' },
    { kind: 'missing_evidence', decision_id: 'd_9a1e4c0b2f31', message: 'change_gate_wait carries no head_sha proof.' },
    { kind: 'weak_evidence', decision_id: 'd_6f19b3d28e45', message: 'See holdout/scenario-3.md for the proof.' },
    { kind: 'unknown_kind', decision_id: 'd_4b81e2c0a119', message: 'dropped' },
  ],
}
const SMOOTH_CENTER = { block: 'center', behavior: 'smooth' }

// --- query routing --------------------------------------------------------------------------------

type QueryOpts = UseQueryOptions<unknown>
type Route = (opts: QueryOpts) => QueryResult
interface TrailQuery { readonly key: QueryKey; readonly interval: number | null; readonly fn: QueryOpts['queryFn'] }

/** Every `['factonio', 'trail', …]` query with its `refetchInterval` (the harness log drops it). */
const trailLog: TrailQuery[] = []
const result = (o: Rec): QueryResult => o as QueryResult
const ok = (data: unknown): QueryResult => result({ data, isLoading: false, isError: false })
const LOADING = result({ data: undefined, isLoading: true, isError: false })
const isAudit = (key: QueryKey) => key[2] === 'audit'
const isSignal = (key: QueryKey) => key.includes('signal')

const routeTrail = (trail: unknown, audit: unknown): Route => opts => {
  if (!isAudit(opts.queryKey)) return ok(trail)
  return audit instanceof Error ? result({ data: undefined, isLoading: false, isError: true, error: audit }) : ok(audit)
}

function setTrail(route: Route): void {
  env.queryData = {
    repos: ok({ repos: TRAIL_REPOS, defaults: REPO_DEFAULTS }),
    trail: opts => {
      const interval = typeof opts.refetchInterval === 'number' ? opts.refetchInterval : null
      trailLog.push({ key: opts.queryKey, interval, fn: opts.queryFn })
      return route(opts)
    },
  }
}

const sameKey = (a: QueryKey, b: QueryKey) => JSON.stringify(a) === JSON.stringify(b)
const queryBy = (...key: unknown[]): TrailQuery | null => trailLog.filter(q => sameKey(q.key, key)).at(-1) ?? null
const baseQuery = (): TrailQuery | null => trailLog.filter(q => !isAudit(q.key) && !isSignal(q.key)).at(-1) ?? null
const keyAndInterval = (q: TrailQuery | null) => (q === null ? null : { key: q.key, interval: q.interval })
const runQuery = async (q: TrailQuery | null): Promise<void> => {
  if (q === null) throw new Error('query not recorded')
  await q.fn({ queryKey: q.key, signal: new AbortController().signal })
}

// --- mounting the /factonio page on the Decisions tab ---------------------------------------------

type ScrollEntry = [string, unknown]

/** The harness `attachRefs`, but `scrollIntoView` calls land in `scrollLog`. */
function attachLoggingRefs(tree: unknown, focusLog: string[], scrollLog: ScrollEntry[]): void {
  walk(tree, n => {
    const ref = n.props['ref']
    if (ref === undefined || ref === null) return
    const name = n.props['role'] === 'dialog' ? 'dialog' : String(n.props['id'] ?? n.props['aria-label'] ?? normText(n))
    const el = {
      tag: n.type, name, disabled: n.props['disabled'] === true,
      focus: () => { focusLog.push(name) },
      scrollIntoView: (o?: unknown) => { scrollLog.push([name, o ?? null]) },
    }
    if (typeof ref === 'function') ref(el)
    else (ref as { current: unknown }).current = el
  })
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

interface Dash {
  readonly rests: RestCall[]
  readonly focusLog: string[]
  readonly scrollLog: ScrollEntry[]
  readonly client: FakeQueryClient
  /** The route hash the next `render()` sees. */
  hash: string
  setRest(h: RestHandler): void
  render(): unknown
}

const DECISIONS_HASH = '#/factonio?tab=decisions'
const activeTab = (tree: unknown): unknown => find(tree, byAttr('role', 'tabpanel'))?.node.props['data-tab'] ?? null

function mountDash(hash = DECISIONS_HASH): Dash {
  let restImpl: RestHandler = () => ({ ok: true })
  const { regs, rests } = registerPlugin({ rest: (p, o) => restImpl(p, o) })
  const page = regs.find(r => r.id === 'page')
  if (page?.render === undefined) throw new Error('page not registered')
  const pageRender = page.render
  const hooks = new Hooks()
  const client = makeClient()
  const focusLog: string[] = []
  const scrollLog: ScrollEntry[] = []
  const pass = () => {
    env.hooks = hooks
    env.client = client
    const tree = expand(pageRender())
    hooks.gc()
    attachLoggingRefs(tree, focusLog, scrollLog)
    hooks.flush()
    return tree
  }
  const m: Dash = {
    rests, focusLog, scrollLog, client, hash,
    setRest: h => { restImpl = h },
    // A routed tab applies in an effect (like React): render once more to show it.
    render: () => withLocation(m.hash, () => {
      const tree = pass()
      return activeTab(tree) === 'decisions' ? tree : pass()
    }),
  }
  return m
}

// --- reading the Decision Trail section ----------------------------------------------------------

const prop = (n: HostNode, k: string): unknown => n.props[k] ?? null
const opt = <T,>(h: Hit | null, f: (n: HostNode) => T): T | null => (h === null ? null : f(h.node))
const isType = (t: string) => (n: HostNode) => n.type === t
const isHostNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v && typeof (v as HostNode).type === 'string'

const section = (tree: unknown): HostNode => get(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h', 'Decision Trail section')
const inSec = (tree: unknown, pred: (n: HostNode) => boolean): Hit | null => find(section(tree), pred)
const rowHits = (tree: unknown): Hit[] => findAll(section(tree), hasCls('fc-dh-row'))
const rowIds = (tree: unknown): unknown[] => rowHits(tree).map(h => h.node.props['data-id'])
const rowHit = (tree: unknown, id: string): Hit => {
  const hit = find(section(tree), n => hasCls('fc-dh-row')(n) && n.props['data-id'] === id)
  if (hit === null) throw new Error(`row ${id} not found`)
  return hit
}

/** The `<h3>` title without the actor badge, and its raw-code tooltip. */
function rowTitle(main: HostNode): string {
  const kids = ([] as unknown[]).concat(get(main, isType('h3')).props['children'])
  return normText(kids.filter(k => !(isHostNode(k) && hasCls('fc-dh-actor')(k))))
}

const readChev = (main: HostNode) => {
  const c = get(main, byAttr('data-action', 'toggle-row'))
  return { expanded: c.props['aria-expanded'], controls: c.props['aria-controls'], label: c.props['aria-label'] }
}

const readPills = (main: HostNode) => findAll(main, n => hasCls('fc-chip')(n) && n.props['data-ev'] !== undefined)
  .map(({ node: p }) => ({ ev: p.props['data-ev'], text: normText(p), tone: prop(p, 'data-tone'), href: prop(p, 'href') }))

const readChain = (chain: HostNode) => {
  const btn = get(chain, byAttr('data-action', 'toggle-chain'))
  const items = findAll(chain, hasCls('fc-dh-chain-item')).map(({ node: i }) => ({ id: prop(i, 'data-id'), text: normText(i) }))
  return { text: normText(btn), expanded: btn.props['aria-expanded'], items }
}

function readKv(dl: HostNode) {
  const kv: Record<string, string> = {}
  for (const { node } of findAll(dl, isType('dd'))) kv[String(node.props['data-k'])] = normText(node)
  const order = findAll(dl, isType('dd')).flatMap(({ node }) => (hasCls('fc-dh-kv-sep')(node) ? ['|', String(node.props['data-k'])] : [String(node.props['data-k'])]))
  return { kv, order, labels: findAll(dl, isType('dt')).map(h => normText(h.node)) }
}

const readInsp = (insp: HostNode) => ({
  id: insp.props['id'],
  tabs: findAll(insp, n => n.type === 'button' && n.props['data-tab'] !== undefined).map(b => [b.node.props['data-tab'], b.node.props['aria-pressed']]),
  fields: opt(find(insp, hasCls('fc-dh-kv')), readKv),
  json: opt(find(insp, hasCls('fc-dh-json')), normText),
  copy: opt(find(insp, byAttr('data-action', 'copy-decision-id')), normText),
  supersede: find(insp, byAttr('data-action', 'supersede')) !== null,
})

const readRowMain = (main: HostNode) => {
  const res = get(main, hasCls('fc-dh-result'))
  return {
    datetime: get(main, isType('time')).props['dateTime'],
    phase: normText(get(main, hasCls('fc-dh-phase'))),
    actor: get(main, hasCls('fc-dh-actor')).props['data-actor'],
    title: rowTitle(main),
    rawTitle: get(main, isType('h3')).props['title'],
    result: normText(res),
    tone: prop(res, 'data-tone'),
    chev: readChev(main),
    pills: readPills(main),
  }
}

function readRow(h: Hit) {
  const r = h.node
  return {
    id: r.props['data-id'], domId: r.props['id'], importance: r.props['data-importance'], accent: prop(r, 'data-accent'), human: prop(r, 'data-human'),
    superseded: r.props['data-superseded'], flash: r.props['data-flash'], expanded: r.props['aria-expanded'],
    inFold: h.anc.some(hasCls('fc-dh-foldrows')),
    ...readRowMain(get(r, hasCls('fc-dh-main'))),
    chain: opt(find(r, hasCls('fc-dh-chain')), readChain),
    insp: opt(find(r, hasCls('fc-dh-insp')), readInsp),
  }
}

const row = (tree: unknown, id: string) => readRow(rowHit(tree, id))
const rows = (tree: unknown) => rowHits(tree).map(readRow)
const flashed = (tree: unknown) => rows(tree).filter(r => r.flash === 'true').map(r => [r.id, r.expanded])

const readSelect = (s: HostNode) => ({
  value: s.props['value'], set: s.props['data-set'], disabled: s.props['disabled'] === true,
  options: findAll(s, isType('option')).map(o => [o.node.props['value'], normText(o.node)]),
  groups: findAll(s, isType('optgroup')).map(g => [g.node.props['label'], findAll(g.node, isType('option')).map(o => [o.node.props['value'], normText(o.node), o.node.props['disabled'] === true])]),
})

function readBar(bar: HostNode) {
  const presets = findAll(bar, byAttr('data-action', 'preset')).map(h => h.node)
  const qIn = get(bar, byAttr('data-filter', 'q'))
  const sup = get(bar, byAttr('data-filter', 'sup'))
  return {
    disabled: bar.props['data-disabled'], role: bar.props['role'],
    presets: presets.map(p => ({ value: p.props['data-value'], pressed: p.props['aria-pressed'], disabled: p.props['disabled'] === true, text: normText(p) })),
    presetHints: Object.fromEntries(presets.map(p => [p.props['data-value'], prop(p, 'title')])),
    q: { value: qIn.props['value'], placeholder: qIn.props['placeholder'], disabled: qIn.props['disabled'] === true },
    selects: Object.fromEntries(findAll(bar, isType('select')).map(h => [String(h.node.props['data-filter']), readSelect(h.node)])),
    sup: { checked: sup.props['checked'], disabled: sup.props['disabled'] === true },
    meta: normText(get(bar, byAttr('data-field', 'shown'))),
  }
}
const bar = (tree: unknown) => readBar(must(inSec(tree, hasCls('fc-dh-bar')), 'filter bar').node)

function readAudit(box: HostNode) {
  const head = get(box, byAttr('data-action', 'toggle-audit'))
  return {
    head: normText(head), expanded: head.props['aria-expanded'],
    cats: findAll(box, n => n.props['data-kind'] !== undefined).map(h => [h.node.props['data-kind'], normText(h.node), h.node.props['data-tone']]),
    items: findAll(box, hasCls('fc-dh-audit-item')).map(h => ({ id: h.node.props['data-id'], text: normText(h.node) })),
  }
}
const audit = (tree: unknown) => opt(inSec(tree, hasCls('fc-dh-audit')), readAudit)
const auditClean = (tree: unknown) => opt(inSec(tree, byAttr('data-field', 'audit-clean')), normText)

const readBox = (box: HostNode) => ({
  kind: box.props['data-state'],
  title: normText(get(box, isType('h3'))),
  text: normText(box),
  chips: findAll(box, hasCls('fc-chip')).map(h => normText(h.node)),
  cmd: opt(find(box, n => n.props['className'] === 'fc-step-cmd'), normText),
  clear: opt(find(box, byAttr('data-action', 'clear')), b => ({ cls: b.props['className'], text: normText(b) })),
})
const box = (tree: unknown) => opt(inSec(tree, n => n.props['className'] === 'fc-trail-state'), readBox)
const live = (tree: unknown) => opt(inSec(tree, n => n.props['className'] === 'fc-trail-sr' && n.props['aria-live'] === 'polite'), normText)
const alert = (tree: unknown) => opt(inSec(tree, n => n.props['role'] === 'alert' && hasCls('fc-trail-alert')(n)), a => ({ text: normText(a), retry: find(a, byAttr('data-action', 'retry')) !== null }))
const logBtn = (tree: unknown) => opt(inSec(tree, byAttr('data-action', 'log-decision')), b => ({ text: normText(b), disabled: b.props['disabled'] === true }))
const modalId = (tree: unknown) => opt(inSec(tree, hasCls('fc-m')), n => n.props['data-modal'])

const readFold = (wrap: HostNode) => {
  const b = get(wrap, byAttr('data-action', 'toggle-fold'))
  return { key: wrap.props['data-fold'], expanded: b.props['aria-expanded'], text: normText(b), phase: normText(get(b, hasCls('fc-dh-phase'))), rows: findAll(wrap, hasCls('fc-dh-row')).map(r => r.node.props['data-id']) }
}
const folds = (tree: unknown) => findAll(section(tree), hasCls('fc-dh-foldwrap')).map(h => readFold(h.node))
const state = (tree: unknown) => section(tree).props['data-state']
const preset = (tree: unknown) => section(tree).props['data-preset']

function must<T>(v: T | null | undefined, what: string): T {
  if (v === null || v === undefined) throw new Error(`${what} missing`)
  return v
}

function propStrings(props: Rec, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(String(v))
  }
}

/** Every string a DOM serializer would emit: text nodes and string/number attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) for (const n of node) strings(n, out)
  else if (isHostNode(node)) propStrings(node.props, out)
  else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
  return out
}

// --- driving the Decision Trail ------------------------------------------------------------------

type Change = (e: { target: Rec }) => void
const change = (n: HostNode, target: Rec) => { (n.props['onChange'] as Change)({ target }) }
const select = (tree: unknown, filter: string, value: string) => change(get(section(tree), n => n.type === 'select' && n.props['data-filter'] === filter), { value })
const search = (tree: unknown, value: string) => change(get(section(tree), byAttr('data-filter', 'q')), { value })
const showSup = (tree: unknown, checked: boolean) => change(get(section(tree), byAttr('data-filter', 'sup')), { checked })
const action = (tree: unknown, a: string) => fire(inSec(tree, n => n.type === 'button' && n.props['data-action'] === a))
const pickPreset = (tree: unknown, v: string) => fire(inSec(tree, n => n.props['data-action'] === 'preset' && n.props['data-value'] === v))
const rowAction = (tree: unknown, id: string, a: string) => fire(find(rowHit(tree, id).node, byAttr('data-action', a)))
const settle = () => new Promise<void>(r => setTimeout(r, 300))

/** Patch a global for one test; `restoreGlobals` (afterEach) puts every one back. */
const restores: (() => void)[] = []
function patchGlobal(name: string, value: unknown): void {
  const prev = Object.getOwnPropertyDescriptor(globalThis, name)
  Object.defineProperty(globalThis, name, { value, configurable: true, writable: true })
  restores.push(() => {
    if (prev === undefined) Reflect.deleteProperty(globalThis, name)
    else Object.defineProperty(globalThis, name, prev)
  })
}

// Clock labels render in local time: pin UTC so the fixture times read as written.
const prevTz = process.env['TZ']
beforeAll(() => { process.env['TZ'] = 'UTC' })
afterAll(() => {
  if (prevTz === undefined) Reflect.deleteProperty(process.env, 'TZ')
  else process.env['TZ'] = prevTz
})
afterEach(() => {
  for (const r of restores.splice(0).reverse()) r()
  env.queryData = {}
  env.notifications.length = 0
  trailLog.length = 0
})

const populated = () => {
  setTrail(routeTrail(TRAIL_DATA, AUDIT_CLEAN))
  const m = mountDash()
  return { m, tree: m.render() }
}

// --- tests ---------------------------------------------------------------------------------------

describe('Decisions tab queries and placement', () => {
  test('base page polls; the signal page and audit summary never do; queries hit /trail and /trail/audit', async () => {
    setTrail(() => LOADING)
    const m = mountDash()
    const tree = m.render()
    expect(keyAndInterval(queryBy('factonio', 'trail', 200))).toEqual({ key: ['factonio', 'trail', 200], interval: 30000 })
    // Zero extra polling: the signal page and the audit summary refresh only on key change / invalidation.
    expect(keyAndInterval(queryBy('factonio', 'trail', 200, 'signal', 'key'))).toEqual({ key: ['factonio', 'trail', 200, 'signal', 'key'], interval: null })
    expect(keyAndInterval(queryBy('factonio', 'trail', 'audit', 'all'))).toEqual({ key: ['factonio', 'trail', 'audit', 'all'], interval: null })
    expect([...new Set(trailLog.filter(q => q.interval !== null).map(q => q.key.join('/')))]).toEqual(['factonio/trail/200'])
    m.rests.length = 0
    await runQuery(queryBy('factonio', 'trail', 200))
    await runQuery(queryBy('factonio', 'trail', 200, 'signal', 'key'))
    await runQuery(queryBy('factonio', 'trail', 'audit', 'all'))
    expect(m.rests.map(r => r.path)).toEqual(['/trail?limit=200', '/trail?limit=200&signal=key', '/trail/audit'])
    // The Decisions tab mounts only the Decision Trail (no KPIs, models or repos around it).
    expect(findAll(tree, isType('h2')).map(h => normText(h.node))).toEqual(['Decision Trail'])
  })
})

describe('Decision Trail loading state', () => {
  test('skeletons, a polite loading message and every control disabled', () => {
    setTrail(() => LOADING)
    const tree = mountDash().render()
    const s = section(tree)
    expect([s.props['data-state'], s.props['aria-busy'], s.props['data-preset']]).toEqual(['loading', 'true', 'key'])
    expect(s.props['aria-labelledby']).toBe('fc-trail-h')
    const h2 = get(s, isType('h2'))
    expect({ text: normText(h2), id: h2.props['id'] }).toEqual({ text: 'Decision Trail', id: 'fc-trail-h' })
    const sub = normText(get(s, hasCls('fc-sec-sub')))
    expect(sub).toBe('Append-only decision ledger. Key Decisions hides routine gate ticks; All folds consecutive runs.')
    expect(sub).not.toContain('folded')
    expect(findAll(s, hasCls('fc-dh-skel')).length).toBe(5)
    expect(find(s, n => n.props['className'] === 'fc-trail-sr' && normText(n) === 'Loading the Decision Trail…')).not.toBeNull()
    expect(find(s, hasCls('fc-dh-scroll'))).not.toBeNull()
    expect(normText(get(s, byAttr('data-field', 'total')))).toBe('– decisions')
    expect(auditClean(tree)).toBeNull()
    expect(logBtn(tree)?.disabled).toBe(true)
    const b = bar(tree)
    expect(b.disabled).toBe('true')
    expect(b.presets.every(p => p.disabled)).toBe(true)
    expect(b.q.disabled).toBe(true)
    expect(Object.values(b.selects).every(x => x.disabled)).toBe(true)
    expect(b.sup.disabled).toBe(true)
    expect(b.meta).toBe('Loading…')
    expect(rows(tree)).toEqual([])
    expect(alert(tree)).toBeNull()
  })

  test('preset tooltips match the subtitle and the routine-hidden meta', () => {
    const { m, tree } = populated()
    pickPreset(tree, 'all')
    expect(bar(m.render()).presetHints).toEqual({
      key: 'Key Decisions: hides routine gate ticks (counted as routine hidden).',
      attention: 'Flagged: only decisions that need attention.',
      all: 'All: shows routine gate ticks, folding consecutive same-day runs into expandable groups.',
    })
  })
})

describe('Decision Trail signal presets, search and grouped phase filter', () => {
  test('the filter bar: presets, search placeholder, grouped phases with counts, superseded meta', () => {
    const { tree } = populated()
    const b = bar(tree)
    expect(b.role).toBe('search')
    expect(b.presets.map(p => [p.value, p.pressed, p.text])).toEqual([['key', 'true', 'Key Decisions'], ['attention', 'false', 'Flagged 2'], ['all', 'false', 'All']])
    expect(b.q.placeholder).toBe('Search decision, why, card, PR, sha…')
    // 12 phases grouped into a compact <select>, never a 12-button wall; empty phases are disabled.
    const phase = must(b.selects['phase'], 'phase select')
    expect(phase.groups.map(g => g[0])).toEqual(['Delivery', 'Factory', 'Signals'])
    expect(phase.groups.flatMap(g => (g[1] as unknown[][]).map(o => o[0]))).toEqual(['define', 'design', 'build', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog'])
    expect(phase.groups[0]?.[1]).toContainEqual(['verify', 'verify (2)', false])
    expect(phase.groups[0]?.[1]).toContainEqual(['publish', 'publish (0)', true])
    expect(phase.options[0]).toEqual(['', 'All phases (8)'])
    expect(b.sup).toEqual({ checked: false, disabled: false })
    // Hidden superseded rows are accounted for in the count meta.
    expect(b.meta).toBe('7 shown · 1 superseded hidden')
  })

  test('Flagged keeps the attention wire value; All shows every active row; Show superseded opens chains', () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'attention')
    let tree = m.render()
    expect(rowIds(tree)).toEqual(['d_7e30f91b5c04', 'd_2d67a4e8f012'])
    expect(live(tree)).toBe('Flagged: 2 decisions shown.')
    expect(preset(tree)).toBe('attention')
    pickPreset(tree, 'all')
    tree = m.render()
    expect([rows(tree).length, preset(tree)]).toEqual([7, 'all'])
    showSup(tree, true)
    tree = m.render()
    expect(rowIds(tree)).toContain('d_9a1e4c0b2f31')
    const sup = row(tree, 'd_9a1e4c0b2f31')
    expect([sup.superseded, sup.title]).toEqual(['true', 'Merge Gate wait (superseded)'])
    expect(row(tree, 'd_c4f08e2a91b7').chain?.expanded).toBe('true')
  })

  test('search filters locally, then loads a debounced unpolled server page', async () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'all')
    let tree = m.render()
    search(tree, 'graphql')
    tree = m.render()
    expect(rowIds(tree)).toEqual(['d_f012c8a47b99'])
    await settle()
    m.render()
    const sq = queryBy('factonio', 'trail', 200, 'signal', 'all', 'q', 'graphql')
    expect(keyAndInterval(sq)).toEqual({ key: ['factonio', 'trail', 200, 'signal', 'all', 'q', 'graphql'], interval: null })
    m.rests.length = 0
    await runQuery(sq)
    // signal=all is the server default.
    expect(m.rests.map(r => r.path)).toEqual(['/trail?limit=200&q=graphql'])
  })

  test('a query naming holdout never matches and is not echoed back', () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'all')
    search(m.render(), 'holdout')
    const tree = m.render()
    expect([state(tree), rows(tree)]).toEqual(['filtered', []])
    expect(box(tree)?.chips).toEqual(['“[redacted]”'])
  })
})

describe('Decision Trail populated rows, importance and evidence', () => {
  test('header, day group, window footer and the default Key Decisions rows', () => {
    const { tree } = populated()
    const s = section(tree)
    expect([s.props['data-state'], s.props['aria-busy']]).toEqual(['populated', 'false'])
    expect(normText(get(s, byAttr('data-field', 'total')))).toBe('8 decisions')
    expect(auditClean(tree)).toBe('Audit clean')
    expect(audit(tree)).toBeNull()
    expect(logBtn(tree)).toEqual({ text: 'Log decision', disabled: false })
    const days = findAll(s, hasCls('fc-dh-day')).map(h => normText(h.node))
    expect(days.length).toBe(1)
    expect(days[0]).toMatch(/^(2026-11-25|Today · Nov 25|Yesterday · Nov 25) 7 decisions$/)
    expect(opt(find(s, hasCls('fc-dh-more')), normText)).toBe('Start of loaded window · server limit 200')
    // Superseded rows are hidden by default and nested under their correction instead.
    expect(rowIds(tree)).toEqual(['d_f012c8a47b99', 'd_7e30f91b5c04', 'd_c4f08e2a91b7', 'd_2d67a4e8f012', 'd_11aa82b90c3e', 'd_6f19b3d28e45', 'd_4b81e2c0a119'])
  })

  test('a merged row: humanized title, raw tooltip, tone, importance, ids and linked evidence pills', () => {
    const merged = row(populated().tree, 'd_f012c8a47b99')
    expect([merged.phase, merged.actor, merged.title, merged.rawTitle]).toEqual(['merge', 'orchestrator', 'PR merged', 'pr_merged'])
    expect([merged.result, merged.tone, merged.importance]).toEqual(['merged', 'ok', 'key'])
    expect(merged.domId).toBe('trail-d_f012c8a47b99')
    expect(merged.datetime).toBe('2026-11-25T16:40:00.000000Z')
    expect(merged.pills.map(p => [p.ev, p.text, p.tone, p.href])).toEqual([
      ['pr_number', 'PR #12', null, 'https://github.com/omnim-ai/factonio/pull/12'], ['head_sha', '5d17830', null, null], ['tests_passed', '114 pass', 'ok', null],
    ])
    expect(merged.chev).toEqual({ expanded: 'false', controls: 'insp-d_f012c8a47b99', label: 'Expand evidence for PR merged' })
  })

  test('at most 3 scan pills, the rest counted for the inspector; no workstream pill without a filter', () => {
    const tree = populated().tree
    expect(row(tree, 'd_c4f08e2a91b7').pills.map(p => p.text)).toEqual(['PR #12', '5d17830', 'patch-id 91e4f0a', '+2 more'])
    for (const r of rows(tree)) {
      expect([r.id, r.pills.filter(p => !['more', 'audit', 'superseded-by'].includes(String(p.ev))).length <= 3]).toEqual([r.id, true])
      expect(r.pills.map(p => p.ev)).not.toContain('workstream')
    }
  })

  test('+N more opens the inspector and never closes it', () => {
    const { m, tree: t0 } = populated()
    rowAction(t0, 'd_c4f08e2a91b7', 'show-more')
    let tree = m.render()
    expect(row(tree, 'd_c4f08e2a91b7').expanded).toBe('true')
    rowAction(tree, 'd_c4f08e2a91b7', 'show-more')
    tree = m.render()
    expect(row(tree, 'd_c4f08e2a91b7').expanded).toBe('true')
  })

  test('attention escapes and stalls carry the destructive accent; humans get the accent rail; Build vocabulary', () => {
    const tree = populated().tree
    const escape = row(tree, 'd_7e30f91b5c04')
    expect([escape.importance, escape.accent]).toEqual(['attention', 'bad'])
    const stall = row(tree, 'd_2d67a4e8f012')
    expect([stall.importance, stall.tone]).toEqual(['attention', 'bad'])
    expect(row(tree, 'd_6f19b3d28e45').human).toBe('true')
    expect(row(tree, 'd_4b81e2c0a119').tone).toBe('warn')
    const spawn = row(tree, 'd_11aa82b90c3e')
    expect(spawn.title).toBe('Spawn build')
    expect(spawn.pills[0]?.href).toBe('https://github.com/acme/api/pull/7')
  })

  test('the PR pill opens externally and never toggles the row', async () => {
    const opens: unknown[][] = []
    patchGlobal('window', { open: (...args: unknown[]) => { opens.push(args) } })
    const { tree } = populated()
    const hit = fire(inSec(tree, n => hasCls('fc-chip')(n) && n.type === 'a'))
    await tick()
    expect([hit.prevented, hit.stopped]).toEqual([true, true])
    expect(opens.map(a => a[0])).toEqual(['https://github.com/omnim-ai/factonio/pull/12'])
  })
})

describe('Decision Trail evidence inspector and chain', () => {
  test('Fields: evidence first, a hairline, then labelled record fields; JSON tab; Copy ID and Supersede', () => {
    const { m, tree: t0 } = populated()
    rowAction(t0, 'd_f012c8a47b99', 'toggle-row')
    let tree = m.render()
    const e = row(tree, 'd_f012c8a47b99')
    expect(e.expanded).toBe('true')
    expect(e.chev.label).toBe('Collapse evidence for PR merged')
    const insp = must(e.insp, 'inspector')
    expect(insp.id).toBe('insp-d_f012c8a47b99')
    expect(insp.tabs).toEqual([['fields', 'true'], ['json', 'false']])
    // `why` stays on the row, empty rows are omitted.
    const { kv, order, labels } = must(insp.fields, 'fields')
    expect(Object.keys(kv)).not.toContain('why')
    expect(kv['evidence.tests_passed']).toBe('114')
    expect(kv['decision']).toBe('pr_merged')
    const sep = order.indexOf('|')
    expect(sep).toBeGreaterThan(0)
    expect(order.slice(0, sep).every(k => k.startsWith('evidence.'))).toBe(true)
    expect(order.slice(sep + 1).some(k => k.startsWith('evidence.'))).toBe(false)
    expect(order[sep + 1]).toBe('id')
    expect(Object.values(kv)).not.toContain('—')
    expect(labels).toContain('Decision ID')
    expect(labels).toContain('Timestamp')
    expect(labels).not.toContain('ts')
    expect(insp.copy).toBe('Copy ID')
    expect(insp.supersede).toBe(true)
    fire(find(rowHit(tree, 'd_f012c8a47b99').node, n => n.props['data-tab'] === 'json'))
    tree = m.render()
    const json = must(row(tree, 'd_f012c8a47b99').insp, 'inspector')
    expect(json.tabs).toEqual([['fields', 'false'], ['json', 'true']])
    expect(json.json).toContain('"id": "d_f012c8a47b99"')
    expect(json.fields).toBeNull()
  })

  test('host-path evidence never shows in pills, the +N count, Fields or JSON (older backend)', () => {
    const HOSTY = dec({ id: 'd_0hostpath001', ts: '2026-11-25T16:50:00.000000Z', phase: 'design', card_id: 't_8bee4979', actor: 'human', decision: 'design_approved', why: 'Approved.', result: 'approved',
      evidence: { card_id: 't_8bee4979', design_doc: '/home/me/.hermes/plugin-data/factonio/runs/ws/design/DESIGN.md', acceptance_path: '~/x/acceptance.md', files: ['C:\\r\\verify.md', '.factonio/harness.json'], summary: 'agree... mostly', range: '3f80d2a..a0d89dd' } })
    setTrail(routeTrail({ ...TRAIL_DATA, decisions: [HOSTY, ...TRAIL] }, AUDIT_CLEAN))
    const m = mountDash()
    const r0 = row(m.render(), 'd_0hostpath001')
    expect(r0.pills.map(p => p.text).join(' | ')).not.toMatch(/home|plugin-data|acceptance\.md|C:/)
    expect(r0.pills.map(p => p.ev)).toEqual(['card_id', 'summary', 'range', 'more'])
    expect(r0.pills.at(-1)?.text).toBe('+1 more')
    rowAction(m.render(), 'd_0hostpath001', 'toggle-row')
    const fields = must(must(row(m.render(), 'd_0hostpath001').insp, 'inspector').fields, 'fields')
    expect(Object.keys(fields.kv).filter(k => k.startsWith('evidence.'))).toEqual(['evidence.card_id', 'evidence.files', 'evidence.summary', 'evidence.range'])
    expect(fields.kv['evidence.files']).toBe('[".factonio/harness.json"]')
    fire(find(rowHit(m.render(), 'd_0hostpath001').node, n => n.props['data-tab'] === 'json'))
    const json = must(must(row(m.render(), 'd_0hostpath001').insp, 'inspector').json, 'json')
    expect(json).toContain('3f80d2a..a0d89dd')
    expect(json).not.toMatch(/home|plugin-data|acceptance|C:/)
  })

  test('the supersession chain discloses the original next to its correction', () => {
    const { m, tree: t0 } = populated()
    expect(rows(t0)[2]?.chain?.expanded).toBe('false')
    rowAction(t0, 'd_c4f08e2a91b7', 'toggle-chain')
    const chain = must(row(m.render(), 'd_c4f08e2a91b7').chain, 'chain')
    expect([chain.text, chain.expanded]).toEqual(['Supersedes 1 prior decision · original → corrected', 'true'])
    expect(chain.items.map(i => i.id)).toEqual(['d_9a1e4c0b2f31'])
    expect(chain.items[0]?.text).toContain('Merge Gate wait — inconclusive (superseded)')
    expect(chain.items[0]?.text).toContain('→ corrected: pass at 5d17830')
  })

  test('selecting text inside a row never toggles it', () => {
    patchGlobal('getSelection', () => ({ toString: () => 'selected' }))
    const { m, tree } = populated()
    fire(find(rowHit(tree, 'd_7e30f91b5c04').node, hasCls('fc-dh-main')))
    expect(row(m.render(), 'd_7e30f91b5c04').expanded).toBe('false')
  })
})

describe('Decision Trail filters and no-match', () => {
  test('repository filter, no-match box with Clear filters, workstream filter', () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'all')
    select(m.render(), 'repo', 'acme-api')
    let tree = m.render()
    expect(rowIds(tree)).toEqual(['d_11aa82b90c3e'])
    const sel = bar(tree).selects
    expect([sel['repo']?.value, sel['repo']?.set]).toEqual(['acme-api', 'true'])
    // Counts respect the repo filter.
    expect(sel['phase']?.options[0]).toEqual(['', 'All phases (1)'])
    expect(rows(tree)[0]?.pills.filter(p => p.ev === 'workstream').map(p => p.text)).toEqual(['ws i42'])
    expect(live(tree)).toBe('1 decision shown.')
    select(tree, 'phase', 'merge')
    tree = m.render()
    expect([state(tree), rows(tree)]).toEqual(['filtered', []])
    expect(inSec(tree, hasCls('fc-dh-bar'))).not.toBeNull()
    const nm = must(box(tree), 'no-match box')
    expect(nm.title).toBe('No decisions match')
    expect(nm.chips).toEqual(['repository acme-api', 'phase merge'])
    expect(nm.text).toContain('8 decisions are loaded outside this view.')
    expect(nm.clear).toEqual({ cls: 'fc-btn fc-btn--primary', text: 'Clear filters' })
    fire(find(get(section(tree), n => n.props['className'] === 'fc-trail-state'), byAttr('data-action', 'clear')))
    tree = m.render()
    expect([rows(tree).length, preset(tree), bar(tree).selects['repo']?.value, live(tree)]).toEqual([7, 'all', '', 'Filters cleared.'])
    select(tree, 'workstream', W2)
    tree = m.render()
    expect(rows(tree).length).toBe(6)
    expect(rowIds(tree)).not.toContain('d_11aa82b90c3e')
  })
})

describe('Build vocabulary reads historical implement rows under the canonical build slug', () => {
  test('rows, filters and empty-state chips say build', () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'all')
    let tree = m.render()
    for (const needle of ['build', 'implement', 'Spawn build']) {
      search(tree, needle)
      tree = m.render()
      expect([needle, rowIds(tree).includes('d_11aa82b90c3e')]).toEqual([needle, true])
    }
    search(tree, '')
    tree = m.render()
    select(tree, 'phase', 'build')
    tree = m.render()
    expect(rowIds(tree)).toEqual(['d_11aa82b90c3e'])
    const phase = must(bar(tree).selects['phase'], 'phase select')
    expect(phase.value).toBe('build')
    expect(phase.options).toContainEqual(['build', 'build (1)'])
    expect(phase.options.map(o => String(o[1]).split(' (')[0])).not.toContain('implement')
    const pill = get(rowHit(tree, 'd_11aa82b90c3e').node, hasCls('fc-dh-phase'))
    expect({ text: normText(pill), title: pill.props['title'], phase: pill.props['data-phase'] }).toEqual({ text: 'build', title: 'build', phase: 'implement' })
    select(tree, 'workstream', W2)
    expect(box(m.render())?.chips).toEqual(['workstream wave-2-watchdog-liveness', 'phase build'])
  })

  test('the Log modal labels Build in Title Case and posts the canonical build phase', async () => {
    const { m, tree: t0 } = populated()
    action(t0, 'log-decision')
    let tree = m.render()
    const options = findAll(get(modal(tree), n => n.type === 'select' && n.props['name'] === 'phase'), isType('option')).map(o => [o.node.props['value'], normText(o.node)])
    // Title Case labels over canonical lowercase wire values; the Phase starts empty.
    expect(options[0]).toEqual(['', 'Select phase…'])
    expect(options).toContainEqual(['build', 'Build'])
    expect(options.map(o => o[0])).not.toContain('implement')
    expect(options).toContainEqual(['gate', 'Gate'])
    expect(options.map(o => o[1])).not.toContain('implement')
    setField(tree, 'decision_preset', '__custom')
    tree = m.render()
    for (const [k, v] of [['phase', 'build'], ['decision', 'note'], ['why', 'Build context.'], ['confirm', true]] as const) setField(tree, k, v)
    tree = m.render()
    m.setRest(async (p, o) => (p === '/trail/decisions' ? { ok: true, decision: dec({ id: 'd_human00003', ts: '2026-11-25T18:02:00.000000Z', ...bodyOf(o), actor: 'human', result: 'noted' }) } : {}))
    await Promise.all(modalAction(tree, 'append-decision').results)
    expect(decisionPosts(m).map(b => b['phase'])).toEqual(['build'])
  })

  test('the Supersede quote names the Build phase', () => {
    const { m, tree: t0 } = populated()
    pickPreset(t0, 'all')
    let tree = m.render()
    rowAction(tree, 'd_11aa82b90c3e', 'toggle-row')
    tree = m.render()
    rowAction(tree, 'd_11aa82b90c3e', 'supersede')
    const quote = must(readModal(m.render()).quote, 'supersede quote')
    expect(quote.target).toBe('d_11aa82b90c3e')
    expect(quote.text.startsWith('Spawn build · build · spawned · ')).toBe(true)
  })
})

describe('Decision Trail jump to correction', () => {
  test('the superseded-by chip scrolls, focuses and flashes the correction', async () => {
    const { m, tree: t0 } = populated()
    showSup(t0, true)
    let tree = m.render()
    m.scrollLog.length = 0
    m.focusLog.length = 0
    await Promise.all(fire(find(rowHit(tree, 'd_9a1e4c0b2f31').node, byAttr('data-action', 'jump-correction'))).results)
    tree = m.render()
    expect(flashed(tree)).toEqual([['d_c4f08e2a91b7', 'true']])
    // Jumping keeps superseded rows visible.
    expect(bar(tree).sup.checked).toBe(true)
    expect(m.scrollLog).toEqual([['trail-d_c4f08e2a91b7', SMOOTH_CENTER]])
    expect(m.focusLog).toEqual(['Collapse evidence for Verify carryover'])
    expect(live(tree)).toBe('Jumped to d_c4f08e2a91b7.')
  })
})

describe('Decision Trail attention banner and Show decision', () => {
  const mountFindings = () => {
    setTrail(routeTrail(TRAIL_DATA, AUDIT_FINDINGS))
    const m = mountDash()
    return { m, tree: m.render() }
  }

  test('collapsed by default with counts per kind; flagged rows get the audit badge and fewer scan pills', () => {
    const { tree } = mountFindings()
    expect(auditClean(tree)).toBeNull()
    const a = must(audit(tree), 'audit banner')
    expect(a.expanded).toBe('false')
    expect(a.head.startsWith('Audit findings · 3')).toBe(true)
    expect(a.head.endsWith(' 8 inspected')).toBe(true)
    expect(a.head).not.toContain('trail --audit')
    expect(a.cats).toEqual([['gate_loosening', 'gate loosening 1', 'bad'], ['weak_evidence', 'weak evidence 1', 'warn'], ['missing_evidence', 'missing evidence 1', 'warn']])
    expect(a.items).toEqual([])
    const flagged = row(tree, 'd_f012c8a47b99')
    expect([flagged.importance, flagged.accent]).toEqual(['attention', 'bad'])
    expect(flagged.pills.filter(p => p.ev === 'audit').map(p => p.text)).toEqual(['audit · gate loosening'])
    // After an audit badge only 2 scan pills stay; the rest fold into "+N more".
    expect(flagged.pills.filter(p => p.ev !== 'audit').map(p => p.text)).toEqual(['PR #12', '5d17830', '+1 more'])
    expect(bar(tree).presets[1]?.text).toBe('Flagged 4')
  })

  test('expanded findings redact holdout; Show decision clears filters and jumps to the row', async () => {
    const { m, tree: t0 } = mountFindings()
    action(t0, 'toggle-audit')
    let tree = m.render()
    const o = must(audit(tree), 'audit banner')
    expect(o.expanded).toBe('true')
    expect(o.items.map(i => i.id)).toEqual(['d_f012c8a47b99', 'd_9a1e4c0b2f31', 'd_6f19b3d28e45'])
    expect(o.items[0]?.text.startsWith('high A required hook was removed')).toBe(true)
    // A holdout-referencing message is replaced by its category label.
    expect(o.items[2]?.text).toBe('medium weak evidence weak evidence · d_6f19b3d28e45 Show decision')
    select(tree, 'repo', 'acme-api')
    tree = m.render()
    m.scrollLog.length = 0
    m.focusLog.length = 0
    await Promise.all(fire(inSec(tree, n => n.props['data-action'] === 'show-decision' && n.props['data-id'] === 'd_9a1e4c0b2f31')).results)
    tree = m.render()
    expect(live(tree)).toBe('Filters cleared · showing the flagged decision')
    expect(preset(tree)).toBe('all')
    expect(bar(tree).selects['repo']?.value).toBe('')
    // A superseded target turns Show superseded on.
    expect(bar(tree).sup.checked).toBe(true)
    expect(flashed(tree)).toEqual([['d_9a1e4c0b2f31', 'true']])
    expect(m.scrollLog).toEqual([['trail-d_9a1e4c0b2f31', SMOOTH_CENTER]])
    expect(m.focusLog).toEqual(['Collapse evidence for Merge Gate wait'])
    expect(strings(section(tree)).filter(x => /holdout/i.test(x))).toEqual([])
  })

  test('an older backend without /trail/audit: no banner, no clean pill, ledger unaffected', () => {
    setTrail(routeTrail(TRAIL_DATA, new Error('404: {"detail":"Not Found"}')))
    const tree = mountDash().render()
    expect(audit(tree)).toBeNull()
    expect(auditClean(tree)).toBeNull()
    expect(rows(tree).length).toBe(7)
    expect(row(tree, 'd_f012c8a47b99').importance).toBe('key')
  })
})

describe('Decision Trail routine folding', () => {
  const tickRow = (i: number, o: Rec = {}) => dec({ id: `d_rt${String(i).padStart(2, '0')}`, ts: `2026-11-25T17:${String(58 - i * 6).padStart(2, '0')}:00.000000Z`, phase: 'gate', actor: 'orchestrator', decision: 'change_gate', why: 'Gate tick.', result: 'pass', evidence: { pr_number: 12 }, ...o })
  const ROUTINE = [
    dec({ id: 'd_rk01', ts: '2026-11-25T17:59:00.000000Z', phase: 'merge', actor: 'orchestrator', decision: 'land_change', why: 'Merged.', result: 'merged', evidence: { change_id: 12 } }),
    tickRow(1), tickRow(2, { result: 'blocked' }), tickRow(3), tickRow(4),
    dec({ id: 'd_rk02', ts: '2026-11-25T17:30:00.000000Z', phase: 'gate', actor: 'human', decision: 'override_gate', why: 'Accepted the flake.', result: 'approved' }),
    tickRow(7, { decision: 'bootstrap_verify', phase: 'verify' }),
    tickRow(8, { result: 'proof_failed' }),
  ]

  test('Key hides routine ticks; All folds consecutive change_gate runs; a fold expands into routine rows', () => {
    setTrail(routeTrail({ decisions: ROUTINE, summary: { total: ROUTINE.length, active: ROUTINE.length, superseded: 0, by_workstream: { [W2]: ROUTINE.length } } }, AUDIT_CLEAN))
    const m = mountDash()
    let tree = m.render()
    // Failing routine codes stay visible.
    expect(rowIds(tree)).toEqual(['d_rk01', 'd_rk02', 'd_rt08'])
    expect(bar(tree).meta).toBe('3 shown · 5 routine hidden')
    expect(folds(tree)).toEqual([])
    expect(row(tree, 'd_rk02').title).toBe('Human gate override')
    pickPreset(tree, 'all')
    tree = m.render()
    expect(folds(tree)).toEqual([{ key: 'fold:d_rt01', expanded: 'false', text: 'gate 4 routine Merge Gate checks · 3 passed, 1 blocked · 17:34–17:52 Expand', phase: 'gate', rows: [] }])
    expect(rowIds(tree)).toEqual(['d_rk01', 'd_rk02', 'd_rt07', 'd_rt08'])
    expect(row(tree, 'd_rt07').importance).toBe('routine')
    fire(inSec(tree, byAttr('data-action', 'toggle-fold')))
    tree = m.render()
    const fold = must(folds(tree)[0], 'fold')
    expect(fold.expanded).toBe('true')
    expect(fold.rows).toEqual(['d_rt01', 'd_rt02', 'd_rt03', 'd_rt04'])
    const folded = fold.rows.map(id => row(tree, String(id)))
    expect(folded.every(r => r.inFold)).toBe(true)
    // change_gate rows use Merge Gate terminology; routine rows carry no scan pills.
    expect([...new Set(folded.map(r => r.title))]).toEqual(['Merge Gate check'])
    expect(folded.every(r => r.pills.length === 0)).toBe(true)
  })
})

// --- Log Human Decision modal --------------------------------------------------------------------

const modalHit = (tree: unknown): Hit | null => find(tree, hasCls('fc-m'))
const modal = (tree: unknown): HostNode => must(modalHit(tree), 'modal').node

function setField(tree: unknown, name: string, value: string | boolean): void {
  const ctl = get(modal(tree), n => n.props['name'] === name || (n.type === 'input' && n.props['data-field'] === name), `field ${name}`)
  change(ctl, name === 'confirm' || name === 'draft' ? { checked: value } : { value })
}
const modalAction = (tree: unknown, a: string) => fire(find(modal(tree), n => n.type === 'button' && n.props['data-action'] === a))
const isControl = (n: HostNode) => ['input', 'select', 'textarea'].includes(n.type)

function readField(div: HostNode) {
  const name = div.props['data-field']
  const ctl = (find(div, n => n.props['name'] === name) ?? must(find(div, isControl), `control ${String(name)}`)).node
  return {
    value: ctl.props['value'], invalid: prop(ctl, 'aria-invalid'),
    err: opt(find(div, hasCls('fc-field-err')), normText),
    label: normText(get(div, isType('label'))),
  }
}

const readDisc = (d: HostNode) => {
  const summary = get(d, isType('summary'))
  return {
    open: d.props['open'] === true, summary: normText(summary), expanded: summary.props['aria-expanded'],
    fields: findAll(d, n => n.type === 'div' && n.props['data-field'] !== undefined).map(h => h.node.props['data-field']),
  }
}

const readPresets = (p: HostNode) => ({ value: p.props['value'], options: findAll(p, isType('option')).map(o => [o.node.props['value'], normText(o.node)]) })
const selectValues = (md: HostNode, name: string) => opt(find(md, n => n.type === 'select' && n.props['name'] === name), s => findAll(s, isType('option')).map(o => o.node.props['value']))
const decisionHint = (md: HostNode) => opt(find(md, n => n.type === 'div' && n.props['data-field'] === 'decision'), f => opt(find(f, hasCls('fc-field-hint')), normText))

function readModalParts(md: HostNode) {
  return {
    confirm: opt(find(md, n => n.type === 'input' && n.props['data-field'] === 'confirm'), c => c.props['checked']),
    quote: opt(find(md, hasCls('fc-m-quote')), q => ({ target: q.props['data-target'], text: normText(q) })),
    banner: opt(find(md, hasCls('fc-banner')), b => ({ tone: b.props['data-tone'], text: normText(b) })),
    go: opt(find(md, n => n.type === 'button' && hasCls('fc-btn--primary')(n)), g => ({ text: normText(g), disabled: g.props['disabled'] === true, action: g.props['data-action'] })),
    disc: opt(find(md, isType('details')), readDisc),
    datalist: opt(find(md, isType('datalist')), d => ({ id: d.props['id'], options: findAll(d, isType('option')).map(o => o.node.props['value']) })),
    decisionList: find(md, n => n.type === 'input' && n.props['name'] === 'decision')?.node.props['list'] ?? null,
    presets: opt(find(md, n => n.type === 'select' && n.props['name'] === 'decision_preset'), readPresets),
  }
}

function readModal(tree: unknown) {
  const md = modal(tree)
  return {
    id: md.props['data-modal'], role: md.props['role'], modal: md.props['aria-modal'], labelledBy: md.props['aria-labelledby'],
    title: normText(get(md, isType('h2'))), busy: prop(md, 'aria-busy'),
    fields: Object.fromEntries(findAll(md, n => n.type === 'div' && n.props['data-field'] !== undefined).map(h => [String(h.node.props['data-field']), readField(h.node)])),
    ...readModalParts(md),
    decisionHint: decisionHint(md),
    attribution: opt(find(md, n => n.props['data-field'] === 'attribution'), normText),
    confirmTone: opt(find(md, hasCls('fc-confirm')), c => prop(c, 'data-tone')),
    selects: { repo: selectValues(md, 'repo'), workstream: selectValues(md, 'workstream') },
    note: opt(find(md, hasCls('fc-m-f')), normText),
    text: normText(md),
  }
}

type KeyHandler = (e: Rec) => void
const keyOn = (md: HostNode, e: Rec) => { (md.props['onKeyDown'] as KeyHandler)(e) }
const dialogEl = (md: HostNode): unknown => (md.props['ref'] as { current: unknown }).current
const ESC = { key: 'Escape', preventDefault: () => undefined, stopPropagation: () => undefined }

/** Focus guards and Tab on the dialog: where focus lands (the guards skip disabled controls). */
function trapProbe(m: Dash, tree: unknown) {
  const md = modal(tree)
  const out: Rec = {}
  for (const edge of ['start', 'end']) {
    m.focusLog.length = 0
    ;(get(md, byAttr('data-focus-guard', edge)).props['onFocus'] as () => void)()
    out[edge] = [...m.focusLog]
  }
  for (const shiftKey of [false, true]) {
    m.focusLog.length = 0
    let prevented = false
    keyOn(md, { key: 'Tab', shiftKey, target: dialogEl(md), preventDefault: () => { prevented = true }, stopPropagation: () => undefined })
    out[shiftKey ? 'shiftTabOnDialog' : 'tabOnDialog'] = { focus: [...m.focusLog], prevented }
  }
  return out
}

const bodyOf = (o: { body?: unknown } | undefined): Rec => (o?.body ?? {}) as Rec
const decisionPosts = (m: Dash): Rec[] => m.rests.filter(r => r.path === '/trail/decisions').map(r => bodyOf(r.opts ?? undefined))

const openLog = () => {
  const { m, tree } = populated()
  m.focusLog.length = 0
  action(tree, 'log-decision')
  return { m, tree: m.render() }
}

function fillOverride(m: Dash, tree: unknown): unknown {
  for (const [k, v] of [['phase', 'gate'], ['decision_preset', 'override_gate'], ['why', 'Flaky e2e accepted by owner.'], ['evidence', '{"pr_number": 12}'], ['card_id', 't_bcf5502a'], ['confirm', true]] as const) setField(tree, k, v)
  return m.render()
}

describe('Log Human Decision modal', () => {
  test('opens a labelled dialog: required fields upfront, context behind a disclosure, decision presets', () => {
    const { m, tree: t0 } = openLog()
    let tree = t0
    const o = readModal(tree)
    expect([o.id, o.role, o.modal, o.labelledBy, o.title]).toEqual(['fc-hd', 'dialog', 'true', 'fc-hd-t', 'Log decision'])
    expect(Object.keys(o.fields)).toEqual(['phase', 'decision', 'why', 'result', 'card_id', 'repo', 'workstream', 'evidence'])
    // Phase starts empty: an explicit choice is required.
    expect(o.fields['phase']?.value).toBe('')
    expect(o.text).toContain('Retro')
    expect(o.confirm).toBe(false)
    expect(o.go).toEqual({ text: 'Log decision', disabled: true, action: 'append-decision' })
    expect(o.disc).toEqual({ open: false, summary: 'Context & evidence (optional)', expanded: 'false', fields: ['result', 'card_id', 'repo', 'workstream', 'evidence'] })
    // Human-readable presets mapped to canonical codes; the free-text code input appears only for Custom code….
    expect(o.datalist).toBeNull()
    expect(o.decisionList).toBeNull()
    expect(o.presets).toEqual({ value: '', options: [['', 'Choose a decision…'], ['approve_design', 'Approve design'], ['request_design_revision', 'Request design revision'], ['override_gate', 'Override merge gate'], ['accept_risk', 'Accept risk'], ['start_workstream', 'Start workstream'], ['__custom', 'Custom code…']] })
    // The default confirmation surface is neutral, never a success tint.
    expect(o.confirmTone).toBeNull()
    expect(o.attribution).toBe('Logging as human · no repository or workstream')
    expect(o.selects).toEqual({ repo: ['', 'acme-api', 'omnim-ai-factonio'], workstream: ['', 'acme-api-i42', 'omnim-ai-factonio-wave-2-watchdog-liveness'] })
    expect(o.text).toContain('I confirm this decision is attributed to me in the Decision Trail (append-only; can be superseded later).')
    for (const jargon of ['trail.db', 'trail --audit', 'actor: human', 'immutable']) expect(o.text).not.toContain(jargon)
    expect(o.note).toBe('Cancel Log decision')
    expect(m.focusLog).toEqual(['fc-hd-phase'])
    fire(find(modal(tree), byAttr('data-action', 'toggle-context')))
    tree = m.render()
    expect(readModal(tree).disc).toMatchObject({ open: true, expanded: 'true' })
    fire(find(modal(tree), byAttr('data-action', 'toggle-context')))
    expect(readModal(m.render()).disc).toMatchObject({ open: false, expanded: 'false' })
  })

  test('validation errors, focus guards that skip the disabled Log button, nothing sent until valid', async () => {
    const { m, tree: t0 } = openLog()
    let tree = t0
    const trapUnchecked = trapProbe(m, tree)
    // Disabled Confirm is skipped: Shift+Tab wraps to Cancel, never stalls on the guard and escapes.
    expect([trapUnchecked['start'], trapUnchecked['end']]).toEqual([['Cancel'], ['Close dialog']])
    modalAction(tree, 'append-decision')
    tree = m.render()
    const u = readModal(tree)
    expect(u.fields['decision']?.err).toBe('A decision code is required.')
    expect(u.fields['why']?.invalid).toBe('true')
    // Required-field errors leave the optional disclosure closed.
    expect(u.disc?.open).toBe(false)
    setField(tree, 'confirm', true)
    tree = m.render()
    // Log decision stays disabled until Decision and Why are set.
    expect(trapProbe(m, tree)).toEqual({
      start: ['Cancel'], end: ['Close dialog'],
      tabOnDialog: { focus: ['Close dialog'], prevented: true }, shiftTabOnDialog: { focus: ['Cancel'], prevented: true },
    })
    setField(tree, 'evidence', '[1, 2]')
    tree = m.render()
    await Promise.all(modalAction(tree, 'append-decision').results)
    const inv = readModal(m.render())
    expect(inv.fields['evidence']?.err).toBe('Evidence must be a JSON object.')
    // An optional-field error auto-opens the disclosure.
    expect(inv.disc?.open).toBe(true)
    expect(inv.fields['phase']?.err).toBe('Choose a phase.')
    expect(decisionPosts(m).length).toBe(0)
  })

  test('a preset records its canonical code; a risky override gets the amber surface; repo scopes attribution', () => {
    const { m, tree: t0 } = openLog()
    let tree = fillOverride(m, t0)
    const p = readModal(tree)
    expect(p.presets?.value).toBe('override_gate')
    expect(p.decisionHint).toBe('Recorded as override_gate')
    expect(p.confirmTone).toBe('warn')
    setField(tree, 'repo', 'acme-api')
    tree = m.render()
    expect(readModal(tree).attribution).toBe('Logging as human · acme-api')
  })

  test('busy: focus stays on the dialog, Escape is ignored; success posts without actor, flashes, notifies, invalidates', async () => {
    const { m, tree: t0 } = openLog()
    let tree = fillOverride(m, t0)
    const gate = deferred<undefined>()
    m.setRest(async (p, o) => {
      if (p !== '/trail/decisions') return { ok: true }
      await gate.promise
      const b = bodyOf(o)
      return { ok: true, decision: dec({ id: 'd_human00001', ts: '2026-11-25T18:00:00.000000Z', phase: b['phase'], actor: 'human', decision: b['decision'], why: b['why'], result: 'approved', card_id: b['card_id'], evidence: b['evidence'] }) }
    })
    m.focusLog.length = 0
    const pending = Promise.all(modalAction(tree, 'append-decision').results)
    tree = m.render()
    const b = readModal(tree)
    expect([b.busy, b.go?.text, b.go?.disabled]).toEqual(['true', 'Logging…', true])
    // Going busy disables the focused button; focus moves to the dialog.
    expect(m.focusLog).toEqual(['dialog'])
    // Busy: every control is disabled, so focus stays on the dialog (tabIndex -1) in both directions.
    const dialogOnly = { focus: ['dialog'], prevented: true }
    expect(trapProbe(m, tree)).toEqual({ start: ['dialog'], end: ['dialog'], tabOnDialog: dialogOnly, shiftTabOnDialog: dialogOnly })
    keyOn(modal(tree), ESC)
    tree = m.render()
    // Escape cannot close an in-flight modal.
    expect(modalHit(tree)).not.toBeNull()
    gate.resolve(undefined)
    await pending
    tree = m.render()
    const posts = m.rests.filter(r => r.path === '/trail/decisions').map(r => r.opts)
    const key = bodyOf(posts[0] ?? undefined)['idempotency_key']
    expect(key).toMatch(/^dk_[0-9a-f-]{36}$/)
    expect(posts).toEqual([{ method: 'POST', body: { decision: 'override_gate', phase: 'gate', why: 'Flaky e2e accepted by owner.', confirmed: true, card_id: 't_bcf5502a', evidence: { pr_number: 12 }, idempotency_key: key } }])
    expect(Object.keys(bodyOf(posts[0] ?? undefined))).not.toContain('actor')
    expect(modalId(tree)).toBeNull()
    expect(live(tree)).toBe('Logged Human gate override')
    expect([rows(tree)[0]?.id, rows(tree)[0]?.flash]).toEqual(['d_human00001', 'true'])
    expect(env.notifications.slice(-1)).toEqual([{ kind: 'info', message: 'Logged Human gate override' }])
    expect(m.client.invalidated).toContain('factonio/trail')
  })

  test('a failed append keeps the entries; Escape closes the modal', async () => {
    const { m, tree: t0 } = openLog()
    setField(t0, 'decision_preset', '__custom')
    let tree = m.render()
    for (const [k, v] of [['phase', 'gate'], ['decision', 'note'], ['why', 'Context.'], ['confirm', true]] as const) setField(tree, k, v)
    tree = m.render()
    m.setRest(async p => {
      if (p === '/trail/decisions') throw new Error('422: {"detail":"phase is not allowed"}')
      return {}
    })
    await Promise.all(modalAction(tree, 'append-decision').results)
    tree = m.render()
    const err = readModal(tree)
    expect(err.banner).toEqual({ tone: 'bad', text: 'Not recorded (422). phase is not allowed Nothing was logged. Your entries are kept.' })
    expect([err.fields['decision']?.value, err.fields['why']?.value]).toEqual(['note', 'Context.'])
    keyOn(modal(tree), ESC)
    expect(modalId(m.render())).toBeNull()
  })

  test('retries reuse the attempt key until an edit; a double click posts once; a 422-unknown-key backend gets one keyless retry', async () => {
    const { m, tree: t0 } = openLog()
    let tree = fillOverride(m, t0)
    const gate = deferred<undefined>()
    let answer = (b: Rec): Promise<unknown> => (b['idempotency_key'] ? Promise.reject(new Error('503: {"detail":"trail.db unreadable"}')) : Promise.resolve({}))
    m.setRest(async (p, o) => {
      if (p !== '/trail/decisions') return {}
      await gate.promise
      return answer(bodyOf(o))
    })
    const clicks = [...modalAction(tree, 'append-decision').results, ...modalAction(tree, 'append-decision').results]
    gate.resolve(undefined)
    await Promise.all(clicks)
    await Promise.all(modalAction(m.render(), 'append-decision').results)
    setField(m.render(), 'why', 'Flaky e2e accepted by the owner.')
    tree = m.render()
    answer = b => Promise.reject(new Error(b['idempotency_key'] ? '422: {"detail":"Unknown field(s): idempotency_key. Allowed fields: why"}' : '503: down'))
    await Promise.all(modalAction(tree, 'append-decision').results)
    const keys = decisionPosts(m).map(b => b['idempotency_key'] ?? null)
    expect([keys.length, keys[0] === keys[1], keys[1] === keys[2], keys[3]]).toEqual([4, true, false, null])
    expect(readModal(m.render()).banner?.text).toBe('Not recorded (503). down Nothing was logged. Your entries are kept.')
  })

  test('Supersede… prefills supersedes_id, quotes the target and nests the original under its correction', async () => {
    const { m, tree: t0 } = populated()
    rowAction(t0, 'd_2d67a4e8f012', 'toggle-row')
    let tree = m.render()
    rowAction(tree, 'd_2d67a4e8f012', 'supersede')
    tree = m.render()
    const sp = readModal(tree)
    expect(sp.title).toBe('Supersede decision')
    expect(sp.quote?.target).toBe('d_2d67a4e8f012')
    expect([sp.fields['phase']?.value, sp.fields['decision']?.value, sp.fields['card_id']?.value]).toEqual(['watchdog', 'override_stall_detected', 't_caf57a3b'])
    setField(tree, 'why', 'Worker was paused on purpose.')
    setField(tree, 'confirm', true)
    tree = m.render()
    m.setRest(async (p, o) => {
      if (p !== '/trail/decisions') return {}
      const b = bodyOf(o)
      return { ok: true, decision: dec({ id: 'd_human00002', ts: '2026-11-25T18:01:00.000000Z', phase: b['phase'], actor: 'human', decision: b['decision'], why: b['why'], result: 'overridden', supersedes_id: b['supersedes_id'] }) }
    })
    await Promise.all(modalAction(tree, 'append-decision').results)
    tree = m.render()
    const body = must(decisionPosts(m)[0], 'supersede POST')
    // The target's workstream goes out as canonical `workstream`, never the retired `tenant`.
    expect([body['supersedes_id'], body['confirmed'], body['workstream'], 'tenant' in body]).toEqual(['d_2d67a4e8f012', true, W2, false])
    // The original folds under its correction.
    expect(rowIds(tree)).not.toContain('d_2d67a4e8f012')
    const top = must(rows(tree)[0], 'top row')
    expect([top.id, top.chain?.expanded, top.chain?.items.map(i => i.id)]).toEqual(['d_human00002', 'true', ['d_2d67a4e8f012']])
  })
})

describe('Decision Trail empty and error states', () => {
  test('an empty ledger shows the CLI hint and still allows logging a human decision', () => {
    setTrail(routeTrail({ decisions: [], summary: { total: 0, active: 0, superseded: 0, by_workstream: {} }, filters: {} }, AUDIT_CLEAN))
    const tree = mountDash().render()
    expect(state(tree)).toBe('empty')
    expect(inSec(tree, hasCls('fc-dh-bar'))).toBeNull()
    const e = must(box(tree), 'empty box')
    expect([e.kind, e.title, e.cmd, e.clear]).toEqual(['empty', 'No decisions yet', 'hermes factonio trail --limit 20', null])
    expect(logBtn(tree)?.disabled).toBe(false)
  })

  test('an API error without data: alert with Retry, disabled controls, no rows', () => {
    const refetches: string[] = []
    setTrail(() => result({ data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":"trail.db is locked"}'), refetch: () => refetches.push('dash') }))
    const tree = mountDash().render()
    expect([state(tree), rows(tree), findAll(section(tree), hasCls('fc-dh-skel')).length]).toEqual(['error', [], 0])
    expect(bar(tree).disabled).toBe('true')
    const a = must(alert(tree), 'alert')
    expect(a.text).toContain('Couldn’t load the ledger.')
    expect(a.text).toContain('GET /trail returned 503')
    expect(a.text).toContain('Nothing was changed.')
    expect(a.retry).toBe(true)
    action(tree, 'retry')
    expect(refetches).toEqual(['dash'])
  })

  test('a refresh error keeps the stale rows visible under the alert', () => {
    setTrail(opts => (isAudit(opts.queryKey) ? ok(AUDIT_CLEAN) : result({ data: TRAIL_DATA, isLoading: false, isError: true, error: new Error('fetch failed') })))
    const tree = mountDash().render()
    expect(rows(tree).length).toBe(7)
    const a = must(alert(tree), 'alert')
    expect(a.text).toContain('Couldn’t refresh the ledger.')
    expect(a.text).toContain('could not be reached')
    expect(bar(tree).disabled).toBe('false')
  })
})

describe('Decision Trail deep link', () => {
  test('/factonio?workstream=… scopes the fetch, the audit and the filter; clearing it restores the polled base page', async () => {
    const scoped = { ...TRAIL_DATA, decisions: TRAIL.filter(d => d['workstream'] === ACME_T), summary: { total: 1, active: 1, superseded: 0, by_workstream: { [ACME_T]: 1 } }, filters: { workstream: ACME_T } }
    setTrail(opts => {
      if (isAudit(opts.queryKey)) return ok(AUDIT_CLEAN)
      return ok(opts.queryKey.includes('workstream') ? scoped : TRAIL_DATA)
    })
    const m = mountDash(`#/factonio?workstream=${encodeURIComponent(ACME_T)}`)
    let tree = m.render()
    expect(baseQuery()?.key).toEqual(['factonio', 'trail', 200, 'workstream', 'acme-api-i42'])
    m.rests.length = 0
    await runQuery(baseQuery())
    await runQuery(trailLog.filter(q => isAudit(q.key)).at(-1) ?? null)
    expect(m.rests.map(r => r.path)).toEqual(['/trail?workstream=acme-api-i42&limit=200', '/trail/audit?workstream=acme-api-i42'])
    expect(bar(tree).selects['workstream']?.value).toBe('acme-api-i42')
    expect(rowIds(tree)).toEqual(['d_11aa82b90c3e'])
    expect(m.scrollLog[0]?.[0]).toBe('fc-trail-h')
    m.hash = DECISIONS_HASH
    select(tree, 'workstream', '')
    tree = m.render()
    expect({ query: keyAndInterval(baseQuery()), rows: rows(tree).length }).toEqual({ query: { key: ['factonio', 'trail', 200], interval: 30000 }, rows: 7 })
  })
  test('a historical ?tenant= deep link and tenant-era rows still scope, but every request sends ?workstream=', async () => {
    const legacy = { ...TRAIL_DATA, decisions: TRAIL.filter(d => d['workstream'] === ACME_T).map(({ workstream, ...d }) => ({ ...d, tenant: workstream })), summary: { total: 1, by_tenant: { [ACME_T]: 1 } } }
    setTrail(opts => ok(isAudit(opts.queryKey) ? AUDIT_CLEAN : legacy))
    const m = mountDash(`#/factonio?tenant=${encodeURIComponent(ACME_T)}`)
    const tree = m.render()
    m.rests.length = 0
    await runQuery(baseQuery())
    await runQuery(trailLog.filter(q => isAudit(q.key)).at(-1) ?? null)
    expect(m.rests.map(r => r.path)).toEqual(['/trail?workstream=acme-api-i42&limit=200', '/trail/audit?workstream=acme-api-i42'])
    expect([bar(tree).selects['workstream']?.value, rowIds(tree)]).toEqual(['acme-api-i42', ['d_11aa82b90c3e']])
  })
  test('leaving a scoped route (blank ?workstream= beside ?tenant=, or none) drops the old scope; an unscoped mount keeps manual filters', () => {
    setTrail(opts => ok(isAudit(opts.queryKey) ? AUDIT_CLEAN : TRAIL_DATA))
    const ALPHA = encodeURIComponent(ACME_T)
    for (const next of [`#/factonio?tab=decisions&workstream=&tenant=${W2}`, DECISIONS_HASH]) {
      const m = mountDash(`#/factonio?tab=decisions&workstream=${ALPHA}&tenant=${W2}`)
      expect(bar(m.render()).selects['workstream']?.value).toBe(ACME_T)
      expect(baseQuery()?.key).toEqual(['factonio', 'trail', 200, 'workstream', ACME_T])
      m.hash = next
      m.render()
      const tree = m.render()
      expect([bar(tree).selects['workstream']?.value, baseQuery()?.key]).toEqual(['', ['factonio', 'trail', 200]])
    }
    const m = mountDash()
    select(m.render(), 'workstream', ACME_T)
    m.render()
    expect(bar(m.render()).selects['workstream']?.value).toBe(ACME_T)
  })
})
