// Mechanical Verification (`mechanical_verify`) and the CI pre-gate on the Desktop UI: the pure
// `resolveUnitMechanicalVerification` / `computeUnitFlow` / `resolveGateVerifyOnCi` / `ciPreGateHint` / Decision Trail
// pill contracts, the rendered sidebar pipeline (`.fc-vf`) and the Repositories CI pre-gate field, all
// with GLOSSARY copy only. The Dashboard HTTP API half stays in tests/test_mechanical_verify_dashboard.py.
import { describe, expect, test } from 'bun:test'
import type { HostNode } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, makeStorage, mountPage, mountPane, must, normText, selectStage } from './harness'
import { checkGroupRows, resolveGateVerifyOnCi, resolveUnitMechanicalVerification } from '../pure/checks'
import { trailEvidencePills, trailScanEvidence } from '../pure/labels'
import { forgeLinks } from '../pure/forge'
import { checkValues } from '../pure/pipeline'
import { ciPreGateHint } from '../pure/repos'
import { isAttentionDecision, trailImportance } from '../pure/trail'
import { computeUnitFlow, partitionWorkstreamUnits } from '../pure/workstreams'

type Rec = Record<string, unknown>
// User-facing wording only: contract identifiers such as `resolveUnitMechanicalVerification` / `mechanical_only` stay.
const FORBIDDEN_COPY = /layer\s*a\b|layer\s*b\b|phase\s*3a\b|phase\s*3b\b/i
const T = 'acme-api-checks'
const TS = '2027-03-01T00:00:00Z'
const SHA = 'a'.repeat(40)
const at = (s: number) => 1_800_000_000 + s
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number, repo = 'acme/api') => ({ repo, number: n, url: `https://github.com/${repo}/pull/${n}` })
const c = (o: Rec & { at?: number }): Rec => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const counts = (o: Rec = {}) => ({ harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0, ...o })
const gate = (o: Rec): Rec => ({
  decision_id: 'd_aaaaaaaaaaaa', ts: TS, repo: 'acme-api', target_mode: 'pr', branch: null, base_branch: 'main',
  head_sha: SHA, status: 'pass', ok: true, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true,
  counts: counts(), blackbox_mode: null, ...o,
})
const unit = (n: number) => ({ kind: 'pr', number: n, cards: [c({ id: `i${n}`, phase: 'implement', pr: pr(n), at: 1 })] })
const resolve = (g: Rec) => resolveUnitMechanicalVerification(unit(1) as never, [g])
const view = (g: Rec) => must(resolve(g), 'Mechanical Verification view')
const bare = (o: Rec) => gate({ pr_number: 1, harness_present: false, mechanical_checks: 'skipped', formal_spec: 'skipped', ...o })

