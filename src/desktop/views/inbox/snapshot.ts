// One coherent snapshot of an opened intervention card. The list (`GET /v2/inbox`) and the detail
// (`GET /v2/inbox/{item_id}`, which serves the item again as `item`) are read independently, and an item id is stable
// across a card's runs, so they can describe different blocks. The card never mixes them: it renders the newer read
// whole and refreshes the other one.
import { useEffect, useQueryClient, useState } from '../../api/runtime'
import { v2Key } from '../../api/v2'
import type { InboxItemV2 } from '../../types/api.generated'
import type { DetailState } from './InterventionMore'

/** The fields the server derives per inbox scope (the list's own, the detail's global): where the list places the
 * item, not which run it describes. */
const placement = ({ needs_you, lane, lane_reason, in_session }: InboxItemV2) => ({ needs_you, lane, lane_reason, in_session })

/** An item's served content without its placement: the same run reads the same in every scope. */
export const itemSig = (item: InboxItemV2): string =>
  JSON.stringify({ ...item, needs_you: null, lane: null, lane_reason: null, in_session: null })

export interface Snapshot {
  /** The item every part of the card renders. */
  readonly item: InboxItemV2
  /** Its supporting material: a detail that describes another read of the item is never shown. */
  readonly detail: DetailState
  /** List and detail agree: until then no option-specific draft is offered. */
  readonly settled: boolean
  /** Which read is out of date and is read again. */
  readonly refresh: 'list' | 'detail' | null
}

const LOADING: DetailState = { state: 'loading' }

/**
 * The snapshot of the list's `item` (first seen at `listAt`) and `detail`. A detail that serves the same item (`itemSig`)
 * is the same snapshot. Otherwise the newer read wins: a detail read after the list renders its own `item`, placed as
 * the list places it (the list is read again); a detail read before it is dropped (it is read again, its error still
 * shown).
 */
export function reconcile(item: InboxItemV2, listAt: number, detail: DetailState): Snapshot {
  if (detail.state !== 'ready') return { item, detail, settled: true, refresh: null }
  const served: InboxItemV2 | undefined = detail.data.item
  const same = served !== undefined && served !== null && served.id === item.id
  if (same && itemSig(served) === itemSig(item)) return { item, detail, settled: true, refresh: null }
  if (same && detail.at >= listAt) return { item: { ...served, ...placement(item) }, detail, settled: false, refresh: 'list' }
  return { item, detail: detail.error === null ? LOADING : { state: 'error', ...detail.error }, settled: false, refresh: 'detail' }
}

/** `reconcile` for one card: the list item's arrival time, and one read of the out-of-date side per disagreement. */
export function useSnapshot(item: InboxItemV2, detail: DetailState): Snapshot {
  const client = useQueryClient()
  const sig = itemSig(item)
  const [seen, setSeen] = useState(() => ({ sig, at: Date.now() }))
  useEffect(() => { setSeen(s => (s.sig === sig ? s : { sig, at: Date.now() })) }, [sig])
  // A list item not yet timed arrived just now: newer than any detail read so far.
  const snap = reconcile(item, seen.sig === sig ? seen.at : Number.POSITIVE_INFINITY, detail)
  const version = detail.state === 'ready' ? detail.data.version : ''
  const want = snap.refresh === null ? '' : JSON.stringify([snap.refresh, item.id, version, sig])
  useEffect(() => {
    if (want === '') return
    const [side, id] = JSON.parse(want) as [string, string]
    void client.invalidateQueries({ queryKey: side === 'list' ? v2Key('inbox') : v2Key('inbox', 'item', id) })
  }, [client, want])
  return snap
}
