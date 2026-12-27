// A worker's question the owner can answer in place: each option once with what it changes and its own `Send`, then the
// saved answer with only its resume, or how the last submission ended. Only `Send` and `Retry resume` post. Every
// option, effect and disabled reason is served; what may be sent is the server's `actions[]`.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { actionId, useActionExecutor } from '../../api/actions'
import { useEffect, useMemo, useQueryClient, useRef, useState } from '../../api/runtime'
import { answerActions, answerEndsFor, checkAnswer, sendingOf, submitAnswer, useAnswerEnds, useShownAfter } from '../../api/workerAnswer'
import type { AnswerEnd } from '../../api/workerAnswer'
import { focusIsFree, holdsFocus } from '../../components/actionParts'
import { marked } from '../../components/Marked'
import type { ActionV2, InboxItemV2, InterventionOptionV2, InterventionV2 } from '../../types/api.generated'

const PLANE = <svg className="fc2-wa-icon" aria-hidden="true" viewBox="0 0 16 16"><path d="M1.5 2 14 8 1.5 14 3 8Z M3 8h6" /></svg>
const domId = (item: InboxItemV2, part: string) => `fc2-wa-${item.id.replace(/[^A-Za-z0-9_-]+/g, '-')}-${part}`

/** The id of the sidebar's pending count with `Next`. */
export const PENDING_ID = 'fc2-needs-h'

/** The sidebar drops an answered question with its card: once no result of it is drawn, focus it held goes to the pending
 * count. */
function focusPending(resultId: string): void {
  const doc = globalThis.document
  if (typeof doc?.getElementById !== 'function' || !focusIsFree() || doc.getElementById(resultId) !== null) return
  doc.getElementById(PENDING_ID)?.focus()
}

/** A ref for what may hold focus on `item`'s card. When it goes while it does, focus is handed on: to the end of
 * submission `n`, where it is next drawn, else to the sidebar's pending count. A sidebar row that only moved gives its
 * focus back itself (`useKeptFocus`). */
function useHandOn(item: InboxItemV2, ends: ReturnType<typeof useAnswerEnds>, n: number | null) {
  const box = useRef<HTMLElement | null>(null)
  const resultId = domId(item, 'end')
  // React clears a ref while the element is still in the page, so what it holds is still focused.
  const ref = useMemo(() => (el: HTMLElement | null) => {
    if (el === null && holdsFocus(box.current)) {
      if (n !== null) ends.handFocus(n, box.current?.closest?.('.fc2-asks > .fc2-item') ?? null)
      setTimeout(() => { focusPending(resultId) }, 0)
    }
    box.current = el
  }, [ends, n, resultId])
  return { box, ref }
}

/** An outcome: its title, what it means and its way on. It takes focus when `end`'s own submission put it on screen, or
 * when the refreshed list draws it in another place than the one that held it; never on a background read alone. */
function Outcome({ ctx, item, end, title, message, children }: { ctx: PluginContext; item: InboxItemV2; end: AnswerEnd | null; title: string; message: string; children?: ReactNode }) {
  const ends = useAnswerEnds(ctx)
  const { box, ref } = useHandOn(item, ends, end?.n ?? null)
  useEffect(() => { if (end !== null && ends.takeFocus(end)) box.current?.focus?.() }, [ends, end, box])
  return <div ref={ref} className="fc2-wa-end" tabIndex={-1} data-part="answer-end" data-end={end?.end ?? 'saved'}>
    <div key="s" id={domId(item, 'end')} role="status"><strong key="t">{marked(title)}</strong><p key="m">{marked(message)}</p></div>
    {children}
  </div>
}

/** The way out while nothing can be sent: a fresh read, never another post. */
function Check({ ctx, end }: { ctx: PluginContext; end: AnswerEnd }) {
  const client = useQueryClient()
  const [busy, setBusy] = useState(false)
  const check = () => {
    if (busy) return
    setBusy(true)
    void checkAnswer(ctx, client, end).then(() => { setBusy(false) })
  }
  return <button type="button" className="fc2-btn" data-action="check-answer" aria-disabled={busy ? 'true' : undefined} onClick={check}>{'Refresh'}</button>
}

