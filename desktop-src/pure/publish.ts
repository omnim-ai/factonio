import type { Card, LocalTarget, LocalVerification, PublishEligibility, PublishForm, PublishPanel, PublishRequestBody, PublishTarget, SaveError } from '../types/domain'
import { FULL_SHA_RE, HEX_SHA, REPO_PATH, barrierStr, fieldOf, isPlainRecord, recordOr, stripTag } from './barrier'
import { WORKSTREAM_SLUG_RE } from './constants'
import { low, normalizeWirePhase, plural, shortSha, verdictTone } from './formatters'

type WsCards = (Card | null | undefined)[] | null | undefined

type Panels = PublishPanel[] | null | undefined

const isVerifyPhase = (phase: unknown) => {
  const p = normalizeWirePhase(phase)
  return p === 'verify-code' || p === 'verify-behavior'
}

// A verify lane (Code Check / Behavior Check) of the same unpublished branch at exactly this head.
function isLocalLaneFor(c: Card | null | undefined, target: LocalTarget, sha: string, repo: string): c is Card {
  if (!c) return false
  const lt = c.local_target
  if (!lt || !isVerifyPhase(c.phase)) return false
  return lt.branch === target.branch && low(lt.head_sha) === sha && (!repo || !lt.repo || low(lt.repo) === repo)
}

const BLOCKING_TONES: readonly (string | null)[] = ['reject', 'warn']

function panelVerification(panelIds: Set<unknown>, panels: Panels, lanes: Card[]): LocalVerification {
  const p = (Array.isArray(panels) ? panels : []).find(x => panelIds.has(x.id))
  if (p && p.consensus === 'pass') return { verified: true, mode: 'panel', label: `Panel PASS · ${plural(Array.isArray(p.vendors) ? p.vendors.length : p.lanes.length, 'vendor', 'vendors')}`, reason: '', lanes, panelId: p.id }
  return { verified: false, mode: 'panel', label: `Panel ${p?.consensus || 'pending'}`, reason: 'The verification panel has not reached a pass consensus.', lanes }
}

function standardVerification(standard: Card[], lanes: Card[]): LocalVerification {
  const passed = (ph: string) => standard.some(c => normalizeWirePhase(c.phase) === ph && c.status === 'done' && verdictTone(c.verdict) === 'pass')
  const allDone = standard.every(c => c.status === 'done' && verdictTone(c.verdict) === 'pass')
  if (passed('verify-code') && passed('verify-behavior') && allDone) return { verified: true, mode: 'standard', label: 'Code Check PASS · Behavior Check PASS', reason: '', lanes }
  return { verified: false, mode: 'standard', label: 'verifying', reason: 'Code Check and Behavior Check must both pass at this head.', lanes }
}

// Local verification of an unpublished branch from the polled /cards lanes. Mirrors
// metrics.local_branch_verification_status; the server re-checks before anything is pushed.
export function localVerification(target: LocalTarget, wsCards: WsCards, panels: Panels): LocalVerification {
  const sha = low(target?.head_sha)
  const repo = low(target?.repo)
  const lanes = (Array.isArray(wsCards) ? wsCards : []).filter(c => isLocalLaneFor(c, target, sha, repo))
  if (!lanes.length) return { verified: false, mode: 'none', label: 'not verified', reason: 'No local verification at this head yet.', lanes: [] }
  const standard = lanes.filter(c => !c.panel_id)
  const blockers = standard.filter(c => BLOCKING_TONES.includes(verdictTone(c.verdict)))
  if (blockers.length) return { verified: false, mode: 'standard', label: 'rejected', reason: `${plural(blockers.length, 'verification card', 'verification cards')} rejected or inconclusive at this head.`, lanes }
  const panelIds = new Set<unknown>(lanes.filter(c => c.panel_id).map(c => String(c.panel_id)))
  if (panelIds.size) return panelVerification(panelIds, panels, lanes)
  return standardVerification(standard, lanes)
}

// The barrier-scrubbed delivery target, or null when the branch or full head SHA is unusable.
function publishTargetOf(t: Record<string, unknown>): PublishTarget | null {
  const branch = barrierStr(t.branch)
  const sha = low(t.head_sha)
  const repo = barrierStr(t.repo)
  if (!branch || !FULL_SHA_RE.test(sha)) return null
  return {
    repo: repo && REPO_PATH.test(repo) ? repo : null,
    branch,
    base_branch: barrierStr(t.base_branch),
    head_sha: sha,
    pr_title: barrierStr(t.pr_title),
    pr_body: barrierStr(t.pr_body)
  }
}

