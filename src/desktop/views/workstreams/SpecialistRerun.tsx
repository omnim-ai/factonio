// One reviewer's Rerun in the Inspector: its served offer, the inline confirmation (`Why`, then Confirm or Cancel) and
// why there is none. What a confirmation holds and what becomes of it is kept in `api/specialistRerun.ts`.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { RefObject } from 'react'
import { actionId, charCount, inputErrors, useActionExecutor, valueOf } from '../../api/actions'
import { useFocusWhen } from '../../api/host'
import { useEffect, useQueryClient, useRef } from '../../api/runtime'
import { rerunOffer, seenOf } from '../../api/specialistRerun'
import type { RerunFailure, RerunNotice, RerunTerms, Seen, SpecialistReruns } from '../../api/specialistRerun'
import { focusIsFree, holdsFocus } from '../../components/actionParts'
import { Receipt } from '../../components/Receipt'
import type { ActionV2, SpecialistReviewV2, SpecialistReviewerV2 } from '../../types/api.generated'

/** Where the section's reviewers can be rerun: the kept state and the Unit it belongs to. */
export interface RerunHost {
  readonly ctx: PluginContext
  readonly reruns: SpecialistReruns
  readonly unit: string
  readonly roundId: string | null
  /** This server takes reruns. */
  readonly capable: boolean
}

/** Close every confirmation whose evidence `review` no longer shows. */
export function useRerunWatch({ reruns, unit, roundId, capable }: RerunHost, review: SpecialistReviewV2): void {
  const rows = JSON.stringify(review.reviewers.map(r => seenOf(r, rerunOffer(r, roundId, capable), roundId)))
  useEffect(() => { reruns.observe(unit, JSON.parse(rows) as Seen[], focusIsFree) }, [reruns, unit, rows])
}

const REFRESH: Readonly<Record<NonNullable<RerunNotice['refresh']>, string>> = {
  pending: ' Refreshing the Unit\u2026', done: ' Refreshed Unit shown below.', failed: ' The refresh failed. Last known Unit shown below.',
}

function Notice({ notice }: { notice: RerunNotice }) {
  const ref = useFocusWhen<HTMLParagraphElement>(notice.go)
  return <p ref={ref} tabIndex={-1} className="fc2-sr-notice" data-notice={notice.kind}>{`${notice.text}${notice.refresh === undefined ? '' : REFRESH[notice.refresh]}`}</p>
}

/** What became of this Unit's reruns, beside the round's facts: a refusal interrupts, the rest is announced politely. */
export function RerunNotices({ reruns, unit }: RerunHost) {
  const all = reruns.notices(unit)
  const of = (conflict: boolean) => all.filter(([, n]) => (n.kind === 'conflict') === conflict).map(([key, n]) => <Notice key={key} notice={n} />)
  const refused = of(true)
  return <>
    <div key="s" role="status">{of(false)}</div>
    {refused.length === 0 ? null : <div key="a" role="alert">{refused}</div>}
  </>
}

/** A Rerun that cannot be started, beside why. */
function Held({ id, name, reason }: { id: string; name: string; reason: string }) {
  return <div className="fc2-act fc2-sr-rerun" data-kind="rerun_specialist" data-state="disabled">
    <button key="b" type="button" className="fc2-btn" disabled aria-label={`Rerun ${name}`} aria-describedby={`${id}-reason`}>{'Rerun'}</button>
    <p key="r" id={`${id}-reason`} className="fc2-act-reason">{reason}</p>
  </div>
}

const Failure = ({ id, failure }: { id: string; failure: RerunFailure | null }) =>
  (failure === null ? null : <p id={`${id}-err`} className="fc2-err" role="alert">{failure.text}</p>)

interface WhyProps {
  id: string; name: string; max: number; why: string; count: number; over: boolean; locked: boolean; failure: RerunFailure | null
  inputRef: RefObject<HTMLTextAreaElement | null>; onEdit: (v: string) => void
}

/** The required reason with the live count of what would be posted. No `maxLength`: a longer paste stays whole and says why it cannot be sent. */
function Why({ id, name, max, why, count, over, locked, failure, inputRef, onEdit }: WhyProps) {
  const invalid = over || failure?.field === true
  const described = [`${id}-effect`, `${id}-count`, ...(failure === null ? [] : [`${id}-err`])].join(' ')
  return <div className="fc2-field">
    <div key="l" className="fc2-sr-why-head">
      <label key="l" className="fc2-label" htmlFor={`${id}-why`}>{'Why'}<span key="n" className="fc2-sr-only">{` for ${name}`}</span>{` (required, 1\u2013${max} characters)`}</label>
      <span key="c" id={`${id}-count`} className="fc2-help" data-part="count" data-over={over ? 'true' : undefined}>{`${count} / ${max}`}</span>
    </div>
    <textarea key="i" ref={inputRef} id={`${id}-why`} name="why" className="fc2-in" rows={3} required value={why} readOnly={locked}
      aria-invalid={invalid ? 'true' : 'false'} aria-describedby={described} onChange={e => onEdit(String(e.target.value))} />
  </div>
}

/** The served consequence, its question first. */
function Effect({ id, name, text }: { id: string; name: string; text: string }) {
  const ask = `Rerun ${name}?`
  return <p id={`${id}-effect`} className="fc2-act-consequence">{text.startsWith(ask) ? [<b key="q">{ask}</b>, text.slice(ask.length)] : text}</p>
}

interface ControlProps { host: RerunHost; terms: RerunTerms; id: string }

