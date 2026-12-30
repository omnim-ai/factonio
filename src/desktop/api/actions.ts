// The generic `ActionV2` executor: every server-served action posts `{...pins, ...inputs, confirmed: true}`
// (plus `idempotency_key` only where the descriptor accepts one) to its own endpoint. Single-flight per
// decision, across every surface and remount, until reads started after the write settle it (`settlement.ts`); the
// idempotency key is reused while a retried body is unchanged and rotated on any edit.
import type { PluginContext, QueryClient, QueryKey } from '@hermes/plugin-sdk'
import type { ActionV2, InboxItemV2 } from '../types/api.generated'
import { INCOMPLETE_COUNTERSIGN, actionId, decisionId, offered } from './actionOffer'
import { forgetForm } from './carried'
import { DESIGN_DECISION_ACTIONS, keepDesignOutcome } from './designOutcome'
import { PendingLocks, refusalsFor, useRefusals, useSubscribed } from './locks'
import { host } from './runtime'
import { inLane } from './lanes'
import { PLAN_UNCONFIRMED, planReceipt } from './planReceipt'
import { readLogFor } from './reads'
import type { Supply } from './reads'
import { getOrCreate } from './registry'
import { scopeOf, useScopeOf } from './scope'
import { Settlements, offersAction } from './settlement'
import type { Settled } from './settlement'
import { STATUS_KEY, V2_KEY, isV2Refusal, parseV2Error } from './v2'
import type { V2ClientError } from './v2'

export { actionId } from './actionOffer'

export type InputValues = Readonly<Record<string, string>>

/** Kinds only the dashboard Inspector renders (the owner's Retry-limit decision, a specialist rerun): never on the rail or an inbox row,
 * whatever generic list serves them. Placement is never authorization: the server revalidates every POST. */
export const INSPECTOR_ONLY_ACTIONS: ReadonlySet<string> = new Set(['record_retry_decision', 'rerun_specialist'])
/** Kinds whose own surface settles a definite refusal (the Retry-limit decision closes its Card on a 409 and reads no
 * state): the executor shows nothing and refetches nothing for their 404 / 409. Recorded, they only leave the pending
 * counts and lists; that surface keeps its own locks and receipt. */
export const SELF_SETTLED_ACTIONS: ReadonlySet<string> = new Set(['record_retry_decision'])
/** The confirmation of a review of finished Workstreams (`workDone.ts`): made here, never served in a list. */
export const MARK_WORK_DONE = 'mark_work_done'
/** Kinds whose own surface says what became of them, and refreshes after a stale refusal (`specialistRerun.ts`, `workDone.ts`). */
const SELF_ANNOUNCED_ACTIONS: ReadonlySet<string> = new Set(['rerun_specialist', MARK_WORK_DONE])
const refreshesOnStale = (action: Pick<ActionV2, 'kind'>, error: Pick<V2ClientError, 'status'>): boolean =>
  isStaleState(error) && !SELF_SETTLED_ACTIONS.has(action.kind) && !SELF_ANNOUNCED_ACTIONS.has(action.kind)
/** The owner's answer to a worker's question and its resume: drawn only beside the question (`WorkerAnswer`). */
export const ANSWER_ACTIONS: ReadonlySet<string> = new Set(['answer_worker', 'resume_worker'])
/** The served actions a rail control or an inbox row may render (`INSPECTOR_ONLY_ACTIONS`, `ANSWER_ACTIONS` dropped). */
export const rowActions = (actions: readonly ActionV2[]): ActionV2[] => actions.filter(a => !INSPECTOR_ONLY_ACTIONS.has(a.kind) && !ANSWER_ACTIONS.has(a.kind))

/** The owner decisions shown with their own inbox item, whose served context names the whole target: never repeated beside
 * another need or in the Design step. */
const OWNER_GATES: ReadonlySet<string> = new Set(['plan_decision', 'promise_approval', 'merge_only_limit', 'decide'])
export const isOwnerGate = (action: Pick<ActionV2, 'kind'>): boolean => OWNER_GATES.has(action.kind)

