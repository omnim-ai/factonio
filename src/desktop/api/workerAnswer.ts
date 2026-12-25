// The owner's one-click answer to a worker's question and the resume a saved answer still owes. Every surface posts the
// served action through the one `ActionExecutor`; how it ended is kept here per inbox item, so the card can say it after
// the refresh that removes, replaces or updates the item. An end the server did not state stays `unconfirmed`, and
// locks the item, until a fresh Inbox read succeeds. The lists the card is drawn from may keep an old copy (a failed
// refetch looks like any other), so what may be sent after a submission comes from `shownAfter`: an item read since.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2, InboxItemV2 } from '../types/api.generated'
import { ANSWER_ACTIONS, actionExecutorFor } from './actions'
import type { ActionOutcome } from './actions'
import { Emitter, storeFor, useSubscribed } from './locks'
import { useEffect } from './runtime'
import { V2_KEY, getInbox, parseV2Error } from './v2'

/** Copies of an item known to be out of date: those that ask `question` (`questionOf`), or only those that also serve
 * these `actions` (`servedOf`). */
interface StaleCopy { readonly question: string; readonly actions: string | null }

/** How one submission ended. */
export interface AnswerEnd {
  /** Which submission this is: every later state of its end keeps it. */
  readonly n: number
  readonly end: 'sent' | 'refused' | 'unconfirmed'
  readonly op: 'answer' | 'resume'
  /** The question it was for (`request_key`), and what the owner was looking at. */
  readonly key: string
  readonly item: InboxItemV2
  readonly title: string
  /** The choice it was about, for a saved answer. */
  readonly choice: string | null
  readonly message: string
  /** The refusal is that another question took this one's place. */
  readonly replaced: boolean
  /** Why the Inbox could not be read again, if that failed. */
  readonly unread: string | null
  /** `now` is the item as read since the submission (null: it left the Inbox). */
  readonly settled: boolean
  readonly now: InboxItemV2 | null
  /** The copies known to be out of date: of the item submitted, and those of the submissions before. */
  readonly stale: readonly StaleCopy[]
  /** The question first seen since (null: none, the item was gone; undefined: not seen yet). A later one ends what this
   * says: `over`. */
  readonly next: string | null | undefined
  readonly over: boolean
  /** The owner moved on from it (`forgetSettled`). */
  readonly left: boolean
}

class AnswerEnds extends Emitter {
  private readonly ends = new Map<string, AnswerEnd>()
  /** The end whose text should take focus once it is on screen. */
  private focus: number | null = null
  get(id: string): AnswerEnd | null { return this.ends.get(id) ?? null }
  /** The item of the newest end still kept. */
  latest(): string | null { return [...this.ends.values()].findLast(e => !e.left)?.item.id ?? null }
  set(id: string, end: AnswerEnd | null, focus: boolean): void {
    this.ends.delete(id)
    if (end !== null) this.ends.set(id, end)
    this.focus = focus && end !== null ? end.n : null
    this.emit()
  }
  /** Keep what a render made of `end` (`shownAfter`), unless it changed since. It changes nothing on screen, so nobody
   * is told. */
  keep(end: AnswerEnd, seen: AnswerEnd): void {
    if (this.ends.get(end.item.id) === end) this.ends.set(end.item.id, seen)
  }
  /** Say nothing more of any settled end: the owner moved on. An unsettled one still locks its item, and each keeps
   * which copies of its item are out of date. */
  forgetSettled(): void {
    for (const [id, end] of this.ends) if (end.settled) this.ends.set(id, { ...end, over: true, left: true })
    this.emit()
  }
  /** Whether `end` still waits for focus; true once. */
  takeFocus(end: AnswerEnd): boolean {
    if (this.focus !== end.n) return false
    this.focus = null
    return true
  }
}

const registry = new WeakMap<object, Map<string, AnswerEnds>>()
export const answerEndsFor = (ctx: object): AnswerEnds => storeFor(registry, ctx, 'ends', () => new AnswerEnds())
export const useAnswerEnds = (ctx: object): AnswerEnds => useSubscribed(answerEndsFor(ctx))

/** The served answer and resume actions of `item`. */
export const answerActions = (item: InboxItemV2): ActionV2[] => item.actions.filter(a => ANSWER_ACTIONS.has(a.kind))
const keyOf = (item: InboxItemV2 | null): string | null => item?.intervention?.request_key ?? null

/** Which question `item` asks and the answer saved for it: once that moved on, it never comes back. */
const questionOf = (item: InboxItemV2): string => JSON.stringify([keyOf(item), item.intervention?.answer?.option_id ?? null])
/** What `item` lets the owner send; unlike its question, this can change back (a pause that ends). */
const servedOf = (item: InboxItemV2): string => JSON.stringify(answerActions(item).map(a => [a.kind, a.enabled, a.disabled_reason, a.pins]))
const isStale = (end: AnswerEnd, item: InboxItemV2): boolean =>
  end.stale.some(c => c.question === questionOf(item) && (c.actions === null || c.actions === servedOf(item)))

