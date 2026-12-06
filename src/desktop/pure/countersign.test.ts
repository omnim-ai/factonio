import { describe, expect, test } from 'bun:test'
import type { Card, TrailDecision, Unit, WorkstreamPanel } from '../types/domain'
import { COUNTERSIGN_DECISION, countersignCovers, countersignForUnit, countersignNamesCard, countersignRows, countersignedCardIds, fullSha, isRepoPath } from './countersign'
import type { CountersignTarget } from './countersign'
import { panelTone } from './panels'
import { collapsedUnitAttentionSubtitle, collapsedWorkstreamAttentionSubtitle, unitAttentionFallbacks, unitPanelAttentionSummaries } from './summaries'
import { countersignCoverage, effectiveWsState, initiativeState, isAttention, isUnresolvedReject, partitionWorkstreamUnits, statusBucket, withUnitGate, wsState } from './workstreams'
import { computeWorkstreamPanels } from './panels'
import { humanDecision, resultTone } from './trail'

// Twin of `tests/test_tenant_first_cards_pagination.py` `COUNTERSIGN_PARITY`: the same named cases and outcomes.
const H = 'a'.repeat(40)
const O = 'b'.repeat(40)

const pr = (head: string | null = H) => ({ repo: 'acme/api', number: 7, url: 'https://github.com/acme/api/pull/7', head_sha: head })

const wire = (id: string, phase: string, at: number, extra: Record<string, unknown> = {}): Card => ({
  id, phase, status: 'done', created_at: at, started_at: null, workstream: 'ws', title: `[${phase}] ${id}`, parents: [], pr: null, local_target: null,
  unit: null, verdict: null, block_kind: null, block_reason: null, last_error: null, summary: null, panel_id: null, panel_vendor: null, ...extra
}) as unknown as Card

function cs(over: Record<string, unknown> = {}, ev: Record<string, unknown> = {}): TrailDecision {
  return {
    id: 'd_cs1', ts: '2026-01-02T00:00:00Z', workstream: 'ws', decision: COUNTERSIGN_DECISION, phase: 'merge', result: 'countersigned', actor: 'cli',
    why: 'flaky e2e accepted', is_superseded: false, evidence: { change_id: 7, repo: 'acme/api', head_sha: H, verify_card_ids: ['v1'], ...ev }, ...over
  } as TrailDecision
}

function csCards(o: { head?: string | null; v1?: Record<string, unknown>; v2?: Record<string, unknown>; extra?: Card[] } = {}): Card[] {
  const head = o.head === undefined ? H : o.head
  return [
    wire('b1', 'build', 1, { pr: pr(head) }),
    wire('v1', 'verify-code', 2, { pr: pr(head), verdict: 'reject', summary: 'Unsafe parser', ...o.v1 }),
    wire('v2', 'verify-behavior', 3, { pr: pr(head), verdict: 'pass', ...o.v2 }),
    ...(o.extra ?? [])
  ]
}

const PANEL = () => [['reject', 'openai'], ['pass', 'anthropic']].map(([v, vendor], i) => wire(`p${i}`, 'verify-code', 2.5 + i, { pr: pr(), verdict: v, panel_id: 'vp_1', panel_vendor: vendor }))
const GATE = { target_mode: 'pr', pr_number: 7, repo_slug: 'acme-api', ts: '2099-01-01T00:00:00Z' }
const MERGED = { merged_prs: [{ number: 7, repo: 'acme/api' }] }

type Expect = [string, string, string | undefined, boolean, boolean, boolean]
const COVERED: Expect = ['countersigned', 'Countersigned', 'muted', true, false, false]
const REJECTED: Expect = ['attention', 'Rejected', 'bad', false, false, false]

