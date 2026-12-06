import type { ArenaCandidate, ArenaJudge, Card, Evidence, LooseCard, LooseCards, ModelsStatusPayload, PanelBucket, PanelDissent, PanelLane, PanelReadiness, TrailDecision, WorkstreamArena, WorkstreamMode, WorkstreamPanel } from '../types/domain'
import { arrayOr, barrierStr, canonicalField, fieldOf, isPlainRecord, safeBasename } from './barrier'
import { positiveTs, startedDurationSeconds } from './cardTimers'
import { durationOrNull } from './checkTimers'
import { REJECT_VERDICTS, WORKSTREAM_MODES } from './constants'
import { formatPhaseModelLabel, groupBy, normalizeWirePhase, plural, trailMs } from './formatters'
import { panelLaneModel } from './vendor'

// GET /models verify_panel readiness: ready | incomplete | unconfigured (null when absent).
export function panelReadiness(data: ModelsStatusPayload | null | undefined): PanelReadiness | null {
  const p = data?.verify_panel
  if (!p || typeof p !== 'object') return null
  const entries = Array.isArray(p.entries) ? p.entries : []
  if (p.valid) return { state: 'ready', tone: 'ok', text: `Ready · ${plural(p.distinct_vendor_count ?? 0, 'vendor', 'vendors')}` }
  return entries.length ? { state: 'incomplete', tone: 'warn', text: 'Incomplete' } : { state: 'unconfigured', tone: 'muted', text: 'Unconfigured' }
}

export const PANEL_NODE: Readonly<Record<string, string>> = { reject: 'attention', inconclusive: 'needs_input', pass: 'done', pending: 'pending' }

// --- verification panels (rigor=high) ------------------------------------
// Client-side mirror of metrics.aggregate_panel_verdicts over the already-polled
// /cards lanes (`panel_id`, `panel_vendor`, `verdict`, `status`) joined with the
// newest `verify_panel_consensus` row from /trail. Fail closed: a recorded
// consensus and the live lanes are combined by severity, and a pass needs the
// orchestrator's recorded consensus.
const PANEL_SEVERITY: Readonly<Record<string, number>> = { reject: 3, inconclusive: 2, pending: 1, pass: 0 }

export const PANEL_TONE: Readonly<Record<string, string>> = { pass: 'pass', reject: 'reject', inconclusive: 'warn', pending: 'info' }

/** A panel's tag tone; a rejecting / inconclusive panel an owner countersign names reads calm `muted`. */
export function panelTone(p: Pick<WorkstreamPanel, 'id' | 'consensus'>, countersign: TrailDecision | null | undefined): string | undefined {
  const covered = fieldOf(countersign?.evidence, 'panel_id') === p.id && (p.consensus === 'reject' || p.consensus === 'inconclusive')
  return covered ? 'muted' : PANEL_TONE[p.consensus]
}

export const PANEL_GLYPH: Readonly<Record<string, string>> = { pass: 'check', reject: 'x', inconclusive: 'attention', pending: 'spin' }

const PASS_VERDICTS = new Set(['pass'])

const DECIDED_BUCKETS: readonly PanelBucket[] = ['pass', 'reject', 'inconclusive']

type LaneBuckets = Record<PanelBucket | 'pending', PanelLane[]>

const knownVendor = (v: unknown) => {
  const s = String(v || '').trim().toLowerCase()
  return s && s !== 'unknown' && s !== 'none' ? s : null
}

function laneBucket(verdict: unknown): PanelBucket | null {
  const s = String(verdict ?? '').trim().toLowerCase()
  if (!s) return null
  if (REJECT_VERDICTS.has(s)) return 'reject'
  if (PASS_VERDICTS.has(s)) return 'pass'
  return 'inconclusive'
}

