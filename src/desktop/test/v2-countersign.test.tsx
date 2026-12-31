// The reasoned countersign (components/ReasonedHold.tsx) and the receipt that replaces a recorded offer.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { afterAll, afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import type { HostNode } from './harness'
import { Hooks, attachRefs, byAttr, deferred, env, expand, find, get, makeClient, makeEvent, normText, patchHost, setLocation, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

const { ActionControl, HOLD_MS } = await import('../components/ActionControl')
const { readLogFor } = await import('../api/reads')
const { v2Key } = await import('../api/v2')

type Rec = Record<string, unknown>
const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
const WHY: ActionV2['inputs'] = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 20, initial: null }]
const COVERS = 'Accepts it. Covers 1 failure of Code Check: (1) Code Check \u00b7 Rejected: \u201cLinks expire early.\u201d'
const SCOPES: Readonly<Record<string, ActionV2['pins']>> = {
  countersign: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD, verify_card_ids: ['t_1'], workstream: 'w' },
  countersign_specialists: { repo: 'acme/api', change_id: 'feat/x', expected_head_sha: HEAD, specialist_reviewer_ids: ['sec'], policy_revision: 'rev', base_branch: 'main' },
}
const sign = (kind = 'countersign', over: Partial<ActionV2> = {}): ActionV2 => ({
  kind, label: 'Countersign', consequence_label: COVERS, enabled: true, disabled_reason: null, endpoint: '/countersign', method: 'POST',
  pins: SCOPES[kind] ?? {}, inputs: WHY, confirmation: 'hold_or_sha', accepts_idempotency_key: true, still_waits: null, ...over,
})

let held = new Map<number, () => void>()
const real = { set: globalThis.setTimeout, clear: globalThis.clearTimeout }
beforeEach(() => {
  held = new Map()
  let next = 1
  globalThis.setTimeout = ((fn: () => void, ms?: number) => {
    if (ms !== HOLD_MS) return real.set(fn, ms)
    held.set(next, fn)
    return next++
  }) as typeof setTimeout
  globalThis.clearTimeout = ((id: number) => { if (!held.delete(id)) real.clear(id) }) as typeof clearTimeout
})
afterEach(() => { globalThis.setTimeout = real.set; globalThis.clearTimeout = real.clear })

const h = (type: unknown, props: Rec): unknown => ({ type, props, key: null })
const settle = async () => { for (let i = 0; i < 5; i++) await tick() }

function context(post: () => unknown = () => ({ ok: true })) {
  const bodies: Rec[] = []
  const ctx = { rest: async (_: string, opts?: PluginRestOptions) => { bodies.push(opts?.body as Rec); return post() } } as unknown as PluginContext
  return { ctx, bodies }
}

/** One control of `served()` over `ctx`; several may share it. */
function mount(ctx: PluginContext, served: () => ActionV2) {
  const hooks = new Hooks()
  const focusLog: string[] = []
  const attached = new Set<unknown>()
  afterAll(() => { hooks.unmount() })
  const render = () => {
    env.hooks = hooks
    env.client = makeClient()
    const tree = expand(h(ActionControl, { ctx, action: served() }))
    attachRefs(tree, focusLog, attached)
    hooks.gc()
    hooks.flush()
    return tree
  }
  const part = (act: string): HostNode => get(render(), byAttr('data-action', act), act)
  const on = (act: string, handler: string, ev: unknown = makeEvent()) => (part(act).props[handler] as (e: unknown) => void)(ev)
  const has = (act: string) => find(render(), byAttr('data-action', act)) !== null
  const why = (value: string) => (get(render(), byAttr('name', 'why')).props['onChange'] as (e: unknown) => void)({ target: { value } })
  const sha = (value: string) => on('sha', 'onChange', { target: { value } })
  const alert = () => { const a = find(render(), byAttr('role', 'alert')); return a === null ? null : normText(a.node) }
  return { focusLog, render, part, on, has, why, sha, alert, open: () => on('open-confirm', 'onClick'), text: () => normText(render()), unmount: () => hooks.unmount() }
}
const fireHold = () => { for (const [id, fn] of [...held]) { held.delete(id); fn() } }
const key = (k: string, repeat = false) => Object.assign(makeEvent(k), { repeat })

