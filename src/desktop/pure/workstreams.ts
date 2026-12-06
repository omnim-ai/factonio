import type { Card, CardArenaTagView, CardCallout, FramingSteps, LooseCard, LooseCards, PrRef, PublishPanel, TrailDecision, Unit, UnitChecks, UnitCore, UnitFixLoop, UnitFlow, UnitFlowInput, UnitGate, UnitMergeGate, UnitPrChip, UnitRetry, UnitRound, UnitStatusView, UnitSummaryPart, VerifyLanes, VerifyPhase, WorkstreamGroup, WorkstreamUnits } from '../types/domain'
import { ANSI_RE, FULL_SHA_RE, REPO_PATH, arrayOr, barrierStr, canonicalField, cardText, fieldOf, isPlainRecord, needsInput, recordOr, stripTag } from './barrier'
import { latestCard, posInt } from './cards'
import { workstreamMechanicalVerifications } from './checkTimers'
import { countersignForUnit, countersignRows, countersignedCardIds, fullSha, isRepoPath } from './countersign'
import type { CountersignTarget } from './countersign'
import { isLegacyGateMeta, resolveUnitMergeGate, unitChangeRef } from './ci'
import { resolveUnitMechanicalVerification } from './checks'
import { ARCHIVE_DETAIL_MAX, PHASE_LABEL, STATUS_FILTERS, WORKSTREAM_SLUG_RE } from './constants'
import { cardChangeUrl, changeUrlRepo } from './forge'
import { groupBy, low, normalizeWirePhase, plural, verdictTone, wsName } from './formatters'
import { PANEL_NODE, computeWorkstreamPanels, newestFirst } from './panels'
import { publishEligibility } from './publish'
import { designApprovalState, supersededIds, unsupersededRows } from './trail'

type UnitPanels = PublishPanel[] | null | undefined

type StatusBucket = 'attention' | 'done' | 'active'

/** A card slot that is an object (arrays included, exactly like `c && typeof c === 'object'`). */
const isCardObj = (c: unknown): c is Card => !!c && typeof c === 'object'

// A reject / inconclusive is unresolved until it is superseded inside its own delivery unit
// (isSupersededVerdict): a pass or fix round on another PR never clears it.
// An owner countersign covering the card's current-round failing set resolves it too (countersignCoverage).
export function isUnresolvedVerdict(c: LooseCard, wsCards: LooseCards, tone: string, wsMeta?: unknown, wsTrail?: WsTrail) {
  if (verdictTone(c?.verdict) !== tone || countersignCoverage(wsCards, wsMeta, wsTrail).byCard.has(String(c?.id))) return false
  return !isSupersededVerdict(c, unitCardsOf(c, wsCards, wsMeta, wsTrail))
}

export const isUnresolvedReject = (c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) => isUnresolvedVerdict(c, wsCards, 'reject', wsMeta, wsTrail)

export const isUnresolvedInconclusive = (c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) => isUnresolvedVerdict(c, wsCards, 'warn', wsMeta, wsTrail)

// A hard block: a non-`needs_input` block or a triage card (a newer round can supersede it).
const isHardBlock = (c: LooseCard): c is Card => isCardObj(c) && ((c.status === 'blocked' && !needsInput(c)) || c.status === 'triage')

// A delivery-unit hard block is superseded exactly like a verdict (isSupersededVerdict); `needs_input`
// and shared framing cards (Define / Design) never are.
export function isSupersededBlock(card: LooseCard, unitCards: unknown) {
  return isHardBlock(card) && isUnitCard(card) && arrayOr(unitCards).some(o => supersedes(o, card))
}

// May a card stamped `peer` supersede a hard block stamped `mine`? `unlinked` is a sentinel, not a
// shared Unit: there only an equal explicit slug matches; elsewhere distinct explicit slugs never do.
const isBlockPeerSlug = (peer: string | null, mine: string | null, unlinked: boolean) =>
  unlinked ? mine !== null && peer === mine : peer === null || mine === null || peer === mine

// The cards that may supersede hard block `c`: its delivery unit, within explicit `unit` boundaries.
function blockPeersOf(c: Card, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  const mine = unitSlug(c)
  const unlinked = unitKeyOf(c, wsCards, wsMeta, wsTrail) === 'unlinked'
  return unitCardsOf(c, wsCards, wsMeta, wsTrail).filter(o => isCardObj(o) && isBlockPeerSlug(unitSlug(o), mine, unlinked))
}

// A block that still needs the user: any `needs_input`, or a hard block no newer round superseded.
export function isUnresolvedBlock(c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  return needsInput(c) || (isHardBlock(c) && !isSupersededBlock(c, blockPeersOf(c, wsCards, wsMeta, wsTrail)))
}

export const isAttention = (c: Card, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) =>
  isUnresolvedBlock(c, wsCards, wsMeta, wsTrail) || isUnresolvedReject(c, wsCards, wsMeta, wsTrail) || isUnresolvedInconclusive(c, wsCards, wsMeta, wsTrail)

// --- Sidebar spine layout: Initiative → Delivery Units (pure core) ----------
// Structural partition only: PR number, local branch, parent links and card order.
// No title parsing anywhere (spec non-goal).
const UNIT_PHASES: ReadonlySet<unknown> = new Set(['build', 'verify-code', 'verify-behavior'])

// A card's canonical phase: historical wire names (`implement`, `verify-diff`, `verify-blackbox`) fold onto `build` / `verify-code` / `verify-behavior`.
const phaseOf = (c: { phase?: unknown } | null | undefined) => normalizeWirePhase(c?.phase)

const byChrono = (a: Card, b: Card) => (a.created_at || 0) - (b.created_at || 0) || String(a.id ?? '').localeCompare(String(b.id ?? ''))

function cardIndex(cards: unknown): Map<string, Card> {
  const m = new Map<string, Card>()
  for (const c of arrayOr(cards)) if (isCardObj(c) && c.id != null) m.set(String(c.id), c)
  return m
}

function prUnitKey(pr: PrRef | null | undefined) {
  if (!pr || typeof pr !== 'object' || !posInt(pr.number)) return null
  return `pr:${low(barrierStr(pr.repo) || '')}#${pr.number}`
}

type CardsById = Map<string, Card> | Readonly<Record<string, unknown>> | null | undefined

const isUnitCard = (card: LooseCard): card is Card => !!card && typeof card === 'object' && UNIT_PHASES.has(phaseOf(card))

// `pr:<repo_lower>#<n>`, else `local:<branch>`, else null.
function targetUnitKey(card: Card) {
  const pr = prUnitKey(card.pr)
  if (pr) return pr
  const lt = card.local_target
  const branch = lt && typeof lt === 'object' ? barrierStr(lt.branch) : null
  return branch ? `local:${branch}` : null
}

const asCardIndex = (cardsById: CardsById) => (cardsById instanceof Map ? cardsById : cardIndex(Object.values(cardsById || {})))

// Barrier-safe, trimmed, lower-cased `unit` slug (blank / non-string / withheld → null).
function unitSlug(card: Card) {
  const s = barrierStr(card.unit)
  return s ? low(s) : null
}

// May targetless `node` inherit `parent`'s unit? `active` is the first unit slug on the walk.
// Distinct slugs never fold; Build → Build needs equal slugs, or (both unstamped)
// a parent that owns no PR / local branch yet.
function canInheritParent(node: Card, parent: Card, active: string | null) {
  const parentUnit = unitSlug(parent)
  if (active && parentUnit && active !== parentUnit) return false
  if (phaseOf(node) !== 'build' || phaseOf(parent) !== 'build') return true
  if (active || parentUnit) return active === parentUnit
  return targetUnitKey(parent) === null
}

/** The workstream's merge evidence (GET /cards meta, /trail rows) a delivery unit key is judged against. */
export interface DeliveryUnitMergeContext {
  wsMeta?: unknown
  wsTrail?: WsTrail
}

const isMergedPrKey = (key: string, merge?: DeliveryUnitMergeContext) => !!merge && isUnitMerged(prRefFromUnitKey(key), merge.wsMeta, merge.wsTrail)

// A targetless Build card never folds into an already-merged PR unit (a new Build after the
// merge is its own pre-PR unit); verify cards still settle with the merged PR they check.
const canUseInheritedKey = (card: Card, key: string, merge?: DeliveryUnitMergeContext) =>
  key !== 'unlinked' && !(phaseOf(card) === 'build' && isMergedPrKey(key, merge))

// The first linked parent's usable unit key (a parent already on the path is skipped).
function parentUnitKey(card: Card, byId: Map<string, Card>, seen: Set<string>, active: string | null, merge?: DeliveryUnitMergeContext) {
  for (const p of Array.isArray(card.parents) ? card.parents : []) {
    const parent = byId.get(String(p))
    if (!isUnitCard(parent) || seen.has(String(parent.id)) || !canInheritParent(card, parent, active)) continue
    const k = resolveUnitKey(parent, byId, seen, active ?? unitSlug(parent), merge)
    if (canUseInheritedKey(card, k, merge)) return k
  }
  return null
}

