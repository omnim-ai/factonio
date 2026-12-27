import type { PluginContext } from '@hermes/plugin-sdk'
import { actionId, useActionExecutor, useFailedPosts } from '../api/actions'
import { isCountersign, offered } from '../api/actionOffer'
import { useCarried } from '../api/carried'
import { useFocusWhen } from '../api/host'
import type { Go } from '../api/host'
import { useRef } from '../api/runtime'
import { useRequestScope } from '../api/scope'
import type { ActionV2 } from '../types/api.generated'
import { ErrorLine, HOLD_HINT, InputField, ProgressLine, btn, carryKey, density, domId, holdsFocus, useActionRun, useHold } from './actionParts'
import type { FocusRef, Focusable, Shared } from './actionParts'
import { marked } from './Marked'
import { Opener } from './Opener'
import { Receipt, Spent } from './Receipt'
import { ReasonedHold } from './ReasonedHold'
import { SHA_PREFIX_LEN, shaPrefix } from './sha'
import { useActionForm } from './useActionForm'

export { HOLD_MS, InputField } from './actionParts'
export { SHA_PREFIX_LEN, shaPrefix } from './sha'
export const SHA_MISMATCH = 'That SHA does not match'

const typedPrefix = (typed: string) => typed.trim().toLowerCase().slice(0, SHA_PREFIX_LEN)

/** `compact`: the sidebar's small buttons. */
export type ActionDensity = 'regular' | 'compact'

function DisabledAction({ ctx, action, compact, name, focus, rootRef }: Shared) {
  const busy = useActionExecutor(ctx).busy(action)
  const reason = domId(action, 'reason')
  const why = action.disabled_reason ?? 'Not available right now.'
  // A failure that opens with the reason already explains the disabled button: say it once.
  const failed = useFailedPosts(ctx).get(actionId(action))
  const said = failed?.startsWith(why) === true
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  return <div ref={rootRef} className="fc2-act" data-kind={action.kind} data-offer={actionId(action)} data-state="disabled" data-density={density(compact)}>
    <button key="b" ref={ref} type="button" className={btn(compact)} disabled aria-label={name} aria-describedby={reason}>{marked(action.label)}</button>
    {said ? null : <p key="r" id={reason} className="fc2-act-reason">{marked(why)}</p>}
    <ProgressLine key="p" text={busy ? 'Sending\u2026' : null} />
    <ErrorLine key="e" id={said ? reason : undefined} error={failed} />
  </div>
}

/** What a plain action reads while its request is outstanding, where it differs from its label. */
const BUSY_LABEL: Readonly<Partial<Record<string, string>>> = { refresh_gate: 'Refreshing gate\u2026' }

function PlainAction(p: Shared) {
  const { action, compact, name, focus, explain, help } = p
  const r = useActionRun(p)
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  const helpId = help ? domId(action, 'help') : undefined
  // While outstanding it stays focusable (aria-disabled, not disabled) and ignores further activation.
  return <div ref={p.rootRef} className="fc2-act" data-kind={action.kind} data-offer={actionId(action)} data-confirmation="none" data-density={density(compact)}>
    <button key="b" ref={ref} type="button" className={btn(compact)} data-action="run" title={help ? undefined : action.consequence_label} aria-label={name} aria-describedby={helpId}
      aria-disabled={r.busy ? 'true' : undefined} aria-busy={r.own ? 'true' : 'false'} onClick={() => { if (!r.busy) void r.run({}) }}>
      {r.own ? BUSY_LABEL[action.kind] ?? marked(action.label) : marked(action.label)}
    </button>
    <ProgressLine key="p" text={BUSY_LABEL[action.kind] === undefined ? r.progress : null} />
    {help || explain === true ? <p key="c" id={helpId} className="fc2-help" data-part="consequence">{marked(action.consequence_label)}</p> : null}
    <ErrorLine key="e" error={r.error} />
  </div>
}

