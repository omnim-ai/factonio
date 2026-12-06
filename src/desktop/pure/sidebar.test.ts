import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import {
  UNIT_STAGES, checksTone, defaultUnitStage, flowUrgentPhases, gateTone, hotAttention, isUnitStage, laneMarks, framingStrip, retryChip,
  SIDEBAR_FILTERS, initiativeBadge, shouldShowPanelQuote, sidebarCards, sidebarCardsRequest, spinePartition, splitTone, stageOfPhase, stageTone, unitGitKind, unitGitTone,
  standardVerifyMark, verifyCellMarks, workstreamFilterCounts, calloutKindLabel, isFramingRunning, shouldHideCardPrLink, shouldInlinePanelFooter, verdictLabel,
  COLLAPSED_STATUS_LABELS, collapsedFramingNote, completionDuration, collapsedWorkstreamHeader, collapsedWorkstreamProgress, collapsedWorkstreamStatus, unitSegmentTone, validPlannedUnits,
  canonicalSidebarPayload, filterWorkstreamSummaries, isWorkstreamsSummaryPayload, shouldFallbackToCards, sidebarWorkstreamsRequest, summaryCollapsedHeader, summaryFilterCounts, summaryHasLiveChecks, workstreamCardsRequest,
} from './sidebar'
import type { WorkstreamCompletion } from './cardTimers'
import type { CollapsedHeaderInput, CollapsedStatusText, CollapsedUnit, LaneMark, StageTone } from './sidebar'
import { groupWorkstreams, partitionWorkstreamUnits, wsBadge } from './workstreams'
import type { Card, LooseCard, PanelLane, Unit, WorkstreamPanel, WorkstreamSummary, WorkstreamUnits } from '../types/domain'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1307, numRuns: 100 } as const

describe('stageTone', () => {
  test('maps every known node state and waits otherwise', () => {
    const cases: [unknown, ReturnType<typeof stageTone>][] = [
      ['done', 'ok'], ['merged', 'ok'], ['fast', 'ok'], ['attention', 'bad'], ['needs_input', 'warn'], ['ready', 'warn'], ['running', 'run'],
      ['countersigned', 'muted'], ['pending', 'wait'], ['queued', 'wait'], ['held', 'wait'], ['', 'wait'], [null, 'wait'], [undefined, 'wait'], [3, 'wait'], ['toString', 'wait'], ['__proto__', 'wait'],
    ]
    for (const [state, tone] of cases) expect(stageTone(state)).toBe(tone)
  })
})

describe('splitTone', () => {
  test('ok only when both tiles pass', () => {
    expect(splitTone('done', 'fast')).toBe('ok')
    expect(splitTone('done', 'pending')).toBe('wait')
    expect(splitTone('pending', 'done')).toBe('wait')
  })
  test('the more urgent tile wins in either order', () => {
    expect(splitTone('running', 'done')).toBe('run')
    expect(splitTone('done', 'running')).toBe('run')
    expect(splitTone('running', 'pending')).toBe('run')
    expect(splitTone('pending', 'running')).toBe('run')
    expect(splitTone('needs_input', 'running')).toBe('warn')
    expect(splitTone('running', 'needs_input')).toBe('warn')
    expect(splitTone('attention', 'needs_input')).toBe('bad')
    expect(splitTone('needs_input', 'attention')).toBe('bad')
    expect(splitTone('pending', 'attention')).toBe('bad')
  })
  test('a Countersigned tile reads settled over pass / wait, never over run / warn / bad', () => {
    for (const other of ['done', 'fast', 'pending', 'held']) {
      expect(splitTone('countersigned', other)).toBe('muted')
      expect(splitTone(other, 'countersigned')).toBe('muted')
    }
    expect(splitTone('countersigned', 'countersigned')).toBe('muted')
    expect([splitTone('countersigned', 'running'), splitTone('countersigned', 'needs_input'), splitTone('attention', 'countersigned')]).toEqual(['run', 'warn', 'bad'])
  })
  test('is symmetric', () => {
    const st = fc.constantFrom('done', 'fast', 'attention', 'needs_input', 'running', 'pending', 'held', 'countersigned', 'x')
    fc.assert(fc.property(st, st, (a, b) => splitTone(a, b) === splitTone(b, a)), FC)
  })
})

describe('checksTone / gateTone', () => {
  test('checks status and fast-path', () => {
    expect(checksTone('pass', false)).toBe('ok')
    expect(checksTone('fail', false)).toBe('bad')
    expect(checksTone('pending', false)).toBe('run')
    expect(checksTone('skipped', false)).toBe('wait')
    expect(checksTone('running', false)).toBe('run')
    expect(checksTone('running', true)).toBe('ok')
    expect(checksTone('queued', false)).toBe('wait')
    expect(checksTone('fail', true)).toBe('ok')
    expect(checksTone('fail', 'true')).toBe('bad')
    expect(checksTone(null, undefined)).toBe('wait')
  })
  test('gate', () => {
    expect(gateTone({ state: 'merged' })).toBe('ok')
    expect(gateTone({ state: 'ready' })).toBe('warn')
    expect(gateTone({ state: 'pending' })).toBe('wait')
    expect(gateTone({ state: 'running' })).toBe('run')
    expect(gateTone({ state: 'toString' })).toBe('wait')
    expect(gateTone(null)).toBe('wait')
    expect(gateTone(undefined)).toBe('wait')
  })
})

describe('stages', () => {
  test('phase to stage', () => {
    expect(stageOfPhase('implement')).toBe('build')
    expect(stageOfPhase('verify-diff')).toBe('code')
    expect(stageOfPhase('verify-blackbox')).toBe('behavior')
    expect(stageOfPhase('define')).toBeNull()
    expect(stageOfPhase(null)).toBeNull()
    expect(stageOfPhase('constructor')).toBeNull()
  })
  test('isUnitStage', () => {
    expect(UNIT_STAGES).toEqual(['build', 'checks', 'code', 'behavior', 'gate', 'history'])
    for (const s of UNIT_STAGES) expect(isUnitStage(s)).toBe(true)
    for (const s of ['', 'retry', 'Build', null, 1, undefined]) expect(isUnitStage(s)).toBe(false)
  })
  test('flowUrgentPhases lists rejected / blocked / needs-input spine nodes in spine order', () => {
    expect(flowUrgentPhases({ impl: 'needs_input', diff: 'attention', bb: 'attention' })).toEqual(['build', 'verify-code', 'verify-behavior'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'attention', bb: 'running' })).toEqual(['verify-code'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'needs_input', bb: 'done' })).toEqual(['verify-code'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'done', bb: 'attention' })).toEqual(['verify-behavior'])
    expect(flowUrgentPhases({ impl: 'running', diff: 'pending', bb: 'held' })).toEqual([])
    expect(flowUrgentPhases(null)).toEqual([])
    expect(flowUrgentPhases(undefined)).toEqual([])
  })

  test('defaultUnitStage priority: urgent phases, failed checks, publish', () => {
    expect(defaultUnitStage(['verify-blackbox', 'verify-diff'], 'fail', true)).toBe('behavior')
    expect(defaultUnitStage(['define', 'implement'], 'fail', true)).toBe('build')
    expect(defaultUnitStage(['define'], 'fail', true)).toBe('checks')
    expect(defaultUnitStage([], 'pending', true)).toBe('gate')
    expect(defaultUnitStage(null, 'pass', 'yes')).toBe('')
    expect(defaultUnitStage([], null, false)).toBe('')
  })
  test('a blocked or unreachable Merge Gate opens the gate only when no earlier stage is urgent', () => {
    expect(defaultUnitStage(['implement'], 'fail', false, true)).toBe('build')
    expect(defaultUnitStage([], 'fail', false, true)).toBe('checks')
    expect(defaultUnitStage([], 'pass', false, true)).toBe('gate')
    expect(defaultUnitStage([], 'pass', false, 'yes')).toBe('')
    expect(defaultUnitStage([], 'pass', false, false)).toBe('')
  })
})

describe('git icon', () => {
  test('kind', () => {
    expect(unitGitKind({ kind: 'pr', merged: true })).toBe('merge')
    expect(unitGitKind({ kind: 'local', merged: true })).toBe('merge')
    expect(unitGitKind({ kind: 'pr', merged: false })).toBe('pr')
    expect(unitGitKind({ kind: 'pr', merged: 1 })).toBe('pr')
    expect(unitGitKind({ kind: 'local' })).toBe('branch')
    expect(unitGitKind({ kind: 'card' })).toBe('branch')
    expect(unitGitKind(null)).toBe('branch')
  })
  test('tone follows the badge tone', () => {
    expect(unitGitTone('ok')).toBe('ok')
    expect(unitGitTone('bad')).toBe('bad')
    expect(unitGitTone('warn')).toBe('warn')
    expect(unitGitTone('info')).toBe('run')
    expect(unitGitTone(undefined)).toBe('muted')
    expect(unitGitTone('run')).toBe('muted')
  })
})

describe('retryChip', () => {
  test('with and without a budget', () => {
    expect(retryChip({ n: 2, max: 3 })).toBe('↻ 2/3')
    expect(retryChip({ n: 1, max: null })).toBe('↻ 1')
    expect(retryChip({ n: 4, max: 0 })).toBe('↻ 4')
  })
})

