import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { retryQuery } from '../../api/queries'
import { useQuery, useQueryClient } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { HISTORY_LIMIT } from '../../pure/constants'
import { finiteOrNull, fmtCount, fmtPct, fmtShortDate, maxOf, passDomain, plural, ptsDelta, trailMs } from '../../pure/formatters'
import { describeSaveError } from '../../pure/repos'
import type { Dict, TrendHistoryPayload, TrendSnapshot, TrendSummary } from '../../types/domain'
import { SparkCard } from './SparkCard'
import type { SparkDomain, TrendMetric } from './SparkCard'

// `passDomain` yields a `[lo, hi]` pair; pin it to the sparkline domain tuple.
const asSparkDomain = (d: readonly number[]): SparkDomain => [Number(d[0]), Number(d[1])]

const TREND_METRICS: readonly TrendMetric[] = [
  {
    metric: 'pass',
    title: 'Verification Pass Rate',
    a: s => finiteOrNull(s.diff_pass_rate),
    b: s => finiteOrNull(s.blackbox_pass_rate),
    domains: (as, bs) => { const d = asSparkDomain(passDomain([...as, ...bs])); return [d, d] },
    upGood: true,
    fmt: fmtPct,
    delta: ptsDelta,
    flat: d => Math.round(d * 100) === 0,
    sub: s => `Behavior ${fmtPct(finiteOrNull(s.blackbox_pass_rate))}`,
    legend: ['Code check', 'Behavior check'],
    read: s => [['Code', fmtPct(finiteOrNull(s.diff_pass_rate))], ['Behavior', fmtPct(finiteOrNull(s.blackbox_pass_rate))]]
  },
  {
    metric: 'escape',
    title: 'Escape Rate',
    a: s => finiteOrNull(s.escape_rate),
    domains: as => [[0, Math.max(0.2, maxOf(as))]],
    upGood: false,
    area: true,
    fmt: fmtPct,
    delta: ptsDelta,
    flat: d => Math.round(d * 100) === 0,
    read: s => [['Escape', fmtPct(finiteOrNull(s.escape_rate))]]
  },
  {
    metric: 'throughput',
    title: 'Workstreams / Throughput',
    // One primary series: cards done (a different scale) lives in the legend and readout only.
    a: s => finiteOrNull(s.workstreams_total),
    domains: as => [[0, maxOf(as) * 1.15 || 1]],
    upGood: true,
    fmt: fmtCount,
    delta: d => String(Math.abs(d)),
    flat: d => d === 0,
    sub: s => `${fmtCount(finiteOrNull(s.cards_done))} cards done`,
    legendText: s => `Workstreams · ${fmtCount(finiteOrNull(s.cards_done))} cards done`,
    read: s => [['', fmtCount(finiteOrNull(s.workstreams_total)), 'workstreams'], ['', fmtCount(finiteOrNull(s.cards_done)), 'cards done']]
  }
]

type TrendState = 'error' | 'loading' | 'populated' | 'empty'

function TrendSkeleton() {
  return <div className="fc-trend-skel" aria-hidden="true">
    {[0, 1, 2].map(i => <div key={i} className="fc-card">
      <span style={{ width: '45%' }} />
      <span style={{ width: '30%', height: '14px' }} />
      <span className="fc-skel-plot" />
    </div>)}
  </div>
}

const isTrendSnapshot = (s: TrendSnapshot | null): s is TrendSnapshot => Boolean(s && typeof s === 'object')

// Object snapshots only, oldest first (stable for equal / unparseable timestamps).
function trendSnapshots(data: TrendHistoryPayload | undefined) {
  const raw = Array.isArray(data?.snapshots) ? data.snapshots.filter(isTrendSnapshot) : []
  return raw.map((s, i): [TrendSnapshot, number] => [s, i]).sort((a, b) => (trailMs(a[0].ts) ?? 0) - (trailMs(b[0].ts) ?? 0) || a[1] - b[1]).map(x => x[0])
}

function trendSummary(data: TrendHistoryPayload | undefined): TrendSummary {
  return data?.summary && typeof data.summary === 'object' ? data.summary : {}
}

function trendState(hasData: boolean, isError: boolean, count: number): TrendState {
  if (!hasData) return isError ? 'error' : 'loading'
  return count ? 'populated' : 'empty'
}

