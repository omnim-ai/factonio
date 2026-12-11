import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent } from 'react'
import { useStatusQuery, useV2Query } from '../../api/live'
import { INSIGHT_RANGES, navigatePage, pageHref, useRoute } from '../../api/routes'
import { useState } from '../../api/runtime'
import { getInsights, getRepos, hasCapability, v2Key } from '../../api/v2'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import { SPARK, fmtDur, sparkPath, sparkPoints } from '../../pure/formatters'
import type { InsightsBucket, InsightsPhaseDuration, InsightsResponse, InsightsTile, ReposResponse, StatusResponse } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'
import { bucketCell, bucketSeries, seriesDomain, tileDelta, tileFraction, tilePrevious, tileValue } from './tiles'

export type InsightRange = (typeof INSIGHT_RANGES)[number]

export const DEFAULT_RANGE: InsightRange = '30d'

const RANGE_OPTIONS: readonly { value: InsightRange; label: string }[] = [
  { value: '7d', label: '7 days' }, { value: '30d', label: '30 days' }, { value: 'all', label: 'All time' },
]

const rangeLabel = (r: InsightRange) => RANGE_OPTIONS.find(o => o.value === r)?.label ?? r

interface Scope { readonly range: InsightRange; readonly repo: string }

/** `?range=&repo=` (route state): a change writes the route and the view re-renders from it. */
function useScope() {
  const route = useRoute()
  const scope: Scope = { range: route.range ?? DEFAULT_RANGE, repo: (route.repo ?? '').trim() }
  const apply = (next: Scope) => navigatePage({ tab: 'insights', range: next.range, repo: next.repo })
  return [scope, apply] as const
}

/** The one pointer to where model routing is configured (Insights only measures it). */
const POLICY_HREF = pageHref({ tab: 'settings', section: 'policy' })

function PolicyLink() {
  return <p className="fc2-ins-policy">
    {'Model routing and the Verification Panel are set in '}
    <NavLink key="a" href={POLICY_HREF} className="fc2-link" arrow={false}>{'Factory policy'}</NavLink>
    {'.'}
  </p>
}

const shortDay = (ms: number) => new Date(ms).toLocaleDateString([], { month: 'short', day: 'numeric' })

function Sparkline({ tile, buckets }: { tile: InsightsTile; buckets: readonly InsightsBucket[] }) {
  const series = bucketSeries(tile.key, buckets)
  if (series === null || series.length === 0) return null
  const [lo, hi] = seriesDomain(tile.key, series)
  const points = sparkPoints(series, lo, hi)
  const last = [...points].reverse().find(p => p !== null) ?? null
  return <svg className="fc2-ins-spark" viewBox={`0 0 ${SPARK.W} ${SPARK.H}`} preserveAspectRatio="none" role="img" data-points={series.length}
    aria-label={`${tile.label} per period, ${shortDay((buckets[0] as InsightsBucket).start_ms)} to ${shortDay((buckets[buckets.length - 1] as InsightsBucket).start_ms)}`}>
    <line key="b" className="fc2-ins-base" x1={0} x2={SPARK.W} y1={SPARK.H - SPARK.PB} y2={SPARK.H - SPARK.PB} />
    <path key="p" className="fc2-ins-line" d={sparkPath(points)} />
    {last === null ? null : <circle key="d" className="fc2-ins-dot" cx={last[0]} cy={last[1]} r={3} />}
  </svg>
}

function Tile({ tile, buckets }: { tile: InsightsTile; buckets: readonly InsightsBucket[] }) {
  const id = `fc2-ins-tile-${tile.key.replace(/[^A-Za-z0-9_-]+/g, '-')}`
  return <article className="fc2-ins-tile" data-key={tile.key} aria-labelledby={id}>
    <h4 key="h" id={id} className="fc2-ins-tile-h">{tile.label}</h4>
    <p key="v" className="fc2-ins-val" data-field="value">{tileValue(tile.key, tile.value)}</p>
    <p key="d" className="fc2-ins-delta">
      <span key="d" data-field="delta">{tileDelta(tile.key, tile.delta)}</span>
      <span key="p" className="fc2-help" data-field="previous">{tile.previous === null ? ' · no earlier period' : ` from ${tilePrevious(tile.key, tile.previous)}`}</span>
    </p>
    {tileFraction(tile) === null ? null : <p key="f" className="fc2-help fc2-ins-frac">{tileFraction(tile)}</p>}
    <Sparkline key="s" tile={tile} buckets={buckets} />
  </article>
}

function BucketTable({ data }: { data: InsightsResponse }) {
  return <table className="fc2-ins-table" data-table="buckets">
    <caption key="c" className="fc2-sr-only">{'The buckets the sparklines draw, oldest to newest'}</caption>
    <thead key="h"><tr>
      <th key="p" scope="col">{'Period'}</th>
      {data.tiles.map(t => <th key={t.key} scope="col" className="fc2-num">{t.label}</th>)}
    </tr></thead>
    <tbody key="b">
      {data.buckets.map(b => <tr key={String(b.start_ms)}>
        <th key="p" scope="row">{shortDay(b.start_ms)}</th>
        {data.tiles.map(t => <td key={t.key} className="fc2-num">{bucketCell(t, b)}</td>)}
      </tr>)}
    </tbody>
  </table>
}

