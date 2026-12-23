// The one mapping from served states to shape, tone and word. A diamond is a human gate, a clock a passive wait, a ring
// something not started (or a code this client does not know), a cross a failure.
import { INSPECTOR_STAGES } from '../api/routes'
import { taxonomyLabel } from '../api/v2'
import type { FramingStepV2, TaxonomyResponse, UnitDetailV2, UnitSummaryV2 } from '../types/api.generated'
import { Glyph } from './Glyph'
import type { GlyphKind } from './Glyph'

type StageState = UnitSummaryV2['spine'][number]
type Tax = TaxonomyResponse | null | undefined
/** The Merge Gate's place in a unit's `spine`. */
const GATE = 3
export type StateView = Readonly<{ glyph: GlyphKind; tone: 'ok' | 'bad' | 'warn' | 'info' | 'muted'; word: string }>

const RUNNING: StateView = { glyph: 'running', tone: 'info', word: 'running' }
const SKIPPED: StateView = { glyph: 'dash', tone: 'muted', word: 'skipped' }
const ATTENTION: StateView = { glyph: 'dia', tone: 'warn', word: 'needs attention' }
const NEEDS_INPUT: StateView = { glyph: 'dia', tone: 'warn', word: 'needs input' }
const AWAITING: StateView = { glyph: 'dia', tone: 'warn', word: 'awaiting approval' }
const QUEUED: StateView = { glyph: 'clock', tone: 'muted', word: 'queued' }
const WAITING: StateView = { glyph: 'clock', tone: 'muted', word: 'waiting' }
const BLOCKED: StateView = { glyph: 'x', tone: 'bad', word: 'blocked' }
const UNKNOWN: StateView = { glyph: 'ring', tone: 'muted', word: 'unknown' }

const viewIn = <V,>(views: Readonly<Record<string, V>>, code: unknown): V | undefined =>
  (typeof code === 'string' && Object.hasOwn(views, code) ? views[code] : undefined)

/** `needs input` → `Needs input`: a state word as visible text. */
export const capitalized = (word: string): string => `${word.charAt(0).toUpperCase()}${word.slice(1)}`

const STAGE_VIEW: Readonly<Record<StageState, StateView>> = {
  pending: { glyph: 'ring', tone: 'muted', word: 'pending' },
  running: RUNNING,
  pass: { glyph: 'check', tone: 'ok', word: 'passed' },
  fail: { glyph: 'x', tone: 'bad', word: 'rejected' },
  warn: ATTENTION,
  skipped: SKIPPED,
  needs_input: NEEDS_INPUT,
}

/** What refines a stage state: its served `stage_hints` code, `null` when the unit serves hints but none for it, or
 * `undefined` when none are served (an older backend: `pending` claims neither a wait nor an untouched stage). */
export type StageHint = string | null | undefined
/** The hint of a Merge Gate whose CI evidence is historical. */
export const UNCONFIRMED = 'unconfirmed'
const PENDING_VIEW: Readonly<Record<string, StateView>> = { waiting: WAITING, [UNCONFIRMED]: { glyph: 'ring', tone: 'muted', word: 'unconfirmed' } }
const NOT_STARTED: StateView = { glyph: 'ring', tone: 'muted', word: 'not started' }

/** Glyph, tone and word of one served stage state. */
export function stageView(state: string, hint?: StageHint): StateView {
  if (state === 'pending' && hint !== undefined) return viewIn(PENDING_VIEW, hint) ?? NOT_STARTED
  if (state === 'fail' && hint === 'blocked') return BLOCKED
  return viewIn(STAGE_VIEW, state) ?? UNKNOWN
}

export const stageStateWord = (state: StageState, hint?: StageHint): string => stageView(state, hint).word

interface Hinted { readonly stage_hints?: unknown }

/** The served hint of one unit stage. */
export function hintOf(unit: Hinted, stage: string): StageHint {
  const hints = unit.stage_hints
  return typeof hints === 'object' && hints !== null ? viewIn(hints as Record<string, string>, stage) ?? null : undefined
}

/** The hints of a unit's four stages, in served `spine` order. */
export const stageHints = (unit: Hinted): StageHint[] => INSPECTOR_STAGES.slice(2).map(s => hintOf(unit, s))

/** The Merge Gate's own word: the served `merge_state` label (`Held`, `Ready to merge`, …). Null when none is served, or
 * when `not_started` would contradict a stage that already has a result. */
export function gateWord(unit: { readonly merge_state?: unknown }, status: string | undefined, taxonomy: Tax): string | null {
  const code = unit.merge_state
  return typeof code !== 'string' || (code === 'not_started' && status !== 'pending') ? null : taxonomyLabel(taxonomy, 'merge_states', code)
}

const stageOf = (unit: UnitDetailV2, stage: string) => unit.stage_flow.find(s => s.stage === stage)

/** What a stage that has not started waits for. */
const IDLE = {
  build: 'Not started. Build begins when the unit is planned.',
  mechanical_verification: 'Not started. It runs the approved harness commands and the Formal Check when Build finishes.',
  ai_verification: 'Not started. Code Check and Behavior Check run after Mechanical Verification.',
} as const