function resolveUnitKey(card: Card, byId: Map<string, Card>, seen: Set<string>, active: string | null, merge?: DeliveryUnitMergeContext): string {
  const target = targetUnitKey(card)
  if (target) return target
  seen.add(String(card.id))
  const inherited = parentUnitKey(card, byId, seen, active, merge)
  if (inherited) return inherited
  return phaseOf(card) === 'build' ? `card:${card.id}` : 'unlinked'
}

// `pr:<repo_lower>#<n>` → `local:<branch>` → (a targetless card inherits a parent unit card's
// key across the `unit` boundary of canInheritParent, never a merged PR's key for a Build
// card when `merge` is given) → `card:<id>` for a pre-PR Build card → `unlinked`. Non-unit
// phases return null.
export function deliveryUnitKey(card: LooseCard, cardsById: CardsById, seen = new Set<string>(), merge?: DeliveryUnitMergeContext): string | null {
  if (!isUnitCard(card)) return null
  return resolveUnitKey(card, asCardIndex(cardsById), seen, unitSlug(card), merge)
}

type UnitKeys = Map<LooseCard, string | null>

// Per-render caches: wsCards arrays are rebuilt from every poll, so identity keys are safe.
// Merge-unaware keys live in UNIT_KEYS; merge-aware keys live apart, reused only for the very same
// (wsMeta, wsTrail) objects, so callers with different or absent merge context never share keys.
const UNIT_KEYS = new WeakMap<LooseCard[], UnitKeys>()
const MERGE_UNIT_KEYS = new WeakMap<LooseCard[], { merge: DeliveryUnitMergeContext; keys: UnitKeys }>()

function computeUnitKeys(wsCards: LooseCard[], merge?: DeliveryUnitMergeContext): UnitKeys {
  const byId = cardIndex(wsCards)
  return new Map(wsCards.filter(isCardObj).map(c => [c, deliveryUnitKey(c, byId, new Set<string>(), merge)]))
}

function mergeUnitKeysOf(wsCards: LooseCard[], wsMeta: unknown, wsTrail: WsTrail): UnitKeys {
  const hit = MERGE_UNIT_KEYS.get(wsCards)
  if (hit && hit.merge.wsMeta === wsMeta && hit.merge.wsTrail === wsTrail) return hit.keys
  const merge = { wsMeta, wsTrail }
  const keys = computeUnitKeys(wsCards, merge)
  MERGE_UNIT_KEYS.set(wsCards, { merge, keys })
  return keys
}

function unitKeysOf(wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail): UnitKeys {
  if (!Array.isArray(wsCards)) return new Map()
  if (wsMeta != null || wsTrail != null) return mergeUnitKeysOf(wsCards, wsMeta, wsTrail)
  let keys = UNIT_KEYS.get(wsCards)
  if (!keys) {
    keys = computeUnitKeys(wsCards)
    UNIT_KEYS.set(wsCards, keys)
  }
  return keys
}

// `c`'s key from `keys`, else resolved against `list` (a card outside the workstream).
function keyIn(keys: UnitKeys, c: LooseCard, list: LooseCard[], wsMeta?: unknown, wsTrail?: WsTrail) {
  return keys.has(c) ? keys.get(c) : deliveryUnitKey(c, cardIndex(list), new Set<string>(), { wsMeta, wsTrail })
}

function unitKeyOf(c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  const list = Array.isArray(wsCards) ? wsCards : []
  return keyIn(unitKeysOf(list, wsMeta, wsTrail), c, list, wsMeta, wsTrail)
}

function unitCardsOf(c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  const list = Array.isArray(wsCards) ? wsCards : []
  const keys = unitKeysOf(list, wsMeta, wsTrail)
  const k = keyIn(keys, c, list, wsMeta, wsTrail)
  return list.filter(o => keys.get(o) === k)
}

// `o` supersedes `card`'s verdict: a strictly newer Build card or same-phase card, never a panel peer.
function supersedes(o: unknown, card: Card) {
  return isCardObj(o) && o !== card && o.id !== card.id &&
    (phaseOf(o) === 'build' || phaseOf(o) === phaseOf(card)) && byChrono(o, card) > 0 &&
    !(card.panel_id && o.panel_id === card.panel_id)
}

// A reject / inconclusive verify card is superseded by a strictly newer Build card (fix
// round) or a newer card of the same phase in the same unit. Panel peers never supersede.
export function isSupersededVerdict(card: LooseCard, unitCards: unknown) {
  if (!card) return false
  const tone = verdictTone(card.verdict)
  if (tone !== 'reject' && tone !== 'warn') return false
  return arrayOr(unitCards).some(o => supersedes(o, card))
}

// Every repository a `land_change` row names (evidence.repo, evidence.url, row.repo_slug), lower-cased.
function mergeRowRepos(d: Readonly<Record<string, unknown>>, ev: Readonly<Record<string, unknown>>) {
  const out = []
  if (typeof ev.repo === 'string' && REPO_PATH.test(ev.repo.trim())) out.push(low(ev.repo))
  const urlRepo = changeUrlRepo(ev.url)
  if (urlRepo) out.push(low(urlRepo))
  if (typeof d.repo_slug === 'string' && d.repo_slug.trim()) out.push(low(d.repo_slug))
  return out
}

// A unit repo is named either by its path (`owner/repo`, `group/sub/repo`) or by its hyphenated slug.
const repoSpellings = (repo: string) => (repo ? [repo, repo.replaceAll('/', '-')] : [])

interface UnitRef {
  number?: unknown
  repo?: unknown
}

// GET /cards `merged_prs` names PR `n` (a bare number, or `{ number, repo }` in the unit's repo).
function metaMergesPr(wsMeta: unknown, n: number, repo: string) {
  const sameRepo = (r: unknown) => !repo || typeof r !== 'string' || !r || low(r) === repo
  return arrayOr(recordOr(wsMeta).merged_prs).some(e => e === n || (!!e && typeof e === 'object' && fieldOf(e, 'number') === n && sameRepo(fieldOf(e, 'repo'))))
}

// The Change a merged row names: `land_change.change_id`, or a historical read-only `merge_pr` row's
// `change_id` / `pr_number` as a positive integer only (never a branch).
function mergedChangeId(decision: unknown, ev: Readonly<Record<string, unknown>>): unknown {
  if (decision === 'land_change') return ev.change_id
  const id = decision === 'merge_pr' ? canonicalField(ev, 'change_id', 'pr_number') : undefined
  return posInt(id) ? id : undefined
}

// An unsuperseded merged `land_change` (or historical `merge_pr`) /trail row merged change `n` and names only the
// unit's repositories.
function trailMergesPr(d: unknown, n: number, mine: readonly string[]) {
  const ev = fieldOf(d, 'evidence')
  if (!isPlainRecord(d) || !isPlainRecord(ev) || d.result !== 'merged' || d.is_superseded) return false
  const id = mergedChangeId(d.decision, ev)
  if (id !== n && id !== String(n)) return false
  return mergeRowRepos(d, ev).every(r => mine.includes(r))
}

// Merged when GET /cards `merged_prs` confirms it, else an unsuperseded merge row in the /trail rows or the
// GET /cards `governing_trail` for the same number whose named repositories all match the unit's (no repo named = any).
export function isUnitMerged(unit: UnitRef | null | undefined, wsMeta: unknown, wsTrail: readonly (TrailDecision | null | undefined)[] | null | undefined) {
  const n = unit?.number
  if (!unit || !posInt(n)) return false
  const repo = low(unit.repo)
  if (metaMergesPr(wsMeta, n, repo)) return true
  const mine = repoSpellings(repo)
  return unsupersededRows([...arrayOr(wsTrail), ...arrayOr(recordOr(wsMeta).governing_trail)]).some(d => trailMergesPr(d, n, mine))
}

// A landed local branch `merged_prs` entry (`number` null) at exactly the target's branch and head; the target's
// repo and destination branch must agree when it names them (`workstream_summary._landed_local_matches`).
function landedLocalMatches(e: unknown, t: Readonly<Record<string, unknown>>) {
  if (!isPlainRecord(e) || e.number != null || e.change_id !== t.branch || low(e.head_sha) !== low(t.head_sha)) return false
  const repo = low(t.repo)
  return (!repo || low(e.repo) === repo) && (!t.base_branch || e.base_branch === t.base_branch)
}

/** The card's local branch target already landed at its exact head (GET /cards `merged_prs`). */
export function localTargetLanded(card: LooseCard, wsMeta: unknown): boolean {
  const t = card?.local_target
  if (!isPlainRecord(t) || !barrierStr(t.branch) || !FULL_SHA_RE.test(low(t.head_sha))) return false
  return arrayOr(recordOr(wsMeta).merged_prs).some(e => landedLocalMatches(e, t))
}

// The Change an unsuperseded `publish_change` row opened: its `change_id`, or a historical `publish_pr` row's
// `change_id` / `pr_number` (a present canonical key wins, even malformed), as a positive integer only.
function publishedChangeIdOf(decision: unknown, ev: Readonly<Record<string, unknown>>): number | null {
  const id = decision === 'publish_change' ? ev.change_id : decision === 'publish_pr' ? canonicalField(ev, 'change_id', 'pr_number') : undefined
  return posInt(id) ? id : null
}

