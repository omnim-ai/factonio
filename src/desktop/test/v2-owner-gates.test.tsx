// The owner's direct Plan, Promise and Merge-only decisions from the Inbox, the Sidebar and the Inspector: each posts
// exactly its served pins, inputs and `confirmed: true` after an explicit Confirm, whatever the host's decision-host
// report says, and shows its served outcome.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { Mounted, QueryResult } from './harness'
import { atLocation, byAttr, deferred, env, find, findAll, fire, get, mountArea, normText, servedSpines, tick } from './harness'

type Rec = Record<string, unknown>
const WS = 'acme-svc-ledger'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_repos', 'v2_trail', 'v2_workstreams', 'plan_decision', 'promise_approval', 'merge_only_limit']
const NO_OWNER = { state: 'experimental', reason: 'x', owner_input: false, review: false, edit_in_place: false, driver: false }
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null, decision_support: { desktop: NO_OWNER } }
const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [{ code: 'plan_decision', label: 'Plan approval' }], phases: [], stages: [], workstream_statuses: [] }
const TRAIL = { items: [], next_cursor: null, has_more: false, total_count: 0, facets: {} }
const WHY = { name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000, initial: null }
const act = (kind: string, endpoint: string, label: string, pins: Rec, inputs: unknown[]) => ({
  kind, label, consequence_label: `${label} for exactly this target.`, enabled: true, disabled_reason: null, endpoint, method: 'POST', pins, inputs,
  confirmation: 'confirm', accepts_idempotency_key: false,
})
const plan = (choice: string, o: Rec = {}, inputs: unknown[] = []) => act('plan_decision', '/v2/plan-decision', `Plan ${choice}`, {
  repo: 'acme-svc', workstream: WS, producer_card_id: 't_def', run_id: 4, version: 'a'.repeat(64), period: 'b'.repeat(32), generation: 0, terms_digest: 'c'.repeat(64), choice, ...o }, inputs)
const PLANS = [plan('approve'), plan('hold'), plan('request-changes', {}, [WHY])]
const PROMISE = act('promise_approval', '/v2/promise-approval', 'Approve promise change', { repo: 'acme-svc', workstream: WS, unit: null, amendment_card_id: 't_am', reason: 'approach', promise_digest: 'd'.repeat(64), wait_digest: 'e'.repeat(64) }, [WHY])
const LIMIT = act('merge_only_limit', '/v2/merge-only-limit', 'Grant one more', { repo: 'acme-svc', workstream: WS, unit: null, request_id: 'd_1', change_id: 7, source_card_id: 't_b', head_sha: '1'.repeat(40), base_sha: '2'.repeat(40), count_used: 2, cap: 2, terms_digest: 'f'.repeat(64), choice: 'grant' }, [WHY])
const DESIGN = act('approve_design', '/trail/decisions', 'Approve design', { decision: 'design_approved', phase: 'design', workstream: WS, card_id: 't_des' }, [WHY])
const item = (kind: string, actions: unknown[], o: Rec = {}) => ({
  id: `${kind}-1`, kind, needs_you: true, lane: 'needs_you', lane_reason: null, title: `The ${kind}`, sentence: 'It waits for you.', context: `Whole target of ${kind}`,
  workstream: WS, unit_key: null, repo: 'acme-svc', card_id: 't_x', created_ms: null, deep_link: '', in_session: null, actions, ...o,
})
const ASK = item('reply_blocked', [PROMISE], { intervention: { type: 'decision', provenance: 'structured', unavailable_reason: null, headline: 'May it change?', why: null, who_can_act: 'The owner.',
  options: [], recommendation: null, condition: null, parked: null, replies_since: 0, message_clipped: false, request_key: 'k1',
  responses: [{ id: 'reply', label: 'Draft a reply', effect: 'Nothing is sent.', draft: 'My reply', generic: true }] } })
const ITEMS = [item('plan_decision', PLANS), ASK, item('merge_only_limit', [LIMIT])]
const detailOf = (actions: unknown[], design = 'skipped') => ({
  workstream: WS, title: 'Ledger', repo: 'acme/svc', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn', framing: { define: 'done', design },
  planned_units: null, done_units: 0, running_count: 0, needs_you_count: 1, latest_activity_ms: null, created_ms: null, version: 'v1', arenas: [], actions, units: [],
})
const boxOf = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [], outside_need_you_count: null }, items })

let answers: Rec = {}
function serve(items: unknown[], detail: unknown = detailOf([]), over: Rec = {}): void {
  const list = { scope: 'global', workstreams: [], next_cursor: null, has_more: false, total_count: 0, counts: {} }
  answers = servedSpines({ status: STATUS, taxonomy: TAXONOMY, meta: TAXONOMY, repos: { defaults: {}, repos: [] }, trail: TRAIL, workstream: detail, workstreams: list, inbox: boxOf(items), ...over })
}
beforeEach(() => {
  env.notifications.length = 0
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => (answers[String(o.queryKey[2])] === undefined ? LOADING : ok(answers[String(o.queryKey[2])])) }
})
afterEach(() => { env.queryData = {} })

