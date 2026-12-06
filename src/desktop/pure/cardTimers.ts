// Optimistic running-card timers: a running card's server-reported duration advances 1s per second
// of client time since the `/cards` snapshot arrived (`dataUpdatedAt`), so no client/server clock
// skew leaks in. Deterministic: every clock read arrives as an explicit `nowMs`.
import type { Card, TrailDecision, WorkstreamSummary } from '../types/domain'
import { durationOrNull } from './checkTimers'
import { fmtDur } from './formatters'
import { supersededIds } from './trail'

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

/** A finished Workstream's wall-clock and summed active seconds (null: unknown, so nothing renders). */
export interface WorkstreamCompletion {
  readonly wallSeconds: number | null
  readonly activeSeconds: number | null
}

type CompletionCard = Pick<Card, 'created_at' | 'completed_at' | 'active_duration_seconds'>

// ISO-8601 with an explicit `Z` / `±HH:MM` offset; an offset-less `ts` would parse as local time.
const ISO_WITH_OFFSET = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(?:Z|([+-])(\d{2}):(\d{2}))$/

// A `Z` (no groups) or `±HH:MM` offset in ms, or null when out of range.
function offsetMs(sign: string | undefined, hh: number, mm: number): number | null {
  if (hh > 23 || mm > 59) return null
  return (sign === '-' ? -1 : 1) * (hh * 60 + mm) * 60_000
}

// The whole-ms (sub-ms truncated) time of an explicit-offset ISO `ts`, or null when any field is out of range or the
// date does not exist. Built from the fields, not `Date.parse`, which normalizes `2026-02-30` to March 2 (Python parity).
function landingTsMs(ts: unknown): number | null {
  const m = typeof ts === 'string' ? ISO_WITH_OFFSET.exec(ts) : null
  if (!m) return null
  const n = (i: number) => Number(m[i] ?? 0)
  const [y, mo, d, h, mi, s] = [n(1), n(2), n(3), n(4), n(5), n(6)]
  const offset = offsetMs(m[8], n(9), n(10))
  if (offset === null || h > 23 || mi > 59 || s > 59) return null
  const at = new Date(0)
  at.setUTCFullYear(y, mo - 1, d)
  if (at.getUTCMonth() !== mo - 1) return null // a nonexistent day or month rolls over into another month
  at.setUTCHours(h, mi, s, Number((m[7] ?? '').slice(0, 3).padEnd(3, '0')))
  return at.getTime() - offset
}

// The whole-ms time of an unsuperseded merged landing row, else null.
function mergedLandingMs(row: TrailDecision, vetoed: Set<unknown>): number | null {
  if (row.is_superseded === true || vetoed.has(row.id)) return null
  const landing = row.decision === 'land_change' || row.decision === 'merge_pr'
  if (!landing || row.result !== 'merged') return null
  return landingTsMs(row.ts)
}

// An exact decimal `n * 10^e`. `String(x)` is the shortest round-trip decimal of a double, the same digits as Python's
// `str(x)` and JSON, so wall and active arithmetic match the backend's `Fraction(str(x))` exactly (`0.3 + 0.7` is 1).
interface Decimal {
  readonly n: bigint
  readonly e: number
}

const DECIMAL = /(\d+)(?:\.(\d+))?(?:e([+-]\d+))?/

// The exact decimal of a finite `x >= 0` (callers validate it first).
function decimalOf(x: number): Decimal {
  const [, whole, frac = '', exp] = DECIMAL.exec(String(x)) as RegExpExecArray
  return { n: BigInt(whole + frac), e: Number(exp ?? 0) - frac.length }
}

// `d` as a bigint count of `10^e` units, for `e <= d.e`.
const scaledTo = (d: Decimal, e: number): bigint => d.n * 10n ** BigInt(d.e - e)

function add(a: Decimal, b: Decimal): Decimal {
  const e = Math.min(a.e, b.e)
  return { n: scaledTo(a, e) + scaledTo(b, e), e }
}

const negate = (d: Decimal): Decimal => ({ n: -d.n, e: d.e })

// floor(d), exact (bigint division truncates, so a negative `d` is clamped by its callers).
function floorWhole(d: Decimal): bigint {
  const e = Math.min(d.e, 0)
  return scaledTo(d, e) / 10n ** BigInt(-e)
}

// Every end candidate in seconds: card `completed_at` values and landings' whole ms.
function endCandidates(cards: readonly CompletionCard[], rows: readonly TrailDecision[]): Decimal[] {
  const ends: Decimal[] = []
  for (const c of cards) {
    const done = positiveTs(c.completed_at)
    if (done !== null) ends.push(decimalOf(done))
  }
  const vetoed = supersededIds(rows)
  for (const row of rows) {
    const ms = mergedLandingMs(row, vetoed)
    if (ms !== null) ends.push({ n: BigInt(ms), e: -3 })
  }
  return ends
}

// floor(max(0, end_ms - start_ms) / 1000) per the spec, exact (floor is monotone, so the latest end wins); null without
// an end. The span never exceeds the largest finite number.
function wallSecondsBetween(startSec: number, ends: readonly Decimal[]): number | null {
  const start = negate(decimalOf(startSec))
  return ends.length === 0 ? null : ends.reduce((wall, end) => Math.max(wall, Number(floorWhole(add(end, start)))), 0)
}

const MAX_WHOLE = BigInt(Number.MAX_VALUE)

// floor of the exact sum, or null when no card qualifies or it exceeds the largest finite number.
function completionActiveSeconds(cards: readonly CompletionCard[]): number | null {
  let sum: Decimal | null = null
  for (const c of cards) {
    const active = durationOrNull(c.active_duration_seconds)
    if (active !== null) sum = add(sum ?? { n: 0n, e: 0 }, decimalOf(active))
  }
  if (sum === null) return null
  const whole = floorWhole(sum)
  return whole > MAX_WHOLE ? null : Number(whole)
}

/** The measurement contract (spec `completion duration`): wall = floor((latest card `completed_at` or unsuperseded
 *  merged landing `ts`) - earliest card `created_at`); an unknown (null) trail hides wall, an empty one counts cards only. */
export function workstreamCompletion(cards: readonly CompletionCard[], rows: readonly TrailDecision[] | null): WorkstreamCompletion {
  let start: number | null = null
  for (const c of cards) {
    const created = positiveTs(c.created_at)
    if (created !== null) start = Math.min(start ?? created, created)
  }
  const wallSeconds = start === null || rows === null ? null : wallSecondsBetween(start, endCandidates(cards, rows))
  return { wallSeconds, activeSeconds: completionActiveSeconds(cards) }
}

/** A `GET /workstreams` summary's completion keys; absent or invalid (null, negative, non-finite, bool, string) read null. */
export function summaryCompletion(ws: Pick<WorkstreamSummary, 'completion_wall_seconds' | 'completion_active_seconds'>): WorkstreamCompletion {
  return { wallSeconds: durationOrNull(ws.completion_wall_seconds), activeSeconds: durationOrNull(ws.completion_active_seconds) }
}
