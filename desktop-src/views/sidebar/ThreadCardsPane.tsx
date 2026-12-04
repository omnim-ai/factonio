import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { Dispatch, ReactNode, SetStateAction } from 'react'
import { focusedSessionAtom, usePersistedChoice } from '../../api/host'
import { TRAIL_QUERY_KEY, sidebarTrail } from '../../api/queries'
import { useEffect, useQuery, useQueryClient, useState, useValue } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { cardTimerAnchorMs } from '../../pure/cardTimers'
import { NO_LIVE_DETAIL, hasLiveChecks, liveDetailActive } from '../../pure/checkTimers'
import type { LiveDetail } from '../../pure/checkTimers'
import { CARDS_POLL_MS, LIVE_CHECKS_POLL_MS, LIVE_TICK_MS, TRAIL_LIMIT } from '../../pure/constants'
import { groupBy, wsName } from '../../pure/formatters'
import { workstreamRepoCandidates } from '../../pure/framing'
import { shouldPollLegacySidebarTrail } from '../../pure/sidebarTrail'
import { SIDEBAR_FILTERS, canonicalSidebarPayload, filterWorkstreamSummaries, hotAttention, isWorkstreamsSummaryPayload, shouldFallbackToCards, sidebarCards, sidebarWorkstreamsRequest, summaryFilterCounts, summaryHasLiveChecks, workstreamFilterCounts } from '../../pure/sidebar'
import type { SidebarWorkstreamsRequest } from '../../pure/sidebar'
import { groupWorkstreams, statusCounts } from '../../pure/workstreams'
import type { Card, CardsPayload, TrailPayload, WorkstreamSummary, WorkstreamsSummaryPayload } from '../../types/domain'
import { SidebarEmpty, SidebarHeader, SidebarSkeleton } from './SidebarHeader'
import type { HeaderCounts } from './SidebarHeader'
import { SummaryWorkstream, Workstream, readyTrail, workstreamMeta, workstreamStates } from './Workstream'
import type { SidebarUi, WsStates } from './Workstream'

type OpenMap = Readonly<Record<string, boolean>>

/** The filter / disclosure state the pane body renders from. */
interface PaneBodyArgs {
  ctx: PluginContext
  loading: boolean
  scoped: Card[]
  byWorkstream: Map<string, Card[]>
  states: WsStates
  status: string
  data: CardsPayload | undefined
  showAll: () => void
  ui: Omit<SidebarUi, 'workstreams' | 'arenas'>
  /** Tier 1 summaries (null on a pre-restart gateway's legacy `/cards` payload). */
  summary: WorkstreamsSummaryPayload | null
  sessionId: unknown
  poll: number | false
  visible: boolean
  setLiveDetail: Dispatch<SetStateAction<LiveDetail>>
}

// The GET /cards poll: faster while a live Mechanical Verification run is visible, off while hidden.
const cardsPoll = (visible: boolean, live: boolean): number | false => (visible ? (live ? LIVE_CHECKS_POLL_MS : CARDS_POLL_MS) : false)

// The 1s Mechanical Verification clock: ticks only while `live` (a visible live run), stopping at once otherwise.
function useLiveClock(live: boolean): number {
  const [nowMs, setNowMs] = useState(() => Date.now())
  useEffect(() => {
    if (!live) return undefined
    setNowMs(Date.now())
    const id = setInterval(() => setNowMs(Date.now()), LIVE_TICK_MS)
    return () => clearInterval(id)
  }, [live])
  return nowMs
}

// The pane poll and live clock: fast while the pane payload or any expanded workstream's detail
// (even ahead of an older summary) carries a visible live run.
function usePaneCadence(visible: boolean, sessionId: unknown) {
  const [live, setLive] = useState(false)
  const [liveDetail, setLiveDetail] = useState<LiveDetail>(NO_LIVE_DETAIL)
  const fast = live || (visible && liveDetailActive(liveDetail, sessionId))
  const nowMs = useLiveClock(fast)
  return { live, setLive, setLiveDetail, poll: cardsPoll(visible, fast), nowMs }
}

/** `GET /workstreams` summaries, or the legacy `GET /cards` dump of a pre-restart gateway. */
type SidebarPayload = WorkstreamsSummaryPayload | CardsPayload

// Tier 1: summaries; a gateway without the route (404 / 405) or a non-summary answer falls back to /cards.
// Never calls `ctx.rest` without a scoped path, even when a disabled query is run directly.
async function fetchSidebar(ctx: PluginContext, req: SidebarWorkstreamsRequest): Promise<SidebarPayload> {
  if (!req.path || !req.fallbackPath) return { cards: [] }
  let res: unknown
  try {
    res = await ctx.rest<unknown>(req.path)
  } catch (err) {
    if (!shouldFallbackToCards(err)) throw err
    return ctx.rest<CardsPayload>(req.fallbackPath)
  }
  return isWorkstreamsSummaryPayload(res) ? res : ctx.rest<CardsPayload>(req.fallbackPath)
}

