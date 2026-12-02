import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { UnitChecks, UnitFlow, UnitRetry } from '../types/domain'
import { BUILD_WORD, CK_ICON, CK_SHIELD_MARK, CK_SR, CK_WORD, CHECK_GROUP_WORD, VF_ICON, VF_WORD, checkValues, checksWord, detailAnchor, wordOf, flowAria, gateNodeView, isFailingRatio, isStageRunning, parseRatio, pipelineChecks, retryPill, retryTitle, verifyWord } from './pipeline'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1104, numRuns: 100 } as const

const flow = (over: Partial<UnitFlow> = {}): UnitFlow => ({
  impl: 'done', diff: 'done', bb: 'done', gate: { label: 'Merge Gate', state: 'waiting' },
  fixLoop: { count: 0, max: null, state: 'hidden' }, checks: null, retry: null, ...over
})

const T0 = { startedAt: null, durationS: null }

const checks = (over: Partial<UnitChecks> = {}): UnitChecks => ({
  status: 'pass', live: false, ...T0, hooks: [], fastPath: false, blocked: false, harness: { state: 'pass', n: null, ...T0 }, formal: { state: 'pass', ...T0 },
  ci: { state: 'pass', n: null, policy: null, ...T0 }, lead: null, reason: null, decisionId: null, headSha: null, ...over
})

const retry = (n: number, max: number | null, from: UnitRetry['from'] = 'verify'): UnitRetry => ({ n, max, state: 'active', from })

describe('word tables', () => {
  test('are pinned exactly', () => {
    expect(VF_WORD).toEqual({ done: 'Passed', running: 'Running', queued: 'Queued', pending: 'Queued', held: 'Held', fast: 'Covered by Harness', attention: 'Rejected', needs_input: 'Inconclusive' })
    expect(BUILD_WORD).toEqual({ done: 'Done', running: 'Running', attention: 'Blocked', needs_input: 'Needs reply', queued: 'Queued', pending: 'Queued' })
    expect(CHECK_GROUP_WORD).toEqual({ pass: 'Passed', fast: 'Fast-path', fail: 'Failed', pending: 'Waiting', skipped: 'Skipped', queued: 'Queued', running: 'Running' })
    expect(VF_ICON).toEqual({ done: 'check', queued: 'ring', pending: 'ring', held: 'dash', fast: 'bolt', attention: 'x', needs_input: 'ring', running: 'ring' })
    expect(CK_WORD).toEqual({ pass: 'Passed', fail: 'Blocked', pending: 'Running', skipped: 'Skipped', queued: 'Queued', running: 'Running' })
    expect(CK_ICON).toEqual({ pass: 'check', fast: 'bolt', fail: 'x', pending: 'ring', skipped: 'dash', queued: 'ring', running: 'ring' })
    expect(CK_SR).toEqual({ pass: 'passed', fast: 'passed, fast-path', fail: 'failed', pending: 'waiting', skipped: 'skipped', queued: 'queued', running: 'running' })
    expect(CK_SHIELD_MARK).toEqual({ pass: 'M4.2 6.1 5.5 7.4 7.9 4.8', fail: 'M4.6 4.6l2.8 2.8M7.4 4.6 4.6 7.4', pending: 'M6 4.2V6.3l1.3.8', skipped: 'M4.4 6h3.2', fast: 'M6.4 3.6 4.6 6.3h1.6L5.6 8.4l1.8-2.7H5.8z' })
  })
})

