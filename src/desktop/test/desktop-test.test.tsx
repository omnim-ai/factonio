// Settings: the harmless Desktop test. One read by ID, one submission per test, then readback only: a lost, refused or
// inconsistent answer, a remount, a restart or another profile never reopens or redirects a choice.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { HostNode, Mounted, MountOptions } from './harness'
import { byAttr, deferred, fire, find, findAll, get, makeEvent, makeStorage, mountArea, must, normText, patchHost, text, tick } from './harness'

type Rec = Record<string, unknown>
const ID = 'd_73b409ce8a25'
const RECEIPT = { id: 'd_8be6ac144b27', choice: 'confirm', surface: 'desktop', recorded_at: '2026-12-23T17:43:06+00:00' }
const intent = (c: string) => (c === 'confirm' ? 'a' : 'b').repeat(64)

const probe = (o: Rec = {}): Rec => ({
  id: ID, version: '1', kind: 'decision_host_probe', state: 'open', question: 'Confirm this <b>harmless</b> probe?', effect: 'Records only this choice.',
  expires_at: new Date(Date.now() + 60_000).toISOString(), terms_digest: '9'.repeat(64), driver: false, intent_prefix_chars: 8, continuation: 'not_requested',
  choices: ['confirm', 'decline'].map(id => ({ id, label: id, intent: intent(id) })), receipt: null, desktop_test: true, can_submit: true, later_field: 1, ...o,
})
const closed = (o: Rec = {}): Rec => ({ choices: [], can_submit: false, ...o })
const decided = (base: Rec, receipt: Rec = {}): Rec => ({ ...base, ...closed({ state: 'decided', receipt: { ...RECEIPT, ...receipt } }) })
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
/** `rest` answering the test's requests from `next` (a throwing answer rejects). */
const serving = (next: (path: string, post: boolean) => unknown, o: MountOptions = {}): MountOptions =>
  ({ ...o, rest: (path, opts) => (isTest(path) ? next(path, opts?.method === 'POST') : {}) })
