// The typed `/v2` client: one fetch wrapper per documented route (`types/api.generated.ts` shapes), the one
// error parser for both rejection shapes, the documented-query-parameter allowlists, the `GET /status`
// capability gate, the session taxonomy cache and the throttled `POST /v2/refresh`.
import type { PluginContext, PluginRestOptions, QueryKey } from '@hermes/plugin-sdk'
import type {
  EventsResponse, EvidenceDraftResponse, InboxItemV2, InboxResponse, InsightsContributorResponse, InsightsDetailResponse, InsightsPerformanceResponse, InsightsResponse, InterventionDetailResponse, InterventionMessageV2, LedgerResponse, PolicyResponse, RepoDetailV2, RepoHarnessV2, ReposResponse,
  ResourceConfirmRequest, ResourcePreviewRequest, ResourceReplacementResponse, ResourcesResponse,
  StatusResponse, TaxonomyResponse, TrailDecisionResponseV2, V2RefreshResponse, WorkActiveResponse, WorkAllResponse, WorkDoneReviewResponse, WorkstreamDetailResponse, WorkstreamListResponse,
} from '../types/api.generated'

// --- query keys --------------------------------------------------------------------------------

/** Every `/v2` query lives under this prefix; a feed `reset` (or a successful action) invalidates it whole. */
export const V2_KEY: QueryKey = ['factonio', 'v2']

export const v2Key = (...parts: readonly unknown[]): QueryKey => [...V2_KEY, ...parts]

export const STATUS_KEY = v2Key('status')

// --- errors ------------------------------------------------------------------------------------

/** A failed request: `status` is null for a network failure (the request never got an HTTP answer). */
export interface V2ClientError {
  readonly status: number | null
  readonly code: string
  readonly message: string
}

const STATUS_CODES: Readonly<Record<number, string>> = { 403: 'forbidden', 404: 'not_found', 409: 'conflict', 422: 'invalid_request', 503: 'store_unavailable' }

const statusCode = (status: number): string => STATUS_CODES[status] ?? (status >= 500 ? 'server_error' : 'http_error')

const NETWORK: V2ClientError = { status: null, code: 'network', message: 'Factonio could not be reached. Check that Hermes is running.' }

export const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

const nonBlank = (v: unknown): v is string => typeof v === 'string' && v.trim() !== ''

const isHttpStatus = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 100 && v <= 599

function parseJson(text: string): unknown {
  try { return JSON.parse(text) } catch { return undefined }
}

/** `{status, code, message}` from one HTTP status and its (already decoded) body. */
function fromBody(status: number, body: unknown): V2ClientError {
  const detail = isRecord(body) ? body['detail'] : undefined
  // A `/v2` envelope carries `message`; a v1 dict detail (e.g. the countersign 409) only `error`.
  const message = isRecord(detail) ? [detail['message'], detail['error']].find(nonBlank) : undefined
  if (isRecord(detail) && message !== undefined) {
    return { status, code: nonBlank(detail['code']) ? detail['code'] : statusCode(status), message }
  }
  // A v1 route answers `{detail: "<text>"}`.
  if (nonBlank(detail)) return { status, code: statusCode(status), message: detail }
  return { status, code: statusCode(status), message: `Factonio answered HTTP ${status}.` }
}

const HOST_MESSAGE_RE = /^(\d{3}):\s?([\s\S]*)$/
/** Electron's prefix on an error rethrown across IPC, as the Desktop renderer strips it before matching. */
const IPC_PREFIX_RE = /^Error invoking remote method '[^']+': (?:Error:\s*)?/

/** The HTTP answer in a rejected request, its body decoded; null when there was none. */
interface Reply { readonly status: number; readonly body: unknown }

/**
 * The one parser for a rejected request: the host `ctx.rest` `Error` (a `"<status>: <body>"` message, and
 * `.statusCode` only where it isn't lost across Desktop IPC) and the `{status, body}` rejection of the capture
 * and Bun render harnesses. Anything without an HTTP status is a network failure (`status: null`).
 */
export function parseV2Error(err: unknown): V2ClientError {
  const reply = replyOf(err)
  return reply === null ? NETWORK : fromBody(reply.status, reply.body)
}

/** Whether a rejected request carries Factonio's own refusal, a `/v2` envelope with both `code` and `message`. A status
 * alone does not show who answered: `parseV2Error` names a code for every status. */
