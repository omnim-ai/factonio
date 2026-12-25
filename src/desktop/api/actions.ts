// The generic `ActionV2` executor: every server-served action posts `{...pins, ...inputs, confirmed: true}`
// (plus `idempotency_key` only where the descriptor accepts one) to its own endpoint. Single-flight per
// action; the idempotency key is reused while a retried body is unchanged and rotated on any edit.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ActionV2 } from '../types/api.generated'
import { DESIGN_DECISION_ACTIONS, keepDesignOutcome } from './designOutcome'
import { PendingLocks, refusalsFor, useRefusals } from './locks'
import { host, useEffect, useState } from './runtime'
import { V2_KEY, parseV2Error } from './v2'
import type { V2ClientError } from './v2'

export type InputValues = Readonly<Record<string, string>>

/** Kinds only the dashboard Inspector renders (the owner's Retry-limit decision): never on the rail or an inbox row,
 * whatever generic list serves them. Placement is never authorization: the server revalidates every POST. */
export const INSPECTOR_ONLY_ACTIONS: ReadonlySet<string> = new Set(['record_retry_decision'])
/** Kinds whose own surface settles a definite refusal (the Retry-limit decision closes its Card on a 409 and reads no
 * state): the executor shows nothing and refetches nothing for their 404 / 409. */
export const SELF_SETTLED_ACTIONS: ReadonlySet<string> = new Set(['record_retry_decision'])
const refreshesOnStale = (action: Pick<ActionV2, 'kind'>, error: Pick<V2ClientError, 'status'>): boolean =>
  isStaleState(error) && !SELF_SETTLED_ACTIONS.has(action.kind)
/** The owner's answer to a worker's question and its resume: drawn only beside the question (`WorkerAnswer`). */
export const ANSWER_ACTIONS: ReadonlySet<string> = new Set(['answer_worker', 'resume_worker'])
/** The served actions a rail control or an inbox row may render (`INSPECTOR_ONLY_ACTIONS`, `ANSWER_ACTIONS` dropped). */
export const rowActions = (actions: readonly ActionV2[]): ActionV2[] => actions.filter(a => !INSPECTOR_ONLY_ACTIONS.has(a.kind) && !ANSWER_ACTIONS.has(a.kind))

/** The owner decisions shown with their own inbox item, whose served context names the whole target: never repeated beside
 * another need or in the Design step. */
const OWNER_GATES: ReadonlySet<string> = new Set(['plan_decision', 'promise_approval', 'merge_only_limit'])
export const isOwnerGate = (action: Pick<ActionV2, 'kind'>): boolean => OWNER_GATES.has(action.kind)

export type ActionOutcome =
  | { readonly ok: true; readonly result: unknown }
  | { readonly ok: false; readonly error: V2ClientError; readonly fields?: Readonly<Record<string, string>> }
  /** Refused at once: the same action already has a request in flight. */
  | { readonly ok: false; readonly skipped: true }

const valueOf = (values: InputValues, name: string): string => {
  const v = Object.hasOwn(values, name) ? values[name] : undefined
  return typeof v === 'string' ? v.trim() : ''
}