// A raw (never trimmed) plain branch name as `foundation/validators.validate_default_branch` accepts it: no option,
// refspec, range, git ref-format violation, whitespace or control character. Barrier-clean.
const BAD_BRANCH_RE = /^[-+./]|\.\.|[:~^?*[\\\s\p{Cc}]|@\{|\/\/|\/\.|\.lock(?:\/|$)|[./]$|^@$|^HEAD$/u
const isBranchName = (v: unknown): v is string => !!barrierStr(v) && !BAD_BRANCH_RE.test(v as string)
// Destinations agree unless one is absent (null / undefined); a present one must be the identical string.
const sameBase = (a: unknown, b: unknown) => a == null || b == null || (typeof a === 'string' && a === b)

// A published row at exactly the target's repo (case-insensitive), branch and full head, and its destination when
// both name one (`metrics/cards.promote_published_cards`).
interface PublishTarget { repo: string; branch: string; base: unknown; sha: string }

function publishRowMatches(d: unknown, t: PublishTarget) {
  const ev = fieldOf(d, 'evidence')
  if (!isPlainRecord(d) || !isPlainRecord(ev) || d.result !== 'published' || d.is_superseded || publishedChangeIdOf(d.decision, ev) == null) return false
  return isRepoPath(ev.repo) && ev.repo.toLowerCase() === t.repo && ev.branch === t.branch && fullSha(ev.head_sha) === t.sha && sameBase(ev.base_branch, t.base)
}

/** The card's local target was already published as a Change at its exact head (an unsuperseded published
 *  `publish_change` / `publish_pr` row in the /trail rows or GET /cards `governing_trail`), even when an older
 *  backend has not promoted the card to its `pr`. */
export function localTargetPublished(card: LooseCard, wsMeta: unknown, wsTrail: WsTrail): boolean {
  const t = card?.local_target
  const sha = fullSha(fieldOf(t, 'head_sha'))
  if (!isPlainRecord(t) || !isRepoPath(t.repo) || !isBranchName(t.branch) || !sha) return false
  const target: PublishTarget = { repo: t.repo.toLowerCase(), branch: t.branch, base: t.base_branch, sha }
  return unsupersededRows([...arrayOr(wsTrail), ...arrayOr(recordOr(wsMeta).governing_trail)]).some(d => publishRowMatches(d, target))
}

// Already landed or published at its exact head: nothing left to publish.
const targetDelivered = (c: LooseCard, wsMeta: unknown, wsTrail: WsTrail) => localTargetLanded(c, wsMeta) || localTargetPublished(c, wsMeta, wsTrail)

// A local unit's current round (its newest card targeting a not-yet-seen head) landed at exactly its head and no
// newer card is in flight, so an older landing on a reused branch never settles a newer target; a late card for an
// already-seen head belongs to that earlier round (`workstream_summary._local_round_landed`).
function localRoundLanded(cards: readonly LooseCard[], wsMeta: unknown): boolean {
  let current: Card | null = null
  let later: Card[] = []
  const heads = new Set<string>()
  for (const c of cards.filter(isCardObj).sort(byChrono)) {
    const t = c.local_target
    if (!isPlainRecord(t)) later.push(c)
    else if (!heads.has(`${t.branch}\0${t.base_branch}\0${low(t.head_sha)}`)) {
      heads.add(`${t.branch}\0${t.base_branch}\0${low(t.head_sha)}`)
      current = c
      later = []
    }
  }
  return !!current && localTargetLanded(current, wsMeta) && later.every(c => c.status === 'done')
}

// The round a verify card joins: the newest Build card it links to, else the newest
// Build card created at or before it (round 0 when none).
function roundIndexOf(c: Card, roundOf: Map<string, number>, impls: readonly Card[]) {
  const linked = (Array.isArray(c.parents) ? c.parents : []).map(p => roundOf.get(String(p))).filter((i): i is number => i != null)
  let i = linked.length ? Math.max(...linked) : 0
  if (!linked.length) impls.forEach((impl, j) => { if ((impl.created_at || 0) <= (c.created_at || 0)) i = j })
  return i
}

// Rounds in order: `Round 1`, `Retry 1`, `Retry 2`… Each verify card joins the Build card it
// links to via `parents`, else the newest Build card created before it.
export function computeUnitRounds(unitCards: LooseCards): UnitRound[] {
  const cards = (Array.isArray(unitCards) ? unitCards : []).filter(isCardObj).sort(byChrono)
  const impls = cards.filter(c => phaseOf(c) === 'build')
  if (!impls.length) return cards.length ? [{ index: 0, label: 'Round 1', implCard: null, verifyCards: cards, cards }] : []
  const rounds: UnitRound[] = impls.map((implCard, index) => ({ index, label: index === 0 ? 'Round 1' : `Retry ${index}`, implCard, verifyCards: [], cards: [implCard] }))
  const roundOf = new Map(impls.map((c, i) => [String(c.id), i]))
  for (const c of cards) {
    if (phaseOf(c) === 'build') continue
    const i = roundIndexOf(c, roundOf, impls)
    rounds[i]!.verifyCards.push(c)
    rounds[i]!.cards.push(c)
  }
  return rounds
}

// The lanes governing one phase: its newest card plus that card's panel peers. Older cards
// and panels of the same phase are superseded and never govern it (panel or not).
function phaseLanes(cs: Card[]): Card[] {
  const last = latestCard(cs)
  if (!last) return []
  return last.panel_id ? cs.filter(c => c.panel_id === last.panel_id) : [last]
}

// { 'verify-code': lanes, 'verify-behavior': lanes } for one round: the single selection
// shared by the flow chart, the unit's panel hold and its panel strip.
export function activeVerifyLanes(round: unknown): VerifyLanes {
  const vc = arrayOr(fieldOf(round, 'verifyCards')).filter(isCardObj)
  const lanesOf = (ph: VerifyPhase) => phaseLanes(vc.filter(c => phaseOf(c) === ph))
  return { 'verify-code': lanesOf('verify-code'), 'verify-behavior': lanesOf('verify-behavior') }
}

const lanesPanelId = (lanes: readonly Card[]) => (lanes.length && lanes[0]!.panel_id ? String(lanes[0]!.panel_id) : null)

// Panel ids governing the current (newest) round, one per panel-tagged verify phase.
function activePanelIds(rounds: readonly UnitRound[]): string[] {
  const cur = Array.isArray(rounds) && rounds.length ? rounds[rounds.length - 1] : null
  return [...new Set(Object.values(activeVerifyLanes(cur)).map(lanesPanelId).filter((id): id is string => Boolean(id)))]
}

// Own-property lookup with the wire value as the key (a non-key reads as undefined).
const ownValue = <T>(table: Readonly<Record<string, T>>, key: unknown): T | undefined => (Object.hasOwn(table, String(key)) ? table[String(key)] : undefined)

// Live lane activity, worst first; null once every lane is done.
function laneActivity(lanes: readonly Card[], unitCards: unknown) {
  const open = (tone: string) => lanes.some(c => verdictTone(c.verdict) === tone && !isSupersededVerdict(c, unitCards))
  if (lanes.some(needsInput)) return 'needs_input'
  if (lanes.some(c => c.status === 'blocked' || c.status === 'triage') || open('reject')) return 'attention'
  if (open('warn')) return 'needs_input'
  if (lanes.some(c => c.status === 'running')) return 'running'
  if (lanes.some(c => c.status !== 'done')) return 'queued'
  return null
}

// A finished phase: done, or (panel lanes) its panel's consensus; a missing panel fails closed.
function panelNodeState(lanes: readonly Card[], panels: UnitPanels) {
  const id = lanesPanelId(lanes)
  if (!id) return 'done'
  const panel = (Array.isArray(panels) ? panels : []).find(p => p && p.id === id)
  return (panel && ownValue(PANEL_NODE, panel.consensus)) || 'pending'
}

// One flow node from a phase's governing lanes (panel lanes resolve together). A panel
// phase reads done only on its panel's consensus pass; a missing panel fails closed.
function flowNodeState(lanes: readonly Card[], unitCards: unknown, panels: UnitPanels): string {
  if (!lanes.length) return 'pending'
  return laneActivity(lanes, unitCards) ?? panelNodeState(lanes, panels)
}

// A merged unit whose newest round has no `phase` verify cards (e.g. a rebase-only fix round)
// reads that phase from the latest earlier round that ran it: `done` only on a real pass judged
// against that round's own cards (a later Build card never masks its reject), else `pending`.
export function mergedVerifyFallback(rounds: unknown, phase: VerifyPhase, panels: UnitPanels) {
  const rs = arrayOr(rounds)
  for (let i = rs.length - 2; i >= 0; i--) {
    const r = rs[i]
    const lanes = activeVerifyLanes(r)[phase]
    if (!lanes.length) continue
    const state = flowNodeState(lanes, arrayOr(fieldOf(r, 'cards')), panels)
    const passed = !!lanesPanelId(lanes) || lanes.every(c => verdictTone(c.verdict) === 'pass')
    return state === 'done' && passed ? 'done' : 'pending'
  }
  return 'pending'
}

function unitGate(unit: UnitFlowInput | null | undefined, isMerged: unknown, panelHeld: boolean, ck: UnitChecks | null): UnitGate {
  if (unit?.kind === 'local' && !isMerged) return { label: 'Publish', state: unit.publishReady && !panelHeld && !ck?.blocked ? 'ready' : 'pending' }
  return isMerged ? { label: 'Merged', state: 'merged' } : { label: 'Merge Gate', state: 'pending' }
}

function fixLoopOf(count: number, maxFixRounds: unknown, complete: boolean): UnitFixLoop {
  return { count, max: posInt(maxFixRounds) ? maxFixRounds : null, state: count === 0 ? 'hidden' : complete ? 'muted' : 'active' }
}

// A Retry came from Code / Behavior Check when the round before it ran AI checks, else from Mechanical Verification.
function retryOf(loop: UnitFixLoop, rounds: readonly UnitRound[], ck: UnitChecks | null): UnitRetry | null {
  if (!loop.count) return null
  const prev = rounds.length > 1 ? rounds[rounds.length - 2] : null
  const from = (prev?.verifyCards || []).length || !ck ? 'verify' : 'checks'
  return { n: loop.count, max: loop.max, state: loop.state, from }
}

interface VerifyNodeCtx {
  countersign: TrailDecision | null | undefined
  active: VerifyLanes
  cards: readonly LooseCard[]
  rounds: readonly UnitRound[]
  panels: UnitPanels
  isMerged: unknown
  ck: UnitChecks | null
}

// A rejected / inconclusive AI Verification node of a countersigned Unit reads `countersigned`.
const countersignedNode = (state: string, countersign: TrailDecision | null | undefined) =>
  countersign && (state === 'attention' || state === 'needs_input') ? 'countersigned' : state

// A lane-less Code / Behavior Check is `held` while Mechanical Verification fail or wait, and a lane-less
// Behavior Check reads `fast` on an earned Harness fast-path.
function verifyNodeState(ph: VerifyPhase, x: VerifyNodeCtx) {
  if (x.active[ph].length) return countersignedNode(flowNodeState(x.active[ph], x.cards, x.panels), x.countersign)
  if (x.isMerged) return mergedVerifyFallback(x.rounds, ph, x.panels)
  if (x.ck?.blocked) return 'held'
  return x.ck?.fastPath && ph === 'verify-behavior' ? 'fast' : 'pending'
}

// { impl, diff, bb, gate: { label, state }, fixLoop: { count, max, state }, checks, retry }. Code and
// Behavior reflect the current (newest) round only, so a fresh fix round reads `pending`, never stale;
// only a merged unit falls back to the earlier round that verified it (mergedVerifyFallback). The
// optional `checks` (resolveUnitMechanicalVerification) holds lane-less Code / Behavior Checks (`held`) while Automated
// Checks fail or wait, and marks a lane-less Behavior Check `fast` on an earned Harness fast-path.
function flowCards(unit: UnitFlowInput | null | undefined) {
  const cards = Array.isArray(unit?.cards) ? unit.cards : []
  return { cards, rounds: Array.isArray(unit?.rounds) ? unit.rounds : computeUnitRounds(cards) }
}

function buildNodeState(impls: readonly Card[], cards: readonly LooseCard[], panels: UnitPanels) {
  const latestImpl = latestCard(impls)
  return latestImpl ? flowNodeState([latestImpl], cards, panels) : 'pending'
}

export function computeUnitFlow(unit: UnitFlowInput | null | undefined, panels: UnitPanels, isMerged: unknown, maxFixRounds: unknown, checks: UnitChecks | null = null): UnitFlow {
  const { cards, rounds } = flowCards(unit)
  const active = activeVerifyLanes(rounds[rounds.length - 1])
  const impls = cards.filter((c): c is Card => !!c && phaseOf(c) === 'build')
  const ck = checks && typeof checks === 'object' ? checks : null
  const x: VerifyNodeCtx = { countersign: unit?.countersign, active, cards, rounds, panels, isMerged, ck }
  const diff = verifyNodeState('verify-code', x)
  const bb = verifyNodeState('verify-behavior', x)
  const panelHeld = ([['verify-code', diff], ['verify-behavior', bb]] as const).some(([ph, s]) => s !== 'done' && lanesPanelId(active[ph]))
  const fixLoop = fixLoopOf(Math.max(0, impls.length - 1), maxFixRounds, !!isMerged || !!unit?.isComplete)
  return {
    impl: buildNodeState(impls, cards, panels),
    diff,
    bb,
    gate: unitGate(unit, isMerged, panelHeld, ck),
    fixLoop,
    checks: ck ? ck.status : null,
    retry: retryOf(fixLoop, rounds, ck)
  }
}

const PANEL_HOLD_RANK: Readonly<Record<string, number>> = { reject: 3, inconclusive: 2, pending: 1 }

// One governing panel's hold: null on a recorded `pass`, its consensus when ranked, else 'pending'.
function panelHoldOf(panels: UnitPanels, id: string) {
  const panel = (Array.isArray(panels) ? panels : []).find(x => x && x.id === id)
  const consensus = panel?.consensus
  if (consensus === 'pass') return null
  return consensus != null && Object.hasOwn(PANEL_HOLD_RANK, String(consensus)) ? consensus : 'pending'
}

// Worst unresolved consensus among the current round's governing panels ('reject' >
// 'inconclusive' > 'pending'), or null when each recorded `pass` (or none governs). A
// missing panel or an unknown consensus value fails closed to 'pending'.
function unitPanelHold(rounds: readonly UnitRound[], panels: UnitPanels) {
  let hold: string | null = null
  for (const id of activePanelIds(rounds)) {
    const h = panelHoldOf(panels, id)
    if (h && (!hold || PANEL_HOLD_RANK[h]! > PANEL_HOLD_RANK[hold]!)) hold = h
  }
  return hold
}

// --- Owner countersigns (`workstream_summary.countersigned_card_ids`) ---------

// The full head SHAs a card's `pr` / `local_target` name.
export const cardHeads = (c: Card) => [fullSha(fieldOf(c.pr, 'head_sha')), fullSha(fieldOf(c.local_target, 'head_sha'))].filter((h): h is string => !!h)

// The Change a PR unit (its number) or a local unit (its branch; repo from a local target) is pinned to.
function unitChange(key: string, cards: readonly Card[]): Pick<CountersignTarget, 'repo' | 'changeId'> | null {
  const kind = unitKindOf(key)
  if (kind === 'pr') {
    const pr = unitPr(key, cards)
    return pr.number !== null && pr.repo ? { repo: pr.repo, changeId: pr.number } : null
  }
  const repo = cards.map(c => barrierStr(fieldOf(c.local_target, 'repo'))).find(Boolean)
  return kind === 'local' && repo ? { repo, changeId: key.slice('local:'.length) } : null
}

interface FailingSet {
  cardIds: string[]
  panelId: string | null
  /** The failing cards plus the failing panel's lanes. */
  covered: Card[]
}

const isOpenVerdict = (c: Card) => verdictTone(c.verdict) === 'reject' || verdictTone(c.verdict) === 'warn'

// The current round's failing set, only once it settled: every verify card `done`, no pending panel and at most one
// rejecting / inconclusive panel. Failing cards are the unsuperseded reject / inconclusive verdicts outside that panel.
function failingSet(cards: readonly Card[], rounds: readonly UnitRound[], panels: UnitPanels): FailingSet | null {
  if ((rounds[rounds.length - 1]?.verifyCards ?? []).some(c => c.status !== 'done')) return null
  const holds = activePanelIds(rounds).map(id => [id, panelHoldOf(panels, id)] as const)
  const failing = holds.filter(([, h]) => h).map(([id]) => id)
  if (holds.some(([, h]) => h === 'pending') || failing.length > 1) return null
  const panelId = failing[0] ?? null
  const inPanel = (c: Card) => panelId !== null && c.panel_id === panelId
  const open = cards.filter(c => !inPanel(c) && isOpenVerdict(c) && !isSupersededVerdict(c, cards))
  if (!open.length && panelId === null) return null
  return { cardIds: open.map(c => String(c.id)).sort(), panelId, covered: [...open, ...cards.filter(inPanel)] }
}

// The settled current-round failing set of one Unit and the Change it is pinned to, else null.
function failingTarget(key: string, cards: Card[], panels: UnitPanels): { target: CountersignTarget; covered: Card[] } | null {
  const change = unitChange(key, cards)
  const failing = failingSet(cards, computeUnitRounds(cards), panels)
  if (!change || !failing) return null
  return { target: { ...change, cardIds: failing.cardIds, panelId: failing.panelId, heads: [...new Set(failing.covered.flatMap(cardHeads))] }, covered: failing.covered }
}

/** The Unit's settled current-round failing set (the one an owner countersign must name), else null. */
export const unitFailingTarget = (unit: Pick<Unit, 'key' | 'cards'>, panels: UnitPanels): CountersignTarget | null =>
  unitFailingSet(unit, panels)?.target ?? null

/** The Unit's settled current-round failing set and the cards it covers (failing cards plus failing panel lanes), else null. */
export const unitFailingSet = (unit: Pick<Unit, 'key' | 'cards'>, panels: UnitPanels): { target: CountersignTarget; covered: Card[] } | null =>
  failingTarget(unit.key, unit.cards, panels)

function unitCountersign(key: string, cards: Card[], rows: readonly TrailDecision[], panels: UnitPanels) {
  const f = failingTarget(key, cards, panels)
  return f ? { key, covered: f.covered, countersign: countersignForUnit(f.target, rows) } : { key, covered: [], countersign: null }
}

interface Coverage {
  byUnit: ReadonlyMap<string, TrailDecision>
  byCard: ReadonlyMap<string, TrailDecision>
}

const NO_COVERAGE: Coverage = { byUnit: new Map(), byCard: new Map() }
const COVERAGE = new WeakMap<LooseCard[], { wsMeta: unknown; wsTrail: unknown; cov: Coverage }>()

function computeCoverage(wsCards: LooseCard[], wsMeta: unknown, wsTrail: WsTrail): Coverage {
  // A countersign either snapshot marks superseded (or a revoke names) never covers: a stale active copy loses.
  const all = countersignRows(wsMeta, wsTrail)
  const vetoed = supersededIds(all)
  const rows = all.filter(d => !vetoed.has(d.id))
  if (!rows.length) return NO_COVERAGE
  const keys = unitKeysOf(wsCards, wsMeta, wsTrail)
  const panels = computeWorkstreamPanels(wsCards, [...arrayOr(wsTrail), ...arrayOr(recordOr(wsMeta).governing_trail)])
  const groups = groupBy(wsCards.filter(isCardObj).filter(c => keys.get(c) != null).sort(byChrono), c => String(keys.get(c)))
  const units = [...groups].map(([key, cards]) => unitCountersign(key, cards, rows, panels))
  return { byUnit: new Map(units.flatMap(u => (u.countersign ? [[u.key, u.countersign] as const] : []))), byCard: countersignedCardIds(units) }
}

/** Per merge-aware Unit key and per card id, the owner countersign covering its current-round failing set (the
 *  /trail rows plus GET /cards `governing_trail`); cached per (wsCards, wsMeta, wsTrail) identity. */
export function countersignCoverage(wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail): Coverage {
  if (!Array.isArray(wsCards) || (wsMeta == null && wsTrail == null)) return NO_COVERAGE
  const hit = COVERAGE.get(wsCards)
  if (hit && hit.wsMeta === wsMeta && hit.wsTrail === wsTrail) return hit.cov
  const cov = computeCoverage(wsCards, wsMeta, wsTrail)
  COVERAGE.set(wsCards, { wsMeta, wsTrail, cov })
  return cov
}

interface UnitFacts {
  human: boolean
  merged: boolean
  allDone: boolean
  panelHold: string | null
  /** Mechanical Verification status while they hold the Unit (`fail` / `pending`), else null. */
  checks: string | null
  /** The current round has verification cards (Code / Behavior Check): Build alone never passes. */
  verified: boolean
  /** A live Mechanical Verification run is executing on this (unmerged) Unit. */
  checksRunning: boolean
  /** An owner countersign covers the current round's failing set. */
  countersigned: boolean
}

// Worst unresolved attention on an unmerged unit: Rejected > Blocked (both red) > Inconclusive (amber).
function attentionStatus(cards: readonly Card[], wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail): UnitStatusView | null {
  if (cards.some(c => isUnresolvedReject(c, wsCards, wsMeta, wsTrail))) return { state: 'attention', tone: 'bad', badge: 'Rejected', word: 'rejected' }
  if (cards.some(c => isUnresolvedBlock(c, wsCards, wsMeta, wsTrail))) return { state: 'attention', tone: 'bad', badge: 'Blocked', word: 'blocked' }
  if (cards.some(c => isUnresolvedInconclusive(c, wsCards, wsMeta, wsTrail))) return { state: 'attention', tone: 'warn', badge: 'Inconclusive', word: 'inconclusive' }
  return null
}

function runningStatus(running: Card): UnitStatusView {
  const impl = phaseOf(running) === 'build'
  return { state: 'running', tone: 'info', badge: impl ? 'Building' : 'Verifying', word: impl ? 'building' : 'verifying' }
}

function checksHoldStatus(checks: string | null): UnitStatusView | null {
  if (checks === 'fail') return { state: 'attention', tone: 'bad', badge: 'Blocked', word: 'mechanical verification blocked' }
  if (checks === 'pending') return { state: 'gate_wait', tone: 'warn', badge: 'Waiting on CI', word: 'waiting on CI' }
  return null
}

const VERIFYING: UnitStatusView = { state: 'running', tone: 'info', badge: 'Verifying', word: 'running mechanical verification' }

const COUNTERSIGNED: UnitStatusView = { state: 'countersigned', tone: 'muted', badge: 'Countersigned', word: 'countersigned' }

// Status once nothing needs the user: Mechanical Verification / panel holds, running, passed or queued.
// A Unit with only a finished Build reads `Queued` (awaiting verify), never `Passed`.
function settledStatus(cards: readonly Card[], f: UnitFacts): UnitStatusView {
  const held = checksHoldStatus(f.checks)
  if (held) return held
  if (f.panelHold === 'reject') return { state: 'attention', tone: 'bad', badge: 'Rejected', word: 'panel rejected' }
  if (f.panelHold === 'inconclusive') return { state: 'attention', tone: 'warn', badge: 'Inconclusive', word: 'panel inconclusive' }
  const running = latestCard(cards.filter(c => c.status === 'running'))
  return running ? runningStatus(running) : idleStatus(f)
}

// No card runs: live Mechanical Verification, a pending panel, a verified pass, or queued (awaiting verify).
function idleStatus(f: UnitFacts): UnitStatusView {
  if (f.checksRunning) return VERIFYING
  if (f.countersigned) return COUNTERSIGNED
  if (f.panelHold) return { state: 'queued', tone: undefined, badge: 'Pending', word: 'panel consensus pending' }
  if (f.allDone && f.verified) return { state: 'done', tone: 'ok', badge: 'Passed', word: 'passed' }
  return { state: 'queued', tone: undefined, badge: 'Queued', word: f.allDone ? 'awaiting verify' : 'queued' }
}

function unitStatus(cards: readonly Card[], wsCards: LooseCards, f: UnitFacts, wsMeta?: unknown, wsTrail?: WsTrail): UnitStatusView {
  if (f.human) return { state: 'human', tone: 'info', badge: 'Ready', word: 'ready to publish' }
  // A confirmed merge settles the unit: earlier-round blocks, triage and verdicts are history.
  if (f.merged) return f.countersigned ? { state: 'merged', tone: 'muted', badge: 'Countersigned', word: 'merged, countersigned' } : { state: 'merged', tone: 'ok', badge: 'Merged', word: 'merged' }
  if (cards.some(needsInput)) return { state: 'needs_input', tone: 'warn', badge: 'Needs reply', word: 'needs your reply' }
  return attentionStatus(cards, wsCards, wsMeta, wsTrail) ?? settledStatus(cards, f)
}

interface UnitBuildOpts {
  wsMeta: unknown
  trailRows: TrailDecision[] | null
  panels: UnitPanels
  maxFixRounds: number | null
  visibleSet: ReadonlySet<LooseCard>
}

const unitKindOf = (key: string) => (key.includes(':') ? key.slice(0, key.indexOf(':')) : key)

// The PR a `pr:` unit targets: number, repo and first safe URL of its PR-linked cards.
function unitPr(key: string, cards: readonly Card[]) {
  const prCards = cards.filter(c => prUnitKey(c.pr) === key)
  const pr = prCards.length ? prCards[0]!.pr : null
  return {
    number: pr && posInt(pr.number) ? pr.number : null,
    repo: pr ? barrierStr(pr.repo) || '' : '',
    url: prCards.map(cardChangeUrl).find(Boolean) || null
  }
}

// Only local cards are publish-eligible; a landed unit, or a card whose own head landed or was published, never asks to publish.
const unitPublishIds = (merged: boolean, cards: readonly Card[], wsCards: LooseCards, o: UnitBuildOpts) =>
  (merged ? [] : cards.filter(c => publishEligibility(c, wsCards, o.panels).eligible && !targetDelivered(c, o.wsMeta, o.trailRows)).map(c => c.id))

const unitIsComplete = (status: UnitStatusView, f: UnitFacts) =>
  !f.human && status.state !== 'needs_input' && status.state !== 'countersigned' && (f.merged || (f.allDone && f.verified && !f.panelHold && !f.checks && !f.checksRunning))

// The Unit's Mechanical Verification hold, whether its current round has verification cards, and a live run.
function checkFacts(rounds: readonly UnitRound[], merged: boolean, checks: UnitChecks | null) {
  return {
    checks: !merged && checks?.blocked ? checks.status : null,
    verified: (rounds[rounds.length - 1]?.verifyCards.length ?? 0) > 0,
    checksRunning: !merged && checks?.live === true && checks.status === 'running'
  }
}

const CI_CLEAR: ReadonlySet<unknown> = new Set(['pass', 'none'])

// A green Unit never sits above a non-green Merge Gate: failing CI blocks, an unreachable forge reads
// `CI unavailable`, and CI still running, waiting or outdated reads `Waiting on CI` (only once a forge snapshot exists).
function gateStatus(status: UnitStatusView, gate: UnitMergeGate | null): UnitStatusView {
  if (!gate?.snapshot || (status.state !== 'done' && status.state !== 'countersigned')) return status
  if (gate.unreachable) return { state: 'attention', tone: 'warn', badge: 'CI unavailable', word: 'CI unavailable' }
  if (gate.ci.state === 'fail') return { state: 'attention', tone: 'bad', badge: 'Blocked', word: 'CI failed' }
  return CI_CLEAR.has(gate.ci.state) ? status : { state: 'gate_wait', tone: 'warn', badge: 'Waiting on CI', word: 'waiting on CI' }
}

// The Unit's live Merge Gate (open remote Change only) and the badge it may hold back from green.
function withMergeGate(unit: UnitCore, flow: UnitFlow, wsMeta: unknown): Unit {
  const mergeGate = resolveUnitMergeGate({ ...unit, flow }, recordOr(wsMeta).change_gates, isLegacyGateMeta(wsMeta))
  const preGate = { state: unit.state, tone: unit.tone, badge: unit.badge, word: unit.word, isComplete: unit.isComplete }
  return withUnitGate({ ...unit, flow, preGate }, mergeGate)
}

/** The Unit under `gate` (e.g. a manual Refresh): badge, tone, word and completion re-derive from its pre-gate status. */
export function withUnitGate(unit: Unit, gate: UnitMergeGate | null): Unit {
  const core = unit.preGate ?? unit
  const status = gateStatus(core, gate)
  const held = status.state !== core.state
  return { ...unit, state: status.state, tone: status.tone, badge: status.badge, word: status.word, isComplete: core.isComplete && !held, mergeGate: gate }
}

function buildUnit(key: string, cards: Card[], wsCards: LooseCards, o: UnitBuildOpts): Unit {
  const kind = unitKindOf(key)
  const pr = unitPr(key, cards)
  const impls = cards.filter(c => phaseOf(c) === 'build')
  const titleCard = impls[0] || cards[0]
  const rounds = computeUnitRounds(cards)
  // Only a local unit's cards carry local targets, so only it can settle by landing.
  const merged = kind === 'pr' ? isUnitMerged({ number: pr.number, repo: pr.repo }, o.wsMeta, o.trailRows) : localRoundLanded(cards, o.wsMeta)
  const publishIds = unitPublishIds(merged, cards, wsCards, o)
  const human = publishIds.length > 0
  const allDone = cards.every(c => statusBucket(c, wsCards, o.wsMeta, o.trailRows) === 'done')
  const countersign = countersignCoverage(wsCards, o.wsMeta, o.trailRows).byUnit.get(key) ?? null
  const panelHold = merged || countersign ? null : unitPanelHold(rounds, o.panels)
  const branch = kind === 'local' ? key.slice('local:'.length) : null
  const checks = resolveUnitMechanicalVerification({ kind, number: pr.number, repo: pr.repo, branch, cards }, workstreamMechanicalVerifications(o.wsMeta), o.trailRows)
  const facts: UnitFacts = { human, merged, allDone, panelHold, countersigned: !!countersign, ...checkFacts(rounds, merged, checks) }
  const status = unitStatus(cards, wsCards, facts, o.wsMeta, o.trailRows)
  const unit: UnitCore = {
    key,
    kind,
    number: pr.number,
    repo: pr.repo,
    url: pr.url,
    branch,
    title: barrierStr(stripTag(titleCard?.title)) || '',
    cards,
    visible: cards.filter(c => o.visibleSet.has(c)),
    rounds,
    fixRounds: Math.max(0, impls.length - 1),
    maxFixRounds: o.maxFixRounds,
    merged,
    countersigned: !!countersign,
    countersign,
    publishReady: human,
    publishIds,
    panelHold,
    activePanelIds: activePanelIds(rounds),
    checks,
    ...status,
    isComplete: unitIsComplete(status, facts),
    firstAt: cards[0]
  }
  return withMergeGate(unit, computeUnitFlow(unit, o.panels, merged, o.maxFixRounds, checks), o.wsMeta)
}

export const STEP_WORD: Readonly<Record<string, string>> = { done: 'done', running: 'running', queued: 'queued', attention: 'needs action', awaiting: 'awaiting', skipped: 'skipped' }

function sharedStep(cs: readonly Card[], wsCards: LooseCards) {
  const last = latestCard(cs)
  if (!last) return null
  if (isAttention(last, wsCards)) return 'attention'
  if (last.status === 'running') return 'running'
  return last.status === 'done' ? 'done' : 'queued'
}

function framingSteps(shared: readonly Card[], wsCards: LooseCards, trailRows: TrailDecision[] | null, hasUnits: boolean): FramingSteps {
  const designCards = shared.filter(c => c.phase === 'design')
  let design = sharedStep(designCards, wsCards)
  if (trailRows && designCards.some(c => designApprovalState(c, wsCards, trailRows) === 'awaiting')) design = 'awaiting'
  const define = sharedStep(shared.filter(c => c.phase === 'define'), wsCards)
  if (!designCards.length) design = hasUnits && define ? 'skipped' : null
  return { define, design }
}

const defineTone = (define: string) => (define === 'done' ? 'done' : define === 'attention' ? 'attention' : undefined)

// The summary of a workstream that has no delivery units yet: its framing steps.
function framingSummary(framing: FramingSteps): UnitSummaryPart[] {
  if (framing.design === 'awaiting') return [{ text: 'Design awaiting', tone: 'warn' }]
  if (!framing.define) return []
  return [{ text: `Define ${STEP_WORD[framing.define]}`, tone: defineTone(framing.define) }]
}

function unitCounts(units: readonly Unit[]) {
  const count = (pred: (u: Unit) => boolean) => units.filter(pred).length
  return {
    prs: count(u => u.kind === 'pr'),
    merged: count(u => u.merged),
    local: count(u => u.kind === 'local'),
    pre: count(u => u.kind === 'card' || u.kind === 'unlinked'),
    active: count(u => u.state === 'running' || u.state === 'queued' || u.state === 'gate_wait'),
    need: count(u => u.state === 'attention' || u.state === 'needs_input'),
    ready: count(u => u.state === 'human')
  }
}

const localText = (local: number, total: number) => (local === 1 && total === 1 ? '1 local branch' : `${local} local`)

const readyText = (ready: number, total: number) => (ready === total ? 'verified' : `${ready} ready`)

function unitSummary(units: readonly Unit[], framing: FramingSteps): UnitSummaryPart[] {
  if (!units.length) return framingSummary(framing)
  const n = unitCounts(units)
  const out: UnitSummaryPart[] = []
  if (n.prs) out.push({ text: plural(n.prs, 'PR', 'PRs') })
  if (n.merged) out.push({ text: `${n.merged} merged`, tone: 'done' })
  if (n.local) out.push({ text: localText(n.local, units.length) })
  if (n.pre) out.push({ text: `${n.pre} pre-PR` })
  if (n.active) out.push({ text: `${n.active} active` })
  if (n.need) out.push({ text: `${n.need} need action`, tone: 'attention' })
  if (n.ready) out.push({ text: readyText(n.ready, units.length) })
  return out
}

const PR_CHIP_WORDS: Readonly<Record<string, string>> = { merged: 'merged', running: 'running', reject: 'rejected', countersigned: 'countersigned', open: 'open' }

function prChipState(u: Unit) {
  if (u.merged) return 'merged'
  if (u.cards.some(c => c.status === 'running')) return 'running'
  if (u.state === 'countersigned') return 'countersigned'
  return u.state === 'attention' && u.badge === 'Rejected' ? 'reject' : 'open'
}

function prChip(u: Unit): UnitPrChip {
  const state = prChipState(u)
  const fix = u.fixRounds ? ` · Retry ${u.fixRounds}` : ''
  const words = state === 'merged' && u.countersigned ? 'merged · countersigned' : PR_CHIP_WORDS[state]
  return { key: u.key, number: u.number, repo: u.repo, url: u.url, state, fixRounds: u.fixRounds, words: `${words}${fix}` }
}

const metaMaxFixRounds = (wsMeta: unknown) => {
  const meta = recordOr(wsMeta)
  const m = Object.hasOwn(meta, 'max_retries') ? meta.max_retries : meta.max_fix_rounds
  return posInt(m) ? m : null
}

// { sharedCards, sharedVisible, framing, units, prs, summary, summaryText, maxFixRounds } for
// one workstream. Units sort newest first by their earliest card so lanes never jump between polls.
export function partitionWorkstreamUnits(wsCards: LooseCards, visibleCards: LooseCards, wsMeta: unknown, wsTrail: TrailDecision[] | null | undefined, panels: UnitPanels): WorkstreamUnits {
  const all = (Array.isArray(wsCards) ? wsCards : []).filter(isCardObj)
  const trailRows = Array.isArray(wsTrail) ? wsTrail : null
  const keys = unitKeysOf(Array.isArray(wsCards) ? wsCards : all, wsMeta, trailRows)
  const visibleSet = new Set<LooseCard>(Array.isArray(visibleCards) ? visibleCards : all)
  const sharedCards = all.filter(c => keys.get(c) == null)
  const maxFixRounds = metaMaxFixRounds(wsMeta)
  const o: UnitBuildOpts = { wsMeta, trailRows, panels, maxFixRounds, visibleSet }
  const groups = groupBy(all.filter(c => keys.get(c) != null).sort(byChrono), c => String(keys.get(c)))
  const units = [...groups].map(([key, cards]) => buildUnit(key, cards, wsCards, o)).reverse()
  const prs = units.filter(u => u.kind === 'pr').sort((a, b) => (a.number ?? 0) - (b.number ?? 0) || a.repo.localeCompare(b.repo)).map(prChip)
  const framing = framingSteps(sharedCards, wsCards, trailRows, units.length > 0)
  const summary = unitSummary(units, framing)
  return {
    sharedCards,
    sharedVisible: sharedCards.filter(c => visibleSet.has(c)),
    framing,
    units,
    prs,
    summary,
    summaryText: summary.map(s => s.text).join(' · '),
    maxFixRounds
  }
}

type WsTrail = readonly (TrailDecision | null | undefined)[] | null | undefined

// `{ number, repo }` of a `pr:<repo_lower>#<n>` unit key, else null.
function prRefFromUnitKey(key: string | null | undefined) {
  const m = typeof key === 'string' ? /^pr:(.*)#(\d+)$/.exec(key) : null
  return m ? { number: Number(m[2]), repo: m[1] } : null
}

// The card belongs to a settled unit: a PR unit that GET /cards `merged_prs` or an unsuperseded `land_change` row
// confirms merged, or a local unit whose current round landed.
export function isCardInMergedUnit(c: LooseCard, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  const key = unitKeyOf(c, wsCards, wsMeta, wsTrail)
  if (key?.startsWith('local:')) return localRoundLanded(unitCardsOf(c, wsCards, wsMeta, wsTrail), wsMeta)
  return isUnitMerged(prRefFromUnitKey(key), wsMeta, wsTrail)
}

/** A local card's publish state; null without a local target, once its head landed or was published, or its unit settled. */
export function cardPublishState(c: Card, wsCards: LooseCards, panels: UnitPanels, wsMeta?: unknown, wsTrail?: WsTrail) {
  if (!c.local_target || targetDelivered(c, wsMeta, wsTrail) || isCardInMergedUnit(c, wsCards, wsMeta, wsTrail)) return null
  return publishEligibility(c, wsCards, panels)
}

// Derived from statusBucket so any card the Active tile counts keeps its workstream active
// (and open by default); only an all-`done` workstream is completed.
export function wsState(wsCards: Card[], wsMeta?: unknown, wsTrail?: WsTrail) {
  const buckets = wsCards.map(c => statusBucket(c, wsCards, wsMeta, wsTrail))
  if (buckets.includes('attention')) return 'attention'
  if (buckets.includes('active')) return 'active'
  return 'completed'
}

/** A Unit the sidebar `Active` filter keeps, whatever its siblings do: unfinished (Building,
 *  Verifying, Blocked, Queued, Ready, Needs reply) or, unless merged (settled), with a card that
 *  is not cleanly done. */
export const isActiveUnit = (u: Pick<Unit, 'isComplete' | 'cards'> & { merged?: boolean }, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail): boolean =>
  !u.isComplete || (u.merged !== true && u.cards.some(c => statusBucket(c, wsCards, wsMeta, wsTrail) !== 'done'))

// Strict partition of every card into exactly one status tile: a card of a merged PR unit is
// settled (`done`), then Needs action (`attention`) wins, then a done or superseded hard-block card
// (`done`), and everything else is `active`, so Active + Needs action + Done always equals All.
export function statusBucket(c: Card, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail): StatusBucket {
  if (isCardInMergedUnit(c, wsCards, wsMeta, wsTrail)) return 'done'
  if (isAttention(c, wsCards, wsMeta, wsTrail)) return 'attention'
  // A hard block that needs no action here is one a newer round superseded.
  if (c.status === 'done' || isHardBlock(c)) return 'done'
  return 'active'
}

export function matchStatus(c: Card, f: string, wsCards: LooseCards, wsMeta?: unknown, wsTrail?: WsTrail) {
  return f === 'all' || !STATUS_FILTERS.includes(f) || statusBucket(c, wsCards, wsMeta, wsTrail) === f
}

function matchPhase(c: Card, f: string) {
  if (f === 'all') return true
  const p = phaseOf(c)
  if (f === 'verify') return p === 'verify-code' || p === 'verify-behavior'
  return p === normalizeWirePhase(f)
}

/** Cards keyed by workstream id (`''` for ungrouped cards). */
type CardsByWorkstream = ReadonlyMap<string, LooseCard[]>

/** GET /cards `workstreams` meta and /trail rows by workstream (both optional). */
export type WorkstreamsMeta = Readonly<Record<string, unknown>> | null | undefined
export type TrailByWorkstream = ReadonlyMap<string, readonly TrailDecision[]> | null | undefined

/** `statusBucket` of a scoped card against its own workstream's cards, meta and trail rows. */
export function scopedBucket(c: Card, byWorkstream: CardsByWorkstream, workstreams?: WorkstreamsMeta, trailByWorkstream?: TrailByWorkstream) {
  const t = c.workstream || ''
  return statusBucket(c, byWorkstream.get(t) || [], recordOr(workstreams)[t], trailByWorkstream?.get(t))
}

export function statusCounts(scoped: readonly Card[], byWorkstream: CardsByWorkstream, workstreams?: WorkstreamsMeta, trailByWorkstream?: TrailByWorkstream) {
  const n = { all: scoped.length, active: 0, attention: 0, done: 0 }
  for (const c of scoped) n[scopedBucket(c, byWorkstream, workstreams, trailByWorkstream)]++
  return n
}

export function filterCards(scoped: readonly Card[], byWorkstream: CardsByWorkstream, status: string, phase: string) {
  return scoped.filter(c => matchStatus(c, status, byWorkstream.get(c.workstream || '') || []) && matchPhase(c, phase))
}

// Positive, finite `created_at` of a card, else null.
const createdAt = (c: Card) => (typeof c.created_at === 'number' && Number.isFinite(c.created_at) && c.created_at > 0 ? c.created_at : null)

// A workstream's creation time: its earliest usable card `created_at` (0 when none).
function wsCreatedAt(cards: readonly Card[]) {
  let min = 0
  for (const c of cards) {
    const t = createdAt(c)
    if (t !== null && (min === 0 || t < min)) min = t
  }
  return min
}

const codePoint = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0)

// Visible workstreams (>= 1 card passes the filters), newest first by creation time over every
// scoped card (visible cards only when it has none), so status changes and filters never reorder;
// ties and workstreams without a usable `created_at` (last) by `workstream` code-point order.
// `states` overrides a workstream's card-derived state (e.g. `effectiveWsState`) for its badge only.
export function groupWorkstreams(byWorkstream: ReadonlyMap<string, Card[]>, visible: readonly Card[], repos: Iterable<unknown>, states?: ReadonlyMap<string, string>): WorkstreamGroup[] {
  const vis = groupBy(visible, c => c.workstream || '')
  const born = new Map<string, number>()
  const groups = [...vis].map(([t, cards]): WorkstreamGroup => {
    const wsCards = byWorkstream.get(t) || []
    born.set(t, wsCreatedAt(wsCards.length ? wsCards : cards))
    return { workstream: t, wsCards, visible: cards, state: states?.get(t) ?? wsState(wsCards), name: wsName(t, repos) }
  })
  return groups.sort((a, b) => born.get(b.workstream)! - born.get(a.workstream)! || codePoint(a.workstream, b.workstream))
}

export function sortCards(list: readonly Card[]) {
  return [...list].sort(newestFirst)
}

// Display title: a title the barrier withholds falls back to the phase name.
export const cardTitle = (c: Card) => barrierStr(stripTag(c.title)) || PHASE_LABEL[String(c.phase)] || 'task'

// Spotlight rows drop the phase pill, so a verify card titled only by the unit's own target ref
// (`owner/repo#76`, `#76`, `owner/repo@feat/x`, optionally `[panel:<vendor>]`) reads as its check
// name, and parallel verify cards sharing any other title get a check-name prefix.
const VERIFY_SPOTLIGHT_LABEL: Readonly<Record<string, string>> = { 'verify-code': 'Code Check', 'verify-behavior': 'Behavior Check' }

const PANEL_SUFFIX = /\s*\[panel:[^\]]+\]\s*$/i

