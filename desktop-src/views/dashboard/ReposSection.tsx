import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ButtonHTMLAttributes, ReactElement } from 'react'
import { REPOS_QUERY_KEY, invalidateKeys } from '../../api/queries'
import { EmptyState, useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { Icon, PanelGlyph } from '../../components/Icons'
import { domSafe } from '../../pure/barrier'
import { hasCiPreGate, resolveGateVerifyOnCi } from '../../pure/checks'
import { CI_PREGATE_TITLES, POLICY_TITLES } from '../../pure/constants'
import { plural } from '../../pure/formatters'
import { HARNESS_ICON, describeSaveError, resolvePublishPolicy, summarizeHarnessBadge } from '../../pure/repos'
import type { Repo, RepoDefaults, ReposPayload } from '../../types/domain'
import { AuditDrawer } from './AuditDrawer'
import { RepoEditor } from './RepoEditor'

/** One repository's on-demand harness audit (POST /repos/{slug}/harness/audit). */
type RepoAuditState =
  | { status: 'busy' }
  | { status: 'done'; result: unknown }
  | { status: 'error'; error: ReturnType<typeof describeSaveError> }

type MaybeText = string | null | undefined

function DesignTag({ value, effective, resolved }: { value: MaybeText; effective: MaybeText; resolved?: MaybeText }) {
  if (value) {
    return <span className="fc-tag fc-tag--set" title="Repository override">{String(value)}</span>
  }
  return <span className="fc-tag fc-tag--inherit" title={resolved ? `Inherited from global default; resolves to ${resolved}` : 'Inherited from global default'}>
    {String(effective ?? '—')}
    <span key="sr" className="fc-sr">{' (inherited)'}</span>
  </span>
}

function RigorTag({ value, effective }: { value: MaybeText; effective: string }) {
  if (!value) return <DesignTag value={null} effective={effective} />
  const high = value === 'high'
  return <span className="fc-tag fc-tag--set" data-rigor={String(value)} title={high ? 'Repository override · multi-vendor panel' : 'Repository override'}>
    {high ? <PanelGlyph key="g" /> : null}
    {String(value)}
  </span>
}

// Policies are non-clearable per-repo values, so they render as plain text with a
// dot (ask) / ring (auto) instead of the inherited/override `.fc-tag` badges; an
// unknown value fails closed to `—` with no dot.
function PolicyPill({ field, label, value }: { field: string; label: string; value: MaybeText }) {
  const v = value == null || value === '' ? null : String(value)
  return <span className="fc-pol" data-field={field} data-pol={v ?? undefined} title={(v && POLICY_TITLES[field]?.[v]) || `${field.replace('_', ' ')}: ${v ?? 'unknown'}`}>
    <span key="k" className="fc-pol-k">{label}</span>
    {' '}
    {v ?? '—'}
  </span>
}

// Clearable CI pre-gate: solid accent dot for an override (hollow ring for `never`), dashed ring when
// inherited; an unknown effective value fails closed to `—` with no dot.
function CiPreGatePill({ repo, defaults }: { repo: Repo; defaults: RepoDefaults }) {
  if (!hasCiPreGate(repo, defaults)) return null
  const c = resolveGateVerifyOnCi(repo, defaults)
  const v = c.effective
  const src = c.inherited ? ' (inherited)' : ' (repository override)'
  return <span className="fc-pol" data-field="gate_verify_on_ci" data-src={c.inherited ? 'inherit' : 'set'} data-pol={v ?? undefined} title={`CI pre-gate ${v ? CI_PREGATE_TITLES[v] : 'unknown'}${src}`}>
    <span key="k" className="fc-pol-k">{'CI'}</span>
    {' '}
    {v ?? '—'}
    {c.inherited ? <span key="sr" className="fc-sr">{' (inherited)'}</span> : null}
  </span>
}

function HarnessBadge({ harness, label, audit, auditId, onAudit }: { harness: Repo['harness']; label: string; audit: RepoAuditState | null; auditId: string; onAudit: () => void }) {
  const b = summarizeHarnessBadge(harness)
  const busy = audit?.status === 'busy'
  const common: ButtonHTMLAttributes<HTMLButtonElement> & { 'data-action': string; 'data-active': 'true' | undefined } = {
    type: 'button',
    'data-action': 'audit-repo',
    'data-active': audit ? 'true' : undefined,
    'aria-expanded': audit ? 'true' : 'false',
    'aria-controls': audit ? auditId : undefined,
    'aria-label': `Audit harness for ${label}`,
    disabled: busy,
    onClick: onAudit
  }
  // Older backends omit `harness`: keep an explicit Audit button.
  if (!b) {
    return <button {...common} className="fc-btn fc-btn--s" title="Audit .factonio/ against the checkout (read-only)">
      {busy ? <span key="s" className="fc-spin" aria-hidden="true" /> : <Icon key="i" name="search" size={11} />}
      {'Audit'}
    </button>
  }
  return <button {...common} className="fc-harness" data-state={b.state} title={`${b.title}\nClick to audit (read-only).`}>
    {busy ? <span key="s" className="fc-spin" aria-hidden="true" /> : <Icon key="i" name={HARNESS_ICON[b.state]} size={11} />}
    {b.key ? <span key="k" className="fc-harness-k" aria-hidden="true">{b.key}</span> : null}
    <span key="t" className="fc-harness-t" aria-hidden="true">{b.text}</span>
    <span key="sr" className="fc-sr">{b.sr}</span>
  </button>
}

function repoNameCell(r: Repo, label: string) {
  return <td key="repo">
    <span className="fc-trunc fc-repo-name" title={label}>{label}</span>
    <span className="fc-trunc fc-repo-path" title={r.path || ''}>{r.path || '—'}</span>
  </td>
}

function repoBranchCell(r: Repo) {
  return <td key="branch">
    <span className="fc-trunc fc-mono" title={r.default_branch || ''}>{r.default_branch || '—'}</span>
  </td>
}

function repoGatesCell(r: Repo, defaults: RepoDefaults) {
  const rounds = r.max_fix_rounds
  return <td key="gates" data-field="gates">
    <div className="fc-cell">
      <PolicyPill key="m" field="merge_policy" label="merge" value={r.merge_policy} />
      <PolicyPill key="p" field="publish_policy" label="publish" value={resolvePublishPolicy(r, defaults)} />
      <span key="r" className="fc-pol fc-pol--n" data-field="max_fix_rounds" title="Max retries">
        {rounds == null ? '— retries' : plural(rounds, 'retry', 'retries')}
      </span>
      <CiPreGatePill key="c" repo={r} defaults={defaults} />
    </div>
  </td>
}

function repoDesignCell(r: Repo, defaults: RepoDefaults) {
  const provider = r.effective_design_provider ?? defaults?.design_provider
  return <td key="design" data-field="design">
    {provider === 'off'
        ? <span className="fc-tag fc-tag--off" data-field="design_provider" title={r.design_provider ? 'Design phase skipped (repository override)' : 'Design phase skipped (inherited)'}>
          {'off'}
        </span>
        : <div className="fc-cell">
          <span key="p" data-field="design_provider">
            <DesignTag value={r.design_provider} effective={provider} resolved={r.resolved_design_provider} />
          </span>
          <span key="a" data-field="design_approval">
            <DesignTag value={r.design_approval} effective={r.effective_design_approval ?? defaults?.design_approval} />
          </span>
        </div>}
  </td>
}

function repoRigorCell(r: Repo, defaults: RepoDefaults) {
  return <td key="rigor" data-field="default_rigor">
    <RigorTag value={r.default_rigor} effective={r.effective_default_rigor ?? defaults?.default_rigor ?? 'standard'} />
  </td>
}

interface RepoRowProps {
  repo: Repo
  defaults: RepoDefaults
  editing: boolean
  busy: boolean
  editorId: string
  onEdit: () => void
  buttonRef: (el: HTMLButtonElement | null) => void
  audit: RepoAuditState | null
  auditId: string
  onAudit: () => void
}

function RepoRow({ repo: r, defaults, editing, busy, editorId, onEdit, buttonRef, audit, auditId, onAudit }: RepoRowProps) {
  const label = r.repo || r.slug
  return <tr data-slug={r.slug} data-editing={editing ? 'true' : undefined} data-audit={audit ? 'true' : undefined}>
    {repoNameCell(r, label)}
    {repoBranchCell(r)}
    {repoGatesCell(r, defaults)}
    {repoDesignCell(r, defaults)}
    {repoRigorCell(r, defaults)}
    <td key="act" className="fc-act">
      <div className="fc-act-btns">
        <HarnessBadge key="h" harness={r.harness} label={label} audit={audit} auditId={auditId} onAudit={onAudit} />
        <button key="e" type="button" className="fc-btn fc-btn--s" ref={buttonRef} data-action="edit-repo" data-active={editing ? 'true' : undefined} aria-expanded={editing ? 'true' : 'false'} aria-controls={editing ? editorId : undefined} aria-label={`Edit ${label}`} disabled={busy} onClick={onEdit}>
          {editing ? 'Close' : 'Edit'}
        </button>
      </div>
    </td>
  </tr>
}

const repoMono = (v: string) => <b className="fc-mono">{v}</b>

function repoDefaultsLine(defaults: RepoDefaults) {
  const roundsDefault = defaults.max_fix_rounds
  return <p className="fc-sec-sub" data-field="defaults">
    {'Global defaults: merge '}
    {repoMono(defaults.merge_policy || 'auto')}
    {' · publish '}
    {repoMono(resolvePublishPolicy({}, defaults) || 'unknown')}
    {' · '}
    {roundsDefault == null ? 'default retries' : plural(roundsDefault, 'retry', 'retries')}
    {' · design '}
    {repoMono(`${defaults.design_provider || 'hermes'} (${defaults.design_approval || 'ask'})`)}
    {' · rigor '}
    {repoMono(defaults.default_rigor || 'standard')}
    {hasCiPreGate({}, defaults) ? [' · CI pre-gate ', <b key="ci" className="fc-mono">{resolveGateVerifyOnCi({}, defaults).effective || 'unknown'}</b>] : null}
  </p>
}

const repoCol = (c: string) => <col key={c} className={c} />

const auditIdFor = (slug: string) => `fc-repo-au-${domSafe(slug)}`

const editorIdFor = (slug: string) => `fc-repo-ed-${domSafe(slug)}`

export function ReposSection({ ctx, reposQ }: { ctx: PluginContext; reposQ: UseQueryResult<ReposPayload> }) {
  const repos: Repo[] = Array.isArray(reposQ?.data?.repos) ? reposQ.data.repos : []
  const defaults: RepoDefaults = reposQ?.data?.defaults || {}
  const [editing, setEditing] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [audits, setAudits] = useState<Record<string, RepoAuditState>>({})
  const editButtons = useRef<Record<string, HTMLButtonElement | null>>({})
  const focusAfterClose = useRef<string | null>(null)
  const auditSeq = useRef<Record<string, number>>({})
  const queryClient = useQueryClient()

  // Cancel / save returns focus to the row's Edit button once it is re-enabled.
  useEffect(() => {
    const slug = focusAfterClose.current
    if (!slug) return
    focusAfterClose.current = null
    editButtons.current[slug]?.focus?.()
  })

  if (repos.length === 0) {
    return <div className="fc-sec">
      <h2>{'Registered repositories'}</h2>
      <EmptyState title="No repositories registered" description="Run `hermes factonio add owner/repo` or ask in chat to register a GitHub repo." />
    </div>
  }

  const close = (slug: string) => {
    focusAfterClose.current = slug
    setSaving(false)
    setEditing(null)
  }
  // On-demand read-only harness audit (POST /repos/{slug}/harness/audit); one drawer per repo.
  const runAudit = async (r: Repo) => {
    const n = (auditSeq.current[r.slug] || 0) + 1
    auditSeq.current[r.slug] = n
    setAudits(cur => ({ ...cur, [r.slug]: { status: 'busy' } }))
    let next: RepoAuditState
    try {
      const result = await ctx.rest<unknown>('/repos/' + encodeURIComponent(r.slug) + '/harness/audit', { method: 'POST', body: {} })
      next = { status: 'done', result }
      invalidateKeys(queryClient, [REPOS_QUERY_KEY, ['factonio', 'trail']])
    } catch (err) {
      next = { status: 'error', error: describeSaveError(err) }
    }
    if (auditSeq.current[r.slug] === n) setAudits(cur => (cur[r.slug] ? { ...cur, [r.slug]: next } : cur))
  }
  const closeAudit = (slug: string) => {
    auditSeq.current[slug] = (auditSeq.current[slug] || 0) + 1
    setAudits(cur => {
      const next: Record<string, RepoAuditState> = { ...cur }
      delete next[slug]
      return next
    })
  }
  const editingSlug = repos.some(r => r.slug === editing) ? editing : null

  // Per repository: its row, then its open editor, then its audit drawer.
  const rowsFor = (r: Repo) => {
    const open = editingSlug === r.slug
    const audit = audits[r.slug] || null
    const out: ReactElement[] = [<RepoRow key={`row:${r.slug}`} repo={r} defaults={defaults} editing={open} busy={saving} audit={audit} auditId={auditIdFor(r.slug)} onAudit={() => (audit && audit.status !== 'busy' ? closeAudit(r.slug) : audit ? null : runAudit(r))} editorId={editorIdFor(r.slug)} buttonRef={(el: HTMLButtonElement | null) => { editButtons.current[r.slug] = el }} onEdit={() => {
        if (saving) return
        if (open) close(r.slug)
        else setEditing(r.slug)
      }} />]
    if (open) {
      out.push(<RepoEditor key={`ed:${r.slug}`} ctx={ctx} repo={r} defaults={defaults} reposQ={reposQ} editorId={editorIdFor(r.slug)} saving={saving} setSaving={setSaving} onClose={() => close(r.slug)} onSaved={() => close(r.slug)} />)
    }
    if (audit) {
      out.push(<AuditDrawer key={`au:${r.slug}`} repo={r} audit={audit} id={auditIdFor(r.slug)} onRun={() => runAudit(r)} onClose={() => closeAudit(r.slug)} />)
    }
    return out
  }
  const rows = repos.flatMap(rowsFor)

  return <div className="fc-sec fc-repos-sec">
    <div className="fc-sec-head">
      <div>
        <h2>{'Registered repositories'}</h2>
        {repoDefaultsLine(defaults)}
      </div>
      <span className="fc-legend">
        <span key="s" className="fc-tag fc-tag--set">{'override'}</span>
        <span key="i" className="fc-tag fc-tag--inherit">{'inherited'}</span>
      </span>
    </div>
    <div className="fc-repos-wrap">
      <table className="fc-table fc-repos">
        <colgroup>
          {['fc-col-repo', 'fc-col-branch', 'fc-col-gates', 'fc-col-design', 'fc-col-rigor', 'fc-col-act'].map(repoCol)}
        </colgroup>
        <thead>
          <tr>
            <th key="r" scope="col">{'Repository'}</th>
            <th key="b" scope="col">{'Branch'}</th>
            <th key="g" scope="col" title="Merge policy · publish policy · max retries · CI pre-gate">
              {'PR gates'}
              <span key="s" className="fc-th-sub">{'merge · publish · retries · CI'}</span>
            </th>
            <th key="d" scope="col" title="Design provider · design approval">{'Design'}</th>
            <th key="g2" scope="col">{'Rigor'}</th>
            <th key="a" scope="col" className="fc-act">{'Harness & actions'}</th>
          </tr>
        </thead>
        <tbody>{rows}</tbody>
      </table>
    </div>
  </div>
}
