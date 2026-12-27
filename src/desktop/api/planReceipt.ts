// What the owner reads of a Plan choice: its saved decision as served, or that nobody knows whether it was saved.

export const PLAN_UNCONFIRMED = 'We couldn\u2019t confirm whether your choice was recorded. Check Plan status before trying again.'

const RECORDED: ReadonlyMap<unknown, string> = new Map([['approve', 'Approval'], ['hold', 'Hold'], ['request-changes', 'Request']])
const isText = (v: unknown): v is string => typeof v === 'string' && v.trim() !== ''

/** The Define Card a request names only once it is delivered; null while the answer does not say. */
function deliveryOf(answer: Readonly<Record<string, unknown>>): string | null {
  if (answer['delivery'] === 'pending') return 'Delivery to Define is pending'
  return answer['delivery'] === 'delivered' && isText(answer['revision_card_id']) ? `Define Card ${answer['revision_card_id']} delivers your request` : null
}

/** The receipt of `choice` without its closing period; null for an answer that names no decision (an older Factonio's). */
export function planReceipt(choice: unknown, answer: unknown): string | null {
  const served = (answer ?? {}) as Readonly<Record<string, unknown>>
  const what = RECORDED.get(choice)
  if (what === undefined || !isText(served['decision_id'])) return null
  const replayed = served['replayed'] === true
  const first = `${what}${replayed ? ' already' : ''} recorded (decision ${served['decision_id']})`
  if (choice !== 'request-changes') return replayed ? `${first}. Nothing new was written` : first
  // A repeated request may still have delivered: only the decision is not new.
  return [first, replayed ? 'No new decision was written' : null, deliveryOf(served)].filter(isText).join('. ')
}
