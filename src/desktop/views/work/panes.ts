// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had, unless a link named one of its sections. Back
// and Forward return to the place and the control the visit was left at (`visits.ts`).
import { useEffect, useRef } from '../../api/runtime'
import { openerOf } from './visits'
import type { Arrival, Opener, Visited } from './visits'

const active = (): Element | null => globalThis.document?.activeElement ?? null
const holds = (el: HTMLElement | null): boolean => typeof el?.contains === 'function' && el.contains(active())
const isShown = (el: HTMLElement | null): boolean => typeof el?.getClientRects === 'function' && el.getClientRects().length > 0

function hold(el: HTMLElement | null): void {
  try { el?.focus?.({ preventScroll: true }) } catch { /* focus is best-effort */ }
}
function reach(el: HTMLElement | null, focus: boolean): void {
  try { el?.scrollIntoView?.({ block: 'nearest' }) } catch { /* so is its place */ }
  if (focus) hold(el)
}
const focusOn = (el: HTMLElement | null): void => reach(el, true)

/** Focus is in `el`, and `el` is on screen. */
const rests = (el: HTMLElement | null): boolean => holds(el) && isShown(el)
const holder = (el: HTMLElement | null): HTMLElement | null => (holds(el) ? active() as HTMLElement : null)

/** A new detail starts at its top; one already in use keeps its place. */
function toTop(detail: HTMLElement | null, kept: boolean): void {
  if (detail !== null && !kept) detail.scrollTop = 0
}

const dom = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(id) ?? null)
/** The DOM id of the list row `id`. */
export const rowDomId = (id: string): string => `fc2-wrow-${encodeURIComponent(id)}`
const rowOn = (id: string | null): HTMLElement | null => (id === null ? null : dom(rowDomId(id)))
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

export type Selection = { readonly item: string } | { readonly ws: string; readonly unit: string | null } | null

/** What opened the Unit `left`, else its row. */
const openerIn = (visit: Arrival['visit'], left: string | null): HTMLElement | null =>
  (left === null ? null : dom(openerOf(visit, left).id) ?? dom(unitDomId(left)))

/** Back at a place: the scroll it had, then what opened the Unit just left, or what last had focus. False: that Unit was
 * opened from here, and nothing on show leads to it. */
function restore({ left, top, visit }: Arrival, el: HTMLElement | null, focus: boolean): boolean {
  if (el === null) return true
  el.scrollTop = top
  if (!isShown(el)) return true
  const opener = openerIn(visit, left)
  if (opener !== null) reach(opener, focus)
  else if (focus) hold(dom(visit.held) ?? el) // Where it was left at stands, whether what had focus was in view or not.
  return opener !== null || left === null || visit.ahead?.unit !== left
}

const pickIn = (from: { readonly opener: HTMLElement | null } | null): HTMLElement | null => from?.opener ?? null

/** The new content took focus itself (a link to one of its sections). */
const isAimed = (detail: HTMLElement | null): boolean => holds(detail) && active() !== detail

/** Whether the detail keeps its scroll and focus: used in place, the one shown by default becomes the picked one; or new
 * content that took focus itself. */
const staysPut = (picked: boolean, same: boolean, detail: HTMLElement | null): boolean => (same ? picked && holds(detail) : isAimed(detail))

interface Shown {
  /** What the detail shows, the list row it belongs to, and whether the owner chose it. */
  readonly selected: string | null
  readonly row: string | null
  readonly picked: boolean
  /** Beside the detail too, a return moves the list to where the visit had it. */
  readonly movesList: boolean
}

type Before = Pick<Shown, 'selected' | 'picked'> | null
interface Panes { readonly list: HTMLElement | null; readonly detail: HTMLElement | null }

const isSameShown = (was: Before, now: Pick<Shown, 'selected' | 'picked'>): boolean => was?.selected === now.selected && was.picked === now.picked

/** The list of a visit returned to: beside the detail only where its rows are the visit's own, or the page was away. */
function moveList(list: HTMLElement | null, { isReturn, visit }: Arrival, was: Before, movesList: boolean): void {
  if (list !== null && isReturn && (was === null || movesList)) list.scrollTop = visit.list
}

/** The detail at a visit's place; false: the row of the Unit just left is not on show. */
function moveDetail({ list, detail }: Panes, arrival: Arrival, was: Before, { selected, picked }: Shown): boolean {
  const { isReturn, left } = arrival
  if (left !== null || isReturn) return restore(arrival, detail, (picked || left !== null) && !rests(list))
  const stays = staysPut(picked, was !== null && was.selected === selected, detail)
  toTop(detail, stays)
  if (picked && selected !== null && !stays && !rests(list)) focusOn(detail)
  return true
}

export function usePanes(shown: Shown, { arrival, reveal, note }: Pick<Visited, 'arrival' | 'reveal' | 'note'>) {
  const { selected, picked } = shown
  const listRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const fromRef = useRef<{ readonly opener: HTMLElement | null; readonly row: string | null } | null>(null)
  const nowRef = useRef({ shown, reveal, note })
  const wasRef = useRef<Before>(null)
  useEffect(() => { nowRef.current = { shown, reveal, note } })
  useEffect(() => {
    const [was, now, panes] = [wasRef.current, nowRef.current, { list: listRef.current, detail: detailRef.current }]
    wasRef.current = { selected, picked }
    moveList(panes.list, arrival, was, now.shown.movesList)
    if (!arrival.isReturn && isSameShown(was, { selected, picked })) return
    const isPicked = picked && selected !== null
    // Picked from the detail or a link, it still returns to the row that opened the first one.
    const pick = arrival.isNew && isPicked ? holder(panes.list) ?? pickIn(fromRef.current) : arrival.visit.pick
    if (!moveDetail(panes, arrival, was, now.shown) && arrival.isReturn) now.reveal()
    if (!isPicked) return
    now.note({ pick })
    fromRef.current = { opener: pick, row: now.shown.row }
  }, [selected, picked, arrival])
  const { isOver } = arrival
  useEffect(() => { if (isOver) restore(arrival, detailRef.current, !rests(listRef.current)) }, [arrival, isOver])
  // Where a new detail is now is the place this visit has; one just returned to keeps its own (its content may still load).
  useEffect(() => { if (arrival.isNew && arrival.left === null) nowRef.current.note({ top: detailRef.current?.scrollTop ?? 0 }) }, [arrival])
  useEffect(() => {
    const [list, was] = [listRef.current, fromRef.current]
    if (picked || was === null) return
    fromRef.current = null
    // Back from a Unit to the Workstream shown by default: the detail beside the list has it.
    if (list === null || rests(list) || (arrival.left !== null && rests(detailRef.current))) return
    list.scrollTop = arrival.visit.list
    focusOn(was.opener?.isConnected === true ? was.opener : rowOn(was.row) ?? list)
  }, [picked, arrival])
  const onScroll = () => { if (isShown(listRef.current)) note({ list: listRef.current?.scrollTop ?? 0 }) }
  const onDetailScroll = () => { if (isShown(detailRef.current)) note({ top: detailRef.current?.scrollTop ?? 0 }) }
  const onDetailFocus = () => note({ held: holder(detailRef.current)?.id || null })
  /** The control of the detail Unit `unit` is being opened with: the one that has focus. */
  const openerFor = (unit: string): Opener => ({ unit, id: holder(detailRef.current)?.id || null })
  return { listRef, detailRef, onScroll, onDetailScroll, onDetailFocus, openerFor }
}
