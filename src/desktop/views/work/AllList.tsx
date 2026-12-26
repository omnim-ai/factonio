// The All list of `Work` (`GET /v2/work/all`): every Workstream on one line by the week it was created, under a search and a
// status filter beside the Repository's. Rows, weeks and counts are served.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { useEffect, useRef } from '../../api/runtime'
import { taxonomyLabel } from '../../api/v2'
import { plural } from '../../pure/formatters'
import type { WorkAllResponse, WorkRowV2 } from '../../types/api.generated'
import { useTaxonomy } from '../workstreams/data'
import { Rows } from './ActiveList'
import { SEARCH_MAX, isTooLong, rowsOf, searchOf } from './allData'
import type { History } from './allData'
import { useHistoryRow } from './data'
import { rowDomId } from './panes'
import { ReadNotes } from './ReadNotes'
import { settled } from './visits'
import type { AllPlace, Visited } from './visits'

/** How long the owner stops typing before the search is asked for. */
const TYPING_MS = 250
const INVALID_ID = 'fc2-wk-q-invalid'

const isTyping = (all: AllPlace): boolean => searchOf(all.typed) !== searchOf(all.asked)

interface FindProps { ctx: PluginContext; all: AllPlace; setAll: Visited['setAll']; status: string | null; onStatus: (status: string | null) => void; onClear: () => void }

/** The search, the status filter, and the way out of both and of the Repository's. */
export function AllFilters({ ctx, all, setAll, status, onStatus, onClear }: FindProps) {
  const statuses = useTaxonomy(ctx)?.workstream_statuses.map(e => e.code) ?? []
  const taxonomy = useTaxonomy(ctx)
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timerRef.current), [])
  const ask = () => { clearTimeout(timerRef.current); setAll(settled) }
  const onType = (typed: string) => {
    setAll(a => ({ ...a, typed }))
    clearTimeout(timerRef.current)
    timerRef.current = setTimeout(ask, TYPING_MS)
  }
  const invalid = isTooLong(all.typed)
  return <div className="fc2-work-find">
    <input key="q" type="search" className="fc2-in" data-filter="q" placeholder="Search work" aria-label="Search work by title, Unit or Change number" value={all.typed}
      aria-invalid={invalid ? 'true' : undefined} aria-describedby={invalid ? INVALID_ID : undefined}
      onChange={(e: ChangeEvent<HTMLInputElement>) => onType(String(e.target.value))} onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => { if (e.key === 'Enter') ask() }} />
    <select key="s" className="fc2-in" data-filter="status" aria-label="Status" value={status ?? ''} onChange={(e: ChangeEvent<HTMLSelectElement>) => onStatus(e.target.value === '' ? null : String(e.target.value))}>
      <option key="" value="">{'Any status'}</option>
      {(status === null || statuses.includes(status) ? statuses : [status, ...statuses]).map(code => <option key={code} value={code}>{taxonomyLabel(taxonomy, 'workstream_statuses', code)}</option>)}
    </select>
    <button key="c" type="button" className="fc2-link" data-action="clear-filters" onClick={onClear}>{'Clear filters'}</button>
  </div>
}

const weekLabel = (start: string | null): string => (start === null ? 'Creation date unknown'
  : `Week of ${new Date(`${start}T00:00:00Z`).toLocaleDateString('en-GB', { timeZone: 'UTC', day: 'numeric', month: 'short', year: 'numeric' })}`)

interface RowsProps { readonly current: string | null; readonly onPick: (row: WorkRowV2) => void }

const Weeks = ({ data, rowOf, ...rest }: RowsProps & { data: WorkAllResponse; rowOf: (row: WorkRowV2) => WorkRowV2 }) => <>
  {data.weeks.map(w => {
    const id = `fc2-wk-week-${w.start ?? 'unknown'}`
    return <section key={w.start ?? ''} className="fc2-wgroup" aria-labelledby={id} data-week={w.start ?? 'unknown'}>
      <h3 key="h" id={id} className="fc2-wgroup-head">{weekLabel(w.start)}<span className="fc2-sec-note">{` ${String(w.count)}`}</span></h3>
      <Rows key="r" rows={w.rows.map(rowOf)} one {...rest} />
    </section>
  })}
</>

const focused = (): Element | null => globalThis.document?.activeElement ?? null

