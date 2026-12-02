import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import * as C from './constants'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1103, numRuns: 100 } as const

describe('routes, ids and numeric limits', () => {
  test('scalar constants are pinned', () => {
    expect(C.ROUTE_PATH).toBe('/factonio')
    expect(C.PANE_ID).toBe('factonio:pane')
    expect(C.CARDS_POLL_MS).toBe(15000)
    expect(C.LIVE_CHECKS_POLL_MS).toBe(3000)
    expect(C.LIVE_TICK_MS).toBe(1000)
    expect(C.PLUGIN_SETTINGS_ROUTE).toBe('/settings?tab=plugins&plugin=factonio')
    expect(C.REPO_COLS).toBe(7)
    expect(C.TRAIL_LIMIT).toBe(200)
    expect(C.EVIDENCE_MAX_BYTES).toBe(16384)
    expect(C.DH_PAGE).toBe(60)
    expect(C.DH_MAX_LIMIT).toBe(1000)
    expect(C.SHA_SHORT).toBe(12)
    expect(C.HISTORY_LIMIT).toBe(100)
    expect(C.ARCHIVE_DETAIL_MAX).toBe(160)
  })
})

describe('phase glossary and tabs', () => {
  test('phase order and display words', () => {
    expect(C.PHASE_ORDER).toEqual(['define', 'design', 'implement', 'verify', 'watchdog', 'summary'])
    expect(C.PHASE_DISPLAY).toEqual({ implement: 'build', 'verify-diff': 'code check', 'verify-blackbox': 'behavior check' })
    expect(C.WIRE_PHASE_ALIASES).toEqual({ build: 'implement', 'verify-code': 'verify-diff', 'verify-behavior': 'verify-blackbox' })
    expect(C.PAGE_TABS).toEqual(['overview', 'decisions', 'repositories'])
    expect(C.PAGE_TAB_LABELS).toEqual({ overview: 'Overview', decisions: 'Decisions', repositories: 'Repositories' })
  })
  test('phase labels, ranks and duration rows', () => {
    expect(C.PHASE_DURATION_ROWS).toEqual(['define', 'design', 'implement', 'verify-diff', 'verify-blackbox'])
    expect(C.PHASE_LABEL).toEqual({
      define: 'define', design: 'design', implement: 'build', 'verify-diff': 'code check', 'verify-blackbox': 'behavior check', other: 'other',
      build: 'build', 'verify-code': 'code check', 'verify-behavior': 'behavior check'
    })
    expect(C.PHASE_RANK).toEqual({ define: 0, design: 1, implement: 2, 'verify-diff': 3, 'verify-blackbox': 4, other: 5 })
    expect(C.WS_RANK).toEqual({ attention: 0, active: 1, completed: 2 })
    expect(C.HIST_KIND).toEqual({ implement: 'BUILD', 'verify-diff': 'CODE', 'verify-blackbox': 'BEHAVIOR' })
    expect(C.HIST_NAME).toEqual({ implement: 'Build', 'verify-diff': 'Code Check', 'verify-blackbox': 'Behavior Check' })
    expect(C.WS_GLYPH).toEqual({ attention: 'attention', active: 'running', completed: 'check' })
    expect(C.WS_TONE).toEqual({ attention: 'attention', active: 'running', completed: 'done' })
  })
  test('every canonical wire phase labels like its legacy phase', () => {
    for (const [canon, legacy] of Object.entries(C.WIRE_PHASE_ALIASES)) expect(C.PHASE_LABEL[canon]).toBe(C.PHASE_LABEL[legacy]!)
  })
  test('property: every duration row has a label and a strictly increasing rank', () => {
    fc.assert(fc.property(fc.integer({ min: 1, max: C.PHASE_DURATION_ROWS.length - 1 }), i => {
      const a = C.PHASE_DURATION_ROWS[i - 1] ?? ''
      const b = C.PHASE_DURATION_ROWS[i] ?? ''
      expect(typeof C.PHASE_LABEL[b]).toBe('string')
      expect((C.PHASE_RANK[a] ?? -1) < (C.PHASE_RANK[b] ?? -1)).toBe(true)
    }), FC)
  })
})

