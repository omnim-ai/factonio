import type { PluginContext } from '@hermes/plugin-sdk'
import type { MouseEvent } from 'react'
import { Icon } from '../../components/Icons'
import { buildFramingView } from '../../pure/framing'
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
  part: FramingPart
  mode: FramingMode
  arena: FramingArena | null
  designCard: Card | null
  designState: string
  wsCards: Card[]
  ui: LedgerUi
}

function framingCallout(co: FramingCallout, ctx: PluginContext) {
  return cardCallout(co, co.key, co.ask ? <span className="fc-sb-callout-acts">{replyButton(ctx, co.ask)}</span> : null)
}

// Investigations head their ledger with `Report ready` (+ `Open report`) or `Report pending`.
function reportHead(view: FramingViewModel, onReport: (() => void) | null) {
  const ready = !!view.report?.ready
  return view.report
    ? <div key="head" className="fc-sb-ledger-head">
      <span key="s" className="fc-sb-step" data-step="report" data-tone={view.report.tone}>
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

// Option A Inline Ledger: approval, callouts, the stage ledger and the unified Arena ledger, flat
// inline above any Delivery Units.
export function InitiativeFramingStrip(p: FramingStripProps) {
  const view = buildFramingView(p.part, p.mode, p.arena, p.wsCards, p.designState === 'awaiting' ? p.designCard : null)
  return <div className="fc-sb-frame" data-attn={p.designState === 'awaiting' && p.designCard ? 'true' : undefined}>
    {[
      p.designCard ? <div key="acts" className="fc-sb-frame-acts" data-card={p.designCard.id}><DesignApproval key={`design:${p.designCard.id}`} ctx={p.ui.ctx} card={p.designCard} state={p.designState} /></div> : null,
      ...view.callouts.map(co => framingCallout(co, p.ui.ctx)),
      stageLedger(view, p.ui),
      view.arena && p.arena ? <ArenaLedger key={`arena:${view.arena.arenaId}`} view={view.arena} arena={p.arena} ui={p.ui} /> : null
    ]}
  </div>
}
