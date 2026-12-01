import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { UnitCheckTarget, UnitChecks } from '../types/domain'
import { CHECK_STATUSES, blockingCheckPillar, checkPillarRows, hasCiPreGate, headShaOf, isCheckStatus, isCiPreGate, layerAFailedTokens, resolveGateVerifyOnCi, resolveUnitPhase3a, statusOf } from './checks'
import { checkValues } from './pipeline'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1102, numRuns: 100 } as const

type G = Record<string, unknown>
const PR: UnitCheckTarget = { kind: 'pr', number: 7 }
const LOCAL: UnitCheckTarget = { kind: 'local', branch: 'feat/x' }
const gate = (extra: G = {}): G => ({ target_mode: 'pr', pr_number: 7, status: 'pass', harness_present: true, local_layer_a: 'pass', gate_loosening: false, ...extra })
const lgate = (extra: G = {}): G => gate({ target_mode: 'local', pr_number: undefined, branch: 'feat/x', ...extra })
const run = (extra: G = {}, unit: UnitCheckTarget = PR) => resolveUnitPhase3a(unit, [gate(extra)])
const ok = (r: UnitChecks | null): UnitChecks => {
  if (!r) throw new Error('expected a UnitChecks view')
  return r
}
const R = (extra: G = {}) => ok(run(extra))

const BASE = {
  status: 'pass',
  fastPath: false,
  blocked: false,
  harness: { state: 'pass', n: null },
  formal: { state: 'skipped' },
  ci: { state: 'pending', n: null, policy: null },
  lead: null,
  reason: null,
  decisionId: null,
  headSha: null
}

describe('status predicates', () => {
  test('CHECK_STATUSES / isCheckStatus', () => {
    expect([...CHECK_STATUSES]).toEqual(['pass', 'fail', 'pending', 'skipped'])
    for (const s of ['pass', 'fail', 'pending', 'skipped']) expect(isCheckStatus(s)).toBe(true)
    for (const s of ['', 'PASS', ' pass', 'fast', null, undefined, 1, {}, ['pass']]) expect(isCheckStatus(s)).toBe(false)
  })
  test('statusOf reads strings and object .status only', () => {
    expect(statusOf('x')).toBe('x')
    expect(statusOf('')).toBe('')
    expect(statusOf({ status: 'fail' })).toBe('fail')
    expect(statusOf(['a'])).toBeUndefined()
    expect(statusOf({})).toBeUndefined()
    for (const v of [null, undefined, 0, 1, true, false, Number.NaN]) expect(statusOf(v)).toBeUndefined()
  })
  test('isCiPreGate', () => {
    for (const s of ['auto', 'always', 'never']) expect(isCiPreGate(s)).toBe(true)
    for (const s of ['', 'Auto', 'off', null, undefined, 0, ['auto']]) expect(isCiPreGate(s)).toBe(false)
  })
  test('property: isCheckStatus agrees with set membership', () => {
    fc.assert(fc.property(fc.oneof(fc.constantFrom('pass', 'fail', 'pending', 'skipped'), fc.anything()), v => isCheckStatus(v) === (typeof v === 'string' && ['pass', 'fail', 'pending', 'skipped'].includes(v))), FC)
  })
})

describe('resolveUnitPhase3a matching', () => {
  test('clean pass PR receipt', () => {
    expect(run()).toEqual(BASE)
  })
  test('no unit / no gates / non-matching → null', () => {
    expect(resolveUnitPhase3a(null, [gate()])).toBeNull()
    expect(resolveUnitPhase3a(undefined, [gate()])).toBeNull()
    expect(resolveUnitPhase3a(PR, null)).toBeNull()
    expect(resolveUnitPhase3a(PR, 'x')).toBeNull()
    expect(resolveUnitPhase3a(PR, [null, 1, 'g', [gate()]])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'pr', number: 8 }, [gate()])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'pr', number: '7' }, [gate({ pr_number: '7' })])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'pr', number: 0 }, [gate({ pr_number: 0 })])).toBeNull()
    expect(resolveUnitPhase3a(PR, [gate({ target_mode: 'local' })])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'other', number: 7 }, [gate()])).toBeNull()
  })
  test('local branch matching', () => {
    expect(resolveUnitPhase3a(LOCAL, [lgate()])).toEqual({ ...BASE, lead: 'Local branch', reason: 'GitHub CI skipped' })
    expect(resolveUnitPhase3a(LOCAL, [lgate({ branch: 'feat/y' })])).toBeNull()
    expect(resolveUnitPhase3a(LOCAL, [lgate({ target_mode: 'pr' })])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'pr', branch: 'feat/x' }, [lgate()])).toBeNull()
    expect(resolveUnitPhase3a({ branch: 'feat/x' }, [lgate()])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'local' }, [lgate({ branch: undefined })])).toBeNull()
    expect(resolveUnitPhase3a({ kind: 'local', branch: 5 }, [lgate({ branch: 5 })])).toBeNull()
  })
  test('first matching gate wins; decision_id only when a string', () => {
    const r = resolveUnitPhase3a(PR, [gate({ pr_number: 9 }), gate({ status: 'fail', decision_id: 'd1' }), gate({ decision_id: 'd2' })])
    expect(r?.status).toBe('fail')
    expect(r?.decisionId).toBe('d1')
    expect(R({ decision_id: 5 }).decisionId).toBeNull()
  })
  test('repo scoping uses canonical slug', () => {
    const u = { ...PR, repo: ' Acme/API ' }
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: 'acme-api' })])).toEqual(BASE)
    expect(resolveUnitPhase3a(u, [gate({ repo: 'acme//api' })])).toEqual(BASE)
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: '--acme-api--' })])).toEqual(BASE)
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: '', repo: 'acme/api' })])).toEqual(BASE)
    expect(resolveUnitPhase3a(u, [gate()])).toBeNull()
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: 'acme-api2' })])).toBeNull()
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: 'acmeapi' })])).toBeNull()
    expect(resolveUnitPhase3a(u, [gate({ repo_slug: 'other-api', repo: 'acme/api' })])).toBeNull()
    // repo-less unit takes any receipt
    expect(resolveUnitPhase3a(PR, [gate({ repo_slug: 'zzz' })])).toEqual(BASE)
    // only the leading 64 chars count
    const long = 'a'.repeat(64)
    expect(resolveUnitPhase3a({ ...PR, repo: `${long}x` }, [gate({ repo_slug: `${long}y` })])).toEqual(BASE)
    expect(resolveUnitPhase3a({ ...PR, repo: '---' }, [gate({ repo_slug: 'q' })])).toEqual(BASE)
  })
})

