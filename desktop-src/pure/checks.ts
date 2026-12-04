// --- Mechanical Verification (`mechanical_verify`) view -----------------------------------------
// GET /cards `workstreams[workstream].mechanical_verifications` (newest per target) or, on older backends, the
// newest active `mechanical_verify` /trail row → one Unit's scrubbed view. Only enums, counts and the
// fixed phrases below ever reach the sidebar: never errors, paths, filenames or raw output.
import type { Card, CheckHook, CheckGroup, CheckGroupKey, CheckGroupRow, CheckTiming, CiPreGateView, TrailDecision, UnitChecks, UnitCheckTarget } from '../types/domain'
import { HEX_SHA, arrayOr, barrierStr, canonicalField, isPlainRecord, recordOr } from './barrier'
import { latestCard, posInt } from './cards'
import { durationOrNull, isoOrNull, timeoutOrNull } from './checkTimers'
import { CI_PREGATE_OPTIONS } from './constants'
import { low, normalizeWirePhase, plural, trailMs } from './formatters'
import { checkValues, parseRatio } from './pipeline'

type Wire = Readonly<Record<string, unknown>>

// `mechanical_verify` receipts, and historical `deterministic_verify` rows written before the rename.
const MECHANICAL_VERIFY_DECISIONS: ReadonlySet<unknown> = new Set(['mechanical_verify', 'deterministic_verify'])

export const isMechanicalVerifyDecision = (d: unknown): boolean => MECHANICAL_VERIFY_DECISIONS.has(d)

// Behavior Check `blackbox_mode` covered by Mechanical Checks: canonical and historical values.
const MECHANICAL_ONLY_MODES: ReadonlySet<unknown> = new Set(['mechanical_only', 'layer_a_deterministic'])

export const isMechanicalOnlyMode = (m: unknown): boolean => MECHANICAL_ONLY_MODES.has(m)

// Renamed receipt keys → their historical names, read only when the canonical key is absent.
const LEGACY_WIRE_KEYS: readonly (readonly [string, string])[] = [
  ['mechanical_checks', 'local_layer_a'], ['mechanical_checks_failed', 'local_layer_a_failed'],
  ['check_groups', 'pillars'], ['check_group_durations', 'pillar_durations']
]

/** A receipt with every renamed key read canonically (presence-checked, fail closed). */
function canonicalWire(g: Wire): Wire {
  const out: Record<string, unknown> = { ...g }
  for (const [key, legacy] of LEGACY_WIRE_KEYS) out[key] = canonicalField(g, key, legacy)
  return out
}

export const CHECK_STATUSES: ReadonlySet<unknown> = new Set(['pass', 'fail', 'pending', 'skipped'])

export const isCheckStatus = (s: unknown): s is string => typeof s === 'string' && CHECK_STATUSES.has(s)

const checkStatus = (s: unknown, dflt: string) => (isCheckStatus(s) ? s : dflt)

// A live run's check groups may also be `queued` / `running`; a completed receipt never is (fail closed).
const LIVE_CHECK_GROUP_STATES: ReadonlySet<unknown> = new Set(['queued', 'running'])

const checkGroupStatus = (s: unknown, dflt: string, live: boolean) => (live && LIVE_CHECK_GROUP_STATES.has(s) ? (s as string) : checkStatus(s, dflt))

const HOOK_STATUSES: ReadonlySet<unknown> = new Set(['pending', 'running', 'pass', 'fail'])

export const statusOf = (v: unknown) => (typeof v === 'string' ? v : v && typeof v === 'object' ? recordOr(v).status : undefined)

const countOf = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0)

const ratio = (a: number, b: number) => (b > 0 ? `${a}/${b}` : null)

export const isCiPreGate = (v: unknown): v is string => typeof v === 'string' && CI_PREGATE_OPTIONS.includes(v)

const ciPreGateOf = (v: unknown) => (isCiPreGate(v) ? v : null)

// Only a 7-40 char hex commit ever reaches the sidebar (lower-cased); anything else fails closed to null.
export const headShaOf = (v: unknown): string | null => (typeof v === 'string' && HEX_SHA.test(v) ? v.toLowerCase() : null)

