"""README capture harness: the QA-only `?scene=direct-gates` sidebar and dashboard scene of the owner's direct decisions.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). One waiting item per gate, each with
its own full pins, while `decision_support.desktop.owner_input` is false: a finished Plan of a Workstream without Units
(`POST /v2/plan-decision`), a Define amendment that asks a question and takes a reply draft
(`POST /v2/promise-approval`), and a Change past its merge-only Build cap (`POST /v2/merge-only-limit`). A Plan or Promise
decision succeeds and is served from then on (a held Plan keeps waiting); the merge-only one always answers a simulated
stale `409`. Submissions are in `window.__harnessRequests`: they show presentation and transport only. Not a production
route and not a README capture.

The page also shows a mock of the host's chat composer (`mountHostComposer`, labelled `Host chat composer`): `Draft a
reply` puts its text there, where it can be edited; nothing sends it.
"""

from __future__ import annotations

DIRECT_GATES_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=direct-gates` (Plan, Promise and Merge-only decisions) =====
const DG_PLAN_WS = 'omnim-ai-factonio-export-ledger';
const DG_UNIT_WS = 'omnim-ai-factonio-greeting-rework';
const DG_REPO = 'omnim-ai-factonio';
const DG_HEX = (seed, n = 64) => Array.from({ length: n }, (_, i) => ((seed * (i + 3) + i * i) % 16).toString(16)).join('');
const DG_WHY = (label) => ({ name: 'why', label, type: 'multiline', required: true, max_length: 4000, initial: null });
const DG_VERSION = DG_HEX(7);
const DG_PLAN_WHERE = `omnim-ai/factonio, Workstream ${DG_PLAN_WS}: Define Card t_5c19ab20, run 412, version ${DG_VERSION}`;
const DG_EFFECTS = {
  approve: ['Approve plan', 'New Design and Build work may start from this exact plan. Design keeps its own approval.', 11],
  hold: ['Hold', 'New Design and Build work keeps waiting. This plan can still be approved later.', 12],
  'request-changes': ['Request changes', 'This exact plan can no longer be approved. It goes back to Define once with your feedback and the original request.', 13],
};
const dgPlanActions = (held) => Object.entries(DG_EFFECTS).map(([choice, [label, effect, seed]]) => v2Action({ kind: 'plan_decision', label,
  consequence_label: `${effect} Plan of ${DG_PLAN_WHERE}.`, endpoint: '/v2/plan-decision',
  pins: { repo: DG_REPO, workstream: DG_PLAN_WS, producer_card_id: 't_5c19ab20', run_id: 412, version: DG_VERSION, period: DG_HEX(5, 32), generation: held ? 1 : 0,
    terms_digest: DG_HEX(seed), choice },
  inputs: choice === 'request-changes' ? [DG_WHY('What should change')] : [],
  ...(held && choice === 'hold' ? { enabled: false, disabled_reason: 'This exact plan is already on hold.' } : {}) }));
const DG_PLAN_TITLE = 'Export the ledger as CSV';
const dgPlanItem = (held) => ({ ...railItem('plan_decision-5c19ab20d4e1f307', 'plan_decision', true, DG_PLAN_TITLE, { workstream: DG_PLAN_WS, card_id: 't_5c19ab20', ago: 12, repo: DG_REPO,
  sentence: 'A finished plan waits for your approval before new Design or Build work starts.',
  context: `${DG_PLAN_WHERE}. State: ${held ? 'on hold' : 'awaiting your approval'}. Excerpt of its goals: An owner downloads the filtered ledger as CSV from the Ledger tab. The file holds every row the filter matches.` }),
  reason: held ? 'Plan on hold: waits for your approval' : 'Plan waits for your approval', actions: dgPlanActions(held) });

const DG_CARD = 't_90b7e3c1';
const DG_PROMISE = DG_HEX(3);
const DG_ASK_TITLE = '[define] [amend] greeting: approach';
const DG_QUESTION = 'May the greeting name the person\u2019s team?';
const DG_APPROVE_PROMISE = v2Action({ kind: 'promise_approval', label: 'Approve promise change',
  consequence_label: `Lets only amendment Card ${DG_CARD} (Unit greeting of Workstream ${DG_UNIT_WS}, ${DG_REPO}, reason approach) hand off changed Goals or Non-goals. Original promise digest: ${DG_PROMISE}. It does not answer the question or resume the worker, and every other gate still applies.`,
  endpoint: '/v2/promise-approval', pins: { repo: DG_REPO, workstream: DG_UNIT_WS, unit: 'greeting', amendment_card_id: DG_CARD, reason: 'approach', promise_digest: DG_PROMISE, wait_digest: DG_HEX(9) },
  inputs: [DG_WHY('Why')] });
const dgAskItem = (approved) => ivItem('reply_blocked-90b7e3c1a5d2f846', DG_CARD, DG_ASK_TITLE, { workstream: DG_UNIT_WS, created_ms: ivAgo(8), sentence: IV_SENTENCE.decision, context: DG_QUESTION,
  actions: approved ? [] : [DG_APPROVE_PROMISE],
  intervention: ivBrief({ type: 'decision', provenance: 'structured', request_key: 'k90b7e3c1a5d2f8460b1c', headline: DG_QUESTION,
    why: 'The approved goals say the greeting names the person only.', responses: [ivGeneric(DG_CARD, DG_ASK_TITLE)] }) });

const DG_LIMIT_WHERE = `Request d_3fa1c07be294: Change github.com/omnim-ai/factonio#518, Workstream ${DG_UNIT_WS}, Unit greeting, continues Build t_7ad20e6f. Head ${DG_HEX(6, 40)}, target base ${DG_HEX(10, 40)}. 2 merge-only Builds so far; the cap is 2. Reason: The base and the Change edit the same lines.`;
const dgLimit = (choice, label, effect, seed) => v2Action({ kind: 'merge_only_limit', label, consequence_label: `${effect} ${DG_LIMIT_WHERE}`, endpoint: '/v2/merge-only-limit',
  pins: { repo: DG_REPO, workstream: DG_UNIT_WS, unit: 'greeting', request_id: 'd_3fa1c07be294', change_id: 518, source_card_id: 't_7ad20e6f', head_sha: DG_HEX(6, 40), base_sha: DG_HEX(10, 40),
    count_used: 2, cap: 2, terms_digest: DG_HEX(seed), choice }, inputs: [DG_WHY('Why')] });
