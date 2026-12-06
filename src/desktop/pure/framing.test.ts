import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import { arenaLedger, buildFramingView, splitSharedCards, workstreamFallbackTopic, workstreamRepoCandidates } from './framing'
import { wsName } from './formatters'
import { partitionWorkstreamUnits } from './workstreams'
import type { ArenaCandidate, Card, WorkstreamArena, WorkstreamMode, WorkstreamUnits } from '../types/domain'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 4242, numRuns: 100 } as const

const card = (o: Partial<Card> & { id: string }): Card => ({ status: 'done', created_at: 10, provider: 'anthropic', model: 'claude-sonnet-4-6', ...o })
const MODE: WorkstreamMode = { mode: 'feature', readOnly: false, reportName: null, reportExists: false }
const INV: WorkstreamMode = { mode: 'investigate', readOnly: true, reportName: 'investigation.md', reportExists: false }
const part = (shared: Card[], units = 0): WorkstreamUnits => ({
  sharedCards: shared, sharedVisible: shared, framing: { define: 'done', design: null }, units: Array.from({ length: units }, () => ({}) as never),
  prs: [], summary: [], summaryText: '', maxFixRounds: null,
})
const cand = (slot: string, vendor: string, taskId: string | null, status: string | null, ready: boolean | null): ArenaCandidate =>
  ({ slot, vendor, model: `${vendor}/m-${slot}`, task_id: taskId, status, artifact_ready: ready })
const arena = (o: Partial<WorkstreamArena> = {}): WorkstreamArena => ({
  arena_id: 'ar_7f4c9b', workstream: 'w', title: 'Sidebar framing inline ledger', target: 'design', status: 'candidates_in_progress', legacy: false, created_at: 1,
  candidates: [cand('c1', 'anthropic', 't_c1', 'running', false), cand('c2', 'openai', 't_c2', 'running', false)],
  judge: { task_id: 't_j', status: 'todo', vendor: 'google', model: 'google/gemini-2.5-pro', cross_vendor: true }, advisories: [], ...o,
})
const ARENA_CARDS = [
  card({ id: 't_c1', phase: 'design', status: 'running', active_duration_seconds: 33, elapsed_seconds: 43 }),
  card({ id: 't_c2', phase: 'design', status: 'running', active_duration_seconds: 33, elapsed_seconds: 43 }),
  card({ id: 't_j', phase: 'design', status: 'todo', elapsed_seconds: 43, provider: 'google', model: 'gemini-2.5-pro' }),
]
const brief = (rows: readonly { key: string; role: string; label: string; model: string | null; tone: string; note: string | null }[]) =>
  rows.map(r => [r.key, r.role, r.label, r.model, r.tone, r.note])

