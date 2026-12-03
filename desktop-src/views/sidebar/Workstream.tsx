import type { PluginContext } from '@hermes/plugin-sdk'
import type { sidebarTrail } from '../../api/queries'
import { ARCHIVE_INVALIDATE, invalidateKeys, useAction } from '../../api/queries'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import { domToken } from '../../pure/barrier'
import { BADGED_MODES } from '../../pure/constants'
import { arenaOfCards, computeWorkstreamArenas, computeWorkstreamPanels, newestFirst, panelOfUnit, workstreamMode } from '../../pure/panels'
import { publishEligibility } from '../../pure/publish'
import { designApprovalState } from '../../pure/trail'
import { collapsedWorkstreamHeader, initiativeBadge, spinePartition } from '../../pure/sidebar'
import { collapsedWorkstreamAttentionSubtitle, unitActivePanels, workstreamDisplayName } from '../../pure/summaries'
import { archiveWorkstreamPath, canArchiveWorkstream, initiativeState, isActiveUnit, partitionWorkstreamUnits, sortCards, wsBadge } from '../../pure/workstreams'
import type { groupWorkstreams } from '../../pure/workstreams'
import type { ApiError, Card, CardsPayload, EligiblePublish, TrailDecision } from '../../types/domain'
import { CardRow } from './CardRow'
import { DeliveryUnit } from './DeliveryUnit'
import type { UnitUi } from './DeliveryUnit'
import { InitiativeFramingStrip } from './InitiativeFramingStrip'
import { ArchiveWorkstreamConfirm, InitiativeHeader } from './InitiativeHeader'
import type { ArchiveTrigger } from './InitiativeHeader'
import { PublishModal } from './PublishModal'
import { ReportModal } from './ReportModal'
import type { RenderCard, SpotlightOpts } from './RoundHistoryGroup'
import { TrailStrip } from './TrailStrip'

type OpenMap = Readonly<Record<string, boolean>>
type WorkstreamGroup = ReturnType<typeof groupWorkstreams>[number]
type WsPanels = ReturnType<typeof computeWorkstreamPanels>
type WsArenas = ReturnType<typeof computeWorkstreamArenas>
type WsPart = ReturnType<typeof partitionWorkstreamUnits>
type WsMode = ReturnType<typeof workstreamMode>
type DesignState = ReturnType<typeof designApprovalState>
type WsModal = { kind: 'report' } | { kind: 'publish'; card: Card; publish: EligiblePublish }

/** Sidebar-wide filter, disclosure and data state shared by every workstream. */
export interface SidebarUi {
  status: string
  wsOpen: OpenMap
  setWsOpen: (next: OpenMap) => void
  discOpen: OpenMap
  setDiscOpen: (next: OpenMap) => void
  cardOpen: OpenMap
  setCardOpen: (next: OpenMap) => void
  /** Each unit's selected spine stage (`''` closes its detail strip; absent opens the default). */
  stageOpen: Readonly<Record<string, string>>
  setStageOpen: (next: Readonly<Record<string, string>>) => void
  trail: ReturnType<typeof sidebarTrail>
  trailOpen: OpenMap
  setTrailOpen: (next: OpenMap) => void
  workstreams: CardsPayload['workstreams'] | undefined
  arenas: CardsPayload['arenas'] | undefined
  /** The 1s live-timer clock (ms since epoch) for Mechanical Verification timers. */
  nowMs: number
  /** The `/cards` snapshot anchor (ms) running-card timers tick from; null freezes them. */
  cardAnchorMs: number | null
}

export function workstreamTrail(trail: SidebarUi['trail'], tenant: string) {
  const wsTrail: TrailDecision[] = trail?.status === 'ready' ? trail.byTenant.get(tenant || '') || [] : []
  const trailRows = trail?.status === 'ready' ? wsTrail : null
  return { wsTrail, trailRows }
}

export function workstreamMeta(workstreams: SidebarUi['workstreams'], tenant: string) {
  return workstreams && typeof workstreams === 'object' && !Array.isArray(workstreams) ? workstreams[tenant || ''] : null
}

// The workstream's trail rows, verify panels and delivery-unit partition.
function workstreamParts(ws: WorkstreamGroup, ui: SidebarUi) {
  const { wsTrail, trailRows } = workstreamTrail(ui.trail, ws.tenant)
  const panels = computeWorkstreamPanels(ws.wsCards, wsTrail)
  const part = spinePartition(partitionWorkstreamUnits(ws.wsCards, ws.visible, workstreamMeta(ui.workstreams, ws.tenant), trailRows || wsTrail, panels), ws.wsCards)
  return { wsTrail, trailRows, panels, part }
}

