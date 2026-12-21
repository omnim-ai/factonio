"""README capture harness: the dashboard Work tab's Unit dependencies scenes (`dashboard.html?scene=dependencies*`).

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). Each scene serves two Workstreams: one
with Unit dependencies and an ordinary one beside it, and lands on the first one selected in the Inspector.

- `dependencies`: a served `dependency_plan` whose order differs from the served Unit order: a matched root, a Queued
  child waiting on its parent's Build (`upstream_unit`), a Queued Unit whose Verify has not started, an unspawned node
  and a follow-up outside the plan.
- `dependencies-no-plan`: the same Units and reasons with `dependency_plan: null` (today's list plus reason lines).
- `dependencies-stress`: twelve nodes with long titles and a one-character one (`A`, Change `#3`), several parents,
  Units waiting on two Units and a node that depends on an unspawned one.
- `dependencies-legacy`: the `dependencies` Units from a backend before both fields (neither is served).
- Opt-in `&stack=1` (never a default scene): Insights 3's `stack_parent` reason, stacked on open #568 of
  omnim-ai/factonio (Insights 2, served here); Insights 2, stacked on #567 outside this Workstream, keeps the ordinary reason.

Not a production route and not a README capture.
"""

from __future__ import annotations

import json

WORK_DEPS_SCENES = ("dependencies", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy")

WORK_DEPS_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=dependencies*` (dashboard Work tab Unit dependencies) =====
const WD_WS = 'omnim-ai-factonio-insights-performance-plots';
const WD_HOUSE = 'omnim-ai-factonio-repository-housekeeping';
const WD_SENTENCES = { one: 'Waiting for this Unit to finish its Build:', many: 'Waiting for these Units to finish their Build:',
  verify_not_started: "Its Build passed. Verify hasn't started yet.", unknown: "We don't know why this Unit is queued." };
/** A served queue reason: `upstream_unit` when `on` names Units, else the kind's literal sentence. */
const wdReason = (kind, on = []) => ({ kind, on,
  sentence: kind === 'upstream_unit' ? WD_SENTENCES[on.length > 1 ? 'many' : 'one'] : WD_SENTENCES[kind] });
const wdChange = (key, merged) => ({ forge: 'github', change_id: Number(key.split(':')[1]), url: `https://github.com/omnim-ai/factonio/pull/${key.split(':')[1]}`,
  head_sha: V2_HEAD, state: merged ? 'merged' : 'open', merged_ms: merged ? V2_NOW - 86400000 : null });
const WD_SPINES = { merged: ['pass', 'pass', 'pass', 'pass'], running: ['running', 'pending', 'pending', 'pending'], queued: ['pass', 'pending', 'pending', 'pending'] };
/** A served unit: merged, running (Building) or queued (Queued, with its reason). */
const wdUnit = (key, title, state, reason = null) => railUnit(key, title, state, WD_SPINES[state],
  { change: wdChange(key, state === 'merged'), queue_reason: reason, ...(state === 'running' ? { badge: 'Building', live: 240 } : {}) });
const wdNode = (number, title, unit_key, depends_on = []) => ({ number, title, unit_key, depends_on });

const WD_UNITS = [
  wdUnit('pr:570', 'Insights 4: performance plots in Insights', 'running'),
  wdUnit('pr:571', 'Insights 3: performance detail API', 'queued', wdReason('upstream_unit', ['pr:568'])),
  wdUnit('pr:569', 'Insights follow-up: one duplicate-JSON-key helper', 'merged'),
  wdUnit('pr:568', 'Insights 2: performance summary API', 'queued', wdReason('verify_not_started')),
  wdUnit('pr:556', 'Insights 1: worker observation', 'merged'),
];
const WD_PLAN = { nodes: [wdNode(1, 'Insights 1: worker observation', 'pr:556'), wdNode(2, 'Insights 2: performance summary API', 'pr:568', [1]),
  wdNode(3, 'Insights 3: performance detail API', 'pr:571', [2]), wdNode(4, 'Insights 4: performance plots in Insights', 'pr:570', [2]),
  wdNode(5, 'Performance inspector', null, [3, 4])], outside_unit_keys: ['pr:569'] };