describe('resolveUnitMechanicalVerification', () => {
  test('pass, fast-path and local receipts', () => {
    const p = view(gate({ pr_number: 1, ci_gate: { policy: 'always', required: true, status: 'pass' }, counts: counts({ ci_passed: 6 }) }))
    expect([p.status, p.blocked, p.fastPath]).toEqual(['pass', false, false])
    const t0 = { startedAt: null, durationS: null } // older receipts carry no timings
    expect([p.harness, p.formal, p.ci] as unknown[]).toEqual([{ state: 'pass', n: '3/3', ...t0 }, { state: 'pass', ...t0 }, { state: 'pass', n: '6/6', policy: 'always', ...t0 }])
    expect([p.live, p.startedAt, p.durationS, p.hooks]).toEqual([false, null, null, []])
    expect([p.lead, p.reason, p.decisionId]).toEqual([null, null, 'd_aaaaaaaaaaaa'])
    const f = view(gate({ pr_number: 1, blackbox_mode: 'mechanical_only' }))
    expect([f.fastPath, f.harness.state, f.ci, f.lead]).toEqual([true, 'fast', { state: 'skipped', n: null, policy: 'auto', ...t0 }, 'Behavior Check covered by Harness'])
    const local = must(resolveUnitMechanicalVerification({ kind: 'local', branch: 'feat/x', cards: [] } as never, [gate({ target_mode: 'local', pr_number: null, branch: 'feat/x', formal_spec: 'skipped' })]))
    expect([local.lead, local.reason]).toEqual([null, null])
    // A failing receipt never earns the fast-path.
    expect(view(gate({ pr_number: 1, status: 'fail', blackbox_mode: 'mechanical_only' })).fastPath).toBe(false)
  })

  test('fail and wait reasons use GLOSSARY phrases', () => {
    const harnessFail = view(gate({ pr_number: 1, status: 'fail', mechanical_checks: 'fail', counts: counts({ harness_passed: 2 }) }))
    const formalFail = view(gate({ pr_number: 1, status: 'fail', formal_spec: 'fail', formal_in_sync: false, counts: counts({ formal_stale: 1 }) }))
    const loosened = view(gate({ pr_number: 1, status: 'fail', gate_loosening: true, counts: counts({ gate_loosening_findings: 1 }) }))
    const ciFail = view(gate({ pr_number: 1, status: 'fail', ci_gate: { policy: 'always', required: true, status: 'fail' }, counts: counts({ ci_passed: 5, ci_failed: 1 }) }))
    expect([harnessFail, formalFail, loosened, ciFail].map(v => v.lead)).toEqual(Array(4).fill('AI checks held'))
    expect(harnessFail.reason).toBe('Harness failed (2/3 checks passed)')
    expect(formalFail.reason).toBe('Formal Check out of sync (1 of 1 stale)')
    expect(loosened.reason).toBe('Gate Loosening detected (1 finding)')
    expect(loosened.harness).toEqual({ state: 'fail', n: null, startedAt: null, durationS: null })
    expect(ciFail.reason).toBe('CI failed (5/6 checks passed)')
    const w = view(gate({ pr_number: 1, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }))
    expect([w.status, w.blocked, w.lead, w.reason, w.ci.n]).toEqual(['pending', true, 'Waiting on CI', '2 checks pending', '4/6'])
    const n = view(gate({ pr_number: 1, harness_present: false, mechanical_checks: 'skipped', formal_spec: 'skipped' }))
    expect([n.status, n.harness.state, n.lead, n.reason]).toEqual(['skipped', 'skipped', 'No Harness in this repository', 'AI checks run directly'])
  })

  test('no Harness never hides a failing or pending receipt', () => {
    const shape = (g: Rec) => {
      const v = view(g)
      return [v.status, v.blocked, v.harness.state, v.lead, v.reason]
    }
    const ci = (status: string) => ({ policy: 'always', required: true, status })
    const held = [
      [bare({ status: 'fail', ok: false, mechanical_checks: 'fail' }), ['fail', true, 'skipped', 'AI checks held', 'Mechanical Verification failed']],
      [bare({ status: 'fail', ok: false, ci_gate: ci('fail'), counts: counts({ ci_passed: 5, ci_failed: 1 }) }), ['fail', true, 'skipped', 'AI checks held', 'CI failed (5/6 checks passed)']],
      [bare({ status: 'pending', ok: false, ci_gate: ci('pending'), counts: counts({ ci_passed: 4, ci_pending: 2 }) }), ['pending', true, 'skipped', 'Waiting on CI', '2 checks pending']],
      [bare({ ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_pending: 1 }) }), ['pending', true, 'skipped', 'Waiting on CI', '1 check pending']],
    ] as const
    for (const [g, want] of held) {
      const got = shape(g)
      expect(got).toEqual([...want])
      expect(`${String(got[3])} ${String(got[4])}`).not.toMatch(FORBIDDEN_COPY)
    }
    expect(shape(bare({ status: 'bogus' })).slice(0, 3)).toEqual(['pending', true, 'skipped'])
    const skipped = ['skipped', false, 'skipped', 'No Harness in this repository', 'AI checks run directly']
    expect(shape(bare({}))).toEqual(skipped)
    expect(shape(bare({ status: 'skipped', ci_gate: ci('pass'), counts: counts({ ci_passed: 6 }) }))).toEqual(skipped)
  })

  test('fails closed: unknown status, another PR, a newer Build, and the older-backend trail fallback', () => {
    const u = view(gate({ pr_number: 1, status: 'bogus', mechanical_checks: 'bogus' }))
    expect([u.status, u.blocked, u.harness.state]).toEqual(['pending', true, 'pending'])
    expect(resolve(gate({ pr_number: 2 }))).toBeNull()
    // A Build newer than the receipt has not been checked yet.
    expect(resolve(gate({ pr_number: 1, ts: '2020-01-01T00:00:00Z', status: 'fail' }))).toBeNull()
    // Older backend: no mechanical_verifications, the newest active /trail receipt row is the fallback (never fast).
    const ev = {
      target_mode: 'pr', pr_number: 1, head_sha: SHA, status: 'fail', harness_present: true, mechanical_checks: { status: 'pass' },
      formal_spec: { status: 'fail', in_sync: false, hook_count: 2, stale_count: 1 }, ci_gate: { policy: 'auto', status: 'skipped' },
      gate_loosening: { checked: true, loosened: false, findings: [] }, hook_results: [{ ok: true }, { ok: true }], blackbox_mode: 'mechanical_only',
    }
    const t = must(resolveUnitMechanicalVerification(unit(1) as never, null, [
      { id: 'd_old', decision: 'mechanical_verify', ts: '2027-02-01T00:00:00Z', evidence: { ...ev, status: 'pass' } },
      { id: 'd_new', decision: 'mechanical_verify', ts: TS, evidence: ev },
      { id: 'd_sup', decision: 'mechanical_verify', ts: '2027-04-01T00:00:00Z', is_superseded: true, evidence: { ...ev, status: 'pass' } },
    ]))
    expect([t.status, t.decisionId, t.fastPath, t.harness.n, t.reason]).toEqual(['fail', 'd_new', false, '2/2', 'Formal Check out of sync (1 of 2 stale)'])
  })
})

