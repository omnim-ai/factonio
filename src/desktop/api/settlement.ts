// What happened to each recorded decision after its 2xx: `refreshing` until reads started after the write answer, then
// `reconciled` once a read that had offered it no longer does, or `unconfirmed` while that is not known. A spent offer
// stays spent in every surface, whatever an older read or a remount shows; only a read started after it was seen gone
// can offer it anew. What such a read offers (the same decision again, or its other choices) opens only once the whole
// refresh ended well: its invalidation resolved, no read started since the write is still pending, and no query that had
// offered it failed last. A later refresh is held to the same. State is per plugin context and request scope, bounded,
// and never written into served data.
import type { ActionV2, InboxItemV2 } from '../types/api.generated'
import { REPEATABLE_ACTIONS, actionId, decisionId } from './actionOffer'
import type { Identity } from './actionOffer'
import { laneOf } from './lanes'
import type { ReadAnswer, ReadLog } from './reads'
import { boundedSet } from './registry'

/** How long after a resolved invalidation its reads may take to start. */
export const SETTLE_GRACE_MS = 1000
const KEPT = 64

/** Why a recorded decision is not confirmed: its refresh failed, a fresh read still offers it, or none showed it. */
export type Doubt = 'failed' | 'offered' | 'unseen'
export type Phase = 'refreshing' | 'reconciled' | 'unconfirmed'

interface Entry {
  readonly action: ActionV2
  readonly receipt: string
  /** The Inbox group that presented this offer, even when the item disappears. */
  readonly topic: string | undefined
  /** A repeatable kind: it may be sent again once its refresh ends. */
  readonly repeats: boolean
  readonly recordedAt: number
  /** Only reads started after this moment are evidence. */
  since: number
  /** Its refresh: `asked`, then `answered` (its invalidation resolved), then `ended` (no read since is pending). */
  refresh: 'asked' | 'answered' | 'ended'
  phase: Phase
  doubt: Doubt | null
  /** The queries that offered it when it was recorded. */
  readonly carriers: ReadonlySet<string>
  readonly answers: Map<string, 'gone' | Doubt>
  /** Inbox items that asked for it. */
  readonly items: ReadonlySet<string>
  /** The chats (`chatOf`) whose own ask it was. */
  readonly chats: ReadonlySet<string>
  /** When a read first showed it gone; 0 while none did, or an older read still offers it. */
  goneAt: number
  /** What each query's newest read since then offers on this decision, by `offerId`. */
  readonly staged: Map<string, readonly string[]>
  /** The other choices open again: the staged ones, once the refresh that brought them ended. */
  reopened: ReadonlySet<string>
}

export interface Settled { readonly mine: boolean; readonly repeats: boolean; readonly label: string; readonly receipt: string; readonly phase: Phase; readonly doubt: Doubt | null }

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null
const isAction = (v: Record<string, unknown>): boolean =>
  typeof v['kind'] === 'string' && typeof v['endpoint'] === 'string' && typeof v['method'] === 'string' && isObj(v['pins'])

/** Every object served anywhere in `data`, an action as a whole. */
function* objectsIn(data: unknown): Generator<Record<string, unknown>> {
  const stack: unknown[] = [data]
  while (stack.length > 0) {
    const v = stack.pop()
    if (!isObj(v)) continue
    yield v
    if (!isAction(v)) stack.push(...Object.values(v))
  }
}

/** Every enabled served action anywhere in `data`. */
const offersIn = (data: unknown): Identity[] => [...objectsIn(data)].filter(v => isAction(v) && v['enabled'] === true) as unknown as Identity[]

/** Whether `data` offers the action `id`. */
export const offersAction = (data: unknown, id: string): boolean => offersIn(data).some(a => actionId(a) === id)

const offerId = actionId