// Canonical `owner-repo` slug (the backend's `repo_slug`): `acme/api` and `acme-api` name one repository.
export const canonicalRepoKey = (r: unknown): string => low(r).replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)

// A repo-scoped Unit only takes a receipt naming the same repository (a repo-less receipt never matches),
// so same-number PRs from distinct repositories in one workstream never share Mechanical Verification.
function gateMatchesUnit(g: Wire, unit: UnitCheckTarget, gateRepo: unknown) {
  const want = canonicalRepoKey(unit.repo)
  if (want && canonicalRepoKey(gateRepo) !== want) return false
  if (unit.kind === 'pr') return g.target_mode === 'pr' && posInt(unit.number) && g.pr_number === unit.number
  return unit.kind === 'local' && g.target_mode === 'local' && typeof g.branch === 'string' && g.branch === unit.branch
}

const gateRepoOf = (g: Wire, fallback: unknown) => g.repo_slug || fallback

function harnessCounts(g: Wire, counts: Wire) {
  const hooks = Array.isArray(g.hook_results) ? g.hook_results : null
  if (hooks) return { harnessPassed: hooks.filter(h => isPlainRecord(h) && h.ok === true).length, harnessTotal: hooks.length }
  return { harnessPassed: countOf(counts.harness_passed), harnessTotal: countOf(counts.harness_total) }
}

function formalFields(g: Wire, counts: Wire) {
  const fs = isPlainRecord(g.formal_spec) ? g.formal_spec : {}
  return {
    formal: statusOf(g.formal_spec),
    formalInSync: typeof g.formal_in_sync === 'boolean' ? g.formal_in_sync : fs.in_sync === true,
    formalHooks: countOf(counts.formal_hooks ?? fs.hook_count),
    formalStale: countOf(counts.formal_stale ?? fs.stale_count)
  }
}

function ciFields(g: Wire, counts: Wire) {
  const ci = isPlainRecord(g.ci_gate) ? g.ci_gate : {}
  return {
    ci: ci.status,
    ciPolicy: ciPreGateOf(ci.policy),
    ciPassed: countOf(counts.ci_passed ?? ci.checks_passed),
    ciFailed: countOf(counts.ci_failed ?? ci.checks_failed),
    ciPending: countOf(counts.ci_pending ?? ci.checks_pending)
  }
}

// A missing or malformed Gate Loosening verdict fails closed to loosened.
function loosenFields(g: Wire, counts: Wire) {
  const gl = g.gate_loosening
  const glObj = isPlainRecord(gl) ? gl : {}
  const loosened = typeof gl === 'boolean' ? gl : !(gl && typeof gl === 'object' && glObj.loosened === false)
  const findings = Array.isArray(glObj.findings) ? glObj.findings.length : 0
  return { loosened, findings: countOf(counts.gate_loosening_findings ?? findings) }
}

// A failing non-hook Harness sub-check (doctor, read-only probes, ...) → one fixed phrase; `other` covers any
// unknown or malformed sub-check, so raw keys never reach the sidebar.
export type MechanicalCheckFailureToken = 'harness_valid' | 'doctor' | 'read_only_probes' | 'formal_specs_in_sync' | 'scripts' | 'repo_clean' | 'not_run' | 'other'

const MECHANICAL_CHECK_PHRASE: Readonly<Record<MechanicalCheckFailureToken, string>> = {
  harness_valid: 'Harness manifest invalid',
  doctor: 'Doctor failed',
  read_only_probes: 'Read-only probe failed',
  formal_specs_in_sync: 'Formal specs out of sync',
  scripts: 'Verification scripts failed',
  repo_clean: 'Working tree changed during checks',
  not_run: 'Harness checks did not run',
  other: 'Non-hook Harness check failed'
}

const MECHANICAL_CHECK_ORDER = Object.keys(MECHANICAL_CHECK_PHRASE) as MechanicalCheckFailureToken[]

type FlagToken = readonly [string, MechanicalCheckFailureToken]

