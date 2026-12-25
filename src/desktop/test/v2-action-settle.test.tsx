// What a recorded decision shows until fresh reads settle it (api/settlement.ts, api/reads.ts): one progress for every
// copy, no second write, no old offer back, doubt with a read-only recheck, and counts without the recorded ask.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions, QueryClient } from '@hermes/plugin-sdk'
import { deferred, env, makeClient, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

const { ActionExecutor, receiptOf } = await import('../api/actions')
const { actionId, decisionId, isCompleteCountersign, offered } = await import('../api/actionOffer')
const { readLogFor } = await import('../api/reads')
const { STATUS_KEY, v2Key } = await import('../api/v2')

type Rec = Record<string, unknown>
const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
const WHY: ActionV2['inputs'] = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }]

const action = (over: Partial<ActionV2> = {}): ActionV2 => ({
  kind: 'land_change', label: 'Land', consequence_label: 'Merges it.', enabled: true, disabled_reason: null, endpoint: '/land-change', method: 'POST',
  pins: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD }, inputs: [], confirmation: 'none', accepts_idempotency_key: false, ...over,
})
const design = (kind: string, decision: string) => action({ kind, label: kind, endpoint: '/trail/decisions', pins: { workstream: 'w', phase: 'design', decision } })
const item = (id: string, actions: ActionV2[]) => ({ id, needs_you: true, lane: 'needs_you', actions })
const box = (...items: unknown[]) => ({ items, summary: { need_you_count: items.length } })

const INBOX = v2Key('inbox', 'global')
const DETAIL = v2Key('workstream', 'w')

/** An executor over one context whose POSTs and reads the test answers. */
function rig(post: (path: string, opts?: PluginRestOptions) => unknown = () => ({ ok: true })) {
  const posts: Rec[] = []
  const ctx = { rest: async (path: string, opts?: PluginRestOptions) => { posts.push(opts?.body as Rec); return post(path, opts) } } as unknown as PluginContext
  const invalidation = deferred<void>()
  let refreshes = 0
  const client = { invalidateQueries: () => { refreshes++; return invalidation.promise } } as unknown as QueryClient
  const ex = new ActionExecutor(ctx)
  const log = readLogFor(ctx)
  const read = async (key: readonly unknown[], data: unknown) => { await log.track(key, () => data).catch(() => undefined) }
  return { ctx, ex, log, client, posts, read, invalidation, refreshes: () => refreshes, phase: (a: ActionV2) => { const s = ex.settled(a); return s === null ? null : [s.phase, s.doubt] } }
}

