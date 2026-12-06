// Decision History lineage (supersession priors outside the loaded window / server scope), Show
// decision deep jumps, the 30s base poll, global audit inspection vs `?workstream=` scoping, the
// superseded-hidden count, memoized ledger transforms, the split-backtick barrier, server-filtered
// pages, and the sidebar workstream trail strip + card-drawer decisions. Ported from the
// tests/test_desktop_plugin.py SMOKE harness; the lineage payloads mirror trail.trail_payload /
// trail.get_decision wire shapes (decisions[] newest first, summary, filters).
import { afterEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, MountOptions, QueryResult, RestHandler } from './harness'
import {
  Hooks, byAttr, byCls, deferred, env, find, findAll, fire, get, hasCls, makeStorage, mountArea, mountPane, must, normText,
  openDrawer, patchHost, text, tick,
} from './harness'

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>
type Route = (opts: Opts) => Rec

const isRec = (v: unknown): v is Rec => typeof v === 'object' && v !== null
const ok = (data: unknown): Rec => ({ data, isLoading: false, isError: false })
const LOADING: Rec = { data: undefined, isLoading: true, isError: false }
const settle = (): Promise<void> => new Promise(r => setTimeout(r, 300))

// --- trail query recorder (key, refetchInterval, runnable queryFn) ------------------------------

interface TrailQ { readonly key: readonly unknown[]; readonly interval: unknown; readonly run: () => Promise<unknown> }
const trailQs: TrailQ[] = []

function answerTrail(route: Route): void {
  env.queryData['trail'] = (opts: Opts) => {
    trailQs.push({ key: opts.queryKey, interval: opts.refetchInterval, run: () => opts.queryFn({ queryKey: opts.queryKey, signal: new AbortController().signal }) })
    return route(opts) as QueryResult
  }
}

const isBaseQ = (q: TrailQ) => q.key[2] !== 'audit' && !q.key.includes('signal')
const isAuditQ = (q: TrailQ) => q.key[2] === 'audit'
const isSignalQ = (q: TrailQ) => q.key.includes('signal')
const lastQ = (pred: (q: TrailQ) => boolean): TrailQ => must(trailQs.filter(pred).at(-1), 'trail query')
const baseQ = () => { const q = lastQ(isBaseQ); return { key: q.key, interval: q.interval } }
const polling = () => [...new Set(trailQs.filter(q => q.interval).map(q => q.key.join('/')))]

async function runQ(m: Mounted, pred: (q: TrailQ) => boolean): Promise<string[]> {
  m.rests.length = 0
  await lastQ(pred).run()
  return m.rests.map(r => r.path)
}

// Audit vs. base routing like the SMOKE `routeTrail` helper.
const routeTrail = (trail: unknown, audit: unknown): Route => opts => ok(opts.queryKey[2] === 'audit' ? audit : trail)

afterEach(() => {
  env.queryData = {}
  trailQs.length = 0
})

// --- Decision Trail fixtures (same sample ledger as the SMOKE harness) --------------------------

