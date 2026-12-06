// Sidebar Signal Spine (DESIGN.md sidebar addendum): stage tones, default detail stage, Git icon
// kind / tone, retry chip, lane glyphs, the shared framing strip and panel-quote dedup.
import type { Card, FramingSteps, LooseCard, PrRef, Unit, UnitFlow, UnitGate, WorkstreamMode, WorkstreamPanel, WorkstreamSummary, WorkstreamsSummaryCounts, WorkstreamsSummaryPayload, WorkstreamUnits } from '../types/domain'
import { arrayOr, barrierStr, canonicalField, canonicalWorkstreamRow, fieldOf, isPlainRecord, needsCanonicalWorkstream } from './barrier'
import { positiveTs, startedDurationSeconds, summaryCompletion } from './cardTimers'
import type { WorkstreamCompletion } from './cardTimers'
import { latestCard, posInt } from './cards'
import { durationOrNull } from './checkTimers'
import { REJECT_VERDICTS, WORKSTREAM_SLUG_RE } from './constants'
import { fmtDur, normalizeWirePhase, verdictTone, wsName } from './formatters'
import { workstreamMode } from './panels'
import { describeSaveError } from './repos'
import { MAX_DETAIL_CHARS, MAX_NAME_CHARS, servedLine, workstreamDisplayName } from './summaries'
import type { AttentionSubtitle } from './summaries'
import { resolveCardModel, resolveLaneModel } from './vendor'
import type { LaneModelDisplay } from './vendor'
import { isUnresolvedBlock, isUnresolvedInconclusive, isUnresolvedReject, scopedBucket } from './workstreams'
import type { WorkstreamsMeta, TrailByWorkstream } from './workstreams'

/** Semantic tone of one spine stage: green pass, red reject, amber human action, blue running, warm-neutral settled (Countersigned). */
export type StageTone = 'ok' | 'bad' | 'warn' | 'run' | 'wait' | 'muted'

/** A spine stage whose contextual detail strip can open beneath the spine. */
export type UnitStage = 'build' | 'checks' | 'code' | 'behavior' | 'gate' | 'history'

export const UNIT_STAGES: readonly UnitStage[] = ['build', 'checks', 'code', 'behavior', 'gate', 'history']

const STAGE_TONE: Readonly<Record<string, StageTone>> = { done: 'ok', merged: 'ok', fast: 'ok', attention: 'bad', needs_input: 'warn', ready: 'warn', running: 'run', countersigned: 'muted' }

const TONE_RANK: Readonly<Record<StageTone, number>> = { ok: 0, wait: 1, muted: 2, run: 3, warn: 4, bad: 5 }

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

const PHASE_STAGE: Readonly<Record<string, UnitStage>> = { build: 'build', 'verify-code': 'code', 'verify-behavior': 'behavior' }

export const stageOfPhase = (phase: unknown): UnitStage | null => own(PHASE_STAGE, normalizeWirePhase(phase)) ?? null

/** The cards of one spine stage, whichever era (canonical or legacy) spelled their wire phase. */
export const cardsOfStage = (cards: readonly Card[], stage: UnitStage): Card[] => cards.filter(c => stageOfPhase(c?.phase) === stage)

export const isUnitStage = (v: unknown): v is UnitStage => typeof v === 'string' && (UNIT_STAGES as readonly string[]).includes(v)

// The stage whose detail strip opens by itself: the first current-round card that needs the user,
// then blocked Mechanical Verification, then a blocked or unreachable Merge Gate, then a branch ready to publish.
// Running and passing units stay calm.
export function defaultUnitStage(urgentPhases: unknown, checksStatus: unknown, publishReady: unknown, gateUrgent: unknown = false): UnitStage | '' {
  for (const phase of arrayOr(urgentPhases)) {
    const stage = stageOfPhase(phase)
    if (stage) return stage
  }
  if (checksStatus === 'fail') return 'checks'
  return publishReady === true || gateUrgent === true ? 'gate' : ''
}

const URGENT_FLOW = new Set(['attention', 'needs_input'])

