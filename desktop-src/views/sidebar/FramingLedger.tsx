import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent, MouseEvent } from 'react'
import type { sidebarTrail } from '../../api/queries'
import { CardRowDuration } from '../../components/CardTimer'
import { ReevalButton, ReevalMessage } from '../../components/DiagStrip'
import { Icon } from '../../components/Icons'
import { domSafe } from '../../pure/barrier'
import type { ArenaLedgerView, FramingLedgerRow } from '../../pure/framing'
import type { computeWorkstreamArenas, workstreamMode } from '../../pure/panels'
import { CardDrawer } from './CardDrawer'
import { arenaStripLabel, useArenaRecheck } from './ArenaStrip'

type LedgerArena = ReturnType<typeof computeWorkstreamArenas>[number]

/** What every ledger row's inline Card Drawer reads. */
export interface LedgerUi {
  ctx: PluginContext
  cardOpen: Readonly<Record<string, boolean>>
  toggleCard: (id: string) => void
  trail: ReturnType<typeof sidebarTrail> | null
  mode: ReturnType<typeof workstreamMode>
  onReport: (() => void) | null
  cardAnchorMs: number | null
}

const sweep = () => <span key="sw" className="fc-vf-sweep-wrap" aria-hidden="true"><span className="fc-vf-sweep" /></span>

function rowCells(row: FramingLedgerRow, anchorMs: number | null) {
  return [
    <span key="d" className="fc-sb-sdot" aria-hidden="true" />,
    row.role === 'judge' ? <span key="r" className="fc-sb-lg-role">{'judge'}</span> : null,
    row.sameVendor ? <span key="sv" className="fc-sb-lg-same" title="Same vendor as a candidate" aria-label="same vendor as a candidate"><Icon name="attention" size={10} /></span> : null,
    <span key="n" className="fc-sb-lg-name" data-mono={row.role === 'stage' ? undefined : 'true'}>{row.label}</span>,
    <span key="m" className="fc-sb-lg-model">{row.model ?? ''}</span>,
    <CardRowDuration key="t" card={row.card} anchorMs={anchorMs} note={row.note} />
  ]
}

// One 1-line ledger row; clicking it (or Enter / Space) toggles its Card Drawer underneath, Escape closes it.
export function LedgerRow({ row, ui, arena }: { row: FramingLedgerRow; ui: LedgerUi; arena: LedgerArena | null }) {
  const c = row.card
  const open = !!c && !!ui.cardOpen[c.id]
  const drawerId = `fc-sb-card-${domSafe(row.key)}`
  const running = row.tone === 'run'
  const cells = rowCells(row, ui.cardAnchorMs)
  return <article className="fc-sb-lg-item" data-id={c?.id} data-role={row.role} data-open={String(open)} onKeyDown={(e: KeyboardEvent) => {
      if (e?.key === 'Escape' && open && c) {
        e.stopPropagation?.()
        ui.toggleCard(c.id)
      }
    }}>
    {c
      ? <button key="row" type="button" className="fc-sb-lg-row" data-action="toggle-card" data-tone={row.tone} aria-expanded={open ? 'true' : 'false'} aria-controls={open ? drawerId : undefined} title={row.title} onClick={(e: MouseEvent) => { e?.stopPropagation?.(); ui.toggleCard(c.id) }}>
        {[...cells, <Icon key="c" name="chev" className="fc-sb-chev" />, running ? sweep() : null]}
      </button>
      : <div key="row" className="fc-sb-lg-row" data-tone={row.tone} title={row.title}>{cells}</div>}
    {open && c ? <CardDrawer key="drawer" ctx={ui.ctx} card={c} id={drawerId} trail={ui.trail} panel={null} mode={ui.mode} arena={arena} publish={null} onReport={ui.onReport} cardAnchorMs={ui.cardAnchorMs} /> : null}
  </article>
}

// The unified Arena ledger card: `<Target> · Arena`, status pill and Re-check, candidates, a dashed divider, the judge.
export function ArenaLedger({ view, arena, ui }: { view: ArenaLedgerView; arena: LedgerArena; ui: LedgerUi }) {
  const { action, reeval, canEval } = useArenaRecheck(ui.ctx, arena)
  const rows = view.judge ? [...view.candidates, view.judge] : view.candidates
  return <div className="fc-sb-ledger fc-sb-arena-ledger" role="group" aria-label={arenaStripLabel(arena)} data-arena={view.arenaId} data-status={arena.status || (arena.legacy ? 'legacy' : '')} data-tone={view.tone ?? undefined}>
    <div key="h" className="fc-sb-ledger-head">
      <span key="t" className="fc-sb-ledger-title" title={view.topic ? `Arena · ${view.topic}` : 'Arena'}>{view.title}</span>
      <span key="p" className="fc-sb-lpill" data-tone={view.pill.tone} title={view.pill.title}>{view.pill.text}</span>
      {canEval ? <ReevalButton key="re" label="arena" state={action} onRun={reeval} ghost /> : null}
    </div>
    {canEval ? <ReevalMessage key="msg" state={action} onRun={reeval} what="arena" /> : null}
    {rows.map(r => <LedgerRow key={r.key} row={r} ui={ui} arena={arena} />)}
  </div>
}
