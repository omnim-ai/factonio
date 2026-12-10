import type { PluginContext } from '@hermes/plugin-sdk'
import { useState } from '../../api/runtime'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, TaxonomyResponse, UnitSummaryV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { ACTIVE_STATUSES, unitNeed } from './railData'
import { UnitRow } from './UnitRow'
import { FramingLine, WorkstreamMenu } from './WorkstreamMenu'

const CHEVRON = <svg className="fc2-chev" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m6 3.5 4.5 4.5L6 12.5" /></svg>

/** Merged units fold behind one disclosure only when there are more than this many. */
export const MERGED_FOLD_MIN = 3

export interface RailSelection {
  readonly selectedKey: string | null
  readonly onOpen: (ws: WorkstreamSummaryV2, unit: UnitSummaryV2) => void
}

interface SectionProps {
  ctx: PluginContext
  ws: WorkstreamSummaryV2
  items: readonly InboxItemV2[]
  taxonomy: TaxonomyResponse | null
  selection: RailSelection
}

/** A unit's identity across workstreams (unit keys repeat between workstreams). */
export const unitId = (ws: WorkstreamSummaryV2, unit: UnitSummaryV2) => `${ws.workstream}\u0000${unit.key}`

const collapsedSummary = (ws: WorkstreamSummaryV2) =>
  `${ws.status_label} · ${ws.done_units} of ${plural(ws.planned_units ?? ws.units.length, 'unit', 'units')} done`

function Units({ ctx, ws, items, taxonomy, selection }: SectionProps) {
  const merged = ws.units.filter(u => u.state === 'merged')
  const canFold = merged.length >= MERGED_FOLD_MIN
  const [unfolded, setUnfolded] = useState(false)
  const folded = canFold && !unfolded
  const shown = folded ? ws.units.filter(u => u.state !== 'merged') : ws.units
  return [
    canFold ? <button key="fold" type="button" className="fc2-rws-fold" data-action="fold-merged" aria-expanded={folded ? 'false' : 'true'} onClick={() => setUnfolded(o => !o)}>
        {CHEVRON}
        {`${merged.length} merged units`}
      </button> : null,
    <ul key="units" className="fc2-rws-units">
      {shown.map(u => <UnitRow key={u.key} ctx={ctx} workstream={ws.workstream} unit={u} need={unitNeed(items, ws.workstream, u.key)} taxonomy={taxonomy}
        selected={selection.selectedKey === unitId(ws, u)} onOpen={unit => selection.onOpen(ws, unit)} />)}
    </ul>,
  ]
}

function Body(p: SectionProps) {
  const empty = p.ws.framing.design === 'awaiting' ? 'Units appear when the design is approved.' : 'No delivery units yet.'
  return <div className="fc2-rws-body">
    <FramingLine key="f" ws={p.ws} />
    {p.ws.units.length > 0 ? <Units key="u" {...p} /> : <p key="e" className="fc2-rws-sum">{empty}</p>}
  </div>
}

/** A workstream: a collapsible header (open by default while active), its framing line and one-line unit rows. */
export function RailWorkstream(p: SectionProps) {
  const [open, setOpen] = useState(() => ACTIVE_STATUSES.has(p.ws.status))
  return <section className="fc2-rws" data-ws={p.ws.workstream} data-status={p.ws.status}>
    <div key="h" className="fc2-rws-head">
      <h3 key="t" className="fc2-rws-title">
        <button type="button" className="fc2-rws-toggle" data-action="toggle-ws" aria-expanded={open ? 'true' : 'false'} onClick={() => setOpen(o => !o)}>
          {CHEVRON}
          <span key="t" className="fc2-rws-name">{p.ws.title}</span>
        </button>
      </h3>
      <WorkstreamMenu key="m" ctx={p.ctx} ws={p.ws} />
    </div>
    {open ? <Body key="b" {...p} /> : <p key="s" className="fc2-rws-sum">{collapsedSummary(p.ws)}</p>}
  </section>
}
