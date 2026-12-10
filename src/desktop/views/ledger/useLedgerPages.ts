// The Ledger's keyset pages: page 1 is a `/v2` query (kept fresh by the live feed); "Load more" appends
// `before=<next_cursor>` pages in component state. Appended pages are kept only while page 1 still ends at
// the cursor they continued from; otherwise the list collapses to page 1 (with "Load more" again).
import type { PluginContext } from '@hermes/plugin-sdk'
import { useV2Query } from '../../api/live'
import { useRef, useState } from '../../api/runtime'
import { getTrail, parseV2Error, v2Key } from '../../api/v2'
import type { TrailQuery, V2ClientError } from '../../api/v2'
import type { LedgerItem, LedgerResponse } from '../../types/api.generated'

interface MorePages {
  /** The page-1 query these pages continue. */
  readonly sig: string
  /** The page-1 `next_cursor` the first appended page was loaded from. */
  readonly after: string
  readonly items: readonly LedgerItem[]
  readonly next: string | null
  readonly hasMore: boolean
}

/** `pages` concatenated in order, keeping the first row of each `id`. */
export function dedupeRows(pages: readonly (readonly LedgerItem[])[]): LedgerItem[] {
  const seen = new Set<string>()
  const out: LedgerItem[] = []
  for (const page of pages) {
    for (const item of page) {
      if (seen.has(item.id)) continue
      seen.add(item.id)
      out.push(item)
    }
  }
  return out
}

export interface LedgerList {
  readonly rows: readonly LedgerItem[]
  readonly hasMore: boolean
  readonly loadingMore: boolean
  readonly moreError: V2ClientError | null
  loadMore(): void
}

/** The rows of `first` plus the appended pages that still continue it. */
export function ledgerList(first: LedgerResponse, sig: string, more: MorePages | null): Pick<LedgerList, 'rows' | 'hasMore'> & { cursor: string | null; kept: MorePages | null } {
  const kept = more !== null && more.sig === sig && more.after === first.next_cursor ? more : null
  if (kept === null) return { rows: dedupeRows([first.items]), hasMore: first.has_more, cursor: first.next_cursor, kept }
  return { rows: dedupeRows([first.items, kept.items]), hasMore: kept.hasMore, cursor: kept.next, kept }
}

export function useLedgerPages(ctx: PluginContext, query: TrailQuery) {
  const sig = JSON.stringify(query)
  const page = useV2Query<LedgerResponse>(ctx, { queryKey: v2Key('trail', query), queryFn: () => getTrail(ctx, query) })
  const [more, setMore] = useState<MorePages | null>(null)
  const [pending, setPending] = useState<string | null>(null)
  // Single-flight across a double click that lands before the re-render.
  const inflightRef = useRef(false)
  const [moreError, setMoreError] = useState<{ sig: string; error: V2ClientError } | null>(null)
  const first = page.query.data
  const view = first === undefined ? null : ledgerList(first, sig, more)
  const loadMore = () => {
    const cursor = view?.cursor ?? null
    if (view === null || cursor === null || inflightRef.current) return
    inflightRef.current = true
    const after = view.kept?.after ?? cursor
    const prior = view.kept?.items ?? []
    setPending(sig)
    setMoreError(null)
    getTrail(ctx, { ...query, before: cursor }).then(res => {
      setMore({ sig, after, items: [...prior, ...res.items], next: res.next_cursor, hasMore: res.has_more })
    }, (err: unknown) => {
      setMoreError({ sig, error: parseV2Error(err) })
    }).finally(() => {
      inflightRef.current = false
      setPending(null)
    })
  }
  const list: LedgerList | null = view === null ? null : {
    rows: view.rows,
    hasMore: view.hasMore,
    loadingMore: pending === sig,
    moreError: moreError?.sig === sig ? moreError.error : null,
    loadMore,
  }
  return { page, list }
}
