"""README capture harness: the `?tab=insights&scene=insights-<name>` dashboard scenes of Insights (QA, synthetic).

Appended to `/__harness/mock-data.js` (it reuses that module's Insights fixtures). Every scene renders the real
`InsightsView` against one answer of `GET /status` / `GET /v2/insights`; the page's mocked requests are listed in
order in `window.__harnessRequests` (`bootPlugin`).
"""

from __future__ import annotations

import json

# The scene names (`?scene=insights-<name>`), in capture order:
# `legacy` an older backend without `v2_insights_performance` (it rejects the new query options);
# `loading` the `performance=1` request never settles; `empty` no samples or quality activity in any range;
# `calls-unavailable` the per-call series are `unavailable` and `step_seconds` is `partial`;
# `error` each scope's first `performance=1` request fails as a retryable `503 store_unavailable` (its retry and any
# request without `performance=1` answer normally);
# `refresh-error` each scope loads, then the live feed's long poll reports an `insights` change (about 1 s after that
# first answer) and the page's own refresh of the same scope fails as a retryable `503`: the earlier plots stay, with
# the stale-content note (every later request of a loaded scope fails too).
# `plots-only` a backend that serves performance but no `v2_insights_detail` (selection marks a period, no detail read);
# `stale` the first detail read answers `409 stale_snapshot` and every later summary serves a new snapshot, held until
# `window.__release()` (so the stale notice shows while the summary the 409 invalidated is refetched).
INSIGHTS_SCENES = ("legacy", "loading", "empty", "calls-unavailable", "error", "refresh-error", "plots-only", "stale")

