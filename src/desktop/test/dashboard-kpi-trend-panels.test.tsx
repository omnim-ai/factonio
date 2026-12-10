// Sparkline geometry and verdictTone, and the sidebar's verification panels (fail-closed consensus,
// panel strip and footer, vendor badges, inconclusive tones, card drawer rows, missing expected lanes).
import { describe, expect, test } from 'bun:test'
import { must } from './harness'
import { sparkPath, sparkPoints, verdictTone } from '../pure/formatters'
import { computeWorkstreamPanels } from '../pure/panels'

type Rec = Record<string, unknown>

// The code pass-rate series the sparkline geometry tests draw.
const DIFF = [0.78, 0.8, 0.79, 0.82, 0.83, 0.81, 0.84, 0.85, 0.84, 0.86, 0.87, 0.86, 0.88, 0.88]

// --- Trends strip (/metrics/history) ----------------------------------------------------------

describe('sparkline math and verdictTone', () => {
  test('verdictTone maps verdicts to tones', () => {
    const tones = Object.fromEntries(['pass', 'reject', 'fail', 'inconclusive', 'INCONCLUSIVE', 'weird', null].map(v => [String(v), verdictTone(v)]))
    expect(tones).toEqual({ pass: 'pass', reject: 'reject', fail: 'reject', inconclusive: 'warn', INCONCLUSIVE: 'warn', weird: null, null: null })
  })

  test('sparkPoints / sparkPath over the 14-snapshot series, flat and gapped data', () => {
    expect(sparkPoints([0.5], 0, 1)).toEqual([[120, 28]]) // n=1: centred x, y(v) mid-plot
    const pts = sparkPoints(DIFF, 0.6, 1).map(p => must(p))
    expect(pts).toHaveLength(14)
    expect(pts[0]).toEqual([4, 30.2])
    expect(pts[13]).toEqual([236, 19.2])
    const xs = pts.map(([x]) => x)
    expect(xs).toEqual([...xs].sort((a, b) => a - b))
    expect(pts.every(([, y]) => y >= 6 && y <= 50)).toBe(true)
    expect(sparkPoints([3, 3], 3, 3)).toEqual([[4, 50], [236, 50]]) // hi == lo never divides by zero
    expect(sparkPath(sparkPoints([0.1, null, 0.3, 0.4], 0, 1))).toBe('M4,45.6 M158.7,36.8 L236,32.4') // a missing value breaks the line
    const path14 = sparkPath(sparkPoints(DIFF, 0.6, 1))
    expect(path14).toStartWith('M4,30.2 L')
    expect(path14.split(' L').length - 1).toBe(13)
  })
})

// --- computeWorkstreamPanels fixtures --------------------------------------------------------

const BASE = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const card = (o: Rec): Rec => ({ ...BASE, ...o })
const lane = (o: Rec): Rec => card({ status: 'done', phase: 'verify-diff', title: '[verify-diff] lane', created_at: 500, ...o })
const dec = (o: Rec): Rec => ({ workstream: 'omnim-ai-factonio-wave-2-watchdog-liveness', repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const consensusRow = (workstream: string, panelId: string, result: string, evidence: Rec = {}, extra: Rec = {}): Rec => dec({
  id: `d_vpc_${panelId}_${result}`, ts: '2026-11-25T17:00:00.000000Z', workstream, phase: 'verify', actor: 'orchestrator', decision: 'verify_panel_consensus',
  why: 'panel', result, evidence: { panel_id: panelId, has_disagreement: false, disagreement_summary: null, ...evidence }, ...extra,
})

const T0 = 'acme-api-panel'
const two = (a: Rec, b: Rec): Rec[] => [
  lane({ id: 't_l1', workstream: T0, panel_id: 'vp_aa', panel_vendor: 'openai', provider: 'openai', model: 'gpt-5.4', ...a }),
  lane({ id: 't_l2', workstream: T0, panel_id: 'vp_aa', panel_vendor: 'google', provider: 'google', model: 'gemini-3-pro', ...b }),
]
const cw = (cards: unknown, trail: unknown) => computeWorkstreamPanels(cards as never, trail)
const first = (cards: unknown, trail: unknown) => must(cw(cards, trail)[0], 'panel')

describe('computeWorkstreamPanels fail-closed consensus', () => {
  test('a pass needs the recorded consensus; disagreements carry a dissent', () => {
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), []).consensus).toBe('pending')
    const rec = first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass')])
    expect([rec.consensus, rec.vendors]).toEqual(['pass', ['openai', 'google']])
    const rj = first(two({ verdict: 'pass' }, { verdict: 'reject', summary: 'migration drops idx_cards_workstream without a backfill' }), [])
    expect([rj.consensus, rj.hasDisagreement]).toEqual(['reject', true])
    expect(rj.dissent).toEqual({ lead: 'google reject vs openai pass', quote: 'migration drops idx_cards_workstream without a backfill' })
    const inc = first(two({ verdict: 'pass' }, { verdict: 'inconclusive', summary: 'No browser available' }), [])
    expect([inc.consensus, inc.hasDisagreement, inc.dissent?.lead]).toEqual(['inconclusive', true, 'google inconclusive vs openai pass'])
  })

  test('pending lanes, recorded reject, single vendor, superseded rows, ordering and empty inputs', () => {
    const pe = first(two({ verdict: 'pass' }, { status: 'running', verdict: null }), [])
    expect([pe.consensus, pe.hasDisagreement, pe.decided, pe.lanes.length]).toEqual(['pending', false, 1, 2])
    const summary = 'Panel lanes disagree -- pass: verify-diff/openai; reject: verify-diff/google.'
    const rr = first(two({ verdict: 'pass' }, { status: 'running', verdict: null }), [consensusRow(T0, 'vp_aa', 'reject', { has_disagreement: true, disagreement_summary: summary })])
    expect([rr.consensus, rr.recorded, rr.hasDisagreement]).toEqual(['reject', 'reject', true])
    expect(rr.dissent).toEqual({ lead: summary, quote: null })
    // Degenerate single-vendor panel stays inconclusive even with a recorded pass.
    const sv = [lane({ id: 't_s1', panel_id: 'vp_sv', panel_vendor: 'openai', verdict: 'pass' }), lane({ id: 't_s2', panel_id: 'vp_sv', panel_vendor: 'openai', verdict: 'pass' })]
    expect(first(sv, [consensusRow(T0, 'vp_sv', 'pass')]).consensus).toBe('inconclusive')
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass', {}, { is_superseded: true })]).consensus).toBe('pending')
    const newer = lane({ id: 't_n1', panel_id: 'vp_bb', panel_vendor: 'openai', verdict: null, status: 'running', created_at: 900 })
    expect(cw([...two({ verdict: 'pass' }, { verdict: 'pass' }), newer], []).map(p => p.id)).toEqual(['vp_bb', 'vp_aa'])
    expect(cw([card({ id: 't_x', workstream: T0, phase: 'implement', status: 'done' })], [])).toEqual([])
    expect(cw(null, null)).toEqual([])
  })
})