const WD_LONG = ' so the owner can read the whole title wrapping across several lines without any clipping at narrow widths';
const WD_STRESS_UNITS = [
  wdUnit('pr:612', `Unit 9: retention export${WD_LONG}`, 'queued', wdReason('upstream_unit', ['pr:607', 'pr:608'])),
  wdUnit('pr:611', 'Follow-up: tidy the export headers', 'queued', wdReason('unknown')),
  wdUnit('pr:610', `Unit 8: billing hooks${WD_LONG}`, 'queued', wdReason('upstream_unit', ['pr:606'])),
  wdUnit('pr:609', 'Unit 7: audit rows', 'running'),
  wdUnit('pr:608', `Unit 6: search index${WD_LONG}`, 'queued', wdReason('verify_not_started')),
  wdUnit('pr:607', 'Unit 5: rate limits', 'running'),
  wdUnit('pr:606', 'Unit 4: webhook signatures', 'queued', wdReason('verify_not_started')),
  wdUnit('pr:605', 'Follow-up: one flaky test', 'merged'),
  wdUnit('pr:604', 'Unit 3: storage layer', 'merged'),
  wdUnit('pr:3', 'A', 'merged'),
  wdUnit('pr:602', `Unit 1: foundations${WD_LONG}`, 'merged'),
];
const WD_STRESS_PLAN = { nodes: [
  wdNode(1, `Unit 1: foundations${WD_LONG}`, 'pr:602'), wdNode(2, 'A', 'pr:3', [1]), wdNode(3, 'Unit 3: storage layer', 'pr:604', [1, 2]),
  wdNode(4, 'Unit 4: webhook signatures', 'pr:606', [2]), wdNode(5, 'Unit 5: rate limits', 'pr:607', [3]), wdNode(6, `Unit 6: search index${WD_LONG}`, 'pr:608', [3, 4]),
  wdNode(7, 'Unit 7: audit rows', 'pr:609', [2, 3]), wdNode(8, `Unit 8: billing hooks${WD_LONG}`, 'pr:610', [4]),
  wdNode(9, `Unit 9: retention export${WD_LONG}`, 'pr:612', [5, 6, 7]), wdNode(10, 'Admin console', null, [8, 9]),
  wdNode(11, 'Usage reports for the owner across every repository and chat', null, [10, 1, 6]), wdNode(12, 'Launch checklist', null, [10, 11, 3, 4, 5, 6, 7, 8, 9]),
], outside_unit_keys: ['pr:611', 'pr:605'] };

const WD_HOUSE_WS = railWs(WD_HOUSE, 'Repository housekeeping', 'in_progress', [
  wdUnit('pr:581', 'Refresh the contributor guide', 'merged'), wdUnit('pr:582', 'Update the licence year', 'running'), wdUnit('pr:579', 'Archive old examples', 'merged'),
], { framing: { define: 'done', design: 'skipped' }, dependency_plan: null });
/** A served `stack_parent` reason: stacked on Change `n` of omnim-ai/factonio, its Unit `unitKey` here. */
const wdStacked = (n, unitKey) => ({ kind: 'stack_parent', sentence: `Its Build passed. It's stacked on #${n}, which hasn't landed yet.`, on: [],
  parent: { ref: `#${n}`, url: `https://github.com/omnim-ai/factonio/pull/${n}`, unit_key: unitKey } });
const WD_STACKED = { 'pr:571': wdStacked(568, 'pr:568') };  // #568's own parent #567 is outside this Workstream
/** A unit or Workstream as a backend before Unit dependencies serves it: neither field. */
const wdLegacy = ({ dependency_plan: _plan, queue_reason: _reason, ...rest }) => (Array.isArray(rest.units) ? { ...rest, units: rest.units.map(wdLegacy) } : rest);

export const WORK_DEPS_SCENES = __SCENES__;
/** `?scene=dependencies*` on the dashboard: `{answer, ws}` (its `__fcV2Scene` and the Workstream to select), else undefined. */
export function workDepsScene(scene, stack = false) {
  if (!WORK_DEPS_SCENES.includes(scene)) return undefined;
  const stress = scene === 'dependencies-stress';
  const units = stress ? WD_STRESS_UNITS : stack ? WD_UNITS.map(u => (Object.hasOwn(WD_STACKED, u.key) ? { ...u, queue_reason: WD_STACKED[u.key] } : u)) : WD_UNITS;
  const main = railWs(WD_WS, stress ? 'Twelve-Unit platform rollout' : 'Insights performance plots', 'in_progress', units,
    { framing: { define: 'done', design: 'skipped' }, planned_units: stress ? 12 : 5, dependency_plan: scene === 'dependencies-no-plan' ? null : stress ? WD_STRESS_PLAN : WD_PLAN });
  const list = railList('global', [main, WD_HOUSE_WS].map(w => (scene === 'dependencies-legacy' ? wdLegacy(w) : w)));
  const details = Object.fromEntries(list.workstreams.map(w => [`/v2/workstreams/${w.workstream}`, railDetail(w)]));
  const answer = (route, query = '') => sceneRoute(route, query, { list: () => list, details });
  return { answer, ws: WD_WS };
}
/** `[work:<scene> <path>, [model, payload]]` for every scene read (validated like `V2_SCHEMAS`); the `work:` prefix
 * keeps them apart from the sidebar's same-named dependency scenes. */
export const workDepsSceneFixtures = (stacks = [false]) => WORK_DEPS_SCENES.flatMap(scene => stacks.flatMap(stack => {
  const { answer } = workDepsScene(scene, stack);
  return [['/v2/workstreams', 'WorkstreamListResponse'], [`/v2/workstreams/${WD_WS}`, 'WorkstreamDetailResponse'], [`/v2/workstreams/${WD_HOUSE}`, 'WorkstreamDetailResponse']]
    .map(([route, model]) => [`work:${scene}${stack ? '&stack=1' : ''} ${route}`, [model, servedPayload(answer(route, 'scope=global'))]]);
}));
/** The opt-in `&stack=1` variants of `workDepsSceneFixtures`. */
export const workDepsStackFixtures = () => workDepsSceneFixtures([true]);
""".replace("__SCENES__", json.dumps(WORK_DEPS_SCENES))
