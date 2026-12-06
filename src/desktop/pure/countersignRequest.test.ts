import { describe, expect, test } from 'bun:test'
import type { Card, TrailDecision } from '../types/domain'
import { settledCallouts } from './countersign'
import { countersignBody, countersignCovers, countersignFailure, countersignRecordView, countersignRequest, countersignSuccess, countersignTargetKey } from './countersignRequest'
import type { CountersignRequest } from './countersignRequest'
import { computeWorkstreamPanels } from './panels'
import { calloutKindLabel } from './sidebar'
import { partitionWorkstreamUnits, unitFailingTarget } from './workstreams'

const H = 'a'.repeat(40)
const O = 'b'.repeat(40)
const pr = (head: string | null = H, repo = 'acme/api') => ({ repo, number: 7, url: 'https://github.com/acme/api/pull/7', head_sha: head })

const wire = (id: string, phase: string, at: number, extra: Record<string, unknown> = {}): Card => ({
  id, phase, status: 'done', created_at: at, started_at: null, workstream: 'ws', title: `[${phase}] ${id}`, parents: [], pr: pr(), local_target: null,
  unit: null, verdict: null, block_kind: null, block_reason: null, last_error: null, summary: null, panel_id: null, panel_vendor: null, ...extra
}) as unknown as Card

const cards = (v1: Record<string, unknown> = {}, v2: Record<string, unknown> = {}, extra: Card[] = []) => [
  wire('b1', 'build', 1), wire('v1', 'verify-code', 2, { verdict: 'reject', summary: 'Unsafe parser', ...v1 }), wire('v2', 'verify-behavior', 3, { verdict: 'pass', ...v2 }), ...extra
]

const PANEL = (lane: Record<string, unknown> = {}) => [['reject', 'openai'], ['pass', 'anthropic']].map(([v, vendor], i) => wire(`p${i}`, 'verify-code', 2.5 + i, { verdict: v, panel_id: 'vp_1', panel_vendor: vendor, ...(i ? {} : lane) }))

const cs = (ev: Record<string, unknown> = {}): TrailDecision => ({
  id: 'd_cs1', ts: '2026-01-02T00:00:00Z', workstream: 'ws', decision: 'countersign_rejection', phase: 'merge', result: 'countersigned', actor: 'human',
  why: 'accepted', is_superseded: false, evidence: { change_id: 7, repo: 'acme/api', head_sha: H, verify_card_ids: ['v1'], ...ev }
}) as TrailDecision

function request(cs: Card[], meta: Record<string, unknown> = {}, ws: unknown = 'ws') {
  const panels = computeWorkstreamPanels(cs, [])
  const units = partitionWorkstreamUnits(cs, cs, meta, [], panels).units
  expect(units.length).toBe(1)
  return countersignRequest(units[0]!, panels, ws)
}

const REQ: CountersignRequest = { repo: 'acme/api', change_id: 7, expected_head_sha: H, verify_card_ids: ['v1'], panel_id: null, workstream: 'ws' }
const GATE = { target_mode: 'pr', pr_number: 7, repo_slug: 'acme-api', ts: '2099-01-01T00:00:00Z' }