const verifySpotLabel = (phase: unknown) => {
  const p = normalizeWirePhase(phase)
  return Object.hasOwn(VERIFY_SPOTLIGHT_LABEL, p) ? VERIFY_SPOTLIGHT_LABEL[p] ?? null : null
}

const phaseSpotLabel = (phase: unknown) => (typeof phase === 'string' && Object.hasOwn(PHASE_LABEL, phase) ? PHASE_LABEL[phase] : null) || 'task'

function addPrRefs(refs: Set<string>, repo: unknown, n: unknown) {
  if (!posInt(n)) return
  const r = low(barrierStr(repo) || '')
  if (r) refs.add(`${r}#${n}`)
  refs.add(`#${n}`).add(`pr #${n}`)
}

function addBranchRefs(refs: Set<string>, repo: unknown, branch: unknown) {
  const b = low(barrierStr(branch) || '')
  if (!b) return
  const r = low(barrierStr(repo) || '')
  if (r) refs.add(`${r}@${b}`)
  refs.add(`@${b}`).add(b)
}

function unitTargetRefs(unit: unknown, card: Partial<Card>) {
  const refs = new Set<string>()
  if (unit && typeof unit === 'object') {
    const kind = fieldOf(unit, 'kind')
    if (kind === 'pr') addPrRefs(refs, fieldOf(unit, 'repo'), fieldOf(unit, 'number'))
    if (kind === 'local') addBranchRefs(refs, fieldOf(unit, 'repo'), fieldOf(unit, 'branch'))
  }
  if (card.pr && typeof card.pr === 'object') addPrRefs(refs, card.pr.repo, card.pr.number)
  if (card.local_target && typeof card.local_target === 'object') addBranchRefs(refs, card.local_target.repo, card.local_target.branch)
  return refs
}