// `cqs_ok` is the historical trail.db name of `read_only_probes_ok` (read only).
const HARNESS_FLAGS: readonly FlagToken[] = [['harness_valid', 'harness_valid'], ['doctor_ok', 'doctor'], ['read_only_probes_ok', 'read_only_probes'], ['cqs_ok', 'read_only_probes'], ['formal_specs_in_sync', 'formal_specs_in_sync']]

const COMMON_FLAGS: readonly FlagToken[] = [['scripts_ok', 'scripts'], ['repo_clean', 'repo_clean']]

const HARNESS_TOKENS: ReadonlySet<string> = new Set(HARNESS_FLAGS.map(([, t]) => t))

// Historical wire tokens a pre-rename backend or trail.db row may still carry.
const LEGACY_TOKENS: readonly FlagToken[] = [['cqs', 'read_only_probes']]

// Raw flag names, canonical and historical tokens all map to the canonical token (own properties only).
const MECHANICAL_CHECK_TOKEN_MAP: Readonly<Record<string, MechanicalCheckFailureToken>> = Object.fromEntries([...[...HARNESS_FLAGS, ...COMMON_FLAGS].flatMap(([f, t]) => [[f, t], [t, t]]), ...LEGACY_TOKENS])

// Known Mechanical Checks flags (the overall `ok` verdict is not a sub-check); any other `*_ok` key failing reads `other`.
const KNOWN_FLAGS: ReadonlySet<string> = new Set(['ran', 'hooks_ok', ...[...HARNESS_FLAGS, ...COMMON_FLAGS].map(([f]) => f)])

const isMechanicalCheckFlag = (k: string) => KNOWN_FLAGS.has(k) || k.endsWith('_ok')

const ordered = (found: ReadonlySet<string>) => MECHANICAL_CHECK_ORDER.filter(t => found.has(t))

const LEGACY_TOKEN_MAP: Readonly<Record<string, MechanicalCheckFailureToken>> = Object.fromEntries(LEGACY_TOKENS)

const wireToken = (v: unknown): MechanicalCheckFailureToken => {
  if (typeof v !== 'string') return 'other'
  if (Object.hasOwn(LEGACY_TOKEN_MAP, v)) return LEGACY_TOKEN_MAP[v]!
  return Object.hasOwn(MECHANICAL_CHECK_PHRASE, v) ? (v as MechanicalCheckFailureToken) : 'other'
}

function subCheckToken(v: unknown, harnessPresent: boolean): MechanicalCheckFailureToken {
  const t = typeof v === 'string' && Object.hasOwn(MECHANICAL_CHECK_TOKEN_MAP, v) ? MECHANICAL_CHECK_TOKEN_MAP[v]! : 'other'
  return HARNESS_TOKENS.has(t) && !harnessPresent ? 'other' : t
}

function subCheckTokens(la: Wire, harnessPresent: boolean): MechanicalCheckFailureToken[] {
  if (!Object.hasOwn(la, 'failed_sub_checks')) return []
  const extra = la.failed_sub_checks
  return Array.isArray(extra) ? extra.map(v => subCheckToken(v, harnessPresent)) : ['other']
}

// A raw /trail receipt's full Mechanical Checks object, judged like the GET /cards projection (fail closed).
function rawMechanicalCheckTokens(la: Wire, harnessPresent: boolean): MechanicalCheckFailureToken[] {
  const failed = new Set(Object.keys(la).filter(k => isMechanicalCheckFlag(k) && la[k] !== true))
  if (failed.has('ran')) return ['not_run']
  const found = new Set<string>(subCheckTokens(la, harnessPresent))
  for (const [flag, token] of harnessPresent ? [...HARNESS_FLAGS, ...COMMON_FLAGS] : COMMON_FLAGS) if (failed.has(flag)) found.add(token)
  for (const k of failed) if (!KNOWN_FLAGS.has(k) || (k === 'cqs_ok' && !harnessPresent)) found.add('other')
  return ordered(found)
}

// A historical `cqs_ok` present but not exactly `true` (the receipt validator rejects it).
const historicalCqsFailed = (v: unknown) => isPlainRecord(v) && Object.hasOwn(v, 'cqs_ok') && v.cqs_ok !== true

