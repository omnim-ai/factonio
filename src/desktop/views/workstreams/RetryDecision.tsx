// The owner's Retry-limit decision in the Inspector's owner action block (Design §7): the shipped intervention card
// with `The Retry assessment recommends`, then `Your decision` (the four served `record_retry_decision` actions, one
// row each: a 232 px button beside its served consequence, the recommended one the only primary button), then the
// Unit's other served actions without emphasis. A press replaces its row with the shipped confirm form; nothing is
// recorded before Confirm. Everything the block shows and posts comes from one assessment snapshot (`retrySnapshot`):
// the Unit's served assessment Card, its choices, and the inbox item only while it names that same Card and agrees on
// which choices are available. Drafts, the in-flight lock and a recorded decision are kept per assessment Card for this
// plugin context, so a refresh, a remount or the inbox arriving late neither erases a draft, revives a choice no longer
// served nor posts twice. The server revalidates every POST: placement and availability here are never authorization.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { actionExecutorFor, actionId } from '../../api/actions'
import { useFocusWhen } from '../../api/host'
import { contextMapFor, usePendingLocks, useRefusals } from '../../api/locks'
import { RETRY_KIND } from '../../api/routes'
import { useQueryClient, useState } from '../../api/runtime'
import { InputField } from '../../components/ActionControl'
import type { ActionV2, InboxItemV2, UnitDetailV2 } from '../../types/api.generated'
import { InterventionCard } from '../inbox/InterventionCard'
import type { DecisionSlot } from '../inbox/InterventionCard'
import { servedRetryDetail } from '../rail/RetryStage'
import { Actions } from './StagePanels'

export const DECISION_KIND = 'record_retry_decision'
const LOCK = 'retry-decision'
/** Assessment Cards this context recorded a decision on: never offered again (the server consumed them). */
const RECORDED = 'retry-decision-recorded'
export const TRAIL_NOTICE = 'Your decision is recorded once on the Decision Trail and cannot be changed.'
const RECOMMENDED = 'Recommended by the Retry assessment.'
export const OTHER_ASSESSMENT = 'The Unit and the inbox name different Retry assessments. No choice is offered until both reads agree.'
export const DISAGREE = 'The Unit and the inbox disagree on which choices are available. No choice is offered until both reads agree.'
export const AWAITING = 'Your decision is recorded. The Unit refreshes in a moment.'

/** The served assessment Card a choice records on (its pin). */
const cardOf = (a: ActionV2): string => String(a.pins['assessment_card_id'] ?? '')
const choiceOf = (a: ActionV2): string => String(a.pins['choice'] ?? '')
const domSafe = (s: string) => s.replace(/[^A-Za-z0-9_-]+/g, '-')

/**
 * One assessment: its Card (the Unit's served `retry_limit.assessment.card.id`), the Unit's served choices, why none is
 * offered (`held`: the choices or the inbox item name another Card, or the item disagrees on which are available) and
 * the recommended choice (only from an item naming this Card).
 */
export interface RetrySnapshot {
  readonly card: string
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
  return { card, choices, held: heldReason(choices, card, item), recommended }
}

/** One assessment Card's drafts: the open choice (its action id) and each choice's typed text. */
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

type Focusable = HTMLButtonElement & HTMLInputElement & HTMLTextAreaElement

interface RowProps { a: ActionV2; recommended: boolean; locked: boolean; onOpen: () => void; focus: unknown }

