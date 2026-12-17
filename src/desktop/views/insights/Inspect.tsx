import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { KeyboardEvent, ReactNode } from 'react'
import { useEffect, useQuery, useRef, useState } from '../../api/runtime'
import { getInsightsDetail, parseV2Error, v2Key } from '../../api/v2'
import type { InsightsDetailQuery, InsightsQuery, V2ClientError } from '../../api/v2'
import { CHEVRON } from '../../components/Disclosure'
import { KeyValue } from '../../components/KeyValue'
import type { InsightsBucket, InsightsContributorResponse, InsightsDetailContributor, InsightsDetailResponse } from '../../types/api.generated'
import {
  breakdowns, callStateNote, contributorName, distributionRow, endedText, groupLabel, hookSeconds, isContributor, isDetailPage, pageText,
  throughputText, unlinkedNote, workerText,
} from './detail'
import type { MetricView, PerfSection } from './perf'
import { METRIC_VIEWS, countText, periodLabel, perfValue } from './perf'

/** Where bucket details come from: the page's scope (the summary query without `performance`) and a summary refresh. */
export interface DetailApi {
  readonly ctx: Pick<PluginContext, 'rest'>
  readonly query: Omit<InsightsQuery, 'performance'>
  /** Every snapshot a detail read answered 409: none of them is read or shown again. */
  readonly superseded: ReadonlySet<string>
  /** A detail read answered 409 for `snapshot`: drop every cached detail and refetch every summary before use. */
  readonly supersede: (snapshot: string) => void
  /** Refetch the summary: only a new snapshot restarts the details, at page one. */
  readonly refresh: () => void
}

/** The served summary a comparison belongs to: its snapshot and the unit of each served metric. */
export interface DetailSource extends DetailApi {
  readonly snapshot: string
  readonly units: Readonly<Record<string, string>>
}

export const focusOf = (ref: { current: { focus(): void } | null }) => {
  try { ref.current?.focus() } catch { /* focus is best-effort */ }
}

/** A ref focused each time `token` changes to a number (null never focuses). */
export function useFocusOn<T extends { focus(): void }>(token: number | null) {
  const ref = useRef<T | null>(null)
  useEffect(() => { if (token !== null) focusOf(ref) }, [token])
  return ref
}

interface Page { readonly cursor: string; readonly offset: number }
/** The fetched-content navigation of one comparison (`at`): later pages by served cursor and the open contributor. */
interface Nav { readonly at: string; readonly pages: readonly Page[]; readonly open: string | null }

type Answer = InsightsDetailResponse | InsightsContributorResponse

/** One detail read. Its 409 supersedes the read's snapshot right where it answers, even once the user moved on. */
function useDetail(source: DetailSource, query: InsightsDetailQuery, enabled: boolean): UseQueryResult<Answer> {
  const read = () => getInsightsDetail(source.ctx, query).catch((e: unknown) => {
    if (parseV2Error(e).status === 409) source.supersede(query.snapshot)
    throw e
  })
  // No automatic retry: a stale or invalid selection is answered once and offered to the user, never looped.
  return useQuery<Answer>({ queryKey: v2Key('insights-detail', query), queryFn: read, enabled, retry: false })
}

const failure = (q: UseQueryResult<Answer>): V2ClientError | null => (q.isError ? parseV2Error(q.error) : null)

const retryOf = (q: UseQueryResult<Answer>) => () => { q.refetch().catch(() => undefined) }

function RetryButton({ onRetry }: { onRetry: () => void }) {
  return <button type="button" className="fc2-btn fc2-btn--sm" data-action="detail-retry" onClick={onRetry}>{'Retry'}</button>
}

function Stale({ onRefresh }: { onRefresh: () => void }) {
  return <div className="fc2-ins-dstate" data-state="stale" role="status">
    <p key="m">{'The data changed after these plots loaded, so these details are out of date.'}</p>
    <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="detail-refresh" onClick={onRefresh}>{'Refresh the plots'}</button>
  </div>
}

function Failed({ error, onRetry }: { error: V2ClientError; onRetry: () => void }) {
  return <div className="fc2-ins-dstate" data-state="error" role="alert">
    <p key="m">{error.status === 404 ? 'This contributor is no longer part of this period.' : error.message}</p>
    {error.status === 404 ? null : <RetryButton key="r" onRetry={onRetry} />}
  </div>
}