describe('buildFramingView: Non-Arena ledger rows', () => {
  test('one row per framing card in Define → Design order, with its short model, tone and tooltip', () => {
    const def = card({ id: 'd', phase: 'define', created_at: 5 })
    const des = card({ id: 'g', phase: 'design', status: 'running', created_at: 3, model: 'anthropic/claude-opus-4-6' })
    const v = buildFramingView(part([des, def]), MODE, null, [des, def], null)
    expect(brief(v.rows)).toEqual([['d', 'stage', 'Define', 'claude-sonnet-4-6', 'ok', null], ['g', 'stage', 'Design', 'claude-opus-4-6', 'run', null]])
    expect(v.rows.map(r => r.title)).toEqual(['Define · anthropic/claude-sonnet-4-6: done', 'Design · anthropic/claude-opus-4-6: running'])
    expect([v.arena, v.callouts, v.report, v.tone]).toEqual([null, [], null, null])
    expect(v.rows.every(r => r.card !== null && !r.sameVendor)).toBe(true)
  })

  test('stage rows list the newest card first, whatever the phase; non-framing shared cards are never ledger rows', () => {
    const a = card({ id: 'a', phase: 'define', created_at: 9 })
    const b = card({ id: 'b', phase: 'define', created_at: 2, model: null })
    const o = card({ id: 'o', phase: 'triage', status: 'blocked', block_kind: 'needs_input', block_reason: 'Which repo?', created_at: 1 })
    const v = buildFramingView(part([b, o, a]), MODE, null, [a, b, o], null)
    expect(v.rows.map(r => [r.key, r.label, r.model])).toEqual([['a', 'Define', 'claude-sonnet-4-6'], ['b', 'Define', null]])
    const des = card({ id: 'des', phase: 'design', created_at: 10 })
    expect(buildFramingView(part([b, a, des]), MODE, null, [a, b, des], null).rows.map(r => r.key)).toEqual(['des', 'a', 'b'])
    expect(must(v.rows[1]).title).toBe('Define: done')
    expect([v.callouts, v.tone]).toEqual([[], null])
  })

  test('splitSharedCards: Define/Design and the Arena\'s participants frame; loose triage and build cards stay plain rows', () => {
    const def = card({ id: 'd', phase: 'define' })
    const des = card({ id: 'g', phase: 'design' })
    const cand = card({ id: 't_c1', phase: 'other' })
    const judge = card({ id: 't_j', phase: 'build' })
    const loose = card({ id: 'l', phase: 'other' })
    const odd = card({ id: 'z', phase: null })
    const impl = card({ id: 'i', phase: 'implement' })
    const all = [def, cand, loose, des, judge, odd, impl]
    const ids = (r: { framing: Card[]; other: Card[] }) => [r.framing.map(c => c.id), r.other.map(c => c.id)]
    expect(ids(splitSharedCards(all, arena()))).toEqual([['d', 't_c1', 'g', 't_j'], ['l', 'z', 'i']])
    expect(ids(splitSharedCards(all, null))).toEqual([['d', 'g'], ['t_c1', 'l', 't_j', 'z', 'i']])
    expect(ids(splitSharedCards(all, arena({ judge: null })))).toEqual([['d', 't_c1', 'g'], ['l', 't_j', 'z', 'i']])
  })

  test('tones: needs_input and the awaiting Design are amber, an unresolved block is red, todo waits', () => {
    const ask = card({ id: 'ask', phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'Keep 7d or 30d?' })
    const bad = card({ id: 'bad', phase: 'define', status: 'blocked', block_kind: 'dependency', created_at: 11 })
    const des = card({ id: 'des', phase: 'design' })
    const todo = card({ id: 'todo', phase: 'design', status: 'todo', elapsed_seconds: 43, created_at: 12 })
    const all = [ask, bad, des, todo]
    const v = buildFramingView(part(all), MODE, null, all, des)
    expect(v.rows.map(r => [r.key, r.tone, r.note])).toEqual([['todo', 'wait', 'waiting'], ['bad', 'bad', null], ['des', 'warn', null], ['ask', 'warn', null]])
    expect(v.tone).toBe('bad')
    expect(buildFramingView(part([ask]), MODE, null, [ask], null).tone).toBe('warn')
    expect(buildFramingView(part([todo]), MODE, null, [todo], null).tone).toBeNull()
    const ok = card({ id: 'ok', phase: 'define', created_at: 1 })
    expect(buildFramingView(part([ok, ask]), MODE, null, [ok, ask], null).tone).toBe('warn')
  })

  test('a started todo card (active time) and a triage card keep their duration; null status reads queued', () => {
    const t = card({ id: 't', phase: 'define', status: 'todo', active_duration_seconds: 4 })
    const tri = card({ id: 'x', phase: 'define', status: 'triage', created_at: 11 })
    const q = card({ id: 'q', phase: 'define', status: null, created_at: 12, model: null })
    const v = buildFramingView(part([t, tri, q]), MODE, null, [t, tri, q], null)
    expect(v.rows.map(r => [r.key, r.note, r.title])).toEqual([['q', null, 'Define: queued'], ['x', null, 'Define · anthropic/claude-sonnet-4-6: triage'], ['t', null, 'Define · anthropic/claude-sonnet-4-6: todo']])
  })

  test('investigations label Define "Investigate" and expose report readiness', () => {
    const d = card({ id: 'i', phase: 'define', status: 'running' })
    const v = buildFramingView(part([d]), INV, null, [d], null)
    expect([must(v.rows[0]).label, v.report]).toEqual(['Investigate', { ready: false, tone: 'ok' }])
    expect(buildFramingView(part([d]), { ...INV, reportExists: true }, null, [d], null).report).toEqual({ ready: true, tone: 'ok' })
    expect(buildFramingView(part([]), INV, null, [], null).rows).toEqual([])
    const des = card({ id: 'g', phase: 'design' })
    const odd = card({ id: 'z', phase: null, created_at: 11 })
    expect(buildFramingView(part([des, odd]), INV, null, [des, odd], null).rows.map(r => r.label)).toEqual(['Design'])
  })

  test('stays flat with or without Delivery Units below: no fold state', () => {
    const d = card({ id: 'd', phase: 'define' })
    for (const mode of [MODE, INV]) {
      const flat = buildFramingView(part([d]), mode, null, [d], null)
      expect(buildFramingView(part([d], 1), mode, null, [d], null)).toEqual(flat)
      expect(Object.keys(flat).sort()).toEqual(['arena', 'callouts', 'report', 'rows', 'tone'])
    }
  })

  test('an awaiting Design tints the ledger amber; a pending report follows Define', () => {
    const p = { ...part([card({ id: 'g', phase: 'design' })]), framing: { define: 'done', design: 'awaiting' } }
    expect(buildFramingView(p, MODE, null, p.sharedCards, null).tone).toBe('warn')
    expect(buildFramingView({ ...p, framing: { define: 'done', design: 'done' } }, MODE, null, p.sharedCards, null).tone).toBeNull()
    const run = { ...p, framing: { define: 'running', design: null } }
    expect([buildFramingView(run, INV, null, [], null).report, buildFramingView(run, { ...INV, reportExists: true }, null, [], null).report]).toEqual([{ ready: false, tone: 'run' }, { ready: true, tone: 'ok' }])
  })
})

