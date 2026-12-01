import { GitIcon, Icon } from '../../components/Icons'
import { domToken, needsInput } from '../../pure/barrier'
import { fmtDur } from '../../pure/formatters'
import type { computeWorkstreamArenas, computeWorkstreamPanels } from '../../pure/panels'
import { defaultUnitStage, flowUrgentPhases, isUnitStage, unitGitKind, unitGitTone } from '../../pure/sidebar'
import type { UnitStage } from '../../pure/sidebar'
import { isAttention, unitAria } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card } from '../../types/domain'
import type { RenderCard } from './RoundHistoryGroup'
import { UnitDetail } from './UnitDetail'
import type { UnitUi } from './UnitDetail'
import { UnitPipeline } from './UnitPipeline'

type UnitModel = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type UnitRound = UnitModel['rounds'][number]
type UnitPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type UnitArena = ReturnType<typeof computeWorkstreamArenas>[number]

export type { UnitUi } from './UnitDetail'

export function unitRefText(unit: UnitModel) {
  if (unit.kind === 'pr') return `#${unit.number}`
  if (unit.kind === 'local') return unit.branch || 'local branch'
  return unit.kind === 'card' ? 'pre-PR' : 'unlinked'
}

// Folded rows read `<git> ref · title` on one line; an expanded header at <= 380px stacks a 2-line
// title over the Git icon + ref (CSS container query), wider panes keep it compact on one line.
// An untitled unit shows its ref once.
function unitHead(unit: UnitModel, open: boolean, bodyId: string, onToggle: () => void) {
  const ref = unitRefText(unit)
  return <button type="button" className="fc-sb-unit-head" data-action="toggle-unit" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? bodyId : undefined} aria-label={unitAria(unit)} title={unitAria(unit)} onClick={onToggle}>
    <Icon key="c" name="chev" className="fc-sb-chev" />
    <span key="m" className="fc-sb-unit-main">
      {unit.title ? <span key="t" className="fc-sb-unit-title">{unit.title}</span> : null}
      <span key="r" className="fc-sb-unit-refrow">
        <GitIcon key="g" kind={unitGitKind(unit)} tone={unitGitTone(unit.tone)} />
        <span key="r" className={unit.kind === 'pr' ? 'fc-sb-unit-ref' : 'fc-sb-unit-ref fc-sb-branch'} title={ref}>{ref}</span>
      </span>
    </span>
    <span key="b" className="fc-sb-badge" data-tone={unit.tone}>{unit.badge}</span>
  </button>
}

// The unit's panel shows only while one of its lanes belongs to the current round.
function currentRoundPanel(panel: UnitPanel | null, current: UnitRound | undefined) {
  return panel && panel.lanes.some((l) => current?.cards.some((c: Card) => c.id === l.cardId)) ? panel : null
}

function latestDur(cards: readonly Card[], phase: string) {
  const of = cards.filter((x: Card) => x.phase === phase)
  const c = of[of.length - 1]
  const s = c ? c.active_duration_seconds ?? c.elapsed_seconds : null
  return typeof s === 'number' && Number.isFinite(s) ? fmtDur(s) : null
}

// An explicit choice (including '' for closed) wins; otherwise the stage that needs the user (a card
// asking for input or rejected, or a rejected / blocked spine node such as a panel reject) opens.
function selectedStage(choice: string | undefined, unit: UnitModel, current: readonly Card[], wsCards: Card[]): UnitStage | '' {
  if (choice !== undefined) return isUnitStage(choice) ? choice : ''
  const urgent = current.filter((c: Card) => needsInput(c) || isAttention(c, wsCards)).map((c: Card) => c.phase)
  return defaultUnitStage([...urgent, ...flowUrgentPhases(unit.flow)], unit.checks ? unit.flow.checks : null, unit.publishReady)
}

export interface DeliveryUnitProps {
  wsKey: string
  unit: UnitModel
  ui: UnitUi
  open: boolean
  onToggle: () => void
  histOpen: boolean
  onHist: () => void
  renderCard: RenderCard
  panel: UnitPanel | null
  arena: UnitArena | null
  stage: string | undefined
  onStage: (stage: UnitStage | '') => void
}

function unitBody(p: DeliveryUnitProps, bodyId: string) {
  const { unit, ui } = p
  const current = unit.rounds[unit.rounds.length - 1]
  const currentCards = current?.cards || []
  const currentIds = new Set(currentCards.map((c: Card) => c.id))
  const hist = unit.cards.filter((c: Card) => !currentIds.has(c.id))
  const panel = currentRoundPanel(p.panel, current)
  const sel = selectedStage(p.stage, unit, currentCards, ui.wsCards)
  const detailId = `${bodyId}-detail`
  const pick = (s: UnitStage) => p.onStage(sel === s ? '' : s)
  const roundOf = new Map<string, number>(unit.rounds.flatMap((r: UnitRound) => r.cards.map((c: Card): [string, number] => [c.id, r.index])))
  const durations = { build: latestDur(currentCards, 'implement'), code: latestDur(currentCards, 'verify-diff'), behavior: latestDur(currentCards, 'verify-blackbox') }
  const args = { wsKey: p.wsKey, unit, ui, current: currentCards, hist, roundOf, panel, arena: p.arena, renderCard: p.renderCard, histOpen: p.histOpen, onHist: p.onHist }
  // The detail popover renders inline on the spine, directly beneath its selected stage.
  const detail = sel ? <UnitDetail key="detail" id={detailId} stage={sel} args={args} onSelect={p.onStage} /> : null
  return <div key="body" className="fc-sb-unit-body" id={bodyId}>
    <UnitPipeline key="spine" flow={unit.flow} checks={unit.checks} lanes={panel?.lanes || []} durations={durations} git={unitGitKind(unit)} sel={sel} detailId={detailId} onSelect={pick} detail={detail} />
  </div>
}

export function DeliveryUnit(p: DeliveryUnitProps) {
  const { unit, open } = p
  const bodyId = `fc-sb-unit-${domToken(p.wsKey)}-${domToken(unit.key)}`
  return <div className="fc-sb-unit" data-unit={unit.key} data-kind={unit.kind} data-state={unit.state} data-open={String(open)}>
    {unitHead(unit, open, bodyId, p.onToggle)}
    {open ? unitBody(p, bodyId) : null}
  </div>
}