describe('a recorded decision', () => {
  test('stays spent through a resolved invalidation, an older read and a remount until a newer read drops it', async () => {
    const r = rig()
    const land = action()
    await r.read(INBOX, box(item('i', [land])))
    const older = deferred<unknown>()
    const late = r.log.track(DETAIL, () => older.promise)
    await r.ex.run(land, {}, r.client)
    expect(r.phase(land)).toEqual(['refreshing', null])
    const fresh = deferred<unknown>()
    const reading = r.log.track(INBOX, () => fresh.promise)
    r.invalidation.resolve()
    older.resolve({ units: [{ actions: [land] }] })
    await late
    await tick()
    expect(r.phase({ ...land, label: 'Another copy' })).toEqual(['refreshing', null])
    expect(await r.ex.run({ ...land }, {}, r.client)).toEqual({ ok: false, skipped: true })
    fresh.resolve(box())
    await reading
    expect([r.phase(land), r.posts.length]).toEqual([['reconciled', null], 1])
    // Another surface still caching the old offer cannot send it either; a read after that offering it anew can.
    expect(await r.ex.run(land, {}, r.client)).toEqual({ ok: false, skipped: true })
    await r.read(INBOX, box(item('i', [land])))
    expect(r.phase(land)).toBeNull()
  })

  test('a fresh read that still offers it, a failed refresh, and no read at all are doubts; recheck reads and never sends', async () => {
    const r = rig()
    const land = action()
    await r.read(INBOX, box(item('i', [land])))
    await r.ex.run(land, {}, r.client)
    await r.read(INBOX, box(item('i', [land])))
    expect(r.phase(land)).toEqual(['unconfirmed', 'offered'])
    void r.ex.recheck(land, r.client)
    expect([r.phase(land), r.refreshes()]).toEqual([['refreshing', null], 2])
    const failed = r.log.track(INBOX, () => Promise.reject(new Error('503'))).catch(() => undefined)
    r.invalidation.resolve()
    await failed
    await tick()
    expect(r.phase(land)).toEqual(['unconfirmed', 'failed'])
    void r.ex.recheck(land, r.client)
    await r.read(INBOX, box())
    expect([r.phase(land), r.posts.length]).toEqual([['reconciled', null], 1])
    const alone = rig()
    alone.invalidation.resolve()
    await alone.ex.run(land, {}, alone.client)
    await new Promise(resolve => { setTimeout(resolve, 1050) })
    expect(alone.phase(land)).toEqual(['unconfirmed', 'unseen'])
  })

  test('an answer without the offer from a query that never carried it settles nothing', async () => {
    const r = rig()
    const land = action()
    await r.read(INBOX, box(item('i', [land])))
    await r.ex.run(land, {}, r.client)
    await r.read(v2Key('repos'), { repos: [] })
    expect(r.phase(land)).toEqual(['refreshing', null])
  })

  test('the other choice of the same decision waits, then may be offered anew; another target is independent', async () => {
    const gate = deferred<unknown>()
    const r = rig(() => gate.promise)
    const approve = design('approve_design', 'approve')
    const revise = design('request_design_revision', 'revise')
    const other = action({ pins: { repo: 'acme/api', change_id: 43, expected_head_sha: HEAD } })
    await r.read(DETAIL, { actions: [approve, revise] })
    const sending = r.ex.run(approve, {}, r.client)
    expect([r.ex.busy(approve), r.ex.waits(revise), r.ex.busy(other), r.ex.waits(other)]).toEqual([true, true, false, false])
    expect(await r.ex.run(revise, {}, r.client)).toEqual({ ok: false, skipped: true })
    gate.resolve({ ok: true })
    await sending
    expect(r.ex.settled(revise)?.mine).toBe(false)
    await r.read(DETAIL, { actions: [revise] })
    expect([r.phase(approve), r.phase(revise)]).toEqual([['reconciled', null], null])
  })

  test('a failed write records nothing and may be sent again', async () => {
    for (const status of [403, 409, 422, 500]) {
      const r = rig(() => Promise.reject({ status, body: { detail: 'No.' } }))
      expect(await r.ex.run(action(), {}, r.client)).toMatchObject({ ok: false, error: { message: 'No.' } })
      expect([r.phase(action()), r.ex.busy(action())]).toEqual([null, false])
    }
  })

  test('a repeatable action is busy only while its refresh reads', async () => {
    const r = rig()
    const refresh = action({ kind: 'refresh_gate' })
    await r.ex.run(refresh, {}, r.client)
    expect([r.ex.busy(refresh), r.ex.refreshing(refresh), r.ex.settled(refresh)]).toEqual([true, true, null])
    r.invalidation.resolve()
    await tick()
    expect(r.ex.busy(refresh)).toBe(false)
    await r.ex.run(refresh, {}, r.client)
    expect(r.posts).toHaveLength(2)
  })
})

describe('the needs-you count', () => {
  test('drops one recorded ask once, until a status read asked for afterwards counts it', async () => {
    const r = rig()
    const land = action()
    const asked = item('i', [land])
    await r.read(STATUS_KEY, { attention: { need_you_count: 2 } })
    await r.read(INBOX, box(asked))
    await r.read(v2Key('inbox', 'session', 's'), box(asked))
    expect([r.ex.countedInStatus(), r.ex.handled(asked)]).toEqual([0, false])
    await r.ex.run(land, {}, r.client)
    expect([r.ex.countedInStatus(), r.ex.handled(asked), r.ex.handled(item('j', [action({ pins: { change_id: 1 } })]))]).toEqual([1, true, false])
    await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
    expect(r.ex.countedInStatus()).toBe(0)
  })

  test('a still offered ask counts again, and a repeatable action never changes it', async () => {
    const r = rig()
    const land = action()
    const refresh = action({ kind: 'refresh_gate' })
    await r.read(INBOX, box(item('i', [land]), item('r', [refresh])))
    await r.ex.run(refresh, {}, r.client)
    expect([r.ex.countedInStatus(), r.ex.handled(item('r', [refresh]))]).toEqual([0, false])
    await r.ex.run(land, {}, r.client)
    await r.read(INBOX, box(item('i', [land])))
    expect([r.ex.countedInStatus(), r.ex.handled(item('i', [land]))]).toEqual([0, false])
  })
})