describe('laneMarks', () => {
  const lane = (o: Record<string, unknown>) => ({ vendor: 'openai', phase: 'verify-diff', status: 'done', bucket: 'pass', ...o })
  const mark = (label: string, m: string, tone: StageTone, status: string | null = 'done', title: string | null = null): LaneMark => ({ label, title, mark: m, tone, duration: null, durationSeconds: null, status, startedAt: null })
  test('decided lanes of one phase only', () => {
    expect(laneMarks([
      lane({}),
      lane({ vendor: 'google', bucket: 'reject' }),
      lane({ vendor: 'xai', bucket: 'inconclusive' }),
      lane({ vendor: 'anthropic', phase: 'verify-blackbox' }),
    ], 'verify-diff')).toEqual([mark('openai', '✓', 'ok'), mark('google', '✕', 'bad'), mark('xai', '?', 'warn')])
  })
  test('a lane shows its short model with the full model as title; a tainted model reads unknown, never its vendor', () => {
    expect(laneMarks([lane({ model: 'vertex/google/gemini-4-neon' }), lane({ model: 'openai/holdout' }), lane({ model: 'Unknown' }), lane({ model: '(profile default)' })], 'verify-diff')).toEqual([
      mark('gemini-4-neon', '✓', 'ok', 'done', 'vertex/google/gemini-4-neon'),
      mark('unknown', '✓', 'ok'),
      mark('unknown', '✓', 'ok'),
      mark('openai', '✓', 'ok'),
    ])
  })
  test('unfinished or unknown lanes read as running; a blank, non-string or tainted vendor reads unknown', () => {
    expect(laneMarks([lane({ status: 'running' }), lane({ bucket: null }), lane({ bucket: 'hasOwnProperty' }), lane({ vendor: '' }), lane({ vendor: '  ' }), lane({ vendor: 7 }), lane({ vendor: 'holdout/x' }), lane({ vendor: ' google ', status: 4 })], 'verify-diff')).toEqual([
      mark('openai', '…', 'run', 'running'),
      mark('openai', '…', 'run'),
      mark('openai', '…', 'run'),
      mark('unknown', '✓', 'ok'),
      mark('unknown', '✓', 'ok'),
      mark('unknown', '✓', 'ok'),
      mark('unknown', '✓', 'ok'),
      mark('google', '…', 'run', null),
    ])
    expect(laneMarks(null, 'verify-diff')).toEqual([])
  })
  test('a blank or barrier-tainted lane status fails closed to null; valid statuses stay', () => {
    const st = (status: unknown) => laneMarks([lane({ status })], 'verify-diff')[0]?.status
    expect(['running', 'done', 'ready'].map(st)).toEqual(['running', 'done', 'ready'])
    expect(['holdout/x', 'HOLDOUT', '', '  ', 7, null].map(st)).toEqual([null, null, null, null, null, null])
  })
  test('per-lane timers: a present durationSeconds (even null) wins; legacy lanes omitting it use active ?? elapsed', () => {
    const t = (o: Record<string, unknown>) => {
      const [m] = laneMarks([lane(o)], 'verify-code')
      return [m?.duration, m?.durationSeconds, m?.startedAt]
    }
    expect(t({ durationSeconds: 384, activeDurationSeconds: 9, startedAt: 1700 })).toEqual(['6m 24s', 384, 1700])
    expect(t({ durationSeconds: null, activeDurationSeconds: 252, elapsedSeconds: 900 })).toEqual([null, null, null])
    expect(t({ durationSeconds: null, activeDurationSeconds: null, elapsedSeconds: 90 })).toEqual([null, null, null])
    expect(t({ durationSeconds: undefined, elapsedSeconds: 90 })).toEqual([null, null, null])
    expect(t({ activeDurationSeconds: 252, elapsedSeconds: 900 })).toEqual(['4m 12s', 252, null])
    expect(t({ activeDurationSeconds: null, elapsedSeconds: 90 })).toEqual(['1m 30s', 90, null])
    expect(t({ elapsedSeconds: 0 })).toEqual(['0s', 0, null])
    expect(t({ status: 'ready', elapsedSeconds: 60 })).toEqual([null, null, null])
    expect(t({ status: 'todo', elapsedSeconds: 60 })).toEqual([null, null, null])
    expect(t({ status: 'ready', activeDurationSeconds: 5, elapsedSeconds: 60 })).toEqual(['5s', 5, null])
    expect(t({ durationSeconds: -1, activeDurationSeconds: Number.NaN, startedAt: 0 })).toEqual([null, null, null])
    expect(t({ durationSeconds: '9', elapsedSeconds: Number.POSITIVE_INFINITY, startedAt: -3 })).toEqual([null, null, null])
  })
  test('property: one row per lane of the phase, never a tainted label or title, duration iff seconds', () => {
    const arb = fc.array(fc.record({ phase: fc.constantFrom('verify-code', 'verify-diff', 'verify-behavior', 'build'), vendor: fc.oneof(fc.string(), fc.constant('holdout')), model: fc.option(fc.oneof(fc.string(), fc.constantFrom('holdout/x', 'google/gemini-4-neon', '(profile default)'))), status: fc.constantFrom('done', 'running', 'ready', 'todo'), bucket: fc.constantFrom('pass', 'reject', 'inconclusive', null), activeDurationSeconds: fc.option(fc.integer({ min: -5, max: 5000 })), elapsedSeconds: fc.option(fc.double()) }), { maxLength: 6 })
    fc.assert(fc.property(arb, lanes => {
      const marks = laneMarks(lanes, 'verify-code')
      expect(marks.length).toBe(lanes.filter(l => l.phase === 'verify-code' || l.phase === 'verify-diff').length)
      for (const m of marks) {
        expect(m.label.toLowerCase().includes('holdout')).toBe(false)
        expect(m.label.trim() === m.label && m.label.length > 0).toBe(true)
        expect(m.title === null || !m.title.toLowerCase().includes('holdout')).toBe(true)
        expect(m.duration === null).toBe(m.durationSeconds === null)
        if (m.durationSeconds !== null) expect(Number.isFinite(m.durationSeconds) && m.durationSeconds >= 0).toBe(true)
      }
    }), FC)
  })
})

describe('standardVerifyMark / verifyCellMarks', () => {
  const vc = (o: Record<string, unknown> = {}): Card => ({ id: 'v1', phase: 'verify-code', status: 'running', provider: 'openai', model: 'gpt-6.1', created_at: 10, active_duration_seconds: 252, elapsed_seconds: 300, started_at: 1700, ...o }) as Card
  const row = (label: string, m: string, tone: StageTone, status: string | null, secs: number | null, duration: string | null, startedAt: number | null = 1700): LaneMark => ({ label, title: `openai/${label}`, mark: m, tone, duration, durationSeconds: secs, status, startedAt })
  test('a cell state maps to its mark; the newest card of the stage reads its vendor and timer', () => {
    expect(standardVerifyMark([vc()], 'code', 'running')).toEqual([row('gpt-6.1', '…', 'run', 'running', 252, '4m 12s')])
    expect(standardVerifyMark([vc({ status: 'done', active_duration_seconds: null, elapsed_seconds: 336 })], 'code', 'done')).toEqual([row('gpt-6.1', '✓', 'ok', 'done', 336, '5m 36s')])
    expect(standardVerifyMark([vc({ status: 'done' })], 'code', 'attention')[0]?.mark).toBe('✕')
    expect(standardVerifyMark([vc({ status: 'done' })], 'code', 'attention')[0]?.tone).toBe('bad')
    expect(standardVerifyMark([vc({ status: 'done' })], 'code', 'needs_input')[0]?.mark).toBe('?')
    expect(standardVerifyMark([vc({ status: 'done' })], 'code', 'needs_input')[0]?.tone).toBe('warn')
    expect(standardVerifyMark([vc({ status: 'blocked' })], 'code', 'toString')[0]?.mark).toBe('…')
    const older = vc({ id: 'v0', created_at: 1, model: 'claude-opus' })
    expect(standardVerifyMark([vc(), older], 'code', 'running')[0]?.label).toBe('gpt-6.1')
    const bb = standardVerifyMark([vc({ phase: 'verify-blackbox', provider: 'vertex', model: 'google/gemini-4-neon' }), vc({ id: 'b', model: 'claude' })], 'behavior', 'done')[0]
    expect([bb?.label, bb?.title]).toEqual(['gemini-4-neon', 'vertex/google/gemini-4-neon'])
  })
  test('word-only cells, no card or no clean model keep the status-word fallback, never a vendor', () => {
    for (const st of ['queued', 'pending', 'held', 'fast']) expect(standardVerifyMark([vc()], 'code', st)).toEqual([])
    expect(standardVerifyMark([], 'code', 'running')).toEqual([])
    expect(standardVerifyMark([vc()], 'behavior', 'running')).toEqual([])
    for (const model of [undefined, '', '  ', '(profile default)', 'openai/', 'holdout/gpt']) expect(standardVerifyMark([vc({ model, vendor: 'openai' })], 'code', 'running')).toEqual([])
    expect(standardVerifyMark([vc({ provider: 'holdout' })], 'code', 'running')).toEqual([])
    expect(standardVerifyMark([vc({ provider: 'openrouter', model: 'mystery-1' })], 'code', 'running')[0]?.label).toBe('mystery-1')
  })
  test('an unstarted card omits the timer; a non-positive started_at reads null', () => {
    expect(standardVerifyMark([vc({ status: 'ready', active_duration_seconds: null, started_at: 0 })], 'code', 'running')).toEqual([row('gpt-6.1', '…', 'run', 'ready', null, null, null)])
  })
  test('panel lanes win over the standard row; canonical and legacy phases render identically', () => {
    const lanes = [{ phase: 'verify-diff', vendor: 'anthropic', status: 'done', bucket: 'pass', durationSeconds: 384 }]
    expect(verifyCellMarks(lanes, [vc()], 'code', 'verify-code', 'running')).toEqual(laneMarks(lanes, 'verify-code'))
    expect(verifyCellMarks(lanes, [vc()], 'code', 'verify-diff', 'running')[0]?.duration).toBe('6m 24s')
    expect(verifyCellMarks(lanes, [vc()], 'behavior', 'verify-behavior', 'running')).toEqual([])
    expect(verifyCellMarks([], [vc({ phase: 'verify-diff' })], 'code', 'verify-code', 'running')).toEqual(verifyCellMarks(null, [vc()], 'code', 'verify-code', 'running'))
    expect(verifyCellMarks(undefined, [vc()], 'code', 'verify-code', 'running')).toHaveLength(1)
  })
  test('a countersigned cell keeps its original ✕ / ? marks in the settled tone; passing and running lanes keep theirs', () => {
    const done = { status: 'done', verdict: 'reject' }
    expect(standardVerifyMark([vc(done)], 'code', 'countersigned').map(m => [m.mark, m.tone])).toEqual([['✕', 'muted']])
    expect(standardVerifyMark([vc({ ...done, verdict: 'inconclusive' })], 'code', 'countersigned').map(m => [m.mark, m.tone])).toEqual([['?', 'muted']])
    expect(verifyCellMarks(null, [vc(done)], 'code', 'verify-code', 'countersigned')).toEqual(standardVerifyMark([vc(done)], 'code', 'countersigned'))
    const lanes = ['reject', 'inconclusive', 'pass'].map(bucket => ({ phase: 'verify-code', vendor: 'openai', status: 'done', bucket })).concat([{ phase: 'verify-code', vendor: 'openai', status: 'running', bucket: 'reject' }])
    expect(verifyCellMarks(lanes, [], 'code', 'verify-code', 'countersigned').map(m => [m.mark, m.tone])).toEqual([['✕', 'muted'], ['?', 'muted'], ['✓', 'ok'], ['…', 'run']])
    expect(verifyCellMarks(lanes, [], 'code', 'verify-code', 'attention').map(m => m.tone)).toEqual(['bad', 'warn', 'ok', 'run'])
  })
})

describe('framingStrip', () => {
  test('investigation shows only the report state', () => {
    expect(framingStrip({ define: 'done', design: 'awaiting' }, { mode: 'investigate', reportExists: true })).toEqual({ items: [{ key: 'report', label: 'Report ready', tone: 'ok' }], attn: false })
    expect(framingStrip({ define: 'running', design: null }, { mode: 'investigate', reportExists: false })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'run' }], attn: false })
    expect(framingStrip(null, { mode: 'investigate', reportExists: 'yes' })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'wait' }], attn: false })
  })
  test('Define plus optional Design, amber while Design awaits', () => {
    expect(framingStrip({ define: 'done', design: 'awaiting' }, { mode: 'feature' })).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design · needs approval', tone: 'warn' }], attn: true,
    })
    expect(framingStrip({ define: 'attention', design: 'done' }, null)).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'bad' }, { key: 'design', label: 'Design', tone: 'ok' }], attn: false,
    })
    expect(framingStrip({ define: 'queued', design: 'skipped' }, { mode: 'refactor' })).toEqual({ items: [{ key: 'define', label: 'Define', tone: 'wait' }], attn: false })
    expect(framingStrip({ define: null, design: 'running' }, undefined)).toEqual({ items: [{ key: 'design', label: 'Design', tone: 'run' }], attn: false })
    expect(framingStrip(undefined, undefined)).toEqual({ items: [], attn: false })
  })
})

