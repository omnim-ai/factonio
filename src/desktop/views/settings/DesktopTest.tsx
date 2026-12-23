import type { PluginContext } from '@hermes/plugin-sdk'
import type { FormEvent, ReactNode, RefObject } from 'react'
import { CHOICES } from '../../api/desktopTest'
import type { Phase, Review } from '../../api/desktopTest'
import { DesktopTestSession, ENTRY } from '../../api/desktopTestSession'
import type { TestView, View } from '../../api/desktopTestSession'
import { useEffect, useMemo, useRef, useState } from '../../api/runtime'
import { Disclosure } from '../../components/Disclosure'
import { KeyValue } from '../../components/KeyValue'

const OPEN_COMMAND = 'hermes factonio decision-host open --desktop --json'
const showCommand = (id: string): string => `hermes factonio decision-host show ${id} --json`

const READ_ONLY = 'Do not submit again. Check again only reads this test.'

/** Title and guidance per phase; `{choice}` and `{reason}` are the view's. */
const COPY: Readonly<Record<TestView['phase'], readonly [title: string, copy: string]>> = {
  loading: ['Loading test…', ''],
  checking: ['Checking this test…', ''],
  sending: ['Recording {choice}…', 'Do not submit again.'],
  ready: ['Ready to choose', 'Compare these terms with your terminal. If anything differs, stop. Either choice records only this test.'],
  closed: ['Test unavailable', 'This request cannot record a choice. Stop if access was refused.'],
  expired: ['Test expired', 'This test is closed. No choice is available.'],
  recorded: ['Test choice recorded', 'Compare the original terms and receipt in your terminal. Stop if anything differs. This receipt does not prove who sent the choice or which app they used.'],
  uncertain: ['Outcome uncertain{choice}', `{reason} ${READ_ONLY}`],
  refused: ['Submission refused', 'Stop the trial. No further choice is available. Check again only reads this test.'],
  changed: ['Test does not match', `{reason} Stop the trial. ${READ_ONLY}`],
  mismatch: ['Receipt does not match', `{reason} Stop the trial. ${READ_ONLY}`],
  stale: ['Cannot refresh', 'These are the last terms shown. Do not choose from this copy.'],
  unavailable: ['Test unavailable', 'Cannot read an eligible Desktop test. Check the ID, host and profile. Stop if access was refused.'],
  unlockable: ['Test unavailable', 'This Desktop cannot save a submission lock, so no choice is offered. Nothing was sent from this review. An earlier attempt may still be recorded. Check again only reads this test.'],
}
const WARN: ReadonlySet<string> = new Set<Phase>(['closed', 'expired', 'uncertain', 'refused', 'changed', 'mismatch', 'stale', 'unavailable', 'unlockable'])
/** Phases with nothing left to read back, and phases that may move on to another test. */
const NO_CHECK: ReadonlySet<string> = new Set<View['phase']>(['loading', 'checking', 'sending', 'closed', 'expired', 'unavailable'])
const CHANGE_ID: ReadonlySet<string> = new Set<Phase>(['ready', 'closed', 'expired', 'recorded', 'stale', 'unavailable', 'unlockable'])

function textOf(view: TestView): { title: string; copy: string } {
  const [title, copy] = COPY[view.phase]
  const choice = view.phase === 'uncertain' && view.choice !== null ? ` · ${view.choice}` : view.choice ?? ''
  return { title: title.replace('{choice}', choice), copy: copy.replace('{reason}', view.reason) }
}

/** Focus `target` after a view change, unless another setting holds the focus (a removed control leaves it on the body). */
function moveFocus(target: HTMLElement | null): void {
  const active = globalThis.document?.activeElement
  if (!active || active === document.body || active.closest?.('.fc2-dt-body')) target?.focus()
}

function Terms({ review }: { review: Review }) {
  return <>
    <h3 key="q" className="fc2-dt-q">{review.question}</h3>
    <p key="e" className="fc2-dt-p">{review.effect}</p>
    <KeyValue key="t" rows={[['Test ID', review.id], ['Version', review.version], ['Terms digest', review.terms_digest], ['Expires', review.expires_at]]} />
  </>
}

