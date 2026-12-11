// Insights tile presentation: how each served tile value reads (rates as %, `avg_retries` as retries per
// unit, counts as integers) and which of a bucket's own fields its sparkline point plots. Tile numbers are
// always the served `value` / `previous` / `delta`; buckets only feed the per-period sparkline and table.
import { fmtPct } from '../../pure/formatters'
import type { InsightsBucket, InsightsTile } from '../../types/api.generated'

type Unit = 'rate' | 'retries' | 'count' | 'number'

/** The served tile keys whose bucket fields are known; any other key renders its value with no sparkline. */
const BUCKET_POINT: Readonly<Record<string, (b: InsightsBucket) => number | null>> = {
  code_check_pass_rate: b => (b.code_check.total ? b.code_check.pass / b.code_check.total : null),
  behavior_check_pass_rate: b => (b.behavior_check.total ? b.behavior_check.pass / b.behavior_check.total : null),
  escape_rate: b => (b.escapes.verified ? b.escapes.escaped / b.escapes.verified : null),
  avg_retries: b => (b.retries.units ? b.retries.retries / b.retries.units : null),
  workstreams_count: b => b.workstreams_started,
}

const UNIT: Readonly<Record<string, Unit>> = {
  code_check_pass_rate: 'rate', behavior_check_pass_rate: 'rate', escape_rate: 'rate', avg_retries: 'retries', workstreams_count: 'count',
}

const unitOf = (key: string): Unit => UNIT[key] ?? 'number'

const finite = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v)

const twoDp = (v: number) => (Math.round(v * 100) / 100).toFixed(2)

const SHOW: Readonly<Record<Unit, (v: number) => string>> = {
  rate: v => fmtPct(v),
  retries: v => `${twoDp(v)} retries per unit`,
  count: v => String(Math.round(v)),
  number: v => String(Math.round(v * 100) / 100),
}

/** A served tile value (`value` or `previous`) as text; null or non-finite reads "—". */
export function tileValue(key: string, v: number | null | undefined): string {
  return finite(v) ? SHOW[unitOf(key)](v) : '—'
}

/** A served `previous` as the change line's reference (`86%`, `0.14`, `18`); the tile's value already names the unit. */
export function tilePrevious(key: string, v: number | null | undefined): string {
  return unitOf(key) === 'retries' && finite(v) ? twoDp(v) : tileValue(key, v)
}

const DELTA: Readonly<Record<Unit, (abs: number) => string>> = {
  rate: abs => `${Math.round(abs * 100)} pts`,
  retries: abs => twoDp(abs),
  count: abs => String(Math.round(abs)),
  number: abs => String(Math.round(abs * 100) / 100),
}

/** The served `delta` signed (`+5 pts`, `−0.25`, `±0`); null reads "—". */
export function tileDelta(key: string, delta: number | null | undefined): string {
  if (!finite(delta)) return '—'
  const text = DELTA[unitOf(key)](Math.abs(delta))
  if (/^0(\.0+)?( pts)?$/.test(text)) return `±${text}`
  return `${delta > 0 ? '+' : '−'}${text}`
}

/** One sparkline point per bucket from that bucket's own fields (null where it has no data). */
export function bucketSeries(key: string, buckets: readonly InsightsBucket[]): (number | null)[] | null {
  const point = Object.hasOwn(BUCKET_POINT, key) ? BUCKET_POINT[key] : undefined
  return point === undefined ? null : buckets.map(point)
}

/**
 * The y-domain of a tile's sparkline: a rate spans tenths around its points (from 0 unless every point is at least
 * 50%, up to at least 10%); everything else runs from 0 to its largest point (at least 1).
 */
export function seriesDomain(key: string, series: readonly (number | null)[]): [number, number] {
  const points = series.filter(finite)
  if (unitOf(key) !== 'rate') return [0, Math.max(1, ...points)]
  const lo = points.length === 0 ? 0 : Math.min(...points)
  const hi = Math.max(0, ...points)
  return [lo >= 0.5 ? Math.min(0.9, Math.floor(lo * 10) / 10) : 0, Math.max(0.1, Math.ceil(hi * 10) / 10)]
}

/** A bucket's own value of `key`, formatted like the tile (the data table cell). */
export function bucketCell(tile: Pick<InsightsTile, 'key'>, bucket: InsightsBucket): string {
  const series = bucketSeries(tile.key, [bucket])
  return tileValue(tile.key, series?.[0] ?? null)
}

const FRACTION: Readonly<Record<Unit, ((n: number, d: number) => string) | null>> = {
  rate: (n, d) => `${n} of ${d}`,
  retries: (n, d) => `${n} retries over ${d} units`,
  count: null,
  number: (n, d) => `${n} / ${d}`,
}

/** The served `numerator` / `denominator` behind a tile, or null for a count tile. */
export function tileFraction(tile: Pick<InsightsTile, 'key' | 'numerator' | 'denominator'>): string | null {
  const fmt = FRACTION[unitOf(tile.key)]
  return fmt === null ? null : fmt(tile.numerator, tile.denominator)
}
