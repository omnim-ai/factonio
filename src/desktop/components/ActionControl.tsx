import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, KeyboardEvent } from 'react'
import { actionExecutorFor, actionId } from '../api/actions'
import type { InputValues } from '../api/actions'
import { useEffect, useQueryClient, useState } from '../api/runtime'
import type { V2ClientError } from '../api/v2'
import type { ActionInputV2, ActionV2 } from '../types/api.generated'

export const HOLD_MS = 1000
export const SHA_PREFIX_LEN = 7
export const SHA_MISMATCH = 'That SHA does not match'

/** The lowercase hex prefix a typed SHA must match: `expected_head_sha`, else `expected_digest`; null if not hex. */
export function shaPrefix(pins: ActionV2['pins']): string | null {
  const pin = typeof pins['expected_head_sha'] === 'string' ? pins['expected_head_sha'] : pins['expected_digest']
  if (typeof pin !== 'string') return null
  const prefix = pin.slice(0, SHA_PREFIX_LEN).toLowerCase()
  return /^[0-9a-f]{7}$/.test(prefix) ? prefix : null
}

const typedPrefix = (typed: string) => typed.trim().toLowerCase().slice(0, SHA_PREFIX_LEN)

const domId = (action: ActionV2, part: string) => `fc2-act-${actionId(action).replace(/[^A-Za-z0-9_-]+/g, '-')}-${part}`

function useActionRun(ctx: PluginContext, action: ActionV2) {
  const client = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<V2ClientError | null>(null)
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({})
  const executor = actionExecutorFor(ctx)
  const [, setVersion] = useState(0)
  useEffect(() => executor.subscribe(() => setVersion(v => v + 1)), [executor])
  const run = async (values: InputValues): Promise<boolean> => {
    setBusy(true)
    setError(null)
    const out = await executor.run(action, values, client)
    setBusy(false)
    if (out.ok) {
      setFields({})
      return true
    }
    if (!('skipped' in out)) {
      setError(out.error)
      setFields(out.fields ?? {})
    }
    return false
  }
  return { busy: busy || executor.busy(action), error, fields, run }
}

const ErrorLine = ({ error }: { error: V2ClientError | null }) =>
  error ? <p className="fc2-err" role="alert">{error.message}</p> : null

function InputField({ input, value, error, onChange }: { input: ActionInputV2; value: string; error: string | undefined; onChange: (v: string) => void }) {
  const common = {
    className: 'fc2-in', name: input.name, value, maxLength: input.max_length, required: input.required,
    'aria-invalid': error ? 'true' as const : 'false' as const,
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(String(e.target.value)),
  }
  return <label className="fc2-field">
    <span key="l" className="fc2-label">
      {input.label}
      {input.required ? <span key="r" className="fc2-req">{' (required)'}</span> : null}
    </span>
    {input.type === 'multiline' ? <textarea key="i" {...common} /> : <input key="i" type="text" {...common} />}
    {error ? <span key="e" className="fc2-err">{error}</span> : null}
  </label>
}

function DisabledAction({ action }: { action: ActionV2 }) {
  const reason = domId(action, 'reason')
  return <div className="fc2-act" data-kind={action.kind} data-state="disabled">
    <button key="b" type="button" className="fc2-btn" disabled aria-describedby={reason}>{action.label}</button>
    <p key="r" id={reason} className="fc2-act-reason">{action.disabled_reason ?? 'Not available right now.'}</p>
  </div>
}

function PlainAction({ ctx, action }: { ctx: PluginContext; action: ActionV2 }) {
  const r = useActionRun(ctx, action)
  return <div className="fc2-act" data-kind={action.kind} data-confirmation="none">
    <button key="b" type="button" className="fc2-btn" data-action="run" title={action.consequence_label} disabled={r.busy} aria-busy={r.busy ? 'true' : 'false'} onClick={() => { void r.run({}) }}>
      {action.label}
    </button>
    <ErrorLine key="e" error={r.error} />
  </div>
}

function ConfirmAction({ ctx, action }: { ctx: PluginContext; action: ActionV2 }) {
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<Readonly<Record<string, string>>>({})
  const r = useActionRun(ctx, action)
  if (!open) {
    return <div className="fc2-act" data-kind={action.kind} data-confirmation="confirm">
      <button type="button" className="fc2-btn" data-action="open-confirm" aria-expanded="false" onClick={() => setOpen(true)}>{action.label}</button>
    </div>
  }
  const confirm = async () => {
    if (await r.run(values)) {
      setOpen(false)
      setValues({})
    }
  }
  return <div className="fc2-act fc2-confirm" data-kind={action.kind} data-confirmation="confirm" role="group" aria-label={action.label}>
    <p key="c" className="fc2-act-consequence">{action.consequence_label}</p>
    {action.inputs.map(input => <InputField key={input.name} input={input} value={values[input.name] ?? ''} error={r.fields[input.name]} onChange={v => setValues(prev => ({ ...prev, [input.name]: v }))} />)}
    <div key="row" className="fc2-act-row">
      <button key="ok" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm" disabled={r.busy} onClick={() => { void confirm() }}>{'Confirm'}</button>
      <button key="no" type="button" className="fc2-btn" data-action="cancel" onClick={() => setOpen(false)}>{'Cancel'}</button>
    </div>
    <ErrorLine key="e" error={r.error} />
  </div>
}

