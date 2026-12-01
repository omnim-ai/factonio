import type { RebuildCellView, Repo, RepoDefaults } from '../types/domain'
import { posInt } from './cards'
import { RIGOR_HINT } from './constants'
import { formatRebuildCommand } from './rebuildCmd'

/** Repositories table grammar: `set` renders a solid override pill, `inherit` quiet borderless text. */
export type InheritSource = 'set' | 'inherit'

export interface RetriesView {
  text: string
  source: InheritSource
}

const retriesText = (n: unknown) => (posInt(n) ? String(n) : '—')

// The backend always stores a per-repository retry limit, so one equal to the global default reads
// as inherited; a missing or malformed limit falls back to the global default, also inherited.
export function retriesView(repo: Pick<Repo, 'max_fix_rounds'>, defaults: RepoDefaults | null | undefined): RetriesView {
  const own = repo.max_fix_rounds
  const global = defaults?.max_fix_rounds
  if (!posInt(own)) return { text: retriesText(global), source: 'inherit' }
  return { text: retriesText(own), source: own === global ? 'inherit' : 'set' }
}

// Effective Design provider `off`: `set` when this repository chose it, `inherit` from the global
// default; null while Design runs.
export function designOffSource(repo: Pick<Repo, 'design_provider' | 'effective_design_provider'>, defaults: RepoDefaults | null | undefined): InheritSource | null {
  const provider = repo.effective_design_provider ?? defaults?.design_provider
  if (provider !== 'off') return null
  return repo.design_provider ? 'set' : 'inherit'
}

// `Rebuild` cell: the shell-quoted command, or a quiet `—` when unset, omitted or malformed.
export function rebuildCommandView(repo: Pick<Repo, 'generated_rebuild_command'>): RebuildCellView {
  const text = formatRebuildCommand(repo.generated_rebuild_command)
  if (!text) return { configured: false, text: '—', title: 'No generated rebuild command configured' }
  return { configured: true, text, title: `Generated rebuild command (run without a shell): ${text}` }
}

// Rigor field hint for the effective rigor; the select's `Inherit (…)` option already says where
// an inherited value comes from.
export function rigorFieldHint(draft: { default_rigor?: string | null }, defaults: RepoDefaults | null | undefined) {
  const effective = draft.default_rigor || defaults?.default_rigor || 'standard'
  return RIGOR_HINT[effective] || `Rigor ${effective}.`
}

// A horizontally scrolled table has more columns to the right (1px slack for subpixel layout).
export const hasMoreRight = (scrollLeft: number, clientWidth: number, scrollWidth: number) => scrollLeft + clientWidth < scrollWidth - 1