// Expected-lane membership: a recorded/spawned 4-lane panel shrunk to its 2 diff lanes.
const FOUR = ['openai', 'google', 'openai', 'google'].map((v, i) => lane({ id: `t_${i}`, workstream: T0, panel_id: 'vp_m4', panel_vendor: v, phase: i < 2 ? 'verify-diff' : 'verify-blackbox', verdict: 'pass' }))
const rec4 = (result = 'pass', ev: Rec = {}) => consensusRow(T0, 'vp_m4', result, {
  lanes: FOUR.map(c => ({ task_id: c['id'], phase: c['phase'], vendor: c['panel_vendor'], status: 'done', verdict: 'pass' })),
  lane_fingerprint: FOUR.map(c => [c['id'], 'pass']), ...ev,
})
const SPAWN4 = dec({
  id: 'd_sv_m4', ts: '2026-11-25T16:00:00.000000Z', workstream: T0, phase: 'verify', actor: 'orchestrator', decision: 'spawn_verify', why: 'panel', result: 'spawned',
  evidence: { panel_id: 'vp_m4', panel_lanes: [
    { vendor: 'openai', label: 'openai', verify_diff_task_id: 't_0', verify_blackbox_task_id: 't_2' },
    { vendor: 'google', label: 'google', verify_diff_task_id: 't_1', verify_blackbox_task_id: 't_3' },
  ] },
})
const DIFF2 = FOUR.slice(0, 2)

describe('computeWorkstreamPanels missing expected lanes', () => {
  test('from the recorded consensus (object and string lanes) and a count-only shortfall', () => {
    const cases = { recordedLanes: [rec4()], recordedStringLanes: [consensusRow(T0, 'vp_m4', 'pass', { lanes: ['t_0', 't_1', 't_2', 't_3'] })] }
    for (const [key, trail] of Object.entries(cases)) {
      const p = first(DIFF2, trail)
      // Never the stale recorded pass.
      expect([key, p.consensus, p.missingLaneIds, p.expectedLaneCount, p.reason, p.lanes.length])
        .toEqual([key, 'inconclusive', ['t_2', 't_3'], 4, '2 expected lane(s) missing: t_2, t_3', 2])
    }
    const cnt = first(DIFF2, [consensusRow(T0, 'vp_m4', 'pass', { expected_lane_count: 4 })])
    expect([cnt.consensus, cnt.missingLaneIds, cnt.expectedLaneCount, cnt.reason]).toEqual(['inconclusive', [], 4, '2 expected lane(s) missing'])
  })

  test('from spawn_verify, with or without a recorded consensus', () => {
    for (const [key, trail] of Object.entries({ spawned: [SPAWN4, consensusRow(T0, 'vp_m4', 'pass')], spawnedNoConsensus: [SPAWN4] })) {
      const p = first(DIFF2, trail)
      expect([key, p.consensus, p.missingLaneIds, p.expectedLaneCount]).toEqual([key, 'inconclusive', ['t_2', 't_3'], 4])
    }
  })

  test('a reject beats missing lanes', () => {
    const cases = { rejectWins: first([DIFF2[0], { ...DIFF2[1], verdict: 'reject' }], [rec4()]), recordedRejectWins: first(DIFF2, [rec4('reject')]) }
    for (const [key, p] of Object.entries(cases)) expect([key, p.consensus, p.missingLaneIds, p.reason]).toEqual([key, 'reject', ['t_2', 't_3'], null])
  })

  test('full and grown lane sets', () => {
    const full = first(FOUR, [SPAWN4, rec4()])
    expect([full.consensus, full.missingLaneIds, full.expectedLaneCount, full.reason]).toEqual(['pass', [], 4, null])
    // A recorded pass covers only the lanes it evaluated; a new lane waits for re-evaluation.
    const grown = [...FOUR, lane({ id: 't_9', workstream: T0, panel_id: 'vp_m4', panel_vendor: 'openai', verdict: 'pass' })]
    expect(first(grown, [rec4()]).consensus).toBe('pending')
    expect(first(two({ verdict: 'pass' }, { verdict: 'pass' }), [consensusRow(T0, 'vp_aa', 'pass')]).expectedLaneCount).toBeNull()
  })
})
