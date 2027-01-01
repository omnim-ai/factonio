// The single live change feed of one plugin instance: a long-poll loop on `GET /v2/events` that invalidates
// only the `/v2` query families its events name, refreshes every `/v2` query on `reset` or a rejected
// cursor, and backs off on network / 5xx errors. Views read its health (`live | paused`) to fall back to
// a 60 s refetch and to show the "Live updates paused · retrying" note.
import type { PluginContext, QueryClient, QueryKey, UseQueryOptions, UseQueryResult } from '@hermes/plugin-sdk'
import type { ChangeEvent, EventsResponse, InboxItemV2, StatusResponse } from '../types/api.generated'
import { useActionExecutor } from './actions'
import { inLane } from './lanes'
import { readLogFor } from './reads'
import { useEffect, useMemo, useQuery, useQueryClient, useState } from './runtime'
import { STATUS_KEY, V2_KEY, getEvents, getStatus, hasCapability, parseV2Error, v2Key } from './v2'

export type FeedHealth =
  | { readonly state: 'live' }
  | { readonly state: 'paused'; readonly retryInMs: number }
  /** No feed: `v2_events` is not advertised (or nothing subscribed yet). */
  | { readonly state: 'off' }

export const LIVE: FeedHealth = { state: 'live' }
export const OFF: FeedHealth = { state: 'off' }

export const EVENTS_WAIT_S = 20
export const EVENTS_TIMEOUT_MS = 30_000
export const BACKOFF_BASE_MS = 1_000
export const BACKOFF_CAP_MS = 30_000
export const BACKOFF_JITTER = 0.2
/** A long-poll that answers at once with nothing keeps the loop at <= 4 requests per minute. */
export const IDLE_MIN_CYCLE_MS = 15_000
/** Idle budget: at most `IDLE_MAX_REQUESTS` request starts in any `IDLE_WINDOW_MS` window. */
export const IDLE_WINDOW_MS = 60_000
export const IDLE_MAX_REQUESTS = 4
/** v2 query refetch interval whenever the feed is not live. */
export const FALLBACK_REFETCH_MS = 60_000

const ENTITY_FAMILY: Readonly<Record<string, string>> = {
  inbox: 'inbox', status: 'status', trail: 'trail', repos: 'repos', policy: 'policy', insights: 'insights',
}

/** The entities the Work index is made of; its own family, for no event names it. */
const WORK_ENTITIES: ReadonlySet<string> = new Set(['workstream', 'inbox', 'trail', 'repos'])

/** The query prefixes one events page invalidates: `reset` or any unknown entity means every `/v2` query. */
export function invalidationKeys(events: readonly ChangeEvent[], reset: boolean): QueryKey[] {
  if (reset) return [V2_KEY]
  const keys = new Map<string, QueryKey>()
  const add = (k: QueryKey) => keys.set(JSON.stringify(k), k)
  for (const e of events) {
    if (e.entity === 'workstream') {
      // `*` (gate snapshot, policy / config change) names every workstream: the prefix matches each detail key.
      add(e.id === '*' || e.id === '' ? v2Key('workstream') : v2Key('workstream', e.id))
      add(v2Key('workstreams'))
    } else if (Object.hasOwn(ENTITY_FAMILY, e.entity)) {
      add(v2Key(ENTITY_FAMILY[e.entity]))
    } else {
      return [V2_KEY]
    }
    if (WORK_ENTITIES.has(e.entity)) add(v2Key('work'))
  }
  return [...keys.values()]
}

/** Delay after `failures` consecutive failures: 1 s doubling to a 30 s cap, then ±20% jitter (`random` in [0, 1)). */
export function backoffMs(failures: number, random: number): number {
  const base = Math.min(BACKOFF_CAP_MS, BACKOFF_BASE_MS * 2 ** Math.max(0, failures))
  return Math.round(base * (1 + (random * 2 - 1) * BACKOFF_JITTER))
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)

const isChangeEvent = (e: unknown): e is ChangeEvent => isRecord(e) && typeof e['entity'] === 'string' && typeof e['id'] === 'string'

