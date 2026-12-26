// The owner's rerun of one specialist reviewer in the Unit Inspector (#477): the governing round's facts, each reviewer's
// attempts, the inline confirmation and everything that can become of it, and the focus a repeated Rail link takes. The
// Rail's own rows are in `v2-rail-history`, the whole journey with a real keyboard in `test_desktop_rerun_chromium`.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { atLocation, byAttr, deferred, env, find, findAll, fire, get, hasCls, mountArea, mountAreas, must, normText, setLocation, text, tick } from './harness'

const { rerunFailure, rerunReceipt } = await import('../api/specialistRerun')
const { reviewLinkFollowed } = await import('../api/host')
const { specialistsHref } = await import('../api/routes')
const { INSPECTOR_ONLY_ACTIONS, rowActions } = await import('../api/actions')
const { retriesText } = await import('../views/workstreams/SpecialistFacts')

type Rec = Record<string, unknown>
const WS = 'ledger'
const HEAD = '512e734550c9b271db553af14b20d47299835d10'
const OTHER_HEAD = 'a3ce9b2d17e5b40c8916f2a7d3e0b5c4f1e2d3c4'
const REV = '7'.repeat(64)
const CAPS = ['rerun_specialist', 'specialist_reviewers', 'v2_inbox', 'v2_meta_taxonomy', 'v2_repos', 'v2_trail', 'v2_workstreams']
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }

const attempt = (n: number, state: string, over: Rec = {}) => ({
  attempt: n, card_id: `t_${n}`, ts: '2026-12-18T10:12:00+00:00', actor: n === 1 ? 'orchestrator' : 'human', why: n === 1 ? null : `Reason ${n}.`, state,
  verdict: state === 'pending' ? null : state, reason: `Result ${n}.`, findings: [], ...over,
})
const PINS = { repo: 'acme-ledger', workstream: WS, unit: null, change_id: 184, round_id: 't_round2', expected_attempt: 2, reviewer_id: 'data', expected_head_sha: HEAD, base_branch: 'main', policy_revision: REV }
const offer = (name: string, pins: Rec, over: Rec = {}) => ({
  kind: 'rerun_specialist', label: 'Rerun', consequence_label: `Rerun ${name}? This uses 1 Unit Retry. Effect on ${name}.`, enabled: true, disabled_reason: null, endpoint: '/specialists/rerun', method: 'POST',
  pins: { ...PINS, ...pins }, inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }], confirmation: 'confirm', accepts_idempotency_key: true, ...over,
})
const reviewer = (id: string, name: string, role: string, attempts: Rec[], over: Rec = {}) => {
  const now = must(attempts.at(-1))
  const running = now['state'] === 'pending'
  return { id, name, role, state: now['state'], label: running ? 'Running' : 'Passed', tone: running ? 'info' : 'ok', verdict: now['verdict'], reason: now['reason'], findings: now['findings'], model: null,
    card_id: now['card_id'], head_sha: HEAD, brief_sha256: null, action: null, controlling_attempt: now['attempt'], attempts,
    rerun_action: running ? null : offer(name, { reviewer_id: id, expected_attempt: now['attempt'] }), rerun_disabled_reason: running ? 'This reviewer is running.' : null, ...over }
}
const FIRST = attempt(1, 'reject', { reason: 'Rollback unclear.', findings: ['<b>Line one</b>\nline two'] })
const DATA = reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass')])
const DOCS = reviewer('docs', 'Documentation', 'advisory', [attempt(1, 'pass')])
const DATA_3 = reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass'), attempt(3, 'pending')])
const ROUND = { id: 't_round2', index: 2, ts: null, head_sha: HEAD, base_branch: 'main', policy_revision: REV, pr_number: 184, branch: null, workstream: WS, rostered: true, unit: null, diff_base_sha: OTHER_HEAD, mechanical_verify_decision_id: 'd_mech' }
const review = (over: Rec = {}) => ({ state: 'pass', label: 'Passed', tone: 'ok', reason: 'Every required reviewer passed.', policy_revision: REV, head_sha: HEAD, base_branch: 'main', round: ROUND,
  countersignable: false, failing_reviewer_ids: [], countersign_id: null, reviewers: [DATA, DOCS], history: [], actions: [], ...over })

const unit = (rv: unknown, over: Rec = {}) => ({
  key: 'pr:184', title: 'Migration', state: 'gate_wait', spine: ['pass', 'pass', 'pass', 'running'], badge: 'Checking', tone: 'info', change: null, stage_flow: [], checks: [], merge_gate: null, rounds: [], panel: null,
  countersign: null, actions: [], active_seconds: 0, wall_seconds: 0, anchor_epoch_ms: null, live_anchors_ms: [], retry_summary: { used: 1, limit: 3, rounds: ['fail', 'pass'], reruns: 0 }, specialist_review: rv, ...over,
})
const detailOf = (rv: unknown, over: Rec = {}) => ({
  workstream: WS, title: 'Ledger', repo: 'acme/ledger', mode: 'feature', status: 'in_progress', status_label: 'In progress', tone: 'info', framing: { define: 'done', design: 'done' }, planned_units: 1, done_units: 0,
  running_count: 0, needs_you_count: 0, latest_activity_ms: null, created_ms: null, version: 'v', arenas: [], actions: [], units: [unit(rv, over)],
})

