// Shared host resources: the one refresh schedule, the draft's proof and conflict rules, and the rendered capability,
// permission and queue states. Focus, themes and layout run in Chromium (tests/test_desktop_resources_chromium.py).
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions } from '@hermes/plugin-sdk'
import { Hooks, attachRefs, byAttr, deferred, env, expand, find, findAll, fire, hasCls, get, mountPage, must, normText, text, tick } from './harness'
import type { HostNode, Mounted } from './harness'
import type { ResourcePoolV2, ResourceWaiterV2 } from '../types/api.generated'

// Host-runtime modules load only after ./harness has mocked react and @hermes/plugin-sdk.
const { ResourceEditor } = await import('../api/resourceEditor')
const { RESOURCE_POLL_MS, ResourceFeed } = await import('../api/resources')
const { SharedResources } = await import('../views/resources/SharedResources')

const HINTS = { name_hint: 'Lowercase names.', capacity_hint: 'A whole number of slots from 1 to 4096.' }
const pool = (name: string, capacity: number, holders: number[] = [], waiting: [number, string][] = []): ResourcePoolV2 => ({
  name, capacity, in_use: holders.reduce((a, b) => a + b, 0), holders: holders.map(slots => ({ slots })), waiting: waiting.map(([slots, reason]) => ({ slots, reason: reason as ResourceWaiterV2['reason'] })),
})
const listOf = (...resources: ResourcePoolV2[]) => ({ revision: `r:${resources.map(p => `${p.name}=${p.capacity}`).join(',')}`, can_edit: true, ...HINTS, resources })
const BASE = listOf(pool('browser', 4), pool('gpu', 2))
const refusal = (status: number, message: string) => ({ status, body: { detail: { code: 'x', message } } })
const limits = (...pairs: [string, number][]) => pairs.map(([name, capacity]) => ({ name, capacity }))

interface Call { readonly body: Record<string, unknown> | null; answer(v: unknown): Promise<void>; reject(e: unknown): Promise<void> }

/** A host whose every request waits for the test to answer it. */
function fakeHost() {
  const reads: Call[] = []
  const writes: Call[] = []
  const rest = (_path: string, opts?: PluginRestOptions) => {
    const d = deferred<unknown>()
    const put = opts?.method === 'PUT'
    const settle = async (f: () => void) => { f(); await tick(); await tick() }
    ;(put ? writes : reads).push({ body: put ? structuredClone(opts?.body) as Record<string, unknown> : null, answer: v => settle(() => d.resolve(v)), reject: e => settle(() => d.reject(e)) })
    return d.promise
  }
  return { ctx: { rest, onDispose: () => undefined } as unknown as PluginContext, reads, writes, read: () => must(reads.at(-1), 'read'), write: () => must(writes.at(-1), 'write') }
}

// The refresh schedule's timers are held here and run by hand; every other timer runs normally, including the event-feed
// retries of mounts that earlier test files left open.
const realSet = globalThis.setTimeout
const realClear = globalThis.clearTimeout
let timers = new Map<number, { fn: () => void; ms: number }>()
let nextTimer = 1e6
const waits = () => [...timers.values()].map(t => t.ms)
const elapse = () => { const due = [...timers.values()]; timers.clear(); for (const t of due) t.fn() }
const setHidden = (hidden: boolean) => { Object.assign(globalThis.document, { visibilityState: hidden ? 'hidden' : 'visible' }) }
let onVisibility: (() => void) | null = null

beforeEach(() => {
  timers = new Map()
  globalThis.setTimeout = ((fn: () => void, ms = 0) => {
    if (ms < 1000 || !(new Error().stack ?? '').includes('/api/resources.ts')) return realSet(fn, ms)
    timers.set(++nextTimer, { fn, ms })
    return nextTimer
  }) as unknown as typeof setTimeout
  globalThis.clearTimeout = ((id: number) => { if (!timers.delete(id)) realClear(id) }) as unknown as typeof clearTimeout
  Object.assign(globalThis.document, { addEventListener: (_: string, fn: () => void) => { onVisibility = fn }, removeEventListener: () => { onVisibility = null } })
})
afterEach(() => {
  globalThis.setTimeout = realSet
  globalThis.clearTimeout = realClear
  for (const k of ['visibilityState', 'addEventListener', 'removeEventListener']) Reflect.deleteProperty(globalThis.document, k)
})