describe('buildFramingView: one Arena ledger, zero double representation', () => {
  test('arena participants leave the stage rows; a Define before the Design · Arena stays', () => {
    const def = card({ id: 'def', phase: 'define' })
    const cards = [def, ...ARENA_CARDS]
    const v = buildFramingView(part(cards), MODE, arena(), cards, null)
    expect(v.rows.map(r => r.key)).toEqual(['def'])
    const a = must(v.arena)
    expect([a.arenaId, a.title, a.topic]).toEqual(['ar_7f4c9b', 'Design · Arena', 'Sidebar framing inline ledger'])
    expect(brief(a.candidates)).toEqual([['t_c1', 'candidate', 'anthropic', 'm-c1', 'run', null], ['t_c2', 'candidate', 'openai', 'm-c2', 'run', null]])
    expect(brief([must(a.judge)])).toEqual([['t_j', 'judge', 'google', 'gemini-2.5-pro', 'wait', 'waiting']])
    expect(a.candidates.map(r => [r.card?.id, r.sameVendor])).toEqual([['t_c1', false], ['t_c2', false]])
    expect(must(a.judge).sameVendor).toBe(false)
    expect(must(a.judge).title).toBe('Judge · google/gemini-2.5-pro: todo, cross-vendor')
    expect(a.candidates[0]?.title).toBe('Candidate c1 · anthropic/m-c1: running')
    expect([a.pill, a.tone]).toEqual([{ text: '0/2 ready', tone: 'run', title: 'Status: candidates_in_progress · 0 of 2 candidate artifacts ready' }, null])
  })

  test('only the rendered arena\'s participants are deduplicated', () => {
    const other = card({ id: 't_x', phase: 'design', arena_id: 'ar_other', arena_role: 'candidate' })
    const cards = [...ARENA_CARDS, other]
    expect(buildFramingView(part(cards), MODE, arena(), cards, null).rows.map(r => r.key)).toEqual(['t_x'])
    expect(buildFramingView(part(cards), MODE, arena({ judge: null }), cards, null).rows.map(r => r.key)).toEqual(['t_x', 't_j'])
  })
})