describe('countersignRequest: the exact failing set of an open round', () => {
  test('a rejected Code Check pins repo, PR, full head, card and workstream', () => {
    expect(request(cards())).toEqual(REQ)
  })

  test('an inconclusive check, and every failing card sorted', () => {
    expect(request(cards({ verdict: 'inconclusive' }))?.verify_card_ids).toEqual(['v1'])
    expect(request(cards({}, { verdict: 'inconclusive' }))?.verify_card_ids).toEqual(['v1', 'v2'])
  })

  test('a rejecting panel is named by id with no card ids; an uppercase head is lowercased', () => {
    expect(request(cards({ verdict: 'pass' }, {}, PANEL()))).toEqual({ ...REQ, verify_card_ids: [], panel_id: 'vp_1' })
    expect(request(cards({ pr: pr(H.toUpperCase()) }))?.expected_head_sha).toBe(H)
  })

  test('unitFailingTarget: null without a settled failing set', () => {
    const passed = cards({ verdict: 'pass' })
    const unit = partitionWorkstreamUnits(passed, passed, {}, [], []).units[0]!
    expect(unitFailingTarget(unit, [])).toBeNull()
    expect(unitFailingTarget({ key: 'pr:acme/api#7', cards: cards() }, [])).toEqual({ repo: 'acme/api', changeId: 7, cardIds: ['v1'], panelId: null, heads: [H] })
  })

  test('an empty workstream is omitted; an unsafe one hides the action', () => {
    expect(request(cards(), {}, '')?.workstream).toBeNull()
    expect(request(cards(), {}, null)?.workstream).toBeNull()
    expect(request(cards(), {}, 'bad slug')).toBeNull()
    expect(request(cards(), {}, 42)).toBeNull()
    expect(request(cards(), {}, 'ws/holdout/x')).toBeNull()
  })

  const HIDDEN: Record<string, [Card[], Record<string, unknown>?]> = {
    already_countersigned: [cards(), { governing_trail: [cs()] }],
    merged: [cards(), { merged_prs: [{ number: 7, repo: 'acme/api' }] }],
    headless: [[wire('b1', 'build', 1, { pr: pr(null) }), wire('v1', 'verify-code', 2, { verdict: 'reject', pr: pr(null) })]],
    two_heads: [cards({}, { verdict: 'reject', pr: pr(O) })],
    covered_card_without_head: [cards({}, { verdict: 'reject', pr: pr(null) })],
    covered_card_with_short_head: [cards({}, { verdict: 'reject', pr: pr('abc1234') })],
    panel_lane_without_head: [cards({ verdict: 'pass' }, {}, PANEL({ pr: pr(null) }))],
    panel_lane_on_other_head: [cards({ verdict: 'pass' }, {}, PANEL({ pr: pr(O) }))],
    pending_lane: [cards({}, { verdict: null, status: 'ready' })],
    running_lane: [cards({}, { verdict: null, status: 'running' })],
    newer_retry_build: [cards({}, {}, [wire('b2', 'build', 4, { status: 'running' })])],
    needs_input: [cards({}, { verdict: null, status: 'blocked', block_kind: 'needs_input' })],
    hard_block: [cards({}, {}, [wire('x', 'verify-behavior', 4, { status: 'blocked' })])],
    mechanical_fail: [cards(), { mechanical_verifications: [{ ...GATE, status: 'fail' }] }],
    mechanical_pending: [cards(), { mechanical_verifications: [{ ...GATE, status: 'pending' }] }],
    passed: [cards({ verdict: 'pass' })],
    pending_panel: [cards({ verdict: 'pass' }, {}, PANEL({ verdict: null, status: 'running' }))],
    single_segment_repo: [cards().map(c => ({ ...c, pr: pr(H, 'acme') }) as Card)],
    unsafe_card_id: [[wire('b1', 'build', 1), wire('-v1', 'verify-code', 2, { verdict: 'reject' })]],
    holdout_card_id: [[wire('b1', 'build', 1), wire('holdout', 'verify-code', 2, { verdict: 'reject' })]],
    local_branch: [[wire('b1', 'build', 1, { pr: null, local_target: { repo: 'acme/api', branch: 'feat/x', head_sha: H } }), wire('v1', 'verify-code', 2, { verdict: 'reject', pr: null, local_target: { repo: 'acme/api', branch: 'feat/x', head_sha: H } })]],
  }
  for (const [name, [cs0, meta]] of Object.entries(HIDDEN)) test(`hidden: ${name}`, () => expect(request(cs0, meta)).toBeNull())
})

