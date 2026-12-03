// Sidebar Signal Spine (DESIGN.md sidebar addendum): stage tones, default detail stage, Git icon
// kind / tone, retry chip, lane glyphs, the shared framing strip and panel-quote dedup.
import type { Card, FramingSteps, LooseCard, PrRef, Unit, UnitFlow, UnitGate, WorkstreamPanel, WorkstreamUnits } from '../types/domain'
import { arrayOr, fieldOf } from './barrier'
import { posInt } from './cards'
import { REJECT_VERDICTS } from './constants'
import { normalizeWirePhase } from './formatters'
import { isUnresolvedBlock, isUnresolvedInconclusive, isUnresolvedReject, scopedBucket, statusBucket } from './workstreams'
import type { TenantMeta, TrailByTenant } from './workstreams'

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

// Pending checks are running (blue sweep, `Running` pill); a blocked unit's amber hold lives on its Held callout.
const CHECKS_TONE: Readonly<Record<string, StageTone>> = { pass: 'ok', fail: 'bad', pending: 'run', running: 'run', queued: 'wait' }

export const checksTone = (status: unknown, fastPath: unknown): StageTone => (fastPath === true ? 'ok' : own(CHECKS_TONE, status) ?? 'wait')

const GATE_TONE: Readonly<Record<string, StageTone>> = { merged: 'ok', ready: 'warn', running: 'run' }

/** Merged reads green, a local branch ready to publish amber (human action), a running gate blue, anything else waits. */
export const gateTone = (gate: Pick<UnitGate, 'state'> | null | undefined): StageTone => own(GATE_TONE, gate?.state) ?? 'wait'

const PHASE_STAGE: Readonly<Record<string, UnitStage>> = { implement: 'build', 'verify-diff': 'code', 'verify-blackbox': 'behavior' }

export const stageOfPhase = (phase: unknown): UnitStage | null => own(PHASE_STAGE, normalizeWirePhase(phase)) ?? null

/** The cards of one spine stage, whichever era (canonical or legacy) spelled their wire phase. */
export const cardsOfStage = (cards: readonly Card[], stage: UnitStage): Card[] => cards.filter(c => stageOfPhase(c?.phase) === stage)

export const isUnitStage = (v: unknown): v is UnitStage => typeof v === 'string' && (UNIT_STAGES as readonly string[]).includes(v)

// The stage whose detail strip opens by itself: the first current-round card that needs the user,
// then blocked Mechanical Verification, then a branch ready to publish. Running and passing units stay calm.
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
  return arrayOr(lanes).filter(l => normalizeWirePhase(fieldOf(l, 'phase')) === normalizeWirePhase(phase)).map((l): LaneMark => {
    const decided = fieldOf(l, 'status') === 'done' ? own(LANE_MARK, fieldOf(l, 'bucket')) : undefined
    const [mark, tone] = decided ?? ['…', 'run']
    return { vendor: String(fieldOf(l, 'vendor') || 'unknown'), mark, tone }
  })
}

/** One step of the collapsible shared framing strip (Define / Design). */
export interface FramingStripItem {
  key: string
  label: string
  tone: StageTone
}

const STEP_TONE: Readonly<Record<string, StageTone>> = { done: 'ok', running: 'run', attention: 'bad', awaiting: 'warn' }

const stepTone = (state: unknown): StageTone => own(STEP_TONE, state) ?? 'wait'

function reportItem(define: unknown, reportExists: unknown): FramingStripItem {
  const ready = reportExists === true
  return { key: 'report', label: ready ? 'Report ready' : 'Report pending', tone: ready ? 'ok' : stepTone(define) }
}

function framingItems(define: string | null, design: string | null): FramingStripItem[] {
  const items: FramingStripItem[] = []
  if (define) items.push({ key: 'define', label: 'Define', tone: stepTone(define) })
  if (design && design !== 'skipped') items.push({ key: 'design', label: design === 'awaiting' ? 'Design · needs approval' : 'Design', tone: stepTone(design) })
  return items
}

