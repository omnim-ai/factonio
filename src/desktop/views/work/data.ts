// The Work index read (`GET /v2/work/active`): the served groups, and the same groups without what the owner already
// decided here. Membership, order, summaries and counts are the server's.
import type { PluginContext, QueryKey, UseQueryResult } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { inLane } from '../../api/lanes'
import { useCapabilityQuery } from '../../api/live'
import { getOrCreate } from '../../api/registry'
import { getWorkActive, isRecord, parseV2Error, taxonomyLabel, v2Key } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { InboxResponse, WorkActiveResponse, WorkRowV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { useTaxonomy } from '../workstreams/data'

const NO_ROUTE: ReadonlySet<number | null> = new Set([404, 405])

/** The backend answered that it has no such route: an older one, not a failure. */
export const isMissingRoute = (query: Pick<UseQueryResult<unknown>, 'data' | 'isError' | 'error'>): boolean =>
  query.data === undefined && query.isError && NO_ROUTE.has(parseV2Error(query.error).status)

const isRow = (r: unknown): boolean => isRecord(r) && Array.isArray(r['items']) && r['items'].every(isRecord)
/** Has the rows a list is drawn from. */
export const hasRows = (group: unknown): boolean => isRecord(group) && Array.isArray(group['rows']) && group['rows'].every(isRow)
const isIndex = (d: unknown): boolean => isRecord(d) && Array.isArray(d['groups']) && d['groups'].every(hasRows) && hasRows(d['outside'])

/** `data` when it `is` what the page draws; else the read failed, in the host's own form (`parseV2Error`). */
export function readable<T>(data: T, is: (data: unknown) => boolean): T {
  if (!is(data)) throw new Error('200: {"detail":"Factonio sent an answer this page cannot read."}')
  return data
}

const activeKey = (repo: string | null) => v2Key('work', 'active', repo ?? '')

/** The index of one Repository (`null`: all). `served` is false on a backend without the route. */
export function useWorkActive(ctx: PluginContext, repo: string | null) {
  const { enabled, query, paused } = useCapabilityQuery<WorkActiveResponse>(ctx, 'v2_work_active', {
    queryKey: activeKey(repo), queryFn: async () => readable(await getWorkActive(ctx, repo === null ? {} : { repo }), isIndex),
  })
  return { query, paused, served: enabled && !isMissingRoute(query) }
}

export interface Section { readonly rows: readonly WorkRowV2[]; readonly decisions: number }
export interface ActiveIndex {
  readonly group: (kind: string) => Section
  readonly outside: Section
  readonly active: number
  readonly all: number
  readonly partial: boolean
  /** Decisions these rows ask for that a current Inbox does not list. */
  readonly unlisted: ReadonlySet<string>
  /** Both reads are good and at rest, and one asks for a decision the other does not. */
  readonly differs: boolean
  /** The Inbox does not stand against what these rows ask for (`standsWith`). */
  readonly agreed: boolean
}

/** Where a served ask stands here: `open`, recorded with its receipt still listed (`receipt`), recorded and gone, or gone
 * from the Inbox while another read still offers it (`unsure`). */
type Standing = 'open' | 'receipt' | 'gone' | 'unsure'
type StandingOf = (id: string) => Standing

/** A row without the asks recorded here: its served words name them, so they are said anew. */
function unspent(row: WorkRowV2, standing: StandingOf): WorkRowV2 {
  const asks = row.items.filter(i => i.lane === 'needs_you')
  const left = asks.filter(i => standing(i.id) === 'open')
  if (left.length === row.decision_count) return row
  const one = left.length === 1 ? left[0]?.label : undefined
  const said = left.length === 0 ? 'Decision recorded' : one ?? plural(left.length, 'decision', 'decisions')
  const doubt = asks.some(i => standing(i.id) === 'unsure') ? 'Recorded decision not confirmed' : null
  return { ...row, decision_count: left.length, summary: doubt === null ? said : `${said} \u00b7 ${doubt}`, uncertain: doubt ?? row.uncertain }
}

/** A Workstream keeps its row until the index is read again; a loose item goes with its ask and receipt. */
function sectionOf(served: readonly WorkRowV2[], standing: StandingOf): Section {
  const rows = served.filter(r => r.workstream !== null || r.decision_count === 0 || r.items.some(i => standing(i.id) !== 'gone')).map(r => unspent(r, standing))
  return { rows, decisions: rows.reduce((n, r) => n + r.decision_count, 0) }
}

const isCurrent = (query: Pick<UseQueryResult<unknown>, 'data' | 'isError'>, paused: boolean): boolean => query.data !== undefined && !query.isError && !paused

/** Whether the Inbox leaves the list's word on what needs the owner standing: its last read did not fail, its updates are
 * live, and the two do not ask for different decisions (`apart`). One still loading says nothing against it. */
const standsWith = (inbox: Pick<UseQueryResult<unknown>, 'isError'>, paused: boolean, apart: boolean): boolean => !inbox.isError && !paused && !apart

const idsOf = (items: readonly { readonly id: string }[]): ReadonlySet<string> => new Set(items.map(i => i.id))
const workstreamsOf = (of: readonly { readonly workstream: string | null }[]): ReadonlySet<string> => new Set(of.flatMap(o => (o.workstream === null ? [] : [o.workstream])))

/** What `read` finds in one served response, found once and shared by every row and hook that asks. */
function perResponse<R extends object, V extends object>(read: (response: R) => V): (response: R) => V {
  const found = new WeakMap<R, V>()
  return response => getOrCreate(found, response, () => read(response))
}

/** The decisions an Inbox read asks for: the items, their ids and the Workstreams they wait in. */
const askedIn = perResponse((r: InboxResponse) => {
  const needs = inLane(r.items, 'needs_you')
  return { needs, ids: idsOf(needs), workstreams: workstreamsOf(needs) }
})
const NONE_ASKED: ReturnType<typeof askedIn> = { needs: [], ids: new Set(), workstreams: new Set() }

/** What an index read names: the decisions of its rows, its Workstreams, and those outside its Finished group. */
const listedIn = perResponse((r: WorkActiveResponse) => {
  const rows = [...r.groups.flatMap(g => g.rows), ...r.outside.rows]
  return {
    asks: new Set(rows.flatMap(row => row.items.filter(i => i.lane === 'needs_you').map(i => i.id))), workstreams: workstreamsOf(rows),
    unfinished: workstreamsOf(r.groups.filter(g => g.kind !== 'finished').flatMap(g => g.rows)),
  }
})

/** The Inbox, and where each ask of the read at `key` stands against it and what was decided here. */
function useStandings(ctx: PluginContext) {
  const executor = useActionExecutor(ctx)
  const { inbox, paused } = useGlobalInbox(ctx)
  const asks = inbox.data === undefined ? NONE_ASKED : askedIn(inbox.data)
  const open = idsOf(executor.pending(asks.needs))
  const listed = idsOf(executor.listed(asks.needs))
  const standingIn = (key: QueryKey): StandingOf => id => {
    if (open.has(id)) return 'open'
    if (asks.ids.has(id)) return listed.has(id) ? 'receipt' : 'gone'
    const left = executor.left(id, key)
    return left === 'spent' ? 'gone' : left ?? 'open'
  }
  return { inbox, paused, asks, open, standingIn }
}

/** The served groups of `repo`, less every decision recorded here since: it leaves the counts at once and stays out of
 * them, whichever of the index and the Inbox is read again first. */
export function useActiveIndex(ctx: PluginContext, repo: string | null, query: UseQueryResult<WorkActiveResponse>): ActiveIndex | null {
  const { inbox, paused, asks: { needs, ids: asked }, open, standingIn } = useStandings(ctx)
  const { data } = query
  if (data === undefined) return null
  const standing = standingIn(activeKey(repo))
  const sections = new Map(data.groups.map(g => [String(g.kind), sectionOf(g.rows, standing)]))
  const { asks: named, workstreams } = listedIn(data)
  const unlisted = new Set(isCurrent(inbox, paused) ? [...named].filter(id => !asked.has(id) && standing(id) === 'open') : [])
  // Under a filter only the asks of a Workstream listed here can be missing: which others match is the server's to say.
  const unnamed = needs.some(i => open.has(i.id) && !named.has(i.id) && (repo === null || (i.workstream !== null && workstreams.has(i.workstream))))
  const apart = unlisted.size > 0 || unnamed
  const rest = isCurrent(inbox, paused) && isCurrent(query, paused) && inbox.isFetching !== true && query.isFetching !== true
  const group = (kind: string): Section => sections.get(kind) ?? { rows: [], decisions: 0 }
  return {
    group, outside: sectionOf(data.outside.rows, standing), all: data.all_count, partial: data.partial, unlisted, differs: rest && apart, agreed: standsWith(inbox, paused, apart),
    active: group('needs_you').rows.length + group('in_progress').rows.length,
  }
}

type Labelled = Pick<WorkstreamSummaryV2, 'workstream' | 'status_label' | 'finished'>

/** What each Workstream's status reads: `Finished` when its own read says so and neither the list on screen nor the Inbox
 * shows it with something left; else its served label. Called once per list: each read of the Inbox walks its items. */
export function useStatusLabels(ctx: PluginContext, repo: string | null): (w: Labelled) => string {
  const { query, paused } = useWorkActive(ctx, repo)
  const inbox = useGlobalInbox(ctx).inbox.data
  const asked = inbox === undefined ? NONE_ASKED.workstreams : askedIn(inbox).workstreams
  const unfinished = query.isError || paused || query.data === undefined ? NONE_ASKED.workstreams : listedIn(query.data).unfinished
  return w => (w.finished === true && !asked.has(w.workstream) && !unfinished.has(w.workstream) ? FINISHED : w.status_label)
}

/** What a Workstream reads once its work has settled; its served status stays as it is. */
export const FINISHED = 'Finished'

/** A row of the history read at `key` as `Active` has it: less what was decided here, and `Finished` only while neither the
 * list nor the Inbox shows it with something left. */
export function useHistoryRow(ctx: PluginContext, repo: string | null, key: QueryKey): (row: WorkRowV2) => WorkRowV2 {
  const { asks, standingIn } = useStandings(ctx)
  const { query, paused } = useWorkActive(ctx, repo)
  const unfinished = query.isError || paused || query.data === undefined ? NONE_ASKED.workstreams : listedIn(query.data).unfinished
  const taxonomy = useTaxonomy(ctx)
  const standing = standingIn(key)
  return served => {
    const row = unspent(served, standing)
    if (row.status_label !== FINISHED || row.workstream === null) return row
    const isOpen = asks.workstreams.has(row.workstream) || unfinished.has(row.workstream)
    return isOpen ? { ...row, status_label: taxonomyLabel(taxonomy, 'workstream_statuses', String(row.status)) } : row
  }
}
