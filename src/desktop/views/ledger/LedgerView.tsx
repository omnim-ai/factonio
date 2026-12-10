import type { PluginContext } from '@hermes/plugin-sdk'
import type { ChangeEvent } from 'react'
import { useStatusQuery, useV2Query } from '../../api/live'
import { navigatePage, readRoute } from '../../api/routes'
import { useEffect, useRef, useState } from '../../api/runtime'
import { getRepos, hasCapability, taxonomyOnce, v2Key } from '../../api/v2'
import { CapabilityGate } from '../../components/Capability'
import { ScreenState } from '../../components/ScreenState'
import { Seg } from '../../components/Seg'
import { dayKeyOfMs, groupBy, plural, trailMs } from '../../pure/formatters'
import type { LedgerItem, LedgerResponse, ReposResponse, StatusResponse, TaxonomyPhase, TaxonomyResponse } from '../../types/api.generated'
import { draftKey, isDirty, newDraft } from './draft'
import type { ComposerMode, Draft, PostAttempt } from './draft'
import { Composer } from './Composer'
import { DEFAULT_PRESET, OTHER_REPOS, PRESET_OPTIONS, filtersFromRoute, ledgerRoute, presetLabel, sameFilters, trailQuery } from './filters'
import type { LedgerFilters, LedgerPreset } from './filters'
import { LedgerRow } from './LedgerRow'
import type { RowActions } from './LedgerRow'
import { useLedgerPages } from './useLedgerPages'
import type { LedgerList } from './useLedgerPages'

export const SEARCH_DEBOUNCE_MS = 300
export const FLASH_MS = 2400

const NO_FILTERS: LedgerFilters = { preset: DEFAULT_PRESET, q: '', repo: '', since: '', until: '', workstream: '' }

