import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, LooseCard, PublishPanel, TrailDecision, Unit, UnitChecks, UnitFlow, UnitRound } from '../types/domain'
import {
  STEP_WORD,
  activeVerifyLanes,
  archiveErrorText,
  archiveWorkstreamPath,
  canArchiveWorkstream,
  cardArenaTag,
  cardAttn,
  cardCallouts,
  cardTitle,
  computeUnitFlow,
  computeUnitRounds,
  deliveryUnitKey,
  effectiveWsState,
  filterCards,
  flowHasRunningNode,
  groupWorkstreams,
  initiativeState,
  isActiveUnit,
  isAttention,
  isCardInMergedUnit,
  isSupersededBlock,
  isSupersededVerdict,
  isUnitMerged,
  isUnresolvedBlock,
  isUnresolvedInconclusive,
  isUnresolvedReject,
  isUnresolvedVerdict,
  matchStatus,
  mergedVerifyFallback,
  partitionWorkstreamUnits,
  scopedBucket,
  sortCards,
  spotlightCardTitle,
  statusBucket,
  statusCounts,
  unitAria,
  wsBadge,
  wsState
} from './workstreams'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1111, numRuns: 100 } as const

const C = (o: Partial<Card> & { id: string }): Card => o as Card
const bad = <T>(v: unknown) => v as T
const SHA = 'a'.repeat(40)
const ids = (cs: readonly (Card | null | undefined)[]) => cs.map(c => c?.id)
const panel = (id: string, consensus: string | null): PublishPanel => ({ id, consensus, lanes: [] })
const row = (o: Partial<TrailDecision>): TrailDecision => ({ id: 'd', ...o }) as TrailDecision

describe('deliveryUnitKey', () => {
  test('non-unit phases and non-objects have no unit', () => {
    expect(deliveryUnitKey(C({ id: 'a', phase: 'define' }), null)).toBeNull()
    expect(deliveryUnitKey(C({ id: 'a', phase: 'design', pr: { number: 1 } }), null)).toBeNull()
    expect(deliveryUnitKey(C({ id: 'a' }), null)).toBeNull()
    expect(deliveryUnitKey(null, null)).toBeNull()
    expect(deliveryUnitKey(undefined, null)).toBeNull()
    expect(deliveryUnitKey(bad<Card>('implement'), null)).toBeNull()
  })
  test('pr key lower-cases and trims the repo; a barrier-withheld or missing repo reads empty', () => {
    expect(deliveryUnitKey(C({ id: 'a', phase: 'implement', pr: { repo: ' Acme/API ', number: 7 } }), null)).toBe('pr:acme/api#7')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'verify-diff', pr: { number: 7 } }), null)).toBe('pr:#7')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'verify-blackbox', pr: { repo: 'holdout/x', number: 3 } }), null)).toBe('pr:#3')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'verify-blackbox', pr: { repo: '  ', number: 3 } }), null)).toBe('pr:#3')
  })
  test('a non-positive or non-numeric PR number falls through to the branch', () => {
    const lt = { branch: 'feat/x' }
    expect(deliveryUnitKey(C({ id: 'a', phase: 'implement', pr: { repo: 'a/b', number: 0 }, local_target: lt }), null)).toBe('local:feat/x')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'implement', pr: { repo: 'a/b', number: '7' }, local_target: lt }), null)).toBe('local:feat/x')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'implement', pr: bad<null>(7), local_target: lt }), null)).toBe('local:feat/x')
    expect(deliveryUnitKey(C({ id: 'a', phase: 'implement', pr: null, local_target: lt }), null)).toBe('local:feat/x')
  })
  test('a blank, withheld or non-object local target is no target', () => {
    expect(deliveryUnitKey(C({ id: 'i', phase: 'implement', local_target: { branch: ' ' } }), null)).toBe('card:i')
    expect(deliveryUnitKey(C({ id: 'i', phase: 'implement', local_target: { branch: 'holdout-x' } }), null)).toBe('card:i')
    expect(deliveryUnitKey(C({ id: 'i', phase: 'implement', local_target: bad<null>('feat') }), null)).toBe('card:i')
    expect(deliveryUnitKey(C({ id: 'v', phase: 'verify-diff', local_target: null }), null)).toBe('unlinked')
  })
  test('a targetless card inherits the first linked parent with a real unit', () => {
    const impl = C({ id: 'i', phase: 'implement', pr: { repo: 'a/b', number: 2 } })
    const def = C({ id: 'd', phase: 'define' })
    const orphan = C({ id: 'o', phase: 'verify-diff' })
    const v = C({ id: 'v', phase: 'verify-diff', parents: ['missing', 'd', 'o', 'i'] })
    const byId = new Map([impl, def, orphan, v].map(c => [c.id, c]))
    expect(deliveryUnitKey(v, byId)).toBe('pr:a/b#2')
    expect(deliveryUnitKey(v, { i: impl, d: def, o: orphan })).toBe('pr:a/b#2')
    expect(deliveryUnitKey(v, null)).toBe('unlinked')
    expect(deliveryUnitKey(v, undefined)).toBe('unlinked')
    expect(deliveryUnitKey(C({ id: 'v', phase: 'verify-diff', parents: bad<string[]>('i') }), byId)).toBe('unlinked')
    // A pre-PR implement parent lends its card key.
    const pre = C({ id: 'p', phase: 'implement' })
    expect(deliveryUnitKey(C({ id: 'w', phase: 'verify-blackbox', parents: ['p'] }), { p: pre })).toBe('card:p')
    expect(deliveryUnitKey(C({ id: 'j', phase: 'implement', parents: ['p'] }), { p: pre })).toBe('card:p')
  })
  test('parent cycles terminate and an already-seen parent is skipped', () => {
    const a = C({ id: 'a', phase: 'verify-diff', parents: ['b'] })
    const b = C({ id: 'b', phase: 'verify-diff', parents: ['a'] })
    expect(deliveryUnitKey(a, { a, b })).toBe('unlinked')
    const self = C({ id: 's', phase: 'implement', parents: ['s'] })
    expect(deliveryUnitKey(self, { s: self })).toBe('card:s')
    const impl = C({ id: 'i', phase: 'implement', local_target: { branch: 'x' } })
    expect(deliveryUnitKey(C({ id: 'v', phase: 'verify-diff', parents: ['i'] }), { i: impl }, new Set(['i']))).toBe('unlinked')
    expect(deliveryUnitKey(C({ id: 'v', phase: 'verify-diff', parents: ['i'] }), { i: impl }, new Set(['z']))).toBe('local:x')
  })
  test('distinct barrier-safe unit slugs never fold, across phases and hops', () => {
    const prev = C({ id: 'p', phase: 'implement', unit: 'unit-2', pr: { repo: 'a/b', number: 123 } })
    const next = C({ id: 'n', phase: 'implement', unit: 'unit-3', parents: ['p'] })
    expect(deliveryUnitKey(next, { p: prev })).toBe('card:n')
    expect(deliveryUnitKey(C({ id: 'v', phase: 'verify-diff', unit: 'unit-3', parents: ['p'] }), { p: prev })).toBe('unlinked')
    // Slugs are trimmed and case-insensitive.
    expect(deliveryUnitKey(C({ id: 'r', phase: 'implement', unit: ' UNIT-2 ', parents: ['p'] }), { p: prev })).toBe('pr:a/b#123')
    // An unstamped verify bridge carries the first slug: unit-3 never reaches unit-2's PR.
    const bridge = C({ id: 'b', phase: 'verify-diff', parents: ['p'] })
    expect(deliveryUnitKey(C({ id: 'm', phase: 'implement', unit: 'unit-3', parents: ['b'] }), { b: bridge, p: prev })).toBe('card:m')
    expect(deliveryUnitKey(C({ id: 'm', phase: 'implement', unit: 'unit-2', parents: ['b'] }), { b: bridge, p: prev })).toBe('pr:a/b#123')
    // The first slug is picked up mid-walk from a stamped intermediate card.
    const stamped = C({ id: 's', phase: 'verify-diff', unit: 'unit-3', parents: ['p'] })
    expect(deliveryUnitKey(C({ id: 'u', phase: 'implement', parents: ['s'] }), { s: stamped, p: prev })).toBe('card:u')
    expect(deliveryUnitKey(C({ id: 'u', phase: 'verify-blackbox', parents: ['s'] }), { s: stamped, p: prev })).toBe('unlinked')
    // A rejected parent does not stop a later inheritable one.
    const same = C({ id: 'q', phase: 'implement', unit: 'unit-3', local_target: { branch: 'feat/3' } })
    expect(deliveryUnitKey(C({ id: 'x', phase: 'implement', unit: 'unit-3', parents: ['p', 'q'] }), { p: prev, q: same })).toBe('local:feat/3')
  })
  test('implement → implement folds only for a same-unit Retry or an unstamped pre-PR parent', () => {
    const prU = C({ id: 'p', phase: 'implement', unit: 'u1', pr: { repo: 'a/b', number: 9 } })
    const ltU = C({ id: 'l', phase: 'implement', unit: 'u1', local_target: { branch: 'feat' } })
    const preU = C({ id: 'e', phase: 'implement', unit: 'u1' })
    const retry = (parent: string, unit: string | null = 'u1') => C({ id: 'r', phase: 'implement', unit, parents: [parent] })
    const byId = { p: prU, l: ltU, e: preU }
    expect(deliveryUnitKey(retry('p'), byId)).toBe('pr:a/b#9')
    expect(deliveryUnitKey(retry('l'), byId)).toBe('local:feat')
    expect(deliveryUnitKey(retry('e'), byId)).toBe('card:e')
    // Half-stamped never folds, in either direction.
    expect(deliveryUnitKey(retry('p', null), byId)).toBe('card:r')
    expect(deliveryUnitKey(retry('e', null), byId)).toBe('card:r')
    const bare = { p: C({ id: 'p', phase: 'implement', pr: { repo: 'a/b', number: 9 } }), l: C({ id: 'l', phase: 'implement', local_target: { branch: 'feat' } }), e: C({ id: 'e', phase: 'implement' }) }
    expect(deliveryUnitKey(retry('p'), bare)).toBe('card:r')
    expect(deliveryUnitKey(retry('e'), bare)).toBe('card:r')
    // Both unstamped: a targeted parent Build is a finished earlier unit; a pre-PR one is not.
    expect(deliveryUnitKey(retry('p', null), bare)).toBe('card:r')
    expect(deliveryUnitKey(retry('l', null), bare)).toBe('card:r')
    expect(deliveryUnitKey(retry('e', null), bare)).toBe('card:e')
  })
  test('verify links keep inheriting without a conflicting unit slug', () => {
    const impl = C({ id: 'i', phase: 'implement', unit: 'u1', pr: { repo: 'a/b', number: 4 } })
    const rej = C({ id: 'v', phase: 'verify-diff', unit: 'u1', pr: { repo: 'a/b', number: 4 } })
    expect(deliveryUnitKey(C({ id: 'r', phase: 'implement', parents: ['v'] }), { v: rej })).toBe('pr:a/b#4')
    expect(deliveryUnitKey(C({ id: 'r', phase: 'implement', unit: 'U1', parents: ['v'] }), { v: rej })).toBe('pr:a/b#4')
    expect(deliveryUnitKey(C({ id: 'w', phase: 'verify-blackbox', parents: ['i'] }), { i: impl })).toBe('pr:a/b#4')
    expect(deliveryUnitKey(C({ id: 'w', phase: 'verify-blackbox', unit: 'u1', parents: ['i'] }), { i: impl })).toBe('pr:a/b#4')
    const bareImpl = C({ id: 'i', phase: 'implement', local_target: { branch: 'x' } })
    expect(deliveryUnitKey(C({ id: 'w', phase: 'verify-diff', unit: 'u9', parents: ['i'] }), { i: bareImpl })).toBe('local:x')
  })
  test('barrier-withheld, blank or non-string unit slugs read as unstamped and never match', () => {
    const parent = (unit: unknown) => C({ id: 'p', phase: 'implement', unit: bad<string>(unit), pr: { repo: 'a/b', number: 5 } })
    const child = (unit: unknown) => C({ id: 'c', phase: 'implement', unit: bad<string>(unit), parents: ['p'] })
    for (const u of ['holdout/x', 'HOLDOUT', '  ', '', 7, null, undefined]) {
      expect(deliveryUnitKey(child(u), { p: parent(u) })).toBe('card:c')
      expect(deliveryUnitKey(child('u1'), { p: parent(u) })).toBe('card:c')
    }
    expect(deliveryUnitKey(child('u1'), { p: parent('u1') })).toBe('pr:a/b#5')
  })
  test('a pre-PR next unit stays separate from the merged parent unit (3u, 2/5, no running sweep)', () => {
    const pr = (n: number) => ({ repo: 'o/f', number: n })
    const k = (id: string, phase: string, o: Partial<Card>, at: number) => C({ id, phase, status: 'done', created_at: at, parents: [], ...o })
    const cards = [
      k('a1', 'implement', { unit: 'u1', pr: pr(121) }, 1),
      k('b0', 'implement', { unit: 'u2', pr: pr(123) }, 10),
      k('b1', 'implement', { unit: 'u2', pr: pr(123), parents: ['b0'] }, 20),
      k('b2', 'implement', { unit: 'u2', pr: pr(123), parents: ['b1'] }, 30),
      k('bd', 'verify-diff', { unit: 'u2', pr: pr(123), verdict: 'pass', parents: ['b2'] }, 31),
      k('bb', 'verify-blackbox', { unit: 'u2', pr: pr(123), verdict: 'pass', parents: ['b2'] }, 32),
      k('c0', 'implement', { unit: 'u3', status: 'running', pr: null, local_target: null, parents: ['b2'] }, 40),
    ]
    const meta = { max_retries: 5, merged_prs: [pr(121), pr(123)] }
    const part = partitionWorkstreamUnits(cards, cards, meta, [], [])
    expect(part.units.map(u => u.key)).toEqual(['pr:o/f#121', 'pr:o/f#123', 'card:c0'])
    const u2 = part.units[1]
    expect([u2?.fixRounds, u2?.state, u2?.isComplete, flowHasRunningNode(u2?.flow)]).toEqual([2, 'merged', true, false])
    const u3 = part.units[2]
    expect([u3?.fixRounds, u3?.state, u3?.flow.impl]).toEqual([0, 'running', 'running'])
  })
  test('property: the key is stable under card order and only reads structure', () => {
    const arb = fc.array(fc.record({ phase: fc.constantFrom('implement', 'verify-diff', 'verify-blackbox', 'define'), pr: fc.option(fc.integer({ min: 0, max: 3 })), parent: fc.option(fc.nat(5)) }), { maxLength: 6 })
    fc.assert(fc.property(arb, specs => {
      const cards = specs.map((s, i) => C({ id: `c${i}`, phase: s.phase, pr: s.pr == null ? null : { repo: 'A/B', number: s.pr }, parents: s.parent == null ? [] : [`c${s.parent}`] }))
      const fwd = cards.map(c => deliveryUnitKey(c, new Map(cards.map(x => [x.id, x]))))
      const rev = cards.map(c => deliveryUnitKey(c, new Map([...cards].reverse().map(x => [x.id, x]))))
      expect(rev).toEqual(fwd)
      for (const k of fwd) expect(k === null || /^(pr:a\/b#[1-3]|card:c\d|unlinked)$/.test(k)).toBe(true)
    }), FC)
  })
})

