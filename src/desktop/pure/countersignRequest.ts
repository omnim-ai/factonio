// Owner Countersign (pure, fail-closed): the exact `POST /countersign` target of one PR Unit's settled
// current-round failing set, or null whenever a field is unsafe or the round cannot be countersigned (the
// sidebar then renders no Countersign action at all), plus the response / error and settled-record views.
import type { Card, PublishPanel, TrailDecision, Unit } from '../types/domain'
import { barrierStr, fieldOf, isPlainRecord, recordOr } from './barrier'
import { posInt } from './cards'
import { WORKSTREAM_SLUG_RE } from './constants'
import { fullSha, isRepoPath } from './countersign'
import type { CountersignTarget } from './countersign'
import { normalizeWirePhase } from './formatters'
import { describeSaveError, restErrorParts } from './repos'
import { cardHeads, unitFailingSet } from './workstreams'

/** The pinned identity of one countersign (`POST /countersign` minus `why` / `confirmed` / `idempotency_key`). */
export interface CountersignRequest {
  repo: string
  change_id: number
  expected_head_sha: string
  verify_card_ids: string[]
  panel_id: string | null
  workstream: string | null
}

/** The canonical identity an owner acknowledges: repo, change, head, failing card set (order-free), panel, workstream. */
export const countersignTargetKey = (req: CountersignRequest): string =>
  JSON.stringify([req.repo, req.change_id, req.expected_head_sha, [...req.verify_card_ids].sort(), req.panel_id, req.workstream])

/** The JSON body the sidebar posts (empty / null optional fields omitted). */
export interface CountersignBody {
  repo: string
  change_id: number
  expected_head_sha: string
  verify_card_ids?: string[]
  panel_id?: string
  workstream?: string
  why: string
  confirmed: true
}

type RequestUnit = Pick<Unit, 'key' | 'kind' | 'badge' | 'cards' | 'rounds' | 'merged' | 'countersign' | 'checks'>

// `trail/countersign._COUNTERSIGN_ID_RE`: a Kanban card or panel id, barrier-clean.
const SAFE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/
const OPEN_BADGES: ReadonlySet<unknown> = new Set(['Rejected', 'Inconclusive'])

const isSafeId = (v: unknown): v is string => typeof v === 'string' && SAFE_ID_RE.test(v) && barrierStr(v) === v

const own = (table: Readonly<Record<string, string>>, key: string): string | undefined => (Object.hasOwn(table, key) ? table[key] : undefined)

// A PR Unit reading Rejected / Inconclusive, not landed, not countersigned, with no Mechanical Verification hold.
const isOpenUnit = (u: RequestUnit) => u.kind === 'pr' && OPEN_BADGES.has(u.badge) && !u.merged && !u.countersign && !u.checks?.blocked

// The current round's card ids, only once every one of its cards finished (no pending / active lane, no block).
function settledRoundIds(u: RequestUnit): Set<string> | null {
  const cards = u.rounds[u.rounds.length - 1]?.cards ?? []
  return cards.length && cards.every(c => c.status === 'done') ? new Set(cards.map(c => String(c.id))) : null
}

// Empty is no workstream; anything else must be a canonical slug.
function workstreamOf(v: unknown): string | null | false {
  if (v == null || v === '') return null
  return typeof v === 'string' && WORKSTREAM_SLUG_RE.test(v) && barrierStr(v) === v ? v : false
}

const safeCards = (ids: readonly string[], current: ReadonlySet<string>) => ids.every(id => isSafeId(id) && current.has(id))

// The failing set of an open Unit's settled current round, the cards it covers and that round's card ids, else null.
function openTarget(unit: RequestUnit, panels: readonly PublishPanel[] | null | undefined) {
  const current = isOpenUnit(unit) ? settledRoundIds(unit) : null
  const f = current ? unitFailingSet(unit, panels ? [...panels] : null) : null
  return f && current ? { t: f.target, covered: f.covered, current } : null
}

// One full head SHA every covered card names, a safe repo, and safe card / panel ids that all belong to the current round.
const isSafeTarget = (t: CountersignTarget, covered: readonly Card[], current: ReadonlySet<string>) =>
  t.heads.length === 1 && covered.every(c => cardHeads(c).length > 0) && isRepoPath(t.repo) && safeCards(t.cardIds, current) && (t.panelId === null || isSafeId(t.panelId))

/** The countersign target of `unit`'s settled current-round failing set, else null (the action is then omitted). */
export function countersignRequest(unit: RequestUnit, panels: readonly PublishPanel[] | null | undefined, workstream: unknown): CountersignRequest | null {
  const open = openTarget(unit, panels)
  const ws = workstreamOf(workstream)
  const t = open?.t
  if (!open || !t || ws === false || !posInt(t.changeId) || !isSafeTarget(t, open.covered, open.current)) return null
  return { repo: t.repo, change_id: t.changeId, expected_head_sha: t.heads[0]!, verify_card_ids: [...t.cardIds], panel_id: t.panelId, workstream: ws }
}