const PARITY: Record<string, [Card[], Record<string, unknown>, TrailDecision[], Expect, string]> = {
  pre_land_covered: [csCards(), {}, [cs()], COVERED, 'active'],
  no_countersign: [csCards(), {}, [], REJECTED, 'attention'],
  merged_and_covered: [csCards(), MERGED, [cs()], ['merged', 'Countersigned', 'muted', true, true, true], 'completed'],
  merged_uncovered: [csCards(), MERGED, [], ['merged', 'Merged', 'ok', false, true, true], 'completed'],
  revoked: [csCards(), {}, [cs({ is_superseded: true })], REJECTED, 'attention'],
  head_moved: [csCards({ head: O }), {}, [cs()], REJECTED, 'attention'],
  headless_cards: [csCards({ head: null }), {}, [cs()], COVERED, 'active'],
  partial_failing_set: [csCards({ v2: { verdict: 'inconclusive' } }), {}, [cs()], REJECTED, 'attention'],
  inconclusive_covered: [csCards({ v1: { verdict: 'inconclusive' } }), {}, [cs()], COVERED, 'active'],
  other_change: [csCards(), {}, [cs({}, { change_id: 8 })], REJECTED, 'attention'],
  agent_actor: [csCards(), {}, [cs({ actor: null })], REJECTED, 'attention'],
  newer_retry_round: [csCards({ extra: [wire('b2', 'build', 4, { pr: pr(), status: 'running' })] }), {}, [cs()], ['running', 'Building', 'info', false, false, false], 'active'],
  pending_lane: [csCards({ v2: { verdict: null, status: 'ready' } }), {}, [cs()], REJECTED, 'attention'],
  hard_block_wins: [csCards({ extra: [wire('x', 'verify-behavior', 4, { pr: pr(), status: 'blocked' })] }), {}, [cs()], REJECTED, 'attention'],
  needs_input_wins: [csCards({ v2: { verdict: null, status: 'blocked', block_kind: 'needs_input' } }), {}, [cs()], ['needs_input', 'Needs reply', 'warn', false, false, false], 'attention'],
  mechanical_fail_wins: [csCards(), { mechanical_verifications: [{ ...GATE, status: 'fail' }] }, [cs()], ['attention', 'Blocked', 'bad', true, false, false], 'attention'],
  ci_wait_wins: [csCards(), { mechanical_verifications: [{ ...GATE, status: 'pending' }] }, [cs()], ['gate_wait', 'Waiting on CI', 'warn', true, false, false], 'active'],
  panel_covered: [csCards({ v1: { verdict: 'pass' }, extra: PANEL() }), {}, [cs({}, { verify_card_ids: [], panel_id: 'vp_1' })], COVERED, 'active'],
  panel_uncovered: [csCards({ v1: { verdict: 'pass' }, extra: PANEL() }), {}, [cs()], REJECTED, 'attention'],
  covered_panel_mechanical_fail: [
    csCards({ v1: { verdict: 'pass' }, extra: PANEL() }),
    { mechanical_verifications: [{ ...GATE, status: 'fail' }], panel_summaries: { vp_1: { headline: 'Vendors split on the parser', detail: 'openai rejects.' } } },
    [cs({}, { verify_card_ids: [], panel_id: 'vp_1' })], ['attention', 'Blocked', 'bad', true, false, false], 'attention'
  ]
}

// A live `change_gates` snapshot of PR acme/api#7 at `H` after Build `b1`, plus a passed Mechanical Verification receipt.
function live(checks: string[] = [], over: Record<string, unknown> = {}): Record<string, unknown> {
  const snap = { forge: 'github', repo_slug: 'acme/api', change_id: 7, state: 'open', ok: true, head_sha: H, checked_at: '2099-01-01T00:00:00Z', ci: { checks: checks.map((status, i) => ({ name: `c${i}`, status })) }, ...over }
  return { mechanical_verifications: [{ ...GATE, status: 'pass', mechanical_checks: { status: 'pass' } }], change_gates: [snap] }
}
const HELD_FAIL: Expect = ['attention', 'Blocked', 'bad', true, false, false]
const HELD_WAIT: Expect = ['gate_wait', 'Waiting on CI', 'warn', true, false, false]
const gatesOf = (m: Record<string, unknown>) => m.change_gates as unknown[]

