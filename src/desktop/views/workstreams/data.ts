// Workstreams-tab reads: the session taxonomy, registered repos (repo select), the keyset-paged global list
// with its status counts, one workstream's detail and its Ledger rows. Every key lives under ['factonio','v2'].
import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery, useV2Query } from '../../api/live'
import { useEffect, useQuery, useState } from '../../api/runtime'
import { getRepos, getTrail, getWorkstream, getWorkstreams, hasCapability, parseV2Error, taxonomyOnce, v2Key } from '../../api/v2'
import type { WorkstreamsQuery } from '../../api/v2'
import type { LedgerResponse, ReposResponse, TaxonomyResponse, WorkstreamDetailResponse, WorkstreamListResponse } from '../../types/api.generated'

/** A route-owned value mirrored in state so a click shows at once; a later route change wins. */
export function useRouted<T extends string | null>(routeValue: T): [T, (next: T) => void] {
  const [value, setValue] = useState<T>(routeValue)
  useEffect(() => { setValue(routeValue) }, [routeValue])
  return [value, setValue]
}

/** `GET /v2/meta/taxonomy` once per session (`taxonomyOnce`), only when advertised. */
export function useTaxonomy(ctx: PluginContext): TaxonomyResponse | undefined {
  const { status } = useStatusQuery(ctx)
  const enabled = hasCapability(status.data, 'v2_meta_taxonomy')
  return useQuery<TaxonomyResponse>({ queryKey: v2Key('taxonomy'), queryFn: () => taxonomyOnce(ctx), staleTime: Number.POSITIVE_INFINITY, enabled }).data
}

/** Registered repositories for the repo select (`GET /v2/repos`); none when `v2_repos` is missing. */
export function useRepoOptions(ctx: PluginContext): ReposResponse['repos'] {
  const { status } = useStatusQuery(ctx)
  const enabled = hasCapability(status.data, 'v2_repos')
  return useV2Query<ReposResponse>(ctx, { queryKey: v2Key('repos'), queryFn: () => getRepos(ctx), enabled }).query.data?.repos ?? []
}

export interface ListFilters { readonly status: string | null; readonly repo: string | null }

/** The documented `GET /v2/workstreams` query of `f` (plus `extra`, e.g. `before` / `limit`). */
export const listQuery = (f: ListFilters, extra: WorkstreamsQuery = {}): WorkstreamsQuery => ({
  scope: 'global', ...extra, ...(f.status === null ? {} : { status: f.status }), ...(f.repo === null ? {} : { repo: f.repo }),
})

/**
 * Page 1 of the filtered list (kept fresh by the feed) and the status counts of the repo-filtered set: with a
 * status filter the counts come from their own status-less response, so every count stays one snapshot.
 */
export function useWorkstreamList(ctx: PluginContext, f: ListFilters) {
  const page = useV2Query<WorkstreamListResponse>(ctx, {
    queryKey: v2Key('workstreams', 'global', f.status ?? '', f.repo ?? ''),
    queryFn: () => getWorkstreams(ctx, listQuery(f)),
  })
  const all = useV2Query<WorkstreamListResponse>(ctx, {
    queryKey: v2Key('workstreams', 'global', 'counts', f.repo ?? ''),
    queryFn: () => getWorkstreams(ctx, listQuery({ status: null, repo: f.repo }, { limit: 1 })),
    enabled: f.status !== null,
  })
  return { page, counts: f.status === null ? page.query.data : all.query.data }
}

/** One workstream's detail (`GET /v2/workstreams/{ws}`). */
export const useWorkstreamDetail = (ctx: PluginContext, ws: string) =>
  useV2Query<WorkstreamDetailResponse>(ctx, { queryKey: v2Key('workstream', ws), queryFn: () => getWorkstream(ctx, ws) })

export const UNIT_DECISIONS_LIMIT = 200

interface Keyset { readonly next_cursor: string | null; readonly has_more: boolean }
interface Older<P> { readonly sig: string; readonly after: string; readonly pages: readonly P[] }

/**
 * Keyset "load older": page 1 plus the pages fetched with `before=<next_cursor>`, kept only while `sig` and page 1's
 * next cursor still match the chain they were loaded from (a feed refresh that moves page 1 collapses back to it).
 */
export function useOlderPages<P extends Keyset>(sig: string, first: P | undefined, fetchPage: (before: string) => Promise<P>) {
  const [older, setOlder] = useState<Older<P> | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const pages = older !== null && older.sig === sig && older.after === first?.next_cursor ? older.pages : []
  const last = pages.at(-1) ?? first
  const cursor = last?.has_more === true ? last.next_cursor : null
  const load = async () => {
    if (cursor === null || busy || first?.next_cursor == null) return
    const after = first.next_cursor
    setBusy(true)
    setError(null)
    try {
      const page = await fetchPage(cursor)
      setOlder({ sig, after, pages: [...pages, page] })
    } catch (err) {
      setError(parseV2Error(err).message)
    } finally {
      setBusy(false)
    }
  }
  return { pages: first === undefined ? [] : [first, ...pages], canLoad: cursor !== null, busy, error, load }
}

const decisionsQuery = (ws: string, before?: string) => ({ workstream: ws, preset: 'human', limit: UNIT_DECISIONS_LIMIT, ...(before === undefined ? {} : { before }) })

/** The human Ledger rows of one workstream (page 1 kept fresh by the feed) plus the older pages loaded on demand. */
export function useWorkstreamDecisions(ctx: PluginContext, ws: string) {
  const { query, paused } = useV2Query<LedgerResponse>(ctx, { queryKey: v2Key('trail', 'workstream', ws), queryFn: () => getTrail(ctx, decisionsQuery(ws)) })
  const older = useOlderPages(ws, query.data, before => getTrail(ctx, decisionsQuery(ws, before)))
  return { query, paused, older }
}