// A raw Mechanical Checks object listing failed sub-checks (or a malformed list), or carrying a non-`true` historical
// `cqs_ok`, fails closed whatever its status.
const mechanicalChecksStatus = (v: unknown) => {
  const failedSubChecks = isPlainRecord(v) && Object.hasOwn(v, 'failed_sub_checks') ? v.failed_sub_checks : []
  return Array.isArray(failedSubChecks) && failedSubChecks.length === 0 && !historicalCqsFailed(v) ? statusOf(v) : 'fail'
}

/** The failing non-hook Harness sub-checks of a failing receipt: GET /cards `mechanical_checks_failed`, else the raw
 *  /trail `mechanical_checks` object; an older backend's bare status yields none. Malformed input reads `other`. */
export function mechanicalCheckFailedTokens(wire: Wire): MechanicalCheckFailureToken[] {
  const g = canonicalWire(wire)
  if (mechanicalChecksStatus(g.mechanical_checks) !== 'fail') return []
  const failed = g.mechanical_checks_failed
  if (failed != null) return Array.isArray(failed) ? ordered(new Set(failed.map(wireToken))) : ['other']
  return isPlainRecord(g.mechanical_checks) ? rawMechanicalCheckTokens(g.mechanical_checks, g.harness_present === true) : []
}

// Any failing Mechanical Checks fact (status, a listed failed sub-check such as scripts / Doctor / read-only probes,
// or a failing raw flag), whether or not a Harness is declared.
function localMechanicalFailed(g: Wire) {
  const listed = g.mechanical_checks_failed
  const raw = isPlainRecord(g.mechanical_checks) && rawMechanicalCheckTokens(g.mechanical_checks, g.harness_present === true).length > 0
  return mechanicalChecksStatus(g.mechanical_checks) === 'fail' || (listed != null && !(Array.isArray(listed) && listed.length === 0)) || raw
}

function mechanicalCheckFields(g: Wire, counts: Wire) {
  const la = isPlainRecord(g.mechanical_checks) ? g.mechanical_checks : {}
  const scriptsRun = countOf(counts.scripts_run ?? la.scripts_run)
  return { harnessFailed: mechanicalCheckFailedTokens(g), scriptsRun, scriptsPassed: Math.min(countOf(counts.scripts_passed ?? la.scripts_passed), scriptsRun) }
}

// Live entries carry `check_groups[k].started_at / duration_s`; completed summaries `check_group_durations[k]`.
function checkGroupTiming(g: Wire, key: CheckGroupKey | 'ci'): CheckTiming {
  const p = recordOr(recordOr(g.check_groups)[key])
  return { startedAt: isoOrNull(p.started_at), durationS: durationOrNull(p.duration_s ?? recordOr(g.check_group_durations)[key]) }
}

function hasControlChar(s: string) {
  for (const ch of s) {
    const code = ch.charCodeAt(0)
    if (code < 0x20 || code === 0x7f) return true
  }
  return false
}

// A public hook name: barrier-clean, untrimmed-whitespace-free and without control characters (NUL, ANSI).
const publicName = (v: unknown) => {
  const s = barrierStr(v)
  return s && s === s.trim() && !hasControlChar(s) ? s : null
}

// One public hook: a public name and a known status, else dropped; malformed timings read null.
function hookOf(h: unknown): CheckHook | null {
  const r = recordOr(h)
  const name = publicName(r.name)
  if (!isPlainRecord(h) || !name || !HOOK_STATUSES.has(r.status)) return null
  const kind = barrierStr(r.kind)
  return { name, kind, optional: r.optional === true, status: r.status as string, startedAt: isoOrNull(r.started_at), durationS: durationOrNull(r.duration_s), timeoutS: timeoutOrNull(r.timeout_s) }
}

function hooksOf(raw: unknown): CheckHook[] {
  const out: CheckHook[] = []
  for (const h of arrayOr(raw)) {
    const hook = hookOf(h)
    if (hook) out.push(hook)
  }
  return out
}

function timingFields(g: Wire) {
  return {
    live: g.live === true && g.status === 'running',
    startedAt: isoOrNull(g.started_at),
    durationS: durationOrNull(g.duration_s),
    timings: { harness: checkGroupTiming(g, 'harness'), formal: checkGroupTiming(g, 'formal'), ci: checkGroupTiming(g, 'ci') },
    hooks: hooksOf(g.hooks)
  }
}