describe('isSupersededVerdict', () => {
  const rej = C({ id: 'b', phase: 'verify-diff', verdict: 'reject', created_at: 5 })
  test('only reject / inconclusive verdicts can be superseded', () => {
    const newer = C({ id: 'z', phase: 'implement', created_at: 9 })
    expect(isSupersededVerdict(null, [newer])).toBe(false)
    expect(isSupersededVerdict(C({ id: 'b', phase: 'verify-diff', verdict: 'pass', created_at: 5 }), [newer])).toBe(false)
    expect(isSupersededVerdict(C({ id: 'b', phase: 'verify-diff', created_at: 5 }), [newer])).toBe(false)
    expect(isSupersededVerdict(rej, [newer])).toBe(true)
    expect(isSupersededVerdict(C({ id: 'b', phase: 'verify-diff', verdict: 'Inconclusive', created_at: 5 }), [newer])).toBe(true)
    expect(isSupersededVerdict(C({ id: 'b', phase: 'verify-diff', verdict: 'FAIL', created_at: 5 }), [newer])).toBe(true)
  })
  test('a strictly newer implement or same-phase card supersedes; others never do', () => {
    expect(isSupersededVerdict(rej, [])).toBe(false)
    expect(isSupersededVerdict(rej, null)).toBe(false)
    expect(isSupersededVerdict(rej, [null, 'x', rej])).toBe(false)
    expect(isSupersededVerdict(rej, [C({ id: 'b', phase: 'implement', created_at: 9 })])).toBe(false)
    expect(isSupersededVerdict(rej, [C({ id: 'z', phase: 'implement', created_at: 4 })])).toBe(false)
    expect(isSupersededVerdict(rej, [C({ id: 'z', phase: 'verify-blackbox', created_at: 9 })])).toBe(false)
    expect(isSupersededVerdict(rej, [C({ id: 'z', phase: 'verify-diff', created_at: 9 })])).toBe(true)
    // Equal timestamps break on the id: only a larger id is newer.
    expect(isSupersededVerdict(rej, [C({ id: 'c', phase: 'implement', created_at: 5 })])).toBe(true)
    expect(isSupersededVerdict(rej, [C({ id: 'a', phase: 'implement', created_at: 5 })])).toBe(false)
    expect(isSupersededVerdict(C({ id: 'b', phase: 'verify-diff', verdict: 'reject' }), [C({ id: 'a', phase: 'implement', created_at: 1 })])).toBe(true)
  })
  test('panel peers never supersede each other', () => {
    const lane = C({ id: 'b', phase: 'verify-diff', verdict: 'reject', created_at: 5, panel_id: 'p1' })
    expect(isSupersededVerdict(lane, [C({ id: 'z', phase: 'verify-diff', created_at: 9, panel_id: 'p1' })])).toBe(false)
    expect(isSupersededVerdict(lane, [C({ id: 'z', phase: 'verify-diff', created_at: 9, panel_id: 'p2' })])).toBe(true)
    expect(isSupersededVerdict(lane, [C({ id: 'z', phase: 'verify-diff', created_at: 9 })])).toBe(true)
    expect(isSupersededVerdict(rej, [C({ id: 'z', phase: 'verify-diff', created_at: 9 })])).toBe(true)
  })
})

describe('unresolved verdicts are unit-scoped', () => {
  const rej = C({ id: 'r', phase: 'verify-diff', verdict: 'reject', created_at: 5, pr: { repo: 'a/b', number: 1 } })
  const inc = C({ id: 'n', phase: 'verify-blackbox', verdict: 'inconclusive', created_at: 5, pr: { repo: 'a/b', number: 1 } })
  test('a fix round on another PR never clears a reject', () => {
    const other = C({ id: 'x', phase: 'implement', created_at: 9, pr: { repo: 'a/b', number: 2 } })
    const same = C({ id: 'y', phase: 'implement', created_at: 9, pr: { repo: 'A/B', number: 1 } })
    expect(isUnresolvedReject(rej, [rej, other])).toBe(true)
    expect(isUnresolvedReject(rej, [rej, other, same])).toBe(false)
    expect(isUnresolvedInconclusive(inc, [inc, other])).toBe(true)
    expect(isUnresolvedInconclusive(inc, [inc, same])).toBe(false)
    expect(isUnresolvedVerdict(rej, [rej], 'warn')).toBe(false)
    expect(isUnresolvedVerdict(inc, [inc], 'reject')).toBe(false)
    expect(isUnresolvedReject(C({ id: 'p', phase: 'verify-diff', verdict: 'pass' }), [])).toBe(false)
  })
  test('a card outside the list is keyed on the fly; non-arrays read as empty', () => {
    const same = C({ id: 'y', phase: 'implement', created_at: 9, pr: { repo: 'a/b', number: 1 } })
    expect(isUnresolvedReject(rej, [same])).toBe(false)
    expect(isUnresolvedReject(rej, null)).toBe(true)
    expect(isUnresolvedReject(rej, bad<Card[]>('x'))).toBe(true)
    // Shared (non-unit) cards form one null-keyed group: a newer define card supersedes a define reject.
    const d1 = C({ id: 'd1', phase: 'define', verdict: 'reject', created_at: 1 })
    expect(isUnresolvedReject(d1, [d1, C({ id: 'd2', phase: 'define', created_at: 2 })])).toBe(false)
    expect(isUnresolvedReject(d1, [d1, C({ id: 'd2', phase: 'implement', created_at: 2, pr: { number: 4 } })])).toBe(true)
  })
  test('isAttention: blocked, triage, unresolved reject or inconclusive', () => {
    expect(isAttention(C({ id: 'a', status: 'blocked' }), [])).toBe(true)
    expect(isAttention(C({ id: 'a', status: 'triage' }), [])).toBe(true)
    expect(isAttention(rej, [rej])).toBe(true)
    expect(isAttention(inc, [inc])).toBe(true)
    expect(isAttention(C({ id: 'a', status: 'done', verdict: 'pass' }), [])).toBe(false)
    expect(isAttention(C({ id: 'a', status: 'running' }), [])).toBe(false)
  })
})

describe('isUnitMerged', () => {
  const unit = { number: 5, repo: 'Acme/API' }
  test('needs a positive integer PR number', () => {
    expect(isUnitMerged(null, { merged_prs: [5] }, [])).toBe(false)
    expect(isUnitMerged(undefined, { merged_prs: [5] }, [])).toBe(false)
    expect(isUnitMerged({ number: 0 }, { merged_prs: [0] }, [])).toBe(false)
    expect(isUnitMerged({ number: '5' }, { merged_prs: ['5'] }, [])).toBe(false)
  })
  test('merged_prs: a bare number or a same-repo object', () => {
    expect(isUnitMerged(unit, { merged_prs: [5] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [4, '5', null] }, null)).toBe(false)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5, repo: 'acme/api' }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5, repo: ' ACME/api ' }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5, repo: 'acme/web' }] }, null)).toBe(false)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5, repo: '' }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5, repo: 7 }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [{ number: 5 }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: [{ number: '5' }] }, null)).toBe(false)
    expect(isUnitMerged({ number: 5 }, { merged_prs: [{ number: 5, repo: 'x/y' }] }, null)).toBe(true)
    expect(isUnitMerged(unit, { merged_prs: 5 }, null)).toBe(false)
    expect(isUnitMerged(unit, 'merged_prs', null)).toBe(false)
    expect(isUnitMerged(unit, null, null)).toBe(false)
  })
  const merge = (ev: Record<string, string | number>, o: Partial<TrailDecision> = {}) => row({ decision: 'land_change', result: 'merged', evidence: ev, ...o })
  test('trail land_change rows: unsuperseded, merged, same number, only the unit repos', () => {
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: '5' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 6 })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: '05' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { is_superseded: true })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { result: 'failed' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { decision: 'change_gate' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [row({ decision: 'land_change', result: 'merged' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [row({ decision: 'land_change', result: 'merged', evidence: bad<null>('x') })])).toBe(false)
    expect(isUnitMerged(unit, {}, [null, undefined, merge({ change_id: 5 })])).toBe(true)
    expect(isUnitMerged(unit, {}, bad<TrailDecision[]>({ 0: merge({ change_id: 5 }) }))).toBe(false)
    expect(isUnitMerged(unit, {}, null)).toBe(false)
  })
  test('trail rows naming a repository must name the unit repository', () => {
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, repo: ' Acme/API ' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, repo: 'acme/web' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, repo: 'not a slug' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, url: ' https://github.com/ACME/api/pull/5 ' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, url: 'https://github.com/acme/web/pull/5' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, url: 'http://github.com/acme/web/pull/5' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { repo_slug: 'Acme-API' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { repo_slug: 'acme-web' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5 }, { repo_slug: '  ' })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, repo: 7 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, url: 7 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [merge({ change_id: 5, repo: 'acme/api' }, { repo_slug: 'other-x' })])).toBe(false)
    // A repo-less unit has no spellings: any named repository disqualifies the row.
    expect(isUnitMerged({ number: 5 }, {}, [merge({ change_id: 5, repo: 'acme/api' })])).toBe(false)
    expect(isUnitMerged({ number: 5 }, {}, [merge({ change_id: 5 })])).toBe(true)
  })
  test('historical read-only merge_pr rows settle by positive integer change_id / pr_number only', () => {
    const legacy = (ev: Record<string, string | number | boolean | null>, o: Partial<TrailDecision> = {}) =>
      row({ decision: 'merge_pr', result: 'merged', evidence: ev, ...o })
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: 5, pr_number: 6 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: null, pr_number: 5 })])).toBe(false)
    for (const bad of ['5', 0, -5, 5.5, true, 'feat/x']) expect(isUnitMerged(unit, {}, [legacy({ pr_number: bad })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: '5' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { is_superseded: true })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { result: 'refused' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/web' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/api' })])).toBe(true)
    // canonical land_change never falls back to pr_number; other decisions never settle
    expect(isUnitMerged(unit, {}, [merge({ pr_number: 5 })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { decision: 'publish_pr' })])).toBe(false)
  })
})

describe('computeUnitRounds', () => {
  test('empty and non-array inputs have no rounds', () => {
    expect(computeUnitRounds([])).toEqual([])
    expect(computeUnitRounds(null)).toEqual([])
    expect(computeUnitRounds(bad<Card[]>('x'))).toEqual([])
    expect(computeUnitRounds([null, undefined])).toEqual([])
  })
  test('verify-only cards form one Round 1 in chronological order', () => {
    const a = C({ id: 'a', phase: 'verify-diff', created_at: 2 })
    const b = C({ id: 'b', phase: 'verify-blackbox', created_at: 1 })
    const c = C({ id: 'c', phase: 'verify-blackbox' })
    expect(computeUnitRounds([a, null, b, c])).toEqual([{ index: 0, label: 'Round 1', implCard: null, verifyCards: [c, b, a], cards: [c, b, a] }])
  })
  test('each implement card opens a round; verify cards join linked or preceding builds', () => {
    const i1 = C({ id: 'i1', phase: 'implement', created_at: 10 })
    const i2 = C({ id: 'i2', phase: 'implement', created_at: 20 })
    const i3 = C({ id: 'i3', phase: 'implement', created_at: 30 })
    const early = C({ id: 'e', phase: 'verify-diff', created_at: 5 })
    const atI2 = C({ id: 'v2', phase: 'verify-diff', created_at: 20 })
    const late = C({ id: 'v3', phase: 'verify-blackbox', created_at: 40 })
    const linked = C({ id: 'l', phase: 'verify-diff', created_at: 40, parents: ['i1', 'zz'] })
    const multi = C({ id: 'm', phase: 'verify-diff', created_at: 1, parents: ['i2', 'i1'] })
    const rounds = computeUnitRounds([late, i3, linked, atI2, early, i2, multi, i1])
    expect(rounds.map(r => [r.index, r.label, r.implCard?.id, ids(r.verifyCards), ids(r.cards)])).toEqual([
      [0, 'Round 1', 'i1', ['e', 'l'], ['i1', 'e', 'l']],
      [1, 'Retry 1', 'i2', ['m', 'v2'], ['i2', 'm', 'v2']],
      [2, 'Retry 2', 'i3', ['v3'], ['i3', 'v3']]
    ])
  })
  test('a verify card with unknown parents falls back to created_at', () => {
    const i1 = C({ id: 'i1', phase: 'implement', created_at: 1 })
    const i2 = C({ id: 'i2', phase: 'implement', created_at: 3 })
    const v = C({ id: 'v', phase: 'verify-diff', created_at: 2, parents: ['nope'] })
    const w = C({ id: 'w', phase: 'verify-diff', parents: bad<string[]>('i2') })
    expect(computeUnitRounds([i1, i2, v, w]).map(r => ids(r.verifyCards))).toEqual([['w', 'v'], []])
  })
  test('property: rounds partition the cards and count the builds', () => {
    const arb = fc.array(fc.record({ impl: fc.boolean(), at: fc.integer({ min: 0, max: 9 }) }), { maxLength: 8 })
    fc.assert(fc.property(arb, specs => {
      const cards = specs.map((s, i) => C({ id: `c${i}`, phase: s.impl ? 'implement' : 'verify-diff', created_at: s.at }))
      const rounds = computeUnitRounds(cards)
      const nImpl = specs.filter(s => s.impl).length
      expect(rounds.length).toBe(nImpl || (cards.length ? 1 : 0))
      expect(rounds.flatMap(r => r.cards).length).toBe(cards.length)
      rounds.forEach((r, i) => expect(r.label).toBe(i ? `Retry ${i}` : 'Round 1'))
    }), FC)
  })
})