/** What `end` says: an unconfirmed one only why it could not be checked, once that was tried. */
const messageOf = (end: AnswerEnd): string => {
  if (end.unread === null) return end.message
  return [end.end === 'unconfirmed' ? null : end.message, end.choice, end.unread].filter(Boolean).join(' ')
}

/** `check`: nothing on screen can be sent, so a fresh read is offered. `earlier`: it stands above another question. */
const Ended = ({ ctx, end, check = false, earlier = false }: { ctx: PluginContext; end: AnswerEnd; check?: boolean; earlier?: boolean }) =>
  <Outcome ctx={ctx} item={end.item} end={end} title={earlier ? `Earlier question: ${end.title}` : end.title} message={messageOf(end)}>{check ? <Check ctx={ctx} end={end} /> : null}</Outcome>

/** Once its item left the Inbox: what was asked, for which work, and how the submission ended. */
export function AnswerReceipt({ ctx, end }: { ctx: PluginContext; end: AnswerEnd }) {
  const { item } = end
  return <article className="fc2-work-item" data-part="answer-receipt" data-id={item.id}><div className="fc2-iv">
    <header key="h" className="fc2-iv-head">
      <h2 key="q" className="fc2-iv-headline" data-by="worker">{marked(item.intervention?.headline ?? item.title)}</h2>
      <p key="m" className="fc2-iv-meta">{marked([item.title, item.repo].filter(Boolean).join(' \u00b7 '))}</p>
    </header>
    <Ended key="end" ctx={ctx} end={end} check={end.end === 'unconfirmed' || end.unread !== null} />
  </div></article>
}

interface ActProps { ctx: PluginContext; item: InboxItemV2; action: ActionV2; label: string; sending: ActionV2 | undefined }

/** The one button of an option, or of the resume (`data-action`), each naming the choice it is about. */
function Submit({ ctx, item, action, label, sending, describedBy, children }: ActProps & { describedBy: string; children: ReactNode }) {
  const client = useQueryClient()
  const shownIn = useAnswerEnds(ctx)
  const { ref } = useHandOn(item, shownIn, null)
  const locked = sending !== undefined || !action.enabled
  // Shown for one connection or profile, it sends nothing to another.
  const submit = () => { if (!locked && answerEndsFor(ctx) === shownIn) void submitAnswer(ctx, client, item, action, label) }
  return <button ref={ref} type="button" className={`fc2-btn fc2-wa-send${action.kind === 'resume_worker' ? ' fc2-btn--pri' : ''}`} data-action={action.kind} data-offer={actionId(action)}
    aria-label={`${action.label}: ${label}`} aria-describedby={describedBy} disabled={!action.enabled} aria-disabled={locked ? 'true' : undefined}
    aria-busy={sending !== undefined && actionId(sending) === actionId(action) ? 'true' : undefined}
    onClick={submit}>{children}</button>
}

function Option({ option: o, ...act }: Omit<ActProps, 'label' | 'action'> & { option: InterventionOptionV2; action: ActionV2 | undefined }) {
  const { item, action } = act
  const id = domId(item, `opt-${o.id}`)
  return <li className="fc2-wa-row" data-option={o.id}>
    <div key="c" className="fc2-wa-copy">
      <span key="h" className="fc2-iv-opt-h"><span key="l" data-by="worker" data-part="option-label">{marked(o.label)}</span>{o.recommended ? <span key="r" className="fc2-iv-rec">{'Recommended'}</span> : null}</span>
      <span key="t" id={id} className="fc2-iv-opt-c" data-by="worker">{marked(o.consequence)}</span>
    </div>
    {action === undefined || !action.enabled ? null
      : <Submit key="s" {...act} action={action} label={o.label} describedBy={`${id} ${domId(item, 'effect')}`}>{marked(action.label)}{PLANE}</Submit>}
  </li>
}

const Sending = ({ text }: { text: string | null }) => <p className="fc2-help fc2-wa-busy" role="status" data-part="sending">{text === null ? '' : marked(text)}</p>