describe('the resource refresh schedule', () => {
  test('one request at a time while watched and visible, however many surfaces watch or ask', async () => {
    const h = fakeHost()
    const feed = new ResourceFeed(h.ctx)
    expect(h.reads).toHaveLength(0)
    const [a, b] = [feed.watch(), feed.watch()]
    feed.refresh()
    expect(h.reads).toHaveLength(1)
    await h.read().answer(BASE)
    expect([h.reads.length, waits(), feed.healthy, feed.announce]).toEqual([1, [RESOURCE_POLL_MS], true, 'Resources refreshed.'])
    elapse()
    expect(h.reads).toHaveLength(2)
    await h.read().answer(BASE)
    a()
    a()
    expect(waits()).toHaveLength(1)
    b()
    expect(waits()).toEqual([])
  })

  test('a hidden document stops the schedule and showing it reads once', async () => {
    const h = fakeHost()
    const release = new ResourceFeed(h.ctx).watch()
    await h.read().answer(BASE)
    setHidden(true)
    onVisibility?.()
    expect(waits()).toEqual([])
    setHidden(false)
    onVisibility?.()
    expect(h.reads).toHaveLength(2)
    setHidden(true)
    await h.read().answer(BASE)
    expect(waits()).toEqual([])
    release()
    expect(onVisibility).toBeNull()
  })

  test('failures keep the last reading, back off within a bound, and only a newer success clears them', async () => {
    const h = fakeHost()
    const feed = new ResourceFeed(h.ctx)
    feed.watch()
    await h.read().answer(BASE)
    const delays: number[] = []
    for (let i = 0; i < 9; i++) {
      elapse()
      await h.read().reject(refusal(503, 'Store down.'))
      expect([feed.reading?.data, feed.error?.message, feed.healthy]).toEqual([BASE, 'Store down.', false])
      delays.push(...waits())
    }
    expect([delays.length, Math.min(...delays) >= RESOURCE_POLL_MS, Math.max(...delays) <= 36_000, must(delays[8]) >= 24_000]).toEqual([9, true, true, true])
    feed.refresh()
    expect([feed.error?.message, feed.announce, waits()]).toEqual(['Store down.', 'Refreshing…', []])
    await h.read().answer(listOf())
    expect([feed.error, feed.reading?.data.resources, waits()]).toEqual([null, [], [RESOURCE_POLL_MS]])
  })

  test('an answer to a request older than a change is discarded and read again', async () => {
    const h = fakeHost()
    const feed = new ResourceFeed(h.ctx)
    feed.watch()
    await h.read().answer(BASE)
    elapse()
    const late = h.read()
    feed.supersede()
    expect([h.reads.length, feed.healthy]).toEqual([2, false])
    await late.answer(listOf(pool('old', 1)))
    expect([h.reads.length, feed.reading?.data]).toEqual([3, BASE])
    await h.read().answer(listOf(pool('new', 1)))
    expect([feed.reading?.data.resources[0]?.name, feed.healthy]).toEqual(['new', true])
  })

  test('an unreadable answer is a failure, never an empty list', async () => {
    for (const bad of [null, {}, { ...BASE, revision: '' }, { ...BASE, resources: [{ name: 'a', capacity: 1 }] }, { ...BASE, resources: {} }]) {
      const h = fakeHost()
      const feed = new ResourceFeed(h.ctx)
      feed.watch()
      await h.read().answer(bad)
      expect([feed.reading, feed.error?.code]).toEqual([null, 'unreadable'])
    }
  })

  test('hints and waiting reasons must be text; an unknown reason is still read', async () => {
    const opaque = { toString: null } // throws when rendered as text
    const waiting = (reason: unknown) => ({ ...BASE, resources: [{ ...pool('gpu', 2), waiting: [{ slots: 1, reason }] }] })
    const { name_hint: _name, ...unnamed } = BASE
    const { capacity_hint: _capacity, ...unsized } = BASE
    const code = async (data: unknown) => {
      const h = fakeHost()
      const feed = new ResourceFeed(h.ctx)
      feed.watch()
      await h.read().answer(data)
      return feed.error?.code
    }
    for (const bad of [waiting(opaque), waiting(null), waiting(undefined), { ...BASE, name_hint: opaque }, { ...BASE, capacity_hint: 4096 }, unnamed, unsized]) expect(await code(bad)).toBe('unreadable')
    for (const good of [waiting('fifo'), waiting('added_later')]) expect(await code(good)).toBeUndefined()
  })
})

