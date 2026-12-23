// The harmless Desktop test (Settings, `hermes factonio decision-host open --desktop`): one read by exact ID, one
// submission per test, then readback only. The server decides eligibility; this module checks that each answer is about
// the reviewed test and keeps an unresolved submission locked across refreshes, remounts, restarts and profiles.
import type { PluginContext } from '@hermes/plugin-sdk'
import { newIdempotencyKey } from './actions'
import { parseV2Error } from './v2'

type Ctx = Pick<PluginContext, 'rest' | 'storage'>
type Rec = Record<string, unknown>

export const CHOICES = ['confirm', 'decline'] as const
export type Choice = (typeof CHOICES)[number]

interface Receipt { readonly id: string; readonly choice: Choice; readonly surface: string; readonly recorded_at: string }

/** The displayed terms, in the order a difference is named. */
const TERMS = [['version', 'version'], ['question', 'question'], ['effect', 'effect'], ['expires_at', 'expiry'], ['terms_digest', 'terms digest']] as const
type Terms = { readonly [K in (typeof TERMS)[number][0]]: string }

/** One served Desktop test. `intents` is null unless the server offers both choices to this request. */
export interface Review extends Terms {
  readonly id: string
  readonly state: 'open' | 'decided' | 'expired'
  readonly intents: Readonly<Record<Choice, string>> | null
  readonly receipt: Receipt | null
}

/** The one submission this Desktop made of a test, kept even once its receipt is seen: an open read may be older. */
interface Attempt { readonly scope: string; readonly id: string; readonly choice: Choice; readonly terms: Terms; readonly refused: boolean }

export type Phase = 'ready' | 'closed' | 'expired' | 'recorded' | 'uncertain' | 'refused' | 'changed' | 'mismatch' | 'stale' | 'unavailable' | 'unlockable'
export interface Outcome { readonly phase: Phase; readonly review: Review | null; readonly choice: Choice | null; readonly reason: string }

// --- served shapes -------------------------------------------------------------------------------

const TEST_ID = /^d_[0-9a-f]{12}$/
const DIGEST = /^[0-9a-f]{64}$/
export const isTestId = (id: string): boolean => TEST_ID.test(id)

const isRecord = (v: unknown): v is Rec => typeof v === 'object' && v !== null && !Array.isArray(v)
const isText = (v: unknown): v is string => typeof v === 'string' && v.trim() !== ''
const isTime = (v: unknown): v is string => isText(v) && Number.isFinite(Date.parse(v))
const isDigest = (v: unknown): v is string => typeof v === 'string' && DIGEST.test(v)
const isChoice = (v: unknown): v is Choice => (CHOICES as readonly unknown[]).includes(v)

function parseReceipt(v: unknown): Receipt | null {
  if (!isRecord(v)) return null
  const { id, choice, surface, recorded_at } = v
  return typeof id === 'string' && isTestId(id) && isChoice(choice) && isText(surface) && isTime(recorded_at) ? { id, choice, surface, recorded_at } : null
}

function parseTerms(v: Rec): Terms | null {
  const { version, question, effect, expires_at, terms_digest } = v
  return isText(version) && isText(question) && isText(effect) && isTime(expires_at) && isDigest(terms_digest)
    ? { version, question, effect, expires_at, terms_digest } : null
}

/** Both intents when exactly Confirm and Decline are served; null for anything else. */
function parseIntents(v: unknown): Record<Choice, string> | null {
  if (!Array.isArray(v) || v.length !== CHOICES.length) return null
  const intentOf = (id: Choice): unknown => {
    const entry: unknown = v.find((c: unknown) => isRecord(c) && c['id'] === id && isText(c['label']))
    return isRecord(entry) ? entry['intent'] : null
  }
  const confirm = intentOf('confirm')
  const decline = intentOf('decline')
  return isDigest(confirm) && isDigest(decline) && confirm !== decline ? { confirm, decline } : null
}

