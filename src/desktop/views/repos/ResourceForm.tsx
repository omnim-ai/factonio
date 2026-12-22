import type { ChangeEvent, FormEvent, KeyboardEvent, ReactNode } from 'react'
import { useEffect, useRef, useState } from '../../api/runtime'
import { Glyph } from '../../components/Glyph'
import { Seg } from '../../components/Seg'
import type { ResourcesConfirmV2, ResourcesPolicyV2, SharedResourceV2 } from '../../types/api.generated'

export type Naming = 'numbered' | 'named'

/**
 * The resource being created (`original` null) or edited. `named` keeps every name typed, even past `count`, so
 * fewer-then-more slots gives them back; a blank named slot takes the number shown in it (`slotNumbers`).
 */
export interface ResourceDraft {
  readonly original: string | null
  readonly name: string
  readonly count: number
  readonly naming: Naming
  readonly start: string
  readonly named: readonly string[]
}

/** Which field the section's error belongs to: the name it found taken, else the whole form. */
export type ErrorField = 'name' | 'form'

const WHOLE = /^\d+$/
const NAMINGS = [{ value: 'numbered', label: 'Numbered' }, { value: 'named', label: 'Named' }] as const

/** `n` slot names counting up from a whole number (BigInt keeps very large numbers exact). */
const countUp = (first: string, n: number): string[] => Array.from({ length: n }, (_, i) => String(BigInt(first) + BigInt(i)))

/** The number each named slot shows while blank: counting up from the first slot when it is a whole number, else
 * from where the numbering starts (0 when that is not a whole number either). */
export function slotNumbers(d: ResourceDraft): string[] {
  const first = (d.named[0] ?? '').trim()
  const start = d.start.trim()
  return countUp(WHOLE.test(first) ? first : WHOLE.test(start) ? start : '0', d.count)
}

/** The slot names the draft saves; a blank numbered start leaves them blank, so the form is not finished. */
export function draftSlots(d: ResourceDraft): readonly string[] {
  if (d.naming === 'named') return slotNumbers(d).map((n, i) => (d.named[i] ?? '').trim() || n)
  return WHOLE.test(d.start.trim()) ? countUp(d.start.trim(), d.count) : Array<string>(d.count).fill('')
}

export const newDraft = (): ResourceDraft => ({ original: null, name: '', count: 1, naming: 'numbered', start: '0', named: [] })

/** True when the slots count up by one from a whole number (`0, 1, 2`, `10001, 10002`). */
export function isNumbered(slots: readonly string[]): boolean {
  const first = slots[0] ?? ''
  const run = WHOLE.test(first) ? countUp(first, slots.length) : []
  return slots.every((s, i) => s === run[i])
}

/** A saved resource reopens numbered when its slots count up from a whole number, else with its names. */
export function draftOf(name: string, slots: readonly string[]): ResourceDraft {
  const first = slots[0] ?? ''
  const numbered = isNumbered(slots)
  return { original: name, name, count: slots.length, naming: numbered ? 'numbered' : 'named', start: numbered ? first : '0', named: numbered ? [] : slots }
}

/** Whether the draft asks for more slots than the server allows: then no slot name is ever built from it. */
const tooMany = (d: ResourceDraft, max: number) => d.count > max
const slotLimit = (max: number) => `A resource can have at most ${max.toLocaleString('en-US')} slots.`

/** Why Create or Save is off, or null when the draft can be sent. */
export function missingPart(d: ResourceDraft, max: number): string | null {
  if (d.name.trim() === '') return 'Name the resource to continue.'
  if (tooMany(d, max)) return 'Lower the number of slots to continue.'
  return d.naming === 'numbered' && !WHOLE.test(d.start.trim()) ? 'Numbering starts from a whole number.' : null
}

const text = (e: ChangeEvent<HTMLInputElement>) => String(e.target.value)
type Edit = (d: ResourceDraft) => void

