// Settings: the harmless Desktop test. One read by ID, one reservation and one choice per test, then readback only: a lost,
// refused or inconsistent answer at either step, a remount, a restart or another profile never sends a second choice.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { HostNode, Mounted, MountOptions } from './harness'
import { byAttr, deferred, fire, find, findAll, get, makeEvent, mountArea, must, normText, patchHost, text, tick } from './harness'

type Rec = Record<string, unknown>
const ID = 'd_73b409ce8a25'
const RECEIPT = { id: 'd_8be6ac144b27', choice: 'confirm', surface: 'desktop', recorded_at: '2026-12-23T17:43:06+00:00' }
const EFFECT = 'Reserve this test’s only attempt, then record Confirm or Decline. An interruption can leave this test read-only with no choice recorded. No notification is sent and no work is authorized or resumed.'
const intent = (c: string) => (c === 'confirm' ? 'a' : 'b').repeat(64)

const probe = (o: Rec = {}): Rec => ({
  id: ID, version: '1', kind: 'decision_host_probe', state: 'open', question: 'Confirm this <b>harmless</b> probe?', effect: EFFECT,
  expires_at: new Date(Date.now() + 60_000).toISOString(), terms_digest: '9'.repeat(64), driver: false, intent_prefix_chars: 8, continuation: 'not_requested',
  choices: ['confirm', 'decline'].map(id => ({ id, label: id, intent: intent(id) })), receipt: null, desktop_test: true, can_submit: false, can_reserve: true, reserved: false, later_field: 1, ...o,
})
const closed = (o: Rec = {}): Rec => ({ choices: [], can_reserve: false, ...o })
const held = (base: Rec, o: Rec = {}): Rec => ({ ...base, ...closed({ reserved: true, ...o }) })
const decided = (base: Rec, receipt: Rec = {}): Rec => held(base, { state: 'decided', receipt: { ...RECEIPT, ...receipt } })
const RESERVATION = 'd_4e5f60718293'
const ack = (base: Rec, sent: unknown, o: Rec = {}): Rec => ({ request: held(base), attempt_id: (sent as Rec)['attempt_id'], reservation_id: RESERVATION, ...o })
const answer = (request: Rec, o: Rec = {}) => ({ request, receipt: request['receipt'], replayed: false, ...o })
const refusal = (status: number) => ({ status, body: { detail: { code: 'forbidden', message: 'RAW secret-token' } } })

// --- a host whose requests reach a named profile ---------------------------------------------------

function atom<T>(initial: T) {
  let value = initial
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set: (next: T) => { value = next; for (const l of [...listeners]) l() },
    subscribe: (l: () => void) => { l(); listeners.add(l); return () => { listeners.delete(l) } },
    count: () => listeners.size,
  }
}
const owner = atom<{ connectionId: string; profile: string } | null>(null)
const connectionId = atom<string | null>('local')
const gatewayProfile = atom<string>('default')
let restore: () => void = () => undefined
const hostState = (state: Rec) => { restore(); restore = patchHost({ state }) }

beforeEach(() => {
  owner.set(null); connectionId.set('local'); gatewayProfile.set('default')
  hostState({ focusedSessionOwner: owner, connectionId, gatewayProfile })
})
afterEach(() => { restore(); restore = () => undefined })

// --- page helpers ----------------------------------------------------------------------------------

const isTest = (path: string) => path.startsWith('/v2/decision-host/')
type Step = 'read' | 'reserve' | 'choose'
const stepOf = (path: string, method?: string): Step => (method !== 'POST' ? 'read' : path.includes('/reservations') ? 'reserve' : 'choose')
/** `rest` answering each of the test's requests from `next` (a throwing answer rejects). */
const serving = (next: (step: Step, body: unknown, path: string) => unknown, o: MountOptions = {}): MountOptions =>
  ({ ...o, rest: (path, opts) => (isTest(path) ? next(stepOf(path, opts?.method), opts?.body, path) : {}) })
/** `open` read, reserved for the click and answered with `reply` when the choice arrives. */
const answering = (open: Rec, reply: () => unknown): MountOptions =>
  serving((step, body) => (step === 'read' ? { request: open } : step === 'reserve' ? ack(open, body) : reply()))
