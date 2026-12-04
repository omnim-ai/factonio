import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { UnitCheckTarget, UnitChecks } from '../types/domain'
import { CHECK_STATUSES, QUEUED_CHECKS, blockingCheckGroup, checkGroupRows, ciOnlyHold, displayUnitChecks, hasCiPreGate, headShaOf, isCheckStatus, isCiPreGate, isMechanicalOnlyMode, isMechanicalVerifyDecision, localChecksView, mechanicalCheckFailedTokens, resolveGateVerifyOnCi, resolveUnitMechanicalVerification, statusOf } from './checks'
import { checkTimer } from './checkTimers'
import { checkValues } from './pipeline'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1102, numRuns: 100 } as const

// A check group without live/final timings (legacy receipts).
const H = (state: string, n: string | null) => ({ state, n, startedAt: null, durationS: null })

const T0 = { startedAt: null, durationS: null }

type G = Record<string, unknown>
const PR: UnitCheckTarget = { kind: 'pr', number: 7 }
const LOCAL: UnitCheckTarget = { kind: 'local', branch: 'feat/x' }
const gate = (extra: G = {}): G => ({ target_mode: 'pr', pr_number: 7, status: 'pass', harness_present: true, mechanical_checks: 'pass', gate_loosening: false, ...extra })
const lgate = (extra: G = {}): G => gate({ target_mode: 'local', pr_number: undefined, branch: 'feat/x', ...extra })
const run = (extra: G = {}, unit: UnitCheckTarget = PR) => resolveUnitMechanicalVerification(unit, [gate(extra)])
const ok = (r: UnitChecks | null): UnitChecks => {
  if (!r) throw new Error('expected a UnitChecks view')
  return r
}
const R = (extra: G = {}) => ok(run(extra))

const BASE = {
  status: 'pass',
  live: false,
  ...T0,
  hooks: [],
  fastPath: false,
  blocked: false,
  localFailed: false,
  harness: { state: 'pass', n: null, ...T0 },
  formal: { state: 'skipped', ...T0 },
  ci: { state: 'pending', n: null, policy: null, ...T0 },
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

describe('resolveUnitMechanicalVerification matching', () => {
  test('clean pass PR receipt', () => {
    expect(run()).toEqual(BASE)
  })
  test('no unit / no gates / non-matching → null', () => {
    expect(resolveUnitMechanicalVerification(null, [gate()])).toBeNull()
    expect(resolveUnitMechanicalVerification(undefined, [gate()])).toBeNull()
    expect(resolveUnitMechanicalVerification(PR, null)).toBeNull()
    expect(resolveUnitMechanicalVerification(PR, 'x')).toBeNull()
    expect(resolveUnitMechanicalVerification(PR, [null, 1, 'g', [gate()]])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'pr', number: 8 }, [gate()])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'pr', number: '7' }, [gate({ pr_number: '7' })])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'pr', number: 0 }, [gate({ pr_number: 0 })])).toBeNull()
    expect(resolveUnitMechanicalVerification(PR, [gate({ target_mode: 'local' })])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'other', number: 7 }, [gate()])).toBeNull()
  })
  test('local branch matching', () => {
    expect(resolveUnitMechanicalVerification(LOCAL, [lgate()])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification(LOCAL, [lgate({ branch: 'feat/y' })])).toBeNull()
    expect(resolveUnitMechanicalVerification(LOCAL, [lgate({ target_mode: 'pr' })])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'pr', branch: 'feat/x' }, [lgate()])).toBeNull()
    expect(resolveUnitMechanicalVerification({ branch: 'feat/x' }, [lgate()])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'local' }, [lgate({ branch: undefined })])).toBeNull()
    expect(resolveUnitMechanicalVerification({ kind: 'local', branch: 5 }, [lgate({ branch: 5 })])).toBeNull()
  })
  test('first matching gate wins; decision_id only when a string', () => {
    const r = resolveUnitMechanicalVerification(PR, [gate({ pr_number: 9 }), gate({ status: 'fail', decision_id: 'd1' }), gate({ decision_id: 'd2' })])
    expect(r?.status).toBe('fail')
    expect(r?.decisionId).toBe('d1')
    expect(R({ decision_id: 5 }).decisionId).toBeNull()
  })
  test('repo scoping uses canonical slug', () => {
    const u = { ...PR, repo: ' Acme/API ' }
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: 'acme-api' })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification(u, [gate({ repo: 'acme//api' })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: '--acme-api--' })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: '', repo: 'acme/api' })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification(u, [gate()])).toBeNull()
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: 'acme-api2' })])).toBeNull()
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: 'acmeapi' })])).toBeNull()
    expect(resolveUnitMechanicalVerification(u, [gate({ repo_slug: 'other-api', repo: 'acme/api' })])).toBeNull()
    // repo-less unit takes any receipt
    expect(resolveUnitMechanicalVerification(PR, [gate({ repo_slug: 'zzz' })])).toEqual(BASE)
    // only the leading 64 chars count
    const long = 'a'.repeat(64)
    expect(resolveUnitMechanicalVerification({ ...PR, repo: `${long}x` }, [gate({ repo_slug: `${long}y` })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification({ ...PR, repo: '---' }, [gate({ repo_slug: 'q' })])).toEqual(BASE)
  })
})