describe('a reasoned countersign', () => {
  for (const kind of Object.keys(SCOPES)) {
    test(`${kind}: shows its full target and what failed, then a hold sends exactly the pins, the trimmed reason and a key`, async () => {
      const { ctx, bodies } = context()
      const m = mount(ctx, () => sign(kind))
      m.open()
      const text = m.text()
      for (const said of ['acme/api', kind === 'countersign' ? '#42' : 'feat/x', HEAD, COVERS, 'Hold 1s \u00b7 Countersign']) expect(text).toContain(said)
      expect(m.part('hold').props['onClick']).toBeUndefined()
      m.why('  Accepted. ')
      m.on('hold', 'onPointerDown')
      expect([held.size, m.part('hold').props['data-holding'], bodies.length]).toEqual([1, 'true', 0])
      m.render()
      fireHold()
      await settle()
      expect(bodies).toEqual([{ ...SCOPES[kind], why: 'Accepted.', confirmed: true, idempotency_key: expect.stringMatching(/^ak_/) }])
      expect([m.has('hold'), m.has('open-confirm'), m.text()]).toEqual([false, false, 'Recorded; refreshing\u2026'])
    })
  }

  test('a blank or too long reason arms nothing and says why, by hold and by SHA', async () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, () => sign())
    m.open()
    m.why('   ')
    m.on('hold', 'onKeyDown', key(' '))
    expect([held.size, m.alert()]).toEqual([0, 'Why is required.'])
    m.why('x'.repeat(21))
    m.on('type-sha', 'onClick')
    m.sha(HEAD)
    m.on('confirm-sha', 'onClick')
    await settle()
    expect([m.alert(), bodies.length, m.part('sha').props['value']]).toEqual(['Why must be at most 20 characters.', 0, HEAD])
  })

  test('every way to let go cancels the hold and keeps the reason', () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, () => sign())
    m.open()
    m.why('Fine.')
    const outside = { clientX: 50, clientY: 5, currentTarget: { getBoundingClientRect: () => ({ left: 0, right: 10, top: 0, bottom: 10 }) } }
    const lets: [string, () => void][] = [
      ...['onPointerUp', 'onPointerLeave', 'onPointerCancel', 'onLostPointerCapture', 'onBlur'].map((on): [string, () => void] => [on, () => m.on('hold', on)]),
      ['key up', () => m.on('hold', 'onKeyUp', key(' '))], ['Escape', () => m.on('hold', 'onKeyDown', key('Escape'))],
      ['a captured pointer outside', () => m.on('hold', 'onPointerMove', outside)], ['window blur', () => { globalThis.dispatchEvent(new Event('blur')) }], ['an edit', () => m.why('Fine.')],
      ['Back', () => { globalThis.dispatchEvent(new Event('popstate')) }], ['a hash change', () => { setLocation('#/elsewhere') }],
    ]
    for (const [name, letGo] of lets) {
      m.on('hold', 'onPointerDown')
      m.render()
      expect([name, held.size]).toEqual([name, 1])
      letGo()
      expect([name, held.size, get(m.render(), byAttr('name', 'why')).props['value'], normText(get(m.render(), byAttr('data-part', 'hold-hint')))]).toEqual([name, 0, 'Fine.', 'Canceled. Nothing was sent.'])
    }
    for (const ev of [{ ...makeEvent(), button: 2 }, { ...makeEvent(), isPrimary: false }]) m.on('hold', 'onPointerDown', ev)
    m.on('hold', 'onKeyDown', key('Enter', true))
    expect([held.size, bodies.length]).toEqual([0, 0])
    m.on('hold', 'onPointerDown')
    m.render()
    m.unmount()
    expect(held.size).toBe(0)
  })

  test('a typed SHA never sends by itself: only its Confirm does, for the prefix or the full SHA in any case', async () => {
    for (const [typed, ok] of [['a1b2c3d', true], [` ${HEAD.toUpperCase()} `, true], ['a1b2c3', false], ['a1b2c3e', false], [HEAD.slice(0, 12), false], [`${HEAD}0`, false], ['', false]] as const) {
      const { ctx, bodies } = context()
      const m = mount(ctx, () => sign())
      m.open()
      m.why('Fine.')
      m.on('type-sha', 'onClick')
      m.sha(typed)
      await settle()
      expect([typed, bodies.length]).toEqual([typed, 0])
      m.on('confirm-sha', 'onClick')
      await settle()
      expect([typed, bodies.length, m.alert()]).toEqual([typed, ok ? 1 : 0, ok ? null : 'That is not this head. Type a1b2c3d or the full SHA shown above.'])
    }
  })

  for (const kind of Object.keys(SCOPES)) {
    test(`${kind}: a typed SHA submit drops what an earlier hold said; a mismatch, which sends nothing, keeps it`, async () => {
      const gate = deferred<unknown>()
      const { ctx, bodies } = context(() => gate.promise)
      const m = mount(ctx, () => sign(kind))
      const hint = () => normText(get(m.render(), byAttr('data-part', 'hold-hint')))
      m.open()
      m.why('Fine.')
      m.on('hold', 'onKeyDown', key(' '))
      m.on('hold', 'onKeyUp', key(' '))
      m.on('type-sha', 'onClick')
      m.sha('a1b2c3e')
      m.on('confirm-sha', 'onClick')
      expect([hint(), bodies.length]).toEqual(['Canceled. Nothing was sent.', 0])
      m.sha('a1b2c3d')
      m.on('confirm-sha', 'onClick')
      expect([hint(), bodies.length, normText(get(m.render(), byAttr('data-part', 'progress')))]).toEqual(['Release early to cancel.', 1, 'Sending\u2026'])
      gate.reject({ status: 500, body: { detail: 'No.' } })
      await settle()
      expect([hint(), m.alert()]).toEqual(['Release early to cancel.', 'No.'])
    })
  }

  test('a refused write keeps the reason, asks for the SHA again, and retries with the same key until edited', async () => {
    const { ctx, bodies } = context(() => Promise.reject({ status: 422, body: { detail: 'Refused.' } }))
    const m = mount(ctx, () => sign())
    m.open()
    m.on('type-sha', 'onClick')
    const send = async (why: string) => {
      m.why(why)
      m.sha('a1b2c3d')
      m.on('confirm-sha', 'onClick')
      await settle()
    }
    await send('One.')
    expect([m.alert(), get(m.render(), byAttr('name', 'why')).props['value'], m.part('sha').props['value']]).toEqual(['Refused.', 'One.', ''])
    await send('One.')
    await send('Two.')
    const keys = bodies.map(b => b['idempotency_key'])
    expect([keys[0] === keys[1], keys[1] === keys[2]]).toEqual([true, false])
  })

  test('new terms disarm the hold and clear the draft', () => {
    for (const next of [{ consequence_label: 'Another round.' }, { pins: { ...SCOPES['countersign'], verify_card_ids: ['t_2'] } }]) {
      const { ctx } = context()
      let served = sign()
      const m = mount(ctx, () => served)
      m.open()
      m.why('Fine.')
      m.on('hold', 'onPointerDown')
      m.render()
      served = sign('countersign', next)
      expect([m.has('open-confirm'), held.size]).toEqual([true, 0])
      m.open()
      expect(get(m.render(), byAttr('name', 'why')).props['value']).toBe('')
    }
  })

  test('an older server\u2019s countersign is unavailable, never a plain confirmation', () => {
    const m = mount(context().ctx, () => sign('countersign', { confirmation: 'confirm' }))
    expect([m.has('open-confirm'), m.has('run')]).toEqual([false, false])
    expect(m.text()).toContain('Countersign unavailable')
  })
})

