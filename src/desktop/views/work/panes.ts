// Where focus and scroll go between the two panes of `Work`. A row picked in a visible list keeps focus and its place, and
// only the detail starts from its top; when the list is hidden (one column) or the pick came from elsewhere, the detail
// takes focus. Going back returns to the row, at the place the list had. Going from a Unit back to its Workstream returns
// to the control that opened it, at the place that Workstream's detail had. Back and Forward return to the place the visit
// was left at (`visits.ts`), with focus on the Unit just left, else the section its link named, else the detail. All of it
// is one `Pending` move, which waits for the content it needs.
import { spendGo } from '../../api/host'
import { useEffect } from '../../api/runtime'
import { RETRY_STAGE } from '../../api/routes'
import { Pending, active } from './pending'
import { openerOf } from './visits'
import type { Arrival, Opener, Visited } from './visits'

const holds = (el: HTMLElement | null): boolean => typeof el?.contains === 'function' && el.contains(active())
const isShown = (el: HTMLElement | null): boolean => typeof el?.getClientRects === 'function' && el.getClientRects().length > 0

function hold(el: HTMLElement | null): void {
  try { el?.focus?.({ preventScroll: true }) } catch { /* focus is best-effort */ }
}
function reach(el: HTMLElement | null, block: ScrollLogicalPosition = 'nearest'): void {
  try { el?.scrollIntoView?.({ block }) } catch { /* so is its place */ }
}
/** What in `pane`, always one of the view's own two, matches `selector`. */
const within = (pane: HTMLElement, selector: string): HTMLElement[] => [...pane.getElementsByTagName('*')].filter(e => e.matches(selector)) as HTMLElement[]
export const focusOn = (el: HTMLElement | null): void => { reach(el); hold(el) }

/** Focus is in `el`, and `el` is on screen. */
const rests = (el: HTMLElement | null): boolean => holds(el) && isShown(el)

/** The DOM id of the list row `id`. */
export const rowDomId = (id: string): string => `fc2-wrow-${encodeURIComponent(id)}`
/** The DOM id of the Unit row `key` in its Workstream's detail. */
export const unitDomId = (key: string): string => `fc2-wunit-${encodeURIComponent(key)}`

export type Selection = { readonly item: string } | { readonly ws: string; readonly unit: string | null } | null

/** The control Unit `unit` is being opened with: the one that has focus. */
export const openerFor = (unit: string): Opener => ({ unit, id: active()?.id || null })

/** What opened the Unit `left`, while it still opens it, else its row. */
function openerIn(detail: HTMLElement, { visit, left }: Arrival): HTMLElement | null {
  if (left === null) return null
  const all = within(detail, '[data-action="open-unit"]').filter(e => e.closest<HTMLElement>('[data-unit]')?.dataset['unit'] === left)
  const { id } = openerOf(visit, left)
  return all.find(e => e.id !== '' && e.id === id) ?? all.find(e => e.id === unitDomId(left) || e.id === '') ?? null
}

/** The sections a link can name (`stage`, `section`), by the name they have on the page. */
const SECTIONS: ReadonlyMap<string | null, string> = new Map([['define', 'define'], ['design', 'design'], [RETRY_STAGE, 'retry-assessment'], ['specialist_reviews', 'specialist-reviews']])
/** The one a route leads to: its `section`, else, when that is not here, its `stage`'s. */
const sectionIn = (detail: HTMLElement, { section, stage }: Pick<Arrival, 'section' | 'stage'>): HTMLElement | null =>
  [section, stage].flatMap(name => (SECTIONS.has(name) ? within(detail, `[data-section="${SECTIONS.get(name) ?? ''}"]`) : []))[0] ?? null

/** The reads a pane is drawn from (`ids`, as in `Read`): whether all have answered, and whether none is under way or failed. */
export interface Reads { readonly ids: readonly string[]; readonly isDrawn: boolean; readonly isRest: boolean }

/** Part of `pane` still loads, or could not. */
const waits = (pane: HTMLElement): boolean => within(pane, '.fc2-state:is([data-state="loading"], [data-state="error"])').length > 0

