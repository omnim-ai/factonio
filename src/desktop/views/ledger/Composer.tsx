import type { ChangeEvent, FormEvent, KeyboardEvent, ReactNode } from 'react'
import { host, useRef, useState } from '../../api/runtime'
import { Badge } from '../../components/Badge'
import type { EvidenceDraftResponse, LedgerItem, TaxonomyPhase } from '../../types/api.generated'
import { WHY_MAX, applyEvidenceDraft, decisionBody, draftErrors, isAnchored, isDirty, overrideCodes, withDefaultPhase } from './draft'
import type { ComposerMode, Draft, DraftErrors, EvidenceRow } from './draft'
import { DraftStrip, ProvenanceLine, Unverified, useEvidenceDraft } from './EvidenceDraft'
import type { DraftFeature, DraftState } from './EvidenceDraft'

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
  /** Served `evidence_keys` of `GET /v2/meta/taxonomy` (none on an older gateway): key suggestions only. */
  readonly evidenceKeys: readonly string[]
  /** `Draft from session`, when the gateway advertises `v2_evidence_draft`; only `Add evidence` offers it. */
  readonly drafting: DraftFeature | null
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

const KEYS_ID = 'fc2-led-keys'

interface EvidenceRowsProps {
  readonly rows: readonly EvidenceRow[]
  readonly error: string | undefined
  readonly required: boolean
  /** After the legend: what makes a row count, on the `Add evidence` composer. */
  readonly note: string | null
  /** Served recognized keys, offered as key suggestions; free text either way. */
  readonly keys: readonly string[]
  readonly disabled: boolean
  onChange(rows: EvidenceRow[]): void
}

