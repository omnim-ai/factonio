import type { MouseEvent, ReactElement } from 'react'
import { CardDuration } from '../../components/CardTimer'
import { Icon, SbIcon } from '../../components/Icons'
import { barrierStr, domToken, stripTag } from '../../pure/barrier'
import { HIST_KIND, HIST_NAME } from '../../pure/constants'
import { newestFirst } from '../../pure/panels'
import { isCardRunning, startedDurationSeconds } from '../../pure/cardTimers'
import { normalizeWirePhase, plural, verdictTone } from '../../pure/formatters'
import { verdictLabel } from '../../pure/sidebar'
import { isSupersededVerdict } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'

type HistoryUnit = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type HistoryRound = HistoryUnit['rounds'][number]

/** Spotlight rows pass these; framing and history rows pass none. */
export interface SpotlightOpts {
  calmRunning?: boolean
  hidePhaseTag?: boolean
  titleOverride?: string | null
  hidePrLink?: boolean
  /** An owner countersign covers the card: its findings render calm and muted. */
  settled?: boolean
}

/** Renders one card row; `toggle` flips that card's open state. */
export type RenderCard = ((c: Card, round: number, spot?: SpotlightOpts) => ReactElement) & { toggle: (id: string) => void }

// A title the barrier withholds falls back to the phase name, never to an empty row.
function histRowTitle(c: Card) {
  return barrierStr(stripTag(c.title)) || HIST_NAME[normalizeWirePhase(c.phase)] || 'Card'
}

function histRowLabel(c: Card, title: string, verdict: string | null, sup: boolean) {
  return `${HIST_KIND[normalizeWirePhase(c.phase)] || barrierStr(c.phase) || 'CARD'} · ${title}${verdict ? ` · ${verdict}` : ''}${sup ? ' · superseded' : ''}. Show details`
}

function HistRow({ card: c, unitCards, onOpen, anchorMs }: { card: Card; unitCards: Card[]; onOpen: () => void; anchorMs: number | null }) {
  const sup = isSupersededVerdict(c, unitCards)
  const tone = verdictTone(c.verdict)
  const title = histRowTitle(c)
  const verdict = c.verdict ? barrierStr(String(c.verdict)) : null
  return <li className="fc-sb-hrow" data-id={c.id} data-superseded={sup ? 'true' : undefined}>
    <button type="button" className="fc-sb-hrow-btn" data-action="open-history-card" aria-expanded="false" aria-label={histRowLabel(c, title, verdict, sup)} title={title} onClick={(e: MouseEvent) => { e?.stopPropagation?.(); onOpen() }}>
      {sup ? <SbIcon key="i" name="x" className="fc-sb-i--sup" /> : <span key="i" className="fc-sb-dot" data-status={c.status} />}
      <span key="k" className="fc-sb-k">{HIST_KIND[normalizeWirePhase(c.phase)] || 'CARD'}</span>
      {verdict ? <span key="v" className="fc-sb-tag" data-tone={tone === 'warn' ? 'warn' : tone || undefined} data-verdict={verdict}>{verdictLabel(verdict)}</span> : null}
      <span key="t" className="t">{title}</span>
      <CardDuration key="d" baseSeconds={startedDurationSeconds(c.status, c.active_duration_seconds, c.elapsed_seconds)} running={isCardRunning(c)} anchorMs={anchorMs} className="fc-sb-dur" fallback="—" />
    </button>
  </li>
}

export function RoundHistoryGroup({ wsKey, unit, cards, open, onToggle, renderCard, cardOpen, cardAnchorMs = null }: { wsKey: string; unit: HistoryUnit; cards: Card[]; open: boolean; onToggle: () => void; renderCard: RenderCard; cardOpen: Readonly<Record<string, boolean>>; cardAnchorMs?: number | null }) {
  const listId = `fc-sb-hist-${domToken(wsKey)}-${domToken(unit.key)}`
  const ids = new Set(cards.map((c) => c.id))
  const last = unit.rounds.length - 1
  // Newest round first, newest card first inside each round; `r.index` / `r.label` keep the chronology.
  const groups = [...unit.rounds].reverse().map((r: HistoryRound) => ({ r, cs: r.cards.filter((c: Card) => ids.has(c.id)).sort(newestFirst) })).filter((g: { r: HistoryRound; cs: Card[] }) => g.cs.length)
  const what = unit.fixRounds ? plural(unit.fixRounds, 'retry', 'retries') : 'first pass'
  return <div className="fc-sb-hist" data-open={String(open)}>
    <button key="t" type="button" className="fc-sb-hist-toggle" data-action="toggle-history" aria-expanded={open ? 'true' : 'false'} aria-controls={listId} onClick={(e: MouseEvent) => { e?.stopPropagation?.(); onToggle() }}>
      <Icon key="c" name="chev" className="fc-sb-chev" />
      {`Round history · ${what}`}
    </button>
    {open
        ? <div key="l" className="fc-sb-hist-list" id={listId}>
          {groups.map(({ r, cs }: { r: HistoryRound; cs: Card[] }) => <div key={`r${r.index}`} className="fc-sb-rgroup" data-round={String(r.index)}>
              <h4 key="h">{r.index === last && unit.fixRounds ? `${r.label} · current` : r.label}</h4>
              <ol key="o">
                {cs.map((c: Card) => (cardOpen[c.id] ? <li key={c.id} className="fc-sb-hcard">{renderCard(c, r.index)}</li> : <HistRow key={c.id} card={c} unitCards={unit.cards} onOpen={() => renderCard.toggle(c.id)} anchorMs={cardAnchorMs} />))}
              </ol>
            </div>)}
        </div>
        : null}
  </div>
}
