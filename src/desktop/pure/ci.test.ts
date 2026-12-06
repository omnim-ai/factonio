import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import type { Card, ChangeGateSnapshot, GateCell, GateCheckRow, Unit, UnitChecks, UnitMergeGate } from '../types/domain'
import {
  WITHHELD_CHECK, deriveBranchCell, deriveCiCell, deriveGatePill, derivePreVerifyHold, deriveReviewsCell, formatFreshness, fullSha, gateAttentionFallback,
  isGateUrgent, isLegacyGateMeta, isSnapshotOutdated, latestBuildAt, pickSnapshot, refreshFailure, refreshGatePath, resolveUnitMergeGate, sanitizeCheckName,
  shouldApplyRefreshResponse, sortGateChecks, unitChangeRef, unitHeadSha
} from './ci'
import type { GateUnitInput } from './ci'
import { HOST_PATH_RE, isHostPathValue } from './barrier'
import { partitionWorkstreamUnits, unitAria, withUnitGate } from './workstreams'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 2204, numRuns: 150 } as const

const HEAD = 'a'.repeat(40)
const OLD = 'b'.repeat(40)
const T = '2027-01-01T00:10:00Z'
const T_MS = Date.parse(T)
const T0 = { startedAt: null, durationS: null }

type Rec = Record<string, unknown>
const row = (status: string, extra: Partial<GateCheckRow> = {}): GateCheckRow => ({ name: status, status, optional: false, durationS: null, ...extra })
const snap = (extra: Rec = {}): ChangeGateSnapshot => ({
  repo: 'acme/api', repo_slug: 'acme-api', forge: 'github', forge_label: 'GitHub', change_id: 7, change_ref: '#7', url: 'https://github.com/acme/api/pull/7',
  state: 'open', head_sha: HEAD, ok: true, error_kind: null, has_required_checks: true,
  ci: { checks: [{ name: 'lint', status: 'pass', optional: false, duration_s: 30 }, { name: 'unit', status: 'pass', optional: false, duration_s: 90 }] },
  reviews: { approved: true, unresolved_threads: 0, approval_gates: [], clear_confirmed: true },
  branch: { mergeable: true, conflicts: false, behind: false, draft: false },
  blocker_category: null, ready_to_merge: true, checked_at: T, last_ok_at: T, source: 'background_refresh', ...extra
} as ChangeGateSnapshot)
const card = (extra: Rec = {}): Card => ({ id: 'b1', phase: 'build', status: 'done', created_at: T_MS / 1000 - 600, pr: { repo: 'acme/api', number: 7, head_sha: HEAD }, change: { forge: 'github', change_id: 7, url: 'https://github.com/acme/api/pull/7' }, ...extra } as Card)
const checks = (over: Partial<UnitChecks> = {}): UnitChecks => ({
  status: 'pass', live: false, fastPath: false, blocked: false, localFailed: false, ...T0,
  harness: { state: 'pass', n: '3/3', ...T0 }, formal: { state: 'pass', ...T0 }, ci: { state: 'pass', n: '2/2', policy: null, ...T0 },
  hooks: [], lead: null, reason: null, decisionId: null, headSha: HEAD, ...over
})
const unit = (over: Partial<GateUnitInput> = {}): GateUnitInput => ({ kind: 'pr', number: 7, repo: 'acme/api', url: 'https://github.com/acme/api/pull/7', merged: false, cards: [card()], checks: null, flow: { diff: 'done', bb: 'done' }, ...over })
const gate = (snaps: unknown = [snap()], over: Partial<GateUnitInput> = {}, legacy = false) => resolveUnitMergeGate(unit(over), snaps, legacy)
const must = <V>(v: V | null | undefined): V => {
  if (v == null) throw new Error('expected a value')
  return v
}
const states = (g: UnitMergeGate) => [g.ci.state, g.reviews.state, g.branch.state]

describe('fullSha / sanitizeCheckName', () => {
  test('only a full 40 / 64-char hex commit survives, lower-cased', () => {
    expect(fullSha(HEAD)).toBe(HEAD)
    expect(fullSha('C'.repeat(64))).toBe('c'.repeat(64))
    for (const bad of ['a'.repeat(7), 'a'.repeat(39), 'a'.repeat(41), 'g'.repeat(40), ` ${HEAD}`, null, 40]) expect(fullSha(bad)).toBeNull()
  })
  test('public check names pass through; anything unsafe is withheld, never dropped', () => {
    expect(sanitizeCheckName('unit tests (py3.12)')).toBe('unit tests (py3.12)')
    expect(sanitizeCheckName('x'.repeat(200))).toBe('x'.repeat(200))
    for (const ok of ['ci / lint', 'pages:preview', 'build:image', 'a/b', 'e2e:desktop']) expect(sanitizeCheckName(ok)).toBe(ok)
    for (const bad of ['x'.repeat(201), ' lint', 'lint ', '', '   ', 'a\u0000b', 'a\u001bb', 'a\u007fb', 'holdout/s1.md', 7, null, undefined]) expect(sanitizeCheckName(bad)).toBe(WITHHELD_CHECK)
    for (const path of ['/home/me/x', 'run /tmp/x', 'cfg=/etc', '~/x', 'C:\\x', 'D:/x', 'a\\b', '../up', 'my .hermes dir', 'HERMES_HOME', 'hermes-home', 'plugin-data', 'x:(/y', "'/z"]) expect(sanitizeCheckName(path)).toBe(WITHHELD_CHECK)
  })
  test('check names keep the broader HOST_PATH_RE (now in barrier.ts) than evidence values', () => {
    for (const s of ['...', 'a..b', 'GET /cards', 'a\\b']) expect([sanitizeCheckName(s), isHostPathValue(s), HOST_PATH_RE.test(s)]).toEqual([WITHHELD_CHECK, false, true])
  })
})