describe('Harness failing on a non-hook sub-check (all hooks passed)', () => {
  const allPass = counts({ harness_passed: 19, harness_total: 19, scripts_passed: 2, scripts_run: 2 })
  const failing = gate({ pr_number: 1, status: 'fail', ok: false, mechanical_checks: 'fail', mechanical_checks_failed: ['read_only_probes'], counts: allPass })
  const { mechanical_checks_failed: _dropped, ...legacy } = failing
  const local = { status: 'fail', ran: true, ok: false, harness_valid: true, doctor_ok: false, hooks_ok: true, read_only_probes_ok: true, formal_specs_in_sync: true }
  const raw = { id: 'd_raw000000001', decision: 'mechanical_verify', ts: TS, evidence: {
    target_mode: 'pr', pr_number: 1, head_sha: SHA, status: 'fail', harness_present: true, mechanical_checks: local,
    formal_spec: { status: 'pass', in_sync: true, hook_count: 1, stale_count: 0 }, ci_gate: { policy: 'auto', status: 'skipped' },
    gate_loosening: { checked: true, loosened: false, findings: [] }, hook_results: Array.from({ length: 19 }, () => ({ ok: true })) } }
  const views = {
    cards: view(failing),
    legacy: view(legacy),
    trail: must(resolveUnitMechanicalVerification(unit(1) as never, null, [raw]), 'trail fallback view'),
  }

  test('never reads as a contradictory N/N pass in any wire form', () => {
    for (const v of Object.values(views)) {
      const row = must(checkGroupRows(v)[0], 'Harness row')
      expect([v.harness.state, v.harness.n, checkValues(v).harness, row.value]).toEqual(['fail', null, 'Failed', 'Failed'])
      expect(String(v.reason)).not.toContain('19/19')
      expect(row.detail).not.toContain('19 of 19 hooks passed')
    }
  })

  test('names the failing sub-check when the backend reports it', () => {
    expect(views.cards.reason).toContain('Read-only probe failed')
    expect(views.trail.reason).toContain('Doctor failed')
    expect(views.legacy.reason).toContain('all 19 hooks passed')
  })

  // Verbatim port of tests/test_harness_non_hook_failure_display.py: a card-less acme/sample#42 Unit and the
  // full schema-v1 raw trail `mechanical_checks` (scripts / repo_clean flags present and passing).
  test('card-less PR Unit with full receipts: fromCards, fromLegacy and fromTrail', () => {
    const prUnit = { kind: 'pr', number: 42, repo: 'acme/sample', cards: [] }
    const gateSummary = gate({
      repo: 'acme/sample', repo_slug: 'acme-sample', pr_number: 42, status: 'fail', ok: false, mechanical_checks: 'fail',
      mechanical_checks_failed: ['read_only_probes'], counts: allPass,
    })
    const { mechanical_checks_failed: _gone, ...legacySummary } = gateSummary
    const rawTrailRow = { id: 'd_raw000000001', decision: 'mechanical_verify', ts: TS, repo_slug: 'acme-sample', evidence: {
      target_mode: 'pr', pr_number: 42, head_sha: SHA, status: 'fail', harness_present: true,
      mechanical_checks: { ...local, scripts_ok: true, repo_clean: true, scripts_run: 0, scripts_passed: 0 },
      formal_spec: { status: 'pass', in_sync: true, hook_count: 1, stale_count: 0 }, ci_gate: { policy: 'auto', status: 'skipped' },
      gate_loosening: { checked: true, loosened: false, findings: [] },
      hook_results: Array.from({ length: 19 }, (_, i) => ({ name: `h${i}`, ok: true })) } }
    const rendered = {
      fromCards: must(resolveUnitMechanicalVerification(prUnit as never, [gateSummary]), 'fromCards'),
      fromLegacy: must(resolveUnitMechanicalVerification(prUnit as never, [legacySummary]), 'fromLegacy'),
      fromTrail: must(resolveUnitMechanicalVerification(prUnit as never, null, [rawTrailRow]), 'fromTrail'),
    }
    for (const [label, checks] of Object.entries(rendered)) {
      const harnessRow = must(checkGroupRows(checks)[0], `${label} Harness row`)
      expect([label, checks.harness.state]).toEqual([label, 'fail'])
      expect([label, checks.harness.n]).toEqual([label, null])
      expect([label, checkValues(checks).harness]).toEqual([label, 'Failed'])
      expect([label, harnessRow.value]).toEqual([label, 'Failed'])
      expect(String(checks.reason ?? '')).not.toContain('19/19')
      expect(harnessRow.detail).not.toContain('19 of 19 hooks passed')
    }
    expect(rendered.fromCards.reason).toContain('Read-only probe failed')
    expect(rendered.fromTrail.reason).toContain('Doctor failed')
    expect(rendered.fromLegacy.reason).toContain('all 19 hooks passed')
  })
})