// Only a named investigate workstream opens its read-only report.
function reportOpener(mode: WsMode, tenant: string, open: () => void) {
  return mode.kind === 'investigate' && tenant ? open : null
}

// Cards waiting on a human (publish or design approval) keep their workstream open.
function humanChecks(wsCards: Card[], panels: WsPanels, trailRows: TrailDecision[] | null) {
  const canPublish = (c: Card) => (c.local_target ? !!publishEligibility(c, wsCards, panels).eligible : false)
  const designOf = (c: Card) => (trailRows ? designApprovalState(c, wsCards, trailRows) : null)
  const awaitsDesign = (c: Card) => designOf(c) === 'awaiting'
  const needsHuman = (c: Card) => canPublish(c) || awaitsDesign(c)
  return { canPublish, designOf, awaitsDesign, needsHuman }
}

const wsDefaultOpen = (state: string, humanTurn: boolean) => state !== 'completed' || humanTurn

// A card that starts running closes an untried confirmation; once Archive was attempted the
// strip stays (Confirm disabled) so a 409 refusal survives the refetch until dismissed.
function archiveVisibility(archiveOpen: boolean, canArchive: boolean, archivePinned: boolean) {
  const showArchive = archiveOpen && (canArchive || archivePinned)
  return { showArchive, closeStale: archiveOpen && !showArchive }
}

const archiveErrorOf = (action: ReturnType<typeof useAction>[0]): ApiError | null => (action.status === 'error' ? action.error : null)

function archiveTriggerOf(canArchive: boolean, trigger: ArchiveTrigger): ArchiveTrigger | null {
  return canArchive ? trigger : null
}

function wsSectionProps(ws: WorkstreamGroup, mode: WsMode, humanTurn: boolean, open: boolean, label: string) {
  const badged = !!mode.kind && BADGED_MODES.has(mode.kind)
  const investigate = mode.kind === 'investigate'
  return {
    className: 'fc-sb-ws',
    'data-state': ws.state,
    'data-human': humanTurn ? 'true' : undefined,
    'data-tenant': ws.tenant || '',
    'data-open': String(open),
    'aria-label': `${label} workstream, ${ws.state}${badged ? `, ${mode.kind} mode` : ''}${investigate ? `, read-only, report ${mode.reportExists ? 'ready' : 'pending'}` : ''}`,
    'data-mode': badged ? mode.kind : undefined
  }
}

function wsModalEl(ctx: PluginContext, ws: WorkstreamGroup, modal: WsModal | null, onClose: () => void) {
  return !modal
    ? null
    : modal.kind === 'report'
      ? <ReportModal key="modal" ctx={ctx} tenant={ws.tenant} label={ws.name.slug} onClose={onClose} />
      : <PublishModal key="modal" ctx={ctx} card={modal.card} target={modal.publish.target} verification={modal.publish.verification} onClose={onClose} />
}

const cardPanelOf = (c: Card, panels: WsPanels) => (c.panel_id ? panels.find((p: WsPanels[number]) => p.id === String(c.panel_id)) || null : null)

const cardArenaOf = (c: Card, arenas: WsArenas) => (c.arena_id && c.arena_role ? arenas.find((a: WsArenas[number]) => a.arena_id === String(c.arena_id)) || null : null)

const sharedArenaOf = (arenas: WsArenas, part: WsPart) => arenaOfCards(arenas, new Set(part.sharedCards.map((c: Card) => c.id))) || (part.units.length ? null : arenas[0] || null)

function designAwaitingCard(part: WsPart, trailRows: TrailDecision[] | null, designOf: (c: Card) => DesignState): Card | null {
  return trailRows ? part.sharedCards.filter((c: Card) => designOf(c) === 'awaiting').sort(newestFirst)[0] || null : null
}

/** Everything the open workstream body renders from. */
interface WorkstreamBodyArgs {
  ctx: PluginContext
  ws: WorkstreamGroup
  ui: SidebarUi
  wsKey: string
  bodyId: string
  part: WsPart
  panels: WsPanels
  mode: WsMode
  trailRows: TrailDecision[] | null
  filtering: boolean
  designOf: (c: Card) => DesignState
  needsHuman: (c: Card) => boolean
  onReport: (() => void) | null
  setModal: (modal: WsModal | null) => void
}