// Lanes sorted into verdict buckets (an unfinished pass waits in `pending`), plus known vendors.
function bucketPanelLanes(lanes: readonly PanelLane[]) {
  const buckets: LaneBuckets = { pass: [], reject: [], inconclusive: [], pending: [] }
  const vendors: string[] = []
  let incomplete = false
  for (const lane of lanes) {
    const v = knownVendor(lane.vendor)
    if (v && !vendors.includes(v)) vendors.push(v)
    const complete = lane.status === 'done' && lane.bucket != null
    if (!complete) incomplete = true
    if (lane.bucket != null && (complete || lane.bucket !== 'pass')) buckets[lane.bucket].push(lane)
    else buckets.pending.push(lane)
  }
  return { buckets, vendors, incomplete }
}

function liveConsensus(buckets: LaneBuckets, incomplete: boolean, laneCount: number, vendorCount: number) {
  if (buckets.reject.length) return 'reject'
  if (buckets.inconclusive.length) return 'inconclusive'
  if (incomplete) return 'pending'
  if (laneCount >= 2 && vendorCount >= 2) return 'pass'
  return 'inconclusive'
}

function aggregatePanelLanes(lanes: readonly PanelLane[]) {
  const { buckets, vendors, incomplete } = bucketPanelLanes(lanes)
  const consensus = liveConsensus(buckets, incomplete, lanes.length, vendors.length)
  const decided = DECIDED_BUCKETS.filter(b => buckets[b].length)
  return { consensus, buckets, vendors, hasDisagreement: decided.length > 1 }
}

// "{dissenting vendor} {verdict} vs {other vendors} {verdict}: “{dissenting summary}”"
function panelDissent(buckets: LaneBuckets): PanelDissent | null {
  const worst = buckets.reject.length ? 'reject' : 'inconclusive'
  const dissent = buckets[worst]
  const others = DECIDED_BUCKETS.filter(b => b !== worst && buckets[b].length)
  if (!dissent.length || !others.length) return null
  const names = (ls: readonly PanelLane[]) => [...new Set(ls.map(l => l.vendor || 'unknown'))].join(', ')
  const vs = others.map(b => `${names(buckets[b])} ${b}`).join(', ')
  const quote = dissent.map(l => l.summary).find(Boolean)
  return { lead: `${names(dissent)} ${worst} vs ${vs}`, quote: quote ? String(quote) : null }
}

const laneIdOf = (l: unknown) => {
  const id: unknown = Array.isArray(l) ? l[0] : l && typeof l === 'object' ? fieldOf(l, 'task_id') ?? fieldOf(l, 'id') : l
  return id == null || id === '' ? null : String(id)
}

const laneIdList = (v: unknown): string[] => (Array.isArray(v) ? v.map(laneIdOf).filter((id): id is string => Boolean(id)) : [])

const laneCount = (v: unknown) => (typeof v === 'number' && Number.isInteger(v) && v > 0 ? v : 0)

// Canonical Code Check / Behavior Check lane ids first, then the legacy keys older rows carry.
const SPAWN_LANE_KEYS = ['verify_code_task_id', 'verify_behavior_task_id', 'verify_diff_task_id', 'verify_blackbox_task_id', 'task_id']

// Adds the lanes one spawn_verify row recorded to `ids`; returns its expected lane count.
function addSpawnLanes(ev: Evidence, ids: Set<string>) {
  for (const l of arrayOr(ev.panel_lanes)) {
    if (!l || typeof l !== 'object') continue
    for (const k of SPAWN_LANE_KEYS) {
      const id = fieldOf(l, k)
      if (id) ids.add(String(id))
    }
  }
  for (const id of [...laneIdList(ev.expected_lane_ids), ...laneIdList(ev.lanes)]) ids.add(id)
  return laneCount(ev.expected_lane_count)
}

// Adds the lanes a recorded consensus covered to `ids`; returns its own lane set and lane count.
function addRecordedLanes(ev: Evidence, ids: Set<string>) {
  const own = [...laneIdList(ev.lanes), ...laneIdList(ev.lane_fingerprint)]
  const recordedIds = own.length ? new Set(own) : null
  for (const id of [...own, ...laneIdList(ev.expected_lane_ids), ...laneIdList(ev.missing_lane_ids)]) ids.add(id)
  return { recordedIds, count: Math.max(laneCount(ev.expected_lane_count), laneCount(ev.lane_count)) }
}

