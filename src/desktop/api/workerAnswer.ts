// The owner's one-click answer to a worker's question and the resume a saved answer still owes. Every surface posts the
// served action through the one `ActionExecutor`; how it ended is kept here per inbox item, so the card can say it after
// the refresh that removes, replaces or updates the item. An end the server did not state stays `unconfirmed`, and
// locks the item, until a fresh Inbox read succeeds. Each list the card is drawn from is its own cache and may keep an
// old copy (a failed refetch looks like any other), so every Inbox read goes through `readInbox`, which orders them: after
// a submission the newest read of the item, not the list drawn last, says what it asks and what may be sent.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2, InboxItemV2, InboxResponse } from '../types/api.generated'
import { ANSWER_ACTIONS, actionExecutorFor } from './actions'
import type { ActionOutcome } from './actions'
import { Emitter, storeFor, useSubscribed } from './locks'
import { getOrCreate } from './registry'
import { useEffect } from './runtime'
import { scopeOf, useScopeOf } from './scope'
import { V2_KEY, getInbox, parseV2Error } from './v2'
import type { InboxQuery } from './v2'

const keyOf = (item: InboxItemV2 | null): string | null => item?.intervention?.request_key ?? null
const isAnswered = (item: InboxItemV2): boolean => item.intervention?.answer != null
/** What tells two copies of an item apart: its question, the answer saved for it and what it lets the owner send. */
const copyOf = (item: InboxItemV2): string =>
  JSON.stringify([keyOf(item), item.intervention?.answer?.option_id ?? null, answerActions(item).map(a => [a.kind, a.enabled, a.disabled_reason, a.pins])])

/** Orders the Inbox reads (by their start) and the submissions (by their end) of this client. */
let clock = 0

/** What every list of this client has shown of one inbox item. A question that was replaced, or answered, never comes
 * back; what it lets the owner send can (a pause that ends). */
class ItemReads {
  /** The newest read that says what the item is (null: it left the Inbox), and when that read started. */
  at = 0
  now: InboxItemV2 | null = null
  private asked: string | null = null
  private readonly copies = new Set<string>()
  private readonly replaced = new Set<string>()
  private readonly answered = new Set<string>()

  /** Remember `item` as a copy that exists, current or not. */
  note(item: InboxItemV2): void {
    this.copies.add(copyOf(item))
    const key = keyOf(item)
    if (key !== null && isAnswered(item)) this.answered.add(key)
  }

  /** Whether `item` asks a question already replaced, or shows an answered one as open. */
  isPast(item: InboxItemV2): boolean {
    const key = keyOf(item)
    return key !== null && (this.replaced.has(key) || (this.answered.has(key) && !isAnswered(item)))
  }

  /** Whether no read or list has shown this copy yet. */
  isNew(item: InboxItemV2): boolean { return !this.copies.has(copyOf(item)) && !this.isPast(item) }

  /** Take the item as read `at`; false for an older read, and for one that shows a question already past. */
  take(at: number, item: InboxItemV2 | null): boolean {
    if (at < this.at || (item !== null && this.isPast(item))) return false
    this.at = at
    this.now = item
    const key = keyOf(item)
    if (key === null || key === this.asked) return true
    if (this.asked !== null) this.replaced.add(this.asked)
    this.asked = key
    return true
  }
}

/** How one submission ended. */
export interface AnswerEnd {
  /** Which submission this is: every later state of its end keeps it. */
  readonly n: number
  /** When it ended: only an Inbox read started later says what became of it. */
  readonly at: number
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
  /** It says that the Card still waits on this question: true only while that is what was read. */
  readonly stuck: boolean
  /** Why the Inbox could not be read again, if that failed. */
  readonly unread: string | null
  /** `now` is the item as read since the submission (null: it left the Inbox). */
  readonly settled: boolean
  readonly now: InboxItemV2 | null
  /** The question first seen since (null: none, the item was gone; undefined: not seen yet). A later one ends what this
   * says: `over`. */
  readonly next: string | null | undefined
  readonly over: boolean
  /** The owner moved on from it (`forgetSettled`). */
  readonly left: boolean
}

/** Which submission's end should take focus (`askFocus`, `handFocus`). */
interface Ask { readonly n: number; readonly from: AnswerEnd | null; readonly row: Element | null }

