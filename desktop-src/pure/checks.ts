// --- Automated Checks (`deterministic_verify`) view -----------------------------------------
// GET /cards `workstreams[tenant].deterministic_gates` (newest per target) or, on older backends, the
// newest active `deterministic_verify` /trail row → one Unit's scrubbed view. Only enums, counts and the
// fixed phrases below ever reach the sidebar: never errors, paths, filenames or raw output.
import type { Card, CheckPillar, CheckPillarKey, CheckPillarRow, CiPreGateView, TrailDecision, UnitChecks, UnitCheckTarget } from '../types/domain'
import { HEX_SHA, arrayOr, isPlainRecord, recordOr } from './barrier'
import { latestCard, posInt } from './cards'
import { CI_PREGATE_OPTIONS } from './constants'
import { low, plural, trailMs } from './formatters'
import { checkValues } from './pipeline'

type Wire = Readonly<Record<string, unknown>>

export const CHECK_STATUSES: ReadonlySet<unknown> = new Set(['pass', 'fail', 'pending', 'skipped'])

export const isCheckStatus = (s: unknown): s is string => typeof s === 'string' && CHECK_STATUSES.has(s)

const checkStatus = (s: unknown, dflt: string) => (isCheckStatus(s) ? s : dflt)

export const statusOf = (v: unknown) => (typeof v === 'string' ? v : v && typeof v === 'object' ? recordOr(v).status : undefined)

const countOf = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0)

const ratio = (a: number, b: number) => (b > 0 ? `${a}/${b}` : null)

export const isCiPreGate = (v: unknown): v is string => typeof v === 'string' && CI_PREGATE_OPTIONS.includes(v)

const ciPreGateOf = (v: unknown) => (isCiPreGate(v) ? v : null)

// Only a 7-40 char hex commit ever reaches the sidebar (lower-cased); anything else fails closed to null.
export const headShaOf = (v: unknown): string | null => (typeof v === 'string' && HEX_SHA.test(v) ? v.toLowerCase() : null)

// Canonical `owner-repo` slug (the backend's `repo_slug`): `acme/api` and `acme-api` name one repository.
const repoKey = (r: unknown) => low(r).replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)

