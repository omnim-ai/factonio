// A workstream whose cards are all `done` stays open and Active while a Delivery Unit is unfinished:
// pre-verify `Queued`, live `Verifying`, fail-fast `Blocked` or `Waiting on CI`. Renders the sidebar
// pane per Mechanical Verification state and checks the workstream section, the `All` / `Active` counts and the
// `Active` filter; a verified unit still completes. Also pins the blue `Verifying` badge tone.
import { describe, expect, test } from 'bun:test'
import type { UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryResult } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, makeStorage, mountPane, normText, openDrawer, revealCard, tick, unitByKey } from './harness'
import { STYLES } from '../styles/styles'

type Rec = Record<string, unknown>
const T = 'acme-api-open-units'
const base = { provider: 'anthropic', model: 'm', parents: [], block_kind: null, block_reason: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = { repo: 'acme/api', number: 140, url: 'https://github.com/acme/api/pull/140' }
const c = (o: Rec): Rec => ({ ...base, workstream: T, status: 'done', pr, ...o })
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
    cards: { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: g ? [g] : [] } } }, isLoading: false, isError: false },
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
  const sec = find(tree, n => n.type === 'section' && n.props['data-workstream'] === T)?.node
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
        cards: { data: { cards: BUILD, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [140], mechanical_verifications: [GATES.verifying] } } }, isLoading: false, isError: false },
        trail: { data: { decisions: [] }, isLoading: false, isError: false },
      }
      const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
      let tree = m.render()
      const pills = findAll(tree, byCls('fc-sb-pill')).map(h => normText(h.node))
      if (filter !== 'all') {
        fire(find(tree, byAttr('data-value', filter)))
        tree = m.render()
      }
      const sec = find(tree, n => n.type === 'section' && n.props['data-workstream'] === T)?.node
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
    cards: { data: { cards, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: merged, mechanical_verifications: gates } } }, isLoading: false, isError: false },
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

// --- two-tier sidebar: `GET /workstreams` summaries, cards lazy-loaded per expanded workstream ---

const DONE_T = 'acme-api-done-two-units'
const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false, dataUpdatedAt: Date.now() })
const SU = (n: number, merged: boolean) => ({ key: `pr:acme/api#${n}`, kind: 'pr', title: `unit ${n}`, state: merged ? 'merged' : 'running', badge: merged ? 'Merged' : 'Building', tone: merged ? 'ok' : 'info', merged, is_complete: merged })
const SUMMARIES = [
  { workstream: T, repo: 'acme/api', mode: 'feature', state: 'active', planned_units: 1, card_count: 1, running_count: 1, framing: { define: 'done', design: null }, units: [SU(141, false)] },
  { workstream: DONE_T, repo: 'acme/api', mode: 'feature', state: 'completed', planned_units: 2, closed: true, card_count: 140, running_count: 0, can_archive: true, latest_activity_at: 5, framing: { define: 'done', design: null }, units: [SU(1, true), SU(2, true)] },
]
const DETAIL = { cards: unitCards(141, 'running'), workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [] } } }

function mountSummary(detail: (o: UseQueryOptions<unknown>) => QueryResult, summary: Record<string, unknown> = {}, rest?: (p: string) => unknown): Mounted {
  env.queryData = {
    workstreams: ok({ workstreams: SUMMARIES, counts: { unresolved_attention: 0, total_cards: 141 }, ...summary }),
    'workstream-cards': detail,
    trail: ok({ decisions: [] }),
  }
  return mountPane({ storage: makeStorage({}), focused: 'sess_demo', ...(rest ? { rest } : {}) })
}
const sec = (tree: unknown, t: string): HostNode => get(tree, n => n.type === 'section' && n.props['data-workstream'] === t, `section ${t}`)
const detailQueries = (t: string) => env.queries.filter(q => q.key[1] === 'workstream-cards' && q.key[3] === t).map(q => [q.key.join('/'), q.enabled, q.interval])
const LOADING_DETAIL = (): QueryResult => ({ data: undefined, isLoading: true, isError: false })