describe('workstreamFilterCounts / hotAttention', () => {
  test('counts workstreams that are not completed', () => {
    expect(workstreamFilterCounts(['attention', 'active', 'completed', 'completed'])).toEqual({ all: 4, active: 2 })
    expect(workstreamFilterCounts(null)).toEqual({ all: 0, active: 0 })
    expect(workstreamFilterCounts(['active', 'completed', 'completed'])).toEqual({ all: 3, active: 1 })
  })
  test('backend count first, then local, else zero', () => {
    expect(hotAttention(3, 9)).toBe(3)
    expect(hotAttention(0, 9)).toBe(0)
    expect(hotAttention(null, 2)).toBe(2)
    expect(hotAttention(-1, 2)).toBe(2)
    expect(hotAttention(1.5, 0)).toBe(0)
    expect(hotAttention('4', '5')).toBe(0)
    expect(hotAttention(Number.NaN, -3)).toBe(0)
  })
})

describe('shouldShowPanelQuote', () => {
  const panel = { id: 'vp_1', dissent: { lead: 'google reject vs openai pass', quote: ' Missing backoff cap. ' } }
  const lane = (o: Record<string, unknown>) => ({ id: 'c1', panel_id: 'vp_1', verdict: 'reject', summary: 'Missing backoff cap.', ...o })
  test('hidden when a rejected lane beside it quotes the same text', () => {
    expect(shouldShowPanelQuote(panel, [lane({})])).toBe(false)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: ' REJECT ' })])).toBe(false)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: 'changes_requested', summary: '  Missing backoff cap.' })])).toBe(false)
  })
  test('shown otherwise', () => {
    expect(shouldShowPanelQuote(panel, [])).toBe(true)
    expect(shouldShowPanelQuote(panel, null)).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ panel_id: 'vp_2' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ panel_id: null })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: 'pass' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: null })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ summary: 'Something else.' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ summary: 42 })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [null, 'x'])).toBe(true)
  })
  test('nothing to show without a quote', () => {
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: { lead: 'x', quote: null } }, [])).toBe(false)
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: { quote: '   ' } }, [])).toBe(false)
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: null }, [])).toBe(false)
    expect(shouldShowPanelQuote(null, [])).toBe(false)
  })
  test('a panel without an id never matches a lane without one', () => {
    expect(shouldShowPanelQuote({ dissent: { quote: 'q' } }, [{ panel_id: 'vp_1', verdict: 'reject', summary: 'q' }])).toBe(true)
    expect(shouldShowPanelQuote({ dissent: { quote: 'q' } }, [{ verdict: 'reject', summary: 'q' }])).toBe(true)
    expect(shouldShowPanelQuote({ id: '', dissent: { quote: 'q' } }, [{ panel_id: '', verdict: 'reject', summary: 'q' }])).toBe(true)
  })
})

const card = (o: Partial<Card> & { id: string }): Card => o as Card

describe('sidebar filters', () => {
  const PR = { repo: 'acme/api', number: 7 }
  const rej = card({ id: 'rej', workstream: 'ws', phase: 'verify-diff', status: 'done', verdict: 'reject', created_at: 1, pr: PR })
  const fix = card({ id: 'fix', workstream: 'ws', phase: 'implement', status: 'running', created_at: 2, pr: PR })
  const done = card({ id: 'done', workstream: 'ws', phase: 'define', status: 'done', created_at: 0 })
  const blk = card({ id: 'blk', phase: 'implement', status: 'blocked', created_at: 3 })
  const byWorkstream = new Map<string, LooseCard[]>([['ws', [done, rej, fix]], ['', [blk]]])
  const ids = (cs: readonly Card[]) => cs.map(c => c.id)
  test('the pills are All and Active (`open`)', () => {
    expect(SIDEBAR_FILTERS).toEqual(['all', 'open'])
  })
  test('`open` drops cleanly done cards, judged against their own workstream', () => {
    // The reject is superseded by the newer Build in its own workstream, so it reads done.
    expect(ids(sidebarCards([done, rej, fix, blk], byWorkstream, 'open'))).toEqual(['fix', 'blk'])
    // Without its workstream the same reject is unresolved and stays visible.
    expect(ids(sidebarCards([done, rej, fix, blk], new Map(), 'open'))).toEqual(['rej', 'fix', 'blk'])
    // Ungrouped cards are judged against the ungrouped (`''`) bucket.
    const urej = card({ ...rej, id: 'urej', workstream: null })
    const ufix = card({ ...fix, id: 'ufix', workstream: null })
    expect(ids(sidebarCards([urej, ufix], new Map([['', [urej, ufix]]]), 'open'))).toEqual(['ufix'])
  })
  test('`open` keeps every card of a held workstream (all done, yet a unit is still held)', () => {
    const held = new Map<string, LooseCard[]>([['ws', [done]], ['', [blk]]])
    expect(ids(sidebarCards([done, blk], held, 'open'))).toEqual(['blk'])
    expect(ids(sidebarCards([done, blk], held, 'open', new Set(['ws'])))).toEqual(['done', 'blk'])
    expect(ids(sidebarCards([done, blk], held, 'open', new Set(['other'])))).toEqual(['blk'])
    const udone = card({ ...done, id: 'udone', workstream: null })
    expect(ids(sidebarCards([udone], new Map([['', [udone]]]), 'open', new Set([''])))).toEqual(['udone'])
  })
  test('`open` drops every card of a confirmed-merged PR unit, per workstream meta or trail', () => {
    const ask = card({ id: 'ask', workstream: 'ws', phase: 'verify-diff', status: 'blocked', block_kind: 'needs_input', created_at: 3, parents: ['fix'] })
    const scoped = [done, rej, fix, ask, blk]
    const byWs = new Map<string, LooseCard[]>([['ws', [done, rej, fix, ask]], ['', [blk]]])
    expect(ids(sidebarCards(scoped, byWs, 'open'))).toEqual(['fix', 'ask', 'blk'])
    const merged = { ws: { merged_prs: [{ repo: PR.repo, number: PR.number }] } }
    expect(ids(sidebarCards(scoped, byWs, 'open', new Set(), merged))).toEqual(['blk'])
    expect(ids(sidebarCards(scoped, byWs, 'open', new Set(), { other: merged.ws }))).toEqual(['fix', 'ask', 'blk'])
    const mergeRow = { id: 'm', decision: 'land_change', result: 'merged', evidence: { change_id: PR.number } }
    expect(ids(sidebarCards(scoped, byWs, 'open', new Set(), null, new Map([['ws', [mergeRow]]])))).toEqual(['blk'])
    expect(ids(sidebarCards(scoped, byWs, 'open', new Set(), null, new Map([['', [mergeRow]]])))).toEqual(['fix', 'ask', 'blk'])
    expect(ids(sidebarCards(scoped, byWs, 'all', new Set(), merged))).toEqual(ids(scoped))
  })
  test('`all` and retired or unknown values keep every card in a fresh array', () => {
    const scoped = [done, rej, fix, blk]
    for (const f of ['all', 'active', 'done', 'attention', '']) {
      const out = sidebarCards(scoped, byWorkstream, f)
      expect(ids(out)).toEqual(['done', 'rej', 'fix', 'blk'])
      expect(out).not.toBe(scoped)
    }
  })
})

describe('initiativeBadge', () => {
  test('Sentence case, always the amber human-action tone', () => {
    expect(initiativeBadge({ text: 'needs reply' })).toEqual({ tone: 'warn', text: 'Needs reply' })
    expect(initiativeBadge({ text: 'ready to publish' })).toEqual({ tone: 'warn', text: 'Ready to publish' })
    expect(initiativeBadge({ text: 'approve design' })).toEqual({ tone: 'warn', text: 'Approve design' })
    expect(initiativeBadge({ text: '' })).toEqual({ tone: 'warn', text: '' })
    expect(initiativeBadge(null)).toBeNull()
    expect(initiativeBadge(undefined)).toBeNull()
  })
  test('wraps every wsBadge outcome', () => {
    const ws = { wsCards: [card({ id: 'a', status: 'done' })] }
    const yes = () => true
    const no = () => false
    expect(initiativeBadge(wsBadge(ws, yes, no))).toEqual({ tone: 'warn', text: 'Ready to publish' })
    expect(initiativeBadge(wsBadge(ws, no, yes))).toEqual({ tone: 'warn', text: 'Approve design' })
    expect(initiativeBadge(wsBadge(ws, no, no))).toBeNull()
  })
})

describe('spinePartition', () => {
  const SHA = 'a'.repeat(40)
  const LT = { repo: 'acme/api', branch: 'feat/x', head_sha: SHA }
  const local = (id: string, phase: string, o: Partial<Card> = {}) => card({ id, phase, status: 'done', verdict: 'pass', created_at: 2, local_target: LT, ...o })
  const il = local('il', 'implement', { verdict: null, created_at: 1, title: 'Local' })
  const def = card({ id: 'def', phase: 'define', status: 'done', created_at: 0 })
  const part = (cards: Card[]) => partitionWorkstreamUnits(cards, null, {}, [], null)
  const spine = (cards: Card[]) => spinePartition(part(cards))
  const status = (u: Unit | undefined) => [u?.state, u?.tone, u?.badge, u?.word, u?.flow.gate]
  test('a locally verified branch reads amber `Ready to publish` with a `Publish change` gate', () => {
    const cards = [il, local('ld', 'verify-diff'), local('lb', 'verify-blackbox')]
    const base = part(cards)
    expect(status(base.units[0])).toEqual(['human', 'info', 'Ready', 'ready to publish', { label: 'Publish', state: 'ready' }])
    const out = spinePartition(base)
    expect(status(out.units[0])).toEqual(['human', 'warn', 'Ready to publish', 'ready to publish', { label: 'Publish change', state: 'ready' }])
    // The shared model is untouched.
    expect(status(base.units[0])).toEqual(['human', 'info', 'Ready', 'ready to publish', { label: 'Publish', state: 'ready' }])
  })
  test('an unverified local branch keeps its badge but its gate still reads `Publish change`', () => {
    const u = spine([il, local('ld', 'verify-diff')]).units[0]
    expect(status(u)).toEqual(['done', 'ok', 'Passed', 'passed', { label: 'Publish change', state: 'pending' }])
  })
  test('PR units keep their status, badge and gate', () => {
    const pr = { repo: 'acme/api', number: 9 }
    const cards = [card({ id: 'i', phase: 'implement', status: 'running', created_at: 1, pr })]
    expect(status(spine(cards).units[0])).toEqual(status(part(cards).units[0]))
    expect(spine(cards).units[0]?.flow.gate).toEqual({ label: 'Merge Gate', state: 'pending' })
  })
  test('a hand-built human unit outside the local kind still reads amber', () => {
    const u = { state: 'human', tone: 'info', badge: 'Ready', word: 'ready to publish', flow: { gate: { label: 'Merge Gate', state: 'pending' } } } as unknown as Unit
    const base = { sharedCards: [], sharedVisible: [], framing: { define: null, design: null }, units: [u], prs: [], summary: [], summaryText: '', maxFixRounds: null } as WorkstreamUnits
    const out = spinePartition(base)
    expect(status(out.units[0])).toEqual(['human', 'warn', 'Ready to publish', 'ready to publish', { label: 'Merge Gate', state: 'pending' }])
    expect(out.framing).toEqual({ define: null, design: null })
  })
  test('everything else passes through', () => {
    const cards = [def, il, local('ld', 'verify-diff'), local('lb', 'verify-blackbox')]
    const base = part(cards)
    const out = spinePartition(base)
    expect([out.sharedCards, out.sharedVisible, out.prs, out.summary, out.summaryText, out.maxFixRounds]).toEqual([base.sharedCards, base.sharedVisible, base.prs, base.summary, base.summaryText, base.maxFixRounds])
    expect(out.units.map(u => [u.key, u.cards, u.rounds])).toEqual(base.units.map(u => [u.key, u.cards, u.rounds]))
  })
})