class AnswerEnds extends Emitter {
  private readonly ends = new Map<string, AnswerEnd>()
  private readonly reads = new Map<string, ItemReads>()
  /** The newest submission whose end should take focus once it is on screen. */
  private focus: Ask | null = null
  get(id: string): AnswerEnd | null { return this.ends.get(id) ?? null }
  /** The item of the newest end still kept. */
  latest(): string | null { return [...this.ends.values()].findLast(e => !e.left)?.item.id ?? null }
  /** The ends still kept for a Workstream's items, oldest first. */
  keptOf(workstream: string): AnswerEnd[] { return [...this.ends.values()].filter(e => !e.left && e.item.workstream === workstream) }
  set(id: string, end: AnswerEnd): void {
    this.ends.delete(id)
    this.ends.set(id, end)
    this.emit()
  }
  /** What this client has read of the item `id`. */
  readsOf(id: string): ItemReads { return getOrCreate(this.reads, id, () => new ItemReads()) }
  /** Take in one successful Inbox read, started `at`; `whole`: an item it leaves out left the Inbox (a chat's own list
   * leaves out more). An older read, or one that shows a question already past, says nothing new. */
  read(at: number, items: readonly InboxItemV2[], whole: boolean): void {
    const found = new Map(items.map(i => [i.id, i]))
    for (const item of items) if (item.kind === 'reply_blocked') this.readsOf(item.id).note(item)
    let told = false
    for (const [id, reads] of this.reads) {
      const now = found.get(id) ?? null
      if ((now !== null || whole) && reads.take(at, now)) told = this.settle(id, at, now) || told
    }
    if (told) this.emit()
  }
  private settle(id: string, at: number, now: InboxItemV2 | null): boolean {
    const end = this.ends.get(id)
    if (end === undefined || end.end === 'unconfirmed' || at < end.at) return false
    this.ends.set(id, settledOn(end, now))
    return true
  }
  /** Keep what a render made of `kept` for the `listed` copy (`shownAfter`), unless it changed since. It changes nothing
   * on screen, so nobody is told. */
  drawn(id: string, listed: InboxItemV2 | null, kept: AnswerEnd | null, seen: AnswerEnd | null): void {
    if (seen !== null && seen !== kept && this.get(id) === kept) this.ends.set(id, seen)
    if (listed !== null) this.readsOf(id).note(listed)
  }
  /** Say nothing more of any settled end: the owner moved on. An unsettled refusal still locks its item. */
  forgetSettled(): void {
    for (const [id, end] of this.ends) if (end.settled || end.end === 'sent') this.ends.set(id, { ...end, over: true, left: true })
    this.emit()
  }
  /** The owner sent submission `n`, or had it checked: how that ends takes focus once drawn. `from`: the end being checked,
   * which does not take it meanwhile. */
  askFocus(n: number, from: AnswerEnd | null = null): void { if ((this.focus?.n ?? 0) <= n) this.focus = { n, from, row: null } }
  /** The control or text of submission `n` that holds focus is about to go: its end takes focus where it is next drawn,
   * unless its sidebar `row` went too: a moved row gives its focus back to the control that had it. */
  handFocus(n: number, row: Element | null): void {
    const asked = this.focus
    if (asked === null || asked.n < n || (asked.n === n && asked.row !== null)) this.focus = { n, from: null, row }
  }
  /** Whether `end` takes focus now; asked for once, and dropped if the owner has moved focus elsewhere. */
  takeFocus(end: AnswerEnd): boolean {
    const ask = this.focus
    if (ask?.n !== end.n || ask.from === end) return false
    this.focus = null
    return ask.row?.isConnected !== false && focusIsOurs()
  }
}

const registry = new WeakMap<object, Map<string, AnswerEnds>>()
/** The ends and reads of this context in the current request scope: they say nothing of another connection or profile. */
export const answerEndsFor = (ctx: object): AnswerEnds => storeFor(registry, scopeOf(ctx), 'ends', () => new AnswerEnds())
export function useAnswerEnds(ctx: object): AnswerEnds {
  useScopeOf(ctx)
  return useSubscribed(answerEndsFor(ctx))
}

/** The served answer and resume actions of `item`. */
export const answerActions = (item: InboxItemV2): ActionV2[] => item.actions.filter(a => ANSWER_ACTIONS.has(a.kind))

/** `end` once `now` was read after its submission. */
function settledOn(end: AnswerEnd, now: InboxItemV2 | null): AnswerEnd {
  const key = keyOf(now)
  const first = end.end === 'sent' ? end.key : end.next === undefined ? key : end.next
  const later = key !== null && key !== end.key && key !== first
  return { ...end, settled: true, unread: null, now, next: key ?? end.next ?? null, over: end.over || later }
}

