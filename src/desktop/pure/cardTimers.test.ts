import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { TrailDecision } from '../types/domain'
import { completionDuration } from './sidebar'
import { cardDurationText, cardPrimaryBaseSeconds, cardPrimaryTimer, cardRowDurationView, cardTimerAnchorMs, isCardRunning, optimisticDurationSeconds, shouldTickCard, shouldTickCardRow, summaryCompletion, workstreamCompletion } from './cardTimers'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1203, numRuns: 150 } as const

const A = 1_800_000_000_000
const BAD = [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, -1, -0.001, '5', true, null, undefined, {}]
const BAD_ANCHOR = [...BAD, 0, -A]
const STATIC = ['done', 'ready', 'todo', 'blocked', 'review', 'triage', 'archived', 'Running', 'unknown', '', null, undefined]
const run = (o: Record<string, unknown> = {}) => ({ status: 'running', ...o })

describe('cardTimerAnchorMs', () => {
  test('a visible, healthy pane anchors on a positive finite dataUpdatedAt', () => {
    expect(cardTimerAnchorMs(true, false, A)).toBe(A)
    expect(cardTimerAnchorMs(true, false, 1)).toBe(1)
    expect(cardTimerAnchorMs(true, false, 0.5)).toBe(0.5)
  })
  test('hidden, erroring or a missing / invalid anchor pauses every timer', () => {
    expect(cardTimerAnchorMs(false, false, A)).toBeNull()
    expect(cardTimerAnchorMs(true, true, A)).toBeNull()
    expect(cardTimerAnchorMs(false, true, A)).toBeNull()
    for (const v of BAD_ANCHOR) expect(cardTimerAnchorMs(true, false, v)).toBeNull()
  })
})

describe('card running state and base duration', () => {
  test('only status "running" runs', () => {
    expect(isCardRunning({ status: 'running' })).toBe(true)
    for (const s of STATIC) expect(isCardRunning({ status: s as string })).toBe(false)
    expect(isCardRunning(null)).toBe(false)
    expect(isCardRunning(undefined)).toBe(false)
  })
  test('active ?? elapsed: a reported 0 stays 0; only null / undefined falls back', () => {
    expect(cardPrimaryBaseSeconds({ active_duration_seconds: 42, elapsed_seconds: 90 })).toBe(42)
    expect(cardPrimaryBaseSeconds({ active_duration_seconds: 0, elapsed_seconds: 90 })).toBe(0)
    expect(cardPrimaryBaseSeconds({ active_duration_seconds: null, elapsed_seconds: 90 })).toBe(90)
    expect(cardPrimaryBaseSeconds({ elapsed_seconds: 90 })).toBe(90)
    expect(cardPrimaryBaseSeconds({})).toBeNull()
    expect(cardPrimaryBaseSeconds(null)).toBeNull()
    expect(cardPrimaryBaseSeconds(undefined)).toBeNull()
  })
  test('NaN, negative and non-finite base durations fail closed', () => {
    for (const v of [Number.NaN, -1, Number.POSITIVE_INFINITY]) {
      expect(cardPrimaryBaseSeconds({ active_duration_seconds: v, elapsed_seconds: 90 })).toBeNull()
      expect(cardPrimaryBaseSeconds({ elapsed_seconds: v })).toBeNull()
    }
  })
  test('cardPrimaryTimer pairs the base with the running flag, null without a base', () => {
    expect(cardPrimaryTimer(run({ active_duration_seconds: 0 }))).toEqual({ baseSeconds: 0, running: true })
    expect(cardPrimaryTimer({ status: 'done', elapsed_seconds: 12 })).toEqual({ baseSeconds: 12, running: false })
    expect(cardPrimaryTimer(run({ active_duration_seconds: Number.NaN }))).toBeNull()
    expect(cardPrimaryTimer(run())).toBeNull()
    expect(cardPrimaryTimer(null)).toBeNull()
  })
})

