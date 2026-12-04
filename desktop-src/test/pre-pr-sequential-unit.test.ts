// Pre-PR sequential/stacked Build cards keep their own Delivery Unit: a running pre-PR Build for
// the next Unit never folds into its merged parent PR Unit (which would add a Retry and a running
// node to an already merged unit), while a same-Unit Retry still attaches to the parent PR Unit.
// The backend half (unresolved_attention) lives in tests/test_pre_pr_sequential_unit_folding.py.
import { describe, expect, test } from 'bun:test'
import { deliveryUnitKey, partitionWorkstreamUnits, statusBucket, statusCounts, wsState } from '../pure/workstreams'
import type { TrailDecision } from '../types/domain'

type Card = Record<string, unknown> & { id: string }
const NOW = 1_800_000_000
const pr = (n: number) => ({ repo: 'omnim-ai/factonio', number: n, url: `https://github.com/omnim-ai/factonio/pull/${n}` })
const card = (id: string, phase: string, o: Record<string, unknown> & { at?: number } = {}): Card => ({
  id, phase, status: 'done', created_at: NOW - 1000 + (o.at ?? 0), title: `[${phase}] ${id}`, parents: [], ...o,
})
const byId = (...cards: Card[]) => new Map(cards.map(c => [c.id, c]))

const U2 = 'registry-rulesets-and-clone-paths'
const u2c = card('t_0c552844', 'implement', { unit: U2, pr: pr(123), parents: ['t_u2_r1'], at: 30 })
const u3 = card('t_c482dc49', 'implement', {
  status: 'running', unit: 'merge-method-and-ask-defaults', pr: null, local_target: null,
  parents: ['t_0c552844'], active_duration_seconds: 1410, at: 40,
})
const cards: Card[] = [
  card('t_u1_impl', 'implement', { unit: 'unit-1-foundation', pr: pr(121), at: 1 }),
  card('t_u1_diff', 'verify-diff', { unit: 'unit-1-foundation', pr: pr(121), verdict: 'pass', parents: ['t_u1_impl'], at: 2 }),
  card('t_u1_bb', 'verify-blackbox', { unit: 'unit-1-foundation', pr: pr(121), verdict: 'pass', parents: ['t_u1_impl'], at: 3 }),
  card('t_u2_r0', 'implement', { unit: U2, pr: pr(123), at: 10 }),
  card('t_u2_r1', 'implement', { unit: U2, pr: pr(123), parents: ['t_u2_r0'], at: 20 }),
  u2c,
  card('t_u2_diff', 'verify-diff', { unit: U2, pr: pr(123), verdict: 'pass', parents: ['t_0c552844'], at: 31 }),
  card('t_u2_bb', 'verify-blackbox', { unit: U2, pr: pr(123), verdict: 'pass', parents: ['t_0c552844'], at: 32 }),
  u3,
]
const meta = { max_retries: 5, merged_prs: [{ repo: 'omnim-ai/factonio', number: 121 }, { repo: 'omnim-ai/factonio', number: 123 }] }

describe('pre-PR sequential unit folding', () => {
  test('a running pre-PR Build for the next Unit stays its own unit beside the merged parent PR unit', () => {
    expect(deliveryUnitKey(u3, byId(...cards))).toBe('card:t_c482dc49')
    const part = partitionWorkstreamUnits(cards, cards, meta, [], [])
    expect(part.units.length).toBe(3)
    const unit2 = part.units.find(u => u.key === 'pr:omnim-ai/factonio#123')
    const flow2 = unit2?.flow
    expect(unit2 && flow2 ? {
      fixRounds: unit2.fixRounds, impl: flow2.impl, diff: flow2.diff, bb: flow2.bb, gate: flow2.gate.state,
      hasRunning: [flow2.impl, flow2.diff, flow2.bb].includes('running'), state: unit2.state, isComplete: unit2.isComplete,
    } : null).toEqual({ fixRounds: 2, impl: 'done', diff: 'done', bb: 'done', gate: 'merged', hasRunning: false, state: 'merged', isComplete: true })
    const unit3 = part.units.find(u => u.key === 'card:t_c482dc49')
    expect(unit3 ? { kind: unit3.kind, state: unit3.state, impl: unit3.flow.impl, fixRounds: unit3.fixRounds } : null)
      .toEqual({ kind: 'card', state: 'running', impl: 'running', fixRounds: 0 })
  })

  test('a same-Unit Retry still attaches to the parent PR unit', () => {
    const retry = card('t_u2_retry', 'implement', { status: 'running', unit: U2, pr: null, local_target: null, parents: ['t_0c552844'], at: 41 })
    expect(deliveryUnitKey(retry, byId(u2c, retry))).toBe('pr:omnim-ai/factonio#123')
  })

  test('an unstamped pre-PR child of a PR card keeps its own unit', () => {
    const parent = card('t_legacy_u2', 'implement', { unit: null, pr: pr(123), at: 10 })
    const child = card('t_legacy_u3', 'implement', { status: 'running', unit: null, pr: null, local_target: null, parents: ['t_legacy_u2'], at: 42 })
    expect(deliveryUnitKey(child, byId(parent, child))).toBe('card:t_legacy_u3')
  })
})