interface Now {
  /** The list row what was `selected` belongs to. */
  readonly rowOf: (selected: string | null) => string | null
  readonly list: Reads
  readonly detail: Reads
}
interface Shown extends Now {
  readonly selected: string | null
  /** Whether the owner chose it. */
  readonly picked: boolean
  /** Beside the detail too, a return moves the list to where the visit had it. */
  readonly movesList: boolean
}

type Notes = Pick<Visited, 'reveal' | 'note'>

/** The list row that led to a detail: its control, and what it selected. */
interface From { readonly opener: HTMLElement | null; readonly selected: string | null }
/** What is left to do in the list: its scroll, then the row gone back to; or the row at `index` once more are read. */
type ListPart = { readonly top: number; readonly from: From | null } | { readonly index: number }
/** What is left to do in the detail: its scroll (null: where the section is), and focus; `orStay`: focus stays where it is
 * when the section is not here. */
interface DetailPart { readonly top: number | null; readonly focus: boolean; readonly orStay: boolean }
interface Todo { list: ListPart | null; detail: DetailPart | null }

const rowOn = (id: string | null): HTMLElement | null => (id === null ? null : globalThis.document?.getElementById?.(rowDomId(id)) ?? null)

const rowAt = (el: HTMLElement, index: number): HTMLElement | null => within(el, '[data-week] [data-row]')[index] ?? null

/** The list at `top`, then at the row gone back to, else on the list; until its rows are read a list shown alone holds the focus. */
function placeList(el: HTMLElement, { top, from }: { readonly top: number; readonly from: From | null }, { rowOf }: Now, { isDrawn, isAlone }: { isDrawn: boolean; isAlone: boolean }): void {
  el.scrollTop = top
  if (from === null) return
  if (isDrawn) focusOn(from.opener?.isConnected === true ? from.opener : rowOn(rowOf(from.selected)) ?? el)
  else if (isAlone && !holds(el)) hold(el)
}

/** The Unit just left has its row on no part of the page, and the fold that holds it may still open. */
const isHidden = ({ left, visit, isNew, isOver }: Arrival, unit: HTMLElement | null): boolean =>
  unit === null && left !== null && !isOver && (isNew || visit.ahead?.unit === left)

/** `el` in view in `pane`; one taller than the pane by its start, which `nearest` would leave for its end. */
function show(el: HTMLElement | null, pane: HTMLElement): void {
  if (el === null || el.offsetHeight <= pane.clientHeight) { reach(el); return }
  const [{ top }, box] = [el.getBoundingClientRect(), pane.getBoundingClientRect()]
  if (top < box.top - 1 || top >= box.bottom) reach(el, 'start')
}

/** `target` in view, when it is what is `isSought`, not the place; focus on it, else on the detail, unless `orStay`. */
function toTarget(el: HTMLElement, target: HTMLElement | null, { isSought, focus, orStay }: { isSought: boolean } & Pick<DetailPart, 'focus' | 'orStay'>): void {
  if (isSought) show(target, el)
  if (!focus || (target === null && orStay)) return
  hold(target)
  if (target === null || active() !== target) hold(el)
}

/** The detail at its place, once drawn with focus on the Unit just left, else the section named, else the detail. False: more
 * is to come. */
function placeDetail(el: HTMLElement, { top, focus, orStay }: DetailPart, of: Arrival, { detail, reveal }: Now & Notes): boolean {
  if (top !== null) el.scrollTop = top
  const unit = detail.isDrawn ? openerIn(el, of) : null
  if (!detail.isDrawn) {
    if (!holds(el)) toTarget(el, null, { isSought: false, focus, orStay })
  } else if (isHidden(of, unit)) reveal()
  else {
    toTarget(el, unit ?? sectionIn(el, of), { isSought: unit !== null || top === null, focus, orStay })
    return true
  }
  return false
}

/** A link back from a Unit to its Workstream. */
const isCrumb = ({ isNew, left }: Arrival): boolean => isNew && left !== null

/** Whether the detail keeps its scroll and focus: used in place, the one shown by default becomes the picked one; or new
 * content that took focus itself (a link to one of its sections). */