describe('shouldTickCard / shouldTickCardRow', () => {
  test('ticks only when running with a valid base and anchor', () => {
    expect(shouldTickCard(true, 0, A)).toBe(true)
    expect(shouldTickCard(true, 5, 1)).toBe(true)
    expect(shouldTickCard(false, 5, A)).toBe(false)
    for (const v of BAD) expect(shouldTickCard(true, v, A)).toBe(false)
    for (const v of BAD_ANCHOR) expect(shouldTickCard(true, 5, v)).toBe(false)
  })
  test('a running row ticks when its Active or Wall duration does', () => {
    expect(shouldTickCardRow(run({ active_duration_seconds: 0 }), A)).toBe(true)
    expect(shouldTickCardRow(run({ elapsed_seconds: 7 }), A)).toBe(true)
    expect(shouldTickCardRow(run({ active_duration_seconds: Number.NaN, elapsed_seconds: 7 }), A)).toBe(true)
    expect(shouldTickCardRow(run({ active_duration_seconds: 3, elapsed_seconds: -1 }), A)).toBe(true)
  })
  test('a row never ticks when static, invalid or unanchored', () => {
    expect(shouldTickCardRow(run({ active_duration_seconds: Number.NaN, elapsed_seconds: null }), A)).toBe(false)
    expect(shouldTickCardRow(run(), A)).toBe(false)
    expect(shouldTickCardRow(run({ active_duration_seconds: 3 }), null)).toBe(false)
    expect(shouldTickCardRow(run({ active_duration_seconds: 3 }), 0)).toBe(false)
    for (const s of STATIC) expect(shouldTickCardRow({ status: s as string, active_duration_seconds: 3, elapsed_seconds: 4 }, A)).toBe(false)
    expect(shouldTickCardRow(null, A)).toBe(false)
    expect(shouldTickCardRow(undefined, A)).toBe(false)
  })
})

describe('optimisticDurationSeconds', () => {
  test('adds whole seconds since the anchor while running', () => {
    expect(optimisticDurationSeconds(10, true, A, A)).toBe(10)
    expect(optimisticDurationSeconds(10, true, A, A + 999)).toBe(10)
    expect(optimisticDurationSeconds(10, true, A, A + 1000)).toBe(11)
    expect(optimisticDurationSeconds(10, true, A, A + 1999)).toBe(11)
    expect(optimisticDurationSeconds(0, true, A, A + 65_000)).toBe(65)
    expect(optimisticDurationSeconds(1.5, true, A, A + 2000)).toBe(3.5)
  })
  test('never drifts backwards when the clock reads before the anchor', () => {
    expect(optimisticDurationSeconds(10, true, A, A - 1)).toBe(10)
    expect(optimisticDurationSeconds(10, true, A, A - 5000)).toBe(10)
  })
  test('static cards, a missing anchor or a bad clock freeze at the base', () => {
    expect(optimisticDurationSeconds(10, false, A, A + 5000)).toBe(10)
    for (const v of BAD_ANCHOR) expect(optimisticDurationSeconds(10, true, v, A + 5000)).toBe(10)
    for (const v of BAD) expect(optimisticDurationSeconds(10, true, A, v)).toBe(10)
  })
  test('an invalid base is null whatever the clock', () => {
    for (const v of BAD) {
      expect(optimisticDurationSeconds(v, true, A, A + 5000)).toBeNull()
      expect(optimisticDurationSeconds(v, false, A, A + 5000)).toBeNull()
    }
  })
  test('property: monotonic in nowMs, never below the base, +1 per elapsed second', () => {
    fc.assert(fc.property(
      fc.integer({ min: 0, max: 1_000_000 }), fc.integer({ min: 1, max: 4_000_000_000_000 }),
      fc.integer({ min: -100_000, max: 10_000_000 }), fc.integer({ min: 0, max: 10_000_000 }),
      (base, anchor, d1, step) => {
        const a = optimisticDurationSeconds(base, true, anchor, anchor + d1)
        const b = optimisticDurationSeconds(base, true, anchor, anchor + d1 + step)
        expect(a).not.toBeNull()
        expect(b! >= a! && a! >= base).toBe(true)
        expect(a).toBe(base + Math.max(0, Math.floor(d1 / 1000)))
        expect(optimisticDurationSeconds(base, false, anchor, anchor + d1)).toBe(base)
      }), FC)
  })
  test('property: arbitrary inputs never yield NaN, infinities or negatives', () => {
    const anyVal = fc.oneof(fc.double(), fc.integer(), fc.constant(null), fc.constant(undefined), fc.string())
    fc.assert(fc.property(anyVal, fc.boolean(), anyVal, anyVal, (base, running, anchor, now) => {
      const s = optimisticDurationSeconds(base, running, anchor, now)
      if (s !== null) expect(Number.isFinite(s) && s >= 0).toBe(true)
      const t = cardDurationText(base, running, anchor, now)
      expect(t === null || !/NaN|-|Infinity/.test(t)).toBe(true)
    }), FC)
  })
})

