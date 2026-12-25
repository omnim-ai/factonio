// The Work tab's Unit dependencies: the selected workstream's served `dependency_plan` as a Units table in plan order
// (number, title, Change, state, direct-parent chips that focus rows), unspawned `Planned` rows and `Outside the plan`;
// without a plan today's list. A Queued unit's served `queue_reason` reads as a second line under its title in the
// table, the ordinary rows and the Workstreams list, naming its Units by served title. Absent fields render today's UI.
import { afterEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { atLocation, byAttr, env, find, findAll, fire, get, hasCls, mountArea, normText } from './harness'

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const WS = 'acme-api-deps'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_repos', 'v2_trail', 'v2_workstreams']
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null }
const UPSTREAM = 'Waiting for this Unit to finish its Build:'
const VERIFY = "Its Build passed. Verify hasn't started yet."
const UNKNOWN = "We don't know why this Unit is queued."
const reason = (kind: string, sentence: string, on: string[] = []) => ({ kind, sentence, on })

const change = (n: number) => ({ forge: 'github', change_id: n, url: `https://forge.example/acme/api/pull/${n}`, head_sha: 'abc' })
const unit = (key: string, title: string, state: string, over: Rec = {}) => ({
  key, title, state, spine: state === 'merged' ? ['pass', 'pass', 'pass', 'pass'] : ['pass', 'pending', 'pending', 'pending'],
  badge: state === 'merged' ? 'Merged' : state === 'queued' ? 'Queued' : 'Building', tone: 'info', change: change(Number(key.split(':')[1])),
  stage_flow: [], checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [], active_seconds: null, wall_seconds: 0,
  anchor_epoch_ms: null, live_anchors_ms: [], status_line: '', need: null, ...over,
})
// Served order (newest first) differs from plan order; #4 is a follow-up with the same title as plan node 2.
const ROOT = unit('pr:1', 'Insights 1: worker observation', 'merged')
const CHILD = unit('pr:2', 'Insights 2: summary API', 'queued', { queue_reason: reason('verify_not_started', VERIFY) })
const GRAND = unit('pr:3', 'Insights 3: plots', 'queued', { queue_reason: reason('upstream_unit', UPSTREAM, ['pr:2']) })
const OUTSIDE = unit('pr:4', 'Insights 2: summary API', 'queued', { queue_reason: reason('unknown', UNKNOWN) })
const UNITS = [OUTSIDE, GRAND, CHILD, ROOT]
const node = (number: number, title: string, unit_key: string | null, depends_on: number[] = []) => ({ number, title, unit_key, depends_on })
const PLAN = {
  nodes: [node(1, ROOT.title, 'pr:1'), node(2, CHILD.title, 'pr:2', [1]), node(3, GRAND.title, 'pr:3', [2]), node(4, 'Performance inspector', null, [2, 3])],
  outside_unit_keys: ['pr:4'],
}
const summary = (over: Rec = {}) => ({
  workstream: WS, title: 'Insights performance', repo: 'acme/api', mode: 'feature', status: 'in_progress', status_label: 'In progress', tone: 'info',
  framing: { define: 'done', design: 'skipped' }, planned_units: 4, done_units: 1, running_count: 0, needs_you_count: 0, latest_activity_ms: null,
  created_ms: null, version: 'v1', units: UNITS, ...over,
})
const detail = (over: Rec = {}) => ({ ...summary(), arenas: [], actions: [], framing_cards: [], dependency_plan: PLAN, ...over })
const listOf = (workstreams: unknown[]) => ({ scope: 'global', workstreams, next_cursor: null, has_more: false, total_count: workstreams.length, counts: {} })
const INBOX = { scope: 'global', version: 'i', summary: { need_you_count: 0, running_count: 0, preview: [] }, items: [] }

/** Answer `/v2` queries by family (`queryKey[2]`); the selected detail reads `current.detail` at each render. */
const current: { detail: unknown; list: unknown } = { detail: detail(), list: listOf([summary()]) }
function v2Env(): void {
  const all: Record<string, () => QueryResult> = { status: () => ok(STATUS), repos: () => ok({ defaults: {}, repos: [] }), inbox: () => ok(INBOX),
    workstream: () => ok(current.detail), workstreams: () => ok(current.list), trail: () => ok({ items: [], next_cursor: null, has_more: false, total_count: 0, facets: {} }) }
  env.queryData = { v2: (o: Opts) => all[String(o.queryKey[2])]?.() ?? LOADING }
}
afterEach(() => {
  env.queryData = {}
  current.detail = detail()
  current.list = listOf([summary()])
})