/** The route filters; a later route change (back / forward, a deep link) replaces the local ones. */
function useLedgerFilters(openAuditTick: number) {
  const fromRoute = filtersFromRoute(readRoute())
  const routeKey = JSON.stringify(fromRoute)
  const [filters, setFilters] = useState<LedgerFilters>(fromRoute)
  useEffect(() => {
    const next = JSON.parse(routeKey) as LedgerFilters
    setFilters(prev => (sameFilters(prev, next) ? prev : next))
  }, [routeKey])
  const apply = (next: LedgerFilters) => {
    setFilters(next)
    navigatePage(ledgerRoute(next))
  }
  // "Inspect in Ledger" from the page's governance row: every open audit finding, unscoped.
  useEffect(() => {
    if (openAuditTick === 0) return
    const next = { ...NO_FILTERS, preset: 'flagged' as const }
    setFilters(next)
    navigatePage(ledgerRoute(next))
  }, [openAuditTick])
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

function Filters({ filters, repos, apply }: { filters: LedgerFilters; repos: readonly string[]; apply: (f: LedgerFilters) => void }) {
  const set = (patch: Partial<LedgerFilters>) => apply({ ...filters, ...patch })
  return <div className="fc2-led-filters">
    <Seg key="p" label="Category" options={PRESET_OPTIONS} value={filters.preset} onChange={v => set({ preset: v as LedgerPreset })} />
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
  toggle(id: string): void
}

function DayGroups({ rows, state }: { rows: readonly LedgerItem[]; state: RowState }) {
  const days = groupBy(rows, (item: LedgerItem) => { const ms = rowMs(item); return ms === null ? '' : dayKeyOfMs(ms) })
  return [...days.entries()].map(([day, items]) => <section key={`day-${day}`} className="fc2-led-group" aria-label={dayHeading(items[0] as LedgerItem)}>
    <h3 key="h" className="fc2-led-day">{dayHeading(items[0] as LedgerItem)}</h3>
    <ul key="l" className="fc2-led-rows">
      {items.map(item => <LedgerRow key={item.id} item={item} taxonomy={state.taxonomy} open={state.open.has(item.id)} flash={state.flash === item.id}
        focus={state.focus === item.id} actions={state.actions} onToggle={() => state.toggle(item.id)} />)}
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

interface ComposerState {
  /** Bumped on every open: a late answer to an earlier composer's post never touches this one. */
  readonly token: number
  readonly mode: ComposerMode
  readonly target: LedgerItem | null
  readonly key: string
  readonly base: Draft
  readonly initial: Draft
  readonly restored: boolean
  readonly attempt: PostAttempt | null
}

/** The open composer, its kept drafts (in memory, per header / row and mode) and whether a post is in flight. */
function useComposer(phases: readonly TaxonomyPhase[]) {
  const [composer, setComposer] = useState<ComposerState | null>(null)
  const [busy, setBusy] = useState(false)
  const draftsRef = useRef(new Map<string, Draft>())
  // Kept with its draft: a retry after "Close & keep the draft" reuses the key of an ambiguous post.
  const attemptsRef = useRef(new Map<string, PostAttempt>())
  const forget = (key: string) => { draftsRef.current.delete(key); attemptsRef.current.delete(key) }
  const activeRef = useRef(0)
  const open = (mode: ComposerMode, target: LedgerItem | null) => {
    const key = draftKey(mode, target)
    const base = newDraft(mode, target, phases)
    const kept = draftsRef.current.get(key)
    const restored = kept !== undefined && isDirty(kept, base)
    activeRef.current += 1
    setBusy(false)
    setComposer({ token: activeRef.current, mode, target, key, base, initial: restored ? kept : base, restored, attempt: attemptsRef.current.get(key) ?? null })
  }
  const props = (c: ComposerState, flash: (id: string) => void) => {
    const live = () => activeRef.current === c.token
    const close = () => { activeRef.current += 1; setBusy(false); setComposer(null) }
    return {
      onDraft: (d: Draft) => { if (live()) draftsRef.current.set(c.key, d) },
      onAttempt: (a: PostAttempt) => { if (live()) attemptsRef.current.set(c.key, a) },
      onBusy: (b: boolean) => { if (live()) setBusy(b) },
      onClose: (keep: boolean) => {
        if (!keep) forget(c.key)
        if (live()) close()
      },
      onSaved: (item: LedgerItem) => {
        forget(c.key)
        if (!live()) return
        close()
        flash(item.id)
      },
    }
  }
  return { composer, busy, open, props }
}

/** Row disclosure, jump-to-row and the flash of a newly recorded row. */
function useRowState(rows: readonly LedgerItem[], taxonomy: TaxonomyResponse | null, compose: RowActions['compose'], busy: boolean): RowState & { setFlash: (id: string) => void } {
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
  return {
    repos: (repos.query.data?.repos ?? []).map(r => r.slug),
    taxonomy: taxonomy.query.data ?? null,
    phases: taxonomy.query.data?.phases ?? EMPTY_PHASES,
  }
}

function LedgerSurface({ ctx, status, openAuditTick }: { ctx: PluginContext; status: StatusResponse; openAuditTick: number }) {
  const canCompose = hasCapability(status, 'v2_trail_decisions') && hasCapability(status, 'v2_meta_taxonomy')
  const [filters, apply] = useLedgerFilters(openAuditTick)
  const { page, list } = useLedgerPages(ctx, trailQuery(filters))
  const meta = useLedgerMeta(ctx, status)
  const c = useComposer(meta.phases)
  const compose = canCompose ? c.open : null
  const rows = useRowState(list?.rows ?? [], meta.taxonomy, compose, c.busy)
  const open = c.composer
  return <div className="fc2-led">
    <LedgerHead key="h" compose={compose} busy={c.busy} />
    {open === null || compose === null
      ? null
      : <Composer key={`c-${open.token}`} ctx={ctx} mode={open.mode} target={open.target} phases={meta.phases} scope={filters.workstream}
          base={open.base} initial={open.initial} restored={open.restored} attempt={open.attempt} {...c.props(open, rows.setFlash)} />}
    <Filters key="f" filters={filters} repos={meta.repos} apply={apply} />
    <ScreenState key="l" query={page.query} paused={page.paused} isEmpty={(d: LedgerResponse) => d.items.length === 0} empty={<NoMatch filters={filters} apply={apply} />}>
      {(data: LedgerResponse) => (list === null ? null : <LedgerContent data={data} list={list} filters={filters} state={rows} />)}
    </ScreenState>
  </div>
}

/** The Decision Ledger (`GET /v2/trail`) with its note / correction / override composer. */
export function LedgerView({ ctx, openAuditTick }: { ctx: PluginContext; openAuditTick: number }) {
  const { status } = useStatusQuery(ctx)
  return <CapabilityGate status={status} requires={['v2_trail']} surface="The Ledger">
    {() => <LedgerSurface ctx={ctx} status={status.data as StatusResponse} openAuditTick={openAuditTick} />}
  </CapabilityGate>
}