const calls = (m: Mounted) => m.rests.filter(r => isTest(r.path))
const sentAt = (m: Mounted, step: Step) => calls(m).filter(r => stepOf(r.path, r.opts?.method) === step)
/** [reservation requests, choice sends] of one mount. */
const writes = (m: Mounted) => [sentAt(m, 'reserve').length, sentAt(m, 'choose').length]

const region = (m: Mounted): HostNode => get(m.render(), n => n.props['className'] === 'fc2-dt')
const actions = (m: Mounted): unknown[] => findAll(region(m), n => n.type === 'button' && n.props['data-action'] !== undefined).map(h => h.node.props['data-action'])
const phase = (m: Mounted): unknown => find(region(m), n => n.type === 'article')?.node.props['data-phase'] ?? 'entry'
const said = (m: Mounted): string => normText(get(region(m), byAttr('role', 'status')))
const click = async (m: Mounted, action: string) => { fire(find(region(m), byAttr('data-action', action))); m.render(); await tick(); m.render() }
const toggle = (m: Mounted) => { fire(find(region(m), byAttr('aria-controls', 'fc2-desktop-test'))) }
const field = (m: Mounted) => get(region(m), byAttr('id', 'fc2-dt-id'))
const type = (m: Mounted, id: string) => { (field(m).props['onChange'] as (e: unknown) => void)({ target: { value: id } }) }
async function lookUp(m: Mounted, id = ID): Promise<void> {
  type(m, id)
  const form = get(region(m), n => n.type === 'form')
  ;(form.props['onSubmit'] as (e: unknown) => void)(makeEvent())
  m.render()
  await tick()
  m.render()
}
const mount = (o: MountOptions): Mounted => { const m = mountArea('settings', o); m.render(); m.render(); toggle(m); m.render(); return m }
async function reviewed(o: MountOptions): Promise<Mounted> { const m = mount(o); await lookUp(m); return m }

// --- opening and review ------------------------------------------------------------------------------

