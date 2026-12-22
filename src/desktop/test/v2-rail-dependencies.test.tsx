// Unit dependencies in the rail: the quiet `Dependencies` row (served `dependency_plan` with an edge or a node with no
// card), each card's lines under line 2 while it is open, the `Planned · No card yet` group and a Queued badge with a
// served `queue_reason` as its reason's control (`Queued — why?`). Served fields only; absent or null additions render today's rail.
// No JSX: views load after ./harness mocks the jsx-runtime.
import { afterEach, describe, expect, test } from 'bun:test'
import type { QueryKey, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { byAttr, env, expectParentChange, find, findAll, fire, get, hasCls, makeStorage, mountArea, must, normText } from './harness'

const { STYLES } = await import('../styles/styles')

type Rec = Record<string, unknown>

const S = 'sess_deps'
const CAPS = ['v2_inbox', 'v2_workstreams']
const TAXONOMY = { version: '1', decision_types: [], categories: [], phases: [], workstream_statuses: [], inbox_kinds: [], card_phases: [], results: [],
  stages: [{ code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }] }
const T1 = 'Insights 1: worker observation'
const T2 = 'Insights 2: performance summary API (stacked on #556)'
const T3 = 'Insights 3: performance detail API (stacked on #568)'
const T4 = 'Insights 4: performance plots in Insights (stacked on #568)'
const TF = 'Insights follow-up: one duplicate-JSON-key helper'
const WAIT_ONE = 'Waiting for this Unit to finish its Build:'
const VERIFY = "Its Build passed. Verify hasn't started yet."
const reason = (kind: string, sentence: string, on: string[] = []) => ({ kind, sentence, on })
const unit = (key: string, title: string, badge: string, o: Rec = {}) => ({
  key, title, state: badge === 'Merged' ? 'merged' : badge === 'Queued' ? 'queued' : 'running', spine: ['pass', 'pending', 'pending', 'pending'], badge,
  tone: badge === 'Merged' ? 'ok' : null, change: null, featured_stage: 'build', merge_state: badge === 'Merged' ? 'merged' : 'not_started',
  activity: badge === 'Merged' ? 'merged' : badge === 'Queued' ? 'queued' : 'running', status_line: badge, active_seconds: null, live_anchors_ms: [], need: null, ...o,
})
// Served order differs from plan order: Insights 4, 3, the follow-up (outside), 2, 1.
const UNITS: Rec[] = [
  unit('pr:570', T4, 'Queued', { queue_reason: reason('upstream_unit', WAIT_ONE, ['pr:571']) }),
  unit('pr:571', T3, 'Building'),
  unit('pr:569', TF, 'Merged'),
  unit('pr:568', T2, 'Queued', { queue_reason: reason('verify_not_started', VERIFY) }),
  unit('pr:556', T1, 'Merged'),
]
const node = (number: number, title: string, unit_key: string | null, depends_on: number[]) => ({ number, title, unit_key, depends_on })
const PLAN = { nodes: [node(1, T1, 'pr:556', []), node(2, T2, 'pr:568', [1]), node(3, T3, 'pr:571', [2]), node(4, T4, 'pr:570', [2, 3]),
  node(5, 'Performance inspector', null, [3, 4])], outside_unit_keys: ['pr:569'] }
const ws = (workstream: string, units: Rec[], o: Rec = {}) => ({ workstream, title: `WS ${workstream}`, repo: 'acme', mode: 'feature', status: 'in_progress',
  status_label: 'In progress', status_reason: null, tone: 'info', framing: { define: 'done', design: 'skipped' }, planned_units: units.length, done_units: 0,
  running_count: 0, needs_you_count: 0, latest_activity_ms: 1, created_ms: 1, version: 'v', units, ...o })
const LIST = (...workstreams: Rec[]) => ({ scope: 'session', next_cursor: null, has_more: false, total_count: workstreams.length, counts: { in_progress: workstreams.length }, workstreams })
const INBOX = { scope: 'session', version: 'i', summary: { need_you_count: 0, running_count: 0, preview: [] }, items: [] }

let served: Rec = LIST()

function mountRail(list: Rec, ctx?: Rec): Mounted {
  served = list
  const status = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: { need_you_count: 0, running_count: 0, preview: [] } }
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => {
    const answers: Rec = { status, 'meta/taxonomy': TAXONOMY, [`workstreams/session/${S}`]: served, [`inbox/session/${S}`]: INBOX }
    const k = (o.queryKey as QueryKey).slice(2).join('/')
    return (Object.hasOwn(answers, k) ? { data: answers[k], isLoading: false, isError: false } : { data: undefined, isLoading: true, isError: false }) as QueryResult
  } }
  return mountArea('pane', { focused: S, storage: makeStorage(), ...(ctx === undefined ? {} : { ctx }) })
}

