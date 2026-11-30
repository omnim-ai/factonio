import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactElement } from 'react'
import { Icon, SbIcon, Spinner } from '../../components/Icons'
import { domToken } from '../../pure/barrier'
import { plural } from '../../pure/formatters'
import type { computeWorkstreamArenas, workstreamMode } from '../../pure/panels'
import { STEP_WORD } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import { ArenaStrip } from './ArenaStrip'
import { DesignApproval } from './DesignApproval'

type FramingPart = ReturnType<typeof partitionWorkstreamUnits>
type FramingMode = ReturnType<typeof workstreamMode>
type FramingArena = ReturnType<typeof computeWorkstreamArenas>[number]

const FRAME_LINK = <svg className="fc-sb-link" viewBox="0 0 22 8" preserveAspectRatio="none" aria-hidden="true">
  <path key="l" d="M0 4H18" />
  <path key="h" className="h" d="M17 1 22 4 17 7Z" />
</svg>

function FrameStep({ label, state }: { label: string; state: string }) {
  let lead = null
  if (state === 'done') lead = <SbIcon name="check" />
  else if (state === 'running') lead = <Spinner />
  else if (state === 'awaiting') lead = <span className="fc-sb-adot" aria-hidden="true" />
  else if (state === 'attention') lead = <SbIcon name="x" />
  const word = state === 'awaiting' ? ' awaiting' : ''
  return <span className="fc-sb-step" data-state={state} title={`${label}: ${STEP_WORD[state] || state}`}>
    {lead}
    {label + word}
    {state === 'skipped' ? <em key="e">{' skipped'}</em> : null}
  </span>
}

// Define (or Investigate) → Design, linked by an arrow when both ran.
function frameSteps(f: FramingPart['framing'], mode: FramingMode) {
  const steps: ReactElement[] = []
  if (f.define) steps.push(<FrameStep key="define" label={mode.kind === 'investigate' ? 'Investigate' : 'Define'} state={f.define} />)
  if (f.design) {
    if (steps.length) steps.push(<span key="link" className="fc-sb-linkwrap">{FRAME_LINK}</span>)
    steps.push(<FrameStep key="design" label="Design" state={f.design} />)
  }
  return steps
}

export function InitiativeFramingStrip({ ws, part, mode, open, onToggle, cards, arena, ctx, designCard, designState }: { ws: { tenant: string }; part: FramingPart; mode: FramingMode; open: boolean; onToggle: () => void; cards: ReactElement[]; arena: FramingArena | null; ctx: PluginContext; designCard: Card | null; designState: string }) {
  const bodyId = `fc-sb-frame-${domToken(ws.tenant || '__ungrouped')}`
  const steps = frameSteps(part.framing, mode)
  return <div className="fc-sb-frame" data-open={String(open)}>
    <button key="t" type="button" className="fc-sb-frame-toggle" data-action="toggle-frame" aria-expanded={open ? 'true' : 'false'} aria-controls={bodyId} onClick={onToggle}>
      <Icon key="c" name="chev" className="fc-sb-chev" />
      <span key="k" className="fc-sb-frame-k">{'Shared'}</span>
      <span key="s" className="fc-sb-frame-steps">
        {steps.length ? steps : <span className="fc-sb-step" data-state="skipped">{plural(part.sharedCards.length, 'card', 'cards')}</span>}
      </span>
    </button>
    {designCard ? <div key="acts" className="fc-sb-frame-acts" data-card={designCard.id}>
        <DesignApproval ctx={ctx} card={designCard} state={designState} />
      </div> : null}
    {open && (cards.length || arena)
        ? <div key="cards" className="fc-sb-frame-cards" id={bodyId}>
          {[...cards, arena ? <ArenaStrip key={`arena:${arena.arena_id}`} ctx={ctx} arena={arena} /> : null]}
        </div>
        : null}
  </div>
}
