import type { AuditFindingView, Card, AuditSummary, DecisionDraft, DecisionDraftErrors, Evidence, EvidencePill, HumanDecisionBody, LooseDecisionDraft, SupersessionChainView, TrailDayGroup, TrailDecision, TrailFilters, TrailFold, TrailImportance, TrailListItem } from '../types/domain'
import { barrierStr, canonicalField, canonicalWorkstreamRow, fieldOf, isPlainRecord, mentionsHoldout, safeEvidence, stripHoldout, withCanonicalKey } from './barrier'
import { isCheckStatus, isCiPreGate, isMechanicalOnlyMode, isMechanicalVerifyDecision, statusOf } from './checks'
import { ATTENTION_IMPORTANCE_RESULTS, ATTENTION_RESULTS, AUDIT_KINDS, AUDIT_KIND_LABEL, AUDIT_SEVERITY, EVIDENCE_MAX_BYTES, HUMAN_DECISION_PHASES, ROUTINE_DECISIONS, ROUTINE_KEEP_RESULTS, WORKSTREAM_SLUG_RE, TRAIL_KNOWN_EVIDENCE, TRAIL_LIMIT, TRAIL_TONE } from './constants'
import { dayKeyOfMs, fmtIdle, fmtTrailClock, low, normalizeWirePhase, phaseDisplayLabel, trailMs, utf8Bytes, wsName } from './formatters'
import type { ForgeLinks } from './forge'
import { changeLabel, changeUrl, issueUrl } from './forge'
import { describeSaveError } from './repos'

type Decision = TrailDecision | null | undefined

/** Audit-flagged decision ids (`summarizeTrailAudit().ids`). */
type AuditIds = ReadonlySet<unknown> | null | undefined

export const resultTone = (r: unknown) => TRAIL_TONE[String(r || '').toLowerCase()] || null

// Decision History titles for the common codes (DESIGN.md); everything else is humanized.
const DECISION_TITLES: Readonly<Record<string, string>> = {
  change_gate: 'Change gate check', bootstrap_verify: 'Bootstrap verify', land_change: 'Change landed', countersign_rejection: 'Rejection countersigned', publish_change: 'Publish change',
  restack_change: 'Change restacked', close_change: 'Change closed',
  // Historical read-only pre-rename trail.db codes read like their canonical names.
  pr_gate: 'Change gate check', merge_pr: 'Change landed', publish_pr: 'Publish change', restack_pr: 'Change restacked',
  close_pr: 'Change closed',
  start_workstream: 'Start workstream', approve_design: 'Design approved', request_design_revision: 'Design revision requested',
  verify_code_verdict: 'Code check verdict', verify_behavior_verdict: 'Behavior check verdict', verify_diff_verdict: 'Code check verdict', verify_blackbox_verdict: 'Behavior check verdict', verify_panel_consensus: 'Panel consensus', escape_detected: 'Escape detected',
  harness_audit: 'Harness audit', spawn_verify: 'Spawn verification', spawn_build: 'Spawn build', spawn_implement: 'Spawn build',
  arena_synthesis: 'Arena synthesis', gate_policy_change: 'Gate policy change', override_gate: 'Human gate override',
  archive_workstream: 'Workstream archived',
  mechanical_verify: 'Automated checks', deterministic_verify: 'Automated checks'
}

// "pr_merged" -> "PR merged"
export function humanDecision(code: unknown): string {
  if (Object.hasOwn(DECISION_TITLES, String(code))) return DECISION_TITLES[String(code)]!
  const s = String(code || '').replace(/_/g, ' ').trim()
  return (s.charAt(0).toUpperCase() + s.slice(1)).replace(/\b(pr|Pr)\b/g, 'PR')
}

// A row needs a non-empty string id: anything else could not key, link or render as an identifier.
const isDecisionRow = (d: unknown): d is TrailDecision => !!d && typeof d === 'object' && typeof fieldOf(d, 'id') === 'string' && fieldOf(d, 'id') !== ''

/** A `/trail` row read across eras: canonical `workstream` when present (even null: fail closed), else historical `tenant`. */
export const canonicalDecision = (d: TrailDecision): TrailDecision => canonicalWorkstreamRow(d)

/** `/trail` `summary.by_workstream`, else the historical `by_tenant`; anything but an object reads as none. */
export function trailWorkstreamCounts(summary: unknown): Readonly<Record<string, unknown>> {
  const counts = canonicalField(summary, 'by_workstream', 'by_tenant')
  return isPlainRecord(counts) ? counts : {}
}

// Newest first; ties keep the API order (already newest-first by ts, rowid).
export function trailDecisions(data: unknown): TrailDecision[] {
  const decisions = fieldOf(data, 'decisions')
  const list = Array.isArray(decisions) ? decisions.filter(isDecisionRow).map(canonicalDecision) : []
  return list.map((d, i): [TrailDecision, number] => [d, i]).sort((a, b) => (trailMs(b[0].ts) ?? 0) - (trailMs(a[0].ts) ?? 0) || a[1] - b[1]).map(x => x[0])
}

// The forge link base of a decision's repo_slug: its registered repository only (by slug or path). An
// unregistered or local-forge repository gets no change / issue link (never a guessed forge host).
export const trailForgeLinks = (slug: unknown, linksBySlug: ReadonlyMap<string, ForgeLinks> | null | undefined): ForgeLinks | null =>
  linksBySlug?.get(low(slug)) ?? null

