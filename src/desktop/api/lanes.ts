// The served inbox lane of an item: `needs_you` (a blocker), `handled` (moving without the owner) or `maintenance`
// (nothing is waiting on it). Presentation only: the server decides the lane. An older gateway serves no `lane`: an
// item that needs you reads `needs_you`, every other item `handled`, so no `Maintenance` block renders.
import type { InboxItemV2 } from '../types/api.generated'

export type Lane = InboxItemV2['lane']

const LANES: readonly Lane[] = ['needs_you', 'handled', 'maintenance']

/** An inbox item as served by any gateway (`lane` is absent on an older one). */
export type LaneItem = Pick<InboxItemV2, 'needs_you'> & { readonly lane?: unknown }

/** The served lane; absent or unknown, `needs_you` from the served `needs_you` flag, else `handled`. */
export function laneOf(item: LaneItem): Lane {
  const served = LANES.find(l => l === item.lane)
  if (served !== undefined) return served
  return item.needs_you === true ? 'needs_you' : 'handled'
}

/** A handled question can still offer a follow-up, such as taking back acceptance. */
export const hasFollowUp = (item: InboxItemV2): boolean => item.lane === 'handled' && item.kind === 'decision' && item.actions.some(a => a.enabled)

/** The items of one lane, in served order. */
export const inLane = <T extends LaneItem>(items: readonly T[], lane: Lane): T[] => items.filter(i => laneOf(i) === lane)