describe('activeVerifyLanes / mergedVerifyFallback', () => {
  test('the newest card of each phase governs, with its panel peers', () => {
    expect(activeVerifyLanes(null)).toEqual({ 'verify-code': [], 'verify-behavior': [] })
    expect(activeVerifyLanes({ verifyCards: 'x' })).toEqual({ 'verify-code': [], 'verify-behavior': [] })
    const old = C({ id: 'o', phase: 'verify-diff', created_at: 1 })
    const p1 = C({ id: 'p1', phase: 'verify-code', created_at: 2, panel_id: 'P' })
    const p2 = C({ id: 'p2', phase: 'verify-code', created_at: 3, panel_id: 'P' })
    const oldPanel = C({ id: 'q', phase: 'verify-blackbox', created_at: 1, panel_id: 'Q' })
    const bb = C({ id: 'b', phase: 'verify-behavior', created_at: 2 })
    const lanes = activeVerifyLanes({ verifyCards: [old, null, p1, p2, oldPanel, bb, C({ id: 'i', phase: 'implement', created_at: 9 })] })
    expect({ d: ids(lanes['verify-code']), b: ids(lanes['verify-behavior']) }).toEqual({ d: ['p1', 'p2'], b: ['b'] })
  })
  const r = (verifyCards: Card[]) => ({ verifyCards, cards: verifyCards })
  const pass = (id: string, extra: Partial<Card> = {}) => C({ id, phase: 'verify-diff', status: 'done', verdict: 'pass', ...extra })
  test('reads the latest earlier round that ran the phase; the newest round is skipped', () => {
    expect(mergedVerifyFallback(null, 'verify-code', null)).toBe('pending')
    expect(mergedVerifyFallback([r([pass('a')])], 'verify-code', null)).toBe('pending')
    expect(mergedVerifyFallback([r([pass('a')]), r([])], 'verify-code', null)).toBe('done')
    expect(mergedVerifyFallback([r([pass('a')]), r([])], 'verify-behavior', null)).toBe('pending')
    expect(mergedVerifyFallback([r([pass('a')]), r([]), r([])], 'verify-code', null)).toBe('done')
    expect(mergedVerifyFallback([r([pass('a')]), r([pass('b', { verdict: 'reject' })]), r([])], 'verify-code', null)).toBe('pending')
    expect(mergedVerifyFallback([r([pass('b', { verdict: 'reject' })]), r([pass('a')]), r([])], 'verify-code', null)).toBe('done')
    expect(mergedVerifyFallback([r([pass('a', { verdict: null })]), r([])], 'verify-code', null)).toBe('pending')
    expect(mergedVerifyFallback([r([pass('a', { status: 'running' })]), r([])], 'verify-code', null)).toBe('pending')
    // A superseded non-panel reject still never reads as a pass.
    expect(mergedVerifyFallback([{ verifyCards: [pass('a', { verdict: 'reject' })], cards: [pass('a', { verdict: 'reject' }), C({ id: 'z', phase: 'implement', created_at: 9 })] }, r([])], 'verify-code', null)).toBe('pending')
    // Supersession is judged against the round's own `cards`.
    const lane = pass('a', { verdict: 'reject', panel_id: 'P' })
    const P = [panel('P', 'pass')]
    expect(mergedVerifyFallback([{ verifyCards: [lane], cards: [lane, C({ id: 'z', phase: 'implement', created_at: 9 })] }, r([])], 'verify-code', P)).toBe('done')
    expect(mergedVerifyFallback([{ verifyCards: [lane], cards: [lane] }, r([])], 'verify-code', P)).toBe('pending')
  })
  test('panel lanes read their panel consensus', () => {
    const lanes = [pass('a', { panel_id: 'P', verdict: 'reject' }), pass('b', { panel_id: 'P' })]
    const plain = [pass('a', { panel_id: 'P', verdict: null }), pass('b', { panel_id: 'P' })]
    expect(mergedVerifyFallback([r(plain), r([])], 'verify-code', [panel('P', 'pass')])).toBe('done')
    expect(mergedVerifyFallback([r(plain), r([])], 'verify-code', [panel('P', 'reject')])).toBe('pending')
    expect(mergedVerifyFallback([r(plain), r([])], 'verify-code', null)).toBe('pending')
    expect(mergedVerifyFallback([r(lanes), r([])], 'verify-code', [panel('P', 'pass')])).toBe('pending')
  })
})

describe('computeUnitFlow', () => {
  const EMPTY: UnitFlow = { impl: 'pending', diff: 'pending', bb: 'pending', gate: { label: 'Merge Gate', state: 'pending' }, fixLoop: { count: 0, max: null, state: 'hidden' }, checks: null, retry: null }
  const ck = (o: Partial<UnitChecks>): UnitChecks => ({ status: 'pass', fastPath: false, blocked: false, ...o }) as UnitChecks
  test('an empty unit is all pending', () => {
    expect(computeUnitFlow(null, null, false, null)).toEqual(EMPTY)
    expect(computeUnitFlow({ cards: bad<Card[]>('x'), rounds: bad<UnitRound[]>('y') }, null, false, 3)).toEqual({ ...EMPTY, fixLoop: { count: 0, max: 3, state: 'hidden' } })
    expect(computeUnitFlow({}, null, 0, 0, bad<UnitChecks>('fail'))).toEqual(EMPTY)
  })
  const impl = (o: Partial<Card> = {}) => C({ id: 'i', phase: 'implement', status: 'done', created_at: 1, ...o })
  const vd = (o: Partial<Card> = {}) => C({ id: 'd', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, ...o })
  const vb = (o: Partial<Card> = {}) => C({ id: 'b', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 3, ...o })
  const node = (c: Card, panels: PublishPanel[] | null = null) => computeUnitFlow({ cards: [impl(), c] }, panels, false, null).diff
  test('lane activity, worst first', () => {
    expect(computeUnitFlow({ cards: [impl(), vd(), vb({ status: 'running', verdict: null })] }, null, false, null)).toEqual({ ...EMPTY, impl: 'done', diff: 'done', bb: 'running' })
    expect(node(vd({ status: 'blocked', block_kind: 'needs_input', verdict: 'reject' }))).toBe('needs_input')
    expect(node(vd({ status: 'blocked' }))).toBe('attention')
    expect(node(vd({ status: 'triage' }))).toBe('attention')
    expect(node(vd({ verdict: 'reject' }))).toBe('attention')
    expect(node(vd({ verdict: 'inconclusive', status: 'running' }))).toBe('needs_input')
    expect(node(vd({ verdict: null, status: 'running' }))).toBe('running')
    expect(node(vd({ verdict: null, status: 'todo' }))).toBe('queued')
    expect(node(vd({ verdict: null, status: null }))).toBe('queued')
    expect(node(vd({ verdict: null }))).toBe('done')
    expect(computeUnitFlow({ cards: [impl({ status: 'running' })] }, null, false, null).impl).toBe('running')
    expect(computeUnitFlow({ cards: [impl({ verdict: 'reject' })] }, null, false, null).impl).toBe('attention')
    expect(computeUnitFlow({ cards: [impl({ id: 'a', status: 'blocked' }), impl({ id: 'z', created_at: 1 })] }, null, false, null).impl).toBe('done')
  })
  test('a superseded reject inside explicit rounds reads done', () => {
    const d = vd({ verdict: 'reject' })
    const later = impl({ id: 'j', created_at: 9 })
    const rounds: UnitRound[] = [{ index: 0, label: 'Round 1', implCard: null, verifyCards: [d], cards: [d] }]
    expect(computeUnitFlow({ cards: [d, later], rounds }, null, false, null).diff).toBe('done')
    expect(computeUnitFlow({ cards: [d], rounds }, null, false, null).diff).toBe('attention')
  })
  test('panel lanes resolve on the panel consensus; a missing panel fails closed', () => {
    const p = vd({ panel_id: 'P' })
    expect(node(p, [panel('P', 'pass')])).toBe('done')
    expect(node(p, [panel('P', 'reject')])).toBe('attention')
    expect(node(p, [panel('P', 'inconclusive')])).toBe('needs_input')
    expect(node(p, [panel('P', 'pending')])).toBe('pending')
    expect(node(p, [panel('P', 'toString')])).toBe('pending')
    expect(node(p, [panel('P', null)])).toBe('pending')
    expect(node(p, [bad<PublishPanel>(null), panel('Q', 'pass')])).toBe('pending')
    expect(node(p, bad<PublishPanel[]>({ P: panel('P', 'pass') }))).toBe('pending')
  })
  test('retries: fix loop, retry rail and its source', () => {
    const i1 = impl({ id: 'i1' })
    const d1 = vd({ verdict: 'reject', created_at: 2 })
    const i2 = impl({ id: 'i2', status: 'todo', created_at: 5 })
    const i3 = impl({ id: 'i3', status: 'todo', created_at: 6 })
    expect(computeUnitFlow({ cards: [i1, d1, i2] }, null, false, 3)).toEqual({ ...EMPTY, impl: 'queued', fixLoop: { count: 1, max: 3, state: 'active' }, retry: { n: 1, max: 3, state: 'active', from: 'verify' } })
    expect(computeUnitFlow({ cards: [i1, i2, i3] }, null, false, 2.5).retry).toEqual({ n: 2, max: null, state: 'active', from: 'verify' })
    const fail = ck({ status: 'fail', blocked: true })
    expect(computeUnitFlow({ cards: [i1, i2] }, null, false, null, fail)).toEqual({ ...EMPTY, impl: 'queued', diff: 'held', bb: 'held', fixLoop: { count: 1, max: null, state: 'active' }, checks: 'fail', retry: { n: 1, max: null, state: 'active', from: 'checks' } })
    expect(computeUnitFlow({ cards: [i1, d1, i2] }, null, false, null, fail).retry?.from).toBe('verify')
    expect(computeUnitFlow({ cards: [i1, i2], isComplete: true }, null, false, null).fixLoop.state).toBe('muted')
  })
  test('Mechanical Verification holds lane-less checks and earns the Behavior fast-path', () => {
    expect(computeUnitFlow({ cards: [impl()] }, null, false, null, ck({ fastPath: true }))).toEqual({ ...EMPTY, impl: 'done', bb: 'fast', checks: 'pass' })
    expect(computeUnitFlow({ cards: [impl(), vb()] }, null, false, null, ck({ fastPath: true })).bb).toBe('done')
    expect(computeUnitFlow({ cards: [impl(), vd()] }, null, false, null, ck({ status: 'pending', blocked: true }))).toEqual({ ...EMPTY, impl: 'done', diff: 'done', bb: 'held', checks: 'pending' })
  })
  test('a merged unit falls back to the round that verified it', () => {
    const i2 = impl({ id: 'i2', created_at: 9 })
    const flow = computeUnitFlow({ cards: [impl(), vd(), vb({ verdict: 'reject' }), i2] }, null, true, 4, ck({ status: 'fail', blocked: true }))
    expect(flow).toEqual({ impl: 'done', diff: 'done', bb: 'pending', gate: { label: 'Merged', state: 'merged' }, fixLoop: { count: 1, max: 4, state: 'muted' }, checks: 'fail', retry: { n: 1, max: 4, state: 'muted', from: 'verify' } })
  })
  test('local units gate on Publish', () => {
    const cards = [impl(), vd({ panel_id: 'P' }), vb()]
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards }, [panel('P', 'pass')], false, null).gate).toEqual({ label: 'Publish', state: 'ready' })
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards }, [panel('P', 'pending')], false, null).gate).toEqual({ label: 'Publish', state: 'pending' })
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards: [impl(), vd(), vb({ panel_id: 'Q' })] }, [], false, null).gate.state).toBe('pending')
    expect(computeUnitFlow({ kind: 'local', publishReady: false, cards }, [panel('P', 'pass')], false, null).gate.state).toBe('pending')
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards }, [panel('P', 'pass')], false, null, ck({ blocked: true })).gate.state).toBe('pending')
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards }, [panel('P', 'pass')], false, null, ck({})).gate.state).toBe('ready')
    expect(computeUnitFlow({ kind: 'pr', publishReady: true, cards }, [panel('P', 'pass')], false, null).gate).toEqual({ label: 'Merge Gate', state: 'pending' })
  })
  test('flowHasRunningNode', () => {
    expect(flowHasRunningNode(null)).toBe(false)
    expect(flowHasRunningNode(undefined)).toBe(false)
    expect(flowHasRunningNode(EMPTY)).toBe(false)
    expect(flowHasRunningNode({ ...EMPTY, impl: 'running' })).toBe(true)
    expect(flowHasRunningNode({ ...EMPTY, diff: 'running' })).toBe(true)
    expect(flowHasRunningNode({ ...EMPTY, bb: 'running' })).toBe(true)
    expect(flowHasRunningNode({ ...EMPTY, gate: { label: 'x', state: 'running' } })).toBe(false)
  })
})

