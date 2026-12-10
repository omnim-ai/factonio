// The /v2 Decision Ledger (views/ledger): capability gate, preset / search / repo / date / workstream filters in
// the route, documented GET /v2/trail parameters, day groups, keyset "Load more" without duplicates (and its
// collapse when page 1 moves), row disclosure with the supersede jump, and the note / correction / override
// composer (taxonomy phases, required fields, inline server errors, idempotent retries, flash of the new row).
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginRestOptions, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult, RecordedQuery } from './harness'
import { byAttr, deferred, env, find, findAll, get, makeEvent, mountArea, must, normText, tick } from './harness'
import type { LedgerItem, LedgerResponse } from '../types/api.generated'

const { OTHER_REPOS, filtersFromRoute, ledgerRoute, trailQuery } = await import('../views/ledger/filters')
const { decisionBody, draftErrors, draftKey, isDirty, newDraft, overrideCodes, withDefaultPhase } = await import('../views/ledger/draft')
const { dedupeRows, ledgerList } = await import('../views/ledger/useLedgerPages')
const { SEARCH_DEBOUNCE_MS } = await import('../views/ledger/LedgerView')

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

const ALL_CAPS = ['v2_events', 'v2_trail', 'v2_trail_decisions', 'v2_meta_taxonomy', 'v2_repos']
const WS = 'omnim-ai-factonio-ui-v2'
const DAY1 = Date.UTC(2026, 11, 9, 15, 0)
const DAY0 = Date.UTC(2026, 11, 8, 9, 30)

function item(id: string, o: Partial<LedgerItem> = {}): LedgerItem {
  return {
    id, ts: new Date(DAY1).toISOString(), ts_ms: DAY1, code: 'land_change', canonical_code: 'land_change', label: 'Change landed', category: 'gate',
    importance: 'key', kind: 'land_change', result: 'merged', result_label: 'Merged', result_tone: 'ok', actor: 'orchestrator', actor_kind: 'system',
    workstream: WS, repo: 'omnim-ai-factonio', repo_registered: true, card_id: 't_1', phase: 'merge', why: `Row ${id}.`,
    evidence: { change_id: 351, head_sha: '06c2ff04' }, supersedes_id: null, superseded_by: [], is_superseded: false, flagged: false, flag_kinds: [], ...o,
  }
}

const ROWS: LedgerItem[] = [
  item('d_a'),
  item('d_b', { label: 'Correction', category: 'human', canonical_code: 'correction', actor: 'human', actor_kind: 'human', result: null, result_label: 'Recorded', result_tone: 'info', supersedes_id: 'd_c', repo: 'elsewhere', repo_registered: false, phase: 'verify', flagged: true, flag_kinds: ['missing_evidence'], evidence: {} }),
  item('d_c', { ts: new Date(DAY0).toISOString(), ts_ms: DAY0, superseded_by: ['d_b'], is_superseded: true, result: 'reject', result_label: 'Rejected', result_tone: 'bad' }),
]

const page = (items: LedgerItem[], o: Partial<LedgerResponse> = {}): LedgerResponse => ({
  items, next_cursor: null, has_more: false, total_count: items.length, facets: { by_category: {}, by_repo: {}, by_result_tone: {}, by_actor_kind: {} }, ...o,
})

const TAXONOMY = {
  version: '1', decision_types: [], results: [], stages: [], workstream_statuses: [], inbox_kinds: [],
  categories: [{ code: 'gate', label: 'Gate' }, { code: 'human', label: 'Human' }],
  phases: [{ code: 'build', label: 'Build' }, { code: 'merge', label: 'Merge' }, { code: 'verify', label: 'Verify' }],
}
const REPOS = { defaults: {}, repos: [{ slug: 'omnim-ai-factonio' }, { slug: 'acme-api' }] }

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

interface Env { caps?: string[]; trail?: (o: Opts) => QueryResult; taxonomy?: QueryResult }