/** An open draft over `list`, with both capabilities and a good policy read. */
async function drafting(list = BASE) {
  const h = fakeHost()
  const feed = new ResourceFeed(h.ctx)
  const editor = new ResourceEditor(h.ctx, feed)
  feed.watch()
  editor.guard(true, 'ok')
  await h.read().answer(list)
  editor.open()
  const set = (at: number, field: 'name' | 'capacity', value: string) => editor.edit(must(editor.rows?.[at]).id, field, value)
  const reread = async (data: unknown) => { feed.refresh(); await h.read().answer(data) }
  const typed = () => editor.rows?.map(r => [r.name, r.capacity])
  /** Preview the draft; the server answers with `pairs`. */
  const review = async (...pairs: [string, number][]) => {
    void editor.check()
    await h.write().answer({ confirmed: false, revision: editor.base.revision, resources: limits(...pairs), preview: 'proof' })
  }
  return { ...h, feed, editor, set, reread, typed, review }
}

describe('the Shared Resources draft', () => {
  test('previews the whole draft, then a separate confirm sends exactly the reviewed terms once', async () => {
    const d = await drafting()
    d.set(0, 'capacity', '6')
    d.editor.add()
    d.set(2, 'name', 'aux')
    d.set(2, 'capacity', '1')
    void d.editor.check()
    void d.editor.check()
    d.editor.cancel()
    d.set(0, 'capacity', '9')
    expect(d.writes.map(w => w.body)).toEqual([{ revision: BASE.revision, confirmed: false, resources: limits(['browser', 6], ['gpu', 2], ['aux', 1]) }])
    const sorted = limits(['aux', 1], ['browser', 6], ['gpu', 2])
    await d.write().answer({ confirmed: false, revision: BASE.revision, resources: sorted, preview: 'proof', added_later: 1 })
    expect(d.writes).toHaveLength(1)
    void d.editor.confirm()
    void d.editor.confirm()
    d.editor.back()
    expect(d.writes.slice(1).map(w => w.body)).toEqual([{ revision: BASE.revision, confirmed: true, resources: sorted, preview: 'proof' }])
    await d.write().answer({ confirmed: true, revision: 'r2', resources: sorted, preview: null })
    expect([d.editor.rows, d.editor.notice, d.editor.current, d.reads.length]).toEqual([null, 'Host pools saved.', sorted, 2])
    // The read that follows a save may fail: the save stays reported and the saved list shown.
    await d.read().reject(refusal(503, 'Down.'))
    expect([d.editor.notice, d.editor.current, d.feed.error?.message]).toEqual(['Host pools saved.', sorted, 'Down.'])
  })

  test('the saved notice lasts until a manual refresh, or a later failed read or other list', async () => {
    const after = listOf(pool('gpu', 2))
    const saved = async () => {
      const d = await drafting()
      await d.review(['gpu', 2])
      void d.editor.confirm()
      await d.write().answer({ confirmed: true, revision: after.revision, resources: limits(['gpu', 2]), preview: null })
      await d.read().answer(after)
      elapse()
      await d.read().answer(listOf(pool('gpu', 2, [1]))) // the same list, now in use
      expect(d.editor.notice).toBe('Host pools saved.')
      return d
    }
    const manual = await saved()
    manual.feed.refresh()
    expect([manual.editor.notice, manual.feed.announce]).toEqual(['', 'Refreshing…'])
    for (const settle of [(d: Awaited<ReturnType<typeof saved>>) => d.read().reject(refusal(503, 'Down.')), (d: Awaited<ReturnType<typeof saved>>) => d.read().answer(BASE)]) {
      const d = await saved()
      elapse()
      await settle(d)
      expect(d.editor.notice).toBe('')
    }
    // A second save is reported on its own terms, not judged by the first one's.
    const again = await saved()
    again.editor.open()
    await again.review(['gpu', 3])
    void again.editor.confirm()
    await again.write().answer({ confirmed: true, revision: 'r:gpu=3', resources: limits(['gpu', 3]), preview: null })
    await again.read().answer(listOf(pool('gpu', 3)))
    expect(again.editor.notice).toBe('Host pools saved.')
  })

  test('a read that started before the save cannot bring the old list back', async () => {
    const d = await drafting()
    await d.review(['gpu', 2])
    d.feed.refresh()
    const late = d.read()
    void d.editor.confirm()
    await d.write().answer({ confirmed: true, revision: 'r:gpu=2', resources: limits(['gpu', 2]), preview: null })
    await late.answer(BASE)
    expect(d.editor.current).toEqual(limits(['gpu', 2]))
    await d.read().answer(listOf(pool('gpu', 2)))
    expect([d.editor.current.length, d.feed.healthy]).toEqual([1, true])
  })

  test('a poll that sees the new list before the save is answered is not a conflict', async () => {
    const d = await drafting()
    await d.review(['gpu', 2])
    void d.editor.confirm()
    await d.reread(listOf(pool('gpu', 2)))
    expect([d.editor.review?.preview, d.editor.pending]).toEqual(['proof', 'saving'])
    await d.write().answer({ confirmed: true, revision: 'r:gpu=2', resources: limits(['gpu', 2]), preview: null })
    expect([d.editor.rows, d.editor.notice, d.editor.failure]).toEqual([null, 'Host pools saved.', null])
  })

  test('a capacity JSON cannot carry exactly is refused as typed and nothing is sent', async () => {
    const d = await drafting()
    for (const raw of ['', ' 4', '1.5', '04', '1e2', '+4', '-1', '9007199254740993', 'four']) {
      d.set(1, 'capacity', raw)
      await d.editor.check()
      expect([raw, d.typed(), d.editor.errors.get(must(d.editor.rows?.[1]).id)?.capacity, d.editor.takeFocus()])
        .toEqual([raw, [['browser', '4'], ['gpu', raw]], `Capacity is invalid. ${HINTS.capacity_hint}`, `capacity:${must(d.editor.rows?.[1]).id}`])
    }
    expect(d.writes).toHaveLength(0)
    d.set(1, 'capacity', '5')
    expect(d.editor.errors.get(must(d.editor.rows?.[1]).id)?.capacity).toBeUndefined()
  })

  test('names, duplicates and ranges go to the server as typed; its refusal lands on the submitted row', async () => {
    const d = await drafting()
    d.set(1, 'name', 'browser')
    d.set(1, 'capacity', '5000')
    void d.editor.check()
    expect(d.write().body?.['resources']).toEqual(limits(['browser', 4], ['browser', 5000]))
    const id = must(d.editor.rows?.[1]).id
    await d.write().reject(refusal(422, 'resources[1].name repeats an earlier row. Each pool needs its own name.'))
    expect([d.editor.errors.get(id), d.editor.takeFocus(), d.editor.ready]).toEqual([{ name: 'Name repeats an earlier row. Each pool needs its own name.' }, `name:${id}`, true])
    void d.editor.check()
    await d.write().reject(refusal(422, 'resources is too large to store. Configure fewer pools.'))
    expect([d.editor.failure, d.editor.errors.size, d.typed()]).toEqual(['resources is too large to store. Configure fewer pools.', 0, [['browser', '4'], ['browser', '5000']]])
  })

  test('a failed resource or policy read destroys the proof for good and keeps the input', async () => {
    for (const lose of ['resources', 'policy'] as const) {
      const d = await drafting()
      d.set(0, 'capacity', '6')
      await d.review(['browser', 6], ['gpu', 2])
      if (lose === 'policy') d.editor.guard(true, 'failed')
      else { d.feed.refresh(); await d.read().reject(refusal(503, 'Down.')) }
      void d.editor.confirm()
      void d.editor.check()
      expect([d.editor.review, d.editor.block?.retry, d.writes.length]).toEqual([null, true, 1])
      d.set(1, 'capacity', '3')
      if (lose === 'policy') d.editor.guard(true, 'ok')
      else await d.reread(BASE)
      expect([d.editor.review, d.editor.ready, d.typed(), d.editor.notice]).toEqual([null, true, [['browser', '6'], ['gpu', '3']], 'Host list unchanged. Review your draft again.'])
    }
  })

  test('a preview answered after its proof became obsolete is ignored, even once healthy again', async () => {
    const d = await drafting()
    void d.editor.check()
    d.editor.guard(true, 'failed')
    d.editor.guard(true, 'ok')
    void d.editor.check()
    expect([d.writes.length, d.editor.frozen]).toEqual([1, true])
    await d.write().answer({ confirmed: false, revision: BASE.revision, resources: limits(['gpu', 2]), preview: 'old' })
    expect([d.editor.review, d.editor.pending, d.editor.ready, d.editor.notice]).toEqual([null, null, true, 'Host list unchanged. Review your draft again.'])
  })

  test('leaving the view, Back and Cancel drop the proof; a draft survives leaving', async () => {
    const d = await drafting()
    d.set(0, 'capacity', '6')
    await d.review(['browser', 6], ['gpu', 2])
    d.editor.leave()
    expect([d.editor.review, d.typed()?.[0]]).toEqual([null, ['browser', '6']])
    await d.review(['browser', 6], ['gpu', 2])
    d.editor.back()
    expect([d.editor.review, d.typed()?.[0]]).toEqual([null, ['browser', '6']])
    d.editor.cancel()
    expect([d.editor.rows, d.writes.length]).toEqual([null, 2])
  })

  test('a changed host list blocks the draft until it is explicitly kept against the latest list', async () => {
    const d = await drafting()
    await d.review(['browser', 4], ['gpu', 2])
    const moved = listOf(pool('browser', 4), pool('gpu', 2), pool('macos', 1))
    await d.reread(moved)
    expect([d.editor.changed, d.editor.review, d.editor.ready, d.typed()]).toEqual([true, null, false, [['browser', '4'], ['gpu', '2']]])
    d.feed.refresh()
    await d.read().reject(refusal(503, 'Down.'))
    d.editor.keepAgainstLatest()
    expect(d.editor.changed).toBe(true) // only against a good read
    await d.reread(moved)
    d.editor.keepAgainstLatest()
    expect([d.editor.changed, d.editor.ready, d.editor.base.pools.length, d.typed()?.length, d.writes.length]).toEqual([false, true, 3, 2, 1])
    void d.editor.check()
    expect(d.write().body?.['revision']).toBe(moved.revision)
    await d.write().answer({ confirmed: false, revision: moved.revision, resources: limits(['browser', 4], ['gpu', 2]), preview: 'p2' })
    // Occupancy alone is not a change; a second change repeats the reconciliation; the restored list lifts it.
    await d.reread(listOf(pool('browser', 4, [2]), pool('gpu', 2), pool('macos', 1)))
    expect([d.editor.changed, d.editor.review?.preview]).toEqual([false, 'p2'])
    await d.reread(BASE)
    expect([d.editor.changed, d.editor.review]).toEqual([true, null])
    await d.reread(moved)
    expect([d.editor.changed, d.editor.ready, d.editor.review]).toEqual([false, true, null])
  })

  test('a refused or unverified step says so, keeps the draft and needs a newer read before another review', async () => {
    const cases: [unknown, string][] = [
      [refusal(409, 'Pool gpu has active or waiting requests.'), 'Pool gpu has active or waiting requests.'],
      [refusal(503, 'Down.'), 'Save not verified. Down.'],
      [new Error('socket closed'), 'Save not verified. Factonio could not be reached. Check that Hermes is running.'],
    ]
    for (const [err, message] of cases) {
      const d = await drafting()
      await d.review(['gpu', 1])
      void d.editor.confirm()
      await d.write().reject(err)
      void d.editor.confirm()
      void d.editor.check()
      expect([d.editor.failure, d.editor.review, d.editor.ready, d.typed()?.length, d.writes.length, d.reads.length]).toEqual([message, null, false, 2, 2, 2])
      await d.read().answer(BASE)
      expect([d.editor.failure, d.editor.ready]).toEqual([message, true])
    }
    const d = await drafting()
    await d.review(['gpu', 1])
    void d.editor.confirm()
    await d.write().answer({ confirmed: false, revision: 'x', resources: [], preview: 'p' })
    expect([d.editor.failure?.startsWith('Save not verified.'), d.editor.rows?.length, d.editor.notice]).toEqual([true, 2, ''])
  })

  test('lost permission or capability freezes the draft; it can still be cancelled', async () => {
    for (const lose of ['permission', 'capability'] as const) {
      const d = await drafting()
      await d.review(['gpu', 2])
      if (lose === 'permission') await d.reread({ ...BASE, can_edit: false })
      else d.editor.guard(false, 'ok')
      d.set(0, 'capacity', '9')
      d.editor.add()
      void d.editor.confirm()
      void d.editor.check()
      expect([d.editor.frozen, d.typed(), d.writes.length, d.editor.review]).toEqual([true, [['browser', '4'], ['gpu', '2']], 1, null])
      d.editor.cancel()
      d.editor.open()
      expect(d.editor.rows).toBeNull()
    }
  })
})