const evidenceList = (v: unknown): unknown[] => (Array.isArray(v) ? v.filter((x: unknown) => x != null && x !== '') : [])

const evidenceCount = (v: unknown): number => (Array.isArray(v) ? evidenceList(v).length : typeof v === 'number' && Number.isSafeInteger(v) && v > 0 ? v : 0)

const isArenaDecision = (d: Decision, e: Evidence) => /(^|_)arena(_|$)/.test(String(d?.decision || '')) || (e.arena_id != null && e.arena_id !== '')

const isIntakeDecision = (d: Decision) => /^issue_intake/.test(String(d?.decision || ''))

// --- evidence pills -------------------------------------------------------------

type PillBody = Omit<EvidencePill, 'key' | 'title'> & { title?: string }

/** Workflow-event pill accumulator: the scrubbed evidence, the keys already rendered and the pills so far. */
interface PillCtx {
  e: Evidence
  used: Set<string>
  out: EvidencePill[]
}

const evHas = (e: Evidence, k: string) => e[k] != null && e[k] !== ''

const shortEvidence = (v: unknown) => String(v).slice(0, 32)

const scalarEvidence = (e: Evidence, k: string) => evHas(e, k) && typeof e[k] !== 'object'

function addPill(ctx: PillCtx, key: string, pill: PillBody, keys: readonly string[] = [key]) {
  keys.forEach(k => ctx.used.add(k))
  const v = ctx.e[key]
  ctx.out.push({ key, title: `${key} ${Array.isArray(v) ? v.join(', ') : v}`, ...pill })
}

function startWorkstreamPills(d: Decision, ctx: PillCtx) {
  if (d?.decision !== 'start_workstream') return
  const { e, used } = ctx
  used.add('mode'); used.add('kind'); used.add('read_only')
  // Historical rows spell the mode `kind`; a present `mode` wins even when malformed (fail closed).
  const key = Object.hasOwn(e, 'mode') ? 'mode' : 'kind'
  const mode = e[key]
  if (evHas(e, key) && typeof mode === 'string') addPill(ctx, key, { label: 'mode', text: shortEvidence(mode), tone: 'info' })
  if (e.read_only === true) addPill(ctx, 'read_only', { text: 'read-only', tone: 'warn' })
}

function arenaCandidatesPill(ctx: PillCtx) {
  const candidates = ctx.e.candidates
  if (!Array.isArray(candidates) || !candidates.length) return
  const vendors = candidates.map(c => (c && typeof c === 'object' ? fieldOf(c, 'vendor') : c)).filter((v): v is string => typeof v === 'string' && v !== '')
  const text = vendors.length && vendors.length <= 3 && vendors.length === candidates.length ? vendors.join(' · ') : String(candidates.length)
  addPill(ctx, 'candidates', { label: 'candidates', text: shortEvidence(text), title: `candidates ${vendors.join(', ') || candidates.length}` })
}

function arenaPills(d: Decision, ctx: PillCtx) {
  const { e } = ctx
  if (!isArenaDecision(d, e)) return
  if (scalarEvidence(e, 'arena_id')) addPill(ctx, 'arena_id', { label: 'arena', text: shortEvidence(e.arena_id) })
  if (scalarEvidence(e, 'target')) addPill(ctx, 'target', { label: 'target', text: shortEvidence(e.target) })
  arenaCandidatesPill(ctx)
  if (scalarEvidence(e, 'judge_vendor')) addPill(ctx, 'judge_vendor', { label: 'judge', text: shortEvidence(e.judge_vendor) })
}

function intakeIssuePill(ctx: PillCtx, links: ForgeLinks | null | undefined) {
  const { e } = ctx
  if (!evHas(e, 'issue_number')) return
  const n = Number(e.issue_number)
  const href = issueUrl(links, n)
  addPill(ctx, 'issue_number', href
    ? { text: `#${n}`, href, title: `Open ${links?.repo} issue #${n}` }
    : { label: 'issue', text: `#${shortEvidence(e.issue_number)}` })
}

const intakeVerdictTone = (v: string) => (v === 'verified_fix' ? 'ok' : v === 'fix_incomplete' ? 'bad' : undefined)

function intakeVerdictPill(ctx: PillCtx) {
  if (!scalarEvidence(ctx.e, 'verdict')) return
  const v = String(ctx.e.verdict)
  addPill(ctx, 'verdict', { label: 'verdict', text: shortEvidence(v), tone: intakeVerdictTone(v) })
}

const INTAKE_FLAGS = [['stop_the_line', 'stop the line', 'bad'], ['actionable', 'actionable', 'info']] as const

function intakeFlagPills(ctx: PillCtx) {
  for (const [key, text, tone] of INTAKE_FLAGS) {
    ctx.used.add(key)
    const v = ctx.e[key]
    const n = Array.isArray(v) ? evidenceList(v).length : 0
    if (v === true || n) addPill(ctx, key, { text: n ? `${text} ${n}` : text, tone })
  }
}

const positiveCount = (x: unknown) => (typeof x === 'number' && Number.isSafeInteger(x) && x > 0 ? x : 0)

function intakeCountPill(ctx: PillCtx) {
  const { e } = ctx
  ctx.used.add('counts')
  const issues = evidenceCount(e.issue_numbers) ||
    (isPlainRecord(e.counts) ? Object.values(e.counts).reduce((s: number, x) => s + positiveCount(x), 0) : 0)
  if (issues || evHas(e, 'issue_numbers')) addPill(ctx, 'issue_numbers', { label: 'issues', text: String(issues), title: `issues ${issues}` }, ['issue_numbers', 'counts'])
}

