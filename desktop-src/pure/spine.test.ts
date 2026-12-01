import { describe, expect, test } from 'bun:test'
import { calloutKindLabel, gateTone, isFramingRunning, shouldHideCardPrLink, shouldInlinePanelFooter, verdictLabel } from './spine'
import { phase1Strip } from './sidebar'
import type { Card, PanelLane, WorkstreamPanel } from '../types/domain'

const card = (o: Partial<Card> & { id: string }): Card => o as Card

describe('gateTone', () => {
  test('a running gate reads blue; every other state keeps the A2 gate tone', () => {
    expect(gateTone({ state: 'running' })).toBe('run')
    expect(gateTone({ state: 'merged' })).toBe('ok')
    expect(gateTone({ state: 'ready' })).toBe('warn')
    expect(gateTone({ state: 'pending' })).toBe('wait')
    expect(gateTone({ state: 'toString' })).toBe('wait')
    expect(gateTone(null)).toBe('wait')
    expect(gateTone(undefined)).toBe('wait')
  })
})

describe('isFramingRunning', () => {
  test('true while any framing step runs', () => {
    expect(isFramingRunning([])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'warn' }])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'run' }])).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'running', design: null }, null).items)).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'running', design: null }, { kind: 'investigate', reportExists: false }).items)).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'done', design: 'awaiting' }, null).items)).toBe(false)
  })
})

const pLane = (cardId: string, phase = 'verify-diff'): PanelLane => ({ cardId, vendor: 'v', model: 'm', phase, status: 'done', verdict: 'pass', bucket: 'pass', summary: null })
const panelOf = (over: Partial<WorkstreamPanel> = {}): WorkstreamPanel => ({
  id: 'vp_1', consensus: 'pass', recorded: null, lanes: [pLane('a'), pLane('b')], decided: 2, vendors: ['v'], hasDisagreement: false,
  dissent: null, missingLaneIds: [], expectedLaneCount: null, reason: null, createdAt: 0, ...over
})
const rc = (...ids: string[]) => ids.map(id => card({ id }))

describe('shouldInlinePanelFooter', () => {
  test('flat footer only when every lane card renders above and no lane is missing', () => {
    expect(shouldInlinePanelFooter(panelOf(), rc('a', 'b'))).toBe(true)
    expect(shouldInlinePanelFooter(panelOf(), rc('b', 'x', 'a'))).toBe(true)
  })
  test('full diagnostic strip otherwise', () => {
    expect(shouldInlinePanelFooter(null, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(undefined, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), [])).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [pLane('a'), pLane('b', 'verify-blackbox')] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ reason: '1 expected lane(s) missing: c' }), rc('a', 'b'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ missingLaneIds: ['c'] }), rc('a', 'b'))).toBe(false)
  })
})

describe('shouldHideCardPrLink', () => {
  const unit = { kind: 'pr', repo: 'acme/api', number: 7 }
  test('hides the chip of a card on the unit\'s own PR', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'ACME/Api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { kind: 'pr', number: 7 })).toBe(true)
  })
  test('keeps every other link', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 8 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/web', number: 7 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: '7' }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, kind: 'local' })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, number: null })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 0 }, { ...unit, number: 0 })).toBe(false)
    expect(shouldHideCardPrLink(null, unit)).toBe(false)
    expect(shouldHideCardPrLink(undefined, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, null)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, undefined)).toBe(false)
  })
})

describe('verdictLabel / calloutKindLabel', () => {
  test('wire verdicts read Title Case', () => {
    const cases: [unknown, string][] = [
      ['pass', 'Passed'], ['passed', 'Passed'], ['reject', 'Rejected'], ['rejected', 'Rejected'], ['changes_requested', 'Rejected'], ['inconclusive', 'Inconclusive'],
      ['pending', 'Pending'], ['blocked', 'Blocked'], ['held', 'Held'], ['queued', 'Queued'], ['running', 'Running'], ['waiting', 'Waiting'], ['skipped', 'Skipped'], ['done', 'Done'],
      [' PASS ', 'Passed'], ['REJECT', 'Rejected'], ['INCONCLUSIVE', 'Inconclusive'], [' weird ', 'Weird'], ['toString', 'Tostring'], ['constructor', 'Constructor'], ['', ''], [null, ''], [undefined, ''], [3, '']
    ]
    for (const [v, want] of cases) expect(verdictLabel(v)).toBe(want)
  })
  test('callout prefixes read calm Sentence case', () => {
    const cases: [unknown, string][] = [
      ['rejected', 'Rejected'], ['needs input', 'Needs reply'], ['needs_input', 'Needs reply'], ['held', 'Held'], ['error', 'Error'], ['blocked', 'Blocked'],
      ['triage', 'Triage'], ['missing', 'Missing'], ['disagree', 'Disagree'], ['Missing', 'Missing'], [' NEEDS_INPUT ', 'Needs reply'], ['advisory', 'Advisory'], [7, ''], ['constructor', 'Constructor'], ['', ''], [null, '']
    ]
    for (const [v, want] of cases) expect(calloutKindLabel(v)).toBe(want)
  })
})