/** The options, under what a click does (or why none can be sent now), said once. */
function Options({ ctx, item, iv, actions, sending }: { ctx: PluginContext; item: InboxItemV2; iv: InterventionV2; actions: readonly ActionV2[]; sending: ActionV2 | undefined }) {
  const first = actions[0]
  const why = actions.some(a => a.enabled) ? null : first?.disabled_reason ?? 'Not available right now.'
  const chosen = iv.options.find(o => o.id === sending?.pins['option_id'])
  return <div className="fc2-wa" data-part="answers">
    <p key="e" id={domId(item, 'effect')} className={why === null ? 'fc2-iv-text' : 'fc2-act-reason'} data-part={why === null ? 'effect' : 'withheld'}>{marked(why ?? first?.consequence_label ?? '')}</p>
    <ul key="o" className="fc2-wa-list">{iv.options.map(o => <Option key={o.id} ctx={ctx} item={item} option={o} sending={sending} action={actions.find(a => a.pins['option_id'] === o.id)} />)}</ul>
    <Sending key="b" text={chosen === undefined ? null : `Sending \u201c${chosen.label}\u201d\u2026`} />
  </div>
}

/** A saved answer whose Card is still blocked, with what the last submission (`end`) says of it: only its resume is
 * offered. */
function Saved({ ctx, item, label, action, sending, end }: ActProps & { end: AnswerEnd | null }) {
  const why = domId(item, 'why')
  return <Outcome ctx={ctx} item={item} end={end} title={`Answer saved: ${label}`} message={end?.message ?? 'The comment was added, but this Card is still blocked.'}>
    <Submit key="r" ctx={ctx} item={item} label={label} action={action} sending={sending} describedBy={why}>{marked(action.label)}</Submit>
    <p key="w" id={why} className={action.enabled ? 'fc2-help' : 'fc2-act-reason'}>{marked(action.enabled ? action.consequence_label : action.disabled_reason ?? 'Not available right now.')}</p>
    <Sending key="b" text={sending === undefined ? null : 'Resuming this Card\u2026'} />
  </Outcome>
}

/** The current question, or its saved answer, under what the last submission still says of it. `after`: that submission, said
 * or not; if nothing can be sent since, a fresh read is offered. */
function Current({ ctx, item, iv, end, after }: { ctx: PluginContext; item: InboxItemV2; iv: InterventionV2; end: AnswerEnd | null; after: AnswerEnd | null }) {
  const actions = answerActions(item)
  const sending = sendingOf(ctx, item)
  const resume = actions.find(a => a.kind === 'resume_worker')
  const answer = iv.answer ?? null
  const check = after === null || actions.some(a => a.enabled) ? null : <Check key="check" ctx={ctx} end={after} />
  if (resume !== undefined && answer !== null) return <><Saved key="saved" ctx={ctx} item={item} label={answer.label} action={resume} sending={sending} end={end} />{check}</>
  return <>
    {end === null ? null : <Ended key="end" ctx={ctx} end={end} earlier={!end.replaced && end.key !== iv.request_key} />}
    <Options key="opts" ctx={ctx} item={item} iv={iv} actions={actions} sending={sending} />
    {check}
  </>
}

/** Whether to offer a read while `end` stands alone: not once sent, nor while the read after a refusal is under way. */
const canCheck = (end: AnswerEnd): boolean => end.end === 'unconfirmed' || (end.end === 'refused' && (end.settled || end.unread !== null))

/**
 * The answer half of the card: until the Inbox was read again after a submission, only how it ended (nothing can be
 * sent from what is shown); then that end above the current question or saved answer.
 */
export function WorkerAnswer({ ctx, item: listed }: { ctx: PluginContext; item: InboxItemV2 }) {
  useActionExecutor(ctx)
  const { end, item, seen } = useShownAfter(ctx, listed.id, listed)
  if (item?.intervention != null) return <Current ctx={ctx} item={item} iv={item.intervention} end={end} after={seen} />
  return end === null ? null : <Ended ctx={ctx} end={end} check={canCheck(end)} />
}
