// The `Work` tab (`?tab=work`, aliases `inbox` and `workstreams`): Active (what needs the owner and what is moving) or, with
// a `status`, All (the whole history), under one Repository filter, beside the selected gate (`item`) or the Inspector
// (`ws` [+ `unit`, `stage`]). From a 1100 px container the two sit side by side, each scrolling on its own; below it the
// list shows alone until something is picked, then the detail alone with `Back to Work` (CSS, `data-picked`).
import type { PluginContext } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { useKeptForms } from '../../api/carried'
import { useStatusQuery } from '../../api/live'
import { answerEndsFor, useAnswerEnds, useShownAfter } from '../../api/workerAnswer'
import { laneOf } from '../../api/lanes'
import { navigatePage, useRoute } from '../../api/routes'
import { useEffect, useState } from '../../api/runtime'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import type { InboxItemV2, WorkRowV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { ItemLinks } from '../inbox/InboxItem'
import { InterventionCard } from '../inbox/InterventionCard'
import { GateList } from '../inbox/InboxView'
import { AnswerReceipt } from '../inbox/WorkerAnswer'
import { Inspector } from '../workstreams/Inspector'
import { useWorkstreamsRoute } from '../workstreams/route'
import type { Go, WsRoute } from '../workstreams/route'
import { useRepos } from '../workstreams/data'
import { RepoSelect, WorkstreamsList } from '../workstreams/WorkstreamsList'
import { ActiveList } from './ActiveList'
import type { Folds } from './ActiveList'
import { useActiveIndex, useWorkActive } from './data'
import type { ActiveIndex } from './data'
import { useArrival, usePanes } from './panes'
import type { Place, Selection } from './panes'
import { ReadNotes, heldQuery } from './ReadNotes'
import type { Read } from './ReadNotes'

/** The `status` of All without a status filter; no `status` is Active. */
const ANY_STATUS = 'all'

const BackToWork = ({ onBack }: { onBack: () => void }) =>
  <button type="button" className="fc2-link fc2-work-back" data-action="back-to-work" onClick={onBack}>{'Back to Work'}</button>

/** A gate: its intervention card (the card's actions, drafts and supporting material), then its ways out. */
function GateDetail({ ctx, item }: { ctx: PluginContext; item: InboxItemV2 }) {
  return <article className="fc2-work-item" data-needs={item.needs_you ? 'true' : 'false'} data-lane={laneOf(item)} data-id={item.id} data-kind={item.kind}>
    <InterventionCard key="card" ctx={ctx} item={item} />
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
function SelectedGate({ ctx, id, asked }: { ctx: PluginContext; id: string; asked: boolean }) {
  const { status, inbox, paused } = useGlobalInbox(ctx)
  return <CapabilityGate status={status} requires={['v2_inbox']} surface="This gate" onRetry={() => { void status.refetch() }}>
      {() => <>
        <ReadNotes key="reads" reads={inbox.data === undefined ? [] : [{ id: 'inbox', what: 'the list', query: inbox }]} paused={paused} />
        <ScreenState key="gate" query={heldQuery(inbox)} onRetry={() => { void inbox.refetch() }}>
          {data => {
            const item = data.items.find(i => i.id === id)
            // Keyed by gate: switching gates resets gate-local state (open disclosures, a draft's status, the detail page).
            return item === undefined ? <ClosedGate key={id} ctx={ctx} id={id} unsure={inbox.isError || paused || asked} /> : <GateDetail key={item.id} ctx={ctx} item={item} />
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
    {'item' in sel ? <SelectedGate key="d" ctx={ctx} id={sel.item} asked={index?.unlisted.has(sel.item) === true} /> : <Inspector key="d" ctx={ctx} ws={sel.ws} route={route} go={goIn(sel.ws, go)} place={place} />}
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
  if (item !== null) return { sel: { item }, picked: true }
  return ws !== null ? { sel: { ws, unit }, picked: true } : { sel: shown, picked: false }
}

const SECTIONS = ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'] as const

/** The row a selection belongs to: its Workstream's, else the one holding the selected item. */
function rowOf(sel: Selection, index: ActiveIndex | null): string | null {
  if (sel === null || index === null) return null
  const rows = [...SECTIONS.flatMap(kind => index.group(kind).rows), ...index.outside.rows]
  return rows.find(r => ('ws' in sel ? r.workstream === sel.ws : r.items.some(i => i.id === sel.item)))?.id ?? null
}

/** All: the history and its status filter, whose route says `all` where the list says none. */
function History({ ctx, route, go, current }: { ctx: PluginContext; route: WsRoute; go: Go; current: { ws: string | null; unit: string | null } }) {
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

interface ToolbarProps { ctx: PluginContext; view: View; index: ActiveIndex | null; repo: string | null; onView: (view: string) => void; onRepo: (repo: string | null) => void }

const Toolbar = ({ ctx, view, index, repo, onView, onRepo }: ToolbarProps) => <div className="fc2-filters fc2-work-bar">
  <Seg key="v" label="View" value={view} onChange={onView} options={[{ value: 'active', label: 'Active', count: index?.active ?? null }, { value: 'all', label: 'All', count: index?.all ?? null }]} />
  <RepoSelect key="r" ctx={ctx} value={repo} onChange={onRepo} />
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

/** The disclosures of the shown Workstream's detail (kept in `folds`, by Workstream) and the Unit last opened in it.
 * Both are Maps: a name from the route is never a property name. */
function usePlace(sel: Selection, selected: string | null, stage: string | null, folds: Folds, onFold: (name: string, open: boolean) => void) {
  const [from, setFrom] = useState<ReadonlyMap<string, string>>(new Map())
  const { ws, unit } = sel !== null && 'ws' in sel ? sel : { ws: null, unit: null }
  useEffect(() => { if (ws !== null && unit !== null) setFrom(f => new Map(f).set(ws, unit)) }, [ws, unit])
  const named = (name: string) => `${ws ?? ''}\u0000${name}`
  const onOwn: Place['onFold'] = (name, open) => onFold(named(name), open)
  const arrival = useArrival({ shown: selected ?? '', ws, unit, stage }, onOwn)
  const { link, aim } = arrival
  const place: Place = { fold: name => folds.get(named(name)), onFold: arrival.onHand, from: ws === null ? null : from.get(ws) ?? null, link, aim }
  return { place, arrival }
}

/** A move that only changes what is listed. */
const isFilter = (next: Partial<WsRoute>): boolean => next.ws === undefined && next.unit === undefined && next.stage === undefined

export function WorkView({ ctx }: { ctx: PluginContext }) {
  const [route, goTo] = useWorkstreamsRoute()
  const { item } = useRoute()
  const { query, paused, served } = useWorkActive(ctx, route.repo)
  const index = useActiveIndex(ctx, route.repo, query)
  const view: View = !served ? 'limited' : route.status === null ? 'active' : 'all'
  const { sel, picked } = useSelection(ctx, view, index)
  const [folds, setFolds] = useState<Folds>(new Map())
  const [history, setHistory] = useState(ANY_STATUS)
  const filters = { status: route.status, repo: route.repo }
  const row = rowOf(sel, index)
  const onFold = (name: string, open: boolean) => setFolds(f => new Map(f).set(name, open))
  const selected = sel === null ? null : JSON.stringify(sel)
  const { place, arrival } = usePlace(sel, selected, route.stage, folds, onFold)
  const panes = usePanes(selected, row, picked, arrival)
  useKeptForms(ctx)
  const leave = (to: Parameters<typeof navigatePage>[0]) => { answerEndsFor(ctx).forgetSettled(); navigatePage(to) }
  const go: Go = next => {
    // Into a Unit of the shown Workstream and back is no leaving: what was just answered there stays said.
    if (sel === null || !('ws' in sel) || next.ws !== sel.ws) answerEndsFor(ctx).forgetSettled()
    if (isFilter(next)) arrival.tell({ kind: 'filter' }, () => goTo(next))
    else if (next.unit != null) arrival.tell({ opener: panes.openerFor(next.unit) }, () => goTo(next))
    else goTo(next)
  }
  // The view and the Repository change what is listed, never what is selected.
  const relist = (next: Partial<typeof filters>) => arrival.tell({ kind: 'filter' }, () => leave({ tab: 'work', ...route, item, ...next }))
  const onView = (next: string) => {
    if (next === view) return
    if (route.status !== null) setHistory(route.status)
    relist({ status: next === 'all' ? history : null })
  }
  const onRepo = (repo: string | null) => relist({ repo })
  return <div className="fc2-work" data-picked={picked ? 'true' : 'false'} data-view={view}>
    <div key="list" ref={panes.listRef} className="fc2-work-list" tabIndex={-1} role="region" aria-label="Work list" onScroll={panes.onScroll}>
      {view === 'limited' ? <Limited key="limited" ctx={ctx} sel={sel} route={route} go={go} onPick={id => leave({ tab: 'work', ...filters, item: id })} />
        : <Toolbar key="bar" ctx={ctx} view={view} index={index} repo={route.repo} onView={onView} onRepo={onRepo} />}
      <ListReads key="reads" ctx={ctx} view={view} query={query} paused={paused} repo={route.repo} selected={sel !== null} onAll={() => onRepo(null)} />
      {view === 'all' ? <History key="all" ctx={ctx} route={route} go={go} current={currentOf(sel)} /> : null}
      {view === 'active' ? <ActiveList key="active" ctx={ctx} query={query} fresh={!query.isError && !paused} index={index} repo={route.repo} current={row} picked={picked}
        folds={folds} onFold={onFold}
        onPick={r => leave({ tab: 'work', ...filters, ...targetOf(r) })} /> : null}
    </div>
    <div key="detail" ref={panes.detailRef} className="fc2-work-detail" tabIndex={-1} role="region" aria-label="Selected work" onScroll={panes.onDetailScroll}>
      <Detail ctx={ctx} sel={sel} index={index} route={route} go={go} place={place} onBack={() => leave({ tab: 'work', ...filters })} />
    </div>
  </div>
}