describe('resolveUnitPhase3a status & pillars', () => {
  test('unknown statuses fail closed to pending', () => {
    expect(run({ status: 'weird', local_layer_a: 'odd' })).toEqual({
      ...BASE, status: 'pending', blocked: true, harness: { state: 'pending', n: null },
      lead: 'Waiting on GitHub CI', reason: '0 checks pending'
    })
  })
  test('harness counts from hook_results or counts', () => {
    expect(R({ hook_results: [{ ok: true }, { ok: 'true' }, null, [], { ok: true }] }).harness).toEqual({ state: 'pass', n: '2/5' })
    expect(R({ hook_results: [], counts: { harness_passed: 3, harness_total: 4 } }).harness).toEqual({ state: 'pass', n: null })
    expect(R({ counts: { harness_passed: 3, harness_total: 4 } }).harness).toEqual({ state: 'pass', n: '3/4' })
    expect(R({ counts: { harness_passed: 1, harness_total: 1 } }).harness).toEqual({ state: 'pass', n: '1/1' })
    expect(R({ counts: { harness_passed: 3, harness_total: -1 } }).harness).toEqual({ state: 'pass', n: null })
    expect(R({ counts: { harness_passed: 1.5, harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2' })
    expect(R({ counts: { harness_passed: '1', harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2' })
    expect(R({ counts: { harness_passed: 0, harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2' })
    expect(R({ counts: [3], hook_results: 'x' }).harness).toEqual({ state: 'pass', n: null })
    expect(R({ local_layer_a: { status: 'fail' } }).harness).toEqual({ state: 'fail', n: null })
  })
  test('fast path', () => {
    expect(run({ blackbox_mode: 'layer_a_deterministic', counts: { harness_passed: 2, harness_total: 2 } })).toEqual({
      ...BASE, fastPath: true, harness: { state: 'fast', n: '2/2' }, lead: 'Behavior Check covered by Harness', reason: null
    })
    expect(ok(resolveUnitPhase3a(LOCAL, [lgate({ blackbox_mode: 'layer_a_deterministic' })])).lead).toBe('Behavior Check covered by Harness')
    expect(R({ blackbox_mode: 'other' }).fastPath).toBe(false)
    const f = run({ blackbox_mode: 'layer_a_deterministic', status: 'fail' })
    expect(f?.fastPath).toBe(false)
    expect(f?.harness.state).toBe('pass')
    // fast path with harness pillar not pass keeps its state
    expect(R({ blackbox_mode: 'layer_a_deterministic', local_layer_a: 'pending' }).harness).toEqual({ state: 'pending', n: null })
  })
  test('no harness: overall skipped unless CI holds', () => {
    const sk = { ...BASE, status: 'skipped', harness: { state: 'skipped', n: null }, lead: 'No Harness in this repository', reason: 'AI checks run directly' }
    expect(run({ harness_present: false, ci_gate: { status: 'pass' }, counts: { harness_passed: 1, harness_total: 1 } })).toEqual({ ...sk, ci: { state: 'pass', n: null, policy: null } })
    expect(run({ harness_present: false, status: 'skipped', ci_gate: { status: 'skipped', checks_passed: 3 } })).toEqual({ ...sk, ci: { state: 'skipped', n: null, policy: null } })
    expect(run({ harness_present: false, ci_gate: { status: 'fail', checks_passed: 1, checks_failed: 1 } })).toEqual({
      ...sk, status: 'fail', blocked: true, ci: { state: 'fail', n: '1/2', policy: null }, lead: 'AI checks held', reason: 'GitHub CI failed (1/2 checks passed)'
    })
    expect(run({ harness_present: false })).toEqual({ ...sk, status: 'pending', blocked: true, lead: 'Waiting on GitHub CI', reason: '0 checks pending' })
    expect(R({ harness_present: false, status: 'fail', ci_gate: { status: 'pass' } }).status).toBe('fail')
    expect(R({ harness_present: false, status: 'bogus', ci_gate: { status: 'pass' } }).status).toBe('pending')
    expect(R({ harness_present: false, status: 'skipped', ci_gate: { status: 'fail' } }).status).toBe('fail')
    expect(R({ harness_present: false, status: 'skipped', ci_gate: { status: 'pending' } }).status).toBe('pending')
    expect(R({ harness_present: 0 }).status).toBe('pass')
  })
  test('ci pillar', () => {
    expect(R({ ci_gate: { status: 'pass', policy: 'always', checks_passed: 2, checks_failed: 1, checks_pending: 1 } }).ci).toEqual({ state: 'pass', n: '2/4', policy: 'always' })
    expect(R({ ci_gate: { status: 'pass', policy: 'bogus', checks_passed: 2 }, counts: { ci_passed: 5, ci_failed: 0, ci_pending: 1 } }).ci).toEqual({ state: 'pass', n: '5/6', policy: null })
    expect(R({ ci_gate: { status: 'pass', checks_failed: 3 } }).ci).toEqual({ state: 'pass', n: '0/3', policy: null })
    expect(R({ ci_gate: { status: 'pass', checks_pending: 1 } }).ci).toEqual({ state: 'pass', n: '0/1', policy: null })
    expect(R({ ci_gate: { status: 'skipped', checks_passed: 2 } }).ci).toEqual({ state: 'skipped', n: null, policy: null })
    expect(R({ ci_gate: ['pass'] }).ci).toEqual({ state: 'pending', n: null, policy: null })
    expect(R({ ci_gate: { status: 'pass' }, counts: { ci_passed: null } }).ci.n).toBeNull()
  })
  test('pending reason counts pending checks', () => {
    expect(R({ status: 'pending', ci_gate: { status: 'pending', checks_pending: 1 } }).reason).toBe('1 check pending')
    expect(R({ status: 'pending', ci_gate: { status: 'pending', checks_pending: 3 } }).reason).toBe('3 checks pending')
  })
  test('formal pillar', () => {
    expect(R({ formal_spec: 'pass' }).formal).toEqual({ state: 'pass' })
    expect(R({ formal_spec: { status: 'fail' } }).formal).toEqual({ state: 'fail' })
    expect(R({ formal_spec: 'nope' }).formal).toEqual({ state: 'skipped' })
  })
})

describe('resolveUnitPhase3a fail reasons', () => {
  const fail = (extra: G) => ok(run({ status: 'fail', ...extra }))
  test('loosening verdicts', () => {
    const r = fail({ gate_loosening: true, counts: { harness_passed: 1, harness_total: 2 } })
    expect(r).toEqual({ ...BASE, status: 'fail', blocked: true, harness: { state: 'fail', n: null }, lead: 'AI checks held', reason: 'Gate Loosening detected (1 finding)' })
    expect(fail({ gate_loosening: undefined }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: {} }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: 0 } }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: 'no' }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: true, findings: [1, 2] } }).reason).toBe('Gate Loosening detected (2 findings)')
    expect(fail({ gate_loosening: { loosened: true, findings: 'abc' } }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: true, findings: [1] }, counts: { gate_loosening_findings: 4 } }).reason).toBe('Gate Loosening detected (4 findings)')
    expect(fail({ gate_loosening: { loosened: false, findings: [1] } }).reason).toBe('Automated Checks failed')
    expect(fail({ gate_loosening: [] }).reason).toBe('Gate Loosening detected (1 finding)')
    // loosened makes harness fail even on a passing receipt status
    expect(R({ gate_loosening: true }).harness).toEqual({ state: 'fail', n: null })
  })
  test('harness / formal / CI fail texts in precedence order', () => {
    expect(fail({ local_layer_a: 'fail', counts: { harness_passed: 1, harness_total: 3 }, formal_spec: 'fail' }).reason).toBe('Harness failed (1/3 checks passed)')
    expect(fail({ local_layer_a: 'fail' }).reason).toBe('Harness failed')
    expect(fail({ formal_spec: 'fail', formal_in_sync: true, ci_gate: { status: 'fail' } }).reason).toBe('Formal Check failed')
    expect(fail({ formal_spec: { status: 'fail', in_sync: true } }).reason).toBe('Formal Check failed')
    expect(fail({ formal_spec: { status: 'fail', in_sync: 'yes' } }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ formal_spec: { status: 'fail', in_sync: true }, formal_in_sync: false }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ formal_spec: { status: 'fail', stale_count: 2, hook_count: 5 } }).reason).toBe('Formal Check out of sync (2 of 5 stale)')
    expect(fail({ formal_spec: { status: 'fail', stale_count: 2, hook_count: 5 }, counts: { formal_stale: 3, formal_hooks: 4 } }).reason).toBe('Formal Check out of sync (3 of 4 stale)')
    expect(fail({ formal_spec: 'fail', formal_in_sync: 'true' }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ ci_gate: { status: 'fail', checks_passed: 2, checks_failed: 1 } }).reason).toBe('GitHub CI failed (2/3 checks passed)')
    expect(fail({ ci_gate: { status: 'fail' } }).reason).toBe('GitHub CI failed')
    expect(fail({}).reason).toBe('Automated Checks failed')
  })
})

describe('non-hook Harness failures', () => {
  const ALL_OK = { ran: true, ok: false, harness_valid: true, doctor_ok: true, hooks_ok: true, cqs_ok: true, formal_specs_in_sync: true, scripts_ok: true, repo_clean: true }
  const raw = (over: G, present: unknown = true): G => ({ local_layer_a: { status: 'fail', ...ALL_OK, ...over }, harness_present: present })
  const N19 = { harness_passed: 19, harness_total: 19 }
  const fail = (extra: G) => ok(run({ status: 'fail', local_layer_a: 'fail', counts: N19, ...extra }))
  const trailRow = (evidence: G) => ({ id: 'd1', decision: 'deterministic_verify', ts: '2026-01-01T00:00:00Z', evidence })
  test('layerAFailedTokens: GET /cards tokens are canonicalized, ordered and deduped', () => {
    const t = (v: unknown, la: unknown = 'fail') => layerAFailedTokens({ local_layer_a: la, local_layer_a_failed: v })
    expect(t(['repo_clean', 'cqs', 'cqs', 'harness_valid'])).toEqual(['harness_valid', 'cqs', 'repo_clean'])
    expect(t(['other', 'not_run', 'scripts', 'formal_specs_in_sync', 'doctor'])).toEqual(['doctor', 'formal_specs_in_sync', 'scripts', 'not_run', 'other'])
    expect(t(['doctor_ok', 'holdout/x.md', 3, null, 'toString', '__proto__'])).toEqual(['other'])
    expect(t([['cqs']])).toEqual(['other'])
    expect(t([])).toEqual([])
    expect(t('cqs')).toEqual(['other'])
    expect(t({ 0: 'cqs' })).toEqual(['other'])
    expect(t(['cqs'], 'pass')).toEqual([])
    expect(t(['cqs'], { status: 'fail' })).toEqual(['cqs'])
    expect(t(null)).toEqual([])
    expect(t(undefined)).toEqual([])
    expect(layerAFailedTokens({ local_layer_a: 'fail' })).toEqual([])
    expect(layerAFailedTokens(Object.assign(Object.create({ local_layer_a_failed: ['cqs'] }), { local_layer_a: 'fail' }))).toEqual([])
  })
  test('layerAFailedTokens: raw /trail Layer A objects mirror the backend projection', () => {
    expect(layerAFailedTokens(raw({ cqs_ok: false }))).toEqual(['cqs'])
    expect(layerAFailedTokens(raw({ ran: false, cqs_ok: false }))).toEqual(['not_run'])
    expect(layerAFailedTokens(raw({ ran: 1 }))).toEqual(['not_run'])
    expect(layerAFailedTokens(raw({ repo_clean: 0, scripts_ok: null, harness_valid: 'true', doctor_ok: false, formal_specs_in_sync: [], cqs_ok: 1 }))).toEqual(['harness_valid', 'doctor', 'cqs', 'formal_specs_in_sync', 'scripts', 'repo_clean'])
    expect(layerAFailedTokens(raw({ doctor_ok: false, scripts_ok: false, failed_sub_checks: ['cqs'] }, false))).toEqual(['scripts', 'other'])
    expect(layerAFailedTokens(raw({ doctor_ok: false, repo_clean: false }, 'yes'))).toEqual(['repo_clean'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: ['doctor_ok', 'doctor', 'scripts', 'repo_clean'] }))).toEqual(['doctor', 'scripts', 'repo_clean'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: ['executable_holdouts_ok', 'x.py', 3, null, 'toString'] }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: [['doctor']] }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: 'holdout/s1.py' }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: null }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ failed_sub_checks: [] }))).toEqual([])
    expect(layerAFailedTokens(raw({ lint_ok: false }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ executable_holdouts_ok: false }))).toEqual(['other'])
    expect(layerAFailedTokens(raw({ lint_ok: true, note: false }))).toEqual([])
    expect(layerAFailedTokens(raw({ ok: false, hooks_ok: false }))).toEqual([])
    expect(layerAFailedTokens({ local_layer_a: { status: 'fail' }, harness_present: true })).toEqual([])
    expect(layerAFailedTokens({ local_layer_a: { ...ALL_OK, status: 'pass', cqs_ok: false }, harness_present: true })).toEqual([])
    expect(layerAFailedTokens({ local_layer_a: Object.assign(Object.create({ cqs_ok: false }), { status: 'fail' }), harness_present: true })).toEqual([])
  })
  test('all hooks passed: Failed with the non-hook cause, never N/N', () => {
    const r = fail({ local_layer_a_failed: ['cqs'] })
    expect(r).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'fail', n: null }, lead: 'AI checks held', reason: 'Code quality check failed' })
    expect(checkValues(r).harness).toBe('Failed')
    expect(checkPillarRows(r)[0]).toMatchObject({ value: 'Failed', tone: 'bad', detail: 'Code quality check failed', heldReason: 'Code quality check failed' })
    const phrases: [string, string][] = [['harness_valid', 'Harness manifest invalid'], ['doctor', 'Doctor failed'], ['cqs', 'Code quality check failed'], ['formal_specs_in_sync', 'Formal specs out of sync'], ['scripts', 'Verification scripts failed'], ['repo_clean', 'Working tree changed during checks'], ['not_run', 'Harness checks did not run'], ['other', 'Non-hook Harness check failed']]
    for (const [tok, phrase] of phrases) expect(fail({ local_layer_a_failed: [tok] }).reason).toBe(phrase)
    expect(fail({ local_layer_a_failed: ['repo_clean', 'doctor'] }).reason).toBe('Doctor failed, Working tree changed during checks')
    expect(fail({ local_layer_a_failed: ['cqs'], counts: { harness_passed: 0, harness_total: 0 } }).reason).toBe('Code quality check failed')
  })
  test('script counts only when some scripts failed (clamped, both wire forms)', () => {
    const s = (counts: G) => fail({ local_layer_a_failed: ['scripts'], counts: { ...N19, ...counts } }).reason
    expect(s({ scripts_passed: 1, scripts_run: 3 })).toBe('Verification scripts failed (1/3 passed)')
    expect(s({ scripts_passed: 0, scripts_run: 1 })).toBe('Verification scripts failed (0/1 passed)')
    expect(s({ scripts_passed: 2, scripts_run: 2 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: 5, scripts_run: 2 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: 1 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: -1, scripts_run: 2 })).toBe('Verification scripts failed (0/2 passed)')
    expect(s({ scripts_passed: 1, scripts_run: '3' })).toBe('Verification scripts failed')
    expect(fail({ local_layer_a_failed: ['cqs'], counts: { ...N19, scripts_passed: 1, scripts_run: 3 } }).reason).toBe('Code quality check failed')
    const ev = { ...gate(raw({ scripts_ok: false, scripts_run: 4, scripts_passed: 3 })), status: 'fail', hook_results: [{ ok: true }] }
    expect(ok(resolveUnitPhase3a(PR, null, [trailRow(ev)])).reason).toBe('Verification scripts failed (3/4 passed)')
    const both = raw({ scripts_ok: false, scripts_run: 4, scripts_passed: 3 }).local_layer_a
    expect(fail({ local_layer_a: both, counts: { ...N19, scripts_run: 2, scripts_passed: 1 } }).reason).toBe('Verification scripts failed (1/2 passed)')
  })
  test('older backends degrade to a non-contradictory phrase', () => {
    const r = fail({})
    expect(r.harness).toEqual({ state: 'fail', n: null })
    expect(r.reason).toBe('Harness check failed (all 19 hooks passed)')
    expect(checkPillarRows(r)[0]).toMatchObject({ value: 'Failed', detail: 'Harness check failed (all 19 hooks passed)' })
    expect(fail({ counts: { harness_passed: 0, harness_total: 0 } }).reason).toBe('Harness failed')
    expect(fail({ counts: { harness_passed: 5, harness_total: 3 } }).reason).toBe('Harness check failed (all 3 hooks passed)')
    expect(fail({ local_layer_a_failed: 'oops' }).reason).toBe('Non-hook Harness check failed')
  })
  test('real hook failures keep the ratio even with non-hook causes', () => {
    const r = fail({ counts: { harness_passed: 18, harness_total: 19 }, local_layer_a_failed: ['cqs'] })
    expect(r.harness).toEqual({ state: 'fail', n: '18/19' })
    expect(r.reason).toBe('Harness failed (18/19 checks passed)')
    expect(checkPillarRows(r)[0]).toMatchObject({ value: '18/19', detail: '18 of 19 hooks passed' })
  })
  test('raw /trail fallback reads the full Layer A object', () => {
    const ev = { ...gate(raw({ doctor_ok: false })), status: 'fail', hook_results: Array.from({ length: 3 }, () => ({ ok: true })) }
    const r = ok(resolveUnitPhase3a(PR, null, [trailRow(ev)]))
    expect([r.harness, r.reason, checkValues(r).harness]).toEqual([{ state: 'fail', n: null }, 'Doctor failed', 'Failed'])
  })
  test('without a Harness, failing non-hook checks name the cause after Formal / CI', () => {
    const nh = (extra: G) => ok(run({ status: 'fail', harness_present: false, local_layer_a: 'fail', local_layer_a_failed: ['scripts'], counts: { scripts_passed: 1, scripts_run: 2 }, ...extra }))
    expect(nh({})).toMatchObject({ harness: { state: 'skipped', n: null }, reason: 'Verification scripts failed (1/2 passed)' })
    expect(nh({ formal_spec: 'fail', formal_in_sync: true }).reason).toBe('Formal Check failed')
    expect(nh({ ci_gate: { status: 'fail' } }).reason).toBe('GitHub CI failed')
    expect(nh({ local_layer_a_failed: [] }).reason).toBe('Automated Checks failed')
  })
  test('direct callers with an all-passed ratio degrade safely', () => {
    const c = (n: string | null, reason: string | null = null) => checkPillarRows(C({ status: 'fail', blocked: true, harness: { state: 'fail', n }, reason }))[0]
    expect(c('19/19')).toMatchObject({ value: 'Failed', detail: 'Harness check failed (all 19 hooks passed)' })
    expect(c('19/19', 'Doctor failed')).toMatchObject({ value: 'Failed', detail: 'Doctor failed', heldReason: 'Doctor failed' })
    expect(c('0/0')).toMatchObject({ value: 'Failed', detail: 'Harness failed' })
    expect(c('x/y')).toMatchObject({ value: 'Failed', detail: 'Harness failed' })
    expect(c(null, 'Gate Loosening detected (1 finding)')?.detail).toBe('Gate Loosening detected (1 finding)')
    expect(c('2/3', 'whatever')).toMatchObject({ value: '2/3', detail: '2 of 3 hooks passed' })
  })
  test('property: a failing Harness never shows an all-passed ratio or N of N hooks passed', () => {
    const tok = fc.constantFrom<unknown>('harness_valid', 'doctor', 'cqs', 'formal_specs_in_sync', 'scripts', 'repo_clean', 'not_run', 'other', 'x', 3)
    const failed = fc.oneof(fc.array(tok, { maxLength: 4 }), fc.constant(undefined), fc.string())
    fc.assert(fc.property(fc.nat(30), fc.nat(30), failed, fc.nat(5), fc.nat(5), (a: number, b: number, f: unknown, sp: number, sr: number) => {
      const r = fail({ counts: { harness_passed: a, harness_total: b, scripts_passed: sp, scripts_run: sr }, local_layer_a_failed: f })
      const row = checkPillarRows(r)[0]
      const hooksFailed = b > 0 && a < b
      expect(r.harness).toEqual({ state: 'fail', n: hooksFailed ? `${a}/${b}` : null })
      expect(row?.value).toBe(hooksFailed ? `${a}/${b}` : 'Failed')
      expect(String(r.reason)).not.toMatch(/\((\d+)\/\1 checks passed\)|\b(\d+)\/\2 passed/)
      expect(String(row?.detail)).not.toMatch(/^(\d+) of \1 hooks passed$/)
    }), FC)
  })
})

