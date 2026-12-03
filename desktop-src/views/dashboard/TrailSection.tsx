import type { PluginContext, UseQueryResult } from '@hermes/plugin-sdk'
import type { ReactNode } from 'react'
import { prefersReducedMotion, routeQueryParam } from '../../api/host'
import { TRAIL_QUERY_KEY, invalidateKeys, retryQuery } from '../../api/queries'
import { host, useEffect, useMemo, useQuery, useQueryClient, useRef } from '../../api/runtime'
import { Icon } from '../../components/Icons'
import { mentionsHoldout } from '../../pure/barrier'
import { DH_MAX_LIMIT, DH_PAGE, SIGNAL_PRESETS, TRAIL_LIMIT, TRAIL_PHASE_ORDER } from '../../pure/constants'
import { fmtTrailClock, groupBy, normalizeWirePhase, phaseDisplayLabel, plural } from '../../pure/formatters'
import { decisionTitle, trailRowPredicate } from '../../pure/labels'
import { workstreamMode } from '../../pure/panels'
import { mergeDecisionPages, trailQueryPlan, withFilteredPage } from '../../pure/decisions'
import { describeSaveError } from '../../pure/repos'
import { trailWorkstreamLabel, withNameSearch, workstreamNamesOf } from '../../pure/summaries'
import { buildSupersessionChains, canonicalDecision, classifyDecisionLookupError, isAttentionDecision, isRoutineDecision, summarizeTrailAudit, trailDecisions, trailGithubRepo, trailImportance, trailWorkstreamCounts, trailWsLabel } from '../../pure/trail'
import type { Repo, ReposPayload, TrailAuditPayload, TrailDecision, TrailPayload } from '../../types/domain'
import { type DecisionRowProps, isBadgedMode } from './DecisionRow'
import { LogDecisionModal } from './LogDecisionModal'
import { TrailAuditBanner } from './TrailAuditBanner'
import { type TrailFilterKey, type TrailViewFilters, TrailFilterBar } from './TrailFilterBar'
import { TrailHeader } from './TrailHeader'
import { type TrailFoldItem, type TrailLedgerChip, type TrailLedgerState, TrailLedger } from './TrailLedger'
import { type TrailJumpError, useTrailState } from './useTrailState'

type TrailQuery = UseQueryResult<TrailPayload>
type AuditQuery = UseQueryResult<TrailAuditPayload>
type BaseMark = { key: string; stamp: unknown }
type Refetchers = { auditQ: AuditQuery; signalQ: TrailQuery; signalOn: boolean }

// Base / server-filtered / audit query keys for one scope and window; `signalKey` carries every active filter.
function trailQueryKeys(scoped: string | null, limit: number, signalParts: readonly string[]) {
  const baseKey = scoped ? [...TRAIL_QUERY_KEY, 'workstream', scoped] : TRAIL_QUERY_KEY
  const queryKey = limit === TRAIL_LIMIT ? baseKey : [...baseKey, 'limit', limit]
  const signalKey = [...queryKey, 'signal', ...signalParts]
  const auditKey = ['factonio', 'trail', 'audit', scoped || 'all']
  return { queryKey, signalKey, auditKey }
}

// A newer stamp of the same base key (not the first observation of either) means a fresh base poll.
function isFreshBaseStamp(prev: BaseMark | null, key: string, stamp: unknown) {
  if (!prev || prev.key !== key) return false
  if (prev.stamp == null || stamp == null) return false
  return !Object.is(prev.stamp, stamp)
}

// `.filter(Boolean)` over optional wire strings, typed: keeps the non-empty ones.
const isTruthyText = (v: string | null | undefined): v is string => !!v

const trailBaseStamp = (query: TrailQuery) => Number(query?.dataUpdatedAt) || query?.data || null

const activeSignalData = (signalOn: boolean, signalQ: TrailQuery) => (signalOn && !signalQ?.isError && signalQ?.data) || null