/** The `POST /countersign` body for `req` and the trimmed owner rationale. */
export function countersignBody(req: CountersignRequest, why: string): CountersignBody {
  return {
    repo: req.repo,
    change_id: req.change_id,
    expected_head_sha: req.expected_head_sha,
    ...(req.verify_card_ids.length ? { verify_card_ids: [...req.verify_card_ids] } : {}),
    ...(req.panel_id ? { panel_id: req.panel_id } : {}),
    ...(req.workstream ? { workstream: req.workstream } : {}),
    why: why.trim(),
    confirmed: true
  }
}

const CHECK_OF: Readonly<Record<string, string>> = { 'verify-code': 'Code Check', 'verify-behavior': 'Behavior Check' }

/** The checks one countersign covers, in Code, Behavior, panel order (`Covers` fact). */
export function countersignCovers(req: CountersignRequest, cards: readonly Card[]): string[] {
  const named = new Set(req.verify_card_ids)
  const checks = new Set(cards.filter(c => named.has(String(c.id))).map(c => own(CHECK_OF, normalizeWirePhase(c.phase)) ?? 'Verify Check'))
  const ordered = ['Code Check', 'Behavior Check', 'Verify Check'].filter(x => checks.has(x))
  return req.panel_id ? [...ordered, 'Verification Panel'] : ordered
}

/** A recorded countersign as the sidebar confirms it. */
export interface CountersignSuccess {
  title: string
  id: string | null
}

const DECISION_ID_RE = /^d_[A-Za-z0-9]{1,64}$/

const decisionId = (v: unknown) => (typeof v === 'string' && DECISION_ID_RE.test(v) && barrierStr(v) === v ? v : null)

/** `201` / `200` answer: settled pre-land, or reconciled as merged (an out-of-band merge at the countersigned head). */
export function countersignSuccess(res: unknown): CountersignSuccess {
  const merged = fieldOf(fieldOf(res, 'reconciled'), 'merged') === true
  return { title: merged ? 'Countersigned and reconciled as merged' : 'Rejection countersigned', id: decisionId(fieldOf(fieldOf(res, 'countersign'), 'id')) }
}

/** A failed `POST /countersign`: `unsupported` (an older gateway without the route) never retries by itself. */
export interface CountersignFailure {
  kind: 'unsupported' | 'error'
  status: number | null
  detail: string
  /** `409`: the failing set the server expects (`Expected cards: … · panel: …`), else null. */
  expected: string | null
}

const parsed = (body: unknown): unknown => {
  if (typeof body !== 'string') return body
  try { return JSON.parse(body) } catch { return null }
}

// FastAPI `{detail: {ok, error, expected: {verify_card_ids, panel_id}}}` -> `Expected cards: a, b · panel: vp_x`.
function expectedText(body: unknown): string | null {
  const b = recordOr(parsed(body))
  const ex = recordOr(fieldOf(isPlainRecord(b.detail) ? b.detail : b, 'expected'))
  const ids = Array.isArray(ex.verify_card_ids) ? ex.verify_card_ids.filter(isSafeId) : []
  const parts = [ids.length ? `Expected cards: ${ids.join(', ')}` : null, isSafeId(ex.panel_id) ? `Expected panel: ${ex.panel_id}` : null].filter(Boolean)
  return parts.length ? parts.join(' · ') : null
}

// A missing route (FastAPI's generic `Not Found`, or no detail) or method; a `404` naming an unregistered repo is a real error.
const isMissingRoute = (status: number | null, detail: string) => status === 405 || (status === 404 && /^(?:Not Found|HTTP 404)$/i.test(detail))

export function countersignFailure(err: unknown): CountersignFailure {
  const { status, detail: raw } = describeSaveError(err)
  const detail = barrierStr(raw) ?? ''
  if (isMissingRoute(status, detail)) return { kind: 'unsupported', status, detail, expected: null }
  return { kind: 'error', status, detail, expected: status === 409 ? expectedText(restErrorParts(err).body) : null }
}

/** The settled record of a Countersigned check drawer: rationale, owner surface, decision id and pinned head. */
export interface CountersignRecordView {
  why: string | null
  actor: string
  id: string | null
  head: string | null
}

const ACTOR_LABEL: Readonly<Record<string, string>> = { human: 'Owner (Desktop)', cli: 'Owner (CLI)' }

export function countersignRecordView(row: TrailDecision): CountersignRecordView {
  const why = typeof row.why === 'string' ? barrierStr(row.why.trim()) : null
  return { why: why || null, actor: own(ACTOR_LABEL, String(row.actor)) ?? 'Owner', id: decisionId(row.id), head: fullSha(fieldOf(row.evidence, 'head_sha')) }
}
