// Opt-in `factonio_summary` display layer over the additive `GET /cards` / `GET /trail` fields:
// human-readable names and plain-English `{headline, detail}` attention summaries. Every served
// value is re-checked (string, single line, length, information barrier); anything else falls
// back to the deterministic text the caller already renders.
import type { Card, CardCallout, LooseCard, PhaseModel, TrailDecision, TrailFilters, UnitMergeGate, WorkstreamMeta } from '../types/domain'
import { fieldOf, isPlainRecord, mentionsHoldout } from './barrier'
import { posInt } from './cards'
import { gateAttentionFallback } from './ci'
import { formatPhaseModelLabel, normalizeWirePhase, verdictTone } from './formatters'
import { matchesTrailQuery, renderedMentionsHoldout } from './labels'
import { countersignNamesCard, countersignPanelId } from './countersign'
import { cardAttn, isAttention, isUnresolvedReject } from './workstreams'

export const MAX_NAME_CHARS = 55
export const MAX_HEADLINE_CHARS = 80
export const MAX_DETAIL_CHARS = 320
export const SUMMARY_OFF_LABEL = 'Off (not configured)'

// Canonical wire phases: historical `implement` / `verify-diff` / `verify-blackbox` fold onto them via `normalizeWirePhase`.
const VERIFY_PHASES: ReadonlySet<string> = new Set(['verify-code', 'verify-behavior', 'verify-formal'])
const UNIT_PHASES: ReadonlySet<string> = new Set(['build', 'verify-code', 'verify-behavior'])
const ATTENTION_UNIT_STATES: ReadonlySet<unknown> = new Set(['attention', 'needs_input'])
// `summaries/core.py` `clean_line`: no control / separator characters other than the plain space.
const NOT_ONE_LINE = /(?! )[\p{C}\p{Z}]/u
const NOT_A_TOKEN = /[\s\p{C}]/u

export interface AttentionLine { headline: string; detail: string }
export interface AttentionSubtitle { text: string; tone: 'bad' | 'warn' }
export interface SummaryCallout extends CardCallout { headline: string | null; detail: string | null }

const codePoints = (s: string) => [...s].length

/** A served summary string: trimmed, non-blank, one line, at most `max` code points, barrier-clean. */
export function servedLine(v: unknown, max: number): string | null {
  if (typeof v !== 'string') return null
  const s = v.trim()
  if (!s || codePoints(s) > max || NOT_ONE_LINE.test(s) || mentionsHoldout(s)) return null
  return s
}

const own = (map: unknown, key: string): unknown => (isPlainRecord(map) && Object.hasOwn(map, key) ? map[key] : undefined)

/** The Settings label of a phase model: the opt-in Summary slot reads `Off (not configured)` until set. */
export function formatSlotModelLabel(phase: string, info: PhaseModel | null | undefined): { text: string; off: boolean } {
  const i: PhaseModel = info || {}
  if (phase === 'summary' && (i.source === 'off' || !i.model)) return { text: SUMMARY_OFF_LABEL, off: true }
  return { text: formatPhaseModelLabel(i), off: false }
}

export function workstreamDisplayName(workstreams: unknown, workstream: string): string | null {
  return servedLine(fieldOf(own(workstreams, workstream), 'display_name'), MAX_NAME_CHARS)
}

const token = (v: unknown): string | null => (typeof v === 'string' && v.trim() && !NOT_A_TOKEN.test(v.trim()) ? v.trim() : null)

/** The unit's root Build card: the earliest created `build` / `implement` card (ties keep list order). */
function rootBuild(cards: readonly Card[]): Card | null {
  let root: Card | null = null
  for (const c of cards) {
    if (normalizeWirePhase(c.phase) === 'build' && (!root || Number(c.created_at) < Number(root.created_at))) root = c
  }
  return root
}

/** `summaries.core.stable_unit_key`: `unit:<slug>`, else `card:<root Build id>`, else `pr:<repo>#<n>` / `local:<branch>`. */
export function unitStableKey(unit: { kind?: unknown; number?: unknown; repo?: unknown; branch?: unknown; cards?: readonly LooseCard[] | null }): string | null {
  const cards = (unit.cards || []).filter((c): c is Card => isPlainRecord(c))
  const slug = cards.filter(c => UNIT_PHASES.has(normalizeWirePhase(c.phase))).map(c => token(c.unit)).find(Boolean)
  if (slug) return `unit:${slug}`
  const root = token(rootBuild(cards)?.id)
  if (root) return `card:${root}`
  const repo = token(unit.repo)
  if (unit.kind === 'pr' && repo && posInt(unit.number)) return `pr:${repo.toLowerCase()}#${unit.number}`
  const branch = unit.kind === 'local' ? token(unit.branch) : null
  return branch ? `local:${branch}` : null
}

