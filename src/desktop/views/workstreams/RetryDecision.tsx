// The owner's Retry-limit decision in the Inspector's owner action block (Design §7): the shipped intervention card
// with `The Retry assessment recommends`, then `Your decision` (the four served `record_retry_decision` actions, one
// row each: a 232 px button beside its served consequence, the recommended one the only primary button), then the
// Unit's other served actions without emphasis. A press replaces its row with the shipped confirm form; nothing is
// recorded before Confirm. Everything the block shows and posts comes from one assessment snapshot (`retrySnapshot`):
// the Unit's served assessment Card, its choices, and the inbox item only while it names that same Card and agrees on
// which choices are available. Drafts, the in-flight lock and a recorded decision are kept per assessment Card for this
// plugin context, so a refresh, a remount or the inbox arriving late neither erases a draft, revives a choice no longer
// served nor posts twice. A choice types a reason only where its served action asks for one (its `why` input); for any
// other the server records the assessment's recommendation as the why. A POST
// whose answer leaves it unknown whether it recorded (no HTTP answer, 405, 5xx) locks every choice of that Card until
// one direct read of the Workstream (`GET /v2/workstreams/{workstream}`) answers; a cache refresh is never that
// evidence. The server revalidates every POST: placement and availability here are never authorization.
import type { PluginContext } from '@hermes/plugin-sdk'
import { actionExecutorFor, actionId } from '../../api/actions'
import { messageOf } from '../../api/designOutcome'
import type { ActionOutcome } from '../../api/actions'
import { useFocusWhen } from '../../api/host'
import { contextMapFor, usePendingLocks, useRefusals } from '../../api/locks'
import type { PendingLocks } from '../../api/locks'
import { RETRY_KIND } from '../../api/routes'
import { InputField } from '../../components/ActionControl'
import { focusIsFree, holdsFocus } from '../../components/actionParts'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import { V2_KEY, getWorkstream, parseV2Error } from '../../api/v2'
import type { V2ClientError } from '../../api/v2'
import type { ActionV2, InboxItemV2, UnitDetailV2 } from '../../types/api.generated'
import { InterventionCard } from '../inbox/InterventionCard'
import type { DecisionSlot } from '../inbox/InterventionCard'
import { servedRetryDetail } from '../rail/RetryStage'
import { closeOnEscape } from '../repos/EditorBars'
import { Actions } from './StagePanels'
import type { Keep } from '../../components/Disclosure'

export const DECISION_KIND = 'record_retry_decision'
const LOCK = 'retry-decision'
/** Assessment Cards this context recorded a decision on: never offered again (the server consumed them). */
const RECORDED = 'retry-decision-recorded'
/** Assessment Cards whose last POST may or may not have recorded: no choice until a direct read answers. */
const UNKNOWN = 'retry-decision-unknown'
/** Assessment Cards a direct read showed no longer take a choice (decided, replaced or gone). */
const CLOSED = 'retry-decision-closed'
/** The server's message after a recorded decision, per assessment Card. */
const RESULT = 'retry-decision-result'
export const TRAIL_NOTICE = 'Your decision is recorded once on the Decision Trail and cannot be changed.'
const RECOMMENDED = 'Recommended by the Retry assessment.'
export const OTHER_ASSESSMENT = 'The Unit and the inbox name different Retry assessments. No choice is offered until both reads agree.'
export const DISAGREE = 'The Unit and the inbox disagree on which choices are available. No choice is offered until both reads agree.'
export const AWAITING = 'Your decision is recorded. The Unit refreshes in a moment.'
export const CHECKING = 'Checking whether your decision was recorded. No choice is offered until that read answers.'
export const UNCHECKED = 'Couldn\u2019t check state: Refresh before choosing again.'
export const CLOSED_NOTE = 'This Retry assessment no longer takes a choice. The Unit refreshes in a moment.'
const READ_TIMEOUT_MS = 15_000

/** The served assessment Card a choice records on (its pin). */
const cardOf = (a: ActionV2): string => String(a.pins['assessment_card_id'] ?? '')
const pinText = (pins: Readonly<Record<string, unknown>>, name: string): string => String(pins[name] ?? '')
const choiceOf = (a: ActionV2): string => String(a.pins['choice'] ?? '')
const domSafe = (s: string) => s.replace(/[^A-Za-z0-9_-]+/g, '-')

