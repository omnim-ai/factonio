// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had, unless a link named one of its sections. What a
// return restores is kept by visit (the browser's history entry): one Workstream or Unit can be visited many times.
import { VISIT, historyEntry } from '../../api/host'
import { useEffect, useRef, useState, useValue } from '../../api/runtime'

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

/** The control (its DOM id) Unit `unit` was opened with. */
interface Opener { readonly unit: string; readonly id: string | null }

/** What one visit restores when it is returned to. */
interface Visit {
  /** Its history entry's id: another one at the same place is a new link. */
  id: string
  /** The scroll of its detail, and of the list. */
  top: number
  list: number
  /** The control of the list its selection was picked with. */
  pick: HTMLElement | null
  /** Of a Unit: the visit of its Workstream it was opened from. */
  from: Visit | null
  /** The Unit this visit came back from, and the one opened from it last. */
  back: Opener | null
  ahead: Opener | null
  /** The section its link names, as a link or the owner's hand left it here. */
  named: { readonly name: string; readonly open: boolean } | null
}

/** How the page got to its route: `isNew`, by a link (Back and Forward are not); `left`, the Unit just left when `visit` is its
 * Workstream and nothing in it was aimed at. */
export interface Arrival { readonly isNew: boolean; readonly left: string | null; readonly visit: Visit; readonly ws: string | null; readonly unit: string | null }

/** A visit begun from `was`: the list is where it was. */
const visitFrom = (was: Pick<Visit, 'list' | 'pick'>): Visit => ({ id: '', top: 0, list: was.list, pick: was.pick, from: null, back: null, ahead: null, named: null })

/** The most visits kept, above the 50 entries a browser's history holds; the one unused longest goes first. */
const VISITS = 200

/** The visit at `key`, begun from `was` when there is none, as the one used last. */
function visitAt(visits: Map<string, Visit>, key: string, was: Visit): Visit {
  const visit = visits.get(key) ?? visitFrom(was)
  visits.delete(key)
  visits.set(key, visit)
  for (const oldest of visits.keys()) if (visits.size > VISITS) visits.delete(oldest)
  return visit
}

type At = Pick<Arrival, 'ws' | 'unit'>
const isSameWs = (was: Arrival, { ws }: At): boolean => ws !== null && was.ws === ws
/** The Unit left when `at` is its Workstream. */
const unitLeft = (was: Arrival, at: At): string | null => (isSameWs(was, at) && at.unit === null ? was.unit : null)
const openerOf = (visit: Visit | null, unit: string): Opener => [visit?.ahead, visit?.back].find(o => o?.unit === unit) ?? { unit, id: null }

/** What a link away from `was` opens, when that is a Unit of its Workstream; what was opened from there before is dropped. */
const opened = (was: Arrival, at: At, by: Opener | undefined): Opener | null =>
  (isSameWs(was, at) && was.unit === null && at.unit !== null ? { unit: at.unit, id: by?.unit === at.unit ? by.id : null } : null)

/** A link led from `was` to `visit`: a Unit remembers where it was opened, its Workstream takes over what that visit had. */
function follow(visit: Visit, was: Arrival, at: At, by: Opener | undefined): void {
  if (was.visit !== visit) was.visit.ahead = opened(was, at, by)
  const from = was.unit === null ? was.visit : was.visit.from
  const left = unitLeft(was, at)
  if (at.unit !== null || !isSameWs(was, at)) visit.from = isSameWs(was, at) ? from : null
  if (left === null) return
  visit.top = from?.top ?? 0
  visit.back = openerOf(from, left)
}

/** The page's own next move, told before it is made. */
interface Move { readonly kind?: 'aim' | 'filter'; readonly opener?: Opener }

/** Where a link to `stage` leads as `visit`: the section it names; none for the page's own filter, which keeps what `was` had. */
function linkTo(visit: Visit, was: Arrival, at: At & { readonly stage: string | null }, move: Move): Link | null {
  const kept = was.visit.named
  follow(visit, was, at, move.opener)
  if (move.kind === 'filter') {
    visit.named = kept
    return null
  }
  visit.named = at.unit === null && at.stage !== null ? { name: at.stage, open: true } : null
  return at.stage === null ? null : { section: at.stage }
}

/** Tells a link from a return, once per visit, before `usePanes` moves anything; a link to a section opens it (`onFold`), a
 * filter of the page moves nothing. `shown`: what the detail shows, which stands for the visit where the browser has none. */