// A server-filtered page still in flight: the ledger shows the skeleton rather than a false empty state.
const isSignalPending = (signalOn: boolean, signalQ: TrailQuery) => signalOn && !signalQ?.isError && signalQ?.data == null

const isLedgerLoading = (loading: boolean, hasData: boolean, visibleN: number, signalOn: boolean, signalQ: TrailQuery) => loading || (hasData && !visibleN && isSignalPending(signalOn, signalQ))

const isEmptyLedger = (hasData: boolean, loadedN: number, scoped: string | null, signalN: number) => hasData && loadedN === 0 && !scoped && !signalN

function trailSummaryTotal(data: TrailPayload | undefined, allN: number) {
  const summary = data?.summary && typeof data.summary === 'object' ? data.summary : {}
  const total = typeof summary.total === 'number' && Number.isFinite(summary.total) ? summary.total : allN
  return { summary, total }
}

function trailLedgerStateOf(loading: boolean, hasData: boolean, empty: boolean, visibleN: number): TrailLedgerState | null {
  if (loading) return 'loading'
  if (!hasData) return null
  if (empty) return 'empty'
  return !visibleN ? 'filtered' : 'populated'
}

function trailSectionStateOf(loading: boolean, isError: boolean, hasData: boolean, empty: boolean, visibleN: number) {
  if (loading) return 'loading'
  if (isError && !hasData) return 'error'
  if (empty) return 'empty'
  return hasData && !visibleN ? 'filtered' : 'populated'
}

// Active-filter chips of the "No decisions match" state.
function trailFilterChips(f: TrailViewFilters, wsLabel: (t: string) => string, modeOf: (t: string) => string | null) {
  const chips: Array<TrailLedgerChip | null> = [
    f.preset !== 'all' ? ['preset', `preset: ${SIGNAL_PRESETS.find(x => x[0] === f.preset)?.[1]}`] : null,
    f.q ? ['q', `“${mentionsHoldout(f.q) ? '[redacted]' : f.q}”`] : null,
    f.repo ? ['repo', `repository ${f.repo}`] : null,
    f.workstream ? ['ws', [`workstream ${wsLabel(f.workstream)}`, isBadgedMode(modeOf(f.workstream)) ? <span key="m" className="fc-dh-mode">{modeOf(f.workstream)}</span> : null]] : null,
    f.phase ? ['phase', `phase ${phaseDisplayLabel(f.phase)}`] : null
  ]
  return chips.filter((c): c is TrailLedgerChip => !!c)
}

function trailAlertShell(key: string, error: unknown, lead: ReactNode, onRetry: () => unknown, route = 'GET /trail'): ReactNode {
  const errStatus = describeSaveError(error).status
  return <div key={key} className="fc-alert fc-trail-alert" role="alert" data-alert={key}>
    <Icon name="attention" />
    <div className="fc-trail-alert-body">
      {lead}
      {errStatus
          ? [' ', <span key="r" className="fc-mono">{route}</span>, ' returned ', <span key="s" className="fc-mono">{String(errStatus)}</span>, '.']
          : ' The Decision Trail could not be reached.'}
      {' Nothing was changed.'}
    </div>
    <button type="button" className="fc-btn" data-action="retry" onClick={onRetry}>
      <Icon name="retry" />
      {'Retry'}
    </button>
  </div>
}

function trailAlert(query: TrailQuery, hasData: boolean, onRetry: () => unknown): ReactNode {
  if (!query.isError) return null
  const updated = Number(query.dataUpdatedAt) || 0
  const lead = [
    <b key="b">{hasData ? 'Couldn’t refresh the ledger.' : 'Couldn’t load the ledger.'}</b>,
    hasData ? ` Showing data from ${updated ? fmtTrailClock(new Date(updated).toISOString()) : 'earlier'}.` : ''
  ]
  return trailAlertShell('alert', query.error, lead, onRetry)
}

