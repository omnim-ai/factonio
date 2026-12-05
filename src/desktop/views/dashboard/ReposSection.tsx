import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ButtonHTMLAttributes, ReactElement, ReactNode } from 'react'
import { REPOS_QUERY_KEY, invalidateKeys } from '../../api/queries'
import { EmptyState, useEffect, useQueryClient, useRef, useState } from '../../api/runtime'
import { Icon, PanelGlyph } from '../../components/Icons'
import { domSafe } from '../../pure/barrier'
import { hasCiPreGate, resolveGateVerifyOnCi } from '../../pure/checks'
import { CI_PREGATE_TITLES, POLICY_TITLES } from '../../pure/constants'
import { forgeId, repoForgeText } from '../../pure/forge'
import { plural } from '../../pure/formatters'
import { HARNESS_ICON, describeSaveError, hasMergeMethod, resolveMergeMethod, resolvePublishPolicy, summarizeHarnessBadge } from '../../pure/repos'
import { type InheritSource, designOffSource, hasMoreRight, rebuildCommandView, retriesView } from '../../pure/repoCells'
import type { Repo, RepoDefaults, ReposPayload } from '../../types/domain'
import { AuditDrawer } from './AuditDrawer'
import { RepoEditor } from './RepoEditor'

/** One repository's on-demand harness audit (POST /repos/{slug}/harness/audit). */
type RepoAuditState =
  | { status: 'busy' }
  | { status: 'done'; result: unknown }
  | { status: 'error'; error: ReturnType<typeof describeSaveError> }

type MaybeText = string | null | undefined

// Inherited defaults read as quiet borderless text; explicit repository overrides as solid pills.
function InheritedText({ text, title }: { text: string; title: string }) {
  return <span className="fc-inh" title={title}>
    {text}
    <span key="sr" className="fc-sr">{' (inherited)'}</span>
  </span>
}

function DesignTag({ value, effective, resolved }: { value: MaybeText; effective: MaybeText; resolved?: MaybeText }) {
  if (value) {
    return <span className="fc-tag fc-tag--set" title="Repository override">{String(value)}</span>
  }
  return <InheritedText text={String(effective ?? '—')} title={resolved ? `Inherited from global default; resolves to ${resolved}` : 'Inherited from global default'} />
}

function RigorTag({ value, effective }: { value: MaybeText; effective: string }) {
  if (!value) return <DesignTag value={null} effective={effective} />
  const high = value === 'high'
  return <span className="fc-tag fc-tag--set" data-rigor={String(value)} title={high ? 'Repository override · multi-vendor panel' : 'Repository override'}>
    {high ? <PanelGlyph key="g" /> : null}
    {String(value)}
  </span>
}

// Merge and publish policies are non-clearable per-repository values: plain text with a dot (ask) /
// ring (auto); an unknown value fails closed to `—` with no dot.
function PolicyValue({ field, value }: { field: string; value: MaybeText }) {
  const v = value == null || value === '' ? null : String(value)
  return <span className="fc-pol" data-field={field} data-pol={v ?? undefined} title={(v && POLICY_TITLES[field]?.[v]) || `${field.replace('_', ' ')}: ${v ?? 'unknown'}`}>
    {v ?? '—'}
  </span>
}

function RetriesValue({ repo, defaults }: { repo: Repo; defaults: RepoDefaults }) {
  const v = retriesView(repo, defaults)
  const set = v.source === 'set'
  return <span className={set ? 'fc-tag fc-tag--set' : 'fc-inh'} data-field="max_retries" data-src={v.source} title={set ? 'Max retries · repository override' : 'Max retries · inherited from global default'}>
    {v.text}
    {set ? null : <span key="sr" className="fc-sr">{' (inherited)'}</span>}
  </span>
}

// Clearable CI pre-gate: solid accent dot for an override (hollow ring for `never`), dashed ring when
// inherited; an unknown effective value fails closed to `—` with no dot.
function CiPreGateValue({ repo, defaults }: { repo: Repo; defaults: RepoDefaults }) {
  const c = resolveGateVerifyOnCi(repo, defaults)
  const v = c.effective
  const src = c.inherited ? ' (inherited)' : ' (repository override)'
  return <span className="fc-pol" data-field="gate_verify_on_ci" data-src={c.inherited ? 'inherit' : 'set'} data-pol={v ?? undefined} title={`CI pre-gate ${v ? CI_PREGATE_TITLES[v] : 'unknown'}${src}`}>
    {v ?? '—'}
    {c.inherited ? <span key="sr" className="fc-sr">{' (inherited)'}</span> : null}
  </span>
}