describe('resolveUnitMechanicalVerification status & check groups', () => {
  test('unknown statuses fail closed to pending', () => {
    expect(run({ status: 'weird', mechanical_checks: 'odd' })).toEqual({
      ...BASE, status: 'pending', blocked: true, harness: { state: 'pending', n: null, ...T0 },
      lead: 'Waiting on CI', reason: '0 checks pending'
    })
  })
  test('harness counts from hook_results or counts', () => {
    expect(R({ hook_results: [{ ok: true }, { ok: 'true' }, null, [], { ok: true }] }).harness).toEqual({ state: 'pass', n: '2/5', ...T0 })
    expect(R({ hook_results: [], counts: { harness_passed: 3, harness_total: 4 } }).harness).toEqual({ state: 'pass', n: null, ...T0 })
    expect(R({ counts: { harness_passed: 3, harness_total: 4 } }).harness).toEqual({ state: 'pass', n: '3/4', ...T0 })
    expect(R({ counts: { harness_passed: 1, harness_total: 1 } }).harness).toEqual({ state: 'pass', n: '1/1', ...T0 })
    expect(R({ counts: { harness_passed: 3, harness_total: -1 } }).harness).toEqual({ state: 'pass', n: null, ...T0 })
    expect(R({ counts: { harness_passed: 1.5, harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2', ...T0 })
    expect(R({ counts: { harness_passed: '1', harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2', ...T0 })
    expect(R({ counts: { harness_passed: 0, harness_total: 2 } }).harness).toEqual({ state: 'pass', n: '0/2', ...T0 })
    expect(R({ counts: [3], hook_results: 'x' }).harness).toEqual({ state: 'pass', n: null, ...T0 })
    expect(R({ mechanical_checks: { status: 'fail' } }).harness).toEqual({ state: 'fail', n: null, ...T0 })
  })
  test('fast path', () => {
    expect(run({ blackbox_mode: 'mechanical_only', counts: { harness_passed: 2, harness_total: 2 } })).toEqual({
      ...BASE, fastPath: true, harness: { state: 'fast', n: '2/2', ...T0 }, lead: 'Behavior Check covered by Harness', reason: null
    })
    expect(ok(resolveUnitMechanicalVerification(LOCAL, [lgate({ blackbox_mode: 'mechanical_only' })])).lead).toBe('Behavior Check covered by Harness')
    expect(R({ blackbox_mode: 'other' }).fastPath).toBe(false)
    const f = run({ blackbox_mode: 'mechanical_only', status: 'fail' })
    expect(f?.fastPath).toBe(false)
    expect(f?.harness.state).toBe('pass')
    // fast path with harness check group not pass keeps its state
    expect(R({ blackbox_mode: 'mechanical_only', mechanical_checks: 'pending' }).harness).toEqual({ state: 'pending', n: null, ...T0 })
  })
  test('a passing receipt with a null / invalid / missing Harness status fails closed: no N/N, no fast-path', () => {
    const fast = { blackbox_mode: 'mechanical_only', counts: { harness_passed: 3, harness_total: 3 }, ci_gate: { status: 'pass' }, formal_spec: 'pass' }
    for (const mechanical_checks of [null, undefined, 'bogus', 'PASS', 7, { status: null }, ['pass'], 'pending']) {
      const r = R({ ...fast, mechanical_checks, local_layer_a: 'pass' })
      expect([r.status, r.blocked, r.fastPath, r.harness, r.lead]).toEqual(['pending', true, false, { state: 'pending', n: null, ...T0 }, 'Waiting for the Harness'])
      expect(checkValues(r).harness).toBe('Waiting')
      expect(blockingCheckGroup(r)).toBe('harness')
      expect(checkGroupRows(r)[0]).toMatchObject({ state: 'pending', value: 'Waiting', tone: 'run', detail: 'Waiting for the Harness', heldLead: 'Waiting for the Harness' })
    }
    // a failing Harness status under a passing overall verdict reads fail
    const f = R({ ...fast, mechanical_checks: 'fail' })
    expect([f.status, f.fastPath, f.harness.state, f.lead]).toEqual(['fail', false, 'fail', 'AI checks held'])
    // CI still pending keeps the CI lead
    expect(R({ ...fast, mechanical_checks: null, ci_gate: { status: 'pending', checks_pending: 2 } }).lead).toBe('Waiting on CI')
    // valid canonical and historical passing receipts keep the fast-path
    expect(R({ ...fast, mechanical_checks: { status: 'pass' } }).harness).toEqual({ state: 'fast', n: '3/3', ...T0 })
    const { mechanical_checks: _drop, ...historical } = gate({ ...fast, local_layer_a: 'pass', blackbox_mode: 'layer_a_deterministic' })
    expect(ok(resolveUnitMechanicalVerification(PR, [historical])).fastPath).toBe(true)
    // a skipped Harness never covers Behavior Check
    expect(R({ ...fast, mechanical_checks: 'skipped' }).fastPath).toBe(false)
  })
  test('no harness: overall skipped unless CI holds', () => {
    const sk = { ...BASE, status: 'skipped', harness: { state: 'skipped', n: null, ...T0 }, lead: 'No Harness in this repository', reason: 'AI checks run directly' }
    expect(run({ harness_present: false, ci_gate: { status: 'pass' }, counts: { harness_passed: 1, harness_total: 1 } })).toEqual({ ...sk, ci: { state: 'pass', n: null, policy: null, ...T0 } })
    expect(run({ harness_present: false, status: 'skipped', ci_gate: { status: 'skipped', checks_passed: 3 } })).toEqual({ ...sk, ci: { state: 'skipped', n: null, policy: null, ...T0 } })
    expect(run({ harness_present: false, ci_gate: { status: 'fail', checks_passed: 1, checks_failed: 1 } })).toEqual({
      ...sk, status: 'fail', blocked: true, ci: { state: 'fail', n: '1/2', policy: null, ...T0 }, lead: 'AI checks held', reason: 'CI failed (1/2 checks passed)'
    })
    expect(run({ harness_present: false })).toEqual({ ...sk, status: 'pending', blocked: true, lead: 'Waiting on CI', reason: '0 checks pending' })
    expect(R({ harness_present: false, status: 'fail', ci_gate: { status: 'pass' } }).status).toBe('fail')
    expect(R({ harness_present: false, status: 'bogus', ci_gate: { status: 'pass' } }).status).toBe('pending')
    expect(R({ harness_present: false, status: 'skipped', ci_gate: { status: 'fail' } }).status).toBe('fail')
    expect(R({ harness_present: false, status: 'skipped', ci_gate: { status: 'pending' } }).status).toBe('pending')
    expect(R({ harness_present: 0 }).status).toBe('pass')
  })
  test('ci check group', () => {
    expect(R({ ci_gate: { status: 'pass', policy: 'always', checks_passed: 2, checks_failed: 1, checks_pending: 1 } }).ci).toEqual({ state: 'pass', n: '2/4', policy: 'always', ...T0 })
    expect(R({ ci_gate: { status: 'pass', policy: 'bogus', checks_passed: 2 }, counts: { ci_passed: 5, ci_failed: 0, ci_pending: 1 } }).ci).toEqual({ state: 'pass', n: '5/6', policy: null, ...T0 })
    expect(R({ ci_gate: { status: 'pass', checks_failed: 3 } }).ci).toEqual({ state: 'pass', n: '0/3', policy: null, ...T0 })
    expect(R({ ci_gate: { status: 'pass', checks_pending: 1 } }).ci).toEqual({ state: 'pass', n: '0/1', policy: null, ...T0 })
    expect(R({ ci_gate: { status: 'skipped', checks_passed: 2 } }).ci).toEqual({ state: 'skipped', n: null, policy: null, ...T0 })
    expect(R({ ci_gate: ['pass'] }).ci).toEqual({ state: 'pending', n: null, policy: null, ...T0 })
    expect(R({ ci_gate: { status: 'pass' }, counts: { ci_passed: null } }).ci.n).toBeNull()
  })
  test('pending reason counts pending checks', () => {
    expect(R({ status: 'pending', ci_gate: { status: 'pending', checks_pending: 1 } }).reason).toBe('1 check pending')
    expect(R({ status: 'pending', ci_gate: { status: 'pending', checks_pending: 3 } }).reason).toBe('3 checks pending')
  })
  test('formal check group', () => {
    expect(R({ formal_spec: 'pass' }).formal).toEqual({ state: 'pass', ...T0 })
    expect(R({ formal_spec: { status: 'fail' } }).formal).toEqual({ state: 'fail', ...T0 })
    expect(R({ formal_spec: 'nope' }).formal).toEqual({ state: 'skipped', ...T0 })
  })
})

describe('resolveUnitMechanicalVerification fail reasons', () => {
  const fail = (extra: G) => ok(run({ status: 'fail', ...extra }))
  test('loosening verdicts', () => {
    const r = fail({ gate_loosening: true, counts: { harness_passed: 1, harness_total: 2 } })
    expect(r).toEqual({ ...BASE, status: 'fail', blocked: true, localFailed: true, harness: { state: 'fail', n: null, ...T0 }, lead: 'AI checks held', reason: 'Gate Loosening detected (1 finding)' })
    expect(fail({ gate_loosening: undefined }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: {} }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: 0 } }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: 'no' }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: true, findings: [1, 2] } }).reason).toBe('Gate Loosening detected (2 findings)')
    expect(fail({ gate_loosening: { loosened: true, findings: 'abc' } }).reason).toBe('Gate Loosening detected (1 finding)')
    expect(fail({ gate_loosening: { loosened: true, findings: [1] }, counts: { gate_loosening_findings: 4 } }).reason).toBe('Gate Loosening detected (4 findings)')
    expect(fail({ gate_loosening: { loosened: false, findings: [1] } }).reason).toBe('Mechanical Verification failed')
    expect(fail({ gate_loosening: [] }).reason).toBe('Gate Loosening detected (1 finding)')
    // loosened makes harness fail even on a passing receipt status
    expect(R({ gate_loosening: true }).harness).toEqual({ state: 'fail', n: null, ...T0 })
  })
  test('harness / formal / CI fail texts in precedence order', () => {
    expect(fail({ mechanical_checks: 'fail', counts: { harness_passed: 1, harness_total: 3 }, formal_spec: 'fail' }).reason).toBe('Harness failed (1/3 checks passed)')
    expect(fail({ mechanical_checks: 'fail' }).reason).toBe('Harness failed')
    expect(fail({ formal_spec: 'fail', formal_in_sync: true, ci_gate: { status: 'fail' } }).reason).toBe('Formal Check failed')
    expect(fail({ formal_spec: { status: 'fail', in_sync: true } }).reason).toBe('Formal Check failed')
    expect(fail({ formal_spec: { status: 'fail', in_sync: 'yes' } }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ formal_spec: { status: 'fail', in_sync: true }, formal_in_sync: false }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ formal_spec: { status: 'fail', stale_count: 2, hook_count: 5 } }).reason).toBe('Formal Check out of sync (2 of 5 stale)')
    expect(fail({ formal_spec: { status: 'fail', stale_count: 2, hook_count: 5 }, counts: { formal_stale: 3, formal_hooks: 4 } }).reason).toBe('Formal Check out of sync (3 of 4 stale)')
    expect(fail({ formal_spec: 'fail', formal_in_sync: 'true' }).reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(fail({ ci_gate: { status: 'fail', checks_passed: 2, checks_failed: 1 } }).reason).toBe('CI failed (2/3 checks passed)')
    expect(fail({ ci_gate: { status: 'fail' } }).reason).toBe('CI failed')
    expect(fail({}).reason).toBe('Mechanical Verification failed')
  })
})

describe('non-hook Harness failures', () => {
  const ALL_OK = { ran: true, ok: false, harness_valid: true, doctor_ok: true, hooks_ok: true, read_only_probes_ok: true, formal_specs_in_sync: true, scripts_ok: true, repo_clean: true }
  const raw = (over: G, present: unknown = true): G => ({ mechanical_checks: { status: 'fail', ...ALL_OK, ...over }, harness_present: present })
  const N19 = { harness_passed: 19, harness_total: 19 }
  const fail = (extra: G) => ok(run({ status: 'fail', mechanical_checks: 'fail', counts: N19, ...extra }))
  const trailRow = (evidence: G) => ({ id: 'd1', decision: 'mechanical_verify', ts: '2026-01-01T00:00:00Z', evidence })
  test('mechanicalCheckFailedTokens: GET /cards tokens are canonicalized, ordered and deduped', () => {
    const t = (v: unknown, la: unknown = 'fail') => mechanicalCheckFailedTokens({ mechanical_checks: la, mechanical_checks_failed: v })
    expect(t(['repo_clean', 'read_only_probes', 'read_only_probes', 'harness_valid'])).toEqual(['harness_valid', 'read_only_probes', 'repo_clean'])
    expect(t(['other', 'not_run', 'scripts', 'formal_specs_in_sync', 'doctor'])).toEqual(['doctor', 'formal_specs_in_sync', 'scripts', 'not_run', 'other'])
    expect(t(['doctor_ok', 'holdout/x.md', 3, null, 'toString', '__proto__'])).toEqual(['other'])
    expect(t([['read_only_probes']])).toEqual(['other'])
    expect(t([])).toEqual([])
    expect(t('read_only_probes')).toEqual(['other'])
    expect(t({ 0: 'read_only_probes' })).toEqual(['other'])
    expect(t(['read_only_probes'], 'pass')).toEqual([])
    expect(t(['read_only_probes'], { status: 'fail' })).toEqual(['read_only_probes'])
    expect(t(null)).toEqual([])
    expect(t(undefined)).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'fail' })).toEqual([])
    expect(mechanicalCheckFailedTokens(Object.assign(Object.create({ mechanical_checks_failed: ['read_only_probes'] }), { mechanical_checks: 'fail' }))).toEqual([])
  })
  test('mechanicalCheckFailedTokens: raw /trail Mechanical Checks objects mirror the backend projection', () => {
    expect(mechanicalCheckFailedTokens(raw({ read_only_probes_ok: false }))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(raw({ ran: false, read_only_probes_ok: false }))).toEqual(['not_run'])
    expect(mechanicalCheckFailedTokens(raw({ ran: 1 }))).toEqual(['not_run'])
    expect(mechanicalCheckFailedTokens(raw({ repo_clean: 0, scripts_ok: null, harness_valid: 'true', doctor_ok: false, formal_specs_in_sync: [], read_only_probes_ok: 1 }))).toEqual(['harness_valid', 'doctor', 'read_only_probes', 'formal_specs_in_sync', 'scripts', 'repo_clean'])
    expect(mechanicalCheckFailedTokens(raw({ doctor_ok: false, scripts_ok: false, failed_sub_checks: ['read_only_probes'] }, false))).toEqual(['scripts', 'other'])
    expect(mechanicalCheckFailedTokens(raw({ doctor_ok: false, repo_clean: false }, 'yes'))).toEqual(['repo_clean'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: ['doctor_ok', 'doctor', 'scripts', 'repo_clean'] }))).toEqual(['doctor', 'scripts', 'repo_clean'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: ['executable_holdouts_ok', 'x.py', 3, null, 'toString'] }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: [['doctor']] }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: 'holdout/s1.py' }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: null }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ failed_sub_checks: [] }))).toEqual([])
    expect(mechanicalCheckFailedTokens(raw({ lint_ok: false }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ executable_holdouts_ok: false }))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ lint_ok: true, note: false }))).toEqual([])
    expect(mechanicalCheckFailedTokens(raw({ ok: false, hooks_ok: false }))).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: { status: 'fail' }, harness_present: true })).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: { ...ALL_OK, status: 'pass', read_only_probes_ok: false }, harness_present: true })).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: Object.assign(Object.create({ read_only_probes_ok: false }), { status: 'fail' }), harness_present: true })).toEqual([])
  })
  test('historical trail.db `cqs` / `cqs_ok` read as read-only probes, never leaking the raw name', () => {
    const { read_only_probes_ok: _, ...legacy } = ALL_OK
    const old = (over: G, present: unknown = true): G => ({ mechanical_checks: { status: 'fail', ...legacy, ...over }, harness_present: present })
    for (const v of [false, null, 0, 1, 'true']) expect(mechanicalCheckFailedTokens(old({ cqs_ok: v }))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(old({ cqs_ok: true, doctor_ok: false }))).toEqual(['doctor'])
    expect(mechanicalCheckFailedTokens(old({ cqs_ok: false }, false))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(raw({ cqs_ok: false }))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(old({ failed_sub_checks: ['cqs', 'cqs_ok'] }))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(old({ failed_sub_checks: ['cqs', 'cqs_ok'] }, false))).toEqual(['other'])
    const t = (key: string) => mechanicalCheckFailedTokens({ mechanical_checks: 'fail', [key]: ['cqs', 'doctor'] })
    expect([t('mechanical_checks_failed'), t('local_layer_a_failed')]).toEqual([['doctor', 'read_only_probes'], ['doctor', 'read_only_probes']])
    expect(fail({ mechanical_checks_failed: ['cqs'] }).reason).toBe('Read-only probe failed')
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'fail', mechanical_checks_failed: ['cqs_ok', 'toString'] })).toEqual(['other'])
  })
  test('failed_sub_checks fail closed beside contradictory passing flags (raw /trail rows)', () => {
    const { read_only_probes_ok: _, ...legacy } = ALL_OK
    const pass = (extra: unknown, present: unknown = true, probe: G = { read_only_probes_ok: true }, key = 'mechanical_checks'): G =>
      ({ [key]: { ...legacy, ...probe, status: 'pass', ok: true, failed_sub_checks: extra }, harness_present: present })
    expect(mechanicalCheckFailedTokens(pass(['cqs']))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(pass(['read_only_probes']))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(pass(['cqs'], true, { cqs_ok: true }, 'local_layer_a'))).toEqual(['read_only_probes'])
    expect(mechanicalCheckFailedTokens(pass(['cqs'], false))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(pass(null))).toEqual(['other'])
    expect(mechanicalCheckFailedTokens(pass([]))).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: Object.assign(Object.create({ failed_sub_checks: ['cqs'] }), { status: 'pass' }), harness_present: true })).toEqual([])
    const { mechanical_checks: _m, ...bare } = gate()
    const resolve = (ev: G) => ok(resolveUnitMechanicalVerification(PR, null, [trailRow({ ...bare, ...ev, status: 'pass', ok: true })]))
    expect(resolve(pass(['cqs'], true, { cqs_ok: true }, 'local_layer_a'))).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'fail' }, reason: 'Read-only probe failed' })
    expect(resolve(pass(['cqs'], false))).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'skipped' }, reason: 'Non-hook Harness check failed' })
    expect(resolve(pass([]))).toMatchObject({ status: 'pass', blocked: false, harness: { state: 'pass' } })
  })
  test('historical cqs_ok other than exactly true fails closed beside contradictory passing flags (raw /trail rows)', () => {
    const { read_only_probes_ok: _, ...legacy } = ALL_OK
    const pass = (probe: G, present: unknown = true, key = 'mechanical_checks'): G =>
      ({ [key]: { ...legacy, status: 'pass', ok: true, failed_sub_checks: [], ...probe }, harness_present: present })
    const { mechanical_checks: _m, ...bare } = gate()
    const resolve = (ev: G) => ok(resolveUnitMechanicalVerification(PR, null, [trailRow({ ...bare, ...ev, status: 'pass', ok: true })]))
    const probes: G[] = [...[false, null, 0, 1, 'true'].map(v => ({ cqs_ok: v })), { cqs_ok: false, read_only_probes_ok: true }]
    for (const key of ['mechanical_checks', 'local_layer_a']) {
      for (const probe of probes) {
        expect(mechanicalCheckFailedTokens(pass(probe, true, key))).toEqual(['read_only_probes'])
        expect(mechanicalCheckFailedTokens(pass(probe, false, key))).toEqual(['other'])
        expect(resolve(pass(probe, true, key))).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'fail' }, reason: 'Read-only probe failed' })
        expect(resolve(pass(probe, false, key))).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'skipped' }, reason: 'Non-hook Harness check failed' })
      }
      expect(mechanicalCheckFailedTokens(pass({ cqs_ok: true }, true, key))).toEqual([])
      expect(resolve(pass({ cqs_ok: true }, true, key))).toMatchObject({ status: 'pass', blocked: false, harness: { state: 'pass' } })
    }
  })
  test('all hooks passed: Failed with the non-hook cause, never N/N', () => {
    const r = fail({ mechanical_checks_failed: ['read_only_probes'] })
    expect(r).toMatchObject({ status: 'fail', blocked: true, harness: { state: 'fail', n: null }, lead: 'AI checks held', reason: 'Read-only probe failed' })
    expect(checkValues(r).harness).toBe('Failed')
    expect(checkGroupRows(r)[0]).toMatchObject({ value: 'Failed', tone: 'bad', detail: 'Read-only probe failed', heldReason: 'Read-only probe failed' })
    const phrases: [string, string][] = [['harness_valid', 'Harness manifest invalid'], ['doctor', 'Doctor failed'], ['read_only_probes', 'Read-only probe failed'], ['formal_specs_in_sync', 'Formal specs out of sync'], ['scripts', 'Verification scripts failed'], ['repo_clean', 'Working tree changed during checks'], ['not_run', 'Harness checks did not run'], ['other', 'Non-hook Harness check failed']]
    for (const [tok, phrase] of phrases) expect(fail({ mechanical_checks_failed: [tok] }).reason).toBe(phrase)
    expect(fail({ mechanical_checks_failed: ['repo_clean', 'doctor'] }).reason).toBe('Doctor failed, Working tree changed during checks')
    expect(fail({ mechanical_checks_failed: ['read_only_probes'], counts: { harness_passed: 0, harness_total: 0 } }).reason).toBe('Read-only probe failed')
  })
  test('script counts only when some scripts failed (clamped, both wire forms)', () => {
    const s = (counts: G) => fail({ mechanical_checks_failed: ['scripts'], counts: { ...N19, ...counts } }).reason
    expect(s({ scripts_passed: 1, scripts_run: 3 })).toBe('Verification scripts failed (1/3 passed)')
    expect(s({ scripts_passed: 0, scripts_run: 1 })).toBe('Verification scripts failed (0/1 passed)')
    expect(s({ scripts_passed: 2, scripts_run: 2 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: 5, scripts_run: 2 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: 1 })).toBe('Verification scripts failed')
    expect(s({ scripts_passed: -1, scripts_run: 2 })).toBe('Verification scripts failed (0/2 passed)')
    expect(s({ scripts_passed: 1, scripts_run: '3' })).toBe('Verification scripts failed')
    expect(fail({ mechanical_checks_failed: ['read_only_probes'], counts: { ...N19, scripts_passed: 1, scripts_run: 3 } }).reason).toBe('Read-only probe failed')
    const ev = { ...gate(raw({ scripts_ok: false, scripts_run: 4, scripts_passed: 3 })), status: 'fail', hook_results: [{ ok: true }] }
    expect(ok(resolveUnitMechanicalVerification(PR, null, [trailRow(ev)])).reason).toBe('Verification scripts failed (3/4 passed)')
    const both = raw({ scripts_ok: false, scripts_run: 4, scripts_passed: 3 }).mechanical_checks
    expect(fail({ mechanical_checks: both, counts: { ...N19, scripts_run: 2, scripts_passed: 1 } }).reason).toBe('Verification scripts failed (1/2 passed)')
  })
  test('older backends degrade to a non-contradictory phrase', () => {
    const r = fail({})
    expect(r.harness).toEqual(H('fail', null))
    expect(r.reason).toBe('Harness check failed (all 19 hooks passed)')
    expect(checkGroupRows(r)[0]).toMatchObject({ value: 'Failed', detail: 'Harness check failed (all 19 hooks passed)' })
    expect(fail({ counts: { harness_passed: 0, harness_total: 0 } }).reason).toBe('Harness failed')
    expect(fail({ counts: { harness_passed: 5, harness_total: 3 } }).reason).toBe('Harness check failed (all 3 hooks passed)')
    expect(fail({ mechanical_checks_failed: 'oops' }).reason).toBe('Non-hook Harness check failed')
  })
  test('real hook failures keep the ratio even with non-hook causes', () => {
    const r = fail({ counts: { harness_passed: 18, harness_total: 19 }, mechanical_checks_failed: ['read_only_probes'] })
    expect(r.harness).toEqual(H('fail', '18/19'))
    expect(r.reason).toBe('Harness failed (18/19 checks passed)')
    expect(checkGroupRows(r)[0]).toMatchObject({ value: '18/19', detail: '18 of 19 hooks passed' })
  })
  test('raw /trail fallback reads the full Mechanical Checks object', () => {
    const ev = { ...gate(raw({ doctor_ok: false })), status: 'fail', hook_results: Array.from({ length: 3 }, () => ({ ok: true })) }
    const r = ok(resolveUnitMechanicalVerification(PR, null, [trailRow(ev)]))
    expect([r.harness, r.reason, checkValues(r).harness]).toEqual([H('fail', null), 'Doctor failed', 'Failed'])
  })
  test('without a Harness, failing non-hook checks name the cause after Formal, before CI', () => {
    const nh = (extra: G) => ok(run({ status: 'fail', harness_present: false, mechanical_checks: 'fail', mechanical_checks_failed: ['scripts'], counts: { scripts_passed: 1, scripts_run: 2 }, ...extra }))
    expect(nh({})).toMatchObject({ harness: { state: 'skipped', n: null }, reason: 'Verification scripts failed (1/2 passed)' })
    expect(nh({ formal_spec: 'fail', formal_in_sync: true }).reason).toBe('Formal Check failed')
    expect(nh({ ci_gate: { status: 'fail' } }).reason).toBe('Verification scripts failed (1/2 passed)')
    expect(nh({ mechanical_checks_failed: [], ci_gate: { status: 'fail' } }).reason).toBe('CI failed')
    expect(nh({ mechanical_checks_failed: [] }).reason).toBe('Mechanical Verification failed')
  })
  test('direct callers with an all-passed ratio degrade safely', () => {
    const c = (n: string | null, reason: string | null = null) => checkGroupRows(C({ status: 'fail', blocked: true, harness: H('fail', n), reason }))[0]
    expect(c('19/19')).toMatchObject({ value: 'Failed', detail: 'Harness check failed (all 19 hooks passed)' })
    expect(c('19/19', 'Doctor failed')).toMatchObject({ value: 'Failed', detail: 'Doctor failed', heldReason: 'Doctor failed' })
    expect(c('0/0')).toMatchObject({ value: 'Failed', detail: 'Harness failed' })
    expect(c('x/y')).toMatchObject({ value: 'Failed', detail: 'Harness failed' })
    expect(c(null, 'Gate Loosening detected (1 finding)')?.detail).toBe('Gate Loosening detected (1 finding)')
    expect(c('2/3', 'whatever')).toMatchObject({ value: '2/3', detail: '2 of 3 hooks passed' })
  })
  test('property: a failing Harness never shows an all-passed ratio or N of N hooks passed', () => {
    const tok = fc.constantFrom<unknown>('harness_valid', 'doctor', 'read_only_probes', 'formal_specs_in_sync', 'scripts', 'repo_clean', 'not_run', 'other', 'x', 3)
    const failed = fc.oneof(fc.array(tok, { maxLength: 4 }), fc.constant(undefined), fc.string())
    fc.assert(fc.property(fc.nat(30), fc.nat(30), failed, fc.nat(5), fc.nat(5), (a: number, b: number, f: unknown, sp: number, sr: number) => {
      const r = fail({ counts: { harness_passed: a, harness_total: b, scripts_passed: sp, scripts_run: sr }, mechanical_checks_failed: f })
      const row = checkGroupRows(r)[0]
      const hooksFailed = b > 0 && a < b
      expect(r.harness).toEqual(H('fail', hooksFailed ? `${a}/${b}` : null))
      expect(row?.value).toBe(hooksFailed ? `${a}/${b}` : 'Failed')
      expect(String(r.reason)).not.toMatch(/\((\d+)\/\1 checks passed\)|\b(\d+)\/\2 passed/)
      expect(String(row?.detail)).not.toMatch(/^(\d+) of \1 hooks passed$/)
    }), FC)
  })
})

