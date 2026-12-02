// A workstream whose cards are all `done` stays open and Active while a Delivery Unit is unfinished:
// pre-verify `Queued`, live `Verifying`, fail-fast `Blocked` or `Waiting on CI`. Renders the sidebar
// pane per Mechanical Verification state and checks the workstream section, the `All` / `Active` counts and the
// `Active` filter; a verified unit still completes. Also pins the blue `Verifying` badge tone.
import { describe, expect, test } from 'bun:test'
import { byAttr, byCls, env, find, findAll, fire, get, makeStorage, mountPane, normText } from './harness'
import { STYLES } from '../styles/styles'

type Rec = Record<string, unknown>
const T = 'acme-api-open-units'
const base = { provider: 'anthropic', model: 'm', parents: [], block_kind: null, block_reason: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = { repo: 'acme/api', number: 140, url: 'https://github.com/acme/api/pull/140' }
const c = (o: Rec): Rec => ({ ...base, tenant: T, status: 'done', pr, ...o })
const BUILD = [c({ id: 'd1', phase: 'define', pr: null, title: '[define] x', created_at: 1 }), c({ id: 'b1', phase: 'implement', title: '[implement] x', created_at: 2 })]
const VERIFIED = [...BUILD, c({ id: 'v1', phase: 'verify-diff', verdict: 'pass', parents: ['b1'], title: '[verify-diff] x', created_at: 3 }), c({ id: 'v2', phase: 'verify-blackbox', verdict: 'pass', parents: ['b1'], title: '[verify-blackbox] x', created_at: 4 })]

const gate = (o: Rec): Rec => ({
  decision_id: 'd_aaaaaaaaaaaa', live: false, ts: '2099-01-01T00:00:00Z', repo: 'acme/api', repo_slug: 'acme-api', target_mode: 'pr', pr_number: 140, branch: null,
  base_branch: 'main', head_sha: 'abcdef0123', status: 'pass', ok: true, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true, blackbox_mode: null,
  counts: { harness_passed: 3, harness_total: 3 }, ...o,
})
const GATES: Record<string, Rec | null> = {
  queued: null,
  verifying: gate({ decision_id: null, live: true, status: 'running', ok: false, mechanical_checks: 'running', formal_spec: 'queued', started_at: '2099-01-01T00:00:00Z' }),
  blocked: gate({ status: 'fail', ok: false, mechanical_checks: 'fail', counts: { harness_passed: 2, harness_total: 3 } }),
  waiting: gate({ status: 'pending', ok: false, ci_gate: { policy: 'require', required: true, status: 'pending' } }),
}

function render(cards: Rec[], g: Rec | null, filter = 'all') {
  env.queryData = {
    cards: { data: { cards, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: [], mechanical_verifications: g ? [g] : [] } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  let tree = m.render()
  const pills = () => findAll(tree, byCls('fc-sb-pill')).map(h => normText(h.node))
  const all = pills()
  if (filter !== 'all') {
    fire(find(tree, byAttr('data-value', filter)))
    tree = m.render()
  }
  const sec = find(tree, n => n.type === 'section' && n.props['data-tenant'] === T)?.node
  const badge = find(tree, byCls('fc-sb-badge'))
  return { pills: all, state: sec?.props['data-state'] ?? null, open: sec?.props['data-open'] ?? null, badge: badge ? normText(badge.node) : null }
}

describe('a workstream with an unfinished Delivery Unit', () => {
  const cases: [string, string, string][] = [['queued', 'active', 'Queued'], ['verifying', 'active', 'Verifying'], ['blocked', 'attention', 'Blocked'], ['waiting', 'active', 'Waiting on CI']]
  for (const [name, state, badge] of cases) {
    test(`${name}: stays ${state}, open and counted Active`, () => {
      const r = render(BUILD, GATES[name] ?? null)
      expect([r.state, r.open, r.badge]).toEqual([state, 'true', badge])
      expect(r.pills).toEqual(['All 1', 'Active 1'])
    })
    test(`${name}: the Active filter keeps it visible`, () => {
      const r = render(BUILD, GATES[name] ?? null, 'open')
      expect([r.state, r.open]).toEqual([state, 'true'])
    })
  }
  test('a merged unit with a stale live gate stays completed and out of the Active filter', () => {
    const merged = (filter = 'all') => {
      env.queryData = {
        cards: { data: { cards: BUILD, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: [140], mechanical_verifications: [GATES.verifying] } } }, isLoading: false, isError: false },
        trail: { data: { decisions: [] }, isLoading: false, isError: false },
      }
      const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
      let tree = m.render()
      const pills = findAll(tree, byCls('fc-sb-pill')).map(h => normText(h.node))
      if (filter !== 'all') {
        fire(find(tree, byAttr('data-value', filter)))
        tree = m.render()
      }
      const sec = find(tree, n => n.type === 'section' && n.props['data-tenant'] === T)?.node
      return { pills, state: sec?.props['data-state'] ?? null, open: sec?.props['data-open'] ?? null, units: findAll(tree, byCls('fc-sb-unit')).length }
    }
    expect(merged()).toEqual({ pills: ['All 1', 'Active 0'], state: 'completed', open: 'false', units: 0 })
    expect(merged('open')).toEqual({ pills: ['All 1', 'Active 0'], state: null, open: null, units: 0 })
  })
  test('a verified unit completes, collapses and leaves the Active filter', () => {
    const r = render(VERIFIED, gate({}))
    expect([r.state, r.open, r.pills]).toEqual(['completed', 'false', ['All 1', 'Active 0']])
    expect(render(VERIFIED, gate({}), 'open').state).toBeNull()
  })
})

// One PR per unit: `n` names PR #n in acme/api; `status` is its Build card's status.
const unitCards = (n: number, status = 'done', verified = false): Rec[] => {
  const p = { ...pr, number: n, url: `https://github.com/acme/api/pull/${n}` }
  const b = c({ id: `b${n}`, phase: 'implement', status, pr: p, title: `[implement] unit ${n}`, created_at: n })
  return verified ? [b, c({ id: `v${n}`, phase: 'verify-diff', verdict: 'pass', parents: [b.id], pr: p, title: `[verify-diff] unit ${n}`, created_at: n + 0.5 })] : [b]
}

function renderUnits(cards: Rec[], gates: Rec[], merged: number[], filter: string) {
  env.queryData = {
    cards: { data: { cards, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: merged, mechanical_verifications: gates } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  let tree = m.render()
  if (filter !== 'all') {
    fire(find(tree, byAttr('data-value', filter)))
    tree = m.render()
  }
  return findAll(tree, byCls('fc-sb-unit')).map(u => normText(get(u.node, byCls('fc-sb-badge'), 'unit badge'))).sort()
}

describe('the Active filter in a multi-unit workstream', () => {
  const ON = (n: number, k: string) => ({ ...GATES[k], pr_number: n })
  test('a running sibling keeps Verifying, Blocked and Queued units; Merged is hidden', () => {
    const cards = [...unitCards(141, 'running'), ...unitCards(142), ...unitCards(143), ...unitCards(144), ...unitCards(145, 'done', true)]
    const gates = [ON(142, 'verifying'), ON(143, 'blocked')]
    expect(renderUnits(cards, gates, [145], 'all')).toEqual(['Blocked', 'Building', 'Merged', 'Queued', 'Verifying'])
    expect(renderUnits(cards, gates, [145], 'open')).toEqual(['Blocked', 'Building', 'Queued', 'Verifying'])
  })
  test('all cards done: a Verifying unit holds the workstream open, the Merged sibling stays out of Active', () => {
    const cards = [...unitCards(141, 'done', true), ...unitCards(142)]
    const gates = [ON(142, 'verifying')]
    expect(renderUnits(cards, gates, [141], 'all')).toEqual(['Merged', 'Verifying'])
    expect(renderUnits(cards, gates, [141], 'open')).toEqual(['Verifying'])
  })
  test('a merged unit with a leftover blocked card stays out of Active beside a running sibling', () => {
    const p = { ...pr, number: 146, url: 'https://github.com/acme/api/pull/146' }
    const stale = c({ id: 'x146', phase: 'verify-diff', status: 'blocked', block_reason: 'flaky', parents: ['b146'], pr: p, title: '[verify-diff] unit 146', created_at: 146.5 })
    const cards = [...unitCards(141, 'running'), ...unitCards(146, 'done', true), stale]
    expect(renderUnits(cards, [], [146], 'all')).toEqual(['Building', 'Merged'])
    expect(renderUnits(cards, [], [146], 'open')).toEqual(['Building'])
  })
})

describe('Verifying badge tone', () => {
  test('the info badge uses the blue running token, never the green accent', () => {
    const decl = STYLES.match(/\.fc-sb-badge\[data-tone="info"\] \{([^}]*)\}/)?.[1] ?? ''
    expect(decl).toContain('var(--fc-sb-run)')
    expect(decl).not.toContain('--ui-accent')
    expect(STYLES).toContain('--fc-sb-run: var(--ui-info, var(--ui-accent));')
  })
})