// One GET /cards summary or raw trail receipt → the same flat shape (both wire forms, fail closed).
function normalizeGate(wire: Wire, decisionId: unknown) {
  const g = canonicalWire(wire)
  const counts = isPlainRecord(g.counts) ? g.counts : {}
  const loosen = loosenFields(g, counts)
  return {
    localFailed: loosen.loosened || localMechanicalFailed(g),
    status: g.status,
    ...timingFields(g),
    harnessPresent: g.harness_present,
    targetMode: g.target_mode,
    harness: mechanicalChecksStatus(g.mechanical_checks),
    ...harnessCounts(g, counts),
    ...mechanicalCheckFields(g, counts),
    ...formalFields(g, counts),
    ...ciFields(g, counts),
    ...loosen,
    fastMode: isMechanicalOnlyMode(g.blackbox_mode),
    headSha: headShaOf(g.head_sha),
    ts: g.ts,
    decisionId: typeof decisionId === 'string' ? decisionId : null
  }
}

type NormalizedGate = ReturnType<typeof normalizeGate>

const isActiveReceipt = (d: unknown): d is TrailDecision & { evidence: Wire } =>
  isPlainRecord(d) && isMechanicalVerifyDecision(d.decision) && !d.is_superseded && !!d.evidence && typeof d.evidence === 'object'

const byTsDesc = (a: TrailDecision, b: TrailDecision) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0)

function trailGate(unit: UnitCheckTarget, trailRows: unknown) {
  const rows = arrayOr(trailRows).filter(isActiveReceipt).filter(d => gateMatchesUnit(d.evidence, unit, d.repo_slug || d.evidence.repo))
  const row = rows.sort(byTsDesc)[0]
  return row ? normalizeGate({ ...row.evidence, blackbox_mode: undefined, ts: row.ts }, row.id) : null
}

function findUnitGate(unit: UnitCheckTarget, gates: unknown, trailRows: unknown): NormalizedGate | null {
  const g = arrayOr(gates).filter(isPlainRecord).find(x => gateMatchesUnit(x, unit, gateRepoOf(x, x.repo)))
  return g ? normalizeGate(g, g.decision_id) : trailGate(unit, trailRows)
}

type CheckGroupState = { state: string; n?: string | null }

const failedText = (label: string, n: string | null | undefined) => (n ? `${label} failed (${n} checks passed)` : `${label} failed`)

const formalFailText = (n: NormalizedGate) => (n.formalInSync ? 'Formal Check failed' : `Formal Check out of sync (${n.formalStale || 1} of ${n.formalHooks || 1} stale)`)

function mechanicalCheckPhrase(t: MechanicalCheckFailureToken, n: NormalizedGate) {
  const scripts = t === 'scripts' && n.scriptsPassed < n.scriptsRun ? ` (${n.scriptsPassed}/${n.scriptsRun} passed)` : ''
  return MECHANICAL_CHECK_PHRASE[t] + scripts
}

const mechanicalCheckReason = (n: NormalizedGate) => n.harnessFailed.map(t => mechanicalCheckPhrase(t, n)).join(', ')

const allHooksPassedText = (total: number) => `Harness check failed (all ${total} hooks passed)`

// A hook ratio only when hooks actually failed; otherwise the failing non-hook sub-checks, never `N/N`.
function harnessFailText(n: NormalizedGate, harness: CheckGroupState) {
  if (harness.n) return failedText('Harness', harness.n)
  if (n.harnessFailed.length > 0) return mechanicalCheckReason(n)
  return n.harnessTotal > 0 ? allHooksPassedText(n.harnessTotal) : 'Harness failed'
}

function failReason(n: NormalizedGate, harness: CheckGroupState, formal: CheckGroupState, ci: CheckGroupState) {
  if (n.loosened) return `Gate Loosening detected (${plural(n.findings || 1, 'finding', 'findings')})`
  if (harness.state === 'fail') return harnessFailText(n, harness)
  if (formal.state === 'fail') return formalFailText(n)
  if (n.harnessFailed.length > 0) return mechanicalCheckReason(n)
  return ci.state === 'fail' ? failedText('CI', ci.n) : 'Mechanical Verification failed'
}

