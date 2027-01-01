// The confirmation of a review of finished Workstreams (`api/workDone.ts`): what is read, what is sent and how often, and what
// an answer, a refusal or none at all says. The page that shows it: `tests/test_work_done_page.py`, in Chromium.
import { describe, expect, test } from 'bun:test'
import './harness'
import type { PluginContext } from '@hermes/plugin-sdk'
import type { DoneReview } from '../api/workDone'
import { env } from './harness'

const { DoneRuns, OLDER_BACKEND, readDoneReview } = await import('../api/workDone')
const { countsOf } = await import('../views/work/DoneReview')

type Rest = PluginContext['rest']
const entry = (workstream: string) => ({ workstream, title: `Work ${workstream}`, repo: 'synthetic/orchard', pin: `p-${workstream}` })
const ENTRIES = [entry('a'), entry('b'), entry('c')]
const SERVED = { entries: ENTRIES, count: 3, review: 'orchard:n:m', disabled_reason: null }
const REVIEW: DoneReview = { entries: ENTRIES, review: 'orchard:n:m', held: null }
const result = (workstream: string, outcome: string, reason: string | null = null) => ({ workstream, title: `Work ${workstream}`, outcome, reason, decision_id: reason === null ? 'd_1' : null })
const ANSWER = { complete: false, results: [result('a', 'done'), result('b', 'changed', 'It is paused.'), result('c', 'already_done')] }
const ctxOf = (answer: () => unknown) => {
  const calls: unknown[][] = []
  return { calls, ctx: { rest: ((path: string, opts?: unknown) => { calls.push([path, opts]); return Promise.resolve().then(answer) }) as Rest } }
}
const http = (status: number, message = 'Said by the server.') => () => { throw Object.assign(new Error('x'), { status, body: { detail: { code: 'x', message } } }) }

describe('reading a review', () => {
  test('it is asked for under the filter, and offered only when the server binds a list that is not empty', async () => {
    const { ctx, calls } = ctxOf(() => SERVED)
    expect(await readDoneReview(ctx, 'orchard')).toEqual({ phase: 'ready', review: REVIEW })
    expect(await readDoneReview(ctx, null)).toEqual({ phase: 'ready', review: REVIEW })
    expect(calls.map(c => c[0])).toEqual(['/v2/work/done-review?repo=orchard', '/v2/work/done-review'])
    for (const [change, held] of [[{ review: null, disabled_reason: 'Owner only.' }, 'Owner only.'], [{ review: null }, 'Nothing can be confirmed right now.'], [{ review: '' }, 'Nothing can be confirmed right now.'],
      [{ entries: [], count: 0 }, 'Nothing can be confirmed right now.']] as const) {
      expect(await readDoneReview(ctxOf(() => ({ ...SERVED, ...change })).ctx, null)).toMatchObject({ phase: 'ready', review: { review: null, held } })
    }
  })

  test('a list that is not whole, a failure and an older server are never a review', async () => {
    for (const bad of [null, 'text', { ...SERVED, count: 2 }, { ...SERVED, entries: {} }, { ...SERVED, entries: [...ENTRIES.slice(1), { workstream: 'a', title: '', pin: 'p' }] }, { ...SERVED, entries: [null, null, null] }]) {
      expect(await readDoneReview(ctxOf(() => bad).ctx, null)).toEqual({ phase: 'failed', message: 'Factonio sent an answer this page cannot read.' })
    }
    expect(await readDoneReview(ctxOf(http(503)).ctx, null)).toEqual({ phase: 'failed', message: 'Said by the server.' })
    for (const status of [404, 405]) expect(await readDoneReview(ctxOf(http(status)).ctx, null)).toEqual({ phase: 'failed', message: OLDER_BACKEND })
  })
})

describe('confirming it', () => {
  test('exactly what was served is sent, once, however often it is pressed; the answer stays until it is dismissed', async () => {
    const { ctx, calls } = ctxOf(() => ANSWER)
    const runs = new DoneRuns()
    env.notifications.length = 0
    const sent = [runs.confirm(ctx, REVIEW, null), runs.confirm(ctx, REVIEW, null)]
    expect(runs.last?.state).toEqual({ phase: 'sending' })
    runs.dismiss()
    expect(runs.isSending).toBe(true)
    await Promise.all(sent)
    await runs.confirm(ctx, REVIEW, null)
    expect(calls).toEqual([['/v2/work/done', { method: 'POST', body: { review: 'orchard:n:m', entries: ENTRIES, confirmed: true } }]])
    expect(runs.last).toEqual({ entries: ENTRIES, state: { phase: 'answered', results: ANSWER.results } } as never)
    expect(env.notifications).toEqual([]) // no notice calls a mixed result done
    runs.dismiss()
    expect(runs.last).toBeNull()
    await runs.confirm(ctx, REVIEW, null)
    expect(calls.length).toBe(1)
  })

  test('a review that cannot be confirmed is not sent', async () => {
    const { ctx, calls } = ctxOf(() => ANSWER)
    const runs = new DoneRuns()
    await runs.confirm(ctx, { ...REVIEW, review: null, held: 'Owner only.' }, null)
    expect([calls, runs.last]).toEqual([[], null])
  })

  test('only what the route refuses before it writes is a refusal; anything else is unknown, and neither is sent again', async () => {
    const cases: [() => unknown, unknown][] = [
      ...[401, 403, 404, 405, 409, 422].map((s): [() => unknown, unknown] => [http(s), { phase: 'refused', message: 'Said by the server.' }]),
      ...[400, 408, 429, 500, 502, 503, 504].map((s): [() => unknown, unknown] => [http(s), { phase: 'unknown' }]),
      [() => { throw new TypeError('Failed to fetch') }, { phase: 'unknown' }],
      ...[null, {}, { results: [] }, { results: ANSWER.results.slice(1) }, { results: [...ANSWER.results].reverse() }, { results: ANSWER.results.map(r => ({ ...r, outcome: null })) }].map((d): [() => unknown, unknown] => [() => d, { phase: 'unknown' }]),
    ]
    for (const [answer, state] of cases) {
      const { ctx, calls } = ctxOf(answer)
      const runs = new DoneRuns()
      const review = { ...REVIEW }
      const reads: unknown[] = []
      const client = { invalidateQueries: (o: unknown) => { reads.push(o); return Promise.resolve() } }
      await runs.confirm(ctx, review, client)
      await runs.confirm(ctx, review, client)
      expect([runs.last?.state, calls.length, reads.length] as unknown[]).toEqual([state, 1, 1])
    }
  })
})

test('the receipt counts each outcome present; one this page does not know is not confirmed', () => {
  const said = (...outcomes: string[]) => countsOf(outcomes.map((o, i) => result(String(i), o) as never)).replaceAll('\u00a0', ' ')
  expect(said('done', 'done', 'changed', 'refused', 'changed')).toBe('2 marked Done · 3 left open')
  expect(said('not_found', 'already_done', 'unreadable', 'later', 'toString')).toBe('1 already Done · 1 not found · 3 not confirmed')
  expect(said('done')).toBe('1 marked Done')
})
