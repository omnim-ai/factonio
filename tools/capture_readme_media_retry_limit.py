"""README capture harness: the QA-only `?scene=retry-limit-<name>` sidebar and dashboard scenes of the Retry
assessment step (served `retry_limit`, its inbox item and the owner's `POST /retry-decision`).

Appended to `/__harness/mock-data.js` after the `retry-<n>` scenes (it reuses their fixture helpers). `retry-limit-all`
serves the Design's eight sidebar Cases (8 not started, 1 assessment running, 2 owner must decide, 3 one more Build
chosen, 4 a different approach with its amendment running, 5 a verification fix chosen, 6 the newest round verifying,
7 the control under its limit) in two Workstreams; `retry-limit-owner` Case 2 alone (the dashboard opens its Unit),
whose `POST /retry-decision` succeeds and then serves the decision as recorded. `retry-limit-today` serves the eight
Cases as an older backend does (no step, item or decision action), `retry-limit-running` Case 1,
`retry-limit-not-started` Case 8, `retry-limit-disabled` Case 2 recommending a different approach without an inventory
(one more Build served disabled), `retry-limit-unknown` Case 2 with a newer server's unknown state and badge,
`retry-limit-decide` Case 2 recommending a Specification change (one more Build served disabled) whose
`POST /retry-decision` records but wakes no session (`notified: false`), and `retry-limit-older` Case 2 as an older
server serves it (each choice still requires a typed Why). Not a production route and not a README capture.
"""

from __future__ import annotations

RETRY_LIMIT_SCENES = ("all", "owner", "today", "running", "not-started", "disabled", "unknown", "decide", "older")

