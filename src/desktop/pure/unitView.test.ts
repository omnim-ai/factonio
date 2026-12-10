import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { byPhase, isPass, lastRound, phaseWord, tally } from './unitView'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1106, numRuns: 100 } as const

describe('lastRound', () => {
  test('is the newest (last served) round, else null', () => {
    expect(lastRound([])).toBeNull()
    expect(lastRound([{ index: 1 }])).toEqual({ index: 1 })
    expect(lastRound([{ index: 1 }, { index: 2 }, { index: 3 }])).toEqual({ index: 3 })
  })
  test('property: equals the last element of any non-empty list', () => {
    fc.assert(fc.property(fc.array(fc.integer(), { minLength: 1 }), xs => lastRound(xs) === xs[xs.length - 1]), FC)
  })
})

describe('byPhase', () => {
  const card = (id: string, phase: string | null) => ({ id, phase })
  test('groups cards by served phase in first-seen order, keeping each group in served order', () => {
    const cards = [card('a', 'verify-code'), card('b', 'verify-behavior'), card('c', 'verify-code'), card('d', null), card('e', 'verify-behavior')]
    expect(byPhase(cards)).toEqual([
      ['verify-code', [card('a', 'verify-code'), card('c', 'verify-code')]],
      ['verify-behavior', [card('b', 'verify-behavior'), card('e', 'verify-behavior')]],
      ['', [card('d', null)]],
    ])
    expect(byPhase([])).toEqual([])
  })
  test('property: a partition of the input (every card once, one group per distinct phase)', () => {
    const arb = fc.array(fc.record({ id: fc.string(), phase: fc.option(fc.constantFrom('build', 'verify-code', 'verify-behavior')) }))
    fc.assert(fc.property(arb, cards => {
      const groups = byPhase(cards)
      const flat = groups.flatMap(([, cs]) => cs)
      return flat.length === cards.length && cards.every(c => flat.includes(c))
        && new Set(groups.map(([p]) => p)).size === groups.length
        && groups.every(([p, cs]) => cs.length > 0 && cs.every(c => (c.phase ?? '') === p))
    }), FC)
  })
})

describe('isPass and tally', () => {
  test('isPass is exactly the served pass state', () => {
    expect(isPass({ state: 'pass' })).toBe(true)
    for (const state of ['fail', 'running', 'pending', 'warn', 'skipped', 'Pass', ' pass', '']) expect(isPass({ state })).toBe(false)
  })
  test('tally counts the rows `done` selects over every row', () => {
    const rows = [{ state: 'pass' }, { state: 'fail' }, { state: 'pass' }, { state: 'running' }]
    expect(tally(rows, isPass)).toBe('2/4')
    expect(tally([], isPass)).toBe('0/0')
    expect(tally([{ state: 'pass' }], isPass)).toBe('1/1')
    expect(tally([{ state: 'fail' }], isPass)).toBe('0/1')
    expect(tally([{ verdict: 'pass' }, { verdict: null }], r => r.verdict !== null)).toBe('1/2')
  })
  test('property: n is the number of selected rows and m the row count', () => {
    fc.assert(fc.property(fc.array(fc.boolean()), bs => tally(bs, b => b) === `${bs.filter(Boolean).length}/${bs.length}`), FC)
  })
})

describe('phaseWord', () => {
  const SERVED = [{ code: 'verify-code', label: 'Code Check' }, { code: 'verify-behavior', label: 'Behavior Check' }, { code: 'build', label: 'Build' }]
  test('the served card_phases label wins', () => {
    expect(phaseWord('verify-code', SERVED)).toBe('Code Check')
    expect(phaseWord('verify-behavior', SERVED)).toBe('Behavior Check')
    expect(phaseWord('build', SERVED)).toBe('Build')
  })
  test('without a served label: strip a leading verify- and title-case each word', () => {
    expect(phaseWord('verify-code', undefined)).toBe('Code')
    expect(phaseWord('verify-behavior', [])).toBe('Behavior')
    expect(phaseWord('verify-formal', SERVED)).toBe('Formal')
    expect(phaseWord('define', SERVED)).toBe('Define')
    expect(phaseWord('pre-verify-code', [])).toBe('Pre Verify Code')
    expect(phaseWord('verify-security_review', [])).toBe('Security Review')
    expect(phaseWord('verify-verify-x', [])).toBe('Verify X')
    expect(phaseWord('', [])).toBe('')
  })
  test('property: an unlabelled code never keeps a leading verify- and starts upper-case', () => {
    fc.assert(fc.property(fc.stringMatching(/^[a-z]{1,8}$/), w => phaseWord(`verify-${w}`, []) === w.charAt(0).toUpperCase() + w.slice(1)), FC)
  })
})