Object.assign(PARITY, {
  live_ci_running: [csCards(), live(['pass', 'running']), [cs()], HELD_WAIT, 'active'],
  live_ci_queued: [csCards(), live(['queued']), [cs()], HELD_WAIT, 'active'],
  live_ci_failed: [csCards(), live(['pass', 'fail']), [cs()], HELD_FAIL, 'attention'],
  live_ci_optional_fail_passes: [csCards(), live([], { ci: { checks: [{ name: 'lint', status: 'fail', optional: true }, { name: 'test', status: 'pass' }] } }), [cs()], COVERED, 'active'],
  live_ci_passed: [csCards(), live(['pass', 'skipped']), [cs()], COVERED, 'active'],
  live_no_required_checks: [csCards(), live([], { has_required_checks: false }), [cs()], COVERED, 'active'],
  live_checks_unreported: [csCards(), live(), [cs()], HELD_WAIT, 'active'],
  live_ci_truncated: [csCards(), live([], { ci: { checks: [{ name: 't', status: 'pass' }], checks_truncated: true } }), [cs()], HELD_WAIT, 'active'],
  live_rollup_pending: [csCards(), live([], { ci: { checks: [{ name: 't', status: 'pass' }], head_rollup_state: 'PENDING' } }), [cs()], HELD_WAIT, 'active'],
  live_forge_unreachable: [csCards(), live([], { ok: false, head_sha: null, ci: null }), [cs()], ['attention', 'CI unavailable', 'warn', true, false, false], 'attention'],
  live_outdated_head: [csCards(), live(['pass'], { head_sha: O }), [cs()], HELD_WAIT, 'active'],
  live_pre_build_snapshot: [csCards().map(c => (c.id === 'b1' ? ({ ...c, started_at: 4_102_444_801 } as Card) : c)), live(['pass']), [cs()], HELD_WAIT, 'active'],
  live_error_names_other_head: [csCards(), live([], { ok: false, head_sha: O }), [cs()], COVERED, 'active'],
  live_newest_snapshot_wins: [csCards(), { change_gates: [...gatesOf(live(['fail'], { checked_at: '2098-01-01T00:00:00Z' })), ...gatesOf(live(['pass']))] }, [cs()], COVERED, 'active'],
  live_other_change_ignored: [csCards(), live(['fail'], { change_id: 8 }), [cs()], COVERED, 'active'],
  live_other_repo_ignored: [csCards(), live(['fail'], { repo_slug: 'acme/web' }), [cs()], COVERED, 'active'],
  live_local_forge_ignored: [csCards(), live(['fail'], { forge: 'local' }), [cs()], COVERED, 'active'],
  live_closed_change_ignored: [csCards(), live(['fail'], { state: 'closed' }), [cs()], COVERED, 'active'],
  live_bad_checked_at_ignored: [csCards(), live(['fail'], { checked_at: 'yesterday' }), [cs()], COVERED, 'active'],
  live_fail_after_merge_ignored: [csCards(), { ...live(['fail']), ...MERGED }, [cs()], ['merged', 'Countersigned', 'muted', true, true, true], 'completed'],
  live_ci_fail_holds_uncovered_rejection: [csCards(), live(['fail']), [], REJECTED, 'attention'],
  live_ci_fail_holds_passed_unit: [csCards({ v1: { verdict: 'pass' } }), live(['fail']), [], ['attention', 'Blocked', 'bad', false, false, false], 'attention'],
  live_ci_pass_keeps_passed_unit: [csCards({ v1: { verdict: 'pass' } }), live(['pass']), [], ['done', 'Passed', 'ok', false, false, true], 'completed']
} satisfies typeof PARITY)

function partition(cards: Card[], meta: Record<string, unknown>, rows: TrailDecision[], trail: TrailDecision[] = []) {
  const wsMeta = { ...meta, governing_trail: rows }
  return { wsMeta, part: partitionWorkstreamUnits(cards, cards, wsMeta, trail, computeWorkstreamPanels(cards, trail)) }
}