/** A choice not pressed: its button beside its served consequence (a disabled one: its served reason, inert). */
function ChoiceRow({ a, recommended, locked, onOpen, focus }: RowProps) {
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  const id = `fc2-ra-${domSafe(choiceOf(a))}`
  const reason = a.enabled ? null : <p key="r" id={`${id}-why`} className="fc2-act-reason">{a.disabled_reason ?? 'Not available right now.'}</p>
  return <div className="fc2-act fc2-ra-act" data-kind={a.kind} data-choice={choiceOf(a)} data-confirmation="confirm" data-state={a.enabled ? undefined : 'disabled'}>
    <button key="b" ref={ref} type="button" className={`fc2-btn${recommended && a.enabled ? ' fc2-btn--pri' : ''}`} data-action="open-confirm" aria-expanded="false"
      aria-describedby={a.enabled ? id : `${id} ${id}-why`} disabled={!a.enabled || locked} aria-busy={locked ? 'true' : 'false'} onClick={onOpen}>{a.label}</button>
    <div key="c" className="fc2-ra-cons">
      <p key="t" id={id}>{recommended ? [<span key="r" className="fc2-iv-rec">{RECOMMENDED}</span>, ' '] : null}{a.consequence_label}</p>
      {reason}
    </div>
  </div>
}
interface FormProps { a: ActionV2; text: string; busy: boolean; error: string | undefined; onText: (v: string) => void; onConfirm: () => void; onCancel: () => void; focus: unknown }

/** A pressed choice: the shipped confirm form in place of its row; Escape or Cancel restores the row. */
function ChoiceForm({ a, text, busy, error, onText, onConfirm, onCancel, focus }: FormProps) {
  const ref = useFocusWhen<Focusable>(focus)
  const input = a.inputs[0]
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || busy) return
    e.preventDefault()
    e.stopPropagation()
    onCancel()
  }
  return <div className="fc2-act fc2-confirm" data-kind={a.kind} data-choice={choiceOf(a)} data-confirmation="confirm" role="group" aria-label={a.label} onKeyDown={onKeyDown}>
    <p key="c" className="fc2-act-consequence">{`${a.label}. ${a.consequence_label} ${TRAIL_NOTICE}`}</p>
    {input === undefined ? null : <InputField key="i" id={`fc2-ra-${domSafe(choiceOf(a))}-in`} input={input} value={text} error={error} onChange={onText} inputRef={ref} />}
    <div key="row" className="fc2-act-row">
      <button key="ok" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm" disabled={busy} aria-busy={busy ? 'true' : 'false'} onClick={onConfirm}>{'Confirm'}</button>
      <button key="no" type="button" className="fc2-btn" data-action="cancel" disabled={busy} onClick={onCancel}>{'Cancel'}</button>
    </div>
  </div>
}

/** Posting one choice: single-flight per assessment Card across every mount; a success marks the Card recorded for
 * good (never offered again); a refusal is kept until the next try. */
function useSubmit(ctx: PluginContext, card: string) {
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, LOCK)
  const recorded = usePendingLocks(ctx, RECORDED)
  const refusals = useRefusals(ctx, LOCK)
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({})
  const submit = async (a: ActionV2, values: Readonly<Record<string, string>>): Promise<boolean> => {
    if (recorded.has(card) || !locks.claim(card)) return false
    refusals.set(card, null)
    try {
      const out = await actionExecutorFor(ctx).run(a, values, client)
      if (out.ok) {
        recorded.claim(card)
        return true
      }
      if ('skipped' in out) return false
      if (out.fields !== undefined) setFields(out.fields)
      else refusals.set(card, out.error.message)
      return false
    } finally {
      locks.release(card)
    }
  }
  return { busy: locks.has(card), recorded: recorded.has(card), error: refusals.get(card), fields, setFields, submit }
}

/** Recorded here: no row while either read still serves the Card as open, or the two reads still disagree. */
const awaitingRefresh = (snap: RetrySnapshot, recorded: boolean): boolean => recorded && (snap.held !== null || snap.choices.some(a => a.enabled))

/** `Your decision`: one row per served choice, or the open choice's confirm form; the guidance line under them. While
 * the snapshot is held every row is inert under its reason; once recorded, no row until the reads show it consumed. */
