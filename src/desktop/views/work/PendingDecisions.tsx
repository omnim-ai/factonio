// Every decision a Workstream waits for, at once: its needs-you inbox items by Unit (one group per real Unit, then the
// questions to the Workstream itself), each on its own card, with the receipts of the answers just sent.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { laneOf } from '../../api/lanes'
import { RETRY_KIND, navigatePage } from '../../api/routes'
import { useAnswerEnds, useShownAfter } from '../../api/workerAnswer'
import type { AnswerEnd } from '../../api/workerAnswer'
import { groupBy, plural } from '../../pure/formatters'
import type { InboxItemV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { LaneGlyph } from '../inbox/InboxItem'
import { InterventionCard } from '../inbox/InterventionCard'
import { AnswerReceipt } from '../inbox/WorkerAnswer'
import { OwnerGates, isGateItem } from '../workstreams/OwnerGates'
import { DECISION_KIND, RetryDecisionBlock } from '../workstreams/RetryDecision'
import type { Go, WsRoute } from '../workstreams/route'

export interface WorkstreamAsks { readonly listed: readonly InboxItemV2[]; readonly pending: number; readonly ends: readonly AnswerEnd[]; readonly quiet: readonly InboxItemV2[] }

/** What the inbox holds for `ws`: its needs-you items as listed, how many still wait, answers whose item left, the rest. */
export function useWorkstreamAsks(ctx: PluginContext, ws: string): WorkstreamAsks {
  const executor = useActionExecutor(ctx)
  const own = (useGlobalInbox(ctx).inbox.data?.items ?? []).filter(i => i.workstream === ws)
  const ends = useAnswerEnds(ctx).keptOf(ws).filter(e => !own.some(i => i.id === e.item.id))
  return { listed: executor.listed(own), pending: executor.pending(own).length, ends, quiet: own.filter(i => laneOf(i) !== 'needs_you') }
}

function Ask({ ctx, item, detail }: { ctx: PluginContext; item: InboxItemV2; detail: WorkstreamDetailResponse }) {
  const unit = item.kind === RETRY_KIND ? detail.units.find(u => u.key === item.unit_key) : undefined
  if (unit !== undefined) return <RetryDecisionBlock ctx={ctx} item={item} unit={unit} actions={unit.actions.filter(a => a.kind === DECISION_KIND)} />
  if (isGateItem(item)) return <OwnerGates ctx={ctx} items={[item]} actions={[]} />
  return <article className="fc2-work-item" data-needs="true" data-lane="needs_you" data-id={item.id} data-kind={item.kind}><InterventionCard ctx={ctx} item={item} /></article>
}

function Receipt({ ctx, id }: { ctx: PluginContext; id: string }) {
  const { end } = useShownAfter(ctx, id, null)
  return end === null ? null : <AnswerReceipt ctx={ctx} end={end} />
}

export function PendingDecisions({ ctx, detail, asks, go }: { ctx: PluginContext; detail: WorkstreamDetailResponse; asks: WorkstreamAsks; go: Go }) {
  const groups = [...groupBy(asks.listed, i => i.unit_key ?? null)]
  const nameOf = (key: string) => detail.units.find(u => u.key === key)?.title
  return <section className="fc2-asked" aria-labelledby="fc2-asked-h" data-section="decisions-needed">
    <h3 key="h" id="fc2-asked-h" className="fc2-sec-head">{asks.pending === 1 ? '1 decision needs you' : `${plural(asks.pending, 'decision', 'decisions')} need you`}</h3>
    {asks.ends.map(e => <Receipt key={e.item.id} ctx={ctx} id={e.item.id} />)}
    {groups.map(([key, items]) => <section key={key ?? ''} className="fc2-asked-unit" data-unit={key ?? undefined}>
      <h4 key="h" className="fc2-stage-sub">{key === null ? 'This Workstream'
        : ['Unit: ', <button key="u" type="button" className="fc2-link" data-action="open-unit" onClick={() => go({ unit: key, stage: null })}>{nameOf(key) ?? key}</button>]}</h4>
      {items.map(i => <Ask key={i.id} ctx={ctx} item={i} detail={detail} />)}
    </section>)}
  </section>
}

/** A Workstream's items that wait for nobody, each leading to its own detail. */
export function QuietItems({ items, route }: { items: readonly InboxItemV2[]; route: WsRoute }) {
  if (items.length === 0) return null
  return <section className="fc2-sec" aria-labelledby="fc2-quiet-h" data-section="quiet-items">
    <h3 key="h" id="fc2-quiet-h" className="fc2-sec-head">{'Nothing needed from you'}</h3>
    <ul key="l" className="fc2-wrows">{items.map(i => <li key={i.id}>
      <button type="button" className="fc2-wrow" data-action="pick-item" data-id={i.id} data-one="true" onClick={() => navigatePage({ tab: 'work', status: route.status, repo: route.repo, item: i.id })}>
        <LaneGlyph key="g" item={i} /><span key="t" className="fc2-wrow-title">{i.title}</span>
      </button>
    </li>)}</ul>
  </section>
}
