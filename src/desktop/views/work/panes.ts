// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had.
import { useEffect, useRef } from '../../api/runtime'

const active = (): Element | null => globalThis.document?.activeElement ?? null
const holds = (el: HTMLElement | null): boolean => typeof el?.contains === 'function' && el.contains(active())
const isShown = (el: HTMLElement | null): boolean => typeof el?.getClientRects === 'function' && el.getClientRects().length > 0

function focusOn(el: HTMLElement | null): void {
  try {
    el?.scrollIntoView?.({ block: 'nearest' })
    el?.focus?.({ preventScroll: true })
  } catch { /* focus is best-effort */ }
}

/** Focus is in `el`, and `el` is on screen. */
const rests = (el: HTMLElement | null): boolean => holds(el) && isShown(el)
const holder = (el: HTMLElement | null): HTMLElement | null => (holds(el) ? active() as HTMLElement : null)

/** A new detail starts at its top; one already in use keeps its place. */
function toTop(detail: HTMLElement | null, kept: boolean): void {
  if (detail !== null && !kept) detail.scrollTop = 0
}

/** The DOM id of the list row `id`. */
export const rowDomId = (id: string): string => `fc2-wrow-${encodeURIComponent(id)}`
const rowOn = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(rowDomId(id)) ?? null)

export type Selection = { readonly item: string } | { readonly ws: string; readonly unit: string | null } | null

/** What a detail keeps while another is shown: its disclosures, and the Unit last opened from it. */
export interface Place {
  readonly fold: (name: string) => boolean | undefined
  readonly onFold: (name: string, open: boolean) => void
  readonly from: string | null
}

const dom = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(id) ?? null)
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

/** The Unit just left when `now` is its Workstream, else null. */
function unitLeft(was: string | null, now: string | null): string | null {
  if (was === null || now === null) return null
  const [from, to] = [JSON.parse(was), JSON.parse(now)] as [NonNullable<Selection>, NonNullable<Selection>]
  return 'ws' in from && 'ws' in to && from.ws === to.ws && to.unit === null ? from.unit : null
}

/** The detail's scroll by what it showed, and what opened the Unit shown. */
interface Kept { readonly tops: Map<string, number>; opener: string | null }

/** Back on `selected` from its Unit `unit`: the scroll it had, and focus on what opened the Unit, else its row. */
function restore(kept: Kept, selected: string | null, unit: string, el: HTMLElement | null, focus: boolean): void {
  if (el !== null) el.scrollTop = kept.tops.get(selected ?? '') ?? 0
  if (focus && isShown(el)) focusOn(dom(kept.opener) ?? dom(unitDomId(unit)) ?? el)
}

/** The new content took focus itself (a link to one of its sections). */
const isAimed = (detail: HTMLElement | null): boolean => holds(detail) && active() !== detail

/** Whether the detail keeps its scroll and focus: used in place, the one shown by default becomes the picked one; or new
 * content that took focus itself. */
const staysPut = (picked: boolean, same: boolean, detail: HTMLElement | null): boolean => (same ? picked && holds(detail) : isAimed(detail))

/** `sel`: what the detail shows; `row`: the list row it belongs to; `picked`: the owner chose it. */
export function usePanes(sel: Selection, row: string | null, picked: boolean) {
  const selected = sel === null ? null : JSON.stringify(sel)
  const listRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const fromRef = useRef<{ readonly opener: HTMLElement | null; readonly row: string | null } | null>(null)
  const topRef = useRef(0)
  const rowRef = useRef(row)
  const shownRef = useRef<string | null>(null)
  const keptRef = useRef<Kept>({ tops: new Map(), opener: null })
  const upRef = useRef(false)
  useEffect(() => { rowRef.current = row }, [row])
  useEffect(() => {
    const [list, detail] = [listRef.current, detailRef.current]
    const left = unitLeft(shownRef.current, selected)
    const stays = left !== null || staysPut(picked, shownRef.current === selected, detail)
    shownRef.current = selected
    upRef.current = left !== null
    toTop(detail, stays)
    if (left !== null) restore(keptRef.current, selected, left, detail, !rests(list))
    if (!picked || selected === null) return
    // Picked from the detail or a link, it still returns to the row that opened the first one.
    fromRef.current = { opener: holder(list) ?? fromRef.current?.opener ?? null, row: rowRef.current }
    if (!stays && !rests(list)) focusOn(detail)
  }, [selected, picked])
  useEffect(() => {
    const [list, was] = [listRef.current, fromRef.current]
    if (picked || was === null) return
    fromRef.current = null
    // Back from a Unit to the Workstream shown by default: the detail beside the list has it.
    if (list === null || rests(list) || (upRef.current && rests(detailRef.current))) return
    list.scrollTop = topRef.current
    focusOn(was.opener?.isConnected === true ? was.opener : rowOn(was.row) ?? list)
  }, [picked])
  const onScroll = () => { if (isShown(listRef.current)) topRef.current = listRef.current?.scrollTop ?? 0 }
  const onDetailScroll = () => { if (shownRef.current !== null && isShown(detailRef.current)) keptRef.current.tops.set(shownRef.current, detailRef.current?.scrollTop ?? 0) }
  /** Called as a Unit is opened from the detail, while what opened it still has focus. */
  const onOpen = () => { keptRef.current.opener = holder(detailRef.current)?.id || null }
  return { listRef, detailRef, onScroll, onDetailScroll, onOpen }
}