const paneHasLiveChecks = (summary: WorkstreamsSummaryPayload | null, data: CardsPayload | undefined) => (summary ? summaryHasLiveChecks(summary.workstreams) : hasLiveChecks(data?.workstreams))

const DISABLED_CARDS = { data: undefined, summary: null, scoped: [] as Card[], isError: false, loading: false }

// A disabled (unfocused) query renders the empty state: no skeleton, stale cards or error banner.
function paneCards(enabled: boolean, query: UseQueryResult<SidebarPayload>) {
  if (!enabled) return DISABLED_CARDS
  // Mixed-era read: a pre-rename gateway's `tenant` rows resolve to `workstream`.
  const raw = canonicalSidebarPayload(query.data)
  const summary = isWorkstreamsSummaryPayload(raw) ? raw : null
  const data = summary ? undefined : (raw as CardsPayload | undefined)
  const scoped: Card[] = Array.isArray(data?.cards) ? data.cards : []
  const isError = !!query.isError
  const loading = raw == null && !isError
  return { data, summary, scoped, isError, loading }
}

/** What the summary-mode pane body renders from. */
interface SummaryBodyArgs {
  ctx: PluginContext
  summary: WorkstreamsSummaryPayload
  status: string
  showAll: () => void
  ui: SidebarUi
  sessionId: unknown
  poll: number | false
  visible: boolean
  setLiveDetail: Dispatch<SetStateAction<LiveDetail>>
}

const summaryKey = (ws: WorkstreamSummary) => (typeof ws.workstream === 'string' && ws.workstream.trim()) || '__ungrouped'

// Collapsed workstreams render from their summary alone; each one fetches its cards only while expanded.
function summaryBody(a: SummaryBodyArgs): ReactNode {
  const n = summaryFilterCounts(a.summary.workstreams, a.summary.counts)
  if (!n.all) return <SidebarEmpty icon="inbox" title="No Factonio cards yet" text="Workstreams started in this session appear here." />
  const shown = filterWorkstreamSummaries(a.summary.workstreams, a.status)
  if (!shown.length) {
    return <SidebarEmpty icon="filter" title="No active workstreams" text={`Every workstream in this scope is complete (${n.cards} cards).`} cta="Show all" onCta={a.showAll} />
  }
  return shown.map((ws: WorkstreamSummary) => <SummaryWorkstream key={summaryKey(ws)} ctx={a.ctx} summary={ws} sessionId={a.sessionId} ui={a.ui} poll={a.poll} visible={a.visible} setLiveDetail={a.setLiveDetail} />)
}

function paneWorkstreams(a: PaneBodyArgs): ReactNode {
  const { ctx, scoped, byWorkstream, states, status, data } = a
  const visibleCards = sidebarCards(scoped, byWorkstream, status, states.held, data?.workstreams, readyTrail(a.ui.trail))
  if (!visibleCards.length) {
    return <SidebarEmpty icon="filter" title="No active workstreams" text={`Every workstream in this scope is complete (${scoped.length} cards).`} cta="Show all" onCta={a.showAll} />
  }
  // A workstream's own repos match first, so an overlapping sibling repo (`acme/a-b` vs `acme/a`) cannot win;
  // sibling repos still strip the prefix of workstreams with no repo of their own.
  const own = new Map([...byWorkstream].map(([t, cs]) => [t, workstreamRepoCandidates(t, [workstreamMeta(data?.workstreams, t)?.repo], data?.arenas, cs)]))
  const all = [...own.values()].flat()
  const reposOf = (t: string) => [...(own.get(t) ?? []), ...all]
  const ui: SidebarUi = { ...a.ui, workstreams: data?.workstreams, arenas: data?.arenas }
  return groupWorkstreams(byWorkstream, visibleCards, [], states.byWorkstream).map((ws: ReturnType<typeof groupWorkstreams>[number]) =>
    <Workstream key={ws.workstream || '__ungrouped'} ctx={ctx} ws={{ ...ws, name: wsName(ws.workstream, reposOf(ws.workstream)) }} ui={ui} />
  )
}

function paneBody(a: PaneBodyArgs): ReactNode {
  if (a.loading) return <SidebarSkeleton />
  if (a.summary) return summaryBody({ ...a, summary: a.summary, ui: { ...a.ui, workstreams: undefined, arenas: undefined } })
  if (!a.scoped.length) return <SidebarEmpty icon="inbox" title="No Factonio cards yet" text="Workstreams started in this session appear here." />
  return paneWorkstreams(a)
}

