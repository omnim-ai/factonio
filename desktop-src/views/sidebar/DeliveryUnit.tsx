import type { PluginContext } from '@hermes/plugin-sdk'
import { Icon, SbIcon, Spinner } from '../../components/Icons'
import { sep } from '../../components/PrLink'
import { domToken } from '../../pure/barrier'
import type { computeWorkstreamArenas, computeWorkstreamPanels } from '../../pure/panels'
import { flowHasRunningNode, spotlightCardTitle, statusBucket, unitAria } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import { ArenaStrip } from './ArenaStrip'
import { PanelStrip } from './PanelStrip'
import { RoundHistoryGroup } from './RoundHistoryGroup'
import type { RenderCard } from './RoundHistoryGroup'
import { UnitPipeline } from './UnitPipeline'

type UnitModel = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type UnitRound = UnitModel['rounds'][number]
type UnitPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type UnitArena = ReturnType<typeof computeWorkstreamArenas>[number]

/** The slice of the sidebar state a delivery unit reads. */
export interface UnitUi {
  ctx: PluginContext
  tenant: string
  wsCards: Card[]
  cardOpen: Readonly<Record<string, boolean>>
}

// An expanded running unit shows a calm dot: its flow chart's active node is the one live spinner.
function unitStatusIcon(unit: UnitModel, open = false) {
  if (unit.state === 'running') return open && flowHasRunningNode(unit.flow) ? <span className="fc-sb-rdot" aria-hidden="true" /> : <Spinner />
  if (unit.state === 'merged') return <SbIcon name="merge" className="fc-sb-i--ok" />
  if (unit.state === 'done') return <SbIcon name="check" className="fc-sb-i--ok" />
  if (unit.state === 'attention') return <SbIcon name="x" className="fc-sb-i--bad" />
  if (unit.state === 'needs_input') return <span className="fc-sb-adot" aria-hidden="true" />
  if (unit.state === 'human') return <span className="fc-sb-idot" aria-hidden="true" />
  return null
}

function unitRef(unit: UnitModel) {
  if (unit.kind === 'pr') return <span className="fc-sb-unit-ref">{`#${unit.number}`}</span>
  const text = unit.kind === 'local' ? unit.branch : unit.kind === 'card' ? 'pre-PR' : 'unlinked'
  return <span className="fc-sb-branch" title={text ?? undefined}>{text}</span>
}

// Spotlight holds only the current round's open work; earlier rounds, finished or not, fold into history.
function unitCardSplit(unit: UnitModel, current: UnitRound | undefined, wsCards: Card[], isHuman: (c: Card) => boolean) {
  const vis = new Set(unit.visible)
  const currentCards = new Set(current?.cards || [])
  const spot = unit.cards.filter((c: Card) => vis.has(c) && currentCards.has(c) && (statusBucket(c, wsCards) !== 'done' || isHuman(c)))
  const spotIds = new Set(spot.map((c: Card) => c.id))
  const hist = unit.cards.filter((c: Card) => vis.has(c) && !spotIds.has(c.id))
  return { spot, hist }
}

// The unit's panel strip shows only while one of its lanes belongs to the current round.
function currentRoundPanel(panel: UnitPanel | null, current: UnitRound | undefined) {
  return panel && panel.lanes.some((l) => current?.cards.some((c: Card) => c.id === l.cardId)) ? panel : null
}

export function DeliveryUnit({ wsKey, unit, ui, open, onToggle, histOpen, onHist, renderCard, isHuman, panel, arena }: { wsKey: string; unit: UnitModel; ui: UnitUi; open: boolean; onToggle: () => void; histOpen: boolean; onHist: () => void; renderCard: RenderCard; isHuman: (c: Card) => boolean; panel: UnitPanel | null; arena: UnitArena | null }) {
  const bodyId = `fc-sb-unit-${domToken(wsKey)}-${domToken(unit.key)}`
  const current = unit.rounds[unit.rounds.length - 1]
  const roundOf = new Map<string, number>(unit.rounds.flatMap((r: UnitRound) => r.cards.map((c: Card): [string, number] => [c.id, r.index])))
  const { spot, hist } = unitCardSplit(unit, current, ui.wsCards, isHuman)
  const showPanel = currentRoundPanel(panel, current)
  const head = <button type="button" className="fc-sb-unit-head" data-action="toggle-unit" aria-expanded={open ? 'true' : 'false'} aria-controls={bodyId} aria-label={unitAria(unit)} title={unitAria(unit)} onClick={onToggle}>
    <Icon key="c" name="chev" className="fc-sb-chev" />
    <span key="i" className="fc-sb-unit-ico">{unitStatusIcon(unit, open)}</span>
    <span key="r" className="fc-sb-unit-refwrap">{unitRef(unit)}</span>
    {!open ? sep('s') : null}
    <span key="t" className="fc-sb-unit-title">{unit.title}</span>
    <span key="b" className="fc-sb-badge" data-tone={unit.tone}>{unit.badge}</span>
  </button>
  return <div className="fc-sb-unit" data-unit={unit.key} data-kind={unit.kind} data-state={unit.state} data-open={String(open)}>
    {head}
    {open
        ? <div key="body" className="fc-sb-unit-body" id={bodyId}>
          <UnitPipeline key="flow" flow={unit.flow} checks={unit.checks} />
          {spot.length || showPanel || arena
                ? <div key="spot" className="fc-sb-spot">
                  {[
                      ...spot.map((c: Card) => renderCard(c, roundOf.get(c.id) ?? 0, { calmRunning: true, hidePhaseTag: true, titleOverride: spotlightCardTitle(c, unit, spot) })),
                      arena ? <ArenaStrip key={`arena:${arena.arena_id}`} ctx={ui.ctx} arena={arena} /> : null,
                      showPanel ? <PanelStrip key={`panel:${showPanel.id}`} ctx={ui.ctx} panel={showPanel} tenant={ui.tenant} /> : null
                    ]}
                </div>
                : null}
          {hist.length ? <RoundHistoryGroup key="hist" wsKey={wsKey} unit={unit} cards={hist} open={histOpen} onToggle={onHist} renderCard={renderCard} cardOpen={ui.cardOpen} /> : null}
        </div>
        : null}
  </div>
}