function ConfirmAction(p: Shared) {
  const { action, compact, name } = p
  const f = useActionForm(p)
  const first = action.inputs.length > 0
  if (!f.open) return <Opener p={p} {...f} onOpen={f.show} />
  const confirm = async () => {
    const out = await f.run(f.values)
    if (out === 'done') {
      f.close()
      f.clear()
    } else if (out === 'invalid' || holdsFocus(p.rootRef.current)) {
      f.toField()  // a sent request that failed never takes back focus the owner moved elsewhere
    }
  }
  return <div ref={p.rootRef} className="fc2-act fc2-confirm" data-kind={action.kind} data-offer={actionId(action)} data-confirmation="confirm" data-density={density(compact)} role="group" aria-label={name ?? action.label}>
    <p key="c" className="fc2-act-consequence">{marked(action.consequence_label)}</p>
    {action.inputs.map((input, i) => <InputField key={input.name} id={domId(action, `in-${input.name}`)} input={input} value={f.values[input.name] ?? ''} error={f.fields[input.name]} inputRef={i === 0 ? f.inputRef : undefined}
      onChange={v => f.edit(input.name, v)} />)}
    <div key="row" className="fc2-act-row">
      <button key="ok" ref={first ? undefined : f.inputRef} type="button" className={btn(compact, ' fc2-btn--pri')} data-action="confirm" aria-disabled={f.busy ? 'true' : undefined} aria-busy={f.own ? 'true' : 'false'} onClick={() => { if (!f.busy) void confirm() }}>{'Confirm'}</button>
      <button key="no" type="button" className={btn(compact)} data-action="cancel" onClick={f.close}>{'Cancel'}</button>
    </div>
    <ProgressLine key="p" text={f.progress} />
    <ErrorLine key="e" error={f.error} />
  </div>
}

function ShaField({ p, what, onMatch, inputRef }: { p: Shared; what: string; onMatch: () => void; inputRef: FocusRef | undefined }) {
  const { action } = p
  const [sha, setSha] = useCarried<string>(p.ctx, carryKey(p, 'sha'), '')
  const prefix = shaPrefix(action.pins)
  const matches = (typed: string) => prefix !== null && typed.trim().length >= SHA_PREFIX_LEN && typedPrefix(typed) === prefix
  const onSha = (typed: string) => {
    if (matches(typed) && !matches(sha)) onMatch()
    setSha(typed)
  }
  const mismatch = sha.trim().length >= SHA_PREFIX_LEN && !matches(sha)
  return <label className="fc2-field">
    <span key="l" className="fc2-label">{`First ${SHA_PREFIX_LEN} characters of the ${what}`}</span>
    <input key="i" ref={inputRef} id={domId(action, 'sha')} type="text" className="fc2-in fc2-mono" data-action="sha" value={sha} maxLength={64} spellCheck={false} autoComplete="off" aria-invalid={mismatch ? 'true' : 'false'} onChange={e => onSha(String(e.target.value))} />
    {mismatch ? <span key="e" className="fc2-err" role="alert">{SHA_MISMATCH}</span> : null}
  </label>
}

function TypeInstead({ what, onOpen }: { what: string; onOpen: () => void }) {
  return <button type="button" className="fc2-link fc2-act-alt" data-action="type-sha" aria-expanded="false" onClick={onOpen}>{`Type ${what === 'head SHA' ? 'SHA' : 'digest'} instead`}</button>
}

/** What a typed prefix must match: the head SHA when pinned, else the digest. */
const pinWhat = (pins: ActionV2['pins']) => (typeof pins['expected_head_sha'] === 'string' ? 'head SHA' : 'digest')