// Investigations show `Report ready` / `Report pending`; everything else shows `Define` plus an
// optional `Design` (never a skipped one). `attn` tints the strip amber while Design awaits approval.
export function framingStrip(framing: Pick<FramingSteps, 'define' | 'design'> | null | undefined, mode: { kind?: unknown; reportExists?: unknown } | null | undefined) {
  const define = framing?.define ?? null
  const design = framing?.design ?? null
  if (mode?.kind === 'investigate') return { items: [reportItem(define, mode.reportExists)], attn: false }
  return { items: framingItems(define, design), attn: design === 'awaiting' }
}

/** The framing strip runs (breathing dot + sweep) while any of its steps is running. */
export const isFramingRunning = (items: readonly FramingStripItem[]): boolean => items.some(i => i.tone === 'run')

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

/**
 * Cards the pane shows under a sidebar pill: `open` drops cleanly done cards, anything else keeps all.
 * `held` tenants (all cards done, yet a unit is still held by a panel or Mechanical Verification) stay whole.
 * Each tenant's GET /cards `workstreams` meta and /trail rows settle cards of merged PR units.
 */
export function sidebarCards(scoped: readonly Card[], byTenant: ReadonlyMap<string, LooseCard[]>, filter: string, held: ReadonlySet<string> = new Set(), workstreams?: TenantMeta, trailByTenant?: TrailByTenant): Card[] {
  if (filter !== 'open') return [...scoped]
  return scoped.filter(c => held.has(c.tenant || '') || scopedBucket(c, byTenant, workstreams, trailByTenant) !== 'done')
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

// The framing strip folds once its shared cards are done, units or not; it stays open while a
// shared card is in flight or Design awaits approval.
function framingStripOpen(part: WorkstreamUnits, wsCards: Card[]): boolean {
  if (part.units.length) return part.framing.defaultOpen
  return part.framing.design === 'awaiting' || part.sharedCards.some(c => statusBucket(c, wsCards) !== 'done')
}

/** The Signal Spine view of a workstream partition (`partitionWorkstreamUnits`). */
export function spinePartition(part: WorkstreamUnits, wsCards: Card[]): WorkstreamUnits {
  return { ...part, framing: { ...part.framing, defaultOpen: framingStripOpen(part, wsCards) }, units: part.units.map(spineUnit) }
}

// The panel footer goes flat (no vendor chips, no nested strip) only when every lane card already
// renders above it and no expected lane is missing; anything else keeps the full diagnostic strip.
export function shouldInlinePanelFooter(panel: WorkstreamPanel | null | undefined, renderedCards: readonly Card[]): boolean {
  if (!panel || !panel.lanes.length || panel.reason || panel.missingLaneIds?.length) return false
  const ids = new Set(renderedCards.map(c => c.id))
  return panel.lanes.every(l => ids.has(l.cardId))
}

const repoLow = (r: unknown) => (typeof r === 'string' ? r.trim().toLowerCase() : '')

/** A spotlight card drops its PR chip when it points at the unit's own PR (shown once on the unit). */
export function shouldHideCardPrLink(cardPr: PrRef | null | undefined, unit: { kind?: unknown; repo?: unknown; number?: unknown } | null | undefined): boolean {
  if (unit?.kind !== 'pr' || !posInt(unit.number)) return false
  const n = cardPr?.number
  if (!posInt(n) || n !== unit.number) return false
  const a = repoLow(cardPr?.repo)
  const b = repoLow(unit.repo)
  return !a || !b || a === b
}

const VERDICT_LABEL: Readonly<Record<string, string>> = {
  pass: 'Passed', passed: 'Passed', reject: 'Rejected', rejected: 'Rejected', changes_requested: 'Rejected', inconclusive: 'Inconclusive',
  pending: 'Pending', blocked: 'Blocked', held: 'Held', queued: 'Queued', running: 'Running', waiting: 'Waiting', skipped: 'Skipped', done: 'Done'
}

const firstUpper = (v: unknown) => (typeof v === 'string' ? capitalize(v.trim()) : '')

/** A wire verdict as Title Case display copy (`reject` → `Rejected`); `data-verdict` keeps the wire value. */
export const verdictLabel = (verdict: unknown): string => own(VERDICT_LABEL, typeof verdict === 'string' ? verdict.trim().toLowerCase() : verdict) ?? firstUpper(verdict)

const KIND_LABEL: Readonly<Record<string, string>> = {
  rejected: 'Rejected', 'needs input': 'Needs reply', needs_input: 'Needs reply', held: 'Held', error: 'Error', blocked: 'Blocked', triage: 'Triage', missing: 'Missing', disagree: 'Disagree'
}

/** A callout's calm Sentence case prefix (`needs_input` → `Needs reply`); `data-kind` keeps the wire key. */
export const calloutKindLabel = (kind: unknown): string => own(KIND_LABEL, typeof kind === 'string' ? kind.trim().toLowerCase() : kind) ?? firstUpper(kind)

// Option B collapsed Workstream Two-Line Signal Header: Row 1 carries one status badge (the worst /
// most actionable state), Row 2 the unit progress (or framing copy) and the quiet mode label.

/** The collapsed Row 1 status badge. */
export interface CollapsedStatus {
  text: string
  tone: StageTone
  running: boolean
}

/** One progress-bar segment: a spawned unit's tone, or a neutral planned-but-unspawned track. */
export interface CollapsedSegment {
  tone: StageTone | 'unspawned'
  label: string
}

export type CollapsedBarMode = 'none' | 'segments' | 'continuous'

/** Collapsed Row 2 unit progress (`totalUnits === 0` renders framing copy instead). */
export interface CollapsedProgress {
  doneUnits: number
  totalUnits: number
  allDone: boolean
  barMode: CollapsedBarMode
  segments: CollapsedSegment[]
  pct: number
  breakdown: string | null
}

/** The collapsed header view model: status badge, progress and (unitless) framing note. */
export interface CollapsedWorkstreamView {
  status: CollapsedStatus
  progress: CollapsedProgress
  note: string | null
}

export type CollapsedUnit = Pick<Unit, 'state' | 'badge' | 'tone' | 'merged' | 'isComplete' | 'title' | 'cards'>

/** Everything the collapsed header derives from (`Workstream.tsx` gathers it). */
export interface CollapsedHeaderInput {
  wsState: string
  wsCards: Card[]
  part: { units: readonly CollapsedUnit[]; sharedCards: readonly Card[]; framing: Pick<FramingSteps, 'define' | 'design'> }
  mode: { kind?: unknown; reportExists?: unknown } | null | undefined
  meta?: unknown
  humanBadge: { text: string } | null | undefined
}

const isPlannedCount = (v: unknown): v is number => posInt(v) && Number.isSafeInteger(v)

/** GET /cards `planned_units`: a strict positive safe integer, never for read-only investigations. */
export function validPlannedUnits(wsMeta: unknown, modeKind: unknown): number | null {
  if (modeKind === 'investigate') return null
  const v = fieldOf(wsMeta, 'planned_units')
  return isPlannedCount(v) ? v : null
}

/** A unit's progress segment tone: its badge tone, `info` running reads blue, anything else waits. */
export const unitSegmentTone = (unit: Pick<Unit, 'tone'>): StageTone => own(GIT_TONE, unit.tone) ?? 'wait'

const collapsed = (text: string, tone: StageTone): CollapsedStatus => ({ text, tone, running: tone === 'run' })

// Tier 1: the human's turn (`Needs reply` > `Ready to publish` > `Approve design`).
function humanTurnStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  if (i.humanBadge?.text) return collapsed(i.humanBadge.text, 'warn')
  return i.part.framing.design === 'awaiting' ? collapsed('Approve design', 'warn') : null
}

