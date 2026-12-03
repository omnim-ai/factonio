import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, ReactNode, SyntheticEvent } from 'react'
import { postTrailDecision, useAction, useDecisionAttempt } from '../../api/queries'
import { useRef, useState } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { ConfirmModal } from '../../components/ConfirmModal'
import { Icon } from '../../components/Icons'
import { InlineSpans } from '../../components/InlineCode'
import { barrierStr, cardText } from '../../pure/barrier'
import { HUMAN_PHASE_OPTIONS, decisionAttribution, decisionPresetOptions, isDecisionPreset, isRiskyDecision, logDecisionDraft } from '../../pure/decisions'
import { phaseDisplayLabel } from '../../pure/formatters'
import { decisionTitleSpans, inlineTextSpans } from '../../pure/labels'
import { OPTIONAL_DECISION_FIELDS, humanDecisionBody, validateDecisionDraft } from '../../pure/trail'
import type { ApiError, TrailDecision } from '../../types/domain'

/** The Log / Supersede decision form: every field is the text the user typed, plus the confirm box. */
type DecisionFormDraft = {
  phase: string
  decision: string
  why: string
  result: string
  repo: string
  workstream: string
  card_id: string
  evidence: string
  confirm: boolean
}
type DecisionTextField = Exclude<keyof DecisionFormDraft, 'confirm'>
type FormControlEl = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement

/** Props every form control receives from `field()`. */
interface DecisionControlProps {
  id: string
  name: DecisionTextField
  disabled: boolean
  'aria-invalid': 'true' | undefined
  'aria-describedby': string | undefined
  value: string
  onChange: (ev: ChangeEvent<FormControlEl>) => void
}
type DecisionControl = (props: DecisionControlProps) => ReactNode
interface ControlExtra {
  mono?: boolean
  placeholder?: string
  ref?: (el: FormControlEl | null) => void
}

// The Log button arms only once the required fields are filled and the confirmation is ticked.
const isDecisionReady = (form: DecisionFormDraft) => !!form.confirm && !!form.phase && !!String(form.decision ?? '').trim() && !!String(form.why ?? '').trim()

function renderDecisionError(err: ApiError | null) {
  if (!err) return null
  return <Banner key="err" tone="bad" title={err.status ? `Not recorded (${err.status}).` : 'Not recorded.'}>
    {`${err.status ? err.detail : 'Network error.'} Nothing was logged. Your entries are kept.`}
  </Banner>
}

function renderSupersedeQuote(target: TrailDecision | null) {
  if (!target) return null
  return <blockquote key="q" className="fc-m-quote" data-target={target.id}>
    <b><InlineSpans spans={decisionTitleSpans(target.decision)} /></b>
    {` · ${target.phase ? phaseDisplayLabel(target.phase) : '—'} · ${cardText(target.result, '—') ?? '—'} · `}
    <code>{target.id}</code>
    {barrierStr(target.why) ? [<br key="br" />, <InlineSpans key="w" spans={inlineTextSpans(target.why)} />] : null}
  </blockquote>
}

// POST /trail/decisions answers `{ decision }`; any other answer logs without a row to jump to.
function appendedDecisionOf(result: unknown): TrailDecision | null {
  const decision: unknown = result && typeof result === 'object' && 'decision' in result ? result.decision : null
  return decision && typeof decision === 'object' ? (decision as TrailDecision) : null
}

const decisionModalCopy = (target: TrailDecision | null) => (target
  ? { title: 'Supersede decision', sub: 'Record a correction. The original stays in the Decision Trail, shown struck through beneath yours.' }
  : { title: 'Log decision', sub: 'Record a human decision in the Decision Trail.' })

const CUSTOM_DECISION = '__custom'

interface DecisionPickerProps {
  value: string
  custom: boolean
  disabled: boolean
  error: string | undefined
  onPick: (choice: string) => void
  onCode: (code: string) => void
}

function decisionPickerHint(value: string, custom: boolean): ReactNode {
  if (custom) return 'A short code without spaces, e.g. override_gate.'
  return value ? ['Recorded as ', <code key="c">{value}</code>] : 'Pick a preset, or Custom code… for anything else.'
}

