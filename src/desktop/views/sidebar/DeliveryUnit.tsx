import { useEffect, useRef, useState } from '../../api/runtime'
import { GitIcon, Icon } from '../../components/Icons'
import { arrayOr, domToken, needsInput } from '../../pure/barrier'
import { cardPrimaryTimer } from '../../pure/cardTimers'
import type { CardTimerTarget } from '../../pure/cardTimers'
import { isGateUrgent, isLegacyGateMeta, refreshFailure, refreshGatePath, resolveUnitMergeGate, shouldApplyRefreshResponse, unitChangeRef } from '../../pure/ci'
import type { RefreshPin } from '../../pure/ci'
import { canonicalRepoKey, localChecksView } from '../../pure/checks'
import { countersignRequest } from '../../pure/countersignRequest'
import { restErrorParts } from '../../pure/repos'
import type { computeWorkstreamArenas, computeWorkstreamPanels } from '../../pure/panels'
import { cardsOfStage, defaultUnitStage, flowUrgentPhases, isUnitStage, unitGitKind, unitGitTone } from '../../pure/sidebar'
import type { UnitStage } from '../../pure/sidebar'
import { collapsedUnitAttentionSubtitle, unitAttentionFallbacks, unitDisplayTitle, unitGateSummary, unitPanelAttentionSummaries } from '../../pure/summaries'
import type { AttentionSubtitle } from '../../pure/summaries'
import { isAttention, unitAria, withUnitGate } from '../../pure/workstreams'
import type { partitionWorkstreamUnits } from '../../pure/workstreams'
import type { Card, RefreshGateResponse, UnitMergeGate } from '../../types/domain'
import { AttentionSubtitleLine } from './InitiativeHeader'
import type { RenderCard } from './RoundHistoryGroup'
import { UnitDetail } from './UnitDetail'
import type { GateRefreshUi, UnitUi } from './UnitDetail'
import { UnitPipeline } from './UnitPipeline'

type UnitModel = ReturnType<typeof partitionWorkstreamUnits>['units'][number]
type UnitRound = UnitModel['rounds'][number]
type UnitPanel = ReturnType<typeof computeWorkstreamPanels>[number]
type UnitArena = ReturnType<typeof computeWorkstreamArenas>[number]

export type { UnitUi } from './UnitDetail'

export function unitRefText(unit: UnitModel) {
  if (unit.kind === 'pr') return unitChangeRef(unit)
  if (unit.kind === 'local') return unit.branch || 'local branch'
  return unit.kind === 'card' ? 'pre-PR' : 'unlinked'
}

// Folded rows read `<git> ref · title` on one line; an expanded header at <= 380px stacks a 2-line
// title over the Git icon + ref (CSS container query), wider panes keep it compact on one line.
// An untitled unit shows its ref once. A ready human-readable name replaces the title (the raw
// title stays in the tooltip).
function unitHead(unit: UnitModel, open: boolean, bodyId: string, onToggle: () => void, name: string | null, subId: string | null) {
  const ref = unitRefText(unit)
  const title = name || unit.title
  const tip = name && unit.title ? `${unitAria(unit)} · ${unit.title}` : unitAria(unit)
  return <button type="button" className="fc-sb-unit-head" data-action="toggle-unit" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? bodyId : undefined} aria-describedby={subId || undefined} aria-label={unitAria(unit)} title={tip} onClick={onToggle}>
    <Icon key="c" name="chev" className="fc-sb-chev" />
    <span key="m" className="fc-sb-unit-main">
      {title ? <span key="t" className="fc-sb-unit-title" data-human-name={name ? 'true' : undefined}>{title}</span> : null}
      <span key="r" className="fc-sb-unit-refrow">
        <GitIcon key="g" kind={unitGitKind(unit)} tone={unitGitTone(unit.tone)} />
        <span key="r" className={unit.kind === 'pr' ? 'fc-sb-unit-ref' : 'fc-sb-unit-ref fc-sb-branch'} title={ref}>{ref}</span>
      </span>
    </span>
    <span key="b" className="fc-sb-badge" data-tone={unit.tone}>{unit.badge}</span>
  </button>
}

const inRound = (panel: UnitPanel, ids: ReadonlySet<string>) => panel.lanes.some(l => ids.has(l.cardId))

// The unit's panel shows only while one of its lanes belongs to the current round.
function currentRoundPanel(panel: UnitPanel | null, ids: ReadonlySet<string>) {
  return panel && inRound(panel, ids) ? panel : null
}

