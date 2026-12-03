import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { MODELS_QUERY_KEY, retryQuery } from '../../api/queries'
import { host, useQuery, useQueryClient } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { refreshAlert } from '../../components/RefreshAlert'
import { PHASE_DURATION_ROWS, PLUGIN_SETTINGS_ROUTE, RANGES, RANGE_LABEL } from '../../pure/constants'
import { DEFAULT_AUX_MODEL_ROUTE, fmtDur, fmtPct, phaseDisplayLabel, plural } from '../../pure/formatters'
import { panelReadiness } from '../../pure/panels'
import { describeSaveError } from '../../pure/repos'
import type { Dict, KpiCheckStats, KpiMetrics, ModelsStatusPayload } from '../../types/domain'
import { MetricsTrendSection } from './MetricsTrendSection'

// ---------------------------------------------------------------------------
// Verification Panels KPI, verify_panel / rigor status, and the /metrics/history trend strip.
// ---------------------------------------------------------------------------

const VP_PARTS: readonly (readonly [string, string, string])[] = [['ok', 'pass', 'pass'], ['bad', 'reject', 'reject'], ['warn', 'inconclusive', 'inconcl.'], ['pending', 'pending', 'pending']]

// `verification_panels` counter reader: finite numbers only, 0 otherwise (malformed sections read as empty).
function panelCounter(m: KpiMetrics) {
  const raw = m.verification_panels
  const vp: Dict<unknown> = raw && typeof raw === 'object' ? (raw as Dict<unknown>) : {}
  return (k: string) => {
    const v = vp[k]
    return typeof v === 'number' && Number.isFinite(v) ? v : 0
  }
}

function VerificationPanelsKpi({ m }: { m: KpiMetrics | undefined }) {
  const head = <div className="fc-k">{'Verification Panels'}</div>
  if (!m) {
    return <div className="fc-card fc-kpi-vp">
      {head}
      <div className="fc-v">{'—'}</div>
      <div className="fc-hint">{'Loading'}</div>
    </div>
  }
  const n = panelCounter(m)
  const total = n('total')
  if (!total) {
    return <div className="fc-card fc-kpi-vp" data-state="empty">
      {head}
      <div className="fc-v">{'0'}</div>
      <div className="fc-hint">{'No panels yet · repositories with high rigor run one'}</div>
    </div>
  }
  const dis = n('disagreements')
  return <div className="fc-card fc-kpi-vp" data-flag={dis ? 'disagree' : undefined} data-state="populated">
    {head}
    <div className="fc-kpi-row">
      <div className="fc-v">{String(total)}<span className="fc-kpi-unit">{total === 1 ? 'panel' : 'panels'}</span></div>
      {dis
            ? <span className="fc-kpi-flag">
              <Icon name="split" size={11} />
              {plural(dis, 'panel disagreement', 'panel disagreements')}
            </span>
            : null}
    </div>
    <div className="fc-kpi-bar" role="img" aria-label={`${n('pass')} pass, ${n('reject')} reject, ${n('inconclusive')} inconclusive, ${n('pending')} pending`}>
      {VP_PARTS.filter(([, k]) => n(k) > 0).map(([tone, k]) => <span key={k} data-tone={tone} style={{ flex: n(k) }} />)}
    </div>
    <div className="fc-kpi-break">
      {VP_PARTS.map(([tone, k, label]) => <span key={k} data-tone={tone === 'pending' ? undefined : tone}><b>{String(n(k))}</b>{` ${label}`}</span>)}
    </div>
  </div>
}

function KpiCard({ label, value, hint }: { label: string; value: ReactNode; hint: string }) {
  return <div className="fc-card">
    <div key="k" className="fc-k">{label}</div>
    <div key="v" className="fc-v">{value}</div>
    <div key="h" className="fc-hint">{hint}</div>
  </div>
}

// One KPI tile's `{ value, hint }`; hints read `Loading` / `—` until /metrics answers.
function workstreamsKpi(m: KpiMetrics | undefined) {
  return { value: m?.totals?.workstreams ?? '—', hint: m ? `${m.totals.done} done · ${m.totals.running} running · ${m.totals.blocked} blocked` : 'Loading' }
}

