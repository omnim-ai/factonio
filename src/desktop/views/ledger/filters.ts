// Ledger route state (`?tab=ledger&preset=…&q=…&repo=…&repo_scope=…&since=…&until=…&workstream=…`) and the
// `GET /v2/trail` query it maps to. Pure: no I/O, no React.
import { LEDGER_PRESETS } from '../../api/routes'
import type { Route, RouteParams } from '../../api/routes'
import type { TrailQuery } from '../../api/v2'

export type LedgerPreset = (typeof LEDGER_PRESETS)[number]

export const DEFAULT_PRESET: LedgerPreset = 'human'

/** The preset segments, in prototype order (`overrides` reads "Overrides & escapes"). */
export const PRESET_OPTIONS: readonly { value: LedgerPreset; label: string }[] = [
  { value: 'mine', label: 'Mine' }, { value: 'human', label: 'Human' }, { value: 'merges', label: 'Merges' },
  { value: 'overrides', label: 'Overrides & escapes' }, { value: 'flagged', label: 'Flagged' }, { value: 'all', label: 'All' },
]

/** The preset segments with the served `audit_count` in the `Flagged` count slot (none when not served). */
export const presetOptions = (auditCount: number | null): readonly { value: LedgerPreset; label: string; count?: number }[] =>
  (auditCount === null ? PRESET_OPTIONS : PRESET_OPTIONS.map(o => (o.value === 'flagged' ? { ...o, count: auditCount } : o)))

/** The `<select>` value of "Other repositories" (`repo_scope=other`); never a repo slug (slugs have no `~`). */
export const OTHER_REPOS = '~other'

export interface LedgerFilters {
  readonly preset: LedgerPreset
  readonly q: string
  /** A registered repo slug, `OTHER_REPOS`, or '' for every repository. */
  readonly repo: string
  readonly since: string
  readonly until: string
  /** '' when the Ledger is not scoped to one workstream. */
  readonly workstream: string
}

type RouteSlice = Pick<Route, 'preset' | 'q' | 'repo' | 'repo_scope' | 'since' | 'until' | 'workstream'>

const DAY_RE = /^\d{4}-\d{2}-\d{2}$/

const day = (v: string | null): string => (v !== null && DAY_RE.test(v) ? v : '')

const repoOf = (route: RouteSlice): string => {
  if (route.repo_scope === 'other') return OTHER_REPOS
  return (route.repo ?? '').trim()
}

/** The filters a `/factonio?tab=ledger…` location names; anything invalid reads as its default. */
export function filtersFromRoute(route: RouteSlice): LedgerFilters {
  return {
    preset: route.preset ?? DEFAULT_PRESET,
    q: (route.q ?? '').trim(),
    repo: repoOf(route),
    since: day(route.since),
    until: day(route.until),
    workstream: (route.workstream ?? '').trim(),
  }
}

/** The documented `GET /v2/trail` parameters of `filters` (blanks are dropped by the client). */
export function trailQuery(filters: LedgerFilters): TrailQuery {
  const other = filters.repo === OTHER_REPOS
  return {
    preset: filters.preset,
    q: filters.q,
    repo: other ? '' : filters.repo,
    repo_scope: other ? 'other' : '',
    since: filters.since,
    until: filters.until,
    workstream: filters.workstream,
  }
}

/** The `/factonio` route of `filters` on the Ledger tab. */
export function ledgerRoute(filters: LedgerFilters): RouteParams {
  return { tab: 'ledger', ...trailQuery(filters) }
}

export const presetLabel = (preset: LedgerPreset): string => PRESET_OPTIONS.find(p => p.value === preset)?.label ?? preset
