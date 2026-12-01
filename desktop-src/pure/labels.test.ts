import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { LocalVerification } from '../types/domain'
import { humanizeSnapshotSource, splitVerificationBadges } from './labels'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 5501, numRuns: 150 } as const

const verification = (over: Partial<LocalVerification>): LocalVerification => ({ verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes: [], ...over })

describe('humanizeSnapshotSource', () => {
  test('snake_case and runs of whitespace read as single spaces', () => {
    expect(humanizeSnapshotSource('panel_consensus')).toBe('panel consensus')
    expect(humanizeSnapshotSource('merge')).toBe('merge')
    expect(humanizeSnapshotSource('  a__b  c ')).toBe('a b c')
    expect(humanizeSnapshotSource('_x_')).toBe('x')
  })
  test('non-strings and blanks fail closed to unknown', () => {
    expect(humanizeSnapshotSource(undefined)).toBe('unknown')
    expect(humanizeSnapshotSource(null)).toBe('unknown')
    expect(humanizeSnapshotSource(3)).toBe('unknown')
    expect(humanizeSnapshotSource('')).toBe('unknown')
    expect(humanizeSnapshotSource(' _ ')).toBe('unknown')
  })
  test('property: never underscores, never edge or double spaces, never empty', () => {
    fc.assert(fc.property(fc.string(), s => {
      const h = humanizeSnapshotSource(s)
      return h.length > 0 && !h.includes('_') && !h.includes('  ') && h === h.trim()
    }), FC)
  })
})

describe('splitVerificationBadges', () => {
  test('standard pass is two separate check pills', () => {
    expect(splitVerificationBadges(verification({}))).toEqual([{ key: 'code', text: 'Code Check' }, { key: 'behavior', text: 'Behavior Check' }])
  })
  test('panel pass adds the Verification Panel pill', () => {
    expect(splitVerificationBadges(verification({ mode: 'panel', label: 'Panel PASS · 2 vendors' })).map(b => b.text)).toEqual(['Code Check', 'Behavior Check', 'Verification Panel'])
  })
  test('anything not verified yields no pills', () => {
    expect(splitVerificationBadges(null)).toEqual([])
    expect(splitVerificationBadges(undefined)).toEqual([])
    expect(splitVerificationBadges(verification({ verified: false }))).toEqual([])
    expect(splitVerificationBadges(verification({ verified: false, mode: 'panel' }))).toEqual([])
  })
  test('each call returns fresh pill objects', () => {
    const a = splitVerificationBadges(verification({}))
    const first = a[0]
    if (first) first.text = 'mutated'
    expect(splitVerificationBadges(verification({}))[0]?.text).toBe('Code Check')
  })
})