// A repo-scoped Unit only takes a receipt naming the same repository (a repo-less receipt never matches),
// so same-number PRs from distinct repositories in one workstream never share Automated Checks.
function gateMatchesUnit(g: Wire, unit: UnitCheckTarget, gateRepo: unknown) {
  const want = repoKey(unit.repo)
  if (want && repoKey(gateRepo) !== want) return false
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

// One GET /cards summary or raw trail receipt → the same flat shape (both wire forms, fail closed).
function normalizeGate(g: Wire, decisionId: unknown) {
  const counts = isPlainRecord(g.counts) ? g.counts : {}
  return {
    status: g.status,
    harnessPresent: g.harness_present,
    targetMode: g.target_mode,
    harness: statusOf(g.local_layer_a),
    ...harnessCounts(g, counts),
    ...formalFields(g, counts),
    ...ciFields(g, counts),
    ...loosenFields(g, counts),
    fastMode: g.blackbox_mode === 'layer_a_deterministic',
    headSha: headShaOf(g.head_sha),
    ts: g.ts,
    decisionId: typeof decisionId === 'string' ? decisionId : null
  }
}

type NormalizedGate = ReturnType<typeof normalizeGate>

const isActiveReceipt = (d: unknown): d is TrailDecision & { evidence: Wire } =>
  isPlainRecord(d) && d.decision === 'deterministic_verify' && !d.is_superseded && !!d.evidence && typeof d.evidence === 'object'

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

type PillarState = { state: string; n?: string | null }

const failedText = (label: string, n: string | null | undefined) => (n ? `${label} failed (${n} checks passed)` : `${label} failed`)

const formalFailText = (n: NormalizedGate) => (n.formalInSync ? 'Formal Check failed' : `Formal Check out of sync (${n.formalStale || 1} of ${n.formalHooks || 1} stale)`)

function failReason(n: NormalizedGate, harness: PillarState, formal: PillarState, ci: PillarState) {
  if (n.loosened) return `Gate Loosening detected (${plural(n.findings || 1, 'finding', 'findings')})`
  if (harness.state === 'fail') return failedText('Harness', harness.n)
  if (formal.state === 'fail') return formalFailText(n)
  if (ci.state === 'fail') return failedText('GitHub CI', ci.n)
  return 'Automated Checks failed'
}

function gateReason(n: NormalizedGate, status: string, harness: PillarState, formal: PillarState, ci: PillarState): [string | null, string | null] {
  if (status === 'fail') return ['AI checks held', failReason(n, harness, formal, ci)]
  if (status === 'pending') return ['Waiting on GitHub CI', `${plural(n.ciPending, 'check', 'checks')} pending`]
  if (status === 'skipped') return ['No Harness in this repository', 'AI checks run directly']
  return [null, null]
}

// Without a Harness only the Harness pillar is skipped: a failing or pending receipt (or GitHub CI)
// still holds the Unit; the overall `skipped` display is reserved for an otherwise clean receipt.
function noHarnessStatus(status: string, ciState: string) {
  if (status !== 'pass' && status !== 'skipped') return status
  return ciState === 'fail' || ciState === 'pending' ? ciState : 'skipped'
}

function unitCheckStatus(n: NormalizedGate, ciState: string) {
  const status = checkStatus(n.status, 'pending')
  return n.harnessPresent === false ? noHarnessStatus(status, ciState) : status
}

function harnessPillar(n: NormalizedGate, fastPath: boolean): CheckPillar {
  const noHarness = n.harnessPresent === false
  let state = noHarness ? 'skipped' : n.loosened ? 'fail' : checkStatus(n.harness, 'pending')
  if (fastPath && state === 'pass') state = 'fast'
  return { state, n: n.loosened || noHarness ? null : ratio(n.harnessPassed, n.harnessTotal) }
}

function ciPillar(n: NormalizedGate, state: string): UnitChecks['ci'] {
  return { state, n: state === 'skipped' ? null : ratio(n.ciPassed, n.ciPassed + n.ciFailed + n.ciPending), policy: n.ciPolicy }
}

// A Unit whose newest Build started after the receipt is a Retry whose checks have not run yet.
function buildAfterGate(unit: UnitCheckTarget, n: NormalizedGate) {
  const gateAt = trailMs(n.ts)
  const impl = latestCard(arrayOr(unit.cards).filter((c): c is Card => isPlainRecord(c) && c.phase === 'implement'))
  return !!impl && gateAt !== null && Number.isFinite(gateAt) && Number(impl.created_at) * 1000 > gateAt
}

function checksLead(n: NormalizedGate, status: string, fastPath: boolean, pillars: [PillarState, PillarState, PillarState]): [string | null, string | null] {
  const [lead, reason] = gateReason(n, status, ...pillars)
  if (lead) return [lead, reason]
  if (fastPath) return ['Behavior Check covered by Harness', reason]
  return status === 'pass' && n.targetMode === 'local' ? ['Local branch', 'GitHub CI skipped'] : [lead, reason]
}

// null when no receipt matches the Unit, or when its newest Build started after the receipt (a Retry
// whose checks have not run yet). Unknown statuses read `pending`: fail closed, never `pass`.
export function resolveUnitPhase3a(unit: UnitCheckTarget | null | undefined, gates: unknown, trailRows: unknown = null): UnitChecks | null {
  const u = unit || {}
  const n = findUnitGate(u, gates, trailRows)
  if (!n || buildAfterGate(u, n)) return null
  const ciState = checkStatus(n.ci, 'pending')
  const status = unitCheckStatus(n, ciState)
  const fastPath = n.fastMode && status === 'pass'
  const harness = harnessPillar(n, fastPath)
  const formal = { state: checkStatus(n.formal, 'skipped') }
  const ci = ciPillar(n, ciState)
  const [lead, reason] = checksLead(n, status, fastPath, [harness, formal, ci])
  return { status, fastPath, blocked: status === 'fail' || status === 'pending', harness, formal, ci, lead, reason, decisionId: n.decisionId, headSha: n.headSha }
}

const PILLAR_KEYS: readonly CheckPillarKey[] = ['harness', 'formal', 'ci']

const PENDING_ORDER: readonly CheckPillarKey[] = ['ci', 'harness', 'formal']

const pillarState = (c: UnitChecks, k: CheckPillarKey) => c[k].state

// The pillar holding blocked checks: the first failing one (Harness → Formal → CI), else the first
// pending one (CI → Harness → Formal). Unblocked checks hold nothing.
export function blockingCheckPillar(c: UnitChecks): CheckPillarKey | null {
  if (!c.blocked) return null
  return PILLAR_KEYS.find(k => pillarState(c, k) === 'fail') ?? PENDING_ORDER.find(k => pillarState(c, k) === 'pending') ?? null
}

const PILLAR_LABEL: Readonly<Record<CheckPillarKey, string>> = { harness: 'Harness', formal: 'Formal Check', ci: 'GitHub CI' }

const PILLAR_TONE: Readonly<Record<string, string>> = { pass: 'ok', fast: 'ok', fail: 'bad', pending: 'run' }

const pillarTone = (state: string) => (Object.hasOwn(PILLAR_TONE, state) ? PILLAR_TONE[state]! : 'wait')

const ofTotal = (n: string | null, what: string) => {
  const [a, b] = (n || '').split('/')
  return a && b ? `${a} of ${b} ${what} passed` : null
}

const HARNESS_DETAIL: Readonly<Record<string, string>> = { pass: 'All required hooks passed', fast: 'Fast-path: Behavior Check covered by Harness', fail: 'Harness failed', pending: 'Waiting for the Harness', skipped: 'No Harness in this repository' }

const FORMAL_DETAIL: Readonly<Record<string, string>> = { pass: 'Formal specs in sync with this commit', fail: 'Formal Check failed or out of sync', pending: 'Waiting for the Formal Check', skipped: 'No formal specs declared' }

const CI_DETAIL: Readonly<Record<string, string>> = { pass: 'GitHub CI passed', fail: 'GitHub CI failed', pending: 'Waiting on GitHub CI', skipped: 'GitHub CI skipped' }

const fixed = (table: Readonly<Record<string, string>>, state: string) => (Object.hasOwn(table, state) ? table[state]! : 'Status unknown')

function harnessDetail(h: CheckPillar) {
  if (h.state === 'fast') return fixed(HARNESS_DETAIL, 'fast')
  return ofTotal(h.n, 'hooks') ?? fixed(HARNESS_DETAIL, h.state)
}

function ciDetail(ci: UnitChecks['ci']) {
  const counts = ci.state === 'skipped' ? null : ofTotal(ci.n, 'checks')
  const base = counts ?? fixed(CI_DETAIL, ci.state)
  return ci.policy ? `${base} · CI pre-gate ${ci.policy}` : base
}

function pillarDetail(c: UnitChecks, k: CheckPillarKey) {
  if (k === 'harness') return harnessDetail(c.harness)
  return k === 'formal' ? fixed(FORMAL_DETAIL, c.formal.state) : ciDetail(c.ci)
}

// The 3-row Automated Checks breakdown: Title Case values, a scrubbed one-line summary per pillar (only
// counts, CI pre-gate policy and fixed phrases), and the `Held` lead / reason on the blocking pillar.
export function checkPillarRows(c: UnitChecks): CheckPillarRow[] {
  const values = checkValues(c)
  const blocking = blockingCheckPillar(c)
  return PILLAR_KEYS.map((key): CheckPillarRow => {
    const state = pillarState(c, key)
    const held = key === blocking
    return { key, label: PILLAR_LABEL[key], state, value: values[key], tone: pillarTone(state), detail: pillarDetail(c, key), heldLead: held ? c.lead || 'AI checks held' : null, heldReason: held ? c.reason : null }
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
