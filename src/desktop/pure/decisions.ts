import type { DecisionDraft, TrailDecision } from '../types/domain'
import { barrierStr, isPlainRecord, mentionsHoldout, safeEvidence, stripHoldout } from './barrier'
import { DECISION_PRESETS, HUMAN_DECISION_PHASES, TRAIL_LIMIT } from './constants'
import { normalizeWirePhase, phaseDisplayLabel } from './formatters'
import { decisionDraftFor, trailDecisions, trailPath } from './trail'

// --- Log decision form -----------------------------------------------------------------------

const titleCase = (s: string) => s.replace(/\b\w/g, ch => ch.toUpperCase())

/** `[wire value, Title Case label]` per phase a human may log (`build` reads `Build`). */
export const HUMAN_PHASE_OPTIONS: ReadonlyArray<readonly [string, string]> = HUMAN_DECISION_PHASES.map(p => [p, titleCase(phaseDisplayLabel(p))] as const)

const DECISION_PRESET_LABELS: Readonly<Record<string, string>> = {
  approve_design: 'Approve design',
  request_design_revision: 'Request design revision',
  override_gate: 'Override merge gate',
  accept_risk: 'Accept risk',
  start_workstream: 'Start workstream'
}

/** Human-readable decision presets mapped to their canonical `snake_case` wire codes. */
export const decisionPresetOptions = (): Array<{ code: string; label: string }> => DECISION_PRESETS.map(code => ({ code, label: DECISION_PRESET_LABELS[code] ?? code }))

export const isDecisionPreset = (code: unknown) => typeof code === 'string' && DECISION_PRESETS.includes(code)

// Overrides and accepted risks get the amber confirmation surface.
export const isRiskyDecision = (code: unknown) => typeof code === 'string' && (code.trim().startsWith('override_') || code.trim() === 'accept_risk')

const trimmed = (v: unknown) => (typeof v === 'string' ? v.trim() : '')

// `Logging as human · <repository> / <workstream>`: the actor and target scope stay visible while the
// optional context fields are collapsed.
export function decisionAttribution(form: { repo?: unknown; workstream?: unknown }) {
  const scope = [trimmed(form.repo), trimmed(form.workstream)].filter(Boolean).join(' / ')
  return `Logging as human · ${scope || 'no repository or workstream'}`
}

// A new decision starts with no phase so the user picks one; a correction keeps its target's phase
// only when a human may log it.
export function logDecisionDraft(target: TrailDecision | null, workstream: string | null | undefined): DecisionDraft {
  const draft = decisionDraftFor(target, workstream)
  const keep = !!target && HUMAN_DECISION_PHASES.includes(normalizeWirePhase(target.phase))
  return { ...draft, phase: keep ? draft.phase : '' }
}

// --- Decision Trail filter bar ---------------------------------------------------------------

/** Repository filter `<optgroup>`s: registered repositories first, then other slugs in the trail. */
export function groupRepoFilterOptions(options: readonly string[], registered: readonly unknown[]) {
  const reg = new Set(registered)
  return { registered: options.filter(o => reg.has(o)), other: options.filter(o => !reg.has(o)) }
}

const countOrZero = (v: unknown) => (typeof v === 'number' && Number.isSafeInteger(v) && v > 0 ? v : 0)

// `14 shown · 10 routine, 2 superseded hidden`; zero parts are omitted.
export function formatDecisionCountMeta({ shown, routineHidden, supersededHidden }: { shown?: unknown; routineHidden?: unknown; supersededHidden?: unknown } = {}) {
  const hidden = ([[routineHidden, 'routine'], [supersededHidden, 'superseded']] as const)
    .filter(([n]) => countOrZero(n))
    .map(([n, label]) => `${countOrZero(n)} ${label}`)
  return `${countOrZero(shown)} shown${hidden.length ? ` · ${hidden.join(', ')} hidden` : ''}`
}

// --- Server-filtered trail queries -----------------------------------------------------------

/** `GET /trail` filters: trail.ts `trailPath` plus the `repo` and `phase` facets. */
export interface TrailFilterQuery {
  workstream?: string | null | undefined
  repo?: string | null | undefined
  phase?: string | null | undefined
  limit?: number | undefined
  signal?: string | null | undefined
  q?: string | null | undefined
}

// Holdout-mentioning filter values are never sent, so the server cannot act as a search oracle.
const sendable = (v: string | null | undefined) => barrierStr(v) ?? ''

const facetParam = (key: string, v: string | null | undefined) => (sendable(v) ? [`${key}=${encodeURIComponent(sendable(v))}`] : [])