export type ActionOutcome =
  | { readonly ok: true; readonly result: unknown }
  | { readonly ok: false; readonly error: V2ClientError; readonly fields?: Readonly<Record<string, string>> }
  /** Refused at once: its decision already has a request in flight, or is recorded and not offered anew, or the request
   * scope it was shown in is gone. */
  | { readonly ok: false; readonly skipped: true }

/** The text of an input as it is checked and posted: trimmed. */
export const valueOf = (values: InputValues, name: string): string => {
  const v = Object.hasOwn(values, name) ? values[name] : undefined
  return typeof v === 'string' ? v.trim() : ''
}

/** How many characters the server counts in `text` (an emoji is one, not two). */
export const charCount = (text: string): number => [...text].length

/** Inline errors per input name: a `required` input left blank, or a value over its `max_length`. */
export function inputErrors(action: Pick<ActionV2, 'inputs'>, values: InputValues): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const input of action.inputs) {
    const v = valueOf(values, input.name)
    if (input.required && v === '') errors[input.name] = `${input.label} is required.`
    else if (charCount(v) > input.max_length) errors[input.name] = `${input.label} must be at most ${input.max_length} characters.`
  }
  return errors
}

/** `{...pins, ...inputs, confirmed: true}`: only declared inputs, trimmed, blanks omitted; `idempotency_key` iff accepted. */
export function actionBody(action: Pick<ActionV2, 'pins' | 'inputs' | 'accepts_idempotency_key'>, values: InputValues, key: string | null): Record<string, unknown> {
  const body: Record<string, unknown> = { ...action.pins }
  for (const input of action.inputs) {
    const v = valueOf(values, input.name)
    // Served text left as it was is posted exactly: it repeats what was recorded.
    if (v !== '') body[input.name] = values[input.name] === input.initial ? input.initial : v
  }
  body['confirmed'] = true
  if (action.accepts_idempotency_key === true && key !== null) body['idempotency_key'] = key
  return body
}

/** A server-relative route (`/…`): never another origin, a scheme, whitespace or a `..` segment. */
export function isSafeEndpoint(endpoint: unknown): endpoint is string {
  return typeof endpoint === 'string' && /^\/[^/\\\s]/.test(endpoint) && !/[\s\\]|:\/\/|(^|\/)\.\.(\/|$)/.test(endpoint)
}

/** A fresh per-attempt key (ASCII, no whitespace, <= 128 chars). */
export function newIdempotencyKey(): string {
  const uuid = globalThis.crypto?.randomUUID?.()
  return uuid ? `ak_${uuid}` : `ak_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}_${Math.random().toString(36).slice(2)}`
}

const UNAVAILABLE = 'This action is not available right now.'

/** A 404 or 409: the served action no longer matches the store. */
export const isStaleState = (error: Pick<V2ClientError, 'status'>): boolean => error.status === 404 || error.status === 409

/** Refetch every `/v2` query; resolves when the host says so, never rejects. */
export const refreshAll = (client: Pick<QueryClient, 'invalidateQueries'> | null): Promise<unknown> =>
  client?.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined) ?? Promise.resolve()

/** Refetch every `/v2` query after a stale-state refusal; the message also goes to a notice, so it stays
 *  visible when the refetch removes the row that showed it inline. */
export function refreshStale(client: Pick<QueryClient, 'invalidateQueries'> | null, message: string): void {
  host.notify({ kind: 'error', message })
  void refreshAll(client)
}

/** A recorded request no Define Card delivers yet: the server offers its delivery next, under the same pins. */
const isUndelivered = (result: unknown): boolean => typeof result === 'object' && result !== null && (result as { delivery?: unknown }).delivery === 'pending'