export function isV2Refusal(err: unknown): boolean {
  const body = replyOf(err)?.body
  const detail = isRecord(body) ? body['detail'] : undefined
  return isRecord(detail) && nonBlank(detail['code']) && nonBlank(detail['message'])
}

function replyOf(err: unknown): Reply | null {
  if (!isRecord(err)) return null
  return isHttpStatus(err['status']) ? harnessReply(err['status'], err['body']) : hostReply(err)
}

/** `{status, body}`: `body` is the decoded JSON (or its text). */
function harnessReply(status: number, raw: unknown): Reply {
  const body = typeof raw === 'string' ? parseJson(raw) ?? raw : raw
  return { status, body: isRecord(body) ? body : { detail: body } }
}

/**
 * The host `Error`. In the Desktop, Electron sends only `error.toString()` across IPC, so `.statusCode` never
 * arrives and the status comes from the `"<status>: <body text>"` message after the IPC prefix. With neither, there
 * was no HTTP answer.
 */
function hostReply(err: Record<string, unknown>): Reply | null {
  const match = typeof err['message'] === 'string' ? HOST_MESSAGE_RE.exec(err['message'].replace(IPC_PREFIX_RE, '')) : null
  const fromMessage = match ? Number(match[1]) : null
  const status = isHttpStatus(err['statusCode']) ? err['statusCode'] : fromMessage
  return isHttpStatus(status) ? { status, body: match ? parseJson(match[2] ?? '') : undefined } : null
}

// --- documented query parameters -----------------------------------------------------------------

/** `focus_session` (global scope only): the server marks each row's `in_session` for that chat. */
export interface WorkstreamsQuery { scope?: 'global' | 'session'; session_id?: string; focus_session?: string; limit?: number; before?: string; status?: string; repo?: string }
/** `q`: 1 to 200 characters once trimmed; `tz`: an IANA name; `before`: a served `next_cursor`, with the same filters. */
export interface WorkAllQuery { repo?: string; status?: string; q?: string; tz?: string; limit?: number; before?: string }
export interface InboxQuery { scope?: 'global' | 'session'; session_id?: string; focus_session?: string }
/** Served cursors only: `prior_before` a `prior_next`, `decisions_before` a `decisions_next` (with the same `prior_before`). */
export interface InboxItemQuery { prior_before?: string | null; decisions_before?: string | null }
/** `unit` (with `workstream`): only that unit's rows. */
export interface TrailQuery { limit?: number; before?: string; preset?: string; since?: string; until?: string; repo?: string; repo_scope?: string; workstream?: string; unit?: string; q?: string }
/** `performance=1` (`v2_insights_performance`) adds `performance`, narrowed by the worker `phase` / `route`; `day` with `24h`. */
export interface InsightsQuery { range?: '24h' | '7d' | '30d' | 'all'; repo?: string; performance?: '1'; day?: string; phase?: string; route?: string }
/** `GET /v2/insights/detail` (`v2_insights_detail`): the summary scope (no `performance`), its served `snapshot`, one
 * metric and bucket start, then a served `cursor` (a later contributor page) or a contributor `key` (never both). */
export interface InsightsDetailQuery extends Omit<InsightsQuery, 'performance'> { snapshot: string; metric: string; start_ms: number; cursor?: string; key?: string }
export interface EventsQuery { since?: string; wait?: number }

/** The only query parameters each `/v2` route documents; anything else is dropped before the request. */
export const QUERY_PARAMS = {
  events: ['since', 'wait'],
  workstreams: ['scope', 'session_id', 'focus_session', 'limit', 'before', 'status', 'repo'],
  workActive: ['repo'],
  workDoneReview: ['repo'],
  workAll: ['repo', 'status', 'q', 'tz', 'limit', 'before'],
  inbox: ['scope', 'session_id', 'focus_session'],
  inboxItem: ['prior_before', 'decisions_before'],
  trail: ['limit', 'before', 'preset', 'since', 'until', 'repo', 'repo_scope', 'workstream', 'unit', 'q'],
  insights: ['range', 'repo', 'performance', 'day', 'phase', 'route'],
  insightsDetail: ['range', 'repo', 'day', 'phase', 'route', 'snapshot', 'metric', 'start_ms', 'cursor', 'key'],
} as const satisfies Record<string, readonly string[]>