// --- rendered states ----------------------------------------------------------------------------

const CAPS = ['v2_policy', 'v2_repos', 'v2_resources', 'v2_resources_write']
const policyErr = refusal(503, 'Policy down.')

/** The page at `tab` with `caps`; `/v2/resources` answers `reply` (a rejection when it carries a status). */
async function mounted(tab: string, reply: unknown, caps = CAPS): Promise<{ m: Mounted; tree: () => unknown; calls: () => string[] }> {
  env.queryData = { v2: o => (o.queryKey[2] === 'status' ? { data: { capabilities: caps } } : o.queryKey[2] === 'policy' ? { isError: true, error: policyErr } : { data: undefined, isLoading: true }) }
  const m = mountPage(tab, { rest: () => (typeof reply === 'object' && reply !== null && 'status' in reply ? Promise.reject(reply) : reply) })
  m.render()
  await tick()
  await tick()
  return { m, tree: () => m.render(), calls: () => m.rests.map(r => r.path) }
}
const stateOf = (tree: unknown) => find(tree, n => ['loading', 'error', 'empty', 'unsupported', 'content', 'stale'].includes(String(n.props['data-state'])))?.node.props['data-state']
const button = (tree: unknown, action: string): HostNode | undefined => find(tree, byAttr('data-action', action))?.node

