// A2 Calm Signal Spine (DESIGN.md sidebar addendum): stage tones, default detail stage, Git icon
// kind / tone, retry chip, lane glyphs, the shared Phase 1 / 1b strip and panel-quote dedup.
import type { Card, FramingSteps, LooseCard, Unit, UnitFlow, UnitGate, WorkstreamUnits } from '../types/domain'
import { arrayOr, fieldOf } from './barrier'
import { REJECT_VERDICTS } from './constants'
import { statusBucket } from './workstreams'

/** Semantic tone of one spine stage: green pass, red reject, amber human action, blue running. */
export type StageTone = 'ok' | 'bad' | 'warn' | 'run' | 'wait'

/** A spine stage whose contextual detail strip can open beneath the spine. */
export type UnitStage = 'build' | 'checks' | 'code' | 'behavior' | 'gate' | 'history'

export const UNIT_STAGES: readonly UnitStage[] = ['build', 'checks', 'code', 'behavior', 'gate', 'history']

const STAGE_TONE: Readonly<Record<string, StageTone>> = { done: 'ok', merged: 'ok', fast: 'ok', attention: 'bad', needs_input: 'warn', ready: 'warn', running: 'run' }

const TONE_RANK: Readonly<Record<StageTone, number>> = { ok: 0, wait: 1, run: 2, warn: 3, bad: 4 }

const own = <T>(table: Readonly<Record<string, T>>, key: unknown): T | undefined => (typeof key === 'string' && Object.hasOwn(table, key) ? table[key] : undefined)

export const stageTone = (state: unknown): StageTone => own(STAGE_TONE, state) ?? 'wait'

/** The parallel Code | Behavior split reads the more urgent of its two tiles; ok only when both pass. */
export function splitTone(diff: unknown, bb: unknown): StageTone {
  const a = stageTone(diff)
  const b = stageTone(bb)
  return TONE_RANK[a] >= TONE_RANK[b] ? a : b
}

const CHECKS_TONE: Readonly<Record<string, StageTone>> = { pass: 'ok', fail: 'bad', pending: 'warn' }

export const checksTone = (status: unknown, fastPath: unknown): StageTone => (fastPath === true ? 'ok' : own(CHECKS_TONE, status) ?? 'wait')

/** Merged reads green, a local branch ready to publish amber (human action), anything else waits. */
export const gateTone = (gate: Pick<UnitGate, 'state'> | null | undefined): StageTone => (gate?.state === 'merged' ? 'ok' : gate?.state === 'ready' ? 'warn' : 'wait')

const PHASE_STAGE: Readonly<Record<string, UnitStage>> = { implement: 'build', 'verify-diff': 'code', 'verify-blackbox': 'behavior' }

export const stageOfPhase = (phase: unknown): UnitStage | null => own(PHASE_STAGE, phase) ?? null

export const isUnitStage = (v: unknown): v is UnitStage => typeof v === 'string' && (UNIT_STAGES as readonly string[]).includes(v)

// The stage whose detail strip opens by itself: the first current-round card that needs the user,
// then blocked Automated Checks, then a branch ready to publish. Running and passing units stay calm.
export function defaultUnitStage(urgentPhases: unknown, checksStatus: unknown, publishReady: unknown): UnitStage | '' {
  for (const phase of arrayOr(urgentPhases)) {
    const stage = stageOfPhase(phase)
    if (stage) return stage
  }
  if (checksStatus === 'fail') return 'checks'
  return publishReady === true ? 'gate' : ''
}

const URGENT_FLOW = new Set(['attention', 'needs_input'])

/** Phases whose spine node is rejected / blocked or waits for the user, in spine order. */
export function flowUrgentPhases(flow: Pick<UnitFlow, 'impl' | 'diff' | 'bb'> | null | undefined): string[] {
  if (!flow) return []
  const nodes: Array<[string, unknown]> = [['implement', flow.impl], ['verify-diff', flow.diff], ['verify-blackbox', flow.bb]]
  return nodes.filter(([, state]) => typeof state === 'string' && URGENT_FLOW.has(state)).map(([phase]) => phase)
}