describe('repository editor', () => {
  test('policy and design options', () => {
    expect(C.MERGE_POLICY_OPTIONS).toEqual(['auto', 'ask'])
    expect(C.PUBLISH_POLICY_OPTIONS).toEqual(['auto', 'ask'])
    expect(C.POLICY_TITLES).toEqual({
      merge_policy: { ask: 'ask: waits for your approval to merge', auto: 'auto: merges automatically' },
      publish_policy: { ask: 'ask: waits for your approval to publish', auto: 'auto: publishes automatically' }
    })
    expect(C.DESIGN_PROVIDER_OPTIONS).toEqual(['hermes', 'claude-design', 'off'])
    expect(C.DESIGN_APPROVAL_OPTIONS).toEqual(['ask', 'auto'])
  })
  test('rigor, field order/labels and CI pre-gate', () => {
    expect(C.RIGOR_OPTIONS).toEqual([['standard', 'Standard'], ['high', 'High (multi-vendor panel)']])
    expect(C.RIGOR_HINT).toEqual({
      standard: 'Single cross-model code check + behavior check.',
      high: 'Multi-vendor panel: needs ≥2 verify models from distinct vendor families; fails closed on disagreement.'
    })
    expect(C.REPO_FIELD_ORDER).toEqual(['default_branch', 'merge_policy', 'merge_method', 'publish_policy', 'max_fix_rounds', 'design_provider', 'design_approval', 'default_rigor', 'gate_verify_on_ci', 'generated_rebuild_command'])
    expect(C.REPO_FIELD_LABELS).toEqual({
      default_branch: 'default branch', merge_policy: 'merge policy', merge_method: 'merge method', publish_policy: 'publish policy', max_fix_rounds: 'max retries',
      design_provider: 'design provider', design_approval: 'design approval', default_rigor: 'rigor', gate_verify_on_ci: 'CI pre-gate',
      generated_rebuild_command: 'rebuild command'
    })
    expect(C.CI_PREGATE_OPTIONS).toEqual(['auto', 'always', 'never'])
    expect(C.MERGE_METHOD_OPTIONS).toEqual(['squash', 'merge', 'rebase'])
    expect(C.MERGE_METHOD_HINT).toEqual({
      squash: 'Squash combines the PR into one commit on the base branch.',
      merge: 'Merge keeps every PR commit behind a merge commit.',
      rebase: 'Rebase replays each PR commit onto the base branch.'
    })
    expect(C.CI_PREGATE_TITLES).toEqual({
      auto: 'auto: high-rigor PRs wait for GitHub CI',
      always: 'always: every PR waits for GitHub CI',
      never: 'never: automated checks run locally only'
    })
  })
})

