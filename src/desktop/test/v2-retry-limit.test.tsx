// The Retry assessment step (served `retry_limit`): the rail's stage row before the Merge Gate (closed by default,
// served label and sentence, opened detail), the closed Unit's one head line, the Retry-limit Needs-you entry (no
// rail control, its links to the Unit and its Inspector step); the Inspector's step, panel, fix inventory, History
// entry and the owner's four choices through the shipped confirm form; an older backend draws none of it.
import { afterEach, beforeEach, describe, expect, spyOn, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { askIds, askItem, atLocation, byAttr, env, find, findAll, fire, get, hasCls, keydown, makeStorage, mountArea, mountAreas, normText, servedSpines, tick, toggleAsk } from './harness'

const { contextMapFor } = await import('../api/locks')

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const NOW = 1_800_000_000_000
const S = 'sess_rl'
const WS = 'insights-perf'
const ITEM = `retry_limit_decision:${WS}:571`
const CAPS = ['v2_events', 'v2_inbox', 'v2_meta_taxonomy', 'v2_refresh', 'v2_trail', 'v2_workstreams']
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const TAXONOMY = {
  version: '1', decision_types: [], results: [], categories: [], phases: [], workstream_statuses: [],
  stages: [{ code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }],
  inbox_kinds: [{ code: 'retry_limit_decision', label: 'Retry-limit decision' }], card_phases: [{ code: 'assess', label: 'Retry assessment' }, { code: 'define', label: 'Define' }],
}
const stage = (code: string, label: string, status: string) => ({ stage: code, label, status, started_ms: null, ended_ms: null })
const FLOW = [stage('build', 'Build', 'pass'), stage('mechanical_verification', 'Mechanical Verification', 'pass'), stage('ai_verification', 'AI Verification', 'fail'), stage('merge_gate', 'Merge Gate', 'pending')]
const card = (id: string, phase: string, o: Rec = {}) => ({
  id, phase, title: `[${phase}] ${id}`, status: 'done', verdict: null, vendor: 'anthropic', model_short: 'opus', active_seconds: 133, anchor_epoch_ms: null, panel_id: null, ...o,
})
const round = (index: number) => ({ index, started_ms: null, ended_ms: null, duration_seconds: 60, verdicts: { 'verify-code': 'reject' }, cards: [card(`b${index}`, 'build'), card(`c${index}`, 'verify-code', { verdict: 'reject' })] })
const INVENTORY = [1, 2, 3, 4, 5].map(n => ({ finding_ids: [`t_c${n}#1`], location: `Where ${n}`, violation: `Violation ${n}`, fix: `Fix ${n}` }))
const ASSESSMENT = {
  card: card('t_417e5c9f', 'assess'), after_round: 2, outcome: 'complete_fix', outcome_label: 'One more Build',
  why: 'One cause explains every finding.', recommendation: 'Authorize one narrow Build.', inventory: INVENTORY, text_truncated: false,
}
const DECIDE = { state: 'owner_decision', status: 'warn', label: 'Recommends one more Build', sentence: 'It lists 5 violations for that Build to fix. No Build starts until you decide.', featured: true }
const CHOICES = ['complete_fix', 'different_approach', 'spec_conflict', 'verification_problem']
const choice = (c: string, o: Rec = {}) => ({
  kind: 'record_retry_decision', label: `Choose ${c}`, consequence_label: `Consequence of ${c}.`, enabled: true, disabled_reason: null, endpoint: '/retry-decision', method: 'POST',
  pins: { workstream: WS, unit: 'perf', assessment_card_id: 't_417e5c9f', expected_run_id: 3, choice: c }, inputs: [],
  confirmation: 'confirm', accepts_idempotency_key: false, ...o,
})
const ACTIONS = CHOICES.map(c => choice(c))
const NEED = { item_id: ITEM, kind: 'retry_limit_decision' }
const summaryUnit = (retry: unknown, o: Rec = {}) => ({
  key: 'pr:571', title: 'Insights 3', state: 'attention', spine: ['pass', 'pass', 'fail', 'pending'], badge: 'Rejected', tone: 'bad', change: { forge: 'github', change_id: 571, url: null, head_sha: null },
  featured_stage: 'ai_verification', status_line: 'AI Verification', active_seconds: 0, live_anchors_ms: [], need: NEED, retry_summary: { used: 9, limit: 5, rounds: [], reruns: 0 },
  ...(retry === undefined ? {} : { retry_limit: retry }), ...o,
})
const summary = (retry: unknown, o: Rec = {}) => ({
  workstream: WS, title: 'Insights performance', repo: 'acme/api', mode: 'feature', status: 'needs_you', status_label: 'Needs you', tone: 'warn',
  framing: { define: 'done', design: 'done' }, planned_units: 1, done_units: 0, running_count: 0, needs_you_count: 1, latest_activity_ms: 1, created_ms: 1, version: 'v',
  units: [summaryUnit(retry === undefined ? undefined : retry === null ? null : { ...(retry as Rec), assessment: undefined, decision: undefined, amendment: undefined }, o)],
})
const detail = (retry: unknown, o: Rec = {}) => ({
  ...summary(retry), arenas: [], actions: [], framing_cards: [], audit_count: 0,
  units: [{ ...summaryUnit(retry, o), stage_flow: FLOW, checks: [], merge_gate: null, rounds: [round(1), round(2)], panel: null, countersign: null, fast_path: false, retry: null,
    actions: retry === undefined ? [] : ACTIONS, wall_seconds: 10, anchor_epoch_ms: null, specialist_review: null, ...o }],
})
const ITEM_ROW = {
  id: ITEM, kind: 'retry_limit_decision', needs_you: true, title: 'Insights 3', sentence: 'Retry limit: choose what happens next', context: 'Insights 3', workstream: WS, unit_key: 'pr:571',
  repo: 'acme/api', card_id: 't_417e5c9f', created_ms: NOW - 60_000, deep_link: '', actions: ACTIONS, lane: 'needs_you', lane_reason: null, reason: 'Retry limit: choose what happens next',
  intervention: { type: 'decision', provenance: 'structured', condition: null, parked: null, headline: 'Retry limit reached: decide what happens to this Unit', why: 'Round 2 was rejected after 9 Retries; the Retry limit is 5 Retries.',
    who_can_act: 'The owner, in the dashboard.', options: [], recommendation: { option_id: 'complete_fix', why: 'Authorize one narrow Build.' }, unavailable_reason: null, replies_since: 0, message_clipped: false, request_key: 'rk', responses: [] },
}
const inbox = (items: unknown[]) => ({ scope: 'global', version: 'i', summary: { need_you_count: items.length, running_count: 0, preview: [] }, items })
const status = () => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: CAPS, attention: null })

/** Answer `/v2` queries: the rail's by `rest.join('/')`, the page's by family; unanswered ones stay loading. */
function serve(retry: unknown, items: unknown[] = retry === undefined ? [] : [ITEM_ROW], o: Rec = {}) {
  const list = { scope: 'session', next_cursor: null, has_more: false, total_count: 1, counts: {}, workstreams: [summary(retry, o)] }
  const byKey: Rec = servedSpines({ status: status(), 'meta/taxonomy': TAXONOMY, [`workstreams/session/${S}`]: list, [`inbox/session/${S}`]: { ...inbox(items), scope: 'session' }, [`workstream/${WS}`]: detail(retry, o) })
  const byFamily: Rec = { status: status(), taxonomy: TAXONOMY, meta: TAXONOMY, workstreams: { ...list, scope: 'global' }, inbox: inbox(items), workstream: detail(retry, o), trail: { items: [], next_cursor: null, has_more: false, total_count: 0, facets: {} } }
  env.queryData = { v2: (q: Opts) => {
    const k = q.queryKey.slice(2).join('/')
    if (Object.hasOwn(byKey, k)) return ok(byKey[k])
    const f = String(q.queryKey[2])
    return q.queryKey[3] !== 'item' && Object.hasOwn(byFamily, f) ? ok(byFamily[f]) : LOADING
  } }
}

