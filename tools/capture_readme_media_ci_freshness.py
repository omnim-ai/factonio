"""README capture harness: the `?scene=ci-freshness` CI freshness replay on the sidebar and the dashboard Inspector.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). One Workstream (`ws-ci`) with one open
remote Unit (`pr:7`, expanded in the rail) whose CI is freshly pending when the page loads. Only a due scoped
`POST /v2/refresh {"workstream": "ws-ci"}` advances it: the first yields an unavailable observation, the next passing
CI; elapsed time alone, an undue or unscoped request change nothing. Both panes serve #7's pinned manual **Refresh gate**
action (`refresh_gate`, Merge Gate stage); its `POST /changes/acme-runner/7/refresh-gate` answers like the real route
(`{ok, snapshot, head_sha_matches}`) after `CF_MANUAL_MS` of browser time, re-reads nothing and changes no observation,
so its keyboard path and outstanding state can be exercised. Advance browser time and read `window.__harnessRequests`
to replay the schedule. Not a production route and not a README capture.
"""

from __future__ import annotations

CI_FRESHNESS_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=ci-freshness` (CI snapshot freshness in the rail and the Inspector) =====
const CF_WS = 'ws-ci';
const CF_HEAD = '5f4de5953a1c7e2b9d0f4a6c8e1b3d5f7a9c0e2b';
const CF_CHANGE = { forge: 'github', change_id: 7, url: 'https://github.com/acme/runner/pull/7', head_sha: CF_HEAD, state: 'open', merged_ms: null };
const CF_CHECK = 'Linux tests \u00b7 shard 5';
/** The served manual action (`projections.actions.refresh_gate_action` of #7, pinned to its head) and its local answer. */
const CF_REFRESH_PATH = '/changes/acme-runner/7/refresh-gate';
const CF_REFRESH = v2Action({ kind: 'refresh_gate', label: 'Refresh gate', consequence_label: 'Re-reads the CI and review state of change 7 from the forge.',
  endpoint: CF_REFRESH_PATH, pins: { expected_head_sha: CF_HEAD, workstream: CF_WS }, confirmation: 'none' });
export const CF_MANUAL_MS = 1500;
/** The served observations in order: pending at load, a failed forge read at `at`, then passing CI at `at`. */
const cfPhase = (n, at) => [
  { freshness: { state: 'fresh', last_ok_ms: V2_NOW, refresh_at_ms: V2_NOW + 25000 }, unit: 'gate_wait', gate: 'running', merge: 'checking', badge: 'Checking',
    cell: ['info', 'Running'], checks: [railCheck('ci', CF_CHECK, 'running', null)], line: 'Waiting on CI \u00b7 CI 0/1' },
  { freshness: { state: 'unavailable', last_ok_ms: V2_NOW, refresh_at_ms: at + 25000 }, unit: 'attention', gate: 'pending', merge: 'checking', badge: 'Checking',
    cell: ['warn', null], checks: [], line: 'CI unavailable' },
  { freshness: { state: 'fresh', last_ok_ms: at, refresh_at_ms: at + 180000 }, unit: 'done', gate: 'pending', merge: 'held', badge: 'Held',
    cell: ['ok', 'Passed'], checks: [railCheck('ci', CF_CHECK, 'pass', 41)], line: 'Waiting on reviews' },
][n];
/** The Unit summary of one served observation. */
const cfUnit = (p) => ({ ...railUnit('pr:7', 'Cache build dependencies', p.unit, ['pass', 'pass', 'pass', p.gate], { change: CF_CHANGE, status_line: p.line }),
  badge: p.badge, tone: p.badge === 'Held' ? 'warn' : 'info', merge_state: p.merge, featured_stage: 'merge_gate', activity: p.unit === 'attention' ? 'attention' : 'running',
  retry_summary: null, queue_reason: null, ci_freshness: p.freshness });
/** `?scene=ci-freshness` (`page`: `sidebar` or `dashboard`): its `__fcV2Scene` answer, the stored rail choices (the Unit
 * expanded) and the Inspector route; else undefined. */
export function ciFreshnessScene(scene, page = 'sidebar') {
  if (scene !== 'ci-freshness') return undefined;
  let step = 0;
  let observed = V2_NOW;
  let phase = cfPhase(0, observed);
  const ws = () => railWs(CF_WS, 'CI snapshot freshness', 'in_progress', [cfUnit(phase)], { repo: 'acme/runner' });
  const detail = () => railDetail(ws(), { 'pr:7': { served: { checks: phase.checks, merge_gate: { state: phase.gate, method: 'squash', head_sha: CF_HEAD,
    snapshot_ms: observed, stale: false, ready_to_land: false, observed_head_sha: CF_HEAD,
    cells: [{ key: 'ci', label: 'CI', state: phase.cell[0], value: phase.cell[1] }, { key: 'reviews', label: 'Reviews', state: 'warn', value: 'Pending' },
      { key: 'branch', label: 'Branch', state: 'ok', value: 'Up to date' }] }, actions: [CF_REFRESH], specialist_review: null } } });
  const answer = (route, query = '') => {
    if (route === '/v2/refresh') {
      // Only a due request scoped to this Workstream advances the observation (the log already holds this call).
      const body = (window.__harnessRequests ?? []).at(-1)?.body;
      const due = body?.workstream === CF_WS && step < 2 && Date.now() >= phase.freshness.refresh_at_ms;
      if (due) {
        observed = Date.now();
        phase = cfPhase(++step, observed);
      }
      return { summaries_kicked: false, gate_refresh_kicked: due };
    }
    if (route === CF_REFRESH_PATH) {
      // The manual action's local answer: outstanding for `CF_MANUAL_MS`, then the real route's success shape.
      const snapshot = { ok: true, repo: 'acme/runner', change_id: 7, head_sha: CF_HEAD, checked_at: new Date(observed).toISOString() };
      return new Promise(resolve => setTimeout(() => resolve({ ok: true, snapshot, head_sha_matches: true }), CF_MANUAL_MS));
    }
    return sceneRoute(route, query, { list: (scope) => railList(scope, [ws()]), details: { [`/v2/workstreams/${CF_WS}`]: detail() }, inbox: (scope) => railInbox(scope, []) });
  };
  return { answer, page, href: `?tab=work&ws=${CF_WS}&unit=${encodeURIComponent('pr:7')}&stage=merge_gate`, stored: { 'rail.disclosure': [], 'rail.filter': 'all' } };
}
/** `[ci-freshness <path>, [model, payload]]` of the scene's first reads (validated like `V2_SCHEMAS`). */
export const ciFreshnessSceneFixtures = () => {
  const { answer } = ciFreshnessScene('ci-freshness');
  return [['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'], [`/v2/workstreams/${CF_WS}`, '', 'WorkstreamDetailResponse'], ['/v2/refresh', '', 'V2RefreshResponse']]
    .map(([route, query, model]) => [`ci-freshness ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
};
"""