describe('resolveUnitPhase3a trail fallback', () => {
  const row = (id: string, ts: string, ev: G, extra: G = {}): G => ({ id, ts, decision: 'deterministic_verify', evidence: ev, ...extra })
  test('newest active matching receipt wins; blackbox_mode ignored', () => {
    const rows = [
      row('old', '2026-01-01T00:00:00Z', gate({ status: 'fail' })),
      row('new', '2026-01-02T00:00:00.123456Z', gate({ blackbox_mode: 'layer_a_deterministic' })),
      row('mid', '2026-01-01T12:00:00Z', gate({ status: 'fail' })),
      row('sup', '2026-02-01T00:00:00Z', gate({ status: 'fail' }), { is_superseded: true }),
      row('dec', '2026-02-01T00:00:00Z', gate({ status: 'fail' }), { decision: 'other' }),
      row('noev', '2026-02-01T00:00:00Z', gate(), { evidence: null }),
      row('strev', '2026-02-01T00:00:00Z', gate(), { evidence: 'x' }),
      row('other', '2026-02-01T00:00:00Z', gate({ pr_number: 8, status: 'fail' })),
      null
    ]
    expect(resolveUnitPhase3a(PR, null, rows)).toEqual({ ...BASE, decisionId: 'new' })
    expect(ok(resolveUnitPhase3a(PR, [], [...rows].reverse())).decisionId).toBe('new')
    expect(resolveUnitPhase3a(PR, [], 'x')).toBeNull()
    expect(resolveUnitPhase3a(PR, [])).toBeNull()
  })
  test('gates take precedence over trail rows', () => {
    expect(ok(resolveUnitPhase3a(PR, [gate({ decision_id: 'g' })], [row('t', '2026-01-01T00:00:00Z', gate())])).decisionId).toBe('g')
  })
  test('invalid ts sorts as 0 and non-string id → null', () => {
    const rows = [row('bad', 'garbage', gate({ status: 'fail' })), row('good', '1970-01-01T00:00:01Z', gate())]
    expect(ok(resolveUnitPhase3a(PR, [], rows)).decisionId).toBe('good')
    expect(ok(resolveUnitPhase3a(PR, [], [...rows].reverse())).decisionId).toBe('good')
    expect(ok(resolveUnitPhase3a(PR, [], [{ ...row('x', '2026-01-01T00:00:00Z', gate()), id: 3 }])).decisionId).toBeNull()
  })
  test('trail repo matching uses row repo_slug then evidence repo', () => {
    const u = { ...PR, repo: 'acme/api' }
    expect(ok(resolveUnitPhase3a(u, [], [row('a', '2026-01-01T00:00:00Z', gate(), { repo_slug: 'acme-api' })])).decisionId).toBe('a')
    expect(ok(resolveUnitPhase3a(u, [], [row('b', '2026-01-01T00:00:00Z', gate({ repo: 'acme/api' }))])).decisionId).toBe('b')
    expect(resolveUnitPhase3a(u, [], [row('c', '2026-01-01T00:00:00Z', gate({ repo_slug: 'acme-api' }))])).toBeNull()
  })
})