// The shared framing strip shows whenever the workstream has framing cards or is an investigation.
function framingStrip(a: WorkstreamBodyArgs, arenas: WsArenas, renderCard: RenderCard, designAwaiting: Card | null, fo: { open: boolean; toggle: () => void }) {
  const { ctx, ws, part, mode } = a
  return part.sharedCards.length || mode.kind === 'investigate'
    ? <InitiativeFramingStrip key="frame" ws={ws} part={part} mode={mode} ctx={ctx} open={fo.open} onToggle={fo.toggle} cards={sortCards(part.sharedCards, ws.wsCards).map((c: Card) => renderCard(c, 0))} arena={sharedArenaOf(arenas, part)} designCard={designAwaiting} designState="awaiting" onReport={a.onReport} />
    : null
}

function workstreamBody(a: WorkstreamBodyArgs) {
  const { ctx, ws, ui, wsKey: key, part, panels, mode, filtering, designOf, needsHuman } = a
  const arenas = computeWorkstreamArenas(ws.tenant, ws.wsCards, ui.arenas)
  const toggleCard = (id: string) => ui.setCardOpen({ ...ui.cardOpen, [id]: !ui.cardOpen[id] })
  const disc = (k: string, dflt: boolean) => {
    const isOpen = ui.discOpen[k] ?? dflt
    return { open: isOpen, toggle: () => ui.setDiscOpen({ ...ui.discOpen, [k]: !isOpen }) }
  }
  const designAwaiting = designAwaitingCard(part, a.trailRows, designOf)
  // Spotlight rows pass { calmRunning, hidePhaseTag, hidePrLink, titleOverride }; framing and history rows pass none.
  const renderCard = (c: Card, round: number, spot: SpotlightOpts = {}) => <CardRow key={c.id} ctx={ctx} card={c} wsCards={ws.wsCards} open={!!ui.cardOpen[c.id]} onToggle={() => toggleCard(c.id)} trail={ui.trail} panel={cardPanelOf(c, panels)} mode={mode} arena={cardArenaOf(c, arenas)} publish={c.local_target ? publishEligibility(c, ws.wsCards, panels) : null} design={c === designAwaiting ? null : designOf(c)} human={needsHuman(c)} round={round} calmRunning={!!spot.calmRunning} hidePhaseTag={!!spot.hidePhaseTag} titleOverride={spot.titleOverride || null} hidePrLink={!!spot.hidePrLink} onPublish={(card: Card, publish: EligiblePublish) => a.setModal({ kind: 'publish', card, publish })} onReport={a.onReport} cardAnchorMs={ui.cardAnchorMs} />
  renderCard.toggle = toggleCard

  const unitUi: SidebarUi & UnitUi = { ...ui, ctx, tenant: ws.tenant, wsCards: ws.wsCards, meta: workstreamMeta(ui.workstreams, ws.tenant) || null }
  const units = part.units.filter((u: WsPart['units'][number]) => !filtering || isActiveUnit(u, ws.wsCards)).map((u: WsPart['units'][number]) => {
    const ids = new Set(u.cards.map((c: Card) => c.id))
    const uo = disc(`unit:${key}:${u.key}`, !u.isComplete)
    const ho = disc(`hist:${key}:${u.key}`, true)
    const sk = `stage:${key}:${u.key}`
    const onStage = (stage: string) => ui.setStageOpen({ ...ui.stageOpen, [sk]: stage })
    return <DeliveryUnit key={`unit:${u.key}`} wsKey={key} unit={u} ui={unitUi} open={uo.open} onToggle={uo.toggle} histOpen={ho.open} onHist={ho.toggle} renderCard={renderCard} panel={panelOfUnit(panels, u)} activePanels={unitActivePanels(panels, u)} arena={arenaOfCards(arenas, ids)} stage={ui.stageOpen[sk]} onStage={onStage} />
  })
  const fo = disc(`frame:${key}`, part.framing.defaultOpen)
  return <div key="body" className="fc-sb-ws-body" id={a.bodyId}>
    {[
      framingStrip(a, arenas, renderCard, designAwaiting, fo),
      ...units,
      filtering ? null : <TrailStrip key="trail" tenant={ws.tenant || ''} trail={ui.trail} open={!!ui.trailOpen[key]} onToggle={() => ui.setTrailOpen({ ...ui.trailOpen, [key]: !ui.trailOpen[key] })} />
    ]}
  </div>
}