/** A well-formed events page; anything else is treated like a failed request (never a hot loop). */
export function isEventsResponse(v: unknown): v is EventsResponse {
  return isRecord(v) && typeof v['cursor'] === 'string' && v['cursor'] !== '' && typeof v['reset'] === 'boolean'
    && Array.isArray(v['events']) && v['events'].every(isChangeEvent)
}

export interface Sleep { readonly promise: Promise<void>; cancel(): void }

export interface FeedDeps {
  readonly rest: PluginContext['rest']
  invalidate(queryKey: QueryKey): void
  sleep(ms: number): Sleep
  now(): number
  random(): number
}

function timerSleep(ms: number): Sleep {
  let done: () => void = () => undefined
  const promise = new Promise<void>(resolve => { done = resolve })
  const timer = setTimeout(done, ms)
  return { promise, cancel: () => { clearTimeout(timer); done() } }
}

type Listener = (health: FeedHealth) => void

export class LiveFeed {
  private readonly listeners = new Set<Listener>()
  private health: FeedHealth = LIVE
  private cursor: string | null = null
  private failures = 0
  private generation = 0
  private running = false
  private disposed = false
  private sleeping: Sleep | null = null
  /** Start times of the last `IDLE_MAX_REQUESTS` requests, oldest first. */
  private readonly starts: number[] = []

  constructor(private readonly deps: FeedDeps) {}

  current(): FeedHealth {
    return this.health
  }

  /** Receive the health now and on every change; the first subscriber starts the loop, the last stops it. */
  subscribe(listener: Listener): () => void {
    const entry: Listener = h => listener(h)
    this.listeners.add(entry)
    entry(this.health)
    if (!this.running && !this.disposed) this.start()
    return () => {
      if (this.listeners.delete(entry) && this.listeners.size === 0) this.stop()
    }
  }

  /** Stop for good (`ctx.onDispose`): no request is issued afterwards. */
  dispose(): void {
    this.disposed = true
    this.listeners.clear()
    this.stop()
  }

  private start(): void {
    this.running = true
    const generation = ++this.generation
    void this.loop(generation)
  }

  private stop(): void {
    this.running = false
    this.generation++
    this.sleeping?.cancel()
    this.sleeping = null
  }

  private alive(generation: number): boolean {
    return this.running && generation === this.generation
  }

  private setHealth(next: FeedHealth): void {
    if (next.state !== 'paused' && next.state === this.health.state) return
    this.health = next
    for (const l of [...this.listeners]) l(next)
  }

  private async loop(generation: number): Promise<void> {
    while (this.alive(generation)) {
      const delay = await this.cycle(generation)
      if (delay > 0 && this.alive(generation)) {
        this.sleeping = this.deps.sleep(delay)
        await this.sleeping.promise
      }
    }
  }

  /** One request; resolves to the pause before the next one. */
  private async cycle(generation: number): Promise<number> {
    const since = this.cursor
    const started = this.deps.now()
    this.starts.push(started)
    if (this.starts.length > IDLE_MAX_REQUESTS) this.starts.shift()
    try {
      const page: unknown = since === null
        ? await getEvents(this.deps)
        : await getEvents(this.deps, { since, wait: EVENTS_WAIT_S }, { timeoutMs: EVENTS_TIMEOUT_MS })
      return this.alive(generation) ? this.onPage(page, since !== null, started) : 0
    } catch (err) {
      return this.alive(generation) ? this.onError(err, since !== null, started) : 0
    }
  }

  private idleRest(started: number): number {
    return Math.max(0, IDLE_MIN_CYCLE_MS - (this.deps.now() - started))
  }

  /** After a quiet long poll: >= 15 s per cycle and never more than 4 request starts in any 60 s window. */
  private quietRest(started: number): number {
    const oldest = this.starts.length === IDLE_MAX_REQUESTS ? this.starts[0] : undefined
    const windowRest = oldest === undefined ? 0 : oldest + IDLE_WINDOW_MS - this.deps.now()
    return Math.max(this.idleRest(started), windowRest)
  }