const paramValue = (v: unknown): string | null => {
  if (typeof v === 'number') return Number.isSafeInteger(v) && v >= 0 ? String(v) : null
  return nonBlank(v) ? v : null
}

/** `path` plus the allowlisted, non-blank parameters of `query` in allowlist order. */
export function withQuery(path: string, allowed: readonly string[], query: object | undefined): string {
  const params = new URLSearchParams()
  const rec = (query ?? {}) as Record<string, unknown>
  for (const key of allowed) {
    const v = Object.hasOwn(rec, key) ? paramValue(rec[key]) : null
    if (v !== null) params.set(key, v)
  }
  const qs = params.toString()
  return qs ? `${path}?${qs}` : path
}

const seg = (s: string) => encodeURIComponent(s)

// --- typed fetch wrappers ------------------------------------------------------------------------

type Rest = Pick<PluginContext, 'rest'>

export const getStatus = (ctx: Rest) => ctx.rest<StatusResponse>('/status')
export const getTaxonomy = (ctx: Rest) => ctx.rest<TaxonomyResponse>('/v2/meta/taxonomy')
export const getEvents = (ctx: Rest, query?: EventsQuery, opts?: PluginRestOptions) =>
  ctx.rest<EventsResponse>(withQuery('/v2/events', QUERY_PARAMS.events, query), opts)
export const getWorkstreams = (ctx: Rest, query?: WorkstreamsQuery) =>
  ctx.rest<WorkstreamListResponse>(withQuery('/v2/workstreams', QUERY_PARAMS.workstreams, query))
export const getWorkActive = (ctx: Rest, query?: { repo?: string }) => ctx.rest<WorkActiveResponse>(withQuery('/v2/work/active', QUERY_PARAMS.workActive, query))
export const getWorkDoneReview = (ctx: Rest, query?: { repo?: string }) => ctx.rest<WorkDoneReviewResponse>(withQuery('/v2/work/done-review', QUERY_PARAMS.workDoneReview, query))
export const getWorkAll = (ctx: Rest, query?: WorkAllQuery) => ctx.rest<WorkAllResponse>(withQuery('/v2/work/all', QUERY_PARAMS.workAll, query))
export const getWorkstream = (ctx: Rest, workstream: string, opts?: PluginRestOptions) =>
  ctx.rest<WorkstreamDetailResponse>(`/v2/workstreams/${seg(workstream)}`, opts)
export const getQuestion = (ctx: Rest, id: string) => ctx.rest<InboxItemV2>(`/v2/questions/${seg(id)}`)
export const getInbox = (ctx: Rest, query?: InboxQuery) => ctx.rest<InboxResponse>(withQuery('/v2/inbox', QUERY_PARAMS.inbox, query))
/** `GET /v2/inbox/{item_id}` (`v2_interventions`): one item's worker message, comments, attempts, earlier blocks, ids. */
export const getInboxItem = (ctx: Rest, itemId: string, query?: InboxItemQuery) =>
  ctx.rest<InterventionDetailResponse>(withQuery(`/v2/inbox/${seg(itemId)}`, QUERY_PARAMS.inboxItem, query))
    .then(d => (isRecord(d) ? { ...d, message: messageOf(d['message']) } : d))

/** A served detail `message`, narrowed: one whose `text` is not a string is no message (never a throw). */
export function messageOf(raw: unknown): InterventionMessageV2 | null {
  if (!isRecord(raw) || typeof raw['text'] !== 'string') return null
  const lines = raw['withheld_lines']
  const at = raw['created_ms']
  return {
    text: raw['text'], truncated: raw['truncated'] === true,
    withheld_lines: typeof lines === 'number' && Number.isSafeInteger(lines) && lines > 0 ? lines : 0,
    author: typeof raw['author'] === 'string' ? raw['author'] : null,
    created_ms: typeof at === 'number' && Number.isFinite(at) ? at : null,
  }
}
export const getTrail = (ctx: Rest, query?: TrailQuery) => ctx.rest<LedgerResponse>(withQuery('/v2/trail', QUERY_PARAMS.trail, query))
export const postTrailDecision = (ctx: Rest, body: Record<string, unknown>) =>
  ctx.rest<TrailDecisionResponseV2>('/v2/trail/decisions', { method: 'POST', body })
