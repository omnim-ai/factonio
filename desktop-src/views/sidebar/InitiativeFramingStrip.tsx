import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent, ReactElement } from 'react'
import { Icon } from '../../components/Icons'
import { domToken } from '../../pure/barrier'
import { plural } from '../../pure/formatters'
import type { computeWorkstreamArenas, workstreamMode } from '../../pure/panels'
import { phase1Strip } from '../../pure/sidebar'
import { isFramingRunning } from '../../pure/spine'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import { ArenaStrip } from './ArenaStrip'
import { DesignApproval } from './DesignApproval'

type FramingPart = ReturnType<typeof partitionWorkstreamUnits>
type FramingMode = ReturnType<typeof workstreamMode>
type FramingArena = ReturnType<typeof computeWorkstreamArenas>[number]

export interface FramingStripProps {
  ws: { tenant: string }
  part: FramingPart
  mode: FramingMode
  open: boolean
  onToggle: () => void
  cards: ReactElement[]
  arena: FramingArena | null
  ctx: PluginContext
  designCard: Card | null
  designState: string
  onReport: (() => void) | null
}

function stripSteps(p: FramingStripProps) {
  const { items } = phase1Strip(p.part.framing, p.mode)
  if (!items.length) return [<span key="n" className="fc-sb-step" data-tone="wait">{plural(p.part.sharedCards.length, 'shared card', 'shared cards')}</span>]
  return items.map(i => <span key={i.key} className="fc-sb-step" data-step={i.key} data-tone={i.tone}>
    <span className="fc-sb-sdot" aria-hidden="true" />
    {i.label}
  </span>)
}

function reportButton(p: FramingStripProps) {
  const open = p.onReport
  return p.mode.kind === 'investigate' && p.mode.reportExists && open
    ? <div key="report" className="fc-sb-frame-acts">
      <button type="button" className="fc-sb-btn" data-action="open-report" aria-haspopup="dialog" title="Open investigation.md (read-only)" onClick={(e: MouseEvent) => { e?.stopPropagation?.(); open() }}>
        <Icon key="i" name="doc" size={11} />
        {'Open report'}
      </button>
    </div>
    : null
}

// The collapsible 1-line shared Phase 1 / 1b strip: `Define` plus an optional `Design` (or `Report
// ready` for investigations), tinted amber and opened by default while Design awaits approval.
export function InitiativeFramingStrip(p: FramingStripProps) {
  const bodyId = `fc-sb-frame-${domToken(p.ws.tenant || '__ungrouped')}`
  const { items, attn } = phase1Strip(p.part.framing, p.mode)
  const run = isFramingRunning(items)
  return <div className="fc-sb-frame" data-open={String(p.open)} data-attn={attn ? 'true' : undefined} data-running={run ? 'true' : undefined}>
    <button key="t" type="button" className="fc-sb-frame-toggle" data-action="toggle-frame" aria-expanded={p.open ? 'true' : 'false'} aria-controls={p.open ? bodyId : undefined} onClick={p.onToggle}>
      <span key="s" className="fc-sb-frame-steps">{stripSteps(p)}</span>
      <Icon key="c" name="chev" className="fc-sb-chev" />
    </button>
    {p.open
      ? <div key="cards" className="fc-sb-frame-cards" id={bodyId}>
        {[
          p.designCard ? <div key="acts" className="fc-sb-frame-acts" data-card={p.designCard.id}><DesignApproval ctx={p.ctx} card={p.designCard} state={p.designState} /></div> : null,
          ...p.cards,
          p.arena ? <ArenaStrip key={`arena:${p.arena.arena_id}`} ctx={p.ctx} arena={p.arena} /> : null,
          reportButton(p)
        ]}
      </div>
      : null}
    {run ? <span key="sw" className="fc-vf-sweep-wrap" aria-hidden="true"><span className="fc-vf-sweep" /></span> : null}
  </div>
}