// Code and Behavior Check may each have their own Verification Panel: the spine reads every current one.
const currentRoundLanes = (panels: readonly UnitPanel[], ids: ReadonlySet<string>) => panels.filter(x => inRound(x, ids)).flatMap(x => x.lanes)

function latestTimer(cards: readonly Card[], stage: UnitStage): CardTimerTarget | null {
  const of = cardsOfStage(cards, stage)
  return cardPrimaryTimer(of[of.length - 1])
}

// An explicit choice (including '' for closed) wins; otherwise the stage that needs the user (a card
// asking for input or rejected, or a rejected / blocked spine node such as a panel reject) opens.
// A merged unit is settled: nothing auto-opens, though every stage stays inspectable on click.
function selectedStage(choice: string | undefined, unit: UnitModel, current: readonly Card[], wsCards: Card[], gate: UnitMergeGate | null): UnitStage | '' {
  if (choice !== undefined) return isUnitStage(choice) ? choice : ''
  if (unit.merged) return ''
  const urgent = current.filter((c: Card) => needsInput(c) || isAttention(c, wsCards)).map((c: Card) => c.phase)
  return defaultUnitStage([...urgent, ...flowUrgentPhases(unit.flow)], unit.checks ? localChecksView(unit.checks).status : null, unit.publishReady, isGateUrgent(gate))
}

type RefreshState = Pick<GateRefreshUi, 'busy' | 'error'>

interface GateRefresh {
  gate: UnitMergeGate | null
  refresh: GateRefreshUi | null
}

interface RefreshResult {
  snap: unknown
  error: RefreshState['error']
}

// One `POST /changes/{slug}/{change_id}/refresh-gate`: a 502 still carries its error snapshot; 404 / 405 (an older
// gateway) read calmly as unavailable; 5xx and network errors read as failed.
async function postRefresh(ui: UnitUi, slug: string, gate: UnitMergeGate): Promise<RefreshResult> {
  try {
    const res = await ui.ctx.rest<RefreshGateResponse>(refreshGatePath(slug, gate.changeId), { method: 'POST', body: gate.head ? { expected_head_sha: gate.head } : {} })
    return { snap: res?.snapshot ?? null, error: null }
  } catch (err) {
    const { status, body } = restErrorParts(err)
    const failure = refreshFailure(status >= 100 ? status : null, body)
    return { snap: failure.snapshot, error: failure.snapshot ? null : failure.error }
  }
}

// The live Merge Gate with a manual Refresh applied: single-flight per Unit, and a response is applied only while it
// is the newest request and the Unit's head and Build generation are unchanged (out-of-order responses drop).
function useGateRefresh(ui: UnitUi, unit: UnitModel): GateRefresh {
  const [override, setOverride] = useState<unknown>(null)
  const [state, setState] = useState<RefreshState>({ busy: false, error: null })
  const epochRef = useRef(0)
  const inFlightRef = useRef(false)
  const pinRef = useRef<RefreshPin | null>(null)
  const base = unit.mergeGate ?? null
  // The newer of the Refresh and the poll wins by `checked_at` (ties: the Refresh): a settled Refresh clears the open
  // card, and a later open poll restores it.
  const gate = base && override ? resolveUnitMergeGate(unit, [override, ...arrayOr(ui.meta?.change_gates)], isLegacyGateMeta(ui.meta)) : base
  const pin = gate ? { head: gate.head, buildAt: gate.buildAt, checkedAt: gate.checkedAt } : null
  useEffect(() => { pinRef.current = pin ? { ...pin, epoch: epochRef.current } : null })
  if (!gate) return { gate: null, refresh: null }
  const slug = gate.repoSlug ?? canonicalRepoKey(unit.repo)
  const onRefresh = async () => {
    if (inFlightRef.current || !pin || !slug) return
    inFlightRef.current = true
    epochRef.current += 1
    const sent: RefreshPin = { ...pin, epoch: epochRef.current }
    setState({ busy: true, error: null })
    const { snap, error } = await postRefresh(ui, slug, gate)
    inFlightRef.current = false
    const now = pinRef.current ? { ...pinRef.current, epoch: epochRef.current } : null
    if (now && shouldApplyRefreshResponse(sent, now, snap)) setOverride(snap)
    setState({ busy: false, error })
  }
  return { gate, refresh: { ...state, onRefresh: () => void onRefresh() } }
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
  /** Every active governing panel of the unit (Code and Behavior Check each may have one). */
  activePanels: readonly UnitPanel[]
  arena: UnitArena | null
  stage: string | undefined
  onStage: (stage: UnitStage | '') => void
}

