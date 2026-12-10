import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import {
  DEFAULT_AUX_MODEL_ROUTE, SPARK, canonicalParam, dayKeyOfMs, fmtAgo, fmtDur, fmtPct, fmtTrailClock, groupBy, plural, safeHttpsUrl,
  shortSha, sparkPath, sparkPoints, trailMs,
} from './formatters'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1105, numRuns: 100 } as const

describe('routes and links', () => {
  test('default aux model route', () => {
    expect(DEFAULT_AUX_MODEL_ROUTE).toBe('/settings?tab=config:model&aux=factonio_define')
  })
  test('safeHttpsUrl keeps only clean https URLs, normalized', () => {
    expect(safeHttpsUrl('https://github.com/o/r/pull/1')).toBe('https://github.com/o/r/pull/1')
    expect(safeHttpsUrl('HTTPS://GitHub.com/o/r')).toBe('https://github.com/o/r')
    expect(safeHttpsUrl('https://h.test/a b')).toBeNull()
    expect(safeHttpsUrl({ toString: () => 'https://h.test/x' })).toBeNull()
    expect(safeHttpsUrl('https://[')).toBeNull()
    expect(safeHttpsUrl('https://:pw@h.test/x')).toBeNull()
    for (const bad of ['http://github.com/x', 'javascript:alert(1)', 'https://', 'https://user:pw@h.test/x', 'https://user@h.test/x', ' https://h.test/x', '', null, 7, {}]) {
      expect(safeHttpsUrl(bad)).toBeNull()
    }
  })
  test('property: any accepted URL is an https href with a host and no userinfo', () => {
    fc.assert(fc.property(fc.webUrl({ validSchemes: ['https', 'http'], withQueryParameters: true, withFragments: true }), raw => {
      const out = safeHttpsUrl(raw)
      if (out === null) return true
      const u = new URL(out)
      return raw.toLowerCase().startsWith('https://') && u.protocol === 'https:' && u.hostname !== '' && u.username === '' && u.password === ''
    }), FC)
  })
})

describe('durations and numbers', () => {
  test('fmtDur', () => {
    expect(fmtDur(null)).toBe('—')
    expect(fmtDur(undefined)).toBe('—')
    expect(fmtDur(Number.NaN)).toBe('—')
    expect(fmtDur(0)).toBe('0s')
    expect(fmtDur(59.4)).toBe('59s')
    expect(fmtDur(59.5)).toBe('1m 0s')
    expect(fmtDur(60)).toBe('1m 0s')
    expect(fmtDur(61)).toBe('1m 1s')
    expect(fmtDur(3599)).toBe('59m 59s')
    expect(fmtDur(3600)).toBe('1h 0m')
    expect(fmtDur(3661)).toBe('1h 1m')
    expect(fmtDur(7325)).toBe('2h 2m')
    expect(fmtDur(-5)).toBe('-5s')
  })

  test('fmtPct', () => {
    expect(fmtPct(null)).toBe('—')
    expect(fmtPct(undefined)).toBe('—')
    expect(fmtPct(Number.NaN)).toBe('—')
    expect(fmtPct(0)).toBe('0%')
    expect(fmtPct(0.125)).toBe('13%')
    expect(fmtPct(1)).toBe('100%')
  })

  test('plural', () => {
    expect(plural(1, 'card', 'cards')).toBe('1 card')
    expect(plural(0, 'card', 'cards')).toBe('0 cards')
    expect(plural(2, 'card', 'cards')).toBe('2 cards')
  })

  test('shortSha', () => {
    expect(shortSha('0123456789abcdef')).toBe('0123456789ab')
    expect(shortSha('abc')).toBe('abc')
    expect(shortSha(null)).toBe('')
    expect(shortSha(0)).toBe('')
  })

  test('property: fmtDur sub-minute is plain seconds, otherwise m/h form', () => {
    fc.assert(fc.property(fc.integer({ min: 0, max: 200_000 }), s => {
      const out = fmtDur(s)
      if (s < 60) expect(out).toBe(`${s}s`)
      else if (s < 3600) expect(out).toBe(`${Math.floor(s / 60)}m ${s % 60}s`)
      else expect(out).toBe(`${Math.floor(s / 3600)}h ${Math.floor(s / 60) % 60}m`)
    }), FC)
  })
})

describe('timestamps', () => {
  test('trailMs', () => {
    expect(trailMs('2026-01-02T03:04:05.123456Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05.123Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05Z')).toBe(Date.UTC(2026, 0, 2, 3, 4, 5))
    expect(trailMs('2026-01-02T03:04:05.123456+05:00')).toBe(Date.UTC(2026, 0, 1, 22, 4, 5, 123))
    expect(trailMs('2026-01-02T03:04:05.123+05:00')).toBe(Date.UTC(2026, 0, 1, 22, 4, 5, 123))
    expect(trailMs('garbage')).toBeNull()
    expect(trailMs('')).toBeNull()
    expect(trailMs(null)).toBeNull()
    expect(trailMs(undefined)).toBeNull()
  })
  test('fmtTrailClock matches local formatting', () => {
    const ts = '2026-03-04T05:06:07.999999Z'
    const d = new Date(Date.UTC(2026, 2, 4, 5, 6, 7, 999))
    expect(fmtTrailClock(ts)).toBe(d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false }))
    expect(fmtTrailClock('nope')).toBe('—')
  })
  test('fmtAgo with explicit now', () => {
    const base = Date.UTC(2026, 0, 1)
    const ts = new Date(base).toISOString()
    const at = (min: number) => fmtAgo(ts, base + min * 60000)
    expect(fmtAgo('bad', base)).toBe('')
    expect(fmtAgo(null, base)).toBe('')
    expect(at(0)).toBe('just now')
    expect(at(0.49)).toBe('just now')
    expect(at(-5)).toBe('just now')
    expect(at(0.5)).toBe('1m ago')
    expect(at(1)).toBe('1m ago')
    expect(at(59)).toBe('59m ago')
    expect(at(60)).toBe('1h 0m ago')
    expect(at(125)).toBe('2h 5m ago')
    expect(at(1439)).toBe('23h 59m ago')
    expect(at(1440)).toBe('1d ago')
    expect(at(1440 * 3 + 100)).toBe('3d ago')
  })
  test('fmtAgo defaults now to the current time', () => {
    expect(fmtAgo(new Date(Date.now() - 5 * 60000).toISOString())).toBe('5m ago')
    expect(fmtAgo(new Date(Date.now()).toISOString())).toBe('just now')
  })
  test('dayKeyOfMs uses local calendar with zero padding', () => {
    expect(dayKeyOfMs(new Date(2026, 0, 5, 12).getTime())).toBe('2026-01-05')
    expect(dayKeyOfMs(new Date(2025, 11, 31, 23, 59).getTime())).toBe('2025-12-31')
    expect(dayKeyOfMs(new Date(2026, 9, 10, 0, 0).getTime())).toBe('2026-10-10')
  })
})