/** The line of a stage with nothing served to list: its `IDLE` line only while it has not started, else its own state. */
export function stageIdle(unit: UnitDetailV2, stage: keyof typeof IDLE): string {
  const s = stageOf(unit, stage)
  const status = s?.status ?? 'pending'
  const hint = hintOf(unit, stage)
  if (status === 'pending' && unit.rounds.length > 1) return 'Not started in this round yet.'
  if (status === 'pending' && hint !== 'waiting') return IDLE[stage]
  return `${s?.label ?? taxonomyLabel(null, 'stages', stage)} ${stageStateWord(status, hint)}. No details are available.`
}

/** The copy of a unit served without a Merge Gate: `Not started…` only while its served `merge_gate` stage is
 *  pending (or absent) and no other `merge_state` is served; a merged unit (an older gateway) reads as settled. */
export const GATE_SETTLED = 'Merged. The Merge Gate settled when this change landed.'

export function gateIdle(unit: UnitDetailV2, taxonomy: Tax): string {
  if (unit.state === 'merged') return GATE_SETTLED
  const status = stageOf(unit, 'merge_gate')?.status ?? 'pending'
  const word = unit.merge_state === 'not_started' ? null : gateWord(unit, status, taxonomy)
  if (status === 'pending' && word === null) return 'Not started. CI, reviews and branch freshness are checked after AI Verification.'
  return `Merge Gate ${word?.toLowerCase() ?? stageStateWord(status)}.`
}

const DISPLAY_VIEW: Readonly<Record<string, StateView>> = { needs_input: NEEDS_INPUT, awaiting: AWAITING, queued: QUEUED, waiting: WAITING, blocked: BLOCKED }

/** The view of a served `display_status` (a card, a lane, an earlier run); null when absent or unknown: its raw status
 * and verdict then speak for it. */
export const displayView = (code: unknown): StateView | null => viewIn(DISPLAY_VIEW, code) ?? null

type FramingStatus = FramingStepV2['status']

const FRAMING_VIEW: Readonly<Record<FramingStatus, StateView>> = {
  pending: QUEUED,
  running: RUNNING,
  pass: { glyph: 'check', tone: 'ok', word: 'done' },
  awaiting: AWAITING,
  warn: ATTENTION,
  fail: BLOCKED,
  skipped: SKIPPED,
  needs_input: NEEDS_INPUT,
}

/** Glyph, tone and word of one served Define / Design step status. */
export const framingStepView = (status: string): StateView => viewIn(FRAMING_VIEW, status) ?? UNKNOWN

const LEGACY_FRAMING: Readonly<Record<string, FramingStatus>> = { done: 'pass', queued: 'pending', attention: 'warn' }

/** An older gateway's served `framing` code (`done`, `queued`, `attention`, …) as a step status; none yet is queued. */
export const legacyFramingStatus = (code: string | null): string => (code === null ? 'pending' : viewIn(LEGACY_FRAMING, code) ?? code)

/** One served Define / Design step status as its tone-coloured glyph; decorative (its row or tab names the state). */
export function FramingGlyph({ status }: { status: string }) {
  const v = framingStepView(status)
  return <span className="fc2-spine-step" data-tone={v.tone} data-state={status}><Glyph kind={v.glyph} label={null} /></span>
}

/** One served state as its tone-coloured shape glyph; decorative unless `label` names it. */
export function StateGlyph({ state, hint, label }: { state: StageState; hint?: StageHint; label?: string | undefined }) {
  const v = stageView(state, hint)
  return <span className="fc2-spine-step" data-tone={v.tone} data-state={state}>
    <Glyph kind={v.glyph} label={label ?? null} />
  </span>
}

/** What names a spine: each stage's label and hint, and the Merge Gate's own word (last stage) over its state word. */
export interface SpineView { readonly states: readonly StageState[]; readonly labels: readonly string[]; readonly hints?: readonly StageHint[]; readonly gate?: string | null }

/** A unit's four stages as its spine shows them, labelled from the taxonomy. */
export const unitSpine = (unit: Hinted & Pick<UnitSummaryV2, 'spine'> & { readonly merge_state?: unknown }, taxonomy: Tax): SpineView => ({
  states: unit.spine, hints: stageHints(unit), labels: INSPECTOR_STAGES.slice(2).map(code => taxonomyLabel(taxonomy, 'stages', code)),
  gate: gateWord(unit, unit.spine[GATE], taxonomy),
})

/** A spine in words: "<label> <state>, …", oldest first. */
export const spineName = ({ states, labels, hints = [], gate = null }: SpineView): string =>
  states.map((s, i) => `${labels[i] ?? `Stage ${i + 1}`} ${i === GATE && gate !== null ? gate.toLowerCase() : stageStateWord(s, hints[i])}`).join(', ')

/** The micro-spine: one glyph per served stage state, oldest first; the whole spine is one image named by `spineName`. */
export function Spine(view: SpineView) {
  return <span className="fc2-spine" role="img" aria-label={spineName(view)}>
    {view.states.map((s, i) => <StateGlyph key={String(i)} state={s} hint={view.hints?.[i]} />)}
  </span>
}
