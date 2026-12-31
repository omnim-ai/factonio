import { reviewItem } from './reviewFixture'
// Review answers and the separate hold controls for landing and publishing.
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
const sign = (scope: 'checks' | 'specialists' = 'checks', over: Partial<ActionV2> = {}): ActionV2 => {
  const a = reviewItem('w', scope).actions[0]!
  return { ...a, inputs: a.inputs.map(i => ({ ...i, max_length: 20 })), ...over }
}
const hold = (kind = 'land_change'): ActionV2 => ({ ...sign(), kind, endpoint: '/land', label: 'Land', inputs: [], pins: { expected_head_sha: HEAD }, confirmation: 'hold_or_sha' })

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
  const why = (value: string) => (get(render(), byAttr('name', 'note')).props['onChange'] as (e: unknown) => void)({ target: { value } })
  const alert = () => { const a = find(render(), byAttr('role', 'alert')); return a === null ? null : normText(a.node) }
  return { focusLog, render, part, on, has, why, alert, open: () => on('open-confirm', 'onClick'), text: () => normText(render()), unmount: () => hooks.unmount() }
}
const fireHold = () => { for (const [id, fn] of [...held]) { held.delete(id); fn() } }
const key = (k: string, repeat = false) => Object.assign(makeEvent(k), { repeat })