describe('countersignBody and countersignCovers', () => {
  test('the body trims the rationale, confirms, and omits empty optional fields', () => {
    expect(countersignBody(REQ, '  risk ok \n')).toEqual({ repo: 'acme/api', change_id: 7, expected_head_sha: H, verify_card_ids: ['v1'], workstream: 'ws', why: 'risk ok', confirmed: true })
    expect(countersignBody({ ...REQ, verify_card_ids: [], panel_id: 'vp_1', workstream: null }, 'x')).toEqual({ repo: 'acme/api', change_id: 7, expected_head_sha: H, panel_id: 'vp_1', why: 'x', confirmed: true })
  })

  test('the body copies the card ids', () => {
    const req = { ...REQ, verify_card_ids: ['v1'] }
    const body = countersignBody(req, 'x')
    body.verify_card_ids?.push('v9')
    expect(req.verify_card_ids).toEqual(['v1'])
  })

  test('covers lists Code, Behavior, other checks, then the panel', () => {
    const cs0 = [...cards({}, { verdict: 'reject' }), wire('v3', 'verify-other', 4)]
    expect(countersignCovers(REQ, cs0)).toEqual(['Code Check'])
    expect(countersignCovers({ ...REQ, verify_card_ids: ['v3', 'v2', 'v1'], panel_id: 'vp_1' }, cs0)).toEqual(['Code Check', 'Behavior Check', 'Verify Check', 'Verification Panel'])
    expect(countersignCovers({ ...REQ, verify_card_ids: ['v2'] }, [wire('v2', 'verify-blackbox', 1)])).toEqual(['Behavior Check'])
    expect(countersignCovers({ ...REQ, verify_card_ids: ['x'] }, [wire('x', 'toString', 1)])).toEqual(['Verify Check'])
  })
})

const restError = (status: number, body: unknown) => new Error(`${status}: ${typeof body === 'string' ? body : JSON.stringify(body)}`)

describe('countersignTargetKey', () => {
  test('is the exact target identity, independent of card order and without mutating the request', () => {
    const req: CountersignRequest = { repo: 'acme/api', change_id: 7, expected_head_sha: H, verify_card_ids: ['v2', 'v1'], panel_id: 'vp_1', workstream: 'ws' }
    expect(countersignTargetKey(req)).toBe(JSON.stringify(['acme/api', 7, H, ['v1', 'v2'], 'vp_1', 'ws']))
    expect(req.verify_card_ids).toEqual(['v2', 'v1'])
    expect(countersignTargetKey({ ...req, verify_card_ids: ['v1', 'v2'] })).toBe(countersignTargetKey(req))
  })
})