function intakePills(d: Decision, links: ForgeLinks | null | undefined, ctx: PillCtx) {
  if (!isIntakeDecision(d)) return
  intakeIssuePill(ctx, links)
  intakeVerdictPill(ctx)
  intakeFlagPills(ctx)
  intakeCountPill(ctx)
}

function skillEvalWinnerPill(ctx: PillCtx) {
  const { e, used } = ctx
  const winner = evHas(e, 'winner_label') ? e.winner_label : e.winner
  used.add('winner'); used.add('winner_label')
  if (winner != null && winner !== '' && winner !== 'none' && typeof winner !== 'object') {
    addPill(ctx, evHas(e, 'winner_label') ? 'winner_label' : 'winner', { label: 'winner', text: shortEvidence(winner), tone: winner === 'tie' ? 'warn' : 'ok' }, ['winner', 'winner_label'])
  }
}

function skillEvalDisqualifiedPill(ctx: PillCtx) {
  const { e } = ctx
  const dq = Array.isArray(e.disqualified) ? evidenceList(e.disqualified).filter(x => typeof x !== 'object') : (scalarEvidence(e, 'disqualified') && e.disqualified !== false ? [e.disqualified] : [])
  ctx.used.add('disqualified')
  if (dq.length) addPill(ctx, 'disqualified', { label: 'disqualified', text: shortEvidence(dq.join(', ')), tone: 'bad' })
}

function skillEvalPills(d: Decision, ctx: PillCtx) {
  if (d?.decision !== 'skill_eval') return
  const { e } = ctx
  ctx.used.add('verdict')
  skillEvalWinnerPill(ctx)
  skillEvalDisqualifiedPill(ctx)
  if (scalarEvidence(e, 'eval_phase')) addPill(ctx, 'eval_phase', { label: 'eval phase', text: shortEvidence(e.eval_phase) })
  if (scalarEvidence(e, 'decided_by')) addPill(ctx, 'decided_by', { label: 'decided by', text: shortEvidence(e.decided_by) })
}

// Workflow-event structured pills (start_workstream, arena, issue intake, skill eval). Marks handled keys in `used`.
function workflowEventPills(d: Decision, e: Evidence, links: ForgeLinks | null | undefined, used: Set<string>): EvidencePill[] {
  const ctx: PillCtx = { e, used, out: [] }
  startWorkstreamPills(d, ctx)
  arenaPills(d, ctx)
  intakePills(d, links, ctx)
  skillEvalPills(d, ctx)
  return ctx.out
}

// The decision's evidence object; anything else (missing, array, scalar) reads as empty.
const decisionEvidence = (d: Decision): Evidence => (d?.evidence && typeof d.evidence === 'object' && !Array.isArray(d.evidence) ? d.evidence : {})

// A change id is a finite number or a non-blank string; anything else (objects, booleans) is never coerced.
const changeIdOf = (v: unknown): number | string | null => ((typeof v === 'number' && Number.isFinite(v)) || (typeof v === 'string' && v.trim() !== '') ? v : null)

// A numbered Change links on its repository's own forge; a local forge `change_id` is its branch (no link).
function changePill(e: Evidence, links: ForgeLinks | null | undefined): EvidencePill | null {
  const key = changeIdOf(e.change_id) != null ? 'change_id' : 'pr_number'
  const v = changeIdOf(e[key])
  if (v == null) return null
  if (key === 'change_id' && typeof v === 'string' && !/^\d+$/.test(v)) return { key, label: 'branch', text: v.slice(0, 48), title: `${key} ${v}` }
  const href = changeUrl(links, Number(v))
  return { key, text: changeLabel(links, v), href, title: href ? `Open ${links?.repo}#${v}` : `${key} ${v}` }
}

function branchPill(e: Evidence): EvidencePill | null {
  const hasBase = scalarEvidence(e, 'base_branch')
  if (scalarEvidence(e, 'branch')) {
    return {
      key: 'branch',
      label: 'branch',
      text: String(e.branch).slice(0, 48) + (hasBase ? ` → ${e.base_branch}` : ''),
      title: `branch ${e.branch}` + (hasBase ? ` → base ${e.base_branch}` : '')
    }
  }
  return hasBase ? { key: 'base_branch', label: 'base branch', text: String(e.base_branch).slice(0, 32), title: `base_branch ${e.base_branch}` } : null
}

// Change, head, branch -> base and draft pills.
function deliveryPills(e: Evidence, links: ForgeLinks | null | undefined, out: EvidencePill[]) {
  const change = changePill(e, links)
  if (change) out.push(change)
  if (evHas(e, 'head_sha')) out.push({ key: 'head_sha', text: String(e.head_sha).slice(0, 7), title: `head_sha ${e.head_sha}` })
  const branch = branchPill(e)
  if (branch) out.push(branch)
  if (e.draft === true) out.push({ key: 'draft', text: 'draft', title: 'draft true' })
}