/** `kept` once a list showed `listed`. Only a copy no read has shown yet moves it on; any other is a cache's. A list
 * without the item may be as old as any, so it settles no refusal: that waits for a read, or for a later question.
 * shortcut: a copy cached before this plugin context existed (a plugin reload) looks new until a read replaces it; seed
 * the reads from the query cache if the plugin SDK ever exposes it. */
function seenIn(kept: AnswerEnd, listed: InboxItemV2 | null, reads: ItemReads): AnswerEnd {
  if (listed === null) return kept.end === 'refused' && !kept.settled ? { ...kept, next: null } : kept
  return reads.isNew(listed) ? settledOn(kept, listed) : kept
}

const GONE = { title: 'No longer waiting', message: 'This Card no longer waits on that question.' } as const

/** `end` as said now: that a Card is still stopped ends with the wait it was about. */
const saidOf = (end: AnswerEnd): AnswerEnd => (end.stuck && end.settled && keyOf(end.now) !== end.key ? { ...end, ...GONE } : end)

export interface Shown {
  /** The end that still says something about `item`. */
  readonly end: AnswerEnd | null
  /** The current item; null while nothing read since the submission says what it is, or when it is gone. */
  readonly item: InboxItemV2 | null
  /** The kept end's state after this, said or not. */
  readonly seen: AnswerEnd | null
}

/**
 * What to show for the `listed` item (null: not in the list) after the submission that ended as `kept`: what was read
 * since, whichever list is drawn. An unconfirmed end stays until its own check, and a sent one until the Card asks
 * something new.
 */
function shownAfter(kept: AnswerEnd | null, listed: InboxItemV2 | null, reads: ItemReads): Shown {
  if (kept === null) return { end: null, item: listed, seen: null }
  if (kept.end === 'unconfirmed') return { end: kept, item: null, seen: kept }
  const seen = seenIn(kept, listed, reads)
  // An out-of-date copy with nothing to stand in for it is explained again, never drawn.
  if (seen.over && (listed === null || seen.now !== null)) return { end: null, item: seen.now, seen }
  return { end: saidOf(seen), item: seen.end === 'sent' ? null : seen.now, seen }
}

/** `shownAfter` for the item `id`, live. */
export function useShownAfter(ctx: PluginContext, id: string, listed: InboxItemV2 | null): Shown {
  const ends = useAnswerEnds(ctx)
  const kept = ends.get(id)
  const shown = shownAfter(kept, listed, ends.readsOf(id))
  useEffect(() => { ends.drawn(id, listed, kept, shown.seen) })
  return shown
}

/** The item to draw a row or card from: `listed`, or after a submission the one read since, else the one submitted. */
export function useCurrentItem(ctx: PluginContext, listed: InboxItemV2): InboxItemV2 {
  const { item, end } = useShownAfter(ctx, listed.id, listed)
  return item ?? end?.item ?? listed
}

/** The answer or resume of `item` now in flight, whichever surface sent it. */
export const sendingOf = (ctx: PluginContext, item: InboxItemV2): ActionV2 | undefined => {
  const own = new Set(answerActions(item).map(a => a.endpoint))
  return actionExecutorFor(ctx).outstanding().find(a => ANSWER_ACTIONS.has(a.kind) && own.has(a.endpoint))
}

const SENT = 'Your answer was added as a comment. This Card resumed and is queued to run.'
const RESUMED = 'This Card resumed and is queued to run. No new comment was added.'
const LOST = 'The reply was lost. Refresh to check before you do anything else.'

type Ended = Pick<AnswerEnd, 'end' | 'title' | 'message' | 'replaced' | 'stuck'>
type Posted = Exclude<ActionOutcome, { skipped: true }>

function endOf(out: Posted, op: AnswerEnd['op'], label: string): Ended {
  if (out.ok) return { end: 'sent', replaced: false, stuck: false, title: `Answered: ${label}`, message: op === 'answer' ? SENT : RESUMED }
  const { status, code, message } = out.error
  if (status === null || status >= 500) {
    return { end: 'unconfirmed', replaced: false, stuck: false, title: op === 'answer' ? 'Answer not confirmed' : 'Resume not confirmed', message: status === null ? LOST : message }
  }
  if (code === 'answer_saved') return { end: 'refused', replaced: false, stuck: false, title: `Answer saved: ${label}`, message }
  if (code === 'resume_pending') return { end: 'refused', replaced: false, stuck: true, title: 'Answer saved, Card not resumed', message }
  return { end: 'refused', replaced: code === 'stale_snapshot', stuck: op === 'resume', title: op === 'answer' ? 'Your answer was not sent' : 'This Card was not resumed', message }
}

/** What shows how a submission ended. */
export const ANSWER_END = '[data-part="answer-end"]'

