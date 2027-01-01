"""QA sidebar and dashboard scenes for the Retry assessment and the owner's question.

`retry-limit-all` shows eight cases: not started, running, awaiting the owner, one more Build,
an amendment, a verification fix, a round still verifying and a control under its limit.
`owner` opens the question alone. `disabled` and `decide` explain why one more Build is missing;
`decide` shows an answer whose delivery is unconfirmed. `unknown` exercises a future state.
"""

RETRY_LIMIT_SCENES_JS = r"""
// ===== v2 fixtures: `?scene=retry-limit-<name>` (the Retry assessment step) =====
const RL_INSIGHTS = 'omnim-ai-factonio-insights-performance-plo';
const RL_LIMITS = 'omnim-ai-factonio-retry-limit-decisions';
const RL_TITLE = 'Insights 3: performance detail API (stacked on #568)';
const QUESTION_KIND = { code: 'decision', label: 'Owner question' };
const RL_TAXONOMY = { ...VERIFY_TAXONOMY, inbox_kinds: [...VERIFY_TAXONOMY.inbox_kinds, { code: 'retry_assessment', label: 'Retry assessment' }, QUESTION_KIND],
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
/** The Inbox offers the choices. Desktop reads the same question by id even after it leaves the Inbox. */
function ownerQuestion(id, question, digest, title, refs, headline, why, choices, recommended, sentence = headline) {
  const item = railItem(id, 'decision', true, title, { ...refs, sentence });
  const options = choices.map(([code, label, consequence]) => ({ id: code, label, consequence, recommended: code === recommended }));
  const actions = options.map(o => v2Action({ kind: 'decide', label: o.label, consequence_label: o.consequence, endpoint: '/v2/decide',
    pins: { stream: item.workstream, question, option: o.id, digest },
    inputs: [{ name: 'note', label: 'Note (optional)', type: 'multiline', required: false, max_length: 4000, initial: null }] }));
  return { ...item, lane: 'needs_you', lane_reason: null, reason: sentence, actions,
    intervention: { ...item.intervention, type: 'decision', headline, why, options, goal: null, answer: null } };
}
function reviewQuestion(suffix, refs, headline, reason, findings) {
  const item = ownerQuestion(`decision-${suffix.padStart(16, '0')}`, `e_${suffix.padStart(12, '0')}`, suffix.padStart(64, '0'),
    headline, refs, headline, `${findings}\nThe original verdict stays on the record.\nBlocked: This review has not passed.`, [
      ['accept_review', 'Accept review', 'Accept responsibility for this round only. This does not publish, land or waive any other check.'],
      ['leave_review', 'Leave it', 'Keep the rejection in force. You can still accept it later.'],
    ], 'leave_review');
  item.reason = reason;
  Object.assign(item.actions[0].inputs[0], { required: true, label: 'Note' });
  return item;
}
function questionRoutes(item, recorded, delivered = true, paused = () => false) {
  let saved;
  return route => {
    if (item && route === `/v2/questions/${item.actions[0].pins.question}`) {
      const view = { ...item, title: item.intervention.headline, card_id: null, unit_key: null };
      if (!saved) return paused() ? { ...view, sentence: 'This Workstream is paused. You can answer now. Notification waits until it resumes.' } : view;
      return { ...view, needs_you: false, lane: 'handled', reason: null, actions: [],
        sentence: paused() ? 'This Workstream is paused. Notification waits until it resumes.' : delivered ? 'The asking session was notified.' : 'Delivery to the asking session is not confirmed yet.',
        intervention: { ...item.intervention, answer: { option_id: saved.option, label: saved.label } } };
    }
    if (route !== '/v2/decide') return undefined;
    const body = globalThis.__harnessRequests?.at(-1)?.body;
    const chosen = item?.actions.find(a => Object.entries(a.pins).every(([k, v]) => body?.[k] === v));
    const note = body?.note ?? '';
    if (!chosen || body.confirmed !== true || (saved && (saved.option !== body.option || saved.note !== note))) {
      return Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'What you reviewed changed or was already decided; nothing was recorded. Review it again.' } } });
    }
    const replayed = !!saved;
    if (!saved) {
      saved = { id: 'e_41ce7edd0123', option: body.option, label: chosen.label, note };
      recorded(saved);
    }
    return { ok: true, decision_id: saved.id, workstream: item.workstream, replayed,
      message: replayed ? 'This decision was already recorded; nothing new was written.' : 'Decision recorded.' };
  };
}
const RL_RUNNING_ID = 'retry_assessment-95f20ebbfc5ea9bb';
const RL_ASSESS = 't_417e5c9f';
const RL_RUNNING = 'The Retry assessment is running. You decide what happens next when it finishes.';
const RL_RECOMMEND = { complete_fix: RL_REC, different_approach: 'Separate snapshot validation from the detail route.',
  spec_conflict: 'Clarify when a changed selection makes a snapshot stale.', verification_problem: 'Correct the verification scenario.' };
const RL_TARGET = { title: RL_TITLE, unit: 'performance-detail', number: 571, head: V2_HEAD, workstream: RL_INSIGHTS, unit_key: 'pr:571', repo: 'omnim-ai/factonio', ago: 46 };
const RL_TERMS = { complete_fix: ['decision-8a33fdc74974479f', 'e_417e5c9f0571', 'a'.repeat(64)],
  different_approach: ['decision-f07019e06fd94ab1', 'e_417e5c9f0572', 'b'.repeat(64)], spec_conflict: ['decision-89de528fdde4623a', 'e_417e5c9f0573', 'c'.repeat(64)] };
function rlQuestion(outcome, target = RL_TARGET) {
  const [id, question, digest] = target === RL_TARGET ? RL_TERMS[outcome] : [target.id, target.question, target.digest];
  const choices = [['different_approach', 'Try another approach', 'Start one amendment. Build waits until the amendment is done.'],
    ['spec_conflict', 'Change the request', 'Start one amendment. Build waits until the amendment is done.'],
    ['verification_problem', 'Fix the check', 'Start no Card. Verification needs attention instead of another Build.']];
  let why = 'Round 10 was rejected after 9 Retries; the Retry limit is 5 Retries.';
  if (outcome === 'complete_fix') choices.unshift(['complete_fix', 'One more Build', 'Start one Build with the complete fix inventory.']);
  else why += ' One more Build is not offered: the assessment lists no complete fix inventory.';
  const recommendation = RL_RECOMMEND[outcome].replace('#571', `#${target.number}`);
  return ownerQuestion(id, question, digest, target.title, { ...target, card_id: RL_ASSESS }, `Repairs stopped for ${target.unit}. What should happen next?`,
    `${why}\n${RL_WHY}\nRecommendation: ${recommendation}\nchange #${target.number} at ${target.head}. Blocked: No further repair starts until you decide.`,
    choices, outcome, 'Retry limit: choose what happens next');
}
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
    item: { ...railItem(RL_RUNNING_ID, 'retry_assessment', false, RL_TITLE, { workstream: RL_INSIGHTS, unit_key: 'pr:571', card_id: RL_ASSESS, ago: 1,
      sentence: RL_RUNNING, context: RL_RUNNING }), lane: 'handled', reason: null, lane_reason: RL_RUNNING } }),
  2: (outcome = 'complete_fix') => {
    const item = rlQuestion(outcome);
    const label = `Recommends ${RL_NAMES[outcome][0].toLowerCase()}${RL_NAMES[outcome].slice(1)}`;
    const sentence = outcome === 'complete_fix' ? 'It lists 4 violations for that Build to fix. No Build starts until you decide.' : 'No Build starts until you decide.';
    const land = v2Action({ kind: 'land_change', label: 'Land #571', consequence_label: 'Merges change 571 of omnim-ai/factonio (squash).', endpoint: '/land-change', enabled: false,
      disabled_reason: 'The unit is not ready to land (Rejected).', confirmation: 'hold_or_sha', pins: { repo: 'omnim-ai/factonio', change_id: 571, expected_head_sha: V2_HEAD, method: 'squash', workstream: RL_INSIGHTS } });
    const rounds = rlRounds(RL_571);
    const assessment = { ...rlAssessed('done', outcome), recommendation: RL_RECOMMEND[outcome] };
    return { ws: RL_INSIGHTS, key: 'pr:571', title: RL_TITLE, n: 571, spine: [P, P, 'fail', 'pending'], rounds, actions: [land], item,
      unit: { state: 'attention', badge: 'Rejected', tone: 'bad', activity: 'needs_you', need: { item_id: item.id, kind: item.kind }, retry_summary: rlSummary(RL_571, 9, 5) },
      step: rlStep('owner_decision', 'warn', label, sentence, { assessment }) };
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

const RL_LAYOUT = {
  all: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [8, 1, 2, 3]], [RL_LIMITS, 'Retry limit decisions', 'in_progress', [4, 5, 6, 7]]],
  owner: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [2]]],
  running: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [1]]],
  'not-started': [[RL_INSIGHTS, 'Insights performance', 'attention', [8]]],
  disabled: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [2]]],
  unknown: [[RL_INSIGHTS, 'Insights performance', 'attention', [2]]],
  decide: [[RL_INSIGHTS, 'Insights performance', 'in_progress', [2]]],
};

/** Cases 8, 1, 2 and 3 are one Unit at four moments. Only Case 2 has a question. */
function rlCase(name, n, saved) {
  if (n === 2) {
    const c = RL_CASES[2]({ disabled: 'different_approach', decide: 'spec_conflict' }[name]);
    if (name === 'unknown') return rlUnknown(c);
    if (!saved) return c;
    const next = RL_CASES[{ complete_fix: 3, different_approach: 4, spec_conflict: 4, verification_problem: 5 }[saved.option]]();
    const decision = { ...rlDecision(saved.option, saved.note, 0), id: saved.id };
    const step = { ...next.step, assessment: c.step.assessment, decision, label: `You chose: ${decision.choice_label[0].toLowerCase()}${decision.choice_label.slice(1)}` };
    if (step.amendment) step.amendment = { ...step.amendment, title: '[define] Amend performance detail' };
    if (saved.option === 'complete_fix') return { ...next, step };
    return { ...c, step, item: undefined, live: next.live, unit: { ...next.unit, retry_summary: c.unit.retry_summary } };
  }
  const c = RL_CASES[n]();
  if (name !== 'all' || c.ws !== RL_INSIGHTS) return c;
  const key = `${c.key}-case${n}`;
  return { ...c, key, ...(c.item ? { item: { ...c.item, unit_key: key } } : {}) };
}
const rlSummaryOf = (step) => step == null ? step : { state: step.state, status: step.status, label: step.label, sentence: step.sentence, featured: step.featured };

function rlState(name, saved) {
  rtId = 0;
  const items = [];
  const cases = {};
  const wss = RL_LAYOUT[name].map(([ws, title, status, ns]) => {
    const units = ns.map(n => {
      const c = rlCase(name, n, saved);
      cases[c.key] = c;
      if (c.item) items.push(c.item);
      return { ...railUnit(c.key, c.title, c.unit.state, c.spine, { live: c.live }), ...rlUnit(c.key, c.title, c), retry_limit: rlSummaryOf(c.step) };
    });
    const needs = units.filter(u => u.need).map(u => ({ item_id: u.need.item_id, kind: u.need.kind, title: u.title, unit_key: u.key }));
    return railWs(ws, title, needs.length > 0 ? 'needs_you' : status, units, { needs_you_count: needs.length, needs, human_decision_count: saved && ws === RL_INSIGHTS ? 1 : 0 });
  });
  const details = Object.fromEntries(wss.map(w => [`/v2/workstreams/${w.workstream}`, railDetail(w, Object.fromEntries(w.units.map(u => {
    const c = cases[u.key];
    const served = { checks: rtChecks(rtMech(9, 9, rtSecs(1, 31), 'pass')), rounds: c.rounds, actions: c.actions ?? [], specialist_review: null, retry_limit: c.step };
    return [u.key, { served }];
  })))]));
  return { list: railList('session', wss), details, inbox: railInbox('session', items) };
}

export function retryLimitScene(scene, page = 'sidebar') {
  const name = String(scene ?? '').replace(/^retry-limit-/u, '');
  if (!String(scene ?? '').startsWith('retry-limit-') || !Object.hasOwn(RL_LAYOUT, name)) return undefined;
  let state = rlState(name);
  const item = state.inbox.items.find(i => i.kind === 'decision');
  const question = questionRoutes(item, saved => { state = rlState(name, saved); }, name !== 'decide');
  const answer = (route, query = '') => {
    const result = question(route);
    if (result !== undefined) return result;
    if (item && route === '/status') return { ...RAIL_STATUS, capabilities: [...V2_CAPABILITIES, 'v2_question', 'decide'], attention: railInbox('global', state.inbox.items).summary };
    const listed = state.inbox.items.find(i => route === `/v2/inbox/${i.id}`);
    if (listed) return ivDetail(listed);
    return sceneRoute(route, query, { list: () => state.list, details: state.details, inbox: rescoped(state.inbox), taxonomy: RL_TAXONOMY });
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
