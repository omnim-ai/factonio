// The owner's one-click answer to a worker's question and the resume a saved answer still owes. Every surface posts the
// served action through the one `ActionExecutor`; how it ended is kept here per inbox item, so the card can say it after
// the refresh that removes, replaces or updates the item. An end the server did not state stays `unconfirmed`, and
// locks the item, until a fresh Inbox read succeeds.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2, InboxItemV2, InboxResponse } from '../types/api.generated'
import { ANSWER_ACTIONS, actionExecutorFor } from './actions'
import type { ActionOutcome } from './actions'
import { Emitter, storeFor, useSubscribed } from './locks'
import { V2_KEY, getInbox, parseV2Error } from './v2'

/** How one submission ended. `settled`: the lists were read again since, so the item shown is current. */
export interface AnswerEnd {
  readonly end: 'sent' | 'refused' | 'unconfirmed'
  readonly op: 'answer' | 'resume'
  /** The question it was for (`request_key`), and what the owner was looking at. */
  readonly key: string
  readonly item: InboxItemV2
  readonly title: string
  readonly message: string
  readonly settled: boolean
}

class AnswerEnds extends Emitter {
  private readonly ends = new Map<string, AnswerEnd>()
  /** The end whose text should take focus once it is on screen. */
  private focus: AnswerEnd | null = null
  get(id: string): AnswerEnd | null { return this.ends.get(id) ?? null }
  /** The item of the newest end still kept. */
  latest(): string | null { return [...this.ends.keys()].at(-1) ?? null }
  set(id: string, end: AnswerEnd | null, focus: boolean): void {
    this.ends.delete(id)
    if (end !== null) this.ends.set(id, end)
    this.focus = focus ? end : null
    this.emit()
  }
  /** Drop every settled end: the owner moved on (an unsettled one still locks its item). */
  forgetSettled(): void {
    for (const [id, end] of this.ends) if (end.settled) this.ends.delete(id)
    this.emit()
  }
  /** Whether `end` still waits for focus; true once. */
  takeFocus(end: AnswerEnd): boolean {
    if (this.focus !== end) return false
    this.focus = null
    return true
  }
}

const registry = new WeakMap<object, Map<string, AnswerEnds>>()
export const answerEndsFor = (ctx: object): AnswerEnds => storeFor(registry, ctx, 'ends', () => new AnswerEnds())
export const useAnswerEnds = (ctx: object): AnswerEnds => useSubscribed(answerEndsFor(ctx))

/** The served answer and resume actions of `item`. */
export const answerActions = (item: InboxItemV2): ActionV2[] => item.actions.filter(a => ANSWER_ACTIONS.has(a.kind))
const keyOf = (item: InboxItemV2 | undefined): string | null => item?.intervention?.request_key ?? null

/** The answer or resume of `item` now in flight, whichever surface sent it. */
export const sendingOf = (ctx: PluginContext, item: InboxItemV2): ActionV2 | undefined => {
  const own = new Set(answerActions(item).map(a => a.endpoint))
  return actionExecutorFor(ctx).outstanding().find(a => ANSWER_ACTIONS.has(a.kind) && own.has(a.endpoint))
}

const SENT = 'Your answer was added as a comment. This Card resumed and is queued to run.'
const RESUMED = 'This Card resumed and is queued to run. No new comment was added.'
const LOST = 'The reply was lost. Refresh to check before you do anything else.'

type Ended = Pick<AnswerEnd, 'end' | 'title' | 'message'>

function endOf(out: Exclude<ActionOutcome, { skipped: true }>, op: AnswerEnd['op'], label: string): Ended {
  if (out.ok) return { end: 'sent', title: `Answered: ${label}`, message: op === 'answer' ? SENT : RESUMED }
  const { status, code, message } = out.error
  if (status === null || status >= 500) {
    return { end: 'unconfirmed', title: op === 'answer' ? 'Answer not confirmed' : 'Resume not confirmed', message: status === null ? LOST : message }
  }
  if (code === 'resume_pending') return { end: 'refused', title: 'Answer saved, Card not resumed', message }
  return { end: 'refused', title: op === 'answer' ? 'Your answer was not sent' : 'This Card was not resumed', message }
}

/** Whether focus is on a kept end's text, or was lost with the element that held it. */
function focusIsOurs(): boolean {
  const doc = globalThis.document as Partial<Document> | undefined
  const at = doc?.activeElement ?? null
  return at === null || at === doc?.body || at.closest('[data-part="answer-end"]') !== null
}

type Client = Pick<QueryClient, 'invalidateQueries'>

async function settle(ctx: PluginContext, client: Client, end: AnswerEnd): Promise<void> {
  await client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
  const ends = answerEndsFor(ctx)
  if (ends.get(end.item.id) === end) ends.set(end.item.id, { ...end, settled: true }, focusIsOurs())
}

/** Post one served answer or resume of `item`; nothing while another one of it is in flight. `label`: its choice. */
export async function submitAnswer(ctx: PluginContext, client: Client, item: InboxItemV2, action: ActionV2, label: string): Promise<void> {
  if (sendingOf(ctx, item) !== undefined) return
  const ends = answerEndsFor(ctx)
  ends.set(item.id, null, false)
  const out = await actionExecutorFor(ctx).run(action, {}, null)
  if ('skipped' in out) return
  const op = action.pins['op'] === 'resume' ? 'resume' : 'answer'
  const end: AnswerEnd = { ...endOf(out, op, label), op, key: String(action.pins['request_key']), item, settled: false }
  ends.set(item.id, end, true)
  if (end.end !== 'unconfirmed') await settle(ctx, client, end)
}

/** What a fresh Inbox read says of an unconfirmed end. */
function checkedEnd(end: AnswerEnd, inbox: InboxResponse): Ended {
  const now = inbox.items.find(i => i.id === end.item.id)
  if (now === undefined) return { end: 'refused', title: 'No longer waiting', message: 'This Card is not waiting for an answer now.' }
  if (keyOf(now) !== end.key) return { end: 'refused', title: 'The question changed', message: 'The worker\u2019s request changed. Review the current one before you send anything.' }
  if (now.intervention?.answer != null) return { end: 'refused', title: 'Answer saved, Card not resumed', message: 'Your answer is saved. This Card is still blocked.' }
  return { end: 'refused', title: 'Your answer was not sent', message: 'It was not saved. You can choose again.' }
}

/** Read the Inbox again for an unconfirmed `end`; it stays locked, saying why, when that read fails. */
export async function checkAnswer(ctx: PluginContext, client: Client, end: AnswerEnd): Promise<void> {
  const ends = answerEndsFor(ctx)
  let next: AnswerEnd
  try {
    next = { ...end, ...checkedEnd(end, await getInbox(ctx, { scope: 'global' })) }
  } catch (err) {
    next = { ...end, message: `Could not refresh: ${parseV2Error(err).message}` }
  }
  if (ends.get(end.item.id) !== end) return
  ends.set(end.item.id, next, true)
  if (next.end !== 'unconfirmed') await settle(ctx, client, next)
}