const again = (m: Mounted): unknown => { m.render(); return m.render() }
const INSPECT = `#/factonio?tab=work&ws=${WS}`
const open = (m: Mounted): unknown => atLocation(INSPECT, () => again(m))
const unitsOf = (tree: unknown): HostNode => get(tree, byAttr('data-section', 'units'), 'Units section')
const table = (tree: unknown): HostNode => get(unitsOf(tree), n => n.type === 'table', 'plan table')
const rows = (tree: unknown) => findAll(table(tree), hasCls('fc2-dep-row')).map(h => h.node)
const cells = (row: HostNode) => findAll(row, n => n.type === 'td').map(h => normText(h.node))
const reasonText = (n: HostNode): string | null => { const hit = find(n, hasCls('fc2-unit-reason')); return hit === null ? null : normText(hit.node) }

describe('Work tab: the selected workstream\'s plan table', () => {
  test('columns, plan order, served titles, Change, State and direct-parent chips; a Queued row\'s reason names its Unit', () => {
    v2Env()
    const tree = open(mountArea('page'))
    expect(findAll(table(tree), n => n.type === 'th').map(h => [normText(h.node), h.node.props['scope']])).toEqual([
      ['Unit', 'col'], ['Title', 'col'], ['Change', 'col'], ['State', 'col'], ['Depends on', 'col']])
    expect(rows(tree).map(r => [r.props['data-dep'], r.props['data-unit'], r.props['tabIndex']])).toEqual([[1, 'pr:1', -1], [2, 'pr:2', -1], [3, 'pr:3', -1], [4, undefined, -1]])
    expect(rows(tree).map(cells)).toEqual([
      ['1', ROOT.title, '#1', 'merged', 'None'],
      ['2', `${CHILD.title} ${VERIFY}`, '#2', 'queued', '1'],
      ['3', `${GRAND.title} ${UPSTREAM} ${CHILD.title}`, '#3', 'queued', '2'],
      ['4', 'Performance inspector', '', 'Planned', '2 3'],
    ])
    const [, child, grand, planned] = rows(tree)
    expect([reasonText(child!), find(grand!, hasCls('fc2-unit-ref'))?.node.props['className']]).toEqual([VERIFY, 'fc2-unit-ref'])
    // The reason line sits outside the title button (controls stay separate from the title).
    expect(normText(get(grand!, byAttr('data-action', 'open-unit')))).toBe(GRAND.title)
    // An unspawned node: plain served title, no Inspector link, no Change, no spine.
    expect([planned!.props['data-planned'], find(planned!, n => n.type === 'button' && n.props['data-action'] !== 'focus-dep'), find(planned!, hasCls('fc2-spine'))]).toEqual(['true', null, null])
    expect(findAll(planned!, byAttr('data-action', 'focus-dep')).map(h => [h.node.props['aria-label'], h.node.props['type']])).toEqual([['Go to Unit 2', 'button'], ['Go to Unit 3', 'button']])
  })

  test('a title opens the Inspector; a chip focuses and scrolls to its row by number (again on a repeat press) without navigating', () => {
    v2Env()
    const m = mountArea('page')
    let tree = open(m)
    const before = env.navigations.length
    env.scrolls.length = 0
    fire(find(rows(tree)[3]!, byAttr('data-dep', 3)))
    tree = again(m)
    expect([m.focusLog.at(-1), env.scrolls.at(-1), env.navigations.length]).toEqual([`fc2-dep-${WS}-3`, `fc2-dep-${WS}-3`, before])
    // Node 2 and the outside follow-up share a title: the chip lands on the plan row by number, never by text.
    fire(find(rows(tree)[2]!, byAttr('data-dep', 2)))
    tree = again(m)
    fire(find(rows(tree)[3]!, byAttr('data-dep', 2)))
    tree = again(m)
    expect(m.focusLog.slice(-2)).toEqual([`fc2-dep-${WS}-2`, `fc2-dep-${WS}-2`])
    fire(find(rows(tree)[1]!, byAttr('data-action', 'open-unit')))
    again(m)
    expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A2`)
  })

  test('a plan row\'s Change opens that Unit\'s served forge URL, without navigating', async () => {
    v2Env()
    const opened: string[] = []
    const m = mountArea('page', { ctx: { os: { openExternal: async (u: string) => { opened.push(u); return true } } } })
    const tree = open(m)
    const before = env.navigations.length
    for (const row of rows(tree).slice(0, 3)) fire(find(row, byAttr('data-action', 'open-change')))
    await Promise.resolve(); await Promise.resolve()
    expect([opened, env.navigations.length]).toEqual([[ROOT, CHILD, GRAND].map(u => (u.change as { url: string }).url), before])
  })

  test('Outside the plan lists the served outside units as ordinary rows with their reason; none served, no heading', () => {
    v2Env()
    let tree = open(mountArea('page'))
    const section = unitsOf(tree)
    expect(normText(get(section, hasCls('fc2-dep-outside')))).toBe('Outside the plan')
    const outside = findAll(section, hasCls('fc2-unit')).map(h => [h.node.props['data-unit'], reasonText(h.node)])
    expect(outside).toEqual([['pr:4', UNKNOWN]])
    current.detail = detail({ units: [GRAND, CHILD, ROOT], dependency_plan: { ...PLAN, outside_unit_keys: [] } })
    tree = open(mountArea('page'))
    expect([find(unitsOf(tree), hasCls('fc2-dep-outside')), findAll(unitsOf(tree), hasCls('fc2-unit')).length]).toEqual([null, 0])
  })

  test('a plan before the first Build shows every node as Planned instead of the empty-units copy', () => {
    v2Env()
    const nodes = PLAN.nodes.map(n => ({ ...n, unit_key: null }))
    current.detail = detail({ units: [], dependency_plan: { nodes, outside_unit_keys: [] } })
    const tree = open(mountArea('page'))
    expect(rows(tree).map(r => cells(r)[3])).toEqual(['Planned', 'Planned', 'Planned', 'Planned'])
    expect(findAll(table(tree), byAttr('data-action', 'open-unit'))).toEqual([])
    expect(normText(unitsOf(tree)).includes('No delivery units yet.')).toBe(false)
  })

  test('without a plan (null or absent) today\'s list in served order, with each served reason under its Queued title', () => {
    for (const plan of [{ dependency_plan: null }, {}]) {
      v2Env()
      const { dependency_plan: _drop, ...legacy } = detail()
      current.detail = { ...legacy, ...plan }
      const tree = open(mountArea('page'))
      const section = unitsOf(tree)
      expect([find(section, n => n.type === 'table'), find(section, hasCls('fc2-dep-outside'))]).toEqual([null, null])
      expect(findAll(section, hasCls('fc2-unit')).map(h => [h.node.props['data-unit'], reasonText(h.node)])).toEqual([
        ['pr:4', UNKNOWN], ['pr:3', `${UPSTREAM} ${CHILD.title}`], ['pr:2', VERIFY], ['pr:1', null]])
    }
  })

  test('a refresh that drops a reason or the plan re-renders from the new response only', () => {
    v2Env()
    const m = mountArea('page')
    expect(reasonText(rows(open(m))[1]!)).toBe(VERIFY)
    current.detail = detail({ units: [OUTSIDE, GRAND, { ...CHILD, state: 'running', queue_reason: null }, ROOT] })
    expect([reasonText(rows(again(m))[1]!), cells(rows(again(m))[1]!)[3]]).toEqual([null, 'running'])
    current.detail = detail({ dependency_plan: null })
    expect(find(unitsOf(again(m)), n => n.type === 'table')).toBeNull()
  })
})

describe('Work tab: the Workstreams list', () => {
  test('a Queued unit carries its served sentence and named Units under its title; other rows and legacy units are today\'s', () => {
    v2Env()
    const legacy = { ...summary({ workstream: 'ws-old', units: [{ key: 'pr:9', title: 'Old unit', state: 'queued', spine: ['pass', 'pending', 'pending', 'pending'] }] }) }
    current.list = listOf([summary({ units: [OUTSIDE, GRAND, { ...CHILD, queue_reason: reason('upstream_unit', 'Waiting for these Units to finish their Build:', ['pr:1', 'pr:4', 'pr:gone']) }, ROOT] }), legacy])
    const tree = atLocation('#/factonio?tab=work', () => again(mountArea('page')))
    const card = (ws: string) => get(tree, n => hasCls('fc2-ws')(n) && n.props['data-ws'] === ws, ws)
    const lines = (ws: string) => findAll(card(ws), hasCls('fc2-unit')).map(h => [h.node.props['data-unit'], reasonText(h.node)])
    expect(lines(WS)).toEqual([['pr:4', UNKNOWN], ['pr:3', `${UPSTREAM} ${CHILD.title}`],
      ['pr:2', `Waiting for these Units to finish their Build: ${ROOT.title} \u00b7 ${OUTSIDE.title}`], ['pr:1', null]])
    expect(lines('ws-old')).toEqual([['pr:9', null]])
    // Every row has one structure: the title is the button, named by the whole row, and any reason line is its sibling.
    const row = (key: string) => get(card(WS), n => hasCls('fc2-unit')(n) && n.props['data-unit'] === key, key)
    const parts = (key: string) => { const text = get(row(key), hasCls('fc2-unit-text')), b = get(text, byAttr('data-action', 'open-unit'))
      return [b.type, normText(b), b.props['aria-label'], find(b, hasCls('fc2-unit-reason')), reasonText(text)] }
    const spine = (key: string) => String(get(row(key), hasCls('fc2-spine')).props['aria-label'])
    const waits = `Waiting for these Units to finish their Build: ${ROOT.title} \u00b7 ${OUTSIDE.title}`
    expect([parts('pr:1'), parts('pr:2')]).toEqual([['button', ROOT.title, `${spine('pr:1')} ${ROOT.title} merged`, null, null],
      ['button', CHILD.title, `${spine('pr:2')} ${CHILD.title} ${waits} queued`, null, waits]])
  })
})

// Both rows below the plan carry a stack reason: one planned (`CHILD`), one outside it (`OUTSIDE`).
const parentOf = (ref: string, url: string) => ({ kind: 'stack_parent', sentence: `Its Build passed. It's stacked on ${ref}, which hasn't landed yet.`, on: [], parent: { ref, url, unit_key: null } })
const PR = parentOf('#568', 'https://forge.example/acme/api/pull/568')
const MR = parentOf('!73', 'https://gitlab.example:8443/group/sub/api/-/merge_requests/73')
const links = (n: unknown) => findAll(n, byAttr('data-action', 'open-parent')).map(h => [normText(h.node), h.node.type, h.node.props['href']])

describe('Work tab: a Unit stacked on an unlanded Change', () => {
  test('the plan table, outside rows, the list without a plan and the Workstreams list link just the reference, once, to the Change', async () => {
    for (const [name, hash, plan] of [['plan', INSPECT, PLAN], ['no plan', INSPECT, null], ['list', '#/factonio?tab=work', null]] as const) {
      v2Env()
      const units = [{ ...OUTSIDE, queue_reason: MR }, { ...CHILD, queue_reason: PR }, GRAND, ROOT]
      current.detail = detail({ units, dependency_plan: plan })
      current.list = listOf([summary({ units })])
      const opened: string[] = []
      const m = mountArea('page', { ctx: { os: { openExternal: async (u: string) => { opened.push(u); return true } } } })
      const tree = atLocation(hash, () => again(m))
      const scope = name === 'list' ? get(tree, hasCls('fc2-ws')) : unitsOf(tree)
      const [mr, pr] = ['pr:4', 'pr:2'].map(key => get(scope, n => (hasCls('fc2-unit')(n) || hasCls('fc2-dep-row')(n)) && n.props['data-unit'] === key, `${name} ${key}`))
      expect([links(mr), links(pr), links(scope).length]).toEqual([[['!73', 'a', MR.parent.url]], [['#568', 'a', PR.parent.url]], 2])
      expect([reasonText(mr!)?.replace(/ ,/, ','), reasonText(pr!)?.replace(/ ,/, ',')]).toEqual([MR.sentence, PR.sentence])
      // No control holds another, and following the link neither opens the Unit nor navigates.
      expect(findAll(scope, n => n.type === 'button').filter(h => links(h.node).length > 0)).toEqual([])
      const before = env.navigations.length
      for (const row of [mr, pr]) fire(find(row, byAttr('data-action', 'open-parent')))
      await Promise.resolve(); await Promise.resolve()
      expect([opened, env.navigations.length]).toEqual([[MR.parent.url, PR.parent.url], before])
      const title = get(mr, byAttr('data-action', 'open-unit'))
      expect([title.type, normText(title)]).toEqual(['button', OUTSIDE.title])
      fire(find(mr, byAttr('data-action', 'open-unit')))
      again(m)
      expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A4`)
    }
  })

  test('without a usable served link the whole sentence is plain text and the row\'s button still opens the Unit', () => {
    const url = PR.parent.url
    for (const parent of [undefined, null, {}, { ref: '#568', url: 'http://forge.example/pull/568' }, { ref: '#568', url: 'javascript:alert(1)' }, { ref: '#568', url: 'https://user:pw@forge.example/pull/568' },
      { ref: '#568' }, { ref: 568, url }, { ref: '', url }, { ref: 'x#568', url }, { ref: '#568x', url }, { ref: '#56', url }, { ref: '#569', url }, { ref: 'stacked', url }]) {
      v2Env()
      current.list = listOf([summary({ units: [{ ...CHILD, queue_reason: { ...PR, parent } }] })])
      const m = mountArea('page')
      const row = get(atLocation('#/factonio?tab=work', () => again(m)), hasCls('fc2-unit'))
      // `fc2-unit-open` stretches the button over its row (measured in tests/test_dashboard_dependencies_chromium.py).
      const button = get(get(row, hasCls('fc2-unit-row')), byAttr('data-action', 'open-unit'))
      expect([links(row), reasonText(row), hasCls('fc2-unit-open')(button), String(button.props['aria-label']).endsWith(`${CHILD.title} ${PR.sentence} queued`)]).toEqual([[], PR.sentence, true, true])
      fire(find(row, byAttr('data-action', 'open-unit')))
      again(m)
      expect(env.navigations.at(-1)).toBe(`/factonio?tab=work&ws=${WS}&unit=pr%3A2`)
    }
    v2Env()
    current.list = listOf([summary({ units: [{ ...CHILD, queue_reason: { ...PR, sentence: 'Stacked on #568 and #568.' } }] })])
    expect(links(atLocation('#/factonio?tab=work', () => again(mountArea('page'))))).toEqual([])
  })

  test('the open Unit stays marked on a linked row', () => {
    v2Env()
    current.detail = detail({ units: [{ ...CHILD, queue_reason: PR }], dependency_plan: null })
    current.list = listOf([summary({ units: [{ ...CHILD, queue_reason: PR }, ROOT] })])
    const marks = (hash: string) => { const m = mountArea('page'); const row = get(get(atLocation(hash, () => again(m)), hasCls('fc2-ws')), hasCls('fc2-unit'))
      return [get(row, hasCls('fc2-unit-row')).props['data-current'], get(row, byAttr('data-action', 'open-unit')).props['aria-current']] }
    expect([marks(`${INSPECT}&unit=pr%3A2`), marks('#/factonio?tab=work')]).toEqual([['true', 'true'], [undefined, undefined]])
  })
})

