// The owner's direct Plan and Merge-only decisions from the Inbox, the Sidebar and the Inspector: each posts
// exactly its served pins, inputs and `confirmed: true` after an explicit Confirm, whatever the host's decision-host
// report says, and shows its served outcome.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { Mounted, QueryResult } from './harness'
import { askRows, atLocation, byAttr, deferred, env, find, findAll, fire, get, mountArea, mountAreas, normText, servedSpines, tick, toggleAsk } from './harness'

type Rec = Record<string, unknown>
const WS = 'acme-svc-ledger'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const CAPS = ['v2_question', 'v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_repos', 'v2_trail', 'v2_workstreams', 'decide']
const NO_OWNER = { state: 'experimental', reason: 'x', owner_input: false, review: false, edit_in_place: false, driver: false }
const STATUS = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null, decision_support: { desktop: NO_OWNER } }
const TAXONOMY = { version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [{ code: 'plan_decision', label: 'Plan approval' }], phases: [], stages: [], workstream_statuses: [] }
const TRAIL = { items: [], next_cursor: null, has_more: false, total_count: 0, facets: {} }
const WHY = { name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000, initial: null }
const act = (kind: string, endpoint: string, label: string, pins: Rec, inputs: unknown[]) => ({
  kind, label, consequence_label: `${label} for exactly this target.`, enabled: true, disabled_reason: null, endpoint, method: 'POST', pins, inputs,
  confirmation: 'confirm', accepts_idempotency_key: false,
})
const plan = (option: string, label: string) => act('decide', '/v2/decide', label, {
  stream: WS, question: 'e_bb1234567890', digest: 'a'.repeat(64), option }, [{ ...WHY, name: 'note', label: 'Note', required: option === 'change_plan' }])
const PLANS = [plan('approve_plan', 'Approve plan'), { ...plan('hold_plan', 'Hold'), still_waits: true }, plan('change_plan', 'Request changes')]
const PENDING = 'Request recorded. Delivery to Define is pending.'
const LIMIT = act('decide', '/v2/decide', 'Grant one more', { stream: WS, question: 'e_cc1234567890', digest: 'f'.repeat(64), option: 'grant' }, [{ ...WHY, name: 'note', label: 'Note', required: false }])
const DESIGN = act('decide', '/v2/decide', 'Approve design', { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'approve_design' }, [{ ...WHY, name: 'note', label: 'Note', required: false }])
const item = (kind: string, actions: unknown[], o: Rec = {}) => ({
  id: `${kind}-1`, kind, needs_you: true, lane: 'needs_you', lane_reason: null, title: `The ${kind}`, sentence: 'It waits for you.', context: `Whole target of ${kind}`,
  workstream: WS, unit_key: null, repo: 'acme-svc', card_id: 't_x', created_ms: null, deep_link: '', in_session: null, actions, ...o,
})
const ITEMS = [item('plan_decision', PLANS), item('merge_only_limit', [LIMIT], { intervention: { headline: 'One more?', why: 'At the cap.', type: 'decision', responses: [], options: [], answer: null } })]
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
  gate = Promise.resolve()
  failing = []
  env.notifications.length = 0
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => {
    if (o.queryKey[3] === 'question') return o.queryKey.includes('e_cc1234567890') ? ok(ITEMS[1]) : questionRead
    const data = answers[String(o.queryKey[2])]
    return data === undefined ? LOADING : ok(data)
  } }
})
afterEach(() => { env.queryData = {}; env.navigations.length = 0 })

/** What a `GET` of `path` answers: the served fixture of its query. */
const read = (path: string): unknown => {
  const [, name = '', id] = /^\/(?:v2\/)?(?:meta\/)?([a-z]+)(\/[^/?]+)?/.exec(path) ?? []
  return answers[name === 'workstreams' && id !== undefined ? 'workstream' : name] ?? {}
}
let gate: Promise<unknown> = Promise.resolve()
let failing: readonly string[] = []
/** A read once `gate` opens: what is served then, or a failure for the paths in `failing`. */
const answer = async (path: string): Promise<unknown> => {
  await gate
  if (failing.some(name => new RegExp(`^/(v2/)?${name}`).test(path))) throw new Error('503: down')
  return read(path)
}
/** Run every query of the last render once, as an invalidation of `m`'s host client does. */
const refetch = (): Promise<void> => {
  const active = new Map(env.queries.filter(q => q.enabled && q.key[1] === 'v2').map(q => [JSON.stringify(q.key), q]))
  return Promise.all([...active.values()].map(q => Promise.resolve(q.fn?.({} as never)).catch(() => undefined))).then(() => undefined)
}
const refetches = (m: Mounted): void => { Object.assign(m.client, { invalidateQueries: refetch }) }
const fill = (form: unknown, value: string) => { (get(form, n => n.type === 'textarea').props['onChange'] as (e: unknown) => void)({ target: { value } }) }
const settle = async () => { for (let i = 0; i < 5; i++) await tick() }

const INBOX = '#/factonio?tab=work'
const INSPECT = `#/factonio?tab=work&ws=${WS}`
const SURFACES = { 'the Inbox': ['page', INBOX], 'the Sidebar': ['pane', INBOX], 'the Inspector': ['page', INSPECT] } as const

