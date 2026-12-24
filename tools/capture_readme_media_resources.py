"""README capture harness: the host resource pools (`GET` / `PUT /v2/resources`) of the dashboard, and its
`?scene=resources-<name>` scenes.

Appended to `/__harness/mock-data.js`. Every page load has its own in-page pool list: a preview answers like the server
and a confirmation changes only that list, so nothing is stored and no permission or real host is involved. Open
`dashboard.html?tab=resources` or `?tab=settings&section=policy` with:

- `resources-live`: mixed usage (a held and a queued pool, two equal holders, a waiter that is ready, an idle pool);
- `resources-stale`: the first read answers, every later one fails until a `Retry` control is pressed;
- `resources-legacy`: an older server without either resource capability or route;
- `resources-editor`: two idle pools to edit, review and confirm;
- `resources-policy-error`: `resources-editor` whose `GET /v2/policy` fails after a preview (on `Re-check`, or by itself
  about `POLICY_EVENT_MS` later through the change feed) until a `Retry` control is pressed.

Every request is listed in `window.__harnessRequests`. Not a production route.
"""

from __future__ import annotations

import json

RESOURCES_SCENES = ("live", "stale", "legacy", "editor", "policy-error")
POLICY_EVENT_MS = 4000

RESOURCES_SCENES_JS = f"\nconst RES_SCENES = {json.dumps([f'resources-{s}' for s in RESOURCES_SCENES])};\nconst RES_POLICY_EVENT_MS = {POLICY_EVENT_MS};" + r"""
// ===== v2 fixtures: host resource pools, `?scene=resources-<name>` =====
const RES_NAME_HINT = '1 to 48 characters: a lowercase letter, then lowercase letters, digits or underscores.';
const RES_CAPACITY_HINT = 'A whole number of slots from 1 to 4096.';
const RES_CAPS = ['v2_resources', 'v2_resources_write'];
const RES_CODES = { 404: 'not_found', 409: 'conflict', 422: 'invalid_request', 503: 'store_unavailable' };
const resReject = (status, message) => Promise.reject({ status, body: { detail: { code: RES_CODES[status], message } } });
const resPool = (name, capacity, holders = [], waiting = []) => ({ name, capacity, in_use: holders.reduce((a, b) => a + b, 0),
  holders: holders.map(slots => ({ slots })), waiting: waiting.map(([slots, reason]) => ({ slots, reason })) });
const RES_LIVE = [resPool('browser', 4, [2], [[3, 'capacity'], [1, 'fifo']]), resPool('gpu', 2, [1, 1]), resPool('linux', 8, [], [[2, 'ready']]), resPool('macos', 1)];
const RES_IDLE = [resPool('browser', 4), resPool('gpu', 2)];
const resLimits = (pools) => pools.map(({ name, capacity }) => ({ name, capacity })).sort((a, b) => (a.name < b.name ? -1 : 1));
const resRevision = (pools) => `r:${resLimits(pools).map(p => `${p.name}=${p.capacity}`).join(',')}`;
/** Why the demo server refuses `rows` (`[status, message]`), else null: the server's own words for the same input. */
function resRefusal(pools, body) {
  const seen = new Set();
  for (const [i, { name, capacity }] of body.resources.entries()) {
    if (!/^[a-z][a-z0-9_]{0,47}$/u.test(name)) return [422, `resources[${i}].name is invalid. ${RES_NAME_HINT}`];
    if (seen.has(name)) return [422, `resources[${i}].name repeats an earlier row. Each pool needs its own name.`];
    if (!Number.isInteger(capacity) || capacity < 1 || capacity > 4096) return [422, `resources[${i}].capacity is invalid. ${RES_CAPACITY_HINT}`];
    seen.add(name);
  }
  if (body.revision !== resRevision(pools)) return [409, 'The host pools changed since they were read. Reload them and review the replacement again.'];
  if (body.confirmed && body.preview !== `p:${resRevision(body.resources)}`) return [409, 'This preview does not match the replacement or is no longer valid. Review the replacement again.'];
  const busy = pools.find(p => p.holders.length + p.waiting.length > 0 && (body.resources.find(r => r.name === p.name)?.capacity ?? 0) < p.capacity);
  return busy ? [409, `Pool ${busy.name} has active or waiting requests. Wait for them to finish before lowering or removing it.`] : null;
}
/** One page's pools: `read()` answers the GET, `write(body)` the PUT (a confirmation changes this list only). */
function resHost(pools) {
  const read = () => ({ revision: resRevision(pools), can_edit: true, name_hint: RES_NAME_HINT, capacity_hint: RES_CAPACITY_HINT, resources: pools });
  const write = (body) => new Promise(resolve => setTimeout(resolve, 200)).then(() => {
    const refused = resRefusal(pools, body);
    if (refused) return resReject(...refused);
    const resources = resLimits(body.resources);
    if (!body.confirmed) return { confirmed: false, revision: body.revision, resources, preview: `p:${resRevision(resources)}` };
    pools = resources.map(r => ({ ...resPool(r.name, r.capacity), ...pools.find(p => p.name === r.name), capacity: r.capacity }));
    return { confirmed: true, revision: resRevision(pools), resources, preview: null };
  });
  return { read, write };
}
/** The body of the PUT being answered (`bootPlugin` logs each request before its answer), else undefined for a read. */
const resWrite = () => {
  const last = (globalThis.__harnessRequests ?? []).at(-1);
  return last?.path === '/v2/resources' && last.method === 'PUT' ? last.body : undefined;
};
const resAnswer = (host) => {
  const body = resWrite();
  return body === undefined ? host.read() : host.write(body);
};
const RES_DEFAULT = resHost(RES_LIVE);
export const v2Resources = () => resAnswer(RES_DEFAULT);
/** `run` on every press of a `Retry` control, before the plugin handles it. */
const onRetryPress = (run) => globalThis.document?.addEventListener?.('click', e => { if (e.target.closest?.('[data-action="retry"]')) run(); }, true);

function resStale() {
  const host = resHost(RES_LIVE);
  let reads = 0, retried = false;
  onRetryPress(() => { retried = true; });
  return (route) => {
    if (route !== '/v2/resources') return undefined;
    if (resWrite() !== undefined) return resAnswer(host);
    return reads++ === 0 || retried ? host.read() : resReject(503, 'The host pools cannot be read: the resource store is unavailable.');
  };
}
function resPolicyError() {
  const host = resHost(RES_IDLE);
  let failing = false, retried = false, moved = () => {};
  const event = new Promise(resolve => { moved = resolve; });
  onRetryPress(() => { failing = false; retried = true; });
  return (route, query = '') => {
    if (route === '/v2/policy') return failing ? resReject(503, 'The factory policy cannot be read.') : undefined;
    if (route === '/v2/events' && query.includes('since=c1')) return event;
    if (route !== '/v2/resources') return undefined;
    const body = resWrite();
    if (body?.confirmed !== false || retried) return resAnswer(host);
    return host.write(body).then(preview => {
      failing = true;
      setTimeout(() => moved({ cursor: 'c2', reset: false, events: [{ seq: 1, entity: 'policy', id: '*', version: '2' }] }), RES_POLICY_EVENT_MS);
      return preview;
    });
  };
}
/** The `__fcV2Scene` answer of `?scene=resources-<name>` (fresh per page load); undefined for any other scene. */
export function resourcesScene(scene) {
  if (!RES_SCENES.includes(scene)) return undefined;
  if (scene === 'resources-stale') return resStale();
  if (scene === 'resources-policy-error') return resPolicyError();
  if (scene === 'resources-legacy') return (route) => {
    if (route === '/status') return { ...V2_STATUS, capabilities: V2_CAPABILITIES.filter(c => !RES_CAPS.includes(c)) };
    return route === '/v2/resources' ? resReject(404, 'Not Found') : undefined;
  };
  const host = resHost(scene === 'resources-live' ? RES_LIVE : RES_IDLE);
  return (route) => (route === '/v2/resources' ? resAnswer(host) : undefined);
}
/** `[<scene> <path>, [model, payload]]` of every served scene read (validated like `V2_SCHEMAS`). */
export const resourcesSceneFixtures = () => RES_SCENES.map(s => (s === 'resources-legacy'
  ? [`${s} /status`, ['StatusResponse', resourcesScene(s)('/status')]] : [`${s} /v2/resources`, ['ResourcesResponse', resourcesScene(s)('/v2/resources')]]));
"""
