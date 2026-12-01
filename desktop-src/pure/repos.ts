import type { HarnessAuditView, HarnessBadgeView, LooseRepoDraft, MergeMethodView, Repo, RepoDefaults, RepoDraft, RepoDraftErrors, RepoPatchBody, SaveError } from '../types/domain'
import { arrayOr, barrierStr, fieldOf, isPlainRecord, mentionsHoldout, recordOr } from './barrier'
import { isCiPreGate, resolveGateVerifyOnCi } from './checks'
import { MERGE_METHOD_HINT, MERGE_METHOD_OPTIONS, REPO_FIELD_ORDER, RIGOR_HINT } from './constants'
import { plural } from './formatters'
import { formatRebuildCommand, parseRebuildCommand, sameDraftValue } from './rebuildCmd'

const controlChars = (s: string) => [...s].some(ch => ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127)

// Pure client-side validator (mirrors repos.py `_validate_default_branch` /
// `_validate_max_fix_rounds` and config.py `strict_generated_rebuild_command`). Returns `{ field: message }`; empty when valid.
export function validateRepoDraft(draft: LooseRepoDraft | null | undefined): RepoDraftErrors {
  const d: LooseRepoDraft = draft || {}
  const errors: RepoDraftErrors = {}
  const branch = String(d.default_branch ?? '').trim()
  if (!branch) errors.default_branch = 'Branch is required.'
  else if (/\s/.test(branch)) errors.default_branch = 'Branch can’t contain spaces.'
  else if (branch.includes('..')) errors.default_branch = 'Branch can’t contain “..”.'
  else if (branch.startsWith('-')) errors.default_branch = 'Branch can’t start with “-”.'
  else if (controlChars(branch)) errors.default_branch = 'Branch has invalid characters.'

  const roundsErr = validateRounds(d.max_fix_rounds)
  if (roundsErr) errors.max_fix_rounds = roundsErr
  const cmd = parseRebuildCommand(d.generated_rebuild_command)
  if (!cmd.ok) errors.generated_rebuild_command = cmd.error
  return errors
}

// Max fix rounds must be a canonical base-10 integer in [1, Number.MAX_SAFE_INTEGER]
// so `Number(...)` in the PATCH body is exact (no silent rounding / Infinity -> null).
const ROUNDS_WHOLE_MSG = 'Must be a whole number, 1 or more.'

const ROUNDS_RANGE_MSG = `Must be ${Number.MAX_SAFE_INTEGER} or less.`

function validateRounds(rounds: unknown) {
  let big: bigint
  if (typeof rounds === 'number') {
    if (!Number.isInteger(rounds) || rounds < 1) return ROUNDS_WHOLE_MSG
    if (!Number.isSafeInteger(rounds)) return ROUNDS_RANGE_MSG
    return null
  }
  if (typeof rounds !== 'string') return ROUNDS_WHOLE_MSG
  const t = rounds.trim()
  if (!/^[0-9]+$/.test(t)) return ROUNDS_WHOLE_MSG
  try { big = BigInt(t) } catch { return ROUNDS_WHOLE_MSG }
  if (big < 1n) return ROUNDS_WHOLE_MSG
  if (big > BigInt(Number.MAX_SAFE_INTEGER)) return ROUNDS_RANGE_MSG
  return null
}

const isPolicy = (v: unknown): v is 'auto' | 'ask' => v === 'auto' || v === 'ask'

// Older backends omit `publish_policy`: inherit the global default (auto when that is
// omitted too). An explicit null / invalid value means the server could not resolve a
// valid policy, so it resolves to '' (unknown) and is never presented as auto.
export function resolvePublishPolicy(repo: Partial<Repo> | null | undefined, defaults: RepoDefaults | null | undefined) {
  const own = repo?.publish_policy
  if (own !== undefined) return isPolicy(own) ? own : ''
  const global = defaults?.publish_policy
  if (global === undefined) return 'auto'
  return isPolicy(global) ? global : ''
}

