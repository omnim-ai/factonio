// What each visit of `Work` keeps, by the browser's history entry: one Workstream or Unit can be visited many times. A link
// begins a new visit from where the page was; Back and Forward show a visit as it was left: its folds, its place in both
// panes, and the search and pages of All. Without the Navigation API what the detail shows stands for the visit.
import { VISIT, historyEntry } from '../../api/host'
import { boundedSet, getOrCreate } from '../../api/registry'
import { useEffect, useMemo, useState, useValue } from '../../api/runtime'
import type { Keep } from '../../components/Disclosure'
import type { WorkAllResponse } from '../../types/api.generated'

/** What a detail keeps, and how the page came to it. */
export interface Place extends Keep {
  /** The Unit just left, whose row a Workstream shows; `isOver`: even in a fold closed by hand. */
  readonly left: string | null
  readonly isOver: boolean
  /** The section the link just followed names: it takes focus, once. */
  readonly link: Link | null
  /** The next move leads to a part of the detail, not back to where the owner was. */
  readonly aim: () => void
}
export interface Link { readonly section: string }

/** The rows of All as last read, and the filters they are of. */
export interface ShownAll { readonly sig: string; readonly data: WorkAllResponse }
/** All's own state: the search as typed and as asked for, how many pages of which filters, and what they showed. */
export interface AllPlace {
  readonly typed: string
  readonly asked: string
  readonly pages: { readonly sig: string; readonly count: number; readonly run: number }
  readonly shown: ShownAll | null
  /** The status filter All was left with. */
  readonly status: string | null
}

/** By what shows them (a detail, the list, a card), then by name. Maps: a name from the route is never a property name. */
type Folds = ReadonlyMap<string, ReadonlyMap<string, boolean>>
const LIST = 'list'

/** The control (its mark, `panes.ts`) Unit `unit` was opened with. */
export interface Opener { readonly unit: string; readonly mark: string | null }

interface Visit {
  /** Its history entry's id (another one at the same place is a new link) and place. */
  readonly id: string
  readonly key: string
  /** The scroll of its detail, and of the list. */
  top: number
  list: number
  /** The control of the detail that had focus last: its mark (`panes.ts`). */
  held: string | null
  /** The control of the list its selection was picked with. */
  pick: HTMLElement | null
  /** Of a Unit: the visit (its key) of its Workstream it was opened from. */
  readonly from: string | null
  /** The Unit this visit came back from, and the one opened from it last. */
  readonly back: Opener | null
  ahead: Opener | null
  folds: Folds
  all: AllPlace
}

type Noted = Pick<Visit, 'top' | 'list' | 'held' | 'pick' | 'folds' | 'all'>

/** How the page got to its route: `isNew`, by a link; `isReturn`, by Back or Forward from another visit; `left`, the Unit just
 * left when this is its Workstream and nothing in it was aimed at. */
export interface Arrival {
  readonly isNew: boolean
  readonly isReturn: boolean
  readonly left: string | null
  /** The scroll the detail had, whatever it is moved to while its content is drawn. */
  readonly top: number
  readonly visit: Visit
  readonly ws: string | null
  readonly unit: string | null
  readonly link: Link | null
  /** The row of `left` is still to be shown; in a fold closed by hand once nothing else can take the focus. */
  isShowing: boolean
  isOver: boolean
}

/** The page's own next move, told before it is made. */
interface Move { readonly kind?: 'aim' | 'filter'; readonly opener?: Opener; readonly clear?: boolean }
interface Store { readonly visits: Map<string, Visit>; last: Arrival; move: Move }
interface At { readonly id: string; readonly shown: string; readonly ws: string | null; readonly unit: string | null; readonly stage: string | null }