/** One mounted surface: `draw` renders it, `press` a control of `label`'s action, `type` its open field. */
function surface(name: keyof typeof SURFACES, rest: (path: string) => unknown = () => ({ ok: true })) {
  const [area, hash] = SURFACES[name]
  const m: Mounted = mountArea(area, { focused: null, rest: (p, o) => (o?.method === 'POST' ? rest(p) : answer(p)) })
  refetches(m)
  // The Work tab shows one selected item, the sidebar one open review: the one that offers `kind`.
  const offers = (kind: string) => `${kind === 'decide' ? 'decision' : kind}-1`
  const at = (kind: string) => (name === 'the Inbox' ? `${hash}&item=${offers(kind)}` : hash)
  const draw = (kind = 'plan_decision'): unknown => atLocation(at(kind), () => {
    const row = askRows(m.render()).find(r => r.props['data-id'] === offers(kind))
    if (row?.props['data-open'] === 'false') toggleAsk(m, offers(kind))
    return m.render()
  })
  const scope = (kind?: string): unknown => {
    const tree = draw(kind)
    return name === 'the Inspector' ? get(tree, n => String(n.props['className'] ?? '') === 'fc2-inspector', 'Inspector') : tree
  }
  const control = (kind: string, nth = 0) => findAll(scope(kind), n => n.props['data-kind'] === 'decide' && (kind === 'decide' || normText(n).includes('Grant one more') === (kind === 'merge_only_limit')) && String(n.props['className'] ?? '').split(' ').includes('fc2-act'))[nth]?.node
  const press = (kind: string, action: string, nth = 0) => { fire(find(control(kind, nth), byAttr('data-action', action))) }
  const type = (kind: string, value: string, nth = 0) => {
    ;(get(control(kind, nth), n => n.type === 'textarea', 'field').props['onChange'] as (e: unknown) => void)({ target: { value } })
  }
  const posts = () => m.posts().filter(p => p.path.startsWith('/v2/') && p.path !== '/v2/refresh').map(p => [p.path, p.opts?.body])
  return { m, draw, scope, control, press, type, posts }
}
const said = () => env.notifications.map(n => [(n as Rec)['kind'], (n as Rec)['message']])

const pins = { stream: WS, question: 'e_0123456789ab', digest: 'f'.repeat(64) }
const options = [
  { id: 'keep', label: 'Keep <i>limit</i>', consequence: 'Work waits.', recommended: true },
  { id: 'raise', label: 'Raise it', consequence: 'Work resumes.', recommended: false },
]
const choices = options.map(o => ({ ...act('decide', '/v2/decide', o.label, { ...pins, option: o.id }, [{ ...WHY, name: 'note', label: 'Note', required: false }]), consequence_label: o.consequence }))
const brief = {
  type: 'decision', provenance: 'projected', unavailable_reason: null, headline: 'Which limit?', why: 'Blocked: tests', who_can_act: 'The owner.',
  options, recommendation: null, condition: null, parked: null, replies_since: 0, message_clipped: false, request_key: null, responses: [],
}
const question = item('decision', choices, { card_id: null, context: null, intervention: brief })
const answered = { ...question, actions: [], needs_you: false, sentence: 'The asking session was notified.', intervention: { ...brief, answer: { option_id: 'raise', label: 'Raise it' } } }
let questionRead: QueryResult

const attrs = { question: pins.question, title: 'FORGED', why: 'FORGED', label: 'FORGED', endpoint: '/FORGED', recommended: 'raise', cmd: 'FORGED' }
const buttons = (tree: unknown) => findAll(tree, n => n.type === 'button')
const chat = (readout: QueryResult = ok(question)) => {
  questionRead = readout
  serve([question])
  return mountArea('decision', { attrs })
}
const confirmRaise = (m: Mounted) => {
  fire(findAll(m.render(), byAttr('data-action', 'open-confirm'))[1] ?? null)
  fire(find(m.render(), byAttr('data-action', 'confirm')))
}

