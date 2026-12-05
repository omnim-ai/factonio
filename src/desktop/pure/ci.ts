// --- Merge Gate & CI (the one home of remote CI) ------------------------------------------------
// `GET /cards` `workstreams[ws].change_gates[]` → one open remote Change's live Merge Gate card, pinned to the
// Unit's full head SHA and Build generation. Fail closed throughout: a snapshot for an earlier head or Build reads
// `Outdated` with no rows, an unreachable forge reads `Unknown`, and `Ready` needs the forge's own readiness.
import type { Card, ChangeGateSnapshot, GateCell, GateCheckRow, UnitChecks, UnitFlow, UnitMergeGate } from '../types/domain'
import { FULL_SHA_RE, arrayOr, barrierStr, isPlainRecord, recordOr, safeHttpsUrl } from './barrier'
import { posInt } from './cards'
import { durationOrNull, isoOrNull } from './checkTimers'
import { canonicalRepoKey, ciOnlyHold } from './checks'
import { forgeId, forgeName } from './forge'
import { normalizeWirePhase, plural, trailMs } from './formatters'

export const WITHHELD_CHECK = 'Check name withheld'

/** A full 40 / 64-char hex commit, lower-cased; anything else (7-char, malformed) is null. */
export const fullSha = (v: unknown): string | null => (typeof v === 'string' && FULL_SHA_RE.test(v.toLowerCase()) ? v.toLowerCase() : null)

