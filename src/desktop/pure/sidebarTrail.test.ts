import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { governingTrailFromMeta, shouldPollLegacySidebarTrail, withLoadedTrail, workstreamTrailRequest, workstreamTrailView } from './sidebarTrail'
import type { TrailDecision, WorkstreamMeta } from '../types/domain'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 2117, numRuns: 100 } as const
const named = fc.string({ minLength: 1, maxLength: 12 }).filter(s => s.trim() !== '')

describe('workstreamTrailRequest', () => {
  test('an active named workstream requests only its own canonical ?workstream= trail', () => {
    fc.assert(fc.property(named, fc.integer({ min: 1, max: 1000 }), (ws, limit) => {
      const req = workstreamTrailRequest(ws, true, limit)
      expect(req).toEqual({ enabled: true, queryKey: ['factonio', 'workstream-trail', ws.trim(), limit], path: `/trail?workstream=${encodeURIComponent(ws.trim())}&limit=${limit}` })
      expect(req.path).not.toContain('tenant=')
    }), FC)
  })
  test('inactive, blank or non-string workstreams never request anything', () => {
    for (const ws of ['', '  \t', null, undefined, 3, {}, ['a']]) expect(workstreamTrailRequest(ws, true).enabled).toBe(false)
    fc.assert(fc.property(fc.anything(), ws => {
      const req = workstreamTrailRequest(ws, false)
      expect([req.enabled, req.path, req.queryKey[1], req.queryKey[3]]).toEqual([false, null, 'workstream-trail', 200])
    }), FC)
  })
  test('the default limit is the sidebar trail limit and the key trims the name', () => {
    expect(workstreamTrailRequest(' a b ', true)).toEqual({ enabled: true, queryKey: ['factonio', 'workstream-trail', 'a b', 200], path: '/trail?workstream=a%20b&limit=200' })
  })
})

const row = (id: string, extra: Partial<TrailDecision> = {}): TrailDecision => ({ id, ...extra })

describe('governingTrailFromMeta', () => {
  test('absent key (older backend) vs explicit null (unknown) vs an array of valid rows', () => {
    expect(governingTrailFromMeta(null)).toEqual({ present: false, rows: null })
    expect(governingTrailFromMeta(undefined)).toEqual({ present: false, rows: null })
    expect(governingTrailFromMeta({ mode: 'feature' })).toEqual({ present: false, rows: null })
    expect(governingTrailFromMeta({ governing_trail: null })).toEqual({ present: true, rows: null })
    expect(governingTrailFromMeta({ governing_trail: 'x' } as unknown as WorkstreamMeta)).toEqual({ present: true, rows: null })
    expect(governingTrailFromMeta({ governing_trail: undefined } as unknown as WorkstreamMeta)).toEqual({ present: true, rows: null })
    const rows = [row('a', { ts: '2026-01-01T00:00:00Z' }), { id: '' }, null, row('b', { ts: '2026-02-01T00:00:00Z' })] as unknown as TrailDecision[]
    expect(governingTrailFromMeta({ governing_trail: rows }).rows?.map(d => d.id)).toEqual(['b', 'a'])
    expect(governingTrailFromMeta({ governing_trail: [] })).toEqual({ present: true, rows: [] })
  })
})