describe('every copy of an action', () => {
  test('shows its progress and receipt, a closed form too, and an unconfirmed one offers only a refresh', async () => {
    const gate = deferred<unknown>()
    const { ctx, bodies } = context(() => gate.promise)
    const [a, b] = [mount(ctx, () => sign()), mount(ctx, () => sign())]
    const log = readLogFor(ctx)
    const read = (data: unknown) => log.track(v2Key('inbox', 'global'), () => data)
    await read({ items: [{ id: 'i', actions: [sign()] }] })
    a.open()
    a.why('Fine.')
    a.on('hold', 'onPointerDown')
    a.render()
    fireHold()
    await settle()
    for (const m of [a, b]) expect(normText(get(m.render(), byAttr('data-part', 'progress')))).toBe('Sending\u2026')
    b.on('open-confirm', 'onClick')
    expect(b.has('hold')).toBe(false)
    gate.resolve({ ok: true })
    await settle()
    expect([a.text(), b.text()]).toEqual(['Recorded; refreshing\u2026', 'Recorded; refreshing\u2026'])
    await read({ items: [{ id: 'i', actions: [sign()] }] })
    expect(b.text()).toBe('Recorded, but Factonio still offers this decision. It was not sent again. Refresh')
    b.on('recheck-recorded', 'onClick')
    expect(a.text()).toBe('Recorded; refreshing\u2026')
    await read({ items: [] })
    expect([a.text(), bodies.length]).toEqual(['Recorded.', 1])
  })

  test('a receipt one read confirmed and another could not says so and offers a refresh, which clears it', async () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, () => sign())
    const log = readLogFor(ctx)
    const keys = [v2Key('inbox', 'global'), v2Key('workstream', 'w')] as const
    const read = (n: 0 | 1, data: unknown) => log.track(keys[n], () => data)
    for (const n of [0, 1] as const) await read(n, { actions: [sign()] })
    m.open()
    m.why('Fine.')
    m.on('hold', 'onPointerDown')
    m.render()
    fireHold()
    await settle()
    const slow = deferred<unknown>()
    const reading = log.track(keys[1], () => slow.promise).catch(() => undefined)
    await read(0, {})
    expect([m.text(), m.has('recheck-recorded')]).toEqual(['Recorded.', false])
    slow.reject(new Error('503'))
    await reading
    expect(m.text()).toBe('Recorded, but the refresh failed, so what is shown here may be out of date. Refresh')
    m.on('recheck-recorded', 'onClick')
    await read(0, {})
    await read(1, {})
    expect([m.text(), m.has('recheck-recorded'), bodies.length]).toEqual(['Recorded.', false, 1])
  })
})