const section = (tree: unknown, id = 'alpha') => get(tree, n => n.type === 'section' && n.props['data-ws'] === id, `workstream ${id}`)
const card = (scope: unknown, key: string) => get(scope, n => n.type === 'li' && n.props['data-unit'] === key, `card ${key}`)
const depsRow = (scope: unknown) => find(scope, byAttr('data-action', 'toggle-deps'))
const lines = (scope: unknown, key: string) => find(card(scope, key), hasCls('fc2-dep'))
/** Activates the first Unit link in `from`'s dependency lines, then expects focus and scroll on the card titled `title`. */
const expectUnitJump = (m: Mounted, from: string, title: string) => {
  fire(find(must(lines(section(m.render()), from)).node, byAttr('data-action', 'go-unit')))
  m.render()
  expect([m.focusLog.at(-1), env.scrolls.at(-1)]).toEqual([title, title])
}
const linksIn = (n: unknown) => findAll(n, byAttr('data-action', 'go-unit')).map(h => [normText(h.node), h.node.props['data-unit']])
/** Each card's reason control as `[card key, accessible name]`. */
const whys = (scope: unknown) => findAll(scope, n => n.type === 'li' && typeof n.props['data-unit'] === 'string')
  .flatMap(h => findAll(h.node, byAttr('data-action', 'why')).map(w => [h.node.props['data-unit'], w.node.props['aria-label']]))
const WHY = 'Queued \u2014 why?'
/** The collapsed `Done · N` toggle over the merged cards (pr:569, pr:556). */
const doneBtn = (scope: unknown) => find(scope, byAttr('aria-controls', 'fc2-done-alpha'))
const expanded = (scope: unknown) => findAll(scope, byAttr('data-action', 'toggle-unit')).map(h => h.node.props['aria-expanded'])
/** The class names a subtree renders (its markup shape, text aside). */
const shape = (n: unknown): string[] => findAll(n, () => true).map(h => `${h.node.type}.${String(h.node.props['className'] ?? '')}`)

afterEach(() => {
  env.queryData = {}
  env.navigations.length = 0
  env.scrolls.length = 0
})

