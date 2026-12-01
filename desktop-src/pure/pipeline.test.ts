import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { UnitChecks, UnitFlow, UnitRetry } from '../types/domain'
import { CK_ICON, CK_SHIELD_MARK, CK_SR, CK_WORD, VF_ICON, VF_WORD, checkValues, flowAria, gateNodeView, pipelineChecks, retryPill, retryTitle } from './pipeline'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1104, numRuns: 100 } as const

const flow = (over: Partial<UnitFlow> = {}): UnitFlow => ({
  impl: 'done', diff: 'done', bb: 'done', gate: { label: 'Merge Gate', state: 'waiting' },
  fixLoop: { count: 0, max: null, state: 'hidden' }, checks: null, retry: null, ...over
})

const checks = (over: Partial<UnitChecks> = {}): UnitChecks => ({
  status: 'pass', fastPath: false, blocked: false, harness: { state: 'pass', n: null }, formal: { state: 'pass' },
  ci: { state: 'pass', n: null, policy: null }, lead: null, reason: null, decisionId: null, ...over
})

const retry = (n: number, max: number | null, from: UnitRetry['from'] = 'verify'): UnitRetry => ({ n, max, state: 'active', from })

describe('word tables', () => {
  test('are pinned exactly', () => {
    expect(VF_WORD).toEqual({ done: 'passed', running: 'running', queued: 'queued', pending: 'queued', held: 'held', fast: 'Covered by Harness', attention: 'rejected', needs_input: 'inconclusive' })
    expect(VF_ICON).toEqual({ done: 'check', queued: 'ring', pending: 'ring', held: 'dash', fast: 'bolt', attention: 'x', needs_input: 'ring' })
    expect(CK_WORD).toEqual({ pass: 'passed', fail: 'blocked', pending: 'waiting on CI', skipped: 'skipped' })
    expect(CK_ICON).toEqual({ pass: 'check', fast: 'bolt', fail: 'x', pending: 'ring', skipped: 'dash' })
    expect(CK_SR).toEqual({ pass: 'passed', fast: 'passed, fast-path', fail: 'failed', pending: 'waiting', skipped: 'skipped' })
    expect(CK_SHIELD_MARK).toEqual({ pass: 'M4.2 6.1 5.5 7.4 7.9 4.8', fail: 'M4.6 4.6l2.8 2.8M7.4 4.6 4.6 7.4', pending: 'M6 4.2V6.3l1.3.8', skipped: 'M4.4 6h3.2', fast: 'M6.4 3.6 4.6 6.3h1.6L5.6 8.4l1.8-2.7H5.8z' })
  })
})

describe('gateNodeView', () => {
  test('merged, ready and anything else', () => {
    expect(gateNodeView({ label: 'Publish', state: 'merged' })).toEqual({ label: 'Merged', icon: 'merge', sub: null })
    expect(gateNodeView({ label: 'Publish PR', state: 'ready' })).toEqual({ label: 'Publish PR', icon: 'publish', sub: 'ready' })
    expect(gateNodeView({ label: 'Merge Gate', state: 'waiting' })).toEqual({ label: 'Merge Gate', icon: 'ring', sub: 'waiting' })
    expect(gateNodeView({ label: '', state: '' })).toEqual({ label: '', icon: 'ring', sub: 'waiting' })
  })
})

