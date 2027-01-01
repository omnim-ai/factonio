// The Work tab's Active view (`GET /v2/work/active`): served groups as rows and counted folds, one Repository filter for
// Active and All, what a row opens (every decision of its Workstream at once), the default that never jumps, what a
// decision recorded here takes out at once, and the loading, failed, stale, partial and older-backend states.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { atLocation, byAttr, env, find, findAll, fire, get, hasCls, mountArea, normText, patchHost, tick } from './harness'

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const NOW = Date.now()
const HOUR = 3_600_000
const WS = 'signal-orchard'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const failed = (status: number, message: string, data?: unknown): QueryResult =>
  ({ data, isLoading: false, isError: true, error: { status, body: { detail: { code: 'store_unavailable', message } } } })
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_repos', 'v2_work_active', 'v2_workstreams']
const TAXONOMY = {
  version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [], phases: [], stages: [],
  workstream_statuses: [{ code: 'waiting', label: 'Waiting' }, { code: 'done', label: 'Done' }],
}

const action = (id: string) => ({
  kind: 'publish_change', label: `Publish ${id}`, consequence_label: `Publishes ${id}.`, enabled: true, disabled_reason: null, endpoint: '/publish-change', method: 'POST',
  pins: { change_id: id }, inputs: [], confirmation: 'none', accepts_idempotency_key: false,
})
const item = (id: string, over: Rec = {}) => ({
  id, kind: 'publish_change', needs_you: true, lane: 'needs_you', lane_reason: null, title: `Title of ${id}`, sentence: `Sentence of ${id}`, context: null, reason: null,
  workstream: WS, unit_key: null, repo: 'orchard', card_id: `t_${id}`, created_ms: NOW - HOUR, deep_link: '', in_session: null, actions: [action(id)], ...over,
})
const A = item('a', { unit_key: 'pr:1' })
const B = item('b', { unit_key: 'pr:1' })
const Q = item('q')
const LOOSE = item('loose', { workstream: null, repo: null })
const QUIET = item('quiet', { needs_you: false, lane: 'maintenance', lane_reason: 'Nothing waits on it.', actions: [] })

const ref = (i: ReturnType<typeof item>, label = `Ask ${i.id}`) => ({ id: i.id, unit_key: i.unit_key, lane: i.lane, label })
const row = (id: string, over: Rec = {}) => ({
  id, workstream: id, title: `Work ${id}`, repo: 'synthetic/orchard', status: 'in_progress', status_label: 'In progress', summary: 'Build', created_ms: NOW - 3 * HOUR,
  latest_activity_ms: NOW - HOUR, progress: { done: 1, total: 3 }, paused: false, uncertain: null, decision_count: 0, items: [], ...over,
})
const ORCHARD = row(WS, { title: 'Signal Orchard', status: 'needs_you', status_label: 'Needs you', summary: '3 decisions · 1 Unit + 1 question', decision_count: 3, items: [ref(A), ref(B), ref(Q)] })
const LOOSE_ROW = row('item:loose', { workstream: null, title: 'Which legend?', repo: null, status: null, status_label: 'Needs you', summary: 'Question', progress: null, paused: null, decision_count: 1, items: [ref(LOOSE)] })
const FINISHED = row('fin', { title: 'Old maps', status: 'waiting', status_label: 'Finished', summary: 'Finished', created_ms: NOW - 72 * HOUR })

type Row = ReturnType<typeof row>
const section = (rows: Row[]) => ({ count: rows.length, rows })
const total = (rows: Row[]) => rows.reduce((n, r) => n + r.decision_count, 0)
const indexOf = (groups: Record<string, Row[]>, over: Rec = {}) => ({
  groups: ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'].map(kind => ({ kind, ...section(groups[kind] ?? []) })),
  active_count: (groups['needs_you'] ?? []).length + (groups['in_progress'] ?? []).length, all_count: 40, decision_count: total(groups['needs_you'] ?? []),
  outside: { ...section([]), decision_count: 0 }, partial: false, ...over,
})
const historyOf = (rows: Row[]) => ({ weeks: [{ start: '2026-12-21', count: rows.length, rows }], total_count: rows.length, has_more: false, next_cursor: null, partial: false })
const FULL = indexOf({ needs_you: [ORCHARD, LOOSE_ROW], in_progress: [row('move')], finished: [FINISHED], idle: [row('old', { created_ms: null })] })

const unit = (key: string, title: string) => ({
  key, title, state: 'attention', spine: ['pass', 'pass', 'fail', 'pending'], badge: 'Rejected', tone: 'bad', change: null, featured_stage: 'build', stage_flow: [], checks: [],
  merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], active_seconds: 0, wall_seconds: 0, anchor_epoch_ms: null, live_anchors_ms: [], need: null,
})
const detailOf = (ws: string, over: Rec = {}) => ({
  workstream: ws, title: `Work ${ws}`, repo: 'synthetic/orchard', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn', framing: { define: 'done', design: 'skipped' },
  planned_units: 1, done_units: 0, running_count: 0, needs_you_count: 3, latest_activity_ms: NOW - HOUR, created_ms: NOW - 3 * HOUR, version: 'v', units: [unit('pr:1', 'Collect readings')],
  arenas: [], actions: [], paused: false, ...over,
})
const inboxOf = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items })

type Answer = QueryResult | ((o: Opts) => QueryResult)
let seen: Opts[] = []
function serve(index: Answer, { items = [A, B, Q, LOOSE], caps = CAPS, detail = (ws: string) => detailOf(ws), ...rest }: { items?: unknown[]; caps?: string[]; detail?: (ws: string) => unknown } & Record<string, unknown> = {}) {
  seen = []
  const list = { scope: 'global', workstreams: [], next_cursor: null, has_more: false, total_count: 40, counts: { waiting: 30, done: 10 } }
  const answers: Record<string, Answer> = {
    status: ok({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention: null }), taxonomy: ok(TAXONOMY),
    repos: ok({ defaults: {}, repos: [{ slug: 'orchard', repo: 'synthetic/orchard' }] }), inbox: ok(inboxOf(items)), work: index,
    workstream: o => ok(detail(String(o.queryKey[3]))), workstreams: ok(list), ...rest as Record<string, Answer>,
  }
  env.queryData = { v2: (o: Opts) => { seen.push(o); const a = answers[String(o.queryKey[2])]; return a === undefined ? LOADING : typeof a === 'function' ? a(o) : a } }
}