describe('Python / TypeScript Countersigned parity', () => {
  for (const [name, [cards, meta, rows, want, ws]] of Object.entries(PARITY)) {
    test(name, () => {
      const { wsMeta, part } = partition(cards, meta, rows)
      expect(part.units.length).toBe(1)
      const u = part.units[0]!
      expect([u.state, u.badge, u.tone, u.countersigned, u.merged, u.isComplete]).toEqual(want)
      expect(effectiveWsState(cards, wsMeta, [])).toBe(ws)
      expect(u.countersign?.id ?? null).toBe(u.countersigned ? 'd_cs1' : null)
    })
  }
  test('a supersession either snapshot knows about vetoes a stale active countersign copy', () => {
    const cards = csCards()
    const covered = (rows: TrailDecision[], trail: TrailDecision[]) => partition(cards, {}, rows, trail).part.units[0]!.countersigned
    expect(covered([cs({ is_superseded: true })], [cs()])).toBe(false)
    expect(covered([cs()], [cs({ is_superseded: true })])).toBe(false)
    expect(covered([cs()], [cs({ id: 'd_rv', result: 'revoked', supersedes_id: 'd_cs1' })])).toBe(false)
    expect(covered([cs()], [cs()])).toBe(true)
  })
  test('/trail rows count like governing_trail rows', () => {
    const cards = csCards()
    const { part } = partition(cards, {}, [], [cs()])
    expect(part.units[0]!.state).toBe('countersigned')
    expect(effectiveWsState(cards, {}, [cs()])).toBe('active')
  })
})

