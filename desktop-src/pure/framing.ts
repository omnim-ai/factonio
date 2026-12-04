// Option A Unified Inline Ledger (sidebar framing): one flat row per framing card, and one Arena
// ledger card merging the arena's candidates and judge (never also rendered as plain rows).
import type { ArenaCandidate, Card, WorkstreamArena, WorkstreamMode, WorkstreamUnits } from '../types/domain'
import { arrayOr, barrierStr, fieldOf, needsInput, stripTag } from './barrier'
import { startedDurationSeconds } from './cardTimers'
import { PHASE_RANK } from './constants'
import { kebabSlug, normalizeWirePhase } from './formatters'
import { arenaCallout, arenaCounts, arenaRunState, arenaStatusInfo } from './panels'
import { framingStrip } from './sidebar'
import type { FramingStripItem, StageTone } from './sidebar'
import { enhanceCardCallouts } from './summaries'
import { resolveCardModel, shortModelName } from './vendor'
import { cardCallouts, isAttention } from './workstreams'

/** One 1-line ledger row: a framing stage card, an arena candidate or the arena judge. */
export interface FramingLedgerRow {
  key: string
  card: Card | null
  role: 'stage' | 'candidate' | 'judge'
  label: string
  /** The short model name shown inline (hidden on narrow rails; the full one is in `title`). */
  model: string | null
  title: string
  tone: StageTone
  /** Shown instead of the duration: `waiting` / `held` (unstarted), `failed`, `no artifact`. */
  note: string | null
  /** A judge sharing a vendor with a candidate (`cross_vendor === false`): a non-hue cue. */
  sameVendor: boolean
}

export interface ArenaLedgerView {
  arenaId: string
  title: string
  topic: string | null
  pill: { text: string; tone: StageTone; title: string }
  tone: StageTone | null
  candidates: FramingLedgerRow[]
  judge: FramingLedgerRow | null
}

export interface FramingCallout {
  key: string
  kind: string
  tone: string | undefined
  text: string | null
  title: string | null
  headline: string | null
  detail: string | null
  /** The needs_input card a `Reply in chat` answers. */
  ask: Card | null
}

export interface FramingViewModel {
  rows: FramingLedgerRow[]
  arena: ArenaLedgerView | null
  callouts: FramingCallout[]
  /** Investigations: whether investigation.md exists; null otherwise. */
  report: { ready: boolean } | null
  /** The folded 1-line summary steps (Define / Design / Report). */
  steps: FramingStripItem[]
  /** Delivery Units exist below: the ledger folds behind its summary toggle. */
  foldable: boolean
  folded: boolean
  tone: StageTone | null
}

const RUN_TONE: Readonly<Record<string, StageTone>> = { ready: 'ok', done: 'ok', running: 'run', 'no-artifact': 'warn', failed: 'bad' }
const RUN_NOTE: Readonly<Record<string, string>> = { failed: 'failed', 'no-artifact': 'no artifact' }
const PILL_TONE: Readonly<Record<string, StageTone>> = { info: 'run', pass: 'ok', warn: 'warn', reject: 'bad' }
const HELD_STATUS = new Set(['blocked', 'needs_attention'])

// Not yet started: no card, or a `todo` / `ready` card without active time (its wall age is no duration).
const unstarted = (c: Card | null) => !c || startedDurationSeconds(c.status, c.active_duration_seconds, 0) === null

const firstUpper = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

function stageTone(c: Card, wsCards: Card[], design: Card | null): StageTone {
  if (needsInput(c) || c.id === design?.id) return 'warn'
  if (isAttention(c, wsCards)) return 'bad'
  return c.status === 'running' ? 'run' : c.status === 'done' ? 'ok' : 'wait'
}

function stageRow(c: Card, wsCards: Card[], mode: WorkstreamMode, design: Card | null): FramingLedgerRow {
  const phase = normalizeWirePhase(c.phase)
  const label = mode.mode === 'investigate' && phase === 'define' ? 'Investigate' : firstUpper(phase)
  const m = resolveCardModel(c)
  const tone = stageTone(c, wsCards, design)
  return { key: c.id, card: c, role: 'stage', label, model: m?.short ?? null, title: `${label}${m ? ` · ${m.full}` : ''}: ${c.status || 'queued'}`, tone, note: unstarted(c) ? 'waiting' : null, sameVendor: false }
}

const cardOf = (id: string | null, wsCards: Card[]) => (id ? wsCards.find(c => c.id === id) ?? null : null)

