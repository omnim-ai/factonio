"""README capture harness: the `?scene=dependencies*` scenes of the served Unit dependencies and Queued reasons.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers). `dependencies`: one Workstream whose
served Unit order differs from its plan order, with a Queued Unit waiting on another Unit, a Queued Unit whose Build
passed, a matched root, an unspawned node and a Unit outside the plan, beside a Workstream with neither addition.
`dependencies-open` starts its sidebar disclosure open; `dependencies-no-plan` serves Queued reasons with a null plan;
`dependencies-stress` thirteen nodes with long titles, a one-character title (`A`: its link still 24 by 24 px), several
parents and a reference to a planned node; `dependencies-ids` Queued cards with a reason and Change numbers `#1`, `#12`
and `#12345`, with a plan and without one;
`dependencies-legacy` the `dependencies` data with both additions omitted (an older backend). Opt-in `&stack=1` on
`dependencies*` (never a default scene): Insights 4 stacked on open #568 (Insights 2, served here) and Insights 2 stacked
on #567 outside this Workstream, both `stack_parent` reasons in omnim-ai/factonio. Every list and detail
payload validates against `dashboard/schemas.py` (`tests/test_desktop_plugin.py`). Not a production route.
"""

from __future__ import annotations

DEPENDENCIES_SCENES = ("dependencies", "dependencies-open", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy", "dependencies-ids")

DEPENDENCIES_SCENE_JS = r"""
// ===== v2 fixtures: `?scene=dependencies*` (Unit dependencies and Queued reasons) =====
const DW_INSIGHTS = 'omnim-ai-factonio-insights-performance-plots';
const DW_HOUSE = 'omnim-ai-factonio-repository-housekeeping';
const DW_SITE = 'omnim-ai-factonio-production-site-launch';
const DW_SOLO = 'omnim-ai-factonio-retry-failed-uploads';
const DEP_WAIT = ['Waiting for this Unit to finish its Build:', 'Waiting for these Units to finish their Build:'];
const depWaits = (...on) => ({ kind: 'upstream_unit', sentence: DEP_WAIT[on.length > 1 ? 1 : 0], on });
const DEP_VERIFY = { kind: 'verify_not_started', sentence: "Its Build passed. Verify hasn't started yet.", on: [] };
const DEP_UNKNOWN = { kind: 'unknown', sentence: "We don't know why this Unit is queued.", on: [] };
const depChange = (n, merged = null) => ({ forge: 'github', change_id: n, url: `https://github.com/omnim-ai/factonio/pull/${n}`, head_sha: V2_HEAD,
  state: merged === null ? 'open' : 'merged', merged_ms: merged === null ? null : V2_NOW - merged * 86400000 });
/** Served unit rows written out (served as is): Merged, Building (a live Build), Queued (`built`: its Build passed). */
const depMerged = (key, title, days = 1) => railUnit(key, title, 'merged', ['pass', 'pass', 'pass', 'pass'], { badge: 'Merged', tone: 'ok',
  merge_state: 'merged', activity: 'merged', status_line: 'Merged', change: depChange(Number(key.split(':')[1]), days) });
const depBuilding = (key, title, n = null) => railUnit(key, title, 'running', ['running', 'pending', 'pending', 'pending'], { badge: 'Building',
  tone: 'info', merge_state: 'not_started', activity: 'running', status_line: 'Build', live: 39, change: n === null ? null : depChange(n) });
const depQueued = (key, title, queue_reason, { built = false, n = null } = {}) => railUnit(key, title, 'queued', [built ? 'pass' : 'pending', 'pending', 'pending', 'pending'],
  { badge: 'Queued', tone: null, merge_state: 'not_started', activity: 'queued', status_line: 'Queued', change: n === null ? null : depChange(n), queue_reason });
const depNode = (number, title, unit_key, depends_on = []) => ({ number, title, unit_key, depends_on });
const depSteps = () => [frameStep('define', 'pass', [], { wall_seconds: 754 }), frameStep('design', 'skipped', [])];

const DI = ['Insights 1: worker observation', 'Insights 2: performance summary API (stacked on #556)',
  'Insights 3: performance detail API (stacked on #568)', 'Insights 4: performance plots in Insights (stacked on #568)'];
// Served order (newest first) differs from plan order; the follow-up is outside the plan.
const DEP_INSIGHTS_UNITS = [
  depQueued('pr:570', DI[3], depWaits('pr:571')),
  depBuilding('pr:571', DI[2], 571),
  depMerged('pr:569', 'Insights follow-up: one duplicate-JSON-key helper'),
  depQueued('pr:568', DI[1], DEP_VERIFY, { built: true, n: 568 }),
  depMerged('pr:556', DI[0], 2),
];
const DEP_INSIGHTS_PLAN = { nodes: [depNode(1, DI[0], 'pr:556'), depNode(2, DI[1], 'pr:568', [1]), depNode(3, DI[2], 'pr:571', [2]),
  depNode(4, DI[3], 'pr:570', [2, 3]), depNode(5, 'Performance inspector', null, [3, 4])], outside_unit_keys: ['pr:569'] };
const depInsights = (o = {}) => railWs(DW_INSIGHTS, 'Insights performance plots', 'in_progress', DEP_INSIGHTS_UNITS,
  { framing_steps: depSteps(), planned_units: 5, human_decision_count: 1, dependency_plan: DEP_INSIGHTS_PLAN, ...o });
const depHouse = () => railWs(DW_HOUSE, 'Repository housekeeping', 'in_progress', [depMerged('pr:565', 'Refresh the contributor guide'),
  depBuilding('pr:572', 'Update the licence year', 572), depMerged('pr:553', 'Archive old examples', 3)], { framing_steps: depSteps(), planned_units: 3, dependency_plan: null });

const DS = ['Site foundation: shared layout, navigation and the design tokens every page uses', 'Page templates for docs, guides and reference pages',
  'Landing page with the factory overview, the hero capture and the three-step quick start', 'Quick start for installing the plugin and running the first Workstream',
  'How it works: Define, Design, Build, Verify and the Merge Gate explained with diagrams', 'CLI reference generated from the harness, factonio and kanban commands',
  'Desktop guide covering the sidebar, the dashboard Work tab, Insights and the Ledger', 'Pricing and plans with the comparison table and frequently asked questions',
  'Examples gallery of real Workstreams with their specifications and merged Changes', 'Media refresh: every README screenshot, GIF and architecture diagram for the new site',
  'Agent Markdown: the llms.txt index and Markdown twins of every documentation page', 'Release hardening: link checks, accessibility audit, redirects and the launch checklist'];
const DEP_SITE_PLAN = { nodes: [depNode(1, DS[0], 'pr:604'), depNode(2, DS[1], 'pr:605', [1, 13]), depNode(3, DS[2], 'pr:606', [2]), depNode(4, DS[3], 'pr:607', [2]),
  depNode(5, DS[4], 'pr:608', [2]), depNode(6, DS[5], 'pr:609', [2]), depNode(7, DS[6], 'pr:610', [2]), depNode(8, DS[7], 'pr:611', [2]),
  depNode(9, DS[8], 'pr:612', [6]), depNode(10, DS[9], 'unit:media-refresh', [3, 7]), depNode(11, DS[10], null, [5, 8]),
  depNode(12, DS[11], null, [9, 10, 11]), depNode(13, 'A', 'pr:603')], outside_unit_keys: [] };
const depSite = () => railWs(DW_SITE, 'Production site launch', 'in_progress', [
  depQueued('unit:media-refresh', DS[9], depWaits('pr:610', 'pr:606')),
  depQueued('pr:612', DS[8], DEP_VERIFY, { built: true, n: 612 }),
  depMerged('pr:611', DS[7]), depBuilding('pr:610', DS[6], 610), depBuilding('pr:609', DS[5], 609),
  depMerged('pr:608', DS[4]), depMerged('pr:607', DS[3]), depBuilding('pr:606', DS[2], 606), depMerged('pr:605', DS[1], 2), depMerged('pr:604', DS[0], 3), depMerged('pr:603', 'A', 4),
], { framing_steps: depSteps(), planned_units: 13, human_decision_count: 2, dependency_plan: DEP_SITE_PLAN });
const depSolo = () => railWs(DW_SOLO, 'Retry failed uploads', 'in_progress', [
  depQueued('pr:514', 'Retry on timeout', DEP_VERIFY, { built: true, n: 514 }), depQueued('pr:515', 'Back off between retries', DEP_UNKNOWN)],
  { mode: 'quick', framing: { define: 'skipped', design: 'skipped' }, framing_steps: [frameStep('define', 'skipped', []), frameStep('design', 'skipped', [])],
    planned_units: 2, dependency_plan: null });
/** Queued cards with a reason and one-, two- and five-digit Change numbers, planned (`DW_SITE`) and not (`DW_SOLO`). */
const depIds = () => [
  railWs(DW_SITE, 'Change numbers', 'in_progress', [depQueued('pr:12345', 'Z', depWaits('pr:1', 'pr:12'), { n: 12345 }),
    depQueued('pr:12', 'Y', DEP_VERIFY, { built: true, n: 12 }), depQueued('pr:1', 'X', depWaits('pr:7'), { n: 1 }), depBuilding('pr:7', 'W', 7)],
  { framing_steps: depSteps(), planned_units: 4, dependency_plan: { nodes: [depNode(1, 'W', 'pr:7'), depNode(2, 'X', 'pr:1', [1]),
    depNode(3, 'Y', 'pr:12', [1]), depNode(4, 'Z', 'pr:12345', [2, 3])], outside_unit_keys: [] } }),
  railWs(DW_SOLO, 'Change numbers without a plan', 'in_progress', [depQueued('pr:12345', 'Z', DEP_UNKNOWN, { n: 12345 }),
    depQueued('pr:12', 'Y', DEP_VERIFY, { built: true, n: 12 }), depQueued('pr:1', 'X', DEP_UNKNOWN, { n: 1 })], { planned_units: 3, dependency_plan: null }),
];
/** A served `stack_parent` reason: stacked on Change `n` of omnim-ai/factonio, its Unit `unitKey` here (null: none). */
const depStacked = (n, unitKey) => ({ kind: 'stack_parent', sentence: `Its Build passed. It's stacked on #${n}, which hasn't landed yet.`, on: [],
  parent: { ref: `#${n}`, url: `https://github.com/omnim-ai/factonio/pull/${n}`, unit_key: unitKey } });
/** `&stack=1`: the Insights Workstream's two stacked Queued children (#570 on #568 here, #568 on #567 elsewhere). */
const depStack = (w) => (w.workstream !== DW_INSIGHTS ? w : { ...w, units: w.units.map(u => (u.key === 'pr:570'
  ? depQueued('pr:570', u.title, depStacked(568, 'pr:568'), { built: true, n: 570 }) : u.key === 'pr:568' ? { ...u, queue_reason: depStacked(567, null) } : u)) });
/** An older backend's Workstream: both additions omitted. */
const depLegacy = ({ dependency_plan: _plan, ...w }) => ({ ...w, units: w.units.map(({ queue_reason: _reason, ...u }) => u) });
const DEP_LISTS = {
  dependencies: () => [depInsights(), depHouse()], 'dependencies-open': () => [depInsights(), depHouse()],
  'dependencies-no-plan': () => [depSolo(), depInsights({ dependency_plan: null })], 'dependencies-stress': () => [depSite()],
  'dependencies-legacy': () => [depInsights(), depHouse()].map(depLegacy), 'dependencies-ids': depIds,
};

/** `?scene=dependencies*`: its `__fcV2Scene` answer, stored choices and whether the disclosure starts open; else undefined. */
export function dependenciesScene(scene, stack = false) {
  if (!Object.hasOwn(DEP_LISTS, scene)) return undefined;
  const list = railList('session', DEP_LISTS[scene]().map(w => (stack && scene !== 'dependencies-legacy' ? depStack(w) : w)));
  const details = Object.fromEntries(list.workstreams.map(w => [`/v2/workstreams/${w.workstream}`, railDetail(w)]));
  const inbox = railInbox('session', []);
  const answer = (route, query = '') => sceneRoute(route, query, { list: rescoped(list), details, inbox: rescoped(inbox), trail: RAIL_TRAIL });
  return { answer, stored: { 'rail.disclosure': [], 'rail.filter': 'all' }, open: scene === 'dependencies-open' || scene === 'dependencies-stress' };
}
/** A rendered rail's dependency findings: clipped new text (`wide:`), a line 2 with a Queued reason control taller than
 * 24 px (`line2:`) and a new control or a control on such a line 2 under 24 by 24 CSS px (`small:`); none, empty. */
export function dependenciesQa(root) {
  if (!root) return ['fc2-rail:missing'];
  const out = [];
  for (const el of root.querySelectorAll('.fc2-rws-deps, .fc2-rws-deps *, .fc2-dep, .fc2-dep *, .fc2-dep-planned, .fc2-dep-planned *, .fc2-urow-sub')) {
    if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1) out.push(`wide:${el.classList[0] || el.tagName}`);
  }
  for (const why of root.querySelectorAll('[data-action="why"]')) {
    if (why.closest('.fc2-urow-sub').getBoundingClientRect().height > 24.5) out.push(`line2:${why.closest('[data-unit]').dataset.unit}`);
  }
  const line2 = [...root.querySelectorAll('[data-action="why"]')].flatMap(w => [...w.closest('.fc2-urow-sub').querySelectorAll('button, a')]);
  for (const b of [...root.querySelectorAll('[data-action="why"], [data-action="go-unit"], [data-action="toggle-deps"], [data-action="open-parent-change"]'), ...line2]) {
    const r = b.getBoundingClientRect();
    if (r.width > 0 && (r.width < 24 || r.height < 24)) out.push(`small:${b.dataset.action}`);
  }
  return [...new Set(out)];
}
/** `[<scene> <path>, [model, payload]]` for every scene's list and details (validated like `V2_SCHEMAS`); `stacks`
 * `[true]`: the opt-in `&stack=1` variants instead (`dependenciesStackFixtures`). */
export const dependenciesSceneFixtures = (stacks = [false]) => Object.keys(DEP_LISTS).flatMap(scene => stacks.flatMap(stack => {
  const { answer } = dependenciesScene(scene, stack);
  const list = answer('/v2/workstreams', 'scope=session');
  const name = stack ? `${scene}&stack=1` : scene;
  return [[`${name} /v2/workstreams?scope=session`, ['WorkstreamListResponse', servedPayload(list)]],
    ...list.workstreams.map(w => [`${name} /v2/workstreams/${w.workstream}`, ['WorkstreamDetailResponse', servedPayload(answer(`/v2/workstreams/${w.workstream}`))]])];
}));
export const dependenciesStackFixtures = () => dependenciesSceneFixtures([true]);
"""