describe('partitionWorkstreamUnits', () => {
  const PR = { repo: 'Acme/API', number: 7, url: 'https://github.com/Acme/API/pull/7' }
  const def = C({ id: 'def', phase: 'define', status: 'done', created_at: 1 })
  const i1 = C({ id: 'i1', phase: 'implement', status: 'done', created_at: 2, pr: PR, change: { forge: 'github', change_id: 7, url: PR.url }, title: '[impl] Add thing' })
  const vd = (o: Partial<Card> = {}) => C({ id: 'vd', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 3, parents: ['i1'], ...o })
  const vb = (o: Partial<Card> = {}) => C({ id: 'vb', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 4, parents: ['i1'], ...o })
  const unitOf = (cards: Card[], meta: unknown = {}, panels: PublishPanel[] | null = null, trail: TrailDecision[] | null = []) => {
    const p = partitionWorkstreamUnits(cards, null, meta, trail, panels)
    return p.units[0] as Unit
  }
  const statusOf = (u: Unit) => [u.state, u.tone, u.badge, u.word, u.isComplete]
  test('empty and malformed workstreams', () => {
    const empty = { sharedCards: [], sharedVisible: [], framing: { define: null, design: null, defaultOpen: true }, units: [], prs: [], summary: [], summaryText: '', maxFixRounds: null }
    expect(partitionWorkstreamUnits([], [], {}, [], null)).toEqual(empty)
    expect(partitionWorkstreamUnits(null, null, null, null, null)).toEqual(empty)
    expect(partitionWorkstreamUnits(bad<Card[]>('x'), null, { max_retries: 0, max_fix_rounds: 4 }, null, null)).toEqual(empty)
    expect([partitionWorkstreamUnits([null], null, { max_fix_rounds: 2 }, null, null), partitionWorkstreamUnits([null], null, { max_retries: null, max_fix_rounds: 4 }, null, null)]).toEqual([{ ...empty, maxFixRounds: 2 }, empty])
  })
  test('one verified PR unit', () => {
    const cards = [vb(), def, vd(), i1]
    const p = partitionWorkstreamUnits(cards, [vd(), def], {}, [], null)
    const u = p.units[0] as Unit
    expect(p.sharedCards).toEqual([def])
    expect(p.sharedVisible).toEqual([def])
    expect(p.framing).toEqual({ define: 'done', design: 'skipped', defaultOpen: false })
    expect(p.units.length).toBe(1)
    const { flow, rounds, cards: uc, visible, firstAt, checks, ...rest } = u
    expect(rest).toEqual({ key: 'pr:acme/api#7', kind: 'pr', number: 7, repo: 'Acme/API', url: PR.url, branch: null, title: 'Add thing', fixRounds: 0, maxFixRounds: null, merged: false, publishReady: false, publishIds: [], panelHold: null, activePanelIds: [], state: 'done', tone: 'ok', badge: 'Passed', word: 'passed', isComplete: true })
    expect(ids(uc)).toEqual(['i1', 'vd', 'vb'])
    expect(visible).toEqual([])
    expect(firstAt).toBe(i1)
    expect(checks).toBeNull()
    expect(rounds.map(r => r.label)).toEqual(['Round 1'])
    expect(flow).toEqual({ impl: 'done', diff: 'done', bb: 'done', gate: { label: 'Merge Gate', state: 'pending' }, fixLoop: { count: 0, max: null, state: 'hidden' }, checks: null, retry: null })
    expect(p.prs).toEqual([{ key: 'pr:acme/api#7', number: 7, repo: 'Acme/API', url: PR.url, state: 'open', fixRounds: 0, words: 'open' }])
    expect(p.summary).toEqual([{ text: '1 PR' }])
    expect(p.summaryText).toBe('1 PR')
    expect(p.maxFixRounds).toBeNull()
    // Every card is visible when no visible list is given.
    expect(ids(partitionWorkstreamUnits(cards, null, {}, [], null).units[0]?.visible ?? [])).toEqual(['i1', 'vd', 'vb'])
  })
  test('pre-verify: a finished Build alone reads Queued, Verifying while live checks run, never Passed', () => {
    const LIVE = { target_mode: 'pr', pr_number: 7, repo_slug: 'acme-api', live: true, status: 'running', ok: false, harness_present: true, ts: '2027-01-01T00:00:00Z', started_at: '2027-01-01T00:00:00Z', mechanical_checks: 'running', formal_spec: 'queued', ci_gate: { status: 'queued' }, gate_loosening: false }
    const pre = unitOf([i1])
    expect(statusOf(pre)).toEqual(['queued', undefined, 'Queued', 'awaiting verify', false])
    expect(pre.checks).toBeNull()
    const live = unitOf([i1], { mechanical_verifications: [LIVE] })
    expect(statusOf(live)).toEqual(['running', 'info', 'Verifying', 'running mechanical verification', false])
    expect([live.checks?.live, live.checks?.status, live.checks?.blocked, live.flow.diff, live.flow.bb]).toEqual([true, 'running', false, 'pending', 'pending'])
    // a merged unit stays Merged even with a stale live entry; verified units still pass
    expect(statusOf(unitOf([i1], { merged_prs: [7], mechanical_verifications: [LIVE] }))).toEqual(['merged', 'ok', 'Merged', 'merged', true])
    // ...and its workstream stays completed (never reopened as active by the stale live gate)
    expect(effectiveWsState([i1], { merged_prs: [7], mechanical_verifications: [LIVE] }, [])).toBe('completed')
    expect(effectiveWsState([i1], { merged_prs: [8], mechanical_verifications: [LIVE] }, [])).toBe('active')
    expect(statusOf(unitOf([i1, vd(), vb()]))).toEqual(['done', 'ok', 'Passed', 'passed', true])
    expect(statusOf(unitOf([i1, vd()]))).toEqual(['done', 'ok', 'Passed', 'passed', true])
    // a non-live `running` status fails closed to a held pending receipt, never Verifying
    const notLive = unitOf([i1], { mechanical_verifications: [{ ...LIVE, live: false }] })
    expect([notLive.checks?.live, notLive.checks?.status, notLive.badge]).toEqual([false, 'pending', 'Waiting on CI'])
    // verify cards of an older round do not verify the new Retry round; its Retry rail stays active
    const i2 = C({ id: 'i2', phase: 'implement', status: 'done', created_at: 9, pr: PR, parents: ['i1'] })
    const retry = unitOf([i1, vd({ verdict: 'reject' }), i2])
    expect(statusOf(retry)).toEqual(['queued', undefined, 'Queued', 'awaiting verify', false])
    expect([retry.flow.fixLoop.state, retry.flow.retry?.state]).toEqual(['active', 'active'])
    // a running live check on an otherwise passing unit keeps it incomplete; a pending panel reads Verifying
    expect(statusOf(unitOf([i1, vd(), vb()], { mechanical_verifications: [LIVE] }))).toEqual(['running', 'info', 'Verifying', 'running mechanical verification', false])
    expect(unitOf([i1, vd({ panel_id: 'P' })], { mechanical_verifications: [LIVE] }, [panel('P', 'pending')]).badge).toBe('Verifying')
    expect(unitOf([i1, vd({ panel_id: 'P' })], {}, [panel('P', 'pending')]).badge).toBe('Pending')
    // a running card still wins over a live check
    expect(unitOf([C({ ...i1, status: 'running' })], { mechanical_verifications: [LIVE] }).badge).toBe('Building')
  })
  test('merged, rejected, retried and running PR units', () => {
    const merged = partitionWorkstreamUnits([i1, vd(), vb()], null, { merged_prs: [7], max_retries: 3 }, [], null)
    expect(statusOf(merged.units[0] as Unit)).toEqual(['merged', 'ok', 'Merged', 'merged', true])
    expect(merged.prs[0]?.words).toBe('merged')
    expect(merged.summary).toEqual([{ text: '1 PR' }, { text: '1 merged', tone: 'done' }])
    expect(merged.maxFixRounds).toBe(3)
    expect(merged.units[0]?.flow.gate.state).toBe('merged')
    const rej = partitionWorkstreamUnits([i1, vd({ verdict: 'reject' }), vb()], null, {}, [], null)
    expect(statusOf(rej.units[0] as Unit)).toEqual(['attention', 'bad', 'Rejected', 'rejected', false])
    expect(rej.prs[0]?.words).toBe('rejected')
    expect(rej.summaryText).toBe('1 PR · 1 need action')
    expect(rej.summary[1]).toEqual({ text: '1 need action', tone: 'attention' })
    const blocked = unitOf([i1, vd({ status: 'blocked', verdict: null }), vb()])
    expect(statusOf(blocked)).toEqual(['attention', 'bad', 'Blocked', 'blocked', false])
    const inc = unitOf([i1, vd({ verdict: 'inconclusive' }), vb()])
    expect(statusOf(inc)).toEqual(['attention', 'warn', 'Inconclusive', 'inconclusive', false])
    const ni = partitionWorkstreamUnits([i1, vd({ status: 'blocked', block_kind: 'needs_input', verdict: 'reject' })], null, {}, [], null)
    expect(statusOf(ni.units[0] as Unit)).toEqual(['needs_input', 'warn', 'Needs reply', 'needs your reply', false])
    expect(ni.prs[0]?.state).toBe('open')
    const i2 = C({ id: 'i2', phase: 'implement', status: 'running', created_at: 9, pr: { repo: 'acme/api', number: 7 } })
    const retry = partitionWorkstreamUnits([i1, vd({ verdict: 'reject' }), vb(), i2], null, { max_retries: 2, max_fix_rounds: 9 }, [], null)
    const ru = retry.units[0] as Unit
    expect(statusOf(ru)).toEqual(['running', 'info', 'Building', 'building', false])
    expect([ru.fixRounds, ru.maxFixRounds, ru.rounds.length]).toEqual([1, 2, 2])
    expect(retry.prs[0]).toEqual({ key: 'pr:acme/api#7', number: 7, repo: 'Acme/API', url: PR.url, state: 'running', fixRounds: 1, words: 'running · Retry 1' })
    expect(retry.summary).toEqual([{ text: '1 PR' }, { text: '1 active' }])
    const verifying = unitOf([i1, vd({ status: 'running', verdict: null }), vb({ status: 'todo', verdict: null })])
    expect(statusOf(verifying)).toEqual(['running', 'info', 'Verifying', 'verifying', false])
    const queued = unitOf([i1, vd({ status: 'todo', verdict: null })])
    expect(statusOf(queued)).toEqual(['queued', undefined, 'Queued', 'queued', false])
  })
  test('the PR url is the first safe one and the title falls back to the first card', () => {
    const v = C({ id: 'v', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 1, title: '[x] Check it', pr: { repo: 'a/b', number: 3 }, change: { change_id: 3, url: 'javascript:alert(1)' } })
    const w = C({ id: 'w', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 2, pr: { repo: 'A/B', number: 3 }, change: { change_id: 3, url: 'https://x/2' } })
    const u = unitOf([v, w])
    expect([u.key, u.kind, u.number, u.repo, u.url, u.title, u.firstAt?.id]).toEqual(['pr:a/b#3', 'pr', 3, 'a/b', 'https://x/2', 'Check it', 'v'])
    const t = unitOf([C({ id: 'v', phase: 'verify-diff', pr: { number: 3 }, title: 'holdout scenario' })])
    expect([t.repo, t.url, t.title]).toEqual(['', null, ''])
  })
  const gate = (o: Record<string, unknown>) => ({ target_mode: 'pr', pr_number: 7, repo: 'acme/api', harness_present: true, mechanical_checks: 'pass', ...o })
  test('Mechanical Verification holds an otherwise passing unit', () => {
    const fail = unitOf([i1, vd(), vb()], { mechanical_verifications: [gate({ status: 'fail' })] })
    expect(statusOf(fail)).toEqual(['attention', 'bad', 'Blocked', 'mechanical verification blocked', false])
    expect([fail.checks?.status, fail.flow.checks]).toEqual(['fail', 'fail'])
    const pend = partitionWorkstreamUnits([i1, vd(), vb()], null, { mechanical_verifications: [gate({ status: 'pending' })] }, [], null)
    expect(statusOf(pend.units[0] as Unit)).toEqual(['gate_wait', 'warn', 'Waiting on CI', 'waiting on GitHub CI', false])
    expect(pend.summaryText).toBe('1 PR · 1 active')
    const ok = unitOf([i1, vd(), vb()], { mechanical_verifications: [gate({ status: 'pass' })] })
    expect(statusOf(ok)).toEqual(['done', 'ok', 'Passed', 'passed', true])
    const mergedFail = unitOf([i1, vd(), vb()], { merged_prs: [7], mechanical_verifications: [gate({ status: 'fail' })] })
    expect(statusOf(mergedFail)).toEqual(['merged', 'ok', 'Merged', 'merged', true])
    expect(unitOf([i1, vd(), vb()], { mechanical_verifications: [gate({ status: 'fail', repo: 'acme/web' })] }).checks).toBeNull()
  })
  test('Mechanical Verification alone lifts an all-done workstream: fail needs action, pending stays active', () => {
    const only = [i1]
    const lifted = (meta: unknown) => effectiveWsState(only, meta, [])
    expect(wsState(only)).toBe('completed')
    expect(lifted({ mechanical_verifications: [gate({ status: 'fail' })] })).toBe('attention')
    expect(lifted({ mechanical_verifications: [gate({ status: 'pending' })] })).toBe('active')
    // A Build-only round awaits verification (pre-verify `Queued`): it stays active until verified or merged.
    for (const meta of [{}, { mechanical_verifications: [gate({ status: 'pass' })] }]) {
      expect(lifted(meta)).toBe('active')
      expect(effectiveWsState([i1, vd(), vb()], meta, [])).toBe('completed')
    }
    expect(lifted({ merged_prs: [7], mechanical_verifications: [gate({ status: 'fail' })] })).toBe('completed')
    // A workstream that is not all done keeps its card-derived state.
    const running = [C({ ...i1, status: 'running' })]
    expect(effectiveWsState(running, { mechanical_verifications: [gate({ status: 'fail' })] }, [])).toBe('active')
  })
  test('panel holds rank reject > inconclusive > pending', () => {
    const cards = [i1, vd({ panel_id: 'P' }), vd({ id: 'vd2', panel_id: 'P' }), vb({ panel_id: 'Q' })]
    const hold = (p: string | null, q: string | null) => {
      const u = unitOf(cards, {}, [panel('P', p), panel('Q', q)])
      return [u.panelHold, u.state, u.tone, u.badge, u.word]
    }
    expect(unitOf(cards, {}, []).activePanelIds).toEqual(['P', 'Q'])
    expect(hold('pass', 'pass')).toEqual([null, 'done', 'ok', 'Passed', 'passed'])
    expect(hold('reject', 'pass')).toEqual(['reject', 'attention', 'bad', 'Rejected', 'panel rejected'])
    expect(hold('inconclusive', 'reject')).toEqual(['reject', 'attention', 'bad', 'Rejected', 'panel rejected'])
    expect(hold('reject', 'inconclusive')).toEqual(['reject', 'attention', 'bad', 'Rejected', 'panel rejected'])
    expect(hold('pass', 'inconclusive')).toEqual(['inconclusive', 'attention', 'warn', 'Inconclusive', 'panel inconclusive'])
    expect(hold('pending', 'inconclusive')).toEqual(['inconclusive', 'attention', 'warn', 'Inconclusive', 'panel inconclusive'])
    expect(hold('inconclusive', 'pending')).toEqual(['inconclusive', 'attention', 'warn', 'Inconclusive', 'panel inconclusive'])
    expect(hold('pass', 'weird')).toEqual(['pending', 'queued', undefined, 'Pending', 'panel consensus pending'])
    expect(hold('pass', 'toString')).toEqual(['pending', 'queued', undefined, 'Pending', 'panel consensus pending'])
    expect(hold('pass', null)).toEqual(['pending', 'queued', undefined, 'Pending', 'panel consensus pending'])
    expect(unitOf(cards, {}, null).panelHold).toBe('pending')
    expect(unitOf(cards, {}, [bad<PublishPanel>(null)]).panelHold).toBe('pending')
    const rejUnit = partitionWorkstreamUnits(cards, null, {}, [], [panel('P', 'reject'), panel('Q', 'pass')])
    expect(rejUnit.prs[0]?.state).toBe('reject')
    expect(rejUnit.units[0]?.isComplete).toBe(false)
    const merged = unitOf(cards, { merged_prs: [7] }, [panel('P', 'reject')])
    expect([merged.panelHold, merged.state]).toEqual([null, 'merged'])
    // A running lane outranks a pending panel.
    const running = unitOf([i1, vd({ panel_id: 'P', status: 'running', verdict: null })], {}, [])
    expect([running.panelHold, running.state]).toEqual(['pending', 'running'])
  })
  const LT = { repo: 'acme/api', branch: 'feat/x', head_sha: SHA }
  const il = C({ id: 'il', phase: 'implement', status: 'done', created_at: 1, local_target: LT, title: 'Local' })
  const lv = (id: string, phase: string, o: Partial<Card> = {}) => C({ id, phase, status: 'done', verdict: 'pass', created_at: 2, local_target: LT, ...o })
  test('a locally verified branch is ready to publish', () => {
    const p = partitionWorkstreamUnits([il, lv('ld', 'verify-diff'), lv('lb', 'verify-blackbox')], null, {}, [], null)
    const u = p.units[0] as Unit
    expect([u.key, u.kind, u.branch, u.number, u.repo, u.url, u.publishIds, u.publishReady]).toEqual(['local:feat/x', 'local', 'feat/x', null, '', null, ['il'], true])
    expect(statusOf(u)).toEqual(['human', 'info', 'Ready', 'ready to publish', false])
    expect(u.flow.gate).toEqual({ label: 'Publish', state: 'ready' })
    expect(p.prs).toEqual([])
    expect(p.summary).toEqual([{ text: '1 local branch' }, { text: 'verified' }])
    const unverified = unitOf([il, lv('ld', 'verify-diff')])
    expect([unverified.publishIds, unverified.state]).toEqual([[], 'done'])
    const pending = unitOf([il, lv('ld', 'verify-diff'), lv('lb', 'verify-blackbox')], { mechanical_verifications: [{ target_mode: 'local', branch: 'feat/x', repo: 'acme/api', status: 'pending', harness_present: true }] })
    expect([pending.state, pending.checks?.status, pending.flow.gate.state]).toEqual(['human', 'pending', 'pending'])
  })
  test('pre-PR, unlinked, multiple units and summaries', () => {
    const pre = C({ id: 'pre', phase: 'implement', status: 'running', created_at: 5 })
    const un = C({ id: 'un', phase: 'verify-diff', status: 'todo', created_at: 6 })
    const l2 = C({ id: 'l2', phase: 'implement', status: 'blocked', created_at: 7, local_target: { branch: 'b2' } })
    const z = C({ id: 'z', phase: 'implement', status: 'done', created_at: 8, pr: { repo: 'z/z', number: 3 } })
    const a = C({ id: 'a', phase: 'implement', status: 'done', created_at: 9, pr: { repo: 'a/a', number: 3 } })
    const b = C({ id: 'b', phase: 'implement', status: 'done', created_at: 10, pr: { repo: 'b/b', number: 1 } })
    const p = partitionWorkstreamUnits([b, a, z, l2, un, pre, il, lv('ld', 'verify-diff'), lv('lb', 'verify-blackbox')], null, {}, [], null)
    expect(p.units.map(u => [u.key, u.kind, u.state])).toEqual([
      ['local:feat/x', 'local', 'human'], ['card:pre', 'card', 'running'], ['unlinked', 'unlinked', 'queued'], ['local:b2', 'local', 'attention'],
      ['pr:z/z#3', 'pr', 'queued'], ['pr:a/a#3', 'pr', 'queued'], ['pr:b/b#1', 'pr', 'queued']
    ])
    expect(p.prs.map(c => c.key)).toEqual(['pr:b/b#1', 'pr:a/a#3', 'pr:z/z#3'])
    expect(p.summaryText).toBe('3 PRs · 2 local · 2 pre-PR · 5 active · 1 need action · 1 ready')
    expect(p.framing).toEqual({ define: null, design: null, defaultOpen: false })
    expect(unitAria(p.units[1] as Unit)).toBe('Pre-PR unit, untitled, building')
  })
  test('framing steps of a workstream without units', () => {
    const framing = (cards: Card[], trail: TrailDecision[] | null = []) => {
      const p = partitionWorkstreamUnits(cards, null, {}, trail, null)
      return [p.framing, p.summary]
    }
    expect(framing([def])).toEqual([{ define: 'done', design: null, defaultOpen: true }, [{ text: 'Define done', tone: 'done' }]])
    expect(framing([C({ id: 'd', phase: 'define', status: 'running' })])).toEqual([{ define: 'running', design: null, defaultOpen: true }, [{ text: 'Define running', tone: undefined }]])
    expect(framing([C({ id: 'd', phase: 'define', status: 'todo' })])).toEqual([{ define: 'queued', design: null, defaultOpen: true }, [{ text: 'Define queued', tone: undefined }]])
    expect(framing([C({ id: 'd', phase: 'define', status: 'blocked' })])).toEqual([{ define: 'attention', design: null, defaultOpen: true }, [{ text: 'Define needs action', tone: 'attention' }]])
    const des = C({ id: 'des', phase: 'design', status: 'done', created_at: 2 })
    expect(framing([def, des])).toEqual([{ define: 'done', design: 'awaiting', defaultOpen: true }, [{ text: 'Design awaiting', tone: 'warn' }]])
    expect(framing([def, des], null)).toEqual([{ define: 'done', design: 'done', defaultOpen: true }, [{ text: 'Define done', tone: 'done' }]])
    expect(framing([des], [row({ decision: 'approve_design', card_id: 'des' })])).toEqual([{ define: null, design: 'done', defaultOpen: true }, []])
    expect(framing([C({ id: 'des', phase: 'design', status: 'running' })])[0]).toEqual({ define: null, design: 'running', defaultOpen: true })
  })
  test('framing beside units: skipped design, busy shared cards open the strip', () => {
    const withUnit = (shared: Card[]) => partitionWorkstreamUnits([...shared, i1, vd(), vb()], null, {}, [], null).framing
    expect(withUnit([])).toEqual({ define: null, design: null, defaultOpen: false })
    expect(withUnit([C({ id: 'd', phase: 'define', status: 'running' })])).toEqual({ define: 'running', design: 'skipped', defaultOpen: true })
    expect(withUnit([C({ id: 'des', phase: 'design', status: 'done', created_at: 0 })])).toEqual({ define: null, design: 'done', defaultOpen: false })
    expect(withUnit([C({ id: 'des', phase: 'design', status: 'done', created_at: 5 })])).toEqual({ define: null, design: 'awaiting', defaultOpen: true })
  })
})