/** An arena participant (candidate or judge) as read by its ledger row. */
interface Participant {
  role: 'candidate' | 'judge'
  key: string
  taskId: string | null
  vendor: string
  model: string | null
  /** `arenaRunState` of a spawned participant, else null. */
  run: string | null
  /** The unstarted note: `waiting`, or `held` for a judge behind a failed or blocked arena. */
  wait: string
  title: (model: string) => string
  sameVendor: boolean
}

function participantRow(p: Participant, wsCards: Card[]): FramingLedgerRow {
  const card = cardOf(p.taskId, wsCards)
  const model = shortModelName(p.model) ?? resolveCardModel(card)?.short ?? null
  const run = String(p.run)
  return {
    key: p.key, card, role: p.role, label: p.vendor, model, title: p.title(model ? `${p.vendor}/${model}` : p.vendor),
    tone: RUN_TONE[run] ?? 'wait', note: RUN_NOTE[run] ?? (p.run === null && unstarted(card) ? p.wait : null), sameVendor: p.sameVendor
  }
}

function candidateRow(x: ArenaCandidate, wsCards: Card[]): FramingLedgerRow {
  const slot = x.slot ? ` ${x.slot}` : ''
  const tail = `${x.status || 'queued'}${x.artifact_ready === true ? ', artifact ready' : ''}`
  return participantRow({
    role: 'candidate', key: x.task_id || `slot:${x.slot}`, taskId: x.task_id, vendor: x.vendor || 'unknown', model: x.model,
    run: arenaRunState(x.status, x.artifact_ready), wait: 'waiting', title: m => `Candidate${slot} · ${m}: ${tail}`, sameVendor: false
  }, wsCards)
}

const crossText = (cross: boolean | null) => (cross === false ? ', same vendor as a candidate' : cross ? ', cross-vendor' : '')

function judgeRow(a: WorkstreamArena, wsCards: Card[], held: boolean): FramingLedgerRow | null {
  const j = a.judge
  if (!j) return null
  const tail = `${j.task_id ? j.status || 'queued' : 'not spawned yet'}${crossText(j.cross_vendor)}`
  return participantRow({
    role: 'judge', key: j.task_id || `judge:${a.arena_id}`, taskId: j.task_id, vendor: j.vendor || 'unknown', model: j.model,
    run: j.task_id ? arenaRunState(j.status, null) : null, wait: held ? 'held' : 'waiting', title: m => `Judge · ${m}: ${tail}`, sameVendor: j.cross_vendor === false
  }, wsCards)
}

function arenaPill(a: WorkstreamArena, failed: number) {
  const cnt = arenaCounts(a)
  const st = arenaStatusInfo(a)
  const frac = `${cnt.k}/${cnt.n}`
  const title = `${st.title} · ${cnt.title}`
  if (a.legacy || !a.status) return { text: cnt.text, tone: cnt.k === cnt.n ? 'ok' : 'run', title } as const
  if (failed) return { text: `${frac} · ${failed} failed`, tone: 'bad', title } as const
  const tone = PILL_TONE[String(st.tone)] ?? 'run'
  return { text: a.status === 'candidates_in_progress' ? cnt.text : `${st.label} · ${frac}`, tone, title }
}

/** The unified Arena ledger card: `<Target> · Arena`, a status/progress pill, candidates and the judge. */
export function arenaLedger(a: WorkstreamArena, wsCards: Card[]): ArenaLedgerView {
  const candidates = a.candidates.map(x => candidateRow(x, wsCards))
  const failed = candidates.filter(r => r.tone === 'bad').length
  const pill = arenaPill(a, failed)
  const target = barrierStr(a.target)
  return {
    arenaId: a.arena_id,
    title: target ? `${firstUpper(target)} · Arena` : 'Arena',
    topic: barrierStr(a.title),
    pill,
    tone: pill.tone === 'bad' || pill.tone === 'warn' ? pill.tone : null,
    candidates,
    judge: judgeRow(a, wsCards, failed > 0 || HELD_STATUS.has(String(a.status)))
  }
}

const phaseRank = (c: Card) => PHASE_RANK[normalizeWirePhase(c.phase)] ?? 5

// Every framing card's callouts (once per kind, headline or text, and detail), then the arena's.
function framingCallouts(cards: Card[], wsCards: Card[], a: WorkstreamArena | null): FramingCallout[] {
  const out = new Map<string, FramingCallout>()
  for (const c of cards) {
    for (const co of enhanceCardCallouts(c, cardCallouts(c, wsCards), wsCards)) {
      out.set(`${co.kind}|${co.headline ?? co.text}|${co.detail ?? ''}`, { key: `${c.id}:${co.kind}`, kind: co.kind, tone: co.tone, text: co.text, title: null, headline: co.headline, detail: co.detail, ask: needsInput(c) ? c : null })
    }
  }
  const aco = a ? arenaCallout(a) : null
  const arenaCo = aco ? [{ key: `arena:${aco.kind}`, kind: aco.kind, tone: aco.tone, text: aco.text ?? null, title: aco.title ?? null, headline: null, detail: null, ask: null }] : []
  return [...out.values(), ...arenaCo]
}