// Another spotlight verify card of a different check phase shares this (lower-cased) title.
function hasVerifyTwin(c: Partial<Card>, cleaned: string, spotCards: unknown) {
  const same = low(cleaned)
  return arrayOr(spotCards).some(o => isCardObj(o) && o !== c &&
    !!verifySpotLabel(o.phase) && phaseOf(o) !== phaseOf(c) && low(barrierStr(stripTag(o.title)) || '') === same)
}

export function spotlightCardTitle(card: LooseCard, unit: unknown, spotCards: unknown) {
  const c: Partial<Card> = card && typeof card === 'object' ? card : {}
  const cleaned = barrierStr(stripTag(c.title))
  if (!cleaned) return phaseSpotLabel(c.phase)
  const label = verifySpotLabel(c.phase)
  if (!label) return cleaned
  if (unitTargetRefs(unit, c).has(low(cleaned.replace(PANEL_SUFFIX, '')))) return label
  return hasVerifyTwin(c, cleaned, spotCards) ? `${label} · ${cleaned}` : cleaned
}

function blockedCallout(c: Card): CardCallout {
  const kind = barrierStr(String(c.block_kind || 'blocked').replace(/_/g, ' ')) || 'blocked'
  return { tone: c.block_kind === 'needs_input' ? 'warn' : 'danger', kind, text: barrierStr(c.block_reason) || 'Blocked' }
}