function EvidenceRows({ rows, error, required, note, keys, disabled, onChange }: EvidenceRowsProps) {
  // An edited drafted row is the owner's now: a later draft keeps it.
  const edit = (i: number, patch: Partial<EvidenceRow>) => onChange(rows.map((r, j) => (j !== i ? r : { ...r, ...patch, ...(r.prov === undefined ? {} : { edited: true }) })))
  const list = keys.length > 0 ? KEYS_ID : undefined
  return <fieldset className="fc2-led-ev" {...invalid(error, 'fc2-led-ev-err')}>
    <legend key="l" className="fc2-label">
      {'Evidence'}
      {required ? <Req key="r" /> : null}
      {note === null ? null : <span key="n" className="fc2-req">{` ${note}`}</span>}
    </legend>
    {rows.map((r, i) => <div key={`row-${i}`} className="fc2-led-ev-row" data-drafted={r.prov === undefined ? undefined : 'true'}>
      <input key="k" className="fc2-in" list={list} aria-label={`Evidence ${i + 1} key`} placeholder="Key" value={r.key} disabled={disabled} onChange={(e: ChangeEvent<HTMLInputElement>) => edit(i, { key: String(e.target.value) })} />
      <input key="v" className="fc2-in" aria-label={`Evidence ${i + 1} value`} placeholder="Value" value={r.value} disabled={disabled} onChange={(e: ChangeEvent<HTMLInputElement>) => edit(i, { value: String(e.target.value) })} />
      <button key="x" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost" data-action="ev-remove" aria-label={`Remove evidence row ${i + 1}`} disabled={disabled} onClick={() => onChange(rows.filter((_r, j) => j !== i))}>{'Remove'}</button>
      {r.prov === undefined ? null : <ProvenanceLine key="p" prov={r.prov} edited={r.edited === true} />}
    </div>)}
    <button key="add" type="button" className="fc2-btn fc2-btn--sm" data-action="ev-add" disabled={disabled} onClick={() => onChange([...rows, { key: '', value: '' }])}>{'Add evidence row'}</button>
    <FieldError key="e" id="fc2-led-ev-err" text={error} />
    {list === undefined ? null : <datalist key="keys" id={KEYS_ID}>{keys.map(k => <option key={k} value={k} />)}</datalist>}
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

const TITLES: Readonly<Record<ComposerMode, string>> = { note: 'Add note or correction', override: 'Issue override', evidence: 'Add evidence', 'finding-note': 'Add note' }
const SUBS: Readonly<Record<ComposerMode, string>> = {
  note: 'A note never changes a decision. To change a gate outcome, use Issue override instead.',
  override: 'An override changes a gate outcome and stays marked as an override in the Ledger for good.',
  evidence: 'A correction supersedes this row. It closes the finding when its evidence names something checkable, such as a pull request, commit or proof command.',
  'finding-note': 'This row is reserved, so a correction cannot close its finding. A note is recorded beside it.',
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

type FormProps = Pick<ComposerProps, 'target' | 'phases' | 'phaseFeed' | 'scope' | 'base' | 'initial' | 'busy' | 'onPost' | 'onDraft' | 'onClose' | 'onSaved'>

/** The draft, its shown errors, the close guard and the single submit of one composer. */
function useComposerForm({ target, phases, phaseFeed, scope, base, initial, busy, onPost, onDraft, onClose, onSaved }: FormProps) {
  const [edited, setDraft] = useState<Draft>(initial)
  const draft = withDefaultPhase(edited, target, phases)
  const [shown, setShown] = useState<DraftErrors>({})
  const [guard, setGuard] = useState(false)
  // Live, unlike `busy` (a render-time value): true from the moment this composer posts until the post settles.
  const postingRef = useRef(false)
  // Without a served taxonomy there is no phase to choose: phase and Save wait for it.
  const waiting = !phaseFeed.cached
  // Keeping the draft is idempotent, so a replayed updater is harmless.
  const update = (next: (d: Draft) => Draft) => setDraft(d => {
    const out = next(withDefaultPhase(d, target, phases))
    onDraft(out)
    return out
  })
  const set = (patch: Partial<Draft>) => update(d => ({ ...d, ...patch }))
  const requestClose = () => {
    if (busy) return
    if (isDirty(draft, base)) setGuard(true)
    else onClose(false)
  }
  /** `beforePost` runs synchronously once the body is final, before it is posted. */
  const submit = async (e?: FormEvent, beforePost?: () => void) => {
    e?.preventDefault?.()
    if (waiting || postingRef.current) return
    const errors = draftErrors(draft, phases)
    setShown(errors)
    if (Object.keys(errors).length > 0) return
    postingRef.current = true
    beforePost?.()
    let saved: LedgerItem | null
    try {
      saved = await onPost(decisionBody(draft, target, scope))
    } finally {
      postingRef.current = false
    }
    if (saved === null) return
    host.notify({ kind: 'success', message: SAVED[draft.kind] ?? 'Decision recorded' })
    onSaved(saved)
  }
  // Edits made while a post is in flight would be lost when it succeeds and clears the draft.
  return { draft, shown, guard, setGuard, waiting, locked: busy, posting: () => postingRef.current, update, set, requestClose, submit }
}

type Form = ReturnType<typeof useComposerForm>

function TextField({ form }: { form: Form }) {
  const { draft, shown, locked, set } = form
  return <Field label={draft.kind === 'override' ? 'Reason' : 'Text'} required error={shown.why} id="fc2-led-why-err">
    <textarea className="fc2-in" name="why" rows={3} maxLength={WHY_MAX} aria-required="true" value={draft.why} disabled={locked} {...invalid(shown.why, 'fc2-led-why-err')} onChange={(e: ChangeEvent<HTMLTextAreaElement>) => set({ why: String(e.target.value) })} />
  </Field>
}

function PhaseFields({ form, phases, feed }: { form: Form; phases: readonly TaxonomyPhase[]; feed: PhaseFeed }) {
  return [
    <PhaseNotice key="pn" feed={feed} />,
    <PhaseSelect key="phase" draft={form.draft} phases={phases} error={form.shown.phase} disabled={form.locked || form.waiting} set={form.set} />,
  ]
}

function Evidence({ form, keys, note }: { form: Form; keys: readonly string[]; note: string | null }) {
  const { draft, shown, locked, set } = form
  return <EvidenceRows rows={draft.evidence} error={shown.evidence} required={draft.kind === 'override'} note={note} keys={keys} disabled={locked} onChange={evidence => set({ evidence })} />
}

/** Header (and expanded-row) composers: the target, the kind, Text, Phase, the override fields and Evidence. */
function HeaderFields({ props, form }: { props: ComposerProps; form: Form }) {
  return [
    <Target key="t" target={props.target} />,
    <KindPicker key="k" draft={form.draft} hasTarget={props.target !== null} disabled={form.locked} set={form.set} />,
    <TextField key="why" form={form} />,
    <PhaseFields key="ph" form={form} phases={props.phases} feed={props.phaseFeed} />,
    <OverrideFields key="ov" draft={form.draft} target={props.target} errors={form.shown} disabled={form.locked} set={form.set} />,
    <Evidence key="ev" form={form} keys={props.evidenceKeys} note={null} />,
  ]
}

/** `Add evidence`: the draft strip, Evidence first (with drafted provenance and `Couldn't verify`), then Text and Phase. */
function EvidenceFields({ props, form, draftState, onDraft }: { props: ComposerProps; form: Form; draftState: DraftState; onDraft: () => void }) {
  const unverified = draftState.phase === 'done' ? draftState.res.unverified : []
  return [
    props.drafting === null ? null : <DraftStrip key="d" feature={props.drafting} state={draftState} applied={form.draft.applied} disabled={form.locked} onDraft={onDraft} />,
    <Evidence key="ev" form={form} keys={props.evidenceKeys} note="(a recognized key closes the finding)" />,
    <Unverified key="u" claims={unverified} />,
    <TextField key="why" form={form} />,
    <PhaseFields key="ph" form={form} phases={props.phases} feed={props.phaseFeed} />,
  ]
}

/** `Add note` on a reserved row: Text, Phase, Evidence; no draft. */
function FindingNoteFields({ props, form }: { props: ComposerProps; form: Form }) {
  return [
    <TextField key="why" form={form} />,
    <PhaseFields key="ph" form={form} phases={props.phases} feed={props.phaseFeed} />,
    <Evidence key="ev" form={form} keys={props.evidenceKeys} note={null} />,
  ]
}

function Fields({ props, form, draftState, onDraft }: { props: ComposerProps; form: Form; draftState: DraftState; onDraft: () => void }) {
  if (props.mode === 'evidence') return <EvidenceFields props={props} form={form} draftState={draftState} onDraft={onDraft} />
  if (props.mode === 'finding-note') return <FindingNoteFields props={props} form={form} />
  return <HeaderFields props={props} form={form} />
}

/**
 * "Add note or correction" / "Issue override…" from the header, or "Add evidence" / "Add note" inside a flagged row:
 * an inline form posting `POST /v2/trail/decisions`. Drafting only fills the form; nothing posts until Save.
 */
export function Composer(props: ComposerProps) {
  const { mode, target, restored, busy, error } = props
  const form = useComposerForm(props)
  // A posted body is final: a draft answering while it is in flight must never change it (an ambiguous failure is
  // retried with the same body and idempotency key). Save cancels the draft in flight; this guard is the backstop.
  const applyDraft = (res: EvidenceDraftResponse) => { if (!form.posting()) form.update(d => applyEvidenceDraft(d, res)) }
  const draft = useEvidenceDraft(mode === 'evidence' ? props.drafting : null, target?.id ?? null, applyDraft)
  const save = (e?: FormEvent) => form.submit(e, draft.cancel)
  const runDraft = () => { if (!form.posting()) draft.run() }
  const label = submitLabel(form.draft)
  return <form className="fc2-led-composer" data-mode={mode} data-anchor={isAnchored(mode) ? 'row' : undefined} aria-labelledby="fc2-led-composer-title" noValidate
    onKeyDown={onEscape(form.requestClose)} onSubmit={(e: FormEvent) => { void save(e) }}>
    <h3 key="h" id="fc2-led-composer-title" className="fc2-led-composer-title">{TITLES[mode]}</h3>
    <p key="s" className="fc2-help">{SUBS[mode]}</p>
    {restored ? <p key="r" className="fc2-note fc2-led-restored" role="status">{'Draft restored from earlier.'}</p> : null}
    <Fields key="f" props={props} form={form} draftState={draft.state} onDraft={runDraft} />
    {error === null ? null : <p key="err" className="fc2-err" role="alert">{error}</p>}
    {form.guard
      ? <GuardBar key="guard" setGuard={form.setGuard} onClose={props.onClose} />
      : <Foot key="foot" anchored={isAnchored(mode)} label={label}>{actionRow(label, busy, form.waiting, save, form.requestClose)}</Foot>}
  </form>
}

/** The anchored composers say, beside Save, that nothing is recorded before it. */
function Foot({ anchored, label, children }: { anchored: boolean; label: string; children: ReactNode }) {
  if (!anchored) return children
  return <div className="fc2-led-foot">
    {children}
    <span key="n" className="fc2-help">{`Nothing is recorded until you click ${label}.`}</span>
  </div>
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
