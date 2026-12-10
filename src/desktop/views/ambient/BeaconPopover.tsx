import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { useStatusQuery, useV2Query } from '../../api/live'
import { inboxItemHref, pageHref } from '../../api/routes'
import { getInbox, getWorkstreams, v2Key } from '../../api/v2'
import { Badge } from '../../components/Badge'
import { CapabilityGate } from '../../components/Capability'
import { Glyph } from '../../components/Glyph'
import { ScreenState } from '../../components/ScreenState'
import { Spine } from '../../components/Spine'
import type { InboxItemV2, InboxResponse, TaxonomyResponse, WorkstreamListResponse } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'
import { kindLabel, stageLabels, useTaxonomy } from '../rail/railData'

/** At most this many running unit rows; the rest are counted. */
export const RUNNING_MAX = 8
export const POPOVER_REQUIRES = ['v2_inbox', 'v2_workstreams'] as const

const needPhrase = (n: number) => (n > 0 ? `${n} ${n === 1 ? 'needs' : 'need'} you` : 'Nothing needs you')

function ItemRow({ item, taxonomy, onNavigate }: { item: InboxItemV2; taxonomy: TaxonomyResponse | null; onNavigate: () => void }) {
  return <li>
    <NavLink className="fc2-nav-row fc2-pop-row" href={inboxItemHref(item)} onNavigate={onNavigate}>
      {item.needs_you ? <Badge key="b" tone="warn">{kindLabel(taxonomy, item.kind)}</Badge> : <span key="b" className="fc2-tone" data-tone="muted"><Glyph kind="ring" /></span>}
      <span key="t" className="fc2-pop-text">
        <span key="t" className="fc2-nav-title">{item.title}</span>
        {item.context ? <span key="c" className="fc2-pop-sub">{item.context}</span> : null}
      </span>
    </NavLink>
  </li>
}

const RUNNING_HREF = pageHref({ tab: 'workstreams', status: 'in_progress' })

/** "and N more" from the served total; a stale total below what is listed still points at the rest on `has_more`. */
function moreText(total: number | null, shown: number, hasMore: boolean): string | null {
  const more = total === null ? 0 : total - shown
  if (more > 0) return `and ${more} more in Workstreams`
  return hasMore ? 'More in Workstreams' : null
}

/** Up to 8 running units from page 1 of `/v2/workstreams`; the count is `/status.attention.running_count`
 *  (`total`, null while the store is unreadable), never the paginated page. */
function Running({ ctx, taxonomy, total, onNavigate }: { ctx: PluginContext; taxonomy: TaxonomyResponse | null; total: number | null; onNavigate: () => void }) {
  const { query, paused } = useV2Query<WorkstreamListResponse>(ctx, {
    queryKey: v2Key('workstreams', 'global', 'in_progress'),
    queryFn: () => getWorkstreams(ctx, { scope: 'global', status: 'in_progress' }),
  })
  return <ScreenState query={query} paused={paused}>
    {data => {
      const rows = data.workstreams.flatMap(ws => ws.units.filter(u => u.state === 'running').map(u => ({ ws, u })))
      if (rows.length === 0 && (total ?? 0) === 0 && !data.has_more) return null
      const shown = rows.slice(0, RUNNING_MAX)
      const more = moreText(total, shown.length, data.has_more || rows.length > shown.length)
      return [
        <h3 key="h" className="fc2-pop-h">{total === null ? 'Running' : `Running · ${total}`}</h3>,
        <ul key="l" className="fc2-pop-list">
          {shown.map(({ ws, u }) => <li key={`${ws.workstream}/${u.key}`}>
            <NavLink className="fc2-nav-row fc2-pop-row" href={pageHref({ tab: 'workstreams', ws: ws.workstream, unit: u.key })} onNavigate={onNavigate}>
              <Spine key="s" states={u.spine} labels={stageLabels(taxonomy)} />
              <span key="t" className="fc2-pop-text">
                <span key="t" className="fc2-nav-title">{u.title}</span>
                <span key="w" className="fc2-pop-sub">{ws.title}</span>
              </span>
            </NavLink>
          </li>)}
        </ul>,
        more === null ? null : <p key="more" className="fc2-pop-sub fc2-pop-more"><NavLink href={RUNNING_HREF} onNavigate={onNavigate}>{more}</NavLink></p>,
      ]
    }}
  </ScreenState>
}

function InboxRows({ inbox, taxonomy, onNavigate }: { inbox: InboxResponse; taxonomy: TaxonomyResponse | null; onNavigate: () => void }) {
  const need = inbox.items.filter(i => i.needs_you)
  const handled = inbox.items.filter(i => !i.needs_you)
  return [
    <div key="head" className="fc2-pop-head">
      <h2 key="t" className="fc2-pop-title">{needPhrase(inbox.summary.need_you_count)}</h2>
      <span key="s" className="fc2-pop-sub">{'All sessions, all repositories'}</span>
      <NavLink key="o" href={pageHref({ tab: 'inbox' })} onNavigate={onNavigate}>{'Open Inbox'}</NavLink>
    </div>,
    need.length > 0 ? <ul key="need" className="fc2-pop-list">{need.map(i => <ItemRow key={i.id} item={i} taxonomy={taxonomy} onNavigate={onNavigate} />)}</ul> : null,
    handled.length > 0 ? <h3 key="hh" className="fc2-pop-h">{'Being handled · nothing needed from you'}</h3> : null,
    handled.length > 0 ? <ul key="handled" className="fc2-pop-list">{handled.map(i => <ItemRow key={i.id} item={i} taxonomy={taxonomy} onNavigate={onNavigate} />)}</ul> : null,
  ]
}

function PopoverContent({ ctx, total, onNavigate }: { ctx: PluginContext; total: number | null; onNavigate: () => void }) {
  const taxonomy = useTaxonomy(ctx)
  const { query, paused } = useV2Query<InboxResponse>(ctx, { queryKey: v2Key('inbox', 'global'), queryFn: () => getInbox(ctx, { scope: 'global' }) })
  return [
    <ScreenState key="inbox" query={query} paused={paused}>{data => <InboxRows inbox={data} taxonomy={taxonomy} onNavigate={onNavigate} />}</ScreenState>,
    <Running key="run" ctx={ctx} taxonomy={taxonomy} total={total} onNavigate={onNavigate} />,
  ]
}

/**
 * The global Inbox popover the Beacon opens: need-you rows, "Being handled", and up to 8 running units. A row
 * navigates to its deep link and closes; Escape closes and hands focus back to the Beacon (`onClose`).
 */
export function BeaconPopover({ ctx, onClose, onNavigate, popRef }: { ctx: PluginContext; onClose: () => void; onNavigate: () => void; popRef: { current: HTMLDivElement | null } }) {
  const { status } = useStatusQuery(ctx)
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape') return
    e.preventDefault()
    e.stopPropagation()
    onClose()
  }
  return <div ref={popRef} className="fc2-root fc2-pop" id="fc2-beacon-pop" role="dialog" aria-label="Global inbox" tabIndex={-1} onKeyDown={onKeyDown}>
    <CapabilityGate status={status} requires={POPOVER_REQUIRES} surface="The global Inbox">
      {() => <PopoverContent ctx={ctx} total={status.data?.attention?.running_count ?? null} onNavigate={onNavigate} />}
    </CapabilityGate>
  </div>
}