// Clearable merge method: solid pill for a repository override, quiet text when inherited; an
// unknown effective method fails closed to `—`.
function MergeMethodValue({ repo, defaults }: { repo: Repo; defaults: RepoDefaults }) {
  const m = resolveMergeMethod(repo, defaults)
  if (!m.inherited) return <span className="fc-tag fc-tag--set" data-field="merge_method" data-src="set" title="Merge method · repository override">{m.effective}</span>
  return <span className="fc-inh" data-field="merge_method" data-src="inherit" title={m.effective ? 'Merge method · inherited from global default' : 'Merge method · global default is invalid'}>
    {m.effective ?? '—'}
    <span key="sr" className="fc-sr">{' (inherited)'}</span>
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
    <span key="c" className="fc-harness-chev" aria-hidden="true">{'▾'}</span>
    <span key="sr" className="fc-sr">{b.sr}</span>
  </button>
}

function repoNameCell(r: Repo, label: string) {
  const forge = repoForgeText(r)
  return <td key="repo">
    <span className="fc-trunc fc-repo-name" title={label}>{label}</span>
    <span className="fc-trunc fc-repo-forge" data-field="forge" data-forge={forgeId(r.forge) ?? 'unknown'} title={forge}>{forge}</span>
    <span className="fc-trunc fc-repo-path" title={r.path || ''}>{r.path || '—'}</span>
  </td>
}

function repoBranchCell(r: Repo) {
  return <td key="branch">
    <span className="fc-trunc fc-mono" title={r.default_branch || ''}>{r.default_branch || '—'}</span>
  </td>
}

const gateRow = (key: string, label: string, value: ReactElement) => [
  <span key={`${key}-k`} className="fc-gate-k">{label}</span>,
  <span key={`${key}-v`} className="fc-gate-v">{value}</span>
]

// Merge Gate stack: label / value rows on one grid, so merge, method, publish, retries and CI align across rows.
function repoGatesCell(r: Repo, defaults: RepoDefaults) {
  return <td key="gates" data-field="gates">
    <div className="fc-gate">
      {[
          ...gateRow('m', 'Merge', <PolicyValue field="merge_policy" value={r.merge_policy} />),
          ...(hasMergeMethod(r, defaults) ? gateRow('mm', 'Method', <MergeMethodValue repo={r} defaults={defaults} />) : []),
          ...gateRow('p', 'Publish', <PolicyValue field="publish_policy" value={resolvePublishPolicy(r, defaults)} />),
          ...gateRow('r', 'Retries', <RetriesValue repo={r} defaults={defaults} />),
          ...(hasCiPreGate(r, defaults) ? gateRow('c', 'CI', <CiPreGateValue repo={r} defaults={defaults} />) : [])
        ]}
    </div>
  </td>
}

function DesignOff({ source }: { source: InheritSource }) {
  if (source === 'set') {
    return <span className="fc-tag fc-tag--set" data-field="design_provider" data-off="true" title="Design phase skipped (repository override)">{'Design: off'}</span>
  }
  return <span className="fc-inh" data-field="design_provider" data-off="true" title="Design phase skipped (inherited)">
    {'off'}
    <span key="sr" className="fc-sr">{' (inherited)'}</span>
  </span>
}

