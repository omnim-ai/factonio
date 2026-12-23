// One status, one meaning: folded AI history and the line a Build retry answers from the served `check_display`, the compact spine named as its expanded
// rows, stage details that never deny a stage that started, and the tones of a card's served state.
// No JSX: views load after ./harness mocks the jsx-runtime.
import { describe, expect, test } from 'bun:test'
import type { HostNode } from './harness'
import { byAttr, expand, find, findAll, get, hasCls, normText } from './harness'

const { STYLES } = await import('../styles/styles')
const { Spine, gateIdle, spineName, stageIdle, unitSpine } = await import('../components/Spine')
const { ciSpine } = await import('../components/CiEvidence')
const { AiHistory } = await import('../views/rail/StageHistory')
const { WaitingLine } = await import('../views/rail/StageRows')
const { CardRow } = await import('../views/workstreams/Rounds')
const { stageSub } = await import('../views/workstreams/StagePanels')

type Rec = Record<string, unknown>
const h = (type: unknown, props: Rec | object): unknown => ({ type, props, key: null })
const renderOnce = (el: () => unknown): unknown => expand(el())
const LOADED = {
  results: [['pass', 'Pass', 'ok'], ['reject', 'Reject', 'bad'], ['inconclusive', 'Inconclusive', 'warn']].map(([code, label, tone]) => ({ code, label, tone })),
  card_phases: [{ code: 'verify-code', label: 'Code Check' }, { code: 'verify-behavior', label: 'Behavior Check' }],
  stages: [['build', 'Build'], ['mechanical_verification', 'Mechanical Verification'], ['ai_verification', 'AI Verification'], ['merge_gate', 'Merge Gate']].map(([code, label]) => ({ code, label })),
  merge_states: [['not_started', 'Not started'], ['checking', 'Checking'], ['held', 'Held'], ['ready', 'Ready to merge'], ['merged', 'Merged']].map(([code, label]) => ({ code, label })),
}
/** While the taxonomy loads, loaded, and loaded without the entries a view needs. */
const TAXONOMIES = [null, LOADED, { ...LOADED, results: [], card_phases: [], stages: [], merge_states: [] }]

const card = (id: string, phase: string, status: string, o: Rec = {}) => ({ id, phase, title: id, status, verdict: null, vendor: null, model_short: null, active_seconds: 9, anchor_epoch_ms: null,
  panel_id: null, superseded: false, earlier_runs: [], run_counts: null, crash_stop: null, display_status: null, ...o })
const lane = (id: string, status: string, o: Rec = {}) => card(id, 'verify-code', status, { panel_id: 'p1', ...o })
const PASS = lane('ok', 'done', { verdict: 'pass' })
const REJECT = lane('no', 'done', { verdict: 'reject' })
const ASKS = lane('asks', 'blocked', { display_status: 'needs_input' })
const STUCK = lane('stuck', 'blocked', { display_status: 'blocked' })