const INBOX = '#/factonio?tab=work'
const INSPECT = `#/factonio?tab=work&ws=${WS}`
const SURFACES = { 'the Inbox': ['page', INBOX], 'the Sidebar': ['pane', INBOX], 'the Inspector': ['page', INSPECT] } as const

/** One mounted surface: `draw` renders it, `press` a control of `label`'s action, `type` its open field. */
function surface(name: keyof typeof SURFACES, rest: (path: string) => unknown = () => ({ ok: true })) {
  const [area, hash] = SURFACES[name]
  const m: Mounted = mountArea(area, { focused: null, rest: (p, o) => (o?.method === 'POST' ? rest(p) : {}) })
  // The Work tab shows one selected item: the one that offers `kind`.
  const at = (kind: string) => (name === 'the Inbox' ? `${hash}&item=${kind === 'promise_approval' ? 'reply_blocked' : kind}-1` : hash)
  const draw = (kind = 'plan_decision'): unknown => atLocation(at(kind), () => { m.render(); return m.render() })
  const scope = (kind?: string): unknown => {
    const tree = draw(kind)
    return name === 'the Inspector' ? get(tree, n => String(n.props['className'] ?? '') === 'fc2-inspector', 'Inspector') : tree
  }
  const control = (kind: string, nth = 0) => findAll(scope(kind), n => n.props['data-kind'] === kind && String(n.props['className'] ?? '').split(' ').includes('fc2-act'))[nth]?.node
  const press = (kind: string, action: string, nth = 0) => { fire(find(control(kind, nth), byAttr('data-action', action))) }
  const type = (kind: string, value: string, nth = 0) => {
    ;(get(control(kind, nth), n => n.type === 'textarea', 'field').props['onChange'] as (e: unknown) => void)({ target: { value } })
  }
  const posts = () => m.posts().filter(p => p.path.startsWith('/v2/') && p.path !== '/v2/refresh').map(p => [p.path, p.opts?.body])
  return { m, draw, scope, control, press, type, posts }
}
const said = () => env.notifications.map(n => [(n as Rec)['kind'], (n as Rec)['message']])

for (const name of Object.keys(SURFACES) as (keyof typeof SURFACES)[]) {
  describe(`owner gates in ${name}`, () => {
    test('opening, typing and Cancel send nothing; Confirm posts exactly the served pins, the input and true', async () => {
      serve(ITEMS, detailOf([...PLANS, PROMISE, LIMIT]))
      const s = surface(name, () => ({ ok: true, decision_id: 'd_9', message: 'Decision recorded.' }))
      for (const [kind, nth, served, why] of [['plan_decision', 1, PLANS[1], null], ['promise_approval', 0, PROMISE, 'It is right.'], ['merge_only_limit', 0, LIMIT, 'One more.']] as const) {
        const before = s.posts().length
        s.press(kind, 'open-confirm', nth)
        expect(normText(s.control(kind, nth))).toContain(String(served?.consequence_label))
        if (why !== null) {
          s.press(kind, 'confirm', nth)
          await tick()
          expect(normText(s.control(kind, nth))).toContain('Why is required.')
          s.type(kind, why, nth)
        }
        s.press(kind, 'cancel', nth)
        await tick()
        expect(s.posts().length).toBe(before)
        s.press(kind, 'open-confirm', nth)
        s.press(kind, 'confirm', nth)
        await tick()
        expect(s.posts().slice(before)).toEqual([[served?.endpoint, { ...served?.pins, ...(why === null ? {} : { why }), confirmed: true }]])
      }
      expect(said()).toEqual([['success', 'Decision recorded.'], ['success', 'Decision recorded.'], ['success', 'Decision recorded.']])
    })

    test('a request recorded but not delivered is reopened, without a remount, with its recorded feedback; an edited draft stays', async () => {
      const recorded = 'Add a rollback step.'
      const field = (nth = 0) => get(s.control('plan_decision', nth), n => n.type === 'textarea').props['value']
      const deliver = { ...plan('request-changes', {}, [{ ...WHY, initial: recorded }]), label: 'Deliver request' }
      const reserve = (actions: unknown[]) => { serve([item('plan_decision', actions)], detailOf(actions)) }
      reserve(PLANS)
      const s = surface(name, () => ({ ok: true, delivery: 'pending', revision_card_id: null, message: 'Recorded, not delivered yet.' }))
      s.press('plan_decision', 'open-confirm', 2)
      s.type('plan_decision', 'Add a', 2)
      reserve([...PLANS])
      expect(field(2)).toBe('Add a')
      s.type('plan_decision', recorded, 2)
      s.press('plan_decision', 'confirm', 2)
      await tick()
      await tick()
      reserve([deliver])
      s.press('plan_decision', 'open-confirm')
      expect(field()).toBe(recorded)
      s.press('plan_decision', 'confirm')
      await tick()
      expect(s.posts()).toEqual([1, 2].map(() => ['/v2/plan-decision', { ...deliver.pins, why: recorded, confirmed: true }]))
      s.press('plan_decision', 'open-confirm')
      s.type('plan_decision', 'My own words')
      reserve([{ ...deliver, inputs: [{ ...WHY, initial: 'Other words.' }] }])
      expect(field()).toBe('My own words')
    })

    test('each gate is offered once, and none when the server serves none', () => {
      serve(ITEMS, detailOf([...PLANS, PROMISE, LIMIT]))
      const count = (kind: string) => findAll(surface(name).scope(kind), n => n.props['data-kind'] === kind && String(n.props['className'] ?? '').startsWith('fc2-act')).length
      expect(['plan_decision', 'promise_approval', 'merge_only_limit'].map(count)).toEqual([3, 1, 1])
      serve([{ ...ASK, actions: [] }])
      expect(['plan_decision', 'promise_approval', 'merge_only_limit'].map(count)).toEqual([0, 0, 0])
    })
  })
}