const W2 = 'omnim-ai-factonio-wave-2-watchdog-liveness'
const ACME_T = 'acme-api-i42'
const dec = (o: Rec): Rec => ({ workstream: W2, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const TRAIL = [
  dec({ id: 'd_f012c8a47b99', ts: '2026-11-25T16:40:00.000000Z', phase: 'merge', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'pr_merged', why: 'Squash-merged PR #12 after GraphQL readback confirmed all four gate tiers green.', evidence: { pr_number: 12, head_sha: '5d178304', tests_passed: 114 }, result: 'merged' }),
  dec({ id: 'd_7e30f91b5c04', ts: '2026-11-25T16:25:00.000000Z', phase: 'escape', card_id: 't_1658b10a', actor: 'orchestrator', decision: 'escape_gap_opened', why: 'A liveness bug from #9 reached main despite a passing verify.', evidence: { escaped_from: 'omnim-ai/factonio#9', card_id: 't_1658b10a' }, result: 'recorded' }),
  dec({ id: 'd_c4f08e2a91b7', ts: '2026-11-25T16:12:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'verify_carryover', why: 'Reused the prior verify-diff pass after git patch-id matched the unchanged hunks.', evidence: { pr_number: 12, head_sha: '5d178304', patch_id: '91e4f0a2c7b1', tests_passed: 114, tests_failed: 0 }, result: 'pass', supersedes_id: 'd_9a1e4c0b2f31' }),
  dec({ id: 'd_2d67a4e8f012', ts: '2026-11-25T15:58:00.000000Z', phase: 'watchdog', card_id: 't_caf57a3b', actor: 'watchdog', decision: 'stall_detected', why: 'Worker 48219 is alive but has made no side effect for 27 minutes.', evidence: { card_id: 't_caf57a3b', worker_pid: 48219, side_effect_age_s: 1620 }, result: 'stalled' }),
  dec({ id: 'd_9a1e4c0b2f31', ts: '2026-11-25T15:41:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'change_gate_wait', why: 'Held the PR gate: e2e-linux failed once on a known-flaky timeout.', evidence: { pr_number: 12, head_sha: '5d178304', failing_check: 'e2e-linux', nested: { a: 1 } }, result: 'inconclusive', superseded_by: ['d_c4f08e2a91b7'], is_superseded: true }),
  dec({ id: 'd_11aa82b90c3e', ts: '2026-11-25T15:02:00.000000Z', workstream: ACME_T, repo_slug: 'acme-api', phase: 'implement', card_id: 't_77d0e3a1', actor: 'worker', decision: 'spawn_implement', why: 'Spawned the implement worker for issue #42.', evidence: { card_id: 't_77d0e3a1', pr_number: 7 }, result: 'spawned' }),
  dec({ id: 'd_6f19b3d28e45', ts: '2026-11-25T14:38:00.000000Z', phase: 'design', card_id: 't_8bee4979', actor: 'human', decision: 'design_approved', why: 'Approved the Decision Trail UI.', evidence: { card_id: 't_8bee4979', design_provider: 'claude-design' }, result: 'approved' }),
  dec({ id: 'd_4b81e2c0a119', ts: '2026-11-25T14:05:00.123456Z', phase: 'define', card_id: 't_5a2c91e0', actor: 'worker', decision: 'attack_the_premise_pivot', why: 'Pivoted to a dedicated append-only trail.db.', evidence: { card_id: 't_5a2c91e0', rejected: 'kanban.db table' }, result: 'pivot' }),
]
const TRAIL_SUMMARY = { total: 8, active: 7, superseded: 1, by_phase: {}, by_actor: {}, by_workstream: { [W2]: 7, [ACME_T]: 1 }, latest_ts: '2026-11-25T16:40:00.000000Z' }
const TRAIL_DATA = { decisions: TRAIL, summary: TRAIL_SUMMARY, filters: { workstream: null, repo: null, phase: null, card_id: null, limit: 200 } }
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
const FINDING_IDS = ['d_f012c8a47b99', 'd_9a1e4c0b2f31', 'd_6f19b3d28e45']
const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const repoRow = (slug: string, repo: string): Rec => ({
  slug, repo, forge: 'github', host: null, url: `https://github.com/${repo}`, path: `/home/tozes/dev/${slug}`, default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto',
  max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask',
  resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null,
})
const TRAIL_REPOS = [repoRow('omnim-ai-factonio', 'omnim-ai/factonio'), repoRow('acme-api', 'acme/api')]
const summaryOf = (total: number, superseded: number, workstream = W2) => ({ total, active: total - superseded, superseded, by_workstream: { [workstream]: total } })

// --- /factonio page mount (Decisions tab, or an explicit hash route) -----------------------------

const DEFAULT_HASH = '#/factonio?tab=decisions'

function withLoc<T>(hash: string, fn: () => T): T {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { value: { hash, search: '' }, configurable: true, writable: true })
  try {
    return fn()
  } finally {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'location')
    else Object.defineProperty(globalThis, 'location', prev)
  }
}

const activeTab = (tree: unknown): unknown => find(tree, byAttr('role', 'tabpanel'))?.node.props['data-tab'] ?? null

interface Dash extends Mounted { at(hash: string): unknown }

function mountDash(rest?: RestHandler): Dash {
  env.queryData['repos'] = ok({ repos: TRAIL_REPOS, defaults: REPO_DEFAULTS })
  const opts: MountOptions = rest === undefined ? {} : { rest }
  const m = mountArea('page', opts)
  const at = (hash: string) => withLoc(hash, () => m.render())
  const render = () => withLoc(DEFAULT_HASH, () => {
    const tree = m.render()
    return activeTab(tree) === 'decisions' ? tree : m.render()
  })
  return { ...m, render, at }
}

// --- Decision History readers --------------------------------------------------------------------

const dhOf = (tree: unknown): HostNode | null => find(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h')?.node ?? null
const sec = (tree: unknown): HostNode => must(dhOf(tree), 'Decision History section')
const rowsOf = (tree: unknown): HostNode[] => findAll(sec(tree), hasCls('fc-dh-row')).map(h => h.node)
const rowIds = (tree: unknown): string[] => rowsOf(tree).map(r => String(r.props['data-id']))
const rowOf = (tree: unknown, id: string): HostNode | null => rowsOf(tree).find(r => r.props['data-id'] === id) ?? null
const rowFlags = (r: HostNode) => [r.props['data-id'], r.props['data-flash'], r.props['aria-expanded']]
const optText = (node: unknown, pred: (n: HostNode) => boolean): string | null => {
  const hit = find(node, pred)
  return hit === null ? null : normText(hit.node)
}
const attrOr = (n: HostNode, k: string): unknown => n.props[k] ?? null

function chainOf(tree: unknown, id: string) {
  const c = find(must(rowOf(tree, id), `row ${id}`), hasCls('fc-dh-chain'))
  if (c === null) return null
  const t = get(c.node, byAttr('data-action', 'toggle-chain'))
  const items = findAll(c.node, hasCls('fc-dh-chain-item')).map(i => ({ id: attrOr(i.node, 'data-id'), missing: attrOr(i.node, 'data-missing'), text: normText(i.node) }))
  return { text: normText(t), expanded: t.props['aria-expanded'], items }
}

function auditOf(tree: unknown) {
  const box = find(sec(tree), hasCls('fc-dh-audit'))
  if (box === null) return null
  const t = get(box.node, byAttr('data-action', 'toggle-audit'))
  return { head: normText(t), expanded: t.props['aria-expanded'], items: findAll(box.node, hasCls('fc-dh-audit-item')).map(h => String(h.node.props['data-id'])) }
}

const auditClean = (tree: unknown) => optText(sec(tree), byAttr('data-field', 'audit-clean'))
const live = (tree: unknown) => normText(get(sec(tree), n => n.props['className'] === 'fc-trail-sr' && n.props['aria-live'] === 'polite'))
const shownMeta = (tree: unknown) => normText(get(sec(tree), byAttr('data-field', 'shown')))
const selectNode = (tree: unknown, filter: string) => get(sec(tree), n => n.type === 'select' && n.props['data-filter'] === filter)
const workstreamValue = (tree: unknown) => selectNode(tree, 'workstream').props['value']

type Change = (e: { target: { value?: string; checked?: boolean } }) => void
const change = (n: HostNode): Change => n.props['onChange'] as Change
const trailSelect = (tree: unknown, filter: string, value: string) => change(selectNode(tree, filter))({ target: { value } })
const trailQ = (tree: unknown, value: string) => change(get(sec(tree), byAttr('data-filter', 'q')))({ target: { value } })
const trailSup = (tree: unknown, checked: boolean) => change(get(sec(tree), byAttr('data-filter', 'sup')))({ target: { checked } })
const trailAction = (tree: unknown, action: string) => fire(find(sec(tree), n => n.type === 'button' && n.props['data-action'] === action))
const trailPreset = (tree: unknown, v: string) => fire(find(sec(tree), n => n.props['data-action'] === 'preset' && n.props['data-value'] === v))
const rowAction = (tree: unknown, id: string, action: string) => fire(find(must(rowOf(tree, id), `row ${id}`), byAttr('data-action', action)))
const toggleChain = (tree: unknown, id: string) => Promise.all(rowAction(tree, id, 'toggle-chain').results)
const showDecision = (tree: unknown, id: string) => Promise.all(fire(find(sec(tree), n => n.props['data-action'] === 'show-decision' && n.props['data-id'] === id)).results)

const isActor = (k: unknown): boolean => isRec(k) && isRec(k['props']) && hasCls('fc-dh-actor')(k as unknown as HostNode)

function h3Title(row: HostNode) {
  const h3 = get(row, n => n.type === 'h3')
  const kids = Array.isArray(h3.props['children']) ? h3.props['children'] as unknown[] : [h3.props['children']]
  return { title: normText(kids.filter(k => !isActor(k))), tooltip: attrOr(h3, 'title'), codes: findAll(h3, n => n.type === 'code').map(c => normText(c.node)) }
}

// --- scroll log: wrap the TrailSection row-ref registry so `scrollIntoView` calls are recorded ----

type RowEl = { name: string; scrollIntoView?: (o: unknown) => void }
type RowRef = { current: Record<string, RowEl | null> }

const isRowRef = (v: unknown): v is RowRef =>
  isRec(v) && isRec(v['current']) && Object.values(v['current']).some(e => isRec(e) && e['tag'] === 'li')

/** Record `[element name, options]` for every scroll of a ledger row (refs are attached by the harness). */
function trackScroll(log: unknown[]): void {
  for (const [k, v] of env.hooks.store) {
    if (!k.includes('/TrailSection#') || !isRowRef(v)) continue
    v.current = new Proxy(v.current, {
      get: (t, p) => {
        const el = Reflect.get(t, p) as RowEl | null | undefined
        return isRec(el) ? { ...el, scrollIntoView: (o: unknown) => { log.push([el.name, o]) } } : el
      },
    })
  }
}

const SMOOTH = { block: 'center', behavior: 'smooth' }

// --- lineage fixtures (trail.db wire shape) ------------------------------------------------------

const notFound = (id: string) => new Error(`404: {"detail":"Decision '${id}' not found."}`)
function mockRest(responses: Rec, extra: Record<string, () => unknown> = {}): RestHandler {
  return async (p: string) => {
    const special = extra[p]
    if (special !== undefined) return special()
    if (Object.hasOwn(responses, p)) return structuredClone(responses[p])
    if (p.startsWith('/trail/')) throw notFound(p.slice(7))
    throw new Error(`500: unexpected ${p}`)
  }
}

const tsAt = (s: number) => new Date(Date.UTC(2026, 11, 1, 18) + s * 1000).toISOString().replace('Z', '000Z')
const wire = (o: Rec): Rec => ({ card_id: '', actor: 'orchestrator', why: '', evidence: {}, supersedes_id: null, superseded_by: [], is_superseded: false, ...o })
const filters = (o: Rec = {}) => ({ workstream: null, repo: null, phase: null, card_id: null, limit: 200, ...o })

function windowFixture() {
  const T = 'lineage-window'
  const original = 'd_9766370cf3ea'
  const correction = 'd_316f2c31721a'
  const row = (o: Rec) => wire({ workstream: T, repo_slug: 'omnim-ai-factonio', ...o })
  const beats = Array.from({ length: 200 }, (_, i) => row({ id: `d_${(0xbe0000000000 + i).toString(16)}`, ts: tsAt(1 + i), phase: 'watchdog', decision: 'heartbeat_ok', evidence: { n: i }, result: 'recorded' }))
  const orig = row({ id: original, ts: tsAt(0), phase: 'verify', decision: 'change_gate_wait', why: 'Held the gate on a flaky check.', evidence: { pr_number: 16 }, result: 'inconclusive', superseded_by: [correction], is_superseded: true })
  const fix = row({ id: correction, ts: tsAt(201), phase: 'verify', decision: 'verify_carryover', why: 'Re-ran the flaky check green.', result: 'pass', supersedes_id: original })
  const all = [fix, ...beats.reverse(), orig]
  const summary = { total: 202, active: 201, superseded: 1, by_phase: { verify: 2, watchdog: 200 }, by_actor: { orchestrator: 202 }, by_workstream: { [T]: 202 }, latest_ts: fix['ts'] }
  const page = { decisions: all.slice(0, 200), summary, filters: filters() }
  return {
    original, correction, page,
    responses: { '/trail?limit=200': page, '/trail?limit=1000': { decisions: all, summary, filters: filters({ limit: 1000 }) }, [`/trail/${original}`]: { decision: orig } } as Rec,
  }
}

function scopeFixture() {
  const original = 'd_d8529a27c807'
  const correction = 'd_e2b6df0185e5'
  const row = (o: Rec) => wire({ repo_slug: 'acme-api', ...o })
  const other = row({ id: original, ts: tsAt(0), workstream: 'lineage-a', phase: 'gate', decision: 'change_gate_wait', result: 'blocked', superseded_by: [correction], is_superseded: true })
  const spawn = row({ id: 'd_a1f84e1d215a', ts: tsAt(1), workstream: 'lineage-a', phase: 'implement', actor: 'worker', decision: 'spawn_implement', result: 'spawned' })
  const fix = row({ id: correction, ts: tsAt(2), workstream: 'lineage-b', phase: 'gate', actor: 'human', decision: 'change_gate', why: 'Override recorded in the follow-up workstream.', result: 'ready', supersedes_id: original })
  const scoped = { decisions: [fix], summary: { total: 1, active: 1, superseded: 0, by_workstream: { 'lineage-b': 1 } }, filters: filters({ workstream: 'lineage-b' }) }
  const unscoped = { decisions: [fix, spawn, other], summary: { total: 3, active: 2, superseded: 1, by_workstream: { 'lineage-a': 2, 'lineage-b': 1 } }, filters: filters() }
  return { workstream: 'lineage-b', original, correction, scoped, responses: { '/trail?workstream=lineage-b&limit=200': scoped, '/trail?limit=200': unscoped, [`/trail/${original}`]: { decision: other } } as Rec }
}

const chainSnap = (m: Mounted, tree: unknown, id: string) => ({ chain: chainOf(tree, id), rows: rowsOf(tree).length, rests: m.rests.map(r => r.path), query: baseQ() })

describe('Decision History lineage', () => {
  test('a chain loads its prior beyond the loaded window by id, and a pinned prior needs no refetch', async () => {
    const w = windowFixture()
    expect([w.page.summary.total, w.page.decisions.length, w.page.decisions.some(d => d['id'] === w.original)]).toEqual([202, 200, false])
    answerTrail(() => ok(w.page))
    const m = mountDash(mockRest(w.responses))
    let tree = m.render()
    expect(chainOf(tree, w.correction)).toMatchObject({ text: 'Supersedes 1 prior decision · original → corrected', expanded: 'false' })
    m.rests.length = 0
    const pending = toggleChain(tree, w.correction)
    tree = m.render()
    expect(must(chainOf(tree, w.correction)).items).toEqual([{ id: null, missing: w.original, text: `Loading prior decision ${w.original} …` }])
    await pending
    await tick()
    tree = m.render()
    const after = chainSnap(m, tree, w.correction)
    expect(after.rests).toEqual([`/trail/${w.original}`])
    expect(must(after.chain).items.map(i => i.id)).toEqual([w.original])
    expect(must(after.chain).items[0]?.text).toContain('Merge Gate wait — inconclusive (superseded)')
    expect(after.query.key).toEqual(['factonio', 'trail', 200])
    expect(after.rows).toBe(60)
    rowAction(tree, w.correction, 'toggle-chain')
    tree = m.render()
    m.rests.length = 0
    await toggleChain(tree, w.correction)
    tree = m.render()
    expect(chainSnap(m, tree, w.correction).rests).toEqual([])
  })

  test('older hosts answering /trail/{id} with a list fall back to one wide unscoped page', async () => {
    const w = windowFixture()
    answerTrail(() => ok(w.page))
    const m = mountDash(mockRest(w.responses, { [`/trail/${w.original}`]: () => w.responses['/trail?limit=200'] }))
    let tree = m.render()
    m.rests.length = 0
    await toggleChain(tree, w.correction)
    await tick()
    tree = m.render()
    const f = chainSnap(m, tree, w.correction)
    expect(f.rests).toEqual([`/trail/${w.original}`, '/trail?limit=1000'])
    expect(must(f.chain).items.map(i => i.id)).toEqual([w.original])
  })

  test('405 and a generic missing-route 404 fall back to the wide page; 5xx / network errors never do', async () => {
    const lookup = async (fail: () => never) => {
      const w = windowFixture()
      answerTrail(() => ok(w.page))
      const m = mountDash(mockRest(w.responses, { [`/trail/${w.original}`]: fail }))
      let tree = m.render()
      m.rests.length = 0
      await toggleChain(tree, w.correction)
      await tick()
      tree = m.render()
      return { ...chainSnap(m, tree, w.correction), live: live(tree), original: w.original }
    }
    for (const err of ['405: {"detail":"Method Not Allowed"}', '404: {"detail":"Not Found"}']) {
      const f = await lookup(() => { throw new Error(err) })
      expect([err, f.rests, must(f.chain).items.map(i => i.id)]).toEqual([err, [`/trail/${f.original}`, '/trail?limit=1000'], [f.original]])
    }
    const e = await lookup(() => { throw new Error('503: {"detail":"trail.db unreadable"}') })
    expect(e.rests).toEqual([`/trail/${e.original}`])
    expect(must(e.chain).items).toEqual([{ id: null, missing: e.original, text: `Prior decision ${e.original} could not be loaded.` }])
    expect(e.live).toBe(`Could not load prior decision ${e.original}: GET /trail/${e.original} returned 503.`)
    const n = await lookup(() => { throw new TypeError('Failed to fetch') })
    expect([n.rests, n.live]).toEqual([[`/trail/${n.original}`], `Could not load prior decision ${n.original}: the Decision Trail could not be reached.`])
  })

  test('a prior in another workstream resolves without leaving the server scope', async () => {
    const s = scopeFixture()
    expect(s.scoped.decisions.map(d => d['id'])).not.toContain(s.original)
    answerTrail(opts => ok(opts.queryKey.includes('workstream') ? s.responses['/trail?workstream=lineage-b&limit=200'] : s.responses['/trail?limit=200']))
    const m = mountDash(mockRest(s.responses))
    let tree = m.at(`#/factonio?workstream=${encodeURIComponent(s.workstream)}`)
    expect(baseQ().key).toEqual(['factonio', 'trail', 200, 'workstream', 'lineage-b'])
    expect(workstreamValue(tree)).toBe('lineage-b')
    m.rests.length = 0
    await toggleChain(tree, s.correction)
    await tick()
    tree = m.render()
    const a = chainSnap(m, tree, s.correction)
    expect(a.rests).toEqual([`/trail/${s.original}`])
    expect(must(a.chain).items.map(i => i.id)).toEqual([s.original])
    expect(a.query.key).toEqual(['factonio', 'trail', 200, 'workstream', 'lineage-b'])
    expect(workstreamValue(tree)).toBe('lineage-b')
  })

  test('a genuinely missing prior (404) announces cleanly without a wide refetch', async () => {
    const rows = [dec({ id: 'd_dangling0001', ts: '2026-11-25T16:40:00.000000Z', phase: 'verify', actor: 'orchestrator', decision: 'verify_carryover', result: 'pass', supersedes_id: 'd_missing00000' })]
    answerTrail(() => ok({ decisions: rows, summary: summaryOf(1, 0), filters: {} }))
    const m = mountDash(mockRest({}))
    let tree = m.render()
    m.rests.length = 0
    let threw: string | null = null
    try { await toggleChain(tree, 'd_dangling0001') } catch (e) { threw = String(e) }
    await tick()
    tree = m.render()
    expect(threw).toBeNull()
    expect(m.rests.map(r => r.path)).toEqual(['/trail/d_missing00000'])
    expect(must(chainOf(tree, 'd_dangling0001')).items).toEqual([{ id: null, missing: 'd_missing00000', text: 'Prior decision d_missing00000 could not be loaded.' }])
  })
})

// --- Show decision ----------------------------------------------------------------------------------

const probe = (n: number): Rec => dec({ id: `d_probe_${String(n).padStart(3, '0')}`, ts: new Date(Date.UTC(2026, 10, 25, 12) - n * 60000).toISOString(), phase: 'verify', actor: 'orchestrator', decision: 'design_approved', result: 'approved' })

async function deepJump(count: number, total: number, target: string, rest: Rec) {
  const rows = Array.from({ length: count }, (_, i) => probe(i))
  const audit = { ok: true, clean: false, inspected: total, findings: [{ kind: 'missing_evidence', decision_id: target, message: 'No proof.' }] }
  answerTrail(routeTrail({ decisions: rows, summary: summaryOf(total, 0), filters: {} }, audit))
  const m = mountDash(mockRest(rest))
  let tree = m.render()
  const before = rowsOf(tree).length
  const scroll: unknown[] = []
  trackScroll(scroll)
  trailAction(tree, 'toggle-audit')
  tree = m.render()
  m.rests.length = 0
  m.focusLog.length = 0
  await showDecision(tree, target)
  await tick()
  for (let i = 0; i < 3; i++) tree = m.render()
  const row = rowOf(tree, target)
  return { before, rendered: rowsOf(tree).length, targetIndex: rowIds(tree).indexOf(target), row: row ? rowFlags(row) : null, rests: m.rests.map(r => r.path), scroll, focus: [...m.focusLog], live: live(tree) }
}

describe('Show decision', () => {
  test('a target beyond the first page grows the page, then scrolls to and focuses it', async () => {
    const a = await deepJump(100, 100, 'd_probe_090', {})
    expect(a.before).toBe(60)
    expect(a.rests).toEqual([])
    expect([a.rendered, a.targetIndex]).toEqual([91, 90])
    expect(a.row).toEqual(['d_probe_090', 'true', 'true'])
    expect(a.scroll).toEqual([['trail-d_probe_090', SMOOTH]])
    expect(a.focus).toEqual(['Collapse evidence for Design approved'])
    expect(a.live).toBe('Filters cleared · showing the flagged decision')
    const b = await deepJump(200, 500, 'd_probe_450', { '/trail/d_probe_450': { decision: probe(450) } })
    expect(b.before).toBe(60)
    expect(b.rests).toEqual(['/trail/d_probe_450'])
    // The fetched row renders after the 200 loaded ones.
    expect([b.rendered, b.targetIndex]).toEqual([201, 200])
    expect(b.row).toEqual(['d_probe_450', 'true', 'true'])
    expect(b.scroll).toEqual([['trail-d_probe_450', SMOOTH]])
    expect(b.focus).toEqual(['Collapse evidence for Design approved'])
  })

  test('a failed lookup (5xx) shows a jump alert whose Retry follows the decision once the trail recovers', async () => {
    const id = 'd_probe_450'
    let down = true
    const alertOf = (tree: unknown) => find(sec(tree), byAttr('data-alert', 'jump-alert'))?.node ?? null
    const jumpAlert = (tree: unknown) => { const n = alertOf(tree); return n && { role: n.props['role'], text: normText(n) } }
    const rows = Array.from({ length: 200 }, (_, i) => probe(i))
    const audit = { ok: true, clean: false, inspected: 500, findings: [{ kind: 'missing_evidence', decision_id: id, message: 'No proof.' }] }
    answerTrail(routeTrail({ decisions: rows, summary: summaryOf(500, 0), filters: {} }, audit))
    const m = mountDash(mockRest({}, { [`/trail/${id}`]: () => { if (down) throw new Error('502: {"detail":"Bad Gateway"}'); return { decision: probe(450) } } }))
    let tree = m.render()
    trailAction(tree, 'toggle-audit')
    tree = m.render()
    m.rests.length = 0
    await showDecision(tree, id)
    await tick()
    tree = m.render()
    expect(m.rests.map(r => r.path)).toEqual([`/trail/${id}`])
    expect(jumpAlert(tree)).toEqual({ role: 'alert', text: `Couldn’t load decision ${id}. GET /trail/${id} returned 502 . Nothing was changed. Retry` })
    expect(live(tree)).toBe(`Could not load decision ${id}: GET /trail/${id} returned 502.`)
    down = false
    await Promise.all(fire(find(must(alertOf(tree)), byAttr('data-action', 'retry'))).results)
    await tick()
    for (let i = 0; i < 3; i++) tree = m.render()
    expect(jumpAlert(tree)).toBeNull()
    expect(rowOf(tree, id) ? rowFlags(must(rowOf(tree, id))) : null).toEqual([id, 'true', 'true'])
    expect(live(tree)).toBe('Filters cleared · showing the flagged decision')
  })

  // Mounts the 200-row ledger with one audit finding for `id`, the audit list open; `extra` answers lookups.
  const auditJump = (id: string, extra: Record<string, () => unknown>) => {
    const rows = Array.from({ length: 200 }, (_, i) => probe(i))
    const audit = { ok: true, clean: false, inspected: 500, findings: [{ kind: 'missing_evidence', decision_id: id, message: 'No proof.' }] }
    answerTrail(routeTrail({ decisions: rows, summary: summaryOf(500, 0), filters: {} }, audit))
    const m = mountDash(mockRest({}, extra))
    trailAction(m.render(), 'toggle-audit')
    m.rests.length = 0
    return m
  }
  const jumpAlertText = (tree: unknown) => { const n = find(sec(tree), byAttr('data-alert', 'jump-alert')); return n ? normText(n.node) : null }

  test('a failed wide fallback is reported against GET /trail?limit=1000, not the single-row route', async () => {
    const id = 'd_probe_450'
    const m = auditJump(id, {
      [`/trail/${id}`]: () => { throw new Error('404: {"detail":"Not Found"}') },
      '/trail?limit=1000': () => { throw new Error('503: {"detail":"trail.db unreadable"}') }
    })
    await showDecision(m.render(), id)
    await tick()
    const tree = m.render()
    expect(m.rests.map(r => r.path)).toEqual([`/trail/${id}`, '/trail?limit=1000'])
    expect(jumpAlertText(tree)).toBe(`Couldn’t load decision ${id}. GET /trail?limit=1000 returned 503 . Nothing was changed. Retry`)
    expect(live(tree)).toBe(`Could not load decision ${id}: GET /trail?limit=1000 returned 503.`)
  })

  test('clearing the filters drops a pending lookup: its late failure restores no alert', async () => {
    const id = 'd_probe_450'
    const slow = deferred<unknown>()
    const m = auditJump(id, { [`/trail/${id}`]: () => slow.promise })
    const pending = showDecision(m.render(), id)
    trailQ(m.render(), 'zz-no-such-decision')
    trailAction(m.render(), 'clear')
    slow.reject(new Error('502: {"detail":"Bad Gateway"}'))
    await pending
    await tick()
    const tree = m.render()
    expect([jumpAlertText(tree), live(tree)]).toEqual([null, 'Filters cleared.'])
  })

  test('a stale lookup is dropped when another decision is followed first', async () => {
    const rows = [dec({ id: 'd_live_000001', ts: '2026-11-25T16:40:00.000000Z', phase: 'verify', actor: 'orchestrator', decision: 'retry_a', result: 'pass' })]
    const orig = (id: string, ts: string) => dec({ id, ts, phase: 'verify', actor: 'orchestrator', decision: 'first_try', result: 'reject' })
    const audit = { ok: true, clean: false, inspected: 3, findings: [
      { kind: 'missing_evidence', decision_id: 'd_orig_a00001', message: 'A has no proof.' },
      { kind: 'weak_evidence', decision_id: 'd_orig_b00001', message: 'B is weak.' },
    ] }
    const slowA = deferred<unknown>()
    answerTrail(routeTrail({ decisions: rows, summary: summaryOf(3, 0), filters: {} }, audit))
    const m = mountDash(mockRest({ '/trail/d_orig_b00001': { decision: orig('d_orig_b00001', '2026-11-20T10:00:00.000000Z') } }, { '/trail/d_orig_a00001': () => slowA.promise }))
    let tree = m.render()
    const scroll: unknown[] = []
    trackScroll(scroll)
    trailAction(tree, 'toggle-audit')
    tree = m.render()
    m.rests.length = 0
    const a = showDecision(tree, 'd_orig_a00001')
    tree = m.render()
    expect(live(tree)).toBe('Loading d_orig_a00001…')
    await showDecision(tree, 'd_orig_b00001')
    await tick()
    tree = m.render()
    slowA.resolve({ decision: orig('d_orig_a00001', '2026-11-21T10:00:00.000000Z') })
    await a
    await tick()
    tree = m.render()
    expect(m.rests.map(r => r.path)).toEqual(['/trail/d_orig_a00001', '/trail/d_orig_b00001'])
    expect(rowsOf(tree).map(rowFlags)).toEqual([['d_live_000001', 'false', 'false'], ['d_orig_b00001', 'true', 'true']])
    expect(scroll).toEqual([['trail-d_orig_b00001', SMOOTH]])
    expect(live(tree)).toBe('Filters cleared · showing the flagged decision')
  })
})

// --- base poll ----------------------------------------------------------------------------------------

describe('base poll', () => {
  test('refreshes the audit and the filtered page once, without timers of their own', async () => {
    const rows = TRAIL.slice(0, 4)
    const state = { stamp: 1000, audit: AUDIT_CLEAN as unknown, sigRows: [rows[0]] }
    const refetched: string[] = []
    const intervals: unknown[] = []
    const realSetInterval = globalThis.setInterval
    const newRow = dec({ id: 'd_sig_new0001', ts: '2026-11-25T17:00:00.000000Z', phase: 'verify', actor: 'orchestrator', decision: 'pr_merged', why: 'GraphQL readback after the poll.', result: 'merged' })
    const refetchAudit = () => { refetched.push('audit'); state.audit = AUDIT_FINDINGS }
    const refetchSignal = (key: readonly unknown[]) => () => { refetched.push(key.slice(3).join('/')); state.sigRows = [newRow, rows[0]] }
    answerTrail(opts => {
      if (opts.queryKey[2] === 'audit') return { ...ok(state.audit), refetch: refetchAudit }
      if (opts.queryKey.includes('signal')) return { ...ok({ decisions: state.sigRows, summary: {}, filters: {} }), refetch: refetchSignal(opts.queryKey) }
      return { ...ok({ decisions: rows, summary: summaryOf(4, 0), filters: {} }), dataUpdatedAt: state.stamp }
    })
    globalThis.setInterval = ((...a: Parameters<typeof setInterval>) => { intervals.push(a[1]); return realSetInterval(...a) }) as typeof setInterval
    try {
      const m = mountDash(mockRest({}))
      let tree = m.render()
      trailQ(tree, 'graphql')
      tree = m.render()
      await settle()
      tree = m.render()
      tree = m.render()
      expect([auditClean(tree), auditOf(tree), rowIds(tree)]).toEqual(['Audit clean', null, ['d_f012c8a47b99']])
      expect(refetched).toEqual([])
      state.stamp = 31000
      tree = m.render()
      tree = m.render()
      expect(auditClean(tree)).toBeNull()
      expect(must(auditOf(tree)).head).toContain('Audit findings · ')
      expect(rowIds(tree)).toEqual(['d_sig_new0001', 'd_f012c8a47b99'])
      for (let i = 0; i < 4; i++) tree = m.render()
      // Exactly one refresh each; no loop.
      expect([...refetched].sort()).toEqual(['audit', 'signal/key/q/graphql'])
    } finally {
      globalThis.setInterval = realSetInterval
    }
    expect(intervals).toEqual([])
    // The base query keeps the only interval.
    expect([...new Set(trailQs.filter(q => q.interval).map(q => `${q.key.join('/')}=${String(q.interval)}`))]).toEqual(['factonio/trail/200=30000'])
  })
})

// --- global audit inspection vs. workstream scope -------------------------------------------------------

const CLEAN_T = 'clean-workstream'
const GOV_INSPECT = (tree: unknown) => fire(find(get(tree, hasCls('fc-gov'), 'governance bar'), byAttr('data-action', 'inspect-audit')))

async function snapTrail(m: Mounted, tree: unknown) {
  const t = dhOf(tree)
  const audit = t === null ? null : auditOf(tree)
  return {
    active: activeTab(tree),
    base: baseQ().key,
    audit: lastQ(isAuditQ).key,
    auditRest: await runQ(m, isAuditQ),
    workstream: t === null ? null : workstreamValue(tree),
    expanded: audit === null ? null : audit.expanded,
    items: audit === null ? null : audit.items,
  }
}

function mountScoped(): Dash {
  env.queryData['models'] = ok({ models: {}, cross_model_warning: null })
  const scopedData = { decisions: [], summary: { total: 0, active: 0, superseded: 0, by_workstream: {} }, filters: { workstream: CLEAN_T } }
  answerTrail(opts => (opts.queryKey[2] === 'audit'
    ? ok(opts.queryKey[3] === 'all' ? AUDIT_FINDINGS : AUDIT_CLEAN)
    : ok(opts.queryKey.includes('workstream') ? scopedData : TRAIL_DATA)))
  return mountDash()
}

const renderAt = (m: Dash, hash: string, times: number): unknown => {
  let tree: unknown = null
  for (let i = 0; i < times; i++) tree = m.at(hash)
  return tree
}

const UNSCOPED = { base: ['factonio', 'trail', 200], audit: ['factonio', 'trail', 'audit', 'all'], auditRest: ['/trail/audit'], workstream: '', expanded: 'true', items: FINDING_IDS }
const CLEAN_SCOPED = { base: ['factonio', 'trail', 200, 'workstream', CLEAN_T], audit: ['factonio', 'trail', 'audit', CLEAN_T], auditRest: [`/trail/audit?workstream=${CLEAN_T}`], workstream: CLEAN_T, items: null }

describe('global audit inspection', () => {
  test('from a scoped route opens the unscoped audit findings', async () => {
    const m = mountScoped()
    const hash = `#/factonio?tab=overview&workstream=${CLEAN_T}`
    let tree = m.at(hash)
    expect([activeTab(tree), find(tree, hasCls('fc-gov')) !== null]).toEqual(['overview', true])
    GOV_INSPECT(tree)
    tree = renderAt(m, hash, 2)
    expect(await snapTrail(m, tree)).toEqual({ active: 'decisions', ...UNSCOPED })
    tree = renderAt(m, hash, 2)
    expect(await snapTrail(m, tree)).toEqual({ active: 'decisions', ...UNSCOPED })
  })

  test('a workstream deep link still scopes until a global inspect; a route change re-scopes', async () => {
    const m = mountScoped()
    const clean = `#/factonio?workstream=${CLEAN_T}`
    let tree = renderAt(m, clean, 2)
    // A clean scoped audit shows no findings list.
    expect(await snapTrail(m, tree)).toMatchObject({ active: 'decisions', ...CLEAN_SCOPED })
    GOV_INSPECT(tree)
    tree = renderAt(m, clean, 2)
    expect(await snapTrail(m, tree)).toMatchObject(UNSCOPED)
    tree = renderAt(m, `#/factonio?workstream=${encodeURIComponent(ACME_T)}`, 2)
    const c = await snapTrail(m, tree)
    expect([c.base, c.workstream]).toEqual([['factonio', 'trail', 200, 'workstream', ACME_T], ACME_T])
  })

  test('is not replayed when Decisions remounts for a new workstream', async () => {
    const m = mountScoped()
    const clean = `#/factonio?workstream=${CLEAN_T}`
    let tree = renderAt(m, clean, 2)
    GOV_INSPECT(tree)
    renderAt(m, clean, 2)
    renderAt(m, `#/factonio?workstream=${encodeURIComponent(ACME_T)}`, 2)
    tree = renderAt(m, `#/factonio?tab=overview&workstream=${encodeURIComponent(ACME_T)}`, 2)
    expect({ active: activeTab(tree), trail: dhOf(tree) !== null }).toEqual({ active: 'overview', trail: false })
    trailQs.length = 0
    tree = renderAt(m, clean, 3)
    expect(await snapTrail(m, tree)).toEqual({ active: 'decisions', expanded: null, ...CLEAN_SCOPED })
    GOV_INSPECT(tree)
    tree = renderAt(m, clean, 2)
    expect(await snapTrail(m, tree)).toEqual({ active: 'decisions', ...UNSCOPED })
  })
})

// --- superseded-hidden accounting -------------------------------------------------------------------

describe('superseded-hidden count', () => {
  test('excludes predecessors revealed by expanded chains, once per shared ancestor', () => {
    const at = (i: number) => new Date(Date.UTC(2026, 10, 26, 12, 0) - i * 60000).toISOString().replace('Z', '000Z')
    const row = (i: number, o: Rec) => dec({ ts: at(i), phase: 'design', card_id: 't_8bee4979', actor: 'human', decision: 'design_approved', why: 'w', result: 'approved', ...o })
    const fill = Array.from({ length: 60 }, (_, k) => row(10 + k, { id: `d_f${String(k).padStart(11, '0')}` }))
    const rows = [
      row(0, { id: 'd_x00000000001', supersedes_id: 'd_px000000001' }),
      row(1, { id: 'd_s10000000001', supersedes_id: 'd_a00000000001' }),
      row(2, { id: 'd_s20000000001', supersedes_id: 'd_a00000000001' }),
      ...fill,
      row(80, { id: 'd_y00000000001', supersedes_id: 'd_py000000001' }),
      row(90, { id: 'd_px000000001', is_superseded: true, superseded_by: ['d_x00000000001'] }),
      row(91, { id: 'd_a00000000001', is_superseded: true, superseded_by: ['d_s10000000001', 'd_s20000000001'] }),
      row(92, { id: 'd_py000000001', is_superseded: true, superseded_by: ['d_y00000000001'] }),
    ]
    answerTrail(routeTrail({ decisions: rows, summary: summaryOf(rows.length, 3), filters: {} }, AUDIT_CLEAN))
    const m = mountDash()
    let tree = m.render()
    const out: unknown[] = []
    const step = (name: string, fn?: () => unknown) => {
      if (fn) { fn(); tree = m.render() }
      out.push([name, shownMeta(tree), rowOf(tree, 'd_y00000000001') !== null])
    }
    step('initial')
    step('expand X', () => rowAction(tree, 'd_x00000000001', 'toggle-chain'))
    step('expand S1', () => rowAction(tree, 'd_s10000000001', 'toggle-chain'))
    step('expand S2', () => rowAction(tree, 'd_s20000000001', 'toggle-chain'))
    step('collapse S1', () => rowAction(tree, 'd_s10000000001', 'toggle-chain'))
    step('collapse X', () => rowAction(tree, 'd_x00000000001', 'toggle-chain'))
    step('load more', () => trailAction(tree, 'load-more'))
    step('expand Y', () => rowAction(tree, 'd_y00000000001', 'toggle-chain'))
    step('preset all resets page', () => trailPreset(tree, 'all'))
    step('show superseded', () => trailSup(tree, true))
    expect(out).toEqual([
      ['initial', '64 shown · 3 superseded hidden', false],
      ['expand X', '65 shown · 2 superseded hidden', false],
      ['expand S1', '66 shown · 1 superseded hidden', false],
      // S2 shares S1's ancestor: the revealed prior is counted once.
      ['expand S2', '66 shown · 1 superseded hidden', false],
      ['collapse S1', '66 shown · 1 superseded hidden', false],
      ['collapse X', '65 shown · 2 superseded hidden', false],
      // Y sits beyond the first 60-row page; it reveals its prior only once rendered and expanded.
      ['load more', '65 shown · 2 superseded hidden', true],
      ['expand Y', '66 shown · 1 superseded hidden', true],
      ['preset all resets page', '65 shown · 2 superseded hidden', false],
      ['show superseded', '67 shown', false],
    ])
  })
})

// --- memoization ------------------------------------------------------------------------------------

describe('useMemo semantics and memoized ledger transforms', () => {
  test('the harness Hooks.useMemo matches React dependency semantics', () => {
    const memoRunsFor = (depsSeq: ReadonlyArray<readonly unknown[] | undefined>) => {
      const h = new Hooks()
      let runs = 0
      for (const deps of depsSeq) {
        const prev = h.enter('probe')
        h.useMemo(() => ++runs, deps)
        h.leave(prev)
      }
      return runs
    }
    const obj = {}
    expect({
      sameDeps: memoRunsFor([[1, 'a'], [1, 'a'], [1, 'a']]),
      nan: memoRunsFor([[NaN], [NaN]]),
      signedZero: memoRunsFor([[0], [-0]]),
      noDeps: memoRunsFor([undefined, undefined, undefined]),
      lengthChange: memoRunsFor([[1], [1, 2]]),
      emptyDeps: memoRunsFor([[], [], []]),
      sameObject: memoRunsFor([[obj], [obj]]),
      freshObject: memoRunsFor([[{}], [{}]]),
    }).toEqual({ sameDeps: 1, nan: 1, signedZero: 2, noDeps: 3, lengthChange: 2, emptyDeps: 1, sameObject: 1, freshObject: 2 })
  })

  // A memo recompute replaces its `{ deps, value }` store slot (a cache hit returns the stored value and
  // leaves the slot untouched), so slot identity across renders counts recomputes without instrumenting
  // production code. `chainMap[id]` and the rendered page row are read from those memo values.
  interface MemoSlot { deps: unknown; value: unknown }
  const isMemoSlot = (v: unknown): v is MemoSlot => isRec(v) && Object.keys(v).join() === 'deps,value'
  const memoSlots = (scope: string): Map<string, MemoSlot> =>
    new Map([...env.hooks.store].filter((e): e is [string, MemoSlot] => e[0].includes(scope) && isMemoSlot(e[1])))
  const snap = () => memoSlots('/TrailSection')
  const delta = (before: Map<string, MemoSlot>) => [...snap()].filter(([k, s]) => before.get(k) !== s).length
  const chainFor = (id: string): unknown => {
    for (const s of memoSlots('/TrailSection#').values()) {
      const v = s.value
      if (isRec(v) && !Array.isArray(v) && isRec(v[id]) && 'priors' in v[id]) return v[id]
    }
    return null
  }
  const pageRow = (id: string): unknown => {
    for (const s of memoSlots('/TrailLedger#').values()) {
      const hit = Array.isArray(s.value) ? s.value.find((x: unknown) => isRec(x) && x['id'] === id) : undefined
      if (hit !== undefined) return hit
    }
    return null
  }

  test('derived transforms are memoized across unrelated state', () => {
    const CHAINED = 'd_c4f08e2a91b7'
    let route: Route = routeTrail(TRAIL_DATA, AUDIT_FINDINGS)
    answerTrail(opts => route(opts))
    const m = mountDash()
    let tree = m.render()
    trailPreset(tree, 'all')
    tree = m.render()
    const chain0 = must(chainFor(CHAINED), 'chain')
    const row0 = must(pageRow(CHAINED), 'row')
    let before = snap()
    const slots = before.size
    expect(slots).toBeGreaterThanOrEqual(10)
    tree = m.render()
    expect(delta(before)).toBe(0)
    // Opening/closing the modal, toggling the audit banner or a row recompute nothing.
    before = snap()
    trailAction(tree, 'log-decision')
    tree = m.render()
    expect({ recomputed: delta(before), open: attrOr(get(sec(tree), hasCls('fc-m')), 'data-modal'), chainSame: chainFor(CHAINED) === chain0 }).toEqual({ recomputed: 0, open: 'fc-hd', chainSame: true })
    before = snap()
    trailAction(tree, 'cancel-modal')
    tree = m.render()
    expect({ recomputed: delta(before), open: find(sec(tree), hasCls('fc-m')) }).toEqual({ recomputed: 0, open: null })
    before = snap()
    trailAction(tree, 'toggle-audit')
    tree = m.render()
    expect({ recomputed: delta(before), expanded: must(auditOf(tree)).expanded, chainSame: chainFor(CHAINED) === chain0 }).toEqual({ recomputed: 0, expanded: 'true', chainSame: true })
    before = snap()
    rowAction(tree, CHAINED, 'toggle-row')
    tree = m.render()
    expect({ recomputed: delta(before), expanded: must(rowOf(tree, CHAINED)).props['aria-expanded'] }).toEqual({ recomputed: 0, expanded: 'true' })
    // A phase filter's page of already-loaded decisions only recomputes filter-dependent slots.
    before = snap()
    trailSelect(tree, 'phase', 'verify')
    tree = m.render()
    const signalKey = ['factonio', 'trail', 200, 'signal', 'all', 'phase', 'verify']
    const phase = delta(before)
    expect([rowIds(tree), chainFor(CHAINED) === chain0, pageRow(CHAINED) === row0, lastQ(isSignalQ).key]).toEqual([[CHAINED], true, true, signalKey])
    expect(phase).toBeGreaterThan(0)
    expect(phase).toBeLessThan(Math.floor(slots / 2))
    // A filtered page carrying a genuinely new decision rebuilds the ledger input once, bounded by the slots.
    before = snap()
    const freshRow = { ...(row0 as Rec), id: 'd_9f0e1d2c3b4a', ts: '2020-01-01T00:00:00Z', supersedes_id: undefined, is_superseded: false }
    const basePoll = route
    route = opts => (opts.queryKey.includes('signal') ? ok({ ...TRAIL_DATA, decisions: [freshRow] }) : basePoll(opts))
    tree = m.render()
    const page = delta(before)
    expect([lastQ(isSignalQ).key, rowIds(tree).includes('d_9f0e1d2c3b4a'), pageRow(CHAINED) === row0, chainFor(CHAINED) === chain0]).toEqual([signalKey, true, true, false])
    expect(page).toBeGreaterThan(phase)
    expect(page).toBeLessThanOrEqual(slots)
    // A fresh base-poll payload invalidates the ledger transforms and rebuilds the chain.
    before = snap()
    route = routeTrail({ ...TRAIL_DATA, decisions: [...TRAIL] }, AUDIT_FINDINGS)
    tree = m.render()
    const chain = must(chainFor(CHAINED)) as { priors: Rec[] }
    expect(chain === chain0).toBe(false)
    expect(delta(before)).toBeGreaterThan(phase)
    expect(chain.priors.map(p => p['id'])).toEqual(['d_9a1e4c0b2f31'])
  })
})

// --- split-backtick barrier -------------------------------------------------------------------------

const isBlank = (node: unknown): boolean => node === null || node === undefined || typeof node === 'boolean'

function pushPropStrings(props: Rec, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children' || k === 'style') continue
    if (typeof v === 'string') out.push(v)
    else if (isRec(v) && !Array.isArray(v)) out.push(JSON.stringify(v))
  }
}

/** Every text node plus string / JSON-serialized object attributes, like the SMOKE `allStrings`. */
function allStrings(node: unknown, out: string[] = []): string[] {
  if (isBlank(node)) return out
  if (typeof node === 'string' || typeof node === 'number') out.push(String(node))
  else if (Array.isArray(node)) for (const n of node) allStrings(n, out)
  else if (isRec(node) && isRec(node['props'])) {
    pushPropStrings(node['props'], out)
    allStrings(node['props']['children'], out)
  }
  return out
}
const leaks = (node: unknown): string[] => (node ? [text(node), ...allStrings(node)].filter(x => /holdout/i.test(x.replace(/\p{Cf}/gu, ''))) : [])

const SB_META = 'tozes-factonio-enrich-cards-metadata'

describe('split-backtick barrier', () => {
  const SPLIT = 'See `hold`out/scenarios.json'
  const meta = { workstream: SB_META, repo_slug: 'tozes-factonio', phase: 'verify', card_id: 't_a1b2c3d4', actor: 'orchestrator' }
  const rows = [
    dec({ ...meta, id: 'd_split0000001', ts: '2026-11-25T18:00:00.000000Z', decision: SPLIT, why: SPLIT, result: 'pass', supersedes_id: 'd_split0000000' }),
    dec({ ...meta, id: 'd_split0000000', ts: '2026-11-25T17:30:00.000000Z', decision: 'check `hold`out', why: SPLIT, result: 'reject', superseded_by: ['d_split0000001'], is_superseded: true }),
    dec({ ...meta, id: 'd_split0000002', ts: '2026-11-25T17:00:00.000000Z', decision: 'rerun_ci_pre_gate after `npm test`', why: 'Ran `npm test`.', result: 'pass' }),
  ]
  const data = { decisions: rows, summary: { total: 3, active: 2, superseded: 1, by_workstream: { [SB_META]: 3 } }, filters: {} }
  const pick = (tree: unknown, id: string) => {
    const r = must(rowOf(tree, id))
    const t = h3Title(r)
    const chain = chainOf(tree, id)
    return { title: t.title, tooltip: t.tooltip, why: optText(r, hasCls('fc-dh-why')), chain: chain === null ? null : chain.items.map(i => i.text) }
  }

  test('never reconstructs the restricted text on the dashboard, in search, or in the supersede quote', () => {
    answerTrail(routeTrail(data, { ok: true, clean: false, inspected: 3, findings: [{ kind: 'weak_evidence', decision_id: 'd_split0000002', message: SPLIT }] }))
    const m = mountDash()
    let tree = m.render()
    trailPreset(tree, 'all')
    tree = m.render()
    trailSup(tree, true)
    tree = m.render()
    rowAction(tree, 'd_split0000001', 'toggle-chain')
    tree = m.render()
    trailAction(tree, 'toggle-audit')
    tree = m.render()
    expect(leaks(sec(tree))).toEqual([])
    expect(pick(tree, 'd_split0000001')).toMatchObject({ title: 'Details withheld', tooltip: null, why: '' })
    expect(pick(tree, 'd_split0000000')).toMatchObject({ title: 'Details withheld (superseded)', tooltip: null, why: '' })
    const banner = normText(get(sec(tree), hasCls('fc-dh-audit')))
    expect(banner).toContain('weak evidence · d_split0000002')
    expect(banner).not.toContain('scenarios')
    // Paired backticks that join nothing restricted still render as code.
    expect(pick(tree, 'd_split0000002')).toEqual({ title: 'Rerun CI pre-gate after npm test', tooltip: 'rerun_ci_pre_gate after npm test', why: 'Ran npm test .', chain: null })
    // Search is no oracle for the withheld row: neither the joined word, its path nor the stand-in finds it.
    const search: Rec = {}
    for (const q of ['holdout', 'scenarios.json', 'withheld', 'npm test']) {
      trailQ(tree, q)
      tree = m.render()
      search[q] = rowIds(tree)
    }
    expect(search).toEqual({ holdout: [], 'scenarios.json': [], withheld: [], 'npm test': ['d_split0000002'] })
    trailQ(tree, '')
    tree = m.render()
    rowAction(tree, 'd_split0000001', 'toggle-row')
    tree = m.render()
    rowAction(tree, 'd_split0000001', 'supersede')
    tree = m.render()
    const modal = get(tree, hasCls('fc-m'), 'modal')
    const quote = get(modal, hasCls('fc-m-quote'))
    expect(leaks(modal)).toEqual([])
    expect({ target: quote.props['data-target'], text: normText(quote) }).toEqual({ target: 'd_split0000001', text: 'Details withheld · verify · pass · d_split0000001' })
  })

  test('never reconstructs the restricted text in the sidebar trail strip', () => {
    env.queryData = { cards: ok({ cards: CARDS }), trail: ok(data) }
    const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
    let tree = m.render()
    fire(find(must(secOf(tree, SB_META)), byAttr('data-action', 'toggle-trail')))
    tree = m.render()
    const items = must(must(stripOf(tree, SB_META)).list).items.filter(i => String(i.id).startsWith('d_split')).map(i => [i.id, i.title])
    expect(items).toEqual([['d_split0000001', 'Details withheld'], ['d_split0000000', 'Details withheld'], ['d_split0000002', 'Rerun CI pre-gate after npm test']])
    expect(leaks(secOf(tree, SB_META))).toEqual([])
  })
})

// --- server-filtered pages at scale -----------------------------------------------------------------

describe('scale filtering', () => {
  test('a workstream, repository or phase filter loads its server page; the polled base stays unscoped', async () => {
    const OLD = 'omnim-ai-older-workstream'
    const oldRow = { id: 'd_old0000000a1', ts: '2026-10-01T10:00:00Z', decision: 'escape_gap_analysis_t_9e7cc799', phase: 'verify', actor: 'orchestrator', workstream: OLD, repo_slug: 'acme-api', result: 'pass', why: 'Ran `npm test` twice; stray ` tick', evidence: {} }
    const codeRow = { ...oldRow, id: 'd_old0000000b2', ts: '2026-10-01T09:00:00Z', decision: 'rerun_ci_pre_gate after `npm test`', why: '' }
    const base = { ...TRAIL_DATA, summary: { ...TRAIL_SUMMARY, by_workstream: { ...TRAIL_SUMMARY.by_workstream, [OLD]: 1 } } }
    const refetches: number[] = []
    let sig: Rec = { ...LOADING, isFetching: true }
    answerTrail(opts => {
      if (opts.queryKey[2] === 'audit') return ok(AUDIT_CLEAN)
      return opts.queryKey.includes('signal') ? sig : ok(base)
    })
    const m = mountDash()
    let tree = m.render()
    trailPreset(tree, 'all')
    tree = m.render()
    // The polled base page stays unscoped, so older workstreams from summary.by_workstream stay selectable.
    expect(findAll(selectNode(tree, 'workstream'), n => n.type === 'option').map(o => o.node.props['value'])).toContain(OLD)
    trailSelect(tree, 'workstream', OLD)
    tree = m.render()
    const pendingKey = lastQ(isSignalQ).key
    expect(await runQ(m, isSignalQ)).toEqual([`/trail?workstream=${OLD}&limit=200`])
    expect(pendingKey).toEqual(['factonio', 'trail', 200, 'signal', 'all', 'workstream', OLD])
    expect(baseQ()).toEqual({ key: ['factonio', 'trail', 200], interval: 30000 })
    // In flight with zero local matches: skeleton, never a false "No decisions match".
    const s = sec(tree)
    expect([s.props['data-state'], s.props['aria-busy'], find(s, byCls('fc-trail-state'))]).toEqual(['loading', 'true', null])
    expect(findAll(s, hasCls('fc-dh-skel')).length).toBeGreaterThan(0)
    // The returned rows merge into the ledger, titles humanized and backticks rendered as <code>.
    sig = ok({ decisions: [oldRow, codeRow], summary: { total: 2 }, filters: {} })
    tree = m.render()
    expect([sec(tree).props['data-state'], rowIds(tree)]).toEqual(['populated', ['d_old0000000a1', 'd_old0000000b2']])
    const oldR = must(rowOf(tree, oldRow.id))
    expect(h3Title(oldR).title).toBe('Escape gap analysis t_9e7cc799')
    expect(findAll(get(oldR, hasCls('fc-dh-why')), n => n.type === 'code').map(c => normText(c.node))).toEqual(['npm test'])
    // No literal backtick reaches the ledger.
    expect(allStrings(sec(tree)).filter(x => x.includes('`'))).toEqual([])
    const code = h3Title(must(rowOf(tree, codeRow.id)))
    expect(code).toEqual({ title: 'Rerun CI pre-gate after npm test', tooltip: 'rerun_ci_pre_gate after npm test', codes: ['npm test'] })
    // A failed filtered page surfaces a retryable alert; the ledger falls back to loaded matches.
    sig = { data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":"trail.db unreadable"}'), refetch: () => { refetches.push(1); return Promise.resolve() } }
    trailSelect(tree, 'workstream', '')
    tree = m.render()
    trailSelect(tree, 'repo', 'acme-web')
    tree = m.render()
    const failed = get(sec(tree), byAttr('data-alert', 'signal-alert'), 'signal alert')
    expect(lastQ(isSignalQ).key).toEqual(['factonio', 'trail', 200, 'signal', 'all', 'repo', 'acme-web'])
    expect(failed.props['role']).toBe('alert')
    expect(normText(failed)).toContain('Couldn’t load the filtered decisions.')
    expect(normText(failed)).toContain('GET /trail returned 503')
    expect(sec(tree).props['data-state']).toBe('filtered')
    fire(find(failed, byAttr('data-action', 'retry')))
    expect(refetches.length).toBe(1)
    trailSelect(tree, 'repo', '')
    tree = m.render()
    trailSelect(tree, 'phase', 'gate')
    m.render()
    expect(await runQ(m, isSignalQ)).toEqual(['/trail?limit=200&phase=gate'])
    expect(polling()).toEqual(['factonio/trail/200'])
  })
})

// --- sidebar trail strip + card drawer --------------------------------------------------------------

const NOW = Math.floor(Date.now() / 1000)
const ago = (s: number) => NOW - s
const SB_SIDEBAR = 'tozes-factonio-improve-factonio-sidebar'
const SB_PILL = 'tozes-factonio-statusbar-pill-counts'
const PR44 = { repo: 'tozes/factonio', number: 44, url: 'https://github.com/tozes/factonio/pull/44' }
const PR42 = { repo: 'tozes/factonio', number: 42, url: 'https://github.com/tozes/factonio/pull/42' }
const PR39 = { repo: 'tozes/factonio', number: 39, url: 'https://github.com/tozes/factonio/pull/39' }
const cardBase = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const card = (o: Rec): Rec => ({ ...cardBase, ...o })
// Same fixture as the approved design/preview.html.
const CARDS = [
  card({ id: 't_4ab36a09', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'define', status: 'done', title: '[define] Spec: hideable Factonio tab in the left sidebar', model: 'claude-opus-4-1', created_at: ago(9000), started_at: ago(8980), completed_at: ago(8420), elapsed_seconds: 560, active_duration_seconds: 318, summary: 'Acceptance criteria written.' }),
  card({ id: 't_4ab36a0b', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'design', status: 'done', title: '[design] sidebar previews', parents: ['t_4ab36a09'], created_at: ago(8400), started_at: ago(8390), completed_at: ago(7100), elapsed_seconds: 1290, active_duration_seconds: 744 }),
  card({ id: 't_4ab36a0d', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'implement', status: 'done', title: '[implement] Tabbed sidebar pane with scope, status and phase filters', parents: ['t_4ab36a0b'], pr: PR44, created_at: ago(7000), started_at: ago(6990), completed_at: ago(4600), elapsed_seconds: 2390, active_duration_seconds: 1505 }),
  card({ id: 't_4ab36a10', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] Review PR #44 against SPEC.md', model: 'gpt-5', provider: 'openai', parents: ['t_4ab36a0d'], pr: PR44, created_at: ago(4500), started_at: ago(4490), completed_at: ago(4010), elapsed_seconds: 480, active_duration_seconds: 402 }),
  card({ id: 't_4ab36a11', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'verify-blackbox', status: 'done', verdict: 'reject', last_outcome: 'changes_requested', title: '[verify-blackbox] Keyboard and theme acceptance run', model: 'gpt-5', provider: 'openai', parents: ['t_4ab36a0d'], pr: PR44, created_at: ago(4500), started_at: ago(4480), completed_at: ago(3300), elapsed_seconds: 1180, active_duration_seconds: 960, summary: 'Collapsed workstream header is skipped by Tab.' }),
  card({ id: 't_4ab36a14', workstream: SB_SIDEBAR, session_id: 'sess_9c41e2', phase: 'implement', status: 'blocked', block_kind: 'needs_input', block_reason: 'Should expanded/collapsed workstreams persist across app restarts?', last_outcome: null, title: '[implement] Fix round 1: focus order and callout contrast', parents: ['t_4ab36a11'], created_at: ago(3200), started_at: ago(3190), elapsed_seconds: 3190, active_duration_seconds: 212 }),
  card({ id: 't_7d21c0e5', workstream: SB_META, session_id: 'sess_51d0aa', phase: 'define', status: 'done', title: '[define] Spec: additive /cards metadata fields', created_at: ago(6200), started_at: ago(6190), completed_at: ago(5900), elapsed_seconds: 290, active_duration_seconds: 240 }),
  card({ id: 't_7d21c0e6', workstream: SB_META, session_id: 'sess_51d0aa', phase: 'implement', status: 'done', title: '[implement] Add workstream index to kanban card query', parents: ['t_7d21c0e5'], pr: PR42, created_at: ago(5800), started_at: ago(5790), completed_at: ago(5200), elapsed_seconds: 590, active_duration_seconds: 410 }),
  card({ id: 't_a1b2c3d4', workstream: SB_META, session_id: 'sess_51d0aa', phase: 'implement', status: 'review', runs: 2, title: '[implement] Enrich /cards metadata in metrics.py', parents: ['t_7d21c0e5', 't_7d21c0e6'], pr: PR42, created_at: ago(5100), started_at: ago(1200), completed_at: null, elapsed_seconds: 412, active_duration_seconds: 185, summary: 'Added additive card fields and updated unit tests.', last_outcome: 'review_requested' }),
  card({ id: 't_a1b2c3e0', workstream: SB_META, session_id: 'sess_51d0aa', phase: 'verify-diff', status: 'running', runs: 2, last_outcome: 'failed', last_error: 'Run 1 exited: GitHub API 502 while fetching the PR diff.', title: '[verify-diff] Re-check PR #42 after rework', model: 'gpt-5', provider: 'openai', parents: ['t_a1b2c3d4'], pr: PR42, created_at: ago(700), started_at: ago(220), elapsed_seconds: 700, active_duration_seconds: 96 }),
  card({ id: 't_a1b2c3e1', workstream: SB_META, session_id: 'sess_51d0aa', phase: 'verify-blackbox', status: 'todo', last_outcome: null, title: '[verify-blackbox] API contract run for /cards', model: null, provider: null, parents: ['t_a1b2c3d4'], created_at: ago(700), started_at: null, elapsed_seconds: 0, active_duration_seconds: 0 }),
  card({ id: 't_39c1aa01', workstream: SB_PILL, session_id: 'sess_0b77f3', phase: 'define', status: 'done', title: '[define] Status pill counts spec', created_at: ago(90000), started_at: ago(89990), completed_at: ago(89700), elapsed_seconds: 290, active_duration_seconds: 210 }),
  card({ id: 't_39c1aa02', workstream: SB_PILL, session_id: 'sess_0b77f3', phase: 'design', status: 'done', title: '[design] Status pill states', created_at: ago(89600), started_at: ago(89590), completed_at: ago(89000), elapsed_seconds: 590, active_duration_seconds: 380 }),
  card({ id: 't_39c1aa03', workstream: SB_PILL, session_id: 'sess_0b77f3', phase: 'implement', status: 'done', pr: PR39, title: '[implement] Running/blocked counts in the status bar', created_at: ago(88900), started_at: ago(88890), completed_at: ago(87000), elapsed_seconds: 1890, active_duration_seconds: 1220 }),
  card({ id: 't_39c1aa04', workstream: SB_PILL, session_id: 'sess_0b77f3', phase: 'verify-diff', status: 'done', verdict: 'pass', pr: PR39, title: '[verify-diff] Review PR #39', created_at: ago(86900), started_at: ago(86890), completed_at: ago(86500), elapsed_seconds: 390, active_duration_seconds: 330 }),
  card({ id: 't_39c1aa05', workstream: SB_PILL, session_id: 'sess_0b77f3', phase: 'verify-blackbox', status: 'done', verdict: 'pass', pr: PR39, title: '[verify-blackbox] Status pill acceptance run', created_at: ago(86900), started_at: ago(86880), completed_at: ago(86100), elapsed_seconds: 780, active_duration_seconds: 640 }),
]
const sbDec = (o: Rec): Rec => dec({ workstream: SB_META, repo_slug: 'tozes-factonio', ...o })
const SB_TRAIL = [
  sbDec({ id: 'd_m7', ts: '2026-11-25T16:40:00.000000Z', phase: 'verify', card_id: 't_a1b2c3e0', actor: 'watchdog', decision: 'stall_detected', why: 'No side effect for 27 minutes.', evidence: { worker_pid: 4821, side_effect_age_s: 1620, card_id: 't_a1b2c3e0' }, result: 'stalled' }),
  sbDec({ id: 'd_m6', ts: '2026-11-25T16:30:00.000000Z', phase: 'gate', card_id: 't_a1b2c3d4', actor: 'orchestrator', decision: 'change_gate', why: 'All merge gate tiers clear.', evidence: { pr_number: 42, head_sha: 'abcdef1234', patch_id: '91e4f0a2c7', tests_passed: 88, card_id: 't_a1b2c3d4' }, result: 'ready', supersedes_id: 'd_m3' }),
  sbDec({ id: 'd_m5', ts: '2026-11-25T16:20:00.000000Z', phase: 'implement', card_id: 't_a1b2c3d4', actor: 'worker', decision: 'fix_round', why: 'Rework after diff review.', evidence: {}, result: 'recorded' }),
  sbDec({ id: 'd_m4', ts: '2026-11-25T16:10:00.000000Z', phase: 'design', card_id: 't_x', actor: 'human', decision: 'design_approved', why: '', evidence: {}, result: 'approved' }),
  sbDec({ id: 'd_m3', ts: '2026-11-25T16:00:00.000000Z', phase: 'gate', card_id: 't_a1b2c3d4', actor: 'orchestrator', decision: 'change_gate', why: 'e2e flaked.', evidence: { pr_number: 42 }, result: 'blocked', superseded_by: ['d_m6'], is_superseded: true }),
  sbDec({ id: 'd_m2', ts: '2026-11-25T15:50:00.000000Z', phase: 'define', card_id: 't_7d21c0e5', actor: 'orchestrator', decision: 'start_workstream', why: 'Started.', evidence: {}, result: 'spawned' }),
  sbDec({ id: 'd_m1', ts: '2026-11-25T15:40:00.000000Z', phase: 'define', card_id: 't_7d21c0e5', actor: 'orchestrator', decision: 'escape_noted', why: '', evidence: {}, result: 'recorded' }),
  sbDec({ id: 'd_s1', ts: '2026-11-25T14:00:00.000000Z', workstream: SB_SIDEBAR, phase: 'verify', card_id: 't_4ab36a11', actor: 'orchestrator', decision: 'spawn_verify', why: 'PR #44 opened.', evidence: { pr_number: 44 }, result: 'spawned' }),
]
const SB_DATA = { decisions: SB_TRAIL, summary: { total: 8 }, filters: {} }

const secOf = (tree: unknown, workstream: string): HostNode | null => find(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream)?.node ?? null

function flatKids(v: unknown, out: unknown[] = []): unknown[] {
  if (Array.isArray(v)) for (const x of v) flatKids(x, out)
  else if (v !== null && v !== undefined && v !== false) out.push(v)
  return out
}

function readSbItem(it: HostNode) {
  const tag = (h: HostNode) => {
    const phase = h.props['data-phase']
    return { text: normText(h), tone: attrOr(h, 'data-tone'), ...(phase === undefined ? {} : { phase }) }
  }
  return {
    id: it.props['data-id'],
    superseded: it.props['data-superseded'],
    tags: findAll(get(it, byCls('fc-sb-trail-top')), byCls('fc-sb-tag')).map(h => tag(h.node)),
    supTag: find(it, byCls('fc-sb-trail-sup')) !== null,
    title: normText(get(it, byCls('fc-sb-trail-title'))),
    why: optText(it, byCls('fc-sb-trail-why')),
    chips: findAll(it, byCls('fc-sb-chip')).map(h => ({ ev: h.node.props['data-ev'], text: normText(h.node), tone: attrOr(h.node, 'data-tone'), title: h.node.props['title'] })),
  }
}

function readSbList(list: HostNode) {
  return { id: list.props['id'], label: list.props['aria-label'], items: findAll(list, byCls('fc-sb-trail-item')).map(h => readSbItem(h.node)), more: optText(list, byCls('fc-sb-trail-more')) }
}

function stripOf(tree: unknown, workstream: string) {
  const s = secOf(tree, workstream)
  const st = s === null ? null : find(s, byCls('fc-sb-trail'))
  if (s === null || st === null) return null
  const btn = get(st.node, byCls('fc-sb-trail-toggle'))
  const list = find(st.node, byCls('fc-sb-trail-list'))
  const last = flatKids(get(s, byCls('fc-sb-ws-body')).props['children']).at(-1)
  const flag = find(btn, byCls('fc-sb-trail-flag'))
  return {
    isLastChild: isRec(last) && isRec(last['props']) && last['props']['className'] === 'fc-sb-trail',
    action: btn.props['data-action'], text: normText(btn), expanded: attrOr(btn, 'aria-expanded'), controls: attrOr(btn, 'aria-controls'),
    disabled: btn.props['disabled'] === true, busy: attrOr(btn, 'aria-busy'),
    flag: flag === null ? null : normText(flag.node), flagTitle: flag === null ? null : flag.node.props['title'],
    list: list === null ? null : readSbList(list.node),
  }
}

function drawerDecisions(tree: unknown, id: string) {
  const art = must(find(tree, n => n.type === 'article' && n.props['data-id'] === id), `card ${id}`)
  const dl = get(art.node, n => n.type === 'dl')
  const dd = find(dl, n => n.type === 'dd' && n.props['data-field'] === 'decisions')
  return {
    dt: optText(dl, n => n.type === 'dt' && n.props['className'] === 'fc-sb-full fc-sb-trail-dt'),
    ddClass: dd?.node.props['className'],
    text: dd === null ? null : normText(dd.node),
    items: dd === null ? [] : findAll(dd.node, byCls('fc-sb-trail-item')).map(h => readSbItem(h.node)),
    fieldOrder: findAll(dl, n => n.type === 'dd').map(h => h.node.props['data-field']),
  }
}

function mountSidebar(trail: Rec, cards: unknown = CARDS): Mounted {
  trailQs.length = 0
  env.queryData = { cards: ok({ cards }) }
  answerTrail(() => trail)
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const fireIn = (tree: unknown, workstream: string, action: string) => fire(find(must(secOf(tree, workstream), workstream), byAttr('data-action', action)))

describe('sidebar trail strip', () => {
  test('the trail query is visibility aware', async () => {
    let visible = true
    const restore = patchHost({ paneVisibility: () => ({ get: () => visible, subscribe: () => () => undefined }) })
    try {
      const m = mountSidebar(LOADING)
      m.render()
      expect(baseQ()).toEqual({ key: ['factonio', 'trail', 200], interval: 15000 })
      expect(await runQ(m, isBaseQ)).toEqual(['/trail?limit=200'])
      visible = false
      m.render()
      expect(baseQ().interval).toBe(false)
    } finally {
      restore()
    }
  })

  test('loading state: a disabled busy strip and a loading drawer row', () => {
    const m = mountSidebar(LOADING)
    const tree = openDrawer(m, m.render(), 't_a1b2c3d4')
    const strip = must(stripOf(tree, SB_META))
    expect([strip.text, strip.disabled, strip.busy, strip.isLastChild]).toEqual(['Loading decisions…', true, 'true', true])
    expect(drawerDecisions(tree, 't_a1b2c3d4')).toMatchObject({ dt: 'Decisions', text: 'Loading…' })
  })

  test('workstream counts and expandable rows', () => {
    const m = mountSidebar(ok(SB_DATA))
    let tree = m.render()
    const meta = must(stripOf(tree, SB_META))
    expect(meta.text).toBe('7 decisions verify · gate · build · +2 1')
    expect(meta.expanded).toBe('false')
    // One active bad-tone decision; the superseded blocked one is excluded.
    expect([meta.flag, meta.flagTitle]).toEqual(['1', '1 active decision need attention: stalled'])
    expect([meta.isLastChild, meta.list]).toEqual([true, null])
    expect(must(stripOf(tree, SB_SIDEBAR)).text).toBe('1 decision verify')
    // A collapsed workstream shows no strip.
    expect(secOf(tree, SB_PILL)).not.toBeNull()
    expect(stripOf(tree, SB_PILL)).toBeNull()
    // The strip sits after the delivery units, outside them.
    expect(findAll(must(secOf(tree, SB_META)), byCls('fc-sb-unit')).length).toBe(1)
    fireIn(tree, SB_META, 'toggle-trail')
    tree = m.render()
    const e = must(stripOf(tree, SB_META))
    const list = must(e.list)
    expect(e.expanded).toBe('true')
    expect(e.controls).toBe(list.id)
    expect(list.label).toBe('Decisions for this workstream, newest first')
    expect(list.items.map(i => i.id)).toEqual(['d_m7', 'd_m6', 'd_m5', 'd_m4', 'd_m3'])
    expect(list.more).toBe('+2 older Open in Decision Trail ›')
    const items = Object.fromEntries(list.items.map(i => [String(i.id), i]))
    const m7 = must(items['d_m7'])
    const m6 = must(items['d_m6'])
    const m5 = must(items['d_m5'])
    expect(m7.tags).toEqual([{ text: 'verify', tone: null, phase: 'verify' }, { text: 'stalled', tone: 'reject' }])
    expect(m5.tags[0]).toEqual({ text: 'build', tone: null, phase: 'implement' })
    expect(m6.tags[1]).toEqual({ text: 'ready', tone: 'pass' })
    expect(m6.chips.map(c => c.text)).toEqual(['Change #42', 'abcdef1', 'patch-id 91e4f0a', '+2'])
    expect(m6.chips[3]?.title).toBe('tests_passed 88, card_id t_a1b2c3d4')
    // No why text in the workstream list.
    expect(m6.why).toBeNull()
    expect(m5.tags[1]?.tone).toBe('info')
    // fix_round reads as the GLOSSARY.md Retry term.
    expect(m5.title).toBe('Retry')
    env.navigations.length = 0
    fireIn(tree, SB_META, 'open-trail')
    expect(env.navigations).toEqual([`/factonio?workstream=${SB_META}`])
    fireIn(tree, SB_SIDEBAR, 'toggle-trail')
    tree = m.render()
    expect(must(must(stripOf(tree, SB_SIDEBAR)).list).more).toBe('Full ledger Open in Decision Trail ›')
    fireIn(tree, SB_META, 'toggle-trail')
    tree = m.render()
    expect(must(stripOf(tree, SB_META)).expanded).toBe('false')
  })

  test('superseded rows carry the superseded marker', () => {
    const m = mountSidebar(ok(SB_DATA))
    let tree = m.render()
    fireIn(tree, SB_META, 'toggle-trail')
    tree = m.render()
    const items = Object.fromEntries(must(must(stripOf(tree, SB_META)).list).items.map(i => [String(i.id), i]))
    expect([items['d_m3']?.superseded, items['d_m3']?.supTag]).toEqual(['true', true])
    expect([items['d_m6']?.superseded, items['d_m6']?.supTag]).toEqual(['false', false])
  })

  test('the card drawer lists the card decisions before the Worker summary', () => {
    const m = mountSidebar(ok(SB_DATA))
    let tree = openDrawer(m, m.render(), 't_a1b2c3d4')
    const dr = drawerDecisions(tree, 't_a1b2c3d4')
    expect([dr.dt, dr.ddClass]).toEqual(['Decisions · 3', 'fc-sb-full fc-sb-trail-dd'])
    expect(dr.fieldOrder.slice(-2)).toEqual(['decisions', 'summary'])
    expect(dr.items.map(i => i.id)).toEqual(['d_m6', 'd_m5', 'd_m3'])
    expect(dr.items[0]?.why).toBe('All merge gate tiers clear.')
    expect(dr.items.flatMap(i => i.chips.map(c => c.ev))).not.toContain('card_id')
    expect(dr.items[0]?.chips.at(-1)).toEqual({ ev: 'more', text: '+1', tone: null, title: 'tests_passed 88' })
    expect(dr.items[2]?.supTag).toBe(true)
    tree = openDrawer(m, tree, 't_a1b2c3e1')
    expect(drawerDecisions(tree, 't_a1b2c3e1')).toMatchObject({ dt: 'Decisions · 0', text: 'None recorded' })
  })

  test('filtered, empty and error states', () => {
    let m = mountSidebar(ok(SB_DATA))
    let tree = m.render()
    // Card filters narrow cards, never the workstream ledger; the strip hides while Active is set.
    fire(find(tree, n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === 'open'))
    tree = m.render()
    expect(stripOf(tree, SB_META)).toBeNull()
    env.queryData['cards'] = ok({ cards: CARDS.filter(c => c['workstream'] === SB_PILL) })
    tree = m.render()
    expect(normText(get(get(tree, byCls('fc-sb-empty')), n => n.type === 'h3'))).toBe('No active workstreams')
    expect(findAll(tree, byCls('fc-sb-trail')).length).toBe(0)
    // Empty trail: no strips; drawers say "None recorded".
    m = mountSidebar(ok({ decisions: [], summary: { total: 0 }, filters: {} }))
    tree = m.render()
    expect(findAll(tree, byCls('fc-sb-trail')).length).toBe(0)
    tree = openDrawer(m, tree, 't_a1b2c3d4')
    expect(drawerDecisions(tree, 't_a1b2c3d4').text).toBe('None recorded')
    // API error: the strip offers Retry (refetch), the drawer reads "Unavailable".
    const refetches: number[] = []
    m = mountSidebar({ data: undefined, isLoading: false, isError: true, error: new Error('500: boom'), refetch: () => { refetches.push(1); return Promise.resolve() } })
    tree = m.render()
    const strip = must(stripOf(tree, SB_META))
    expect([strip.text, strip.action]).toEqual(['Decisions unavailable Retry', 'retry-trail'])
    const hit = fireIn(tree, SB_META, 'retry-trail')
    expect({ refetches: refetches.length, stopped: hit.stopped }).toEqual({ refetches: 1, stopped: true })
    tree = openDrawer(m, tree, 't_a1b2c3d4')
    expect(drawerDecisions(tree, 't_a1b2c3d4')).toMatchObject({ dt: 'Decisions', text: 'Unavailable' })
  })
})
