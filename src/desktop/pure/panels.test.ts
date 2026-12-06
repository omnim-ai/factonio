import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, LooseCards, ModelsStatusPayload, TrailDecision, WorkstreamArena, WorkstreamPanel } from '../types/domain'
import {
  ARENA_RUN_ICON,
  PANEL_GLYPH,
  PANEL_NODE,
  PANEL_TONE,
  arenaCallout,
  arenaCounts,
  arenaOfCards,
  arenaRunState,
  arenaStatusInfo,
  computeWorkstreamArenas,
  computeWorkstreamPanels,
  isCompactArena,
  isCompactPanel,
  mixedPhases,
  newestFirst,
  panelOfUnit,
  panelReadiness,
  panelSummary,
  workstreamMode
} from './panels'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1107, numRuns: 100 } as const

const card = (id: string, extra: Record<string, unknown> = {}): Card => ({ id, ...extra }) as Card
const row = (decision: string, evidence: unknown, extra: Record<string, unknown> = {}): TrailDecision => ({ id: 'r', decision, evidence, ...extra }) as unknown as TrailDecision
let tick = 0
const lane = (id: string, vendor: string, verdict: string | null, extra: Record<string, unknown> = {}): Card =>
  card(id, { panel_id: 'p', panel_vendor: vendor, verdict, status: 'done', created_at: ++tick, ...extra })
const consensus = (result: string, evidence: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) =>
  row('verify_panel_consensus', { panel_id: 'p', ...evidence }, { result, ...extra })
const one = (cards: LooseCards, rows: unknown = []): WorkstreamPanel => {
  const ps = computeWorkstreamPanels(cards, rows)
  expect(ps.length).toBe(1)
  return ps[0] as WorkstreamPanel
}
const twoPass = () => [lane('c1', 'A', 'pass'), lane('c2', 'B', 'pass')]

describe('panelReadiness', () => {
  const pr = (v: unknown) => panelReadiness({ verify_panel: v } as ModelsStatusPayload)
  test('absent or non-object config is null', () => {
    expect(panelReadiness(null)).toBeNull()
    expect(panelReadiness(undefined)).toBeNull()
    expect(panelReadiness({})).toBeNull()
    expect(pr(null)).toBeNull()
    expect(pr('x')).toBeNull()
    expect(pr(1)).toBeNull()
  })
  test('ready / incomplete / unconfigured', () => {
    expect(pr({ valid: true, distinct_vendor_count: 2 })).toEqual({ state: 'ready', tone: 'ok', text: 'Ready · 2 vendors' })
    expect(pr({ valid: true, distinct_vendor_count: 1 })).toEqual({ state: 'ready', tone: 'ok', text: 'Ready · 1 vendor' })
    expect(pr({ valid: true })).toEqual({ state: 'ready', tone: 'ok', text: 'Ready · 0 vendors' })
    expect(pr({ valid: false, entries: [{}] })).toEqual({ state: 'incomplete', tone: 'warn', text: 'Incomplete' })
    expect(pr({ valid: false, entries: [] })).toEqual({ state: 'unconfigured', tone: 'muted', text: 'Unconfigured' })
    expect(pr({ entries: { length: 2 } })).toEqual({ state: 'unconfigured', tone: 'muted', text: 'Unconfigured' })
    expect(pr({})).toEqual({ state: 'unconfigured', tone: 'muted', text: 'Unconfigured' })
  })
})

describe('panel constants', () => {
  test('exact maps', () => {
    expect(PANEL_NODE).toEqual({ reject: 'attention', inconclusive: 'needs_input', pass: 'done', pending: 'pending' })
    expect(PANEL_TONE).toEqual({ pass: 'pass', reject: 'reject', inconclusive: 'warn', pending: 'info' })
    expect(PANEL_GLYPH).toEqual({ pass: 'check', reject: 'x', inconclusive: 'attention', pending: 'spin' })
    expect(ARENA_RUN_ICON).toEqual({ ready: 'check', done: 'check', running: 'spin', 'no-artifact': 'attention', failed: 'x' })
  })
})

