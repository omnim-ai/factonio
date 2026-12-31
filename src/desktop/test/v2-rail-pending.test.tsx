// The sidebar's pending questions: each in its own place whatever is folded, filtered or unread, one open review at a
// time, the header's count with Next, and nothing but a deliberate press that opens, focuses or scrolls.
// No JSX: views load after ./harness mocks the jsx-runtime.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult, Storage } from './harness'
import { askIds, askItem, askRows, byAttr, deferred, env, find, findAll, fire, get, hasCls, makeStorage, mountArea, mountAreas, normText, patchHost, servedSpines, tick, toggleAsk } from './harness'

type Rec = Record<string, unknown>

const S = 'sess_ask'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const FAILED = { data: undefined, isLoading: false, isError: true, error: { status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } } } as QueryResult
const WS_KEY = `workstreams/session/${S}`
const BOX_KEY = `inbox/session/${S}`
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: ['v2_inbox', 'v2_workstreams', 'v2_question'], attention: { need_you_count: 0, running_count: 0, preview: [] } }
const TAXONOMY = { version: '1', decision_types: [], categories: [], phases: [], workstream_statuses: [], inbox_kinds: [], card_phases: [], results: [],
  stages: [{ code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }] }
const unit = (key: string, activity = 'waiting', o: Rec = {}) => ({ key, title: `Unit ${key}`, state: 'gate_wait', spine: ['pass', 'pass', 'pass', 'pending'], badge: 'Held', tone: 'warn', change: null,
  featured_stage: 'merge_gate', status_line: 'Held', active_seconds: null, live_anchors_ms: [], need: null, activity, ...o })
const ws = (workstream: string, units: Rec[], o: Rec = {}) => ({ workstream, title: `WS ${workstream}`, repo: 'acme', mode: 'feature', status: 'in_progress', status_label: 'In progress', status_reason: null, tone: 'info',
  framing: { define: 'done', design: 'done' }, planned_units: units.length, done_units: 0, running_count: 0, needs_you_count: 0, latest_activity_ms: 1, created_ms: 1, version: 'v', units, ...o })
const LIST = (workstreams: Rec[], o: Rec = {}) => ({ scope: 'session', next_cursor: null, has_more: false, total_count: workstreams.length, counts: { in_progress: workstreams.length }, workstreams, ...o })
const LAND = (id: string) => ({ kind: 'land_change', label: 'Land', consequence_label: 'Merges it.', enabled: true, disabled_reason: null, endpoint: '/v2/land', method: 'POST', pins: { change_id: id },
  inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 500 }], confirmation: 'confirm', accepts_idempotency_key: false })
const ask = (id: string, o: Rec = {}) => ({ id, kind: 'land_change', needs_you: true, lane: 'needs_you', lane_reason: null, title: `Ask ${id}`, sentence: 's', context: null, workstream: 'alpha', unit_key: 'u1', repo: 'acme',
  card_id: null, created_ms: 1, deep_link: '', actions: [LAND(id)], in_session: null, intervention: null, reason: `Why ${id}`, ...o })
const BOX = (items: Rec[], o: Rec = {}) => ({ scope: 'session', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [], outside_need_you_count: 0 }, items, ...o })

let answers: Record<string, QueryResult> = {}
/** Serve the scope's list and inbox (or any read by its key). */
function serve(list: Rec[] | QueryResult, items: Rec[] | QueryResult, o: Record<string, QueryResult> = {}) {
  const spines = servedSpines({ [WS_KEY]: Array.isArray(list) ? LIST(list) : null }) as Rec
  answers = { status: ok(STATUS), 'meta/taxonomy': ok(TAXONOMY), [WS_KEY]: Array.isArray(list) ? ok(spines[WS_KEY]) : list, [BOX_KEY]: Array.isArray(items) ? ok(BOX(items)) : items, ...o }
}
beforeEach(() => {
  env.scrolls.length = 0
  env.navigations.length = 0
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => answers[o.queryKey[3] === 'question' ? 'question' : (o.queryKey as QueryKey).slice(2).join('/')] ?? LOADING }
})
afterEach(() => {
  env.queryData = {}
  env.navigations.length = 0
})

const mount = (storage: Storage = makeStorage(), rest?: (path: string) => unknown): Mounted => mountArea('pane', { focused: S, storage, ...(rest ? { rest } : {}) })
const opened = (m: Mounted) => askRows(m.render()).filter(n => n.props['data-open'] === 'true').map(n => n.props['data-id'])
const next = (m: Mounted) => { fire(find(m.render(), byAttr('data-action', 'next-pending'))); m.render() }
const count = (m: Mounted) => { const at = find(m.render(), hasCls('fc2-rail-pending')); return at === null ? null : normText(at.node) }
const section = (m: Mounted, id: string) => get(m.render(), n => n.type === 'section' && n.props['data-ws'] === id, id)
const unitLi = (m: Mounted, key: string) => get(m.render(), n => n.type === 'li' && n.props['data-unit'] === key, key)
const spinesOpen = (m: Mounted) => findAll(m.render(), n => n.props['data-action'] === 'toggle-unit' && n.props['aria-expanded'] === 'true').length
const outside = (tree: unknown) => findAll(tree, hasCls('fc2-outside')).map(h => [h.node.props['aria-label'], askRows(h.node).map(n => n.props['data-id'])])
const cue = (n: HostNode) => { const at = find(n, hasCls('fc2-cue')); return at === null ? null : normText(at.node) }