// Patch, test, escape, watchdog and card pills.
function signalPills(e: Evidence, out: EvidencePill[]) {
  if (evHas(e, 'patch_id')) out.push({ key: 'patch_id', label: 'patch-id', text: String(e.patch_id).slice(0, 7), title: `patch_id ${e.patch_id}` })
  if (evHas(e, 'tests_passed')) out.push({ key: 'tests_passed', text: `${e.tests_passed} pass`, tone: 'ok', title: `tests_passed ${e.tests_passed}` })
  if (evHas(e, 'tests_failed') && Number(e.tests_failed) !== 0) out.push({ key: 'tests_failed', text: `${e.tests_failed} fail`, tone: 'bad', title: `tests_failed ${e.tests_failed}` })
  if (evHas(e, 'escaped_from')) out.push({ key: 'escaped_from', label: 'escaped from', text: String(e.escaped_from), title: `escaped_from ${e.escaped_from}` })
  if (evHas(e, 'side_effect_age_s')) out.push({ key: 'side_effect_age_s', label: 'idle', text: fmtIdle(e.side_effect_age_s), tone: 'bad', title: `side_effect_age_s ${e.side_effect_age_s}` })
  if (evHas(e, 'worker_pid')) out.push({ key: 'worker_pid', label: 'pid', text: String(e.worker_pid), title: `worker_pid ${e.worker_pid}` })
  if (evHas(e, 'card_id')) out.push({ key: 'card_id', text: String(e.card_id), title: `card_id ${e.card_id}` })
}

// Every remaining scalar evidence key, in evidence order.
function otherEvidencePills(e: Evidence, used: Set<string>, out: EvidencePill[]) {
  for (const [k, v] of Object.entries(e)) {
    if (TRAIL_KNOWN_EVIDENCE.has(k) || used.has(k) || v == null || v === '' || typeof v === 'object') continue
    out.push({ key: k, label: k.replace(/_/g, ' '), text: String(v).slice(0, 32), title: `${k} ${v}` })
  }
}

// `mechanical_verify` (Automated checks) pills, in order: PR or branch → base, Harness, Formal, CI,
// Fast-path, short SHA. Only enums and the target reach a pill; the receipt's objects never fall through.
const AC_TONE: Readonly<Record<string, string>> = { pass: 'ok', fail: 'bad', pending: 'warn', skipped: 'muted' }

function acTargetPill(e: Evidence, links: ForgeLinks | null | undefined): EvidencePill | null {
  const n = Number(changeIdOf(e.pr_number))
  if (Number.isSafeInteger(n) && n > 0) {
    const href = changeUrl(links, n)
    return { key: 'pr_number', text: changeLabel(links, n), href, title: href ? `Open ${links?.repo}#${n}` : changeLabel(links, n) }
  }
  if (typeof e.branch !== 'string' || !e.branch) return null
  const base = typeof e.base_branch === 'string' && e.base_branch ? ` → ${e.base_branch}` : ''
  return { key: 'branch', text: `${e.branch.slice(0, 48)}${base}`, title: `Branch ${e.branch}${base}` }
}

function acStatusPill(key: string, label: string, full: string, v: unknown, extra = ''): EvidencePill | null {
  const s = statusOf(v)
  return isCheckStatus(s) ? { key, label, text: s, tone: AC_TONE[s], title: `${full} ${s}${extra}` } : null
}

const acCiPolicy = (e: Evidence) => {
  const policy = isPlainRecord(e.ci_gate) ? e.ci_gate.policy : undefined
  return statusOf(e.ci_gate) !== undefined && isCiPreGate(policy) ? ` · CI pre-gate ${policy}` : ''
}

function mechanicalVerifyPills(e: Evidence, links: ForgeLinks | null | undefined): EvidencePill[] {
  const out = [
    acTargetPill(e, links),
    acStatusPill('harness', 'Harness', 'Harness', e.mechanical_checks),
    acStatusPill('formal', 'Formal', 'Formal Check', e.formal_spec),
    acStatusPill('ci', 'CI', 'CI', e.ci_gate, acCiPolicy(e))
  ].filter((p): p is EvidencePill => !!p)
  // Only a passing Harness covers Behavior Check: a null / malformed / failing status earns no Fast-path pill.
  if (isMechanicalOnlyMode(e.blackbox_mode) && statusOf(e.mechanical_checks) === 'pass') out.push({ key: 'fast', text: 'Fast-path', tone: 'info', title: 'Behavior Check covered by Harness' })
  if (typeof e.head_sha === 'string' && e.head_sha) out.push({ key: 'head_sha', text: e.head_sha.slice(0, 7), title: 'Commit' })
  return out
}

/** start_workstream evidence with the historical `kind` dropped whenever a raw `mode` is present, so selecting
 *  before redaction keeps a scrubbed canonical mode from resurrecting the legacy one. */
function startWorkstreamModeSelected(d: Decision, e: Evidence): Evidence {
  if (d?.decision !== 'start_workstream' || !Object.hasOwn(e, 'mode')) return e
  const { kind: _legacy, ...rest } = e
  return rest
}

// Ordered evidence pills: { key, text, label?, tone?, href?, title }.
export function evidencePills(d: Decision, links: ForgeLinks | null | undefined): EvidencePill[] {
  if (isMechanicalVerifyDecision(d?.decision)) return mechanicalVerifyPills(safeEvidence(withCanonicalKey(decisionEvidence(d), 'mechanical_checks', 'local_layer_a')), links)
  const e = safeEvidence(startWorkstreamModeSelected(d, decisionEvidence(d)))
  const out: EvidencePill[] = []
  deliveryPills(e, links, out)
  signalPills(e, out)
  const used = new Set<string>()
  out.push(...workflowEventPills(d, e, links, used))
  otherEvidencePills(e, used, out)
  return out
}