describe('opening and review', () => {
  test('starts collapsed, explains the test, and requests nothing until an ID is reviewed', async () => {
    const open = probe()
    const m = mountArea('settings', serving(() => ({ request: open })))
    m.render()
    expect([find(region(m), n => n.type === 'form'), text(region(m)).includes('decision-host open')]).toEqual([null, false])
    toggle(m)
    const shown = normText(region(m))
    expect(shown).toContain('Neither choice authorizes or resumes work.')
    expect(shown).toContain('hermes factonio decision-host open --desktop --json')
    expect(get(region(m), byAttr('data-action', 'review-test')).props['disabled']).toBe(true)
    await lookUp(m, '   ')
    expect(calls(m)).toEqual([])
    await lookUp(m, ` ${ID} `)
    expect(calls(m)).toEqual([{ path: `/v2/decision-host/probes/${ID}?surface=desktop`, opts: null }])
    const terms = normText(region(m))
    for (const key of ['id', 'version', 'question', 'effect', 'terms_digest', 'expires_at']) expect(terms).toContain(String(open[key]))
    expect([phase(m), actions(m)]).toEqual(['ready', ['confirm', 'decline', 'check-again', 'change-id']])
    expect(find(region(m), n => n.type === 'b')).toBeNull()
    expect(said(m)).toStartWith('Ready to choose Compare these terms')
    expect(writes(m)).toEqual([0, 0])
    await click(m, 'change-id')
    expect([phase(m), field(m).props['value'], calls(m).length]).toEqual(['entry', '', 1])
  })

  test('anything but a complete Desktop test is unavailable and offers no choice', async () => {
    const two = probe()['choices'] as Rec[]
    const bad: unknown[] = [
      probe({ desktop_test: undefined }), probe({ desktop_test: 'true' }), probe({ can_submit: undefined }), probe({ can_submit: 0 }),
      probe({ can_submit: true }), probe({ can_submit: true, can_reserve: undefined, reserved: undefined }), probe({ can_reserve: undefined }), probe({ can_reserve: 1 }),
      probe({ reserved: true }), probe({ reserved: undefined }), probe({ can_reserve: false }), probe(closed({ reserved: null })), probe(closed({ reserved: 'false' })),
      probe(closed({ state: 'decided', receipt: RECEIPT })), probe(closed({ reserved: true, receipt: RECEIPT })), probe({ kind: 'plan' }),
      probe({ driver: true }), probe({ continuation: 'accepted' }), probe({ state: 'decided' }), probe({ state: 'paused' }), probe({ receipt: RECEIPT }),
      probe({ choices: [two[0]] }), probe({ choices: [two[0], two[0]] }), probe({ choices: [...two, { id: 'land', label: 'Land', intent: intent('x') }] }),
      probe({ choices: two.map(c => ({ ...c, intent: intent('x') })) }), probe({ choices: two.map(c => ({ ...c, label: ' ' })) }), probe({ choices: null }),
      probe({ version: 1 }), probe({ question: '' }), probe({ effect: null }), probe({ expires_at: 'soon' }), probe({ terms_digest: '9' }), probe({ id: 7 }),
      held(probe(), { state: 'decided' }), decided(probe(), { choice: 'land' }), decided(probe(), { id: 'x' }), probe(closed({ state: 'expired', receipt: RECEIPT })), null, 'text', [],
    ]
    for (const request of bad) {
      const m = await reviewed(serving(() => ({ request })))
      expect([request, phase(m), actions(m)]).toEqual([request, 'unavailable', ['change-id']])
    }
    for (const id of ['d_short', `${ID}/../x`, 'D_73B409CE8A25']) {
      const m = mount(serving(() => ({ request: probe() })))
      await lookUp(m, id)
      expect([phase(m), calls(m)]).toEqual(['unavailable', []])
    }
    const denied = await reviewed(serving(() => { throw refusal(403) }))
    expect([phase(denied), actions(denied), normText(region(denied)).includes('RAW')]).toEqual(['unavailable', ['change-id'], false])
  })

  test('another test, an ineligible request and a closed test show no choice', async () => {
    for (const [request, want] of [[probe({ id: 'd_000000000000' }), 'changed'], [probe(closed()), 'closed'], [probe(closed({ state: 'expired' })), 'expired'], [held(probe()), 'uncertain'], [held(probe(), { state: 'expired' }), 'expired'],
      [probe({ expires_at: new Date(Date.now() - 1).toISOString() }), 'expired']] as const) {
      const m = await reviewed(serving(() => ({ request })))
      expect([phase(m), actions(m).includes('confirm')]).toEqual([want, false])
    }
  })

  test('expiry closes a displayed review', async () => {
    const m = await reviewed(serving(() => ({ request: probe({ expires_at: new Date(Date.now() + 40).toISOString() }) })))
    expect(phase(m)).toBe('ready')
    const confirm = find(region(m), byAttr('data-action', 'confirm'))
    await new Promise(r => setTimeout(r, 60))
    fire(confirm)
    expect([phase(m), actions(m), writes(m)]).toEqual(['expired', ['change-id'], [0, 0]])
  })

  test('a host that does not name the profile it reaches is never asked', async () => {
    hostState({})
    const m = await reviewed(serving(() => ({ request: probe() })))
    expect([phase(m), calls(m)]).toEqual(['unavailable', []])
  })
})

// --- one explicit choice -------------------------------------------------------------------------------

