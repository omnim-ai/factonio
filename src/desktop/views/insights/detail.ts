// Inline comparison presentation (`GET /v2/insights/detail`): the wording of served breakdowns, contributors, call
// states and hook timings. Every number is served; nothing here computes, merges or re-ranks a statistic.
import type { InsightsCallDistribution, InsightsContributorResponse, InsightsDetailContributor, InsightsDetailGroup, InsightsDetailResponse } from '../../types/api.generated'
import { isoDay, perfValue } from './perf'
import type { PerfSection } from './perf'

type Rec = Record<string, unknown>
const isRecord = (v: unknown): v is Rec => typeof v === 'object' && v !== null && !Array.isArray(v)
const num = (v: unknown) => typeof v === 'number' && Number.isFinite(v)
const numOrNull = (v: unknown) => v === null || num(v)
const strOrNull = (v: unknown) => v === null || typeof v === 'string'
const every = (v: unknown, ok: (x: Rec) => boolean) => Array.isArray(v) && v.every(x => isRecord(x) && ok(x))
/** `count`, `median` and `p90` as served statistics. */
const isStats = (v: Rec) => num(v['count']) && numOrNull(v['median']) && numOrNull(v['p90'])

const isGroup = (g: Rec) => isStats(g) && typeof g['by'] === 'string' && typeof g['label'] === 'string' && strOrNull(g['kind']) && (g['optional'] === null || typeof g['optional'] === 'boolean')

const isRow = (c: Rec) => typeof c['key'] === 'string' && strOrNull(c['card_id']) && num(c['ended_ms']) && num(c['value'])
  && strOrNull(c['phase']) && strOrNull(c['route']) && strOrNull(c['model'])

const isHook = (h: Rec) => typeof h['name'] === 'string' && typeof h['kind'] === 'string' && typeof h['optional'] === 'boolean' && numOrNull(h['seconds'])

const isDistribution = (d: Rec) => isStats(d) && typeof d['metric'] === 'string' && numOrNull(d['max'])

/** A served bucket page (statistics, breakdowns, contributors), every element the view reads; anything else is no page. */
export const isDetailPage = (v: unknown): v is InsightsDetailResponse =>
  isRecord(v) && isStats(v) && strOrNull(v['next_cursor']) && every(v['groups'], isGroup) && every(v['contributors'], isRow)

/** A served single-contributor answer, every element the view reads; anything else reads as none. */
export const isContributor = (v: unknown): v is InsightsContributorResponse =>
  isRecord(v) && isRecord(v['contributor']) && isRow(v['contributor']) && isRecord(v['statistics']) && Object.values(v['statistics']).every(numOrNull)
  && strOrNull(v['call_state']) && numOrNull(v['tokens_per_second']) && every(v['distributions'], isDistribution) && every(v['hooks'], isHook)

const BY_TITLE: Readonly<Record<string, string>> = { phase: 'Phase', route_model: 'Route · Model', hook: 'Check' }

/** The served breakdowns in served order, one table per `by` (each keeps the server's median-first order). */
export function breakdowns(groups: readonly InsightsDetailGroup[]): { readonly by: string; readonly title: string; readonly rows: InsightsDetailGroup[] }[] {
  const out = new Map<string, InsightsDetailGroup[]>()
  for (const g of groups) out.set(g.by, [...(out.get(g.by) ?? []), g])
  return [...out].map(([by, rows]) => ({ by, title: BY_TITLE[by] ?? by, rows }))
}

/** A check row's name with its served kind and optional flag (`fast-path-formal · formal_spec, optional`). */
export const groupLabel = (g: Pick<InsightsDetailGroup, 'label' | 'kind' | 'optional'>): string =>
  g.kind === null ? g.label : `${g.label} · ${g.kind}${g.optional === true ? ', optional' : ''}`

/** The contributor's served Card ID, or what it is when no exact Card is evidenced. */
export const contributorName = (c: Pick<InsightsDetailContributor, 'card_id'>, section: PerfSection): string =>
  c.card_id ?? (section === 'checks' ? 'Unlinked receipt' : 'Unlinked run')

/** Why a contributor has no Card (null when it has one). */
export function unlinkedNote(c: Pick<InsightsDetailContributor, 'card_id'>, section: PerfSection): string | null {
  if (c.card_id !== null) return null
  return section === 'checks'
    ? 'This receipt is not tied to one exact Card, so it is counted here without a Card link.'
    : 'No exact Card is evidenced for this run, so it is counted here without a Card link.'
}

const hourMinute = (ms: number) => new Date(ms).toISOString().slice(11, 16)

/** `2026-12-03 14:05 UTC`. */
export const endedText = (ms: number) => `${isoDay(ms)} ${hourMinute(ms)} UTC`

/** The worker labels a contributor carries (`build · anthropic · claude-x`), or null for a receipt. */
export function workerText(c: Pick<InsightsDetailContributor, 'phase' | 'route' | 'model'>): string | null {
  const parts = [c.phase, c.route, c.model].filter((p): p is string => typeof p === 'string' && p !== '')
  return parts.length === 0 ? null : parts.join(' · ')
}

const CALL_STATE: Readonly<Record<string, string>> = {
  partial: 'Some calls lack a measurement; each distribution uses only its complete series.',
  empty: 'No completed model calls were recorded for this run.',
  expired: 'Call details passed the retention period and were removed; the run values above remain.',
  unavailable: 'Call details could not be read; the run values above remain.',
}

/** The served `call_state` explained; null when calls are measured (`ok`) or do not apply (a receipt). */
export const callStateNote = (state: InsightsContributorResponse['call_state']): string | null => (state === null ? null : CALL_STATE[state] ?? null)

const DIST: Readonly<Record<string, { readonly label: string; readonly unit: string }>> = {
  call_seconds: { label: 'Each call’s duration', unit: 'seconds' },
  output_tokens: { label: 'Each call’s output', unit: 'tokens' },
}

/** One served per-call distribution as a row (`Each call’s duration`, `median 2s · P90 4s · max 6s · 12 calls`); null for
 * a metric this view does not know (additive rollout). */
export function distributionRow(d: InsightsCallDistribution): readonly [string, string] | null {
  const view = DIST[d.metric]
  if (view === undefined) return null
  if (d.count === 0) return [view.label, 'No complete series']
  const v = (x: number | null) => perfValue(view.unit, x)
  return [view.label, `median ${v(d.median)} · P90 ${v(d.p90)} · max ${v(d.max)} · ${d.count === 1 ? '1 call' : `${d.count} calls`}`]
}

/** Served throughput: output tokens per measured call second, or why there is none. */
export function throughputText(tps: number | null): string {
  if (typeof tps !== 'number' || !Number.isFinite(tps)) return 'Not measured: needs complete output and duration pairs with measured time.'
  return `${Math.round(tps * 10) / 10} output tokens per measured second`
}

/** A served hook time (`17s`), or that it has no timing. */
export const hookSeconds = (s: number | null) => (s === null ? 'No timing' : perfValue('seconds', s))

/** `Contributing Cards 21–40 of 57` for a page that starts after `offset` earlier contributors. */
export const pageText = (offset: number, shown: number, count: number) =>
  shown === 0 ? 'No contributing Cards' : `Contributing Cards ${offset + 1}–${offset + shown} of ${count}`
