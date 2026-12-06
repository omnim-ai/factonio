import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, MouseEvent } from 'react'
import { COUNTERSIGN_INVALIDATE, invalidateKeys, postCountersign, useAction, useDecisionAttempt } from '../../api/queries'
import { useQueryClient, useState } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { Icon, SbIcon } from '../../components/Icons'
import { countersignBody, countersignFailure, countersignRecordView, countersignSuccess, countersignTargetKey } from '../../pure/countersignRequest'
import type { CountersignBody, CountersignFailure, CountersignRequest, CountersignSuccess } from '../../pure/countersignRequest'
import type { TrailDecision } from '../../types/domain'

/** One `POST /countersign` attempt for target `key`: recorded, or refused / unreachable (never thrown, so the 409 body survives). */
type Outcome = { key: string } & ({ ok: true; success: CountersignSuccess } | { ok: false; failure: CountersignFailure })

interface FormView {
  req: CountersignRequest
  changeRef: string
  covers: readonly string[]
  why: string
  ack: boolean
  busy: boolean
  failure: CountersignFailure | null
  setWhy: (why: string) => void
  setAck: (ack: boolean) => void
  send: () => unknown
  cancel: () => void
}

const sha7 = (sha: string) => sha.slice(0, 7)

const stopClick = (e: MouseEvent<HTMLDivElement>) => e?.stopPropagation?.()

function pinnedFacts(v: FormView) {
  return <div key="f" className="fc-sb-cs-facts">
    <span key="c" className="fc-sb-cs-fact"><span key="l">{'Change'}</span><code key="v">{v.changeRef}</code></span>
    <span key="h" className="fc-sb-cs-fact" title={v.req.expected_head_sha}><span key="l">{'Head'}</span><code key="v">{sha7(v.req.expected_head_sha)}</code></span>
    <span key="k" className="fc-sb-cs-fact"><span key="l">{'Covers'}</span><code key="v">{v.covers.join(', ')}</code></span>
  </div>
}

// A refusal keeps the rationale: red with the server's reason (and a 409's expected failing set); an older gateway
// without the route reads as a calm amber update notice and is never retried automatically.
function failureBanner(f: CountersignFailure | null) {
  if (!f) return null
  if (f.kind === 'unsupported') {
    return <Banner key="e" tone="warn" title="Update Factonio to countersign here.">{'This gateway predates POST /countersign. Your rationale is kept; no automatic retry will run.'}</Banner>
  }
  return <Banner key="e" tone="bad" title={f.status ? `Not recorded (${f.status}).` : 'Not recorded.'}>
    {`${f.detail || 'Factonio could not be reached.'} Your rationale is kept.`}
    {f.expected ? <span key="x" className="fc-banner-detail">{f.expected}</span> : null}
  </Banner>
}

const submitLabel = (v: FormView) => (v.busy ? 'Countersigning…' : v.failure?.kind === 'error' ? 'Retry countersign' : 'Confirm countersign')

function confirmActions(v: FormView) {
  return <div key="a" className="fc-sb-confirm-a">
    <button key="ok" type="button" className="fc-sb-btn fc-sb-btn--primary" data-action="countersign-confirm" disabled={v.busy || !v.why.trim() || !v.ack} aria-busy={v.busy ? 'true' : undefined} onClick={v.send}>
      {v.busy ? <span key="s" className="fc-spin" aria-hidden="true" /> : null}
      {submitLabel(v)}
    </button>
    <button key="no" type="button" className="fc-sb-btn" data-action="countersign-cancel" disabled={v.busy} onClick={v.cancel}>{'Cancel'}</button>
  </div>
}

function confirmForm(v: FormView) {
  return <div className="fc-sb-confirm" role="group" aria-label="Confirm countersign" aria-busy={v.busy ? 'true' : undefined}>
    {failureBanner(v.failure)}
    {pinnedFacts(v)}
    <label key="w" className="fc-sb-cs-field">
      <span key="l">{'Rationale (required)'}</span>
      <textarea key="t" className="fc-input" rows={3} maxLength={4000} data-field="countersign-why" value={v.why} disabled={v.busy} placeholder="Explain why the remaining risk is acceptable for this head" onChange={(ev: ChangeEvent<HTMLTextAreaElement>) => v.setWhy(ev?.target?.value ?? '')} />
    </label>
    <label key="k" className="fc-chk fc-chk--wrap">
      <input key="i" type="checkbox" data-field="countersign-ack" checked={v.ack} disabled={v.busy} onChange={(ev: ChangeEvent<HTMLInputElement>) => v.setAck(!!ev?.target?.checked)} />
      <span key="s">{'I accept the remaining risk for head '}<code>{sha7(v.req.expected_head_sha)}</code>{'. CI, reviews and Mechanical Verification still apply.'}</span>
    </label>
    <div key="n" className="fc-sb-confirm-note">
      <Icon key="i" name="person" size={11} />
      <span key="t">{'Records an immutable owner decision: '}<code>{'countersign_rejection'}</code></span>
    </div>
    {confirmActions(v)}
  </div>
}

function successBanner(s: CountersignSuccess) {
  return <Banner tone="ok" icon="check" title={s.title}>
    {s.id ? [<code key="c">{s.id}</code>, ' logged to the Decision Trail.'] : 'Logged to the Decision Trail.'}
  </Banner>
}

function triggerBar(onOpen: () => void) {
  return <div className="fc-sb-cs-bar">
    <span key="h" className="fc-sb-cs-hint">{'Owner risk acceptance'}</span>
    <button key="b" type="button" className="fc-sb-btn" data-action="countersign-open" onClick={onOpen}>{'Countersign'}</button>
  </div>
}

