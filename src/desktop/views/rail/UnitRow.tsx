import type { PluginContext } from '@hermes/plugin-sdk'
import { useCardClock } from '../../api/clock'
import { Badge } from '../../components/Badge'
import { Glyph } from '../../components/Glyph'
import { Spine } from '../../components/Spine'
import { fmtDur } from '../../pure/formatters'
import type { InboxItemV2, TaxonomyResponse, UnitSummaryV2 } from '../../types/api.generated'
import { kindLabel, liveSeconds, stageLabels, useWorkstreamDetail } from './railData'

/** A running unit's live active time from the workstream detail's served timers; nothing until it loads. */
function UnitElapsed({ ctx, workstream, unitKey }: { ctx: PluginContext; workstream: string; unitKey: string }) {
  const unit = useWorkstreamDetail(ctx, workstream).query.data?.units.find(u => u.key === unitKey)
  const nowMs = useCardClock(unit !== undefined && unit.live_anchors_ms.length > 0)
  if (unit === undefined) return null
  return <span className="fc2-urow-time">{fmtDur(liveSeconds(unit, nowMs))}</span>
}

interface UnitRowProps {
  ctx: PluginContext
  workstream: string
  unit: UnitSummaryV2
  need: InboxItemV2 | undefined
  taxonomy: TaxonomyResponse | null
  selected: boolean
  onOpen: (unit: UnitSummaryV2) => void
}

function UnitRight({ ctx, workstream, unit, need, taxonomy }: Omit<UnitRowProps, 'selected' | 'onOpen'>) {
  if (need !== undefined) return <Badge tone="warn">{kindLabel(taxonomy, need.kind)}</Badge>
  if (unit.state === 'running') {
    return <span className="fc2-urow-run">
      <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="spin" label="Running" /></span>
      <UnitElapsed key="t" ctx={ctx} workstream={workstream} unitKey={unit.key} />
    </span>
  }
  return unit.state === 'merged' ? <span className="fc2-urow-muted">{'Merged'}</span> : null
}

/** One-line unit row: micro-spine, title, then the need-you verb, the live elapsed time or nothing. Never expands. */
export function UnitRow(p: UnitRowProps) {
  return <li className="fc2-urow-li">
    <button type="button" className="fc2-urow" data-action="open-unit" data-unit={p.unit.key} data-state={p.unit.state}
      aria-current={p.selected ? 'true' : undefined} onClick={() => p.onOpen(p.unit)}>
      <Spine key="s" states={p.unit.spine} labels={stageLabels(p.taxonomy)} />
      <span key="t" className="fc2-urow-title">{p.unit.title}</span>
      <UnitRight key="r" ctx={p.ctx} workstream={p.workstream} unit={p.unit} need={p.need} taxonomy={p.taxonomy} />
    </button>
  </li>
}
