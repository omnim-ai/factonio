import type { PluginContext } from '@hermes/plugin-sdk'
import { useV2Query } from '../../api/live'
import { laneOf } from '../../api/lanes'
import { useState } from '../../api/runtime'
import { getRepos, v2Key } from '../../api/v2'
import { Badge } from '../../components/Badge'
import type { Tone } from '../../components/Badge'
import { CopyCommand } from '../../components/CopyCommand'
import { ScreenState } from '../../components/ScreenState'
import type { InboxItemV2, RepoV2, ReposResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { HarnessDrawer } from './HarnessDrawer'
import { POLICY_FIELDS, PolicyList, fmtPolicyValue } from './policyFields'
import { RepoPolicyEditor } from './RepoPolicyEditor'

export const REPOS_KEY = v2Key('repos')
export const ADD_REPO_COMMAND = 'hermes factonio add owner/repo'

const FORGE_LABEL: Readonly<Record<string, string>> = { github: 'GitHub', gitlab: 'GitLab', local: 'Local' }

const repoName = (repo: RepoV2) => repo.repo ?? repo.slug

/** Forge (plus a self-hosted host) and default branch; never a checkout path. */
function repoMeta(repo: RepoV2): string {
  const forge = repo.forge === null ? 'Unknown forge' : FORGE_LABEL[repo.forge] ?? repo.forge
  const where = repo.host === null ? forge : `${forge} · ${repo.host}`
  return `${where} · default branch ${repo.default_branch ?? '—'}`
}

/**
 * Harness trust strictly from the served `approved` / `reason`; an unapproved harness follows the lane of the
 * repository's served `approve_harness` item: muted with its `lane_reason` when nothing waits on it (maintenance),
 * else warn with the served harness reason.
 */
function HarnessBadge({ repo, item }: { repo: RepoV2; item: InboxItemV2 | undefined }) {
  const v = harnessView(repo, item)
  return <span className="fc2-repo-trust" data-approved={repo.harness.approved ? 'true' : 'false'} data-lane={v.quiet ? 'maintenance' : undefined}>
    <Badge key="b" tone={v.tone}>{v.label}</Badge>
    {v.reason ? <span key="r" className="fc2-help">{v.reason}</span> : null}
  </span>
}

function harnessView(repo: RepoV2, item: InboxItemV2 | undefined): { tone: Tone; label: string; reason: string | null; quiet: boolean } {
  if (repo.harness.approved) return { tone: 'ok', label: 'Harness approved', reason: null, quiet: false }
  if (item !== undefined && laneOf(item) === 'maintenance') return { tone: 'muted', label: 'Harness not approved', reason: item.lane_reason, quiet: true }
  return { tone: 'warn', label: 'Harness not approved', reason: repo.harness.reason, quiet: false }
}

interface RepoCardProps {
  readonly ctx: PluginContext
  readonly repo: RepoV2
  /** The repository's served `approve_harness` inbox item, when the global inbox serves one. */
  readonly harnessItem: InboxItemV2 | undefined
  readonly drawerOpen: boolean
  readonly onDrawer: (open: boolean) => void
}

function RepoCard({ ctx, repo, harnessItem, drawerOpen, onDrawer }: RepoCardProps) {
  const [editing, setEditing] = useState(false)
  const name = repoName(repo)
  const head = `fc2-repo-h-${repo.slug}`
  return <article className="fc2-repo" data-slug={repo.slug} aria-labelledby={head}>
    <header key="head" className="fc2-repo-head">
      <div key="id" className="fc2-repo-id">
        <h3 key="t" id={head} className="fc2-repo-t">{name}</h3>
        <p key="m" className="fc2-help" data-field="meta">{repoMeta(repo)}</p>
      </div>
      <HarnessBadge key="trust" repo={repo} item={harnessItem} />
      <div key="acts" className="fc2-repo-acts">
        <button key="h" type="button" className="fc2-btn fc2-btn--sm" data-action="harness-open" aria-expanded={drawerOpen ? 'true' : 'false'} onClick={() => onDrawer(!drawerOpen)}>{'Harness status'}</button>
        <button key="e" type="button" className="fc2-btn fc2-btn--sm" data-action="edit-policy" aria-expanded={editing ? 'true' : 'false'} disabled={editing} onClick={() => setEditing(true)}>{'Edit policy'}</button>
      </div>
    </header>
    {editing
      ? <RepoPolicyEditor key="body" ctx={ctx} repo={repo} name={name} onClose={() => setEditing(false)} />
      : <PolicyList key="body" fields={repo} level="repo" />}
    {drawerOpen ? <HarnessDrawer key="drawer" ctx={ctx} repo={repo} name={name} onClose={() => onDrawer(false)} /> : null}
  </article>
}

/** No add-repository route: the helper shows the CLI command to copy. */
function AddRepo({ ctx }: { ctx: PluginContext }) {
  const [open, setOpen] = useState(false)
  return <div className="fc2-add-repo">
    <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="add-repo" aria-expanded={open ? 'true' : 'false'} onClick={() => setOpen(o => !o)}>{'Add a repository'}</button>
    {open ? <div key="c" className="fc2-add-repo-body">
        <p key="p" className="fc2-help">{'Repositories are registered from the command line, because Factonio has to read the checkout. Run this, and the repository appears here when it finishes.'}</p>
        <CopyCommand key="cmd" ctx={ctx} command={ADD_REPO_COMMAND} what="registration command" />
      </div> : null}
  </div>
}

function DefaultsLine({ data, onPolicy }: { data: ReposResponse; onPolicy: () => void }) {
  const parts = POLICY_FIELDS.slice(0, 4).map(f => `${f.label.toLowerCase()} ${fmtPolicyValue(data.defaults[f.key].effective)}`)
  return <p className="fc2-sub fc2-repos-defaults">
    {`Global defaults: ${parts.join(' · ')} · `}
    <button key="l" type="button" className="fc2-link" data-action="open-policy" onClick={onPolicy}>{'Factory policy'}</button>
  </p>
}

export interface ReposListProps {
  readonly ctx: PluginContext
  /** The slug whose harness drawer is open (`?repo=<slug>&harness=1`). */
  readonly drawer: string | null
  readonly onDrawer: (slug: string | null) => void
  readonly onPolicy: () => void
}

/** `GET /v2/repos`: one card per registered repository. */
export function ReposList({ ctx, drawer, onDrawer, onPolicy }: ReposListProps) {
  const { query, paused } = useV2Query<ReposResponse>(ctx, { queryKey: REPOS_KEY, queryFn: () => getRepos(ctx) })
  const inbox = useGlobalInbox(ctx).inbox.data?.items ?? []
  const harnessItem = (slug: string) => inbox.find(i => i.kind === 'approve_harness' && i.repo === slug)
  return <div className="fc2-repos">
    <ScreenState key="list" query={query} paused={paused} isEmpty={d => d.repos.length === 0} empty="No repositories are registered yet.">
      {data => [
        <DefaultsLine key="defaults" data={data} onPolicy={onPolicy} />,
        ...data.repos.map(r => <RepoCard key={r.slug} ctx={ctx} repo={r} harnessItem={harnessItem(r.slug)} drawerOpen={drawer === r.slug} onDrawer={open => onDrawer(open ? r.slug : null)} />),
      ]}
    </ScreenState>
    <AddRepo key="add" ctx={ctx} />
  </div>
}