describe('one explicit choice', () => {
  test('Confirm and Decline each reserve once, send once and show the matching receipt under the original terms', async () => {
    for (const choice of ['confirm', 'decline']) {
      const open = probe()
      const m = await reviewed(answering(open, () => answer(decided(open, { choice }))))
      const button = find(region(m), byAttr('data-action', choice))
      fire(button)
      fire(button)
      fire(find(region(m), byAttr('data-action', 'confirm')) ?? button)
      expect([phase(m), actions(m), normText(region(m)).includes(`Recording ${choice}…`)]).toEqual(['sending', [], true])
      await tick()
      expect([phase(m), actions(m), writes(m)]).toEqual(['recorded', ['check-again', 'change-id'], [1, 1]])
      const [reserve, choose] = [must(sentAt(m, 'reserve')[0]), must(sentAt(m, 'choose')[0])]
      const key = (must(reserve.opts).body as Rec)['attempt_id']
      expect(String(key)).toMatch(/^ak_[0-9a-f-]{36}$/)
      expect(reserve).toEqual({ path: `/v2/decision-host/probes/${ID}/reservations?surface=desktop`, opts: { method: 'POST', body: { version: '1', terms_digest: '9'.repeat(64), attempt_id: key } } })
      expect(choose).toEqual({ path: `/v2/decision-host/probes/${ID}/choices?surface=desktop`,
        opts: { method: 'POST', body: { version: '1', choice, inputs: {}, idempotency_key: key, intent: intent(choice), reservation_id: RESERVATION } } })
      const shown = normText(region(m))
      for (const v of [open['question'], EFFECT, open['terms_digest'], RECEIPT.id, choice, RECEIPT.recorded_at, 'desktop', 'not_requested', `decision-host show ${ID} --json`]) expect(shown).toContain(String(v))
      expect(shown).toContain('This receipt does not prove who sent the choice')
    }
  })

  test('a standing or replayed receipt reads the same way', async () => {
    const standing = await reviewed(serving(() => ({ request: decided(probe()) })))
    expect([phase(standing), actions(standing)]).toEqual(['recorded', ['check-again', 'change-id']])
    const open = probe()
    const replay = await reviewed(answering(open, () => answer(decided(open), { replayed: true })))
    await click(replay, 'confirm')
    expect(phase(replay)).toBe('recorded')
  })

  test('an explicit refusal of either step stops the trial without raw errors, even when the test still reads open', async () => {
    for (const status of [401, 403, 404, 409, 422]) {
      for (const refused of ['reserve', 'choose']) {
        const open = probe()
        const m = await reviewed(serving((step, body) => { if (step === refused) throw refusal(status); return step === 'read' ? { request: open } : ack(open, body) }))
        await click(m, 'decline')
        const sent = [1, refused === 'reserve' ? 0 : 1]
        expect([status, phase(m), actions(m), writes(m)]).toEqual([status, 'refused', ['check-again'], sent])
        await click(m, 'check-again')
        expect([phase(m), actions(m), writes(m), normText(region(m)).includes('RAW')]).toEqual(['refused', ['check-again'], sent, false])
      }
    }
  })

  test('only an exact acknowledgement of this click sends the choice', async () => {
    const open = probe()
    const cases: readonly ((sent: unknown) => unknown)[] = [
      () => null, () => ({}), () => 'ok', () => ({ request: held(open) }), sent => ack(open, sent, { attempt_id: 'ak_other' }), sent => ack(open, sent, { attempt_id: undefined }),
      ...[undefined, null, '', 'd_short', 7, `${RESERVATION}\n`].map(reservation_id => (sent: unknown) => ack(open, sent, { reservation_id })),
      ...[open, probe(closed()), decided(open), held(open, { state: 'expired' }), held(open, { can_submit: true }), held(open, { id: 'd_000000000000' }), held(open, { version: '2' }), held(open, { effect: 'Other.' }),
        held(open, { terms_digest: '8'.repeat(64) }), held(open, { choices: open['choices'] }), held(open, { driver: true })].map(request => (sent: unknown) => ack(open, sent, { request })),
    ]
    for (const [n, reply] of cases.entries()) {
      const m = await reviewed(serving((step, body) => (step === 'read' ? { request: open } : reply(body))))
      await click(m, 'confirm')
      expect([n, phase(m), actions(m), writes(m)]).toEqual([n, 'uncertain', ['check-again'], [1, 0]])
      expect(said(m)).toContain('No choice was sent from this view.')
      await click(m, 'check-again')
      expect([n, phase(m), actions(m), writes(m)]).toEqual([n, 'uncertain', ['check-again'], [1, 0]])
    }
  })

  test('an acknowledgement after the reviewed expiry sends nothing', async () => {
    const open = probe({ expires_at: new Date(Date.now() + 40).toISOString() })
    const pending = deferred<unknown>()
    let sent: unknown
    const m = await reviewed(serving((step, body) => { if (step === 'read') return { request: open }; sent = body; return pending.promise }))
    await click(m, 'confirm')
    await new Promise(r => setTimeout(r, 60))
    pending.resolve(ack(open, sent))
    await tick()
    expect([phase(m), actions(m), writes(m)]).toEqual(['uncertain', ['check-again'], [1, 0]])
    expect(said(m)).toContain('The test was reserved, but this review ended first. No choice was sent from this view.')
  })
})

// --- uncertainty ---------------------------------------------------------------------------------------

