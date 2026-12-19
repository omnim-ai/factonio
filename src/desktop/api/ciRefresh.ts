// Visible-only, Workstream-scoped CI refresh demand shared by the rail and the Inspector. An expanded rail Unit and
// an open Inspector each subscribe their Workstream with the earliest served `ci_freshness.refresh_at_ms` they show
// (null: they only watch its request state). One schedule per plugin context and Workstream wakes at that served
// deadline (so the presentation expires then, even while a POST must wait) and, while evidence stays due, requests
// `POST /v2/refresh {workstream}` under the shared 60 s throttle and re-reads the Workstream at most every
// `CI_RECHECK_MS`, so a quiet or interrupted feed still picks up a persisted result. A hidden document, the last
// subscriber leaving or disposal stops it; becoming visible re-evaluates overdue work. Deadlines are always served.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { StatusResponse } from '../types/api.generated'
import { useEffect, useQueryClient, useRef, useState } from './runtime'
import { hasCapability, requestWorkstreamRefresh, v2Key, workstreamRefreshAt } from './v2'

/** While evidence stays due, the Workstream is re-read (GET only) at most this often. */
export const CI_RECHECK_MS = 15_000

/** The Workstream's scoped request: one outstanding (`requesting`), and whether the last one was rejected or lost. */
export interface CiRequest { readonly requesting: boolean; readonly failed: boolean }
/** What a subscriber renders from: the request state and the time the schedule last woke. */
export interface CiClock { readonly request: CiRequest; readonly nowMs: number }
export const CI_IDLE: CiRequest = { requesting: false, failed: false }

type Status = Pick<StatusResponse, 'capabilities'> | null | undefined
/** A pane: the earliest served deadline it shows (`at`), whether it asks for that refresh (`demand`), its listener. */
interface Sub { at: number | null; demand: boolean; readonly listener: (clock: CiClock) => void }
/** What a schedule needs to request and re-read: the plugin context, its query client and the served capabilities. */
interface RefreshDeps { readonly ctx: PluginContext; readonly client: QueryClient; readonly status: Status }

const doc = (): Document | undefined => (globalThis as { document?: Document }).document
const visible = (): boolean => doc()?.visibilityState !== 'hidden'

export class CiSchedule {
  private readonly subs = new Set<Sub>()
  private timer: ReturnType<typeof setTimeout> | null = null
  private wakeAt: number | null = null
  /** The next re-read while due; a due streak's first wake only requests. */
  private recheckAt = 0
  /** While due and throttled: when the throttle next accepts this Workstream's request (else null). */
  private postAt: number | null = null
  private streak = false
  private request: CiRequest = CI_IDLE
  /** Bumped on stop: a late reply of an earlier subscription never changes the state shown. */
  private generation = 0
  /** The served evidence (pane deadlines) the last rejected request was about: only a pane still showing one of them
   * reads as failed, so newer evidence in any pane is never qualified by an older failure. */
  private readonly failedFor = new Set<number | null>()
  /** What each pane was last told about the failure (re-told when its evidence supersedes it). */
  private readonly told = new WeakMap<Sub, boolean>()
  private deps: RefreshDeps | null = null
  private readonly onVisibility = () => this.plan()
  /** Per unit key, the mounted panes that can announce its CI evidence, oldest first: only the first announces. */
  private readonly heralds = new Map<string, ((owns: boolean) => void)[]>()

  constructor(private readonly workstream: string) {}

  subscribe(sub: Sub): () => void {
    if (this.subs.size === 0) doc()?.addEventListener?.('visibilitychange', this.onVisibility)
    this.subs.add(sub)
    this.tell(sub, Date.now())
    this.plan()
    return () => {
      if (!this.subs.delete(sub)) return
      if (this.subs.size === 0) this.stop()
      else this.plan()
    }
  }