describe('two-tier summary polling', () => {
  test('collapsed workstreams render from the summary alone: Done 2/2, pills, and no workstream card request', () => {
    const tree = mountSummary(LOADING_DETAIL).render()
    const done = sec(tree, DONE_T)
    expect([done.props['data-open'], done.props['data-state'], normText(get(done, byCls('fc-sb-badge'))), normText(get(done, byCls('fc-sb-ws-frac')))]).toEqual(['false', 'completed', 'Done', '2 /2 units'])
    expect(find(done, byCls('fc-sb-ws-breakdown'))).toBeNull()
    expect(findAll(tree, byCls('fc-sb-pill')).map(h => normText(h.node))).toEqual(['All 2', 'Active 1'])
    expect(detailQueries(DONE_T)).toEqual([[`factonio/workstream-cards/sess_demo/${DONE_T}`, false, false]])
    expect(env.queries.filter(q => q.key[1] === 'workstreams').map(q => [q.key.join('/'), q.interval])).toEqual([['factonio/workstreams/sess_demo', 15000]])
  })
  test('a default-open workstream lazy-loads its cards with a calm loading state, then renders its units', async () => {
    let m = mountSummary(LOADING_DETAIL)
    let tree = m.render()
    const open = sec(tree, T)
    expect([open.props['data-open'], find(open, byAttr('role', 'progressbar')) !== null, findAll(open, byCls('fc-sb-unit')).length]).toEqual(['true', true, 0])
    expect(detailQueries(T)).toEqual([[`factonio/workstream-cards/sess_demo/${T}`, true, 15000]])
    m.rests.length = 0
    for (const q of env.queries.filter(x => x.key[1] === 'workstream-cards' && x.enabled)) await q.fn({ queryKey: q.key, signal: new AbortController().signal })
    expect(m.rests.map(r => r.path)).toEqual([`/cards?workstream=${T}&session_id=sess_demo`])
    m = mountSummary(o => (o.queryKey[3] === T ? ok(DETAIL) : LOADING_DETAIL()))
    tree = m.render()
    expect(findAll(sec(tree, T), byCls('fc-sb-unit')).map(u => normText(get(u.node, byCls('fc-sb-badge'))))).toEqual(['Building'])
    fire(find(sec(tree, T), byAttr('data-action', 'toggle-ws')))
    tree = m.render()
    expect([sec(tree, T).props['data-open'], detailQueries(T)]).toEqual(['false', [[`factonio/workstream-cards/sess_demo/${T}`, false, false]]])
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'toggle-ws')))
    m.render()
    expect(detailQueries(DONE_T)).toEqual([[`factonio/workstream-cards/sess_demo/${DONE_T}`, true, 15000]])
  })
  test('a failed detail fetch shows a retryable error inside the expanded workstream', () => {
    const m = mountSummary(() => ({ data: undefined, isLoading: false, isError: true }))
    const tree = m.render()
    const err = get(sec(tree, T), byAttr('data-role', 'ws-detail-error'))
    expect(normText(err)).toBe('Couldn’t load this workstream’s cards. Retry')
    fire(find(err, byAttr('data-action', 'retry-ws')))
    expect(m.client.invalidated).toEqual([`factonio/workstream-cards/sess_demo/${T}`])
  })
  test('a failed background refresh keeps the cached cards beneath a retryable stale banner', () => {
    const mount = (isError: boolean) => mountSummary(o => (o.queryKey[3] === T ? { ...ok(DETAIL), isError, dataUpdatedAt: Date.now() - 3 * 60000 } : LOADING_DETAIL()))
    const m = mount(true)
    const s = sec(m.render(), T)
    const banner = get(s, byAttr('data-role', 'ws-detail-stale'))
    expect([banner.props['role'], banner.props['className'], normText(banner)]).toEqual(['status', 'fc-sb-banner', 'Couldn’t refresh this workstream’s cards. Showing results from 3 min ago. Retry'])
    expect([s.props['data-open'], find(s, byAttr('data-role', 'ws-detail-error')), findAll(s, byCls('fc-sb-unit')).length]).toEqual(['true', null, 1])
    fire(find(banner, byAttr('data-action', 'retry-ws')))
    expect(m.client.invalidated).toEqual([`factonio/workstream-cards/sess_demo/${T}`])
    expect(find(sec(mount(false).render(), T), byAttr('data-role', 'ws-detail-stale'))).toBeNull()
  })
  test('expanded running cards tick from the detail snapshot and freeze while it fails to refresh', () => {
    const running = { ...DETAIL, cards: [c({ ...unitCards(141, 'running')[0], active_duration_seconds: 30, elapsed_seconds: 30 })] }
    const dur = (isError: boolean) => {
      const m = mountSummary(o => (o.queryKey[3] === T ? { ...ok(running), isError, dataUpdatedAt: Date.now() - 60_500 } : LOADING_DETAIL()))
      const tree = expandDisclosures(m, m.render(), { cards: true })
      return normText(find(get(unitByKey(tree, 'pr:acme/api#141'), byAttr('data-node', 'build')), byCls('fc-vf-meta'))?.node)
    }
    expect([dur(false), dur(true)]).toEqual(['1m 30s', '30s'])
  })
  test('a live check on any summary switches the summary poll to 3s', () => {
    const m = mountSummary(LOADING_DETAIL, { workstreams: [{ ...SUMMARIES[1], has_live_checks: true }] })
    m.render()
    m.render()
    expect(env.queries.filter(q => q.key[1] === 'workstreams').map(q => q.interval)).toEqual([3000])
  })
  test('an expanded live detail polls every 3s while the summary is older, until collapsed, settled or switched away', () => {
    let gates: Rec[] = [GATES['verifying']!]
    const detail = (o: UseQueryOptions<unknown>) => (o.queryKey[2] === 'sess_demo' && o.queryKey[3] === T ? ok({ ...DETAIL, workstreams: { [T]: { mode: 'feature', merged_prs: [], mechanical_verifications: gates } } }) : LOADING_DETAIL())
    const intervals = () => env.queries.filter(q => q.enabled && ['workstreams', 'trail', 'workstream-cards'].includes(String(q.key[1]))).map(q => [q.key[1], q.interval])
    const FAST = [['workstreams', 3000], ['workstream-cards', 3000]]
    const m = mountSummary(detail)
    m.render()
    let tree = m.render()
    expect(intervals()).toEqual(FAST)
    fire(find(sec(tree, T), byAttr('data-action', 'toggle-ws')))
    m.render()
    tree = m.render()
    expect(intervals()).toEqual([['workstreams', 15000]])
    fire(find(sec(tree, T), byAttr('data-action', 'toggle-ws')))
    m.render()
    m.render()
    expect(intervals()).toEqual(FAST)
    gates = []
    m.render()
    m.render()
    expect(intervals()).toEqual([['workstreams', 15000], ['workstream-cards', 15000]])
    gates = [GATES['verifying']!]
    m.render()
    m.render()
    expect(intervals()).toEqual(FAST)
    env.focused = 'sess_other'
    m.render()
    expect(intervals()).toEqual([['workstreams', 15000], ['workstream-cards', 15000]])
  })
  test('archive stays single-flight with its confirmation when the expanded detail arrives mid-POST', async () => {
    let loaded = false
    const done = { cards: unitCards(1, 'done').map(x => ({ ...x, workstream: DONE_T })), workstreams: { [DONE_T]: { mode: 'feature', merged_prs: [], mechanical_verifications: [] } } }
    const post = Promise.withResolvers<unknown>()
    const m = mountSummary(o => (o.queryKey[3] === DONE_T && loaded ? ok(done) : LOADING_DETAIL()), {}, p => (p.endsWith('/archive') ? post.promise : {}))
    let tree = m.render()
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'toggle-ws')))
    tree = m.render()
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'archive-ws')))
    tree = m.render()
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'archive-ws-confirm')))
    await tick()
    loaded = true
    tree = m.render()
    const ws = sec(tree, DONE_T)
    expect([findAll(ws, byCls('fc-sb-unit')).length > 0, find(ws, byAttr('data-role', 'archive-ws-confirm')) !== null]).toEqual([true, true])
    fire(find(ws, byAttr('data-action', 'archive-ws')))
    fire(find(ws, byAttr('data-action', 'archive-ws-confirm')))
    tree = m.render()
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'archive-ws-confirm')))
    await tick()
    expect(m.posts().map(r => r.path)).toEqual([`/workstreams/${DONE_T}/archive`])
    post.resolve({ ok: true })
    await tick()
    tree = m.render()
    expect([m.posts().length, find(tree, n => n.type === 'section' && n.props['data-workstream'] === DONE_T)]).toEqual([1, null])
  })
  test('archiving a collapsed summary posts once, hides it and invalidates the summaries', async () => {
    const m = mountSummary(LOADING_DETAIL)
    let tree = m.render()
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'archive-ws')))
    tree = m.render()
    expect(normText(get(sec(tree, DONE_T), byAttr('data-role', 'archive-ws-confirm')))).toContain('Archives 140 cards')
    fire(find(sec(tree, DONE_T), byAttr('data-action', 'archive-ws-confirm')))
    await tick()
    tree = m.render()
    expect(m.posts().map(r => r.path)).toEqual([`/workstreams/${DONE_T}/archive`])
    expect(find(tree, n => n.type === 'section' && n.props['data-workstream'] === DONE_T)).toBeNull()
    expect(m.client.invalidated).toEqual(['factonio/workstreams', 'factonio/cards', 'factonio/trail', 'factonio/status'])
  })
})