describe('accepting a review', () => {
  for (const kind of ['checks', 'specialists'] as const) {
    test(`${kind}: shows its consequence and sends just the served pins and trimmed note on confirmation`, async () => {
      const { ctx, bodies } = context()
      const m = mount(ctx, () => sign(kind))
      m.open()
      expect(m.text()).toContain(sign(kind).consequence_label)
      expect(m.text()).not.toMatch(/[a-f0-9]{40}/)
      m.why('  Accepted. ')
      expect(bodies).toEqual([])
      m.on('confirm', 'onClick')
      await settle()
      expect(bodies).toEqual([{ ...sign(kind).pins, note: 'Accepted.', confirmed: true }])
      expect([m.has('confirm'), m.has('open-confirm'), m.text()]).toEqual([false, false, 'Recorded; refreshing…'])
    })
  }

  test('a blank or too long reason sends nothing and says why', async () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, () => sign())
    m.open()
    m.why('   ')
    m.on('confirm', 'onClick')
    await settle()
    expect([bodies.length, m.alert()]).toEqual([0, 'Note is required.'])
    m.why('x'.repeat(21))
    m.on('confirm', 'onClick')
    await settle()
    expect([m.alert(), bodies.length]).toEqual(['Note must be at most 20 characters.', 0])
  })

  test('every way to let go cancels a Land hold and keeps the review reason', () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, hold)
    const note = mount(ctx, sign)
    note.open()
    note.why('Fine.')
    const outside = { clientX: 50, clientY: 5, currentTarget: { getBoundingClientRect: () => ({ left: 0, right: 10, top: 0, bottom: 10 }) } }
    const lets: [string, () => void][] = [
      ...['onPointerUp', 'onPointerLeave', 'onPointerCancel', 'onLostPointerCapture', 'onBlur'].map((on): [string, () => void] => [on, () => m.on('hold', on)]),
      ['key up', () => m.on('hold', 'onKeyUp', key(' '))], ['Escape', () => m.on('hold', 'onKeyDown', key('Escape'))],
      ['a captured pointer outside', () => m.on('hold', 'onPointerMove', outside)], ['window blur', () => { globalThis.dispatchEvent(new Event('blur')) }],
      ['Back', () => { globalThis.dispatchEvent(new Event('popstate')) }], ['a hash change', () => { setLocation('#/elsewhere') }],
    ]
    for (const [name, letGo] of lets) {
      m.on('hold', 'onPointerDown')
      m.render()
      expect([name, held.size]).toEqual([name, 1])
      letGo()
      expect([name, held.size, get(note.render(), byAttr('name', 'note')).props['value'], normText(get(m.render(), byAttr('data-part', 'hold-hint')))]).toEqual([name, 0, 'Fine.', 'Canceled. Nothing was sent.'])
    }
    for (const ev of [{ ...makeEvent(), button: 2 }, { ...makeEvent(), isPrimary: false }]) m.on('hold', 'onPointerDown', ev)
    m.on('hold', 'onKeyDown', key('Enter', true))
    expect([held.size, bodies.length]).toEqual([0, 0])
    m.on('hold', 'onPointerDown')
    m.render()
    m.unmount()
    expect(held.size).toBe(0)
  })

  test('a refused write keeps the note; each retry needs confirmation on the same pins', async () => {
    const { ctx, bodies } = context(() => Promise.reject({ status: 422, body: { detail: { code: 'refused', message: 'Refused.' } } }))
    const m = mount(ctx, sign)
    m.open()
    for (const note of ['One.', 'One.', 'Two.']) {
      m.why(note)
      m.on('confirm', 'onClick')
      await settle()
      expect([m.alert(), get(m.render(), byAttr('name', 'note')).props['value']]).toEqual(['Refused.', note])
    }
    expect(bodies).toEqual(['One.', 'One.', 'Two.'].map(note => ({ ...sign().pins, note, confirmed: true })))
  })

  test('new terms close the confirmation and clear the draft', () => {
    for (const next of [{ consequence_label: 'Another round.' }, { pins: { ...sign().pins, digest: 'c'.repeat(64) } }]) {
      const { ctx } = context()
      let served = sign()
      const m = mount(ctx, () => served)
      m.open()
      m.why('Fine.')
      served = sign('checks', next)
      expect([m.has('open-confirm'), held.size]).toEqual([true, 0])
      m.open()
      expect(get(m.render(), byAttr('name', 'note')).props['value']).toBe('')
    }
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
    a.on('confirm', 'onClick')
    await settle()
    for (const m of [a, b]) expect(normText(get(m.render(), byAttr('data-part', 'progress')))).toBe('Sending\u2026')
    b.on('open-confirm', 'onClick')
    expect(b.has('confirm')).toBe(false)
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
    m.on('confirm', 'onClick')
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

describe('a held action whose review is read again', () => {
  const INBOX = v2Key('inbox', 'global')

  for (const kind of ['land_change', 'publish_change']) {
    test(`${kind}: is canceled as the read starts and cannot be armed until it ends; the reason stays and one new hold sends`, async () => {
      const { ctx, bodies } = context()
      const log = readLogFor(ctx)
      const box = { items: [{ id: 'i', actions: [hold(kind)] }] }
      await log.track(INBOX, () => box)
      const m = mount(ctx, () => hold(kind))
      const note = mount(ctx, sign)
      const shown = () => [held.size, m.part('hold').props['data-holding'], normText(get(m.render(), byAttr('data-part', 'hold-hint'))), get(note.render(), byAttr('name', 'note')).props['value']]
      note.open()
      note.why('Fine.')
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
      expect(bodies).toEqual([{ ...hold(kind).pins, confirmed: true }])
    })
  }

  test('a timer that outruns its cancellation sends nothing', async () => {
    const { ctx, bodies } = context()
    const m = mount(ctx, hold)
    m.on('hold', 'onPointerDown')  // not rendered yet, so nothing listens for the read
    await readLogFor(ctx).track(INBOX, () => ({}))
    fireHold()
    await settle()
    expect([bodies.length, m.part('hold').props['data-holding'], m.text().includes('Canceled. Nothing was sent.')]).toEqual([0, 'false', true])
  })
})

describe('a held action and its surroundings', () => {
  const G = globalThis as { navigation?: EventTarget; location?: { href?: string } }

  test('a host route change that fires no history event cancels it; an entry for the same URL does not', () => {
    const { ctx } = context()
    const m = mount(ctx, hold)
    const note = mount(ctx, sign)
    const { location } = G
    G.navigation = new EventTarget()
    G.location = { href: 'app://a' }
    try {
      note.open()
      note.why('Fine.')
      m.on('hold', 'onPointerDown')
      m.render()
      G.navigation.dispatchEvent(new Event('currententrychange'))
      expect(held.size).toBe(1)
      G.location = { href: 'app://b' }
      G.navigation.dispatchEvent(new Event('currententrychange'))
      expect([held.size, get(note.render(), byAttr('name', 'note')).props['value']]).toEqual([0, 'Fine.'])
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
      const land = mount(ctx, hold)
      land.on('hold', 'onPointerDown')
      land.render()
      to('two')
      land.render()
      expect([m.has('open-confirm'), held.size]).toEqual([true, 0])
      m.open()
      expect(get(m.render(), byAttr('name', 'note')).props['value']).toBe('')
      m.why('For two.')
      land.unmount()
      m.on('confirm', 'onClick')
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
  const revoke = reviewItem('w', 'checks', 'accepted').actions[0]!

  for (const [name, served] of [['confirm', revoke], ['accept', sign()]] as const) {
    test(`${name}: every closed copy says why, a remounted one too; a missing input stays in its form`, async () => {
      const gate = deferred<unknown>()
      const { ctx } = context(() => gate.promise)
      const [own, copy] = [mount(ctx, () => served), mount(ctx, () => served)]
      const send = () => own.on('confirm', 'onClick')
      own.open()
      send()
      await settle()
      expect(own.alert()).toBe('Note is required.')
      own.on('cancel', 'onClick')
      expect([own.alert(), copy.alert()]).toEqual([null, null])
      own.open()
      own.why('Fine.')
      send()
      await settle()
      own.on('cancel', 'onClick')
      gate.reject({ status: 422, body: { detail: { code: 'refused', message: 'The write failed.' } } })
      await settle()
      expect([own, copy, mount(ctx, () => served)].map(m => [m.has('open-confirm'), m.alert()])).toEqual([[true, 'The write failed.'], [true, 'The write failed.'], [true, 'The write failed.']])
    })
  }

  test('takes focus back to its form only from inside it; what is missing always moves there at once', async () => {
    const doc = globalThis.document as unknown as Rec
    const FIELD = /-in-note$/
    try {
      for (const [name, served] of [['confirm', revoke], ['accept', sign()]] as const) {
        for (const at of ['elsewhere', 'inside', 'canceled'] as const) {
          const gate = deferred<unknown>()
          const m = mount(context(() => gate.promise).ctx, () => served)
          m.open()
          const send = () => m.on('confirm', 'onClick')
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
          const field = at === 'canceled' ? null : el(get(shown, byAttr('name', 'note')))
          Object.assign(el(get(shown, byAttr('data-kind', served.kind))), { contains: (other: unknown) => other === field })
          if (at === 'inside') doc['activeElement'] = field
          seen = m.focusLog.length
          gate.reject({ status: 422, body: { detail: { code: 'refused', message: 'The write failed.' } } })
          await settle()
          m.render()
          expect([name, at, m.focusLog.slice(seen), m.alert()]).toEqual([name, at, at === 'inside' ? [expect.stringMatching(FIELD)] : [], 'The write failed.'])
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