describe('resolveUnitPhase3a Retry detection', () => {
  const ts = '2026-01-01T00:00:10Z'
  const at = Date.parse(ts) / 1000
  const withCards = (cards: unknown) => resolveUnitPhase3a({ ...PR, cards }, [gate({ ts })])
  test('a Build newer than the receipt hides it', () => {
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at + 1 }])).toBeNull()
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at }])).toEqual(BASE)
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at - 1 }])).toEqual(BASE)
    expect(withCards([{ id: 'a', phase: 'verify', created_at: at + 100 }])).toEqual(BASE)
    expect(withCards([null, 'x', { id: 'a', phase: 'implement', created_at: at - 5 }, { id: 'b', phase: 'implement', created_at: at + 5 }])).toBeNull()
    expect(withCards('nope')).toEqual(BASE)
    expect(resolveUnitPhase3a({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: 1e12 }] }, [gate({ ts: 'garbage' })])).toEqual(BASE)
    expect(resolveUnitPhase3a({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: 1e12 }] }, [gate()])).toEqual(BASE)
  })
})

describe('resolveUnitPhase3a properties', () => {
  test('property: never throws, blocked iff fail/pending, status is a check status', () => {
    const val = fc.oneof(fc.constantFrom('pass', 'fail', 'pending', 'skipped', 'x'), fc.constant(undefined), fc.boolean())
    const arb = fc.record({ status: val, local_layer_a: val, harness_present: val, gate_loosening: val, formal_spec: val, ci: val })
    fc.assert(fc.property(arb, g => {
      const r = run({ ...g, ci_gate: { status: g.ci } })
      expect(r).not.toBeNull()
      if (!r) return
      expect(isCheckStatus(r.status)).toBe(true)
      expect(r.blocked).toBe(r.status === 'fail' || r.status === 'pending')
      expect(r.fastPath).toBe(false)
    }), FC)
  })
})