describe('questions in context', () => {
  test('two questions under one closed Unit: the second opens its own choices, the first stays a compact row, the Unit stays closed; closing returns focus', () => {
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('b')])
    const m = mount()
    expect([askRows(unitLi(m, 'u1')).map(n => normText(n)), opened(m), m.focusLog, env.scrolls]).toEqual([['Ask a Why a', 'Ask b Why b'], [], [], []])
    toggleAsk(m, 'b')
    const row = askItem(m.render(), 'b')
    expect([opened(m), findAll(row, hasCls('fc2-act')).length, findAll(askItem(m.render(), 'a'), hasCls('fc2-act')).length, unitLi(m, 'u1').props['data-open'], env.navigations]).toEqual([['b'], 1, 0, 'false', []])
    expect(get(row, byAttr('data-action', 'toggle-item')).props['aria-expanded']).toBe('true')
    toggleAsk(m, 'a')
    expect(opened(m)).toEqual(['a'])
    m.focusLog.length = 0
    toggleAsk(m, 'a')
    m.render()
    expect([opened(m), m.focusLog]).toEqual([[], ['fc2-q-a']])
  })

  test('an open Unit repeats none of its questions\u2019 controls; its own other action stays', () => {
    const u = unit('u1', 'waiting', { need: { item_id: 'a', kind: 'land_change' } })
    const PUBLISH = { ...LAND('z'), kind: 'publish_change', label: 'Publish' }
    const detail = { ...ws('alpha', []), arenas: [], actions: [], framing_cards: [], audit_count: 0, units: [{ ...u, panel: null, countersign: null, actions: [LAND('a'), LAND('b'), LAND('c'), PUBLISH], fast_path: false, retry: null,
      wall_seconds: 1, anchor_epoch_ms: null, checks: [], merge_gate: null, rounds: [], stage_flow: [] }] }
    serve([ws('alpha', [u])], [ask('a'), ask('b')], { 'workstream/alpha': ok(detail) })
    const m = mount(makeStorage({ 'rail.disclosure': [{ id: 'alpha\u0000u1', open: true }] }))
    const acts = () => findAll(m.render(), hasCls('fc2-act')).map(h => h.node.props['data-kind'])
    expect(acts()).toEqual(['land_change', 'publish_change'])  // c: offered by no question
    toggleAsk(m, 'a')
    expect(acts()).toEqual(['land_change', 'land_change', 'publish_change'])
  })

  test('a question no Workstream on show holds is never lost: filtered out, on a later page, a Repository\u2019s, or unlinked', () => {
    const shown = ws('alpha', [unit('u1')], { needs: [{ item_id: 'h', kind: 'approve_harness' }] })
    serve([shown, ws('fin', [unit('f1', 'merged')], { status: 'done', status_label: 'Done' }), ws('beta', [unit('b1')])],
      [ask('a'), ask('f', { workstream: 'fin', unit_key: 'f1' }), ask('p', { workstream: 'page-two' }), ask('h', { kind: 'approve_harness', workstream: null, unit_key: null }), ask('n', { workstream: null, unit_key: null, repo: null })])
    const m = mount()
    expect(outside(m.render())).toEqual([['Workstream: WS fin', ['f']], ['Workstream: page-two', ['p']], ['Repository: acme', ['h']], ['No workstream or repository: Other questions', ['n']]])
    expect([askIds(m.render()), count(m)]).toEqual([['a', 'f', 'p', 'h', 'n'], '5 pending Next'])
    // Only the Workstream served with that need links to the one shared decision.
    expect(['alpha', 'beta'].map(id => findAll(section(m, id), byAttr('data-action', 'shared-harness')).length)).toEqual([1, 0])
    fire(find(section(m, 'alpha'), byAttr('data-action', 'shared-harness')))
    m.render()
    expect([opened(m), m.focusLog.at(-1), env.navigations]).toEqual([['h'], 'fc2-q-h', []])
    // Under All the finished Workstream is on show: its question moves into it, once.
    fire(find(m.render(), byAttr('data-value', 'all')))
    expect([outside(m.render()).map(([label]) => label), askIds(m.render()).filter(id => id === 'f').length, cue(section(m, 'fin'))]).toEqual([['Workstream: page-two', 'Repository: acme', 'No workstream or repository: Other questions'], 0, '1 pending'])
  })

  test('the Define questions, then the Design ones, sit right after the steps in every framing state', () => {
    const step = (phase: string, status: string, need: string | null) => ({ phase, label: phase, status, card_count: 1, latest: null, wall_seconds: null, started_ms: null, ended_ms: null, need: need === null ? null : { item_id: need, kind: 'reply_blocked' }, arena_count: 0 })
    const items = [ask('d', { kind: 'approve_design', unit_key: null }), ask('q', { kind: 'reply_blocked', unit_key: null, actions: [] }), ask('w', { unit_key: null })]
    for (const [define, design] of [['needs_input', 'pending'], ['pass', 'needs_input'], ['pass', 'pass']] as const) {
      serve([ws('alpha', [], { framing_steps: [step('define', define, 'q'), step('design', design, null)] })], items)
      const lists = findAll(mount().render(), n => n.type === 'ul' && hasCls('fc2-asks')(n)).map(h => [h.node.props['aria-label'], askRows({ type: 'div', props: { children: h.node } }).map(n => n.props['data-id'])])
      expect([define, design, lists]).toEqual([define, design, [['Pending: Define', ['q']], ['Pending: Design', ['d']], ['Pending: WS alpha', ['w']]]])
    }
  })
})