const ALL: AllPlace = { typed: '', asked: '', pages: { sig: '', count: 1, run: 0 }, shown: null, status: null }
const BLANK: Visit = { id: '', key: '', top: 0, list: 0, held: null, pick: null, from: null, back: null, ahead: null, folds: new Map(), all: ALL }
const nowhere = (): Arrival => ({ isNew: true, isReturn: false, left: null, top: 0, visit: { ...BLANK }, ws: null, unit: null, link: null, isShowing: false, isOver: false })

/** The most visits kept, above the 50 entries a browser's history holds; the one unused longest goes first. */
const VISITS = 200

type Where = Pick<Arrival, 'ws' | 'unit'>
const isSameWs = (was: Where, { ws }: Where): boolean => ws !== null && was.ws === ws
/** The Unit left when `at` is its Workstream. */
const unitLeft = (was: Where, at: Where): string | null => (isSameWs(was, at) && at.unit === null ? was.unit : null)
export const openerOf = (visit: Pick<Visit, 'ahead' | 'back'> | undefined, unit: string): Opener => [visit?.ahead, visit?.back].find(o => o?.unit === unit) ?? { unit, mark: null }

/** What a link away from `was` opens, when that is a Unit of its Workstream; what was opened from there before is dropped. */
const opened = (was: Arrival, at: Where, by: Opener | undefined): Opener | null =>
  (isSameWs(was, at) && was.unit === null && at.unit !== null ? { unit: at.unit, mark: by?.unit === at.unit ? by.mark : null } : null)

const withFold = (folds: Folds, scope: string, name: string, open: boolean): Folds => new Map(folds).set(scope, new Map(folds.get(scope)).set(name, open))

/** The search as it stands is asked for: its visit was left, or nothing more is being typed. */
export const settled = (all: AllPlace): AllPlace => ({ ...all, asked: all.typed })

const foldsWith = (folds: Folds, scope: string, own: ReadonlyMap<string, boolean> | undefined): Folds => (own === undefined ? folds : new Map(folds).set(scope, own))
const withSection = (folds: Folds, { unit, stage, shown }: At): Folds => (unit !== null || stage === null ? folds : withFold(folds, shown, stage, true))

/** The visit Unit `was` was opened from; of a Workstream, itself. */
const openedFrom = (was: Arrival): string | null => (was.unit === null ? was.visit.key : was.visit.from)

/** The visit a link begins: the list and the folds are as the page has them. */
function followed({ last: was, visits }: Store, at: At, key: string): Visit {
  const known = visits.get(key) ?? { ...BLANK, pick: was.visit.pick }
  const isSame = isSameWs(was, at)
  const from = isSame ? (at.unit === null ? known.from : openedFrom(was)) : null
  return { ...known, id: at.id, key, from, list: was.visit.list, all: settled(was.visit.all), folds: was.visit.folds }
}

/** A Workstream returned to from its Unit `left` by a link takes over what the visit that Unit was opened from had. */
function returned(visit: Visit, { last: was, visits }: Store, { shown }: At, left: string): Visit {
  const opener = visits.get(openedFrom(was) ?? '')
  return { ...visit, top: opener?.top ?? 0, back: openerOf(opener, left), folds: foldsWith(visit.folds, shown, opener?.folds.get(shown)) }
}

function linked(store: Store, at: At, key: string): Visit {
  const visit = followed(store, at, key)
  const left = unitLeft(store.last, at)
  const now = left === null ? visit : returned(visit, store, at, left)
  return { ...now, folds: withSection(now.folds, at) }
}

/** The page's own filter begins a visit that has all the one before had. */
const filtered = ({ last: { visit }, move }: Store, id: string, key: string): Visit =>
  ({ ...visit, id, key, ahead: null, all: move.clear === true ? { ...visit.all, typed: '', asked: '' } : settled(visit.all) })

type Came = Pick<Arrival, 'isNew' | 'isReturn' | 'left' | 'visit' | 'link'>