describe('isFramingRunning', () => {
  test('true while any framing step runs', () => {
    expect(isFramingRunning([])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'warn' }])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'run' }])).toBe(true)
    expect(isFramingRunning(framingStrip({ define: 'running', design: null }, null).items)).toBe(true)
    expect(isFramingRunning(framingStrip({ define: 'running', design: null }, { mode: 'investigate', reportExists: false }).items)).toBe(true)
    expect(isFramingRunning(framingStrip({ define: 'done', design: 'awaiting' }, null).items)).toBe(false)
  })
})

const pLane = (cardId: string, phase = 'verify-diff'): PanelLane => ({ cardId, vendor: 'v', model: 'm', phase, status: 'done', verdict: 'pass', bucket: 'pass', summary: null, durationSeconds: null, activeDurationSeconds: null, elapsedSeconds: null, startedAt: null })
const panelOf = (over: Partial<WorkstreamPanel> = {}): WorkstreamPanel => ({
  id: 'vp_1', consensus: 'pass', recorded: null, lanes: [pLane('a'), pLane('b')], decided: 2, vendors: ['v'], hasDisagreement: false,
  dissent: null, missingLaneIds: [], expectedLaneCount: null, reason: null, createdAt: 0, ...over
})
const rc = (...ids: string[]) => ids.map(id => card({ id }))

describe('shouldInlinePanelFooter', () => {
  test('flat footer only when every lane card renders above and no lane is missing', () => {
    expect(shouldInlinePanelFooter(panelOf(), rc('a', 'b'))).toBe(true)
    expect(shouldInlinePanelFooter(panelOf(), rc('b', 'x', 'a'))).toBe(true)
  })
  test('full diagnostic strip otherwise', () => {
    expect(shouldInlinePanelFooter(null, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(undefined, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), [])).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [pLane('a'), pLane('b', 'verify-blackbox')] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ reason: '1 expected lane(s) missing: c' }), rc('a', 'b'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ missingLaneIds: ['c'] }), rc('a', 'b'))).toBe(false)
  })
})

describe('shouldHideCardPrLink', () => {
  const unit = { kind: 'pr', repo: 'acme/api', number: 7 }
  test('hides the chip of a card on the unit\'s own PR', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'ACME/Api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { kind: 'pr', number: 7 })).toBe(true)
  })
  test('keeps every other link', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 8 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/web', number: 7 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: '7' }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, kind: 'local' })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, number: null })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 0 }, { ...unit, number: 0 })).toBe(false)
    expect(shouldHideCardPrLink(null, unit)).toBe(false)
    expect(shouldHideCardPrLink(undefined, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, null)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, undefined)).toBe(false)
  })
})

describe('verdictLabel / calloutKindLabel', () => {
  test('wire verdicts read Title Case', () => {
    const cases: [unknown, string][] = [
      ['pass', 'Passed'], ['passed', 'Passed'], ['reject', 'Rejected'], ['rejected', 'Rejected'], ['changes_requested', 'Rejected'], ['inconclusive', 'Inconclusive'],
      ['pending', 'Pending'], ['blocked', 'Blocked'], ['held', 'Held'], ['queued', 'Queued'], ['running', 'Running'], ['waiting', 'Waiting'], ['skipped', 'Skipped'], ['done', 'Done'],
      [' PASS ', 'Passed'], ['weird', 'Weird'], ['toString', 'ToString'], ['', ''], [null, ''], [undefined, ''], [3, '']
    ]
    for (const [v, want] of cases) expect(verdictLabel(v)).toBe(want)
  })
  test('callout prefixes read calm Sentence case', () => {
    const cases: [unknown, string][] = [
      ['rejected', 'Rejected'], ['needs input', 'Needs reply'], ['needs_input', 'Needs reply'], ['held', 'Held'], ['error', 'Error'], ['blocked', 'Blocked'],
      ['triage', 'Triage'], ['missing', 'Missing'], ['disagree', 'Disagree'], ['Missing', 'Missing'], ['advisory', 'Advisory'], ['constructor', 'Constructor'], ['', ''], [null, '']
    ]
    for (const [v, want] of cases) expect(calloutKindLabel(v)).toBe(want)
  })
})

describe('sidebarCardsRequest', () => {
  const UNFOCUSED = { enabled: false, queryKey: ['factonio', 'cards', '__unfocused__'], path: null } as const
  test('blank, missing or non-string sessions disable the query with no path', () => {
    for (const v of [null, undefined, '', ' ', '\t\n ', 0, 1, true, {}, [], ['sess'], { toString: () => 'sess' }]) {
      expect(sidebarCardsRequest(v)).toEqual(UNFOCUSED)
    }
  })
  test('a focused session is trimmed and URI-encoded into a scoped path', () => {
    expect(sidebarCardsRequest('sess_a')).toEqual({ enabled: true, queryKey: ['factonio', 'cards', 'sess_a'], path: '/cards?session_id=sess_a' })
    expect(sidebarCardsRequest('  sess b&c=d#e?f/ ')).toEqual({ enabled: true, queryKey: ['factonio', 'cards', 'sess b&c=d#e?f/'], path: '/cards?session_id=sess%20b%26c%3Dd%23e%3Ff%2F' })
    expect(sidebarCardsRequest('all').path).toBe('/cards?session_id=all')
  })
  test('property: every request is either disabled or scoped to the trimmed session', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.anything()), (v: unknown) => {
      const req = sidebarCardsRequest(v)
      const id = typeof v === 'string' ? v.trim() : ''
      if (!id) {
        expect(req).toEqual(UNFOCUSED)
        return
      }
      expect(req.enabled).toBe(true)
      expect(req.queryKey).toEqual(['factonio', 'cards', id])
      expect(req.path).toBe(`/cards?session_id=${encodeURIComponent(id)}`)
      expect(decodeURIComponent(req.path!.slice('/cards?session_id='.length))).toBe(id)
    }), FC)
  })
})

describe('validPlannedUnits', () => {
  test('a strict positive safe integer, never for investigations', () => {
    for (const v of [1, 2, 6, 7, Number.MAX_SAFE_INTEGER]) expect(validPlannedUnits({ planned_units: v }, 'feature')).toBe(v)
    expect(validPlannedUnits({ planned_units: 3 }, null)).toBe(3)
    expect(validPlannedUnits({ planned_units: 3 }, 'investigate')).toBeNull()
  })
  test('fails closed to null on anything else', () => {
    for (const v of [0, -1, 1.5, NaN, Infinity, -Infinity, 2 ** 53, '2', true, false, null, undefined, {}, [2], { n: 2 }]) {
      expect(validPlannedUnits({ planned_units: v }, 'feature')).toBeNull()
    }
    for (const meta of [null, undefined, 'x', 3, [], {}]) expect(validPlannedUnits(meta, 'feature')).toBeNull()
  })
})

describe('unitSegmentTone', () => {
  test('maps badge tones to segment tones; info runs blue; anything else waits', () => {
    const cases: [unknown, ReturnType<typeof unitSegmentTone>][] = [['ok', 'ok'], ['bad', 'bad'], ['warn', 'warn'], ['info', 'run'], ['muted', 'muted'], ['Muted', 'wait'], ['run', 'wait'], [undefined, 'wait'], ['', 'wait'], ['toString', 'wait']]
    for (const [tone, want] of cases) expect(unitSegmentTone({ tone } as Pick<Unit, 'tone'>)).toBe(want)
  })
})

const cu = (o: Partial<CollapsedUnit> = {}): CollapsedUnit => ({ state: 'queued', badge: 'Queued', tone: undefined, merged: false, isComplete: false, title: '', cards: [], ...o })
const MERGED_U = cu({ state: 'merged', badge: 'Merged', tone: 'ok', merged: true, isComplete: true })
const BUILDING_U = cu({ state: 'running', badge: 'Building', tone: 'info' })
const VERIFYING_U = cu({ state: 'running', badge: 'Verifying', tone: 'info' })
const REJECTED_U = cu({ state: 'attention', badge: 'Rejected', tone: 'bad' })
const BLOCKED_U = cu({ state: 'attention', badge: 'Blocked', tone: 'bad' })
const INCONCLUSIVE_U = cu({ state: 'attention', badge: 'Inconclusive', tone: 'warn' })
const CI_U = cu({ state: 'gate_wait', badge: 'Waiting on CI', tone: 'warn' })
const PASSED_U = cu({ state: 'done', badge: 'Passed', tone: 'ok', isComplete: true })

type HeadIn = Omit<Partial<CollapsedHeaderInput>, 'part'> & { units?: CollapsedUnit[]; shared?: Card[]; define?: string | null; design?: string | null; wsMode?: string; report?: boolean }
const HEAD_DEFAULTS = { wsState: 'completed', humanBadge: null, units: [], shared: [], define: null, design: null, wsMode: 'feature', report: false }
function hin(over: HeadIn = {}): CollapsedHeaderInput {
  const o = { ...HEAD_DEFAULTS, ...over }
  return {
    wsState: o.wsState, wsCards: o.wsCards ?? o.shared, meta: o.meta, humanBadge: o.humanBadge,
    part: { units: o.units, sharedCards: o.shared, framing: { define: o.define, design: o.design } }, mode: { mode: o.wsMode, reportExists: o.report },
  }
}
const st = (o: HeadIn) => {
  const r = collapsedWorkstreamStatus(hin(o))
  return [r.text, r.tone, r.running]
}