/** Semantic Git glyph: merged PR, open PR, or a local / pre-PR branch. */
export type GitKind = 'merge' | 'pr' | 'branch'

export function unitGitKind(unit: { kind?: unknown; merged?: unknown } | null | undefined): GitKind {
  if (unit?.merged === true) return 'merge'
  return unit?.kind === 'pr' ? 'pr' : 'branch'
}

const GIT_TONE: Readonly<Record<string, StageTone>> = { ok: 'ok', bad: 'bad', warn: 'warn', info: 'run' }

/** The Git icon wears its unit badge's tone (`info` running reads blue); unknown tones stay muted. */
export const unitGitTone = (badgeTone: unknown): StageTone | 'muted' => own(GIT_TONE, badgeTone) ?? 'muted'

/** The single home of a unit's retry count: the `↻ n/m` chip on the Build stage. */
export const retryChip = (r: Pick<NonNullable<UnitFlow['retry']>, 'n' | 'max'>) => `↻ ${r.n}${r.max ? `/${r.max}` : ''}`

/** One verification-panel lane as a vendor glyph on a Code / Behavior tile. */
export interface LaneMark {
  vendor: string
  mark: string
  tone: StageTone
}

const LANE_MARK: Readonly<Record<string, readonly [string, StageTone]>> = { pass: ['✓', 'ok'], reject: ['✕', 'bad'], inconclusive: ['?', 'warn'] }

// A lane counts as decided only once its card is done; anything else is still running (`…`).
export function laneMarks(lanes: unknown, phase: string): LaneMark[] {
  return arrayOr(lanes).filter(l => fieldOf(l, 'phase') === phase).map((l): LaneMark => {
    const decided = fieldOf(l, 'status') === 'done' ? own(LANE_MARK, fieldOf(l, 'bucket')) : undefined
    const [mark, tone] = decided ?? ['…', 'run']
    return { vendor: String(fieldOf(l, 'vendor') || 'unknown'), mark, tone }
  })
}

/** One step of the collapsible shared Phase 1 / 1b strip. */
export interface Phase1Item {
  key: string
  label: string
  tone: StageTone
}

const STEP_TONE: Readonly<Record<string, StageTone>> = { done: 'ok', running: 'run', attention: 'bad', awaiting: 'warn' }

const stepTone = (state: unknown): StageTone => own(STEP_TONE, state) ?? 'wait'

function reportItem(define: unknown, reportExists: unknown): Phase1Item {
  const ready = reportExists === true
  return { key: 'report', label: ready ? 'Report ready' : 'Report pending', tone: ready ? 'ok' : stepTone(define) }
}

function framingItems(define: string | null, design: string | null): Phase1Item[] {
  const items: Phase1Item[] = []
  if (define) items.push({ key: 'define', label: 'Define', tone: stepTone(define) })
  if (design && design !== 'skipped') items.push({ key: 'design', label: design === 'awaiting' ? 'Design · needs approval' : 'Design', tone: stepTone(design) })
  return items
}

// Investigations show `Report ready` / `Report pending`; everything else shows `Define` plus an
// optional `Design` (never a skipped one). `attn` tints the strip amber while Design awaits approval.
export function phase1Strip(framing: Pick<FramingSteps, 'define' | 'design'> | null | undefined, mode: { kind?: unknown; reportExists?: unknown } | null | undefined) {
  const define = framing?.define ?? null
  const design = framing?.design ?? null
  if (mode?.kind === 'investigate') return { items: [reportItem(define, mode.reportExists)], attn: false }
  return { items: framingItems(define, design), attn: design === 'awaiting' }
}

/** Sidebar `All` / `Active` pill counts: workstreams in scope and those not yet completed. */
export function workstreamFilterCounts(states: unknown) {
  const all = arrayOr(states)
  return { all: all.length, active: all.filter(s => s !== 'completed').length }
}

