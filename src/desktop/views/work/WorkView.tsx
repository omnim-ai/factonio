// The `Work` tab (`?tab=work`, aliases `inbox` and `workstreams`): Active (what needs the owner and what is moving) or, with
// a `status`, All (the whole history, searched), under one Repository filter, beside the selected gate (`item`) or the Inspector
// (`ws` [+ `unit`, `stage`]). From a 1100 px container the two sit side by side, each scrolling on its own; below it the
// list shows alone until something is picked, then the detail alone with `Back to Work` (CSS, `data-picked`).
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { useActionExecutor } from '../../api/actions'
import { useKeptForms } from '../../api/carried'
import { useStatusQuery } from '../../api/live'
import { answerEndsFor, useAnswerEnds, useShownAfter } from '../../api/workerAnswer'
import { laneOf } from '../../api/lanes'
import { navigatePage, useRoute } from '../../api/routes'
import { useEffect, useState } from '../../api/runtime'
import { useRequestScope } from '../../api/scope'
import { hasCapability } from '../../api/v2'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import type { Keep } from '../../components/Disclosure'
import type { InboxItemV2, WorkRowV2 } from '../../types/api.generated'
import { DepartedQuestions } from '../directives/DecisionCard'
import { useGlobalInbox } from '../inbox/data'
import { ItemLinks } from '../inbox/InboxItem'
import { InterventionCard } from '../inbox/InterventionCard'
import { GateList } from '../inbox/InboxView'
import { AnswerReceipt } from '../inbox/WorkerAnswer'
import { Inspector } from '../workstreams/Inspector'
import { useWorkstreamsRoute } from '../workstreams/route'
import type { Go, WsRoute } from '../workstreams/route'
import { useRepos, useTaxonomy, useWorkstreamDetail } from '../workstreams/data'
import { RepoSelect, WorkstreamsList } from '../workstreams/WorkstreamsList'
import { ActiveList } from './ActiveList'
import { AllFilters, AllList } from './AllList'
import { searchOf, useHistory } from './allData'
import { useActiveIndex, useWorkActive } from './data'
import type { ActiveIndex } from './data'
import { DoneNote, DonePane, ReviewButton, useBulk } from './DoneReview'
import type { Bulk } from './DoneReview'
import { newPanes, openerFor, usePanes } from './panes'
import type { Reads, Selection } from './panes'
import { ReadNotes, heldQuery } from './ReadNotes'
import type { Read } from './ReadNotes'
import { useVisit } from './visits'
import type { Place, Visited } from './visits'

/** The `status` of All without a status filter; no `status` is Active. */
const ANY_STATUS = 'all'

const BackToWork = ({ onBack }: { onBack: () => void }) =>
  <button type="button" className="fc2-link fc2-work-back" data-action="back-to-work" onClick={onBack}>{'Back to Work'}</button>

/** A gate: its intervention card (the card's actions, drafts and supporting material), then its ways out. */
function GateDetail({ ctx, item, keep }: { ctx: PluginContext; item: InboxItemV2; keep: Keep }) {
  return <article className="fc2-work-item" data-needs={item.needs_you ? 'true' : 'false'} data-lane={laneOf(item)} data-id={item.id} data-kind={item.kind}>
    <InterventionCard key="card" ctx={ctx} item={item} keep={keep} />
    <ItemLinks key="links" ctx={ctx} item={item} />
  </article>
}

function Calm({ title, help }: { title: string; help: string }) {
  return <div className="fc2-calm" data-empty="not-found" role="status">
    <h3 key="h" className="fc2-calm-title">{title}</h3>
    <p key="p" className="fc2-help">{help}</p>
  </div>
}

