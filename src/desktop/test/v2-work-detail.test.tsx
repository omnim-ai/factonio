// The Work tab's detail with a served `work_view`: decisions first, then Units by served key and order, then Define and
// Design; one Unit alone and the way back; what each read's state shows; and the work of the shared identity sets.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { atLocation, byAttr, env, find, findAll, fire, get, hasCls, mountArea, normText, tick } from './harness'

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const NOW = Date.now()
const HOUR = 3_600_000
const WS = 'signal-orchard'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const failed = (status: number, data?: unknown): QueryResult =>
  ({ data, isLoading: false, isError: true, error: { status, body: { detail: { code: 'store_unavailable', message: 'The store is unreadable.' } } } })
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_repos', 'v2_work_active', 'v2_workstreams']
const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [], phases: [], stages: [],
  workstream_statuses: [{ code: 'waiting', label: 'Waiting' }, { code: 'done', label: 'Done' }] }

const action = (kind: string, label: string, pins: Rec) => ({ kind, label, consequence_label: `${label}.`, enabled: true, disabled_reason: null,
  endpoint: '/publish-change', method: 'POST', pins, inputs: [], confirmation: 'none', accepts_idempotency_key: false })
const item = (id: string, unit: string | null, over: Rec = {}) => ({
  id, kind: 'publish_change', needs_you: true, lane: 'needs_you', lane_reason: null, title: `Title of ${id}`, sentence: `Sentence of ${id}`, context: null, reason: null, workstream: WS,
  unit_key: unit, repo: 'orchard', card_id: `t_${id}`, created_ms: NOW - HOUR, deep_link: '', in_session: null, actions: [action('publish_change', `Publish ${id}`, { change_id: id })], ...over,
})
type Item = ReturnType<typeof item>
const A = item('a', 'pr:1')
const B = item('b', 'pr:2')
const Q = item('q', null)

const STAGES = [['build', 'Build'], ['mechanical_verification', 'Mechanical Verification'], ['ai_verification', 'AI Verification'], ['merge_gate', 'Merge Gate']] as const
const unit = (key: string, title: string, activity: string, over: Rec = {}) => ({
  key, title, state: activity === 'merged' ? 'merged' : 'human', spine: ['pass', 'pass', 'pass', 'pending'], badge: 'Verified', tone: 'info', activity, change: null, featured_stage: 'ai_verification',
  status_line: `Line of ${key}`, stage_flow: STAGES.map(([stage, label]) => ({ stage, label, status: 'pass', started_ms: null, ended_ms: null })), checks: [], merge_gate: null, rounds: [], panel: null,
  countersign: null, actions: [], active_seconds: 60, wall_seconds: 0, anchor_epoch_ms: null, live_anchors_ms: [], need: null, queue_reason: null, ...over,
})
const node = (number: number, title: string, key: string | null, on: number[] = []) => ({ number, title, unit_key: key, depends_on: on })
const TWIN = 'Label the rows'
const UNITS = [unit('pr:1', TWIN, 'needs_you'), unit('pr:2', TWIN, 'needs_you'), unit('pr:3', 'Repair', 'running'), unit('pr:4', 'Old one', 'merged')]
const PLAN = { nodes: [node(1, 'Old one', 'pr:4'), node(2, TWIN, 'pr:1', [1]), node(3, TWIN, 'pr:2', [1]), node(4, TWIN, null, [2])], outside_unit_keys: ['pr:3'] }
const entry = (key: string, items: Item[] = [], reason: string | null = null) => ({ key, status_label: `Line of ${key}`, blocked_reason: reason, item_ids: items.map(i => i.id) })
const VIEW = { open: [entry('pr:2', [B]), entry('pr:1', [A], 'Waits for your answer.'), entry('pr:3')], planned: [{ number: 4, slug: 'label-again', title: TWIN }], done: [entry('pr:4')], item_ids: [Q.id], uncertain: null as string | null }
const detailOf = (over: Rec = {}) => ({
  workstream: WS, title: 'Signal Orchard', repo: 'synthetic/orchard', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn', framing: { define: 'done', design: 'skipped' }, planned_units: 4,
  done_units: 1, running_count: 1, needs_you_count: 3, latest_activity_ms: NOW - HOUR, created_ms: NOW - 3 * HOUR, version: 'v', units: UNITS, dependency_plan: PLAN, arenas: [], actions: [] as unknown[], paused: false, work_view: VIEW, ...over,
})
const inboxOf = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items })
const rowOf = (ws: string, items: Item[] = []) => ({
  id: ws, workstream: ws, title: ws, repo: 'synthetic/orchard', status: 'needs_you', status_label: 'Needs you', summary: 'Build', created_ms: NOW, latest_activity_ms: NOW, progress: null, paused: false, uncertain: null,
  decision_count: items.length, items: items.map(i => ({ id: i.id, unit_key: i.unit_key, lane: i.lane, label: 'Decision' })),
})
const indexOf = (needs: unknown[], rest: unknown[] = []) => ({
  groups: ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'].map(kind => { const rows = kind === 'needs_you' ? needs : kind === 'in_progress' ? rest : []; return { kind, count: rows.length, rows } }),
  active_count: needs.length + rest.length, all_count: 9, decision_count: 3, outside: { count: 0, rows: [], decision_count: 0 }, partial: false,
})

