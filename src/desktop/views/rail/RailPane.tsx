import type { PluginContext } from '@hermes/plugin-sdk'
import { inLane } from '../../api/lanes'
import { RAIL_SCOPES, clearRailFocus, focusedSessionAtom, onRailFocus, readRailFocus, useDisclosure, usePersistedChoice, usePersistedSet, usePinnedHeight } from '../../api/host'
import type { Disclosure, RailFocus, RailScope } from '../../api/host'
import { useStatusQuery } from '../../api/live'
import { pageHref } from '../../api/routes'
import { useEffect, useRef, useState, useValue } from '../../api/runtime'
import { parseV2Error, missingCapabilities } from '../../api/v2'
import { CapabilityNotice } from '../../components/Capability'
import { isDone } from '../../components/DoneSection'
import { PAUSED_NOTE, ScreenState } from '../../components/ScreenState'
import type { ScreenQuery } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import type { InboxResponse, TaxonomyResponse, WorkstreamListResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import { DepartedQuestions } from '../directives/DecisionCard'
import { NavLink } from './NavLink'
import { BeingHandled, Maintenance, isMarked } from './NeedsStack'
import { OutsideAsks, PendingNav } from './PendingRows'
import { RailWorkstream } from './RailWorkstream'
import type { ShownUnit } from './RailWorkstream'
import { ACTIVE_STATUSES, DISCLOSURE_KEY, DISCLOSURE_MAX, doneId, unitId, useRailRead, useSessionInbox, useTaxonomy } from './railData'
import { usePending } from './usePending'
import type { Asks } from './usePending'

/** Open quiet-lane items (`rail.items`; never a pending question), remembered across rail remounts (most recent kept). */
const OPEN_MAX = 24
export const RAIL_REQUIRES = ['v2_workstreams', 'v2_inbox'] as const
const FILTERS = ['active', 'all'] as const
const WHERE: Readonly<Record<RailScope, string>> = { session: 'in this chat', global: 'in any chat' }

/** The pending `rail.focus` reveal: read at mount and whenever `revealItem` stores one; `done` consumes it. */
function useRailFocus(ctx: PluginContext) {
  const [focus, setFocus] = useState<RailFocus | null>(() => readRailFocus(ctx))
  useEffect(() => onRailFocus(() => setFocus(readRailFocus(ctx))), [ctx])
  const done = () => {
    clearRailFocus(ctx)
    setFocus(null)
  }
  return { focus, done }
}

/**
 * True only when a successful inbox read lists its items and none serves `id` as needing you. A failed read (an
 * error result carrying the cached list, or no list at all) proves nothing, so the reveal stays pending.
 */
const confirmsAbsent = (answer: unknown, id: string): boolean => {
  const r = answer as { data?: { items?: unknown }; isError?: unknown; isSuccess?: unknown; error?: unknown } | null
  const items = r?.data?.items
  if (r === null || r.isError === true || r.isSuccess === false || r.error != null || !Array.isArray(items)) return false
  return !items.some((i: unknown) => {
    const row = i as { id?: unknown; needs_you?: unknown } | null
    return row?.id === id && row.needs_you === true
  })
}

/** True when a successful read that settled after the reveal (`at`) is the query's current answer. */
const settledAfter = (q: unknown, at: number): boolean => {
  const r = q as { isSuccess?: unknown; isFetching?: unknown; dataUpdatedAt?: unknown } | null
  return r !== null && r.isSuccess === true && r.isFetching !== true && typeof r.dataUpdatedAt === 'number' && r.dataUpdatedAt > at
}

/**
 * A reveal starts a fresh inbox read (TanStack's `refetch` cancels one already in flight); the reveal whose fresh
 * read, or any later settled successful read of the feed, lists its items without its item is returned, so that
 * request expires rather than waiting forever. A failed or rejected read keeps it pending until the feed recovers.
 */
function useAbsentReveal(focus: RailFocus | null, query: { refetch(): Promise<unknown> }): number | null {
  const [absent, setAbsent] = useState<number | null>(null)
  const queryRef = useRef(query)
  useEffect(() => { queryRef.current = query })
  const at = focus?.at ?? null
  const id = focus?.itemId ?? null
  useEffect(() => {
    const q = queryRef.current
    if (at === null || id === null || typeof q.refetch !== 'function') return undefined
    let live = true
    q.refetch().then(answer => { if (live && confirmsAbsent(answer, id)) setAbsent(at) }, () => undefined)
    return () => { live = false }
  }, [at, id])
  const recovered = at !== null && id !== null && settledAfter(query, at) && confirmsAbsent(query, id)
  useEffect(() => { if (recovered) setAbsent(at) }, [recovered, at])
  return absent
}

const activeCount = (counts: Readonly<Record<string, number>>) => [...ACTIVE_STATUSES].reduce((n, s) => n + (counts[s] ?? 0), 0)

interface Group { readonly label: string | null; readonly rows: readonly WorkstreamSummaryV2[] }

/** The workstreams the top bar's `Active | All` filter shows (those in `kept` always listed: a shown unit's, an open
 * review's), grouped `In this chat` / `Other chats` when the server marked them. */
function groupsOf(data: WorkstreamListResponse | undefined, scope: RailScope, filter: string, kept: readonly (string | null | undefined)[]): Group[] {
  const list = (data?.workstreams ?? []).filter(ws => filter === 'all' || ACTIVE_STATUSES.has(ws.status) || kept.includes(ws.workstream))
  if (scope !== 'global' || !isMarked(list)) return [{ label: null, rows: list }]
  return [{ label: 'In this chat', rows: list.filter(w => w.in_session === true) }, { label: 'Other chats', rows: list.filter(w => w.in_session !== true) }]
}

interface WorkstreamsProps { ctx: PluginContext; scope: RailScope; data: WorkstreamListResponse; groups: readonly Group[]; taxonomy: TaxonomyResponse | null; asks: Asks; open: Disclosure; shown: ShownUnit | null }

function Workstreams({ scope, data, groups, ...section }: WorkstreamsProps) {
  return [
    groups.every(g => g.rows.length === 0) ? <p key="none" className="fc2-rail-calm">{`Nothing is moving ${WHERE[scope]}. Describe a goal in chat to start a workstream.`}</p> : null,
    ...groups.flatMap(g => (g.rows.length === 0 ? [] : [
      g.label === null ? null : <h4 key={g.label} className="fc2-rail-group">{g.label}</h4>,
      ...g.rows.map(ws => <RailWorkstream key={ws.workstream} {...section} ws={ws} />),
    ])),
    data.has_more ? <NavLink key="more" className="fc2-nav-link fc2-rail-more" href={pageHref({ tab: 'work' })}>{'View all in dashboard'}</NavLink> : null,
  ]
}

/** The manual open/closed choices (workstreams, Done groups, units, stages) and the latest `Show unit`, which opens that
 * unit, its listed workstream and (for a done unit only) its Done group in place, all in one render. */
function useUnits(ctx: PluginContext, data: WorkstreamListResponse | undefined) {
  const open = useDisclosure(ctx, DISCLOSURE_KEY, DISCLOSURE_MAX)
  const [shown, setShown] = useState<ShownUnit | null>(null)
  const show = (workstream: string, unitKey: string) => {
    const unit = data?.workstreams.find(w => w.workstream === workstream)?.units.find(u => u.key === unitKey)
    if (unit === undefined) return
    open.set(workstream, true)
    open.set(unitId(workstream, unitKey), true)
    if (isDone(unit)) open.set(doneId(workstream), true)
    setShown({ workstream, id: unitId(workstream, unitKey) })
  }
  return { open, shown, show }
}

/** In `This chat`, a quiet scope switch while other chats have pending questions; never a navigation. */
function OtherChats({ box, here, scope, onOtherChats }: { box: InboxResponse; here: boolean; scope: RailScope; onOtherChats: () => void }) {
  const outside = scope === 'session' ? box.summary.outside_need_you_count ?? 0 : 0
  if (outside <= 0) return null
  return <p className="fc2-rail-calm" data-note="needs"><button type="button" className="fc2-link" data-action="other-chats" onClick={onOtherChats}>{here ? `${outside} more in other chats` : `${outside} need you in other chats`}</button></p>
}

const Idle = ({ scope }: { scope: RailScope }) => <div className="fc2-rail-empty" data-note="idle">
  <h3 key="h" className="fc2-calm-title">{scope === 'session' ? 'No workstreams in this chat yet' : 'No workstreams yet'}</h3>
  <p key="p" className="fc2-help">{'Describe a goal in chat to start one. Gates that need you appear here and on the Beacon.'}</p>
</div>

interface CockpitProps extends Omit<WorkstreamsProps, 'data'> {
  ws: ScreenQuery<WorkstreamListResponse>
  inbox: ScreenQuery<InboxResponse>
  onOtherChats: () => void
}

/** The scoped body: `Being handled · N`, `Maintenance · N` (items by served lane), then the workstreams with every
 * pending question in its place, then the questions outside them. A read that has not answered, or failed, says so
 * where its part belongs while the other shows; an empty scope is the idle card. */
function Cockpit({ ws, inbox, onOtherChats, ...list }: CockpitProps) {
  const { ctx, scope, taxonomy, asks } = list
  const open = usePersistedSet(ctx, 'rail.items', OPEN_MAX)
  const lanes = usePersistedSet(ctx, 'rail.lanes', 2)
  const box = inbox.data
  const idle = ws.data?.total_count === 0 && box?.items.length === 0
  const quiet = { ctx, taxonomy, onShowUnit: asks.onShowUnit, open, lanes }
  const session = useValue(focusedSessionAtom())
  return <div className="fc2-rail-list">
    <DepartedQuestions key={scope === 'session' ? `session ${session ?? ''}` : 'global'} ctx={ctx} place="rail" items={box?.items} />
    {box === undefined
      ? <section key="inbox" className="fc2-part" aria-label="Pending questions"><h3 key="h" className="fc2-outside-h">{'Pending questions'}</h3><ScreenState key="s" query={inbox}>{() => null}</ScreenState></section>
      : [<OtherChats key="other" box={box} here={asks.pending.items.length > 0} scope={scope} onOtherChats={onOtherChats} />,
        <BeingHandled key="handled" {...quiet} items={inLane(box.items, 'handled')} />,
        <Maintenance key="maintenance" {...quiet} items={inLane(box.items, 'maintenance')} />]}
    {ws.data === undefined ? <ScreenState key="ws-state" query={ws}>{() => null}</ScreenState> : idle ? <Idle key="idle" scope={scope} /> : <Workstreams key="ws" {...list} data={ws.data} />}
    <OutsideAsks key="outside" asks={asks} data={ws.data} />
  </div>
}

type Status = ReturnType<typeof useStatusQuery>['status']['data']

/** `This chat · N` (the session's served count; disabled with no focused chat) and `All chats · N` (`/status`). */
const scopeOptions = (focused: string | null, session: InboxResponse | undefined, status: Status) => [
  { value: 'session', label: 'This chat', count: focused === null ? null : session?.summary.need_you_count ?? null, need: true, disabled: focused === null },
  { value: 'global', label: 'All chats', count: status?.attention?.need_you_count ?? null, need: true },
]

/** `Active · N` and `All · N` from the served workstream list; no counts while it loads. */
const filterOptions = (data: WorkstreamListResponse | undefined) => [
  { value: 'active', label: 'Active', count: data === undefined ? null : activeCount(data.counts) },
  { value: 'all', label: 'All', count: data?.total_count ?? null },
]

/**
 * The persisted scope (`rail.scope`); no focused chat forces `All chats`. A reveal shows the scope that holds its
 * item at once and persists it, once per reveal (`at`); a manual choice cancels the pending reveal and wins.
 */
function useScope(ctx: PluginContext, focused: string | null, focus: RailFocus | null, cancelReveal: () => void) {
  const [chosen, setScope] = usePersistedChoice(ctx, 'rail.scope', RAIL_SCOPES, 'session')
  const [applied, setApplied] = useState<number | null>(null)
  const pending = focus !== null && focus.at !== applied ? focus : null
  const at = pending?.at ?? null
  const scope = pending?.scope ?? null
  useEffect(() => {
    if (at === null || scope === null) return
    setApplied(at)
    if (focused !== null && scope !== chosen) setScope(scope)
  }, [at, scope, focused, chosen, setScope])
  const choose = (next: string) => {
    if (focus !== null) cancelReveal()
    setScope(next)
  }
  const wanted = pending === null ? chosen as RailScope : pending.scope
  return [focused === null ? 'global' : wanted, choose] as const
}

/** `[capability]` when its read failed with `404` / `405` (an older backend without the route); never a 5xx or network error. */
const refusedRoute = (query: ScreenQuery<unknown>, capability: string): string[] => {
  const code = query.isError ? parseV2Error(query.error).status : null
  return code === 404 || code === 405 ? [capability] : []
}

/** The rail capabilities a loaded `/status` lacks, else those a rail read's `404` / `405` proves missing. */
function railMissing(status: Status, ws: ScreenQuery<unknown>, inbox: ScreenQuery<unknown>): string[] {
  const advertised = status === undefined ? [] : missingCapabilities(status, RAIL_REQUIRES)
  return advertised.length > 0 ? advertised : [...refusedRoute(ws, 'v2_workstreams'), ...refusedRoute(inbox, 'v2_inbox')]
}

/** Everything the rail reads and holds for one scope. Every read mounts at once: the rail renders from its own reads
 * while `/status` is pending or failed. */
function useRail(ctx: PluginContext, focused: string | null) {
  const { focus, done } = useRailFocus(ctx)
  const [scope, setScope] = useScope(ctx, focused, focus, done)
  const [filter, setFilter] = usePersistedChoice(ctx, 'rail.filter', FILTERS, 'active')
  const ws = useRailRead(ctx, 'workstreams', scope, focused)
  const inbox = useRailRead(ctx, 'inbox', scope, focused)
  const absent = useAbsentReveal(focus, inbox.query)
  const units = useUnits(ctx, ws.query.data)
  const groups = (kept: string | null) => groupsOf(ws.query.data, scope, filter, [units.shown?.workstream, kept])
  const pending = usePending({ ctx, scope: scope === 'session' ? `session ${focused ?? ''}` : 'global', box: inbox.query.data, disclosure: units.open,
    shown: kept => groups(kept).flatMap(g => g.rows), reveal: focus, absent, onRevealed: done })
  return { scope, setScope, filter, setFilter, ws, inbox, units, pending, groups: groups(pending.keptIn) }
}

/** Neither read answered: one state for both, a failure before a wait. */
const unread = (ws: ScreenQuery<unknown>, inbox: ScreenQuery<unknown>): ScreenQuery<unknown> => (!ws.isError && inbox.isError ? inbox : ws)

/** Cached content on show while live updates are paused or its last refresh failed. */
const isStale = (read: { query: ScreenQuery<unknown>; paused: boolean }): boolean => read.paused || (read.query.data !== undefined && read.query.isError)

function ScopedRail({ ctx, focused }: { ctx: PluginContext; focused: string | null }) {
  const { status } = useStatusQuery(ctx)
  const { scope, setScope, filter, setFilter, ws, inbox, units, pending, groups } = useRail(ctx, focused)
  const session = useSessionInbox(ctx, focused ?? '', focused !== null)
  const taxonomy = useTaxonomy(ctx)
  const pinHead = usePinnedHeight('--fc2-head-h')
  const missing = railMissing(status.data, ws.query, inbox.query)
  if (missing.length > 0) return <CapabilityNotice surface="The Factonio rail" missing={missing} />
  const asks: Asks = { ctx, taxonomy, pending, onShowUnit: units.show }
  return [
    <header key="head" ref={pinHead} className="fc2-rail-head">
      <Seg key="f" label="Workstreams shown" options={filterOptions(ws.query.data)} value={filter} onChange={setFilter} />
      <div key="s" className="fc2-rail-scope"><Seg label="Scope" options={scopeOptions(focused, session.query.data, status.data)} value={scope} onChange={setScope} /></div>
      <NavLink key="a" href={pageHref({})}>{'Dashboard'}</NavLink>
      {focused === null ? <p key="hint" className="fc2-rail-hint">{'No chat is focused, so every chat is shown.'}</p> : null}
      {status.data?.warning === undefined ? null : <p key="warning" className="fc2-note" role="status">{status.data.warning}</p>}
      <PendingNav key="p" pending={pending} />
    </header>,
    ws.query.data === undefined && inbox.query.data === undefined
      ? <ScreenState key="body" query={unread(ws.query, inbox.query)}>{() => null}</ScreenState>
      : <div key="body" className="fc2-content" data-state="content">
        {isStale(ws) || isStale(inbox) ? <p key="note" className="fc2-note" role="status">{PAUSED_NOTE}</p> : null}
        <Cockpit key="cockpit" ctx={ctx} scope={scope} groups={groups} taxonomy={taxonomy} asks={asks} open={units.open} shown={units.shown} ws={ws.query} inbox={inbox.query} onOtherChats={() => setScope('global')} />
      </div>,
  ]
}

/**
 * The Factonio sidebar: a cockpit beside the chat at every width. One slim sticky bar (`Active | All` workstreams,
 * the quieter `This chat | All chats` scope, `Dashboard ↗`, and while anything is pending its count with `Next`),
 * `Being handled`, then the workstreams: each pending question under the unit or stage it is about, and units that open
 * their Signal Spine in place. Only controls bearing `↗` change the main canvas.
 */
export function RailPane({ ctx }: { ctx: PluginContext }) {
  const session = useValue(focusedSessionAtom())
  const focused = typeof session === 'string' && session.trim() !== '' ? session : null
  return <div className="fc2-root fc2-rail">
    <ScopedRail ctx={ctx} focused={focused} />
  </div>
}