const WORK = '#/factonio?tab=work'
const at = (m: Mounted, hash = WORK): unknown => atLocation(hash, () => { m.render(); return m.render() })
const show = (hash = WORK): unknown => at(mountArea('page'), hash)
const list = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-list'), 'list')
const detail = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-detail'), 'detail')
const rowsIn = (tree: unknown) => findAll(tree, byAttr('data-action', 'pick-row')).map(h => h.node)
const rowOf = (tree: unknown, id: string) => get(tree, byAttr('data-row', id), `row ${id}`)
const part = (tree: unknown, name: string) => find(list(tree), byAttr('data-section', name))?.node ?? null
const tap = (node: HostNode) => { fire(find(node, n => n === node)) }
const fold = (tree: unknown, name: string) => get(part(tree, name), hasCls('fc2-disc-btn'), `fold ${name}`)
const press = (tree: unknown, name: string) => { fire(find(tree, byAttr('data-action', name))) }
const view = (tree: unknown) => findAll(get(tree, byAttr('aria-label', 'View')), n => n.type === 'button').map(h => [normText(h.node), h.node.props['aria-pressed']])
const select = (tree: unknown, value: string) => { (get(tree, byAttr('data-filter', 'repo')).props['onChange'] as (e: unknown) => void)({ target: { value } }) }
const shownIds = (tree: unknown) => findAll(detail(tree), n => ['fc2-work-item', 'fc2-insp-act'].some(c => hasCls(c)(n))).map(h => h.node.props['data-id'])

beforeEach(() => { env.navigations.length = 0; env.notifications.length = 0 })
afterEach(() => { env.queryData = {} })

describe('Work: Active', () => {
  test('groups, counts and words are the served ones; two lines per row, one in Finished; folds start closed and empty ones are absent', () => {
    serve(ok(FULL))
    const m = mountArea('page')
    let tree = at(m)
    expect(view(tree)).toEqual([['Active 3', 'true'], ['All 40', 'false']])
    expect(rowsIn(tree).map(r => r.props['data-row'])).toEqual([WS, 'item:loose', 'move'])
    expect(normText(get(part(tree, 'needs-you'), n => n.type === 'h3'))).toBe('Needs you 2 · 4 decisions')
    expect(normText(get(part(tree, 'in-progress'), n => n.type === 'h3'))).toBe('In progress 1')
    expect(normText(rowOf(tree, WS))).toBe('Signal Orchard Age 3h orchard · 3 decisions · 1 Unit + 1 question 1/3 Units settled')
    expect(normText(rowOf(tree, 'item:loose'))).toBe('Which legend? Age 3h No Repository · Question')
    expect([fold(tree, 'finished'), fold(tree, 'idle')].map(b => [normText(b), b.props['aria-expanded']])).toEqual([['Finished, not marked Done 1', 'false'], ['No activity for 14 days 1', 'false']])
    expect(part(tree, 'maintenance')).toBeNull()
    tap(fold(tree, 'finished'))
    tap(fold(tree, 'idle'))
    tree = at(m)
    expect([normText(rowOf(tree, 'fin')), rowOf(tree, 'fin').props['data-one'], normText(rowOf(tree, 'old')).includes('Age unknown')]).toEqual(['Old maps Finished Age 3d', 'true', true])
    // The list needs no read per row.
    expect(new Set(seen.filter(o => o.queryKey[2] === 'workstream').map(o => o.queryKey[3]))).toEqual(new Set([WS]))
  })

  test('one decision, and none, agree in number', () => {
    serve(ok(indexOf({ needs_you: [LOOSE_ROW] })), { items: [LOOSE] })
    expect(normText(get(part(show(), 'needs-you'), n => n.type === 'h3'))).toBe('Needs you 1 · 1 decision')
    serve(ok(indexOf({ in_progress: [row('move')] })), { items: [] })
    expect(normText(get(list(show()), byAttr('data-empty', 'work')))).toBe('Nothing needs you 1 Workstream is in progress.')
    serve(ok(indexOf({}, { all_count: 0 })), { items: [] })
    expect(normText(get(list(show()), byAttr('data-empty', 'work')))).toContain('There are no Workstreams here yet.')
  })

  test('a row opens its Workstream, a loose question its item; filters stay, and the current row is marked', () => {
    serve(ok(FULL))
    const m = mountArea('page')
    let tree = at(m, `${WORK}&repo=orchard`)
    tap(rowOf(tree, WS))
    tap(rowOf(tree, 'item:loose'))
    expect(env.navigations).toEqual([`/factonio?tab=work&ws=${WS}&repo=orchard`, '/factonio?tab=work&item=loose&repo=orchard'])
    tree = at(m, `${WORK}&item=a`)
    expect(rowsIn(tree).filter(r => r.props['aria-current'] === 'true').map(r => r.props['data-row'])).toEqual([WS])
    // A link behind a fold opens that fold, unless the owner closed it.
    tree = at(m, `${WORK}&ws=fin`)
    expect([fold(tree, 'finished').props['aria-expanded'], rowOf(tree, 'fin').props['aria-current']]).toEqual(['true', 'true'])
    tap(fold(tree, 'finished'))
    expect(fold(at(m, `${WORK}&ws=fin`), 'finished').props['aria-expanded']).toBe('false')
  })

  test('a Workstream named like a loose question and that question each open their own detail', () => {
    const twin = row('loose', { decision_count: 1, items: [ref(Q)] })
    serve(ok(indexOf({ needs_you: [twin, LOOSE_ROW] })))
    const m = mountArea('page')
    const tree = at(m)
    tap(rowOf(tree, 'loose'))
    tap(rowOf(tree, 'item:loose'))
    expect(env.navigations).toEqual(['/factonio?tab=work&ws=loose', '/factonio?tab=work&item=loose'])
    expect(new Set(rowsIn(tree).map(r => r.props['id'])).size).toBe(2)
    const current = (hash: string) => rowsIn(at(m, hash)).filter(r => r.props['aria-current'] === 'true').map(r => r.props['data-row'])
    expect([current(`${WORK}&ws=loose`), current(`${WORK}&item=loose`)]).toEqual([['loose'], ['item:loose']])
    // Shown by default, the question is still its item.
    serve(ok(indexOf({ needs_you: [LOOSE_ROW] })), { items: [LOOSE] })
    expect(shownIds(show())).toEqual(['loose'])
  })

  test('Active and All share the Repository filter and keep the selection; a status link opens All, which remembers its status', () => {
    serve(ok(FULL))
    const m = mountArea('page')
    const pressView = (tree: unknown, value: string) => { fire(find(get(tree, byAttr('aria-label', 'View')), byAttr('data-value', value))) }
    let tree = at(m, `${WORK}&ws=${WS}&repo=orchard`)
    pressView(tree, 'all')
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&status=all&ws=${WS}&repo=orchard`)
    select(tree, '')
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}`)
    tree = at(m, `${WORK}&status=done`)
    expect([view(tree)[1], part(tree, 'needs-you'), part(tree, 'workstreams') === null, findAll(tree, byAttr('data-filter', 'repo')).length]).toEqual([['All 40', 'true'], null, false, 1])
    expect(normText(detail(tree))).toContain('Nothing is selected')
    fire(find(get(tree, byAttr('aria-label', 'Status')), byAttr('data-value', 'all')))
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&status=all')
    pressView(tree, 'active')
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work')
    pressView(at(m), 'all')
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&status=done')
    // `all` is this page's word: the list is asked for no status.
    at(m, `${WORK}&status=all`)
    expect(seen.filter(o => o.queryKey[2] === 'workstreams' && o.queryKey[4] === 'all')).toEqual([])
  })

  test('the filter is asked of the server; decisions it cannot place are listed apart', async () => {
    serve(ok(indexOf({ needs_you: [ORCHARD] }, { outside: { ...section([LOOSE_ROW]), decision_count: 1 } })))
    const m = mountArea('page', { rest: () => FULL })
    const tree = at(m, `${WORK}&repo=orchard`)
    expect(normText(get(part(tree, 'outside'), n => n.type === 'h3'))).toBe('Needs you, Repository unknown 1 · 1 decision, outside this filter')
    expect(view(tree)[0]).toEqual(['Active 1', 'true'])
    m.rests.length = 0
    await seen.find(o => o.queryKey[2] === 'work' && o.queryKey[4] === 'orchard')?.queryFn({} as never)
    expect(m.rests.map(r => r.path)).toEqual(['/v2/work/active?repo=orchard'])
  })
})