describe('status buckets', () => {
  const done = C({ id: 'd', status: 'done', verdict: 'pass' })
  const run = C({ id: 'r', status: 'running' })
  const blk = C({ id: 'b', status: 'blocked' })
  test('statusBucket / wsState / matchStatus', () => {
    expect(statusBucket(done, [done])).toBe('done')
    expect(statusBucket(run, [run])).toBe('active')
    expect(statusBucket(C({ id: 'q', status: 'todo' }), [])).toBe('active')
    expect(statusBucket(blk, [])).toBe('attention')
    expect(statusBucket(C({ id: 'x', status: 'done', verdict: 'reject', phase: 'verify-diff' }), [])).toBe('attention')
    expect(wsState([])).toBe('completed')
    expect(wsState([done])).toBe('completed')
    expect(wsState([done, run])).toBe('active')
    expect(wsState([run, blk, done])).toBe('attention')
    expect(matchStatus(run, 'all', [])).toBe(true)
    expect(matchStatus(run, 'bogus', [])).toBe(true)
    expect(matchStatus(run, 'active', [])).toBe(true)
    expect(matchStatus(run, 'done', [])).toBe(false)
    expect(matchStatus(done, 'done', [])).toBe(true)
    expect(matchStatus(blk, 'attention', [])).toBe(true)
  })
  test('statusCounts and filterCards read each card in its own workstream', () => {
    const rej = C({ id: 'x', status: 'done', verdict: 'reject', phase: 'verify-diff', workstream: 't', created_at: 1, pr: { number: 1 } })
    const fix = C({ id: 'y', status: 'done', phase: 'implement', workstream: 't', created_at: 2, pr: { number: 1 } })
    const lone = C({ id: 'z', status: 'done', verdict: 'reject', phase: 'verify-diff', created_at: 1, pr: { number: 1 } })
    const byWorkstream = new Map<string, LooseCard[]>([['t', [rej, fix]], ['', [lone]]])
    const scoped = [rej, fix, lone, run]
    expect(statusCounts(scoped, byWorkstream)).toEqual({ all: 4, active: 1, attention: 1, done: 2 })
    expect(statusCounts([], byWorkstream)).toEqual({ all: 0, active: 0, attention: 0, done: 0 })
    expect(ids(filterCards(scoped, byWorkstream, 'done', 'all'))).toEqual(['x', 'y'])
    expect(ids(filterCards(scoped, byWorkstream, 'all', 'verify'))).toEqual(['x', 'z'])
    expect(ids(filterCards(scoped, byWorkstream, 'attention', 'verify'))).toEqual(['z'])
    expect(['implement', 'build'].map(f => ids(filterCards(scoped, byWorkstream, 'all', f)))).toEqual([['y'], ['y']])
    expect(ids(filterCards([...scoped, C({ id: 'b', phase: 'verify-blackbox' })], new Map(), 'active', 'verify'))).toEqual(['b'])
  })
  test('property: Active + Needs action + Done = All', () => {
    const arb = fc.array(fc.record({ status: fc.constantFrom('done', 'running', 'blocked', 'triage', 'todo', null), verdict: fc.constantFrom('pass', 'reject', 'inconclusive', null), phase: fc.constantFrom('implement', 'verify-diff', 'define'), at: fc.nat(4) }), { maxLength: 8 })
    fc.assert(fc.property(arb, specs => {
      const cards = specs.map((s, i) => C({ id: `c${i}`, status: s.status, verdict: s.verdict, phase: s.phase, created_at: s.at, pr: { number: 1 } }))
      const n = statusCounts(cards, new Map([['', cards]]))
      expect(n.active + n.attention + n.done).toBe(n.all)
      expect(n.all).toBe(cards.length)
      for (const f of ['active', 'attention', 'done']) expect(filterCards(cards, new Map([['', cards]]), f, 'all').length).toBe(n[f as 'done'])
    }), FC)
  })
})