describe('uncertain delivery', () => {
  test('lost, failed and unusable answers to a sent choice lock both choices; only readback of the receipt resolves them', async () => {
    const open = probe()
    const full = answer(decided(open))
    const lost: unknown[] = [null, {}, { request: open, receipt: null, replayed: false }, { ...full, replayed: undefined }, { ...full, receipt: null }, { request: full.request }]
    const failing = [new Error('socket hang up'), { status: 500, body: {} }, { status: 503, body: { detail: { code: 'store_unavailable', message: 'RAW' } } }]
    for (const [reply, rejects] of [...lost.map(r => [r, false] as const), ...failing.map(r => [r, true] as const)]) {
      let served: unknown = open
      const m = await reviewed(serving((step, body) => { if (step === 'choose' && rejects) throw reply; return step === 'choose' ? reply : step === 'reserve' ? ack(open, body) : { request: served } }))
      await click(m, 'confirm')
      expect([reply, phase(m), actions(m)]).toEqual([reply, 'uncertain', ['check-again']])
      expect(said(m)).toStartWith('Outcome uncertain · confirm')
      for (const next of [open, held(open), held(open, { state: 'expired' }), 'garbage']) {
        served = next
        await click(m, 'check-again')
        expect([phase(m), actions(m)]).toEqual(['uncertain', ['check-again']])
        expect(said(m)).toContain('Your choice may still be recorded.')
      }
      expect(normText(region(m))).toContain(String(open['terms_digest']))
      served = decided(open)
      await click(m, 'check-again')
      expect([phase(m), writes(m)]).toEqual(['recorded', [1, 1]])
    }
  })

  test('a receipt or test that does not match names the field and never claims success', async () => {
    const open = probe()
    const cases: readonly [Rec, Rec, string, string][] = [
      [decided(open, { choice: 'decline' }), {}, 'mismatch', 'The returned choice differs from confirm.'],
      [decided(open, { surface: 'dashboard' }), {}, 'mismatch', 'The returned audience differs.'],
      [decided(open), { receipt: { ...RECEIPT, id: 'd_000000000001' } }, 'mismatch', 'The returned receipt ID differs.'],
      [decided(open), { receipt: { ...RECEIPT, recorded_at: '2026-12-23T17:43:07+00:00' } }, 'mismatch', 'The returned recorded time differs.'],
      [decided({ ...open, id: 'd_000000000001' }), {}, 'changed', 'The returned test ID differs.'],
      [decided({ ...open, terms_digest: '8'.repeat(64) }), {}, 'changed', 'The returned terms digest differs.'],
      [decided({ ...open, version: '2' }), {}, 'changed', 'The returned version differs.'],
    ]
    for (const [request, o, want, reason] of cases) {
      const m = await reviewed(answering(open, () => answer(request, o)))
      await click(m, 'confirm')
      expect([phase(m), actions(m)]).toEqual([want, ['check-again']])
      const shown = normText(region(m))
      expect([shown.includes(reason), shown.includes('Test choice recorded'), shown.includes(String(open['terms_digest']))]).toEqual([true, false, true])
      await click(m, 'check-again')
      expect([phase(m), writes(m)]).toEqual(['uncertain', [1, 1]])
    }
  })

  test('a refresh never swaps the reviewed terms or a known receipt, and a failed one offers no stale choice', async () => {
    const open = probe()
    let served: unknown = open
    const m = await reviewed(serving(() => { if (served === null) throw new Error('offline'); return { request: served } }))
    served = null
    await click(m, 'check-again')
    expect([phase(m), actions(m), normText(region(m)).includes(String(open['terms_digest']))]).toEqual(['stale', ['check-again', 'change-id'], true])
    served = { ...open, effect: 'Something else.' }
    await click(m, 'check-again')
    expect([phase(m), actions(m), normText(region(m)).includes('Something else.')]).toEqual(['changed', ['check-again'], false])
    served = decided(open)
    await click(m, 'check-again')
    expect(phase(m)).toBe('recorded')
    served = null
    await click(m, 'check-again')
    expect([phase(m), normText(region(m)).includes(RECEIPT.id)]).toEqual(['stale', true])
    for (const later of [decided(open, { id: 'd_000000000001' }), open, held(open)]) {
      served = later
      await click(m, 'check-again')
      expect([phase(m), actions(m)]).toEqual(['mismatch', ['check-again']])
    }
  })
})

// --- one attempt per test, against a server that keeps it ---------------------------------------------------

type Leg = 'answers' | 'never arrives' | 'loses its answer'
/** A server that commits at most one reservation and one receipt per test, like Factonio, and counts what reached it. A leg
 * may lose the request before the server sees it or lose the answer after it commits. */
