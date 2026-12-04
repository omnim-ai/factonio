import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, MouseEvent, ReactNode, RefObject, SyntheticEvent } from 'react'
import { copyText, openExternalUrl } from '../../api/host'
import type { ActionError } from '../../api/queries'
import { invalidateKeys, useAction } from '../../api/queries'
import { host, useQueryClient, useRef, useState } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { ConfirmModal } from '../../components/ConfirmModal'
import { Icon } from '../../components/Icons'
import { safeHttpsUrl } from '../../pure/barrier'
import { shortSha } from '../../pure/formatters'
import { splitVerificationBadges } from '../../pure/labels'
import { PUBLISH_ERROR_TITLES, errorDetailObject, publishDefaults, publishedChangeId, publishDrift, publishErrorText, publishRequestBody } from '../../pure/publish'
import type { PublishChangeResponse } from '../../types/domain'

type PublishCard = NonNullable<Parameters<typeof publishDefaults>[0]> & NonNullable<Parameters<typeof publishRequestBody>[2]>
type PublishTarget = NonNullable<Parameters<typeof publishDefaults>[1]> & NonNullable<Parameters<typeof publishRequestBody>[0]>
type PublishVerification = NonNullable<Parameters<typeof publishDefaults>[2]>
type PublishForm = ReturnType<typeof publishDefaults>
type PublishDrift = ReturnType<typeof publishDrift>
// The title input (form) and the Done button (published view) share one initial-focus ref.
type TitleFocusEl = HTMLInputElement & HTMLButtonElement

interface PublishFormView {
  ctx: PluginContext
  target: PublishTarget
  form: PublishForm
  sha: string
  busy: boolean
  err: ActionError | null
  titleErr: boolean
  titleRef: RefObject<TitleFocusEl | null>
  goRef: RefObject<HTMLButtonElement | null>
  set: <K extends keyof PublishForm>(k: K, v: PublishForm[K]) => void
  submit: (e?: SyntheticEvent) => unknown
}

function copyShaButton(ctx: PluginContext, target: PublishTarget, copied: boolean, setCopied: (v: boolean) => void) {
  return <button key="copy" type="button" className="fc-sha-copy" data-action="copy-sha" data-tone={copied ? 'ok' : undefined} aria-label={`Copy verified head SHA ${target.head_sha}`} title="Copy the full verified head SHA" onClick={async () => {
      if (await copyText(ctx, target.head_sha, 'head SHA')) {
        setCopied(true)
        setTimeout(() => setCopied(false), 1200)
      }
    }}>
    <Icon key="i" name={copied ? 'check' : 'copy'} size={10} />
    {copied ? 'Copied' : 'Copy'}
  </button>
}

// Passing checks as separate pills (Code Check, Behavior Check[, Verification Panel]).
function verificationPills(verification: PublishVerification) {
  return splitVerificationBadges(verification).map(b => <span key={b.key} className="fc-chip" data-tone="ok" data-check={b.key} title={verification.label}>
    <Icon name="check" size={10} />
    {b.text}
  </span>)
}

function publishFacts(target: PublishTarget, verification: PublishVerification, sha: string, copyButton: ReactNode): [string, ReactNode][] {
  return [
    ['Repository', <code>{target.repo}</code>],
    ['Branch', [<code key="b">{target.branch}</code>, ' → ', <code key="base">{target.base_branch || 'default branch'}</code>]],
    ['Verified head', <span className="fc-sha" data-field="head" title={target.head_sha}><code>{sha}</code>{copyButton}</span>],
    ['Local verification', verificationPills(verification)]
  ]
}

// The opened Change: its forge-provided url (never synthesized) and barrier-safe id.
const changeIdText = (done: PublishChangeResponse) => publishedChangeId(done.change_id) ?? '?'

