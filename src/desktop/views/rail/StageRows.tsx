// One row grammar for Build, Mechanical Verification and AI Verification in the open Unit: the current run of each
// thing a stage runs (glyph, name, word, time) and one quiet counts line under it (`run_counts`; every earlier run is
// in the Inspector). Renders served fields only: the server decides which Cards were replaced (`superseded`), what the
// counts are and which receipt governs a round (`rounds[].mechanical`).
import type { ReactNode } from 'react'
import { StateMark, ToneGlyph } from '../../components/Cell'
import { RunCountsLine } from '../../components/RunHistory'
import { StateGlyph, capitalized, displayView, stageStateWord } from '../../components/Spine'
import { fmtDur, plural } from '../../pure/formatters'
import type { CardV2, CheckV2, MechanicalRunV2, PanelV2, RoundV2, UnitDetailV2 } from '../../types/api.generated'
import { LaneRow, aiLanes, cardLane, isBuild, isVerify, newestCards, phaseName, phaseOrder, verdictLabel, verdictTone } from './SpineLanes'
import type { LaneView, Tax } from './SpineLanes'

type State = CheckV2['state']

/** A check's served state as its rail word (a rejecting state reads `Rejected`, never `Failed`; a pending one waits). */
export const stateWord = (s: State): string => capitalized(stageStateWord(s, 'waiting'))

const time = (secs: number | null | undefined) => (typeof secs === 'number' && Number.isFinite(secs) ? fmtDur(secs) : null)

/** Something no longer current: its toned glyph, a neutral word and its known time. */
export const Was = ({ glyph, word, secs }: { glyph: ReactNode; word: string; secs?: number | null }) => {
  const t = time(secs)
  return <span className="fc2-was">{glyph}{t === null ? word : `${word} ${t}`}</span>
}

export const Rows = ({ children, timed = true, label }: { children: ReactNode; timed?: boolean; label?: string }) =>
  <div className="fc2-lanes" data-timed={timed ? undefined : 'false'}><ul className="fc2-lanes-l" aria-label={label}>{children}</ul></div>

/** Build: its Card's current run. */
export function BuildRows({ unit, taxonomy }: { unit: UnitDetailV2; taxonomy: Tax }) {
  const cards = newestCards(unit).filter(isBuild)
  if (cards.length === 0) return null
  return <Rows label="Build runs">{cards.map(c => <LaneRow key={c.id} lane={cardLane(c)} taxonomy={taxonomy} check={false} />)}</Rows>
}

/** A plain current row (Harness, Formal): glyph, name, word and an optional time; `span`: the word (its state) sits
 * flush right, else the glyph names the state (the word is a count). */
function PlainRow({ state, name, word, secs, sub = null, span = false }: { state: State; name: string; word: string; secs?: number | null; sub?: ReactNode; span?: boolean }) {
  const t = time(secs)
  return <li className="fc2-ln" data-name={name} data-state={state}>
    <StateGlyph key="g" state={state} hint="waiting" label={span ? undefined : `${name} ${stageStateWord(state, 'waiting')}`} />
    <span key="n" className="fc2-ln-name">{name}</span>
    <span key="w" className="fc2-ln-word" data-tone={state === 'pass' && span ? 'ok' : state === 'fail' ? 'bad' : undefined} data-span={span ? 'end' : undefined}>{word}</span>
    {span ? null : t === null ? <span key="t" className="fc2-timer" data-live="false" aria-label="Duration unavailable">{'\u2014'}</span> : <span key="t" className="fc2-timer" data-live="false">{t}</span>}
    {sub}
  </li>
}

const ratio = (m: MechanicalRunV2) => `${m.harness_passed}/${m.harness_total}`
/** The Harness cell's own state: a settled receipt's served counts (a Formal failure stays on the Formal row); while
 * it runs, waits or was skipped, or counts nothing, its served state. */
export const harnessRunState = (m: MechanicalRunV2): State => {
  if (m.harness_total === 0 || !['pass', 'fail', 'warn'].includes(m.state)) return m.state
  if (m.harness_passed < m.harness_total) return m.state === 'warn' ? 'warn' : 'fail'
  return 'pass'
}
const checksOf = (u: UnitDetailV2, group: string) => u.checks.filter(c => c.group === group)
/** Each check with its React key. Checks can share a name (`[redacted]`), so the key counts repeats of a group and name. */
export function keyedChecks(checks: readonly CheckV2[]): [string, CheckV2][] {
  const seen = new Map<string, number>()
  return checks.map(c => {
    const id = `${c.group}/${c.name}`
    const n = (seen.get(id) ?? 0) + 1
    seen.set(id, n)
    return [`${n}/${id}`, c]
  })
}
const HARNESS_ORDER: readonly State[] = ['fail', 'running', 'warn', 'pending']
/** One glyph for the harness commands: fail, else running, else warn, else waiting, else passed. */
export const harnessState = (checks: readonly CheckV2[]): State => HARNESS_ORDER.find(s => checks.some(c => c.state === s)) ?? 'pass'