describe('sortGateChecks', () => {
  test('failed → running → queued → passed → skipped, stable, barrier-safe and fail-closed', () => {
    const raw = [
      { name: 'p1', status: 'pass', duration_s: 3 }, { name: 's1', status: 'skipped' }, { name: 'q1', status: 'queued', optional: true },
      { name: 'r1', status: 'running', duration_s: -1 }, { name: 'f1', status: 'fail', optional: 'true' }, { name: 'p2', status: 'pass' },
      { name: 'x', status: 'toString' }, { name: 'y', status: 'pending' }, null, 'fail', ['fail'], { name: 'holdout/x', status: 'fail', url: 'https://x' }
    ]
    expect(sortGateChecks(raw)).toEqual([
      { name: 'f1', status: 'fail', optional: false, durationS: null }, { name: WITHHELD_CHECK, status: 'fail', optional: false, durationS: null },
      { name: 'r1', status: 'running', optional: false, durationS: null }, { name: 'q1', status: 'queued', optional: true, durationS: null },
      { name: 'p1', status: 'pass', optional: false, durationS: 3 }, { name: 'p2', status: 'pass', optional: false, durationS: null },
      { name: 's1', status: 'skipped', optional: false, durationS: null }
    ])
    expect(sortGateChecks(null)).toEqual([])
    expect(sortGateChecks({ 0: { name: 'a', status: 'pass' } })).toEqual([])
  })
  test('property: rows are rank-ordered, never longer than the input, and carry no URL or log', () => {
    const status = fc.constantFrom('pass', 'fail', 'running', 'queued', 'skipped', 'pending', 'bogus')
    const rank = ['fail', 'running', 'queued', 'pass', 'skipped']
    fc.assert(fc.property(fc.array(fc.record({ name: fc.string(), status, optional: fc.boolean(), url: fc.string() })), raw => {
      const rows = sortGateChecks(raw)
      expect(rows.length).toBeLessThanOrEqual(raw.length)
      for (let i = 1; i < rows.length; i++) expect(rank.indexOf(rows[i - 1]!.status)).toBeLessThanOrEqual(rank.indexOf(rows[i]!.status))
      for (const r of rows) expect(Object.keys(r)).toEqual(['name', 'status', 'optional', 'durationS'])
    }), FC)
  })
})

describe('unit head and Build generation', () => {
  test('unitHeadSha: the newest card carrying a full head SHA (ties: the later card)', () => {
    expect(unitHeadSha([card({ created_at: 1, pr: { head_sha: OLD } }), card({ created_at: 2, pr: { head_sha: HEAD.toUpperCase() } })])).toBe(HEAD)
    expect(unitHeadSha([card({ created_at: 2, pr: { head_sha: HEAD } }), card({ created_at: 1, pr: { head_sha: OLD } })])).toBe(HEAD)
    expect(unitHeadSha([card({ created_at: 2, pr: { head_sha: OLD } }), card({ created_at: 2, pr: { head_sha: HEAD } })])).toBe(HEAD)
    expect(unitHeadSha([card({ created_at: 1, pr: { head_sha: HEAD } }), card({ created_at: 9, pr: { head_sha: 'abc1234' } })])).toBe(HEAD)
    expect(unitHeadSha([card({ created_at: undefined, pr: { head_sha: OLD } }), card({ created_at: 0, pr: { head_sha: HEAD } })])).toBe(HEAD)
    expect(unitHeadSha([null, 'x', card({ pr: null })])).toBeNull()
    expect(unitHeadSha('cards')).toBeNull()
  })
  test('latestBuildAt: the newest Build start (started_at, else created_at); Verify cards never count', () => {
    expect(latestBuildAt([card({ created_at: 5 }), card({ phase: 'implement', created_at: 9, started_at: 12 }), card({ phase: 'verify-code', created_at: 99 })])).toBe(12)
    expect(latestBuildAt([card({ created_at: 9, started_at: null }), card({ created_at: 3 })])).toBe(9)
    expect(latestBuildAt([card({ created_at: 'x' }), card({ phase: 'verify-behavior', created_at: 4 })])).toBeNull()
    expect(latestBuildAt(null)).toBeNull()
  })
  test('isSnapshotOutdated: full-SHA mismatch, an unpinned snapshot or Unit head, or a Build newer than checked_at', () => {
    const buildBefore = T_MS / 1000 - 1
    expect(isSnapshotOutdated(snap(), HEAD, buildBefore)).toBe(false)
    expect(isSnapshotOutdated(snap(), HEAD, T_MS / 1000)).toBe(false)
    for (const head of [null, HEAD.slice(0, 7), '']) expect(isSnapshotOutdated(snap(), head, null)).toBe(true)
    expect(isSnapshotOutdated(snap({ head_sha: HEAD.toUpperCase() }), HEAD, null)).toBe(false)
    expect(isSnapshotOutdated(snap(), OLD, null)).toBe(true)
    expect(isSnapshotOutdated(snap({ head_sha: HEAD.slice(0, 7) }), HEAD, null)).toBe(true)
    expect(isSnapshotOutdated(snap({ head_sha: null }), null, null)).toBe(true)
    expect(isSnapshotOutdated(snap(), HEAD, T_MS / 1000 + 1)).toBe(true)
    expect(isSnapshotOutdated(snap({ checked_at: 'nope' }), HEAD, buildBefore)).toBe(true)
    expect(isSnapshotOutdated(snap({ checked_at: 'nope' }), HEAD, null)).toBe(false)
  })
})