describe('::decision', () => {
  test('a blocker with no worker options opens the decision served for it', () => {
    const go = { ...choices[0], pins: { ...pins, option: 'go_on' }, label: 'Go on', consequence_label: 'Resume only this Card.' }
    const stop = item('reply_blocked', [go], { intervention: { ...brief, type: 'blocker', options: [], headline: 'Disk full.' } })
    questionRead = ok(stop)
    serve([stop])
    const m = mountArea('page')
    const c = atLocation(`${INBOX}&item=reply_blocked-1`, m.render)
    expect(findAll(c, byAttr('data-action', 'open-confirm')).map(b => normText(b.node))).toEqual(['Go on'])
    expect(normText(c)).toContain('Resume only this Card.')
  })

  test('an unconfirmed end is never a success: nothing can be sent until a fresh read succeeds', async () => {
    const worker = { ...question, kind: 'reply_blocked', id: 'reply_blocked-1', card_id: 't_a' }
    serve([worker])
    questionRead = ok(worker)
    const m = mountArea('page', { rest: () => { throw new Error('503: offline') } })
    const draw = () => atLocation(`${INBOX}&item=reply_blocked-1`, m.render)
    fire(find(draw(), byAttr('data-action', 'open-confirm')))
    fire(find(draw(), byAttr('data-action', 'confirm')))
    await settle()
    let checks = 0
    questionRead = { ...ok(worker), isError: true, error: new Error('503: offline'), refetch: () => { checks++ } }
    expect(findAll(draw(), byAttr('data-action', 'open-confirm'))).toEqual([])
    expect(normText(draw())).toContain('could not confirm whether')
    fire(find(draw(), byAttr('data-action', 'check-answer')))
    expect(checks).toBe(1)
    questionRead = ok({ ...answered, kind: worker.kind, card_id: worker.card_id })
    expect(normText(draw())).toContain('Recorded answer: Raise it')
    expect(findAll(draw(), byAttr('data-action', 'open-confirm'))).toEqual([])
    expect(m.posts()).toHaveLength(1)
  })

  test('the worker row offers no answer until opened and posts only from the card', async () => {
    const worker = { ...question, kind: 'reply_blocked', id: 'reply_blocked-1', card_id: 't_a' }
    questionRead = ok(worker)
    serve([worker])
    const m = mountArea('pane', { focused: null })
    const row = () => askRows(m.render()).find(r => r.props['data-id'] === worker.id)
    expect(row()?.props['data-open']).toBe('false')
    expect(findAll(row(), byAttr('data-kind', 'decide'))).toHaveLength(0)
    expect(m.focusLog.some(f => f.includes('decide'))).toBe(false)
    toggleAsk(m, worker.id)
    const card = get(row(), byAttr('aria-label', 'Owner question'))
    expect(buttons(card).map(b => normText(b.node))).toEqual(options.map(o => o.label))
    expect(findAll(row(), byAttr('data-action', 'open-confirm'))).toHaveLength(2)
    expect(m.posts()).toEqual([])
    confirmRaise(m)
    await settle()
    expect(m.posts().map(p => p.opts?.body)).toEqual([{ ...pins, option: 'raise', confirmed: true }])
  })

  test('a saved choice keeps its delivery message through a failed read and only rechecks', async () => {
    const message = 'The worker waits for a compatible version.'
    serve([question])
    questionRead = ok(question)
    const m = mountArea('decision', { attrs, rest: () => ({ decision_id: 'e_998877665544', delivery: 'pending', message }) })
    confirmRaise(m)
    await settle()
    let checks = 0
    questionRead = { ...ok(question), isError: true, error: new Error('offline'), refetch: () => { checks++ } }
    for (const text of ['Answer recorded: Raise it', message]) expect(normText(m.render())).toContain(text)
    expect(buttons(m.render()).map(b => normText(b.node))).toEqual(['Check again'])
    fire(find(m.render(), byAttr('data-action', 'check-answer')))
    expect(checks).toBe(1)
    for (const sentence of [message, 'The Card no longer waits for this answer.']) {
      questionRead = ok({ ...answered, sentence })
      expect(normText(m.render())).toContain(`You chose: Raise it. ${sentence}`)
      expect(buttons(m.render())).toHaveLength(0)
    }
    expect(m.posts()).toHaveLength(1)
  })

  for (const message of ['The question was replaced.', 'The Card no longer waits.']) {
    test(`a failed check preserves the refusal across navigation: ${message}`, async () => {
      serve([question])
      questionRead = ok(question)
      const [m, other] = mountAreas(['page', 'page'], { rest: () => Promise.reject({ status: 409, body: { detail: { code: 'conflict', message } } }) }) as [Mounted, Mounted]
      const page = (view: Mounted) => atLocation(`${INBOX}&item=decision-1`, view.render)
      fire(find(page(m), byAttr('data-action', 'open-confirm')))
      fire(find(page(m), byAttr('data-action', 'confirm')))
      await settle()
      serve([])
      questionRead = { isError: true, error: new Error('503: offline') }
      for (const view of [m, other]) {
        const result = get(page(view), byAttr('data-part', 'question-result'))
        expect(normText(result)).toContain(message)
        expect(buttons(result).map(b => normText(b.node))).toEqual(['Check again'])
        expect(find(page(view), byAttr('data-action', 'open-confirm'))).toBeNull()
      }
      questionRead = ok({ ...question, actions: [], needs_you: false, sentence: 'Question withdrawn.' })
      expect(normText(page(other))).toContain('Question withdrawn.')
      expect(m.posts()).toHaveLength(1)
    })
  }

  test('a replacement owns the row and its later receipt, never the older refusal', async () => {
    questionRead = ok(question)
    serve([question])
    const m = mountArea('page', { rest: () => Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'Old refusal.' } } }) })
    const page = () => atLocation(`${INBOX}&item=decision-1`, m.render)
    fire(find(page(), byAttr('data-action', 'open-confirm')))
    fire(find(page(), byAttr('data-action', 'confirm')))
    await settle()
    questionRead = { isError: true, error: new Error('offline') }
    expect(normText(page())).toContain('Old refusal.')
    const id = 'e_3456789abcde'
    const next = { ...question, actions: choices.map(a => ({ ...a, pins: { ...a.pins, question: id } })), intervention: { ...brief, headline: 'Newer?' } }
    const base = env.queryData['v2'] as (o: UseQueryOptions<unknown>) => QueryResult
    env.queryData['v2'] = o => o.queryKey.includes(id) ? ok(next) : base(o)
    serve([next])
    expect(normText(page())).toContain('Newer?')
    expect(normText(page())).not.toContain('Old refusal.')
    serve([])
    env.queryData['v2'] = o => o.queryKey.includes(id) ? ok(answered) : base(o)
    expect(normText(page())).toContain('Recorded answer: Raise it')
    expect(normText(page())).not.toContain('Old refusal.')
  })

  for (const saved of [false, true]) test(`only the immediate replacement names the earlier ${saved ? 'saved choice' : 'refusal'}`, async () => {
    const message = saved ? 'The Card no longer waits.' : 'The question was withdrawn.'
    const worker = { ...question, kind: 'reply_blocked', id: 'reply_blocked-1', card_id: 't_a' }
    serve([worker])
    questionRead = ok(worker)
    const [m, returned] = mountAreas(['page', 'page'], { rest: (path, opts) => {
      if (opts?.method !== 'POST') return read(path)
      if (saved) return { decision_id: 'e_123456789abc', message, delivery: 'refused' }
      throw { status: 409, body: { detail: { code: 'conflict', message } } }
    } }) as [Mounted, Mounted]
    const page = (view = m) => atLocation(`${INBOX}&item=${worker.id}`, view.render)
    fire(findAll(page(), byAttr('data-action', 'open-confirm'))[1] ?? null)
    fire(find(page(), byAttr('data-action', 'confirm')))
    await settle()
    const refresh = async (rows: unknown[]) => {
      serve(rows)
      const inbox = env.queries.find(q => q.key[2] === 'inbox' && q.key[3] === 'global')
      if (!inbox) throw new Error('Inbox missing')
      await inbox.fn({} as never)
    }
    for (const [id, headline] of [['e_aaaaaaaaaaaa', 'Second?'], ['e_bbbbbbbbbbbb', 'Third?']] as const) {
      const next = { ...worker, actions: choices.map(a => ({ ...a, pins: { ...a.pins, question: id } })), intervention: { ...brief, headline } }
      questionRead = ok(next)
      await refresh([next])
      const card = get(page(), byAttr('aria-label', 'Owner question'))
      expect(normText(card)).toContain(headline)
      expect(findAll(card, byAttr('data-action', 'open-confirm'))).toHaveLength(2)
      const notice = `Earlier question: ${saved ? 'Answer recorded: Raise it.' : 'Your answer was not sent.'} ${message}`
      if (headline === 'Second?') {
        expect(normText(card)).toContain(notice)
        expect(normText(card).indexOf(notice)).toBeLessThan(normText(card).indexOf(headline))
      } else expect(normText(card)).not.toContain('Earlier question:')
    }
    await refresh([])
    questionRead = { isError: true, error: new Error('offline') }
    expect(normText(page(returned))).not.toContain(message)
    expect(m.posts()).toHaveLength(1)
  })

  test('withheld choices after refusal beat the stale list until a fresh check', async () => {
    serve([question])
    questionRead = ok(question)
    const m = mountArea('decision', { attrs, rest: () => Promise.reject(new Error('409: stale')) })
    confirmRaise(m)
    await settle()
    let checks = 0
    const reason = 'Only the owner can answer this question.'
    questionRead = { ...ok({ ...question, actions: choices.map(a => ({ ...a, enabled: false, disabled_reason: reason })) }), refetch: () => { checks++ } }
    expect(normText(m.render()).split(reason)).toHaveLength(2)
    expect(buttons(m.render()).map(b => normText(b.node))).toEqual(['Check again'])
    fire(find(m.render(), byAttr('data-action', 'check-answer')))
    expect(checks).toBe(1)
    expect(find(m.render(), byAttr('data-action', 'open-confirm'))).toBeNull()
    questionRead = ok(question)
    expect(buttons(m.render()).map(b => normText(b.node))).toEqual(options.map(o => o.label))
    expect(m.posts()).toHaveLength(1)
  })

  test('loading does not offer a choice', () => {
    const tree = chat(LOADING).render()
    expect(normText(tree)).toContain('Loading question')
    expect(buttons(tree)).toHaveLength(0)
  })
  test('open uses only the id; served order, recommendation, consequences and pins, no transcript text', async () => {
    const m = chat()
    const tree = m.render()
    const readOne = env.queries.find(q => q.key[3] === 'question')
    await readOne?.fn({} as never)
    expect(m.rests.map(r => r.path)).toEqual([`/v2/questions/${pins.question}`])
    expect(normText(tree)).not.toContain('FORGED')
    for (const text of ['Which limit?', 'Blocked: tests', 'Work waits.', 'Work resumes.', 'Recommended']) expect(normText(tree)).toContain(text)
    expect(buttons(tree).map(b => normText(b.node))).toEqual(options.map(o => o.label))
    expect(buttons(tree)[0]?.node.props['aria-label']).toContain('Recommended')
    expect(buttons(tree)[1]?.node.props['aria-label']).toBeUndefined()
    confirmRaise(m)
    expect(m.posts().map(p => [p.path, p.opts?.body])).toEqual([['/v2/decide', { ...pins, option: 'raise', confirmed: true }]])
  })
  test('invalid ids mount no queries and send nothing', () => {
    for (const id of ['', 'e_123', 'e_0123456789ag', `${pins.question}/x`, `${pins.question}\n`, `${pins.question}?a=1`]) {
      const m = mountArea('decision', { attrs: { question: id } })
      expect(normText(m.render())).toBe('This question is not available here.')
      expect(env.queries).toHaveLength(0)
      expect(m.rests).toHaveLength(0)
    }
  })
  test('unknown or foreign id has no controls, even with cached data', () => {
    const tree = chat({ data: question, isError: true, error: { status: 404, body: {} } }).render()
    expect(normText(tree)).toBe('This question is not available here.')
    expect(buttons(tree)).toHaveLength(0)
  })
  test('an older server is not probed', () => {
    const m = chat()
    answers['status'] = { ...STATUS, capabilities: ['v2_inbox'] }
    expect(normText(m.render())).toContain('newer Factonio')
    expect(env.queries.some(q => q.enabled && q.key[3] === 'question')).toBe(false)
  })
  test('unreachable server hides even a cached offer', () => {
    const tree = chat({ data: question, isError: true, error: new Error() }).render()
    expect(normText(tree)).toContain('could not be reached')
    expect(buttons(tree).map(b => normText(b.node))).toEqual(['Check again'])
  })
  test('paused Workstream still takes answers', () => {
    const tree = chat(ok({ ...question, sentence: 'Workstream paused. Delivery waits.' })).render()
    expect(normText(tree)).toContain('paused. Delivery waits.')
    expect(buttons(tree)).toHaveLength(2)
  })
  for (const reason of ['Question withdrawn.', 'Workstream finished.', 'The facts changed.']) {
    test(reason, () => {
      const tree = chat(ok({ ...question, needs_you: false, sentence: reason, actions: [] })).render()
      expect(normText(tree)).toContain(reason)
      expect(buttons(tree)).toHaveLength(0)
    })
  }
  test('a reply about anything but this question offers nothing', () => {
    const others = [
      { ...question, kind: 'plan_decision' },
      { ...question, workstream: 'another' },
      { ...question, actions: choices.map(c => ({ ...c, pins: { ...c.pins, question: 'e_aaaaaaaaaaaa' } })) },
      { ...question, actions: choices.map(c => ({ ...c, kind: 'plan_decision' })) },
      { ...question, actions: choices.map((c, i) => i === 0 ? c : { ...c, pins: { ...c.pins, question: 'e_aaaaaaaaaaaa' } }) },
    ]
    for (const other of others) {
      const tree = chat(ok(other)).render()
      expect(normText(tree)).toBe('This question is not available here.')
      expect(buttons(tree)).toHaveLength(0)
    }
  })
  test('a settled question offers nothing, even when the reply still carries its options', () => {
    const withdrawn = { ...question, needs_you: false, sentence: 'Question withdrawn.' }
    for (const [settled, says] of [[{ ...answered, needs_you: true, actions: choices }, 'Recorded answer: Raise it.'], [withdrawn, 'Question withdrawn.']] as const) {
      const tree = chat(ok(settled)).render()
      expect(buttons(tree)).toHaveLength(0)
      expect(normText(tree)).toContain(says)
    }
  })
  test('answered elsewhere replaces the open question on a live read', () => {
    const m = chat()
    expect(buttons(m.render())).toHaveLength(2)
    questionRead = ok(answered)
    expect(normText(m.render())).toContain('Recorded answer: Raise it. The asking session was notified.')
    expect(buttons(m.render())).toHaveLength(0)
    expect(m.posts()).toHaveLength(0)
  })
  test('being recorded locks every copy; answered here stays in all four places after leaving the queue', async () => {
    serve([question])
    questionRead = ok(question)
    const wait = deferred<unknown>()
    const [card, pane, inbox, inspector] = mountAreas(['decision', 'pane', 'page', 'page'], { attrs, rest: () => wait.promise }) as [Mounted, Mounted, Mounted, Mounted]
    const views = () => [card.render(), pane.render(), atLocation(`${INBOX}&item=decision-1`, inbox.render), atLocation(INSPECT, inspector.render)]
    views()
    toggleAsk(pane, 'decision-1')
    for (const view of views()) expect(normText(view)).toContain('Which limit?')
    const capture = get(card.render(), byAttr('aria-label', 'Owner question')).props['onClickCapture'] as (e: unknown) => void
    capture({ target: { closest: () => true } })
    confirmRaise(card)
    for (const view of views()) expect(normText(view)).toContain('Recording your answer')
    const sends = buttons(card.render()).filter(b => b.node.props['data-action'] !== 'cancel')
    expect(sends.map(b => b.node.props['aria-disabled'])).toEqual(['true', 'true'])
    wait.resolve({ ok: true, message: 'Decision recorded.' })
    await settle()
    questionRead = ok(answered)
    serve([])
    for (const view of views()) {
      expect(normText(view)).toContain('You chose: Raise it. The asking session was notified.')
      expect(find(view, byAttr('data-kind', 'decide'))).toBeNull()
    }
    expect(card.focusLog.at(-1)).toContain('You chose: Raise it. The asking session was notified.')
    expect(card.posts().filter(p => p.path === '/v2/decide')).toHaveLength(1)
  })
  for (const [status, after, message] of [[409, ok(question), 'No answer was recorded'], [503, ok(answered), 'Recorded answer: Raise it'], [503, { isError: true }, 'could not confirm whether']] as const) {
    test(`failed press checks again: ${message}`, async () => {
      serve([question])
      questionRead = ok(question)
      const m = mountArea('decision', { attrs, rest: () => { throw new Error(`${status}: refused`) } })
      confirmRaise(m)
      const key = () => env.queries.find(q => q.key[3] === 'question')?.key
      const before = key()
      await settle()
      questionRead = LOADING
      expect(buttons(m.render())).toHaveLength(0)
      expect(key()).not.toEqual(before)
      questionRead = after
      expect(normText(m.render())).toContain(message)
      expect(m.posts()).toHaveLength(1)
    })
  }
})