describe('resolveGateVerifyOnCi', () => {
  test('own value wins', () => {
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: 'never', effective_gate_verify_on_ci: 'always' }, { gate_verify_on_ci: 'auto' })).toEqual({ value: 'never', inherited: false, effective: 'never' })
  })
  test('effective key present beats defaults, even if invalid', () => {
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: 'bad', effective_gate_verify_on_ci: 'always' }, { gate_verify_on_ci: 'auto' })).toEqual({ value: null, inherited: true, effective: 'always' })
    expect(resolveGateVerifyOnCi({ effective_gate_verify_on_ci: null }, { gate_verify_on_ci: 'auto' })).toEqual({ value: null, inherited: true, effective: null })
  })
  test('falls back to defaults', () => {
    expect(resolveGateVerifyOnCi({}, { gate_verify_on_ci: 'auto' })).toEqual({ value: null, inherited: true, effective: 'auto' })
    expect(resolveGateVerifyOnCi(null, { gate_verify_on_ci: 'always' })).toEqual({ value: null, inherited: true, effective: 'always' })
    expect(resolveGateVerifyOnCi(['x'], null)).toEqual({ value: null, inherited: true, effective: null })
    expect(resolveGateVerifyOnCi({}, { gate_verify_on_ci: 'x' })).toEqual({ value: null, inherited: true, effective: null })
  })
  test('property: inherited iff value null; value implies effective === value', () => {
    const v = fc.oneof(fc.constantFrom('auto', 'always', 'never', 'x'), fc.constant(undefined))
    fc.assert(fc.property(v, v, v, (a, b, c) => {
      const r = resolveGateVerifyOnCi({ gate_verify_on_ci: a, ...(b === undefined ? {} : { effective_gate_verify_on_ci: b }) }, { gate_verify_on_ci: c })
      expect(r.inherited).toBe(r.value === null)
      if (r.value) expect(r.effective).toBe(r.value)
    }), FC)
  })
})

