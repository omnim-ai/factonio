/** The card fields `latestCard` orders by. */
export interface Card {
  id: string
  created_at?: number | null
}

export const posInt = (n: unknown): n is number => typeof n === 'number' && Number.isInteger(n) && n > 0

// Newest card of a phase: highest created_at, ties broken deterministically by id.
export function latestCard(cs: readonly Card[]): Card | null {
  let best: Card | null = null
  for (const c of cs) {
    if (!best) { best = c; continue }
    const d = (c.created_at ?? 0) - (best.created_at ?? 0)
    if (d > 0 || (d === 0 && String(c.id ?? '') > String(best.id ?? ''))) best = c
  }
  return best
}
