// The owner's Design decision outcome (#635): every surface posting a served Approve design / Request revision (Needs
// you's row and card, the sidebar, the Inspector) goes through the one `ActionExecutor`, which keeps the served
// outcome here per Workstream and announces it; the Inspector's Design step reads the same kept outcome after the
// refresh clears the item that posted it.
import type { ActionV2 } from '../types/api.generated'
import { refusalsFor, useRefusals } from './locks'
import { host } from './runtime'
import { useScopeOf } from './scope'

/** Served action kinds whose success carries the Design wake outcome (`notified`, `message`). */
export const DESIGN_DECISION_ACTIONS: ReadonlySet<string> = new Set(['approve_design', 'request_design_revision'])
/** A recorded decision whose response names no delivery (an older server): nothing is implied about the chat. */
export const DESIGN_RECORDED = 'Decision recorded. If the Workstream\u2019s chat does not continue with it, continue there.'

const RESULT = 'design-decision-result'
const CARD = 'design-decision-card'

/** A served decision outcome: its `message` and whether the Workstream's session was asked to continue (`notified`,
 * a strict boolean); null when either is absent or malformed (an older server). */
export const messageOf = (result: unknown): { message: string; notified: boolean } | null => {
  const r = result as { message?: unknown; notified?: unknown } | null
  return r !== null && typeof r === 'object' && typeof r.message === 'string' && typeof r.notified === 'boolean'
    ? { message: r.message, notified: r.notified } : null
}

const pin = (action: Pick<ActionV2, 'pins'>, name: string): string => String(action.pins[name] ?? '')

/** For request scope `scope` (`scopeOf`), keep a successful Design decision's served message (else `DESIGN_RECORDED`) for its Workstream and Card, and
 * announce it outside the item that clears: a warning when no session was asked to continue, neutral without wake
 * fields. */
export function keepDesignOutcome(scope: object, action: Pick<ActionV2, 'pins'>, result: unknown): void {
  const ws = pin(action, 'workstream')
  const out = messageOf(result)
  refusalsFor(scope, CARD).set(ws, pin(action, 'card_id'))
  refusalsFor(scope, RESULT).set(ws, out?.message ?? DESIGN_RECORDED)
  host.notify(out === null ? { kind: 'info', message: DESIGN_RECORDED }
    : { kind: out.notified ? 'success' : 'warning', message: out.message })
}

/** The kept outcome of the last Design decision recorded on `ws`, while `offered` (the Design actions served now)
 * names no other Design Card; null otherwise. */
export function useDesignOutcome(ctx: object, ws: string, offered: readonly Pick<ActionV2, 'pins'>[]): string | null {
  const scope = useScopeOf(ctx)
  const results = useRefusals(scope, RESULT)
  const cards = useRefusals(scope, CARD)
  return offered.every(a => pin(a, 'card_id') === cards.get(ws)) ? results.get(ws) : null
}
