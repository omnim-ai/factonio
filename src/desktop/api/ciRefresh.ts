// Visible-only, Workstream-scoped CI refresh demand shared by the rail and the Inspector. An expanded rail Unit and
// an open Inspector each subscribe their Workstream with the CI evidence they show (each Unit's observation identity
// and served `ci_freshness.refresh_at_ms`). One schedule per plugin context and Workstream wakes at the earliest served
// deadline (so the presentation expires then, even while a POST must wait) and, while evidence stays due, requests
// `POST /v2/refresh {workstream}` under the shared 60 s throttle and re-reads the Workstream at most every
// `CI_RECHECK_MS`, so a quiet or interrupted feed still picks up a persisted result. A hidden document, the last
// subscriber leaving or disposal stops it; becoming visible re-evaluates overdue work. Deadlines are always served
// and only schedule: a rejected request qualifies the observations it was about (by identity), never a deadline.
import type { PluginContext, QueryClient } from '@hermes/plugin-sdk'
import type { ChangeV2, CiFreshnessV2, StatusResponse } from '../types/api.generated'
import { useEffect, useQueryClient, useRef, useState } from './runtime'
import { hasCapability, requestWorkstreamRefresh, v2Key, workstreamRefreshAt } from './v2'

/** While evidence stays due, the Workstream is re-read (GET only) at most this often. */
export const CI_RECHECK_MS = 15_000

/** The longest delay a timer takes (2^31 - 1 ms); a farther served deadline wakes at this bound and re-plans, never
 * at once (a larger delay would fire immediately). */
const MAX_DELAY_MS = 2 ** 31 - 1
const delayTo = (at: number, now: number): number => Math.min(MAX_DELAY_MS, Math.max(0, at - now))

/** The Workstream's scoped request: one outstanding (`requesting`), and the observations (`CiEvidence.id`) a rejected
 * or lost request was about and no valid newer observation has superseded yet. */
export interface CiRequest { readonly requesting: boolean; readonly failed: ReadonlySet<string> }
/** What a subscriber renders from: the request state and the time the schedule last woke. */
export interface CiClock { readonly request: CiRequest; readonly nowMs: number }
export const CI_IDLE: CiRequest = { requesting: false, failed: new Set() }

/** One shown observation: its identity (Unit, Change, revision and observation) and its served refresh deadline. */
export interface CiEvidence { readonly id: string; readonly at: number }

const STATES: Readonly<Record<CiFreshnessV2['state'], true>> = { fresh: true, expired: true, unavailable: true, outdated: true, missing: true }
const finiteMs = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** A Unit's served `ci_freshness` at the client boundary: `undefined` from an older backend (no field), null without
 * an automatic target, the descriptor when this client supports it, else `'unsupported'` (an unknown state or
 * malformed values: unconfirmed and never scheduled; no TTL is inferred). */
export function servedFreshness(unit: object): CiFreshnessV2 | null | undefined | 'unsupported' {
  const f: unknown = (unit as { ci_freshness?: unknown }).ci_freshness
  if (f === undefined || f === null) return f
  if (typeof f !== 'object') return 'unsupported'
  const { state, last_ok_ms: lastOk, refresh_at_ms: at } = f as Record<string, unknown>
  const known = typeof state === 'string' && Object.hasOwn(STATES, state) && finiteMs(at) && (lastOk === null || finiteMs(lastOk))
  return known ? f as CiFreshnessV2 : 'unsupported'
}

type EvidenceUnit = { readonly key: string; readonly change?: Pick<ChangeV2, 'change_id' | 'head_sha'> | null }

/** The observation a Unit shows, else null (no supported freshness: nothing to schedule or qualify). Its identity is
 * the Unit, Change and revision plus the observation's served kind and last success, never its deadline: that only
 * schedules, and an undated, future-dated or missing observation is served a new one (the read's own time) on every
 * read. Age alone (fresh → expired) is the same observation; a new successful one moves `last_ok_ms`. */
export function evidenceOf(unit: EvidenceUnit): CiEvidence | null {
  const f = servedFreshness(unit)
  if (f === null || f === undefined || f === 'unsupported') return null
  const observed = f.state === 'expired' ? 'fresh' : f.state
  const change = unit.change ?? null
  return { id: JSON.stringify([unit.key, change?.change_id ?? null, change?.head_sha ?? null, observed, f.last_ok_ms]), at: f.refresh_at_ms }
}

/** The earliest of `items`' deadlines (null: none). */
function earliest<T>(items: Iterable<T>, deadlineOf: (item: T) => number | null): number | null {
  let due: number | null = null
  for (const item of items) {
    const at = deadlineOf(item)
    if (at !== null && (due === null || at < due)) due = at
  }
  return due
}