const toRow = (id: string): void => globalThis.document?.getElementById?.(rowDomId(id))?.focus?.()

/** Once other rows arrive, focus goes to the one at `index`, unless the owner has moved it elsewhere meanwhile. */
function useFocusRow(data: WorkAllResponse | undefined) {
  const waitRef = useRef<{ readonly after: WorkAllResponse | undefined; readonly index: number; readonly by: Element | null } | null>(null)
  useEffect(() => {
    const wait = waitRef.current
    if (wait === null || data === wait.after) return
    const row = data === undefined ? undefined : rowsOf(data)[wait.index]
    if (row === undefined) return
    waitRef.current = null
    if ([null, globalThis.document?.body, wait.by].includes(focused())) toRow(row.id)
  }, [data])
  return (index: number) => { waitRef.current = { after: data, index, by: focused() } }
}

const Stale = ({ onRestart }: { onRestart: () => void }) => <div className="fc2-note fc2-read-note" role="alert" data-part="stale">
  <span key="t">{'The history changed since these rows were read, so the next ones do not follow them.'}</span>
  <button key="b" type="button" className="fc2-btn" data-action="restart-history" onClick={onRestart}>{'Start again'}</button>
</div>

function None({ filtered }: { filtered: boolean }) {
  return <div className="fc2-calm" data-empty="workstreams">
    <h3 key="h" className="fc2-calm-title">{filtered ? 'No Workstreams match' : 'No Workstreams yet'}</h3>
    <p key="p" className="fc2-help">{filtered ? 'Change the search or a filter, or clear them all.' : 'Start one from a chat; it appears here at once.'}</p>
  </div>
}

interface ListProps extends RowsProps { ctx: PluginContext; all: AllPlace; history: History; repo: string | null; filtered: boolean }

/** What was read: the whole count, the weeks, and the way to more of them. */
function Found({ ctx, history, repo, filtered, data, ...rest }: Omit<ListProps, 'all'> & { data: WorkAllResponse }) {
  const rowOf = useHistoryRow(ctx, repo, history.key)
  const focusRow = useFocusRow(data)
  const { query, isGrowing } = history
  const onMore = () => {
    if (isGrowing) return
    focusRow(rowsOf(data).length)
    if (query.isError && query.data === undefined) void query.refetch() // The page asked for last failed; a failed refresh keeps its rows.
    else history.more(data)
  }
  return <>
    {history.isStale ? <Stale key="stale" onRestart={() => { focusRow(0); history.restart() }} /> : null}
    {data.partial ? <p key="partial" className="fc2-note" role="status" data-part="partial">{'Some facts could not be read. A Workstream that may be finished shows its last known status.'}</p> : null}
    <p key="n" className="fc2-wgroup-head" role="status" data-part="total">{plural(data.total_count, 'Workstream', 'Workstreams')}</p>
    {data.total_count === 0 ? <None key="none" filtered={filtered} /> : <Weeks key="weeks" data={data} rowOf={rowOf} {...rest} />}
    {data.has_more && !history.isStale ? <button key="more" type="button" className="fc2-btn fc2-more" data-action="load-more" aria-disabled={isGrowing ? 'true' : undefined} aria-busy={isGrowing ? 'true' : 'false'} onClick={onMore}>{'Load more'}</button> : null}
  </>
}

const Waiting = ({ children }: { children: string }) => <div className="fc2-state" data-state="loading" role="status" aria-busy="true">{children}</div>

/** The list under the filters: nothing of an earlier search is shown as the answer to this one. */
export function AllList({ all, history, ...rest }: ListProps) {
  const { data, query, paused, isStale } = history
  if (isTooLong(all.typed)) return <p id={INVALID_ID} className="fc2-note" role="alert" data-part="search-invalid">{`Search with at most ${String(SEARCH_MAX)} characters.`}</p>
  if (isTyping(all)) return <Waiting>{'Searching\u2026'}</Waiting>
  const what = data !== undefined && query.data === undefined ? 'more of the history' : 'the history'
  return <>
    <ReadNotes key="reads" reads={isStale && data !== undefined ? [] : [{ id: 'history', what, query, whole: data === undefined }]} paused={paused} />
    {data === undefined ? (query.isError ? null : <Waiting key="wait">{'Loading\u2026'}</Waiting>) : <Found key="found" history={history} data={data} {...rest} />}
  </>
}
