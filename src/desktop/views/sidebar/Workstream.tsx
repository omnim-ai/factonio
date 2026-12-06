import type { PluginContext } from '@hermes/plugin-sdk'
import type { Dispatch, ReactNode, SetStateAction } from 'react'
import type { SidebarTrail, sidebarTrail } from '../../api/queries'
import { ARCHIVE_INVALIDATE, invalidateKeys, retryQuery, useAction } from '../../api/queries'
import { host, useEffect, useQuery, useQueryClient, useRef, useState } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { domToken } from '../../pure/barrier'
import { cardTimerAnchorMs, workstreamCompletion } from '../../pure/cardTimers'
import { hasLiveChecks, nextLiveDetail } from '../../pure/checkTimers'
import type { LiveDetail } from '../../pure/checkTimers'
import { BADGED_MODES, TRAIL_LIMIT } from '../../pure/constants'
import { arenaOfCards, computeWorkstreamArenas, computeWorkstreamPanels, newestFirst, panelOfUnit, workstreamMode } from '../../pure/panels'
import { governingTrailFromMeta, withLoadedTrail, workstreamTrailRequest, workstreamTrailView } from '../../pure/sidebarTrail'
import type { TrailView } from '../../pure/sidebarTrail'
import { designApprovalState, trailDecisions } from '../../pure/trail'
import { wsName } from '../../pure/formatters'
import { splitSharedCards, workstreamFallbackTopic, workstreamRepoCandidates } from '../../pure/framing'
import { canonicalSidebarPayload, collapsedWorkstreamHeader, initiativeBadge, sidebarCards, spinePartition, summaryCollapsedHeader, workstreamCardsRequest } from '../../pure/sidebar'
import { collapsedWorkstreamAttentionSubtitle, unitActivePanels, workstreamDisplayName } from '../../pure/summaries'
import { archiveWorkstreamPath, canArchiveWorkstream, cardPublishState, effectiveWsState, initiativeState, isActiveUnit, partitionWorkstreamUnits, sortCards, wsBadge, wsState } from '../../pure/workstreams'
import type { groupWorkstreams } from '../../pure/workstreams'
import type { ApiError, Card, CardsPayload, EligiblePublish, TrailDecision, TrailPayload, WorkstreamSummary } from '../../types/domain'
import { CardRow } from './CardRow'
import { DeliveryUnit } from './DeliveryUnit'
import type { UnitUi } from './DeliveryUnit'
import type { LedgerUi } from './FramingLedger'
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
  /** Summary mode's on-demand workstream trail for TrailStrip and card drawers (null: unscoped); undefined reads `trail`. */
  lazyTrail?: SidebarTrail | null
  trailOpen: OpenMap
  setTrailOpen: (next: OpenMap) => void
  workstreams: CardsPayload['workstreams'] | undefined
  arenas: CardsPayload['arenas'] | undefined
  /** The 1s live-timer clock (ms since epoch) for Mechanical Verification timers. */
  nowMs: number
  /** The `/cards` snapshot anchor (ms) running-card timers tick from; null freezes them. */
  cardAnchorMs: number | null
}

export function workstreamTrail(trail: SidebarUi['trail'], workstream: string) {
  const wsTrail: TrailDecision[] = trail?.status === 'ready' ? trail.byWorkstream.get(workstream || '') || [] : []
  const trailRows = trail?.status === 'ready' ? wsTrail : null
  return { wsTrail, trailRows }
}

export function workstreamMeta(workstreams: SidebarUi['workstreams'], workstream: string) {
  return workstreams && typeof workstreams === 'object' && !Array.isArray(workstreams) ? workstreams[workstream || ''] : null
}

// The workstream's trail rows, verify panels and delivery-unit partition.
function workstreamParts(ws: WorkstreamGroup, ui: SidebarUi) {
  const { wsTrail, trailRows } = workstreamTrail(ui.trail, ws.workstream)
  const panels = computeWorkstreamPanels(ws.wsCards, wsTrail)
  const part = spinePartition(partitionWorkstreamUnits(ws.wsCards, ws.visible, workstreamMeta(ui.workstreams, ws.workstream), trailRows || wsTrail, panels))
  return { wsTrail, trailRows, panels, part }
}

