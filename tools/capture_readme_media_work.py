"""README capture harness: the Work index of every scene, and the dashboard's `?scene=work-active`.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers).

- `workActive(query)` answers `GET /v2/work/active` from the list and the inbox the page's own scene serves, so every
  scene shows the shipped Active view. A fixture stand-in for `projections/work.py`, not a second set of rules: a
  Workstream carries its quiet group as the fixture-only `work_group`, and nothing here reads evidence.
- `?scene=work-active`: 150 invented Workstreams in three invented Repositories. Signal Orchard is paused and waits for a
  Retry decision and a rejection on one Unit and a question to the Workstream itself; a question belongs to no
  Workstream; the rest is moving, paused, uncertain, finished, idle or Done. A countersign, a Retry decision, a
  Pause or a Resume sent here is simulated and served as recorded. Synthetic: no live store, Repository or person.
"""

from __future__ import annotations

WORK_SCENE_JS = r"""
// ===== v2 fixtures: the Work index =====
const WK_KIND_LABELS = { ...Object.fromEntries(V2_TAXONOMY.inbox_kinds.map(k => [k.code, k.label])), reply_blocked: 'Question', retry_limit_decision: 'Retry-limit decision',
  review_rejection: 'Review rejection', specialist_rejection: 'Specialist rejection', plan_decision: 'Plan approval', merge_only_limit: 'Merge-only limit' };
const wkLane = (i) => i.lane ?? (i.needs_you ? 'needs_you' : 'handled');
const wkRef = (i) => ({ id: i.id, unit_key: i.unit_key, lane: wkLane(i), label: WK_KIND_LABELS[i.kind] ?? i.title });
const wkCount = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
function wkAsked(asks) {
  if (asks.length === 1) return asks[0].label;
  const units = new Set(asks.map(i => i.unit_key).filter(k => k !== null)).size;
  const rest = asks.filter(i => i.unit_key === null).length;
  const where = [units ? wkCount(units, 'Unit') : '', units && rest ? wkCount(rest, 'question') : ''].filter(Boolean).join(' + ');
  return [wkCount(asks.length, 'decision'), where].filter(Boolean).join(' \u00b7 ');
}
const wkSettled = (u) => u.state === 'merged' || ['merged', 'closed'].includes(u.change?.state);
function wkRow(w, items) {
  const refs = items.map(wkRef);
  const asks = refs.filter(i => i.lane === 'needs_you');
  const finished = asks.length === 0 && !w.paused && w.work_group === 'finished';
  const line = asks.length ? wkAsked(asks) : finished ? 'Finished' : w.paused ? null : w.units.find(u => !wkSettled(u))?.status_line ?? w.status_reason ?? w.status_label;
  const total = w.dependency_plan?.nodes.length ?? w.planned_units;
  return { id: w.workstream, workstream: w.workstream, title: w.title, repo: w.repo, status: w.status, status_label: w.paused ? 'Paused' : finished ? 'Finished' : w.status_label,
    summary: [w.paused ? 'Paused' : null, line, asks.length ? null : w.work_doubt ?? null].filter(Boolean).join(' \u00b7 '), created_ms: w.created_ms ?? null, latest_activity_ms: w.latest_activity_ms ?? null,
    progress: total ? { done: w.units.filter(wkSettled).length, total: Math.max(total, w.units.length) } : null, paused: w.paused ?? false, uncertain: w.work_doubt ?? null,
    decision_count: asks.length, items: refs };
}
const wkLoose = (i) => ({ id: `item:${i.id}`, workstream: null, title: i.title, repo: i.repo, status: null, status_label: RAIL_LABEL[wkLane(i)] ?? (wkLane(i) === 'maintenance' ? 'Maintenance' : 'Being handled'),
  summary: i.lane_reason || wkRef(i).label, created_ms: i.created_ms ?? null, latest_activity_ms: null, progress: null, paused: null, uncertain: null,
  decision_count: wkLane(i) === 'needs_you' ? 1 : 0, items: [wkRef(i)] });
const wkGroup = (w, row) => (row.decision_count > 0 ? 'needs_you' : w.status === 'done' ? (row.items.length ? 'maintenance' : null) : w.paused ? 'in_progress' : w.work_group ?? 'in_progress');
const wkSection = (rows) => ({ count: rows.length, rows: [...rows].sort((a, b) => (b.created_ms ?? -1) - (a.created_ms ?? -1) || (a.id < b.id ? -1 : 1)) });
const wkDecisions = (rows) => rows.reduce((n, r) => n + r.decision_count, 0);
/** `GET /v2/work/active` over what this page serves; a scene keeps its whole list as `wkAll`. */
function workActive(query) {
  const slug = new URLSearchParams(query).get('repo');
  const full = v2Fixture('/v2/repos')?.repos.find(r => r.slug === slug)?.repo;
  const mine = (repo) => slug === null || repo === slug || repo === full;
  const list = globalThis.__fcV2Scene?.wkAll?.() ?? v2Fixture('/v2/workstreams?scope=global')?.workstreams ?? [];
  const items = v2Fixture('/v2/inbox?scope=global')?.items ?? [];
  const names = new Set(list.map(w => w.workstream));
  const placed = [...list.map(w => { const row = wkRow(w, items.filter(i => i.workstream === w.workstream)); return [wkGroup(w, row), row]; }),
    ...items.filter(i => !names.has(i.workstream)).map(i => [wkLane(i) === 'needs_you' ? 'needs_you' : 'maintenance', wkLoose(i)])];
  const groups = ['needs_you', 'in_progress', 'finished', 'idle', 'maintenance'].map(kind => ({ kind, ...wkSection(placed.filter(([g, r]) => g === kind && mine(r.repo)).map(([, r]) => r)) }));
  const outside = slug === null ? [] : placed.filter(([g, r]) => g === 'needs_you' && !r.repo).map(([, r]) => r);
  return { groups, active_count: groups[0].count + groups[1].count, all_count: list.filter(w => mine(w.repo)).length, decision_count: wkDecisions(groups[0].rows),
    outside: { ...wkSection(outside), decision_count: wkDecisions(outside) }, partial: false };
}

// ===== v2 fixtures: `?scene=work-active` =====
const WA_WS = 'signal-orchard';
const WA_UNIT = 'pr:8200';
const WA_REPOS = ['orchard', 'atlas', 'harbor'];
const WA_HEAD = '4b7d20e9c1f35a68d0b2e47f913c6a85de01f7b2';
const WA_FIRST = ['Signal Orchard', 'Choose a map projection', 'Archive station notes', 'Import coastal elevation observations with missing latitude and exceptionally long sensor descriptions',
  'Rebuild tide tables', 'Align evening reports', 'Compare station readings', 'Repair the export queue', 'Translate forecast labels', 'Fill gaps in wind records', 'Summarise rainfall alerts'];
const WA_VERBS = ['Chart', 'Index', 'Map', 'Merge', 'Name', 'Rank', 'Round', 'Sort', 'Split', 'Trace'];
const WA_THINGS = ['river gauges', 'frost warnings', 'harbour lights', 'soil samples', 'snow depths', 'bird counts', 'cloud photos', 'well levels', 'pollen counts', 'storm tracks', 'lake ice', 'canyon winds', 'reef surveys', 'dune heights'];
const waTitle = (i) => WA_FIRST[i] ?? `${WA_VERBS[i % 10]} ${WA_THINGS[Math.floor(i / 10) % 14]}`;
const waSlug = (i) => (i === 0 ? WA_WS : waTitle(i).toLowerCase().split(' ').slice(0, 5).join('-'));
const waRepo = (i) => `synthetic/${WA_REPOS[i % 3]}`;
const waChange = (n, state) => ({ forge: 'github', change_id: n, url: null, head_sha: WA_HEAD, state, merged_ms: state === 'merged' ? V2_NOW - 86400000 : null });
const waMerged = (n, title) => railUnit(`pr:${n}`, title, 'merged', ['pass', 'pass', 'pass', 'pass'], { change: waChange(n, 'merged') });
const waMoving = (n, title, stage) => railUnit(`pr:${n}`, title, 'running', RAIL_STAGES.map((_, s) => (s < stage ? 'pass' : s === stage ? 'running' : 'pending')), { change: waChange(n, 'open'), live: 240 + n % 900 });
const WA_HOUR = 3600000;
const waAt = (i) => V2_NOW - (i < 11 ? (i + 1) * WA_HOUR : (i - 9) * 20 * WA_HOUR);

/** The question to Signal Orchard itself, and the one that belongs to no Workstream. */
const waQuestion = (id, card, title, headline, why, options, o) => ivItem(id, card, title, { sentence: IV_SENTENCE.decision, context: headline, ...o,
  intervention: ivBrief({ type: 'decision', provenance: 'structured', request_key: `k${card}00000000`, headline, why, options, recommendation: { option_id: options[0].id, why: options[0].consequence },
    responses: [ivGeneric(card, title)] }) });
const waOption = (id, label, consequence) => ({ id, label, consequence, recommended: false });
const WA_ASK = waQuestion('reply_blocked-5a11c0de00000001', 't_wa_ask', '[define] Orchard archive: retention', 'How long should the orchard keep raw readings?',
  'The Specification names daily summaries but not how long the raw readings stay.', [waOption('one-year', 'One year', 'Raw readings older than a year are summarised, then dropped.'),
    waOption('forever', 'Keep everything', 'Nothing is dropped; the archive grows by about 2 GB a year.')], { workstream: WA_WS, repo: 'orchard', created_ms: V2_NOW - WA_HOUR });
const WA_LEGEND = { ...waQuestion('reply_blocked-5a11c0de00000002', 't_wa_legend', 'Survey legend', 'Which legend should the survey use?', 'Two legends are in use and the survey names neither.',
  [waOption('contour', 'Contour bands', 'Matches the printed atlas.'), waOption('points', 'Point symbols', 'Matches the field sheets.')], { created_ms: V2_NOW - 5 * WA_HOUR }), workstream: null, repo: null, deep_link: '/v2/inbox' };
const waRetry = () => { const c = RL_CASES[2](); const own = (a) => (a.kind === 'record_retry_decision' ? { ...a, pins: { ...a.pins, repo: 'orchard', workstream: WA_WS, unit: 'collect-readings' } } : a);
  return { ...c, key: WA_UNIT, title: 'Collect readings', actions: c.actions.filter(a => a.kind === 'record_retry_decision').map(own),
    item: { ...c.item, id: 'retry_limit_decision-orchard-8200', workstream: WA_WS, unit_key: WA_UNIT, repo: 'orchard', title: 'Collect readings', context: 'Collect readings', actions: c.item.actions.map(own),
      created_ms: V2_NOW - WA_HOUR, deep_link: `/v2/workstreams/${WA_WS}` } }; };
const WA_REJECTION = { ...railItem('review_rejection-orchard-8200', 'review_rejection', true, 'Code Check rejected PR #8200', { workstream: WA_WS, unit_key: WA_UNIT, repo: 'orchard', ago: 60,
  sentence: 'Verification did not pass this unit; countersign the round to accept it.', context: 'Code Check \u00b7 Rejected: boundary dates are lost.' }), lane: 'needs_you', reason: 'AI review rejected: Code Check',
  actions: [v2Action({ kind: 'countersign', label: 'Countersign', endpoint: '/countersign', confirmation: 'hold_or_sha', accepts_idempotency_key: true,
    consequence_label: 'Accepts the failing verification round of change 8200 at 4b7d20e so it may land. Covers 1 failure of Code Check \u00b7 Round 10.',
    inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }], pins: { repo: 'synthetic/orchard', change_id: 8200, expected_head_sha: WA_HEAD, verify_card_ids: ['t_8200c'], workstream: WA_WS } })] };
const waPlan = (ws) => { const item = dgPlanItem(false); return { ...item, id: 'plan_decision-atlas-0001', title: waTitle(1), workstream: ws, repo: 'atlas', created_ms: V2_NOW - 2 * WA_HOUR, deep_link: `/v2/workstreams/${ws}`,
  context: 'State: awaiting your approval. Excerpt of its goals: every printed map names its projection.',
  actions: item.actions.map(a => ({ ...a, consequence_label: a.consequence_label.replace(DG_PLAN_WHERE, `synthetic/atlas, Workstream ${ws}`), pins: { ...a.pins, repo: 'atlas', workstream: ws } })) }; };
const WA_HARNESS = { ...LANE_MAINTENANCE.at(-1), id: 'approve_harness-harbor', title: 'Approve the harness of harbor', repo: 'harbor', actions: [] };

/** Signal Orchard's Units: the rejected one, one moving, then 18 settled ones, so its detail scrolls. */
const waOrchardUnits = (open) => { const c = waRetry();
  const first = { ...railUnit(WA_UNIT, 'Collect readings', 'attention', ['pass', 'pass', 'fail', 'pending'], { change: waChange(8200, 'open') }), badge: 'Rejected', tone: 'bad', status_line: 'Retry limit reached', merge_state: 'held',
    activity: open.length ? 'needs_you' : 'attention', need: open[0] ? { item_id: open[0].id, kind: open[0].kind } : null };
  return [open.some(i => i.kind === 'retry_limit_decision') ? { ...first, retry_limit: rlSummaryOf(c.step) } : first, waMoving(9200, 'Publish charts', 1),
    ...Array.from({ length: 18 }, (_, k) => waMerged(7100 + k, `${WA_VERBS[k % 10]} orchard rows ${k + 1}`))]; };

function waWorkstream(i, open) {
  const o = { repo: waRepo(i), created_ms: waAt(i), latest_activity_ms: waAt(i) + WA_HOUR / 2, framing: { define: 'done', design: 'skipped' } };
  const asked = (items) => ({ needs_you_count: items.length, needs: items.map(x => ({ item_id: x.id, kind: x.kind, title: x.title, unit_key: x.unit_key })) });
  const ws = (status, units, extra = {}) => railWs(waSlug(i), waTitle(i), status, units, { ...o, ...extra });
  const n = 3000 + i * 10;
  if (i === 0) return ws(open.length ? 'needs_you' : 'waiting', waOrchardUnits(open.filter(x => x.unit_key === WA_UNIT)), { paused: true, status_label: 'Paused', tone: 'muted', planned_units: 22, ...asked(open) });
  if (i === 1) return ws('needs_you', [], { planned_units: null, ...asked([waPlan(waSlug(1))]) });
  if (i === 4) return ws('waiting', [waMerged(n, 'Read the gauges'), waMoving(n + 1, 'Rebuild the tables', 0)], { paused: true, status_label: 'Paused', tone: 'muted', planned_units: 3 });
  if (i === 7) return ws('attention', [railUnit(`pr:${n}`, 'Drain the queue', 'attention', ['fail', 'pending', 'pending', 'pending'], { change: waChange(n, 'open'), tone: 'bad', badge: 'Rejected', status_line: 'Build failed' })], { planned_units: 1 });
  if (i === 10) return ws('waiting', [waMerged(n, 'Summarise the alerts')], { planned_units: 1, work_doubt: 'Change state not confirmed', status_reason: 'Between units' });
  if (i < 11) return ws('in_progress', [waMerged(n, 'Read the sources'), waMoving(n + 1, 'Write the result', i % 3), waMoving(n + 2, 'Check the result', 0)], { planned_units: 3 });
  if (i < 72) return ws('waiting', [waMerged(n, 'Read the sources'), waMerged(n + 1, 'Write the result')], { work_group: 'finished', status_reason: 'Between units' });
  if (i < 90) return ws('waiting', [waMerged(n, 'Read the sources')], { planned_units: 3, work_group: 'idle', status_reason: 'Between units' });
  return ws('done', [waMerged(n, 'Read the sources'), waMerged(n + 1, 'Write the result')]);
}
const waServed = ({ work_group: group, work_doubt: _doubt, ...w }) => ({ ...w, finished: group === 'finished' && !w.paused && w.needs_you_count === 0 });

/** `?scene=work-active` on the dashboard: `{answer}` (its `__fcV2Scene`), else undefined. */
export function workActiveScene(scene) {
  if (scene !== 'work-active') return undefined;
  const settled = new Set();
  const paused = new Map();  // slug -> what a Pause or Resume sent here left
  const orchard = () => [waRetry().item, WA_REJECTION, WA_ASK].filter(i => !settled.has(i.kind));
  const items = () => [...orchard(), waPlan(waSlug(1)), WA_LEGEND, WA_HARNESS];
  const all = () => Array.from({ length: 150 }, (_, i) => { const w = waWorkstream(i, orchard()); const now = paused.get(w.workstream);
    return now === undefined ? w : { ...w, paused: now, status_label: now ? 'Paused' : RAIL_LABEL[w.status], tone: now ? 'muted' : RAIL_TONE[w.status] }; });
  const detail = (w) => { const c = waRetry(); const open = w.workstream === WA_WS ? orchard() : [];
    const retry = open.some(i => i.kind === 'retry_limit_decision');
    return railDetail(waServed(w), w.workstream !== WA_WS ? {} : { [WA_UNIT]: { served: { rounds: c.rounds, checks: RAIL_MECH_PASS, retry_limit: retry ? c.step : null,
      actions: [...(retry ? c.actions : []), ...(settled.has('review_rejection') ? [] : WA_REJECTION.actions)] } } }, { actions: w.workstream === waSlug(1) ? waPlan(w.workstream).actions : [],
    ...(w.paused ? { pause: { decision_id: 'd_wa_pause', paused_at_ms: V2_NOW - WA_HOUR / 2, actor: 'owner', why: 'Waiting for the sensor audit.', running: [], held: [], pending_decisions: open.length, forge_operations: [],
      review_href: `/factonio?tab=ledger&workstream=${w.workstream}` } } : {}) }); };
  const page = (q) => { const repo = q.get('repo'); const mine = all().filter(w => repo === null || w.repo === `synthetic/${repo}`);
    const rows = mine.filter(w => !q.get('status') || w.status === q.get('status')).map(waServed);
    const from = Number(q.get('before') ?? 0); const to = from + Number(q.get('limit') ?? 50);
    return { ...railList('global', mine.map(waServed)), workstreams: rows.slice(from, to), total_count: rows.length, has_more: to < rows.length, next_cursor: to < rows.length ? String(to) : null }; };
  const record = (kind, answer) => { settled.add(kind); return answer; };
  const answer = (route, query = '') => {
    const inbox = railInbox('global', items());
    const [, slug, verb] = /^\/workstreams\/([^/]+)\/(pause|resume)$/.exec(route) ?? [];
    if (slug !== undefined) {
      paused.set(slug, verb === 'pause');
      const said = { ok: true, workstream: slug, paused: verb === 'pause', decision_id: 'd_synthetic', pending_decisions: items().filter(i => i.workstream === slug && wkLane(i) === 'needs_you').length };
      return verb === 'pause' ? { ...said, already_paused: false, running: [], held: [], forge_operations: [] }
        : { ...said, already_resumed: false, resume_incomplete: false, released: [], unblocked: [], invalidated: [], started: [], incomplete: [], next_steps: [], warnings: [] };
    }
    if (route === '/countersign') return record('review_rejection', { ok: true, countersign: { id: 'd_synthetic' }, reconciled: null });
    if (route === '/retry-decision') return record('retry_limit_decision', { ok: true, decision_id: 'd_synthetic', choice: 'complete_fix', assessment_card_id: RL_ASSESS, workstream: WA_WS, unit: 'collect-readings', notified: true, message: 'Decision recorded.' });
    if (route === '/status') return { ...V2_STATUS, capabilities: [...V2_CAPABILITIES, 'workstream_pause', 'workstream_resume'], attention: { ...V2_ATTENTION, need_you_count: inbox.summary.need_you_count, running_count: 7, audit_count: 0, maintenance_count: 1, preview: inbox.summary.preview } };
    if (route === '/v2/repos') return { ...V2_REPOS, repos: WA_REPOS.map((slug, i) => ({ ...V2_REPOS.repos[i % V2_REPOS.repos.length], slug, repo: `synthetic/${slug}` })) };
    if (route === '/v2/workstreams') return page(new URLSearchParams(query));
    if (route === '/v2/inbox') return inbox;
    if (route === '/v2/meta/taxonomy') return { ...DG_TAXONOMY, inbox_kinds: [...DG_TAXONOMY.inbox_kinds, { code: 'retry_limit_decision', label: 'Retry-limit decision' }] };
    if (route === '/v2/trail') return { ...V2_TRAIL, items: [], total_count: 0, facets: { by_category: {}, by_repo: {}, by_result_tone: {}, by_actor_kind: {} } };
    const w = all().find(x => route === `/v2/workstreams/${x.workstream}`);
    if (w !== undefined) return detail(w);
    const item = items().find(i => route === `/v2/inbox/${i.id}`);
    return item === undefined ? undefined : ivDetail(item, item.kind === 'reply_blocked' ? { message: ivMessage(item.context, 60) } : {});
  };
  return { answer: Object.assign(answer, { wkAll: all }) };
}
/** `[work-active <path>, [model, payload]]` of its reads (validated like `V2_SCHEMAS`). */
export const workActiveSceneFixtures = () => {
  const before = globalThis.__fcV2Scene;
  const { answer } = workActiveScene('work-active');
  globalThis.__fcV2Scene = answer;
  try {
    return [['/status', 'StatusResponse'], ['/v2/work/active', 'WorkActiveResponse'], ['/v2/work/active?repo=orchard', 'WorkActiveResponse'], ['/v2/inbox?scope=global', 'InboxResponse'],
      ['/v2/workstreams?scope=global', 'WorkstreamListResponse'], ['/v2/repos', 'ReposResponse'], [`/v2/workstreams/${WA_WS}`, 'WorkstreamDetailResponse'], [`/v2/workstreams/${waSlug(20)}`, 'WorkstreamDetailResponse']]
      .map(([path, model]) => [`work-active ${path}`, [model, v2Fixture(path)]]);
  } finally { globalThis.__fcV2Scene = before; }
};
"""
