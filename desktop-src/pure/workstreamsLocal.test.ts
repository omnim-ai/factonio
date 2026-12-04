import { describe, expect, test } from 'bun:test'
import type { Card, Unit } from '../types/domain'
import { cardPublishState, computeUnitFlow, isCardInMergedUnit, localTargetLanded, partitionWorkstreamUnits, statusBucket, wsState } from './workstreams'

// Local-forge delivery units settle by landing (`GET /cards` `merged_prs` entries with `number` null), mirroring
// metrics/workstream_summary.py `_local_round_landed`.
const C = (o: Partial<Card> & { id: string }): Card => o as Card
const SHA = 'a'.repeat(40)
describe('local unit settlement (mirrors workstream_summary local landing)', () => {
  const SHA2 = 'b'.repeat(40)
  const LT = { repo: 'acme/api', branch: 'feat/x', base_branch: 'main', head_sha: SHA }
  const LT2 = { ...LT, head_sha: SHA2 }
  const landed = (o: Record<string, unknown> = {}) => ({ repo: 'acme/api', number: null, change_id: 'feat/x', head_sha: SHA, base_branch: 'main', ...o })
  const meta = (...entries: unknown[]) => ({ merged_prs: entries })
  const impl = (id: string, at: number, lt: object = LT, o: Partial<Card> = {}) => C({ id, phase: 'implement', status: 'done', created_at: at, local_target: lt, ...o })
  const ver = (id: string, phase: string, at: number, lt: object = LT, o: Partial<Card> = {}) => C({ id, phase, status: 'done', verdict: 'pass', created_at: at, local_target: lt, ...o })
  const round1 = [impl('i1', 1), ver('d1', 'verify-diff', 2), ver('b1', 'verify-blackbox', 3)]
  const unitOf = (cards: Card[], m: unknown) => partitionWorkstreamUnits(cards, null, m, [], null).units[0] as Unit

  test('localTargetLanded matches only the exact branch, head, repo and destination of a number-null entry', () => {
    const c = round1[0]!
    expect(localTargetLanded(c, meta(landed()))).toBe(true)
    expect(localTargetLanded(c, meta(42, null, landed({ head_sha: SHA.toUpperCase(), repo: 'ACME/api' })))).toBe(true)
    for (const e of [landed({ number: 3 }), landed({ change_id: 'feat/y' }), landed({ head_sha: SHA2 }), landed({ repo: 'acme/other' }), landed({ base_branch: 'dev' })]) {
      expect(localTargetLanded(c, meta(e))).toBe(false)
    }
    expect(localTargetLanded(impl('n', 1, { branch: 'feat/x', head_sha: SHA }), meta(landed()))).toBe(true)
    expect(localTargetLanded(impl('s', 1, { ...LT, head_sha: 'abc' }), meta(landed({ head_sha: 'abc' })))).toBe(false)
    expect(localTargetLanded(impl('b', 1, { ...LT, branch: ' ' }), meta(landed({ change_id: ' ' })))).toBe(false)
    expect(localTargetLanded(C({ id: 'x' }), meta(landed()))).toBe(false)
    expect(localTargetLanded(null, meta(landed()))).toBe(false)
    expect(localTargetLanded(c, { merged_prs: 'x' })).toBe(false)
    expect(localTargetLanded(c, null)).toBe(false)
  })

  test('a landed current round settles the unit: Merged, nothing to publish, every card done', () => {
    const u = unitOf(round1, meta(landed()))
    expect([u.merged, u.state, u.badge, u.publishIds, u.publishReady, u.isComplete]).toEqual([true, 'merged', 'Merged', [], false, true])
    expect(u.flow.gate).toEqual({ label: 'Merged', state: 'merged' })
    expect(round1.map(c => statusBucket(c, round1, meta(landed()), []))).toEqual(['done', 'done', 'done'])
    expect(unitOf(round1, meta()).state).toBe('human')
    expect(computeUnitFlow({ kind: 'local', publishReady: true, cards: round1 }, [], true, null).gate).toEqual({ label: 'Merged', state: 'merged' })
  })

  test('a superseded reject on a landed round never needs attention', () => {
    const cards = [...round1, ver('d0', 'verify-diff', 1.5, LT, { verdict: 'reject' })]
    expect(isCardInMergedUnit(cards[3], cards, meta(landed()), [])).toBe(true)
    expect(statusBucket(cards[3]!, cards, meta(landed()), [])).toBe('done')
    expect(wsState(cards, meta(landed()), [])).toBe('completed')
  })

  test('a newer unlanded round keeps its active reject visible; an older landing never settles it', () => {
    const cards = [...round1, impl('i2', 4, LT2), ver('d2', 'verify-diff', 5, LT2, { verdict: 'reject' })]
    const u = unitOf(cards, meta(landed()))
    expect([u.merged, u.state, u.badge]).toEqual([false, 'attention', 'Rejected'])
    expect(statusBucket(cards[4]!, cards, meta(landed()), [])).toBe('attention')
    expect(isCardInMergedUnit(cards[0], cards, meta(landed()), [])).toBe(false)
    expect(unitOf(cards, meta(landed(), landed({ head_sha: SHA2 }))).merged).toBe(true)
  })

  test('the newest head governs whatever the input order, and a late card on an older head never displaces it', () => {
    const cards = [...round1, impl('i2', 4, LT2), ver('d2', 'verify-diff', 5, LT2)]
    const reversed = [...cards].reverse()
    expect(isCardInMergedUnit(reversed[0], reversed, meta(landed({ head_sha: SHA2 })), [])).toBe(true)
    expect(isCardInMergedUnit(reversed[0], reversed, meta(landed()), [])).toBe(false)
    const late = [...cards, ver('d1c', 'verify-diff', 6, LT)]
    expect(unitOf(late, meta(landed({ head_sha: SHA2 }))).merged).toBe(true)
  })

  test('a late card for an already-seen head stays in its round; an unfinished targetless card holds the landing', () => {
    const late = [...round1, ver('d1b', 'verify-diff', 4, LT, { status: 'running' })]
    expect(unitOf(late, meta(landed())).merged).toBe(true)
    const held = [...round1, C({ id: 'v', phase: 'verify-diff', status: 'running', created_at: 4, parents: ['i1'] })]
    expect(unitOf(held, meta(landed())).merged).toBe(false)
    const doneLater = [...round1, C({ id: 'v', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 4, parents: ['i1'] })]
    expect(unitOf(doneLater, meta(landed())).merged).toBe(true)
  })

  test('a same-head card retargeted to another base branch opens a new round an older landing never settles', () => {
    const dev = impl('i2', 4, { ...LT, base_branch: 'dev', head_sha: SHA.toUpperCase() }, { status: 'running' })
    expect(unitOf([...round1, dev], meta(landed())).merged).toBe(false)
    expect(unitOf([...round1, dev], meta(landed(), landed({ base_branch: 'dev' }))).merged).toBe(true)
  })

  test('cardPublishState: none without a local target, once landed or inside a settled unit', () => {
    expect(cardPublishState(round1[0]!, round1, [], meta(), [])).toMatchObject({ eligible: true })
    expect(cardPublishState(round1[0]!, round1, [], meta(landed()), [])).toBeNull()
    expect(cardPublishState(C({ id: 'p', phase: 'implement' }), round1, [], meta(), [])).toBeNull()
    const old = impl('i0', 0.5, LT2)
    expect(cardPublishState(old, [old, ...round1], [], meta(landed()), [])).toBeNull()
  })
})
