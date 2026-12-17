// The owner's Retry-limit decision in the Inspector's owner action block (Design §7): the shipped intervention card
// with `The Retry assessment recommends`, then `Your decision` (the four served `record_retry_decision` actions, one
// row each: a 232 px button beside its served consequence, the recommended one the only primary button), then the
// Unit's other served actions without emphasis. A press replaces its row with the shipped confirm form; nothing is
// recorded before Confirm. Drafts and the in-flight lock are kept per assessment Card for this plugin context, so a
// refresh or a remount neither erases a draft, revives a choice no longer served nor posts twice. The server
// revalidates every POST: placement and availability here are never authorization.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { KeyboardEvent } from 'react'
import { actionExecutorFor, actionId } from '../../api/actions'
import { useFocusWhen } from '../../api/host'
import { usePendingLocks, useRefusals } from '../../api/locks'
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
export const TRAIL_NOTICE = 'Your decision is recorded once on the Decision Trail and cannot be changed.'
const RECOMMENDED = 'Recommended by the Retry assessment.'

/** One assessment Card's drafts: the open choice (its action id) and each choice's typed text. */
interface Draft { readonly open: string | null; readonly text: Readonly<Record<string, string>> }
const EMPTY: Draft = { open: null, text: {} }
const drafts = new WeakMap<object, Map<string, Draft>>()

function draftsOf(ctx: object): Map<string, Draft> {
  let m = drafts.get(ctx)
  if (m === undefined) {
    m = new Map()
    drafts.set(ctx, m)
  }
  return m
}

/** The assessment Card's drafts, kept for this plugin context beyond this mount (a refresh, a remount). */
function useDraft(ctx: object, card: string): [Draft, (next: Draft) => void] {
  const [draft, setDraft] = useState<Draft>(() => draftsOf(ctx).get(card) ?? EMPTY)
  const set = (next: Draft) => {
    draftsOf(ctx).set(card, next)
    setDraft(next)
  }
  return [draft, set]
}

/** The served assessment Card a choice records on (its pin). */
const cardOf = (a: ActionV2): string => String(a.pins['assessment_card_id'] ?? '')
const choiceOf = (a: ActionV2): string => String(a.pins['choice'] ?? '')
const cardKey = (choices: readonly ActionV2[]): string => (choices[0] === undefined ? '' : cardOf(choices[0]))
const domSafe = (s: string) => s.replace(/[^A-Za-z0-9_-]+/g, '-')

type Focusable = HTMLButtonElement & HTMLInputElement & HTMLTextAreaElement

interface RowProps { a: ActionV2; recommended: boolean; busy: boolean; onOpen: () => void; focus: unknown }

/** A choice not pressed: its button beside its served consequence (a disabled one: its served reason, inert). */
function ChoiceRow({ a, recommended, busy, onOpen, focus }: RowProps) {
  const ref = useFocusWhen<HTMLButtonElement>(focus)
  const id = `fc2-ra-${domSafe(actionId(a))}`
  const reason = a.enabled ? null : <p key="r" id={`${id}-why`} className="fc2-act-reason">{a.disabled_reason ?? 'Not available right now.'}</p>
  return <div className="fc2-act fc2-ra-act" data-kind={a.kind} data-choice={choiceOf(a)} data-confirmation="confirm" data-state={a.enabled ? undefined : 'disabled'}>
    <button key="b" ref={ref} type="button" className={`fc2-btn${recommended && a.enabled ? ' fc2-btn--pri' : ''}`} data-action="open-confirm" aria-expanded="false"
      aria-describedby={a.enabled ? id : `${id} ${id}-why`} disabled={!a.enabled || busy} aria-busy={busy ? 'true' : 'false'} onClick={onOpen}>{a.label}</button>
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
    {input === undefined ? null : <InputField key="i" id={`fc2-ra-${domSafe(actionId(a))}-in`} input={input} value={text} error={error} onChange={onText} inputRef={ref} />}
    <div key="row" className="fc2-act-row">
      <button key="ok" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm" disabled={busy} aria-busy={busy ? 'true' : 'false'} onClick={onConfirm}>{'Confirm'}</button>
      <button key="no" type="button" className="fc2-btn" data-action="cancel" disabled={busy} onClick={onCancel}>{'Cancel'}</button>
    </div>
  </div>
}