export const isMergeMethod = (v: unknown): v is 'squash' | 'merge' | 'rebase' => typeof v === 'string' && MERGE_METHOD_OPTIONS.includes(v)

const mergeMethodOf = (v: unknown) => (isMergeMethod(v) ? v : null)

// A valid own override wins; otherwise the server's effective method, then the global default, then
// `squash` only when every key is omitted (older backends). An explicit null / invalid value fails
// closed to `effective: null` (unknown) and is never presented as squash.
export function resolveMergeMethod(repo: unknown, defaults: unknown): MergeMethodView {
  const r = recordOr(repo)
  const value = mergeMethodOf(r.merge_method)
  if (value) return { value, inherited: false, effective: value }
  const d = recordOr(defaults)
  const source = Object.hasOwn(r, 'effective_merge_method') ? r.effective_merge_method : Object.hasOwn(d, 'merge_method') ? d.merge_method : 'squash'
  return { value: null, inherited: true, effective: mergeMethodOf(source) }
}

// Older backends never send the merge method keys: render nothing rather than an unknown method.
export const hasMergeMethod = (repo: unknown, defaults: unknown) =>
  Object.hasOwn(recordOr(repo), 'merge_method') || Object.hasOwn(recordOr(repo), 'effective_merge_method') || Object.hasOwn(recordOr(defaults), 'merge_method')

// What the Inherit option resolves to for this repository: its server effective method while it inherits
// (an explicit `effective_merge_method: null` fails closed), else the global default once its own override is cleared.
export const inheritedMergeMethod = (repo: unknown, defaults: unknown) =>
  resolveMergeMethod(mergeMethodOf(recordOr(repo).merge_method) ? {} : repo, defaults).effective

export function mergeMethodHint(draft: { merge_method?: unknown }, repo: unknown, defaults: RepoDefaults | null | undefined) {
  const own = mergeMethodOf(draft.merge_method)
  const effective = own || inheritedMergeMethod(repo, defaults)
  if (!effective) return 'The global merge method is invalid; pick a method for this repository.'
  return `${MERGE_METHOD_HINT[effective]}${own ? '' : ' (inherited)'}`
}

// '' / null / undefined / 'inherit' (any case, trimmed) all mean "inherit the global merge method".
const inheritsMergeMethod = (v: unknown) => v == null || ['', 'inherit'].includes(String(v).trim().toLowerCase())

export function seedRepoDraft(repo: Partial<Repo>, defaults: RepoDefaults | null | undefined): RepoDraft {
  return {
    default_branch: String(repo.default_branch ?? ''),
    merge_policy: String(repo.merge_policy ?? 'auto'),
    merge_method: inheritsMergeMethod(repo.merge_method) ? '' : String(repo.merge_method),
    publish_policy: resolvePublishPolicy(repo, defaults),
    max_fix_rounds: repo.max_fix_rounds == null ? '' : String(repo.max_fix_rounds),
    design_provider: repo.design_provider ? String(repo.design_provider) : '',
    design_approval: repo.design_approval ? String(repo.design_approval) : '',
    default_rigor: repo.default_rigor ? String(repo.default_rigor) : '',
    gate_verify_on_ci: repo.gate_verify_on_ci ? String(repo.gate_verify_on_ci) : '',
    generated_rebuild_command: formatRebuildCommand(repo.generated_rebuild_command)
  }
}

const orNull = (v: unknown) => v || null