type Answer = QueryResult | ((o: Opts) => QueryResult)
function serve(over: Record<string, Answer> = {}) {
  const answers: Record<string, Answer> = {
    status: ok({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }), taxonomy: ok(TAXONOMY),
    repos: ok({ defaults: {}, repos: [{ slug: 'orchard', repo: 'synthetic/orchard' }] }), inbox: ok(inboxOf([A, B, Q])), work: ok(indexOf([rowOf(WS, [A, B, Q])])), workstream: ok(detailOf()),
    workstreams: ok({ scope: 'global', workstreams: [], next_cursor: null, has_more: false, total_count: 0, counts: {} }), ...over,
  }
  env.queryData = { v2: (o: Opts) => { const a = answers[String(o.queryKey[2])]; return a === undefined ? LOADING : typeof a === 'function' ? a(o) : a } }
}

const WORK = '#/factonio?tab=work'
const HERE = `${WORK}&ws=${WS}`
const inUnit = (key: string, more = '') => `${HERE}&unit=${encodeURIComponent(key)}${more}`
const at = (m: Mounted, hash = HERE): unknown => atLocation(hash, () => { m.render(); return m.render() })
const detail = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-detail'), 'detail')
const show = (hash = HERE): HostNode => detail(at(mountArea('page'), hash))
const press = (tree: unknown, name: string) => { fire(find(tree, byAttr('data-action', name))) }
const section = (tree: unknown, name: string) => find(tree, byAttr('data-section', name))?.node ?? null
const all = (tree: unknown, attr: string) => findAll(tree, n => n.props[attr] !== undefined).map(h => h.node.props[attr])
const cards = (tree: unknown) => findAll(tree, hasCls('fc2-work-item')).map(h => h.node.props['data-id'])
const heading = (tree: unknown) => { const h = find(tree, byAttr('id', 'fc2-asked-h')); return h === null ? null : normText(h.node) }
const said = (tree: unknown, part: string) => { const h = find(tree, byAttr('data-part', part)); return h === null ? null : normText(h.node) }
const toggle = (tree: unknown, name: string) => { fire(find(section(tree, name), hasCls('fc2-disc-btn'))) }
const CALM = 'Nothing needed from you'

beforeEach(() => { env.navigations.length = 0; env.notifications.length = 0 })
afterEach(() => { env.queryData = {} })