describe('deriveCiCell', () => {
  const ci = (rows: GateCheckRow[], extra: Rec = {}) => deriveCiCell(snap(extra), rows, '#7')
  test('no counted checks: No checks only when none are required, else fail-closed Waiting', () => {
    expect(ci([], { has_required_checks: false })).toEqual({ key: 'ci', label: 'CI', state: 'none', value: 'No checks', detail: 'No checks', sub: 'This repository reports no CI checks for #7. The gate does not wait on CI.', durationS: null })
    for (const req of [true, null, undefined]) expect(ci([], { has_required_checks: req })).toMatchObject({ state: 'pending', value: 'Waiting', sub: 'Required checks have not reported for this head yet.' })
    expect(ci([row('skipped'), row('skipped')], { has_required_checks: false }).state).toBe('none')
    expect(ci([row('skipped')], { has_required_checks: null }).state).toBe('pending')
  })
  test('failed, running, waiting and passed read over counted (non-skipped) checks only', () => {
    expect(ci([row('fail', { durationS: 245 }), row('fail', { durationS: 3 }), row('pass', { durationS: 400 }), row('skipped', { durationS: 999 })])).toEqual({ key: 'ci', label: 'CI', state: 'fail', value: '2 failed', detail: '2 of 3 failed', sub: null, durationS: 400 })
    expect(ci([row('running'), row('queued'), row('pass'), row('skipped')])).toMatchObject({ state: 'running', value: 'Running 1/3', detail: 'Running 1/3' })
    expect(ci([row('queued'), row('pass')])).toMatchObject({ state: 'pending', value: 'Waiting 1/2' })
    expect(ci([row('pass'), row('pass'), row('skipped')])).toMatchObject({ state: 'pass', value: 'Passed 2/2', durationS: null })
    expect(ci([row('pass')], { ci: { head_rollup_state: 'EXPECTED' } })).toMatchObject({ state: 'pending', value: 'Waiting 1/1' })
    expect(ci([row('pass')], { ci: { head_rollup_state: 'PENDING' } }).state).toBe('pending')
    expect(ci([row('pass')], { ci: { head_rollup_state: 'SUCCESS' } }).state).toBe('pass')
  })
  test('a truncated check list never reads a count unless a kept check failed: amber Incomplete', () => {
    const cut = { ci: { checks_truncated: true } }
    const incomplete = { key: 'ci' as const, label: 'CI', state: 'unknown', value: 'Incomplete', detail: 'Incomplete', sub: 'The forge reported more checks than were kept; the rest are unknown, so CI cannot read as passed.' }
    expect(ci([row('pass', { durationS: 7 }), row('pass'), row('skipped')], cut)).toEqual({ ...incomplete, durationS: 7 })
    for (const rows of [[row('running'), row('pass')], [row('queued')], [row('fail', { optional: true }), row('pass')], [], [row('skipped')]]) {
      expect(ci(rows, { ...cut, has_required_checks: false })).toMatchObject(incomplete)
    }
    expect(ci([row('pass'), row('fail')], cut)).toMatchObject({ state: 'fail', value: '1 failed', detail: '1 of 2 failed' })
    for (const flag of [false, 'true', 1, null]) expect(ci([row('pass')], { ci: { checks_truncated: flag } })).toMatchObject({ state: 'pass', value: 'Passed 1/1' })
    expect(ci([], { ci: { checks_truncated: false }, has_required_checks: false }).state).toBe('none')
    const g = must(gate([snap({ ci: { checks: [{ name: 'lint', status: 'pass' }], checks_truncated: true } })]))
    expect([g.ci.state, g.ci.value, g.pill, g.tone, g.truncated]).toEqual(['unknown', 'Incomplete', 'Waiting', 'warn', true])
  })
  test('an optional failure is listed but never fails CI', () => {
    expect(ci([row('fail', { optional: true }), row('pass')])).toMatchObject({ state: 'pass', value: 'Passed 1/2' })
    expect(ci([row('fail', { optional: true }), row('fail'), row('pass')])).toMatchObject({ state: 'fail', value: '1 failed', detail: '1 of 3 failed' })
  })
  test('property: skipped checks never enter the ratio; no counted checks is never green', () => {
    const st = fc.constantFrom('pass', 'fail', 'running', 'queued', 'skipped')
    fc.assert(fc.property(fc.array(st), fc.constantFrom(true, false, null), (sts, req) => {
      const rows = sts.map(s => row(s))
      const cellNow = ci(rows, { has_required_checks: req })
      const counted = sts.filter(s => s !== 'skipped').length
      if (!counted) expect(cellNow.state).toBe(req === false ? 'none' : 'pending')
      if (counted && cellNow.state !== 'fail') expect(cellNow.value.endsWith(`/${counted}`)).toBe(true)
      expect(cellNow.value).not.toMatch(/0\/0|Skipped/)
    }), FC)
  })
})

describe('deriveReviewsCell / deriveBranchCell', () => {
  test('Reviews: open threads block, approvals need a human, unqueried reads Not checked', () => {
    expect(deriveReviewsCell({ unresolved_threads: 2 })).toMatchObject({ key: 'reviews', label: 'Reviews', state: 'fail', value: '2 open threads' })
    expect(deriveReviewsCell({ unresolved_threads: 1, approved: true }).value).toBe('1 open thread')
    expect(deriveReviewsCell({ approval_gates: ['Security'] })).toMatchObject({ state: 'warn', value: 'Approval needed' })
    expect(deriveReviewsCell({ approved: false, unresolved_threads: 0 })).toMatchObject({ state: 'warn', value: 'Approval needed' })
    expect(deriveReviewsCell({ approved: true, unresolved_threads: 0 })).toMatchObject({ state: 'pass', value: 'Approved', sub: 'Approved; no unresolved review threads.' })
    expect(deriveReviewsCell({ approved: true, unresolved_threads: 0, threads_truncated: true }).state).toBe('unchecked')
    expect(deriveReviewsCell({ approved: true, unresolved_threads: null }).state).toBe('unchecked')
    expect(deriveReviewsCell({ approved: null, clear_confirmed: true })).toMatchObject({ state: 'pass', value: 'Clear', sub: 'No unresolved review threads; no approval required.' })
    for (const raw of [{}, null, { unresolved_threads: -1 }, { unresolved_threads: 1.5 }, { clear_confirmed: 'true' }, { approved: 'true', unresolved_threads: 0 }]) {
      expect(deriveReviewsCell(raw)).toEqual({ key: 'reviews', label: 'Reviews', state: 'unchecked', value: 'Not checked', detail: 'Not checked', sub: null, durationS: null })
    }
  })
  test('Branch: conflicts block, draft or behind need a human, unqueried reads Not checked', () => {
    expect(deriveBranchCell({ conflicts: true, mergeable: true })).toMatchObject({ key: 'branch', label: 'Branch', state: 'fail', value: 'Conflicts' })
    expect(deriveBranchCell({ mergeable: false }).value).toBe('Conflicts')
    expect(deriveBranchCell({ mergeable: true, draft: true, behind: true })).toMatchObject({ state: 'warn', value: 'Draft' })
    expect(deriveBranchCell({ mergeable: true, behind: true })).toMatchObject({ state: 'warn', value: 'Behind' })
    expect(deriveBranchCell({ mergeable: true, behind: false })).toMatchObject({ state: 'pass', value: 'Up to date', sub: 'No conflicts with the base branch.' })
    expect(deriveBranchCell({ mergeable: true, behind: null })).toMatchObject({ state: 'pass', value: 'No conflicts', sub: null })
    for (const raw of [{}, null, { mergeable: null, behind: false }, { mergeable: 'true' }]) expect(deriveBranchCell(raw)).toMatchObject({ state: 'unchecked', value: 'Not checked' })
  })
})