// Normalized draft values used for change detection (trimmed text, '' overrides -> null, merge method -> 'inherit',
// safe-integer rounds compared numerically so '007' equals 7, the rebuild command as its parsed
// argv so re-spacing is no change; invalid command text stays text so it reads as changed).
function normalizeRepoDraft(d: LooseRepoDraft): Record<keyof RepoDraft, unknown> {
  const rounds = String(d.max_fix_rounds ?? '').trim()
  const n = /^[0-9]+$/.test(rounds) ? Number(rounds) : NaN
  const cmd = parseRebuildCommand(d.generated_rebuild_command)
  return {
    default_branch: String(d.default_branch ?? '').trim(),
    merge_policy: String(d.merge_policy ?? ''),
    // The backend clears an override only with 'inherit' (or null); '' is rejected with 422.
    merge_method: inheritsMergeMethod(d.merge_method) ? 'inherit' : String(d.merge_method),
    publish_policy: String(d.publish_policy ?? ''),
    max_fix_rounds: Number.isSafeInteger(n) ? String(n) : rounds,
    design_provider: orNull(d.design_provider),
    design_approval: orNull(d.design_approval),
    default_rigor: orNull(d.default_rigor),
    gate_verify_on_ci: orNull(d.gate_verify_on_ci),
    generated_rebuild_command: cmd.ok ? cmd.argv : String(d.generated_rebuild_command)
  }
}

// The PATCH body: only fields present in `edits` (the fields the user explicitly
// changed) whose normalized value differs from the current live `repo`. Fields the
// user never touched are never sent, so background refreshes are not reverted; an
// explicit choice equal to an older value is still sent once `repo` has moved on.
export function repoDraftChanges(edits: LooseRepoDraft | null | undefined, repo: Partial<Repo> | null | undefined, defaults: RepoDefaults | null | undefined): RepoPatchBody {
  const own: LooseRepoDraft = edits || {}
  const next = normalizeRepoDraft({ ...seedRepoDraft(repo || {}, defaults), ...own })
  const base = normalizeRepoDraft(seedRepoDraft(repo || {}, defaults))
  const body: RepoPatchBody = {}
  for (const k of REPO_FIELD_ORDER) {
    if (!Object.prototype.hasOwnProperty.call(own, k) || sameDraftValue(next[k], base[k])) continue
    body[k] = k === 'max_fix_rounds' ? Number(next[k]) : next[k]
  }
  return body
}

// ctx.rest rejects with an Error whose message carries "<status>: <body>" (possibly
// behind an IPC prefix).
const REST_ERROR_RE = /(?:^|[^0-9])([1-5][0-9]{2}):\s?([\s\S]*)$/

function restErrorMatch(e: Record<string, unknown>, err: unknown) {
  return REST_ERROR_RE.exec(String(e.message ?? err ?? ''))
}

// The HTTP status and raw body of a rejected ctx.rest call (status may be NaN for network errors).
function restErrorParts(err: unknown): { status: number; body: unknown } {
  const e = recordOr(err)
  const status = Number(e.statusCode ?? e.status ?? fieldOf(e.response, 'status'))
  const body = e.body ?? e.data ?? fieldOf(e.response, 'data')
  const m = restErrorMatch(e, err)
  return { status: !(status >= 100) && m ? Number(m[1]) : status, body: body == null && m ? m[2] : body }
}

// FastAPI nests structured refusals ({detail: {error, ...}}); unwrap up to two levels.
function unwrapFastApiDetail(detail: unknown): unknown {
  let d = detail
  for (let i = 0; i < 2 && isPlainRecord(d); i++) d = d.detail ?? d.error ?? d.message ?? ''
  return d
}

const validationItemText = (x: unknown) => (x && typeof x === 'object' ? fieldOf(x, 'msg') || JSON.stringify(x) : String(x))

function errorDetailText(body: unknown): string {
  let detail = body
  if (typeof detail === 'string') {
    const t = detail.trim()
    try { detail = JSON.parse(t) } catch { detail = t }
  }
  detail = unwrapFastApiDetail(detail)
  if (Array.isArray(detail)) detail = detail.map(validationItemText).join('; ')
  return String(detail ?? '').trim()
}

// Returns { status, detail } or { status: null } for network errors.
export function describeSaveError(err: unknown): SaveError {
  const { status, body } = restErrorParts(err)
  if (!(status >= 100)) return { status: null, detail: '' }
  const detail = errorDetailText(body)
  return { status, detail: detail || `HTTP ${status}` }
}