describe('folded AI history reads the served outcome of each check', () => {
  const cell = (cards: Rec[], verdicts: Rec, check_display: Rec | undefined, taxonomy: unknown) => {
    const round = { index: 1, started_ms: null, ended_ms: null, duration_seconds: null, verdicts, cards, mechanical: null, ...(check_display === undefined ? {} : { check_display }) }
    const tree = renderOnce(() => h(AiHistory, { unit: { rounds: [round, { ...round, index: 2, cards: [card('b2', 'build', 'running')] }] }, taxonomy }))
    const [code] = findAll(tree, n => n.type === 'td').map(x => x.node)
    const head = findAll(tree, n => n.type === 'th' && n.props['scope'] === 'col').map(x => normText(x.node))
    return [head.join(' '), normText(code as HostNode), find(code as HostNode, n => n.type === 'svg')?.node.props['data-glyph'], find(code as HostNode, n => n.props['data-tone'] !== undefined)?.node.props['data-tone']]
  }

  test('a rejection, a stop and a newer passing Panel keep their meaning whether or not the taxonomy loaded', () => {
    const cases: [string, Rec[], Rec, Rec | undefined, string[]][] = [
      ['reject beside a question', [REJECT, ASKS], { 'verify-code': 'reject' }, {}, ['Rejected', 'x', 'bad']],
      ['reject beside a hard block', [REJECT, STUCK], { 'verify-code': 'reject' }, {}, ['Rejected', 'x', 'bad']],
      ['reject alone', [REJECT], { 'verify-code': 'reject' }, {}, ['Rejected', 'x', 'bad']],
      ['an older blocked Panel, a newer passing one', [STUCK, { ...PASS, panel_id: 'p2' }], { 'verify-code': 'pass' }, {}, ['Pass', 'check', 'ok']],
      ['an older asking Panel, a newer passing one', [ASKS, { ...PASS, panel_id: 'p2' }], { 'verify-code': 'pass' }, {}, ['Pass', 'check', 'ok']],
      ['a question alone', [ASKS], {}, { 'verify-code': 'needs_input' }, ['Needs input', 'dia', 'warn']],
      ['a question beside a pass', [PASS, ASKS], { 'verify-code': 'pass' }, { 'verify-code': 'needs_input' }, ['Needs input', 'dia', 'warn']],
      ['a hard block alone', [STUCK], {}, { 'verify-code': 'blocked' }, ['Blocked', 'x', 'bad']],
      ['an older backend: the verdict, never a stopped peer', [REJECT, ASKS], { 'verify-code': 'reject' }, undefined, ['Rejected', 'x', 'bad']],
      ['an older backend: only a stopped card', [ASKS], {}, undefined, ['Needs input', 'dia', 'warn']],
    ]
    for (const [name, cards, verdicts, display, want] of cases) {
      for (const taxonomy of TAXONOMIES) expect([name, ...cell(cards, verdicts, display, taxonomy)]).toEqual([name, 'Round Code Check Behavior Check', ...want])
    }
  })
})

describe('the line a Build retry answers agrees with the folded history of that round', () => {
  const CODE = 'verify-code'
  const PASSED = card('beh', 'verify-behavior', 'done', { verdict: 'pass' })
  const said = (cards: Rec[], verdicts: Rec, check_display: Rec | undefined, taxonomy: unknown) => {
    const round = { index: 1, started_ms: null, ended_ms: null, duration_seconds: null, verdicts, cards, mechanical: null, ...(check_display === undefined ? {} : { check_display }) }
    const u = { panel: null, rounds: [round, { ...round, index: 2, verdicts: {}, check_display: {}, cards: [card('b2', 'build', 'running')] }] }
    const line = find(renderOnce(() => h(WaitingLine, { unit: u, taxonomy })), hasCls('fc2-ctx'))?.node
    const history = renderOnce(() => h(AiHistory, { unit: u, taxonomy }))
    return [line === undefined ? null : normText(line), line === undefined ? null : find(line, n => n.type === 'svg')?.node.props['data-glyph'], normText(findAll(history, n => n.type === 'td')[0]?.node as HostNode)]
  }

  test('a stop outranks the verdict beside it, a stop alone is named, a rejection and a pass keep theirs', () => {
    const cases: [string, Rec[], Rec, Rec | undefined, (string | null)[]][] = [
      ['inconclusive beside a question', [lane('eh', 'done', { verdict: 'inconclusive' }), ASKS], { [CODE]: 'inconclusive' }, { [CODE]: 'needs_input' }, ['Round 1 · Code Check Needs input', 'dia', 'Needs input']],
      ['a pass beside a question', [PASS, ASKS], { [CODE]: 'pass' }, { [CODE]: 'needs_input' }, ['Round 1 · Code Check Needs input', 'dia', 'Needs input']],
      ['a question alone, the other check passed', [ASKS, PASSED], { 'verify-behavior': 'pass' }, { [CODE]: 'needs_input' }, ['Round 1 · Code Check Needs input', 'dia', 'Needs input']],
      ['a hard block alone', [STUCK], {}, { [CODE]: 'blocked' }, ['Round 1 · Code Check Blocked', 'x', 'Blocked']],
      ['a rejection beside a question', [REJECT, ASKS], { [CODE]: 'reject' }, {}, ['Round 1 · Code Check Rejected', 'x', 'Rejected']],
      ['inconclusive alone', [lane('eh', 'done', { verdict: 'inconclusive' })], { [CODE]: 'inconclusive' }, {}, ['Round 1 · Code Check Inconclusive', 'dia', 'Inconclusive']],
      ['an unknown stop: the verdict', [REJECT], { [CODE]: 'reject' }, { [CODE]: 'later' }, ['Round 1 · Code Check Rejected', 'x', 'Rejected']],
      ['an older backend: the verdict', [REJECT, ASKS], { [CODE]: 'reject' }, undefined, ['Round 1 · Code Check Rejected', 'x', 'Rejected']],
      ['a pass: no line', [PASS], { [CODE]: 'pass' }, {}, [null, null, 'Pass']],
    ]
    for (const [name, cards, verdicts, display, want] of cases) {
      for (const taxonomy of TAXONOMIES) expect([name, ...said(cards, verdicts, display, taxonomy)]).toEqual([name, ...want])
    }
  })
})

