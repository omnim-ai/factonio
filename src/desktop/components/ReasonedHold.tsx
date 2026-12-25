// A held confirmation that needs a reason (every owner countersign): its full target, what it accepts and why, then a
// continuous 1 s hold or, without any timing, the head SHA typed beside its own Confirm. Both send the same request.
import { useFocusWhen } from '../api/host'
import { useState } from '../api/runtime'
import type { ActionV2 } from '../types/api.generated'
import { ErrorLine, InputField, ProgressLine, btn, density, domId, useActionRun, useHold } from './actionParts'
import type { Focusable, Shared } from './actionParts'
import { CHEVRON } from './Disclosure'
import { marked } from './Marked'
import { Opener } from './Opener'
import { SHA_PREFIX_LEN, namesHead } from './sha'

const pin = (pins: ActionV2['pins'], name: string): string => String(pins[name] ?? '')

/** The served target in full: Repository, Change or branch, and the head it is pinned to. */
function Target({ pins }: { pins: ActionV2['pins'] }) {
  const change = pins['change_id']
  const rows = [['Repository', pin(pins, 'repo')], typeof change === 'number' ? ['Change', `#${change}`] : ['Branch', pin(pins, 'change_id')], ['Head', pin(pins, 'expected_head_sha')]] as const
  return <dl className="fc2-act-target">
    {rows.map(([term, value]) => <div key={term}><dt key="t">{term}</dt><dd key="d" className={term === 'Head' ? 'fc2-mono' : undefined}>{marked(value ?? '')}</dd></div>)}
  </dl>
}

const HINT = { idle: 'Release early to cancel.', holding: 'Holding. Release to cancel.', canceled: 'Canceled. Nothing was sent.' } as const

interface TypedProps { action: ActionV2; compact: boolean; busy: boolean; onConfirm: () => Promise<boolean> }

/** `Confirm without holding`: a labeled SHA and its own Confirm; typing never submits. */
function TypedConfirm({ action, compact, busy, onConfirm }: TypedProps) {
  const [open, setOpen] = useState(false)
  const [sha, setSha] = useState('')
  const [tried, setTried] = useState(false)
  const head = pin(action.pins, 'expected_head_sha')
  const short = head.slice(0, SHA_PREFIX_LEN).toLowerCase()
  const matches = namesHead(sha, head)
  const wrong = !matches && (tried || sha.trim().length >= SHA_PREFIX_LEN)
  const body = domId(action, 'typed')
  const confirm = () => {
    if (busy) return
    setTried(!matches)
    if (!matches) return
    void onConfirm().then(sent => { if (sent) setSha('') })  // typed consent is for one request
  }
  return <div className="fc2-act-typed">
    <button key="t" type="button" className="fc2-disc-btn" data-action="type-sha" aria-expanded={open ? 'true' : 'false'} aria-controls={open ? body : undefined} onClick={() => setOpen(!open)}>{CHEVRON}<span key="l">{'Confirm without holding'}</span></button>
    {open ? <div key="b" id={body} className="fc2-act-typed-body">
      <label key="f" className="fc2-field">
        <span key="l" className="fc2-label">{'Head SHA: type '}<code key="c" className="fc2-mono">{short}</code>{' or the full SHA'}</span>
        <input key="i" type="text" className="fc2-in fc2-mono" data-action="sha" value={sha} maxLength={100} spellCheck={false} autoComplete="off" aria-invalid={wrong ? 'true' : 'false'} aria-describedby={wrong ? `${body}-e` : undefined}
          onChange={e => { setTried(false); setSha(String(e.target.value)) }} />
      </label>
      {wrong ? <p key="e" id={`${body}-e`} className="fc2-err" role="alert">{`That is not this head. Type ${short} or the full SHA shown above.`}</p> : null}
      <button key="c" type="button" className={btn(compact)} data-action="confirm-sha" aria-disabled={busy ? 'true' : undefined} onClick={confirm}>{`Confirm \u00b7 ${action.label}`}</button>
    </div> : null}
  </div>
}

/** Keyed by its terms (`ActionControl`): a changed target, review or consequence starts over, closed and empty. */
export function ReasonedHold(p: Shared) {
  const { action, compact, name, focus } = p
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<Readonly<Record<string, string>>>({})
  const [fieldFocus, setFieldFocus] = useState(0)
  const r = useActionRun(p)
  const toField = () => setFieldFocus(n => n + 1)
  const complete = (): boolean => {
    const ok = r.check(values)
    if (!ok) toField()
    return ok
  }
  const send = async (): Promise<boolean> => {
    if (!complete()) return false
    await r.run(values)
    return true
  }
  const hold = useHold(() => { void send() }, r.busy, complete)
  const ref = useFocusWhen<Focusable>(focus, fieldFocus)
  if (!open) return <Opener p={p} {...r} inputRef={ref} onOpen={() => { setOpen(true); toField() }} />
  const hint = domId(action, 'hint')
  const edit = (input: string) => (v: string) => {
    hold.cancel()
    setValues(prev => ({ ...prev, [input]: v }))
  }
  return <div ref={p.rootRef} className="fc2-act fc2-confirm" data-kind={action.kind} data-confirmation="hold_or_sha" data-density={density(compact)} role="group" aria-label={name ?? action.label} onKeyDown={hold.escape}>
    <Target key="t" pins={action.pins} />
    <p key="c" className="fc2-act-consequence">{marked(action.consequence_label)}</p>
    {action.inputs.map((input, i) => <InputField key={input.name} id={domId(action, `in-${input.name}`)} input={input} value={values[input.name] ?? ''} error={r.fields[input.name]} inputRef={i === 0 ? ref : undefined} onChange={edit(input.name)} />)}
    <div key="row" className="fc2-act-row">
      <button key="h" type="button" className={btn(compact, ' fc2-btn--pri fc2-hold')} data-action="hold" data-holding={hold.holding ? 'true' : 'false'} aria-disabled={r.busy ? 'true' : undefined} aria-busy={r.own ? 'true' : 'false'} aria-describedby={hint} {...hold.handlers}>
        {marked(`Hold 1s \u00b7 ${action.label}`)}
      </button>
      <button key="no" type="button" className={btn(compact)} data-action="cancel" onClick={() => { hold.cancel(); setOpen(false) }}>{'Cancel'}</button>
    </div>
    <p key="g" id={hint} className="fc2-help" role="status" data-part="hold-hint">{HINT[hold.holding ? 'holding' : hold.canceled ? 'canceled' : 'idle']}</p>
    <TypedConfirm key="s" action={action} compact={compact} busy={r.busy} onConfirm={send} />
    <ProgressLine key="p" text={r.progress} />
    <ErrorLine key="e" error={r.error} />
  </div>
}
