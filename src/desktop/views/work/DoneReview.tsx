// `Review N for Mark Done`: every finished Workstream by name in the detail's place, one confirmation after the names, then
// what became of each. The review belongs to the visit it was opened on and is never kept: leaving, a filter, Back or
// Forward drop it unsent. What was sent stays said in the list until the owner closes it. Entries, reasons and outcomes
// are served.
import type { PluginContext } from '@hermes/plugin-sdk'
import { useStatusQuery } from '../../api/live'
import { pageHref } from '../../api/routes'
import { useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { hasCapability } from '../../api/v2'
import { refreshAll } from '../../api/actions'
import { OLDER_BACKEND, REVIEW_CAPABILITIES, readDoneReview, useDoneRuns } from '../../api/workDone'
import type { DoneResult, DoneReview, DoneRun, ReviewRead } from '../../api/workDone'
import { plural } from '../../pure/formatters'
import type { WorkDoneEntryV2 } from '../../types/api.generated'
import { NavLink } from '../rail/NavLink'
import { focusOn } from './panes'

const REVIEW_ID = 'fc2-wk-review-done'
const TITLE_ID = 'fc2-wk-done-title'

/** `read`: the review before it is sent; null: what became of the one sent. */
interface Open { readonly visit: string; readonly read: ReviewRead | null
  /** One opening: the pane takes the focus for each. */
  readonly go: object }

export interface Bulk {
  readonly read: ReviewRead | null
  readonly isOpen: boolean
  readonly run: DoneRun | null
  readonly paneRef: { current: HTMLDivElement | null }
  readonly onReview: () => void
  readonly onShow: () => void
  readonly onConfirm: (review: DoneReview) => void
  readonly onRefresh: () => void
  /** Back to the list, with the focus. */
  readonly onClose: () => void
  /** The owner went on to something else. */
  readonly drop: () => void
}

/** The review open on `visit`, if any, under the Repository filter `repo`; `listRef` takes the focus when its button is gone. */
export function useBulk(ctx: PluginContext, visit: string, repo: string | null, listRef: { readonly current: HTMLElement | null }): Bulk {
  const runs = useDoneRuns(ctx)
  const client = useQueryClient()
  const [held, setHeld] = useState<Open | null>(null)
  const paneRef = useRef<HTMLDivElement | null>(null)
  const returnsRef = useRef(false)
  const open = held?.visit === visit && (held.read !== null || runs.last !== null) ? held : null
  const go = open?.go ?? null
  useEffect(() => { setHeld(h => (h?.visit === visit ? h : null)) }, [visit])
  useEffect(() => {
    if (go !== null) {
      if (paneRef.current !== null) paneRef.current.scrollTop = 0
      focusOn(paneRef.current)
    } else if (returnsRef.current) focusOn(globalThis.document?.getElementById?.(REVIEW_ID) ?? listRef.current)
    returnsRef.current = false
  }, [go, listRef])
  const onClose = () => {
    if (open?.read === null) runs.dismiss()
    returnsRef.current = true
    setHeld(null)
  }
  const isReview = open !== null && open.read !== null
  const closeRef = useRef(onClose)
  useEffect(() => { closeRef.current = onClose })
  useEffect(() => {
    if (!isReview) return undefined
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) closeRef.current() }
    globalThis.document?.addEventListener?.('keydown', onKey)
    return () => { globalThis.document?.removeEventListener?.('keydown', onKey) }
  }, [isReview])
  return {
    read: open?.read ?? null, isOpen: open !== null, run: runs.last, paneRef, onClose,
    onReview: () => {
      if (runs.isSending) return
      runs.dismiss()
      const mine: Open = { visit, read: { phase: 'loading' }, go: {} }
      setHeld(mine)
      void readDoneReview(ctx, repo).then(read => { setHeld(h => (h === mine ? { ...mine, read } : h)) })
    },
    onShow: () => { setHeld({ visit, read: null, go: {} }) },
    onConfirm: review => {
      void runs.confirm(ctx, review, client)
      setHeld({ visit, read: null, go: {} })
    },
    onRefresh: () => { void refreshAll(client); onClose() },
    drop: () => { setHeld(null) },
  }
}

