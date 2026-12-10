// Live Define / Design framing in a rail workstream, from the list summary alone: the running framing card
// (`framing_active`) with the stock spinner, its ticking active time and vendor / model chip; the workstream-level
// need (`framing_need`, e.g. a design awaiting approval) with its served actions inline. Served fields only.
import type { PluginContext } from '@hermes/plugin-sdk'
import { pageHref } from '../../api/routes'
import { Badge } from '../../components/Badge'
import { Glyph } from '../../components/Glyph'
import type { FramingActiveV2, InboxItemV2, TaxonomyResponse, UnitNeedRefV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { ItemActions } from '../inbox/InboxItem'
import { CardTime, VendorChip } from '../workstreams/Rounds'
import { NavLink } from './NavLink'
import { kindLabel } from './railData'

/** True while Define or Design runs (served framing steps, or a served running framing card). */
export const framingRunning = (ws: WorkstreamSummaryV2): boolean =>
  ws.framing.define === 'running' || ws.framing.design === 'running' || (ws.framing_active ?? null) !== null

function ActiveRow({ active }: { active: FramingActiveV2 }) {
  return <ul className="fc2-lanes-l fc2-rws-live" aria-label="Framing in progress">
    <li className="fc2-ln" data-phase={active.phase}>
      <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="spin" label="Running" /></span>
      <span key="t" className="fc2-ln-model">{active.label}</span>
      <VendorChip key="v" vendor={active.vendor} model={active.model_short} />
      <CardTime key="time" active={active.active_seconds} anchor={active.anchor_epoch_ms} />
    </li>
  </ul>
}

/** The served framing need: its item's sentence and actions inline; an item the inbox in scope lacks opens in Work. */
function NeedRow({ ctx, need, item, taxonomy }: { ctx: PluginContext; need: UnitNeedRefV2; item: InboxItemV2 | undefined; taxonomy: TaxonomyResponse | null }) {
  if (item?.needs_you !== true) {
    return <p className="fc2-rws-need">
      <Badge key="b" tone="warn">{kindLabel(taxonomy, need.kind)}</Badge>
      <NavLink key="l" href={pageHref({ tab: 'inbox', item: need.item_id })}>{'Open in Work'}</NavLink>
    </p>
  }
  return <div className="fc2-u-need" data-needs="true" data-id={item.id}>
    <p key="s">{item.sentence}</p>
    <ItemActions key="a" ctx={ctx} item={item} rail focus={undefined} />
  </div>
}

interface FramingProps {
  ctx: PluginContext
  ws: WorkstreamSummaryV2
  /** The inbox items in scope (the framing need's actions are read from its item by served id). */
  items: readonly InboxItemV2[]
  taxonomy: TaxonomyResponse | null
}

export function FramingRows({ ctx, ws, items, taxonomy }: FramingProps) {
  const active = ws.framing_active ?? null
  const need = ws.framing_need ?? null
  return [
    active === null ? null : <ActiveRow key="c" active={active} />,
    need === null ? null : <NeedRow key="n" ctx={ctx} need={need} item={items.find(i => i.id === need.item_id)} taxonomy={taxonomy} />,
  ]
}
