// The harmless Desktop test (Settings, `hermes factonio decision-host open --desktop`): one read by exact ID, then one
// click that reserves the test's only attempt and, on its own acknowledgement, sends the choice once. The server holds
// the reservation; nothing saved here, no read and no repeated reply ever gives permission to send.
import type { PluginContext } from '@hermes/plugin-sdk'
import { newIdempotencyKey } from './actions'
import { parseV2Error } from './v2'

type Ctx = Pick<PluginContext, 'rest'>
type Rec = Record<string, unknown>

export const CHOICES = ['confirm', 'decline'] as const
export type Choice = (typeof CHOICES)[number]

interface Receipt { readonly id: string; readonly choice: Choice; readonly surface: string; readonly recorded_at: string }

/** The displayed terms, in the order a difference is named. */
const TERMS = [['version', 'version'], ['question', 'question'], ['effect', 'effect'], ['expires_at', 'expiry'], ['terms_digest', 'terms digest']] as const
type Terms = { readonly [K in (typeof TERMS)[number][0]]: string }

/** One served Desktop test. `intents` is null unless the server lets this request reserve it. */
export interface Review extends Terms {
  readonly id: string
  readonly state: 'open' | 'decided' | 'expired'
  readonly reserved: boolean
  readonly intents: Readonly<Record<Choice, string>> | null
  readonly receipt: Receipt | null
}

/** One click on a test. `sent` only once its choice was: a reservation request alone sends no choice. */
export interface Attempt { readonly choice: Choice; readonly sent: boolean; readonly refused: boolean }

export type Phase = 'ready' | 'closed' | 'expired' | 'recorded' | 'uncertain' | 'refused' | 'changed' | 'mismatch' | 'stale' | 'unavailable'
export interface Outcome { readonly phase: Phase; readonly review: Review | null; readonly attempt: Attempt | null; readonly reason: string }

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

type Standing = Pick<Review, 'state' | 'reserved' | 'intents' | 'receipt'>

const isUndecided = (v: unknown): v is 'open' | 'expired' => v === 'open' || v === 'expired'

function parseEligible(v: Rec): Standing | null {
  const intents = v['state'] === 'open' && v['reserved'] === false && v['receipt'] === null ? parseIntents(v['choices']) : null
  return intents && { state: 'open', reserved: false, intents, receipt: null }
}

function parseReadOnly(v: Rec): Standing | null {
  const { state, reserved } = v
  if (typeof reserved !== 'boolean' || !isEmpty(v['choices'])) return null
  if (isUndecided(state)) return v['receipt'] === null ? { state, reserved, intents: null, receipt: null } : null
  const receipt = state === 'decided' && reserved ? parseReceipt(v['receipt']) : null
  return receipt && { state: 'decided', reserved, intents: null, receipt }
}

/** The state with the reservation, receipt and choices it must carry; null when they disagree or when the backend has
 * no reservations (it would take a choice directly). */
function parseState(v: Rec): Standing | null {
  if (v['can_submit'] !== false || typeof v['can_reserve'] !== 'boolean') return null
  return v['can_reserve'] ? parseEligible(v) : parseReadOnly(v)
}

/** The served Desktop test; null for an ordinary probe, an older backend or a malformed answer. */
function parseReview(body: unknown): Review | null {
  const v = isRecord(body) ? body['request'] : null
  if (!isRecord(v) || !isDesktopTest(v) || typeof v['id'] !== 'string') return null
  const terms = parseTerms(v)
  const state = parseState(v)
  return terms && state && { id: v['id'], ...terms, ...state }
}

// --- what this window knows ----------------------------------------------------------------------

/** This window's last click on a test, whether a request of it is unanswered, and whether the test was ever seen reserved.
 * It only ever withholds a choice (an older read may still say open). Losing it is safe: the server holds the reservation. */
interface Known { readonly scope: string; readonly attempt: Attempt | null; readonly pending: boolean; readonly reserved: boolean }
const knownBy = new WeakMap<object, Map<string, Known>>()

const knownOf = (ctx: Ctx, id: string): Known | undefined => knownBy.get(ctx)?.get(id)

function learn(ctx: Ctx, scope: string, id: string, news: Partial<Known>): void {
  const tests = knownBy.get(ctx) ?? new Map<string, Known>()
  knownBy.set(ctx, tests.set(id, { scope, attempt: null, pending: false, reserved: false, ...tests.get(id), ...news }))
}