function PhaseTable({ rows }: { rows: readonly InsightsPhaseDuration[] }) {
  return <table className="fc2-ins-table" data-table="phases">
    <thead key="h"><tr>
      <th key="p" scope="col">{'Phase'}</th>
      <th key="m" scope="col" className="fc2-num">{'Median'}</th>
      <th key="9" scope="col" className="fc2-num">{'P90'}</th>
      <th key="n" scope="col" className="fc2-num">{'Cards'}</th>
    </tr></thead>
    <tbody key="b">
      {rows.map(r => <tr key={r.phase} data-phase={r.phase}>
        <th key="p" scope="row">{r.label}</th>
        <td key="m" className="fc2-num">{fmtDur(r.median_seconds)}</td>
        <td key="9" className="fc2-num">{fmtDur(r.p90_seconds)}</td>
        <td key="n" className="fc2-num">{String(r.count)}</td>
      </tr>)}
    </tbody>
  </table>
}

function InsightsContent({ data, range }: { data: InsightsResponse; range: InsightRange }) {
  const [table, setTable] = useState(false)
  return [
    data.tiles.some(t => t.previous !== null) ? <div key="cmp" className="fc2-help" data-field="comparison">{`Each change is against the previous ${rangeLabel(range)}.`}</div> : null,
    <div key="tiles" className="fc2-ins-tiles">
      {data.tiles.map(t => <Tile key={t.key} tile={t} buckets={data.buckets} />)}
    </div>,
    <div key="tbl" className="fc2-ins-sec">
      <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="toggle-table" aria-expanded={table ? 'true' : 'false'} aria-controls="fc2-ins-buckets" onClick={() => setTable(t => !t)}>
        {table ? 'Hide the data table' : 'Show the data table'}
      </button>
      <div key="t" id="fc2-ins-buckets" hidden={!table}>{table ? <BucketTable data={data} /> : null}</div>
    </div>,
    <div key="ph" className="fc2-ins-sec">
      <h3 key="h" className="fc2-ins-h">{'Phase durations'}</h3>
      {data.phase_durations.length === 0 ? <p key="e" className="fc2-help">{'No phase durations in this range yet.'}</p> : <PhaseTable key="t" rows={data.phase_durations} />}
    </div>,
  ]
}

function RepoSelect({ value, repos, onChange }: { value: string; repos: readonly string[]; onChange: (repo: string) => void }) {
  return <select className="fc2-in" name="repo" aria-label="Repository" value={value} onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(String(e.target.value))}>
    <option key="" value="">{'All repositories'}</option>
    {repos.map(slug => <option key={slug} value={slug}>{slug}</option>)}
    {value === '' || repos.includes(value) ? null : <option key="cur" value={value}>{value}</option>}
  </select>
}

function InsightsSurface({ ctx, status }: { ctx: PluginContext; status: StatusResponse }) {
  const [scope, apply] = useScope()
  const query = { range: scope.range, repo: scope.repo }
  const insights = useV2Query<InsightsResponse>(ctx, { queryKey: v2Key('insights', query), queryFn: () => getInsights(ctx, query) })
  const repos = useV2Query<ReposResponse>(ctx, { queryKey: v2Key('repos'), queryFn: () => getRepos(ctx), enabled: hasCapability(status, 'v2_repos') })
  return <div className="fc2-ins">
    <header key="h" className="fc2-ins-head">
      <h2 key="t" className="fc2-ins-title">{'Insights'}</h2>
      <p key="s" className="fc2-sub">{'How the factory performed over the chosen range.'}</p>
    </header>
    {hasCapability(status, 'v2_policy') ? <PolicyLink key="r" /> : null}
    <section key="s" className="fc2-ins-scope" aria-labelledby="fc2-ins-scope-h">
      <div key="head" className="fc2-ins-scope-head">
        <h3 key="h" id="fc2-ins-scope-h" className="fc2-ins-h">{`${scope.range === 'all' ? 'All time' : `Last ${rangeLabel(scope.range)}`} · ${scope.repo || 'All repositories'}`}</h3>
        <Seg key="r" label="Range" options={RANGE_OPTIONS} value={scope.range} onChange={v => apply({ ...scope, range: v as InsightRange })} />
        <RepoSelect key="p" value={scope.repo} repos={(repos.query.data?.repos ?? []).map(r => r.slug)} onChange={repo => apply({ ...scope, repo })} />
      </div>
      <ScreenState key="c" query={insights.query} paused={insights.paused} isEmpty={(d: InsightsResponse) => d.tiles.length === 0} empty="No factory activity in this range yet.">
        {(data: InsightsResponse) => <InsightsContent data={data} range={scope.range} />}
      </ScreenState>
    </section>
  </div>
}

/** Insights (`GET /v2/insights`): five served KPI tiles with per-period sparklines. */
export function InsightsView({ ctx }: { ctx: PluginContext }) {
  const { status } = useStatusQuery(ctx)
  return <CapabilityGate status={status} requires={['v2_insights']} surface="Insights">
    {() => <InsightsSurface ctx={ctx} status={status.data as StatusResponse} />}
  </CapabilityGate>
}
