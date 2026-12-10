import type { PluginContext } from '@hermes/plugin-sdk'
import { taxonomyLabel } from '../../api/v2'
import { Disclosure } from '../../components/Disclosure'
import { Glyph } from '../../components/Glyph'
import { ScreenState } from '../../components/ScreenState'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, InboxResponse, TaxonomyResponse } from '../../types/api.generated'
import { AuditLink } from '../rail/NavLink'
import { useTaxonomy } from '../workstreams/data'
import { useGlobalInbox } from './data'
import { createdAgo } from './InboxItem'

function NothingNeedsYou({ running }: { running: number }) {
  return <div className="fc2-calm" data-empty="inbox">
    <h3 key="h" className="fc2-calm-title">{'Nothing needs you'}</h3>
    <p key="p" className="fc2-help">
      {`${running > 0 ? `${plural(running, 'unit is', 'units are')} moving without you.` : 'The factory is idle.'} New gates appear here and on the Beacon.`}
    </p>
  </div>
}

/** Under a gate's title: kind · repository · age when it needs you, else its served sentence. */
const pickSub = (item: InboxItemV2, taxonomy: TaxonomyResponse | undefined): string =>
  (item.needs_you ? [taxonomyLabel(taxonomy, 'inbox_kinds', item.kind), item.repo, createdAgo(item.created_ms)].filter(Boolean).join(' · ') : item.sentence)

interface ListProps { items: readonly InboxItemV2[]; current: string | null; onPick: (id: string) => void; taxonomy: TaxonomyResponse | undefined }

/** One gate per row; a row selects its gate (the detail opens beside or instead of the list). */
function Picks({ items, current, onPick, taxonomy, needs }: ListProps & { needs: boolean }) {
  return <ul className="fc2-picks" data-needs={needs ? 'true' : 'false'}>
    {items.map(item => <li key={item.id}>
      <button type="button" className="fc2-pick" data-action="pick-item" data-id={item.id} aria-current={current === item.id ? 'true' : undefined} onClick={() => onPick(item.id)}>
        <span key="g" className="fc2-tone" data-tone={item.needs_you ? 'warn' : 'muted'}>
          <Glyph kind={item.needs_you ? 'dia' : 'ring'} label={item.needs_you ? 'Needs you' : 'Being handled'} />
        </span>
        <span key="t" className="fc2-pick-text">
          <span key="t" className="fc2-pick-title">{item.title}</span>
          <span key="s" className="fc2-pick-sub">{pickSub(item, taxonomy)}</span>
        </span>
      </button>
    </li>)}
  </ul>
}

/** "Needs you · N" (or the calm card), then the collapsible "Being handled · N (nothing needed from you)", served order. */
function GateSections({ data, ...rest }: Omit<ListProps, 'items'> & { data: InboxResponse }) {
  const need = data.items.filter(i => i.needs_you)
  const handled = data.items.filter(i => !i.needs_you)
  return <>
    {need.length > 0
      ? <section key="need" className="fc2-sec" aria-labelledby="fc2-wk-need" data-section="needs-you">
          <h3 key="h" id="fc2-wk-need" className="fc2-sec-head">{`Needs you · ${need.length}`}</h3>
          <Picks key="l" {...rest} items={need} needs />
        </section>
      : <NothingNeedsYou key="calm" running={data.summary.running_count} />}
    {handled.length > 0
      ? <section key="handled" className="fc2-sec" data-section="being-handled">
          <Disclosure id="fc2-wk-handled" defaultOpen summary={<span className="fc2-sec-head">
            {`Being handled · ${handled.length} `}
            <span key="m" className="fc2-sec-note">{'(nothing needed from you)'}</span>
          </span>}>
            <Picks {...rest} items={handled} needs={false} />
          </Disclosure>
        </section>
      : null}
  </>
}

/**
 * The gates column of `Work`: every human-only gate across chats and repositories (`GET /v2/inbox?scope=global`),
 * then the quiet audit link. `current` marks the selected gate; `onPick` selects one.
 */
export function GateList({ ctx, current, onPick }: { ctx: PluginContext; current: string | null; onPick: (id: string) => void }) {
  const { inbox, paused } = useGlobalInbox(ctx)
  const taxonomy = useTaxonomy(ctx)
  return <>
    <ScreenState key="s" query={inbox} paused={paused} isEmpty={d => d.items.length === 0} empty={<NothingNeedsYou running={inbox.data?.summary.running_count ?? 0} />}>
      {data => <GateSections data={data} current={current} onPick={onPick} taxonomy={taxonomy} />}
    </ScreenState>
    <AuditLink key="audit" count={inbox.data?.summary.audit_count} />
  </>
}

/** The Work tab's global need-you count; nothing while loading, failed, zero or unsupported. */
export function InboxCount({ ctx }: { ctx: PluginContext }) {
  const n = useGlobalInbox(ctx).inbox.data?.summary.need_you_count ?? 0
  return n > 0 ? <span className="fc2-tab-n" data-badge="need-you" aria-label={`${n} ${n === 1 ? 'needs' : 'need'} you`}>{String(n)}</span> : null
}
