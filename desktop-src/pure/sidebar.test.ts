import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import {
  UNIT_STAGES, checksTone, defaultUnitStage, flowUrgentPhases, gateTone, hotAttention, isUnitStage, laneMarks, phase1Strip, retryChip,
  shouldShowPanelQuote, splitTone, stageOfPhase, stageTone, unitGitKind, unitGitTone, workstreamFilterCounts,
} from './sidebar'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1307, numRuns: 100 } as const

describe('stageTone', () => {
  test('maps every known node state and waits otherwise', () => {
    const cases: [unknown, ReturnType<typeof stageTone>][] = [
      ['done', 'ok'], ['merged', 'ok'], ['fast', 'ok'], ['attention', 'bad'], ['needs_input', 'warn'], ['ready', 'warn'], ['running', 'run'],
      ['pending', 'wait'], ['queued', 'wait'], ['held', 'wait'], ['', 'wait'], [null, 'wait'], [undefined, 'wait'], [3, 'wait'], ['toString', 'wait'], ['__proto__', 'wait'],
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
  test('is symmetric', () => {
    const st = fc.constantFrom('done', 'fast', 'attention', 'needs_input', 'running', 'pending', 'held', 'x')
    fc.assert(fc.property(st, st, (a, b) => splitTone(a, b) === splitTone(b, a)), FC)
  })
})

describe('checksTone / gateTone', () => {
  test('checks status and fast-path', () => {
    expect(checksTone('pass', false)).toBe('ok')
    expect(checksTone('fail', false)).toBe('bad')
    expect(checksTone('pending', false)).toBe('warn')
    expect(checksTone('skipped', false)).toBe('wait')
    expect(checksTone('fail', true)).toBe('ok')
    expect(checksTone('fail', 'true')).toBe('bad')
    expect(checksTone(null, undefined)).toBe('wait')
  })
  test('gate', () => {
    expect(gateTone({ state: 'merged' })).toBe('ok')
    expect(gateTone({ state: 'ready' })).toBe('warn')
    expect(gateTone({ state: 'pending' })).toBe('wait')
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
    expect(flowUrgentPhases({ impl: 'needs_input', diff: 'attention', bb: 'attention' })).toEqual(['implement', 'verify-diff', 'verify-blackbox'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'attention', bb: 'running' })).toEqual(['verify-diff'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'needs_input', bb: 'done' })).toEqual(['verify-diff'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'done', bb: 'attention' })).toEqual(['verify-blackbox'])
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
  test('decided lanes of one phase only', () => {
    expect(laneMarks([
      lane({}),
      lane({ vendor: 'google', bucket: 'reject' }),
      lane({ vendor: 'xai', bucket: 'inconclusive' }),
      lane({ vendor: 'anthropic', phase: 'verify-blackbox' }),
    ], 'verify-diff')).toEqual([
      { vendor: 'openai', mark: '✓', tone: 'ok' },
      { vendor: 'google', mark: '✕', tone: 'bad' },
      { vendor: 'xai', mark: '?', tone: 'warn' },
    ])
  })
  test('unfinished or unknown lanes read as running; vendor falls back to unknown', () => {
    expect(laneMarks([lane({ status: 'running' }), lane({ bucket: null }), lane({ bucket: 'hasOwnProperty' }), lane({ vendor: '' })], 'verify-diff')).toEqual([
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'unknown', mark: '✓', tone: 'ok' },
    ])
    expect(laneMarks(null, 'verify-diff')).toEqual([])
  })
})

describe('phase1Strip', () => {
  test('investigation shows only the report state', () => {
    expect(phase1Strip({ define: 'done', design: 'awaiting' }, { kind: 'investigate', reportExists: true })).toEqual({ items: [{ key: 'report', label: 'Report ready', tone: 'ok' }], attn: false })
    expect(phase1Strip({ define: 'running', design: null }, { kind: 'investigate', reportExists: false })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'run' }], attn: false })
    expect(phase1Strip(null, { kind: 'investigate', reportExists: 'yes' })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'wait' }], attn: false })
  })
  test('Define plus optional Design, amber while Design awaits', () => {
    expect(phase1Strip({ define: 'done', design: 'awaiting' }, { kind: 'feature' })).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design · needs approval', tone: 'warn' }], attn: true,
    })
    expect(phase1Strip({ define: 'attention', design: 'done' }, null)).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'bad' }, { key: 'design', label: 'Design', tone: 'ok' }], attn: false,
    })
    expect(phase1Strip({ define: 'queued', design: 'skipped' }, { kind: 'refactor' })).toEqual({ items: [{ key: 'define', label: 'Define', tone: 'wait' }], attn: false })
    expect(phase1Strip({ define: null, design: 'running' }, undefined)).toEqual({ items: [{ key: 'design', label: 'Design', tone: 'run' }], attn: false })
    expect(phase1Strip(undefined, undefined)).toEqual({ items: [], attn: false })
  })
})

describe('workstreamFilterCounts / hotAttention', () => {
  test('counts workstreams that are not completed', () => {
    expect(workstreamFilterCounts(['attention', 'active', 'completed', 'completed'])).toEqual({ all: 4, active: 2 })
    expect(workstreamFilterCounts(null)).toEqual({ all: 0, active: 0 })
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