describe('deriveGatePill', () => {
  const c = (key: GateCell['key'], state: string) => ({ key, label: key, state, value: state, detail: state, sub: null, durationS: null })
  const cells = (ci: string, reviews = 'pass', branch = 'pass') => [c('ci', ci), c('reviews', reviews), c('branch', branch)]
  const done = { diff: 'done', bb: 'done' }
  test('Ready only with CI clear, AI checks passed and the forge confirming readiness with no blocker', () => {
    expect(deriveGatePill(cells('pass'), done, snap())).toEqual({ pill: 'Ready', tone: 'ok' })
    expect(deriveGatePill(cells('none'), { diff: 'done', bb: 'fast' }, snap())).toEqual({ pill: 'Ready', tone: 'ok' })
    expect(deriveGatePill(cells('pass', 'unchecked', 'unchecked'), done, snap())).toEqual({ pill: 'Ready', tone: 'ok' })
    expect(deriveGatePill(cells('pass'), done, snap({ ready_to_merge: false }))).toEqual({ pill: 'Waiting', tone: 'wait' })
    expect(deriveGatePill(cells('pass'), done, snap({ ready_to_merge: 'true' }))).toEqual({ pill: 'Waiting', tone: 'wait' })
    expect(deriveGatePill(cells('pass'), done, snap({ blocker_category: 'human_approval' }))).toEqual({ pill: 'Waiting', tone: 'wait' })
    expect(deriveGatePill(cells('pass'), done, null)).toEqual({ pill: 'Waiting', tone: 'wait' })
    expect(deriveGatePill(cells('pass'), { diff: 'done', bb: 'running' }, snap())).toEqual({ pill: 'Waiting', tone: 'wait' })
    expect(deriveGatePill(cells('pass'), { diff: 'held', bb: 'done' }, snap())).toEqual({ pill: 'Waiting', tone: 'wait' })
    for (const s of ['outdated', 'pending', 'unchecked', 'skipped']) expect(deriveGatePill(cells(s), done, snap()).pill).toBe('Waiting')
  })
  test('Blocked on any failing cell; amber on Outdated, Unknown or a human-needed cell; blue only while CI runs', () => {
    for (const cs of [cells('fail'), cells('pass', 'fail'), cells('pass', 'pass', 'fail'), cells('unknown', 'fail')]) expect(deriveGatePill(cs, done, snap())).toEqual({ pill: 'Blocked', tone: 'bad' })
    expect(deriveGatePill(cells('unknown', 'unknown', 'unknown'), done, snap())).toEqual({ pill: 'Waiting', tone: 'warn' })
    expect(deriveGatePill(cells('pass', 'warn'), done, snap())).toEqual({ pill: 'Waiting', tone: 'warn' })
    expect(deriveGatePill(cells('pass', 'pass', 'warn'), done, snap())).toEqual({ pill: 'Waiting', tone: 'warn' })
    expect(deriveGatePill(cells('outdated'), done, snap())).toEqual({ pill: 'Waiting', tone: 'warn' })
    expect(deriveGatePill(cells('outdated', 'unchecked', 'unchecked'), done, null)).toEqual({ pill: 'Waiting', tone: 'warn' })
    expect(deriveGatePill(cells('running'), done, snap())).toEqual({ pill: 'Waiting', tone: 'run' })
    expect(deriveGatePill(cells('pending'), done, snap())).toEqual({ pill: 'Waiting', tone: 'wait' })
  })
})

describe('derivePreVerifyHold', () => {
  const held = { diff: 'held', bb: 'held' }
  const ciHold = (state: string, over: Partial<UnitChecks> = {}) => checks({ status: state === 'fail' ? 'fail' : 'pending', blocked: true, ci: { state, n: null, policy: 'always', ...T0 }, ...over })
  test('one row only while AI checks are held by the CI pre-gate alone', () => {
    expect(derivePreVerifyHold(held, ciHold('pending'))).toEqual({ tone: 'warn', text: 'Held until CI passes' })
    expect(derivePreVerifyHold({ diff: 'held', bb: 'pending' }, ciHold('pending'))).toEqual({ tone: 'warn', text: 'Held until CI passes' })
    expect(derivePreVerifyHold({ diff: 'pending', bb: 'held' }, ciHold('fail'))).toEqual({ tone: 'bad', text: 'Held · CI failed' })
    expect(derivePreVerifyHold({ diff: 'running', bb: 'queued' }, ciHold('pending'))).toBeNull()
    expect(derivePreVerifyHold(held, ciHold('pending', { ci: { state: 'pending', n: null, policy: null, ...T0 } }))).toBeNull()
    expect(derivePreVerifyHold(held, ciHold('pending', { harness: { state: 'fail', n: null, ...T0 } }))).toBeNull()
    expect(derivePreVerifyHold(held, ciHold('fail', { formal: { state: 'pending', ...T0 } }))).toBeNull()
    expect(derivePreVerifyHold(held, ciHold('pending', { blocked: false }))).toBeNull()
    expect(derivePreVerifyHold(held, null)).toBeNull()
    expect(derivePreVerifyHold(held, undefined)).toBeNull()
  })
})

describe('formatFreshness', () => {
  const g = (checkedAt: string | null, unreachable = false, lastOkAt: string | null = checkedAt) => ({ checkedAt, unreachable, lastOkAt })
  test('Checked just now / Checked <age> ago at each unit boundary', () => {
    const at = (s: number) => formatFreshness(g(T), T_MS + s * 1000).text
    expect([at(-5), at(0), at(9), at(10), at(59), at(60), at(3599), at(3600), at(86399), at(86400)]).toEqual([
      'Checked just now', 'Checked just now', 'Checked just now', 'Checked 10s ago', 'Checked 59s ago', 'Checked 1m ago', 'Checked 59m ago', 'Checked 1h ago', 'Checked 23h ago', 'Checked 1d ago'
    ])
    expect(formatFreshness(g(T), T_MS).tone).toBeNull()
    expect(formatFreshness(g(null), T_MS)).toEqual({ text: 'Not checked yet', tone: null })
  })
  test('an unreachable forge or a failed Refresh reads amber Last checked <age>', () => {
    const earlier = '2027-01-01T00:00:00Z'
    expect(formatFreshness(g(T, true, earlier), T_MS)).toEqual({ text: 'Last checked 10m ago', tone: 'warn' })
    expect(formatFreshness(g(T, true, null), T_MS)).toEqual({ text: 'Not checked yet', tone: 'warn' })
    expect(formatFreshness(g(T, false, earlier), T_MS + 5000, true)).toEqual({ text: 'Last checked 5s ago', tone: 'warn' })
  })
})