describe('the Resources tab', () => {
  test('loading, empty, failed, older-server and rollout states are told apart', async () => {
    const pending = await mounted('resources', new Promise(() => undefined))
    expect(stateOf(pending.tree())).toBe('loading')
    expect(stateOf((await mounted('resources', listOf())).tree())).toBe('empty')
    const failed = (await mounted('resources', refusal(503, 'Store down.'))).tree()
    expect([stateOf(failed), button(failed, 'retry') !== undefined, text(failed).includes('Store down.')]).toEqual(['error', true, true])
    const older = await mounted('resources', listOf(), ['v2_policy'])
    expect([stateOf(older.tree()), older.calls()]).toEqual(['unsupported', []])
    expect(stateOf((await mounted('resources', refusal(404, 'Not Found'))).tree())).toBe('unsupported')
  })

  test('every request is one line in served order; unknown reasons and extra fields render neutrally', async () => {
    const live = { ...listOf({ ...pool('browser', 4, [1, 1], [[3, 'capacity'], [1, 'fifo'], [2, 'ready'], [1, 'constructor']]), later: { x: 1 } } as never, pool('macos', 1)), extra: [] }
    const view = await mounted('resources', live)
    const [busy, idle] = findAll(view.tree(), byAttr('role', 'group')).filter(h => h.node.props['data-pool'] !== undefined).map(h => h.node)
    expect(findAll(busy, n => n.type === 'li').map(h => normText(h.node))).toEqual([
      '1 slot', '1 slot', '3 slots · Waiting for capacity', '1 slot · Waiting behind earlier requests', '2 slots · Ready to claim slots', '1 slot · Waiting',
    ])
    expect(normText(get(idle, byAttr('data-field', 'usage')))).toBe('0 of 1 slot in use · Idle')
    expect(view.calls()).toEqual(['/v2/resources'])
    view.m.unmount()
    expect(waits()).toEqual([])
  })

  test('a viewer reads the board as read only', async () => {
    const sub = async (reply: unknown, caps = CAPS) => normText(get((await mounted('resources', reply, caps)).tree(), n => hasCls('fc2-sub')(n) && text(n).includes('host')))
    expect(await sub(BASE)).toBe('Shared across this host')
    expect(await sub({ ...BASE, can_edit: false })).toBe('Shared across this host · Read only')
    expect(await sub(BASE, ['v2_resources'])).toBe('Shared across this host · Read only')
  })
})