describe('resolveUnitMechanicalVerification trail fallback', () => {
  const row = (id: string, ts: string, ev: G, extra: G = {}): G => ({ id, ts, decision: 'mechanical_verify', evidence: ev, ...extra })
  test('newest active matching receipt wins; blackbox_mode ignored', () => {
    const rows = [
      row('old', '2026-01-01T00:00:00Z', gate({ status: 'fail' })),
      row('new', '2026-01-02T00:00:00.123456Z', gate({ blackbox_mode: 'mechanical_only' })),
      row('mid', '2026-01-01T12:00:00Z', gate({ status: 'fail' })),
      row('sup', '2026-02-01T00:00:00Z', gate({ status: 'fail' }), { is_superseded: true }),
      row('dec', '2026-02-01T00:00:00Z', gate({ status: 'fail' }), { decision: 'other' }),
      row('noev', '2026-02-01T00:00:00Z', gate(), { evidence: null }),
      row('strev', '2026-02-01T00:00:00Z', gate(), { evidence: 'x' }),
      row('other', '2026-02-01T00:00:00Z', gate({ pr_number: 8, status: 'fail' })),
      null
    ]
    expect(resolveUnitMechanicalVerification(PR, null, rows)).toEqual({ ...BASE, decisionId: 'new' })
    expect(ok(resolveUnitMechanicalVerification(PR, [], [...rows].reverse())).decisionId).toBe('new')
    expect(resolveUnitMechanicalVerification(PR, [], 'x')).toBeNull()
    expect(resolveUnitMechanicalVerification(PR, [])).toBeNull()
  })
  test('gates take precedence over trail rows', () => {
    expect(ok(resolveUnitMechanicalVerification(PR, [gate({ decision_id: 'g' })], [row('t', '2026-01-01T00:00:00Z', gate())])).decisionId).toBe('g')
  })
  test('invalid ts sorts as 0 and non-string id → null', () => {
    const rows = [row('bad', 'garbage', gate({ status: 'fail' })), row('good', '1970-01-01T00:00:01Z', gate())]
    expect(ok(resolveUnitMechanicalVerification(PR, [], rows)).decisionId).toBe('good')
    expect(ok(resolveUnitMechanicalVerification(PR, [], [...rows].reverse())).decisionId).toBe('good')
    expect(ok(resolveUnitMechanicalVerification(PR, [], [{ ...row('x', '2026-01-01T00:00:00Z', gate()), id: 3 }])).decisionId).toBeNull()
  })
  test('trail repo matching uses row repo_slug then evidence repo', () => {
    const u = { ...PR, repo: 'acme/api' }
    expect(ok(resolveUnitMechanicalVerification(u, [], [row('a', '2026-01-01T00:00:00Z', gate(), { repo_slug: 'acme-api' })])).decisionId).toBe('a')
    expect(ok(resolveUnitMechanicalVerification(u, [], [row('b', '2026-01-01T00:00:00Z', gate({ repo: 'acme/api' }))])).decisionId).toBe('b')
    expect(resolveUnitMechanicalVerification(u, [], [row('c', '2026-01-01T00:00:00Z', gate({ repo_slug: 'acme-api' }))])).toBeNull()
  })
})