/** What is still out of date once the Inbox itself was read as `now`: if that asks the question submitted, only the copy
 * that was submitted, unless `now` serves the same. */
function staleAfterRead({ stale, item }: AnswerEnd, now: InboxItemV2 | null): readonly StaleCopy[] {
  if (now === null) return stale
  const [question, actions] = [questionOf(now), servedOf(now)]
  return stale.map(c => (c.question === question && c.actions === null ? { question, actions: servedOf(item) } : c))
    .filter(c => c.question !== question || c.actions !== actions)
}

/** `end` once `now` was read after its submission; `stale`: the copies still out of date (by default, a list that shows
 * `now` has caught up with its question). */
function settledOn(end: AnswerEnd, now: InboxItemV2 | null, stale: readonly StaleCopy[] = end.stale.filter(c => now === null || c.question !== questionOf(now))): AnswerEnd {
  const key = keyOf(now)
  const first = end.end === 'sent' ? end.key : end.next === undefined ? key : end.next
  const later = key !== null && key !== end.key && key !== first
  return { ...end, settled: true, unread: null, now, stale, next: key ?? end.next ?? null, over: end.over || later }
}

/** `kept` once a list showed `listed`, no copy known to be out of date. A card passes on the item it stands in with
 * (`kept.now`), which is no news of the list; and a list without the item may be as old as any, so it settles no refusal:
 * that waits for a read, or for a later question. */
function seenIn(kept: AnswerEnd, listed: InboxItemV2 | null): AnswerEnd {
  if (listed !== null && listed === kept.now) return kept
  return listed === null && kept.end === 'refused' && !kept.settled ? { ...kept, next: null } : settledOn(kept, listed)
}

/** Whether the item read since `end` still stands in for a list copy of the same question. */
export const standsIn = ({ now, stale }: AnswerEnd): boolean => now !== null && stale.some(c => c.question === questionOf(now))

export interface Shown {
  /** The end that still says something about `item`. */
  readonly end: AnswerEnd | null
  /** The current item; null while nothing read since the submission says what it is, or when it is gone. */
  readonly item: InboxItemV2 | null
  /** The kept end's state after this, said or not. */
  readonly seen: AnswerEnd | null
}

/**
 * What to show for the `listed` item (null: not in the list) after the submission that ended as `kept`. A copy known to
 * be out of date is never current, whatever the list query says of itself: the item read since stands in for it. An
 * unconfirmed end stays until its own check, and a sent one until the Card asks something new.
 */
export function shownAfter(kept: AnswerEnd | null, listed: InboxItemV2 | null): Shown {
  if (kept === null) return { end: null, item: listed, seen: null }
  if (kept.end === 'unconfirmed') return { end: kept, item: null, seen: kept }
  const old = listed !== null && isStale(kept, listed)
  const seen = old ? kept : seenIn(kept, listed)
  // An out-of-date copy with nothing to stand in for it is explained again, never drawn.
  if (seen.over && !(old && seen.now === null)) return { end: null, item: seen.now, seen }
  return { end: seen, item: seen.end === 'sent' ? null : seen.now, seen }
}

/** `shownAfter` for the item `id`, live. */
export function useShownAfter(ctx: PluginContext, id: string, listed: InboxItemV2 | null): Shown {
  const ends = useAnswerEnds(ctx)
  const kept = ends.get(id)
  const shown = shownAfter(kept, listed)
  useEffect(() => { if (kept !== null && shown.seen !== null) ends.keep(kept, shown.seen) })
  return shown
}

/** The item to draw a card from: `listed`, or the one read since an answer when that copy is out of date. */
export const useCurrentItem = (ctx: PluginContext, listed: InboxItemV2): InboxItemV2 => useShownAfter(ctx, listed.id, listed).item ?? listed

/** The answer or resume of `item` now in flight, whichever surface sent it. */
export const sendingOf = (ctx: PluginContext, item: InboxItemV2): ActionV2 | undefined => {
  const own = new Set(answerActions(item).map(a => a.endpoint))
  return actionExecutorFor(ctx).outstanding().find(a => ANSWER_ACTIONS.has(a.kind) && own.has(a.endpoint))
}

const SENT = 'Your answer was added as a comment. This Card resumed and is queued to run.'
const RESUMED = 'This Card resumed and is queued to run. No new comment was added.'
const LOST = 'The reply was lost. Refresh to check before you do anything else.'

type Ended = Pick<AnswerEnd, 'end' | 'title' | 'message' | 'replaced'>
type Posted = Exclude<ActionOutcome, { skipped: true }>

function endOf(out: Posted, op: AnswerEnd['op'], label: string): Ended {
  if (out.ok) return { end: 'sent', replaced: false, title: `Answered: ${label}`, message: op === 'answer' ? SENT : RESUMED }
  const { status, code, message } = out.error
  if (status === null || status >= 500) {
    return { end: 'unconfirmed', replaced: false, title: op === 'answer' ? 'Answer not confirmed' : 'Resume not confirmed', message: status === null ? LOST : message }
  }
  if (code === 'resume_pending') return { end: 'refused', replaced: false, title: 'Answer saved, Card not resumed', message }
  return { end: 'refused', replaced: code === 'stale_snapshot', title: op === 'answer' ? 'Your answer was not sent' : 'This Card was not resumed', message }
}