/** `trailPath` with `repo` and `phase` appended; without them (and for safe values) it is exactly `trailPath`'s. */
export function trailFilterPath({ workstream, repo, phase, limit, signal, q }: TrailFilterQuery = {}) {
  const base = trailPath({ workstream: sendable(workstream), limit, signal, q: sendable(q) })
  return [base, ...facetParam('repo', repo), ...facetParam('phase', phase)].join('&')
}

/** Decision Trail view state that decides which `GET /trail` pages to load. */
export interface TrailPlanInput {
  scoped?: string | null | undefined
  workstream?: string | null | undefined
  repo?: string | null | undefined
  phase?: string | null | undefined
  limit?: number | undefined
  preset?: string | null | undefined
  q?: string | null | undefined
}

// The base page (scoped only by a route workstream) stays the polled source of every facet; any
// preset, search, other workstream, repository or phase filter adds one server-filtered page.
const orBlank = (v: string | null | undefined) => v || ''

function planFilter({ scoped, workstream, repo, phase, q }: TrailPlanInput) {
  return { workstream: orBlank(workstream) || orBlank(scoped), repo: orBlank(repo), phase: orBlank(phase), q: orBlank(q) }
}

export function trailQueryPlan(input: TrailPlanInput = {}) {
  const { scoped, limit = TRAIL_LIMIT } = input
  const signal = orBlank(input.preset) || 'all'
  const filter = planFilter(input)
  const signalOn = signal !== 'all' || [filter.repo, filter.phase, filter.q].some(Boolean) || filter.workstream !== orBlank(scoped)
  return {
    basePath: trailPath({ workstream: scoped, limit }),
    signalOn,
    signalPath: trailFilterPath({ ...filter, limit, signal }),
    // Only set filters join the key (`[preset, 'q', text]`), labelled so distinct tuples never collide.
    signalKey: [signal, ...Object.entries(filter).flatMap(([k, v]) => (v ? [k, v] : []))],
    auditPath: scoped ? `/trail/audit?workstream=${encodeURIComponent(scoped)}` : '/trail/audit'
  }
}

/** Newest-first union of decision pages by id; the first page that carries an id wins. */
export function mergeDecisionPages(pages: ReadonlyArray<readonly TrailDecision[]>): TrailDecision[] {
  const known = new Map<string, TrailDecision>()
  for (const page of pages) for (const d of page) if (d.id && !known.has(d.id)) known.set(d.id, d)
  return trailDecisions({ decisions: [...known.values()] })
}

/** Ledger input with a server-filtered page merged in; `base` itself (same identity) when the page adds no new id. */
export function withFilteredPage(base: readonly TrailDecision[], page: readonly TrailDecision[], pages: ReadonlyArray<readonly TrailDecision[]>): readonly TrailDecision[] {
  const ids = new Set(base.map(d => d.id))
  return page.some(d => d.id && !ids.has(d.id)) ? mergeDecisionPages(pages) : base
}

// --- Evidence inspector ----------------------------------------------------------------------

export interface InspectorRow {
  key: string
  label: string
  value: string
}

const INSPECTOR_META: ReadonlyArray<readonly [keyof TrailDecision, string]> = [
  ['id', 'Decision ID'], ['decision', 'Decision'], ['actor', 'Actor'], ['card_id', 'Card ID'],
  ['repo_slug', 'Repository'], ['workstream', 'Workstream'], ['ts', 'Timestamp'], ['supersedes_id', 'Supersedes']
]

const isBlank = (v: unknown) => v == null || (typeof v === 'string' && !v.trim())

// `safeEvidence` already dropped every holdout-tainted entry, so values render as-is.
const evidenceValue = (v: unknown) => (typeof v === 'object' ? JSON.stringify(v) : String(v))

// Fields view: barrier-safe `evidence.*` first, then the labelled record fields. Empty values are
// omitted and `why` is left to the row itself.
export function inspectorRows(d: TrailDecision): { evidence: InspectorRow[]; meta: InspectorRow[] } {
  const ev = isPlainRecord(d.evidence) ? safeEvidence(d.evidence) : {}
  return {
    evidence: Object.entries(ev).filter(([, v]) => !isBlank(v)).map(([k, v]) => ({ key: `evidence.${k}`, label: `evidence.${k}`, value: evidenceValue(v) })),
    meta: INSPECTOR_META.filter(([k]) => !isBlank(d[k])).map(([k, label]) => ({ key: k, label, value: mentionsHoldout(d[k]) ? '[redacted]' : String(d[k]) }))
  }
}

/** JSON view: the barrier-stripped row with `evidence` scrubbed exactly like the Fields view (`safeEvidence`). */
export const inspectorJson = (d: TrailDecision): string =>
  JSON.stringify(stripHoldout(Object.hasOwn(d, 'evidence') ? { ...d, evidence: isPlainRecord(d.evidence) ? safeEvidence(d.evidence) : {} } : { ...d }), null, 2)