describe('cross-repository isolation: acme/api#7 and acme/web#7 share one workstream', () => {
  const cards = [c({ id: 'xa', phase: 'implement', pr: pr(7), at: 1 }), c({ id: 'xw', phase: 'implement', pr: pr(7, 'acme/web'), at: 2 })]
  const partition = (meta: unknown, trail: unknown[] = []) => Object.fromEntries(partitionWorkstreamUnits(cards as never, cards as never, meta, trail as never, []).units.map(u => [u.key, {
    state: u.state, badge: u.badge, checks: u.checks ? u.checks.status : null, fast: u.checks ? u.checks.fastPath : null, diff: u.flow.diff, bb: u.flow.bb,
  }]))
  const meta = (gates: Rec[]) => ({ max_retries: 3, merged_prs: [], mechanical_verifications: gates })
  const api = { repo: 'acme-api', repo_slug: 'acme-api', pr_number: 7 }
  const API = 'pr:acme/api#7'
  const WEB = 'pr:acme/web#7'
  // A Build-only unit with no receipt awaits verify: Queued, never Passed.
  const clean = { state: 'queued', badge: 'Queued', checks: null, fast: null, diff: 'pending', bb: 'pending' }

  test('receipts attach only to the repository they name', () => {
    const fail = partition(meta([gate({ ...api, status: 'fail', mechanical_checks: 'fail' })]))
    const pending = partition(meta([gate({ ...api, status: 'pending', ci_gate: { policy: 'always', required: true, status: 'pending' } })]))
    const fast = partition(meta([gate({ ...api, blackbox_mode: 'mechanical_only' })]))
    const slash = partition(meta([gate({ repo: 'Acme/API', pr_number: 7, status: 'fail' })]))
    const repoLess = partition(meta([gate({ repo: null, pr_number: 7, status: 'fail' })]))
    for (const x of [fail, pending, fast, slash, repoLess]) expect(x[WEB]).toEqual(clean)
    const a = { fail: must(fail[API]), pending: must(pending[API]), fast: must(fast[API]) }
    expect([a.fail.badge, a.fail.checks, a.fail.diff, a.fail.bb]).toEqual(['Blocked', 'fail', 'held', 'held'])
    expect([a.pending.badge, a.pending.checks, a.pending.diff]).toEqual(['Waiting on CI', 'pending', 'held'])
    expect([a.fast.checks, a.fast.fast, a.fast.bb]).toEqual(['pass', true, 'fast'])
    // owner/repo and owner-repo name one repository.
    expect(slash[API]?.checks).toBe('fail')
    // A receipt without a repository never attaches to a repo-scoped unit.
    expect(repoLess[API]).toEqual(clean)
  })

  test('trail fallback rows match by repo_slug or evidence repo', () => {
    const trail = partition({}, [
      { id: 'd_x1', decision: 'mechanical_verify', ts: TS, repo_slug: 'acme-api', evidence: { target_mode: 'pr', pr_number: 7, head_sha: SHA, status: 'fail', harness_present: true, mechanical_checks: { status: 'fail' } } },
      { id: 'd_x2', decision: 'mechanical_verify', ts: TS, evidence: { target_mode: 'pr', repo: 'acme/web', pr_number: 7, head_sha: SHA, status: 'pending', harness_present: true, ci_gate: { status: 'pending' } } },
    ])
    expect([trail[API]?.checks, trail[WEB]?.checks]).toEqual(['fail', 'pending'])
  })
})

describe('computeUnitFlow with Mechanical Verification', () => {
  const cards = [c({ id: 'fi', phase: 'implement', pr: pr(3), at: 1 })]
  const checks = (g: Rec) => resolveUnitMechanicalVerification({ kind: 'pr', number: 3, cards } as never, [g])
  const flow = (g: Rec, merged = false) => computeUnitFlow({ cards } as never, [], merged, 3, checks(g))

  test('holds lane-less checks, fast-paths Behavior, never holds a merged unit', () => {
    const h = flow(gate({ pr_number: 3, status: 'fail', mechanical_checks: 'fail' }))
    expect([h.checks, h.diff, h.bb, h.gate]).toEqual(['fail', 'held', 'held', { label: 'Merge Gate', state: 'pending' }])
    const w = flow(gate({ pr_number: 3, status: 'pending', ci_gate: { status: 'pending' } }))
    expect([w.diff, w.checks]).toEqual(['held', 'pending'])
    const f = flow(gate({ pr_number: 3, blackbox_mode: 'mechanical_only' }))
    expect([f.diff, f.bb]).toEqual(['pending', 'fast'])
    const m = flow(gate({ pr_number: 3, status: 'fail' }), true)
    expect([m.diff, m.gate.state]).toEqual(['pending', 'merged'])
    const none = computeUnitFlow({ cards } as never, [], false, 3)
    expect([none.checks, none.retry]).toEqual([null, null])
    const lanes = [...cards, c({ id: 'fd', phase: 'verify-diff', status: 'running', pr: pr(3), parents: ['fi'], at: 2 })]
    const laneWins = computeUnitFlow({ cards: lanes } as never, [], false, 3, checks(gate({ pr_number: 3, status: 'fail' })))
    expect([laneWins.diff, laneWins.bb]).toEqual(['running', 'held'])
  })

  test('the Retry rail names what sent the Build back', () => {
    const retry = [c({ id: 'ri1', phase: 'implement', pr: pr(4), at: 1 }), c({ id: 'ri2', phase: 'implement', pr: pr(4), at: 2 })]
    const fromChecks = computeUnitFlow({ cards: retry } as never, [], false, 3, { status: 'fail', blocked: true, fastPath: false } as never).retry
    expect(fromChecks).toEqual({ n: 1, max: 3, state: 'active', from: 'checks' })
    const rejected = c({ id: 'rd', phase: 'verify-diff', verdict: 'reject', pr: pr(4), parents: ['ri1'], at: 1.5 })
    const fromVerify = computeUnitFlow({ cards: [retry[0], rejected, retry[1]] } as never, [], false, 3, null).retry
    expect(fromVerify).toEqual({ n: 1, max: 3, state: 'active', from: 'verify' })
  })
})