describe('Work detail: a Workstream', () => {
  test('decisions, then the served Units by key and order, then Define and Design; a planned entry opens nothing', () => {
    serve()
    const m = mountArea('page')
    let tree = detail(at(m))
    expect(all(tree, 'data-section').filter(s => ['decisions-needed', 'units', 'before-build'].includes(String(s)))).toEqual(['decisions-needed', 'units', 'before-build'])
    expect([heading(tree), cards(tree)]).toEqual(['3 decisions need you', ['a', 'b', 'q']])
    const units = section(tree, 'units') as HostNode
    expect(findAll(units, n => hasCls('fc2-wunit')(n)).map(h => h.node.props['data-unit'] ?? `planned ${String(h.node.props['data-planned'])}`)).toEqual(['pr:2', 'pr:1', 'pr:3', 'planned label-again'])
    const text = (attr: string, value: string) => normText(get(units, byAttr(attr, value)))
    expect(text('data-unit', 'pr:1')).toBe('Label the rows Line of pr:1 \u00b7 Unit 2 Waits for your answer. Depends on 1')
    expect(text('data-unit', 'pr:3')).toBe('Repair Line of pr:3 \u00b7 Outside the plan')
    expect(text('data-planned', 'label-again')).toBe('Label the rows Planned, not started \u00b7 Unit 4 Depends on 2')
    expect(find(get(units, byAttr('data-planned', 'label-again')), byAttr('data-action', 'open-unit'))).toBeNull()
    toggle(tree, 'done-units')
    tree = detail(at(m))
    expect(normText(section(tree, 'done-units') as HostNode)).toBe('Done 1 Old one Line of pr:4 \u00b7 Unit 1')
    expect(normText(tree)).not.toContain('human')
  })

  test('a dependency chip opens the fold its Unit is in', () => {
    serve()
    const m = mountArea('page')
    fire(find(get(section(detail(at(m)), 'units'), byAttr('data-unit', 'pr:1')), byAttr('data-action', 'focus-dep')))
    expect(find(section(detail(at(m)), 'done-units'), byAttr('data-unit', 'pr:4'))).not.toBeNull()
    expect(env.navigations).toEqual([])
  })

  test('the design approval is asked once: on its item while one is listed, else in Design, which then opens', () => {
    const approve = { ...action('decide', 'Approve design', { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'approve_design' }), endpoint: '/v2/decide' }
    const ask = item('design', null, { kind: 'approve_design', actions: [approve] })
    const framing_steps = [{ phase: 'define', label: 'Define', status: 'done', latest: null, wall_seconds: 60 }, { phase: 'design', label: 'Design', status: 'awaiting', latest: null, wall_seconds: null }]
    const over = { actions: [approve], framing: { define: 'done', design: 'awaiting' }, framing_steps, work_view: { ...VIEW, item_ids: ['design'] } }
    for (const [items, want] of [[[A, B, ask], 'decisions-needed'], [[A, B], 'design']] as const) {
      serve({ inbox: ok(inboxOf([...items])), workstream: ok(detailOf(over)) })
      const tree = show()
      const offered = (root: unknown) => findAll(root, n => n.type === 'button' && normText(n).startsWith('Approve design')).length
      expect([want, offered(tree), offered(section(tree, want))]).toEqual([want, 1, 1])
    }
  })

  test('the Design fold keeps the receipt when the question leaves, but not beside a replacement', async () => {
    const choice = { ...action('decide', 'Approve design', { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'yes' }), endpoint: '/v2/decide' }
    const served = (actions: unknown[], design: string) => serve({ inbox: ok(inboxOf([A, B])), workstream: ok(detailOf({ actions, framing: { define: 'done', design } })) })
    served([choice], 'awaiting')
    const message = 'Your choice was saved.'
    const m = mountArea('page', { rest: () => ({ decision_id: 'e_123456789abc', message, delivery: 'pending' }) })
    const fold = () => section(detail(at(m)), 'design')
    press(fold(), 'run')
    await tick()
    served([], 'done')
    expect(normText(fold())).toContain(message)
    expect(env.notifications).toEqual([{ kind: 'warning', message: `Approve design · ${message} (e_123456789abc)` }])
    served([{ ...choice, pins: { ...choice.pins, question: 'e_aa1234567891' } }], 'awaiting')
    expect(normText(fold())).not.toContain(message)
    expect(m.posts()).toHaveLength(1)
  })

  test('`Next` goes on from the decision last gone to, whatever left or arrived since, and wraps at the end', () => {
    const four = ['1', '2', '3', '4'].map(id => item(id, null))
    const only = (...ids: string[]) => ids.map(id => four.find(i => i.id === id) ?? item(id, null))
    for (const [name, start, to, now, want] of [
      ['nothing gone to', ['1', '2', '3'], null, ['1', '2', '3'], ['2', '3', '1']], ['the first leaves', ['1', '2', '3'], '1', ['2', '3'], ['2', '3', '2']],
      ['the middle one leaves', ['1', '2', '3'], '2', ['1', '3'], ['3', '1', '3']], ['the last leaves', ['1', '2', '3'], '3', ['1', '2'], ['1', '2', '1']],
      ['it and the next leave', ['1', '2', '3', '4'], '2', ['1', '4'], ['4', '1']], ['it and the one before leave', ['1', '2', '3', '4'], '2', ['3', '4'], ['3', '4', '3']],
      ['one before it leaves', ['1', '2', '3'], '2', ['2', '3'], ['3', '2']], ['one arrives before it', ['1', '2', '3'], '2', ['new', '1', '2', '3'], ['3', 'new']],
      ['it leaves as one arrives', ['1', '2', '3'], '2', ['new', '1', '3'], ['3', 'new', '1']], ['one arrives after the last', ['1', '2'], '2', ['1', '2', 'new'], ['new', '1']],
    ] as const) {
      let items = only(...start)
      serve({ inbox: () => ok(inboxOf(items)) })
      const m = mountArea('page')
      const seen: string[] = []
      const doc = globalThis.document as unknown as Rec
      doc['getElementById'] = (id: string) => (id.startsWith('fc2-ask-') ? { focus: () => { seen.push(id.slice('fc2-ask-'.length)) } } : null)
      try {
        if (to !== null) fire(find(detail(at(m)), byAttr('data-ask', to)))
        else detail(at(m))
        seen.length = 0
        items = only(...now)
        for (const _ of want) press(detail(at(m)), 'next-ask')
      } finally { delete doc['getElementById'] }
      expect([name, seen]).toEqual([name, [...want]])
      m.unmount()
    }
    // It leaves, and what followed it only later.
    let items = only('1', '2', '3', '4')
    serve({ inbox: () => ok(inboxOf(items)) })
    const m = mountArea('page')
    fire(find(detail(at(m)), byAttr('data-ask', '2')))
    for (const ids of [['1', '3', '4'], ['1', '4']]) { items = only(...ids); at(m) }
    const seen: string[] = []
    const doc = globalThis.document as unknown as Rec
    doc['getElementById'] = (id: string) => ({ focus: () => { seen.push(id) } })
    try { press(detail(at(m)), 'next-ask') } finally { delete doc['getElementById'] }
    expect(seen).toEqual(['fc2-ask-4'])
  })

  test('without `work_view` the earlier detail stays and says it is limited', () => {
    serve({ workstream: ok({ ...detailOf(), work_view: undefined }) })
    for (const hash of [HERE, inUnit('pr:1')]) {
      const tree = show(hash)
      expect(said(tree, 'limited')).toContain('Limited view.')
      expect(find(tree, hasCls('fc2-stepper'))).not.toBeNull()
    }
    expect(cards(show()).length).toBeGreaterThan(0)
    serve()
    expect(said(show(), 'limited')).toBeNull()
  })
})

