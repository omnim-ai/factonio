// Live Define / Design framing in a rail workstream: every running framing card with the stock spinner, its ticking
// active time and vendor / model chip; each Arena with its served candidate count; the workstream-level need (a
// design awaiting approval) as "<Kind> in Inbox ↗". Served fields only.
import { pageHref } from '../../api/routes'
import { Badge } from '../../components/Badge'
import { Glyph } from '../../components/Glyph'
import { plural } from '../../pure/formatters'
import { phaseWord } from '../../pure/unitView'
import type { ArenaV2, CardV2, InboxItemV2, TaxonomyResponse, WorkstreamDetailResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import { CardTime, VendorChip } from '../workstreams/Rounds'
import { NavLink } from './NavLink'
import { kindLabel } from './railData'

type Detail = Pick<WorkstreamDetailResponse, 'framing_cards' | 'arenas'>

const runningCards = (detail: Detail | undefined): CardV2[] => (detail?.framing_cards ?? []).filter(c => c.status === 'running')

/** True while Define or Design runs (served framing, or a running served framing card). */
export const framingRunning = (ws: WorkstreamSummaryV2, detail: Detail | undefined): boolean =>
  ws.framing.define === 'running' || ws.framing.design === 'running' || runningCards(detail).length > 0

function FramingCard({ card, taxonomy }: { card: CardV2; taxonomy: TaxonomyResponse | null }) {
  return <li className="fc2-ln" data-id={card.id} data-phase={card.phase ?? undefined}>
    <span key="g" className="fc2-tone" data-tone="info"><Glyph kind="spin" label="Running" /></span>
    <span key="t" className="fc2-ln-model">{`${phaseWord(card.phase ?? '', taxonomy?.card_phases)} · ${card.title}`}</span>
    <VendorChip key="v" vendor={card.vendor} model={card.model_short} />
    <CardTime key="time" active={card.active_seconds} anchor={card.anchor_epoch_ms} />
  </li>
}

const ArenaLine = ({ arena }: { arena: ArenaV2 }) => <p className="fc2-facts" data-arena={arena.arena_id}>
  <span key="k">{'Arena'}</span>
  <span key="t">{arena.title ?? arena.target}</span>
  <span key="n">{plural(arena.candidate_count, 'candidate', 'candidates')}</span>
</p>

interface FramingProps {
  detail: Detail | undefined
  /** The workstream-level inbox item (no unit key), if the session inbox serves one. */
  item: InboxItemV2 | undefined
  taxonomy: TaxonomyResponse | null
}

export function FramingRows({ detail, item, taxonomy }: FramingProps) {
  const cards = runningCards(detail)
  const arenas = detail?.arenas ?? []
  const need = item?.needs_you === true ? item : null
  return [
    cards.length > 0 ? <ul key="c" className="fc2-lanes-l fc2-rws-live" aria-label="Framing in progress">{cards.map(c => <FramingCard key={c.id} card={c} taxonomy={taxonomy} />)}</ul> : null,
    arenas.length > 0 ? <div key="a" className="fc2-rws-live">{arenas.map(a => <ArenaLine key={a.arena_id} arena={a} />)}</div> : null,
    need === null ? null : <p key="n" className="fc2-rws-need">
      <Badge key="b" tone="warn">{kindLabel(taxonomy, need.kind)}</Badge>
      <NavLink key="l" href={pageHref({ tab: 'inbox', item: need.id })}>{`${kindLabel(taxonomy, need.kind)} in Inbox`}</NavLink>
    </p>,
  ]
}