describe('Work: the selected Workstream', () => {
  test('shows every pending decision at once, one group per Unit, then its other items as links', () => {
    serve(ok(FULL), { items: [A, B, Q, LOOSE, QUIET] })
    const tree = show(`${WORK}&ws=${WS}`)
    const asked = get(detail(tree), byAttr('data-section', 'decisions-needed'))
    expect(normText(get(asked, n => n.type === 'h3'))).toBe('3 decisions need you')
    expect(findAll(asked, hasCls('fc2-asked-unit')).map(h => [normText(get(h.node, n => n.type === 'h4')), findAll(h.node, hasCls('fc2-work-item')).map(i => i.node.props['data-id'])]))
      .toEqual([['Unit Collect readings', ['a', 'b']], ['This Workstream', ['q']]])
    expect(normText(detail(tree)).includes('Nothing needed from you 3')).toBe(false)
    press(asked, 'open-unit')
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A1`)
    tap(get(detail(tree), n => n.props['data-action'] === 'pick-item' && n.props['data-id'] === 'quiet'))
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&item=quiet')
  })

  test('by default it is the first that needs you, without focus, and a newer one never takes its place', () => {
    let index: unknown = FULL
    serve(() => ok(index))
    const m = mountArea('page')
    const selected = (tree: unknown) => [get(tree, hasCls('fc2-work')).props['data-picked'], find(detail(tree), hasCls('fc2-inspector'))?.node.props['data-ws'] ?? null]
    expect(selected(at(m))).toEqual(['false', WS])
    const newer = row('newer', { decision_count: 1, created_ms: NOW, items: [ref(item('n'))] })
    index = indexOf({ needs_you: [newer, ORCHARD] })
    expect([selected(at(m)), m.focusLog]).toEqual([['false', WS], []])
    index = indexOf({ needs_you: [newer] })
    expect(selected(at(m))).toEqual(['false', 'newer'])
    index = indexOf({ in_progress: [ORCHARD] })
    expect(normText(detail(at(m)))).toContain('Nothing is selected')
  })

  test('a Unit or a stage opened from the Workstream shown by default names it, so All keeps it; showing it writes no route', () => {
    serve(ok(FULL))
    const m = mountArea('page')
    let tree = at(m, `${WORK}&repo=orchard`)
    expect(env.navigations).toEqual([])
    press(detail(tree), 'open-unit')
    const opened = env.navigations.at(-1) ?? ''
    expect(opened).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A1&repo=orchard`)
    tap(get(detail(tree), byAttr('data-stage', 'design')))
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&stage=design&repo=orchard`)
    press(detail(tree), 'crumb-work')
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&repo=orchard')
    tree = at(m, `#${opened}`)
    fire(find(get(tree, byAttr('aria-label', 'View')), byAttr('data-value', 'all')))
    expect(normText(detail(at(m, `#${env.navigations.at(-1)}`)))).toContain('Collect readings')
  })

  test('an item that needs nothing is shown exactly once, whatever the Workstream asks', () => {
    const DESIGN = item('design', { kind: 'approve_design', title: 'Approve the design', actions: [{ ...action('design'), kind: 'decide', endpoint: '/v2/decide', pins: { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'approve_design' } }] })
    const other = item('other', { unit_key: 'pr:1', needs_you: false, lane: 'handled', lane_reason: 'A worker has it.', actions: [] })
    const awaiting = (ws: string) => detailOf(ws, { framing: { define: 'done', design: 'awaiting' }, units: [], actions: DESIGN.actions })
    const calm = (ws: string) => detailOf(ws, { needs_you_count: 0 })
    for (const [name, items, served, listed, hash] of [
      ['a Unit decides', [A, QUIET, other], detailOf, ['quiet', 'other'], ''], ['a design waits', [DESIGN, QUIET, other], awaiting, ['quiet', 'other'], ''],
      ['a design waits, its step open', [DESIGN, QUIET, other], awaiting, ['quiet', 'other'], '&stage=design'], ['a design waits beside a decision', [A, DESIGN, QUIET, other], awaiting, ['quiet', 'other'], ''],
      ['a design waits, its item unread', [QUIET, other], awaiting, ['quiet', 'other'], ''], ['nothing waits', [QUIET, other], calm, ['other'], ''],
    ] as const) {
      serve(ok(FULL), { items: [...items], detail: served })
      const pane = detail(show(`${WORK}&ws=${WS}${hash}`))
      const links = findAll(pane, byAttr('data-action', 'pick-item')).map(h => h.node.props['data-id'])
      expect([name, links]).toEqual([name, [...listed]])
      expect([name, normText(pane).split('Nothing waits on it.').length - 1]).toEqual([name, listed.length === 1 ? 1 : 0])
    }
  })

  test('a decision recorded here leaves every count at once, and its Workstream keeps its row', async () => {
    serve(ok(indexOf({ needs_you: [ORCHARD] })))
    const m = mountArea('page')
    let tree = at(m, `${WORK}&ws=${WS}`)
    fire(find(get(detail(tree), byAttr('data-id', 'a')), byAttr('data-action', 'run')))
    await tick()
    tree = at(m, `${WORK}&ws=${WS}`)
    expect(m.posts().map(p => p.path)).toEqual(['/publish-change'])
    expect(normText(get(part(tree, 'needs-you'), n => n.type === 'h3'))).toBe('Needs you 1 · 2 decisions')
    expect(normText(rowOf(tree, WS))).toContain('orchard · 2 decisions')
    expect(normText(get(detail(tree), byAttr('id', 'fc2-asked-h')))).toBe('2 decisions need you')
    for (const id of ['b', 'q']) fire(find(get(detail(tree), byAttr('data-id', id)), byAttr('data-action', 'run')))
    await tick()
    tree = at(m, `${WORK}&ws=${WS}`)
    expect([normText(get(part(tree, 'needs-you'), n => n.type === 'h3')), normText(rowOf(tree, WS)).includes('Decision recorded')]).toEqual(['Needs you 1 · 0 decisions', true])
  })

  test('a recorded decision never returns to the counts, whichever of the index and the Inbox is read again first; a new offer does', async () => {
    const two = indexOf({ needs_you: [row(WS, { summary: '2 decisions', decision_count: 2, items: [ref(A), ref(B)] })] })
    const one = indexOf({ needs_you: [row(WS, { summary: 'Ask b', decision_count: 1, items: [ref(B)] })] })
    for (const first of ['inbox', 'index']) {
      let index: unknown = two
      let items: unknown[] = [A, B]
      serve(() => ok(index), { inbox: () => ok(inboxOf(items)) })
      const m = mountArea('page')
      const hash = `${WORK}&ws=${WS}`
      const counts = (tree: unknown) => [normText(get(part(tree, 'needs-you'), n => n.type === 'h3')), normText(get(detail(tree), byAttr('id', 'fc2-asked-h')))]
      const ONE = ['Needs you 1 \u00b7 1 decision', '1 decision needs you']
      const TWO = ['Needs you 1 \u00b7 2 decisions', '2 decisions need you']
      expect(counts(at(m, hash))).toEqual(TWO)
      fire(find(get(detail(at(m, hash)), byAttr('data-id', 'a')), byAttr('data-action', 'run')))
      await tick()
      expect(counts(at(m, hash))).toEqual(ONE)
      if (first === 'inbox') items = [B]
      else index = one
      const tree = at(m, hash)
      expect([first, counts(tree), normText(rowOf(tree, WS)).includes('Ask b')]).toEqual([first, ONE, true])
      items = [B]
      expect([shownIds(at(m, hash)), counts(at(m, hash))]).toEqual([['b'], ONE])
      index = two
      items = [{ ...A, actions: [{ ...action('a'), pins: { change_id: 'a', expected_head_sha: 'next' } }] }, B]
      expect([first, counts(at(m, hash))]).toEqual([first, TWO])
    }
  })

  test('a recorded decision that a fresh read still offers after it left the Inbox is said to be unconfirmed, not counted', async () => {
    let items: unknown[] = [A, B]
    serve(ok(indexOf({ needs_you: [row(WS, { summary: '2 decisions', decision_count: 2, items: [ref(A), ref(B)] })] })), { inbox: () => ok(inboxOf(items)) })
    const m = mountArea('page', { rest: path => (path === '/publish-change' ? { ok: true } : { actions: A.actions }) })
    const hash = `${WORK}&ws=${WS}`
    fire(find(get(detail(at(m, hash)), byAttr('data-id', 'a')), byAttr('data-action', 'run')))
    await tick()
    items = [B]
    at(m, hash)
    await seen.find(o => o.queryKey[2] === 'workstream')?.queryFn({} as never)
    const tree = at(m, hash)
    expect(normText(get(part(tree, 'needs-you'), n => n.type === 'h3'))).toBe('Needs you 1 \u00b7 1 decision')
    expect(normText(rowOf(tree, WS))).toContain('Ask b \u00b7 Recorded decision not confirmed')
  })

  test('once its last ask left the Inbox, a Workstream keeps its row and a loose question goes', async () => {
    let items: unknown[] = [Q, LOOSE]
    serve(ok(indexOf({ needs_you: [row(WS, { decision_count: 1, items: [ref(Q)] }), LOOSE_ROW] })), { inbox: () => ok(inboxOf(items)) })
    const m = mountArea('page')
    for (const [hash, id] of [[`${WORK}&ws=${WS}`, 'q'], [`${WORK}&item=loose`, 'loose']] as const) {
      fire(find(get(detail(at(m, hash)), byAttr('data-id', id)), byAttr('data-action', 'run')))
      await tick()
    }
    items = []
    const tree = at(m)
    expect([rowsIn(tree).map(r => r.props['data-row']), normText(rowOf(tree, WS)).includes('Decision recorded')]).toEqual([[WS], true])
  })

  test('a finished Workstream reads Finished in its detail, not Waiting; once the detail is fresher, its own status', () => {
    const waiting = (ws: string) => detailOf(ws, { status: 'waiting', status_label: 'Waiting', needs_you_count: 0 })
    serve(ok(FULL), { detail: ws => ({ ...waiting(ws), finished: true }) })
    const badge = (tree: unknown) => normText(get(get(detail(tree), hasCls('fc2-insp-meta')), hasCls('fc2-badge')))
    expect(badge(show(`${WORK}&ws=fin`))).toBe('Finished')
    serve(ok(FULL), { detail: ws => ({ ...waiting(ws), latest_activity_ms: NOW }) })
    expect(badge(show(`${WORK}&ws=fin`))).toBe('Waiting')
  })

  test('unread decisions are never "Nothing needed from you"; the way back outlives every failure', () => {
    let reads = 0
    serve(ok(FULL), { inbox: { ...failed(503, 'kanban.db is unreadable.'), refetch: () => { reads++ } } })
    const tree = show(`${WORK}&ws=${WS}`)
    expect([normText(detail(tree)).includes('kanban.db is unreadable.'), normText(detail(tree)).includes('Nothing needed from you')]).toEqual([true, false])
    press(detail(tree), 'retry-read')
    expect(reads).toBe(1)
    serve(ok(FULL), { workstream: failed(503, 'The ledger is unreadable.') })
    const down = show(`${WORK}&ws=${WS}&repo=orchard`)
    expect(normText(detail(down))).toContain('The ledger is unreadable. Retry')
    press(detail(down), 'back-to-work')
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&repo=orchard')
  })

  test('an item wins over a Workstream, and a closed one says so', () => {
    serve(ok(FULL))
    expect(shownIds(show(`${WORK}&ws=fin&item=loose`))).toEqual(['loose'])
    expect(normText(detail(show(`${WORK}&item=gone`)))).toBe('Back to Work That gate is closed It was handled since this link was made.')
  })
})