export function cardCallouts(c: Card, wsCards: LooseCards) {
  const out: CardCallout[] = []
  if (c.status === 'blocked') out.push(blockedCallout(c))
  if (c.status === 'triage') out.push({ tone: 'warn', kind: 'triage', text: barrierStr(c.block_reason) || 'Waiting for triage' })
  if (isUnresolvedReject(c, wsCards)) out.push({ tone: 'danger', kind: 'rejected', text: cardText(c.summary, 'Verification rejected') })
  if (c.last_error) out.push({ tone: 'danger', kind: 'error', text: cardText(c.last_error) })
  return out
}

// `arena:<vendor>` / `arena:judge` tag for arena candidate and judge cards.
export function cardArenaTag(c: Card): CardArenaTagView | null {
  const id = barrierStr(c.arena_id)
  if (!id) return null
  if (c.arena_role === 'judge') return { text: 'arena:judge', title: 'Arena judge' }
  if (c.arena_role !== 'candidate') return null
  const slot = barrierStr(c.arena_slot)
  return { text: `arena:${barrierStr(c.arena_vendor) || 'unknown'}`, title: `Arena candidate${slot ? ` ${slot}` : ''}` }
}

// Amber (`warn`) marks cards a human must answer or look at (needs_input, triage,
// inconclusive); red (`bad`) is reserved for rejects and hard blocks.
export function cardAttn(c: Card, attn: boolean, rej: boolean) {
  if (!attn) return 'false'
  if (rej || (c.status === 'blocked' && !needsInput(c))) return 'bad'
  return 'warn'
}

