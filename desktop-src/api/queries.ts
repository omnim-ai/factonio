import type { QueryClient, QueryKey, UseQueryResult } from '@hermes/plugin-sdk'
import { TRAIL_LIMIT } from '../pure/constants'
import { groupBy } from '../pure/formatters'
import { describeSaveError } from '../pure/repos'
import { trailDecisions } from '../pure/trail'
import type { TrailDecision } from '../types/domain'
import { useRef, useState } from './runtime'

export const MODELS_QUERY_KEY = ['factonio', 'models']

export const REPOS_QUERY_KEY = ['factonio', 'repos']

export const TRAIL_QUERY_KEY = ['factonio', 'trail', TRAIL_LIMIT]

/** The slice of a query result `retryQuery` needs (feature-detected at runtime). */
export type RetryableQuery = Pick<UseQueryResult<unknown>, 'refetch'>

export function retryQuery(query: RetryableQuery | null | undefined, queryClient: QueryClient | null | undefined, queryKey: QueryKey) {
  if (typeof query?.refetch === 'function') return query.refetch()
  if (typeof queryClient?.invalidateQueries === 'function') return queryClient.invalidateQueries({ queryKey })
  return null
}

export function invalidateKeys(queryClient: QueryClient | null | undefined, keys: readonly QueryKey[]) {
  for (const queryKey of keys) {
    try { queryClient?.invalidateQueries?.({ queryKey }) } catch { /* refresh is best-effort */ }
  }
}

/** A failed action as surfaced by `describeSaveError`. */
export type ActionError = ReturnType<typeof describeSaveError>

export type ActionState<R> =
  | { status: 'idle' }
  | { status: 'busy' }
  | { status: 'ok'; result: R; at: number }
  | { status: 'error'; error: ActionError }

export type ActionOutcome<R> = { ok: true; result: R } | { ok: false; error: ActionError }

// Shared async-action state: { status: idle|busy|ok|error, result?, error? }; a newer run wins.
export function useAction<R = unknown>() {
  const [state, setState] = useState<ActionState<R>>({ status: 'idle' })
  const seq = useRef(0)
  const run = async (fn: () => R | Promise<R>): Promise<ActionOutcome<R>> => {
    const n = ++seq.current
    setState({ status: 'busy' })
    try {
      const result = await fn()
      if (n === seq.current) setState({ status: 'ok', result, at: Date.now() })
      return { ok: true, result }
    } catch (err) {
      const error = describeSaveError(err)
      if (n === seq.current) setState({ status: 'error', error })
      return { ok: false, error }
    }
  }
  return [state, run, setState] as const
}

// --- sidebar --------------------------------------------------------------

/** The slice of the shared `/trail` query the sidebar reads. */
export type SidebarTrailQuery = Pick<UseQueryResult<Parameters<typeof trailDecisions>[0]>, 'data' | 'isError' | 'refetch'>

interface SidebarTrailBase {
  byWorkstream: Map<string, TrailDecision[]>
  byCard: Map<string, TrailDecision[]>
  retry: () => unknown
}

/** One `{ status, byWorkstream, byCard, retry }` view of the shared trail query. */
export type SidebarTrail =
  | (SidebarTrailBase & { status: 'loading' | 'error' })
  | (SidebarTrailBase & { status: 'ready'; stale: boolean })

export function sidebarTrail(query: SidebarTrailQuery | null | undefined, queryClient: QueryClient | null | undefined): SidebarTrail {
  const data = query?.data
  const isError = !!query?.isError
  const retry = () => retryQuery(query, queryClient, TRAIL_QUERY_KEY)
  if (data == null) return { status: isError ? 'error' : 'loading', byWorkstream: new Map<string, TrailDecision[]>(), byCard: new Map<string, TrailDecision[]>(), retry }
  const all: TrailDecision[] = trailDecisions(data)
  return { status: 'ready', stale: isError, byWorkstream: groupBy(all, (d: TrailDecision) => d.workstream || ''), byCard: groupBy(all.filter((d: TrailDecision) => d.card_id), (d: TrailDecision) => d.card_id ?? ''), retry }
}

export const ARCHIVE_INVALIDATE: readonly (readonly string[])[] = [['factonio', 'workstreams'], ['factonio', 'cards'], ['factonio', 'trail'], ['factonio', 'status']]