function gateReason(n: NormalizedGate, status: string, harness: CheckGroupState, formal: CheckGroupState, ci: CheckGroupState): [string | null, string | null] {
  if (status === 'fail') return ['AI checks held', failReason(n, harness, formal, ci)]
  if (status === 'pending' && ci.state !== 'pending' && harness.state === 'pending') return ['Waiting for the Harness', null]
  if (status === 'pending') return ['Waiting on CI', `${plural(n.ciPending, 'check', 'checks')} pending`]
  if (status === 'skipped') return ['No Harness in this repository', 'AI checks run directly']
  return [null, null]
}

// Without a Harness only the Harness check group is skipped: a failing or pending receipt, failing Mechanical
// Checks (or CI) still hold the Unit; the overall `skipped` display is reserved for an otherwise clean receipt.
function noHarnessStatus(status: string, ciState: string, harness: unknown) {
  if (status !== 'pass' && status !== 'skipped') return status
  if (harness === 'fail') return 'fail'
  return ciState === 'fail' || ciState === 'pending' ? ciState : 'skipped'
}

// A passing receipt whose own Harness status is failing, missing or malformed fails closed to that state.
function harnessBoundStatus(status: string, harness: unknown) {
  if (status !== 'pass') return status
  const h = checkStatus(harness, 'pending')
  return h === 'fail' || h === 'pending' ? h : status
}

function unitCheckStatus(n: NormalizedGate, ciState: string) {
  if (n.live) return 'running'
  const status = checkStatus(n.status, 'pending')
  return n.harnessPresent === false ? noHarnessStatus(status, ciState, n.harness) : harnessBoundStatus(status, n.harness)
}

// A failing Harness whose hooks all passed (a non-hook sub-check failed) carries no ratio: never a red `N/N`.
// A finished receipt still waiting on its Harness carries no ratio: never a green-looking `N/N` beside `Waiting`.
const hideHarnessRatio = (n: NormalizedGate, state: string) =>
  n.loosened || n.harnessPresent === false || (state === 'pending' && !n.live) || (state === 'fail' && n.harnessPassed >= n.harnessTotal)

function harnessCheckGroup(n: NormalizedGate, fastPath: boolean): CheckGroup {
  // A live run reports `harness_present: false` until its hooks are planned: only a finished run (or a live
  // `mechanical_checks: 'skipped'`) reads `Skipped`.
  const noHarness = !n.live && n.harnessPresent === false
  let state = noHarness ? 'skipped' : n.loosened ? 'fail' : checkGroupStatus(n.harness, 'pending', n.live)
  if (fastPath && state === 'pass') state = 'fast'
  const hidden = state === 'queued' || hideHarnessRatio(n, state)
  return { state, n: hidden ? null : ratio(n.harnessPassed, n.harnessTotal), ...n.timings.harness }
}

function ciCheckGroup(n: NormalizedGate, state: string): UnitChecks['ci'] {
  const counted = state !== 'skipped' && state !== 'queued'
  return { state, n: counted ? ratio(n.ciPassed, n.ciPassed + n.ciFailed + n.ciPending) : null, policy: n.ciPolicy, ...n.timings.ci }
}

// A Unit whose newest Build started after the receipt is a Retry whose checks have not run yet.
function buildAfterGate(unit: UnitCheckTarget, n: NormalizedGate) {
  const gateAt = trailMs(n.ts)
  const impl = latestCard(arrayOr(unit.cards).filter((c): c is Card => isPlainRecord(c) && normalizeWirePhase(c.phase) === 'build'))
  return !!impl && gateAt !== null && Number.isFinite(gateAt) && Number(impl.created_at) * 1000 > gateAt
}

function checksLead(n: NormalizedGate, status: string, fastPath: boolean, groups: [CheckGroupState, CheckGroupState, CheckGroupState]): [string | null, string | null] {
  const [lead, reason] = gateReason(n, status, ...groups)
  if (lead) return [lead, reason]
  return fastPath ? ['Behavior Check covered by Harness', reason] : [lead, reason]
}