describe('gateAttentionFallback / isGateUrgent / isLegacyGateMeta', () => {
  test('CI failed names the first two required failures; an unreachable forge names the forge', () => {
    const failing = must(gate([snap({ ci: { checks: [{ name: 'opt', status: 'fail', optional: true }, { name: 'unit tests (py3.12)', status: 'fail' }, { name: 'desktop-mutation', status: 'fail' }, { name: 'third', status: 'fail' }] } })]))
    expect(gateAttentionFallback(failing)).toBe('Merge Gate · CI failed: unit tests (py3.12), desktop-mutation')
    expect(gateAttentionFallback({ ...failing, checks: [] })).toBe('Merge Gate · CI failed')
    expect(gateAttentionFallback(must(gate([snap({ ok: false, forge: 'gitlab' })])))).toBe("Merge Gate · Couldn't reach GitLab")
    expect(gateAttentionFallback(must(gate()))).toBeNull()
    expect(gateAttentionFallback(null)).toBeNull()
    expect([isGateUrgent(failing), isGateUrgent(must(gate([snap({ ok: false })]))), isGateUrgent(must(gate())), isGateUrgent(null)]).toEqual([true, true, false, false])
  })
  test('only a meta without the change_gates key predates the snapshot store', () => {
    expect([isLegacyGateMeta({}), isLegacyGateMeta(null), isLegacyGateMeta([]), isLegacyGateMeta({ change_gates: null }), isLegacyGateMeta({ change_gates: [] })]).toEqual([true, true, true, false, false])
  })
})

describe('manual Refresh', () => {
  const pin = { epoch: 1, head: HEAD, buildAt: 5, checkedAt: '2027-01-01T00:00:00Z' }
  test('a response applies only for the newest request on an unchanged head and Build, never older than shown', () => {
    expect(shouldApplyRefreshResponse(pin, pin, snap())).toBe(true)
    expect(shouldApplyRefreshResponse(pin, { ...pin, checkedAt: null }, snap())).toBe(true)
    expect(shouldApplyRefreshResponse(pin, { ...pin, checkedAt: T }, snap())).toBe(true)
    expect(shouldApplyRefreshResponse(pin, { ...pin, epoch: 2 }, snap())).toBe(false)
    expect(shouldApplyRefreshResponse(pin, { ...pin, head: OLD }, snap())).toBe(false)
    expect(shouldApplyRefreshResponse(pin, { ...pin, buildAt: 6 }, snap())).toBe(false)
    expect(shouldApplyRefreshResponse(pin, { ...pin, checkedAt: '2027-01-01T00:20:00Z' }, snap())).toBe(false)
    expect(shouldApplyRefreshResponse(pin, pin, snap({ checked_at: 'x' }))).toBe(false)
    for (const bad of [null, [], 'snap']) expect(shouldApplyRefreshResponse(pin, pin, bad)).toBe(false)
  })
  test('a snapshot for another head or an earlier Build is discarded; an error snapshot may omit its head', () => {
    const later = '2027-01-01T00:20:00Z'
    expect(shouldApplyRefreshResponse(pin, pin, snap({ head_sha: OLD, checked_at: later }))).toBe(false)
    expect(shouldApplyRefreshResponse(pin, pin, snap({ head_sha: HEAD.toUpperCase() }))).toBe(true)
    for (const head of [null, undefined, 'a'.repeat(7)]) expect(shouldApplyRefreshResponse(pin, pin, snap({ head_sha: head }))).toBe(false)
    const built = { ...pin, buildAt: T_MS / 1000 + 60 }
    expect(shouldApplyRefreshResponse(built, built, snap())).toBe(false)
    expect(shouldApplyRefreshResponse(built, built, snap({ checked_at: later }))).toBe(true)
    const err = (o: Rec) => snap({ ok: false, checked_at: later, ...o })
    for (const head of [null, undefined, HEAD, HEAD.toUpperCase()]) expect(shouldApplyRefreshResponse(pin, pin, err({ head_sha: head }))).toBe(true)
    for (const head of [OLD, 'a'.repeat(7), 7, '']) expect(shouldApplyRefreshResponse(pin, pin, err({ head_sha: head }))).toBe(false)
    expect(shouldApplyRefreshResponse(pin, pin, err({ ok: undefined, head_sha: OLD }))).toBe(false)
    const unpinned = { ...pin, head: null }
    expect(shouldApplyRefreshResponse(unpinned, unpinned, err({ head_sha: OLD }))).toBe(true)
    for (const head of [OLD, HEAD]) expect(shouldApplyRefreshResponse(unpinned, unpinned, snap({ head_sha: head, checked_at: later }))).toBe(false)
  })
  test('a discarded newer response for another head leaves current-head Passed / Ready intact', () => {
    const u = unit({ checks: checks() })
    const current = snap()
    const shown = must(resolveUnitMergeGate(u, [current]))
    const now = { epoch: 1, head: shown.head, buildAt: shown.buildAt, checkedAt: shown.checkedAt }
    const newer = snap({ head_sha: OLD, checked_at: '2027-01-01T00:30:00Z' })
    const applied = shouldApplyRefreshResponse(now, now, newer)
    const gate = must(resolveUnitMergeGate(u, applied ? [newer, current] : [current]))
    expect([applied, gate.ci.state, gate.ci.value, gate.pill, gate.checks.length]).toEqual([false, 'pass', 'Passed 2/2', 'Ready', 2])
  })
  test('the route path and fail-closed failure mapping', () => {
    expect(refreshGatePath('acme/api x', 7)).toBe('/changes/acme%2Fapi%20x/7/refresh-gate')
    expect(refreshFailure(404, null)).toEqual({ error: 'unavailable', snapshot: null })
    expect(refreshFailure(405, { detail: { snapshot: snap() } })).toEqual({ error: 'unavailable', snapshot: null })
    expect(refreshFailure(502, { detail: { ok: false, snapshot: { ok: false } } })).toEqual({ error: 'failed', snapshot: { ok: false } })
    expect(refreshFailure(502, JSON.stringify({ detail: { snapshot: { ok: false } } }))).toEqual({ error: 'failed', snapshot: { ok: false } })
    for (const body of ['not json', null, { detail: 'x' }]) expect(refreshFailure(502, body)).toEqual({ error: 'failed', snapshot: null })
    for (const status of [500, 503, 422, null]) expect(refreshFailure(status, { detail: { snapshot: { ok: false } } })).toEqual({ error: 'failed', snapshot: null })
  })
})

