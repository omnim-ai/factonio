// The Specialist reviewers drawer's draft: the owner's unsaved adds, edits and removals over the served policy, and the
// full list one save sends. Nothing here validates a reviewer beyond "this field is empty", computes a digest or
// predicts a revision: `PATCH /repos/{slug}` is the one validator, and the saved revisions are read back as served.
import type { SpecialistPolicyReviewerV2 } from '../../types/api.generated'

export type ReviewerField = 'id' | 'name' | 'role' | 'selection' | 'provider' | 'model' | 'effort' | 'brief'

/** One reviewer as the form edits it: every value a string, `''` for an unset optional one. */
export type ReviewerFields = Readonly<Record<ReviewerField, string>>

export type FieldErrors = Partial<Record<ReviewerField, string>>

/** A reviewer as `PATCH /repos/{slug}` takes it (`model: null` inherits the Code Check model). */
export interface ReviewerBody {
  readonly id: string
  readonly name: string
  readonly role: string
  readonly brief: string
  readonly model: { readonly provider: string | null; readonly model: string; readonly reasoning_effort: string | null } | null
}

export interface Draft {
  /** Stored reviewer id -> its edited fields (only while they differ from the stored reviewer). */
  readonly edits: Readonly<Record<string, ReviewerFields>>
  readonly removed: readonly string[]
  readonly added: readonly { readonly key: string; readonly fields: ReviewerFields }[]
}

export type Mark = 'new' | 'changed' | 'removed' | null

export interface Row {
  /** The stored id, or `new:<n>` for a reviewer this draft adds. */
  readonly key: string
  readonly stored: SpecialistPolicyReviewerV2 | null
  readonly fields: ReviewerFields
  readonly mark: Mark
}

export const EMPTY_DRAFT: Draft = { edits: {}, removed: [], added: [] }

export const NEW_REVIEWER: ReviewerFields = { id: '', name: '', role: 'advisory', selection: 'inherit', provider: '', model: '', effort: '', brief: '' }

export const fieldsOf = (r: SpecialistPolicyReviewerV2): ReviewerFields => ({
  id: r.id, name: r.name, role: r.role, brief: r.brief, selection: r.model.selection,
  provider: r.model.provider ?? '', model: r.model.model ?? '', effort: r.model.reasoning_effort ?? '',
})

/** The values as typed (never trimmed or coerced: the route refuses what it does not accept). */
export function bodyOf(f: ReviewerFields): ReviewerBody {
  const model = f.selection === 'chosen' ? { provider: f.provider === '' ? null : f.provider, model: f.model, reasoning_effort: f.effort === '' ? null : f.effort } : null
  return { id: f.id, name: f.name, role: f.role, brief: f.brief, model }
}

const sameBody = (a: ReviewerFields, b: ReviewerFields) => JSON.stringify(bodyOf(a)) === JSON.stringify(bodyOf(b))

/** The served reviewers with this draft over them (stored order), then the added ones. */
export function draftRows(stored: readonly SpecialistPolicyReviewerV2[], draft: Draft): Row[] {
  const rows: Row[] = stored.map(r => {
    const edit = Object.hasOwn(draft.edits, r.id) ? draft.edits[r.id] : undefined
    const mark: Mark = draft.removed.includes(r.id) ? 'removed' : edit === undefined ? null : 'changed'
    return { key: r.id, stored: r, fields: edit ?? fieldsOf(r), mark }
  })
  return [...rows, ...draft.added.map(a => ({ key: a.key, stored: null, fields: a.fields, mark: 'new' as const }))]
}

export const changeCount = (rows: readonly Row[]): number => rows.filter(r => r.mark !== null).length

/** `row` now holds `fields`; a stored reviewer edited back to what is stored leaves the draft. */
export function withFields(draft: Draft, row: Row, fields: ReviewerFields): Draft {
  if (row.stored === null) return { ...draft, added: draft.added.map(a => (a.key === row.key ? { ...a, fields } : a)) }
  const edits = { ...draft.edits }
  if (sameBody(fields, fieldsOf(row.stored))) delete edits[row.key]
  else edits[row.key] = fields
  return { ...draft, edits }
}

/** Remove (or Undo removing) a stored reviewer; an added one simply leaves the draft. */
export function toggleRemoved(draft: Draft, row: Row): Draft {
  if (row.stored === null) return { ...draft, added: draft.added.filter(a => a.key !== row.key) }
  const removed = draft.removed.includes(row.key) ? draft.removed.filter(k => k !== row.key) : [...draft.removed, row.key]
  return { ...draft, removed }
}

const LABELS: Readonly<Partial<Record<ReviewerField, string>>> = { id: 'ID', name: 'Name', brief: 'Brief', model: 'Model name' }

/** "<Label> is required." for each empty field the form needs (a model name only for a chosen model). */
export function blankErrors(f: ReviewerFields): FieldErrors {
  const needed: ReviewerField[] = ['id', 'name', 'brief', ...(f.selection === 'chosen' ? ['model' as const] : [])]
  const errors: FieldErrors = {}
  for (const k of needed) if (f[k].trim() === '') errors[k] = `${LABELS[k] ?? k} is required.`
  return errors
}

/** The full list one save sends: every row but the removed ones, in the order shown. */
export const reviewersBody = (rows: readonly Row[]): ReviewerBody[] => rows.filter(r => r.mark !== 'removed').map(r => bodyOf(r.fields))

const VERB: Readonly<Record<Exclude<Mark, null>, string>> = { new: 'Add', changed: 'Edit', removed: 'Remove' }

/** One line per change for the save confirmation: adds, then edits, then removals. */
export function changeLines(rows: readonly Row[]): string[] {
  return (['new', 'changed', 'removed'] as const).flatMap(mark => rows.filter(r => r.mark === mark)
    .map(r => `${VERB[mark]} ${r.fields.name.trim() === '' ? r.fields.id : r.fields.name} · ${r.fields.role}`))
}

const SERVER_FIELD_RE = /specialist_reviewers\[(\d+)\]\.(id|name|role|brief|model)(?:\.(provider|model|reasoning_effort))?/
const MODEL_PART: Readonly<Record<string, ReviewerField>> = { provider: 'provider', model: 'model', reasoning_effort: 'effort' }

/** The row and field a `422` message names (`specialist_reviewers[<i>].<field>` of the list sent), else null. */
export function serverField(message: string, rows: readonly Row[]): { row: string; field: ReviewerField } | null {
  const m = SERVER_FIELD_RE.exec(message)
  const sent = rows.filter(r => r.mark !== 'removed')
  const row = m === null ? undefined : sent[Number(m[1])]
  if (m === null || row === undefined) return null
  const field = m[2] === 'model' ? MODEL_PART[m[3] ?? 'model'] ?? 'model' : m[2] as ReviewerField
  return { row: row.key, field: field === 'model' && row.fields.selection !== 'chosen' ? 'selection' : field }
}

/** What a reviewer row can ask of its drawer. `done` closes the open form, false while a required field is empty. */
export interface RowHandlers {
  readonly edit: (row: Row) => void
  readonly remove: (row: Row) => void
  readonly change: (row: Row, field: ReviewerField, value: string) => void
  readonly done: () => boolean
  readonly drop: (row: Row) => void
}