const staysPut = (picked: boolean, same: boolean, detail: HTMLElement | null): boolean => (same ? picked && holds(detail) : holds(detail) && active() !== detail)

type Before = Pick<Shown, 'selected' | 'picked'> | null
const isSameShown = (was: Before, now: Pick<Shown, 'selected' | 'picked'>): boolean => was?.selected === now.selected && was.picked === now.picked

/** Another connection or profile came in front while the owner is elsewhere, as in a chat. */
const isFromElsewhere = ({ isSwitch }: Arrival): boolean => isSwitch && active() !== globalThis.document?.body

interface Way { readonly of: Arrival; readonly todo: Todo; readonly move: Pending }

const UNREAD: Reads = { ids: [], isDrawn: false, isRest: false }
const NOTHING: Shown & Notes = { selected: null, picked: false, movesList: false, rowOf: () => null, list: UNREAD, detail: UNREAD, reveal: () => undefined, note: () => undefined }

/** Both panes, and the one move of them that is pending. */
class Panes {
  readonly listRef: { current: HTMLDivElement | null } = { current: null }
  readonly detailRef: { current: HTMLDivElement | null } = { current: null }
  private now: Shown & Notes = NOTHING
  private way: Way | null = null
  private from: From | null = null
  private was: Before = null
  /** Focus stays where it is (`isFromElsewhere`). */
  private isAway = false
  /** The detail may take the focus it `wants`. */
  private isFree(wants: boolean): boolean { return wants && !this.isAway && !rests(this.listRef.current) }

  show(now: Shown & Notes): void { this.now = now }
  run(): void { this.way?.move.run() }
  stop(): void { this.way?.move.stop() }

  /** Moves both panes to where `arrival` leads. */
  arrive(arrival: Arrival): void {
    const { now, was } = this
    this.isAway = isFromElsewhere(arrival)
    const under = this.under(arrival)
    const isReturn = arrival.isReturn && under?.detail !== null
    const isBack = isReturn || isCrumb(arrival)
    const list = under === undefined ? this.listPart(arrival, isReturn) : under.list
    if (isReturn || !isSameShown(was, now)) this.pick(arrival)
    if (!isBack) this.open(arrival, was)
    this.was = { selected: now.selected, picked: now.picked }
    this.start(arrival, { list: this.isInDetail(arrival, list) ? null : list, detail: this.detailPart(arrival, isBack) })
  }

  /** Once more rows are read, focus goes to the one at `index`. */
  toRow(of: Arrival, index: number): void { this.start(of, { list: { index }, detail: null }) }

  /** What a scroll leaves a pane at is the visit's place, unless a move to that place is still under way. */
  scrolled(of: Arrival, key: 'top' | 'list'): void {
    const [el, way] = [(key === 'top' ? this.detailRef : this.listRef).current, this.way]
    if (el === null || way?.of !== of || !isShown(el)) return
    if (way.move.scrolled(el)) this.now.note({ [key]: el.scrollTop })
  }

  /** What this same visit had still to do, before its default detail was known: nothing once the owner acted. */
  private under({ visit }: Arrival): Todo | undefined {
    const { way } = this
    if (way?.of.visit.key !== visit.key || way.of.visit.id !== visit.id) return undefined
    return way.move.isGiven ? { list: null, detail: null } : way.todo
  }

  private detailPart({ visit, left, link }: Arrival, isBack: boolean): DetailPart | null {
    if (isBack) return { top: visit.top, focus: this.isFree(left !== null || this.now.picked || visit.inDetail), orStay: false }
    if (link === null || ![link.section, link.stage].some(name => SECTIONS.has(name))) return null
    // One of the four stages is no place to go by itself.
    return { top: null, focus: true, orStay: link.stage !== null && !SECTIONS.has(link.stage) }
  }

  private listPart({ visit }: Arrival, isReturn: boolean): ListPart | null {
    const from = this.now.picked ? null : this.from
    if (from !== null && !rests(this.listRef.current)) return { top: visit.list, from }
    return isReturn && (this.was === null || this.now.movesList) ? { top: visit.list, from: null } : null
  }

