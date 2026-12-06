// Optimistic running-card timers: a running card's server-reported duration advances 1s per second
// of client time since the `/cards` snapshot arrived (`dataUpdatedAt`), so no client/server clock
// skew leaks in. Deterministic: every clock read arrives as an explicit `nowMs`.
import type { Card } from '../types/domain'
import { durationOrNull } from './checkTimers'
import { fmtDur } from './formatters'

type TimedCard = Pick<Card, 'status' | 'active_duration_seconds' | 'elapsed_seconds'>

/** A duration surface: its snapshot seconds and whether its card is running. */
export interface CardTimerTarget {
  readonly baseSeconds: number
  readonly running: boolean
}

/** A card row's `.fc-sb-dur` text and its `Active … · Wall …` tooltip. */
export interface CardRowDurationView {
  readonly text: string
  readonly title: string
}

const finiteNumber = (v: unknown): v is number => Number.isFinite(v)
const validAnchor = (v: unknown): v is number => finiteNumber(v) && v > 0

/** The snapshot anchor (ms) while the pane is visible and the query healthy, else null (no ticking). */
export function cardTimerAnchorMs(visible: boolean, isError: boolean, dataUpdatedAt: unknown): number | null {
  return visible === true && isError !== true && validAnchor(dataUpdatedAt) ? dataUpdatedAt : null
}

export const isCardRunning = <T extends Pick<Card, 'status'>>(card: T | null | undefined): card is T => card?.status === 'running'

/** `active_duration_seconds ?? elapsed_seconds` (a reported `0` stays `0`), failing closed to null. */
export function cardPrimaryBaseSeconds(card: Pick<Card, 'active_duration_seconds' | 'elapsed_seconds'> | null | undefined): number | null {
  return card ? durationOrNull(card.active_duration_seconds ?? card.elapsed_seconds) : null
}

/** A positive finite timestamp (a card's `started_at`), else null. */
export const positiveTs = (v: unknown): number | null => (validAnchor(v) ? v : null)

const UNSTARTED = new Set(['ready', 'todo'])

/** The primary seconds, except an unstarted (`ready` / `todo`) card without active time has no timer. */
export function startedDurationSeconds(status: unknown, active: unknown, elapsed: unknown): number | null {
  if (active == null && UNSTARTED.has(String(status))) return null
  return durationOrNull(active ?? elapsed)
}

/** A spine stage's timer: none for an unstarted card (its wait time is not a duration). */
export function cardPrimaryTimer(card: TimedCard | null | undefined): CardTimerTarget | null {
  const baseSeconds = startedDurationSeconds(card?.status, card?.active_duration_seconds, card?.elapsed_seconds)
  return baseSeconds === null ? null : { baseSeconds, running: isCardRunning(card) }
}

/** Only a running card with a valid duration and snapshot anchor ticks. */
export function shouldTickCard(running: boolean, baseSeconds: unknown, anchorMs: unknown): boolean {
  return running === true && durationOrNull(baseSeconds) !== null && validAnchor(anchorMs)
}

/** A row ticks when any of its primary, Active or Wall durations ticks. */
export function shouldTickCardRow(card: TimedCard | null | undefined, anchorMs: unknown): boolean {
  // The primary duration is `active ?? elapsed`, so checking both covers it.
  return isCardRunning(card) && (shouldTickCard(true, card.active_duration_seconds, anchorMs) || shouldTickCard(true, card.elapsed_seconds, anchorMs))
}

/** The snapshot duration plus whole seconds since the anchor (never negative); null when invalid. */
export function optimisticDurationSeconds(baseSeconds: unknown, running: boolean, anchorMs: unknown, nowMs: unknown): number | null {
  const base = durationOrNull(baseSeconds)
  if (base === null) return null
  if (running !== true || !validAnchor(anchorMs) || !finiteNumber(nowMs)) return base
  return base + Math.max(0, Math.floor((nowMs - anchorMs) / 1000))
}

export function cardDurationText(baseSeconds: unknown, running: boolean, anchorMs: unknown, nowMs: unknown): string | null {
  const s = optimisticDurationSeconds(baseSeconds, running, anchorMs, nowMs)
  return s === null ? null : fmtDur(s)
}

export function cardRowDurationView(card: TimedCard | null | undefined, anchorMs: unknown, nowMs: unknown): CardRowDurationView {
  const running = isCardRunning(card)
  const at = (base: unknown) => cardDurationText(base, running, anchorMs, nowMs) ?? '—'
  return {
    text: at(startedDurationSeconds(card?.status, card?.active_duration_seconds, card?.elapsed_seconds)),
    title: `Active ${at(card?.active_duration_seconds)} · Wall ${at(card?.elapsed_seconds)}`
  }
}
