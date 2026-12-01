import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { usePersistedChoice } from '../../api/host'
import { TRAIL_QUERY_KEY, sidebarTrail } from '../../api/queries'
import { host, useQuery, useQueryClient, useState, useValue } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { CARDS_POLL_MS, SIDEBAR_FILTERS, TRAIL_LIMIT } from '../../pure/constants'
import { groupBy } from '../../pure/formatters'
import { hotAttention, workstreamFilterCounts } from '../../pure/sidebar'
import { filterCards, groupWorkstreams, statusCounts, wsState } from '../../pure/workstreams'
import type { Card, CardsPayload, TrailPayload } from '../../types/domain'
import { SidebarEmpty, SidebarHeader, SidebarSkeleton } from './SidebarHeader'
import type { HeaderCounts } from './SidebarHeader'
import { Workstream } from './Workstream'
import type { SidebarUi } from './Workstream'

type OpenMap = Readonly<Record<string, boolean>>

/** The filter / disclosure state the pane body renders from. */
interface PaneBodyArgs {
  ctx: PluginContext
  loading: boolean
  scoped: Card[]
  byTenant: Map<string, Card[]>
  status: string
  data: CardsPayload | undefined
  showAll: () => void
  ui: Omit<SidebarUi, 'workstreams' | 'arenas'>
}

const cardsQueryKey = (sessionId: string | null) => ['factonio', 'cards', sessionId || 'all']

function paneCards(query: UseQueryResult<CardsPayload>) {
  const data = query.data
  const scoped: Card[] = Array.isArray(data?.cards) ? data.cards : []
  const isError = !!query.isError
  const loading = data == null && !isError
  return { data, scoped, isError, loading }
}

function paneWorkstreams(a: PaneBodyArgs): ReactNode {
  const { ctx, scoped, byTenant, status, data } = a
  const visibleCards = filterCards(scoped, byTenant, status, 'all')
  if (!visibleCards.length) {
    return <SidebarEmpty icon="filter" title="No active workstreams" text={`Every workstream in this scope is complete (${scoped.length} cards).`} cta="Show all" onCta={a.showAll} />
  }
  const repos = [...new Set(scoped.filter((c: Card) => c.pr?.repo).map((c: Card) => c.pr!.repo))]
  const ui: SidebarUi = { ...a.ui, workstreams: data?.workstreams, arenas: data?.arenas }
  return groupWorkstreams(byTenant, visibleCards, repos).map((ws: ReturnType<typeof groupWorkstreams>[number]) =>
    <Workstream key={ws.tenant || '__ungrouped'} ctx={ctx} ws={ws} ui={ui} />
  )
}

function paneBody(a: PaneBodyArgs): ReactNode {
  if (a.loading) return <SidebarSkeleton />
  if (!a.scoped.length) return <SidebarEmpty icon="inbox" title="No Factonio cards yet" text="Cards appear here once Factonio starts a workstream." />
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

function headerCounts(loading: boolean, scoped: Card[], byTenant: Map<string, Card[]>, data: CardsPayload | undefined): HeaderCounts | null {
  if (loading) return null
  const ws = workstreamFilterCounts([...byTenant.values()].map((cs: Card[]) => wsState(cs)))
  return { ...ws, hot: hotAttention(data?.counts?.unresolved_attention, statusCounts(scoped, byTenant).attention) }
}

// The focused session's cards; with no focused session, or none of its cards yet, every session's.
function useScopedCards(ctx: PluginContext, sessionId: string | null, poll: number | false) {
  const threadQuery = useQuery({
    queryKey: cardsQueryKey(sessionId),
    queryFn: () => ctx.rest<CardsPayload>(`/cards?session_id=${encodeURIComponent(String(sessionId))}`),
    enabled: !!sessionId,
    refetchInterval: poll
  })
  const threadCards = threadQuery.data?.cards
  const thread = !!sessionId && !(Array.isArray(threadCards) && threadCards.length === 0)
  const allQuery = useQuery({
    queryKey: cardsQueryKey(null),
    queryFn: () => ctx.rest<CardsPayload>('/cards'),
    enabled: !thread,
    refetchInterval: poll
  })
  return { query: thread ? threadQuery : allQuery, thread }
}

// Scoped to the focused session; with no focused session, or none of its cards, it falls back to every session.
export function ThreadCardsPane({ ctx, visible = true }: { ctx: PluginContext; visible?: boolean }) {
  const sessionId = useValue(host.state.focusedStoredSessionId) || null
  const [status, setStatus] = usePersistedChoice(ctx, 'sidebar.status', SIDEBAR_FILTERS, 'all')
  const [wsOpen, setWsOpen] = useState<OpenMap>({})
  const [discOpen, setDiscOpen] = useState<OpenMap>({})
  const [cardOpen, setCardOpen] = useState<OpenMap>({})
  const [stageOpen, setStageOpen] = useState<Readonly<Record<string, string>>>({})
  const [trailOpen, setTrailOpen] = useState<OpenMap>({})
  const poll = visible ? CARDS_POLL_MS : false

  const { query, thread } = useScopedCards(ctx, sessionId, poll)
  const trailQuery = useQuery({
    queryKey: TRAIL_QUERY_KEY,
    queryFn: () => ctx.rest<TrailPayload>(`/trail?limit=${TRAIL_LIMIT}`),
    refetchInterval: poll
  })
  const trail = sidebarTrail(trailQuery, useQueryClient())

  const { data, scoped, isError, loading } = paneCards(query)
  const byTenant = groupBy(scoped, (c: Card) => c.tenant || '')
  const ui = { status, wsOpen, setWsOpen, discOpen, setDiscOpen, cardOpen, setCardOpen, stageOpen, setStageOpen, trail, trailOpen, setTrailOpen }
  const body = paneBody({ ctx, loading, scoped, byTenant, status, data, showAll: () => setStatus('all'), ui })
  const banner = staleCardsBanner(isError, query.dataUpdatedAt, data != null)

  return <div className="fc-sb" data-scope={thread ? 'thread' : 'all'} data-visible={String(!!visible)}>
    <SidebarHeader n={headerCounts(loading, scoped, byTenant, data)} status={status} setStatus={setStatus} />
    {loading ? <div className="fc-sb-progress" role="progressbar" aria-label="Loading cards" /> : null}
    {banner}
    <div className="fc-sb-body" aria-busy={loading ? 'true' : 'false'}>{body}</div>
  </div>
}