function staleCardsBanner(isError: boolean, dataUpdatedAt: number, hasData: boolean) {
  if (!isError) return null
  const updated = Number(dataUpdatedAt) || 0
  const mins = updated ? Math.max(0, Math.round((Date.now() - updated) / 60000)) : null
  const text = hasData
    ? `Couldn’t refresh cards. Showing results from ${mins == null ? 'earlier' : `${mins} min ago`}; retrying every 15s.`
    : 'Couldn’t refresh cards; retrying every 15s.'
  return <div className="fc-sb-banner" role="status"><Icon name="attention" /><span>{text}</span></div>
}

function headerCounts(loading: boolean, summary: WorkstreamsSummaryPayload | null, scoped: Card[], byWorkstream: Map<string, Card[]>, states: WsStates, data: CardsPayload | undefined, trail: SidebarUi['trail']): HeaderCounts | null {
  if (loading) return null
  if (summary) {
    const { all, active, hot } = summaryFilterCounts(summary.workstreams, summary.counts)
    return { all, active, hot }
  }
  const ws = workstreamFilterCounts([...states.byWorkstream.values()])
  // Held workstreams needing action have no attention card, so neither the backend nor the local
  // card count includes them: they add on top of whichever count is used.
  const heldAttention = [...states.held].filter(t => states.byWorkstream.get(t) === 'attention').length
  // With no cards in scope nothing can need attention, whatever the payload's counts say.
  const hot = scoped.length ? hotAttention(data?.counts?.unresolved_attention, statusCounts(scoped, byWorkstream, data?.workstreams, readyTrail(trail)).attention) + heldAttention : 0
  return { ...ws, hot }
}

// Strictly scoped to the focused session; with none focused, no cards are requested at all.
export function ThreadCardsPane({ ctx, visible = true }: { ctx: PluginContext; visible?: boolean }) {
  const sessionId = useValue(focusedSessionAtom())
  const [status, setStatus] = usePersistedChoice(ctx, 'sidebar.status', SIDEBAR_FILTERS, 'all')
  const [wsOpen, setWsOpen] = useState<OpenMap>({})
  const [discOpen, setDiscOpen] = useState<OpenMap>({})
  const [cardOpen, setCardOpen] = useState<OpenMap>({})
  const [stageOpen, setStageOpen] = useState<Readonly<Record<string, string>>>({})
  const [trailOpen, setTrailOpen] = useState<OpenMap>({})
  const { live, setLive, setLiveDetail, poll, nowMs } = usePaneCadence(!!visible, sessionId)

  const req = sidebarWorkstreamsRequest(sessionId)
  const query = useQuery({
    queryKey: [...req.queryKey],
    queryFn: () => fetchSidebar(ctx, req),
    enabled: req.enabled,
    refetchInterval: req.enabled ? poll : false
  })
  const { data, summary, scoped, isError, loading } = paneCards(req.enabled, query)
  // Summary mode reads each expanded workstream's governing_trail instead of polling the global trail.
  const legacyTrail = shouldPollLegacySidebarTrail(req.enabled, summary, data)
  const trailQuery = useQuery({
    queryKey: TRAIL_QUERY_KEY,
    queryFn: () => (legacyTrail ? ctx.rest<TrailPayload>(`/trail?limit=${TRAIL_LIMIT}`) : Promise.resolve<TrailPayload>({ decisions: [] })),
    enabled: legacyTrail,
    refetchInterval: legacyTrail ? poll : false
  })
  const trail = sidebarTrail(trailQuery, useQueryClient())
  // Derived from the latest payload: switches the poll / clock on the next render (React's
  // "adjust state while rendering" pattern, guarded so it settles in one pass).
  const isLive = !!visible && paneHasLiveChecks(summary, data)
  if (isLive !== live) setLive(isLive)
  const byWorkstream = groupBy(scoped, (c: Card) => c.workstream || '')
  const states = workstreamStates(byWorkstream, data?.workstreams, trail)
  // Running-card timers tick from the snapshot's arrival, only while visible, focused and healthy.
  const cardAnchorMs = cardTimerAnchorMs(!!visible && req.enabled, isError, query.dataUpdatedAt)
  const ui = { status, wsOpen, setWsOpen, discOpen, setDiscOpen, cardOpen, setCardOpen, stageOpen, setStageOpen, trail, trailOpen, setTrailOpen, nowMs, cardAnchorMs }
  const body = paneBody({ ctx, loading, scoped, byWorkstream, states, status, data, showAll: () => setStatus('all'), ui, summary, sessionId, poll, visible: !!visible, setLiveDetail })
  const banner = staleCardsBanner(isError, query.dataUpdatedAt, query.data != null)

  return <div className="fc-sb" data-scope="thread" data-visible={String(!!visible)}>
    <SidebarHeader n={headerCounts(loading, summary, scoped, byWorkstream, states, data, trail)} status={status} setStatus={setStatus} />
    {loading ? <div className="fc-sb-progress" role="progressbar" aria-label="Loading cards" /> : null}
    {banner}
    <div className="fc-sb-body" aria-busy={loading ? 'true' : 'false'}>{body}</div>
  </div>
}
