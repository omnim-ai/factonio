"""README capture harness: the Work index, history and `work_view` of every scene, and the dashboard's
`?scene=work-active|work-detail|work-all|work-done|work-done-partial|work-done-worker`.

Appended to `/__harness/mock-data.js` (it reuses that module's fixture helpers).

- `workActive(query)` answers `GET /v2/work/active` from the list and the inbox the page's own scene serves, so every
  scene shows the shipped Active view. A fixture stand-in for `projections/work.py`, not a second set of rules: a
  Workstream carries its quiet group as the fixture-only `work_group`, and nothing here reads evidence.
- `?scene=work-active`: 150 invented Workstreams in three invented Repositories. Signal Orchard is paused and waits for a
  Retry decision and a rejection on one Unit and a question to the Workstream itself; a question belongs to no
  Workstream; the rest is moving, paused, uncertain, finished, idle or Done. A countersign, a Retry decision, a
  Pause or a Resume sent here is simulated and served as recorded. Synthetic: no live store, Repository or person.
- `workAll(query)` answers `GET /v2/work/all` over the same list: filters, the literal search, Monday weeks in `tz`, pages,
  and the refusal of bad input (422), of a cursor of other filters (422) and of one whose rows changed (409).
- `?scene=work-all`: the page of `work-active` where the old Done Workstream Autumn Relay, past the first page, has the Unit
  Copper Finch with Change 70421; the 50th row falls inside a week.
- `withWorkView(route, detail)` adds the `work_view` that `projections/work_detail.py` serves to a scene's detail; a scene of
  an older backend serves `work_view: null` and keeps it.
- `?scene=work-detail`: the same page, where Signal Orchard has a plan: open Units (two of one title), a queued one, one
  outside the plan, two planned entries, 18 settled Units, and a Unit at its Retry limit with rounds and an assessment.
- `workDoneReview(query)` answers `GET /v2/work/done-review` with the Finished group of `workActive`. A confirmation sent in
  any of these scenes is simulated: the page's own list changes, and nothing else.
- `?scene=work-done`: the same page at the review of its 61 finished Workstreams. `?scene=work-done-partial`: at the receipt of
  one that closed most of them, with every other outcome. `?scene=work-done-worker`: as a worker is served it.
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

/** `GET /v2/work/done-review` over what this page serves; `reason`: why nothing in it can be confirmed. */
function workDoneReview(query, reason = null) {
  const rows = workActive(query).groups.find(g => g.kind === 'finished').rows;
  const entries = rows.map(r => ({ workstream: r.workstream, title: r.title, repo: r.repo, pin: wkHash(r).repeat(8) }));
  const held = reason ?? (entries.length ? null : 'No finished Workstream waits to be marked Done.');
  return { entries, count: entries.length, review: held === null ? `${new URLSearchParams(query).get('repo') ?? ''}:synthetic:${wkHash(entries).repeat(8)}` : null, disabled_reason: held };
}

const WK_STATUSES = ['needs_you', 'in_progress', 'attention', 'waiting', 'done'];
const wkRefuse = (status, code, message) => Promise.reject({ status, body: { detail: { code, message } } });
const wkBad = (message) => wkRefuse(422, 'invalid_request', message);
const wkHash = (value) => { let h = 5381; for (const c of JSON.stringify(value)) h = (Math.imul(h, 33) ^ c.codePointAt(0)) >>> 0; return h.toString(16).padStart(8, '0'); };
function wkWeek(ms, tz) {
  if (ms === null) return null;
  const at = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(ms).map(p => [p.type, p.value]));
  const day = new Date(Date.UTC(Number(at.year), Number(at.month) - 1, Number(at.day)));
  day.setUTCDate(day.getUTCDate() - (day.getUTCDay() + 6) % 7);
  return day.toISOString().slice(0, 10);
}
function wkFound(w, q) {
  const texts = [w.title, w.workstream, ...w.units.map(u => u.title), ...(w.dependency_plan?.nodes ?? []).map(n => n.title)];
  const number = /^#?([0-9]+)$/u.exec(q)?.[1];
  return texts.some(t => t.toLowerCase().includes(q)) || (number !== undefined && w.units.some(u => String(u.change?.change_id ?? '').includes(number)));
}
/** The filters of a query, or the message that refuses it. */
function wkAllQuery(query) {
  const p = new URLSearchParams(query);
  const names = [...p.keys()];
  if (names.some(n => !['repo', 'status', 'q', 'tz', 'limit', 'before'].includes(n)) || new Set(names).size !== names.length) return 'Unknown or repeated query parameter.';
  const [repo, status, tz, limit] = [p.get('repo'), p.get('status'), p.get('tz') ?? 'UTC', p.get('limit') ?? '50'];
  const q = p.has('q') ? p.get('q').trim() : null;
  if (repo !== null && !v2Fixture('/v2/repos')?.repos.some(r => r.slug === repo)) return 'repo must be a registered slug.';
  if (status !== null && !WK_STATUSES.includes(status)) return 'status must be one of the five statuses.';
  if (q !== null && (q === '' || [...q].length > 200)) return 'q must have 1 to 200 characters besides surrounding spaces.';
  if (!/^[1-9][0-9]{0,2}$/u.test(limit) || Number(limit) > 200) return 'limit must be an integer 1..200.';
  try { new Intl.DateTimeFormat('en-US', { timeZone: tz }); } catch { return 'tz must be an IANA time zone name.'; }
  return { repo, status, tz, q: q === null ? null : q.toLowerCase(), limit: Number(limit), before: p.get('before') };
}
/** `GET /v2/work/all` over what this page serves. */
function workAll(query) {
  const f = wkAllQuery(query);
  if (typeof f === 'string') return wkBad(f);
  const { limit, before, ...filters } = f;
  const full = v2Fixture('/v2/repos')?.repos.find(r => r.slug === f.repo)?.repo;
  const items = v2Fixture('/v2/inbox?scope=global')?.items ?? [];
  const list = globalThis.__fcV2Scene?.wkAll?.() ?? v2Fixture('/v2/workstreams?scope=global')?.workstreams ?? [];
  const rows = wkSection(list.filter(w => (f.repo === null || [f.repo, full].includes(w.repo)) && (f.status === null || w.status === f.status) && (f.q === null || wkFound(w, f.q)))
    .map(w => wkRow(w, items.filter(i => i.workstream === w.workstream)))).rows.map(row => [wkWeek(row.created_ms, f.tz), row]);
  const snapshot = wkHash(rows);
  const cursor = (at) => `${at}.${wkHash([filters, at])}.${snapshot}`;
  const from = before === null ? 0 : Number(before.split('.')[0]);
  if (before !== null && (!/^[1-9][0-9]*(\.[0-9a-f]{8}){2}$/u.test(before) || before.split('.')[1] !== wkHash([filters, from]))) return wkBad('before must be the next_cursor of a page with the same filters.');
  if (before !== null && before !== cursor(from)) return wkRefuse(409, 'stale_snapshot', 'The history changed since this page was read. Start again from the first page.');
  const weeks = [];
  for (const [start, row] of rows.slice(from, from + limit)) {
    if (weeks.at(-1)?.start !== start) weeks.push({ start, count: rows.filter(([s]) => s === start).length, rows: [] });
    weeks.at(-1).rows.push(row);
  }
  const more = from + limit < rows.length;
  return { weeks, total_count: rows.length, has_more: more, next_cursor: more ? cursor(from + limit) : null, partial: false };
}

const wkLower = (s) => `${s[0].toLowerCase()}${s.slice(1)}`;
/** `retry_limit.blocked_reason` of the steps these scenes serve. */
const wkHeld = ({ state, sentence, assessment: a, decision: d }) => (state === 'amendment' && d ? `You chose ${wkLower(d.choice_label)}. ${sentence.replace('the amendment', 'its amendment')}`
  : state === 'owner_decision' && a?.outcome_label && a.outcome !== 'complete_fix' ? `The Retry assessment recommends ${wkLower(a.outcome_label)}. ${sentence}`
  : sentence.replace(/^It /u, 'The Retry assessment ').replace('for that Build', 'for one more Build'));
const wkSlug = (title) => title.toLowerCase().replace(/[^a-z0-9]+/gu, '-').replace(/^-|-$/gu, '');
/** `detail` (one served by `route`) with its `work_view`, from the inbox this page serves; an older backend's stays as it is. */
export function withWorkView(route, detail) {
  if (!/^\/v2\/workstreams\/[^/]+$/u.test(route) || !Array.isArray(detail?.units) || detail.work_view === null) return detail;
  const items = (v2Fixture('/v2/inbox?scope=global')?.items ?? []).filter(i => i.workstream === detail.workstream);
  const keys = new Set(detail.units.map(u => u.key));
  const entry = (u) => { const mine = items.filter(i => i.unit_key === u.key); const ask = mine.find(i => wkLane(i) === 'needs_you'); const limit = u.retry_limit;
    return { done: ['merged', 'closed'].includes(u.activity) && ask === undefined, ref: { key: u.key, status_label: u.status_line, item_ids: mine.map(i => i.id),
      blocked_reason: limit?.featured ? wkHeld(limit) : ask?.reason ?? null } }; };
  const entries = detail.units.map(entry);
  const { uncertain_note: note = null, ...served } = detail;
  return { ...served, work_view: { open: entries.filter(e => !e.done).map(e => e.ref), done: entries.filter(e => e.done).map(e => e.ref),
    planned: (detail.dependency_plan?.nodes ?? []).filter(n => n.unit_key === null).map(n => ({ number: n.number, slug: wkSlug(n.title), title: n.title })),
    item_ids: items.filter(i => !keys.has(i.unit_key)).map(i => i.id), uncertain: note } };
}

// ===== v2 fixtures: `?scene=work-active` and the other scenes of its page =====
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

/** Signal Orchard in `work-detail`: its plan, and the Units that plan does not name in a row of settled ones. */
const waQueued = (n, title, on) => railUnit(`pr:${n}`, title, 'queued', ['pass', 'pending', 'pending', 'pending'], { change: waChange(n, 'open'), badge: 'Queued', tone: 'muted',
  queue_reason: { kind: 'upstream_unit', sentence: 'Waiting for this Unit to finish its Build:', on: [on], parent: null } });
const waDetailUnits = (open) => { const [first, moving, ...settled] = waOrchardUnits(open);
  return [first, moving, waQueued(9300, 'Label the rows', moving.key), waMoving(9301, 'Label the rows', 0), waMoving(9400, 'Repair one broken label', 0), ...settled]; };
const waNode = (number, title, unit_key, depends_on = []) => ({ number, title, unit_key, depends_on });
const waDetailPlan = (units) => { const settled = units.slice(5);
  return { nodes: [...settled.map((u, k) => waNode(k + 1, u.title, u.key, k ? [k] : [])), waNode(19, 'Collect readings', WA_UNIT, [18]), waNode(20, 'Publish charts', units[1].key, [18]),
    waNode(21, 'Label the rows', units[2].key, [20]), waNode(22, 'Label the rows', units[3].key, [18]), waNode(23, 'Print the season summary', null, [19, 21]), waNode(24, 'Archive the season', null, [23])],
  outside_unit_keys: [units[4].key] }; };

const WA_OLD = 141;  // an `orchard` one, Done, past the first page
function waWorkstream(i, open, scene) {
  const rich = scene === 'work-detail';
  const o = { repo: waRepo(i), created_ms: waAt(i), latest_activity_ms: waAt(i) + WA_HOUR / 2, framing: { define: 'done', design: 'skipped' } };
  const asked = (items) => ({ needs_you_count: items.length, needs: items.map(x => ({ item_id: x.id, kind: x.kind, title: x.title, unit_key: x.unit_key })) });
  const ws = (status, units, extra = {}) => railWs(waSlug(i), waTitle(i), status, units, { ...o, ...extra });
  const n = 3000 + i * 10;
  if (i === WA_OLD && scene === 'work-all') return railWs('autumn-relay', 'Autumn Relay', 'done', [waMerged(70421, 'Copper Finch')], o);
  if (i === 0 && rich) { const units = waDetailUnits(open.filter(x => x.unit_key === WA_UNIT));
    return ws(open.length ? 'needs_you' : 'waiting', units, { paused: true, status_label: 'Paused', tone: 'muted', planned_units: 24, dependency_plan: waDetailPlan(units), ...asked(open) }); }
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
const waServed = ({ work_group: group, work_doubt: _doubt, ...w }) => ({ dependency_plan: null, ...w, finished: group === 'finished' && !w.paused && w.needs_you_count === 0 });

/** What became of the 4th, 6th, 9th, 12th and 15th entry in `work-done-partial`: `[outcome, reason]`; the rest are closed. */
const WA_OUTCOMES = { 3: ['changed', 'It changed since the review. It is still finished: review it again.'], 5: ['already_done', null], 8: ['refused', '1 Card is not finished.'],
  11: ['not_found', 'There is no such Workstream any more.'], 14: ['unreadable', "Factonio's stores could not be read or written, so it is not confirmed as Done. Check the Decision Trail."] };
const WA_WORKER = 'Only the owner can mark work Done. Nothing can be confirmed from a worker.';

/** A scene of this page on the dashboard: `{answer}` (its `__fcV2Scene`), else undefined. */
const WA_SCENES = ['work-active', 'work-detail', 'work-all', 'work-done', 'work-done-partial', 'work-done-worker'];
export function workActiveScene(scene) {
  if (!WA_SCENES.includes(scene)) return undefined;
  const settled = new Set();
  const paused = new Map();  // slug -> what a Pause or Resume sent here left
  const became = new Map();  // slug -> what a confirmation sent here made of it
  const orchard = () => [waRetry().item, WA_REJECTION, WA_ASK].filter(i => !settled.has(i.kind));
  const items = () => [...orchard(), waPlan(waSlug(1)), WA_LEGEND, WA_HARNESS];
  const held = scene === 'work-done-worker' ? WA_WORKER : null;
  let reviewed = null;  // the entries of the review served last
  const settle = (w) => { const { work_group: _group, ...open } = w; const how = became.get(w.workstream);
    return ['done', 'already_done'].includes(how) ? { ...open, status: 'done', status_label: RAIL_LABEL.done, tone: RAIL_TONE.done } : how === 'refused' ? open : w; };
  const confirm = () => { if (held) return wkRefuse(403, 'forbidden', 'Marking work Done is owner-only: it cannot be confirmed from a Factonio worker.');
    const results = (reviewed ?? workDoneReview('').entries).map(({ workstream, title }, i) => { const [outcome, reason] = (scene === 'work-done-partial' && WA_OUTCOMES[i]) || ['done', null];
      return { workstream, title, outcome, reason, decision_id: reason === null ? `d_synthetic_${i}` : null }; });
    for (const r of results) became.set(r.workstream, r.outcome);
    return { complete: results.every(r => r.reason === null), results }; };
  const all = () => Array.from({ length: 150 }, (_, i) => waWorkstream(i, orchard(), scene)).filter(w => became.get(w.workstream) !== 'not_found').map(settle).map(w => { const now = paused.get(w.workstream);
    return now === undefined ? w : { ...w, paused: now, status_label: now ? 'Paused' : RAIL_LABEL[w.status], tone: now ? 'muted' : RAIL_TONE[w.status] }; });
  const detail = (w) => { const c = waRetry(); const open = w.workstream === WA_WS ? orchard() : [];
    const retry = open.some(i => i.kind === 'retry_limit_decision');
    return railDetail({ ...waServed(w), ...(w.work_doubt ? { uncertain_note: w.work_doubt } : {}) }, w.workstream !== WA_WS ? {} : { [WA_UNIT]: { served: { rounds: c.rounds, checks: RAIL_MECH_PASS, retry_limit: retry ? c.step : null,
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
    if (route === '/v2/work/done-review') { const review = workDoneReview(query, held); reviewed = review.entries; return review; }
    if (route === '/v2/work/done') return confirm();
    if (route === '/countersign') return record('review_rejection', { ok: true, countersign: { id: 'd_synthetic' }, reconciled: null });
    if (route === '/retry-decision') return record('retry_limit_decision', { ok: true, decision_id: 'd_synthetic', choice: 'complete_fix', assessment_card_id: RL_ASSESS, workstream: WA_WS, unit: 'collect-readings', notified: true, message: 'Decision recorded.' });
    if (route === '/status') return { ...V2_STATUS, capabilities: [...V2_CAPABILITIES, 'v2_work_done', 'v2_work_done_review', 'workstream_pause', 'workstream_resume'], attention: { ...V2_ATTENTION, need_you_count: inbox.summary.need_you_count, running_count: 7, audit_count: 0, maintenance_count: 1, preview: inbox.summary.preview } };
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
/** `[<scene> <path>, [model, payload]]` of its reads (validated like `V2_SCHEMAS`). */
export const workActiveSceneFixtures = () => WA_SCENES.flatMap(scene => {
  const before = globalThis.__fcV2Scene;
  const { answer } = workActiveScene(scene);
  globalThis.__fcV2Scene = answer;
  try {
    return [['/status', 'StatusResponse'], ['/v2/work/active', 'WorkActiveResponse'], ['/v2/work/active?repo=orchard', 'WorkActiveResponse'], ['/v2/work/all', 'WorkAllResponse'], ['/v2/work/all?q=%2370421&tz=Europe%2FLisbon', 'WorkAllResponse'], ['/v2/inbox?scope=global', 'InboxResponse'],
      ['/v2/work/done-review', 'WorkDoneReviewResponse'], ['/v2/work/done-review?repo=orchard', 'WorkDoneReviewResponse'], ['/v2/workstreams?scope=global', 'WorkstreamListResponse'], ['/v2/repos', 'ReposResponse'], [`/v2/workstreams/${WA_WS}`, 'WorkstreamDetailResponse'], [`/v2/workstreams/${waSlug(20)}`, 'WorkstreamDetailResponse'],
      ...(scene === 'work-done-worker' ? [] : [['/v2/work/done', 'WorkDoneResponse']])]
      .map(([path, model]) => [`${scene} ${path}`, [model, v2Fixture(path)]]);
  } finally { globalThis.__fcV2Scene = before; }
});
"""