type CardTest = (c: Card, wsCards: Card[]) => boolean

const ATTENTION_TIERS: ReadonlyArray<readonly [string, StageTone, CardTest]> = [
  ['Rejected', 'bad', isUnresolvedReject], ['Blocked', 'bad', isUnresolvedBlock], ['Inconclusive', 'warn', isUnresolvedInconclusive]
]

// Tier 2: unresolved attention on an unmerged unit or a shared framing card; merged units are settled.
function attentionTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  const open = i.part.units.filter(u => !u.merged)
  for (const [text, tone, test] of ATTENTION_TIERS) {
    if (open.some(u => u.badge === text) || i.part.sharedCards.some(c => test(c, i.wsCards))) return collapsed(text, tone)
  }
  return i.wsState === 'attention' ? collapsed('Blocked', 'bad') : null
}

function framingRunningStatus(framing: CollapsedHeaderInput['part']['framing'], kind: unknown): CollapsedStatus | null {
  if (framing.define !== 'running' && framing.design !== 'running') return null
  if (kind === 'investigate') return collapsed('Investigating', 'run')
  return collapsed(framing.design === 'running' ? 'Designing' : 'Defining', 'run')
}

// A running card outside any merged unit still reads `Building` (defensive: an unpartitioned card).
function strayRunningStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  const settled = new Set<string>()
  for (const u of i.part.units) if (u.merged) for (const c of u.cards) settled.add(c.id)
  return i.wsCards.some(c => c.status === 'running' && !settled.has(c.id)) ? collapsed('Building', 'run') : null
}

