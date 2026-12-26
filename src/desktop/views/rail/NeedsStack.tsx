// The sidebar's two quiet lanes, closed `Being handled · N` and `Maintenance · N` disclosures: the shared inbox item in
// its rail variant. Lanes, membership (`in_session`) and counts are served; the rail only folds them. Neither lane is
// ever pending: the questions that need the owner sit in their own context (`PendingRows`).
import type { PluginContext } from '@hermes/plugin-sdk'
import { Disclosure } from '../../components/Disclosure'
import type { InboxItemV2, TaxonomyResponse } from '../../types/api.generated'
import { InboxItem } from '../inbox/InboxItem'
import type { ShowUnit } from '../inbox/InboxItem'
import { HANDLED_ID } from '../inbox/RejectionChoice'

/** True when the server marked chat membership on this list (global scope with a focused chat). */
export const isMarked = (rows: readonly { in_session: boolean | null }[]): boolean => rows.some(r => typeof r.in_session === 'boolean')

/** Open ids (any number at once), kept by the rail's owner (`ctx.storage`), so an opened quiet card stays open across a
 * list refresh, a remount and a move between the two lanes. */
export interface OpenItems { has: (id: string) => boolean; toggle: (id: string) => void }

interface QuietProps {
  ctx: PluginContext
  items: readonly InboxItemV2[]
  taxonomy: TaxonomyResponse | null
  onShowUnit: ShowUnit
  open: OpenItems
  /** The open lane disclosures (kept by the rail's owner, like `open`). */
  lanes: OpenItems
}

/** `Being handled · N`: closed by default; each row its served sentence and no action (`Show unit` opens its unit), except a
 * dismissed rejection's undo. */
export function BeingHandled(p: QuietProps) {
  return <QuietLane {...p} lane="handled" label="Being handled" />
}

/** `Maintenance · N`: closed by default, one step quieter; each row its served `lane_reason` and no action (its
 * actions live in `Work`, `Open in Work ↗`). */
export function Maintenance(p: QuietProps) {
  return <QuietLane {...p} lane="maintenance" label="Maintenance" />
}

const QUIET_ID = { handled: HANDLED_ID, maintenance: 'fc2-maintenance-list' } as const

/** One closed lane disclosure; absent when its served lane is empty. */
function QuietLane({ ctx, items, taxonomy, onShowUnit, open, lanes, lane, label }: QuietProps & { lane: keyof typeof QUIET_ID; label: string }) {
  if (items.length === 0) return null
  return <div className="fc2-handled" data-note={lane} data-lane={lane === 'maintenance' ? lane : undefined}>
    <Disclosure id={QUIET_ID[lane]} summary={`${label} · ${items.length}`} open={lanes.has(lane)} onToggle={() => lanes.toggle(lane)}>
      <ul className="fc2-items fc2-handled-list">
        {items.map(i => <InboxItem key={i.id} ctx={ctx} item={i} variant="rail" open={open.has(i.id)} onToggle={() => open.toggle(i.id)} taxonomy={taxonomy ?? undefined} onShowUnit={onShowUnit} />)}
      </ul>
    </Disclosure>
  </div>
}
