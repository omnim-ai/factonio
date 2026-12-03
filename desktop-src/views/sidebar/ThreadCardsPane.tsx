import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { focusedSessionAtom, usePersistedChoice } from '../../api/host'
import { TRAIL_QUERY_KEY, sidebarTrail } from '../../api/queries'
import { useEffect, useQuery, useQueryClient, useState, useValue } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { cardTimerAnchorMs } from '../../pure/cardTimers'
import { hasLiveChecks } from '../../pure/checkTimers'
import { CARDS_POLL_MS, LIVE_CHECKS_POLL_MS, LIVE_TICK_MS, TRAIL_LIMIT } from '../../pure/constants'
import { groupBy } from '../../pure/formatters'
import { SIDEBAR_FILTERS, hotAttention, sidebarCards, sidebarCardsRequest, workstreamFilterCounts } from '../../pure/sidebar'
import { effectiveWsState, groupWorkstreams, statusCounts, wsState } from '../../pure/workstreams'
import type { Card, CardsPayload, TrailPayload } from '../../types/domain'
import { SidebarEmpty, SidebarHeader, SidebarSkeleton } from './SidebarHeader'
import type { HeaderCounts } from './SidebarHeader'
import { Workstream, workstreamMeta, workstreamTrail } from './Workstream'
import type { SidebarUi } from './Workstream'

type OpenMap = Readonly<Record<string, boolean>>

/** Each tenant's effective state and the tenants whose all-done cards are still held by a unit. */
interface WsStates { byTenant: Map<string, string>; held: Set<string> }

function workstreamStates(byTenant: Map<string, Card[]>, data: CardsPayload | undefined, trail: SidebarUi['trail']): WsStates {
  const states: WsStates = { byTenant: new Map(), held: new Set() }
  for (const [t, cs] of byTenant) {
    const meta = workstreamMeta(data?.workstreams, t)
    const { wsTrail } = workstreamTrail(trail, t)
    const state = effectiveWsState(cs, meta, wsTrail)
    states.byTenant.set(t, state)
    if (state !== wsState(cs, meta, wsTrail)) states.held.add(t)
  }
  return states
}

// /trail rows by tenant once the trail is ready (merged PR settlement); none while loading or failed.
const readyTrail = (trail: SidebarUi['trail']) => (trail?.status === 'ready' ? trail.byTenant : undefined)

/** The filter / disclosure state the pane body renders from. */
interface PaneBodyArgs {
  ctx: PluginContext
  loading: boolean
  scoped: Card[]
  byTenant: Map<string, Card[]>
  states: WsStates
  status: string
  data: CardsPayload | undefined
  showAll: () => void
  ui: Omit<SidebarUi, 'workstreams' | 'arenas'>
}

// The GET /cards poll: faster while a live Mechanical Verification run is visible, off while hidden.
const cardsPoll = (visible: boolean, live: boolean) => (visible ? (live ? LIVE_CHECKS_POLL_MS : CARDS_POLL_MS) : false)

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

const DISABLED_CARDS = { data: undefined, scoped: [] as Card[], isError: false, loading: false }

// A disabled (unfocused) query renders the empty state: no skeleton, stale cards or error banner.
function paneCards(enabled: boolean, query: UseQueryResult<CardsPayload>) {
  if (!enabled) return DISABLED_CARDS
  const data = query.data
  const scoped: Card[] = Array.isArray(data?.cards) ? data.cards : []
  const isError = !!query.isError
  const loading = data == null && !isError
  return { data, scoped, isError, loading }
}

function paneWorkstreams(a: PaneBodyArgs): ReactNode {
  const { ctx, scoped, byTenant, states, status, data } = a
  const visibleCards = sidebarCards(scoped, byTenant, status, states.held, data?.workstreams, readyTrail(a.ui.trail))
  if (!visibleCards.length) {
    return <SidebarEmpty icon="filter" title="No active workstreams" text={`Every workstream in this scope is complete (${scoped.length} cards).`} cta="Show all" onCta={a.showAll} />
  }
  const repos = [...new Set(scoped.filter((c: Card) => c.pr?.repo).map((c: Card) => c.pr!.repo))]
  const ui: SidebarUi = { ...a.ui, workstreams: data?.workstreams, arenas: data?.arenas }
  return groupWorkstreams(byTenant, visibleCards, repos, states.byTenant).map((ws: ReturnType<typeof groupWorkstreams>[number]) =>
    <Workstream key={ws.tenant || '__ungrouped'} ctx={ctx} ws={ws} ui={ui} />
  )
}

