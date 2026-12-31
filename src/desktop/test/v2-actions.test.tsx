// The generic ActionV2 executor (api/actions.ts) and ActionControl: body shape, idempotency key send / omit /
// reuse / rotate, single-flight, disabled_reason, notify + invalidate, and the three confirmation modes
// (none, confirm with inputs, hold_or_sha by 1 s pointer / keyboard hold or a typed 7-char SHA prefix).
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterAll, afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { Hooks, atLocation, byAttr, deferred, env, expand, find, findAll, fire, get, hasCls, makeClient, makeEvent, mountArea, normText, patchHost, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

// Host-runtime modules load only after ./harness has mocked react, the jsx-runtime and @hermes/plugin-sdk.
const { ActionExecutor, actionBody, actionExecutorFor, inputErrors, isSafeEndpoint, rowActions } = await import('../api/actions')
const { answerEndsFor, checkAnswer, readInbox, submitAnswer } = await import('../api/workerAnswer')
const { InboxItem } = await import('../views/inbox/InboxItem')
const { InterventionCard } = await import('../views/inbox/InterventionCard')
const { useGlobalInbox } = await import('../views/inbox/data')
const { useRailRead, useSessionInbox } = await import('../views/rail/railData')
const { BeaconPopover } = await import('../views/ambient/BeaconPopover')
const { readLogFor } = await import('../api/reads')
const { ActionControl, HOLD_MS, SHA_MISMATCH, shaPrefix } = await import('../components/ActionControl')

type Rec = Record<string, unknown>
interface Call { path: string; opts: PluginRestOptions | null }

const HEAD = 'A1B2C3D4e5f60718293a4b5c6d7e8f9012345678'

function action(over: Partial<ActionV2> = {}): ActionV2 {
  return {
    kind: 'land_change', label: 'Land change', consequence_label: 'Merges change 42 of acme/api at a1b2c3d (squash).', enabled: true,
    disabled_reason: null, endpoint: '/land-change', method: 'POST', pins: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD },
    inputs: [], confirmation: 'none', accepts_idempotency_key: false, still_waits: null, ...over,
  }
}

const NOTE_INPUTS: ActionV2['inputs'] = [
  { name: 'why', label: 'Rationale', type: 'multiline', required: true, initial: null, max_length: 10 },
  { name: 'ref', label: 'Reference', type: 'text', required: false, initial: null, max_length: 5 },
]

function fakeCtx(handler: (path: string, opts?: PluginRestOptions) => unknown = () => ({ ok: true })) {
  const calls: Call[] = []
  const ctx = { rest: async (path: string, opts?: PluginRestOptions) => { calls.push({ path, opts: opts ?? null }); return handler(path, opts) } }
  return { ctx: ctx as unknown as PluginContext, calls }
}

beforeEach(() => { env.notifications.length = 0 })

// --- executor -------------------------------------------------------------------------------------

describe('ActionV2 executor', () => {
  test('body is {...pins, ...declared inputs (trimmed, blanks omitted), confirmed: true}; idempotency_key iff accepted', () => {
    const a = action({ inputs: NOTE_INPUTS, pins: { repo: 'acme/api', why: 'pinned', confirmed: false } })
    expect(actionBody(a, { why: '  ship it ', ref: '   ', extra: 'dropped' }, 'k1')).toEqual({ repo: 'acme/api', why: 'ship it', confirmed: true })
    expect(actionBody({ ...a, accepts_idempotency_key: true }, { why: 'x' }, 'k1')).toEqual({ repo: 'acme/api', why: 'x', confirmed: true, idempotency_key: 'k1' })
    expect(actionBody({ ...a, accepts_idempotency_key: 'true' as never }, { why: 'x' }, 'k1')).not.toHaveProperty('idempotency_key')
    expect(inputErrors(a, { why: ' ', ref: '123456' })).toEqual({ why: 'Rationale is required.', ref: 'Reference must be at most 5 characters.' })
    expect(inputErrors(a, { why: '12345678901' })).toEqual({ why: 'Rationale must be at most 10 characters.' })
    expect(inputErrors(a, { why: ' ok ' })).toEqual({})
  })

  test('only a server-relative endpoint is ever posted to', () => {
    expect(['/land-change', '/repos/acme/harness/approve', '/v2/trail/decisions'].map(isSafeEndpoint)).toEqual([true, true, true])
    const bad = ['', 'land-change', '//evil.example/x', 'https://evil.example/x', '/a/../b', '/a b', '/a\\b', '/x?u=http://y', null, 42]
    expect(bad.map(isSafeEndpoint)).toEqual(bad.map(() => false))
  })

  test('sends method + endpoint; on success notifies (success) and invalidates every /v2 query', async () => {
    const { ctx, calls } = fakeCtx()
    const client = makeClient()
    const out = await new ActionExecutor(ctx).run(action({ method: 'PATCH', endpoint: '/repos/acme' }), {}, client)
    expect(out).toEqual({ ok: true, result: { ok: true } })
    expect(calls).toEqual([{ path: '/repos/acme', opts: { method: 'PATCH', body: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD, confirmed: true } } }])
    expect(env.notifications).toEqual([{ kind: 'success', message: 'Land change · done' }])
    expect(client.invalidated).toEqual(['factonio/v2'])
  })

  test('a 404 or 409 refusal keeps its message, posts a notice and refetches every /v2 query; other failures do not refetch', async () => {
    const refusal = async (status: number, detail: unknown) => {
      env.notifications.length = 0
      const { ctx } = fakeCtx(() => Promise.reject({ status, body: { detail } }))
      const client = makeClient()
      const out = await new ActionExecutor(ctx).run(action(), {}, client)
      return [out, env.notifications.slice(), client.invalidated]
    }
    const v1 = { ok: false, error: 'The round moved on.', expected: { round: 2 } }
    expect(await refusal(409, v1)).toEqual([
      { ok: false, error: { status: 409, code: 'conflict', message: 'The round moved on.' } }, [{ kind: 'error', message: 'The round moved on.' }], ['factonio/v2'],
    ])
    expect(await refusal(404, 'Unknown repository.')).toEqual([
      { ok: false, error: { status: 404, code: 'not_found', message: 'Unknown repository.' } }, [{ kind: 'error', message: 'Unknown repository.' }], ['factonio/v2'],
    ])
    expect(await refusal(422, { code: 'invalid_request', message: 'Bad SHA.' })).toEqual([{ ok: false, error: { status: 422, code: 'invalid_request', message: 'Bad SHA.' } }, [], []])
    expect(await refusal(503, 'Down.')).toEqual([{ ok: false, error: { status: 503, code: 'store_unavailable', message: 'Down.' } }, [], []])
  })

  test('idempotency key: sent only when accepted, reused on retry of an unchanged body, rotated on edit, fresh after success', async () => {
    let failNext = true
    const { ctx, calls } = fakeCtx(() => { if (failNext) throw new Error('503: {"detail":{"code":"store_unavailable","message":"trail.db is unavailable."}}'); return { ok: true } })
    let n = 0
    const ex = new ActionExecutor(ctx, () => `k${++n}`)
    const a = action({ kind: 'add_evidence', endpoint: '/v2/trail/decisions', inputs: NOTE_INPUTS, accepts_idempotency_key: true })
    const first = await ex.run(a, { why: 'one' }, null)
    expect(first).toEqual({ ok: false, error: { status: 503, code: 'store_unavailable', message: 'trail.db is unavailable.' } })
    await ex.run(a, { why: 'one' }, null)
    await ex.run(a, { why: 'two' }, null)
    failNext = false
    await ex.run(a, { why: 'two' }, null)
    await tick()
    await ex.run(a, { why: 'two' }, null)
    await new ActionExecutor(ctx, () => 'never').run(action(), {}, null)
    expect(calls.map(c => ((c.opts?.body ?? {}) as Rec)['idempotency_key'] ?? null)).toEqual(['k1', 'k1', 'k2', 'k2', 'k3', null])
  })

  test('single-flight per action; disabled, invalid and unsafe actions never post', async () => {
    const gate = deferred<unknown>()
    const { ctx, calls } = fakeCtx(() => gate.promise)
    const ex = new ActionExecutor(ctx)
    const a = action()
    const first = ex.run(a, {}, null)
    expect([ex.busy(a), await ex.run({ ...a }, {}, null)]).toEqual([true, { ok: false, skipped: true }])
    gate.resolve({ merged: true })
    expect(await first).toEqual({ ok: true, result: { merged: true } })
    expect([calls.length, ex.busy(a)]).toEqual([1, false])
    const disabled = await ex.run(action({ enabled: false, disabled_reason: 'The Merge Gate is stale.' }), {}, null)
    const unsafe = await ex.run(action({ endpoint: 'https://evil.example/land' }), {}, null)
    const invalid = await ex.run(action({ inputs: NOTE_INPUTS }), { why: '' }, null)
    expect([disabled, unsafe, invalid]).toEqual([
      { ok: false, error: { status: null, code: 'disabled', message: 'The Merge Gate is stale.' } },
      { ok: false, error: { status: null, code: 'invalid_action', message: 'This action is not available right now.' } },
      { ok: false, error: { status: null, code: 'invalid_request', message: 'Rationale is required.' }, fields: { why: 'Rationale is required.' } },
    ])
    expect(calls).toHaveLength(1)
  })

  test('subscribers hear an action start and settle (success or failure); a skipped duplicate or unsubscribed listener hears nothing', async () => {
    const gate = deferred<unknown>()
    const { ctx } = fakeCtx(() => gate.promise)
    const ex = new ActionExecutor(ctx)
    const a = action()
    const heard: boolean[] = []
    const off = ex.subscribe(() => { heard.push(ex.busy(a)) })
    const first = ex.run(a, {}, null)
    await ex.run(a, {}, null)
    gate.reject(new Error('500: boom'))
    await first
    expect(heard).toEqual([true, false])
    off()
    await ex.run(a, {}, null)
    expect(heard).toEqual([true, false])
  })
})

