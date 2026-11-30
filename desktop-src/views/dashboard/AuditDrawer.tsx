import type { ReactNode } from 'react'
import { Banner } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { REPO_COLS } from '../../pure/constants'
import { formatHarnessAudit } from '../../pure/repos'
import type { ApiError, Repo } from '../../types/domain'

/** One on-demand harness audit run (POST /repos/{slug}/harness/audit) shown in the drawer. */
export interface HarnessAuditRun {
  status: string
  result?: unknown
  error?: ApiError | null
}

function auditBusyInner(repo: Repo) {
  return <div key="busy" className="fc-au-h" aria-busy="true">
    <span className="fc-spin" aria-hidden="true" />
    <span>
      {'Auditing '}
      <code>{'.factonio/'}</code>
      {' against '}
      <code>{repo.default_branch || 'HEAD'}</code>
      {' — read-only, no repo files touched…'}
    </span>
  </div>
}

function auditErrorTitle(status: number | null | undefined) {
  if (status === 409) return '409 · Local checkout missing.'
  return status ? `Audit failed (${status}).` : 'Audit failed.'
}

function auditErrorInner(error: Partial<ApiError>, label: string, btns: ReactNode[]) {
  return [
    <Banner key="e" tone="bad" title={auditErrorTitle(error.status)}>
      {error.status === 409 ? [<code key="c">{label}</code>, ' has no checkout on this machine, so the harness can’t be audited. Clone it or update the registered path, then re-audit.'] : `${error.status ? error.detail : 'The server could not be reached.'} Nothing was changed.`}
    </Banner>,
    <div key="h" className="fc-au-h">{[<span className="fc-spacer" />, ...btns]}</div>
  ]
}

function auditCard(key: string, title: string, items: string[], full?: boolean) {
  return <section key={key} data-section={key} className={full ? 'fc-au-full' : undefined}>
    <h4>{full ? title : `${title} · ${items.length}`}</h4>
    {items.length ? <ul>{items.map((x, i) => <li key={i}>{x}</li>)}</ul> : <p className="fc-au-none">{'None'}</p>}
  </section>
}

function auditResultInner(result: unknown, btns: ReactNode[]) {
  const v = formatHarnessAudit(result)
  return [
    <div key="h" className="fc-au-h">
      {[
        <span className="fc-chip" data-tone={v.tone} data-field="severity">
          <Icon name={v.severity === 'clean' ? 'check' : 'attention'} size={10} />
          {v.severity}
        </span>,
        <span className="fc-chip" data-field="mode">{'mode '}<code>{v.mode}</code></span>,
        <span className="fc-chip" data-tone={v.classification === 'clean' ? undefined : v.classTone} data-field="drift">
          {'drift '}
          <code>{v.classification}</code>
        </span>,
        <span className="fc-m-note">{'audited just now · logged '}<code>{'harness_audit'}</code>{' to trail'}</span>,
        <span className="fc-spacer" />,
        ...btns
      ]}
    </div>,
    v.severity === 'clean' && !v.recommendations.length
      ? <p key="ok" className="fc-m-note">
        <Icon name="check" size={11} />
        {v.head ? ['feature_map, hooks and invariants match the tree at ', <code key="h">{v.head}</code>, '.'] : 'feature_map, hooks and invariants match the tree.'}
      </p>
      : <div key="grid" className="fc-au-grid">
        {auditCard('drifted', 'Drifted files', v.driftedFiles)}
        {auditCard('stale', 'Stale invariants', v.staleInvariants)}
        {auditCard('gate', 'Gate loosening', v.gateLoosening)}
        {auditCard('manifest', 'Manifest errors', v.manifestErrors)}
        {auditCard('recs', 'Recommendations', v.recommendations, true)}
      </div>
  ]
}

function auditInner(repo: Repo, audit: HarnessAuditRun, label: string, btns: ReactNode[]): ReactNode {
  if (audit.status === 'busy') return auditBusyInner(repo)
  if (audit.status === 'error') return auditErrorInner(audit.error || {}, label, btns)
  return auditResultInner(audit.result, btns)
}

export function AuditDrawer({ repo, audit, onRun, onClose, id }: { repo: Repo; audit: HarnessAuditRun; onRun: () => unknown; onClose: () => void; id: string }) {
  const label = repo.repo || repo.slug
  const btns = [
    <button key="r" type="button" className="fc-btn fc-btn--s" data-action="re-audit" disabled={audit.status === 'busy'} onClick={onRun}>
      <Icon name="retry" size={11} />
      {'Re-audit'}
    </button>,
    <button key="c" type="button" className="fc-btn fc-btn--s" data-action="close-audit" onClick={onClose}>
      {'Close'}
    </button>
  ]
  const inner = auditInner(repo, audit, label, btns)
  const parts: ReactNode[] = []
  return <tr className="fc-au-row" data-slug={repo.slug}>
    <td colSpan={REPO_COLS}>
      <div className="fc-au" id={id} role="region" aria-label={`Harness audit result for ${label}`} data-status={audit.status}>
        {[
          ...parts.concat(inner),
          <p key="note" className="fc-au-note" data-field="audit-note">
            {'Read-only. The audit reads committed files through '}
            <code key="c">{'.git/index'}</code>
            {' and never changes the working tree.'}
          </p>
        ]}
      </div>
    </td>
  </tr>
}