describe('CI pre-gate policy', () => {
  const d = { gate_verify_on_ci: 'auto', default_rigor: 'standard' }

  test('resolveGateVerifyOnCi: override, inherit and fail-closed values', () => {
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: 'always', effective_gate_verify_on_ci: 'always' }, d)).toEqual({ value: 'always', inherited: false, effective: 'always' })
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: null, effective_gate_verify_on_ci: 'auto' }, d)).toEqual({ value: null, inherited: true, effective: 'auto' })
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: null, effective_gate_verify_on_ci: null }, d)).toEqual({ value: null, inherited: true, effective: null })
    expect(resolveGateVerifyOnCi({ gate_verify_on_ci: 'sometimes' }, d)).toEqual({ value: null, inherited: true, effective: 'auto' })
    expect(resolveGateVerifyOnCi({}, d).effective).toBe('auto')
  })

  test('ciPreGateHint reads plain English', () => {
    expect(ciPreGateHint({ gate_verify_on_ci: '', default_rigor: 'high' }, {}, d as never))
      .toBe('High-rigor PRs wait for CI before AI checks run — this repository is high rigor, so its PRs wait. Local branches always skip remote CI. (inherited)')
    expect(ciPreGateHint({ gate_verify_on_ci: 'auto', default_rigor: '' }, {}, d as never))
      .toBe('High-rigor PRs wait for CI before AI checks run; this repository is standard, so automated checks run locally. Local branches always skip remote CI.')
    expect(ciPreGateHint({ gate_verify_on_ci: 'always' }, {}, d as never)).toBe('Every PR waits for CI before AI checks run. Local branches always skip remote CI.')
    expect(ciPreGateHint({ gate_verify_on_ci: 'never' }, {}, d as never))
      .toBe('Automated checks run locally only; CI is checked at the Merge Gate. Local branches always skip remote CI.')
  })
})

describe('Decision Trail pills', () => {
  const row = (result: string, ev: Rec) => ({ id: 'd_1', decision: 'mechanical_verify', phase: 'verify', result, evidence: ev })
  const ev = {
    pr_number: 88, head_sha: '3e2f1a0b9c8d77', mechanical_checks: { status: 'pass', scripts_run: 3 }, formal_spec: { status: 'skipped' },
    ci_gate: { status: 'pending', policy: 'auto' }, blackbox_mode: 'mechanical_only', target_mode: 'pr', repo: 'acme/api',
    schema_version: 1, harness_present: true, public_errors: ['holdout/x.py exploded'], changed_files: ['a.py'],
  }

  test('ordered, scrubbed and toned', () => {
    const pills = trailEvidencePills(row('pending', ev) as never, forgeLinks({ forge: 'github', repo: 'acme/api', url: 'https://github.com/acme/api' }))
    expect(pills.map(p => [p.key, p.label ?? null, p.text, p.tone ?? null])).toEqual([
      ['pr_number', null, 'PR #88', null], ['harness', 'Harness', 'pass', 'ok'], ['formal', 'Formal', 'skipped', 'muted'],
      ['ci', 'CI', 'pending', 'warn'], ['fast', null, 'Fast-path', 'info'], ['head_sha', null, '3e2f1a0', null],
    ])
    expect(pills[3]?.title).toBe('CI pending · CI pre-gate auto')
    expect(pills[4]?.title).toBe('Behavior Check covered by Harness')
    const local = trailEvidencePills(row('pass', { branch: 'feat/x', base_branch: 'main', head_sha: 'b7c8d9e0f1a2', mechanical_checks: { status: 'pass' } }) as never, null)
    expect(local.map(p => p.text)).toEqual(['feat/x → main', 'pass', 'b7c8d9e'])
    expect(trailScanEvidence(row('pending', ev) as never, null, 3).top.map(p => p.key)).toEqual(['pr_number', 'harness', 'formal', 'ci'])
    const json = JSON.stringify(pills)
    for (const leaked of ['holdout', 'exploded', 'a.py', 'schema_version', 'acme/api"', 'scripts_run']) expect([leaked, json.includes(leaked)]).toEqual([leaked, false])
    expect(['pass', 'fail', 'pending'].map(r => [trailImportance(row(r, ev) as never, null), isAttentionDecision(row(r, ev) as never, null)]))
      .toEqual([['key', false], ['attention', true], ['key', false]])
  })
})