const Loading = ({ what }: { what: string }) => <p className="fc2-help fc2-ins-dstate" data-state="loading" role="status" aria-busy="true">{`Loading ${what}…`}</p>

const UNREADABLE: V2ClientError = { status: null, code: 'unreadable', message: 'These details could not be read: the answer is not in a form this view understands.' }

/** No answer to show yet: loading, the read's failure, or an answer this view rejected (never an endless loading). */
function notShown(q: UseQueryResult<Answer>, what: string): ReactNode {
  const err = failure(q) ?? (q.data === undefined ? null : UNREADABLE)
  return err === null ? <Loading what={what} /> : <Failed error={err} onRetry={retryOf(q)} />
}

/** A failed refresh over shown details: they stay, marked as possibly out of date. */
function KeptNote({ onRetry }: { onRetry: () => void }) {
  return <p className="fc2-note fc2-ins-kept" role="status">{'Showing earlier details; refreshing them failed. '}<RetryButton key="r" onRetry={onRetry} /></p>
}

function Breakdowns({ page, unit, section }: { page: InsightsDetailResponse; unit: string; section: PerfSection }) {
  return breakdowns(page.groups).map(b => <table key={b.by} className="fc2-ins-table fc2-ins-groups" data-by={b.by}>
    <thead key="h"><tr>
      <th key="l" scope="col">{b.title}</th>
      <th key="n" scope="col" className="fc2-num">{section === 'checks' ? 'Receipts' : 'Runs'}</th>
      <th key="m" scope="col" className="fc2-num">{'Median'}</th>
      <th key="9" scope="col" className="fc2-num">{'P90'}</th>
    </tr></thead>
    <tbody key="b">{b.rows.map(g => <tr key={`${g.label}\u0000${g.kind ?? ''}`}>
      <th key="l" scope="row">{groupLabel(g)}</th>
      <td key="n" className="fc2-num">{String(g.count)}</td>
      <td key="m" className="fc2-num">{perfValue(unit, g.median)}</td>
      <td key="9" className="fc2-num">{perfValue(unit, g.p90)}</td>
    </tr>)}</tbody>
  </table>)
}

function Hooks({ hooks }: { hooks: InsightsContributorResponse['hooks'] }) {
  if (hooks.length === 0) return null
  return <table className="fc2-ins-table" data-table="hooks">
    <thead key="h"><tr>
      <th key="n" scope="col">{'Check'}</th><th key="k" scope="col">{'Kind'}</th><th key="o" scope="col">{'Required'}</th><th key="s" scope="col" className="fc2-num">{'Time'}</th>
    </tr></thead>
    <tbody key="b">{hooks.map(h => <tr key={h.name}>
      <th key="n" scope="row">{h.name}</th><td key="k">{h.kind}</td><td key="o">{h.optional ? 'Optional' : 'Required'}</td>
      <td key="s" className="fc2-num">{hookSeconds(h.seconds)}</td>
    </tr>)}</tbody>
  </table>
}

function contributorRows(d: InsightsContributorResponse, section: PerfSection, units: DetailSource['units']): (readonly [string, string])[] {
  const worker = workerText(d.contributor)
  const stats = METRIC_VIEWS.filter(v => Object.hasOwn(d.statistics, v.id)).map(v => [v.label, perfValue(units[v.id] ?? v.unit, d.statistics[v.id])] as const)
  const calls = d.distributions.map(distributionRow).filter((r): r is readonly [string, string] => r !== null)
  const tps = section === 'workers' && d.call_state !== null ? [['Throughput', throughputText(d.tokens_per_second)] as const] : []
  return [...(worker === null ? [] : [['Worker', worker] as const]), ...stats, ...calls, ...tps]
}

/** One contributor opened in place: its served statistics, call distributions, throughput or hook times. */
function Contributor({ d, section, units }: { d: InsightsContributorResponse; section: PerfSection; units: DetailSource['units'] }) {
  const unlinked = unlinkedNote(d.contributor, section)
  const calls = callStateNote(d.call_state)
  return <div className="fc2-ins-cbody" data-call-state={d.call_state ?? 'none'}>
    {unlinked === null ? null : <p key="u" className="fc2-help" data-field="unlinked">{unlinked}</p>}
    <KeyValue key="kv" rows={contributorRows(d, section, units)} />
    {calls === null ? null : <p key="c" className="fc2-note" data-field="call-state">{calls}</p>}
    <Hooks key="h" hooks={d.hooks} />
  </div>
}

