// CI evidence presentation for the rail and the Inspector: a Unit's served `ci_freshness` (state, last successful
// observation, served refresh deadline) at the schedule's clock, overlaid with the Workstream's scoped request state.
// Words only: the server decides every state and deadline; past its served deadline a `fresh` observation reads as
// expired, and anything but fresh evidence is historical (static, qualified `Last:`, never a live or verdict glyph).
import type { PluginContext } from '@hermes/plugin-sdk'
import { actionId, useActionExecutor } from '../api/actions'
import { evidenceOf, servedFreshness, useCiClock, useCiHerald } from '../api/ciRefresh'
import type { CiClock } from '../api/ciRefresh'
import { useStatusQuery } from '../api/live'
import { useEffect, useState } from '../api/runtime'
import type { ActionV2, CiFreshnessV2, ChangeV2, MergeGateV2, TaxonomyResponse, UnitDetailV2, UnitSummaryV2 } from '../types/api.generated'
import { UNCONFIRMED, gateWord, unitSpine } from './Spine'
import type { SpineView } from './Spine'

export type CiShown = CiFreshnessV2['state'] | 'failed' | 'unconfirmed'

export interface CiView {
  readonly shown: CiShown
  /** Not current evidence: facts read `Last: …` with no live or verdict glyph. */
  readonly historical: boolean
  /** The compact word for CI-derived status (null: fresh, the served word stands). */
  readonly word: string | null
  /** The detail sentence (null: none). */
  readonly note: string | null
  /** A scoped `POST /v2/refresh` of this Workstream is outstanding. */
  readonly requesting: boolean
  /** This Change's manual `Refresh gate` is outstanding. */
  readonly manual: boolean
  /** The last successful observation (epoch ms), never a failed attempt; null when unknown. */
  readonly lastOk: number | null
}

const WORDS: Readonly<Record<Exclude<CiShown, 'fresh'>, string>> = {
  expired: 'CI data expired', unavailable: 'CI unavailable', outdated: 'CI outdated', missing: 'No CI data',
  failed: 'CI refresh failed', unconfirmed: 'CI unconfirmed',
}
const NOTES: Readonly<Partial<Record<CiShown, string>>> = {
  unavailable: 'Could not read CI.', outdated: 'Not valid for this Build or revision.', missing: 'No observation yet.',
  failed: 'Could not refresh.', unconfirmed: 'Observation time unknown.',
}
export const REQUESTING = 'Requesting refresh'
export const REFRESHING_GATE = 'Refreshing gate'
/** A stale snapshot without served freshness (no automatic target): stale, with no claim that a refresh runs. */
export const STALE_GATE = 'This Merge Gate snapshot is stale.'
export const REQUESTING_NOTE = 'Requesting Workstream refresh\u2026'

type FreshUnit = Pick<UnitSummaryV2, 'key' | 'merge_state' | 'featured_stage' | 'change'>
type HeraldUnit = FreshUnit & Pick<UnitSummaryV2, 'title' | 'status_line'>

/** A served open, numbered GitHub / GitLab Change. */
const OPEN_REMOTE = (c: ChangeV2 | null | undefined) => c != null && (c.forge === 'github' || c.forge === 'gitlab') && typeof c.change_id === 'number' && c.state === 'open'

/** An older backend (no freshness) or one this client does not support (an unknown state): open remote work has CI
 * of unknown age, historical with no trusted time (no schedule, no request invented). */
const unconfirmedView = (unit: FreshUnit): CiView | null => (OPEN_REMOTE(unit.change)
  ? { shown: 'unconfirmed', historical: true, word: WORDS.unconfirmed, note: NOTES.unconfirmed ?? null, requesting: false, manual: false, lastOk: null } : null)

/** A served observation time `Date` can show; any other value (e.g. out of range) is no known time. */
const observedMs = (ms: number | null | undefined): number | null => (typeof ms === 'number' && !Number.isNaN(new Date(ms).getTime()) ? ms : null)

/** The served state at `nowMs`: past its served deadline a `fresh` observation is expired. */
const stateAt = (f: CiFreshnessV2, nowMs: number): CiFreshnessV2['state'] => (f.state === 'fresh' && nowMs >= f.refresh_at_ms ? 'expired' : f.state)

/** Whether `unit` shows an observation a rejected request was about (by identity, never by deadline: another
 * observation, revision or Change sharing it stays as served). */
const failedFor = (unit: FreshUnit, clock: CiClock): boolean => {
  const id = evidenceOf(unit)?.id
  return id !== undefined && clock.request.failed.has(id)
}

/** The CI evidence of one unit at `clock` (`manual`: its Change's manual refresh is outstanding); null when the server
 * serves no CI to qualify (no target, merged, local). */
