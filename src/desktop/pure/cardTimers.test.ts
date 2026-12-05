import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { cardDurationText, cardPrimaryBaseSeconds, cardPrimaryTimer, cardRowDurationView, cardTimerAnchorMs, isCardRunning, optimisticDurationSeconds, shouldTickCard, shouldTickCardRow } from './cardTimers'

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