describe('a held countersign whose review is read again', () => {
  const INBOX = v2Key('inbox', 'global')

  for (const kind of Object.keys(SCOPES)) {
    test(`${kind}: is canceled as the read starts and cannot be armed until it ends; the reason stays and one new hold sends`, async () => {
      const { ctx, bodies } = context()
      const log = readLogFor(ctx)
      const box = { items: [{ id: 'i', actions: [sign(kind)] }] }
      await log.track(INBOX, () => box)
      const m = mount(ctx, () => sign(kind))
      const shown = () => [held.size, m.part('hold').props['data-holding'], normText(get(m.render(), byAttr('data-part', 'hold-hint'))), get(m.render(), byAttr('name', 'why')).props['value']]
      m.open()
      m.why('Fine.')
      m.on('hold', 'onPointerDown')
      m.render()
      await log.track(v2Key('repos'), () => ({}))  // it supplies nothing of the review
      expect(shown()).toEqual([1, 'true', 'Holding. Release to cancel.', 'Fine.'])
      const slow = deferred<unknown>()
      const reading = log.track(INBOX, () => slow.promise)
      expect(shown()).toEqual([0, 'false', 'Canceled. Nothing was sent.', 'Fine.'])
      m.on('hold', 'onPointerUp')
      m.on('hold', 'onPointerDown')
      expect(shown()).toEqual([0, 'false', 'Review refreshing. Hold again.', 'Fine.'])
      slow.resolve(box)
      await reading
      expect(bodies).toEqual([])
      m.on('hold', 'onPointerDown')
      m.render()
      fireHold()
      await settle()
      expect(bodies.map(b => b['why'])).toEqual(['Fine.'])
    })
  }

  test('a timer that outruns its cancellation sends nothing', async () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, () => sign())
    m.open()
    m.why('Fine.')
    m.on('hold', 'onPointerDown')  // not rendered yet, so nothing listens for the read
    await readLogFor(ctx).track(INBOX, () => ({}))
    fireHold()
    await settle()
    expect([bodies.length, m.part('hold').props['data-holding'], m.text().includes('Canceled. Nothing was sent.')]).toEqual([0, 'false', true])
  })
})

describe('a held countersign and its surroundings', () => {
  const G = globalThis as { navigation?: EventTarget; location?: { href?: string } }

  test('a host route change that fires no history event cancels it; an entry for the same URL does not', () => {
    const { ctx } = context()
    const m = mount(ctx, () => sign())
    const { location } = G
    G.navigation = new EventTarget()
    G.location = { href: 'app://a' }
    try {
      m.open()
      m.why('Fine.')
      m.on('hold', 'onPointerDown')
      m.render()
      G.navigation.dispatchEvent(new Event('currententrychange'))
      expect(held.size).toBe(1)
      G.location = { href: 'app://b' }
      G.navigation.dispatchEvent(new Event('currententrychange'))
      expect([held.size, get(m.render(), byAttr('name', 'why')).props['value']]).toEqual([0, 'Fine.'])
    } finally {
      m.unmount()
      delete G.navigation
      Object.assign(G, { location })
    }
  })

  test('another connection or profile drops it with its draft, and shows no receipt of the first', async () => {
    let profile = 'one'
    const heard = new Set<() => void>()
    const atom = { get: () => profile, subscribe: (l: () => void) => { heard.add(l); return () => { heard.delete(l) } } }
    const restore = patchHost({ state: { gatewayProfile: atom } })
    const to = (next: string) => { profile = next; for (const l of [...heard]) l() }
    try {
      const { ctx, bodies } = context()
      const m = mount(ctx, () => sign())
      m.open()
      m.why('Fine.')
      m.on('hold', 'onPointerDown')
      m.render()
      to('two')
      expect([m.has('open-confirm'), held.size]).toEqual([true, 0])
      m.open()
      expect(get(m.render(), byAttr('name', 'why')).props['value']).toBe('')
      m.why('For two.')
      m.on('hold', 'onPointerDown')
      m.render()
      fireHold()
      await settle()
      expect([m.text(), bodies.length]).toEqual(['Recorded; refreshing\u2026', 1])
      to('one')
      expect(m.has('open-confirm')).toBe(true)
      to('two')
      expect(m.text()).toBe('Recorded; refreshing\u2026')
      m.unmount()
      expect(heard.size).toBe(0)
    } finally { restore() }
  })
})