export function trailWsLabel(workstream: string | null | undefined, ghRepos: Iterable<unknown>) {
  return wsName(workstream, ghRepos).slug
}

// Routine tick (the server `signal=key` exclusion): a non-human change_gate / bootstrap_verify row that
// supersedes nothing, is not an escape/retro and did not fail hard.
export function isRoutineDecision(d: Decision): boolean {
  return !!d && ROUTINE_DECISIONS.has(low(d.decision)) && low(d.actor) !== 'human' && !d.supersedes_id &&
    low(d.phase) !== 'escape' && low(d.phase) !== 'retro' && !ROUTINE_KEEP_RESULTS.has(low(d.result))
}

// Client mirror of `signal=attention`: active rows with an audit finding, or non-routine escapes,
// watchdog rows and escalating / failing results.
export function isAttentionDecision(d: Decision, auditIds: AuditIds): boolean {
  if (!d || d.is_superseded) return false
  if (auditIds?.has?.(d.id)) return true
  if (isRoutineDecision(d)) return false
  const phase = low(d.phase)
  return phase === 'escape' || phase === 'watchdog' || ATTENTION_RESULTS.has(low(d.result))
}

// Attention, Key, or Routine (DESIGN.md §1.6).
export function trailImportance(d: Decision, auditIds: AuditIds): TrailImportance {
  if (!d) return 'key'
  if (auditIds?.has?.(d.id) || ['escape', 'watchdog'].includes(low(d.phase)) || ATTENTION_IMPORTANCE_RESULTS.has(low(d.result)) || /override|policy/.test(low(d.decision))) return 'attention'
  return isRoutineDecision(d) ? 'routine' : 'key'
}

// Case-insensitive keyword match over the public row text. A query naming holdout never matches,
// so search cannot probe what the barrier withheld.
export function decisionMatchesQuery(d: Decision, q: unknown): boolean {
  const needle = String(q ?? '').trim().toLowerCase()
  if (!needle) return true
  if (!d || mentionsHoldout(needle)) return false
  let ev = ''
  try { ev = JSON.stringify(stripHoldout(d.evidence ?? {})) } catch { ev = '' }
  const fields: unknown[] = [d.decision, humanDecision(d.decision), d.why, d.result, d.card_id, d.workstream, d.repo_slug, d.id, d.phase, phaseDisplayLabel(d.phase), d.actor, ev]
  return fields.some(v => typeof v === 'string' && !mentionsHoldout(v) && v.toLowerCase().includes(needle))
}

function trailDayKey(ts: unknown) {
  const ms = trailMs(ts)
  return ms == null ? 'unknown' : dayKeyOfMs(ms)
}

// "Today · Nov 27", "Yesterday · Nov 26", then the ISO date.
function trailDayLabel(key: string, now = Date.now()) {
  if (key === 'unknown') return 'Unknown date'
  const [y, m, d] = key.split('-').map(Number)
  const short = new Date(y!, m! - 1, d).toLocaleDateString([], { month: 'short', day: 'numeric' })
  if (key === dayKeyOfMs(now)) return `Today · ${short}`
  if (key === dayKeyOfMs(now - 86400000)) return `Yesterday · ${short}`
  return key
}

function foldSummary(run: TrailDecision[]): TrailFold {
  const first = run[0]!
  const passed = run.filter(d => resultTone(d.result) === 'ok').length
  const blocked = run.filter(d => resultTone(d.result) === 'bad').length
  return {
    kind: 'fold',
    key: `fold:${first.id}`,
    decision: low(first.decision),
    phase: String(first.phase || ''),
    rows: run,
    count: run.length,
    passed,
    blocked,
    other: run.length - passed - blocked,
    from: fmtTrailClock(run[run.length - 1]!.ts),
    to: fmtTrailClock(first.ts)
  }
}

const isPresentDecision = (d: Decision): d is TrailDecision => Boolean(d)

// End (exclusive) of the run of routine rows sharing `list[i]`'s decision code and calendar day.
function routineRunEnd(list: TrailDecision[], i: number, isRoutine: (d: TrailDecision) => boolean) {
  const code = low(list[i]!.decision)
  const day = trailDayKey(list[i]!.ts)
  let j = i + 1
  while (j < list.length && isRoutine(list[j]!) && low(list[j]!.decision) === code && trailDayKey(list[j]!.ts) === day) j++
  return j
}

// Newest-first rows -> [{ kind: 'row', d } | { kind: 'fold', ... }]: two or more consecutive routine
// rows with the same decision code on the same calendar day fold into one summary chip.
export function foldRoutineDecisions(rows: readonly Decision[] | null | undefined, isRoutine: (d: TrailDecision) => boolean = isRoutineDecision): TrailListItem[] {
  const list = Array.isArray(rows) ? rows.filter(isPresentDecision) : []
  const out: TrailListItem[] = []
  for (let i = 0; i < list.length;) {
    const d = list[i]!
    if (isRoutine(d)) {
      const j = routineRunEnd(list, i, isRoutine)
      if (j - i >= 2) {
        out.push(foldSummary(list.slice(i, j)))
        i = j
        continue
      }
    }
    out.push({ kind: 'row', d })
    i++
  }
  return out
}

export function foldText(f: TrailFold) {
  const parts = [`${f.passed} passed`]
  if (f.blocked) parts.push(`${f.blocked} blocked`)
  if (f.other) parts.push(`${f.other} other`)
  return { lead: `${f.count} routine ${f.decision} checks`, detail: parts.join(', '), span: f.from === f.to ? f.to : `${f.from}–${f.to}` }
}