/** A count past `max` stays as typed (never clamped), so the form says so and is not finished. */
function SlotCount({ d, max, onChange }: { d: ResourceDraft; max: number; onChange: Edit }) {
  const set = (n: number) => onChange({ ...d, count: Math.max(1, n) })
  return <span className="fc2-res-step" role="group" aria-label="Number of slots">
    <button key="d" type="button" className="fc2-btn fc2-btn--sm" data-action="fewer-slots" aria-label="Fewer slots" disabled={d.count <= 1} onClick={() => set(d.count - 1)}><Glyph kind="dash" /></button>
    <input key="n" name="count" className="fc2-in" type="number" min={1} step={1} max={max} aria-label="Number of slots" aria-invalid={tooMany(d, max) ? 'true' : undefined} value={String(d.count)}
      onChange={(e: ChangeEvent<HTMLInputElement>) => { const n = Number(text(e) || Number.NaN); if (Number.isInteger(n)) set(n) }} />
    <button key="u" type="button" className="fc2-btn fc2-btn--sm" data-action="more-slots" aria-label="More slots" disabled={d.count >= max} onClick={() => set(d.count + 1)}><Glyph kind="plus" /></button>
  </span>
}

// A long numbered run shows its first few and last slot so it never fills the page; named slots always show in full.
const SHOWN_HEAD = 3
const MAX_SHOWN = 6

/** Slot chips; a numbered run longer than `MAX_SHOWN` collapses to `first … last` with the count in the gap. */
export function SlotChips({ slots, numbered }: { slots: readonly string[]; numbered: boolean }) {
  const chip = (s: string, j: number) => <code key={`p${j}`} className="fc2-chip fc2-mono">{s === '' ? '—' : s}</code>
  if (!numbered || slots.length <= MAX_SHOWN) return <span className="fc2-res-chips" aria-label="Slot names">{slots.map(chip)}</span>
  const hidden = slots.length - SHOWN_HEAD - 1
  return <span className="fc2-res-chips" aria-label={`Slot names, ${slots[0] ?? ''} to ${slots[slots.length - 1] ?? ''}`}>
    {slots.slice(0, SHOWN_HEAD).map(chip)}
    <span key="gap" className="fc2-help fc2-res-gap">{`… ${hidden} more …`}</span>
    {chip(slots[slots.length - 1] ?? '', slots.length - 1)}
  </span>
}

function NamedSlots({ d, onChange }: { d: ResourceDraft; onChange: Edit }) {
  const setName = (j: number, v: string) => onChange({ ...d, named: Array.from({ length: Math.max(d.named.length, d.count) }, (_, k) => (k === j ? v : d.named[k] ?? '')) })
  return <div className="fc2-res-grid">
    {slotNumbers(d).map((n, j) => <input key={`s${j}`} name={`slot-${j}`} aria-label={`Slot ${j + 1}`} className="fc2-in fc2-mono" type="text" spellCheck={false} autoComplete="off"
      placeholder={n} value={d.named[j] ?? ''} onChange={(e: ChangeEvent<HTMLInputElement>) => setName(j, text(e))} />)}
  </div>
}

function Slots({ d, max, onChange, hint }: { d: ResourceDraft; max: number; onChange: Edit; hint: string }) {
  const names = d.naming === 'numbered' ? () => <SlotChips key="p" slots={draftSlots(d)} numbered /> : () => <NamedSlots key="p" d={d} onChange={onChange} />
  return <div className="fc2-field">
    <span key="l" className="fc2-label">{'Slots'}</span>
    <div key="c" className="fc2-res-actions">
      <SlotCount key="n" d={d} max={max} onChange={onChange} />
      <Seg key="m" label="Slot naming" options={NAMINGS} value={d.naming} onChange={v => onChange({ ...d, naming: v as Naming })} />
      {d.naming === 'numbered' ? <label key="s" className="fc2-res-actions">
        <span key="t" className="fc2-help">{'from'}</span>
        <input key="i" name="start" className="fc2-in fc2-mono fc2-res-start" type="text" inputMode="numeric" aria-label="First slot number" value={d.start}
          onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ ...d, start: text(e) })} />
      </label> : null}
    </div>
    {tooMany(d, max) ? <p key="max" className="fc2-err" role="alert" data-count-limit="true">{slotLimit(max)}</p> : names()}
    {d.naming === 'named' ? <p key="h" className="fc2-help">{`A blank slot takes the number shown in it. ${hint}`}</p> : null}
  </div>
}