/** A /trail row whose evidence is an object (arrays included). */
type EvidenceRow = TrailDecision & { evidence: Evidence }

const hasEvidence = (d: unknown): d is EvidenceRow => {
  const ev = fieldOf(d, 'evidence')
  return !!d && !!ev && typeof ev === 'object'
}

// Lanes a panel must contain before it can pass, mirroring backend summarize_panel's
// expected_lane_ids: every lane spawn_verify recorded plus every lane a recorded consensus
// covered. `recordedIds` is the newest consensus row's own lane set (null when unrecorded).
function expectedPanelLanes(spawnRows: readonly EvidenceRow[], row: EvidenceRow | null) {
  const ids = new Set<string>()
  let count = 0
  for (const d of spawnRows) count = Math.max(count, addSpawnLanes(d.evidence, ids))
  let recordedIds: Set<string> | null = null
  if (row) {
    const rec = addRecordedLanes(row.evidence, ids)
    recordedIds = rec.recordedIds
    count = Math.max(count, rec.count)
  }
  return { ids: [...ids], count: Math.max(count, ids.size), recordedIds }
}

const byCreated = (a: Card, b: Card) => (a.created_at || 0) - (b.created_at || 0) || String(a.id).localeCompare(String(b.id))

const byTrailTsDesc = (a: TrailDecision, b: TrailDecision) => (trailMs(b.ts) ?? 0) - (trailMs(a.ts) ?? 0)

function panelLaneOf(c: Card): PanelLane {
  return {
    cardId: c.id,
    vendor: c.panel_vendor ? String(c.panel_vendor) : 'unknown',
    model: panelLaneModel(c),
    phase: c.phase,
    status: c.status,
    verdict: c.verdict ? String(c.verdict).toLowerCase() : null,
    bucket: laneBucket(c.verdict),
    summary: c.summary || null,
    durationSeconds: startedDurationSeconds(c.status, c.active_duration_seconds, c.elapsed_seconds),
    activeDurationSeconds: durationOrNull(c.active_duration_seconds),
    elapsedSeconds: durationOrNull(c.elapsed_seconds),
    startedAt: positiveTs(c.started_at)
  }
}

// The newest recorded consensus result other than `pending` (null when unrecorded or unknown).
function recordedConsensus(row: EvidenceRow | null) {
  const r = row?.result
  return r != null && Object.hasOwn(PANEL_SEVERITY, String(r)) && r !== 'pending' ? r : null
}

// A recorded pass only vouches for the exact lane set it evaluated.
function isStaleRecording(recorded: string | null, recordedIds: Set<string> | null, liveIds: Set<string>) {
  if (recorded !== 'pass' || !recordedIds) return false
  return recordedIds.size !== liveIds.size || [...liveIds].some(x => !recordedIds.has(x))
}

// Live consensus combined with the recorded one by severity; a live pass needs a fresh recording.
function combinedConsensus(live: string, recorded: string | null, stale: boolean) {
  const consensus = live === 'pass' && (!recorded || stale) ? 'pending' : live
  return recorded && PANEL_SEVERITY[recorded]! > PANEL_SEVERITY[consensus]! ? recorded : consensus
}

// Why a panel is short of its expected lanes (null when it is not).
function shortfallReason(missingLaneIds: readonly string[], expectedCount: number, liveCount: number) {
  if (!missingLaneIds.length && !(expectedCount > liveCount)) return null
  const n = missingLaneIds.length || expectedCount - liveCount
  return `${n} expected lane(s) missing${missingLaneIds.length ? `: ${missingLaneIds.join(', ')}` : ''}`
}