// Production repro (workstream omnim-ai-factonio-t2b-read-only-probes-lay): PR #192 merged, then a
// targetless Build for the next Unit was spawned with its parents on #192's Code / Behavior Checks.
describe('merged PR #192: a Build child of its verify cards stays out of the merged unit', () => {
  const PR192 = pr(192)
  const T = 'omnim-ai-factonio-t2b-read-only-probes-lay'
  const gate = {
    target_mode: 'pr', repo: 'omnim-ai/factonio', pr_number: 192, status: 'pass', harness_present: true,
    mechanical_checks: 'pass', gate_loosening: false, ts: new Date((NOW - 1000 + 20) * 1000).toISOString(),
  }
  const board = (child: Record<string, unknown> = {}): Card[] => [
    card('t_b5f745bb', 'build', { workstream: T, pr: PR192, at: 0 }),
    card('t_22df9d0f', 'verify-code', { workstream: T, pr: PR192, verdict: 'pass', parents: ['t_b5f745bb'], at: 10 }),
    card('t_4a95dc08', 'verify-behavior', { workstream: T, pr: PR192, verdict: 'pass', parents: ['t_b5f745bb'], at: 15 }),
    card('t_87e621d3', 'build', { workstream: T, status: 'running', pr: null, local_target: null, parents: ['t_22df9d0f', 't_4a95dc08'], at: 60, ...child }),
  ]
  const merged = { merged_prs: [{ repo: 'omnim-ai/factonio', number: 192 }] }
  const mergeRow = { id: 'd_merge', decision: 'land_change', result: 'merged', repo_slug: 'omnim-ai/factonio', evidence: { repo: 'omnim-ai/factonio', change_id: 192 } } as unknown as TrailDecision
  const evidence: ReadonlyArray<readonly [Record<string, unknown>, TrailDecision[]]> = [
    [{ max_retries: 5, mechanical_verifications: [gate], ...merged }, []],
    [{ max_retries: 5, mechanical_verifications: [gate] }, [mergeRow]],
  ]

  test('the merged unit keeps its settled flow and passing checks; the child is its own running unit', () => {
    for (const [meta, trail] of evidence) {
      const cards = board()
      expect(deliveryUnitKey(cards[3], byId(...cards))).toBe('pr:omnim-ai/factonio#192')
      expect(deliveryUnitKey(cards[3], byId(...cards), new Set(), { wsMeta: meta, wsTrail: trail })).toBe('card:t_87e621d3')
      const part = partitionWorkstreamUnits(cards, cards, meta, trail, [])
      expect(part.units.map(u => u.key)).toEqual(['pr:omnim-ai/factonio#192', 'card:t_87e621d3'])
      const [prUnit, child] = part.units
      expect(prUnit ? {
        state: prUnit.state, isComplete: prUnit.isComplete, fixRounds: prUnit.fixRounds, checks: prUnit.checks?.status,
        impl: prUnit.flow.impl, diff: prUnit.flow.diff, bb: prUnit.flow.bb, gate: prUnit.flow.gate.state, retry: prUnit.flow.retry,
      } : null).toEqual({ state: 'merged', isComplete: true, fixRounds: 0, checks: 'pass', impl: 'done', diff: 'done', bb: 'done', gate: 'merged', retry: null })
      expect(child ? { kind: child.kind, state: child.state, impl: child.flow.impl, fixRounds: child.fixRounds } : null)
        .toEqual({ kind: 'card', state: 'running', impl: 'running', fixRounds: 0 })
      expect(wsState(cards, meta, trail)).toBe('active')
    }
  })

  test('a blocked, triage or needs_input child needs action instead of settling as merged', () => {
    for (const child of [{ status: 'blocked', block_kind: 'transient' }, { status: 'triage' }, { status: 'blocked', block_kind: 'needs_input' }]) {
      for (const [meta, trail] of evidence) {
        const cards = board(child)
        expect(statusBucket(cards[3]!, cards, meta, trail)).toBe('attention')
        expect(wsState(cards, meta, trail)).toBe('attention')
        const counts = statusCounts(cards, new Map([[T, cards]]), { [T]: meta }, new Map([[T, trail]]))
        expect(counts).toEqual({ all: 4, active: 0, attention: 1, done: 3 })
      }
    }
  })
})
