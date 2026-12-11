// The Ledger composer's draft, its required-field checks and the `POST /v2/trail/decisions` body. Pure.
import type { EvidenceDraftResponse, EvidenceDraftRowV2, LedgerItem, TaxonomyPhase } from '../../types/api.generated'

/** `evidence` / `finding-note`: opened from a flagged row's finding line and mounted inside that row. */
export type ComposerMode = 'note' | 'override' | 'evidence' | 'finding-note'
export type DecisionKind = 'note' | 'correction' | 'override'

export const isAnchored = (mode: ComposerMode): boolean => mode === 'evidence' || mode === 'finding-note'

/**
 * Where a drafted row came from, as served by `POST /v2/trail/evidence-draft`, and its drafter: `deterministic` or
 * `model:<model_short>` of the response that proposed it (a retry never relabels rows it did not propose).
 */
export type Provenance = Pick<EvidenceDraftRowV2, 'source' | 'ref' | 'quote' | 'confidence'> & { readonly drafter: string }

/** `edited`: the owner changed a drafted row; a later draft keeps it like the owner's own rows. */
export interface EvidenceRow { readonly key: string; readonly value: string; readonly prov?: Provenance; readonly edited?: boolean }

/** What the last applied draft did: rows it added, and proposed keys skipped because the owner's rows already hold them. */
export interface DraftApplied { readonly added: number; readonly kept: readonly string[] }

export interface Draft {
  readonly kind: DecisionKind
  readonly why: string
  readonly phase: string
  /** The owner picked the phase: a late taxonomy never replaces it with the row's default. */
  readonly phaseTouched: boolean
  /** Override only: `accept_risk` or `override_<row canonical_code>`. */
  readonly decision: string
  readonly evidence: readonly EvidenceRow[]
  /** Override only: the explicit acknowledgement. */
  readonly ack: boolean
  readonly applied: DraftApplied | null
}

/** The last post's body signature and `idempotency_key`: a retry of the same body reuses the key. */
export interface PostAttempt { readonly sig: string; readonly key: string }

export type DraftErrors = Partial<Record<'why' | 'phase' | 'decision' | 'evidence' | 'ack', string>>

export const ACCEPT_RISK = 'accept_risk'

export const WHY_MAX = 4000

/** The override codes on offer: the row's own `override_<canonical_code>` (from a row), then `accept_risk`. */
export const overrideCodes = (target: Pick<LedgerItem, 'canonical_code'> | null): string[] =>
  target === null ? [ACCEPT_RISK] : [`override_${target.canonical_code}`, ACCEPT_RISK]

/** The row's own phase when the taxonomy lists it, else none (the owner picks one). */
export const defaultPhase = (target: Pick<LedgerItem, 'phase'> | null, phases: readonly TaxonomyPhase[]): string =>
  target?.phase != null && phases.some(p => p.code === target.phase) ? target.phase : ''

/** An untouched phase the taxonomy does not list takes the row's default (the taxonomy may load after opening). */
export function withDefaultPhase(draft: Draft, target: Pick<LedgerItem, 'phase'> | null, phases: readonly TaxonomyPhase[]): Draft {
  if (draft.phaseTouched || phases.some(p => p.code === draft.phase)) return draft
  const phase = defaultPhase(target, phases)
  return phase === draft.phase ? draft : { ...draft, phase }
}

const KINDS: Readonly<Record<ComposerMode, DecisionKind>> = { note: 'correction', override: 'override', evidence: 'correction', 'finding-note': 'note' }

/** Opened from a row, "Add note or correction" starts as a correction superseding that row. */
export function newDraft(mode: ComposerMode, target: LedgerItem | null, phases: readonly TaxonomyPhase[]): Draft {
  return {
    kind: target === null && mode === 'note' ? 'note' : KINDS[mode],
    why: '',
    phase: defaultPhase(target, phases),
    phaseTouched: false,
    decision: mode === 'override' ? overrideCodes(target)[0] ?? ACCEPT_RISK : '',
    evidence: mode === 'override' || mode === 'evidence' ? [{ key: '', value: '' }] : [],
    ack: false,
    applied: null,
  }
}

/**
 * `draft` with a served evidence draft applied: the owner's rows (typed or edited) stay, blank and untouched drafted
 * rows go, and the drafted rows follow with their provenance, except a key an owner row already holds: the owner's
 * value wins. An empty Text takes the drafted one. A draft without rows changes nothing.
 */
export function applyEvidenceDraft(draft: Draft, res: Pick<EvidenceDraftResponse, 'draft' | 'model'>): Draft {
  if (res.draft.evidence.length === 0) return draft
  const own = draft.evidence.filter(r => !blank(r) && (r.prov === undefined || r.edited === true))
  const owned = new Set(own.map(r => r.key.trim()).filter(k => k !== ''))
  const taken = new Set(owned)
  const kept: string[] = []
  const drafted: EvidenceRow[] = []
  const drafter = res.model === null ? 'deterministic' : `model:${res.model.model_short}`
  for (const { key, value, ...prov } of res.draft.evidence) {
    const k = key.trim()
    if (taken.has(k)) { if (owned.has(k) && !kept.includes(k)) kept.push(k); continue }
    taken.add(k)
    drafted.push({ key, value, prov: { ...prov, drafter } })
  }
  return {
    ...draft,
    evidence: [...own, ...drafted],
    why: draft.why.trim() === '' ? res.draft.why : draft.why,
    applied: { added: drafted.length, kept },
  }
}

