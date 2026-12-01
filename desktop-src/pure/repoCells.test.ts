import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { designOffSource, hasMoreRight, retriesView, rigorFieldHint } from './repoCells'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 4403, numRuns: 150 } as const

describe('retriesView', () => {
  test('a limit equal to the global default reads as inherited; any other as an override', () => {
    expect(retriesView({ max_fix_rounds: 3 }, { max_fix_rounds: 3 })).toEqual({ text: '3', source: 'inherit' })
    expect(retriesView({ max_fix_rounds: 5 }, { max_fix_rounds: 3 })).toEqual({ text: '5', source: 'set' })
    expect(retriesView({ max_fix_rounds: 1 }, { max_fix_rounds: 2 })).toEqual({ text: '1', source: 'set' })
    expect(retriesView({ max_fix_rounds: 4 }, {})).toEqual({ text: '4', source: 'set' })
    expect(retriesView({ max_fix_rounds: 4 }, null)).toEqual({ text: '4', source: 'set' })
  })
  test('a missing or malformed limit falls back to the global default, inherited', () => {
    expect(retriesView({ max_fix_rounds: null }, { max_fix_rounds: 3 })).toEqual({ text: '3', source: 'inherit' })
    expect(retriesView({}, { max_fix_rounds: 2 })).toEqual({ text: '2', source: 'inherit' })
    expect(retriesView({ max_fix_rounds: 0 }, { max_fix_rounds: 3 })).toEqual({ text: '3', source: 'inherit' })
    expect(retriesView({ max_fix_rounds: 1.5 }, undefined)).toEqual({ text: '—', source: 'inherit' })
    expect(retriesView({ max_fix_rounds: null }, { max_fix_rounds: -1 })).toEqual({ text: '—', source: 'inherit' })
  })
  test('property: the text is the shown positive integer or —', () => {
    fc.assert(fc.property(fc.option(fc.integer({ min: -3, max: 9 })), fc.option(fc.integer({ min: -3, max: 9 })), (own, global) => {
      const v = retriesView({ max_fix_rounds: own }, { max_fix_rounds: global })
      const shown = own != null && own > 0 ? own : global != null && global > 0 ? global : null
      return v.text === (shown == null ? '—' : String(shown)) && v.source === (own != null && own > 0 && own !== global ? 'set' : 'inherit')
    }), FC)
  })
})

describe('designOffSource', () => {
  test('explicit off is an override, inherited off is quiet, any other provider is null', () => {
    expect(designOffSource({ design_provider: 'off', effective_design_provider: 'off' }, {})).toBe('set')
    expect(designOffSource({ design_provider: null, effective_design_provider: 'off' }, {})).toBe('inherit')
    expect(designOffSource({ design_provider: null }, { design_provider: 'off' })).toBe('inherit')
    expect(designOffSource({ design_provider: 'hermes', effective_design_provider: 'hermes' }, { design_provider: 'off' })).toBeNull()
    expect(designOffSource({ design_provider: null }, { design_provider: 'hermes' })).toBeNull()
    expect(designOffSource({}, null)).toBeNull()
  })
})

describe('rigorFieldHint', () => {
  test('describes the effective rigor without an (inherited) suffix', () => {
    expect(rigorFieldHint({}, {})).toBe('Single cross-model code check + behavior check.')
    expect(rigorFieldHint({ default_rigor: '' }, { default_rigor: 'high' })).toMatch(/^Multi-vendor panel/)
    expect(rigorFieldHint({ default_rigor: 'standard' }, { default_rigor: 'high' })).toBe('Single cross-model code check + behavior check.')
    expect(rigorFieldHint({ default_rigor: 'extreme' }, null)).toBe('Rigor extreme.')
  })
})

describe('hasMoreRight', () => {
  test('true only while columns remain beyond the right edge (1px slack)', () => {
    expect(hasMoreRight(0, 600, 880)).toBe(true)
    expect(hasMoreRight(278, 600, 880)).toBe(true)
    expect(hasMoreRight(278.5, 600, 880)).toBe(true)
    expect(hasMoreRight(279, 600, 880)).toBe(false)
    expect(hasMoreRight(280, 600, 880)).toBe(false)
    expect(hasMoreRight(0, 900, 880)).toBe(false)
    expect(hasMoreRight(0, 879, 880)).toBe(false)
    expect(hasMoreRight(0, 878, 880)).toBe(true)
  })
})