interface ButtonsProps { name: string; ready: boolean; locked: boolean; onConfirm: () => void; onCancel: () => void }

/** Submitting, Confirm keeps the focus and does nothing. */
function Buttons({ name, ready, locked, onConfirm, onCancel }: ButtonsProps) {
  return <div className="fc2-act-row">
    <button key="ok" type="button" className="fc2-btn fc2-btn--pri" data-action="confirm" aria-label={locked ? `Submitting\u2026 rerun of ${name}` : `Confirm rerun of ${name}`}
      disabled={!ready} aria-disabled={locked ? 'true' : undefined} onClick={onConfirm}>{locked ? 'Submitting\u2026' : 'Confirm'}</button>
    <button key="no" type="button" className="fc2-btn" data-action="cancel" aria-label={`Cancel rerun of ${name}`} disabled={locked} onClick={onCancel}>{'Cancel'}</button>
  </div>
}

/** The reason on show, as sent while its request is out, else as typed; the shared input check decides whether it may be sent. */
function reasonOf({ host, terms }: ControlProps, locked: boolean) {
  const slot = host.reruns.slot(host.unit, terms.seen.reviewer)
  const why = locked ? slot?.sent ?? '' : host.reruns.draft(terms.action)
  const max = terms.action.inputs[0]?.max_length ?? 0
  const count = charCount(valueOf({ why }, 'why'))
  const ready = inputErrors(terms.action, { why })['why'] === undefined
  return { why, max, count, ready, over: !ready && count > 0, failure: slot?.failure ?? null, focus: slot?.why }
}

function Form({ locked, ...p }: ControlProps & { locked: boolean }) {
  const { host, terms, id } = p
  const { reruns } = host
  const { action, name } = terms
  const client = useQueryClient()
  const rootRef = useRef<HTMLDivElement | null>(null)
  const { why, max, count, over, ready, failure, focus } = reasonOf(p, locked)
  const inputRef = useFocusWhen<HTMLTextAreaElement>(focus)
  const mayFocus = () => focusIsFree() || holdsFocus(rootRef.current)
  const confirm = async () => {
    if (locked || !ready) return
    const again = await reruns.submit(host.ctx, terms, client, mayFocus)
    if (again && mayFocus()) reruns.toWhy(terms)  // never back from where the owner went meanwhile
  }
  return <div ref={rootRef} className="fc2-act fc2-confirm fc2-sr-rerun" data-kind={action.kind} data-offer={actionId(action)} data-confirmation="confirm" role="group" aria-label={`Rerun ${name}`} aria-busy={locked ? 'true' : 'false'}>
    <Effect key="c" id={id} name={name} text={action.consequence_label} />
    <Why key="w" id={id} name={name} max={max} why={why} count={count} over={over} locked={locked} failure={failure} inputRef={inputRef} onEdit={v => reruns.edit(terms, v)} />
    <Buttons key="row" name={name} ready={ready} locked={locked} onConfirm={() => { void confirm() }} onCancel={() => reruns.cancel(terms)} />
    <span key="p" className="fc2-sr-only" role="status">{locked ? `Submitting the rerun of ${name}\u2026` : ''}</span>
    <Failure key="e" id={id} failure={failure} />
  </div>
}

function Closed({ host, terms, id }: ControlProps) {
  const slot = host.reruns.slot(host.unit, terms.seen.reviewer)
  const ref = useFocusWhen<HTMLButtonElement>(slot?.opener)
  return <div className="fc2-act fc2-sr-rerun" data-kind={terms.action.kind} data-offer={actionId(terms.action)} data-state="closed">
    <button key="b" ref={ref} type="button" className="fc2-btn" data-action="open-confirm" aria-label={`Rerun ${terms.name}`} aria-expanded="false" onClick={() => host.reruns.open(terms)}>{'Rerun'}</button>
    <Failure key="e" id={id} failure={slot?.failure ?? null} />
  </div>
}

const REFUSED = 'This offer was refused. The Unit has to be read again first.'

function Offered({ host, r, action, id }: { host: RerunHost; r: SpecialistReviewerV2; action: ActionV2; id: string }) {
  const { ctx, reruns, unit } = host
  const executor = useActionExecutor(ctx)
  const rootRef = useRef<HTMLDivElement | null>(null)
  const handoffRef = useRef(true)  // the receipt replaces the form, so it takes the focus that form held
  const terms: RerunTerms = { unit, name: r.name, action, seen: seenOf(r, { action }, host.roundId) }
  const settled = executor.settled(action)
  if (settled !== null && settled.phase !== 'refreshing') {
    return <Receipt ctx={ctx} action={action} compact={false} name={`Rerun ${r.name}`} focus={undefined} help={false} rootRef={rootRef} handoffRef={handoffRef} settled={settled} />
  }
  const locked = settled !== null || executor.busy(action)
  if (locked || reruns.isOpen(terms)) return <Form host={host} terms={terms} id={id} locked={locked} />
  if (reruns.isRefused(terms)) return <Held id={id} name={r.name} reason={REFUSED} />
  return <Closed host={host} terms={terms} id={id} />
}

/** The Rerun of current reviewer `r`; nothing on a server that serves none. */
export function SpecialistRerun({ host, r, id }: { host: RerunHost; r: SpecialistReviewerV2; id: string }) {
  const offer = rerunOffer(r, host.roundId, host.capable)
  if (offer === null) return null
  return 'held' in offer ? <Held id={id} name={r.name} reason={offer.held} /> : <Offered host={host} r={r} action={offer.action} id={id} />
}