describe('arenaLedger', () => {
  test('a failed candidate turns the pill red and holds the unstarted judge', () => {
    const a = arena({ status: 'needs_attention', candidates: [cand('c1', 'anthropic', 't_c1', 'done', true), cand('c2', 'openai', 't_c2', 'blocked', false)] })
    const v = arenaLedger(a, ARENA_CARDS)
    expect(v.pill).toEqual({ text: '1/2 · 1 failed', tone: 'bad', title: 'Status: needs_attention · 1 of 2 candidate artifacts ready' })
    expect([v.tone, v.candidates.map(r => [r.tone, r.note]), must(v.judge).note]).toEqual(['bad', [['ok', null], ['bad', 'failed']], 'held'])
    expect(v.candidates[0]?.title).toBe('Candidate c1 · anthropic/m-c1: done, artifact ready')
  })

  test('a blocked or attention arena holds its judge even without a failed candidate', () => {
    for (const status of ['blocked', 'needs_attention']) expect([status, must(arenaLedger(arena({ status }), ARENA_CARDS).judge).note]).toEqual([status, 'held'])
    const failedInProgress = arena({ candidates: [cand('c1', 'anthropic', 't_c1', 'failed', false), cand('c2', 'openai', 't_c2', 'running', false)] })
    expect(must(arenaLedger(failedInProgress, ARENA_CARDS).judge).note).toBe('held')
    expect(must(arenaLedger(arena({ judge: { task_id: 't_j', status: null, vendor: 'google', model: null, cross_vendor: null } }), ARENA_CARDS).judge).title).toBe('Judge · google/gemini-2.5-pro: queued')
    expect(must(arenaLedger(arena({ status: 'judging' }), ARENA_CARDS).judge).note).toBe('waiting')
  })

  test('status pills: progress, judging, synthesized, degraded and an unknown status', () => {
    const ready = [cand('c1', 'anthropic', 't_c1', 'done', true), cand('c2', 'openai', 't_c2', 'done', true)]
    const pill = (status: string) => { const p = arenaLedger(arena({ status, candidates: ready }), []).pill; return [p.text, p.tone] }
    expect(pill('judging')).toEqual(['judging · 2/2', 'run'])
    expect(pill('ready_for_synthesis')).toEqual(['ready · 2/2', 'run'])
    expect(pill('synthesized')).toEqual(['synthesized · 2/2', 'ok'])
    expect(pill('degraded')).toEqual(['degraded · 2/2', 'warn'])
    expect(pill('blocked')).toEqual(['blocked · 2/2', 'bad'])
    expect(pill('mystery')).toEqual(['mystery · 2/2', 'run'])
    expect(pill('candidates_in_progress')).toEqual(['2/2 ready', 'run'])
    expect(arenaLedger(arena({ status: 'degraded', candidates: ready }), []).tone).toBe('warn')
    expect(arenaLedger(arena({ status: 'synthesized', candidates: ready }), []).tone).toBeNull()
  })

  test('legacy arenas count done cards: k/n done', () => {
    const legacy = (statuses: string[]) => arenaLedger(arena({ legacy: true, status: null, candidates: statuses.map((s, i) => cand(`c${i}`, 'v', null, s, null)) }), []).pill
    expect([legacy(['done', 'running']).text, legacy(['done', 'running']).tone]).toEqual(['1/2 done', 'run'])
    expect([legacy(['done', 'done']).text, legacy(['done', 'done']).tone]).toEqual(['2/2 done', 'ok'])
    expect([arenaLedger(arena({ status: null }), []).pill.text, arenaLedger(arena({ status: null }), []).pill.title]).toEqual(['0/2 ready', 'Older backend: rebuilt from card tags; arena status and artifact readiness unknown · 0 of 2 candidate artifacts ready'])
  })

  test('a same-vendor judge carries a non-hue cue; an unspawned judge waits; no target reads "Arena"', () => {
    const same = arenaLedger(arena({ judge: { task_id: 't_j', status: 'running', vendor: 'openai', model: null, cross_vendor: false } }), [])
    expect([must(same.judge).sameVendor, must(same.judge).title, must(same.judge).note, must(same.judge).model]).toEqual([true, 'Judge · openai: running, same vendor as a candidate', null, null])
    const none = arenaLedger(arena({ target: null, title: null, judge: { task_id: null, status: null, vendor: null, model: null, cross_vendor: null } }), [])
    expect([none.title, none.topic, must(none.judge).key, must(none.judge).label, must(none.judge).note, must(none.judge).title]).toEqual(['Arena', null, 'judge:ar_7f4c9b', 'unknown', 'waiting', 'Judge · unknown: not spawned yet'])
    expect(arenaLedger(arena({ judge: null }), []).judge).toBeNull()
  })

  test('candidates: an unspawned slot waits; missing artifacts and done cards; the card model fills a missing arena model', () => {
    const rows = arenaLedger(arena({ candidates: [cand('c1', '', null, null, null), cand('c2', 'openai', 't_c2', 'done', false), { ...cand('c3', 'x', 't_j', 'done', null), model: null }] }), ARENA_CARDS).candidates
    expect(rows.map(r => [r.key, r.label, r.tone, r.note, r.model])).toEqual([['slot:c1', 'unknown', 'wait', 'waiting', 'm-c1'], ['t_c2', 'openai', 'warn', 'no artifact', 'm-c2'], ['t_j', 'x', 'ok', null, 'gemini-2.5-pro']])
    expect(rows[0]?.title).toBe('Candidate c1 · unknown/m-c1: queued')
    expect(arenaLedger(arena({ candidates: [{ ...cand('', 'v', null, null, null), slot: null, model: null }] }), []).candidates[0]?.title).toBe('Candidate · v: queued')
  })
})