describe('what a success says', () => {
  test('a receipt never claims more than was served', () => {
    expect([receiptOf('land_change', { ok: true }), receiptOf('land_change', { merged: true }), receiptOf('land_change', { queued: true, merged: false }), receiptOf('approve_design', { message: 'Build started' }),
      receiptOf('countersign', { message: ' Countersigned. ' }), receiptOf('countersign', null)]).toEqual(['Recorded', 'Landed', 'Queued, not landed yet', 'Recorded', 'Countersigned', 'Recorded'])
  })

  test('a queued landing is announced as queued', async () => {
    env.notifications.length = 0
    await rig(() => ({ queued: true })).ex.run(action(), {}, makeClient() as unknown as QueryClient)
    expect(env.notifications).toEqual([{ kind: 'info', message: 'Land \u00b7 Queued, not landed yet' }])
  })
})

describe('action identity', () => {
  test('ignores label, key order and list order, never kind, endpoint, method or a pin', () => {
    const a = action({ pins: { a: 1, ids: ['x', 'y'] } })
    expect(actionId({ ...a, pins: { ids: ['y', 'x'], a: 1 } })).toBe(actionId(a))
    for (const over of [{ kind: 'k' }, { endpoint: '/x' }, { method: 'PATCH' as const }, { pins: { a: 2, ids: ['x', 'y'] } }]) expect(actionId({ ...a, ...over } as ActionV2)).not.toBe(actionId(a))
  })

  test('only the choices of one decision share it', () => {
    expect(decisionId(design('approve_design', 'a'))).toBe(decisionId(design('request_design_revision', 'b')))
    const harness = (kind: string, slug: string) => decisionId(action({ kind, endpoint: `/repos/${slug}/harness/approve`, pins: {} }))
    expect(harness('approve_harness', 'a')).toBe(harness('revoke_harness', 'a'))
    expect(harness('approve_harness', 'a')).not.toBe(harness('approve_harness', 'b'))
  })

  test('a countersign is offered only with its held confirmation, reason, exact target and its own scope', () => {
    const pins = { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD, verify_card_ids: ['t_1'] }
    const sign = action({ kind: 'countersign', endpoint: '/countersign', confirmation: 'hold_or_sha', inputs: WHY, accepts_idempotency_key: true, pins })
    const special = { ...sign, kind: 'countersign_specialists', pins: { repo: 'acme/api', change_id: 'feat/x', expected_head_sha: HEAD, specialist_reviewer_ids: ['sec'], policy_revision: 'r' } }
    expect([sign, special, { ...sign, pins: { ...pins, verify_card_ids: [], panel_id: 'vp_1' } }].map(isCompleteCountersign)).toEqual([true, true, true])
    const broken: ActionV2[] = [
      { ...sign, confirmation: 'confirm' }, { ...sign, confirmation: 'none' }, { ...sign, inputs: [] }, { ...sign, inputs: WHY.map(i => ({ ...i, required: false })) },
      { ...sign, accepts_idempotency_key: false }, { ...sign, pins: { ...pins, expected_head_sha: 'a1b2c3d' } }, { ...sign, pins: { ...pins, repo: ' ' } },
      { ...sign, pins: { ...pins, verify_card_ids: [] } }, { ...sign, pins: { ...pins, policy_revision: 'r' } }, { ...special, pins: { ...special.pins, panel_id: 'vp_1' } },
      { ...special, pins: { ...special.pins, specialist_reviewer_ids: [] } },
    ]
    expect(broken.map(a => offered(a).enabled)).toEqual(broken.map(() => false))
    expect(offered({ ...sign, confirmation: 'confirm' }).disabled_reason).toContain('Countersign unavailable')
    const land = action({ confirmation: 'confirm' })
    expect(offered(land)).toBe(land)
  })
})