describe('gateNodeView', () => {
  test('merged, ready, running and anything else', () => {
    expect(gateNodeView({ label: 'Publish', state: 'merged' })).toEqual({ label: 'Merged', icon: 'merge', sub: null })
    expect(gateNodeView({ label: 'Publish', state: 'ready' })).toEqual({ label: 'Publish', icon: 'publish', sub: 'Ready' })
    expect(gateNodeView({ label: 'Merge Gate', state: 'running' })).toEqual({ label: 'Merge Gate', icon: 'ring', sub: 'Running' })
    expect(gateNodeView({ label: 'Merge Gate', state: 'waiting' })).toEqual({ label: 'Merge Gate', icon: 'ring', sub: 'Waiting' })
    expect(gateNodeView({ label: 'Merge Gate', state: 'toString' })).toEqual({ label: 'Merge Gate', icon: 'ring', sub: 'Waiting' })
    expect(gateNodeView({ label: '', state: '' })).toEqual({ label: '', icon: 'ring', sub: 'Waiting' })
  })
})

describe('flowAria', () => {
  test('all build words and no checks / no retry', () => {
    const cases: [string, string][] = [['done', 'Done'], ['running', 'Running'], ['attention', 'Blocked'], ['needs_input', 'Needs reply'], ['queued', 'Queued'], ['pending', 'Queued'], ['weird', 'weird']]
    for (const [impl, word] of cases) {
      expect(flowAria(flow({ impl }), null)).toBe(`Pipeline: Build ${word}; Mechanical Verification Queued; Code Check Passed; Behavior Check Passed; Merge Gate Waiting`)
    }
  })
  test('VF words for code and behavior checks, unknown passes through', () => {
    expect(flowAria(flow({ diff: 'fast', bb: 'attention' }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Covered by Harness; Behavior Check Rejected; Merge Gate Waiting')
    expect(flowAria(flow({ diff: 'needs_input', bb: 'held' }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Inconclusive; Behavior Check Held; Merge Gate Waiting')
    expect(flowAria(flow({ diff: 'pending', bb: 'zzz' }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Queued; Behavior Check zzz; Merge Gate Waiting')
  })
  test('mechanical verification words', () => {
    const base = '; Code Check Passed; Behavior Check Passed; Merge Gate Waiting'
    expect(flowAria(flow(), checks())).toBe(`Pipeline: Build Done; Mechanical Verification Passed${base}`)
    expect(flowAria(flow(), checks({ status: 'fail', fastPath: true }))).toBe(`Pipeline: Build Done; Mechanical Verification Fast-path${base}`)
    expect(flowAria(flow(), checks({ status: 'fail' }))).toBe(`Pipeline: Build Done; Mechanical Verification Blocked${base}`)
    expect(flowAria(flow(), checks({ status: 'pending' }))).toBe(`Pipeline: Build Done; Mechanical Verification Running${base}`)
    expect(flowAria(flow(), checks({ status: 'skipped' }))).toBe(`Pipeline: Build Done; Mechanical Verification Skipped${base}`)
    expect(flowAria(flow(), checks({ status: 'unknown' }))).toBe(`Pipeline: Build Done; Mechanical Verification Queued${base}`)
    expect(flowAria(flow(), checks({ status: 'queued' }))).toBe(`Pipeline: Build Done; Mechanical Verification Queued${base}`)
    expect(flowAria(flow(), checks({ status: 'running', live: true }))).toBe(`Pipeline: Build Done; Mechanical Verification Running${base}`)
  })
  test('gate variants and retry', () => {
    expect(flowAria(flow({ gate: { label: 'Publish', state: 'merged' } }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Passed; Behavior Check Passed; Merged')
    expect(flowAria(flow({ gate: { label: 'Publish', state: 'ready' }, retry: retry(2, 3) }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Passed; Behavior Check Passed; Publish Ready; Retry 2 of 3')
    expect(flowAria(flow({ retry: retry(1, null) }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Passed; Behavior Check Passed; Merge Gate Waiting; Retry 1')
    expect(flowAria(flow({ retry: retry(1, 0) }), null)).toBe('Pipeline: Build Done; Mechanical Verification Queued; Code Check Passed; Behavior Check Passed; Merge Gate Waiting; Retry 1')
  })
  test('property: segments start with the fixed prefix and contain no empty parts', () => {
    const word = fc.constantFrom('done', 'running', 'held', 'fast', 'x')
    fc.assert(fc.property(word, word, word, fc.boolean(), (impl, diff, bb, withChecks) => {
      const parts = flowAria(flow({ impl, diff, bb }), withChecks ? checks() : null).split('; ')
      expect(parts.length).toBe(5)
      expect(parts[1]).toBe(withChecks ? 'Mechanical Verification Passed' : 'Mechanical Verification Queued')
      expect(parts[0]?.startsWith('Pipeline: Build ')).toBe(true)
      expect(parts.every(p => p.length > 0)).toBe(true)
    }), FC)
  })
})

describe('pipelineChecks', () => {
  test('receipt only when both checks and flow.checks are present', () => {
    const c = checks()
    expect(pipelineChecks(flow({ checks: 'pass' }), c)).toEqual({ ck: c, held: undefined })
    expect(pipelineChecks(flow({ checks: 'pass' }), c).ck).toBe(c)
    expect(pipelineChecks(flow({ checks: null }), c)).toEqual({ ck: null, held: undefined })
    expect(pipelineChecks(flow({ checks: '' }), c)).toEqual({ ck: null, held: undefined })
    expect(pipelineChecks(flow({ checks: 'pass' }), null)).toEqual({ ck: null, held: undefined })
    expect(pipelineChecks(flow({ checks: 'pass' }), undefined)).toEqual({ ck: null, held: undefined })
  })
  test('held only when blocked and either AI check is held', () => {
    const blocked = checks({ status: 'fail', blocked: true })
    expect(pipelineChecks(flow({ checks: 'fail', diff: 'held' }), blocked).held).toBe('fail')
    expect(pipelineChecks(flow({ checks: 'fail', bb: 'held' }), checks({ status: 'pending', blocked: true })).held).toBe('pending')
    expect(pipelineChecks(flow({ checks: 'fail' }), blocked).held).toBeUndefined()
    expect(pipelineChecks(flow({ checks: 'fail', diff: 'held', bb: 'held' }), checks({ status: 'fail' })).held).toBeUndefined()
    expect(pipelineChecks(flow({ checks: null, diff: 'held' }), blocked).held).toBeUndefined()
  })
  test('property: held implies blocked and a held AI check', () => {
    const st = fc.constantFrom('held', 'done', 'queued')
    fc.assert(fc.property(st, st, fc.boolean(), fc.boolean(), (diff, bb, blocked, has) => {
      const r = pipelineChecks(flow({ diff, bb, checks: has ? 'x' : null }), checks({ status: 'fail', blocked }))
      expect(r.held !== undefined).toBe(has && blocked && (diff === 'held' || bb === 'held'))
    }), FC)
  })
})

describe('checkValues', () => {
  const cv = (ci: [string, string | null], harness: [string, string | null], formal = 'pass') =>
    checkValues(checks({ ci: { state: ci[0], n: ci[1], policy: null, ...T0 }, harness: { state: harness[0], n: harness[1], ...T0 }, formal: { state: formal, ...T0 } }))
  test('CI Title Case word plus optional ratio', () => {
    expect(cv(['pass', null], ['pass', null])).toEqual({ ci: 'Passed', harness: 'Passed', formal: 'Passed' })
    expect(cv(['pass', '6/6'], ['pass', null]).ci).toBe('Passed 6/6')
    expect(cv(['fail', '1/4'], ['pass', null]).ci).toBe('Failed 1/4')
    expect(cv(['pending', '4/6'], ['pass', null]).ci).toBe('Waiting 4/6')
    expect(cv(['pending', null], ['pass', null]).ci).toBe('Waiting')
    expect(cv(['pending', ''], ['pass', null]).ci).toBe('Waiting')
    expect(cv(['skipped', '2/2'], ['pass', null]).ci).toBe('Skipped')
    expect(cv(['fast', null], ['pass', null]).ci).toBe('fast')
    expect(cv(['toString', '1/2'], ['pass', null]).ci).toBe('toString 1/2')
    expect(cv(['queued', null], ['pass', null]).ci).toBe('Queued')
    expect(cv(['running', '1/3'], ['pass', null]).ci).toBe('Running 1/3')
  })
  test('harness ratio, fast reads Passed, otherwise its Title Case state', () => {
    expect(cv(['pass', null], ['pass', '4/4']).harness).toBe('4/4')
    expect(cv(['pass', null], ['fast', null]).harness).toBe('Passed')
    expect(cv(['pass', null], ['fast', '2/2']).harness).toBe('2/2')
    expect(cv(['pass', null], ['fail', null]).harness).toBe('Failed')
    expect(cv(['pass', null], ['pending', '']).harness).toBe('Waiting')
    expect(cv(['pass', null], ['skipped', '1/1']).harness).toBe('Skipped')
    expect(cv(['pass', null], ['odd', null]).harness).toBe('odd')
    expect(cv(['pass', null], ['queued', '0/7']).harness).toBe('Queued')
    expect(cv(['pass', null], ['running', '3/7']).harness).toBe('3/7')
    expect(cv(['pass', null], ['running', null]).harness).toBe('Running')
  })
  test('a failing Harness shows its ratio only when hooks failed, never a red N/N', () => {
    expect(cv(['pass', null], ['fail', '2/3']).harness).toBe('2/3')
    expect(cv(['pass', null], ['fail', '0/1']).harness).toBe('0/1')
    for (const n of ['19/19', '0/0', '4/3', '', 'x/y', '1/2 ', ' 1/2', '1/2/3', '-1/2', '1.5/2']) expect(cv(['pass', null], ['fail', n]).harness).toBe('Failed')
  })
  test('formal reads its Title Case state', () => {
    const cases: [string, string][] = [['pass', 'Passed'], ['fail', 'Failed'], ['pending', 'Waiting'], ['skipped', 'Skipped'], ['queued', 'Queued'], ['running', 'Running'], ['odd', 'odd'], ['toString', 'toString']]
    for (const [s, w] of cases) expect(cv(['pass', null], ['pass', null], s).formal).toBe(w)
  })
})

describe('parseRatio / isFailingRatio', () => {
  test('only a whole `passed/total` string parses', () => {
    expect(parseRatio('2/3')).toEqual([2, 3])
    expect(parseRatio('19/19')).toEqual([19, 19])
    expect(parseRatio('007/10')).toEqual([7, 10])
    for (const v of ['', '2/', '/3', '2/3x', 'x2/3', ' 2/3', '2/3\n', '-2/3', '2.0/3', '2 / 3', null, undefined, 23, ['2/3'], { n: '2/3' }]) expect(parseRatio(v)).toBeNull()
  })
  test('failing only when fewer passed than total', () => {
    expect(isFailingRatio('2/3')).toBe(true)
    expect(isFailingRatio('0/1')).toBe(true)
    for (const v of ['3/3', '0/0', '4/3', 'Failed', null, 7]) expect(isFailingRatio(v)).toBe(false)
  })
  test('property: isFailingRatio agrees with integer comparison', () => {
    fc.assert(fc.property(fc.nat(50), fc.nat(50), (a, b) => isFailingRatio(`${a}/${b}`) === a < b), FC)
  })
})

describe('checksWord', () => {
  test('Title Case pill words, fast-path first, unknown is null', () => {
    expect(checksWord(null)).toBeNull()
    expect(checksWord(undefined)).toBeNull()
    expect(checksWord(checks({ status: 'fail', fastPath: true }))).toBe('Fast-path')
    expect([checksWord(checks({ status: 'pass' })), checksWord(checks({ status: 'fail' })), checksWord(checks({ status: 'pending' })), checksWord(checks({ status: 'skipped' }))]).toEqual(['Passed', 'Blocked', 'Running', 'Skipped'])
    expect([checksWord(checks({ status: 'queued' })), checksWord(checks({ status: 'running' }))]).toEqual(['Queued', 'Running'])
    expect(checksWord(checks({ status: 'odd' }))).toBeNull()
    expect(checksWord(checks({ status: 'toString' }))).toBeNull()
  })
  test('wordOf reads own keys only', () => {
    expect(wordOf(VF_WORD, 'done')).toBe('Passed')
    for (const k of ['toString', 'constructor', '', null, 1]) expect(wordOf(VF_WORD, k)).toBeUndefined()
    expect(flowAria(flow({ impl: 'toString', diff: 'constructor' }), null)).toBe('Pipeline: Build toString; Mechanical Verification Queued; Code Check constructor; Behavior Check Passed; Merge Gate Waiting')
  })
})

describe('verifyWord', () => {
  const LANES = ['done', 'fast', 'running', 'queued', 'pending', 'held', 'attention', 'needs_input']
  const lane = fc.oneof(fc.constantFrom(...LANES), fc.string(), fc.constant(null), fc.constant(undefined), fc.integer(), fc.constantFrom('toString', '__proto__', 'Done', ' done'))
  const VOCAB = ['Queued', 'Running', 'Passed', 'Rejected', 'Inconclusive', 'Held']

  test('the more urgent lane wins in a fixed priority', () => {
    expect(verifyWord('attention', 'needs_input')).toBe('Rejected')
    expect(verifyWord('done', 'attention')).toBe('Rejected')
    expect(verifyWord('needs_input', 'running')).toBe('Inconclusive')
    expect(verifyWord('fast', 'needs_input')).toBe('Inconclusive')
    expect(verifyWord('running', 'held')).toBe('Running')
    expect(verifyWord('done', 'running')).toBe('Running')
    expect(verifyWord('held', 'done')).toBe('Held')
    expect(verifyWord('pending', 'held')).toBe('Held')
  })

  test('Passed only when both lanes passed or were covered by Harness', () => {
    expect(verifyWord('done', 'done')).toBe('Passed')
    expect(verifyWord('fast', 'done')).toBe('Passed')
    expect(verifyWord('done', 'fast')).toBe('Passed')
    expect(verifyWord('fast', 'fast')).toBe('Passed')
    expect(verifyWord('done', 'pending')).toBe('Queued')
    expect(verifyWord('fast', 'queued')).toBe('Queued')
    expect(verifyWord('queued', 'pending')).toBe('Queued')
    expect(verifyWord('done', null)).toBe('Queued')
    expect(verifyWord(undefined, 'done')).toBe('Queued')
    expect(verifyWord('toString', 'done')).toBe('Queued')
    expect(verifyWord('Done', 'done')).toBe('Queued')
  })

  test('property: symmetric, closed vocabulary and fail-closed Passed', () => {
    fc.assert(fc.property(lane, lane, (a, b) => {
      const w = verifyWord(a, b)
      const pass = (s: unknown) => s === 'done' || s === 'fast'
      return w === verifyWord(b, a) && VOCAB.includes(w) && (w === 'Passed') === (pass(a) && pass(b))
    }), FC)
  })

  test('property: a rejected lane always reads Rejected; a running lane reads Running unless one lane needs a human', () => {
    fc.assert(fc.property(lane, (other) => {
      const r = verifyWord('running', other)
      const urgent = other === 'attention' || other === 'needs_input'
      return verifyWord('attention', other) === 'Rejected' && (urgent ? r !== 'Running' : r === 'Running')
    }), FC)
  })
})

describe('isStageRunning', () => {
  test('the unified Verify card runs while either lane runs', () => {
    expect(isStageRunning('verify', flow({ diff: 'running' }), null)).toBe(true)
    expect(isStageRunning('verify', flow({ bb: 'running' }), null)).toBe(true)
    expect(isStageRunning('verify', flow({ diff: 'queued', bb: 'held' }), null)).toBe(false)
    expect(isStageRunning('verify', flow({ impl: 'running', gate: { label: 'Merge Gate', state: 'running' } }), null)).toBe(false)
    expect(isStageRunning('toString', flow({ impl: 'running' }), null)).toBe(false)
    expect(isStageRunning('split', flow({ diff: 'running' }), null)).toBe(false)
  })

  test('each stage reads its own running signal', () => {
    expect(isStageRunning('build', flow({ impl: 'running' }), null)).toBe(true)
    expect(isStageRunning('build', flow({ impl: 'done' }), null)).toBe(false)
    expect(isStageRunning('code', flow({ diff: 'running' }), null)).toBe(true)
    expect(isStageRunning('code', flow({ bb: 'running' }), null)).toBe(false)
    expect(isStageRunning('behavior', flow({ bb: 'running' }), null)).toBe(true)
    expect(isStageRunning('behavior', flow({ diff: 'running' }), null)).toBe(false)
    expect(isStageRunning('gate', flow({ gate: { label: 'Merge Gate', state: 'running' } }), null)).toBe(true)
    expect(isStageRunning('gate', flow(), null)).toBe(false)
    expect(isStageRunning('history', flow({ impl: 'running', gate: { label: 'Merge Gate', state: 'running' } }), null)).toBe(false)
  })
  test('checks run only while running / pending and not fast-path', () => {
    expect(isStageRunning('checks', flow(), checks({ status: 'pending' }))).toBe(true)
    expect(isStageRunning('checks', flow(), checks({ status: 'running', live: true }))).toBe(true)
    expect(isStageRunning('checks', flow(), checks({ status: 'running', fastPath: true }))).toBe(false)
    expect(isStageRunning('checks', flow(), checks({ status: 'queued' }))).toBe(false)
    expect(isStageRunning('checks', flow(), checks({ status: 'pass' }))).toBe(false)
    expect(isStageRunning('checks', flow(), checks({ status: 'pending', fastPath: true }))).toBe(false)
    expect(isStageRunning('checks', flow(), checks({ status: 'fail' }))).toBe(false)
    expect(isStageRunning('checks', flow(), null)).toBe(false)
    expect(isStageRunning('checks', flow(), undefined)).toBe(false)
  })
})

describe('detailAnchor', () => {
  test('each stage anchors directly beneath itself', () => {
    const cases: [string, boolean, string | null][] = [['build', true, 'build'], ['history', false, 'build'], ['checks', true, 'checks'], ['checks', false, 'gate'], ['code', true, 'split'], ['behavior', false, 'split'], ['gate', true, 'gate'], ['', true, null], ['toString', true, null]]
    for (const [sel, has, want] of cases) expect(detailAnchor(sel, has)).toBe(want as ReturnType<typeof detailAnchor>)
    expect(detailAnchor(null, true)).toBeNull()
    expect(detailAnchor(7, true)).toBeNull()
  })
})

describe('retry labels', () => {
  test('title names the sender', () => {
    expect(retryTitle(retry(2, 3, 'checks'))).toBe('Retry 2 of 3 · sent back by Mechanical Verification')
    expect(retryTitle(retry(1, null, 'verify'))).toBe('Retry 1 · sent back by Code Check or Behavior Check')
  })
  test('pill is compact', () => {
    expect(retryPill(retry(2, 3))).toBe('Retry 2/3')
    expect(retryPill(retry(1, null))).toBe('Retry 1')
    expect(retryPill(retry(4, 0))).toBe('Retry 4')
  })
  test('property: pill and title agree on n and max', () => {
    fc.assert(fc.property(fc.integer({ min: 1, max: 9 }), fc.option(fc.integer({ min: 1, max: 9 })), (n, max) => {
      const suffix = max ? `/${max}` : ''
      expect(retryPill(retry(n, max))).toBe(`Retry ${n}${suffix}`)
      expect(retryTitle(retry(n, max)).startsWith(`Retry ${n}${max ? ` of ${max}` : ''} · `)).toBe(true)
    }), FC)
  })
})
