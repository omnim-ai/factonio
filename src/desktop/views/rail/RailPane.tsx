import type { PluginContext } from '@hermes/plugin-sdk'
import { focusedSessionAtom, usePersistedChoice } from '../../api/host'
import { useStatusQuery, useV2Query } from '../../api/live'
import { pageHref } from '../../api/routes'
import { host, useEffect, useRef, useState, useValue } from '../../api/runtime'
import { getWorkstreams, v2Key } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, InboxResponse, StatusResponse, TaxonomyResponse, UnitSummaryV2, WorkstreamListResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import { NavLink } from './NavLink'
import { RailDetail } from './RailDetail'
import type { DetailTarget } from './RailDetail'
import { RailWorkstream, unitId } from './RailWorkstream'
import { ACTIVE_STATUSES, kindLabel, unitNeed, useSessionInbox, useSessionWorkstreams, useTaxonomy } from './railData'

/** From this pane width the rail is master–detail: a unit row selects, the detail pane shows its stages. */
export const WIDE_MIN_PX = 560
export const RAIL_REQUIRES = ['v2_workstreams', 'v2_inbox'] as const
const FILTERS = ['active', 'all'] as const
const EMPTY: Readonly<Record<string, string>> = {
  active: 'Nothing is moving in this session. Describe a goal in chat to start a workstream.',
  all: 'This session has no workstreams yet. Describe a goal in chat to start one.',
}

/** The pane's content width (0 until measured), from a ResizeObserver on the rail root. */
function usePaneWidth() {
  const el = useRef<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(0)
  // Re-observed after every render: a host that rebuilds DOM nodes hands over a new element each time.
  useEffect(() => {
    const node = el.current
    const RO = globalThis.ResizeObserver
    if (node === null || typeof RO !== 'function') return undefined
    const ro = new RO(entries => {
      const w = entries[0]?.contentRect.width
      if (typeof w === 'number' && Number.isFinite(w)) setWidth(Math.round(w))
    })
    ro.observe(node)
    return () => ro.disconnect()
  })
  return { ref: el, width }
}

function NeedsYou({ items, outside, taxonomy }: { items: readonly InboxItemV2[]; outside: number; taxonomy: TaxonomyResponse | null }) {
  const more = outside > 0 ? <NavLink key="more" className="fc2-nav-link fc2-needs-more" href={pageHref({ tab: 'inbox' })}>{`${outside} more outside this session`}</NavLink> : null
  if (items.length === 0) return <p className="fc2-rail-calm">{'Nothing needs you in this session. '}{more}</p>
  return <section className="fc2-needs" aria-labelledby="fc2-needs-h">
    <h3 key="h" id="fc2-needs-h" className="fc2-needs-h">{'Needs you'}</h3>
    <ul key="l" className="fc2-needs-list">
      {items.map(i => <li key={i.id}>
        <NavLink className="fc2-nav-row" href={pageHref({ tab: 'inbox', item: i.id })}>
          <Badge key="b" tone="warn">{kindLabel(taxonomy, i.kind)}</Badge>
          <span key="t" className="fc2-nav-title">{i.title}</span>
        </NavLink>
      </li>)}
    </ul>
    {more}
  </section>
}

/** The default selection: the chosen unit, else the first that needs you, else the first running, else the first. */
function pickTarget(list: readonly WorkstreamSummaryV2[], items: readonly InboxItemV2[], chosen: string | null): DetailTarget | null {
  const rows = list.flatMap(ws => ws.units.map(u => ({ ws, u })))
  const pick = rows.find(r => unitId(r.ws, r.u) === chosen)
    ?? rows.find(r => unitNeed(items, r.ws.workstream, r.u.key) !== undefined)
    ?? rows.find(r => r.u.state === 'running')
    ?? rows[0]
  return pick === undefined ? null : { workstream: pick.ws.workstream, unitKey: pick.u.key }
}

interface ListProps {
  ctx: PluginContext
  data: WorkstreamListResponse
  inbox: InboxResponse
  status: StatusResponse | undefined
  taxonomy: TaxonomyResponse | null
  filter: string
  wide: boolean
}

/** Need-you items of the whole store minus this session's (both served counts; never below zero). */
function outsideCount(status: StatusResponse | undefined, inbox: InboxResponse): number {
  const global = status?.attention?.need_you_count
  return typeof global === 'number' ? Math.max(0, global - inbox.summary.need_you_count) : 0
}