function repoDesignCell(r: Repo, defaults: RepoDefaults) {
  const off = designOffSource(r, defaults)
  return <td key="design" data-field="design">
    {off
        ? <DesignOff source={off} />
        : <div className="fc-cell">
          <span key="p" data-field="design_provider">
            <DesignTag value={r.design_provider} effective={r.effective_design_provider ?? defaults?.design_provider} resolved={r.resolved_design_provider} />
          </span>
          <span key="s" className="fc-cell-sep" aria-hidden="true">{'/'}</span>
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

// Per-repository rebuild command: never inherited, so unset reads as a quiet `—`.
function repoRebuildCell(r: Repo) {
  const v = rebuildCommandView(r)
  return <td key="rebuild" data-field="generated_rebuild_command">
    {v.configured
        ? <span className="fc-tag fc-tag--set" data-field="generated_rebuild_command" data-src="set" title={v.title}>{v.text}</span>
        : <span className="fc-inh" data-field="generated_rebuild_command" data-src="off" title={v.title}>
          {'—'}
          <span key="sr" className="fc-sr">{' (not configured)'}</span>
        </span>}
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
    {repoRebuildCell(r)}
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

// Older backends omit the global merge method: say nothing rather than guess.
function defaultsMergeMethod(defaults: RepoDefaults) {
  if (!Object.hasOwn(defaults, 'merge_method')) return null
  return [' · method ', <b key="mm" className="fc-mono">{resolveMergeMethod({}, defaults).effective || 'unknown'}</b>]
}

function repoDefaultsLine(defaults: RepoDefaults) {
  const roundsDefault = defaults.max_retries
  return <p className="fc-sec-sub" data-field="defaults">
    {'Global defaults: merge '}
    {repoMono(defaults.merge_policy || 'auto')}
    {defaultsMergeMethod(defaults)}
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

// Horizontal scroll container with a right-edge fade while columns remain off-screen.
function ReposScroll({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement | null>(null)
  const [more, setMore] = useState(false)
  const measure = () => {
    const el = ref.current
    const next = !!el && hasMoreRight(el.scrollLeft, el.clientWidth, el.scrollWidth)
    setMore(cur => (cur === next ? cur : next))
  }
  useEffect(measure)
  useEffect(() => {
    globalThis.addEventListener?.('resize', measure)
    return () => globalThis.removeEventListener?.('resize', measure)
  }, [])
  return <div className="fc-repos-wrap" data-more={more ? 'true' : undefined}>
    <div className="fc-repos-scroll" ref={ref} onScroll={measure}>{children}</div>
  </div>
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
      <EmptyState title="No repositories registered" description="Run `hermes factonio add owner/repo` (`--forge gitlab` or `--forge local` for other forges) or ask in chat to register a repository." />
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

  // The table holds only the repository rows; open editor and audit panels follow it full-width.
  const rowFor = (r: Repo) => {
    const open = editingSlug === r.slug
    const audit = audits[r.slug] || null
    return <RepoRow key={`row:${r.slug}`} repo={r} defaults={defaults} editing={open} busy={saving} audit={audit} auditId={auditIdFor(r.slug)} onAudit={() => (audit && audit.status !== 'busy' ? closeAudit(r.slug) : audit ? null : runAudit(r))} editorId={editorIdFor(r.slug)} buttonRef={(el: HTMLButtonElement | null) => { editButtons.current[r.slug] = el }} onEdit={() => {
        if (saving) return
        if (open) close(r.slug)
        else setEditing(r.slug)
      }} />
  }
  const panels: ReactElement[] = [
    ...repos.filter(r => r.slug === editingSlug).map(r => <RepoEditor key={`ed:${r.slug}`} ctx={ctx} repo={r} defaults={defaults} reposQ={reposQ} editorId={editorIdFor(r.slug)} saving={saving} setSaving={setSaving} onClose={() => close(r.slug)} onSaved={() => close(r.slug)} />),
    ...repos.flatMap(r => {
      const audit = audits[r.slug]
      return audit ? [<AuditDrawer key={`au:${r.slug}`} ctx={ctx} repo={r} audit={audit} id={auditIdFor(r.slug)} onRun={() => runAudit(r)} onClose={() => closeAudit(r.slug)} />] : []
    })
  ]

  return <div className="fc-sec fc-repos-sec">
    <div className="fc-sec-head">
      <div>
        <h2>{'Registered repositories'}</h2>
        {repoDefaultsLine(defaults)}
      </div>
      <span className="fc-legend">
        <span key="s" className="fc-tag fc-tag--set">{'override'}</span>
        <span key="i" className="fc-inh">{'inherited'}</span>
      </span>
    </div>
    <ReposScroll>
      <table className="fc-table fc-repos">
        <colgroup>
          {['fc-col-repo', 'fc-col-branch', 'fc-col-gates', 'fc-col-design', 'fc-col-rigor', 'fc-col-rebuild', 'fc-col-act'].map(repoCol)}
        </colgroup>
        <thead>
          <tr>
            <th key="r" scope="col">{'Repository'}</th>
            <th key="b" scope="col">{'Branch'}</th>
            <th key="g" scope="col" title="Merge policy · merge method · publish policy · max retries · CI pre-gate">{'Merge Gate'}</th>
            <th key="d" scope="col" title="Design provider · design approval">{'Design'}</th>
            <th key="g2" scope="col">{'Rigor'}</th>
            <th key="rb" scope="col" title="Generated-file rebuild command (restack)">{'Rebuild'}</th>
            <th key="a" scope="col" className="fc-act">
              {'Harness'}
              <span key="sr" className="fc-sr">{' and actions'}</span>
            </th>
          </tr>
        </thead>
        <tbody>{repos.map(rowFor)}</tbody>
      </table>
    </ReposScroll>
    {panels}
  </div>
}