/** Phases whose spine node is rejected / blocked or waits for the user, in spine order. */
export function flowUrgentPhases(flow: Pick<UnitFlow, 'impl' | 'diff' | 'bb'> | null | undefined): string[] {
  if (!flow) return []
  const nodes: Array<[string, unknown]> = [['build', flow.impl], ['verify-code', flow.diff], ['verify-behavior', flow.bb]]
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

/** One AI Verification lane row on a Code / Behavior cell: `<model> <mark> <timer>`. */
export interface LaneMark {
  /** The short model name (a legacy lane's vendor, else `unknown`). */
  label: string
  /** The full `provider/model` hover tooltip, or null when unknown. */
  title: string | null
  mark: string
  tone: StageTone
  /** `fmtDur(durationSeconds)`, or null when the lane has no timer. */
  duration: string | null
  durationSeconds: number | null
  status: string | null
  startedAt: number | null
}

const LANE_MARK: Readonly<Record<string, readonly [string, StageTone]>> = { pass: ['✓', 'ok'], reject: ['✕', 'bad'], inconclusive: ['?', 'warn'] }

const strOrNull = (v: unknown) => (typeof v === 'string' ? v : null)

function timedMark({ label, full }: LaneModelDisplay, [mark, tone]: readonly [string, StageTone], seconds: number | null, status: unknown, startedAt: unknown): LaneMark {
  return { label, title: full, mark, tone, duration: seconds === null ? null : fmtDur(seconds), durationSeconds: seconds, status: barrierStr(status), startedAt: positiveTs(startedAt) }
}

// A present `durationSeconds` (even a normalized null) is authoritative; only legacy lanes omitting it fall back.
const laneSeconds = (l: unknown) => (l !== null && typeof l === 'object' && Object.hasOwn(l, 'durationSeconds') ? durationOrNull(fieldOf(l, 'durationSeconds')) : startedDurationSeconds(fieldOf(l, 'status'), fieldOf(l, 'activeDurationSeconds'), fieldOf(l, 'elapsedSeconds')))

// A lane counts as decided only once its card is done; anything else is still running (`…`).
// A lane shows its short model; a legacy model-less lane its clean vendor; anything tainted reads `unknown`.
export function laneMarks(lanes: unknown, phase: string): LaneMark[] {
  return arrayOr(lanes).filter(l => normalizeWirePhase(fieldOf(l, 'phase')) === normalizeWirePhase(phase)).map((l): LaneMark => {
    const status = fieldOf(l, 'status')
    const decided = status === 'done' ? own(LANE_MARK, fieldOf(l, 'bucket')) : undefined
    return timedMark(resolveLaneModel(l), decided ?? ['…', 'run'], laneSeconds(l), status, fieldOf(l, 'startedAt'))
  })
}

// Cells whose status word stays (`Queued`, `Held`, `Covered by Harness`) never wear a model row.
const WORD_ONLY_CELLS = new Set(['queued', 'pending', 'held', 'fast'])

const CELL_MARK: Readonly<Record<string, readonly [string, StageTone]>> = { done: ['✓', 'ok'], attention: ['✕', 'bad'], needs_input: ['?', 'warn'] }

/** A standard-Rigor Code / Behavior cell's one model row: the newest current-round Card of the stage, when its model is clean. */
export function standardVerifyMark(cards: readonly Card[], stage: 'code' | 'behavior', state: string): LaneMark[] {
  if (WORD_ONLY_CELLS.has(state)) return []
  const card = latestCard(cardsOfStage(cards, stage))
  const model = resolveCardModel(card)
  if (!model) return []
  const status = fieldOf(card, 'status')
  const seconds = startedDurationSeconds(status, fieldOf(card, 'active_duration_seconds'), fieldOf(card, 'elapsed_seconds'))
  return [timedMark({ label: model.short, full: model.full }, cellMark(state, card), seconds, status, fieldOf(card, 'started_at'))]
}

// A countersigned cell keeps its card's original `✕` / `?` mark.
function cellMark(state: string, card: Card | null): readonly [string, StageTone] {
  if (state === 'countersigned') return [verdictTone(fieldOf(card, 'verdict')) === 'warn' ? '?' : '✕', 'muted']
  return own(CELL_MARK, state) ?? ['…', 'run']
}

/** One lane grammar for both Rigors: the panel's lanes when it has any, else the standard Verify Card's row. */
export function verifyCellMarks(panelLanes: unknown, currentCards: readonly Card[], stage: 'code' | 'behavior', phase: string, state: string): LaneMark[] {
  const lanes = laneMarks(panelLanes, phase)
  if (!lanes.length) return standardVerifyMark(currentCards, stage, state)
  // A countersigned cell's decided failing lanes read settled, keeping their `✕` / `?`.
  return state === 'countersigned' ? lanes.map(m => (m.tone === 'bad' || m.tone === 'warn' ? { ...m, tone: 'muted' } : m)) : lanes
}

/** One step of the collapsible shared framing strip (Define / Design). */
export interface FramingStripItem {
  key: string
  label: string
  tone: StageTone
}

const STEP_TONE: Readonly<Record<string, StageTone>> = { done: 'ok', running: 'run', attention: 'bad', awaiting: 'warn' }

const stepTone = (state: unknown): StageTone => own(STEP_TONE, state) ?? 'wait'

/** An investigation's `Report ready` / `Report pending` step: ready reads green, pending follows Define. */
export function reportItem(define: unknown, reportExists: unknown): FramingStripItem {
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
export function framingStrip(framing: Pick<FramingSteps, 'define' | 'design'> | null | undefined, mode: { mode?: unknown; reportExists?: unknown } | null | undefined) {
  const define = framing?.define ?? null
  const design = framing?.design ?? null
  if (mode?.mode === 'investigate') return { items: [reportItem(define, mode.reportExists)], attn: false }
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

const sessionOf = (sessionId: unknown): string => (typeof sessionId === 'string' ? sessionId.trim() : '')

/** A blank, missing or non-string session disables the query instead of widening it to every session. */
export function sidebarCardsRequest(sessionId: unknown): SidebarCardsRequest {
  const id = sessionOf(sessionId)
  if (!id) return UNFOCUSED_CARDS
  return { enabled: true, queryKey: ['factonio', 'cards', id], path: `/cards?session_id=${encodeURIComponent(id)}` }
}

/** The sidebar's tier-1 poll (`GET /workstreams` summaries), with the legacy `/cards` path for older gateways. */
export interface SidebarWorkstreamsRequest {
  readonly enabled: boolean
  readonly queryKey: readonly ['factonio', 'workstreams', string]
  readonly path: `/workstreams?session_id=${string}` | null
  readonly fallbackPath: `/cards?session_id=${string}` | null
}

const UNFOCUSED_WORKSTREAMS: SidebarWorkstreamsRequest = { enabled: false, queryKey: ['factonio', 'workstreams', '__unfocused__'], path: null, fallbackPath: null }

/** Strictly session-scoped like `sidebarCardsRequest`: no focused session, no request. */
export function sidebarWorkstreamsRequest(sessionId: unknown): SidebarWorkstreamsRequest {
  const id = sessionOf(sessionId)
  if (!id) return UNFOCUSED_WORKSTREAMS
  const q = encodeURIComponent(id)
  return { enabled: true, queryKey: ['factonio', 'workstreams', id], path: `/workstreams?session_id=${q}`, fallbackPath: `/cards?session_id=${q}` }
}

/** The tier-2 detail fetch of one expanded workstream (`''` is the Ungrouped section). */
export interface WorkstreamCardsRequest {
  readonly enabled: boolean
  readonly queryKey: readonly ['factonio', 'workstream-cards', string, string]
  readonly path: string | null
}

const UNFOCUSED_WORKSTREAM: WorkstreamCardsRequest = { enabled: false, queryKey: ['factonio', 'workstream-cards', '__unfocused__', ''], path: null }

/** Never unscoped: a blank session or a non-string workstream disables it; a blank workstream asks for the ungrouped cards. */
export function workstreamCardsRequest(workstream: unknown, sessionId: unknown): WorkstreamCardsRequest {
  const sid = sessionOf(sessionId)
  if (!sid || (workstream != null && typeof workstream !== 'string')) return UNFOCUSED_WORKSTREAM
  const t = sessionOf(workstream)
  const s = encodeURIComponent(sid)
  const path = t ? `/cards?workstream=${encodeURIComponent(t)}&session_id=${s}` : `/cards?ungrouped=true&session_id=${s}`
  return { enabled: true, queryKey: ['factonio', 'workstream-cards', sid, t], path }
}

/** A `GET /workstreams` summary payload; a legacy `GET /cards` payload (or anything else) is not one. */
export const isWorkstreamsSummaryPayload = (data: unknown): data is WorkstreamsSummaryPayload =>
  isPlainRecord(data) && Array.isArray(data['workstreams']) && !Array.isArray(data['cards'])

// A summary row whose selected `workstream` is present but not a string names no workstream: it is dropped.
const isMalformedSummary = (r: unknown): boolean => {
  const ws = canonicalField(r, 'workstream', 'tenant')
  return ws !== undefined && typeof ws !== 'string'
}

/** A `GET /cards` or `GET /workstreams` payload whose `cards` / summary rows read `workstream` across eras
 *  (`canonicalWorkstreamRow`: a malformed card reads as ungrouped, a malformed summary row is dropped);
 *  a payload without historical `tenant` or non-string `workstream` rows is returned as is. */
export function canonicalSidebarPayload<T>(data: T): T {
  if (!isPlainRecord(data)) return data
  let out: Record<string, unknown> | null = null
  for (const key of ['cards', 'workstreams']) {
    const rows = data[key]
    if (!Array.isArray(rows) || !rows.some(needsCanonicalWorkstream)) continue
    const kept = key === 'workstreams' ? rows.filter(r => !isMalformedSummary(r)) : rows
    out = { ...(out ?? data), [key]: kept.map(canonicalWorkstreamRow) }
  }
  return (out ?? data) as T
}

/** Only a gateway without the route (HTTP 404 / 405) falls back to `/cards`; 5xx and network errors stay errors. */
export function shouldFallbackToCards(err: unknown): boolean {
  const status = describeSaveError(err).status
  return status === 404 || status === 405
}

const strOr = (v: unknown): string => (typeof v === 'string' ? v : '')

function summaryUnit(u: Readonly<Record<string, unknown>>): CollapsedUnit {
  return { state: strOr(u['state']), badge: strOr(u['badge']), tone: strOrNull(u['tone']) ?? undefined, merged: u['merged'] === true, isComplete: u['is_complete'] === true, title: strOr(u['title']), cards: [] }
}

const plainRecords = (v: unknown): Readonly<Record<string, unknown>>[] => arrayOr(v).filter(isPlainRecord)

function summaryHumanBadge(ws: WorkstreamSummary): { text: string } | null {
  const text = servedLine(ws.human_badge, MAX_NAME_CHARS)
  if (text) return { text }
  return ws.human_turn === true ? { text: 'Needs you' } : null
}

// Calm invariant (as `collapsedWorkstreamAttentionSubtitle`): only an `attention` workstream gets one.
function summarySubtitle(ws: WorkstreamSummary): AttentionSubtitle | null {
  const sub = ws.attention_subtitle
  const text = servedLine(fieldOf(sub, 'text'), MAX_DETAIL_CHARS)
  if (ws.state !== 'attention' || !text) return null
  return { text, tone: fieldOf(sub, 'tone') === 'warn' ? 'warn' : 'bad' }
}

/** Everything a collapsed summary workstream renders from (no cards). */
export interface SummaryHeaderView {
  workstream: string
  head: { workstream: string; state: string; name: { repo: string | null; slug: string } }
  view: CollapsedWorkstreamView
  mode: WorkstreamMode
  displayName: string | null
  fallbackName: string | null
  subtitle: AttentionSubtitle | null
  canArchive: boolean
  cardCount: number
}

function summaryCanArchive(ws: WorkstreamSummary, workstream: string): boolean {
  return ws.can_archive === true && WORKSTREAM_SLUG_RE.test(workstream) && !(Number(ws.running_count) > 0)
}

/** The collapsed header of one `GET /workstreams` summary, via the same 5-tier `collapsedWorkstreamHeader` as full cards. */
export function summaryCollapsedHeader(ws: WorkstreamSummary): SummaryHeaderView {
  const workstream = sessionOf(ws.workstream)
  const state = strOr(ws.state)
  const metaOf = { [workstream]: ws }
  const mode = workstreamMode(workstream, metaOf, [], null)
  const framing = { define: strOrNull(fieldOf(ws.framing, 'define')), design: strOrNull(fieldOf(ws.framing, 'design')) }
  const units = plainRecords(ws.units).map(summaryUnit)
  // Gateways predating the additive `created_at` key still send `units` oldest first; canonicalise to newest first.
  if (!Object.hasOwn(ws, 'created_at')) units.reverse()
  const part = { units, sharedCards: [], framing }
  const view = collapsedWorkstreamHeader({ wsState: state, wsCards: [], part, mode, meta: ws, humanBadge: summaryHumanBadge(ws), sharedAttention: ws.shared_attention, strayRunning: ws.has_stray_running === true, completion: summaryCompletion(ws) })
  const displayName = workstreamDisplayName(metaOf, workstream)
  return {
    workstream, view, mode,
    head: { workstream, state, name: wsName(workstream, [ws.repo]) },
    displayName,
    fallbackName: displayName ? null : barrierStr(ws.fallback_name),
    subtitle: summarySubtitle(ws),
    canArchive: summaryCanArchive(ws, workstream),
    cardCount: isCount(ws.card_count) ? ws.card_count : 0
  }
}

/** The pane's `All` / `Active` pills, hot dot (the backend attention count when valid) and total cards from summaries. */
export function summaryFilterCounts(workstreams: readonly WorkstreamSummary[], counts: WorkstreamsSummaryCounts | null | undefined) {
  const list = plainRecords(workstreams)
  let local = 0
  for (const w of list) local += isCount(w['unresolved_attention']) ? w['unresolved_attention'] : 0
  const { all, active } = workstreamFilterCounts(list.map(w => w['state']))
  const total = fieldOf(counts, 'total_cards')
  const cards = isCount(total) ? total : list.reduce((n, w) => n + (isCount(w['card_count']) ? w['card_count'] : 0), 0)
  return { all, active, hot: all ? hotAttention(fieldOf(counts, 'unresolved_attention'), local) : 0, cards }
}

/** Summaries under a sidebar pill: `open` drops completed workstreams, anything else keeps all. */
export function filterWorkstreamSummaries(workstreams: readonly WorkstreamSummary[], filter: string): WorkstreamSummary[] {
  const list = plainRecords(workstreams) as WorkstreamSummary[]
  return filter === 'open' ? list.filter(w => w.state !== 'completed') : list
}

/** A live Mechanical Verification run anywhere in the session (drives the 3s poll). */
export const summaryHasLiveChecks = (workstreams: unknown): boolean => plainRecords(workstreams).some(w => w['has_live_checks'] === true)

// The sidebar's `All` / `Active` pills: `open` keeps every card that is not cleanly done.
export const SIDEBAR_FILTERS = ['all', 'open']

/**
 * Cards the pane shows under a sidebar pill: `open` drops cleanly done cards, anything else keeps all.
 * `held` workstreams (all cards done, yet a unit is still held by a panel or Mechanical Verification) stay whole.
 * Each workstream's GET /cards `workstreams` meta and /trail rows settle cards of merged PR units.
 */
export function sidebarCards(scoped: readonly Card[], byWorkstream: ReadonlyMap<string, LooseCard[]>, filter: string, held: ReadonlySet<string> = new Set(), workstreams?: WorkstreamsMeta, trailByWorkstream?: TrailByWorkstream): Card[] {
  if (filter !== 'open') return [...scoped]
  return scoped.filter(c => held.has(c.workstream || '') || scopedBucket(c, byWorkstream, workstreams, trailByWorkstream) !== 'done')
}

const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

/** Initiative badges are human actions: Sentence case and amber (`warn`). */
export const initiativeBadge = (badge: { text: string } | null | undefined) => (badge ? { tone: 'warn', text: capitalize(badge.text) } : null)

// A local branch's gate reads `Publish change`; a unit waiting on its human wears the amber
// `Ready to publish` badge (and Git icon), never the blue running tone.
function spineUnit(u: Unit): Unit {
  const gate = u.flow.gate.label === 'Publish' ? { ...u.flow.gate, label: 'Publish change' } : u.flow.gate
  const human = u.state === 'human'
  return { ...u, tone: human ? 'warn' : u.tone, badge: human ? 'Ready to publish' : u.badge, flow: { ...u.flow, gate } }
}

/** The Signal Spine view of a workstream partition (`partitionWorkstreamUnits`). */
export function spinePartition(part: WorkstreamUnits): WorkstreamUnits {
  return { ...part, units: part.units.map(spineUnit) }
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
  rejected: 'Rejected', 'needs input': 'Needs reply', needs_input: 'Needs reply', held: 'Held', error: 'Error', blocked: 'Blocked', triage: 'Triage', missing: 'Missing', disagree: 'Disagree', finding: 'Original finding'
}

/** A callout's calm Sentence case prefix (`needs_input` → `Needs reply`); `data-kind` keeps the wire key. */
export const calloutKindLabel = (kind: unknown): string => own(KIND_LABEL, typeof kind === 'string' ? kind.trim().toLowerCase() : kind) ?? firstUpper(kind)

// Option B collapsed Workstream Two-Line Signal Header: Row 1 carries one status badge (the worst /
// most actionable state), Row 2 the unit progress (or framing copy) and the quiet mode label.

/** The 5-state Workstream lifecycle vocabulary of the collapsed Row 1 badge (never a Unit verb). */
export type CollapsedStatusText = 'Needs you' | 'Attention' | 'In progress' | 'Waiting' | 'Done'

/** Every collapsed Row 1 label, in tier precedence order. */
export const COLLAPSED_STATUS_LABELS: readonly CollapsedStatusText[] = ['Needs you', 'Attention', 'In progress', 'Waiting', 'Done']

/** The collapsed Row 1 status badge. */
export interface CollapsedStatus {
  text: CollapsedStatusText
  tone: StageTone
  running: boolean
}

/** One progress-bar segment: a spawned unit's tone, or a neutral planned-but-unspawned track. */
export interface CollapsedSegment {
  tone: StageTone | 'muted' | 'unspawned'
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
  /** A `Done` workstream's completion time (Row 2, flush right) and its `Wall … · Active …` tooltip. */
  duration: { text: string; title: string } | null
}

export type CollapsedUnit = Pick<Unit, 'state' | 'badge' | 'tone' | 'merged' | 'isComplete' | 'title' | 'cards'>

/** Everything the collapsed header derives from (`Workstream.tsx` gathers it). */
export interface CollapsedHeaderInput {
  wsState: string
  wsCards: Card[]
  part: { units: readonly CollapsedUnit[]; sharedCards: readonly Card[]; framing: Pick<FramingSteps, 'define' | 'design'> }
  mode: { mode?: unknown; reportExists?: unknown } | null | undefined
  meta?: unknown
  humanBadge: { text: string } | null | undefined
  /** `GET /workstreams` summaries carry no cards: the shared framing attention and stray running facts. */
  sharedAttention?: unknown
  strayRunning?: boolean
  completion?: WorkstreamCompletion | null
}

const isPlannedCount = (v: unknown): v is number => posInt(v) && Number.isSafeInteger(v)

/** GET /cards `planned_units`: a strict positive safe integer, never for read-only investigations. */
export function validPlannedUnits(wsMeta: unknown, mode: unknown): number | null {
  if (mode === 'investigate') return null
  const v = fieldOf(wsMeta, 'planned_units')
  return isPlannedCount(v) ? v : null
}

/** A unit's progress segment tone: its badge tone, `info` running reads blue, Countersigned `muted` reads settled, anything else waits. */
export const unitSegmentTone = (unit: Pick<Unit, 'tone'>): StageTone | 'muted' => unit.tone === 'muted' ? 'muted' : own(GIT_TONE, unit.tone) ?? 'wait'

const collapsed = (text: CollapsedStatusText, tone: StageTone): CollapsedStatus => ({ text, tone, running: tone === 'run' })

// Tier 1 `Needs you`: the human's turn (a reply, a publish or a Design approval).
function humanTurnStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  return i.humanBadge?.text || i.part.framing.design === 'awaiting' ? collapsed('Needs you', 'warn') : null
}

type CardTest = (c: Card, wsCards: Card[]) => boolean

const ATTENTION_TIERS: ReadonlyArray<readonly [string, StageTone, CardTest, string]> = [
  ['Rejected', 'bad', isUnresolvedReject, 'reject'], ['Blocked', 'bad', isUnresolvedBlock, 'block'], ['Inconclusive', 'warn', isUnresolvedInconclusive, 'inconclusive']
]

// Tier 2 `Attention`: unresolved attention on an unmerged unit or a shared framing card; merged units are settled.
function attentionTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  const open = i.part.units.filter(u => !u.merged)
  for (const [badge, tone, test, shared] of ATTENTION_TIERS) {
    if (open.some(u => u.badge === badge) || i.sharedAttention === shared || i.part.sharedCards.some(c => test(c, i.wsCards))) return collapsed('Attention', tone)
  }
  return i.wsState === 'attention' ? collapsed('Attention', 'bad') : null
}

// A running card outside any merged unit (defensive: an unpartitioned card).
function hasStrayRunning(i: CollapsedHeaderInput): boolean {
  if (i.strayRunning === true) return true
  const settled = new Set<string>()
  for (const u of i.part.units) if (u.merged) for (const c of u.cards) settled.add(c.id)
  return i.wsCards.some(c => c.status === 'running' && !settled.has(c.id))
}

// Tier 3 `In progress`: a running unit, framing step (investigations included) or stray card.
function runningTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  const { units, framing } = i.part
  const running = units.some(u => u.state === 'running') || framing.define === 'running' || framing.design === 'running' || hasStrayRunning(i)
  return running ? collapsed('In progress', 'run') : null
}

