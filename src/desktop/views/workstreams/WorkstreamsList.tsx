import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent } from 'react'
import { useStatusQuery } from '../../api/live'
import { getWorkstreams, taxonomyLabel } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import { pageHref } from '../../api/routes'
import { plural } from '../../pure/formatters'
import type { TaxonomyResponse, WorkstreamListResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import { AuditLink, NavLink } from '../rail/NavLink'
import { WorkstreamMenu, noUnitsCopy } from '../rail/WorkstreamMenu'
import { listQuery, useOlderPages, useRepoOptions, useTaxonomy, useWorkstreamList } from './data'
import type { ListFilters } from './data'
import type { Go, WsRoute } from './route'
import { UnitRow, unitStageLabels } from './UnitRow'

const ALL = 'all'

const unitsLine = (w: Pick<WorkstreamSummaryV2, 'done_units' | 'planned_units'>): string =>
  w.planned_units === null ? `${plural(w.done_units, 'unit', 'units')} done` : `${w.done_units} of ${plural(w.planned_units, 'unit', 'units')} done`

/** The served gates (`needs`, at most three) as Inbox links, then "N more in Inbox ↗" up to `needs_you_count`. */
function NeedLines({ w, taxonomy }: { w: WorkstreamSummaryV2; taxonomy: TaxonomyResponse | undefined }) {
  const needs = w.needs as WorkstreamSummaryV2['needs'] | undefined
  if (!Array.isArray(needs)) return null // an older backend serves no `needs`
  const more = w.needs_you_count - needs.length
  if (needs.length === 0 && more <= 0) return null
  return <ul className="fc2-ws-needs" aria-label="Needs you">
    {needs.map(n => <li key={n.item_id} data-kind={n.kind}>
      <NavLink href={pageHref({ tab: 'inbox', item: n.item_id })}>
        <span key="k" className="fc2-chip">{taxonomyLabel(taxonomy, 'inbox_kinds', n.kind)}</span>
        <span key="t" className="fc2-ws-need-title">{n.title}</span>
      </NavLink>
    </li>)}
    {more > 0 ? <li key="more"><NavLink href={pageHref({ tab: 'inbox' })}>{`${more} more in Inbox`}</NavLink></li> : null}
  </ul>
}

/** One workstream: title, served status badge, menu, repo, done / planned, its gates, audit link and unit rows. */
function WorkstreamCard({ ctx, w, taxonomy, labels, go }: { ctx: PluginContext; w: WorkstreamSummaryV2; taxonomy: TaxonomyResponse | undefined; labels: readonly string[]; go: Go }) {
  return <article className="fc2-ws" data-ws={w.workstream} data-status={w.status}>
    <header key="h" className="fc2-ws-head">
      <h3 key="t" className="fc2-ws-title">
        <button type="button" className="fc2-link" data-action="open-ws" onClick={() => go({ ws: w.workstream, unit: null, stage: null })}>{w.title}</button>
      </h3>
      <Badge key="b" tone={w.tone}>{w.status_label}</Badge>
      <span key="m" className="fc2-ws-meta">{[w.repo ?? 'No repository', unitsLine(w)].join(' · ')}</span>
      <WorkstreamMenu key="menu" ctx={ctx} ws={w} inWorkstreams />
    </header>
    <NeedLines key="n" w={w} taxonomy={taxonomy} />
    <AuditLink key="a" count={w.audit_count} workstream={w.workstream} />
    {w.units.length > 0
      ? <ul key="u" className="fc2-units">{w.units.map(u => <UnitRow key={u.key} unit={u} labels={labels} onOpen={() => go({ ws: w.workstream, unit: u.key, stage: null })} />)}</ul>
      : <p key="u" className="fc2-help fc2-ws-pad">{noUnitsCopy(w.framing)}</p>}
  </article>
}

/** Page 1 plus loaded pages, deduped by workstream, while the next-cursor chain from page 1 still holds. */
function useLoadMore(ctx: PluginContext, f: ListFilters, first: WorkstreamListResponse | undefined) {
  const more = useOlderPages(JSON.stringify([f.status, f.repo]), first, before => getWorkstreams(ctx, listQuery(f, { before })))
  const seen = new Set<string>()
  const rows: WorkstreamSummaryV2[] = []
  for (const w of more.pages.flatMap(p => p.workstreams)) {
    if (seen.has(w.workstream)) continue
    seen.add(w.workstream)
    rows.push(w)
  }
  return { ...more, rows }
}

function StatusSeg({ taxonomy, counts, value, onChange }: { taxonomy: TaxonomyResponse | undefined; counts: WorkstreamListResponse | undefined; value: string | null; onChange: (v: string | null) => void }) {
  const codes = statusCodes(taxonomy, counts)
  const options = [
    { value: ALL, label: 'All', count: counts?.total_count ?? null },
    ...codes.map(code => ({ value: code, label: taxonomyLabel(taxonomy, 'workstream_statuses', code), count: counts?.counts[code] ?? null })),
  ]
  return <Seg label="Status" options={options} value={value ?? ALL} onChange={v => onChange(v === ALL ? null : v)} />
}

/** The five served status codes: taxonomy order, else the response's `counts` keys. */
const statusCodes = (taxonomy: TaxonomyResponse | undefined, counts: WorkstreamListResponse | undefined): string[] =>
  taxonomy?.workstream_statuses.map(e => e.code) ?? Object.keys(counts?.counts ?? {})

function RepoSelect({ ctx, value, onChange }: { ctx: PluginContext; value: string | null; onChange: (v: string | null) => void }) {
  const repos = useRepoOptions(ctx)
  if (repos.length === 0) return null
  return <label className="fc2-field fc2-field--inline">
    <span key="l" className="fc2-label">{'Repository'}</span>
    <select key="s" className="fc2-in" data-filter="repo" value={value ?? ''} onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(e.target.value === '' ? null : String(e.target.value))}>
      <option key="" value="">{'All repositories'}</option>
      {repos.map(r => <option key={r.slug} value={r.slug}>{r.repo ?? r.slug}</option>)}
    </select>
  </label>
}

