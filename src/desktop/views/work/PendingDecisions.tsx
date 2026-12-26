// Every decision a Workstream waits for, at once: its needs-you inbox items by Unit (one group per real Unit, then the
// questions to the Workstream itself), each on its own card, with the receipts of the answers just sent.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { useActionExecutor } from '../../api/actions'
import { laneOf } from '../../api/lanes'
import { RETRY_KIND, navigatePage } from '../../api/routes'
import { useEffect, useRef } from '../../api/runtime'
import { useAnswerEnds, useShownAfter } from '../../api/workerAnswer'
import type { AnswerEnd } from '../../api/workerAnswer'
import { nextAsk } from '../../pure/cards'
import { groupBy, plural } from '../../pure/formatters'
import type { Keep } from '../../components/Disclosure'
import type { InboxItemV2, UnitDetailV2, WorkstreamDetailResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { LaneGlyph } from '../inbox/InboxItem'
import { InterventionCard, typeLabel } from '../inbox/InterventionCard'
import { AnswerReceipt } from '../inbox/WorkerAnswer'
import { useTaxonomy } from '../workstreams/data'
import { OwnerGates, isGateItem } from '../workstreams/OwnerGates'
import { DECISION_KIND, RetryDecisionBlock } from '../workstreams/RetryDecision'
import type { Go, WsRoute } from '../workstreams/route'
import { byUnitKey } from '../workstreams/UnitRow'

export interface WorkstreamAsks { readonly listed: readonly InboxItemV2[]; readonly pending: number; readonly ends: readonly AnswerEnd[]; readonly quiet: readonly InboxItemV2[] }

/** What the inbox holds for `ws`, or for its Unit `unit` alone: its needs-you items as listed, how many still wait, answers
 * whose item left, the rest. */
export function useWorkstreamAsks(ctx: PluginContext, ws: string, unit: string | null = null): WorkstreamAsks {
  const executor = useActionExecutor(ctx)
  const isOwn = (i: InboxItemV2) => i.workstream === ws && (unit === null || i.unit_key === unit)
  const own = (useGlobalInbox(ctx).inbox.data?.items ?? []).filter(isOwn)
  const ids = new Set(own.map(i => i.id))
  const ends = useAnswerEnds(ctx).keptOf(ws).filter(e => isOwn(e.item) && !ids.has(e.item.id))
  return { listed: executor.listed(own), pending: executor.pending(own).length, ends, quiet: own.filter(i => laneOf(i) !== 'needs_you') }
}

function Ask({ ctx, item, unit, keep }: { keep: Keep; ctx: PluginContext; item: InboxItemV2; unit: UnitDetailV2 | undefined }) {
  if (item.kind === RETRY_KIND && unit !== undefined) return <RetryDecisionBlock keep={keep} ctx={ctx} item={item} unit={unit} actions={unit.actions.filter(a => a.kind === DECISION_KIND)} />
  if (isGateItem(item)) return <OwnerGates keep={keep} ctx={ctx} items={[item]} actions={[]} />
  return <article className="fc2-work-item" data-needs="true" data-lane="needs_you" data-id={item.id} data-kind={item.kind}><InterventionCard ctx={ctx} item={item} keep={keep} /></article>
}

function Receipt({ ctx, id }: { ctx: PluginContext; id: string }) {
  const { end } = useShownAfter(ctx, id, null)
  return end === null ? null : <AnswerReceipt ctx={ctx} end={end} />
}

const askDomId = (id: string): string => `fc2-ask-${encodeURIComponent(id)}`
const toAsk = (id: string): void => {
  const el = globalThis.document?.getElementById?.(askDomId(id))
  try {
    el?.scrollIntoView?.({ block: 'start' })
    el?.focus?.({ preventScroll: true })
  } catch { /* focus is best-effort */ }
}

const NONE: ReadonlySet<string> = new Set()

/** One link per decision, in the order they are shown, and `Next` through them: from the one last gone to, or where it stood
 * once it has left (`trail`: the last order that held it). */
function Jumps({ ctx, items }: { ctx: PluginContext; items: readonly InboxItemV2[] }) {
  const taxonomy = useTaxonomy(ctx)
  const ids = items.map(i => i.id)
  const placeRef = useRef({ at: ids[0] ?? null, trail: ids })
  useEffect(() => { if (ids.includes(placeRef.current.at ?? '')) placeRef.current.trail = ids })
  const go = (id: string | null) => {
    if (id === null) return
    placeRef.current = { at: id, trail: ids }
    toAsk(id)
  }
  const next = () => go(nextAsk(ids, NONE, placeRef.current.at, placeRef.current.trail))
  return <nav className="fc2-asked-jumps" aria-label="Pending decisions">
    {items.map(i => <button key={i.id} type="button" className="fc2-link" data-action="goto-ask" data-ask={i.id} title={i.title} onClick={() => go(i.id)}>{typeLabel(i, taxonomy)}</button>)}
    {items.length > 1 ? <button key="next" type="button" className="fc2-link" data-action="next-ask" onClick={next}>{'Next'}</button> : null}
  </nav>
}

/** The Unit a group of decisions is on: its title opens it. One this read does not serve is named as such, never by its key. */
function GroupHead({ id, unit, go }: { id: string | null; unit: UnitDetailV2 | undefined; go: Go }) {
  if (id === null) return <h4 className="fc2-stage-sub">{'This Workstream'}</h4>
  if (unit === undefined) return <h4 className="fc2-stage-sub">{'A Unit this read does not show'}</h4>
  const change = unit.change?.change_id
  return <h4 className="fc2-stage-sub">
    {'Unit'}
    <button key="u" id={`fc2-asked-${encodeURIComponent(id)}`} type="button" className="fc2-link" data-action="open-unit" onClick={() => go({ unit: id, stage: null })}>{unit.title}</button>
    {typeof change === 'number' ? <span key="c" className="fc2-sec-note">{`Change #${String(change)}`}</span> : null}
  </h4>
}

interface PendingProps {
  readonly ctx: PluginContext; readonly detail: WorkstreamDetailResponse; readonly asks: WorkstreamAsks; readonly go: Go; readonly keep: Keep
  /** Shown inside one Unit: its groups need no heading. */
  readonly within?: boolean
  /** An item shown another way than on its card. */
  readonly instead?: (item: InboxItemV2) => ReactNode
}

export function PendingDecisions({ ctx, detail, asks, go, keep, within = false, instead = () => null }: PendingProps) {
  const groups = [...groupBy(asks.listed, i => i.unit_key ?? null)]
  const units = byUnitKey(detail.units)
  const unitOf = (key: string | null) => (key === null ? undefined : units.get(key))
  return <section className="fc2-asked" aria-labelledby="fc2-asked-h" data-section="decisions-needed">
    <div key="h" className="fc2-asked-head">
      <h3 key="h" id="fc2-asked-h" className="fc2-sec-head">{asks.pending === 1 ? '1 decision needs you' : `${plural(asks.pending, 'decision', 'decisions')} need you`}</h3>
      {asks.listed.length === 0 ? null : <Jumps key="j" ctx={ctx} items={groups.flatMap(([, items]) => items)} />}
    </div>
    {asks.ends.map(e => <Receipt key={e.item.id} ctx={ctx} id={e.item.id} />)}
    {groups.map(([key, items]) => <section key={key ?? ''} className="fc2-asked-unit" data-unit={key ?? undefined}>
      {within ? null : <GroupHead key="h" id={key} unit={unitOf(key)} go={go} />}
      {items.map(i => <div key={i.id} id={askDomId(i.id)} className="fc2-ask" tabIndex={-1} role="group" aria-label={i.title}>{instead(i) ?? <Ask keep={keep} ctx={ctx} item={i} unit={unitOf(i.unit_key ?? null)} />}</div>)}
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