/** What the server holds now: every render and every read answers it. */
let served: { detail: unknown; caps: string[]; repos: unknown[] }
function serve(rv: unknown = review(), over: Rec = {}): void {
  served = { detail: detailOf(rv, over), caps: CAPS, repos: [{ slug: 'acme-ledger', repo: 'acme/ledger', max_retries: { effective: 4 } }] }
}
const answers: Record<string, () => QueryResult> = {
  status: () => ok({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: served.caps, attention: null }),
  repos: () => ok({ defaults: {}, repos: served.repos }),
  workstream: () => ok(served.detail),
  inbox: () => ok({ scope: 'global', version: 'i', summary: { need_you_count: 0, running_count: 0, preview: [] }, items: [] }),
}
const ROUTE = `#/factonio?tab=work&ws=${WS}&unit=pr%3A184`

type Post = (body: Rec) => unknown
/** The page at the Unit; `post` answers `POST /specialists/rerun`, a `reads` failure every later read of the Workstream. */
function page(post: Post = () => ({ ok: true, attempt: 3, replayed: false }), reads: { fail: boolean } = { fail: false }) {
  const m = mountArea('page', { rest: (path, opts) => {
    if (path === '/specialists/rerun') return post(opts?.body as Rec)
    if (path.startsWith(`/v2/workstreams/${WS}`)) return reads.fail ? Promise.reject(new Error('503')) : served.detail
    return {}
  } })
  return rig(m)
}
function rig(m: Mounted, route = ROUTE) {
  const tree = () => atLocation(route, () => m.render())
  const section = () => get(tree(), byAttr('id', 'fc2-sr'), 'section')
  const row = (id: string) => get(section(), n => hasCls('fc2-sr')(n) && n.props['data-reviewer'] === id, id)
  const form = (id: string) => find(row(id), byAttr('role', 'group'))?.node ?? null
  const why = (id: string) => get(must(form(id)), n => n.type === 'textarea')
  const press = async (id: string, name: string) => {
    fire(find(row(id), byAttr('data-action', name)))
    await tick()
  }
  return {
    m, tree, section, row, form, why, press,
    open: (id: string) => press(id, 'open-confirm'),
    type: (id: string, value: string) => (why(id).props['onChange'] as (e: unknown) => void)({ target: { value } }),
    confirm: (id: string) => press(id, 'confirm'),
    disabled: (id: string) => get(must(form(id)), byAttr('data-action', 'confirm')).props['disabled'],
    bodies: () => m.posts().filter(p => p.path === '/specialists/rerun').map(p => p.opts?.body as Rec),
    notices: () => findAll(section(), hasCls('fc2-sr-notice')).map(h => [h.node.props['data-notice'], text(h.node)]),
    alert: (id: string) => find(row(id), byAttr('role', 'alert')),
    /** Every shown query reads again, as the host does after an invalidation. */
    read: async () => {
      tree()
      await Promise.all(env.queries.filter(q => q.key[2] === 'workstream').map(q => Promise.resolve((q.fn as (c: unknown) => unknown)({ queryKey: q.key })).catch(() => undefined)))
      await tick()
    },
  }
}
const reject = (status: number, code: string, message: string) => () => Promise.reject({ status, body: { detail: { code, message } } })
/** The text of `n` with its line breaks. */
const lines = (n: HostNode) => text(n).replace(/ +/gu, ' ').trim()
const kv = (n: HostNode) => findAll(n, x => x.type === 'dt').map((h, i) => [normText(h.node), normText(must(findAll(n, x => x.type === 'dd')[i]).node)])

beforeEach(() => {
  serve()
  env.queryData = { v2: (o: UseQueryOptions<unknown>) => answers[String(o.queryKey[2])]?.() ?? LOADING, status: () => answers['status']?.() ?? LOADING }
  env.notifications.length = 0
})
afterEach(() => { env.queryData = {} })

describe('the governing Verify round', () => {
  test('its exact pins and the Unit Retries; absent pins read Not recorded and a differing current one is a row of its own', () => {
    const p = page()
    const facts = () => get(p.section(), byAttr('data-part', 'governing-round'))
    expect(normText(get(facts(), hasCls('fc2-sr-gov')))).toBe('Governing Verify round 2 t_round2 Unit Retries: 1 of 3 used · 2 remaining')
    expect(kv(facts())).toEqual([['Head', HEAD], ['Base branch', 'main'], ['Recorded diff base', OTHER_HEAD], ['Required revision', REV], ['Mechanical Verification', 'd_mech']])
    serve(review({ round: { ...ROUND, index: null, head_sha: null, base_branch: null, diff_base_sha: null, policy_revision: null, mechanical_verify_decision_id: null } }))
    expect(kv(facts())).toEqual([['Head', 'Not recorded'], ['Current head', HEAD], ['Base branch', 'Not recorded'], ['Current base branch', 'main'], ['Recorded diff base', 'Not recorded'],
      ['Required revision', 'Not recorded'], ['Current required revision', REV], ['Mechanical Verification', 'Not recorded']])
  })

  test('without one it reads No round and promotes no earlier round', () => {
    serve(review({ round: null, reviewers: [], history: [{ ...ROUND, id: 't_round1', index: 1, reviewers: [DATA] }] }))
    const facts = get(page().section(), byAttr('data-part', 'governing-round'))
    expect([normText(get(facts, hasCls('fc2-sr-gov-n'))), normText(facts).includes('t_round1')]).toEqual(['Governing Verify round: No round', false])
  })

  test('Retries: none used takes the Repository maximum; nothing unserved is claimed', () => {
    const s = (used: number, limit: number | null) => ({ used, limit, rounds: [], reruns: 0 })
    expect([retriesText(null, 4), retriesText(null, undefined), retriesText(undefined, 4), retriesText(s(3, 3), 9), retriesText(s(4, 3), 9), retriesText(s(1, null), 9), retriesText(s(0, 0), 9)]).toEqual([
      '0 of 4 used · 4 remaining', '0 used · maximum Not recorded', 'Not recorded', '3 of 3 used · 0 remaining', '4 used · limit 3 · remaining Not recorded', '1 used · maximum Not recorded', '0 of 0 used · 0 remaining'])
    serve(review(), { retry_summary: null })
    expect(normText(get(page().section(), hasCls('fc2-sr-retries')))).toBe('Unit Retries: 0 of 4 used · 4 remaining')
  })
})

