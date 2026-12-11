import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent, ReactNode } from 'react'
import { useStatusQuery, useV2Query } from '../../api/live'
import { navigatePage, useRoute } from '../../api/routes'
import { retryQuery } from '../../api/queries'
import { useEffect, useQueryClient, useState } from '../../api/runtime'
import { getRepos, getWorkstream, hasCapability, parseV2Error, postEvidenceDraft, taxonomyOnce, v2Key } from '../../api/v2'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import { dayKeyOfMs, groupBy, plural, trailMs } from '../../pure/formatters'
import type { LedgerItem, LedgerResponse, ReposResponse, StatusResponse, TaxonomyPhase, TaxonomyResponse, WorkstreamDetailResponse } from '../../types/api.generated'
import { useGlobalInbox } from '../inbox/data'
import { isAnchored, newDraft } from './draft'
import type { ComposerMode, Draft } from './draft'
import { Composer } from './Composer'
import type { PhaseFeed } from './Composer'
import type { DraftFeature } from './EvidenceDraft'
import { ledgerComposerFor } from './composerStore'
import type { OpenComposer } from './composerStore'
import { OTHER_REPOS, filtersFromRoute, ledgerRoute, presetLabel, presetOptions, trailQuery } from './filters'
import type { LedgerFilters, LedgerPreset } from './filters'
import { LedgerRow } from './LedgerRow'
import type { RowActions } from './LedgerRow'
import { useLedgerPages } from './useLedgerPages'
import type { LedgerList } from './useLedgerPages'

export const SEARCH_DEBOUNCE_MS = 300
export const FLASH_MS = 2400

/** The route filters: a change writes the route and the view re-renders from it (Back / Forward included). */
function useLedgerFilters() {
  const filters = filtersFromRoute(useRoute())
  const apply = (next: LedgerFilters) => navigatePage(ledgerRoute(next))
  return [filters, apply] as const
}