// --- ActionControl ------------------------------------------------------------------------------

const h = (type: unknown, props: Rec): unknown => ({ type, props, key: null })

function mountControl(a: ActionV2 | (() => ActionV2), handler?: (path: string, opts?: PluginRestOptions) => unknown) {
  const { ctx, calls } = fakeCtx(handler)
  const hooks = new Hooks()
  afterAll(() => { hooks.unmount() })
  const client = makeClient()
  const render = () => {
    env.hooks = hooks
    env.client = client
    const tree = expand(h(ActionControl, { ctx, action: typeof a === 'function' ? a() : a }))
    hooks.gc()
    hooks.flush()
    return tree
  }
  return { ctx, render, calls, client, unmount: () => hooks.unmount() }
}

const button = (tree: unknown, act: string): HostNode => get(tree, byAttr('data-action', act), act)
const press = (n: HostNode, handler: string, ev: unknown = makeEvent()) => (n.props[handler] as (e: unknown) => unknown)(ev)
const type = (n: HostNode, value: string) => press(n, 'onChange', { target: { value } })
const key = (k: string, repeat = false) => Object.assign(makeEvent(k), { repeat })
const settle = async () => { for (let i = 0; i < 5; i++) await tick() }
const bodies = (calls: Call[]) => calls.map(c => c.opts?.body)

/** Capture `setTimeout(fn, HOLD_MS)` calls (everything else runs for real). */
function holdTimers() {
  const real = globalThis.setTimeout
  const realClear = globalThis.clearTimeout
  const held = new Map<number, () => void>()
  let next = 1
  globalThis.setTimeout = ((fn: () => void, ms?: number) => {
    if (ms !== HOLD_MS) return real(fn, ms)
    held.set(next, fn)
    return next++
  }) as typeof setTimeout
  globalThis.clearTimeout = ((id: number) => { if (!held.delete(id)) realClear(id) }) as typeof clearTimeout
  return {
    held,
    fireAll: () => { for (const [id, fn] of [...held]) { held.delete(id); fn() } },
    restore: () => { globalThis.setTimeout = real; globalThis.clearTimeout = realClear },
  }
}