function NoMatch({ filtered, go }: { filtered: boolean; go: Go }) {
  return <div className="fc2-calm" data-empty="workstreams">
    <h3 key="h" className="fc2-calm-title">{filtered ? 'No workstreams match' : 'No workstreams yet'}</h3>
    {filtered
      ? <button key="b" type="button" className="fc2-link" data-action="clear-filters" onClick={() => go({ status: null, repo: null })}>{'Clear filters'}</button>
      : <p key="p" className="fc2-help">{'Start one from a chat; it appears here at once.'}</p>}
  </div>
}

function ListBody({ ctx, route, go }: { ctx: PluginContext; route: WsRoute; go: Go }) {
  const taxonomy = useTaxonomy(ctx)
  const known = taxonomy?.workstream_statuses.map(e => e.code)
  const f: ListFilters = { status: known === undefined || known.includes(route.status ?? '') ? route.status : null, repo: route.repo }
  const { page, counts } = useWorkstreamList(ctx, f)
  const more = useLoadMore(ctx, f, page.query.data)
  const labels = unitStageLabels(taxonomy)
  return <>
    <div key="f" className="fc2-filters">
      <StatusSeg key="seg" taxonomy={taxonomy} counts={counts} value={f.status} onChange={status => go({ status })} />
      <RepoSelect key="repo" ctx={ctx} value={f.repo} onChange={repo => go({ repo })} />
      {page.query.data ? <span key="n" className="fc2-help fc2-spacer">{plural(page.query.data.total_count, 'workstream', 'workstreams')}</span> : null}
    </div>
    <ScreenState key="list" query={page.query} paused={page.paused} isEmpty={d => d.workstreams.length === 0} empty={<NoMatch filtered={f.status !== null || f.repo !== null} go={go} />}>
      {() => <div className="fc2-ws-list">
        {more.rows.map(w => <WorkstreamCard key={w.workstream} ctx={ctx} w={w} taxonomy={taxonomy} labels={labels} go={go} />)}
        {more.canLoad ? <button key="more" type="button" className="fc2-btn fc2-more" data-action="load-more" disabled={more.busy} aria-busy={more.busy ? 'true' : 'false'} onClick={() => { void more.load() }}>{'Load more'}</button> : null}
        {more.error ? <p key="err" className="fc2-err" role="alert">{more.error}</p> : null}
      </div>}
    </ScreenState>
  </>
}

/** Every live workstream in every session and repository (`GET /v2/workstreams?scope=global`). No text search. */
export function WorkstreamsList({ ctx, route, go }: { ctx: PluginContext; route: WsRoute; go: Go }) {
  const { status } = useStatusQuery(ctx)
  return <div className="fc2-workstreams">
    <header key="h" className="fc2-view-head">
      <h2 key="t" className="fc2-view-title">{'Workstreams'}</h2>
      <p key="s" className="fc2-sub">{'Every workstream in every session and repository. The rail shows only the focused session.'}</p>
    </header>
    <CapabilityGate key="g" status={status} requires={['v2_workstreams']} surface="Workstreams">
      {() => <ListBody ctx={ctx} route={route} go={go} />}
    </CapabilityGate>
  </div>
}