// One check kind's tile; a payload missing the section (older or mixed-era backend) reads `—`, never throws.
function checkKpi(m: KpiMetrics | undefined, s: KpiCheckStats | undefined) {
  return { value: fmtPct(s?.pass_rate), hint: m && s ? `${s.pass} pass · ${s.reject} reject` : '—' }
}

function escapeKpi(m: KpiMetrics | undefined) {
  return { value: fmtPct(m?.escapes?.escape_rate), hint: m ? `${plural(m.escapes.count, 'escape', 'escapes')} / ${m.escapes.verified_total} verified` : '—' }
}

// Wire `rework` counters, shown in Retry language (GLOSSARY.md).
function retriesKpi(m: KpiMetrics | undefined) {
  return { value: m?.rework?.avg_runs_per_build_card ?? '—', hint: m?.rework ? `avg Build runs · ${m.rework.cards_with_rework} retried` : '—' }
}

function KpiGrid({ m }: { m: KpiMetrics | undefined }) {
  const ws = workstreamsKpi(m)
  const diff = checkKpi(m, m?.verification?.code)
  const bb = checkKpi(m, m?.verification?.behavior)
  const esc = escapeKpi(m)
  const rw = retriesKpi(m)
  return <div className="fc-grid fc-grid--6">
    <KpiCard key="ws" label="Workstreams" value={ws.value} hint={ws.hint} />
    <KpiCard key="diff" label="Code Check Pass" value={diff.value} hint={diff.hint} />
    <KpiCard key="bb" label="Behavior Check Pass" value={bb.value} hint={bb.hint} />
    <KpiCard key="esc" label="Escape Rate" value={esc.value} hint={esc.hint} />
    <KpiCard key="rw" label="Retries" value={rw.value} hint={rw.hint} />
    <VerificationPanelsKpi key="vp" m={m} />
  </div>
}

function PhaseDurations({ m }: { m: KpiMetrics | undefined }) {
  const num = (children: ReactNode) => ({ className: 'fc-num', children })
  return <div className="fc-sec fc-dur-sec">
    <div key="h" className="fc-dur-head"><h2>{'Phase Durations'}</h2><span className="fc-sec-meta">{'median & P90 per card'}</span></div>
    <div key="t" className="fc-tbox">
      <table className="fc-table fc-durations">
        <thead>
          <tr>
            <th key="p">{'Phase'}</th>
            <th key="c" {...num('Cards')} />
            <th key="d" {...num('Done')} />
            <th key="m" {...num('Median')} />
            <th key="p90" {...num('P90')} />
          </tr>
        </thead>
        <tbody>
          {PHASE_DURATION_ROWS.map(phase => {
                const row = m?.phases?.[phase] || {}
                return <tr key={phase}>
                  <td key="p"><span className="fc-ph">{phaseDisplayLabel(phase)}</span></td>
                  <td key="c" {...num(row.count ?? 0)} />
                  <td key="d" {...num(row.done ?? 0)} />
                  <td key="m" {...num(fmtDur(row.median_seconds))} />
                  <td key="p90" {...num(fmtDur(row.p90_seconds))} />
                </tr>
              })}
        </tbody>
      </table>
    </div>
  </div>
}

function routeLink(route: string, label: string, action: string) {
  return <button key={action} type="button" className="fc-btn fc-btn--s fc-btn--ghost" data-action={action} onClick={() => host.navigate(route)}>
    {label}
    <Icon key="i" name="ext" size={10} />
  </button>
}

function routingErrorBody(onRetry: () => void) {
  return [
    <span key="p" className="fc-pillx" data-tone="muted">{'Unavailable'}</span>,
    <span key="t" className="fc-route-k">{'Couldn’t read /models.'}</span>,
    <button key="r" type="button" className="fc-btn fc-btn--s" data-action="retry-models" onClick={onRetry}>
      {'Retry'}
    </button>
  ]
}