export function RetryChoices({ ctx, snap }: { ctx: PluginContext; snap: RetrySnapshot }) {
  const { card, choices, held, recommended } = snap
  const [draft, setDraft] = useDraft(ctx, card)
  const s = useSubmit(ctx, card)
  // Bumped to move focus: to the opened form's field, or back to a cancelled choice's button.
  const [moved, setMoved] = useState<{ readonly to: string; readonly n: number }>({ to: '', n: 0 })
  const awaiting = awaitingRefresh(snap, s.recorded)
  const offered = held === null && !s.recorded
  const open = offered ? choices.find(a => a.enabled && actionId(a) === draft.open) : undefined
  const move = (to: string) => setMoved(m => ({ to, n: m.n + 1 }))
  const press = (a: ActionV2) => {
    if (!offered || !a.enabled || s.busy) return
    setDraft({ ...draft, open: actionId(a) }); s.setFields({}); move(actionId(a))
  }
  const cancel = (a: ActionV2) => { setDraft({ ...draft, open: null }); s.setFields({}); move(`back:${actionId(a)}`) }
  const confirm = async (a: ActionV2) => {
    const name = a.inputs[0]?.name
    const ok = await s.submit(a, name === undefined ? {} : { [name]: draft.text[actionId(a)] ?? '' })
    if (ok) setDraft(EMPTY)
    else move(actionId(a))
  }
  const focusFor = (to: string) => (moved.to === to ? moved : undefined)
  const note = awaiting ? AWAITING : held
  return <div className="fc2-ra-decide" data-part="choices" data-held={note === null ? undefined : 'true'}>
    {note === null ? null : <p key="n" className="fc2-note" role="status" data-part="held">{note}</p>}
    {awaiting ? null : choices.map(a => (a === open
      ? <ChoiceForm key={actionId(a)} a={a} text={draft.text[actionId(a)] ?? ''} busy={s.busy} error={s.fields[a.inputs[0]?.name ?? '']} focus={focusFor(actionId(a))}
        onText={v => setDraft({ ...draft, text: { ...draft.text, [actionId(a)]: v } })} onConfirm={() => { void confirm(a) }} onCancel={() => cancel(a)} />
      : <ChoiceRow key={actionId(a)} a={a} recommended={recommended !== null && choiceOf(a) === recommended} locked={!offered || s.busy} onOpen={() => press(a)} focus={focusFor(`back:${actionId(a)}`)} />))}
    {s.error === null ? null : <p key="e" className="fc2-err" role="alert">{s.error}</p>}
    {awaiting ? null : <p key="h" className="fc2-help" data-part="effect">{'Each choice asks for your reason and a confirmation before anything is recorded.'}</p>}
  </div>
}

/** The block's actions: `Your decision`, then `Other actions on this Unit` (served, without emphasis). */
function Decide({ ctx, snap, others }: { ctx: PluginContext; snap: RetrySnapshot; others: readonly ActionV2[] }) {
  const decides = snap.choices.length > 0 || snap.held !== null
  return [
    decides ? <section key="d" className="fc2-iv-sec fc2-ra-decide-sec" data-sec="Your decision">
      <h3 key="h" className="fc2-stage-sub">{'Your decision'}</h3>
      <RetryChoices key={snap.card} ctx={ctx} snap={snap} />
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

interface BlockProps { ctx: PluginContext; unit: UnitDetailV2; item: InboxItemV2 | undefined; actions: readonly ActionV2[] }

/**
 * A Unit's Retry-limit decision in the Inspector's owner action block, whatever the inbox read's state: the intervention
 * card while a needs-you item names the Unit's assessment Card, else the choices alone. Every `record_retry_decision`
 * descriptor renders here, never through the generic per-action executor.
 */
export function RetryDecisionBlock({ ctx, unit, item, actions }: BlockProps) {
  const snap = retrySnapshot(unit, item)
  const others = actions.filter(a => a.kind !== DECISION_KIND)
  const decide = <Decide ctx={ctx} snap={snap} others={others} />
  const card = carded(item, snap.card)
  const slot: DecisionSlot = {
    recommender: 'The Retry assessment recommends',
    name: servedRetryDetail(unit)?.assessment?.outcome_label ?? null,
    respond: () => decide,
  }
  const lane = card !== undefined || snap.choices.some(a => a.enabled) ? 'needs_you' : item?.lane
  return <div className="fc2-insp-act" data-lane={lane} data-kind={RETRY_KIND} role="region" aria-label="Owner action">
    {card === undefined ? decide : <InterventionCard key={card.id} ctx={ctx} item={card} variant="insp" actions={() => actions} decision={slot} />}
  </div>
}