function makeServer() {
  const expires_at = new Date(Date.now() + 20 * 60_000).toISOString()
  const reservations = new Map<string, Rec>()
  const receipts = new Map<string, Rec>()
  const sends: string[] = []
  const legs = { reserve: 'answers' as Leg, choose: 'answers' as Leg }
  /** Makes reads serve the test as it was before any reservation. */
  const stale = { on: false }
  const base = (id: string): Rec => probe({ id, expires_at })
  const view = (id: string): Rec => {
    const receipt = receipts.get(id)
    if (stale.on || !reservations.has(id)) return base(id)
    return receipt ? { ...held(base(id)), state: 'decided', receipt } : held(base(id))
  }
  const commit = (step: 'reserve' | 'choose', id: string, body: Rec): unknown => {
    const mine = reservations.get(id)
    if (step === 'reserve') {
      if (mine) throw refusal(409)
      reservations.set(id, { attempt: body['attempt_id'], id: `d_${String(reservations.size).padStart(12, 'a')}` })
      return { request: view(id), attempt_id: body['attempt_id'], reservation_id: must(reservations.get(id))['id'] }
    }
    if (!mine || receipts.has(id) || mine['id'] !== body['reservation_id'] || mine['attempt'] !== body['idempotency_key'] || body['intent'] !== intent(String(body['choice']))) throw refusal(409)
    receipts.set(id, { ...RECEIPT, choice: body['choice'] })
    return answer(view(id))
  }
  /** A new Desktop: another window, or the same one after a restart that kept nothing. */
  const opts = (): MountOptions => serving((step, body, path) => {
    const id = must(/d_[0-9a-f]{12}/.exec(path)?.[0])
    if (step === 'read') return { request: view(id) }
    if (step === 'choose') sends.push(id)
    if (legs[step] === 'never arrives') throw new Error('offline')
    const reply = commit(step, id, body as Rec)
    if (legs[step] === 'loses its answer') throw new Error('socket hang up')
    return reply
  }, { ctx: { storage: { get: () => { throw new Error('storage') }, set: () => { throw new Error('storage') } } } })
  /** Review `id` in a new Desktop and make `choice` if it is offered. */
  const attempt = async (choice: string, id = ID): Promise<Mounted> => {
    const m = mount(opts())
    await lookUp(m, id)
    if (actions(m).includes(choice)) await click(m, choice)
    return m
  }
  return { legs, stale, opts, attempt, view, counts: () => ({ reserved: reservations.size, sends: sends.length, receipts: receipts.size }) }
}