/** The newest round's served receipt; `undefined` from an older backend (no field), `null` when none is attributable. */
export const currentReceipt = (u: UnitDetailV2) => u.rounds.at(-1)?.mechanical

/** Mechanical Verification from the round's governing receipt: Harness (with its counts line), Formal. */
function ReceiptRows({ m }: { m: NonNullable<RoundV2['mechanical']> }) {
  return <Rows label="Mechanical Verification runs">
    <PlainRow key="h" state={harnessRunState(m)} name="Harness" word={ratio(m)} secs={m.duration_seconds} sub={<RunCountsLine counts={m.run_counts} verification />} />
    {m.formal === null ? null : <PlainRow key="f" state={m.formal} name="Formal" word={stateWord(m.formal)} span />}
  </Rows>
}

/** Mechanical Verification from the served `checks` (no attributable receipt, or an older backend). */
function CheckRowsOf({ unit }: { unit: UnitDetailV2 }) {
  const harness = checksOf(unit, 'harness')
  const formal = checksOf(unit, 'formal')
  if (harness.length + formal.length === 0) return null
  return <Rows label="Mechanical Verification runs">
    {harness.length > 0 ? <PlainRow key="h" state={harnessState(harness)} name="Harness" word={`${harness.filter(c => c.state === 'pass').length}/${harness.length}`} /> : null}
    {formal.map(c => <PlainRow key={`f/${c.name}`} state={c.state} name={c.name} word={stateWord(c.state)} span />)}
  </Rows>
}

export function MechRows({ unit }: { unit: UnitDetailV2 }) {
  const m = currentReceipt(unit)
  return m ? <ReceiptRows m={m} /> : <CheckRowsOf unit={unit} />
}

const CHECKS: readonly string[] = ['verify-code', 'verify-behavior']

/** Earlier same-round Cards of a phase: served `superseded` ones; without the field, every standard (non-Panel)
 * Code or Behavior Check Card but the newest, in served creation order. */
function earlierOf(mine: readonly CardV2[], served: boolean, panel: boolean): readonly CardV2[] {
  if (served) return mine.filter(c => c.superseded)
  const foldable = mine.filter(c => !panel && c.panel_id === null && CHECKS.includes(c.phase ?? ''))
  return foldable.slice(0, -1)
}

/** AI Verification without a Panel: each check's current run (a replaced Card stays in the Inspector). */
export function CheckRows({ unit, taxonomy }: { unit: UnitDetailV2; taxonomy: Tax }) {
  const cards = newestCards(unit).filter(isVerify)
  const served = cards.every(c => typeof (c as { superseded?: unknown }).superseded === 'boolean')
  const rows = phaseOrder(cards.map(c => c.phase ?? '')).flatMap(phase => {
    const mine = cards.filter(c => (c.phase ?? '') === phase)
    const earlier = earlierOf(mine, served, unit.panel !== null)
    return mine.filter(c => !earlier.includes(c)).map(c => <LaneRow key={c.id} lane={cardLane(c)} taxonomy={taxonomy} check />)
  })
  return rows.length === 0 ? null : <Rows label="AI Verification runs">{rows}</Rows>
}

/** A Panel's lanes (`shown` of `all`): parallel peers of one check, under its name as `Lane 1`, `Lane 2` by served
 * position among all of that check's lanes (never reruns). */
export function PanelRows({ shown, all, taxonomy }: { shown: readonly LaneView[]; all: readonly LaneView[]; taxonomy: Tax }) {
  const number = (l: LaneView) => all.filter(x => x.phase === l.phase).indexOf(l) + 1
  return <div className="fc2-lanes">
    {phaseOrder(shown.map(l => l.phase ?? '')).map(phase => <ul key={`l/${phase}`} className="fc2-lanes-l" aria-label={`${phaseName(taxonomy, phase)} lanes`}>
      <li key="h" className="fc2-ln-grp" aria-hidden="true">{phaseName(taxonomy, phase)}</li>
      {shown.filter(l => (l.phase ?? '') === phase).map(l => <LaneRow key={l.id} lane={l} taxonomy={taxonomy} check name={`Lane ${number(l)}`} />)}
    </ul>)}
  </div>
}