export function rigorHint(draft: { default_rigor?: string | null }, defaults: RepoDefaults | null | undefined) {
  const effective = draft.default_rigor || defaults?.default_rigor || 'standard'
  const base = RIGOR_HINT[effective] || `Rigor ${effective}.`
  return draft.default_rigor ? base : `${base} (inherited)`
}

function ciPreGateBase(effective: string | null, rigor: string) {
  if (effective === 'auto') {
    return rigor === 'high'
      ? 'High-rigor PRs wait for GitHub CI before AI checks run — this repository is high rigor, so its PRs wait.'
      : 'High-rigor PRs wait for GitHub CI before AI checks run; this repository is standard, so automated checks run locally.'
  }
  if (effective === 'always') return 'Every PR waits for GitHub CI before AI checks run.'
  if (effective === 'never') return 'Automated checks run locally only; GitHub CI is checked at the Merge Gate.'
  return null
}

// Live CI pre-gate hint from the draft and the effective Rigor (the `auto` policy depends on it).
// `_repo` keeps the public (draft, repo, defaults) signature: the hint reads only the draft and defaults.
export function ciPreGateHint(draft: { gate_verify_on_ci?: unknown; default_rigor?: string | null }, _repo: unknown, defaults: RepoDefaults | null | undefined) {
  const own = isCiPreGate(draft.gate_verify_on_ci) ? draft.gate_verify_on_ci : null
  const base = ciPreGateBase(own || resolveGateVerifyOnCi({}, defaults).effective, draft.default_rigor || defaults?.default_rigor || 'standard')
  if (!base) return 'The global CI pre-gate setting is invalid; pick a policy for this repository.'
  return `${base} Local branches always skip remote CI.${own ? '' : ' (inherited)'}`
}

// Read-only `.factonio/` harness badge from GET /repos `harness`; null (render nothing) when an older
// backend omits it. A malformed manifest is checked first so it never reads as healthy.
export const HARNESS_ICON: Readonly<Record<string, string>> = { ok: 'shieldOk', error: 'attention', absent: 'shield' }

const hookCount = (v: unknown) => (typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : 0)

const badgeTitle = (title: readonly string[], sr: string) => ({ title: title.join('\n'), sr })

function presentHarnessBadge(h: Record<string, unknown>): HarnessBadgeView {
  const req = hookCount(h.required_hooks)
  const opt = hookCount(h.optional_hooks)
  const frozen = hookCount(h.frozen_visual_hooks)
  const mode = typeof h.mode === 'string' && /^[a-z_]{1,24}$/.test(h.mode) ? h.mode : 'unknown'
  const text = plural(req + opt, 'hook', 'hooks') + (frozen > 0 ? ` · ${frozen} frozen` : '')
  return {
    state: 'ok', key: 'harness', text,
    ...badgeTitle([
      `Harness · ${mode} mode`,
      `${req} required + ${opt} optional hooks`,
      `${hookCount(h.invariant_hooks)} invariant · ${hookCount(h.visual_diff_hooks)} visual_diff (${plural(frozen, 'frozen baseline', 'frozen baselines')})`,
      'Read from .factonio/harness.json'
    ], `Harness ${mode} mode: ${req} required and ${opt} optional hooks, ${hookCount(h.invariant_hooks)} invariant, ${hookCount(h.visual_diff_hooks)} visual diff, ${frozen} frozen.`)
  }
}

export function summarizeHarnessBadge(h: unknown): HarnessBadgeView | null {
  if (!isPlainRecord(h)) return null
  if (h.has_manifest_error === true) {
    return {
      state: 'error', key: 'harness', text: 'error',
      ...badgeTitle(['Harness manifest error', '.factonio/harness.json is malformed or uses an unsupported schema_version.', 'Hook counts are not trusted until it is fixed.', 'Run: hermes factonio harness check'],
        'Harness manifest error: .factonio/harness.json is malformed or uses an unsupported schema_version; run hermes factonio harness check.')
    }
  }
  if (h.present === true && (h.mode === 'verify_md_only' || h.mode === 'markdown_only')) {
    return { state: 'ok', key: 'harness', text: 'md only', ...badgeTitle(['Harness · markdown only', '.factonio/verify.md present, no harness.json hooks'], 'Harness markdown only: verify.md present, no hooks declared.') }
  }
  if (h.present === true) return presentHarnessBadge(h)
  return { state: 'absent', key: null, text: 'no harness', ...badgeTitle(['No .factonio/ harness in this repository.', 'Verification falls back to repository defaults.'], 'No harness: verification falls back to repository defaults.') }
}