// The completion duration's trail: `governing_trail` (joined by loaded rows) when served, else the loaded `/trail` (null: unknown).
function completionTrail(meta: ReturnType<typeof workstreamMeta>, trailRows: TrailDecision[] | null): TrailDecision[] | null {
  const gov = governingTrailFromMeta(meta)
  return gov.present ? withLoadedTrail(gov.rows, trailRows) : trailRows
}

// Only a named investigate workstream opens its read-only report.
function reportOpener(mode: WsMode, workstream: string, open: () => void) {
  return mode.mode === 'investigate' && workstream ? open : null
}

// Cards waiting on a human (publish or design approval) keep their workstream open.
function humanChecks(wsCards: Card[], panels: WsPanels, trailRows: TrailDecision[] | null, meta: unknown, wsTrail: TrailDecision[] | null) {
  const publishOf = (c: Card) => cardPublishState(c, wsCards, panels, meta, trailRows || wsTrail)
  const canPublish = (c: Card) => !!publishOf(c)?.eligible
  const designOf = (c: Card) => (trailRows ? designApprovalState(c, wsCards, trailRows) : null)
  const awaitsDesign = (c: Card) => designOf(c) === 'awaiting'
  const needsHuman = (c: Card) => canPublish(c) || awaitsDesign(c)
  return { publishOf, canPublish, designOf, awaitsDesign, needsHuman }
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

function wsSectionProps(ws: Pick<WorkstreamGroup, 'workstream' | 'state'>, mode: WsMode, humanTurn: boolean, open: boolean, label: string) {
  const badged = !!mode.mode && BADGED_MODES.has(mode.mode)
  const investigate = mode.mode === 'investigate'
  return {
    className: 'fc-sb-ws',
    'data-state': ws.state,
    'data-human': humanTurn ? 'true' : undefined,
    'data-workstream': ws.workstream || '',
    'data-open': String(open),
    'aria-label': `${label} workstream, ${ws.state}${badged ? `, ${mode.mode} mode` : ''}${investigate ? `, read-only, report ${mode.reportExists ? 'ready' : 'pending'}` : ''}`,
    'data-mode': badged ? mode.mode : undefined
  }
}

function wsModalEl(ctx: PluginContext, ws: WorkstreamGroup, modal: WsModal | null, onClose: () => void) {
  return !modal
    ? null
    : modal.kind === 'report'
      ? <ReportModal key="modal" ctx={ctx} workstream={ws.workstream} label={ws.name.slug} onClose={onClose} />
      : <PublishModal key="modal" ctx={ctx} card={modal.card} target={modal.publish.target} verification={modal.publish.verification} onClose={onClose} />
}

const cardPanelOf = (c: Card, panels: WsPanels) => (c.panel_id ? panels.find((p: WsPanels[number]) => p.id === String(c.panel_id)) || null : null)

const cardArenaOf = (c: Card, arenas: WsArenas) => (c.arena_id && c.arena_role ? arenas.find((a: WsArenas[number]) => a.arena_id === String(c.arena_id)) || null : null)

const sharedArenaOf = (arenas: WsArenas, part: WsPart) => arenaOfCards(arenas, new Set(part.sharedCards.map((c: Card) => c.id))) || (part.units.length ? null : arenas[0] || null)

function designAwaitingCard(part: WsPart, trailRows: TrailDecision[] | null, designOf: (c: Card) => DesignState): Card | null {
  return trailRows ? part.sharedCards.filter((c: Card) => designOf(c) === 'awaiting').sort(newestFirst)[0] || null : null
}

// The framing Design card whose approval controls (or recorded outcome) render above the ledger.
function designShownCard(part: WsPart, awaiting: Card | null, designOf: (c: Card) => DesignState): Card | null {
  return awaiting || part.sharedCards.filter((c: Card) => designOf(c) !== null).sort(newestFirst)[0] || null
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
  publishOf: (c: Card) => ReturnType<typeof cardPublishState>
  onReport: (() => void) | null
  setModal: (modal: WsModal | null) => void
  /** A non-destructive stale-refresh banner above the cached cards, if the last refresh failed. */
  stale: ReactNode
}

// The shared framing ledger shows whenever the workstream has framing cards or is an investigation;
// other shared cards (e.g. loose triage) keep their plain card rows outside it.
function framingStrip(a: WorkstreamBodyArgs, arenas: WsArenas, ledger: LedgerUi, renderCard: RenderCard, designAwaiting: Card | null) {
  const { ws, part, mode } = a
  const arena = sharedArenaOf(arenas, part)
  const { framing, other } = splitSharedCards(part.sharedCards, arena)
  const designCard = designShownCard(part, designAwaiting, a.designOf)
  const strip = framing.length || mode.mode === 'investigate'
    ? <InitiativeFramingStrip key="frame" part={part} mode={mode} arena={arena} designCard={designCard} designState={designCard ? a.designOf(designCard) || 'awaiting' : 'awaiting'} wsCards={ws.wsCards} ui={ledger} />
    : null
  return [strip, ...sortCards(other).map((c: Card) => renderCard(c, 0))]
}

function workstreamBody(a: WorkstreamBodyArgs) {
  const { ctx, ws, ui, wsKey: key, part, panels, mode, filtering, designOf, needsHuman } = a
  const arenas = computeWorkstreamArenas(ws.workstream, ws.wsCards, ui.arenas)
  const toggleCard = (id: string) => ui.setCardOpen({ ...ui.cardOpen, [id]: !ui.cardOpen[id] })
  const disc = (k: string, dflt: boolean) => {
    const isOpen = ui.discOpen[k] ?? dflt
    return { open: isOpen, toggle: () => ui.setDiscOpen({ ...ui.discOpen, [k]: !isOpen }) }
  }
  const designAwaiting = designAwaitingCard(part, a.trailRows, designOf)
  const lazy = ui.lazyTrail !== undefined
  const shownTrail = lazy ? ui.lazyTrail ?? null : ui.trail
  // Spotlight rows pass { calmRunning, hidePhaseTag, hidePrLink, titleOverride }; framing and history rows pass none.
  const renderCard = (c: Card, round: number, spot: SpotlightOpts = {}) => <CardRow key={c.id} ctx={ctx} card={c} wsCards={ws.wsCards} open={!!ui.cardOpen[c.id]} onToggle={() => toggleCard(c.id)} trail={shownTrail} panel={cardPanelOf(c, panels)} mode={mode} arena={cardArenaOf(c, arenas)} publish={a.publishOf(c)} design={c === designAwaiting ? null : designOf(c)} human={needsHuman(c)} round={round} calmRunning={!!spot.calmRunning} hidePhaseTag={!!spot.hidePhaseTag} titleOverride={spot.titleOverride || null} hidePrLink={!!spot.hidePrLink} settled={!!spot.settled} onPublish={(card: Card, publish: EligiblePublish) => a.setModal({ kind: 'publish', card, publish })} onReport={a.onReport} cardAnchorMs={ui.cardAnchorMs} />
  renderCard.toggle = toggleCard

  const unitUi: SidebarUi & UnitUi = { ...ui, ctx, workstream: ws.workstream, wsCards: ws.wsCards, meta: workstreamMeta(ui.workstreams, ws.workstream) || null }
  const units = part.units.filter((u: WsPart['units'][number]) => !filtering || isActiveUnit(u, ws.wsCards)).map((u: WsPart['units'][number]) => {
    const ids = new Set(u.cards.map((c: Card) => c.id))
    const uo = disc(`unit:${key}:${u.key}`, !u.isComplete)
    const ho = disc(`hist:${key}:${u.key}`, true)
    const sk = `stage:${key}:${u.key}`
    const onStage = (stage: string) => ui.setStageOpen({ ...ui.stageOpen, [sk]: stage })
    return <DeliveryUnit key={`unit:${u.key}`} wsKey={key} unit={u} ui={unitUi} open={uo.open} onToggle={uo.toggle} histOpen={ho.open} onHist={ho.toggle} renderCard={renderCard} panel={panelOfUnit(panels, u)} activePanels={unitActivePanels(panels, u)} arena={arenaOfCards(arenas, ids)} stage={ui.stageOpen[sk]} onStage={onStage} />
  })
  const ledger: LedgerUi = { ctx, cardOpen: ui.cardOpen, toggleCard, trail: shownTrail, mode, onReport: a.onReport, cardAnchorMs: ui.cardAnchorMs }
  return <div key="body" className="fc-sb-ws-body" id={a.bodyId}>
    {[
      a.stale,
      ...framingStrip(a, arenas, ledger, renderCard, designAwaiting),
      ...units,
      filtering ? null : <TrailStrip key="trail" workstream={ws.workstream || ''} trail={shownTrail} lazy={lazy} open={!!ui.trailOpen[key]} onToggle={() => ui.setTrailOpen({ ...ui.trailOpen, [key]: !ui.trailOpen[key] })} />
    ]}
  </div>
}

/** The Archive trigger and confirmation strip of one workstream (single-flight POST). */
interface ArchiveArgs {
  ctx: PluginContext
  workstream: string
  bodyId: string
  canArchive: boolean
  count: number
  onArchived: () => void
}

function useWorkstreamArchive({ ctx, workstream, bodyId, canArchive, count, onArchived }: ArchiveArgs) {
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [archivePinned, setArchivePinned] = useState(false)
  const archiveRef = useRef<HTMLButtonElement>(null)
  const [archiveAction, runArchive, setArchiveAction] = useAction()
  const archiveInflight = useRef(false)
  const queryClient = useQueryClient()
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
    const res = await runArchive(() => ctx.rest(archiveWorkstreamPath(workstream), { method: 'POST', body: { confirmed: true } }))
    archiveInflight.current = false
    if (res.ok) {
      host.notify?.({ kind: 'info', message: 'Workstream archived' })
      closeArchive()
      onArchived()
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    } else if (res.error?.status === 409) {
      invalidateKeys(queryClient, ARCHIVE_INVALIDATE)
    }
  }
  const trigger = archiveTriggerOf(canArchive, { open: archiveOpen, id: archiveId, ref: archiveRef, busy: archiveBusy, onToggle: () => (archiveOpen ? closeArchive() : setArchiveOpen(true)) })
  const { showArchive, closeStale } = archiveVisibility(archiveOpen, canArchive, archivePinned)
  if (closeStale) setArchiveOpen(false)
  const confirm = showArchive
    ? <ArchiveWorkstreamConfirm key="archive-confirm" id={archiveId} count={count} busy={archiveBusy} err={archiveErrorOf(archiveAction)} canConfirm={canArchive} onConfirm={confirmArchive} onCancel={dismissArchive} />
    : null
  return { trigger, confirm }
}