function publishedModal(v: PublishFormView, done: PublishChangeResponse, onClose: () => void) {
  const { ctx, target, form, sha, titleRef } = v
  const url = safeHttpsUrl(done.url)
  return <ConfirmModal id="fc-publish" title="Change published" sub="Readback confirmed on the forge." onClose={onClose} initialFocusRef={titleRef} lastRef={titleRef} foot={(close: () => void) => [<span key="s" className="fc-spacer" />, <button key="d" type="button" className="fc-btn fc-btn--primary" ref={titleRef} data-action="close-modal" onClick={close}>
      {'Done'}
    </button>]}>
    <Banner key="ok" tone="ok" icon="check" title={`${target.repo} #${changeIdText(done)} is open${form.draft ? ' as a draft' : ''}.`}>
      {form.title}
    </Banner>
    <dl key="facts" className="fc-m-facts">
      <dt>{'Change'}</dt>
      <dd>
        {url
              ? <a className="fc-chip" data-tone="ok" href={url} target="_blank" rel="noopener noreferrer" data-action="open-change" onClick={(e: MouseEvent<HTMLAnchorElement>) => { e?.preventDefault?.(); openExternalUrl(ctx, url) }}>
                {url.replace(/^https:\/\//, '')}
                <Icon key="e" name="ext" size={10} />
              </a>
              : `#${changeIdText(done)}`}
      </dd>
      <dt>{'Head'}</dt>
      <dd><code>{sha}</code>{' (unchanged)'}</dd>
      <dt>{'Decision Trail'}</dt>
      <dd><code>{'publish_change'}</code>{' · actor human'}</dd>
    </dl>
  </ConfirmModal>
}

function publishFormFoot(v: PublishFormView, close: () => void) {
  const { busy, err } = v
  return [
    <span key="n" className="fc-m-note" aria-live="polite">
      {busy ? 'Publishing… pushing branch and reading the change back' : ''}
    </span>,
    <span key="s" className="fc-spacer" />,
    <button key="c" type="button" className="fc-btn" data-action="cancel-modal" disabled={busy} onClick={close}>
      {'Cancel'}
    </button>,
    <button key="go" type="button" className="fc-btn fc-btn--primary" ref={v.goRef} data-action="publish-go" disabled={busy} onClick={v.submit}>
      {busy ? <span key="sp" className="fc-spin" aria-hidden="true" /> : <Icon key="i" name="up" size={12} />}
      {err ? 'Retry publish' : busy ? 'Publishing…' : v.form.draft ? 'Publish draft change' : 'Publish change'}
    </button>
  ]
}

// React renders a non-null `title` via String() and omits null/undefined; keep that for wire values.
const attrText = (v: unknown) => (v == null ? undefined : String(v))

function publishDriftDetail(drift: NonNullable<PublishDrift>, err: ActionError, sha: string) {
  return [
    drift.observed
      ? <span key="h" data-field="drift">
        {'The branch is now at '}
        <code key="o" data-field="observed-head" title={attrText(drift.observed)}>
          {shortSha(drift.observed)}
        </code>
        {', not the verified '}
        <code key="v" data-field="verified-head" title={attrText(drift.expected)}>
          {shortSha(drift.expected)}
        </code>
        {'. Re-verify before publishing.'}
      </span>
      : publishErrorText(err, sha),
    ' Your title and body are kept.',
    drift.message ? <span key="d" className="fc-banner-detail" data-field="server-detail">{drift.message}</span> : null
  ]
}

function publishErrorBanner(err: ActionError, drift: PublishDrift, sha: string) {
  return <Banner key="err" tone="bad" title={err.status ? `${err.status} · ${drift?.observed ? 'Head drifted' : PUBLISH_ERROR_TITLES[err.status] || 'Publish failed'}` : 'Publish failed'}>
    {drift
        ? publishDriftDetail(drift, err, sha)
        : `${publishErrorText(err, sha)} Your title and body are kept.`}
  </Banner>
}

function publishTitleField(v: PublishFormView) {
  return <div key="title" className="fc-field" data-field="title">
    <label htmlFor="fc-pp-title">{'Title'}</label>
    <input id="fc-pp-title" ref={v.titleRef} className="fc-input" type="text" value={v.form.title} disabled={v.busy} aria-invalid={v.titleErr ? 'true' : undefined} aria-describedby={v.titleErr ? 'fc-pp-title-e' : undefined} onChange={(ev: ChangeEvent<HTMLInputElement>) => v.set('title', ev?.target?.value ?? '')} />
    {v.titleErr ? <span className="fc-field-err" id="fc-pp-title-e">{'A title is required.'}</span> : null}
  </div>
}

function publishBodyField(v: PublishFormView) {
  return <div key="body" className="fc-field" data-field="body">
    <label htmlFor="fc-pp-body">{'Description'}<span key="o" className="fc-field-hint">{' (optional)'}</span></label>
    <textarea id="fc-pp-body" className="fc-input" rows={6} value={v.form.body} disabled={v.busy} onChange={(ev: ChangeEvent<HTMLTextAreaElement>) => v.set('body', ev?.target?.value ?? '')} />
  </div>
}

function publishDraftField(v: PublishFormView) {
  return <label key="draft" className="fc-chk">
    <input type="checkbox" data-field="draft" checked={!!v.form.draft} disabled={v.busy} onChange={(ev: ChangeEvent<HTMLInputElement>) => v.set('draft', !!ev?.target?.checked)} />
    {'Open as draft'}
  </label>
}

export function PublishModal({ ctx, card, target, verification, onClose }: { ctx: PluginContext; card: PublishCard; target: PublishTarget; verification: PublishVerification; onClose: () => void }) {
  const queryClient = useQueryClient()
  const [form, setForm] = useState(() => publishDefaults(card, target, verification))
  const [tried, setTried] = useState(false)
  const [state, run] = useAction<PublishChangeResponse | null>()
  const [errInfo, setErrInfo] = useState<ReturnType<typeof errorDetailObject>>(null)
  const [copied, setCopied] = useState(false)
  const titleRef = useRef<TitleFocusEl>(null)
  const goRef = useRef<HTMLButtonElement>(null)
  const busy = state.status === 'busy'
  const done = state.status === 'ok' ? state.result : null
  const err = state.status === 'error' ? state.error : null
  const titleErr = tried && !String(form.title).trim()
  const set = <K extends keyof PublishForm>(k: K, v: PublishForm[K]) => setForm(prev => ({ ...prev, [k]: v }))
  const submit = async (e?: SyntheticEvent) => {
    e?.preventDefault?.()
    if (busy) return
    setTried(true)
    if (!String(form.title).trim()) return
    setErrInfo(null)
    const res = await run(async () => {
      try {
        return await ctx.rest<PublishChangeResponse | null>('/publish-change', { method: 'POST', body: publishRequestBody(target, form, card) })
      } catch (error) {
        setErrInfo(errorDetailObject(error))
        throw error
      }
    })
    if (res.ok) {
      const n = publishedChangeId(res.result?.change_id)
      host.notify?.({ kind: 'info', message: n ? `Published change #${n}` : 'Published the change' })
      invalidateKeys(queryClient, [['factonio', 'cards'], ['factonio', 'trail']])
    }
  }
  const sha = shortSha(target.head_sha)
  const drift = err?.status === 409 ? publishDrift(errInfo, target.head_sha) : null
  const facts = publishFacts(target, verification, sha, copyShaButton(ctx, target, copied, setCopied))
  const v: PublishFormView = { ctx, target, form, sha, busy, err, titleErr, titleRef, goRef, set, submit }
  if (done) return publishedModal(v, done, onClose)
  return <ConfirmModal id="fc-publish" title="Publish change" sub={['Pushes the verified branch to ', <code key="o">{'origin'}</code>, ' and opens a pull / merge request on its forge.']} busy={busy} onClose={onClose} initialFocusRef={titleRef} lastRef={goRef} foot={(close: () => void) => publishFormFoot(v, close)}>
    <form className="fc-m-form" noValidate={true} onSubmit={submit}>
      {err ? publishErrorBanner(err, drift, sha) : null}
      <dl key="facts" className="fc-m-facts">
        {facts.flatMap(([k, val]) => [<dt key={`${k}-t`}>{k}</dt>, <dd key={`${k}-d`}>{val}</dd>])}
      </dl>
      {publishTitleField(v)}
      {publishBodyField(v)}
      {publishDraftField(v)}
      <p key="note" className="fc-m-shield">
        <Icon name="shield" size={12} />
        <span>
          {'Nothing is pushed unless '}
          <code key="s">{sha}</code>
          {' is still the verified head.'}
        </span>
      </p>
    </form>
  </ConfirmModal>
}