describe('owner gate outcomes', () => {
  const open = (s: ReturnType<typeof surface>) => { s.press('plan_decision', 'open-confirm'); s.press('plan_decision', 'confirm') }

  test('a stale refusal explains itself and refreshes; another failure stays visible; neither posts again', async () => {
    for (const [status, refreshed] of [[409, true], [503, false]] as const) {
      env.notifications.length = 0
      serve(ITEMS)
      const s = surface('the Inbox', () => Promise.reject({ status, body: { detail: { code: 'x', message: 'It changed. Review it again.' } } }))
      open(s)
      await tick()
      await tick()
      expect([normText(s.control('plan_decision')).includes('It changed. Review it again.'), s.posts().length, said().length > 0]).toEqual([true, 1, refreshed])
    }
  })

  test('a pending decision cannot be posted twice, on this surface or a remounted one', async () => {
    serve(ITEMS)
    const gate = deferred<unknown>()
    const s = surface('the Inbox', () => gate.promise)
    open(s)
    s.press('plan_decision', 'confirm')
    s.draw()
    expect([s.posts().length, get(s.control('plan_decision'), byAttr('data-action', 'confirm')).props['aria-disabled']]).toEqual([1, 'true'])
    gate.resolve({ ok: true })
    await tick()
    expect(s.posts().length).toBe(1)
  })

  test('a draft survives a refresh of the same target and never reaches a changed one', () => {
    serve([ASK])
    const s = surface('the Inbox')
    s.press('promise_approval', 'open-confirm')
    s.type('promise_approval', 'My reason')
    serve([{ ...ASK }])
    expect(get(s.control('promise_approval'), n => n.type === 'textarea').props['value']).toBe('My reason')
    serve([{ ...ASK, actions: [{ ...PROMISE, pins: { ...PROMISE.pins, wait_digest: '9'.repeat(64) } }] }])
    expect([find(s.control('promise_approval'), n => n.type === 'textarea'), s.posts()]).toEqual([null, []])
  })

  test('an undelivered request warns, and its recorded feedback is posted again exactly as served', async () => {
    const recorded = 'Add a rollback step.\n'
    serve([item('plan_decision', [plan('request-changes', {}, [{ ...WHY, initial: recorded }])])])
    const s = surface('the Inbox', () => ({ ok: true, delivery: 'pending', revision_card_id: null, message: 'Recorded, not delivered yet.' }))
    open(s)
    await tick()
    expect([(s.posts()[0]?.[1] as Rec | undefined)?.['why'], said()]).toEqual([recorded, [['warning', 'Recorded, not delivered yet.']]])
  })
})

describe('owner gates beside other needs', () => {
  test('Inspector: a held plan stays decidable while a Design waits, and the Design step offers only its own decision', () => {
    serve([item('approve_design', [DESIGN], { title: 'The design' }), item('plan_decision', PLANS)], detailOf([DESIGN, ...PLANS], 'awaiting'))
    const s = surface('the Inspector')
    const kinds = findAll(s.scope(), n => String(n.props['className'] ?? '') === 'fc2-act').map(h => h.node.props['data-kind'])
    expect(kinds).toEqual(['plan_decision', 'plan_decision', 'plan_decision', 'approve_design'])
    expect(normText(get(s.scope(), byAttr('data-gate', 'plan_decision')))).toContain('Whole target of plan_decision')
  })

  test('Inspector: without an inbox read the served workstream actions are still offered', () => {
    serve([], detailOf(PLANS), { inbox: undefined })
    const s = surface('the Inspector')
    expect([s.control('plan_decision', 2) !== undefined, normText(s.scope()).includes('Nothing needed from you')]).toEqual([true, false])
  })

  test('Sidebar: approving or cancelling a promise leaves the question and its reply draft usable', () => {
    serve([ASK])
    const s = surface('the Sidebar')
    fire(find(s.scope(), byAttr('data-action', 'toggle-item')))
    s.press('promise_approval', 'open-confirm')
    s.press('promise_approval', 'cancel')
    expect([find(s.scope(), byAttr('data-action', 'draft-response')) !== null, normText(s.scope()).includes('May it change?'), s.posts()]).toEqual([true, true, []])
  })
})