type WsArchive = ReturnType<typeof useWorkstreamArchive>

const wsBodyId = (key: string) => `fc-sb-ws-${domToken(key)}`

export function Workstream({ ctx, ws, ui }: { ctx: PluginContext; ws: WorkstreamGroup; ui: SidebarUi }) {
  const [archivedIds, setArchivedIds] = useState<Set<string> | null>(null)
  const canArchive = canArchiveWorkstream(ws)
  const archive = useWorkstreamArchive({ ctx, workstream: ws.workstream, bodyId: wsBodyId(ws.workstream || '__ungrouped'), canArchive, count: ws.wsCards.length, onArchived: () => setArchivedIds(new Set(ws.wsCards.map((c: Card) => c.id))) })
  // Hidden as soon as the archive succeeds; a card created afterwards brings the workstream back.
  if (archivedIds && ws.wsCards.every((c: Card) => archivedIds.has(c.id))) return null
  return <WorkstreamSection ctx={ctx} ws={ws} ui={ui} archive={archive} stale={null} />
}

// One workstream's header and body; the Archive controller is owned by the caller, so it (and its
// single-flight guard) survives a summary workstream's switch from loading to loaded detail.
function WorkstreamSection({ ctx, ws: wsIn, ui, archive, stale }: { ctx: PluginContext; ws: WorkstreamGroup; ui: SidebarUi; archive: WsArchive; stale: ReactNode }) {
  const [modal, setModal] = useState<WsModal | null>(null)
  const key = wsIn.workstream || '__ungrouped'
  const bodyId = wsBodyId(key)
  const { wsTrail, trailRows, panels, part } = workstreamParts(wsIn, ui)
  const ws: WorkstreamGroup = { ...wsIn, state: initiativeState(wsIn.state, part.units) }
  const { publishOf, canPublish, designOf, awaitsDesign, needsHuman } = humanChecks(ws.wsCards, panels, trailRows, workstreamMeta(ui.workstreams, ws.workstream), wsTrail)
  const humanTurn = ws.wsCards.some(needsHuman)
  const filtering = ui.status !== 'all'
  const open = ui.wsOpen[key] ?? wsDefaultOpen(ws.state, humanTurn)
  const mode = workstreamMode(ws.workstream, ui.workstreams, ws.wsCards, wsTrail)
  const onReport = reportOpener(mode, ws.workstream, () => setModal({ kind: 'report' }))
  const displayName = workstreamDisplayName(ui.workstreams, ws.workstream)
  const fallbackName = displayName ? null : workstreamFallbackTopic(ws.workstream, ws.name, ws.wsCards, computeWorkstreamArenas(ws.workstream, ws.wsCards, ui.arenas))
  const subtitle = collapsedWorkstreamAttentionSubtitle({ open, state: ws.state, wsCards: ws.wsCards, meta: workstreamMeta(ui.workstreams, ws.workstream), units: part.units, panels })
  const meta = workstreamMeta(ui.workstreams, ws.workstream)
  const humanBadge = initiativeBadge(wsBadge(ws, canPublish, awaitsDesign, meta, trailRows || wsTrail))
  const view = collapsedWorkstreamHeader({ wsState: ws.state, wsCards: ws.wsCards, part, mode, meta, humanBadge, completion: workstreamCompletion(ws.wsCards, completionTrail(meta, trailRows)) })
  const head = InitiativeHeader({ ws, open, bodyId, view, mode, archive: archive.trigger, displayName, fallbackName, subtitle, onToggle: () => ui.setWsOpen({ ...ui.wsOpen, [key]: !open }) })
  if (archive.confirm) head.push(archive.confirm)
  const sectionProps = wsSectionProps(ws, mode, humanTurn, open, displayName || fallbackName || ws.name.slug)
  const modalEl = wsModalEl(ctx, ws, modal, () => setModal(null))
  if (!open) return <section {...sectionProps}>{[...head, modalEl]}</section>
  return <section {...sectionProps}>
    {[
      ...head,
      workstreamBody({ ctx, ws, ui, wsKey: key, bodyId, part, panels, mode, trailRows, filtering, designOf, needsHuman, publishOf, onReport, setModal, stale }),
      modalEl
    ]}
  </section>
}