export function ciView(unit: FreshUnit | null, clock: CiClock, manual: boolean): CiView | null {
  const f = unit === null ? null : servedFreshness(unit)
  if (unit === null || f === null || unit.merge_state === 'merged') return null
  if (f === undefined || f === 'unsupported') return unconfirmedView(unit)
  const shown: CiShown = failedFor(unit, clock) ? 'failed' : stateAt(f, clock.nowMs)
  return {
    shown, historical: shown !== 'fresh', word: shown === 'fresh' ? null : WORDS[shown], note: NOTES[shown] ?? null,
    requesting: clock.request.requesting, manual, lastOk: observedMs(f.last_ok_ms),
  }
}

/** Whether the unit's compact status is CI-derived (its Merge Gate is checking, ready, or not started at the gate): only
 * then the CI word replaces it; every other hold, action and lifecycle word stands. */
export const ciDerived = (unit: FreshUnit) =>
  unit.merge_state === 'checking' || unit.merge_state === 'ready' || (unit.merge_state === 'not_started' && unit.featured_stage === 'merge_gate')

/** The compact status: the CI word for CI-derived status (else `served`), plus `· Refreshing gate` while this
 * Change's manual refresh is outstanding, else `· Requesting refresh` while its Workstream's scoped one is. */
export function compactWord(unit: FreshUnit, view: CiView | null, served: string): string {
  if (view === null) return served
  const word = view.word !== null && ciDerived(unit) ? view.word : served
  const overlay = view.manual ? REFRESHING_GATE : view.requesting ? REQUESTING : null
  return overlay === null ? word : `${word} \u00b7 ${overlay}`
}

/** Each served manual `Refresh gate` of a Workstream detail by `actionId` (its repository's endpoint, Change and
 * pinned revision) onto the one Unit serving it; null when several do (ambiguous: none is named). */
export function gateOwners(units: readonly Pick<UnitDetailV2, 'key' | 'actions'>[]): ReadonlyMap<string, string | null> {
  const owners = new Map<string, string | null>()
  // An older or partial payload may omit units or actions: those serve no refresh.
  for (const unit of Array.isArray(units) ? units : []) {
    for (const a of Array.isArray(unit.actions) ? unit.actions : []) {
      if (a?.kind !== 'refresh_gate') continue
      const id = actionId(a)
      owners.set(id, owners.has(id) && owners.get(id) !== unit.key ? null : unit.key)
    }
  }
  return owners
}

/** Whether `outstanding` holds a manual `Refresh gate` of `unitKey` in `workstream`: one pinned to that Workstream
 * that its last served detail (`owners`) names as exactly that Unit's own action. A Change number, a repository
 * guess or an action no longer served (another revision) never matches. */
export function refreshesGate(outstanding: readonly ActionV2[], owners: ReadonlyMap<string, string | null> | undefined, workstream: string, unitKey: string): boolean {
  return outstanding.some(a => a.kind === 'refresh_gate' && a.pins['workstream'] === workstream && owners?.get(actionId(a)) === unitKey)
}

/** Per plugin context: each Workstream's `gateOwners` from the detail a pane last read, so a Unit summary (served
 * without actions) finds its own Change's refresh in any pane. */
class GateOwners {
  private readonly byWs = new Map<string, { sig: string; owners: ReadonlyMap<string, string | null> }>()
  private readonly listeners = new Set<() => void>()

  serve(workstream: string, units: readonly Pick<UnitDetailV2, 'key' | 'actions'>[]): void {
    const owners = gateOwners(units)
    const sig = JSON.stringify([...owners])
    if (this.byWs.get(workstream)?.sig === sig) return
    this.byWs.set(workstream, { sig, owners })
    for (const l of [...this.listeners]) l()
  }

  of(workstream: string): ReadonlyMap<string, string | null> | undefined { return this.byWs.get(workstream)?.owners }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
}

const gateOwnersByCtx = new WeakMap<object, GateOwners>()
const gateOwnersFor = (ctx: PluginContext): GateOwners => {
  let found = gateOwnersByCtx.get(ctx)
  if (found === undefined) {
    found = new GateOwners()
    gateOwnersByCtx.set(ctx, found)
  }
  return found
}

/** Record the Workstream detail this pane read (`units` undefined: none read). */
export function useServedGates(ctx: PluginContext, workstream: string, units: readonly Pick<UnitDetailV2, 'key' | 'actions'>[] | undefined): void {
  const owners = gateOwnersFor(ctx)
  useEffect(() => { if (units !== undefined) owners.serve(workstream, units) }, [owners, workstream, units])
}

/** Whether `unit`'s own manual `Refresh gate` is outstanding in this plugin context (from any pane). */
export function useManualRefresh(ctx: PluginContext, workstream: string, unit: Pick<UnitSummaryV2, 'key'> | null): boolean {
  const executor = useActionExecutor(ctx)
  const owners = gateOwnersFor(ctx)
  const [, setVersion] = useState(0)
  useEffect(() => owners.subscribe(() => setVersion(v => v + 1)), [owners])
  return unit !== null && refreshesGate(executor.outstanding(), owners.of(workstream), workstream, unit.key)
}

/** The head a gate fact names: the Unit's head for current evidence, else (historical) the snapshot's own observed
 * head when served, never the Unit's head in its place (null: not shown). */
