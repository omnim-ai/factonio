// Sidebar triage: disjoint Active / Needs action / Done buckets, compact-strip predicates, the
// barrier-scrubbed Reply in chat prompt (prefill + focus, never submit, clipboard fallback), and
// the rendered All / Active behavior of scheduled, unknown-status and completed workstreams.
// Ported from the `runSidebarTriageScenarios` smoke suite of tests/test_desktop_plugin.py.
import { afterEach, describe, expect, test } from 'bun:test'
import type { Card, LooseCard, WorkstreamArena, WorkstreamPanel } from '../types/domain'
import { formatReplyPrompt } from '../pure/barrier'
import { isCompactArena, isCompactPanel } from '../pure/panels'
import { filterCards, matchStatus, statusBucket, statusCounts } from '../pure/workstreams'
import { env, must } from './harness'

type Raw = Record<string, unknown>
const WS = 'acme-web-triage'
const c = (id: string, status: string, extra: Raw = {}): Raw => ({ id, workstream: WS, phase: 'implement', status, title: `[implement] ${id}`, created_at: 100, ...extra })
const TRIAGE: Raw[] = [
  c('t_run', 'running'), c('t_ready', 'ready'), c('t_todo', 'todo'), c('t_rev', 'review'), c('t_sched', 'scheduled'), c('t_odd', 'archived'),
  c('t_ask', 'blocked', { block_kind: 'needs_input', block_reason: 'Pick a palette' }), c('t_blk', 'blocked', { block_kind: 'dependency' }), c('t_tri', 'triage'),
  c('t_ok', 'done'),
  c('t_rej', 'done', { phase: 'verify-diff', verdict: 'reject', created_at: 200 }),
  c('t_inc', 'done', { phase: 'verify-blackbox', verdict: 'inconclusive', created_at: 200 }),
  c('t_rej_old', 'done', { workstream: 'acme-web-fixed', phase: 'verify-diff', verdict: 'reject', created_at: 100 }),
  c('t_rej_fix', 'done', { workstream: 'acme-web-fixed', phase: 'verify-diff', verdict: 'pass', created_at: 300 }),
]

afterEach(() => {
  env.queryData = {}
  env.focused = null
  env.notifications.length = 0
  env.navigations.length = 0
})

describe('status buckets are a strict partition', () => {
  const cards = TRIAGE as unknown as Card[]
  const byWorkstream = new Map<string, LooseCard[]>()
  for (const x of cards) byWorkstream.set(String(x.workstream), [...(byWorkstream.get(String(x.workstream)) ?? []), x as LooseCard])
  const wsOf = (x: Card) => byWorkstream.get(String(x.workstream)) ?? []
  const ids = (xs: readonly Card[]) => xs.map(x => x.id)

  test('Active + Needs action + Done = All, card by card', () => {
    const n = statusCounts(cards, byWorkstream)
    expect(n).toEqual({ all: 14, active: 6, attention: 5, done: 3 })
    expect(n.active + n.attention + n.done).toBe(n.all)
    const bucket = Object.fromEntries(cards.map(x => [x.id, statusBucket(x, wsOf(x))]))
    for (const id of ['t_run', 't_ready', 't_todo', 't_rev', 't_sched', 't_odd']) expect([id, bucket[id]]).toEqual([id, 'active'])
    for (const id of ['t_ask', 't_blk', 't_tri', 't_rej', 't_inc']) expect([id, bucket[id]]).toEqual([id, 'attention'])
    // A reject resolved by a later pass of the same phase is cleanly done.
    expect([bucket['t_ok'], bucket['t_rej_old'], bucket['t_rej_fix']]).toEqual(['done', 'done', 'done'])
  })

  test('each tile shows exactly its count and Done never shows an unresolved verify reject', () => {
    const n = statusCounts(cards, byWorkstream)
    const f = Object.fromEntries(['all', 'active', 'attention', 'done'].map(k => [k, ids(filterCards(cards, byWorkstream, k, 'all'))]))
    for (const k of ['active', 'attention', 'done'] as const) expect([k, f[k]?.length]).toEqual([k, n[k]])
    expect([...(f['active'] ?? []), ...(f['attention'] ?? []), ...(f['done'] ?? [])].sort()).toEqual([...(f['all'] ?? [])].sort())
    expect(f['done']).not.toContain('t_rej')
    expect(f['done']).not.toContain('t_inc')
    expect(matchStatus(must(cards[0]), 'bogus', wsOf(must(cards[0])))).toBe(true)
  })
})

describe('compact strip predicates', () => {
  test('only a clean synthesized cross-vendor arena folds to one line', () => {
    const arena = (o: Raw = {}) => ({ arena_id: 'ar_1', status: 'synthesized', legacy: false, advisories: [], judge: { cross_vendor: true }, candidates: [], ...o }) as unknown as WorkstreamArena
    const cases = {
      clean: arena(), advisory: arena({ advisories: ['x'] }), sameVendor: arena({ judge: { cross_vendor: false } }), unknownJudge: arena({ judge: { cross_vendor: null } }),
      legacy: arena({ legacy: true }), degraded: arena({ status: 'degraded' }), blocked: arena({ status: 'blocked' }), judging: arena({ status: 'judging' }), none: null,
    }
    expect(Object.fromEntries(Object.entries(cases).map(([k, v]) => [k, isCompactArena(v)])))
      .toEqual({ clean: true, advisory: false, sameVendor: false, unknownJudge: false, legacy: false, degraded: false, blocked: false, judging: false, none: false })
  })

  test('only a clean, agreed, complete panel pass folds to one line', () => {
    const panel = (o: Raw = {}) => ({ id: 'vp_1', consensus: 'pass', hasDisagreement: false, missingLaneIds: [], reason: null, lanes: [], ...o }) as unknown as WorkstreamPanel
    const cases = {
      clean: panel(), disagree: panel({ hasDisagreement: true }), missing: panel({ missingLaneIds: ['t_2'] }), reason: panel({ reason: '1 expected lane(s) missing' }),
      reject: panel({ consensus: 'reject' }), inconclusive: panel({ consensus: 'inconclusive' }), pending: panel({ consensus: 'pending' }), none: null,
    }
    expect(Object.fromEntries(Object.entries(cases).map(([k, v]) => [k, isCompactPanel(v)])))
      .toEqual({ clean: true, disagree: false, missing: false, reason: false, reject: false, inconclusive: false, pending: false, none: false })
  })
})

describe('Reply in chat prompt', () => {
  test('is barrier-scrubbed and never carries a bogus id', () => {
    expect(formatReplyPrompt({ id: 't_ask', phase: 'define', status: 'blocked', block_kind: 'needs_input', title: '[define] Confirm the Phase filter', block_reason: 'Keep the pipeline bar,\n or drop it?' }))
      .toBe('Re: Factonio define card t_ask (Confirm the Phase filter)\n> Keep the pipeline bar, or drop it?\n\nMy answer: ')
    const holdout = formatReplyPrompt({ id: 't_ask', phase: 'verify-blackbox', title: '[verify] see holdout/scenario-1.md', block_reason: 'Compare with HOLDOUT scenario 3' })
    expect(holdout).not.toMatch(/holdout/i)
    expect(holdout).toBe('Re: Factonio behavior check card t_ask\n\nMy answer: ')
    expect(formatReplyPrompt({ id: 't_x; rm -rf /', phase: 'implement', title: 'x' })).toBe('Re: Factonio build card (x)\n\nMy answer: ')
    expect(formatReplyPrompt(null)).toBe('Re: Factonio card\n\nMy answer: ')
  })
})
