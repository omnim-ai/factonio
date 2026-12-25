// The typed confirmation of a pinned target.
import type { ActionV2 } from '../types/api.generated'

export const SHA_PREFIX_LEN = 7

/** The lowercase hex prefix a typed SHA must match: `expected_head_sha`, else `expected_digest`; null if not hex. */
export function shaPrefix(pins: ActionV2['pins']): string | null {
  const pin = typeof pins['expected_head_sha'] === 'string' ? pins['expected_head_sha'] : pins['expected_digest']
  if (typeof pin !== 'string') return null
  const prefix = pin.slice(0, SHA_PREFIX_LEN).toLowerCase()
  return /^[0-9a-f]{7}$/.test(prefix) ? prefix : null
}

/** Whether `typed` names `head`: its seven-character prefix or all of it, in any case. */
export function namesHead(typed: string, head: string): boolean {
  const said = typed.trim().toLowerCase()
  const full = head.toLowerCase()
  return said !== '' && (said === full.slice(0, SHA_PREFIX_LEN) || said === full)
}