describe('resolveUnitMechanicalVerification Retry detection', () => {
  const ts = '2026-01-01T00:00:10Z'
  const at = Date.parse(ts) / 1000
  const withCards = (cards: unknown) => resolveUnitMechanicalVerification({ ...PR, cards }, [gate({ ts })])
  test('a Build newer than the receipt hides it', () => {
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at + 1 }])).toBeNull()
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at }])).toEqual(BASE)
    expect(withCards([{ id: 'a', phase: 'implement', created_at: at - 1 }])).toEqual(BASE)
    expect(withCards([{ id: 'a', phase: 'verify', created_at: at + 100 }])).toEqual(BASE)
    expect(withCards([null, 'x', { id: 'a', phase: 'implement', created_at: at - 5 }, { id: 'b', phase: 'implement', created_at: at + 5 }])).toBeNull()
    expect(withCards('nope')).toEqual(BASE)
    expect(resolveUnitMechanicalVerification({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: 1e12 }] }, [gate({ ts: 'garbage' })])).toEqual(BASE)
    expect(resolveUnitMechanicalVerification({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: 1e12 }] }, [gate()])).toEqual(BASE)
  })
})

describe('resolveUnitMechanicalVerification properties', () => {
  test('property: never throws, blocked iff fail/pending, status is a check status', () => {
    const val = fc.oneof(fc.constantFrom('pass', 'fail', 'pending', 'skipped', 'x'), fc.constant(undefined), fc.boolean())
    const arb = fc.record({ status: val, mechanical_checks: val, harness_present: val, gate_loosening: val, formal_spec: val, ci: val })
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
  test('resolveUnitMechanicalVerification carries the validated receipt head_sha (both wire forms)', () => {
    expect(R({ head_sha: 'DEADBEEF12' }).headSha).toBe('deadbeef12')
    expect(R({ head_sha: '../../etc/passwd' }).headSha).toBeNull()
    expect(R().headSha).toBeNull()
    const row = { id: 'd1', decision: 'mechanical_verify', ts: '2026-01-01T00:00:00Z', evidence: gate({ head_sha: '0123abc' }) }
    expect(ok(resolveUnitMechanicalVerification(PR, null, [row])).headSha).toBe('0123abc')
  })
  test('property: any headSha that reaches the view is short lower-case hex', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.stringMatching(/^[0-9a-fA-F]{5,42}$/)), v => {
      const sha = R({ head_sha: v }).headSha
      expect(sha === null || /^[0-9a-f]{7,40}$/.test(sha)).toBe(true)
    }), FC)
  })
})

