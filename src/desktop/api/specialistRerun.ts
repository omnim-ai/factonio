// The owner's reruns of one specialist reviewer: the open confirmation, its typed reason, the request in flight and what
// became of it, per reviewer of a Unit, in one request scope. A confirmation belongs to the evidence it was opened on: any
// change of that evidence closes it, says so and asks anew. A typed reason stays with its exact served action (its attempt),
// so a refresh never loses it and no other attempt inherits it. The server decides who may be rerun and revalidates every
// POST; the one executor (`actions.ts`) keeps a request single and reuses its idempotency key while nothing was edited.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2, SpecialistReviewerV2, WorkstreamDetailResponse } from '../types/api.generated'
import { INCOMPLETE_RERUN, actionId, isCompleteRerun } from './actionOffer'
import { actionExecutorFor, isStaleState, refreshStale } from './actions'
import type { ActionOutcome } from './actions'
import type { Go } from './host'
import { Emitter, useSubscribed } from './locks'
import { readLogFor } from './reads'
import type { ReadAnswer, ReadLog } from './reads'
import { boundedSet, getOrCreate } from './registry'
import { host } from './runtime'
import { scopeOf, useScopeOf } from './scope'
import { v2Key } from './v2'
import type { V2ClientError } from './v2'

/** The capability of a server that takes `POST /specialists/rerun`. */
export const RERUN_CAPABILITY = 'rerun_specialist'
const KEPT = 64
const NOT_NOW = 'Not available right now.'

/** What a reviewer offers: nothing (an older server), why there is no rerun, or a complete action. */
export type RerunOffer = { readonly action: ActionV2 } | { readonly held: string } | null

/** The served offer of `r` in the governing round `roundId`. */
export function rerunOffer(r: SpecialistReviewerV2, roundId: string | null, capable: boolean): RerunOffer {
  const action = (r as Partial<SpecialistReviewerV2>).rerun_action
  if (!capable || action === undefined) return null
  if (action === null || !action.enabled) return { held: action?.disabled_reason || r.rerun_disabled_reason || NOT_NOW }
  const shown = { round_id: roundId, reviewer_id: r.id, expected_attempt: r.controlling_attempt }
  return isCompleteRerun(action, shown) ? { action } : { held: INCOMPLETE_RERUN }
}

/** A reviewer as last read: the governing round whose roster names it (null: none does), what a confirmation was opened on
 * (`evidence`) and the attempt that counts in that round. */
export interface Seen { readonly reviewer: string; readonly round: string | null; readonly evidence: string; readonly attempt: number }

/** `r` in the governing round `round`: its evidence is that round, the served action with its terms, and the result it would replace. */
export function seenOf(r: SpecialistReviewerV2, offer: RerunOffer, round: string | null): Seen {
  const terms = offer !== null && 'action' in offer ? [actionId(offer.action), offer.action.consequence_label] : null
  return { reviewer: r.id, round, attempt: r.controlling_attempt ?? 0,
    evidence: JSON.stringify([round, terms, r.controlling_attempt, r.state, r.verdict, r.reason, r.findings, r.card_id, r.head_sha]) }
}

/** Whether the reviewer moved on from a request confirmed on `then`: another round governs, its roster no longer names the
 * reviewer, or an attempt later than the one asked for counts. Attempts of different rounds never compare. */
const isPast = (now: Seen, then: Seen, attempt?: number | null): boolean =>
  now.round !== then.round || (attempt ?? then.attempt + 1) < now.attempt

/** The reviewer of `then` as the governing roster `rows` names it; one it does not name has no current round. */
const among = (rows: readonly Seen[], then: Seen): Seen =>
  rows.find(r => r.reviewer === then.reviewer) ?? { reviewer: then.reviewer, round: null, evidence: '', attempt: 0 }

/** The governing roster of Unit `key` in an answered read of its Workstream: never an earlier round's, nor another Unit's. */
function rosterIn(data: unknown, key: string | undefined): Seen[] {
  const review = (data as Partial<WorkstreamDetailResponse> | null)?.units?.find(u => u.key === key)?.specialist_review
  const round = review?.round?.id ?? null
  return (review?.reviewers ?? []).map(r => seenOf(r, rerunOffer(r, round, true), round))
}