type AskItem = Pick<InboxItemV2, 'id' | 'needs_you' | 'lane' | 'actions' | 'in_session'>
const isAskItem = (v: unknown): v is AskItem => isObj(v) && typeof v['id'] === 'string' && Array.isArray(v['actions'])
const needsYou = (item: AskItem): boolean => laneOf(item) === 'needs_you'
const asksIn = (data: unknown): AskItem[] => (isObj(data) && Array.isArray(data['items']) ? data['items'].filter(isAskItem).filter(needsYou) : [])

/** Whether `data` asks for inbox item `id`: it lists the item as needing you, or serves a need (`UnitNeedRefV2`) naming it. */
const asksFor = (data: unknown, id: string): boolean => asksIn(data).some(i => i.id === id) || [...objectsIn(data)].some(v => v['item_id'] === id)

const stagedOn = (e: Entry): ReadonlySet<string> => new Set([...e.staged.values()].flat())

/** The chat an inbox query was asked for: the last part of its key (`inbox/session/<chat>`, `inbox/global/focus/<chat>`). */
const chatOf = (key: string): string => String((JSON.parse(key) as unknown[]).at(-1))

export class Settlements {
  private readonly entries = new Map<string, Entry>()

  constructor(private readonly log: ReadLog, private readonly changed: () => void) {
    log.listen(answer => this.onRead(answer))
  }

  // A Card can ask again on the same row. Only the first fresh read can link the
  // just-submitted question to its successor. Never carry that notice to a third.
  private readonly submissions = new Map<string, { id: string; at: number; checking: boolean; earlier?: string }>()

  submittedQuestion(item: string) { return this.submissions.get(item)?.id }
  earlierQuestion(id: string) { return [...this.submissions.values()].find(s => s.id === id)?.earlier }

  submitted(question: string) {
    const at = this.log.mark()
    for (const [, data] of this.log.latest()) {
      for (const row of asksIn(data)) {
        if (row.actions.some(a => a.kind === 'decide' && a.pins['question'] === question)) {
          boundedSet(this.submissions, row.id, { id: question, at, checking: true }, KEPT)
        }
      }
    }
  }

  private checkList(answer: ReadAnswer) {
    const list = this.log.inboxes.find(i => i.started === answer.started)
    if (!list) return false
    const rows = new Map(asksIn(list.data).map(row => [row.id, row.actions.find(a => a.kind === 'decide')?.pins['question']]))
    for (const [key, link] of this.submissions) {
      if (list.started <= link.at || (list.scope === 'session' && !rows.has(key))) continue
      const id = rows.get(key)
      if (typeof id === 'string' && id !== link.id) {
        this.submissions.set(key, { id, at: list.started, checking: false, ...(link.checking ? { earlier: link.id } : {}) })
      } else {
        link.at = list.started
        link.checking = false
      }
    }
    return true
  }

  /** Record a 2xx; the caller announces the change. */
  record(action: ActionV2, receipt: string, topic: string | undefined): void {
    const id = actionId(action)
    const decision = decisionId(action)
    const reads = this.log.latest()
    const asks = reads.flatMap(([key, data]) => asksIn(data).map(item => ({ key, item }))).filter(({ item }) => item.actions.some(a => actionId(a) === id))
    const at = this.log.mark()
    boundedSet(this.entries, decision, {
      action, receipt, topic, repeats: REPEATABLE_ACTIONS.has(action.kind), recordedAt: at, since: at, refresh: 'asked', phase: 'refreshing', doubt: null, answers: new Map(), goneAt: 0, staged: new Map(), reopened: new Set<string>(),
      carriers: new Set(reads.filter(([, data]) => offersAction(data, id)).map(([key]) => key)),
      items: new Set(asks.map(({ item }) => item.id)),
      chats: new Set(asks.filter(({ item }) => item.in_session === true).map(({ key }) => chatOf(key))),
    }, KEPT)
  }

  /** The recorded decision `action` belongs to, unless it is offered anew. */
  of(action: ActionV2): Settled | null {
    const e = this.entries.get(decisionId(action))
    if (e === undefined || e.reopened.has(offerId(action))) return null
    return { mine: actionId(e.action) === actionId(action), repeats: e.repeats, label: e.action.label, receipt: e.receipt, phase: e.phase, doubt: e.doubt }
  }