/** The first trimmed key two evidence rows share, else null: a body keeps one value per key. */
export function duplicateKey(rows: readonly EvidenceRow[]): string | null {
  const seen = new Set<string>()
  for (const r of rows) {
    const k = r.key.trim()
    if (k === '') continue
    if (seen.has(k)) return k
    seen.add(k)
  }
  return null
}

const filled = (r: EvidenceRow) => r.key.trim() !== '' && r.value.trim() !== ''
const blank = (r: EvidenceRow) => r.key.trim() === '' && r.value.trim() === ''

/** Where a composer was opened: one kept draft per row, or per header workstream scope, per mode. */
export const draftKey = (mode: ComposerMode, target: Pick<LedgerItem, 'id'> | null, scope: string): string =>
  `${target === null ? `header:${scope}` : `row:${target.id}`}:${mode}`

/** The owner changed something worth keeping: any text, evidence, acknowledgement or a field off its default. */
export const isDirty = (draft: Draft, base: Draft): boolean =>
  draft.why.trim() !== '' || !draft.evidence.every(blank) || draft.ack !== base.ack
  || draft.kind !== base.kind || draft.phase !== base.phase || draft.decision !== base.decision

function evidenceError(draft: Draft): string | undefined {
  if (draft.evidence.some(r => !filled(r) && !blank(r))) return 'Each evidence row needs both a key and a value.'
  const dup = duplicateKey(draft.evidence)
  if (dup !== null) return `Two evidence rows use the key ${dup}. Keep one.`
  if (draft.kind === 'override' && !draft.evidence.some(filled)) return 'An override needs at least one evidence row.'
  return undefined
}

/** Required-field errors of `draft` (empty when it can be sent); the server still validates everything. */
export function draftErrors(draft: Draft, phases: readonly TaxonomyPhase[]): DraftErrors {
  const errors: DraftErrors = {}
  if (draft.why.trim() === '') errors.why = draft.kind === 'override' ? 'Reason is required.' : 'Text is required.'
  else if (draft.why.length > WHY_MAX) errors.why = `Keep it to ${WHY_MAX} characters.`
  if (!phases.some(p => p.code === draft.phase)) errors.phase = 'Choose a phase.'
  const evidence = evidenceError(draft)
  if (evidence !== undefined) errors.evidence = evidence
  if (draft.kind === 'override') {
    if (draft.decision === '') errors.decision = 'Choose what this override records.'
    if (!draft.ack) errors.ack = 'Confirm that you accept the risk.'
  }
  return errors
}

/** Context a row hands its note, correction or override; `scope` is the `?workstream=` scope the composer opened in. */
function context(target: LedgerItem | null, scope: string): Record<string, string> {
  const out: Record<string, string> = {}
  const workstream = target === null ? scope : target.workstream ?? ''
  if (workstream !== '') out['workstream'] = workstream
  if (target?.card_id) out['card_id'] = target.card_id
  if (target?.repo && target.repo_registered) out['repo'] = target.repo
  return out
}

/**
 * `evidence.drafted_with` from the drafters of the surviving drafted rows, else null: their distinct models in row
 * order (a deterministic row never hides a model one), or `deterministic` when no model drafted any of them.
 */
export function draftedWith(rows: readonly EvidenceRow[]): string | null {
  const drafters = [...new Set(rows.flatMap(r => (r.prov === undefined ? [] : [r.prov.drafter])))]
  const models = drafters.filter(d => d !== 'deterministic')
  if (models.length > 0) return models.join(',')
  return drafters.length > 0 ? 'deterministic' : null
}

/** The `POST /v2/trail/decisions` body without its `idempotency_key`. */
export function decisionBody(draft: Draft, target: LedgerItem | null, scope: string): Record<string, unknown> {
  const body: Record<string, unknown> = { kind: draft.kind, why: draft.why.trim(), phase: draft.phase, ...context(target, scope) }
  if (draft.kind === 'correction' && target !== null) body['supersedes_id'] = target.id
  if (draft.kind === 'override') body['decision'] = draft.decision
  const rows = draft.evidence.filter(filled)
  if (duplicateKey(rows) !== null) throw new Error('decisionBody: duplicate evidence keys')
  const evidence: Record<string, string> = Object.fromEntries(rows.map(r => [r.key.trim(), r.value.trim()]))
  const drafted = draftedWith(rows)
  if (drafted !== null) evidence['drafted_with'] = drafted
  if (Object.keys(evidence).length > 0) body['evidence'] = evidence
  body['confirmed'] = true
  return body
}