describe('attempts', () => {
  test('the controlling result carries its ordinal and its own Why; earlier ones stay closed, oldest first, as plain text', () => {
    serve(review({ reviewers: [reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'inconclusive', { ts: null, actor: null, card_id: null, verdict: null, reason: null, why: null, findings: ['a', ' '] }), attempt(3, 'pass')]), DOCS] }))
    const p = page()
    expect([normText(get(p.row('data'), hasCls('fc2-sr-ctl'))), normText(get(p.row('docs'), hasCls('fc2-sr-ctl')))]).toEqual(['Controlling · Attempt 3', 'Controlling · Attempt 1'])
    const body = findAll(get(p.row('data'), hasCls('fc2-sr-body')), n => n.type === 'p').map(h => normText(h.node))
    expect(body).toEqual(['Result 3.', 'Why: Reason 3.'])
    // One attempt: no earlier ones, and no reason invented for it.
    expect([normText(p.row('docs')).includes('Previous attempts'), normText(p.row('docs')).includes('Why')]).toEqual([false, false])
    const toggle = () => get(p.row('data'), n => hasCls('fc2-disc-btn')(n) && normText(n).startsWith('Previous attempts'))
    expect([normText(toggle()), String(toggle().props['aria-expanded']), find(p.row('data'), hasCls('fc2-sr-att'))]).toEqual(['Previous attempts (2) of Data integrity', 'false', null])
    fire(find(p.row('data'), n => hasCls('fc2-disc-btn')(n) && normText(n).startsWith('Previous')))
    const past = findAll(p.row('data'), hasCls('fc2-sr-att')).map(h => h.node)
    expect(past.map(a => findAll(a, n => n !== a && (n.type === 'p' || n.type === 'li')).map(h => lines(h.node)))).toEqual([
      ['Attempt 1 · Rejected', 'Card t_1 · 18 Dec 2026, 10:12 UTC · Orchestrator', 'Why: Initial review', 'Verdict: reject', 'Reason: Rollback unclear.', 'Finding: <b>Line one</b>\nline two'],
      ['Attempt 2 · Inconclusive', 'Card Not recorded · Time Not recorded · Actor Not recorded', 'Why: Not recorded', 'Verdict: Not recorded', 'Reason: Not recorded', 'Findings: 2', 'a', 'Not recorded'],
    ])
  })

  test('an attempt without findings says none were recorded; an unknown state never reads as passed', () => {
    serve(review({ reviewers: [reviewer('data', 'Data integrity', 'required', [attempt(1, 'quantum', { findings: [] }), attempt(2, 'pass')])] }))
    const p = page()
    fire(find(p.row('data'), n => hasCls('fc2-disc-btn')(n) && normText(n).startsWith('Previous')))
    const said = lines(get(p.row('data'), hasCls('fc2-sr-att')))
    expect([said.includes('Attempt 1 · Unknown'), said.includes('Findings: None recorded'), said.includes('Passed')]).toEqual([true, true, false])
  })

  test('Details adds the recorded time with its zone, the actor, verdict and Why of the attempt that counts', () => {
    const p = page()
    fire(find(p.row('data'), n => hasCls('fc2-disc-btn')(n) && normText(n) === 'Details of Data integrity'))
    expect(kv(get(p.row('data'), hasCls('fc2-kv')))).toEqual([['ID', 'data'], ['Card', 't_2'], ['Recorded', '18 Dec 2026, 10:12 UTC'], ['Actor', 'Owner'], ['Verdict', 'pass'], ['Why', 'Reason 2.'], ['Head', HEAD.slice(0, 12)], ['Brief digest', 'None']])
  })

  test('an earlier round keeps its ID, its then-controlling results and their attempts, and offers no Rerun', () => {
    serve(review({ history: [{ ...ROUND, id: 't_round1', index: 1, head_sha: OTHER_HEAD, reviewers: [DATA] }] }))
    const p = page()
    fire(find(get(p.section(), hasCls('fc2-sr-earlier')), hasCls('fc2-disc-btn')))
    const past = () => get(p.section(), hasCls('fc2-sr-round'))
    fire(find(past(), n => hasCls('fc2-disc-btn')(n) && normText(n) === 'Previous attempts (1) of Data integrity, round 1'))
    expect([normText(past()).includes('Round ID t_round1'), normText(get(past(), hasCls('fc2-sr-ctl'))), findAll(past(), hasCls('fc2-sr-att')).length, find(past(), byAttr('data-kind', 'rerun_specialist'))])
      .toEqual([true, 'Attempt 2 · controlled this round', 1, null])
    // Opening it leaves the current reviewer's own earlier attempts closed.
    expect(find(p.row('data'), hasCls('fc2-sr-att'))).toBeNull()
  })
})