describe('collapsedWorkstreamStatus', () => {
  test('tier 1: the human turn (reply, publish, Design approval) wins over everything as amber Needs you', () => {
    expect(st({ humanBadge: { text: 'Needs reply' }, units: [REJECTED_U, BUILDING_U] })).toEqual(['Needs you', 'warn', false])
    expect(st({ humanBadge: { text: 'Ready to publish' }, units: [BUILDING_U] })).toEqual(['Needs you', 'warn', false])
    expect(st({ design: 'awaiting', units: [REJECTED_U] })).toEqual(['Needs you', 'warn', false])
    expect(st({ humanBadge: { text: '' }, units: [BUILDING_U] })).toEqual(['In progress', 'run', true])
  })
  test('tier 2: Attention is red for reject / block / workstream attention, amber for inconclusive only', () => {
    expect(st({ units: [INCONCLUSIVE_U, BLOCKED_U, REJECTED_U, BUILDING_U] })).toEqual(['Attention', 'bad', false])
    expect(st({ units: [REJECTED_U] })).toEqual(['Attention', 'bad', false])
    expect(st({ units: [INCONCLUSIVE_U, BLOCKED_U, BUILDING_U] })).toEqual(['Attention', 'bad', false])
    expect(st({ units: [BLOCKED_U] })).toEqual(['Attention', 'bad', false])
    expect(st({ units: [INCONCLUSIVE_U, BUILDING_U, CI_U] })).toEqual(['Attention', 'warn', false])
    expect(st({ units: [INCONCLUSIVE_U], wsState: 'attention' })).toEqual(['Attention', 'warn', false])
    expect(st({ units: [{ ...REJECTED_U, merged: true }] })).toEqual(['Done', 'ok', false])
    expect(st({ units: [{ ...INCONCLUSIVE_U, merged: true }] })).toEqual(['Done', 'ok', false])
    const blockedDefine = card({ id: 'd', phase: 'define', status: 'blocked', block_kind: 'error' })
    expect(st({ shared: [blockedDefine], define: 'attention' })).toEqual(['Attention', 'bad', false])
    expect(st({ shared: [card({ id: 'g', phase: 'design', status: 'done', verdict: 'reject' })] })).toEqual(['Attention', 'bad', false])
    expect(st({ shared: [card({ id: 'g', phase: 'design', status: 'done', verdict: 'inconclusive' })] })).toEqual(['Attention', 'warn', false])
    expect(st({ wsState: 'attention', units: [BUILDING_U] })).toEqual(['Attention', 'bad', false])
  })
  test('tier 3: a running unit, framing step (investigations too) or stray running card reads In progress', () => {
    expect(st({ units: [VERIFYING_U, BUILDING_U, CI_U], define: 'running' })).toEqual(['In progress', 'run', true])
    expect(st({ units: [VERIFYING_U, CI_U] })).toEqual(['In progress', 'run', true])
    expect(st({ define: 'running', wsMode: 'investigate' })).toEqual(['In progress', 'run', true])
    expect(st({ define: 'done', design: 'running' })).toEqual(['In progress', 'run', true])
    expect(st({ define: 'running', design: 'queued' })).toEqual(['In progress', 'run', true])
    const run = card({ id: 'r', status: 'running' })
    expect(st({ wsCards: [run], units: [MERGED_U] })).toEqual(['In progress', 'run', true])
    expect(st({ wsCards: [run], units: [{ ...MERGED_U, cards: [run] }] })).toEqual(['Done', 'ok', false])
    expect(st({ wsCards: [run], units: [{ ...PASSED_U, cards: [run] }] })).toEqual(['In progress', 'run', true])
    expect(st({ wsCards: [card({ id: 'x', status: 'done' })] })).toEqual(['Done', 'ok', false])
  })
  test('tier 4: Waiting is amber on an unmerged CI gate, muted when defined, queued, active or planned units remain', () => {
    expect(st({ units: [CI_U, cu()] })).toEqual(['Waiting', 'warn', false])
    expect(st({ units: [{ ...CI_U, merged: true }] })).toEqual(['Done', 'ok', false])
    expect(st({ define: 'done' })).toEqual(['Waiting', 'wait', false])
    expect(st({ define: 'done', design: 'done' })).toEqual(['Waiting', 'wait', false])
    expect(st({ define: 'done', design: 'queued' })).toEqual(['Waiting', 'wait', false])
    expect(st({ define: 'done', wsMode: 'investigate' })).toEqual(['Done', 'ok', false])
    expect(st({ define: 'done', units: [PASSED_U] })).toEqual(['Done', 'ok', false])
    expect(st({ units: [cu()] })).toEqual(['Waiting', 'wait', false])
    expect(st({ define: 'queued' })).toEqual(['Waiting', 'wait', false])
    expect(st({ design: 'queued' })).toEqual(['Waiting', 'wait', false])
    expect(st({ wsState: 'active', units: [PASSED_U] })).toEqual(['Waiting', 'wait', false])
    expect(st({ units: [PASSED_U], meta: { planned_units: 2 } })).toEqual(['Waiting', 'wait', false])
    expect(st({ units: [MERGED_U], meta: { planned_units: 4 } })).toEqual(['Waiting', 'wait', false])
    expect(st({ define: 'done', meta: { planned_units: 2 } })).toEqual(['Waiting', 'wait', false])
    expect(st({ units: [MERGED_U], wsMode: 'investigate', meta: { planned_units: 3 } })).toEqual(['Done', 'ok', false])
  })
  test('tier 5: everything settled reads Done (merged units, a reported investigation or nothing open)', () => {
    expect(st({ wsMode: 'investigate', report: true, define: 'done' })).toEqual(['Done', 'ok', false])
    expect(st({ wsMode: 'investigate', define: 'done' })).toEqual(['Done', 'ok', false])
    expect(st({ wsMode: 'feature', report: true })).toEqual(['Done', 'ok', false])
    expect(st({ units: [MERGED_U, MERGED_U] })).toEqual(['Done', 'ok', false])
    expect(st({ units: [MERGED_U, PASSED_U] })).toEqual(['Done', 'ok', false])
    expect(st({})).toEqual(['Done', 'ok', false])
  })
  test('a missing mode reads as a non-investigation', () => {
    const noMode = (o: HeadIn) => collapsedWorkstreamStatus({ ...hin(o), mode: null }).text
    expect([noMode({ define: 'done' }), noMode({ define: 'running' }), noMode({ units: [MERGED_U] })]).toEqual(['Waiting', 'In progress', 'Done'])
    const v = collapsedWorkstreamHeader({ ...hin({ define: 'done', meta: { planned_units: 2 } }), mode: undefined })
    expect([v.progress.totalUnits, v.note]).toEqual([2, null])
    expect(collapsedWorkstreamHeader({ ...hin({ define: 'done' }), mode: null }).note).toBe('Define done · awaiting units')
  })
})

const prog = (units: CollapsedUnit[], planned: number | null = null, kind: unknown = 'feature') => collapsedWorkstreamProgress(units, planned, kind)

describe('collapsedWorkstreamProgress', () => {
  test('total is max(spawned, planned); planned degrades gracefully', () => {
    expect(prog([MERGED_U, BUILDING_U], 4)).toMatchObject({ doneUnits: 1, totalUnits: 4, allDone: false, barMode: 'segments', pct: 25, breakdown: '1 merged · 1 building · 2 awaiting build' })
    expect(prog([MERGED_U, BUILDING_U], null)).toMatchObject({ totalUnits: 2, pct: 50, breakdown: '1 merged · 1 building' })
    expect(prog([MERGED_U, BUILDING_U], 1)).toMatchObject({ totalUnits: 2 })
    for (const bad of [0, -2, 1.5, NaN]) expect(prog([MERGED_U], bad).totalUnits).toBe(1)
    expect(prog([], 2)).toMatchObject({ doneUnits: 0, totalUnits: 2, barMode: 'segments', breakdown: '2 awaiting build', pct: 0 })
  })
  test('segments fill newest-first units oldest → newest with their tones, then neutral unspawned tracks', () => {
    expect(prog([cu(), BUILDING_U, { ...REJECTED_U, title: 'Glossary' }], 4).segments).toEqual([
      { tone: 'bad', label: 'Glossary: Rejected' }, { tone: 'run', label: 'Building' }, { tone: 'wait', label: 'Queued' }, { tone: 'unspawned', label: 'Awaiting build' },
    ])
    expect(prog([MERGED_U], 6).segments.length).toBe(6)
  })
  test('more than 6 units fill a continuous proportional bar', () => {
    expect(prog([MERGED_U, MERGED_U, BUILDING_U], 7)).toMatchObject({ barMode: 'continuous', segments: [], pct: 29, totalUnits: 7 })
    expect(prog(Array.from({ length: 9 }, () => MERGED_U))).toMatchObject({ barMode: 'continuous', allDone: true, pct: 100, breakdown: null })
  })
  test('nothing to count: investigations and unitless workstreams', () => {
    const none = { doneUnits: 0, totalUnits: 0, allDone: false, barMode: 'none' as const, segments: [], pct: 0, breakdown: null }
    expect(prog([], null)).toEqual(none)
    expect(prog([], 3, 'investigate')).toEqual(none)
  })
  test('breakdown: signal order, at most 3 parts, awaiting build keeps the last slot; uniform done omits it', () => {
    expect(prog([BUILDING_U, REJECTED_U]).breakdown).toBe('1 rejected · 1 building')
    expect(prog([MERGED_U, MERGED_U]).breakdown).toBeNull()
    expect(prog([MERGED_U, PASSED_U]).breakdown).toBeNull()
    const all = [cu({ badge: 'Pending' }), CI_U, VERIFYING_U, BUILDING_U, PASSED_U, MERGED_U, INCONCLUSIVE_U, BLOCKED_U, REJECTED_U,
      cu({ badge: 'Ready to publish', tone: 'warn', state: 'human' }), cu({ badge: 'Needs reply', tone: 'warn', state: 'needs_input' }), cu({ badge: 'Ready' })]
    expect(prog(all).breakdown).toBe('1 needs reply · 2 ready to publish · 1 rejected')
    expect(prog(all.slice(0, 6)).breakdown).toBe('1 merged · 1 passed · 1 building')
    expect(prog(all.slice(0, 3)).breakdown).toBe('1 verifying · 1 waiting on CI · 1 queued')
    expect(prog(all.slice(0, 6), 8).breakdown).toBe('1 merged · 1 passed · 2 awaiting build')
    expect(prog([BLOCKED_U, INCONCLUSIVE_U, cu(), cu()]).breakdown).toBe('1 blocked · 1 inconclusive · 2 queued')
  })
  test('a Countersigned unit counts after merged, reads a settled muted segment and never reads Attention', () => {
    const pre = cu({ state: 'countersigned', badge: 'Countersigned', tone: 'muted' })
    const landed = cu({ state: 'merged', badge: 'Countersigned', tone: 'muted', merged: true, isComplete: true })
    expect(prog([BUILDING_U, PASSED_U, pre, MERGED_U]).breakdown).toBe('1 merged · 1 countersigned · 1 passed')
    expect(prog([pre, landed])).toMatchObject({ breakdown: '2 countersigned', doneUnits: 1, segments: [{ tone: 'muted', label: 'Countersigned' }, { tone: 'muted', label: 'Countersigned' }] })
    expect(prog([cu(), pre], 3)).toMatchObject({ breakdown: '1 countersigned · 1 queued · 1 awaiting build', segments: [{ tone: 'muted' }, { tone: 'wait' }, { tone: 'unspawned' }] })
    expect(st({ wsState: 'active', units: [pre, landed] })).toEqual(['Waiting', 'wait', false])
    expect(st({ units: [landed, MERGED_U] })).toEqual(['Done', 'ok', false])
    expect(unitGitTone(pre.tone)).toBe('muted')
  })
})