// Calendar-day groups (sticky headers) of folded rows.
export function groupTrailRows(rows: readonly Decision[] | null | undefined, now = Date.now()): TrailDayGroup[] {
  const days: { key: string; rows: TrailDecision[] }[] = []
  for (const d of Array.isArray(rows) ? rows : []) {
    if (!d) continue
    const key = trailDayKey(d.ts)
    let day = days[days.length - 1]
    if (!day || day.key !== key) {
      day = { key, rows: [] }
      days.push(day)
    }
    day.rows.push(d)
  }
  return days.map(day => ({ key: day.key, label: trailDayLabel(day.key, now), count: day.rows.length, items: foldRoutineDecisions(day.rows) }))
}

/** Every decision id any of `rows` reports superseded (`is_superseded`) or supersedes (`supersedes_id`), so a stale
 *  active copy of a row from one snapshot never outlives a supersession another snapshot knows about. */
export const supersededIds = (rows: readonly unknown[]): Set<unknown> =>
  new Set(rows.filter(isPlainRecord).flatMap(d => [d.is_superseded === true ? d.id : null, d.supersedes_id]).filter(id => id != null))

/** The plain-record rows no row of `rows` marks superseded (by id, across every snapshot merged into `rows`). */
export function unsupersededRows(rows: readonly unknown[]): Readonly<Record<string, unknown>>[] {
  const vetoed = supersededIds(rows)
  return rows.filter(isPlainRecord).filter(d => !vetoed.has(d.id))
}

// Follows `supersedes_id` from `d` through the loaded rows; a cycle or a 50-hop chain stops.
function supersessionChainOf(d: TrailDecision, byId: Map<unknown, TrailDecision>): SupersessionChainView {
  const priors: TrailDecision[] = []
  const missing: string[] = []
  const seen = new Set<unknown>([d.id])
  let id = d.supersedes_id
  while (id && !seen.has(id) && priors.length < 50) {
    seen.add(id)
    const p = byId.get(id)
    if (!p) {
      missing.push(String(id))
      break
    }
    priors.push(p)
    id = p.supersedes_id
  }
  return { priors, missing }
}

// { [correctionId]: { priors: [nearest original first ...], missing: [ids not loaded] } }. Follows
// `supersedes_id` transitively; a cycle or a 50-hop chain stops instead of looping.
export function buildSupersessionChains(rows: readonly Decision[] | null | undefined): Record<string, SupersessionChainView> {
  const byId = new Map<unknown, TrailDecision>()
  for (const d of Array.isArray(rows) ? rows : []) if (d && d.id && !byId.has(d.id)) byId.set(d.id, d)
  const chains: Record<string, SupersessionChainView> = {}
  for (const d of byId.values()) {
    if (!d.supersedes_id) continue
    chains[d.id] = supersessionChainOf(d, byId)
  }
  return chains
}

const isAuditLevel = (v: unknown): v is 'high' | 'medium' | 'low' => v === 'high' || v === 'medium' || v === 'low'

// One barrier-scrubbed finding, or null for an unknown kind or a withheld decision id.
function auditFindingView(f: unknown): AuditFindingView | null {
  if (!f || typeof f !== 'object') return null
  const kind = fieldOf(f, 'kind')
  const label = AUDIT_KIND_LABEL[String(kind)]
  if (!label) return null
  const id = barrierStr(fieldOf(f, 'decision_id'))
  if (!id) return null
  const severity = fieldOf(f, 'severity')
  // `kind` resolved to a known label above.
  return { kind: kind as string, label, decisionId: id, message: barrierStr(fieldOf(f, 'message')) || label, severity: isAuditLevel(severity) ? severity : AUDIT_SEVERITY[String(kind)], decision: barrierStr(fieldOf(f, 'decision')) }
}

function auditFindingsById(findings: AuditFindingView[]) {
  const byId = new Map<string, AuditFindingView[]>()
  for (const f of findings) {
    let list = byId.get(f.decisionId)
    if (!list) {
      list = []
      byId.set(f.decisionId, list)
    }
    list.push(f)
  }
  return byId
}

const isAuditPayload = (data: unknown, error: unknown): data is { findings: unknown[] } & Record<string, unknown> =>
  !error && isPlainRecord(data) && Array.isArray(data.findings) && data.ok !== false

// GET /trail/audit -> { available, clean, findings, counts, inspected, ids, byId }. Anything that is not
// an audit payload (404/503 on older or broken backends) reads as unavailable: no banner, no pill.
export function summarizeTrailAudit(data: unknown, error: unknown): AuditSummary {
  const none: AuditSummary = { available: false, clean: false, findings: [], counts: [], inspected: null, ids: new Set(), byId: new Map() }
  if (!isAuditPayload(data, error)) return none
  const findings: AuditFindingView[] = []
  for (const f of data.findings) {
    const view = auditFindingView(f)
    if (view) findings.push(view)
  }
  const counts = AUDIT_KINDS.map(k => [k, findings.filter(f => f.kind === k).length] as const).filter(([, n]) => n > 0)
  const byId = auditFindingsById(findings)
  const inspected = typeof data.inspected === 'number' && Number.isSafeInteger(data.inspected) && data.inspected >= 0 ? data.inspected : null
  return { available: true, clean: findings.length === 0, findings, counts, inspected, ids: new Set(byId.keys()), byId }
}