/** A gate that is not in the inbox: how the owner's answer to it ended, else that it closed, unless this inbox cannot tell. */
function ClosedGate({ ctx, id, unsure }: { ctx: PluginContext; id: string; unsure: boolean }) {
  const { end } = useShownAfter(ctx, id, null)
  if (end !== null) return <AnswerReceipt ctx={ctx} end={end} />
  if (unsure) return <Calm title="That gate could not be checked" help="The Inbox as last read does not show it. It may still be open." />
  return <Calm title="That gate is closed" help="It was handled since this link was made." />
}

/** The routed (or default) gate from the global inbox; a link to a gate that has since closed says so. `asked`: the list
 * still asks for a gate this inbox does not hold. */
function SelectedGate({ ctx, id, asked, keep }: { ctx: PluginContext; id: string; asked: boolean; keep: Keep }) {
  const { status, inbox, paused } = useGlobalInbox(ctx)
  return <CapabilityGate status={status} requires={['v2_inbox']} surface="This gate" onRetry={() => { void status.refetch() }}>
      {() => <>
        <ReadNotes key="reads" reads={inbox.data === undefined ? [] : [{ id: 'inbox', what: 'the list', query: inbox }]} paused={paused} />
        <ScreenState key="gate" query={heldQuery(inbox)} onRetry={() => { void inbox.refetch() }}>
          {data => {
            const item = data.items.find(i => i.id === id)
            // Keyed by gate: switching gates resets gate-local state (open disclosures, a draft's status, the detail page).
            return <DepartedQuestions key={id} ctx={ctx} items={item ? [item] : []} place="page">
              {item === undefined ? <ClosedGate ctx={ctx} id={id} unsure={inbox.isError || paused || asked} /> : <GateDetail ctx={ctx} item={item} keep={keep} />}
            </DepartedQuestions>
          }}
        </ScreenState>
      </>}
    </CapabilityGate>
}

/** The detail's own moves name the Workstream it shows, routed or shown by default; an explicit `ws` still wins. */
const goIn = (ws: string, go: Go): Go => next => go({ ws, ...next })

/** `Back to Work` sits outside every load state, so a failing read never strands a narrow page on the detail. */
function Detail({ ctx, sel, index, route, go, place, onBack }: { ctx: PluginContext; sel: Selection; index: ActiveIndex | null; route: WsRoute; go: Go; place: Place; onBack: () => void }) {
  if (sel === null) return <Calm title="Nothing is selected" help="Pick a gate or a workstream on the left." />
  return <>
    <BackToWork key="back" onBack={onBack} />
    {'item' in sel ? <SelectedGate key="d" ctx={ctx} id={sel.item} asked={index?.unlisted.has(sel.item) === true} keep={place} /> : <Inspector key="d" ctx={ctx} ws={sel.ws} route={route} go={goIn(sel.ws, go)} place={place} />}
  </>
}

/** A loose row holds exactly its item. */
const targetOf = (row: WorkRowV2): { readonly item: string } | { readonly ws: string; readonly unit: null } =>
  (row.workstream === null ? { item: row.items[0]?.id ?? row.id } : { ws: row.workstream, unit: null })

/** The row shown by default: the first that needs the owner, kept while it still does, so a newer one never takes the
 * place of what is being read or typed. */
function useHeldRow(rows: readonly WorkRowV2[]): WorkRowV2 | undefined {
  const [held, setHeld] = useState<string | null>(null)
  const row = rows.find(r => r.id === held) ?? rows[0]
  const id = row?.id ?? null
  useEffect(() => { setHeld(id) }, [id])
  return row
}

type View = 'active' | 'all' | 'limited'

const viewOf = (served: boolean, status: string | null): View => (!served ? 'limited' : status === null ? 'active' : 'all')

const gateTarget = (item: string | null | undefined): Selection => (item == null ? null : { item })

/** What was just answered, on its Workstream when the list has rows for those. */
function useAnswered(ctx: PluginContext, view: View): Selection {
  const ends = useAnswerEnds(ctx)
  const id = ends.latest()
  const ws = id === null || view === 'limited' ? null : ends.get(id)?.item.workstream ?? null
  return ws === null ? gateTarget(id) : { ws, unit: null }
}

