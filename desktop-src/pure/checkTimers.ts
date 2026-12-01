// Automated Checks timers: live elapsed seconds while a stage / pillar / hook runs, its final
// duration once finished, and the calm amber slow-running threshold. Deterministic: every clock read
// arrives as an explicit `nowMs`.
import type { CheckTiming } from '../types/domain'
import { arrayOr, fieldOf, isPlainRecord, recordOr } from './barrier'
import { fmtDur, trailMs } from './formatters'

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

const isLiveGate = (g: unknown) => isPlainRecord(g) && g.live === true && g.status === 'running'

// Any workstream's `deterministic_gates` carries a running live Phase 3a run (GET /cards `workstreams`).
export function hasLiveChecks(workstreams: unknown): boolean {
  if (!isPlainRecord(workstreams)) return false
  for (const ws of Object.values(workstreams)) {
    for (const g of arrayOr(fieldOf(recordOr(ws), 'deterministic_gates'))) {
      if (isLiveGate(g)) return true
    }
  }
  return false
}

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