// --- summary-mode Decision Trail: governing_trail drives the expanded workstream, the rest loads lazily ---

describe('summary-mode governing trail and lazy workstream trail', () => {
  const MERGE_150 = { id: 'd_m150', ts: '2099-01-01T00:00:00Z', workstream: T, decision: 'land_change', phase: 'merge', result: 'merged', evidence: { repo: 'acme/api', change_id: 150 }, is_superseded: false }
  const ROW = { id: 'd_note', ts: '2099-01-02T00:00:00Z', tenant: T, decision: 'note', phase: 'build', result: 'ok' }
  const meta = (extra: Rec) => ({ [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [], ...extra } })
  const detailWith = (extra: Rec) => ({ cards: unitCards(150, 'done', true), workstreams: meta(extra) })
  // `wsTrail` answers the lazy workstream-scoped /trail query (undefined: still loading).
  const mountTrails = (extra: Rec, wsTrail: () => QueryResult | undefined = () => undefined, globalTrail: Rec[] = []) => {
    const m = mountSummary(o => (o.queryKey[3] === T ? ok(detailWith(extra)) : LOADING_DETAIL()))
    env.queryData['trail'] = ok({ decisions: globalTrail })
    env.queryData['workstream-trail'] = () => wsTrail() ?? LOADING_DETAIL()
    return m
  }
  const unitBadge = (tree: unknown) => normText(get(unitByKey(tree, 'pr:acme/api#150'), byCls('fc-sb-badge')))
  const wsTrailQueries = () => env.queries.filter(q => q.key[1] === 'workstream-trail' && q.key[2] === T).map(q => [q.key.join('/'), q.enabled, q.interval])
  const trailStrip = (tree: unknown) => get(sec(tree, T), byCls('fc-sb-trail'), 'trail strip')
  const toggleTrail = (m: Mounted, tree: unknown) => { fire(find(trailStrip(tree), byAttr('data-action', 'toggle-trail'))); return m.render() }

  test('summary mode never polls the global /trail; settlement reads governing_trail, not the global trail', () => {
    const m = mountTrails({ governing_trail: [MERGE_150] })
    const tree = m.render()
    expect(env.queries.filter(q => q.key[1] === 'trail').map(q => [q.enabled, q.interval])).toEqual([[false, false]])
    expect([unitBadge(tree), wsTrailQueries()]).toEqual(['Merged', [[`factonio/workstream-trail/${T}/200`, false, false]]])
    // A merge row only on the (unpolled) global trail settles nothing once governing_trail is present.
    expect(unitBadge(mountTrails({ governing_trail: [] }, undefined, [{ ...MERGE_150, tenant: T }]).render())).not.toBe('Merged')
  })
  test('explicit null governing_trail fails closed without fetching the workstream trail', () => {
    const tree = mountTrails({ governing_trail: null }, () => ok({ decisions: [MERGE_150] })).render()
    expect([unitBadge(tree) === 'Merged', wsTrailQueries()]).toEqual([false, [[`factonio/workstream-trail/${T}/200`, false, false]]])
  })
  test('an older backend without governing_trail falls back to the workstream-scoped trail (legacy tenant rows too)', async () => {
    const legacyRow = { ...MERGE_150, workstream: undefined, tenant: T }
    const m = mountTrails({}, () => ok({ decisions: [legacyRow] }))
    const tree = m.render()
    expect([unitBadge(tree), wsTrailQueries()]).toEqual(['Merged', [[`factonio/workstream-trail/${T}/200`, true, 15000]]])
    m.rests.length = 0
    const q = env.queries.find(x => x.key[1] === 'workstream-trail')!
    await q.fn({ queryKey: q.key, signal: new AbortController().signal })
    expect(m.rests.map(r => r.path)).toEqual([`/trail?workstream=${T}&limit=200`])
  })
  test('a closed strip is a plain Decisions toggle; opening it loads, retries, and shows empty or populated', () => {
    let answer: QueryResult | undefined
    const m = mountTrails({ governing_trail: [] }, () => answer)
    let tree = m.render()
    const toggle = get(trailStrip(tree), byAttr('data-action', 'toggle-trail'))
    expect([normText(trailStrip(tree)), toggle.props['aria-expanded'], wsTrailQueries()[0]?.[1]]).toEqual(['Decisions', 'false', false])
    tree = toggleTrail(m, tree)
    expect([normText(trailStrip(tree)), wsTrailQueries()]).toEqual(['Decisions Loading decisions…', [[`factonio/workstream-trail/${T}/200`, true, 15000]]])
    answer = { data: undefined, isLoading: false, isError: true }
    tree = m.render()
    expect(normText(trailStrip(tree))).toBe('Decisions Decisions unavailable Retry')
    fire(find(trailStrip(tree), byAttr('data-action', 'retry-trail')))
    expect(m.client.invalidated).toEqual([`factonio/workstream-trail/${T}/200`])
    answer = ok({ decisions: [] })
    tree = m.render()
    expect(normText(trailStrip(tree))).toBe('Decisions No decisions recorded Open in Decision Trail ›')
    answer = ok({ decisions: [ROW, MERGE_150] })
    tree = m.render()
    expect(normText(get(trailStrip(tree), byAttr('data-action', 'toggle-trail')))).toStartWith('2 decisions')
    expect(findAll(trailStrip(tree), byCls('fc-sb-trail-item')).map(h => h.node.props['data-id'])).toEqual(['d_note', 'd_m150'])
    tree = toggleTrail(m, tree)
    expect([normText(trailStrip(tree)), wsTrailQueries()[0]?.[1]]).toEqual(['Decisions', false])
  })
  // Each step: cached rows load, a background refresh fails (stale), Retry invalidates, recovery clears the notice.
  const staleCycle = (decisions: Rec[], bodyText: string) => {
    let answer: QueryResult = ok({ decisions })
    const m = mountTrails({ governing_trail: [] }, () => answer)
    let tree = toggleTrail(m, m.render())
    const notice = () => find(trailStrip(tree), byAttr('data-role', 'trail-stale'))
    const fresh = normText(trailStrip(tree))
    expect([fresh.includes(bodyText), notice()]).toEqual([true, null])
    answer = { ...ok({ decisions }), isError: true }
    tree = m.render()
    const n = get(trailStrip(tree), byAttr('data-role', 'trail-stale'))
    expect([n.props['role'], normText(n), normText(trailStrip(tree)).includes(bodyText)]).toEqual(['status', 'Couldn’t refresh decisions. Showing earlier results. Retry', true])
    fire(find(n, byAttr('data-action', 'retry-trail')))
    expect(m.client.invalidated).toEqual([`factonio/workstream-trail/${T}/200`])
    answer = ok({ decisions })
    tree = m.render()
    expect([notice(), normText(trailStrip(tree))]).toEqual([null, fresh])
    return tree
  }
  test('a failed refresh over a cached empty trail keeps "No decisions recorded" beside a retryable notice', () => {
    staleCycle([], 'No decisions recorded')
  })
  test('a failed refresh over cached decisions keeps the rows beside a retryable notice', () => {
    const tree = staleCycle([ROW, MERGE_150], '2 decisions')
    expect(findAll(trailStrip(tree), byCls('fc-sb-trail-item')).map(h => h.node.props['data-id'])).toEqual(['d_note', 'd_m150'])
  })
  test('opening a card drawer lazy-loads the workstream trail for its Decisions', () => {
    const m = mountTrails({ governing_trail: [] }, () => ok({ decisions: [{ ...ROW, card_id: 'b150' }] }))
    let tree = revealCard(m, m.render(), 'b150')
    expect(wsTrailQueries()[0]?.[1]).toBe(false)
    openDrawer(m, tree, 'b150')
    tree = m.render()
    expect(wsTrailQueries()[0]?.[1]).toBe(true)
    expect(findAll(get(sec(tree, T), byAttr('data-field', 'decisions')), byCls('fc-sb-trail-item')).map(h => h.node.props['data-id'])).toEqual(['d_note'])
  })
  test('an open Decisions strip hidden by the Active filter stops the workstream trail; All resumes it', () => {
    const m = mountTrails({ governing_trail: [] }, () => ok({ decisions: [] }))
    let tree = toggleTrail(m, m.render())
    expect(wsTrailQueries()).toEqual([[`factonio/workstream-trail/${T}/200`, true, 15000]])
    const pill = (v: string) => { fire(find(tree, n => n.props['className'] === 'fc-sb-pill' && n.props['data-value'] === v)); m.render(); tree = m.render() }
    pill('open')
    expect([find(sec(tree, T), byCls('fc-sb-trail')), wsTrailQueries()]).toEqual([null, [[`factonio/workstream-trail/${T}/200`, false, false]]])
    pill('all')
    expect([normText(trailStrip(tree)), wsTrailQueries()[0]?.[1]]).toEqual(['Decisions No decisions recorded Open in Decision Trail ›', true])
  })
  test('an open drawer hidden by its collapsed unit stops the workstream trail; re-expanding resumes it', () => {
    const m = mountTrails({ governing_trail: [] }, () => ok({ decisions: [] }))
    openDrawer(m, revealCard(m, m.render(), 'b150'), 'b150')
    let tree = m.render()
    expect(wsTrailQueries()).toEqual([[`factonio/workstream-trail/${T}/200`, true, 15000]])
    const toggleUnit = () => { fire(find(unitByKey(tree, 'pr:acme/api#150'), byAttr('data-action', 'toggle-unit'))); m.render(); tree = m.render() }
    toggleUnit()
    expect([find(sec(tree, T), n => n.type === 'article' && n.props['data-id'] === 'b150'), wsTrailQueries()]).toEqual([null, [[`factonio/workstream-trail/${T}/200`, false, false]]])
    toggleUnit()
    expect(wsTrailQueries()[0]?.[1]).toBe(true)
  })
})

