import type { PluginContext } from '@hermes/plugin-sdk'
import { navigatePage, useRoute } from '../../api/routes'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, InboxResponse, TaxonomyResponse } from '../../types/api.generated'
import { AuditLink } from '../rail/NavLink'
import { useTaxonomy } from '../workstreams/data'
import { useGlobalInbox } from './data'
import { InboxItem } from './InboxItem'

function NothingNeedsYou({ running }: { running: number }) {
  return <div className="fc2-calm" data-empty="inbox">
    <h3 key="h" className="fc2-calm-title">{'Nothing needs you'}</h3>
    <p key="p" className="fc2-help">
      {`${running > 0 ? `${plural(running, 'unit is', 'units are')} moving without you.` : 'The factory is idle.'} New gates appear here and on the Beacon.`}
    </p>
    <button key="b" type="button" className="fc2-link" data-action="watch-workstreams" onClick={() => navigatePage({ tab: 'workstreams' })}>{'Watch workstreams'}</button>
  </div>
}

interface ListProps { ctx: PluginContext; items: readonly InboxItemV2[]; openId: string | null; toggle: (id: string) => void; taxonomy: TaxonomyResponse | undefined }

function ItemList({ ctx, items, openId, toggle, taxonomy }: ListProps) {
  return <ul className="fc2-items">
    {items.map(item => <InboxItem key={item.id} ctx={ctx} item={item} open={openId === item.id} onToggle={() => toggle(item.id)} taxonomy={taxonomy} />)}
  </ul>
}

/** "Needs you · N" (or the calm card), then "Being handled · N (nothing needed from you)", in served order. */
function InboxSections({ data, ...rest }: Omit<ListProps, 'items'> & { data: InboxResponse }) {
  const need = data.items.filter(i => i.needs_you)
  const handled = data.items.filter(i => !i.needs_you)
  return <>
    {need.length > 0
      ? <section key="need" className="fc2-sec" aria-labelledby="fc2-in-need" data-section="needs-you">
          <h3 key="h" id="fc2-in-need" className="fc2-sec-head">{`Needs you · ${need.length}`}</h3>
          <ItemList key="l" {...rest} items={need} />
        </section>
      : <NothingNeedsYou key="calm" running={data.summary.running_count} />}
    {handled.length > 0
      ? <section key="handled" className="fc2-sec" aria-labelledby="fc2-in-handled" data-section="being-handled">
          <h3 key="h" id="fc2-in-handled" className="fc2-sec-head">
            {`Being handled · ${handled.length} `}
            <span key="m" className="fc2-sec-note">{'(nothing needed from you)'}</span>
          </h3>
          <ItemList key="l" {...rest} items={handled} />
        </section>
      : null}
  </>
}

function InboxBody({ ctx }: { ctx: PluginContext }) {
  const { inbox, paused } = useGlobalInbox(ctx)
  const taxonomy = useTaxonomy(ctx)
  const openId = useRoute().item
  const toggle = (id: string) => navigatePage({ tab: 'inbox', item: openId === id ? null : id })
  return <>
    <ScreenState key="s" query={inbox} paused={paused} isEmpty={d => d.items.length === 0} empty={<NothingNeedsYou running={inbox.data?.summary.running_count ?? 0} />}>
      {data => <InboxSections data={data} ctx={ctx} openId={openId} toggle={toggle} taxonomy={taxonomy} />}
    </ScreenState>
    <AuditLink key="audit" count={inbox.data?.summary.audit_count} />
  </>
}

/** The Inbox tab: every human-only gate across sessions and repositories (`GET /v2/inbox?scope=global`). */
export function InboxView({ ctx }: { ctx: PluginContext }) {
  const { status } = useGlobalInbox(ctx)
  return <div className="fc2-inbox">
    <header key="h" className="fc2-view-head">
      <h2 key="t" className="fc2-view-title">{'Inbox'}</h2>
      <p key="s" className="fc2-sub">{'Every human-only gate, across all sessions and repositories.'}</p>
    </header>
    <CapabilityGate key="g" status={status} requires={['v2_inbox']} surface="The Inbox">
      {() => <InboxBody ctx={ctx} />}
    </CapabilityGate>
  </div>
}

/** The Inbox tab's global need-you count; nothing while loading, failed, zero or unsupported. */
export function InboxCount({ ctx }: { ctx: PluginContext }) {
  const n = useGlobalInbox(ctx).inbox.data?.summary.need_you_count ?? 0
  return n > 0 ? <span className="fc2-tab-n" data-badge="need-you" aria-label={`${n} ${n === 1 ? 'needs' : 'need'} you`}>{String(n)}</span> : null
}
