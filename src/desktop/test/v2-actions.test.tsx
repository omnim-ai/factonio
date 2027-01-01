// The generic ActionV2 executor (api/actions.ts) and ActionControl: body shape, idempotency key send / omit /
// reuse / rotate, single-flight, disabled_reason, notify + invalidate, and the three confirmation modes
// (none, confirm with inputs, hold_or_sha by 1 s pointer / keyboard hold or a typed 7-char SHA prefix).
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterAll, afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import type { HostNode } from './harness'
import { Hooks, atLocation, byAttr, deferred, env, expand, find, findAll, get, hasCls, makeClient, makeEvent, mountArea, normText, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

// Host-runtime modules load only after ./harness has mocked react, the jsx-runtime and @hermes/plugin-sdk.
const { ActionExecutor, actionBody, actionExecutorFor, inputErrors, isSafeEndpoint, rowActions } = await import('../api/actions')
const { readLogFor } = await import('../api/reads')
const { ActionControl, HOLD_MS, SHA_MISMATCH, shaPrefix } = await import('../components/ActionControl')
const { useGlobalInbox } = await import('../views/inbox/data')
const { useSessionInbox, useRailRead } = await import('../views/rail/railData')
const { BeaconPopover } = await import('../views/ambient/BeaconPopover')
const { InboxItem } = await import('../views/inbox/InboxItem')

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
    const { ctx, calls } = fakeCtx(() => { if (failNext) throw new Error('503: {"detail":{"code":"store_unavailable","message":"The ledger is unavailable."}}'); return { ok: true } })
    let n = 0
    const ex = new ActionExecutor(ctx, () => `k${++n}`)
    const a = action({ kind: 'add_evidence', endpoint: '/v2/trail/decisions', inputs: NOTE_INPUTS, accepts_idempotency_key: true })
    const first = await ex.run(a, { why: 'one' }, null)
    expect(first).toEqual({ ok: false, error: { status: 503, code: 'store_unavailable', message: 'The ledger is unavailable.' } })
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
  test('drops only the Inspector-only rerun_specialist, keeping order and every other action', () => {
    const land = action()
    const retry = action({ kind: 'rerun_specialist', endpoint: '/specialists/rerun' })
    const sign = action({ kind: 'countersign' })
    const decide = action({ kind: 'decide' })
    expect(rowActions([retry, land, decide, sign])).toEqual([land, decide, sign])
    expect(rowActions([])).toEqual([])
  })
})