  private onPage(page: unknown, longPoll: boolean, started: number): number {
    if (!isEventsResponse(page)) return this.onError(new Error('malformed GET /v2/events page'), longPoll, started)
    this.cursor = page.cursor
    this.failures = 0
    this.setHealth(LIVE)
    for (const key of invalidationKeys(page.events, page.reset)) this.deps.invalidate(key)
    // The cursor bootstrap (no `since`) is followed at once by the first long poll: listening starts on load.
    const quiet = longPoll && page.events.length === 0 && !page.reset
    return quiet ? this.quietRest(started) : 0
  }

  private onError(err: unknown, longPoll: boolean, started: number): number {
    if (longPoll && parseV2Error(err).status === 422) {
      // The cursor is no longer valid: start over and refresh everything.
      this.cursor = null
      this.deps.invalidate(V2_KEY)
      return this.idleRest(started)
    }
    const delay = backoffMs(this.failures, this.deps.random())
    this.failures++
    this.setHealth({ state: 'paused', retryInMs: delay })
    return delay
  }
}

const feeds = new WeakMap<object, LiveFeed>()

/** The one feed of this `register(ctx)`, created by its first subscriber and disposed with the plugin. */
export function liveFeedFor(ctx: PluginContext, client: QueryClient): LiveFeed {
  const existing = feeds.get(ctx)
  if (existing !== undefined) return existing
  const feed = new LiveFeed({
    rest: (path, opts) => ctx.rest(path, opts),
    invalidate: queryKey => { client.invalidateQueries({ queryKey }).catch(() => undefined) },
    sleep: timerSleep,
    now: () => Date.now(),
    random: () => Math.random(),
  })
  feeds.set(ctx, feed)
  ctx.onDispose(() => feed.dispose())
  return feed
}

/** Refetch interval of a `/v2` query: none while the feed is live, 60 s otherwise. */
export const pollInterval = (health: FeedHealth): number | false => (health.state === 'live' ? false : FALLBACK_REFETCH_MS)

/** The shared `GET /status` query (its last good read kept, `useKept`) plus the feed health; subscribing starts the feed
 * when `v2_events` is advertised. */
export function useStatusQuery(ctx: PluginContext): { status: UseQueryResult<StatusResponse & { warning?: string }>; health: FeedHealth } {
  const client = useQueryClient()
  const [health, setHealth] = useState<FeedHealth>(OFF)
  const status = useStatusCount(ctx, useKept(useQuery<StatusResponse>({
    queryKey: STATUS_KEY, queryFn: () => readLogFor(ctx).track(STATUS_KEY, () => getStatus(ctx)), refetchInterval: pollInterval(health),
  })))
  const enabled = hasCapability(status.data, 'v2_events')
  // Get-or-create is idempotent per ctx, so this survives an unstable query-client identity across renders.
  const feed = enabled ? liveFeedFor(ctx, client) : null
  useEffect(() => {
    if (feed === null) return undefined
    const unsubscribe = feed.subscribe(setHealth)
    return () => {
      unsubscribe()
      setHealth(OFF)
    }
  }, [feed])
  return { status, health: enabled ? health : OFF }
}

const isInbox = (d: unknown): d is { summary: { need_you_count: number; outside_need_you_count?: number | null }; items: InboxItemV2[] } =>
  isRecord(d) && isRecord(d['summary']) && typeof d['summary']['need_you_count'] === 'number' && Array.isArray(d['items'])

/** `count` without `spent` asks; never below zero. */
const less = (count: number, spent: number): number => Math.max(0, count - spent)

/** `query` with `data` counted without the asks recorded here that the served answer still includes. */
function useCounted<T>(query: UseQueryResult<T>, spent: number, counted: (data: T & {}, spent: number) => T): UseQueryResult<T> {
  const { data } = query
  const shown = useMemo(() => (spent === 0 || data === undefined || data === null ? data : counted(data, spent)), [data, spent, counted])
  return shown === data ? query : { ...query, data: shown }
}

const countStatus = (d: StatusResponse, spent: number): StatusResponse =>
  (d.attention == null ? d : { ...d, attention: { ...d.attention, need_you_count: less(d.attention.need_you_count, spent) } })

const useStatusCount = (ctx: PluginContext, query: UseQueryResult<StatusResponse>): UseQueryResult<StatusResponse> =>
  useCounted(query, useActionExecutor(ctx).countedInStatus(), countStatus)