describe('the pending count and Next', () => {
  test('each question once in display order, then again; behind a closed Workstream and Done; no spine opens and nothing is selected first', () => {
    serve([ws('alpha', [unit('u1', 'merged'), unit('u2')]), ws('beta', [unit('b1')])], [ask('b', { workstream: 'beta', unit_key: 'b1' }), ask('done'), ask('two', { unit_key: 'u2' }), ask('repo', { workstream: null, unit_key: null })])
    const m = mount(makeStorage({ 'rail.disclosure': [{ id: 'beta', open: false }] }))
    // Folded, each fold says how many it hides.
    expect([askIds(m.render()), count(m), cue(section(m, 'beta')), cue(get(section(m, 'alpha'), byAttr('data-section', 'done'))), opened(m), m.focusLog]).toEqual([['two', 'repo'], '4 pending Next', '1 pending', '1 pending', [], []])
    const seen: unknown[] = []
    for (let i = 0; i < 5; i++) {
      next(m)
      expect([opened(m).length, m.focusLog.at(-1), env.scrolls.length]).toEqual([1, `fc2-q-${String(opened(m)[0])}`, i + 1])
      seen.push(opened(m)[0])
    }
    expect([seen, spinesOpen(m), env.navigations]).toEqual([['two', 'done', 'b', 'repo', 'two'], 0, []])
    expect([cue(section(m, 'beta')), cue(get(section(m, 'alpha'), byAttr('data-section', 'done')))]).toEqual([null, null])
  })

  test('a recorded decision leaves the count at once and is skipped, though the list still serves it; its closed row says so', async () => {
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('b'), ask('c')])
    const m = mount(makeStorage(), () => ({ ok: true }))
    next(m)
    next(m)
    expect(opened(m)).toEqual(['b'])
    fire(find(askItem(m.render(), 'b'), byAttr('data-action', 'open-confirm')))
    const field = get(askItem(m.render(), 'b'), byAttr('name', 'why'))
    ;(field.props['onChange'] as (e: unknown) => void)({ target: { value: 'Ready' } })
    fire(find(askItem(m.render(), 'b'), byAttr('data-action', 'confirm')))
    for (let i = 0; i < 5; i++) await tick()
    expect([m.posts().length, count(m), askIds(m.render())]).toEqual([1, '2 pending Next', ['a', 'b', 'c']])
    // Its detail is gone before the list knows: the open review keeps its receipt, never "handled since the list was read".
    answers['inbox/item/b//'] = { ...FAILED, error: { status: 404, body: { detail: { code: 'not_found', message: 'No such inbox item.' } } } } as QueryResult
    m.render()
    const review = askItem(m.render(), 'b')
    expect([find(review, byAttr('data-state', 'closed')), normText(get(review, hasCls('fc2-receipt')))]).toEqual([null, expect.stringMatching(/^Recorded; refreshing/)])
    next(m)
    // `c` was never visited: it comes before `a` again.
    expect(opened(m)).toEqual(['c'])
    expect([normText(askItem(m.render(), 'b')), find(askItem(m.render(), 'b'), byAttr('data-glyph', 'dia'))]).toEqual([expect.stringContaining('Recorded'), null])
    next(m)
    expect(opened(m)).toEqual(['a'])
    // A fresh list without it: gone, nothing else moves.
    m.focusLog.length = 0
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('c')])
    expect([askIds(m.render()), opened(m), count(m), m.focusLog]).toEqual([['a', 'c'], ['a'], '2 pending Next', []])
  })

  test('nothing pending: no count and no Next; quiet lanes never count', () => {
    serve([ws('alpha', [unit('u1')])], [ask('h', { needs_you: false, lane: 'handled' }), ask('m', { needs_you: false, lane: 'maintenance' })])
    expect(count(mount())).toBeNull()
  })
})