// null when no receipt matches the Unit, or when its newest Build started after the receipt (a Retry
// whose checks have not run yet). Unknown statuses read `pending`: fail closed, never `pass`.
export function resolveUnitMechanicalVerification(unit: UnitCheckTarget | null | undefined, gates: unknown, trailRows: unknown = null): UnitChecks | null {
  const u = unit || {}
  const n = findUnitGate(u, gates, trailRows)
  if (!n || buildAfterGate(u, n)) return null
  const ciState = checkGroupStatus(n.ci, 'pending', n.live)
  const status = unitCheckStatus(n, ciState)
  const fastPath = n.fastMode && status === 'pass' && n.harness === 'pass'
  const harness = harnessCheckGroup(n, fastPath)
  const formal = { state: checkGroupStatus(n.formal, 'skipped', n.live), ...n.timings.formal }
  const ci = ciCheckGroup(n, ciState)
  const [lead, reason] = checksLead(n, status, fastPath, [harness, formal, ci])
  const timing = { live: n.live, startedAt: n.startedAt, durationS: n.durationS, hooks: n.hooks }
  return { status, ...timing, fastPath, blocked: status === 'fail' || status === 'pending', localFailed: n.localFailed, harness, formal, ci, lead, reason, decisionId: n.decisionId, headSha: n.headSha }
}

const QUEUED_TIMING: CheckTiming = { startedAt: null, durationS: null }

/** The Mechanical Verification of a Unit before any run or receipt applies (pre-verify, or after a Retry reset). */
export const QUEUED_CHECKS: UnitChecks = Object.freeze({
  status: 'queued', live: false, fastPath: false, blocked: false, localFailed: false, ...QUEUED_TIMING,
  harness: { state: 'queued', n: null, ...QUEUED_TIMING },
  formal: { state: 'queued', ...QUEUED_TIMING },
  ci: { state: 'queued', n: null, policy: null, ...QUEUED_TIMING },
  hooks: [], lead: null, reason: null, decisionId: null, headSha: null
})

// The always-visible stage: the resolved checks, else the canonical `queued` view.
export const displayUnitChecks = (checks: UnitChecks | null | undefined): UnitChecks => checks ?? QUEUED_CHECKS

// Mechanical Verification is local-only: remote CI lives on the Merge Gate (`pure/ci.ts`).
const CHECK_GROUP_KEYS: readonly CheckGroupKey[] = ['harness', 'formal']

const checkGroupState = (c: UnitChecks, k: CheckGroupKey) => c[k].state

// The check group holding blocked checks: the first failing one (Harness → Formal), else the first
// pending one. Unblocked checks, or checks held only by the CI pre-gate, hold nothing.
export function blockingCheckGroup(c: UnitChecks): CheckGroupKey | null {
  if (!c.blocked) return null
  return CHECK_GROUP_KEYS.find(k => checkGroupState(c, k) === 'fail') ?? CHECK_GROUP_KEYS.find(k => checkGroupState(c, k) === 'pending') ?? null
}

const LOCAL_HOLD: ReadonlySet<unknown> = new Set(['fail', 'pending'])

/** Checks held only by the CI pre-gate: no local failure fact, Harness and Formal clear, while CI waits or fails. */
export const ciOnlyHold = (c: UnitChecks): boolean =>
  c.blocked && c.localFailed === false && LOCAL_HOLD.has(c.ci.state) && !LOCAL_HOLD.has(c.harness.state) && !LOCAL_HOLD.has(c.formal.state)

/** The local-only Mechanical Verification view: a CI pre-gate hold shows on AI Verification, never here. */
export function localChecksView(c: UnitChecks): UnitChecks {
  if (!ciOnlyHold(c)) return c
  const skipped = c.harness.state === 'skipped'
  return { ...c, status: skipped ? 'skipped' : 'pass', blocked: false, lead: skipped ? 'No Harness in this repository' : null, reason: null }
}

const CHECK_GROUP_LABEL: Readonly<Record<CheckGroupKey, string>> = { harness: 'Harness', formal: 'Formal Check' }