describe('ActionControl', () => {
  let timers: ReturnType<typeof holdTimers> | null = null
  afterEach(() => { timers?.restore(); timers = null })

  test('confirmation none posts once on click, label from the descriptor; a server error shows inline', async () => {
    const ok = mountControl(action())
    const b = button(ok.render(), 'run')
    expect([normText(b), b.props['title']]).toEqual(['Land change', 'Merges change 42 of acme/api at a1b2c3d (squash).'])
    press(b, 'onClick')
    await settle()
    expect(ok.calls.map(c => c.path)).toEqual(['/land-change'])
    const bad = mountControl(action(), () => { throw new Error('409: {"detail":{"code":"conflict","message":"Head moved to 99aa; refresh first."}}') })
    press(button(bad.render(), 'run'), 'onClick')
    await settle()
    expect(normText(get(bad.render(), byAttr('role', 'alert')))).toBe('Head moved to 99aa; refresh first.')
  })

  test('a disabled action shows its server disabled_reason as visible text and never posts', () => {
    const m = mountControl(action({ enabled: false, disabled_reason: 'Waiting for CI on the exact head.' }))
    const tree = m.render()
    const b = get(tree, n => n.type === 'button')
    const reason = get(tree, byAttr('id', b.props['aria-describedby']))
    expect([b.props['disabled'], normText(reason)]).toEqual([true, 'Waiting for CI on the exact head.'])
    expect(m.calls).toEqual([])
  })

  test('publish: pins (base included) post once, and the whole failure stays readable once a refresh disables the action', async () => {
    const reason = "Base branch 'redesign' does not exist on acme/api"
    const lookup = "Could not check base branch 'redesign' on acme/api, so nothing was sent this time."
    const missing = `${reason}. Nothing was pushed.`
    const kept = 'Kept origin/feat/x. GitHub could not open the pull request because there are no commits between redesign and feat/x.'
    const unconfirmed = "Base branch 'redesign' has not yet been confirmed on acme/api."
    const pins = { repo: 'acme/api', branch: 'feat/x', expected_head_sha: HEAD, base_branch: 'redesign' }
    const alerts = (tree: unknown) => findAll(tree, byAttr('role', 'alert')).map(a => normText(a.node))
    for (const [status, message, disabled, shown] of [
      [409, missing, reason, [missing]], [409, reason, reason, [reason]], [502, lookup, unconfirmed, [lookup]], [502, kept, null, [kept]], [502, kept, unconfirmed, [kept]],
    ] as const) {
      const gate = deferred<unknown>()
      let served = action({ kind: 'publish_change', label: 'Publish change', endpoint: '/publish-change', confirmation: 'hold_or_sha', pins })
      const m = mountControl(() => served, () => gate.promise)
      press(button(m.render(), 'type-sha'), 'onClick')
      type(button(m.render(), 'sha'), 'a1b2c3d')
      await settle()
      if (disabled !== null) served = { ...served, enabled: false, disabled_reason: disabled }
      m.render() // the refresh lands while the post is still pending
      gate.reject({ status, body: { detail: { ok: false, error: message } } })
      await settle()
      const tree = m.render()
      expect(alerts(tree)).toEqual([...shown])
      expect(normText(tree).split(message)).toHaveLength(2)
      expect(bodies(m.calls)).toEqual([{ ...pins, confirmed: true }])
      if (disabled !== null) {
        const off = get(tree, n => n.type === 'button')
        expect([find(tree, byAttr('data-action', 'sha')), off.props['disabled']]).toEqual([null, true])
        expect(normText(get(tree, byAttr('id', String(off.props['aria-describedby']))))).toBe(message.startsWith(disabled) ? message : disabled)
        expect(normText(tree).split(disabled)).toHaveLength(2)
      }
    }
  })

  test('publish on a local-only Repository: disabled with its lasting reason, no typed alternative, no alert, nothing sent', () => {
    const reason = 'district-tools is a local-only Repository: it has no remote to publish to.'
    const m = mountControl(action({ kind: 'publish_change', label: 'Publish change', endpoint: '/publish-change', confirmation: 'hold_or_sha', enabled: false, disabled_reason: reason }))
    const tree = m.render()
    const off = get(tree, n => n.type === 'button')
    expect([off.props['disabled'], normText(get(tree, byAttr('id', String(off.props['aria-describedby']))))]).toEqual([true, reason])
    expect([find(tree, byAttr('data-action', 'type-sha')), find(tree, byAttr('role', 'alert')), m.calls]).toEqual([null, null, []])
  })

  test('confirm opens an inline step with the consequence and inputs (required, max_length); Cancel posts nothing', async () => {
    const a = action({ kind: 'add_note', label: 'Add evidence', endpoint: '/v2/trail/decisions', confirmation: 'confirm', inputs: NOTE_INPUTS, accepts_idempotency_key: true, pins: { kind: 'note' } })
    const m = mountControl(a)
    let tree = m.render()
    expect(find(tree, byAttr('data-action', 'confirm'))).toBeNull()
    press(button(tree, 'open-confirm'), 'onClick')
    tree = m.render()
    const group = get(tree, byAttr('role', 'group'))
    expect(normText(group)).toContain('Merges change 42 of acme/api at a1b2c3d (squash).')
    const fields = findAll(group, n => n.type === 'textarea' || n.type === 'input').map(f => [f.node.type, f.node.props['name'], f.node.props['required'], f.node.props['maxLength']])
    expect(fields).toEqual([['textarea', 'why', true, 10], ['input', 'ref', false, 5]])
    expect(normText(group)).toContain('Rationale (required)')
    press(button(tree, 'confirm'), 'onClick')
    await settle()
    tree = m.render()
    expect([m.calls, normText(get(tree, byAttr('role', 'alert')))]).toEqual([[], 'Rationale is required.'])
    expect(get(tree, byAttr('name', 'why')).props['aria-invalid']).toBe('true')
    type(get(tree, byAttr('name', 'why')), 'Looks ok')
    tree = m.render()
    press(button(tree, 'confirm'), 'onClick')
    await settle()
    tree = m.render()
    expect(bodies(m.calls)).toEqual([{ kind: 'note', why: 'Looks ok', confirmed: true, idempotency_key: expect.stringMatching(/^ak_/) }])
    expect([find(tree, byAttr('data-action', 'open-confirm')), normText(get(tree, byAttr('role', 'status')))]).toEqual([null, 'Recorded; refreshing\u2026'])
    const other = mountControl(a)
    press(button(other.render(), 'open-confirm'), 'onClick')
    press(button(other.render(), 'cancel'), 'onClick')
    expect([other.calls.length, find(other.render(), byAttr('data-action', 'open-confirm')) !== null]).toEqual([0, true])
  })

  test('hold_or_sha: a 1 s pointer hold posts; releasing early cancels', async () => {
    timers = holdTimers()
    const m = mountControl(action({ confirmation: 'hold_or_sha' }))
    let tree = m.render()
    press(button(tree, 'hold'), 'onPointerDown')
    tree = m.render()
    expect([timers.held.size, button(tree, 'hold').props['data-holding']]).toEqual([1, 'true'])
    press(button(tree, 'hold'), 'onPointerUp')
    tree = m.render()
    expect([timers.held.size, button(tree, 'hold').props['data-holding']]).toEqual([0, 'false'])
    press(button(tree, 'hold'), 'onPointerDown')
    tree = m.render()
    press(button(tree, 'hold'), 'onPointerLeave')
    expect(timers.held.size).toBe(0)
    tree = m.render()
    press(button(tree, 'hold'), 'onPointerDown')
    m.render()
    timers.fireAll()
    await settle()
    expect(m.calls.map(c => c.path)).toEqual(['/land-change'])
  })

  test('hold_or_sha: Space / Enter held for 1 s posts; key repeat is ignored, keyup cancels, clicks never post', async () => {
    timers = holdTimers()
    const m = mountControl(action({ confirmation: 'hold_or_sha' }))
    let tree = m.render()
    expect(button(tree, 'hold').props['onClick']).toBeUndefined()
    const space = key(' ')
    press(button(tree, 'hold'), 'onKeyDown', space)
    tree = m.render()
    press(button(tree, 'hold'), 'onKeyDown', key(' ', true))
    expect([space.prevented, timers.held.size]).toEqual([true, 1])
    press(button(tree, 'hold'), 'onKeyUp', key(' '))
    tree = m.render()
    press(button(tree, 'hold'), 'onKeyDown', key('a'))
    expect(timers.held.size).toBe(0)
    press(button(tree, 'hold'), 'onKeyDown', key('Enter'))
    m.render()
    timers.fireAll()
    await settle()
    expect(m.calls).toHaveLength(1)
  })

  test('hold_or_sha without a reason: a new read of its offer disarms it, and pressed meanwhile it says why it waits', async () => {
    timers = holdTimers()
    const m = mountControl(action({ confirmation: 'hold_or_sha' }))
    const reading = deferred<unknown>()
    const shown = () => [button(m.render(), 'hold').props['data-holding'], normText(m.render()).includes('Review refreshing. Hold again.')]
    const hold = () => { press(button(m.render(), 'hold'), 'onPointerDown') }
    hold()
    expect(shown()).toEqual(['true', false])
    const read = readLogFor(m.ctx).track(['k'], () => reading.promise)
    expect([shown(), timers.held.size]).toEqual([['false', false], 0])
    hold()
    expect([shown(), timers.held.size]).toEqual([['false', true], 0])
    reading.resolve({})
    await read
    hold()
    expect([shown(), timers.held.size, m.calls]).toEqual([['true', false], 1, []])
  })

  test('hold_or_sha: focus loss (blur, window blur, hidden page) or unmount disarms a keyboard hold; nothing posts', async () => {
    const wait = (ms: number) => new Promise(r => { setTimeout(r, ms) })
    const arm = (m: ReturnType<typeof mountControl>) => {
      press(button(m.render(), 'hold'), 'onKeyDown', key(' '))
      return button(m.render(), 'hold')
    }
    const viaBlur = mountControl(action({ confirmation: 'hold_or_sha' }))
    const armed = arm(viaBlur)
    expect(armed.props['data-holding']).toBe('true')
    ;(armed.props['onBlur'] as ((e: unknown) => void) | undefined)?.(makeEvent())
    expect(button(viaBlur.render(), 'hold').props['data-holding']).toBe('false')
    const viaWindow = mountControl(action({ confirmation: 'hold_or_sha' }))
    arm(viaWindow)
    globalThis.dispatchEvent(new Event('blur'))
    const page = globalThis as unknown as { document: unknown }
    const realDoc = page.document
    const hiddenDoc = Object.assign(new EventTarget(), { visibilityState: 'hidden' })
    page.document = hiddenDoc
    const viaHidden = mountControl(action({ confirmation: 'hold_or_sha' }))
    try {
      arm(viaHidden)
      hiddenDoc.dispatchEvent(new Event('visibilitychange'))
    } finally {
      page.document = realDoc
    }
    const viaUnmount = mountControl(action({ confirmation: 'hold_or_sha' }))
    arm(viaUnmount)
    viaUnmount.unmount()
    await wait(HOLD_MS + 150)
    await settle()
    expect([viaBlur.calls, viaWindow.calls, viaHidden.calls, viaUnmount.calls]).toEqual([[], [], [], []])
  })

  test('hold_or_sha: typing the first 7 hex chars of expected_head_sha (else expected_digest) posts; a mismatch never does', async () => {
    const m = mountControl(action({ confirmation: 'hold_or_sha' }))
    let tree = m.render()
    // The field hides behind `Type SHA instead` at every density; the help line keeps only the hold.
    expect([find(tree, byAttr('data-action', 'sha')), normText(button(tree, 'type-sha')), normText(get(tree, n => String(n.props['className']) === 'fc2-help'))])
      .toEqual([null, 'Type SHA instead', `${action().consequence_label} Press and hold for 1 second.`])
    press(button(tree, 'type-sha'), 'onClick')
    tree = m.render()
    expect(find(tree, byAttr('data-action', 'type-sha'))).toBeNull()
    type(button(tree, 'sha'), 'a1b2c3')
    tree = m.render()
    expect(find(tree, byAttr('role', 'alert'))).toBeNull()
    type(button(tree, 'sha'), 'a1b2c3e')
    tree = m.render()
    expect([normText(get(tree, byAttr('role', 'alert'))), button(tree, 'sha').props['aria-invalid']]).toEqual([SHA_MISMATCH, 'true'])
    type(button(tree, 'sha'), ' A1B2C3D')
    await settle()
    // Recorded: its receipt replaces the field, so nothing can be typed or sent again.
    expect(find(m.render(), byAttr('data-action', 'sha'))).toBeNull()
    expect(m.calls.map(c => c.path)).toEqual(['/land-change'])
    expect([shaPrefix({ expected_digest: 'FEEDBEEF00' }), shaPrefix({ expected_head_sha: HEAD, expected_digest: 'feedbee' }), shaPrefix({ expected_head_sha: 'zz12345' }), shaPrefix({})])
      .toEqual(['feedbee', 'a1b2c3d', null, null])
    // No hex pin: the hold is the only way in.
    expect(find(mountControl(action({ confirmation: 'hold_or_sha', pins: { repo: 'acme/api' } })).render(), byAttr('data-action', 'sha'))).toBeNull()
  })
})

