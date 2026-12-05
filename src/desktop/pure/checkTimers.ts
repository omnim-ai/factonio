// Mechanical Verification timers: live elapsed seconds while a stage / check group / hook runs, its final
// duration once finished, and the calm amber slow-running threshold. Deterministic: every clock read
// arrives as an explicit `nowMs`.
import type { CheckTiming } from '../types/domain'
import { arrayOr, canonicalField, isPlainRecord, recordOr } from './barrier'
import { posInt } from './cards'
import { fmtDur, low, trailMs } from './formatters'

/** The slow-running threshold without a known hook timeout, and its cap with one. */
export const SLOW_DEFAULT_S = 60
export const SLOW_CAP_S = 120

const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** A finite non-negative duration in seconds, else null (fail closed: no NaN, infinities or negatives). */
export const durationOrNull = (v: unknown): number | null => (finite(v) && v >= 0 ? v : null)

/** A positive integer timeout in seconds, else null. */
export const timeoutOrNull = (v: unknown): number | null => (finite(v) && Number.isInteger(v) && v > 0 ? v : null)

const ISO_DATE_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/

/** A parseable ISO-8601 date-time string (`YYYY-MM-DDTHH:MM...`), else null. */
export const isoOrNull = (v: unknown): string | null => (typeof v === 'string' && ISO_DATE_TIME.test(v) && trailMs(v) !== null ? v : null)

// Finished: the final `durationS`. Running: seconds since `startedAt`, clamped >= 0. Else null.
export function elapsedSeconds(startedAt: unknown, durationS: unknown, running: boolean, nowMs: number): number | null {
  if (!running) return durationOrNull(durationS)
  const start = trailMs(isoOrNull(startedAt))
  return start === null || !finite(nowMs) ? null : Math.max(0, (nowMs - start) / 1000)
}

// `min(120, 0.5 * timeoutS)` for a known positive timeout, else 60s.
export const slowThresholdS = (timeoutS: unknown): number => (finite(timeoutS) && timeoutS > 0 ? Math.min(SLOW_CAP_S, timeoutS * 0.5) : SLOW_DEFAULT_S)

// Only an actively running check that reached its threshold is slow; finished / queued never are.
export const isSlowCheck = (running: boolean, elapsedS: unknown, timeoutS: unknown): boolean =>
  running === true && finite(elapsedS) && elapsedS >= slowThresholdS(timeoutS)

const isLiveGate = (g: unknown): g is Record<string, unknown> => isPlainRecord(g) && g.live === true && g.status === 'running'

// `owner/repo` and `owner-repo` name one repository; a missing repo on either side matches any.
const repoSlug = (r: unknown) => low(r).replace(/[^a-z0-9]+/g, '-')
const sameRepo = (a: unknown, b: unknown) => !a || !b || typeof a !== 'string' || typeof b !== 'string' || repoSlug(a) === repoSlug(b)

// The gate's PR is already in the workstream's `merged_prs` (a bare number or `{ number, repo }`).
function isMergedGate(g: Record<string, unknown>, mergedPrs: unknown): boolean {
  const n = g.pr_number
  if (!posInt(n)) return false
  return arrayOr(mergedPrs).some(e => e === n || (isPlainRecord(e) && e.number === n && sameRepo(e.repo, g.repo_slug || g.repo)))
}

/** A workstream's newest Mechanical Verification per target: GET /cards `mechanical_verifications`, or the
 *  historical `deterministic_gates` only when the canonical key is absent. */
export const workstreamMechanicalVerifications = (meta: unknown): unknown => canonicalField(meta, 'mechanical_verifications', 'deterministic_gates')

// Any workstream's `mechanical_verifications` carries a running live Mechanical Verification run (GET /cards `workstreams`);
// a stale live gate of an already-merged PR never keeps the live ticker or fast poll running.
export function hasLiveChecks(workstreams: unknown): boolean {
  if (!isPlainRecord(workstreams)) return false
  for (const ws of Object.values(workstreams)) {
    const meta = recordOr(ws)
    for (const g of arrayOr(workstreamMechanicalVerifications(meta))) {
      if (isLiveGate(g) && !isMergedGate(g, meta.merged_prs)) return true
    }
  }
  return false
}

/** Which expanded workstreams' tier-2 detail payloads carry a live run, scoped to the session they belong to. */
export interface LiveDetail {
  readonly session: unknown
  readonly expanded: ReadonlySet<string>
}

export const NO_LIVE_DETAIL: LiveDetail = { session: null, expanded: new Set() }

/** One workstream's live contribution update; a report for another session replaces the set, a stale
 *  session's withdrawal is a no-op, and an unchanged contribution returns `prev` (no re-render). */
export function nextLiveDetail(prev: LiveDetail, session: unknown, workstream: string, live: boolean): LiveDetail {
  const same = Object.is(prev.session, session)
  if (!same && !live) return prev
  if (same && prev.expanded.has(workstream) === live) return prev
  const expanded = new Set(same ? prev.expanded : [])
  if (live) expanded.add(workstream)
  else expanded.delete(workstream)
  return { session, expanded }
}

/** Whether any expanded workstream of the focused session currently reports a live run. */
export const liveDetailActive = (d: LiveDetail, session: unknown): boolean => Object.is(d.session, session) && d.expanded.size > 0

/** One rendered timer: its `fmtDur` text (null = omit) and whether it wears the slow highlight. */
export interface CheckTimerView {
  text: string | null
  slow: boolean
}

const NO_TIMER: ReadonlySet<string> = new Set(['queued', 'skipped'])

// Queued and skipped checks show no timer; `running` ticks from `startedAt`; anything else shows its
// final duration when the backend sent one (older backends omit timings: no timer).
export function checkTimer(t: CheckTiming, state: string, nowMs: number, timeoutS: number | null = null): CheckTimerView {
  if (NO_TIMER.has(state)) return { text: null, slow: false }
  const running = state === 'running'
  const s = elapsedSeconds(t.startedAt, t.durationS, running, nowMs)
  return { text: s === null ? null : fmtDur(s), slow: isSlowCheck(running, s, timeoutS) }
}