describe('Countersigned Unit wiring', () => {
  test('covered verdicts leave attention, buckets and wsState; the sidebar parts read countersigned', () => {
    const cards = csCards()
    const meta = { governing_trail: [cs()] }
    expect(isUnresolvedReject(cards[1], cards, meta, [])).toBe(false)
    expect(isUnresolvedReject(cards[1], cards)).toBe(true)
    expect(isAttention(cards[1]!, cards, meta, [])).toBe(false)
    expect(statusBucket(cards[1]!, cards, meta, [])).toBe('done')
    expect(wsState(cards, meta, [])).toBe('completed')
    const { part } = partition(cards, {}, [cs()])
    const u = part.units[0]!
    expect([u.panelHold, u.flow.diff, u.flow.bb]).toEqual([null, 'countersigned', 'done'])
    expect(part.prs[0]).toMatchObject({ state: 'countersigned', words: 'countersigned' })
    expect(initiativeState('completed', part.units)).toBe('active')
    expect(u.word).toBe('countersigned')
  })
  test('merged + countersigned PR chip, flow and word', () => {
    const { part } = partition(csCards(), MERGED, [cs()])
    expect(part.prs[0]).toMatchObject({ state: 'merged', words: 'merged · countersigned' })
    expect(part.units[0]!.word).toBe('merged, countersigned')
    const plain = partition(csCards(), MERGED, []).part
    expect(plain.prs[0]).toMatchObject({ state: 'merged', words: 'merged' })
    const retry = partition(csCards({ extra: [wire('b2', 'build', 4, { pr: pr() }), wire('v3', 'verify-code', 5, { pr: pr(), verdict: 'reject' })] }), {}, [cs({}, { verify_card_ids: ['v3'] })]).part
    expect(retry.prs[0]).toMatchObject({ state: 'countersigned', words: 'countersigned · Retry 1' })
  })
  test('an inconclusive or panel node reads countersigned; a running lane is never covered and keeps the chip running', () => {
    const inc = partition(csCards({ v1: { verdict: 'inconclusive' } }), {}, [cs()]).part.units[0]!
    expect(inc.flow.diff).toBe('countersigned')
    const panel = partition(csCards({ v1: { verdict: 'pass' }, extra: PANEL() }), {}, [cs({}, { verify_card_ids: [], panel_id: 'vp_1' })]).part.units[0]!
    expect([panel.flow.diff, panel.panelHold, panel.activePanelIds]).toEqual(['countersigned', null, ['vp_1']])
    const uncovered = partition(csCards({ v1: { verdict: 'pass' }, extra: PANEL() }), {}, []).part.units[0]!
    expect([uncovered.flow.diff, uncovered.panelHold]).toEqual(['attention', 'reject'])
    const running = partition(csCards({ v2: { status: 'running' } }), {}, [cs()]).part
    expect([running.units[0]!.state, running.prs[0]!.state]).toEqual(['attention', 'running'])
  })
  test('a failing or waiting Merge Gate holds a countersigned Unit like a passed one', () => {
    const u = partition(csCards(), {}, [cs()]).part.units[0]!
    const gate = (ci: string) => ({ snapshot: true, unreachable: false, ci: { state: ci } }) as unknown as Parameters<typeof withUnitGate>[1]
    expect([withUnitGate(u, gate('fail')).badge, withUnitGate(u, gate('fail')).isComplete]).toEqual(['Blocked', false])
    expect(withUnitGate(u, gate('running')).badge).toBe('Waiting on CI')
    expect(withUnitGate(u, gate('pass')).badge).toBe('Countersigned')
  })
  test('a local branch countersign pins the branch and its target repo', () => {
    const t = { repo: 'acme/api', branch: 'feat/x', head_sha: H }
    const cards = [wire('b1', 'build', 1, { local_target: t }), wire('v1', 'verify-code', 2, { local_target: t, verdict: 'reject' })]
    expect(partition(cards, {}, [cs({}, { change_id: 'feat/x' })]).part.units[0]!.state).toBe('countersigned')
    expect(partition(cards, {}, [cs()]).part.units[0]!.badge).toBe('Rejected')
    const noRepo = cards.map(c => ({ ...c, local_target: { branch: 'feat/x', head_sha: H } })) as Card[]
    expect(partition(noRepo, {}, [cs({}, { change_id: 'feat/x' })]).part.units[0]!.badge).toBe('Rejected')
  })
  test('a pre-PR or repo-less unit, two card heads and a second failing panel are never covered', () => {
    const prePr = [wire('b1', 'build', 1), wire('v1', 'verify-code', 2, { verdict: 'reject', parents: ['b1'] })]
    expect(partition(prePr, {}, [cs()]).part.units[0]!.badge).toBe('Rejected')
    const noRepo = csCards().map(c => ({ ...c, pr: { ...pr(), repo: '' } })) as Card[]
    expect(partition(noRepo, {}, [cs()]).part.units[0]!.badge).toBe('Rejected')
    const twoHeads = csCards({ v2: { verdict: 'reject', pr: pr(O) } })
    expect(partition(twoHeads, {}, [cs({}, { verify_card_ids: ['v1', 'v2'] })]).part.units[0]!.countersigned).toBe(false)
    const lanes = [...PANEL(), ...PANEL().map(c => ({ ...c, id: `q${c.id}`, phase: 'verify-behavior', panel_id: 'vp_2', created_at: Number(c.created_at) + 1 }) as Card)]
    const twoPanels = csCards({ v1: { verdict: 'pass' }, extra: lanes })
    expect(partition(twoPanels, {}, [cs({}, { verify_card_ids: [], panel_id: 'vp_1' })]).part.units[0]!.countersigned).toBe(false)
    const pendingPanel = csCards({ v1: { verdict: 'pass' }, extra: PANEL().map(c => ({ ...c, verdict: 'pass' }) as Card) })
    expect(partition(pendingPanel, {}, [cs({}, { verify_card_ids: [], panel_id: 'vp_1' })]).part.units[0]!.state).toBe('queued')
  })
  test('countersignCoverage is empty without meta / trail or rows, cached per identity', () => {
    const cards = csCards()
    expect(countersignCoverage(cards).byCard.size).toBe(0)
    expect(countersignCoverage('x' as unknown as Card[], {}, []).byCard.size).toBe(0)
    expect(countersignCoverage(cards, {}, []).byUnit.size).toBe(0)
    const meta = { governing_trail: [cs()] }
    const a = countersignCoverage(cards, meta, [])
    expect([...a.byCard.keys()]).toEqual(['v1'])
    expect([...a.byUnit.keys()]).toEqual(['pr:acme/api#7'])
    expect(countersignCoverage(cards, meta, [])).not.toBe(a)
    const trail: TrailDecision[] = []
    const b = countersignCoverage(cards, meta, trail)
    expect(countersignCoverage(cards, meta, trail)).toBe(b)
    expect(countersignCoverage(cards, { governing_trail: [] }, trail).byCard.size).toBe(0)
    expect(countersignCoverage(cards, null, [cs()]).byCard.size).toBe(1)
  })
})