/**
 * One assessment: its Card (the Unit's served `retry_limit.assessment.card.id`), the Unit's served choices, why none is
 * offered (`held`: the choices or the inbox item name another Card, or the item disagrees on which are available) and
 * the recommended choice (only from an item naming this Card).
 */
export interface RetrySnapshot {
  readonly card: string
  /** The assessed run the choices pin (`expected_run_id`; '' from an older server): with `card`, the `scope` every
   * kept lock, refusal and draft is keyed by, so a re-run's fresh choices never inherit an earlier run's state. */
  readonly run: string
  readonly scope: string
  /** The Workstream and Unit key the choices belong to (the direct state read after an unknown answer). */
  readonly workstream: string
  readonly unitKey: string
  readonly choices: readonly ActionV2[]
  readonly held: string | null
  readonly recommended: string | null
}

const availability = (acts: readonly ActionV2[]): ReadonlyMap<string, boolean> =>
  new Map(acts.filter(a => a.kind === DECISION_KIND).map(a => [choiceOf(a), a.enabled]))

function sameAvailability(a: ReadonlyMap<string, boolean>, b: ReadonlyMap<string, boolean>): boolean {
  return [...a.keys(), ...b.keys()].every(k => (a.get(k) ?? false) === (b.get(k) ?? false))
}

/** Whether `item` (the Unit's inbox item, if read) names assessment Card `card`. */
const names = (item: InboxItemV2 | undefined, card: string): item is InboxItemV2 => item !== undefined && card !== '' && item.card_id === card

/** Why no choice is offered: a choice or the item naming another Card, or the item disagreeing on availability. */
function heldReason(choices: readonly ActionV2[], card: string, item: InboxItemV2 | undefined): string | null {
  if (choices.some(a => cardOf(a) !== card)) return OTHER_ASSESSMENT
  if (item === undefined) return null
  if (!names(item, card)) return OTHER_ASSESSMENT
  return sameAvailability(availability(choices), availability(item.actions)) ? null : DISAGREE
}

/** The snapshot of `unit`'s Retry assessment, reconciled with its inbox `item` (absent: not read, loading or failed). */
export function retrySnapshot(unit: UnitDetailV2, item: InboxItemV2 | undefined): RetrySnapshot {
  const choices = unit.actions.filter(a => a.kind === DECISION_KIND)
  const card = servedRetryDetail(unit)?.assessment?.card.id ?? ''
  const recommended = names(item, card) ? item.intervention?.recommendation?.option_id ?? null : null
  const pins: Readonly<Record<string, unknown>> = choices[0]?.pins ?? {}
  const run = pinText(pins, 'expected_run_id')
  return { card, run, scope: `${card}@${run}`, workstream: pinText(pins, 'workstream'), unitKey: unit.key, choices, held: heldReason(choices, card, item), recommended }
}

/** One assessment Card's drafts: the open choice (its action id) and each choice's typed text (only a choice whose
 * served action has an input takes one). */
interface Draft { readonly open: string | null; readonly text: Readonly<Record<string, string>> }
const EMPTY: Draft = { open: null, text: {} }
const drafts = new WeakMap<object, Map<string, Draft>>()

/** The assessment Card's drafts, kept for this plugin context beyond this mount (a refresh, a remount). */
function useDraft(ctx: object, card: string): [Draft, (next: Draft) => void] {
  const [draft, setDraft] = useState<Draft>(() => contextMapFor(drafts, ctx).get(card) ?? EMPTY)
  const set = (next: Draft) => {
    contextMapFor(drafts, ctx).set(card, next)
    setDraft(next)
  }
  return [draft, set]
}

interface RowProps { a: ActionV2; recommended: boolean; locked: boolean; onOpen: () => void; focus: unknown }