const countOrZero = (v: unknown) => (typeof v === 'number' && Number.isSafeInteger(v) && v > 0 ? v : 0)

// `14 shown · 10 routine · 2 superseded hidden`; zero parts are omitted.
export function formatDecisionCountMeta({ shown, routineHidden, supersededHidden }: { shown?: unknown; routineHidden?: unknown; supersededHidden?: unknown } = {}) {
  const hidden = [countOrZero(routineHidden) ? `${countOrZero(routineHidden)} routine` : null, countOrZero(supersededHidden) ? `${countOrZero(supersededHidden)} superseded` : null].filter(Boolean)
  return `${countOrZero(shown)} shown${hidden.length ? ` · ${hidden.join(' · ')} hidden` : ''}`
}

interface TrailQuery {
  workstream?: string | null | undefined
  limit?: number | undefined
  signal?: string | null | undefined
  q?: string | null | undefined
}

export function trailPath({ workstream, limit = TRAIL_LIMIT, signal, q }: TrailQuery = {}) {
  const parts = []
  if (workstream) parts.push(`workstream=${encodeURIComponent(workstream)}`)
  parts.push(`limit=${limit}`)
  if (signal && signal !== 'all') parts.push(`signal=${encodeURIComponent(signal)}`)
  if (q) parts.push(`q=${encodeURIComponent(q)}`)
  return `/trail?${parts.join('&')}`
}

// At most 3 scan-line pills in a fixed order (Change, branch -> base, head sha, then the first other key)
// plus the number of further safe evidence keys left for the inspector.
const SCAN_ORDER = ['change_id', 'pr_number', 'branch', 'base_branch', 'head_sha']

const scanRank = (key: string) => {
  const r = SCAN_ORDER.indexOf(key)
  return r < 0 ? 99 : r
}

export function scanEvidence(d: Decision, links: ForgeLinks | null | undefined, max = 3): { top: EvidencePill[]; more: number } {
  const pills = evidencePills(d, links)
  // Automated checks keep their fixed order: the target plus Harness, Formal and CI stay visible.
  if (isMechanicalVerifyDecision(d?.decision)) return { top: pills.slice(0, max + 1), more: Math.max(0, pills.length - max - 1) }
  const ranked = [...pills].sort((a, b) => scanRank(a.key) - scanRank(b.key))
  const top = ranked.slice(0, max)
  const covered = new Set(top.map(p => p.key))
  if (covered.has('branch')) covered.add('base_branch')
  const raw = safeEvidence(decisionEvidence(d))
  const more = Object.keys(raw).filter(k => !covered.has(k) && raw[k] != null && raw[k] !== '').length
  return { top, more }
}

export const ROW_TONE = (r: unknown) => resultTone(r) || undefined

function decisionCodeError(decision: unknown) {
  if (!String(decision ?? '').trim()) return 'A decision code is required.'
  if (/\s/.test(String(decision).trim())) return 'Use a short code without spaces, e.g. override_gate.'
  return null
}

function workstreamSlugError(workstream: string) {
  return workstream && (!WORKSTREAM_SLUG_RE.test(workstream) || workstream.includes('..')) ? 'Workstream must be a Workstream slug (letters, digits, . _ -).' : null
}

// Optional evidence must be a JSON object of at most 16 KiB; empty text is valid.
function evidenceJsonError(ev: string) {
  if (!ev) return null
  let parsed: unknown
  try { parsed = JSON.parse(ev) } catch { parsed = undefined }
  if (parsed === undefined) return 'Evidence is not valid JSON.'
  if (!isPlainRecord(parsed)) return 'Evidence must be a JSON object.'
  if (utf8Bytes(JSON.stringify(parsed)) > EVIDENCE_MAX_BYTES) return 'Evidence must be 16 KiB or less.'
  return null
}

const isHumanDecisionPhase = (v: unknown): v is string => typeof v === 'string' && HUMAN_DECISION_PHASES.includes(v)

// Log Human Decision / Supersede form: { field: message } for every invalid field.
export function validateDecisionDraft(f: LooseDecisionDraft | null | undefined): DecisionDraftErrors {
  const v: LooseDecisionDraft = f || {}
  const errors: DecisionDraftErrors = {}
  const decisionErr = decisionCodeError(v.decision)
  if (decisionErr) errors.decision = decisionErr
  if (!String(v.why ?? '').trim()) errors.why = 'Explain why; a future reader needs it.'
  if (!isHumanDecisionPhase(v.phase)) errors.phase = 'Choose a phase.'
  const workstreamErr = workstreamSlugError(String(v.workstream ?? '').trim())
  if (workstreamErr) errors.workstream = workstreamErr
  const evidenceErr = evidenceJsonError(String(v.evidence ?? '').trim())
  if (evidenceErr) errors.evidence = evidenceErr
  return errors
}

const OPTIONAL_BODY_FIELDS = ['result', 'repo', 'workstream', 'card_id'] as const

// POST /trail/decisions body. `actor` is never sent: the server always records `human`.
export function humanDecisionBody(f: LooseDecisionDraft | null | undefined, target: Decision, idempotencyKey?: string | null): HumanDecisionBody {
  const v: LooseDecisionDraft = f || {}
  const body: HumanDecisionBody = { decision: String(v.decision).trim(), phase: v.phase, why: String(v.why).trim(), confirmed: true }
  for (const k of OPTIONAL_BODY_FIELDS) {
    const s = String(v[k] ?? '').trim()
    if (s) body[k] = s
  }
  if (target?.id) body.supersedes_id = String(target.id)
  const ev = String(v.evidence ?? '').trim()
  if (ev) body.evidence = JSON.parse(ev)
  if (idempotencyKey) body.idempotency_key = idempotencyKey
  return body
}

