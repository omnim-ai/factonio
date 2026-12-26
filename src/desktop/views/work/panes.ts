// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had, unless a link named one of its sections.
import { historyEntry } from '../../api/host'
import { useEffect, useRef, useState } from '../../api/runtime'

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
  /** The section the link just followed names: it opens and takes focus, once. */
  readonly link: Link | null
  /** The next move leads to a part of the detail, not back to where the owner was. */
  readonly aim: () => void
}
export interface Link { readonly section: string }

/** How the page got to its route: `isNew`, by a link (Back and Forward are not); `isAimed`, to a part of a Workstream. */
export interface Arrival { readonly isNew: boolean; readonly isAimed: boolean }

/** Tells a link from a return, once per route, before `usePanes` moves anything; a link to a section opens it (`onFold`). */
export function useArrival({ ws, unit, stage }: { readonly ws: string | null; readonly unit: string | null; readonly stage: string | null }, onFold: Place['onFold']) {
  const arrivalRef = useRef<Arrival>({ isNew: true, isAimed: false })
  const seenRef = useRef(new Set<string>())
  const aimRef = useRef(false)
  const [link, setLink] = useState<Link | null>(null)
  const openRef = useRef(onFold)
  const entry = historyEntry()
  useEffect(() => { openRef.current = onFold })
  useEffect(() => {
    const now = historyEntry()
    const isNew = now === null || !seenRef.current.has(now)
    const section = isNew && unit === null ? stage : null
    arrivalRef.current = { isNew, isAimed: aimRef.current || section !== null }
    aimRef.current = false
    setLink(section === null ? null : { section })
    if (section !== null) openRef.current(section, true)
  }, [ws, unit, stage])
  useEffect(() => { if (entry !== null) seenRef.current.add(entry) }, [entry])
  return { arrivalRef, link, aim: () => { aimRef.current = true } }
}

const dom = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(id) ?? null)
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

/** The Unit just left when `now` is its Workstream and nothing in it was aimed at, else null. */
function unitLeft({ isAimed: leads }: Arrival, was: string | null, now: string | null): string | null {
  if (leads || was === null || now === null) return null
  const [from, to] = [JSON.parse(was), JSON.parse(now)] as [NonNullable<Selection>, NonNullable<Selection>]
  return 'ws' in from && 'ws' in to && from.ws === to.ws && to.unit === null ? from.unit : null
}

/** By selection: the scroll its detail had, the control of a detail that opened it (a Unit), and that of the list. */
interface Kept { readonly tops: Map<string, number>; readonly openers: Map<string, string | null>; readonly picks: Map<string, HTMLElement | null> }

/** Back on `to` from its Unit `unit` (the selection `was`): the scroll it had, and focus on what opened the Unit, else its row. */
function restore(kept: Kept, { was, to, unit }: { readonly was: string | null; readonly to: string | null; readonly unit: string }, el: HTMLElement | null, focus: boolean): void {
  if (el !== null) el.scrollTop = kept.tops.get(to ?? '') ?? 0
  if (focus && isShown(el)) focusOn(dom(kept.openers.get(was ?? '') ?? null) ?? dom(unitDomId(unit)) ?? el)
}

/** The control of the list `selected` was picked with: `now` by a link, on Back and Forward the one it was then. */
function pickOf(kept: Kept, selected: string, isNew: boolean, now: HTMLElement | null): HTMLElement | null {
  if (isNew) kept.picks.set(selected, now)
  return kept.picks.get(selected) ?? null
}

/** The new content took focus itself (a link to one of its sections). */
const isAimed = (detail: HTMLElement | null): boolean => holds(detail) && active() !== detail

/** Whether the detail keeps its scroll and focus: used in place, the one shown by default becomes the picked one; or new
 * content that took focus itself. */
const staysPut = (picked: boolean, same: boolean, detail: HTMLElement | null): boolean => (same ? picked && holds(detail) : isAimed(detail))

/** `sel`: what the detail shows; `row`: the list row it belongs to; `picked`: the owner chose it. */
export function usePanes(sel: Selection, row: string | null, picked: boolean, arrivalRef: { readonly current: Arrival }) {
  const selected = sel === null ? null : JSON.stringify(sel)
  const listRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const fromRef = useRef<{ readonly opener: HTMLElement | null; readonly row: string | null } | null>(null)
  const topRef = useRef(0)
  const rowRef = useRef(row)
  const shownRef = useRef<string | null>(null)
  const keptRef = useRef<Kept>({ tops: new Map(), openers: new Map(), picks: new Map() })
  const upRef = useRef(false)
  useEffect(() => { rowRef.current = row }, [row])
  useEffect(() => {
    const [list, detail] = [listRef.current, detailRef.current]
    const [was, kept, arrival] = [shownRef.current, keptRef.current, arrivalRef.current]
    const left = unitLeft(arrival, was, selected)
    const stays = left !== null || staysPut(picked, was === selected, detail)
    shownRef.current = selected
    upRef.current = left !== null
    toTop(detail, stays)
    if (left !== null) restore(kept, { was, to: selected, unit: left }, detail, !rests(list))
    if (!picked || selected === null) return
    // Picked from the detail or a link, it still returns to the row that opened the first one.
    fromRef.current = { opener: pickOf(kept, selected, arrival.isNew, holder(list) ?? fromRef.current?.opener ?? null), row: rowRef.current }
    if (!stays && !rests(list)) focusOn(detail)
  }, [selected, picked, arrivalRef])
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
  /** Called as Unit `unit` of `ws` is opened from the detail, while what opened it still has focus. */
  const onOpen = (ws: string, unit: string) => { keptRef.current.openers.set(JSON.stringify({ ws, unit }), holder(detailRef.current)?.id || null) }
  return { listRef, detailRef, onScroll, onDetailScroll, onOpen }
}