describe('rail Unit dependencies', () => {
  test('closed: one quiet Dependencies row with its planned count under Define and Design; cards, order and trays unchanged', () => {
    const m = mountRail(LIST(ws('alpha', UNITS, { dependency_plan: PLAN })))
    const alpha = section(m.render())
    const row = must(depsRow(alpha))
    expect([normText(row.node), row.node.props['aria-expanded'], row.node.props['aria-controls']]).toEqual(['Dependencies · 1 planned', 'false', undefined])
    // Under Define and Design (the settled pair), before the first card; nothing else changes on a card.
    const body = get(alpha, hasCls('fc2-rws-body'))
    expect((body.props['children'] as unknown[]).length).toBeGreaterThan(0)
    // Served order, the merged cards under the collapsed `Done · 2`.
    expect(findAll(alpha, n => n.type === 'li' && typeof n.props['data-unit'] === 'string').map(h => h.node.props['data-unit'])).toEqual(['pr:570', 'pr:571', 'pr:568'])
    expect([find(alpha, hasCls('fc2-dep')), find(alpha, hasCls('fc2-dep-planned')), find(alpha, hasCls('fc2-rws-units'))?.node.props['id']]).toEqual([null, null, 'fc2-wu-alpha'])
    // Only a Queued badge with a served reason is a control: the badge word itself, no separate `Why?` word.
    expect(whys(alpha)).toEqual([['pr:570', WHY], ['pr:568', WHY]])
    const sub = get(card(alpha, 'pr:570'), hasCls('fc2-urow-sub'))
    const badge = get(sub, hasCls('fc2-urow-badge'))
    expect([badge.type, badge.props['type'], badge.props['className'], badge.props['data-action'], normText(badge), normText(sub)])
      .toEqual(['button', 'button', 'fc2-link fc2-urow-badge', 'why', 'Queued', 'Queued'])
    const plain = get(card(alpha, 'pr:571'), hasCls('fc2-urow-badge'))
    expect([plain.type, plain.props['data-action']]).toEqual(['span', undefined])
  })

  test('open: each card gets its served reason (named Units linked by exact title), then its direct parents; roots, outside Units and planned nodes', () => {
    const m = mountRail(LIST(ws('alpha', UNITS, { dependency_plan: PLAN })))
    fire(depsRow(section(m.render())))
    expect(must(depsRow(section(m.render()))).node.props['aria-controls']).toBe('fc2-wu-alpha fc2-wp-alpha')
    fire(doneBtn(section(m.render())))
    const alpha = section(m.render())
    expect([must(depsRow(alpha)).node.props['aria-expanded'], must(depsRow(alpha)).node.props['aria-controls']]).toEqual(['true', 'fc2-wu-alpha fc2-wud-alpha fc2-wp-alpha'])
    expect(normText(must(lines(alpha, 'pr:570')).node)).toBe(`${WAIT_ONE} ${T3} Depends on: ${T2} ${T3}`)
    expect(linksIn(must(lines(alpha, 'pr:570')).node)).toEqual([[T3, 'pr:571'], [T2, 'pr:568'], [T3, 'pr:571']])
    expect(normText(must(lines(alpha, 'pr:571')).node)).toBe(`Depends on: ${T2}`)
    expect(normText(must(lines(alpha, 'pr:569')).node)).toBe('This Unit is outside the plan.')
    expect(normText(must(lines(alpha, 'pr:568')).node)).toBe(`${VERIFY} Depends on: ${T1}`)
    expect([normText(must(lines(alpha, 'pr:556')).node), linksIn(must(lines(alpha, 'pr:556')).node)]).toEqual(['No dependencies in the plan.', []])
    // Inserted under line 2, before the tray.
    const li = card(alpha, 'pr:570')
    const order = (li.props['children'] as unknown[]).flat().filter(c => c !== null && typeof c === 'object').map(c => String((c as HostNode).props?.['className'] ?? (c as { type: unknown }).type))
    expect(order.indexOf('fc2-dep')).toBe(order.indexOf('fc2-urow-sub') + 1)
    // After the cards: the dashed planned group, plain served titles and their direct dependencies.
    const planned = get(alpha, hasCls('fc2-dep-planned'))
    expect([planned.props['id'], normText(planned), linksIn(planned)]).toEqual(['fc2-wp-alpha', `Planned · No card yet Performance inspector Depends on: ${T3} ${T4}`, [[T3, 'pr:571'], [T4, 'pr:570']]])
    expect(find(planned, n => n.type === 'button' && n.props['data-action'] !== 'go-unit')).toBe(null)
    // Closing removes only the additions.
    fire(depsRow(section(m.render())))
    expect([find(section(m.render()), hasCls('fc2-dep')), find(section(m.render()), hasCls('fc2-dep-planned'))]).toEqual([null, null])
  })

  test('a dependency link focuses and scrolls to its card by identity, never toggling trays, reading or navigating', () => {
    // An outside follow-up titled like a planned Unit: the link lands on the planned Unit's own card by key.
    const units = UNITS.map(u => (u.key === 'pr:569' ? { ...u, title: T2, need: { item_id: 'x', kind: 'land_change' }, activity: 'needs_you' } : u))
    const m = mountRail(LIST(ws('alpha', units, { dependency_plan: PLAN })))
    fire(depsRow(section(m.render())))
    const before = [expanded(section(m.render())), m.rests.length, env.navigations.length]
    expectUnitJump(m, 'pr:571', T2)
    expect([expanded(section(m.render())), m.rests.length, env.navigations.length]).toEqual(before)
    // A link to a merged card under the collapsed `Done · 2` opens it, then focuses that card.
    expect(find(section(m.render()), n => n.type === 'li' && n.props['data-unit'] === 'pr:556')).toBe(null)
    fire(find(must(lines(section(m.render()), 'pr:568')).node, byAttr('data-action', 'go-unit')))
    m.render()
    expect([m.focusLog.at(-1), env.scrolls.at(-1), must(doneBtn(section(m.render()))).node.props['aria-expanded']]).toEqual([T1, T1, 'true'])
    // The same link again focuses again.
    fire(find(must(lines(section(m.render()), 'pr:571')).node, byAttr('data-action', 'go-unit')))
    m.render()
    expect(m.focusLog.filter(n => n === T2).length).toBe(2)
  })

  test('the Queued badge with a Dependencies row opens it, scrolls to the asking card and highlights it; focus stays on it', () => {
    const m = mountRail(LIST(ws('alpha', UNITS, { dependency_plan: PLAN })))
    const why = get(card(section(m.render()), 'pr:568'), byAttr('data-action', 'why'))
    const trays = expanded(section(m.render()))
    expect([why.props['aria-expanded'], trays]).toEqual([undefined, ['false', 'true', 'false']])
    fire(find(card(section(m.render()), 'pr:568'), byAttr('data-action', 'why')))
    const alpha = section(m.render())
    expect([must(depsRow(alpha)).node.props['aria-expanded'], card(alpha, 'pr:568').props['data-lit'], card(alpha, 'pr:570').props['data-lit']]).toEqual(['true', 'true', undefined])
    expect(String(env.scrolls.at(-1))).toStartWith(T2)
    expect(m.focusLog).toEqual([])
    expect(expanded(alpha)).toEqual(trays)
    // Another card's badge moves the highlight; closing the row clears it.
    fire(find(card(section(m.render()), 'pr:570'), byAttr('data-action', 'why')))
    expect([card(section(m.render()), 'pr:568').props['data-lit'], card(section(m.render()), 'pr:570').props['data-lit']]).toEqual([undefined, 'true'])
    fire(depsRow(section(m.render())))
    expect(card(section(m.render()), 'pr:570').props['data-lit']).toBe(undefined)
  })

  test('the Queued badge without a Dependencies row (no plan, or an edgeless fully matched plan) toggles only that card\'s reason inline', () => {
    const units = [unit('pr:1', 'Root', 'Queued', { queue_reason: reason('upstream_unit', WAIT_ONE, ['pr:2']) }), unit('pr:2', 'Other', 'Building'),
      unit('pr:3', 'Third', 'Queued', { queue_reason: reason('unknown', "We don't know why this Unit is queued.") }), unit('pr:4', 'Fourth', 'Queued')]
    const edgeless = { nodes: [node(1, 'Root', 'pr:1', []), node(2, 'Other', 'pr:2', []), node(3, 'Third', 'pr:3', [])], outside_unit_keys: [] }
    for (const plan of [null, edgeless]) {
      const m = mountRail(LIST(ws('alpha', units, { dependency_plan: plan })))
      expect(depsRow(section(m.render()))).toBe(null)
      // A Queued badge with no served reason stays plain text.
      expect([whys(section(m.render())), get(card(section(m.render()), 'pr:4'), hasCls('fc2-urow-badge')).type]).toEqual([[['pr:1', WHY], ['pr:3', WHY]], 'span'])
      const why = () => get(card(section(m.render()), 'pr:1'), byAttr('data-action', 'why'))
      expect([why().props['aria-expanded'], why().props['aria-controls'], lines(section(m.render()), 'pr:1')]).toEqual(['false', undefined, null])
      fire(find(card(section(m.render()), 'pr:1'), byAttr('data-action', 'why')))
      const shown = must(lines(section(m.render()), 'pr:1')).node
      expect([why().props['aria-expanded'], why().props['aria-controls'], shown.props['id'], normText(shown), linksIn(shown)])
        .toEqual(['true', 'fc2-uw-alpha-pr_3a_1', 'fc2-uw-alpha-pr_3a_1', `${WAIT_ONE} Other`, [['Other', 'pr:2']]])
      expect([lines(section(m.render()), 'pr:3'), card(section(m.render()), 'pr:1').props['data-lit']]).toEqual([null, undefined])
      fire(find(card(section(m.render()), 'pr:1'), byAttr('data-action', 'why')))
      expect([why().props['aria-expanded'], lines(section(m.render()), 'pr:1')]).toEqual(['false', null])
    }
  })

  test('a plan before the first Build: the row counts every node; opened, each is planned with plain titles and no fabricated links', () => {
    const plan = { nodes: [node(1, 'Site foundation', null, []), node(2, 'Page templates', null, [1])], outside_unit_keys: [] }
    const m = mountRail(LIST(ws('alpha', [], { dependency_plan: plan, planned_units: 2 })))
    expect(normText(must(depsRow(section(m.render()))).node)).toBe('Dependencies · 2 planned')
    fire(depsRow(section(m.render())))
    const alpha = section(m.render())
    expect(must(depsRow(alpha)).node.props['aria-controls']).toBe('fc2-wp-alpha')
    const planned = get(alpha, hasCls('fc2-dep-planned'))
    expect([normText(planned), linksIn(planned)]).toEqual(['Planned · No card yet Site foundation No dependencies in the plan. Page templates Depends on: Site foundation', []])
    // A plan whose only addition is an edge reads `Dependencies` with no count and shows no planned group.
    const m2 = mountRail(LIST(ws('alpha', UNITS.slice(3), { dependency_plan: { nodes: [node(1, T1, 'pr:556', []), node(2, T2, 'pr:568', [1])], outside_unit_keys: [] } })))
    expect(normText(must(depsRow(section(m2.render()))).node)).toBe('Dependencies')
    fire(depsRow(section(m2.render())))
    expect([find(section(m2.render()), hasCls('fc2-dep-planned')), must(depsRow(section(m2.render()))).node.props['aria-controls']]).toEqual([null, 'fc2-wu-alpha'])
  })

  test('legacy and null additions render today\'s rail; refreshes never cross-wire Workstreams or leave stale reasons', () => {
    const plain = UNITS.map(({ queue_reason: _r, ...u }) => u)
    const legacy = section(mountRail(LIST(ws('alpha', plain))).render())
    const nulls = section(mountRail(LIST(ws('alpha', plain.map(u => ({ ...u, queue_reason: null })), { dependency_plan: null }))).render())
    expect([shape(nulls), normText(nulls)]).toEqual([shape(legacy), normText(legacy)])
    expect([depsRow(legacy), whys(legacy), find(legacy, hasCls('fc2-dep'))]).toEqual([null, [], null])
    // Two Workstreams sharing Unit keys: opening one's row and following its link touches only that Workstream.
    const m = mountRail(LIST(ws('alpha', UNITS, { dependency_plan: PLAN }), ws('beta', UNITS, { dependency_plan: PLAN })))
    fire(depsRow(section(m.render(), 'alpha')))
    expect([must(depsRow(section(m.render(), 'beta'))).node.props['aria-expanded'], find(section(m.render(), 'beta'), hasCls('fc2-dep'))]).toEqual(['false', null])
    fire(find(must(lines(section(m.render(), 'alpha'), 'pr:571')).node, byAttr('data-action', 'go-unit')))
    // A refresh that drops a reason and the plan removes its badge control, its lines and the row; nothing stale stays.
    served = LIST(ws('alpha', plain, { dependency_plan: null }), ws('beta', UNITS, { dependency_plan: PLAN }))
    const alpha = section(m.render(), 'alpha')
    expect([depsRow(alpha), whys(alpha), find(alpha, hasCls('fc2-dep'))]).toEqual([null, [], null])
    expect(whys(section(m.render(), 'beta'))).toEqual([['pr:570', WHY], ['pr:568', WHY]])
  })

  test('styles: wrapped full text, 24 px controls, a visible highlight, dashed planned frame', () => {
    const rule = (sel: string) => must(STYLES.split('\n').find(l => l.startsWith(`${sel} {`)), sel)
    expect(rule('.fc2-rail .fc2-urow-meta > .fc2-link.fc2-urow-badge')).toMatch(/min-width: 24px; min-height: 24px;.* text-decoration-color: currentColor;/)
    expect(rule('.fc2-urow-meta > .fc2-link.fc2-urow-pr')).toMatch(/min-width: 24px; min-height: 24px;/)
    expect(rule('.fc2-rail .fc2-link.fc2-dep-ref')).toMatch(/min-width: 24px; min-height: 24px;/)
    expect(rule('.fc2-dep-ref')).toContain('overflow-wrap: anywhere;')
    expect(rule('.fc2-dep-planned')).toContain('1px dashed')
    expect(rule('.fc2-rws-units > .fc2-u[data-lit="true"]')).toContain('box-shadow: inset 3px 0 0')
  })

  test('a stack_parent reason: the reference opens the exact PR and the parent Unit link reaches its card, inline and in Dependencies', async () => {
    const PR = 'https://github.com/omnim-ai/factonio/pull/568'
    const STACKED = "Its Build passed. It's stacked on #568, which hasn't landed yet."
    const stacked = (unitKey: string) => ({ kind: 'stack_parent', sentence: STACKED, on: [], parent: { ref: '#568', url: PR, unit_key: unitKey } })
    const units = (r: unknown) => UNITS.map(u => (u['key'] === 'pr:570' ? { ...u, queue_reason: r } : u))
    const controls = (n: HostNode) => findAll(n, h => h.type === 'button').map(h => [h.node.props['data-action'], normText(h.node)])
    // A served parent key this Workstream's collection does not hold (`pr:9`) is never reconstructed: the PR link only.
    const cases: [Rec | null, string, string[][]][] = [[null, 'pr:568', [['open-parent-change', '#568'], ['go-unit', T2]]],
      [PLAN, 'pr:568', [['open-parent-change', '#568'], ['go-unit', T2]]], [null, 'pr:9', [['open-parent-change', '#568']]]]
    for (const [plan, key, wanted] of cases) {
      const opened: string[] = []
      const m = mountRail(LIST(ws('alpha', units(stacked(key)), { dependency_plan: plan })), { os: { openExternal: async (u: string) => { opened.push(u); return true } } })
      fire(find(card(section(m.render()), 'pr:570'), byAttr('data-action', 'why')))
      const why = must(lines(section(m.render()), 'pr:570')).node
      expect([normText(get(why, hasCls('fc2-dep-why'))).replace('#568 ,', '#568,'), controls(why).slice(0, plan === null ? undefined : wanted.length)]).toEqual([STACKED, wanted]) // then plan parents
      await expectParentChange(why, opened, PR, 0)
      if (key === 'pr:568') {
        expectUnitJump(m, 'pr:570', T2)
      }
    }
    // An old payload without parent data is the plain sentence; a refresh to the ordinary reason drops both links.
    const { parent: _drop, ...old } = stacked('pr:568')
    const m = mountRail(LIST(ws('alpha', units(old))))
    fire(find(card(section(m.render()), 'pr:570'), byAttr('data-action', 'why')))
    expect(controls(must(lines(section(m.render()), 'pr:570')).node)).toEqual([])
    served = LIST(ws('alpha', units(stacked('pr:568'))))
    expect(findAll(section(m.render()), byAttr('data-action', 'open-parent-change')).length).toBe(1)
    served = LIST(ws('alpha', units(reason('verify_not_started', VERIFY))))
    expect([find(section(m.render()), byAttr('data-action', 'open-parent-change')), normText(must(lines(section(m.render()), 'pr:570')).node)]).toEqual([null, VERIFY])
    const rule = (sel: string) => must(STYLES.split('\n').find(l => l.startsWith(`${sel} {`)), sel)
    expect(rule('.fc2-reason-change, .fc2-unit-reason > .fc2-link')).toMatch(/min-width: 24px; min-height: 24px;.* overflow-wrap: anywhere;/)
  })

  test('stack_parent links resolve through one key index per Workstream: key reads grow linearly with children of one parent', () => {
    const reads: number[] = []
    for (const n of [100, 200, 400]) {
      let visits = 0
      const last = `pr:${n - 1}`
      const stacked = { kind: 'stack_parent', sentence: `Its Build passed. It's stacked on #7, which hasn't landed yet.`, on: [], parent: { ref: '#7', url: 'https://github.com/a/b/pull/7', unit_key: last } }
      const units = Array.from({ length: n }, (_, i) => Object.defineProperty(unit('', `Unit ${i}`, i === n - 1 ? 'Building' : 'Queued', i === n - 1 ? {} : { queue_reason: stacked }),
        'key', { enumerable: true, get: () => { visits++; return `pr:${i}` } }))
      const plan = { nodes: [node(1, 'Root', null, []), node(2, 'Next', null, [1])], outside_unit_keys: [] }
      const m = mountRail(LIST(ws('alpha', units, { dependency_plan: plan })))
      fire(depsRow(section(m.render())))
      visits = 0
      const links = linksIn(section(m.render()))
      reads.push(visits)
      expect([links.length, new Set(links.map(l => l.join())).size, links[0]]).toEqual([n - 1, 1, [`Unit ${n - 1}`, last]])
    }
    const [a = 0, b = 0, c = 0] = reads
    expect(a).toBeGreaterThan(0)
    expect(b).toBeLessThanOrEqual(2 * a + 20)
    expect(c).toBeLessThanOrEqual(2 * b + 20)
  })
})
