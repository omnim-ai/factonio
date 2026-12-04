import type { PanelMember, PhaseModel } from '../types/domain'
import { fieldOf, recordOr } from './barrier'
import { PAGE_TABS, PHASE_DISPLAY, PHASE_ORDER, REJECT_VERDICTS, SHA_SHORT, WIRE_PHASE_ALIASES } from './constants'

export function auxModelRoute(phase: string) {
  return `/settings?tab=config:model&aux=factonio_${phase}`
}

/** Historical wire phase (`implement`, `verify-diff`, `verify-blackbox`) -> its canonical key; other strings unchanged, non-strings ''. */
export function normalizeWirePhase(phase: unknown): string {
  const s = typeof phase === 'string' ? phase : ''
  return Object.hasOwn(WIRE_PHASE_ALIASES, s) ? WIRE_PHASE_ALIASES[s]! : s
}

export function phaseDisplayLabel(phase: unknown): string {
  const s = normalizeWirePhase(phase)
  return Object.hasOwn(PHASE_DISPLAY, s) ? PHASE_DISPLAY[s]! : s
}

export const DEFAULT_AUX_MODEL_ROUTE = auxModelRoute('define')

/** Route query `key`, else its historical spelling `legacy` only when `key` is absent (a present blank `key` fails closed). */
export const canonicalParam = (params: URLSearchParams, key: string, legacy: string): string | null =>
  (params.has(key) ? params.get(key) : params.get(legacy)) || null

// `?tab=` wins when it names a known tab; otherwise `?workstream=` opens Decisions, else Overview.
export function resolvePageTab(tabParam: unknown, workstreamParam: unknown) {
  const t = typeof tabParam === 'string' ? tabParam.trim().toLowerCase() : ''
  if (PAGE_TABS.includes(t)) return t
  return typeof workstreamParam === 'string' && workstreamParam.trim() ? 'decisions' : 'overview'
}

export function formatPhaseModelLabel(info: PhaseModel | null | undefined) {
  const i: PhaseModel = info || {}
  return i.provider && i.model ? `${i.provider}/${i.model}` : (i.model || '(profile default)')
}

// Historical aux slots still read as standard: Build's `auxiliary.factonio_implement` route.
const LEGACY_AUX_SLOT: Readonly<Record<string, string>> = { build: 'auxiliary.factonio_implement' }

// Standard sources: unset, off (the opt-in Summary slot), profile:*, or the phase's own auxiliary.factonio_<phase> slot.
export function isStandardModelSource(phase: string, source: unknown) {
  const s = typeof source === 'string' ? source.trim() : ''
  return !s || s === 'unset' || s === 'off' || s.startsWith('profile:') || s === `auxiliary.factonio_${phase}` || s === LEGACY_AUX_SLOT[phase]
}

export function hasCustomModelSource(models: unknown) {
  const map = recordOr(models)
  return PHASE_ORDER.some(phase => !isStandardModelSource(phase, fieldOf(map[phase], 'source')))
}

// Vendor pill for one verify-panel member: null when the label already names the vendor.
export function panelMemberVendorPill(entry: PanelMember | null | undefined, duplicateVendors: unknown) {
  const vendor = entry?.vendor ? String(entry.vendor) : ''
  if (!vendor) return { text: 'unknown', warn: true }
  if ((Array.isArray(duplicateVendors) ? duplicateVendors : []).includes(vendor)) return { text: `${vendor} · dup`, warn: true }
  const label = String(entry?.label ?? '').toLowerCase()
  if (label.startsWith(`${vendor.toLowerCase()}/`)) return null
  return { text: vendor, warn: false }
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

export function fmtIdle(seconds: unknown) {
  const s = Math.max(0, Math.round(Number(seconds) || 0))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.round(s / 60)}m`
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`
}

export const low = (v: unknown) => String(v ?? '').trim().toLowerCase()

export const utf8Bytes = (s: unknown) => (typeof TextEncoder === 'function' ? new TextEncoder().encode(String(s)).length : unescape(encodeURIComponent(String(s))).length)

const pad2 = (n: number) => String(n).padStart(2, '0')

export function dayKeyOfMs(ms: number) {
  const t = new Date(ms)
  return `${t.getFullYear()}-${pad2(t.getMonth() + 1)}-${pad2(t.getDate())}`
}

export const shortSha = (s: unknown) => String(s || '').slice(0, SHA_SHORT)

export const fmtKiB = (n: unknown) => `${(Math.max(0, Number(n) || 0) / 1024).toFixed(1)} KiB`

// Inline-SVG sparkline geometry. Pure helpers, exported for tests.
export const SPARK = { W: 240, H: 56, PX: 4, PT: 6, PB: 6 }

export const finiteOrNull = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : null)