export interface RerunNotice {
  readonly kind: 'started' | 'conflict' | 'changed'
  readonly text: string
  /** The read asked for after a conflict: under way, answered, or failed (the last good view stays). */
  readonly refresh?: 'pending' | 'done' | 'failed'
  /** Set when the form that held the focus is gone: the notice takes it, once. */
  readonly go?: Go
  /** It was shown through the change it explains: the next change drops it. */
  readonly aged?: boolean
}

/** Why the last attempt did not go through; `field`: the reason itself was refused. */
export interface RerunFailure { readonly text: string; readonly field: boolean }

interface Slot {
  readonly unit: string
  readonly name: string
  /** As last shown. */
  readonly seen: Seen
  /** As last read since it was opened, whether or not anything shows it. */
  readonly read: Seen | null
  readonly open: boolean
  /** The request in flight, by identity: one a reopened confirmation let go of changes nothing any more. */
  readonly sending: object | null
  /** The reason as sent. */
  readonly sent: string
  /** Recorded: its form stays, locked, until the refresh shows newer evidence. */
  readonly awaiting: boolean
  /** The form that held the focus went while its request was in flight. */
  readonly lost: boolean
  readonly failure: RerunFailure | null
  readonly notice: RerunNotice | null
  /** The action a conflict spent, until a read started after `at` answers. */
  readonly refused: { readonly action: string; readonly at: number } | null
  /** Requests to focus the reason, and the button that opened its form. */
  readonly why?: Go
  readonly opener?: Go
}

/** One confirmation: the reviewer (`unit`: `rerunUnit`) and exactly what was reviewed. */
export interface RerunTerms { readonly unit: string; readonly name: string; readonly action: ActionV2; readonly seen: Seen }

