// A worker's question the owner can answer in place: each option once with what it changes and its own `Send`, then the
// saved answer with only its resume, or how the last submission ended. Only `Send` and `Retry resume` post. Every
// option, effect and disabled reason is served; what may be sent is the server's `actions[]`.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { actionId, useActionExecutor } from '../../api/actions'
import { useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { answerActions, checkAnswer, sendingOf, submitAnswer, useAnswerEnds } from '../../api/workerAnswer'
import type { AnswerEnd } from '../../api/workerAnswer'
import { marked } from '../../components/Marked'
import type { ActionV2, InboxItemV2, InterventionOptionV2, InterventionV2 } from '../../types/api.generated'

const PLANE = <svg className="fc2-wa-icon" aria-hidden="true" viewBox="0 0 16 16"><path d="M1.5 2 14 8 1.5 14 3 8Z M3 8h6" /></svg>
const domId = (item: InboxItemV2, part: string) => `fc2-wa-${item.id.replace(/[^A-Za-z0-9_-]+/g, '-')}-${part}`

/** An outcome: its title, what it means and its way on. It takes focus once, when `end`'s own submission put it on
 * screen (never on a background read). */
function Outcome({ ctx, end, title, message, children }: { ctx: PluginContext; end: AnswerEnd | null; title: string; message: string; children?: ReactNode }) {
  const ends = useAnswerEnds(ctx)
  const ref = useRef<HTMLDivElement | null>(null)
  useEffect(() => { if (end !== null && ends.takeFocus(end)) ref.current?.focus?.() }, [ends, end])
  return <div ref={ref} className="fc2-wa-end" tabIndex={-1} data-part="answer-end" data-end={end?.end ?? 'saved'}>
    <div key="s" role="status"><strong key="t">{marked(title)}</strong><p key="m">{marked(message)}</p></div>
    {children}
  </div>
}

/** The way out of an unconfirmed end: a fresh read, never another post. */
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

const Ended = ({ ctx, end }: { ctx: PluginContext; end: AnswerEnd }) =>
  <Outcome ctx={ctx} end={end} title={end.title} message={end.message}>{end.end === 'unconfirmed' ? <Check ctx={ctx} end={end} /> : null}</Outcome>

/** Once its item left the Inbox: what was asked, for which work, and how the submission ended. */
export function AnswerReceipt({ ctx, end }: { ctx: PluginContext; end: AnswerEnd }) {
  const { item } = end
  return <article className="fc2-work-item" data-part="answer-receipt" data-id={item.id}><div className="fc2-iv">
    <header key="h" className="fc2-iv-head">
      <h2 key="q" className="fc2-iv-headline" data-by="worker">{marked(item.intervention?.headline ?? item.title)}</h2>
      <p key="m" className="fc2-iv-meta">{marked([item.title, item.repo].filter(Boolean).join(' \u00b7 '))}</p>
    </header>
    <Ended key="end" ctx={ctx} end={end} />
  </div></article>
}

/** The end that still says something about the item shown: a sent answer says nothing of a newer question. */
export function useShownEnd(ctx: PluginContext, item: InboxItemV2): AnswerEnd | null {
  const end = useAnswerEnds(ctx).get(item.id)
  return end !== null && end.end === 'sent' && end.key !== item.intervention?.request_key ? null : end
}

interface ActProps { ctx: PluginContext; item: InboxItemV2; action: ActionV2; label: string; sending: ActionV2 | undefined }

/** The one button of an option, or of the resume (`data-action`), each naming the choice it is about. */
function Submit({ ctx, item, action, label, sending, describedBy, children }: ActProps & { describedBy: string; children: ReactNode }) {
  const client = useQueryClient()
  const locked = sending !== undefined || !action.enabled
  return <button type="button" className={`fc2-btn fc2-wa-send${action.kind === 'resume_worker' ? ' fc2-btn--pri' : ''}`} data-action={action.kind}
    aria-label={`${action.label}: ${label}`} aria-describedby={describedBy} disabled={!action.enabled} aria-disabled={locked ? 'true' : undefined}
    aria-busy={sending !== undefined && actionId(sending) === actionId(action) ? 'true' : undefined}
    onClick={() => { if (!locked) void submitAnswer(ctx, client, item, action, label) }}>{children}</button>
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
  return <Outcome ctx={ctx} end={end} title={`Answer saved: ${label}`} message={end?.message ?? 'The comment was added, but this Card is still blocked.'}>
    <Submit key="r" ctx={ctx} item={item} label={label} action={action} sending={sending} describedBy={why}>{marked(action.label)}</Submit>
    <p key="w" id={why} className={action.enabled ? 'fc2-help' : 'fc2-act-reason'}>{marked(action.enabled ? action.consequence_label : action.disabled_reason ?? 'Not available right now.')}</p>
    <Sending key="b" text={sending === undefined ? null : 'Resuming this Card\u2026'} />
  </Outcome>
}

/**
 * The answer half of the card: until the list was read again after a submission, only how it ended (nothing can be sent
 * from what is shown); then that end above the current question or saved answer.
 */
export function WorkerAnswer({ ctx, item, iv }: { ctx: PluginContext; item: InboxItemV2; iv: InterventionV2 }) {
  useActionExecutor(ctx)
  const end = useShownEnd(ctx, item)
  if (end !== null && (!end.settled || end.end === 'sent')) return <Ended ctx={ctx} end={end} />
  const actions = answerActions(item)
  const sending = sendingOf(ctx, item)
  const resume = actions.find(a => a.kind === 'resume_worker')
  const answer = iv.answer ?? null
  if (resume !== undefined && answer !== null) return <Saved ctx={ctx} item={item} label={answer.label} action={resume} sending={sending} end={end} />
  return <>
    {end === null ? null : <Ended key="end" ctx={ctx} end={end} />}
    <Options key="opts" ctx={ctx} item={item} iv={iv} actions={actions} sending={sending} />
  </>
}