describe('framing callouts', () => {
  test('card and arena callouts render once per kind and text; needs_input carries its card', () => {
    const ask = card({ id: 'ask', phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'Keep 7d or 30d?' })
    const twin = card({ id: 'twin', phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'Keep 7d or 30d?', created_at: 11 })
    const v = buildFramingView(part([ask, twin]), MODE, arena({ status: 'degraded' }), [ask, twin], null)
    expect(v.callouts.map(c => [c.kind, c.tone, c.text, c.title, c.ask?.id ?? null])).toEqual([
      ['needs input', 'warn', 'Keep 7d or 30d?', null, 'twin'],
      ['degraded', 'warn', 'No cross-vendor judge was available; the judge shares a vendor with a candidate.', 'No cross-vendor judge was available; the judge shares a vendor with a candidate.', null],
    ])
    expect(v.callouts.map(c => c.key)).toEqual(['twin:needs input', 'arena:degraded'])
    const other = card({ id: 'o', phase: 'design', status: 'blocked', block_kind: 'needs_input', block_reason: 'Dark or light?' })
    const tri = card({ id: 'tr', phase: 'design', status: 'triage', block_reason: 'Waiting on a human' })
    expect(buildFramingView(part([ask, other, tri]), MODE, null, [ask, other, tri], null).callouts.map(c => [c.kind, c.text])).toEqual([['needs input', 'Keep 7d or 30d?'], ['needs input', 'Dark or light?'], ['triage', 'Waiting on a human']])
    const failed = card({ id: 'f', phase: 'design', status: 'blocked', block_kind: 'blocked', block_reason: '429 rate-limit' })
    expect(buildFramingView(part([failed]), MODE, null, [failed], null).callouts.map(c => [c.kind, c.tone, c.ask])).toEqual([['blocked', 'danger', null]])
  })

  test('a served attention summary replaces the raw callout text', () => {
    const c = card({ id: 's', phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'raw', attention_summary: { kind: 'card_attention', headline: 'Pick a retention', detail: 'Choose 7d or 30d.' } })
    const [co] = buildFramingView(part([c]), MODE, null, [c], null).callouts
    expect([co?.headline, co?.detail, co?.text]).toEqual(['Pick a retention', 'Choose 7d or 30d.', 'raw'])
    const sum = (id: string, detail: string) => card({ id, phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'raw', attention_summary: { kind: 'card_attention', headline: 'Pick a retention', detail } })
    const [a, b, dup] = [sum('a', 'Choose 7d or 30d.'), sum('b', 'Keep audit rows?'), sum('d', 'Keep audit rows?')]
    expect(buildFramingView(part([a, b, dup]), MODE, null, [a, b, dup], null).callouts.map(x => [x.detail, x.ask?.id])).toEqual([['Choose 7d or 30d.', 'a'], ['Keep audit rows?', 'd']])
  })
})

