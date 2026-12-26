import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { nextAsk, placeAsks, slot } from './cards'
import type { Ask, Place } from './cards'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1100, numRuns: 200 } as const

const ask = (id: string, o: Partial<Ask> = {}): Ask => ({ id, kind: 'land_change', workstream: 'alpha', unit_key: null, repo: 'acme', ...o })
const place = (workstream: string, units: string[] = [], stages: [string, string][] = []): Place => ({ workstream, units, stages: new Map(stages) })
const shown = (m: ReadonlyMap<string, readonly Ask[]>) => [...m].filter(([, rows]) => rows.length > 0).map(([at, rows]) => [at, rows.map(r => r.id)])

describe('placeAsks', () => {
  test('a unit question sits under its own Workstream and Unit, never under an equal Unit key elsewhere', () => {
    const got = placeAsks([ask('b', { workstream: 'beta', unit_key: 'pr:1' }), ask('a1', { unit_key: 'pr:1' }), ask('a2', { unit_key: 'pr:1' })], [place('alpha', ['pr:1']), place('beta', ['pr:1'])], null)
    expect(shown(got)).toEqual([[slot('unit', 'alpha', 'pr:1'), ['a1', 'a2']], [slot('unit', 'beta', 'pr:1'), ['b']]])
  })

  test('a stage question sits at the stage its served step names; a Design or Plan one without a step at Design or Define; the rest at the Workstream', () => {
    const asks = [ask('w'), ask('missing', { unit_key: 'pr:9' }), ask('d', { kind: 'approve_design' }), ask('named', { kind: 'reply_blocked' }), ask('plan', { kind: 'plan_decision' }), ask('u', { unit_key: 'pr:1' })]
    expect(shown(placeAsks(asks, [place('alpha', ['pr:1'], [['named', 'define']])], null))).toEqual([
      [slot('define', 'alpha'), ['named', 'plan']], [slot('design', 'alpha'), ['d']], [slot('workstream', 'alpha'), ['w', 'missing']], [slot('unit', 'alpha', 'pr:1'), ['u']]])
  })

  test('Harness is the Repository\u2019s, even beside a Workstream; what no listed Workstream holds stays in a labelled place', () => {
    const asks = [ask('off', { workstream: 'gone', unit_key: 'pr:1' }), ask('h', { kind: 'approve_harness' }), ask('r', { workstream: null }), ask('none', { workstream: null, repo: null }), ask('blank', { workstream: '', repo: '' })]
    expect(shown(placeAsks(asks, [place('alpha')], null))).toEqual([[slot('away', 'gone'), ['off']], [slot('repo', 'acme'), ['h', 'r']], [slot('unlinked'), ['none', 'blank']]])
    // Without a Repository, a Harness question keeps the Workstream it names.
    expect(shown(placeAsks([ask('h', { kind: 'approve_harness', repo: null })], [place('alpha')], null))).toEqual([[slot('workstream', 'alpha'), ['h']]])
  })

  test('an open review keeps its place while that can show: a late Workstream never moves it; its own Unit going does', () => {
    const a = ask('a', { unit_key: 'pr:1' })
    const here = [place('alpha', ['pr:1'])]
    for (const held of [slot('away', 'alpha'), slot('repo', 'acme'), slot('unlinked')]) expect(shown(placeAsks([a, ask('b', { unit_key: 'pr:1' })], here, ['a', held]))).toEqual([[slot('unit', 'alpha', 'pr:1'), ['b']], [held, ['a']]])
    expect(shown(placeAsks([a], here, ['a', slot('workstream', 'alpha')]))).toEqual([[slot('workstream', 'alpha'), ['a']]])
    expect(shown(placeAsks([a], [], ['a', slot('unit', 'alpha', 'pr:1')]))).toEqual([[slot('away', 'alpha'), ['a']]])
    expect(shown(placeAsks([a], here, ['other', slot('unlinked')]))).toEqual([[slot('unit', 'alpha', 'pr:1'), ['a']]])
  })

  const arbAsk = fc.record({ id: fc.constantFrom('a', 'b', 'c', 'd', 'e', 'f'), kind: fc.constantFrom('land_change', 'approve_design', 'plan_decision', 'approve_harness', 'reply_blocked'),
    workstream: fc.constantFrom('alpha', 'beta', 'gone', null), unit_key: fc.constantFrom('pr:1', 'pr:2', 'pr:9', null), repo: fc.constantFrom('acme', 'other', null) })
  const arbPlaces = fc.shuffledSubarray([place('alpha', ['pr:1', 'pr:2'], [['a', 'define']]), place('beta', ['pr:2', 'pr:1'], [['b', 'design']])])
  const arbHeld = fc.option(fc.tuple(fc.constantFrom('a', 'b', 'zz'), fc.constantFrom(slot('away', 'alpha'), slot('unit', 'alpha', 'pr:1'), slot('unlinked'))), { nil: null })

  test('property: every id has exactly one place, whatever repeats, order or list is served', () => {
    fc.assert(fc.property(fc.array(arbAsk, { maxLength: 12 }), arbPlaces, arbHeld, (asks, places, held) => {
      const ids = [...placeAsks(asks, places, held).values()].flat().map(a => a.id)
      expect([...ids].sort()).toEqual([...new Set(asks.map(a => a.id))].sort())
    }), FC)
  })

  test('property: reordering the inbox moves no question to another place; inside one the inbox order holds', () => {
    fc.assert(fc.property(fc.uniqueArray(arbAsk, { selector: a => a.id }), arbPlaces, (asks, places) => {
      const where = (list: readonly Ask[]) => new Map([...placeAsks(list, places, null)].flatMap(([at, rows]) => rows.map(r => [r.id, at] as const)))
      const back = where([...asks].reverse())
      for (const [id, at] of where(asks)) expect(back.get(id)).toBe(at)
      for (const rows of placeAsks(asks, places, null).values()) expect(rows).toEqual(asks.filter(a => rows.includes(a)))
    }), FC)
  })
})

