import type { PluginContext } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { copyText } from '../../api/host'
import { Banner } from '../../components/Banner'
import { Icon } from '../../components/Icons'
import { type AuditSection, auditSections, humanizeAuditCode, parseInlineCodeSpans } from '../../pure/audit'
import { formatHarnessAudit } from '../../pure/repos'
import type { ApiError, Repo } from '../../types/domain'
import { RepoPanel, RepoPanelHead } from './RepoPanel'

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
      {' — read-only, no repository files touched…'}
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

// Inline `` `cmd` `` spans render as <code> with a one-click Copy; prose stays plain text.
function AuditItemText({ ctx, text }: { ctx: PluginContext; text: string }) {
  return parseInlineCodeSpans(text).map((span, i) => (span.code
    ? <span key={i} className="fc-au-cmd">
      <code>{span.text}</code>
      <button type="button" className="fc-btn fc-btn--s" data-action="copy-command" aria-label={`Copy ${span.text}`} onClick={() => copyText(ctx, span.text, 'command')}>
        <Icon name="copy" size={11} />
        {'Copy'}
      </button>
    </span>
    : span.text))
}

function auditCard(ctx: PluginContext, section: AuditSection) {
  return <section key={section.key} data-section={section.key} className={section.key === 'recs' ? 'fc-au-full' : undefined}>
    <h4>{`${section.title} · ${section.items.length}`}</h4>
    <ul>{section.items.map((x, i) => <li key={i}><AuditItemText ctx={ctx} text={x} /></li>)}</ul>
  </section>
}

function auditPassStrip(passed: string[]) {
  if (!passed.length) return null
  return <p key="pass" className="fc-au-pass" data-field="audit-pass">
    {passed.map((p, i) => <span key={p} className="fc-au-pass-i">
      {i ? ' · ' : null}
      <Icon name="check" size={10} />
      {p}
    </span>)}
  </p>
}

function auditFindings(ctx: PluginContext, v: ReturnType<typeof formatHarnessAudit>) {
  if (v.severity === 'clean' && !v.recommendations.length) {
    return <p key="ok" className="fc-m-note">
      <Icon name="check" size={11} />
      {v.head ? ['Feature map, hooks and invariants match the tree at ', <code key="h">{v.head}</code>, '.'] : 'Feature map, hooks and invariants match the tree.'}
    </p>
  }
  const { passed, sections } = auditSections(v)
  return [
    auditPassStrip(passed),
    sections.length ? <div key="grid" className="fc-au-grid">{sections.map(s => auditCard(ctx, s))}</div> : null
  ]
}

function auditResultInner(ctx: PluginContext, result: unknown, btns: ReactNode[]) {
  const v = formatHarnessAudit(result)
  return [
    <div key="h" className="fc-au-h">
      {[
        <span className="fc-chip" data-tone={v.tone} data-field="severity">
          <Icon name={v.severity === 'clean' ? 'check' : 'attention'} size={10} />
          {humanizeAuditCode(v.severity)}
        </span>,
        <span className="fc-chip" data-field="mode">{`Mode ${humanizeAuditCode(v.mode)}`}</span>,
        <span className="fc-chip" data-tone={v.classification === 'clean' ? undefined : v.classTone} data-field="drift">
          {`Drift ${humanizeAuditCode(v.classification)}`}
        </span>,
        <span className="fc-m-note">{'Audited just now · logged to the Decision Trail'}</span>,
        <span className="fc-spacer" />,
        ...btns
      ]}
    </div>,
    auditFindings(ctx, v)
  ]
}

function auditInner(ctx: PluginContext, repo: Repo, audit: HarnessAuditRun, label: string, btns: ReactNode[]): ReactNode {
  if (audit.status === 'busy') return auditBusyInner(repo)
  if (audit.status === 'error') return auditErrorInner(audit.error || {}, label, btns)
  return auditResultInner(ctx, audit.result, btns)
}

export function AuditDrawer({ ctx, repo, audit, onRun, onClose, id }: { ctx: PluginContext; repo: Repo; audit: HarnessAuditRun; onRun: () => unknown; onClose: () => void; id: string }) {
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
  return <RepoPanel slug={repo.slug} panel="audit">
    <div className="fc-au" id={id} role="region" aria-label={`Harness audit result for ${label}`} data-status={audit.status}>
      {[
        <RepoPanelHead key="repo-h" kind="Harness audit" label={label} />,
        auditInner(ctx, repo, audit, label, btns),
        <p key="note" className="fc-au-note" data-field="audit-note">
          {'Read-only. Compares '}
          <code key="c">{'.factonio/'}</code>
          {' against the committed repository state without modifying any files.'}
        </p>
      ]}
    </div>
  </RepoPanel>
}