describe('countersignCovers', () => {
  const target = (o: Partial<CountersignTarget> = {}): CountersignTarget => ({ repo: 'acme/api', changeId: 7, cardIds: ['v1'], panelId: null, heads: [H], ...o })
  test('covers only an exact active countersign', () => {
    expect(countersignCovers(cs(), target())).toBe(true)
    expect(countersignCovers(cs({ actor: 'human' }), target({ repo: 'ACME/Api', heads: [] }))).toBe(true)
    expect(countersignCovers(cs({}, { head_sha: H.toUpperCase(), verify_card_ids: ['v0', 'v1', 3] }), target())).toBe(true)
    expect(countersignCovers(cs({}, { schema_version: 1 }), target())).toBe(true)
    const misses: [TrailDecision | unknown, CountersignTarget][] = [
      [cs({ decision: 'countersign' }), target()], [cs({ result: 'revoked' }), target()], [cs({ is_superseded: null }), target()],
      [cs({ is_superseded: true }), target()], [cs({ actor: 'worker' }), target()], [cs({ evidence: null }), target()],
      [cs({}, { schema_version: 2 }), target()], [cs({}, { schema_version: '1' }), target()], [cs({}, { verify_card_ids: 'v1' }), target()],
      [cs({}, { head_sha: 'a'.repeat(39) }), target()], [cs(), target({ heads: [O] })], [cs(), target({ heads: [H, O] })],
      [cs(), target({ cardIds: [], panelId: null })], [cs(), target({ repo: 'acme/web' })], [cs({}, { repo: 'acme/../api' }), target({ repo: 'acme/../api' })],
      [cs(), target({ changeId: 8 })], [cs(), target({ changeId: '7' })], [cs({}, { change_id: 0 }), target({ changeId: 0 })],
      [cs({}, { change_id: '' }), target({ changeId: '' })], [cs({}, { change_id: 7.5 }), target({ changeId: 7.5 })],
      [cs(), target({ cardIds: ['v1', 'v2'] })], [cs(), target({ panelId: 'vp_1' })], [null, target()], ['x', target()]
    ]
    for (const [row, t] of misses) expect(countersignCovers(row, t)).toBe(false)
    expect(countersignCovers(cs({}, { panel_id: 'vp_1', verify_card_ids: [] }), target({ cardIds: [], panelId: 'vp_1' }))).toBe(true)
    expect(countersignCovers(cs({}, { panel_id: 'vp_1' }), target())).toBe(true)
    expect(countersignCovers(cs({}, { change_id: 'feat/x' }), target({ changeId: 'feat/x' }))).toBe(true)
  })
  test('countersignForUnit picks the newest covering row (first on a tie); null target or none covers: null', () => {
    const older = cs({ id: 'd_1', ts: '2026-01-01T00:00:00Z' })
    const newer = cs({ id: 'd_2', ts: '2026-01-03T00:00:00Z' })
    const tie = cs({ id: 'd_3', ts: '2026-01-03T00:00:00Z' })
    const t = target()
    expect(countersignForUnit(t, [older, newer, tie])?.id).toBe('d_2')
    expect(countersignForUnit(t, [newer, older])?.id).toBe('d_2')
    expect(countersignForUnit(t, [cs({ id: 'd_4', ts: null }), cs({ id: 'd_5', ts: 'bogus' })])?.id).toBe('d_4')
    expect(countersignForUnit(t, [cs({ id: 'd_6', ts: null }), older])?.id).toBe('d_1')
    expect(countersignForUnit(t, [cs({ result: 'revoked' })])).toBeNull()
    expect(countersignForUnit(null, [older])).toBeNull()
  })
  test('rows, named cards, covered ids and the moved grammar helpers', () => {
    expect(countersignRows({ governing_trail: [cs({ id: 'g' }), { decision: 'land_change' }] }, [cs({ id: 't' }), null, 'x']).map(d => d.id)).toEqual(['t', 'g'])
    expect(countersignRows(null, null)).toEqual([])
    const row = cs({}, { panel_id: 'vp_1' })
    expect(countersignNamesCard(row, wire('v1', 'verify-code', 1))).toBe(true)
    expect(countersignNamesCard(row, wire('p0', 'verify-code', 1, { panel_id: 'vp_1' }))).toBe(true)
    expect(countersignNamesCard(row, wire('p9', 'verify-code', 1, { panel_id: 'vp_2' }))).toBe(false)
    expect(countersignNamesCard(cs(), wire('x', 'verify-code', 1))).toBe(false)
    expect(countersignNamesCard(cs({}, { panel_id: null }), wire('x', 'verify-code', 1, { panel_id: null }))).toBe(false)
    expect(countersignNamesCard(null, wire('v1', 'verify-code', 1))).toBe(false)
    expect(countersignNamesCard(cs(), null)).toBe(false)
    const ids = countersignedCardIds([{ covered: [wire('a', 'verify-code', 1), null], countersign: cs() }, { covered: [wire('b', 'verify-code', 1)], countersign: null }])
    expect([...ids.keys()]).toEqual(['a'])
    expect([isRepoPath('acme/api'), isRepoPath('acme'), isRepoPath('acme/-x'), isRepoPath('./x'), isRepoPath('acme/holdout'), isRepoPath(3)]).toEqual([true, false, false, false, false, false])
    expect([fullSha(H.toUpperCase()), fullSha(` ${H}`), fullSha(7)]).toEqual([H, null, null])
  })
})