export function unitDisplayTitle(unit: Parameters<typeof unitStableKey>[0], unitNames: unknown): string | null {
  const key = unitStableKey(unit)
  return key ? servedLine(own(unitNames, key), MAX_NAME_CHARS) : null
}

/** Substantive cards only: Code / Behavior / Formal Check cards keep their deterministic labels. */
export function cardDisplayTitle(card: Card | null | undefined): string | null {
  if (!card || VERIFY_PHASES.has(normalizeWirePhase(card.phase)) || String(card.title ?? '').toLowerCase().startsWith('[verify')) return null
  return servedLine(card.display_title, MAX_NAME_CHARS)
}

export function attentionSummaryOf(v: unknown): AttentionLine | null {
  const headline = servedLine(fieldOf(v, 'headline'), MAX_HEADLINE_CHARS)
  const detail = servedLine(fieldOf(v, 'detail'), MAX_DETAIL_CHARS)
  return isPlainRecord(v) && headline && detail ? { headline, detail } : null
}

export interface RawDiagnostics {
  /** A failure is summarized: the raw failure fields (and the worker summary) move into the disclosure. */
  failure: boolean
  /** `[data-raw key, label, raw text]` of the Card Drawer's `Raw details & diagnostics` (non-blank only). */
  fields: [string, string, string][]
}

/** What the Card Drawer keeps behind `Raw details & diagnostics` once a summary replaces raw text. */
export function rawDiagnostics(c: Card): RawDiagnostics {
  const failure = !!(attentionSummaryOf(c.attention_summary) || attentionSummaryOf(c.watchdog_alert))
  if (!failure && !cardDisplayTitle(c)) return { failure, fields: [] }
  const all: [string, string, unknown][] = [['title', 'Original title', c.title]]
  if (failure) all.push(['block-reason', 'Raw block reason', c.block_reason], ['error', 'Raw error', c.last_error], ['watchdog', 'Watchdog raw reason', fieldOf(c.watchdog_alert, 'raw_reason')], ['summary', 'Worker summary', c.summary])
  return { failure, fields: all.filter((f): f is [string, string, string] => typeof f[2] === 'string' && f[2].trim() !== '') }
}

/** The ready summary stored under `key` of a `panel_summaries` / `gate_summaries` map. */
export const summaryAt = (map: unknown, key: string | null | undefined): AttentionLine | null => (key ? attentionSummaryOf(own(map, key)) : null)

const OPEN_PANEL_CONSENSUS: ReadonlySet<unknown> = new Set(['reject', 'inconclusive'])

interface SummaryPanel { id: string; consensus: unknown; hasDisagreement?: boolean; dissent?: { lead?: unknown } | null }

const panelIsOpen = (panel: SummaryPanel) => !!panel.hasDisagreement || OPEN_PANEL_CONSENSUS.has(panel.consensus)

/** A panel summary shows only while the panel currently disagrees or rejects / is inconclusive; never once it passes. */
export function currentPanelSummary(panel: SummaryPanel, summary: AttentionLine | null | undefined): AttentionLine | null {
  return summary && panelIsOpen(panel) ? summary : null
}

/** The panel's ready `panel_summaries` entry, gated by `currentPanelSummary`. */
export function panelAttentionSummary(panelSummaries: unknown, panel: SummaryPanel | null | undefined): AttentionLine | null {
  return panel ? currentPanelSummary(panel, summaryAt(panelSummaries, panel.id)) : null
}

/** Every active governing panel of a Unit (one per panel-tagged verify phase), in `panels` order. */
export function unitActivePanels<P extends SummaryPanel>(panels: readonly P[], unit: { activePanelIds?: readonly string[] | null }): P[] {
  const ids = unit.activePanelIds || []
  return panels.filter(x => ids.includes(x.id))
}

type PanelUnit = { activePanelIds?: readonly string[] | null; countersign?: TrailDecision | null }

// A Unit's active panels minus the one its owner countersign covers: a settled panel never leads attention.
const unitUncoveredPanels = <P extends SummaryPanel>(panels: readonly P[], unit: PanelUnit): P[] => {
  const covered = countersignPanelId(unit.countersign)
  return unitActivePanels(panels, unit).filter(x => x.id !== covered)
}

/** The current summaries of a Unit's uncovered active panels: a passed panel never hides another's rejection. */
export function unitPanelAttentionSummaries(panelSummaries: unknown, panels: readonly SummaryPanel[], unit: PanelUnit): AttentionLine[] {
  return unitUncoveredPanels(panels, unit).map(x => panelAttentionSummary(panelSummaries, x)).filter((s): s is AttentionLine => s !== null)
}