describe('only a deliberate press moves anything', () => {
  test('arrivals, reorders, status changes, a failed refresh and a late list never open, focus or scroll; an open review keeps its typed text', () => {
    const U = [ws('alpha', [unit('u1')])]
    serve(U, [ask('a'), ask('b')])
    const m = mount()
    toggleAsk(m, 'b')
    fire(find(askItem(m.render(), 'b'), byAttr('data-action', 'open-confirm')))
    const typed = () => get(askItem(m.render(), 'b'), byAttr('name', 'why')).props
    ;(typed()['onChange'] as (e: unknown) => void)({ target: { value: 'My reason' } })
    m.render()
    m.focusLog.length = 0
    env.scrolls.length = 0
    const steps: [string, () => void][] = [
      ['an arrival above', () => { serve(U, [ask('new'), ask('a'), ask('b')]) }],
      ['a reorder', () => { serve(U, [ask('b'), ask('new'), ask('a')]) }],
      ['a failing Unit', () => { serve([ws('alpha', [unit('u1', 'attention', { spine: ['pass', 'fail', 'pending', 'pending'] })], { status: 'attention' })], [ask('a'), ask('b')]) }],
      ['a finished Workstream', () => { serve([ws('alpha', [unit('u1')], { status: 'done' })], [ask('a'), ask('b')]) }],
      ['a failed refresh', () => { serve({ ...ok(LIST(U)), isError: true }, { ...ok(BOX([ask('a'), ask('b')])), isError: true }) }],
      ['an earlier Workstream', () => { serve([ws('zero', [unit('z1')]), ...U], [ask('z', { workstream: 'zero', unit_key: 'z1' }), ask('a'), ask('b')]) }],
    ]
    for (const [what, change] of steps) {
      change()
      m.render()
      m.render()
      expect([what, opened(m), typed()['value'], spinesOpen(m), m.focusLog, env.scrolls]).toEqual([what, ['b'], 'My reason', 0, [], []])
    }
    // Removed: no other question is opened, focused or scrolled to for it; asked again later, it is a new, closed one.
    serve(U, [ask('a')])
    m.render()
    expect([opened(m), m.focusLog, env.scrolls]).toEqual([[], [], []])
    serve(U, [ask('a'), ask('b')])
    m.render()
    expect(opened(m)).toEqual([])
  })

  test('a list that arrives after its questions: an open review stays in its labelled group; the closed ones join their Units', () => {
    serve(LOADING, [ask('a'), ask('b')])
    const m = mount()
    expect(outside(m.render())).toEqual([['Workstream: alpha', ['a', 'b']]])
    toggleAsk(m, 'b')
    m.focusLog.length = 0
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('b')])
    m.render()
    expect([askRows(unitLi(m, 'u1')).map(n => n.props['data-id']), outside(m.render()), opened(m), m.focusLog]).toEqual([['a'], [['Workstream: WS alpha', ['b']]], ['b'], []])
    toggleAsk(m, 'b')
    m.render()
    expect([askRows(unitLi(m, 'u1')).map(n => n.props['data-id']), outside(m.render()), m.focusLog]).toEqual([['a', 'b'], [], ['fc2-q-b']])
  })

  test('each scope keeps its own open review and place; switching opens, focuses and visits nothing of the other', () => {
    const far = ask('far', { workstream: 'other', unit_key: 'o1', in_session: false })
    serve([ws('alpha', [unit('u1')])], [ask('a')], { [`workstreams/global/focus/${S}`]: ok(LIST([ws('alpha', [unit('u1')], { in_session: true }), ws('other', [unit('o1')], { in_session: false })], { scope: 'global' })),
      [`inbox/global/focus/${S}`]: ok(BOX([ask('a', { in_session: true }), far, ask('repo', { workstream: null, unit_key: null, in_session: false })], { scope: 'global' })) })
    const m = mount()
    next(m)
    m.focusLog.length = 0
    env.scrolls.length = 0
    fire(find(m.render(), byAttr('data-value', 'global')))
    m.render()
    expect([askIds(m.render()), count(m), opened(m), m.focusLog, env.scrolls]).toEqual([['a', 'far', 'repo'], '3 pending Next', [], [], []])
    next(m)
    next(m)
    expect(opened(m)).toEqual(['far'])
    m.focusLog.length = 0
    fire(find(m.render(), byAttr('data-value', 'session')))
    m.render()
    expect([opened(m), count(m), m.focusLog]).toEqual([['a'], '1 pending Next', []])
  })

  test('another connection or profile starts with its own: nothing open or visited there, and the first keeps its place', () => {
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('b')])
    let profile = 'one'
    const heard = new Set<() => void>()
    const restore = patchHost({ state: { focusedStoredSessionId: { get: () => S, subscribe: () => () => undefined }, gatewayProfile: { get: () => profile, subscribe: (l: () => void) => { heard.add(l); return () => { heard.delete(l) } } } } })
    try {
      const m = mount()
      const to = (name: string) => { profile = name; for (const l of [...heard]) l(); m.render() }
      next(m)
      next(m)
      expect(opened(m)).toEqual(['b'])
      m.focusLog.length = 0
      env.scrolls.length = 0
      to('two')
      expect([opened(m), m.focusLog, env.scrolls]).toEqual([[], [], []])
      next(m)
      expect(opened(m)).toEqual(['a'])
      to('one')
      expect(opened(m)).toEqual(['b'])
    } finally { restore() }
  })

  test('a rebuilt sidebar keeps the open review without taking focus; nothing about it is stored', () => {
    serve([ws('alpha', [unit('u1')])], [ask('a'), ask('b')])
    const storage = makeStorage({ 'rail.items': ['a'] })
    const [one, two] = mountAreas(['pane', 'pane'], { focused: S, storage }) as [Mounted, Mounted]
    // An older version stored several opened items: none of them opens a question.
    expect(opened(one)).toEqual([])
    toggleAsk(one, 'b')
    one.unmount()
    expect([opened(two), two.focusLog, env.scrolls, storage.data['rail.items']]).toEqual([['b'], [], [], ['a']])
  })
})

describe('reads that did not answer', () => {
  const state = (n: unknown) => findAll(n, h => h.type === 'div' && typeof h.props['data-state'] === 'string').map(h => h.node.props['data-state'])

  test('each part says its own trouble; the other part and every known question stay', () => {
    const U = [ws('alpha', [unit('u1')])]
    // The questions failed: said, never "none"; the Workstreams show.
    serve(U, FAILED)
    let m = mount()
    expect([normText(get(m.render(), byAttr('role', 'alert'))), askIds(m.render()), count(m), find(m.render(), byAttr('data-ws', 'alpha')) !== null]).toEqual([expect.stringContaining('kanban.db is unreadable.'), [], null, true])
    // The Workstreams failed: every question in its labelled group, usable, beside the read problem.
    serve(FAILED, [ask('a')])
    m = mount()
    expect([normText(get(m.render(), byAttr('role', 'alert'))), outside(m.render()), count(m)]).toEqual([expect.stringContaining('kanban.db is unreadable.'), [['Workstream: alpha', ['a']]], '1 pending Next'])
    // Both waiting, then both failed: one state for the whole sidebar.
    for (const [read, want] of [[LOADING, 'loading'], [FAILED, 'error']] as const) {
      serve(read, read)
      const tree = mount().render()
      expect([want, state(tree).includes(want), find(tree, hasCls('fc2-rail-list'))]).toEqual([want, true, null])
    }
    // A refresh that failed keeps the questions it had, under the warning.
    serve(U, { ...ok(BOX([ask('a')])), isError: true })
    m = mount()
    expect([askIds(m.render()), normText(get(m.render(), hasCls('fc2-note')))]).toEqual([['a'], 'Live updates paused · retrying'])
    // Truly empty.
    serve([], [])
    const empty = mount().render()
    expect([find(empty, byAttr('data-note', 'idle')) !== null, find(empty, byAttr('role', 'alert')), find(empty, hasCls('fc2-note'))]).toEqual([true, null, null])
  })
})

