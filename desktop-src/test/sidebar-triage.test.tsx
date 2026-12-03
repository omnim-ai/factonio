// Sidebar triage: disjoint Active / Needs action / Done buckets, compact-strip predicates, the
// barrier-scrubbed Reply in chat prompt (prefill + focus, never submit, clipboard fallback), and
// the rendered All / Active behavior of scheduled, unknown-status and completed workstreams.
// Ported from the `runSidebarTriageScenarios` smoke suite of tests/test_desktop_plugin.py.
import { afterEach, describe, expect, test } from 'bun:test'
import type { Card, LooseCard, WorkstreamArena, WorkstreamPanel } from '../types/domain'
import { formatReplyPrompt } from '../pure/barrier'
import { isCompactArena, isCompactPanel } from '../pure/panels'
import { filterCards, matchStatus, statusBucket, statusCounts } from '../pure/workstreams'
import type { Hit, HostNode, Mounted } from './harness'
import { byAttr, byCls, env, find, findAll, fire, get, isCardNode, makeStorage, mountPane, must, normText, patchHost, revealCard, text } from './harness'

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

const ok = (data: unknown) => ({ data, isLoading: false, isError: false })
const SCOPE_ALL = () => makeStorage({ 'sidebar.scope': 'all' })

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

// --- rendered Reply in chat ---------------------------------------------------------------------

type Fn = (...a: unknown[]) => unknown
interface FakeOs { clipboard: string[]; openExternal(u: string): Promise<boolean>; writeClipboard(t: string): Promise<boolean> }
const okOs = (): FakeOs => {
  const os: FakeOs = { clipboard: [], openExternal: () => Promise.resolve(true), writeClipboard: t => { os.clipboard.push(t); return Promise.resolve(true) } }
  return os
}
const failOs = (): FakeOs => ({ clipboard: [], openExternal: () => Promise.resolve(true), writeClipboard: () => Promise.resolve(false) })

/** Wrap each composer method so every call lands in `log` (long text arguments read `TEXT`). */
function loggedComposer(composer: Record<string, Fn> | undefined, log: unknown[][]): Record<string, Fn> | undefined {
  if (composer === undefined) return undefined
  const shorten = (v: unknown) => (typeof v === 'string' && v.length > 40 ? 'TEXT' : v)
  return Object.fromEntries(Object.entries(composer).map(([k, fn]) => [k, (...a: unknown[]) => { log.push([k, ...a.map(shorten)]); return fn(...a) }]))
}