describe('cardDurationText / cardRowDurationView', () => {
  test('formats the optimistic duration, null when invalid', () => {
    expect(cardDurationText(59, true, A, A + 1000)).toBe('1m 0s')
    expect(cardDurationText(59, false, A, A + 1000)).toBe('59s')
    expect(cardDurationText(0, true, A, A + 3000)).toBe('3s')
    expect(cardDurationText(null, true, A, A + 3000)).toBeNull()
    expect(cardDurationText(-1, true, A, A + 3000)).toBeNull()
  })
  test('a running row ticks its text and both tooltip durations', () => {
    const c = run({ active_duration_seconds: 30, elapsed_seconds: 100 })
    expect(cardRowDurationView(c, A, A)).toEqual({ text: '30s', title: 'Active 30s · Wall 1m 40s' })
    expect(cardRowDurationView(c, A, A + 2500)).toEqual({ text: '32s', title: 'Active 32s · Wall 1m 42s' })
  })
  test('a static or unanchored row keeps its snapshot; missing parts read —', () => {
    const done = { status: 'done', active_duration_seconds: 30, elapsed_seconds: 100 }
    expect(cardRowDurationView(done, A, A + 9000)).toEqual({ text: '30s', title: 'Active 30s · Wall 1m 40s' })
    expect(cardRowDurationView(run({ active_duration_seconds: 30 }), null, A + 9000)).toEqual({ text: '30s', title: 'Active 30s · Wall —' })
    expect(cardRowDurationView(run({ elapsed_seconds: 5 }), A, A + 1000)).toEqual({ text: '6s', title: 'Active — · Wall 6s' })
    expect(cardRowDurationView(run({ active_duration_seconds: Number.NaN, elapsed_seconds: -3 }), A, A)).toEqual({ text: '—', title: 'Active — · Wall —' })
    expect(cardRowDurationView(null, A, A)).toEqual({ text: '—', title: 'Active — · Wall —' })
    expect(cardRowDurationView(undefined, A, A)).toEqual({ text: '—', title: 'Active — · Wall —' })
  })
  test('an unstarted todo / ready card never shows its wall-clock age as the row duration', () => {
    for (const status of ['todo', 'ready']) {
      expect(cardRowDurationView({ status, elapsed_seconds: 43 }, A, A + 5000)).toEqual({ text: '—', title: 'Active — · Wall 43s' })
      expect(cardRowDurationView({ status, active_duration_seconds: 7, elapsed_seconds: 43 }, A, A)).toEqual({ text: '7s', title: 'Active 7s · Wall 43s' })
    }
    expect(cardRowDurationView({ status: 'blocked', elapsed_seconds: 43 }, A, A)).toEqual({ text: '43s', title: 'Active — · Wall 43s' })
  })
})

// The spec's golden parity vector, shared with the Python `completion_durations` suite.
const GOLD_CARDS = [
  { created_at: 1796572669, completed_at: 1796572900, active_duration_seconds: 200 },
  { created_at: 1796573000, completed_at: 1796573700, active_duration_seconds: 900 },
  { created_at: 1796573710, completed_at: 1796573900, active_duration_seconds: null }
]
const land = (id: string, ts: unknown, o: Partial<TrailDecision> = {}): TrailDecision => ({ id, decision: 'land_change', result: 'merged', ts: ts as string, ...o })
const GOLD_ROWS = [
  land('t1', '2026-12-06T16:19:19.989415Z'),
  land('t2', '2026-12-06T17:20:00Z', { is_superseded: true }),
  land('t3', '2026-12-06T17:20:00Z', { result: 'blocked' })
]
// A row landing at 17:20 that would win if counted: wall 1796577600 - 1796572669 = 4931.
const LATE = '2026-12-06T17:20:00Z'

