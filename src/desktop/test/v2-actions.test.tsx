// The generic ActionV2 executor (api/actions.ts) and ActionControl: body shape, idempotency key send / omit /
// reuse / rotate, single-flight, disabled_reason, notify + invalidate, and the three confirmation modes
// (none, confirm with inputs, hold_or_sha by 1 s pointer / keyboard hold or a typed 7-char SHA prefix).
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterAll, afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import type { HostNode } from './harness'
import { Hooks, byAttr, deferred, env, expand, find, findAll, get, makeClient, makeEvent, normText, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

// Host-runtime modules load only after ./harness has mocked react, the jsx-runtime and @hermes/plugin-sdk.
const { ActionExecutor, actionBody, inputErrors, isSafeEndpoint, rowActions } = await import('../api/actions')
const { ActionControl, HOLD_MS, SHA_MISMATCH, shaPrefix } = await import('../components/ActionControl')

type Rec = Record<string, unknown>
interface Call { path: string; opts: PluginRestOptions | null }

const HEAD = 'A1B2C3D4e5f60718293a4b5c6d7e8f9012345678'

function action(over: Partial<ActionV2> = {}): ActionV2 {
  return {
    kind: 'land_change', label: 'Land change', consequence_label: 'Merges change 42 of acme/api at a1b2c3d (squash).', enabled: true,
    disabled_reason: null, endpoint: '/land-change', method: 'POST', pins: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD },
    inputs: [], confirmation: 'none', accepts_idempotency_key: false, ...over,
  }
}

const NOTE_INPUTS: ActionV2['inputs'] = [
  { name: 'why', label: 'Rationale', type: 'multiline', required: true, max_length: 10 },
  { name: 'ref', label: 'Reference', type: 'text', required: false, max_length: 5 },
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
    const a = action({ endpoint: '/v2/trail/decisions', inputs: NOTE_INPUTS, accepts_idempotency_key: true })
    const first = await ex.run(a, { why: 'one' }, null)
    expect(first).toEqual({ ok: false, error: { status: 503, code: 'store_unavailable', message: 'trail.db is unavailable.' } })
    await ex.run(a, { why: 'one' }, null)
    await ex.run(a, { why: 'two' }, null)
    failNext = false
    await ex.run(a, { why: 'two' }, null)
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
  return { render, calls, client, unmount: () => hooks.unmount() }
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
    const lookup = "Could not check base branch 'redesign' on acme/api. Nothing was pushed."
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
    expect(find(tree, byAttr('data-action', 'open-confirm'))).not.toBeNull()
    press(button(tree, 'open-confirm'), 'onClick')
    tree = m.render()
    press(button(tree, 'cancel'), 'onClick')
    expect([m.calls.length, find(m.render(), byAttr('data-action', 'open-confirm')) !== null]).toEqual([1, true])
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
    tree = m.render()
    type(button(tree, 'sha'), ' A1B2C3D4')
    await settle()
    expect(m.calls.map(c => c.path)).toEqual(['/land-change'])
    expect([shaPrefix({ expected_digest: 'FEEDBEEF00' }), shaPrefix({ expected_head_sha: HEAD, expected_digest: 'feedbee' }), shaPrefix({ expected_head_sha: 'zz12345' }), shaPrefix({})])
      .toEqual(['feedbee', 'a1b2c3d', null, null])
    // No hex pin: the hold is the only way in.
    expect(find(mountControl(action({ confirmation: 'hold_or_sha', pins: { repo: 'acme/api' } })).render(), byAttr('data-action', 'sha'))).toBeNull()
  })
})

describe('rowActions', () => {
  test('drops only the Inspector-only record_retry_decision kind, keeping order and every other action', () => {
    const land = action()
    const retry = action({ kind: 'record_retry_decision', endpoint: '/retry-decision' })
    const sign = action({ kind: 'countersign' })
    expect(rowActions([retry, land, retry, sign])).toEqual([land, sign])
    expect(rowActions([])).toEqual([])
  })
})
