import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { actionId, useActionExecutor } from '../../api/actions'
import { useCapabilityQuery } from '../../api/live'
import { useEffect, useMemo, useRef, useState } from '../../api/runtime'
import { useRequestScope } from '../../api/scope'
import { getQuestion, parseV2Error, v2Key } from '../../api/v2'
import { ActionControl } from '../../components/ActionControl'
import { focusIsFree, holdsFocus } from '../../components/actionParts'
import { marked } from '../../components/Marked'
import { Disclosure } from '../../components/Disclosure'
import type { Keep } from '../../components/Disclosure'
import type { InboxItemV2 } from '../../types/api.generated'

type Place = 'rail' | 'page' | 'insp' | 'chat'
interface Props { ctx: PluginContext; question: unknown; place?: Place; focus?: unknown; keep?: Keep | undefined }
interface Target { ctx: PluginContext; id: string; place: Place; focus: unknown; keep: Keep | undefined }
const MISSING = 'This question is not available here.'
const valid = (id: unknown): id is string => typeof id === 'string' && /^e_[0-9a-f]{12}$/.test(id)
const questionKind = (item: InboxItemV2) => ['decision', 'reply_blocked', 'merge_only_limit'].includes(item.kind)
export function questionId(item: InboxItemV2): unknown {
  if (!questionKind(item)) return null
  return item.actions.find(a => a.kind === 'decide' && (item.kind !== 'reply_blocked' || item.intervention?.type === 'blocker' ||
    item.intervention?.options.some(o => o.id === a.pins['option'])))?.pins['question']
}

/** Keep only ids, not offers. Results stay outside the pending count. */
export function DepartedQuestions({ ctx, items, place, children, submitted }: { ctx: PluginContext; items: InboxItemV2[] | undefined; place: Place; children?: ReactNode; submitted?: string | undefined }) {
  const scope = useRequestScope()
  const current = useMemo(() => new Map(items?.flatMap(item => {
    const id = questionId(item)
    return valid(id) ? [[item.id, id] as const] : []
  })), [items])
  const [seen, setSeen] = useState({ scope, ids: current })
  useEffect(() => {
    if (seen.scope !== scope) setSeen({ scope, ids: current })
    else if ([...current].some(([key, id]) => seen.ids.get(key) !== id)) setSeen({ scope, ids: new Map([...seen.ids, ...current]) })
  }, [scope, current, seen])
  if (items === undefined || seen.scope !== scope) return children ?? null
  const gone = [...seen.ids].filter(([key]) => !current.has(key)).map(([, id]) => id)
  if (children != null && items.length > 0) return children
  if (seen.ids.size === 0 && submitted) gone.push(submitted)
  return gone.length === 0 ? children ?? null : gone.map(id => <DecisionCard key={id} ctx={ctx} question={id} place={place} />)
}

/** Validate before mounting even the status query. Ignore all other transcript attributes. */
export function DecisionCard({ ctx, question, place = 'chat', focus, keep }: Props) {
  return valid(question) ? <Question key={question} ctx={ctx} id={question} place={place} focus={focus} keep={keep} /> : <span>{MISSING}</span>
}

function useQuestionRead(ctx: PluginContext, id: string) {
  const executor = useActionExecutor(ctx)
  const press = executor.questionPress(id)
  const busy = executor.outstanding().some(a => a.kind === 'decide' && a.pins['question'] === id)
  const read = useCapabilityQuery(ctx, 'v2_question', {
    queryKey: v2Key('inbox', 'question', useRequestScope(), id, press?.version ?? 0), queryFn: () => getQuestion(ctx, id), retry: false,
  })
  return { ...read, executor, busy, press }
}
type Read = ReturnType<typeof useQuestionRead>

