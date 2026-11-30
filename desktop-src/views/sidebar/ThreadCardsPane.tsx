import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { usePersistedChoice } from '../../api/host'
import { TRAIL_QUERY_KEY, sidebarTrail } from '../../api/queries'
import { host, useQuery, useQueryClient, useState, useValue } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { CARDS_POLL_MS, PHASE_FILTERS, SCOPES, STATUS_FILTERS, STATUS_TILES, TRAIL_LIMIT } from '../../pure/constants'
import { groupBy } from '../../pure/formatters'
import { filterCards, groupWorkstreams, statusCounts } from '../../pure/workstreams'
import type { Card, CardsPayload, TrailPayload } from '../../types/domain'
import { SidebarEmpty, SidebarHeader, SidebarSkeleton } from './SidebarHeader'
import { Workstream } from './Workstream'
import type { SidebarUi } from './Workstream'

type OpenByMode = Record<'other' | 'done', Readonly<Record<string, boolean>>>

/** The scope / filter / disclosure state the pane body renders from. */
interface PaneBodyArgs {
  ctx: PluginContext
  thread: boolean
  sessionId: string | null
  loading: boolean
  scoped: Card[]
  byTenant: Map<string, Card[]>
  status: string
  phase: string
  data: CardsPayload | undefined
  setScope: (scope: string) => void
  clearFilters: () => void
  ui: Omit<SidebarUi, 'workstreams' | 'arenas'>
}

// Initial scope follows focus; an explicit user choice sticks even when focus changes.
function paneScope(scopeChoice: string | null, sessionId: string | null) {
  const scope = scopeChoice || (sessionId ? 'thread' : 'all')
  const thread = scope === 'thread'
  return { scope, thread, enabled: !thread || !!sessionId }
}

const cardsQueryKey = (thread: boolean, sessionId: string | null) => ['factonio', 'cards', thread ? (sessionId || '__unfocused__') : 'all']

function paneCards(enabled: boolean, query: UseQueryResult<CardsPayload>) {
  const data = enabled ? query.data : undefined
  const scoped: Card[] = Array.isArray(data?.cards) ? data.cards : []
  const isError = enabled && !!query.isError
  const loading = enabled && data == null && !isError
  return { data, scoped, isError, loading }
}

function filterEmptyText(status: string, phase: string, count: number) {
  const s = Object.fromEntries(STATUS_TILES.map(([v, l]) => [v, v === 'all' ? '' : l]))[status] || ''
  const p = phase === 'all' ? '' : phase[0]!.toUpperCase() + phase.slice(1)
  return `${[s, p].filter(Boolean).join(' · ')} hides all ${count} cards in this scope.`
}

function paneWorkstreams(a: PaneBodyArgs): ReactNode {
  const { ctx, scoped, byTenant, status, phase, data } = a
  const visibleCards = filterCards(scoped, byTenant, status, phase)
  if (!visibleCards.length) {
    return <SidebarEmpty icon="filter" title="No cards match these filters" text={filterEmptyText(status, phase, scoped.length)} cta="Clear filters" onCta={a.clearFilters} />
  }
  const repos = [...new Set(scoped.filter((c: Card) => c.pr?.repo).map((c: Card) => c.pr!.repo))]
  const ui: SidebarUi = { ...a.ui, workstreams: data?.workstreams, arenas: data?.arenas }
  return groupWorkstreams(byTenant, visibleCards, repos).map((ws: ReturnType<typeof groupWorkstreams>[number]) =>
    <Workstream key={ws.tenant || '__ungrouped'} ctx={ctx} ws={ws} ui={ui} />
  )
}