for (const name of Object.keys(SURFACES) as (keyof typeof SURFACES)[]) {
  describe(`owner gates in ${name}`, () => {
    for (const [headline, why, terms] of [
      ['Repairs stopped for u1. What should happen next?', 'The parser still drops rows. Recommendation: replace the reader.', [
        ['complete_fix', 'One more Build', 'Start one Build with the complete fix inventory.'],
        ['different_approach', 'Try another approach', 'Start one amendment. Build waits until the amendment is done.'],
        ['spec_conflict', 'Change the request', 'Start one amendment. Build waits until the amendment is done.'],
        ['verification_problem', 'Fix the check', 'Start no Card. Verification needs attention instead of another Build.'],
      ]],
      ['Approve this change to the promised behaviour?', 'Proposed promise: keep every row.', [
        ['approve_promise', 'Approve the change', 'Resume this amendment and allow exactly the promise shown.'],
        ['keep_promise', 'Keep the original promise', 'Send this amendment back to restore the original Goals and Non-goals.'],
      ]],
    ] as const) {
      test(`${headline} shows the served choices and posts the chosen direction once`, async () => {
        const offered = terms.map(([id, label, consequence], index) => ({ id, label, consequence, recommended: index === 1 }))
        const actions = offered.map(o => ({ ...choices[0], pins: { ...pins, option: o.id }, label: o.label, consequence_label: o.consequence }))
        const row = { ...question, title: headline, actions, intervention: { ...brief, headline, why, options: offered } }
        questionRead = ok(row)
        serve([row])
        const s = surface(name, () => ({ ok: true, decision_id: 'e_123456789abc', message: 'Decision recorded.' }))
        const screen = normText(s.scope('decide'))
        for (const text of [headline, why, 'Recommended']) expect(screen).toContain(text)
        for (const [nth, option] of offered.entries()) {
          expect(normText(s.control('decide', nth))).toContain(option.label)
          s.press('decide', 'open-confirm', nth)
          expect(normText(s.control('decide', nth))).toContain(option.consequence)
          s.press('decide', 'cancel', nth)
        }
        expect(s.posts()).toEqual([])
        s.press('decide', 'open-confirm', 1)
        s.type('decide', 'Preserve every row.', 1)
        s.press('decide', 'confirm', 1)
        await tick()
        expect(s.posts()).toEqual([['/v2/decide', { ...pins, option: terms[1][0], note: 'Preserve every row.', confirmed: true }]])
      })
    }

    test('a question shows literal text and the recommendation, but lets the owner choose another option', async () => {
      questionRead = ok(question)
      serve([question])
      const s = surface(name, () => ({ ok: true, decision_id: 'e_123456789abc', message: 'Decision recorded.' }))
      expect(normText(s.scope('decide'))).toContain('Keep <i>limit</i>')
      expect(normText(s.scope('decide'))).toContain('Recommended')
      s.press('decide', 'open-confirm', 1)
      s.type('decide', 'Just once.', 1)
      expect(s.posts()).toEqual([])
      s.press('decide', 'confirm', 1)
      await tick()
      expect(s.posts()).toEqual([['/v2/decide', { ...pins, option: 'raise', note: 'Just once.', confirmed: true }]])
      questionRead = ok(answered)
      serve([])
      expect(normText(s.scope('decide'))).toContain('You chose: Raise it. The asking session was notified.')
    })

    test('opening, typing and Cancel send nothing; Confirm posts exactly the served pins, the input and true', async () => {
      serve(ITEMS, detailOf([...PLANS, LIMIT]))
      const s = surface(name, () => ({ ok: true, decision_id: 'd_9', message: 'Decision recorded.' }))
      for (const [kind, nth, served, why] of [['plan_decision', 1, PLANS[1], null], ['merge_only_limit', 0, LIMIT, 'One more.']] as const) {
        const before = s.posts().length
        s.press(kind, 'open-confirm', nth)
        expect(normText(s.control(kind, nth))).toContain(String(served?.consequence_label))
        if (why !== null) s.type(kind, why, nth)
        s.press(kind, 'cancel', nth)
        await tick()
        expect(s.posts().length).toBe(before)
        s.press(kind, 'open-confirm', nth)
        if (why !== null) s.type(kind, why, nth)
        s.press(kind, 'confirm', nth)
        await tick()
        expect(s.posts().slice(before)).toEqual([[served?.endpoint, { ...served?.pins, ...(why === null ? {} : { note: why }), confirmed: true }]])
      }
      expect(said()).toEqual([['success', 'Hold · Decision recorded. (d_9)'], ['success', 'Grant one more · Decision recorded. (d_9)']])
    })

    test('a request recorded but not delivered keeps its receipt without a second post; an edited draft stays', async () => {
      const recorded = 'Add a rollback step.'
      const field = (nth = 0) => get(s.control('plan_decision', nth), n => n.type === 'textarea').props['value']
      const pending = `${PENDING} (e_123456789abc)`
      const reserve = (actions: unknown[]) => { serve([item('plan_decision', actions)], detailOf(actions)) }
      reserve(PLANS)
      const s = surface(name, () => ({ ok: true, decision_id: 'e_123456789abc', delivery: 'pending', message: PENDING }))
      s.press('plan_decision', 'open-confirm', 2)
      s.type('plan_decision', 'Add a', 2)
      reserve([...PLANS])
      expect(field(2)).toBe('Add a')
      s.type('plan_decision', recorded, 2)
      const slow = deferred<void>()
      gate = slow.promise
      s.press('plan_decision', 'confirm', 2)
      await tick()
      const [approve, , request] = [0, 1, 2].map(nth => s.control('plan_decision', nth))
      expect([normText(request), normText(approve).includes('was recorded for this decision')]).toEqual([`${pending}; refreshing\u2026`, true])
      reserve([])
      slow.resolve()
      await settle()
      expect(s.posts()).toEqual([['/v2/decide', { ...PLANS[2]?.pins, note: recorded, confirmed: true }]])
      expect(s.control('plan_decision')).toBeUndefined()
    })

    test('each gate is offered once, and none when the server serves none', () => {
      serve(ITEMS, detailOf([...PLANS, LIMIT]))
      const count = (kind: string) => findAll(surface(name).scope(kind), n => n.props['data-kind'] === 'decide' && (kind === 'decide' || normText(n).includes('Grant one more') === (kind === 'merge_only_limit')) && String(n.props['className'] ?? '').startsWith('fc2-act')).length
      expect(['plan_decision', 'merge_only_limit'].map(count)).toEqual([3, 1])
      serve([])
      expect(['plan_decision', 'merge_only_limit'].map(count)).toEqual([0, 0])
    })
  })
}