const arenaIds = (arena: WorkstreamArena | null) => (arena ? [...arena.candidates.map(x => x.task_id), arena.judge?.task_id] : [])

/** Shared cards split into the framing ledger's (Define/Design or `arena` participants) and the rest (plain card rows). */
export function splitSharedCards(shared: readonly Card[], arena: WorkstreamArena | null): { framing: Card[]; other: Card[] } {
  const ids = arenaIds(arena)
  const isFraming = (c: Card) => phaseRank(c) < 2 || ids.includes(c.id)
  return { framing: shared.filter(isFraming), other: shared.filter(c => !isFraming(c)) }
}

/** The framing view: stage rows (arena participants excluded), the arena ledger, callouts and fold state. */
export function buildFramingView(part: WorkstreamUnits, mode: WorkstreamMode, arena: WorkstreamArena | null, wsCards: Card[], designCard: Card | null, open = true): FramingViewModel {
  const ids = arenaIds(arena)
  const { framing } = splitSharedCards(part.sharedCards, arena)
  const stage = framing.filter(c => !ids.includes(c.id)).sort((a, b) => phaseRank(a) - phaseRank(b) || (a.created_at || 0) - (b.created_at || 0))
  const rows = stage.map(c => stageRow(c, wsCards, mode, designCard))
  const ledger = arena ? arenaLedger(arena, wsCards) : null
  const { items, attn } = framingStrip(part.framing, mode)
  const foldable = part.units.length > 0
  const bad = rows.some(r => r.tone === 'bad')
  return {
    rows,
    arena: ledger,
    callouts: framingCallouts(framing, wsCards, arena),
    report: mode.mode === 'investigate' ? { ready: mode.reportExists } : null,
    steps: items,
    foldable,
    folded: foldable && !open,
    tone: bad ? 'bad' : attn || rows.some(r => r.tone === 'warn') ? 'warn' : null
  }
}

// --- pre-PR workstream header ---------------------------------------------------------------

/** Every repository a workstream's `<owner>-<repo>-` prefix may come from, before any PR exists. */
export function workstreamRepoCandidates(workstream: string, known: readonly unknown[], arenas: unknown, cards: readonly Card[]): string[] {
  const out: unknown[] = [...known]
  for (const a of arrayOr(arenas)) if (fieldOf(a, 'workstream') === workstream) out.push(fieldOf(a, 'repo'))
  for (const c of cards) out.push(c.pr?.repo, c.local_target?.repo)
  return [...new Set(out.map(barrierStr).filter((r): r is string => r !== null))]
}

function topicOf(wsCards: readonly Card[], arenas: readonly WorkstreamArena[]): string | null {
  for (const a of arenas) if (barrierStr(a.title)) return a.title
  const framing = wsCards.filter(c => phaseRank(c) < 2).sort((a, b) => (a.created_at || 0) - (b.created_at || 0))
  for (const c of framing) {
    const t = barrierStr(stripTag(c.title))
    if (t) return t
  }
  return null
}

// `validators.make_workstream` keeps 24 characters of the label and 64 of the whole slug.
const TAIL_MAX = 24
const SLUG_MAX = 64

// The header slug hides a cleaner topic: an unstripped `<owner>-<repo>-<topic>` slug (repository
// unknown), or a `make_workstream` tail hard-truncated to a strict prefix of the kebabized topic.
function slugHidesTopic(workstream: string, name: { repo: string | null; slug: string }, k: string): boolean {
  const cut = (t: string) => k !== t && k.startsWith(t) && (t.length >= TAIL_MAX || workstream.length >= SLUG_MAX)
  if (name.repo !== null) return cut(name.slug.toLowerCase())
  const parts = workstream.toLowerCase().split('-')
  return parts.some((_, i) => i > 1 && (parts.slice(i).join('-') === k || cut(parts.slice(i).join('-'))))
}

/** A barrier-clean topic (arena title, else the first framing card title) to show instead of the slug, else null. */
export function workstreamFallbackTopic(workstream: string, name: { repo: string | null; slug: string }, wsCards: readonly Card[], arenas: readonly WorkstreamArena[]): string | null {
  const topic = workstream ? topicOf(wsCards, arenas) : null
  const k = kebabSlug(topic ?? '')
  return k && slugHidesTopic(workstream, name, k) ? topic : null
}
