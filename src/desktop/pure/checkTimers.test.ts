import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { NO_LIVE_DETAIL, SLOW_CAP_S, SLOW_DEFAULT_S, checkTimer, durationOrNull, elapsedSeconds, hasLiveChecks, isSlowCheck, isoOrNull, liveDetailActive, nextLiveDetail, slowThresholdS, timeoutOrNull, workstreamMechanicalVerifications } from './checkTimers'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1120, numRuns: 100 } as const

const S0 = '2027-01-01T00:00:00Z'
const T = Date.parse(S0)
const BAD = [Number.NaN, Number.POSITIVE_INFINITY, Number.NEGATIVE_INFINITY, -0.001, '5', true, null, undefined, {}, [3]]

describe('wire value guards', () => {
  test('durationOrNull keeps finite non-negative numbers only', () => {
    expect([durationOrNull(0), durationOrNull(1.25), durationOrNull(3600)]).toEqual([0, 1.25, 3600])
    for (const v of BAD) expect(durationOrNull(v)).toBeNull()
  })
  test('timeoutOrNull keeps positive integers only', () => {
    expect([timeoutOrNull(1), timeoutOrNull(900)]).toEqual([1, 900])
    for (const v of [...BAD, 0, -5, 1.5]) expect(timeoutOrNull(v)).toBeNull()
  })
  test('isoOrNull keeps parseable ISO date-times only', () => {
    expect(isoOrNull(S0)).toBe(S0)
    expect(isoOrNull('2027-01-01T00:00:00.123456+00:00')).toBe('2027-01-01T00:00:00.123456+00:00')
    for (const v of [...BAD, '', '5', '2027-01-01', 'garbage', ' 2027-01-01T00:00:00Z', '2027-13-45T99:99:00Z']) expect(isoOrNull(v)).toBeNull()
  })
})

describe('elapsedSeconds', () => {
  test('running ticks from startedAt, clamped at 0', () => {
    expect(elapsedSeconds(S0, null, true, T + 2500)).toBe(2.5)
    expect(elapsedSeconds(S0, 99, true, T + 1000)).toBe(1)
    expect(elapsedSeconds(S0, null, true, T - 5000)).toBe(0)
    expect(elapsedSeconds(S0, null, true, T)).toBe(0)
  })
  test('running without a valid start or clock is null', () => {
    expect(elapsedSeconds(null, 5, true, T)).toBeNull()
    expect(elapsedSeconds('garbage', 5, true, T)).toBeNull()
    expect(elapsedSeconds(S0, 5, true, Number.NaN)).toBeNull()
    expect(elapsedSeconds(S0, 5, true, Number.POSITIVE_INFINITY)).toBeNull()
  })
  test('finished reads the final duration, never the clock', () => {
    expect(elapsedSeconds(S0, 12.5, false, T + 999_000)).toBe(12.5)
    expect(elapsedSeconds(null, 0, false, T)).toBe(0)
    for (const v of BAD) expect(elapsedSeconds(S0, v, false, T + 1000)).toBeNull()
  })
  test('property: running elapsed is finite, >= 0 and monotone in nowMs', () => {
    fc.assert(fc.property(fc.integer({ min: -1e9, max: 1e9 }), fc.integer({ min: 0, max: 1e9 }), (a, d) => {
      const x = elapsedSeconds(S0, null, true, T + a)
      const y = elapsedSeconds(S0, null, true, T + a + d)
      expect(x !== null && y !== null && x >= 0 && y >= x).toBe(true)
    }), FC)
  })
})