describe('a plan decision in Work and the sidebar', () => {
  /** The Work page and the sidebar over one context, as the owner sees both; `choose` confirms the plan's `nth` choice. */
  const both = (nth: number, result: unknown) => {
    serve([item('plan_decision', PLANS)], detailOf(PLANS), { status: { ...STATUS, attention: { need_you_count: 1, running_count: 0, preview: [], outside_need_you_count: null } } })
    const [page, pane] = mountAreas(['page', 'pane'], { focused: null, rest: (p, o) => (o?.method === 'POST' ? result : answer(p)) }) as [Mounted, Mounted]
    refetches(page)
    const slow = deferred<void>()
    const work = () => atLocation(`${INBOX}&item=plan_decision-1`, () => { page.render(); return page.render() })
    const control = (i: number) => findAll(work(), n => n.props['data-kind'] === 'decide' && String(n.props['className'] ?? '').split(' ').includes('fc2-act'))[i]?.node
    const press = (i: number, act: string) => { fire(find(control(i), byAttr('data-action', act))) }
    const counts = () => {
      pane.render()
      const rail = pane.render()
      const tree = work()
      const said = (hit: ReturnType<typeof find>) => (hit === null ? null : normText(hit.node))
      return [said(find(tree, byAttr('data-badge', 'need-you'))), said(find(tree, byAttr('id', 'fc2-wk-need'))), said(find(rail, byAttr('data-value', 'global')))]
    }
    const before = counts()
    gate = slow.promise
    press(nth, 'open-confirm')
    if (nth === 2) fill(control(nth), 'Add a rollback step.')
    press(nth, 'confirm')
    const choices = () => page.posts().filter(p => p.path === '/v2/decide').map(p => (p.opts?.body as Rec | undefined)?.['option'])
    const fail = async (...paths: string[]) => {
      failing = paths
      slow.resolve()
      await settle()
    }
    return { control, press, counts, before, choices, fail }
  }

  test('Hold keeps the badge, the heading and All chats at one through a slow and a failed refresh; Approve lowers each', async () => {
    for (const [nth, after] of [[1, ['1', 'Needs you \u00b7 1', 'All chats 1']], [0, [null, 'Needs you \u00b7 0', 'All chats']]] as const) {
      const s = both(nth, { ok: true, decision_id: 'e_123456789abc', message: 'Decision recorded.' })
      expect(s.before).toEqual(['1', 'Needs you \u00b7 1', 'All chats 1'])
      await settle()
      expect([s.counts(), normText(s.control(nth))]).toEqual([[...after], 'Decision recorded. (e_123456789abc); refreshing\u2026'])
      await s.fail('inbox', 'status')
      expect(s.counts()).toEqual([...after])
      expect(normText(s.control(nth))).toContain('the refresh failed')
    }
  })

  test('an undelivered request says its refresh failed, offers only Refresh and sends nothing more', async () => {
    const s = both(2, { ok: true, decision_id: 'e_123456789abc', delivery: 'pending', message: PENDING })
    await settle()
    await s.fail('inbox')
    const [approve, hold, request] = [0, 1, 2].map(s.control)
    expect(normText(request)).toBe('Request recorded. Delivery to Define is pending. (e_123456789abc), but the refresh failed, so what is shown here may be out of date. Refresh')
    for (const other of [approve, hold]) expect([find(other, byAttr('data-action', 'open-confirm')), find(other, byAttr('disabled', true)) !== null]).toEqual([null, true])
    s.press(2, 'recheck-recorded')
    expect([normText(s.control(2)), s.choices()]).toEqual(['Request recorded. Delivery to Define is pending. (e_123456789abc); refreshing\u2026', ['change_plan']])
  })
})