/** Whether test `id` may offer no choice in this window, whatever a read says. */
function isHeld(ctx: Ctx, id: string): boolean {
  const known = knownOf(ctx, id)
  return known !== undefined && (known.pending || known.reserved)
}

/** The attempt a new review of test `id` still answers for: this window's own, from the same profile and not refused. */
function carried(ctx: Ctx, scope: string, id: string): Attempt | null {
  const known = knownOf(ctx, id)
  return known?.scope === scope && isHeld(ctx, id) && known.attempt?.refused === false ? known.attempt : null
}

// --- judging one answer --------------------------------------------------------------------------

interface Expected { readonly id: string; readonly terms: Terms | null; readonly choice: Choice | null; readonly receipt: Receipt | null }

const expectedOf = (id: string, shown: Review | null, attempt: Attempt | null): Expected =>
  ({ id, terms: shown, choice: attempt?.choice ?? null, receipt: shown?.receipt ?? null })

const RECEIPT = [['id', 'receipt ID'], ['choice', 'choice'], ['surface', 'audience'], ['recorded_at', 'recorded time']] as const

function receiptDifference(expected: Expected, got: Receipt | null): string | null {
  const known = expected.receipt
  if (got === null) return known === null ? null : 'receipt'
  if (got.surface !== 'desktop') return 'audience'
  if (expected.choice !== null && got.choice !== expected.choice) return 'choice'
  return known === null ? null : RECEIPT.find(([key]) => known[key] !== got[key])?.[1] ?? null
}

/** The first term in which `got` is not the expected test, or null. */
function termDifference({ id, terms }: Pick<Expected, 'id' | 'terms'>, got: Review): string | null {
  if (got.id !== id) return 'test ID'
  return terms === null ? null : TERMS.find(([key]) => terms[key] !== got[key])?.[1] ?? null
}

export const expiresInMs = (review: Terms): number => Date.parse(review.expires_at) - Date.now()

const HELD = "This test's only attempt is already reserved, with no choice recorded. This view cannot tell which choice was selected or whether it was sent."
const heldReason = (ctx: Ctx, id: string): string => (knownOf(ctx, id)?.reserved ? HELD : 'An earlier attempt on this test, from another profile or connection, is unresolved.')

const unresolved = (attempt: Attempt, review: Review | null, reason: string): Outcome =>
  ({ phase: attempt.refused ? 'refused' : 'uncertain', review, attempt, reason: `${reason} ${attempt.sent ? 'Your choice may still be recorded.' : 'No choice was sent from this view.'}` })

function openPhase(got: Review): Phase {
  if (got.state === 'expired' || expiresInMs(got) <= 0) return 'expired'
  return got.intents === null ? 'closed' : 'ready'
}

/** What an answer that matches the expected test means, given this view's `attempt` on it. */
function settled(ctx: Ctx, got: Review, attempt: Attempt | null): Outcome {
  if (got.receipt !== null) return { phase: 'recorded', review: got, attempt: null, reason: '' }
  if (attempt !== null) return unresolved(attempt, got, `The test reads ${got.state} and ${got.reserved ? 'reserved' : 'not reserved as of this check'}.`)
  if (isHeld(ctx, got.id) && got.state === 'open') return { phase: 'uncertain', review: got, attempt, reason: heldReason(ctx, got.id) }
  return { phase: openPhase(got), review: got, attempt, reason: got.reserved ? 'Its only attempt was reserved, but no choice was recorded.' : '' }
}

function judge(ctx: Ctx, shown: Review | null, attempt: Attempt | null, expected: Expected, got: Review): Outcome {
  const term = termDifference(expected, got)
  const field = term ?? receiptDifference(expected, got.receipt)
  if (field === null) return settled(ctx, got, attempt)
  const reason = field === 'choice' && expected.choice !== null ? `The returned choice differs from ${expected.choice}.` : `The returned ${field} differs.`
  return { phase: term === null ? 'mismatch' : 'changed', review: shown, attempt, reason }
}

// --- requests ------------------------------------------------------------------------------------

/** The served test, or null when it cannot be read as one (refused, missing, unreachable, ordinary or malformed). */
async function fetchReview(ctx: Ctx, id: string): Promise<Review | null> {
  try { return parseReview(await ctx.rest<unknown>(`/v2/decision-host/probes/${id}?surface=desktop`)) } catch { return null }
}

/** Read test `id` once and judge it against the terms (and any receipt) already `shown` and this view's `attempt`. Never
 * reserves or submits. */