/** Whether focus is on a kept end's text, or was lost with the element that held it. */
function focusIsOurs(): boolean {
  const doc = globalThis.document as Partial<Document> | undefined
  const at = doc?.activeElement ?? null
  return at === null || at === doc?.body || at.closest('[data-part="answer-end"]') !== null
}

type Client = Pick<QueryClient, 'invalidateQueries'>

/** Read the Inbox and return what that makes of an end; the read failing leaves an unsettled one locked, saying why. */
async function readInbox(ctx: PluginContext, id: string): Promise<(held: AnswerEnd) => AnswerEnd> {
  try {
    const { items } = await getInbox(ctx, { scope: 'global' })
    if (!Array.isArray(items)) throw new Error('the Inbox reply is not readable.')
    const found = items.find(i => i.id === id)
    // A copy of its own, so that it is never taken for a list's.
    const now = found === undefined ? null : { ...found }
    return held => settledOn(held.end === 'unconfirmed' ? { ...held, ...checkedEnd(held, now) } : held, now, staleAfterRead(held, now))
  } catch (err) {
    const unread = `Could not refresh: ${parseV2Error(err).message}`
    return held => (held.settled ? held : { ...held, unread })
  }
}

/** Change the end of submission `n`, unless another submission replaced it. */
function change(ctx: PluginContext, { item: { id }, n }: AnswerEnd, to: (held: AnswerEnd) => AnswerEnd, focus: boolean): void {
  const ends = answerEndsFor(ctx)
  const held = ends.get(id)
  if (held?.n === n) ends.set(id, to(held), focus)
}

/** Refresh the lists and read the Inbox for `end` itself: a finished invalidation does not prove that a list was read. A
 * sent answer leaves nothing to send, so the lists are enough. Once they are drawn again, focus lost with the element
 * that held it returns to the end. */
async function reconcile(ctx: PluginContext, client: Client, end: AnswerEnd, focus: () => boolean): Promise<void> {
  const lists = client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
  if (end.end !== 'sent') {
    const to = await readInbox(ctx, end.item.id)
    change(ctx, end, to, focus())
  }
  await lists
  change(ctx, end, held => held, focusIsOurs())
}

let submissions = 0

/** The choice to name while the saved one cannot be read: another tab may have saved a different one, so an answer names
 * only what was chosen here. */
const choiceOf = (out: Posted, op: AnswerEnd['op'], label: string): string | null =>
  !out.ok && out.error.code === 'resume_pending' ? `${op === 'answer' ? 'You chose' : 'Saved answer'}: ${label}.` : null

/** Post one served answer or resume of `item`; nothing while another one of it is in flight. `label`: its choice. */
export async function submitAnswer(ctx: PluginContext, client: Client, item: InboxItemV2, action: ActionV2, label: string): Promise<void> {
  if (sendingOf(ctx, item) !== undefined) return
  const ends = answerEndsFor(ctx)
  // The last end has nothing more to say, but the list may still hold a copy it knows to be out of date.
  const last = ends.get(item.id)
  if (last !== null) ends.set(item.id, { ...last, over: true }, false)
  const out = await actionExecutorFor(ctx).run(action, {}, null)
  if ('skipped' in out) return
  const op = action.pins['op'] === 'resume' ? 'resume' : 'answer'
  const end: AnswerEnd = { ...endOf(out, op, label), n: ++submissions, op, key: String(action.pins['request_key']), item, choice: choiceOf(out, op, label),
    unread: null, settled: false, now: null, stale: [{ question: questionOf(item), actions: null }, ...(last?.stale ?? [])], next: undefined, over: false, left: false }
  ends.set(item.id, end, true)
  if (end.end !== 'unconfirmed') await reconcile(ctx, client, end, focusIsOurs)
}

/** What a fresh Inbox read says of an unconfirmed end. */
function checkedEnd(end: AnswerEnd, now: InboxItemV2 | null): Ended {
  if (now === null) return { end: 'refused', replaced: false, title: 'No longer waiting', message: 'This Card is not waiting for an answer now.' }
  if (keyOf(now) !== end.key) return { end: 'refused', replaced: true, title: 'The question changed', message: 'The worker\u2019s request changed. Review the current one before you send anything.' }
  if (now.intervention?.answer != null) return { end: 'refused', replaced: false, title: 'Answer saved, Card not resumed', message: 'Your answer is saved. This Card is still blocked.' }
  return { end: 'refused', replaced: false, title: 'Your answer was not sent', message: 'It was not saved. You can choose again.' }
}

/** Read the Inbox again for `end`: until that succeeds, nothing can be sent and it says why. */
export async function checkAnswer(ctx: PluginContext, client: Client, end: AnswerEnd): Promise<void> {
  await reconcile(ctx, client, end, () => true)
}