/** Read-only: an editable evidence draft for a flagged row; it records nothing. */
export const postEvidenceDraft = (ctx: Rest, decisionId: string) =>
  ctx.rest<EvidenceDraftResponse>('/v2/trail/evidence-draft', { method: 'POST', body: { decision_id: decisionId } })
/** `GET /workstreams/{ws}/report` (v1 route, no capability): an investigation's barrier-scrubbed `investigation.md`. */
export interface ReportResponse {
  readonly exists: boolean
  readonly content: string | null
  readonly updated_at: string | null
  readonly truncated: boolean
  readonly redacted: boolean
}
export const getReport = (ctx: Rest, workstream: string) => ctx.rest<ReportResponse>(`/workstreams/${seg(workstream)}/report`)
export const getRepos = (ctx: Rest) => ctx.rest<ReposResponse>('/v2/repos')
export const getRepo = (ctx: Rest, slug: string) => ctx.rest<RepoDetailV2>(`/v2/repos/${seg(slug)}`)
export const getRepoHarness = (ctx: Rest, slug: string) => ctx.rest<RepoHarnessV2>(`/v2/repos/${seg(slug)}/harness`)
export const getPolicy = (ctx: Rest) => ctx.rest<PolicyResponse>('/v2/policy')
/** Both resource requests are bounded: a hung read never stops the refresh schedule, a hung write never locks the editor. */
const RESOURCE_TIMEOUT_MS = 30_000
export const getResources = (ctx: Rest) => ctx.rest<ResourcesResponse>('/v2/resources', { timeoutMs: RESOURCE_TIMEOUT_MS })
/** The whole-list replacement: a preview (`confirmed: false`), or the save of exactly the previewed terms. */
export const putResources = (ctx: Rest, body: ResourcePreviewRequest | ResourceConfirmRequest) =>
  ctx.rest<ResourceReplacementResponse>('/v2/resources', { method: 'PUT', body, timeoutMs: RESOURCE_TIMEOUT_MS })
export const getInsights = (ctx: Rest, query?: InsightsQuery) => ctx.rest<InsightsResponse | InsightsPerformanceResponse>(withQuery('/v2/insights', QUERY_PARAMS.insights, query))
/** One bucket's comparison and contributor page (`cursor`), or with `key` that one contributor. */
export const getInsightsDetail = (ctx: Rest, query: InsightsDetailQuery) =>
  ctx.rest<InsightsDetailResponse | InsightsContributorResponse>(withQuery('/v2/insights/detail', QUERY_PARAMS.insightsDetail, query))
/** `{}` (app open) or `{workstream}`; the route rejects an empty or `null` body. */
export const postRefresh = (ctx: Rest, workstream?: string) =>
  ctx.rest<V2RefreshResponse>('/v2/refresh', { method: 'POST', body: workstream === undefined ? {} : { workstream } })

// --- capability gate -----------------------------------------------------------------------------

/** True only when a loaded `GET /status` advertises `capability` (an older backend never does). */
export function hasCapability(status: Pick<StatusResponse, 'capabilities'> | null | undefined, capability: string): boolean {
  const caps = status?.capabilities
  return Array.isArray(caps) && caps.includes(capability)
}

/** The `required` capabilities a loaded `GET /status` does not advertise, in order. */
export const missingCapabilities = (status: Pick<StatusResponse, 'capabilities'> | null | undefined, required: readonly string[]): string[] =>
  required.filter(c => !hasCapability(status, c))

// --- taxonomy cache --------------------------------------------------------------------------------

const taxonomies = new WeakMap<object, Promise<TaxonomyResponse>>()

/** `GET /v2/meta/taxonomy` once per plugin session; a failed fetch is forgotten so a retry refetches. */
export function taxonomyOnce(ctx: Rest): Promise<TaxonomyResponse> {
  const cached = taxonomies.get(ctx)
  if (cached !== undefined) return cached
  // `Promise.resolve`: a harness `rest` may answer synchronously; the cache always holds a promise.
  const p = Promise.resolve(getTaxonomy(ctx))
  taxonomies.set(ctx, p)
  p.catch(() => { if (taxonomies.get(ctx) === p) taxonomies.delete(ctx) })
  return p
}