  /** The latest receipt in this group survives the refresh that removes its controls. */
  questionReceipt(stream: string, topic: string): string | undefined {
    return [...this.entries.values()].findLast(e => e.topic === topic && e.action.kind === 'decide' && e.action.pins['stream'] === stream)?.receipt
  }

  /** A recorded answer locks the offer, but need not remove a pending matter from any count. */
  private takesOne(e: Entry): boolean { return !e.repeats && e.action.still_waits !== true }

  handled(item: Pick<InboxItemV2, 'actions'>): boolean {
    return item.actions.some(a => {
      const e = this.entries.get(decisionId(a))
      return a.enabled && e !== undefined && !this.isStaged(e, a) && !e.reopened.has(offerId(a)) && this.isSpent(e)
    })
  }

  /** Whether inbox item `id`'s ask is recorded and nothing read since asks for it: a need naming it is an older read's. */
  decided(id: string): boolean {
    return [...this.entries.values()].some(e => e.items.has(id) && this.isSpent(e)
      && !this.log.since(e.recordedAt).some(data => asksFor(data, id)))
  }

  /** What became of inbox item `id`'s ask, recorded here and gone from the Inbox, that a read started at `started` still
   * names: `spent`, or `unsure` while another fresh read offers it. Null for one not recorded, or that the read, started
   * after it was seen gone, asks anew. */
  left(id: string, started: number): 'spent' | 'unsure' | null {
    const own = [...this.entries.values()].filter(e => e.items.has(id) && this.takesOne(e) && (e.goneAt === 0 || started < e.goneAt))
    if (own.length === 0) return null
    return own.some(e => e.doubt === 'offered') ? 'unsure' : 'spent'
  }

  private isStaged(e: Entry, action: ActionV2): boolean {
    return e.goneAt > 0 && stagedOn(e).has(offerId(action))
  }

  private isSpent(e: Entry): boolean { return this.takesOne(e) && e.doubt !== 'offered' }

  /** The asks recorded since `started`, which a count served then still includes. */
  private askedSince(started: number): Entry[] {
    return [...this.entries.values()].filter(e => e.recordedAt > started && this.isSpent(e))
  }

  /** How many asks recorded since `statusStarted` a count served then still includes. */
  countedSince(statusStarted: number): number {
    return new Set(this.askedSince(statusStarted).flatMap(e => [...e.items])).size
  }

  /** `countedSince` for a chat's count of the other chats' asks: those neither in its own `items` nor marked as its own. */
  countedOutside(started: number, key: string, items: readonly Pick<InboxItemV2, 'id'>[]): number {
    const own = new Set(items.map(i => i.id))
    const others = this.askedSince(started).filter(e => !e.chats.has(chatOf(key)))
    return new Set(others.flatMap(e => [...e.items]).filter(id => !own.has(id))).size
  }

  /** Follow the refresh of `action`'s decision; `refresh` resolves once its reads were asked for. */
  async follow(action: ActionV2, refresh: Promise<unknown>): Promise<void> {
    const e = this.entries.get(decisionId(action))
    if (e === undefined) return
    const since = e.since
    await refresh.catch(() => undefined)
    if (e.phase === 'refreshing' && !e.repeats && this.log.lastStart <= since) await new Promise(resolve => { setTimeout(resolve, SETTLE_GRACE_MS) })
    if (e.since !== since || e.refresh !== 'asked') return
    e.refresh = 'answered'
    this.conclude(e)
  }

  /** Read again: earlier answers no longer count. False unless the decision is unconfirmed. */
  reopen(action: ActionV2): boolean {
    const e = this.entries.get(decisionId(action))
    if (e === undefined || e.phase !== 'unconfirmed') return false
    e.since = this.log.mark()
    e.phase = 'refreshing'
    e.doubt = null
    e.answers.clear()
    e.staged.clear()
    e.refresh = 'asked'
    this.changed()
    return true
  }