describe('computeWorkstreamPanels: lanes', () => {
  test('full panel object for a recorded cross-vendor pass', () => {
    const cards = [
      card('c2', { panel_id: 'p', panel_vendor: 'Anthropic', provider: 'anthropic', model: 'opus', phase: 'verify_blackbox', status: 'done', verdict: 'PASS', created_at: 20 }),
      card('c1', { panel_id: 'p', panel_vendor: ' OpenAI ', model: 'gpt', phase: 'verify_diff', status: 'done', verdict: 'pass', summary: 'ok', created_at: 10 })
    ]
    expect(computeWorkstreamPanels(cards, [consensus('pass')])).toEqual([{
      id: 'p',
      consensus: 'pass',
      recorded: 'pass',
      lanes: [
        { cardId: 'c1', vendor: ' OpenAI ', model: 'gpt', phase: 'verify_diff', status: 'done', verdict: 'pass', bucket: 'pass', summary: 'ok', durationSeconds: null, activeDurationSeconds: null, elapsedSeconds: null, startedAt: null },
        { cardId: 'c2', vendor: 'Anthropic', model: 'anthropic/opus', phase: 'verify_blackbox', status: 'done', verdict: 'pass', bucket: 'pass', summary: null, durationSeconds: null, activeDurationSeconds: null, elapsedSeconds: null, startedAt: null }
      ],
      decided: 2,
      vendors: ['openai', 'anthropic'],
      hasDisagreement: false,
      dissent: null,
      missingLaneIds: [],
      expectedLaneCount: null,
      reason: null,
      createdAt: 20
    }])
  })
  test('bare lane defaults', () => {
    const p = one([card('x', { panel_id: 'p' })])
    expect(p.lanes).toEqual([{ cardId: 'x', vendor: 'unknown', model: '(profile default)', phase: undefined, status: undefined, verdict: null, bucket: null, summary: null, durationSeconds: null, activeDurationSeconds: null, elapsedSeconds: null, startedAt: null }])
    expect(p.consensus).toBe('pending')
    expect(p.decided).toBe(0)
    expect(p.vendors).toEqual([])
    expect(p.createdAt).toBe(0)
    expect(p.recorded).toBeNull()
  })
  test('lane models are barrier-clean full labels; vendor-family consensus still reads panel_vendor', () => {
    const p = one([
      card('a', { panel_id: 'p', panel_vendor: 'google', provider: ' vertex ', model: ' google/gemini-4-neon ', created_at: 1 }),
      card('b', { panel_id: 'p', panel_vendor: 'openai', provider: 'holdout', model: 'gpt', created_at: 2 }),
      card('c', { panel_id: 'p', panel_vendor: 'openai', model: 'x/holdout', created_at: 3 }),
      card('d', { panel_id: 'p', panel_vendor: 'openai', provider: 'holdout', created_at: 4 })
    ])
    expect(p.lanes.map(l => [l.vendor, l.model])).toEqual([['google', 'vertex/google/gemini-4-neon'], ['openai', 'unknown'], ['openai', 'unknown'], ['openai', 'unknown']])
  })
  test('per-lane timing: active ?? elapsed, unstarted lanes omit the timer, invalid values fail closed', () => {
    const timing = (extra: Record<string, unknown>) => {
      const l = one([card('x', { panel_id: 'p', ...extra })]).lanes[0]
      return [l?.durationSeconds, l?.activeDurationSeconds, l?.elapsedSeconds, l?.startedAt]
    }
    expect(timing({ status: 'running', active_duration_seconds: 252, elapsed_seconds: 300, started_at: 1700 })).toEqual([252, 252, 300, 1700])
    expect(timing({ status: 'done', active_duration_seconds: null, elapsed_seconds: 0 })).toEqual([0, null, 0, null])
    expect(timing({ status: 'ready', elapsed_seconds: 90 })).toEqual([null, null, 90, null])
    expect(timing({ status: 'todo', elapsed_seconds: 90 })).toEqual([null, null, 90, null])
    expect(timing({ status: 'review', elapsed_seconds: 90 })).toEqual([90, null, 90, null])
    expect(timing({ status: 'ready', active_duration_seconds: 4, elapsed_seconds: 90 })).toEqual([4, 4, 90, null])
    expect(timing({ status: 'running', active_duration_seconds: -1, elapsed_seconds: Number.NaN, started_at: 0 })).toEqual([null, null, null, null])
    expect(timing({ status: 'running', active_duration_seconds: Number.POSITIVE_INFINITY, started_at: -5 })).toEqual([null, null, null, null])
  })
  test('verdict buckets', () => {
    const bucketOf = (verdict: string) => one([lane('a', 'A', verdict)]).lanes[0]?.bucket
    for (const v of ['reject', 'fail', 'block', 'changes_requested', 'REJECT', ' Fail ']) expect(bucketOf(v)).toBe('reject')
    for (const v of ['pass', 'Pass', ' PASS ']) expect(bucketOf(v)).toBe('pass')
    for (const v of ['maybe', 'passed', 'inconclusive']) expect(bucketOf(v)).toBe('inconclusive')
    expect(bucketOf('   ')).toBeNull()
    expect(bucketOf('')).toBeNull()
    expect(one([lane('a', 'A', ' Pass ')]).lanes[0]?.verdict).toBe(' pass ')
    expect(one([lane('a', 'A', '')]).lanes[0]?.verdict).toBeNull()
  })
  test('known vendors: trimmed, lowercased, deduped, unknown/none/blank dropped', () => {
    const p = one([lane('a', ' X ', 'pass'), lane('b', 'x', 'pass'), lane('c', 'Unknown', 'pass'), lane('d', 'NONE', 'pass'), lane('e', '  ', 'pass'), lane('f', 'y', 'pass'), lane('g', '', 'pass')])
    expect(p.vendors).toEqual(['x', 'y'])
    expect(p.lanes.map(l => l.vendor)).toEqual([' X ', 'x', 'Unknown', 'NONE', '  ', 'y', 'unknown'])
  })
  test('decided counts lanes with a verdict; createdAt is the newest non-negative card time', () => {
    const p = one([lane('a', 'A', 'pass', { created_at: -5 }), lane('b', 'B', null, { created_at: -1 }), lane('c', 'C', 'odd', { created_at: null })])
    expect(p.decided).toBe(2)
    expect(p.createdAt).toBe(0)
    expect(one([lane('a', 'A', 'pass', { created_at: 7 }), lane('b', 'B', null, { created_at: 3 })]).createdAt).toBe(7)
  })
  test('lanes are ordered by created_at then id; missing created_at is 0', () => {
    const p = one([card('b', { panel_id: 'p', created_at: 1 }), card('a', { panel_id: 'p', created_at: 1 }), card('z', { panel_id: 'p' }), card('c', { panel_id: 'p', created_at: 0 })])
    expect(p.lanes.map(l => l.cardId)).toEqual(['c', 'z', 'a', 'b'])
  })
  test('cards without panel_id, nullish cards and nullish lists are ignored', () => {
    expect(computeWorkstreamPanels(null, null)).toEqual([])
    expect(computeWorkstreamPanels(undefined, undefined)).toEqual([])
    expect(computeWorkstreamPanels([null, undefined, card('a'), card('b', { panel_id: '' })], 'junk')).toEqual([])
  })
  test('panels sort newest first, ties by id descending', () => {
    const cards = [card('1', { panel_id: 'a', created_at: 5 }), card('2', { panel_id: 'b', created_at: 9 }), card('3', { panel_id: 'c', created_at: 5 }), card('4', { panel_id: 'd' })]
    expect(computeWorkstreamPanels(cards, []).map(p => p.id)).toEqual(['b', 'c', 'a', 'd'])
  })
})

describe('computeWorkstreamPanels: live consensus', () => {
  test('a live pass without a recorded consensus stays pending (fail closed)', () => {
    expect(one(twoPass()).consensus).toBe('pending')
    expect(one(twoPass()).recorded).toBeNull()
  })
  test('reject beats inconclusive beats pending', () => {
    expect(one([lane('a', 'A', 'pass'), lane('b', 'B', 'reject'), lane('c', 'C', 'odd')], [consensus('pass')]).consensus).toBe('reject')
    expect(one([lane('a', 'A', 'pass'), lane('c', 'C', 'odd'), lane('d', 'D', null)], [consensus('pass')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'A', 'pass'), lane('d', 'D', null)], [consensus('pass')]).consensus).toBe('pending')
    expect(one([lane('a', 'A', 'reject', { status: 'running' })]).consensus).toBe('reject')
  })
  test('an unfinished pass lane is pending', () => {
    const p = one([lane('a', 'A', 'pass'), lane('b', 'B', 'pass', { status: 'running' })], [consensus('pass')])
    expect(p.consensus).toBe('pending')
    expect(p.hasDisagreement).toBe(false)
  })
  test('a recorded pass needs two lanes and two vendors', () => {
    expect(one(twoPass(), [consensus('pass')]).consensus).toBe('pass')
    expect(one([lane('a', 'A', 'pass')], [consensus('pass')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'A', 'pass'), lane('b', 'a', 'pass')], [consensus('pass')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'unknown', 'pass'), lane('b', 'A', 'pass')], [consensus('pass')]).consensus).toBe('inconclusive')
  })
})