const FLOW_NODE_KEYS = ['impl', 'diff', 'bb'] as const

export const flowHasRunningNode = (flow: UnitFlow | null | undefined) => !!flow && FLOW_NODE_KEYS.some(k => flow[k] === 'running')

export function unitAria(unit: Unit) {
  const change = unitChangeRef(unit)
  const ref = unit.kind === 'pr' ? `${change.startsWith('!') ? 'MR' : 'PR'} ${change}` : unit.kind === 'local' ? `Local branch ${unit.branch}` : unit.kind === 'card' ? 'Pre-PR unit' : 'Unlinked verification'
  const loop = unit.fixRounds ? `, Retry ${unit.fixRounds}${unit.maxFixRounds ? ` of ${unit.maxFixRounds}` : ''}` : ''
  return `${ref}, ${unit.title || 'untitled'}, ${unit.word}${loop}`
}

export function wsBadge(ws: { wsCards: Card[] }, canPublish: (c: Card) => boolean, awaitsDesign: (c: Card) => boolean, wsMeta?: unknown, wsTrail?: WsTrail) {
  if (ws.wsCards.some(c => needsInput(c) && !isCardInMergedUnit(c, ws.wsCards, wsMeta, wsTrail))) return { tone: 'warn', text: 'needs reply' }
  if (ws.wsCards.some(canPublish)) return { tone: 'info', text: 'ready to publish' }
  if (ws.wsCards.some(awaitsDesign)) return { tone: 'info', text: 'approve design' }
  return null
}