describe('resolveUnitMergeGate', () => {
  test('only an open, unmerged remote Change gets a gate card', () => {
    expect(gate([], { kind: 'local' })).toBeNull()
    expect(gate([], { kind: 'card' })).toBeNull()
    expect(gate([], { merged: true })).toBeNull()
    expect(gate([], { number: null })).toBeNull()
    expect(gate([], { number: 0 })).toBeNull()
    expect(gate([], { cards: [card({ change: { forge: 'local' } })] })).toBeNull()
    expect(gate([snap({ state: 'merged' })])).toBeNull()
    expect(gate([snap({ state: 'closed' })])).toBeNull()
    expect(gate([], { cards: [card({ change: null })] })).not.toBeNull()
  })
  test('a ready snapshot on the Unit head: every cell, the rows and the footer facts', () => {
    expect(gate()).toEqual({
      forge: 'github', forgeLabel: 'GitHub', changeRef: '#7', url: 'https://github.com/acme/api/pull/7', repoSlug: 'acme-api', changeId: 7, head: HEAD, buildAt: T_MS / 1000 - 600,
      pill: 'Ready', tone: 'ok',
      ci: { key: 'ci', label: 'CI', state: 'pass', value: 'Passed 2/2', detail: 'Passed 2/2', sub: null, durationS: 90 },
      reviews: { key: 'reviews', label: 'Reviews', state: 'pass', value: 'Approved', detail: 'Approved', sub: 'Approved; no unresolved review threads.', durationS: null },
      branch: { key: 'branch', label: 'Branch', state: 'pass', value: 'Up to date', detail: 'Up to date', sub: 'No conflicts with the base branch.', durationS: null },
      checks: [{ name: 'lint', status: 'pass', optional: false, durationS: 30 }, { name: 'unit', status: 'pass', optional: false, durationS: 90 }],
      truncated: false, unreachable: false, checkedAt: T, lastOkAt: T, snapshot: true
    })
  })
  test('matching: same change number and repository (slug or path), a remote forge and an ISO checked_at; newest wins', () => {
    const newer = snap({ checked_at: '2027-01-01T00:20:00Z', ci: { checks: [{ name: 'x', status: 'fail' }] } })
    expect(must(gate([snap(), newer, snap({ checked_at: '2027-01-01T00:05:00Z' })])).ci.state).toBe('fail')
    expect(must(gate([newer, snap()])).ci.state).toBe('fail')
    expect(must(gate([snap({ repo_slug: null, repo: 'Acme/API' })])).snapshot).toBe(true)
    for (const other of [snap({ change_id: 8 }), snap({ change_id: '7' }), snap({ repo_slug: 'acme-web' }), snap({ forge: 'local' }), snap({ forge: null }), snap({ checked_at: 'yesterday' }), null, 'x']) {
      expect(must(gate([other])).snapshot).toBe(false)
    }
    expect(pickSnapshot('nope', unit())).toBeNull()
  })
  test('an error snapshot naming another head never displaces the current head; headless or matching errors still win', () => {
    const later = '2027-01-01T00:20:00Z'
    const err = (head: unknown, extra: Rec = {}) => snap({ ok: false, error_kind: 'unreachable', head_sha: head, checked_at: later, ...extra })
    for (const head of [OLD, 'a'.repeat(7), '', 7]) {
      const g = must(gate([snap(), err(head)]))
      expect([g.ci.state, g.pill, g.unreachable]).toEqual(['pass', 'Ready', false])
    }
    expect(pickSnapshot([err(OLD, { ok: undefined }), snap()], unit())?.ok).toBe(true)
    for (const head of [null, undefined, HEAD, HEAD.toUpperCase()]) expect(must(gate([snap(), err(head)])).unreachable).toBe(true)
    expect(pickSnapshot([err(OLD)], unit())).toBeNull()
    expect(pickSnapshot([err(OLD)], unit({ cards: [card({ pr: { head_sha: null } })] }))?.head_sha).toBe(OLD)
  })
  test('the newer of a settled and an open snapshot wins by checked_at (ties: the earlier-listed Refresh)', () => {
    const settled = (at: string) => snap({ state: 'merged', checked_at: at })
    expect(gate([settled('2027-01-01T00:20:00Z'), snap()])).toBeNull()
    expect(gate([settled(T), snap()])).toBeNull()
    expect(gate([snap({ state: 'closed', checked_at: T }), snap()])).toBeNull()
    expect(must(gate([settled('2027-01-01T00:05:00Z'), snap()])).pill).toBe('Ready')
  })
  test('no snapshot yet: calm Waiting with Not checked Reviews / Branch, never Ready', () => {
    const g = must(gate([]))
    expect([states(g), g.ci.value, g.reviews.value, g.branch.value, g.pill, g.tone, g.checks, g.snapshot, g.unreachable, g.checkedAt]).toEqual([['pending', 'unchecked', 'unchecked'], 'Waiting', 'Not checked', 'Not checked', 'Waiting', 'wait', [], false, false, null])
    expect(must(gate([], { cards: [card({ change: { forge: 'gitlab' } })] })).changeRef).toBe('!7')
  })
  test('an older backend without change_gates falls back to the receipt CI only on the matching full head', () => {
    expect(must(gate(null, { checks: checks() }, true)).ci).toMatchObject({ state: 'pass', value: 'Passed 2/2' })
    expect(must(gate(null, { checks: checks({ ci: { state: 'fail', n: null, policy: null, ...T0 } }) }, true)).ci).toMatchObject({ state: 'fail', value: 'Failed' })
    for (const ck of [checks({ headSha: OLD }), checks({ headSha: HEAD.slice(0, 7) }), checks({ ci: { state: 'skipped', n: '2/2', policy: null, ...T0 } }), null]) {
      expect(must(gate(null, { checks: ck }, true)).ci).toMatchObject({ state: 'pending', value: 'Waiting' })
    }
    expect(must(gate(null, { checks: checks(), cards: [card({ pr: { head_sha: null } })] }, true)).ci.state).toBe('pending')
    expect(must(gate([], { checks: checks() }, false)).ci.state).toBe('pending')
  })
  test('an unreachable forge: Unknown everywhere, no rows, amber Waiting, last good time kept', () => {
    const g = must(gate([snap({ ok: false, error_kind: 'unreachable', head_sha: null, last_ok_at: '2027-01-01T00:00:00Z', ci: { checks: [{ name: 'x', status: 'pass' }] } })]))
    expect([states(g), g.checks, g.pill, g.tone, g.unreachable, g.lastOkAt, g.forgeLabel]).toEqual([['unknown', 'unknown', 'unknown'], [], 'Waiting', 'warn', true, '2027-01-01T00:00:00Z', 'GitHub'])
    expect(must(gate([snap({ ok: 'true' })])).unreachable).toBe(true)
  })
  test('Outdated after a Retry: no stale rows or counts, never Ready, the sub names the new head', () => {
    const later = card({ id: 'b2', created_at: T_MS / 1000 + 60, pr: { head_sha: OLD } })
    const g = must(gate([snap()], { cards: [card(), later] }))
    expect([g.ci.state, g.ci.value, g.checks, g.pill, g.ci.sub]).toEqual(['outdated', 'Outdated', [], 'Waiting', `No CI results for head ${OLD.slice(0, 7)} yet; earlier results no longer count.`])
    const noHead = must(gate([snap()], { cards: [card({ pr: null }), card({ id: 'b2', created_at: T_MS / 1000 + 60, pr: null })] }))
    expect([noHead.ci.state, noHead.ci.sub]).toEqual(['outdated', 'No CI results for the current Build yet; earlier results no longer count.'])
  })
  test('an unpinned snapshot clears its Reviews / Branch: Outdated reads amber Waiting, never Blocked', () => {
    const stale = snap({ reviews: { unresolved_threads: 2 }, branch: { conflicts: true } })
    const cases: Partial<GateUnitInput>[] = [
      { cards: [card({ pr: { head_sha: OLD } })] },
      { cards: [card({ pr: { head_sha: null } })] },
      { cards: [card(), card({ id: 'b2', created_at: T_MS / 1000 + 60, pr: null })] }
    ]
    for (const over of cases) {
      const g = must(gate([stale], over))
      expect([states(g), g.reviews.value, g.branch.value, g.pill, g.tone]).toEqual([['outdated', 'unchecked', 'unchecked'], 'Not checked', 'Not checked', 'Waiting', 'warn'])
    }
    const pinned = must(gate([stale]))
    expect([states(pinned), pinned.reviews.value, pinned.branch.value, pinned.pill]).toEqual([['pass', 'fail', 'fail'], '2 open threads', 'Conflicts', 'Blocked'])
  })
  test('an unknown Unit head fails closed: a successful full-SHA snapshot is Outdated / Waiting with no rows, never Ready', () => {
    const g = must(gate([snap()], { cards: [card({ pr: { repo: 'acme/api', number: 7, head_sha: null } })] }))
    expect([g.head, g.ci.state, g.ci.value, g.checks, g.pill]).toEqual([null, 'outdated', 'Outdated', [], 'Waiting'])
    const pin = { epoch: 1, head: g.head, buildAt: g.buildAt, checkedAt: null }
    expect(shouldApplyRefreshResponse(pin, pin, snap())).toBe(false)
    const err = must(gate([snap({ ok: false, error_kind: 'unreachable' })], { cards: [card({ pr: { head_sha: null } })] }))
    expect([err.ci.state, err.checks, err.pill]).toEqual(['unknown', [], 'Waiting'])
  })
  test('forge-neutral refs, links and truncation', () => {
    const gl = must(gate([snap({ forge: 'gitlab', change_ref: '!7', url: 'https://gitlab.example/acme/api/-/merge_requests/7' })]))
    expect([gl.changeRef, gl.forgeLabel, gl.url]).toEqual(['!7', 'GitLab', 'https://gitlab.example/acme/api/-/merge_requests/7'])
    for (const ref of ['#8', '7', '!07', 7, null]) expect(must(gate([snap({ change_ref: ref })])).changeRef).toBe('#7')
    const fallback = must(gate([snap({ url: 'javascript:alert(1)', repo_slug: 'holdout/x' })]))
    expect([fallback.url, fallback.repoSlug]).toEqual(['https://github.com/acme/api/pull/7', null])
    expect(must(gate([], { cards: [card({ change: null })] })).forgeLabel).toBe('the forge')
    expect(must(gate([snap({ ci: { checks: [], checks_truncated: true } })])).truncated).toBe(true)
  })
  test('property: a head mismatch, a Build after the snapshot or an unreachable forge is never green', () => {
    const st = fc.constantFrom('pass', 'fail', 'running', 'queued', 'skipped')
    fc.assert(fc.property(fc.array(st, { maxLength: 6 }), fc.boolean(), fc.boolean(), fc.boolean(), (sts, mismatch, rebuilt, down) => {
      const cards = [card({ pr: { head_sha: mismatch ? OLD : HEAD } }), ...(rebuilt ? [card({ id: 'b2', created_at: T_MS / 1000 + 1, pr: null })] : [])]
      const g = must(gate([snap({ ok: !down, ci: { checks: sts.map((s, i) => ({ name: `c${i}`, status: s })) } })], { cards }))
      if (mismatch || rebuilt || down) {
        expect(g.pill).not.toBe('Ready')
        expect(g.ci.state).not.toBe('pass')
        expect(g.checks).toEqual([])
      }
      if (g.pill === 'Ready') expect(['pass', 'none']).toContain(g.ci.state)
    }), FC)
  })
  test('property: the gate card shows whatever the CI pre-gate policy, rigor or pipeline timing', () => {
    const policy = fc.constantFrom('never', 'auto', 'always', null)
    const node = fc.constantFrom('pending', 'held', 'running', 'done', 'fast', 'attention')
    fc.assert(fc.property(policy, node, node, fc.boolean(), (p, diff, bb, legacy) => {
      const g = gate(legacy ? null : [snap()], { flow: { diff, bb }, checks: checks({ ci: { state: 'pending', n: null, policy: p, ...T0 } }) }, legacy)
      expect(g).not.toBeNull()
      expect(must(g).pill === 'Ready').toBe(!legacy && ['done', 'fast'].includes(diff) && ['done', 'fast'].includes(bb))
    }), FC)
  })
})