const C = (over: Partial<UnitChecks> = {}): UnitChecks => ({
  status: 'pass', live: false, ...T0, hooks: [], fastPath: false, blocked: false, localFailed: false, harness: { state: 'pass', n: '4/4', ...T0 }, formal: { state: 'pass', ...T0 },
  ci: { state: 'pass', n: '6/6', policy: null, ...T0 }, lead: null, reason: null, decisionId: null, headSha: null, ...over
})

describe('blockingCheckGroup', () => {
  test('unblocked checks hold nothing, even with a failing check group', () => {
    expect(blockingCheckGroup(C())).toBeNull()
    expect(blockingCheckGroup(C({ harness: { state: 'fail', n: null, ...T0 } }))).toBeNull()
  })
  test('first failing local check group in Harness → Formal order; CI never blocks Mechanical Verification', () => {
    const fail = { state: 'fail', n: null, ...T0 }
    expect(blockingCheckGroup(C({ blocked: true, harness: fail, formal: { state: 'fail', ...T0 }, ci: { ...fail, policy: null } }))).toBe('harness')
    expect(blockingCheckGroup(C({ blocked: true, formal: { state: 'fail', ...T0 }, ci: { ...fail, policy: null } }))).toBe('formal')
    expect(blockingCheckGroup(C({ blocked: true, ci: { ...fail, policy: null } }))).toBeNull()
    expect(blockingCheckGroup(C({ blocked: true, ci: { state: 'pending', n: null, policy: null, ...T0 }, formal: { state: 'fail', ...T0 } }))).toBe('formal')
  })
  test('else the first pending local check group in Harness → Formal order', () => {
    const pend = { state: 'pending', n: null, ...T0 }
    expect(blockingCheckGroup(C({ blocked: true, harness: pend, formal: { state: 'pending', ...T0 }, ci: { ...pend, policy: null } }))).toBe('harness')
    expect(blockingCheckGroup(C({ blocked: true, ci: { ...pend, policy: null } }))).toBeNull()
    expect(blockingCheckGroup(C({ blocked: true, harness: pend, formal: { state: 'pending', ...T0 } }))).toBe('harness')
    expect(blockingCheckGroup(C({ blocked: true, formal: { state: 'pending', ...T0 } }))).toBe('formal')
    expect(blockingCheckGroup(C({ blocked: true }))).toBeNull()
  })
  test('localChecksView: a CI-only pre-gate hold reads local Passed / Skipped, any local hold stays', () => {
    const ci = (state: string) => ({ state, n: null, policy: 'always', ...T0 })
    const held = C({ status: 'pending', blocked: true, ci: ci('pending'), lead: 'Waiting on CI', reason: '2 checks pending' })
    expect(ciOnlyHold(held)).toBe(true)
    expect(localChecksView(held)).toMatchObject({ status: 'pass', blocked: false, lead: null, reason: null, ci: ci('pending') })
    const failed = C({ status: 'fail', blocked: true, ci: ci('fail') })
    expect(localChecksView(failed)).toMatchObject({ status: 'pass', blocked: false })
    const noHarness = C({ status: 'fail', blocked: true, harness: { state: 'skipped', n: null, ...T0 }, ci: ci('fail') })
    expect(localChecksView(noHarness)).toMatchObject({ status: 'skipped', blocked: false, lead: 'No Harness in this repository', reason: null })
    for (const local of [{ harness: { state: 'fail', n: null, ...T0 } }, { harness: { state: 'pending', n: null, ...T0 } }, { formal: { state: 'fail', ...T0 } }, { formal: { state: 'pending', ...T0 } }]) {
      const c = C({ status: 'fail', blocked: true, ci: ci('fail'), ...local })
      expect(ciOnlyHold(c)).toBe(false)
      expect(localChecksView(c)).toBe(c)
    }
    for (const c of [C(), C({ ci: ci('fail') }), C({ status: 'pending', blocked: true, ci: ci('pass') }), C({ status: 'pending', blocked: true, ci: ci('running') })]) {
      expect(ciOnlyHold(c)).toBe(false)
      expect(localChecksView(c)).toBe(c)
    }
    const missing = { ...held } as Partial<UnitChecks>
    delete missing.localFailed
    expect(ciOnlyHold(missing as UnitChecks)).toBe(false)
  })
  test('a non-hook local failure without a Harness stays failed and blocked while CI waits or fails', () => {
    const scripts = { target_mode: 'pr', pr_number: 7, repo: 'acme/api', status: 'fail', harness_present: false, mechanical_checks: 'fail', mechanical_checks_failed: ['scripts'], formal_spec: 'skipped', gate_loosening: false, counts: { scripts_passed: 1, scripts_run: 2 } }
    const unit = { kind: 'pr', number: 7, repo: 'acme/api', cards: [] }
    for (const status of ['pending', 'fail']) {
      const c = ok(resolveUnitMechanicalVerification(unit, [{ ...scripts, ci_gate: { status, policy: 'always' } }]))
      expect([c.harness.state, c.localFailed, ciOnlyHold(c)]).toEqual(['skipped', true, false])
      expect(localChecksView(c)).toMatchObject({ status: 'fail', blocked: true, reason: 'Verification scripts failed (1/2 passed)' })
    }
    const localFailed = (f: G) => ok(resolveUnitMechanicalVerification(unit, [{ ...scripts, status: 'pending', mechanical_checks_failed: undefined, ci_gate: { status: 'pending', policy: 'always' }, ...f }])).localFailed
    const facts: [G, boolean][] = [
      [{ mechanical_checks: 'fail', mechanical_checks_failed: [] }, true],
      [{ mechanical_checks: 'pass', mechanical_checks_failed: ['doctor'] }, true],
      [{ mechanical_checks: 'pass', mechanical_checks_failed: 'bogus' }, true],
      [{ mechanical_checks: 'pass', mechanical_checks_failed: [] }, false],
      [{ mechanical_checks: { status: 'pass', scripts_ok: false } }, true],
      [{ mechanical_checks: { status: 'pass', scripts_ok: true, repo_clean: true } }, false],
      [{ mechanical_checks: { status: 'pass', read_only_probes_ok: false }, harness_present: true }, true],
      [{ mechanical_checks: { status: 'pass', read_only_probes_ok: false } }, false],
      [{ mechanical_checks: 'pass', gate_loosening: true }, true]
    ]
    for (const [f, want] of facts) expect([f, localFailed(f)]).toEqual([f, want])
    const clean = ok(resolveUnitMechanicalVerification(unit, [{ ...scripts, status: 'pending', mechanical_checks: 'skipped', mechanical_checks_failed: [], ci_gate: { status: 'pending', policy: 'always' } }]))
    expect([clean.localFailed, ciOnlyHold(clean), localChecksView(clean).status]).toEqual([false, true, 'skipped'])
  })
  test('unknown, fast-path and skipped check group states never block', () => {
    expect(blockingCheckGroup(C({ blocked: true, harness: { state: 'fast', n: null, ...T0 }, formal: { state: 'skipped', ...T0 }, ci: { state: 'bogus', n: null, policy: null, ...T0 } }))).toBeNull()
  })
})