const replyButton = (tree: unknown, id: string): Hit =>
  must(find(get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`), byAttr('data-action', 'reply-in-chat')), 'Reply in chat')

/** Click Reply in chat on the triage `t_ask` card under a given composer and clipboard. */
async function replyWith(composer: Record<string, Fn> | undefined, os: FakeOs) {
  const log: unknown[][] = []
  const restore = patchHost({ composer: loggedComposer(composer, log) })
  try {
    env.queryData = { cards: ok({ cards: TRIAGE }) }
    env.notifications.length = 0
    const m = mountPane({ storage: SCOPE_ALL(), focused: 'sess_demo', ctx: { os } })
    const ev = fire(replyButton(revealCard(m, m.render(), 't_ask'), 't_ask'))
    const [result] = await Promise.all(ev.results)
    return { result, log, notes: [...env.notifications], clip: [...os.clipboard] }
  } finally { restore() }
}

const yes = () => Promise.resolve(true)
const no = () => Promise.resolve(false)
const noop = () => undefined
const submit = () => true
const CLIPBOARD_NOTE = { kind: 'info', message: 'No chat composer is open; copied the reply prompt. Paste it into the thread.' }

describe('Reply in chat', () => {
  test('prefills the composer block, focuses it and never submits', async () => {
    const insert = await replyWith({ insertText: yes, setDraft: yes, focus: noop, submit }, okOs())
    expect(insert.result).toBe('composer')
    expect(insert.log).toEqual([['insertText', null, 'TEXT', { mode: 'block' }], ['focus', null]])
    expect([insert.notes, insert.clip]).toEqual([[], []])
    const draft = await replyWith({ insertText: no, setDraft: yes, focus: noop, submit }, okOs())
    expect(draft.result).toBe('composer')
    expect(draft.log.map(l => l[0])).toEqual(['insertText', 'setDraft', 'focus'])
  })

  test('falls back to the clipboard with a clear notice when no composer can take the prompt', async () => {
    const boom = () => Promise.reject(new Error('boom'))
    const cases: Record<string, Record<string, Fn> | undefined> = {
      unmounted: { insertText: no, setDraft: no, focus: noop, submit },
      olderHost: { submit },
      noComposer: undefined,
      throws: { insertText: boom, submit },
    }
    for (const [name, composer] of Object.entries(cases)) {
      const r = await replyWith(composer, okOs())
      expect([name, r.result, r.clip.length, r.notes]).toEqual([name, 'clipboard', 1, [CLIPBOARD_NOTE]])
      expect(r.clip[0]?.startsWith('Re: Factonio build card t_ask')).toBe(true)
      expect(r.log.map(l => l[0])).not.toContain('submit')
    }
  })

  test('reports an error when the clipboard fallback fails too', async () => {
    const prev = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
    Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true, writable: true })
    try {
      const r = await replyWith(undefined, failOs())
      expect(r.result).toBe('failed')
      expect((r.notes[0] as { kind?: unknown } | undefined)?.kind).toBe('error')
    } finally {
      if (prev === undefined) Reflect.deleteProperty(globalThis, 'navigator')
      else Object.defineProperty(globalThis, 'navigator', prev)
    }
  })
})

// --- rendered All / Active behavior -------------------------------------------------------------

function tilesOf(tree: unknown) {
  return Object.fromEntries(findAll(tree, byCls('fc-sb-pill')).map(h => [String(h.node.props['data-value']), {
    n: normText(get(h.node, byCls('fc-sb-pill-n'))), pressed: h.node.props['aria-pressed'],
  }]))
}
const tile = (tree: unknown, v: string): Hit | null => find(tree, n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === v)
const sectionNode = (tree: unknown, workstream: string): HostNode | null => find(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream)?.node ?? null
function sectionState(tree: unknown, workstream: string) {
  const s = sectionNode(tree, workstream)
  if (s === null) return null
  return {
    state: s.props['data-state'],
    expanded: find(s, byAttr('data-action', 'toggle-ws'))?.node.props['aria-expanded'],
    cards: findAll(s, isCardNode).map(h => h.node.props['data-id']),
    units: findAll(s, byCls('fc-sb-unit')).map(u => {
      const git = find(get(u.node, byCls('fc-sb-unit-head')), byCls('fc-sb-git'))
      return [u.node.props['data-unit'], u.node.props['data-open'], git === null ? null : [git.node.props['data-git'], git.node.props['data-tone']]]
    }),
  }
}

describe('Active tile with single-card workstreams', () => {
  for (const [label, status] of [['scheduled', 'scheduled'], ['unknown', 'mystery-status']] as const) {
    test(`a ${label}-status-only workstream stays active and open under Active, showing that card`, () => {
      const workstream = `acme-web-${label}-only`
      const id = `t_${label}_only`
      env.queryData = { cards: ok({ cards: [{ id, workstream, phase: 'implement', status, title: `[implement] ${label} only`, created_at: 100 }] }) }
      const m = mountPane({ storage: SCOPE_ALL(), focused: 'sess_demo' })
      fire(tile(m.render(), 'open'))
      const tree = revealCard(m, m.render(), id)
      expect(tilesOf(tree)['open']).toEqual({ n: '1', pressed: 'true' })
      // A card counted by Active keeps its workstream active, and an Active workstream is open by default.
      expect(sectionState(tree, workstream)).toMatchObject({ state: 'active', expanded: 'true', cards: [id] })
      expect(text(get(tree, n => n.type === 'article' && n.props['data-id'] === id))).toContain(`${label} only`)
    })
  }
})

describe('completed workstreams under All and Active', () => {
  const LIVE = 'acme-web-live'
  const SHIPPED = 'acme-web-shipped'
  const CARDS = [
    { id: 't_live_run', workstream: LIVE, phase: 'implement', status: 'running', title: '[implement] live', created_at: 300 },
    { id: 't_live_def', workstream: LIVE, phase: 'define', status: 'done', title: '[define] live', created_at: 200 },
    { id: 't_ship_def', workstream: SHIPPED, phase: 'define', status: 'done', title: '[define] shipped', created_at: 100 },
    { id: 't_ship_imp', workstream: SHIPPED, phase: 'implement', status: 'done', title: '[implement] shipped', created_at: 110 },
    { id: 't_ship_vd', workstream: SHIPPED, phase: 'verify-diff', status: 'done', verdict: 'pass', parents: ['t_ship_imp'], title: '[verify] shipped', created_at: 120 },
  ]

  test('All keeps it collapsed until opened; Active hides it; All restores the opened one', () => {
    env.queryData = { cards: ok({ cards: CARDS }) }
    const m: Mounted = mountPane({ storage: SCOPE_ALL(), focused: 'sess_demo' })
    let tree = m.render()
    expect(sectionState(tree, SHIPPED)).toMatchObject({ state: 'completed', expanded: 'false' })
    fire(find(must(sectionNode(tree, SHIPPED)), byAttr('data-action', 'toggle-ws')))
    tree = m.render()
    // Opening it shows the folded done units (green branch icon), never a stray card.
    const opened = must(sectionState(tree, SHIPPED))
    expect(opened.expanded).toBe('true')
    // The verified unit stays folded green (a Build-only unit would be Queued and keep it active).
    expect(opened.units).toEqual([['card:t_ship_imp', 'false', ['branch', 'ok']]])
    fire(tile(tree, 'open'))
    tree = m.render()
    expect(tilesOf(tree)['open']?.pressed).toBe('true')
    expect(sectionState(tree, SHIPPED)).toBeNull()
    fire(tile(tree, 'all'))
    tree = m.render()
    expect(sectionState(tree, SHIPPED)?.expanded).toBe('true')
  })
})
