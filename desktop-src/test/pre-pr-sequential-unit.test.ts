// Pre-PR sequential/stacked Build cards keep their own Delivery Unit: a running pre-PR Build for
// the next Unit never folds into its merged parent PR Unit (which would add a Retry and a running
// node to an already merged unit), while a same-Unit Retry still attaches to the parent PR Unit.
// The backend half (unresolved_attention) lives in tests/test_pre_pr_sequential_unit_folding.py.
import { describe, expect, test } from 'bun:test'
import { deliveryUnitKey, partitionWorkstreamUnits } from '../pure/workstreams'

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
const meta = { max_fix_rounds: 5, merged_prs: [{ repo: 'omnim-ai/factonio', number: 121 }, { repo: 'omnim-ai/factonio', number: 123 }] }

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
