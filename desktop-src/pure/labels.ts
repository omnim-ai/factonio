import type { LocalVerification, TrailDecision, TrailFilters, TrailFold } from '../types/domain'
import { mentionsHoldout } from './barrier'
import { decisionMatchesQuery, foldText, humanDecision, trailFilterPredicate } from './trail'

// Snapshot source codes in prose (DESIGN.md Feature Word List): `panel_consensus` -> `panel consensus`.
// Non-strings and blanks fail closed to `unknown`, matching the trend source bucket.
export function humanizeSnapshotSource(source: unknown): string {
  if (typeof source !== 'string') return 'unknown'
  return source.replace(/[_\s]+/g, ' ').trim() || 'unknown'
}

/** One PublishModal local-verification pill. */
export interface VerificationBadge {
  key: string
  text: string
}

const CHECK_BADGES: readonly VerificationBadge[] = [{ key: 'code', text: 'Code Check' }, { key: 'behavior', text: 'Behavior Check' }]

// Passing local verification as separate pills: Code Check and Behavior Check, plus the
// Verification Panel when one ran. Anything not verified yields no pills (nothing passed).
export function splitVerificationBadges(v: LocalVerification | null | undefined): VerificationBadge[] {
  if (!v || v.verified !== true) return []
  const badges = CHECK_BADGES.map(b => ({ ...b }))
  return v.mode === 'panel' ? [...badges, { key: 'panel', text: 'Verification Panel' }] : badges
}

// Glossary titles for canonical Decision Trail codes (DESIGN.md Feature Word List). The wire code
// stays `pr_gate`; only the visible title says Merge Gate. Layered over trail.ts `humanDecision`.
const GLOSSARY_TITLES: Readonly<Record<string, string>> = { pr_gate: 'Merge Gate check' }

export function decisionTitle(code: unknown): string {
  const key = String(code)
  return Object.hasOwn(GLOSSARY_TITLES, key) ? GLOSSARY_TITLES[key]! : humanDecision(code)
}

// Fold caption noun: the decision title without its trailing ` check` (`pr_gate` -> `Merge Gate`).
export const routineFoldLabel = (code: unknown) => decisionTitle(code).replace(/ check$/, '')

/** `foldText` with the routine caption in glossary terms: `4 routine Merge Gate checks`. */
export function routineFoldText(f: TrailFold) {
  return { ...foldText(f), lead: `${f.count} routine ${routineFoldLabel(f.decision)} checks` }
}

// Trail search over every canonical field plus the visible glossary title, so `merge gate` finds
// pr_gate rows. Holdout-mentioning needles or titles never match.
export function matchesTrailQuery(d: TrailDecision | null | undefined, q: unknown): boolean {
  if (decisionMatchesQuery(d, q)) return true
  // Nullish / blank queries already matched above.
  const needle = String(q).trim().toLowerCase()
  if (!d || mentionsHoldout(needle)) return false
  const title = decisionTitle(d.decision)
  return !mentionsHoldout(title) && title.toLowerCase().includes(needle)
}

/** `trailFilterPredicate` whose free-text query also matches glossary titles (`matchesTrailQuery`). */
export function trailRowPredicate(supersededIds: ReadonlySet<unknown>, auditIds: ReadonlySet<unknown> | null | undefined): (d: TrailDecision, f: TrailFilters) => boolean {
  const base = trailFilterPredicate(supersededIds, auditIds)
  return (d, f) => base(d, { ...f, q: '' }) && matchesTrailQuery(d, f.q)
}
