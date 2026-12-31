"""QA sidebar: two separate review questions on one Unit. Slow writes and reads make the progress and
receipt observable. `&refuse=1` refuses the answer without changing the question. No real decisions.
"""

from __future__ import annotations

SIGN_SCENE_JS = r"""
const SG_WS = 'ws-sign';
const SG_UNIT = 'pr:418';
const SG_HEAD = '7be31c94d2a05f6e8b1c3d7a9f042e6b58c1d0a3';
export const SIGN_WRITE_MS = 1500;
export const SIGN_READ_MS = 2500;
const SG_REFUSAL = 'Change #418 moved to a new head while you were reviewing. Nothing was recorded.';
const SG_ITEMS = [
  reviewQuestion('0418', { workstream: SG_WS, unit_key: SG_UNIT, repo: 'acme/accounts', card_id: 't_418c', ago: 12 },
    'Accept the AI review for 7be31c94 into main despite the findings?', 'AI review rejected: Code Check',
    'Round 2\nCode Check · Rejected: Reset links expire after 15 minutes; the specification says 60.\nBehavior Check · Inconclusive: No mail server was available to open a delivered link.'),
  reviewQuestion('0419', { workstream: SG_WS, unit_key: SG_UNIT, repo: 'acme/accounts', card_id: 't_418s', ago: 9 },
    'Accept the required specialist reviews for 7be31c94 into main despite the findings?', 'Specialist rejection · Security, SDK compatibility',
    'Round 1\nSDK compatibility · Rejected: resetToken() no longer returns the expiry that version 3 clients read.\nSecurity · Rejected: A used reset token stays valid until it expires.'),
];
export function signScene(scene, refuse = false) {
  if (scene !== 'sign') return undefined;
  const saved = new Map();
  let settled = 0;
  const routes = new Map(SG_ITEMS.map(item => [item.actions[0].pins.question, questionRoutes(item, answer => saved.set(item.id, answer))]));
  const items = () => SG_ITEMS.filter(item => !saved.has(item.id));
  const ws = () => {
    const open = items();
    const unit = railUnit(SG_UNIT, 'Password reset', open.length > 0 ? 'attention' : 'gate_wait', ['pass', 'pass', 'fail', 'pending'],
      { change: { forge: 'github', change_id: 418, url: 'https://github.com/acme/accounts/pull/418', head_sha: SG_HEAD, state: 'open' },
        activity: open.length ? 'needs_you' : 'waiting', status_line: 'Rejected', need: open[0] ? { item_id: open[0].id, kind: open[0].kind } : null });
    return railWs(SG_WS, 'Account recovery', open.length > 0 ? 'needs_you' : 'in_progress', [unit], { repo: 'acme/accounts', needs_you_count: open.length,
      needs: open.map(i => ({ item_id: i.id, kind: i.kind, title: i.title, unit_key: SG_UNIT })) });
  };
  const read = (route, query) => {
    if (route.startsWith('/v2/questions/')) return routes.get(route.split('/').at(-1))?.(route);
    const inbox = railInbox('session', items());
    if (route === '/status') return { ...RAIL_STATUS, capabilities: [...RAIL_STATUS.capabilities, 'v2_question', 'decide'], attention: { ...V2_ATTENTION, need_you_count: inbox.summary.need_you_count, running_count: 0, preview: inbox.summary.preview } };
    return sceneRoute(route, query, { list: rescoped(railList('session', [ws()])), inbox: rescoped(inbox),
      details: { [`/v2/workstreams/${SG_WS}`]: railDetail(ws(), { [SG_UNIT]: { served: { checks: RAIL_MECH_PASS } } }),
        ...Object.fromEntries(items().map(i => [`/v2/inbox/${i.id}`, ivDetail(servedItem(i))])) } });
  };
  const answer = (route, query = '') => {
    if (route === '/v2/decide') {
      const body = window.__harnessRequests.at(-1).body;
      const response = refuse ? null : routes.get(body.question)?.(route);
      return new Promise((resolve, reject) => setTimeout(() => {
        if (!response) return reject({ status: 409, body: { detail: { code: 'conflict', message: SG_REFUSAL } } });
        settled = Date.now() + SIGN_READ_MS;
        resolve(response);
      }, SIGN_WRITE_MS));
    }
    const now = read(route, query);
    const wait = settled - Date.now();
    return now === undefined || wait <= 0 ? now : new Promise(resolve => setTimeout(() => resolve(servedPayload(now)), wait));
  };
  return { answer, stored: { 'rail.disclosure': [], 'rail.filter': 'all' } };
}
export const signSceneFixtures = () => {
  const { answer } = signScene('sign');
  return [['/status', '', 'StatusResponse'], ['/v2/inbox', 'scope=session', 'InboxResponse'], ['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'], [`/v2/workstreams/${SG_WS}`, '', 'WorkstreamDetailResponse'],
    ...SG_ITEMS.map(item => [`/v2/questions/${item.actions[0].pins.question}`, '', 'InboxItemV2'])]
    .map(([route, query, model]) => [`sign ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
};
"""