describe('collapsedFramingNote', () => {
  test('framing copy in precedence order', () => {
    const cases: [string | null, string | null, string][] = [
      ['running', 'awaiting', 'Design preview waiting for review'], ['done', 'running', 'Design running · no units yet'],
      ['running', 'queued', 'Define running · no units yet'], ['done', 'queued', 'Define done · awaiting units'], ['done', null, 'Define done · awaiting units'],
      ['attention', 'queued', 'Define needs attention'], ['queued', 'attention', 'Design needs attention'], ['done', 'attention', 'Design needs attention'],
      ['attention', 'done', 'Define needs attention'], ['queued', null, 'Define queued · no units yet'],
      [null, 'queued', 'Design queued · no units yet'], [null, null, 'No units yet'], ['weird', 'skipped', 'No units yet'],
    ]
    for (const [define, design, want] of cases) expect([define, design, collapsedFramingNote({ define, design }, 'feature')]).toEqual([define, design, want])
    expect(collapsedFramingNote(null, undefined)).toBe('No units yet')
    expect(collapsedFramingNote({ define: 'done', design: null }, 'feature', true)).toBe('Define done · awaiting units')
    expect(collapsedFramingNote(null, 'feature', true)).toBe('No units yet')
  })
  test('investigations: Report ready > Investigation running > No code changes', () => {
    const inv = (define: string | null, report?: unknown) => collapsedFramingNote({ define, design: null }, 'investigate', report)
    expect(inv('done', true)).toBe('Report ready')
    expect(inv('running', true)).toBe('Report ready')
    expect(inv('running')).toBe('Investigation running')
    expect(inv('running', false)).toBe('Investigation running')
    for (const report of [undefined, false, 'true', 1, null]) expect([report, inv('done', report)]).toEqual([report, 'No code changes'])
    expect(inv('queued', 'true')).toBe('No code changes')
    expect(collapsedFramingNote(null, 'investigate')).toBe('No code changes')
  })
})

describe('collapsedWorkstreamHeader', () => {
  test('reads planned_units from the meta and shows framing copy only with nothing to count', () => {
    const v = collapsedWorkstreamHeader(hin({ units: [BUILDING_U], define: 'done', meta: { planned_units: 3 } }))
    expect([v.status.text, v.progress.totalUnits, v.progress.breakdown, v.note]).toEqual(['In progress', 3, '1 building · 2 awaiting build', null])
    const d = collapsedWorkstreamHeader(hin({ define: 'done', meta: { planned_units: 'x' } }))
    expect([d.status.text, d.progress.barMode, d.note]).toEqual(['Waiting', 'none', 'Define done · awaiting units'])
    const inv = collapsedWorkstreamHeader(hin({ wsMode: 'investigate', report: true, define: 'done', meta: { planned_units: 2 } }))
    expect([inv.status.text, inv.progress.totalUnits, inv.note]).toEqual(['Done', 0, 'Report ready'])
    const running = collapsedWorkstreamHeader(hin({ wsMode: 'investigate', define: 'running' }))
    expect([running.status.text, running.status.tone, running.note]).toEqual(['In progress', 'run', 'Investigation running'])
    const bare = collapsedWorkstreamHeader(hin({ wsMode: 'investigate', define: 'done' }))
    expect([bare.status.text, bare.note]).toEqual(['Done', 'No code changes'])
  })
  test('Row 1 never reads complete while planned units remain unspawned', () => {
    const part = collapsedWorkstreamHeader(hin({ units: [MERGED_U], define: 'done', meta: { planned_units: 3 } }))
    expect([part.status, part.progress.doneUnits, part.progress.totalUnits, part.progress.breakdown])
      .toEqual([{ text: 'Waiting', tone: 'wait', running: false }, 1, 3, '1 merged · 2 awaiting build'])
    const all = collapsedWorkstreamHeader(hin({ units: [MERGED_U, MERGED_U, MERGED_U], define: 'done', meta: { planned_units: 3 } }))
    expect([all.status, all.progress.doneUnits, all.progress.totalUnits, all.progress.allDone])
      .toEqual([{ text: 'Done', tone: 'ok', running: false }, 3, 3, true])
  })
  const unitArb = fc.constantFrom(MERGED_U, BUILDING_U, VERIFYING_U, REJECTED_U, BLOCKED_U, INCONCLUSIVE_U, CI_U, PASSED_U, cu())
  const stepArb = fc.constantFrom(null, 'done', 'running', 'queued', 'attention', 'awaiting', 'skipped')
  test('property: progress stays consistent for any units and planned count', () => {
    fc.assert(fc.property(fc.array(unitArb, { maxLength: 9 }), fc.oneof(fc.constant(null), fc.integer({ min: -3, max: 12 })), fc.constantFrom('feature', 'investigate'), (units, planned, mode) => {
      const p = prog(units, planned, mode)
      if (mode === 'investigate') return expect([p.totalUnits, p.barMode, p.breakdown]).toEqual([0, 'none', null])
      expect(p.totalUnits).toBe(Math.max(units.length, planned !== null && planned > 0 ? planned : 0))
      expect(p.doneUnits).toBeLessThanOrEqual(p.totalUnits)
      expect(p.pct).toBe(p.totalUnits ? Math.round((100 * p.doneUnits) / p.totalUnits) : 0)
      expect(p.segments.length).toBe(p.barMode === 'segments' ? p.totalUnits : 0)
      expect(p.breakdown === null).toBe(p.totalUnits === 0 || p.allDone)
      expect((p.breakdown ?? '').split(' · ').length).toBeLessThanOrEqual(3)
    }), FC)
  })
  // The tier any input must land in when one of the top 3 triggers holds (null: Waiting or Done).
  function expectedTier(units: CollapsedUnit[], define: string | null, design: string | null, wsState: string, human: boolean): CollapsedStatusText | null {
    if (human || design === 'awaiting') return 'Needs you'
    if (wsState === 'attention' || units.some(u => !u.merged && u.state === 'attention')) return 'Attention'
    return units.some(u => u.state === 'running') || define === 'running' || design === 'running' ? 'In progress' : null
  }
  test('property: a closed 5-label set in strict tier precedence; only In progress runs', () => {
    const TONES: Record<CollapsedStatusText, readonly string[]> = { 'Needs you': ['warn'], Attention: ['bad', 'warn'], 'In progress': ['run'], Waiting: ['warn', 'wait'], Done: ['ok'] }
    fc.assert(fc.property(fc.array(unitArb, { maxLength: 6 }), stepArb, stepArb, fc.constantFrom('attention', 'active', 'completed'), fc.boolean(), fc.constantFrom('feature', 'investigate'), (units, define, design, wsState, human, wsMode) => {
      const s = collapsedWorkstreamStatus(hin({ units, define, design, wsState, wsMode, humanBadge: human ? { text: 'Needs reply' } : null }))
      expect(COLLAPSED_STATUS_LABELS).toContain(s.text)
      expect(TONES[s.text]).toContain(s.tone)
      expect(s.running).toBe(s.tone === 'run')
      const tier = expectedTier(units, define, design, wsState, human)
      if (tier) expect(s.text).toBe(tier)
      if (!tier && units.some(u => !u.merged && u.state === 'gate_wait')) expect([s.text, s.tone]).toEqual(['Waiting', 'warn'])
    }), FC)
  })
})

// --- tier-1 `GET /workstreams` summaries and tier-2 lazy workstream detail ------------------------

describe('sidebarWorkstreamsRequest', () => {
  const UNFOCUSED = { enabled: false, queryKey: ['factonio', 'workstreams', '__unfocused__'], path: null, fallbackPath: null } as const
  test('blank, missing or non-string sessions disable the poll with no path at all', () => {
    for (const v of [null, undefined, '', ' ', '\t\n ', 0, true, {}, ['sess'], { toString: () => 'sess' }]) expect(sidebarWorkstreamsRequest(v)).toEqual(UNFOCUSED)
  })
  test('a focused session is trimmed and URI-encoded into the summary path and the legacy fallback', () => {
    expect(sidebarWorkstreamsRequest('  sess b&c=d#e?f/ ')).toEqual({
      enabled: true, queryKey: ['factonio', 'workstreams', 'sess b&c=d#e?f/'],
      path: '/workstreams?session_id=sess%20b%26c%3Dd%23e%3Ff%2F', fallbackPath: '/cards?session_id=sess%20b%26c%3Dd%23e%3Ff%2F',
    })
  })
  test('property: every request is disabled or scoped to the trimmed session on both paths', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.anything()), (v: unknown) => {
      const req = sidebarWorkstreamsRequest(v)
      const id = typeof v === 'string' ? v.trim() : ''
      if (!id) return expect(req).toEqual(UNFOCUSED)
      expect(req.queryKey).toEqual(['factonio', 'workstreams', id])
      expect(req.path).toBe(`/workstreams?session_id=${encodeURIComponent(id)}`)
      expect(req.fallbackPath).toBe(`/cards?session_id=${encodeURIComponent(id)}`)
    }), FC)
  })
})

describe('workstreamCardsRequest', () => {
  const OFF = { enabled: false, queryKey: ['factonio', 'workstream-cards', '__unfocused__', ''], path: null } as const
  test('never unscoped: a blank session or a non-string workstream disables the detail fetch', () => {
    for (const sid of [null, undefined, '', '  ', 7]) expect(workstreamCardsRequest('acme-api-x', sid)).toEqual(OFF)
    for (const t of [7, true, {}, ['acme']]) expect(workstreamCardsRequest(t, 'sess')).toEqual(OFF)
  })
  test('a workstream reads its own cards; a blank or missing workstream reads the ungrouped ones', () => {
    expect(workstreamCardsRequest(' acme a&b ', ' s 1 ')).toEqual({ enabled: true, queryKey: ['factonio', 'workstream-cards', 's 1', 'acme a&b'], path: '/cards?workstream=acme%20a%26b&session_id=s%201' })
    for (const t of [null, undefined, '', '   ']) {
      expect(workstreamCardsRequest(t, 'sess')).toEqual({ enabled: true, queryKey: ['factonio', 'workstream-cards', 'sess', ''], path: '/cards?ungrouped=true&session_id=sess' })
    }
  })
})

describe('isWorkstreamsSummaryPayload / shouldFallbackToCards', () => {
  test('only a plain object with a workstreams array and no cards array is a summary', () => {
    expect(isWorkstreamsSummaryPayload({ workstreams: [] })).toBe(true)
    expect(isWorkstreamsSummaryPayload({ workstreams: [{ workstream: 'a' }], counts: {}, cards: null })).toBe(true)
    for (const v of [null, undefined, [], 'x', { cards: [] }, { workstreams: {} }, { workstreams: [], cards: [] }, {}]) expect(isWorkstreamsSummaryPayload(v)).toBe(false)
  })
  test('only HTTP 404 / 405 fall back to /cards; 5xx, 4xx and network errors stay errors', () => {
    for (const e of [{ status: 404 }, { statusCode: 405 }, { response: { status: 404 } }, new Error('HTTP 405: Method Not Allowed')]) expect(shouldFallbackToCards(e)).toBe(true)
    for (const e of [{ status: 500 }, { status: 403 }, { status: 400 }, { status: 406 }, new Error('network down'), null, undefined, 'x']) expect(shouldFallbackToCards(e)).toBe(false)
  })
})

const wsum = (o: Partial<WorkstreamSummary> = {}): WorkstreamSummary => ({ workstream: 'acme-api-x', state: 'active', mode: 'feature', framing: { define: 'done', design: null }, units: [], ...o })
const MERGED_SU = { key: 'pr:acme/api#1', kind: 'pr', title: 'one', state: 'merged', badge: 'Merged', tone: 'ok', merged: true, is_complete: true }
const BUILDING_SU = { key: 'pr:acme/api#2', kind: 'pr', title: 'two', state: 'running', badge: 'Building', tone: 'info', merged: false, is_complete: false }

