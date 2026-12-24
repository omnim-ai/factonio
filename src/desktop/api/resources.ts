// The one live reading of the host's resource pools (`GET /v2/resources`) of a plugin context, shared by the Resources
// tab and the Shared Resources editor. Tickets emit no `/v2/events`, so one schedule reads while a surface is mounted
// and the document is visible: one request at a time, `RESOURCE_POLL_MS` after a success, backed off after failures.
// A failed read keeps the last good reading beside its error; only a newer successful read clears that error.
import type { PluginContext } from '@hermes/plugin-sdk'
import type { ResourcesResponse } from '../types/api.generated'
import { visible } from './ciRefresh'
import { backoffMs } from './live'
import { Emitter, storeFor, useSubscribed } from './locks'
import { useEffect } from './runtime'
import { getResources, parseV2Error } from './v2'
import type { V2ClientError } from './v2'

export const RESOURCE_POLL_MS = 5_000

/** One good reading; `seq` orders readings by when their request started. */
export interface ResourceReading { readonly data: ResourcesResponse; readonly seq: number }

/** An answer that is not the documented shape: a failure, never an empty list. */
export const UNREADABLE: V2ClientError = { status: 200, code: 'unreadable', message: 'Factonio returned a resource list this Desktop cannot read.' }

/** Why a read failed; a missing route is an older server, not a transient fault. */
export const readFailure = (error: V2ClientError): string =>
  (error.status === 404 ? 'This server does not support Resources. Update Factonio to see host pools.' : error.message)

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const listOf = (v: unknown, ok: (item: Record<string, unknown>) => boolean): boolean => Array.isArray(v) && v.every(i => isRecord(i) && ok(i))
const hasSlots = (r: Record<string, unknown>) => typeof r['slots'] === 'number'
const isWaiter = (w: Record<string, unknown>) => hasSlots(w) && typeof w['reason'] === 'string'

/** A list of `{name, capacity}` pools; other fields are ignored. */
export const isPoolList = (v: unknown): boolean => listOf(v, p => typeof p['name'] === 'string' && Number.isSafeInteger(p['capacity']))

/** A reading this client can render; unknown extra fields and reasons are fine. */
function isResources(v: unknown): v is ResourcesResponse {
  return isRecord(v) && typeof v['revision'] === 'string' && v['revision'] !== '' && isPoolList(v['resources'])
    && typeof v['name_hint'] === 'string' && typeof v['capacity_hint'] === 'string'
    && listOf(v['resources'], p => typeof p['in_use'] === 'number' && listOf(p['holders'], hasSlots) && listOf(p['waiting'], isWaiter))
}

const visibilityTarget = (): Partial<Document> | undefined => (globalThis as { document?: Partial<Document> }).document

export class ResourceFeed extends Emitter {
  reading: ResourceReading | null = null
  error: V2ClientError | null = null
  /** What a screen reader hears of a requested refresh or a recovery; an ordinary poll says nothing. */
  announce = ''
  /** How many refreshes were requested by hand. */
  refreshes = 0
  private seq = 0
  /** Only a reading of a request started at or after this one counts as current (`supersede`). */
  private floor = 0
  private watchers = 0
  private inFlight = false
  private manual = false
  private failures = 0
  private disposed = false
  private timer: ReturnType<typeof setTimeout> | null = null
  private readonly onVisibility = () => { if (this.active()) void this.read(); else this.sleep(null) }

  constructor(private readonly ctx: PluginContext) { super() }

  /** The last read succeeded and nothing since requires a newer one. */
  get healthy(): boolean { return this.error === null && this.reading !== null && this.reading.seq >= this.floor }

  /** Keep the reading fresh until the returned release; the first watcher reads at once, the last stops the schedule. */
  watch(): () => void {
    if (this.watchers++ === 0) {
      visibilityTarget()?.addEventListener?.('visibilitychange', this.onVisibility)
      this.supersede()
    }
    let held = true
    return () => {
      if (!held) return
      held = false
      if (--this.watchers > 0) return
      visibilityTarget()?.removeEventListener?.('visibilitychange', this.onVisibility)
      this.sleep(null)
    }
  }

  /** The Refresh and Retry controls: read now, or share the read in flight. */
  refresh(): void {
    this.manual = true
    this.refreshes++
    this.announce = 'Refreshing…'
    this.emit()
    void this.read()
  }

  /** Require (and start) a read that begins after now: an answer already on its way may predate a change. Returns the
   * first `seq` that satisfies it. */
  supersede(): number {
    this.floor = this.seq + 1
    this.emit()
    void this.read()
    return this.floor
  }

  dispose(): void {
    this.disposed = true
    this.sleep(null)
  }

  private active(): boolean { return this.watchers > 0 && !this.disposed && visible() }

  /** Replace the pending timer: the next read in `ms`, or none. */
  private sleep(ms: number | null): void {
    if (this.timer !== null) clearTimeout(this.timer)
    this.timer = ms === null ? null : setTimeout(() => { void this.read() }, ms)
  }

  private async read(): Promise<void> {
    if (this.inFlight || !this.active()) return
    this.sleep(null)
    this.inFlight = true
    const seq = ++this.seq
    let data: unknown
    let error: V2ClientError | null = null
    try { data = await getResources(this.ctx) } catch (err) { error = parseV2Error(err) }
    this.inFlight = false
    if (this.disposed) return
    if (seq < this.floor) { void this.read(); return }
    if (error === null && isResources(data)) this.succeed({ data, seq })
    else this.fail(error ?? UNREADABLE)
    this.manual = false
    this.emit()
  }

  private succeed(reading: ResourceReading): void {
    if (this.manual || this.error !== null) this.announce = 'Resources refreshed.'
    this.reading = reading
    this.error = null
    this.failures = 0
    if (this.active()) this.sleep(RESOURCE_POLL_MS)
  }

  private fail(error: V2ClientError): void {
    this.announce = this.manual ? 'Refresh failed.' : ''
    this.error = error
    if (this.active()) this.sleep(Math.max(RESOURCE_POLL_MS, backoffMs(this.failures++, Math.random())))
  }
}

const feeds = new WeakMap<object, Map<string, ResourceFeed>>()

/** The one feed of this `register(ctx)`, disposed with the plugin. */
export const resourceFeedFor = (ctx: PluginContext): ResourceFeed => storeFor(feeds, ctx, 'resources', () => {
  const feed = new ResourceFeed(ctx)
  ctx.onDispose(() => feed.dispose())
  return feed
})

/** The feed, re-rendering the caller on every change; it reads only while `supported` (the served capability). */
export function useResourceFeed(ctx: PluginContext, supported: boolean): ResourceFeed {
  const feed = useSubscribed(resourceFeedFor(ctx))
  useEffect(() => (supported ? feed.watch() : undefined), [feed, supported])
  return feed
}