// --- tier 2: a `GET /workstreams` summary, its cards lazy-loaded only while expanded ---------

/** /trail rows by workstream once the trail is ready (merged PR settlement); none while loading or failed. */
export const readyTrail = (trail: SidebarUi['trail']) => (trail?.status === 'ready' ? trail.byWorkstream : undefined)

/** Each workstream's effective state and the workstreams whose all-done cards are still held by a unit. */
export interface WsStates { byWorkstream: Map<string, string>; held: Set<string> }

export function workstreamStates(byWorkstream: ReadonlyMap<string, Card[]>, workstreams: SidebarUi['workstreams'], trail: SidebarUi['trail']): WsStates {
  const states: WsStates = { byWorkstream: new Map(), held: new Set() }
  for (const [t, cs] of byWorkstream) {
    const meta = workstreamMeta(workstreams, t)
    const { wsTrail } = workstreamTrail(trail, t)
    const state = effectiveWsState(cs, meta, wsTrail)
    states.byWorkstream.set(t, state)
    if (state !== wsState(cs, meta, wsTrail)) states.held.add(t)
  }
  return states
}

// The expanded workstream's group, rebuilt from its own `GET /cards?workstream=` detail payload.
function detailGroup(detail: CardsPayload, workstream: string, repo: unknown, ui: SidebarUi): WorkstreamGroup {
  const { cards } = canonicalSidebarPayload(detail)
  const wsCards = (Array.isArray(cards) ? cards : []).filter((c: Card) => (c.workstream || '') === workstream)
  const byWorkstream = new Map([[workstream, wsCards]])
  const states = workstreamStates(byWorkstream, detail.workstreams, ui.trail)
  const visible = sidebarCards(wsCards, byWorkstream, ui.status, states.held, detail.workstreams ?? undefined, readyTrail(ui.trail))
  const repos = workstreamRepoCandidates(workstream, [repo, workstreamMeta(detail.workstreams, workstream)?.repo], detail.arenas, wsCards)
  return { workstream, wsCards, visible, state: states.byWorkstream.get(workstream) ?? 'active', name: wsName(workstream, repos) }
}