describe('a failed form write', () => {
  const revoke = sign('revoke_countersign', { label: 'Revoke', confirmation: 'confirm' })

  for (const [name, served] of [['confirm', revoke], ['countersign', sign()]] as const) {
    test(`${name}: every closed copy says why, a remounted one too; a missing input stays in its form`, async () => {
      const gate = deferred<unknown>()
      const { ctx } = context(() => gate.promise)
      const [own, copy] = [mount(ctx, () => served), mount(ctx, () => served)]
      const send = () => {
        if (name === 'confirm') { own.on('confirm', 'onClick'); return }
        own.on('hold', 'onPointerDown')
        own.render()
        fireHold()
      }
      own.open()
      send()
      await settle()
      expect(own.alert()).toBe('Why is required.')
      own.on('cancel', 'onClick')
      expect([own.alert(), copy.alert()]).toEqual([null, null])
      own.open()
      own.why('Fine.')
      send()
      await settle()
      own.on('cancel', 'onClick')
      gate.reject({ status: 500, body: { detail: 'The write failed.' } })
      await settle()
      expect([own, copy, mount(ctx, () => served)].map(m => [m.has('open-confirm'), m.alert()])).toEqual([[true, 'The write failed.'], [true, 'The write failed.'], [true, 'The write failed.']])
    })
  }

  test('takes focus back to its form only from inside it; what is missing always moves there at once', async () => {
    const doc = globalThis.document as unknown as Rec
    const FIELD = /-in-why$/
    try {
      for (const [name, served] of [['confirm', revoke], ['countersign', sign()]] as const) {
        for (const at of ['elsewhere', 'inside', 'canceled'] as const) {
          const gate = deferred<unknown>()
          const m = mount(context(() => gate.promise).ctx, () => served)
          m.open()
          const send = () => {
            if (name === 'confirm') { m.on('confirm', 'onClick'); return }
            m.on('hold', 'onPointerDown')
            m.render()
            fireHold()
          }
          m.render()
          doc['activeElement'] = {}
          let seen = m.focusLog.length
          send()
          await settle()
          m.render()
          expect([name, at, m.focusLog.slice(seen)]).toEqual([name, at, [expect.stringMatching(FIELD)]])
          m.why('Fine.')
          send()
          await settle()
          if (at === 'canceled') m.on('cancel', 'onClick')
          const shown = m.render()
          const el = (n: HostNode) => (n.props['ref'] as { current: Rec }).current
          const field = at === 'canceled' ? null : el(get(shown, byAttr('name', 'why')))
          Object.assign(el(get(shown, byAttr('data-kind', served.kind))), { contains: (other: unknown) => other === field })
          if (at === 'inside') doc['activeElement'] = field
          seen = m.focusLog.length
          gate.reject({ status: 500, body: { detail: 'The write failed.' } })
          await settle()
          m.render()
          expect([name, at, m.focusLog.slice(seen), m.alert()]).toEqual([name, at, name === 'confirm' && at === 'inside' ? [expect.stringMatching(FIELD)] : [], 'The write failed.'])
        }
      }
    } finally { Reflect.deleteProperty(doc, 'activeElement') }
  })

  test('a successful one shows only its receipt', async () => {
    const { ctx } = context()
    const [own, copy] = [mount(ctx, () => revoke), mount(ctx, () => revoke)]
    own.open()
    own.why('Fine.')
    own.on('confirm', 'onClick')
    await settle()
    expect([own.text(), copy.text(), own.alert()]).toEqual(['Recorded; refreshing\u2026', 'Recorded; refreshing\u2026', null])
  })
})