function dissentOf(hasDisagreement: boolean, row: EvidenceRow | null, buckets: LaneBuckets): PanelDissent | null {
  if (!hasDisagreement) return null
  const summary = row?.evidence?.disagreement_summary
  return summary ? { lead: String(summary), quote: null } : panelDissent(buckets)
}

interface PanelRows {
  consensusRows: readonly EvidenceRow[]
  spawnRows: readonly EvidenceRow[]
}

function buildPanel(id: string, cards: readonly Card[], rows: PanelRows): WorkstreamPanel {
  const ordered = [...cards].sort(byCreated)
  const lanes = ordered.map(panelLaneOf)
  const live = aggregatePanelLanes(lanes)
  const row = rows.consensusRows.filter(d => d.evidence.panel_id === id).sort(byTrailTsDesc)[0] || null
  const recorded = recordedConsensus(row)
  const expected = expectedPanelLanes(rows.spawnRows.filter(d => String(d.evidence.panel_id ?? '') === id), row)
  const liveIds = new Set(lanes.map(l => String(l.cardId)))
  const missingLaneIds = expected.ids.filter(x => !liveIds.has(x))
  const consensus = combinedConsensus(live.consensus, recorded, isStaleRecording(recorded, expected.recordedIds, liveIds))
  const shortfall = shortfallReason(missingLaneIds, expected.count, lanes.length)
  const reason = shortfall && consensus !== 'reject' ? shortfall : null
  const hasDisagreement = live.hasDisagreement || !!row?.evidence?.has_disagreement
  return {
    id,
    consensus: reason ? 'inconclusive' : consensus,
    recorded,
    lanes,
    decided: lanes.filter(l => l.verdict).length,
    vendors: live.vendors,
    hasDisagreement,
    dissent: dissentOf(hasDisagreement, row, live.buckets),
    missingLaneIds,
    expectedLaneCount: expected.count || null,
    reason,
    createdAt: Math.max(0, ...ordered.map(c => c.created_at || 0))
  }
}

// Panels of one workstream, newest first: [{ id, consensus, lanes, decided, vendors,
// hasDisagreement, dissent, recorded, missingLaneIds, expectedLaneCount, reason, createdAt }].
// `trailDecisions` are that workstream's /trail rows (any order).
export function computeWorkstreamPanels(wsCards: LooseCards, trailDecisions: unknown): WorkstreamPanel[] {
  const groups = groupBy((wsCards || []).filter((c): c is Card => !!c && !!c.panel_id), c => String(c.panel_id))
  const rows = arrayOr(trailDecisions).filter(hasEvidence)
  const panelRows: PanelRows = {
    consensusRows: rows.filter(d => d.decision === 'verify_panel_consensus' && !d.is_superseded),
    spawnRows: rows.filter(d => d.decision === 'spawn_verify')
  }
  const out = [...groups].map(([id, cards]) => buildPanel(id, cards, panelRows))
  return out.sort((a, b) => b.createdAt - a.createdAt || b.id.localeCompare(a.id))
}

// Canonical and legacy spellings of one phase are not mixed; non-string phases stay distinct as before.
export const mixedPhases = (lanes: readonly { phase?: unknown }[]) =>
  new Set(lanes.map(l => (typeof l.phase === 'string' ? normalizeWirePhase(l.phase) : l.phase))).size > 1

// A clean pass (no disagreement, no missing lanes) folds to a 1-line summary strip.
export const isCompactPanel = (p: WorkstreamPanel | null | undefined) => !!p && p.consensus === 'pass' && !p.hasDisagreement && !(p.missingLaneIds || []).length && !p.reason

// A synthesized arena with no advisories and a confirmed cross-vendor judge folds likewise.
export const isCompactArena = (a: WorkstreamArena | null | undefined) => !!a && !a.legacy && a.status === 'synthesized' && !(a.advisories || []).length && a.judge?.cross_vendor === true