describe('slow-running threshold', () => {
  test('pinned constants and threshold', () => {
    expect([SLOW_DEFAULT_S, SLOW_CAP_S]).toEqual([60, 120])
    expect(slowThresholdS(60)).toBe(30)
    expect(slowThresholdS(240)).toBe(120)
    expect(slowThresholdS(1000)).toBe(120)
    expect(slowThresholdS(1)).toBe(0.5)
    for (const v of [0, -10, ...BAD]) expect(slowThresholdS(v)).toBe(60)
  })
  test('isSlowCheck: only a running check at or past its threshold', () => {
    expect(isSlowCheck(true, 60, null)).toBe(true)
    expect(isSlowCheck(true, 59.9, null)).toBe(false)
    expect(isSlowCheck(true, 30, 60)).toBe(true)
    expect(isSlowCheck(true, 29.9, 60)).toBe(false)
    expect(isSlowCheck(true, 120, 900)).toBe(true)
    expect(isSlowCheck(true, 119, 900)).toBe(false)
    expect(isSlowCheck(false, 9999, 60)).toBe(false)
    for (const v of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY, '100']) expect(isSlowCheck(true, v, 60)).toBe(false)
  })
  test('property: threshold in (0, 120] (or 60), monotone in timeout; slow implies running', () => {
    fc.assert(fc.property(fc.double({ min: 0.001, max: 1e6, noNaN: true }), fc.double({ min: 0, max: 1e6, noNaN: true }), fc.boolean(), fc.double({ min: 0, max: 1e4, noNaN: true }), (t, d, running, e) => {
      const a = slowThresholdS(t)
      expect(a > 0 && a <= SLOW_CAP_S).toBe(true)
      expect(slowThresholdS(t + d)).toBeGreaterThanOrEqual(a)
      if (isSlowCheck(running, e, t)) expect(running && e >= a).toBe(true)
      if (running && e >= a) expect(isSlowCheck(running, e, t)).toBe(true)
    }), FC)
  })
})

describe('hasLiveChecks', () => {
  const ws = (gates: unknown) => ({ t: { mechanical_verifications: gates } })
  test('true only for a live running gate', () => {
    expect(hasLiveChecks(ws([{ live: true, status: 'running' }]))).toBe(true)
    expect(hasLiveChecks({ a: { mechanical_verifications: [] }, b: { mechanical_verifications: [{ live: false }, { live: true, status: 'running' }] } })).toBe(true)
    for (const g of [{ live: true, status: 'pass' }, { live: 'true', status: 'running' }, { status: 'running' }, null, 'x', [{ live: true, status: 'running' }]]) expect(hasLiveChecks(ws([g]))).toBe(false)
    for (const w of [null, undefined, [], 'x', 5, { t: null }, { t: { mechanical_verifications: 'x' } }, ws({ live: true, status: 'running' })]) expect(hasLiveChecks(w)).toBe(false)
  })
  test('a stale live gate of an already-merged PR never keeps the ticker running', () => {
    const LIVE = { live: true, status: 'running', pr_number: 7, repo_slug: 'acme-api' }
    const merged = (m: unknown, g: unknown = LIVE) => hasLiveChecks({ t: { merged_prs: m, mechanical_verifications: [g] } })
    for (const m of [[7], [{ number: 7 }], [{ number: 7, repo: 'acme/api' }], [{ number: 7, repo: 'Acme-API' }], [8, 7]]) expect(merged(m)).toBe(false)
    for (const m of [[], [8], ['7'], [{ number: 8 }], [{ number: '7' }], [{ number: 7, repo: 'acme/web' }], 'x', null, [null]]) expect(merged(m)).toBe(true)
    // the merge only silences its own gate: a sibling's live run (or a branch gate) still ticks
    expect(hasLiveChecks({ t: { merged_prs: [7], mechanical_verifications: [LIVE, { ...LIVE, pr_number: 8 }] } })).toBe(true)
    expect(merged([7], { live: true, status: 'running', branch: 'feat' })).toBe(true)
    expect(merged([7], { live: true, status: 'running', pr_number: 7, repo: 'acme/api' })).toBe(false)
    expect(merged([{ number: 7, repo: 'acme/api' }], { live: true, status: 'running', pr_number: 7, repo: 'acme/web', repo_slug: 'acme-api' })).toBe(false)
  })
})