describe('Countersigned sidebar copy', () => {
  test('panel tone, trail title and tones', () => {
    const p = (consensus: string, id = 'vp_1') => ({ id, consensus }) as Pick<WorkstreamPanel, 'id' | 'consensus'>
    const row = cs({}, { panel_id: 'vp_1' })
    expect([panelTone(p('reject'), row), panelTone(p('inconclusive'), row), panelTone(p('pass'), row), panelTone(p('reject', 'vp_2'), row), panelTone(p('reject'), null)]).toEqual(['muted', 'muted', 'pass', 'reject', 'reject'])
    expect(humanDecision(COUNTERSIGN_DECISION)).toBe('Rejection countersigned')
    expect([resultTone('countersigned'), resultTone('revoked')]).toEqual(['info', 'warn'])
  })
  test('a covered panel never leads the collapsed Workstream or Unit attention subtitle', () => {
    const [cards, meta, rows] = PARITY.covered_panel_mechanical_fail!
    const subtitles = (r: TrailDecision[], m: Record<string, unknown> = meta) => {
      const wsMeta = { ...m, governing_trail: r }
      const panels = computeWorkstreamPanels(cards, r)
      const u = partitionWorkstreamUnits(cards, cards, wsMeta, [], panels).units[0]!
      const unit = collapsedUnitAttentionSubtitle({ open: false, unit: u, wsCards: cards, panelSummaries: unitPanelAttentionSummaries(m.panel_summaries, panels, u), gateSummary: null, fallbacks: unitAttentionFallbacks(panels, u) })
      return [collapsedWorkstreamAttentionSubtitle({ open: false, state: 'attention', wsCards: cards, meta: wsMeta, units: [u], panels }), unit]
    }
    const held = { text: 'AI checks held', tone: 'bad' as const }
    expect(subtitles(rows)).toEqual([held, held])
    const split = { text: 'Vendors split on the parser', tone: 'bad' as const }
    expect(subtitles([])).toEqual([split, split])
    const dissent = { text: 'openai reject vs anthropic pass', tone: 'bad' as const }
    expect(subtitles([], { ...meta, panel_summaries: {} })).toEqual([dissent, dissent])
  })
  test('covered checks never lead the collapsed attention subtitles', () => {
    const cards = csCards({ extra: [wire('x', 'verify-behavior', 4, { pr: pr(), status: 'blocked', block_reason: 'Disk full' })] })
    const unit: { state: string; tone: string; cards: Card[]; countersign: TrailDecision | null } = { state: 'attention', tone: 'bad', cards, countersign: cs() }
    const sub = (u: typeof unit) => collapsedUnitAttentionSubtitle({ open: false, unit: u, wsCards: cards, panelSummaries: [], gateSummary: null, fallbacks: [] })
    expect(sub(unit)?.text).toBe('Disk full')
    expect(sub({ ...unit, cards: cards.slice(0, 3), countersign: cs() })).toBeNull()
    expect(sub({ ...unit, cards: cards.slice(0, 3), countersign: null })?.text).toBe('Unsafe parser')
    const ws = (u: Partial<Unit>) => collapsedWorkstreamAttentionSubtitle({ open: false, state: 'attention', wsCards: cards.slice(0, 3), meta: null, units: [{ state: 'attention', cards: cards.slice(0, 3), ...u }], panels: [] })
    expect(ws({ countersign: cs() })).toBeNull()
    expect(ws({ countersign: null })?.text).toBe('Unsafe parser')
    expect(ws({ merged: true })).toBeNull()
  })
})