// --- a failed Publish in the Unit Inspector -----------------------------------------------------------

describe('a failed Publish in the Unit Inspector', () => {
  const PINS = { repo: 'acme/api', branch: 'feat/x', expected_head_sha: HEAD, base_branch: 'redesign' }
  const LOOKUP = "Could not check base branch 'redesign' on acme/api, so nothing was sent this time."
  const KEPT = 'Kept origin/feat/x. GitHub denied permission to open a pull request on acme/api.'
  const GONE = "Base branch 'redesign' does not exist on acme/api"
  const UNCONFIRMED = "Base branch 'redesign' has not yet been confirmed on acme/api."

  /** What `/v2` serves: Publish enabled with its Needs-you item, or (with a `disabled` reason) disabled without one. */
  function serve(disabled: string | null, pins: ActionV2['pins'] = PINS) {
    const publish = action({ kind: 'publish_change', label: 'Publish change', endpoint: '/publish-change', confirmation: 'hold_or_sha', pins, enabled: disabled === null, disabled_reason: disabled })
    const need = { id: 'publish_change-1', kind: 'publish_change', needs_you: true, title: 'Unit x', sentence: 'Publish it.', context: null, workstream: 'ws-a', unit_key: 'local:feat/x', repo: 'acme-api', card_id: null, created_ms: null, deep_link: '', actions: [publish] }
    const unit = { key: 'local:feat/x', title: 'Unit x', state: 'human', spine: [], badge: 'Ready to publish', tone: 'warn', change: null, stage_flow: [], checks: [], merge_gate: null, rounds: [], panel: null, countersign: null, actions: [publish], active_seconds: 0, wall_seconds: 0, anchor_epoch_ms: null, live_anchors_ms: [] }
    const answers: Rec = {
      status: { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, attention: null, capabilities: ['v2_inbox', 'v2_workstreams', 'v2_meta_taxonomy', 'v2_refresh'] },
      taxonomy: { version: '1', decision_types: [], results: [], categories: [], inbox_kinds: [], phases: [], stages: [], workstream_statuses: [] },
      workstream: { workstream: 'ws-a', title: 'W', repo: 'acme/api', mode: 'feature', status: 'waiting', status_label: 'Waiting', tone: 'muted', framing: {}, planned_units: 1, done_units: 0, running_count: 0, needs_you_count: 1, latest_activity_ms: null, created_ms: null, version: 'v1', arenas: [], actions: [], units: [unit] },
      inbox: { scope: 'global', version: 'i', summary: { need_you_count: 1, running_count: 0, preview: [] }, items: disabled === null ? [need] : [] },
    }
    env.queryData = { v2: o => ({ data: answers[String(o.queryKey[2])], isLoading: answers[String(o.queryKey[2])] === undefined, isError: false }) }
  }

  function inspector() {
    const answers: ReturnType<typeof deferred<unknown>>[] = []
    const m = mountArea('page', { rest: path => {
      if (path !== '/publish-change') return {}
      const answer = deferred<unknown>()
      answers.push(answer)
      return answer.promise
    } })
    const block = () => atLocation('#/factonio?tab=work&ws=ws-a&unit=local%3Afeat%2Fx', () => { m.render(); return get(m.render(), byAttr('aria-label', 'Owner action')) })
    return {
      block,
      alerts: () => findAll(block(), byAttr('role', 'alert')).map(a => normText(a.node)),
      posts: () => m.rests.filter(r => r.path === '/publish-change').map(r => r.opts?.body),
      /** Type the SHA prefix (the field stays open after a failure: clear it first), which posts once. */
      publish: async () => {
        if (find(block(), byAttr('data-action', 'sha')) === null) press(button(block(), 'type-sha'), 'onClick')
        type(button(block(), 'sha'), '')
        type(button(block(), 'sha'), 'a1b2c3d')
        await settle()
      },
      fail: async (status: number, error: string) => {
        answers.at(-1)?.reject({ status, body: { detail: { ok: false, error } } })
        await settle()
      },
      succeed: async () => { answers.at(-1)?.resolve({ ok: true }); await settle() },
    }
  }
  afterEach(() => { env.queryData = {} })

  for (const [name, status, message, reason, early] of [
    ['502 base_check_failed', 502, LOOKUP, UNCONFIRMED, false],
    ['502 base_check_failed, disabled before the answer', 502, LOOKUP, UNCONFIRMED, true],
    ['502 create_failed', 502, KEPT, UNCONFIRMED, false],
    ['409 base_missing', 409, `${GONE}. Nothing was pushed.`, GONE, false],
    ['409 with the very reason the action is disabled for', 409, GONE, GONE, false],
  ] as const) {
    test(`${name}: the explanation stays once a refresh disables Publish and drops its Needs-you item`, async () => {
      serve(null)
      const i = inspector()
      await i.publish()
      if (early) { serve(reason); expect(i.alerts()).toEqual([]) }
      await i.fail(status, message)
      expect(i.alerts()).toEqual([message])
      serve(reason)
      const block = i.block()
      expect([find(block, byAttr('data-lane', 'needs_you')), get(block, byAttr('data-kind', 'publish_change')).props['data-state']]).toEqual([null, 'disabled'])
      expect(i.alerts()).toEqual([message])
      for (const said of [message, reason]) expect(normText(block).split(said)).toHaveLength(2)
      expect(i.posts()).toEqual([{ ...PINS, confirmed: true }])
    })
  }

  test('a still enabled Publish keeps its alert; other pins never show it; a new attempt clears it', async () => {
    serve(null)
    const i = inspector()
    await i.publish()
    await i.fail(502, KEPT)
    expect(i.alerts()).toEqual([KEPT])
    for (const pins of [{ ...PINS, base_branch: 'main' }, { ...PINS, expected_head_sha: 'f'.repeat(40) }]) {
      for (const disabled of [null, UNCONFIRMED]) {
        serve(disabled, pins)
        expect(i.alerts()).toEqual([])
      }
    }
    serve(null)
    await i.publish()
    expect([i.alerts(), i.posts().length]).toEqual([[], 2])
    await i.succeed()
    serve(UNCONFIRMED)
    expect(i.alerts()).toEqual([])
  })
})

describe('rowActions', () => {
  test('drops only the Inspector-only rerun_specialist and the answer kinds, keeping order and every other action', () => {
    const land = action()
    const retry = action({ kind: 'rerun_specialist', endpoint: '/specialists/rerun' })
    const sign = action({ kind: 'countersign' })
    expect(rowActions([retry, land, action({ kind: 'answer_worker' }), action({ kind: 'resume_worker' }), sign])).toEqual([land, sign])
    expect(rowActions([])).toEqual([])
  })
})

// --- the owner's answer to a worker (`api/workerAnswer.ts`); its card is in `v2-inbox.test.tsx` --------------------

