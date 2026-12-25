// The sidebar's pending questions: every `needs_you` item of the scoped inbox in its one place (`placeAsks`), the one
// open review, `Next` and the reveal of an item from another surface. The open review and what `Next` visited are kept
// per connection, profile and chat scope for as long as the plugin runs (never in storage), so a first view selects nothing and a remounted sidebar
// keeps the owner's choice. Only a deliberate press or a reveal opens, scrolls or focuses.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { RefObject } from 'react'
import { useActionExecutor } from '../../api/actions'
import type { Disclosure, Go, RailFocus } from '../../api/host'
import { inLane } from '../../api/lanes'
import { getOrCreate } from '../../api/registry'
import { useEffect, useRef, useState } from '../../api/runtime'
import { scopeOf } from '../../api/scope'
import { isDone } from '../../components/DoneSection'
import { nextAsk, placeAsks } from '../../pure/cards'
import type { Place } from '../../pure/cards'
import type { InboxItemV2, InboxResponse, TaxonomyResponse, WorkstreamSummaryV2 } from '../../types/api.generated'
import type { ShowUnit } from '../inbox/InboxItem'
import { headId } from '../inbox/RejectionChoice'
import { doneId, framingStepsOf } from './railData'

/** The open review (with the slot it was opened in), what `Next` visited and where it stands. */
interface Cycle { readonly open: readonly [string, string] | null; readonly at: string | null; readonly visited: ReadonlySet<string> }
const START: Cycle = { open: null, at: null, visited: new Set() }

const cycles = new WeakMap<object, Map<string, Cycle>>()

function useCycle(ctx: PluginContext, scope: string) {
  const [, bump] = useState(0)
  const kept = getOrCreate(cycles, scopeOf(ctx), () => new Map<string, Cycle>())
  const set = (next: Cycle) => {
    kept.set(scope, next)
    bump(n => n + 1)
  }
  return [kept.get(scope) ?? START, set] as const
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

/** A row that a refresh moved to another place while it held the focus takes it back, without scrolling; the focus of
 * a row that left the list goes nowhere. */
function useKeptFocus() {
  const heldRef = useRef<{ readonly id: string; readonly row: Element } | null>(null)
  useEffect(() => {
    const held = heldRef.current
    const doc = globalThis.document
    if (held === null || held.row.isConnected || (doc.activeElement !== null && doc.activeElement !== doc.body)) return
    heldRef.current = null
    doc.getElementById(headId(held.id))?.focus({ preventScroll: true })
  })
  return (id: string | null, row: Element | null) => { heldRef.current = id === null || row === null ? null : { id, row } }
}

const placeOf = (ws: WorkstreamSummaryV2): Place => ({
  workstream: ws.workstream, units: [...ws.units.filter(u => !isDone(u)), ...ws.units.filter(isDone)].map(u => u.key),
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

/** The workstream and unit a slot names, when it is inside a workstream on show. */
const insideOf = (slot: string | undefined): { ws: string; unit: string | null } | null => {
  const [at, ws, unit] = slot === undefined ? [] : JSON.parse(slot) as string[]
  return ws === undefined || at === 'away' || at === 'repo' ? null : { ws, unit: unit ?? null }
}

/** Where every pending question sits now, and the display order of those that still ask. */
function layoutOf({ box, shown }: PendingInput, open: Cycle['open'], asking: (items: readonly InboxItemV2[]) => InboxItemV2[]) {
  const keptIn = insideOf(open?.[1])?.ws ?? null
  const places = shown(keptIn)
  const items = inLane(box?.items ?? [], 'needs_you')
  const placed = placeAsks(items, places.map(placeOf), open)
  return { keptIn, places, items, placed, slots: new Map([...placed].flatMap(([at, rows]) => rows.map(i => [i.id, at] as const))),
    order: asking([...placed.values()].flat()) }
}

/** The pending questions of one scope and the ways to move among them. */
export function usePending(input: PendingInput) {
  const { ctx, disclosure, reveal } = input
  const executor = useActionExecutor(ctx)
  const [cycle, setCycle] = useCycle(ctx, input.scope)
  const [going, setGoing] = useState<(Go & { readonly id: string }) | null>(null)
  const layout = layoutOf(input, cycle.open, items => executor.pending(items))
  const { slots, places, order } = layout
  const revealed = reveal !== null && slots.has(reveal.itemId) ? reveal : null
  const openId = revealed === null ? cycle.open?.[0] ?? null : revealed.itemId
  const refs = useConsumeReveal(reveal === null ? null : reveal.at, revealed !== null, input.absent, input.onRevealed)
  /** Make it the open review, opening only what hides it: its workstream and, for a done unit, the Done group (never the
   * unit's spine). */
  const visit = (id: string, visited: ReadonlySet<string> = cycle.visited) => {
    const inside = insideOf(slots.get(id))
    if (inside !== null) disclosure.set(inside.ws, true)
    if (inside !== null && places.some(w => w.workstream === inside.ws && w.units.some(u => u.key === inside.unit && isDone(u)))) disclosure.set(doneId(inside.ws), true)
    setCycle({ open: [id, slots.get(id) ?? ''], at: id, visited: new Set([...visited, id]) })
  }
  const go = (id: string, visited?: ReadonlySet<string>) => {
    visit(id, visited)
    setGoing({ id, block: 'start' })
  }
  const next = () => {
    const id = nextAsk(order.map(i => i.id), cycle.visited, cycle.at)
    if (id !== null) go(id, cycle.visited.has(id) ? new Set() : cycle.visited)
  }
  const toggle = (id: string) => {
    if (openId !== id) return visit(id)
    setCycle({ ...cycle, open: null })
    return setGoing({ id })
  }
  useForgotten(input.box, layout.items, cycle, setCycle)
  useRevealVisit(revealed, visit)
  return { ...layout, openId, going, revealed, uncovered: revealed === null ? null : insideOf(slots.get(revealed.itemId)), refs, toggle, next, go, keepFocus: useKeptFocus() }
}

/** A question a served list no longer holds is forgotten: should it be asked again, it is new (closed, unvisited). */
function useForgotten(box: InboxResponse | undefined, items: readonly InboxItemV2[], cycle: Cycle, set: (c: Cycle) => void): void {
  useEffect(() => {
    const left = new Set([...cycle.visited].filter(id => items.some(i => i.id === id)))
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
export const asksOf = (asks: Asks, workstream: string, unit: { key: string; need?: { item_id: string } | null }): readonly InboxItemV2[] =>
  asks.pending.items.filter(i => (i.workstream === workstream && i.unit_key === unit.key) || i.id === unit.need?.item_id)

/** How many questions still ask inside a folded workstream, or (with `units`) under those of its units. */
export const waitingIn = ({ pending }: Asks, workstream: string, units: readonly string[] | null = null): number =>
  pending.order.filter(i => {
    const inside = insideOf(pending.slots.get(i.id))
    return inside?.ws === workstream && (units === null || (inside.unit !== null && units.includes(inside.unit)))
  }).length