export function panelSummary(p: WorkstreamPanel, total: number) {
  // Short enough for a 280px pane; the vendor lanes below carry the per-verdict detail.
  if (p.hasDisagreement) return 'Vendors disagree'
  if (p.reason) return `Missing lanes · ${p.decided} of ${total} lanes decided`
  if (p.consensus === 'pass') return `Pass · ${p.decided} of ${total} lanes agree`
  return `${p.consensus[0]!.toUpperCase()}${p.consensus.slice(1)} · ${p.decided} of ${total} lanes`
}

const isWsMode = (m: unknown): m is string => typeof m === 'string' && WORKSTREAM_MODES.has(m)

export const newestFirst = (a: Card, b: Card) => (b.created_at || 0) - (a.created_at || 0) || String(b.id || '').localeCompare(String(a.id || ''))

interface ModeSource {
  mode: string | null
  readOnly: boolean
  reportPath: unknown
  reportExists: boolean
}

// GET /cards `workstreams[workstream]` when it names a known mode (historical `kind` only when `mode` is absent).
function apiModeSource(t: string, workstreams: unknown): ModeSource | null {
  const ws: unknown = t && isPlainRecord(workstreams) ? workstreams[t] : null
  if (!ws || typeof ws !== 'object') return null
  const mode = canonicalField(ws, 'mode', 'kind')
  if (!isWsMode(mode)) return null
  return { mode, readOnly: fieldOf(ws, 'read_only') === true, reportPath: fieldOf(ws, 'report_path'), reportExists: fieldOf(ws, 'report_exists') === true }
}

const cardMode = (c: Card | null | undefined): unknown => canonicalField(c, 'workstream_mode', 'workstream_kind')

// The newest card's `workstream_mode` (older backend; historical `workstream_kind` only when absent).
function cardModeSource(wsCards: LooseCards): ModeSource | null {
  const card = (Array.isArray(wsCards) ? wsCards : []).filter((c): c is Card => !!c && isWsMode(cardMode(c))).sort(newestFirst)[0]
  return card ? { mode: String(cardMode(card)), readOnly: false, reportPath: null, reportExists: false } : null
}

/** A start_workstream row's evidence `mode`, else the historical `kind` when `mode` is absent. */
const evidenceMode = (d: TrailDecision): unknown => canonicalField(d.evidence, 'mode', 'kind')

const isStartRow = (d: TrailDecision | null | undefined, t: string): d is TrailDecision =>
  !!d && d.decision === 'start_workstream' && (!t || !d.workstream || d.workstream === t) && isWsMode(evidenceMode(d))

// The newest start_workstream /trail row of the workstream.
function trailModeSource(trailRows: readonly (TrailDecision | null | undefined)[] | null | undefined, t: string): ModeSource | null {
  const row = (Array.isArray(trailRows) ? trailRows : []).filter((d): d is TrailDecision => isStartRow(d, t)).sort(byTrailTsDesc)[0]
  return row ? { mode: String(evidenceMode(row)), readOnly: fieldOf(row.evidence, 'read_only') === true, reportPath: null, reportExists: false } : null
}

const NO_MODE: ModeSource = { mode: null, readOnly: false, reportPath: null, reportExists: false }

// { mode, readOnly, reportName, reportExists } for one workstream. Sources, in order: GET /cards
// `workstreams`, the newest card `workstream_mode` (older backend), the newest start_workstream row.
export function workstreamMode(workstream: unknown, workstreams: unknown, wsCards: LooseCards, trailRows: readonly (TrailDecision | null | undefined)[] | null | undefined): WorkstreamMode {
  const t = String(workstream || '')
  const src = apiModeSource(t, workstreams) ?? cardModeSource(wsCards) ?? trailModeSource(trailRows, t) ?? NO_MODE
  const investigate = src.mode === 'investigate'
  return { mode: src.mode, readOnly: src.readOnly || investigate, reportName: investigate ? safeBasename(src.reportPath) : null, reportExists: investigate && src.reportExists }
}

interface ArenaStatusInfo { label: string; tone: string; callout?: string; copy?: string }