describe('worker questions share the decision executor', () => {
  afterEach(() => { env.queryData = {} })
  const question = 'e_aa1234567890'
  const choice = (option: string) => action({ kind: 'decide', endpoint: '/v2/decide', label: option,
    pins: { stream: 'alpha', digest: 'c'.repeat(64), question, option } })

  test('every Inbox list records its read in the shared log', async () => {
    const { ctx } = fakeCtx(() => ({ items: [], summary: { need_you_count: 0 } }))
    const status = { capabilities: ['v2_inbox', 'v2_workstreams'], attention: null }
    env.queryData = { v2: o => (o.queryKey[2] === 'status' ? { data: status } : { isLoading: true }) }
    const lists = [() => useGlobalInbox(ctx), () => useSessionInbox(ctx, 's'), () => useRailRead(ctx, 'inbox', 'session', 's'), () => useRailRead(ctx, 'inbox', 'global', 's'), () => useRailRead(ctx, 'inbox', 'global', null),
      () => expand(BeaconPopover({ ctx, onClose: () => undefined, onNavigate: () => undefined, popRef: { current: null } }))]
    for (const list of lists) {
      env.hooks = new Hooks()
      env.queries.length = 0
      list()
      const q = env.queries.find(q => q.key[2] === 'inbox')
      if (!q) throw new Error('Inbox read missing')
      const at = readLogFor(ctx).lastStart
      await q.fn({} as never)
      expect(readLogFor(ctx).startedAt(q.key)).toBeGreaterThan(at)
    }
  })

  for (const fresh of ['session', 'global']) test(`the newer ${fresh} list wins against stale offers, even after refusal and replacement`, async () => {
    const { ctx, calls } = fakeCtx(() => Promise.reject(new Error('409: stale')))
    const log = readLogFor(ctx)
    const key = (scope: string) => ['factonio', 'v2', 'inbox', scope, ...(scope === 'session' ? ['s'] : [])]
    const other = fresh === 'global' ? 'session' : 'global'
    const ask = (id: string, label: string, enabled = true) => ({ id: 'row', kind: 'reply_blocked', needs_you: true, lane: 'needs_you', in_session: true,
      title: 'Build', workstream: 'alpha', card_id: 't_a', sentence: 'Answer the worker.', context: null, unit_key: null,
      intervention: { headline: label, type: 'decision', provenance: 'structured', goal: null, condition: null, parked: null, recommendation: null,
        why: 'Blocked.', options: [{ id: 'one', label: 'One', consequence: 'Work resumes.' }], responses: [] },
      actions: [{ ...choice('one'), pins: { ...choice('one').pins, question: id }, enabled }] })
    const old = ask(question, 'Old?')
    const second = ask('e_bb1234567890', 'Newer?')
    const box = (...items: unknown[]) => ({ items, summary: { need_you_count: items.length } })
    const cache = box(old)
    const readList = other === 'session' ? () => useSessionInbox(ctx, 's').query : () => useGlobalInbox(ctx).inbox
    const shown = (): { items: unknown[]; summary: { need_you_count: number } } => {
      env.hooks = new Hooks()
      env.queryData = { v2: o => ({ data: o.queryKey[2] === 'status' ? { capabilities: ['v2_inbox'] } : cache }) }
      const data = readList().data
      if (!data) throw new Error('Inbox missing')
      return data
    }
    await log.track(key(other), () => cache)
    const wait = deferred<unknown>()
    const late = log.track(key(other), () => wait.promise)
    const ex = actionExecutorFor(ctx)
    await ex.run(choice('one'), {}, null)
    const withheld = ask(question, 'Old?', false)
    await log.track(key(fresh), () => box(withheld))
    wait.resolve(cache)
    await late
    expect(shown().items).toEqual([withheld])
    await log.track(key(fresh), () => cache)
    expect(shown().items).toEqual([old])
    const slow = deferred<unknown>()
    const overtaken = log.track(key(fresh), () => slow.promise)
    await log.track(key(fresh), () => box(second))
    slow.resolve(cache)
    await overtaken
    const current = shown().items[0]
    expect(current).toEqual(second)
    env.hooks = new Hooks()
    const row = expand(InboxItem({ ctx, item: current as never, open: true, onToggle: () => undefined, taxonomy: undefined, variant: 'rail' }))
    expect(normText(get(row, hasCls('fc2-item-title')))).toBe('Newer?')
    const saved = { ...second, actions: [], needs_you: false, lane: 'handled', intervention: { ...second.intervention, answer: { label: 'One' } } }
    await log.track(key(fresh), () => box(saved))
    for (const previous of [second, old]) {
      cache.items = [previous]
      expect(shown().items).toEqual([saved])
      expect(shown().summary.need_you_count).toBe(0)
    }
    await log.track(key('global'), () => box(second))
    await log.track(key('session'), () => box())
    expect(shown().items).toEqual([second])
    await log.track(key('global'), () => box())
    expect(shown().items).toEqual([])
    expect(calls).toHaveLength(1)
  })

  test('two surfaces and competing options make one post and keep the chosen label', async () => {
    const gate = deferred<unknown>()
    const { ctx, calls } = fakeCtx(() => gate.promise)
    const ex = actionExecutorFor(ctx)
    const first = ex.run(choice('one'), {}, null)
    expect(actionExecutorFor(ctx).busy(choice('one'))).toBe(true)
    for (const id of ['one', 'two']) expect(await ex.run(choice(id), {}, null)).toEqual({ ok: false, skipped: true })
    gate.resolve({ decision_id: 'e_912345678910', message: 'The Card resumed.' })
    await first
    expect(ex.questionPress(question)?.recorded).toBe('one')
    expect(calls.map(c => c.opts?.body)).toEqual([{ ...choice('one').pins, confirmed: true }])
  })

  test('a lost response never supplies an answer or causes another write', async () => {
    const { ctx, calls } = fakeCtx(() => Promise.reject(new Error('offline')))
    const ex = actionExecutorFor(ctx)
    expect((await ex.run(choice('two'), {}, makeClient())).ok).toBe(false)
    expect(ex.questionPress(question)?.recorded).toBeNull()
    expect(calls).toHaveLength(1)
    expect(actionExecutorFor(fakeCtx().ctx).questionPress(question)).toBeUndefined()
  })
})