// A Refresh from an auto-opened gate detail pins the selection, so the detail never closes as the gate turns calm.
function pinGateOnRefresh(p: DeliveryUnitProps, r: GateRefreshUi | null): GateRefreshUi | null {
  return r && p.stage === undefined ? { ...r, onRefresh: () => { p.onStage('gate'); r.onRefresh() } } : r
}

function unitBody(p: DeliveryUnitProps, bodyId: string, live: GateRefresh) {
  const { unit, ui } = p
  const current = unit.rounds[unit.rounds.length - 1]
  const currentCards = current?.cards || []
  const currentIds = new Set(currentCards.map((c: Card) => c.id))
  const hist = unit.cards.filter((c: Card) => !currentIds.has(c.id))
  const panel = currentRoundPanel(p.panel, currentIds)
  const sel = selectedStage(p.stage, unit, currentCards, ui.wsCards, live.gate)
  const detailId = `${bodyId}-detail`
  const pick = (s: UnitStage) => p.onStage(sel === s ? '' : s)
  const roundOf = new Map<string, number>(unit.rounds.flatMap((r: UnitRound) => r.cards.map((c: Card): [string, number] => [c.id, r.index])))
  const durations = { build: latestTimer(currentCards, 'build'), code: latestTimer(currentCards, 'code'), behavior: latestTimer(currentCards, 'behavior') }
  const args = { wsKey: p.wsKey, unit, ui, current: currentCards, hist, roundOf, panel, arena: p.arena, renderCard: p.renderCard, histOpen: p.histOpen, onHist: p.onHist, gate: live.gate, refresh: pinGateOnRefresh(p, live.refresh), csRequest: countersignRequest(unit, p.activePanels, ui.workstream), pin: p.stage === undefined ? (s: UnitStage) => p.onStage(s) : undefined }
  // The detail popover renders inline on the spine, directly beneath its selected stage.
  const detail = sel ? <UnitDetail key="detail" id={detailId} stage={sel} args={args} onSelect={p.onStage} /> : null
  return <div key="body" className="fc-sb-unit-body" id={bodyId}>
    <UnitPipeline key="spine" flow={unit.flow} checks={unit.checks} lanes={currentRoundLanes(p.activePanels, currentIds)} currentCards={currentCards} durations={durations} git={unitGitKind(unit)} sel={sel} detailId={detailId} onSelect={pick} detail={detail} nowMs={ui.nowMs} cardAnchorMs={ui.cardAnchorMs} gate={live.gate} />
  </div>
}

// Attention-only collapsed subtitle: ready summaries first, else the raw block reason / error, the Merge Gate
// (CI failed / forge unreachable), a panel dissent lead or the Mechanical Verification lead.
function unitSubtitle(p: DeliveryUnitProps): AttentionSubtitle | null {
  const meta = p.ui.meta
  return collapsedUnitAttentionSubtitle({
    open: p.open,
    unit: p.unit,
    wsCards: p.ui.wsCards,
    panelSummaries: unitPanelAttentionSummaries(meta?.panel_summaries, p.activePanels, p.unit),
    gateSummary: unitGateSummary(meta?.gate_summaries, p.unit),
    gate: p.unit.mergeGate ?? null,
    fallbacks: unitAttentionFallbacks(p.activePanels, p.unit)
  })
}

export function DeliveryUnit(props: DeliveryUnitProps) {
  const live = useGateRefresh(props.ui, props.unit)
  // One effective Unit: a manual Refresh re-derives the header badge, subtitle and completion with the pipeline.
  const p = live.gate === (props.unit.mergeGate ?? null) ? props : { ...props, unit: withUnitGate(props.unit, live.gate) }
  const { unit, open } = p
  const bodyId = `fc-sb-unit-${domToken(p.wsKey)}-${domToken(unit.key)}`
  const sub = unitSubtitle(p)
  const subId = sub ? `${bodyId}-attn` : null
  return <div className="fc-sb-unit" data-unit={unit.key} data-kind={unit.kind} data-state={unit.state} data-open={String(open)}>
    {unitHead(unit, open, bodyId, p.onToggle, unitDisplayTitle(unit, p.ui.meta?.unit_names), subId)}
    {sub && subId ? <AttentionSubtitleLine key="attn" id={subId} sub={sub} onToggle={p.onToggle} /> : null}
    {open ? unitBody(p, bodyId, live) : null}
  </div>
}
