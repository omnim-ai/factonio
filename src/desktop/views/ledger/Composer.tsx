import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, FormEvent, KeyboardEvent, ReactNode } from 'react'
import { newIdempotencyKey } from '../../api/actions'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import { V2_KEY, parseV2Error, postTrailDecision } from '../../api/v2'
import { Badge } from '../../components/Badge'
import type { LedgerItem, TaxonomyPhase, TrailDecisionResponseV2 } from '../../types/api.generated'
import { WHY_MAX, decisionBody, draftErrors, isDirty, overrideCodes } from './draft'
import type { ComposerMode, Draft, DraftErrors, EvidenceRow, PostAttempt } from './draft'

export interface ComposerProps {
  readonly ctx: PluginContext
  readonly mode: ComposerMode
  /** The row it was opened from (a correction supersedes it; an override names its code), or null. */
  readonly target: LedgerItem | null
  readonly phases: readonly TaxonomyPhase[]
  /** The Ledger's `?workstream=` scope ('' when unscoped). */
  readonly scope: string
  /** The fresh draft for this mode and target; anything else is unsent work. */
  readonly base: Draft
  /** The draft to start from: a kept one, or `base`. */
  readonly initial: Draft
  readonly restored: boolean
  /** The kept draft's last post attempt, so a retry after reopening reuses its key. */
  readonly attempt: PostAttempt | null
  onAttempt(attempt: PostAttempt): void
  /** Every edit, so the Ledger can keep the draft when this composer closes. */
  onDraft(draft: Draft): void
  onBusy(busy: boolean): void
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

const NO_DECISION = 'Factonio answered without the recorded decision; refresh the Ledger to check it.'

/** The idempotent single-flight post: one key per unchanged body (a retry), rotated on any edit. */
function useDecisionPost(ctx: PluginContext, initial: PostAttempt | null, onAttempt: (a: PostAttempt) => void, onBusy: (busy: boolean) => void) {
  const client = useQueryClient()
  const inflightRef = useRef(false)
  const attemptRef = useRef<PostAttempt | null>(initial)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const post = async (body: Record<string, unknown>): Promise<LedgerItem | null> => {
    if (inflightRef.current) return null
    inflightRef.current = true
    const sig = JSON.stringify(body)
    const prev = attemptRef.current
    const key = prev?.sig === sig ? prev.key : newIdempotencyKey()
    attemptRef.current = { sig, key }
    onAttempt({ sig, key })
    setBusy(true)
    onBusy(true)
    setError(null)
    try {
      const res: Partial<TrailDecisionResponseV2> | null = await postTrailDecision(ctx, { ...body, idempotency_key: key })
      client.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)
      if (typeof res?.decision?.id === 'string') return res.decision
      setError(NO_DECISION)
      return null
    } catch (err) {
      setError(parseV2Error(err).message)
      return null
    } finally {
      inflightRef.current = false
      setBusy(false)
      onBusy(false)
    }
  }
  return { post, busy, error }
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
    <select className="fc2-in" name="phase" value={draft.phase} disabled={disabled} aria-required="true" {...invalid(error, 'fc2-led-phase-err')} onChange={(e: ChangeEvent<HTMLSelectElement>) => set({ phase: String(e.target.value) })}>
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

/** "Add note or correction" / "Issue override…": an inline form posting `POST /v2/trail/decisions`. */
export function Composer({ ctx, mode, target, phases, scope, base, initial, restored, attempt, onAttempt, onDraft, onBusy, onClose, onSaved }: ComposerProps) {
  const [draft, setDraft] = useState<Draft>(initial)
  const [shown, setShown] = useState<DraftErrors>({})
  const [guard, setGuard] = useState(false)
  const send = useDecisionPost(ctx, attempt, onAttempt, onBusy)
  // Edits made while a post is in flight would be lost when it succeeds and clears the draft.
  const locked = send.busy
  // Keeping the draft is idempotent, so a replayed updater is harmless.
  const set = (patch: Partial<Draft>) => setDraft(d => {
    const next = { ...d, ...patch }
    onDraft(next)
    return next
  })
  const requestClose = () => {
    if (send.busy) return
    if (isDirty(draft, base)) setGuard(true)
    else onClose(false)
  }
  const submit = async (e?: FormEvent) => {
    e?.preventDefault?.()
    const errors = draftErrors(draft, phases)
    setShown(errors)
    if (Object.keys(errors).length > 0) return
    const saved = await send.post(decisionBody(draft, target, scope))
    if (saved === null) return
    host.notify({ kind: 'success', message: SAVED[draft.kind] ?? 'Decision recorded' })
    onSaved(saved)
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape') return
    e.preventDefault?.()
    requestClose()
  }
  return <form className="fc2-led-composer" data-mode={mode} aria-labelledby="fc2-led-composer-title" noValidate onKeyDown={onKeyDown} onSubmit={(e: FormEvent) => { void submit(e) }}>
    <h3 key="h" id="fc2-led-composer-title" className="fc2-led-composer-title">{TITLES[mode]}</h3>
    <p key="s" className="fc2-help">{SUBS[mode]}</p>
    {restored ? <p key="r" className="fc2-note fc2-led-restored" role="status">{'Draft restored from earlier.'}</p> : null}
    <Target key="t" target={target} />
    <KindPicker key="k" draft={draft} hasTarget={target !== null} disabled={locked} set={set} />
    <Field key="why" label={draft.kind === 'override' ? 'Reason' : 'Text'} required error={shown.why} id="fc2-led-why-err">
      <textarea className="fc2-in" name="why" rows={3} maxLength={WHY_MAX} aria-required="true" value={draft.why} disabled={locked} {...invalid(shown.why, 'fc2-led-why-err')} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => set({ why: String(e.target.value) })} />
    </Field>
    <PhaseSelect key="phase" draft={draft} phases={phases} error={shown.phase} disabled={locked} set={set} />
    <OverrideFields key="ov" draft={draft} target={target} errors={shown} disabled={locked} set={set} />
    <EvidenceRows key="ev" rows={draft.evidence} error={shown.evidence} required={draft.kind === 'override'} disabled={locked} onChange={evidence => set({ evidence })} />
    {send.error === null ? null : <p key="err" className="fc2-err" role="alert">{send.error}</p>}
    {guard
      ? <GuardBar key="guard" setGuard={setGuard} onClose={onClose} />
      : <div key="row" className="fc2-act-row">
          <button key="ok" type="submit" className="fc2-btn fc2-btn--pri" data-action="save" disabled={send.busy} aria-busy={send.busy ? 'true' : 'false'} onClick={(e: FormEvent) => { void submit(e) }}>{submitLabel(draft)}</button>
          <button key="no" type="button" className="fc2-btn" data-action="cancel" disabled={send.busy} onClick={requestClose}>{'Cancel'}</button>
        </div>}
  </form>
}
