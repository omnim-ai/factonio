// The Work index read (`GET /v2/work/active`): the served groups, and the same groups without what the owner already
// decided here. Membership, order, summaries and counts are the server's.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { inLane } from '../../api/lanes'
import { useStatusQuery, useV2Query } from '../../api/live'
import { getWorkActive, hasCapability, parseV2Error, v2Key } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, WorkActiveResponse, WorkRowV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'

const NO_ROUTE: ReadonlySet<number | null> = new Set([404, 405])

/** The index of one Repository (`null`: all). `served` is false on a backend without the route. */
export function useWorkActive(ctx: PluginContext, repo: string | null) {
  const { status } = useStatusQuery(ctx)
  const enabled = hasCapability(status.data, 'v2_work_active')
  const { query, paused } = useV2Query<WorkActiveResponse>(ctx, {
    queryKey: v2Key('work', 'active', repo ?? ''), queryFn: () => getWorkActive(ctx, repo === null ? {} : { repo }), enabled,
  })
  const missing = query.data === undefined && query.isError && NO_ROUTE.has(parseV2Error(query.error).status)
  return { query, paused, served: enabled && !missing }
}

export interface Section { readonly rows: readonly WorkRowV2[]; readonly decisions: number }
export interface ActiveIndex {
  readonly group: (kind: string) => Section
  readonly outside: Section
  readonly active: number
  readonly all: number
  readonly partial: boolean
}

type Spent = ReadonlySet<string>

/** A row without the asks recorded here (`spent`): its served words name them, so they are said anew. */
function unspent(row: WorkRowV2, spent: Spent): WorkRowV2 {
  const left = row.items.filter(i => i.lane === 'needs_you' && !spent.has(i.id))
  if (left.length === row.decision_count) return row
  const one = left.length === 1 ? left[0]?.label : undefined
  return { ...row, decision_count: left.length, summary: left.length === 0 ? 'Decision recorded' : one ?? plural(left.length, 'decision', 'decisions') }
}

function sectionOf(served: readonly WorkRowV2[], spent: Spent, hidden: Spent): Section {
  const rows = served.filter(r => r.decision_count === 0 || r.items.some(i => i.lane === 'needs_you' && !hidden.has(i.id))).map(r => unspent(r, spent))
  return { rows, decisions: rows.reduce((n, r) => n + r.decision_count, 0) }
}

/** The served groups, less every decision recorded here since: it leaves the counts at once, and its row with its last
 * ask unless a control still shows its receipt there (`listed`). */
export function useActiveIndex(ctx: PluginContext, data: WorkActiveResponse | undefined): ActiveIndex | null {
  const executor = useActionExecutor(ctx)
  const needs = inLane(useGlobalInbox(ctx).inbox.data?.items ?? [], 'needs_you')
  if (data === undefined) return null
  const without = (kept: readonly InboxItemV2[]): Spent => new Set(needs.filter(i => !kept.includes(i)).map(i => i.id))
  const spent = without(executor.pending(needs))
  const hidden = without(executor.listed(needs))
  const sections = new Map(data.groups.map(g => [String(g.kind), sectionOf(g.rows, spent, hidden)]))
  const group = (kind: string): Section => sections.get(kind) ?? { rows: [], decisions: 0 }
  return {
    group, outside: sectionOf(data.outside.rows, spent, hidden), all: data.all_count, partial: data.partial,
    active: group('needs_you').rows.length + group('in_progress').rows.length,
  }
}

type Labelled = Pick<WorkstreamSummaryV2, 'workstream' | 'status' | 'status_label' | 'latest_activity_ms'>

/** What a Workstream's status reads: the index's `Finished` while both reads show the same state, else its served label. */
export function useStatusLabel(ctx: PluginContext, w: Labelled): string {
  const finished = useWorkActive(ctx, null).query.data?.groups.find(g => g.kind === 'finished')?.rows
  const row = finished?.find(r => r.workstream === w.workstream)
  return row !== undefined && row.status === w.status && row.latest_activity_ms === w.latest_activity_ms ? row.status_label : w.status_label
}