describe('groupWorkstreams / sortCards / cardTitle', () => {
  test('attention, then active, then completed; ties by most recent activity', () => {
    const t = (workstream: string, status: string, at: number, started?: number) => C({ id: `${workstream}${at}`, workstream, status, verdict: 'pass', created_at: at, ...(started ? { started_at: started } : {}) })
    const a = [t('acme-api-a', 'done', 1)]
    const b = [t('b', 'done', 5)]
    const c = [t('c', 'running', 1), t('c', 'done', 2, 3)]
    const d = [t('d', 'blocked', 0)]
    const e = [t('e', 'running', 4)]
    const all = [...a, ...b, ...c, ...d, ...e, t('', 'done', 9)]
    const byWorkstream = new Map<string, Card[]>([['acme-api-a', a], ['b', b], ['c', c], ['d', d], ['e', e]])
    const groups = groupWorkstreams(byWorkstream, all, ['acme/api'])
    expect(groups.map(g => [g.workstream, g.state, g.name])).toEqual([
      ['d', 'attention', { repo: null, slug: 'd' }],
      ['e', 'active', { repo: null, slug: 'e' }],
      ['c', 'active', { repo: null, slug: 'c' }],
      ['b', 'completed', { repo: null, slug: 'b' }],
      ['acme-api-a', 'completed', { repo: 'api', slug: 'a' }],
      ['', 'completed', { repo: null, slug: 'Ungrouped' }]
    ])
    expect(groups[2]?.visible).toEqual(c)
    expect(groups[5]?.wsCards).toEqual([])
    expect(groupWorkstreams(new Map(), [], [])).toEqual([])
    // Effective (unit-aware) states override the card-level state and re-sort.
    const eff = groupWorkstreams(byWorkstream, all, ['acme/api'], new Map([['b', 'attention'], ['acme-api-a', 'active']]))
    expect(eff.map(g => [g.workstream, g.state])).toEqual([['b', 'attention'], ['d', 'attention'], ['e', 'active'], ['c', 'active'], ['acme-api-a', 'active'], ['', 'completed']])
  })
  test('sortCards: attention, running, queued, rest; then phase, then age', () => {
    const cs = [
      C({ id: 'done-impl', status: 'done', phase: 'implement', created_at: 1 }),
      C({ id: 'ready', status: 'ready', phase: 'other', created_at: 1 }),
      C({ id: 'review', status: 'review', phase: 'define', created_at: 1 }),
      C({ id: 'run-late', status: 'running', phase: 'design', created_at: 9 }),
      C({ id: 'run', status: 'running', phase: 'design', created_at: 2 }),
      C({ id: 'run-nophase', status: 'running', created_at: 0 }),
      C({ id: 'run-bb', status: 'running', phase: 'verify-blackbox' }),
      C({ id: 'blk', status: 'blocked', phase: 'verify-diff' }),
      C({ id: 'done-def', status: 'done', phase: 'define', created_at: 3 }),
      C({ id: 'todo', status: 'todo', phase: 'define', created_at: 0 })
    ]
    expect(ids(sortCards(cs, cs))).toEqual(['blk', 'run', 'run-late', 'run-bb', 'run-nophase', 'todo', 'review', 'ready', 'done-def', 'done-impl'])
    expect(ids(cs)[0]).toBe('done-impl')
  })
  test('cardTitle', () => {
    expect(cardTitle(C({ id: 'a', title: '[tag]  Fix it' }))).toBe('Fix it')
    expect(cardTitle(C({ id: 'a', title: '', phase: 'implement' }))).toBe('build')
    expect(cardTitle(C({ id: 'a', title: 'holdout run', phase: 'verify-diff' }))).toBe('code check')
    expect(cardTitle(C({ id: 'a', phase: 'nope' }))).toBe('task')
    expect(cardTitle(C({ id: 'a' }))).toBe('task')
  })
})

describe('spotlightCardTitle', () => {
  const prUnit = { kind: 'pr', repo: 'Acme/API', number: 76 }
  const vd = (title: string, o: Partial<Card> = {}) => C({ id: 'v', phase: 'verify-diff', title, ...o })
  test('untitled cards read their phase', () => {
    expect(spotlightCardTitle(null, null, null)).toBe('task')
    expect(spotlightCardTitle(bad<Card>('x'), null, null)).toBe('task')
    expect(spotlightCardTitle(vd(''), null, null)).toBe('code check')
    expect(spotlightCardTitle(C({ id: 'a', phase: 'toString' }), null, null)).toBe('task')
    expect(spotlightCardTitle(C({ id: 'a', phase: 'other', title: '  ' }), null, null)).toBe('other')
    expect(spotlightCardTitle(C({ id: 'a', phase: 'implement', title: 'Build it' }), prUnit, null)).toBe('Build it')
    expect(spotlightCardTitle(C({ id: 'a', phase: 'implement', title: '#76' }), prUnit, null)).toBe('#76')
  })
  test('a verify title naming only the unit target reads as the check name', () => {
    expect(spotlightCardTitle(vd('acme/api#76'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('[x] #76'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('PR #76'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('Acme/API#76  [panel:OpenAI] '), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(C({ id: 'b', phase: 'verify-blackbox', title: '#76' }), prUnit, null)).toBe('Behavior Check')
    expect(spotlightCardTitle(vd('76'), prUnit, null)).toBe('76')
    expect(spotlightCardTitle(vd('#76 [panel:]'), prUnit, null)).toBe('#76 [panel:]')
    expect(spotlightCardTitle(vd('acme/api#76'), { kind: 'pr', repo: '', number: 76 }, null)).toBe('acme/api#76')
    expect(spotlightCardTitle(vd('#76'), { kind: 'pr', repo: 'a/b', number: 0 }, null)).toBe('#76')
    expect(spotlightCardTitle(vd('#76'), { kind: 'local', repo: 'a/b', number: 76 }, null)).toBe('#76')
    expect(spotlightCardTitle(vd('#76'), 'pr', null)).toBe('#76')
    expect(spotlightCardTitle(vd('a/b#5', { pr: { repo: 'A/B', number: 5 } }), null, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('#5', { pr: bad<null>('x') }), null, null)).toBe('#5')
  })
  test('local branch refs', () => {
    const lu = { kind: 'local', repo: 'acme/api', branch: 'Feat/X' }
    for (const t of ['acme/api@feat/x', '@Feat/X', 'feat/x']) expect(spotlightCardTitle(vd(t), lu, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('acme/api@feat/x'), { kind: 'local', branch: 'feat/x' }, null)).toBe('acme/api@feat/x')
    expect(spotlightCardTitle(vd('@feat/x'), { kind: 'local', repo: 'a/b', branch: ' ' }, null)).toBe('@feat/x')
    expect(spotlightCardTitle(vd('@feat/x'), { kind: 'pr', repo: 'a/b', branch: 'feat/x' }, null)).toBe('@feat/x')
    expect(spotlightCardTitle(vd('r/x@b1', { local_target: { repo: 'R/X', branch: 'B1' } }), null, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('b1', { local_target: bad<null>('b1') }), null, null)).toBe('b1')
  })
  test('parallel verify cards sharing a title get a check-name prefix', () => {
    const d = vd('Same')
    const b = C({ id: 'b', phase: 'verify-blackbox', title: '[t] same' })
    expect(spotlightCardTitle(d, null, [d, b])).toBe('Code Check · Same')
    expect(spotlightCardTitle(b, null, [d, b])).toBe('Behavior Check · same')
    expect(spotlightCardTitle(d, null, [d, vd('Same', { id: 'v2' })])).toBe('Same')
    expect(spotlightCardTitle(d, null, [d, C({ id: 'i', phase: 'implement', title: 'Same' })])).toBe('Same')
    expect(spotlightCardTitle(d, null, [d, C({ id: 'b', phase: 'verify-blackbox', title: 'Other' })])).toBe('Same')
    expect(spotlightCardTitle(d, null, [d, null, 'Same'])).toBe('Same')
    expect(spotlightCardTitle(d, null, { 0: b })).toBe('Same')
    expect(spotlightCardTitle(d, null, [d, C({ id: 'b', phase: 'verify-blackbox', title: 'holdout' })])).toBe('Same')
  })
})

describe('card decorations', () => {
  test('cardCallouts', () => {
    expect(cardCallouts(C({ id: 'a', status: 'done' }), [])).toEqual([])
    expect(cardCallouts(C({ id: 'a', status: 'blocked' }), [])).toEqual([{ tone: 'danger', kind: 'blocked', text: 'Blocked' }])
    expect(cardCallouts(C({ id: 'a', status: 'blocked', block_kind: 'needs_input', block_reason: 'why?' }), [])).toEqual([{ tone: 'warn', kind: 'needs input', text: 'why?' }])
    expect(cardCallouts(C({ id: 'a', status: 'blocked', block_kind: 'merge_conflict_x', block_reason: 'holdout' }), [])).toEqual([{ tone: 'danger', kind: 'merge conflict x', text: 'Blocked' }])
    expect(cardCallouts(C({ id: 'a', status: 'blocked', block_kind: 'holdout_x' }), [])).toEqual([{ tone: 'danger', kind: 'blocked', text: 'Blocked' }])
    expect(cardCallouts(C({ id: 'a', status: 'blocked', block_kind: '_' }), [])).toEqual([{ tone: 'danger', kind: 'blocked', text: 'Blocked' }])
    expect(cardCallouts(C({ id: 'a', status: 'triage' }), [])).toEqual([{ tone: 'warn', kind: 'triage', text: 'Waiting for triage' }])
    expect(cardCallouts(C({ id: 'a', status: 'triage', block_reason: 'look' }), [])).toEqual([{ tone: 'warn', kind: 'triage', text: 'look' }])
    const rej = C({ id: 'r', phase: 'verify-diff', status: 'done', verdict: 'reject', last_error: 'boom' })
    expect(cardCallouts(rej, [rej])).toEqual([{ tone: 'danger', kind: 'rejected', text: 'Verification rejected' }, { tone: 'danger', kind: 'error', text: 'boom' }])
    expect(cardCallouts(C({ id: 'r', phase: 'verify-diff', verdict: 'reject', summary: 'nope' }), [])).toEqual([{ tone: 'danger', kind: 'rejected', text: 'nope' }])
    expect(cardCallouts(C({ id: 'r', last_error: 'holdout leak' }), [])).toEqual([{ tone: 'danger', kind: 'error', text: 'Details withheld' }])
  })
  test('cardArenaTag', () => {
    expect(cardArenaTag(C({ id: 'a', arena_role: 'judge' }))).toBeNull()
    expect(cardArenaTag(C({ id: 'a', arena_id: ' ', arena_role: 'judge' }))).toBeNull()
    expect(cardArenaTag(C({ id: 'a', arena_id: 'x', arena_role: 'judge' }))).toEqual({ text: 'arena:judge', title: 'Arena judge' })
    expect(cardArenaTag(C({ id: 'a', arena_id: 'x', arena_role: 'other' }))).toBeNull()
    expect(cardArenaTag(C({ id: 'a', arena_id: 'x', arena_role: 'candidate', arena_vendor: 'openai', arena_slot: 'B' }))).toEqual({ text: 'arena:openai', title: 'Arena candidate B' })
    expect(cardArenaTag(C({ id: 'a', arena_id: 'x', arena_role: 'candidate', arena_slot: 2 }))).toEqual({ text: 'arena:unknown', title: 'Arena candidate' })
  })
  test('cardAttn', () => {
    expect(cardAttn(C({ id: 'a', status: 'blocked' }), false, true)).toBe('false')
    expect(cardAttn(C({ id: 'a', status: 'done' }), true, true)).toBe('bad')
    expect(cardAttn(C({ id: 'a', status: 'blocked' }), true, false)).toBe('bad')
    expect(cardAttn(C({ id: 'a', status: 'blocked', block_kind: 'needs_input' }), true, false)).toBe('warn')
    expect(cardAttn(C({ id: 'a', status: 'triage' }), true, false)).toBe('warn')
  })
  test('unitAria', () => {
    const u = (o: Record<string, unknown>) => bad<Unit>({ kind: 'pr', number: 7, branch: null, title: 'T', word: 'passed', fixRounds: 0, maxFixRounds: null, ...o })
    expect(unitAria(u({}))).toBe('PR #7, T, passed')
    expect(unitAria(u({ fixRounds: 2, maxFixRounds: 3 }))).toBe('PR #7, T, passed, Retry 2 of 3')
    expect(unitAria(u({ fixRounds: 2 }))).toBe('PR #7, T, passed, Retry 2')
    expect(unitAria(u({ kind: 'local', branch: 'feat/x', title: '' }))).toBe('Local branch feat/x, untitled, passed')
    expect(unitAria(u({ kind: 'card' }))).toBe('Pre-PR unit, T, passed')
    expect(unitAria(u({ kind: 'unlinked' }))).toBe('Unlinked verification, T, passed')
  })
  test('wsBadge', () => {
    const no = () => false
    const yes = () => true
    const ws = { wsCards: [C({ id: 'a', status: 'done' })] }
    expect(wsBadge({ wsCards: [C({ id: 'a', status: 'blocked', block_kind: 'needs_input' })] }, yes, yes)).toEqual({ tone: 'warn', text: 'needs reply' })
    expect(wsBadge(ws, yes, yes)).toEqual({ tone: 'info', text: 'ready to publish' })
    expect(wsBadge(ws, no, yes)).toEqual({ tone: 'info', text: 'approve design' })
    expect(wsBadge(ws, no, no)).toBeNull()
    expect(wsBadge({ wsCards: [] }, yes, yes)).toBeNull()
  })
  test('STEP_WORD', () => {
    expect(STEP_WORD).toEqual({ done: 'done', running: 'running', queued: 'queued', attention: 'needs action', awaiting: 'awaiting', skipped: 'skipped' })
  })
})

describe('archiving', () => {
  const idle = [C({ id: 'a', status: 'done' })]
  test('canArchiveWorkstream', () => {
    expect(canArchiveWorkstream({ workstream: 'acme-x', running: 0, wsCards: idle })).toBe(true)
    expect(canArchiveWorkstream({ workstream: 'acme-x', running: 'abc', wsCards: idle })).toBe(true)
    expect(canArchiveWorkstream({ workstream: 'acme-x', wsCards: idle })).toBe(true)
    expect(canArchiveWorkstream(null)).toBe(false)
    expect(canArchiveWorkstream('acme-x')).toBe(false)
    expect(canArchiveWorkstream({ workstream: '', wsCards: idle })).toBe(false)
    expect(canArchiveWorkstream({ workstream: '-x', wsCards: idle })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 5, wsCards: idle })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', running: 1, wsCards: idle })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', running: '2', wsCards: idle })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', wsCards: [] })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', wsCards: 'x' })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', wsCards: [...idle, null] })).toBe(false)
    expect(canArchiveWorkstream({ workstream: 'acme-x', wsCards: [...idle, C({ id: 'r', status: 'running' })] })).toBe(false)
  })
  test('archive path and error text', () => {
    expect(archiveWorkstreamPath('a b/c')).toBe('/workstreams/a%20b%2Fc/archive')
    expect(archiveErrorText(null)).toBe('Network error. Try again.')
    expect(archiveErrorText({ status: 0 })).toBe('Network error. Try again.')
    expect(archiveErrorText({ status: null })).toBe('Network error. Try again.')
    expect(archiveErrorText({ status: 409 })).toBe('A card in this workstream started running. Try again once it finishes.')
    expect(archiveErrorText({ status: 404 })).toBe('No Factonio cards were found for this workstream.')
    expect(archiveErrorText({ status: 500 })).toBe('500: Request failed.')
    expect(archiveErrorText({ status: 500, detail: '  \u001b[31mboom\u001b[0m  ' })).toBe('500: boom')
    expect(archiveErrorText({ status: 500, detail: 'holdout x' })).toBe('500: Request failed.')
    expect(archiveErrorText({ status: 500, detail: 'x'.repeat(200) })).toBe(`500: ${'x'.repeat(160)}`)
  })
  test('isActiveUnit: unfinished, or holding a card that is not cleanly done', () => {
    const done = C({ id: 'd', status: 'done', verdict: 'pass' })
    const run = C({ id: 'r', status: 'running' })
    const blk = C({ id: 'b', status: 'blocked' })
    expect(isActiveUnit({ isComplete: false, cards: [done] }, [done])).toBe(true)
    expect(isActiveUnit({ isComplete: false, cards: [] }, [])).toBe(true)
    expect(isActiveUnit({ isComplete: true, cards: [done] }, [done])).toBe(false)
    expect(isActiveUnit({ isComplete: true, cards: [] }, [])).toBe(false)
    expect(isActiveUnit({ isComplete: true, cards: [done, run] }, [done, run])).toBe(true)
    expect(isActiveUnit({ isComplete: true, cards: [blk] }, [blk])).toBe(true)
    // a merged Unit is settled: its leftover cards never keep it under Active
    expect(isActiveUnit({ isComplete: true, merged: true, cards: [blk, run] }, [blk, run])).toBe(false)
    expect(isActiveUnit({ isComplete: false, merged: true, cards: [done] }, [done])).toBe(true)
    expect(isActiveUnit({ isComplete: true, merged: false, cards: [blk] }, [blk])).toBe(true)
  })
  test('initiativeState', () => {
    expect(initiativeState('active', [{ panelHold: 'reject' }])).toBe('active')
    expect(initiativeState('completed', [])).toBe('completed')
    expect(initiativeState('completed', 'x')).toBe('completed')
    expect(initiativeState('completed', [{ panelHold: null }, null])).toBe('completed')
    expect(initiativeState('completed', [{ panelHold: 'pending' }])).toBe('active')
    expect(initiativeState('completed', [{ panelHold: 'pending' }, { panelHold: 'inconclusive' }])).toBe('attention')
    // Blocking Mechanical Verification of an unmerged unit holds it like a panel: fail needs action, pending is active.
    const checks = (status: unknown, blocked: unknown = true) => ({ panelHold: null, merged: false, checks: { status, blocked } })
    expect(initiativeState('completed', [checks('fail')])).toBe('attention')
    expect(initiativeState('completed', [checks('pending')])).toBe('active')
    expect(initiativeState('completed', [checks('pending'), checks('fail')])).toBe('attention')
    expect(initiativeState('completed', [checks('pending'), { panelHold: 'pending' }])).toBe('active')
    expect(initiativeState('active', [checks('fail')])).toBe('active')
    for (const u of [checks('fail', false), checks('fail', 'true'), checks('pass', false), { ...checks('fail'), merged: true }, { ...checks('fail'), checks: null }, { panelHold: 'reject', merged: true }]) {
      expect(initiativeState('completed', [u])).toBe('completed')
    }
    expect(initiativeState('completed', [{ panelHold: null, checks: { live: true } }])).toBe('active')
    expect(initiativeState('completed', [{ panelHold: null, checks: { live: 'true' } }, { checks: null }])).toBe('completed')
    expect(initiativeState('completed', [{ panelHold: 'reject', checks: { live: true } }])).toBe('attention')
    expect(initiativeState('active', [{ checks: { live: true } }])).toBe('active')
    // a merged Unit's stale live gate never reopens a completed workstream
    expect(initiativeState('completed', [{ merged: true, checks: { live: true } }])).toBe('completed')
    expect(initiativeState('completed', [{ merged: false, checks: { live: true } }])).toBe('active')
    expect(initiativeState('completed', [{ merged: 'true', checks: { live: true } }])).toBe('active')
  })
  test('initiativeState: unfinished or blocked Delivery Units keep a done workstream open', () => {
    const u = (state: string, isComplete: unknown) => ({ panelHold: null, checks: null, state, isComplete })
    expect(initiativeState('completed', [u('queued', false)])).toBe('active')
    expect(initiativeState('completed', [u('running', false)])).toBe('active')
    expect(initiativeState('completed', [u('gate_wait', false)])).toBe('active')
    expect(initiativeState('completed', [u('done', true), u('attention', false)])).toBe('attention')
    expect(initiativeState('completed', [u('needs_input', false)])).toBe('attention')
    expect(initiativeState('completed', [u('queued', false), u('attention', false)])).toBe('attention')
    // A human's turn (`Ready`), finished units and malformed completion flags never reopen it.
    expect(initiativeState('completed', [u('human', false)])).toBe('completed')
    expect(initiativeState('completed', [u('done', true), u('merged', true)])).toBe('completed')
    expect(initiativeState('completed', [u('queued', 'false'), u('queued', undefined)])).toBe('completed')
    expect(initiativeState('active', [u('attention', false)])).toBe('active')
  })
})