describe('hasCiPreGate', () => {
  test('any of the keys on plain records', () => {
    expect(hasCiPreGate({ gate_verify_on_ci: undefined }, null)).toBe(true)
    expect(hasCiPreGate({ effective_gate_verify_on_ci: null }, null)).toBe(true)
    expect(hasCiPreGate({}, { gate_verify_on_ci: 'auto' })).toBe(true)
    expect(hasCiPreGate({}, { effective_gate_verify_on_ci: 'auto' })).toBe(false)
    expect(hasCiPreGate({ other: 1 }, {})).toBe(false)
    expect(hasCiPreGate(null, undefined)).toBe(false)
    expect(hasCiPreGate(Object.create({ gate_verify_on_ci: 'auto' }), null)).toBe(false)
    const arr = Object.assign([], { gate_verify_on_ci: 'auto' })
    expect(hasCiPreGate(arr, arr)).toBe(false)
  })
})

describe('head commit SHA', () => {
  test('headShaOf keeps 7-40 hex chars lower-cased, everything else fails closed', () => {
    expect(headShaOf('ABCDEF0')).toBe('abcdef0')
    expect(headShaOf('a'.repeat(40))).toBe('a'.repeat(40))
    for (const v of ['abcdef', 'a'.repeat(41), 'abcdefg', ' abcdef0', 'abcdef0\n', 'holdout/x.md', '', null, undefined, 1234567, ['abcdef0'], { sha: 'abcdef0' }]) expect(headShaOf(v)).toBeNull()
  })
  test('resolveUnitPhase3a carries the validated receipt head_sha (both wire forms)', () => {
    expect(R({ head_sha: 'DEADBEEF12' }).headSha).toBe('deadbeef12')
    expect(R({ head_sha: '../../etc/passwd' }).headSha).toBeNull()
    expect(R().headSha).toBeNull()
    const row = { id: 'd1', decision: 'deterministic_verify', ts: '2026-01-01T00:00:00Z', evidence: gate({ head_sha: '0123abc' }) }
    expect(ok(resolveUnitPhase3a(PR, null, [row])).headSha).toBe('0123abc')
  })
  test('property: any headSha that reaches the view is short lower-case hex', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.stringMatching(/^[0-9a-fA-F]{5,42}$/)), v => {
      const sha = R({ head_sha: v }).headSha
      expect(sha === null || /^[0-9a-f]{7,40}$/.test(sha)).toBe(true)
    }), FC)
  })
})