// A pre-idempotency backend's unknown-field refusal naming `idempotency_key` (not the `Allowed fields:` tail).
const UNKNOWN_IDEMPOTENCY_KEY_RE = /^Unknown field\(s\):[^.]*\bidempotency_key\b/i

/** True only for the HTTP 422 an older backend answers when it does not know `idempotency_key`. */
export function isUnknownIdempotencyKeyError(err: unknown): boolean {
  const e = describeSaveError(err)
  return e.status === 422 && UNKNOWN_IDEMPOTENCY_KEY_RE.test(e.detail)
}

// `GET /trail/{id}`'s own missing-row answer: "Decision 'd_…' not found."
const DECISION_NOT_FOUND_RE = /^Decision\b.*\bnot found\.?$/i

/**
 * How a failed `GET /trail/{id}` reads: `fallback` (an older host without the route: 405 or a generic 404),
 * `not_found` (the row is genuinely missing) or `error` (5xx, other 4xx, network) that must surface.
 */
export function classifyDecisionLookupError(err: unknown): 'fallback' | 'not_found' | 'error' {
  const e = describeSaveError(err)
  if (e.status === 405) return 'fallback'
  if (e.status !== 404) return 'error'
  return DECISION_NOT_FOUND_RE.test(e.detail) ? 'not_found' : 'fallback'
}

export function decisionDraftFor(target: Decision, workstream: string | null | undefined): DecisionDraft {
  if (!target) return { phase: 'gate', decision: '', why: '', result: '', repo: '', workstream: workstream || '', card_id: '', evidence: '', confirm: false }
  return {
    phase: isHumanDecisionPhase(normalizeWirePhase(target.phase)) ? normalizeWirePhase(target.phase) : 'gate',
    decision: `override_${String(target.decision || 'decision').replace(/^override_/, '')}`,
    why: '',
    result: '',
    repo: barrierStr(target.repo_slug) || '',
    workstream: barrierStr(target.workstream) || '',
    card_id: barrierStr(target.card_id) || '',
    evidence: '',
    confirm: false
  }
}

export const OPTIONAL_DECISION_FIELDS: (keyof DecisionDraft)[] = ['result', 'repo', 'workstream', 'card_id', 'evidence']

const presetMatches = (d: TrailDecision, preset: unknown, superseded: boolean, auditIds: AuditIds) =>
  (preset === 'all' ? true : preset === 'key' ? !isRoutineDecision(d) : isAttentionDecision({ ...d, is_superseded: superseded }, auditIds))

// (decision, filters) -> shown? for one superseded-id set and audit-flagged id set.
export function trailFilterPredicate(supersededIds: ReadonlySet<unknown>, auditIds: AuditIds): (d: TrailDecision, f: TrailFilters) => boolean {
  const isSup = (d: TrailDecision) => supersededIds.has(d.id)
  return (d, f) => (!f.repo || d.repo_slug === f.repo) && (!f.workstream || d.workstream === f.workstream) && (!f.phase || normalizeWirePhase(d.phase) === normalizeWirePhase(f.phase)) &&
    (f.showSup || !isSup(d)) && presetMatches(d, f.preset, isSup(d), auditIds) && decisionMatchesQuery(d, f.q)
}

// --- sidebar actions ---------------------------------------------------------

const APPROVE_DESIGN_CODES = new Set(['approve_design', 'design_approved'])

const REVISE_DESIGN_CODES = new Set(['request_design_revision', 'design_revision_requested'])

// Active approval / revision rows for this design card (or unscoped design rows of its workstream).
function designDecisionRows(card: Card, trailRows: readonly Decision[] | null | undefined): TrailDecision[] {
  return (Array.isArray(trailRows) ? trailRows : []).filter((d): d is TrailDecision => !!d && !d.is_superseded &&
    (APPROVE_DESIGN_CODES.has(low(d.decision)) || REVISE_DESIGN_CODES.has(low(d.decision))) &&
    (d.card_id === card.id || (!d.card_id && low(d.phase) === 'design')))
}

const isAwaitableDesign = (card: Card | null | undefined): card is Card =>
  !!card && card.phase === 'design' && card.arena_role !== 'candidate' && (card.status === 'done' || card.status === 'review')

// 'awaiting' | 'approved' | 'revising' | null for a finished design card. The newest active approval /
// revision row for the card (or an unscoped design row in its workstream) decides; once a newer
// Build card exists the design is taken as approved and no strip is shown.
export function designApprovalState(card: Card | null | undefined, wsCards: readonly (Card | null | undefined)[] | null | undefined, trailRows: readonly Decision[] | null | undefined): 'awaiting' | 'approved' | 'revising' | null {
  if (!isAwaitableDesign(card)) return null
  const newest = designDecisionRows(card, trailRows).sort((a, b) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0))[0]
  if (newest) return APPROVE_DESIGN_CODES.has(low(newest.decision)) ? 'approved' : 'revising'
  if ((Array.isArray(wsCards) ? wsCards : []).some(c => c && normalizeWirePhase(c.phase) === 'build' && (c.created_at || 0) >= (card.created_at || 0) && c.id !== card.id)) return null
  return 'awaiting'
}