INSIGHTS_SCENES_JS = f"\nexport const INSIGHTS_SCENES = {json.dumps([f'insights-{s}' for s in INSIGHTS_SCENES])};" + r"""
// ===== v2 fixtures: `?scene=insights-<name>` (Insights states) =====
const INSIGHTS_CALL_METRICS = ['call_seconds', 'output_tokens_per_call', 'calls_per_run'];
/** Series `s` with no numeric evidence: every point and the window `state`, count 0, null statistics. */
const perfNone = (s, state) => ({ ...s, state, count: 0, median: null, p90: null, previous_median: null, change_pct: null,
  points: s.points.map(p => ({ ...p, state, count: 0, median: null, p90: null })) });
/** Series `s` where some samples lack the measurement: `partial`, odd measured points `partial` too. */
const perfPartial = (s) => ({ ...s, state: 'partial', points: s.points.map((p, i) => (p.count > 0 && i % 2 ? { ...p, state: 'partial' } : p)) });
const zeroBucket = ({ start_ms, end_ms }) => ({ start_ms, end_ms, code_check: { pass: 0, total: 0 }, behavior_check: { pass: 0, total: 0 },
  escapes: { escaped: 0, verified: 0 }, retries: { retries: 0, units: 0 }, workstreams_started: 0 });
/** `v2Insights(query)` with no activity: zero buckets, null tiles, no phase durations, every series `empty`. */
function insightsEmpty(query) {
  const full = v2Insights(query);
  // Rates have no denominator; the started-workstreams count (denominator 1) is a real 0.
  const tiles = full.tiles.map(t => ({ ...t, value: t.key === 'workstreams_count' ? 0 : null, previous: null, delta: null, numerator: 0,
    denominator: t.key === 'workstreams_count' ? 1 : 0 }));
  const empty = { ...full, buckets: full.buckets.map(zeroBucket), tiles, phase_durations: [] };
  return full.performance ? { ...empty, performance: { ...full.performance, series: full.performance.series.map(s => perfNone(s, 'empty')) } } : empty;
}
/** `v2Insights(query)` whose call observations could not be read: per-call series `unavailable`, steps `partial`. */
function insightsCallsUnavailable(query) {
  const full = v2Insights(query);
  if (!full.performance) return full;
  const series = full.performance.series.map(s => (INSIGHTS_CALL_METRICS.includes(s.metric) ? perfNone(s, 'unavailable')
    : s.metric === 'step_seconds' ? perfPartial(s) : s));
  return { ...full, performance: { ...full.performance, series } };
}
/** The `refresh-error` long-poll page: one change to Insights (the feed invalidates every Insights query). */
export const INSIGHTS_REFRESH_EVENTS = { cursor: 'c2', reset: false, events: [{ seq: 2, entity: 'insights', id: '*', version: 'v2' }] };
const storeUnavailable = () => Promise.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'The Insights store is temporarily unavailable; retry.' } } });
/** `?scene=insights-refresh-error`: each scope's first answer is served, every later one fails; the first long poll
 * answers `INSIGHTS_REFRESH_EVENTS` 1 s after the first served answer, later long polls never settle. */
function insightsRefreshError() {
  const served = new Set();
  let loaded;
  const changed = new Promise(resolve => { loaded = resolve; });
  let polled = false;
  return (route, query = '') => {
    if (route === '/v2/events' && query.includes('since=')) {
      if (polled) return new Promise(() => {});
      polled = true;
      return changed.then(() => INSIGHTS_REFRESH_EVENTS);
    }
    if (route !== '/v2/insights') return undefined;
    if (served.has(query)) return storeUnavailable();
    served.add(query);
    setTimeout(loaded, 1000);
    return undefined;
  };
}
const isPerf = (query) => new URLSearchParams(query ?? '').get('performance') === '1';
/** `?scene=insights-stale`: the first detail read is stale; from then on the summary serves snapshot `.2`, once
 * `window.__release()` is called. */
function insightsStale() {
  let moved = false;
  const released = new Promise(resolve => { globalThis.__release = resolve; });
  return (route, query = '') => {
    if (route === '/v2/insights/detail' && !moved) { moved = true; return detailReject(409, 'stale_snapshot', 'The selection changed after it was served; refresh it.'); }
    if (route === '/v2/insights/detail') return v2InsightsDetail(query.replace(/snapshot=[^&]*/u, `snapshot=${encodeURIComponent(v2Insights('performance=1').performance.snapshot)}`));
    if (route !== '/v2/insights' || !moved || !isPerf(query)) return undefined;
    const full = v2Insights(query);
    return released.then(() => ({ ...full, performance: { ...full.performance, snapshot: `${full.performance.snapshot}.2` } }));
  };
}
/** The `__fcV2Scene` answer of `?scene=insights-<name>` (a fresh one per page load); undefined for any other scene. */
export function insightsScene(scene) {
  if (!INSIGHTS_SCENES.includes(scene)) return undefined;
  if (scene === 'insights-refresh-error') return insightsRefreshError();
  if (scene === 'insights-stale') return insightsStale();
  if (scene === 'insights-plots-only') return (route) => (route === '/status' ? { ...V2_STATUS, capabilities: V2_CAPABILITIES.filter(c => c !== 'v2_insights_detail') } : undefined);
  const failed = new Set();
  return (route, query = '') => {
    if (scene === 'insights-legacy' && route === '/status') return { ...V2_STATUS, capabilities: V2_CAPABILITIES.filter(c => c !== 'v2_insights_performance') };
    if (route !== '/v2/insights') return undefined;
    if (scene === 'insights-legacy') return /(^|&)(performance|day|phase|route)=|range=24h/u.test(query) ? httpReject(422, 'Unknown query parameter.') : V2_INSIGHTS;
    if (scene === 'insights-empty') return insightsEmpty(query);
    if (scene === 'insights-calls-unavailable') return insightsCallsUnavailable(query);
    if (!isPerf(query)) return undefined;
    if (scene === 'insights-loading') return new Promise(() => {});
    if (failed.has(query)) return undefined;
    failed.add(query);
    return storeUnavailable();
  };
}
/** `[<scene> <path>, [model, payload]]` for the served (settled, successful) Insights scene answers (validated like `V2_SCHEMAS`). */
export const insightsSceneFixtures = () => [['insights-legacy', 'range=30d', 'InsightsResponse'], ['insights-empty', 'range=30d', 'InsightsResponse'],
  ['insights-empty', 'range=30d&performance=1', 'InsightsPerformanceResponse'], ['insights-empty', 'range=24h&performance=1&day=2026-12-01', 'InsightsPerformanceResponse'],
  ['insights-calls-unavailable', 'range=7d&performance=1', 'InsightsPerformanceResponse'], ['insights-calls-unavailable', 'range=all&performance=1&phase=build', 'InsightsPerformanceResponse']]
  .map(([scene, query, model]) => [`${scene} /v2/insights?${query}`, [model, insightsScene(scene)('/v2/insights', query)]])
  .concat([['insights-refresh-error /v2/events?since=c1', ['EventsResponse', INSIGHTS_REFRESH_EVENTS]]], insightsDetailFixtures());
""" + r"""
// ===== v2 fixtures: `GET /v2/insights/detail` (the default preview's inline comparison, synthetic) =====
// Every plotted worker and Verification point is folded from these contributors, so a comparison agrees with its point.
// Worker runs keep their route's measured throughput (60 output tokens per second, 24 on `vertex`): over the newest
// `INSIGHTS_GROWTH` days output per call rises and call time with it (the output-growth example). Receipts time eight
// checks; over the same days `property-tests` alone slows down (the slow-hook example). Calls older than 21 days expired.
const INSIGHTS_GROWTH = 6;
const DETAIL_ROUTES = [['anthropic', 'claude-opus', 60], ['openai-codex', 'gpt-5-codex', 60], ['vertex', 'gemini-pro', 24]];
const DETAIL_HOOKS = [['compileall', 'static_check', false, 2.6], ['ruff-static', 'static_check', false, 0.4], ['mypy-core', 'static_check', false, 4.5],
  ['property-tests', 'property_test', false, 33], ['tests-python', 'custom', false, 9.5], ['fast-path-formal', 'formal_spec', false, 5.5],
  ['panel-consensus-formal', 'formal_spec', false, 4.6], ['publish-merge-formal', 'formal_spec', true, 6.1]];
const CHECK_METRICS = ['mechanical_seconds', 'formal_seconds'];
/** Count, median and nearest-rank P90 (null when empty), as the server reports them. */
function detailStats(values) {
  const s = [...values].sort((a, b) => a - b), n = s.length;
  if (n === 0) return { count: 0, median: null, p90: null };
  return { count: n, median: round1(n % 2 ? s[n >> 1] : (s[n / 2 - 1] + s[n / 2]) / 2), p90: round1(s[Math.ceil(0.9 * n) - 1]) };
}
const detailReject = (status, code, message) => Promise.reject({ status, body: { detail: { code, message } } });
/** One worker run of bucket `i` (`age` buckets before the newest), contributor `j`: its statistics and calls. */
function detailRun(i, j, age, q) {
  const [route, model, rate] = q.get('route') ? (DETAIL_ROUTES.find(r => r[0] === q.get('route')) ?? DETAIL_ROUTES[0]) : DETAIL_ROUTES[(i + j) % 3];
  const phase = q.get('phase') || Object.keys(PERF_PHASES)[(i + j) % 4];
  const output = Math.round(420 * (PERF_PHASES[q.get('phase')] ?? 1) * (age < INSIGHTS_GROWTH ? 1 + 0.3 * (INSIGHTS_GROWTH - age) : 1) * (0.7 + 0.09 * ((j * 7) % 6) + 0.011 * j));
  const tps = round1(rate * (1 + 0.02 * ((j % 3) - 1))), call = round1(output / tps), calls = 12 + ((i * 3 + j * 7) % 23);
  const run = round1(calls * call + 90 + 15 * (j % 4));
  const expired = age > 21;
  return { phase, route, model, card: `t_${(0x5a000 + i * 97 + j * 13).toString(16)}`, statistics: { run_seconds: run, step_seconds: round1(run / calls), call_seconds: call,
    output_tokens_per_call: output, calls_per_run: calls }, call_state: expired ? 'expired' : 'ok', tokens_per_second: expired ? null : tps,
    distributions: expired ? [] : [{ metric: 'call_seconds', count: calls, median: round1(call * 0.92), p90: round1(call * 1.35), max: round1(call * 1.8) },
      { metric: 'output_tokens', count: calls, median: Math.round(output * 0.92), p90: Math.round(output * 1.3), max: Math.round(output * 1.7) }], hooks: [] };
}
/** One successful receipt of bucket `i`, contributor `j`: every executed check's time (Formal hooks overlap). */
function detailReceipt(i, j, age) {
  const hooks = DETAIL_HOOKS.map(([name, kind, optional, base], k) => ({ name, kind, optional,
    seconds: round1(base * (1 + 0.04 * ((i + j + k) % 5)) * (name === 'property-tests' && age < INSIGHTS_GROWTH ? 1 + 0.6 * (INSIGHTS_GROWTH - age) : 1)) }));
  const formal = hooks.filter(h => h.kind === 'formal_spec');
  const wall = round1(hooks.filter(h => h.kind !== 'formal_spec').reduce((n, h) => n + h.seconds, 0) + Math.max(...formal.map(h => h.seconds)) + 3);
  return { phase: null, route: null, model: null, card: j % 3 === 2 ? null : `t_${(0x7b000 + i * 89 + j * 11).toString(16)}`,
    statistics: { mechanical_seconds: wall, formal_seconds: round1(formal.reduce((n, h) => n + h.seconds, 0)) }, call_state: null, tokens_per_second: null, distributions: [], hooks };
}
/** The contributors of point `i` of `metric` (`count` of them), highest value first, ties by key. */
function detailRows(metric, i, n, count, q, { start_ms, end_ms }) {
  const rows = Array.from({ length: count }, (_, j) => {
    const r = CHECK_METRICS.includes(metric) ? detailReceipt(i, j, n - 1 - i) : detailRun(i, j, n - 1 - i, q);
    const hooks = metric === 'formal_seconds' ? r.hooks.filter(h => h.kind === 'formal_spec') : r.hooks;
    return { ...r, hooks, key: `k${i.toString(16)}${j.toString(16).padStart(2, '0')}${metric.length.toString(16)}`, value: r.statistics[metric],
      ended_ms: start_ms + ((j * 7 + 3) * 60000) % Math.max(1, Math.min(V2_NOW, end_ms) - start_ms) };
  });
  return rows.sort((a, b) => b.value - a.value || (a.key < b.key ? -1 : 1));
}
/** Series `s` over `edges` folded from its contributors (the newest worker point has 26, two detail pages). */
function detailSeries(s, edges, q) {
  const n = edges.length, worker = !CHECK_METRICS.includes(s.metric);
  const points = s.points.map((p, i) => {
    const count = p.count === 0 ? 0 : worker && i === n - 1 ? 26 : p.count;
    return count === 0 ? p : { ...p, count, ...detailStats(detailRows(s.metric, i, n, count, q, p).map(r => r.value)) };
  });
  const ok = points.filter(p => p.count > 0);
  return { ...s, points, ...(ok.length ? detailStats(ok.map(p => p.median)) : {}), count: ok.reduce((t, p) => t + p.count, 0), p90: ok.length ? Math.max(...ok.map(p => p.p90)) : null };
}
/** The served breakdowns of `rows`: worker phase and route · model, or each check; median first, then label. */
function detailGroups(rows, checks) {
  const fold = (by, pairs) => [...pairs.reduce((m, [label, v, kind, optional]) => m.set(label, { kind, optional, v: [...(m.get(label)?.v ?? []), v] }), new Map())]
    .map(([label, g]) => ({ by, label, ...detailStats(g.v), kind: g.kind, optional: g.optional }))
    .sort((a, b) => b.median - a.median || (a.label < b.label ? -1 : 1));
  if (checks) return fold('hook', rows.flatMap(r => r.hooks.map(h => [h.name, h.seconds, h.kind, h.optional])));
  return [...fold('phase', rows.map(r => [r.phase, r.value, null, null])), ...fold('route_model', rows.map(r => [`${r.route} · ${r.model}`, r.value, null, null]))];
}
const contributorOf = (r) => ({ key: r.key, card_id: r.card, ended_ms: r.ended_ms, value: r.value, phase: r.phase, route: r.route, model: r.model });
/** `GET /v2/insights/detail?<query>`: a page of 20 contributors (`cursor`), or one contributor (`key`), of a served point. */
export function v2InsightsDetail(query = '') {
  const q = new URLSearchParams(query);
  const scope = new URLSearchParams([...q].filter(([k]) => ['range', 'repo', 'day', 'phase', 'route'].includes(k)));
  scope.set('performance', '1');
  const summary = v2Insights(scope.toString());
  if (q.get('snapshot') !== summary.performance.snapshot) return detailReject(409, 'stale_snapshot', 'The selection changed after it was served; refresh it.');
  const s = summary.performance.series.find(x => x.metric === q.get('metric'));
  const i = s ? s.points.findIndex(p => String(p.start_ms) === q.get('start_ms')) : -1;
  if (i < 0) return detailReject(422, 'invalid_request', 'metric and start_ms must name a served point.');
  const p = s.points[i], rows = detailRows(s.metric, i, s.points.length, p.count, q, p);
  const head = { snapshot: q.get('snapshot'), metric: s.metric, start_ms: p.start_ms };
  if (q.has('key')) {
    const r = rows.find(x => x.key === q.get('key'));
    if (!r) return detailReject(404, 'not_found', 'No such contributor in this selection.');
    return { ...head, contributor: contributorOf(r), statistics: r.statistics, call_state: r.call_state, distributions: r.distributions, tokens_per_second: r.tokens_per_second, hooks: r.hooks };
  }
  const offset = q.has('cursor') ? Number(q.get('cursor').slice(1)) : 0;
  return { ...head, end_ms: p.end_ms, count: p.count, median: p.median, p90: p.p90, groups: detailGroups(rows, CHECK_METRICS.includes(s.metric)),
    contributors: rows.slice(offset, offset + 20).map(contributorOf), next_cursor: offset + 20 < rows.length ? `c${offset + 20}` : null };
}
/** `[insights-detail <path>, [model, payload]]`: a newest worker point's two pages and an expired run, a receipt with its checks. */
export function insightsDetailFixtures() {
  const summary = v2Insights('range=30d&performance=1'), snap = encodeURIComponent(summary.performance.snapshot);
  const at = (metric, i) => `range=30d&snapshot=${snap}&metric=${metric}&start_ms=${summary.performance.series.find(x => x.metric === metric).points.at(i).start_ms}`;
  const first = v2InsightsDetail(at('output_tokens_per_call', -1)), receipts = v2InsightsDetail(at('mechanical_seconds', -1));
  const old = v2InsightsDetail(at('call_seconds', 0));
  return [['p1', at('output_tokens_per_call', -1), 'InsightsDetailResponse'], ['p2', `${at('output_tokens_per_call', -1)}&cursor=${first.next_cursor}`, 'InsightsDetailResponse'],
    ['run', `${at('output_tokens_per_call', -1)}&key=${first.contributors[0].key}`, 'InsightsContributorResponse'],
    ['expired', `${at('call_seconds', 0)}&key=${old.contributors[0].key}`, 'InsightsContributorResponse'],
    ['receipt', `${at('mechanical_seconds', -1)}&key=${receipts.contributors[0].key}`, 'InsightsContributorResponse'],
    ['formal', at('formal_seconds', -1), 'InsightsDetailResponse']]
    .map(([name, query, model]) => [`insights-detail-${name} /v2/insights/detail?${query}`, [model, v2InsightsDetail(query)]]);
}
"""