// Human-readable presets mapped to canonical wire codes; `Custom code…` reveals a free-text code.
function DecisionPicker({ value, custom, disabled, error, onPick, onCode }: DecisionPickerProps) {
  const describedBy = error ? 'fc-hd-decision-e' : 'fc-hd-decision-h'
  return <div className="fc-field" data-field="decision">
    <label htmlFor="fc-hd-decision_preset">{'Decision'}</label>
    <select id="fc-hd-decision_preset" name="decision_preset" className="fc-input" disabled={disabled} value={custom ? CUSTOM_DECISION : isDecisionPreset(value) ? value : ''} aria-invalid={error && !custom ? 'true' : undefined} aria-describedby={describedBy} onChange={(ev: ChangeEvent<HTMLSelectElement>) => onPick(ev?.target?.value ?? '')}>
      {[
          <option key="__none" value="">{'Choose a decision…'}</option>,
          ...decisionPresetOptions().map(o => <option key={o.code} value={o.code}>{o.label}</option>),
          <option key={CUSTOM_DECISION} value={CUSTOM_DECISION}>{'Custom code…'}</option>
        ]}
    </select>
    {custom
        ? <input id="fc-hd-decision" name="decision" className="fc-input fc-mono" type="text" spellCheck={false} autoComplete="off" placeholder="override_gate" aria-label="Decision code" disabled={disabled} aria-invalid={error ? 'true' : undefined} aria-describedby={describedBy} value={value} onChange={(ev: ChangeEvent<HTMLInputElement>) => onCode(ev?.target?.value ?? '')} />
        : null}
    {error
        ? <span className="fc-field-err" id="fc-hd-decision-e">{error}</span>
        : <span className="fc-field-hint" id="fc-hd-decision-h">{decisionPickerHint(value, custom)}</span>}
  </div>
}

const hasDecisionContext = (target: TrailDecision | null) => !!(target && (target.repo_slug || target.workstream || target.card_id))