const isHoldKey = (e: KeyboardEvent) => e.key === ' ' || e.key === 'Enter'

function HoldAction({ ctx, action, holdOnly }: { ctx: PluginContext; action: ActionV2; holdOnly: boolean }) {
  const r = useActionRun(ctx, action)
  const [timer, setTimer] = useState<ReturnType<typeof setTimeout> | null>(null)
  const [sha, setSha] = useState('')
  const prefix = holdOnly ? null : shaPrefix(action.pins)
  // An armed hold dies with focus: window blur, a hidden page, a deps change and unmount all disarm it.
  useEffect(() => {
    if (timer === null) return undefined
    const doc = globalThis.document as Partial<Document> | undefined
    const drop = () => {
      clearTimeout(timer)
      setTimer(null)
    }
    const onVisibility = () => { if (doc?.visibilityState === 'hidden') drop() }
    globalThis.addEventListener?.('blur', drop)
    doc?.addEventListener?.('visibilitychange', onVisibility)
    return () => {
      clearTimeout(timer)
      globalThis.removeEventListener?.('blur', drop)
      doc?.removeEventListener?.('visibilitychange', onVisibility)
    }
  }, [timer])
  const post = () => {
    setTimer(null)
    void r.run({})
  }
  const start = () => { if (timer === null && !r.busy) setTimer(setTimeout(post, HOLD_MS)) }
  const cancel = () => {
    if (timer === null) return
    clearTimeout(timer)
    setTimer(null)
  }
  const onKey = (down: boolean) => (e: KeyboardEvent) => {
    if (!isHoldKey(e)) return
    e.preventDefault()
    if (!down) cancel()
    else if (!e.repeat) start()
  }
  const matches = (typed: string) => prefix !== null && typed.trim().length >= SHA_PREFIX_LEN && typedPrefix(typed) === prefix
  const onSha = (typed: string) => {
    if (matches(typed) && !matches(sha)) void r.run({})
    setSha(typed)
  }
  const mismatch = prefix !== null && sha.trim().length >= SHA_PREFIX_LEN && !matches(sha)
  const help = domId(action, 'help')
  const what = typeof action.pins['expected_head_sha'] === 'string' ? 'head SHA' : 'digest'
  return <div className="fc2-act" data-kind={action.kind} data-confirmation="hold_or_sha">
    <button key="b" type="button" className="fc2-btn fc2-hold" data-action="hold" data-holding={timer !== null ? 'true' : 'false'} disabled={r.busy} aria-describedby={help}
      onPointerDown={start} onPointerUp={cancel} onPointerLeave={cancel} onPointerCancel={cancel} onBlur={cancel} onKeyDown={onKey(true)} onKeyUp={onKey(false)}>
      {action.label}
    </button>
    <p key="h" id={help} className="fc2-help">
      {`${action.consequence_label} Press and hold for 1 second${prefix === null ? '.' : `, or type the first ${SHA_PREFIX_LEN} characters of the ${what}.`}`}
    </p>
    {prefix === null ? null : <label key="s" className="fc2-field">
        <span key="l" className="fc2-label">{`First ${SHA_PREFIX_LEN} characters of the ${what}`}</span>
        <input key="i" type="text" className="fc2-in fc2-mono" data-action="sha" value={sha} maxLength={64} spellCheck={false} autoComplete="off" aria-invalid={mismatch ? 'true' : 'false'} onChange={e => onSha(String(e.target.value))} />
        {mismatch ? <span key="e" className="fc2-err" role="alert">{SHA_MISMATCH}</span> : null}
      </label>}
    <ErrorLine key="e" error={r.error} />
  </div>
}

/**
 * One server-served `ActionV2`: label and consequence from the descriptor; `none` posts on click, `confirm`
 * opens an inline confirm step with its `inputs[]`, `hold_or_sha` posts after a 1 s hold or a typed SHA
 * prefix (`holdOnly`: the hold alone, no text field, for the input-free rail). A disabled action shows its server
 * `disabled_reason`; any unknown confirmation confirms.
 */
export function ActionControl({ ctx, action, holdOnly = false }: { ctx: PluginContext; action: ActionV2; holdOnly?: boolean }) {
  if (!action.enabled) return <DisabledAction action={action} />
  if (action.confirmation === 'none') return <PlainAction ctx={ctx} action={action} />
  if (action.confirmation === 'hold_or_sha') return <HoldAction ctx={ctx} action={action} holdOnly={holdOnly} />
  return <ConfirmAction ctx={ctx} action={action} />
}