  /** Join `unitKey`'s announcers; `onOwn(true)` while this one is the oldest mounted (it then announces for every
   * pane), handed to the next on leaving. */
  herald(unitKey: string, onOwn: (owns: boolean) => void): () => void {
    const line = this.heralds.get(unitKey) ?? []
    line.push(onOwn)
    this.heralds.set(unitKey, line)
    onOwn(line[0] === onOwn)
    return () => {
      const i = line.indexOf(onOwn)
      if (i < 0) return
      line.splice(i, 1)
      if (line.length === 0) this.heralds.delete(unitKey)
      else if (i === 0) line[0]?.(true)
    }
  }

  /** A subscriber's deadline or the capabilities changed. */
  update(deps: RefreshDeps): void {
    this.deps = deps
    this.plan()
  }

  dispose(): void {
    this.subs.clear()
    this.stop()
  }

  private stop(): void {
    doc()?.removeEventListener?.('visibilitychange', this.onVisibility)
    this.cancel()
    this.generation++
    this.streak = false
    this.recheckAt = 0
    this.postAt = null
    this.request = CI_IDLE
    this.failedFor.clear()
  }

  private cancel(): void {
    if (this.timer !== null) clearTimeout(this.timer)
    this.timer = null
    this.wakeAt = null
  }

  /** The earliest served deadline among `subs` (null: none). */
  private earliest(subs: Iterable<Sub>): number | null {
    let due: number | null = null
    for (const s of subs) if (s.at !== null && (due === null || s.at < due)) due = s.at
    return due
  }

  /** The earliest deadline a pane asks for. */
  private due(): number | null { return this.earliest([...this.subs].filter(s => s.demand)) }

  /** Forget failures about evidence no pane shows any more; re-tell a pane whose newer evidence superseded one. */
  private dropSupersededFailure(): void {
    const shown = new Set([...this.subs].map(s => s.at))
    for (const at of this.failedFor) if (!shown.has(at)) this.failedFor.delete(at)
    this.request = { ...this.request, failed: this.failedFor.size > 0 }
    const now = Date.now()
    for (const s of [...this.subs]) if (this.told.get(s) !== this.failedFor.has(s.at)) this.tell(s, now)
  }

  private plan(): void {
    this.dropSupersededFailure()
    const due = this.due()
    if (due === null || !visible()) {
      this.cancel()
      this.streak = false
      return
    }
    const now = Date.now()
    if (due > now) this.streak = false
    const at = due > now ? due : Math.max(now, Math.min(this.recheckAt, this.postAt ?? this.recheckAt))
    if (this.timer !== null && this.wakeAt === at) return
    this.cancel()
    this.wakeAt = at
    this.timer = setTimeout(() => this.wake(), at - now)
  }

  private wake(): void {
    this.timer = null
    this.wakeAt = null
    const now = Date.now()
    const due = this.due()
    if (due !== null && due <= now && visible()) this.act(now)
    this.emit(now)
    this.plan()
  }

  private act(now: number): void {
    // A due streak's first wake only requests; later wakes re-read once `recheckAt` is reached (never on a POST wake).
    if (this.streak && now >= this.recheckAt) this.reread()
    if (!this.streak || now >= this.recheckAt) this.recheckAt = now + CI_RECHECK_MS
    this.streak = true
    if (this.request.requesting) this.postAt = null
    else this.post(now)
  }

  private reread(): void {
    const client = this.deps?.client
    for (const queryKey of [v2Key('workstream', this.workstream), v2Key('workstreams')]) {
      client?.invalidateQueries({ queryKey }).catch(() => undefined)
    }
  }

  private post(now: number): void {
    const deps = this.deps
    const sent = deps === null ? null : requestWorkstreamRefresh(deps.ctx, deps.status, this.workstream, now)
    const throttled = deps !== null && hasCapability(deps.status, 'v2_refresh') && workstreamRefreshAt(deps.ctx, this.workstream) > now
    this.postAt = sent === null && throttled && deps !== null ? workstreamRefreshAt(deps.ctx, this.workstream) : null
    if (sent === null) return
    const generation = this.generation
    const about = new Set([...this.subs].map(s => s.at))
    this.setRequest({ requesting: true, failed: this.request.failed })
    // A rejection is about the evidence shown when it was sent: a pane showing newer evidence by then is not qualified.
    const settle = (failed: boolean) => {
      if (generation !== this.generation) return
      this.failedFor.clear()
      if (failed) for (const at of about) this.failedFor.add(at)
      this.setRequest({ requesting: false, failed })
      this.dropSupersededFailure()
    }
    sent.then(() => settle(false), () => settle(true))
  }