export function sparkX(i: number, n: number) {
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

export const fmtCount = (v: unknown) => (finiteOrNull(v) == null ? '—' : String(v))

export const fmtShortDate = (ts: unknown) => {
  const ms = trailMs(ts)
  return ms == null ? '—' : new Date(ms).toLocaleDateString([], { month: 'short', day: 'numeric' })
}

export const ptsDelta = (d: number) => `${Math.round(Math.abs(d) * 100)} pts`

export const passDomain = (vals: readonly (number | null | undefined)[]) => (vals.some(v => v != null && v < 0.6) ? [0, 1] : [0.6, 1])

export const maxOf = (vals: readonly (number | null | undefined)[]) => Math.max(0, ...vals.filter((v): v is number => v != null))

export function fmtTime(ts: number | null | undefined) {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export type VerdictTone = 'pass' | 'reject' | 'warn'

// 'pass' | 'reject' | 'warn' (inconclusive) | null — normalizes the API verdict for tones and resolution.
export function verdictTone(v: unknown): VerdictTone | null {
  const s = String(v || '').toLowerCase()
  if (!s) return null
  if (REJECT_VERDICTS.has(s)) return 'reject'
  if (s === 'pass') return 'pass'
  if (s === 'inconclusive') return 'warn'
  return null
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

// "tozes-factonio-improve-factonio-sidebar" + repo "tozes/factonio" -> { repo: "factonio", slug: "improve-factonio-sidebar" }
/** `validators.make_workstream`'s slug base: lowercase, runs of other than `[a-z0-9-]` as `-`, no edge `-`. */
export const kebabSlug = (s: string) => s.toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '')

// Strips the `<owner>-<repo>-` prefix `make_workstream` derives from any of `repos` (matched case-insensitively).
export function wsName(workstream: string | null | undefined, repos: Iterable<unknown>): { repo: string | null; slug: string } {
  if (!workstream) return { repo: null, slug: 'Ungrouped' }
  const low = workstream.toLowerCase()
  for (const r of repos) {
    const [owner, name] = String(r).split('/')
    if (!owner || !name) continue
    const o = kebabSlug(owner)
    const n = kebabSlug(name)
    if (!o || !n) continue
    const p = `${o}-${n}-`
    if (low.startsWith(p) && workstream.length > p.length) return { repo: name, slug: workstream.slice(p.length) }
  }
  return { repo: null, slug: workstream }
}

/** Status-bar counts as served by `GET /status`; any field may be missing on older backends. */
export interface StatusPillCounts {
  running?: unknown
  blocked?: unknown
  triage?: unknown
  unresolved_attention?: unknown
}

export interface StatusPillSummary {
  running: number
  attention: number
  dot: 'red' | 'green' | 'muted'
  label: string
}

const countOrNull = (v: unknown): number | null => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null)

// Attention = `unresolved_attention` (blocked + triage + unresolved reject/inconclusive verdicts) when the
// backend sends a valid count; older backends that omit it fall back to blocked + triage.
const attentionCount = (c: StatusPillCounts): number =>
  countOrNull(c.unresolved_attention) ?? (countOrNull(c.blocked) ?? 0) + (countOrNull(c.triage) ?? 0)

const statusPillDot = (running: number, attention: number): StatusPillSummary['dot'] =>
  attention ? 'red' : (running ? 'green' : 'muted')

export function statusPillSummary(counts: StatusPillCounts | null | undefined): StatusPillSummary {
  const c: StatusPillCounts = counts && typeof counts === 'object' ? counts : {}
  const running = countOrNull(c.running) ?? 0
  const attention = attentionCount(c)
  const label = running || attention ? `Factonio ${running} run · ${attention} attn` : 'Factonio idle'
  return { running, attention, dot: statusPillDot(running, attention), label }
}

/** The status-bar pill: `ok` (fresh or loading), `stale` (cached counts after a failed refresh) or `error`. */
export interface StatusPillView {
  dot: 'red' | 'amber' | 'green' | 'muted'
  label: string
  title: string
  state: 'ok' | 'stale' | 'error'
}

const STATUS_PILL_TITLE = 'Show Factonio sidebar'

const statusFailureText = (error: { status: number | null } | null | undefined) =>
  (error?.status ? `GET /status returned ${error.status}` : 'GET /status could not be reached')

// `GET /status` failed: no counts yet reads as unavailable; cached counts stay (urgent red kept) marked stale.
export function statusPillView(data: { counts?: StatusPillCounts | null } | null | undefined, isError: boolean, error: { status: number | null } | null | undefined): StatusPillView {
  const s = statusPillSummary(data?.counts)
  if (!isError) return { dot: s.dot, label: s.label, title: STATUS_PILL_TITLE, state: 'ok' }
  const why = statusFailureText(error)
  if (data == null) return { dot: 'amber', label: 'Factonio unavailable', title: `Factonio status unavailable: ${why}. ${STATUS_PILL_TITLE}`, state: 'error' }
  return { dot: s.attention ? 'red' : 'amber', label: `${s.label} · stale`, title: `Couldn’t refresh Factonio status: ${why}; showing the last known counts. ${STATUS_PILL_TITLE}`, state: 'stale' }
}