function EnvLine({ d }: { d: ResourceDraft }) {
  const name = d.name.trim()
  const first = draftSlots({ ...d, count: 1 })[0]
  if (name === '' || !first) return null
  return <p className="fc2-help">{'Each hook that claims '}<code className="fc2-mono">{name}</code>{' gets '}
    <code className="fc2-mono">{`FACTONIO_RESOURCE_${name.toUpperCase()}`}</code>{' set to the slot it holds, for example '}<code className="fc2-mono">{first}</code>{'.'}</p>
}

function ConfirmRemove({ name, saving, onKeep, onRemove }: { name: string; saving: boolean; onKeep: () => void; onRemove: () => void }) {
  return <div className="fc2-res-actions fc2-res-formbar" role="group" aria-label="Confirm removal">
    <span key="q" className="fc2-res-grow">{`Remove ${name}? Hooks that claim it will wait until it is added back.`}</span>
    <button key="k" type="button" className="fc2-btn fc2-btn--sm" data-action="keep-resource" onClick={onKeep}>{'Keep'}</button>
    <button key="r" type="button" className="fc2-btn fc2-btn--sm fc2-res-remove" data-action="confirm-remove" disabled={saving} onClick={onRemove}>{'Remove'}</button>
  </div>
}

/** The server's answer to a save that removes slots in use: those busy slots (as the server lists them) finish their
 * hooks before they go. `blocked` says why confirming is off (an unreadable list). */
export function DrainConfirm({ confirm, saving, blocked, onSave, onBack }: { confirm: ResourcesConfirmV2; saving: boolean; blocked: string | null; onSave: () => void; onBack: () => void }) {
  const labels = confirm.affected.flatMap(a => a.labels.map(l => `${a.name} ${l}`))
  return <div className="fc2-res-busy" role="group" aria-label="Slots in use" data-removed-busy={labels.join(',')}>
    <p key="l" className="fc2-label">{`Slots in use: ${labels.join(', ')}. Busy slots finish their hooks before they are removed, and count toward the limit until then.`}</p>
    {blocked === null ? null : <p key="w" className="fc2-help" aria-live="polite">{blocked}</p>}
    <div key="b" className="fc2-res-actions fc2-res-formbar">
      <button key="k" type="button" className="fc2-btn fc2-btn--sm" data-action="busy-back" disabled={saving} onClick={onBack}>{'Back'}</button>
      <button key="f" type="button" className="fc2-btn fc2-btn--sm fc2-btn--pri" data-action="busy-finish" disabled={saving || blocked !== null} onClick={onSave}>{'Save; they finish first'}</button>
    </div>
  </div>
}

const SaveButton = ({ d, saving, disabled }: { d: ResourceDraft; saving: boolean; disabled: boolean }) =>
  <button type="submit" className="fc2-btn fc2-btn--sm fc2-btn--pri" data-action="save-resources" disabled={disabled} aria-busy={saving ? 'true' : 'false'}>{saving ? 'Saving…' : d.original === null ? 'Create' : 'Save'}</button>

/** Remove…, why saving is off (`blocked`, else what the draft misses), Cancel and Save or Create. */
function FormBar({ d, max, saving, blocked, onCancel, onRemove }: { d: ResourceDraft; max: number; saving: boolean; blocked: string | null; onCancel: () => void; onRemove: () => void }) {
  const [confirming, setConfirming] = useState(false)
  // An unreadable list withdraws the question: once it is back, removing has to be asked for again.
  useEffect(() => { if (blocked !== null) setConfirming(false) }, [blocked])
  const missing = blocked ?? missingPart(d, max)
  const locked = saving || blocked !== null
  if (confirming) return <ConfirmRemove name={d.original ?? ''} saving={locked} onKeep={() => setConfirming(false)} onRemove={onRemove} />
  return <div className="fc2-res-actions fc2-res-formbar">
    {d.original === null ? null : <button key="rm" type="button" className="fc2-btn fc2-btn--sm fc2-res-remove" data-action="remove-resource" disabled={locked} onClick={() => setConfirming(true)}>{'Remove…'}</button>}
    <span key="h" className="fc2-help fc2-res-grow" aria-live="polite">{missing ?? ''}</span>
    <button key="c" type="button" className="fc2-btn fc2-btn--sm" data-action="cancel-resources" onClick={onCancel}>{'Cancel'}</button>
    <SaveButton key="s" d={d} saving={saving} disabled={saving || missing !== null} />
  </div>
}

