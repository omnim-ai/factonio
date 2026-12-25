// What happened to each recorded decision after its 2xx: `refreshing` until reads started after the write answer, then
// `reconciled` once a read that had offered it no longer does, or `unconfirmed` while that is not known. A spent offer
// stays spent in every surface, whatever an older read or a remount shows; only a read started after it was seen gone
// can offer it anew. State is per plugin context, bounded, and never written into served data.
import type { ActionV2, InboxItemV2 } from '../types/api.generated'
import { REPEATABLE_ACTIONS, actionId, decisionId } from './actionOffer'
import type { Identity } from './actionOffer'
import { laneOf } from './lanes'
import type { ReadAnswer, ReadLog } from './reads'

/** How long after a resolved invalidation its reads may take to start. */
export const SETTLE_GRACE_MS = 1000
const KEPT = 64

/** Why a recorded decision is not confirmed: its refresh failed, a fresh read still offers it, or none showed it. */
export type Doubt = 'failed' | 'offered' | 'unseen'
export type Phase = 'refreshing' | 'reconciled' | 'unconfirmed'

interface Entry {
  readonly action: ActionV2
  readonly receipt: string
  readonly recordedAt: number
  /** Only reads started after this moment are evidence. */
  since: number
  phase: Phase
  doubt: Doubt | null
  /** The queries that offered it when it was recorded. */
  readonly carriers: ReadonlySet<string>
  readonly answers: Map<string, 'gone' | Doubt>
  /** Inbox items that asked for it. */
  readonly items: ReadonlySet<string>
  /** When a read first showed it gone. */
  goneAt: number
  /** Other choices of the same decision a fresh read offers since. */
  readonly reopened: Set<string>
}

export interface Settled { readonly mine: boolean; readonly label: string; readonly receipt: string; readonly phase: Phase; readonly doubt: Doubt | null }

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null
const isAction = (v: Record<string, unknown>): boolean =>
  typeof v['kind'] === 'string' && typeof v['endpoint'] === 'string' && typeof v['method'] === 'string' && isObj(v['pins'])

/** Every enabled served action anywhere in `data`. */
function offersIn(data: unknown): Identity[] {
  const out: Identity[] = []
  const stack: unknown[] = [data]
  while (stack.length > 0) {
    const v = stack.pop()
    if (!isObj(v)) continue
    if (isAction(v)) {
      if (v['enabled'] === true) out.push(v as unknown as Identity)
    } else {
      stack.push(...Object.values(v))
    }
  }
  return out
}

type AskItem = Pick<InboxItemV2, 'id' | 'needs_you' | 'lane' | 'actions'>
const isAskItem = (v: unknown): v is AskItem => isObj(v) && typeof v['id'] === 'string' && Array.isArray(v['actions'])
const needsYou = (item: AskItem): boolean => laneOf(item) === 'needs_you'
const asksIn = (data: unknown): AskItem[] => (isObj(data) && Array.isArray(data['items']) ? data['items'].filter(isAskItem).filter(needsYou) : [])

export class Settlements {
  private readonly entries = new Map<string, Entry>()
  /** Entries whose invalidation resolved: they conclude with their last pending read. */
  private readonly waited = new WeakSet<Entry>()

  constructor(private readonly log: ReadLog, private readonly changed: () => void) {
    log.listen(answer => this.onRead(answer))
  }

  /** Record a 2xx; the caller announces the change. */
  record(action: ActionV2, receipt: string): void {
    const id = actionId(action)
    const decision = decisionId(action)
    const reads = this.log.latest()
    const asks = reads.flatMap(([, data]) => asksIn(data)).filter(i => i.actions.some(a => actionId(a) === id))
    const at = this.log.mark()
    this.entries.delete(decision)
    this.entries.set(decision, {
      action, receipt, recordedAt: at, since: at, phase: 'refreshing', doubt: null, answers: new Map(), goneAt: 0, reopened: new Set(),
      carriers: new Set(reads.filter(([, data]) => offersIn(data).some(a => actionId(a) === id)).map(([key]) => key)),
      items: new Set(asks.map(i => i.id)),
    })
    const oldest = this.entries.size > KEPT ? this.entries.keys().next().value : undefined
    if (oldest !== undefined) this.entries.delete(oldest)
  }