const STOPPED: ReadonlySet<unknown> = new Set(['needs_input', 'blocked'])

/** Undecided lanes (no verdict yet, or stopped whatever verdict they carry): what a waiting or running panel still holds. */
export const undecided = (lanes: readonly LaneView[]) => lanes.filter(l => l.verdict === null || STOPPED.has(l.display))

/** A Panel's served consensus (in its served tone once decided; a pending one is neutral), `<decided> of <expected>
 * lanes decided`, the served shortfall and, when a lane disagrees, the fixed `A lane disagrees.` (vendor and model
 * names stay in the Inspector). */
export function PanelLine({ panel, taxonomy }: { panel: PanelV2; taxonomy: Tax }) {
  const counted = typeof panel.expected_lanes === 'number' && typeof panel.decided_lanes === 'number'
  const missing = counted ? (panel.expected_lanes ?? 0) - panel.lanes.length : 0
  const tone = panel.consensus === 'pending' ? undefined : verdictTone(taxonomy, panel.consensus)
  return <p className="fc2-pn">
    <span key="c" className="fc2-pn-cons" data-tone={tone}>{`Consensus: ${verdictLabel(taxonomy, panel.consensus)}`}</span>
    {counted ? <span key="n">{`${panel.decided_lanes} of ${panel.expected_lanes} lanes decided`}</span> : null}
    {missing > 0 ? <span key="m">{`${plural(missing, 'lane', 'lanes')} missing`}</span> : null}
    {panel.has_disagreement ? <span key="d" className="fc2-pn-note">{'A lane disagrees.'}</span> : null}
  </p>
}

/** A Panel: its line and its lanes (`all`: every lane, else only the undecided ones). */
export function Panel({ unit, taxonomy, all }: { unit: UnitDetailV2 & { panel: PanelV2 }; taxonomy: Tax; all: boolean }) {
  const lanes = aiLanes(unit)
  const shown = all ? lanes : undecided(lanes)
  return <>{[<PanelLine key="p" panel={unit.panel} taxonomy={taxonomy} />, shown.length > 0 ? <PanelRows key="l" shown={shown} all={lanes} taxonomy={taxonomy} /> : null]}</>
}

export const hasPanel = (u: UnitDetailV2): u is UnitDetailV2 & { panel: PanelV2 } => u.panel !== null

/** One check's outcome in a round, as the server decided it: the stop that governs it (`check_display`), else its
 * verdict; null when it has neither. */
export function checkOutcome(r: RoundV2, phase: string, taxonomy: Tax): { glyph: ReactNode; word: string; ok: boolean } | null {
  const stopped = displayView(r.check_display?.[phase])
  if (stopped !== null) return { glyph: <StateMark view={stopped} />, word: capitalized(stopped.word), ok: false }
  const v = r.verdicts[phase]
  if (v === undefined) return null
  const tone = verdictTone(taxonomy, v)
  return { glyph: <ToneGlyph tone={tone} />, word: verdictLabel(taxonomy, v), ok: tone === 'ok' }
}

/** While a Build retry runs and AI Verification has nothing in its round: the previous round's checks that were
 * not green (what the retry answers), check phases first. */
export function waitingPhases(unit: UnitDetailV2, taxonomy: Tax): string[] {
  const prev = unit.rounds.length > 1 ? unit.rounds.at(-2) : undefined
  if (prev === undefined || unit.panel !== null || aiLanes(unit).length > 0) return []
  return phaseOrder([...Object.keys(prev.verdicts), ...Object.keys(prev.check_display ?? {})]).filter(p => checkOutcome(prev, p, taxonomy)?.ok === false)
}

/** `Round N · ✕ Code Check Rejected`: the previous round's number, then each check that was not green. */
export function WaitingLine({ unit, taxonomy }: { unit: UnitDetailV2; taxonomy: Tax }) {
  const open = waitingPhases(unit, taxonomy)
  const prev = unit.rounds.at(-2)
  if (open.length === 0 || prev === undefined) return null
  return <p className="fc2-ctx" data-round={prev.index}>
    <span key="r">{`Round ${prev.index} \u00b7`}</span>
    {open.map(p => {
      const said = checkOutcome(prev, p, taxonomy)
      return said === null ? null : <Was key={p} glyph={said.glyph} word={`${phaseName(taxonomy, p)} ${said.word}`} />
    })}
  </p>
}