const DG_LIMIT_ACTIONS = [dgLimit('grant', 'Grant one more', 'One more merge-only Build may start for exactly this request. The cap stays as it is.', 14), dgLimit('decline', 'Decline', 'No merge-only Build starts for this request.', 15)];
const DG_LIMIT_ITEM = { ...railItem('merge_only_limit-3fa1c07be294d805', 'merge_only_limit', true, 'One more merge-only Build for #518?', { workstream: DG_UNIT_WS, unit_key: 'pr:518', card_id: 't_7ad20e6f', ago: 4, repo: DG_REPO,
  sentence: 'A Change reached its merge-only Build cap; decide whether it may have one more.', context: DG_LIMIT_WHERE }), reason: 'Merge-only Build cap reached', actions: DG_LIMIT_ACTIONS };

const DG_TAXONOMY = { ...VERIFY_TAXONOMY, inbox_kinds: [...VERIFY_TAXONOMY.inbox_kinds, { code: 'plan_decision', label: 'Plan approval' }, { code: 'merge_only_limit', label: 'Merge-only limit' }] };
const DG_STATUS = { ...RAIL_STATUS, capabilities: [...RAIL_STATUS.capabilities, 'merge_only_limit', 'plan_decision', 'promise_approval'],
  decision_support: { ...V2_DECISION_SUPPORT, desktop: { ...V2_DECISION_SUPPORT.desktop, owner_input: false } } };
const DG_POSTS = { '/v2/plan-decision': 'plan', '/v2/promise-approval': 'promise', '/v2/merge-only-limit': 'limit' };
/** `?scene=direct-gates` (`page`: `sidebar` or `dashboard`): its `__fcV2Scene` answer, stored rail choices and the
 * Inspector route of the Plan; else undefined. */