const countInbox = <T,>(d: T & {}, spent: number): T =>
  (isInbox(d) ? { ...d, summary: { ...d.summary, need_you_count: less(d.summary.need_you_count, spent) } } : d)

const countOutside = <T,>(d: T & {}, spent: number): T =>
  (isInbox(d) && typeof d.summary.outside_need_you_count === 'number'
    ? { ...d, summary: { ...d.summary, outside_need_you_count: less(d.summary.outside_need_you_count, spent) } } : d)

/** The needs-you items of an inbox answer whose ask is recorded here: still listed with their receipt, no longer counted. */
const spentIn = (executor: ReturnType<typeof useActionExecutor>, data: unknown): number =>
  (isInbox(data) ? inLane(data.items, 'needs_you').length - executor.pending(data.items).length : 0)

/** Keep a list's membership and order, but never show an older question on the same row.
 * Only the global list can say the row is gone. A chat's list only speaks for rows it includes. */
function currentQuestions<T>(reads: ReturnType<typeof readLogFor>['inboxes'], data: T): T {
  if (!isInbox(data)) return data
  const lists = reads.flatMap(({ data: box, scope }) => isInbox(box) ? [{ scope, byId: new Map(box.items.map(i => [i.id, i])) }] : [])
  if (!lists.length) return data
  const items = data.items.flatMap(row => {
    if (!row.actions?.some(a => a.kind === 'decide')) return [row]
    for (const list of lists) {
      const current = list.byId.get(row.id)
      if (current) return [current.in_session === row.in_session ? current : { ...current, in_session: row.in_session }]
      if (list.scope === 'global') return []
    }
    return [row]
  })
  if (items.length === data.items.length && items.every((i, index) => i === data.items[index])) return data
  const removed = inLane(data.items, 'needs_you').length - inLane(items, 'needs_you').length
  return countInbox({ ...data, items }, removed)
}

/** A `/v2` query kept fresh by the feed: `paused` means show cached content with the paused note. */
export function useV2Query<T>(ctx: PluginContext, opts: Omit<UseQueryOptions<T>, 'refetchInterval'>): { query: UseQueryResult<T>; paused: boolean } {
  const { health } = useStatusQuery(ctx)
  const executor = useActionExecutor(ctx)
  const { queryKey, queryFn } = opts
  const raw = useQuery<T>({ ...opts, queryFn: context => readLogFor(ctx).track(queryKey, () => queryFn(context)), refetchInterval: pollInterval(health) })
  const key = JSON.stringify(queryKey)
  const log = readLogFor(ctx)
  useEffect(() => { log.shown(key, raw.data) }, [log, key, raw.data])
  const data = useMemo(() => currentQuestions(log.inboxes, raw.data), [log.inboxes, raw.data])
  const query = data === raw.data ? raw : { ...raw, data }
  const outside = isInbox(data) ? executor.countedOutside(queryKey, data.items) : 0
  return { query: useCounted(useCounted(query, spentIn(executor, data), countInbox), outside, countOutside), paused: health.state === 'paused' }
}

/** The status read and a `/v2` query sent only while the backend advertises `capability` (`enabled`). */
export function useCapabilityQuery<T>(ctx: PluginContext, capability: string, opts: Omit<UseQueryOptions<T>, 'refetchInterval' | 'enabled'>) {
  const { status } = useStatusQuery(ctx)
  const enabled = hasCapability(status.data, capability)
  return { status, enabled, ...useV2Query<T>(ctx, { ...opts, enabled }) }
}

/**
 * `query` with its last good data while a refresh loads or fails: a host that drops cached data on invalidation still
 * shows the last good read (with the refresh's error, if any) instead of a blank surface.
 */
export function useKept<T>(query: UseQueryResult<T>): UseQueryResult<T> {
  const [last, setLast] = useState<{ readonly data: T; readonly at: number } | null>(null)
  const { data, dataUpdatedAt: at } = query
  useEffect(() => { if (data !== undefined) setLast({ data, at }) }, [data, at])
  return data !== undefined || last === null ? query : { ...query, data: last.data, dataUpdatedAt: last.at }
}