export function LogDecisionModal({ ctx, target, workstream, repoOpts, workstreamOpts, onClose, onAppended }: { ctx: PluginContext; target: TrailDecision | null; workstream: string; repoOpts: string[]; workstreamOpts: string[]; onClose: () => void; onAppended: (row: TrailDecision | null, target: TrailDecision | null) => void }) {
  const [form, setForm] = useState<DecisionFormDraft>(() => logDecisionDraft(target, workstream))
  const [tried, setTried] = useState(false)
  const [moreOpen, setMoreOpen] = useState(() => hasDecisionContext(target))
  const [custom, setCustom] = useState(() => !!form.decision && !isDecisionPreset(form.decision))
  const [state, run] = useAction()
  const phaseRef = useRef<HTMLSelectElement | null>(null)
  const goRef = useRef<HTMLButtonElement | null>(null)
  const cancelRef = useRef<HTMLButtonElement | null>(null)
  const optionalRefs = useRef<Record<string, FormControlEl | null>>({})
  // One idempotency key per unchanged draft: a retry reuses it, an edit rotates it, success / cancel clear it.
  const attempt = useDecisionAttempt()
  const busy = state.status === 'busy'
  const errors: Record<string, string | undefined> = tried ? validateDecisionDraft(form) : {}
  const set = <K extends keyof DecisionFormDraft>(k: K, v: DecisionFormDraft[K]) => setForm(prev => ({ ...prev, [k]: v }))
  const ready = isDecisionReady(form)
  const pickDecision = (choice: string) => {
    const toCustom = choice === CUSTOM_DECISION
    setCustom(toCustom)
    set('decision', toCustom ? '' : choice)
  }
  // An invalid optional field is hidden in the disclosure: open it and focus the field.
  const revealOptionalError = (found: Record<string, unknown>) => {
    const optionalErr = OPTIONAL_DECISION_FIELDS.find(k => found[k])
    if (!optionalErr) return
    setMoreOpen(true)
    try { optionalRefs.current[optionalErr]?.focus?.() } catch { /* focus is best-effort */ }
  }
  const submit = async (e?: SyntheticEvent) => {
    e?.preventDefault?.()
    if (busy) return
    setTried(true)
    const found = validateDecisionDraft(form)
    revealOptionalError(found)
    if (Object.keys(found).length || !form.confirm) return
    const body = humanDecisionBody(form, target)
    const key = attempt.keyFor(body)
    const res = await run(() => postTrailDecision(ctx, body, key))
    if (!res.ok) return
    attempt.clear()
    onAppended(appendedDecisionOf(res.result), target)
  }
  const close = () => {
    attempt.clear()
    onClose()
  }
  const field = (name: DecisionTextField, label: string, control: DecisionControl, { hint, full }: { hint?: string; full?: boolean } = {}) => <div key={name} className={full ? 'fc-field fc-full' : 'fc-field'} data-field={name}>
    <label htmlFor={`fc-hd-${name}`}>{label}</label>
    {control({
        id: `fc-hd-${name}`,
        name,
        disabled: busy,
        'aria-invalid': errors[name] ? 'true' : undefined,
        'aria-describedby': errors[name] ? `fc-hd-${name}-e` : undefined,
        value: form[name],
        onChange: (ev: ChangeEvent<FormControlEl>) => set(name, ev?.target?.value ?? '')
      })}
    {errors[name] ? <span className="fc-field-err" id={`fc-hd-${name}-e`}>{errors[name]}</span> : hint ? <span className="fc-field-hint">{hint}</span> : null}
  </div>
  const refFor = (name: string) => (el: FormControlEl | null) => { optionalRefs.current[name] = el }
  const input = (extra: ControlExtra = {}): DecisionControl => props => <input {...props} ref={extra.ref} className={`fc-input${extra.mono ? ' fc-mono' : ''}`} type="text" spellCheck={false} autoComplete="off" placeholder={extra.placeholder} />
  const textarea = (rows: number, extra: ControlExtra = {}): DecisionControl => props => <textarea {...props} ref={extra.ref} className={`fc-input${extra.mono ? ' fc-mono' : ''}`} rows={rows} placeholder={extra.placeholder} />
  // Known options first; a value outside them (e.g. prefilled from a superseded row) stays selectable.
  const choice = (opts: string[], current: string, label: (o: string) => string, none: string): DecisionControl => props => <select {...props} ref={refFor(props.name)} className="fc-input fc-mono">
    {[
      <option key="__none" value="">{none}</option>,
      ...[...new Set([...(Array.isArray(opts) ? opts : []), ...(current ? [current] : [])])].map(o => <option key={o} value={o}>{label(o)}</option>)
    ]}
  </select>
  const err: ApiError | null = state.status === 'error' ? state.error : null
  const formValues: Record<string, unknown> = form
  const optionalSet = OPTIONAL_DECISION_FIELDS.filter(k => String(formValues[k] ?? '').trim()).length
  const copy = decisionModalCopy(target)
  return <ConfirmModal id="fc-hd" title={copy.title} sub={copy.sub} busy={busy} onClose={close} initialFocusRef={phaseRef} lastRef={[goRef, cancelRef]} foot={(close: () => void) => [
      <span key="s" className="fc-spacer" />,
      <button key="c" type="button" className="fc-btn" ref={cancelRef} data-action="cancel-modal" disabled={busy} onClick={close}>
        {'Cancel'}
      </button>,
      <button key="go" type="button" className="fc-btn fc-btn--primary" ref={goRef} data-action="append-decision" disabled={busy || !ready} onClick={submit}>
        {busy ? <span key="sp" className="fc-spin" aria-hidden="true" /> : null}
        {busy ? 'Logging…' : 'Log decision'}
      </button>
    ]}>
    <form className="fc-m-form" noValidate={true} onSubmit={submit}>
      {renderDecisionError(err)}
      {renderSupersedeQuote(target)}
      <div key="g1" className="fc-m-grid2">
        {field('phase', 'Phase', props => <select {...props} ref={phaseRef} className="fc-input">
              {[
                  <option key="__none" value="">{'Select phase…'}</option>,
                  ...HUMAN_PHASE_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)
                ]}
            </select>)}
        <DecisionPicker key="decision" value={form.decision} custom={custom} disabled={busy} error={errors.decision} onPick={pickDecision} onCode={(code: string) => set('decision', code)} />
      </div>
      {field('why', 'Why', textarea(3, { placeholder: 'The reason a future reader needs' }))}
      <details key="more" className="fc-disc" data-field="context" open={moreOpen} onToggle={(ev: SyntheticEvent<HTMLDetailsElement>) => { if (typeof ev?.currentTarget?.open === 'boolean' && ev.currentTarget.open !== moreOpen) setMoreOpen(ev.currentTarget.open) }}>
        <summary key="s" data-action="toggle-context" aria-expanded={`${moreOpen}`} onClick={(ev?: SyntheticEvent) => { ev?.preventDefault?.(); setMoreOpen(!moreOpen) }}>
          <Icon key="c" name="chev" size={11} className="fc-disc-chev" />
          {'Context & evidence (optional)'}
          {optionalSet ? <span key="n" className="fc-disc-n">{`${optionalSet} set`}</span> : null}
        </summary>
        <div key="b" className="fc-disc-body">
          {field('result', 'Result', input({ placeholder: 'approved', ref: refFor('result') }))}
          {field('card_id', 'Card ID', input({ mono: true, placeholder: 't_…', ref: refFor('card_id') }))}
          {field('repo', 'Repository', choice(repoOpts, form.repo, (o: string) => o, 'None'))}
          {field('workstream', 'Workstream', choice(workstreamOpts, form.workstream, (o: string) => o, 'None'))}
          {field('evidence', 'Evidence JSON', textarea(3, { mono: true, placeholder: '{"pr_number": 44}', ref: refFor('evidence') }), { hint: 'A JSON object, up to 16 KB.', full: true })}
        </div>
      </details>
      <p key="attr" className="fc-hd-attr" data-field="attribution">
        <Icon name="person" size={11} />
        {decisionAttribution(form)}
      </p>
      <label key="ok" className="fc-chk fc-chk--wrap fc-confirm" data-tone={isRiskyDecision(form.decision) ? 'warn' : undefined}>
        <input type="checkbox" data-field="confirm" checked={!!form.confirm} disabled={busy} onChange={(ev: ChangeEvent<HTMLInputElement>) => set('confirm', !!ev?.target?.checked)} />
        <span>{'I confirm this decision is attributed to me in the Decision Trail (append-only; can be superseded later).'}</span>
      </label>
    </form>
  </ConfirmModal>
}