const press = (m: Mounted, id: string, action: string) => fire(find(askItem(m.render(), id), byAttr('data-action', action)))
const type = (m: Mounted, id: string, value: string, by: [string, string] = ['name', 'why']) => {
  ;(get(askItem(m.render(), id), byAttr(...by)).props['onChange'] as (e: unknown) => void)({ target: { value } })
  m.render()
}
const typedIn = (m: Mounted, id: string, by: [string, string] = ['name', 'why']) => find(askItem(m.render(), id), byAttr(...by))?.node.props['value'] ?? null
const statuses = (m: Mounted, id: string) => findAll(askItem(m.render(), id), n => n.props['role'] === 'status' && n.props['data-part'] !== 'notice').map(h => normText(h.node))

describe('a closed question still says what became of its decision', () => {
  const started = async (answer: Promise<unknown>) => {
    serve([ws('alpha', [unit('u1'), unit('u2')])], [ask('a'), ask('b', { unit_key: 'u2' })])
    const storage = makeStorage()
    const [m, other] = mountAreas(['pane', 'pane'], { focused: S, storage, rest: () => answer }) as [Mounted, Mounted]
    toggleAsk(m, 'a')
    press(m, 'a', 'open-confirm')
    type(m, 'a', 'Ready')
    press(m, 'a', 'confirm')
    await tick()
    return { m, other }
  }

  test('Sending\u2026 stays beside the closed row, politely, while its one request is outstanding: another review, a close, a rebuilt sidebar', async () => {
    const answer = deferred<unknown>()
    const { m, other } = await started(answer.promise)
    expect(statuses(m, 'a')).toEqual(['Sending\u2026'])
    toggleAsk(m, 'b')
    const closed = () => [statuses(m, 'a'), findAll(askItem(m.render(), 'a'), hasCls('fc2-act')).length, m.posts().length]
    expect([opened(m), ...closed()]).toEqual([['b'], ['Sending\u2026'], 0, 1])
    // The other question is unaffected: it says nothing of this one, and its form opens.
    press(m, 'b', 'open-confirm')
    expect([statuses(m, 'b'), typedIn(m, 'b')]).toEqual([[], ''])
    toggleAsk(m, 'a')
    expect(statuses(m, 'a')).toEqual(['Sending\u2026'])
    toggleAsk(m, 'a')
    expect([opened(m), ...closed()]).toEqual([[], ['Sending\u2026'], 0, 1])
    m.unmount()
    expect(statuses(other, 'a')).toEqual(['Sending\u2026'])
    answer.resolve({ ok: true })
    for (let i = 0; i < 5; i++) await tick()
    // The same region says what became of it.
    expect([statuses(other, 'a'), other.posts().length]).toEqual([[expect.stringMatching(/^Recorded; refreshing/)], 1])
  })

  test('a post that fails after its review closed says why on the closed row, which still asks', async () => {
    const answer = deferred<unknown>()
    const { m } = await started(answer.promise)
    toggleAsk(m, 'a')
    answer.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } })
    for (let i = 0; i < 5; i++) await tick()
    expect([normText(get(askItem(m.render(), 'a'), byAttr('role', 'alert'))), statuses(m, 'a'), count(m)]).toEqual([expect.stringContaining('kanban.db is unreadable.'), [], '2 pending Next'])
  })

  test('an answer sent to a worker, its review closed: Sending\u2026, then why it failed, or the question leaves', async () => {
    const send = { kind: 'decide', label: 'One', consequence_label: 'Posts it.', enabled: true, disabled_reason: null, endpoint: '/v2/decide', method: 'POST',
      pins: { stream: 'alpha', question: 'e_123456789abc', option: 'one', digest: 'c'.repeat(64) }, inputs: [], confirmation: 'confirm', accepts_idempotency_key: false }
    const intervention = { type: 'decision', provenance: 'structured', unavailable_reason: null, headline: 'Which one?', why: null, goal: null, answer: null, who_can_act: 'The owner.', condition: null, parked: null, replies_since: 0,
      message_clipped: false, responses: [], recommendation: null, request_key: 'k', options: [{ id: 'one', label: 'One', consequence: 'c', recommended: false }] }
    for (const fails of [true, false]) {
      const question = ask('w', { kind: 'reply_blocked', actions: [send], intervention })
      serve([ws('alpha', [unit('u1')])], [question, ask('b')], { question: ok(question) })
      const answer = deferred<unknown>()
      const m = mount(makeStorage(), () => answer.promise)
      toggleAsk(m, 'w')
      press(m, 'w', 'open-confirm')
      press(m, 'w', 'confirm')
      toggleAsk(m, 'w')
      expect([opened(m), statuses(m, 'w'), m.posts().length]).toEqual([[], ['Sending\u2026'], 1])
      if (fails) answer.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } })
      else answer.resolve({ ok: true, decision_id: 'e_aa1234567890' })
      for (let i = 0; i < 5; i++) await tick()
      if (!fails) {
        expect([count(m), statuses(m, 'w')]).toEqual(['1 pending Next', [expect.stringContaining('refreshing')]])
        serve([ws('alpha', [unit('u1')])], [ask('b')])
      }
      expect([askIds(m.render()), count(m)]).toEqual(fails ? [['w', 'b'], '2 pending Next'] : [['b'], '1 pending Next'])
      if (fails) expect(normText(get(askItem(m.render(), 'w'), byAttr('role', 'alert')))).toContain('kanban.db is unreadable.')
    }
  })
})