/** What a 2xx says happened, never more than the server served: a queued landing is not a landing. */
export function receiptOf(kind: string, result: unknown): string {
  const r = (typeof result === 'object' && result !== null ? result : {}) as { queued?: unknown; merged?: unknown; message?: unknown }
  if (r.queued === true) return 'Queued, not landed yet'
  if (isUndelivered(result)) return 'Recorded, not delivered yet'
  if (kind === 'land_change' && r.merged === true) return 'Landed'
  const said = !DESIGN_DECISION_ACTIONS.has(kind) && typeof r.message === 'string' ? r.message.trim().replace(/\.$/, '') : ''
  return said === '' ? 'Recorded' : said
}

/** The receipt of a plan choice whose answer names its saved decision; null for any other action or answer. */
const planReceiptOf = (action: ActionV2, result: unknown): string | null => (action.kind === 'plan_decision' ? planReceipt(action.pins['choice'], result) : null)

/** Why a post failed. A plan choice without Factonio's own refusal may still have been recorded. */
function failureOf(action: ActionV2, err: unknown): V2ClientError {
  const error = parseV2Error(err)
  return action.kind === 'plan_decision' && !isV2Refusal(err) ? { ...error, message: PLAN_UNCONFIRMED } : error
}

/** An owner gate's served outcome; a request still waiting for its Define Card is a warning that says why. */
function announceGate(action: ActionV2, result: unknown): void {
  const r = (typeof result === 'object' && result !== null ? result : {}) as { message?: unknown }
  const served = typeof r.message === 'string' && r.message !== '' ? r.message : null
  const saved = planReceiptOf(action, result)
  const message = saved === null ? served ?? `${action.label} · done` : [`${saved}.`, ...(isUndelivered(result) && served !== null ? [served] : [])].join(' ')
  host.notify({ kind: isUndelivered(result) ? 'warning' : 'success', message })
}

/** A success's notice: a Design decision keeps (for its request scope) and announces its served outcome
 * (`keepDesignOutcome`), an owner gate announces its own, a specialist rerun is announced by its section, a queued landing says it is queued, any other action that it is done. */
function announce(scope: object, action: ActionV2, result: unknown, receipt: string): void {
  if (SELF_ANNOUNCED_ACTIONS.has(action.kind)) return
  if (DESIGN_DECISION_ACTIONS.has(action.kind)) keepDesignOutcome(scope, action, result)
  else if (isOwnerGate(action)) announceGate(action, result)
  else if (ANSWER_ACTIONS.has(action.kind)) host.notify({ kind: 'success', message: 'This Card resumed with your answer' })
  else host.notify({ kind: receipt.startsWith('Queued') ? 'info' : 'success', message: `${action.label} · ${receipt.startsWith('Queued') ? receipt : 'done'}` })
}

/** Where an action's terms come from: the reads that offer it, and a call as any read starts. */
export interface Review { supply(): Supply; onStart(listener: () => void): () => void }

/** The store kind of each action's last failed post, by `actionId` (its pins included). It outlives the control that
 *  posted: a refresh may move or disable the action while its explanation still has to be read. */
const FAILED_POST = 'action'

/** The actions of one plugin context in one request scope: a request answered after the scope changed still settles here. */
export class ActionExecutor {
  /** One lock per decision: its other choices wait too. */
  private readonly inflight = new PendingLocks()
  /** The in-flight actions by `actionId`, for surfaces that show what is outstanding beside the control. */
  private readonly running = new Map<string, ActionV2>()
  private readonly attempts = new Map<string, { sig: string; key: string }>()
  // Every completed press, including a lost reply, needs a new question read in every mounted copy.
  private readonly presses = new Map<string, { version: number; recorded: string | null; changed: boolean }>()

  questionPress(id: string) { return this.presses.get(id) }
  private readonly log: ReturnType<typeof readLogFor>
  private readonly settlements: Settlements
  private readonly scope: object

  constructor(private readonly ctx: Pick<PluginContext, 'rest'>, private readonly makeKey: () => string = newIdempotencyKey) {
    this.scope = scopeOf(ctx)
    this.log = readLogFor(ctx)
    this.settlements = new Settlements(this.log, () => this.inflight.changed())
  }

  /** Whether `action` was recorded, and may be sent again once its refresh ends. */
  private repeating(action: ActionV2): boolean {
    const s = this.settlements.of(action)
    return s !== null && s.repeats && s.mine
  }