// Publish is offered only for a non-verify card with an unpublished local target, a known
// repository path, a full head SHA and passing local verification at exactly that SHA.
export function publishEligibility(card: Card | null | undefined, wsCards: WsCards, panels: Panels): PublishEligibility {
  if (!card || !isPlainRecord(card.local_target)) return { eligible: false, reason: 'no-local-target' }
  if (card.pr) return { eligible: false, reason: 'has-pr' }
  if (isVerifyPhase(card.phase)) return { eligible: false, reason: 'verify-card' }
  const target = publishTargetOf(card.local_target)
  if (!target) return { eligible: false, reason: 'invalid-target' }
  if (!target.repo) return { eligible: false, reason: 'unknown-repo', target }
  const verification = localVerification(target, wsCards, panels)
  return verification.verified
    ? { eligible: true, reason: null, target, verification }
    : { eligible: false, reason: 'unverified', target, verification }
}

export function publishDefaults(card: Card | null | undefined, target: PublishTarget, verification: LocalVerification | null | undefined) {
  return {
    title: target.pr_title || stripTag(card?.title) || target.branch,
    body: target.pr_body || `Verified locally: ${verification?.label || 'local verification passed'} at ${shortSha(target.head_sha)}.`,
    draft: false
  }
}

function addPublishText(body: PublishRequestBody, target: PublishTarget, form: PublishForm | null | undefined) {
  const text = String(form?.body ?? '').trim()
  if (text) body.body = text
  if (target.base_branch) body.base_branch = target.base_branch
}

function addPublishScope(body: PublishRequestBody, card: Card | null | undefined) {
  if (typeof card?.workstream === 'string' && WORKSTREAM_SLUG_RE.test(card.workstream)) body.workstream = card.workstream
  if (typeof card?.id === 'string' && card.id) body.card_id = card.id
}

// POST /publish-change body: the exact verified target plus the confirmed, edited title / body.
export function publishRequestBody(target: PublishTarget, form: PublishForm | null | undefined, card: Card | null | undefined): PublishRequestBody {
  const body: PublishRequestBody = {
    repo: target.repo,
    branch: target.branch,
    expected_head_sha: target.head_sha,
    title: String(form?.title ?? '').trim(),
    draft: !!form?.draft,
    confirmed: true
  }
  addPublishText(body, target, form)
  addPublishScope(body, card)
  return body
}

/** A published `change_id` for display: a finite positive number or a barrier-safe string, else null. */
export function publishedChangeId(v: unknown): string | null {
  if (typeof v === 'number') return Number.isFinite(v) && v > 0 ? String(v) : null
  return barrierStr(v)
}

export const PUBLISH_ERROR_TITLES: Readonly<Record<string, string>> = { 404: 'Repository not registered', 409: 'Publish refused', 422: 'Request rejected', 502: 'Push failed' }

export function publishErrorText(err: SaveError | null | undefined, sha: string) {
  if (err?.status === 409) return `Nothing was pushed: ${sha} is no longer the verified head, or its verification changed. Re-verify before publishing.`
  if (err?.status === 502) return 'Push or change readback failed. Retry is safe; no duplicate change is created.'
  return err?.status ? err.detail : 'Network error. Nothing was pushed.'
}

// The raw response body of a rejected ctx.rest call: a structured field, else the text after "<status>: ".
function restErrorBody(err: unknown): unknown {
  const e = recordOr(err)
  const body = e.detail ?? e.body ?? e.data ?? fieldOf(e.response, 'data')
  return body ?? /(?:^|[^0-9])[1-5][0-9]{2}:\s?([\s\S]*)$/.exec(String(e.message ?? ''))?.[1]
}

function innermostDetail(body: unknown): unknown {
  let b = body
  for (let i = 0; i < 3 && isPlainRecord(fieldOf(b, 'detail')); i++) b = fieldOf(b, 'detail')
  return b
}

// Innermost structured object of a rejected ctx.rest call (FastAPI nests refusals as {detail: {...}}),
// or null when the server sent no JSON object.
export function errorDetailObject(err: unknown): Record<string, unknown> | null {
  let body = restErrorBody(err)
  if (typeof body === 'string') {
    try { body = JSON.parse(body.trim()) } catch { return null }
  }
  body = innermostDetail(body)
  return isPlainRecord(body) ? body : null
}

function driftExpected(info: Record<string, unknown>, verifiedSha: unknown): unknown {
  return HEX_SHA.test(String(info.expected_head_sha || '')) ? info.expected_head_sha : verifiedSha
}

// 409 drift facts: the observed head (when it differs from the verified one) and the scrubbed server message.
export function publishDrift(info: Record<string, unknown> | null | undefined, verifiedSha: unknown): { expected: unknown; observed: unknown; message: string | null } | null {
  if (!info) return null
  const expected = driftExpected(info, verifiedSha)
  const observed = HEX_SHA.test(String(info.head_sha || '')) && String(info.head_sha).toLowerCase() !== String(expected || '').toLowerCase() ? info.head_sha : null
  const message = barrierStr(info.error) || barrierStr(info.message)
  return observed || message ? { expected, observed, message } : null
}