const flow = (states: readonly string[]) => LOADED.stages.map((s, i) => ({ stage: s.code, label: s.label, status: states[i], started_ms: null, ended_ms: null }))
const unit = (states: string[], o: Rec = {}) => ({ key: 'pr:1', state: 'running', spine: states, stage_flow: flow(states), stage_hints: {}, merge_state: 'not_started', rounds: [], change: null, featured_stage: 'build', ...o })

describe('a compact spine names each stage as its expanded row does', () => {
  const HEAD = 'Build passed, Mechanical Verification passed, AI Verification passed, '
  test('the Merge Gate keeps its served word and every stage a readable name, with or without a taxonomy', () => {
    const cases: [string, string, string | null, string][] = [
      ['pending', 'ready', 'waiting', 'ready to merge'], ['pending', 'held', 'waiting', 'held'], ['pending', 'held', null, 'held'], ['running', 'checking', null, 'checking'],
      ['pass', 'merged', null, 'merged'], ['pending', 'not_started', null, 'not started'],
      // A gate a specialist review holds before its first snapshot has started, whatever `merge_state` says.
      ['warn', 'not_started', null, 'needs attention'],
    ]
    for (const [status, merge_state, hint, word] of cases) {
      const u = unit(['pass', 'pass', 'pass', status], { merge_state, stage_hints: hint === null ? {} : { merge_gate: hint } })
      for (const taxonomy of TAXONOMIES) {
        const view = unitSpine(u as never, taxonomy as never)
        expect([status, merge_state, spineName(view)]).toEqual([status, merge_state, `${HEAD}Merge Gate ${word}`])
        expect(get(renderOnce(() => h(Spine, view)), byAttr('role', 'img')).props['aria-label']).toBe(`${HEAD}Merge Gate ${word}`)
      }
      expect(stageSub(u.stage_flow[3] as never, hint, unitSpine(u as never, null).gate)).toBe(word)
    }
    const { merge_state: _m, ...older } = unit(['pass', 'pass', 'pass', 'pending'])
    expect(spineName(unitSpine(older as never, null))).toBe(`${HEAD}Merge Gate not started`)
  })

  test('historical CI: CI-derived status takes the CI word, any other keeps its own, beside a static ring', () => {
    const old = { shown: 'expired', historical: true, word: 'CI data expired', note: null, requesting: false, manual: false, lastOk: null }
    const named = (merge_state: string) => {
      const view = ciSpine(unit(['pass', 'pass', 'pass', 'running'], { merge_state }) as never, old as never, null)
      return [spineName(view), view.states[3], view.hints?.[3]]
    }
    expect(named('checking')).toEqual([`${HEAD}Merge Gate ci data expired`, 'pending', 'unconfirmed'])
    expect(named('held')).toEqual([`${HEAD}Merge Gate held`, 'pending', 'unconfirmed'])
  })
})