describe('workstreamCompletion', () => {
  test('golden vector: full rows, empty trail, unknown trail, null actives', () => {
    expect(workstreamCompletion(GOLD_CARDS, GOLD_ROWS)).toEqual({ wallSeconds: 1290, activeSeconds: 1100 })
    expect(workstreamCompletion(GOLD_CARDS, [])).toEqual({ wallSeconds: 1231, activeSeconds: 1100 })
    expect(workstreamCompletion(GOLD_CARDS, null)).toEqual({ wallSeconds: null, activeSeconds: 1100 })
    expect(workstreamCompletion(GOLD_CARDS.map(c => ({ ...c, active_duration_seconds: null })), GOLD_ROWS)).toEqual({ wallSeconds: 1290, activeSeconds: null })
  })
  test('merge_pr counts like land_change; superseded (flag or supersedes_id), non-merged and other decisions never do', () => {
    expect(workstreamCompletion(GOLD_CARDS, [land('m', LATE, { decision: 'merge_pr' })]).wallSeconds).toBe(4931)
    expect(workstreamCompletion(GOLD_CARDS, [land('a', LATE), land('b', '2026-12-06T16:00:00Z', { supersedes_id: 'a' })]).wallSeconds).toBe(1231)
    for (const o of [{ decision: 'publish_change' }, { decision: null }, { result: 'Merged' }, { result: null }, { is_superseded: true }]) {
      expect(workstreamCompletion(GOLD_CARDS, [land('x', LATE, o)]).wallSeconds).toBe(1231)
    }
    expect(workstreamCompletion(GOLD_CARDS, [land('x', LATE, { is_superseded: false })]).wallSeconds).toBe(4931)
    // An id-less row flagged superseded never counts, though no id can be vetoed.
    expect(workstreamCompletion(GOLD_CARDS, [land(null as never, LATE, { is_superseded: true })]).wallSeconds).toBe(1231)
  })
  test('trail ts needs an ISO string with an explicit Z or ±HH:MM offset, truncated to whole ms', () => {
    expect(workstreamCompletion(GOLD_CARDS, [land('x', '2026-12-06T18:20:00+01:00')]).wallSeconds).toBe(4931)
    expect(workstreamCompletion(GOLD_CARDS, [land('x', '2026-12-06T16:20:00-02:00')]).wallSeconds).toBe(8531)
    expect(workstreamCompletion(GOLD_CARDS, [land('x', '2026-12-06T17:20Z')]).wallSeconds).toBe(4931)
    expect(workstreamCompletion([{ created_at: 1796573959, completed_at: null }], [land('x', '2026-12-06T16:19:19.999999Z')]).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 1796573958, completed_at: null }], [land('x', '2026-12-06T16:19:19.999999Z')]).wallSeconds).toBe(1)
    for (const ts of ['2026-12-06T17:20:00', '2026-12-06 17:20:00Z', 'x2026-12-06T17:20:00Z', '+002026-12-06T17:20:00Z', '2026-12-06T17:20:00Zx', '2026-12-06T17:20:00+0100', 'Sun, 06 Dec 2026 17:20:00 +00:00', [LATE], 1796576400, null, true, '']) {
      expect(workstreamCompletion(GOLD_CARDS, [land('x', ts)]).wallSeconds).toBe(1231)
    }
  })
  test('trail ts must be a real calendar date and in-range time / offset (no Date.parse normalization)', () => {
    const wallSince = (startIso: string, ts: string) => workstreamCompletion([{ created_at: Date.parse(startIso) / 1000 }], [land('x', ts)]).wallSeconds
    expect(wallSince('2024-02-28T23:59:00Z', '2024-02-29T00:00:00Z')).toBe(60)
    expect(wallSince('2026-12-31T23:58:59Z', '2026-12-31T23:59:59Z')).toBe(60)
    expect(wallSince('2025-12-31T23:59:00Z', '2026-01-01T23:59:00+23:59')).toBe(60)
    expect(wallSince('2025-12-31T23:59:00Z', '2025-12-31T00:01:00-23:59')).toBe(60)
    for (const ts of ['2026-02-30T00:00:00Z', '2026-04-31T00:00:00Z', '2025-02-29T00:00:00Z', '2026-13-01T00:00:00Z', '2026-00-10T00:00:00Z', '2026-01-00T00:00:00Z',
      '2026-01-01T24:00:00Z', '2026-01-01T00:60:00Z', '2026-01-01T00:00:60Z', '2026-01-01T00:00:00+00:60', '2026-01-01T00:00:00+24:00', '2026-01-01T00:00:00-24:00', '2026-01-32T00:00:00Z', '2026-12-32T00:00:00Z']) {
      expect(workstreamCompletion([{ created_at: 1 }], [land('x', ts)]).wallSeconds).toBeNull()
    }
    // A short fraction pads to ms (.5 = 500ms): 1796573960.4s -> 16:19:21.5 is 1.1s.
    expect(workstreamCompletion([{ created_at: 1796573960.4 }], [land('x', '2026-12-06T16:19:21.5Z')]).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: Date.parse('2026-02-28T23:59:00Z') / 1000, completed_at: Date.parse('2026-02-28T23:59:00Z') / 1000 + 60 }], [land('x', '2026-02-30T00:00:00Z')]).wallSeconds).toBe(60)
  })
  test('card timestamps and actives: numbers only (never bool / string / NaN / inf), positive times, non-negative actives', () => {
    for (const bad of [true, '1796572000', Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, 0, -5, null, undefined]) {
      expect(workstreamCompletion([...GOLD_CARDS, { created_at: bad, completed_at: bad, active_duration_seconds: bad }] as never, []).wallSeconds).toBe(1231)
    }
    for (const bad of [true, '5', Number.NaN, Number.POSITIVE_INFINITY, -1, null]) {
      expect(workstreamCompletion([{ created_at: 1, active_duration_seconds: bad }] as never, []).activeSeconds).toBeNull()
    }
    expect(workstreamCompletion([{ created_at: 1, active_duration_seconds: 0 }, { active_duration_seconds: 1.6 }, { active_duration_seconds: 1.6 }], []).activeSeconds).toBe(3)
    expect(workstreamCompletion([{ active_duration_seconds: 0 }], []).activeSeconds).toBe(0)
  })
  test('no start or no end hides wall; an end before the start clamps to 0', () => {
    expect(workstreamCompletion([], GOLD_ROWS)).toEqual({ wallSeconds: null, activeSeconds: null })
    expect(workstreamCompletion([{ completed_at: 1796573900 }], GOLD_ROWS).wallSeconds).toBeNull()
    expect(workstreamCompletion([{ created_at: 1796572669 }], []).wallSeconds).toBeNull()
    expect(workstreamCompletion([{ created_at: 1796572669 }], [land('x', LATE, { result: 'blocked' })]).wallSeconds).toBeNull()
    expect(workstreamCompletion([{ created_at: 1796572669 }], GOLD_ROWS).wallSeconds).toBe(1290)
    expect(workstreamCompletion([{ created_at: 100, completed_at: 50 }], []).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 100.4, completed_at: 101.3 }, { created_at: 100.9 }], []).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 100.4, completed_at: 101.5 }], []).wallSeconds).toBe(1)
  })
  test('huge finite card times never overflow to NaN / Infinity (ms scaling would)', () => {
    expect(workstreamCompletion([{ created_at: 1e306, completed_at: 1e306 }], GOLD_ROWS).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 1, completed_at: 1e306 }], []).wallSeconds).toBe(Math.floor(1e306 - 1))
    expect(workstreamCompletion([{ created_at: 1, completed_at: Number.MAX_VALUE }], GOLD_ROWS).wallSeconds).toBe(Number.MAX_VALUE)
    // 1e306 + 1e292 prints as 1.00000000000001e+306, exactly 1e292 above 1e306.
    expect(workstreamCompletion([{ created_at: 1e306, completed_at: 1e306 + 1e292 }], []).wallSeconds).toBe(1e292)
    expect(workstreamCompletion([{ created_at: 1e306, completed_at: 5 }], GOLD_ROWS).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 1e306 }], GOLD_ROWS).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 1e306 }, { completed_at: -1 }], [land('x', '9999-12-31T23:59:59Z')]).wallSeconds).toBe(0)
  })
  test('wall is exact over the printed decimals (parity with Python `Fraction(str(x))`), never rounded by float scaling', () => {
    expect(workstreamCompletion([{ created_at: 0.4, completed_at: 1.4 }], []).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 0.3, completed_at: 1.2999 }], []).wallSeconds).toBe(0)
    expect(workstreamCompletion([...GOLD_CARDS].reverse(), []).wallSeconds).toBe(1231)
    // 1e14 * 1000 exceeds 2^53: float ms scaling rounds this exact 1s interval to 992ms.
    expect(workstreamCompletion([{ created_at: 100000000000000, completed_at: 100000000000001 }], []).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: Number.MAX_SAFE_INTEGER - 1, completed_at: Number.MAX_SAFE_INTEGER }], []).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 2 ** 53, completed_at: 2 ** 53 + 2 }], GOLD_ROWS).wallSeconds).toBe(2)
    expect(workstreamCompletion([{ created_at: 0.25, completed_at: 1.25 }], []).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 0.25, completed_at: 1.24 }], []).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 5e-324, completed_at: 1 }], []).wallSeconds).toBe(0)
    expect(workstreamCompletion([{ created_at: 5e-324, completed_at: 1 + 2 ** -52 }], []).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 1e-7, completed_at: 1e21 }], []).wallSeconds).toBe(1e21 - 1)
    expect(workstreamCompletion([{ created_at: 1.5e-7, completed_at: 2.5e21 }, { created_at: 2e21 }], []).wallSeconds).toBe(2.5e21)
  })
  test('a fractional card start against a whole-ms landing compares exactly', () => {
    const at100 = (ts: string, created_at = 100.5) => workstreamCompletion([{ created_at }], [land('x', `1970-01-01T00:${ts}Z`)]).wallSeconds
    expect(at100('01:41.499')).toBe(0)
    expect(at100('01:41.500')).toBe(1)
    expect(at100('01:40.499')).toBe(0)
    expect(at100('01:42.499')).toBe(1)
    expect(at100('01:42.500')).toBe(2)
    // 100.2 is the decimal 100.2 (not its binary double), so a landing at 101.200 is exactly 1s later.
    expect(at100('01:41.199', 100.2)).toBe(0)
    expect(at100('01:41.200', 100.2)).toBe(1)
    expect(at100('01:41.099', 100.1)).toBe(0)
    expect(at100('01:41.100', 100.1)).toBe(1)
    expect(at100('01:41.100', 100.125)).toBe(0)
    expect(at100('01:41.125', 100.125)).toBe(1)
    expect(workstreamCompletion([{ created_at: 100.5, completed_at: 101.4 }], [land('x', '1970-01-01T00:01:41.500Z')]).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 100.5, completed_at: 101.6 }], [land('x', '1970-01-01T00:01:41.400Z')]).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 1, completed_at: 2.5 }], [land('x', '1969-12-31T23:59:59Z')]).wallSeconds).toBe(1)
    expect(workstreamCompletion([{ created_at: 1 }], [land('x', '1969-12-31T23:59:59Z')]).wallSeconds).toBe(0)
  })
  test('the Done header of huge equal card times reads 0s, and of an overflowing active sum omits Active', () => {
    const done = { text: 'Done', tone: 'ok', running: false } as const
    expect(completionDuration(done, workstreamCompletion([{ created_at: 1e306, completed_at: 1e306 }], []))).toEqual({ text: '0s', title: 'Wall 0s' })
    const big = completionDuration(done, workstreamCompletion([{ created_at: 1, completed_at: 61, active_duration_seconds: 1e308 }, { active_duration_seconds: 1e308 }], []))
    expect(big).toEqual({ text: '1m 0s', title: 'Wall 1m 0s' })
    expect(JSON.stringify(completionDuration(done, workstreamCompletion([{ created_at: 1, completed_at: 1e306 }], [])))).not.toMatch(/NaN|Infinity/)
  })
  test('an overflowing active sum reads null, never Infinity', () => {
    // 15-digit chunks print exactly, so these actives sum to exactly the largest finite whole number.
    const digits = BigInt(Number.MAX_VALUE).toString()
    const chunks = digits.match(/.{1,15}/g) ?? []
    const maxParts = chunks.map((c, i) => ({ active_duration_seconds: Number(`${c}e${digits.length - 15 * i - c.length}`) }))
    expect(workstreamCompletion(maxParts, []).activeSeconds).toBe(Number.MAX_VALUE)
    expect(workstreamCompletion([...maxParts, { active_duration_seconds: 1 }], []).activeSeconds).toBeNull()
    expect(workstreamCompletion([{ active_duration_seconds: 1e308 }, { active_duration_seconds: 1e308 }], []).activeSeconds).toBeNull()
    expect(workstreamCompletion([{ active_duration_seconds: 1e308 }, { active_duration_seconds: 5 }], []).activeSeconds).toBe(1e308)
    expect(workstreamCompletion([{ active_duration_seconds: Number.MAX_VALUE }], []).activeSeconds).toBe(Number.MAX_VALUE)
  })
  test('the active sum is floored exactly (parity with Python `Fraction(str(x))`), not as a rounded float sum', () => {
    const active = (...xs: number[]) => workstreamCompletion(xs.map(a => ({ active_duration_seconds: a })), []).activeSeconds
    expect(active(0.7, 0.1, 0.2)).toBe(1)
    expect(active(0.3, 0.7)).toBe(1)
    expect(active(50.9, 0.1)).toBe(51)
    expect(active(0.1, 0.2, 0.7)).toBe(1)
    expect(active(0.3, 0.6999)).toBe(0)
    expect(active(1e21, 0.5)).toBe(1e21)
    expect(active(1 - 2 ** -53, 2 ** -54)).toBe(0)
    expect(active(0.25, 0.75)).toBe(1)
    expect(active(0.5, 2.5, 5e-324)).toBe(3)
    expect(active(2 ** 53, 1, 1)).toBe(2 ** 53 + 2)
  })
  test('the earliest start and latest end win regardless of order', () => {
    const rev = [...GOLD_CARDS].reverse()
    expect(workstreamCompletion(rev, [...GOLD_ROWS].reverse())).toEqual({ wallSeconds: 1290, activeSeconds: 1100 })
    expect(workstreamCompletion(GOLD_CARDS, [land('a', '2026-12-06T16:00:00Z'), land('b', '2026-12-06T16:19:19.989Z'), land('c', '2026-12-06T16:10:00Z')]).wallSeconds).toBe(1290)
  })
})

describe('summaryCompletion', () => {
  test('valid wire keys pass through; absent / invalid keys read null', () => {
    expect(summaryCompletion({ completion_wall_seconds: 1290, completion_active_seconds: 1100 })).toEqual({ wallSeconds: 1290, activeSeconds: 1100 })
    expect(summaryCompletion({ completion_wall_seconds: 0, completion_active_seconds: 0 })).toEqual({ wallSeconds: 0, activeSeconds: 0 })
    expect(summaryCompletion({})).toEqual({ wallSeconds: null, activeSeconds: null })
    for (const bad of [null, -1, Number.NaN, Number.POSITIVE_INFINITY, true, '1290']) {
      expect(summaryCompletion({ completion_wall_seconds: bad, completion_active_seconds: bad } as never)).toEqual({ wallSeconds: null, activeSeconds: null })
    }
  })
})
