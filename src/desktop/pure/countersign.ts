// Owner `countersign_rejection` coverage (pure leaf): the Desktop twin of `trail/countersign.countersign_covers`
// and `metrics/workstream_summary._unit_countersign`. A countersign settles one Unit's current-round failing set
// (rejected / inconclusive Code / Behavior Check cards and / or one Verification Panel) pinned to an exact repo,
// Change and head SHA; `workstreams.ts` derives the failing set and the Countersigned state from it.
import type { CardCallout, LooseCard, TrailDecision } from '../types/domain'
import { FULL_SHA_RE, REPO_PATH, arrayOr, barrierStr, cardText, isPlainRecord, recordOr } from './barrier'
import { low, trailMs, verdictTone } from './formatters'

export const COUNTERSIGN_DECISION = 'countersign_rejection'

const COUNTERSIGN_ACTORS: ReadonlySet<unknown> = new Set(['cli', 'human'])

// Raw (never trimmed) values as `foundation/validators.validate_repo_path` accepts them: a repo path of 2+ segments,
// none `.`, `..` or `-`-leading, barrier-clean.
export const isRepoPath = (v: unknown): v is string =>
  typeof v === 'string' && REPO_PATH.test(v) && !v.split('/').some(s => s === '.' || s === '..' || s.startsWith('-')) && !!barrierStr(v)

/** A raw full SHA string (either case), lowercased; never trimmed or coerced from another type. */
export const fullSha = (v: unknown): string | null => (typeof v === 'string' && FULL_SHA_RE.test(v.toLowerCase()) ? v.toLowerCase() : null)

/** One Unit's current-round failing set and the Change it is pinned to. */
export interface CountersignTarget {
  repo: string
  /** A PR / MR number, or a local branch name. */
  changeId: number | string
  /** Failing standard Code / Behavior Check card ids (the countersign must name each). */
  cardIds: readonly string[]
  /** The rejecting / inconclusive Verification Panel, else null. */
  panelId: string | null
  /** Every full head SHA the covered cards name (`pr` / `local_target`); an empty list never blocks. */
  heads: readonly string[]
}

// Same Change id and type: a non-zero integer or a non-empty branch name (`_same_change`).
const sameChange = (a: unknown, b: unknown) =>
  typeof a === typeof b && a === b && (typeof a === 'string' ? a !== '' : Number.isInteger(a) && a !== 0)

const sameRepo = (a: unknown, b: unknown) => isRepoPath(a) && isRepoPath(b) && low(a) === low(b)

// The public projection drops `schema_version`: absent is accepted, any explicit value other than 1 is not.
const supportedSchema = (ev: Readonly<Record<string, unknown>>) => !Object.hasOwn(ev, 'schema_version') || ev.schema_version === 1

const isActive = (d: Readonly<Record<string, unknown>>) =>
  d.decision === COUNTERSIGN_DECISION && d.result === 'countersigned' && d.is_superseded === false && COUNTERSIGN_ACTORS.has(d.actor)

// A non-empty failing set whose cards name no head other than `head` (two distinct card heads never match).
const pinnedTo = (t: CountersignTarget, head: string) => (t.cardIds.length > 0 || t.panelId !== null) && t.heads.every(h => h === head)

// The evidence of an active countersign with a supported schema and a card id list, else null.
function activeEvidence(row: unknown): Readonly<Record<string, unknown>> | null {
  if (!isPlainRecord(row) || !isActive(row)) return null
  const ev = row.evidence
  return isPlainRecord(ev) && supportedSchema(ev) && Array.isArray(ev.verify_card_ids) ? ev : null
}

/** Whether one `countersign_rejection` row (a `/trail` row or its `governing_trail` projection) covers `t`. */
export function countersignCovers(row: unknown, t: CountersignTarget): boolean {
  const ev = activeEvidence(row)
  const head = fullSha(ev?.head_sha)
  if (!ev || !head || !pinnedTo(t, head)) return false
  const named = new Set(arrayOr(ev.verify_card_ids).filter(x => typeof x === 'string'))
  return sameRepo(ev.repo, t.repo) && sameChange(ev.change_id, t.changeId) && t.cardIds.every(id => named.has(id)) && (t.panelId === null || ev.panel_id === t.panelId)
}

/** Every `countersign_rejection` row of the workstream: the /trail rows plus GET /cards `governing_trail`. */
export function countersignRows(wsMeta: unknown, wsTrail: unknown): TrailDecision[] {
  return [...arrayOr(wsTrail), ...arrayOr(recordOr(wsMeta).governing_trail)].filter((d): d is TrailDecision => isPlainRecord(d) && d.decision === COUNTERSIGN_DECISION)
}

/** The newest countersign covering `target` (the first on a timestamp tie), else null. */
export function countersignForUnit(target: CountersignTarget | null, rows: readonly TrailDecision[]): TrailDecision | null {
  if (!target) return null
  let best: TrailDecision | null = null
  for (const d of rows) {
    if (countersignCovers(d, target) && (!best || (trailMs(d.ts) ?? 0) > (trailMs(best.ts) ?? 0))) best = d
  }
  return best
}

/** The countersign names `card`: by id, or as a lane of its panel. */
export function countersignNamesCard(row: TrailDecision | null | undefined, card: LooseCard): boolean {
  const ev = recordOr(row?.evidence)
  if (!row || !card) return false
  return arrayOr(ev.verify_card_ids).includes(String(card.id)) || (!!card.panel_id && card.panel_id === ev.panel_id)
}

/** The Verification Panel an owner countersign covers, else null. */
export const countersignPanelId = (row: TrailDecision | null | undefined): string | null => {
  const id = recordOr(row?.evidence).panel_id
  return typeof id === 'string' && id ? id : null
}

/** `{card id: countersign}` of the cards each Unit's countersign covers. */
export function countersignedCardIds(units: readonly { covered: readonly LooseCard[]; countersign: TrailDecision | null }[]): Map<string, TrailDecision> {
  const out = new Map<string, TrailDecision>()
  for (const u of units) {
    if (!u.countersign) continue
    for (const c of u.covered) if (c) out.set(String(c.id), u.countersign)
  }
  return out
}

/** A countersigned card's callouts: its red `Rejected` one becomes the calm `muted` preserved finding (an inconclusive
 *  card's summary too), so the owner still reads what the check found. */
export function settledCallouts(card: LooseCard, callouts: readonly CardCallout[]): CardCallout[] {
  const tone = verdictTone(card?.verdict)
  const rest = callouts.filter(co => co.kind !== 'rejected')
  if (tone !== 'reject' && tone !== 'warn') return rest
  return [{ tone: 'muted', kind: 'finding', text: cardText(card?.summary, tone === 'reject' ? 'Verification rejected' : 'Verification inconclusive') }, ...rest]
}