describe('withLoadedTrail', () => {
  const a = row('a', { ts: '2026-01-01T00:00:00Z', result: 'gov' })
  const b = row('b', { ts: '2026-03-01T00:00:00Z' })
  const c = row('c', { ts: '2026-02-01T00:00:00Z' })
  test('an unknown governing trail stays unknown; nothing loaded keeps the governing rows as they are', () => {
    for (const loaded of [[b], [], null, undefined]) expect(withLoadedTrail(null, loaded)).toBeNull()
    const gov = [a]
    for (const loaded of [null, undefined]) expect(withLoadedTrail(gov, loaded)).toBe(gov)
  })
  test('loaded rows join the governing ones once per id (the governing copy wins), newest first', () => {
    const merged = withLoadedTrail([a], [c, { ...a, result: 'lazy' }, b, c])
    expect(merged?.map(d => [d.id, d.result ?? null])).toEqual([['b', null], ['c', null], ['a', 'gov']])
    expect(withLoadedTrail([], [c, b])?.map(d => d.id)).toEqual(['b', 'c'])
  })
  test('a supersession either snapshot knows vetoes the other\'s stale active copy', () => {
    const p = row('p', { ts: '2026-01-01T00:00:00Z', result: 'published', is_superseded: false })
    const q = row('q', { ts: '2026-02-01T00:00:00Z', result: 'failed', supersedes_id: 'p' })
    const sup = (gov: TrailDecision[], loaded: TrailDecision[]) => withLoadedTrail(gov, loaded)?.map(d => [d.id, d.result ?? null, d.is_superseded ?? null])
    expect(sup([p], [{ ...p, is_superseded: true }, q])).toEqual([['q', 'failed', null], ['p', 'published', true]])
    expect(sup([p], [{ ...p, is_superseded: true }])).toEqual([['p', 'published', true]])
    expect(sup([p, q], [p])).toEqual([['q', 'failed', null], ['p', 'published', true]])
    expect(sup([p], [{ ...q, supersedes_id: null }, c])).toEqual([['q', 'failed', null], ['c', null, null], ['p', 'published', false]])
  })
})

describe('shouldPollLegacySidebarTrail', () => {
  test('only an enabled, loaded legacy /cards payload without summaries polls', () => {
    fc.assert(fc.property(fc.boolean(), fc.option(fc.constant({ workstreams: [] }), { nil: null }), fc.option(fc.constant({ cards: [] }), { nil: undefined }), (enabled, summary, legacy) => {
      expect(shouldPollLegacySidebarTrail(enabled, summary, legacy)).toBe(enabled && summary === null && legacy !== undefined)
    }), FC)
    expect(shouldPollLegacySidebarTrail(true, undefined, null)).toBe(false)
  })
})

describe('workstreamTrailView', () => {
  test('no rows: loading, or error when failed', () => {
    for (const rows of [null, undefined]) {
      expect(workstreamTrailView(rows, false, 'w')).toEqual({ status: 'loading', byWorkstream: new Map(), byCard: new Map() })
      expect(workstreamTrailView(rows, true, 'w')).toEqual({ status: 'error', byWorkstream: new Map(), byCard: new Map() })
    }
  })
  test('rows index by canonical workstream, then legacy tenant, then the scoped workstream; cards by id', () => {
    const rows = [row('1', { workstream: 'w', tenant: 'old', card_id: 'c1' }), row('2', { tenant: 'w' }), row('3', { card_id: '  ' }), row('4', { workstream: ' ', tenant: ' ', card_id: 'c1' }), row('5', { workstream: 'x' })]
    const view = workstreamTrailView(rows, true, 'w')
    expect(view.status === 'ready' && view.stale).toBe(true)
    expect([...view.byWorkstream].map(([k, ds]) => [k, ds.map(d => d.id)])).toEqual([['w', ['1', '2', '3', '4']], ['x', ['5']]])
    expect([...view.byCard].map(([k, ds]) => [k, ds.map(d => d.id)])).toEqual([['c1', ['1', '4']]])
    expect(workstreamTrailView([], false, 'w')).toEqual({ status: 'ready', stale: false, byWorkstream: new Map(), byCard: new Map() })
  })
  test('every row lands in exactly one workstream bucket, keeping order', () => {
    const arb = fc.array(fc.record({ id: named, workstream: fc.option(fc.constantFrom('a', 'b', ''), { nil: null }), tenant: fc.option(fc.constantFrom('a', 'c', ''), { nil: null }) }), { maxLength: 20 })
    fc.assert(fc.property(arb, rows => {
      const view = workstreamTrailView(rows, false, 'w')
      const flat = [...view.byWorkstream.values()].flat()
      expect(flat.length).toBe(rows.length)
      for (const d of rows) expect(view.byWorkstream.get(d.workstream || d.tenant || 'w')).toContain(d)
    }), FC)
  })
})