describe('computeWorkstreamPanels: recorded consensus', () => {
  test('recorded result is kept only for known non-pending verdicts', () => {
    expect(one(twoPass(), [consensus('reject')]).recorded).toBe('reject')
    expect(one(twoPass(), [consensus('inconclusive')]).recorded).toBe('inconclusive')
    for (const r of ['pending', 'toString', 'bogus', '']) expect(one(twoPass(), [consensus(r)]).recorded).toBeNull()
    expect(one(twoPass(), [consensus('pass', {}, { result: null })]).recorded).toBeNull()
  })
  test('recorded severity combines with the live one', () => {
    expect(one(twoPass(), [consensus('reject')]).consensus).toBe('reject')
    expect(one(twoPass(), [consensus('inconclusive')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'A', 'pass'), lane('b', 'B', null)], [consensus('inconclusive')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'A', 'reject'), lane('b', 'B', 'pass')], [consensus('pass')]).consensus).toBe('reject')
    expect(one([lane('a', 'A', 'odd'), lane('b', 'B', 'pass')], [consensus('inconclusive')]).consensus).toBe('inconclusive')
    expect(one([lane('a', 'A', 'reject')], [consensus('inconclusive')]).consensus).toBe('reject')
  })
  test('newest consensus row wins; superseded, other-panel and evidence-less rows are ignored', () => {
    const rows = [consensus('reject', {}, { ts: '2026-01-01T00:00:00.000001Z' }), consensus('pass', {}, { ts: '2026-01-02T00:00:00Z' }), consensus('inconclusive', {}, { ts: '2025-01-01T00:00:00Z' })]
    expect(one(twoPass(), rows).consensus).toBe('pass')
    expect(one(twoPass(), [...rows].reverse()).consensus).toBe('pass')
    expect(one(twoPass(), [consensus('pass', {}, { ts: 'garbage' }), consensus('reject', {}, { ts: '2026-01-01T00:00:00Z' })]).recorded).toBe('reject')
    expect(one(twoPass(), [consensus('reject', {}, { ts: '2026-01-01T00:00:00Z' }), consensus('pass', {}, { ts: 'garbage' })]).recorded).toBe('reject')
    expect(one(twoPass(), [consensus('reject', {}, { is_superseded: true })]).recorded).toBeNull()
    expect(one(twoPass(), [consensus('reject', { panel_id: 'q' })]).recorded).toBeNull()
    expect(one(twoPass(), [row('verify_panel_consensus', null, { result: 'reject' })]).recorded).toBeNull()
    expect(one(twoPass(), [row('verify_panel_consensus', 'p', { result: 'reject' })]).recorded).toBeNull()
    expect(one(twoPass(), [row('other', { panel_id: 'p' }, { result: 'reject' })]).recorded).toBeNull()
    expect(one(twoPass(), [null, 1, consensus('pass')]).recorded).toBe('pass')
  })
  test('consensus rows match panel_id strictly; spawn rows match it as a string', () => {
    const cards = [lane('a', 'A', 'pass', { panel_id: '5' }), lane('b', 'B', 'pass', { panel_id: '5' })]
    expect(one(cards, [row('verify_panel_consensus', { panel_id: 5 }, { result: 'reject' })]).recorded).toBeNull()
    expect(one(cards, [row('spawn_verify', { panel_id: 5, expected_lane_ids: ['zz'] })]).missingLaneIds).toEqual(['zz'])
    expect(one(cards, [row('spawn_verify', { expected_lane_ids: ['zz'] })]).missingLaneIds).toEqual([])
    expect(one(twoPass(), [row('spawn_verify', { panel_id: 'q', expected_lane_ids: ['zz'] })]).missingLaneIds).toEqual([])
    expect(one(twoPass(), [row('other', { panel_id: 'p', expected_lane_ids: ['zz'], panel_lanes: [{ task_id: 'yy' }] })]).missingLaneIds).toEqual([])
    expect(one(twoPass(), [consensus('reject', { panel_lanes: [{ task_id: 'yy' }] }, { is_superseded: true })]).missingLaneIds).toEqual([])
  })
  test('a recorded pass only vouches for its exact lane set', () => {
    expect(one(twoPass(), [consensus('pass', { lanes: ['c1', 'c2'] })]).consensus).toBe('pass')
    expect(one(twoPass(), [consensus('pass', { lanes: ['c2'], lane_fingerprint: [['c1', 'h']] })]).consensus).toBe('pass')
    expect(one(twoPass(), [consensus('pass', { lanes: ['c1', 'c1'] })]).consensus).toBe('pending')
    expect(one(twoPass(), [consensus('pass', { lane_fingerprint: [{ task_id: 'c1' }] })]).consensus).toBe('pending')
    expect(one(twoPass(), [consensus('pass', { lanes: [] })]).consensus).toBe('pass')
    const stale = one(twoPass(), [consensus('pass', { lanes: ['c1', 'zz'] })])
    expect(stale.consensus).toBe('inconclusive')
    expect(stale.missingLaneIds).toEqual(['zz'])
    expect(one([lane('a', 'A', 'reject'), lane('b', 'B', 'pass')], [consensus('pass', { lanes: ['a'] })]).consensus).toBe('reject')
  })
})

