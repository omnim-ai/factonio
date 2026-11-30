import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card } from '../types/domain'
import { latestCard, posInt } from './cards'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1100, numRuns: 100 } as const

describe('posInt', () => {
  test('accepts exactly the positive integers', () => {
    for (const n of [1, 2, 41, Number.MAX_SAFE_INTEGER]) expect(posInt(n)).toBe(true)
    for (const n of [0, -0, -1, 1.5, Number.NaN, Number.POSITIVE_INFINITY, '1', null, undefined, true, [1]]) expect(posInt(n)).toBe(false)
  })
  test('property: agrees with the integer > 0 definition', () => {
    fc.assert(fc.property(fc.anything(), v => posInt(v) === (typeof v === 'number' && Number.isInteger(v) && v > 0)), FC)
  })
})

describe('latestCard', () => {
  const card = (id: string, created_at?: number): Card => ({ id, ...(created_at === undefined ? {} : { created_at }) }) as Card
  test('empty list has no latest card', () => {
    expect(latestCard([])).toBeNull()
  })
  test('newest created_at wins, ties break on the larger id, missing created_at reads 0', () => {
    expect(latestCard([card('a', 1), card('b', 3), card('c', 2)])?.id).toBe('b')
    expect(latestCard([card('a', 5), card('c', 5), card('b', 5)])?.id).toBe('c')
    expect(latestCard([card('z'), card('a', 1)])?.id).toBe('a')
    expect(latestCard([card('a', 1), card('z')])?.id).toBe('a')
    expect(latestCard([card('b'), card('a')])?.id).toBe('b')
    // Equal ids and timestamps keep the first card; a missing id compares as ''.
    const first = card('a', 2)
    expect(latestCard([first, card('a', 2)])).toBe(first)
    expect(latestCard([card('A', 1), { created_at: 1 } as Card])?.id).toBe('A')
    expect(latestCard([{ created_at: 1 } as Card, card('A', 1)])?.id).toBe('A')
  })
  test('property: order-independent and never older than any card', () => {
    const arb = fc.uniqueArray(fc.record({ id: fc.string({ minLength: 1, maxLength: 4 }), created_at: fc.integer({ min: 0, max: 5 }) }), { selector: c => c.id, minLength: 1, maxLength: 8 })
    fc.assert(fc.property(arb, cs => {
      const best = latestCard(cs as Card[])
      const rev = latestCard([...cs].reverse() as Card[])
      expect(best).toBe(rev ? cs.find(c => c.id === rev.id) as Card : null)
      for (const c of cs) expect((best?.created_at ?? -1) >= c.created_at).toBe(true)
    }), FC)
  })
})