/** A Desktop test that notifies nothing; any other kind of probe is not one. */
const isDesktopTest = (v: Rec): boolean =>
  v['kind'] === 'decision_host_probe' && v['desktop_test'] === true && v['driver'] === false && v['continuation'] === 'not_requested'

const isEmpty = (v: unknown): boolean => Array.isArray(v) && v.length === 0

const isUndecided = (v: unknown): v is 'open' | 'expired' => v === 'open' || v === 'expired'

function parseOpen(v: Rec): Pick<Review, 'state' | 'intents' | 'receipt'> | null {
  const intents = v['state'] === 'open' && v['receipt'] === null ? parseIntents(v['choices']) : null
  return intents && { state: 'open', intents, receipt: null }
}

/** The state with the receipt and choices it must carry; null when they disagree. */
function parseState(v: Rec): Pick<Review, 'state' | 'intents' | 'receipt'> | null {
  const { state, can_submit, choices } = v
  if (can_submit === true) return parseOpen(v)
  if (can_submit !== false || !isEmpty(choices)) return null
  if (state === 'decided') {
    const receipt = parseReceipt(v['receipt'])
    return receipt && { state, intents: null, receipt }
  }
  return isUndecided(state) && v['receipt'] === null ? { state, intents: null, receipt: null } : null
}

/** The served Desktop test; null for an ordinary probe, an older backend or a malformed answer. */
function parseReview(body: unknown): Review | null {
  const v = isRecord(body) ? body['request'] : null
  if (!isRecord(v) || !isDesktopTest(v) || typeof v['id'] !== 'string') return null
  const terms = parseTerms(v)
  const state = parseState(v)
  return terms && state && { id: v['id'], ...terms, ...state }
}

// --- submissions ----------------------------------------------------------------------

/** Two copies per test under its own keys: the host reads a damaged value as an absent one, so a single copy could vanish
 * unnoticed, and saving one test never rewrites another's.
 * shortcut: losing both copies of one test looks like a fresh test; detecting that needs a host read that reports damage.
 * shortcut: attempts are never pruned (about 1 KB each); prune by age if owners ever run thousands of tests. */
const attemptKeys = (id: string): readonly string[] => [`desktop-test.attempt.${id}`, `desktop-test.attempt-copy.${id}`]
const CHECK_KEY = 'desktop-test.storage-check'
/** This window's own attempts by test ID, which outlive a storage failure after they were saved. */
const held = new WeakMap<object, Map<string, Attempt>>()

function isAttempt(v: unknown): v is Attempt {
  return isRecord(v) && typeof v['scope'] === 'string' && typeof v['id'] === 'string' && isChoice(v['choice'])
    && typeof v['refused'] === 'boolean' && isRecord(v['terms']) && parseTerms(v['terms']) !== null
}

/** The value under `key`: undefined when the host reports none, null (never a stored attempt) when the read fails. */
function stored(ctx: Ctx, key: string): unknown {
  try { return ctx.storage.get<unknown>(key, undefined) } catch { return null }
}

/** The attempt on test `id` by any window, run or profile, from either copy; null when neither copy is stored,
 * 'unreadable' when that is unknown. */
function lockOf(ctx: Ctx, id: string): Attempt | 'unreadable' | null {
  const mine = held.get(ctx)?.get(id)
  if (mine !== undefined) return mine
  const copies = attemptKeys(id).map(key => stored(ctx, key))
  const intact = copies.find((v): v is Attempt => isAttempt(v) && v.id === id)
  return intact ?? (copies.every(v => v === undefined) ? null : 'unreadable')
}

function attemptOn(ctx: Ctx, id: string): Attempt | undefined {
  const lock = lockOf(ctx, id)
  return lock === null || lock === 'unreadable' ? undefined : lock
}