/** A summary workstream's pane-level inputs: session scope, poll cadence and visibility. */
interface SummaryWorkstreamProps {
  ctx: PluginContext
  summary: WorkstreamSummary
  sessionId: unknown
  ui: SidebarUi
  poll: number | false
  visible: boolean
  setLiveDetail: Dispatch<SetStateAction<LiveDetail>>
}

function detailPending(bodyId: string) {
  return <div key="body" className="fc-sb-ws-body" id={bodyId} aria-busy="true">
    <div className="fc-sb-progress" role="progressbar" aria-label="Loading workstream cards" />
  </div>
}

function detailBanner(role: string, text: string, retry: () => unknown) {
  return <div key={role} className="fc-sb-banner" role="status" data-role={role}>
    <Icon name="attention" />
    <span>{text}</span>
    <button type="button" className="fc-sb-btn" data-action="retry-ws" onClick={() => { retry() }}>{'Retry'}</button>
  </div>
}

function detailFailed(bodyId: string, retry: () => unknown) {
  return <div key="body" className="fc-sb-ws-body" id={bodyId}>
    {detailBanner('ws-detail-error', 'Couldn’t load this workstream’s cards.', retry)}
  </div>
}

// A failed background refresh of loaded detail: the cached cards stay, with this notice and a Retry.
function detailStale(dataUpdatedAt: number, retry: () => unknown) {
  const updated = Number(dataUpdatedAt) || 0
  const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
  return detailBanner('ws-detail-stale', `Couldn’t refresh this workstream’s cards. Showing results from ${mins == null ? 'earlier' : `${mins} min ago`}.`, retry)
}