describe('computeWorkstreamPanels: expected lanes', () => {
  test('spawn_verify panel_lanes keys, expected ids and lanes add expected lanes', () => {
    const spawn = row('spawn_verify', {
      panel_id: 'p',
      panel_lanes: [{ verify_diff_task_id: 'd1', verify_blackbox_task_id: 'b1', task_id: 't1' }, null, 'x', { verify_diff_task_id: '', task_id: 0 }, { verify_diff_task_id: 'c1' }],
      expected_lane_ids: ['e1', { task_id: 'e2' }, { id: 'e3' }, ['e4', 'ignored'], null, '', 7],
      lanes: ['l1', 'c2']
    })
    const p = one(twoPass(), [spawn, consensus('pass')])
    expect(p.missingLaneIds).toEqual(['d1', 'b1', 't1', 'e1', 'e2', 'e3', 'e4', '7', 'l1'])
    expect(p.expectedLaneCount).toBe(11)
    expect(p.consensus).toBe('inconclusive')
    expect(p.reason).toBe('9 expected lane(s) missing: d1, b1, t1, e1, e2, e3, e4, 7, l1')
  })
  test('object lane ids prefer task_id over id; empty or missing ids are dropped', () => {
    const p = one(twoPass(), [row('spawn_verify', { panel_id: 'p', expected_lane_ids: [{ task_id: 'tt', id: 'ii' }, { task_id: null, id: 'jj' }, { task_id: '' }, {}, []] })])
    expect(p.missingLaneIds).toEqual(['tt', 'jj'])
  })
  test('non-array id lists are ignored', () => {
    const p = one(twoPass(), [row('spawn_verify', { panel_id: 'p', panel_lanes: 'd1', expected_lane_ids: 'e1', lanes: { 0: 'x' } }), consensus('pass')])
    expect(p.missingLaneIds).toEqual([])
    expect(p.expectedLaneCount).toBeNull()
    expect(p.reason).toBeNull()
    expect(p.consensus).toBe('pass')
  })
  test('expected_lane_count alone causes a numeric shortfall', () => {
    const p = one(twoPass(), [row('spawn_verify', { panel_id: 'p', expected_lane_count: 3 }), consensus('pass')])
    expect(p.expectedLaneCount).toBe(3)
    expect(p.missingLaneIds).toEqual([])
    expect(p.reason).toBe('1 expected lane(s) missing')
    expect(p.consensus).toBe('inconclusive')
    expect(isCompactPanel(p)).toBe(false)
  })
  test('expected count equal to live lanes is no shortfall; bad counts read 0', () => {
    for (const n of [2, 0, -3, 2.5, '9', Number.NaN, Number.POSITIVE_INFINITY, null]) {
      const p = one(twoPass(), [row('spawn_verify', { panel_id: 'p', expected_lane_count: n }), consensus('pass')])
      expect(p.reason).toBeNull()
      expect(p.consensus).toBe('pass')
    }
    expect(one(twoPass()).expectedLaneCount).toBeNull()
  })
  test('max expected count across spawn rows and the recorded consensus', () => {
    const rows = [row('spawn_verify', { panel_id: 'p', expected_lane_count: 4 }), row('spawn_verify', { panel_id: 'p', expected_lane_count: 3 })]
    expect(one(twoPass(), rows).expectedLaneCount).toBe(4)
    expect(one(twoPass(), [...rows].reverse()).expectedLaneCount).toBe(4)
    expect(one(twoPass(), [consensus('pass', { expected_lane_count: 5, lane_count: 3 })]).expectedLaneCount).toBe(5)
    expect(one(twoPass(), [consensus('pass', { expected_lane_count: 3, lane_count: 6 })]).expectedLaneCount).toBe(6)
    expect(one(twoPass(), [row('spawn_verify', { panel_id: 'p', expected_lane_count: 7 }), consensus('pass', { lane_count: 3 })]).expectedLaneCount).toBe(7)
    expect(one(twoPass(), [row('spawn_verify', { panel_id: 'p', expected_lane_count: 3 }), consensus('pass', { lane_count: 8 })]).expectedLaneCount).toBe(8)
  })
  test('recorded consensus expected and missing ids add expected lanes', () => {
    const p = one(twoPass(), [consensus('pass', { lanes: ['c1', 'c2'], expected_lane_ids: ['e1'], missing_lane_ids: ['m1', 'e1'] })])
    expect(p.missingLaneIds).toEqual(['e1', 'm1'])
    expect(p.expectedLaneCount).toBe(4)
    expect(p.reason).toBe('2 expected lane(s) missing: e1, m1')
    expect(p.consensus).toBe('inconclusive')
  })
  test('a reject keeps its consensus and drops the shortfall reason', () => {
    const p = one([lane('a', 'A', 'reject')], [row('spawn_verify', { panel_id: 'p', expected_lane_ids: ['b'] })])
    expect(p.consensus).toBe('reject')
    expect(p.reason).toBeNull()
    expect(p.missingLaneIds).toEqual(['b'])
    expect(one([lane('a', 'A', 'pass')], [consensus('reject', { missing_lane_ids: ['b'] })]).reason).toBeNull()
  })
})

describe('computeWorkstreamPanels: disagreement and dissent', () => {
  test('reject dissent lists the other decided buckets and quotes the first summary', () => {
    const p = one([lane('a', 'Rv', 'reject'), lane('b', 'Rv', 'fail', { summary: 'broken' }), lane('c', 'Pv', 'pass'), lane('d', 'Iv', 'odd'), lane('e', 'Qv', 'pass')])
    expect(p.hasDisagreement).toBe(true)
    expect(p.dissent).toEqual({ lead: 'Rv reject vs Pv, Qv pass, Iv inconclusive', quote: 'broken' })
  })
  test('inconclusive dissent against pass; no summary quotes null', () => {
    const p = one([lane('a', 'Iv', 'odd'), lane('b', 'Jv', 'meh'), lane('c', 'Pv', 'pass')])
    expect(p.dissent).toEqual({ lead: 'Iv, Jv inconclusive vs Pv pass', quote: null })
    expect(one([lane('a', 'Rv', 'reject'), lane('b', 'Iv', 'odd', { summary: 'other' })]).dissent).toEqual({ lead: 'Rv reject vs Iv inconclusive', quote: null })
  })
  test('one decided bucket is no disagreement', () => {
    for (const p of [one([lane('a', 'A', 'reject'), lane('b', 'B', 'fail')]), one([lane('a', 'A', 'reject'), lane('b', 'B', 'pass', { status: 'running' })]), one([lane('a', 'A', 'pass'), lane('b', 'B', null)])]) {
      expect(p.hasDisagreement).toBe(false)
      expect(p.dissent).toBeNull()
    }
  })
  test('recorded has_disagreement and disagreement_summary', () => {
    const p = one(twoPass(), [consensus('pass', { has_disagreement: true })])
    expect(p.hasDisagreement).toBe(true)
    expect(p.dissent).toBeNull()
    expect(isCompactPanel(p)).toBe(false)
    expect(one(twoPass(), [consensus('pass', { has_disagreement: true, disagreement_summary: 'A vs B' })]).dissent).toEqual({ lead: 'A vs B', quote: null })
    expect(one(twoPass(), [consensus('pass', { disagreement_summary: 'A vs B' })]).dissent).toBeNull()
    expect(one([lane('a', 'A', 'reject'), lane('b', 'B', 'pass')], [consensus('pass', { disagreement_summary: 7 })]).dissent).toEqual({ lead: '7', quote: null })
    expect(one([lane('a', 'A', 'reject'), lane('b', 'B', 'pass')], [consensus('pass', { disagreement_summary: '' })]).dissent).toEqual({ lead: 'A reject vs B pass', quote: null })
    expect(one(twoPass(), [consensus('pass', { has_disagreement: 0 })]).hasDisagreement).toBe(false)
  })
  test('lanes without a vendor are named unknown', () => {
    expect(one([lane('a', '', 'reject', { summary: 3 }), lane('b', 'B', 'pass')]).dissent).toEqual({ lead: 'unknown reject vs B pass', quote: '3' })
  })
})