/** A choice not pressed: its button beside its served consequence (a disabled one: its served reason, inert). */
function ChoiceRow({ a, recommended, locked, onOpen, focus }: RowProps) {
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  const id = `fc2-ra-${domSafe(choiceOf(a))}`
  const reason = a.enabled ? null : <p key="r" id={`${id}-why`} className="fc2-act-reason">{a.disabled_reason ?? 'Not available right now.'}</p>
  return <div className="fc2-act fc2-ra-act" data-kind={a.kind} data-offer={actionId(a)} data-choice={choiceOf(a)} data-confirmation="confirm" data-state={a.enabled ? undefined : 'disabled'}>
    <button key="b" ref={ref} type="button" className={`fc2-btn${recommended && a.enabled ? ' fc2-btn--pri' : ''}`} data-action="open-confirm" aria-expanded="false"
      aria-describedby={a.enabled ? id : `${id} ${id}-why`} disabled={!a.enabled || locked} aria-busy={locked ? 'true' : 'false'} onClick={onOpen}>{a.label}</button>
    <div key="c" className="fc2-ra-cons">
      <p key="t" id={id}>{recommended ? [<span key="r" className="fc2-iv-rec">{RECOMMENDED}</span>, ' '] : null}{a.consequence_label}</p>
      {reason}
    </div>
  </div>
}
interface FormProps { a: ActionV2; text: string; busy: boolean; error: string | undefined; onText: (v: string) => void; onConfirm: () => void; onCancel: () => void; focus: unknown }

type Focusable = HTMLButtonElement & HTMLInputElement & HTMLTextAreaElement

/** A pressed choice: the shipped confirm form in place of its row; Escape or Cancel restores the row. A choice served
 * without an input has no reason to type (focus lands on Confirm); one served with its `why` input shows that field. */
function ChoiceForm({ a, text, busy, error, onText, onConfirm, onCancel, focus }: FormProps) {
  const ref = useFocusWhen<Focusable>(focus)
  const input = a.inputs[0]
  return <div className="fc2-act fc2-confirm" data-kind={a.kind} data-offer={actionId(a)} data-choice={choiceOf(a)} data-confirmation="confirm" role="group" aria-label={a.label}
    onKeyDown={busy ? undefined : closeOnEscape(onCancel)}>
    <p key="c" className="fc2-act-consequence">{`${a.label}. ${a.consequence_label} ${TRAIL_NOTICE}`}</p>
    {input === undefined ? null : <InputField key="i" id={`fc2-ra-${domSafe(choiceOf(a))}-in`} input={input} value={text} error={error} onChange={onText} inputRef={ref} />}
    <div key="row" className="fc2-act-row">
      <button key="ok" ref={input === undefined ? ref : undefined} type="button" className="fc2-btn fc2-btn--pri" data-action="confirm" disabled={busy} aria-busy={busy ? 'true' : 'false'} onClick={onConfirm}>{'Confirm'}</button>
      <button key="no" type="button" className="fc2-btn" data-action="cancel" disabled={busy} onClick={onCancel}>{'Cancel'}</button>
    </div>
  </div>
}

/** What one confirmation came to (`useSubmit`). */
type SubmitResult = 'recorded' | 'unknown' | 'refused'

/** An answer that leaves it unknown whether the POST recorded: a sent request with no HTTP answer (`network`), 405
 * (an older server) or 5xx. A refusal before sending (disabled, unsafe endpoint, a field left blank: `status` null
 * with another code) wrote nothing and is never unknown. */
export const isUnknownOutcome = (error: Pick<V2ClientError, 'status' | 'code'>): boolean =>
  error.status === null ? error.code === 'network' : error.status === 405 || error.status >= 500

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const isUnit = (u: unknown): u is { key: string; actions: unknown[] } => isObj(u) && typeof u['key'] === 'string' && Array.isArray(u['actions'])
const isAction = (a: unknown): a is { kind: string; enabled: boolean; pins: Record<string, unknown> } =>
  isObj(a) && typeof a['kind'] === 'string' && typeof a['enabled'] === 'boolean' && isObj(a['pins'])
const RETRY_CHOICES: ReadonlySet<string> = new Set(['complete_fix', 'different_approach', 'spec_conflict', 'verification_problem'])
const nonBlank = (v: unknown): boolean => typeof v === 'string' && v.trim() !== ''
/** A served Retry decision's pins as evidence: the bound Card, Workstream and choice, a string-or-null Unit and, when
 * pinned, a positive integer run (an older server pins none). Anything else is not evidence of open or closed. */