const isCount = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 0

/** Unresolved attention behind the Active pill's amber dot: the backend count, else the local one. */
export const hotAttention = (backend: unknown, local: unknown): number => (isCount(backend) ? backend : isCount(local) ? local : 0)

const norm = (v: unknown) => (typeof v === 'string' ? v.trim() : '')

// A disagreeing panel's verbatim dissent quote is redundant when a rejected lane card of the same
// panel, rendered beside it, already quotes the identical summary (`reason above`).
export function shouldShowPanelQuote(panel: unknown, spotCards: unknown): boolean {
  const quote = norm(fieldOf(fieldOf(panel, 'dissent'), 'quote'))
  if (!quote) return false
  const id = String(fieldOf(panel, 'id') ?? '')
  if (!id) return true
  return !arrayOr(spotCards).some(c =>
    String(fieldOf(c, 'panel_id') ?? '') === id &&
    REJECT_VERDICTS.has(norm(fieldOf(c, 'verdict')).toLowerCase()) &&
    norm(fieldOf(c, 'summary')) === quote)
}

/** The sidebar's one `/cards` request: always scoped to a focused session, never unscoped. */
export interface SidebarCardsRequest {
  readonly enabled: boolean
  readonly queryKey: readonly ['factonio', 'cards', string]
  readonly path: `/cards?session_id=${string}` | null
}

const UNFOCUSED_CARDS: SidebarCardsRequest = { enabled: false, queryKey: ['factonio', 'cards', '__unfocused__'], path: null }

/** A blank, missing or non-string session disables the query instead of widening it to every session. */
export function sidebarCardsRequest(sessionId: unknown): SidebarCardsRequest {
  const id = typeof sessionId === 'string' ? sessionId.trim() : ''
  if (!id) return UNFOCUSED_CARDS
  return { enabled: true, queryKey: ['factonio', 'cards', id], path: `/cards?session_id=${encodeURIComponent(id)}` }
}

// The sidebar's `All` / `Active` pills: `open` keeps every card that is not cleanly done.
export const SIDEBAR_FILTERS = ['all', 'open']

/** Cards the pane shows under a sidebar pill: `open` drops cleanly done cards, anything else keeps all. */
export function sidebarCards(scoped: readonly Card[], byTenant: ReadonlyMap<string, LooseCard[]>, filter: string): Card[] {
  if (filter !== 'open') return [...scoped]
  return scoped.filter(c => statusBucket(c, byTenant.get(c.tenant || '') || []) !== 'done')
}

const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

/** Initiative badges are human actions: Sentence case and amber (`warn`). */
export const initiativeBadge = (badge: { text: string } | null | undefined) => (badge ? { tone: 'warn', text: capitalize(badge.text) } : null)

// A local branch's gate reads `Publish PR`; a unit waiting on its human wears the amber
// `Ready to publish` badge (and Git icon), never the blue running tone.
function spineUnit(u: Unit): Unit {
  const gate = u.flow.gate.label === 'Publish' ? { ...u.flow.gate, label: 'Publish PR' } : u.flow.gate
  const human = u.state === 'human'
  return { ...u, tone: human ? 'warn' : u.tone, badge: human ? 'Ready to publish' : u.badge, flow: { ...u.flow, gate } }
}

// The Phase 1 strip folds once its shared cards are done, units or not; it stays open while a
// shared card is in flight or Design awaits approval.
function phase1Open(part: WorkstreamUnits, wsCards: Card[]): boolean {
  if (part.units.length) return part.framing.defaultOpen
  return part.framing.design === 'awaiting' || part.sharedCards.some(c => statusBucket(c, wsCards) !== 'done')
}

/** The A2 spine view of a workstream partition (`partitionWorkstreamUnits`). */
export function spinePartition(part: WorkstreamUnits, wsCards: Card[]): WorkstreamUnits {
  return { ...part, framing: { ...part.framing, defaultOpen: phase1Open(part, wsCards) }, units: part.units.map(spineUnit) }
}
