import type { LocalVerification } from '../types/domain'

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