/** The attempt on test `id` made in `scope`; one made elsewhere stays locked but says nothing about these terms. */
function ownAttempt(ctx: Ctx, scope: string, id: string): Attempt | undefined {
  const attempt = attemptOn(ctx, id)
  return attempt?.scope === scope ? attempt : undefined
}

/** Write `value` and read it back: the host reports neither a failed write nor a failed read. */
function saved(ctx: Ctx, key: string, value: unknown): boolean {
  try {
    ctx.storage.set(key, value)
    return JSON.stringify(ctx.storage.get<unknown>(key, null)) === JSON.stringify(value)
  } catch { return false }
}

/** Save both copies of `attempt`; false as soon as one is not kept. */
const savedAttempt = (ctx: Ctx, attempt: Attempt): boolean => attemptKeys(attempt.id).every(key => saved(ctx, key, attempt))

/** Whether test `id` is known to have no attempt. A failed read looks like an absent key, so storage first has to return
 * a value it was just given. */
const isUnclaimed = (ctx: Ctx, id: string): boolean => saved(ctx, CHECK_KEY, newIdempotencyKey()) && lockOf(ctx, id) === null

function hold(ctx: Ctx, attempt: Attempt): void {
  held.set(ctx, new Map(held.get(ctx)).set(attempt.id, attempt))
}

// --- judging one answer --------------------------------------------------------------------------

interface Expected { readonly id: string; readonly terms: Terms | null; readonly choice: Choice | null; readonly receipt: Receipt | null }

const expectedOf = (id: string, shown: Review | null, attempt: Attempt | undefined): Expected =>
  ({ id, terms: shown ?? attempt?.terms ?? null, choice: attempt?.choice ?? null, receipt: shown?.receipt ?? null })

const RECEIPT = [['id', 'receipt ID'], ['choice', 'choice'], ['surface', 'audience'], ['recorded_at', 'recorded time']] as const

function receiptDifference(expected: Expected, got: Receipt | null): string | null {
  const known = expected.receipt
  if (got === null) return known === null ? null : 'receipt'
  if (got.surface !== 'desktop') return 'audience'
  if (expected.choice !== null && got.choice !== expected.choice) return 'choice'
  return known === null ? null : RECEIPT.find(([key]) => known[key] !== got[key])?.[1] ?? null
}

/** The first term in which `got` is not the expected test, or null. */
function termDifference({ id, terms }: Expected, got: Review): string | null {
  if (got.id !== id) return 'test ID'
  return terms === null ? null : TERMS.find(([key]) => terms[key] !== got[key])?.[1] ?? null
}

export const expiresInMs = (review: Terms): number => Date.parse(review.expires_at) - Date.now()

const UNRESOLVED = 'A previous attempt is unresolved.'
const ELSEWHERE = 'A previous attempt on this test, from another profile or connection, is unresolved.'

function openPhase(ctx: Ctx, review: Review): Phase {
  if (review.state === 'expired' || expiresInMs(review) <= 0) return 'expired'
  if (review.intents === null) return 'closed'
  return isUnclaimed(ctx, review.id) ? 'ready' : 'unlockable'
}

/** What an answer that matches the expected test means, given any submission of it. */
function settled(ctx: Ctx, scope: string, got: Review): Outcome {
  const attempt = attemptOn(ctx, got.id)
  if (got.receipt !== null) return { phase: 'recorded', review: got, choice: null, reason: '' }
  if (attempt === undefined) return { phase: openPhase(ctx, got), review: got, choice: null, reason: '' }
  if (attempt.scope !== scope) return { phase: 'uncertain', review: got, choice: null, reason: ELSEWHERE }
  return unresolved(attempt, got, `The test still reads ${got.state}. Your choice may still be recorded.`)
}

const unresolved = (attempt: Attempt, review: Review | null, reason: string): Outcome =>
  ({ phase: attempt.refused ? 'refused' : 'uncertain', review, choice: attempt.choice, reason })