  /** The recorded decision `action` belongs to, unless it is offered anew. */
  of(action: ActionV2): Settled | null {
    const e = this.entries.get(decisionId(action))
    const id = actionId(action)
    if (e === undefined || e.reopened.has(id)) return null
    return { mine: actionId(e.action) === id, label: e.action.label, receipt: e.receipt, phase: e.phase, doubt: e.doubt }
  }

  /** Whether an item's ask is recorded and no fresh read still offers it. */
  handled(item: Pick<InboxItemV2, 'actions'>): boolean {
    return item.actions.some(a => a.enabled && !REPEATABLE_ACTIONS.has(a.kind) && this.isSpent(this.of(a)))
  }

  private isSpent(s: Pick<Settled, 'doubt'> | null): boolean { return s !== null && s.doubt !== 'offered' }

  /** How many asks recorded since `statusStarted` a count served then still includes. */
  countedSince(statusStarted: number): number {
    const spent = [...this.entries.values()].filter(e => e.recordedAt > statusStarted && !REPEATABLE_ACTIONS.has(e.action.kind) && this.isSpent(e))
    return new Set(spent.flatMap(e => [...e.items])).size
  }

  /** Follow the refresh of `action`'s decision; `refresh` resolves once its reads were asked for. */
  async follow(action: ActionV2, refresh: Promise<unknown>): Promise<void> {
    const e = this.entries.get(decisionId(action))
    if (e === undefined) return
    const since = e.since
    await refresh.catch(() => undefined)
    if (e.phase === 'refreshing' && !REPEATABLE_ACTIONS.has(action.kind) && this.log.lastStart <= since) await new Promise(resolve => { setTimeout(resolve, SETTLE_GRACE_MS) })
    if (e.since === since) this.conclude(e, true)
  }

  /** Read again: earlier answers no longer count. False unless the decision is unconfirmed. */
  reopen(action: ActionV2): boolean {
    const e = this.entries.get(decisionId(action))
    if (e === undefined || e.phase !== 'unconfirmed') return false
    e.since = this.log.mark()
    e.phase = 'refreshing'
    e.doubt = null
    e.answers.clear()
    this.waited.delete(e)
    this.changed()
    return true
  }

  private conclude(e: Entry, resolved: boolean): void {
    if (resolved) this.waited.add(e)
    if (e.phase !== 'refreshing' || !this.waited.has(e) || this.log.pendingSince(e.since)) return
    if (REPEATABLE_ACTIONS.has(e.action.kind)) this.entries.delete(decisionId(e.action))
    else this.doubt(e, [...e.answers.values()].includes('failed') ? 'failed' : 'unseen')
    this.changed()
  }

  private doubt(e: Entry, doubt: Doubt): void {
    e.phase = 'unconfirmed'
    e.doubt = doubt
  }

  private onRead(answer: ReadAnswer): void {
    const offers = this.entries.size > 0 && answer.ok ? offersIn(answer.data) : []
    let moved = false
    for (const [decision, e] of [...this.entries]) {
      if (answer.started <= e.since) continue
      if (!REPEATABLE_ACTIONS.has(e.action.kind)) moved = this.weigh(decision, e, answer, offers) || moved
      this.conclude(e, false)
    }
    if (moved) this.changed()
  }

  /** One read started after the write: what it says of the decision. True when that changed anything. */
  private weigh(decision: string, e: Entry, answer: ReadAnswer, offers: readonly Identity[]): boolean {
    const id = actionId(e.action)
    const mine = offers.filter(a => decisionId(a) === decision).map(actionId)
    if (!answer.ok) {
      if (e.carriers.has(answer.key)) e.answers.set(answer.key, 'failed')
      return false
    }
    if (mine.includes(id)) return this.stillOffered(decision, e, answer)
    if (e.phase !== 'reconciled' && !e.carriers.has(answer.key) && !e.answers.has(answer.key)) return false
    e.answers.set(answer.key, 'gone')
    if ([...e.answers.values()].includes('offered')) return false
    for (const other of mine) e.reopened.add(other)
    if (e.phase === 'reconciled') return mine.length > 0
    e.phase = 'reconciled'
    e.doubt = null
    e.goneAt = this.log.mark()
    return true
  }

  private stillOffered(decision: string, e: Entry, answer: ReadAnswer): boolean {
    if (e.phase === 'reconciled' && answer.started > e.goneAt) {
      this.entries.delete(decision)  // seen gone, then served again: a new offer
      return true
    }
    e.answers.set(answer.key, 'offered')
    this.doubt(e, 'offered')
    return true
  }
}