RETRY_LIMIT_SCENES_JS = r"""
// ===== v2 fixtures: `?scene=retry-limit-<name>` (the Retry assessment step) =====
const RL_INSIGHTS = 'omnim-ai-factonio-insights-performance-plo';
const RL_LIMITS = 'omnim-ai-factonio-retry-limit-decisions';
const RL_TITLE = 'Insights 3: performance detail API (stacked on #568)';
const RL_TAXONOMY = { ...VERIFY_TAXONOMY, inbox_kinds: [...VERIFY_TAXONOMY.inbox_kinds, { code: 'retry_limit_decision', label: 'Retry-limit decision' }],
  card_phases: [...VERIFY_TAXONOMY.card_phases, { code: 'assess', label: 'Retry assessment' }] };
const RL_REC = 'Authorize one narrow Build on #571. Bind the canonical selection and cut separately from the data digest inside the existing opaque snapshot, answer 409 stale_snapshot, and add the stale-by-selection and stale-by-cut tests.';
const RL_WHY = 'The four open findings share one cause: the snapshot is derived from the data digest alone. A changed selection or cut is therefore accepted as current, and the stale case is answered with 422 where the Specification requires 409 stale_snapshot. Rounds 7 and 10 each fixed one symptom of it.';
const RL_INV = [
  ['t_c7a1#1', 'Performance detail route', 'A stale snapshot is answered with 422. The Specification requires 409 stale_snapshot.', 'Answer 409 stale_snapshot when the snapshot no longer matches.'],
  ['t_c9b2#1', 'Snapshot', 'The canonical selection is not bound, so a changed selection is accepted as current.', 'Bind the canonical selection inside the existing opaque snapshot.'],
  ['t_c9b2#2', 'Snapshot', 'The cut is folded into the data digest, so a changed cut is not told apart from changed data.', 'Bind the cut separately from the data digest.'],
  ['t_cab3#1', 'Performance detail tests', 'No test covers a snapshot that is stale by selection but current by data.', 'Add the stale-by-selection and stale-by-cut cases.'],
].map(([id, location, violation, fix]) => ({ finding_ids: [id], location, violation, fix }));
const RL_NAMES = { complete_fix: 'One more Build', different_approach: 'A different approach', spec_conflict: 'A Specification change', verification_problem: 'A verification fix' };
const RL_CONSEQUENCE = {
  complete_fix: 'Exactly one Build starts. It must fix the 4 violations the Retry assessment lists below. If verification rejects it, the Retry limit applies again.',
  different_approach: 'No Build starts yet. An amendment first changes the approach inside the Specification. When it is done, Builds start again with a fresh limit of 5 Retries.',
  spec_conflict: 'No Build starts yet. An amendment first changes what the Specification promises. When it is done, Builds start again with a fresh limit of 5 Retries.',
  verification_problem: 'No Build follows this decision. Choose it when a scenario, the environment, the Harness or a measurement is wrong and the Change is not.',
};
const RL_CHOOSE = { complete_fix: 'Choose one more Build', different_approach: 'Choose a different approach', spec_conflict: 'Choose a Specification change', verification_problem: 'Choose a verification fix' };
const RL_ITEM_ID = `retry_limit_decision:${RL_INSIGHTS}:571`;
const RL_RUNNING_ID = `retry_limit_decision:${RL_INSIGHTS}:571r`;
const RL_ASSESS = 't_417e5c9f';
/** The four served choices of one assessment Card (`disabled`: choice codes served disabled, with the plain reason). */
const rlActions = (ws, unit, card, disabled = []) => Object.keys(RL_CHOOSE).map(choice => v2Action({ kind: 'record_retry_decision', label: RL_CHOOSE[choice],
  consequence_label: RL_CONSEQUENCE[choice], enabled: !disabled.includes(choice), endpoint: '/retry-decision',
  disabled_reason: disabled.includes(choice) ? `${RL_NAMES[choice]} cannot be chosen: the assessment lists no complete fix inventory.` : null,
  pins: { repo: V2_REPO, workstream: ws, unit, assessment_card_id: card, expected_run_id: 7, choice }, inputs: [] }));
const rlCard = (id, phase, status, secs, title) => rtCard(phase, status, null, secs, { id, title, model_short: 'claude-opus-5-5' });
const rlAssessed = (status = 'done', outcome = 'complete_fix', o = {}) => {
  const done = status === 'done';
  return { card: rlCard(RL_ASSESS, 'assess', status, done ? rtSecs(2, 13) : 80, '[assess] Retry limit: performance-detail'), after_round: o.after ?? 10,
    outcome: done ? outcome : null, outcome_label: done ? RL_NAMES[outcome] : null, why: done ? RL_WHY : null, recommendation: done ? RL_REC : null,
    inventory: done && outcome === 'complete_fix' ? RL_INV : [], text_truncated: false };
};
const rlStep = (state, status, label, sentence, o = {}) => ({ state, status, label, sentence,
  featured: !['verify', 'build_allowed'].includes(state), assessment: null, decision: null, amendment: null, ...o });
const rlDecision = (choice, why, mins) => ({ id: `d_${choice.slice(0, 6)}${mins}`, choice, choice_label: RL_NAMES[choice], why, decided_ms: V2_NOW - mins * 60000 });
/** Rounds from their AI Verification marks (`fail`: Code Check rejects), each with its Build, checks and receipt. */
const rlRounds = (marks) => marks.map((m, i) => rtRound(i + 1, [rtBuild('done', rtSecs(9 + i, 40)), rtCode('done', m === 'fail' ? 'reject' : 'pass', rtSecs(3, 2)),
  rtBeh('done', m === 'warn' ? 'inconclusive' : 'pass', rtSecs(6, 10))], rtMech(9, 9, rtSecs(1, 31), 'pass')));
const RL_571 = ['pass', 'pass', 'fail', 'fail', 'pass', 'pass', 'fail', 'pass', 'pass', 'fail'];
const rlSummary = (rounds, used, limit) => ({ used, limit, rounds, reruns: 0 });
const rlChange = (n) => rtChange(n);
/** One Case: its unit summary fields, served detail and inbox item (if any). */
const rlUnit = (key, title, o) => ({ key, title, change: rlChange(o.n), featured_stage: 'ai_verification', merge_state: 'held', active_seconds: 0,
  live_anchors_ms: o.live === undefined ? [] : [V2_NOW - o.live * 1000], need: null, status_line: o.line ?? 'AI Verification', ...o.unit });

const RL_CASES = {
  8: () => ({ ws: RL_INSIGHTS, key: 'pr:571', title: RL_TITLE, n: 571, spine: [P, P, 'fail', 'pending'], rounds: rlRounds(RL_571),
    unit: { state: 'attention', badge: 'Rejected', tone: 'bad', activity: 'attention', retry_summary: rlSummary(RL_571, 9, 5) },
    step: rlStep('not_started', 'pending', 'Not started', 'It starts when the orchestrator next asks for a Build. No Build starts until it finishes and you decide.') }),
  1: () => ({ ws: RL_INSIGHTS, key: 'pr:571', title: RL_TITLE, n: 571, spine: [P, P, 'fail', 'pending'], rounds: rlRounds(RL_571), live: 80,
    unit: { state: 'running', badge: 'Assessing', tone: null, activity: 'running', retry_summary: rlSummary(RL_571, 9, 5) },
    step: rlStep('assessment', 'running', 'Running', 'It reviews why 9 Retries did not pass. No Build starts until it finishes and you decide.', { assessment: rlAssessed('running') }),
    item: { ...railItem(RL_RUNNING_ID, 'retry_limit_decision', false, RL_TITLE, { workstream: RL_INSIGHTS, unit_key: 'pr:571', card_id: RL_ASSESS, ago: 1,
      sentence: 'The Retry assessment is running. You decide what happens next when it finishes.' }), intervention: null, lane: 'handled', reason: null,
      lane_reason: 'The Retry assessment is running. You decide what happens next when it finishes.' } }),
  2: (outcome = 'complete_fix') => {
    const disabled = outcome === 'complete_fix' ? [] : ['complete_fix'];
    const label = `Recommends ${RL_NAMES[outcome][0].toLowerCase()}${RL_NAMES[outcome].slice(1)}`;
    const sentence = outcome === 'complete_fix' ? 'It lists 4 violations for that Build to fix. No Build starts until you decide.' : 'No Build starts until you decide.';
    const land = v2Action({ kind: 'land_change', label: 'Land #571', consequence_label: 'Merges change 571 of omnim-ai/factonio (squash).', endpoint: '/land-change', enabled: false,
      disabled_reason: 'The unit is not ready to land (Rejected).', confirmation: 'hold_or_sha', pins: { repo: 'omnim-ai/factonio', change_id: 571, expected_head_sha: V2_HEAD, method: 'squash', workstream: RL_INSIGHTS } });
    const choices = rlActions(RL_INSIGHTS, 'performance-detail', RL_ASSESS, disabled);
    const actions = [land, ...choices];
    return { ws: RL_INSIGHTS, key: 'pr:571', title: RL_TITLE, n: 571, spine: [P, P, 'fail', 'pending'], rounds: rlRounds(RL_571), actions,
      unit: { state: 'attention', badge: 'Rejected', tone: 'bad', activity: 'needs_you', need: { item_id: RL_ITEM_ID, kind: 'retry_limit_decision' }, retry_summary: rlSummary(RL_571, 9, 5) },
      step: rlStep('owner_decision', 'warn', label, sentence, { assessment: rlAssessed('done', outcome) }),
      item: { ...railItem(RL_ITEM_ID, 'retry_limit_decision', true, RL_TITLE, { workstream: RL_INSIGHTS, unit_key: 'pr:571', card_id: RL_ASSESS, ago: 46,
        context: RL_TITLE, sentence: 'Retry limit: choose what happens next' }), actions: choices, lane: 'needs_you', lane_reason: null, reason: 'Retry limit: choose what happens next',
        intervention: { ...gateBrief(RL_ITEM_ID, 'land_change', 'Retry limit reached: decide what happens to this Unit', V2_REPO), type: 'decision',
          why: 'Round 10 was rejected after 9 Retries; the Retry limit is 5 Retries.', who_can_act: 'The owner, in the dashboard, with `hermes factonio retry-decision` or the approval-gated `factonio_record_retry_decision` tool.',
          recommendation: { option_id: outcome, why: RL_REC } } } };
  },
  3: () => {
    const marks = [...RL_571, 'running'];
    return { ws: RL_INSIGHTS, key: 'pr:571', title: RL_TITLE, n: 571, spine: ['running', 'pending', 'pending', 'pending'], live: rtSecs(3, 10),
      rounds: [...rlRounds(RL_571), rtRound(11, [rtBuild('running', rtSecs(3, 10))], null)], line: 'Build',
      unit: { state: 'running', badge: 'Building', tone: 'info', activity: 'running', featured_stage: 'build', retry_summary: rlSummary(marks, 10, 5) },
      step: rlStep('build_allowed', 'pass', 'You chose: one more Build', 'This is the one Build your decision allows. It must fix all 4 listed violations.',
        { assessment: rlAssessed(), decision: rlDecision('complete_fix', 'One cause explains all four findings. One more narrow Build costs less than a new approach.', 12) }) };
  },
  4: () => {
    const marks = ['fail', 'fail', 'warn', 'fail'];
    const amendment = rlCard('t_am566', 'define', 'running', rtSecs(4, 5), '[define] Amend the approach: assessment handoff');
    return { ws: RL_LIMITS, key: 'pr:566', title: 'Assessment handoff after the last Retry', n: 566, spine: [P, P, 'fail', 'pending'], rounds: rlRounds(marks), live: rtSecs(4, 5),
      unit: { state: 'running', badge: 'Amending', tone: null, activity: 'running', retry_summary: rlSummary(marks, 3, 3) },
      step: rlStep('amendment', 'pending', 'You chose: a different approach', 'No Build starts until the amendment is done. Then the Retry limit starts fresh.',
        { assessment: rlAssessed('done', 'different_approach', { after: 4 }), amendment,
          decision: rlDecision('different_approach', 'Three Retries patched the same handoff path. Move the handoff into the Build guard instead.', 9) }) };
  },
  5: () => {
    const marks = ['warn', 'warn', 'warn', 'warn'];
    return { ws: RL_LIMITS, key: 'pr:529', title: 'Journey acceptance for Retry', n: 529, spine: [P, P, 'warn', 'pending'], rounds: rlRounds(marks),
      unit: { state: 'attention', badge: 'Inconclusive', tone: 'warn', activity: 'waiting', retry_summary: rlSummary(marks, 3, 3) },
      step: rlStep('stopped', 'skipped', 'You chose: a verification fix', 'No Build follows your decision. The problem to fix is in verification, not in this Change.',
        { assessment: rlAssessed('done', 'verification_problem', { after: 4 }),
          decision: rlDecision('verification_problem', 'The journey scenario times out on a cold cache in every round. The Change is fine; the scenario is not.', 120) }) };
  },
  6: () => {
    const marks = ['fail', 'fail', 'warn', 'running'];
    const rounds = [...rlRounds(marks.slice(0, 3)), rtRound(4, [rtBuild('done', rtSecs(14, 2)), rtCode('done', 'pass', rtSecs(2, 50)), rtBeh('running', null, rtSecs(3, 12))], rtMech(9, 9, rtSecs(1, 26), 'pass'))];
    return { ws: RL_LIMITS, key: 'pr:565', title: 'Owner decision on the Retry limit', n: 565, spine: [P, P, 'running', 'pending'], rounds, live: rtSecs(20, 4),
      unit: { state: 'running', badge: 'Verifying', tone: 'info', activity: 'running', retry_summary: rlSummary(marks, 3, 3) },
      step: rlStep('verify', 'pending', 'If this round is rejected', 'The last Retry the limit allows. If it is rejected, the assessment runs, then you decide.') };
  },
  7: () => {
    const marks = ['fail', 'running'];
    const rounds = [...rlRounds(['fail']), rtRound(2, [rtBuild('done', rtSecs(8, 4)), rtCode('running', null, rtSecs(2, 1))], rtMech(9, 9, rtSecs(1, 20), 'pass'))];
    return { ws: RL_LIMITS, key: 'pr:563', title: 'Decision Trail row for the Retry limit', n: 563, spine: [P, P, 'running', 'pending'], rounds, live: rtSecs(6, 48),
      unit: { state: 'running', badge: 'Verifying', tone: 'info', activity: 'running', retry_summary: rlSummary(marks, 1, 3) }, step: null };
  },
};

/** A newer server's Case 2: a state and a badge this client does not know, served words only. */
const rlUnknown = (c) => ({ ...c, actions: [], item: undefined, unit: { ...c.unit, badge: 'Reconciling', activity: 'attention', need: null },
  step: rlStep('reconciling', 'pending', 'Reconciling with the Ledger', 'A newer step this Desktop does not know. It shows the served words only.') });
/** An older backend's Case: no step, no Retry item or decision action, no `Assessing` / `Amending` badge. */
const rlToday = (c) => ({ ...c, step: undefined, item: undefined, actions: [],
  unit: { ...c.unit, badge: ['Assessing', 'Amending'].includes(c.unit.badge) ? 'Rejected' : c.unit.badge, tone: c.unit.tone ?? 'bad', need: null,
    activity: c.unit.activity === 'needs_you' ? 'attention' : c.unit.activity, ...(c.unit.badge === 'Assessing' || c.unit.badge === 'Amending' ? { state: 'attention', activity: 'attention' } : {}) } });

/** `[[workstream, title, status, [case, variant]...]]` per scene. */
const RL_LAYOUT = {
  all: [[RL_INSIGHTS, 'Insights performance', 'needs_you', [8, 1, 2, 3]], [RL_LIMITS, 'Retry limit decisions', 'in_progress', [4, 5, 6, 7]]],
  owner: [[RL_INSIGHTS, 'Insights performance', 'needs_you', [2]]],
  today: [[RL_INSIGHTS, 'Insights performance', 'attention', [8, 1, 2, 3]], [RL_LIMITS, 'Retry limit decisions', 'in_progress', [4, 5, 6, 7]]],
  running: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [1]]],
  'not-started': [[RL_INSIGHTS, 'Insights performance', 'attention', [8]]],
  disabled: [[RL_INSIGHTS, 'Insights performance', 'needs_you', [2]]],
  unknown: [[RL_INSIGHTS, 'Insights performance', 'attention', [2]]],
  decide: [[RL_INSIGHTS, 'Insights performance', 'needs_you', [2]]],
  older: [[RL_INSIGHTS, 'Insights performance', 'needs_you', [2]]],
};
const RL_WHY_INPUT = [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }];
/** An older server's Case 2: each choice pins no assessed run and still requires a typed Why. */
const rlOlder = (c) => {
  const old = (a) => (a.kind === 'record_retry_decision'
    ? { ...a, pins: Object.fromEntries(Object.entries(a.pins).filter(([k]) => k !== 'expected_run_id')), inputs: RL_WHY_INPUT } : a);
  return { ...c, actions: c.actions.map(old), item: { ...c.item, actions: c.item.actions.map(old) } };
};

/** One Case of `name`, with its unique key in `retry-limit-all` (Cases 8, 1, 2 and 3 are one Unit at four moments). */
function rlCase(name, n, decided) {
  const made = n === 2 && name === 'disabled' ? RL_CASES[2]('different_approach') : n === 2 && name === 'decide' ? RL_CASES[2]('spec_conflict')
    : n === 2 && decided && name === 'owner' ? RL_CASES[3]() : RL_CASES[n]();
  const c = name === 'today' ? rlToday(made) : name === 'unknown' ? rlUnknown(made) : name === 'older' ? rlOlder(made) : made;
  if (RL_LAYOUT[name][0][3].length === 1 || c.ws !== RL_INSIGHTS || n === 2) return c;
  const key = `${c.key}-case${n}`;
  return { ...c, key, ...(c.item ? { item: { ...c.item, unit_key: key } } : {}) };
}
const rlSummaryOf = (step) => step == null ? step : { state: step.state, status: step.status, label: step.label, sentence: step.sentence, featured: step.featured };

function rlState(name, decided) {
  rtId = 0;
  const items = [];
  const cases = {};
  const wss = RL_LAYOUT[name].map(([ws, title, status, ns]) => {
    const units = ns.map(n => {
      const c = rlCase(name, n, decided);
      cases[c.key] = c;
      if (c.item) items.push(c.item);
      const extra = c.step === undefined ? {} : { retry_limit: rlSummaryOf(c.step) };
      return { ...railUnit(c.key, c.title, c.unit.state, c.spine, { live: c.live }), ...rlUnit(c.key, c.title, c), ...extra };
    });
    const needs = units.filter(u => u.need).map(u => ({ item_id: u.need.item_id, kind: u.need.kind, title: u.title, unit_key: u.key }));
    return railWs(ws, title, needs.length > 0 ? 'needs_you' : status, units, { needs_you_count: needs.length, needs });
  });
  const details = Object.fromEntries(wss.map(w => [`/v2/workstreams/${w.workstream}`, railDetail(w, Object.fromEntries(w.units.map(u => {
    const c = cases[u.key];
    const served = { checks: rtChecks(rtMech(9, 9, rtSecs(1, 31), 'pass')), rounds: c.rounds, actions: c.actions ?? [], specialist_review: null,
      ...(c.step === undefined ? {} : { retry_limit: c.step }) };
    return [u.key, { served }];
  })))]));
  if (name !== 'today') for (const d of Object.values(details)) d.units = d.units.map(u => (u.retry_limit === undefined ? { ...u, retry_limit: null } : u));
  return { list: railList('session', wss), details, inbox: railInbox('session', items) };
}

/** `?scene=retry-limit-<name>` (`page`: `sidebar` or `dashboard`): its `__fcV2Scene` answer, the stored rail choices,
 * the dashboard's Inspector route and the `POST /retry-decision` answer (owner scene: the decision then reads as
 * recorded); else undefined. */
export function retryLimitScene(scene, page = 'sidebar') {
  const name = String(scene ?? '').replace(/^retry-limit-/u, '');
  if (!String(scene ?? '').startsWith('retry-limit-') || !Object.hasOwn(RL_LAYOUT, name)) return undefined;
  let decided = false;
  let state = rlState(name, decided);
  const answer = (route, query = '') => {
    const q = new URLSearchParams(query);
    if (route === '/retry-decision') {
      if (!['owner', 'decide', 'older'].includes(name) || decided) return Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'A decision is already recorded on this Retry assessment.' } } });
      decided = true;
      state = rlState(name, decided);
      const base = { ok: true, decision_id: 'd_complete12', choice: 'complete_fix', assessment_card_id: RL_ASSESS, workstream: RL_INSIGHTS, unit: 'performance-detail' };
      if (name === 'older') return base;
      return name === 'decide'
        ? { ...base, choice: 'spec_conflict', notified: false, message: "Decision recorded, but Factonio could not wake the Workstream's session: tell the Workstream's session to continue." }
        : { ...base, notified: true, message: "Decision recorded. The Workstream's session was asked to continue with it." };
    }
    if (route === '/v2/meta/taxonomy') return RL_TAXONOMY;
    if (route === '/v2/workstreams') return q.has('status') ? railList('global', []) : state.list;
    if (route === '/v2/inbox') return q.get('scope') === 'session' ? state.inbox : { ...state.inbox, scope: 'global' };
    return state.details[route];
  };
  return { answer, page, href: `?tab=work&ws=${RL_INSIGHTS}&unit=${encodeURIComponent('pr:571')}`, stored: { 'rail.disclosure': [], 'rail.filter': 'all' } };
}
/** `[retry-limit-<name> <path>, [model, payload]]` for every scene path a current server could serve (validated like
 * `V2_SCHEMAS`; `unknown` is a newer server's and stays out). */
export const retryLimitSceneFixtures = () => Object.keys(RL_LAYOUT).filter(n => n !== 'unknown').flatMap(name => {
  const { answer } = retryLimitScene(`retry-limit-${name}`);
  const paths = [['/v2/workstreams', 'scope=session', 'WorkstreamListResponse'], ['/v2/inbox', 'scope=session', 'InboxResponse'], ['/v2/meta/taxonomy', '', 'TaxonomyResponse'],
    ...answer('/v2/workstreams', 'scope=session').workstreams.map(w => [`/v2/workstreams/${w.workstream}`, '', 'WorkstreamDetailResponse'])];
  return paths.map(([route, query, model]) => [`retry-limit-${name} ${route}${query ? `?${query}` : ''}`, [model, servedPayload(answer(route, query))]]);
});
"""
