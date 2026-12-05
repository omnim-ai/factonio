import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, MouseEvent } from 'react'
import type { ActionError } from '../../api/queries'
import { invalidateKeys, postTrailDecision, useAction, useDecisionAttempt } from '../../api/queries'
import { host, useQueryClient, useState } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { fieldOf } from '../../pure/barrier'
import { WORKSTREAM_SLUG_RE } from '../../pure/constants'
import { trailDecisions } from '../../pure/trail'
import type { Card, TrailDecision } from '../../types/domain'

type DesignKind = 'approve' | 'revise'

/** The decision this sidebar just appended (`kind` + the trail row the server echoed back). */
interface DesignRecord {
  kind: DesignKind | null
  row: TrailDecision | null
}

/** `POST /trail/decisions` body for a human design approval / revision request. */
interface DesignDecisionBody {
  decision: string
  phase: 'design'
  why: string
  confirmed: true
  workstream?: string
  card_id?: string
}

type DesignCard = Pick<Card, 'id' | 'workstream'>

interface DesignControlView {
  recorded: DesignRecord | null
  state: string
  kind: DesignKind | null
  approve: boolean
  code: string
  note: string
  busy: boolean
  err: ActionError | null
  setNote: (note: string) => void
  setKind: (kind: DesignKind | null) => void
  send: () => unknown
  cancel: () => void
}

function designDecisionBody(card: DesignCard, code: string, note: string) {
  const body: DesignDecisionBody = {
    decision: code,
    phase: 'design',
    why: note.trim() || 'Design approved from the Factonio sidebar.',
    confirmed: true
  }
  if (typeof card.workstream === 'string' && WORKSTREAM_SLUG_RE.test(card.workstream)) body.workstream = card.workstream
  if (card.id) body.card_id = card.id
  return body
}

function designStatePill(state: string) {
  return <span className="fc-sb-tag" data-tone={state === 'awaiting' ? 'warn' : state === 'approved' ? 'pass' : 'info'} data-field="design-state">
    {state === 'awaiting' ? 'awaiting approval' : state}
  </span>
}

function designRecordedBanner(recorded: DesignRecord) {
  const id = recorded.row?.id
  return <Banner tone={recorded.kind === 'approve' ? 'ok' : 'info'} icon="check" title={recorded.kind === 'approve' ? 'Design approved' : 'Revision requested'}>
    {'by you · just now'}
    {id ? [' · ', <code key="c">{id}</code>, ' logged to the Decision Trail'] : null}
  </Banner>
}

function designNoteField(v: DesignControlView) {
  return <label key="l">
    {v.approve ? 'Note (optional)' : 'What needs to change? (required)'}
    <textarea className="fc-input" rows={2} data-field="design-note" value={v.note} disabled={v.busy} placeholder={v.approve ? 'Anything the builder should know' : 'e.g. Attention banner should collapse to one line when clean'} onChange={(ev: ChangeEvent<HTMLTextAreaElement>) => v.setNote(ev?.target?.value ?? '')} />
  </label>
}

function designConfirmActions(v: DesignControlView) {
  return <div key="a" className="fc-sb-confirm-a">
    <button type="button" className="fc-sb-btn fc-sb-btn--primary" data-action="design-confirm" disabled={v.busy || (!v.approve && !v.note.trim())} onClick={v.send}>
      {v.busy ? <span key="s" className="fc-spin" aria-hidden="true" /> : null}
      {v.approve ? 'Confirm approval' : 'Send revision request'}
    </button>
    <button type="button" className="fc-sb-btn" data-action="design-cancel" disabled={v.busy} onClick={v.cancel}>
      {'Cancel'}
    </button>
  </div>
}

function designConfirmForm(v: DesignControlView) {
  const err = v.err
  return <div className="fc-sb-confirm" role="group" aria-label={v.approve ? 'Confirm design approval' : 'Request design revision'}>
    {err ? <Banner key="e" tone="bad" title={err.status ? `Not recorded (${err.status}).` : 'Not recorded.'}>
        {'Your note is kept.'}
      </Banner> : null}
    {designNoteField(v)}
    <div key="n" className="fc-sb-confirm-note">
      <Icon name="person" size={11} />
      <span>{'Appends an immutable human decision · '}<code>{v.code}</code></span>
    </div>
    {designConfirmActions(v)}
  </div>
}

function designApproveButtons(setKind: (kind: DesignKind | null) => void) {
  return <div className="fc-sb-appr-a">
    <button type="button" className="fc-sb-btn fc-sb-btn--primary" data-action="design-approve" onClick={() => setKind('approve')}>
      <Icon name="check" size={11} />
      {'Approve Design'}
    </button>
    <button type="button" className="fc-sb-btn" data-action="design-revise" onClick={() => setKind('revise')}>
      {'Request Revision'}
    </button>
  </div>
}

// Recorded banner, nothing (not awaiting), the confirm form, or the Approve / Revise buttons.
function designControl(v: DesignControlView) {
  if (v.recorded) return designRecordedBanner(v.recorded)
  if (v.state !== 'awaiting') return null
  if (v.kind) return designConfirmForm(v)
  return designApproveButtons(v.setKind)
}

export function DesignApproval({ ctx, card, state: initial }: { ctx: PluginContext; card: DesignCard; state: string }) {
  const queryClient = useQueryClient()
  const [kind, setKind] = useState<DesignKind | null>(null)
  const [note, setNote] = useState('')
  const [action, run, setAction] = useAction<DesignRecord>()
  // One idempotency key per unchanged request: a retry reuses it; an edit, success, cancel or kind switch rotates it.
  const attempt = useDecisionAttempt()
  const busy = action.status === 'busy'
  const recorded = action.status === 'ok' ? action.result : null
  const state = recorded ? (recorded.kind === 'approve' ? 'approved' : 'revising') : initial
  const approve = kind === 'approve'
  const code = approve ? 'approve_design' : 'request_design_revision'
  const send = async () => {
    if (busy || (!approve && !note.trim())) return
    const body = designDecisionBody(card, code, note)
    const key = attempt.keyFor(body)
    // The echoed row goes through the ledger's row filter, so a malformed echo records no row rather than a bad one.
    const res = await run(async () => ({ kind, row: trailDecisions({ decisions: [fieldOf(await postTrailDecision(ctx, body, key), 'decision')] })[0] ?? null }))
    if (res.ok) {
      attempt.clear()
      host.notify?.({ kind: 'info', message: approve ? 'Design approved' : 'Revision requested' })
      invalidateKeys(queryClient, [['factonio', 'trail']])
    }
  }
  const ctl = designControl({
    recorded,
    state,
    kind,
    approve,
    code,
    note,
    busy,
    err: action.status === 'error' ? action.error : null,
    setNote,
    setKind: (next: DesignKind | null) => { attempt.clear(); setKind(next) },
    send,
    cancel: () => { attempt.clear(); setKind(null); setAction({ status: 'idle' }) }
  })
  return <div className="fc-sb-appr" data-state={state} onClick={(e: MouseEvent<HTMLDivElement>) => e?.stopPropagation?.()}>
    <div key="p" className="fc-sb-appr-top">{designStatePill(state)}</div>
    {ctl ? <div key="c">{ctl}</div> : null}
  </div>
}