describe('a refresh that would move an open review', () => {
  const step = (phase: string, status: string) => ({ phase, label: phase, status, card_count: 1, latest: null, wall_seconds: null, started_ms: null, ended_ms: null, need: null, arena_count: 0 })
  const planned = (design: string) => ws('alpha', [], { framing_steps: [step('define', 'pass'), step('design', design)] })
  const plan = ask('p', { kind: 'plan_decision', unit_key: null })
  /** `a`'s form open with a typed reason, in `list`; nothing has moved the focus since. */
  const typing = (list: Rec[], item = ask('a')) => {
    serve(list, [item])
    const m = mount()
    toggleAsk(m, String(item.id))
    press(m, String(item.id), 'open-confirm')
    type(m, String(item.id), 'Split it')
    m.focusLog.length = 0
    env.scrolls.length = 0
    return m
  }
  const kept = (m: Mounted, id: string) => { const now = [opened(m), typedIn(m, id)]; m.render(); return [...now, m.focusLog, env.scrolls] }

  for (const [from, to] of [['running', 'pass'], ['awaiting', 'pass'], ['pending', 'skipped'], ['pass', 'running'], ['running', 'awaiting']] as const) {
    test(`Design ${from} \u2192 ${to} keeps the Plan form and its text`, () => {
      const m = typing([planned(from)], plan)
      const before = m.renderCounts.get('ConfirmAction') ?? 0
      serve([planned(to)], [plan])
      expect(kept(m, 'p')).toEqual([['p'], 'Split it', [], []])
      expect(m.renderCounts.get('ConfirmAction')).toBeGreaterThan(before)
    })
  }

  test('its Workstream leaves the served page, then comes back: the form and its text go along, in its labelled group', () => {
    const newer = ws('newer', [unit('n1')])
    const m = typing([ws('alpha', [unit('u1')])])
    serve([newer, ws('alpha', [unit('u1')])], [ask('a')])
    expect([kept(m, 'a'), outside(m.render())]).toEqual([[['a'], 'Split it', [], []], []])
    serve([newer], [ask('a')])
    expect([kept(m, 'a'), outside(m.render())]).toEqual([[['a'], 'Split it', [], []], [['Workstream: alpha', ['a']]]])
    serve([ws('alpha', [unit('u1')])], [ask('a')])
    expect([kept(m, 'a'), outside(m.render())]).toEqual([[['a'], 'Split it', [], []], []])
  })

  test('its Unit leaves the list, or finishes: the text stays; once closed, the question is shown inside Done', async () => {
    const m = typing([ws('alpha', [unit('u1'), unit('u2')])])
    serve([ws('alpha', [unit('u2')])], [ask('a')])
    expect(kept(m, 'a')).toEqual([['a'], 'Split it', [], []])
    serve([ws('alpha', [unit('u1', 'merged'), unit('u2')])], [ask('a')])
    expect([kept(m, 'a'), find(m.render(), byAttr('data-section', 'done'))]).toEqual([[['a'], 'Split it', [], []], null])
    toggleAsk(m, 'a')
    m.render()
    expect([askIds(get(m.render(), byAttr('data-section', 'done'))), m.focusLog]).toEqual([['a'], ['fc2-q-a']])
  })

  test('a typed SHA goes along; closing the review forgets it but keeps the reason; other terms forget both', () => {
    const SIGN = (summary: string) => ({ ...LAND('a'), kind: 'countersign', label: 'Countersign', consequence_label: summary, confirmation: 'hold_or_sha', accepts_idempotency_key: true, endpoint: '/countersign',
      pins: { repo: 'acme', change_id: 7, expected_head_sha: 'abcdef0'.padEnd(40, '1'), verify_card_ids: ['t_1'], workstream: 'alpha' } })
    const sign = (summary = 'One failed.') => ask('a', { actions: [SIGN(summary)] })
    const SHA: [string, string] = ['data-action', 'sha']
    const m = typing([ws('alpha', [unit('u1')])], sign())
    press(m, 'a', 'type-sha')
    type(m, 'a', 'abcd', SHA)
    serve([], [sign()])
    expect([kept(m, 'a'), typedIn(m, 'a', SHA)]).toEqual([[['a'], 'Split it', [], []], 'abcd'])
    toggleAsk(m, 'a')
    m.render()
    toggleAsk(m, 'a')
    expect(typedIn(m, 'a')).toBeNull()
    press(m, 'a', 'open-confirm')
    press(m, 'a', 'type-sha')
    expect([typedIn(m, 'a'), typedIn(m, 'a', SHA)]).toEqual(['Split it', ''])
    for (const summary of ['Two failed.', 'One failed.']) {
      serve([], [sign(summary)])
      m.render()
      expect([summary, typedIn(m, 'a')]).toEqual([summary, null])
    }
    press(m, 'a', 'open-confirm')
    expect(typedIn(m, 'a')).toBe('')
  })
})