const C = (over: Partial<UnitChecks> = {}): UnitChecks => ({
  status: 'pass', fastPath: false, blocked: false, harness: { state: 'pass', n: '4/4' }, formal: { state: 'pass' },
  ci: { state: 'pass', n: '6/6', policy: null }, lead: null, reason: null, decisionId: null, headSha: null, ...over
})

describe('blockingCheckPillar', () => {
  test('unblocked checks hold nothing, even with a failing pillar', () => {
    expect(blockingCheckPillar(C())).toBeNull()
    expect(blockingCheckPillar(C({ harness: { state: 'fail', n: null } }))).toBeNull()
  })
  test('first failing pillar in Harness → Formal → CI order', () => {
    const fail = { state: 'fail', n: null }
    expect(blockingCheckPillar(C({ blocked: true, harness: fail, formal: { state: 'fail' }, ci: { ...fail, policy: null } }))).toBe('harness')
    expect(blockingCheckPillar(C({ blocked: true, formal: { state: 'fail' }, ci: { ...fail, policy: null } }))).toBe('formal')
    expect(blockingCheckPillar(C({ blocked: true, ci: { ...fail, policy: null } }))).toBe('ci')
    expect(blockingCheckPillar(C({ blocked: true, ci: { state: 'pending', n: null, policy: null }, formal: { state: 'fail' } }))).toBe('formal')
  })
  test('else the first pending pillar in CI → Harness → Formal order', () => {
    const pend = { state: 'pending', n: null }
    expect(blockingCheckPillar(C({ blocked: true, harness: pend, formal: { state: 'pending' }, ci: { ...pend, policy: null } }))).toBe('ci')
    expect(blockingCheckPillar(C({ blocked: true, harness: pend, formal: { state: 'pending' } }))).toBe('harness')
    expect(blockingCheckPillar(C({ blocked: true, formal: { state: 'pending' } }))).toBe('formal')
    expect(blockingCheckPillar(C({ blocked: true }))).toBeNull()
  })
  test('unknown, fast-path and skipped pillar states never block', () => {
    expect(blockingCheckPillar(C({ blocked: true, harness: { state: 'fast', n: null }, formal: { state: 'skipped' }, ci: { state: 'bogus', n: null, policy: null } }))).toBeNull()
  })
})

