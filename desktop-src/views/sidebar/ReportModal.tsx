import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { retryQuery } from '../../api/queries'
import { copyText } from '../../api/host'
import { useQuery, useQueryClient, useRef, useState } from '../../api/runtime'
import { Banner } from '../../components/Banner'
import { ConfirmModal } from '../../components/ConfirmModal'
import { Icon } from '../../components/Icons'
import { renderMarkdown } from '../../components/MarkdownView'
import { fmtKiB } from '../../pure/formatters'
import { reportView } from '../../pure/markdown'
import { describeSaveError } from '../../pure/repos'
import type { ReportPayload, ReportView } from '../../types/domain'

type ReportViewModel = Extract<ReportView, { exists: true }>

function reportErrorBody(error: unknown, onRetry: () => unknown) {
  const e = describeSaveError(error)
  return <Banner tone="bad" title={e.status ? `Couldn’t load the report (${e.status}).` : 'Couldn’t load the report.'} action={<button key="r" type="button" className="fc-btn fc-btn--s" data-action="retry-report" onClick={onRetry}>
      <Icon name="retry" size={11} />
      {'Retry'}
    </button>}>
    {e.status === 403 ? 'The file is not a regular file, so it was not read.' : e.status ? e.detail : 'The report endpoint could not be reached.'}
  </Banner>
}

function reportLoadingBody() {
  return <div className="fc-m-skel" aria-busy="true">
    <span style={{ width: '60%' }} />
    <span />
    <span style={{ width: '90%' }} />
    <span style={{ width: '70%' }} />
  </div>
}

function reportMissingBody() {
  return <div className="fc-trail-state" data-state="missing">
    <h3>{'Report not written yet'}</h3>
    <p>
      {'The investigation hasn’t produced '}
      <code>{'investigation.md'}</code>
      {' yet. It appears here once the investigate card finishes.'}
    </p>
  </div>
}

function reportPopulatedBody(view: ReportViewModel, ctx: PluginContext) {
  return [
    <div key="meta" className="fc-m-meta">
      <span className="fc-chip" data-field="filename"><Icon name="doc" size={11} />{'investigation.md'}</span>
      <span className="fc-m-note">
        {[view.updated ? `updated ${view.updated}` : null, view.truncated ? `${fmtKiB(view.shownBytes)} of ${fmtKiB(view.sizeBytes)}` : fmtKiB(view.sizeBytes)].filter(Boolean).join(' · ')}
      </span>
    </div>,
    view.truncated ? <Banner key="trunc" tone="warn" role="note" title="Truncated at the 256 KiB cap.">
      {'The end of the report isn’t shown.'}
    </Banner> : null,
    view.redacted ? <Banner key="red" tone="info" icon="shield" role="note" title="Redacted.">
      {'Lines the information barrier restricts were withheld before display.'}
    </Banner> : null,
    <article key="md" className="fc-md" aria-label="Investigation report">
      {renderMarkdown(view.content, ctx)}
    </article>
  ]
}

// error (no data) -> loading -> missing -> truncated | populated.
function reportContent(failed: boolean, error: unknown, view: ReportView | null, ctx: PluginContext, onRetry: () => unknown): { state: string; body: ReactNode } {
  if (failed) return { state: 'error', body: reportErrorBody(error, onRetry) }
  if (!view) return { state: 'loading', body: reportLoadingBody() }
  if (!view.exists) return { state: 'missing', body: reportMissingBody() }
  return { state: view.truncated ? 'truncated' : 'populated', body: reportPopulatedBody(view, ctx) }
}

// Copies the shown (barrier-scrubbed) Markdown source; disabled until a report is loaded.
function ReportCopyButton({ ctx, text }: { ctx: PluginContext; text: string | null }) {
  const [copied, setCopied] = useState(false)
  return <button type="button" className="fc-btn" data-action="copy-report" data-tone={copied ? 'ok' : undefined} disabled={text == null} title="Copy the report as Markdown" onClick={async () => {
      if (text != null && await copyText(ctx, text, 'report')) {
        setCopied(true)
        setTimeout(() => setCopied(false), 1200)
      }
    }}>
    <Icon name={copied ? 'check' : 'copy'} size={11} />
    {copied ? 'Copied' : 'Copy'}
  </button>
}

export function ReportModal({ ctx, workstream, label, onClose }: { ctx: PluginContext; workstream: string; label: string; onClose: () => void }) {
  const queryClient = useQueryClient()
  const closeRef = useRef<HTMLButtonElement>(null)
  const key = ['factonio', 'report', workstream]
  const q = useQuery({
    queryKey: key,
    queryFn: () => ctx.rest<ReportPayload>(`/workstreams/${encodeURIComponent(workstream)}/report`),
    staleTime: 60000,
    retry: false
  })
  const view = q?.data != null ? reportView(q.data) : null
  const { state, body } = reportContent(!!(q?.isError && q?.data == null), q?.error, view, ctx, () => retryQuery(q, queryClient, key))
  const markdown = view?.exists ? view.content : null
  return <ConfirmModal id="fc-report" title="Investigation report" sub={[<code key="c">{label}</code>, ' · investigation']} size="wide" onClose={onClose} initialFocusRef={closeRef} lastRef={closeRef} foot={(close: () => void) => [
      <span key="n" className="fc-m-note">
        <Icon name="shield" size={12} />
        {'Read-only snapshot of investigation.md.'}
      </span>,
      <span key="s" className="fc-spacer" />,
      <ReportCopyButton key="cp" ctx={ctx} text={markdown} />,
      <button key="c" type="button" className="fc-btn" ref={closeRef} data-action="close-report" onClick={close}>
        {'Close'}
      </button>
    ]}>
    <div className="fc-m-report" data-state={state}>{body}</div>
  </ConfirmModal>
}
