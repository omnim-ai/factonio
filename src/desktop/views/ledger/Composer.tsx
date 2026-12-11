import type { ChangeEvent, FormEvent, KeyboardEvent, ReactNode } from 'react'
import { host, useState } from '../../api/runtime'
import { Badge } from '../../components/Badge'
import type { LedgerItem, TaxonomyPhase } from '../../types/api.generated'
import { WHY_MAX, decisionBody, draftErrors, isDirty, overrideCodes, withDefaultPhase } from './draft'
import type { ComposerMode, Draft, DraftErrors, EvidenceRow } from './draft'

/** The `GET /v2/meta/taxonomy` query behind `phases`: whether a taxonomy is cached, its error message, and a refetch. */
export interface PhaseFeed {
  readonly cached: boolean
  readonly error: string | null
  retry(): void
}

export interface ComposerProps {
  readonly mode: ComposerMode
  /** The row it was opened from (a correction supersedes it; an override names its code), or null. */
  readonly target: LedgerItem | null
  readonly phases: readonly TaxonomyPhase[]
  readonly phaseFeed: PhaseFeed
  /** The Ledger's `?workstream=` scope ('' when unscoped). */
  readonly scope: string
  /** The fresh draft for this mode and target; anything else is unsent work. */
  readonly base: Draft
  /** The draft to start from: a kept one, or `base`. */
  readonly initial: Draft
  readonly restored: boolean
  /** A post is in flight (this composer's, possibly sent before the Ledger tab was left). */
  readonly busy: boolean
  /** The last post's error message. */
  readonly error: string | null
  /** Post the body once (single-flight, idempotent); the recorded decision, or null. */
  onPost(body: Record<string, unknown>): Promise<LedgerItem | null>
  /** Every edit, so the Ledger can keep the draft when this composer closes. */
  onDraft(draft: Draft): void
  /** Close; `keep` false drops the kept draft. */
  onClose(keep: boolean): void
  onSaved(item: LedgerItem): void
}

const SAVED: Readonly<Record<string, string>> = { note: 'Note added', correction: 'Correction added', override: 'Override recorded' }

const Req = () => <span className="fc2-req">{' (required)'}</span>

const FieldError = ({ id, text }: { id: string; text: string | undefined }) =>
  text ? <span id={id} className="fc2-err">{text}</span> : null

const invalid = (err: string | undefined, id: string) =>
  err ? { 'aria-invalid': 'true' as const, 'aria-describedby': id } : { 'aria-invalid': 'false' as const }

function Field({ label, required, error, id, children }: { label: string; required?: boolean; error: string | undefined; id: string; children: ReactNode }) {
  return <label className="fc2-field">
    <span key="l" className="fc2-label">
      {label}
      {required ? <Req key="r" /> : null}
    </span>
    {children}
    <FieldError key="e" id={id} text={error} />
  </label>
}

function KindPicker({ draft, hasTarget, disabled, set }: { draft: Draft; hasTarget: boolean; disabled: boolean; set: (d: Partial<Draft>) => void }) {
  if (draft.kind === 'override' || !hasTarget) return null
  const radio = (kind: 'note' | 'correction', label: string) => <label key={kind} className="fc2-check">
    <input key="i" type="radio" name="fc2-led-kind" value={kind} checked={draft.kind === kind} disabled={disabled} onChange={() => set({ kind })} />
    <span key="t">{label}</span>
  </label>
  return <fieldset className="fc2-led-kind">
    <legend key="l" className="fc2-label">{'Kind'}</legend>
    {[radio('note', 'Note'), radio('correction', 'Correction (supersedes this row)')]}
  </fieldset>
}