describe('computeWorkstreamPanels: properties', () => {
  const verdicts = fc.constantFrom('pass', 'PASS', 'reject', 'fail', 'odd', '', null)
  const laneArb = fc.record({ vendor: fc.constantFrom('a', 'b', 'c', 'unknown', ''), verdict: verdicts, status: fc.constantFrom('done', 'running', null), created_at: fc.integer({ min: 0, max: 9 }) })
  const lanesArb = fc.array(laneArb, { minLength: 1, maxLength: 5 })
  const toCards = (ls: readonly { vendor: string; verdict: string | null; status: string | null; created_at: number }[]) =>
    ls.map((l, i) => card(`c${i}`, { panel_id: 'p', panel_vendor: l.vendor, verdict: l.verdict, status: l.status, created_at: l.created_at }))
  test('property: never pass without a recorded pass consensus', () => {
    const resultArb = fc.constantFrom('reject', 'inconclusive', 'pending', 'bogus', null)
    fc.assert(fc.property(lanesArb, fc.array(resultArb, { maxLength: 3 }), (ls, results) => {
      const p = one(toCards(ls), results.map(r => consensus(String(r), {}, { result: r })))
      expect(p.consensus).not.toBe('pass')
      expect(['reject', 'inconclusive', 'pending']).toContain(p.consensus)
    }), FC)
  })
  test('property: any reject lane rejects; card order does not matter', () => {
    fc.assert(fc.property(lanesArb, fc.boolean(), (ls, rec) => {
      const cards = toCards(ls)
      const rows = rec ? [consensus('pass')] : []
      const p = one(cards, rows)
      const hasReject = ls.some(l => l.verdict === 'reject' || l.verdict === 'fail')
      expect(p.consensus === 'reject').toBe(hasReject)
      expect(one([...cards].reverse(), rows)).toEqual(p)
    }), FC)
  })
})

describe('mixedPhases', () => {
  test('more than one distinct phase', () => {
    expect(mixedPhases([])).toBe(false)
    expect(mixedPhases([{ phase: 'a' }, { phase: 'a' }])).toBe(false)
    expect(mixedPhases([{ phase: 'a' }, { phase: 'b' }])).toBe(true)
    expect(mixedPhases([{}, { phase: null }])).toBe(true)
  })
  test('property: matches distinct count', () => {
    fc.assert(fc.property(fc.array(fc.constantFrom('a', 'b', 'c'), { maxLength: 5 }), ps => {
      expect(mixedPhases(ps.map(phase => ({ phase })))).toBe(new Set(ps).size > 1)
    }), FC)
  })
})

describe('isCompactPanel / panelSummary', () => {
  const base: WorkstreamPanel = { id: 'p', consensus: 'pass', recorded: 'pass', lanes: [], decided: 2, vendors: [], hasDisagreement: false, dissent: null, missingLaneIds: [], expectedLaneCount: null, reason: null, createdAt: 0 }
  test('compact only for a clean pass', () => {
    expect(isCompactPanel(base)).toBe(true)
    expect(isCompactPanel({ ...base, missingLaneIds: undefined } as unknown as WorkstreamPanel)).toBe(true)
    expect(isCompactPanel(null)).toBe(false)
    expect(isCompactPanel(undefined)).toBe(false)
    expect(isCompactPanel({ ...base, consensus: 'pending' })).toBe(false)
    expect(isCompactPanel({ ...base, hasDisagreement: true })).toBe(false)
    expect(isCompactPanel({ ...base, missingLaneIds: ['x'] })).toBe(false)
    expect(isCompactPanel({ ...base, reason: 'r' })).toBe(false)
    expect(isCompactPanel(one(twoPass(), [consensus('pass')]))).toBe(true)
  })
  test('summary strings', () => {
    expect(panelSummary(base, 3)).toBe('Pass · 2 of 3 lanes agree')
    expect(panelSummary({ ...base, hasDisagreement: true, reason: 'r' }, 3)).toBe('Vendors disagree')
    expect(panelSummary({ ...base, reason: 'r' }, 3)).toBe('Missing lanes · 2 of 3 lanes decided')
    expect(panelSummary({ ...base, consensus: 'reject' }, 4)).toBe('Reject · 2 of 4 lanes')
    expect(panelSummary({ ...base, consensus: 'pending', decided: 0 }, 0)).toBe('Pending · 0 of 0 lanes')
    expect(panelSummary({ ...base, consensus: 'inconclusive', decided: 1 }, 2)).toBe('Inconclusive · 1 of 2 lanes')
  })
})

describe('newestFirst', () => {
  test('created_at desc, ties id desc, missing fields default', () => {
    const cs = [card('a', { created_at: 1 }), card('c', { created_at: 1 }), card('b', { created_at: 2 }), card('d'), { created_at: 1 } as Card]
    expect([...cs].sort(newestFirst).map(c => c.id as string | undefined)).toEqual(['b', 'c', 'a', undefined, 'd'])
    expect([{} as Card, card('d')].sort(newestFirst).map(c => c.id as string | undefined)).toEqual(['d', undefined])
    expect([card('d'), {} as Card].sort(newestFirst).map(c => c.id as string | undefined)).toEqual(['d', undefined])
  })
})

