// What a recorded decision shows until fresh reads settle it (api/settlement.ts, api/reads.ts): one progress for every
// copy, no second write, no old offer back, doubt with a read-only recheck, and counts without the recorded ask.
// No JSX: this module loads before the harness mocks the jsx-runtime.
import { describe, expect, test } from 'bun:test'
import type { PluginContext, PluginRestOptions, QueryClient } from '@hermes/plugin-sdk'
import { deferred, env, makeClient, patchHost, tick } from './harness'
import type { ActionV2 } from '../types/api.generated'

const { ActionExecutor, actionExecutorFor, receiptOf } = await import('../api/actions')
const { actionId, decisionId, isCompleteCountersign, offered } = await import('../api/actionOffer')
const { ReadLog, readLogFor } = await import('../api/reads')
const { boundedSet } = await import('../api/registry')
const { STATUS_KEY, v2Key } = await import('../api/v2')

type Rec = Record<string, unknown>
const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
const WHY: ActionV2['inputs'] = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000, initial: null }]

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
    r.invalidation.resolve()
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

describe('a decision its own surface settles', () => {
  test('leaves the pending counts once recorded, until a fresh read still asks; it takes no lock here', async () => {
    const r = rig()
    const retry = action({ kind: 'record_retry_decision', endpoint: '/retry-decision', pins: { assessment_card_id: 't_1', choice: 'complete_fix' } })
    const asked = item('i', [retry, { ...retry, pins: { ...retry.pins, choice: 'spec_conflict' } }])
    await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
    await r.read(INBOX, box(asked))
    await r.ex.run(retry, {}, r.client)
    expect([r.ex.pending([asked] as never), r.ex.countedInStatus(), r.ex.settled(retry), r.ex.busy(retry)]).toEqual([[], 1, null, false])
    await r.read(INBOX, box(asked))
    expect([r.ex.pending([asked] as never).length, r.ex.countedInStatus()]).toEqual([1, 0])
  })
})