const CHECK_GROUP_TONE: Readonly<Record<string, string>> = { pass: 'ok', fast: 'ok', fail: 'bad', pending: 'run', running: 'run' }

const checkGroupTone = (state: string) => (Object.hasOwn(CHECK_GROUP_TONE, state) ? CHECK_GROUP_TONE[state]! : 'wait')

const ofTotal = (n: string | null, what: string) => {
  const [a, b] = (n || '').split('/')
  return a && b ? `${a} of ${b} ${what} passed` : null
}

const HARNESS_DETAIL: Readonly<Record<string, string>> = { pass: 'All required hooks passed', fast: 'Fast-path: Behavior Check covered by Harness', fail: 'Harness failed', pending: 'Waiting for the Harness', skipped: 'No Harness in this repository', queued: 'Waiting to start', running: 'Running required hooks' }

const FORMAL_DETAIL: Readonly<Record<string, string>> = { pass: 'Formal specs in sync with this commit', fail: 'Formal Check failed or out of sync', pending: 'Waiting for the Formal Check', skipped: 'No formal specs declared', queued: 'Waiting to start', running: 'Checking formal specs' }

const fixed = (table: Readonly<Record<string, string>>, state: string) => (Object.hasOwn(table, state) ? table[state]! : 'Status unknown')

// A failing Harness reads `P of T hooks passed` only when hooks failed; otherwise the Held reason (or a fixed
// phrase), so a direct `{ state: 'fail', n: '19/19' }` never reads `19 of 19 hooks passed`.
function failingHarnessDetail(c: UnitChecks) {
  const r = parseRatio(c.harness.n)
  if (r && r[0] < r[1]) return `${r[0]} of ${r[1]} hooks passed`
  return c.reason || (r && r[1] > 0 ? allHooksPassedText(r[1]) : fixed(HARNESS_DETAIL, 'fail'))
}

function harnessDetail(c: UnitChecks) {
  const h = c.harness
  if (h.state === 'fast') return fixed(HARNESS_DETAIL, 'fast')
  if (h.state === 'fail') return failingHarnessDetail(c)
  return ofTotal(h.n, 'hooks') ?? fixed(HARNESS_DETAIL, h.state)
}

const checkGroupDetail = (c: UnitChecks, k: CheckGroupKey) => (k === 'harness' ? harnessDetail(c) : fixed(FORMAL_DETAIL, c.formal.state))

// The 2-row Mechanical Verification breakdown: Title Case values, a scrubbed one-line summary per check group (only
// counts and fixed phrases), and the `Held` lead / reason on the blocking check group.
export function checkGroupRows(c: UnitChecks): CheckGroupRow[] {
  const values = checkValues(c)
  const blocking = blockingCheckGroup(c)
  return CHECK_GROUP_KEYS.map((key): CheckGroupRow => {
    const state = checkGroupState(c, key)
    const held = key === blocking
    return { key, label: CHECK_GROUP_LABEL[key], state, value: values[key], tone: checkGroupTone(state), detail: checkGroupDetail(c, key), heldLead: held ? c.lead || 'AI checks held' : null, heldReason: held ? c.reason : null }
  })
}

// GET /repos repo + defaults → CI pre-gate display; unknown or invalid → effective null ("—").
export function resolveGateVerifyOnCi(repo: unknown, defaults: unknown): CiPreGateView {
  const r = isPlainRecord(repo) ? repo : {}
  const value = ciPreGateOf(r.gate_verify_on_ci)
  let effective = value
  if (!effective) effective = Object.hasOwn(r, 'effective_gate_verify_on_ci') ? ciPreGateOf(r.effective_gate_verify_on_ci) : ciPreGateOf(recordOr(defaults).gate_verify_on_ci)
  return { value, inherited: !value, effective }
}

const plainHas = (v: unknown, k: string) => isPlainRecord(v) && Object.hasOwn(v, k)

// Older backends never send the CI pre-gate keys: render nothing rather than an unknown policy.
export const hasCiPreGate = (repo: unknown, defaults: unknown) =>
  ['gate_verify_on_ci', 'effective_gate_verify_on_ci'].some(k => plainHas(repo, k)) || plainHas(defaults, 'gate_verify_on_ci')
