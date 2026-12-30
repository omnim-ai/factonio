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
import type { InboxItemV2 } from '../../types/api.generated'

type Place = 'rail' | 'page' | 'insp' | 'chat'
interface Props { ctx: PluginContext; question: unknown; place?: Place; focus?: unknown }
interface Target { ctx: PluginContext; id: string; place: Place; focus: unknown }
const MISSING = 'This question is not available here.'
const valid = (id: unknown): id is string => typeof id === 'string' && /^e_[0-9a-f]{12}$/.test(id)
export const questionId = (item: InboxItemV2): unknown => item.kind === 'decision' ? item.actions[0]?.pins['question'] : null

/** Keep only ids, not offers. Results stay outside the pending count. */
export function DepartedQuestions({ ctx, items, place, children }: { ctx: PluginContext; items: InboxItemV2[] | undefined; place: Place; children?: ReactNode }) {
  const scope = useRequestScope()
  const current = useMemo(() => items?.map(questionId).filter(valid) ?? [], [items])
  const [seen, setSeen] = useState({ scope, ids: current })
  useEffect(() => {
    if (seen.scope !== scope) setSeen({ scope, ids: current })
    else if (current.some(id => !seen.ids.includes(id))) setSeen({ scope, ids: [...new Set([...seen.ids, ...current])] })
  }, [scope, current, seen])
  const gone = items === undefined || seen.scope !== scope ? [] : seen.ids.filter(id => !current.includes(id))
  return gone.length === 0 ? children ?? null : gone.map(id => <DecisionCard key={id} ctx={ctx} question={id} place={place} />)
}

/** Validate before mounting even the status query. Ignore all other transcript attributes. */
export function DecisionCard({ ctx, question, place = 'chat', focus }: Props) {
  return valid(question) ? <Question key={question} ctx={ctx} id={question} place={place} focus={focus} /> : <span>{MISSING}</span>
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
  const ready = !!press && !busy && (query.isError || query.data !== undefined)
  useEffect(() => {
    const from = pressed.get(executor)
    if (!ready || from?.id !== id || from.place !== place) return
    if (place === 'chat' && from.source !== cardRef) return
    if (focusIsFree() || holdsFocus(cardRef.current)) resultRef.current?.focus()
  }, [executor, id, place, ready, press])
  return <section ref={cardRef} className="fc2-root fc2-yt fc2-question" aria-label="Owner question" onClickCapture={e => {
    if ((e.target as HTMLElement).closest('[data-action="confirm"]')) pressed.set(executor, { id, place, source: cardRef })
  }}>
    <Content {...props} read={read} resultRef={resultRef} />
  </section>
}

type ResultProps = { read: Read; resultRef: { current: HTMLDivElement | null } }

function Unavailable({ read, resultRef, failed }: ResultProps & { failed: boolean }) {
  const { status, enabled, query, press } = read
  const recorded = press?.recorded
  const check = enabled ? query : status
  return <div ref={resultRef} role="status" tabIndex={-1}>
    {recorded ? marked(`Answer recorded: ${recorded}. `) : null}
    {failed ? 'Factonio could not be reached. ' : press ? 'Checking the result…' : 'Loading question…'}
    {failed && press && !recorded ? 'We could not confirm whether your answer was recorded.' : null}
    {failed ? <button type="button" className="fc2-btn" onClick={() => { void check.refetch() }}>{'Check again'}</button> : null}
  </div>
}

function result(item: InboxItemV2, { busy, press }: Read) {
  const answer = item.intervention?.answer
  const recorded = press?.recorded
  if (busy) return 'Recording your answer…'
  if (answer) return `${recorded ? 'You chose' : 'Recorded answer'}: ${answer.label}. ${item.sentence}`
  if (recorded) return `Answer recorded: ${recorded}. Checking delivery…`
  if (!item.needs_you || !press) return item.sentence
  return press.changed ? 'The facts changed. No answer was recorded. Review the options again.' : 'No answer was recorded. You can try again.'
}

function matches(item: InboxItemV2, id: string) {
  return item.kind === 'decision' && Array.isArray(item.actions) && item.actions.every(a =>
    a.kind === 'decide' && a.pins['question'] === id && a.pins['stream'] === item.workstream)
}

function Content(props: Target & ResultProps) {
  const { status, enabled, query } = props.read
  if (status.data !== undefined && !enabled) return <span>{'These questions need a newer Factonio server.'}</span>
  if (query.isError && parseV2Error(query.error).status === 404) return <span>{MISSING}</span>
  if (!enabled || query.isError || !query.data) return <Unavailable {...props} failed={!!(query.isError || status.isError)} />
  if (!matches(query.data, props.id)) return <span>{MISSING}</span>
  return <Details {...props} item={query.data} />
}

function Details({ ctx, place, focus, item, read, resultRef }: Target & ResultProps & { item: InboxItemV2 }) {
  const iv = item.intervention
  if (!iv?.headline) return <span>{MISSING}</span>
  const open = item.needs_you && !iv.answer && !read.press?.recorded
  return <>
    <span key="ws" className="fc2-help">{marked([item.repo, item.workstream].filter(Boolean).join(' · '))}</span>
    <h3 key="h" className="fc2-yt-h">{marked(iv.headline)}</h3>
    {open && iv.why ? <div key="why">{marked(iv.why)}</div> : null}
    <div key="result" ref={resultRef} tabIndex={-1} role="status" data-part="question-result">{marked(result(item, read))}</div>
    {open ? item.actions.map((a, i) => {
      const recommended = iv.options.some(o => o.id === a.pins['option'] && o.recommended)
      return <div key={actionId(a)} className="fc2-iv-opt">
        <ActionControl key="a" ctx={ctx} action={a} density={place === 'rail' ? 'compact' : 'regular'} focus={i === 0 ? focus : undefined} target={recommended ? 'Recommended' : undefined} />
        <span key="c">{recommended ? <span key="r" className="fc2-iv-rec">{'Recommended · '}</span> : null}{marked(a.consequence_label)}</span>
      </div>
    }) : null}
  </>
}