function judge(ctx: Ctx, scope: string, shown: Review | null, expected: Expected, got: Review): Outcome {
  const term = termDifference(expected, got)
  const field = term ?? receiptDifference(expected, got.receipt)
  if (field === null) return settled(ctx, scope, got)
  const reason = field === 'choice' && expected.choice !== null ? `The returned choice differs from ${expected.choice}.` : `The returned ${field} differs.`
  return { phase: term === null ? 'mismatch' : 'changed', review: shown, choice: expected.choice, reason }
}

// --- requests ------------------------------------------------------------------------------------

/** The served test, or null when it cannot be read as one (refused, missing, unreachable, ordinary or malformed). */
async function fetchReview(ctx: Ctx, id: string): Promise<Review | null> {
  try { return parseReview(await ctx.rest<unknown>(`/v2/decision-host/probes/${id}?surface=desktop`)) } catch { return null }
}

/** Read test `id` once and judge it against the terms (and any receipt) already `shown`. Never submits. */
export async function readTest(ctx: Ctx, scope: string, id: string, shown: Review | null): Promise<Outcome> {
  const attempt = ownAttempt(ctx, scope, id)
  const got = await fetchReview(ctx, id)
  if (got !== null) return judge(ctx, scope, shown, expectedOf(id, shown, attempt), got)
  if (attempt !== undefined && !shown?.receipt) return unresolved(attempt, shown, 'The test could not be read.')
  return { phase: shown === null ? 'unavailable' : 'stale', review: shown, choice: null, reason: '' }
}

/** Statuses with which the host or Factonio explicitly turned a submission away. */
const REFUSALS: ReadonlySet<number | null> = new Set([401, 403, 404, 409, 422])

/** Lock `review` for `choice`; false, and nothing may be sent, when this Desktop already submitted a choice of this test
 * or the lock could not be saved where a restart finds it. */
export function claimChoice(ctx: Ctx, scope: string, review: Review, choice: Choice): boolean {
  if (!isUnclaimed(ctx, review.id)) return false
  const { version, question, effect, expires_at, terms_digest } = review
  const attempt: Attempt = { scope, id: review.id, choice, terms: { version, question, effect, expires_at, terms_digest }, refused: false }
  if (!savedAttempt(ctx, attempt)) return false
  hold(ctx, attempt)
  return true
}

/** Why `claimChoice` refused `review`, without a request: another view's attempt, or no lock to rely on. */
export const unclaimable = (ctx: Ctx, review: Review): Outcome =>
  ({ phase: attemptOn(ctx, review.id) === undefined ? 'unlockable' : 'uncertain', review, choice: null, reason: UNRESOLVED })

/** Submit the claimed `choice` exactly once. No answer releases the lock. */
export async function submitChoice(ctx: Ctx, scope: string, review: Review, choice: Choice): Promise<Outcome> {
  const lost: Outcome = { phase: 'uncertain', review, choice, reason: 'No usable response received.' }
  let body: unknown
  try {
    body = await ctx.rest<unknown>(`/v2/decision-host/probes/${review.id}/choices?surface=desktop`, { method: 'POST',
      body: { version: review.version, choice, inputs: {}, idempotency_key: newIdempotencyKey(), intent: review.intents?.[choice] } })
  } catch (err) {
    if (!REFUSALS.has(parseV2Error(err).status)) return lost
    const attempt = ownAttempt(ctx, scope, review.id)
    if (attempt !== undefined) {
      const refused = { ...attempt, refused: true }
      hold(ctx, refused)
      savedAttempt(ctx, refused) // when it is not, the attempt stays locked as uncertain
    }
    return { ...lost, phase: 'refused', reason: '' }
  }
  const got = parseReview(body)
  const receipt = isRecord(body) && typeof body['replayed'] === 'boolean' ? parseReceipt(body['receipt']) : null
  if (got === null || got.receipt === null || receipt === null) return lost
  return judge(ctx, scope, review, { id: review.id, terms: review, choice, receipt }, got)
}
