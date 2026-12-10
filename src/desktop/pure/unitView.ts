// Formatting for the rail's Signal Spine over served fields: the newest round, cards grouped by phase, `n/m`
// tallies and phase words. Presentation only: eligibility, status and the featured stage are always served.
import { groupBy } from './formatters'

/** The newest served round (rounds are served oldest first), else null. */
export function lastRound<R>(rounds: readonly R[]): R | null {
  return rounds.at(-1) ?? null
}

/** Served cards grouped by phase for layout, phases in first-seen order (an absent phase groups as ''). */
export function byPhase<C extends { readonly phase: string | null }>(cards: readonly C[]): [string, C[]][] {
  return [...groupBy(cards, c => c.phase ?? '')]
}

/** A served row in the `pass` state. */
export function isPass(row: { readonly state: string }): boolean {
  return row.state === 'pass'
}

/** `n/m`: how many of the served `rows` `done` counts, over all of them. */
export function tally<T>(rows: readonly T[], done: (row: T) => boolean): string {
  let n = 0
  for (const row of rows) if (done(row)) n += 1
  return `${n}/${rows.length}`
}

const capital = (word: string): string => word.charAt(0).toUpperCase() + word.slice(1)

/** A card phase as words: the served `card_phases` label, else the code without `verify-`, title-cased. */
export function phaseWord(code: string, labels: readonly { readonly code: string; readonly label: string }[] | undefined): string {
  for (const entry of labels ?? []) if (entry.code === code) return entry.label
  return code.replace(/^verify-/, '').split(/[-_]/).map(capital).join(' ')
}