// --- rendered sidebar pipeline ---------------------------------------------------------------------

const classes = (n: HostNode): string[] => String(n.props['className'] ?? '').split(' ')

function propStrings(props: Record<string, unknown>, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(String(v))
  }
}

/** Every string a DOM serializer would emit: text nodes and string/number attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) for (const n of node) strings(n, out)
  else if (typeof node === 'object' && node !== null) propStrings((node as HostNode).props, out)
  else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
  return out
}

function checksOf(u: HostNode, f: HostNode) {
  const checks = find(f, n => classes(n).includes('fc-vf-checks'))?.node
  if (checks === undefined) return null
  // The blocking check group's inline `Held` callout, else the calm lead note.
  const why = find(u, n => classes(n).includes('fc-vf-ck-held')) ?? find(u, byCls('fc-vf-why'))
  const sha = find(u, byCls('fc-sb-detail-sha'))
  return {
    status: checks.props['data-status'], fast: checks.props['data-fast'] ?? null,
    rows: findAll(checks, byCls('fc-vf-ck')).map(x => [x.node.props['data-check'], x.node.props['data-state'], normText(x.node)]),
    why: why === null ? null : [normText(why.node), why.node.props['role'] ?? null],
    word: normText(get(checks, byCls('fc-vf-ck-pill'))),
    breakdown: findAll(u, byCls('fc-vf-ck-row')).map(x => [
      x.node.props['data-check'], x.node.props['data-state'],
      get(x.node, byAttr('data-action', 'toggle-check-group')).props['aria-expanded'], normText(get(x.node, byCls('fc-vf-ck-row-btn'))),
    ]),
    sha: sha === null ? null : normText(sha.node),
  }
}

function readUnit(u: HostNode) {
  const f = find(u, byCls('fc-vf'))?.node
  return {
    state: u.props['data-state'], open: u.props['data-open'], badge: normText(get(u, byCls('fc-sb-badge'))),
    held: f?.props['data-held'] ?? null, aria: String(f?.props['aria-label'] ?? ''),
    nodes: f ? findAll(f, n => typeof n.props['data-node'] === 'string').map(x => [x.node.props['data-node'], x.node.props['data-state'] ?? null]) : [],
    checks: f ? checksOf(u, f) : null,
    spinners: findAll(u, n => ['fc-vf-spin', 'fc-sb-spin'].includes(String(n.props['className']))).length,
    sweeps: findAll(u, n => /sweep/.test(String(n.props['className'] ?? ''))).length,
    // Where each Raster Scan sits: the stage wearing a spine node, or the data-node / data-check of its cell.
    scans: findAll(u, byCls('fc-mtx')).map(h => {
      const host = h.anc.at(-1)
      if (host?.props['className'] === 'fc-vf-node') return `node:${h.anc.at(-2)?.props['data-node']}`
      return String(h.anc.findLast(a => typeof a.props['data-check'] === 'string' || typeof a.props['data-node'] === 'string')?.props['data-check'] ?? h.anc.findLast(a => typeof a.props['data-node'] === 'string')?.props['data-node'])
    }),
  }
}

describe('rendered sidebar pipeline', () => {
  const cards = [
    c({ id: 'a1', phase: 'implement', title: '[implement] blocked', pr: pr(85), at: 1 }),
    c({ id: 'b1', phase: 'implement', title: '[implement] waiting', pr: pr(88), at: 2 }),
    c({ id: 'f1', phase: 'implement', title: '[implement] fast', pr: pr(84), at: 3 }),
    c({ id: 'f2', phase: 'verify-diff', status: 'running', title: '[verify-diff] fast', pr: pr(84), parents: ['f1'], at: 4 }),
  ]
  const gates = [
    gate({ pr_number: 85, status: 'fail', mechanical_checks: 'fail', counts: counts({ harness_passed: 2 }) }),
    gate({ pr_number: 88, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }),
    gate({ pr_number: 84, blackbox_mode: 'mechanical_only' }),
  ]
  // A pre-rename backend: `deterministic_gates` entries with `local_layer_a` and `layer_a_deterministic`.
  const legacyGates = gates.map(({ mechanical_checks, blackbox_mode, ...g }) => ({ ...g, local_layer_a: mechanical_checks, blackbox_mode: blackbox_mode === 'mechanical_only' ? 'layer_a_deterministic' : blackbox_mode }))
  const render = (meta: Rec = { mechanical_verifications: gates }) => {
    env.queryData = {
      cards: { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], ...meta } } }, isLoading: false, isError: false },
      trail: { data: { decisions: [] }, isLoading: false, isError: false },
    }
    const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
    let tree = expandDisclosures(m, m.render())
    // The Mechanical Verification breakdown lives in the stage's detail strip: select it on each unit.
    const n = findAll(tree, byCls('fc-sb-unit')).length
    for (let i = 0; i < n; i++) tree = selectStage(m, tree, i, 'checks')
    return { tree, units: Object.fromEntries(findAll(tree, byCls('fc-sb-unit')).map(h => [String(h.node.props['data-unit']), readUnit(h.node)])) }
  }

  test('a failing receipt blocks the unit and holds both AI checks', () => {
    const b = must(render().units['pr:acme/api#85'])
    const bc = must(b.checks)
    expect([b.state, b.badge, b.open, b.held]).toEqual(['attention', 'Blocked', 'true', 'fail'])
    // The Signal Spine puts the Mechanical Verification stage (status in `data-status`) between Build and the split.
    expect(b.nodes).toEqual([['build', 'done'], ['checks', null], ['verify', null], ['code', 'held'], ['behavior', 'held'], ['gate', 'pending']])
    // Mechanical Verification is local-only: Harness and Formal, never a CI cell or row.
    expect(bc.rows).toEqual([['harness', 'fail', 'Harness 2/3 : failed'], ['formal', 'pass', 'Formal Passed : passed']])
    // The inline breakdown: the blocking check group starts expanded and carries the `Held` callout.
    expect(bc.breakdown).toEqual([['harness', 'fail', 'true', 'Harness 2/3'], ['formal', 'pass', 'false', 'Formal Check Passed']])
    expect(bc.why).toEqual(['Held AI checks held · Harness failed (2/3 checks passed)', 'status'])
    expect([bc.word, bc.sha]).toEqual(['Blocked', 'Head aaaaaaa'])
    expect(b.aria).toContain('Mechanical Verification Blocked; Code Check Held; Behavior Check Held; Merge Gate Waiting')
  })

  test('a CI pre-gate hold lives on AI Verification: local checks read Passed, one calm hold row, no CI counts', () => {
    const r = render()
    const w = must(r.units['pr:acme/api#88'])
    const wc = must(w.checks)
    expect([w.state, w.badge, w.held, wc.word]).toEqual(['gate_wait', 'Waiting on CI', 'pending', 'Passed'])
    expect(wc.rows).toEqual([['harness', 'pass', 'Harness 3/3 : passed'], ['formal', 'pass', 'Formal Passed : passed']])
    expect(wc.breakdown.map(b => b[0])).toEqual(['harness', 'formal'])
    expect(wc.why).toBeNull()
    const unit = must(find(r.tree, n => n.props['data-unit'] === 'pr:acme/api#88')).node
    const hold = findAll(unit, byCls('fc-vf-hold'))
    expect(hold.map(h => [h.node.props['data-tone'], h.node.props['data-stage'], normText(h.node)])).toEqual([['warn', 'gate', 'Held until CI passes Merge Gate']])
    expect([w.sweeps, w.scans]).toEqual([0, []])
  })

  test('an earned fast-path covers Behavior and the running Verify card and Code cell are the only live cues', () => {
    const f = must(render().units['pr:acme/api#84'])
    const fc = must(f.checks)
    expect([f.state, f.held, fc.fast, fc.word]).toEqual(['running', null, 'true', 'Fast-path'])
    expect(f.nodes).toEqual([['build', 'done'], ['checks', null], ['verify', null], ['code', 'running'], ['behavior', 'fast'], ['gate', 'pending']])
    expect(fc.why).toEqual(['Behavior Check covered by Harness', null])
    expect([f.spinners, f.sweeps, f.scans]).toEqual([0, 0, ['code', 'node:verify']])
  })

  test('a null / invalid Harness status inside a passing mechanical-only receipt fails closed', () => {
    for (const mechanical_checks of [null, 'bogus', { status: 7 }]) {
      const bad = gates.map(g => (g['pr_number'] === 84 ? { ...g, mechanical_checks, local_layer_a: 'pass', ci_gate: { policy: 'auto', required: false, status: 'pass' } } : g))
      const f = must(render({ mechanical_verifications: bad }).units['pr:acme/api#84'])
      const fc = must(f.checks)
      expect([f.held, fc.fast, fc.word]).toEqual(['pending', null, 'Running'])
      expect(f.nodes).toEqual([['build', 'done'], ['checks', null], ['verify', null], ['code', 'running'], ['behavior', 'held'], ['gate', 'pending']])
      expect(fc.rows[0]).toEqual(['harness', 'pending', 'Harness Waiting : waiting'])
      // The pending Harness fallback scans in its cell and on the running Mechanical Verification spine node.
      expect([f.sweeps, f.scans]).toEqual([0, ['harness', 'node:checks', 'code', 'node:verify']])
      expect(fc.breakdown[0]).toEqual(['harness', 'pending', 'true', 'Harness Waiting'])
      expect(fc.why).toEqual(['Held Waiting for the Harness', 'status'])
      const node = must(findAll(render({ mechanical_verifications: bad }).tree, byCls('fc-sb-unit')).find(h => h.node.props['data-unit'] === 'pr:acme/api#84')).node
      const text = strings(node).join('\n')
      expect(text).not.toContain('3/3')
      expect(text).not.toContain('Fast-path')
      expect(text).not.toContain('Covered by Harness')
      expect(text).not.toContain('covered by Harness')
    }
  })

  test('a historical deterministic_gates payload renders exactly like the canonical one', () => {
    const want = render().units
    expect(Object.keys(want)).toHaveLength(3)
    expect(render({ deterministic_gates: legacyGates }).units).toEqual(want)
    expect(render({ mechanical_verifications: [], deterministic_gates: legacyGates }).units).not.toEqual(want)
  })

  test('rendered copy has no internal jargon or raw ids', () => {
    const all = strings(render().tree)
    expect(all.filter(s => FORBIDDEN_COPY.test(s))).toEqual([])
    expect(all.filter(s => /\b[td]_[0-9a-f]{6,}\b/.test(s))).toEqual([])
  })
})

describe('Repositories CI pre-gate', () => {
  const repo = (slug: string, own: string | null, eff: string | null, rigor: string | null = null) => ({
    slug, repo: `acme/${slug}`, path: `/w/${slug}`, default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto',
    max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'auto', effective_design_approval: 'ask',
    default_rigor: rigor, effective_default_rigor: rigor ?? 'standard', gate_verify_on_ci: own, effective_gate_verify_on_ci: eff, models: {},
  })
  const data = {
    repos: [repo('aa', null, 'auto', 'high'), repo('bb', 'always', 'always'), repo('cc', 'never', 'never'), repo('dd', null, null)],
    defaults: { merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: 'auto', design_approval: 'ask', default_rigor: 'standard', gate_verify_on_ci: 'auto' },
  }

  test('the Merge Gate cell, the defaults line and the editor field', () => {
    env.queryData = { repos: { data, isLoading: false, isError: false } }
    const m = mountPage('repositories')
    let tree = m.render()
    expect(normText(get(tree, byAttr('data-field', 'defaults')))).toEndWith(' · rigor standard · CI pre-gate auto')
    const pills = findAll(tree, n => n.props['data-field'] === 'gate_verify_on_ci' && n.type === 'span')
      .map(h => [h.node.props['data-src'], h.node.props['data-pol'] ?? null, normText(h.node), h.node.props['title']])
    // The `CI` label sits in the Merge Gate label column; the value cell carries the policy only.
    expect(pills.map(p => p.slice(0, 3))).toEqual([['inherit', 'auto', 'auto (inherited)'], ['set', 'always', 'always'], ['set', 'never', 'never'], ['inherit', null, '— (inherited)']])
    expect(pills[1]?.[3]).toBe('CI pre-gate always: every PR waits for CI (repository override)')
    fire(find(tree, byAttr('data-action', 'edit-repo')))
    tree = m.render()
    const field = () => get(tree, n => n.props['className'] === 'fc-field' && n.props['data-field'] === 'gate_verify_on_ci', 'CI pre-gate field')
    const sel = () => get(field(), n => n.type === 'select')
    const hint = () => normText(get(field(), byCls('fc-field-hint')))
    const rows = findAll(tree, n => String(n.props['className'] ?? '').startsWith('fc-ed-row '))
      .map(h => [h.node.props['className'], findAll(h.node, byCls('fc-field')).map(x => x.node.props['data-field'])])
    expect(rows[1]).toEqual(['fc-ed-row fc-ed-row--4', ['design_provider', 'design_approval', 'default_rigor', 'gate_verify_on_ci']])
    expect(normText(get(field(), n => n.type === 'label'))).toBe('CI pre-gate')
    expect(findAll(sel(), n => n.type === 'option').map(h => [h.node.props['value'], normText(h.node)]))
      .toEqual([['', 'Inherit (auto)'], ['auto', 'auto'], ['always', 'always'], ['never', 'never']])
    expect(String(sel().props['aria-describedby'])).toEndWith('-gate_verify_on_ci-h')
    expect(hint()).toContain('this repository is high rigor, so its PRs wait')
    expect(hint()).toEndWith('(inherited)')
    const onChange = sel().props['onChange'] as (e: { target: { value: string } }) => void
    onChange({ target: { value: 'never' } })
    tree = m.render()
    expect(normText(get(tree, n => String(n.props['className'] ?? '').includes('fc-ed-msg')))).toBe('1 unsaved change · CI pre-gate')
    expect(hint()).toStartWith('Automated checks run locally only')
  })
})
