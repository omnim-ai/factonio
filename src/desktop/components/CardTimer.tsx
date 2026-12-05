// Leaf optimistic duration timers: only these components re-render on the shared 1s card clock,
// so ticking never re-renders the sidebar containers that mount them.
import { useCardClock } from '../api/clock'
import { cardDurationText, cardRowDurationView, shouldTickCard, shouldTickCardRow } from '../pure/cardTimers'
import type { Card } from '../types/domain'

export interface CardDurationProps {
  baseSeconds: unknown
  running: boolean
  /** The `/cards` snapshot anchor (ms), or null to freeze at the reported duration. */
  anchorMs: number | null
  /** Wraps the text in a `<span>` with this class; without one the bare text renders. */
  className?: string
  /** Rendered (bare or wrapped) when the duration is missing or invalid; null renders nothing. */
  fallback?: string | null
}

export function CardDuration({ baseSeconds, running, anchorMs, className, fallback = null }: CardDurationProps) {
  const nowMs = useCardClock(shouldTickCard(running, baseSeconds, anchorMs))
  const text = cardDurationText(baseSeconds, running, anchorMs, nowMs) ?? fallback
  if (text === null) return null
  return className ? <span className={className}>{text}</span> : text
}

// `note` (a ledger row's `waiting` / `held` / `failed`) replaces the text; the tooltip keeps `Active … · Wall …`.
export function CardRowDuration({ card, anchorMs, note = null }: { card: Pick<Card, 'status' | 'active_duration_seconds' | 'elapsed_seconds'> | null; anchorMs: number | null; note?: string | null }) {
  const nowMs = useCardClock(shouldTickCardRow(card, anchorMs))
  const view = cardRowDurationView(card, anchorMs, nowMs)
  return <span className="fc-sb-dur" title={view.title} data-note={note ? 'true' : undefined}>{note ?? view.text}</span>
}