/** Inline errors per input name: a `required` input left blank, or a value over its `max_length`. */
export function inputErrors(action: Pick<ActionV2, 'inputs'>, values: InputValues): Record<string, string> {
  const errors: Record<string, string> = {}
  for (const input of action.inputs) {
    const v = valueOf(values, input.name)
    if (input.required && v === '') errors[input.name] = `${input.label} is required.`
    else if (v.length > input.max_length) errors[input.name] = `${input.label} must be at most ${input.max_length} characters.`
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

/** One action's identity: the same served descriptor from two surfaces is one in-flight action. */
export const actionId = (action: Pick<ActionV2, 'kind' | 'method' | 'endpoint' | 'pins'>): string =>
  `${action.method} ${action.endpoint} ${action.kind} ${JSON.stringify(action.pins)}`

/** A fresh per-attempt key (ASCII, no whitespace, <= 128 chars). */
export function newIdempotencyKey(): string {
  const uuid = globalThis.crypto?.randomUUID?.()
  return uuid ? `ak_${uuid}` : `ak_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}_${Math.random().toString(36).slice(2)}`
}

const UNAVAILABLE = 'This action is not available right now.'

/** A 404 or 409: the served action no longer matches the store. */
export const isStaleState = (error: Pick<V2ClientError, 'status'>): boolean => error.status === 404 || error.status === 409

/** Refetch every `/v2` query after a stale-state refusal; the message also goes to a notice, so it stays
 *  visible when the refetch removes the row that showed it inline. */
export function refreshStale(client: Pick<QueryClient, 'invalidateQueries'> | null, message: string): void {
  host.notify({ kind: 'error', message })
  client?.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
}

/** An owner gate's served outcome; a request still waiting for its Define Card is a warning. */
function announceGate(action: ActionV2, result: unknown): void {
  const r = (typeof result === 'object' && result !== null ? result : {}) as { message?: unknown; delivery?: unknown }
  const message = typeof r.message === 'string' && r.message !== '' ? r.message : `${action.label} · done`
  host.notify({ kind: r.delivery === 'pending' ? 'warning' : 'success', message })
}

/** A success's notice: a Design decision keeps and announces its served outcome (`keepDesignOutcome`), an owner gate
 * announces its own, any other action a generic one. */
function announce(ctx: object, action: ActionV2, result: unknown): void {
  if (DESIGN_DECISION_ACTIONS.has(action.kind)) keepDesignOutcome(ctx, action, result)
  else if (isOwnerGate(action)) announceGate(action, result)
  else host.notify({ kind: 'success', message: ANSWER_ACTIONS.has(action.kind) ? 'This Card resumed with your answer' : `${action.label} · done` })
}

/** The store kind of each action's last failed post, by `actionId` (its pins included). It outlives the control that
 *  posted: a refresh may move or disable the action while its explanation still has to be read. */
const FAILED_POST = 'action'

export class ActionExecutor {
  private readonly inflight = new PendingLocks()
  /** The in-flight actions by `actionId`, for surfaces that show what is outstanding beside the control. */
  private readonly running = new Map<string, ActionV2>()
  private readonly attempts = new Map<string, { sig: string; key: string }>()

  constructor(private readonly ctx: Pick<PluginContext, 'rest'>, private readonly makeKey: () => string = newIdempotencyKey) {}

  busy(action: ActionV2): boolean {
    return this.inflight.has(actionId(action))
  }

  /** The actions now in flight (whichever surface started them). */
  outstanding(): ActionV2[] {
    return [...this.running.values()]
  }

  /** Called whenever any action of this executor starts or settles, so a remounted control re-renders. */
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

  /** Validate, then post once; success notifies and invalidates every `/v2` query. Never throws. */
  async run(action: ActionV2, values: InputValues, client: Pick<QueryClient, 'invalidateQueries'> | null): Promise<ActionOutcome> {
    if (!action.enabled) return { ok: false, error: { status: null, code: 'disabled', message: action.disabled_reason ?? UNAVAILABLE } }
    if (!isSafeEndpoint(action.endpoint)) return { ok: false, error: { status: null, code: 'invalid_action', message: UNAVAILABLE } }
    const id = actionId(action)
    const failures = refusalsFor(this.ctx, FAILED_POST)
    failures.set(id, null)
    const fields = inputErrors(action, values)
    const first = Object.values(fields)[0]
    if (first !== undefined) return { ok: false, error: { status: null, code: 'invalid_request', message: first }, fields }
    if (this.inflight.has(id)) return { ok: false, skipped: true }
    this.running.set(id, action)
    this.inflight.claim(id)
    const base = actionBody(action, values, null)
    const key = action.accepts_idempotency_key === true ? this.keyFor(id, JSON.stringify(base)) : null
    try {
      const result = await this.ctx.rest<unknown>(action.endpoint, { method: action.method, body: actionBody(action, values, key) })
      this.attempts.delete(id)
      announce(this.ctx, action, result)
      client?.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
      return { ok: true, result }
    } catch (err) {
      const error = parseV2Error(err)
      failures.set(id, error.message)
      if (refreshesOnStale(action, error)) refreshStale(client, error.message)
      return { ok: false, error }
    } finally {
      this.running.delete(id)
      this.inflight.release(id)
    }
  }
}

const executors = new WeakMap<object, ActionExecutor>()

/** The one executor of this `register(ctx)`, so single-flight spans every surface showing the action. */
export function actionExecutorFor(ctx: Pick<PluginContext, 'rest'>): ActionExecutor {
  let ex = executors.get(ctx)
  if (ex === undefined) {
    ex = new ActionExecutor(ctx)
    executors.set(ctx, ex)
  }
  return ex
}

/** Why each action's last post failed (by `actionId`), whichever surface sent it, until it is tried again. */
export const useFailedPosts = (ctx: object) => useRefusals(ctx, FAILED_POST)

/** This context's executor; the caller re-renders whenever any of its actions starts or settles. */
export function useActionExecutor(ctx: Pick<PluginContext, 'rest'>): ActionExecutor {
  const executor = actionExecutorFor(ctx)
  const [, setVersion] = useState(0)
  useEffect(() => executor.subscribe(() => setVersion(v => v + 1)), [executor])
  return executor
}