function FormHead({ d, usage }: { d: ResourceDraft; usage: SharedResourceV2 | undefined }) {
  if (d.original === null) return <h4 id="fc2-res-form-h" className="fc2-res-head">{'New resource'}</h4>
  return <h4 id="fc2-res-form-h" className="fc2-res-head">{`Edit ${d.original}`}{usage === undefined ? null
    : <span key="u" className="fc2-help">{` · ${usage.in_use} of ${usage.slots.length} in use`}{usage.queued > 0 ? <span key="q" className="fc2-tone" data-tone="warn">{`\u00a0· ${usage.queued} waiting`}</span> : null}</span>}</h4>
}

function NameField({ d, hint, error, onChange }: { d: ResourceDraft; hint: string; error: string | null; onChange: Edit }) {
  const ref = useRef<HTMLInputElement | null>(null)
  useEffect(() => { try { ref.current?.focus() } catch { /* focus is best-effort */ } }, [])
  return <div className="fc2-field">
    <label key="l" className="fc2-label" htmlFor="fc2-res-name">{'Name'}</label>
    <input key="i" ref={ref} id="fc2-res-name" name="name" className="fc2-in fc2-mono fc2-res-name-in" type="text" spellCheck={false} autoComplete="off" placeholder="browser"
      aria-invalid={error === null ? undefined : 'true'} aria-describedby={error === null ? 'fc2-res-name-hint' : 'fc2-res-name-err'} value={d.name}
      onChange={(e: ChangeEvent<HTMLInputElement>) => onChange({ ...d, name: text(e) })} />
    {error === null
      ? <p key="h" id="fc2-res-name-hint" className="fc2-help">{hint}</p>
      : <p key="e" id="fc2-res-name-err" className="fc2-err" role="alert">{error}</p>}
  </div>
}

/** The create/edit form: name, how many slots and how they are named, disabled while a save is in flight (Cancel and
 * Escape still drop the draft: a preview answered after that is never saved). The
 * server validates the name on save and decides which slots in use it removes (`busy`, its drain confirmation).
 * `note` says the draft's resource is no longer configured; `blocked` says why saving is off (an unreadable list). */
export function ResourceForm({ d, usage, hints, max, onChange, error, saving, busy, note, blocked, onSubmit, onCancel, onRemove }: {
  d: ResourceDraft; usage: SharedResourceV2 | undefined; hints: Pick<ResourcesPolicyV2, 'name_hint' | 'slot_hint'>; max: number; onChange: Edit
  error: { field: ErrorField; message: string } | null; saving: boolean; busy: ReactNode; note: string | null; blocked: string | null
  onSubmit: (e: FormEvent<HTMLFormElement>) => void; onCancel: () => void; onRemove: () => void
}) {
  const onKeyDown = (e: KeyboardEvent<HTMLFormElement>) => { if (e.key === 'Escape') { e.preventDefault(); onCancel() } }
  return <form className="fc2-res-form" data-resources-editor="true" aria-labelledby="fc2-res-form-h" aria-busy={saving ? 'true' : 'false'} noValidate onSubmit={onSubmit} onKeyDown={onKeyDown}>
    <FormHead key="h" d={d} usage={usage} />
    <fieldset key="f" className="fc2-res-fields" disabled={saving}>
      <NameField key="n" d={d} hint={hints.name_hint} error={error?.field === 'name' ? error.message : null} onChange={onChange} />
      <Slots key="s" d={d} max={max} onChange={onChange} hint={hints.slot_hint} />
    </fieldset>
    <EnvLine key="env" d={d} />
    {note === null ? null : <p key="stale" className="fc2-note" data-tone="warn" data-draft-stale="true"><Glyph kind="dia" />{` ${note}`}</p>}
    {error?.field === 'form' ? <p key="e" className="fc2-err" role="alert">{error.message}</p> : null}
    {busy ?? <FormBar key="bar" d={d} max={max} saving={saving} blocked={blocked} onCancel={onCancel} onRemove={onRemove} />}
  </form>
}