test('Change plan sits by Define without an ask, requires a note and confirms the version shown', async () => {
  const target = { workstream: WS, version: 'b'.repeat(64) }
  const change = act('change_plan', '/v2/plan/change', 'Change plan', target, PLANS[2]!.inputs)
  const show = (actions: unknown[]) => { serve([], { ...detailOf(actions), needs_you_count: 0, status: 'in_progress', tone: 'info',
    framing_steps: [{ phase: 'define', status: 'done', label: 'Define', need: null }],
    work_view: { open: [], planned: [], done: [], item_ids: [], uncertain: null } }) }
  show([change])
  const s = surface('the Inspector', () => ({ ok: true, decision_id: 'e_123456789abc', delivery: 'pending', message: PENDING }))
  const control = () => get(get(s.scope(), byAttr('data-section', 'define')), byAttr('data-kind', 'change_plan'))
  const press = (action: string) => { fire(find(control(), byAttr('data-action', action))) }
  expect(normText(s.scope())).toContain('Nothing needed from you')
  expect(findAll(s.scope(), byAttr('data-kind', 'change_plan'))).toHaveLength(1)
  press('open-confirm')
  expect(normText(control())).toContain(change.consequence_label)
  press('confirm')
  await settle()
  expect(normText(control())).toContain('Note is required.')
  fill(control(), 'Make it nine.')
  expect(s.posts()).toEqual([])
  press('confirm')
  await settle()
  expect(s.posts()).toEqual([[change.endpoint, { ...target, note: 'Make it nine.', confirmed: true }]])
  expect(said()).toContainEqual(['warning', `Change plan · ${PENDING} (e_123456789abc)`])
  show([])
  expect(findAll(s.scope(), byAttr('data-kind', 'change_plan'))).toHaveLength(0)
})

