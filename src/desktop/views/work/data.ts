// The Work index read (`GET /v2/work/active`): the served groups, and the same groups without what the owner already
// decided here. Membership, order, summaries and counts are the server's.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useActionExecutor } from '../../api/actions'
import { inLane } from '../../api/lanes'
import { useCapabilityQuery } from '../../api/live'
import { getWorkActive, parseV2Error, v2Key } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { InboxItemV2, WorkActiveResponse, WorkRowV2, WorkstreamSummaryV2 } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'

const NO_ROUTE: ReadonlySet<number | null> = new Set([404, 405])

const activeKey = (repo: string | null) => v2Key('work', 'active', repo ?? '')

/** The index of one Repository (`null`: all). `served` is false on a backend without the route. */
export function useWorkActive(ctx: PluginContext, repo: string | null) {
  const { enabled, query, paused } = useCapabilityQuery<WorkActiveResponse>(ctx, 'v2_work_active', {
    queryKey: activeKey(repo), queryFn: () => getWorkActive(ctx, repo === null ? {} : { repo }),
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

/** The served groups of `repo`, less every decision recorded here since: it leaves the counts at once and stays out of
 * them, whichever of the index and the Inbox is read again first. */
export function useActiveIndex(ctx: PluginContext, repo: string | null, data: WorkActiveResponse | undefined): ActiveIndex | null {
  const executor = useActionExecutor(ctx)
  const needs = inLane(useGlobalInbox(ctx).inbox.data?.items ?? [], 'needs_you')
  if (data === undefined) return null
  const idsOf = (items: readonly InboxItemV2[]): ReadonlySet<string> => new Set(items.map(i => i.id))
  const asked = idsOf(needs)
  const open = idsOf(executor.pending(needs))
  const listed = idsOf(executor.listed(needs))
  const standing: StandingOf = id => {
    if (open.has(id)) return 'open'
    if (asked.has(id)) return listed.has(id) ? 'receipt' : 'gone'
    const left = executor.left(id, activeKey(repo))
    return left === 'spent' ? 'gone' : left ?? 'open'
  }
  const sections = new Map(data.groups.map(g => [String(g.kind), sectionOf(g.rows, standing)]))
  const group = (kind: string): Section => sections.get(kind) ?? { rows: [], decisions: 0 }
  return {
    group, outside: sectionOf(data.outside.rows, standing), all: data.all_count, partial: data.partial,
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