type Status = Pick<StatusResponse, 'capabilities'> | null | undefined
/** A pane: the observations it shows, whether it asks for their due refresh (`demand`), its listener. */
interface Sub { evidence: readonly CiEvidence[]; demand: boolean; readonly listener: (clock: CiClock) => void }
/** What a schedule needs to request and re-read: the plugin context, its query client and the served capabilities. */
interface RefreshDeps { readonly ctx: PluginContext; readonly client: QueryClient; readonly status: Status }

const doc = (): Document | undefined => (globalThis as { document?: Document }).document
export const visible = (): boolean => doc()?.visibilityState !== 'hidden'

export class CiSchedule {
  private readonly subs = new Set<Sub>()
  private timer: ReturnType<typeof setTimeout> | null = null
  private wakeAt: number | null = null
  /** The next re-read while due; a due streak's first wake only requests. */
  private recheckAt = 0
  /** While due and throttled: when the throttle next accepts this Workstream's request (else null). */
  private postAt: number | null = null
  private streak = false
  private requesting = false
  /** Bumped on stop: a late reply of an earlier subscription never changes the state shown. */
  private generation = 0
  /** The observations rejected requests were about (`CiEvidence.id`), while some pane still shows them: an
   * acknowledgement (a no-op or a kick) changes nothing; only a pane's newer observation supersedes one. */
  private failed: ReadonlySet<string> = new Set()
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

  /** A subscriber's evidence or the capabilities changed. */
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
    this.requesting = false
    this.failed = new Set()
  }

  private cancel(): void {
    if (this.timer !== null) clearTimeout(this.timer)
    this.timer = null
    this.wakeAt = null
  }

  private shown(): Set<string> { return new Set([...this.subs].flatMap(s => s.evidence.map(e => e.id))) }

  /** The earliest deadline a pane asks for. */
  private due(): number | null { return earliest([...this.subs].filter(s => s.demand).flatMap(s => s.evidence), e => e.at) }

  /** Forget failures about observations no pane shows any more (a newer one superseded them), telling every pane. */
  private dropSupersededFailure(): void {
    const shown = this.shown()
    if ([...this.failed].every(id => shown.has(id))) return
    this.failed = new Set([...this.failed].filter(id => shown.has(id)))
    this.emit(Date.now())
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
    this.timer = setTimeout(() => this.wake(), delayTo(at, now))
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
    if (this.requesting) this.postAt = null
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
    // A rejection is about the due observations shown when it was sent, whatever any pane shows by its reply.
    const about = [...this.subs].flatMap(s => s.evidence).filter(e => e.at <= now).map(e => e.id)
    this.requesting = true
    this.emit(Date.now())
    const settle = (rejected: boolean) => {
      if (generation !== this.generation) return
      this.requesting = false
      if (rejected) this.failed = new Set([...this.failed, ...about])
      this.emit(Date.now())
      this.dropSupersededFailure()
    }
    sent.then(() => settle(false), () => settle(true))
  }

  private emit(nowMs: number): void {
    for (const s of [...this.subs]) this.tell(s, nowMs)
  }

  private tell(s: Sub, nowMs: number): void {
    s.listener({ request: { requesting: this.requesting, failed: this.failed }, nowMs })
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

/** Subscribe `workstream`'s schedule while mounted with the observations `units` show; with `demand`, ask for a
 * refresh once the earliest served deadline among them is due, else only watch. Re-renders at that deadline either
 * way, so a shown observation expires on time. */
export function useCiClock(ctx: PluginContext, status: Status, workstream: string, units: readonly EvidenceUnit[], demand: boolean): CiClock {
  const client = useQueryClient()
  const [clock, setClock] = useState<CiClock>(() => ({ request: CI_IDLE, nowMs: Date.now() }))
  const [expiredAt, setExpiredAt] = useState(0)
  const schedule = ciScheduleFor(ctx, workstream)
  const subRef = useRef<Sub | null>(null)
  const evidence = units.flatMap(u => evidenceOf(u) ?? [])
  const shown = JSON.stringify(evidence)
  const at = earliest(evidence, e => e.at)
  useEffect(() => {
    const own: Sub = { evidence: [], demand: false, listener: setClock }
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
    own.evidence = JSON.parse(shown) as CiEvidence[]
    own.demand = demand
    schedule.update({ ctx, client, status })
  }, [schedule, shown, demand, status, ctx, client])
  useEffect(() => {
    if (at === null) return undefined
    const timer = setTimeout(() => setExpiredAt(Date.now()), delayTo(at, Date.now()))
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
