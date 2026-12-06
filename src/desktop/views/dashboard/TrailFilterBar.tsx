import type { ChangeEvent, ReactNode } from 'react'
import { Icon } from '../../components/Icons'
import { SIGNAL_PRESETS, TRAIL_PHASE_OPTGROUPS } from '../../pure/constants'
import { phaseDisplayLabel } from '../../pure/formatters'
import { formatDecisionCountMeta, groupRepoFilterOptions } from '../../pure/decisions'

/** Decision Trail filters (repository / workstream / phase selects, preset, keyword, superseded). */
export interface TrailViewFilters {
  repo: string
  workstream: string
  phase: string
  showSup: boolean
  preset: string
  q: string
}

export type TrailFilterKey = 'repo' | 'workstream' | 'phase'

export interface TrailFilterCounts {
  visible: number
  routineHidden: number
  supersededHidden: number
  attnN: number
  scopeN: number
  phaseN: (phase: string) => number
}

export interface TrailFacets {
  repoOpts: string[]
  /** Registered repository slugs: listed first in the Repository filter. */
  registeredRepos: string[]
  workstreamOpts: string[]
  extraPhases: string[]
}

interface TrailFilterBarProps {
  filters: TrailViewFilters
  controlsOff: boolean
  hasData: boolean
  loading: boolean
  counts: TrailFilterCounts
  facets: TrailFacets
  wsOptionLabel: (workstream: string) => string
  onPreset: (preset: string) => void
  onQuery: (q: string) => void
  onFilter: (key: TrailFilterKey, value: string) => void
  onShowSup: (show: boolean) => void
}

// Preset tooltips, worded like the Decision Trail subtitle and the `N routine hidden` count meta.
const SIGNAL_PRESET_HINTS: Readonly<Record<string, string>> = {
  key: 'Key Decisions: hides routine gate ticks (counted as routine hidden).',
  attention: 'Flagged: only decisions that need attention.',
  all: 'All: shows routine gate ticks, folding consecutive same-day runs into expandable groups.'
}

const optionGroup = (label: string, opts: ReactNode[]) => (opts.length ? <optgroup key={label} label={label}>{opts}</optgroup> : null)

// Signal presets, keyword search and the inline count meta; then repository / workstream / phase
// selects and the Show superseded toggle.
export function TrailFilterBar({ filters, controlsOff, hasData, loading, counts, facets, wsOptionLabel, onPreset, onQuery, onFilter, onShowSup }: TrailFilterBarProps) {
  const { preset, q, repo, workstream, phase, showSup } = filters
  const { visible, routineHidden, supersededHidden, attnN, scopeN, phaseN } = counts
  const select = (id: string, key: TrailFilterKey, label: string, children: ReactNode, value: string) => <span key={key} className="fc-trail-sel">
    <label htmlFor={id}>{label}</label>
    <select id={id} className="fc-input" data-filter={key} data-set={String(!!value)} title={key === 'workstream' && value ? value : undefined} disabled={controlsOff} value={value} onChange={(ev: ChangeEvent<HTMLSelectElement>) => onFilter(key, ev?.target?.value)}>
      {children}
    </select>
  </span>
  const opt = (v: string, l: string, extra?: { disabled?: boolean; title?: string }) => <option key={v || '__all'} value={v} {...extra}>{l}</option>
  const repoGroups = groupRepoFilterOptions(facets.repoOpts, facets.registeredRepos)
  const meta = loading ? 'Loading…' : hasData ? formatDecisionCountMeta({ shown: visible, routineHidden: preset === 'key' ? routineHidden : 0, supersededHidden: showSup ? 0 : supersededHidden }) : ''
  const phaseGroups: Array<readonly [string, readonly string[]]> = [...TRAIL_PHASE_OPTGROUPS, ...(facets.extraPhases.length ? [['Other', facets.extraPhases] as const] : [])]
  return <div className="fc-dh-bar fc-trail-bar" role="search" aria-label="Filter decisions" data-disabled={String(controlsOff)}>
    <div key="r1" className="fc-dh-row1">
      <span className="fc-seg" role="group" aria-label="Signal preset">
        {SIGNAL_PRESETS.map(([v, l]) => <button key={v} type="button" data-action="preset" data-value={v} aria-pressed={`${preset === v}`} title={SIGNAL_PRESET_HINTS[v]} disabled={controlsOff} onClick={() => onPreset(v)}>
              {l}
              {v === 'attention' && hasData && attnN > 0 ? <span key="n" className="fc-count" aria-label={`${attnN} flagged`}>{String(attnN)}</span> : null}
            </button>)}
      </span>
      <div className="fc-dh-search">
        <Icon key="i" name="search" size={13} />
        <label key="l" className="fc-trail-sr" htmlFor="fc-dh-q">{'Search decisions'}</label>
        <input key="q" id="fc-dh-q" type="search" className="fc-input" data-filter="q" data-set={String(!!q)} placeholder="Search decision, why, card, PR, sha…" autoComplete="off" spellCheck={false} disabled={controlsOff} value={q} onChange={(ev: ChangeEvent<HTMLInputElement>) => onQuery(ev?.target?.value)} />
        {q ? <button key="x" type="button" data-action="clear-q" aria-label="Clear search" onClick={() => onQuery('')}>
                <Icon name="x" size={11} />
              </button> : null}
      </div>
      <span key="meta" className="fc-dh-meta" aria-live="polite" data-field="shown">{meta}</span>
    </div>
    <div key="r2" className="fc-dh-row2">
      {select('fc-trail-repo', 'repo', 'Repository', [
            opt('', 'All repositories'),
            optionGroup('Registered', repoGroups.registered.map(r => opt(r, r))),
            optionGroup('Other in trail', repoGroups.other.map(r => opt(r, r)))
          ], repo)}
      {select('fc-trail-ws', 'workstream', 'Workstream', [opt('', 'All workstreams'), ...facets.workstreamOpts.map(t => opt(t, wsOptionLabel(t), { title: t }))], workstream)}
      {select('fc-trail-phase', 'phase', 'Phase', [
            opt('', `All phases (${scopeN})`),
            ...phaseGroups.map(([g, ps]) => <optgroup key={g} label={g}>
              {ps.map(p => {
                const n = hasData ? phaseN(p) : 0
                return opt(p, `${phaseDisplayLabel(p)} (${n})`, { disabled: n === 0 && phase !== p })
              })}
            </optgroup>)
          ], phase)}
      <label key="sup" className="fc-chk">
        <input type="checkbox" data-filter="sup" checked={showSup} disabled={controlsOff} onChange={(ev: ChangeEvent<HTMLInputElement>) => onShowSup(!!ev?.target?.checked)} />
        {'Show superseded'}
      </label>
    </div>
  </div>
}