export function useArrival({ shown, ws, unit, stage }: { readonly shown: string; readonly ws: string | null; readonly unit: string | null; readonly stage: string | null }, onFold: Place['onFold']) {
  const visitsRef = useRef(new Map<string, Visit>())
  const arrivalRef = useRef<Arrival>({ isNew: true, left: null, ws: null, unit: null, visit: visitFrom({ list: 0, pick: null }) })
  const moveRef = useRef<Move>({})
  const [link, setLink] = useState<Link | null>(null)
  const openRef = useRef(onFold)
  const id = useValue(VISIT)
  useEffect(() => { openRef.current = onFold })
  useEffect(() => {
    const [now, was, move] = [historyEntry(), arrivalRef.current, moveRef.current]
    if (now !== null && now.id !== id) return // The page has moved on: its next render has this entry.
    moveRef.current = {}
    const visit = visitAt(visitsRef.current, now?.key ?? shown, was.visit)
    const isNew = now === null || visit.id !== id
    visit.id = id
    const to = isNew ? linkTo(visit, was, { ws, unit, stage }, move) : null
    const isAimed = move.kind === 'aim' || to !== null
    arrivalRef.current = { isNew, left: isAimed ? null : unitLeft(was, { ws, unit }), visit, ws, unit }
    setLink(to)
    if (visit.named !== null) openRef.current(visit.named.name, visit.named.open)
  }, [id, shown, ws, unit, stage])
  /** The owner opens or closes a fold: closed, no return opens it again. */
  const onHand: Place['onFold'] = (name, open) => {
    for (const v of visitsRef.current.values()) if (!open && v.named?.name === name && v.named.open) v.named = null
    if (unit === null && name === stage) arrivalRef.current.visit.named = { name, open }
    onFold(name, open)
  }
  /** `move` is what `go` navigates for; it is forgotten when that leads nowhere, so no later link is taken for it. */
  const tell = (move: Move, go: () => void) => {
    const before = VISIT.get()
    moveRef.current = move
    go()
    if (VISIT.get() === before) moveRef.current = {}
  }
  return { id, arrivalRef, link, onHand, tell, aim: () => { moveRef.current = { kind: 'aim' } } }
}

const dom = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(id) ?? null)
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

/** Back on a Workstream from its Unit `unit`: the scroll `visit` has, and focus on what opened the Unit, else its row. */
function restore(visit: Visit, unit: string, el: HTMLElement | null, focus: boolean): void {
  if (el !== null) el.scrollTop = visit.top
  if (focus && isShown(el)) focusOn(dom(openerOf(visit, unit).id) ?? dom(unitDomId(unit)) ?? el)
}

const pickIn = (from: { readonly opener: HTMLElement | null } | null): HTMLElement | null => from?.opener ?? null

/** The new content took focus itself (a link to one of its sections). */
const isAimed = (detail: HTMLElement | null): boolean => holds(detail) && active() !== detail

/** Whether the detail keeps its scroll and focus: used in place, the one shown by default becomes the picked one; or new
 * content that took focus itself. */
const staysPut = (picked: boolean, same: boolean, detail: HTMLElement | null): boolean => (same ? picked && holds(detail) : isAimed(detail))

/** `selected`: what the detail shows; `row`: the list row it belongs to; `picked`: the owner chose it. */
export function usePanes(selected: string | null, row: string | null, picked: boolean, { id, arrivalRef }: Pick<ReturnType<typeof useArrival>, 'id' | 'arrivalRef'>) {
  const listRef = useRef<HTMLDivElement | null>(null)
  const detailRef = useRef<HTMLDivElement | null>(null)
  const fromRef = useRef<{ readonly opener: HTMLElement | null; readonly row: string | null } | null>(null)
  const rowRef = useRef(row)
  const shownRef = useRef<string | null>(null)
  useEffect(() => { rowRef.current = row }, [row])
  useEffect(() => {
    const [list, detail] = [listRef.current, detailRef.current]
    const { isNew, left, visit } = arrivalRef.current
    const stays = left !== null || staysPut(picked, shownRef.current === selected, detail)
    shownRef.current = selected
    toTop(detail, stays)
    if (left !== null) restore(visit, left, detail, !rests(list))
    if (!picked || selected === null) return
    // Picked from the detail or a link, it still returns to the row that opened the first one.
    if (isNew) visit.pick = holder(list) ?? pickIn(fromRef.current)
    fromRef.current = { opener: visit.pick, row: rowRef.current }
    if (!stays && !rests(list)) focusOn(detail)
  }, [selected, picked, arrivalRef])
  // Where the detail is now is the place this visit has; one just returned to keeps its own (its content may still load).
  useEffect(() => { if (arrivalRef.current.left === null) arrivalRef.current.visit.top = detailRef.current?.scrollTop ?? 0 }, [id, selected, arrivalRef])
  useEffect(() => {
    const [list, was] = [listRef.current, fromRef.current]
    if (picked || was === null) return
    fromRef.current = null
    // Back from a Unit to the Workstream shown by default: the detail beside the list has it.
    if (list === null || rests(list) || (arrivalRef.current.left !== null && rests(detailRef.current))) return
    list.scrollTop = arrivalRef.current.visit.list
    focusOn(was.opener?.isConnected === true ? was.opener : rowOn(was.row) ?? list)
  }, [picked, arrivalRef])
  const onScroll = () => { if (isShown(listRef.current)) arrivalRef.current.visit.list = listRef.current?.scrollTop ?? 0 }
  const onDetailScroll = () => { if (isShown(detailRef.current)) arrivalRef.current.visit.top = detailRef.current?.scrollTop ?? 0 }
  /** The control of the detail Unit `unit` is being opened with: the one that has focus. */
  const openerFor = (unit: string): Opener => ({ unit, id: holder(detailRef.current)?.id || null })
  return { listRef, detailRef, onScroll, onDetailScroll, openerFor }
}