describe('checkTimer', () => {
  const t = (startedAt: string | null, durationS: number | null) => ({ startedAt, durationS })
  test('queued / skipped never time; running ticks; finished shows its final duration', () => {
    expect(checkTimer(t(S0, 5), 'queued', T + 9e6)).toEqual({ text: null, slow: false })
    expect(checkTimer(t(S0, 5), 'skipped', T + 9e6)).toEqual({ text: null, slow: false })
    expect(checkTimer(t(S0, null), 'running', T + 138_000)).toEqual({ text: '2m 18s', slow: true })
    expect(checkTimer(t(S0, null), 'running', T + 59_000)).toEqual({ text: '59s', slow: false })
    expect(checkTimer(t(S0, null), 'running', T + 31_000, 60)).toEqual({ text: '31s', slow: true })
    expect(checkTimer(t(S0, null), 'running', T - 5000)).toEqual({ text: '0s', slow: false })
    expect(checkTimer(t(null, null), 'running', T)).toEqual({ text: null, slow: false })
    expect(checkTimer(t(null, 600), 'pass', T)).toEqual({ text: '10m 0s', slow: false })
    expect(checkTimer(t(S0, 600), 'fail', T + 9e6, 1)).toEqual({ text: '10m 0s', slow: false })
    expect(checkTimer(t(null, null), 'pass', T)).toEqual({ text: null, slow: false })
    expect(checkTimer(t(null, null), 'pending', T)).toEqual({ text: null, slow: false })
  })
})

describe('workstreamMechanicalVerifications', () => {
  const G = [{ live: true, status: 'running' }]
  test('reads mechanical_verifications, else the historical deterministic_gates (presence-checked)', () => {
    expect(workstreamMechanicalVerifications({ mechanical_verifications: G, deterministic_gates: [] })).toBe(G)
    expect(workstreamMechanicalVerifications({ deterministic_gates: G })).toBe(G)
    expect(workstreamMechanicalVerifications({ mechanical_verifications: null, deterministic_gates: G })).toBeNull()
    expect(workstreamMechanicalVerifications(Object.create({ deterministic_gates: G }))).toBeUndefined()
    for (const m of [null, undefined, 'x', 5, {}]) expect(workstreamMechanicalVerifications(m)).toBeUndefined()
  })
  test('hasLiveChecks sees live runs on historical workstream payloads only when the canonical key is absent', () => {
    expect(hasLiveChecks({ t: { deterministic_gates: G } })).toBe(true)
    expect(hasLiveChecks({ t: { mechanical_verifications: [], deterministic_gates: G } })).toBe(false)
  })
})

describe('expanded workstream live detail', () => {
  test('workstreams add and withdraw their contribution within one session', () => {
    const a = nextLiveDetail(NO_LIVE_DETAIL, 's1', 'acme', true)
    expect([a.session, [...a.expanded]]).toEqual(['s1', ['acme']])
    expect(liveDetailActive(a, 's1')).toBe(true)
    const b = nextLiveDetail(a, 's1', 'beta', true)
    expect([...b.expanded].sort()).toEqual(['acme', 'beta'])
    const c = nextLiveDetail(b, 's1', 'acme', false)
    expect([c.session, [...c.expanded]]).toEqual(['s1', ['beta']])
    expect(b.expanded.has('acme')).toBe(true)
    const d = nextLiveDetail(c, 's1', 'beta', false)
    expect(d.expanded.size).toBe(0)
    expect(liveDetailActive(d, 's1')).toBe(false)
  })
  test('an unchanged contribution keeps the same state object', () => {
    const a = nextLiveDetail(NO_LIVE_DETAIL, 's1', 'acme', true)
    expect(nextLiveDetail(a, 's1', 'acme', true)).toBe(a)
    expect(nextLiveDetail(a, 's1', 'other', false)).toBe(a)
  })
  test('another session replaces the set; a stale session cannot withdraw or count', () => {
    const a = nextLiveDetail(nextLiveDetail(NO_LIVE_DETAIL, 's1', 'acme', true), 's1', 'beta', true)
    expect(liveDetailActive(a, 's2')).toBe(false)
    expect(nextLiveDetail(a, 's2', 'acme', false)).toBe(a)
    const b = nextLiveDetail(a, 's2', 'gamma', true)
    expect([b.session, [...b.expanded]]).toEqual(['s2', ['gamma']])
    expect(nextLiveDetail(b, 's1', 'gamma', false)).toBe(b)
    expect(liveDetailActive(b, 's2')).toBe(true)
    expect(liveDetailActive(b, 's1')).toBe(false)
  })
  test('no session is live before any report', () => {
    expect(liveDetailActive(NO_LIVE_DETAIL, null)).toBe(false)
    expect(liveDetailActive(NO_LIVE_DETAIL, 's1')).toBe(false)
  })
})