// Host paths and Hermes markers (`trail/gate_snapshots.py` `_HOST_PATH_RE`): never shown, even from an older backend.
const HOST_PATH_RE = /(?:^|[\s"'=([:,])(?:\/[\w.~-]|~\/|[A-Za-z]:[\\/])|\\|\.\.|\.hermes|hermes[_-]home|plugin-data/i

// A public check name: barrier-clean, trimmed, at most 200 chars, no control characters or host paths; else withheld.
export function sanitizeCheckName(v: unknown): string {
  const s = barrierStr(v)
  return s && s === s.trim() && s.length <= 200 && !/\p{Cc}/u.test(s) && !HOST_PATH_RE.test(s) ? s : WITHHELD_CHECK
}

const CHECK_RANK: Readonly<Record<string, number>> = { fail: 0, running: 1, queued: 2, pass: 3, skipped: 4 }

function checkRow(raw: unknown): GateCheckRow | null {
  const r = recordOr(raw)
  const status = typeof r.status === 'string' && Object.hasOwn(CHECK_RANK, r.status) ? r.status : null
  return isPlainRecord(raw) && status ? { name: sanitizeCheckName(r.name), status, optional: r.optional === true, durationS: durationOrNull(r.duration_s) } : null
}

/** Barrier-safe check rows sorted `failed → running → queued → passed → skipped` (stable); unknown statuses drop. */
export function sortGateChecks(raw: unknown): GateCheckRow[] {
  const rows: GateCheckRow[] = []
  for (const x of arrayOr(raw)) {
    const row = checkRow(x)
    if (row) rows.push(row)
  }
  return rows.sort((a, b) => CHECK_RANK[a.status]! - CHECK_RANK[b.status]!)
}

const isBuild = (c: unknown): c is Card => isPlainRecord(c) && normalizeWirePhase(c.phase) === 'build'

/** The Unit's current full head SHA: the newest card (by creation) carrying one on its Change. */
export function unitHeadSha(cards: unknown): string | null {
  let best: { at: number; sha: string } | null = null
  for (const c of arrayOr(cards)) {
    const sha = isPlainRecord(c) ? fullSha(recordOr(c.pr).head_sha) : null
    const at = Number(recordOr(c).created_at) || 0
    if (sha && (!best || at >= best.at)) best = { at, sha }
  }
  return best ? best.sha : null
}

/** The Build generation: the newest Build card's start (epoch seconds), else null. */
export function latestBuildAt(cards: unknown): number | null {
  let at: number | null = null
  for (const c of arrayOr(cards)) {
    const t = isBuild(c) ? Number(c.started_at ?? c.created_at) : NaN
    if (Number.isFinite(t) && (at === null || t > at)) at = t
  }
  return at
}

/** A snapshot not proven current: no full snapshot or Unit head, a full-SHA mismatch, or taken before the newest Build. */
export function isSnapshotOutdated(snap: ChangeGateSnapshot, head: string | null, buildAt: number | null): boolean {
  const snapHead = fullSha(snap.head_sha)
  const unitHead = fullSha(head)
  const checkedMs = trailMs(snap.checked_at)
  if (!snapHead || !unitHead || snapHead !== unitHead) return true
  return buildAt !== null && (checkedMs === null || buildAt * 1000 > checkedMs)
}

const cell = (key: GateCell['key'], state: string, value: string, extra: Partial<GateCell> = {}): GateCell =>
  ({ key, label: key === 'ci' ? 'CI' : key === 'reviews' ? 'Reviews' : 'Branch', state, value, detail: value, sub: null, durationS: null, ...extra })

const unknownCell = (key: GateCell['key']) => cell(key, 'unknown', 'Unknown')

const countOf = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null)

const ROLLUP_WAITING: ReadonlySet<unknown> = new Set(['EXPECTED', 'PENDING'])

function longest(rows: readonly GateCheckRow[]): number | null {
  let max: number | null = null
  for (const r of rows) if (r.durationS !== null && (max === null || r.durationS > max)) max = r.durationS
  return max
}

// Zero counted checks: `No checks` only when the forge says none are required; required or unknown waits.
function emptyCiCell(snap: ChangeGateSnapshot, ref: string): GateCell {
  if (snap.has_required_checks === false) return cell('ci', 'none', 'No checks', { sub: `This repository reports no CI checks for ${ref}. The gate does not wait on CI.` })
  return cell('ci', 'pending', 'Waiting', { sub: 'Required checks have not reported for this head yet.' })
}

/** The CI cell of a pinned snapshot: skipped checks are listed but never counted (`passed / counted`). A truncated
 *  list (the forge returned more checks than were kept) never reads a count unless a kept check already failed. */
export function deriveCiCell(snap: ChangeGateSnapshot, rows: readonly GateCheckRow[], ref: string): GateCell {
  const counted = rows.filter(r => r.status !== 'skipped')
  const truncated = recordOr(snap.ci).checks_truncated === true
  if (!counted.length && !truncated) return emptyCiCell(snap, ref)
  const n = (s: string) => counted.filter(r => r.status === s).length
  const failed = counted.filter(r => r.status === 'fail' && !r.optional).length
  const ratio = `${n('pass')}/${counted.length}`
  const durationS = longest(counted)
  if (failed) return cell('ci', 'fail', `${failed} failed`, { detail: `${failed} of ${counted.length} failed`, durationS })
  if (truncated) return cell('ci', 'unknown', 'Incomplete', { sub: 'The forge reported more checks than were kept; the rest are unknown, so CI cannot read as passed.', durationS })
  if (n('running')) return cell('ci', 'running', `Running ${ratio}`, { durationS })
  if (n('queued') || ROLLUP_WAITING.has(recordOr(snap.ci).head_rollup_state)) return cell('ci', 'pending', `Waiting ${ratio}`, { durationS })
  return cell('ci', 'pass', `Passed ${ratio}`, { durationS })
}

/** Reviews: open threads block, a required approval needs a human; unqueried fields read `Not checked`. */
export function deriveReviewsCell(raw: unknown): GateCell {
  const r = recordOr(raw)
  const open = countOf(r.unresolved_threads)
  if (open) return cell('reviews', 'fail', plural(open, 'open thread', 'open threads'))
  if (arrayOr(r.approval_gates).length || r.approved === false) return cell('reviews', 'warn', 'Approval needed')
  if (r.approved === true && open === 0 && r.threads_truncated !== true) return cell('reviews', 'pass', 'Approved', { sub: 'Approved; no unresolved review threads.' })
  if (r.clear_confirmed === true) return cell('reviews', 'pass', 'Clear', { sub: 'No unresolved review threads; no approval required.' })
  return cell('reviews', 'unchecked', 'Not checked')
}

/** Branch: conflicts block; draft or behind need a human; unqueried fields read `Not checked`. */
export function deriveBranchCell(raw: unknown): GateCell {
  const b = recordOr(raw)
  if (b.conflicts === true || b.mergeable === false) return cell('branch', 'fail', 'Conflicts')
  if (b.draft === true) return cell('branch', 'warn', 'Draft')
  if (b.behind === true) return cell('branch', 'warn', 'Behind')
  if (b.mergeable !== true) return cell('branch', 'unchecked', 'Not checked')
  return b.behind === false ? cell('branch', 'pass', 'Up to date', { sub: 'No conflicts with the base branch.' }) : cell('branch', 'pass', 'No conflicts')
}

const CI_CLEAR: ReadonlySet<unknown> = new Set(['pass', 'none'])
const NOT_READY: ReadonlySet<unknown> = new Set(['fail', 'warn', 'unknown', 'pending', 'running', 'outdated'])
const AI_PASSED: ReadonlySet<unknown> = new Set(['done', 'fast'])
const WARN_TONE: ReadonlySet<unknown> = new Set(['outdated', 'unknown', 'warn'])

/** The gate pill: `Blocked` on any failing cell; `Ready` only with CI clear, AI checks passed and the forge's
 *  own confirmed readiness; else `Waiting` (amber when anything is Outdated, Unknown or needs a human, blue while CI runs). */
export function deriveGatePill(cells: readonly GateCell[], flow: Pick<UnitFlow, 'diff' | 'bb'>, snap: ChangeGateSnapshot | null): { pill: string; tone: string } {
  const states = cells.map(c => c.state)
  if (states.includes('fail')) return { pill: 'Blocked', tone: 'bad' }
  if (isReady(states, flow, snap)) return { pill: 'Ready', tone: 'ok' }
  if (states.some(s => WARN_TONE.has(s))) return { pill: 'Waiting', tone: 'warn' }
  return { pill: 'Waiting', tone: states[0] === 'running' ? 'run' : 'wait' }
}

function isReady(states: readonly string[], flow: Pick<UnitFlow, 'diff' | 'bb'>, snap: ChangeGateSnapshot | null) {
  const cellsClear = CI_CLEAR.has(states[0]) && !states.some(s => NOT_READY.has(s))
  return cellsClear && AI_PASSED.has(flow.diff) && AI_PASSED.has(flow.bb) && snap?.ready_to_merge === true && snap.blocker_category == null
}

export interface PreVerifyHold {
  tone: 'warn' | 'bad'
  text: string
}

/** The one AI Verification hold row: only while Code / Behavior is `held` by the CI pre-gate alone. */
export function derivePreVerifyHold(flow: Pick<UnitFlow, 'diff' | 'bb'>, checks: UnitChecks | null | undefined): PreVerifyHold | null {
  if (!checks || !checks.ci.policy || !(flow.diff === 'held' || flow.bb === 'held') || !ciOnlyHold(checks)) return null
  return checks.ci.state === 'fail' ? { tone: 'bad', text: 'Held · CI failed' } : { tone: 'warn', text: 'Held until CI passes' }
}

function ageText(seconds: number): string {
  if (seconds < 60) return `${seconds}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`
  return seconds < 86400 ? `${Math.floor(seconds / 3600)}h` : `${Math.floor(seconds / 86400)}d`
}

/** `Checked just now` / `Checked 40s ago`; an unreachable forge (or a failed Refresh) reads amber `Last checked 14m ago`. */
export function formatFreshness(g: Pick<UnitMergeGate, 'unreachable' | 'checkedAt' | 'lastOkAt'>, nowMs: number, failed = false): { text: string; tone: 'warn' | null } {
  const at = trailMs(g.unreachable ? g.lastOkAt : g.checkedAt)
  const stale = g.unreachable || failed
  const tone = stale ? 'warn' : null
  if (at === null) return { text: 'Not checked yet', tone }
  const s = Math.max(0, Math.floor((nowMs - at) / 1000))
  if (stale) return { text: `Last checked ${ageText(s)} ago`, tone }
  return { text: s < 10 ? 'Checked just now' : `Checked ${ageText(s)} ago`, tone }
}

/** The folded-Unit attention fallback: `Merge Gate · CI failed: <first two names>` or `Couldn't reach <Forge>`. */
export function gateAttentionFallback(g: UnitMergeGate | null | undefined): string | null {
  if (!g) return null
  if (g.unreachable) return `Merge Gate · Couldn't reach ${g.forgeLabel}`
  if (g.ci.state !== 'fail') return null
  const names = g.checks.filter(c => c.status === 'fail' && !c.optional).slice(0, 2).map(c => c.name)
  return names.length ? `Merge Gate · CI failed: ${names.join(', ')}` : 'Merge Gate · CI failed'
}

/** What a manual Refresh was pinned to when sent, and what the Unit shows now. */
export interface RefreshPin {
  epoch: number
  head: string | null
  buildAt: number | null
  checkedAt: string | null
}

/**
 * Apply a Refresh response only when it is the newest request, the Unit's head and Build are unchanged, and the
 * snapshot belongs to them: a success must be for the pinned (known) full head and no older than the Build; an error
 * snapshot may omit its head but never names another one.
 */
export function shouldApplyRefreshResponse(sent: RefreshPin, now: RefreshPin, snap: unknown): boolean {
  if (sent.epoch !== now.epoch || sent.head !== now.head || sent.buildAt !== now.buildAt || !isPlainRecord(snap)) return false
  if (!snapshotFitsPin(snap as ChangeGateSnapshot, now)) return false
  const at = trailMs(snap.checked_at)
  const shown = trailMs(now.checkedAt)
  return at !== null && (shown === null || at >= shown)
}

function snapshotFitsPin(snap: ChangeGateSnapshot, pin: RefreshPin): boolean {
  return snap.ok === true ? !isSnapshotOutdated(snap, pin.head, pin.buildAt) : errorFitsHead(snap, pin.head)
}

// An error snapshot may omit its head, but never names another (or a malformed) one.
function errorFitsHead(snap: ChangeGateSnapshot, unitHead: string | null): boolean {
  if (snap.head_sha === null || snap.head_sha === undefined) return true
  const head = fullSha(snap.head_sha)
  return head !== null && (unitHead === null || head === unitHead)
}

/** `POST /changes/{slug}/{change_id}/refresh-gate`. */
export const refreshGatePath = (slug: string, changeId: number) => `/changes/${encodeURIComponent(slug)}/${changeId}/refresh-gate`

function jsonOr(v: unknown): unknown {
  if (typeof v !== 'string') return v
  try { return JSON.parse(v) } catch { return null }
}

/** A failed Refresh: `404` / `405` (an older gateway) reads a calm `unavailable`; a `502` keeps its error snapshot. */
export function refreshFailure(status: number | null, body: unknown): { error: 'unavailable' | 'failed'; snapshot: unknown } {
  if (status === 404 || status === 405) return { error: 'unavailable', snapshot: null }
  return { error: 'failed', snapshot: status === 502 ? recordOr(recordOr(jsonOr(body)).detail).snapshot ?? null : null }
}

// --- Resolution -----------------------------------------------------------------------------------

/** What `resolveUnitMergeGate` reads of a Unit. */
export interface GateUnitInput {
  kind: string
  number: number | null
  repo: string
  url: string | null
  merged: boolean
  cards: readonly Card[]
  checks: UnitChecks | null
  flow: Pick<UnitFlow, 'diff' | 'bb'>
}

const REMOTE_FORGES: ReadonlySet<unknown> = new Set(['github', 'gitlab'])

// A usable snapshot: a remote forge, the Unit's change number and repository, an ISO `checked_at`.
function snapshotFor(raw: unknown, u: GateUnitInput): ChangeGateSnapshot | null {
  const s = recordOr(raw)
  const same = canonicalRepoKey(s.repo_slug || s.repo) === canonicalRepoKey(u.repo)
  return isPlainRecord(raw) && REMOTE_FORGES.has(s.forge) && s.change_id === u.number && same && isoOrNull(s.checked_at) ? (raw as ChangeGateSnapshot) : null
}

/** The newest matching snapshot (by `checked_at`) among the workstream's `change_gates`; an error snapshot naming
 *  another head than the Unit's never displaces it (as on Refresh). */
export function pickSnapshot(snapshots: unknown, u: GateUnitInput): ChangeGateSnapshot | null {
  const head = unitHeadSha(u.cards)
  let best: ChangeGateSnapshot | null = null
  for (const raw of arrayOr(snapshots)) {
    const s = snapshotFor(raw, u)
    if (s && (s.ok === true || errorFitsHead(s, head)) && (!best || trailMs(s.checked_at)! > trailMs(best.checked_at)!)) best = s
  }
  return best
}

// The Unit's own Change forge (`GET /cards` `change.forge`): local-forge Changes never get a gate card.
function unitForge(cards: readonly Card[]): string | null {
  for (const c of cards) {
    const f = forgeId(recordOr(c.change).forge)
    if (f) return f
  }
  return null
}

const changeRefOf = (forge: string | null, n: number | null, ref: unknown) =>
  (typeof ref === 'string' && /^[#!][1-9]\d*$/.test(ref) && ref.slice(1) === String(n) ? ref : `${forge === 'gitlab' ? '!' : '#'}${n}`)

/** A Change's reference: the live gate's adapter ref, else `!N` for a GitLab Change and `#N` otherwise. */
export const unitChangeRef = (u: { number: number | null; cards: readonly Card[]; mergeGate?: UnitMergeGate | null }): string =>
  u.mergeGate?.changeRef ?? changeRefOf(unitForge(u.cards), u.number, null)

interface GateCells {
  ci: GateCell
  reviews: GateCell
  branch: GateCell
  checks: GateCheckRow[]
}

const NOT_CHECKED: Omit<GateCells, 'ci' | 'checks'> = { reviews: cell('reviews', 'unchecked', 'Not checked'), branch: cell('branch', 'unchecked', 'Not checked') }

// An older backend without `change_gates`: the receipt's CI gate only when it ran on the Unit's full head.
const RECEIPT_CI: Readonly<Record<string, readonly [string, string]>> = { pass: ['pass', 'Passed'], fail: ['fail', 'Failed'] }

function receiptCells(checks: UnitChecks | null, head: string | null): GateCells {
  const pinned = !!checks && head !== null && checks.headSha === head && Object.hasOwn(RECEIPT_CI, checks.ci.state)
  const [state, word] = pinned ? RECEIPT_CI[checks.ci.state]! : ['pending', 'Waiting']
  const value = pinned && checks.ci.n ? `${word} ${checks.ci.n}` : word
  return { ci: cell('ci', state, value), ...NOT_CHECKED, checks: [] }
}

function snapshotCells(snap: ChangeGateSnapshot, head: string | null, buildAt: number | null, ref: string): GateCells {
  if (snap.ok !== true) return { ci: unknownCell('ci'), reviews: unknownCell('reviews'), branch: unknownCell('branch'), checks: [] }
  // An unpinned snapshot's Reviews / Branch no longer count either: Not checked, so it reads Waiting, never Blocked.
  if (isSnapshotOutdated(snap, head, buildAt)) {
    const sub = head ? `No CI results for head ${head.slice(0, 7)} yet; earlier results no longer count.` : 'No CI results for the current Build yet; earlier results no longer count.'
    return { ci: cell('ci', 'outdated', 'Outdated', { sub }), ...NOT_CHECKED, checks: [] }
  }
  const checks = sortGateChecks(recordOr(snap.ci).checks)
  return { ci: deriveCiCell(snap, checks, ref), reviews: deriveReviewsCell(snap.reviews), branch: deriveBranchCell(snap.branch), checks }
}

function gateCells(snap: ChangeGateSnapshot | null, u: GateUnitInput, legacy: boolean, pin: { head: string | null; buildAt: number | null; ref: string }): GateCells {
  if (snap) return snapshotCells(snap, pin.head, pin.buildAt, pin.ref)
  return legacy ? receiptCells(u.checks, pin.head) : { ci: cell('ci', 'pending', 'Waiting'), ...NOT_CHECKED, checks: [] }
}

/**
 * The live Merge Gate card of an open, unmerged remote Change (PR / MR), else null (local, pre-Change, merged or
 * closed Units keep the one-line gate). `legacy` marks an older backend that never sends `change_gates`.
 */
export function resolveUnitMergeGate(u: GateUnitInput, snapshots: unknown, legacy = false): UnitMergeGate | null {
  const forge = unitForge(u.cards)
  if (u.kind !== 'pr' || u.merged || !posInt(u.number) || forge === 'local') return null
  const snap = pickSnapshot(snapshots, u)
  return SETTLED.has(snap?.state) ? null : liveGate(u, u.number, snap, forgeId(snap?.forge) ?? forge, legacy)
}

const SETTLED: ReadonlySet<unknown> = new Set(['merged', 'closed'])

function liveGate(u: GateUnitInput, changeId: number, snap: ChangeGateSnapshot | null, forge: string | null, legacy: boolean): UnitMergeGate {
  const head = unitHeadSha(u.cards)
  const buildAt = latestBuildAt(u.cards)
  const changeRef = changeRefOf(forge, changeId, snap?.change_ref)
  const cells = gateCells(snap, u, legacy, { head, buildAt, ref: changeRef })
  const { pill, tone } = deriveGatePill([cells.ci, cells.reviews, cells.branch], u.flow, snap)
  return { forge, forgeLabel: forgeName(forge) ?? 'the forge', changeRef, url: safeHttpsUrl(snap?.url) ?? u.url, repoSlug: barrierStr(snap?.repo_slug), changeId, head, buildAt, pill, tone, ...cells, ...snapshotMeta(snap) }
}

function snapshotMeta(snap: ChangeGateSnapshot | null) {
  if (!snap) return { truncated: false, unreachable: false, checkedAt: null, lastOkAt: null, snapshot: false }
  return { truncated: recordOr(snap.ci).checks_truncated === true, unreachable: snap.ok !== true, checkedAt: isoOrNull(snap.checked_at), lastOkAt: isoOrNull(snap.last_ok_at), snapshot: true }
}

/** Whether a workstream meta predates `change_gates` (an older backend): only then may a receipt stand in. */
export const isLegacyGateMeta = (meta: unknown): boolean => !(isPlainRecord(meta) && Object.hasOwn(meta, 'change_gates'))

/** The Merge Gate drives the Unit: blocked or unreachable gates auto-open the gate stage. */
export const isGateUrgent = (g: UnitMergeGate | null | undefined): boolean => !!g && (g.unreachable || g.tone === 'bad')