export async function readTest(ctx: Ctx, scope: string, id: string, shown: Review | null, own: Attempt | null): Promise<Outcome> {
  const got = await fetchReview(ctx, id)
  if (got?.reserved) learn(ctx, scope, got.id, { reserved: true })
  const attempt = own ?? carried(ctx, scope, id)
  if (got !== null) return judge(ctx, shown, attempt, expectedOf(id, shown, attempt), got)
  if (attempt !== null && !shown?.receipt) return unresolved(attempt, shown, 'The test could not be read.')
  return { phase: shown === null ? 'unavailable' : 'stale', review: shown, attempt, reason: '' }
}

/** The outcome of a click this window already has to refuse without a request, or null when it may reserve `review`. */
export function heldOutcome(ctx: Ctx, scope: string, review: Review): Outcome | null {
  if (!isHeld(ctx, review.id)) return null
  const attempt = carried(ctx, scope, review.id)
  return attempt === null ? { phase: 'uncertain', review, attempt, reason: heldReason(ctx, review.id) } : unresolved(attempt, review, 'An earlier attempt is unresolved.')
}

/** Statuses with which the host or Factonio explicitly turned a request away. */
const REFUSALS: ReadonlySet<number | null> = new Set([401, 403, 404, 409, 422])

/** POST one step of a click, never retried: its body, or why there is none. */
async function post(ctx: Ctx, id: string, step: 'reservations' | 'choices', body: Rec): Promise<{ readonly body: unknown } | 'refused' | 'lost'> {
  try {
    return { body: await ctx.rest<unknown>(`/v2/decision-host/probes/${id}/${step}?surface=desktop`, { method: 'POST', body }) }
  } catch (err) {
    return REFUSALS.has(parseV2Error(err).status) ? 'refused' : 'lost'
  }
}

/** The reservation ID when `body` acknowledges exactly this click's reservation of exactly the reviewed test, else null. */
function acknowledged(body: unknown, review: Review, attemptId: string): string | null {
  const got = parseReview(body)
  if (!isRecord(body) || got === null || termDifference({ id: review.id, terms: review }, got) !== null) return null
  const reference = body['reservation_id']
  const own = body['attempt_id'] === attemptId && got.state === 'open' && got.reserved
  return own && typeof reference === 'string' && isTestId(reference) ? reference : null
}

/** What the reply to a sent choice shows: the matching receipt, a named difference, or nothing usable. */
function judgeReply(ctx: Ctx, review: Review, attempt: Attempt, body: unknown): Outcome {
  const got = parseReview(body)
  const receipt = isRecord(body) && typeof body['replayed'] === 'boolean' ? parseReceipt(body['receipt']) : null
  if (got === null || got.receipt === null || receipt === null) return unresolved(attempt, review, 'No usable response was received.')
  return judge(ctx, review, attempt, { id: review.id, terms: review, choice: attempt.choice, receipt }, got)
}

/** One click: reserve the test's only attempt and, when its own acknowledgement arrives while `live()` still holds, send
 * `choice` once. Every other answer leaves the test read-only. */
export async function submitChoice(ctx: Ctx, scope: string, review: Review, choice: Choice, live: () => boolean): Promise<Outcome> {
  let attempt: Attempt = { choice, sent: false, refused: false }
  const { id, version, terms_digest } = review
  const stop = (why: 'refused' | 'lost', reason: string): Outcome => {
    attempt = { ...attempt, refused: why === 'refused' }
    return unresolved(attempt, review, reason)
  }
  learn(ctx, scope, id, { scope, attempt, pending: true })
  try {
    const attemptId = newIdempotencyKey()
    const reserved = await post(ctx, id, 'reservations', { version, terms_digest, attempt_id: attemptId })
    if (typeof reserved === 'string') return stop(reserved, 'No usable reservation reply was received.')
    const reservationId = acknowledged(reserved.body, review, attemptId)
    if (reservationId === null) return stop('lost', 'No usable reservation reply was received.')
    learn(ctx, scope, id, { reserved: true })
    if (!live() || expiresInMs(review) <= 0) return stop('lost', 'The test was reserved, but this review ended first.')
    attempt = { ...attempt, sent: true }
    learn(ctx, scope, id, { attempt })
    const sent = await post(ctx, id, 'choices', { version, choice, inputs: {}, idempotency_key: attemptId, intent: review.intents?.[choice], reservation_id: reservationId })
    return typeof sent === 'string' ? stop(sent, 'No usable response was received.') : judgeReply(ctx, review, attempt, sent.body)
  } finally {
    learn(ctx, scope, id, { attempt, pending: false })
  }
}