// A failed server-filtered page: the ledger keeps the loaded rows and offers a retry of that page.
function signalAlert(signalOn: boolean, signalQ: TrailQuery, onRetry: () => unknown): ReactNode {
  if (!signalOn || !signalQ?.isError) return null
  return trailAlertShell('signal-alert', signalQ.error, [<b key="b">{'Couldn’t load the filtered decisions.'}</b>, ' Showing loaded matches only.'], onRetry)
}

// A Show decision lookup that failed (5xx / network): surfaced with a Retry, never masked as "not found".
function jumpAlert(jump: TrailJumpError | null, onRetry: (jump: TrailJumpError) => unknown): ReactNode {
  if (!jump) return null
  return trailAlertShell('jump-alert', jump.error, <b key="b">{`Couldn’t load decision ${jump.id}.`}</b>, () => onRetry(jump), jump.route)
}

// A failed decision lookup request, tagged with the route that actually failed (the row or the wide fallback page).
class TrailLookupError extends Error {
  readonly route: string
  readonly failure: unknown
  constructor(route: string, failure: unknown) {
    super(`${route} failed`)
    this.route = route
    this.failure = failure
  }
}

async function lookupRequest<T>(route: string, request: () => Promise<T>): Promise<T> {
  try {
    return await request()
  } catch (error) {
    throw new TrailLookupError(route, error)
  }
}

// A thrown lookup failure as its failing route and underlying error.
const lookupFailure = (error: unknown, id: string) =>
  error instanceof TrailLookupError ? { route: error.route, error: error.failure } : { route: `GET /trail/${id}`, error }

// The live-region text for a failed single-decision lookup.
function lookupFailedMsg(what: string, id: string, failure: { route: string; error: unknown }) {
  const status = describeSaveError(failure.error).status
  return `Could not load ${what} ${id}: ${status ? `${failure.route} returned ${status}` : 'the Decision Trail could not be reached'}.`
}

// While the first page loads, the ledger region is announced as busy.
const trailBusyAttrs = (loading: boolean) => (loading ? { 'aria-busy': 'true', 'aria-label': 'Loading decisions' } as const : {})

const auditQueryInputs = (auditQ: AuditQuery) => ({ auditData: auditQ?.data, auditErr: auditQ?.isError })

const reposOfQuery = (reposQ: Pick<UseQueryResult<ReposPayload>, 'data'> | undefined) => reposQ?.data?.repos

