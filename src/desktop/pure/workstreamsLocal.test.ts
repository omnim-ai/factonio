import { describe, expect, test } from 'bun:test'
import type { Card, Unit } from '../types/domain'
import { cardPublishState, computeUnitFlow, isCardInMergedUnit, localTargetLanded, localTargetPublished, partitionWorkstreamUnits, statusBucket, wsState } from './workstreams'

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

// An older backend never promotes a published local card to its `pr`: the Desktop reads the unsuperseded published
// `publish_change` / historical `publish_pr` rows itself (mirrors `metrics/cards.promote_published_cards`).
describe('published local target (older backend)', () => {
  const LT = { repo: 'acme/api', branch: 'feat/x', base_branch: 'main', head_sha: SHA }
  const row = (o: Record<string, unknown> = {}, ev: Record<string, unknown> = {}) =>
    ({ id: 'd', decision: 'publish_change', result: 'published', is_superseded: false, evidence: { repo: 'acme/api', branch: 'feat/x', base_branch: 'main', head_sha: SHA, change_id: 7, ...ev }, ...o })
  const legacy = (ev: Record<string, unknown>) => ({ id: 'd', decision: 'publish_pr', result: 'published', evidence: { repo: 'acme/api', branch: 'feat/x', head_sha: SHA, ...ev } })
  const impl = (lt: unknown = LT) => ({ id: 'i1', phase: 'implement', status: 'done', created_at: 1, local_target: lt }) as Card
  const pub = (trail: unknown[], lt: unknown = LT) => localTargetPublished(impl(lt), null, trail as never)

  test('matches an unsuperseded published row at the exact repo, branch, head and destination', () => {
    expect(pub([row()])).toBe(true)
    expect(localTargetPublished(impl(), { governing_trail: [row()] }, null)).toBe(true)
    expect(localTargetPublished(impl(), { governing_trail: 'x' }, [null, 'x', row()] as never)).toBe(true)
    for (const ok of [row({}, { repo: 'ACME/Api', head_sha: SHA.toUpperCase() }), row({}, { base_branch: null }), row({}, { change_id: 1 }), legacy({ pr_number: 7 }), legacy({ change_id: 3, pr_number: 'x' })]) expect(pub([ok])).toBe(true)
    expect(pub([row()], { ...LT, base_branch: null })).toBe(true)
    expect(pub([row()], { ...LT, head_sha: SHA.toUpperCase(), repo: 'Acme/API' })).toBe(true)
  })

  test('fails closed on any mismatch, malformed field, superseded or unpublished row', () => {
    const bad = [
      row({ is_superseded: true }), row({ result: 'failed' }), row({ result: undefined }), row({ decision: 'land_change' }), row({ decision: undefined }), row({ evidence: null }), row({ evidence: ['x'] }),
      row({}, { change_id: 0 }), row({}, { change_id: -1 }), row({}, { change_id: '7' }), row({}, { change_id: 1.5 }), row({}, { change_id: true }), row({}, { change_id: null }), row({}, { change_id: undefined, pr_number: 7 }),
      legacy({ change_id: null, pr_number: 7 }), legacy({ change_id: '7', pr_number: 7 }), legacy({ pr_number: 0 }), legacy({}),
      row({}, { repo: 'acme/other' }), row({}, { repo: 'acme' }), row({}, { repo: ' acme/api' }), row({}, { repo: 5 }), row({}, { repo: ['acme/api'] }), row({}, { repo: undefined }),
      row({}, { branch: 'feat/y' }), row({}, { branch: undefined }), row({}, { head_sha: 'b'.repeat(40) }), row({}, { head_sha: SHA.slice(0, 7) }), row({}, { base_branch: 'dev' }),
    ]
    for (const r of bad) expect([r, pub([r])]).toEqual([r, false])
    for (const lt of [{ ...LT, repo: null }, { ...LT, repo: 'acme' }, { ...LT, repo: 7 }, { ...LT, repo: ['acme/api'] }, { ...LT, branch: ' ' }, { ...LT, branch: 3 }, { ...LT, head_sha: 'abc' }, null, 'x']) expect(pub([row()], lt)).toBe(false)
    expect(pub([row()], { ...LT, base_branch: 'dev' })).toBe(false)
    expect(localTargetPublished(null, { governing_trail: [row()] }, [row()] as never)).toBe(false)
    expect(localTargetPublished(impl(), null, null)).toBe(false)
  })

  // Evidence is never coerced: only a raw full-SHA string (either case) matches; arrays, other types and
  // padded strings fail closed on both the row and the card's target, as do non-string destinations.
  test('malformed head_sha or base_branch evidence never matches (no coercion, no trimming)', () => {
    const shaBad = [[SHA], [[SHA]], { sha: SHA }, 0xaa, ` ${SHA}`, `${SHA} `, `${SHA}\n`, `\t${SHA}`, null, undefined, '', SHA.slice(1)]
    for (const v of shaBad) {
      expect([v, pub([row({}, { head_sha: v })])]).toEqual([v, false])
      expect([v, pub([row()], { ...LT, head_sha: v })]).toEqual([v, false])
      expect([v, pub([row({}, { head_sha: v })], { ...LT, head_sha: v })]).toEqual([v, false])
    }
    for (const v of ['', 0, false, ['main'], ' main', 'main ']) {
      expect([v, pub([row({}, { base_branch: v })])]).toEqual([v, false])
      expect([v, pub([row()], { ...LT, base_branch: v })]).toEqual([v, false])
    }
    for (const v of [0, false, 7]) expect([v, pub([row({}, { base_branch: v })], { ...LT, base_branch: v })]).toEqual([v, false])
    for (const v of [[`feat/x`], ' feat/x', 'feat/x ']) expect([v, pub([row({}, { branch: v })])]).toEqual([v, false])
    expect(pub([row({}, { repo: 'acme/api ' })])).toBe(false)
    expect(pub([row()], { ...LT, repo: ' acme/api' })).toBe(false)
  })

  test('array-wrapped or padded SHA evidence keeps the Publish CTA and Ready to publish', () => {
    const cards = [impl(), C({ id: 'd1', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, local_target: LT }), C({ id: 'b1', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 3, local_target: LT })]
    for (const v of [[SHA], ` ${SHA} `, 7]) {
      const trail = [row({}, { head_sha: v })] as never
      expect(cardPublishState(cards[0]!, cards, [], { governing_trail: trail }, trail)).toMatchObject({ eligible: true })
      const u = partitionWorkstreamUnits(cards, null, { governing_trail: trail }, trail, null).units[0] as Unit
      expect([u.publishIds, u.publishReady]).toEqual([['i1'], true])
    }
  })

  test('no Publish CTA, publish state or Ready to publish unit once the exact head was published', () => {
    const cards = [impl(), C({ id: 'd1', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, local_target: LT }), C({ id: 'b1', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 3, local_target: LT })]
    const unit = (m: unknown, trail: unknown[]) => partitionWorkstreamUnits(cards, null, m, trail as never, null).units[0] as Unit
    expect(cardPublishState(cards[0]!, cards, [], {}, [])).toMatchObject({ eligible: true })
    expect([unit({}, []).publishIds, unit({}, []).publishReady]).toEqual([['i1'], true])
    for (const [m, trail] of [[{}, [row()]], [{ governing_trail: [row()] }, []]] as const) {
      expect(cardPublishState(cards[0]!, cards, [], m, trail as never)).toBeNull()
      const u = unit(m, trail as never)
      expect([u.kind, u.publishIds, u.publishReady, u.state === 'human']).toEqual(['local', [], false, false])
    }
    expect(cardPublishState(cards[0]!, cards, [], {}, [row({ is_superseded: true })] as never)).toMatchObject({ eligible: true })
  })

  // `governing_trail` and the loaded /trail are separate snapshots: a supersession either one knows about vetoes the
  // other's stale active copy of the same decision id.
  test('a supersession in either snapshot vetoes a stale active copy in the other', () => {
    const cards = [impl(), C({ id: 'd1', phase: 'verify-diff', status: 'done', verdict: 'pass', created_at: 2, local_target: LT }), C({ id: 'b1', phase: 'verify-blackbox', status: 'done', verdict: 'pass', created_at: 3, local_target: LT })]
    const p = row({ id: 'p' })
    const q = { id: 'q', decision: 'publish_change', result: 'failed', supersedes_id: 'p', evidence: {} }
    for (const [gov, trail] of [[[p], [{ ...p, is_superseded: true }, q]], [[p], [q]], [[{ ...p, is_superseded: true }], [p]], [[q], [p]], [[p, q], []], [[], [q, p]]]) {
      expect(localTargetPublished(cards[0]!, { governing_trail: gov }, trail as never)).toBe(false)
      expect(cardPublishState(cards[0]!, cards, [], { governing_trail: gov }, trail as never)).toMatchObject({ eligible: true })
    }
    expect(localTargetPublished(cards[0]!, { governing_trail: [p] }, [{ ...q, supersedes_id: 'other' }, { ...p, id: 'r', is_superseded: false }] as never)).toBe(true)
    expect(localTargetPublished(cards[0]!, { governing_trail: [{ ...p, id: undefined }] }, [{ ...q, supersedes_id: null }] as never)).toBe(true)
  })

  // Branch and repo identity match `foundation/validators.validate_default_branch` / `validate_repo_path` on the raw
  // value: a malformed one never matches, even when the card's target and the row agree on it.
  test('malformed branch or repo never matches, even when card and row agree', () => {
    const branches = [' feat/x', 'feat/x ', 'feat x', 'feat/x..y', 'feat/x:y', '-feat', '+feat', 'feat\x00', 'feat\x7f', 'feat\x85', 'feat\u2028', 'feat\u00a0x',
      'feat~1', 'feat^', 'feat?', 'feat*', 'feat[x', 'feat\\x', 'feat@{1}', 'feat.lock', 'feat.lock/x', '/feat', 'feat/', 'feat//x', 'feat/.x', '.feat', 'feat.', '@', 'HEAD', '', 'holdout/x']
    for (const v of branches) expect([v, pub([row({}, { branch: v })], { ...LT, branch: v })]).toEqual([v, false])
    for (const v of ['feat/x.lockx', 'feat@x', 'feat-x', 'HEADS', 'xHEAD', '@x', 'x@', 'feat/x.y', 'a+b']) expect([v, pub([row({}, { branch: v })], { ...LT, branch: v })]).toEqual([v, true])
    for (const v of ['../api', './api', 'acme/..', 'acme/.', '-acme/api', 'acme/-api', 'acme/api/..', 'acme//api', 'holdout/api']) {
      expect([v, pub([row({}, { repo: v })], { ...LT, repo: v })]).toEqual([v, false])
    }
    for (const v of ['acme/a-p.i', 'a.b/c_d', 'g/s/x-']) expect([v, pub([row({}, { repo: v })], { ...LT, repo: v })]).toEqual([v, true])
  })
})