// Tier 3: running units (`Building` > `Verifying`), then the running framing step.
function runningTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  const running = i.part.units.filter(u => u.state === 'running')
  if (running.length) return collapsed(running.some(u => u.badge === 'Building') ? 'Building' : 'Verifying', 'run')
  return framingRunningStatus(i.part.framing, i.mode?.kind) ?? strayRunningStatus(i)
}

// Define finished, no unit spawned yet and no Design still queued (never for investigations).
function isDefinedOnly(i: CollapsedHeaderInput): boolean {
  const { units, framing } = i.part
  return i.mode?.kind !== 'investigate' && !units.length && framing.define === 'done' && framing.design !== 'queued'
}

// Planned units not spawned yet keep the workstream out of Tier 5, so Row 1 agrees with Row 2's `n/total`.
const hasUnspawned = (i: CollapsedHeaderInput): boolean => (validPlannedUnits(i.meta, i.mode?.kind) ?? 0) > i.part.units.length

function isQueued(i: CollapsedHeaderInput): boolean {
  const { units, framing } = i.part
  return units.some(u => u.state === 'queued') || framing.define === 'queued' || framing.design === 'queued' || i.wsState === 'active' || hasUnspawned(i)
}

// Tier 4: waiting (`Waiting on CI` > `Defined` > `Queued`).
function waitingTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  if (i.part.units.some(u => !u.merged && u.state === 'gate_wait')) return collapsed('Waiting on CI', 'warn')
  if (isDefinedOnly(i)) return collapsed('Defined', 'wait')
  return isQueued(i) ? collapsed('Queued', 'wait') : null
}

// Tier 5: completed (`Report ready` > `Merged` > `Done`).
function completedTierStatus(i: CollapsedHeaderInput): CollapsedStatus {
  if (i.mode?.kind === 'investigate' && i.mode.reportExists === true) return collapsed('Report ready', 'ok')
  const { units } = i.part
  return collapsed(units.length && units.every(u => u.merged) ? 'Merged' : 'Done', 'ok')
}

/** The collapsed Row 1 badge in strict 5-tier precedence: human turn, attention, running, waiting, completed. */
export function collapsedWorkstreamStatus(i: CollapsedHeaderInput): CollapsedStatus {
  return humanTurnStatus(i) ?? attentionTierStatus(i) ?? runningTierStatus(i) ?? waitingTierStatus(i) ?? completedTierStatus(i)
}

// Breakdown words in signal order; badges outside the table (`Pending`) read `queued`.
const BREAKDOWN_ORDER = ['needs reply', 'ready to publish', 'rejected', 'blocked', 'inconclusive', 'merged', 'passed', 'building', 'verifying', 'waiting on CI', 'queued'] as const

const BREAKDOWN_OF_BADGE: Readonly<Record<string, string>> = {
  'Needs reply': 'needs reply', 'Ready to publish': 'ready to publish', Ready: 'ready to publish', Rejected: 'rejected', Blocked: 'blocked',
  Inconclusive: 'inconclusive', Merged: 'merged', Passed: 'passed', Building: 'building', Verifying: 'verifying', 'Waiting on CI': 'waiting on CI', Queued: 'queued'
}