describe('workstreamMode', () => {
  const NONE = { mode: null, readOnly: false, reportName: null, reportExists: false }
  test('GET /cards workstreams first', () => {
    const ws = { t: { mode: 'investigate', read_only: false, report_path: '/a/b/report.md', report_exists: true } }
    expect(workstreamMode('t', ws, [], [])).toEqual({ mode: 'investigate', readOnly: true, reportName: 'report.md', reportExists: true })
    expect(workstreamMode('t', { t: { mode: 'investigate', report_exists: 'yes' } }, [], [])).toEqual({ mode: 'investigate', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('t', { t: { mode: 'feature', read_only: true, report_path: 'r.md', report_exists: true } }, [], [])).toEqual({ mode: 'feature', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('t', { t: { mode: 'feature', read_only: 'true' } }, [], [])).toEqual({ mode: 'feature', readOnly: false, reportName: null, reportExists: false })
  })
  test('invalid API sources fall through', () => {
    const cards = [card('c', { workstream_mode: 'bug' })]
    const bug = { mode: 'bug', readOnly: false, reportName: null, reportExists: false }
    expect(workstreamMode('t', { t: { mode: 'nope' } }, cards, [])).toEqual(bug)
    expect(workstreamMode('t', { t: 'feature' }, cards, [])).toEqual(bug)
    expect(workstreamMode('t', { u: { mode: 'feature' } }, cards, [])).toEqual(bug)
    expect(workstreamMode('t', [{ mode: 'feature' }], cards, [])).toEqual(bug)
    expect(workstreamMode('', { '': { mode: 'feature' } }, cards, [])).toEqual(bug)
    expect(workstreamMode(null, null, null, null)).toEqual(NONE)
    expect(workstreamMode('t', { t: { mode: 5 } }, 'x' as unknown as LooseCards, 'x' as unknown as TrailDecision[])).toEqual(NONE)
  })
  test('newest card workstream_mode', () => {
    const cards = [null, card('a', { workstream_mode: 'refactor', created_at: 1 }), card('b', { workstream_mode: 'perf', created_at: 2 }), card('c', { workstream_mode: 'bogus', created_at: 3 }), card('d', { created_at: 4 })]
    expect(workstreamMode('t', {}, cards, [])).toEqual({ mode: 'perf', readOnly: false, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [card('i', { workstream_mode: 'investigate' })], [])).toEqual({ mode: 'investigate', readOnly: true, reportName: null, reportExists: false })
  })
  test('newest start_workstream trail row of the workstream', () => {
    const start = (mode: unknown, extra: Record<string, unknown> = {}) => row('start_workstream', { mode, ...extra }, { workstream: 't', ...extra })
    const rows = [
      null,
      start('feature', { ts: '2026-01-01T00:00:00Z' }),
      start('quick', { ts: '2026-01-03T00:00:00Z', read_only: true }),
      start('bug', { ts: '2026-01-05T00:00:00Z', workstream: 'u' }),
      start('nope', { ts: '2026-01-06T00:00:00Z' }),
      row('other', { mode: 'perf' }, { workstream: 't', ts: '2026-01-07T00:00:00Z' }),
      row('start_workstream', null, { workstream: 't', ts: '2026-01-08T00:00:00Z' })
    ]
    expect(workstreamMode('t', {}, [], rows)).toEqual({ mode: 'quick', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [], [...rows].reverse())).toEqual({ mode: 'quick', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('', {}, [], rows)).toEqual({ mode: 'bug', readOnly: false, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [], [row('start_workstream', { mode: 'investigate', read_only: 'yes' })])).toEqual({ mode: 'investigate', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [], [row('start_workstream', { mode: 'feature', read_only: 'yes' })])).toEqual({ mode: 'feature', readOnly: false, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [], [start('bug', { workstream: 'u' })])).toEqual(NONE)
  })
})

describe('arenaRunState', () => {
  test('exact states', () => {
    expect(arenaRunState('done', true)).toBe('ready')
    expect(arenaRunState('DONE', false)).toBe('no-artifact')
    expect(arenaRunState('done', undefined)).toBe('done')
    expect(arenaRunState('done', 'true')).toBe('done')
    expect(arenaRunState('Running', true)).toBe('running')
    for (const s of ['blocked', 'failed', 'ERROR']) expect(arenaRunState(s, true)).toBe('failed')
    for (const s of ['', null, undefined, 'todo', 'done ']) expect(arenaRunState(s, true)).toBeNull()
  })
  test('property: output is a known icon key or null', () => {
    fc.assert(fc.property(fc.oneof(fc.string({ maxLength: 8 }), fc.constantFrom('done', 'running', 'failed')), fc.constantFrom(true, false, null), (s, r) => {
      const out = arenaRunState(s, r)
      expect(out === null || Object.hasOwn(ARENA_RUN_ICON, out)).toBe(true)
    }), FC)
  })
})

describe('computeWorkstreamArenas: API', () => {
  test('no workstream yields nothing', () => {
    expect(computeWorkstreamArenas('', [], [{ workstream: '', arena_id: 'a' }])).toEqual([])
    expect(computeWorkstreamArenas(null, [], [])).toEqual([])
    expect(computeWorkstreamArenas('', [card('c', { arena_id: 'A', arena_role: 'judge' })], null)).toEqual([])
  })
  test('maps API arenas in order, filtering workstream and id', () => {
    const api = [
      { workstream: 't', arena_id: 'a1', title: 'T', target: 'spec', status: 'judging', created_at: 5, candidates: [{ slot: 's1', vendor: 'v', model: 'm', task_id: 'k1', status: 'done', artifact_ready: true }, null, 'x', { artifact_ready: 'yes' }], judge: { task_id: 'j', status: 'running', vendor: 'w', model: 'mm', cross_vendor: true }, advisories: ['adv', '', ' ', 3, 'see holdout/x'] },
      { workstream: 't', arena_id: 'a2', created_at: Number.NaN, judge: 'j', candidates: 'x', advisories: null },
      { workstream: 'u', arena_id: 'a3' },
      { workstream: 't', arena_id: '  ' },
      { workstream: 't', arena_id: 7 },
      null,
      { workstream: 't', arena_id: 'a4', created_at: Number.POSITIVE_INFINITY, title: 'holdout', judge: [] }
    ]
    expect(computeWorkstreamArenas('t', [card('c', { arena_id: 'z', arena_role: 'judge' })], api)).toStrictEqual([
      {
        arena_id: 'a1', workstream: 't', title: 'T', target: 'spec', status: 'judging', legacy: false, created_at: 5,
        candidates: [
          { slot: 's1', vendor: 'v', model: 'm', task_id: 'k1', status: 'done', artifact_ready: true },
          { slot: null, vendor: null, model: null, task_id: null, status: null, artifact_ready: null }
        ],
        judge: { task_id: 'j', status: 'running', vendor: 'w', model: 'mm', cross_vendor: true },
        advisories: ['adv']
      },
      { arena_id: 'a2', workstream: 't', title: null, target: null, status: null, legacy: false, created_at: null, candidates: [], judge: null, advisories: [] },
      { arena_id: 'a4', workstream: 't', title: null, target: null, status: null, legacy: false, created_at: null, candidates: [], judge: { task_id: null, status: null, vendor: null, model: null, cross_vendor: null }, advisories: [] }
    ])
    expect(computeWorkstreamArenas('t', [], [{ workstream: 't', arena_id: 'a', created_at: '5' }])[0]?.created_at).toBeNull()
    expect(computeWorkstreamArenas('t', [], [{ workstream: 't', arena_id: 'a', created_at: 0 }])[0]?.created_at).toBe(0)
  })
})

describe('computeWorkstreamArenas: legacy from card tags', () => {
  test('rebuilds arenas from arena_* tags', () => {
    const cards = [
      card('c2', { arena_id: 'A', arena_role: 'candidate', arena_slot: 's2', arena_vendor: 'v2', provider: 'p', model: 'm', status: 'running', created_at: 2 }),
      card('c1', { arena_id: 'A', arena_role: 'candidate', arena_slot: 1, arena_vendor: 'v1', status: 'done', created_at: 1, arena_target: '  ' }),
      card('j1', { arena_id: 'A', arena_role: 'judge', arena_vendor: 'jv', status: 'todo', created_at: 3, arena_target: 'design' }),
      card('j2', { arena_id: 'A', arena_role: 'judge', arena_vendor: 'jw', model: 'jm', status: 'done', created_at: 4, arena_target: 'other' }),
      card('x', { arena_id: 'A', arena_role: 'observer' }),
      card('y', { arena_id: ' ', arena_role: 'judge' }),
      card('o', { arena_id: 'B', arena_role: 'observer' }),
      card('n', { arena_id: 'C' }),
      null
    ]
    expect(computeWorkstreamArenas('t', cards, undefined)).toStrictEqual([{
      arena_id: 'A', workstream: 't', title: null, target: 'design', status: null, legacy: true, created_at: 4,
      candidates: [
        { slot: null, vendor: 'v1', model: '(profile default)', task_id: 'c1', status: 'done', artifact_ready: null },
        { slot: 's2', vendor: 'v2', model: 'p/m', task_id: 'c2', status: 'running', artifact_ready: null }
      ],
      judge: { task_id: 'j2', status: 'done', vendor: 'jw', model: 'jm', cross_vendor: null },
      advisories: []
    }])
  })
  test('no judge card, sorting newest first with id tiebreak, non-array cards', () => {
    const cards = [
      card('a', { arena_id: 'X', arena_role: 'candidate', created_at: 5 }),
      card('b', { arena_id: 'Y', arena_role: 'candidate', created_at: 9 }),
      card('c', { arena_id: 'Z', arena_role: 'candidate', created_at: 5 }),
      card('d', { arena_id: 'W', arena_role: 'candidate', created_at: -2 })
    ]
    const out = computeWorkstreamArenas('t', cards, null)
    expect(out.map(a => [a.arena_id, a.created_at, a.judge])).toEqual([['Y', 9, null], ['Z', 5, null], ['X', 5, null], ['W', 0, null]])
    expect(out[0]?.target).toBeNull()
    expect(computeWorkstreamArenas('t', 'x' as unknown as LooseCards, null)).toEqual([])
    expect(computeWorkstreamArenas('t', cards, {})).toHaveLength(4)
  })
})

describe('arena status, counts and callouts', () => {
  const arena = (extra: Partial<WorkstreamArena> = {}): WorkstreamArena => ({ arena_id: 'a', workstream: 't', title: null, target: null, status: 'synthesized', legacy: false, created_at: null, candidates: [], judge: { task_id: 'j', status: 'done', vendor: 'v', model: 'm', cross_vendor: true }, advisories: [], ...extra })
  const cand = (status: string | null, artifact_ready: boolean | null) => ({ slot: null, vendor: null, model: null, task_id: null, status, artifact_ready })
  test('arenaStatusInfo', () => {
    const legacy = { label: 'from cards', tone: undefined, title: 'Older backend: rebuilt from card tags; arena status and artifact readiness unknown' }
    expect(arenaStatusInfo(arena({ legacy: true }))).toStrictEqual(legacy)
    expect(arenaStatusInfo(arena({ status: null }))).toStrictEqual(legacy)
    expect(arenaStatusInfo(arena({ status: '' }))).toStrictEqual(legacy)
    expect(arenaStatusInfo(arena())).toStrictEqual({ label: 'synthesized', tone: 'pass', title: 'Status: synthesized' })
    expect(arenaStatusInfo(arena({ status: 'candidates_in_progress' }))).toStrictEqual({ label: 'in progress', tone: 'info', title: 'Status: candidates_in_progress' })
    expect(arenaStatusInfo(arena({ status: 'ready_for_synthesis' }))).toStrictEqual({ label: 'ready', tone: 'info', title: 'Status: ready_for_synthesis' })
    expect(arenaStatusInfo(arena({ status: 'judging' }))).toStrictEqual({ label: 'judging', tone: 'info', title: 'Status: judging' })
    expect(arenaStatusInfo(arena({ status: 'needs_attention' }))).toStrictEqual({ label: 'attention', tone: 'warn', callout: 'advisory', copy: 'A candidate needs attention before the judge can run.', title: 'Status: needs_attention' })
    expect(arenaStatusInfo(arena({ status: 'degraded' }))).toStrictEqual({ label: 'degraded', tone: 'warn', callout: 'degraded', copy: 'No cross-vendor judge was available; the judge shares a vendor with a candidate.', title: 'Status: degraded' })
    expect(arenaStatusInfo(arena({ status: 'blocked' }))).toStrictEqual({ label: 'blocked', tone: 'reject', callout: 'blocked', copy: 'The arena cannot reach a judge. Unblock a candidate card or start a new arena.', title: 'Status: blocked' })
    expect(arenaStatusInfo(arena({ status: 'weird' }))).toStrictEqual({ label: 'weird', tone: undefined, title: 'Status: weird' })
    // Pinned quirk: inherited Object.prototype keys hit the status map (spreading a function).
    expect(arenaStatusInfo(arena({ status: 'toString' })) as unknown).toStrictEqual({ title: 'Status: toString' })
  })
  test('arenaCounts', () => {
    const cs = [cand('done', false), cand('done', true), cand('running', true), cand(null, null), cand('done', null)]
    expect(arenaCounts(arena({ candidates: cs }))).toEqual({ n: 5, k: 2, text: '2/5 ready', title: '2 of 5 candidate artifacts ready' })
    expect(arenaCounts(arena({ candidates: cs, legacy: true }))).toEqual({ n: 5, k: 3, text: '3/5 done', title: '3 of 5 candidate cards done' })
    expect(arenaCounts(arena({ candidates: [cand('done', null)] }))).toEqual({ n: 1, k: 0, text: '0/1 ready', title: '0 of 1 candidate artifacts ready' })
    expect(arenaCounts(arena({ legacy: true }))).toEqual({ n: 0, k: 0, text: '0/0 done', title: '0 of 0 candidate cards done' })
  })
  test('arenaCallout', () => {
    expect(arenaCallout(arena())).toBeNull()
    expect(arenaCallout(arena({ status: 'judging' }))).toBeNull()
    expect(arenaCallout(arena({ status: 'blocked', legacy: true }))).toBeNull()
    expect(arenaCallout(arena({ status: 'needs_attention' }))).toStrictEqual({ kind: 'advisory', tone: 'warn', text: 'A candidate needs attention before the judge can run.', title: 'A candidate needs attention before the judge can run.' })
    const blocked = 'The arena cannot reach a judge. Unblock a candidate card or start a new arena.'
    expect(arenaCallout(arena({ status: 'blocked' }))).toStrictEqual({ kind: 'blocked', tone: undefined, text: blocked, title: blocked })
    expect(arenaCallout(arena({ status: 'degraded', advisories: ['a1', 'a2'] }))).toStrictEqual({ kind: 'degraded', tone: 'warn', text: 'a1', title: 'a1\na2' })
    expect(arenaCallout(arena({ advisories: ['only'] }))).toStrictEqual({ kind: 'advisory', tone: 'warn', text: 'only', title: 'only' })
    expect(arenaCallout(arena({ legacy: true, status: 'blocked', advisories: ['l'] }))).toStrictEqual({ kind: 'advisory', tone: 'warn', text: 'l', title: 'l' })
    expect(arenaCallout(arena({ status: 'blocked', advisories: ['', 'b'] }))).toStrictEqual({ kind: 'blocked', tone: undefined, text: blocked, title: '\nb' })
    expect(arenaCallout(arena({ status: 'needs_attention', advisories: undefined } as unknown as Partial<WorkstreamArena>))?.kind).toBe('advisory')
    expect(arenaCallout(arena({ status: 'judging', advisories: undefined } as unknown as Partial<WorkstreamArena>))).toBeNull()
  })
  test('isCompactArena', () => {
    expect(isCompactArena(arena())).toBe(true)
    expect(isCompactArena(arena({ advisories: undefined } as unknown as Partial<WorkstreamArena>))).toBe(true)
    expect(isCompactArena(null)).toBe(false)
    expect(isCompactArena(undefined)).toBe(false)
    expect(isCompactArena(arena({ legacy: true }))).toBe(false)
    expect(isCompactArena(arena({ status: 'judging' }))).toBe(false)
    expect(isCompactArena(arena({ advisories: ['x'] }))).toBe(false)
    expect(isCompactArena(arena({ judge: null }))).toBe(false)
    expect(isCompactArena(arena({ judge: { task_id: 'j', status: 'done', vendor: 'v', model: 'm', cross_vendor: null } }))).toBe(false)
    expect(isCompactArena(arena({ judge: { task_id: 'j', status: 'done', vendor: 'v', model: 'm', cross_vendor: false } }))).toBe(false)
  })
  test('arenaOfCards and panelOfUnit', () => {
    const a1 = arena({ arena_id: 'a1', candidates: [{ ...cand('done', true), task_id: 'k1' }, cand('done', true)], judge: null })
    const a2 = arena({ arena_id: 'a2', candidates: [], judge: { task_id: 'j2', status: null, vendor: null, model: null, cross_vendor: null } })
    expect(arenaOfCards([a1, a2], new Set(['k1']))).toBe(a1)
    expect(arenaOfCards([a1, a2], new Set(['j2']))).toBe(a2)
    expect(arenaOfCards([a1, a2], new Set(['zz']))).toBeNull()
    expect(arenaOfCards([], new Set(['k1']))).toBeNull()
    expect(arenaOfCards([a1], new Set(['']))).toBeNull()
    const p1 = { ...one(twoPass()), id: 'p1' }
    const p2 = { ...p1, id: 'p2' }
    expect(panelOfUnit([p1, p2], { activePanelIds: ['p2'] })).toBe(p2)
    expect(panelOfUnit([p1, p2], { activePanelIds: ['p2', 'p1'] })).toBe(p1)
    expect(panelOfUnit([p1, p2], { activePanelIds: null })).toBeNull()
    expect(panelOfUnit([p1, p2], {})).toBeNull()
    // An id no unit can name (guards the empty-list fallback).
    expect(panelOfUnit([{ ...p1, id: 'Stryker was here' }], {})).toBeNull()
    expect(panelOfUnit([], { activePanelIds: ['p1'] })).toBeNull()
  })
})

describe('mixed-era workstream mode and arena reads (canonical first, legacy read-only)', () => {
  const RO = { readOnly: false, reportName: null, reportExists: false }
  test('GET /cards meta: mode first, historical kind only when mode is absent; a present invalid mode fails closed', () => {
    expect(workstreamMode('t', { t: { kind: 'bug' } }, [], [])).toEqual({ mode: 'bug', ...RO })
    expect(workstreamMode('t', { t: { mode: 'perf', kind: 'bug' } }, [], [])).toEqual({ mode: 'perf', ...RO })
    expect(workstreamMode('t', { t: { mode: null, kind: 'bug' } }, [], [])).toEqual({ mode: null, ...RO })
    expect(workstreamMode('t', { t: { mode: 'nope', kind: 'bug' } }, [], [])).toEqual({ mode: null, ...RO })
  })
  test('cards: workstream_mode first, historical workstream_kind only when absent', () => {
    expect(workstreamMode('t', {}, [card('a', { workstream_kind: 'refactor' })], [])).toEqual({ mode: 'refactor', ...RO })
    expect(workstreamMode('t', {}, [card('a', { workstream_mode: 'perf', workstream_kind: 'refactor' })], [])).toEqual({ mode: 'perf', ...RO })
    expect(workstreamMode('t', {}, [card('a', { workstream_mode: null, workstream_kind: 'refactor' })], [])).toEqual({ mode: null, ...RO })
  })
  test('start_workstream rows: evidence mode first, historical kind only when absent', () => {
    const start = (evidence: unknown) => row('start_workstream', evidence, { workstream: 't' })
    expect(workstreamMode('t', {}, [], [start({ kind: 'investigate', read_only: true })])).toEqual({ mode: 'investigate', readOnly: true, reportName: null, reportExists: false })
    expect(workstreamMode('t', {}, [], [start({ mode: 'quick', kind: 'bug' })])).toEqual({ mode: 'quick', ...RO })
    expect(workstreamMode('t', {}, [], [start({ mode: null, kind: 'bug' })])).toEqual({ mode: null, ...RO })
    expect(workstreamMode('t', {}, [], [start('bug')])).toEqual({ mode: null, ...RO })
  })
  test('GET /cards arenas: workstream first, historical tenant only when absent', () => {
    const ids = (arenas: unknown[]) => computeWorkstreamArenas('t', [], arenas).map(a => a.arena_id)
    expect(ids([{ tenant: 't', arena_id: 'a' }, { tenant: 'u', arena_id: 'b' }])).toEqual(['a'])
    expect(ids([{ workstream: 't', tenant: 'u', arena_id: 'a' }, { workstream: 'u', tenant: 't', arena_id: 'b' }])).toEqual(['a'])
    expect(ids([{ workstream: null, tenant: 't', arena_id: 'a' }])).toEqual([])
  })
})