/** The key a Unit's reruns are kept under. */
export const rerunUnit = (workstream: string, unit: string): string => JSON.stringify([workstream, unit])
const slotKey = (unit: string, reviewer: string): string => JSON.stringify([unit, reviewer])
const keyOf = ({ unit, seen }: RerunTerms): string => slotKey(unit, seen.reviewer)
const partsOf = (unit: string): string[] => JSON.parse(unit) as string[]
const detailKey = (unit: string): string => JSON.stringify(v2Key('workstream', partsOf(unit)[0]))
/** The newest evidence of `s`'s reviewer: what a request is judged by when it is answered. */
const newest = (s: Slot): Seen => s.read ?? s.seen
/** Whether `shown` is a view older than what was read: every view comes from a read, which is heard of first. */
const isOlderView = (s: Slot, shown: Seen): boolean => s.read !== null && (s.read.round !== shown.round || s.read.attempt !== shown.attempt)
const sentence = (text: string): string => (/[.!?\u2026]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`)

/** What a 2xx recorded, in the server's own numbers: a replay spent nothing more, and nothing it does not say is claimed. */
export function rerunReceipt(name: string, result: unknown): { attempt: number | null; text: string } {
  const r = (typeof result === 'object' && result !== null ? result : {}) as { attempt?: unknown; replayed?: unknown }
  const attempt = Number.isSafeInteger(r.attempt) ? Number(r.attempt) : null
  const which = attempt === null ? 'Rerun' : `Attempt ${attempt}`
  const said = r.replayed === true ? `${which} was already started by this request. No further Retry used.` : `${which} started. 1 Unit Retry used.`
  return { attempt, text: `${name} \u00b7 ${said}` }
}

const KEPT_VIEW = 'Last known review shown. No automatic retry.'

/** The forge refuses before anything is written; any other 5xx, and no answer at all, leaves the delivery unknown. */
export function rerunFailure(e: V2ClientError): RerunFailure {
  if (e.status === 422 || e.code === 'invalid_request') return { text: sentence(e.message), field: true }
  if (e.status === null && e.code === 'network') return { text: `Connection lost. Submission not confirmed. Check the Unit before confirming again. ${KEPT_VIEW}`, field: false }
  const uncertain = e.status !== null && e.status >= 500 && e.code !== 'forge_unavailable'
  return { text: `${uncertain ? 'Submission not confirmed.' : 'Rerun refused.'} ${sentence(e.message)} ${KEPT_VIEW}`, field: false }
}

const changed = (name: string): RerunNotice =>
  ({ kind: 'changed', aged: true, text: `The review of ${name} changed. Check it below, and confirm again if you still want a rerun.` })
const refusal = (name: string, error: V2ClientError): string => `Rerun of ${name} refused. ${sentence(error.message)}`
/** A notice that takes the focus when `lost`. */
const landing = (lost: boolean): Pick<RerunNotice, 'go'> => (lost ? { go: {} } : {})

/** What is said once `s`'s reviewer shows `seen`: that a form left, else what the change does not outdate. A receipt stays
 * within its own round. */
function saidAt(s: Slot, seen: Seen): RerunNotice | null {
  const foreign = s.notice?.kind === 'started' && seen.round !== s.seen.round
  if (s.open ? s.sending === null : s.awaiting && foreign) return changed(s.name)
  return s.notice === null || s.notice.aged === true || foreign ? null : { ...s.notice, aged: true }
}

/** What `s` holds once its reviewer shows `seen`: no confirmation, and what still has to be said. */
function movedTo(s: Slot, seen: Seen, free: boolean): Slot {
  const lost = (s.open || s.awaiting) && free
  const said = saidAt(s, seen)
  return { ...s, seen, open: false, awaiting: false, lost: lost && s.sending !== null, failure: null, notice: said === null ? null : { ...said, ...landing(lost) } }
}

/** When a request was answered, and whether its form may hand its focus on. */
interface Answered { readonly at: number; readonly held: boolean }
type Client = Pick<QueryClient, 'invalidateQueries'> | null

export class SpecialistReruns extends Emitter {
  private readonly slots = new Map<string, Slot>()
  /** Typed reasons by `actionId`. */
  private readonly drafts = new Map<string, string>()

  constructor(private readonly log: ReadLog) {
    super()
    log.listen(answer => this.onRead(answer))
  }

  slot(unit: string, reviewer: string): Slot | undefined { return this.slots.get(slotKey(unit, reviewer)) }

  /** Whether the confirmation is open on exactly this evidence. */
  isOpen(terms: RerunTerms): boolean {
    const s = this.slots.get(keyOf(terms))
    return s !== undefined && s.open && s.seen.evidence === terms.seen.evidence
  }

  isRefused(terms: RerunTerms): boolean { return this.slots.get(keyOf(terms))?.refused?.action === actionId(terms.action) }

  draft(action: ActionV2): string { return this.drafts.get(actionId(action)) ?? '' }

  /** What became of the reruns of `unit`, whether or not their reviewers are still on the roster. */
  notices(unit: string): readonly (readonly [string, RerunNotice])[] {
    return [...this.slots].flatMap(([key, s]) => (s.unit === unit && s.notice !== null ? [[key, s.notice] as const] : []))
  }

  private patch(key: string, change: Partial<Slot>): void {
    const s = this.slots.get(key)
    if (s === undefined) return
    this.slots.set(key, { ...s, ...change })
    this.emit()
  }

  open(terms: RerunTerms): void {
    const { unit, name, seen } = terms
    const failure = this.slots.get(keyOf(terms))?.failure ?? null
    boundedSet(this.slots, keyOf(terms), { unit, name, seen, read: null, open: true, sending: null, sent: '', awaiting: false, lost: false, failure, notice: null, refused: null, why: {} }, KEPT)
    this.emit()
  }

  cancel(terms: RerunTerms): void { this.patch(keyOf(terms), { open: false, opener: {} }) }

  toWhy(terms: RerunTerms): void { this.patch(keyOf(terms), { why: {} }) }

  /** What was said of the reason itself goes with an edit; an unconfirmed delivery stays said. */
  edit(terms: RerunTerms, why: string): void {
    boundedSet(this.drafts, actionId(terms.action), why, KEPT)
    this.patch(keyOf(terms), this.slots.get(keyOf(terms))?.failure?.field === true ? { failure: null } : {})
  }

  /** `unit` shows `rows` now: a confirmation opened on other evidence closes. `isFree`: nothing holds the focus. */
  observe(unit: string, rows: readonly Seen[], isFree: () => boolean): void {
    for (const [key, s] of [...this.slots]) {
      if (s.unit !== unit) continue
      const seen = among(rows, s.seen)
      if (seen.evidence !== s.seen.evidence && !isOlderView(s, seen)) this.patch(key, movedTo(s, seen, isFree()))
    }
  }

  /** Every read of a Unit's Workstream tells what its reviewers are at now, shown or not. */
  private onRead(answer: ReadAnswer): void {
    const current = answer.ok && !this.log.superseded(answer)
    for (const [id, s] of [...this.slots]) {
      if (answer.key !== detailKey(s.unit)) continue
      if (current) this.patch(id, { read: among(rosterIn(answer.data, partsOf(s.unit)[1]), s.seen) })
      if (s.refused !== null && answer.started > s.refused.at) this.reread(id, s, answer.ok)
    }
  }

  /** The first read asked for after a conflict opens the offer again, or says that the view is the last good one. */
  private reread(id: string, s: Slot, ok: boolean): void {
    const notice = s.notice?.refresh === undefined ? s.notice : { ...s.notice, refresh: ok ? 'done' as const : 'failed' as const }
    this.patch(id, { refused: ok ? null : s.refused, notice })
  }

  /** Post the confirmation once. `held`: whether its form may hand its focus on when it is answered. True when the form
   * stays open with what went wrong. */
  async submit(ctx: Pick<PluginContext, 'rest'>, terms: RerunTerms, client: Client, held: () => boolean): Promise<boolean> {
    const key = keyOf(terms)
    const s = this.slots.get(key)
    if (s === undefined || !s.open || s.sending !== null || s.seen.evidence !== terms.seen.evidence) return false
    const sent = this.draft(terms.action)
    const request = {}
    this.patch(key, { sending: request, sent, failure: null, notice: null, lost: false })
    const out = await actionExecutorFor(ctx).run(terms.action, { why: sent }, client)
    const at = this.log.mark()  // the refresh a stale refusal asks for starts after it
    this.after(out, terms, client)
    const now = this.slots.get(key)
    if (now === undefined || now.sending !== request) return false
    this.patch(key, { sending: null })
    this.settle(out, now, terms, { at, held: held() })
    return this.slots.get(key)?.failure != null
  }

  /** What an answer means wherever its form is by now: a used reason is gone, a stale refusal asks for a fresh read
   * unless a newer one already moved the reviewer on. */
  private after(out: ActionOutcome, terms: RerunTerms, client: Client): void {
    if (out.ok) this.drafts.delete(actionId(terms.action))
    else if (!('skipped' in out) && isStaleState(out.error) && !this.isLate(terms)) refreshStale(client, refusal(terms.name, out.error))
  }

  private isLate(terms: RerunTerms): boolean {
    const now = this.slots.get(keyOf(terms))
    return now !== undefined && isPast(newest(now), terms.seen)
  }

  private settle(out: ActionOutcome, now: Slot, terms: RerunTerms, answered: Answered): void {
    if ('skipped' in out) return
    const receipt = out.ok ? rerunReceipt(terms.name, out.result) : null
    // An answer about another round, or an attempt older than the one that counts, says nothing, now or on the next view.
    if (isPast(newest(now), terms.seen, receipt?.attempt)) this.patch(keyOf(terms), { open: false })
    else if (receipt !== null) this.started(now, terms, receipt.text)
    else if (!out.ok) this.failed(now, terms, out.error, answered)
  }

  private failed(now: Slot, terms: RerunTerms, error: V2ClientError, answered: Answered): void {
    // A refusal of evidence that is no longer current says nothing of what is.
    if (newest(now).evidence !== terms.seen.evidence) this.patch(keyOf(terms), { notice: { ...changed(terms.name), ...landing(now.lost) } })
    else if (isStaleState(error)) this.conflict(terms, error, answered)
    else this.patch(keyOf(terms), { failure: rerunFailure(error) })
  }

  private started(now: Slot, terms: RerunTerms, text: string): void {
    const awaiting = now.seen.evidence === terms.seen.evidence
    this.patch(keyOf(terms), { open: false, awaiting, notice: { kind: 'started', text, aged: !awaiting, ...landing(now.lost) } })
    host.notify({ kind: 'success', message: text })
  }

  /** The offer is spent until the Unit is read again; what was typed stays with it. */
  private conflict(terms: RerunTerms, error: V2ClientError, { at, held }: Answered): void {
    this.patch(keyOf(terms), { open: false, refused: { action: actionId(terms.action), at },
      notice: { kind: 'conflict', text: refusal(terms.name, error), refresh: 'pending', ...landing(held) } })
  }
}

const stores = new WeakMap<object, SpecialistReruns>()

/** The reruns of this context in the current request scope; the caller re-renders on every change. */
export function useSpecialistReruns(ctx: Pick<PluginContext, 'rest'>): SpecialistReruns {
  useScopeOf(ctx)
  return useSubscribed(getOrCreate(stores, scopeOf(ctx), () => new SpecialistReruns(readLogFor(ctx))))
}