const isDecisionPins = ({ pins }: { pins: Record<string, unknown> }): boolean =>
  nonBlank(pins['assessment_card_id']) && nonBlank(pins['workstream']) && nonBlank(pins['choice'])
  && (pins['unit'] === null || pins['unit'] === undefined || typeof pins['unit'] === 'string')
  && (pins['expected_run_id'] === undefined || (Number.isInteger(pins['expected_run_id']) && (pins['expected_run_id'] as number) > 0))

/** The write a direct read reconciles: the served pins of the POST whose answer left it unknown. */
export interface PendingWrite {
  readonly card: string; readonly run: string; readonly workstream: string; readonly unitKey: string
  /** The served pins the write was bound by (`repo`, `unit`): absent only when the served descriptor had none. */
  readonly repo: unknown; readonly unit: unknown; readonly hasUnit: boolean
}

/** A decision action naming the pending Card is evidence only when bound to that write: same repo, Workstream and an
 * explicit Unit pin (`null` for the implicit Unit) exactly as served,
 * one of the four choices, and a run pin exactly when the write pinned one (an older server pins none). */
const boundTo = (w: PendingWrite) => ({ pins }: { pins: Record<string, unknown> }): boolean =>
  pins['workstream'] === w.workstream && pins['repo'] === w.repo && Object.hasOwn(pins, 'unit') === w.hasUnit
  && pins['unit'] === w.unit && RETRY_CHOICES.has(String(pins['choice']))
  && (w.run === '' ? pins['expected_run_id'] === undefined : pins['expected_run_id'] !== undefined)

/** What one direct read of the Workstream says about the pending write `w`: `open` while it still serves an enabled
 * choice pinning that Card and run, `closed` when it serves none (decided, re-run, replaced, or the Unit or Workstream
 * is gone), `null` when the read failed, anything it needs as evidence is malformed, or a decision naming that Card is
 * not bound to the write (nothing is known). */
export function stateFromRead(body: unknown, w: PendingWrite): 'open' | 'closed' | null {
  const raw = isObj(body) ? body['units'] : undefined
  const units = Array.isArray(raw) ? raw.filter(isUnit) : []
  if (!Array.isArray(raw) || units.length !== raw.length) return null
  const unit = units.find(u => u.key === w.unitKey)
  if (unit === undefined) return 'closed'
  const acts = unit.actions.filter(isAction)
  const decisions = acts.filter(a => a.kind === DECISION_KIND)
  if (acts.length !== unit.actions.length || !decisions.every(isDecisionPins)) return null
  const mine = decisions.filter(a => a.pins['assessment_card_id'] === w.card)
  if (!mine.every(boundTo(w))) return null
  return mine.some(a => a.enabled && pinText(a.pins, 'expected_run_id') === w.run) ? 'open' : 'closed'
}

/** One direct read of `workstream` (never the query cache): `stateFromRead`, `closed` on a 404 (no live Workstream),
 * `null` on any other failure. */
async function readState(ctx: Pick<PluginContext, 'rest'>, w: PendingWrite): Promise<'open' | 'closed' | null> {
  try {
    return stateFromRead(await getWorkstream(ctx, w.workstream, { timeoutMs: READ_TIMEOUT_MS }), w)
  } catch (err) {
    return parseV2Error(err).status === 404 ? 'closed' : null
  }
}

interface Stores {
  readonly recorded: PendingLocks; readonly unknown: PendingLocks; readonly closed: PendingLocks
  readonly refusals: ReturnType<typeof useRefusals>; readonly results: ReturnType<typeof useRefusals>
  readonly setFields: (fields: Readonly<Record<string, string>>) => void
}

/** Settle one POST's outcome on run scope `card` of Card `assessment`: `recorded` (its message kept, a warning when no session was woken), `unknown`
 * (locked until a read answers) or `refused` (skipped, or a definite refusal kept to show). */