describe('nextAsk', () => {
  /** Press Next `n` times as the sidebar does: a visited answer starts a new round. */
  const walk = (order: readonly string[], n: number, visited: ReadonlySet<string> = new Set(), at: string | null = null) => {
    const out: (string | null)[] = []
    for (let i = 0; i < n; i++) {
      const id = nextAsk(order, visited, at)
      out.push(id)
      if (id === null) continue
      visited = new Set([...(visited.has(id) ? [] : visited), id])
      at = id
    }
    return out
  }

  test('from the start in display order, once each, then again from the top; nothing to visit is null', () => {
    expect(walk(['a', 'b', 'c'], 5)).toEqual(['a', 'b', 'c', 'a', 'b'])
    expect([nextAsk([], new Set(), null), nextAsk([], new Set(['a']), 'a'), nextAsk(['a'], new Set(['a']), 'a')]).toEqual([null, null, 'a'])
  })

  test('a manual selection anchors it; a handled question is skipped; an arrival is visited before any repeat', () => {
    expect(walk(['a', 'b', 'c'], 4, new Set(['b']), 'b')).toEqual(['c', 'a', 'b', 'c'])
    // `a` was visited, `b` became handled: the next unvisited one, not `a` again.
    expect(nextAsk(['a', 'c'], new Set(['a', 'b']), 'b')).toBe('c')
    // `new` arrives above where the owner stands: after the rest below, before any repeat.
    expect(walk(['new', 'a', 'b', 'c'], 3, new Set(['a', 'b']), 'b')).toEqual(['c', 'new', 'a'])
  })

  test('a decided question leaves its place to what followed it in the last display that held it; the last one leaves the top', () => {
    const trail = ['a', 'b', 'c', 'd']
    const after = (order: string[], at: string) => { const id = nextAsk(order, new Set(), at, trail); return [id, ...walk(order, order.length - 1, new Set([id ?? '']), id)] }
    expect(after(['a', 'b', 'd'], 'c')).toEqual(['d', 'a', 'b'])
    expect(after(['a', 'c'], 'b')).toEqual(['c', 'a'])
    expect(after(['a', 'b', 'c'], 'd')).toEqual(['a', 'b', 'c'])
    // Still asking, its own place holds whatever the trail says.
    expect(nextAsk(['b', 'a', 'd'], new Set(), 'a', trail)).toBe('d')
  })

  test('property: one full round visits every question exactly once, from any anchor', () => {
    fc.assert(fc.property(fc.uniqueArray(fc.string({ minLength: 1, maxLength: 3 }), { minLength: 1, maxLength: 8 }), fc.nat(), (order, k) => {
      const at = order[k % order.length] ?? null
      expect([...walk(order, order.length)].sort()).toEqual([...order].sort())
      expect([at, ...walk(order, order.length - 1, new Set([at ?? '']), at)].sort()).toEqual([...order].sort())
    }), FC)
  })
})