// `N snapshots · Mar 1 – Mar 9` (or `N of M snapshots` when the server capped the window).
function trendSubtitle(summary: TrendSummary, snaps: readonly TrendSnapshot[]) {
  const reported = summary.snapshot_count
  const total = typeof reported === 'number' && Number.isFinite(reported) ? reported : snaps.length
  const first = fmtShortDate(snaps[0]?.ts)
  const lastD = fmtShortDate(snaps[snaps.length - 1]?.ts)
  const count = total > snaps.length ? `${snaps.length} of ${total} snapshots` : plural(snaps.length, 'snapshot', 'snapshots')
  return `${count} · ${first}${snaps.length > 1 && lastD !== first ? ` – ${lastD}` : ''}`
}

function countBySource(snaps: readonly TrendSnapshot[]) {
  return snaps.reduce<Dict<number>>((acc, s) => ({ ...acc, [s.source || 'unknown']: (acc[s.source || 'unknown'] || 0) + 1 }), {})
}

function trendSources(summary: TrendSummary, snaps: readonly TrendSnapshot[]) {
  const bySrc = summary.by_source && typeof summary.by_source === 'object' ? summary.by_source : countBySource(snaps)
  return <div className="fc-trend-srcs" aria-label="Snapshots by source">
    {Object.entries(bySrc).map(([k, v]) => <span key={k} className="fc-trail-pill"><span className="fc-trail-k">{k}</span>{` ${v}`}</span>)}
  </div>
}

function staleAge(dataUpdatedAt: number) {
  const updated = Number(dataUpdatedAt) || 0
  const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
  if (mins == null) return 'earlier'
  return mins < 1 ? 'just now' : `${mins} min ago`
}

function trendAlert(status: number | null, hasData: boolean, dataUpdatedAt: number, onRetry: () => void) {
  return <div className="fc-alert fc-trail-alert" role="alert">
    <Icon name="attention" />
    <div className="fc-trail-alert-body">
      <b>{status ? `Couldn’t refresh snapshots (HTTP ${status}).` : 'Couldn’t refresh snapshots.'}</b>
      {hasData ? ` Showing data from ${staleAge(dataUpdatedAt)}.` : ' The history endpoint could not be loaded.'}
    </div>
    <button type="button" className="fc-btn" data-action="retry-history" onClick={onRetry}>
      <Icon name="retry" />
      {'Retry'}
    </button>
  </div>
}

function trendBody(state: TrendState, snaps: readonly TrendSnapshot[]): ReactNode {
  if (state === 'loading') return <TrendSkeleton />
  if (state === 'empty') {
    return <div className="fc-trail-state" data-state="empty">
      <span className="fc-trail-state-ico"><Icon name="trend" size={16} /></span>
      <h3>{'Snapshots appear automatically as PRs merge'}</h3>
      <p>{'Capture one now with '}<code className="fc-trend-cmd">{'hermes factonio metrics --snapshot'}</code></p>
    </div>
  }
  if (state === 'populated') {
    return <div className="fc-trend-grid">
      {TREND_METRICS.map(cfg => <SparkCard key={cfg.metric} cfg={cfg} snaps={snaps} />)}
    </div>
  }
  return null
}

// GET /metrics/history {snapshots, summary, filters}; `since` follows the page range.
export function MetricsTrendSection({ ctx, range }: { ctx: PluginContext; range: string }) {
  const queryClient = useQueryClient()
  const queryKey = ['factonio', 'metrics-history', range]
  const query = useQuery({
    queryKey,
    queryFn: () => ctx.rest<TrendHistoryPayload>(`/metrics/history?since=${encodeURIComponent(range)}&limit=${HISTORY_LIMIT}`),
    refetchInterval: 30000
  })
  const data = query.data
  const hasData = data != null
  const isError = !!query.isError
  const snaps = trendSnapshots(data)
  const summary = trendSummary(data)
  const state = trendState(hasData, isError, snaps.length)
  const populated = state === 'populated'
  const sub = state === 'loading' ? 'Loading snapshots…' : populated ? trendSubtitle(summary, snaps) : null
  const alert = isError
    ? trendAlert(describeSaveError(query.error).status, hasData, query.dataUpdatedAt, () => retryQuery(query, queryClient, queryKey))
    : null

  return <section className="fc-trend" aria-labelledby="fc-trend-h" aria-busy={state === 'loading' ? 'true' : undefined} data-state={state} data-stale={isError && hasData ? 'true' : undefined}>
    <div className="fc-trend-head">
      <div><h2 id="fc-trend-h">{'Trends'}</h2>{sub ? <p className="fc-sec-sub">{sub}</p> : null}</div>
      {populated ? trendSources(summary, snaps) : null}
    </div>
    {alert}
    {trendBody(state, snaps)}
  </section>
}