/** Shown with nothing picked: what was just answered (its receipt), else the first that needs the owner; All has none. */
function useDefault(ctx: PluginContext, view: View, index: ActiveIndex | null): Selection {
  const answered = useAnswered(ctx, view)
  const row = useHeldRow(index?.group('needs_you').rows ?? [])
  const gates = useActionExecutor(ctx).listed(useGlobalInbox(ctx).inbox.data?.items ?? [])
  if (answered !== null) return answered
  if (view === 'limited') return gateTarget(gates[0]?.id)
  return view === 'all' || row === undefined ? null : targetOf(row)
}

/** `item`, else `ws` [+ `unit`], else the default detail (wide layouts only). */
function useSelection(ctx: PluginContext, view: View, index: ActiveIndex | null): { sel: Selection; picked: boolean } {
  const { item, ws, unit } = useRoute()
  const shown = useDefault(ctx, view, index)
  const gates = useGlobalInbox(ctx).inbox.data?.items
  // Keep the default detail mounted for its result, until the owner picks another row or view.
  const [held, setHeld] = useState<{ view: View; sel: Selection } | null>(null)
  useEffect(() => {
    if (item !== null || ws !== null || (held && held.view !== view)) {
      if (held) setHeld(null)
    } else if (!held && shown && gates?.some(i => i.kind === 'decision' && ('item' in shown ? i.id === shown.item : i.workstream === shown.ws))) setHeld({ view, sel: shown })
  }, [held, view, item, ws, shown, gates])
  if (item !== null) return { sel: { item }, picked: true }
  const current = held?.view === view ? held.sel : shown
  return ws !== null ? { sel: { ws, unit }, picked: true } : { sel: current, picked: false }
}

const SECTIONS = ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'] as const

/** The row a selection belongs to: its Workstream's, else the one holding the selected item. */
function rowOf(sel: Selection, index: ActiveIndex | null, view: View): string | null {
  if (view === 'all' && sel !== null && 'ws' in sel) return sel.ws // Every Workstream has a row in All.
  if (sel === null || index === null) return null
  const rows = [...SECTIONS.flatMap(kind => index.group(kind).rows), ...index.outside.rows]
  return rows.find(r => ('ws' in sel ? r.workstream === sel.ws : r.items.some(i => i.id === sel.item)))?.id ?? null
}

/** All on a backend without its search: the history and its status filter, whose route says `all` where the list says none. */
function OlderHistory({ ctx, route, go, current }: { ctx: PluginContext; route: WsRoute; go: Go; current: { ws: string | null; unit: string | null } }) {
  const toAll: Go = next => go('status' in next ? { ...next, status: next.status ?? ANY_STATUS } : next)
  return <WorkstreamsList ctx={ctx} route={{ ...route, status: route.status === ANY_STATUS ? null : route.status }} go={toAll} current={current} shared />
}

/** A backend without the Work index: both lists as they were, said plainly. */
function Limited({ ctx, sel, route, go, onPick }: { ctx: PluginContext; sel: Selection; route: WsRoute; go: Go; onPick: (item: string) => void }) {
  const { status } = useStatusQuery(ctx)
  // Nothing is known of the backend yet: one state for both lists.
  if (status.data === undefined) {
    return <div data-twice={sel === null ? undefined : 'true'}><ScreenState query={status} onRetry={() => { void status.refetch() }}>{() => null}</ScreenState></div>
  }
  return <>
    <p key="n" className="fc2-help" role="status" data-part="limited">{'The Active view needs a newer Factonio backend. Every gate and Workstream is listed instead.'}</p>
    <CapabilityGate key="gates" status={status} requires={['v2_inbox']} surface="Needs you">
      {() => <GateList ctx={ctx} current={sel !== null && 'item' in sel ? sel.item : null} onPick={onPick} />}
    </CapabilityGate>
    <WorkstreamsList key="ws" ctx={ctx} route={{ ...route, status: route.status === ANY_STATUS ? null : route.status }} go={go} current={currentOf(sel)} />
  </>
}