// A non-empty card list with nothing running (a missing card counts as running).
function idleCards(cards: unknown) {
  return Array.isArray(cards) && cards.length > 0 && !cards.some((c: unknown) => !c || fieldOf(c, 'status') === 'running')
}

// Archive is offered only for a real named workstream with cards and nothing running; the
// server re-checks under its write lock and answers 409 when a card started running meanwhile.
export function canArchiveWorkstream(ws: unknown): boolean {
  if (!ws || typeof ws !== 'object') return false
  const workstream = fieldOf(ws, 'workstream')
  if (typeof workstream !== 'string' || !WORKSTREAM_SLUG_RE.test(workstream)) return false
  if (Number(fieldOf(ws, 'running')) > 0) return false
  return idleCards(fieldOf(ws, 'wsCards'))
}

export const archiveWorkstreamPath = (workstream: string) => `/workstreams/${encodeURIComponent(workstream)}/archive`

/** An archive failure as surfaced by `useAction` (`status: null` for network errors). */
interface ArchiveError {
  status?: unknown
  detail?: unknown
}

export function archiveErrorText(err: ArchiveError | null | undefined): string {
  if (!err?.status) return 'Network error. Try again.'
  if (err.status === 409) return 'A card in this workstream started running. Try again once it finishes.'
  if (err.status === 404) return 'No Factonio cards were found for this workstream.'
  const detail = barrierStr(String(err.detail ?? '').replace(ANSI_RE, '').trim())
  return `${err.status}: ${detail ? detail.slice(0, ARCHIVE_DETAIL_MAX) : 'Request failed.'}`
}

// An unmerged unit's hold: its panel consensus, else Mechanical Verification that still block it.
function unitHold(u: unknown): unknown {
  if (fieldOf(u, 'merged') === true) return null
  const checks = fieldOf(u, 'checks')
  return fieldOf(u, 'panelHold') || (fieldOf(checks, 'blocked') === true ? fieldOf(checks, 'status') : null)
}

// A stale live gate on a merged (settled) Unit never reopens its workstream.
const hasLiveRun = (u: unknown) => fieldOf(u, 'merged') !== true && fieldOf(fieldOf(u, 'checks'), 'live') === true

// A Unit that needs the user (Mechanical Verification `Blocked`, a rejected / inconclusive panel).
const isAttentionUnit = (u: unknown) => fieldOf(u, 'state') === 'attention' || fieldOf(u, 'state') === 'needs_input'

// An unfinished Unit (pre-verify `Queued`, live `Verifying`, `Waiting on CI`); a human's turn reads `Ready`.
const isOpenUnit = (u: unknown) => fieldOf(u, 'isComplete') === false && fieldOf(u, 'state') !== 'human'

// A workstream whose cards are all done is still not completed while a unit needs action (a
// reject / inconclusive panel or failing / blocked Mechanical Verification) or is unfinished (a pending
// hold, pre-verify Queued, live Verifying or Waiting on CI: active).
export function initiativeState(state: string, units: unknown) {
  if (state !== 'completed') return state
  const all = arrayOr(units)
  const holds = all.map(unitHold).filter(Boolean)
  if (holds.some(h => h !== 'pending') || all.some(isAttentionUnit)) return 'attention'
  return holds.length || all.some(hasLiveRun) || all.some(isOpenUnit) ? 'active' : state
}

/** The workstream state the sidebar shows, counts and filters by: `wsState` lifted by unit holds. */
export function effectiveWsState(wsCards: Card[], wsMeta: unknown, wsTrail: TrailDecision[]): string {
  const units = partitionWorkstreamUnits(wsCards, wsCards, wsMeta, wsTrail, computeWorkstreamPanels(wsCards, wsTrail)).units
  return initiativeState(wsState(wsCards, wsMeta, wsTrail), units)
}
