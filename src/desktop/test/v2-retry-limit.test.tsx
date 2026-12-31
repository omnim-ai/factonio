// The Retry assessment step (served `retry_limit`): the rail's stage row before the Merge Gate (closed by default,
// served label and sentence, opened detail), the closed Unit's one head line, the Retry-limit Needs-you entry (no
// rail control, its links to the Unit and its Inspector step); the Inspector's step, panel, fix inventory, History
// entry and the owner's four choices through the shipped confirm form; an older backend draws none of it.
import { afterEach, beforeEach, describe, expect, spyOn, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { Mounted, QueryResult } from './harness'
import { askIds, askItem, atLocation, byAttr, env, find, findAll, fire, get, hasCls, makeStorage, mountArea, mountAreas, normText, servedSpines, tick, toggleAsk } from './harness'

const { contextMapFor } = await import('../api/locks')

type Opts = UseQueryOptions<unknown>
type Rec = Record<string, unknown>

const NOW = 1_800_000_000_000
const S = 'sess_rl'
const WS = 'insights-perf'
const ITEM = `decision:${WS}:571`
const CAPS = ['v2_events', 'v2_inbox', 'v2_meta_taxonomy', 'v2_question', 'v2_refresh', 'v2_trail', 'v2_workstreams']
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const TAXONOMY = {
  version: '1', decision_types: [], results: [], categories: [], phases: [], workstream_statuses: [],
  stages: [{ code: 'build', label: 'Build' }, { code: 'mechanical_verification', label: 'Mechanical Verification' }, { code: 'ai_verification', label: 'AI Verification' }, { code: 'merge_gate', label: 'Merge Gate' }],
  inbox_kinds: [{ code: 'decision', label: 'Owner question' }], card_phases: [{ code: 'assess', label: 'Retry assessment' }, { code: 'define', label: 'Define' }],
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
  kind: 'decide', label: `Choose ${c}`, consequence_label: `Consequence of ${c}.`, enabled: true, disabled_reason: null, endpoint: '/v2/decide', method: 'POST',
  pins: { stream: WS, question: 'e_0123456789ab', digest: 'a'.repeat(64), option: c }, inputs: [{ name: 'note', label: 'Note', type: 'multiline', required: false, max_length: 4000 }],
  confirmation: 'confirm', accepts_idempotency_key: false, ...o,
})
const ACTIONS = CHOICES.map(c => choice(c))
const NEED = { item_id: ITEM, kind: 'decision' }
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
  id: ITEM, kind: 'decision', needs_you: true, title: 'Insights 3', sentence: 'Retry limit: choose what happens next', context: 'Insights 3', workstream: WS, unit_key: 'pr:571',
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
    if (q.queryKey[3] === 'question' && q.queryKey[5] === 'e_0123456789ab') return ok(ITEM_ROW)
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
    expect(findAll(everywhere, n => n.props['data-kind'] === 'decide').length).toBe(0)
    expect(findAll(everywhere, n => typeof n.props['data-action'] === 'string' && String(n.props['data-action']).includes('confirm')).length).toBe(0)
  })

  test('an unusable assessment explains the stop in the rail and Inspector without offering a decision', () => {
    const sentence = 'The Retry assessment finished without a usable result because its fix inventory is malformed; no choice can be recorded until it is corrected.'
    const assessment = { ...ASSESSMENT, outcome: null, outcome_label: null, why: null, recommendation: null, inventory: [] }
    serve({ ...DECIDE, sentence, label: 'Finished without a usable result', assessment, decision: null, amendment: null }, [], { need: null, actions: [] })
    const m = rail()
    again(m)
    toggleUnit(m)
    fire(find(retryRow(again(m))?.node, byAttr('data-action', 'stage')))
    const p = page()
    const panel = atLocation(`${INSPECT}&stage=retry_limit`, () => again(p))
    for (const row of [retryRow(again(m))?.node, stagePanel(panel)]) {
      expect(normText(row)).toContain(sentence)
      expect(normText(row)).not.toContain('You decide in the dashboard.')
      expect(findAll(row, n => n.props['data-kind'] === 'decide')).toHaveLength(0)
    }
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
    expect(normText(entry)).toContain(ITEM_ROW.intervention.why)
    expect(find(entry, byAttr('data-action', 'show-unit'))).not.toBeNull()
    const link = get(entry, n => n.type === 'a' && normText(n).startsWith('Action in dashboard'))
    expect(String(link.props['href'])).toContain(`item=${encodeURIComponent(ITEM)}`)
    const inspect = get(entry, n => n.type === 'a' && normText(n).startsWith('Open in Inspector'))
    expect(String(inspect.props['href'])).toContain(`ws=${WS}&unit=pr%3A571&stage=retry_limit`)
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
  const WORK = '#/factonio?tab=work'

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
    const APPROVE = { ...LAND, kind: 'decide', label: 'Approve', endpoint: '/v2/decide', pins: { stream: WS, question: 'e_aa1234567890', digest: 'c'.repeat(64), option: 'approve_design' } }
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

test('contextMapFor: one map per plugin context, created on first use and shared by every later caller', () => {
  const registry = new WeakMap<object, Map<string, number>>()
  const [a, b] = [{}, {}]
  contextMapFor(registry, a).set('k', 1)
  expect([contextMapFor(registry, a).get('k'), contextMapFor(registry, b).get('k'), registry.get(a) === contextMapFor(registry, a)]).toEqual([1, undefined, true])
})
