// The history read (`GET /v2/work/all`): the pages shown so far as one list of one snapshot, by filters. Matching, order,
// weeks and counts are the server's.
import type { PluginContext, QueryKey, UseQueryResult } from '@hermes/plugin-sdk'
import { requestScope } from '../../api/host'
import { useStatusQuery, useV2Query } from '../../api/live'
import { useEffect, useRef, useState } from '../../api/runtime'
import { useRequestScope } from '../../api/scope'
import { getWorkAll, hasCapability, isRecord, parseV2Error, v2Key } from '../../api/v2'
import type { WorkAllQuery } from '../../api/v2'
import type { WorkAllResponse } from '../../types/api.generated'
import { hasRows, isMissingRoute, readable } from './data'
import type { AllPlace } from './visits'

export const SEARCH_MAX = 200
const PAGE = 50
const REQUEST_MAX = 200

/** What is searched for: characters as the server counts them. */
export const searchOf = (typed: string): string => typed.trim()
export const isTooLong = (typed: string): boolean => [...searchOf(typed)].length > SEARCH_MAX

export interface Filters { readonly repo: string | null; readonly status: string | null; readonly q: string }

/** The browser's IANA time zone; none where it does not say, which the server reads as UTC. */
function timeZone(): string | undefined {
  try { return new Intl.DateTimeFormat().resolvedOptions().timeZone || undefined } catch { return undefined }
}

const queryOf = ({ repo, status, q }: Filters, tz: string | undefined): WorkAllQuery =>
  ({ ...(repo === null ? {} : { repo }), ...(status === null ? {} : { status }), ...(q === '' ? {} : { q }), ...(tz === undefined ? {} : { tz }) })

/** `next` after `shown`, a split week joined; its counts are of the same snapshot, which the server made sure of. */
function joined(shown: WorkAllResponse, next: WorkAllResponse): WorkAllResponse {
  const weeks = [...shown.weeks]
  for (const week of next.weeks) {
    const last = weeks.at(-1)
    if (last !== undefined && last.start === week.start) weeks[weeks.length - 1] = { ...week, rows: [...last.rows, ...week.rows] }
    else weeks.push(week)
  }
  return { ...next, weeks }
}

export const rowsOf = (data: WorkAllResponse) => data.weeks.flatMap(w => w.rows)

const isHistory = (d: unknown): boolean => isRecord(d) && Array.isArray(d['weeks']) && d['weeks'].every(hasRows)

type Scope = string | null

/** The first `rows` rows, after those of `shown`, all from `scope`: the host asks again at a switch, before the page has seen it. */
async function read(ctx: PluginContext, scope: Scope, query: WorkAllQuery, rows: number, shown: WorkAllResponse | null): Promise<WorkAllResponse> {
  let data = shown
  let left = rows - (data === null ? 0 : rowsOf(data).length)
  while (data === null || (left > 0 && data.next_cursor !== null)) {
    if (requestScope() !== scope) throw new Error('Another connection or profile is in front.')
    const limit = Math.min(left, REQUEST_MAX)
    const page: WorkAllResponse = readable(await getWorkAll(ctx, { ...query, limit, ...(data?.next_cursor == null ? {} : { before: data.next_cursor }) }), isHistory)
    data = data === null ? page : joined(data, page)
    left -= limit
  }
  return data
}

/** What is known of the history under some filters. */
export interface History {
  readonly key: QueryKey
  readonly query: UseQueryResult<WorkAllResponse>
  readonly paused: boolean
  /** False on a backend without the route. */
  readonly isServed: boolean
  /** The rows to show: these filters' own, also while more of them load or a read of them fails. */
  readonly data: WorkAllResponse | undefined
  /** More rows than are shown were asked for. */
  readonly isGrowing: boolean
  /** The rows changed since the ones shown were read, so the next ones do not follow them. */
  readonly isStale: boolean
  /** The page after the rows shown. */
  readonly more: (shown: WorkAllResponse) => void
  /** The first page again. */
  readonly restart: () => void
}

const NO_FILTERS: Filters = { repo: null, status: null, q: '' }

type SetAll = (next: (all: AllPlace) => AllPlace) => void

type Pages = AllPlace['pages']
/** By `scope` too: the host keeps what it has cached when that changes. */
const keyOf = (scope: Scope, sig: string, { count, run }: Pages): QueryKey => v2Key('work', 'all', sig, count, run, scope)

/** Where `all` is under `filters`: how many pages, and the rows last read of them. */
function placeOf(filters: Filters, all: AllPlace) {
  const asked = queryOf(filters, timeZone())
  const sig = JSON.stringify(asked)
  const pages: Pages = all.pages.sig === sig ? all.pages : { sig, count: 1, run: 0 }
  return { asked, sig, pages, known: all.shown?.sig === sig ? all.shown.data : undefined }
}

/** Whether the backend has no such route, also while it is asked again: only an answer says otherwise. */
function useMissing(query: UseQueryResult<WorkAllResponse>): boolean {
  const [isKnown, setKnown] = useState(false)
  const isMissing = isMissingRoute(query)
  const isAnswered = query.data !== undefined
  useEffect(() => { if (isMissing || isAnswered) setKnown(isMissing) }, [isMissing, isAnswered])
  return isMissing || (isKnown && !isAnswered)
}

/** `filters` null: All is not shown, so nothing is read. */
export function useHistory(ctx: PluginContext, filters: Filters | null, all: AllPlace, setAll: SetAll): History {
  const { asked, sig, pages, known } = placeOf(filters ?? NO_FILTERS, all)
  const scope = useRequestScope()
  const key = keyOf(scope, sig, pages)
  // Only the read `more` asks for adds to what is shown; each later one reads every page again, as one snapshot.
  const addRef = useRef<{ readonly key: string; readonly to: WorkAllResponse } | null>(null)
  const isAdvertised = hasCapability(useStatusQuery(ctx).status.data, 'v2_work_all')
  const { query, paused } = useV2Query<WorkAllResponse>(ctx, {
    queryKey: key, retry: false, enabled: isAdvertised && filters !== null && !isTooLong(filters.q),
    queryFn: () => {
      const add = addRef.current?.key === JSON.stringify(key) ? addRef.current.to : null
      addRef.current = null
      return read(ctx, scope, asked, pages.count * PAGE, add)
    },
  })
  const { data } = query
  const isMissing = useMissing(query)
  // Other filters start at their first page, also when these come back later.
  useEffect(() => { if (data !== undefined && (all.shown?.data !== data || all.pages.sig !== sig)) setAll(a => ({ ...a, pages, shown: { sig, data } })) }, [sig, pages, data, all, setAll])
  const turn = (to: Pages) => setAll(a => ({ ...a, pages: to }))
  return {
    key, query, paused, isServed: isAdvertised && !(known === undefined && isMissing), data: data ?? known,
    isGrowing: data === undefined && known !== undefined && !query.isError,
    isStale: query.isError && parseV2Error(query.error).code === 'stale_snapshot',
    more: to => {
      const next = { ...pages, count: pages.count + 1 }
      addRef.current = { key: JSON.stringify(keyOf(scope, sig, next)), to }
      turn(next)
    },
    restart: () => turn({ sig, count: 1, run: pages.run + 1 }),
  }
}