export const gateHead = (gate: Pick<MergeGateV2, 'head_sha'> & { observed_head_sha?: string | null }, view: CiView | null): string | null =>
  (view?.historical === true ? gate.observed_head_sha ?? null : gate.head_sha)

/** A historical fact keeps its word, qualified. */
export const lastOf = (view: CiView | null, value: string): string => (view?.historical === true ? `Last: ${value}` : value)

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
const two = (n: number) => String(n).padStart(2, '0')

/** `18 Dec 05:52:54 UTC`, or `18 Dec 2025 05:52:54 UTC` with `year`. */
export function utcStamp(ms: number, year: boolean): string {
  const d = new Date(ms)
  const time = `${two(d.getUTCHours())}:${two(d.getUTCMinutes())}:${two(d.getUTCSeconds())}`
  return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()] ?? ''}${year ? ` ${d.getUTCFullYear()}` : ''} ${time} UTC`
}

/** `Last checked <time>` of the last successful observation (its year outside `nowMs`'s UTC year; the full UTC date
 * is its accessible name); nothing when none is known. */
export function LastChecked({ view, nowMs }: { view: CiView | null; nowMs: number }) {
  if (view === null || view.lastOk === null) return null
  const at = new Date(view.lastOk)
  const full = utcStamp(view.lastOk, true)
  return <p className="fc2-ci-time">{'Last checked '}
    <time dateTime={at.toISOString()} title={full} aria-label={full}>{utcStamp(view.lastOk, at.getUTCFullYear() !== new Date(nowMs).getUTCFullYear())}</time>
  </p>
}

/** The request line, then the state's sentence (announced once per Change by `CiHerald`, not here). */
export function CiNote({ view }: { view: CiView | null }) {
  if (view === null || (view.note === null && !view.requesting)) return null
  const tone = view.shown === 'outdated' || view.shown === 'unconfirmed' ? 'muted' : 'warn'
  return <p className="fc2-note fc2-ci-note" data-tone={tone} data-ci={view.shown}>
    {view.requesting ? <span key="r" className="fc2-ci-req">{REQUESTING_NOTE}</span> : null}
    {view.note === null ? null : <span key="n">{view.note}</span>}
  </p>
}

/** What `CiHerald` says of a unit: its title, then its compact CI word (else the served status line) and sentence;
 * never the request overlay or a time, so a clock tick or a request alone announces nothing. */
export function heraldText(unit: HeraldUnit, view: CiView | null): string {
  const word = view === null ? unit.status_line : compactWord(unit, { ...view, requesting: false, manual: false }, unit.status_line)
  return [`${unit.title}: ${word}`, view?.note ?? null].filter(Boolean).join('. ')
}

/** One polite, visually hidden announcement of a unit's CI evidence across every pane showing it: only the oldest
 * mounted pane (`useCiHerald`) renders it, so a change is announced once per Change. */
export function CiHerald({ ctx, workstream, unit, view }: { ctx: PluginContext; workstream: string; unit: HeraldUnit; view: CiView | null }) {
  const owns = useCiHerald(ctx, workstream, unit.key)
  if (!owns) return null
  return <span className="fc2-sr-only" role="status" data-ci-herald={unit.key}>{view === null ? '' : heraldText(unit, view)}</span>
}

/** A unit's CI evidence where it renders. */
export interface CiShownAt { readonly view: CiView | null; readonly nowMs: number }

/** The unit's CI evidence at its Workstream schedule's clock; `demand`: this view also asks for its due refresh
 * (an expanded rail Unit, an open Inspector), else it only watches. */
export function useCiView(ctx: PluginContext, workstream: string, unit: FreshUnit & { ci_freshness?: CiFreshnessV2 | null }, demand: boolean): CiShownAt {
  const { status } = useStatusQuery(ctx)
  const clock = useCiClock(ctx, status.data, workstream, [unit], demand)
  const manual = useManualRefresh(ctx, workstream, unit)
  return { view: ciView(unit, clock, manual), nowMs: clock.nowMs }
}

/** The Merge Gate's word at its CI evidence: the CI word for historical CI-derived status, else `gateWord`. */
export const ciGateWord = (unit: FreshUnit, status: string | undefined, view: CiView | null, taxonomy: TaxonomyResponse | null): string | null =>
  (view?.historical === true && view.word !== null && ciDerived(unit) ? view.word : gateWord(unit, status, taxonomy))

/** A unit's micro-spine at its CI evidence: a historical Merge Gate is a static `unconfirmed` ring (never running or a
 * verdict), named as its expanded row names it. */
export function ciSpine(unit: UnitSummaryV2, view: CiView | null, taxonomy: TaxonomyResponse | null): SpineView {
  const spine = unitSpine(unit, taxonomy)
  if (view?.historical !== true) return spine
  const last = unit.spine.length - 1
  return { ...spine, states: spine.states.map((s, i) => (i === last ? 'pending' : s)), hints: spine.hints?.map((h, i) => (i === last ? UNCONFIRMED : h)) ?? [],
    gate: ciGateWord(unit, unit.spine[last], view, taxonomy) }
}