let clock: ReturnType<typeof spyOn<DateConstructor, 'now'>> | null = null
beforeEach(() => { clock = spyOn(Date, 'now').mockReturnValue(NOW) })
afterEach(() => {
  clock?.mockRestore()
  clock = null
  env.queryData = {}
  env.navigations.length = 0
})

const again = (m: Mounted): unknown => { m.render(); return m.render() }
const rail = (): Mounted => mountArea('pane', { focused: S, storage: makeStorage() })
const toggleUnit = (m: Mounted) => fire(find(m.render(), byAttr('data-action', 'toggle-unit')))
const retryRow = (tree: unknown) => find(tree, n => n.props['data-stage'] === 'retry_limit' && hasCls('fc2-sp-stage')(n))
const stageOrder = (tree: unknown) => findAll(tree, hasCls('fc2-sp-stage')).map(h => h.node.props['data-stage'])

describe('rail', () => {
  test('a closed Unit shows one head line; opened, the step is a closed stage row before the Merge Gate and the head line goes', () => {
    serve(DECIDE)
    const m = rail()
    const closed = again(m)
    const line = get(closed, n => n.props['data-part'] === 'retry-limit')
    expect([normText(line), line.props['data-tone'], retryRow(closed)]).toEqual(['Retry assessment · Recommends one more Build', 'warn', null])
    toggleUnit(m)
    const open = again(m)
    const row = retryRow(open)
    expect(find(open, n => n.props['data-part'] === 'retry-limit')).toBeNull()
    expect(stageOrder(open).slice(-2)).toEqual(['retry_limit', 'merge_gate'])
    const head = get(row?.node, byAttr('data-action', 'stage'))
    expect([head.props['aria-expanded'], normText(get(row?.node, n => n.props['data-part'] === 'retry-sentence'))]).toEqual(['false', DECIDE.sentence])
    expect(normText(row?.node)).toContain('Retry assessment')
    expect(normText(row?.node)).toContain('Recommends one more Build')
  })

  test('opened: the recommendation, the first four violations then a pointer, where you decide; no decision control on the rail', () => {
    serve({ ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null })
    const m = rail()
    again(m)
    toggleUnit(m)
    fire(find(retryRow(again(m))?.node, byAttr('data-action', 'stage')))
    const row = retryRow(again(m))?.node
    const said = normText(row)
    expect(said).toContain('Ran after Round 2 · took 2m 13s')
    expect(said).toContain('Recommendation Authorize one narrow Build.')
    expect(said).toContain('To fix Where 1.')
    expect(said).not.toMatch(/To fix \u00b7/)
    expect(findAll(row, n => n.type === 'li' && n.props['data-clamp'] === undefined && normText(n).startsWith('Where')).length).toBe(4)
    expect(said).toContain('More in the Inspector')
    expect(said).not.toContain('1 more in the Inspector')
    expect(said).toContain('You decide in the dashboard.')
    expect(said).not.toContain('t_c1#1')
    const everywhere = again(m)
    expect(findAll(everywhere, n => n.props['data-kind'] === 'record_retry_decision').length).toBe(0)
    expect(findAll(everywhere, n => typeof n.props['data-action'] === 'string' && String(n.props['data-action']).includes('confirm')).length).toBe(0)
  })

  test('its pending question names its Unit and, opened, links to it and to its Inspector step', () => {
    serve(DECIDE)
    const m = rail()
    again(m)
    expect(findAll(askItem(m.render(), ITEM), n => n.type === 'a')).toEqual([])
    toggleAsk(m, ITEM)
    const entry = askItem(again(m), ITEM)
    expect(normText(entry)).toContain('Insights 3')
    expect(normText(entry)).toContain('Retry limit: choose what happens next')
    expect(find(entry, byAttr('data-action', 'show-unit'))).not.toBeNull()
    const link = get(entry, n => n.type === 'a' && normText(n).startsWith('Action in dashboard'))
    expect(String(link.props['href'])).toContain(`ws=${WS}&unit=pr%3A571&stage=retry_limit`)
  })

  test('running assessment and amendment rows show the running mark, a recorded decision reads primary', () => {
    serve({ state: 'assessment', status: 'running', label: 'Running', sentence: 'It reviews why 9 Retries did not pass.', featured: true, assessment: { ...ASSESSMENT, card: card('t_a', 'assess', { status: 'running' }), outcome: null, outcome_label: null }, decision: null, amendment: null }, [], { need: null })
    let m = rail()
    again(m)
    toggleUnit(m)
    expect(get(retryRow(again(m))?.node, n => n.props['data-state'] === 'assessment').props['data-tone']).toBe('info')
    expect(find(retryRow(again(m))?.node, byAttr('data-glyph', 'running'))).not.toBeNull()
    serve({ state: 'amendment', status: 'pending', label: 'You chose: a different approach', sentence: 'No Build starts until the amendment is done.', featured: true, assessment: ASSESSMENT,
      decision: { id: 'd1', choice: 'different_approach', choice_label: 'A different approach', why: 'Move the handoff.', decided_ms: NOW - 9 * 60_000 }, amendment: card('t_am', 'define', { status: 'running' }) }, [], { need: null })
    m = rail()
    again(m)
    toggleUnit(m)
    const row = retryRow(again(m))?.node
    expect([row?.props['data-tone'], normText(row)]).toEqual(['said', expect.stringContaining('Amendment')])
    expect(find(row, byAttr('data-glyph', 'running'))).not.toBeNull()
  })

  test('an older backend (no retry_limit) and a malformed one draw no step, no head line and no error', () => {
    for (const r of [undefined, null, { state: 'owner_decision' }, 'x']) {
      serve(r, [], { need: null })
      const m = rail()
      const closed = again(m)
      toggleUnit(m)
      const open = again(m)
      expect([find(closed, n => n.props['data-part'] === 'retry-limit'), retryRow(open), stageOrder(open)]).toEqual([null, null, ['build', 'mechanical_verification', 'ai_verification', 'merge_gate']])
    }
  })
})

const INSPECT = `#/factonio?tab=work&ws=${WS}&unit=pr%3A571`
const steps = (tree: unknown) => findAll(get(tree, byAttr('aria-label', 'Stages, oldest to newest')), byAttr('role', 'tab')).map(h => [h.node.props['data-stage'], h.node.props['aria-selected']])
const stagePanel = (tree: unknown) => get(tree, n => n.props['id'] === 'fc2-stage-panel', 'stage panel')
const decide = (tree: unknown): HostNode => get(tree, n => n.props['data-part'] === 'choices', 'choices')
const choiceRow = (tree: unknown, c: string) => get(decide(tree), n => n.props['data-choice'] === c, `choice ${c}`)
const page = (rest?: (p: string) => unknown): Mounted => mountArea('page', rest === undefined ? {} : { rest })