describe('Work detail: one Unit', () => {
  test('only its own decisions, four stages with the featured one, its rounds folded; no raw state word', async () => {
    serve()
    const m = mountArea('page')
    let tree = detail(at(m, inUnit('pr:2')))
    expect([heading(tree), cards(tree)]).toEqual(['1 decision needs you', ['b']])
    expect(findAll(tree, n => n.props['role'] === 'tab').map(h => [h.node.props['data-stage'], h.node.props['aria-selected']]))
      .toEqual([['build', 'false'], ['mechanical_verification', 'false'], ['ai_verification', 'true'], ['merge_gate', 'false']])
    expect(find(section(tree, 'history'), hasCls('fc2-disc-btn'))?.node.props['aria-expanded']).toBe('false')
    expect(normText(tree)).not.toMatch(/\bhuman\b/)
    fire(find(get(tree, byAttr('data-id', 'b')), byAttr('data-action', 'run')))
    await tick()
    expect(m.posts().map(p => p.opts?.body)).toMatchObject([{ change_id: 'b' }])
    tree = detail(at(m, inUnit('pr:1')))
    expect(cards(tree)).toEqual(['a'])
  })

  test('a Unit opened from the Workstream shown by default keeps it in the route; the breadcrumb goes back to it', () => {
    serve()
    const m = mountArea('page')
    fire(find(get(detail(at(m, WORK)), byAttr('data-unit', 'pr:3')), byAttr('data-action', 'open-unit')))
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A3`)
    press(detail(at(m, inUnit('pr:3'))), 'crumb-ws')
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}`)
  })

  test('its header says what its row says, the CI word included; an older server keeps its badge', () => {
    const past = { state: 'expired', refresh_at_ms: NOW - HOUR, last_ok_ms: NOW - 2 * HOUR, observation_id: 'o' }
    const gate = unit('pr:5', 'At the gate', 'waiting', { badge: 'Checking', merge_state: 'checking', featured_stage: 'merge_gate', ci_freshness: past })
    const units = [...UNITS, gate]
    const view = { ...VIEW, open: [...VIEW.open, entry('pr:5')] }
    serve({ workstream: ok(detailOf({ units, dependency_plan: null, work_view: { ...view, planned: [] } })) })
    const m = mountArea('page')
    toggle(detail(at(m)), 'done-units')
    const row = (key: string) => normText(get(get(section(detail(at(m)), 'units'), byAttr('data-unit', key)), hasCls('fc2-wunit-sub')))
    const badge = (key: string) => normText(get(get(detail(at(m, inUnit(key))), hasCls('fc2-insp-head')), hasCls('fc2-badge')))
    for (const { key } of units) expect([key, badge(key)]).toEqual([key, row(key)])
    expect([badge('pr:1'), badge('pr:5')]).toEqual(['Line of pr:1', 'CI data expired'])
    serve({ workstream: ok(detailOf({ work_view: undefined })) })
    expect(badge('pr:1')).toBe('Verified')
  })

  test('a handled acceptance stays on its Unit with its author, time, reason and a single take-back choice until landing', () => {
    const pins = { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'take_back' }
    const takeBack = { ...action('decide', 'Take back acceptance', pins), endpoint: '/v2/decide', confirmation: 'confirm', still_waits: true,
      inputs: [{ name: 'note', label: 'Note', type: 'multiline', required: true, max_length: 4000, initial: null }] }
    const follow = item('decision-1', 'pr:3', { kind: 'decision', actions: [takeBack], intervention: { headline: 'Take back this acceptance?', options: [{ id: 'take_back' }] } })
    const summary = 'Specialist review · Accepted by the owner · 2026-12-30 20:15 UTC\nI checked this.\nIntentional change.'
    const units = UNITS.map(u => u.key === 'pr:3' ? { ...u, review_acceptance: summary } : u)
    const read = (landed: boolean) => serve({
      status: ok({ ok: true, capabilities: [...CAPS, 'v2_question'] }), workstream: ok(detailOf({ units })),
      inbox: o => o.queryKey[3] === 'question' ? ok(follow) : ok(inboxOf(landed ? [] : [{ ...follow, needs_you: false, lane: 'handled' }])),
    })
    read(false)
    const tree = show(inUnit('pr:3'))
    expect(normText(tree)).toContain(summary.replaceAll('\n', ' '))
    expect(cards(tree)).toEqual([])
    expect(findAll(tree, n => n.type === 'button' && normText(n).startsWith('Take back acceptance'))).toHaveLength(1)
    expect(normText(show(inUnit('pr:2')))).not.toContain('Take back acceptance')
    read(true)
    expect(normText(show(inUnit('pr:3')))).not.toContain('Take back acceptance')
  })

  test('another quiet item opened from a Unit keeps the Repository and All', () => {
    const quiet = ['x', 'y'].map(id => item(id, 'pr:3', { needs_you: false, lane: 'handled', actions: [] }))
    serve({ inbox: ok(inboxOf(quiet)) })
    press(section(show(inUnit('pr:3', '&status=all&repo=orchard')), 'quiet-items'), 'pick-item')
    expect(env.navigations.at(-1)).toBe('/factonio?tab=work&item=y&status=all&repo=orchard')
  })

  test('a Workstream named as an object property has no remembered Unit until one is opened', () => {
    for (const ws of ['constructor', '__proto__']) {
      serve({ inbox: ok(inboxOf([])), workstream: ok(detailOf({ workstream: ws })) })
      const m = mountArea('page')
      const here = `${WORK}&ws=${ws}`
      const isOpen = () => find(section(detail(at(m, here)), 'done-units'), hasCls('fc2-disc-btn'))?.node.props['aria-expanded']
      expect([ws, isOpen()]).toEqual([ws, 'false'])
      at(m, `${here}&unit=pr%3A4`)
      expect([ws, isOpen()]).toEqual([ws, 'true'])
      toggle(detail(at(m, here)), 'done-units')
      expect([ws, isOpen()]).toEqual([ws, 'false'])
    }
  })

  test('a link to Design opens it once: closed by hand it stays closed through a refresh, Back and the breadcrumb, until the next link', () => {
    const G = globalThis as { navigation?: unknown }
    const before = G.navigation
    // The browser's history: `to` a link's own entry, or back at one seen before.
    const history: string[] = []
    let entry = 0
    G.navigation = { get currentEntry() { return { id: String(entry) } }, addEventListener: () => undefined, removeEventListener: () => undefined }
    try {
      serve()
      const m = mountArea('page')
      const link = (hash: string) => { entry = history.push(hash) - 1; return detail(at(m, hash)) }
      const traverse = (n: number) => { entry = n; return detail(at(m, history[n])) }
      const isOpen = (tree: unknown) => find(section(tree, 'design'), hasCls('fc2-disc-btn'))?.node.props['aria-expanded']
      const DESIGN = `${HERE}&stage=design`
      expect(isOpen(link(HERE))).toBe('false')
      toggle(link(HERE), 'design')
      toggle(detail(at(m)), 'design')
      expect(isOpen(detail(at(m)))).toBe('false')
      link(inUnit('pr:3', '&stage=design'))
      m.focusLog.length = 0
      expect([isOpen(link(DESIGN)), m.focusLog.filter(f => f === 'Design').length]).toEqual(['true', 1])
      toggle(detail(at(m, DESIGN)), 'design')
      expect([isOpen(detail(at(m, DESIGN))), m.focusLog.filter(f => f === 'Design').length]).toEqual(['false', 1])
      link(inUnit('pr:3'))
      expect([isOpen(traverse(3)), m.focusLog.filter(f => f === 'Design').length]).toEqual(['false', 1])
      link(inUnit('pr:3'))
      expect(isOpen(link(HERE))).toBe('false')
      expect([isOpen(link(DESIGN)), m.focusLog.filter(f => f === 'Design').length]).toEqual(['true', 2])
    } finally { G.navigation = before }
  })

  test('an unknown Unit or stage says so and offers a way on; a Define link in a Unit leads to its Workstream', () => {
    serve()
    expect(normText(show(inUnit('pr:9')))).toContain('That unit is not in this workstream')
    for (const [hash, words, name, to] of [
      [inUnit('pr:1', '&stage=no-such'), 'That stage is not known here.', 'clear-stage', `/factonio?tab=work&ws=${WS}&unit=pr%3A1`],
      [inUnit('pr:1', '&stage=retry_limit'), 'This Unit has no Retry assessment.', 'clear-stage', `/factonio?tab=work&ws=${WS}&unit=pr%3A1`],
      [inUnit('pr:1', '&stage=define'), 'Define and Design belong to the Workstream, not to one Unit.', 'open-framing', `/factonio?tab=work&ws=${WS}&stage=define`],
      [`${HERE}&stage=build`, 'Stages belong to a Unit. Open one below to see its stages.', 'clear-stage', `/factonio?tab=work&ws=${WS}`],
    ] as const) {
      const tree = show(hash)
      expect(said(tree, 'stage-note')).toContain(words)
      press(tree, name)
      expect(env.navigations.at(-1)).toBe(to)
    }
    expect(said(show(inUnit('pr:1', '&stage=build')), 'stage-note')).toBeNull()
  })

  test('an unknown work time is named, never zero', () => {
    serve({ workstream: ok(detailOf({ units: UNITS.map(u => ({ ...u, active_seconds: null })) })) })
    expect(said(show(inUnit('pr:3')), 'work-time')).toBe('Work time unknown')
  })
})