const ARENA_STATUS: Readonly<Record<string, ArenaStatusInfo>> = {
  candidates_in_progress: { label: 'in progress', tone: 'info' },
  ready_for_synthesis: { label: 'ready', tone: 'info' },
  judging: { label: 'judging', tone: 'info' },
  synthesized: { label: 'synthesized', tone: 'pass' },
  needs_attention: { label: 'attention', tone: 'warn', callout: 'advisory', copy: 'A candidate needs attention before the judge can run.' },
  degraded: { label: 'degraded', tone: 'warn', callout: 'degraded', copy: 'No cross-vendor judge was available; the judge shares a vendor with a candidate.' },
  blocked: { label: 'blocked', tone: 'reject', callout: 'blocked', copy: 'The arena cannot reach a judge. Unblock a candidate card or start a new arena.' }
}

export const ARENA_RUN_ICON: Readonly<Record<string, string>> = { ready: 'check', done: 'check', running: 'spin', 'no-artifact': 'attention', failed: 'x' }

const ARENA_FAILED = new Set(['blocked', 'failed', 'error'])

export function arenaRunState(status: unknown, artifactReady: unknown) {
  const s = String(status || '').toLowerCase()
  if (s === 'done') return artifactReady === true ? 'ready' : artifactReady === false ? 'no-artifact' : 'done'
  if (s === 'running') return 'running'
  if (ARENA_FAILED.has(s)) return 'failed'
  return null
}

const arenaStr = barrierStr

/** `v && typeof v === 'object'`: a wire object to read arena fields from (arrays included). */
const isArenaObj = (v: unknown): v is Readonly<Record<string, unknown>> => !!v && typeof v === 'object'

const optBool = (v: unknown) => (typeof v === 'boolean' ? v : null)

function arenaCandidateOf(c: Readonly<Record<string, unknown>>): ArenaCandidate {
  return {
    slot: arenaStr(c.slot),
    vendor: arenaStr(c.vendor),
    model: arenaStr(c.model),
    task_id: arenaStr(c.task_id),
    status: arenaStr(c.status),
    artifact_ready: optBool(c.artifact_ready)
  }
}

function arenaJudgeOf(j: Readonly<Record<string, unknown>>): ArenaJudge {
  return {
    task_id: arenaStr(j.task_id),
    status: arenaStr(j.status),
    vendor: arenaStr(j.vendor),
    model: arenaStr(j.model),
    cross_vendor: optBool(j.cross_vendor)
  }
}

const arenaCandidate = (c: unknown) => (isArenaObj(c) ? arenaCandidateOf(c) : null)

const arenaJudge = (j: unknown) => (isArenaObj(j) ? arenaJudgeOf(j) : null)

function apiArena(a: Readonly<Record<string, unknown>>, t: string): WorkstreamArena {
  return {
    arena_id: String(a.arena_id),
    workstream: t,
    title: arenaStr(a.title),
    target: arenaStr(a.target),
    status: arenaStr(a.status),
    legacy: false,
    created_at: typeof a.created_at === 'number' && Number.isFinite(a.created_at) ? a.created_at : null,
    candidates: arrayOr(a.candidates).map(arenaCandidate).filter((c): c is ArenaCandidate => Boolean(c)),
    judge: arenaJudge(a.judge),
    advisories: arrayOr(a.advisories).filter((x): x is string => Boolean(arenaStr(x)))
  }
}