describe('workstreamRepoCandidates', () => {
  test('known repos, this workstream\'s arenas, PR and local_target repos; barrier-tainted and junk dropped', () => {
    const cards = [card({ id: 'a', pr: { repo: 'o/pr', number: 1, url: null } }), card({ id: 'b', local_target: { repo: 'o/local' } }), card({ id: 'c', local_target: { repo: 'see holdout/x' } })]
    const arenas = [{ workstream: 'w', repo: 'o/arena' }, { workstream: 'other', repo: 'o/other' }, null, 'junk', { workstream: 'w', repo: 7 }]
    expect(workstreamRepoCandidates('w', ['o/meta', null, 'o/meta'], arenas, cards)).toEqual(['o/meta', 'o/arena', 'o/pr', 'o/local'])
    expect(workstreamRepoCandidates('w', [], undefined, [])).toEqual([])
  })
})

describe('workstreamFallbackTopic', () => {
  const WS = 'omnim-ai-factonio-sidebar-framing-inline-l'
  const ar = (title: string | null) => [arena({ title })]
  const topic = (ws: string, repos: string[], cards: Card[], arenas: WorkstreamArena[]) => workstreamFallbackTopic(ws, wsName(ws, repos), cards, arenas)

  test('pre-PR with no known repo: the arena title replaces the raw truncated slug', () => {
    expect(topic(WS, [], [], ar('Sidebar framing inline ledger'))).toBe('Sidebar framing inline ledger')
  })

  test('a known repo whose 24-char tail is a hard-truncated prefix of the topic', () => {
    expect(topic(WS, ['omnim-ai/factonio'], [], ar('Sidebar framing inline ledger'))).toBe('Sidebar framing inline ledger')
    expect(topic(WS, ['Omnim-AI/Factonio'], [], ar('Sidebar framing inline ledger'))).toBe('Sidebar framing inline ledger')
  })

  test('framing card titles (tags stripped) are the fallback when no arena has a title', () => {
    const cards = [card({ id: 'b', phase: 'build', title: 'Sidebar framing inline ledger build', created_at: 1 }), card({ id: 'd', phase: 'define', title: '[define] [arena:x] Sidebar framing inline ledger', created_at: 5 }), card({ id: 'e', phase: 'design', title: '[design]', created_at: 2 })]
    expect(topic(WS, [], cards, ar(null))).toBe('Sidebar framing inline ledger')
    expect(topic(WS, [], [card({ id: 'h', phase: 'define', title: 'Sidebar framing holdout/x' })], [])).toBeNull()
    const newer = card({ id: 'n', phase: 'design', title: 'Sidebar framing inline ledger v2 redo', created_at: 9 })
    const older = card({ id: 'o', phase: 'define', title: 'Sidebar framing inline ledger', created_at: 3 })
    expect(topic(WS, [], [newer, older], [])).toBe('Sidebar framing inline ledger')
    expect(topic(WS, [], [card({ id: 'u', phase: 'define', title: 'Sidebar framing inline ledger', created_at: null }), newer], [])).toBe('Sidebar framing inline ledger')
  })

  test('equal created_at framing cards tie-break by id ascending (code-unit order), whatever the served order', () => {
    const t = (id: string, title: string, created_at: number | null = 4) => card({ id, phase: 'define', title, created_at })
    const b = t('t_b', 'Sidebar framing inline ledger b'), a = t('t_a', 'Sidebar framing inline ledger a'), upper = t('T_z', 'Sidebar framing inline ledger upper')
    expect(topic(WS, [], [b, a], [])).toBe('Sidebar framing inline ledger a')
    expect(topic(WS, [], [a, b], [])).toBe('Sidebar framing inline ledger a')
    expect(topic(WS, [], [b, a, upper], [])).toBe('Sidebar framing inline ledger upper')
    expect(topic(WS, [], [t('t_b', 'Sidebar framing inline ledger b', null), t('t_a', 'Sidebar framing inline ledger a', 0)], [])).toBe('Sidebar framing inline ledger a')
    // Unique ids: any served order yields the smallest id; a duplicate (created_at, id) keeps served order.
    const ids = ['t_d', 't_c', 't_b', 't_a']
    fc.assert(fc.property(fc.shuffledSubarray(ids, { minLength: 4, maxLength: 4 }), order => topic(WS, [], order.map(id => t(id, `Sidebar framing inline ledger ${id}`)), []) === 'Sidebar framing inline ledger t_a'), FC)
    const dupX = t('t_a', 'Sidebar framing inline ledger x'), dupY = t('t_a', 'Sidebar framing inline ledger y')
    expect([topic(WS, [], [dupX, dupY], []), topic(WS, [], [dupY, dupX], [])]).toEqual(['Sidebar framing inline ledger x', 'Sidebar framing inline ledger y'])
  })

  test('non-truncated slugs stay: wave-5-desktop-ui, cache-miss-spike, improve-factonio-sidebar', () => {
    expect(topic('omnim-ai-factonio-wave-5-desktop-ui', ['omnim-ai/factonio'], [], ar('wave 5 desktop UI parity'))).toBeNull()
    expect(topic('cache-miss-spike', [], [], ar('Cache miss spike'))).toBeNull()
    expect(topic('wave-5-desktop-ui', [], [], ar('UI polish'))).toBeNull()
    expect(topic('improve-factonio-sidebar', [], [], ar('Improve factonio sidebar'))).toBeNull()
    // An unknown repository needs both <owner> and <repo> segments before the topic.
    expect(topic('acme-cache-miss-spike', [], [], ar('Cache miss spike'))).toBeNull()
    expect(topic('omnim-ai-factonio-improve-factonio-sidebar', ['omnim-ai/factonio'], [], ar('Improve factonio sidebar'))).toBeNull()
  })

  test('an unstripped full slug (repo unknown) shows its topic; a 64-char slug counts as truncated', () => {
    expect(topic('omnim-ai-factonio-cache-miss-spike', [], [], ar('Cache miss spike'))).toBe('Cache miss spike')
    const long = `${'a'.repeat(20)}-${'b'.repeat(20)}-short`.padEnd(64, 'x')
    expect(long.length).toBe(64)
    expect(topic(long, [`${'a'.repeat(20)}/${'b'.repeat(20)}`], [], ar(`${long.slice(42)} and more`))).toBe(`${long.slice(42)} and more`)
    expect(topic(long.slice(0, 63), [`${'a'.repeat(20)}/${'b'.repeat(20)}`], [], ar(`${long.slice(42, 63)} and more`))).toBeNull()
  })

  test('no workstream or no topic: null', () => {
    expect(topic('', [], [], ar('X'))).toBeNull()
    expect(topic(WS, [], [], [])).toBeNull()
    expect(topic(WS, [], [], ar('!!!'))).toBeNull()
    expect(topic('acme-api-', [], [], ar('!!!'))).toBeNull()
  })

  test('property: a slug whose tail equals the kebabized topic never falls back once the repo is known', () => {
    const word = fc.stringMatching(/^[a-z][a-z0-9]{0,6}$/)
    fc.assert(fc.property(fc.array(word, { minLength: 1, maxLength: 3 }), words => {
      const t = words.join(' ')
      return topic(`acme-api-${words.join('-')}`, ['acme/api'], [], ar(t)) === null
    }), FC)
  })
})

function must<T>(v: T | null | undefined): T {
  if (v === null || v === undefined) throw new Error('value missing')
  return v
}

// partitionWorkstreamUnits is the real producer of `part` in the shell.
test('buildFramingView reads a real partition', () => {
  const d = card({ id: 'd', phase: 'define', workstream: 'w' })
  const p = partitionWorkstreamUnits([d], null, {}, [], null)
  expect(buildFramingView(p, MODE, null, [d], null).rows.map(r => r.key)).toEqual(['d'])
})