describe('checkPillarRows', () => {
  test('three Title Case rows with scrubbed summaries', () => {
    expect(checkPillarRows(C())).toEqual([
      { key: 'harness', label: 'Harness', state: 'pass', value: '4/4', tone: 'ok', detail: '4 of 4 hooks passed', heldLead: null, heldReason: null },
      { key: 'formal', label: 'Formal Check', state: 'pass', value: 'Passed', tone: 'ok', detail: 'Formal specs in sync with this commit', heldLead: null, heldReason: null },
      { key: 'ci', label: 'GitHub CI', state: 'pass', value: 'Passed 6/6', tone: 'ok', detail: '6 of 6 checks passed', heldLead: null, heldReason: null }
    ])
  })
  test('the blocking pillar carries the Held lead and reason', () => {
    const rows = checkPillarRows(C({ status: 'fail', blocked: true, formal: { state: 'fail' }, lead: 'AI checks held', reason: 'Formal Check out of sync (1 of 1 stale)' }))
    expect(rows.map(r => [r.key, r.heldLead, r.heldReason])).toEqual([['harness', null, null], ['formal', 'AI checks held', 'Formal Check out of sync (1 of 1 stale)'], ['ci', null, null]])
    expect(rows[1]).toMatchObject({ value: 'Failed', tone: 'bad', detail: 'Formal Check failed or out of sync' })
    const noLead = checkPillarRows(C({ status: 'fail', blocked: true, harness: { state: 'fail', n: null } }))
    expect([noLead[0]?.heldLead, noLead[0]?.heldReason]).toEqual(['AI checks held', null])
  })
  test('pending CI: counts, policy and the CI wait lead', () => {
    const rows = checkPillarRows(C({ status: 'pending', blocked: true, ci: { state: 'pending', n: '4/6', policy: 'always' }, lead: 'Waiting on GitHub CI', reason: '2 checks pending' }))
    expect(rows[2]).toEqual({ key: 'ci', label: 'GitHub CI', state: 'pending', value: 'Waiting 4/6', tone: 'run', detail: '4 of 6 checks passed · CI pre-gate always', heldLead: 'Waiting on GitHub CI', heldReason: '2 checks pending' })
  })
  test('fixed phrases for every pillar state, never raw input', () => {
    const row = (over: Partial<UnitChecks>, i: number) => checkPillarRows(C(over))[i]
    expect(row({ harness: { state: 'fast', n: '3/3' } }, 0)).toMatchObject({ value: '3/3', tone: 'ok', detail: 'Fast-path: Behavior Check covered by Harness' })
    expect(row({ harness: { state: 'pass', n: null } }, 0)?.detail).toBe('All required hooks passed')
    expect(row({ harness: { state: 'fail', n: '2/3' } }, 0)).toMatchObject({ value: '2/3', tone: 'bad', detail: '2 of 3 hooks passed' })
    expect(row({ harness: { state: 'fail', n: null } }, 0)?.detail).toBe('Harness failed')
    expect(row({ harness: { state: 'pending', n: null } }, 0)).toMatchObject({ value: 'Waiting', tone: 'run', detail: 'Waiting for the Harness' })
    expect(row({ harness: { state: 'skipped', n: null } }, 0)).toMatchObject({ value: 'Skipped', tone: 'wait', detail: 'No Harness in this repository' })
    expect(row({ harness: { state: 'odd', n: 'x' } }, 0)).toMatchObject({ tone: 'wait', detail: 'Status unknown' })
    expect(row({ harness: { state: 'toString', n: null } }, 0)).toMatchObject({ tone: 'wait', detail: 'Status unknown' })
    expect(row({ formal: { state: 'pending' } }, 1)?.detail).toBe('Waiting for the Formal Check')
    expect(row({ formal: { state: 'skipped' } }, 1)).toMatchObject({ value: 'Skipped', detail: 'No formal specs declared' })
    expect(row({ ci: { state: 'pass', n: null, policy: null } }, 2)?.detail).toBe('GitHub CI passed')
    expect(row({ ci: { state: 'fail', n: '1/4', policy: null } }, 2)).toMatchObject({ value: 'Failed 1/4', tone: 'bad', detail: '1 of 4 checks passed' })
    expect(row({ ci: { state: 'fail', n: null, policy: 'never' } }, 2)?.detail).toBe('GitHub CI failed · CI pre-gate never')
    expect(row({ ci: { state: 'pending', n: null, policy: null } }, 2)?.detail).toBe('Waiting on GitHub CI')
    expect(row({ ci: { state: 'skipped', n: '2/2', policy: null } }, 2)).toMatchObject({ value: 'Skipped', detail: 'GitHub CI skipped' })
  })
})