/** Whether focus is on a kept end's text, or was lost with the element that held it. */
function focusIsOurs(): boolean {
  const doc = globalThis.document as Partial<Document> | undefined
  const at = doc?.activeElement ?? null
  return at === null || at === doc?.body || at.closest(ANSWER_END) !== null
}

type Client = Pick<QueryClient, 'invalidateQueries'>

/** `GET /v2/inbox`, for every list and check: what it says of each item is kept, in the order the reads started, before
 * the caller sees the reply. */
export function readInbox(ctx: PluginContext, query: InboxQuery): Promise<InboxResponse> {
  const at = ++clock
  const ends = answerEndsFor(ctx)
  const read = Promise.resolve(getInbox(ctx, query))
  read.then(inbox => {
    const items: unknown = (inbox as InboxResponse | undefined)?.items
    if (Array.isArray(items)) ends.read(at, inbox.items, query.scope === 'global')
  }, () => undefined)
  return read
}

/** Read the Inbox and return what that makes of the end of a submission to `id`; the read failing leaves an unsettled one
 * locked, saying why. */
async function checkInbox(ctx: PluginContext, ends: AnswerEnds, id: string): Promise<(held: AnswerEnd) => AnswerEnd> {
  if (answerEndsFor(ctx) !== ends) return held => (held.settled ? held : { ...held, unread: 'Could not refresh: the connection or profile changed.' })
  try {
    const { items } = await readInbox(ctx, { scope: 'global' })
    if (!Array.isArray(items)) throw new Error('the Inbox reply is not readable.')
    const { now } = ends.readsOf(id)
    return held => settledOn(held.end === 'unconfirmed' ? { ...held, ...checkedEnd(held, now) } : held, now)
  } catch (err) {
    const unread = `Could not refresh: ${parseV2Error(err).message}`
    return held => (held.settled ? held : { ...held, unread })
  }
}

/** Change the end of submission `n`, unless another submission replaced it. */
function change(ends: AnswerEnds, { item: { id }, n }: AnswerEnd, to: (held: AnswerEnd) => AnswerEnd): void {
  const held = ends.get(id)
  if (held?.n === n) ends.set(id, to(held))
}

/** Refresh the lists and read the Inbox for `end` itself: a finished invalidation does not prove that a list was read. A
 * sent answer leaves nothing to send, so the lists are enough. */
async function reconcile(ctx: PluginContext, ends: AnswerEnds, client: Client, end: AnswerEnd): Promise<void> {
  const lists = client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
  if (end.end !== 'sent') {
    change(ends, end, await checkInbox(ctx, ends, end.item.id))
  }
  await lists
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
  const reads = ends.readsOf(item.id)
  reads.note(item)
  if (reads.at === 0) reads.take(0, item)
  const last = ends.get(item.id)
  if (last !== null) ends.set(item.id, { ...last, over: true })
  const out = await actionExecutorFor(ctx).run(action, {}, null)
  if ('skipped' in out) return
  const op = action.pins['op'] === 'resume' ? 'resume' : 'answer'
  const end: AnswerEnd = { ...endOf(out, op, label), n: ++submissions, at: ++clock, op, key: String(action.pins['request_key']), item, choice: choiceOf(out, op, label),
    unread: null, settled: false, now: null, next: undefined, over: false, left: false }
  ends.askFocus(end.n)
  ends.set(item.id, end)
  if (end.end !== 'unconfirmed') await reconcile(ctx, ends, client, end)
}

/** What a fresh Inbox read says of an unconfirmed end. */
function checkedEnd(end: AnswerEnd, now: InboxItemV2 | null): Ended {
  if (now === null) return { end: 'refused', replaced: false, stuck: false, ...GONE }
  if (keyOf(now) !== end.key) return { end: 'refused', replaced: true, stuck: false, title: 'The question changed', message: 'The worker\u2019s request changed. Review the current one before you send anything.' }
  if (isAnswered(now)) return { end: 'refused', replaced: false, stuck: true, title: 'Answer saved, Card not resumed', message: 'Your answer is saved. This Card is still blocked.' }
  return { end: 'refused', replaced: false, stuck: false, title: 'Your answer was not sent', message: 'It was not saved. You can choose again.' }
}

/** Read the Inbox again for `end`: until that succeeds, nothing can be sent and it says why. */
export async function checkAnswer(ctx: PluginContext, client: Client, end: AnswerEnd): Promise<void> {
  const ends = answerEndsFor(ctx)
  ends.askFocus(end.n, end)
  await reconcile(ctx, ends, client, end)
}