describe('the confirmation', () => {
  test('opens under its reviewer with the served consequence first and the reason focused; Cancel posts nothing and returns', async () => {
    const p = page()
    await p.open('docs')
    p.tree()
    expect([p.form('data'), p.m.focusLog.at(-1)]).toEqual([null, 'fc2-sr-current-docs-rerun-why'])
    const form = must(p.form('docs'))
    expect(normText(get(form, hasCls('fc2-act-consequence')))).toBe('Rerun Documentation? This uses 1 Unit Retry. Effect on Documentation.')
    const area = p.why('docs')
    expect([area.props['rows'], area.props['required'], area.props['maxLength'], normText(get(form, n => n.type === 'label')), normText(get(form, byAttr('data-part', 'count')))]).toEqual([3, true, undefined, 'Why for Documentation (required, 1–4000 characters)', '0 / 4000'])
    for (const id of String(area.props['aria-describedby']).split(' ')) expect(find(form, byAttr('id', id))).not.toBeNull()
    p.type('docs', 'Half a reason')
    await p.press('docs', 'cancel')
    p.tree()
    expect([p.form('docs'), p.bodies(), p.m.focusLog.at(-1)]).toEqual([null, [], 'Rerun Documentation'])
  })

  test('needs 1 to 4000 characters as the server counts them', async () => {
    const p = page()
    await p.open('data')
    const at = (v: string) => {
      p.type('data', v)
      return [p.disabled('data'), p.why('data').props['aria-invalid'], normText(get(must(p.form('data')), byAttr('data-part', 'count')))]
    }
    expect([at(''), at(' \n\t'), at('x'), at('😀'.repeat(4000)), at('x'.repeat(4001))]).toEqual([
      [true, 'false', '0 / 4000'], [true, 'false', '0 / 4000'], [false, 'false', '1 / 4000'], [false, 'false', '4000 / 4000'], [true, 'true', '4001 / 4000']])
    await p.confirm('data')
    expect(p.bodies()).toEqual([])
    p.type('data', '😀'.repeat(4000))
    await p.confirm('data')
    expect(p.bodies().map(b => b['why'])).toEqual(['😀'.repeat(4000)])
  })

  test('counts and checks the reason without its surrounding whitespace, as it is posted', async () => {
    const p = page()
    await p.open('data')
    const at = (v: string) => {
      p.type('data', v)
      const count = get(must(p.form('data')), byAttr('data-part', 'count'))
      return [p.disabled('data'), p.why('data').props['aria-invalid'], normText(count), count.props['data-over']]
    }
    const full = `x${' '.repeat(3998)}x`
    expect([at(` \n${'x'.repeat(4001)}\n`), at(`\t${'😀'.repeat(4001)} `), at(' '.repeat(4001)), at('x'.repeat(4000)), at(`${'😀'.repeat(4000)}\n`), at(` \n${full}\n`)]).toEqual([
      [true, 'true', '4001 / 4000', 'true'], [true, 'true', '4001 / 4000', 'true'], [true, 'false', '0 / 4000', undefined],
      [false, 'false', '4000 / 4000', undefined], [false, 'false', '4000 / 4000', undefined], [false, 'false', '4000 / 4000', undefined]])
    // What was typed stays as typed; what is posted is what was counted.
    expect(p.why('data').props['value']).toBe(` \n${full}\n`)
    await p.confirm('data')
    expect(p.bodies().map(b => b['why'])).toEqual([full])
  })

  test('posts the served pins unchanged once, however often it is pressed, and stays locked until the refresh shows more', async () => {
    const gate = deferred<unknown>()
    const p = page(() => gate.promise)
    await p.open('data')
    p.type('data', 'Line one\nLine two')
    await p.confirm('data')
    await p.confirm('data')
    const locked = () => [normText(get(must(p.form('data')), byAttr('data-action', 'confirm'))), p.why('data').props['readOnly'], p.why('data').props['value'], get(must(p.form('data')), byAttr('data-action', 'cancel')).props['disabled']]
    expect(locked()).toEqual(['Submitting…', true, 'Line one\nLine two', true])
    // Another reviewer's confirmation and draft stay usable meanwhile.
    await p.open('docs')
    p.type('docs', 'Sibling')
    gate.resolve({ ok: true, attempt: 3, replayed: false })
    await tick()
    expect(locked()).toEqual(['Submitting…', true, 'Line one\nLine two', true])
    expect(p.bodies()).toEqual([{ ...PINS, why: 'Line one\nLine two', confirmed: true, idempotency_key: expect.stringMatching(/^ak_/u) }])
    expect([p.notices(), env.notifications]).toEqual([[['started', 'Data integrity · Attempt 3 started. 1 Unit Retry used.']], [{ kind: 'success', message: 'Data integrity · Attempt 3 started. 1 Unit Retry used.' }]])
    expect(p.m.client.invalidated.length).toBeGreaterThan(0)
    // Running is shown once served, never before.
    expect(p.row('data').props['data-state']).toBe('pass')
    serve(review({ reviewers: [DATA_3, DOCS] }))
    await p.read()
    expect([p.row('data').props['data-state'], p.form('data'), p.why('docs').props['value'], p.notices().length]).toEqual(['pending', null, 'Sibling', 1])
  })

  test('a replay says so and claims no second charge; an answer without an attempt names none', () => {
    expect([rerunReceipt('Docs', { attempt: 2, replayed: true }).text, rerunReceipt('Docs', null).text]).toEqual(['Docs · Attempt 2 was already started by this request. No further Retry used.', 'Docs · Rerun started. 1 Unit Retry used.'])
  })
})