describe('countersign responses', () => {
  test('success: pre-land, or reconciled as merged; only a safe decision id is echoed', () => {
    expect(countersignSuccess({ ok: true, countersign: { id: 'd_7c41e9a0b312' }, reconciled: null })).toEqual({ title: 'Rejection countersigned', id: 'd_7c41e9a0b312' })
    expect(countersignSuccess({ ok: true, countersign: { id: 'd_1' }, reconciled: { merged: true, land_change_id: 'd_2' } })).toEqual({ title: 'Countersigned and reconciled as merged', id: 'd_1' })
    expect(countersignSuccess({ reconciled: { merged: 'true' }, countersign: { id: 'x_1' } })).toEqual({ title: 'Rejection countersigned', id: null })
    expect(countersignSuccess(null)).toEqual({ title: 'Rejection countersigned', id: null })
    expect(countersignSuccess({ countersign: { id: 'd_a b' } }).id).toBeNull()
    expect(countersignSuccess({ countersign: { id: 'd_holdout' } }).id).toBeNull()
    expect(countersignSuccess({ countersign: { id: 'd_Holdout2' } }).id).toBeNull()
  })

  test('409 names the expected failing set from the FastAPI detail envelope', () => {
    const err = restError(409, { detail: { ok: false, error: 'The failing set changed', expected: { verify_card_ids: ['v1', 'v2'], panel_id: 'vp_1' } } })
    expect(countersignFailure(err)).toEqual({ kind: 'error', status: 409, detail: 'The failing set changed', expected: 'Expected cards: v1, v2 · Expected panel: vp_1' })
    expect(countersignFailure(restError(409, { detail: { error: 'x', expected: { verify_card_ids: [], panel_id: 'vp_2' } } })).expected).toBe('Expected panel: vp_2')
    expect(countersignFailure(restError(409, { expected: { verify_card_ids: ['v3'], panel_id: null } })).expected).toBe('Expected cards: v3')
    expect(countersignFailure(restError(409, { detail: { error: 'x', expected: { verify_card_ids: ['bad id', 7], panel_id: 'holdout' } } })).expected).toBeNull()
    expect(countersignFailure(restError(409, 'not json')).expected).toBeNull()
    expect(countersignFailure({ status: 409, body: { detail: { error: 'x', expected: { verify_card_ids: 'v1' } } } }).expected).toBeNull()
  })

  test('only an older gateway (generic 404, 405) reads as unsupported; real refusals stay errors', () => {
    expect(countersignFailure(restError(404, { detail: 'Not Found' }))).toEqual({ kind: 'unsupported', status: 404, detail: 'Not Found', expected: null })
    expect(countersignFailure(restError(404, '')).kind).toBe('unsupported')
    expect(countersignFailure(restError(405, { detail: 'Method Not Allowed' })).kind).toBe('unsupported')
    expect(countersignFailure(restError(404, { detail: "Repository 'x/y' is not registered." }))).toEqual({ kind: 'error', status: 404, detail: "Repository 'x/y' is not registered.", expected: null })
    for (const status of [403, 422, 502, 503]) expect(countersignFailure(restError(status, { detail: 'nope' }))).toEqual({ kind: 'error', status, detail: 'nope', expected: null })
    expect(countersignFailure(restError(422, { detail: { error: 'x', expected: { verify_card_ids: ['v1'] } } })).expected).toBeNull()
    expect(countersignFailure(restError(404, { detail: 'Not Found here' })).kind).toBe('error')
    expect(countersignFailure(new TypeError('fetch failed'))).toEqual({ kind: 'error', status: null, detail: '', expected: null })
    expect(countersignFailure(restError(422, { detail: 'see holdout/x' })).detail).toBe('')
  })
})

describe('countersignRecordView and settledCallouts', () => {
  test('the record names the owner surface, decision id and full head', () => {
    expect(countersignRecordView(cs())).toEqual({ why: 'accepted', actor: 'Owner (Desktop)', id: 'd_cs1', head: H })
    expect(countersignRecordView({ ...cs({ head_sha: H.toUpperCase() }), actor: 'cli', why: '  Owner note \n' })).toEqual({ why: 'Owner note', actor: 'Owner (CLI)', id: 'd_cs1', head: H })
    expect(countersignRecordView({ ...cs({ head_sha: 'abc' }), id: 'nope', actor: 'constructor', why: '   ' })).toEqual({ why: null, actor: 'Owner', id: null, head: null })
    expect(countersignRecordView({ ...cs(), why: 'see holdout/x', evidence: null }).why).toBeNull()
    expect(countersignRecordView({ ...cs(), why: null }).why).toBeNull()
  })

  test('a countersigned card keeps its finding as one calm muted callout', () => {
    const red = { tone: 'danger', kind: 'rejected', text: 'Unsafe parser' }
    const err = { tone: 'danger', kind: 'error', text: 'boom' }
    expect(settledCallouts(wire('v1', 'verify-code', 1, { verdict: 'reject', summary: 'Unsafe parser' }), [red, err])).toEqual([{ tone: 'muted', kind: 'finding', text: 'Unsafe parser' }, err])
    expect(settledCallouts(wire('v1', 'verify-code', 1, { verdict: 'reject' }), [])).toEqual([{ tone: 'muted', kind: 'finding', text: 'Verification rejected' }])
    expect(settledCallouts(wire('v1', 'verify-code', 1, { verdict: 'inconclusive' }), [])).toEqual([{ tone: 'muted', kind: 'finding', text: 'Verification inconclusive' }])
    expect(settledCallouts(wire('v1', 'verify-code', 1, { verdict: 'pass' }), [red, err])).toEqual([err])
    expect(calloutKindLabel('finding')).toBe('Original finding')
  })
})