export function directGatesScene(scene, page = 'sidebar') {
  if (scene !== 'direct-gates') return undefined;
  const state = { plan: 'awaiting', approved: false };
  const post = (gate) => {
    if (gate === 'limit') return Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'The Change or its base moved since it was shown; nothing was recorded. Review it again.' } } });
    const body = (window.__harnessRequests ?? []).at(-1)?.body ?? {};
    const done = (id, workstream, message, extra = {}) => ({ ok: true, decision_id: id, workstream, replayed: false, message, ...extra });
    if (gate === 'promise') {
      state.approved = true;
      return done('d_90b7e3c1a5d2', DG_UNIT_WS, 'Decision recorded. The Card\u2019s question is still open: answer it so the worker can continue.');
    }
    state.plan = body.choice === 'hold' ? 'held' : 'settled';
    return done('d_5c19ab20d4e1', DG_PLAN_WS, 'Decision recorded.', body.choice === 'request-changes' ? { delivery: 'delivered', revision_card_id: 't_5c19ab21' } : {});
  };
  const current = () => {
    const plan = state.plan === 'settled' ? [] : [dgPlanItem(state.plan === 'held')];
    const items = [...plan, dgAskItem(state.approved), DG_LIMIT_ITEM];
    const need = (i) => ({ item_id: i.id, kind: i.kind });
    const needs = (list) => list.map(i => ({ ...need(i), title: i.title, unit_key: i.unit_key }));
    const planWs = railWs(DG_PLAN_WS, DG_PLAN_TITLE, plan.length ? 'needs_you' : 'waiting', [], { framing: { define: 'done', design: 'skipped' }, planned_units: null, needs_you_count: plan.length, needs: needs(plan), framing_need: plan.length ? need(plan[0]) : null });
    const unit = { ...railUnit('pr:518', 'Greet people by name', 'attention', ['pass', 'pass', 'pass', 'fail'], { change: { forge: 'github', change_id: 518, url: 'https://github.com/omnim-ai/factonio/pull/518', head_sha: DG_HEX(6, 40), state: 'open', merged_ms: null } }), need: need(DG_LIMIT_ITEM) };
    const unitWs = railWs(DG_UNIT_WS, 'Rework the greeting', 'needs_you', [unit], { needs_you_count: 2, needs: needs(items.slice(-2)), framing_need: need(items.at(-2)) });
    return { items, wss: [planWs, unitWs], details: {
      [`/v2/workstreams/${DG_PLAN_WS}`]: railDetail(planWs, {}, { actions: plan.flatMap(i => i.actions) }),
      [`/v2/workstreams/${DG_UNIT_WS}`]: railDetail(unitWs, { 'pr:518': { served: { actions: DG_LIMIT_ACTIONS } } }, { actions: items.at(-2).actions }) } };
  };
  const answer = (route, query = '') => {
    if (Object.hasOwn(DG_POSTS, route)) return post(DG_POSTS[route]);
    const { items, wss, details } = current();
    if (route === '/status') return { ...DG_STATUS, attention: railInbox('global', items).summary };
    const item = items.find(i => route === `/v2/inbox/${i.id}`);
    if (item !== undefined) return ivDetail(item, item.kind === 'reply_blocked' ? { message: ivMessage(DG_QUESTION, 8) } : {});
    return sceneRoute(route, query, { list: scope => railList(scope, wss), details, inbox: scope => railInbox(scope, items), taxonomy: DG_TAXONOMY });
  };
  return { answer, page, href: '?tab=work', stored: { 'rail.disclosure': [], 'rail.filter': 'all' } };
}
/** `?scene=direct-gates` only: an editable stand-in for the host's chat composer above the status bar, filled by the SDK
 * shim's `host.composer`. Like the host's, `insertText` keeps what is already typed. */
export function mountHostComposer(scene) {
  if (scene !== 'direct-gates') return;
  const row = document.createElement('label');
  row.style.cssText = 'display:flex;gap:8px;align-items:center;flex:none;padding:6px 12px;font-size:12px;color:var(--ui-text-secondary);border-top:1px solid var(--ui-stroke-tertiary)';
  const box = document.createElement('textarea');
  box.rows = 3;
  box.setAttribute('aria-label', 'Host chat composer');
  box.style.cssText = 'flex:1;resize:vertical;font:inherit;padding:6px;color:var(--ui-text-primary);background:var(--ui-bg-elevated);border:1px solid var(--ui-stroke-primary);border-radius:6px';
  row.append('Host chat composer (mock)', box);
  document.querySelector('.hd-statusbar').before(row);
  window.__fcHostComposer = { insertText: (text) => { box.value = box.value ? `${box.value}\n\n${text}` : text; }, setDraft: (text) => { box.value = text; }, focus: () => box.focus() };
}
/** `[direct-gates <path>, [model, payload]]` of every read (validated like `V2_SCHEMAS`). */
export const directGatesSceneFixtures = () => {
  const { answer } = directGatesScene('direct-gates');
  const items = answer('/v2/inbox', 'scope=session').items;
  return [['/status', '', 'StatusResponse'], ['/v2/meta/taxonomy', '', 'TaxonomyResponse'], ['/v2/inbox', 'scope=session', 'InboxResponse'], ['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'],
    [`/v2/workstreams/${DG_PLAN_WS}`, '', 'WorkstreamDetailResponse'], [`/v2/workstreams/${DG_UNIT_WS}`, '', 'WorkstreamDetailResponse'],
    ...items.map(i => [`/v2/inbox/${i.id}`, '', 'InterventionDetailResponse'])]
    .map(([route, query, model]) => [`direct-gates ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
};
"""