function settle(out: ActionOutcome, card: string, { recorded, unknown, closed, refusals, results, setFields }: Stores, assessment: string): SubmitResult {
  if (out.ok) {
    recorded.claim(assessment)  // a recorded decision consumes the whole Card, every run
    const said = messageOf(out.result)
    if (said !== null) results.set(assessment, said.message)  // per Card: kept after the actions and item are gone
    if (said?.notified === false) host.notify({ kind: 'warning', message: said.message })
    return 'recorded'
  }
  if ('skipped' in out) return 'refused'
  if (out.fields !== undefined) {
    setFields(out.fields)
    return 'refused'
  }
  if (!isUnknownOutcome(out.error)) {  // definite: its message, and no state read
    refusals.set(card, out.error.message)
    if (out.error.status === 409) closed.claim(card)  // decided, re-run or replaced: no choice of this Card is offered
    return 'refused'
  }
  unknown.claim(assessment)  // Card-wide: no run of this Card takes a choice until a direct read answers
  return 'unknown'
}

/** The write each unknown Card awaits a read for, per plugin context (a newer run's snapshot never replaces it). */
const pendingWrites = new WeakMap<object, Map<string, PendingWrite>>()

/** Posting one choice: single-flight per assessment Card across every mount and every run; a success marks the Card recorded for
 * good (never offered again) and keeps the server's message; a refusal is kept until the next try; an unknown answer
 * locks the Card until a direct read answers (`recheck`, also the Refresh button). */
function useSubmit(ctx: PluginContext, snap: RetrySnapshot) {
  const { scope: card, card: assessment, run, workstream, unitKey } = snap
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, LOCK)
  const recorded = usePendingLocks(ctx, RECORDED)
  const unknown = usePendingLocks(ctx, UNKNOWN)
  const closed = usePendingLocks(ctx, CLOSED)
  const refusals = useRefusals(ctx, LOCK)
  const results = useRefusals(ctx, RESULT)
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({})
  const writes = contextMapFor(pendingWrites, ctx)
  const recheck = async (): Promise<void> => {
    const w = writes.get(assessment)
    if (!unknown.has(assessment) || w === undefined || !locks.claim(assessment)) return
    const at = `${w.card}@${w.run}`
    refusals.set(assessment, null)
    try {
      const state = await readState(ctx, w)
      if (state === null) {
        refusals.set(assessment, UNCHECKED)
        return
      }
      if (state === 'closed') closed.claim(at)
      writes.delete(assessment)
      unknown.release(assessment)
      client?.invalidateQueries({ queryKey: V2_KEY }).catch(() => undefined)  // the lists catch up; never evidence
    } finally {
      locks.release(assessment)
    }
  }
  const submit = async (a: ActionV2, values: Readonly<Record<string, string>>): Promise<SubmitResult> => {
    if (recorded.has(assessment) || closed.has(card) || unknown.has(assessment) || !locks.claim(assessment)) return 'refused'
    refusals.set(card, null)
    writes.set(assessment, { card: assessment, run, workstream, unitKey, repo: a.pins['repo'], unit: a.pins['unit'], hasUnit: Object.hasOwn(a.pins, 'unit') })
    let result: SubmitResult = 'refused'
    try {
      result = settle(await actionExecutorFor(ctx).run(a, values, client), card, { recorded, unknown, closed, refusals, results, setFields }, assessment)
      return result
    } finally {
      if (result !== 'unknown') writes.delete(assessment)
      locks.release(assessment)
      if (result === 'unknown') void recheck()
    }
  }
  const unchecked = unknown.has(assessment) && refusals.get(assessment) === UNCHECKED
  return { busy: locks.has(assessment), recorded: recorded.has(assessment), unknown: unknown.has(assessment), closed: closed.has(card),
    unchecked, error: unchecked ? UNCHECKED : refusals.get(card), result: results.get(assessment), fields, setFields, submit, recheck }
}

/** Recorded here: no row while either read still serves the Card as open, or the two reads still disagree. */
const awaitingRefresh = (snap: RetrySnapshot, recorded: boolean): boolean => recorded && (snap.held !== null || snap.choices.some(a => a.enabled))