// An arena rebuilt from its cards' `arena_*` tags (older backend: status unknown).
function legacyArena(id: string, cards: readonly Card[], t: string): WorkstreamArena {
  const ordered = [...cards].sort(byCreated)
  const judgeCard = ordered.filter(c => c.arena_role === 'judge').sort(newestFirst)[0]
  return {
    arena_id: id,
    workstream: t,
    title: null,
    target: arenaStr(ordered.find(c => arenaStr(c.arena_target))?.arena_target),
    status: null,
    legacy: true,
    created_at: Math.max(0, ...ordered.map(c => c.created_at || 0)),
    candidates: ordered.filter(c => c.arena_role === 'candidate').map(c => arenaCandidateOf({ slot: c.arena_slot, vendor: c.arena_vendor, model: formatPhaseModelLabel(c), task_id: c.id, status: c.status })),
    judge: judgeCard ? arenaJudgeOf({ task_id: judgeCard.id, status: judgeCard.status, vendor: judgeCard.arena_vendor, model: formatPhaseModelLabel(judgeCard) }) : null,
    advisories: []
  }
}

const isArenaTagged = (c: LooseCard): c is Card => !!c && !!arenaStr(c.arena_id) && (c.arena_role === 'candidate' || c.arena_role === 'judge')

// Newest-first arenas of one workstream from GET /cards `arenas`; when an older backend omits
// `arenas`, rebuilt from card `arena_*` tags (status unknown, marked `legacy`).
export function computeWorkstreamArenas(workstream: unknown, wsCards: LooseCards, apiArenas: unknown): WorkstreamArena[] {
  const t = String(workstream || '')
  if (!t) return []
  if (Array.isArray(apiArenas)) {
    return arrayOr(apiArenas)
      .filter((a): a is Readonly<Record<string, unknown>> => isArenaObj(a) && canonicalField(a, 'workstream', 'tenant') === t && !!arenaStr(a.arena_id))
      .map(a => apiArena(a, t))
  }
  const tagged = (Array.isArray(wsCards) ? wsCards : []).filter(isArenaTagged)
  const out = [...groupBy(tagged, c => String(c.arena_id))].map(([id, cards]) => legacyArena(id, cards, t))
  return out.sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0) || b.arena_id.localeCompare(a.arena_id))
}

export function arenaStatusInfo(a: WorkstreamArena) {
  if (a.legacy || !a.status) return { label: 'from cards', tone: undefined, title: 'Older backend: rebuilt from card tags; arena status and artifact readiness unknown' }
  const s = ARENA_STATUS[a.status]
  return s ? { ...s, title: `Status: ${a.status}` } : { label: a.status, tone: undefined, title: `Status: ${a.status}` }
}

export function arenaCounts(a: WorkstreamArena) {
  const n = a.candidates.length
  if (a.legacy) {
    const done = a.candidates.filter(c => c.status === 'done').length
    return { n, k: done, text: `${done}/${n} done`, title: `${done} of ${n} candidate cards done` }
  }
  const ready = a.candidates.filter(c => c.artifact_ready === true).length
  return { n, k: ready, text: `${ready}/${n} ready`, title: `${ready} of ${n} candidate artifacts ready` }
}

const calloutText = (advisories: readonly string[], s: ArenaStatusInfo | null | undefined) => advisories[0] || s!.copy

const calloutTitle = (advisories: readonly string[], s: ArenaStatusInfo | null | undefined) => (advisories.length ? advisories.join('\n') : s!.copy)

export function arenaCallout(a: WorkstreamArena) {
  const s = a.legacy ? null : ARENA_STATUS[String(a.status)]
  const advisories = a.advisories || []
  if (!s?.callout && !advisories.length) return null
  const kind = s?.callout || 'advisory'
  return { kind, tone: kind === 'blocked' ? undefined : 'warn', text: calloutText(advisories, s), title: calloutTitle(advisories, s) }
}

// Unit-scoped strips: a unit shows the panel governing its current round (never a
// superseded one); an arena belongs to the unit holding one of its cards.
export const panelOfUnit = (panels: readonly WorkstreamPanel[], unit: { activePanelIds?: readonly string[] | null }) => panels.find(p => (unit.activePanelIds || []).includes(p.id)) || null

export const arenaOfCards = (arenas: readonly WorkstreamArena[], ids: ReadonlySet<string>) => arenas.find(a => [...a.candidates.map(c => c.task_id), a.judge?.task_id].some(id => id && ids.has(id))) || null
