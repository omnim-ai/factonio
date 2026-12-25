// The open Unit's lanes: served cards (or a panel's served lanes matched to their served card timers), each named by
// its phase (model names stay in the Inspector), in served order. Words come from the served verdict (taxonomy
// label; a rejecting verdict reads `Rejected`), the served display status or the served card status; time, age and
// absence never select a state.
import { taxonomyLabel } from '../../api/v2'
import type { Tone } from '../../components/Badge'
import { TONE_GLYPH } from '../../components/Badge'
import { RunningGlyph, StateMark } from '../../components/Cell'
import { CrashStop, RunCountsLine } from '../../components/RunHistory'
import { capitalized, displayView } from '../../components/Spine'
import type { StateView } from '../../components/Spine'
import { groupBy } from '../../pure/formatters'
import type { CardV2, TaxonomyResponse, UnitDetailV2 } from '../../types/api.generated'
import { CardTime, liveAnchor } from '../workstreams/Rounds'

export type Tax = TaxonomyResponse | null

/** One lane as the rail shows it: served card fields, its served current-attempt timer, run counts and crash stop. */
export interface LaneView {
  id: string; phase: string | null; status: string; verdict: string | null; display: CardV2['display_status'] | undefined; model: string
  active: number | null; anchor: number | null; counts: CardV2['run_counts'] | undefined; stop: CardV2['crash_stop'] | undefined
}

export const isBuild = (c: CardV2) => c.phase === 'build'
export const isVerify = (c: CardV2) => c.phase !== null && c.phase !== 'build'
/** The newest served round's cards. */
export const newestCards = (u: UnitDetailV2): readonly CardV2[] => u.rounds.at(-1)?.cards ?? []

/** The tones of the check verdicts until the taxonomy loads. */
const VERDICT_TONE: ReadonlyMap<string, Tone> = new Map([['pass', 'ok'], ['reject', 'bad'], ['fail', 'bad'], ['inconclusive', 'warn']])
export const verdictTone = (taxonomy: Tax, verdict: string): Tone => taxonomy?.results.find(r => r.code === verdict)?.tone ?? VERDICT_TONE.get(verdict) ?? 'muted'
/** The rail's one word for a rejecting verdict (never `Reject` or `Fail`). */
const REJECTED: ReadonlySet<string> = new Set(['reject', 'fail'])
export const verdictLabel = (taxonomy: Tax, verdict: string) => (REJECTED.has(verdict) ? 'Rejected' : taxonomyLabel(taxonomy, 'results', verdict))
/** The served card-phase label (the raw code for an unknown phase). */
export const phaseName = (taxonomy: Tax, phase: string) => taxonomyLabel(taxonomy, 'card_phases', phase)

/** Raw statuses an older backend serves without a display status. */
const RAW_DISPLAY: Readonly<Record<string, string>> = { ready: 'queued', todo: 'queued', blocked: 'blocked', triage: 'blocked' }

/** What a lane shows: its served display status, else its verdict (label and tone), else its card status in words
 * (`done`: `No verdict` on a check lane, `Done` otherwise); any other status as served, beside a neutral ring. */
export function laneView(l: Pick<LaneView, 'status' | 'verdict' | 'display'>, taxonomy: Tax, check: boolean): StateView {
  const shown = displayView(l.display)
  if (shown !== null) return { ...shown, word: capitalized(shown.word) }
  if (l.verdict) {
    const tone = verdictTone(taxonomy, l.verdict)
    return { glyph: TONE_GLYPH[tone] ?? 'ring', tone, word: verdictLabel(taxonomy, l.verdict) }
  }
  if (l.status === 'running') return { glyph: 'running', tone: 'info', word: 'Running' }
  if (l.status === 'done') return check ? { glyph: 'ring', tone: 'muted', word: 'No verdict' } : { glyph: 'check', tone: 'ok', word: 'Done' }
  const raw = displayView(RAW_DISPLAY[l.status])
  return raw === null ? { glyph: 'ring', tone: 'muted', word: l.status } : { ...raw, word: capitalized(raw.word) }
}

