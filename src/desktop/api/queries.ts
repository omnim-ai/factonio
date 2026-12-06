import type { PluginContext, QueryClient, QueryKey, UseQueryResult } from '@hermes/plugin-sdk'
import { TRAIL_LIMIT } from '../pure/constants'
import type { CountersignBody } from '../pure/countersignRequest'
import { groupBy } from '../pure/formatters'
import { describeSaveError } from '../pure/repos'
import { isUnknownIdempotencyKeyError, trailDecisions } from '../pure/trail'
import type { HumanDecisionBody, TrailDecision } from '../types/domain'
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

/** `skipped`: refused synchronously because this action already has a run in flight. */
export type ActionOutcome<R> = { ok: true; result: R } | { ok: false; error: ActionError; skipped?: true }

// Shared async-action state: { status: idle|busy|ok|error, result?, error? }; a newer run wins.
// Single-flight: a run started while one is in flight (a double click before React re-renders) is
// refused synchronously, without invoking `fn` or touching the state.
export function useAction<R = unknown>() {
  const [state, setState] = useState<ActionState<R>>({ status: 'idle' })
  const seq = useRef(0)
  const inflight = useRef(false)
  const run = async (fn: () => R | Promise<R>): Promise<ActionOutcome<R>> => {
    if (inflight.current) return { ok: false, error: { status: null, detail: '' }, skipped: true }
    inflight.current = true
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
    } finally {
      inflight.current = false
    }
  }
  return [state, run, setState] as const
}

// --- human decisions --------------------------------------------------------------------------

/** A fresh per-attempt `idempotency_key` for `POST /trail/decisions` (ASCII, no whitespace, <= 128 chars). */
export function newIdempotencyKey(): string {
  const uuid = globalThis.crypto?.randomUUID?.()
  if (uuid) return `dk_${uuid}`
  return `dk_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}_${Math.random().toString(36).slice(2)}`
}

/**
 * `POST /trail/decisions` with `idempotency_key`. A pre-idempotency backend refusing the unknown field
 * (HTTP 422) gets exactly one retry without it; 409, 5xx and network errors always propagate.
 */
export async function postTrailDecision<T = unknown>(ctx: PluginContext, body: HumanDecisionBody, key: string): Promise<T> {
  try {
    return await ctx.rest<T>('/trail/decisions', { method: 'POST', body: { ...body, idempotency_key: key } })
  } catch (err) {
    if (!isUnknownIdempotencyKeyError(err)) throw err
    return ctx.rest<T>('/trail/decisions', { method: 'POST', body })
  }
}

/** Owner `POST /countersign` with `idempotency_key`; every error propagates (`countersignFailure` classifies it, an
 *  older gateway's 404 / 405 included). */
export const postCountersign = <T = unknown>(ctx: PluginContext, body: CountersignBody, key: string): Promise<T> =>
  ctx.rest<T>('/countersign', { method: 'POST', body: { ...body, idempotency_key: key } })

/** A recorded countersign refetches `/cards`, `/workstreams` and `/trail` at once, scoped summary-mode copies included. */
export const COUNTERSIGN_INVALIDATE: readonly (readonly string[])[] = [
  ['factonio', 'cards'], ['factonio', 'workstreams'], ['factonio', 'trail'], ['factonio', 'workstream-cards'], ['factonio', 'workstream-trail']
]

/** The `{ sig, key }` attempt of a decision form. */
interface DecisionAttempt { sig: string; key: string }

/**
 * A decision form's idempotency key: `keyFor(body)` reuses the key while the body is unchanged (a retry)
 * and rotates it on any edit; `clear()` drops it (success, cancel, kind switch).
 */
export function useDecisionAttempt() {
  const attemptRef = useRef<DecisionAttempt | null>(null)
  const keyFor = (body: HumanDecisionBody | CountersignBody): string => {
    const sig = JSON.stringify(body)
    if (attemptRef.current?.sig !== sig) attemptRef.current = { sig, key: newIdempotencyKey() }
    return attemptRef.current.key
  }
  const clear = () => { attemptRef.current = null }
  return { keyFor, clear }
}

// --- sidebar --------------------------------------------------------------

/** The slice of the shared `/trail` query the sidebar reads. */
export type SidebarTrailQuery = Pick<UseQueryResult<Parameters<typeof trailDecisions>[0]>, 'data' | 'isError' | 'refetch'>

interface SidebarTrailBase {
  byWorkstream: Map<string, TrailDecision[]>
  byCard: Map<string, TrailDecision[]>
  retry: () => unknown
  /** Summary mode: a rendered card drawer registers here so the on-demand trail loads; returns its release. */
  drawerShown?: () => () => void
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

// A publish promotes the unit to its Change: every sidebar card / trail query (workstream-scoped ones too) refetches.
export const PUBLISH_INVALIDATE: readonly (readonly string[])[] = [['factonio', 'cards'], ['factonio', 'trail'], ['factonio', 'workstreams'], ['factonio', 'workstream-cards'], ['factonio', 'workstream-trail']]