describe('Work detail: what each read shows', () => {
  const quiet = { units: [unit('pr:3', 'Repair', 'running')], dependency_plan: null, tone: 'info', status: 'in_progress', work_view: { ...VIEW, open: [entry('pr:3')], planned: [], done: [], item_ids: [] } }
  const calm = (tree: HostNode) => normText(tree).includes(CALM)

  test('calm only while both reads are good and agree; a failure keeps what was read, said once', () => {
    const none = inboxOf([])
    for (const [name, inbox, workstream, want, notes] of [
      ['fresh', ok(none), ok(detailOf(quiet)), true, 0], ['Inbox failed, nothing kept', failed(503), ok(detailOf(quiet)), false, 1],
      ['Inbox failed, kept', failed(503, none), ok(detailOf(quiet)), false, 1], ['detail failed, kept', ok(none), failed(503, detailOf(quiet)), null, 1],
      ['Inbox loading', LOADING, ok(detailOf(quiet)), false, 0],
    ] as const) {
      serve({ inbox, workstream, work: ok(indexOf([], [rowOf(WS)])) })
      const tree = show()
      expect([name, find(tree, byAttr('data-unit', 'pr:3')) !== null]).toEqual([name, true])
      if (want !== null) expect([name, calm(tree)]).toEqual([name, want])
      expect([name, findAll(tree, n => n.props['data-action'] === 'retry-read').length]).toEqual([name, notes])
      expect([name, normText(tree).includes('Finished')]).toEqual([name, false])
    }
    serve({ inbox: ok(none), workstream: failed(503) })
    expect(normText(show())).not.toContain(CALM)
  })

  test('a decision this detail names and the Inbox does not is said to disagree, until they agree', () => {
    const units = [unit('pr:1', TWIN, 'needs_you', { need: { item_id: 'a', kind: 'publish_change' } })]
    const over = { ...quiet, units, work_view: { ...quiet.work_view, open: [entry('pr:1', [A])] } }
    let items: Item[] = []
    serve({ inbox: () => ok(inboxOf(items)), workstream: ok(detailOf(over)) })
    const m = mountArea('page')
    for (const hash of [HERE, inUnit('pr:1')]) {
      items = []
      expect([said(detail(at(m, hash)), 'unlisted') !== null, calm(detail(at(m, hash)))]).toEqual([true, false])
      items = [A]
      expect([said(detail(at(m, hash)), 'unlisted'), cards(detail(at(m, hash)))]).toEqual([null, ['a']])
    }
  })

  test('a settled decision never comes back, whichever read is late, and its receipt stays through a Unit and back', async () => {
    for (const late of ['inbox', 'workstream']) {
      let items = [A, B, Q]
      let version = 'v'
      serve({ inbox: () => ok(inboxOf(items)), workstream: () => ok(detailOf({ version })) })
      const m = mountArea('page')
      expect(said(section(detail(at(m)), 'units'), 'blocked-reason')).toBe('Waits for your answer.')
      fire(find(get(detail(at(m)), byAttr('data-id', 'a')), byAttr('data-action', 'run')))
      await tick()
      expect([late, heading(detail(at(m)))]).toEqual([late, '2 decisions need you'])
      expect([late, said(section(detail(at(m)), 'units'), 'blocked-reason'), said(detail(at(m, inUnit('pr:1'))), 'blocked-reason')]).toEqual([late, null, null])
      const receipt = normText(get(detail(at(m)), byAttr('data-id', 'a')))
      at(m, inUnit('pr:2'))
      expect([late, normText(get(detail(at(m)), byAttr('data-id', 'a')))]).toEqual([late, receipt])
      if (late === 'inbox') version = 'v2'
      else items = [B, Q]
      expect([late, heading(detail(at(m)))]).toEqual([late, '2 decisions need you'])
      items = [B, Q]
      version = 'v2'
      expect([late, heading(detail(at(m))), cards(detail(at(m, inUnit('pr:1'))))]).toEqual([late, '2 decisions need you', []])
      m.unmount()
    }
  })
})