/** The note over the choices: the server's message once recorded, the unknown-answer check, a closed Card, or why the
 * snapshot is held. */
function noteOf(s: ReturnType<typeof useSubmit>, awaiting: boolean, held: string | null): string | null {
  if (awaiting) return s.result ?? AWAITING
  if (s.unknown) return s.unchecked ? null : CHECKING
  if (s.closed) return CLOSED_NOTE
  return held
}

/** `Your decision`: one row per served choice, or the open choice's confirm form; the guidance line under them. While
 * the snapshot is held, a POST's answer is unknown or the Card is closed every row is inert under its reason; once
 * recorded, no row until the reads show it consumed. */
export function RetryChoices({ ctx, snap }: { ctx: PluginContext; snap: RetrySnapshot }) {
  const { scope, choices, held, recommended } = snap
  const [draft, setDraft] = useDraft(ctx, scope)
  const s = useSubmit(ctx, snap)
  // Bumped to move focus: to the opened form's Confirm, or back to a cancelled choice's button.
  const [moved, setMoved] = useState<{ readonly to: string; readonly n: number }>({ to: '', n: 0 })
  const rootRef = useRef<HTMLDivElement | null>(null)
  const awaiting = awaitingRefresh(snap, s.recorded)
  const offered = held === null && !(s.recorded || s.unknown || s.closed)
  const open = offered ? choices.find(a => a.enabled && actionId(a) === draft.open) : undefined
  const move = (to: string) => setMoved(m => ({ to, n: m.n + 1 }))
  const press = (a: ActionV2) => {
    if (!offered || !a.enabled || s.busy) return
    setDraft({ ...draft, open: actionId(a) }); s.setFields({}); move(actionId(a))
  }
  const cancel = (a: ActionV2) => { setDraft({ ...draft, open: null }); s.setFields({}); move(`back:${actionId(a)}`) }
  const confirm = async (a: ActionV2) => {
    const name = a.inputs[0]?.name
    const out = await s.submit(a, name === undefined ? {} : { [name]: draft.text[actionId(a)] ?? '' })
    if (out !== 'refused') setDraft(EMPTY)  // recorded, or unknown: once a read answers, a choice starts from its button again
    else if (focusIsFree() || holdsFocus(rootRef.current)) move(actionId(a))  // never back from where the owner went meanwhile
  }
  const focusFor = (to: string) => (moved.to === to ? moved : undefined)
  const note = noteOf(s, awaiting, held)
  const row = (a: ActionV2) => (a === open
    ? <ChoiceForm key={actionId(a)} a={a} text={draft.text[actionId(a)] ?? ''} busy={s.busy} error={s.fields[a.inputs[0]?.name ?? '']} focus={focusFor(actionId(a))}
      onText={v => setDraft({ ...draft, text: { ...draft.text, [actionId(a)]: v } })} onConfirm={() => { void confirm(a) }} onCancel={() => cancel(a)} />
    : <ChoiceRow key={actionId(a)} a={a} recommended={recommended !== null && choiceOf(a) === recommended} locked={!offered || s.busy} onOpen={() => press(a)} focus={focusFor(`back:${actionId(a)}`)} />)
  return <div ref={rootRef} className="fc2-ra-decide" data-part="choices" data-held={note === null && !s.unchecked ? undefined : 'true'}>
    {note === null ? null : <p key="n" className="fc2-note" role="status" data-part="held">{note}</p>}
    {awaiting ? null : choices.map(row)}
    <ChoicesFooter key="f" s={s} awaiting={awaiting} typed={choices.filter(a => a.inputs.length > 0).length} of={choices.length} />
  </div>
}

export const ALL_TYPED = 'Each choice asks for your reason and a confirmation before anything is recorded.'
export const NONE_TYPED = 'Each choice asks for a confirmation before anything is recorded. The Retry assessment\u2019s recommendation is recorded as the reason.'
export const MIXED_TYPED = 'Each choice asks for a confirmation before anything is recorded. A choice that asks for your reason records it; any other records the Retry assessment\u2019s recommendation as the reason.'

/** The guidance line for `typed` of `of` served choices asking for a reason (the served inputs decide, never a mode). */
export const footerText = (typed: number, of: number): string => (typed === 0 ? NONE_TYPED : typed === of ? ALL_TYPED : MIXED_TYPED)

