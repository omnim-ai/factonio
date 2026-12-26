"""README capture harness: the `?scene=specialist-rerun` sidebar and dashboard scene of the owner's specialist rerun (#477).

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). One Unit whose required reviewer passed on
its second attempt, after a rejection with a finding, beside an advisory reviewer that may be rerun, and one earlier round.
`POST /specialists/rerun` answers after `RERUN_WRITE_MS`: it starts the next attempt of the named reviewer and spends one
Unit Retry, answers the same key again as a replay, and refuses (`409`) an attempt that is no longer the one that counts.
Synthetic: nothing is sent anywhere. Not a production route and not a README capture.
"""

from __future__ import annotations

RERUN_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=specialist-rerun` (one reviewer rerun: attempts, offer and receipt) =====
const RR_WS = 'ledger-migration';
const RR_UNIT = 'pr:184';
const RR_REPO = 'acme-ledger';
const RR_HEAD = '512e734550c9b271db553af14b20d47299835d10';
const RR_OLD_HEAD = 'a3ce9b2d17e5b40c8916f2a7d3e0b5c4f1e2d3c4';
const RR_REV = '734bfa1e118697fa2050481179349c633bd792cdebe90e3c3a9ab65f2233bf53';
const RR_LIMIT = 3;
export const RERUN_WRITE_MS = 600;
const RR_WHY = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }];
const RR_ROUND = { id: 't_3c1b4ef2', index: 2, ts: '2026-12-18T10:02:00+00:00', head_sha: RR_HEAD, base_branch: 'main', policy_revision: RR_REV, pr_number: 184, branch: null,
  workstream: RR_WS, rostered: true, unit: null, diff_base_sha: '102a4355978f03172236c881fde25030021aad65', mechanical_verify_decision_id: 'd_4c20f12983ba' };
const RR_STATES = { pass: ['Passed', 'ok'], reject: ['Rejected', 'bad'], pending: ['Running', 'info'] };
const rrAttempt = (attempt, card_id, ts, verdict, reason, o = {}) => ({ attempt, card_id, ts, actor: attempt === 1 ? 'orchestrator' : 'human', why: null, state: verdict ?? 'pending', verdict, reason, findings: [], ...o });
const RR_ATTEMPTS = {
  'data-integrity': [
    rrAttempt(1, 't_21831acf', '2026-12-18T10:12:00+00:00', 'reject', 'Rollback coverage unclear.', { findings: ['The migration test checks inserts but not rollback.'] }),
    rrAttempt(2, 't_5b0d77e1', '2026-12-18T11:40:00+00:00', 'pass', 'Rollback restores the original balance in the fixture.', { why: 'Check the rollback path against the migration fixture.' })],
  documentation: [rrAttempt(1, 't_8e41c2b6', '2026-12-18T10:14:00+00:00', 'pass', 'The upgrade guide covers both migration steps.')],
};
const RR_PAST = { 'data-integrity': [
  rrAttempt(1, 't_0fa3bd18', '2026-12-17T15:03:00+00:00', 'reject', 'The balance check is skipped.', { findings: ['Rows without a currency are never compared.'] }),
  rrAttempt(2, 't_19c6e4d0', '2026-12-17T16:20:00+00:00', 'reject', 'The check still skips rows without a currency.', { why: 'The fixture now has rows without a currency.', findings: ['Rows without a currency are never compared.'] })],
documentation: [rrAttempt(1, 't_2d90a7f3', '2026-12-17T15:05:00+00:00', 'pass', 'The upgrade guide names the new table.')] };
const RR_ROSTER = [['data-integrity', 'Data integrity', 'required'], ['documentation', 'Documentation', 'advisory']];
const rrName = (id) => RR_ROSTER.find(([rid]) => rid === id)[1];
const rrOffer = (id, role, attempt) => v2Action({ kind: 'rerun_specialist', label: 'Rerun', endpoint: '/specialists/rerun', confirmation: 'confirm', accepts_idempotency_key: true, inputs: RR_WHY,
  consequence_label: `Rerun ${rrName(id)}? This uses 1 Unit Retry. ${role === 'required'
    ? 'Any prior pass for this reviewer and the current countersign immediately stop counting toward clearance.' : 'This advisory review does not block clearance.'}`,
  pins: { repo: RR_REPO, workstream: RR_WS, unit: null, change_id: 184, round_id: RR_ROUND.id, expected_attempt: attempt, reviewer_id: id, expected_head_sha: RR_HEAD, base_branch: 'main', policy_revision: RR_REV } });
/** A served reviewer from its attempts, the last one controlling; `held`: why it cannot be rerun (null: it can). */
const rrReviewer = ([id, name, role], attempts, head, held) => {
  const now = attempts.at(-1);
  return { id, name, role, state: now.state, label: RR_STATES[now.state][0], tone: RR_STATES[now.state][1], verdict: now.verdict, reason: now.reason, findings: now.findings,
    model: { provider: 'openai', model: 'gpt-5', reasoning_effort: null, source: 'inherit:global' }, card_id: now.card_id, head_sha: head, brief_sha256: '4f1d09b7c2aa'.padEnd(64, '0'), action: null,
    controlling_attempt: now.attempt, attempts, rerun_action: held === null ? rrOffer(id, role, now.attempt) : null, rerun_disabled_reason: held };
};
/** `?scene=specialist-rerun`: its `__fcV2Scene` answer, stored rail choices and Inspector route; else undefined. */
export function specialistRerunScene(scene, page = 'sidebar') {
  if (scene !== 'specialist-rerun') return undefined;
  const attempts = structuredClone(RR_ATTEMPTS);
  const receipts = new Map();
  let used = 1;
  const held = (id) => (attempts[id].at(-1).state === 'pending' ? 'This reviewer is running; wait for its result.' : used >= RR_LIMIT ? `${used} of ${RR_LIMIT} retries used.` : null);
  const review = () => {
    const reviewers = RR_ROSTER.map(r => rrReviewer(r, attempts[r[0]], RR_HEAD, held(r[0])));
    const open = reviewers[0].state === 'pending';
    return { state: open ? 'blocked' : 'pass', label: open ? 'Blocked' : 'Passed', tone: open ? 'bad' : 'ok', reason: open ? 'Data integrity is still running.' : 'Every required specialist reviewer passed.',
      policy_revision: RR_REV, head_sha: RR_HEAD, base_branch: 'main', round: RR_ROUND, countersignable: false, failing_reviewer_ids: [], countersign_id: null, reviewers,
      history: [{ ...RR_ROUND, id: 't_90be12c7', index: 1, ts: '2026-12-17T14:55:00+00:00', head_sha: RR_OLD_HEAD, mechanical_verify_decision_id: null,
        reviewers: RR_ROSTER.map(r => rrReviewer(r, RR_PAST[r[0]], RR_OLD_HEAD, 'An earlier round cannot be rerun.')).map(r => ({ ...r, rerun_disabled_reason: null })) }], actions: [] };
  };
  const wss = () => {
    const live = Object.values(attempts).some(a => a.at(-1).state === 'pending');
    return [railWs(RR_WS, 'Ledger', live ? 'in_progress' : 'waiting', [railUnit(RR_UNIT, 'Migration #184', live ? 'running' : 'gate_wait', [P, P, live ? 'running' : P, live ? 'pending' : 'running'], {
      change: { forge: 'github', change_id: 184, url: 'https://github.com/acme/ledger/pull/184', head_sha: RR_HEAD, state: 'open', merged_ms: null },
      retry_summary: { used, limit: RR_LIMIT, rounds: ['fail', live ? 'running' : 'pass'], reruns: used - 1 } })], { repo: RR_REPO })];
  };
  const write = (body) => new Promise((resolve, reject) => setTimeout(() => {
    const known = receipts.get(body.idempotency_key);
    if (known) return resolve({ ...known, replayed: true });
    const now = attempts[body.reviewer_id]?.at(-1);
    if (now === undefined || now.attempt !== body.expected_attempt || held(body.reviewer_id) !== null) {
      return reject({ status: 409, body: { detail: { code: 'conflict', message: 'What you reviewed changed; no rerun was started. Review it again.' } } });
    }
    used += 1;
    const attempt = now.attempt + 1;
    attempts[body.reviewer_id].push(rrAttempt(attempt, `t_rerun${used}`, new Date(V2_NOW).toISOString(), null, null, { why: body.why.trim() }));
    const receipt = { ok: true, attempt, replayed: false, reviewer_id: body.reviewer_id, card_id: `t_rerun${used}`, retries: used, retries_remaining: RR_LIMIT - used, max_retries: RR_LIMIT };
    receipts.set(body.idempotency_key, receipt);
    return resolve(receipt);
  }, RERUN_WRITE_MS));
  const answer = (route, query = '') => {
    if (route === '/specialists/rerun') return write((window.__harnessRequests ?? []).at(-1)?.body ?? {});
    if (route === '/status') return { ...RAIL_STATUS, capabilities: [...RAIL_STATUS.capabilities, 'rerun_specialist', 'specialist_reviewers'], attention: { ...V2_ATTENTION, need_you_count: 0, running_count: 0, preview: [] } };
    const list = wss();
    return sceneRoute(route, query, { list: scope => railList(scope, list), inbox: scope => railInbox(scope, []), taxonomy: VERIFY_TAXONOMY,
      details: { [`/v2/workstreams/${RR_WS}`]: railDetail(list[0], { [RR_UNIT]: { served: { checks: RAIL_MECH_PASS, specialist_review: review() } } }) } });
  };
  return { answer, page, route: { tab: 'work', ws: RR_WS, unit: RR_UNIT }, href: `?tab=work&ws=${RR_WS}&unit=${encodeURIComponent(RR_UNIT)}`,
    stored: { 'rail.disclosure': [{ id: `${RR_WS}\u0000${RR_UNIT}`, open: true }], 'rail.filter': 'all' } };
}
/** `[specialist-rerun <path>, [model, payload]]` of every read (validated like `V2_SCHEMAS`). */
export const specialistRerunSceneFixtures = () => {
  const { answer } = specialistRerunScene('specialist-rerun');
  return [['/status', '', 'StatusResponse'], ['/v2/inbox', 'scope=session', 'InboxResponse'], ['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'], [`/v2/workstreams/${RR_WS}`, '', 'WorkstreamDetailResponse']]
    .map(([route, query, model]) => [`specialist-rerun ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
};
"""