function EvidenceRows({ rows, error, required, disabled, onChange }: { rows: readonly EvidenceRow[]; error: string | undefined; required: boolean; disabled: boolean; onChange: (rows: EvidenceRow[]) => void }) {
  const edit = (i: number, patch: Partial<EvidenceRow>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  return <fieldset className="fc2-led-ev" {...invalid(error, 'fc2-led-ev-err')}>
    <legend key="l" className="fc2-label">
      {'Evidence'}
      {required ? <Req key="r" /> : null}
    </legend>
    {rows.map((r, i) => <div key={`row-${i}`} className="fc2-led-ev-row">
      <input key="k" className="fc2-in" aria-label={`Evidence ${i + 1} key`} placeholder="Key" value={r.key} disabled={disabled} onChange={(e: ChangeEvent<HTMLInputElement>) => edit(i, { key: String(e.target.value) })} />
      <input key="v" className="fc2-in" aria-label={`Evidence ${i + 1} value`} placeholder="Value" value={r.value} disabled={disabled} onChange={(e: ChangeEvent<HTMLInputElement>) => edit(i, { value: String(e.target.value) })} />
      <button key="x" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost" data-action="ev-remove" aria-label={`Remove evidence row ${i + 1}`} disabled={disabled} onClick={() => onChange(rows.filter((_r, j) => j !== i))}>{'Remove'}</button>
    </div>)}
    <button key="add" type="button" className="fc2-btn fc2-btn--sm" data-action="ev-add" disabled={disabled} onClick={() => onChange([...rows, { key: '', value: '' }])}>{'Add evidence row'}</button>
    <FieldError key="e" id="fc2-led-ev-err" text={error} />
  </fieldset>
}

function Target({ target }: { target: LedgerItem | null }) {
  if (target === null) return null
  return <div className="fc2-note fc2-led-target">
    <span key="t" className="fc2-help">{'Applies to '}</span>
    <b key="l">{target.label}</b>
    <span key="w">{` ${target.why}`}</span>
    <Badge key="b" tone={target.result_tone}>{target.result_label}</Badge>
  </div>
}

const TITLES: Readonly<Record<ComposerMode, string>> = { note: 'Add note or correction', override: 'Issue override' }
const SUBS: Readonly<Record<ComposerMode, string>> = {
  note: 'A note never changes a decision. To change a gate outcome, use Issue override instead.',
  override: 'An override changes a gate outcome and stays marked as an override in the Ledger for good.',
}

function submitLabel(draft: Draft): string {
  return { note: 'Add note', correction: 'Add correction', override: 'Issue override' }[draft.kind]
}

function PhaseSelect({ draft, phases, error, disabled, set }: { draft: Draft; phases: readonly TaxonomyPhase[]; error: string | undefined; disabled: boolean; set: (d: Partial<Draft>) => void }) {
  return <Field label="Phase" required error={error} id="fc2-led-phase-err">
    <select className="fc2-in" name="phase" value={draft.phase} disabled={disabled} aria-required="true" {...invalid(error, 'fc2-led-phase-err')} onChange={(e: ChangeEvent<HTMLSelectElement>) => set({ phase: String(e.target.value), phaseTouched: true })}>
      <option key="" value="">{'Choose a phase'}</option>
      {phases.map(p => <option key={p.code} value={p.code}>{p.label}</option>)}
    </select>
  </Field>
}

function OverrideFields({ draft, target, errors, disabled, set }: { draft: Draft; target: LedgerItem | null; errors: DraftErrors; disabled: boolean; set: (d: Partial<Draft>) => void }) {
  if (draft.kind !== 'override') return null
  return [
    <Field key="decision" label="Override" required error={errors.decision} id="fc2-led-decision-err">
      <select className="fc2-in fc2-mono" name="decision" value={draft.decision} disabled={disabled} aria-required="true" {...invalid(errors.decision, 'fc2-led-decision-err')} onChange={(e: ChangeEvent<HTMLSelectElement>) => set({ decision: String(e.target.value) })}>
        {overrideCodes(target).map(c => <option key={c} value={c}>{c}</option>)}
      </select>
    </Field>,
    <label key="ack" className="fc2-check">
      <input key="i" type="checkbox" name="ack" checked={draft.ack} disabled={disabled} {...invalid(errors.ack, 'fc2-led-ack-err')} onChange={(e: ChangeEvent<HTMLInputElement>) => set({ ack: e.target.checked === true })} />
      <span key="t">
        {'I accept the risk of this override; it stays in the Ledger for good.'}
        <Req key="r" />
      </span>
      <FieldError key="e" id="fc2-led-ack-err" text={errors.ack} />
    </label>,
  ]
}

/** Closing unsent work asks first: keep editing, close and keep the draft, or discard it. */
function GuardBar({ setGuard, onClose }: { setGuard: (open: boolean) => void; onClose: (keep: boolean) => void }) {
  return <div className="fc2-act-row fc2-led-guard" role="alertdialog" aria-label="Unsaved draft">
    <span key="t" className="fc2-led-guard-msg">{'This draft has not been sent.'}</span>
    <button key="k" type="button" className="fc2-btn fc2-btn--sm fc2-btn--pri" data-action="modal-keep" onClick={() => setGuard(false)}>{'Keep editing'}</button>
    <button key="s" type="button" className="fc2-btn fc2-btn--sm" data-action="modal-stash" onClick={() => onClose(true)}>{'Close & keep the draft'}</button>
    <button key="d" type="button" className="fc2-btn fc2-btn--sm" data-action="modal-discard" onClick={() => onClose(false)}>{'Discard draft'}</button>
  </div>
}

/** No taxonomy yet: loading, or the server's error with a Retry; a failed refresh over a cached one only notes it. */
function PhaseNotice({ feed }: { feed: PhaseFeed }) {
  if (feed.cached) {
    return feed.error === null ? null : <p className="fc2-note" role="status">{`Phase list refresh paused: ${feed.error}`}</p>
  }
  if (feed.error === null) return <p className="fc2-note" role="status" aria-busy="true">{'Loading phases…'}</p>
  return <div className="fc2-err" role="alert">
    <span key="m">{feed.error}</span>
    <button key="r" type="button" className="fc2-btn fc2-btn--sm" data-action="retry-phases" onClick={feed.retry}>{'Retry'}</button>
  </div>
}

/** "Add note or correction" / "Issue override…": an inline form posting `POST /v2/trail/decisions`. */
export function Composer({ mode, target, phases, phaseFeed, scope, base, initial, restored, busy, error, onPost, onDraft, onClose, onSaved }: ComposerProps) {
  const [edited, setDraft] = useState<Draft>(initial)
  const draft = withDefaultPhase(edited, target, phases)
  const [shown, setShown] = useState<DraftErrors>({})
  const [guard, setGuard] = useState(false)
  // Edits made while a post is in flight would be lost when it succeeds and clears the draft.
  const locked = busy
  // Without a served taxonomy there is no phase to choose: phase and Save wait for it.
  const waiting = !phaseFeed.cached
  // Keeping the draft is idempotent, so a replayed updater is harmless.
  const set = (patch: Partial<Draft>) => setDraft(d => {
    const next = { ...withDefaultPhase(d, target, phases), ...patch }
    onDraft(next)
    return next
  })
  const requestClose = () => {
    if (busy) return
    if (isDirty(draft, base)) setGuard(true)
    else onClose(false)
  }
  const submit = async (e?: FormEvent) => {
    e?.preventDefault?.()
    if (waiting) return
    const errors = draftErrors(draft, phases)
    setShown(errors)
    if (Object.keys(errors).length > 0) return
    const saved = await onPost(decisionBody(draft, target, scope))
    if (saved === null) return
    host.notify({ kind: 'success', message: SAVED[draft.kind] ?? 'Decision recorded' })
    onSaved(saved)
  }
  const onKeyDown = onEscape(requestClose)
  return <form className="fc2-led-composer" data-mode={mode} aria-labelledby="fc2-led-composer-title" noValidate onKeyDown={onKeyDown} onSubmit={(e: FormEvent) => { void submit(e) }}>
    <h3 key="h" id="fc2-led-composer-title" className="fc2-led-composer-title">{TITLES[mode]}</h3>
    <p key="s" className="fc2-help">{SUBS[mode]}</p>
    {restored ? <p key="r" className="fc2-note fc2-led-restored" role="status">{'Draft restored from earlier.'}</p> : null}
    <Target key="t" target={target} />
    <KindPicker key="k" draft={draft} hasTarget={target !== null} disabled={locked} set={set} />
    <Field key="why" label={draft.kind === 'override' ? 'Reason' : 'Text'} required error={shown.why} id="fc2-led-why-err">
      <textarea className="fc2-in" name="why" rows={3} maxLength={WHY_MAX} aria-required="true" value={draft.why} disabled={locked} {...invalid(shown.why, 'fc2-led-why-err')} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => set({ why: String(e.target.value) })} />
    </Field>
    <PhaseNotice key="pn" feed={phaseFeed} />
    <PhaseSelect key="phase" draft={draft} phases={phases} error={shown.phase} disabled={locked || waiting} set={set} />
    <OverrideFields key="ov" draft={draft} target={target} errors={shown} disabled={locked} set={set} />
    <EvidenceRows key="ev" rows={draft.evidence} error={shown.evidence} required={draft.kind === 'override'} disabled={locked} onChange={evidence => set({ evidence })} />
    {error === null ? null : <p key="err" className="fc2-err" role="alert">{error}</p>}
    {guard
      ? <GuardBar key="guard" setGuard={setGuard} onClose={onClose} />
      : actionRow(submitLabel(draft), busy, waiting, submit, requestClose)}
  </form>
}

/** A keydown handler running `action` on Escape. */
function onEscape(action: () => void): (e: KeyboardEvent) => void {
  return (e: KeyboardEvent) => {
    if (e.key !== 'Escape') return
    e.preventDefault?.()
    action()
  }
}

/** The Save / Cancel row of the composer (Save also waits for the phase list). */
function actionRow(label: string, busy: boolean, waiting: boolean, submit: (e?: FormEvent) => Promise<void>, requestClose: () => void) {
  return <div key="row" className="fc2-act-row">
    <button key="ok" type="submit" className="fc2-btn fc2-btn--pri" data-action="save" disabled={busy || waiting} aria-busy={busy ? 'true' : 'false'} onClick={(e: FormEvent) => { void submit(e) }}>{label}</button>
    <button key="no" type="button" className="fc2-btn" data-action="cancel" disabled={busy} onClick={requestClose}>{'Cancel'}</button>
  </div>
}