describe('one attempt per test', () => {
  test('each lost request or answer sends at most one choice, also from a restarted Desktop with no storage', async () => {
    const cases: readonly [Partial<Record<'reserve' | 'choose', Leg>>, { reserved: number; sends: number; receipts: number }, string, string][] = [
      [{ reserve: 'loses its answer' }, { reserved: 1, sends: 0, receipts: 0 }, 'uncertain', 'No choice was sent from this view.'],
      [{ choose: 'never arrives' }, { reserved: 1, sends: 1, receipts: 0 }, 'uncertain', 'Your choice may still be recorded.'],
      [{ choose: 'loses its answer' }, { reserved: 1, sends: 1, receipts: 1 }, 'recorded', 'Your choice may still be recorded.'],
    ]
    for (const [legs, want, later, tail] of cases) {
      const server = makeServer()
      Object.assign(server.legs, legs)
      const first = await server.attempt('confirm')
      expect([phase(first), actions(first), said(first).startsWith('Outcome uncertain · confirm'), said(first).endsWith(`${tail} Do not submit again. Check again only reads this test.`)]).toEqual(['uncertain', ['check-again'], true, true])
      Object.assign(server.legs, { reserve: 'answers', choose: 'answers' })
      const restarted = await server.attempt('decline')
      expect([phase(restarted), actions(restarted).includes('decline'), writes(restarted), server.counts()]).toEqual([later, false, [0, 0], want])
      if (later === 'uncertain') {
        expect(said(restarted)).toStartWith("Outcome uncertain This test's only attempt is already reserved, with no choice recorded. This view cannot tell which choice")
        expect(said(restarted)).not.toMatch(/confirm|decline/)
      }
      for (const m of [first, restarted]) {
        await click(m, 'check-again')
        expect([phase(m), actions(m).includes('confirm'), server.counts()]).toEqual([later, false, want])
      }
    }
  })

  test('a reservation request that never arrived keeps its view read-only; a separate fresh review may make a new attempt', async () => {
    const server = makeServer()
    server.legs.reserve = 'never arrives'
    const first = await server.attempt('confirm')
    server.legs.reserve = 'answers'
    await click(first, 'check-again')
    expect([phase(first), actions(first), server.counts()]).toEqual(['uncertain', ['check-again'], { reserved: 0, sends: 0, receipts: 0 }])
    expect(said(first)).toContain('The test reads open and not reserved as of this check. No choice was sent from this view.')
    expect(phase(await server.attempt('decline'))).toBe('recorded')
    expect(server.counts()).toEqual({ reserved: 1, sends: 1, receipts: 1 })
    await click(first, 'check-again')
    expect([phase(first), normText(region(first)).includes('The returned choice differs from confirm.')]).toEqual(['mismatch', true])
  })

  test('two windows that reviewed the same test choose opposite answers: only the winner sends one', async () => {
    for (const [one, two] of [['confirm', 'decline'], ['decline', 'confirm']] as const) {
      const server = makeServer()
      const [a, b] = [await server.attempt('none'), await server.attempt('none')]
      expect([phase(a), phase(b)]).toEqual(['ready', 'ready'])
      fire(find(region(a), byAttr('data-action', one)))
      fire(find(region(b), byAttr('data-action', two)))
      await tick()
      expect([phase(a), phase(b), writes(a), writes(b), server.counts()]).toEqual(['recorded', 'refused', [1, 1], [1, 0], { reserved: 1, sends: 1, receipts: 1 }])
      await click(b, 'check-again')
      expect([phase(b), normText(region(b)).includes('Test choice recorded'), writes(b)]).toEqual(['mismatch', false, [1, 0]])
    }
  })

  test('an older open read never unlocks a test this window saw reserved or recorded', async () => {
    for (const [choose, before] of [['never arrives', 'uncertain'], ['answers', 'recorded']] as const) {
      const server = makeServer()
      server.legs.choose = choose
      const sender = await server.attempt('confirm')
      const reader = await server.attempt('none')
      expect([phase(sender), phase(reader)]).toEqual([before, before])
      server.stale.on = true
      for (const m of [sender, reader]) {
        await click(m, 'check-again')
        expect([phase(m), actions(m)]).toEqual([before === 'recorded' ? 'mismatch' : 'uncertain', ['check-again']])
        m.unmount()
        for (let n = 0; n < 2; n++) m.render()
        if (find(region(m), n => n.type === 'form') === null) toggle(m)
        await lookUp(m)
        expect([phase(m), actions(m)]).toEqual(['uncertain', ['check-again']])
      }
      expect([writes(sender), writes(reader)]).toEqual([[1, 1], [0, 0]])
    }
  })

  test('many live tests with lost choices never unlock an earlier one, and a fresh one still works', async () => {
    const server = makeServer()
    server.legs.choose = 'never arrives'
    const ids = [ID, ...Array.from({ length: 60 }, (_, n) => `d_${n.toString(16).padStart(12, '0')}`)]
    for (const id of ids) expect(phase(await server.attempt('confirm', id))).toBe('uncertain')
    server.legs.choose = 'answers'
    for (const id of ids) {
      const again = await server.attempt('decline', id)
      expect([id, phase(again), actions(again), writes(again)]).toEqual([id, 'uncertain', ['check-again'], [0, 0]])
    }
    expect(server.counts()).toEqual({ reserved: 61, sends: 61, receipts: 0 })
    expect(phase(await server.attempt('decline', 'd_ffffffffffff'))).toBe('recorded')
    expect(server.counts()).toEqual({ reserved: 62, sends: 62, receipts: 1 })
  })
})

// --- remounts and profiles ------------------------------------------------------------------------------