const currentOf = (sel: Selection) => (sel !== null && 'ws' in sel ? sel : { ws: null, unit: null })

interface ToolbarProps { ctx: PluginContext; view: View; index: ActiveIndex | null; repo: string | null; onView: (view: string) => void; onRepo: (repo: string | null) => void; children?: ReactNode }

const Toolbar = ({ ctx, view, index, repo, onView, onRepo, children }: ToolbarProps) => <div className="fc2-filters fc2-work-bar">
  <Seg key="v" label="View" value={view} onChange={onView} options={[{ value: 'active', label: 'Active', count: index?.active ?? null }, { value: 'all', label: 'All', count: index?.all ?? null }]} />
  <RepoSelect key="r" ctx={ctx} value={repo} onChange={onRepo} />
  {children}
</div>

/** The list pane's reads: the status it is gated by, the index (its rows, and the counts beside All), the Repositories of
 * its filter, and the Inbox its counts are checked against. The older lists state their own. */
function ListReads({ ctx, view, query, paused, repo, selected, onAll }: {
  ctx: PluginContext; view: View; query: Read['query']; paused: boolean; repo: string | null; selected: boolean; onAll: () => void
}) {
  const { status, inbox } = useGlobalInbox(ctx)
  const repos = useRepos(ctx)
  const all = repo === null ? null : <button key="a" type="button" className="fc2-link" data-action="all-repositories" onClick={onAll}>{'Show all repositories'}</button>
  const index: Read[] = view === 'limited' ? [] : [
    { id: 'index', what: view === 'all' ? 'the Active and All counts' : 'the list', query, whole: view === 'active', more: all }, { id: 'inbox', what: 'the decisions', query: inbox, twice: selected }]
  const known: Read[] = status.data === undefined ? [] : [{ id: 'status', what: 'the Factonio status', query: status }]
  return <ReadNotes reads={[...index, { id: 'repos', what: 'the Repositories', query: repos }, ...known]} paused={paused && view === 'active'} />
}

/** A move that only changes what is listed. */
const isFilter = (next: Partial<WsRoute>): boolean => next.ws === undefined && next.unit === undefined && next.stage === undefined

interface Filters { readonly status: string | null; readonly repo: string | null }

/** What changes the route: from the detail (`go`), from the list, and its filters, which never change what is selected. */
function useMoves(ctx: PluginContext, { sel, view, visited, onLeave }: { sel: Selection; view: View; visited: Visited; onLeave: () => void }) {
  const [route, goTo] = useWorkstreamsRoute()
  const { item } = useRoute()
  const { tell, setAll, all } = visited
  const filters: Filters = { status: route.status, repo: route.repo }
  const leave = (to: Parameters<typeof navigatePage>[0]) => { onLeave(); answerEndsFor(ctx).forgetSettled(); navigatePage(to) }
  const go: Go = next => {
    // Into a Unit of the shown Workstream and back is no leaving: what was just answered there stays said.
    if (sel === null || !('ws' in sel) || next.ws !== sel.ws) answerEndsFor(ctx).forgetSettled()
    if (isFilter(next)) tell({ kind: 'filter' }, () => goTo(next))
    else if (next.unit != null) tell({ opener: openerFor(next.unit) }, () => goTo(next))
    else goTo(next)
  }
  const relist = (next: Partial<Filters>, clear = false) => tell({ kind: 'filter', clear }, () => leave({ tab: 'work', ...route, item, ...next }))
  return {
    route, go,
    onPick: (to: { readonly item?: string; readonly ws?: string }) => leave({ tab: 'work', ...filters, ...to }),
    onRepo: (repo: string | null) => relist({ repo }),
    onStatus: (status: string | null) => relist({ status: status ?? ANY_STATUS }),
    onView: (next: string) => {
      if (next === view) return
      if (route.status !== null) setAll(a => ({ ...a, status: route.status }))
      relist({ status: next === 'all' ? all.status ?? ANY_STATUS : null })
    },
    onClear: () => {
      if (route.repo !== null || route.status !== ANY_STATUS) relist({ repo: null, status: ANY_STATUS }, true)
      else setAll(a => ({ ...a, typed: '', asked: '' }))
    },
  }
}