describe('checkGroupRows', () => {
  test('two local Title Case rows with scrubbed summaries: never a CI row', () => {
    expect(checkGroupRows(C())).toEqual([
      { key: 'harness', label: 'Harness', state: 'pass', value: '4/4', tone: 'ok', detail: '4 of 4 hooks passed', heldLead: null, heldReason: null },
      { key: 'formal', label: 'Formal Check', state: 'pass', value: 'Passed', tone: 'ok', detail: 'Formal specs in sync with this commit', heldLead: null, heldReason: null }
    ])
  })
  test('the blocking check group carries the Held lead and reason', () => {
    const rows = checkGroupRows(C({ status: 'fail', blocked: true, formal: { state: 'fail', ...T0 }, lead: 'AI checks held', reason: 'Formal Check out of sync (1 of 1 stale)' }))
    expect(rows.map(r => [r.key, r.heldLead, r.heldReason])).toEqual([['harness', null, null], ['formal', 'AI checks held', 'Formal Check out of sync (1 of 1 stale)']])
    expect(rows[1]).toMatchObject({ value: 'Failed', tone: 'bad', detail: 'Formal Check failed or out of sync' })
    const noLead = checkGroupRows(C({ status: 'fail', blocked: true, harness: { state: 'fail', n: null, ...T0 } }))
    expect([noLead[0]?.heldLead, noLead[0]?.heldReason]).toEqual(['AI checks held', null])
  })
  test('a CI pre-gate hold adds no row and holds no local check group', () => {
    const c = C({ status: 'pending', blocked: true, ci: { state: 'pending', n: '4/6', policy: 'always', ...T0 }, lead: 'Waiting on CI', reason: '2 checks pending' })
    expect(checkGroupRows(c).map(r => [r.key, r.heldLead])).toEqual([['harness', null], ['formal', null]])
  })
  test('fixed phrases for every check group state, never raw input', () => {
    const row = (over: Partial<UnitChecks>, i: number) => checkGroupRows(C(over))[i]
    expect(row({ harness: { state: 'fast', n: '3/3', ...T0 } }, 0)).toMatchObject({ value: '3/3', tone: 'ok', detail: 'Fast-path: Behavior Check covered by Harness' })
    expect(row({ harness: { state: 'pass', n: null, ...T0 } }, 0)?.detail).toBe('All required hooks passed')
    expect(row({ harness: { state: 'fail', n: '2/3', ...T0 } }, 0)).toMatchObject({ value: '2/3', tone: 'bad', detail: '2 of 3 hooks passed' })
    expect(row({ harness: { state: 'fail', n: null, ...T0 } }, 0)?.detail).toBe('Harness failed')
    expect(row({ harness: { state: 'pending', n: null, ...T0 } }, 0)).toMatchObject({ value: 'Waiting', tone: 'run', detail: 'Waiting for the Harness' })
    expect(row({ harness: { state: 'skipped', n: null, ...T0 } }, 0)).toMatchObject({ value: 'Skipped', tone: 'wait', detail: 'No Harness in this repository' })
    expect(row({ harness: { state: 'odd', n: 'x', ...T0 } }, 0)).toMatchObject({ tone: 'wait', detail: 'Status unknown' })
    expect(row({ harness: { state: 'toString', n: null, ...T0 } }, 0)).toMatchObject({ tone: 'wait', detail: 'Status unknown' })
    expect(row({ formal: { state: 'pending', ...T0 } }, 1)?.detail).toBe('Waiting for the Formal Check')
    expect(row({ formal: { state: 'skipped', ...T0 } }, 1)).toMatchObject({ value: 'Skipped', detail: 'No formal specs declared' })
    expect(row({ ci: { state: 'fail', n: '1/4', policy: null, ...T0 } }, 2)).toBeUndefined()
  })
})