function HoldAction(p: Shared) {
  const { action, compact, name, focus } = p
  const r = useActionRun(p)
  const hold = useHold(() => { void r.run({}) }, r)
  // The typed alternative sits behind "Type SHA instead" at every density, so the row stays one button high; the
  // opened field takes focus (and keeps it on a reveal, its typed text kept), otherwise the hold button does.
  const [typing, setTyping] = useCarried<Go | null>(p.ctx, carryKey(p, 'typing'), null)
  const typed = shaPrefix(action.pins) !== null
  const field = typed ? typing : null
  const fieldOpen = field !== null
  const ref = useFocusWhen<Focusable>(focus, field)
  const help = domId(action, 'help')
  const what = pinWhat(action.pins)
  const holdButton = <button key="b" ref={fieldOpen ? undefined : ref} type="button" className={btn(compact, ' fc2-hold')} data-action="hold" data-holding={hold.holding ? 'true' : 'false'} aria-disabled={r.busy ? 'true' : undefined} aria-busy={r.own ? 'true' : 'false'} aria-label={name} aria-describedby={help} {...hold.handlers}>
    {marked(action.label)}
  </button>
  return <div ref={p.rootRef} className="fc2-act" data-kind={action.kind} data-offer={actionId(action)} data-confirmation="hold_or_sha" data-density={density(compact)}>
    <div key="row" className="fc2-act-row">{holdButton}{typed && typing === null ? <TypeInstead key="alt" what={what} onOpen={() => setTyping({})} /> : null}</div>
    <p key="h" id={help} className="fc2-help">{marked(`${action.consequence_label} `)}<span key="s" role="status">{hold.hint === 'refreshing' ? HOLD_HINT.refreshing : 'Press and hold for 1 second.'}</span></p>
    {fieldOpen ? <ShaField key="s" p={p} what={what} onMatch={() => { void r.run({}) }} inputRef={ref} /> : null}
    <ProgressLine key="p" text={r.progress} />
    <ErrorLine key="e" error={r.error} />
  </div>
}

/** The control of one offer that may still be sent. */
function Offer(p: Shared) {
  const { action } = p
  if (!action.enabled) return <DisabledAction {...p} />
  if (action.confirmation === 'none') return <PlainAction {...p} />
  if (action.confirmation !== 'hold_or_sha') return <ConfirmAction {...p} />
  // Any change of what is reviewed starts over: no typed reason or SHA outlives the terms it was typed for.
  return isCountersign(action.kind) || action.inputs.length > 0
    ? <ReasonedHold key={`${actionId(action)} ${action.consequence_label}`} {...p} /> : <HoldAction {...p} />
}

/**
 * One server-served `ActionV2`: label and consequence from the descriptor; `none` posts on click, `confirm`
 * opens an inline confirm step with its `inputs[]`, `hold_or_sha` posts after a 1 s hold or a typed SHA
 * prefix (the typed field behind a `Type SHA instead` toggle; `density="compact"`: small buttons), and with a reason to
 * give (every countersign) opens its review first (`ReasonedHold`). A disabled
 * action shows its server `disabled_reason`, and a failure of its own last post that says more; any unknown confirmation confirms.
 * Every copy shows the one progress of its decision, and once recorded its receipt in place of the offer (`Receipt`;
 * the decision's other choices say so and stay inert). `target` names what the action
 * acts on in the main button's accessible name; a changed truthy `focus` focuses that button (an open form: its
 * first field, else Confirm). `onDone` receives a successful post's served result; `explain` shows a `none`
 * action's consequence under its button; `help`: a one-click action shows its consequence as visible text
 * describing the button.
 */
export function ActionControl({ ctx, action: served, density: d = 'regular', target, focus, onDone, explain, help = false }: { ctx: PluginContext; action: ActionV2; density?: ActionDensity; target?: string | undefined; focus?: unknown
  onDone?: (result: unknown) => void; explain?: boolean; help?: boolean }) {
  const rootRef = useRef<HTMLDivElement | null>(null)
  const handoffRef = useRef(false)
  const action = offered(served)
  const settled = useActionExecutor(ctx).settled(action)
  const scope = useRequestScope()
  const shared: Shared = { ctx, action, compact: d === 'compact', name: target ? `${action.label}: ${target}` : undefined, focus, onDone, explain, help, rootRef, handoffRef }
  // Another connection or profile is another target: nothing typed or held for one carries over to it.
  // Once a fresh read agrees, what it serves wins: an action it disables says why again.
  if (settled === null || (settled.phase === 'reconciled' && !action.enabled)) return <Offer key={scope} {...shared} />
  return settled.mine ? <Receipt {...shared} settled={settled} /> : <Spent {...shared} settled={settled} />
}