/** A collapsed Unit's deterministic fallbacks: its uncovered panels' dissent leads, then its Mechanical Verification lead. */
export function unitAttentionFallbacks(panels: readonly SummaryPanel[], unit: PanelUnit & { checks?: { lead?: unknown } | null }): unknown[] {
  return [...unitUncoveredPanels(panels, unit).map(x => x.dissent?.lead), unit.checks?.lead]
}

/** The Merge Gate hold summary of an unmerged PR unit (`<repo_lower>#<number>`). */
export function unitGateSummary(gateSummaries: unknown, unit: { kind?: unknown; repo?: unknown; number?: unknown; merged?: unknown }): AttentionLine | null {
  const repo = token(unit.repo)
  if (unit.kind !== 'pr' || unit.merged || !repo || !posInt(unit.number)) return null
  return summaryAt(gateSummaries, `${repo.toLowerCase()}#${unit.number}`)
}

// A card summary shows only while the card currently needs the user (a live callout, an unresolved
// reject / inconclusive, or a live Watchdog alert): a verdict superseded on its unit keeps its `[]`.
function summaryIsCurrent(card: Card, callouts: readonly CardCallout[], wsCards: Card[]): boolean {
  return callouts.length > 0 || isAttention(card, wsCards) || fieldOf(card.attention_summary, 'kind') === 'watchdog_alert'
}

// A current ready summary replaces the card's deterministic callouts with one plain-English callout (the
// raw text stays in the Card Drawer); a Watchdog summary is tagged `watchdog`.
export function enhanceCardCallouts(card: Card, callouts: readonly CardCallout[], wsCards: Card[]): SummaryCallout[] {
  const s = summaryIsCurrent(card, callouts, wsCards) ? attentionSummaryOf(card.attention_summary) : null
  if (!s) return callouts.map(co => ({ ...co, headline: null, detail: null }))
  const watchdog = fieldOf(card.attention_summary, 'kind') === 'watchdog_alert'
  const first = callouts[0] ?? { tone: watchdog ? 'danger' : 'warn', kind: 'attention', text: null }
  return [{ tone: first.tone, kind: watchdog ? 'watchdog' : first.kind, text: first.text, headline: s.headline, detail: s.detail }]
}

/** One collapsed line of raw text: whitespace folded, barrier-checked, ellipsized past `max` code points. */
export function clipLine(v: unknown, max: number): string | null {
  if (typeof v !== 'string' || mentionsHoldout(v)) return null
  const s = v.replace(/[\s\p{C}]+/gu, ' ').trim()
  const cps = [...s]
  return cps.length > max ? `${cps.slice(0, max - 1).join('').trimEnd()}…` : s || null
}

const VERDICT_FALLBACK: ReadonlySet<unknown> = new Set(['reject', 'warn'])

// Ready headline (Watchdog > card > panel > gate summaries), else the first raw block reason / error /
// caller fallback (panel dissent lead, Mechanical Verification lead), else a rejected / inconclusive
// Verify card's partial summary headline or worker summary (a `done` verdict carries no block reason), else null.
function attentionHeadline(cards: readonly Card[], summaries: readonly unknown[], fallbacks: readonly unknown[]): string | null {
  const ready = [...cards.map(c => c.watchdog_alert), ...cards.map(c => c.attention_summary), ...summaries].map(attentionSummaryOf).find(Boolean)
  if (ready) return ready.headline
  const verdicts = cards.filter(c => VERDICT_FALLBACK.has(verdictTone(c.verdict)))
  const raw = [...cards.map(c => c.block_reason), ...cards.map(c => c.last_error), ...fallbacks, ...verdicts.map(c => fieldOf(c.attention_summary, 'headline')), ...verdicts.map(c => c.summary)]
  return raw.map(r => clipLine(r, MAX_HEADLINE_CHARS)).find(Boolean) ?? null
}

export interface UnitSubtitleInput {
  open: boolean
  unit: { state: string; tone: string | undefined; cards: readonly Card[]; countersign?: TrailDecision | null }
  wsCards: Card[]
  panelSummaries: readonly unknown[]
  gateSummary: unknown
  fallbacks: readonly unknown[]
  /** The Unit's live Merge Gate: CI failures and an unreachable forge lead the deterministic fallbacks. */
  gate?: UnitMergeGate | null
}

/** Calm invariant: only a collapsed Unit that needs the user gets a one-line subtitle. */
export function collapsedUnitAttentionSubtitle(p: UnitSubtitleInput): AttentionSubtitle | null {
  if (p.open || !ATTENTION_UNIT_STATES.has(p.unit.state)) return null
  const cards = p.unit.cards.filter(c => !countersignNamesCard(p.unit.countersign, c) && isAttention(c, p.wsCards))
  const text = attentionHeadline(cards, [...p.panelSummaries, p.gateSummary], [gateAttentionFallback(p.gate), ...p.fallbacks])
  return text ? { text, tone: p.unit.tone === 'bad' ? 'bad' : 'warn' } : null
}