export const cardLane = (c: CardV2): LaneView => ({
  id: c.id, phase: c.phase, status: c.status, verdict: c.verdict, display: c.display_status, model: c.model_short ?? c.vendor ?? c.title, active: c.active_seconds, anchor: c.anchor_epoch_ms,
  counts: c.run_counts, stop: c.crash_stop,
})

/** AI Verification's lanes: the served panel's lanes (each timed by its served card, never a manufactured lane), else
 * the newest round's check cards. */
export function aiLanes(unit: UnitDetailV2): LaneView[] {
  if (unit.panel === null) return newestCards(unit).filter(isVerify).map(cardLane)
  const cards = new Map(unit.rounds.flatMap(r => r.cards).map(c => [c.id, c]))
  return unit.panel.lanes.map(l => {
    const c = cards.get(l.card_id)
    return { id: l.card_id, phase: l.phase, status: l.status, verdict: l.verdict, display: l.display_status, model: l.model_short ?? l.vendor ?? l.card_id, active: c?.active_seconds ?? null, anchor: c?.anchor_epoch_ms ?? null, counts: c?.run_counts, stop: c?.crash_stop }
  })
}

const CHECKS: readonly string[] = ['verify-code', 'verify-behavior']

/** Check phases first (Code Check, Behavior Check), then any other served phase in first-seen order. */
export const phaseOrder = (phases: Iterable<string>): string[] => {
  const seen = [...new Set(phases)]
  return [...CHECKS.filter(p => seen.includes(p)), ...seen.filter(p => !CHECKS.includes(p))]
}

/** The served timer (live only on a running lane), else `—` named as unavailable. */
function LaneTime({ lane }: { lane: LaneView }) {
  const running = lane.status === 'running'
  if (lane.active === null && liveAnchor(running, lane.anchor) === null) return <span className="fc2-timer" data-live="false" aria-label="Duration unavailable">{'\u2014'}</span>
  return <CardTime active={lane.active} anchor={lane.anchor} running={running} />
}

/** Decorative glyph of a lane that is no longer current (an earlier round): its own state, never a running mark. */
export function EarlierGlyph({ lane, taxonomy, check }: { lane: LaneView; taxonomy: Tax; check: boolean }) {
  const view = laneView(lane, taxonomy, check)
  return <StateMark view={view.glyph === 'running' ? { ...view, glyph: 'ring', tone: 'muted' } : view} />
}

interface LaneRowProps {
  lane: LaneView; taxonomy: Tax; check: boolean
  /** A Define / Design card names its model; else the row is named `name`, or its served phase. */
  model?: boolean; name?: string | undefined
}

/** One lane: glyph, its name, word and timer, then its counts line and, when the dispatcher stopped it, why. */
export function LaneRow({ lane, taxonomy, check, model = false, name }: LaneRowProps) {
  const view = laneView(lane, taxonomy, check)
  return <li className="fc2-ln" data-id={lane.id} data-status={lane.status}>
    {lane.status === 'running' ? <RunningGlyph key="g" /> : <StateMark key="g" view={view} />}
    {model ? <code key="m" className="fc2-mono fc2-ln-model">{lane.model}</code> : <span key="m" className="fc2-ln-name">{name ?? phaseName(taxonomy, lane.phase ?? '')}</span>}
    <span key="w" className="fc2-ln-word" data-tone={lane.verdict || view.tone !== 'ok' ? view.tone : undefined}>{view.word}</span>
    <LaneTime key="t" lane={lane} />
    <RunCountsLine key="c" counts={lane.counts} verification={check} />
    <CrashStop key="s" stop={lane.stop} work={phaseName(taxonomy, lane.phase ?? '')} />
  </li>
}

/** Lanes in one aligned grid, one list per served phase (check phases first), each in served order. */
export function LaneGroups({ lanes, taxonomy, check }: { lanes: readonly LaneView[]; taxonomy: Tax; check: boolean }) {
  const groups = groupBy(lanes, l => l.phase ?? '')
  return <div className="fc2-lanes">
    {phaseOrder(groups.keys()).map(phase => <ul key={`l/${phase}`} className="fc2-lanes-l" aria-label={`${phaseName(taxonomy, phase)} lanes`}>
      {(groups.get(phase) ?? []).map(l => <LaneRow key={l.id} lane={l} taxonomy={taxonomy} check={check} />)}
    </ul>)}
  </div>
}