describe('an owner gate', () => {
  const plan = (choice: string, over: ActionV2['pins'] = {}) => action({ kind: 'plan_decision', label: choice, endpoint: '/v2/plan-decision', pins: { workstream: 'w', version: 'v', generation: 0, terms_digest: `t-${choice}`, choice, ...over } })
  const limit = (choice: string, request = 'd_1') => action({ kind: 'merge_only_limit', label: choice, endpoint: '/v2/merge-only-limit', pins: { request_id: request, terms_digest: `t-${choice}`, choice } })

  test('its choices share one decision; another plan version, a later round and another question do not', () => {
    expect([decisionId(plan('approve')) === decisionId(plan('hold')), decisionId(limit('grant')) === decisionId(limit('decline'))]).toEqual([true, true])
    for (const other of [plan('hold', { version: 'v2' }), plan('hold', { generation: 1 })]) expect(decisionId(other)).not.toBe(decisionId(plan('approve')))
    expect(decisionId(limit('grant', 'd_2'))).not.toBe(decisionId(limit('grant')))
  })

  test('a request not delivered yet holds the plan while it refreshes, stays pending, then can be sent again as served', async () => {
    const r = rig(() => ({ delivery: 'pending', message: 'Recorded, not delivered yet.' }))
    const [ask, approve] = [plan('request-changes'), plan('approve')]
    const asked = item('p', [ask, approve])
    await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
    await r.read(INBOX, box(asked))
    await r.ex.run(ask, {}, r.client)
    expect([r.ex.busy(ask), r.ex.refreshing(ask), r.ex.settled(ask), r.ex.settled(approve)?.mine, r.ex.pending([asked] as never).length, r.ex.countedInStatus()]).toEqual([true, true, null, false, 1, 0])
    expect([await r.ex.run(ask, {}, r.client), await r.ex.run(approve, {}, r.client), r.posts.length]).toEqual([{ ok: false, skipped: true }, { ok: false, skipped: true }, 1])
    await r.read(INBOX, box(item('p', [ask])))
    r.invalidation.resolve()
    await tick()
    expect([r.ex.busy(ask), (await r.ex.run(ask, {}, r.client)).ok, r.posts.length]).toEqual([false, true, 2])
  })

  test('a promise approval and a held plan leave their item waiting; an approved plan does not', async () => {
    const promise = action({ kind: 'promise_approval', endpoint: '/v2/promise-approval', pins: { amendment_card_id: 't_1' } })
    for (const [a, waits] of [[promise, 1], [plan('hold'), 1], [plan('approve'), 0], [limit('decline'), 0]] as const) {
      const r = rig()
      const asked = item('g', [a])
      await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
      await r.read(INBOX, box(asked))
      await r.ex.run(a, {}, r.client)
      expect([a.kind, r.phase(a), r.ex.pending([asked] as never).length, r.ex.countedInStatus(), r.ex.decided('g')]).toEqual([a.kind, ['refreshing', null], waits, 1 - waits, waits === 0])
    }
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

describe('the other choices of a recorded decision', () => {
  const harness = (kind: string): ActionV2 => action({ kind, label: kind, endpoint: '/repos/acme/harness/approve', pins: kind === 'revoke_harness' ? { revoke: true } : { expected_digest: 'd' } })
  const pairs = [['Harness', harness('approve_harness'), harness('revoke_harness')], ['Design', design('approve_design', 'approve'), design('request_design_revision', 'revise')]] as const

  for (const [name, first, second] of pairs) {
    test(`${name}: stay locked until the invalidation and every read it asked for ended, whichever ends last`, async () => {
      for (const last of ['read', 'invalidation'] as const) {
        const r = rig()
        const other = action()
        for (const key of [INBOX, DETAIL]) await r.read(key, box(item('i', [first, second])))
        await r.ex.run(first, {}, r.client)
        const slow = deferred<unknown>()
        const reading = r.log.track(DETAIL, () => slow.promise)
        const asked = item('i', [second])
        await r.read(INBOX, box(asked))
        const locked = async () => {
          expect([last, r.phase(first), r.ex.settled(second)?.mine, await r.ex.run(second, {}, r.client), r.posts.length]).toEqual([last, ['reconciled', null], false, { ok: false, skipped: true }, 1])
        }
        await locked()
        // The fresh inbox still asks, so the ask counts although its choice waits.
        expect(r.ex.pending([asked] as never)).toHaveLength(1)
        const endRead = async () => { slow.resolve({ actions: [] }); await reading }
        const endInvalidation = async () => { r.invalidation.resolve(); await tick() }
        await (last === 'read' ? endInvalidation() : endRead())
        await locked()
        expect((await r.ex.run(other, {}, r.client)).ok).toBe(true)
        await (last === 'read' ? endRead() : endInvalidation())
        expect([r.ex.settled(second), (await r.ex.run(second, {}, r.client)).ok, r.posts.length]).toEqual([null, true, 3])
      }
    })
  }

  for (const [name, first, second] of pairs) {
    /** Both queries offered both choices, and the first was recorded. */
    const recorded = async () => {
      const r = rig()
      for (const key of [INBOX, DETAIL]) await r.read(key, box(item('i', [first, second])))
      await r.ex.run(first, {}, r.client)
      const locked = async (phase: ReturnType<typeof r.phase>) => {
        const { length } = r.posts
        expect([r.phase(first), r.ex.settled(second)?.mine, await r.ex.run(second, {}, r.client), r.posts.length]).toEqual([phase, false, { ok: false, skipped: true }, length])
      }
      const open = async () => { expect([r.ex.settled(second), (await r.ex.run(second, {}, r.client)).ok, r.posts.length]).toEqual([null, true, 2]) }
      const slow = () => {
        const gate = deferred<unknown>()
        const reading = r.log.track(DETAIL, () => gate.promise).catch(() => undefined)
        return { answer: async () => { gate.resolve({}); await reading }, fail: async () => { gate.reject(new Error('503')); await reading } }
      }
      /** The first refresh ends well with neither choice offered. */
      const ended = async () => {
        for (const key of [INBOX, DETAIL]) await r.read(key, {})
        r.invalidation.resolve()
        await tick()
        await locked(['reconciled', null])
      }
      return { ...r, locked, open, slow, ended }
    }

    test(`${name}: a later refresh holds what it newly offers until its own reads end; one that fails keeps it held`, async () => {
      for (const end of ['answer', 'fail'] as const) {
        const r = await recorded()
        await r.ended()
        const detail = r.slow()
        await r.read(INBOX, box(item('i', [second])))
        await r.locked(['reconciled', null])
        await detail[end]()
        if (end === 'fail') {
          await r.locked(['unconfirmed', 'failed'])
          await r.read(DETAIL, {})
        }
        await r.open()
      }
    })

    test(`${name}: a query that could not be read qualifies the receipt, whichever answers first, until a clean refresh`, async () => {
      for (const order of ['gone first', 'failed first'] as const) {
        const r = await recorded()
        const detail = r.slow()
        r.invalidation.resolve()
        await tick()
        const asked = item('i', [second])
        if (order === 'failed first') {
          const inbox = deferred<unknown>()
          const reading = r.log.track(INBOX, () => inbox.promise)
          await detail.fail()
          await r.locked(['refreshing', null])
          inbox.resolve(box(asked))
          await reading
        } else {
          await r.read(INBOX, box(asked))
          await detail.fail()
        }
        await r.locked(['unconfirmed', 'failed'])
        // The fresh inbox still asks for the other choice, and its next answer alone clears nothing.
        expect(r.ex.pending([asked] as never)).toHaveLength(1)
        await r.read(INBOX, box(asked))
        await r.locked(['unconfirmed', 'failed'])
        void r.ex.recheck(first, r.client)
        const again = r.slow()
        await r.read(INBOX, box(asked))
        await tick()
        await r.locked(['reconciled', null])
        await again.answer()
        await r.open()
      }
    })

    test(`${name}: a choice open since its refresh stays open through a later one, and once withdrawn waits like a new one`, async () => {
      const r = await recorded()
      await r.ended()
      await r.read(INBOX, box(item('i', [second])))
      const detail = r.slow()
      await r.read(INBOX, box(item('i', [second])))
      expect(r.ex.settled(second)).toBeNull()
      await detail.fail()
      expect([r.phase(first), r.ex.settled(second)]).toEqual([['reconciled', null], null])
      const next = r.slow()
      await r.read(INBOX, box())
      await r.read(INBOX, box(item('i', [second])))
      await r.locked(['reconciled', null])
      await next.answer()
      await r.open()
    })
  }

  test('a decision seen gone, then offered anew after a failed read, may be sent again once a refresh ends well', async () => {
    const r = rig()
    const [, first] = pairs[0]
    for (const key of [INBOX, DETAIL]) await r.read(key, box(item('i', [first])))
    r.invalidation.resolve()
    await r.ex.run(first, {}, r.client)
    const slow = deferred<unknown>()
    const reading = r.log.track(DETAIL, () => slow.promise).catch(() => undefined)
    await r.read(INBOX, box())
    slow.reject(new Error('503'))
    await reading
    await tick()
    await r.read(INBOX, box(item('i', [first])))
    expect([r.phase(first), await r.ex.run(first, {}, r.client)]).toEqual([['unconfirmed', 'failed'], { ok: false, skipped: true }])
    void r.ex.recheck(first, r.client)
    const both = [INBOX, DETAIL].map(key => ({ key, gate: deferred<unknown>() })).map(({ key, gate }) => ({ gate, done: r.log.track(key, () => gate.promise) }))
    for (const { gate, done } of both) {
      gate.resolve(box(item('i', [first])))
      await done
    }
    await tick()
    expect([r.phase(first), (await r.ex.run(first, {}, r.client)).ok, r.posts.length]).toEqual([null, true, 2])
  })

  test('the same decision offered again waits for that end too, and one its query stopped offering never opens', async () => {
    const r = rig()
    const [, first, second] = pairs[0]
    await r.read(INBOX, box(item('i', [first, second])))
    await r.ex.run(first, {}, r.client)
    const slow = deferred<unknown>()
    const reading = r.log.track(DETAIL, () => slow.promise)
    await r.read(INBOX, box(item('i', [second])))
    await r.read(INBOX, box(item('i', [first])))
    expect([r.phase(first), await r.ex.run(first, {}, r.client)]).toEqual([['reconciled', null], { ok: false, skipped: true }])
    await r.read(INBOX, box())
    r.invalidation.resolve()
    slow.resolve({})
    await reading
    await tick()
    expect([r.phase(first), r.ex.settled(second)?.mine]).toEqual([['reconciled', null], false])
  })

  test('a decision only a later refresh shows gone opens its other choices when that one ends', async () => {
    const r = rig()
    const [, first, second] = pairs[0]
    r.invalidation.resolve()
    await r.read(INBOX, box(item('i', [first, second])))
    await r.ex.run(first, {}, r.client)
    await r.read(INBOX, box(item('i', [first, second])))
    await tick()
    expect([r.phase(first), r.ex.settled(second)?.mine]).toEqual([['unconfirmed', 'offered'], false])
    const slow = deferred<unknown>()
    const reading = r.log.track(DETAIL, () => slow.promise)
    await r.read(INBOX, box(item('i', [second])))
    expect([r.phase(first), r.ex.settled(second)?.mine]).toEqual([['reconciled', null], false])
    slow.resolve({})
    await reading
    expect(r.ex.settled(second)).toBeNull()
  })

  test('an answer overtaken by a newer one of the same query says nothing', async () => {
    const r = rig()
    const land = action()
    await r.read(INBOX, box(item('i', [land])))
    await r.ex.run(land, {}, r.client)
    const older = deferred<unknown>()
    const late = r.log.track(INBOX, () => older.promise)
    await r.read(INBOX, box())
    older.resolve(box(item('i', [land])))
    await late
    expect(r.phase(land)).toEqual(['reconciled', null])
  })
})

describe('another connection or profile', () => {
  let profile = 'one'
  const inScopes = async (run: (to: (next: string) => void) => Promise<void>) => {
    const atom = (get: () => string) => ({ get, subscribe: () => () => undefined })
    const restore = patchHost({ state: { gatewayProfile: atom(() => profile), connectionId: atom(() => 'c') } })
    profile = 'one'
    try { await run(next => { profile = next }) } finally { restore() }
  }

  test('has its own locks, receipts and failures, and leaving one keeps what was recorded there', () => inScopes(async to => {
    const posts: string[] = []
    const ctx = { rest: async () => { posts.push(profile); return { ok: true } } } as unknown as PluginContext
    const land = action()
    const run = () => actionExecutorFor(ctx).run(land, {}, null)
    const mine = () => actionExecutorFor(ctx).settled(land)?.mine ?? null
    const shown = actionExecutorFor(ctx)
    expect([(await run()).ok, await run(), mine()]).toEqual([true, { ok: false, skipped: true }, true])
    to('two')
    // A control still showing the first scope sends nothing to the second.
    expect([mine(), await shown.run(action({ kind: 'publish_change' }), {}, null), posts]).toEqual([null, { ok: false, skipped: true }, ['one']])
    expect([(await run()).ok, await run(), mine(), posts]).toEqual([true, { ok: false, skipped: true }, true, ['one', 'two']])
    to('one')
    expect([mine(), await run(), posts.length]).toEqual([true, { ok: false, skipped: true }, 2])
  }))

  test('a request answered after the switch settles where it was sent', () => inScopes(async to => {
    const gates = [deferred<unknown>(), deferred<unknown>()]
    let sent = 0
    const ctx = { rest: () => gates[sent++]?.promise } as unknown as PluginContext
    const [land, publish] = [action(), action({ kind: 'publish_change' })]
    const first = actionExecutorFor(ctx)
    const sending = [first.run(land, {}, null), first.run(publish, {}, null)]
    to('two')
    const second = actionExecutorFor(ctx)
    expect([second.busy(land), second.busy(publish)]).toEqual([false, false])
    gates[0]?.resolve({ ok: true })
    gates[1]?.reject({ status: 500, body: { detail: 'No.' } })
    await Promise.all(sending)
    expect([second.settled(land), first.settled(land)?.receipt, first.busy(publish)]).toEqual([null, 'Recorded', false])
  }))
})

describe('a chat\u2019s count of the other chats\u2019 asks', () => {
  const chat = v2Key('inbox', 'session', 's')
  const all = v2Key('inbox', 'global', 'focus', 's')

  test('drops an ask recorded elsewhere once, until that chat is read again, and never its own', async () => {
    const r = rig()
    const [far, own, unseen] = [1, 2, 3].map(n => action({ pins: { change_id: n } })) as [ActionV2, ActionV2, ActionV2]
    const mine = item('own', [own])
    await r.read(chat, box(mine))
    await r.read(all, box({ ...item('far', [far]), in_session: false }, { ...mine, in_session: true }, { ...item('unseen', [unseen]), in_session: true }))
    await r.read(v2Key('inbox', 'global'), box(item('far', [far])))
    const outside = (key = chat) => r.ex.countedOutside(key, [mine] as never)
    for (const a of [own, unseen]) await r.ex.run(a, {}, r.client)
    expect(outside()).toBe(0)
    // Another chat holds neither.
    expect(r.ex.countedOutside(v2Key('inbox', 'session', 'other'), [])).toBe(2)
    await r.ex.run(far, {}, r.client)
    expect(outside()).toBe(1)
    await r.read(chat, box(mine))
    expect(outside()).toBe(0)
  })
})

describe('kept state', () => {
  test('is bounded to its most recent entries, and what the host shows never replaces a read', async () => {
    const m = new Map([['a', 1], ['b', 2]])
    boundedSet(m, 'a', 3, 2)
    boundedSet(m, 'c', 4, 2)
    expect([...m]).toEqual([['a', 3], ['c', 4]])
    const log = new ReadLog()
    log.shown('["k"]', 'cached')
    log.shown('["none"]', undefined)
    expect(log.latest()).toEqual([['["k"]', 'cached']])
    await log.track(['k'], () => 'read')
    log.shown('["k"]', 'cached')
    expect(log.latest()).toEqual([['["k"]', 'read']])
  })
})