interface RowProps {
  readonly c: InsightsDetailContributor
  readonly view: MetricView
  readonly section: PerfSection
  readonly unit: string
  readonly open: ReactNode | null
  readonly onToggle: () => void
}

function ContributorRow({ c, view, section, unit, open, onToggle }: RowProps) {
  const id = `fc2-ins-c-${c.key.replace(/[^A-Za-z0-9_-]+/g, '-')}`
  const worker = workerText(c)
  return <li className="fc2-ins-crow" data-key={c.key} data-linked={c.card_id === null ? 'false' : 'true'}>
    <button key="b" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost fc2-ins-cbtn" data-action="open-contributor" aria-expanded={open === null ? 'false' : 'true'}
      aria-controls={id} aria-label={`${contributorName(c, section)}, ${view.label} ${perfValue(unit, c.value)}`} onClick={onToggle}>
      {CHEVRON}
      <span key="n" className="fc2-mono">{contributorName(c, section)}</span>
      <span key="v" className="fc2-num">{perfValue(unit, c.value)}</span>
    </button>
    <span key="m" className="fc2-help">{[endedText(c.ended_ms), worker].filter(Boolean).join(' · ')}</span>
    <div key="d" id={id} hidden={open === null}>{open}</div>
  </li>
}

interface PagerProps { readonly page: InsightsDetailResponse; readonly first: boolean; readonly onPrev: () => void; readonly onNext: (cursor: string) => void }

function Pager({ page, first, onPrev, onNext }: PagerProps) {
  const next = page.next_cursor
  if (first && next === null) return null
  return <div className="fc2-ins-pager">
    {first ? null : <button key="p" type="button" className="fc2-btn fc2-btn--sm" data-action="detail-prev" onClick={onPrev}>{'Previous page'}</button>}
    {next === null ? null : <button key="n" type="button" className="fc2-btn fc2-btn--sm" data-action="detail-next" onClick={() => onNext(next)}>{'Next page'}</button>}
  </div>
}

interface Target { readonly view: MetricView; readonly section: PerfSection; readonly bucket: InsightsBucket }

function useNav(at: string) {
  const [nav, setNav] = useState<Nav>({ at, pages: [], open: null })
  const cur: Nav = nav.at === at ? nav : { at, pages: [], open: null }
  const page = cur.pages.at(-1) ?? null
  return {
    cur, page,
    reset: () => setNav({ at, pages: [], open: null }),
    next: (cursor: string, shown: number) => setNav({ at, pages: [...cur.pages, { cursor, offset: (page?.offset ?? 0) + shown }], open: null }),
    prev: () => setNav({ at, pages: cur.pages.slice(0, -1), open: null }),
    toggle: (key: string) => setNav({ ...cur, open: cur.open === key ? null : key }),
  }
}
type NavState = ReturnType<typeof useNav>

interface ListProps extends Target { readonly page: InsightsDetailResponse; readonly nav: NavState; readonly opened: ReactNode; readonly unit: string }

function Contributors({ page, nav, opened, unit, ...t }: ListProps) {
  return <section className="fc2-ins-contrib" aria-label={`Contributing Cards, highest ${t.view.label.toLowerCase()} first`}>
    <p key="t" className="fc2-ins-h" data-field="page">{`${pageText(nav.page?.offset ?? 0, page.contributors.length, page.count)} · highest first`}</p>
    <ol key="l" className="fc2-ins-clist">
      {page.contributors.map(c => <ContributorRow key={c.key} c={c} view={t.view} section={t.section} unit={unit} open={nav.cur.open === c.key ? opened : null} onToggle={() => nav.toggle(c.key)} />)}
    </ol>
    <Pager key="p" page={page} first={nav.page === null} onPrev={nav.prev} onNext={cursor => nav.next(cursor, page.contributors.length)} />
  </section>
}

function PageBody(props: ListProps) {
  const { page, unit, section } = props
  if (page.count === 0) return <p className="fc2-help" data-field="detail-empty">{'No samples in this period.'}</p>
  return [
    <p key="s" className="fc2-ins-dsum" data-field="detail-summary">{`${countText(section, page.count)} · median ${perfValue(unit, page.median)} · P90 ${perfValue(unit, page.p90)}`}</p>,
    <div key="g" className="fc2-ins-dgroups">{Breakdowns({ page, unit, section })}</div>,
    <Contributors key="c" {...props} />,
  ]
}