describe('live runs, timings and hooks', () => {
  const S0 = '2027-01-01T00:00:00Z'
  const hook = (extra: G = {}): G => ({ name: 'ruff-static', kind: 'static_check', optional: false, status: 'pass', started_at: null, duration_s: 1.5, timeout_s: 60, ...extra })
  const live = (extra: G = {}): G => gate({
    live: true, status: 'running', ok: false, ts: S0, started_at: S0, updated_at: S0, decision_id: null,
    mechanical_checks: 'running', formal_spec: 'queued', ci_gate: { policy: 'auto', required: false, status: 'queued' },
    counts: { harness_passed: 2, harness_total: 5 },
    check_groups: { harness: { state: 'running', started_at: S0, duration_s: null }, formal: { state: 'queued', started_at: null, duration_s: null }, ci: { state: 'queued', started_at: null, duration_s: null } },
    check_group_durations: { harness: null, formal: null, ci: null },
    hooks: [hook(), hook({ name: 'mypy-core', status: 'running', started_at: S0, duration_s: null, timeout_s: 120 }), hook({ name: 'compileall', status: 'pending', duration_s: null })],
    ...extra
  })
  test('a live entry reads running, unblocked, with live check group states and counts', () => {
    const r = R(live())
    expect([r.status, r.live, r.blocked, r.fastPath, r.lead, r.reason, r.startedAt, r.durationS, r.decisionId]).toEqual(['running', true, false, false, null, null, S0, null, null])
    expect(r.harness).toEqual({ state: 'running', n: '2/5', startedAt: S0, durationS: null })
    expect(r.formal).toEqual({ state: 'queued', startedAt: null, durationS: null })
    expect(r.ci).toEqual({ state: 'queued', n: null, policy: 'auto', startedAt: null, durationS: null })
    expect(r.hooks.map(h => [h.name, h.status, h.durationS, h.timeoutS, h.startedAt])).toEqual([['ruff-static', 'pass', 1.5, 60, null], ['mypy-core', 'running', null, 120, S0], ['compileall', 'pending', null, 60, null]])
    expect(blockingCheckGroup(r)).toBeNull()
  })
  test('queued harness shows no count; a queued / running check group never comes from a completed receipt', () => {
    expect(R(live({ mechanical_checks: 'queued' })).harness.n).toBeNull()
    const done = R({ mechanical_checks: 'running', formal_spec: 'queued', ci_gate: { status: 'running' } })
    expect([done.status, done.live, done.harness.state, done.formal.state, done.ci.state]).toEqual(['pending', false, 'pending', 'skipped', 'pending'])
    // `live: true` without a running status is not a live run
    const odd = R(live({ status: 'pass' }))
    expect([odd.live, odd.status, odd.harness.state]).toEqual([false, 'pending', 'pending'])
    expect(R(live({ live: 'true' })).live).toBe(false)
  })
  test('live runs report harness_present: false until hooks are planned: Harness keeps its live state', () => {
    const at = (state: string) => R(live({ harness_present: false, mechanical_checks: state, counts: {}, hooks: [] }))
    expect([at('queued').status, at('queued').harness.state, at('queued').harness.n]).toEqual(['running', 'queued', null])
    expect([at('running').status, at('running').harness.state, at('running').harness.startedAt]).toEqual(['running', 'running', S0])
    const slow = checkTimer(at('running').harness, 'running', Date.parse(S0) + 90_000)
    expect(slow).toEqual({ text: '1m 30s', slow: true })
    // A live run that genuinely finds no Harness reports `mechanical_checks: 'skipped'`.
    expect([at('skipped').status, at('skipped').harness.state]).toEqual(['running', 'skipped'])
    // A completed receipt without a Harness still reads skipped.
    expect(R({ harness_present: false, mechanical_checks: 'pending' }).harness.state).toBe('skipped')
  })
  test('end to end: trail.live_progress.live_gate_entry snapshots before hooks_planned', () => {
    // Shaped exactly like `live_gate_entry(new_live_snapshot(...))` after `set_check_group` steps.
    const entry = (harness: G, ci: G, updated: string): G => ({
      decision_id: null, live: true, ts: S0, started_at: S0, updated_at: updated, repo: 'acme/app', repo_slug: 'acme-app',
      target_mode: 'pr', pr_number: 7, branch: 'feat', base_branch: 'main', head_sha: 'a'.repeat(40), status: 'running', ok: false,
      harness_present: false, mechanical_checks: harness.state, formal_spec: 'queued', ci_gate: { policy: 'auto', required: false, status: ci.state },
      gate_loosening: false, formal_in_sync: false,
      counts: { harness_passed: 0, harness_total: 0, formal_hooks: 0, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0 },
      blackbox_mode: null, scenario_count: 0, public_error_count: 0, scenario_symptom_error_count: 0, duration_s: null,
      check_groups: { harness, formal: { state: 'queued', started_at: null, duration_s: null }, ci },
      check_group_durations: { harness: harness.duration_s, formal: null, ci: ci.duration_s }, hooks: []
    })
    const S1 = '2027-01-01T00:00:30Z'
    const view = (g: G, nowMs: number) => {
      const c = ok(resolveUnitMechanicalVerification(PR, [g]))
      const row = checkGroupRows(c)[0]
      return [c.status, row?.state, row?.value, row?.detail, checkTimer(c.harness, c.harness.state, nowMs)]
    }
    const ciPreGate = entry({ state: 'queued', started_at: null, duration_s: null }, { state: 'running', started_at: S0, duration_s: null }, S0)
    expect(view(ciPreGate, Date.parse(S0) + 10_000).slice(0, 2)).toEqual(['running', 'queued'])
    expect(view(ciPreGate, Date.parse(S0) + 10_000)[4]).toEqual({ text: null, slow: false })
    const harnessRunning = entry({ state: 'running', started_at: S1, duration_s: null }, { state: 'pass', started_at: S0, duration_s: 30 }, S1)
    const v = view(harnessRunning, Date.parse(S1) + 90_000)
    expect([v[0], v[1], v[4]]).toEqual(['running', 'running', { text: '1m 30s', slow: true }])
    expect(v[3]).not.toBe('No Harness in this repository')
    const skipped = entry({ state: 'skipped', started_at: S1, duration_s: null }, { state: 'pass', started_at: S0, duration_s: 30 }, S1)
    expect(view(skipped, Date.parse(S1) + 90_000).slice(0, 4)).toEqual(['running', 'skipped', 'Skipped', 'No Harness in this repository'])
  })
  test('completed receipt timings: overall, check_group_durations and hooks; legacy receipts omit them', () => {
    const r = R({ duration_s: 42.5, check_group_durations: { harness: 30, formal: 10.25, ci: null }, hooks: [hook({ status: 'fail', duration_s: 0 })] })
    expect([r.live, r.startedAt, r.durationS]).toEqual([false, null, 42.5])
    expect([r.harness.durationS, r.formal.durationS, r.ci.durationS]).toEqual([30, 10.25, null])
    expect(r.hooks).toEqual([{ name: 'ruff-static', kind: 'static_check', optional: false, status: 'fail', startedAt: null, durationS: 0, timeoutS: 60 }])
    expect(R()).toEqual(BASE)
  })
  test('malformed timings and hooks fail closed', () => {
    const bad = [Number.NaN, Number.POSITIVE_INFINITY, -1, '5', true, null, {}]
    for (const v of bad) {
      const r = R({ duration_s: v, started_at: v, check_group_durations: { harness: v, formal: v, ci: v }, check_groups: { harness: { started_at: v, duration_s: v } } })
      expect([r.durationS, r.startedAt, r.harness.durationS, r.harness.startedAt, r.formal.durationS, r.ci.durationS]).toEqual([null, null, null, null, null, null])
    }
    expect(R({ started_at: 'not a date' }).startedAt).toBeNull()
    // check groups[k].duration_s wins over check_group_durations[k]
    expect(R({ check_groups: { harness: { duration_s: 3 } }, check_group_durations: { harness: 9 } }).harness.durationS).toBe(3)
    expect(R({ check_groups: [], check_group_durations: 'x' }).harness).toEqual({ state: 'pass', n: null, ...T0 })
    const hooks = R({ hooks: [
      null, 'x', [], hook({ name: '' }), hook({ name: '   ' }), hook({ name: 7 }), hook({ name: ' lead' }), hook({ name: 'trail ' }), hook({ name: 'nul\u0000x' }), hook({ name: 'ansi\u001b[31m' }), hook({ name: 'del\u007f' }), hook({ name: 'holdout/scenario.md' }), hook({ status: 'ok' }), hook({ status: 'toString' }),
      hook({ name: 'kept', kind: 5, optional: 'yes', started_at: 'garbage', duration_s: -2, timeout_s: 1.5 }),
      hook({ name: 'kept2', timeout_s: 0 }), hook({ name: 'kept3', timeout_s: true })
    ] }).hooks
    expect(hooks).toEqual([
      { name: 'kept', kind: null, optional: false, status: 'pass', startedAt: null, durationS: null, timeoutS: null },
      { name: 'kept2', kind: 'static_check', optional: false, status: 'pass', startedAt: null, durationS: 1.5, timeoutS: null },
      { name: 'kept3', kind: 'static_check', optional: false, status: 'pass', startedAt: null, durationS: 1.5, timeoutS: null }
    ])
    expect(R({ hooks: hook() }).hooks).toEqual([])
    expect(R({ hooks: [hook({ name: 'a b' }), hook({ name: 'a\u001fb' }), hook({ name: 'a~b' })] }).hooks.map(h => h.name)).toEqual(['a b', 'a~b'])
    expect(R({ hooks: [hook({ optional: true, kind: 'holdout-ish/holdout' })] }).hooks[0]).toMatchObject({ optional: true, kind: null })
  })
  test('a Build newer than a live run resets to null (Retry), an older one keeps it', () => {
    const at = Date.parse(S0) / 1000
    expect(resolveUnitMechanicalVerification({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: at + 1 }] }, [live()])).toBeNull()
    expect(ok(resolveUnitMechanicalVerification({ ...PR, cards: [{ id: 'a', phase: 'implement', created_at: at - 1 }] }, [live()])).status).toBe('running')
  })
  test('running / queued check group rows: tones and fixed phrases', () => {
    const rows = checkGroupRows(R(live({ mechanical_checks: 'running', formal_spec: 'running', ci_gate: { status: 'running' }, counts: {} })))
    expect(rows.map(r => [r.state, r.value, r.tone, r.detail])).toEqual([
      ['running', 'Running', 'run', 'Running required hooks'], ['running', 'Running', 'run', 'Checking formal specs']
    ])
  })
  test('property: never throws; live iff live:true and status running; durations finite and >= 0', () => {
    const v = fc.oneof(fc.double(), fc.integer(), fc.constant(null), fc.string(), fc.boolean())
    const st = fc.constantFrom('running', 'pass', 'fail', 'queued', 'x')
    fc.assert(fc.property(fc.boolean(), st, v, v, (isLive, status, d, t) => {
      const r = R(live({ live: isLive, status, duration_s: d, hooks: [hook({ duration_s: d, timeout_s: t })] }))
      const h = r.hooks[0]
      expect(r.live).toBe(isLive && status === 'running')
      expect(r.live ? r.status : 'running').toBe('running')
      for (const x of [r.durationS, h?.durationS]) expect(x == null || (Number.isFinite(x) && x >= 0)).toBe(true)
      expect(h?.timeoutS == null || (Number.isInteger(h.timeoutS) && h.timeoutS > 0)).toBe(true)
    }), FC)
  })
})