describe('edge cases pinned against mutation', () => {
  const S = 'Stryker was here'
  test('id-less cards, numeric ids and non-object slots', () => {
    expect(computeUnitRounds(['x', 7, true] as unknown as Card[])).toEqual([])
    expect(isUnresolvedVerdict(null, [], 'reject')).toBe(false)
    const noId = bad<Card>({ phase: 'verify-diff', created_at: 1 })
    const a = C({ id: 'a', phase: 'verify-diff', created_at: 1 })
    expect(computeUnitRounds([a, noId])[0]?.cards).toEqual([noId, a])
    expect(computeUnitRounds([noId, a])[0]?.cards).toEqual([noId, a])
    const v = C({ id: 'v', phase: 'verify-diff', parents: ['undefined'] })
    expect(deliveryUnitKey(v, { x: bad<Card>({ phase: 'implement', pr: { number: 3 } }) })).toBe('unlinked')
    const strykerImpl = C({ id: S, phase: 'implement', pr: { number: 9 }, created_at: 5 })
    expect(deliveryUnitKey(C({ id: 'w', phase: 'verify-diff', parents: bad<string[]>('x') }), { s: strykerImpl })).toBe('unlinked')
    const early = C({ id: 'e', phase: 'implement', created_at: 1 })
    const orphan = C({ id: 'o', phase: 'verify-diff', created_at: 0, parents: bad<string[]>(S) })
    expect(computeUnitRounds([strykerImpl, early, orphan]).map(r => ids(r.verifyCards))).toEqual([['o'], []])
    // Distinct ids that stringify alike are never newer than each other.
    const rej = bad<Card>({ id: 1, phase: 'verify-diff', verdict: 'reject', created_at: 5 })
    expect(isSupersededVerdict(rej, [C({ id: '1', phase: 'implement', created_at: 5 })])).toBe(false)
  })
  test('merge rows are matched on trimmed repo and url', () => {
    const merge = (ev: Record<string, string | number>) => row({ decision: 'land_change', result: 'merged', evidence: ev })
    expect(isUnitMerged({ number: 5, repo: 'acme/api' }, {}, [merge({ change_id: 5, repo: ' acme/web ' })])).toBe(false)
    expect(isUnitMerged({ number: 5, repo: 'acme/api' }, {}, [merge({ change_id: 5, url: ' https://github.com/acme/web/pull/5' })])).toBe(false)
  })
  const lane = (o: Partial<Card>) => C({ id: 'x', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, panel_id: 'P', ...o })
  const diffOf = (lanes: Card[], panels: PublishPanel[] = []) => computeUnitFlow({ cards: [C({ id: 'i', phase: 'implement', status: 'done', created_at: 1 }), ...lanes] }, panels, false, null).diff
  test('panel lane activity looks at any lane', () => {
    expect(diffOf([lane({ id: 'a', status: 'blocked', block_kind: 'needs_input', verdict: null }), lane({ id: 'b' })])).toBe('needs_input')
    expect(diffOf([lane({ id: 'a', status: 'blocked', verdict: null }), lane({ id: 'b' })])).toBe('attention')
    expect(diffOf([lane({ id: 'a', status: 'running', verdict: null }), lane({ id: 'b' })])).toBe('running')
    expect(diffOf([lane({ id: 'a', status: 'todo', verdict: null }), lane({ id: 'b' })], [panel('P', 'pass')])).toBe('queued')
    expect(diffOf([lane({ id: 'a' })], [panel('Q', 'pass'), panel('P', 'reject')])).toBe('attention')
  })
  test('retry source with explicit rounds', () => {
    const i1 = C({ id: 'i1', phase: 'implement', status: 'done', created_at: 1 })
    const i2 = C({ id: 'i2', phase: 'implement', status: 'done', created_at: 2 })
    const ck = bad<UnitChecks>({ status: 'pass', blocked: false, fastPath: false })
    const one: UnitRound = { index: 0, label: 'Round 1', implCard: i1, verifyCards: [], cards: [i1] }
    expect(computeUnitFlow({ cards: [i1, i2], rounds: [one] }, null, false, null, ck).retry?.from).toBe('checks')
    const nullVerify = bad<UnitRound>({ ...one, verifyCards: null })
    expect(computeUnitFlow({ cards: [i1, i2], rounds: [nullVerify, { ...one, index: 1 }] }, null, false, null, ck).retry?.from).toBe('checks')
  })
  test('unit facts: first PR card, single governing panel, merged needs-input, visible shared cards', () => {
    const v = C({ id: 'v', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 1, parents: ['i'] })
    const i = C({ id: 'i', phase: 'implement', status: 'done', created_at: 2, pr: { repo: 'a/b', number: 7 }, change: { change_id: 7, url: 'https://u' } })
    const u = partitionWorkstreamUnits([v, i], null, {}, [], null).units[0] as Unit
    expect([u.key, u.number, u.repo, u.url]).toEqual(['pr:a/b#7', 7, 'a/b', 'https://u/'])
    const pv = C({ id: 'pv', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 3, parents: ['i'], panel_id: 'P' })
    const held = partitionWorkstreamUnits([i, pv], null, {}, [], [panel('P', 'inconclusive'), panel('Q', 'reject')]).units[0] as Unit
    expect(held.panelHold).toBe('inconclusive')
    const ni = C({ id: 'n', phase: 'verify-diff', status: 'blocked', block_kind: 'needs_input', created_at: 3, parents: ['i'] })
    const merged = partitionWorkstreamUnits([i, ni], null, { merged_prs: [7] }, [], null)
    expect([merged.units[0]?.state, merged.units[0]?.isComplete]).toEqual(['merged', true])
    expect(merged.summaryText).toBe('1 PR · 1 merged')
    const def = C({ id: 'def', phase: 'define', status: 'done' })
    expect(partitionWorkstreamUnits([def, i], [], {}, [], null).sharedVisible).toEqual([])
    const blocked = partitionWorkstreamUnits([i, C({ id: 'b', phase: 'verify-diff', status: 'blocked', created_at: 3, parents: ['i'] })], null, {}, [], null)
    expect([blocked.units[0]?.badge, blocked.prs[0]?.state]).toEqual(['Blocked', 'open'])
    const lt = C({ id: 'l', phase: 'implement', status: 'done', created_at: 9, local_target: { branch: 'x' } })
    expect(partitionWorkstreamUnits([i, lt], null, {}, [], null).summaryText).toBe('1 PR · 1 local · 2 active')
  })
  test('one awaiting design among several keeps the strip awaiting', () => {
    const d1 = C({ id: 'd1', phase: 'design', status: 'done', created_at: 1 })
    const d2 = C({ id: 'd2', phase: 'design', status: 'running', created_at: 2 })
    expect(partitionWorkstreamUnits([d1, d2], null, {}, [], null).framing.design).toBe('awaiting')
    expect(partitionWorkstreamUnits([d1, d2], null, {}, null, null).framing.design).toBe('running')
  })
  test('sortCards treats a missing created_at as 0', () => {
    const a = C({ id: 'a', status: 'done', phase: 'define' })
    const b = C({ id: 'b', status: 'done', phase: 'define', created_at: 2 })
    expect(ids(sortCards([b, a], []))).toEqual(['a', 'b'])
    const c = C({ id: 'c', status: 'done', phase: 'define', created_at: 9 })
    const d = C({ id: 'd', status: 'done', phase: 'define', created_at: 5 })
    expect(ids(sortCards([c, b, d], []))).toEqual(['b', 'd', 'c'])
    expect(ids(sortCards([d, c, b], []))).toEqual(['b', 'd', 'c'])
  })
  test('spotlight refs: panel suffix shape, PR 0, withheld repo / branch, null targets', () => {
    const prUnit = { kind: 'pr', repo: 'a/b', number: 76 }
    const vd = (title: string, o: Partial<Card> = {}) => C({ id: 'v', phase: 'verify-diff', title, ...o })
    expect(spotlightCardTitle(vd('#76[panel:x]'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('#76 [panel:x]'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('pr #76[panel:x]'), prUnit, null)).toBe('Code Check')
    expect(spotlightCardTitle(vd('a/b[panel:x]#76'), prUnit, null)).toBe('a/b[panel:x]#76')
    expect(spotlightCardTitle(vd('#0'), { kind: 'pr', repo: 'a/b', number: 0 }, null)).toBe('#0')
    expect(spotlightCardTitle(vd(`${S}!#76`), { kind: 'pr', repo: 'holdout/x', number: 76 }, null)).toBe(`${S}!#76`)
    expect(spotlightCardTitle(vd(`${S}!`), { kind: 'local', repo: 'a/b', branch: 'holdout' }, null)).toBe(`${S}!`)
    expect(spotlightCardTitle(vd('a/b@'), { kind: 'local', repo: 'a/b', branch: ' ' }, null)).toBe('a/b@')
    expect(spotlightCardTitle(vd(`${S}!@x`), { kind: 'local', repo: 'holdout/x', branch: 'x' }, null)).toBe(`${S}!@x`)
    expect(spotlightCardTitle(vd('#5', { pr: null, local_target: null }), null, null)).toBe('#5')
    // Only string phases name a check or phase label (an array never coerces to a key).
    expect(spotlightCardTitle(C({ id: 'v', phase: bad<string>(['verify-diff']), title: '#76' }), prUnit, null)).toBe('#76')
    expect(spotlightCardTitle(C({ id: 'v', phase: bad<string>(['implement']) }), prUnit, null)).toBe('task')
    const c = vd(`${S}!`)
    expect(spotlightCardTitle(c, null, [c, C({ id: 'b', phase: 'verify-blackbox', title: 'holdout' })])).toBe(`${S}!`)
  })
})

describe('superseded hard blocks and merged PR settlement', () => {
  const PR = { repo: 'Acme/API', number: 7 }
  const i1 = C({ id: 'i1', phase: 'implement', status: 'done', created_at: 1, pr: PR })
  const v = (id: string, o: Partial<Card> = {}) => C({ id, phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, parents: ['i1'], ...o })
  const blk = v('blk', { status: 'blocked', block_kind: 'transient', verdict: null })
  const tri = v('tri', { phase: 'verify-blackbox', status: 'triage', verdict: null, created_at: 3 })
  const ask = v('ask', { status: 'blocked', block_kind: 'needs_input', verdict: null, created_at: 4 })
  const i2 = C({ id: 'i2', phase: 'build', status: 'running', created_at: 5, pr: { repo: 'acme/api', number: 7 } })
  const pass3 = v('p3', { phase: 'verify-code', created_at: 6, parents: ['i2'] })
  const merged = { merged_prs: [{ repo: 'acme/api', number: 7 }] }
  const statusOf = (cards: Card[], meta: unknown = {}, trail: TrailDecision[] | null = []) => {
    const u = partitionWorkstreamUnits(cards, null, meta, trail, null).units[0] as Unit
    return [u.state, u.tone, u.badge, u.word, u.isComplete]
  }
  test('a newer Build or same-phase card supersedes a hard block or triage card in its unit', () => {
    expect(isSupersededBlock(blk, [i1, blk])).toBe(false)
    expect(isSupersededBlock(blk, [i1, blk, i2])).toBe(true)
    expect(isSupersededBlock(tri, [i1, tri, i2])).toBe(true)
    expect(isSupersededBlock(blk, [i1, blk, pass3])).toBe(true) // canonical verify-code == verify-diff
    expect(isSupersededBlock(tri, [i1, tri, pass3])).toBe(false)
    expect(isSupersededBlock(ask, [i1, ask, i2])).toBe(false)
    expect(isSupersededBlock(v('d'), [v('d'), i2])).toBe(false)
    expect(isSupersededBlock(C({ id: 'def', phase: 'define', status: 'blocked', created_at: 1 }), [C({ id: 'def2', phase: 'define', status: 'done', created_at: 9 })])).toBe(false)
    expect(isSupersededBlock(null, [i2])).toBe(false)
    expect(isSupersededBlock(blk, null)).toBe(false)
    const peer = v('peer', { panel_id: 'P', created_at: 9 })
    expect(isSupersededBlock({ ...blk, panel_id: 'P' }, [blk, peer])).toBe(false)
    expect(isSupersededBlock({ ...blk, panel_id: 'Q' }, [blk, peer])).toBe(true)
  })
  test('isUnresolvedBlock and isAttention are unit-scoped; needs_input stays open', () => {
    const ws = [i1, blk, tri, ask, i2]
    expect([isUnresolvedBlock(blk, ws), isUnresolvedBlock(tri, ws), isUnresolvedBlock(ask, ws)]).toEqual([false, false, true])
    expect([isUnresolvedBlock(blk, [i1, blk]), isUnresolvedBlock(tri, [i1, tri])]).toEqual([true, true])
    expect(isUnresolvedBlock(null, ws)).toBe(false)
    expect(isUnresolvedBlock(v('d'), ws)).toBe(false)
    expect([isAttention(blk, ws), isAttention(tri, ws), isAttention(ask, ws)]).toEqual([false, false, true])
    // A Build on another PR, branch or workstream never supersedes.
    const other = C({ id: 'o', phase: 'implement', status: 'running', created_at: 9, pr: { repo: 'acme/api', number: 8 } })
    const branch = C({ id: 'b', phase: 'implement', status: 'running', created_at: 9, local_target: { branch: 'feat' } })
    expect(isAttention(blk, [i1, blk, other, branch])).toBe(true)
    expect(isAttention(blk, [i1, blk])).toBe(true)
  })
  test('hard-block supersession never crosses explicit unit boundaries (unlinked is a sentinel)', () => {
    const t = (id: string, o: Partial<Card>) => C({ id, phase: 'verify-diff', status: 'done', verdict: 'pass', parents: [], created_at: 9, ...o })
    const aBlk = t('ab', { unit: 'alpha', status: 'blocked', block_kind: 'transient', verdict: null, created_at: 1 })
    const aTri = t('at', { unit: 'Alpha', status: 'triage', verdict: null, created_at: 1 })
    const bPass = t('bp', { unit: 'beta' })
    for (const old of [aBlk, aTri]) {
      const ws = [old, bPass]
      expect(deliveryUnitKey(old, null)).toBe('unlinked')
      expect([isUnresolvedBlock(old, ws), isAttention(old, ws), statusBucket(old, ws), wsState(ws)]).toEqual([true, true, 'attention', 'attention'])
      // Unstamped cards in `unlinked` share no Unit: neither side supersedes the other.
      expect(isAttention(old, [old, t('up', {})])).toBe(true)
      expect(isAttention({ ...old, unit: null }, [{ ...old, unit: null }, t('up', {})])).toBe(true)
      expect(isAttention({ ...old, unit: '  ' }, [{ ...old, unit: '  ' }, bPass])).toBe(true)
      // Same-Unit Retry still supersedes (slugs compare trimmed and case-insensitively).
      expect([isAttention(old, [old, t('ap', { unit: ' ALPHA ' })]), wsState([old, t('ap', { unit: 'alpha' })])]).toEqual([false, 'completed'])
      expect(isAttention(old, [old, t('ac', { unit: 'alpha', phase: 'verify-code' })])).toBe(false)
    }
    // Inside a PR unit distinct explicit slugs never supersede; a legacy unstamped peer still does.
    const pBlk = { ...blk, unit: 'alpha' }
    expect(isAttention(pBlk, [i1, pBlk, { ...i2, unit: 'beta' }])).toBe(true)
    expect(isAttention(pBlk, [i1, pBlk, { ...i2, unit: 'alpha' }])).toBe(false)
    expect(isAttention(pBlk, [i1, pBlk, i2])).toBe(false)
    expect(isAttention(blk, [i1, blk, { ...i2, unit: 'beta' }])).toBe(false)
  })
  test('superseded hard blocks settle to done, so a later pass reads Passed', () => {
    const ws = [i1, blk, tri, i2, pass3]
    expect([statusBucket(blk, ws), statusBucket(tri, ws), statusBucket(ask, [i1, ask, i2])]).toEqual(['done', 'done', 'attention'])
    expect(wsState(ws)).toBe('active')
    const done2 = { ...i2, status: 'done' }
    const settled = [i1, blk, tri, done2, { ...pass3, parents: ['i2'] }, v('b3', { phase: 'verify-behavior', created_at: 7, parents: ['i2'] })]
    expect(wsState(settled)).toBe('completed')
    expect(statusOf(settled)).toEqual(['done', 'ok', 'Passed', 'passed', true])
  })
  test('unmerged attention ranks Rejected > Blocked > Inconclusive', () => {
    const inc = v('inc', { phase: 'verify-blackbox', verdict: 'inconclusive', created_at: 3 })
    const rej = v('rej', { verdict: 'reject', created_at: 2 })
    expect(statusOf([i1, inc])).toEqual(['attention', 'warn', 'Inconclusive', 'inconclusive', false])
    expect(statusOf([i1, inc, blk])).toEqual(['attention', 'bad', 'Blocked', 'blocked', false])
    expect(statusOf([i1, inc, tri])).toEqual(['attention', 'bad', 'Blocked', 'blocked', false])
    expect(statusOf([i1, inc, rej])).toEqual(['attention', 'bad', 'Rejected', 'rejected', false])
    expect(statusOf([i1, blk, rej])).toEqual(['attention', 'bad', 'Rejected', 'rejected', false])
    expect(statusOf([i1, inc, ask])).toEqual(['needs_input', 'warn', 'Needs reply', 'needs your reply', false])
  })
  test('a confirmed merge settles the unit whatever earlier rounds left behind', () => {
    const inc = v('inc', { phase: 'verify-behavior', verdict: 'inconclusive', created_at: 3 })
    const rej = v('rej', { verdict: 'reject', created_at: 2 })
    const ok = ['merged', 'ok', 'Merged', 'merged', true]
    for (const cards of [[i1, blk, tri, ask, i2, pass3], [i1, inc], [i1, rej, ask]]) {
      expect(statusOf(cards, merged)).toEqual(ok)
      expect(statusOf(cards, {}, [row({ decision: 'land_change', result: 'merged', evidence: { change_id: 7, repo: 'acme/api' } })])).toEqual(ok)
      expect(wsState(cards, merged)).toBe('completed')
      expect(effectiveWsState(cards, merged, [])).toBe('completed')
      expect(statusCounts(cards, new Map([['', cards]]), { '': merged })).toEqual({ all: cards.length, active: 0, attention: 0, done: cards.length })
      expect(statusOf(cards, { merged_prs: [{ repo: 'acme/web', number: 7 }] })[0]).not.toBe('merged')
    }
    expect(wsState([i1, inc])).toBe('attention')
    const p = partitionWorkstreamUnits([i1, inc, ask], null, merged, [], null)
    expect(p.summaryText).toBe('1 PR · 1 merged')
  })
  test('isCardInMergedUnit and scopedBucket read each workstream\'s own meta and trail', () => {
    const def = C({ id: 'def', phase: 'define', status: 'blocked', created_at: 0 })
    const ws = [def, i1, ask]
    expect(isCardInMergedUnit(ask, ws, merged, null)).toBe(true)
    expect(isCardInMergedUnit(i1, ws, merged)).toBe(true)
    expect(isCardInMergedUnit(def, ws, merged, null)).toBe(false)
    expect(isCardInMergedUnit(ask, ws, {}, null)).toBe(false)
    expect(isCardInMergedUnit(ask, ws)).toBe(false)
    expect(isCardInMergedUnit(ask, [], merged)).toBe(false) // not in wsCards: resolved without its parent
    expect(isCardInMergedUnit({ ...ask, pr: PR }, [], merged)).toBe(true)
    expect(isCardInMergedUnit(C({ id: 'l', phase: 'implement', local_target: { branch: 'x' } }), [], { merged_prs: [7] })).toBe(false)
    expect(statusBucket(def, ws, merged)).toBe('attention')
    const t = (c: Card) => ({ ...c, workstream: 't' })
    const tc = [t(i1), t(ask)]
    const byWorkstream = new Map<string, LooseCard[]>([['t', tc]])
    expect(scopedBucket(tc[1] as Card, byWorkstream)).toBe('attention')
    expect(scopedBucket(tc[1] as Card, byWorkstream, { t: merged })).toBe('done')
    expect(scopedBucket(tc[1] as Card, byWorkstream, { other: merged })).toBe('attention')
    const mergeRow = row({ decision: 'land_change', result: 'merged', evidence: { change_id: 7 } })
    expect(scopedBucket(tc[1] as Card, byWorkstream, null, new Map([['t', [mergeRow]]]))).toBe('done')
    expect(scopedBucket(tc[1] as Card, byWorkstream, null, new Map([['x', [mergeRow]]]))).toBe('attention')
    expect(scopedBucket(C({ id: 'n', status: 'running' }), new Map())).toBe('active')
  })
  test('wsBadge ignores a needs-input card inside a merged PR unit', () => {
    const yes = () => true
    const no = () => false
    expect(wsBadge({ wsCards: [i1, ask] }, no, no)).toEqual({ tone: 'warn', text: 'needs reply' })
    expect(wsBadge({ wsCards: [i1, ask] }, no, no, merged)).toBeNull()
    expect(wsBadge({ wsCards: [i1, ask] }, yes, no, merged)).toEqual({ tone: 'info', text: 'ready to publish' })
    expect(wsBadge({ wsCards: [i1, ask] }, no, no, {}, [row({ decision: 'land_change', result: 'merged', evidence: { change_id: 7 } })])).toBeNull()
  })
  test('property: merged settlement keeps Active + Needs action + Done = All and leaves no attention', () => {
    const arb = fc.array(fc.record({ status: fc.constantFrom('done', 'running', 'blocked', 'triage', 'todo'), kind: fc.constantFrom('needs_input', 'transient', null), verdict: fc.constantFrom('pass', 'reject', 'inconclusive', null), phase: fc.constantFrom('implement', 'build', 'verify-diff', 'verify-code', 'verify-behavior'), at: fc.nat(4) }), { maxLength: 8 })
    fc.assert(fc.property(arb, specs => {
      const cards = specs.map((s, i) => C({ id: `c${i}`, status: s.status, block_kind: s.kind, verdict: s.verdict, phase: s.phase, created_at: s.at, pr: { number: 1 } }))
      const byWorkstream = new Map([['', cards]])
      const n = statusCounts(cards, byWorkstream, { '': { merged_prs: [1] } })
      expect(n).toEqual({ all: cards.length, active: 0, attention: 0, done: cards.length })
      const open = statusCounts(cards, byWorkstream)
      expect(open.active + open.attention + open.done).toBe(open.all)
    }), FC)
  })
})