describe('Inspector', () => {
  test('the seventh step sits before the Merge Gate, is selected while featured, and its panel serves the result', () => {
    serve({ ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null })
    const m = page()
    const tree = atLocation(INSPECT, () => again(m))
    expect(steps(tree).map(s => s[0]).slice(-3)).toEqual(['ai_verification', 'retry_limit', 'merge_gate'])
    expect(steps(tree).find(s => s[0] === 'retry_limit')?.[1]).toBe('true')
    const p = normText(stagePanel(tree))
    expect(p).toContain(`Recommends one more Build. ${DECIDE.sentence}`)
    expect(p).toContain('Read The Specification, Change #571 and the 2 earlier Build briefs')
    expect(p).toContain('Why the assessment concluded this One cause explains every finding.')
    expect(p).toContain('Fix inventory # Where Violation Fix')
    expect(p).not.toMatch(/Fix inventory \u00b7/)
    expect(p).not.toContain('The list is shortened.')
    const ids = get(stagePanel(tree), n => n.type === 'button' && normText(n) === 'Finding ids')
    expect(ids.props['aria-expanded']).toBe('false')
    const hist = get(tree, byAttr('data-section', 'history'))
    expect(normText(hist)).toContain('2 rounds and 1 Retry assessment, oldest to newest')
    expect(findAll(hist, n => n.type === 'li' && (n.props['data-round'] !== undefined || n.props['data-entry'] !== undefined)).map(h => h.node.props['data-round'] ?? h.node.props['data-entry'])).toEqual(['1', '2', 'retry-assessment'])
  })

  test('a completed assessment keeps the count of briefs it read once the Build it allowed starts (capture Case 3)', () => {
    const rounds = Array.from({ length: 11 }, (_, i) => round(i + 1))
    const decision = { id: 'd_1', choice: 'complete_fix', choice_label: 'One more Build', why: 'One cause.', decided_ms: NOW - 60_000 }
    serve({ state: 'build_allowed', status: 'pass', label: 'You chose: one more Build', sentence: 'This is the one Build your decision allows.', featured: false,
      assessment: { ...ASSESSMENT, after_round: 10 }, decision, amendment: null }, [], { rounds, need: null })
    const m = page()
    const p = normText(stagePanel(atLocation(`${INSPECT}&stage=retry_limit`, () => again(m))))
    expect(p).toContain('Read The Specification, Change #571 and the 10 earlier Build briefs')
    expect(p).not.toContain('11 earlier Build briefs')
  })

  test('the owner block: four served choices, only the recommended one primary, each confirm-gated with its consequence', () => {
    serve({ ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null })
    const m = page()
    const tree = atLocation(INSPECT, () => again(m))
    const block = get(tree, n => n.props['aria-label'] === 'Owner action')
    expect(normText(block)).toContain('The Retry assessment recommends One more Build. Authorize one narrow Build.')
    expect(CHOICES.map(c => get(choiceRow(tree, c), byAttr('data-action', 'open-confirm')).props['className'])).toEqual(['fc2-btn fc2-btn--pri', 'fc2-btn', 'fc2-btn', 'fc2-btn'])
    expect(normText(choiceRow(tree, 'complete_fix'))).toContain('Recommended by the Retry assessment. Consequence of complete_fix.')
    expect(m.posts().filter(p => p.path === '/retry-decision').length).toBe(0)
  })

  test('a press opens the confirm form with focus on Confirm (no reason to type); Escape cancels to its button; Confirm posts the pins once', async () => {
    serve({ ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null })
    const posted: unknown[] = []
    const m = page(p => { posted.push(p); return { ok: true, decision_id: 'd1', choice: 'complete_fix', assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf' } })
    atLocation(INSPECT, () => again(m))
    fire(find(choiceRow(m.render(), 'different_approach'), byAttr('data-action', 'open-confirm')))
    let tree = again(m)
    const form = get(decide(tree), n => n.props['data-choice'] === 'different_approach' && hasCls('fc2-confirm')(n))
    expect(normText(form)).toContain('Choose different_approach. Consequence of different_approach. Your decision is recorded once on the Decision Trail and cannot be changed.')
    expect(find(form, n => n.type === 'textarea' || n.type === 'input')).toBeNull()
    expect(m.focusLog.at(-1)).toBe('Confirm')
    expect(keydown(form, 'Escape')).toEqual({ stopped: true, prevented: true })
    tree = again(m)
    expect(find(decide(tree), hasCls('fc2-confirm'))).toBeNull()
    expect(m.focusLog.at(-1)).toBe('Choose different_approach')
    fire(find(choiceRow(tree, 'complete_fix'), byAttr('data-action', 'open-confirm')))
    tree = again(m)
    fire(find(decide(tree), byAttr('data-action', 'confirm')))
    fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
    for (let i = 0; i < 5; i++) await tick()
    const posts = m.posts().filter(p => p.path === '/retry-decision')
    expect(posts.length).toBe(1)
    expect([posts[0]?.path, posts[0]?.opts?.body]).toEqual(['/retry-decision', { workstream: WS, unit: 'perf', assessment_card_id: 't_417e5c9f', expected_run_id: 3, choice: 'complete_fix', confirmed: true }])
  })

  test('a disabled choice is inert with its served reason; while the assessment runs the block is quiet and has no choice', () => {
    const disabled = [choice('complete_fix', { enabled: false, disabled_reason: 'No complete fix inventory.' }), ...ACTIONS.slice(1)]
    serve({ ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null }, [{ ...ITEM_ROW, actions: disabled }], { actions: disabled })
    let m = page()
    let tree = atLocation(INSPECT, () => again(m))
    const row = choiceRow(tree, 'complete_fix')
    const btn = get(row, byAttr('data-action', 'open-confirm'))
    expect([btn.props['disabled'], btn.props['className'], normText(row)]).toEqual([true, 'fc2-btn', expect.stringContaining('No complete fix inventory.')])
    serve({ state: 'assessment', status: 'running', label: 'Running', sentence: 'It reviews why 9 Retries did not pass.', featured: true, assessment: { ...ASSESSMENT, card: card('t_a', 'assess', { status: 'running', anchor_epoch_ms: NOW - 80_000 }), outcome: null, outcome_label: null, why: null, recommendation: null, inventory: [] }, decision: null, amendment: null },
      [{ ...ITEM_ROW, needs_you: false, lane: 'handled', actions: [], intervention: null, lane_reason: 'The Retry assessment is running. You decide what happens next when it finishes.' }], { need: null, actions: [] })
    m = page()
    tree = atLocation(INSPECT, () => again(m))
    expect(find(tree, n => n.props['data-part'] === 'choices')).toBeNull()
    expect(normText(stagePanel(tree))).toContain('It will recommend one of these')
    expect(normText(stagePanel(tree))).toContain('Reads The Specification, Change #571')
  })

  test('an older backend shows six steps and no Retry entry; a newer server\'s unknown state shows only its served words', () => {
    serve(undefined, [])
    let m = page()
    let tree = atLocation(INSPECT, () => again(m))
    expect(steps(tree).some(s => s[0] === 'retry_limit')).toBe(false)
    expect(normText(get(tree, byAttr('data-section', 'history')))).toContain('2 rounds, oldest to newest')
    serve({ state: 'reconciling', status: 'pending', label: 'Reconciling', sentence: 'A newer step.', featured: false, assessment: ASSESSMENT, decision: null, amendment: null }, [], { need: null })
    m = page()
    tree = atLocation(`${INSPECT}&stage=retry_limit`, () => again(m))
    expect(normText(stagePanel(tree))).toBe('Retry assessment Reconciling. A newer step.')
  })
})

/** The served list is capped at 12 rows (`text_truncated`); only the served sentence states the full count. */
describe('a clipped fix inventory never shows its length as the total', () => {
  const CLIPPED = { ...ASSESSMENT, text_truncated: true, inventory: Array.from({ length: 12 }, (_, i) => ({ finding_ids: [`t_c${i}#1`], location: `Where ${i + 1}`, violation: `Violation ${i + 1}`, fix: `Fix ${i + 1}` })) }
  const SHORT = { ...ASSESSMENT, inventory: INVENTORY.slice(0, 2) }
  const decided = (choice: string, choice_label: string) => ({ id: 'd1', choice, choice_label, why: 'One cause.', decided_ms: NOW - 60_000 })
  const STATES: readonly [string, Rec, Rec][] = [
    ['owner_decision', { ...DECIDE, sentence: 'It lists 13 violations for that Build to fix. No Build starts until you decide.', decision: null, amendment: null }, {}],
    ['build_allowed', { state: 'build_allowed', status: 'pass', label: 'You chose: one more Build', sentence: 'This is the one Build your decision allows. It must fix all 13 listed violations.', featured: true,
      decision: decided('complete_fix', 'One more Build'), amendment: null }, { need: null }],
    ['amendment', { state: 'amendment', status: 'pending', label: 'You chose: a different approach', sentence: 'No Build starts until the amendment is done. It lists 13 violations.', featured: true,
      decision: decided('different_approach', 'A different approach'), amendment: card('t_am', 'define') }, { need: null }],
    ['stopped', { state: 'stopped', status: 'skipped', label: 'You chose: a verification fix', sentence: 'No Build follows your decision. It lists 13 violations.', featured: true,
      decision: decided('verification_problem', 'A verification fix'), amendment: null }, { need: null }],
  ]
  const NOTE = 'The list is shortened. The assessment Card holds the full list. t_417e5c9f'
  /** The opened rail row's text and the whole rail's, for `retry` served with assessment `a`. */
  function railText(retry: Rec, a: Rec, o: Rec): [string, string] {
    serve({ ...retry, assessment: a }, retry['state'] === 'owner_decision' ? [ITEM_ROW] : [], o)
    const m = rail()
    again(m)
    toggleUnit(m)
    fire(find(retryRow(again(m))?.node, byAttr('data-action', 'stage')))
    const tree = again(m)
    return [normText(retryRow(tree)?.node), normText(tree)]
  }
  function panelText(retry: Rec, a: Rec, o: Rec): [string, string] {
    serve({ ...retry, assessment: a }, retry['state'] === 'owner_decision' ? [ITEM_ROW] : [], o)
    const m = page()
    const tree = atLocation(`${INSPECT}&stage=retry_limit`, () => again(m))
    return [normText(stagePanel(tree)), normText(tree)]
  }

  for (const [state, retry, o] of STATES) {
    test(`${state}: rail and Inspector say only the served 13, the Inspector says the list is shortened`, () => {
      const [row, wholeRail] = railText(retry, CLIPPED, o)
      expect(row).toContain(String(retry['sentence']))
      expect(wholeRail).not.toMatch(/12 violations|\d+ more in the Inspector/)
      if (state === 'owner_decision' || state === 'build_allowed') {
        expect(row).toContain('To fix Where 1.')
        expect(row).toContain('More in the Inspector')
      } else expect(row).not.toContain('To fix')
      const [panel, wholePage] = panelText(retry, CLIPPED, o)
      expect(panel).toContain(String(retry['sentence']))
      expect(panel).toContain('Fix inventory # Where Violation Fix')
      expect(panel).toContain(NOTE)
      expect(panel).not.toContain('Some of the assessment')
      expect(wholePage).not.toMatch(/12 violations/)
    })

    test(`${state}: a short unclipped list has no shortened-list note and no pointer`, () => {
      const [row] = railText(retry, SHORT, o)
      expect(row).not.toContain('More in the Inspector')
      const [panel] = panelText(retry, SHORT, o)
      expect(panel).toContain('Fix inventory # Where Violation Fix 1 Where 1 Violation 1 Fix 1 2 Where 2')
      expect(panel).not.toContain('shortened')
    })
  }

  test('a short list the server shortened still points the rail at the Inspector', () => {
    const [row] = railText(STATES[0]?.[1] ?? {}, { ...SHORT, text_truncated: true }, {})
    expect(row).toContain('More in the Inspector')
  })
})

/** `serve`, with the page's global inbox read answering `answer` (loading, failed) instead of its items. */
function serveInbox(retry: unknown, answer: QueryResult, o: Rec = {}) {
  serve(retry, [], o)
  const v2 = env.queryData['v2'] as (q: Opts) => QueryResult
  env.queryData = { v2: (q: Opts) => (q.queryKey.slice(2).join('/') === 'inbox/global' ? answer : v2(q)) }
}
const OWNER = { ...DECIDE, assessment: ASSESSMENT, decision: null, amendment: null }
const posts = (m: Mounted) => m.posts().filter(p => p.path === '/retry-decision')
const held = (tree: unknown) => find(decide(tree), n => n.props['data-part'] === 'held')?.node ?? null
const offered = (tree: unknown) => CHOICES.filter(c => get(choiceRow(tree, c), byAttr('data-action', 'open-confirm')).props['disabled'] !== true)
const confirmForm = (tree: unknown) => find(decide(tree), hasCls('fc2-confirm'))
/** Open `c`'s confirm form, then Confirm. */
function decideOn(m: Mounted, c: string) {
  fire(find(choiceRow(again(m), c), byAttr('data-action', 'open-confirm')))
  fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
}

describe('Inspector decision: one assessment snapshot', () => {
  test('an inbox item naming another assessment Card holds every choice with a plain reason and posts nothing', async () => {
    const next = ACTIONS.map(a => ({ ...a, pins: { ...a.pins, assessment_card_id: 't_new_cycle' } }))
    serve(OWNER, [{ ...ITEM_ROW, card_id: 't_new_cycle', actions: next }])
    const m = page(() => ({ ok: true }))
    const tree = atLocation(INSPECT, () => again(m))
    expect([offered(tree), normText(held(tree))]).toEqual([[], 'The Unit and the inbox name different Retry assessments. No choice is offered until both reads agree.'])
    fire(find(choiceRow(tree, 'complete_fix'), byAttr('data-action', 'open-confirm')))
    expect(confirmForm(again(m))).toBeNull()
    for (let i = 0; i < 3; i++) await tick()
    expect(posts(m).length).toBe(0)
  })

  test('a matching inbox item that disables a choice the late Unit detail still enables holds every choice', () => {
    const fresh = [choice('complete_fix', { enabled: false, disabled_reason: 'No complete fix inventory.' }), ...ACTIONS.slice(1)]
    serve(OWNER, [{ ...ITEM_ROW, actions: fresh }])
    const m = page()
    const tree = atLocation(INSPECT, () => again(m))
    expect([offered(tree), normText(held(tree))]).toEqual([[], 'The Unit and the inbox disagree on which choices are available. No choice is offered until both reads agree.'])
  })

  test('a retained inbox item of the previous assessment lends the new one no recommendation', () => {
    const b = { ...ASSESSMENT, card: card('t_b_cycle', 'assess'), outcome: 'different_approach', outcome_label: 'A different approach', recommendation: 'Move the handoff.' }
    const bActions = ACTIONS.map(a => ({ ...a, pins: { ...a.pins, assessment_card_id: 't_b_cycle' } }))
    serve({ ...DECIDE, assessment: b, decision: null, amendment: null }, [ITEM_ROW], { actions: bActions })
    const m = page()
    const tree = atLocation(INSPECT, () => again(m))
    const block = normText(get(tree, n => n.props['aria-label'] === 'Owner action'))
    expect(block).not.toContain('Recommended by the Retry assessment')
    expect(block).not.toContain('Authorize one narrow Build.')
    expect(findAll(decide(tree), hasCls('fc2-btn--pri')).length).toBe(0)
    expect(normText(held(tree))).toContain('name different Retry assessments')
  })

  test('without the inbox (loading, failed) the choices still render through the one assessment block, never the generic action control', () => {
    for (const answer of [LOADING, { data: undefined, isLoading: false, isError: true, error: new Error('down') }]) {
      serveInbox(OWNER, answer)
      const m = page()
    const tree = atLocation(INSPECT, () => again(m))
      expect(offered(tree)).toEqual(CHOICES)
      expect(findAll(tree, n => n.props['data-kind'] === 'record_retry_decision').length).toBe(findAll(decide(tree), n => n.props['data-kind'] === 'record_retry_decision').length)
      expect(normText(decide(tree))).not.toContain('Recommended by the Retry assessment')
    }
  })

  test('the inbox arriving during a pending decision keeps its form and lock: a second choice cannot post', async () => {
    serveInbox(OWNER, LOADING)
    let finish: (v: unknown) => void = () => {}
    const m = page(() => new Promise(resolve => { finish = resolve }))
    atLocation(INSPECT, () => again(m))
    decideOn(m, 'complete_fix')
    await tick()
    serve(OWNER)
    const tree = again(m)
    expect(confirmForm(tree)?.node.props['data-choice']).toBe('complete_fix')
    expect(get(choiceRow(tree, 'different_approach'), byAttr('data-action', 'open-confirm')).props['disabled']).toBe(true)
    // Escape while it posts is not consumed and keeps the form.
    expect(keydown(get(decide(tree), hasCls('fc2-confirm')), 'Escape')).toEqual({ stopped: false, prevented: false })
    expect(confirmForm(again(m))?.node.props['data-choice']).toBe('complete_fix')
    fire(find(choiceRow(tree, 'different_approach'), byAttr('data-action', 'open-confirm')))
    fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
    expect(posts(m).length).toBe(1)
    finish({ ok: true })
    for (let i = 0; i < 5; i++) await tick()
  })

  test('a recorded decision offers no choice while stale reads still serve them, across a remount, until a read shows it consumed', async () => {
    serveInbox(OWNER, LOADING)
    const m = page(() => ({ ok: true, decision_id: 'd1', choice: 'complete_fix', assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf' }))
    atLocation(INSPECT, () => again(m))
    decideOn(m, 'complete_fix')
    for (let i = 0; i < 5; i++) await tick()
    let tree = again(m)
    expect([normText(held(tree)), find(decide(tree), byAttr('data-action', 'open-confirm'))]).toEqual(['Your decision is recorded. The Unit refreshes in a moment.', null])
    serve(OWNER)  // the inbox arrives, still stale: the block remounts inside the intervention card
    tree = again(m)
    expect([normText(held(tree)), find(decide(tree), byAttr('data-action', 'open-confirm'))]).toEqual(['Your decision is recorded. The Unit refreshes in a moment.', null])
    expect(posts(m).length).toBe(1)
    const consumed = ACTIONS.map(a => ({ ...a, enabled: false, disabled_reason: 'A decision is already recorded on this Retry assessment.' }))
    serve(OWNER, [ITEM_ROW], { actions: consumed })  // the Unit shows it consumed; the inbox is still stale
    tree = again(m)
    expect([normText(held(tree)), find(decide(tree), byAttr('data-action', 'open-confirm'))]).toEqual(['Your decision is recorded. The Unit refreshes in a moment.', null])
    serve(OWNER, [], { actions: consumed })
    tree = again(m)
    expect([held(tree), offered(tree)]).toEqual([null, []])
  })
})

describe('Inspector decision: an answer that leaves it unknown whether it recorded', () => {
  const DETAIL_PATH = `/v2/workstreams/${WS}`
  const consumed = ACTIONS.map(a => ({ ...a, enabled: false, disabled_reason: 'A decision is already recorded on this Retry assessment.' }))
  const NETWORK = () => Promise.reject(new TypeError('fetch failed'))
  const http = (status: number) => () => Promise.reject({ status, body: { detail: { code: 'server_error', message: 'Bad gateway.' } } })
  const reads = (m: Mounted) => m.rests.filter(r => r.path === DETAIL_PATH && r.opts?.method === undefined)
  const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
  const recheck = (tree: unknown) => find(decide(tree), byAttr('data-action', 'recheck'))
  const err = (tree: unknown) => { const h = find(decide(tree), hasCls('fc2-err')); return h === null ? null : normText(h.node) }
  /** A page whose POST answers `post` and whose direct Workstream reads answer `gets` in turn (the last repeats). */
  function mount(post: () => unknown, gets: (() => unknown)[]) {
    let n = 0
    return page((path: string, o?: { method?: string }) => {
      if (o?.method === 'POST') return post()
      if (path === DETAIL_PATH) return (gets[Math.min(n++, gets.length - 1)] ?? (() => ({})))()
      return {}
    })
  }

  for (const [name, post] of [['no HTTP answer', NETWORK], ['405 (an older server)', http(405)], ['500', http(500)], ['502', http(502)]] as const) {
    test(`${name}, then a failed read: every choice stays locked under Refresh; no second POST before a read answers`, async () => {
      serve(OWNER)
      const m = mount(post, [NETWORK, http(503), () => ({ not: 'a detail' }), () => detail(OWNER)])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'complete_fix')
      await settle()
      let tree = again(m)
      expect([offered(tree), err(tree), reads(m).length]).toEqual([[], 'Couldn\u2019t check state: Refresh before choosing again.', 1])
      expect(reads(m)[0]?.opts).toEqual({ timeoutMs: 15_000 })
      fire(find(choiceRow(tree, 'different_approach'), byAttr('data-action', 'open-confirm')))
      expect(confirmForm(again(m))).toBeNull()
      for (const failing of [1, 2]) {  // 503, then a malformed body: still nothing known
        fire(recheck(again(m)))
        await settle()
        tree = again(m)
        expect([offered(tree), reads(m).length, recheck(tree) !== null]).toEqual([[], 1 + failing, true])
      }
      fire(recheck(again(m)))  // a read that answers with the Card still open releases the choices
      await settle()
      tree = again(m)
      expect([offered(tree), recheck(tree), err(tree)]).toEqual([CHOICES, null, null])
      expect(posts(m).length).toBe(1)
      expect(env.notifications.some(n => /refreshed/i.test(String((n as Rec)['message'])))).toBe(false)
    })
  }

  test('a read showing the Card consumed closes it with a plain note; a 404 (no live Workstream) closes it too', async () => {
    for (const read of [() => detail(OWNER, { actions: consumed }), () => detail(OWNER, { key: 'pr:999' }), http(404)]) {
      serve(OWNER)
      const m = mount(http(500), [read])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'different_approach')
      await settle()
      const tree = again(m)
      expect([offered(tree), normText(held(tree)), reads(m).length, posts(m).length]).toEqual([[], 'This Retry assessment no longer takes a choice. The Unit refreshes in a moment.', 1, 1])
      fire(find(choiceRow(tree, 'spec_conflict'), byAttr('data-action', 'open-confirm')))
      expect(confirmForm(again(m))).toBeNull()
    }
  })

  test('a malformed read (a non-Unit entry, a Unit without key or actions, a malformed action) keeps every choice locked under Refresh', async () => {
    const good = detail(OWNER) as Rec
    const units = good['units'] as Rec[]
    const first = units[0] as Rec
    for (const bad of [{ ...good, units: [null] }, { ...good, units: [42] }, { ...good, units: [{}] }, { ...good, units: [{ key: first['key'] }] },
      { ...good, units: [{ ...first, actions: [null] }] }, { ...good, units: [{ ...first, actions: [{ kind: 'record_retry_decision', enabled: 'yes', pins: {} }] }] },
      { ...good, units: [{ ...first, actions: [{ kind: 'record_retry_decision', enabled: true, pins: {} }] }] },
      { ...good, units: [{ ...first, actions: [{ kind: 'record_retry_decision', enabled: true, pins: { assessment_card_id: 't_417e5c9f' } }] }] },
      { ...good, units: [{ ...first, actions: [{ ...ACTIONS[0], pins: { ...ACTIONS[0]?.pins, expected_run_id: '3' } }] }] },
      ...[{ expected_run_id: undefined }, { choice: 'bogus' }, { workstream: 'another-ws' }, { unit: 'another-unit' }].map(bad =>  // misbound to the write
        ({ ...good, units: [{ ...first, actions: ACTIONS.map(a => ({ ...a, pins: { ...a.pins, ...bad } })) }] }))]) {
      serve(OWNER)
      const m = mount(http(500), [() => bad, () => detail(OWNER)])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'complete_fix')
      await settle()
      let tree = again(m)
      expect([offered(tree), err(tree), recheck(tree) !== null, held(tree)]).toEqual([[], 'Couldn\u2019t check state: Refresh before choosing again.', true, null])
      fire(recheck(tree))
      await settle()
      tree = again(m)
      expect([offered(tree), posts(m).length]).toEqual([CHOICES, 1])
    }
  })

  test('a read whose decision pins drop or change the served repo, or omit the explicit Unit pin, keeps every choice locked under Refresh', async () => {
    const served = ACTIONS.map(a => ({ ...a, pins: { repo: 'acme/app', ...a.pins } }))
    const good = detail(OWNER, { actions: served }) as Rec
    const first = (good['units'] as Rec[])[0] as Rec
    const variant = (f: (pins: Rec) => Rec) => () => ({ ...good, units: [{ ...first, actions: served.map(a => ({ ...a, pins: f(a.pins as Rec) })) }] })
    const drop = (k: string) => (pins: Rec) => Object.fromEntries(Object.entries(pins).filter(([n]) => n !== k))
    for (const bad of [variant(drop('repo')), variant(p => ({ ...p, repo: 42 })), variant(p => ({ ...p, repo: 'acme/other' })), variant(drop('unit'))]) {
      serve(OWNER, [{ ...ITEM_ROW, actions: served }], { actions: served })
      const m = mount(http(502), [bad, () => good])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'complete_fix')
      await settle()
      let tree = again(m)
      expect([offered(tree), err(tree), recheck(tree) !== null]).toEqual([[], 'Couldn\u2019t check state: Refresh before choosing again.', true])
      fire(recheck(tree))
      await settle()
      tree = again(m)
      expect([offered(tree), posts(m).length]).toEqual([CHOICES, 1])
    }
  })

  test('while the read is in flight nothing is offered and the note says the state is being checked', async () => {
    serve(OWNER)
    let answer: (v: unknown) => void = () => {}
    const m = mount(NETWORK, [() => new Promise(resolve => { answer = resolve })])
    atLocation(INSPECT, () => again(m))
    decideOn(m, 'complete_fix')
    await settle()
    const tree = again(m)
    expect([offered(tree), normText(held(tree))]).toEqual([[], 'Checking whether your decision was recorded. No choice is offered until that read answers.'])
    answer(detail(OWNER))
    await settle()
    expect(offered(again(m))).toEqual(CHOICES)
  })

  test('a 409 or 422 is a definite refusal: its message shows, nothing is read or refetched; a 409 closes the Card', async () => {
    for (const [status, closes] of [[409, true], [422, false]] as const) {
      for (const c of CHOICES) {
        serve(OWNER)
        const m = mount(() => Promise.reject({ status, body: { detail: { code: 'conflict', message: 'Refused.' } } }), [])
        atLocation(INSPECT, () => again(m))
        const before = m.rests.length
        decideOn(m, c)
        await settle()
        const tree = again(m)
        const after = m.rests.slice(before).filter(r => r.opts?.method !== 'POST')
        expect([after, (m.client as unknown as { invalidated: unknown[] }).invalidated ?? [], err(tree)]).toEqual([[], [], 'Refused.'])
        if (closes) expect([offered(tree), normText(held(tree))]).toEqual([[], 'This Retry assessment no longer takes a choice. The Unit refreshes in a moment.'])
        else expect(confirmForm(tree)?.node.props['data-choice']).toBe(c)  // a 422 keeps its form open to try again
      }
    }
  })

  test('a recorded choice leaves the Work badge and heading while the reads still serve it; a refused or unknown one does not', async () => {
    const answers = [[() => ({ ok: true, decision_id: 'd1', notified: true, message: 'Decision recorded.' }), null, 0], [http(409), '1', 1], [http(422), '1', 1], [http(500), '1', 1], [NETWORK, '1', 1]] as const
    for (const [post, badge, count] of answers) {
      serve(OWNER, [{ ...ITEM_ROW, intervention: { ...ITEM_ROW.intervention, responses: [] } }])
      const m = mount(post, [() => Promise.reject(new TypeError('offline'))])
      const counts = () => atLocation('#/factonio?tab=work', () => {
        const tree = again(m)
        const n = find(tree, byAttr('data-badge', 'need-you'))
        const heading = find(tree, byAttr('id', 'fc2-wk-need'))
        return [n === null ? null : normText(n.node), heading === null ? null : normText(heading.node)]
      })
      expect(counts()).toEqual(['1', 'Needs you \u00b7 1'])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'complete_fix')
      await settle()
      if (count === 0) expect(normText(held(again(m)))).toBe('Decision recorded.')
      expect([counts(), posts(m).length]).toEqual([[badge, count === 0 ? null : `Needs you \u00b7 ${count}`], 1])
    }
  })

  test('a refused choice takes focus back only when the owner has not moved it', async () => {
    const doc = globalThis.document as unknown as Rec
    try {
      for (const [active, moves] of [[undefined, ['Confirm']], [{}, []]] as const) {
        serve(OWNER)
        const m = mount(http(422), [])
        atLocation(INSPECT, () => again(m))
        decideOn(m, 'complete_fix')
        again(m)
        doc['activeElement'] = active
        const seen = m.focusLog.length
        await settle()
        expect([err(again(m)), m.focusLog.slice(seen)]).toEqual(['Bad gateway.', [...moves]])
      }
    } finally { Reflect.deleteProperty(doc, 'activeElement') }
  })

  test('a re-run 409 closes only that run: the same Card\u2019s fresh choices for its newer run are offered and post their own pin', async () => {
    serve(OWNER)
    const m = page((_path: string, o?: { method?: string; body?: unknown }) => {
      if (o?.method !== 'POST') return {}
      return (o.body as Rec | undefined)?.['expected_run_id'] === 3
        ? Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'assessment Card t_417e5c9f was re-run since run 3; refresh and decide on its newest outcome' } } })
        : { ok: true, decision_id: 'd2', choice: 'spec_conflict', assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf', notified: true, message: 'Decision recorded.' }
    })
    atLocation(INSPECT, () => again(m))
    decideOn(m, 'complete_fix')
    await settle()
    expect(offered(again(m))).toEqual([])
    const rerun = ACTIONS.map(a => ({ ...a, pins: { ...a.pins, expected_run_id: 4 } }))
    serve(OWNER, [{ ...ITEM_ROW, actions: rerun }], { actions: rerun })  // the live feed serves run 4 of the same Card
    const tree = again(m)
    expect([offered(tree), held(tree), err(tree)]).toEqual([CHOICES, null, null])
    decideOn(m, 'spec_conflict')
    await settle()
    expect(posts(m).map(p => (p.opts === null ? undefined : (p.opts.body as Rec))?.['expected_run_id'])).toEqual([3, 4])
  })

  test('while run 3\u2019s POST is in flight or its result is unchecked, the same Card\u2019s fresh run-4 choices post nothing', async () => {
    const rerun = ACTIONS.map(a => ({ ...a, pins: { ...a.pins, expected_run_id: 4 } }))
    for (const phase of ['in-flight POST', 'unresolved read'] as const) {
      for (const c of CHOICES) {
        serve(OWNER)
        const m = phase === 'in-flight POST'
          ? mount(() => new Promise(() => undefined), [])
          : mount(NETWORK, [() => new Promise(() => undefined)])
        atLocation(INSPECT, () => again(m))
        decideOn(m, 'complete_fix')
        await settle()
        serve(OWNER, [{ ...ITEM_ROW, actions: rerun }], { actions: rerun })
        const row = find(choiceRow(again(m), c), byAttr('data-action', 'open-confirm'))
        if (row !== null) fire(row)
        const ok = find(decide(again(m)), byAttr('data-action', 'confirm'))
        if (ok !== null) fire(ok)
        await settle()
        expect([phase, c, posts(m).length]).toEqual([phase, c, 1])
      }
    }
  })

  test('the delivery result stays on the step after a refresh consumes the decision (no actions, no inbox item)', async () => {
    for (const c of CHOICES) {
      for (const notified of [false, true]) {
        const message = notified ? 'Decision recorded. The Workstream\u2019s session was asked to continue with it.'
          : 'Decision recorded, but Factonio could not wake the Workstream\u2019s session: tell the Workstream\u2019s session to continue.'
        serve(OWNER)
        const m = mount(() => ({ ok: true, decision_id: 'd1', choice: c, assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf', notified, message }), [])
        atLocation(INSPECT, () => again(m))
        decideOn(m, c)
        await settle()
        serve(OWNER, [], { actions: [] })  // consumed: the Unit serves no decision and the inbox item is gone
        const tree = again(m)
        const note = find(tree, byAttr('data-part', 'recorded'))
        expect([c, notified, note === null ? null : normText(note.node), findAll(tree, byAttr('data-action', 'open-confirm')).length]).toEqual([c, notified, message, 0])
      }
    }
  })

  test('a recorded decision shows the server message; without a wake it also warns to tell the session to continue', async () => {
    const said = 'Decision recorded, but Factonio could not wake the Workstream\u2019s session: tell the Workstream\u2019s session to continue.'
    for (const [notified, message] of [[false, said], [true, 'Decision recorded. The Workstream\u2019s session was asked to continue with it.']] as const) {
      serveInbox(OWNER, LOADING)
      env.notifications.length = 0
      const m = mount(() => ({ ok: true, decision_id: 'd1', choice: 'complete_fix', assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf', notified, message }), [])
      atLocation(INSPECT, () => again(m))
      decideOn(m, 'complete_fix')
      await settle()
      expect(normText(held(again(m)))).toBe(message)
      expect(env.notifications.filter(n => (n as Rec)['kind'] === 'warning')).toEqual(notified ? [] : [{ kind: 'warning', message }])
    }
  })
})

describe('a decision recorded here leaves the pending navigation while the reads still serve it', () => {
  const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
  const HEAD = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678'
  const LAND = { ...choice('x'), kind: 'land_change', label: 'Land', endpoint: '/land-change', confirmation: 'none', pins: { repo: 'acme/api', change_id: 571, expected_head_sha: HEAD } }
  const SIGN = { ...LAND, kind: 'countersign', label: 'Countersign', endpoint: '/countersign', confirmation: 'hold_or_sha', accepts_idempotency_key: true, pins: { ...LAND.pins, verify_card_ids: ['t_1'] },
    inputs: [{ name: 'why', label: 'Why', type: 'multiline', required: true, max_length: 4000 }] }
  const SPECIAL = { ...SIGN, kind: 'countersign_specialists', pins: { ...LAND.pins, specialist_reviewer_ids: ['sec'], policy_revision: 'r' } }
  const gate = (id: string, kind: string, action: Rec, o: Rec = {}) => ({ ...ITEM_ROW, id, kind, title: id, sentence: id, reason: id, card_id: null, actions: [action], intervention: null, ...o })
  const http = (code: number) => () => Promise.reject({ status: code, body: { detail: { code: 'conflict', message: 'Refused.' } } })
  const recorded = () => ({ ok: true })
  /** The sidebar and the page of one context; every write answers `post`, every read what `reads` says of its path. */
  function open(post: () => unknown, reads: (path: string) => unknown = () => Promise.reject(new TypeError('offline'))) {
    const [pane, work] = mountAreas(['pane', 'page'], { focused: S, storage: makeStorage(), rest: (path, o) => (o?.method === 'POST' ? post() : reads(path)) }) as [Mounted, Mounted]
    return { pane, work }
  }
  /** Run the sidebar's read of `key` now. */
  async function read(m: Mounted, key: string) {
    again(m)
    await env.queries.find(q => q.enabled && q.key.slice(2).join('/') === key)?.fn?.({} as never)
  }
  const listed = (tree: unknown) => findAll(tree, byAttr('data-action', 'pick-item')).map(h => h.node.props['data-id'])
  const selected = (tree: unknown) => find(tree, hasCls('fc2-work-item'))?.node.props['data-id'] ?? null
  const WORK = '#/factonio?tab=work'

  test('a Retry-limit choice: no row in the sidebar or Work, which has none to show its receipt; refused or unknown keeps it, a fresh read that still asks brings it back', async () => {
    const asked = { ...ITEM_ROW, intervention: { ...ITEM_ROW.intervention, responses: [] } }
    const landing = gate('land:9', 'land_change', LAND, { unit_key: 'pr:9' })
    for (const [name, post, gone] of [['recorded', recorded, true], ['409', http(409), false], ['422', http(422), false], ['500', http(500), false], ['no answer', () => Promise.reject(new TypeError('fetch failed')), false]] as const) {
      const items = [asked, landing]
      serve(OWNER, items)
      const { pane, work } = open(post, path => (path.startsWith('/v2/inbox?') ? { ...inbox(items), scope: 'session' } : Promise.reject(new TypeError('offline'))))
      const shown = () => { const page = atLocation(WORK, () => again(work)); return [name, askIds(again(pane)), listed(page), selected(page)] }
      const both = [name, ['land:9', ITEM], [ITEM, 'land:9'], ITEM]  // the sidebar: the Workstream's own, then its Unit's
      expect(shown()).toEqual(both)
      atLocation(INSPECT, () => again(work))
      decideOn(work, 'complete_fix')
      await settle()
      expect(shown()).toEqual(gone ? [name, ['land:9'], ['land:9'], 'land:9'] : both)
      if (!gone) continue
      expect(normText(held(atLocation(INSPECT, () => again(work))))).toContain('Your decision is recorded.')
      await read(pane, `inbox/session/${S}`)
      expect(shown()).toEqual(both)
    }
  })

  test('a recorded Land keeps its row in both, for its receipt', async () => {
    serve(null, [gate('land:1', 'land_change', LAND)], { need: null })
    const { pane, work } = open(recorded)
    await submit(pane, LAND)
    const tree = again(pane)
    expect([askIds(tree), normText(askItem(tree, 'land:1'))]).toEqual([['land:1'], expect.stringContaining('Recorded')])
    expect(listed(atLocation(WORK, () => again(work)))).toEqual(['land:1'])
  })

  /** Open the sidebar's one pending question and submit it: a click, or a countersign's reason and typed SHA. */
  async function submit(pane: Mounted, action: Rec) {
    const id = String(askIds(again(pane))[0])
    const press = (act: string) => fire(find(askItem(again(pane), id), byAttr('data-action', act)))
    const type = (name: string, value: string) => (get(again(pane), n => n.props['name'] === name || n.props['data-action'] === name).props['onChange'] as (e: unknown) => void)({ target: { value } })
    toggleAsk(pane, id)
    if (action['confirmation'] === 'none') press('run')
    else {
      press('open-confirm')
      type('why', 'Accepted.')
      press('type-sha')
      type('sha', HEAD)
      press('confirm-sha')
    }
    await settle()
  }
  const pointers = (m: Mounted) => findAll(again(m), n => hasCls('fc2-u-pointer')(n) || hasCls('fc2-rws-need')(n)).length

  for (const [name, action] of [['Land', LAND], ['a countersign', SIGN], ['a specialist countersign', SPECIAL]] as const) {
    test(`${name}: the inbox answering first gives the open Unit no pointer to it; an unrecorded or refused one, or a fresh read that still asks, does`, async () => {
      const need = { item_id: 'ask:1', kind: action.kind === 'land_change' ? 'land_change' : 'review_rejection' }
      const asked = gate(need.item_id, need.kind, action)
      for (const [post, sends, shows] of [[recorded, true, 0], [http(409), true, 1], [http(422), true, 1], [recorded, false, 1]] as const) {
        serve(null, [asked], { need, actions: [] })
        const { pane } = open(post, path => (path.startsWith(`/v2/workstreams/${WS}`) ? detail(null, { need, actions: [] }) : {}))
        again(pane)
        toggleUnit(pane)
        expect(pointers(pane)).toBe(0)
        if (sends) await submit(pane, action)
        expect([pointers(pane), pane.posts().length]).toEqual([0, sends ? 1 : 0])
        serve(null, [], { need, actions: [] })
        expect(pointers(pane)).toBe(shows)
        if (shows === 1) continue
        await read(pane, `inbox/session/${S}`)
        expect(pointers(pane)).toBe(0)
        await read(pane, `workstream/${WS}`)
        expect(pointers(pane)).toBe(1)
      }
    })
  }

  test('a Design approval: the Workstream\u2019s own need line follows the same rule', async () => {
    const APPROVE = { ...LAND, kind: 'approve_design', label: 'Approve', endpoint: '/trail/decisions', pins: { workstream: WS, phase: 'design', decision: 'approve' } }
    const need = { item_id: 'design:1', kind: 'approve_design' }
    const framed = (items: unknown[]) => {
      serve(null, items, { need: null })
      const v2 = env.queryData['v2'] as (q: Opts) => QueryResult
      const list = { scope: 'session', next_cursor: null, has_more: false, total_count: 1, counts: {}, workstreams: [{ ...summary(null, { need: null }), framing_need: need }] }
      env.queryData = { v2: (q: Opts) => (q.queryKey.slice(2).join('/') === `workstreams/session/${S}` ? ok(list) : v2(q)) }
    }
    for (const [post, shows] of [[recorded, 0], [http(409), 1]] as const) {
      framed([gate(need.item_id, need.kind, APPROVE, { unit_key: null })])
      const { pane } = open(post)
      await submit(pane, APPROVE)
      expect([pointers(pane), pane.posts().length]).toEqual([0, 1])
      framed([])
      expect(pointers(pane)).toBe(shows)
    }
  })
})

describe('Inspector decision: an older server that still serves a required Why', () => {
  const OLD = ACTIONS.map(a => ({ ...a, pins: { workstream: WS, unit: 'perf', assessment_card_id: 't_417e5c9f', choice: String(a.pins['choice']) }, inputs: [{ name: 'why', label: 'Why', type: 'multiline' as const, required: true, max_length: 4000 }] }))
  const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
  for (const c of CHOICES) {
    test(`${c}: the Why field is served and required; a blank Confirm posts nothing and makes no state read; a typed one posts once with it`, async () => {
      serve(OWNER, [{ ...ITEM_ROW, actions: OLD }], { actions: OLD })
      const m = page(() => ({ ok: true, decision_id: 'd1', choice: c, assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf' }))
      atLocation(INSPECT, () => again(m))
      fire(find(choiceRow(again(m), c), byAttr('data-action', 'open-confirm')))
      const field = get(decide(again(m)), n => n.type === 'textarea')
      expect(m.focusLog.at(-1)).toBe(`fc2-ra-${c}-in`)
      fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
      await settle()
      let tree = again(m)
      expect([posts(m).length, m.rests.filter(r => r.path.startsWith('/v2/workstreams/')).length, find(decide(tree), byAttr('data-action', 'recheck'))]).toEqual([0, 0, null])
      expect(confirmForm(tree)?.node.props['data-choice']).toBe(c)
      expect(normText(decide(tree))).toContain('Why is required.')
      ;(get(decide(tree), n => n.type === 'textarea').props['onChange'] as (e: unknown) => void)({ target: { value: 'My reason.' } })
      fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
      await settle()
      expect(posts(m).map(p => p.opts?.body)).toEqual([{ workstream: WS, unit: 'perf', assessment_card_id: 't_417e5c9f', choice: c, why: 'My reason.', confirmed: true }])
      expect(field).not.toBeNull()
      tree = again(m)
      expect(normText(decide(tree))).not.toContain('recommendation is recorded as the reason')
    })
  }
})

describe('Inspector decision: quick mixed choices (only the two served with a required Why ask for one)', () => {
  const WHY = { name: 'why', label: 'Why', type: 'multiline' as const, required: true, max_length: 4000 }
  const MIXED = ACTIONS.map(a => (['different_approach', 'spec_conflict'].includes(String(a.pins['choice'])) ? { ...a, inputs: [WHY] } : a))
  const settle = async () => { for (let i = 0; i < 6; i++) await tick() }
  const mount = () => {
    serve(OWNER, [{ ...ITEM_ROW, actions: MIXED }], { actions: MIXED })
    const m = page(() => ({ ok: true, decision_id: 'd1', choice: 'x', assessment_card_id: 't_417e5c9f', workstream: WS, unit: 'perf' }))
    atLocation(INSPECT, () => again(m))
    return m
  }
  const pins = (c: string) => ({ workstream: WS, unit: 'perf', assessment_card_id: 't_417e5c9f', expected_run_id: 3, choice: c })

  test('quick: the footer tells mixed choices apart and each row keeps its served consequence', () => {
    const tree = again(mount())
    const said = normText(decide(tree))
    expect(said).toContain('A choice that asks for your reason records it; any other records the Retry assessment\u2019s recommendation as the reason.')
    expect(said).not.toContain('Each choice asks for your reason and a confirmation')
    for (const c of CHOICES) expect(normText(choiceRow(tree, c))).toContain(`Consequence of ${c}.`)
  })

  for (const c of ['different_approach', 'spec_conflict']) {
    test(`quick ${c}: blank, spaces or cancel post nothing; the kept draft posts once with the why on Confirm`, async () => {
      const m = mount()
      fire(find(choiceRow(again(m), c), byAttr('data-action', 'open-confirm')))
      fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
      await settle()
      const type = (v: string) => (get(decide(again(m)), n => n.type === 'textarea').props['onChange'] as (e: unknown) => void)({ target: { value: v } })
      type('   ')
      fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
      await settle()
      expect([posts(m).length, normText(decide(again(m)))]).toEqual([0, expect.stringContaining('Why is required.')])
      type('Stream each row.')
      fire(find(decide(again(m)), byAttr('data-action', 'cancel')))
      await settle()
      expect(posts(m).length).toBe(0)
      fire(find(choiceRow(again(m), c), byAttr('data-action', 'open-confirm')))
      fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
      await settle()
      expect(posts(m).map(p => p.opts?.body)).toEqual([{ ...pins(c), why: 'Stream each row.', confirmed: true }])
    })
  }

  test('quick: a choice served without an input posts only its pins, never a why', async () => {
    const m = mount()
    fire(find(choiceRow(again(m), 'complete_fix'), byAttr('data-action', 'open-confirm')))
    expect(find(decide(again(m)), n => n.type === 'textarea')).toBeNull()
    fire(find(decide(again(m)), byAttr('data-action', 'confirm')))
    await settle()
    expect(posts(m).map(p => p.opts?.body)).toEqual([{ ...pins('complete_fix'), confirmed: true }])
  })
})

test('contextMapFor: one map per plugin context, created on first use and shared by every later caller', () => {
  const registry = new WeakMap<object, Map<string, number>>()
  const [a, b] = [{}, {}]
  contextMapFor(registry, a).set('k', 1)
  expect([contextMapFor(registry, a).get('k'), contextMapFor(registry, b).get('k'), registry.get(a) === contextMapFor(registry, a)]).toEqual([1, undefined, true])
})
