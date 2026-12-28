// The owner's one confirmation of a served list of finished Workstreams (`GET /v2/work/done-review`, `POST /v2/work/done`),
// per plugin context and request scope. A review is read once and sent back as it was served, at most once; what became of
// it stays until the owner closes it, wherever the page went meanwhile. An answer that did not come, or cannot be read, is
// an unknown outcome: it is looked up, never sent again.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2, WorkDoneEntryV2, WorkDoneResponse, WorkDoneReviewResponse } from '../types/api.generated'
import { MARK_WORK_DONE, actionExecutorFor, refreshAll } from './actions'
import type { ActionOutcome } from './actions'
import { Emitter, useSubscribed } from './locks'
import { getOrCreate } from './registry'
import { scopeOf, useScopeOf } from './scope'
import { getWorkDoneReview, isRecord, parseV2Error } from './v2'

export const REVIEW_CAPABILITIES = ['v2_work_done_review', 'v2_work_done'] as const
export const OLDER_BACKEND = 'Reviewing them all for Mark Done needs a newer Factonio backend.'
const UNREADABLE = 'Factonio sent an answer this page cannot read.'
const NOT_NOW = 'Nothing can be confirmed right now.'
const NOT_SENT = 'The connection or profile changed before this was sent. Nothing was written.'

/** `held`: why these entries cannot be confirmed; null when they can. */
export interface DoneReview { readonly entries: readonly WorkDoneEntryV2[]; readonly review: string | null; readonly held: string | null }
export type ReviewRead = { readonly phase: 'loading' } | { readonly phase: 'failed'; readonly message: string } | { readonly phase: 'ready'; readonly review: DoneReview }

const isText = (v: unknown): v is string => typeof v === 'string' && v !== ''
const isEntry = (e: unknown): boolean => isRecord(e) && ['workstream', 'title', 'pin'].every(k => isText(e[k]))
const isReview = (d: unknown): d is WorkDoneReviewResponse => isRecord(d) && Array.isArray(d['entries']) && d['entries'].every(isEntry) && d['count'] === d['entries'].length

/** Reads the review once. Never throws. */
export async function readDoneReview(ctx: Pick<PluginContext, 'rest'>, repo: string | null): Promise<ReviewRead> {
  try {
    const d: unknown = await getWorkDoneReview(ctx, repo === null ? {} : { repo })
    if (!isReview(d)) return { phase: 'failed', message: UNREADABLE }
    const review = isText(d.review) && d.entries.length > 0 ? d.review : null
    return { phase: 'ready', review: { entries: d.entries, review, held: review === null ? d.disabled_reason ?? NOT_NOW : null } }
  } catch (err) {
    const { status, message } = parseV2Error(err)
    return { phase: 'failed', message: status === 404 || status === 405 ? OLDER_BACKEND : message }
  }
}

export type DoneResult = WorkDoneResponse['results'][number]
export type DoneState =
  | { readonly phase: 'sending' }
  | { readonly phase: 'answered'; readonly results: readonly DoneResult[] }
  /** Nothing was written. */
  | { readonly phase: 'refused'; readonly message: string }
  | { readonly phase: 'unknown' }
export interface DoneRun { readonly entries: readonly WorkDoneEntryV2[]; readonly state: DoneState }

/** The confirmation as the one executor sends it. No served action has a list of entries among its pins; they are posted as they are. */
const actionOf = ({ entries, review }: DoneReview): ActionV2 => ({
  kind: MARK_WORK_DONE, label: `Mark ${entries.length} Done`, consequence_label: '', enabled: review !== null, disabled_reason: null, endpoint: '/v2/work/done', method: 'POST',
  pins: { review, entries } as unknown as ActionV2['pins'], inputs: [], confirmation: 'confirm', accepts_idempotency_key: false,
} as Omit<ActionV2, 'terms'> as ActionV2) // `terms` are those of a delivery, which this is not

/** One result for each entry, in its order: anything else says nothing of what was written. */
const isAnswer = (d: unknown, entries: readonly WorkDoneEntryV2[]): d is WorkDoneResponse => isRecord(d) && Array.isArray(d['results'])
  && d['results'].length === entries.length && d['results'].every((r: unknown, i) => isRecord(r) && r['workstream'] === entries[i]?.workstream && isText(r['outcome']))

/** What the route answers before anything is written; any other failure leaves the outcome unknown. */
const REFUSALS: ReadonlySet<number | null> = new Set([401, 403, 404, 405, 409, 422])

function stateOf(out: ActionOutcome, entries: readonly WorkDoneEntryV2[]): DoneState {
  if (out.ok) return isAnswer(out.result, entries) ? { phase: 'answered', results: out.result.results } : { phase: 'unknown' }
  if ('skipped' in out) return { phase: 'refused', message: NOT_SENT }
  return REFUSALS.has(out.error.status) ? { phase: 'refused', message: out.error.message } : { phase: 'unknown' }
}

export class DoneRuns extends Emitter {
  private run: DoneRun | null = null
  /** The reviews sent, whatever became of them. */
  private readonly sent = new WeakSet<DoneReview>()

  get last(): DoneRun | null { return this.run }
  get isSending(): boolean { return this.run?.state.phase === 'sending' }

  private set(run: DoneRun | null): void {
    this.run = run
    this.emit()
  }

  /** Sends `review` once; its reads are asked for again whatever became of it. */
  async confirm(ctx: Pick<PluginContext, 'rest'>, review: DoneReview, client: Pick<QueryClient, 'invalidateQueries'> | null): Promise<void> {
    if (this.isSending || review.review === null || this.sent.has(review)) return
    this.sent.add(review)
    const { entries } = review
    this.set({ entries, state: { phase: 'sending' } })
    const out = await actionExecutorFor(ctx).run(actionOf(review), {}, client)
    this.set({ entries, state: stateOf(out, entries) })
    if (!out.ok) void refreshAll(client)
  }

  /** The owner has seen what became of it; one still being sent stays. */
  dismiss(): void { if (this.run !== null && !this.isSending) this.set(null) }
}

const stores = new WeakMap<object, DoneRuns>()

/** The confirmations of this context in the current request scope; the caller re-renders on every change. */
export function useDoneRuns(ctx: Pick<PluginContext, 'rest'>): DoneRuns {
  useScopeOf(ctx)
  return useSubscribed(getOrCreate(stores, scopeOf(ctx), () => new DoneRuns()))
}