/** The opened contributor's content: loading, its failure, or the served values. */
function opened(q: UseQueryResult<Answer>, t: Target, source: DetailSource): ReactNode {
  const err = failure(q)
  if (!isContributor(q.data)) return notShown(q, 'this contributor')
  return [err === null ? null : <KeptNote key="k" onRetry={retryOf(q)} />, <Contributor key="c" d={q.data} section={t.section} units={source.units} />]
}

interface Loaded { readonly pageQ: UseQueryResult<Answer>; readonly keyQ: UseQueryResult<Answer>; readonly nav: NavState }

/** A 409 on the page or the open contributor: the snapshot both belong to was superseded. */
const answered409 = ({ pageQ, keyQ, nav }: Loaded) => failure(pageQ)?.status === 409 || (nav.cur.open !== null && failure(keyQ)?.status === 409)

/** The page's content: a stale snapshot abandons every page and contributor of it; else loading, failure or the served page. */
function loadedBody(loaded: Loaded, t: Target, source: DetailSource): ReactNode {
  const { pageQ, keyQ, nav } = loaded
  // Only a summary serving a new snapshot restarts at page one; a failed or same-snapshot refresh stays stale.
  if (source.superseded.has(source.snapshot) || answered409(loaded)) return <Stale onRefresh={() => { nav.reset(); source.refresh() }} />
  const err = failure(pageQ)
  const page = isDetailPage(pageQ.data) ? pageQ.data : null
  if (page === null) return notShown(pageQ, 'this period')
  return [
    err === null ? null : <KeptNote key="k" onRetry={retryOf(pageQ)} />,
    <PageBody key="b" {...t} page={page} nav={nav} unit={source.units[t.view.id] ?? t.view.unit} opened={nav.cur.open === null ? null : opened(keyQ, t, source)} />,
  ]
}

/** The served comparison of one selected point: its statistics, breakdowns and every page of contributors. */
export function DetailBody({ source, ...t }: Target & { source: DetailSource }) {
  const nav = useNav(`${source.snapshot}\u0000${t.view.id}\u0000${t.bucket.start_ms}`)
  const base: InsightsDetailQuery = { ...source.query, snapshot: source.snapshot, metric: t.view.id, start_ms: t.bucket.start_ms }
  const live = !source.superseded.has(source.snapshot)
  const pageQ = useDetail(source, nav.page === null ? base : { ...base, cursor: nav.page.cursor }, live)
  const keyQ = useDetail(source, { ...base, key: nav.cur.open ?? '' }, live && nav.cur.open !== null)
  const loaded = { pageQ, keyQ, nav }
  // A 409 shown here (also one restored from cache) quarantines its snapshot once, before navigation drops the query error.
  const stale = live && answered409(loaded)
  const { supersede, snapshot } = source
  useEffect(() => { if (stale) supersede(snapshot) }, [stale, snapshot, supersede])
  return loadedBody(loaded, t, source)
}

export interface InspectProps extends Target {
  /** Null: this backend serves no details (`v2_insights_detail`), so only the period is marked. */
  readonly source: DetailSource | null
  /** Focus the heading each time this changes (a selection from the table moves focus here). */
  readonly focusToken: number | null
  /** The period's hourly-view controls, when it has any. */
  readonly zoom: ReactNode
  readonly onClose: () => void
}

/** The inline comparison under the selected metric's row (Escape or Close returns focus to where it was opened). */
export function Inspect({ source, focusToken, zoom, onClose, ...t }: InspectProps) {
  const heading = useFocusOn<HTMLHeadingElement>(focusToken)
  const id = `fc2-ins-detail-${t.view.id}`
  const onKeyDown = (e: KeyboardEvent) => { if (e.key === 'Escape') { e.preventDefault(); onClose() } }
  return <section className="fc2-ins-detail" data-field="selection" data-metric={t.view.id} aria-labelledby={id} onKeyDown={onKeyDown}>
    <div key="h" className="fc2-ins-dhead">
      <h5 key="t" id={id} ref={heading} tabIndex={-1} className="fc2-ins-h">{`${periodLabel(t.bucket)} · ${t.view.label}`}</h5>
      {zoom}
      <button key="c" type="button" className="fc2-btn fc2-btn--sm" data-action="clear-selection" onClick={onClose}>{'Close'}</button>
    </div>
    {source === null
      ? <p key="n" className="fc2-help" data-field="detail-unsupported">{'Comparing the samples of a period needs a newer Factonio backend.'}</p>
      : <DetailBody key="b" source={source} {...t} />}
  </section>
}