  /** End the refresh once nothing asked for since the write is pending: what it found opens, or is in doubt. */
  private conclude(e: Entry): void {
    if (e.refresh !== 'answered' || this.log.pendingSince(e.since)) return
    e.refresh = 'ended'
    const failed = [...e.answers.values()].includes('failed')
    if (e.repeats) this.entries.delete(decisionId(e.action))
    else if (e.phase === 'reconciled' && !failed) this.open(e)
    else if (e.phase !== 'unconfirmed') this.doubt(e, failed ? 'failed' : 'unseen')
    this.changed()
  }

  /** Open what the fresh reads offer: the decision itself served again starts clean, else its other choices do. */
  private open(e: Entry): void {
    const offers = stagedOn(e)
    if (offers.has(actionId(e.action))) this.entries.delete(decisionId(e.action))
    else e.reopened = offers
  }

  private doubt(e: Entry, doubt: Doubt): void {
    e.phase = 'unconfirmed'
    e.doubt = doubt
    e.reopened = new Set()
  }

  private onRead(answer: ReadAnswer): void {
    const offers = this.entries.size > 0 && answer.ok ? offersIn(answer.data) : []
    // Other mounted Inbox lists may still be showing an older question on the same row.
    let moved = this.checkList(answer)
    for (const [decision, e] of [...this.entries]) {
      if (answer.started <= e.since) continue
      if (!e.repeats && !this.log.superseded(answer)) {
        moved = this.weigh(e, answer, offers.filter(a => decisionId(a) === decision)) || moved
      }
      this.conclude(e)
    }
    if (moved) this.changed()
  }

  /** One read started after the write, and what it offers on the decision. True when that may have changed anything. */
  private weigh(e: Entry, answer: ReadAnswer, offers: readonly Identity[]): boolean {
    if (!answer.ok) return this.sawFailure(e, answer.key)
    if (this.isStillOffered(e, answer, offers)) {
      e.staged.delete(answer.key)
      e.answers.set(answer.key, 'offered')
      e.goneAt = 0
      this.doubt(e, 'offered')
      return true
    }
    if (offers.length > 0) e.staged.set(answer.key, offers.map(offerId))
    else e.staged.delete(answer.key)
    this.sawGone(e, answer.key)
    if (e.phase === 'reconciled') this.restage(e)
    return true
  }

  private isStillOffered(e: Entry, answer: ReadAnswer, offers: readonly Identity[]): boolean {
    return offers.some(a => actionId(a) === actionId(e.action)) && (e.goneAt === 0 || answer.started < e.goneAt)
  }

  /** A query that had offered it could not be read. That qualifies a refresh under way; one that ended well stays confirmed. */
  private sawFailure(e: Entry, key: string): boolean {
    if (!e.carriers.has(key)) return false
    e.answers.set(key, 'failed')
    if (e.phase !== 'reconciled' || e.refresh === 'ended') return false
    this.doubt(e, 'failed')
    return true
  }

  /** `key` no longer offers it: reconciled, unless it never did (and serves no delivery of it), or another query's newest
   * read still does or failed. */
  private sawGone(e: Entry, key: string): void {
    if (!e.carriers.has(key) && !e.answers.has(key)) return
    e.answers.set(key, 'gone')
    const answers = [...e.answers.values()]
    if (answers.includes('offered')) return
    if (e.goneAt === 0) e.goneAt = this.log.mark()
    if (e.phase === 'reconciled' || answers.includes('failed')) return
    e.phase = 'reconciled'
    e.doubt = null
    if (e.refresh === 'ended') e.refresh = 'answered'  // seen only by a later refresh: it opens with that one
  }

  /** Close at once what is no longer offered; anything offered anew after the refresh ended waits for the later one's end. */
  private restage(e: Entry): void {
    const offers = stagedOn(e)
    if (e.refresh === 'ended' && [...offers].some(id => !e.reopened.has(id))) e.refresh = 'answered'
    e.reopened = new Set([...e.reopened].filter(id => offers.has(id)))
  }
}