// A result can move out of the pending list; only the initiating surface should take focus.
const pressed = new WeakMap<object, { id: string; place: Place; source: object }>()
function Question(props: Target) {
  const { ctx, id, place } = props
  const read = useQuestionRead(ctx, id)
  const { executor, busy, press, query } = read
  const cardRef = useRef<HTMLElement | null>(null)
  const resultRef = useRef<HTMLDivElement | null>(null)
  // Next can hit the end of a short rail while only the loading line is mounted.
  // Finish aligning the focused heading once the question has its real height.
  const loaded = query.data !== undefined
  useEffect(() => {
    if (place !== 'rail' || !loaded || press) return
    const heading = cardRef.current?.ownerDocument?.activeElement
    if (heading?.matches('[data-action="toggle-item"]') && heading.closest('.fc2-item')?.contains(cardRef.current)) heading.scrollIntoView({ block: 'start' })
  }, [loaded, place, press])
  const ready = !!press && !busy && (query.isError || loaded || !!press.recorded)
  useEffect(() => {
    const from = pressed.get(executor)
    if (!ready || !from || from.id !== id || from.place !== place) return
    if (place === 'chat' && from.source !== cardRef) return
    focusResult(cardRef.current, resultRef.current)
  }, [executor, id, place, ready, press, loaded]) // the read that follows a recorded answer draws the result anew
  return <section ref={cardRef} className="fc2-root fc2-yt fc2-question" aria-label="Owner question" onClickCapture={e => {
    if ((e.target as HTMLElement).closest('[data-action="confirm"]')) pressed.set(executor, { id, place, source: cardRef })
  }}>
    <Earlier read={read} id={id} place={place} />
    <Content {...props} read={read} resultRef={resultRef} />
  </section>
}

function Earlier({ read, id, place }: { read: Read; id: string; place: Place }) {
  const { executor, press } = read
  const earlier = executor.earlierQuestion(id)
  const prior = earlier && !press ? executor.questionPress(earlier) : undefined
  const ref = useRef<HTMLDivElement | null>(null)
  useEffect(() => {
    const from = pressed.get(executor)
    if (from && from.id === earlier && from.place === place && focusIsFree()) ref.current?.focus()
  }, [executor, earlier, place])
  if (!prior || !prior.message || (!prior.recorded && !prior.changed)) return null
  const outcome = prior.recorded ? `Answer recorded: ${prior.recorded}.` : 'Your answer was not sent.'
  return <div ref={ref} role="status" tabIndex={-1} style={{ whiteSpace: 'pre-line' }}>{marked(`Earlier question: ${outcome} ${prior.message}`)}</div>
}

function focusResult(card: HTMLElement | null, receipt: HTMLElement | null) {
  if (!holdsFocus(receipt) && (focusIsFree() || holdsFocus(card))) receipt?.focus()
}

type ResultProps = { read: Read; resultRef: { current: HTMLDivElement | null } }

// A poll can drop the error before its replacement read arrives. Keep the same button
// under the keyboard across that gap, including a remount in a different row.
const checking = new WeakSet<object>()
function CheckAgain({ read, failed }: { read: Read; failed: boolean }) {
  const { status, enabled, query, press } = read
  useEffect(() => { if (failed && press) checking.add(press) }, [failed, press])
  if (!failed && !(press && checking.has(press))) return null
  return <button type="button" className="fc2-btn" data-action="check-answer" aria-disabled={!failed} onClick={() => {
    if (failed) void (enabled ? query : status).refetch()
  }}>{'Check again'}</button>
}

function checkMessage(failed: boolean, press: Read['press']) {
  if (!failed) return press ? 'Checking the result…' : 'Loading question…'
  if (press && !press.recorded && !press.message) return 'Factonio could not be reached. We could not confirm whether your answer was recorded.'
  return 'Factonio could not be reached.'
}

function Unavailable({ read, resultRef, failed }: ResultProps & { failed: boolean }) {
  const { press } = read
  const recorded = press?.recorded
  return <div ref={resultRef} data-part="question-result" style={{ whiteSpace: 'pre-line' }} role="status" tabIndex={-1}>
    {recorded ? marked(`Answer recorded: ${recorded}. `) : null}
    {press?.message ? marked(`${press.message} `) : null}
    {checkMessage(failed, press)}
    <CheckAgain key="check" read={read} failed={failed} />
  </div>
}