// Define finished with no unit spawned yet (never for investigations).
function isDefinedOnly(i: CollapsedHeaderInput): boolean {
  return i.mode?.mode !== 'investigate' && !i.part.units.length && i.part.framing.define === 'done'
}

// Planned units not spawned yet keep the workstream out of Tier 5, so Row 1 agrees with Row 2's `n/total`.
const hasUnspawned = (i: CollapsedHeaderInput): boolean => (validPlannedUnits(i.meta, i.mode?.mode) ?? 0) > i.part.units.length

function isQueued(i: CollapsedHeaderInput): boolean {
  const { units, framing } = i.part
  return units.some(u => u.state === 'queued') || framing.define === 'queued' || framing.design === 'queued' || i.wsState === 'active' || hasUnspawned(i)
}

// Tier 4 `Waiting`: amber on an unmerged unit's CI gate, muted otherwise.
function waitingTierStatus(i: CollapsedHeaderInput): CollapsedStatus | null {
  if (i.part.units.some(u => !u.merged && u.state === 'gate_wait')) return collapsed('Waiting', 'warn')
  return isDefinedOnly(i) || isQueued(i) ? collapsed('Waiting', 'wait') : null
}

/** The collapsed Row 1 badge in strict 5-tier precedence: `Needs you` > `Attention` > `In progress` > `Waiting` > `Done`. */
export function collapsedWorkstreamStatus(i: CollapsedHeaderInput): CollapsedStatus {
  return humanTurnStatus(i) ?? attentionTierStatus(i) ?? runningTierStatus(i) ?? waitingTierStatus(i) ?? collapsed('Done', 'ok')
}

