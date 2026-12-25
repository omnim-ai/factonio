// Rail, Beacon popover and `::your-turn` reads: the scoped `/v2` queries (session, or global with `focus_session`),
// the taxonomy cache and the served live-timer arithmetic. Keys sit under the feed's invalidation prefixes
// (`inbox`, `workstreams`, `workstream/<ws>`), so a change event refetches exactly these.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useV2Query } from '../../api/live'
import { useQuery } from '../../api/runtime'
import type { RailScope } from '../../api/host'
import { getWorkstream, getWorkstreams, parseV2Error, taxonomyOnce, taxonomyLabel, v2Key } from '../../api/v2'
import { readInbox } from '../../api/workerAnswer'
import type { InboxQuery, WorkstreamsQuery } from '../../api/v2'
import type { FramingStepV2, InboxResponse, TaxonomyResponse, UnitSummaryV2, WorkstreamDetailResponse, WorkstreamListResponse } from '../../types/api.generated'

/** The rail's `Active` filter, and the workstreams that start open: the served statuses not yet `done`. */
export const ACTIVE_STATUSES: ReadonlySet<string> = new Set(['needs_you', 'attention', 'in_progress', 'waiting'])
/** Manual open/closed choices of workstreams, Done groups, units and stages (`useDisclosure`). */
export const DISCLOSURE_KEY = 'rail.disclosure'
export const DISCLOSURE_MAX = 500

/** A workstream's `Done · N` identity: the leading control character keeps it apart from workstream, unit and stage ids. */
export const doneId = (workstream: string) => `\u0001done\u0000${workstream}`

/** A unit's identity across workstreams (unit keys repeat between workstreams), and one of its stages'. */
export const unitId = (workstream: string, unitKey: string) => `${workstream}\u0000${unitKey}`
export const stageId = (unit: string, stage: string) => `${unit}\u0000${stage}`

/** The served framing steps, or null on an older gateway that serves none. */
export const framingStepsOf = (ws: object): readonly FramingStepV2[] | null => {
  const steps = (ws as { framing_steps?: unknown }).framing_steps
  return Array.isArray(steps) && steps.length > 0 ? steps as FramingStepV2[] : null
}

export function useTaxonomy(ctx: PluginContext): TaxonomyResponse | null {
  return useQuery<TaxonomyResponse>({ queryKey: v2Key('meta', 'taxonomy'), queryFn: () => taxonomyOnce(ctx) }).data ?? null
}

/** The served inbox-kind label (raw code until the taxonomy loads or for an unknown kind). */
export const kindLabel = (taxonomy: TaxonomyResponse | null, kind: string) => taxonomyLabel(taxonomy, 'inbox_kinds', kind)

export const useSessionInbox = (ctx: PluginContext, session: string, enabled = true) => useV2Query<InboxResponse>(ctx, {
  queryKey: v2Key('inbox', 'session', session),
  queryFn: () => readInbox(ctx, { scope: 'session', session_id: session }),
  enabled,
})

type RailRead = 'workstreams' | 'inbox'
type Answer<K extends RailRead> = K extends 'inbox' ? InboxResponse : WorkstreamListResponse

const fetchRead = <K extends RailRead>(ctx: PluginContext, kind: K, query: InboxQuery & WorkstreamsQuery) =>
  (kind === 'inbox' ? readInbox(ctx, query) : getWorkstreams(ctx, query)) as Promise<Answer<K>>

/** The unfiltered global read's key: the same request (and cache entry) as the page's Inbox / Workstreams list. */
const globalKey = (kind: RailRead) => (kind === 'inbox' ? v2Key('inbox', 'global') : v2Key('workstreams', 'global', '', ''))

/**
 * One rail read in scope: `session` reads the focused chat; `global` reads every chat and, with a focused chat,
 * asks the server to mark `in_session` (`focus_session`). A backend that refuses `focus_session` (422) gets the
 * plain global read instead, so the rail shows a flat list; any other failure is surfaced as is.
 */
export function useRailRead<K extends RailRead>(ctx: PluginContext, kind: K, scope: RailScope, focused: string | null) {
  const marked = scope === 'global' && focused !== null
  const primary = useV2Query<Answer<K>>(ctx, {
    queryKey: scope === 'session' ? v2Key(kind, 'session', focused) : marked ? v2Key(kind, 'global', 'focus', focused) : globalKey(kind),
    queryFn: () => fetchRead(ctx, kind, scope === 'session' && focused !== null
      ? { scope: 'session', session_id: focused }
      : { scope: 'global', ...(focused === null ? {} : { focus_session: focused }) }),
  })
  const refused = marked && primary.query.data === undefined && primary.query.isError && parseV2Error(primary.query.error).status === 422
  const flat = useV2Query<Answer<K>>(ctx, { queryKey: globalKey(kind), queryFn: () => fetchRead(ctx, kind, { scope: 'global' }), enabled: refused })
  return refused ? flat : primary
}

/** One workstream's detail, read only while `enabled` (a section with an open unit). */
export const useWorkstreamDetail = (ctx: PluginContext, workstream: string, enabled: boolean) => useV2Query<WorkstreamDetailResponse>(ctx, {
  queryKey: v2Key('workstream', workstream),
  queryFn: () => getWorkstream(ctx, workstream),
  enabled,
})

/** Served live active seconds: `active_seconds + sum(now - anchor)` over the open runs (parallel lanes each count);
 * only for a served clock (a null `active_seconds` is unavailable and shows no time). */
export function liveSeconds(unit: { active_seconds: number; live_anchors_ms: UnitSummaryV2['live_anchors_ms'] }, nowMs: number): number {
  let ms = 0
  for (const a of unit.live_anchors_ms) ms += Math.max(0, nowMs - a)
  return unit.active_seconds + Math.floor(ms / 1000)
}