describe('Settings → Shared Resources', () => {
  test('Edit needs both capabilities and a positive can_edit; the list stays readable', async () => {
    const edit = async (reply: unknown, caps = CAPS) => {
      const tree = (await mounted('settings&section=policy', reply, caps)).tree()
      return [button(tree, 'edit-pools') !== undefined, find(tree, byAttr('data-pool', 'browser')) !== null]
    }
    expect(await edit(BASE)).toEqual([true, true])
    expect(await edit({ ...BASE, can_edit: false })).toEqual([false, true])
    expect(await edit({ ...BASE, can_edit: 'yes' })).toEqual([false, true])
    expect(await edit(BASE, CAPS.slice(0, 3))).toEqual([false, true])
    expect(await edit(BASE, CAPS.slice(0, 2))).toEqual([false, false])
  })

  test('it stays mounted beside a failed policy read, which also keeps editing closed', async () => {
    const view = await mounted('settings&section=policy', BASE)
    const tree = view.tree()
    expect(text(tree)).toContain('Policy down.')
    expect([button(tree, 'edit-pools')?.props['aria-disabled'], button(tree, 'retry') !== undefined]).toEqual(['true', true])
    fire(find(tree, byAttr('data-action', 'edit-pools')))
    expect(find(view.tree(), n => n.type === 'input')).toBeNull()
    expect((await mounted('settings', BASE)).calls()).toEqual([]) // the Repositories section never polls
  })

  test('a reply focuses its result unless the owner moved to a control outside the surface', async () => {
    const control = (inside: boolean) => ({ closest: (selector: string) => (inside && selector === '.fc2-res' ? {} : null) })
    const body = {}
    env.queryData = { v2: () => ({ data: { capabilities: CAPS } }) }
    const review = 'fc2-res-review-h'
    for (const [held, reviewed, saved] of [[control(false), null, null], [control(true), review, 'Edit pools'], [body, review, 'Edit pools'], [null, review, 'Edit pools']]) {
      const h = fakeHost()
      const hooks = new Hooks()
      const focusLog: string[] = []
      const attached = new Set<unknown>()
      const render = () => {
        env.hooks = hooks
        const tree = expand(<SharedResources ctx={h.ctx} policy="ok" onRetryPolicy={() => undefined} />)
        attachRefs(tree, focusLog, attached)
        hooks.flush()
        return tree
      }
      const press = (action: string) => { (must(button(render(), action)).props['onClick'] as (e: object) => void)({ detail: 1 }) }
      /** The control focused by the answer to the write in flight, given while `held` has focus. */
      const answered = async (reply: object) => {
        render()
        focusLog.length = 0
        Object.assign(globalThis.document, { body, activeElement: held })
        await h.write().answer({ revision: BASE.revision, resources: limits(['browser', 4], ['gpu', 2]), ...reply })
        render()
        Object.assign(globalThis.document, { activeElement: body })
        render() // a dropped request is not kept for later
        return focusLog.at(-1) ?? null
      }
      try {
        render()
        await h.read().answer(BASE)
        press('edit-pools')
        press('review-pools')
        expect(await answered({ confirmed: false, preview: 'proof' })).toBe(reviewed as string | null)
        press('confirm-pools')
        expect(await answered({ confirmed: true, preview: null })).toBe(saved as string | null)
      } finally {
        hooks.unmount()
        for (const k of ['body', 'activeElement']) Reflect.deleteProperty(globalThis.document, k)
      }
    }
  })
})