describe('summaryCollapsedHeader', () => {
  test('a closed 2-unit workstream past any card limit reads Done with 2/2 units and no breakdown', () => {
    const h = summaryCollapsedHeader(wsum({ state: 'completed', planned_units: 2, closed: true, units: [MERGED_SU, { ...MERGED_SU, key: 'pr:acme/api#3' }] }))
    expect([h.view.status.text, h.view.status.tone, h.view.progress.doneUnits, h.view.progress.totalUnits, h.view.progress.allDone, h.view.progress.breakdown, h.view.note]).toEqual(['Done', 'ok', 2, 2, true, null, null])
    expect(h.view.progress.segments.map(sg => [sg.tone, sg.label])).toEqual([['ok', 'one: Merged'], ['ok', 'one: Merged']])
  })
  test('unspawned planned units keep it Waiting with an awaiting-build breakdown', () => {
    const h = summaryCollapsedHeader(wsum({ state: 'completed', planned_units: 3, units: [MERGED_SU] }))
    expect([h.view.status.text, h.view.progress.totalUnits, h.view.progress.breakdown]).toEqual(['Waiting', 3, '1 merged · 2 awaiting build'])
    expect(summaryCollapsedHeader(wsum({ units: [BUILDING_SU] })).view.status).toEqual({ text: 'In progress', tone: 'run', running: true })
  })
  test('shared framing attention and stray running cards rank like their card-backed tiers', () => {
    const tier = (o: Partial<WorkstreamSummary>) => { const v = summaryCollapsedHeader(wsum({ state: 'completed', framing: null, ...o })).view.status; return [v.text, v.tone] }
    expect(tier({ shared_attention: 'reject' })).toEqual(['Attention', 'bad'])
    expect(tier({ shared_attention: 'block' })).toEqual(['Attention', 'bad'])
    expect(tier({ shared_attention: 'inconclusive', state: 'attention' })).toEqual(['Attention', 'warn'])
    expect(tier({ shared_attention: 'bogus' as never })).toEqual(['Done', 'ok'])
    expect(tier({ has_stray_running: true })).toEqual(['In progress', 'run'])
    expect(tier({ has_stray_running: 'yes' as never })).toEqual(['Done', 'ok'])
    expect(tier({ human_badge: 'Ready to publish', shared_attention: 'reject' })).toEqual(['Needs you', 'warn'])
    expect(tier({ human_turn: true })).toEqual(['Needs you', 'warn'])
    expect(tier({ human_badge: '  ', human_turn: false })).toEqual(['Done', 'ok'])
  })
  test('units map defensively: malformed entries drop, wrong-typed fields read empty', () => {
    const h = summaryCollapsedHeader(wsum({ state: 'completed', units: [null, 'x', { badge: 7, tone: 3, title: null, merged: 'yes', is_complete: 1 }] as never }))
    expect([h.view.progress.doneUnits, h.view.progress.totalUnits, h.view.progress.segments]).toEqual([0, 1, [{ tone: 'wait', label: '' }]])
    expect(summaryCollapsedHeader(wsum({ units: [{ badge: 'Rejected', state: 'attention', tone: 'bad', merged: false }] })).view.status.text).toBe('Attention')
  })
  test('framing, mode and investigation copy come from the summary alone', () => {
    const inv = summaryCollapsedHeader(wsum({ mode: 'investigate', read_only: true, report_exists: true, planned_units: 2, state: 'completed' }))
    expect([inv.mode, inv.view.progress.totalUnits, inv.view.note]).toEqual([{ mode: 'investigate', readOnly: true, reportName: null, reportExists: true }, 0, 'Report ready'])
    const design = summaryCollapsedHeader(wsum({ framing: { define: 'done', design: 'awaiting' }, state: 'completed' }))
    expect([design.view.status.text, design.view.note]).toEqual(['Needs you', 'Design preview waiting for review'])
    expect(summaryCollapsedHeader(wsum({ framing: { define: 3, design: [] } as never, mode: 'nope' })).mode).toEqual({ mode: null, readOnly: false, reportName: null, reportExists: false })
    expect(summaryCollapsedHeader(wsum({ framing: null, state: 'completed' })).view.note).toBe('No units yet')
    expect(summaryCollapsedHeader(wsum({ framing: { define: 'running', design: null } })).view.note).toBe('Define running · no units yet')
  })
  test('names, subtitle, archive and card count are re-checked on read', () => {
    const h = summaryCollapsedHeader(wsum({ workstream: ' acme-api-x ', repo: 'acme/api', display_name: 'Sidebar rewrite', state: 'attention', attention_subtitle: { text: 'Code Check rejected', tone: 'warn' }, can_archive: true, running_count: 0, card_count: 12 }))
    expect([h.workstream, h.head, h.displayName, h.subtitle, h.canArchive, h.cardCount]).toEqual(['acme-api-x', { workstream: 'acme-api-x', state: 'attention', name: { repo: 'api', slug: 'x' } }, 'Sidebar rewrite', { text: 'Code Check rejected', tone: 'warn' }, true, 12])
    const bad = summaryCollapsedHeader(wsum({ workstream: null, state: 'attention', display_name: 'see holdout/x', attention_subtitle: { text: 'two\nlines', tone: 'warn' }, can_archive: true, card_count: -1 }))
    expect([bad.workstream, bad.head.name.slug, bad.displayName, bad.subtitle, bad.canArchive, bad.cardCount]).toEqual(['', 'Ungrouped', null, null, false, 0])
    expect(summaryCollapsedHeader(wsum({ state: 'attention', attention_subtitle: { text: 'x', tone: 'loud' } })).subtitle).toEqual({ text: 'x', tone: 'bad' })
    expect(summaryCollapsedHeader(wsum({ state: 'active', attention_subtitle: { text: 'x', tone: 'bad' } })).subtitle).toBeNull()
    for (const o of [{ can_archive: false }, { running_count: 1 }, { workstream: '-bad slug' }]) expect(summaryCollapsedHeader(wsum({ can_archive: true, ...o })).canArchive).toBe(false)
    expect(summaryCollapsedHeader(wsum({ can_archive: true, running_count: null })).canArchive).toBe(true)
  })
  test('fallback_name: a barrier-clean served topic, null when omitted, invalid, tainted or a display_name is served', () => {
    const fb = (o: Partial<WorkstreamSummary>) => { const h = summaryCollapsedHeader(wsum(o)); return [h.displayName, h.fallbackName] }
    expect(fb({ fallback_name: 'Sidebar framing inline ledger' })).toEqual([null, 'Sidebar framing inline ledger'])
    expect(fb({})).toEqual([null, null])
    for (const v of [null, 7, '', '   ', 'see holdout/x']) expect(fb({ fallback_name: v as never })).toEqual([null, null])
    expect(fb({ display_name: 'Sidebar rewrite', fallback_name: 'Sidebar framing inline ledger' })).toEqual(['Sidebar rewrite', null])
    expect(fb({ display_name: 'see holdout/x', fallback_name: 'Sidebar framing inline ledger' })).toEqual([null, 'Sidebar framing inline ledger'])
  })
})

describe('summaryFilterCounts / filterWorkstreamSummaries / summaryHasLiveChecks', () => {
  const list = [wsum({ state: 'attention', unresolved_attention: 2, card_count: 4 }), wsum({ state: 'active', unresolved_attention: 1.5, card_count: 3 }), wsum({ state: 'completed', card_count: 140 })]
  test('All / Active pills, the backend hot count when valid (else the local sum) and total cards', () => {
    expect(summaryFilterCounts(list, { unresolved_attention: 5, total_cards: 200 })).toEqual({ all: 3, active: 2, hot: 5, cards: 200 })
    expect(summaryFilterCounts(list, { unresolved_attention: -1, total_cards: 'x' } as never)).toEqual({ all: 3, active: 2, hot: 2, cards: 147 })
    expect(summaryFilterCounts([null, ...list] as never, null)).toEqual({ all: 3, active: 2, hot: 2, cards: 147 })
    expect(summaryFilterCounts([], { unresolved_attention: 3, total_cards: 0 })).toEqual({ all: 0, active: 0, hot: 0, cards: 0 })
  })
  test('Active drops completed workstreams; any other filter keeps every summary in order', () => {
    expect(filterWorkstreamSummaries(list, 'open').map(w => w.state)).toEqual(['attention', 'active'])
    expect(filterWorkstreamSummaries([...list, 'x'] as never, 'all').map(w => w.state)).toEqual(['attention', 'active', 'completed'])
  })
  test('the 3s live poll follows any summary with has_live_checks === true', () => {
    expect(summaryHasLiveChecks([wsum(), wsum({ has_live_checks: true })])).toBe(true)
    for (const v of [[wsum({ has_live_checks: 'true' as never })], [], null, {}]) expect(summaryHasLiveChecks(v)).toBe(false)
  })
})

describe('canonicalSidebarPayload (mixed-era GET /cards and GET /workstreams reads)', () => {
  test('historical tenant cards and summary rows read as workstream; canonical payloads keep their identity', () => {
    const legacy = { cards: [{ id: 'a', tenant: 'ws-a' }, { id: 'b', workstream: 'ws-b' }], workstreams: { 'ws-a': { kind: 'bug' } }, counts: { all: 2 } }
    const out = canonicalSidebarPayload(legacy)
    expect(out as unknown).toEqual({ cards: [{ id: 'a', workstream: 'ws-a' }, { id: 'b', workstream: 'ws-b' }], workstreams: { 'ws-a': { kind: 'bug' } }, counts: { all: 2 } })
    expect(out.cards[1]).toBe(legacy.cards[1])
    const summary = { session_id: 's', workstreams: [{ tenant: 'ws-a', state: 'active' }] }
    expect(canonicalSidebarPayload(summary).workstreams as unknown).toEqual([{ workstream: 'ws-a', state: 'active' }])
    const modern = { cards: [{ id: 'a', workstream: 'ws-a' }], workstreams: [{ workstream: 'ws-a' }] }
    expect(canonicalSidebarPayload(modern)).toBe(modern)
    for (const v of [null, undefined, 'x', [{ tenant: 'a' }]]) expect(canonicalSidebarPayload(v)).toBe(v)
  })
  test('a present canonical workstream wins over tenant, even null (fail closed)', () => {
    const out = canonicalSidebarPayload({ cards: [{ id: 'a', workstream: null, tenant: 'ws-a' }, { id: 'b', workstream: 'ws-b', tenant: 'ws-x' }, null, 'x'] })
    expect(out.cards as unknown).toEqual([{ id: 'a', workstream: null }, { id: 'b', workstream: 'ws-b' }, null, 'x'])
  })
  test('a non-string canonical workstream reads as ungrouped (cards) or is dropped (summaries), never as tenant', () => {
    const bad = [7, {}, true, null, ['ws-a']]
    for (const workstream of bad) {
      const out = canonicalSidebarPayload({ cards: [{ id: 'c1', workstream, tenant: 'acme', status: 'running' }, { id: 'c2', tenant: 'acme', status: 'running' }] })
      expect(out.cards as unknown).toEqual([{ id: 'c1', workstream: null, status: 'running' }, { id: 'c2', workstream: 'acme', status: 'running' }])
      const bare = canonicalSidebarPayload({ cards: [{ id: 'c1', workstream }] })
      expect(bare.cards as unknown).toEqual([{ id: 'c1', workstream: null }])
      const sum = canonicalSidebarPayload({ workstreams: [{ workstream, tenant: 'acme' }, { workstream }, { tenant: 'acme', state: 'active' }, { workstream: 'ws-b' }, 'x'] })
      expect(sum.workstreams as unknown).toEqual([{ workstream: 'acme', state: 'active' }, { workstream: 'ws-b' }, 'x'])
    }
    expect(canonicalSidebarPayload({ cards: [{ id: 'c', tenant: 5 }] }).cards as unknown).toEqual([{ id: 'c', workstream: null }])
    expect(canonicalSidebarPayload({ workstreams: [{ tenant: 5 }, { state: 'x' }] }).workstreams as unknown).toEqual([{ state: 'x' }])
  })
})