describe('sparkline', () => {
  test('geometry constants', () => {
    expect(SPARK).toEqual({ W: 240, H: 56, PX: 4, PT: 6, PB: 6 })
    expect(sparkPoints([7], 0, 10)[0]?.[0]).toBe(120)
    expect(sparkPoints([1, 1, 1, 1, 1], 0, 1).map(p => p?.[0])).toEqual([4, 62, 120, 178, 236])
  })
  test('sparkPoints', () => {
    expect(sparkPoints([], 0, 1)).toEqual([])
    expect(sparkPoints([0.5], 0, 1)).toEqual([[120, 28]])
    expect(sparkPoints([0, null, 1], 0, 1)).toEqual([[4, 50], null, [236, 6]])
    expect(sparkPoints([2, 'x', Number.NaN], 2, 2)).toEqual([[4, 50], null, null])
    expect(sparkPoints([1, 3], 1, 4)).toEqual([[4, 50], [236, 20.7]])
    expect(sparkPoints([0.25, 0.75], 0, 1)).toEqual([[4, 39], [236, 17]])
  })
  test('sparkPath', () => {
    expect(sparkPath([])).toBe('')
    expect(sparkPath([null, undefined])).toBe('')
    expect(sparkPath([[1, 2]])).toBe('M1,2')
    expect(sparkPath([[1, 2], [3, 4], [5, 6]])).toBe('M1,2 L3,4 L5,6')
    expect(sparkPath([[1, 2], null, [3, 4], [5, 6]])).toBe('M1,2 M3,4 L5,6')
    expect(sparkPath([null, [1, 2], undefined, [3, 4]])).toBe('M1,2 M3,4')
  })
  test('property: points stay inside the viewport for values within [lo, hi]', () => {
    fc.assert(fc.property(fc.array(fc.option(fc.double({ min: 0, max: 1, noNaN: true }), { nil: null }), { maxLength: 10 }), vals => {
      const pts = sparkPoints(vals, 0, 1)
      expect(pts.length).toBe(vals.length)
      pts.forEach((p, i) => {
        expect(p === null).toBe(vals[i] === null)
        if (p) {
          expect(p[0] >= SPARK.PX && p[0] <= SPARK.W - SPARK.PX).toBe(true)
          expect(p[1] >= SPARK.PT && p[1] <= SPARK.H - SPARK.PB).toBe(true)
        }
      })
      const segs = sparkPath(pts).split(' ').filter(Boolean)
      expect(segs.length).toBe(pts.filter(Boolean).length)
    }), FC)
  })
})

describe('grouping', () => {
  test('groupBy keeps first-seen key order and item order', () => {
    const g = groupBy(['apple', 'bob', 'avocado', 'cat', 'banana'], s => s[0])
    expect([...g.entries()]).toEqual([['a', ['apple', 'avocado']], ['b', ['bob', 'banana']], ['c', ['cat']]])
    expect(groupBy([], x => x).size).toBe(0)
    expect([...groupBy([1, 2, 3], () => 0).entries()]).toEqual([[0, [1, 2, 3]]])
  })
  test('property: groupBy partitions the input', () => {
    fc.assert(fc.property(fc.array(fc.integer({ min: 0, max: 20 }), { maxLength: 15 }), xs => {
      const g = groupBy(xs, x => x % 3)
      expect([...g.values()].flat().sort((a, b) => a - b)).toEqual([...xs].sort((a, b) => a - b))
      for (const [k, v] of g) for (const x of v) expect(x % 3).toBe(k)
    }), FC)
  })
})

describe('canonicalParam (?workstream= deep links, historical ?tenant= read-only)', () => {
  const p = (q: string) => canonicalParam(new URLSearchParams(q), 'workstream', 'tenant')
  test('canonical first, the legacy key only when the canonical one is absent', () => {
    expect(p('workstream=ws-a')).toBe('ws-a')
    expect(p('tenant=ws-old')).toBe('ws-old')
    expect(p('workstream=ws-a&tenant=ws-old')).toBe('ws-a')
    expect(p('tenant=ws-old&workstream=ws-a')).toBe('ws-a')
  })
  test('a present blank canonical key fails closed; nothing present is null', () => {
    expect(p('workstream=&tenant=ws-old')).toBeNull()
    expect(p('tab=decisions')).toBeNull()
    expect(p('tenant=')).toBeNull()
  })
})