describe('Work: a read that failed or is out of date', () => {
  const DOWN = { status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } }
  /** One read in turn: good, then failing over what it last answered, or paused with it. */
  const reader = (data: unknown) => {
    const r = { data, down: false, reads: 0 }
    return { r, answer: (): QueryResult => ({ ...ok(r.data), ...(r.down ? { isError: true, error: DOWN } : {}), refetch: () => { r.reads++ } }) }
  }
  const alerts = (node: unknown) => findAll(node, byAttr('role', 'alert')).map(h => normText(h.node))
  const calm = (tree: unknown) => normText(detail(tree)).split('Nothing needed from you').length - 1
  const badge = (tree: unknown) => normText(get(get(detail(tree), hasCls('fc2-insp-meta')), hasCls('fc2-badge')))
  const INBOX_DOWN = 'Could not refresh the decisions: kanban.db is unreadable. Retry'
  const PAUSED = 'Live updates paused \u00b7 retrying Retry'
  const DESIGN = item('design', { kind: 'approve_design', actions: [{ ...action('design'), kind: 'decide', endpoint: '/v2/decide', pins: { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'approve_design' } }] })
  const waits = (ws: string) => detailOf(ws, { framing: { define: 'done', design: 'awaiting' }, units: [], actions: DESIGN.actions })
  const quiet = (ws: string) => detailOf(ws, { status: 'waiting', status_label: 'Waiting', tone: 'muted', needs_you_count: 0 })
  /** Every way a decision is shown: where, over which items and detail, and what must stay on screen. */
  const PLACES = [
    ['by default', '', [A, B, Q, LOOSE], detailOf, 'Publish a'], ['a Workstream', `&ws=${WS}`, [A, B, Q, LOOSE], detailOf, 'Publish q'],
    ['a Unit with its own gate', `&ws=${WS}&unit=pr%3A1`, [A, LOOSE], detailOf, 'Sentence of a'], ['a design', `&ws=${WS}&stage=define`, [DESIGN, LOOSE], waits, 'Open the Design step'],
    ['a design, its step open', `&ws=${WS}&stage=design`, [DESIGN, LOOSE], waits, 'Publish design'], ['only quiet items', `&ws=${WS}`, [QUIET, item('h', { needs_you: false, lane: 'handled', actions: [] })], quiet, 'Title of h'],
    ['no items', `&ws=${WS}`, [], quiet, 'Collect readings'], ['a loose item', '&item=loose', [LOOSE], detailOf, 'Publish loose'],
  ] as const

  test('an Inbox that cannot be refreshed is said once above every kind of detail, which stays; a good read clears it', () => {
    for (const [name, hash, items, served, kept] of PLACES) {
      const box = reader(inboxOf([...items]))
      serve(ok(FULL), { items: [...items], detail: served, inbox: box.answer })
      const m = mountArea('page')
      const said = (tree: unknown) => [alerts(detail(tree)), normText(detail(tree)).includes(kept)]
      expect([name, said(at(m, `${WORK}${hash}`))]).toEqual([name, [[], true]])
      const before = calm(at(m, `${WORK}${hash}`))
      box.r.down = true
      const tree = at(m, `${WORK}${hash}`)
      const words = name === 'a loose item' ? INBOX_DOWN.replace('decisions', 'list') : INBOX_DOWN
      expect([name, said(tree), findAll(list(tree), byAttr('data-read', 'inbox')).map(h => h.node.props['data-twice'])]).toEqual([name, [[words], true], ['true']])
      // The list of quiet items keeps its title; the verdict that nothing is needed goes.
      expect([name, calm(tree)]).toEqual([name, name === 'only quiet items' ? 1 : 0])
      press(detail(tree), 'retry-read')
      expect([name, box.r.reads]).toEqual([name, 1])
      box.r.down = false
      expect([name, said(at(m, `${WORK}${hash}`)), calm(at(m, `${WORK}${hash}`))]).toEqual([name, [[], true], before])
    }
  })

  test('a first Inbox read that fails is said once, with no zero and nothing called closed', () => {
    for (const [name, hash, items, served] of PLACES) {
      serve(ok(FULL), { items: [...items], detail: served, inbox: failed(503, 'kanban.db is unreadable.') })
      const tree = show(`${WORK}${hash}`)
      expect([name, alerts(detail(tree)).length, calm(tree), normText(detail(tree)).includes('closed'), normText(detail(tree)).includes('0 decisions')]).toEqual([name, 1, 0, false, false])
      expect(normText(get(part(tree, 'needs-you'), n => n.type === 'h3'))).toBe('Needs you 2 \u00b7 4 decisions')
    }
  })

  test('paused updates are said in each pane with a way to read again, over the same content', async () => {
    for (const [name, hash, items, served, kept] of PLACES) {
      serve(ok(FULL), { items: [...items], detail: served, caps: [...CAPS, 'v2_events'] })
      const m = mountArea('page', { rest: path => (path.startsWith('/v2/events') ? Promise.reject(DOWN) : {}) })
      at(m, `${WORK}${hash}`)
      await tick()
      const tree = at(m, `${WORK}${hash}`)
      const notes = (node: HostNode) => findAll(node, byAttr('data-read', 'paused')).map(h => normText(h.node))
      expect([name, notes(detail(tree)), notes(list(tree)), alerts(tree), normText(detail(tree)).includes(kept)]).toEqual([name, [PAUSED], [PAUSED], [], true])
      expect([name, calm(tree)]).toEqual([name, name === 'only quiet items' ? 1 : 0])
      m.unmount()
    }
  })

  test('a failed refresh and its recovery keep the open confirmation, the typed draft and what was already sent', async () => {
    const ask = { ...A, actions: [{ ...action('a'), confirmation: 'confirm', inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 400 }] }] }
    const box = reader(inboxOf([ask, B, Q]))
    for (const hash of ['', `&ws=${WS}`]) {
      box.r.down = false
      serve(ok(FULL), { inbox: box.answer })
      const m = mountArea('page')
      const draft = (tree: unknown) => findAll(get(detail(tree), byAttr('data-id', 'a')), n => n.type === 'textarea').map(h => h.node.props['value'])
      const go = () => at(m, `${WORK}${hash}`)
      fire(find(get(detail(go()), byAttr('data-id', 'a')), n => n.type === 'button' && normText(n) === 'Publish a'))
      ;(get(get(detail(go()), byAttr('data-id', 'a')), n => n.type === 'textarea').props['onChange'] as (e: unknown) => void)({ target: { value: 'half a reason' } })
      fire(find(get(detail(go()), byAttr('data-id', 'b')), byAttr('data-action', 'run')))
      await tick()
      const shown = (tree: unknown) => [draft(tree), normText(get(detail(tree), byAttr('id', 'fc2-asked-h'))), normText(get(detail(tree), byAttr('data-id', 'b')))]
      const before = shown(go())
      expect(before.slice(0, 2)).toEqual([['half a reason'], '2 decisions need you'])
      box.r.down = true
      expect([shown(go()), alerts(detail(go()))]).toEqual([before, [INBOX_DOWN]])
      box.r.down = false
      expect([shown(go()), alerts(detail(go())), m.posts().length]).toEqual([before, [], 1])
      m.unmount()
    }
  })

  test('whichever of the list and the Inbox fails, the other is still read, and each says only its own failure', () => {
    for (const down of ['inbox', 'index']) {
      const box = reader(inboxOf([A, B, Q, LOOSE]))
      const index = reader(FULL)
      serve(index.answer, { inbox: box.answer })
      const m = mountArea('page')
      at(m)
      const newer = item('new')
      if (down === 'inbox') Object.assign(index.r, { data: indexOf({ needs_you: [row(WS, { decision_count: 4, summary: '4 decisions', items: [A, B, Q, newer].map(i => ref(i)) }), LOOSE_ROW] }) })
      else Object.assign(box.r, { data: inboxOf([newer, A, B, Q, LOOSE]) })
      Object.assign(down === 'inbox' ? box.r : index.r, { down: true })
      const tree = at(m)
      const own = (id: string) => [list(tree), detail(tree)].map(p => findAll(p, byAttr('data-read', id)).length)
      expect([down, own('inbox'), own('index'), find(tree, byAttr('data-part', 'differs'))]).toEqual([down, down === 'inbox' ? [1, 1] : [0, 0], down === 'index' ? [1, 0] : [0, 0], null])
      expect([down, normText(get(part(tree, 'needs-you'), n => n.type === 'h3')), normText(get(detail(tree), byAttr('id', 'fc2-asked-h')))])
        .toEqual([down, down === 'inbox' ? 'Needs you 2 \u00b7 5 decisions' : 'Needs you 2 \u00b7 4 decisions', down === 'inbox' ? '3 decisions need you' : '4 decisions need you'])
    }
  })

  test('two good reads that disagree say so until they agree, and are read again; a refresh under way says nothing', () => {
    const newer = item('new')
    for (const [name, items, hash, want] of [
      ['asked only by the Inbox', [newer, A, B, Q, LOOSE], '', true], ['a loose one only in the Inbox', [item('l2', { workstream: null }), A, B, Q, LOOSE], '', true],
      ['asked only by the list', [A, B, LOOSE], '', true], ['of a Workstream the filter leaves out', [item('far', { workstream: 'far' }), A, B, Q, LOOSE], '&repo=orchard', false],
      ['of a Workstream listed under the filter', [newer, A, B, Q, LOOSE], '&repo=orchard', true], ['agreeing', [A, B, Q, LOOSE], '', false],
    ] as const) {
      const box = reader(inboxOf([...items]))
      const index = reader(FULL)
      serve(index.answer, { inbox: box.answer })
      const m = mountArea('page')
      const note = () => find(list(at(m, `${WORK}${hash}`)), byAttr('data-part', 'differs'))?.node ?? null
      expect([name, note() !== null]).toEqual([name, want])
      if (!want) continue
      press(note(), 'retry-read')
      expect([name, box.r.reads, index.r.reads]).toEqual([name, 1, 1])
      serve(() => ({ ...index.answer(), isFetching: true }) as QueryResult, { inbox: box.answer })
      expect([name, note()]).toEqual([name, null])
    }
  })

  test('nothing is called calm or closed on a list or an Inbox that is not current', () => {
    const index = reader(indexOf({ in_progress: [row('move')] }))
    const box = reader(inboxOf([]))
    serve(index.answer, { inbox: box.answer })
    const m = mountArea('page')
    const title = () => normText(get(get(list(at(m)), byAttr('data-empty', 'work')), n => n.type === 'h3'))
    expect(title()).toBe('Nothing needs you')
    index.r.down = true
    expect(title()).toBe('Nothing needed you when this was last read')
    index.r.down = false
    box.r.data = inboxOf([LOOSE])
    expect(title()).toBe('Nothing needed you when this was last read')
    box.r.down = true  // the kept Inbox still asks for it
    expect(title()).toBe('Nothing needed you when this was last read')
    box.r.down = false
    serve(() => ({ ...index.answer(), isFetching: true }) as QueryResult, { inbox: box.answer })
    expect(title()).toBe('Nothing needed you when this was last read')
    serve(index.answer, { inbox: box.answer })
    Object.assign(box.r, { data: inboxOf([]), down: true })
    expect(title()).toBe('Nothing needed you when this was last read')
    box.r.down = false
    expect(title()).toBe('Nothing needs you')
    serve(index.answer, { inbox: LOADING })
    expect(title()).toBe('Nothing needs you')
    serve(index.answer, { inbox: box.answer })
    const gate = () => normText(get(detail(at(m, `${WORK}&item=loose`)), byAttr('data-empty', 'not-found')))
    Object.assign(box.r, { data: inboxOf([]), down: true })
    expect(gate()).toContain('That gate could not be checked')
    box.r.down = false
    expect(gate()).toContain('That gate is closed')
    index.r.data = indexOf({ needs_you: [LOOSE_ROW] })
    expect(gate()).toContain('That gate could not be checked')
  })

  test('Finished comes from the read that shows it, never from an older list; the detail and All agree', () => {
    const summary = (finished?: boolean) => ({ ...detailOf('fin', { status: 'waiting', status_label: 'Waiting', tone: 'muted', needs_you_count: 0, needs: [], framing_need: null, framing_steps: [] }), units: [], ...(finished === undefined ? {} : { finished }) })
    const page = (finished?: boolean) => ({ scope: 'global', workstreams: [summary(finished)], next_cursor: null, has_more: false, total_count: 1, counts: { waiting: 1 } })
    const moved = indexOf({ in_progress: [row('fin', { status: 'waiting', status_label: 'Waiting' })] })
    // `finished`: what the detail and All were served; the time and status are the same throughout.
    for (const [name, finished, global, down, scoped, items, want] of [
      ['a finished one', true, FULL, false, FULL, [], 'Finished'], ['the plan grew, the list still says Finished', false, FULL, false, FULL, [], 'Waiting'],
      ['the plan grew and the list cannot be refreshed', false, FULL, true, moved, [], 'Waiting'], ['the list was read first', true, moved, false, moved, [], 'Waiting'],
      ['a new decision in the Inbox', true, FULL, false, FULL, [item('n', { workstream: 'fin' })], 'Waiting'], ['an older backend', undefined, FULL, false, FULL, [], 'Waiting'],
      ['the list failed, its own read did not', true, FULL, true, FULL, [], 'Finished'],
    ] as const) {
      for (const repo of ['', '&repo=orchard']) {
        const index = (o: Opts): QueryResult => (o.queryKey[4] === '' ? (down ? failed(503, 'kanban.db is unreadable.', global) : ok(global)) : ok(scoped))
        serve(index, { items: [...items], detail: () => summary(finished), workstreams: ok(page(finished)) })
        const m = mountArea('page')
        expect([name, repo, badge(at(m, `${WORK}&ws=fin${repo}`))]).toEqual([name, repo, want])
        expect([name, repo, normText(get(get(list(at(m, `${WORK}&status=all${repo}`)), byAttr('data-ws', 'fin')), hasCls('fc2-badge')))]).toEqual([name, repo, want])
        if (finished === undefined) continue
        serve(o => (o.queryKey[3] === 'all' ? ok(historyOf([row('fin', { status: 'waiting', status_label: finished ? 'Finished' : 'Waiting' })])) : index(o)), { items: [...items], detail: () => summary(finished), caps: [...CAPS, 'v2_work_all'] })
        expect([name, repo, rowOf(list(at(mountArea('page'), `${WORK}&status=all${repo}`)), 'fin').props['title']]).toEqual([name, repo, `Work fin \u00b7 ${want}`])
      }
    }
  })

  test('a decision recorded here leaves its row in All as it leaves the one in Active; an older backend shows no search', async () => {
    const caps = [...CAPS, 'v2_work_all']
    const asked = row(WS, { title: 'Signal Orchard', status: 'needs_you', status_label: 'Needs you', summary: 'Ask a', decision_count: 1, items: [ref(A)] })
    serve(o => ok(o.queryKey[3] === 'all' ? historyOf([asked]) : indexOf({ needs_you: [asked] })), { items: [A], caps })
    const m = mountArea('page')
    const tone = (tree: unknown) => get(rowOf(list(tree), WS), hasCls('fc2-tone')).props['data-tone']
    let tree = at(m, `${WORK}&status=all&ws=${WS}`)
    expect([tone(tree), normText(get(list(tree), byAttr('data-part', 'total'))), findAll(list(tree), byAttr('data-filter', 'q')).length]).toEqual(['warn', '1 Workstream', 1])
    fire(find(get(detail(tree), byAttr('data-id', 'a')), byAttr('data-action', 'run')))
    await tick()
    tree = at(m, `${WORK}&status=all&ws=${WS}`)
    expect([tone(tree), tone(at(m, `${WORK}&ws=${WS}`))]).toEqual(['muted', 'muted'])
    serve(ok(FULL))
    tree = show(`${WORK}&status=all`)
    expect([findAll(list(tree), byAttr('data-filter', 'q')).length, normText(get(list(tree), byAttr('data-part', 'limited')))]).toEqual([0, 'Search and weeks need a newer Factonio backend. The history is listed as before.'])
  })

  test('each other read says its own failure once, first or later, and keeps what it had', () => {
    const REPOS = { defaults: {}, repos: [{ slug: 'orchard', repo: 'synthetic/orchard' }] }
    const status = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }
    const down = (data?: unknown) => failed(503, 'Down.', data)
    for (const [name, hash, over, pane, want] of [
      ['Repositories', '&repo=orchard', { repos: down() }, list, 'Could not read the Repositories: Down. Retry'], ['Repositories, kept', '', { repos: down(REPOS) }, list, 'Could not refresh the Repositories: Down. Retry'],
      ['status, kept', '', { status: down(status) }, list, 'Could not refresh the Factonio status: Down. Retry'], ['status', '', { status: down(), inbox: LOADING }, list, 'Down. Retry'], ['status of a linked Workstream', `&ws=${WS}`, { status: down() }, detail, 'Down. Retry'],
      ['the Workstream, kept', `&ws=${WS}`, { workstream: down(detailOf(WS)) }, detail, 'Could not refresh this Workstream: Down. Retry'], ['the Workstream', `&ws=${WS}`, { workstream: down() }, detail, 'Down. Retry'],
      ['the counts beside All, kept', '&status=all', { work: down(FULL) }, list, 'Could not refresh the Active and All counts: Down. Retry'], ['the counts beside All', '&status=all', { work: down() }, list, 'Could not read the Active and All counts: Down. Retry'],
    ] as const) {
      serve(ok(FULL), over)
      const tree = show(`${WORK}${hash}`)
      const twice = findAll(tree, byAttr('data-twice', 'true')).flatMap(h => alerts(h.node)).length  // hidden where both panes show
      expect([name, alerts(tree).length - twice, alerts(pane(tree))]).toEqual([name, 1, [want]])
    }
    serve(ok(FULL), { repos: down() })
    const chosen = get(list(show(`${WORK}&repo=orchard`)), byAttr('data-filter', 'repo'))
    expect([chosen.props['value'], normText(chosen)]).toEqual(['orchard', 'All repositories orchard'])
  })
})