describe('newest-first sidebar order (Workstreams, Units, summaries)', () => {
  const ws = (cards: Card[]) => [...new Set(cards.map(c => c.workstream || ''))].map(t => [t, cards.filter(c => (c.workstream || '') === t)] as const)
  const order = (cards: Card[], visible: Card[] = cards, states?: ReadonlyMap<string, string>) => groupWorkstreams(new Map(ws(cards)), visible, [], states).map(g => g.workstream)
  const born = (cs: readonly Card[]) => Math.min(...cs.map(c => c.created_at).filter((t): t is number => typeof t === 'number' && Number.isFinite(t) && t > 0))
  test('property: order is creation time desc then workstream code point, stable under status, verdict, started_at, states and filters', () => {
    const at = fc.oneof(fc.integer({ min: 1, max: 9 }), fc.constantFrom(null, undefined, 0, -3, Number.NaN, Number.POSITIVE_INFINITY))
    const arb = fc.array(fc.record({ w: fc.constantFrom('', 'a', 'B', 'b', 'é', 'a-1'), at, status: fc.constantFrom('running', 'blocked', 'done', 'todo', 'triage'), verdict: fc.constantFrom(null, 'pass', 'reject') }), { maxLength: 12 })
    const flip = fc.array(fc.record({ status: fc.constantFrom('running', 'blocked', 'done'), verdict: fc.constantFrom(null, 'reject', 'pass'), started: fc.nat(99), state: fc.constantFrom('attention', 'active', 'completed') }), { minLength: 12, maxLength: 12 })
    fc.assert(fc.property(arb, flip, fc.array(fc.boolean(), { minLength: 12, maxLength: 12 }), (specs, muts, keep) => {
      const cards = specs.map((s, i) => card({ id: `c${i}`, workstream: s.w, created_at: s.at as number, status: s.status, verdict: s.verdict, phase: 'build' }))
      const got = order(cards)
      const key = new Map(ws(cards).map(([t, cs]) => [t, born(cs)]))
      const rank = (t: string) => (Number.isFinite(key.get(t)) ? key.get(t)! : 0)
      expect(got).toEqual([...key.keys()].sort((x, y) => rank(y) - rank(x) || (x < y ? -1 : x > y ? 1 : 0)))
      const moved = cards.map((c, i) => ({ ...c, status: muts[i]!.status, verdict: muts[i]!.verdict, started_at: muts[i]!.started }))
      expect(order(moved, moved, new Map(got.map((t, i) => [t, muts[i]!.state])))).toEqual(got)
      const visible = cards.filter((_, i) => keep[i])
      expect(order(cards, visible)).toEqual(got.filter(t => visible.some(c => (c.workstream || '') === t)))
    }), FC)
  })
  test('ties sort by plain code point (never locale); no usable created_at sorts last; a new Workstream goes on top', () => {
    const c = (id: string, workstream: string, created_at?: unknown) => card({ id, workstream, status: 'done', created_at: created_at as number })
    expect(order([c('1', 'a', 5), c('2', 'B', 5), c('3', 'Z', 5)])).toEqual(['B', 'Z', 'a'])
    expect(order([c('1', 'n', null), c('2', 'm'), c('3', 'k', 0), c('4', 'x', 2), c('5', 'j', Number.NaN), c('6', 'i', -1)])).toEqual(['x', 'i', 'j', 'k', 'm', 'n'])
    const base = [c('1', 'old', 1), c('2', 'old', 50), c('3', 'mid', 3)]
    expect(order(base)).toEqual(['mid', 'old'])
    expect(order([...base, c('4', 'mid', 99), c('5', 'new', 4)])).toEqual(['new', 'mid', 'old'])
    // Ungrouped cards have no byWorkstream entry: their visible cards date them.
    expect(groupWorkstreams(new Map([['a', [c('1', 'a', 2)]]]), [c('1', 'a', 2), c('2', '', 7)], []).map(g => g.workstream)).toEqual(['', 'a'])
  })
  test('parity fixture: Units newest first by their earliest card (id desc on ties); PR chips stay by number', () => {
    const pr = (number: number) => ({ repo: 'acme/api', number })
    const cards = [
      card({ id: 'd', phase: 'define', status: 'done', created_at: 1 }), card({ id: 'b7', phase: 'build', status: 'done', pr: pr(7), created_at: 2 }),
      card({ id: 'v7', phase: 'verify-code', status: 'done', verdict: 'pass', pr: pr(7), created_at: 3 }),
      card({ id: 'b8', phase: 'build', status: 'running', pr: pr(8), created_at: 5 }), card({ id: 'b9', phase: 'build', status: 'blocked', pr: pr(9), created_at: 5 }),
    ]
    for (const cs of [cards, [...cards].reverse()]) {
      const part = partitionWorkstreamUnits(cs, cs, {}, [], [])
      expect(part.units.map(u => u.key)).toEqual(['pr:acme/api#9', 'pr:acme/api#8', 'pr:acme/api#7'])
      expect(part.units[2]?.cards.map(c => c.id)).toEqual(['b7', 'v7'])
      expect(part.prs.map(p => p.key)).toEqual(['pr:acme/api#7', 'pr:acme/api#8', 'pr:acme/api#9'])
    }
  })
  test('mixed-era summaries render server order verbatim, with or without created_at; old ascending and new descending units both fill the bar oldest → newest', () => {
    const rows = [wsum({ workstream: 'acme-api-b', created_at: 10 }), wsum({ workstream: 'acme-api-a', state: 'attention' }), wsum({ workstream: 'acme-api-c', created_at: null, state: 'completed' }), wsum({ workstream: 'acme-api-d', created_at: 'x' as never })]
    for (const f of ['all', 'open']) expect(filterWorkstreamSummaries(rows, f).map(w => summaryCollapsedHeader(w).workstream)).toEqual(['acme-api-b', 'acme-api-a', 'acme-api-c', 'acme-api-d'].filter(t => f === 'all' || t !== 'acme-api-c'))
    expect((canonicalSidebarPayload({ workstreams: rows }).workstreams as WorkstreamSummary[]).map(w => w.workstream)).toEqual(['acme-api-b', 'acme-api-a', 'acme-api-c', 'acme-api-d'])
    // Old gateways omit `created_at` and send units oldest first; new ones send it (even null) with units newest first.
    const segs = (o: Partial<WorkstreamSummary>) => summaryCollapsedHeader(wsum({ planned_units: 3, ...o })).view.progress.segments.map(sg => [sg.tone, sg.label])
    const expected = [['ok', 'one: Merged'], ['run', 'two: Building'], ['unspawned', 'Awaiting build']]
    expect(segs({ units: [MERGED_SU, BUILDING_SU] })).toEqual(expected)
    expect(segs({ created_at: 10, units: [BUILDING_SU, MERGED_SU] })).toEqual(expected)
    expect(segs({ created_at: null, units: [BUILDING_SU, MERGED_SU] })).toEqual(expected)
  })
})

describe('collapsed completion duration', () => {
  const GOLD = { wallSeconds: 1290, activeSeconds: 1100 }
  const dur = (o: HeadIn, completion: WorkstreamCompletion | null) => collapsedWorkstreamHeader({ ...hin(o), completion }).duration
  test('only a Done workstream with a known wall time shows it; the tooltip adds Active when known', () => {
    expect(dur({ units: [MERGED_U] }, GOLD)).toEqual({ text: '21m 30s', title: 'Wall 21m 30s · Active 18m 20s' })
    expect(dur({ units: [MERGED_U] }, { wallSeconds: 1290, activeSeconds: null })).toEqual({ text: '21m 30s', title: 'Wall 21m 30s' })
    expect(dur({ units: [MERGED_U] }, { wallSeconds: 0, activeSeconds: 0 })).toEqual({ text: '0s', title: 'Wall 0s · Active 0s' })
    expect(dur({ units: [MERGED_U] }, { wallSeconds: null, activeSeconds: 1100 })).toBeNull()
    expect(dur({ units: [MERGED_U] }, null)).toBeNull()
    expect(collapsedWorkstreamHeader(hin({ units: [MERGED_U] })).duration).toBeNull()
    // Needs you, Attention, In progress and Waiting never show it.
    for (const o of [{ humanBadge: { text: 'Needs reply' } }, { units: [REJECTED_U] }, { units: [BUILDING_U] }, { units: [CI_U] }, { wsState: 'active' }]) {
      expect(dur(o, GOLD)).toBeNull()
    }
  })
  test('a unitless completed workstream (a finished investigation) shows it from its cards alone', () => {
    expect(dur({ wsMode: 'investigate', define: 'done', report: true }, { wallSeconds: 42, activeSeconds: null })).toEqual({ text: '42s', title: 'Wall 42s' })
    expect(completionDuration({ text: 'Done', tone: 'ok', running: false }, { wallSeconds: 3900, activeSeconds: 61 })).toEqual({ text: '1h 5m', title: 'Wall 1h 5m · Active 1m 1s' })
  })
  test('summary rows read only valid completion keys; absent or invalid keys hide the duration', () => {
    const done = (o: Partial<WorkstreamSummary>) => summaryCollapsedHeader(wsum({ state: 'completed', units: [MERGED_SU], ...o })).view.duration
    expect(done({ completion_wall_seconds: 1290, completion_active_seconds: 1100 })).toEqual({ text: '21m 30s', title: 'Wall 21m 30s · Active 18m 20s' })
    expect(done({ completion_wall_seconds: 1290, completion_active_seconds: true } as never)).toEqual({ text: '21m 30s', title: 'Wall 21m 30s' })
    expect(done({})).toBeNull()
    for (const bad of [null, -1, Number.NaN, Number.POSITIVE_INFINITY, true, '1290']) expect(done({ completion_wall_seconds: bad, completion_active_seconds: 5 } as never)).toBeNull()
    expect(summaryCollapsedHeader(wsum({ units: [BUILDING_SU], completion_wall_seconds: 1290 })).view.duration).toBeNull()
    expect(summaryCollapsedHeader(wsum({ mode: 'investigate', read_only: true, state: 'completed', completion_wall_seconds: 42 })).view.duration).toEqual({ text: '42s', title: 'Wall 42s' })
  })
})