/** In the Finished group: the way to its review, or why there is none. */
export function ReviewButton({ ctx, count, bulk }: { ctx: PluginContext; count: number; bulk: Bulk }) {
  const { status } = useStatusQuery(ctx)
  if (!REVIEW_CAPABILITIES.every(c => hasCapability(status.data, c))) return <p className="fc2-help fc2-wfold-why" data-part="done-older">{OLDER_BACKEND}</p>
  const isSending = bulk.run?.state.phase === 'sending'
  return <div className="fc2-wfold-why">
    <button type="button" id={REVIEW_ID} className="fc2-btn" data-action="review-done" aria-disabled={isSending ? 'true' : undefined} onClick={bulk.onReview}>{`Review ${count} for Mark Done`}</button>
  </div>
}

const OPEN: ReadonlySet<string> = new Set(['changed', 'refused'])
const CLOSED: ReadonlySet<string> = new Set(['done', 'already_done'])
const WORDS: Readonly<Record<string, string>> = { done: 'Marked Done', already_done: 'Already Done', changed: 'Left open \u00b7 Changed', refused: 'Left open \u00b7 Refused', not_found: 'Not found' }
const UNCONFIRMED = 'Not confirmed'

/** `58 marked Done · 3 left open`: each outcome present, counted, a count on one line with what it counts. An outcome this page does not know is not confirmed. */
export function countsOf(results: readonly DoneResult[]): string {
  const n = (is: (outcome: string) => boolean) => results.filter(r => is(r.outcome)).length
  const counts = [[n(o => o === 'done'), 'marked Done'], [n(o => o === 'already_done'), 'already Done'], [n(o => OPEN.has(o)), 'left open'], [n(o => o === 'not_found'), 'not found'],
    [n(o => !Object.hasOwn(WORDS, o)), 'not confirmed']] as const
  return counts.filter(([count]) => count > 0).map(([count, what]) => `${count}\u00a0${what}`).join(' \u00b7 ')
}

/** What a run came to, in one line. */
function saidOf({ entries, state }: DoneRun): string {
  if (state.phase === 'sending') return `Marking ${plural(entries.length, 'Workstream', 'Workstreams')} Done\u2026`
  if (state.phase === 'answered') return countsOf(state.results)
  return state.phase === 'refused' ? state.message : 'Outcome unknown. Refresh Work and check the Decision Trail before reviewing again.'
}

/** In the list, while the result is not on show: a confirmation sent from here and what became of it. */
export function DoneNote({ bulk }: { bulk: Bulk }) {
  if (bulk.run === null || bulk.isOpen) return null
  return <div className="fc2-note fc2-read-note" role="status" data-part="done-note">
    <span key="t">{saidOf(bulk.run)}</span>
    <button key="b" type="button" className="fc2-btn" data-action="show-done" onClick={bulk.onShow}>{'Show result'}</button>
  </div>
}

function Entry({ entry, result, isUnknown }: { entry: WorkDoneEntryV2; result?: DoneResult | undefined; isUnknown: boolean }) {
  const outcome = result === undefined ? (isUnknown ? UNCONFIRMED : null) : WORDS[result.outcome] ?? UNCONFIRMED
  return <li className="fc2-dr-row" data-ws={entry.workstream} data-outcome={result?.outcome}>
    <span key="t" className="fc2-dr-title">{entry.title}</span>
    <span key="s" className="fc2-dr-sub">{`${entry.repo ?? 'No Repository'} \u00b7 ${entry.workstream}`}</span>
    {outcome === null ? null : <span key="o" className="fc2-dr-said">
      {[outcome, result?.reason].filter(Boolean).join(' \u00b7 ')}
      {result?.decision_id == null ? null : <>{' '}<NavLink key="l" href={pageHref({ tab: 'ledger', workstream: entry.workstream })} label={`Decision Trail of ${entry.title}`}>{'Decision Trail'}</NavLink></>}
    </span>}
  </li>
}

const Entries = ({ entries, results = [], isUnknown = false }: { entries: readonly WorkDoneEntryV2[]; results?: readonly DoneResult[]; isUnknown?: boolean }) => {
  const by = new Map(results.map(r => [r.workstream, r]))
  return <ul className="fc2-dr" data-part="done-entries">{entries.map(e => <Entry key={e.workstream} entry={e} result={by.get(e.workstream)} isUnknown={isUnknown} />)}</ul>
}

const Title = ({ children }: { children: string }) => <h2 id={TITLE_ID} className="fc2-dr-head">{children}</h2>
const Cancel = ({ bulk }: { bulk: Bulk }) => <button type="button" className="fc2-btn" data-action="cancel-done" onClick={bulk.onClose}>{'Cancel'}</button>

