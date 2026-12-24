import type { ChangeEvent } from 'react'
import type { PoolField, PoolRow, ResourceEditor } from '../../api/resourceEditor'
import { singleClick } from './parts'
import type { RegisterRef } from './parts'

const HINT_ID: Readonly<Record<PoolField, string>> = { name: 'fc2-res-name-hint', capacity: 'fc2-res-capacity-hint' }
const LABEL: Readonly<Record<PoolField, string>> = { name: 'Name', capacity: 'Capacity' }

interface RowProps { readonly editor: ResourceEditor; readonly row: PoolRow; readonly at: number; readonly register: RegisterRef }

function Field({ editor, row, at, register, field }: RowProps & { field: PoolField }) {
  const id = `fc2-res-${field}-${row.id}`
  const error = editor.errors.get(row.id)?.[field]
  return <div className="fc2-field" data-field={field}>
    <label key="l" className="fc2-label" htmlFor={id}>{LABEL[field]}</label>
    <input key="i" id={id} ref={register(`${field}:${row.id}`)} className="fc2-in fc2-mono" type="text" autoComplete="off" spellCheck={false} inputMode={field === 'capacity' ? 'numeric' : undefined}
      aria-label={`${LABEL[field]}, pool ${at + 1}`} aria-invalid={error === undefined ? undefined : 'true'} aria-describedby={error === undefined ? HINT_ID[field] : `${HINT_ID[field]} ${id}-error`}
      value={row[field]} readOnly={editor.frozen} onChange={(e: ChangeEvent<HTMLInputElement>) => editor.edit(row.id, field, e.target.value)} />
    {error === undefined ? null : <p key="e" id={`${id}-error`} className="fc2-err">{error}</p>}
  </div>
}

function Row(props: RowProps) {
  const { editor, row, at } = props
  return <div className="fc2-res-row" role="group" aria-label={`Pool ${at + 1}`}>
    <Field key="n" {...props} field="name" />
    <Field key="c" {...props} field="capacity" />
    <button key="r" type="button" className="fc2-btn" data-action="remove-pool" aria-label={`Remove pool ${at + 1}`} disabled={editor.frozen} onClick={singleClick(() => editor.remove(row.id))}>{'Remove'}</button>
  </div>
}

function FormActions({ editor, register }: { editor: ResourceEditor; register: RegisterRef }) {
  const checking = editor.pending === 'checking'
  return <div className="fc2-act-row">
    <button key="a" type="button" ref={register('add')} className="fc2-btn" data-action="add-pool" disabled={editor.frozen} onClick={singleClick(() => editor.add())}>{'Add pool'}</button>
    <button key="c" type="button" className="fc2-btn" data-action="cancel-pools" disabled={editor.pending !== null} onClick={singleClick(() => editor.cancel())}>{'Cancel'}</button>
    <button key="r" type="button" ref={register('check')} className="fc2-btn fc2-btn--pri" data-action="review-pools" disabled={!editor.ready && !checking} aria-disabled={checking ? 'true' : undefined}
      onClick={singleClick(() => { void editor.check() })}>{checking ? 'Checking…' : 'Review replacement'}</button>
  </div>
}

/** The draft exactly as typed, with the served guidance above it. Enter never submits: there is no form to submit. */
export function PoolForm({ editor, register }: { editor: ResourceEditor; register: RegisterRef }) {
  const rows = editor.rows ?? []
  const hints = editor.feed.reading?.data
  return <div className="fc2-res-edit" data-state="editing">
    <div key="h" className="fc2-sub">
      <p key="n" id={HINT_ID.name}>{`Name: ${hints?.name_hint ?? ''}`}</p>
      <p key="c" id={HINT_ID.capacity}>{`Capacity: ${hints?.capacity_hint ?? ''}`}</p>
    </div>
    <div key="rows" className="fc2-res-rows">
      {rows.length === 0 ? <p className="fc2-res-line">{'Empty draft · Review to clear all host pools.'}</p> : rows.map((r, i) => <Row key={r.id} editor={editor} row={r} at={i} register={register} />)}
    </div>
    <FormActions key="acts" editor={editor} register={register} />
  </div>
}
