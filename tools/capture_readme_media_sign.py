"""README capture harness: the `?scene=sign` sidebar scene of the two owner countersigns.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). One Unit has two pending questions: a
built-in rejection (Code Check and Behavior Check) and a rejection by two required specialists. `POST /countersign`
answers after `SIGN_WRITE_MS`; every read asked for after it answers no sooner than `SIGN_READ_MS` after that write and
no longer offers the signed one, so sending and refreshing can each be seen. `&refuse=1` answers `409` and changes
nothing. Synthetic: nothing is signed. Not a production route and not a README capture.
"""

from __future__ import annotations

SIGN_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=sign` (the owner countersigns, their progress and their receipt) =====
const SG_WS = 'ws-sign';
const SG_UNIT = 'pr:418';
const SG_HEAD = '7be31c94d2a05f6e8b1c3d7a9f042e6b58c1d0a3';
export const SIGN_WRITE_MS = 1500;
export const SIGN_READ_MS = 2500;
const SG_REFUSAL = 'Change #418 moved to a new head while you were reviewing. Nothing was recorded.';
const SG_WHY = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }];
const sgSign = (o, pins) => v2Action({ endpoint: '/countersign', confirmation: 'hold_or_sha', accepts_idempotency_key: true, inputs: SG_WHY, ...o,
  pins: { repo: 'acme/accounts', change_id: 418, expected_head_sha: SG_HEAD, ...pins } });
/** The owner's other choice on a rejection, decided on the Dashboard (`projections.rejection_dismissal`). */
const sgChoice = (id, review, terms) => ({ review, terms, review_path: `/factonio?rejection=${id}&version=v1`, action: v2Action({ kind: 'dismiss_rejection', label: "Don't accept this round",
  consequence_label: 'Dismissal only removes this from Needs you. It does not accept the round, unlock landing or start a Retry.', endpoint: `/v2/inbox/${id}/rejection`, confirmation: 'confirm',
  accepts_idempotency_key: true, pins: { workstream: SG_WS, choice: 'dismiss', version: 'v1', intent: 'i1' } }) });
/** Each question by the signed action's scope: its inbox item (`projections.actions` descriptors, `covered_failures` summary). */
const SG_ITEMS = {
  checks: { ...railItem('review_rejection-acme-accounts-418', 'review_rejection', true, 'Reset links expire too early', { workstream: SG_WS, unit_key: SG_UNIT, repo: 'acme-accounts', ago: 12,
    sentence: 'Verification did not pass this unit; countersign the round to accept it.', context: 'Code Check \u00b7 Rejected; Behavior Check \u00b7 Inconclusive' }),
  lane: 'needs_you', reason: 'AI review rejected: Code Check', rejection_choice: sgChoice('review_rejection-acme-accounts-418', 'Behavior Check and Code Check \u00b7 Round 2',
    'Failures:\n- Code Check \u00b7 Rejected \u00b7 t_418c\n- Behavior Check \u00b7 Inconclusive \u00b7 t_418b'), actions: [sgSign({ kind: 'countersign', label: 'Countersign',
    consequence_label: 'Accepts the failing verification round of change 418 at 7be31c9 so it may land. Covers 2 failures of Behavior Check and Code Check \u00b7 Round 2: '
      + '(1) Code Check \u00b7 Rejected: \u201cReset links expire after 15 minutes; the specification says 60.\u201d '
      + '(2) Behavior Check \u00b7 Inconclusive: \u201cNo mail server was available to open a delivered link.\u201d' },
  { verify_card_ids: ['t_418c', 't_418b'], workstream: SG_WS })] },
  specialists: { ...railItem('specialist_rejection-acme-accounts-418', 'specialist_rejection', true, 'Two required specialists rejected this Change', { workstream: SG_WS, unit_key: SG_UNIT,
    repo: 'acme-accounts', ago: 9, sentence: 'A required specialist reviewer rejected this unit or was inconclusive; countersign the failing reviews or fix the Change.' }),
  lane: 'needs_you', reason: 'Specialist rejection \u00b7 Security, SDK compatibility',
  rejection_choice: sgChoice('specialist_rejection-acme-accounts-418', 'Required specialist reviews \u00b7 Round 1', 'Failures:\n- SDK compatibility \u00b7 Rejected \u00b7 t_418s\n- Security \u00b7 Rejected \u00b7 t_418x'),
  actions: [sgSign({ kind: 'countersign_specialists', label: 'Countersign 2 specialist reviews',
    consequence_label: 'Accepts the failing required specialist reviews (sdk-compat, security) of change 418 at 7be31c9 under required revision 4f1d09b7c2aa. It covers only this change 418; '
      + 'it is not publish approval and never covers a built-in check. Covers 2 failures of Required specialist reviews \u00b7 Round 1: '
      + '(1) SDK compatibility \u00b7 Rejected: \u201cresetToken() no longer returns the expiry that version 3 clients read.\u201d '
      + '(2) Security \u00b7 Rejected: \u201cA used reset token stays valid until it expires.\u201d' },
  { specialist_reviewer_ids: ['sdk-compat', 'security'], policy_revision: '4f1d09b7c2aa'.padEnd(64, '0'), base_branch: 'main' })] },
};
/** `?scene=sign` (`refuse`: every countersign is refused): its `__fcV2Scene` answer and stored rail choices, else undefined. */
export function signScene(scene, refuse = false) {
  if (scene !== 'sign') return undefined;
  const signed = new Set();
  let settled = 0;
  const items = () => Object.entries(SG_ITEMS).filter(([scope]) => !signed.has(scope)).map(([, item]) => item);
  const ws = () => {
    const open = items();
    const unit = { ...railUnit(SG_UNIT, 'Password reset', open.length > 0 ? 'attention' : 'gate_wait', ['pass', 'pass', open.length > 0 ? 'fail' : 'pass', open.length > 0 ? 'pending' : 'running'],
      { change: { forge: 'github', change_id: 418, url: 'https://github.com/acme/accounts/pull/418', head_sha: SG_HEAD, state: 'open' }, status_line: open.length > 0 ? 'Rejected' : 'Waiting on CI',
        need: open[0] ? { item_id: open[0].id, kind: open[0].kind } : null }) };
    return railWs(SG_WS, 'Account recovery', open.length > 0 ? 'needs_you' : 'in_progress', [unit], { repo: 'acme/accounts', needs_you_count: open.length,
      needs: open.map(i => ({ item_id: i.id, kind: i.kind, title: i.title, unit_key: SG_UNIT })) });
  };
  const read = (route, query) => {
    const inbox = railInbox('session', items());
    if (route === '/status') return { ...RAIL_STATUS, capabilities: [...RAIL_STATUS.capabilities, 'rejection_dismissal'], attention: { ...V2_ATTENTION, need_you_count: inbox.summary.need_you_count, running_count: 0, preview: inbox.summary.preview } };
    return sceneRoute(route, query, { list: rescoped(railList('session', [ws()])), inbox: rescoped(inbox),
      details: { [`/v2/workstreams/${SG_WS}`]: railDetail(ws(), { [SG_UNIT]: { served: { checks: RAIL_MECH_PASS, actions: items().flatMap(i => i.actions) } } }),
        ...Object.fromEntries(items().map(i => [`/v2/inbox/${i.id}`, ivDetail(servedItem(i))])) } });
  };
  const write = (body) => new Promise((resolve, reject) => setTimeout(() => {
    if (refuse) return reject({ status: 409, body: { detail: { ok: false, error: SG_REFUSAL } } });
    signed.add(body?.specialist_reviewer_ids ? 'specialists' : 'checks');
    settled = Date.now() + SIGN_READ_MS;
    return resolve({ ok: true, countersign: { id: 'd_sample' }, reconciled: null });
  }, SIGN_WRITE_MS));
  const answer = (route, query = '') => {
    if (route === '/countersign') return write((window.__harnessRequests ?? []).at(-1)?.body);
    const now = read(route, query);
    const wait = settled - Date.now();
    return now === undefined || wait <= 0 ? now : new Promise(resolve => setTimeout(() => resolve(servedPayload(now)), wait));
  };
  return { answer, stored: { 'rail.disclosure': [], 'rail.filter': 'all' } };
}
/** `[sign <path>, [model, payload]]` for every scene path (validated like `V2_SCHEMAS`). */
export const signSceneFixtures = () => {
  const { answer } = signScene('sign');
  return [['/status', '', 'StatusResponse'], ['/v2/inbox', 'scope=session', 'InboxResponse'], ['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'], [`/v2/workstreams/${SG_WS}`, '', 'WorkstreamDetailResponse']]
    .map(([route, query, model]) => [`sign ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
};
"""