export function TrailSection({ ctx, reposQ, openAuditTick, routeWorkstream = routeQueryParam('workstream', 'tenant') }: { ctx: PluginContext; reposQ: Pick<UseQueryResult<ReposPayload>, 'data'> | undefined; openAuditTick: number; routeWorkstream?: string | null }) {
  const s = useTrailState(routeWorkstream)
  // GovernanceAlertBar "Inspect in Decisions" bumps the tick; the global findings it advertises are
  // unscoped, so each bump drops every local scope/filter and opens the unscoped findings list.
  const { resetFilters, openAuditList } = s
  useEffect(() => {
    if (!openAuditTick) return
    resetFilters()
    openAuditList()
  }, [openAuditTick, resetFilters, openAuditList])
  const { preset, q, qServer, repo, workstream, phase, showSup, scoped, limit, shown, pinned, modal } = s
  const queryClient = useQueryClient()

  const plan = trailQueryPlan({ scoped, workstream, repo, phase, limit, preset, q: qServer })
  const { signalOn } = plan
  const { queryKey, signalKey, auditKey } = trailQueryKeys(scoped, limit, plan.signalKey)
  const query = useQuery({
    queryKey,
    queryFn: () => ctx.rest<TrailPayload>(plan.basePath),
    refetchInterval: 30000
  })
  // Server-filtered page (signal, keyword, workstream, repository, phase) beyond the base window;
  // refreshed on key change or invalidation, never on a timer of its own (the base query's 30s
  // interval stays the only one, so the Workstream select keeps every `summary.by_workstream` option).
  const signalQ = useQuery({
    queryKey: signalKey,
    queryFn: () => ctx.rest<TrailPayload>(plan.signalPath),
    enabled: signalOn,
    staleTime: 30000,
    retry: false
  })
  const auditQ = useQuery({
    queryKey: auditKey,
    queryFn: () => ctx.rest<TrailAuditPayload>(plan.auditPath),
    staleTime: 30000,
    retry: false
  })
  const { auditData, auditErr } = auditQueryInputs(auditQ)
  const audit = useMemo(() => summarizeTrailAudit(auditData, auditErr), [auditData, auditErr])

  // Each successful refresh of the polled base page also refreshes the audit and an active server-filtered
  // page, so they never stay cached behind a newer ledger. No timer of their own; a key change only re-arms.
  // The refetch effect reads this render's queries through a ref, so only the base key / stamp re-run it.
  const refetchers = useRef<Refetchers>({ auditQ, signalQ, signalOn })
  useEffect(() => {
    refetchers.current = { auditQ, signalQ, signalOn }
  })
  const baseMark = useRef<BaseMark | null>(null)
  const baseStamp = trailBaseStamp(query)
  const baseKeyStr = JSON.stringify(queryKey)
  useEffect(() => {
    const prev = baseMark.current
    baseMark.current = { key: baseKeyStr, stamp: baseStamp }
    if (!isFreshBaseStamp(prev, baseKeyStr, baseStamp)) return
    const latest = refetchers.current
    latest.auditQ?.refetch?.()
    if (latest.signalOn) latest.signalQ?.refetch?.()
  }, [baseKeyStr, baseStamp])

  // Derived ledger transforms are memoized on their inputs, so unrelated UI state (modal, audit
  // disclosure, row tabs, flash) re-renders without re-sorting, re-chaining or re-filtering the ledger.
  const data = query.data
  const isError = !!query.isError
  const hasData = data != null
  const loading = !hasData && !isError
  const signalData = activeSignalData(signalOn, signalQ)
  const signalRows = useMemo((): TrailDecision[] => (signalData ? trailDecisions(signalData) : []), [signalData])
  const loaded = useMemo((): TrailDecision[] => trailDecisions(data), [data])
  const pinnedRows = useMemo(() => Object.values(pinned), [pinned])
  const baseAll = useMemo(() => mergeDecisionPages([loaded, pinnedRows]), [loaded, pinnedRows])
  // A filtered page whose rows are all loaded already keeps `baseAll`, so chains and facets are reused.
  const all = useMemo(() => withFilteredPage(baseAll, signalRows, [loaded, signalRows, pinnedRows]), [baseAll, loaded, signalRows, pinnedRows])
  const supersededIds = useMemo(() => new Set([...all.filter(d => d.is_superseded).map(d => d.id), ...all.map(d => d.supersedes_id).filter(Boolean)]), [all])
  const isSup = (d: TrailDecision) => supersededIds.has(d.id)
  const chainMap = useMemo(() => buildSupersessionChains(all), [all])
  const empty = isEmptyLedger(hasData, loaded.length, scoped, signalRows.length)

  const repoList = reposOfQuery(reposQ)
  const { registered, ghBySlug, ghRepos } = useMemo(() => {
    const regs = Array.isArray(repoList) ? repoList : []
    const bySlug = Object.fromEntries(regs.filter((r): r is Repo & { repo: string } => !!(r?.slug && r?.repo)).map(r => [r.slug, r.repo]))
    const repos = [...new Set([...regs.map(r => r?.repo).filter(isTruthyText), ...all.map(d => trailGithubRepo(d.repo_slug, bySlug)).filter(isTruthyText)])]
    return { registered: regs, ghBySlug: bySlug, ghRepos: repos }
  }, [repoList, all])
  const { summary, total } = trailSummaryTotal(data, all.length)

  const facets = useMemo(() => {
    const repoOpts = [...new Set([...all.map(d => d.repo_slug).filter(isTruthyText), ...registered.map(r => r?.slug).filter(isTruthyText), ...(repo ? [repo] : [])])].sort()
    const workstreamOpts = [...new Set([
      ...Object.keys(trailWorkstreamCounts(summary)).filter(t => t && t !== 'unknown'),
      ...all.map(d => d.workstream).filter(isTruthyText),
      ...(workstream ? [workstream] : [])
    ])].filter(t => !mentionsHoldout(t)).sort()
    const knownPhases = new Set<unknown>(TRAIL_PHASE_ORDER)
    // Canonical wire phases (`build`, ...) fold into their legacy option instead of a duplicate "Other" entry.
    const extraPhases = [...new Set([...all.map(d => normalizeWirePhase(d.phase)).filter(isTruthyText), ...(phase ? [normalizeWirePhase(phase)] : [])])].filter(p => !knownPhases.has(p) && !mentionsHoldout(p)).sort()
    return { repoOpts, registeredRepos: registered.map(r => r?.slug).filter(isTruthyText), workstreamOpts, extraPhases }
  }, [all, registered, summary, repo, workstream, phase])
  const byWorkstreamRows = useMemo(() => groupBy(all.filter(d => d.workstream), (d: TrailDecision) => d.workstream), [all])
  const modeOf = useMemo(() => {
    const cache = new Map<string, string | null>()
    return (t: string): string | null => {
      if (!cache.has(t)) cache.set(t, workstreamMode(t, null, [], byWorkstreamRows.get(t) || []).mode)
      return cache.get(t) ?? null
    }
  }, [byWorkstreamRows])
  // Opt-in human-readable workstream names (`GET /trail` `workstream_names`); the raw slug is the fallback.
  // Keyed by content, so a new filtered page with the same names keeps the row predicate memoized.
  const namesKey = JSON.stringify(workstreamNamesOf(data, signalData))
  const names = useMemo((): Record<string, unknown> => JSON.parse(namesKey), [namesKey])
  const wsLabelOf = (t: string | null | undefined) => trailWorkstreamLabel(t, names, trailWsLabel(t, ghRepos))
  const wsOptionLabel = (t: string) => {
    const k = modeOf(t)
    const slug = wsLabelOf(t)
    if (!isBadgedMode(k)) return slug
    return k === 'investigate' ? `${slug} · investigate · read-only` : `${slug} · ${k}`
  }
  const passes = useMemo(() => withNameSearch(trailRowPredicate(supersededIds, audit.ids), names), [supersededIds, audit, names])
  const filters: TrailViewFilters = { repo, workstream, phase, showSup, preset, q }
  const visible = useMemo(() => all.filter(d => passes(d, { repo, workstream, phase, showSup, preset, q })), [all, passes, repo, workstream, phase, showSup, preset, q])
  const scope = useMemo(() => {
    const rows = all.filter(d => (!repo || d.repo_slug === repo) && (!workstream || d.workstream === workstream))
    const phases = new Map<unknown, number>()
    for (const d of rows) {
      const p = normalizeWirePhase(d.phase)
      phases.set(p, (phases.get(p) || 0) + 1)
    }
    return {
      n: rows.length,
      phases,
      routineHidden: preset === 'key' ? rows.filter(d => isRoutineDecision(d) && (showSup || !supersededIds.has(d.id))).length : 0,
      attnN: rows.filter(d => isAttentionDecision({ ...d, is_superseded: supersededIds.has(d.id) }, audit.ids)).length
    }
  }, [all, repo, workstream, preset, showSup, supersededIds, audit])
  const hiddenSupIds = useMemo(
    () => new Set(showSup ? [] : all.filter(d => supersededIds.has(d.id) && passes(d, { repo, workstream, phase, showSup: true, preset, q })).map(d => d.id)),
    [all, supersededIds, passes, repo, workstream, phase, showSup, preset, q]
  )
  // Hidden predecessors rendered inline by an expanded chain on the rendered page count as shown, once
  // each even when chains share an ancestor.
  const chainsOpen = s.chains
  const revealedN = useMemo(() => {
    if (!hiddenSupIds.size) return 0
    const revealed = new Set<string>()
    for (const d of visible.slice(0, shown)) {
      if (!chainsOpen[d.id]) continue
      for (const p of chainMap[d.id]?.priors || []) if (hiddenSupIds.has(p.id)) revealed.add(p.id)
    }
    return revealed.size
  }, [hiddenSupIds, visible, shown, chainsOpen, chainMap])
  const supersededHidden = hiddenSupIds.size - revealedN
  const controlsOff = !hasData

  // Keep a pending jump until its row mounts: grow the rendered page to reach it first, and drop it only
  // once loading settled and the target is neither visible nor mountable.
  useEffect(() => {
    const id = s.pendingJump.current
    if (!id) return
    const idx = visible.findIndex(d => d.id === id)
    if (idx >= shown) {
      s.setShown(idx + 1)
      return
    }
    const row = idx >= 0 ? s.rowEls.current[id] : null
    if (!row) {
      if (!loading) s.pendingJump.current = null
      return
    }
    s.pendingJump.current = null
    row.scrollIntoView?.({ block: 'center', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    ;(s.chevEls.current[id] || row).focus?.({ preventScroll: true })
    clearTimeout(s.flashTimer.current)
    s.flashTimer.current = setTimeout(() => s.setFlash(cur => (cur === id ? null : cur)), 1600)
  })

  const shownMsg = (next: TrailViewFilters) => plural(all.filter(d => passes(d, next)).length, 'decision', 'decisions')
  const onFilter = (key: TrailFilterKey, value: string) => {
    const v = value || ''
    if (key === 'repo') s.setRepo(v)
    if (key === 'phase') s.setPhase(v)
    if (key === 'workstream') {
      s.setWorkstream(v)
      if (scoped && v !== scoped) s.setScoped(null)
    }
    s.setMsg(`${shownMsg({ ...filters, [key]: v })} shown.`)
  }
  const onPreset = (p: string) => {
    s.setPreset(p)
    s.setShown(DH_PAGE)
    s.setMsg(`${SIGNAL_PRESETS.find(x => x[0] === p)?.[1] || p}: ${shownMsg({ ...filters, preset: p })} shown.`)
  }

  const wideLookup = async (id: string) =>
    trailDecisions(await lookupRequest('GET /trail?limit=1000', () => ctx.rest<TrailPayload>('/trail?limit=1000'))).find((d: TrailDecision) => d.id === id) || null
  // Single-row lookup. Only rollout skew (an older host without GET /trail/{id}: 405, a generic 404 or a
  // list body) falls back to one wide unscoped /trail page; a missing row is null; 5xx / network errors throw.
  const fetchDecision = async (id: string, mayBeOutside: boolean): Promise<TrailDecision | null> => {
    let res: { decision?: TrailDecision | null } | null
    try {
      res = await ctx.rest<{ decision?: TrailDecision | null } | null>(`/trail/${encodeURIComponent(id)}`)
    } catch (err) {
      const kind = classifyDecisionLookupError(err)
      if (kind === 'error') throw new TrailLookupError(`GET /trail/${id}`, err)
      return kind === 'fallback' && mayBeOutside ? wideLookup(id) : null
    }
    const found = res?.decision
    if (found?.id === id) return canonicalDecision(found)
    return mayBeOutside ? wideLookup(id) : null
  }
  // A lookup outside the loaded rows: the row, or null once a miss / failure was announced (and a failure shown).
  const lookupForJump = async (id: string, seq: number, announce: string | undefined): Promise<TrailDecision | null> => {
    s.pendingJump.current = null
    s.setMsg(`Loading ${id}…`)
    let target: TrailDecision | null
    try {
      target = await fetchDecision(id, true)
    } catch (thrown) {
      if (seq !== s.jumpSeq.current) return null
      const failure = lookupFailure(thrown, id)
      s.setMsg(lookupFailedMsg('decision', id, failure))
      s.setJumpError({ id, announce, ...failure })
      return null
    }
    if (seq !== s.jumpSeq.current) return null
    if (!target) s.setMsg(`Could not load decision ${id}.`)
    return target
  }
  // Clear the filters (Show decision), unfold and open the row, then scroll, focus and flash it.
  const jumpTo = async (id: string, announce?: string) => {
    const hadFilters = !visible.some(d => d.id === id)
    s.resetFilters()
    // After resetFilters (which invalidates any pending lookup), so this jump owns the latest sequence.
    const seq = ++s.jumpSeq.current
    s.setPreset('all')
    s.setReveal(id)
    s.setOpen(cur => ({ ...cur, [id]: true }))
    let target: TrailDecision | null = all.find(d => d.id === id) || null
    if (!target) {
      target = await lookupForJump(id, seq, announce)
      if (!target) return
      const row = target
      s.setPinned(cur => ({ ...cur, [row.id]: row }))
    }
    if (target.is_superseded || isSup(target)) s.setShowSup(true)
    s.pendingJump.current = id
    s.setFlash(id)
    s.setMsg(announce || (hadFilters ? `Filters cleared to show ${id}.` : `Jumped to ${id}.`))
  }
  const loadChain = async (rootId: string) => {
    let map = new Map<string, TrailDecision>(all.map(d => [d.id, d]))
    const found: Record<string, TrailDecision> = {}
    s.setChainLoading(cur => ({ ...cur, [rootId]: true }))
    for (let hop = 0; hop < 10; hop++) {
      const missing = buildSupersessionChains([...map.values()])[rootId]?.missing || []
      const nextId = missing[0]
      if (nextId === undefined) break
      const row = await fetchDecision(nextId, true).catch((error: unknown) => {
        s.setMsg(lookupFailedMsg('prior decision', nextId, lookupFailure(error, nextId)))
        return null
      })
      if (!row) {
        s.setChainFailed(cur => ({ ...cur, [rootId]: true }))
        break
      }
      found[row.id] = row
      map = new Map<string, TrailDecision>([...map, [row.id, row]])
    }
    s.setChainLoading(cur => ({ ...cur, [rootId]: false }))
    if (Object.keys(found).length) s.setPinned(cur => ({ ...cur, ...found }))
  }
  const toggleChain = (id: string) => {
    const next = !(s.chains[id] ?? showSup)
    s.setChains(cur => ({ ...cur, [id]: next }))
    if (next && chainMap[id]?.missing.length) return loadChain(id)
    return null
  }
  const onAppended = (row: TrailDecision | null, target: TrailDecision | null) => {
    s.setModal(null)
    s.resetFilters()
    s.setPreset('key')
    if (row?.id) {
      s.setPinned(cur => ({ ...cur, [row.id]: row }))
      if (target) s.setChains(cur => ({ ...cur, [row.id]: true }))
      s.pendingJump.current = row.id
      s.setFlash(row.id)
      s.setMsg(`Logged ${decisionTitle(row.decision) || 'decision'}`)
    } else {
      s.setMsg('Decision logged')
    }
    host.notify?.({ kind: 'info', message: `Logged ${decisionTitle(row?.decision) || 'decision'}` })
    invalidateKeys(queryClient, [['factonio', 'trail']])
  }

  const alert = trailAlert(query, hasData, () => retryQuery(query, queryClient, queryKey))
  const filterAlert = signalAlert(signalOn, signalQ, () => retryQuery(signalQ, queryClient, signalKey))
  const lookupAlert = jumpAlert(s.jumpError, (jump: TrailJumpError) => jumpTo(jump.id, jump.announce))
  const ledgerLoading = isLedgerLoading(loading, hasData, visible.length, signalOn, signalQ)

  // A row with a ready human Workstream name always shows it; slug-only chips stay behind the filters.
  const rowWsProps = (d: TrailDecision) => {
    const wsLabel = wsLabelOf(d.workstream)
    const wsHuman = wsLabel !== trailWsLabel(d.workstream, ghRepos)
    return { showWs: wsHuman || (!workstream && (!!repo || !!phase || !!q)), wsLabel, wsHuman, wsMode: d.workstream ? modeOf(d.workstream) : null }
  }
  const rowProps = (d: TrailDecision): DecisionRowProps => ({
    ctx,
    d,
    gh: trailGithubRepo(d.repo_slug, ghBySlug),
    importance: trailImportance(d, audit.ids),
    findings: audit.byId.get(d.id) || [],
    open: !!s.open[d.id],
    tab: s.tabs[d.id] || 'fields',
    flash: s.flash === d.id,
    superseded: isSup(d),
    chain: chainMap[d.id] || null,
    chainOpen: s.chains[d.id] ?? showSup,
    chainLoading: !!s.chainLoading[d.id],
    chainFailed: !!s.chainFailed[d.id],
    ...rowWsProps(d),
    onToggle: (id: string) => s.setOpen(cur => ({ ...cur, [id]: !cur[id] })),
    onTab: (id: string, v: string) => s.setTabs(cur => ({ ...cur, [id]: v })),
    onSupersede: (t: TrailDecision) => s.setModal({ target: t }),
    onChain: toggleChain,
    onJump: (id: string) => jumpTo(id),
    rowRef: (el: HTMLLIElement | null) => { s.rowEls.current[d.id] = el },
    chevRef: (el: HTMLButtonElement | null) => { s.chevEls.current[d.id] = el }
  })

  const ledgerState = trailLedgerStateOf(ledgerLoading, hasData, empty, visible.length)
  const chips = ledgerState === 'filtered' ? trailFilterChips(filters, wsLabelOf, modeOf) : []
  const body = ledgerState
    ? <div key="body" className="fc-dh-scroll" {...trailBusyAttrs(ledgerLoading)}>
      <TrailLedger state={ledgerState} visible={visible} shown={shown} limit={limit} total={total} loadedN={loaded.length} allN={all.length} folds={s.folds} reveal={s.reveal} chips={chips} rowProps={rowProps} onFold={(item: TrailFoldItem) => s.setFolds(cur => ({ ...cur, [item.key]: !(cur[item.key] || item.rows.some((r: TrailDecision) => r.id === s.reveal)) }))} onMore={(moreServer: boolean) => {
            s.setShown(shown + 50)
            if (moreServer) s.setLimit(Math.min(DH_MAX_LIMIT, limit + 50))
          }} onClear={s.clearAll} />
    </div>
    : null

  return <section className="fc-sec fc-trail fc-dh" aria-labelledby="fc-trail-h" aria-busy={`${ledgerLoading}`} data-state={trailSectionStateOf(ledgerLoading, isError, hasData, empty, visible.length)} data-preset={preset}>
    <TrailHeader key="head" headingRef={s.headingRef} hasData={hasData} loading={loading} audit={audit} total={total} onLog={() => s.setModal({ target: null })} />
    <TrailAuditBanner key="audit" audit={audit} hasData={hasData} open={s.auditOpen} onToggle={() => s.setAuditOpen(!s.auditOpen)} onShow={(id: string) => jumpTo(id, 'Filters cleared · showing the flagged decision')} />
    {alert}
    {filterAlert}
    {lookupAlert}
    {empty
        ? null
        : <TrailFilterBar key="bar" filters={filters} controlsOff={controlsOff} hasData={hasData} loading={ledgerLoading} counts={{ visible: visible.length + revealedN, routineHidden: scope.routineHidden, supersededHidden, attnN: scope.attnN, scopeN: scope.n, phaseN: (p: string) => scope.phases.get(p) || 0 }} facets={facets} wsOptionLabel={wsOptionLabel} onPreset={onPreset} onQuery={s.onQuery} onFilter={onFilter} onShowSup={s.onShowSup} />}
    {body}
    <p key="live" className="fc-trail-sr" aria-live="polite">{s.msg}</p>
    {modal
        ? <LogDecisionModal key="modal" ctx={ctx} target={modal.target} workstream={workstream || scoped || ''} repoOpts={facets.repoOpts} workstreamOpts={facets.workstreamOpts} onClose={() => s.setModal(null)} onAppended={onAppended} />
        : null}
  </section>
}