describe('remounts and profiles', () => {
  test('leaving Settings while the reservation is pending abandons the click: its late acknowledgement sends nothing', async () => {
    const open = probe()
    const pending = deferred<unknown>()
    let sent: unknown
    const m = await reviewed(serving((step, body) => { if (step === 'read') return { request: open }; sent = body; return pending.promise }))
    await click(m, 'decline')
    toggle(m)
    m.render()
    toggle(m)
    expect([phase(m), actions(m)]).toEqual(['sending', []])
    m.unmount()
    expect([owner.count(), connectionId.count(), gatewayProfile.count()]).toEqual([0, 0, 0])
    m.render()
    m.render()
    if (find(region(m), n => n.type === 'form') === null) toggle(m)
    await lookUp(m)
    expect([phase(m), actions(m), said(m).startsWith('Outcome uncertain · decline')]).toEqual(['uncertain', ['check-again'], true])
    pending.resolve(ack(open, sent))
    await tick()
    await click(m, 'check-again')
    expect([phase(m), actions(m), writes(m)]).toEqual(['uncertain', ['check-again'], [1, 0]])
  })

  test('a profile or connection change drops the late answer of either step and redirects nothing, even after switching back', async () => {
    const back = () => { owner.set(null); connectionId.set('local'); gatewayProfile.set('default') }
    for (const change of [() => gatewayProfile.set('work'), () => connectionId.set('box'), () => owner.set({ connectionId: 'local', profile: 'work' })]) {
      for (const waiting of ['reserve', 'choose']) {
        for (const returns of [false, true]) {
          back()
          const open = probe()
          const pending = deferred<unknown>()
          let body: unknown
          const m = await reviewed(serving((step, sent) => {
            if (step === 'reserve') body = sent
            return step === waiting ? pending.promise : step === 'reserve' ? ack(open, sent) : { request: open }
          }))
          await click(m, 'confirm')
          const sent = [1, waiting === 'reserve' ? 0 : 1]
          change()
          expect([phase(m), said(m), normText(region(m)).includes(ID)]).toEqual(['entry', 'Profile changed. Review a test in this profile.', false])
          if (returns) back()
          pending.resolve(waiting === 'reserve' ? ack(open, body) : answer(decided(open)))
          await tick()
          expect([phase(m), normText(region(m)).includes(RECEIPT.id), writes(m)]).toEqual(['entry', false, sent])
          await lookUp(m)
          expect([phase(m), actions(m), said(m).includes('confirm'), writes(m)]).toEqual(['uncertain', ['check-again'], returns, sent])
        }
      }
    }
  })

  test('an unchanged scope keeps the review; a change the host did not announce is caught before a request, a choice or an answer', async () => {
    const m = await reviewed(serving(() => ({ request: probe() })))
    gatewayProfile.set('default')
    owner.set({ connectionId: '', profile: 'default' })
    expect(phase(m)).toBe('ready')
    const quiet = { profile: 'default' }
    hostState({ gatewayProfile: { get: () => quiet.profile, subscribe: () => () => undefined } })
    for (const action of ['confirm', 'check-again']) {
      quiet.profile = 'default'
      const other = await reviewed(serving(() => ({ request: probe() })))
      quiet.profile = 'work'
      await click(other, action)
      expect([phase(other), calls(other).length]).toEqual(['entry', 1])
    }
    quiet.profile = 'default'
    const open = probe()
    const moved = await reviewed(serving((step, body) => { if (step === 'read') return { request: open }; quiet.profile = 'work'; return ack(open, body) }))
    await click(moved, 'confirm')
    expect([phase(moved), writes(moved)]).toEqual(['entry', [1, 0]])
    quiet.profile = 'default'
    const pending = deferred<unknown>()
    const late = await reviewed(serving(() => pending.promise))
    quiet.profile = 'work'
    pending.resolve({ request: probe() })
    await tick()
    expect(phase(late)).toBe('entry')
  })
})

// --- keyboard and focus -------------------------------------------------------------------------------

test('focus moves to the status, never to a choice, and stays with other settings when it is there', async () => {
  const open = probe()
  const m = await reviewed(serving(() => ({ request: open })))
  expect([m.focusLog.at(0), m.focusLog.at(-1)]).toEqual(['Loading test…', 'Ready to choose'])
  await click(m, 'change-id')
  expect(m.focusLog.at(-1)).toBe('fc2-dt-id')
  await lookUp(m)
  expect(get(region(m), n => n.type === 'article').props['tabIndex']).toBe(-1)
  const doc = globalThis.document as unknown as Rec
  const before = m.focusLog.length
  doc['activeElement'] = {}
  try {
    await click(m, 'check-again')
    expect([phase(m), m.focusLog.length]).toEqual(['ready', before])
  } finally { delete doc['activeElement'] }
})