function Status({ view, statusRef }: { view: TestView; statusRef: RefObject<HTMLElement | null> }) {
  const { title, copy } = textOf(view)
  const receipt = view.phase === 'recorded' || view.phase === 'stale' ? view.review?.receipt : null
  return <article ref={statusRef} className="fc2-dt-status" data-phase={view.phase} data-tone={WARN.has(view.phase) ? 'warn' : 'info'} aria-label={title} tabIndex={-1}>
    <strong key="t">{title}</strong>
    {receipt ? <KeyValue key="r" rows={[['Receipt ID', receipt.id], ['Choice', receipt.choice], ['Recorded', receipt.recorded_at], ['Audience', receipt.surface], ['Continuation', 'not_requested']]} /> : null}
    {copy ? <p key="c" className="fc2-dt-p">{copy}</p> : null}
    {receipt ? <code key="s" className="fc2-dt-cmd">{showCommand(view.id)}</code> : null}
  </article>
}

function Lookup({ notice, fieldRef, onReview }: { notice: string; fieldRef: RefObject<HTMLInputElement | null>; onReview: (id: string) => void }) {
  const [id, setId] = useState('')
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (id.trim() !== '') onReview(id)
  }
  return <>
    <p key="h" className="fc2-dt-p">{'In your own interactive terminal on this host and profile, run:'}</p>
    <code key="o" className="fc2-dt-cmd">{OPEN_COMMAND}</code>
    <p key="p" className="fc2-dt-p">{'Paste '}<b key="b">{'request.id'}</b>{' below. The test lasts 30 minutes.'}</p>
    <form key="f" className="fc2-dt-row" onSubmit={submit}>
      <label key="l" className="fc2-dt-label" htmlFor="fc2-dt-id">{'Test ID'}</label>
      <input key="i" ref={fieldRef} id="fc2-dt-id" className="fc2-in fc2-mono" autoComplete="off" spellCheck={false} value={id} onChange={e => setId(e.target.value)} />
      <button key="b" type="submit" className="fc2-btn" data-action="review-test" disabled={id.trim() === ''}>{'Review test'}</button>
    </form>
    {notice ? <p key="n" className="fc2-dt-notice">{notice}</p> : null}
  </>
}

/** Settings: the owner's on-demand Desktop test. Opening it reads nothing; only Confirm or Decline submits, once. */
export function DesktopTest({ ctx }: { ctx: PluginContext }) {
  const session = useMemo(() => new DesktopTestSession(ctx), [ctx])
  const [view, setView] = useState<View>(ENTRY)
  useEffect(() => session.start(setView), [session])
  const statusRef = useRef<HTMLElement | null>(null)
  const fieldRef = useRef<HTMLInputElement | null>(null)
  const shownRef = useRef<View>(view)
  useEffect(() => {
    if (shownRef.current === view) return
    shownRef.current = view
    moveFocus(view.phase === 'entry' ? fieldRef.current : statusRef.current)
  }, [view])
  const button = (action: string, label: string, run: () => void): ReactNode =>
    <button key={action} type="button" className="fc2-btn" data-action={action} onClick={run}>{label}</button>
  const said = view.phase === 'entry' ? view.notice : Object.values(textOf(view)).join(' ')
  return <div className="fc2-dt">
    <Disclosure key="d" id="fc2-desktop-test" summary="Desktop test">
      <div key="s" className="fc2-dt-body">
        <p key="w" className="fc2-dt-why">{'Test whether Factonio can record a choice from Desktop. Neither choice authorizes or resumes work.'}</p>
        {view.phase === 'entry' ? <Lookup key="l" notice={view.notice} fieldRef={fieldRef} onReview={id => session.review(id)} /> : <section key="v" className="fc2-dt-review">
          {view.review ? <Terms key="t" review={view.review} /> : null}
          <Status key="s" view={view} statusRef={statusRef} />
          <div key="a" className="fc2-dt-row">
            {view.phase === 'ready' ? CHOICES.map(c => button(c, c === 'confirm' ? 'Confirm' : 'Decline', () => session.choose(c))) : null}
            {NO_CHECK.has(view.phase) ? null : button('check-again', 'Check again', () => session.check())}
            {CHANGE_ID.has(view.phase) ? button('change-id', 'Change ID', () => session.changeId()) : null}
          </div>
        </section>}
      </div>
    </Disclosure>
    <div key="live" role="status" className="fc2-sr-only">{said}</div>
  </div>
}