/** The status All is filtered by; one this backend does not know filters nothing. */
function useStatusFilter(ctx: PluginContext, status: string | null): string | null {
  const known = useTaxonomy(ctx)?.workstream_statuses.map(e => e.code)
  return status === ANY_STATUS || (known !== undefined && !known.includes(status ?? '')) ? null : status
}

/** All, while it is shown: its filters for the toolbar, and the history by week, or on an older backend as it was. */
function useAll(ctx: PluginContext, isShown: boolean, { moves, sel, row, visited: { all, setAll }, toRow }: { moves: ReturnType<typeof useMoves>; sel: Selection; row: string | null; visited: Visited; toRow: (index: number) => void }) {
  const { route, go } = moves
  const status = useStatusFilter(ctx, route.status)
  const q = searchOf(all.asked)
  const history = useHistory(ctx, isShown ? { repo: route.repo, status, q } : null, all, setAll)
  if (!isShown) return { filters: null, list: null, read: null }
  if (!history.isServed) {
    return { filters: null, read: null, list: <>
      <p key="n" className="fc2-help" role="status" data-part="limited">{'Search and weeks need a newer Factonio backend. The history is listed as before.'}</p>
      <OlderHistory key="all" ctx={ctx} route={route} go={go} current={currentOf(sel)} />
    </> }
  }
  return {
    read: { data: history.data, isFetching: history.query.isFetching || history.isGrowing, isError: history.query.isError },
    filters: <AllFilters ctx={ctx} all={all} setAll={setAll} status={status} onStatus={moves.onStatus} onClear={moves.onClear} />,
    list: <AllList ctx={ctx} all={all} history={history} repo={route.repo} filtered={route.repo !== null || status !== null || q !== ''} current={row} toRow={toRow} onPick={r => moves.onPick(targetOf(r))} />,
  }
}

type PaneRead = Pick<Read['query'], 'data' | 'isError'> & { readonly isFetching?: boolean }

const readsOf = (ids: readonly string[], reads: readonly PaneRead[]): Reads =>
  ({ ids, isDrawn: reads.every(r => r.data !== undefined), isRest: reads.every(r => r.isFetching !== true && !r.isError) })

/** The reads that decide the rows and the height of each pane; `list`: the list's own (`id`), none on an older backend. */
function usePaneReads(ctx: PluginContext, sel: Selection, id: 'index' | 'history', list: PaneRead | null): { list: Reads; detail: Reads } {
  const { status, inbox, enabled } = useGlobalInbox(ctx)
  const repos = useRepos(ctx)
  const ws = currentOf(sel).ws
  const { query } = useWorkstreamDetail(ctx, ws ?? '', ws !== null && hasCapability(status.data, 'v2_workstreams'))
  const listed = [status, ...(list === null ? [] : [list])]
  const rows = readsOf(['status', id], listed)
  // The note of a failed Repository read stands above the rows, which do not need it.
  return { list: { ...rows, isRest: rows.isRest && !repos.isFetching }, detail: sel === null ? rows : readsOf(['status', 'inbox', 'detail'], [status, ...(enabled ? [inbox] : []), ...(ws === null ? [] : [query])]) }
}

/** Another connection or profile is another page, on what its own visits kept. */
export function WorkView({ ctx }: { ctx: PluginContext }) {
  const [isOpen, setOpen] = useState(false)
  useEffect(() => { setOpen(true) }, [])
  return <Work key={useRequestScope()} ctx={ctx} isSwitch={isOpen} />
}

