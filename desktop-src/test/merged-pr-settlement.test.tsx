// Rendered merged-PR settlement: a confirmed-merged PR unit (GET /cards `merged_prs` or an
// unsuperseded `land_change` /trail row) renders a green Merged header and merge icon, leaves the
// Workstream completed (no Active card, no hot dot, no `Needs reply` badge, no auto-opened stage
// popover) while every historical card stays inspectable; an unmerged single-card inconclusive
// verdict renders an amber Inconclusive badge, and a newer Retry settles an older hard block.
import { afterEach, describe, expect, test } from 'bun:test'
import { isUnitMerged } from '../pure/workstreams'
import type { TrailDecision } from '../types/domain'
import type { HostNode } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, isCardNode, makeStorage, mountPane, must, normText, selectStage, unitByKey } from './harness'

type Raw = Record<string, unknown>
const T1 = 'acme-api-pr152'
const T2 = 'acme-api-pr155'
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const at = (s: number) => 1_800_000_000 + s
const card = (workstream: string, id: string, phase: string, o: Raw = {}): Raw =>
  ({ id, workstream, phase, status: 'done', title: `[${phase}] ${id}`, created_at: at(Number(o['at'] ?? 0)), parents: [], verdict: null, ...o })

// Trigger 1: Retry 2 left a transient block, a triage card and an old question behind; Retry 3 passed and merged.
const TRIGGER1: Raw[] = [
  card(T1, 't_r2_i', 'build', { pr: pr(152), at: 0 }),
  card(T1, 't_r2_c', 'verify-code', { status: 'blocked', block_kind: 'transient', block_reason: 'API timeout', parents: ['t_r2_i'], at: 10 }),
  card(T1, 't_r2_b', 'verify-behavior', { status: 'triage', block_reason: 'Retried', parents: ['t_r2_i'], at: 11 }),
  card(T1, 't_r2_n', 'verify-code', { status: 'blocked', block_kind: 'needs_input', block_reason: 'Old question', parents: ['t_r2_i'], at: 12 }),
  card(T1, 't_r3_i', 'implement', { pr: pr(152), at: 20 }),
  card(T1, 't_r3_c', 'verify-diff', { verdict: 'pass', parents: ['t_r3_i'], at: 30 }),
  card(T1, 't_r3_b', 'verify-blackbox', { verdict: 'pass', parents: ['t_r3_i'], at: 31 }),
]
// Trigger 2: a single inconclusive Behavior Check on PR #155.
const trigger2 = (workstream: string, n: number): Raw[] => [
  card(workstream, `t_${n}_i`, 'build', { pr: pr(n), at: 0 }),
  card(workstream, `t_${n}_c`, 'verify-code', { verdict: 'pass', parents: [`t_${n}_i`], at: 10 }),
  card(workstream, `t_${n}_b`, 'verify-behavior', { verdict: 'inconclusive', summary: 'Flaky browser run', parents: [`t_${n}_i`], at: 11 }),
]
const MERGE_155 = { id: 'd_m155', workstream: T2, decision: 'land_change', phase: 'merge', result: 'merged', evidence: { repo: 'acme/api', change_id: 155 }, ts: at(50) }

interface Payload { cards: Raw[]; workstreams?: Raw; unresolved?: number; trail?: Raw[] }

