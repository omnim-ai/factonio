// Strict session scoping of the rendered sidebar (decision d_f7ce99cb5c4d): the pane only ever
// queries `/workstreams?session_id=<focused>` (falling back to `/cards?session_id=<focused>` on a legacy
// gateway), never the unscoped `/cards`, and an unfocused or empty
// session renders the calm empty state instead of another session's workstreams.
import { describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import { env, find, findAll, mountPane, normText, text } from './harness'

const OTHER = [{
  id: 't_other_1', workstream: 'acme-api-other-session', session_id: 'sess_other', phase: 'implement', status: 'running',
  title: '[implement] Unrelated workstream', parents: [], created_at: 1_800_000_000, started_at: 1_800_000_010,
  completed_at: null, runs: 1, elapsed_seconds: 30, active_duration_seconds: 30,
}]
const BY_PATH: Record<string, unknown> = {
  '/cards': { cards: OTHER, counts: { running: 1, total: 1 } },
  '/cards?session_id=sess_empty': { cards: [], counts: { total: 0 } },
  '/cards?session_id=sess_other': { cards: OTHER, counts: { running: 1, total: 1 } },
}

const answerCards = (opts: UseQueryOptions<unknown>) => {
  if (opts.enabled === false) return { data: undefined, isLoading: false, isError: false, dataUpdatedAt: 0 }
  const tag = String(opts.queryKey[2] ?? '')
  const path = tag === 'all' ? '/cards' : `/cards?session_id=${encodeURIComponent(tag)}`
  return { data: BY_PATH[path] ?? { cards: [], counts: {} }, isLoading: false, isError: false, dataUpdatedAt: Date.now() }
}

async function renderFor(focused: string | null) {
  env.queryData = { cards: answerCards, trail: { data: { decisions: [], summary: {} }, isLoading: false, isError: false } }
  const m = mountPane({ focused, rest: p => BY_PATH[p] ?? { cards: [], counts: {} } })
  const tree = m.render()
  const cardQueries = env.queries.filter(q => q.key[1] === 'workstreams')
  for (const q of cardQueries.filter(x => x.enabled)) await q.fn({ queryKey: q.key, signal: new AbortController().signal })
  const empty = find(tree, n => n.props['className'] === 'fc-sb-empty')
  return {
    rests: m.rests.map(r => r.path),
    sections: findAll(tree, n => n.type === 'section' && Boolean(n.props['data-workstream'])).map(h => h.node.props['data-workstream']),
    emptyTitle: empty ? normText(find(empty.node, n => n.type === 'h3')?.node) : null,
    emptyCta: empty ? find(empty.node, n => n.type === 'button') : null,
    skeleton: find(tree, n => n.props['className'] === 'fc-sb-skel') !== null,
    buttons: findAll(tree, n => n.type === 'button').map(h => text(h.node).replace(/\s+/g, ' ').trim()),
  }
}

describe('sidebar strict session scoping', () => {
  test('a focused session with zero cards never falls back to the unscoped /cards', async () => {
    const r = await renderFor('sess_empty')
    expect(r.rests).toEqual(['/workstreams?session_id=sess_empty', '/cards?session_id=sess_empty'])
    expect(r.sections).toEqual([])
    expect(r.emptyTitle).toBeTruthy()
    expect(r.emptyCta).toBeNull()
    expect(r.skeleton).toBe(false)
    for (const b of r.buttons) expect(b).not.toMatch(/all sessions|this session|this thread/i)
  })

  test('an unfocused session sends no /cards request and renders the empty state', async () => {
    const r = await renderFor(null)
    expect(r.rests).toEqual([])
    expect(r.sections).toEqual([])
    expect(r.emptyTitle).toBeTruthy()
    expect(r.emptyCta).toBeNull()
    expect(r.skeleton).toBe(false)
    for (const b of r.buttons) expect(b).not.toMatch(/all sessions|this session|this thread/i)
  })

  test('a focused session with cards renders only its own workstream', async () => {
    const r = await renderFor('sess_other')
    expect(r.rests).toEqual(['/workstreams?session_id=sess_other', '/cards?session_id=sess_other'])
    expect(r.sections).toEqual(['acme-api-other-session'])
  })
})