function result(item: InboxItemV2, { busy, press }: Read) {
  const answer = item.intervention?.answer
  const recorded = press?.recorded
  if (busy) return 'Recording your answer…'
  if (answer) return `${recorded ? 'You chose' : 'Recorded answer'}: ${answer.label}. ${item.sentence}`
  if (recorded) return `Answer recorded: ${recorded}. ${press.message}`
  if (!item.needs_you || !press) return item.sentence
  return press.changed ? 'The facts changed. No answer was recorded. Review the options again.' : 'No answer was recorded. You can try again.'
}

function matches(item: InboxItemV2, id: string) {
  return questionKind(item) && Array.isArray(item.actions) && item.actions.every(a =>
    a.kind === 'decide' && a.pins['question'] === id && a.pins['stream'] === item.workstream)
}

const foreign = ({ query, press }: Read) => !press && query.isError && parseV2Error(query.error).status === 404

function Content(props: Target & ResultProps) {
  const { status, enabled, query } = props.read
  if (status.data !== undefined && !enabled) return <span>{'These questions need a newer Factonio server.'}</span>
  if (foreign(props.read)) return <span>{MISSING}</span>
  if (!enabled || query.isError || !query.data) return <Unavailable {...props} failed={!!(query.isError || status.isError)} />
  if (!matches(query.data, props.id)) return <span>{MISSING}</span>
  return <Details {...props} item={query.data} />
}

const withheld = (item: InboxItemV2, read: Read) => read.press && !item.actions.some(a => a.enabled)

function Explanation({ id, keep, why }: Pick<Target, 'id' | 'keep'> & { why: string }) {
  const text = <div className="fc2-iv-pre">{marked(why, true)}</div>
  return keep ? <Disclosure id={`fc2-why-${id}`} summary="Why this needs a decision" defaultOpen keep={keep}>{text}</Disclosure> : text
}

function Details({ ctx, place, focus, item, read, resultRef, id, keep }: Target & ResultProps & { item: InboxItemV2 }) {
  const iv = item.intervention
  if (!iv?.headline) return <span>{MISSING}</span>
  const open = item.needs_you && !iv.answer && !read.press?.recorded
  return <>
    <span key="ws" className="fc2-help">{marked([item.repo, item.workstream].filter(Boolean).join(' · '))}</span>
    <h3 key="h" className="fc2-yt-h">{marked(iv.headline)}</h3>
    {open && iv.why ? <Explanation key="why" id={id} keep={keep} why={iv.why} /> : null}
    <div key="result" ref={resultRef} tabIndex={-1} className="fc2-iv-pre" role="status" data-part="question-result">{marked(result(item, read), true)}</div>
    {open ? <>
      <Choices ctx={ctx} item={item} place={place} focus={focus} />
      {withheld(item, read) ? <CheckAgain read={read} failed /> : null}
    </> : null}
  </>
}

function Choices({ ctx, item, place, focus }: Omit<Target, 'id' | 'keep'> & { item: InboxItemV2 }) {
  const reasons = item.actions.flatMap(a => !a.enabled && a.disabled_reason ? [a.disabled_reason] : [])
  return <>
    {[...new Set(reasons)].map(reason => <p key={reason}>{marked(reason)}</p>)}
    {item.actions.map((a, i) => {
      const recommended = item.intervention?.options.some(o => o.id === a.pins['option'] && o.recommended)
      return <div key={actionId(a)} className="fc2-iv-opt" data-option={String(a.pins['option'])}>
        {a.enabled ? <ActionControl key="a" ctx={ctx} action={a} density={place === 'rail' ? 'compact' : 'regular'} focus={i === 0 ? focus : undefined} target={recommended ? 'Recommended' : undefined} /> : marked(a.label)}
        <span key="c">{recommended ? <span key="r" className="fc2-iv-rec">{'Recommended · '}</span> : null}{marked(a.consequence_label)}</span>
      </div>
    })}
  </>
}