describe('a plan receipt with its decision', () => {
  const ID = 'e_a41bc51e80d2'
  const STALE = ', but the refresh failed, so what is shown here may be out of date.'
  const posted = (s: ReturnType<typeof surface>) => s.posts().length
  /** `nth` choice confirmed in the Inspector, whose reads wait until `end`. */
  const confirmed = async (nth: number, served: Rec) => {
    serve([item('plan_decision', PLANS)], detailOf(PLANS))
    const s = surface('the Inspector', () => ({ ok: true, workstream: WS, decision_id: ID, replayed: false, message: 'Decision recorded.', ...served }))
    const slow = deferred<void>()
    gate = slow.promise
    s.press('plan_decision', 'open-confirm', nth)
    if (nth === 2) s.type('plan_decision', 'Add a rollback step.', nth)
    s.press('plan_decision', 'confirm', nth)
    await settle()
    const line = () => normText(s.control('plan_decision', nth))
    const end = async (...paths: string[]) => { failing = paths; slow.resolve(); await settle() }
    return { ...s, line, end }
  }
  const CASES = [
    [0, false, null, 'success', 'Approval recorded.'],
    [1, false, null, 'success', 'Hold recorded.'],
    [1, true, null, 'success', 'Hold already recorded. Nothing new was written.'],
    [2, false, 'done', 'success', 'Request recorded. Define Card t_50973a82 delivers your request.'],
    [2, true, 'done', 'success', 'Request already recorded. Nothing new was written. Define Card t_50973a82 delivers your request.'],
    [2, false, 'pending', 'warning', PENDING],
    [2, true, 'refused', 'warning', 'The request no longer applies.'],
  ] as const

  test('the notice and the inline result name the saved decision, through a failed refresh and Refresh, which only reads', async () => {
    for (const [nth, replayed, delivery, kind, message] of CASES) {
      env.notifications.length = 0
      const s = await confirmed(nth, { replayed, delivery, message })
      const receipt = `${message} (${ID})`
      expect([said(), s.line()]).toEqual([[[kind, `${PLANS[nth]?.label} · ${receipt}`]], `${receipt}; refreshing\u2026`])
      await s.end('inbox', 'workstreams')
      for (let again = 0; again < 2; again++) {
        expect(s.line()).toBe(`${receipt}${STALE} Refresh`)
        for (const other of [0, 1, 2].filter(i => i !== nth)) expect(find(s.control('plan_decision', other), byAttr('disabled', true))).not.toBeNull()
        s.press('plan_decision', 'recheck-recorded', nth)
        expect(s.line()).toBe(`${receipt}; refreshing\u2026`)
        await settle()
      }
      failing = []
      s.press('plan_decision', 'recheck-recorded', nth)
      await settle()
      expect([s.line(), posted(s)]).toEqual([`${receipt}, but Factonio still offers this decision. It was not sent again. Refresh`, 1])
    }
  })

  test('an answer without a decision ID gets none', async () => {
    for (const [nth, served, receipt] of [[1, {}, 'Recorded'], [2, { message: PENDING }, 'Recorded']] as const) {
      for (const none of [undefined, null, '', 7]) expect((await confirmed(nth, { ...served, decision_id: none })).line()).toBe(`${receipt}; refreshing\u2026`)
    }
  })

  /** The Inspector after a confirmed `kind` whose post fails: its alert, its notices, its Refresh and how often it posted. */
  const failed = async (kind: string, failure: unknown, why?: string) => {
    env.notifications.length = 0
    serve(ITEMS, detailOf([...PLANS]))
    const s = surface('the Inspector', () => Promise.reject(failure))
    s.press(kind, 'open-confirm')
    if (why !== undefined) s.type(kind, why)
    s.press(kind, 'confirm')
    await settle()
    const control = s.control(kind)
    return [normText(get(control, byAttr('role', 'alert'))), said(), find(control, byAttr('data-action', 'recheck-recorded')), posted(s)]
  }
  const refused = (code: unknown, message: unknown) => ({ detail: { code, message } })

  test('a refusal keeps its own words, inline and in the notice of a stale one', async () => {
    const refusal = 'The plan could not be read. This attempt recorded nothing.'
    for (const [status, code] of [[503, 'store_unavailable'], [409, 'conflict'], [404, 'not_found'], [403, 'forbidden'], [422, 'invalid_request']] as const) {
      const notices = status === 409 || status === 404 ? [['error', refusal]] : []
      const body = refused(code, refusal)
      for (const failure of [{ status, body }, new Error(`${status}: ${JSON.stringify(body)}`)]) {
        expect(await failed('plan_decision', failure)).toEqual([refusal, notices, null, 1])
      }
    }
  })

  test('no answer, or one without a Factonio refusal, is an unknown write whatever its status, and never a receipt', async () => {
    const unknown = 'Could not confirm your answer. Check the question before trying again.'
    const bare = [404, 408, 409, 418, 500, 502, 503].flatMap(status => [[new Error(`${status}: `), status], [{ status, body: '' }, status]] as const)
    const foreign = ['<html>down</html>', '{"detail":', { detail: 'Service Unavailable' }, refused(' ', 'Down.'), refused('store_unavailable', ' '), { detail: { error: 'Down.' } }].map(body => [{ status: 503, body }, 503] as const)
    for (const [failure, status] of [[new Error('socket hang up'), null], [new Error('502: Bad Gateway'), 502], [new Error("Error invoking remote method 'hermes:api': Error: 503: "), 503], ...bare, ...foreign] as const) {
      const message = status === null ? unknown : `HTTP ${status}. ${unknown}`
      expect([failure, await failed('plan_decision', failure)]).toEqual([failure, [message, [['error', message]], null, 1]])
    }
  })

  test('an unconfirmed grant also asks the owner to check, never to grant twice', async () => {
    const unknown = 'HTTP 503. Could not confirm your answer. Check the question before trying again.'
    expect(await failed('merge_only_limit', new Error('503: '), 'It is right.')).toEqual([unknown, [['error', unknown]], null, 1])
  })
})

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
    questionRead = ok(question)
    serve([question])
    const s = surface('the Inbox')
    s.press('decide', 'open-confirm')
    s.type('decide', 'My reason')
    serve([{ ...question }])
    expect(get(s.control('decide'), n => n.type === 'textarea').props['value']).toBe('My reason')
    const fresh = { ...question, id: 'decision-2', actions: choices.map(a => ({ ...a, pins: { ...a.pins, question: 'e_0123456789ac' } })) }
    questionRead = ok(fresh)
    serve([fresh])
    const changed = atLocation(`${INBOX}&item=decision-2`, () => { s.m.render(); return s.m.render() })
    expect(findAll(changed, byAttr('data-kind', 'decide'))).toHaveLength(2)
    expect([find(changed, n => n.type === 'textarea'), s.posts()]).toEqual([null, []])
  })

  test('an undelivered request warns, and the note is posted exactly once as typed', async () => {
    const recorded = 'Add a rollback step.\nKeep the old table.'
    serve([item('plan_decision', [PLANS[2]])])
    const s = surface('the Inbox', () => ({ ok: true, decision_id: 'e_123456789abc', delivery: 'pending', message: PENDING }))
    s.press('plan_decision', 'open-confirm')
    s.type('plan_decision', recorded)
    s.press('plan_decision', 'confirm')
    await tick()
    expect(s.posts()).toEqual([['/v2/decide', { ...PLANS[2]?.pins, note: recorded, confirmed: true }]])
    expect(said()).toEqual([['warning', `Request changes · ${PENDING} (e_123456789abc)`]])
  })
})