function paneBody(a: PaneBodyArgs): ReactNode {
  if (a.thread && !a.sessionId) {
    return <SidebarEmpty icon="thread" title="No thread in focus" text="Open a chat thread to see its Factonio cards, or browse every session." cta="Switch to All sessions" onCta={() => a.setScope('all')} />
  }
  if (a.loading) return <SidebarSkeleton />
  if (!a.scoped.length && a.thread) {
    return <SidebarEmpty icon="inbox" title="No cards in this thread" text="Factonio hasn’t created cards for this thread yet." cta="Show All sessions" onCta={() => a.setScope('all')} />
  }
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

export function ThreadCardsPane({ ctx, visible = true }: { ctx: PluginContext; visible?: boolean }) {
  const sessionId = useValue(host.state.focusedStoredSessionId) || null
  const [scopeChoice, setScope] = usePersistedChoice(ctx, 'sidebar.scope', SCOPES, null)
  const [status, setStatusChoice] = usePersistedChoice(ctx, 'sidebar.status', STATUS_FILTERS, 'all')
  const [phase, setPhase] = usePersistedChoice(ctx, 'sidebar.phase', PHASE_FILTERS, 'all')
  const [wsOpenByMode, setWsOpenByMode] = useState<OpenByMode>({ other: {}, done: {} })
  const [discOpenByMode, setDiscOpenByMode] = useState<OpenByMode>({ other: {}, done: {} })
  const [cardOpen, setCardOpen] = useState<Readonly<Record<string, boolean>>>({})
  // Workstream, framing-strip, delivery-unit and round-history overrides are partitioned by
  // filter mode (Done vs everything else), and the Done partition is reset on entry, so
  // entering Done always opens every disclosure while returning to All/Active/Attention
  // restores the user's earlier choices there.
  const doneMode = status === 'done' ? 'done' : 'other'
  const wsOpen = wsOpenByMode[doneMode] || {}
  const setWsOpen = (next: Readonly<Record<string, boolean>>) => setWsOpenByMode({ ...wsOpenByMode, [doneMode]: next })
  const discOpen = discOpenByMode[doneMode] || {}
  const setDiscOpen = (next: Readonly<Record<string, boolean>>) => setDiscOpenByMode({ ...discOpenByMode, [doneMode]: next })
  const setStatus = (next: string) => {
    if (next === 'done' && status !== 'done') {
      setWsOpenByMode({ ...wsOpenByMode, done: {} })
      setDiscOpenByMode({ ...discOpenByMode, done: {} })
    }
    setStatusChoice(next)
  }

  const { scope, thread, enabled } = paneScope(scopeChoice, sessionId)
  const poll = visible ? CARDS_POLL_MS : false
  const query = useQuery({
    queryKey: cardsQueryKey(thread, sessionId),
    queryFn: () => ctx.rest<CardsPayload>(thread ? `/cards?session_id=${encodeURIComponent(String(sessionId))}` : '/cards'),
    enabled,
    refetchInterval: poll
  })
  const [trailOpen, setTrailOpen] = useState<Readonly<Record<string, boolean>>>({})
  const trailQuery = useQuery({
    queryKey: TRAIL_QUERY_KEY,
    queryFn: () => ctx.rest<TrailPayload>(`/trail?limit=${TRAIL_LIMIT}`),
    refetchInterval: poll
  })
  const trail = sidebarTrail(trailQuery, useQueryClient())

  const { data, scoped, isError, loading } = paneCards(enabled, query)
  const byTenant = groupBy(scoped, (c: Card) => c.tenant || '')
  const n = loading ? null : statusCounts(scoped, byTenant)
  const clearFilters = () => {
    setStatus('all')
    setPhase('all')
  }

  const ui = { status, phase, wsOpen, setWsOpen, discOpen, setDiscOpen, cardOpen, setCardOpen, trail, trailOpen, setTrailOpen }
  const body = paneBody({ ctx, thread, sessionId, loading, scoped, byTenant, status, phase, data, setScope, clearFilters, ui })
  const banner = staleCardsBanner(isError, query.dataUpdatedAt, data != null)

  return <div className="fc-sb" data-scope={scope} data-visible={String(!!visible)}>
    <SidebarHeader n={n} scope={scope} setScope={setScope} status={status} setStatus={setStatus} phase={phase} setPhase={setPhase} />
    {loading ? <div className="fc-sb-progress" role="progressbar" aria-label="Loading cards" /> : null}
    {banner}
    <div className="fc-sb-body" aria-busy={loading ? 'true' : 'false'}>{body}</div>
  </div>
}