describe('a stage served without details', () => {
  test('says Not started only while it has not started', () => {
    const said = (stage: string, status: string, o: Rec = {}) => stageIdle(unit(LOADED.stages.map(s => (s.code === stage ? status : 'pending')), o) as never, stage as never)
    for (const [stage, label] of [['build', 'Build'], ['mechanical_verification', 'Mechanical Verification'], ['ai_verification', 'AI Verification']] as const) {
      expect(said(stage, 'pending')).toStartWith('Not started. ')
      for (const [status, hints, word] of [['needs_input', {}, 'needs input'], ['fail', {}, 'rejected'], ['fail', { [stage]: 'blocked' }, 'blocked'], ['warn', {}, 'needs attention'],
        ['running', {}, 'running'], ['pass', {}, 'passed'], ['skipped', {}, 'skipped'], ['pending', { [stage]: 'waiting' }, 'waiting']] as const) {
        expect(said(stage, status, { stage_hints: hints })).toBe(`${label} ${word}. No details are available.`)
      }
      const rounds = [{}, {}]
      expect([said(stage, 'pending', { rounds }), said(stage, 'fail', { rounds })]).toEqual(['Not started in this round yet.', `${label} rejected. No details are available.`])
    }
  })

  test('the Merge Gate: its served word, else Not started only while pending', () => {
    const said = (status: string, merge_state: string) => gateIdle(unit(['pass', 'pass', 'fail', status], { merge_state }) as never, null)
    expect([said('pending', 'held'), said('warn', 'not_started'), said('pending', 'ready')]).toEqual(['Merge Gate held.', 'Merge Gate needs attention.', 'Merge Gate ready to merge.'])
    expect(said('pending', 'not_started')).toStartWith('Not started. CI')
  })
})

describe('the state of an Inspector card', () => {
  test('a stop takes its tone over the plain card text, its mark in the full tone; a queue and a plain status stay muted', () => {
    const row = (o: Rec) => {
      const s = get(renderOnce(() => h(CardRow, { card: card('c', 'design', 'done', o) })), hasCls('fc2-card-status'))
      return [normText(s), s.props['className'], s.props['data-tone'], find(s, n => n.type === 'svg')?.node.props['data-glyph']]
    }
    const TONED = 'fc2-card-status fc2-tone'
    expect(['needs_input', 'awaiting', 'blocked', 'queued', null].map(display_status => row({ display_status }))).toEqual([
      ['Needs input', TONED, 'warn', 'dia'], ['Awaiting approval', TONED, 'warn', 'dia'], ['Blocked', TONED, 'bad', 'x'], ['Queued', TONED, 'muted', 'clock'], ['done', 'fc2-card-status', undefined, undefined],
    ])
    // Two classes and an attribute outrank the one-class `.fc2-card-status` color, wherever it stands.
    const STOPPED = '.fc2-cards .fc2-tone:is([data-tone="warn"], [data-tone="bad"])'
    expect(STYLES).toContain(`\n${STOPPED} { color: color-mix(in srgb, var(--fc2-ink) 53%, var(--fc2-fg-0)); }`)
    expect(STYLES).toContain(`\n${STOPPED} > .fc2-g { color: color-mix(in srgb, var(--fc2-ink) 82%, var(--fc2-fg-0)); }`)
    expect(STYLES).toContain('.fc2-card-status { min-width: 56px; font-size: var(--fc2-t12); color: var(--fc2-fg-2); }')
    expect(STYLES).not.toMatch(/\.fc2-cards [^{]*data-tone="muted"/u)
  })
})