describe('closing a review', () => {
  for (const open of [true, false]) {
    test(`in a Workstream stored ${open ? 'open' : 'folded'} that arrived late: its question shows and takes the focus; a later fold keeps its own`, async () => {
      serve(LOADING, [ask('q')])
      const m = mount(makeStorage({ 'rail.disclosure': [{ id: 'alpha', open }] }))
      toggleAsk(m, 'q')
      serve([ws('alpha', [unit('u1')])], [ask('q')])
      m.render()
      m.focusLog.length = 0
      toggleAsk(m, 'q')
      m.render()
      expect([askIds(m.render()), m.focusLog]).toEqual([['q'], ['fc2-q-q']])
      for (let i = 0; i < 2; i++) fire(find(section(m, 'alpha'), byAttr('data-action', 'toggle-ws')))
      m.render()
      await tick()
      expect([askIds(m.render()), m.focusLog]).toEqual([['q'], ['fc2-q-q']])
    })
  }

  test('a focus request no row took is dropped: unfolding later moves nothing', async () => {
    serve([ws('alpha', [unit('u1')])], [ask('q')])
    const m = mount()
    toggleAsk(m, 'q')
    m.render()
    m.focusLog.length = 0
    env.scrolls.length = 0
    // Closed and folded before either is drawn.
    const fold = find(section(m, 'alpha'), byAttr('data-action', 'toggle-ws'))
    toggleAsk(m, 'q')
    fire(fold)
    expect(askIds(m.render())).toEqual([])
    await tick()
    fire(find(section(m, 'alpha'), byAttr('data-action', 'toggle-ws')))
    m.render()
    expect([askIds(m.render()), m.focusLog, env.scrolls]).toEqual([['q'], [], []])
  })
})

test('Next goes on from where a decided question stood, once a fresh list no longer holds it', async () => {
  const U = [ws('alpha', [unit('u1')])]
  serve(U, ['a', 'b', 'c', 'd'].map(id => ask(id)))
  const m = mount(makeStorage(), () => ({ ok: true }))
  toggleAsk(m, 'c')
  press(m, 'c', 'open-confirm')
  type(m, 'c', 'Ready')
  press(m, 'c', 'confirm')
  for (let i = 0; i < 5; i++) await tick()
  m.render()
  serve(U, ['a', 'b', 'd'].map(id => ask(id)))
  m.render()
  m.render()
  expect([1, 2, 3].map(() => { next(m); return opened(m)[0] })).toEqual(['d', 'a', 'b'])
})

const SHA_FIELD: [string, string] = ['data-action', 'sha']
const SIGN_PINS = { countersign: { verify_card_ids: ['t_1'] }, countersign_specialists: { specialist_reviewer_ids: ['security'], policy_revision: 'v1' } } as const
const signing = (kind: keyof typeof SIGN_PINS) => ask('a', { actions: [{ ...LAND('a'), kind, label: 'Countersign', confirmation: 'hold_or_sha', accepts_idempotency_key: true, endpoint: '/countersign',
  pins: { repo: 'acme', change_id: 7, expected_head_sha: 'abcdef0'.padEnd(40, '1'), workstream: 'alpha', ...SIGN_PINS[kind] } }] })
const REFUSALS: Readonly<Record<string, unknown>> = { ...Object.fromEntries([403, 409, 422, 503].map(status => [String(status), { status, body: { detail: { code: 'refused', message: 'Not now.' } } }])), network: new TypeError('offline') }
const settle = async (m: Mounted) => { for (let i = 0; i < 5; i++) await tick(); m.render() }
const HERE = [ws('alpha', [unit('u1')])]
/** `a`'s form, opened (with its review) as the owner would. */
const openForm = (m: Mounted) => {
  if (!opened(m).includes('a')) toggleAsk(m, 'a')
  press(m, 'a', 'open-confirm')
}

describe('a typed SHA is spent as it is sent', () => {
  for (const kind of ['countersign', 'countersign_specialists'] as const) for (const refusal of ['503', 'network']) for (const moved of [false, true]) {
    test(`${kind}, then ${refusal}${moved ? ', its Workstream gone from the page meanwhile' : ''}: the reason stays, the SHA is asked for again`, async () => {
      const answer = deferred<unknown>()
      serve(HERE, [signing(kind)])
      const m = mount(makeStorage(), () => answer.promise)
      openForm(m)
      type(m, 'a', 'Checked by hand')
      press(m, 'a', 'type-sha')
      type(m, 'a', 'abcdef0', SHA_FIELD)
      // Not sent yet, a move keeps it.
      serve([], [signing(kind)])
      m.render()
      serve(HERE, [signing(kind)])
      m.render()
      expect(typedIn(m, 'a', SHA_FIELD)).toBe('abcdef0')
      press(m, 'a', 'confirm-sha')
      if (moved) serve([], [signing(kind)])  // before the press is even drawn
      await settle(m)
      answer.reject(REFUSALS[refusal])
      await settle(m)
      expect([outside(m.render()).length, typedIn(m, 'a'), typedIn(m, 'a', SHA_FIELD), m.posts().length]).toEqual([moved ? 1 : 0, 'Checked by hand', '', 1])
      press(m, 'a', 'confirm-sha')
      await settle(m)
      expect(m.posts().length).toBe(1)
      type(m, 'a', 'abcdef0', SHA_FIELD)
      press(m, 'a', 'confirm-sha')
      await settle(m)
      const keys = m.posts().map(p => (p.opts?.body as Rec | undefined)?.['idempotency_key'])
      expect([keys.length, new Set(keys).size]).toEqual([2, 1])
    })
  }
})

