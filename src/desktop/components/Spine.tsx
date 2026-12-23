// The one mapping from served states to shape, tone and word. A diamond is a human gate, a clock a passive wait, a ring
// something not started (or a code this client does not know), a cross a failure.
import { INSPECTOR_STAGES } from '../api/routes'
import type { FramingStepV2, UnitDetailV2, UnitSummaryV2 } from '../types/api.generated'
import { Glyph } from './Glyph'
import type { GlyphKind } from './Glyph'

type StageState = UnitSummaryV2['spine'][number]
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

/** The copy of a unit served without a Merge Gate: `Not started…` only while its served `merge_gate` stage is
 *  pending (or absent); a merged unit (an older gateway) reads as settled, any other stage by its state word. */
export const GATE_SETTLED = 'Merged. The Merge Gate settled when this change landed.'

export function gateIdle(unit: UnitDetailV2): string {
  if (unit.state === 'merged') return GATE_SETTLED
  const status = unit.stage_flow.find(s => s.stage === 'merge_gate')?.status ?? 'pending'
  return status === 'pending' ? 'Not started. CI, reviews and branch freshness are checked after AI Verification.' : `Merge Gate ${stageStateWord(status)}.`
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

/** A spine in words: "<label> <state>, …", oldest first, each state refined by its `hints` entry. */
export const spineName = (states: readonly StageState[], labels: readonly string[], hints: readonly StageHint[] = []): string =>
  states.map((s, i) => `${labels[i] ?? `Stage ${i + 1}`} ${stageStateWord(s, hints[i])}`).join(', ')

/**
 * The micro-spine: one glyph per served stage state, oldest first, each refined by its `hints` entry. `labels` are the
 * served stage labels (taxonomy `stages`); the whole spine is one image named by `spineName`.
 */
export function Spine({ states, labels, hints = [] }: { states: readonly StageState[]; labels: readonly string[]; hints?: readonly StageHint[] }) {
  return <span className="fc2-spine" role="img" aria-label={spineName(states, labels, hints)}>
    {states.map((s, i) => <StateGlyph key={String(i)} state={s} hint={hints[i]} />)}
  </span>
}
