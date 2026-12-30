// What a served `ActionV2` is: its identity across surfaces, the decision its choices share, and whether an owner
// countersign carries everything its review needs. Presentation safeguards only: the server revalidates every POST.
import type { ActionV2 } from '../types/api.generated'

type Pins = ActionV2['pins']
export type Identity = Pick<ActionV2, 'kind' | 'method' | 'endpoint' | 'pins'>

const sameSet = (v: unknown): unknown => (Array.isArray(v) ? v.map(String).sort() : v)
/** Pins in one spelling: key order, and the order of a list of ids, name no other target. */
const pinned = (pins: Pins): string => JSON.stringify(Object.keys(pins).sort().map(k => [k, sameSet(pins[k])]))

/** One action's identity: the same served descriptor from two surfaces is one action. */
export const actionId = (action: Identity): string => `${action.method} ${action.endpoint} ${action.kind} ${pinned(action.pins)}`

const DESIGN: ReadonlySet<string> = new Set(['approve_design', 'request_design_revision'])
const HARNESS: ReadonlySet<string> = new Set(['approve_harness', 'revoke_harness'])
/** Kinds whose choices on one plan or question differ only in their `choice` and the digest of its terms. */
const CHOICES: ReadonlySet<string> = new Set(['plan_decision', 'merge_only_limit'])

/** The decision an action answers: the choices offered on one served ask share it, any other action is its own. */
export function decisionId(action: Identity): string {
  if (action.kind === 'decide') return `decide ${pinned({ ...action.pins, option: null })}`
  if (DESIGN.has(action.kind)) return `design ${pinned({ ...action.pins, decision: null })}`
  if (CHOICES.has(action.kind)) return `${action.kind} ${pinned({ ...action.pins, choice: null, terms_digest: null })}`
  return HARNESS.has(action.kind) ? `harness ${action.endpoint}` : actionId(action)
}

/** Kinds that decide nothing (a read again, one more note on a decision): usable once more as soon as their refresh ends. */
export const REPEATABLE_ACTIONS: ReadonlySet<string> = new Set(['refresh_gate', 'recheck_panel', 'recheck_blocker', 'add_evidence'])

/** Whether a recorded action leaves its item waiting for the owner: a promise approval answers no question, a held plan still waits. */
export const keepsAsking = (action: Identity): boolean =>
  action.kind === 'promise_approval' || (action.kind === 'plan_decision' && action.pins['choice'] === 'hold')

/** Whether `action` delivers a plan request already recorded: it is served with that request's feedback filled in, under the
 * very pins the request was offered with. */
export const isDelivery = (action: Identity & Partial<Pick<ActionV2, 'inputs'>>): boolean =>
  action.kind === 'plan_decision' && Array.isArray(action.inputs) && action.inputs.some(i => typeof i.initial === 'string')

const text = (v: unknown): boolean => typeof v === 'string' && v.trim() !== ''
const ids = (v: unknown): boolean => Array.isArray(v) && v.length > 0 && v.every(text)
const SPECIALIST_PINS = ['specialist_reviewer_ids', 'policy_revision', 'specialist_generation'] as const
const CHECK_PINS = ['verify_card_ids', 'panel_id'] as const
const hasNone = (pins: Pins, names: readonly string[]): boolean => !names.some(n => Object.hasOwn(pins, n))

/** Each countersign kind's own complete pins, none of the other scope's. */
const SCOPES: Readonly<Record<string, (pins: Pins) => boolean>> = {
  countersign: p => Array.isArray(p['verify_card_ids']) && (ids(p['verify_card_ids']) || text(p['panel_id'])) && hasNone(p, SPECIALIST_PINS),
  countersign_specialists: p => ids(p['specialist_reviewer_ids']) && text(p['policy_revision']) && hasNone(p, CHECK_PINS),
}
export const isCountersign = (kind: string): boolean => Object.hasOwn(SCOPES, kind)

const isTarget = (p: Pins): boolean => text(p['repo']) && (Number.isInteger(p['change_id']) || text(p['change_id']))
  && typeof p['expected_head_sha'] === 'string' && /^[0-9a-f]{40}([0-9a-f]{24})?$/i.test(p['expected_head_sha'])
const asksWhy = (inputs: ActionV2['inputs']): boolean =>
  inputs.length === 1 && inputs.every(i => i.name === 'why' && i.type === 'multiline' && i.required && i.max_length > 0)

export const INCOMPLETE_COUNTERSIGN = 'Countersign unavailable: this Factonio does not serve its full review. Update Factonio, then reload Hermes.'

/** Whether an enabled countersign may be offered: held or typed confirmation, a required reason and its exact target. An
 * older server's is not, and never falls back to a plain confirmation. */
export const isCompleteCountersign = (a: ActionV2): boolean => a.confirmation === 'hold_or_sha' && a.accepts_idempotency_key === true
  && asksWhy(a.inputs) && isTarget(a.pins) && SCOPES[a.kind]?.(a.pins) === true

/** The action as offered here: an incomplete countersign is disabled with why. */
export const offered = (a: ActionV2): ActionV2 =>
  (a.enabled && isCountersign(a.kind) && !isCompleteCountersign(a) ? { ...a, enabled: false, disabled_reason: INCOMPLETE_COUNTERSIGN } : a)

const isPin = (v: unknown): boolean => v === null || text(v)
const isOrdinal = (v: unknown): boolean => Number.isSafeInteger(v) && Number(v) > 0
export const INCOMPLETE_RERUN = 'Rerun unavailable: this Factonio does not serve its full terms. Update Factonio, then reload Hermes.'

/** Whether an enabled specialist rerun may be offered: the documented request with a required reason, and every pin served
 * (an explicit null names the implicit Unit or no required revision) for exactly the round, reviewer and attempt shown. */
export function isCompleteRerun(a: ActionV2, shown: { round_id: string | null; reviewer_id: string; expected_attempt: number | null }): boolean {
  const p = a.pins
  const request = [a.kind === 'rerun_specialist', a.method === 'POST', a.endpoint === '/specialists/rerun', a.confirmation === 'confirm', a.accepts_idempotency_key === true, asksWhy(a.inputs)]
  const pins = [isTarget(p), text(p['workstream']), isPin(p['unit']), text(p['round_id']), isOrdinal(p['expected_attempt']), text(p['base_branch']), isPin(p['policy_revision'])]
  const same = [p['round_id'] === shown.round_id, p['reviewer_id'] === shown.reviewer_id, p['expected_attempt'] === shown.expected_attempt]
  return [...request, ...pins, ...same].every(Boolean)
}