function v2Env({ caps = ALL_CAPS, trail = () => ok(page(ROWS)), taxonomy = ok(TAXONOMY) }: Env = {}): void {
  const answers: Record<string, (o: Opts) => QueryResult> = {
    status: () => ok({ capabilities: caps, attention: null }), trail, taxonomy: () => taxonomy, repos: () => ok(REPOS),
  }
  env.queryData = { v2: (o: Opts) => answers[String(o.queryKey[2])]?.(o) ?? LOADING }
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

interface Ledger extends Mounted { at: () => unknown }

function mountLedger(query = '', rest?: (path: string, opts?: PluginRestOptions) => unknown): Ledger {
  const m = mountArea('page', rest === undefined ? {} : { rest })
  const hash = `#/factonio?tab=ledger${query}`
  return { ...m, at: () => withLocation(hash, () => { m.render(); return m.render() }) }
}

/** The /factonio page on the Ledger tab; `select` clicks another page tab (unmounting the Ledger panel). */
function mountTabs(rest: (path: string, opts?: PluginRestOptions) => unknown) {
  const m = mountArea('page', { rest })
  let tab = 'ledger'
  const at = () => withLocation(`#/factonio?tab=${tab}`, () => { m.render(); return m.render() })
  const select = (next: string) => {
    click(get(at(), n => n.props['role'] === 'tab' && n.props['data-tab'] === next, `tab ${next}`))
    tab = next
    at()
  }
  return { m, at, select }
}

/** The /factonio page at a route `go` can move (a route change or a cleared filter), read on the next render. */
function mountRoute(query: string, rest: (path: string, opts?: PluginRestOptions) => unknown) {
  const m = mountArea('page', { rest })
  let hash = `#/factonio?${query}`
  return { m, at: () => withLocation(hash, () => { m.render(); return m.render() }), go: (next: string) => { hash = `#/factonio?${next}` } }
}

const trailQs = (): RecordedQuery[] => env.queries.filter(q => q.key[1] === 'v2' && q.key[2] === 'trail')
const lastTrail = (): RecordedQuery => must(trailQs().at(-1), 'trail query')

async function requestOf(m: Mounted, q: RecordedQuery): Promise<string> {
  m.rests.length = 0
  await q.fn?.({} as never)
  return must(m.rests.find(r => !r.path.startsWith('/v2/events')), 'request').path
}

const trailRests = (m: Mounted) => m.rests.map(r => r.path).filter(p => p.startsWith('/v2/trail'))
const act = (tree: unknown, action: string): HostNode => get(tree, byAttr('data-action', action), action)
const click = (n: HostNode) => (n.props['onClick'] as (e: unknown) => unknown)(makeEvent())
const change = (n: HostNode, value: unknown) => (n.props['onChange'] as (e: unknown) => unknown)({ target: { value, checked: value } })
const named = (tree: unknown, name: string): HostNode => get(tree, byAttr('name', name), name)
const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
const wait = (ms: number) => new Promise(r => { setTimeout(r, ms) })
const rowIds = (tree: unknown) => findAll(tree, n => n.type === 'li' && typeof n.props['data-id'] === 'string').map(h => h.node.props['data-id'])
const row = (tree: unknown, id: string): HostNode => get(tree, n => n.type === 'li' && n.props['data-id'] === id, `row ${id}`)
const pressed = (tree: unknown) => findAll(get(tree, byAttr('aria-label', 'Category')), byAttr('aria-pressed', 'true')).map(h => h.node.props['data-value'])

beforeEach(() => { env.navigations.length = 0; env.notifications.length = 0 })
afterEach(() => { env.queryData = {} })

// --- pure helpers ------------------------------------------------------------------------------

describe('ledger filters, draft and pages (pure)', () => {
  test('route <-> filters <-> documented GET /v2/trail parameters', () => {
    const none = { preset: null, q: null, repo: null, repo_scope: null, since: null, until: null, workstream: null }
    expect(filtersFromRoute(none)).toEqual({ preset: 'human', q: '', repo: '', since: '', until: '', workstream: '' })
    const f = filtersFromRoute({ ...none, preset: 'flagged', q: ' gate ', repo: 'x', repo_scope: 'other', since: '2026-12-01', until: '12/09/2026', workstream: WS })
    expect(f).toEqual({ preset: 'flagged', q: 'gate', repo: OTHER_REPOS, since: '2026-12-01', until: '', workstream: WS })
    expect(trailQuery(f)).toEqual({ preset: 'flagged', q: 'gate', repo: '', repo_scope: 'other', since: '2026-12-01', until: '', workstream: WS })
    expect(ledgerRoute({ ...f, repo: 'acme-api' })).toMatchObject({ tab: 'ledger', repo: 'acme-api', repo_scope: '' })
  })

  test('the composer draft: defaults, required fields and the body', () => {
    const target = must(ROWS[0])
    expect(overrideCodes(null)).toEqual(['accept_risk'])
    expect(overrideCodes(target)).toEqual(['override_land_change', 'accept_risk'])
    const note = { ...newDraft('note', target, TAXONOMY.phases), kind: 'note' as const }
    expect([newDraft('note', target, TAXONOMY.phases).kind, newDraft('note', null, TAXONOMY.phases).kind, note.phase, note.evidence]).toEqual(['correction', 'note', 'merge', []])
    expect([draftKey('note', null, ''), draftKey('note', null, WS), draftKey('override', target, WS)]).toEqual(['header::note', `header:${WS}:note`, 'row:d_a:override'])
    const base = newDraft('override', target, TAXONOMY.phases)
    const dirty = (d: Partial<typeof base>) => isDirty({ ...base, ...d }, base)
    expect([dirty({}), dirty({ why: '  ' }), dirty({ evidence: [{ key: ' ', value: '' }] })]).toEqual([false, false, false])
    expect([dirty({ why: 'x' }), dirty({ evidence: [{ key: '', value: 'v' }] }), dirty({ ack: true }), dirty({ kind: 'note' }), dirty({ phase: 'build' }), dirty({ decision: 'accept_risk' })])
      .toEqual([true, true, true, true, true, true])
    expect(newDraft('note', { ...target, phase: 'retro' }, TAXONOMY.phases).phase).toBe('')
    const early = newDraft('override', { ...target, phase: 'verify' }, [])
    const late = (d: Partial<typeof early>) => withDefaultPhase({ ...early, ...d }, { phase: 'verify' }, TAXONOMY.phases).phase
    expect([early.phase, early.phaseTouched, late({}), late({ phase: 'build' }), late({ phase: '', phaseTouched: true }), late({ phase: 'retro' })]).toEqual(['', false, 'verify', 'build', '', 'verify'])
    expect([withDefaultPhase(early, null, TAXONOMY.phases).phase, withDefaultPhase(early, { phase: 'verify' }, []).phase]).toEqual(['', ''])
    expect(draftErrors({ ...note, phase: '' }, TAXONOMY.phases)).toEqual({ why: 'Text is required.', phase: 'Choose a phase.' })
    expect(draftErrors({ ...note, why: 'x', evidence: [{ key: 'k', value: ' ' }] }, TAXONOMY.phases)).toEqual({ evidence: 'Each evidence row needs both a key and a value.' })
    const ov = newDraft('override', target, TAXONOMY.phases)
    expect(draftErrors({ ...ov, why: 'ok' }, TAXONOMY.phases)).toEqual({ evidence: 'An override needs at least one evidence row.', ack: 'Confirm that you accept the risk.' })
    const ovBody = decisionBody({ ...ov, why: ' because ', evidence: [{ key: ' pr ', value: '351' }, { key: '', value: '' }], ack: true }, target, '')
    expect(ovBody).toEqual({ kind: 'override', why: 'because', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', decision: 'override_land_change', evidence: { pr: '351' }, confirmed: true })
    const unregistered = must(ROWS[1])
    expect(decisionBody({ ...note, kind: 'correction', why: 'fix' }, unregistered, 'ignored')).toEqual({ kind: 'correction', why: 'fix', phase: 'merge', workstream: WS, card_id: 't_1', supersedes_id: 'd_b', confirmed: true })
    expect(decisionBody({ ...note, why: 'global' }, null, WS)).toEqual({ kind: 'note', why: 'global', phase: 'merge', workstream: WS, confirmed: true })
  })

  test('pages: dedup by id; appended pages survive only while page 1 still ends at their cursor', () => {
    const [a, b, c] = ROWS as [LedgerItem, LedgerItem, LedgerItem]
    expect(dedupeRows([[a, b], [b, c, a]]).map(r => r.id)).toEqual(['d_a', 'd_b', 'd_c'])
    const first = page([a, b], { next_cursor: 'k1', has_more: true })
    const more = { sig: 's', after: 'k1', items: [b, c], next: null, hasMore: false }
    expect(ledgerList(first, 's', more)).toMatchObject({ hasMore: false, cursor: null })
    expect(ledgerList(first, 's', more).rows.map(r => r.id)).toEqual(['d_a', 'd_b', 'd_c'])
    expect(ledgerList({ ...first, next_cursor: 'k2' }, 's', more).rows.map(r => r.id)).toEqual(['d_a', 'd_b'])
    expect(ledgerList(first, 'other', more)).toMatchObject({ hasMore: true, cursor: 'k1', kept: null })
  })
})

// --- surface --------------------------------------------------------------------------------------

describe('Ledger surface', () => {
  test('an older backend without v2_trail shows the capability notice and never queries the trail', () => {
    v2Env({ caps: ['v2_events'] })
    const tree = mountLedger().at()
    expect(normText(get(tree, byAttr('data-state', 'unsupported')))).toContain('The Ledger needs a newer Factonio backend.')
    expect(trailQs()).toEqual([])
  })

  test('default Human preset, total, day-grouped rows and GET /v2/trail?preset=human', async () => {
    v2Env()
    const m = mountLedger()
    const tree = m.at()
    expect(pressed(tree)).toEqual(['human'])
    expect(findAll(get(tree, byAttr('aria-label', 'Category')), n => n.type === 'button').map(h => normText(h.node)))
      .toEqual(['Mine', 'Human', 'Merges', 'Overrides & escapes', 'Flagged', 'All'])
    expect(normText(get(tree, n => n.props['className'] === 'fc2-led-total'))).toBe('3 decisions in Human · showing 3')
    expect(findAll(tree, n => n.props['className'] === 'fc2-led-day').map(h => normText(h.node)))
      .toEqual([new Date(DAY1).toLocaleDateString([], { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' }), new Date(DAY0).toLocaleDateString([], { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' })])
    expect(rowIds(tree)).toEqual(['d_a', 'd_b', 'd_c'])
    // The live feed keeps it fresh: no polling while it is healthy.
    expect(lastTrail().interval).toBe(false)
    expect(await requestOf(m, lastTrail())).toBe('/v2/trail?preset=human')
    // The repo select lists the registered repos, then "Other repositories".
    expect(findAll(named(tree, 'repo'), n => n.type === 'option').map(h => [h.node.props['value'], normText(h.node)]))
      .toEqual([['', 'All repositories'], ['omnim-ai-factonio', 'omnim-ai-factonio'], ['acme-api', 'acme-api'], [OTHER_REPOS, 'Other repositories']])
  })

  test('preset, repo, Other repositories and dates write the route and refetch with documented parameters', async () => {
    v2Env()
    const m = mountLedger()
    let tree = m.at()
    click(get(get(tree, byAttr('aria-label', 'Category')), byAttr('data-value', 'flagged')))
    tree = m.at()
    change(named(tree, 'repo'), OTHER_REPOS)
    tree = m.at()
    change(named(tree, 'since'), '2026-12-01')
    tree = m.at()
    change(named(tree, 'until'), '2026-12-09')
    tree = m.at()
    expect(env.navigations).toEqual([
      '/factonio?tab=ledger&preset=flagged',
      '/factonio?tab=ledger&preset=flagged&repo_scope=other',
      '/factonio?tab=ledger&preset=flagged&repo_scope=other&since=2026-12-01',
      '/factonio?tab=ledger&preset=flagged&repo_scope=other&since=2026-12-01&until=2026-12-09',
    ])
    expect(await requestOf(m, lastTrail())).toBe('/v2/trail?preset=flagged&since=2026-12-01&until=2026-12-09&repo_scope=other')
    change(named(tree, 'repo'), 'acme-api')
    m.at()
    expect(await requestOf(m, lastTrail())).toBe('/v2/trail?preset=flagged&since=2026-12-01&until=2026-12-09&repo=acme-api')
  })

  test('a deep link restores every filter; the workstream scope shows and clears', async () => {
    v2Env()
    const m = mountLedger(`&preset=all&q=gate&repo=acme-api&since=2026-12-01&workstream=${WS}`)
    let tree = m.at()
    expect([pressed(tree), named(tree, 'q').props['value'], named(tree, 'repo').props['value'], named(tree, 'since').props['value']]).toEqual([['all'], 'gate', 'acme-api', '2026-12-01'])
    expect(await requestOf(m, lastTrail())).toBe(`/v2/trail?preset=all&since=2026-12-01&repo=acme-api&workstream=${WS}&q=gate`)
    expect(normText(get(tree, n => String(n.props['className']).includes('fc2-led-scope')))).toContain(`Workstream ${WS}`)
    click(act(tree, 'clear-workstream'))
    tree = m.at()
    expect(env.navigations.at(-1)).toBe('/factonio?tab=ledger&preset=all&q=gate&repo=acme-api&since=2026-12-01')
    expect(find(tree, byAttr('data-action', 'clear-workstream'))).toBeNull()
  })

  test(`search is debounced (>= ${SEARCH_DEBOUNCE_MS} ms) before it writes q`, async () => {
    v2Env()
    const m = mountLedger()
    let tree = m.at()
    change(named(tree, 'q'), 'merg')
    tree = m.at()
    change(named(tree, 'q'), 'merge ')
    tree = m.at()
    await wait(SEARCH_DEBOUNCE_MS - 150)
    expect(env.navigations).toEqual([])
    await wait(250)
    m.at()
    expect(env.navigations).toEqual(['/factonio?tab=ledger&preset=human&q=merge'])
    expect(await requestOf(m, lastTrail())).toBe('/v2/trail?preset=human&q=merge')
  })

  test('Load more appends before=<next_cursor> pages without duplicates; page 1 moving collapses them', async () => {
    const [a, b, c] = ROWS as [LedgerItem, LedgerItem, LedgerItem]
    let first = page([a, b], { next_cursor: 'k1', has_more: true, total_count: 3 })
    v2Env({ trail: () => ok(first) })
    const gate = deferred<unknown>()
    const m = mountLedger('', path => (path.startsWith('/v2/trail?') ? gate.promise : {}))
    let tree = m.at()
    expect(rowIds(tree)).toEqual(['d_a', 'd_b'])
    click(act(tree, 'load-more'))
    click(act(tree, 'load-more'))
    tree = m.at()
    expect([act(tree, 'load-more').props['disabled'], trailRests(m)]).toEqual([true, ['/v2/trail?before=k1&preset=human']])
    gate.resolve(page([b, c]))
    await settle()
    tree = m.at()
    expect(rowIds(tree)).toEqual(['d_a', 'd_b', 'd_c'])
    expect([find(tree, byAttr('data-action', 'load-more')), normText(get(tree, n => n.props['className'] === 'fc2-led-pager'))]).toEqual([null, 'No older decisions match.'])
    // A live refetch whose page 1 no longer ends at k1: back to page 1 with "Load more".
    first = page([c, a], { next_cursor: 'k9', has_more: true })
    tree = m.at()
    expect([rowIds(tree), find(tree, byAttr('data-action', 'load-more')) !== null]).toEqual([['d_c', 'd_a'], true])
  })

  test('a failed Load more shows the server message inline and keeps the rows', async () => {
    v2Env({ trail: () => ok(page(ROWS.slice(0, 2), { next_cursor: 'k1', has_more: true })) })
    const m = mountLedger('', () => { throw new Error('422: {"detail":{"code":"invalid_request","message":"before must be a cursor returned by GET /v2/trail."}}') })
    click(act(m.at(), 'load-more'))
    await settle()
    const tree = m.at()
    expect([rowIds(tree), normText(get(tree, byAttr('role', 'alert')))]).toEqual([['d_a', 'd_b'], 'before must be a cursor returned by GET /v2/trail.'])
  })

  test('loading, error (V2 message), empty with Clear, and a paused refresh keeps the rows', () => {
    v2Env({ trail: () => LOADING })
    expect(find(mountLedger().at(), byAttr('data-state', 'loading'))).not.toBeNull()
    v2Env({ trail: () => ({ data: undefined, isError: true, error: new Error('503: {"detail":{"code":"store_unavailable","message":"trail.db is unreadable."}}') }) as QueryResult })
    expect(normText(get(mountLedger().at(), byAttr('data-state', 'error')))).toBe('trail.db is unreadable.')
    v2Env({ trail: () => ok(page([])) })
    const m = mountLedger('&q=nothing&since=2026-12-01')
    const empty = m.at()
    expect(normText(get(empty, byAttr('data-state', 'empty')))).toContain('No decisions match Nothing in Human fits this search, repository and date range.')
    click(act(empty, 'clear-filters'))
    expect(env.navigations).toEqual(['/factonio?tab=ledger&preset=human'])
    v2Env({ trail: () => ({ data: page(ROWS), isError: true, error: new Error('network') }) as QueryResult })
    const stale = mountLedger().at()
    expect([rowIds(stale), normText(get(stale, byAttr('className', 'fc2-note')))]).toEqual([['d_a', 'd_b', 'd_c'], 'Live updates paused · retrying'])
  })
})

describe('Ledger rows', () => {
  test('disclosure: category, code, result badge, actor, repo + not registered, evidence, flags and the supersede chain', () => {
    v2Env()
    const m = mountLedger()
    let tree = m.at()
    const main = get(row(tree, 'd_b'), byAttr('data-action', 'toggle-row'))
    expect([main.props['aria-expanded'], findAll(main, n => String(n.props['className']).startsWith('fc2-badge')).map(h => [h.node.props['data-tone'], normText(h.node)])])
      .toEqual(['false', [['warn', 'Flagged'], ['info', 'Recorded']]])
    click(main)
    tree = m.at()
    const kv = get(row(tree, 'd_b'), n => n.type === 'dl')
    const terms = findAll(kv, n => n.type === 'dt').map(h => normText(h.node))
    expect(terms.filter(t => t !== 'Recorded')).toEqual(['Category', 'Type code', 'Result', 'Actor', 'Repository', 'Workstream', 'Card', 'Phase', 'Evidence', 'Flags', 'Supersedes'])
    const text = normText(kv)
    for (const s of ['Category Human', 'Type code correction', 'Actor human', 'Repository elsewhere (not registered)', 'Phase Verify', 'Evidence None recorded', 'Flags missing_evidence']) expect(text).toContain(s)
    click(get(row(tree, 'd_a'), byAttr('data-action', 'toggle-row')))
    tree = m.at()
    expect(normText(get(row(tree, 'd_a'), n => n.type === 'dl'))).toContain('Evidence change_id 351 head_sha 06c2ff04')
  })

  test('the supersede chain jumps to a loaded row (open, focus, flash); an unloaded id stays plain text', () => {
    v2Env()
    const m = mountLedger()
    let tree = m.at()
    click(get(row(tree, 'd_b'), byAttr('data-action', 'toggle-row')))
    tree = m.at()
    m.focusLog.length = 0
    click(get(row(tree, 'd_b'), byAttr('data-target', 'd_c')))
    tree = m.at()
    const target = row(tree, 'd_c')
    expect([target.props['data-flash'], get(target, byAttr('data-action', 'toggle-row')).props['aria-expanded']]).toEqual(['true', 'true'])
    expect(m.focusLog.length).toBeGreaterThan(0)
    v2Env({ trail: () => ok(page(ROWS.slice(0, 2))) })
    const m2 = mountLedger()
    click(get(row(m2.at(), 'd_b'), byAttr('data-action', 'toggle-row')))
    const t2 = m2.at()
    expect([find(t2, byAttr('data-target', 'd_c')), normText(get(row(t2, 'd_b'), n => n.type === 'dl'))]).toEqual([null, expect.stringContaining('Supersedes d_c')])
  })
})

// --- composer -------------------------------------------------------------------------------------

const saved = (id: string, o: Partial<LedgerItem> = {}) => ({ ok: true, replayed: false, decision: item(id, o) })
const bodies = (m: Mounted) => m.posts().map(p => p.opts?.body as Rec)

describe('Ledger composer', () => {
  test('without v2_trail_decisions there is no composer, only a notice', () => {
    v2Env({ caps: ['v2_trail', 'v2_meta_taxonomy'] })
    const tree = mountLedger().at()
    expect([find(tree, byAttr('data-action', 'note-new')), normText(get(tree, n => n.type === 'header' && n.props['className'] === 'fc2-led-head'))])
      .toEqual([null, expect.stringContaining('Recording notes and overrides needs a newer Factonio backend.')])
  })

  test('note: phases from the taxonomy only, required fields marked, nothing posts until valid; success notifies, invalidates, keeps filters and flashes the new row', async () => {
    let rows = ROWS
    v2Env({ trail: () => ok(page(rows)) })
    const m = mountLedger('&preset=all&q=x', () => saved('d_new', { kind: 'note' }))
    let tree = m.at()
    click(act(tree, 'note-new'))
    tree = m.at()
    const form = get(tree, n => n.type === 'form')
    expect(normText(get(form, n => n.type === 'h3'))).toBe('Add note or correction')
    expect(findAll(named(form, 'phase'), n => n.type === 'option').map(h => h.node.props['value'])).toEqual(['', 'build', 'merge', 'verify'])
    expect(find(form, byAttr('name', 'fc2-led-kind'))).toBeNull()
    expect(normText(form)).toContain('Text (required)')
    expect(normText(form)).toContain('Phase (required)')
    click(act(tree, 'save'))
    await settle()
    tree = m.at()
    expect([m.posts(), named(tree, 'why').props['aria-invalid'], named(tree, 'phase').props['aria-invalid']]).toEqual([[], 'true', 'true'])
    change(named(tree, 'why'), ' Checked the gate by hand. ')
    change(named(tree, 'phase'), 'build')
    tree = m.at()
    click(act(tree, 'save'))
    await settle()
    expect(bodies(m)).toEqual([{ kind: 'note', why: 'Checked the gate by hand.', phase: 'build', confirmed: true, idempotency_key: expect.stringMatching(/^ak_/) }])
    expect(m.posts()[0]?.path).toBe('/v2/trail/decisions')
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Note added' }])
    expect(m.client.invalidated).toEqual(['factonio/v2'])
    rows = [item('d_new'), ...ROWS]
    tree = m.at()
    expect([find(tree, n => n.type === 'form'), row(tree, 'd_new').props['data-flash'], pressed(tree), named(tree, 'q').props['value'], env.navigations]).toEqual([null, 'true', ['all'], 'x', []])
  })

  test('correction from a row supersedes it, defaults to its phase and carries its context', async () => {
    v2Env()
    const m = mountLedger('', () => saved('d_fix'))
    let tree = m.at()
    click(get(row(tree, 'd_a'), byAttr('data-action', 'toggle-row')))
    tree = m.at()
    click(get(row(tree, 'd_a'), byAttr('data-action', 'note-row')))
    tree = m.at()
    const form = get(tree, n => n.type === 'form')
    expect(normText(get(form, n => String(n.props['className']).includes('fc2-led-target')))).toBe('Applies to Change landed Row d_a. Merged')
    expect(named(form, 'phase').props['value']).toBe('merge')
    const correction = must(findAll(form, byAttr('name', 'fc2-led-kind')).find(h => h.node.props['value'] === 'correction'))
    change(correction.node, true)
    change(named(m.at(), 'why'), 'Wrong change id.')
    tree = m.at()
    expect(normText(act(tree, 'save'))).toBe('Add correction')
    click(act(tree, 'save'))
    await settle()
    expect(bodies(m)).toEqual([{ kind: 'correction', why: 'Wrong change id.', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', supersedes_id: 'd_a', confirmed: true, idempotency_key: expect.any(String) }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Correction added' }])
  })

  test('row "Add note or correction" defaults to a correction superseding the row; Note stays one click away', async () => {
    v2Env()
    const m = mountLedger('', () => saved('d_fix'))
    click(get(row(m.at(), 'd_a'), byAttr('data-action', 'toggle-row')))
    click(get(row(m.at(), 'd_a'), byAttr('data-action', 'note-row')))
    let tree = m.at()
    const kinds = findAll(tree, byAttr('name', 'fc2-led-kind')).map(h => [h.node.props['value'], h.node.props['checked']])
    expect([kinds, named(tree, 'phase').props['value'], normText(act(tree, 'save'))]).toEqual([[['note', false], ['correction', true]], 'merge', 'Add correction'])
    change(named(tree, 'why'), 'Wrong change id.')
    click(act(m.at(), 'save'))
    await settle()
    expect(bodies(m)).toEqual([{ kind: 'correction', why: 'Wrong change id.', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', supersedes_id: 'd_a', confirmed: true, idempotency_key: expect.any(String) }])
    click(get(row(m.at(), 'd_a'), byAttr('data-action', 'note-row')))
    tree = m.at()
    change(must(findAll(tree, byAttr('name', 'fc2-led-kind')).find(h => h.node.props['value'] === 'note')).node, true)
    change(named(m.at(), 'why'), 'Just a note.')
    click(act(m.at(), 'save'))
    await settle()
    expect(bodies(m)[1]).toEqual({ kind: 'note', why: 'Just a note.', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', confirmed: true, idempotency_key: expect.any(String) })
  })

  test('closing unsent work asks first: Close & keep restores it on reopen, Discard empties it; a clean composer closes at once', async () => {
    v2Env()
    const m = mountLedger('', () => saved('d_n'))
    const form = () => find(m.at(), n => n.type === 'form')
    click(act(m.at(), 'note-new'))
    click(act(m.at(), 'cancel'))
    expect(form()).toBeNull()
    click(act(m.at(), 'note-new'))
    change(named(m.at(), 'why'), 'Half a thought')
    change(named(m.at(), 'phase'), 'build')
    click(act(m.at(), 'cancel'))
    let tree = m.at()
    const guard = get(tree, byAttr('role', 'alertdialog'))
    expect([normText(guard), named(tree, 'why').props['value'], find(tree, byAttr('data-action', 'cancel'))])
      .toEqual(['This draft has not been sent. Keep editing Close & keep the draft Discard draft', 'Half a thought', null])
    click(act(tree, 'modal-keep'))
    expect(form()).not.toBeNull()
    const esc = { key: 'Escape', preventDefault: () => undefined }
    ;(get(m.at(), n => n.type === 'form').props['onKeyDown'] as (e: unknown) => void)(esc)
    click(act(m.at(), 'modal-stash'))
    expect(form()).toBeNull()
    click(act(m.at(), 'override-new'))
    expect([named(m.at(), 'why').props['value'], find(m.at(), byAttr('role', 'status'))]).toEqual(['', null])
    click(act(m.at(), 'cancel'))
    click(act(m.at(), 'note-new'))
    tree = m.at()
    expect([named(tree, 'why').props['value'], named(tree, 'phase').props['value'], normText(get(tree, n => String(n.props['className']).includes('fc2-led-restored')))])
      .toEqual(['Half a thought', 'build', 'Draft restored from earlier.'])
    click(act(tree, 'cancel'))
    click(act(m.at(), 'modal-discard'))
    expect(form()).toBeNull()
    click(act(m.at(), 'note-new'))
    tree = m.at()
    expect([named(tree, 'why').props['value'], named(tree, 'phase').props['value'], find(tree, n => String(n.props['className']).includes('fc2-led-restored'))]).toEqual(['', '', null])
    change(named(tree, 'why'), 'Sent')
    change(named(m.at(), 'phase'), 'build')
    click(act(m.at(), 'save'))
    await settle()
    click(act(m.at(), 'note-new'))
    expect(named(m.at(), 'why').props['value']).toBe('')
    expect(m.posts()).toHaveLength(1)
  })

  test('while a post is in flight every composer button is disabled and no other composer opens until it lands', async () => {
    const gate = deferred<unknown>()
    v2Env()
    const m = mountLedger('', path => (path === '/v2/trail/decisions' ? gate.promise : {}))
    click(act(m.at(), 'note-new'))
    change(named(m.at(), 'why'), 'First')
    change(named(m.at(), 'phase'), 'build')
    click(act(m.at(), 'save'))
    await settle()
    let tree = m.at()
    click(get(row(tree, 'd_a'), byAttr('data-action', 'toggle-row')))
    tree = m.at()
    expect([act(tree, 'note-new'), act(tree, 'override-new'), act(tree, 'note-row'), act(tree, 'override-row')].map(b => b.props['disabled'])).toEqual([true, true, true, true])
    click(act(tree, 'override-new'))
    click(act(m.at(), 'cancel'))
    tree = m.at()
    expect([get(tree, n => n.type === 'form').props['data-mode'], named(tree, 'why').props['value'], act(tree, 'note-new').props['disabled'], act(tree, 'save').props['disabled'], m.posts().length])
      .toEqual(['note', 'First', true, true, 1])
    gate.resolve(saved('d_first'))
    await settle()
    tree = m.at()
    expect([find(tree, n => n.type === 'form'), act(tree, 'note-new').props['disabled'], row(tree, 'd_a').props['data-flash']]).toEqual([null, false, 'false'])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Note added' }])
    click(act(tree, 'note-new'))
    expect(named(m.at(), 'why').props['value']).toBe('')
  })

  test('every draft field is disabled while a post is in flight and editable again after an error', async () => {
    const gates = [deferred<unknown>(), deferred<unknown>()]
    let calls = 0
    v2Env()
    const m = mountLedger('', path => (path === '/v2/trail/decisions' ? must(gates[calls++]).promise : {}))
    const locked = () => {
      const tree = m.at()
      const fields = ['why', 'phase', 'fc2-led-kind', 'decision', 'ack'].flatMap(n => findAll(tree, byAttr('name', n)))
      const ev = findAll(tree, n => String(n.props['aria-label']).startsWith('Evidence ') || String(n.props['data-action']).startsWith('ev-'))
      return [...fields, ...ev].map(h => [h.node.props['name'] ?? h.node.props['aria-label'] ?? h.node.props['data-action'], h.node.props['disabled']])
    }
    click(get(row(m.at(), 'd_a'), byAttr('data-action', 'toggle-row')))
    click(get(row(m.at(), 'd_a'), byAttr('data-action', 'note-row')))
    change(named(m.at(), 'why'), 'Wrong change id.')
    click(act(m.at(), 'ev-add'))
    change(get(m.at(), byAttr('aria-label', 'Evidence 1 key')), 'pr')
    change(get(m.at(), byAttr('aria-label', 'Evidence 1 value')), '357')
    click(act(m.at(), 'save'))
    await settle()
    const note = ['why', 'phase', 'fc2-led-kind', 'fc2-led-kind', 'Evidence 1 key', 'Evidence 1 value', 'Remove evidence row 1', 'ev-add']
    expect(locked()).toEqual(note.map(n => [n, true]))
    must(gates[0]).reject(new Error('503: {"detail":{"code":"store_unavailable","message":"trail.db is unavailable: the decision was not recorded."}}'))
    await settle()
    expect(locked()).toEqual(note.map(n => [n, false]))
    click(act(m.at(), 'cancel'))
    click(act(m.at(), 'modal-discard'))
    click(get(row(m.at(), 'd_c'), byAttr('data-action', 'toggle-row')))
    click(get(row(m.at(), 'd_c'), byAttr('data-action', 'override-row')))
    change(named(m.at(), 'why'), 'Flaky e2e; accepted.')
    change(get(m.at(), byAttr('aria-label', 'Evidence 1 key')), 'failing_check')
    change(get(m.at(), byAttr('aria-label', 'Evidence 1 value')), 'e2e-linux')
    change(named(m.at(), 'ack'), true)
    click(act(m.at(), 'save'))
    await settle()
    const override = ['why', 'phase', 'decision', 'ack', 'Evidence 1 key', 'Evidence 1 value', 'Remove evidence row 1', 'ev-add']
    expect(locked()).toEqual(override.map(n => [n, true]))
    must(gates[1]).reject(new Error('network down'))
    await settle()
    expect(locked()).toEqual(override.map(n => [n, false]))
  })

  test('a kept draft keeps its idempotency key: reopening and retrying the unchanged body reuses it, an edit rotates it, Discard drops it', async () => {
    v2Env()
    const m = mountLedger('', path => {
      if (path === '/v2/trail/decisions') throw new Error('network down')
      return {}
    })
    const keys = () => bodies(m).map(b => b['idempotency_key'])
    const stashAndReopen = () => {
      click(act(m.at(), 'cancel'))
      click(act(m.at(), 'modal-stash'))
      click(act(m.at(), 'note-new'))
    }
    const save = async () => { click(act(m.at(), 'save')); await settle() }
    click(act(m.at(), 'note-new'))
    change(named(m.at(), 'why'), 'Checked by hand.')
    change(named(m.at(), 'phase'), 'build')
    await save()
    stashAndReopen()
    await save()
    change(named(m.at(), 'why'), 'Checked by hand, twice.')
    await save()
    stashAndReopen()
    await save()
    click(act(m.at(), 'cancel'))
    click(act(m.at(), 'modal-discard'))
    click(act(m.at(), 'note-new'))
    change(named(m.at(), 'why'), 'Checked by hand, twice.')
    change(named(m.at(), 'phase'), 'build')
    await save()
    const [k1, k2, k3, k4, k5] = keys()
    expect([keys().length, k2 === k1, k3 === k1, k4 === k3, k5 === k3]).toEqual([5, true, false, true, false])
    expect(bodies(m).map(b => b['why'])).toEqual(['Checked by hand.', 'Checked by hand.', 'Checked by hand, twice.', 'Checked by hand, twice.', 'Checked by hand, twice.'])
  })

  test('override needs evidence and the acknowledgement; decision is override_<code> or accept_risk', async () => {
    v2Env()
    const m = mountLedger('', () => saved('d_ov'))
    let tree = m.at()
    click(get(row(tree, 'd_c'), byAttr('data-action', 'toggle-row')))
    tree = m.at()
    click(get(row(tree, 'd_c'), byAttr('data-action', 'override-row')))
    tree = m.at()
    expect(findAll(named(tree, 'decision'), n => n.type === 'option').map(h => h.node.props['value'])).toEqual(['override_land_change', 'accept_risk'])
    change(named(tree, 'why'), 'Flaky e2e; accepted.')
    tree = m.at()
    click(act(tree, 'save'))
    await settle()
    tree = m.at()
    expect(m.posts()).toEqual([])
    expect(normText(get(tree, byAttr('id', 'fc2-led-ev-err')))).toBe('An override needs at least one evidence row.')
    expect(normText(get(tree, byAttr('id', 'fc2-led-ack-err')))).toBe('Confirm that you accept the risk.')
    change(get(tree, byAttr('aria-label', 'Evidence 1 key')), 'failing_check')
    change(get(m.at(), byAttr('aria-label', 'Evidence 1 value')), 'e2e-linux')
    change(named(m.at(), 'decision'), 'accept_risk')
    change(named(m.at(), 'ack'), true)
    tree = m.at()
    click(act(tree, 'save'))
    await settle()
    expect(bodies(m)).toEqual([{ kind: 'override', why: 'Flaky e2e; accepted.', phase: 'merge', workstream: WS, card_id: 't_1', repo: 'omnim-ai-factonio', decision: 'accept_risk', evidence: { failing_check: 'e2e-linux' }, confirmed: true, idempotency_key: expect.any(String) }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Override recorded' }])
  })

  test('a server error shows inline; a retry of the unchanged body reuses the key, an edit rotates it; one post per double click', async () => {
    const gate = deferred<unknown>()
    let calls = 0
    v2Env()
    const m = mountLedger('', path => {
      if (path !== '/v2/trail/decisions') return {}
      calls++
      if (calls === 1) throw new Error('403: {"detail":{"code":"forbidden","message":"Overrides are owner-only: they cannot be recorded from a Factonio worker."}}')
      if (calls === 3) return gate.promise
      throw new Error('503: {"detail":{"code":"store_unavailable","message":"trail.db is unavailable: the decision was not recorded."}}')
    })
    let tree = m.at()
    click(act(tree, 'note-new'))
    change(named(m.at(), 'why'), 'First try')
    change(named(m.at(), 'phase'), 'build')
    tree = m.at()
    click(act(tree, 'save'))
    await settle()
    tree = m.at()
    expect(normText(get(get(tree, n => n.type === 'form'), byAttr('role', 'alert')))).toBe('Overrides are owner-only: they cannot be recorded from a Factonio worker.')
    click(act(tree, 'save'))
    await settle()
    change(named(m.at(), 'why'), 'Second try')
    tree = m.at()
    click(act(tree, 'save'))
    click(act(tree, 'save'))
    await settle()
    const keys = bodies(m).map(b => b['idempotency_key'])
    expect(keys).toHaveLength(3)
    expect([keys[0] === keys[1], keys[1] === keys[2]]).toEqual([true, false])
    expect(act(m.at(), 'save').props['disabled']).toBe(true)
    gate.resolve(saved('d_ok'))
    await settle()
    expect(find(m.at(), n => n.type === 'form')).toBeNull()
  })

  test('a pending post survives Ledger -> Insights -> Ledger: still one POST, locked until it lands; success while away clears it', async () => {
    const gate = deferred<unknown>()
    v2Env()
    const t = mountTabs(path => (path === '/v2/trail/decisions' ? gate.promise : {}))
    click(act(t.at(), 'note-new'))
    change(named(t.at(), 'why'), 'Owner note')
    change(named(t.at(), 'phase'), 'build')
    click(act(t.at(), 'save'))
    await settle()
    t.select('insights')
    t.select('ledger')
    const tree = t.at()
    expect([act(tree, 'note-new'), act(tree, 'override-new'), act(tree, 'save'), act(tree, 'cancel')].map(b => b.props['disabled'])).toEqual([true, true, true, true])
    expect(named(tree, 'why').props['value']).toBe('Owner note')
    click(act(tree, 'note-new'))
    click(act(t.at(), 'save'))
    await settle()
    expect(t.m.posts()).toHaveLength(1)
    t.select('insights')
    gate.resolve(saved('d_new'))
    await settle()
    expect([env.notifications, t.m.client.invalidated]).toEqual([[{ kind: 'success', message: 'Note added' }], ['factonio/v2']])
    t.select('ledger')
    expect([find(t.at(), n => n.type === 'form'), act(t.at(), 'note-new').props['disabled']]).toEqual([null, false])
    click(act(t.at(), 'note-new'))
    expect(named(t.at(), 'why').props['value']).toBe('')
  })

  test('a post failing while away keeps the draft, the error and its key: an unchanged retry reuses it, an edit rotates it', async () => {
    const gate = deferred<unknown>()
    let calls = 0
    v2Env()
    const t = mountTabs(path => {
      if (path !== '/v2/trail/decisions') return {}
      calls++
      if (calls === 1) return gate.promise
      throw new Error('network down')
    })
    click(act(t.at(), 'note-new'))
    change(named(t.at(), 'why'), 'Owner note')
    change(named(t.at(), 'phase'), 'build')
    click(act(t.at(), 'save'))
    await settle()
    t.select('insights')
    gate.reject(new Error('503: {"detail":{"code":"store_unavailable","message":"trail.db is unavailable: the decision was not recorded."}}'))
    await settle()
    t.select('ledger')
    const tree = t.at()
    expect([named(tree, 'why').props['value'], normText(get(get(tree, n => n.type === 'form'), byAttr('role', 'alert'))), act(tree, 'save').props['disabled']])
      .toEqual(['Owner note', 'trail.db is unavailable: the decision was not recorded.', false])
    click(act(tree, 'save'))
    await settle()
    change(named(t.at(), 'why'), 'Owner note, edited')
    click(act(t.at(), 'save'))
    await settle()
    const keys = bodies(t.m).map(b => b['idempotency_key'])
    expect([keys.length, keys[1] === keys[0], keys[2] === keys[0]]).toEqual([3, true, false])
    click(act(t.at(), 'cancel'))
    click(act(t.at(), 'modal-discard'))
    t.select('insights')
    t.select('ledger')
    click(act(t.at(), 'note-new'))
    expect([named(t.at(), 'why').props['value'], find(t.at(), byAttr('role', 'alert'))]).toEqual(['', null])
  })

  test('a 2xx answer without the recorded decision fails closed: the form stays open with a notice', async () => {
    v2Env()
    const m = mountLedger('', path => (path === '/v2/trail/decisions' ? { ok: true } : {}))
    click(act(m.at(), 'note-new'))
    change(named(m.at(), 'why'), 'Anything')
    change(named(m.at(), 'phase'), 'build')
    click(act(m.at(), 'save'))
    await settle()
    const tree = m.at()
    expect([normText(get(get(tree, n => n.type === 'form'), byAttr('role', 'alert'))), env.notifications]).toEqual(['Factonio answered without the recorded decision; refresh the Ledger to check it.', []])
  })
  test('a header draft keeps the workstream it was opened in: Show every workstream or a route move to another workstream never retargets it', async () => {
    const WS_B = 'omnim-ai-factonio-other'
    v2Env()
    const { m, at, go } = mountRoute(`tab=ledger&workstream=${WS}`, () => saved('d_n'))
    click(act(at(), 'note-new'))
    change(named(at(), 'why'), 'Evidence for this workstream only')
    change(named(at(), 'phase'), 'build')
    click(act(at(), 'clear-workstream'))
    go('tab=ledger')
    expect(named(at(), 'why').props['value']).toBe('Evidence for this workstream only')
    click(act(at(), 'save'))
    await settle()
    go(`tab=ledger&workstream=${WS}`)
    click(act(at(), 'note-new'))
    change(named(at(), 'why'), 'Second note')
    change(named(at(), 'phase'), 'build')
    go(`tab=ledger&workstream=${WS_B}`)
    click(act(at(), 'save'))
    await settle()
    expect(bodies(m).map(b => [b['why'], b['workstream']])).toEqual([['Evidence for this workstream only', WS], ['Second note', WS]])
  })

  test('header drafts are kept per workstream scope: a draft kept in one workstream never reopens, or posts, in another', async () => {
    const WS_B = 'omnim-ai-factonio-other'
    v2Env()
    const { m, at, go } = mountRoute(`tab=ledger&workstream=${WS}`, () => saved('d_n'))
    click(act(at(), 'note-new'))
    change(named(at(), 'why'), 'Kept for A')
    change(named(at(), 'phase'), 'build')
    click(act(at(), 'cancel'))
    click(act(at(), 'modal-stash'))
    go(`tab=ledger&workstream=${WS_B}`)
    click(act(at(), 'note-new'))
    expect(named(at(), 'why').props['value']).toBe('')
    click(act(at(), 'cancel'))
    go(`tab=ledger&workstream=${WS}`)
    click(act(at(), 'note-new'))
    expect(named(at(), 'why').props['value']).toBe('Kept for A')
    click(act(at(), 'save'))
    await settle()
    expect(bodies(m).map(b => b['workstream'])).toEqual([WS])
  })

  test('a header draft failing while away keeps its captured workstream: the unchanged retry from an unscoped Ledger posts it there with the same key', async () => {
    let calls = 0
    v2Env()
    const { m, at, go } = mountRoute(`tab=ledger&workstream=${WS}`, path => {
      if (path !== '/v2/trail/decisions') return {}
      calls++
      if (calls === 1) throw new Error('network down')
      return saved('d_n')
    })
    click(act(at(), 'note-new'))
    change(named(at(), 'why'), 'Scoped note')
    change(named(at(), 'phase'), 'build')
    click(act(at(), 'save'))
    await settle()
    click(get(at(), n => n.props['role'] === 'tab' && n.props['data-tab'] === 'insights', 'tab insights'))
    go('tab=insights')
    at()
    go('tab=ledger')
    click(act(at(), 'save'))
    await settle()
    const sent = bodies(m)
    expect([sent.map(b => b['workstream']), sent[1]?.['idempotency_key'] === sent[0]?.['idempotency_key']]).toEqual([[WS, WS], true])
  })

  const TAXONOMY_DOWN = new Error('503: {"detail":{"code":"store_unavailable","message":"Taxonomy service unavailable"}}')
  const phaseOptions = (tree: unknown) => findAll(named(tree, 'phase'), n => n.type === 'option').map(h => h.node.props['value'])
  const form = (tree: unknown) => get(tree, n => n.type === 'form', 'composer')

  test('a composer opened while the taxonomy loads says so; phase and Save wait, never with hard-coded phases', () => {
    v2Env({ taxonomy: LOADING })
    const m = mountLedger()
    click(act(m.at(), 'note-new'))
    const f = form(m.at())
    const notice = get(f, n => n.props['role'] === 'status' && normText(n).includes('Loading phases…'), 'loading notice')
    expect([notice.props['aria-busy'], phaseOptions(f), named(f, 'phase').props['disabled'], act(f, 'save').props['disabled']]).toEqual(['true', [''], true, true])
  })

  for (const action of ['note-new', 'override-new'] as const) {
    test(`${action}: a failed taxonomy shows the server message with Retry; Retry refetches it and keeps the draft`, async () => {
      let refetches = 0
      const refetch = () => { refetches++; v2Env(); return Promise.resolve() }
      v2Env({ taxonomy: { data: undefined, isLoading: false, isError: true, error: TAXONOMY_DOWN, refetch } })
      const m = mountLedger('', () => saved('d_n'))
      click(act(m.at(), action))
      change(named(m.at(), 'why'), 'Owner note while taxonomy is unavailable')
      click(act(m.at(), 'save'))
      await settle()
      let f = form(m.at())
      const alert = get(f, n => n.props['role'] === 'alert' && normText(n).includes('Taxonomy service unavailable'), 'taxonomy alert')
      expect([phaseOptions(f), m.posts(), normText(f).includes('Choose a phase.')]).toEqual([[''], [], false])
      click(act(alert, 'retry-phases'))
      f = form(m.at())
      expect([refetches, phaseOptions(f), named(f, 'why').props['value'], normText(f).includes('Taxonomy service unavailable')])
        .toEqual([1, ['', 'build', 'merge', 'verify'], 'Owner note while taxonomy is unavailable', false])
    })
  }

  test('a failed taxonomy refresh over cached phases keeps them usable with a quiet status note', () => {
    v2Env({ taxonomy: { data: TAXONOMY, isLoading: false, isError: true, error: TAXONOMY_DOWN } })
    const m = mountLedger()
    click(act(m.at(), 'note-new'))
    const f = form(m.at())
    const note = get(f, n => n.props['role'] === 'status' && normText(n).includes('Taxonomy service unavailable'), 'paused note')
    expect([normText(note), find(f, byAttr('role', 'alert')), phaseOptions(f), named(f, 'phase').props['disabled'], act(f, 'save').props['disabled']])
      .toEqual(['Phase list refresh paused: Taxonomy service unavailable', null, ['', 'build', 'merge', 'verify'], false, false])
  })

  for (const [action, mode] of [['note-row', 'correction'], ['override-row', 'override']] as const) {
    test(`a row ${mode} opened before the taxonomy loads defaults to the row's phase once it arrives, never over an owner's pick`, () => {
      const target = item('d_v', { phase: 'verify' })
      v2Env({ trail: () => ok(page([target])), taxonomy: LOADING })
      const m = mountLedger()
      click(get(row(m.at(), 'd_v'), byAttr('data-action', 'toggle-row')))
      click(get(row(m.at(), 'd_v'), byAttr('data-action', action)))
      expect(named(m.at(), 'phase').props['value']).toBe('')
      v2Env({ trail: () => ok(page([target])) })
      expect(named(m.at(), 'phase').props['value']).toBe('verify')
      click(act(m.at(), 'cancel'))
      if (find(m.at(), byAttr('data-action', 'modal-discard')) !== null) click(act(m.at(), 'modal-discard'))
      v2Env({ trail: () => ok(page([target])), taxonomy: LOADING })
      click(get(row(m.at(), 'd_v'), byAttr('data-action', action)))
      change(named(m.at(), 'phase'), 'build')
      v2Env({ trail: () => ok(page([target])) })
      expect(named(m.at(), 'phase').props['value']).toBe('build')
    })
  }
})