describe('decision trail', () => {
  test('phase order and optgroups', () => {
    expect(C.TRAIL_PHASE_ORDER).toEqual(['define', 'design', 'implement', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog'])
    expect(C.TRAIL_PHASE_OPTGROUPS).toEqual([
      ['Delivery', ['define', 'design', 'implement', 'verify', 'publish', 'gate', 'merge']],
      ['Factory', ['intake', 'harness', 'eval']],
      ['Signals', ['escape', 'watchdog']]
    ])
    expect(C.TRAIL_PHASE_OPTGROUPS.flatMap(([, ps]) => ps)).toEqual(C.TRAIL_PHASE_ORDER)
    expect(C.HUMAN_DECISION_PHASES).toEqual([...C.TRAIL_PHASE_ORDER, 'retro'])
  })
  test('tones', () => {
    expect(C.TRAIL_TONE).toEqual({
      merged: 'ok', pass: 'ok', approved: 'ok', ready: 'ok', published: 'ok',
      synthesized: 'ok', verified_fix: 'ok', decided: 'ok', clean: 'ok',
      fail: 'bad', reject: 'bad', stalled: 'bad', dead_worker: 'bad', blocked: 'bad', refused: 'bad', error: 'bad',
      stop_the_line: 'bad', fix_incomplete: 'bad', no_winner: 'bad', proof_failed: 'bad', product_regression: 'bad',
      inconclusive: 'warn', pending: 'warn', pivot: 'warn', escape: 'warn',
      flaky: 'warn', not_reproduced: 'warn', tie: 'warn', harness_gap: 'warn', doc_drift: 'warn',
      spawned: 'info', recorded: 'info', queued: 'info',
      actionable: 'info', no_action: 'info', superseded: 'info', abandoned: 'warn', archived: 'info'
    })
    expect(C.TRAIL_SB_TONE).toEqual({ ok: 'pass', bad: 'reject', warn: 'warn', info: 'info' })
  })
  test('sets of results and evidence keys', () => {
    expect([...C.TRAIL_KNOWN_EVIDENCE]).toEqual(['pr_number', 'head_sha', 'patch_id', 'tests_passed', 'tests_failed', 'escaped_from', 'side_effect_age_s', 'worker_pid', 'card_id', 'branch', 'base_branch', 'draft'])
    expect([...C.ROUTINE_DECISIONS]).toEqual(['pr_gate', 'bootstrap_verify'])
    expect([...C.ROUTINE_KEEP_RESULTS]).toEqual(['proof_failed', 'product_regression', 'error', 'refused', 'escalated'])
    expect([...C.ATTENTION_RESULTS]).toEqual(['fail', 'reject', 'blocked', 'escalated', 'needs_input', 'inconclusive', 'conflict', 'proof_failed', 'refused', 'error', 'stalled', 'dead_worker', 'stop_the_line', 'product_regression', 'changes_requested', 'fix_incomplete'])
    expect([...C.ATTENTION_IMPORTANCE_RESULTS]).toEqual(['fail', 'reject', 'product_regression', 'refused', 'proof_failed', 'stalled', 'inconclusive'])
    expect(C.ROUTINE_DECISIONS.has('')).toBe(false)
  })
  test('audit kinds, presets and ranges', () => {
    expect(C.AUDIT_KINDS).toEqual(['gate_loosening', 'unclosed_escalation', 'weak_evidence', 'missing_evidence'])
    expect(C.AUDIT_KIND_LABEL).toEqual({ gate_loosening: 'gate loosening', missing_evidence: 'missing evidence', weak_evidence: 'weak evidence', unclosed_escalation: 'unclosed escalation' })
    expect(C.AUDIT_SEVERITY).toEqual({ gate_loosening: 'high', unclosed_escalation: 'medium', weak_evidence: 'medium', missing_evidence: 'low' })
    expect(C.SIGNAL_PRESETS).toEqual([['key', 'Key Decisions'], ['attention', 'Flagged'], ['all', 'All']])
    expect(C.DECISION_PRESETS).toEqual(['approve_design', 'request_design_revision', 'override_gate', 'accept_risk', 'start_workstream'])
    expect(C.RANGES).toEqual(['1d', '3d', '7d', '30d', '90d', 'all'])
    expect(C.RANGE_LABEL).toEqual({ '1d': 'Last 24 hours', '3d': 'Last 3 days', '7d': 'Last 7 days', '30d': 'Last 30 days', '90d': 'Last 90 days', all: 'All time' })
    for (const r of C.RANGES) expect(C.RANGE_LABEL[r]?.length ?? 0).toBeGreaterThan(0)
  })
})

describe('TENANT_SLUG_RE', () => {
  test('accepts alnum-led slugs of 1..128 chars', () => {
    for (const s of ['a', 'Z', '0', '9', 'A9', 'a.b_c-d', 'repo-1.x', `a${'b'.repeat(127)}`, `Z${'-'.repeat(127)}`]) expect(C.TENANT_SLUG_RE.test(s)).toBe(true)
  })
  test('rejects empty, bad leading char, bad inner char and over-length', () => {
    const bad = ['', ' ', '-a', '.a', '_a', 'a b', ' a', 'a ', 'a/b', 'xa!', '!a', 'é', 'aé', `a${'b'.repeat(128)}`, 'a\n', '\na']
    for (const s of bad) expect(C.TENANT_SLUG_RE.test(s)).toBe(false)
  })
  test('property: matches exactly the documented grammar', () => {
    const ch = fc.constantFrom('a', 'Z', '5', '.', '_', '-', ' ', '/', 'é', '!')
    fc.assert(fc.property(fc.array(ch, { maxLength: 6 }), xs => {
      const s = xs.join('')
      const ok = s.length >= 1 && /[A-Za-z0-9]/.test(s[0] ?? '') && [...s].every(c => 'aZ5._-'.includes(c))
      expect(C.TENANT_SLUG_RE.test(s)).toBe(ok)
    }), FC)
  })
})

describe('metrics, filters and modes', () => {
  test('sets and filters', () => {
    expect([...C.QUEUED]).toEqual(['ready', 'todo', 'review'])
    expect([...C.REJECT_VERDICTS]).toEqual(['reject', 'fail', 'block', 'changes_requested'])
    expect(C.SCOPES).toEqual(['thread', 'all'])
    expect(C.STATUS_FILTERS).toEqual(['all', 'active', 'attention', 'done'])
    expect(C.PHASE_FILTERS).toEqual(['all', 'define', 'design', 'implement', 'verify'])
    expect(C.STATUS_TILES).toEqual([['all', 'All', 'All cards in scope'], ['active', 'Active', 'Running, queued and in review'], ['attention', 'Needs action', 'Active blockers and human actions'], ['done', 'Done', 'Cleanly completed']])
    expect(C.PHASE_OPTIONS).toEqual([['all', 'All phases'], ['define', 'Define'], ['design', 'Design'], ['implement', 'Build'], ['verify', 'Verify']])
  })
  test('workstream modes', () => {
    expect([...C.WORKSTREAM_KINDS]).toEqual(['feature', 'bug', 'quick', 'refactor', 'perf', 'investigate'])
    expect([...C.BADGED_MODES]).toEqual(['refactor', 'perf', 'investigate'])
    expect(C.MODE_GLYPH).toEqual({ perf: 'trend', refactor: 'retry', investigate: 'eye' })
    expect(C.MODE_TITLE).toEqual({
      perf: 'Performance mode: benchmark checklist contract',
      refactor: 'Refactor mode: behaviour-preservation contract',
      investigate: 'Investigate mode · read-only: workers may not change the repository'
    })
  })
})