const consequence = (n: number): string => (n === 1
  ? 'This Workstream stays open even though its Changes have settled. Marking it Done records a decision and moves it to All. New work reopens it.'
  : 'These Workstreams stay open even though their Changes have settled. Marking them Done records a decision for each and moves it to All. New work reopens it.')

function Ready({ review, bulk, repo }: { review: DoneReview; bulk: Bulk; repo: string | null }) {
  const { entries, held } = review
  const n = entries.length
  return <>
    <Title key="h">{held === null ? `Mark ${plural(n, 'Workstream', 'Workstreams')} Done?` : `Mark Done \u00b7 ${plural(n, 'Workstream', 'Workstreams')}`}</Title>
    {held === null ? null : <p key="held" id="fc2-wk-done-held" className="fc2-note" role="status" data-part="done-held">{held}</p>}
    {n === 0 ? null : <p key="c" className="fc2-help" data-part="done-consequence">{`${consequence(n)}${repo === null ? '' : ` Only the Repository ${repo} is listed.`}`}</p>}
    <div key="top" className="fc2-act-row"><Cancel bulk={bulk} /></div>
    <Entries key="e" entries={entries} />
    {n === 0 ? null : <div key="end" className="fc2-act-row">
      <button key="go" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm-done" disabled={held !== null} aria-describedby={held === null ? undefined : 'fc2-wk-done-held'} onClick={() => bulk.onConfirm(review)}>{`Mark ${n} Done`}</button>
      <Cancel key="x" bulk={bulk} />
    </div>}
  </>
}

function Reading({ read, bulk, repo }: { read: ReviewRead; bulk: Bulk; repo: string | null }) {
  if (read.phase === 'ready') return <Ready review={read.review} bulk={bulk} repo={repo} />
  return <>
    <Title key="h">{'Mark Done'}</Title>
    {read.phase === 'loading' ? <div key="w" className="fc2-state" data-state="loading" role="status" aria-busy="true">{'Loading the finished Workstreams\u2026'}</div>
      : <p key="f" className="fc2-note" role="alert" data-part="done-failed">{`Could not read the review: ${read.message}`}</p>}
    <div key="a" className="fc2-act-row">
      {read.phase === 'failed' ? <button key="r" type="button" className="fc2-btn" data-action="reread-done" onClick={bulk.onReview}>{'Retry'}</button> : null}
      <Cancel key="x" bulk={bulk} />
    </div>
  </>
}

/** What is still open or not confirmed first, then what is closed; review order within each. */
function ordered(entries: readonly WorkDoneEntryV2[], results: readonly DoneResult[]): readonly WorkDoneEntryV2[] {
  const closed = new Set(results.filter(r => CLOSED.has(r.outcome)).map(r => r.workstream))
  return [...entries.filter(e => !closed.has(e.workstream)), ...entries.filter(e => closed.has(e.workstream))]
}

function Result({ run, bulk }: { run: DoneRun; bulk: Bulk }) {
  const { entries, state } = run
  const results = state.phase === 'answered' ? state.results : []
  const isUnknown = state.phase === 'unknown'
  return <>
    <Title key="h">{`Mark Done \u00b7 ${entries.length} reviewed`}</Title>
    <p key="s" className="fc2-dr-counts" role="status" data-part="done-said" data-phase={state.phase}>{saidOf(run)}</p>
    <div key="a" className="fc2-act-row">
      {isUnknown ? <button key="r" type="button" className="fc2-btn" data-action="refresh-work" onClick={bulk.onRefresh}>{'Refresh Work'}</button>
        : <button key="b" type="button" className="fc2-link" data-action="close-done" onClick={bulk.onClose}>{'Back to Work'}</button>}
      {isUnknown ? <NavLink key="l" href={pageHref({ tab: 'ledger' })}>{'Decision Trail'}</NavLink> : null}
    </div>
    <Entries key="e" entries={ordered(entries, results)} results={results} isUnknown={isUnknown} />
  </>
}

/** The review or its result, in the detail's place. */
export function DonePane({ bulk, repo }: { bulk: Bulk; repo: string | null }) {
  if (!bulk.isOpen) return null
  return <div ref={bulk.paneRef} className="fc2-work-detail fc2-work-done" tabIndex={-1} role="region" aria-labelledby={TITLE_ID}>
    {bulk.read !== null ? <Reading read={bulk.read} bulk={bulk} repo={repo} /> : bulk.run !== null ? <Result run={bulk.run} bulk={bulk} /> : null}
  </div>
}