export function Workstream({ ctx, ws: wsIn, ui }: { ctx: PluginContext; ws: WorkstreamGroup; ui: SidebarUi }) {
  const [modal, setModal] = useState<WsModal | null>(null)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archivePinned, setArchivePinned] = useState(false)
  const [archivedIds, setArchivedIds] = useState<Set<string> | null>(null)
  const archiveRef = useRef<HTMLButtonElement>(null)
  const [archiveAction, runArchive, setArchiveAction] = useAction()
  const archiveInflight = useRef(false)
  const queryClient = useQueryClient()
  const key = wsIn.tenant || '__ungrouped'
  const bodyId = `fc-sb-ws-${domToken(key)}`
  // Hidden as soon as the archive succeeds; a card created afterwards brings the workstream back.
  if (archivedIds && wsIn.wsCards.every((c: Card) => archivedIds.has(c.id))) return null
  const { wsTrail, trailRows, panels, part } = workstreamParts(wsIn, ui)
  const ws: WorkstreamGroup = { ...wsIn, state: initiativeState(wsIn.state, part.units) }
  const { canPublish, designOf, awaitsDesign, needsHuman } = humanChecks(ws.wsCards, panels, trailRows)
  const humanTurn = ws.wsCards.some(needsHuman)
  const filtering = ui.status !== 'all'
  const open = ui.wsOpen[key] ?? wsDefaultOpen(ws.state, humanTurn)
  const mode = workstreamMode(ws.tenant, ui.workstreams, ws.wsCards, wsTrail)
  const onReport = reportOpener(mode, ws.tenant, () => setModal({ kind: 'report' }))
  const canArchive = canArchiveWorkstream(ws)
  const archiveId = `${bodyId}-archive`
  const archiveBusy = archiveAction.status === 'busy'
  // Every dismissal / toggle path is a no-op while the POST is pending.
  const closeArchive = () => {
    if (archiveInflight.current) return
    setArchiveOpen(false)
    setArchivePinned(false)
    setArchiveAction({ status: 'idle' })
  }
  const dismissArchive = () => {
    if (archiveInflight.current) return
    closeArchive()
    try { archiveRef.current?.focus?.() } catch { /* trigger may be gone */ }
  }
  const confirmArchive = async () => {
    if (archiveInflight.current || !canArchive) return
    archiveInflight.current = true
    setArchivePinned(true)
    const res = await runArchive(() => ctx.rest(archiveWorkstreamPath(ws.tenant), { method: 'POST', body: { confirmed: true } }))
    archiveInflight.current = false
    if (res.ok) {
      host.notify?.({ kind: 'info', message: 'Workstream archived' })
      closeArchive()
      setArchivedIds(new Set(ws.wsCards.map((c: Card) => c.id)))
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    } else if (res.error?.status === 409) {
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    }
  }
  const archive = archiveTriggerOf(canArchive, { open: archiveOpen, id: archiveId, ref: archiveRef, busy: archiveBusy, onToggle: () => (archiveOpen ? closeArchive() : setArchiveOpen(true)) })
  const displayName = workstreamDisplayName(ui.workstreams, ws.tenant)
  const subtitle = collapsedWorkstreamAttentionSubtitle({ open, state: ws.state, wsCards: ws.wsCards, meta: workstreamMeta(ui.workstreams, ws.tenant), units: part.units, panels })
  const meta = workstreamMeta(ui.workstreams, ws.tenant)
  const humanBadge = initiativeBadge(wsBadge(ws, canPublish, awaitsDesign, meta, trailRows || wsTrail))
  const view = collapsedWorkstreamHeader({ wsState: ws.state, wsCards: ws.wsCards, part, mode, meta, humanBadge })
  const head = InitiativeHeader({ ws, open, bodyId, view, mode, archive, displayName, subtitle, onToggle: () => ui.setWsOpen({ ...ui.wsOpen, [key]: !open }) })
  const { showArchive, closeStale } = archiveVisibility(archiveOpen, canArchive, archivePinned)
  if (closeStale) setArchiveOpen(false)
  if (showArchive) {
    head.push(<ArchiveWorkstreamConfirm key="archive-confirm" id={archiveId} count={ws.wsCards.length} busy={archiveBusy} err={archiveErrorOf(archiveAction)} canConfirm={canArchive} onConfirm={confirmArchive} onCancel={dismissArchive} />)
  }
  const sectionProps = wsSectionProps(ws, mode, humanTurn, open, displayName || ws.name.slug)
  const modalEl = wsModalEl(ctx, ws, modal, () => setModal(null))
  if (!open) return <section {...sectionProps}>{[...head, modalEl]}</section>
  return <section {...sectionProps}>
    {[
      ...head,
      workstreamBody({ ctx, ws, ui, wsKey: key, bodyId, part, panels, mode, trailRows, filtering, designOf, needsHuman, onReport, setModal }),
      modalEl
    ]}
  </section>
}