const calls = (m: Mounted) => m.rests.filter(r => isTest(r.path))
const posts = (m: Mounted) => calls(m).filter(r => r.opts?.method === 'POST')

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
    expect(posts(m)).toEqual([])
    await click(m, 'change-id')
    expect([phase(m), field(m).props['value'], calls(m).length]).toEqual(['entry', '', 1])
  })

  test('anything but a complete Desktop test is unavailable and offers no choice', async () => {
    const two = probe()['choices'] as Rec[]
    const bad: unknown[] = [
      probe({ desktop_test: undefined }), probe({ desktop_test: 'true' }), probe({ can_submit: undefined }), probe({ can_submit: 1 }), probe({ kind: 'plan' }),
      probe({ driver: true }), probe({ continuation: 'accepted' }), probe({ state: 'decided' }), probe({ state: 'paused' }), probe({ receipt: RECEIPT }),
      probe({ choices: [two[0]] }), probe({ choices: [two[0], two[0]] }), probe({ choices: [...two, { id: 'land', label: 'Land', intent: intent('x') }] }),
      probe({ choices: two.map(c => ({ ...c, intent: intent('x') })) }), probe({ choices: two.map(c => ({ ...c, label: ' ' })) }), probe({ choices: null }),
      probe({ version: 1 }), probe({ question: '' }), probe({ effect: null }), probe({ expires_at: 'soon' }), probe({ terms_digest: '9' }), probe({ id: 7 }),
      probe({ can_submit: false }), probe(closed({ state: 'decided' })), probe(closed({ state: 'decided', receipt: { ...RECEIPT, choice: 'land' } })),
      probe(closed({ state: 'decided', receipt: { ...RECEIPT, id: 'x' } })), probe(closed({ state: 'expired', receipt: RECEIPT })), null, 'text', [],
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
    for (const [request, want] of [[probe({ id: 'd_000000000000' }), 'changed'], [probe(closed()), 'closed'], [probe(closed({ state: 'expired' })), 'expired'],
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
    expect([phase(m), actions(m), posts(m)]).toEqual(['expired', ['change-id'], []])
  })

  test('a host that does not name the profile it reaches is never asked', async () => {
    hostState({})
    const m = await reviewed(serving(() => ({ request: probe() })))
    expect([phase(m), calls(m)]).toEqual(['unavailable', []])
  })
})

// --- one explicit choice -------------------------------------------------------------------------------

describe('one explicit choice', () => {
  test('Confirm and Decline each submit once and show the matching receipt under the original terms', async () => {
    for (const choice of ['confirm', 'decline']) {
      const open = probe()
      const m = await reviewed(serving((_p, post) => (post ? answer(decided(open, { choice })) : { request: open })))
      const button = find(region(m), byAttr('data-action', choice))
      fire(button)
      fire(button)
      fire(find(region(m), byAttr('data-action', 'confirm')) ?? button)
      expect([phase(m), actions(m), normText(region(m)).includes(`Recording ${choice}…`)]).toEqual(['sending', [], true])
      await tick()
      expect([phase(m), actions(m)]).toEqual(['recorded', ['check-again', 'change-id']])
      const sent = must(posts(m)[0])
      const body = sent.opts?.body as Rec
      expect([posts(m).length, sent.path]).toEqual([1, `/v2/decision-host/probes/${ID}/choices?surface=desktop`])
      expect(body).toEqual({ version: '1', choice, inputs: {}, idempotency_key: body['idempotency_key'], intent: intent(choice) })
      expect(String(body['idempotency_key'])).toMatch(/^ak_[0-9a-f-]{36}$/)
      const shown = normText(region(m))
      for (const v of [open['question'], open['terms_digest'], RECEIPT.id, choice, RECEIPT.recorded_at, 'desktop', 'not_requested', `decision-host show ${ID} --json`]) expect(shown).toContain(String(v))
      expect(shown).toContain('This receipt does not prove who sent the choice')
    }
  })

  test('a standing or replayed receipt reads the same way', async () => {
    const standing = await reviewed(serving(() => ({ request: decided(probe()) })))
    expect([phase(standing), actions(standing)]).toEqual(['recorded', ['check-again', 'change-id']])
    const open = probe()
    const replay = await reviewed(serving((_p, post) => (post ? answer(decided(open), { replayed: true }) : { request: open })))
    await click(replay, 'confirm')
    expect(phase(replay)).toBe('recorded')
  })

  test('an explicit refusal stops the trial without raw errors, even when the test still reads open', async () => {
    for (const status of [401, 403, 404, 409, 422]) {
      const open = probe()
      const m = await reviewed(serving((_p, post) => { if (post) throw refusal(status); return { request: open } }))
      await click(m, 'decline')
      expect([status, phase(m), actions(m)]).toEqual([status, 'refused', ['check-again']])
      await click(m, 'check-again')
      expect([phase(m), actions(m), posts(m).length, normText(region(m)).includes('RAW')]).toEqual(['refused', ['check-again'], 1, false])
    }
  })
})

// --- uncertainty ---------------------------------------------------------------------------------------

describe('uncertain delivery', () => {
  test('lost, failed and unusable answers lock both choices; only readback of the receipt resolves them', async () => {
    const open = probe()
    const full = answer(decided(open))
    const lost: unknown[] = [null, {}, { request: open, receipt: null, replayed: false }, { ...full, replayed: undefined }, { ...full, receipt: null }, { request: full.request }]
    const failing = [new Error('socket hang up'), { status: 500, body: {} }, { status: 503, body: { detail: { code: 'store_unavailable', message: 'RAW' } } }]
    for (const [reply, rejects] of [...lost.map(r => [r, false] as const), ...failing.map(r => [r, true] as const)]) {
      let served: unknown = open
      const m = await reviewed(serving((_p, post) => { if (post && rejects) throw reply; return post ? reply : { request: served } }))
      await click(m, 'confirm')
      expect([reply, phase(m), actions(m)]).toEqual([reply, 'uncertain', ['check-again']])
      expect(said(m)).toStartWith('Outcome uncertain · confirm')
      for (const next of [open, probe({ ...open, ...closed({ state: 'expired' }) }), 'garbage']) {
        served = next
        await click(m, 'check-again')
        expect([phase(m), actions(m)]).toEqual(['uncertain', ['check-again']])
      }
      expect(normText(region(m))).toContain(String(open['terms_digest']))
      served = decided(open)
      await click(m, 'check-again')
      expect([phase(m), posts(m).length]).toEqual(['recorded', 1])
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
      const m = await reviewed(serving((_p, post) => (post ? answer(request, o) : { request: open })))
      await click(m, 'confirm')
      expect([phase(m), actions(m)]).toEqual([want, ['check-again']])
      const shown = normText(region(m))
      expect([shown.includes(reason), shown.includes('Test choice recorded'), shown.includes(String(open['terms_digest']))]).toEqual([true, false, true])
      await click(m, 'check-again')
      expect([phase(m), posts(m).length]).toEqual(['uncertain', 1])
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
    for (const later of [decided(open, { id: 'd_000000000001' }), open]) {
      served = later
      await click(m, 'check-again')
      expect([phase(m), actions(m)]).toEqual(['mismatch', ['check-again']])
    }
  })
})

// --- locks across mounts and profiles ---------------------------------------------------------------

describe('remounts and profiles', () => {
  test('a pending or lost choice stays locked across collapse, a remount and a restart', async () => {
    const open = probe()
    const storage = makeStorage()
    const pending = deferred<unknown>()
    const opts = serving((_p, post) => (post ? pending.promise : { request: open }), { storage })
    const first = await reviewed(opts)
    await click(first, 'decline')
    toggle(first)
    first.render()
    toggle(first)
    expect([phase(first), actions(first)]).toEqual(['sending', []])
    first.unmount()
    expect([owner.count(), connectionId.count(), gatewayProfile.count()]).toEqual([0, 0, 0])
    const second = await reviewed(opts)
    expect([phase(second), actions(second), posts(second)]).toEqual(['uncertain', ['check-again'], []])
    expect(said(second)).toStartWith('Outcome uncertain · decline')
    pending.resolve(answer(decided(open, { choice: 'decline' })))
    await tick()
    expect(phase(second)).toBe('uncertain')
    const offline = await reviewed(serving(() => { throw new Error('offline') }, { storage }))
    expect([phase(offline), actions(offline)]).toEqual(['uncertain', ['check-again']])
    const swapped = await reviewed(serving(() => ({ request: { ...open, version: '2' } }), { storage }))
    expect([phase(swapped), actions(swapped)]).toEqual(['changed', ['check-again']])
    const settled = await reviewed(serving(() => ({ request: decided(open, { choice: 'decline' }) }), { storage }))
    expect([phase(settled), actions(settled)]).toEqual(['recorded', ['check-again', 'change-id']])
    const older = await reviewed(serving(() => ({ request: open }), { storage }))
    expect([phase(older), actions(older)]).toEqual(['uncertain', ['check-again']])
  })

  test('two reviews of one test cannot both submit', async () => {
    const open = probe()
    const opts = serving((_p, post) => (post ? new Promise(() => undefined) : { request: open }), { storage: makeStorage() })
    const [a, b] = [await reviewed(opts), await reviewed(opts)]
    await click(a, 'confirm')
    await click(b, 'decline')
    expect([phase(a), phase(b), posts(a).length, posts(b).length]).toEqual(['sending', 'uncertain', 1, 0])
  })

  test('a profile or connection change clears the review and drops the late answer', async () => {
    for (const change of [() => gatewayProfile.set('work'), () => connectionId.set('box'), () => owner.set({ connectionId: 'local', profile: 'work' })]) {
      owner.set(null); connectionId.set('local'); gatewayProfile.set('default')
      const open = probe()
      const pending = deferred<unknown>()
      let served: unknown = open
      const m = await reviewed(serving((_p, post) => (post ? pending.promise : { request: served })))
      await click(m, 'confirm')
      change()
      expect([phase(m), said(m), normText(region(m)).includes(ID)]).toEqual(['entry', 'Profile changed. Review a test in this profile.', false])
      pending.resolve(answer(decided(open)))
      await tick()
      expect([phase(m), normText(region(m)).includes(RECEIPT.id)]).toEqual(['entry', false])
      await lookUp(m)
      expect([phase(m), actions(m), said(m).includes('confirm'), said(m).includes('another profile or connection')]).toEqual(['uncertain', ['check-again'], false, true])
      served = decided(open)
      await click(m, 'check-again')
      expect([phase(m), posts(m).length]).toEqual(['recorded', 1])
    }
  })

  test('an unchanged scope keeps the review; a change the host did not announce is caught before a request or an answer', async () => {
    const m = await reviewed(serving((_p, post) => (post ? {} : { request: probe() })))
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
    const pending = deferred<unknown>()
    const late = await reviewed(serving(() => pending.promise))
    quiet.profile = 'work'
    pending.resolve({ request: probe() })
    await tick()
    expect(phase(late)).toBe('entry')
  })
})

// --- locks and storage ---------------------------------------------------------------------------------

describe('submission locks', () => {
  const LOCK = `desktop-test.attempt.${ID}`
  const fallback = <T,>(_k: string, fb: T): T => fb
  const throws = (): never => { throw new Error('storage') }
  const drop = () => undefined
  /** A backend whose tests stay open while every submission's answer is lost; `sent` lists the IDs submitted, over all mounts. */
  function losing(storage: unknown) {
    const sent: string[] = []
    const expires_at = new Date(Date.now() + 20 * 60_000).toISOString()
    const opts = serving((path, post) => {
      const id = must(/d_[0-9a-f]{12}/.exec(path)?.[0])
      if (!post) return { request: probe({ id, expires_at }) }
      sent.push(id)
      throw new Error('lost')
    }, { ctx: { storage } })
    /** Review `id` in a fresh SDK context, as after a restart, and make `choice` if it is offered. */
    const attempt = async (choice: string, id = ID): Promise<Mounted> => {
      const m = mount(opts)
      await lookUp(m, id)
      if (actions(m).includes(choice)) await click(m, choice)
      return m
    }
    return { sent, attempt, opts }
  }
  const expectNoLock = (m: Mounted) => {
    expect([phase(m), actions(m)]).toEqual(['unlockable', ['check-again', 'change-id']])
    expect(said(m)).toStartWith('Test unavailable This Desktop cannot save a submission lock, so no choice is offered. Nothing was sent from this review.')
    expect(normText(region(m))).toContain('9'.repeat(64))
  }

  test('storage that cannot keep a lock offers no choice and sends nothing, before and after a restart', async () => {
    const kept = makeStorage()
    const broken = [
      { get: fallback, set: () => false }, { get: throws, set: throws }, { get: fallback, set: drop }, { get: throws, set: drop },
      { get: fallback, set: throws }, { get: fallback, set: kept.set }, { get: () => 'other', set: drop },
    ]
    for (const storage of broken) {
      const { sent, attempt } = losing(storage)
      const first = await attempt('confirm')
      expectNoLock(first)
      await click(first, 'check-again')
      expectNoLock(first)
      expectNoLock(await attempt('decline'))
      expect(sent).toEqual([])
    }
    const working = losing(makeStorage())
    expect(phase(await working.attempt('confirm'))).toBe('uncertain')
    const again = await working.attempt('decline')
    expect([phase(again), actions(again), said(again).startsWith('Outcome uncertain · confirm'), working.sent]).toEqual(['uncertain', ['check-again'], true, [ID]])
  })

  test('storage that fails or fills up after the review stops the click; once it works, the choice is sent once', async () => {
    for (const set of [() => false, throws, drop]) {
      for (const full of [false, true]) {
        const kept = makeStorage()
        let working = true
        const { sent, attempt, opts } = losing({ get: kept.get, set: (k: string, v: unknown) => (working || (full && k !== LOCK) ? kept.set(k, v) : set()) })
        const m = await reviewed(opts)
        expect(phase(m)).toBe('ready')
        working = false
        await click(m, 'confirm')
        expectNoLock(m)
        expect([sent, LOCK in kept.data]).toEqual([[], false])
        working = true
        await click(m, 'check-again')
        expect([phase(m), sent]).toEqual(['ready', []])
        await click(m, 'decline')
        expect([phase(m), phase(await attempt('confirm')), sent]).toEqual(['uncertain', 'uncertain', [ID]])
      }
    }
  })

  test('a saved lock that cannot be read is neither permission nor overwritten, and works again once readable', async () => {
    const kept = makeStorage()
    const { sent, attempt } = losing(kept)
    const first = await attempt('confirm')
    const lock = structuredClone(kept.data[LOCK])
    for (const get of [fallback, throws]) {
      const blind = losing({ get, set: kept.set })
      expectNoLock(await blind.attempt('decline'))
      expect([blind.sent, kept.data[LOCK]]).toEqual([[], lock])
    }
    for (const damaged of [0, 'x', [], {}, { ...lock as Rec, choice: 'land' }, { ...lock as Rec, id: 'd_000000000001' }]) {
      const other = losing(makeStorage({ [LOCK]: damaged }))
      expectNoLock(await other.attempt('decline'))
      expect(other.sent).toEqual([])
    }
    delete kept.data[LOCK]
    await click(first, 'check-again')
    expect([phase(first), actions(first)]).toEqual(['uncertain', ['check-again']])
    kept.data[LOCK] = lock
    expect([phase(await attempt('decline')), sent]).toEqual(['uncertain', [ID]])
  })

  // The pinned host's plugin storage: values are JSON text, and text that does not parse reads as an absent key.
  const COPY = `desktop-test.attempt-copy.${ID}`
  const hostStorage = (raw: Map<string, string>) => ({
    get: (k: string, fb: unknown): unknown => { try { return JSON.parse(must(raw.get(k))) } catch { return fb } },
    set: (k: string, v: unknown) => { raw.set(k, JSON.stringify(v)) },
  })
  const damages: readonly ((text: string) => string)[] = [text => text.slice(0, 40), () => '', () => 'null', () => '{}']

  test('a damaged attempt keeps both choices locked after a restart and is left as it was', async () => {
    for (const damage of damages) {
      for (const key of [LOCK, COPY]) {
        const raw = new Map<string, string>()
        const { sent, attempt } = losing(hostStorage(raw))
        const waiting = await attempt('none')
        expect([phase(waiting), sent]).toEqual(['ready', []])
        await attempt('confirm')
        raw.set(key, damage(must(raw.get(key))))
        const evidence = [raw.get(LOCK), raw.get(COPY)]
        const later = await attempt('decline')
        await click(later, 'check-again')
        await click(waiting, 'decline')
        for (const m of [later, waiting]) expect([phase(m), actions(m)]).toEqual(['uncertain', ['check-again']])
        expect(said(later)).toStartWith('Outcome uncertain · confirm')
        expect([sent, [raw.get(LOCK), raw.get(COPY)]]).toEqual([[ID], evidence])
        const { expires_at } = (JSON.parse(must(raw.get(key === LOCK ? COPY : LOCK))) as { terms: { expires_at: string } }).terms
        for (const [choice, want] of [['decline', 'mismatch'], ['confirm', 'recorded']] as const) {
          const settled = await reviewed(serving(() => ({ request: decided(probe({ expires_at }), { choice }) }), { ctx: { storage: hostStorage(raw) } }))
          expect([phase(settled), posts(settled)]).toEqual([want, []])
        }
        const other = 'd_000000000001'
        expect([phase(await attempt('decline', other)), sent]).toEqual(['uncertain', [ID, other]])
      }
    }
  })

  test('two copies stored as null still lock the test', async () => {
    const raw = new Map([[LOCK, 'null'], [COPY, 'null']])
    const { sent, attempt } = losing(hostStorage(raw))
    expectNoLock(await attempt('decline'))
    expect([sent, raw.get(LOCK), raw.get(COPY)]).toEqual([[], 'null', 'null'])
  })

  test('a choice is not sent when only one copy of its lock can be saved, and stays locked', async () => {
    const kept = makeStorage()
    const { sent, attempt } = losing({ get: kept.get, set: (k: string, v: unknown) => { if (k !== COPY) kept.set(k, v) } })
    for (const choice of ['confirm', 'decline']) {
      const m = await attempt(choice)
      expect([phase(m), actions(m), sent]).toEqual(['uncertain', ['check-again'], []])
    }
  })

  test('a refusal that cannot be saved still leaves the test locked', async () => {
    const kept = makeStorage()
    let working = true
    const storage = { get: kept.get, set: (k: string, v: unknown) => { if (!working) throws(); kept.set(k, v) } }
    const open = probe()
    const opts = serving((_p, post) => { if (post) { working = false; throw refusal(409) } return { request: open } }, { ctx: { storage } })
    const m = await reviewed(opts)
    await click(m, 'confirm')
    await click(m, 'check-again')
    expect([phase(m), posts(m).length]).toEqual(['refused', 1])
    const later = await reviewed(opts)
    expect([phase(later), actions(later)]).toEqual(['uncertain', ['check-again']])
  })

  test('many live unresolved tests never unlock an earlier one; its matching receipt still resolves it', async () => {
    const storage = makeStorage()
    const { sent, attempt } = losing(storage)
    const ids = [ID, ...Array.from({ length: 60 }, (_, n) => `d_${n.toString(16).padStart(12, '0')}`)]
    for (const id of ids) expect(phase(await attempt('confirm', id))).toBe('uncertain')
    for (const id of ids) {
      const again = await attempt('decline', id)
      expect([id, phase(again), actions(again)]).toEqual([id, 'uncertain', ['check-again']])
    }
    expect(sent).toEqual(ids)
    const { expires_at } = (storage.data[LOCK] as { terms: { expires_at: string } }).terms
    for (const [choice, want] of [['decline', 'mismatch'], ['confirm', 'recorded']] as const) {
      const settled = await reviewed(serving(() => ({ request: decided(probe({ expires_at }), { choice }) }), { storage }))
      expect([phase(settled), posts(settled)]).toEqual([want, []])
    }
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
