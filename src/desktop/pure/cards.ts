// Where each pending question sits in the sidebar and which one `Next` visits (presentation only).
import { groupBy } from './formatters'

export interface Ask { readonly id: string; readonly kind: string; readonly workstream: string | null; readonly unit_key: string | null; readonly repo: string | null }
/** A listed Workstream: its Unit keys in display order and, by question id, the stage a served step names. */
export interface Place { readonly workstream: string; readonly units: readonly string[]; readonly stages: ReadonlyMap<string, string> }
export const slot = (...parts: readonly string[]): string => JSON.stringify(parts)
const slotsOf = (p: Place) => [...['define', 'design', 'workstream'].map(at => slot(at, p.workstream)), ...p.units.map(u => slot('unit', p.workstream, u))]
const STAGE_OF = new Map([['plan_decision', 'define'], ['approve_design', 'design']])  // when no served step names the question
function slotOf(a: Ask, place: Place | undefined, fixed: ReadonlySet<string>): string {
  if (a.repo && (a.kind === 'approve_harness' || !a.workstream)) return slot('repo', a.repo)
  if (place === undefined) return a.workstream ? slot('away', a.workstream) : slot('unlinked')
  return a.unit_key !== null && fixed.has(slot('unit', place.workstream, a.unit_key)) ? slot('unit', place.workstream, a.unit_key) : slot(place.stages.get(a.id) ?? STAGE_OF.get(a.kind) ?? 'workstream', place.workstream)
}
/** Every question once, by slot in display order (listed Workstreams, then the rest). `held`, an open review's `[id, slot]`, stays put while its slot can show. */
export function placeAsks<T extends Ask>(asks: readonly T[], places: readonly Place[], held: readonly [string, string] | null): ReadonlyMap<string, readonly T[]> {
  const [fixed, listed] = [new Set(places.flatMap(slotsOf)), new Map(places.map(p => [p.workstream, p]))] as const
  const kept = held !== null && (fixed.has(held[1]) || /^\["(away|repo|unlinked)"/.test(held[1])) ? held : null
  const bySlot = groupBy(new Map(asks.map(a => [a.id, a])).values(), a => (kept !== null && kept[0] === a.id ? kept[1] : slotOf(a, listed.get(a.workstream ?? ''), fixed)))
  return new Map([...[...fixed].map(s => [s, bySlot.get(s) ?? []] as const), ...bySlot])
}
/** The first question of `order` after `at` not yet `visited`, else (all visited) simply the next one, wrapping. An `at` that no longer asks stands before what followed it in `trail`, the last display that held it. */
export function nextAsk(order: readonly string[], visited: ReadonlySet<string>, at: string | null, trail: readonly string[] = []): string | null {
  const from = order.includes(at ?? '') ? order.indexOf(at ?? '') + 1 : Math.max(0, order.indexOf(trail.slice(trail.indexOf(at ?? '') + 1).find(id => order.includes(id)) ?? ''))
  return [...order.slice(from), ...order.slice(0, from)].find(id => !visited.has(id)) ?? order[from] ?? order[0] ?? null
}
