// The summary-mode sidebar's Decision Trail inputs: the embedded `governing_trail` of an expanded
// workstream, its on-demand workstream-scoped `/trail` query, and when the legacy global poll runs.
import { TRAIL_LIMIT } from './constants'
import { groupBy } from './formatters'
import { supersededIds, trailDecisions } from './trail'
import type { TrailDecision, WorkstreamMeta } from '../types/domain'

/** A workstream-scoped `GET /trail` query; disabled (no path) unless active with a named workstream. */
export interface WorkstreamTrailRequest {
  enabled: boolean
  queryKey: readonly unknown[]
  path: string | null
}

const nameOf = (v: unknown): string => (typeof v === 'string' ? v.trim() : '')

export function workstreamTrailRequest(workstream: unknown, active: boolean, limit: number = TRAIL_LIMIT): WorkstreamTrailRequest {
  const ws = nameOf(workstream)
  const queryKey = ['factonio', 'workstream-trail', ws, limit]
  if (!active || !ws) return { enabled: false, queryKey, path: null }
  return { enabled: true, queryKey, path: `/trail?workstream=${encodeURIComponent(ws)}&limit=${limit}` }
}

/** `present: false` when the backend predates `governing_trail`; `rows: null` when the trail is unknown. */
export interface GoverningTrail {
  present: boolean
  rows: TrailDecision[] | null
}

export function governingTrailFromMeta(meta: WorkstreamMeta | null | undefined): GoverningTrail {
  if (!meta || !Object.hasOwn(meta, 'governing_trail')) return { present: false, rows: null }
  const rows = meta.governing_trail
  return { present: true, rows: Array.isArray(rows) ? trailDecisions({ decisions: rows }) : null }
}

/** The governing rows plus any already-loaded workstream `/trail` rows they lack (by `id`; the governing copy
 *  wins), newest first, so a Decisions drawer or TrailStrip that loaded a publish row an older backend left out
 *  of `governing_trail` still settles the sidebar. A row either snapshot reports superseded (`is_superseded` or a
 *  `supersedes_id` reference) is superseded in the result. An unknown (null) governing trail stays unknown (fail closed). */
export function withLoadedTrail(governing: TrailDecision[] | null, loaded: readonly TrailDecision[] | null | undefined): TrailDecision[] | null {
  if (governing == null || loaded == null) return governing
  const all = [...governing, ...loaded]
  const vetoed = supersededIds(all)
  const seen = new Set<unknown>()
  const rows: TrailDecision[] = []
  for (const d of all) {
    if (seen.has(d.id)) continue
    seen.add(d.id)
    rows.push(vetoed.has(d.id) ? { ...d, is_superseded: true } : d)
  }
  return trailDecisions({ decisions: rows })
}

/** The global `/trail?limit=` poll runs only for a pre-restart gateway's legacy `/cards` payload. */
export function shouldPollLegacySidebarTrail(reqEnabled: boolean, summary: unknown, legacyData: unknown): boolean {
  return reqEnabled && summary == null && legacyData != null
}

/** A sidebar trail view without its retry: rows indexed by workstream and card. */
export type TrailView =
  | { status: 'loading' | 'error'; byWorkstream: Map<string, TrailDecision[]>; byCard: Map<string, TrailDecision[]> }
  | { status: 'ready'; stale: boolean; byWorkstream: Map<string, TrailDecision[]>; byCard: Map<string, TrailDecision[]> }

/** `rows` null: loading, or error when `isError`. Rows key by canonical `workstream`, legacy `tenant`, else `workstream`. */
export function workstreamTrailView(rows: readonly TrailDecision[] | null | undefined, isError: boolean, workstream: string): TrailView {
  if (rows == null) return { status: isError ? 'error' : 'loading', byWorkstream: new Map(), byCard: new Map() }
  const byWorkstream = groupBy(rows, (d: TrailDecision) => nameOf(d.workstream) || nameOf(d.tenant) || workstream)
  const byCard = groupBy(rows.filter((d: TrailDecision) => nameOf(d.card_id)), (d: TrailDecision) => nameOf(d.card_id))
  return { status: 'ready', stale: isError, byWorkstream, byCard }
}