// Tier 2: an expanded workstream's cards; collapsed ones never fetch, and collapsing pauses the poll.
function useWorkstreamDetail(ctx: PluginContext, workstream: string, sessionId: unknown, open: boolean, poll: number | false) {
  const req = workstreamCardsRequest(workstream, sessionId)
  const active = open && req.enabled
  const query = useQuery({
    queryKey: [...req.queryKey],
    queryFn: () => (req.path ? ctx.rest<CardsPayload>(req.path) : Promise.resolve<CardsPayload>({ cards: [] })),
    enabled: active,
    refetchInterval: active ? poll : false
  })
  const queryClient = useQueryClient()
  return { query, retry: () => retryQuery(query, queryClient, [...req.queryKey]) }
}

// Reports whether this expanded workstream's detail carries a live run; withdrawn on change, collapse and unmount.
function useDetailLiveReport(setLiveDetail: Dispatch<SetStateAction<LiveDetail>>, sessionId: unknown, workstream: string, live: boolean) {
  useEffect(() => {
    const report = (on: boolean) => setLiveDetail((prev: LiveDetail) => nextLiveDetail(prev, sessionId, workstream, on))
    report(live)
    return () => report(false)
  }, [setLiveDetail, sessionId, workstream, live])
}

const withRetry = (view: TrailView, retry: () => unknown): SidebarTrail => ({ ...view, retry })

// How many card drawers are actually rendered: each mounted drawer registers until it unmounts, so a
// drawer hidden by a collapsed unit, framing strip or workstream never keeps the trail loading.
function useShownDrawers() {
  const [count, setCount] = useState(0)
  const shown = useRef<(() => () => void) | null>(null)
  shown.current ??= () => {
    setCount((n: number) => n + 1)
    return () => setCount((n: number) => n - 1)
  }
  return { anyShown: count > 0, drawerShown: shown.current }
}