  /** Whether this very action is being sent, or (one that may be sent again) refreshed. */
  busy(action: ActionV2): boolean {
    return this.running.has(actionId(action)) || this.repeating(action)
  }

  /** Whether `action` was sent and its reads are still refreshing (one that may be sent again; any other shows its receipt). */
  refreshing(action: ActionV2): boolean {
    return this.busy(action) && !this.running.has(actionId(action))
  }

  /** Whether another choice of the same decision is being sent. */
  waits(action: ActionV2): boolean {
    return this.inflight.has(decisionId(action)) && !this.running.has(actionId(action))
  }

  /** What became of the recorded decision `action` belongs to; null while it may be sent. */
  settled(action: ActionV2): Settled | null {
    return this.repeating(action) || SELF_SETTLED_ACTIONS.has(action.kind) ? null : this.settlements.of(action)
  }

  /** Whether an inbox item's ask is recorded here and no fresh read offers it still. */
  handled(item: Parameters<Settlements['handled']>[0]): boolean {
    return this.settlements.handled(item)
  }

  /** The items still waiting for the owner, in served order: every pending count and list leaves out a recorded ask. */
  pending<T extends InboxItemV2>(items: readonly T[]): T[] {
    return inLane(items, 'needs_you').filter(i => !this.handled(i))
  }

  /** The needs-you rows to show, in served order: a recorded ask keeps its row only for the receipt its control shows there. */
  listed<T extends InboxItemV2>(items: readonly T[]): T[] {
    return inLane(items, 'needs_you').filter(i => rowActions(i.actions).length > 0 || !this.handled(i))
  }

  /** Whether the ask of the inbox item a served need names (`item_id`) is recorded here and no fresh read asks for it. */
  decided(itemId: string): boolean {
    return this.settlements.decided(itemId)
  }

  /** `Settlements.left` for an inbox item the last answer of `queryKey` names. */
  left(itemId: string, queryKey: QueryKey): ReturnType<Settlements['left']> {
    return this.settlements.left(itemId, this.log.startedAt(queryKey))
  }

  /** How many recorded asks of other chats a chat's served inbox (`queryKey`) still counts outside its own `items`. */
  countedOutside(queryKey: QueryKey, items: readonly InboxItemV2[]): number {
    return this.settlements.countedOutside(this.log.startedAt(queryKey), JSON.stringify(queryKey), items)
  }

  /** How many recorded asks the served `GET /status` count still includes. */
  countedInStatus(): number {
    return this.settlements.countedSince(this.log.startedAt(STATUS_KEY))
  }

  /** Read an unconfirmed decision again; it is never sent again. */
  async recheck(action: ActionV2, client: Pick<QueryClient, 'invalidateQueries'> | null): Promise<void> {
    if (this.settlements.reopen(action)) await this.settlements.follow(action, refreshAll(client))
  }

  /** The review `action` is confirmed on: a hold armed on it holds only while no read that supplies it starts. */
  reviewOf(action: ActionV2): Review {
    const id = actionId(action)
    return { supply: () => this.log.supply(data => offersAction(data, id)), onStart: listener => this.log.onStart(listener) }
  }

  /** The actions now in flight (whichever surface started them). */
  outstanding(): ActionV2[] {
    return [...this.running.values()]
  }

  /** Counts every change, so a consumer that subscribes after rendering detects one it missed. */
  get version(): number { return this.inflight.version }

  /** Called whenever any action of this executor starts, settles or is reconciled, so a remounted control re-renders. */
  subscribe(listener: () => void): () => void {
    return this.inflight.subscribe(listener)
  }

  private keyFor(id: string, sig: string): string {
    const prev = this.attempts.get(id)
    if (prev !== undefined && prev.sig === sig) return prev.key
    const key = this.makeKey()
    this.attempts.set(id, { sig, key })
    return key
  }

