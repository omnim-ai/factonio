import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent } from 'react'
import { Icon } from '../../components/Icons'
import { domToken } from '../../pure/barrier'
import { plural } from '../../pure/formatters'
import { buildFramingView, splitSharedCards } from '../../pure/framing'
import type { FramingCallout, FramingViewModel } from '../../pure/framing'
import type { computeWorkstreamArenas, workstreamMode } from '../../pure/panels'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import { cardCallout, replyButton } from './CardRow'
import { DesignApproval } from './DesignApproval'
import { ArenaLedger, LedgerRow } from './FramingLedger'
import type { LedgerUi } from './FramingLedger'

type FramingPart = ReturnType<typeof partitionWorkstreamUnits>
type FramingMode = ReturnType<typeof workstreamMode>
type FramingArena = ReturnType<typeof computeWorkstreamArenas>[number]

export interface FramingStripProps {
  ws: { workstream: string }
  part: FramingPart
  mode: FramingMode
  open: boolean
  onToggle: () => void
  arena: FramingArena | null
  designCard: Card | null
  designState: string
  wsCards: Card[]
  ui: LedgerUi
}

// Without Define/Design steps the toggle names the shared card count, so it is never icon-only.
function foldSteps(view: FramingViewModel, shared: number) {
  if (!view.steps.length) return [<span key="n" className="fc-sb-step" data-tone="wait">{plural(shared, 'shared card', 'shared cards')}</span>]
  return view.steps.map(i => <span key={i.key} className="fc-sb-step" data-step={i.key} data-tone={i.tone}>
    <span className="fc-sb-sdot" aria-hidden="true" />
    {i.label}
  </span>)
}

function foldToggle(view: FramingViewModel, shared: number, open: boolean, bodyId: string, onToggle: () => void) {
  return <button key="fold" type="button" className="fc-sb-frame-fold" data-action="toggle-frame" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? bodyId : undefined} onClick={onToggle}>
    <span key="s" className="fc-sb-frame-steps">{foldSteps(view, shared)}</span>
    <Icon key="c" name="chev" className="fc-sb-chev" />
  </button>
}

function framingCallout(co: FramingCallout, ctx: PluginContext) {
  return cardCallout(co, co.key, co.ask ? <span className="fc-sb-callout-acts">{replyButton(ctx, co.ask)}</span> : null)
}

// Investigations head their ledger with `Report ready` (+ `Open report`) or `Report pending`.
function reportHead(view: FramingViewModel, onReport: (() => void) | null) {
  const ready = !!view.report?.ready
  return view.report
    ? <div key="head" className="fc-sb-ledger-head">
      <span key="s" className="fc-sb-step" data-step="report" data-tone={view.steps[0]?.tone}>
        <span className="fc-sb-sdot" aria-hidden="true" />
        <span className="fc-sb-ledger-title">{ready ? 'Report ready' : 'Report pending'}</span>
      </span>
      {ready && onReport
        ? <button key="r" type="button" className="fc-sb-btn fc-sb-ghost" data-action="open-report" aria-haspopup="dialog" title="Open investigation.md (read-only)" onClick={(e: MouseEvent) => { e?.stopPropagation?.(); onReport() }}>
          <Icon key="i" name="doc" size={11} />
          {'Open report'}
        </button>
        : null}
    </div>
    : null
}

function stageLedger(view: FramingViewModel, ui: LedgerUi) {
  if (!view.rows.length && !view.report) return null
  return <div key="ledger" className="fc-sb-ledger" data-tone={view.tone ?? undefined}>
    {[reportHead(view, ui.onReport), ...view.rows.map(r => <LedgerRow key={r.key} row={r} ui={ui} arena={null} />)]}
  </div>
}

// Option A Inline Ledger: approval, callouts, the stage ledger and the unified Arena ledger; with
// Delivery Units below, it folds behind a 1-line `Define · Design` summary toggle.
export function InitiativeFramingStrip(p: FramingStripProps) {
  const bodyId = `fc-sb-frame-${domToken(p.ws.workstream || '__ungrouped')}`
  const view = buildFramingView(p.part, p.mode, p.arena, p.wsCards, p.designState === 'awaiting' ? p.designCard : null, p.open)
  const body = view.folded
    ? null
    : <div key="body" className="fc-sb-frame-body" id={bodyId}>
      {[
        p.designCard ? <div key="acts" className="fc-sb-frame-acts" data-card={p.designCard.id}><DesignApproval key={`design:${p.designCard.id}`} ctx={p.ui.ctx} card={p.designCard} state={p.designState} /></div> : null,
        ...view.callouts.map(co => framingCallout(co, p.ui.ctx)),
        stageLedger(view, p.ui),
        view.arena && p.arena ? <ArenaLedger key={`arena:${view.arena.arenaId}`} view={view.arena} arena={p.arena} ui={p.ui} /> : null
      ]}
    </div>
  return <div className="fc-sb-frame" data-open={String(!view.folded)} data-attn={p.designState === 'awaiting' && p.designCard ? 'true' : undefined}>
    {[view.foldable ? foldToggle(view, splitSharedCards(p.part.sharedCards, p.arena).framing.length, p.open, bodyId, p.onToggle) : null, body]}
  </div>
}