// Summary mode: governing_trail drives panels, design approval and settlement (fail closed when null),
// joined by whatever workstream trail rows already loaded; the full workstream trail loads only while its
// TrailStrip or a rendered card drawer is open, or when an older backend omits governing_trail.
function useSummaryTrails(ctx: PluginContext, workstream: string, detail: CardsPayload | undefined, ui: SidebarUi, key: string, poll: number | false, retryDetail: () => unknown) {
  const gov = governingTrailFromMeta(detail ? workstreamMeta(detail.workstreams, workstream) : null)
  const drawers = useShownDrawers()
  const req = workstreamTrailRequest(workstream, detail != null && ((ui.status === 'all' && !!ui.trailOpen[key]) || drawers.anyShown || !gov.present), TRAIL_LIMIT)
  const query = useQuery({
    queryKey: [...req.queryKey],
    queryFn: () => (req.path ? ctx.rest<TrailPayload>(req.path) : Promise.resolve<TrailPayload>({ decisions: [] })),
    enabled: req.enabled,
    refetchInterval: req.enabled ? poll : false
  })
  const queryClient = useQueryClient()
  const rows = query.data == null ? null : trailDecisions(query.data)
  const lazy: SidebarTrail = { ...workstreamTrailView(rows, !!query.isError, workstream), retry: () => retryQuery(query, queryClient, [...req.queryKey]), drawerShown: drawers.drawerShown }
  const governing = gov.present ? withRetry(workstreamTrailView(withLoadedTrail(gov.rows, rows), gov.rows == null, workstream), retryDetail) : lazy
  return { governing, lazy: workstream ? lazy : null }
}

type SummaryHeader = ReturnType<typeof summaryCollapsedHeader>

/** A summary workstream's header, rendered without cards (collapsed, or expanded while its cards load). */
interface SummarySectionArgs {
  h: SummaryHeader
  open: boolean
  humanTurn: boolean
  bodyId: string
  archive: WsArchive
  body: ReactNode
  onToggle: () => void
}

function summarySection({ h, open, humanTurn, bodyId, archive, body, onToggle }: SummarySectionArgs) {
  const head = InitiativeHeader({ ws: h.head, open, bodyId, view: h.view, mode: h.mode, archive: archive.trigger, displayName: h.displayName, fallbackName: h.fallbackName, subtitle: open ? null : h.subtitle, onToggle })
  if (archive.confirm) head.push(archive.confirm)
  const sectionProps = wsSectionProps(h.head, h.mode, humanTurn, open, h.displayName || h.fallbackName || h.head.name.slug)
  return <section {...sectionProps}>{[...head, open ? body : null]}</section>
}

export function SummaryWorkstream({ ctx, summary, sessionId, ui, poll, visible, setLiveDetail }: SummaryWorkstreamProps) {
  const [archivedAt, setArchivedAt] = useState<string | null>(null)
  const h = summaryCollapsedHeader(summary)
  const key = h.workstream || '__ungrouped'
  const bodyId = wsBodyId(key)
  const humanTurn = summary.human_turn === true
  const open = ui.wsOpen[key] ?? wsDefaultOpen(h.head.state, humanTurn)
  const detail = useWorkstreamDetail(ctx, h.workstream, sessionId, open, poll)
  const stamp = `${h.cardCount}:${String(summary.latest_activity_at)}`
  const archive = useWorkstreamArchive({ ctx, workstream: h.workstream, bodyId, canArchive: h.canArchive, count: h.cardCount, onArchived: () => setArchivedAt(stamp) })
  const archived = archivedAt === stamp
  const data = open && !archived ? detail.query.data : undefined
  useDetailLiveReport(setLiveDetail, sessionId, h.workstream, data != null && hasLiveChecks(data.workstreams))
  const trails = useSummaryTrails(ctx, h.workstream, data, ui, key, poll, detail.retry)
  // Hidden once archived until the summary changes (a new card brings the workstream back).
  if (archived) return null
  if (data != null) {
    const cardAnchorMs = cardTimerAnchorMs(visible, !!detail.query.isError, detail.query.dataUpdatedAt)
    const detailUi: SidebarUi = { ...ui, wsOpen: { ...ui.wsOpen, [key]: true }, workstreams: data.workstreams, arenas: data.arenas, cardAnchorMs, trail: trails.governing, lazyTrail: trails.lazy }
    const stale = detail.query.isError ? detailStale(detail.query.dataUpdatedAt, detail.retry) : null
    return <WorkstreamSection ctx={ctx} ws={detailGroup(data, h.workstream, summary.repo, detailUi)} ui={detailUi} archive={archive} stale={stale} />
  }
  const body = detail.query.isError ? detailFailed(bodyId, detail.retry) : detailPending(bodyId)
  return summarySection({ h, open, humanTurn, bodyId, archive, body, onToggle: () => ui.setWsOpen({ ...ui.wsOpen, [key]: !open }) })
}
