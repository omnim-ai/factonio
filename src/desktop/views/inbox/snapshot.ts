// One coherent snapshot of an opened intervention card. The list (`GET /v2/inbox`) and the detail
// (`GET /v2/inbox/{item_id}`, which serves the item again as `item`) are read independently, and an item id is stable
// across a card's runs, so they can describe different requests. The card never mixes them: it renders the newer read
// whole. Reads are compared by identity, never by served wording: two reads of one request whose wording or timestamps
// differ agree, and a disagreement is read again a bounded number of times (`retryDelay`), never until it agrees.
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

/** Which request an item describes: its id, kind, card, intervention type and provenance, headline, option and draft
 * ids. Never its placement, condition, timestamps or other served wording. */
export function identityOf(item: InboxItemV2): string {
  const iv = item.intervention ?? null
  const request = iv === null ? null : [iv.type, iv.provenance, iv.headline, iv.options.map(o => o.id), iv.responses.map(r => r.id)]
  return JSON.stringify([item.id, item.kind, item.card_id, request])
}

/**
 * The card's read state: `idle` (no detail is read), `loading`, `settled` (list and detail describe one request),
 * `mismatch` (they do not; `refresh` names the older read) and `error` (the detail could not be read; its last good
 * read, if any, stays shown with the error).
 */
export type ReadState = 'idle' | 'loading' | 'settled' | 'mismatch' | 'error'

export interface Snapshot {
  /** The item every part of the card renders. */
  readonly item: InboxItemV2
  /** Its supporting material: a detail that describes another request is never shown. */
  readonly detail: DetailState
  readonly state: ReadState
  /** List and detail agree: until then no option-specific draft is offered. */
  readonly settled: boolean
  /** Which read is out of date. */
  readonly refresh: 'list' | 'detail' | null
}

const LOADING: DetailState = { state: 'loading' }

const stateOf = (detail: DetailState): ReadState => {
  if (detail.state === 'ready') return detail.error === null ? 'settled' : 'error'
  return detail.state === 'off' || detail.state === 'closed' ? 'idle' : detail.state
}

/**
 * The snapshot of the list's `item` (its identity first seen at `listAt`) and `detail`. A detail of the same request
 * (`identityOf`) is the same snapshot, and the newer read renders. Otherwise the newer read wins: a detail read after
 * the list renders its own `item` (the list is out of date); a detail read before it is dropped (it is out of date, its
 * error still shown). A detail's item is always placed as the list places it.
 */
export function reconcile(item: InboxItemV2, listAt: number, detail: DetailState): Snapshot {
  if (detail.state !== 'ready') return { item, detail, state: stateOf(detail), settled: true, refresh: null }
  const served: InboxItemV2 | undefined = detail.data.item
  const same = served !== undefined && served !== null && served.id === item.id
  const newer = same && detail.at >= listAt
  const shown = newer ? { ...served, ...placement(item) } : item
  if (same && identityOf(served) === identityOf(item)) return { item: shown, detail, state: stateOf(detail), settled: true, refresh: null }
  if (newer) return { item: shown, detail, state: 'mismatch', settled: false, refresh: 'list' }
  return { item, detail: detail.error === null ? LOADING : { state: 'error', ...detail.error }, state: 'mismatch', settled: false, refresh: 'detail' }
}

/** Back-off before each read of one disagreement after the first (immediate) one; then the card stops reading. */
export const BACKOFF_MS: readonly number[] = [1000, 2000, 4000]

/** The delay before read `attempt` (0-based) of one disagreement; null once the cap is reached. */
export const retryDelay = (attempt: number): number | null => (attempt === 0 ? 0 : BACKOFF_MS[attempt - 1] ?? null)

/** The list reads an opened card can come from (never an item's detail, which a prefix `inbox` key would match). */
const LIST_KEYS = [v2Key('inbox', 'global'), v2Key('inbox', 'session')]

export interface CardSnapshot extends Snapshot {
  /** The disagreement outlasted every read: the newer read stays shown, without option drafts, until a read ends it. */
  readonly stillUpdating: boolean
  /** A post for this snapshot succeeded (a re-check): the post itself refreshes the list and the detail once. */
  readonly onPosted: () => void
}

type Side = 'list' | 'detail'
const NONE_POSTED: Readonly<Record<Side, boolean>> = { list: false, detail: false }
const ALL_POSTED: Readonly<Record<Side, boolean>> = { list: true, detail: true }

/**
 * `reconcile` for one card, plus its one read machine. A disagreement reads its out-of-date side once at once, again
 * after each `BACKOFF_MS` step while it lasts, then stops (`stillUpdating`); the attempts reset once the reads agree.
 * Nothing else reads: an agreeing read, a re-render or a cache update of the same request never does. A detail read in
 * flight (`detailBusy`), or the refresh a successful post started (`onPosted`), stands for the side's read, so the
 * card never starts a second request beside it.
 */
export function useSnapshot(item: InboxItemV2, detail: DetailState, detailBusy: boolean): CardSnapshot {
  const client = useQueryClient()
  const id = identityOf(item)
  const [seen, setSeen] = useState(() => ({ id, at: Date.now() }))
  useEffect(() => { setSeen(s => (s.id === id ? s : { id, at: Date.now() })) }, [id])
  // A list identity not yet timed arrived just now: newer than any detail read so far.
  const snap = reconcile(item, seen.id === id ? seen.at : Number.POSITIVE_INFINITY, detail)
  const [attempt, setAttempt] = useState(0)
  // A side a successful post already reads again, until the card's next read of that side (a post whose refresh
  // agreed only delays a later disagreement's first read to its first back-off).
  const [posted, setPosted] = useState<Readonly<Record<Side, boolean>>>(NONE_POSTED)
  const side = snap.refresh
  useEffect(() => {
    if (side === null) {
      setAttempt(a => (a === 0 ? a : 0))
      return undefined
    }
    const delay = retryDelay(attempt)
    if (delay === null) return undefined
    const read = () => {
      if (!posted[side] && !(side === 'detail' && detailBusy)) {
        for (const queryKey of side === 'list' ? LIST_KEYS : [v2Key('inbox', 'item', item.id)]) void client.invalidateQueries({ queryKey })
      }
      setPosted(p => (p[side] ? { ...p, [side]: false } : p))
      setAttempt(a => a + 1)
    }
    if (delay === 0) {
      read()
      return undefined
    }
    const timer = setTimeout(read, delay)
    return () => { clearTimeout(timer) }
  }, [client, side, attempt, posted, detailBusy, item.id])
  const onPosted = () => { setPosted(ALL_POSTED) }
  return { ...snap, stillUpdating: side !== null && retryDelay(attempt) === null, onPosted }
}