export interface CountersignActionProps {
  ctx: PluginContext
  /** The pinned countersign target (`countersignRequest`); null renders no action at all. */
  request: CountersignRequest | null
  changeRef: string
  covers: readonly string[]
  /** Called when the owner opens the form, so the drawer stays open while the Unit settles. */
  onEngage?: (() => void) | undefined
}

/** The target the form shows and posts, keyed by its canonical identity (`countersignTargetKey`). */
interface Target { key: string; req: CountersignRequest; covers: readonly string[] }

const targetOf = (req: CountersignRequest | null, covers: readonly string[]): Target | null => (req ? { key: countersignTargetKey(req), req, covers } : null)

async function attemptCountersign(ctx: PluginContext, body: CountersignBody, idempotencyKey: string, target: Target): Promise<Outcome> {
  try {
    return { key: target.key, ok: true, success: countersignSuccess(await postCountersign(ctx, body, idempotencyKey)) }
  } catch (err) {
    return { key: target.key, ok: false, failure: countersignFailure(err) }
  }
}

// A refusal only describes the target it was sent for.
const failureFor = (outcome: Outcome | null, shown: Target) => (outcome && !outcome.ok && outcome.key === shown.key ? outcome.failure : null)

// The target to show: the in-flight one; else the current one; else (the Unit refreshed to countersigned, e.g. after a
// 503 that committed the countersign but not its reconciliation) the failed attempt's own snapshot, for an explicit replay.
function shownTarget(busy: boolean, sent: Target | null, current: Target | null, outcome: Outcome | null): Target | null {
  if (busy && sent) return sent
  return current ?? (outcome && !outcome.ok && sent?.key === outcome.key ? sent : null)
}

// Success is shown only while no other target is current (the same one, or the Unit settled).
const recordedFor = (outcome: Outcome | null, current: Target | null) => (outcome?.ok && (!current || current.key === outcome.key) ? outcome.success : null)

/** The owner Countersign of a rejected / inconclusive round: one inline confirmation with a required rationale and a
 *  single-flight `POST /countersign` whose idempotency key is reused on retry until success, cancel or an edit.
 *  The acknowledgment and a shown failure bind to the target identity, and the key to the posted body: a refresh to
 *  another head, failing set or panel unchecks the acknowledgment and posts under a fresh key (the rationale draft is
 *  kept); an in-flight submission keeps showing the exact target it sent. Success binds to its target too, and a failed
 *  attempt stays replayable (same key) after a refresh shows the Unit countersigned, until Cancel or a successful replay. */
export function CountersignAction({ ctx, request, changeRef, covers, onEngage }: CountersignActionProps) {
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [why, setWhy] = useState('')
  const [ackKey, setAckKey] = useState<string | null>(null)
  const [sent, setSent] = useState<Target | null>(null)
  const [action, run, setAction] = useAction<Outcome>()
  const busy = action.status === 'busy'
  const current = targetOf(request, covers)
  const attempt = useDecisionAttempt()
  const outcome = action.status === 'ok' ? action.result : null
  const recorded = recordedFor(outcome, current)
  if (recorded) return <div className="fc-sb-cs" data-state="recorded">{successBanner(recorded)}</div>
  const shown = shownTarget(busy, sent, current, outcome)
  if (!shown) return null
  const ack = ackKey === shown.key
  const send = async () => {
    if (busy || !why.trim() || !ack) return
    const body = countersignBody(shown.req, why)
    const key = attempt.keyFor(body)
    setSent(shown)
    const res = await run(() => attemptCountersign(ctx, body, key, shown))
    if (res.ok && res.result.ok) {
      attempt.clear()
      invalidateKeys(queryClient, COUNTERSIGN_INVALIDATE)
    }
  }
  const cancel = () => { attempt.clear(); setOpen(false); setAckKey(null); setAction({ status: 'idle' }) }
  const setAck = (on: boolean) => setAckKey(on ? shown.key : null)
  const body = open
    ? confirmForm({ req: shown.req, changeRef, covers: shown.covers, why, ack, busy, failure: failureFor(outcome, shown), setWhy, setAck, send, cancel })
    : triggerBar(() => { onEngage?.(); setOpen(true) })
  return <div className="fc-sb-cs" data-state={open ? 'confirm' : 'idle'} onClick={stopClick}>{body}</div>
}

/** The settled record of a Countersigned check: rationale, owner surface, decision id, pinned head and landing (read-only). */
export function CountersignRecord({ row, merged }: { row: TrailDecision; merged: boolean }) {
  const v = countersignRecordView(row)
  return <div className="fc-sb-cs-record" data-role="countersign-record">
    <div key="h" className="fc-sb-cs-head">
      <span key="t" className="fc-sb-cs-title"><SbIcon key="i" name="shield" />{'Countersigned'}</span>
      <span key="a" className="fc-sb-cs-actor">{v.actor}</span>
    </div>
    {v.why ? <p key="w" className="fc-sb-cs-why">{v.why}</p> : null}
    <div key="m" className="fc-sb-cs-meta">
      {v.id ? <span key="d">{'Decision '}<code>{v.id}</code></span> : null}
      {v.head ? <span key="s" title={v.head}>{'Head '}<code>{sha7(v.head)}</code></span> : null}
      {merged ? <span key="r" className="fc-sb-cs-landed">{'Merged'}</span> : null}
    </div>
  </div>
}