// ===== The shared identity sets: reads of an id or a Workstream name of the Inbox and the list, whatever renders. =====
let reads = 0
/** `rows` whose `id`, `workstream` and `lane` count every read. */
const counted = <T extends Rec>(rows: T[]): T[] => rows.map(r => Object.defineProperties({ ...r }, Object.fromEntries(['id', 'workstream', 'lane'].map(k => [k, { enumerable: true, get: () => { reads += 1; return r[k] } }]))) as T)
const summaryOf = (ws: string) => ({ ...detailOf(), workstream: ws, title: ws, status: 'waiting', status_label: 'Waiting', finished: ws.endsWith('0'), units: [] })

describe('the work of the labels and of the check of the list against the Inbox', () => {
  const names = (n: number) => Array.from({ length: n }, (_, i) => `ws-${String(i)}`)
  const cost = (hash: string): number => { const m = mountArea('page'); reads = 0; at(m, hash); m.unmount(); return reads }

  test('the labels of All read the same whatever the number of history rows', () => {
    const at50 = [50, 100, 150].map(n => {
      const items = names(60).map((ws, i) => item(`i${String(i)}`, null, { workstream: `other-${ws}` }))
      serve({ inbox: ok(inboxOf(counted(items))), work: ok(indexOf(counted(items.map(i => rowOf(String(i.workstream), [i]))))),
        workstreams: ok({ scope: 'global', workstreams: names(n).map(summaryOf), next_cursor: null, has_more: false, total_count: n, counts: { waiting: n } }) })
      return cost(`${WORK}&status=waiting&item=none`)
    })
    expect(at50[0]).toBeGreaterThan(0)
    expect(new Set(at50).size).toBe(1)
  })

  test('a filtered list is checked against the Inbox in steps that grow with their sum', () => {
    const per = [25, 50, 100, 150].map(n => {
      const items = names(n).map((ws, i) => item(`i${String(i)}`, null, { workstream: `far-${ws}` }))
      serve({ inbox: ok(inboxOf(counted(items))), work: ok(indexOf([], counted(names(n).map(ws => rowOf(ws))))) })
      return cost(`${WORK}&repo=orchard&item=none`) / n
    })
    expect(per[0]).toBeGreaterThan(0)
    for (const p of per) expect(p).toBeLessThanOrEqual((per[0] as number) * 1.1)
  })
})