describe('buildUnit wiring', () => {
  const PR = { repo: 'Acme/API', number: 7, url: 'https://github.com/Acme/API/pull/7', head_sha: HEAD }
  const built = card({ id: 'i1', phase: 'implement', created_at: 2, pr: PR, change: { forge: 'github', change_id: 7, url: PR.url }, title: '[impl] Add thing' })
  const vd = (o: Rec = {}) => card({ id: 'vd', phase: 'verify-diff', verdict: 'pass', created_at: 3, parents: ['i1'], pr: PR, ...o })
  const vb = card({ id: 'vb', phase: 'verify-blackbox', verdict: 'pass', created_at: 4, parents: ['i1'], pr: PR })
  const unitOf = (cards: Card[], meta: Rec) => must(partitionWorkstreamUnits(cards, null, meta, [], null).units[0])
  const statusOf = (meta: Rec, cards = [built, vd(), vb]) => {
    const u = unitOf(cards, meta)
    return [u.state, u.tone, u.badge, u.word, u.isComplete]
  }
  const at = (o: Rec) => ({ change_gates: [{ repo: 'Acme/API', forge: 'github', change_id: 7, head_sha: HEAD, ok: true, checked_at: '2027-01-01T00:00:00Z', has_required_checks: true, ready_to_merge: true, ...o }] })
  const ci = (...sts: string[]) => ({ checks: sts.map((status, i) => ({ name: `c${i}`, status })) })
  test('a live Merge Gate never leaves a green badge above a non-green gate', () => {
    expect(statusOf(at({ ci: ci('pass') }))).toEqual(['done', 'ok', 'Passed', 'passed', true])
    expect(statusOf(at({ ci: ci('fail', 'pass') }))).toEqual(['attention', 'bad', 'Blocked', 'CI failed', false])
    expect(statusOf(at({ ok: false }))).toEqual(['attention', 'warn', 'CI unavailable', 'CI unavailable', false])
    for (const o of [{ ci: ci('running') }, { ci: ci('queued') }, { head_sha: OLD }, { ci: ci() }]) expect(statusOf(at(o))).toEqual(['gate_wait', 'warn', 'Waiting on CI', 'waiting on CI', false])
    expect(statusOf(at({ ci: ci(), has_required_checks: false }))).toEqual(['done', 'ok', 'Passed', 'passed', true])
    expect(unitOf([built, vd(), vb], at({ ci: ci('pass') })).mergeGate).toMatchObject({ pill: 'Ready', tone: 'ok', changeRef: '#7' })
  })
  test('only a green unit is held back; no snapshot yet keeps the earned badge; merged units carry no gate', () => {
    expect(statusOf({ change_gates: [] })).toEqual(['done', 'ok', 'Passed', 'passed', true])
    expect(unitOf([built, vd(), vb], {}).mergeGate).toMatchObject({ changeRef: '#7', pill: 'Waiting', snapshot: false, ci: { state: 'pending', value: 'Waiting' } })
    expect(statusOf(at({ ci: ci('fail') }), [built, vd({ status: 'running', verdict: null }), vb])).toEqual(['running', 'info', 'Verifying', 'verifying', false])
    const merged = unitOf([built, vd(), vb], { merged_prs: [7], ...at({ ci: ci('fail') }) })
    expect([merged.state, merged.badge, merged.mergeGate]).toEqual(['merged', 'Merged', null])
  })
  test('a refreshed gate re-derives the badge from the pre-gate status, including recovery to green', () => {
    const green = unitOf([built, vd(), vb], at({ ci: ci('pass') }))
    const regate = (o: Rec) => withUnitGate(green, resolveUnitMergeGate(green, at(o).change_gates))
    const view = (u: Unit) => [u.state, u.tone, u.badge, u.word, u.isComplete, u.mergeGate?.pill]
    const down = regate({ ok: false, checked_at: '2027-01-01T00:05:00Z' })
    expect(view(down)).toEqual(['attention', 'warn', 'CI unavailable', 'CI unavailable', false, 'Waiting'])
    const failed = withUnitGate(down, resolveUnitMergeGate(green, at({ ci: ci('fail') }).change_gates))
    expect(view(failed)).toEqual(['attention', 'bad', 'Blocked', 'CI failed', false, 'Blocked'])
    expect(view(withUnitGate(failed, green.mergeGate ?? null))).toEqual(['done', 'ok', 'Passed', 'passed', true, 'Ready'])
    expect(view(withUnitGate(failed, null))).toEqual(['done', 'ok', 'Passed', 'passed', true, undefined])
    const { preGate: _p, ...legacy } = green
    expect(view(withUnitGate(legacy, failed.mergeGate ?? null))).toEqual(['attention', 'bad', 'Blocked', 'CI failed', false, 'Blocked'])
    const busy = unitOf([built, vd({ status: 'running', verdict: null }), vb], at({ ci: ci('pass') }))
    expect(withUnitGate(busy, failed.mergeGate ?? null).badge).toBe('Verifying')
  })
})

