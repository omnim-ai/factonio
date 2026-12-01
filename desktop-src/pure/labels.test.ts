import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { LocalVerification, TrailDecision, TrailFold } from '../types/domain'
import { decisionTitle, humanizeSnapshotSource, matchesTrailQuery, routineFoldLabel, routineFoldText, splitVerificationBadges, trailRowPredicate } from './labels'
import { humanDecision } from './trail'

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

const row = (id: string, over: Partial<TrailDecision> = {}): TrailDecision => ({ id, decision: 'merge_pr', why: '', ts: '2026-11-30T10:00:00Z', ...over } as TrailDecision)

describe('decisionTitle', () => {
  test('pr_gate reads as the Merge Gate; every other code keeps its trail title', () => {
    expect(decisionTitle('pr_gate')).toBe('Merge Gate check')
    for (const code of ['merge_pr', 'bootstrap_verify', 'deterministic_verify', 'custom_code', 'toString', 'hasOwnProperty', '', null, undefined, 0]) {
      expect(decisionTitle(code)).toBe(humanDecision(code))
    }
    // Only the exact canonical code is retitled.
    expect(decisionTitle('PR_GATE')).toBe(humanDecision('PR_GATE'))
  })
})

describe('routine fold captions', () => {
  const f = { kind: 'fold', key: 'fold:a', passed: 3, blocked: 0, other: 0, count: 3, decision: 'pr_gate', from: '09:00', to: '10:05', rows: [] } as unknown as TrailFold
  test('routineFoldLabel strips only a trailing check suffix', () => {
    expect(routineFoldLabel('pr_gate')).toBe('Merge Gate')
    expect(routineFoldLabel('bootstrap_verify')).toBe('Bootstrap verify')
    expect(routineFoldLabel('check_pr')).toBe('Check PR')
    expect(routineFoldLabel('a_check_b')).toBe('A check b')
    expect(routineFoldLabel('checks')).toBe('Checks')
    expect(routineFoldLabel(null)).toBe('')
  })
  test('routineFoldText humanizes the lead and keeps detail and span', () => {
    expect(routineFoldText(f)).toEqual({ lead: '3 routine Merge Gate checks', detail: '3 passed', span: '09:00–10:05' })
    expect(routineFoldText({ ...f, passed: 0, blocked: 1, other: 2 })).toEqual({ lead: '3 routine Merge Gate checks', detail: '0 passed, 1 blocked, 2 other', span: '09:00–10:05' })
    expect(routineFoldText({ ...f, count: 2, decision: 'bootstrap_verify', from: '10:05' })).toEqual({ lead: '2 routine Bootstrap verify checks', detail: '3 passed', span: '10:05' })
    expect(routineFoldText(f).lead).not.toContain('pr_gate')
  })
})

describe('matchesTrailQuery', () => {
  const gate = row('d_1', { decision: 'pr_gate', why: 'Flaky E2E', result: 'pass' })
  test('glossary title, canonical code and every canonical field match', () => {
    for (const q of ['Merge Gate check', ' merge gate ', 'GATE CHECK', 'pr_gate', 'flaky', 'pass', 'd_1', '', '  ', null]) expect(matchesTrailQuery(gate, q)).toBe(true)
    for (const q of ['merge gate x', 'zzz']) expect(matchesTrailQuery(gate, q)).toBe(false)
    expect(matchesTrailQuery(row('m', { decision: 'merge_pr' }), 'merge gate')).toBe(false)
  })
  test('null rows match only empty queries; holdout needles and titles never match', () => {
    expect(matchesTrailQuery(null, '')).toBe(true)
    expect(matchesTrailQuery(null, 'merge gate')).toBe(false)
    expect(matchesTrailQuery(undefined, 'x')).toBe(false)
    expect(matchesTrailQuery(gate, 'holdout')).toBe(false)
    expect(matchesTrailQuery(row('h', { decision: 'holdout_peek' }), 'peek')).toBe(false)
    expect(matchesTrailQuery(row('h', { decision: 'holdout_peek' }), 'holdout peek')).toBe(false)
  })
})

describe('trailRowPredicate', () => {
  const k = row('k', { decision: 'merge_pr', repo_slug: 'r1', phase: 'merge', result: 'merged' })
  const g = row('g', { decision: 'pr_gate', actor: 'bot', repo_slug: 'r1', phase: 'gate', result: 'pass' })
  const s = row('s', { decision: 'merge_pr', phase: 'escape' })
  const pred = trailRowPredicate(new Set(['s']), null)
  const shown = (f: object) => [k, g, s].filter(d => pred(d, f)).map(d => d.id)
  test('free text also matches glossary titles; other filters still apply', () => {
    expect(shown({ preset: 'all', q: 'merge gate' })).toEqual(['g'])
    // `merge` hits both the merge_pr rows and the pr_gate title `Merge Gate check`.
    expect(shown({ preset: 'all', q: 'merge', showSup: true })).toEqual(['k', 'g', 's'])
    expect(shown({ preset: 'all', q: 'merged', showSup: true })).toEqual(['k', 's'])
    expect(shown({ preset: 'all', q: 'merge' })).toEqual(['k', 'g'])
    expect(shown({ preset: 'all', q: 'merge gate', repo: 'r2' })).toEqual([])
    expect(shown({ preset: 'all', q: 'merge gate', phase: 'merge' })).toEqual([])
    expect(shown({ preset: 'all' })).toEqual(['k', 'g'])
    expect(shown({ preset: 'all', q: 'holdout' })).toEqual([])
  })
})