describe('typed text stays with its exact terms', () => {
  const PLAN = ask('a', { kind: 'plan_decision', unit_key: null, actions: [{ ...LAND('a'), kind: 'decide', label: 'Request changes', endpoint: '/v2/decide',
    pins: { stream: 'alpha', question: 'e_bb1234567890', digest: 'a'.repeat(64), option: 'change_plan' }, inputs: LAND('a').inputs.map(i => ({ ...i, name: 'note', label: 'Note' })) }] })
  const b = ask('b')
  const LEAVE: Readonly<Record<string, (m: Mounted) => void>> = { 'another question opened': m => toggleAsk(m, 'b'), 'Next pressed': next }
  /** `item`'s reason typed; with `answer`, sent too. */
  const typed = async (item: Rec, answer?: Promise<unknown>) => {
    serve(HERE, [item, b])
    const m = mount(makeStorage(), () => answer)
    openForm(m)
    type(m, 'a', 'My long reason', ['name', item === PLAN ? 'note' : 'why'])
    if (answer === undefined) return m
    if (find(askItem(m.render(), 'a'), byAttr('data-action', 'type-sha')) === null) press(m, 'a', 'confirm')
    else {
      press(m, 'a', 'type-sha')
      type(m, 'a', 'abcdef0', SHA_FIELD)
      press(m, 'a', 'confirm-sha')
    }
    await tick()
    return m
  }

  for (const [name, item] of [['Land', ask('a')], ['Plan', PLAN], ['Countersign', signing('countersign')]] as const) for (const [how, leave] of Object.entries(LEAVE)) {
    test(`${name}: sent, then ${how}; every refusal leaves the reason to retry`, async () => {
      for (const [refusal, error] of Object.entries(REFUSALS)) {
        const answer = deferred<unknown>()
        const m = await typed(item, answer.promise)
        leave(m)
        expect(opened(m)).toEqual(['b'])
        answer.reject(error)
        await settle(m)
        openForm(m)
        expect([refusal, typedIn(m, 'a', ['name', item === PLAN ? 'note' : 'why']), m.posts().length]).toEqual([refusal, 'My long reason', 1])
        m.unmount()
      }
    })
  }

  test('unsent, it outlives another question, a closed review and a folded Workstream', async () => {
    const m = await typed(ask('a'))
    const fold = () => { fire(find(section(m, 'alpha'), byAttr('data-action', 'toggle-ws'))); m.render() }
    for (const away of [() => toggleAsk(m, 'b'), () => toggleAsk(m, 'a'), () => { fold(); fold() }]) {
      away()
      m.render()
      openForm(m)
      expect(typedIn(m, 'a')).toBe('My long reason')
    }
  })

  const LANDS = (o: Rec) => ask('a', { actions: [{ ...LAND('a'), ...o }] })
  for (const [what, between] of [['another target', LANDS({ pins: { change_id: 'z' } })], ['another consequence', LANDS({ consequence_label: 'Queues it.' })], ['disabled', LANDS({ enabled: false, disabled_reason: 'Checks run.' })], ['no longer asked', null]] as const) {
    test(`${what} while closed: it starts empty, and still does once the first terms are back`, async () => {
      const m = await typed(ask('a'))
      toggleAsk(m, 'b')
      serve(HERE, between === null ? [b] : [between, b])
      m.render()
      if (what.startsWith('another')) {
        openForm(m)
        expect(typedIn(m, 'a')).toBe('')
        toggleAsk(m, 'b')
      }
      serve(HERE, [ask('a'), b])
      m.render()
      openForm(m)
      expect(typedIn(m, 'a')).toBe('')
    })
  }

  test('recorded, it is gone: an action offered again under the same terms starts empty, also where a refresh moved it', async () => {
    for (const moved of [false, true]) {
      const answer = deferred<unknown>()
      const m = await typed(LANDS({ kind: 'add_evidence' }), answer.promise)
      if (moved) serve([], [LANDS({ kind: 'add_evidence' }), b])
      else toggleAsk(m, 'b')
      m.render()
      answer.resolve({ ok: true })
      await settle(m)
      openForm(m)
      expect([moved, typedIn(m, 'a'), m.posts().length]).toEqual([moved, '', 1])
      m.unmount()
    }
  })
})

describe('a large scope', () => {
  const many = <T,>(n: number, make: (i: number) => T) => Array.from({ length: n }, (_, i) => make(i))
  const SHAPES: Readonly<Record<string, (n: number) => [Rec[], (i: number) => Rec]>> = {
    'one Workstream, a question per Unit': n => [[ws('w', many(n, i => unit(`u${i}`)))], i => ({ workstream: 'w', unit_key: `u${i}` })],
    'a question per Workstream': n => [many(n, i => ws(`w${i}`, [unit('u')])), i => ({ workstream: `w${i}`, unit_key: 'u' })],
    'every Workstream on another page': () => [[], i => ({ workstream: `w${i}`, unit_key: 'u' })],
  }
  for (const [shape, of] of Object.entries(SHAPES)) {
    test(`${shape}: a render reads each question's place a constant number of times, and places each once`, () => {
      for (const n of [100, 200, 400]) {
        const [list, at] = of(n)
        let reads = 0
        const items = many(n, i => {
          const { workstream, ...o } = at(i)
          return Object.defineProperty(ask(`a${i}`, { actions: [], ...o }), 'workstream', { enumerable: true, get: () => { reads++; return workstream } })
        })
        serve(list, items)
        const m = mount()
        m.render()
        reads = 0
        const tree = m.render()
        const steady = reads
        expect([n, steady > 0, steady <= 12 * n]).toEqual([n, true, true])
        expect(askIds(tree)).toEqual(items.map(i => String(i['id'])))
        m.unmount()
      }
    })
  }
})
