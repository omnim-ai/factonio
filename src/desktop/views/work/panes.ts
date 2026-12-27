// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had, unless a link named one of its sections. Back
// and Forward return to the place and the control the visit was left at (`visits.ts`).
import { useEffect, useRef } from '../../api/runtime'
import { focusIsFree } from '../../components/actionParts'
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

/** What tells one control from every other: the names it and what holds it are given, never where it stands. An action's
 * `data-offer` is its exact target, so the next decision's button is not the last one's. */
const NAMES = ['id', 'href', 'data-ws', 'data-section', 'data-id', 'data-unit', 'data-planned', 'data-dep', 'data-ask', 'data-action', 'data-offer', 'data-choice',
  'data-option', 'data-response', 'data-reviewer', 'data-attempt', 'data-round', 'data-read', 'data-name', 'data-disc', 'data-part', 'data-href'] as const

const namesOf = (el: Element, names: readonly string[]): string[] => names.flatMap(n => (el.hasAttribute(n) ? [n, el.getAttribute(n) ?? ''] : []))
/** What a control without an id says it is: one that says something else by now is another. */
const saysOf = (el: Element): string => el.getAttribute('aria-label') ?? (el.matches('a,button,summary,p') ? el.textContent : '')

/** The mark `el` is known by in `detail`, its tag first: its id, else its names and those around it; with either, its Workstream and offer. */
function markOf(el: Element, detail: Element): string {
  const says = el.id === '' ? saysOf(el) : null
  const around: string[][] = []
  for (let at = el.parentElement; at !== null && at !== detail; at = at.parentElement) around.push(namesOf(at, el.id === '' ? NAMES : ['data-ws', 'data-offer']))
  return `${el.tagName} ${JSON.stringify([says, namesOf(el, NAMES), ...around.filter(names => names.length > 0)])}`
}

/** The one control of `detail` with `mark`; null when it is gone, or when more than one could be it. */
function controlOf(detail: HTMLElement | null, mark: string | null): HTMLElement | null {
  if (detail === null || mark === null) return null
  const [found, other] = [...detail.getElementsByTagName(mark.slice(0, mark.indexOf(' ')))].filter(el => markOf(el, detail) === mark)
  return other === undefined && found !== undefined ? found as HTMLElement : null
}

/** The mark of the control of `detail` that has focus. */
function markIn(detail: HTMLElement | null): string | null {
  const el = holder(detail)
  if (el === null || detail === null || el === detail) return null
  const mark = markOf(el, detail)
  return controlOf(detail, mark) === el ? mark : null
}

const dom = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(id) ?? null)
/** The DOM id of the list row `id`. */
export const rowDomId = (id: string): string => `fc2-wrow-${encodeURIComponent(id)}`
const rowOn = (id: string | null): HTMLElement | null => (id === null ? null : dom(rowDomId(id)))
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

export type Selection = { readonly item: string } | { readonly ws: string; readonly unit: string | null } | null

/** What opened the Unit `left`, else its row. */
const openerIn = (visit: Arrival['visit'], left: string | null, detail: HTMLElement): HTMLElement | null =>
  (left === null ? null : controlOf(detail, openerOf(visit, left).mark) ?? dom(unitDomId(left)))

/** Focus on what had it in `detail`, else (gone, not on show, or it cannot take it now) on `detail`, where that was `picked`. */
function holdAgain(detail: HTMLElement, mark: string | null, picked: boolean): void {
  const el = controlOf(detail, mark)
  hold(el)
  if (picked && (el === null || active() !== el)) hold(detail)
}

/** A return shows what was last read: when the read after it drops the control given focus, that is as if it had been gone. */
function keepHeld(detail: HTMLElement | null, visit: Arrival['visit']): (() => void) | undefined {
  const [el, mark] = [holder(detail), markIn(detail)]
  if (detail === null || el === null || mark === null || typeof MutationObserver !== 'function') return undefined
  const observer = new MutationObserver(() => {
    if (el.isConnected) return
    observer.disconnect()
    // After what replaced it had its turn to take focus.
    setTimeout(() => { if (visit.held === mark && focusIsFree()) holdAgain(detail, mark, true) }, 0)
  })
  observer.observe(detail, { childList: true, subtree: true })
  return () => observer.disconnect()
}

/** Back at a place: the scroll it had, then what opened the Unit just left, or what last had focus. False: that Unit was
 * opened from here, and nothing on show leads to it. */
function restore({ left, top, visit }: Arrival, el: HTMLElement | null, focus: boolean, picked: boolean): boolean {
  if (el === null) return true
  el.scrollTop = top
  if (!isShown(el)) return true
  const opener = openerIn(visit, left, el)
  if (opener !== null) reach(opener, focus)
  else if (focus) holdAgain(el, visit.held, picked || left !== null) // Where it was left at stands, whether what had focus was in view or not.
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
  if (left !== null || isReturn) return restore(arrival, detail, !rests(list), picked)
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
  useEffect(() => { if (isOver) restore(arrival, detailRef.current, !rests(listRef.current), true) }, [arrival, isOver])
  useEffect(() => (arrival.isReturn ? keepHeld(detailRef.current, arrival.visit) : undefined), [arrival, isOver])
  // Where a new detail is now is the place this visit has; one just returned to keeps its own (its content may still load).
  // A control both details have keeps its focus without taking it again.
  useEffect(() => { if (arrival.isNew && arrival.left === null) nowRef.current.note({ top: detailRef.current?.scrollTop ?? 0, held: markIn(detailRef.current) ?? arrival.visit.held }) }, [arrival])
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
  const onDetailFocus = () => note({ held: markIn(detailRef.current) })
  /** The control of the detail Unit `unit` is being opened with: the one that has focus. */
  const openerFor = (unit: string): Opener => ({ unit, mark: markIn(detailRef.current) })
  return { listRef, detailRef, onScroll, onDetailScroll, onDetailFocus, openerFor }
}