describe('Work: states of the list', () => {
  test('loading, a failure with its ways on, and stale content are told apart', () => {
    serve(LOADING)
    expect(get(list(show()), hasCls('fc2-state')).props['data-state']).toBe('loading')
    let reads = 0
    serve({ ...failed(503, 'kanban.db is unreadable.'), refetch: () => { reads++ } })
    const tree = show(`${WORK}&repo=orchard`)
    expect(normText(get(list(tree), byAttr('role', 'alert')))).toBe('kanban.db is unreadable. Retry Show all repositories')
    expect([view(tree).map(v => v[0]), find(list(tree), byAttr('data-empty', 'work'))]).toEqual([['Active', 'All'], null])
    press(list(tree), 'retry-read')
    press(list(tree), 'all-repositories')
    expect([reads, env.navigations.at(-1)]).toEqual([1, '/factonio?tab=work'])
    serve(failed(503, 'kanban.db is unreadable.', FULL))
    const stale = show()
    expect([normText(get(list(stale), byAttr('role', 'alert'))), rowsIn(stale).length]).toEqual(['Could not refresh the list: kanban.db is unreadable. Retry', 3])
  })

  test('a partial answer says so and keeps its rows', () => {
    serve(ok({ ...FULL, partial: true }))
    const tree = show()
    expect([normText(get(list(tree), byAttr('data-part', 'partial'))).startsWith('Some facts could not be read.'), rowsIn(tree).length]).toEqual([true, 3])
  })

  test('without the route both lists stay as they were, with a notice', () => {
    for (const [index, caps] of [[LOADING, CAPS.filter(c => c !== 'v2_work_active')], [failed(404, 'Not Found'), CAPS], [failed(405, 'Method Not Allowed'), CAPS]] as const) {
      serve(index, { caps: [...caps] })
      const tree = show()
      expect(normText(get(list(tree), byAttr('data-part', 'limited')))).toContain('needs a newer Factonio backend')
      expect([part(tree, 'needs-you') !== null, part(tree, 'workstreams') !== null, shownIds(tree)]).toEqual([true, true, ['a']])
    }
  })
})