describe('what may go wrong', () => {
  test('the reviewed evidence changes: the form closes and says so, and its reason never reaches the other attempt', async () => {
    const p = page()
    await p.open('data')
    p.type('data', 'For attempt 2')
    await p.open('docs')
    p.type('docs', 'Sibling')
    const three = reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass'), attempt(3, 'pass')])
    serve(review({ reviewers: [three, DOCS] }))
    p.tree()
    expect([p.form('data'), p.notices(), p.why('docs').props['value']]).toEqual([null, [['changed', 'The review of Data integrity changed. Check it below, and confirm again if you still want a rerun.']], 'Sibling'])
    await p.open('data')
    expect([p.why('data').props['value'], p.notices(), p.bodies()]).toEqual(['', [], []])
  })

  test('an unchanged refresh and a remount keep the open form and its reason', async () => {
    const [a, b] = mountAreas(['page', 'page'], { rest: () => ({}) }).map(m => rig(m)) as [ReturnType<typeof rig>, ReturnType<typeof rig>]
    await a.open('data')
    a.type('data', 'Kept')
    serve(review())
    a.tree()
    a.m.unmount()
    expect(b.why('data').props['value']).toBe('Kept')
  })

  test('a conflict closes the form, spends the offer until the Unit is read again, and says whether that read worked', async () => {
    const reads = { fail: false }
    const p = page(reject(409, 'conflict', 'What you reviewed changed; no rerun was started. Review it again.'), reads)
    await p.open('data')
    p.type('data', 'Again')
    await p.confirm('data')
    const said = 'Rerun of Data integrity refused. What you reviewed changed; no rerun was started. Review it again.'
    p.tree()
    expect([p.notices(), p.form('data'), find(p.row('data'), byAttr('data-action', 'open-confirm')), p.m.focusLog.at(-1)]).toEqual([[['conflict', `${said} Refreshing the Unit…`]], null, null, `${said} Refreshing the Unit…`])
    expect(get(p.section(), byAttr('role', 'alert'))).toBeTruthy()
    reads.fail = true
    await p.read()
    expect([p.notices(), find(p.row('data'), byAttr('data-action', 'open-confirm'))]).toEqual([[['conflict', `${said} The refresh failed. Last known Unit shown below.`]], null])
    reads.fail = false
    await p.read()
    expect([p.notices(), find(p.row('data'), byAttr('data-action', 'open-confirm')) !== null]).toEqual([[['conflict', `${said} Refreshed Unit shown below.`]], true])
    await p.open('data')
    expect([p.why('data').props['value'], p.bodies().length]).toEqual(['Again', 1])
  })

  test('an unconfirmed delivery keeps the reason and its key; an edit rotates the key', async () => {
    let answer: Post = () => Promise.reject(new Error('socket hang up'))
    const p = page(body => answer(body))
    await p.open('data')
    p.type('data', 'Once')
    await p.confirm('data')
    p.tree()
    expect([normText(must(p.alert('data')).node), p.why('data').props['value'], p.why('data').props['aria-invalid'], p.disabled('data'), p.m.focusLog.at(-1)]).toEqual([
      'Connection lost. Submission not confirmed. Check the Unit before confirming again. Last known review shown. No automatic retry.', 'Once', 'false', false, 'fc2-sr-current-data-rerun-why'])
    expect(p.bodies().length).toBe(1)
    answer = reject(503, 'store_unavailable', 'Stores could not be read')
    await p.confirm('data')
    p.type('data', 'Twice')
    await p.confirm('data')
    const keys = p.bodies().map(b => b['idempotency_key'])
    expect([keys[0] === keys[1], keys[1] === keys[2], keys.length]).toEqual([true, false, 3])
  })

  test('a refusal is told from an uncertain delivery; a refused reason belongs to its field until it is edited', async () => {
    const e = (status: number | null, code: string) => rerunFailure({ status, code, message: 'Said' }).text.split('.')[0]
    expect([e(502, 'forge_unavailable'), e(503, 'store_unavailable'), e(500, 'http'), e(403, 'forbidden'), e(null, 'network')])
      .toEqual(['Rerun refused', 'Submission not confirmed', 'Submission not confirmed', 'Rerun refused', 'Connection lost'])
    const p = page(reject(422, 'invalid_request', 'Why holds a character that cannot be stored'))
    await p.open('data')
    p.type('data', 'Bad')
    await p.confirm('data')
    const area = p.why('data')
    expect([area.props['aria-invalid'], String(area.props['aria-describedby']).split(' ').includes(String(must(p.alert('data')).node.props['id'])), normText(must(p.alert('data')).node)]).toEqual(['true', true, 'Why holds a character that cannot be stored.'])
    p.type('data', 'Better')
    expect([p.alert('data'), p.why('data').props['aria-invalid']]).toEqual([null, 'false'])
  })

  test('a late answer about evidence no longer shown changes neither the newer result nor a newer confirmation', async () => {
    const gate = deferred<unknown>()
    const p = page(() => gate.promise)
    await p.open('data')
    p.type('data', 'Slow')
    await p.confirm('data')
    serve(review({ reviewers: [reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass'), attempt(3, 'pass'), attempt(4, 'pass')]), DOCS] }))
    p.tree()
    await p.open('data')
    p.type('data', 'For attempt 4')
    gate.resolve({ ok: true, attempt: 3, replayed: false })
    await tick()
    expect([p.why('data').props['value'], p.disabled('data'), p.notices(), env.notifications]).toEqual(['For attempt 4', false, [], []])
  })
})

describe('an answer that arrives after its round', () => {
  const NEXT = { ...ROUND, id: 't_round3', index: 3 }
  const inNext = (id: string, name: string, role: string, n = 1) => {
    const r = reviewer(id, name, role, [attempt(n, 'pass')])
    return { ...r, rerun_action: offer(name, { round_id: NEXT.id, reviewer_id: id, expected_attempt: n }) }
  }
  const DOCS_NEXT = inNext('docs', 'Documentation', 'advisory')
  const DATA_NEXT = inNext('data', 'Data integrity', 'required')
  const nextRound = (reviewers: Rec[]) => review({ round: NEXT, reviewers, history: [{ ...ROUND, reviewers: [DATA, DOCS] }] })
  const STARTED = 'Data integrity · Attempt 3 started. 1 Unit Retry used.'
  const success = { ok: true, round_id: 't_round2', attempt: 3, replayed: false }
  const refused = (status: number, code: string) => ({ status, body: { detail: { code, message: 'Said' } } })

  /** Confirm a rerun of `data` and hold its answer. `again`: the same Unit, for once the Inspector was closed. `detail`
   * answers each read of a Workstream. */
  async function sent(detail: (path: string) => unknown = () => served.detail) {
    const gate = deferred<unknown>()
    const rest = (path: string) => (path === '/specialists/rerun' ? gate.promise : path.startsWith('/v2/workstreams/') ? detail(path) : {})
    const [p, again] = mountAreas(['page', 'page'], { rest }).map(m => rig(m)) as [ReturnType<typeof rig>, ReturnType<typeof rig>]
    await p.open('data')
    p.type('data', 'Slow')
    await p.confirm('data')
    return { p, again, gate }
  }

  const answersLate: [string, (gate: { resolve: (v: unknown) => void; reject: (e: unknown) => void }) => void][] = [
    ['success', g => g.resolve(success)],
    ['replay', g => g.resolve({ ...success, replayed: true })],
    ['success without an attempt', g => g.resolve({ ok: true })],
    ['conflict', g => g.reject(refused(409, 'conflict'))],
    ['missing', g => g.reject(refused(404, 'not_found'))],
    ['refused reason', g => g.reject(refused(422, 'invalid_request'))],
    ['server failure', g => g.reject(refused(503, 'store_unavailable'))],
    ['lost connection', g => g.reject(new Error('socket hang up'))],
  ]
  const moves: [string, () => unknown][] = [
    ['the next round, back at Attempt 1', () => nextRound([DATA_NEXT, DOCS_NEXT])],
    ['the next round, at the same ordinal', () => nextRound([inNext('data', 'Data integrity', 'required', 3), DOCS_NEXT])],
    ['the next round without the reviewer', () => nextRound([DOCS_NEXT])],
    ['Attempt 4 of the same round', () => review({ reviewers: [reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass'), attempt(3, 'pass'), attempt(4, 'pass')]), DOCS] })],
  ]
  for (const [move, now] of moves) {
    test.each(answersLate)(`${move}: a late %s says nothing here or in the host`, async (_, settle) => {
      const { p, gate } = await sent()
      serve(now())
      p.tree()
      settle(gate)
      await tick()
      expect([p.notices(), env.notifications, findAll(p.section(), byAttr('role', 'alert')).length, p.bodies().length]).toEqual([[], [], 0, 1])
    })
  }

  test('a confirmation opened in the next round is untouched by a late conflict of the last one', async () => {
    const { p, gate } = await sent()
    serve(nextRound([DATA_NEXT, DOCS_NEXT]))
    p.tree()
    await p.open('data')
    p.type('data', 'For round 3')
    gate.reject(refused(409, 'conflict'))
    await tick()
    expect([p.why('data').props['value'], p.disabled('data'), p.notices(), env.notifications]).toEqual(['For round 3', false, [], []])
  })

  /** The Workstream's read as another surface runs it, the Inspector open or closed. */
  function reader(p: Pick<ReturnType<typeof rig>, 'tree'>) {
    p.tree()
    const q = must(env.queries.find(x => x.key[2] === 'workstream'))
    return () => Promise.resolve((q.fn as (c: unknown) => unknown)({ queryKey: q.key }))
  }
  const DATA_4 = reviewer('data', 'Data integrity', 'required', [FIRST, attempt(2, 'pass'), attempt(3, 'pass'), attempt(4, 'pass')])

  for (const [move, now] of moves) {
    test.each(answersLate)(`closed before a read shows ${move}: a late %s says nothing in the host, nor once reopened`, async (_, settle) => {
      const { p, again, gate } = await sent()
      const read = reader(p)
      serve(now())
      const fresh = read()
      p.m.unmount()
      await fresh
      settle(gate)
      await tick()
      expect([env.notifications, p.m.posts().length]).toEqual([[], 1])
      again.tree()
      await tick()
      expect([again.notices(), findAll(again.section(), byAttr('role', 'alert')).length, env.notifications]).toEqual([[], 0, []])
      // The reviewers of what governs now are asked for as ever.
      await again.open('docs')
      again.type('docs', 'Now')
      expect(again.disabled('docs')).toBe(false)
    })
  }

  test('an older read that answers last, or the older view it leaves, never brings the superseded request back', async () => {
    for (const settle of [answersLate[0], answersLate[3]]) {
      for (const now of [() => nextRound([DATA_NEXT, DOCS_NEXT]), () => nextRound([DOCS_NEXT]), () => review({ reviewers: [DATA_4, DOCS] })]) {
        serve()
        const old = deferred<unknown>()
        const reads: unknown[] = [old.promise]
        const { p, again, gate } = await sent(() => reads.shift() ?? served.detail)
        const read = reader(p)
        const before = served.detail
        const slow = read()
        serve(now())
        await read()
        p.tree()
        old.resolve(before)
        await slow
        serve()
        p.tree()
        p.m.unmount()
        again.tree()
        must(settle)[1](gate)
        await tick()
        expect([again.notices(), env.notifications]).toEqual([[], []])
      }
    }
  })

  test('an older view never outdates a request confirmed on the round read since', async () => {
    serve(nextRound([DATA_NEXT, DOCS_NEXT]))
    const { p, gate } = await sent()
    await p.read()
    serve()
    p.tree()
    gate.resolve({ ok: true, round_id: NEXT.id, attempt: 2, replayed: false })
    await tick()
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Data integrity · Attempt 2 started. 1 Unit Retry used.' }])
  })

  test('another Unit, another Workstream and a failed read say nothing of the request', async () => {
    let fail = false
    const elsewhere = detailOf(nextRound([DOCS_NEXT]))
    const { p, again, gate } = await sent(path => (fail ? Promise.reject(new Error('503')) : path.endsWith('/elsewhere') ? elsewhere : served.detail))
    const read = reader(p)
    served.detail = { ...detailOf(null), units: [unit(nextRound([DOCS_NEXT]), { key: 'pr:9' }), unit(review())] }
    await read()
    await reader(rig(again.m, ROUTE.replace(`ws=${WS}`, 'ws=elsewhere')))()
    fail = true
    await read().catch(() => undefined)
    p.m.unmount()
    gate.resolve(success)
    await tick()
    expect(env.notifications).toEqual([{ kind: 'success', message: STARTED }])
  })

  test('closed while a read shows the attempt it started, or the one before: a success or replay is announced, and kept for the reopened section', async () => {
    for (const rv of [review({ reviewers: [DATA_3, DOCS] }), review()]) {
      for (const replayed of [false, true]) {
        serve()
        env.notifications.length = 0
        const { p, again, gate } = await sent()
        const read = reader(p)
        serve(rv)
        const fresh = read()
        p.m.unmount()
        await fresh
        gate.resolve({ ...success, replayed })
        await tick()
        const said = replayed ? 'Data integrity · Attempt 3 was already started by this request. No further Retry used.' : STARTED
        again.tree()
        await tick()
        expect([env.notifications, again.notices()]).toEqual([[{ kind: 'success', message: said }], [['started', said]]])
      }
    }
  })

  test('closed on unchanged evidence, a conflict is announced once and reads again', async () => {
    const { p, gate } = await sent()
    const read = reader(p)
    p.m.unmount()
    await read()
    gate.reject(refused(409, 'conflict'))
    await tick()
    expect([env.notifications, p.m.client.invalidated.length > 0]).toEqual([[{ kind: 'error', message: 'Rerun of Data integrity refused. Said.' }], true])
  })

  test('the same round showing the attempt it started, or still the one before, announces it', async () => {
    for (const rv of [review({ reviewers: [DATA_3, DOCS] }), review()]) {
      serve()
      env.notifications.length = 0
      const { p, gate } = await sent()
      serve(rv)
      p.tree()
      gate.resolve(success)
      await tick()
      expect([p.notices(), env.notifications]).toEqual([[['started', STARTED]], [{ kind: 'success', message: STARTED }]])
    }
  })

  test('a receipt already on show leaves with its round; the form it kept open says the review changed', async () => {
    const { p, gate } = await sent()
    gate.resolve(success)
    await tick()
    expect(p.notices()).toEqual([['started', STARTED]])
    serve(nextRound([DATA_NEXT, DOCS_NEXT]))
    p.tree()
    expect([p.form('data'), p.notices().map(([kind]) => kind)]).toEqual([null, ['changed']])
  })

  test('a receipt whose form is already gone leaves with its round unsaid', async () => {
    const { p, gate } = await sent()
    serve(review({ reviewers: [DATA_3, DOCS] }))
    p.tree()
    gate.resolve(success)
    await tick()
    expect(p.notices()).toEqual([['started', STARTED]])
    serve(nextRound([DOCS_NEXT]))
    p.tree()
    expect(p.notices()).toEqual([])
  })
})

describe('eligibility is served', () => {
  test('a withheld Rerun is disabled beside its reason, whatever the verdict, and history stays usable', () => {
    serve(review({ reviewers: [{ ...DATA, rerun_action: null, rerun_disabled_reason: 'The base moved; run a fresh full Verify.' }, { ...DOCS, rerun_action: offer('Documentation', { reviewer_id: 'docs', expected_attempt: 1 }, { enabled: false, disabled_reason: 'Paused.' }) }] }))
    const p = page()
    const held = (id: string) => {
      const act = get(p.row(id), byAttr('data-kind', 'rerun_specialist'))
      const button = get(act, n => n.type === 'button')
      return [button.props['disabled'], button.props['aria-label'], normText(get(act, byAttr('id', button.props['aria-describedby'])))]
    }
    expect([held('data'), held('docs')]).toEqual([[true, 'Rerun Data integrity', 'The base moved; run a fresh full Verify.'], [true, 'Rerun Documentation', 'Paused.']])
    expect(find(p.row('data'), n => hasCls('fc2-disc-btn')(n) && normText(n).startsWith('Previous'))).not.toBeNull()
  })

  test('an incomplete or mismatched offer is never sent', () => {
    const bad: Rec[] = [{ pins: { ...PINS, round_id: 'other' } }, { pins: { ...PINS, reviewer_id: 'docs' } }, { pins: { ...PINS, expected_attempt: 1 } }, { pins: { ...PINS, expected_head_sha: 'abc' } }, { pins: { ...PINS, base_branch: '' } },
      { pins: Object.fromEntries(Object.entries(PINS).filter(([k]) => k !== 'unit')) }, { pins: Object.fromEntries(Object.entries(PINS).filter(([k]) => k !== 'policy_revision')) }, { endpoint: '/countersign' }, { method: 'DELETE' },
      { confirmation: 'none' }, { accepts_idempotency_key: false }, { inputs: [] }]
    for (const over of bad) {
      serve(review({ reviewers: [{ ...DATA, rerun_action: offer('Data integrity', {}, over) }] }))
      const act = get(page().row('data'), byAttr('data-kind', 'rerun_specialist'))
      expect([over, act.props['data-state'], normText(act)]).toEqual([over, 'disabled', expect.stringContaining('does not serve its full terms')])
    }
  })

  test('an older server: its review as before, no Rerun and no ordinal', () => {
    const drop = (o: Rec, keys: string[]) => Object.fromEntries(Object.entries(o).filter(([k]) => !keys.includes(k)))
    const old = [DATA, DOCS].map(r => drop(r, ['attempts', 'controlling_attempt', 'rerun_action', 'rerun_disabled_reason']))
    serve(review({ reviewers: old, round: drop(ROUND, ['unit', 'diff_base_sha', 'mechanical_verify_decision_id']) }))
    const check = () => {
      const said = normText(page().section())
      expect([said.includes('Data integrity'), said.includes('Result 2.'), /Rerun|Attempt|undefined|NaN/u.test(said)]).toEqual([true, true, false])
    }
    check()
    served.caps = CAPS.filter(c => c !== 'rerun_specialist')
    check()
    // The fields without the capability: the attempts show, the action does not.
    serve()
    served.caps = CAPS.filter(c => c !== 'rerun_specialist')
    const p = page()
    expect([find(p.section(), byAttr('data-kind', 'rerun_specialist')), find(p.row('data'), hasCls('fc2-sr-ctl')) !== null]).toEqual([null, true])
  })

  test('the action is drawn only by the Inspector section, never by a rail or inbox row', () => {
    expect([INSPECTOR_ONLY_ACTIONS.has('rerun_specialist'), rowActions([must(DATA.rerun_action)] as never)]).toEqual([true, []])
  })
})

test('following the Rail link to the section already on show focuses it again; another Unit\'s link does not', () => {
  const m = mountArea('page', { rest: () => ({}) })
  const p = rig(m, `${ROUTE}&section=specialist_reviews`)
  p.tree()
  const focused = () => m.focusLog.filter(n => n === 'fc2-sr').length
  expect(focused()).toBe(1)
  reviewLinkFollowed(specialistsHref(WS, 'pr:9'))
  p.tree()
  expect(focused()).toBe(1)
  reviewLinkFollowed(specialistsHref(WS, 'pr:184'))
  p.tree()
  expect(focused()).toBe(2)
  setLocation('')
})