  /** Back from a Unit to the Workstream shown by default, or to where the detail had it: the detail beside the list has the focus. */
  private isInDetail({ left, visit }: Arrival, part: ListPart | null): boolean {
    return (left !== null || visit.inDetail) && isShown(this.detailRef.current) && part !== null && 'from' in part && part.from !== null
  }

  /** What the detail was picked with. Picked from the detail or a link, it still returns to the row that opened the first one. */
  private pick({ isNew, visit }: Arrival): void {
    const { now, from } = this
    this.from = null
    if (!now.picked || now.selected === null) return
    const opener = !isNew ? visit.pick : holds(this.listRef.current) ? active() as HTMLElement : from?.opener ?? null
    now.note({ pick: opener })
    this.from = { opener, selected: now.selected }
  }

  /** Another detail starts at its top; where a new one is now is the place its visit has. */
  private open({ isNew }: Arrival, was: Before): void {
    const [detail, { now }] = [this.detailRef.current, this]
    if (!isSameShown(was, now) && !staysPut(now.picked, was?.selected === now.selected, detail)) {
      if (detail !== null) detail.scrollTop = 0
      if (this.isFree(now.picked)) focusOn(detail)
    }
    if (isNew) now.note({ top: detail?.scrollTop ?? 0 })
  }

  private start(of: Arrival, todo: Todo): void {
    this.stop()
    const panes = [this.listRef.current, this.detailRef.current].filter(el => el !== null)
    this.way = { of, todo, move: new Pending(panes, of.link, isOurs => this.step(of, todo, isOurs), retry => this.awaits(todo, retry)) }
  }

  /** `retry` is of a read that a pane still to be moved is drawn from; one that names none is of the pane it is in. */
  private awaits(todo: Todo, retry: HTMLElement): boolean {
    const ids = retry.dataset['reads']?.split(' ')
    const isOf = (pane: HTMLElement | null, reads: Reads): boolean => ids?.some(id => reads.ids.includes(id)) ?? pane?.contains(retry) === true
    return (todo.list !== null && isOf(this.listRef.current, this.now.list)) || (todo.detail !== null && isOf(this.detailRef.current, this.now.detail))
  }

  private step(of: Arrival, todo: Todo, isOurs: boolean): boolean {
    if (todo.list !== null && this.stepList(todo.list, isOurs)) todo.list = null
    if (todo.detail !== null && this.stepDetail(of, todo.detail, isOurs)) todo.detail = null
    return todo.list === null && todo.detail === null
  }

  /** False, here and below: more is to come. */
  private stepList(part: ListPart, isOurs: boolean): boolean {
    const [el, now] = [this.listRef.current, this.now]
    if (el === null || !isShown(el)) return true
    const isDrawn = now.list.isDrawn && !waits(el)
    const isDone = isDrawn && now.list.isRest
    if (!isOurs) { if (isDone) now.note({ list: el.scrollTop }) }
    else if ('top' in part) placeList(el, part, now, { isDrawn, isAlone: !isShown(this.detailRef.current) })
    else if (isDone) focusOn(rowAt(el, part.index))
    return isDone
  }

  private stepDetail(of: Arrival, part: DetailPart, isOurs: boolean): boolean {
    const [el, now] = [this.detailRef.current, this.now]
    if (el === null || !isShown(el)) return true
    const isPlaced = isOurs ? placeDetail(el, part, of, now) : now.detail.isDrawn
    if (!isPlaced || !now.detail.isRest || waits(el)) return false
    // Given up, or led to a section: where the detail is now is its place.
    if (!isOurs || part.top === null) now.note({ top: el.scrollTop })
    if (of.link !== null) spendGo(of.link)
    return true
  }
}
export const newPanes = (): Panes => new Panes()

export function usePanes(shown: Shown, { arrival, reveal, note }: Pick<Visited, 'arrival'> & Notes, panes: Panes): void {
  const { selected, picked } = shown
  useEffect(() => { panes.show({ ...shown, reveal, note }) })
  useEffect(() => { panes.arrive(arrival) }, [panes, selected, picked, arrival])
  useEffect(() => { panes.run() })
  useEffect(() => () => { panes.stop() }, [panes])
}