const byLink = (store: Store, at: At, key: string): Came => {
  const isFilter = store.move.kind === 'filter'
  const link = isFilter || at.stage === null ? null : { section: at.stage }
  const left = link !== null || store.move.kind === 'aim' ? null : unitLeft(store.last, at)
  return { isNew: true, isReturn: false, left, visit: isFilter ? filtered(store, at.id, key) : linked(store, at, key), link }
}

const byReturn = ({ last, move }: Store, at: At, known: Visit): Came =>
  ({ isNew: false, isReturn: last.visit.key !== known.key, left: move.kind === 'aim' ? null : unitLeft(last, at), visit: { ...known, all: settled(known.all) }, link: null })

/** Tells a link from a return, once per visit. Changes nothing: `settle` does, once the page shows it. */
function arrive(store: Store, at: At): Arrival {
  const now = historyEntry()
  if (now !== null && now.id !== at.id) return store.last // The page has moved on: its next render has this entry.
  const key = now?.key ?? at.shown
  const known = now === null ? undefined : store.visits.get(key)
  const came = known?.id === at.id ? byReturn(store, at, known) : byLink(store, at, key)
  return { ...came, top: came.visit.top, ws: at.ws, unit: at.unit, isShowing: came.left !== null, isOver: false }
}

function settle(store: Store, arrival: Arrival): void {
  const { last: was, move, visits } = store
  if (arrival === was) return
  const before = visits.get(was.visit.key)
  if (arrival.isNew && before !== undefined && was.visit.key !== arrival.visit.key) before.ahead = opened(was, arrival, move.opener)
  boundedSet(visits, arrival.visit.key, arrival.visit, VISITS)
  store.last = arrival
  store.move = {}
}

const stores = new WeakMap<object, Store>()
/** Kept while another tab of the page is shown; a link back begins anew. */
function openStore(ctx: object): Store {
  const store = getOrCreate(stores, ctx, () => ({ visits: new Map(), last: nowhere(), move: {} }))
  store.last = nowhere()
  store.move = {}
  return store
}

/** The visit shown, and what it keeps; `shown`: what the detail shows. */
export function useVisit(ctx: object, { shown, ws, unit, stage }: Omit<At, 'id'>) {
  const [store] = useState(() => openStore(ctx))
  const [, setDrawn] = useState(0)
  const id = useValue(VISIT)
  const arrival = useMemo(() => arrive(store, { id, shown, ws, unit, stage }), [store, id, shown, ws, unit, stage])
  useEffect(() => { settle(store, arrival) }, [store, arrival])
  const redraw = () => setDrawn(n => n + 1)
  const { visit } = arrival
  const note = (change: Partial<Noted>) => { Object.assign(visit, change) }
  const keepOf = (scope: string): Keep => ({
    fold: name => visit.folds.get(scope)?.get(name),
    onFold: (name, open) => {
      note({ folds: withFold(visit.folds, scope, name, open) })
      if (scope === shown) Object.assign(arrival, { isShowing: false })
      redraw()
    },
    within: inner => keepOf(inner),
  })
  /** `move` is what `go` navigates for; it is forgotten when that leads nowhere, so no later link is taken for it. */
  const tell = (move: Move, go: () => void) => {
    const before = VISIT.get()
    Object.assign(store, { move })
    go()
    if (VISIT.get() === before) Object.assign(store, { move: {} })
  }
  const place: Place = { ...keepOf(shown), left: arrival.isShowing ? arrival.left : null, isOver: arrival.isOver, link: arrival.link, aim: () => { Object.assign(store, { move: { kind: 'aim' } }) } }
  return {
    arrival, place, list: keepOf(LIST), all: visit.all, tell,
    /** The row of the Unit just left is on no part of the page: the fold that holds it opens. */
    reveal: () => { Object.assign(arrival, { isOver: true }); redraw() },
    setAll: (next: (all: AllPlace) => AllPlace) => { note({ all: next(visit.all) }); redraw() },
    /** What the visit is left with, as it changes; nothing drawn depends on it. */
    note,
  }
}
export type Visited = ReturnType<typeof useVisit>
