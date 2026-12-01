import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { HarnessAuditView } from '../types/domain'
import { auditSections, humanizeAuditCode, parseInlineCodeSpans } from './audit'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 4401, numRuns: 150 } as const

describe('humanizeAuditCode', () => {
  test('known harness audit codes read as prose', () => {
    expect(humanizeAuditCode('doc_drift')).toBe('Doc drift')
    expect(humanizeAuditCode('harness_gap')).toBe('Harness gap')
    expect(humanizeAuditCode('product_regression')).toBe('Product regression')
    expect(humanizeAuditCode('harness_audit')).toBe('Harness audit')
    expect(humanizeAuditCode('verify_md_only')).toBe('Verify notes only')
    expect(humanizeAuditCode('markdown_only')).toBe('Verify notes only')
    expect(humanizeAuditCode('gate_loosening')).toBe('Gate loosening')
    expect(humanizeAuditCode('  doc_drift  ')).toBe('Doc drift')
  })
  test('unknown codes are humanized generically', () => {
    expect(humanizeAuditCode('stale')).toBe('Stale')
    expect(humanizeAuditCode('hybrid')).toBe('Hybrid')
    expect(humanizeAuditCode('missing_hook__glob')).toBe('Missing hook glob')
    expect(humanizeAuditCode('a  b')).toBe('A b')
    expect(humanizeAuditCode('x')).toBe('X')
  })
  test('non-strings and blanks fail closed to Unknown', () => {
    for (const v of [null, undefined, 3, {}, [], '', '   ', '___', true]) expect(humanizeAuditCode(v)).toBe('Unknown')
  })
  test('inherited object keys are never treated as known codes', () => {
    expect(humanizeAuditCode('toString')).toBe('ToString')
    expect(humanizeAuditCode('constructor')).toBe('Constructor')
  })
  test('property: output never contains underscores and starts upper case', () => {
    fc.assert(fc.property(fc.string(), s => {
      const out = humanizeAuditCode(s)
      return !out.includes('_') && out.length > 0 && out.charAt(0) === out.charAt(0).toUpperCase() && out === out.trim()
    }), FC)
  })
})

describe('parseInlineCodeSpans', () => {
  test('backtick pairs become code spans between prose', () => {
    expect(parseInlineCodeSpans('Run `hermes factonio harness sync`.')).toEqual([
      { code: false, text: 'Run ' }, { code: true, text: 'hermes factonio harness sync' }, { code: false, text: '.' }
    ])
    expect(parseInlineCodeSpans('`a` and `b`')).toEqual([{ code: true, text: 'a' }, { code: false, text: ' and ' }, { code: true, text: 'b' }])
  })
  test('plain text stays one prose span; empty input has none', () => {
    expect(parseInlineCodeSpans('no commands here')).toEqual([{ code: false, text: 'no commands here' }])
    expect(parseInlineCodeSpans('')).toEqual([])
    expect(parseInlineCodeSpans(null)).toEqual([])
    expect(parseInlineCodeSpans(42)).toEqual([])
  })
  test('an unpaired backtick is dropped, never rendered raw', () => {
    expect(parseInlineCodeSpans('run `cmd')).toEqual([{ code: false, text: 'run cmd' }])
    expect(parseInlineCodeSpans('`a` then `b')).toEqual([{ code: true, text: 'a' }, { code: false, text: ' then b' }])
    expect(parseInlineCodeSpans('`')).toEqual([])
  })
  test('blank code spans vanish and adjacent prose merges; code text is trimmed', () => {
    expect(parseInlineCodeSpans('a `` b')).toEqual([{ code: false, text: 'a  b' }])
    expect(parseInlineCodeSpans('a ` ` b')).toEqual([{ code: false, text: 'a  b' }])
    expect(parseInlineCodeSpans('x ` ls -la ` y')).toEqual([{ code: false, text: 'x ' }, { code: true, text: 'ls -la' }, { code: false, text: ' y' }])
    expect(parseInlineCodeSpans('`a``b`')).toEqual([{ code: true, text: 'a' }, { code: true, text: 'b' }])
  })
  test('property: no span carries a backtick and prose text is preserved', () => {
    fc.assert(fc.property(fc.string(), s => {
      const spans = parseInlineCodeSpans(s)
      const noTicks = spans.every(x => !x.text.includes('`') && x.text.length > 0)
      const proseAlternates = spans.every((x, i) => i === 0 || x.code || spans[i - 1]!.code)
      const allProse = s.includes('`') || (spans.length === (s ? 1 : 0) && (!s || spans[0]!.text === s))
      return noTicks && proseAlternates && allProse
    }), FC)
  })
})

describe('auditSections', () => {
  const view = (over: Partial<HarnessAuditView> = {}) => ({ driftedFiles: [], staleInvariants: [], gateLoosening: [], manifestErrors: [], recommendations: [], ...over })
  test('zero-count categories collapse into the pass strip', () => {
    expect(auditSections(view())).toEqual({ passed: ['No drifted files', 'No stale invariants', 'No gate loosening', 'No manifest errors'], sections: [] })
  })
  test('non-empty categories keep their section cards in order, then recommendations', () => {
    const out = auditSections(view({ staleInvariants: ['skill-bloat'], manifestErrors: ['bad schema'], recommendations: ['Run `x`.'] }))
    expect(out.passed).toEqual(['No drifted files', 'No gate loosening'])
    expect(out.sections).toEqual([
      { key: 'stale', title: 'Stale invariants', items: ['skill-bloat'] },
      { key: 'manifest', title: 'Manifest errors', items: ['bad schema'] },
      { key: 'recs', title: 'Recommendations', items: ['Run `x`.'] }
    ])
  })
  test('every category maps to its own key and title', () => {
    const out = auditSections(view({ driftedFiles: ['a'], staleInvariants: ['b'], gateLoosening: ['c'], manifestErrors: ['d'] }))
    expect(out.passed).toEqual([])
    expect(out.sections.map(s => [s.key, s.title, s.items])).toEqual([
      ['drifted', 'Drifted files', ['a']], ['stale', 'Stale invariants', ['b']], ['gate', 'Gate loosening', ['c']], ['manifest', 'Manifest errors', ['d']]
    ])
  })
})