describe('pre-restart gateway fallback', () => {
  const run = async (rest: (p: string) => unknown) => {
    const m = mountSummary(LOADING_DETAIL, {}, rest)
    m.render()
    const q = env.queries.find(x => x.key[1] === 'workstreams')!
    m.rests.length = 0
    let out: unknown
    try { out = await q.fn({ queryKey: q.key, signal: new AbortController().signal }) } catch (e) { out = { threw: e } }
    return { paths: m.rests.map(r => r.path), out }
  }
  const CARDS = { cards: [], counts: {} }
  test('404 / 405 or a non-summary answer falls back to the scoped /cards once; summaries never do', async () => {
    for (const status of [404, 405]) {
      const r = await run(p => { if (p.startsWith('/workstreams')) throw Object.assign(new Error('gone'), { status }); return CARDS })
      expect(r).toEqual({ paths: ['/workstreams?session_id=sess_demo', '/cards?session_id=sess_demo'], out: CARDS })
    }
    expect((await run(p => (p.startsWith('/workstreams') ? {} : CARDS))).paths).toEqual(['/workstreams?session_id=sess_demo', '/cards?session_id=sess_demo'])
    const summary = { workstreams: [], counts: {} }
    expect(await run(() => summary)).toEqual({ paths: ['/workstreams?session_id=sess_demo'], out: summary })
  })
  test('a 5xx stays an error instead of masking itself behind /cards', async () => {
    const boom = Object.assign(new Error('boom'), { status: 500 })
    expect(await run(() => { throw boom })).toEqual({ paths: ['/workstreams?session_id=sess_demo'], out: { threw: boom } })
  })
})