  /** Why `action` cannot be sent with `values` at all; null when it can. */
  private refusal(action: ActionV2, values: InputValues): ActionOutcome | null {
    const refuse = (code: string, message: string) => ({ ok: false, error: { status: null, code, message } }) as const
    if (!action.enabled) return refuse('disabled', action.disabled_reason ?? UNAVAILABLE)
    if (!offered(action).enabled) return refuse('disabled', INCOMPLETE_COUNTERSIGN)
    if (!isSafeEndpoint(action.endpoint)) return refuse('invalid_action', UNAVAILABLE)
    // Confirmed for another connection or profile than a request made now would reach.
    if (scopeOf(this.ctx) !== this.scope) return { ok: false, skipped: true }
    refusalsFor(this.scope, FAILED_POST).set(actionId(action), null)
    const fields = inputErrors(action, values)
    const first = Object.values(fields)[0]
    if (first !== undefined) return { ...refuse('invalid_request', first), fields }
    return this.inflight.has(decisionId(action)) || this.busy(action) || this.settled(action) !== null ? { ok: false, skipped: true } : null
  }

  /** Keep a 2xx: its receipt, its notice and the refresh that settles it. */
  private recorded(action: ActionV2, result: unknown, client: Pick<QueryClient, 'invalidateQueries'> | null): void {
    const receipt = planReceiptOf(action, result) ?? receiptOf(action.kind, result)
    this.attempts.delete(actionId(action))
    forgetForm(this.scope, action)
    this.settlements.record(action, receipt, isUndelivered(result))
    announce(this.scope, action, result, receipt)
    void this.settlements.follow(action, refreshAll(client))
  }

  /** Validate, then post once; success notifies and invalidates every `/v2` query. `settling` runs once it was
   * recorded, before any surface hears so. Never throws. */
  async run(action: ActionV2, values: InputValues, client: Pick<QueryClient, 'invalidateQueries'> | null, settling?: () => void): Promise<ActionOutcome> {
    const refused = this.refusal(action, values)
    if (refused !== null) return refused
    const id = actionId(action)
    const decision = decisionId(action)
    this.running.set(id, action)
    this.inflight.claim(decision)
    const key = action.accepts_idempotency_key === true ? this.keyFor(id, JSON.stringify(actionBody(action, values, null))) : null
    const question = action.kind === 'decide' ? action.pins['question'] : null
    const remember = (recorded: string | null, changed: boolean) => {
      if (typeof question === 'string') this.presses.set(question, { version: this.version, recorded, changed })
    }
    try {
      const result = await this.ctx.rest<unknown>(action.endpoint, { method: action.method, body: actionBody(action, values, key) })
      remember(action.label, false)
      settling?.()
      this.recorded(action, result, client)
      return { ok: true, result }
    } catch (err) {
      const error = failureOf(action, err)
      remember(null, error.status === 409)
      if (question === null) refusalsFor(this.scope, FAILED_POST).set(id, error.message)
      else void refreshAll(client)
      if (question === null && refreshesOnStale(action, error)) refreshStale(client, error.message)
      return { ok: false, error }
    } finally {
      this.running.delete(id)
      this.inflight.release(decision)
    }
  }
}

const executors = new WeakMap<object, ActionExecutor>()

/** The one executor of this `register(ctx)` in the current request scope, so single-flight spans every surface showing
 * the action, and never another connection or profile. */
export const actionExecutorFor = (ctx: Pick<PluginContext, 'rest'>): ActionExecutor => getOrCreate(executors, scopeOf(ctx), () => new ActionExecutor(ctx))

/** Why each action's last post failed (by `actionId`), whichever surface sent it, until it is tried again. */
export const useFailedPosts = (ctx: object) => useRefusals(useScopeOf(ctx), FAILED_POST)

/** This context's executor in the current request scope; the caller re-renders whenever that scope changes or any of its
 * actions starts, settles or is reconciled. */
export function useActionExecutor(ctx: Pick<PluginContext, 'rest'>): ActionExecutor {
  useScopeOf(ctx)
  return useSubscribed(actionExecutorFor(ctx))
}
