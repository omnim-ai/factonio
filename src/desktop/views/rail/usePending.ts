// The sidebar's pending questions: every listed `needs_you` item of the scoped inbox in its one place (`placeAsks`), the one
// open review, `Next` and the reveal of an item from another surface. The open review and what `Next` visited are kept
// per connection, profile and chat scope for as long as the plugin runs (never in storage), so a first view selects nothing and a remounted sidebar
// keeps the owner's choice. Only a deliberate press or a reveal opens, scrolls or focuses.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { RefObject } from 'react'
import { useActionExecutor } from '../../api/actions'
import { useAskedDrafts } from '../../api/carried'
import { spendGo } from '../../api/host'
import type { Disclosure, Go, RailFocus } from '../../api/host'
import { getOrCreate } from '../../api/registry'
import { useEffect, useRef, useState } from '../../api/runtime'
import { scopeOf } from '../../api/scope'
import { focusIsFree } from '../../components/actionParts'
import { isDone } from '../../components/DoneSection'
import { nextAsk, placeAsks, slot } from '../../pure/cards'
import type { Place } from '../../pure/cards'
import { groupBy } from '../../pure/formatters'
import type { InboxItemV2, InboxResponse, TaxonomyResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import type { ShowUnit } from '../inbox/InboxItem'
import { headId } from '../inbox/RejectionChoice'
import { doneId, framingStepsOf } from './railData'

/** The open review (with the slot it was opened in; `early`: before its unit was done), what `Next` visited, where it
 * stands and the last display order (`trail`) that held that place. */
interface Cycle { readonly open: readonly [string, string] | null; readonly early: boolean; readonly at: string | null; readonly visited: ReadonlySet<string>; readonly trail: readonly string[] }
const START: Cycle = { open: null, early: false, at: null, visited: new Set(), trail: [] }

const cycles = new WeakMap<object, Map<string, Cycle>>()

function useCycle(ctx: PluginContext, scope: string) {
  const [, bump] = useState(0)
  const kept = getOrCreate(cycles, scopeOf(ctx), () => new Map<string, Cycle>())
  const set = (next: Cycle) => {
    kept.set(scope, next)
    bump(n => n + 1)
  }
  /** Keep where `Next` stands in the display `ids`; nothing on show depends on it, so nothing renders for it. */
  const follow = (ids: readonly string[]) => {
    const now = kept.get(scope)
    if (now?.at != null && ids.includes(now.at)) kept.set(scope, { ...now, trail: ids })
  }
  return [kept.get(scope) ?? START, set, follow] as const
}

export interface RevealRefs { readonly row: RefObject<HTMLLIElement | null>; readonly head: RefObject<HTMLButtonElement | null> }

/**
 * Real DOM focus inside the revealed row: kept when one of its controls already holds it (its own effect focused it),
 * else moved to the row's head (a disabled or missing action control cannot take it), so a reveal never leaves focus
 * outside the item.
 */
export function focusInside(row: { contains?: (other: Node | null) => boolean } | null, head: { focus?: () => void } | null, active: Node | null | undefined): void {
  if (typeof row?.contains !== 'function' || row.contains(active ?? null)) return
  head?.focus?.()
}

/**
 * Consume a reveal once its item is listed (so rendered in its place, opened, scrolled and focused by its own effects,
 * real focus then checked inside its row) or confirmed absent; a stale list without the item keeps it pending. Consumed
 * a task later, after those effects ran (effect order across components is not relied upon).
 */
function useConsumeReveal(at: number | null, found: boolean, absent: number | null, onRevealed: () => void): RevealRefs {
  const consumeRef = useRef(onRevealed)
  const row = useRef<HTMLLIElement | null>(null)
  const head = useRef<HTMLButtonElement | null>(null)
  useEffect(() => { consumeRef.current = onRevealed })
  useEffect(() => {
    if (at === null || !(found || absent === at)) return undefined
    const t = setTimeout(() => {
      if (found) focusInside(row.current, head.current, globalThis.document?.activeElement)
      consumeRef.current()
    }, 0)
    return () => { clearTimeout(t) }
  }, [at, found, absent])
  return { row, head }
}

const readAll = (el: Element | null, names: readonly string[]) => names.map(a => el?.getAttribute(a) ?? null)

/** What tells one control of a row from its others, whichever element shows it: its own names and those of the action or
 * option it belongs to (every open form has a `Confirm`). */
const nameOf = (el: Element): string => JSON.stringify([el.tagName, el.id, ...readAll(el, ['data-action', 'data-part', 'name', 'aria-label', 'aria-controls', 'href']),
  ...readAll(el.closest('.fc2-act'), ['data-kind', 'aria-label']), el.closest('[data-option]')?.getAttribute('data-option')])

/** The one control of `row` named as `was`; null when none or several are, so a sibling is never taken for it. */
function sameIn(row: Element | null | undefined, was: Element): HTMLElement | null {
  const name = nameOf(was)
  const same = [...row?.getElementsByTagName(was.tagName) ?? []].filter(el => nameOf(el) === name)
  return same.length === 1 ? same[0] as HTMLElement : null
}

/** Focus the control of `row`, one of the plugin's own elements, that `was` was in the row `from`, with its selection.
 * False when that is not certain or it cannot take the focus. */
function refocusAs(row: Element | null | undefined, from: Element, was: HTMLElement): boolean {
  const now = sameIn(from, was) === was ? sameIn(row, was) : null
  now?.focus({ preventScroll: true })
  if (now instanceof HTMLTextAreaElement || now instanceof HTMLInputElement) {
    const { selectionStart, selectionEnd, selectionDirection } = was as HTMLTextAreaElement
    now.setSelectionRange(selectionStart, selectionEnd, selectionDirection)
  }
  return now !== null && now === now.ownerDocument.activeElement
}

function questionResult(row: Element | null | undefined) {
  const result = '[data-part="question-result"]'
  return [...row?.getElementsByTagName('div') ?? []].find(el => el.matches(result))
}

/** A row that a refresh moved to another place while it held the focus takes it back, on the same control (else the
 * result of the answer it was in, else its head), without scrolling; when its row leaves, focus goes to the pending count. */
function useKeptFocus() {
  const heldRef = useRef<{ readonly id: string; readonly row: Element; readonly el: HTMLElement; readonly result: boolean } | null>(null)
  useEffect(() => {
    const held = heldRef.current
    const doc = globalThis.document
    if (held === null || held.row.isConnected || !focusIsFree()) return
    heldRef.current = null
    const head = doc.getElementById(headId(held.id))
    const row = head?.closest('.fc2-item')
    if (!refocusAs(row, held.row, held.el)) {
      const target = (held.result ? questionResult(row) : null) ?? head ?? doc.getElementById('fc2-needs-h')
      target?.focus({ preventScroll: true })
    }
  })
  return (id: string | null, el: HTMLElement | null) => {
    const row = el?.closest('.fc2-item')
    heldRef.current = id === null || el === null || row == null ? null : { id, row, el, result: !!el.closest('[data-part="question-result"]') }
  }
}

/** The workstream and unit a slot names, when it is inside a workstream on show. */
interface Inside { readonly ws: string; readonly unit: string | null }
const insideOf = (slot: string | undefined): Inside | null => {
  const [at, ws, unit] = slot === undefined ? [] : JSON.parse(slot) as string[]
  return ws === undefined || at === 'away' || at === 'repo' ? null : { ws, unit: unit ?? null }
}

/** Whether a unit of `workstream` sits under `Done · N`: once done, except the one whose open review began before that
 * (`held`): it stays where it is until the owner closes it. */
export const inDone = (held: Inside | null, workstream: string) => (u: { readonly key: string; readonly activity?: unknown }): boolean =>
  isDone(u) && !(held?.ws === workstream && held.unit === u.key)

const placeOf = (held: Inside | null) => (ws: WorkstreamSummaryV2): Place => ({
  workstream: ws.workstream, units: [false, true].flatMap(done => ws.units.filter(u => inDone(held, ws.workstream)(u) === done)).map(u => u.key),
  stages: new Map((framingStepsOf(ws) ?? []).flatMap(s => (s.need == null ? [] : [[s.need.item_id, s.phase] as const]))),
})

interface PendingInput {
  ctx: PluginContext
  /** One key per chat, and one for every chat. */
  scope: string
  box: InboxResponse | undefined
  /** The workstreams on show, in display order: those the filter lists, and `keptIn`, where the open review sits. */
  shown: (keptIn: string | null) => readonly WorkstreamSummaryV2[]
  disclosure: Disclosure
  reveal: RailFocus | null
  absent: number | null
  onRevealed: () => void
}

/** Where every question on show sits now (a recorded one while its row has a receipt to show), and the display order of
 * those that still ask. Each index is built here, once; rows only look up. */
function layoutOf({ box, shown }: PendingInput, { open, early }: Pick<Cycle, 'open' | 'early'>, executor: ReturnType<typeof useActionExecutor>) {
  const inside = insideOf(open?.[1])
  const held = early ? inside : null
  const keptIn = inside?.ws ?? null
  const places = shown(keptIn)
  const items = executor.listed(box?.items ?? [])
  const placed = placeAsks(items, places.map(placeOf(held)), open)
  const slots = new Map([...placed].flatMap(([at, rows]) => rows.map(i => [i.id, at] as const)))
  const order = executor.pending([...placed.values()].flat())
  return { keptIn, held, places, items, placed, slots, order,
    byId: new Map(items.map(i => [i.id, i])),
    /** By the unit each is about, wherever it sits. */
    byUnit: groupBy(items, i => slot('unit', i.workstream ?? '', i.unit_key ?? '')),
    waitingAt: groupBy(order, i => slots.get(i.id)),
    waitingUnder: groupBy(order, i => insideOf(slots.get(i.id))?.ws) }
}

type Layout = ReturnType<typeof layoutOf>

/** Where question `id` sits: its unit, if any, and whether that is under `Done · N`. */
function seatOf({ slots, places, held }: Layout, id: string) {
  const inside = insideOf(slots.get(id))
  const unit = places.find(w => w.workstream === inside?.ws)?.units.find(u => u.key === inside?.unit)
  return { inside, done: inside !== null && unit !== undefined && inDone(held, inside.ws)(unit) }
}

/** Open only what hides question `id`: its workstream and, for a done unit, the Done group (never the unit's spine). */
function uncover(layout: Layout, id: string, disclosure: Disclosure): void {
  const { inside, done } = seatOf(layout, id)
  if (inside !== null) disclosure.set(inside.ws, true)
  if (inside !== null && done) disclosure.set(doneId(inside.ws), true)
}

/** The one deliberate move under way. The row it names honours it as it renders; one that no row took is dropped, so a
 * fold opened later keeps its own focus. */
function useGoing() {
  const [going, setGoing] = useState<(Go & { readonly id: string }) | null>(null)
  useEffect(() => {
    if (going === null) return undefined
    const t = setTimeout(() => { spendGo(going) }, 0)
    return () => { clearTimeout(t) }
  }, [going])
  return [going, setGoing] as const
}

/** The pending questions of one scope and the ways to move among them. */
export function usePending(input: PendingInput) {
  const { ctx, disclosure, reveal } = input
  const executor = useActionExecutor(ctx)
  const [cycle, setCycle, follow] = useCycle(ctx, input.scope)
  const [going, setGoing] = useGoing()
  const layout = layoutOf(input, cycle, executor)
  const { slots, order } = layout
  const revealed = reveal !== null && slots.has(reveal.itemId) ? reveal : null
  const openId = revealed === null ? cycle.open?.[0] ?? null : revealed.itemId
  const refs = useConsumeReveal(reveal === null ? null : reveal.at, revealed !== null, input.absent, input.onRevealed)
  /** Make it the open review, where it sits now. */
  const visit = (id: string, visited: ReadonlySet<string> = cycle.visited) => {
    uncover(layout, id, disclosure)
    setCycle({ ...cycle, open: [id, slots.get(id) ?? ''], early: !seatOf(layout, id).done, at: id, visited: new Set([...visited, id]) })
  }
  const go = (id: string, visited?: ReadonlySet<string>) => {
    visit(id, visited)
    setGoing({ id, block: 'start' })
  }
  const next = () => {
    const id = nextAsk(order.map(i => i.id), cycle.visited, cycle.at, cycle.trail)
    if (id !== null) go(id, cycle.visited.has(id) ? new Set() : cycle.visited)
  }
  const toggle = (id: string) => {
    if (openId !== id) return visit(id)
    // Closed, it goes where it belongs now, which may be behind a fold its open review never was.
    uncover(layoutOf(input, START, executor), id, disclosure)
    setCycle({ ...cycle, open: null })
    return setGoing({ id })
  }
  useForgotten(input.box, layout.byId, cycle, setCycle)
  useAskedDrafts(ctx, input.scope, input.box?.items)
  useRevealVisit(revealed, visit)
  useEffect(() => { follow([...slots.keys()]) })
  return { ...layout, openId, going, revealed, uncovered: revealed === null ? null : insideOf(slots.get(revealed.itemId)), refs, toggle, next, go, keepFocus: useKeptFocus() }
}

/** A question a served list no longer holds is forgotten: should it be asked again, it is new (closed, unvisited). */
function useForgotten(box: InboxResponse | undefined, items: ReadonlyMap<string, InboxItemV2>, cycle: Cycle, set: (c: Cycle) => void): void {
  useEffect(() => {
    const left = new Set([...cycle.visited].filter(id => items.has(id)))
    if (box === undefined || left.size === cycle.visited.size) return
    set({ ...cycle, open: cycle.open !== null && left.has(cycle.open[0]) ? cycle.open : null, visited: left })
  })
}

/** A revealed item becomes the open review and `Next`'s place, once per reveal. */
function useRevealVisit(revealed: RailFocus | null, visit: (id: string) => void): void {
  const visitRef = useRef(visit)
  useEffect(() => { visitRef.current = visit })
  const id = revealed?.itemId ?? null
  const at = revealed?.at ?? null
  useEffect(() => { if (id !== null && at !== null) visitRef.current(id) }, [id, at])
}

export type Pending = ReturnType<typeof usePending>

/** What the rail's rows need of the pending questions, wherever they sit. */
export interface Asks { readonly ctx: PluginContext; readonly taxonomy: TaxonomyResponse | null; readonly pending: Pending; readonly onShowUnit: ShowUnit }

/** The pending questions of one unit, joined on workstream and unit key, plus the one its served need names. */
export function asksOf({ pending }: Asks, workstream: string, unit: { key: string; need?: { item_id: string } | null }): readonly InboxItemV2[] {
  const own = pending.byUnit.get(slot('unit', workstream, unit.key)) ?? []
  const named = pending.byId.get(unit.need?.item_id ?? '')
  return named === undefined || own.includes(named) ? own : [...own, named]
}

/** How many questions still ask inside a folded workstream, or (with `units`) under those of its units. */
export const waitingIn = ({ pending }: Asks, workstream: string, units: readonly string[] | null = null): number =>
  (units === null ? pending.waitingUnder.get(workstream)?.length ?? 0 : units.reduce((n, u) => n + (pending.waitingAt.get(slot('unit', workstream, u))?.length ?? 0), 0))