/** A Unit as the collapsed Workstream subtitle sees it: its state, Merge Gate identity and active panels. */
export interface WorkstreamSubtitleUnit {
  state: string
  kind?: unknown
  repo?: unknown
  number?: unknown
  merged?: unknown
  activePanelIds?: readonly string[] | null
  checks?: { status?: unknown; lead?: unknown } | null
  cards?: readonly Card[]
  mergeGate?: UnitMergeGate | null
  countersign?: TrailDecision | null
}

export interface WorkstreamSubtitleInput {
  open: boolean
  state: string
  wsCards: Card[]
  meta: WorkstreamMeta | null | undefined
  units: readonly WorkstreamSubtitleUnit[]
  panels: readonly SummaryPanel[]
}

const attentionUnits = (p: WorkstreamSubtitleInput) => p.units.filter(u => ATTENTION_UNIT_STATES.has(u.state))

// Only Units that currently need the user contribute: each active governing panel while it still
// disagrees / rejects, and their unmerged Merge Gate hold. Passed, superseded and merged entries stay cached but unused.
function currentWorkstreamSummaries(p: WorkstreamSubtitleInput): (AttentionLine | null)[] {
  const open = attentionUnits(p)
  return [
    ...open.flatMap(u => unitPanelAttentionSummaries(p.meta?.panel_summaries, p.panels, u)),
    ...open.map(u => unitGateSummary(p.meta?.gate_summaries, u))
  ]
}

// The deterministic leads of those same Units (Summary Off / pending): each active governing panel's
// dissent lead while it still disagrees / rejects, then their failing Mechanical Verification lead.
function currentWorkstreamFallbacks(p: WorkstreamSubtitleInput): unknown[] {
  const open = attentionUnits(p)
  const dissent = open.flatMap(u => unitUncoveredPanels(p.panels, u).filter(panelIsOpen).map(x => x.dissent?.lead))
  return [...open.map(u => gateAttentionFallback(u.mergeGate)), ...dissent, ...open.map(u => (u.checks?.status === 'fail' ? u.checks.lead : null))]
}

/** Calm invariant: only a collapsed Workstream in the `attention` state gets a one-line subtitle. */
export function collapsedWorkstreamAttentionSubtitle(p: WorkstreamSubtitleInput): AttentionSubtitle | null {
  if (p.open || p.state !== 'attention') return null
  // Cards of a merged PR unit and an owner countersign's covered checks are settled: they never lead the subtitle.
  const settled = new Set(p.units.flatMap(u => (u.cards ?? []).filter(c => u.merged === true || countersignNamesCard(u.countersign, c))))
  const cards = p.wsCards.filter(c => !settled.has(c) && isAttention(c, p.wsCards))
  const text = attentionHeadline(cards, currentWorkstreamSummaries(p), currentWorkstreamFallbacks(p))
  if (!text) return null
  const bad = cards.some(c => cardAttn(c, true, isUnresolvedReject(c, p.wsCards)) === 'bad')
  return { text, tone: bad || !cards.length ? 'bad' : 'warn' }
}

/** `workstream_names` of every `GET /trail` payload, later pages winning (each name is re-checked on read). */
export function workstreamNamesOf(...payloads: unknown[]): Record<string, unknown> {
  return Object.assign({}, ...payloads.map(p => fieldOf(p, 'workstream_names')).filter(isPlainRecord))
}

/** The Decisions tab workstream label: its human name when ready, else the caller's slug label. */
export function trailWorkstreamLabel(workstream: string | null | undefined, names: unknown, fallback: string): string {
  return (workstream && servedLine(own(names, workstream), MAX_NAME_CHARS)) || fallback
}

/** `matchesTrailQuery` that also matches the row's human workstream name (a withheld row matches nothing). */
export function matchesTrailQueryWithNames(d: TrailDecision | null | undefined, q: unknown, names: unknown): boolean {
  if (matchesTrailQuery(d, q)) return true
  const needle = String(q ?? '').trim().toLowerCase()
  if (!d || mentionsHoldout(needle) || [d.decision, d.why, d.result].some(renderedMentionsHoldout)) return false
  const name = trailWorkstreamLabel(d.workstream, names, '')
  return !!name && name.toLowerCase().includes(needle)
}

/** A row predicate whose free-text query goes through `matchesTrailQueryWithNames`. */
export function withNameSearch(pred: (d: TrailDecision, f: TrailFilters) => boolean, names: unknown): (d: TrailDecision, f: TrailFilters) => boolean {
  return (d, f) => pred(d, { ...f, q: '' }) && matchesTrailQueryWithNames(d, f.q, names)
}