function paneBody(a: PaneBodyArgs): ReactNode {
  if (a.loading) return <SidebarSkeleton />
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

function headerCounts(loading: boolean, scoped: Card[], byTenant: Map<string, Card[]>, states: WsStates, data: CardsPayload | undefined, trail: SidebarUi['trail']): HeaderCounts | null {
  if (loading) return null
  const ws = workstreamFilterCounts([...states.byTenant.values()])
  // Held workstreams needing action have no attention card, so neither the backend nor the local
  // card count includes them: they add on top of whichever count is used.
  const heldAttention = [...states.held].filter(t => states.byTenant.get(t) === 'attention').length
  // With no cards in scope nothing can need attention, whatever the payload's counts say.
  const hot = scoped.length ? hotAttention(data?.counts?.unresolved_attention, statusCounts(scoped, byTenant, data?.workstreams, readyTrail(trail)).attention) + heldAttention : 0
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
  const [live, setLive] = useState(false)
  const poll = cardsPoll(!!visible, live)
  const nowMs = useLiveClock(live)

  const req = sidebarCardsRequest(sessionId)
  const query = useQuery({
    queryKey: [...req.queryKey],
    // Never calls `ctx.rest` without a scoped path, even when a disabled query is run directly.
    queryFn: () => (req.path ? ctx.rest<CardsPayload>(req.path) : Promise.resolve<CardsPayload>({ cards: [] })),
    enabled: req.enabled,
    refetchInterval: req.enabled ? poll : false
  })
  const trailQuery = useQuery({
    queryKey: TRAIL_QUERY_KEY,
    queryFn: () => (req.enabled ? ctx.rest<TrailPayload>(`/trail?limit=${TRAIL_LIMIT}`) : Promise.resolve<TrailPayload>({ decisions: [] })),
    enabled: req.enabled,
    refetchInterval: req.enabled ? poll : false
  })
  const trail = sidebarTrail(trailQuery, useQueryClient())

  const { data, scoped, isError, loading } = paneCards(req.enabled, query)
  // Derived from the latest payload: switches the poll / clock on the next render (React's
  // "adjust state while rendering" pattern, guarded so it settles in one pass).
  const isLive = !!visible && hasLiveChecks(data?.workstreams)
  if (isLive !== live) setLive(isLive)
  const byTenant = groupBy(scoped, (c: Card) => c.tenant || '')
  const states = workstreamStates(byTenant, data, trail)
  // Running-card timers tick from the snapshot's arrival, only while visible, focused and healthy.
  const cardAnchorMs = cardTimerAnchorMs(!!visible && req.enabled, isError, query.dataUpdatedAt)
  const ui = { status, wsOpen, setWsOpen, discOpen, setDiscOpen, cardOpen, setCardOpen, stageOpen, setStageOpen, trail, trailOpen, setTrailOpen, nowMs, cardAnchorMs }
  const body = paneBody({ ctx, loading, scoped, byTenant, states, status, data, showAll: () => setStatus('all'), ui })
  const banner = staleCardsBanner(isError, query.dataUpdatedAt, data != null)

  return <div className="fc-sb" data-scope="thread" data-visible={String(!!visible)}>
    <SidebarHeader n={headerCounts(loading, scoped, byTenant, states, data, trail)} status={status} setStatus={setStatus} />
    {loading ? <div className="fc-sb-progress" role="progressbar" aria-label="Loading cards" /> : null}
    {banner}
    <div className="fc-sb-body" aria-busy={loading ? 'true' : 'false'}>{body}</div>
  </div>
}