function SessionList({ ctx, data, inbox, status, taxonomy, filter, wide }: ListProps) {
  const [chosen, setChosen] = useState<string | null>(null)
  const list = data.workstreams.filter(ws => filter === 'all' || ACTIVE_STATUSES.has(ws.status))
  const target = wide ? pickTarget(list, inbox.items, chosen) : null
  const onOpen = (ws: WorkstreamSummaryV2, unit: UnitSummaryV2) => {
    if (wide) setChosen(unitId(ws, unit))
    else host.navigate(pageHref({ tab: 'workstreams', ws: ws.workstream, unit: unit.key }))
  }
  const selection = { selectedKey: target === null ? null : `${target.workstream}\u0000${target.unitKey}`, onOpen }
  return <div className="fc2-rail-body">
    <div key="list" className="fc2-rail-list">
      <NeedsYou key="needs" items={inbox.items.filter(i => i.needs_you)} outside={outsideCount(status, inbox)} taxonomy={taxonomy} />
      {list.length === 0 ? <p key="none" className="fc2-rail-calm">{EMPTY[filter] ?? EMPTY['all']}</p> : null}
      {list.map(ws => <RailWorkstream key={ws.workstream} ctx={ctx} ws={ws} items={inbox.items} taxonomy={taxonomy} selection={selection} />)}
      {data.has_more ? <NavLink key="more" className="fc2-nav-link fc2-rail-more" href={pageHref({ tab: 'workstreams' })}>{'More in Workstreams'}</NavLink> : null}
    </div>
    {wide ? <RailDetail key="detail" ctx={ctx} target={target} need={target === null ? undefined : unitNeed(inbox.items, target.workstream, target.unitKey)} taxonomy={taxonomy} /> : null}
  </div>
}

const activeCount = (counts: Readonly<Record<string, number>>) => [...ACTIVE_STATUSES].reduce((n, s) => n + (counts[s] ?? 0), 0)

function SessionRail({ ctx, session, wide }: { ctx: PluginContext; session: string; wide: boolean }) {
  const { status } = useStatusQuery(ctx)
  const ws = useSessionWorkstreams(ctx, session)
  const inbox = useSessionInbox(ctx, session)
  const taxonomy = useTaxonomy(ctx)
  const [filter, setFilter] = usePersistedChoice(ctx, 'rail.filter', FILTERS, 'active')
  const loaded = ws.query.data
  const options = [
    { value: 'active', label: 'Active', count: loaded === undefined ? null : activeCount(loaded.counts) },
    { value: 'all', label: 'All', count: loaded?.total_count ?? null },
  ]
  return [
    <header key="head" className="fc2-rail-head">
      <div key="t" className="fc2-rail-title">
        <h2 key="h" className="fc2-rail-h">{'Factonio'}</h2>
        <span key="s" className="fc2-rail-session" title={session}>{`· ${session}`}</span>
        <NavLink key="a" className="fc2-nav-link fc2-rail-all" href={pageHref({ tab: 'workstreams' })}>{'All workstreams'}</NavLink>
      </div>
      <Seg key="seg" label="Workstreams in this session" options={options} value={filter} onChange={setFilter} />
    </header>,
    <ScreenState key="ws" query={ws.query} paused={ws.paused || inbox.paused}>
      {data => <ScreenState query={inbox.query}>
        {box => <SessionList ctx={ctx} data={data} inbox={box} status={status.data} taxonomy={taxonomy} filter={filter} wide={wide} />}
      </ScreenState>}
    </ScreenState>,
  ]
}

/** No focused session: the other sessions' need-you workstreams, and the way to every workstream. */
function NoSessionRail({ ctx }: { ctx: PluginContext }) {
  const { query, paused } = useV2Query<WorkstreamListResponse>(ctx, {
    queryKey: v2Key('workstreams', 'global', 'needs_you'),
    queryFn: () => getWorkstreams(ctx, { scope: 'global', status: 'needs_you' }),
  })
  return <div className="fc2-rail-empty">
    <div key="h">
      <h2 key="t" className="fc2-rail-h">{'No session focused'}</h2>
      <p key="s" className="fc2-help">{'The rail follows the chat session you are in. Nothing is hidden: the Inbox and Workstreams cover every session.'}</p>
    </div>
    <ScreenState key="list" query={query} paused={paused}>
      {data => data.workstreams.length === 0 ? <p className="fc2-rail-calm">{'Nothing needs you in any session.'}</p> : [
        <NavLink key="l" href={pageHref({ tab: 'inbox' })}>{`${plural(data.total_count, 'workstream in another session needs', 'workstreams in other sessions need')} you`}</NavLink>,
        <ul key="u" className="fc2-needs-list">
          {data.workstreams.map(w => <li key={w.workstream}>
            <NavLink className="fc2-nav-row" href={pageHref({ tab: 'workstreams', ws: w.workstream })}>
              <span key="t" className="fc2-nav-title">{w.title}</span>
              <Badge key="b" tone="warn">{w.status_label}</Badge>
            </NavLink>
          </li>)}
        </ul>,
      ]}
    </ScreenState>
    <div key="all"><NavLink className="fc2-btn" href={pageHref({ tab: 'workstreams' })}>{'Browse all workstreams'}</NavLink></div>
  </div>
}

/** The right-rail pane: a watcher of the focused session's workstreams, never deeper than workstream → unit row. */
export function RailPane({ ctx }: { ctx: PluginContext }) {
  const session = useValue(focusedSessionAtom())
  const { status } = useStatusQuery(ctx)
  const pane = usePaneWidth()
  const wide = pane.width >= WIDE_MIN_PX
  const focused = typeof session === 'string' && session.trim() !== '' ? session : null
  return <div ref={pane.ref} className="fc2-root fc2-rail" data-wide={wide ? 'true' : 'false'}>
    <CapabilityGate status={status} requires={RAIL_REQUIRES} surface="The Factonio rail">
      {() => (focused === null ? <NoSessionRail ctx={ctx} /> : <SessionRail ctx={ctx} session={focused} wide={wide} />)}
    </CapabilityGate>
  </div>
}