describe('Work tab: Unit identity reads stay linear in the served collection', () => {
  /** N Queued units each naming the next by key; counts `key` reads during one warm render at `hash`. */
  function keyReads(n: number, hash: string, plan: unknown): { reads: number; reasons: number } {
    let reads = 0
    const units = Array.from({ length: n }, (_, i) => {
      const u: Rec = unit(`pr:${String(i + 1)}`, `Unit ${String(i)}`, 'queued', { queue_reason: reason('upstream_unit', UPSTREAM, [`pr:${String(((i + 1) % n) + 1)}`]) })
      const key = String(u['key'])
      Object.defineProperty(u, 'key', { enumerable: true, get: () => { reads += 1; return key } })
      return u
    })
    const keys = units.map(u => String(u['key']))
    v2Env()
    current.detail = detail({ units, dependency_plan: plan === 'outside' ? { nodes: [node(1, 'Planned root', null)], outside_unit_keys: keys } : plan })
    current.list = listOf([summary({ units })])
    const m = mountArea('page')
    return atLocation(hash, () => {
      again(m)
      reads = 0
      const tree = m.render()
      return { reads, reasons: findAll(tree, hasCls('fc2-unit-reason')).length }
    })
  }

  for (const [name, hash, plan] of [['plan table and outside rows', INSPECT, 'outside'], ['unit list without a plan', INSPECT, null], ['Workstreams list', '#/factonio?tab=work', null]] as const) {
    test(`${name}: key reads grow linearly with N`, () => {
      const [a, b, c] = [100, 200, 400].map(n => keyReads(n, hash, plan))
      expect([a!.reasons >= 100, b!.reasons >= 200, c!.reasons >= 400]).toEqual([true, true, true])
      expect(c!.reads).toBeLessThanOrEqual(16 * 400)
      expect(c!.reads).toBeLessThanOrEqual(5 * a!.reads)
    })
  }
})