/** Under the choices: the kept refusal, `Refresh` while a read has not answered, and the guidance line. */
function ChoicesFooter({ s, awaiting, typed, of }: { s: ReturnType<typeof useSubmit>; awaiting: boolean; typed: number; of: number }) {
  return [
    s.error === null ? null : <p key="e" className="fc2-err" role="alert">{s.error}</p>,
    s.unchecked ? <button key="r" type="button" className="fc2-btn" data-action="recheck" disabled={s.busy} aria-busy={s.busy ? 'true' : 'false'} onClick={() => { void s.recheck() }}>{'Refresh'}</button> : null,
    awaiting ? null : <p key="h" className="fc2-help" data-part="effect">{footerText(typed, of)}</p>,
  ]
}

/** The delivery result the dashboard answered for the Unit's served assessment Card, kept for this plugin context
 * (`null`: none recorded here). It outlives the choices and the inbox item. */
export function useRecordedResult(ctx: object, unit: UnitDetailV2 | null): string | null {
  const card = (unit === null ? null : servedRetryDetail(unit))?.assessment?.card.id ?? ''
  const said = useRefusals(ctx, RESULT).get(card)
  return card === '' || said === undefined ? null : said
}

/** The block's actions: `Your decision` (the choices, or once they are gone the read-only delivery result), then
 * `Other actions on this Unit` (served, without emphasis). */
function Decide({ ctx, snap, others, result }: { ctx: PluginContext; snap: RetrySnapshot; others: readonly ActionV2[]; result: string | null }) {
  const decides = snap.choices.length > 0 || snap.held !== null
  return [
    decides || result !== null ? <section key="d" className="fc2-iv-sec fc2-ra-decide-sec" data-sec="Your decision">
      <h3 key="h" className="fc2-stage-sub">{'Your decision'}</h3>
      {decides ? <RetryChoices key={snap.scope} ctx={ctx} snap={snap} />
        : <p key="r" className="fc2-note" role="status" data-part="recorded">{result}</p>}
    </section> : null,
    others.length === 0 ? null : <div key="o" className="fc2-ra-other" data-part="other-actions">
      <h3 key="h" className="fc2-stage-sub">{'Other actions on this Unit'}</h3>
      <Actions key="a" ctx={ctx} actions={others} />
    </div>,
  ]
}

/** The item whose intervention card frames the decision: a needs-you brief naming the snapshot's Card. */
const carded = (item: InboxItemV2 | undefined, card: string): InboxItemV2 | undefined =>
  (names(item, card) && item.needs_you && item.intervention !== null ? item : undefined)

interface BlockProps { keep: Keep; ctx: PluginContext; unit: UnitDetailV2; item: InboxItemV2 | undefined; actions: readonly ActionV2[] }

/**
 * A Unit's Retry-limit decision in the Inspector's owner action block, whatever the inbox read's state: the intervention
 * card while a needs-you item names the Unit's assessment Card, else the choices alone. Every `record_retry_decision`
 * descriptor renders here, never through the generic per-action executor.
 */
export function RetryDecisionBlock({ ctx, unit, item, actions, keep }: BlockProps) {
  const snap = retrySnapshot(unit, item)
  const others = actions.filter(a => a.kind !== DECISION_KIND)
  const decide = <Decide ctx={ctx} snap={snap} others={others} result={useRecordedResult(ctx, unit)} />
  const card = carded(item, snap.card)
  const slot: DecisionSlot = {
    recommender: 'The Retry assessment recommends',
    name: servedRetryDetail(unit)?.assessment?.outcome_label ?? null,
    respond: () => decide,
  }
  const lane = card !== undefined || snap.choices.some(a => a.enabled) ? 'needs_you' : item?.lane
  return <div className="fc2-insp-act" data-lane={lane} data-kind={RETRY_KIND} role="region" aria-label="Owner action">
    {card === undefined ? decide : <InterventionCard key={card.id} ctx={ctx} item={card} variant="insp" actions={() => actions} decision={slot} keep={keep} />}
  </div>
}