/** The search box: typing updates `q` once it has been still for `SEARCH_DEBOUNCE_MS`. */
function SearchBox({ value, onSearch }: { value: string; onSearch: (q: string) => void }) {
  const [draft, setDraft] = useState(value)
  useEffect(() => { setDraft(value) }, [value])
  useEffect(() => {
    if (draft.trim() === value) return undefined
    const timer = setTimeout(() => onSearch(draft.trim()), SEARCH_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [draft, value, onSearch])
  return <input className="fc2-in fc2-led-q" type="search" name="q" aria-label="Search decisions" placeholder="Search titles, codes, units and repositories" value={draft}
    onChange={(e: ChangeEvent<HTMLInputElement>) => setDraft(String(e.target.value))} />
}

function RepoSelect({ value, repos, onChange }: { value: string; repos: readonly string[]; onChange: (repo: string) => void }) {
  const known = value === '' || value === OTHER_REPOS || repos.includes(value)
  return <select className="fc2-in" name="repo" aria-label="Repository" value={value} onChange={(e: ChangeEvent<HTMLSelectElement>) => onChange(String(e.target.value))}>
    <option key="all" value="">{'All repositories'}</option>
    {repos.map(slug => <option key={slug} value={slug}>{slug}</option>)}
    {known ? null : <option key="cur" value={value}>{value}</option>}
    <option key="other" value={OTHER_REPOS}>{'Other repositories'}</option>
  </select>
}

function DateInput({ label, name, value, onChange }: { label: string; name: string; value: string; onChange: (v: string) => void }) {
  return <label className="fc2-led-date">
    <span key="l" className="fc2-label">{label}</span>
    <input key="i" className="fc2-in" type="date" name={name} value={value} onChange={(e: ChangeEvent<HTMLInputElement>) => onChange(String(e.target.value))} />
  </label>
}

function Filters({ filters, repos, auditCount, apply }: { filters: LedgerFilters; repos: readonly string[]; auditCount: number | null; apply: (f: LedgerFilters) => void }) {
  const set = (patch: Partial<LedgerFilters>) => apply({ ...filters, ...patch })
  return <div className="fc2-led-filters">
    <Seg key="p" label="Category" options={presetOptions(auditCount)} value={filters.preset} onChange={v => set({ preset: v as LedgerPreset })} />
    <div key="f" className="fc2-led-fields">
      <SearchBox key="q" value={filters.q} onSearch={q => set({ q })} />
      <RepoSelect key="r" value={filters.repo} repos={repos} onChange={repo => set({ repo })} />
      <DateInput key="s" label="From" name="since" value={filters.since} onChange={since => set({ since })} />
      <DateInput key="u" label="To" name="until" value={filters.until} onChange={until => set({ until })} />
    </div>
    {filters.workstream === ''
      ? null
      : <p key="ws" className="fc2-note fc2-led-scope" role="status">
          {`Workstream ${filters.workstream}`}
          <button key="b" type="button" className="fc2-btn fc2-btn--sm fc2-btn--ghost" data-action="clear-workstream" onClick={() => set({ workstream: '' })}>{'Show every workstream'}</button>
        </p>}
  </div>
}

const DAY_FMT: Intl.DateTimeFormatOptions = { weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' }

const rowMs = (item: LedgerItem): number | null => item.ts_ms ?? trailMs(item.ts)

function dayHeading(item: LedgerItem): string {
  const ms = rowMs(item)
  return ms === null ? 'Undated' : new Date(ms).toLocaleDateString([], DAY_FMT)
}

interface RowState {
  readonly taxonomy: TaxonomyResponse | null
  readonly open: ReadonlySet<string>
  readonly flash: string | null
  readonly focus: string | null
  readonly actions: RowActions
  /** The composer mounted inside row `id` (opened from its finding line), else null. */
  composerFor(id: string): ReactNode | null
  toggle(id: string): void
}

function DayGroups({ rows, state }: { rows: readonly LedgerItem[]; state: RowState }) {
  const days = groupBy(rows, (item: LedgerItem) => { const ms = rowMs(item); return ms === null ? '' : dayKeyOfMs(ms) })
  return [...days.entries()].map(([day, items]) => <section key={`day-${day}`} className="fc2-led-group" aria-label={dayHeading(items[0] as LedgerItem)}>
    <h3 key="h" className="fc2-led-day">{dayHeading(items[0] as LedgerItem)}</h3>
    <ul key="l" className="fc2-led-rows">
      {items.map(item => <LedgerRow key={item.id} item={item} taxonomy={state.taxonomy} open={state.open.has(item.id)} flash={state.flash === item.id}
        focus={state.focus === item.id} actions={state.actions} composer={state.composerFor(item.id)} onToggle={() => state.toggle(item.id)} />)}
    </ul>
  </section>)
}

function Pager({ list }: { list: LedgerList }) {
  return <div className="fc2-led-pager">
    {list.hasMore
      ? <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="load-more" disabled={list.loadingMore} aria-busy={list.loadingMore ? 'true' : 'false'} onClick={list.loadMore}>
          {list.loadingMore ? 'Loading…' : 'Load more'}
        </button>
      : <span key="end" className="fc2-help">{'No older decisions match.'}</span>}
    {list.moreError === null ? null : <p key="e" className="fc2-err" role="alert">{list.moreError.message}</p>}
  </div>
}

function LedgerContent({ data, list, filters, state }: { data: LedgerResponse; list: LedgerList; filters: LedgerFilters; state: RowState }) {
  return <div className="fc2-led-list">
    <p key="n" className="fc2-led-total">
      <b key="b">{plural(data.total_count, 'decision', 'decisions')}</b>
      <span key="s" className="fc2-help">{` in ${presetLabel(filters.preset)} · showing ${list.rows.length}`}</span>
    </p>
    <DayGroups key="g" rows={list.rows} state={state} />
    <Pager key="p" list={list} />
  </div>
}

function NoMatch({ filters, apply }: { filters: LedgerFilters; apply: (f: LedgerFilters) => void }) {
  return [
    <h3 key="h" className="fc2-state-msg">{'No decisions match'}</h3>,
    <p key="p" className="fc2-help">{`Nothing in ${presetLabel(filters.preset)} fits this search, repository and date range.`}</p>,
    <button key="b" type="button" className="fc2-btn fc2-btn--sm" data-action="clear-filters" onClick={() => apply({ ...filters, q: '', repo: '', since: '', until: '' })}>{'Clear search, repository and dates'}</button>,
  ]
}

/** The open composer, its kept drafts and the in-flight lock: the plugin's store, so they outlive this tab panel. */
function useComposer(ctx: PluginContext, phases: readonly TaxonomyPhase[], scope: string) {
  const store = ledgerComposerFor(ctx)
  const client = useQueryClient()
  const [, setSeen] = useState(store.version)
  useEffect(() => {
    const sync = () => setSeen(store.version)
    sync()
    return store.subscribe(sync)
  }, [store])
  const open = (mode: ComposerMode, target: LedgerItem | null) => store.open(mode, target, scope, newDraft(mode, target, phases))
  const props = (c: OpenComposer, flash: (id: string) => void) => {
    const base = newDraft(c.mode, c.target, phases)
    return {
      base,
      initial: store.draft(c.key) ?? base,
      restored: c.restored,
      busy: store.pending,
      error: store.error(c.key),
      onPost: (body: Record<string, unknown>) => store.post(c.token, body, client),
      onDraft: (d: Draft) => store.keep(c.token, d),
      onClose: (keep: boolean) => store.close(c.token, keep),
      onSaved: (item: LedgerItem) => flash(item.id),
    }
  }
  return { composer: store.current, busy: store.pending, open, props }
}

/** Row disclosure, jump-to-row and the flash of a newly recorded row. */
function useRowState(rows: readonly LedgerItem[], taxonomy: TaxonomyResponse | null, compose: RowActions['compose'], busy: boolean): Omit<RowState, 'composerFor'> & { setFlash: (id: string) => void } {
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set())
  const [flash, setFlash] = useState<string | null>(null)
  const [focus, setFocus] = useState<string | null>(null)
  useEffect(() => {
    if (flash === null) return undefined
    const timer = setTimeout(() => setFlash(null), FLASH_MS)
    return () => clearTimeout(timer)
  }, [flash])
  const toggle = (id: string) => setOpen(prev => {
    const next = new Set(prev)
    if (!next.delete(id)) next.add(id)
    return next
  })
  const jump = (id: string) => (rows.some(r => r.id === id)
    ? () => {
        setOpen(prev => new Set(prev).add(id))
        setFocus(id)
        setFlash(id)
      }
    : null)
  return { taxonomy, open, flash, focus, actions: { compose, busy, jump }, toggle, setFlash }
}

const EMPTY_PHASES: TaxonomyResponse['phases'] = []

function LedgerHead({ compose, busy }: { compose: RowActions['compose']; busy: boolean }) {
  return <header className="fc2-led-head">
    <h2 key="t" className="fc2-led-h">{'Ledger'}</h2>
    <p key="s" className="fc2-sub">{'Every decision the factory and its owners recorded, reachable by cursor, date or search.'}</p>
    {compose === null
      ? <p key="n" className="fc2-help">{'Recording notes and overrides needs a newer Factonio backend.'}</p>
      : <div key="a" className="fc2-act-row">
          <button key="n" type="button" className="fc2-btn" data-action="note-new" disabled={busy} onClick={() => compose('note', null)}>{'Add note or correction'}</button>
          <button key="o" type="button" className="fc2-btn" data-action="override-new" disabled={busy} onClick={() => compose('override', null)}>{'Issue override…'}</button>
        </div>}
  </header>
}

/** The registered repo slugs (`GET /v2/repos`) and the taxonomy, each only when the backend serves it. */
function useLedgerMeta(ctx: PluginContext, status: StatusResponse) {
  const repos = useV2Query<ReposResponse>(ctx, { queryKey: v2Key('repos'), queryFn: () => getRepos(ctx), enabled: hasCapability(status, 'v2_repos') })
  const taxonomy = useV2Query<TaxonomyResponse>(ctx, { queryKey: v2Key('taxonomy'), queryFn: () => taxonomyOnce(ctx), staleTime: Infinity, enabled: hasCapability(status, 'v2_meta_taxonomy') })
  const client = useQueryClient()
  const q = taxonomy.query
  const phaseFeed: PhaseFeed = {
    cached: q.data !== undefined,
    error: q.isError ? parseV2Error(q.error).message : null,
    retry: () => { void retryQuery(q, client, v2Key('taxonomy')) },
  }
  return {
    repos: (repos.query.data?.repos ?? []).map(r => r.slug),
    taxonomy: q.data ?? null,
    phases: q.data?.phases ?? EMPTY_PHASES,
    phaseFeed,
    evidenceKeys: servedKeys(q.data?.evidence_keys),
  }
}

/** The served recognized evidence keys; an older taxonomy has none (the key input stays free text). */
const servedKeys = (keys: unknown): readonly string[] =>
  (Array.isArray(keys) ? keys.filter((k): k is string => typeof k === 'string' && k.trim() !== '') : [])

/** The served `audit_count` behind `Flagged N`: the scoped workstream's, else the global inbox summary's. */
function useAuditCount(ctx: PluginContext, status: StatusResponse, workstream: string): number | null {
  const { inbox } = useGlobalInbox(ctx)
  const detail = useV2Query<WorkstreamDetailResponse>(ctx, {
    queryKey: v2Key('workstream', workstream), queryFn: () => getWorkstream(ctx, workstream), enabled: workstream !== '' && hasCapability(status, 'v2_workstreams'),
  })
  const n: unknown = workstream === '' ? inbox.data?.summary?.audit_count : detail.query.data?.audit_count
  return typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : null
}

/** `Draft from session`, only when the gateway advertises `v2_evidence_draft`. */
function draftFeature(ctx: PluginContext, status: StatusResponse, page: LedgerResponse | undefined): DraftFeature | null {
  if (!hasCapability(status, 'v2_evidence_draft')) return null
  return { modelConfigured: page?.evidence_draft?.model_configured === true, request: (id: string) => postEvidenceDraft(ctx, id) }
}

/** The row a finding-line composer sits in, while that row is on screen; otherwise it opens at the top. */
function anchorOf(open: OpenComposer | null, rows: readonly LedgerItem[]): string | null {
  const id = open !== null && isAnchored(open.mode) ? open.target?.id ?? null : null
  return id !== null && rows.some(r => r.id === id) ? id : null
}

function LedgerSurface({ ctx, status }: { ctx: PluginContext; status: StatusResponse }) {
  const canCompose = hasCapability(status, 'v2_trail_decisions') && hasCapability(status, 'v2_meta_taxonomy')
  const [filters, apply] = useLedgerFilters()
  const { page, list } = useLedgerPages(ctx, trailQuery(filters))
  const meta = useLedgerMeta(ctx, status)
  const auditCount = useAuditCount(ctx, status, filters.workstream)
  const c = useComposer(ctx, meta.phases, filters.workstream)
  const compose = canCompose ? c.open : null
  const shown = list?.rows ?? []
  const base = useRowState(shown, meta.taxonomy, compose, c.busy)
  const open = c.composer
  const composer = open === null || compose === null
    ? null
    : <Composer key={`c-${open.token}`} mode={open.mode} target={open.target} phases={meta.phases} phaseFeed={meta.phaseFeed} scope={open.scope}
        evidenceKeys={meta.evidenceKeys} drafting={draftFeature(ctx, status, page.query.data)} {...c.props(open, base.setFlash)} />
  const anchor = anchorOf(open, shown)
  const rows: RowState = { ...base, composerFor: (id: string) => (id === anchor ? composer : null) }
  return <div className="fc2-led">
    <LedgerHead key="h" compose={compose} busy={c.busy} />
    {anchor === null ? composer : null}
    <Filters key="f" filters={filters} repos={meta.repos} auditCount={auditCount} apply={apply} />
    <ScreenState key="l" query={page.query} paused={page.paused} isEmpty={(d: LedgerResponse) => d.items.length === 0} empty={<NoMatch filters={filters} apply={apply} />}>
      {(data: LedgerResponse) => (list === null ? null : <LedgerContent data={data} list={list} filters={filters} state={rows} />)}
    </ScreenState>
  </div>
}

/** The Decision Ledger (`GET /v2/trail`) with its note / correction / override composer. */
export function LedgerView({ ctx }: { ctx: PluginContext }) {
  const { status } = useStatusQuery(ctx)
  return <CapabilityGate status={status} requires={['v2_trail']} surface="The Ledger">
    {() => <LedgerSurface ctx={ctx} status={status.data as StatusResponse} />}
  </CapabilityGate>
}
