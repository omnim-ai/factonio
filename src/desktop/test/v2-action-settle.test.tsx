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
  pins: { repo: 'acme/api', change_id: 42, expected_head_sha: HEAD }, inputs: [], confirmation: 'none', accepts_idempotency_key: false, still_waits: null, ...over,
})
const design = (option: string, label: string) => action({ kind: 'decide', label, endpoint: '/v2/decide', pins: { stream: 'w', question: 'e_aa1234567890', digest: 'c'.repeat(64), option } })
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

  test('an index naming an item the Inbox dropped is out of date until it is read after that; while a read still offers it, unsure', async () => {
    const r = rig()
    const land = action()
    const index = v2Key('work', 'active', '')
    const left = () => r.ex.left('i', index)
    await r.read(INBOX, box(item('i', [land])))
    await r.read(DETAIL, { actions: [land] })
    await r.read(index, {})
    expect(left()).toBeNull()
    await r.ex.run(land, {}, r.client)
    expect([left(), r.ex.left('other', index)]).toEqual(['spent', null])
    const racing = deferred<unknown>()
    const reading = r.log.track(index, () => racing.promise)
    await r.read(DETAIL, { actions: [land] })
    await r.read(INBOX, box())
    expect(left()).toBe('unsure')
    await r.read(DETAIL, { actions: [] })
    racing.resolve({})
    await reading
    expect(left()).toBe('spent')
    await r.read(index, {})
    expect(left()).toBeNull()
    // What decides nothing, or leaves the question open, takes nothing out.
    for (const over of [{ kind: 'recheck_panel' }, { kind: 'decide', endpoint: '/v2/decide', still_waits: true as const, pins: { stream: 'w', question: 'e_bb1234567890', digest: 'a'.repeat(64), option: 'hold_plan' } }]) {
      const other = rig()
      await other.read(INBOX, box(item('i', [action(over)])))
      await other.ex.run(action(over), {}, other.client)
      expect([over.kind, other.ex.left('i', index)]).toEqual([over.kind, null])
    }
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
    const revise = design('change_design', 'revise')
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

describe('a repair decision on the common path', () => {
  test('leaves the pending counts once recorded, until a fresh read still asks', async () => {
    const r = rig()
    const retry = action({ kind: 'decide', endpoint: '/v2/decide', pins: { stream: 'w', question: 'e_123456789012', digest: 'f'.repeat(64), option: 'complete_fix' } })
    const asked = item('i', [retry, { ...retry, pins: { ...retry.pins, option: 'spec_conflict' } }])
    await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
    await r.read(INBOX, box(asked))
    await r.ex.run(retry, {}, r.client)
    expect([r.ex.pending([asked] as never), r.ex.countedInStatus(), r.phase(retry)]).toEqual([[], 1, ['refreshing', null]])
    await r.read(INBOX, box(asked))
    expect([r.ex.pending([asked] as never).length, r.ex.countedInStatus()]).toEqual([1, 0])
  })
})

describe('an owner gate', () => {
  const plan = (option: string, over: ActionV2['pins'] = {}) => action({ kind: 'decide', label: option, still_waits: option === 'hold_plan' ? true : null, endpoint: '/v2/decide', pins: { stream: 'w', question: 'e_bb1234567890', digest: 'a'.repeat(64), option, ...over } })
  const limit = (choice: string, question = 'e_bb1234567893') => plan(choice, { question })

  test('its choices share one decision; another plan version, a later round and another question do not', () => {
    expect([decisionId(plan('approve_plan')) === decisionId(plan('hold_plan')), decisionId(limit('grant')) === decisionId(limit('decline'))]).toEqual([true, true])
    for (const other of [plan('hold_plan', { digest: 'b'.repeat(64) }), plan('hold_plan', { question: 'e_bb1234567891' })]) expect(decisionId(other)).not.toBe(decisionId(plan('approve_plan')))
    expect(decisionId(limit('grant', 'e_bb1234567894'))).not.toBe(decisionId(limit('grant')))
  })

  const FEEDBACK = 'Add a rollback step.'
  const ask = { ...plan('change_plan'), inputs: WHY.map(i => ({ ...i, name: 'note', label: 'Note' })) }
  const next = plan('change_plan', { question: 'e_bb1234567891' })
  const PLAN = [plan('approve_plan'), plan('hold_plan'), ask]
  const pending = 'Request recorded. Delivery to Define is pending.'

  /** The dispatcher retries delivery. No owner press should send that request again. */
  async function requested(delivery: 'pending' | 'done' = 'pending') {
    const message = delivery === 'pending' ? pending : 'Request recorded. Define Card t_50973a82 delivers your request.'
    const r = rig(() => ({ decision_id: 'e_123456789abc', delivery, message }))
    await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
    await r.read(INBOX, box(item('p', PLAN)))
    await r.read(DETAIL, { actions: PLAN })
    await r.ex.run(ask, { note: FEEDBACK }, r.client)
    /** All options on the recorded question stay locked. */
    const locked = async (phase: ReturnType<typeof r.phase>) => {
      const { length } = r.posts
      expect([r.phase(ask), PLAN.map(a => r.ex.settled(a)?.mine), r.ex.busy(ask)]).toEqual([phase, [false, false, true], false])
      for (const a of PLAN) expect(await r.ex.run(a, { note: FEEDBACK }, r.client)).toEqual({ ok: false, skipped: true })
      expect(r.posts.length).toBe(length)
    }
    const fail = async (key: readonly unknown[]) => { await r.log.track(key, () => Promise.reject(new Error('503'))).catch(() => undefined) }
    const ended = async () => { r.invalidation.resolve(); await tick() }
    return { ...r, locked, fail, ended }
  }

  test('an undelivered request keeps its receipt and lock through refresh without asking the owner to send it again', async () => {
    const r = await requested()
    const asked = item('p', PLAN)
    expect([r.ex.settled(ask)?.receipt, r.ex.pending([asked] as never).length, r.ex.countedInStatus(), r.ex.decided('p')]).toEqual([`${pending} (e_123456789abc)`, 0, 1, true])
    await r.locked(['refreshing', null])
    const slow = deferred<unknown>()
    const reading = r.log.track(DETAIL, () => slow.promise)
    await r.read(INBOX, box())
    await r.ended()
    await r.locked(['reconciled', null])
    slow.resolve({ actions: [] })
    await reading
    await r.locked(['reconciled', null])
    expect(r.posts.map(p => p['note'])).toEqual([FEEDBACK])
  })

  test('a request that stays pending is locked even if stale reads offer it again', async () => {
    const r = await requested()
    for (const key of [INBOX, DETAIL]) await r.read(key, box(item('p', PLAN)))
    await r.ended()
    await r.locked(['unconfirmed', 'offered'])
    expect(r.posts.length).toBe(1)
  })

  for (const delivery of ['pending', 'done'] as const) {
    test(`a ${delivery} request without a good refresh stays locked and in doubt: no read, a failed one, one of two`, async () => {
      const unread = await requested(delivery)
      await unread.ended()
      await unread.locked(['refreshing', null])
      await new Promise(resolve => { setTimeout(resolve, 1050) })
      await unread.locked(['unconfirmed', 'unseen'])
      const failed = await requested(delivery)
      for (const key of [INBOX, DETAIL]) await failed.fail(key)
      await failed.ended()
      await failed.locked(['unconfirmed', 'failed'])
      for (const order of [[INBOX, DETAIL], [DETAIL, INBOX]]) {
        const mixed = await requested(delivery)
        for (const key of order) await (key === INBOX ? mixed.read(INBOX, box()) : mixed.fail(DETAIL))
        await mixed.ended()
        await mixed.locked(['unconfirmed', 'failed'])
      }
    })
  }

  test('a refresh after a failed one opens a new question without sending it', async () => {
    const r = await requested()
    await r.read(INBOX, box(item('p2', [next])))
    await r.fail(DETAIL)
    await r.ended()
    void r.ex.recheck(ask, r.client)
    const slow = deferred<unknown>()
    const reading = r.log.track(DETAIL, () => slow.promise)
    await r.read(INBOX, box(item('p2', [next])))
    await tick()
    await r.locked(['reconciled', null])
    slow.resolve({ actions: [next] })
    await reading
    expect([r.refreshes(), r.posts.length, r.ex.settled(next), r.ex.settled(PLAN[0] as ActionV2)?.mine]).toEqual([2, 1, null, false])
  })

  test('reads that disagree about an undelivered request leave it in doubt, whichever answers last', async () => {
    for (const old of [PLAN, [ask]]) {
      for (const first of ['new question', 'old plan'] as const) {
        const r = await requested()
        const fresh = deferred<unknown>()
        const stale = deferred<unknown>()
        const inbox = r.log.track(INBOX, () => fresh.promise)
        const detail = r.log.track(DETAIL, () => stale.promise)
        const reads = [() => { fresh.resolve(box(item('p2', [next]))); return inbox }, () => { stale.resolve({ actions: old }); return detail }]
        for (const read of first === 'new question' ? reads : reads.reverse()) await read()
        await r.ended()
        await r.locked(['unconfirmed', 'offered'])
      }
    }
  })

  test('a different question served by a read that had not offered the plan opens too', async () => {
    const r = rig(() => ({ decision_id: 'e_123456789abc', delivery: 'pending', message: pending }))
    await r.read(INBOX, box(item('p', PLAN)))
    await r.ex.run(ask, { note: FEEDBACK }, r.client)
    await r.read(DETAIL, { actions: [next] })
    r.invalidation.resolve()
    await tick()
    expect([r.ex.settled(next), r.ex.settled(ask)?.mine]).toEqual([null, true])
  })

  test('a held plan offering all three choices stays counted everywhere; an approved one and a promise approval leave once', async () => {
    const chat = v2Key('inbox', 'session', 's')
    const promise = action({ kind: 'decide', endpoint: '/v2/decide', pins: { stream: 'w', question: 'e_123456789012', digest: 'd'.repeat(64), option: 'approve_promise' } })
    for (const [a, offers, waits] of [[PLAN[1], PLAN, 1], [PLAN[0], PLAN, 0], [promise, [promise], 0]] as const) {
      const r = rig()
      const asked = item('p', [...offers])
      await r.read(STATUS_KEY, { attention: { need_you_count: 1 } })
      await r.read(chat, box())
      await r.read(INBOX, box(asked))
      await r.ex.run(a as ActionV2, {}, r.client)
      const counted = () => [r.ex.pending([asked] as never).length, 1 - r.ex.countedInStatus(), 1 - r.ex.countedOutside(chat, []), r.ex.decided('p') ? 0 : 1]
      const all = [waits, waits, waits, waits]
      expect(counted()).toEqual(all)
      const slow = deferred<unknown>()
      const reading = r.log.track(INBOX, () => slow.promise).catch(() => undefined)
      r.invalidation.resolve()
      await tick()
      expect(counted()).toEqual(all)
      slow.reject(new Error('503'))
      await reading
      expect([r.phase(a as ActionV2), counted()]).toEqual([['unconfirmed', 'failed'], all])
    }
  })

  test('the served flags, not the option name or message, determine the count and notice', async () => {
    const a = { ...plan('another_choice'), still_waits: true as const }
    for (const [delivery, kind] of [['pending', 'warning'], ['refused', 'warning'], ['done', 'success'], [null, 'success']] as const) {
      env.notifications.length = 0
      const r = rig(() => ({ decision_id: 'e_123456789abc', delivery, message: 'Your answer was saved.' }))
      await r.read(INBOX, box(item('i', [a])))
      await r.ex.run(a, {}, r.client)
      expect([r.ex.countedInStatus(), r.ex.left('i', DETAIL), r.ex.settled(a)?.mine]).toEqual([0, null, true])
      expect(env.notifications).toEqual([{ kind, message: `${a.label} · Your answer was saved. (e_123456789abc)` }])
    }
  })

  test('a held plan waits; an approved plan or promise does not', async () => {
    const promise = action({ kind: 'decide', endpoint: '/v2/decide', pins: { stream: 'w', question: 'e_123456789012', digest: 'd'.repeat(64), option: 'approve_promise' } })
    for (const [a, waits] of [[promise, 0], [plan('hold_plan'), 1], [plan('approve_plan'), 0], [limit('decline'), 0]] as const) {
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
    expect([receiptOf('land_change', { ok: true }), receiptOf('land_change', { merged: true }), receiptOf('land_change', { queued: true, merged: false }), receiptOf('decide', { message: 'Build started' }),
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
    expect(decisionId(design('approve_design', 'a'))).toBe(decisionId(design('change_design', 'b')))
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
  const pairs = [['Harness', harness('approve_harness'), harness('revoke_harness')], ['Design', design('approve_design', 'approve'), design('change_design', 'revise')]] as const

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

  for (const result of ['saved', 'refused']) test(`decide ${result} after a switch never notifies or checks the other scope`, () => inScopes(async to => {
    const gate = deferred<unknown>()
    const sent: string[] = []
    const ctx = { rest: () => { sent.push(profile); return gate.promise } } as unknown as PluginContext
    const client = makeClient()
    const first = actionExecutorFor(ctx)
    const choice = design('one', 'One')
    const count = env.notifications.length
    const sending = first.run(choice, {}, client)
    to('two')
    expect(await first.run(design('other', 'Two'), {}, client)).toEqual({ ok: false, skipped: true })
    if (result === 'saved') gate.resolve({ decision_id: 'e_123456789abc' })
    else gate.reject({ status: 409, body: { detail: { code: 'conflict', message: 'Replaced.' } } })
    await sending
    expect([sent, client.invalidated, env.notifications.length]).toEqual([['one'], [], count])
    expect(actionExecutorFor(ctx).questionPress('e_aa1234567890')).toBeUndefined()
    to('one')
    expect(actionExecutorFor(ctx).questionPress('e_aa1234567890')?.recorded).toBe(result === 'saved' ? 'One' : null)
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

describe('the reads that supply an action', () => {
  test('are those of the queries last seen offering it, or all while none is; a start is heard before its answer', async () => {
    const r = rig()
    const land = action()
    const review = r.ex.reviewOf(land)
    const [older, slow] = [deferred<unknown>(), deferred<unknown>()]
    const unknown = r.log.track(DETAIL, () => older.promise)
    expect(review.supply().pending).toBe(true)
    await r.read(INBOX, box(item('i', [land])))
    const { started, pending } = review.supply()
    expect(pending).toBe(false)
    older.resolve({})
    await unknown
    const heard: unknown[] = []
    const stop = review.onStart(() => { heard.push(review.supply().started > started) })
    await r.read(DETAIL, {})
    const reading = r.log.track(INBOX, () => slow.promise)
    expect([heard, review.supply().pending]).toEqual([[false, true], true])
    slow.reject(new Error('503'))
    await reading.catch(() => undefined)
    stop()
    await r.read(INBOX, box())
    expect([review.supply().pending, heard.length]).toEqual([false, 2])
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
