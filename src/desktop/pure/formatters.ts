import { SHA_SHORT } from './constants'

export const DEFAULT_AUX_MODEL_ROUTE = '/settings?tab=config:model&aux=factonio_define'

/** Route query `key`, else its historical spelling `legacy` only when `key` is absent (a present blank `key` fails closed). */
export const canonicalParam = (params: URLSearchParams, key: string, legacy: string): string | null =>
  (params.has(key) ? params.get(key) : params.get(legacy)) || null

// An external link the Desktop may open: literally `https://` + non-whitespace, parsing as a URL without userinfo;
// returned as the parser's normalized href (else null).
const HTTPS_PREFIX_RE = /^https:\/\/\S+$/i

export function safeHttpsUrl(raw: unknown): string | null {
  if (typeof raw !== 'string' || !HTTPS_PREFIX_RE.test(raw)) return null
  let url: URL
  try {
    url = new URL(raw)
  } catch {
    return null
  }
  return url.username === '' && url.password === '' ? url.href : null
}

export function fmtDur(seconds: number | null | undefined) {
  if (seconds == null || Number.isNaN(seconds)) return '—'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

export function fmtPct(ratio: number | null | undefined) {
  if (ratio == null || Number.isNaN(ratio)) return '—'
  return `${Math.round(ratio * 100)}%`
}

export const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`

// trail.db stores microsecond ISO timestamps; Date.parse needs milliseconds.
export function trailMs(ts: unknown) {
  const ms = Date.parse(String(ts || '').replace(/(\.\d{3})\d+/, '$1'))
  return Number.isNaN(ms) ? null : ms
}

export function fmtTrailClock(ts: unknown) {
  const ms = trailMs(ts)
  return ms == null ? '—' : new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false })
}

export function fmtAgo(ts: unknown, now = Date.now()) {
  const ms = trailMs(ts)
  if (ms == null) return ''
  const m = Math.round((now - ms) / 60000)
  if (m < 1) return 'just now'
  if (m < 60) return `${m}m ago`
  if (m < 1440) return `${Math.floor(m / 60)}h ${m % 60}m ago`
  return `${Math.floor(m / 1440)}d ago`
}

const pad2 = (n: number) => String(n).padStart(2, '0')

export function dayKeyOfMs(ms: number) {
  const t = new Date(ms)
  return `${t.getFullYear()}-${pad2(t.getMonth() + 1)}-${pad2(t.getDate())}`
}

export const shortSha = (s: unknown) => String(s || '').slice(0, SHA_SHORT)

// Inline-SVG sparkline geometry.
export const SPARK = { W: 240, H: 56, PX: 4, PT: 6, PB: 6 }

const finiteOrNull = (v: unknown): number | null => (Number.isFinite(v) ? Number(v) : null)

function sparkX(i: number, n: number) {
  return n === 1 ? SPARK.W / 2 : SPARK.PX + (i * (SPARK.W - 2 * SPARK.PX)) / (n - 1)
}

function sparkY(v: number, lo: number, hi: number) {
  return SPARK.PT + (1 - (v - lo) / (hi - lo || 1)) * (SPARK.H - SPARK.PT - SPARK.PB)
}

export type SparkPoint = [number, number]

// [[x, y] | null] per snapshot; null where the value is missing.
export function sparkPoints(values: readonly unknown[], lo: number, hi: number): (SparkPoint | null)[] {
  const n = values.length
  return values.map((raw, i) => {
    const v = finiteOrNull(raw)
    return v == null ? null : [Number(sparkX(i, n).toFixed(1)), Number(sparkY(v, lo, hi).toFixed(1))]
  })
}

// "M x,y L x,y …"; a missing value starts a new segment instead of bridging the gap.
export function sparkPath(points: Iterable<readonly [number, number] | null | undefined>) {
  let d = ''
  let pen = false
  for (const p of points) {
    if (!p) { pen = false; continue }
    d += `${d ? ' ' : ''}${pen ? 'L' : 'M'}${p[0]},${p[1]}`
    pen = true
  }
  return d
}

export function groupBy<T, K>(list: Iterable<T>, key: (x: T) => K): Map<K, T[]> {
  const m = new Map<K, T[]>()
  for (const x of list) {
    const k = key(x)
    let bucket = m.get(k)
    if (!bucket) {
      bucket = []
      m.set(k, bucket)
    }
    bucket.push(x)
  }
  return m
}