describe('owner gates beside other needs', () => {
  test('Inspector: a held plan stays decidable while a Design waits, and the Design step offers only its own decision', () => {
    const held = [PLANS[0], PLANS[2]]
    const framing_steps = [{ phase: 'define', status: 'awaiting', label: 'Define', need: { item_id: 'plan_decision-1', kind: 'plan_decision' } },
      { phase: 'design', status: 'awaiting', label: 'Design', need: { item_id: 'approve_design-1', kind: 'approve_design' } }]
    serve([item('approve_design', [DESIGN], { title: 'The design' }), item('plan_decision', held)], { ...detailOf([], 'awaiting'), framing_steps })
    const s = surface('the Inspector')
    const labels = findAll(s.scope(), byAttr('data-action', 'open-confirm')).map(h => normText(h.node))
    expect(labels).toEqual(['Approve plan', 'Request changes', 'Approve design'])
    expect(normText(s.scope())).toContain('Whole target of plan_decision')
    expect(normText(get(s.scope(), byAttr('id', 'fc2-stage-panel')))).toContain('Approve design')
  })

  test('Inspector: without an inbox read the served workstream actions are still offered', () => {
    serve([], detailOf(PLANS), { inbox: undefined })
    const s = surface('the Inspector')
    expect([s.control('plan_decision', 2) !== undefined, normText(s.scope()).includes('Nothing needed from you')]).toEqual([true, false])
  })

  test('Sidebar: cancelling a promise leaves both options usable', () => {
    const options = ['approve_promise', 'keep_promise'].map((id, i) => ({ id, label: i ? 'Keep the promise' : 'Approve the change', recommended: i === 1, consequence: 'Resume this amendment.' }))
    const actions = options.map(o => ({ ...choices[0], label: o.label, pins: { ...pins, option: o.id }, consequence_label: o.consequence }))
    const amendment = { ...question, actions, intervention: { ...brief, headline: 'May it change?', options } }
    questionRead = ok(amendment)
    serve([amendment])
    const s = surface('the Sidebar')
    s.press('decide', 'open-confirm')
    s.press('decide', 'cancel')
    expect([s.control('decide', 1) !== undefined, normText(s.scope('decide')).includes('May it change?'), s.posts()]).toEqual([true, true, []])
  })
})