  private setRequest(next: CiRequest): void {
    this.request = next
    this.emit(Date.now())
  }

  private emit(nowMs: number): void {
    for (const s of [...this.subs]) this.tell(s, nowMs)
  }

  /** One pane's clock: the shared request state, failed only for the evidence that pane shows. */
  private tell(s: Sub, nowMs: number): void {
    const failed = this.failedFor.has(s.at)
    this.told.set(s, failed)
    s.listener({ request: { requesting: this.request.requesting, failed }, nowMs })
  }
}

const schedules = new WeakMap<object, Map<string, CiSchedule>>()

/** The one schedule of `workstream` in this plugin context, disposed with it. */
export function ciScheduleFor(ctx: PluginContext, workstream: string): CiSchedule {
  let byWs = schedules.get(ctx)
  if (byWs === undefined) {
    const created = new Map<string, CiSchedule>()
    schedules.set(ctx, created)
    ctx.onDispose(() => { for (const s of created.values()) s.dispose() })
    byWs = created
  }
  let schedule = byWs.get(workstream)
  if (schedule === undefined) {
    schedule = new CiSchedule(workstream)
    byWs.set(workstream, schedule)
  }
  return schedule
}

/** The earliest served refresh deadline of `units` (their `ci_freshness`), else null (nothing to demand). */
export function earliestDue(units: readonly { ci_freshness?: { refresh_at_ms: number } | null }[]): number | null {
  let due: number | null = null
  for (const u of units) {
    const at = u.ci_freshness?.refresh_at_ms
    if (typeof at === 'number' && Number.isFinite(at) && (due === null || at < due)) due = at
  }
  return due
}

/** Subscribe `workstream`'s schedule while mounted; with `demand`, ask for a refresh once `at` (the earliest served
 * deadline shown) is due, else only watch. Re-renders at `at` either way, so a shown observation expires on time. */
export function useCiClock(ctx: PluginContext, status: Status, workstream: string, at: number | null, demand: boolean): CiClock {
  const client = useQueryClient()
  const [clock, setClock] = useState<CiClock>(() => ({ request: CI_IDLE, nowMs: Date.now() }))
  const [expiredAt, setExpiredAt] = useState(0)
  const schedule = ciScheduleFor(ctx, workstream)
  const subRef = useRef<Sub | null>(null)
  useEffect(() => {
    const own: Sub = { at: null, demand: false, listener: setClock }
    subRef.current = own
    const leave = schedule.subscribe(own)
    return () => {
      subRef.current = null
      leave()
    }
  }, [schedule])
  useEffect(() => {
    const own = subRef.current
    if (own === null) return
    own.at = at
    own.demand = demand
    schedule.update({ ctx, client, status })
  }, [schedule, at, demand, status, ctx, client])
  useEffect(() => {
    if (at === null) return undefined
    const timer = setTimeout(() => setExpiredAt(Date.now()), Math.max(0, at - Date.now()))
    return () => clearTimeout(timer)
  }, [at])
  return expiredAt > clock.nowMs ? { ...clock, nowMs: expiredAt } : clock
}

/** Whether this pane announces `unitKey`'s CI evidence: the oldest mounted one in its Workstream (one per Change). */
export function useCiHerald(ctx: PluginContext, workstream: string, unitKey: string): boolean {
  const [owns, setOwns] = useState(false)
  const schedule = ciScheduleFor(ctx, workstream)
  useEffect(() => schedule.herald(unitKey, setOwns), [schedule, unitKey])
  return owns
}