describe('unitChangeRef', () => {
  const glCard = card({ change: { forge: 'gitlab', change_id: 42, url: 'https://gitlab.com/acme/api/-/merge_requests/42' } })
  test('the adapter ref of the live gate, else the Change forge sigil', () => {
    expect(unitChangeRef({ number: 42, cards: [glCard] })).toBe('!42')
    expect(unitChangeRef({ number: 42, cards: [card()] })).toBe('#42')
    expect(unitChangeRef({ number: 42, cards: [] })).toBe('#42')
    expect(unitChangeRef({ number: 42, cards: [card()], mergeGate: ({ changeRef: '!42' } as unknown as UnitMergeGate) })).toBe('!42')
    expect(unitChangeRef({ number: 42, cards: [glCard], mergeGate: null })).toBe('!42')
    const g = resolveUnitMergeGate(unit({ number: 42, cards: [glCard] }), [])
    expect(g?.changeRef).toBe('!42')
  })
  test('the Unit aria label names an MR !N or a PR #N', () => {
    const aria = (o: Partial<Unit>) => unitAria({ kind: 'pr', number: 42, title: 'T', word: 'passed', fixRounds: 0, cards: [card()], ...o } as Unit)
    expect([aria({}), aria({ cards: [glCard] }), aria({ mergeGate: { changeRef: '!42' } as UnitMergeGate })]).toEqual(['PR #42, T, passed', 'MR !42, T, passed', 'MR !42, T, passed'])
  })
})
