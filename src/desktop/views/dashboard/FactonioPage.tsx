import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { routeQueryParam } from '../../api/host'
import { MODELS_QUERY_KEY, REPOS_QUERY_KEY } from '../../api/queries'
import { host, useEffect, useMemo, useQuery, useRef, useState } from '../../api/runtime'
import { GovRow } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { AUDIT_KIND_LABEL, PAGE_TABS, PAGE_TAB_LABELS, PLUGIN_SETTINGS_ROUTE } from '../../pure/constants'
import { plural, resolvePageTab } from '../../pure/formatters'
import { summarizeTrailAudit } from '../../pure/trail'
import type { ModelsStatusPayload, ReposPayload, TrailAuditPayload } from '../../types/domain'
import { OverviewTab } from './OverviewTab'
import { ReposSection } from './ReposSection'
import { TrailSection } from './TrailSection'

type TrailAuditSummary = ReturnType<typeof summarizeTrailAudit>

// Above-the-fold amber rows for confirmed audit findings and cross-model routing warnings.
// `hideAudit` drops the audit row where the unscoped Decisions audit banner already shows the same
// global findings; a `?workstream=`-scoped Decisions view keeps it as the way into the global audit.
function GovernanceAlertBar({ audit, warning, hideAudit, onInspect }: { audit: TrailAuditSummary; warning: string | null | undefined; hideAudit: boolean; onInspect: () => void }) {
  const findings = !hideAudit && audit?.available && !audit.clean ? audit.findings.length : 0
  if (!findings && !warning) return null
  return <div className="fc-gov" aria-label="Governance alerts" role="region">
    {findings
        ? <GovRow key="audit" kind="audit" title={plural(findings, 'audit finding', 'audit findings')} chips={audit.counts.map(([k, n]) => <span key={k} className="fc-gov-chip" data-kind={k} data-tone={k === 'gate_loosening' ? 'bad' : 'warn'}>{`${AUDIT_KIND_LABEL[k]} ${n}`}</span>)} action={<button type="button" className="fc-btn fc-btn--s" data-action="inspect-audit" onClick={onInspect}>
              {'Inspect in Decisions'}
              <Icon key="i" name="chev" size={10} />
            </button>} />
        : null}
    {warning
        ? <GovRow key="model" kind="model" title="Same vendor" message={String(warning)} action={<button type="button" className="fc-btn fc-btn--s" data-action="open-settings" onClick={() => host.navigate(PLUGIN_SETTINGS_ROUTE)}>
              {'Factonio settings'}
              <Icon key="i" name="ext" size={10} />
            </button>} />
        : null}
  </div>
}

// ARIA tabs with roving tabindex; selection follows focus (ArrowLeft/Right wrap, Home/End jump).
function PageTabs({ tab, onSelect, findings }: { tab: string; onSelect: (tab: string) => void; findings: number }) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({})
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = PAGE_TABS.indexOf(tab)
    const next = ({ ArrowLeft: PAGE_TABS[(i + PAGE_TABS.length - 1) % PAGE_TABS.length], ArrowRight: PAGE_TABS[(i + 1) % PAGE_TABS.length], Home: PAGE_TABS[0], End: PAGE_TABS[PAGE_TABS.length - 1] } as Record<string, string | undefined>)[e?.key]
    if (!next) return
    e.preventDefault?.()
    onSelect(next)
    try { refs.current[next]?.focus?.() } catch { /* focus is best-effort */ }
  }
  return <div className="fc-tabs" role="tablist" aria-label="Factonio sections" onKeyDown={onKeyDown}>
    {PAGE_TABS.map(t => <button key={t} type="button" role="tab" id={`fc-tab-${t}`} ref={(el: HTMLButtonElement | null) => { refs.current[t] = el }} data-tab={t} aria-selected={tab === t ? 'true' : 'false'} aria-controls={`fc-panel-${t}`} tabIndex={tab === t ? 0 : -1} className="fc-tab" onClick={() => onSelect(t)}>
      {PAGE_TAB_LABELS[t]}
      {t === 'decisions' && findings > 0 ? <span key="n" className="fc-tab-n" aria-label={`${plural(findings, 'audit finding', 'audit findings')}`}>
          {String(findings)}
        </span> : null}
    </button>)}
  </div>
}

export function FactonioPage({ ctx }: { ctx: PluginContext }) {
  const tabParam = routeQueryParam('tab')
  const workstreamParam = routeQueryParam('workstream', 'tenant')
  const [tab, setTab] = useState(() => resolvePageTab(tabParam, workstreamParam))
  const [range, setRange] = useState('30d')
  const [openAuditTick, setOpenAuditTick] = useState(0)
  // Global audit inspection overrides the route `?workstream=` scope it was clicked under; any route
  // change re-applies route scoping and retires the inspection trigger, so a later Decisions
  // remount never replays it.
  const [inspectedRoute, setInspectedRoute] = useState<typeof workstreamParam | undefined>(undefined)
  const routeWorkstream = inspectedRoute === workstreamParam ? null : workstreamParam
  useEffect(() => {
    setTab(resolvePageTab(tabParam, workstreamParam))
    setInspectedRoute(undefined)
    setOpenAuditTick(0)
  }, [tabParam, workstreamParam])
  const reposQ = useQuery({
    queryKey: REPOS_QUERY_KEY,
    queryFn: () => ctx.rest<ReposPayload>('/repos'),
    refetchInterval: 30000
  })
  const modelsQ = useQuery({
    queryKey: MODELS_QUERY_KEY,
    queryFn: () => ctx.rest<ModelsStatusPayload>('/models'),
    refetchInterval: 30000
  })
  // Same key as the unscoped Decisions audit query, so both share one cached request; no timer.
  const auditQ = useQuery({
    queryKey: ['factonio', 'trail', 'audit', 'all'],
    queryFn: () => ctx.rest<TrailAuditPayload>('/trail/audit'),
    staleTime: 30000,
    retry: false
  })
  const auditData = auditQ?.data
  const auditErr = !!auditQ?.isError
  const audit = useMemo(() => summarizeTrailAudit(auditData, auditErr), [auditData, auditErr])
  const findings = audit.available && !audit.clean ? audit.findings.length : 0

  let panel
  if (tab === 'decisions') panel = <TrailSection ctx={ctx} reposQ={reposQ} openAuditTick={openAuditTick} routeWorkstream={routeWorkstream} />
  else if (tab === 'repositories') panel = <ReposSection ctx={ctx} reposQ={reposQ} />
  else panel = <OverviewTab ctx={ctx} range={range} setRange={setRange} modelsQ={modelsQ} />

  return <div className="fc-page">
    <div className="fc-wrap">
      <header key="head" className="fc-head">
        <div key="t" className="fc-head-t">
          <h1 className="fc-title">{'Factonio'}</h1>
          <p className="fc-sub">{'Workstream quality, decisions and repository policy'}</p>
        </div>
        <PageTabs key="tabs" tab={tab} onSelect={setTab} findings={findings} />
      </header>
      <GovernanceAlertBar key="gov" audit={audit} warning={modelsQ.data?.cross_model_warning} hideAudit={tab === 'decisions' && !routeWorkstream} onInspect={() => {
            setInspectedRoute(workstreamParam)
            setTab('decisions')
            setOpenAuditTick(n => n + 1)
          }} />
      <section key={`panel-${tab}`} className="fc-tabpanel" role="tabpanel" id={`fc-panel-${tab}`} aria-labelledby={`fc-tab-${tab}`} data-tab={tab}>
        {panel}
      </section>
    </div>
  </div>
}