describe('displayUnitChecks', () => {
  test('null / undefined read the canonical queued view; anything else passes through', () => {
    const q = { status: 'queued', live: false, fastPath: false, blocked: false, localFailed: false, ...T0, harness: { state: 'queued', n: null, ...T0 }, formal: { state: 'queued', ...T0 }, ci: { state: 'queued', n: null, policy: null, ...T0 }, hooks: [], lead: null, reason: null, decisionId: null, headSha: null }
    expect(displayUnitChecks(null)).toEqual(q)
    expect(displayUnitChecks(undefined)).toEqual(q)
    expect(QUEUED_CHECKS).toEqual(q)
    expect(Object.isFrozen(QUEUED_CHECKS)).toBe(true)
    const c = C()
    expect(displayUnitChecks(c)).toBe(c)
    expect(blockingCheckGroup(displayUnitChecks(null))).toBeNull()
    expect(checkGroupRows(displayUnitChecks(null)).map(r => [r.value, r.tone, r.detail, r.heldLead])).toEqual([
      ['Queued', 'wait', 'Waiting to start', null], ['Queued', 'wait', 'Waiting to start', null]
    ])
  })
})

describe('historical receipts (pre-rename wire keys) read identically, fail closed', () => {
  const LEGACY: Readonly<Record<string, string>> = { mechanical_checks: 'local_layer_a', mechanical_checks_failed: 'local_layer_a_failed', check_groups: 'pillars', check_group_durations: 'pillar_durations' }
  const legacy = (g: G): G => Object.fromEntries(Object.entries(g).map(([k, v]) => [LEGACY[k] ?? k, v]))
  const S0 = '2027-01-01T00:00:00Z'
  const FIXTURES: G[] = [
    gate(),
    gate({ status: 'fail', mechanical_checks: 'fail', counts: { harness_passed: 19, harness_total: 19 }, mechanical_checks_failed: ['repo_clean', 'read_only_probes'] }),
    gate({ status: 'fail', mechanical_checks: { status: 'fail', ran: true, scripts_ok: false, repo_clean: false, scripts_run: 3, scripts_passed: 1 } }),
    gate({ live: true, status: 'running', started_at: S0, mechanical_checks: 'running', check_groups: { harness: { started_at: S0, duration_s: null } } }),
    gate({ duration_s: 9, check_group_durations: { harness: 5, formal: 3, ci: 1 }, formal_spec: 'pass', ci_gate: { status: 'pass' } }),
    gate({ blackbox_mode: 'mechanical_only' }),
    lgate({ status: 'fail', mechanical_checks: 'fail' })
  ]
  test('isMechanicalVerifyDecision / isMechanicalOnlyMode accept the canonical and historical values only', () => {
    expect(['mechanical_verify', 'deterministic_verify'].map(isMechanicalVerifyDecision)).toEqual([true, true])
    for (const v of ['', 'Mechanical_verify', 'verify', null, undefined, ['mechanical_verify']]) expect(isMechanicalVerifyDecision(v)).toBe(false)
    expect(['mechanical_only', 'layer_a_deterministic'].map(isMechanicalOnlyMode)).toEqual([true, true])
    for (const v of ['full', 'layer_a_and_b', '', null, undefined, ['mechanical_only']]) expect(isMechanicalOnlyMode(v)).toBe(false)
  })
  test('GET /cards entries with historical keys resolve exactly like canonical ones', () => {
    for (const g of FIXTURES) {
      const unit = g.target_mode === 'local' ? LOCAL : PR
      const want = resolveUnitMechanicalVerification(unit, [g])
      expect(want).not.toBeNull()
      expect(resolveUnitMechanicalVerification(unit, [legacy(g)])).toEqual(want)
      expect(mechanicalCheckFailedTokens(legacy(g))).toEqual(mechanicalCheckFailedTokens(g))
    }
    expect(R(legacy(gate({ blackbox_mode: 'layer_a_deterministic' }))).fastPath).toBe(true)
    expect(R(gate({ blackbox_mode: 'layer_a_and_b' })).fastPath).toBe(false)
  })
  test('historical deterministic_verify /trail rows resolve exactly like mechanical_verify rows', () => {
    for (const g of FIXTURES) {
      const unit = g.target_mode === 'local' ? LOCAL : PR
      const row = (decision: string, evidence: G) => [{ id: 'd1', decision, ts: '2026-01-01T00:00:00Z', evidence }]
      const want = resolveUnitMechanicalVerification(unit, null, row('mechanical_verify', g))
      expect(want).not.toBeNull()
      expect(resolveUnitMechanicalVerification(unit, null, row('deterministic_verify', legacy(g)))).toEqual(want)
    }
    expect(resolveUnitMechanicalVerification(PR, null, [{ id: 'd1', decision: 'verify', ts: '2026-01-01T00:00:00Z', evidence: gate() }])).toBeNull()
  })
  test('a present canonical key always wins, even null or malformed; inherited legacy keys are ignored', () => {
    const both = (key: string, canonical: unknown, old: unknown) => R({ [key]: canonical, [LEGACY[key]!]: old })
    expect(both('mechanical_checks', null, 'fail').harness.state).toBe('pending')
    expect(both('mechanical_checks', 'pass', 'fail').harness.state).toBe('pass')
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'fail', local_layer_a: 'pass' })).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'pass', local_layer_a: 'fail', local_layer_a_failed: ['read_only_probes'] })).toEqual([])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'fail', mechanical_checks_failed: 'oops', local_layer_a_failed: ['read_only_probes'] })).toEqual(['other'])
    expect(mechanicalCheckFailedTokens({ mechanical_checks: 'fail', mechanical_checks_failed: null, local_layer_a_failed: ['read_only_probes'] })).toEqual([])
    expect(mechanicalCheckFailedTokens({ local_layer_a: 'fail', local_layer_a_failed: ['read_only_probes'] })).toEqual(['read_only_probes'])
    expect(both('check_group_durations', null, { harness: 4 }).harness.durationS).toBeNull()
    expect(both('check_groups', 'x', { harness: { duration_s: 4 } }).harness.durationS).toBeNull()
    const inherited = (own: G) => ok(resolveUnitMechanicalVerification(PR, [Object.assign(Object.create({ local_layer_a: 'fail', pillar_durations: { harness: 4 } }), own)]))
    expect([inherited({ target_mode: 'pr', pr_number: 7, gate_loosening: false, status: 'pass' }).harness.state, inherited({ target_mode: 'pr', pr_number: 7, gate_loosening: false }).harness.durationS]).toEqual(['pending', null])
    expect(inherited({ target_mode: 'pr', pr_number: 7, gate_loosening: false, status: 'pass', local_layer_a: 'pass' }).harness.state).toBe('pass')
  })
})