// POST /repos/{slug}/harness/audit -> drawer view model.
const AUDIT_CLASS_TONE: Readonly<Record<string, string>> = { clean: 'ok', doc_drift: 'warn', harness_gap: 'bad', product_regression: 'bad' }

const AUDIT_ITEM_KEYS = ['message', 'path', 'file', 'name', 'glob', 'hook']

function auditObjectText(x: Record<string, unknown>): string | undefined {
  if (typeof x.name === 'string' && Array.isArray(x.changed_files)) return `${x.name} — ${x.changed_files.filter((f: unknown) => typeof f === 'string').join(', ') || 'covered files changed'}`
  for (const k of AUDIT_ITEM_KEYS) {
    const v = x[k]
    if (typeof v === 'string') return v
  }
  try { return JSON.stringify(x) } catch { return '' }
}

function auditItemText(x: unknown): string | undefined {
  if (typeof x === 'string') return x
  if (x && typeof x === 'object') return auditObjectText(x as Record<string, unknown>)
  return x == null ? '' : String(x)
}

const auditList = (v: unknown): string[] => [...new Set(arrayOr(v).map(auditItemText).filter((s): s is string => !!s && !mentionsHoldout(s)))]

const isAuditSeverity = (v: unknown): v is 'clean' | 'stale' | 'missing' => v === 'clean' || v === 'stale' || v === 'missing'

// Fail closed: an unrecognised payload never reads as clean.
function auditSeverity(r: Record<string, unknown>): string {
  if (isAuditSeverity(r.severity)) return r.severity
  return r.drifted === true ? 'stale' : r.drifted === false ? 'clean' : 'unknown'
}

function auditClassification(r: Record<string, unknown>, severity: string): string {
  const dc = r.drift_classification
  const named = typeof dc === 'string' ? dc : dc && typeof dc === 'object' && typeof fieldOf(dc, 'classification') === 'string' ? fieldOf(dc, 'classification') : null
  return barrierStr(named) || (severity === 'clean' ? 'clean' : 'unknown')
}

function auditGateLoosening(r: Record<string, unknown>): string[] {
  const gate = recordOr(r.gate_loosening)
  const gateItems = auditList(gate.findings)
  return gateItems.length ? gateItems : gate.loosened === true ? ['A required gate was loosened since the base.'] : []
}

const auditTone = (severity: string): HarnessAuditView['tone'] => (severity === 'clean' ? 'ok' : severity === 'missing' ? 'bad' : 'warn')

export function formatHarnessAudit(res: unknown): HarnessAuditView {
  const r = isPlainRecord(res) ? res : {}
  const severity = auditSeverity(r)
  const classification = auditClassification(r, severity)
  return {
    severity,
    tone: auditTone(severity),
    mode: barrierStr(r.mode) || (r.present === false ? 'absent' : 'unknown'),
    classification,
    classTone: AUDIT_CLASS_TONE[classification] || 'warn',
    driftedFiles: auditList([...arrayOr(r.uncovered_changed_files), ...arrayOr(r.visual_baseline_changes)]),
    staleInvariants: auditList(r.stale_invariants),
    gateLoosening: auditGateLoosening(r),
    manifestErrors: auditList(r.manifest_errors),
    recommendations: auditList(r.recommendations),
    head: barrierStr(r.head_commit) ? String(r.head_commit).slice(0, 7) : null
  }
}