describe('worker answers', () => {
  const ID = 'reply_blocked-0000000000000aa1'
  const send = (option: string) => action({ kind: 'answer_worker', label: 'Send', endpoint: `/v2/inbox/${ID}/answer`, pins: { request_key: 'k-1', op: 'answer', option_id: option, intent: option } })
  const asked = (over: Rec = {}) => ({
    id: ID, kind: 'reply_blocked', needs_you: true, title: 'Build: export', sentence: 'A worker asks.', context: null, workstream: 'w', unit_key: null, repo: 'acme-api', card_id: 't_1', created_ms: 1, deep_link: '/v2/workstreams/w',
    actions: [send('one'), send('two')], intervention: {
      type: 'decision', provenance: 'structured', unavailable_reason: null, headline: 'Which?', why: 'Because.', goal: null, answer: null, who_can_act: 'The owner.', condition: null, parked: null, replies_since: 0,
      message_clipped: false, responses: [], recommendation: null, request_key: 'k-1', options: ['one', 'two'].map(id => ({ id, label: id, consequence: id, recommended: false })), ...over },
  }) as never

  test('an unconfirmed answer stays locked until a fresh read says whether it was saved, replaced or is no longer awaited', async () => {
    const read = async (inbox: () => unknown) => {
      const { ctx, calls } = fakeCtx((_p, o) => (o?.method === 'POST' ? Promise.reject({ status: 503, body: { detail: 'x' } }) : inbox()))
      const ends = answerEndsFor(ctx)
      await submitAnswer(ctx, makeClient(), asked(), send('one'), 'one')
      const before = ends.get(ID)
      if (before === null) throw new Error('no end kept')
      expect([before.end, before.settled]).toEqual(['unconfirmed', false])
      await checkAnswer(ctx, makeClient(), before)
      const after = ends.get(ID)
      return [after?.end, after?.settled, after?.title, calls.filter(c => c.opts?.method === 'POST').length]
    }
    expect(await read(() => ({ items: [asked()] }))).toEqual(['refused', true, 'Your answer was not sent', 1])
    expect(await read(() => ({ items: [asked({ answer: { option_id: 'one', label: 'one' } })] }))).toEqual(['refused', true, 'Answer saved, Card not resumed', 1])
    expect(await read(() => ({ items: [asked({ request_key: 'k-2' })] }))).toEqual(['refused', true, 'The question changed', 1])
    expect(await read(() => ({ items: [] }))).toEqual(['refused', true, 'No longer waiting', 1])
    expect(await read(() => Promise.reject(new Error('offline')))).toEqual(['unconfirmed', false, 'Answer not confirmed', 1])
  })

  test('while one choice is in flight no other choice of the question is posted', async () => {
    const gate = deferred<unknown>()
    const { ctx, calls } = fakeCtx(() => gate.promise)
    const first = submitAnswer(ctx, makeClient(), asked(), send('one'), 'one')
    await submitAnswer(ctx, makeClient(), asked(), send('two'), 'two')
    gate.resolve({ ok: true })
    await first
    expect([calls.length, answerEndsFor(ctx).get(ID)?.title]).toEqual([1, 'Answered: one'])
  })

  test('an answer belongs to the connection and profile it was sent in: another shows no end of it, sends nothing for it and does not check it', async () => {
    let profile = 'one'
    const atom = (get: () => string) => ({ get, subscribe: () => () => undefined })
    const restore = patchHost({ state: { gatewayProfile: atom(() => profile), connectionId: atom(() => 'c') } })
    try {
      const [post, late] = [deferred<unknown>(), deferred<unknown>()]
      const { ctx, calls } = fakeCtx((_p, o) => (o?.method === 'POST' ? post.promise : late.promise))
      const one = answerEndsFor(ctx)
      const shown = expand(InboxItem({ ctx, item: asked(), open: true, onToggle: () => undefined, taxonomy: undefined, variant: 'rail' }))
      const reading = readInbox(ctx, { scope: 'global' })
      const sending = submitAnswer(ctx, makeClient(), asked(), send('one'), 'one')
      profile = 'two'
      const two = answerEndsFor(ctx)
      fire(find(shown, byAttr('aria-label', 'Send: two')))  // still showing the first: nothing goes to the second
      late.resolve({ items: [asked()] })
      await reading
      post.reject({ status: 409, body: { detail: { code: 'conflict', message: 'Paused.' } } })
      await sending
      expect([two.get(ID), two.readsOf(ID).at, one.readsOf(ID).at > 0, calls.map(c => c.opts?.method ?? 'GET')]).toEqual([null, 0, true, ['GET', 'POST']])
      expect([one.get(ID)?.settled, one.get(ID)?.unread]).toEqual([false, 'Could not refresh: the connection or profile changed.'])
    } finally { restore() }
  })

  test('a sent answer leaves the pending asks at once; one saved but not resumed still waits for the owner', async () => {
    const pendingAfter = async (reply: () => unknown) => {
      const { ctx } = fakeCtx((_p, o) => (o?.method === 'POST' ? reply() : { items: [asked()] }))
      await submitAnswer(ctx, makeClient(), asked(), send('one'), 'one')
      return actionExecutorFor(ctx).pending([asked()]).length
    }
    expect(await pendingAfter(() => ({ ok: true }))).toBe(0)
    expect(await pendingAfter(() => Promise.reject({ status: 409, body: { detail: { code: 'resume_pending', message: 'Saved.' } } }))).toBe(1)
  })

  test('a sidebar row never carries a Send or takes focus on one; its opened card does the answering', () => {
    const row = (open: boolean) => {
      env.hooks = new Hooks()
      return expand(InboxItem({ ctx: fakeCtx().ctx, item: asked(), open, onToggle: () => undefined, taxonomy: undefined, variant: 'rail', focus: 1 }))
    }
    expect(findAll(row(false), byAttr('data-kind', 'answer_worker'))).toEqual([])
    expect([findAll(row(true), byAttr('data-action', 'answer_worker')).length, findAll(row(true), n => n.props['className'] === 'fc2-item-act').length]).toEqual([2, 0])
  })

  // The card itself, while the list keeps an old copy because its refetch failed.
  const ASKED = asked() as Rec
  const NEWER = asked({ headline: 'Newer?', request_key: 'k-2' })
  const OFF = { ...ASKED, actions: ['one', 'two'].map(o => ({ ...send(o), enabled: false, disabled_reason: 'Paused.' })) }
  const SAVED = { ...(asked({ answer: { option_id: 'one', label: 'one' } }) as Rec), actions: [action({ kind: 'resume_worker', label: 'Retry resume', consequence_label: 'Retries only this Card. No new answer or comment.',
    endpoint: `/v2/inbox/${ID}/answer`, pins: { request_key: 'k-1', op: 'resume', intent: 'r' } })] }
  const inboxOf = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items })
  const listed = (items: unknown[], failed = false) => {
    const status = { ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: ['v2_inbox'], attention: null }
    const answers: Record<string, QueryResult> = { status: { data: status }, inbox: { data: inboxOf(items), isError: failed, error: failed ? new Error('503') : null } }
    env.queryData = { v2: o => answers[String(o.queryKey[2])] ?? { isLoading: true } }
  }
  const again = (m: Mounted): unknown => { m.render(); return m.render() }
  const open = (m: Mounted): unknown => atLocation(`#/factonio?tab=work&item=${ID}`, () => again(m))
  const detail = (tree: unknown): HostNode => get(tree, hasCls('fc2-work-detail'))
  const card = (tree: unknown): HostNode => get(detail(tree), hasCls('fc2-iv'))
  const end = (n: HostNode) => findAll(n, byAttr('data-part', 'answer-end')).map(h => [h.node.props['data-end'], normText(h.node)])
  const sends = (n: HostNode) => findAll(n, byAttr('data-action', 'answer_worker'))
  const button = (n: HostNode, name: string) => find(n, byAttr('data-action', name))
  const refusal = (status: number, code: string, message: string) => () => Promise.reject({ status, body: { detail: { code, message } } })
  const settle = async () => { await tick(); await tick() }
  afterEach(() => { env.queryData = {} })

  test('a withheld answer says why once and offers no Send; its drafts stay', () => {
    const responses = ['one', 'two'].map(id => ({ id, label: `Draft answer: ${id}`, effect: 'Nothing is sent.', draft: id }))
    listed([{ ...(asked({ responses }) as Rec), actions: OFF.actions.map(a => ({ ...a, disabled_reason: 'Only the Repository owner can answer.' })) }])
    const c = card(open(mountArea('page')))
    expect([sends(c), findAll(c, byAttr('data-part', 'withheld')).map(h => normText(h.node)), findAll(c, hasCls('fc2-disc-btn')).map(h => normText(h.node))])
      .toEqual([[], ['Only the Repository owner can answer.'], ['Draft in chat instead', 'Card details']])
  })

  test('a stale choice shows what happened: answered or closed in its place, a replacement above the current question', async () => {
    const after = async (items: unknown[], status: number, code: string, message: string) => {
      listed([ASKED])
      const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? refusal(status, code, message)() : inboxOf(items)) })
      fire(find(card(open(m)), byAttr('aria-label', 'Send: one')))
      await tick()
      listed(items)
      await settle()
      const tree = detail(again(m))
      return [end(tree)[0]?.[1], findAll(tree, hasCls('fc2-iv-headline')).map(h => normText(h.node)), sends(tree).length, m.focusLog.at(-1)?.startsWith('Your answer was not sent')]
    }
    expect(await after([], 409, 'conflict', 'Already answered: two.')).toEqual(['Your answer was not sent Already answered: two.', ['Which?'], 0, true])
    expect(await after([], 404, 'not_found', 'This question is closed. Nothing was sent.')).toEqual(['Your answer was not sent This question is closed. Nothing was sent.', ['Which?'], 0, true])
    expect(await after([NEWER], 409, 'stale_snapshot', 'The worker replaced this question.')).toEqual(['Your answer was not sent The worker replaced this question.', ['Newer?'], 2, true])
  })

  test('an unconfirmed end is never a success: nothing can be sent until a fresh read succeeds', async () => {
    for (const lost of [refusal(503, 'store_unavailable', 'Factonio cannot confirm it.'), () => Promise.reject(new Error('socket closed'))]) {
      listed([ASKED])
      let inbox: () => unknown = refusal(503, 'store_unavailable', 'kanban.db is unreadable.')
      const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? lost() : inbox()) })
      fire(find(card(open(m)), byAttr('aria-label', 'Send: one')))
      await settle()
      const locked = () => { const c = card(again(m)); return [end(c)[0]?.[0], normText(c).includes('Answer not confirmed'), sends(c).length, button(c, 'resume_worker')] }
      expect(locked()).toEqual(['unconfirmed', true, 0, null])
      fire(button(card(again(m)), 'check-answer'))
      await settle()
      expect([locked(), end(card(again(m)))[0]?.[1]]).toEqual([['unconfirmed', true, 0, null], 'Answer not confirmed Could not refresh: kanban.db is unreadable. Refresh'])
      inbox = () => inboxOf([SAVED])
      listed([SAVED])
      fire(button(card(again(m)), 'check-answer'))
      await settle()
      expect([end(card(again(m)))[0]?.[1], m.posts().length]).toEqual(['Answer saved: one Your answer is saved. This Card is still blocked. Retry resume Retries only this Card. No new answer or comment.', 1])
    }
  })

  /** Send the first choice, refused with `code`; the list keeps its old copy (its refetch failed) and `inbox` answers the
   * card's own read. */
  const PENDING = 'Your answer is saved, but this attempt did not resume the Card.'
  const refused = async (status: number, code: string, message: string, inbox: () => unknown) => {
    listed([ASKED])
    const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? refusal(status, code, message)() : inbox()) })
    fire(find(card(open(m)), byAttr('aria-label', 'Send: one')))
    listed([ASKED], true)
    await settle()
    return m
  }
  const leave = (m: Mounted) => { fire(button(detail(open(m)), 'back-to-work')) }
  const offline = refusal(503, 'store_unavailable', 'kanban.db is unreadable.')
  const said = (m: Mounted) => { const c = card(again(m)); return [end(c)[0]?.[1], sends(c).length, button(c, 'resume_worker') !== null, button(c, 'check-answer') !== null] }

  test('a failed refresh after resume_pending keeps the choice and offers only Refresh; once read, only Retry resume', async () => {
    let inbox: () => unknown = offline
    const m = await refused(409, 'resume_pending', PENDING, () => inbox())
    const locked = [`Answer saved, Card not resumed ${PENDING} You chose: one. Could not refresh: kanban.db is unreadable. Refresh`, 0, false, true]
    expect(said(m)).toEqual(locked)
    expect(m.focusLog.at(-1)).toContain('Answer saved, Card not resumed')
    fire(button(card(again(m)), 'check-answer'))  // still failing: the same, said once
    await settle()
    expect(said(m)).toEqual(locked)
    inbox = () => ({})  // an unreadable body is no read either
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    expect(said(m).slice(1)).toEqual([0, false, true])
    inbox = () => inboxOf([SAVED])
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    // The list still holds the unanswered copy, also after the owner looks at another gate and comes back.
    const saved = (message: string) => [`Answer saved: one ${message} Retry resume Retries only this Card. No new answer or comment.`, 0, true, false]
    expect(said(m)).toEqual(saved(PENDING))
    atLocation('#/factonio?tab=work', () => again(m))
    fire(find(find(again(m), n => hasCls('fc2-pick')(n) && n.props['data-id'] === ID)?.node, n => n.type === 'button'))
    expect(said(m)).toEqual(saved('The comment was added, but this Card is still blocked.'))
    // A retry lost on the way never falls back to the old copy.
    inbox = offline
    fire(button(card(again(m)), 'resume_worker'))
    expect(said(m).slice(1)).toEqual([0, true, false])
    await settle()
    expect(said(m)).toEqual([`Answer saved, Card not resumed ${PENDING} Saved answer: one. Could not refresh: kanban.db is unreadable. Refresh`, 0, false, true])
  })

  test('a failed refresh after a replaced or closed question keeps the refusal and offers only Refresh', async () => {
    let inbox: () => unknown = offline
    let m = await refused(409, 'stale_snapshot', 'The worker replaced this question.', () => inbox())
    expect(said(m)).toEqual(['Your answer was not sent The worker replaced this question. Could not refresh: kanban.db is unreadable. Refresh', 0, false, true])
    inbox = () => inboxOf([NEWER])
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    // The whole card is the question that was read, not the copy the list still holds.
    expect([...said(m), normText(get(card(again(m)), hasCls('fc2-iv-headline')))]).toEqual(['Your answer was not sent The worker replaced this question.', 2, false, false, 'Newer?'])

    inbox = offline
    m = await refused(404, 'not_found', 'This question is closed. Nothing was sent.', () => inbox())
    expect(said(m)).toEqual(['Your answer was not sent This question is closed. Nothing was sent. Could not refresh: kanban.db is unreadable. Refresh', 0, false, true])
    inbox = () => inboxOf([])
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    expect(said(m)).toEqual(['Your answer was not sent This question is closed. Nothing was sent. Refresh', 0, false, true])
  })

  test('Refresh that reads the saved answer shows it although the list keeps the old question', async () => {
    listed([ASKED])
    const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? Promise.reject(new Error('socket closed')) : inboxOf([SAVED])) })
    fire(find(card(open(m)), byAttr('aria-label', 'Send: one')))
    await settle()
    expect(said(m).slice(1)).toEqual([0, false, true])
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    expect(said(m)).toEqual(['Answer saved: one Your answer is saved. This Card is still blocked. Retry resume Retries only this Card. No new answer or comment.', 0, true, false])
  })

  test('a refusal that leaves the question open offers its choices again once a list read shows them, not when a cache does', async () => {
    let inbox: () => unknown = () => inboxOf([OFF])
    const m = await refused(409, 'conflict', 'This Workstream is paused.', () => inbox())
    listed([OFF])
    expect(said(m)).toEqual(['Your answer was not sent This Workstream is paused.', 0, false, true])
    listed([ASKED])  // the very copy that was submitted, drawn from a cache: nothing read that the pause ended
    expect(said(m).slice(1)).toEqual([0, false, true])
    inbox = () => inboxOf([ASKED])
    await env.queries.findLast(q => q.key.slice(2).join() === 'inbox,global')?.fn({} as never)  // the list's own refetch
    expect(said(m).slice(1)).toEqual([2, false, false])
  })

  test('choices withheld by the read after a refusal stay withheld over the older list copy until a list or Refresh is newer', async () => {
    let inbox: () => unknown = () => inboxOf([OFF])
    const m = await refused(409, 'conflict', 'This Workstream is paused.', () => inbox())
    // The list still holds the enabled copy that was submitted, on every later render.
    const withheld = ['Your answer was not sent This Workstream is paused.', 0, false, true]
    for (let i = 0; i < 3; i++) expect(said(m)).toEqual(withheld)
    expect(normText(get(card(again(m)), byAttr('data-part', 'withheld')))).toBe('Paused.')
    // Also once the owner moved on and came back; a Refresh that still reads the pause changes nothing.
    leave(m)
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    expect(said(m)).toEqual([undefined, 0, false, true])
    inbox = () => inboxOf([ASKED])  // the pause ended: the very same choices, now read
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    expect(said(m)).toEqual([undefined, 2, false, false])
  })

  test('a cached list without the Card settles no refusal: its receipt offers Refresh and outlives navigation', async () => {
    let inbox: () => unknown = offline
    const m = await refused(409, 'resume_pending', PENDING, () => inbox())
    const receipt = () => { const d = detail(open(m)); return [end(d)[0]?.[1], button(d, 'check-answer') !== null, sends(d).length] }
    const unread = [`Answer saved, Card not resumed ${PENDING} You chose: one. Could not refresh: kanban.db is unreadable. Refresh`, true, 0]
    listed([], true)
    expect(receipt()).toEqual(unread)
    leave(m)
    expect(receipt()).toEqual(unread)
    listed([ASKED], true)
    expect(said(m)).toEqual([unread[0], 0, false, true])
    // Once read, an absence in between does not end what is said of the same question; a later question does.
    inbox = () => inboxOf([SAVED])
    fire(button(card(again(m)), 'check-answer'))
    await settle()
    listed([])
    expect(receipt()).toEqual([`Answer saved, Card not resumed ${PENDING}`, false, 0])
    listed([SAVED])
    expect(said(m)).toEqual([`Answer saved: one ${PENDING} Retry resume Retries only this Card. No new answer or comment.`, 0, true, false])
    listed([NEWER])
    expect([end(card(again(m))), sends(card(again(m))).length]).toEqual([[], 2])
  })

  test('an old refusal is not shown over a later question; a replacement notice stays on its own question only', async () => {
    let m = await refused(409, 'conflict', 'Already answered: 1x and 2x.', () => inboxOf([]))
    listed([])
    expect(end(detail(again(m)))[0]?.[1]).toBe('Your answer was not sent Already answered: 1x and 2x.')
    listed([NEWER])
    expect([end(card(again(m))), sends(card(again(m))).length]).toEqual([[], 2])
    m = await refused(409, 'conflict', 'Already answered: 1x and 2x.', offline)  // the same when its own read failed
    listed([])
    again(m)
    listed([NEWER])
    expect([end(card(again(m))), sends(card(again(m))).length]).toEqual([[], 2])
    // Read together with the newer question, it names the earlier one.
    m = await refused(409, 'conflict', 'Already answered: 1x and 2x. The worker has since asked something new, which was not touched.', () => inboxOf([NEWER]))
    listed([NEWER])
    expect(said(m)).toEqual(['Earlier question: Your answer was not sent Already answered: 1x and 2x. The worker has since asked something new, which was not touched.', 2, false, false])
    m = await refused(409, 'stale_snapshot', 'The worker replaced this question.', offline)
    listed([NEWER])
    expect(said(m)).toEqual(['Your answer was not sent The worker replaced this question.', 2, false, false])
    listed([asked({ headline: 'Third?', request_key: 'k-3' })])
    expect([end(card(again(m))), sends(card(again(m))).length]).toEqual([[], 2])
    listed([ASKED])  // an older copy, from another list
    expect([end(card(again(m))), normText(get(card(again(m)), hasCls('fc2-iv-headline')))]).toEqual([[], 'Third?'])
  })

  // --- the same item in two lists, each its own cache (the global Inbox and a chat's own) ---

  const HEADLINES: Readonly<Record<string, string>> = { 'k-1': 'Which?', 'k-2': 'Newer?', 'k-3': 'Third?', 'k-4': 'Fourth?' }
  /** The question `key` as served: open, or with its answer saved and only the resume left. */
  const served = (key: string, saved = false): Rec => {
    const pin = (a: Rec) => ({ ...a, pins: { ...(a['pins'] as Rec), request_key: key } })
    const { actions } = (saved ? SAVED : ASKED) as unknown as { actions: Rec[] }
    return { ...(asked({ headline: HEADLINES[key], request_key: key, ...(saved ? { answer: { option_id: 'one', label: 'one' } } : {}) }) as Rec), actions: actions.map(pin) }
  }
  /** Two mounted cards under one plugin context, each drawing what its own cache holds; `read` refreshes one of them (null: the
   * request fails, so its cache keeps the old copy). The first choice of `k-1` was refused, and its own read got `after`. */
  const twoLists = async (code: string, after: Rec | null) => {
    const reply: { inbox: Rec | null } = { inbox: after }
    const { ctx, calls } = fakeCtx((_p, o) => {
      if (o?.method === 'POST') return refusal(409, code, 'Refused.')()
      return reply.inbox === null ? offline() : inboxOf([reply.inbox])
    })
    const cache: Record<string, Rec> = { global: served('k-1'), session: served('k-1') }
    const hooks: Record<string, Hooks> = { global: new Hooks(), session: new Hooks() }
    const draw = (list: string) => {
      const own = hooks[list]
      if (own === undefined) throw new Error('no such list')
      env.hooks = own
      const tree = expand(InterventionCard({ ctx, item: cache[list] as never }))
      own.flush()
      return tree
    }
    const read = async (list: string, item: Rec | null) => {
      reply.inbox = item
      await readInbox(ctx, list === 'global' ? { scope: 'global' } : { scope: 'session', session_id: 's' })
        .then(() => { if (item !== null) cache[list] = item }, () => undefined)
    }
    /** `[headline, enabled Sends, whether Retry resume / Refresh is offered, text of the end]` of each card, drawn twice in either order. */
    const views = (): (string | number | boolean | null)[][] => ['global', 'session', 'session', 'global'].map(list => {
      const c = draw(list)
      return [normText(get(c, hasCls('fc2-iv-headline'))), sends(c as HostNode).filter(h => h.node.props['disabled'] !== true).length, button(c as HostNode, 'resume_worker') !== null, button(c as HostNode, 'check-answer') !== null, String(end(c as HostNode)[0]?.[1] ?? '')]
    })
    views()
    await submitAnswer(ctx, makeClient(), served('k-1') as never, send('one'), 'one')
    const both = (...view: (string | number | boolean | null)[]) => { expect(views()).toEqual([view, view, view, view]) }
    return { ctx, calls, cache, read, both }
  }

  test('two lists: a cache from before a pause never offers Send again; a read of either list that finds it over does', async () => {
    const { read, both } = await twoLists('conflict', OFF)
    const paused = ['Which?', 0, false, true, 'Your answer was not sent Refused.']
    both(...paused)
    await read('global', OFF)
    await read('session', null)
    both(...paused)
    await read('session', served('k-1'))  // the very same pins as before the pause
    both('Which?', 2, false, false, 'Your answer was not sent Refused.')
  })

  test('two lists: a replaced question never comes back from a cache, and a newer one still takes its place', async () => {
    const { cache, read, both } = await twoLists('stale_snapshot', served('k-2'))
    await read('session', served('k-2'))
    both('Newer?', 2, false, false, 'Your answer was not sent Refused.')
    await read('global', served('k-3'))
    await read('session', null)
    both('Third?', 2, false, false, '')
    cache['session'] = served('k-1')
    both('Third?', 2, false, false, '')
    // Not even as a copy this client never saw, nor from a read that was answered late.
    cache['session'] = { ...served('k-2'), actions: OFF.actions }
    both('Third?', 2, false, false, '')
    await read('session', served('k-2'))
    both('Third?', 2, false, false, '')
    await read('session', served('k-4'))
    both('Fourth?', 2, false, false, '')
  })

  test('two lists: an answer saved for the question that took its place is not undone by a cache, whichever question it is', async () => {
    const saved = (headline: string) => [headline, 0, true, false, 'Answer saved: one Refused. Retry resume Retries only this Card. No new answer or comment.']
    const next = await twoLists('stale_snapshot', served('k-2'))
    await next.read('session', served('k-2'))
    await next.read('global', served('k-2', true))
    await next.read('session', null)
    next.both(...saved('Newer?'))
    const own = await twoLists('resume_pending', served('k-1', true))
    own.both(...saved('Which?'))
    await own.read('session', null)
    own.both(...saved('Which?'))
    const unread = await twoLists('resume_pending', null)
    unread.both('Which?', 0, false, true, 'Answer saved, Card not resumed Refused. You chose: one. Could not refresh: kanban.db is unreadable. Refresh')
  })

  test('reads count from when they started: one sent before the refusal, or overtaken by a newer one, changes nothing', async () => {
    const { ctx } = fakeCtx((_p, o) => (o?.method === 'POST' ? refusal(409, 'conflict', 'Refused.')() : gates.shift()?.promise ?? inboxOf([OFF])))
    const gates = [deferred<unknown>(), deferred<unknown>()]
    const [early, late] = gates
    const before = readInbox(ctx, { scope: 'global' })
    const own = submitAnswer(ctx, makeClient(), ASKED as never, send('one'), 'one')
    const now = () => { const e = answerEndsFor(ctx).get(ID); return [e?.settled, e?.now?.actions.map(a => a.enabled)] }
    await tick()
    early?.resolve(inboxOf([ASKED]))
    await before
    expect(now()).toEqual([false, undefined])
    await readInbox(ctx, { scope: 'session', session_id: 's' })
    expect(now()).toEqual([true, [false, false]])
    late?.resolve(inboxOf([ASKED]))  // the submission's own read, overtaken
    await own
    expect(now()).toEqual([true, [false, false]])
  })

  test('a saved answer whose resume is withheld offers Refresh, not a second answer', async () => {
    const { actions, ...rest } = served('k-1', true) as { actions: Rec[] }
    const { both } = await twoLists('conflict', { ...rest, actions: actions.map(a => ({ ...a, enabled: false, disabled_reason: 'Paused.' })) })
    both('Which?', 0, true, true, 'Answer saved: one Refused. Retry resume Paused.')
  })

  test('a chat\u2019s own list leaves an item out without closing it; the global list closes it', async () => {
    const { ctx } = await twoLists('conflict', served('k-1'))
    const now = () => answerEndsFor(ctx).get(ID)?.now?.id
    answerEndsFor(ctx).read(Number.MAX_SAFE_INTEGER, [], false)
    expect(now()).toBe(ID)
    answerEndsFor(ctx).read(Number.MAX_SAFE_INTEGER, [], true)
    expect(now()).toBeUndefined()
  })

  test('every Inbox list reads through readInbox', async () => {
    const { ctx } = fakeCtx(() => inboxOf([ASKED]))
    const status = { capabilities: ['v2_inbox', 'v2_workstreams'], attention: null }
    env.queryData = { v2: o => (o.queryKey[2] === 'status' ? { data: status } : { isLoading: true }) }
    const lists = [() => useGlobalInbox(ctx), () => useSessionInbox(ctx, 's'), () => useRailRead(ctx, 'inbox', 'session', 's'), () => useRailRead(ctx, 'inbox', 'global', 's'), () => useRailRead(ctx, 'inbox', 'global', null),
      () => expand(BeaconPopover({ ctx, onClose: () => undefined, onNavigate: () => undefined, popRef: { current: null } }))]
    for (const list of lists) {
      env.hooks = new Hooks()
      env.queries.length = 0
      list()
      const at = answerEndsFor(ctx).readsOf(ID).at
      await env.queries.find(q => q.key[2] === 'inbox')?.fn({} as never)
      expect(answerEndsFor(ctx).readsOf(ID).at).toBeGreaterThan(at)
    }
  })

  test('a row opened in the sidebar names the question its card asks, not the one its own list still holds', async () => {
    const { ctx, cache } = await twoLists('stale_snapshot', served('k-2'))
    env.hooks = new Hooks()
    const row = expand(InboxItem({ ctx, item: cache['session'] as never, open: true, onToggle: () => undefined, taxonomy: undefined, variant: 'rail' }))
    expect(normText(get(row, hasCls('fc2-item-title')))).toBe('Newer?')
  })

  test('a retry that lost to another one says the Card no longer waits once that is read; a Card still blocked keeps Retry resume', async () => {
    const retry = async (code: string, items: unknown[]) => {
      listed([SAVED])
      const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? refusal(409, code, 'Already answered: one.')() : inboxOf(items)) })
      fire(button(card(open(m)), 'resume_worker'))
      await settle()
      const listing = () => { const d = detail(again(m)); return [end(d)[0]?.[1], button(d, 'resume_worker') !== null] }
      const cached = listing()
      listed(items)
      return [cached, listing()]
    }
    const gone = 'No longer waiting This Card no longer waits on that question.'
    for (const code of ['resume_pending', 'conflict']) {
      expect(await retry(code, [])).toEqual([[`${gone} Refresh`, false], [gone, false]])
      expect(await retry(code, [NEWER])).toEqual([[`Earlier question: ${gone}`, false], [`Earlier question: ${gone}`, false]])
      const stuck = ['Answer saved: one Already answered: one. Retry resume Retries only this Card. No new answer or comment.', true]
      expect(await retry(code, [SAVED])).toEqual([stuck, stuck])
    }
  })

  // The replies of `projections/worker_answers.py` once this answer was saved and its release found the wait over.
  const ENDED = 'Your answer is saved. This Card no longer waits on that question, so this attempt did not resume it.'
  const REPLACED = 'Your answer is saved for the earlier question. The worker has since asked something new, which was not touched.'

  test('an answer saved before its Card stopped waiting, or its question changed, names the saved choice and is never called unsent', async () => {
    const overtaken = async (message: string, inbox: () => unknown) => {
      const m = await refused(409, 'answer_saved', message, inbox)
      return { m, cached: end(detail(again(m)))[0]?.[1] }
    }
    const ended = await overtaken(ENDED, () => inboxOf([]))
    listed([])
    expect([ended.cached, end(detail(again(ended.m))), sends(detail(again(ended.m))).length]).toEqual([`Answer saved: one ${ENDED} Refresh`, [['refused', `Answer saved: one ${ENDED}`]], 0])
    listed([NEWER])  // a question asked after that is a new one: nothing of the old answer stands above it
    expect([end(card(again(ended.m))), sends(card(again(ended.m))).length]).toEqual([[], 2])

    const { m, cached } = await overtaken(REPLACED, () => inboxOf([NEWER]))
    const above = `Earlier question: Answer saved: one ${REPLACED}`
    listed([NEWER])
    expect([cached, ...said(m)]).toEqual([above, above, 2, false, false])
    expect(normText(get(card(again(m)), hasCls('fc2-iv-headline')))).toBe('Newer?')
    listed([asked({ headline: 'Third?', request_key: 'k-3' })])
    expect(said(m)).toEqual([undefined, 2, false, false])

    const unread = await overtaken(ENDED, offline)  // not read yet: still saved, and nothing can be sent
    expect(said(unread.m)).toEqual([`Answer saved: one ${ENDED} Could not refresh: kanban.db is unreadable. Refresh`, 0, false, true])
  })

  test('the result keeps focus each time the lists draw it in another place, and never takes it from where the owner moved it', async () => {
    const doc = globalThis.document as unknown as Rec
    const body = {}
    const at = (name: string | undefined, part: string | null) => ({ name, closest: (s: string) => (part !== null && s.includes(part) ? {} : null) })
    const sent = async (item: unknown, name: string, before: unknown) => {
      listed([item])
      const m = mountArea('page', { rest: (_p, o) => (o?.method === 'POST' ? { ok: true } : inboxOf([])) })
      const press = find(card(open(m)), byAttr('aria-label', name))
      m.focusLog.length = 0
      doc['activeElement'] = before
      fire(press)
      await settle()
      again(m)
      return m
    }
    try {
      doc['body'] = body
      for (const [item, name] of [[ASKED, 'Send: one'], [SAVED, 'Retry resume: one']] as const) {
        const m = await sent(item, name, body)
        for (const items of [[], [item], []]) {  // it left the Inbox, an old copy came back, it left again
          const held = m.focusLog.at(-1)
          expect(held).toStartWith('Answered: one')
          doc['activeElement'] = at(held, 'answer-end')
          m.focusLog.length = 0
          listed(items)
          again(m)
        }
        expect(m.focusLog).toEqual([expect.stringMatching(/^Answered: one/)])
        doc['activeElement'] = at('another gate', null)
        listed([item])
        again(m)
        expect(m.focusLog).toHaveLength(1)
      }
      const moved = await sent(ASKED, 'Send: one', at('another gate', null))
      doc['activeElement'] = body
      listed([])
      again(moved)
      expect(moved.focusLog).toEqual([])
    } finally { for (const k of ['body', 'activeElement']) Reflect.deleteProperty(doc, k) }
  })
})