const BREAKDOWN_MAX = 3

// Up to 3 non-zero parts in signal order; `awaiting build` keeps the last slot when present.
function unitBreakdown(units: readonly CollapsedUnit[], unspawned: number): string {
  const counts = new Map<string, number>()
  for (const u of units) {
    const k = own(BREAKDOWN_OF_BADGE, u.badge) ?? 'queued'
    counts.set(k, (counts.get(k) ?? 0) + 1)
  }
  const parts = BREAKDOWN_ORDER.filter(k => counts.has(k)).map(k => `${counts.get(k)} ${k}`)
  if (unspawned <= 0) return parts.slice(0, BREAKDOWN_MAX).join(' · ')
  return [...parts.slice(0, BREAKDOWN_MAX - 1), `${unspawned} awaiting build`].join(' · ')
}

const MAX_SEGMENTS = 6

const barModeOf = (total: number): CollapsedBarMode => (total === 0 ? 'none' : total <= MAX_SEGMENTS ? 'segments' : 'continuous')

function unitSegments(units: readonly CollapsedUnit[], unspawned: number): CollapsedSegment[] {
  const spawned = units.map((u): CollapsedSegment => ({ tone: unitSegmentTone(u), label: u.title ? `${u.title}: ${u.badge}` : u.badge }))
  return [...spawned, ...Array.from({ length: unspawned }, (): CollapsedSegment => ({ tone: 'unspawned', label: 'Awaiting build' }))]
}

/** Row 2 progress: done / total units (`max(spawned, planned)`; 0 for investigations), bar and breakdown. */
export function collapsedWorkstreamProgress(units: readonly CollapsedUnit[], plannedUnits: number | null, modeKind: unknown): CollapsedProgress {
  const doneUnits = units.filter(u => u.isComplete === true).length
  const planned = isPlannedCount(plannedUnits) ? plannedUnits : 0
  const totalUnits = modeKind === 'investigate' ? 0 : Math.max(units.length, planned)
  const unspawned = Math.max(0, totalUnits - units.length)
  const allDone = totalUnits > 0 && doneUnits === totalUnits
  const barMode = barModeOf(totalUnits)
  return {
    doneUnits, totalUnits, allDone, barMode,
    segments: barMode === 'segments' ? unitSegments(units, unspawned) : [],
    pct: totalUnits > 0 ? Math.round((doneUnits / totalUnits) * 100) : 0,
    breakdown: totalUnits === 0 || allDone ? null : unitBreakdown(units, unspawned)
  }
}

const FRAMING_NOTES: ReadonlyArray<readonly ['define' | 'design', string, string]> = [
  ['design', 'awaiting', 'Design preview waiting for review'], ['design', 'running', 'Design running · no units yet'],
  ['define', 'running', 'Define running · no units yet'], ['define', 'attention', 'Define needs attention'],
  ['design', 'attention', 'Design needs attention'], ['define', 'done', 'Define done · awaiting units'],
  ['define', 'queued', 'Define queued · no units yet'], ['design', 'queued', 'Design queued · no units yet']
]

/** Row 2 copy of a workstream with no units to count. */
export function collapsedFramingNote(framing: Pick<FramingSteps, 'define' | 'design'> | null | undefined, modeKind: unknown): string {
  if (modeKind === 'investigate') return 'No code changes'
  for (const [step, state, note] of FRAMING_NOTES) if (framing?.[step] === state) return note
  return 'No units yet'
}

/** The collapsed Two-Line Signal Header view model (no React: `InitiativeHeader` only renders it). */
export function collapsedWorkstreamHeader(i: CollapsedHeaderInput): CollapsedWorkstreamView {
  const kind = i.mode?.kind
  const progress = collapsedWorkstreamProgress(i.part.units, validPlannedUnits(i.meta, kind), kind)
  return { status: collapsedWorkstreamStatus(i), progress, note: progress.totalUnits === 0 ? collapsedFramingNote(i.part.framing, kind) : null }
}