export type TaxonomyGroup = 'decision_types' | 'results' | 'categories' | 'stages' | 'workstream_statuses' | 'inbox_kinds' | 'merge_states' | 'intervention_types' | 'phases' | 'card_phases'

/** Readable stage, check and Merge Gate names for a taxonomy that is loading, unavailable or omits an entry. */
const FALLBACK_LABELS: Readonly<Partial<Record<TaxonomyGroup, Readonly<Record<string, string>>>>> = {
  stages: { define_design: 'Define/Design', build: 'Build', mechanical_verification: 'Mechanical Verification', ai_verification: 'AI Verification', merge_gate: 'Merge Gate' },
  merge_states: { not_started: 'Not started', checking: 'Checking', held: 'Held', ready: 'Ready to merge', merged: 'Merged' },
  card_phases: { define: 'Define', design: 'Design', build: 'Build', 'verify-code': 'Code Check', 'verify-behavior': 'Behavior Check', 'verify-formal': 'Formal Check', 'verify-specialist': 'Specialist review', assess: 'Retry assessment' },
  results: { pass: 'Pass', reject: 'Reject', fail: 'Fail', inconclusive: 'Inconclusive', pending: 'Pending' },
}

function fallbackLabel(group: TaxonomyGroup, code: string): string {
  const names = FALLBACK_LABELS[group]
  return names !== undefined && Object.hasOwn(names, code) ? names[code] ?? code : code
}

/** The served label of `code` in `group`, else its `FALLBACK_LABELS` name; any other code renders raw. */
export function taxonomyLabel(taxonomy: TaxonomyResponse | null | undefined, group: TaxonomyGroup, code: string): string {
  const entries: readonly { code: string; label: string }[] = taxonomy?.[group] ?? []
  return entries.find(e => e.code === code)?.label ?? fallbackLabel(group, code)
}

// --- throttled POST /v2/refresh ------------------------------------------------------------------

export const REFRESH_WORKSTREAM_MS = 60_000

interface RefreshState { globalAt: number; last: Map<string, number> }

const refreshes = new WeakMap<object, RefreshState>()

function refreshState(ctx: Rest): RefreshState {
  let s = refreshes.get(ctx)
  if (s === undefined) {
    s = { globalAt: 0, last: new Map() }
    refreshes.set(ctx, s)
  }
  return s
}

const quietly = (p: Promise<unknown>) => { p.catch(() => undefined) }

/** `POST /v2/refresh {}` at most once per 60 s, only when `v2_refresh` is advertised. */
export function refreshAll(ctx: Rest, status: Pick<StatusResponse, 'capabilities'> | null | undefined, nowMs: number = Date.now()): boolean {
  const s = refreshState(ctx)
  if (nowMs < s.globalAt + REFRESH_WORKSTREAM_MS || !hasCapability(status, 'v2_refresh')) return false
  s.globalAt = nowMs
  quietly(postRefresh(ctx))
  return true
}

/** `POST /v2/refresh {workstream}` at most once per 60 s per workstream, only when `v2_refresh` is advertised. */
export function refreshWorkstream(ctx: Rest, status: Pick<StatusResponse, 'capabilities'> | null | undefined, workstream: string, nowMs: number = Date.now()): boolean {
  const sent = requestWorkstreamRefresh(ctx, status, workstream, nowMs)
  if (sent !== null) quietly(sent)
  return sent !== null
}

/** `refreshWorkstream`'s request itself (its reply or rejection), sharing its throttle; null when nothing was sent. */
export function requestWorkstreamRefresh(ctx: Rest, status: Pick<StatusResponse, 'capabilities'> | null | undefined, workstream: string, nowMs: number = Date.now()): Promise<V2RefreshResponse> | null {
  if (!nonBlank(workstream) || !hasCapability(status, 'v2_refresh')) return null
  if (nowMs < workstreamRefreshAt(ctx, workstream)) return null
  refreshState(ctx).last.set(workstream, nowMs)
  return new Promise<V2RefreshResponse>(resolve => { resolve(postRefresh(ctx, workstream)) })
}

/** When the throttle next accepts `POST /v2/refresh {workstream}` (epoch ms; 0: now). */
export function workstreamRefreshAt(ctx: Rest, workstream: string): number {
  const last = refreshState(ctx).last.get(workstream)
  return last === undefined ? 0 : last + REFRESH_WORKSTREAM_MS
}