// Breakdown words in signal order; badges outside the table (`Pending`) read `queued`.
const BREAKDOWN_ORDER = ['needs reply', 'ready to publish', 'rejected', 'blocked', 'inconclusive', 'merged', 'countersigned', 'passed', 'building', 'verifying', 'waiting on CI', 'queued'] as const

const BREAKDOWN_OF_BADGE: Readonly<Record<string, string>> = {
  'Needs reply': 'needs reply', 'Ready to publish': 'ready to publish', Ready: 'ready to publish', Rejected: 'rejected', Blocked: 'blocked',
  Inconclusive: 'inconclusive', Merged: 'merged', Countersigned: 'countersigned', Passed: 'passed', Building: 'building', Verifying: 'verifying', 'Waiting on CI': 'waiting on CI', Queued: 'queued'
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

// Units arrive newest first; the bar fills oldest → newest, then `Awaiting build` placeholders.
function unitSegments(units: readonly CollapsedUnit[], unspawned: number): CollapsedSegment[] {
  const spawned = [...units].reverse().map((u): CollapsedSegment => ({ tone: unitSegmentTone(u), label: u.title ? `${u.title}: ${u.badge}` : u.badge }))
  return [...spawned, ...Array.from({ length: unspawned }, (): CollapsedSegment => ({ tone: 'unspawned', label: 'Awaiting build' }))]
}

/** Row 2 progress: done / total units (`max(spawned, planned)`; 0 for investigations), bar and breakdown. */
export function collapsedWorkstreamProgress(units: readonly CollapsedUnit[], plannedUnits: number | null, mode: unknown): CollapsedProgress {
  const doneUnits = units.filter(u => u.isComplete === true).length
  const planned = isPlannedCount(plannedUnits) ? plannedUnits : 0
  const totalUnits = mode === 'investigate' ? 0 : Math.max(units.length, planned)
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

function investigationNote(framing: Pick<FramingSteps, 'define'> | null | undefined, reportExists: unknown): string {
  if (reportExists === true) return 'Report ready'
  return framing?.define === 'running' ? 'Investigation running' : 'No code changes'
}

/** Row 2 copy of a workstream with no units to count (`reportExists` only reads for investigations). */
export function collapsedFramingNote(framing: Pick<FramingSteps, 'define' | 'design'> | null | undefined, mode: unknown, reportExists?: unknown): string {
  if (mode === 'investigate') return investigationNote(framing, reportExists)
  for (const [step, state, note] of FRAMING_NOTES) if (framing?.[step] === state) return note
  return 'No units yet'
}

/** The collapsed Two-Line Signal Header view model (no React: `InitiativeHeader` only renders it). */
export function collapsedWorkstreamHeader(i: CollapsedHeaderInput): CollapsedWorkstreamView {
  const mode = i.mode?.mode
  const progress = collapsedWorkstreamProgress(i.part.units, validPlannedUnits(i.meta, mode), mode)
  const status = collapsedWorkstreamStatus(i)
  return { status, progress, note: progress.totalUnits === 0 ? collapsedFramingNote(i.part.framing, mode, i.mode?.reportExists) : null, duration: completionDuration(status, i.completion) }
}

/** Only a `Done` workstream with a known wall time shows its duration. */
export function completionDuration(status: CollapsedStatus, completion: WorkstreamCompletion | null | undefined): CollapsedWorkstreamView['duration'] {
  if (status.text !== 'Done' || completion == null || completion.wallSeconds === null) return null
  const { wallSeconds: wall, activeSeconds: active } = completion
  return { text: fmtDur(wall), title: active === null ? `Wall ${fmtDur(wall)}` : `Wall ${fmtDur(wall)} · Active ${fmtDur(active)}` }
}