describe('flowAria', () => {
  test('all build words and no checks / no retry', () => {
    const cases: [string, string][] = [['done', 'done'], ['running', 'running'], ['attention', 'blocked'], ['needs_input', 'waiting for your reply'], ['queued', 'queued'], ['pending', 'queued'], ['weird', 'weird']]
    for (const [impl, word] of cases) {
      expect(flowAria(flow({ impl }), null)).toBe(`Pipeline: Build ${word}; Code Check passed; Behavior Check passed; Merge Gate waiting`)
    }
  })
  test('VF words for code and behavior checks, unknown passes through', () => {
    expect(flowAria(flow({ diff: 'fast', bb: 'attention' }), null)).toBe('Pipeline: Build done; Code Check Covered by Harness; Behavior Check rejected; Merge Gate waiting')
    expect(flowAria(flow({ diff: 'needs_input', bb: 'held' }), null)).toBe('Pipeline: Build done; Code Check inconclusive; Behavior Check held; Merge Gate waiting')
    expect(flowAria(flow({ diff: 'pending', bb: 'zzz' }), null)).toBe('Pipeline: Build done; Code Check queued; Behavior Check zzz; Merge Gate waiting')
  })
  test('automated checks words', () => {
    const base = '; Code Check passed; Behavior Check passed; Merge Gate waiting'
    expect(flowAria(flow(), checks())).toBe(`Pipeline: Build done; Automated Checks passed${base}`)
    expect(flowAria(flow(), checks({ status: 'fail', fastPath: true }))).toBe(`Pipeline: Build done; Automated Checks passed, fast-path${base}`)
    expect(flowAria(flow(), checks({ status: 'fail' }))).toBe(`Pipeline: Build done; Automated Checks blocked${base}`)
    expect(flowAria(flow(), checks({ status: 'pending' }))).toBe(`Pipeline: Build done; Automated Checks waiting on CI${base}`)
    expect(flowAria(flow(), checks({ status: 'skipped' }))).toBe(`Pipeline: Build done; Automated Checks skipped${base}`)
    expect(flowAria(flow(), checks({ status: 'unknown' }))).toBe(`Pipeline: Build done${base}`)
  })
  test('gate variants and retry', () => {
    expect(flowAria(flow({ gate: { label: 'Publish', state: 'merged' } }), null)).toBe('Pipeline: Build done; Code Check passed; Behavior Check passed; Merged')
    expect(flowAria(flow({ gate: { label: 'Publish', state: 'ready' }, retry: retry(2, 3) }), null)).toBe('Pipeline: Build done; Code Check passed; Behavior Check passed; Publish ready; Retry 2 of 3')
    expect(flowAria(flow({ retry: retry(1, null) }), null)).toBe('Pipeline: Build done; Code Check passed; Behavior Check passed; Merge Gate waiting; Retry 1')
    expect(flowAria(flow({ retry: retry(1, 0) }), null)).toBe('Pipeline: Build done; Code Check passed; Behavior Check passed; Merge Gate waiting; Retry 1')
  })
  test('property: segments start with the fixed prefix and contain no empty parts', () => {
    const word = fc.constantFrom('done', 'running', 'held', 'fast', 'x')
    fc.assert(fc.property(word, word, word, fc.boolean(), (impl, diff, bb, withChecks) => {
      const parts = flowAria(flow({ impl, diff, bb }), withChecks ? checks() : null).split('; ')
      expect(parts.length).toBe(withChecks ? 5 : 4)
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
  const cv = (ci: [string, string | null], harness: [string, string | null]) =>
    checkValues(checks({ ci: { state: ci[0], n: ci[1], policy: null }, harness: { state: harness[0], n: harness[1] } }))
  test('CI word plus optional ratio', () => {
    expect(cv(['pass', null], ['pass', null])).toEqual({ ci: 'pass', harness: 'pass' })
    expect(cv(['pass', '3/3'], ['pass', null]).ci).toBe('pass 3/3')
    expect(cv(['fail', '1/4'], ['pass', null]).ci).toBe('fail 1/4')
    expect(cv(['pending', null], ['pass', null]).ci).toBe('waiting')
    expect(cv(['pending', ''], ['pass', null]).ci).toBe('waiting')
    expect(cv(['skipped', '2/2'], ['pass', null]).ci).toBe('skipped')
    // Unmapped CI state stringifies `undefined` (pinned current behaviour).
    expect(cv(['fast', null], ['pass', null]).ci).toBe('undefined')
  })
  test('harness ratio, fast reads pass, otherwise state', () => {
    expect(cv(['pass', null], ['pass', '5/7']).harness).toBe('5/7')
    expect(cv(['pass', null], ['fast', null]).harness).toBe('pass')
    expect(cv(['pass', null], ['fast', '2/2']).harness).toBe('2/2')
    expect(cv(['pass', null], ['fail', null]).harness).toBe('fail')
    expect(cv(['pass', null], ['pending', '']).harness).toBe('pending')
    expect(cv(['pass', null], ['skipped', '1/1']).harness).toBe('skipped')
  })
})

describe('retry labels', () => {
  test('title names the sender', () => {
    expect(retryTitle(retry(2, 3, 'checks'))).toBe('Retry 2 of 3 · sent back by Automated Checks')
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