describe('Work: the reads of the list and of the history', () => {
  const caps = [...CAPS, 'v2_work_all']
  const ask = (kind: string) => seen.findLast(o => o.queryKey[2] === 'work' && o.queryKey[3] === kind)
  const read = (kind: string) => Promise.resolve(ask(kind)?.queryFn({} as never)).then(() => 'read', (e: unknown) => String(e))

  test('an answer without the lists the page draws is a failed read; whatever else it has or lacks is accepted', async () => {
    const history = historyOf([ORCHARD])
    const bare = { items: [{}] }
    const week = (rows: unknown) => ({ ...history, weeks: [{ start: null, count: 1, rows }] })
    const cases: [string, unknown, string][] = [
      ...[history, week([bare]), { weeks: [], later: 1 }].map(a => ['all', a, 'read'] as [string, unknown, string]),
      ...[null, 'text', [], {}, { ...history, weeks: null }, { ...history, weeks: {} }, { ...history, weeks: [null] }, week(undefined), week([null]), week([{ id: 'x' }]), week([{ items: [null] }])].map(a => ['all', a, 'failed'] as [string, unknown, string]),
      ...[FULL, { groups: [{ kind: 'later', rows: [bare] }], outside: { rows: [] } }].map(a => ['active', a, 'read'] as [string, unknown, string]),
      ...[null, {}, { ...FULL, groups: null }, { ...FULL, groups: [{ kind: 'idle' }] }, { ...FULL, outside: null }, { ...FULL, outside: { rows: {} } }, { ...FULL, outside: { rows: [{ id: 'x' }] } }].map(a => ['active', a, 'failed'] as [string, unknown, string]),
    ]
    for (const [kind, answer, want] of cases) {
      serve(o => (o.queryKey[3] === 'all' ? LOADING : ok(FULL)), { caps })
      at(mountArea('page', { rest: () => answer }), `${WORK}&status=all`)
      const got = await read(kind)
      expect([kind, answer, got === 'read' ? got : 'failed']).toEqual([kind, answer, want])
      if (want === 'failed') expect(got).toContain('Factonio sent an answer this page cannot read.')
    }
  })

  test('a search that could not read everything says that matches may be missing, never that there is none', () => {
    const said = (answer: Rec, q: string) => {
      serve(o => ok(o.queryKey[3] === 'all' ? { ...historyOf([]), ...answer } : FULL), { caps })
      const m = mountArea('page')
      const input = get(list(at(m, `${WORK}&status=all`)), byAttr('data-filter', 'q'))
      ;(input.props['onChange'] as (e: unknown) => void)({ target: { value: q } })
      ;(get(list(m.render()), byAttr('data-filter', 'q')).props['onKeyDown'] as (e: unknown) => void)({ key: 'Enter' })
      const tree = list(at(m, `${WORK}&status=all`))
      const text = (name: string, value: string) => { const hit = find(tree, byAttr(name, value)); return hit === null ? null : normText(hit.node) }
      expect(findAll(tree, n => ['partial', 'total'].includes(String(n.props['data-part']))).every(h => h.node.props['role'] === 'status')).toBe(true)
      return [text('data-part', 'partial'), text('data-part', 'total'), text('data-empty', 'workstreams')]
    }
    const missing = 'Some plans or other facts could not be read, so matches may be missing.'
    const help = 'Change the search or a filter, or clear them all.'
    const one = historyOf([ORCHARD])
    expect(said({ weeks: [], partial: true }, 'docs')).toEqual([missing, '0 Workstreams found', `No matches found ${help}`])
    expect(said({ ...one, partial: true }, 'docs')).toEqual([missing, '1 Workstream found', null])
    expect(said({ weeks: [] }, 'docs')).toEqual([null, '0 Workstreams', `No Workstreams match ${help}`])
    expect(said({ ...one, partial: true }, '')).toEqual(['Some facts could not be read. A Workstream that may be finished shows its last known status.', '1 Workstream', null])
  })

  test('the history of one connection or profile is asked of no other, whenever the host asks again', async () => {
    let profile = 'default'
    const restore = patchHost({ state: { gatewayProfile: { get: () => profile, subscribe: () => () => undefined } } })
    try {
      serve(o => (o.queryKey[3] === 'all' ? LOADING : ok(FULL)), { caps })
      const m = mountArea('page', { rest: () => historyOf([ORCHARD]) })
      at(m, `${WORK}&status=all`)
      const [key, sent] = [ask('all')?.queryKey, () => m.rests.filter(r => r.path.startsWith('/v2/work/all')).length]
      expect([await read('all'), sent()]).toEqual(['read', 1])
      profile = 'work' // the host asks again before the page has drawn the switch
      expect([(await read('all')) === 'read', sent()]).toEqual([false, 1])
      at(m, `${WORK}&status=all`)
      expect(ask('all')?.queryKey).not.toEqual(key)
      expect([await read('all'), sent()]).toEqual(['read', 2])
    } finally { restore() }
  })
})