function routingReadyBody(data: ModelsStatusPayload) {
  const ready = panelReadiness(data)
  const rigor = data.default_rigor ? String(data.default_rigor) : null
  return {
    state: ready?.state || 'unknown',
    body: [
      <span key="rk" className="fc-route-k">{'Rigor'}</span>,
      <b key="rv" className="fc-mono" data-field="rigor">{rigor || 'invalid'}</b>,
      <span key="sep" className="fc-route-sep" aria-hidden="true" />,
      <span key="vk" className="fc-route-k">{'Verification Panel'}</span>,
      <span key="vp" className="fc-pillx" data-tone={ready?.tone || 'muted'} data-field="readiness">
        {ready?.text || 'Unknown'}
      </span>
    ]
  }
}

// One-line model routing + verification panel status on Overview (the full table lives in Settings).
function ModelRoutingStatusChip({ modelsQ }: { modelsQ: UseQueryResult<ModelsStatusPayload> }) {
  const queryClient = useQueryClient()
  const data = modelsQ?.data
  const links = <span key="acts" className="fc-route-acts">
    {routeLink(PLUGIN_SETTINGS_ROUTE, 'Factonio settings', 'open-settings')}
    {routeLink(DEFAULT_AUX_MODEL_ROUTE, 'Auxiliary models', 'open-aux-models')}
  </span>
  let state: string
  let body: ReactNode[]
  if (data == null && modelsQ?.isError) {
    state = 'error'
    body = routingErrorBody(() => retryQuery(modelsQ, queryClient, MODELS_QUERY_KEY))
  } else if (data == null) {
    state = 'loading'
    body = [<span key="s" className="fc-spin" aria-hidden="true" />, <span key="t" className="fc-route-k">{'Checking model routing…'}</span>]
  } else {
    ({ state, body } = routingReadyBody(data))
  }
  return <div className="fc-route" role="group" aria-label="Model routing" aria-busy={state === 'loading' ? 'true' : undefined} data-state={state}>
    {[<span key="k" className="fc-route-k fc-route-title">{'Model routing'}</span>, <span key="tsep" className="fc-route-sep" aria-hidden="true" />, ...body, links]}
  </div>
}

export function OverviewTab({ ctx, range, setRange, modelsQ }: { ctx: PluginContext; range: string; setRange: (range: string) => void; modelsQ: UseQueryResult<ModelsStatusPayload> }) {
  const metricsQ = useQuery({
    queryKey: ['factonio', 'metrics', range],
    queryFn: () => ctx.rest<KpiMetrics>(`/metrics?range=${encodeURIComponent(range)}`),
    refetchInterval: 30000
  })
  const queryClient = useQueryClient()
  const m = metricsQ.data
  // On an initial failure the KPI tiles and durations are omitted rather than stuck on `Loading` / `—`.
  const failedEmpty = !!metricsQ.isError && m == null
  return [
    <div key="head" className="fc-tabhead">
      <h2 key="h" id="fc-range-h">{RANGE_LABEL[range] || range}</h2>
      <span key="r" className="fc-seg fc-ranges" role="group" aria-label="Time range for KPIs, trends and phase durations">
        {RANGES.map(r => <button key={r} type="button" data-range={r} aria-pressed={range === r ? 'true' : 'false'} onClick={() => setRange(r)}>
            {r}
          </button>)}
      </span>
    </div>,
    <ModelRoutingStatusChip key="route" modelsQ={modelsQ} />,
    metricsQ.isError
      ? refreshAlert({ what: 'KPIs', endpoint: 'metrics', action: 'retry-metrics', alert: 'metrics', status: describeSaveError(metricsQ.error).status, hasData: m != null, dataUpdatedAt: metricsQ.dataUpdatedAt, onRetry: () => retryQuery(metricsQ, queryClient, ['factonio', 'metrics', range]) })
      : null,
    failedEmpty ? null : <KpiGrid key="kpi" m={m} />,
    <MetricsTrendSection key="trend" ctx={ctx} range={range} />,
    failedEmpty ? null : <PhaseDurations key="dur" m={m} />
  ]
}