function mount(p: Payload) {
  env.queryData = {
    cards: { data: { cards: p.cards, workstreams: p.workstreams ?? {}, counts: { unresolved_attention: p.unresolved ?? 0 } }, isLoading: false, isError: false },
    trail: { data: { decisions: p.trail ?? [] }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const section = (tree: unknown, workstream: string): HostNode => get(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream, `section ${workstream}`)
const pillOf = (tree: unknown, v: string): HostNode => get(tree, n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === v, `pill ${v}`)
function unitHead(tree: unknown, key: string) {
  const head = get(unitByKey(tree, key), byCls('fc-sb-unit-head'))
  const badge = get(head, byCls('fc-sb-badge'))
  const git = get(head, byCls('fc-sb-git'))
  return { badge: normText(badge), tone: badge.props['data-tone'], git: [git.props['data-git'], git.props['data-tone']] }
}
const detailOf = (tree: unknown, key: string): HostNode | null => find(unitByKey(tree, key), byCls('fc-sb-detail'))?.node ?? null
const openWs = (m: ReturnType<typeof mountPane>, workstream: string) => {
  fire(find(section(m.render(), workstream), byAttr('data-action', 'toggle-ws')))
  return m.render()
}
const openUnit = (m: ReturnType<typeof mountPane>, tree: unknown, key: string) => {
  fire(find(unitByKey(tree, key), byAttr('data-action', 'toggle-unit')))
  return m.render()
}

afterEach(() => {
  env.queryData = {}
  env.focused = null
})

describe('Trigger 1: a merged PR with stale Retry-2 blocks, triage and question', () => {
  const MERGED = { [T1]: { mode: 'feature', merged_prs: [{ repo: 'acme/api', number: 152 }] } }

  test('renders Merged with a green merge icon in a completed, badge-free Workstream with no hot dot', () => {
    const m = mount({ cards: TRIGGER1, workstreams: MERGED })
    let tree = m.render()
    const ws = section(tree, T1)
    expect([ws.props['data-state'], find(ws, byAttr('data-action', 'toggle-ws'))?.node.props['aria-expanded']]).toEqual(['completed', 'false'])
    // The collapsed status badge reads the settled green `Done`, never a stale `Needs reply` / `Needs you`.
    expect(findAll(ws, byCls('fc-sb-badge')).map(h => [normText(h.node), h.node.props['data-tone']])).toEqual([['Done', 'ok']])
    expect(find(ws, byCls('fc-sb-attn'))).toBeNull()
    expect([normText(get(pillOf(tree, 'open'), byCls('fc-sb-pill-n'))), pillOf(tree, 'open').props['data-hot']]).toEqual(['0', undefined])
    tree = openWs(m, T1)
    expect(unitHead(tree, 'pr:acme/api#152')).toEqual({ badge: 'Merged', tone: 'ok', git: ['merge', 'ok'] })
    expect(unitByKey(tree, 'pr:acme/api#152').props['data-open']).toBe('false')
  })

  test('the Active filter hides the merged Workstream entirely', () => {
    const m = mount({ cards: TRIGGER1, workstreams: MERGED })
    fire(find(m.render(), byAttr('data-value', 'open')))
    const tree = m.render()
    expect(find(tree, n => n.type === 'section' && n.props['data-workstream'] === T1)).toBeNull()
  })

  test('a manual expand opens no stale stage popover, yet every round stays inspectable', () => {
    const m = mount({ cards: TRIGGER1, workstreams: MERGED })
    let tree = openUnit(m, openWs(m, T1), 'pr:acme/api#152')
    expect(unitByKey(tree, 'pr:acme/api#152').props['data-open']).toBe('true')
    expect(detailOf(tree, 'pr:acme/api#152')).toBeNull()
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#152', 'code'))
    expect(detailOf(tree, 'pr:acme/api#152')?.props['data-stage']).toBe('code')
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#152', 'history'), { cards: true })
    const shown = findAll(unitByKey(tree, 'pr:acme/api#152'), isCardNode).map(h => h.node.props['data-id'])
    for (const id of ['t_r2_c', 't_r2_b', 't_r2_n']) expect(shown).toContain(id)
  })

  test('unmerged, the same cards still need action (only the question; the hard block and triage are superseded)', () => {
    const m = mount({ cards: TRIGGER1, workstreams: { [T1]: { mode: 'feature', merged_prs: [] } }, unresolved: 1 })
    const tree = expandDisclosures(m, m.render())
    expect(section(tree, T1).props['data-state']).toBe('attention')
    expect(unitHead(tree, 'pr:acme/api#152')).toEqual({ badge: 'Needs reply', tone: 'warn', git: ['pr', 'warn'] })
    expect(pillOf(tree, 'open').props['data-hot']).toBe('true')
  })
})

describe('Trigger 2: an inconclusive Behavior Check', () => {
  test('merged via an unsuperseded land_change trail row: Merged, completed, hidden under Active', () => {
    const m = mount({ cards: trigger2(T2, 155), trail: [MERGE_155] })
    let tree = m.render()
    expect(section(tree, T2).props['data-state']).toBe('completed')
    expect(pillOf(tree, 'open').props['data-hot']).toBeUndefined()
    tree = openWs(m, T2)
    expect(unitHead(tree, 'pr:acme/api#155')).toEqual({ badge: 'Merged', tone: 'ok', git: ['merge', 'ok'] })
    fire(find(tree, byAttr('data-value', 'open')))
    expect(find(m.render(), n => n.type === 'section' && n.props['data-workstream'] === T2)).toBeNull()
  })

  test('merged via GET /cards merged_prs from another workstream\'s merge', () => {
    const m = mount({ cards: trigger2(T2, 155), workstreams: { [T2]: { merged_prs: [{ repo: 'acme/api', number: 155 }] } } })
    const tree = openWs(m, T2)
    expect(unitHead(tree, 'pr:acme/api#155')).toEqual({ badge: 'Merged', tone: 'ok', git: ['merge', 'ok'] })
    // The current round still holds the inconclusive card: expanding the merged unit opens no popover.
    let open = openUnit(m, tree, 'pr:acme/api#155')
    expect(detailOf(open, 'pr:acme/api#155')).toBeNull()
    open = selectStage(m, open, 'pr:acme/api#155', 'behavior')
    expect(normText(must(detailOf(open, 'pr:acme/api#155')))).toContain('t_155_b')
  })

  test('unmerged: an amber Inconclusive badge and PR icon, never red Blocked', () => {
    const m = mount({ cards: trigger2(T2, 160), unresolved: 1 })
    const tree = expandDisclosures(m, m.render())
    expect(section(tree, T2).props['data-state']).toBe('attention')
    expect(unitHead(tree, 'pr:acme/api#160')).toEqual({ badge: 'Inconclusive', tone: 'warn', git: ['pr', 'warn'] })
    expect(normText(unitByKey(tree, 'pr:acme/api#160'))).not.toContain('Blocked')
  })

  test('a superseded Retry hard block renders Passed once the newer round passes', () => {
    const cards: Raw[] = [
      card(T2, 'i1', 'build', { pr: pr(170), at: 0 }),
      card(T2, 'c1', 'verify-code', { status: 'blocked', block_kind: 'transient', block_reason: 'API timeout', parents: ['i1'], at: 1 }),
      card(T2, 'i2', 'build', { pr: pr(170), at: 2 }),
      card(T2, 'c2', 'verify-code', { verdict: 'pass', parents: ['i2'], at: 3 }),
      card(T2, 'b2', 'verify-behavior', { verdict: 'pass', parents: ['i2'], at: 4 }),
    ]
    const m = mount({ cards })
    const tree = expandDisclosures(m, m.render())
    expect(section(tree, T2).props['data-state']).toBe('completed')
    expect(unitHead(tree, 'pr:acme/api#170')).toEqual({ badge: 'Passed', tone: 'ok', git: ['pr', 'ok'] })
    expect(must(pillOf(tree, 'open')).props['data-hot']).toBeUndefined()
  })
})

// Pure core: pre-rename trail rows are read-only history, never a branch or a non-positive-integer Change.
describe('historical merge_pr trail rows', () => {
  const unit = { number: 5, repo: 'Acme/API' }
  test('historical read-only merge_pr rows settle by positive integer change_id / pr_number only', () => {
    const legacy = (ev: Record<string, string | number | boolean | null>, o: Partial<TrailDecision> = {}) =>
      ({ id: 'd', decision: 'merge_pr', result: 'merged', evidence: ev, ...o }) as TrailDecision
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: 5, pr_number: 6 })])).toBe(true)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: null, pr_number: 5 })])).toBe(false)
    for (const bad of ['5', 0, -5, 5.5, true, 'feat/x']) expect(isUnitMerged(unit, {}, [legacy({ pr_number: bad })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ change_id: '5' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { is_superseded: true })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { result: 'refused' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/web' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5, repo: 'acme/api' })])).toBe(true)
    // canonical land_change never falls back to pr_number; other decisions never settle
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { decision: 'land_change' })])).toBe(false)
    expect(isUnitMerged(unit, {}, [legacy({ pr_number: 5 }, { decision: 'publish_pr' })])).toBe(false)
  })
})