interface ActiveProps extends Pick<Parameters<typeof ActiveList>[0], 'ctx' | 'query' | 'index' | 'repo' | 'onPick'> { isLive: boolean; row: string | null; picked: boolean; visited: Visited; bulk: Bulk }

/** The Active list; while a review stands in the detail's place no row is current, and the fold it was opened from stays as it is. */
const Active = ({ ctx, isLive, row, picked, visited, bulk, ...rest }: ActiveProps) => <ActiveList ctx={ctx} fresh={!rest.query.isError && isLive} current={bulk.isOpen ? null : row}
  picked={picked ? row : null} keep={visited.list} review={count => <ReviewButton ctx={ctx} count={count} bulk={bulk} />} {...rest} />

function Work({ ctx, isSwitch }: { ctx: PluginContext; isSwitch: boolean }) {
  const { repo, status, stage, section } = useRoute()
  const { query, paused, served } = useWorkActive(ctx, repo)
  const index = useActiveIndex(ctx, repo, query)
  const view = viewOf(served, status)
  const { sel, picked } = useSelection(ctx, view, index)
  const selected = sel === null ? null : JSON.stringify(sel)
  const visited = useVisit(ctx, { shown: selected ?? '', ...currentOf(sel), stage, section }, isSwitch)
  const row = rowOf(sel, index, view)
  const [panes] = useState(newPanes)
  const { arrival } = visited
  const bulk = useBulk(ctx, arrival.visit.id, repo, panes.listRef)
  const moves = useMoves(ctx, { sel, view, visited, onLeave: bulk.drop })
  const { route, go, onRepo } = moves
  useKeptForms(ctx)
  const { filters, list, read } = useAll(ctx, view === 'all', { moves, sel, row, visited, toRow: index => { panes.toRow(arrival, index) } })
  const reads = usePaneReads(ctx, sel, view === 'active' ? 'index' : 'history', view === 'active' ? query : read)
  usePanes({ selected, picked, movesList: view === 'all', rowOf: s => rowOf(s === null ? null : JSON.parse(s) as Selection, index, view), ...reads }, visited, panes)
  return <div className="fc2-work" data-picked={String(picked || bulk.isOpen)} data-view={view}>
    <div key="list" ref={panes.listRef} className="fc2-work-list" tabIndex={-1} role="region" aria-label="Work list" onFocus={() => { visited.note({ inDetail: false }) }} onScroll={() => { panes.scrolled(arrival, 'list') }}>
      {view === 'limited' ? <Limited key="limited" ctx={ctx} sel={sel} route={route} go={go} onPick={id => moves.onPick({ item: id })} />
        : <Toolbar key="bar" ctx={ctx} view={view} index={index} repo={repo} onView={moves.onView} onRepo={onRepo}>{filters}</Toolbar>}
      <ListReads key="reads" ctx={ctx} view={view} query={query} paused={paused} repo={repo} selected={sel !== null} onAll={() => onRepo(null)} />
      <DoneNote key="done" bulk={bulk} />
      {view === 'all' ? <div key="all">{list}</div> : null}
      {view === 'active' ? <Active key="active" ctx={ctx} query={query} isLive={!paused} index={index} repo={repo} row={row} picked={picked} visited={visited} bulk={bulk} onPick={r => moves.onPick(targetOf(r))} /> : null}
    </div>
    <div key="detail" ref={panes.detailRef} className="fc2-work-detail" hidden={bulk.isOpen} tabIndex={-1} role="region" aria-label="Selected work" onFocus={() => { visited.note({ inDetail: true }) }} onScroll={() => { panes.scrolled(arrival, 'top') }}>
      <Detail ctx={ctx} sel={sel} index={index} route={route} go={go} place={visited.place} onBack={() => moves.onPick({})} />
    </div>
    <DonePane key="done" bulk={bulk} repo={repo} />
  </div>
}