/** Posting one choice: single-flight per assessment Card across every mount; a refusal is kept until the next try. */
function useSubmit(ctx: PluginContext, card: string) {
  const client = useQueryClient()
  const locks = usePendingLocks(ctx, LOCK)
  const refusals = useRefusals(ctx, LOCK)
  const [fields, setFields] = useState<Readonly<Record<string, string>>>({})
  const submit = async (a: ActionV2, values: Readonly<Record<string, string>>): Promise<boolean> => {
    if (!locks.claim(card)) return false
    refusals.set(card, null)
    try {
      const out = await actionExecutorFor(ctx).run(a, values, client)
      if (out.ok) return true
      if ('skipped' in out) return false
      if (out.fields !== undefined) setFields(out.fields)
      else refusals.set(card, out.error.message)
      return false
    } finally {
      locks.release(card)
    }
  }
  return { busy: locks.has(card), error: refusals.get(card), fields, setFields, submit }
}

/** `Your decision`: one row per served choice, or the open choice's confirm form; the guidance line under them. */
export function RetryChoices({ ctx, choices, recommended }: { ctx: PluginContext; choices: readonly ActionV2[]; recommended: string | null }) {
  const card = cardKey(choices)
  const [draft, setDraft] = useDraft(ctx, card)
  const s = useSubmit(ctx, card)
  // Bumped to move focus: to the opened form's field, or back to a cancelled choice's button.
  const [moved, setMoved] = useState<{ readonly to: string; readonly n: number }>({ to: '', n: 0 })
  const open = choices.find(a => a.enabled && actionId(a) === draft.open)
  const move = (to: string) => setMoved(m => ({ to, n: m.n + 1 }))
  const press = (a: ActionV2) => { setDraft({ ...draft, open: actionId(a) }); s.setFields({}); move(actionId(a)) }
  const cancel = (a: ActionV2) => { setDraft({ ...draft, open: null }); s.setFields({}); move(`back:${actionId(a)}`) }
  const confirm = async (a: ActionV2) => {
    const name = a.inputs[0]?.name
    const ok = await s.submit(a, name === undefined ? {} : { [name]: draft.text[actionId(a)] ?? '' })
    if (ok) setDraft(EMPTY)
    else move(actionId(a))
  }
  const focusFor = (to: string) => (moved.to === to ? moved : undefined)
  return <div className="fc2-ra-decide" data-part="choices">
    {choices.map(a => (a === open
      ? <ChoiceForm key={actionId(a)} a={a} text={draft.text[actionId(a)] ?? ''} busy={s.busy} error={s.fields[a.inputs[0]?.name ?? '']} focus={focusFor(actionId(a))}
        onText={v => setDraft({ ...draft, text: { ...draft.text, [actionId(a)]: v } })} onConfirm={() => { void confirm(a) }} onCancel={() => cancel(a)} />
      : <ChoiceRow key={actionId(a)} a={a} recommended={recommended !== null && choiceOf(a) === recommended} busy={s.busy} onOpen={() => press(a)} focus={focusFor(`back:${actionId(a)}`)} />))}
    {s.error === null ? null : <p key="e" className="fc2-err" role="alert">{s.error}</p>}
    <p key="h" className="fc2-help" data-part="effect">{'Each choice asks for your reason and a confirmation before anything is recorded.'}</p>
  </div>
}

/** The card's actions: `Your decision`, then `Other actions on this Unit` (served, without emphasis). */
function Decide({ ctx, actions, recommended }: { ctx: PluginContext; actions: readonly ActionV2[]; recommended: string | null }) {
  const choices = actions.filter(a => a.kind === DECISION_KIND)
  const other = actions.filter(a => a.kind !== DECISION_KIND)
  return [
    choices.length === 0 ? null : <section key="d" className="fc2-iv-sec fc2-ra-decide-sec" data-sec="Your decision">
      <h3 key="h" className="fc2-stage-sub">{'Your decision'}</h3>
      <RetryChoices key={cardKey(choices)} ctx={ctx} choices={choices} recommended={recommended} />
    </section>,
    other.length === 0 ? null : <div key="o" className="fc2-ra-other" data-part="other-actions">
      <h3 key="h" className="fc2-stage-sub">{'Other actions on this Unit'}</h3>
      <Actions key="a" ctx={ctx} actions={other} />
    </div>,
  ]
}

/** A Retry-limit decision that needs you: the intervention card in the Inspector's owner action block. */
export function RetryDecisionBlock({ ctx, item, unit, actions }: { ctx: PluginContext; item: InboxItemV2; unit: UnitDetailV2; actions: readonly ActionV2[] }) {
  const recommended = item.intervention?.recommendation?.option_id ?? null
  const slot: DecisionSlot = {
    recommender: 'The Retry assessment recommends',
    name: servedRetryDetail(unit)?.assessment?.outcome_label ?? null,
    respond: acts => <Decide ctx={ctx} actions={acts} recommended={recommended} />,
  }
  return <div className="fc2-insp-act" data-lane="needs_you" data-kind={RETRY_KIND} role="region" aria-label="Owner action">
    <InterventionCard key={item.id} ctx={ctx} item={item} variant="insp" actions={() => actions} decision={slot} />
  </div>
}
