// Rendered sidebar Signal Spine: stage details open inline beneath their stage, running
// stages wear a 3x3 Raster Scan spine node, the Mechanical Verification stage is a local 2-check-group grid with a structured
// breakdown (the blocking check group holds, validated head SHA), the live Merge Gate card carries CI, and popover
// card rows keep a chevron.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted, QueryAnswer, QueryResult } from './harness'
import { byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, hasCls, keydown, makeStorage, mountPane, must, normText, selectStage, textContent, unitByKey } from './harness'
import { STYLES } from '../styles/styles'

const T = 'acme-api-spine'
const at = (s: number) => 1_800_000_000 + s
const TS = '2027-03-01T00:00:00Z'
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Record<string, unknown> & { at?: number }) => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const counts = (o: Record<string, number> = {}) => ({ harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0, ...o })
const gate = (o: Record<string, unknown>) => ({
  decision_id: 'd_aaaaaaaaaaaa', ts: TS, repo: 'acme-api', target_mode: 'pr', branch: null, base_branch: 'main',
  head_sha: 'ABCDEF0123456789', status: 'pass', ok: true, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true,
  counts: counts(), blackbox_mode: null, ...o,
})

function mountWith(kind: string, cards: unknown[], gates: unknown[] = [], meta: Record<string, unknown> = {}, decisions: unknown[] = [], rest?: (path: string) => unknown): Mounted {
  env.queryData = {
    cards: { data: { cards, workstreams: { [T]: { kind, max_retries: 3, merged_prs: [], mechanical_verifications: gates, ...meta } } }, isLoading: false, isError: false },
    trail: { data: { decisions }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo', ...(rest ? { rest } : {}) })
}

const SPINE = ['fc-vf-stage', 'fc-sb-detail']
const spineKind = (n: HostNode) => String(n.props['className'] ?? '').split(' ')[0] ?? ''
function spineLabel(n: HostNode): unknown {
  const k = spineKind(n)
  if (k === 'fc-sb-detail') return `detail:${String(n.props['data-stage'])}`
  return n.props['data-node']
}
/** The spine's top-level children in render order: stages (by data-node) and the inline popover. */
function spineOrder(unit: HostNode): unknown[] {
  const flow = get(unit, byCls('fc-vf'), 'fc-vf')
  return findAll(flow, n => SPINE.includes(spineKind(n)))
    .filter(h => !h.anc.some(a => SPINE.includes(spineKind(a))))
    .map(h => spineLabel(h.node))
}

function propStrings(props: Record<string, unknown>, out: string[]): string[] {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(String(v))
  }
  return out
}

/** Every string a DOM serializer would emit: text nodes and string/number attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) {
    for (const n of node) strings(n, out)
  } else if (typeof node === 'object' && node !== null) {
    propStrings((node as HostNode).props, out)
  } else if (node !== null && node !== undefined && typeof node !== 'boolean') {
    out.push(String(node))
  }
  return out
}

const checkGroupToggle = (unit: HostNode, check: string) =>
  find(unit, n => n.props['data-action'] === 'toggle-check-group' && n.props['data-check'] === check)

function breakdown(unit: HostNode) {
  return findAll(unit, byCls('fc-vf-ck-row')).map(h => {
    const btn = get(h.node, n => n.props['data-action'] === 'toggle-check-group', 'check group toggle')
    const sub = find(h.node, byCls('fc-vf-ck-row-sub'))
    return { check: h.node.props['data-check'], state: h.node.props['data-state'], expanded: btn.props['aria-expanded'], chev: find(btn, hasCls('fc-sb-chev')) !== null, text: normText(btn), sub: sub ? normText(sub.node) : null }
  })
}

function held(unit: HostNode) {
  return findAll(unit, hasCls('fc-vf-ck-held')).map(h => ({
    kind: h.node.props['data-kind'], role: h.node.props['role'] ?? null, tone: h.node.props['data-tone'] ?? null,
    prefix: normText(get(h.node, byCls('fc-sb-kind'))), text: normText(h.node),
    group: h.anc.map(a => a.props['data-check']).filter(Boolean).pop() ?? null,
  }))
}

describe('blocked and pending Mechanical Verification', () => {
  const cards = [
    c({ id: 'a1', phase: 'implement', title: '[implement] blocked', pr: pr(85), change: { forge: 'github', change_id: 85, url: pr(85).url }, at: 1 }),
    c({ id: 'b1', phase: 'implement', title: '[implement] waiting', pr: pr(88), at: 2 }),
    c({ id: 'm1', phase: 'implement', title: '[implement] bad sha', pr: pr(86), at: 3 }),
  ]
  const gates = [
    gate({ pr_number: 85, status: 'fail', mechanical_checks: 'fail', counts: counts({ harness_passed: 2 }) }),
    gate({ pr_number: 88, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }),
    gate({ pr_number: 86, status: 'fail', mechanical_checks: 'pass', formal_spec: 'pass', ci_gate: { policy: 'auto', status: 'skipped' }, head_sha: 'holdout/s3.md' }),
  ]
  // Nothing auto-opens: each test opens the blocked unit's Mechanical Verification detail explicitly.
  const open = () => {
    const m = mountWith('feature', cards, gates)
    return { m, tree: selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#85', 'checks') }
  }

  test('blocked checks open inline beneath their stage as a local 2-check-group grid with a title-case pill', () => {
    const { tree } = open()
    const blocked = unitByKey(tree, 'pr:acme/api#85')
    expect(spineOrder(blocked)).toEqual(['build', 'checks', 'detail:checks', 'verify', 'gate'])
    expect(find(blocked, byCls('fc-vf-ck-list'))).toBeNull()
    const grid = get(blocked, byCls('fc-vf-ck-grid'))
    expect(findAll(grid, byCls('fc-vf-ck')).map(h => [h.node.props['data-check'], h.node.props['data-state'], normText(h.node)]))
      .toEqual([['harness', 'fail', 'Harness 2/3 : failed'], ['formal', 'pass', 'Formal Passed : passed']])
    const stage = get(blocked, hasCls('fc-vf-checks'))
    const pill = get(stage, byCls('fc-vf-ck-pill'))
    expect(normText(pill)).toBe('Blocked')
    expect([stage.props['data-tone'], pill.props['data-tone']]).toEqual(['bad', 'bad'])
  })

  test('breakdown rows have chevrons and the blocking check group holds', () => {
    const { m, tree } = open()
    const blocked = unitByKey(tree, 'pr:acme/api#85')
    const rows = breakdown(blocked)
    expect(rows.map(r => [r.check, r.state, r.expanded, r.chev, r.text])).toEqual([
      ['harness', 'fail', 'true', true, 'Harness 2/3'], ['formal', 'pass', 'false', true, 'Formal Check Passed']])
    // The blocking check group's expanded content is its `Held` callout, not a second summary line.
    expect(rows[0]?.sub).toBeNull()
    expect(held(blocked)).toEqual([{ kind: 'held', role: 'status', tone: 'bad', prefix: 'Held', text: 'Held AI checks held · Harness failed (2/3 checks passed)', group: 'harness' }])
    fire(checkGroupToggle(blocked, 'formal'))
    const toggled = Object.fromEntries(breakdown(unitByKey(m.render(), 'pr:acme/api#85')).map(r => [r.check, [r.expanded, r.sub]]))
    expect(toggled['formal']).toEqual(['true', 'Formal specs in sync with this commit'])
    expect(toggled['harness']?.[0]).toBe('true')
  })

  test('collapsing the blocking check group hides its Held callout until reopened', () => {
    const { m, tree } = open()
    fire(checkGroupToggle(unitByKey(tree, 'pr:acme/api#85'), 'harness'))
    const collapsed = unitByKey(m.render(), 'pr:acme/api#85')
    expect(breakdown(collapsed).find(r => r.check === 'harness')?.expanded).toBe('false')
    expect(held(collapsed)).toEqual([])
    expect(checkGroupToggle(collapsed, 'harness')?.node.props['aria-controls'] ?? null).toBeNull()
    fire(checkGroupToggle(collapsed, 'harness'))
    expect(held(unitByKey(m.render(), 'pr:acme/api#85')).map(h => h.group)).toEqual(['harness'])
  })

  test('the footer shows a validated short head SHA and one PR link', () => {
    const { m, tree } = open()
    const blocked = unitByKey(tree, 'pr:acme/api#85')
    expect(normText(get(blocked, byCls('fc-sb-detail-sha')))).toBe('Head abcdef0')
    expect(findAll(get(blocked, byCls('fc-sb-detail-f')), n => n.type === 'a').map(h => normText(h.node))).toEqual(['#85'])
    // A malformed receipt head_sha never reaches the sidebar; blocked with no failing check group -> one stage-level Held.
    const bad = unitByKey(selectStage(m, tree, 'pr:acme/api#86', 'checks'), 'pr:acme/api#86')
    expect(find(bad, byCls('fc-sb-detail-sha'))).toBeNull()
    expect(strings(bad).filter(s => /holdout|s3\.md/i.test(s))).toEqual([])
    expect(held(bad).map(h => [h.kind, h.role, h.prefix, h.group])).toEqual([['held', 'status', 'Held', null]])
  })

  test('a CI pre-gate hold never runs Mechanical Verification: one AI Verification hold row jumps to the Merge Gate', () => {
    const { m, tree } = open()
    const wait = unitByKey(selectStage(m, tree, 'pr:acme/api#88', 'checks'), 'pr:acme/api#88')
    const stage = get(wait, hasCls('fc-vf-checks'))
    expect([stage.props['data-running'] ?? null, normText(get(stage, byCls('fc-vf-ck-pill'))), stage.props['data-tone']]).toEqual([null, 'Passed', 'ok'])
    expect(get(stage, byCls('fc-vf-ck-grid')).props['data-cols']).toBe('2')
    expect(breakdown(wait).map(r => r.check)).toEqual(['harness', 'formal'])
    expect(held(wait)).toEqual([])
    const hold = get(wait, byCls('fc-vf-hold'))
    expect([hold.props['data-tone'], normText(hold)]).toEqual(['warn', 'Held until CI passes Merge Gate'])
    expect(strings(wait).join(' ')).not.toMatch(/\d+\/\d+ checks|4\/6/)
    fire(find(wait, byCls('fc-vf-hold')))
    const gate = unitByKey(m.render(), 'pr:acme/api#88')
    expect(spineOrder(gate)).toEqual(['build', 'checks', 'verify', 'gate', 'detail:gate'])
    expect(get(gate, hasCls('fc-vf-gate')).props['data-pill']).toBe('waiting')
    expect(breakdown(gate).map(r => r.check)).toEqual(['ci', 'reviews', 'branch'])
  })
})

describe('live Merge Gate card', () => {
  const HEAD = 'a'.repeat(40)
  const CHECKED = '2027-03-01T00:10:00Z'
  const prOf = (n: number, forge = 'github') => ({ ...pr(n), head_sha: HEAD, ...(forge === 'gitlab' ? { url: `https://gitlab.example/acme/api/-/merge_requests/${n}` } : {}) })
  const unitCards = (n: number, forge = 'github', first = 0) => {
    const change = { forge, change_id: n, url: prOf(n, forge).url }
    return [
      c({ id: `i${n}`, phase: 'implement', title: `[implement] ${n}`, pr: prOf(n, forge), change, at: first }),
      c({ id: `d${n}`, phase: 'verify-diff', verdict: 'pass', pr: prOf(n, forge), change, parents: [`i${n}`], at: first + 1 }),
      c({ id: `b${n}`, phase: 'verify-blackbox', verdict: 'pass', pr: prOf(n, forge), change, parents: [`i${n}`], at: first + 2 }),
    ]
  }
  const checksOf = (...xs: [string, string, Record<string, unknown>?][]) => ({ checks: xs.map(([name, status, o]) => ({ name, status, optional: false, duration_s: 61, ...o })) })
  const snap = (n: number, o: Record<string, unknown> = {}) => ({
    repo: 'acme/api', repo_slug: 'acme-api', forge: 'github', change_id: n, change_ref: `#${n}`, url: pr(n).url, state: 'open', head_sha: HEAD, ok: true,
    has_required_checks: true, reviews: { approved: true, unresolved_threads: 0 }, branch: { mergeable: true, behind: false }, ready_to_merge: true,
    checked_at: CHECKED, last_ok_at: CHECKED, ci: checksOf(['lint', 'pass']), ...o,
  })
  const LT = { repo: 'acme/api', branch: 'feat/local-gate', base_branch: 'main', head_sha: 'f'.repeat(40) }
  const cards = [
    ...unitCards(91), ...unitCards(92, 'gitlab', 10),
    c({ id: 'l1', phase: 'implement', title: '[implement] local', local_target: LT, at: 20 }),
  ]
  const failing = snap(91, { ci: checksOf(['lint', 'pass'], ['unit tests (py3.12)', 'fail'], ['docs', 'skipped'], ['pages:preview', 'queued', { optional: true }], ['desktop-mutation', 'fail'], ['/home/me/.hermes/x', 'pass']) })
  const unreachable = snap(92, { forge: 'gitlab', change_ref: '!92', url: prOf(92, 'gitlab').url, ok: false, error_kind: 'unreachable', head_sha: null, ci: { checks: [] }, last_ok_at: '2027-03-01T00:00:00Z' })
  const poll = (gates: unknown[]) => ({ data: { cards, workstreams: { [T]: { kind: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [], change_gates: gates } } }, isLoading: false, isError: false })
  // Nothing auto-opens: `mount` clicks both PR units' Merge Gate stage open, as the owner would.
  const mount = (rest?: (path: string, o?: unknown) => unknown, gates: unknown[] = [failing, unreachable]) => {
    env.queryData = { cards: poll(gates), trail: { data: { decisions: [] }, isLoading: false, isError: false } }
    const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo', ...(rest ? { rest } : {}) })
    let tree = expandDisclosures(m, m.render())
    for (const key of ['pr:acme/api#91', 'pr:acme/api#92']) tree = selectStage(m, tree, key, 'gate')
    return { m, tree }
  }
  const cells = (unit: HostNode) => findAll(get(unit, hasCls('fc-vf-gate')), byCls('fc-vf-ck')).map(h => [h.node.props['data-check'], h.node.props['data-state'], normText(h.node)])
  const footer = (unit: HostNode) => get(get(unit, n => spineKind(n) === 'fc-sb-detail' && n.props['data-stage'] === 'gate'), byCls('fc-sb-detail-f'))
  const refreshBtn = (unit: HostNode) => find(unit, n => n.props['data-action'] === 'refresh-gate')
  // A swap slot's labels (both share one grid cell; the inactive one is aria-hidden and invisible) and the visible one.
  const swapLabels = (slot: HostNode) => findAll(get(slot, hasCls('fc-sb-swap')), n => n.type === 'span' && !n.props['className']).map(h => [normText(h.node), h.node.props['aria-hidden'] ?? null])
  const shownLabel = (slot: HostNode) => swapLabels(slot).filter(([, hidden]) => hidden !== 'true').map(([t]) => t)
  const freshOf = (unit: HostNode) => get(footer(unit), byCls('fc-sb-detail-fresh'))
  const badgeOf = (unit: HostNode) => [normText(get(unit, byCls('fc-sb-badge'))), get(unit, byCls('fc-sb-badge')).props['data-tone'], unit.props['data-state']]
  const flush = async () => {
    for (let i = 0; i < 5; i++) await Promise.resolve()
  }

  test('a failing CI blocks the gate: the opened gate shows sorted, barrier-safe, read-only check rows', () => {
    const { tree } = mount()
    const u = unitByKey(tree, 'pr:acme/api#91')
    expect(normText(get(u, byCls('fc-sb-badge')))).toBe('Blocked')
    expect(spineOrder(u)).toEqual(['build', 'checks', 'verify', 'gate', 'detail:gate'])
    expect(get(u, hasCls('fc-vf-gate')).props['data-tone']).toBe('bad')
    expect(get(get(u, hasCls('fc-vf-gate')), byCls('fc-vf-ck-grid')).props['data-cols']).toBe('3')
    expect(normText(get(get(u, hasCls('fc-vf-gate')), byCls('fc-vf-ck-pill')))).toBe('Blocked')
    expect(cells(u)).toEqual([['ci', 'fail', 'CI 2 failed 1m 1s : failed'], ['reviews', 'pass', 'Reviews Approved : passed'], ['branch', 'pass', 'Branch Up to date : passed']])
    expect(breakdown(u).map(r => [r.check, r.state, r.expanded, r.text])).toEqual([
      ['ci', 'fail', 'true', 'CI 2 of 5 failed · 1m 1s'], ['reviews', 'pass', 'false', 'Reviews Approved'], ['branch', 'pass', 'false', 'Branch Up to date']])
    const list = get(u, hasCls('fc-vf-ci-checks'))
    expect(findAll(list, byCls('fc-vf-hook')).map(h => [h.node.props['data-state'], normText(h.node)])).toEqual([
      ['fail', 'unit tests (py3.12) 1m 1s : failed'], ['fail', 'desktop-mutation 1m 1s : failed'], ['queued', 'pages:preview Optional 1m 1s : queued, optional'],
      ['pass', 'lint 1m 1s : passed'], ['pass', 'Check name withheld 1m 1s : passed'], ['skipped', 'docs 1m 1s : skipped']])
    const f = footer(u)
    expect(findAll(u, n => n.type === 'a').map(h => [normText(h.node), h.node.props['title']])).toEqual([['#91', 'Open #91']])
    expect(normText(get(f, byCls('fc-sb-detail-sha')))).toBe('Head aaaaaaa')
    expect(shownLabel(get(f, byCls('fc-sb-detail-fresh')))).toEqual([expect.stringMatching(/^Checked /)])
    expect(shownLabel(must(refreshBtn(f)).node)).toEqual(['Refresh'])
    expect(strings(u).join(' ')).not.toMatch(/\.hermes|\/home\//)
  })

  test('a running CI scans on the gate spine node and in its CI cell only', () => {
    const running = snap(91, { ci: checksOf(['lint', 'pass'], ['unit tests', 'running']), ready_to_merge: false })
    const u = unitByKey(mount(undefined, [running]).tree, 'pr:acme/api#91')
    const g = get(u, hasCls('fc-vf-gate'))
    expect(g.props['data-running']).toBe('true')
    const scans = findAll(g, byCls('fc-mtx')).map(h => (h.anc.at(-1)?.props['className'] === 'fc-vf-node' ? 'node' : h.anc.at(-2)?.props['data-check']))
    expect(scans).toEqual(['ci', 'node'])
  })

  test('an unreachable forge reads Unknown, warns and never leaves a green badge', () => {
    const { tree } = mount()
    const u = unitByKey(tree, 'pr:acme/api#92')
    expect([normText(get(u, byCls('fc-sb-badge'))), get(u, byCls('fc-sb-badge')).props['data-tone']]).toEqual(['CI unavailable', 'warn'])
    expect(cells(u).map(x => [x[1], x[2]])).toEqual([['unknown', 'CI Unknown : unknown'], ['unknown', 'Reviews Unknown : unknown'], ['unknown', 'Branch Unknown : unknown']])
    expect(spineOrder(u)).toEqual(['build', 'checks', 'verify', 'gate', 'detail:gate'])
    const callout = get(u, n => n.props['data-kind'] === 'gate' && hasCls('fc-sb-callout')(n))
    expect([callout.props['data-tone'], normText(callout)]).toEqual(['warn', "Merge Gate Couldn't reach GitLab. The gate stays closed until CI is confirmed for head aaaaaaa."])
    const fresh = get(footer(u), byCls('fc-sb-detail-fresh'))
    expect([fresh.props['data-tone'], ...shownLabel(fresh)]).toEqual(['warn', expect.stringMatching(/^Last checked \d+[smhd] ago$/)])
    expect(findAll(u, n => n.type === 'a').map(h => normText(h.node))).toEqual(['!92'])
  })

  test('folded units stay calm: the existing attention subtitle names the failing checks or the forge, no new chip', () => {
    const { m } = mount()
    let folded = m.render()
    for (const key of ['pr:acme/api#91', 'pr:acme/api#92']) {
      fire(find(unitByKey(folded, key), byAttr('data-action', 'toggle-unit')))
      folded = m.render()
    }
    const sub = (key: string) => {
      const u = unitByKey(folded, key)
      return [u.props['data-open'], ...findAll(u, byCls('fc-sb-attn-sub')).map(h => [h.node.props['data-tone'], normText(h.node)]), find(u, hasCls('fc-vf-gate')) === null]
    }
    expect(sub('pr:acme/api#91')).toEqual(['false', ['bad', 'Merge Gate · CI failed: unit tests (py3.12), desktop-mutation'], true])
    expect(sub('pr:acme/api#92')).toEqual(['false', ['warn', "Merge Gate · Couldn't reach GitLab"], true])
  })

  test('local branches keep the one-line gate with zero CI chrome; Mechanical Verification is local-only', () => {
    const { tree } = mount()
    const local = unitByKey(tree, 'local:feat/local-gate')
    expect(find(local, hasCls('fc-vf-gate'))).toBeNull()
    expect(normText(get(local, byAttr('data-node', 'gate')))).toMatch(/^Publish change/)
    expect(get(get(local, hasCls('fc-vf-checks')), byCls('fc-vf-ck-grid')).props['data-cols']).toBe('2')
    for (const key of ['pr:acme/api#91', 'pr:acme/api#92', 'local:feat/local-gate']) {
      const text = strings(unitByKey(tree, key)).join(' ')
      expect(text).not.toMatch(/GitHub\sCI|CI:\sSkipped/)
    }
    expect(strings(local).filter(x => /\bCI\b/.test(x))).toEqual([])
  })

  test('Refresh is single-flight, disables to Refreshing… and reads Checking… without moving the footer, and applies the fresh snapshot', async () => {
    let resolve: (v: unknown) => void = () => undefined
    const { m, tree } = mount(path => (path.endsWith('/refresh-gate') ? new Promise(r => { resolve = r }) : { cards: [] }))
    fire(refreshBtn(unitByKey(tree, 'pr:acme/api#91')))
    const busy = unitByKey(m.render(), 'pr:acme/api#91')
    const btn = must(refreshBtn(busy)).node
    expect([btn.props['disabled'], btn.props['aria-busy'], shownLabel(btn), shownLabel(freshOf(busy))]).toEqual([true, 'true', ['Refreshing…'], ['Checking…']])
    expect(swapLabels(btn)).toEqual([['Refresh', 'true'], ['Refreshing…', null]])
    expect(swapLabels(freshOf(busy))).toEqual([[expect.stringMatching(/^Checked /), 'true'], ['Checking…', null]])
    fire(refreshBtn(busy))
    const posts = m.posts().filter(r => r.path.endsWith('/refresh-gate'))
    expect(posts.map(r => [r.path, r.opts?.body])).toEqual([['/changes/acme-api/91/refresh-gate', { expected_head_sha: HEAD }]])
    resolve({ ok: true, snapshot: snap(91, { checked_at: '2027-03-01T00:20:00Z', ci: checksOf(['lint', 'pass'], ['unit', 'pass']) }) })
    await flush()
    const after = unitByKey(m.render(), 'pr:acme/api#91')
    expect(cells(after)[0]).toEqual(['ci', 'pass', 'CI Passed 2/2 1m 1s : passed'])
    expect(normText(get(get(after, hasCls('fc-vf-gate')), byCls('fc-vf-ck-pill')))).toBe('Ready')
    expect([must(refreshBtn(after)).node.props['disabled'], shownLabel(must(refreshBtn(after)).node)]).toEqual([false, ['Refresh']])
    expect(swapLabels(freshOf(after))).toEqual([[expect.stringMatching(/^Checked /), null], ['Checking…', 'true']])
  })

  test('a GitLab MR header and its accessible label read the adapter ref !N, like the gate footer', () => {
    const u = unitByKey(mount().tree, 'pr:acme/api#92')
    const head = get(u, byAttr('data-action', 'toggle-unit'))
    expect([normText(get(head, hasCls('fc-sb-unit-ref'))), head.props['aria-label']]).toEqual(['!92', 'MR !92, 92, CI unavailable'])
    const gh = get(unitByKey(mount().tree, 'pr:acme/api#91'), byAttr('data-action', 'toggle-unit'))
    expect([normText(get(gh, hasCls('fc-sb-unit-ref'))), gh.props['aria-label']]).toEqual(['#91', 'PR #91, 91, CI failed'])
  })

  test('a manual Refresh re-derives the Unit header with its gate: green to unreachable, to failed CI and back', async () => {
    const green = snap(91, { checked_at: CHECKED })
    const replies: (() => unknown)[] = [
      () => { throw Object.assign(new Error('HTTP 502'), { status: 502, body: { detail: { ok: false, snapshot: snap(91, { ok: false, error_kind: 'unreachable', head_sha: null, checked_at: '2027-03-01T00:20:00Z', ci: { checks: [] } }) } } }) },
      () => ({ ok: true, snapshot: snap(91, { checked_at: '2027-03-01T00:30:00Z', ci: checksOf(['lint', 'pass'], ['unit', 'fail']) }) }),
      () => ({ ok: true, snapshot: snap(91, { checked_at: '2027-03-01T00:40:00Z', ci: checksOf(['lint', 'pass'], ['unit', 'pass']) }) }),
    ]
    const { m, tree } = mount(path => (path.endsWith('/refresh-gate') ? must(replies.shift())() : { cards: [] }), [green])
    const key = 'pr:acme/api#91'
    let u = unitByKey(selectStage(m, tree, key, 'gate'), key)
    expect(badgeOf(u)).toEqual(['Passed', 'ok', 'done'])
    const step = async () => {
      fire(refreshBtn(u))
      await flush()
      u = unitByKey(m.render(), key)
      return [...badgeOf(u), normText(get(get(u, hasCls('fc-vf-gate')), byCls('fc-vf-ck-pill')))]
    }
    expect(await step()).toEqual(['CI unavailable', 'warn', 'attention', 'Waiting'])
    expect(get(u, byAttr('data-action', 'toggle-unit')).props['aria-label']).toBe('PR #91, 91, CI unavailable')
    expect(await step()).toEqual(['Blocked', 'bad', 'attention', 'Blocked'])
    fire(find(u, byAttr('data-action', 'toggle-unit')))
    const folded = unitByKey(m.render(), key)
    expect(findAll(folded, byCls('fc-sb-attn-sub')).map(h => [h.node.props['data-tone'], normText(h.node)])).toEqual([['bad', 'Merge Gate · CI failed: unit']])
    fire(find(folded, byAttr('data-action', 'toggle-unit')))
    u = unitByKey(m.render(), key)
    expect(await step()).toEqual(['Passed', 'ok', 'done', 'Ready'])
  })

  test('Merge Gate changes are announced once in a polite live region beside the cells; Mechanical Verification has none', async () => {
    const { m, tree } = mount(path => (path.endsWith('/refresh-gate') ? { ok: true, snapshot: snap(91, { checked_at: '2027-03-01T00:20:00Z', ci: checksOf(['lint', 'pass'], ['unit', 'pass']) }) } : { cards: [] }))
    const key = 'pr:acme/api#91'
    const live = (t: unknown) => {
      const u = unitByKey(t, key)
      expect(findAll(get(u, byCls('fc-vf-ck-grid')), n => n.props['aria-live'] !== undefined)).toEqual([])
      expect(findAll(get(u, byAttr('data-node', 'checks')), n => n.props['aria-live'] !== undefined)).toEqual([])
      return findAll(get(u, hasCls('fc-vf-gate')), n => n.props['aria-live'] !== undefined).map(h => [h.node.props['role'], h.node.props['aria-live'], h.node.props['aria-atomic'], h.node.props['className'], normText(h.node)])
    }
    const region = (text: string) => [['status', 'polite', 'true', 'fc-sr', text]]
    expect(live(tree)).toEqual(region(''))
    m.render()
    expect(live(m.render())).toEqual(region(''))
    fire(refreshBtn(unitByKey(m.render(), key)))
    await flush()
    m.render()
    const said = region('Merge Gate Ready: CI Passed 2/2, Reviews Approved, Branch Up to date')
    expect(live(m.render())).toEqual(said)
    expect(live(m.render())).toEqual(said)
  })

  test('a settled Refresh newer than the poll clears the open gate card; a later open poll restores it', async () => {
    const { m, tree } = mount(path => (path.endsWith('/refresh-gate') ? { ok: true, snapshot: snap(91, { state: 'merged', checked_at: '2027-03-01T00:20:00Z' }) } : { cards: [] }))
    const key = 'pr:acme/api#91'
    const gateCard = () => find(unitByKey(m.render(), key), hasCls('fc-vf-gate'))
    fire(refreshBtn(unitByKey(tree, key)))
    await flush()
    expect(gateCard()).toBeNull()
    env.queryData = { ...env.queryData, cards: poll([snap(91, { checked_at: '2027-03-01T00:30:00Z', ci: checksOf(['lint', 'fail']) }), unreachable]) }
    expect(normText(get(must(gateCard()).node, byCls('fc-vf-ck-pill')))).toBe('Blocked')
  })

  test('an out-of-order (older) Refresh response is discarded', async () => {
    const { m, tree } = mount(path => (path.endsWith('/refresh-gate') ? { ok: true, snapshot: snap(91, { checked_at: '2027-03-01T00:01:00Z', ci: checksOf(['lint', 'pass']) }) } : { cards: [] }))
    fire(refreshBtn(unitByKey(tree, 'pr:acme/api#91')))
    await flush()
    expect(cells(unitByKey(m.render(), 'pr:acme/api#91'))[0]?.[1]).toBe('fail')
  })

  test('an older gateway (404 / 405) reads calmly; a 502 applies its error snapshot; 5xx keeps the last result amber', async () => {
    for (const status of [404, 405]) {
      const { m, tree } = mount(path => {
        if (path.endsWith('/refresh-gate')) throw Object.assign(new Error(`HTTP ${status}`), { status, body: { detail: 'Not Found' } })
        return { cards: [] }
      })
      fire(refreshBtn(unitByKey(tree, 'pr:acme/api#91')))
      await flush()
      const u = unitByKey(m.render(), 'pr:acme/api#91')
      expect(normText(get(u, byCls('fc-sb-detail-note')))).toBe('Refresh is not available on this gateway; the gate updates on the next poll.')
      expect([must(refreshBtn(u)).node.props['disabled'], must(refreshBtn(u)).node.props['aria-busy']]).toEqual([true, undefined])
      expect(cells(u)[0]?.[1]).toBe('fail')
    }
    // The icon spins only while a request is in flight, never on a permanently disabled Refresh.
    expect(STYLES).toContain('.fc-sb-btn.fc-sb-refresh[aria-busy="true"] .fc-sb-ico { animation: fc-sb-rot 1s linear infinite; }')
    expect(STYLES).toContain('@media (prefers-reduced-motion: reduce) { .fc-sb-btn.fc-sb-refresh[aria-busy="true"] .fc-sb-ico { animation: none; } }')
    expect(STYLES).not.toMatch(/fc-sb-refresh:disabled[^{]*\.fc-sb-ico/)
    const down = mount(path => {
      if (path.endsWith('/refresh-gate')) throw Object.assign(new Error('HTTP 502'), { status: 502, body: { detail: { ok: false, error: 'Merge Gate refresh failed', snapshot: snap(91, { ok: false, head_sha: null, checked_at: '2027-03-01T00:30:00Z', ci: { checks: [] } }) } } })
      return { cards: [] }
    })
    fire(refreshBtn(unitByKey(down.tree, 'pr:acme/api#91')))
    await flush()
    const d = unitByKey(down.m.render(), 'pr:acme/api#91')
    expect(cells(d).map(x => x[1])).toEqual(['unknown', 'unknown', 'unknown'])
    expect(normText(get(d, n => n.props['data-kind'] === 'gate' && hasCls('fc-sb-callout')(n)))).toMatch(/^Merge Gate Couldn't reach GitHub\./)
    const flaky = mount(path => {
      if (path.endsWith('/refresh-gate')) throw Object.assign(new Error('HTTP 500'), { status: 500 })
      return { cards: [] }
    })
    fire(refreshBtn(unitByKey(flaky.tree, 'pr:acme/api#91')))
    await flush()
    const f = unitByKey(flaky.m.render(), 'pr:acme/api#91')
    expect(cells(f)[0]?.[1]).toBe('fail')
    expect(normText(get(f, n => n.props['data-kind'] === 'gate' && hasCls('fc-sb-callout')(n)))).toBe("Merge Gate Couldn't refresh the Merge Gate. Showing the last result.")
    const fresh = get(footer(f), byCls('fc-sb-detail-fresh'))
    expect([fresh.props['data-tone'], ...shownLabel(fresh)]).toEqual(['warn', expect.stringMatching(/^Last checked /)])
    expect(must(refreshBtn(f)).node.props['disabled']).toBe(false)
  })
})

describe('no stage detail opens by itself on red / yellow', () => {
  const H = 'c'.repeat(40)
  const KEY = 'pr:acme/api#5'
  const onPr = { pr: { ...pr(5), head_sha: H }, change: { forge: 'github', change_id: 5, url: pr(5).url } }
  const onLocal = { local_target: { repo: 'acme/api', branch: 'feat/ready', base_branch: 'main', head_sha: H } }
  const impl = (o: Record<string, unknown> = {}) => c({ id: 'i', phase: 'implement', title: '[implement] u', ...onPr, at: 1, ...o })
  const lane = (id: string, phase: string, o: Record<string, unknown>, at = 2) => c({ id, phase, title: `[${phase}] ${id}`, ...onPr, parents: ['i'], at, ...o })
  const passed = [lane('d', 'verify-diff', { verdict: 'pass' }), lane('b', 'verify-blackbox', { verdict: 'pass' }, 3)]
  const panel = (verdict: string, o: Record<string, unknown> = {}) => [lane('pa', 'verify-diff', { verdict, panel_id: 'vp_x', panel_vendor: 'anthropic', ...o }), lane('pb', 'verify-diff', { verdict, panel_id: 'vp_x', panel_vendor: 'openai', ...o }, 3)]
  const consensus = (result: string) => ({ id: `pc-${result}`, workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result, why: 'Panel', ts: TS, evidence: { panel_id: 'vp_x', lanes: ['pa', 'pb'] } })
  const ci = (o: Record<string, unknown> = {}) => ({
    repo: 'acme/api', repo_slug: 'acme-api', forge: 'github', change_id: 5, change_ref: '#5', url: pr(5).url, state: 'open', head_sha: H, ok: true, has_required_checks: true,
    reviews: { approved: true, unresolved_threads: 0 }, branch: { mergeable: true, behind: false }, ready_to_merge: false, checked_at: TS, last_ok_at: TS, ci: { checks: [{ name: 'unit', status: 'fail', optional: false }] }, ...o,
  })
  const unreachable = ci({ ok: false, error_kind: 'unreachable', head_sha: null, ci: { checks: [] } })
  // [state, expected red / yellow tone, cards, workstream meta, trail decisions]
  const ROWS: [string, string, unknown[], Record<string, unknown>, unknown[]][] = [
    ['blocked Build', 'bad', [impl({ status: 'blocked', block_kind: 'error', block_reason: 'boom' })], {}, []],
    ['needs_input Build card', 'warn', [impl({ status: 'blocked', block_kind: 'needs_input', block_reason: 'Which key?' })], {}, []],
    ['attention (blocked) Code Check card', 'bad', [impl(), lane('d', 'verify-diff', { status: 'blocked', block_kind: 'error' })], {}, []],
    ['rejected Code Check', 'bad', [impl(), lane('d', 'verify-diff', { verdict: 'reject' })], {}, []],
    ['rejected Behavior Check', 'bad', [impl(), lane('b', 'verify-blackbox', { verdict: 'reject' })], {}, []],
    ['inconclusive Behavior Check (needs_input spine node)', 'warn', [impl(), lane('b', 'verify-blackbox', { verdict: 'inconclusive' })], {}, []],
    ['panel reject on the Code spine node', 'bad', [impl(), ...panel('reject')], {}, [consensus('reject')]],
    ['blocked Mechanical Verification', 'bad', [impl()], { mechanical_verifications: [gate({ pr_number: 5, status: 'fail', mechanical_checks: 'fail' })] }, []],
    ['Merge Gate CI failed', 'bad', [impl(), ...passed], { change_gates: [ci()] }, []],
    ['Merge Gate unreachable', 'warn', [impl(), ...passed], { change_gates: [unreachable] }, []],
    ['local branch ready to publish', 'warn', [impl({ pr: null, change: null, ...onLocal }), ...panel('pass', { pr: null, change: null, ...onLocal })], {}, [consensus('pass')]],
  ]
  const tonesOf = (u: HostNode) => findAll(u, n => hasCls('fc-vf-stage')(n) || hasCls('fc-sb-badge')(n)).map(h => h.node.props['data-tone'])
  const pressed = (u: HostNode) => findAll(u, byAttr('data-action', 'select-stage')).map(h => h.node.props['aria-pressed'])
  const detailOf = (tree: unknown) => findAll(tree, byCls('fc-sb-detail')).map(h => h.node.props['data-stage'])

  test('first mount: every red and yellow unit signals on its spine with zero open details and no pressed stage', () => {
    for (const [name, tone, cards, meta, decisions] of ROWS) {
      const m = mountWith('feature', cards, [], meta, decisions)
      for (const tree of [m.render(), m.render()]) {
        const units = findAll(tree, byCls('fc-sb-unit'))
        expect([name, units.length]).toEqual([name, 1])
        const u = must(units[0]).node
        const stages = pressed(u)
        expect([name, u.props['data-open'], tonesOf(u).includes(tone), stages.length >= 5]).toEqual([name, 'true', true, true])
        expect([name, detailOf(tree), stages.filter(x => x !== 'false')]).toEqual([name, [], []])
      }
    }
  })

  const stageBtn = (tree: unknown, stage: string) => must(find(unitByKey(tree, KEY), n => n.props['data-action'] === 'select-stage' && n.props['data-stage'] === stage))
  const click = (m: Mounted, hit: ReturnType<typeof find>) => {
    fire(hit)
    return m.render()
  }
  const state = (tree: unknown) => [detailOf(tree), pressed(unitByKey(tree, KEY)).filter(x => x === 'true').length]
  const toggleUnit = (tree: unknown) => find(unitByKey(tree, KEY), byAttr('data-action', 'toggle-unit'))
  const fold = (m: Mounted, tree: unknown) => click(m, toggleUnit(click(m, toggleUnit(tree))))

  test('a click opens exactly that stage; another switches; re-click or Close collapses; the choice survives fold and re-render', () => {
    const m = mountWith('feature', [impl(), lane('d', 'verify-diff', { verdict: 'reject' }), lane('b', 'verify-blackbox', { verdict: 'reject' }, 3)])
    let tree = click(m, stageBtn(m.render(), 'code'))
    expect([state(tree), stageBtn(tree, 'code').node.props['aria-pressed']]).toEqual([[['code'], 1], 'true'])
    tree = click(m, stageBtn(tree, 'behavior'))
    expect(state(tree)).toEqual([['behavior'], 1])
    expect(state(fold(m, tree))).toEqual([['behavior'], 1])
    tree = click(m, stageBtn(m.render(), 'behavior'))
    expect(state(tree)).toEqual([[], 0])
    expect([state(fold(m, tree)), state(m.render())]).toEqual([[[], 0], [[], 0]])
    tree = click(m, stageBtn(m.render(), 'gate'))
    expect(state(tree)).toEqual([['gate'], 1])
    tree = click(m, find(unitByKey(tree, KEY), byAttr('data-action', 'close-detail')))
    expect([state(tree), state(fold(m, tree))]).toEqual([[[], 0], [[], 0]])
  })

  test('a Merge Gate closed after a manual Refresh never re-opens when the Refresh lands', async () => {
    let resolve: (v: unknown) => void = () => undefined
    const later = ci({ checked_at: '2027-03-01T00:20:00Z', ci: { checks: [{ name: 'unit', status: 'fail', optional: false }, { name: 'lint', status: 'fail', optional: false }] } })
    const m = mountWith('feature', [impl(), ...passed], [], { change_gates: [ci()] }, [], path => (path.endsWith('/refresh-gate') ? new Promise(r => { resolve = r }) : { cards: [] }))
    let tree = click(m, stageBtn(m.render(), 'gate'))
    tree = click(m, find(unitByKey(tree, KEY), byAttr('data-action', 'refresh-gate')))
    tree = click(m, stageBtn(tree, 'gate'))
    expect(state(tree)).toEqual([[], 0])
    resolve({ ok: true, snapshot: later })
    for (let i = 0; i < 5; i++) await Promise.resolve()
    const after = m.render()
    expect(m.posts().filter(r => r.path.endsWith('/refresh-gate')).length).toBe(1)
    expect([state(after), get(unitByKey(after, KEY), hasCls('fc-vf-gate')).props['data-tone'], state(fold(m, after))]).toEqual([[[], 0], 'bad', [[], 0]])
    expect(state(click(m, stageBtn(after, 'gate')))).toEqual([['gate'], 1])
  })
})

describe('inline stage details, running Raster Scans and popover chevrons', () => {
  const cards = [
    c({ id: 'def', phase: 'define', status: 'running', title: '[define] spine', at: 0 }),
    c({ id: 'i1', phase: 'implement', title: '[implement] one', pr: pr(7), at: 1 }),
    c({ id: 'd1', phase: 'verify-diff', status: 'running', title: '[verify-diff] one', pr: pr(7), parents: ['i1'], at: 2 }),
    c({ id: 'b1', phase: 'verify-blackbox', status: 'running', title: '[verify-blackbox] one', pr: pr(7), parents: ['i1'], at: 3 }),
    c({ id: 'i2', phase: 'implement', status: 'running', title: '[implement] two', pr: pr(9), at: 4 }),
    c({ id: 'r1', phase: 'implement', title: '[implement] three', pr: pr(11), at: 5 }),
    c({ id: 'r2', phase: 'verify-diff', verdict: 'reject', title: '[verify-diff] three', pr: pr(11), parents: ['r1'], at: 6 }),
    c({ id: 'r3', phase: 'implement', title: '[implement] three again', pr: pr(11), at: 7 }),
  ]
  const open = () => {
    const m = mountWith('feature', cards)
    return { m, tree: expandDisclosures(m, m.render()) }
  }

  test('every stage detail opens inline directly beneath its stage', () => {
    const { m } = open()
    let tree = m.render()
    const expected: Record<string, unknown[]> = {
      build: ['build', 'detail:build', 'checks', 'verify', 'gate'],
      code: ['build', 'checks', 'verify', 'detail:code', 'gate'],
      behavior: ['build', 'checks', 'verify', 'detail:behavior', 'gate'],
      gate: ['build', 'checks', 'verify', 'gate', 'detail:gate'],
      history: ['build', 'detail:history', 'checks', 'verify', 'gate'],
    }
    for (const [stage, order] of Object.entries(expected)) {
      const key = stage === 'history' ? 'pr:acme/api#11' : 'pr:acme/api#7'
      tree = selectStage(m, expandDisclosures(m, tree), key, stage)
      const unit = unitByKey(tree, key)
      expect([stage, spineOrder(unit)]).toEqual([stage, order])
      // The unit body holds only the spine: no detail strip beneath it.
      const bodies = findAll(unit, byCls('fc-sb-unit-body')).map(h => [h.node.props['children']].flat().filter(Boolean).map(x => spineKind(x as HostNode)))
      expect([stage, bodies]).toEqual([stage, [['fc-vf']]])
    }
  })

  test('every running stage wears exactly one spine-node Raster Scan; running cells and ledger rows wear their own', () => {
    const { tree } = open()
    // [data-running, spine nodes, Raster Scans]
    const runOf = (unit: HostNode, node: string) => {
      const h = get(unit, n => n.props['data-node'] === node, node)
      return [h.props['data-running'] ?? null, findAll(h, byCls('fc-vf-node')).length, findAll(h, byCls('fc-mtx')).length]
    }
    const u7 = unitByKey(tree, 'pr:acme/api#7')
    // The unified Verify card wears the one spine node; its running cells swap their ring for a Raster Scan.
    expect(runOf(u7, 'verify')).toEqual(['true', 1, 3])
    expect(runOf(u7, 'code')).toEqual(['true', 0, 1])
    expect(runOf(u7, 'behavior')).toEqual(['true', 0, 1])
    expect(runOf(u7, 'build')).toEqual([null, 0, 0])
    // A quiet Merge Gate card Waiting on CI neither wears a spine node nor scans its pending CI cell.
    expect(runOf(u7, 'gate')).toEqual([null, 0, 0])
    expect(runOf(unitByKey(tree, 'pr:acme/api#9'), 'build')).toEqual(['true', 1, 1])
    // Every spine node is a hidden knockout holding exactly one 9-dot hidden Raster Scan.
    const nodes = findAll(tree, byCls('fc-vf-node'))
    expect(nodes.length).toBeGreaterThan(0)
    for (const h of nodes) {
      const mtx = findAll(h.node, byCls('fc-mtx'))
      expect([h.node.props['aria-hidden'], mtx.length, mtx[0]?.node.props['aria-hidden'], findAll(mtx[0]?.node ?? null, n => n.type === 'i').length]).toEqual(['true', 1, 'true', 9])
    }
    // No legacy sweep anywhere; the framing ledger's running row wears the Raster Scan in its dot slot.
    expect(findAll(tree, n => /sweep/.test(String(n.props['className'] ?? ''))).length).toBe(0)
    const frame = get(tree, byCls('fc-sb-frame'))
    const scans = findAll(frame, byCls('fc-mtx')).map(h => [h.anc[h.anc.length - 1]?.props['className'], h.anc[h.anc.length - 1]?.props['data-tone']])
    expect([frame.props['data-running'] ?? null, scans]).toEqual([null, [['fc-sb-lg-row', 'run']]])
  })

  test('card rows in the Build, Code and Behavior popovers keep a toggling chevron', () => {
    const { m } = open()
    let tree = m.render()
    for (const stage of ['build', 'code', 'behavior']) {
      tree = selectStage(m, tree, 'pr:acme/api#7', stage)
      const toggles = () => findAll(get(unitByKey(tree, 'pr:acme/api#7'), byCls('fc-sb-detail')), n => n.props['data-action'] === 'toggle-card')
      const state = () => toggles().map(h => [h.node.props['aria-expanded'], find(h.node, hasCls('fc-sb-chev')) !== null])
      const before = state()
      expect(before.length).toBeGreaterThan(0)
      expect(before.every(([, chev]) => chev)).toBe(true)
      expect(before[0]?.[0]).toBe('false')
      fire(toggles()[0] ?? null)
      tree = m.render()
      expect(state()[0]?.[0]).toBe('true')
      fire(toggles()[0] ?? null)
      tree = m.render()
      expect(state()[0]?.[0]).toBe('false')
    }
  })

  test('detail titles use title-case stage words', () => {
    const { m, tree } = open()
    const selected = selectStage(m, tree, 'pr:acme/api#9', 'build')
    expect(normText(get(unitByKey(selected, 'pr:acme/api#9'), byCls('fc-sb-detail-t')))).toBe('Build · Running')
  })
})

describe('framing strip', () => {
  function frameOf(kind: string, cards: unknown[]) {
    const m = mountWith(kind, cards)
    const f = find(m.render(), byCls('fc-sb-frame'))
    if (f === null) return null
    // [the running row's tone, its Raster Scans]: each running ledger row swaps its dot for one Raster Scan, never a sweep.
    const scans = findAll(f.node, byCls('fc-mtx'))
    expect(scans.every(h => h.anc[h.anc.length - 1]?.props['data-tone'] === 'run')).toBe(true)
    expect(f.node.props['data-running']).toBeUndefined()
    expect(findAll(f.node, n => /sweep/.test(String(n.props['className'] ?? ''))).length).toBe(0)
    return [findAll(f.node, n => n.props['className'] === 'fc-sb-lg-row' && n.props['data-tone'] === 'run').length ? 'true' : null, scans.map(h => [h.node.props['aria-hidden'], findAll(h.node, n => n.type === 'i').length, find(h.anc[h.anc.length - 1] ?? null, byCls('fc-sb-sdot')) !== null])]
  }
  const define = (status = 'done') => c({ id: 'fd', phase: 'define', status, title: '[define] x' })
  const design = (status: string) => c({ id: 'fg', phase: 'design', status, title: '[design] x', at: 1 })

  test('runs (on the ledger row) for a running Define, a running Design and a pending investigation report', () => {
    const running = ['true', [['true', 9, false]]]
    expect(frameOf('feature', [define('running')])).toEqual(running)
    expect(frameOf('feature', [define(), design('running')])).toEqual(running)
    expect(frameOf('investigate', [define('running')])).toEqual(running)
    expect(frameOf('feature', [define(), design('queued')])).toEqual([null, []])
  })
})

describe('collapsed Two-Line Signal Header', () => {
  const ws = (tree: unknown) => get(tree, n => n.type === 'section', 'workstream')
  const toggle = (m: Mounted) => {
    fire(find(m.render(), byAttr('data-action', 'toggle-ws')))
    return m.render()
  }
  // Row 2 text of one class: null with no Row 2 (expanded), '' when Row 2 lacks that part.
  const row2Text = (sec: HostNode, cls: string) => {
    const r2 = find(sec, byCls('fc-sb-ws-r2'))
    return r2 === null ? null : textContent(find(r2.node, byCls(cls))?.node ?? null)
  }
  const optNorm = (sec: HostNode, cls: string) => {
    const hit = find(sec, byCls(cls))
    return hit === null ? null : normText(hit.node)
  }
  const badgeOf = (badge: HostNode | undefined) => (badge ? [normText(badge), badge.props['data-tone'], find(badge, byCls('fc-mtx')) !== null] : null)
  function header(tree: unknown) {
    const sec = ws(tree)
    return {
      open: sec.props['data-open'],
      row1: findAll(get(sec, byCls('fc-sb-ws-r1')), () => true).filter(h => h.anc.length === 1).map(h => String(h.node.props['className'])),
      badge: badgeOf(find(get(sec, byCls('fc-sb-ws-head')), byCls('fc-sb-badge'))?.node),
      segs: findAll(sec, byCls('fc-sb-ws-seg')).map(h => h.node.props['data-tone']),
      frac: row2Text(sec, 'fc-sb-ws-frac'),
      note: row2Text(sec, 'fc-sb-ws-phase-note'),
      breakdown: row2Text(sec, 'fc-sb-ws-breakdown'),
      modes: findAll(sec, hasCls('fc-sb-mode')).map(h => [h.node.props['className'], h.node.props['data-mode']]),
      sweep: findAll(sec, n => /sweep/.test(String(n.props['className'] ?? ''))).length,
      sdot: findAll(sec, byCls('fc-sb-sdot')).length,
      attn: optNorm(sec, 'fc-sb-attn-sub'),
      count: find(sec, byCls('fc-sb-ws-count')) !== null,
    }
  }
  const rejected = [
    c({ id: 'i1', phase: 'implement', title: '[implement] glossary', pr: pr(171), at: 1 }),
    c({ id: 'v1', phase: 'verify-diff', verdict: 'reject', last_error: 'Code Check rejected #171: missing alias guard', title: '[verify-diff] glossary', pr: pr(171), parents: ['i1'], at: 2 }),
    c({ id: 'i2', phase: 'implement', status: 'running', title: '[implement] backend', pr: pr(172), at: 3 }),
  ]

  test('a collapsed rejected workstream: red badge, unit segments, planned tracks, breakdown, quiet mode and attention line', () => {
    const m = mountWith('refactor', rejected, [], { planned_units: 3 })
    const tree = toggle(m)
    expect(header(tree)).toEqual({
      open: 'false', row1: ['fc-sb-ico fc-sb-chev', 'fc-sb-ws-label', 'fc-sb-badge'], badge: ['Attention', 'bad', false],
      segs: ['bad', 'run', 'unspawned'], frac: '0/3 units', note: '', breakdown: '1 rejected · 1 building · 1 awaiting build',
      modes: [['fc-sb-mode fc-sb-mode--quiet', 'refactor']], sweep: 0, sdot: 0, attn: 'Code Check rejected #171: missing alias guard', count: false,
    })
    // The attention subtitle still expands the workstream.
    fire(find(tree, byCls('fc-sb-attn-sub')))
    expect(header(m.render()).open).toBe('true')
  })

  test('Summary Off: a rejected Code Check with only a worker summary or a partial headline still leads a clickable attention line', () => {
    const line = 'Code Check rejected #171: missing glossary alias guard'
    for (const extra of [{ summary: line }, { attention_summary: { headline: line } }]) {
      const m = mountWith('refactor', [rejected[0], c({ ...rejected[1], last_error: null, ...extra }), rejected[2]], [], { planned_units: 3 })
      const tree = toggle(m)
      const h = header(tree)
      expect([h.open, h.badge, h.sweep, h.attn]).toEqual(['false', ['Attention', 'bad', false], 0, line])
      expect(find(tree, byCls('fc-sb-attn-sub'))?.node.props['data-tone']).toBe('bad')
      fire(find(tree, byCls('fc-sb-attn-sub')))
      expect(header(m.render()).open).toBe('true')
    }
  })

  test('a running workstream scans in its badge with no sweep; expanding folds Row 2 and the badge away', () => {
    const m = mountWith('refactor', [rejected[2]], [], { planned_units: null })
    const tree = toggle(m)
    expect(header(tree)).toMatchObject({ open: 'false', badge: ['In progress', 'run', true], segs: ['run'], frac: '0/1 unit', breakdown: '1 building', sweep: 0, sdot: 0 })
    const scan = get(get(ws(tree), byCls('fc-sb-badge')), byCls('fc-mtx'))
    expect([scan.props['aria-hidden'], findAll(scan, n => n.type === 'i').length]).toEqual(['true', 9])
    expect(header(toggle(m))).toEqual({
      open: 'true', row1: ['fc-sb-ico fc-sb-chev', 'fc-sb-ws-label', 'fc-sb-mode fc-sb-mode--quiet'], badge: null, segs: [], frac: null, note: null, breakdown: null,
      modes: [['fc-sb-mode fc-sb-mode--quiet', 'refactor']], sweep: 0, sdot: 0, attn: null, count: false,
    })
  })

  test('unitless workstreams show framing copy; invalid planned_units degrade to no progress', () => {
    const define = c({ id: 'df', phase: 'define', title: '[define] x' })
    const defined = header(mountWith('feature', [define], [], { planned_units: '2' }).render())
    expect([defined.open, defined.badge, defined.segs, defined.frac, defined.note, defined.modes]).toEqual(['false', ['Waiting', 'wait', false], [], '', 'Define done · awaiting units', []])
    const planned = header(mountWith('feature', [define], [], { planned_units: 2 }).render())
    expect([planned.badge, planned.segs, planned.frac, planned.breakdown]).toEqual([['Waiting', 'wait', false], ['unspawned', 'unspawned'], '0/2 units', '2 awaiting build'])
    const running = header(toggle(mountWith('feature', [c({ ...define, status: 'running' })])))
    expect([running.badge, running.note, running.sweep]).toEqual([['In progress', 'run', true], 'Define running · no units yet', 0])
  })

  // The collapsed Row 1 badge and note of a workstream, collapsing it first when it renders open.
  function collapsedOf(kind: string, cards: unknown[], gates: unknown[] = [], meta: Record<string, unknown> = {}) {
    const m = mountWith(kind, cards, gates, meta)
    const first = header(m.render())
    const h = first.open === 'true' ? header(toggle(m)) : first
    return [h.badge, h.note, h.frac, h.breakdown]
  }

  test('the 5-state lifecycle: Needs you, amber Attention, amber and muted Waiting', () => {
    const ask = c({ id: 'q1', phase: 'implement', status: 'blocked', block_kind: 'needs_input', block_reason: 'Redis or Postgres?', title: '[implement] store', pr: pr(180), at: 1 })
    expect(collapsedOf('feature', [ask, rejected[2]])[0]).toEqual(['Needs you', 'warn', false])
    const inconclusive = [rejected[0], c({ id: 'b1', phase: 'verify-behavior', verdict: 'inconclusive', title: '[verify-behavior] glossary', pr: pr(171), parents: ['i1'], at: 2 })]
    expect(collapsedOf('feature', inconclusive)[0]).toEqual(['Attention', 'warn', false])
    const ci = [c({ id: 'w1', phase: 'implement', title: '[implement] waiting', pr: pr(88), at: 1 })]
    const pending = gate({ pr_number: 88, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_pending: 2 }) })
    expect(collapsedOf('feature', ci, [pending])[0]).toEqual(['Waiting', 'warn', false])
    const merged = [c({ id: 'm1', phase: 'implement', title: '[implement] one', pr: pr(90), at: 1 })]
    expect(collapsedOf('feature', merged, [], { planned_units: 3, merged_prs: [{ repo: 'acme/api', number: 90 }] }))
      .toEqual([['Waiting', 'wait', false], '', '1/3 units', '1 merged · 2 awaiting build'])
    expect(collapsedOf('feature', merged, [], { merged_prs: [{ repo: 'acme/api', number: 90 }] })[0]).toEqual(['Done', 'ok', false])
  })

  test('collapsed investigations: Done + Report ready, In progress + Investigation running, Done + No code changes', () => {
    const inv = (status: string) => [c({ id: 'iv', phase: 'define', status, title: '[define] cache miss spike' })]
    const meta = (reportExists: unknown) => ({ read_only: true, report_path: '/runs/x/investigation.md', report_exists: reportExists })
    expect(collapsedOf('investigate', inv('done'), [], meta(true)).slice(0, 2)).toEqual([['Done', 'ok', false], 'Report ready'])
    expect(collapsedOf('investigate', inv('running'), [], meta(false)).slice(0, 2)).toEqual([['In progress', 'run', true], 'Investigation running'])
    expect(collapsedOf('investigate', inv('done'), [], meta(false)).slice(0, 2)).toEqual([['Done', 'ok', false], 'No code changes'])
  })

  test('the idle Archive trigger stays in the header; host-token CSS reveals it on hover, focus, open confirm and touch', () => {
    const sec = ws(mountWith('feature', [c({ id: 'df', phase: 'define', title: '[define] x' })]).render())
    const archive = get(get(sec, byCls('fc-sb-ws-head')), byAttr('data-action', 'archive-ws'))
    expect([archive.props['aria-expanded'], archive.props['aria-label']]).toEqual(['false', 'Archive workstream'])
    const css = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')
    expect(css).toContain('.fc-sb-ws-head > .fc-sb-ws-archive[aria-expanded="false"] { width: 0; padding: 0; margin-left: -4px; opacity: 0; overflow: hidden;')
    expect(css).toContain('.fc-sb-ws:hover > .fc-sb-ws-head > .fc-sb-ws-archive, .fc-sb-ws:focus-within > .fc-sb-ws-head > .fc-sb-ws-archive { width: 22px;')
    expect(css).toMatch(/@media \(hover: none\) \{ \.fc-sb-ws-head > \.fc-sb-ws-archive\[aria-expanded="false"\] \{ width: 22px;/)
    expect(css).toMatch(/\.fc-sb-badge\[data-tone="run"\] \{[^}]*var\(--fc-sb-run\)[^}]*\}/)
    expect(css).toMatch(/prefers-reduced-motion: reduce\) \{[^@]*\.fc-sb \.fc-mtx > i \{ animation: none; opacity: 0\.85; \}/)
    expect(css.match(/\.fc-sb-ws[-\w]*[^{]*\{[^}]*ui-accent/g)).toBeNull()
  })

  test('collapsed Row 2 reserves the progress width; only the breakdown and phase note shrink and ellipsize', () => {
    const rule = (sel: string) => {
      const open = `\n${sel} {`
      const start = STYLES.indexOf(open)
      const end = start < 0 ? -1 : STYLES.indexOf('}', start + open.length)
      return end < 0 ? '' : STYLES.slice(start + open.length, end)
    }
    expect(rule('.fc-sb-ws-prog')).toContain('flex: none;')
    expect(rule('.fc-sb-ws-r2-right')).toContain('flex: 0 1 auto; min-width: 0; overflow: hidden;')
    expect(rule('.fc-sb-ws-breakdown')).toContain('flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;')
    expect(rule('.fc-sb-ws-breakdown')).toContain('white-space: nowrap;')
    expect(rule('.fc-sb-ws-phase-note')).toContain('flex: 1 1 auto; min-width: 0;')
    expect(rule('.fc-sb-mode')).toContain('flex: none;')
  })
})


describe('collapsed Done completion duration', () => {
  // The spec's golden parity vector: wall 1290s (21m 30s), active 1100s; cards alone 1231s (20m 31s).
  const GOLD = [
    c({ id: 'd', phase: 'define', title: '[define] x', created_at: 1796572669, completed_at: 1796572900, active_duration_seconds: 200 }),
    c({ id: 'b', phase: 'implement', title: '[implement] x', pr: pr(90), created_at: 1796573000, completed_at: 1796573700, active_duration_seconds: 900 }),
    c({ id: 'v', phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] x', pr: pr(90), parents: ['b'], created_at: 1796573710, completed_at: 1796573900, active_duration_seconds: null }),
  ]
  const land = (id: string, ts: string, o: Record<string, unknown> = {}) => ({ id, ts, workstream: T, decision: 'land_change', result: 'merged', ...o })
  const ROWS = [land('t1', '2026-12-06T16:19:19.989415Z'), land('t2', '2026-12-06T17:20:00Z', { is_superseded: true }), land('t3', '2026-12-06T17:20:00Z', { result: 'blocked' })]
  const MERGED = { merged_prs: [{ repo: 'acme/api', number: 90 }] }
  const FULL = { text: '21m 30s', title: 'Wall 21m 30s · Active 18m 20s' }
  const section = (tree: unknown) => get(tree, n => n.type === 'section', 'workstream')
  // The collapsed (or open) workstream's duration element and Row 2 right-slot order.
  function durationOf(m: Mounted) {
    const sec = section(m.render())
    const right = find(sec, byCls('fc-sb-ws-r2-right'))
    const dur = find(sec, byCls('fc-sb-ws-dur'))
    return {
      open: sec.props['data-open'],
      dur: dur ? { text: normText(dur.node), title: dur.node.props['title'], role: dur.node.props['data-role'] } : null,
      right: right ? findAll(right.node, () => true).filter(h => h.anc.length === 1).map(h => String(h.node.props['className'])) : null,
    }
  }
  function legacy(cards: unknown[], trail: QueryAnswer, meta: Record<string, unknown> = MERGED, kind = 'refactor'): Mounted {
    env.queryData = {
      cards: { data: { cards, workstreams: { [T]: { kind, max_retries: 3, merged_prs: [], mechanical_verifications: [], ...meta } } }, isLoading: false, isError: false },
      trail,
    }
    return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  }
  const trailOk = (decisions: unknown[]) => ({ data: { decisions }, isLoading: false, isError: false })
  function summary(row: Record<string, unknown>): Mounted {
    env.queryData = {
      workstreams: { data: { workstreams: [{ workstream: T, repo: 'acme/api', mode: 'refactor', state: 'completed', planned_units: 1, card_count: 3, running_count: 0, framing: { define: 'done', design: null }, units: [{ key: 'pr:acme/api#90', kind: 'pr', title: 'x', state: 'merged', badge: 'Merged', tone: 'ok', merged: true, is_complete: true }], ...row }], counts: {} }, isLoading: false, isError: false },
      'workstream-cards': () => ({ data: undefined, isLoading: true, isError: false }),
      trail: trailOk([]),
    }
    return mountPane({ storage: makeStorage({}), focused: 'sess_demo' })
  }

  test('legacy and summary paths render the identical duration last in Row 2, right of the quiet mode label', () => {
    const want = { open: 'false', dur: { ...FULL, role: 'ws-duration' }, right: ['fc-sb-mode fc-sb-mode--quiet', 'fc-sb-ws-dur'] }
    expect(durationOf(legacy(GOLD, trailOk(ROWS)))).toEqual(want)
    expect(durationOf(legacy(GOLD, trailOk([]), { ...MERGED, governing_trail: ROWS }))).toEqual(want)
    expect(durationOf(summary({ completion_wall_seconds: 1290, completion_active_seconds: 1100 }))).toEqual(want)
  })

  test('legacy rows: an empty trail counts cards only; an unknown trail (loading, failed or null governing_trail) hides it', () => {
    expect(durationOf(legacy(GOLD, trailOk([]))).dur).toEqual({ text: '20m 31s', title: 'Wall 20m 31s · Active 18m 20s', role: 'ws-duration' })
    expect(durationOf(legacy(GOLD, { data: undefined, isLoading: true, isError: false })).dur).toBeNull()
    expect(durationOf(legacy(GOLD, { data: undefined, isLoading: false, isError: true })).dur).toBeNull()
    expect(durationOf(legacy(GOLD, trailOk(ROWS), { ...MERGED, governing_trail: null })).dur).toBeNull()
    const noActive = GOLD.map(card => ({ ...card, active_duration_seconds: null }))
    expect(durationOf(legacy(noActive, trailOk(ROWS))).dur).toEqual({ text: '21m 30s', title: 'Wall 21m 30s', role: 'ws-duration' })
  })

  test('summary rows without valid completion keys omit the element cleanly (no dash, no empty span)', () => {
    for (const row of [{}, { completion_wall_seconds: null }, { completion_wall_seconds: -1 }, { completion_wall_seconds: '1290' }, { completion_wall_seconds: true }]) {
      const m = summary(row)
      expect(durationOf(m)).toEqual({ open: 'false', dur: null, right: ['fc-sb-mode fc-sb-mode--quiet'] })
      expect(textContent(get(section(m.render()), byCls('fc-sb-ws-r2')))).not.toContain('—')
    }
    expect(durationOf(summary({ completion_wall_seconds: 1290, completion_active_seconds: 'x' })).dur).toEqual({ text: '21m 30s', title: 'Wall 21m 30s', role: 'ws-duration' })
  })

  test('only collapsed Done workstreams show it: never while running, waiting or expanded', () => {
    const running = [...GOLD, c({ id: 'b2', phase: 'implement', status: 'running', title: '[implement] y', pr: pr(91), created_at: 1796573800 })]
    expect(durationOf(legacy(running, trailOk(ROWS))).dur).toBeNull()
    expect(durationOf(legacy(GOLD, trailOk(ROWS), { ...MERGED, planned_units: 3 })).dur).toBeNull()
    expect(durationOf(summary({ state: 'active', completion_wall_seconds: 1290, units: [] })).dur).toBeNull()
    const m = legacy(GOLD, trailOk(ROWS))
    fire(find(m.render(), byAttr('data-action', 'toggle-ws')))
    expect(durationOf(m)).toEqual({ open: 'true', dur: null, right: null })
  })

  test('a finished unitless investigation shows its duration next to the framing note', () => {
    const inv = [c({ id: 'iv', phase: 'define', title: '[define] spike', created_at: 1796572669, completed_at: 1796572711, active_duration_seconds: 40 })]
    const h = durationOf(legacy(inv, trailOk([]), { read_only: true, report_path: '/runs/x/investigation.md', report_exists: true }, 'investigate'))
    expect(h).toEqual({ open: 'false', dur: { text: '42s', title: 'Wall 42s · Active 40s', role: 'ws-duration' }, right: ['fc-sb-mode fc-sb-mode--quiet', 'fc-sb-ws-dur'] })
  })

  test('calm tabular styling that never hides or shrinks at narrow pane widths', () => {
    const css = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')
    const rule = (sel: string) => {
      const open = `\n${sel} {`
      const start = css.indexOf(open)
      const end = start < 0 ? -1 : css.indexOf('}', start + open.length)
      return end < 0 ? '' : css.slice(start + open.length, end)
    }
    expect(rule('.fc-sb-ws-dur')).toBe(' flex: none; font-family: var(--dt-font-mono); font-variant-numeric: tabular-nums; font-size: 10.5px; color: var(--ui-text-secondary); white-space: nowrap; ')
    expect(rule('.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur)')).toBe(' flex-shrink: 0; ')
    // No container / media rule ever hides, clips or shrinks it.
    expect(css.match(/[^{}]*fc-sb-ws-dur[^{]*\{[^}]*\}/g)?.map(r => r.trim())).toEqual([`.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur) {${rule('.fc-sb-ws-r2-right:has(> .fc-sb-ws-dur)')}}`, `.fc-sb-ws-dur {${rule('.fc-sb-ws-dur')}}`])
  })
})

describe('summary header pre-PR fallback name', () => {
  const W = 'acme-api-sidebar-framing-inline-l'
  const TOPIC = 'Sidebar framing inline ledger'
  const CARDS = [{ ...base, id: 'd', workstream: W, status: 'done', phase: 'define', title: `[define] ${TOPIC}`, local_target: { repo: 'acme/api' }, created_at: at(0) }]
  // Label text, `data-human-name`, toggle tooltip and section aria-label of the single workstream.
  function head(tree: unknown) {
    const sec = get(tree, n => n.type === 'section', 'workstream')
    const label = get(sec, byCls('fc-sb-ws-label'), 'label')
    const toggle = get(sec, byAttr('data-action', 'toggle-ws'), 'toggle')
    return { label: normText(label), human: label.props['data-human-name'], title: toggle.props['title'], aria: sec.props['aria-label'] }
  }
  function legacy(meta: Record<string, unknown> = {}): Mounted {
    env.queryData = { cards: { data: { cards: CARDS, workstreams: { [W]: { kind: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [], ...meta } } }, isLoading: false, isError: false }, trail: { data: { decisions: [] }, isLoading: false, isError: false } }
    return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  }
  function summary(row: Record<string, unknown>, detail: QueryResult = { data: undefined, isLoading: true, isError: false }): Mounted {
    env.queryData = {
      workstreams: { data: { workstreams: [{ workstream: W, repo: 'acme/api', mode: 'feature', state: 'completed', card_count: 1, running_count: 0, framing: { define: 'done', design: null }, units: [], ...row }], counts: {} }, isLoading: false, isError: false },
      'workstream-cards': () => detail,
      trail: { data: { decisions: [] }, isLoading: false, isError: false },
    }
    return mountPane({ storage: makeStorage({}), focused: 'sess_demo' })
  }
  const setOpen = (m: Mounted, open: boolean) => {
    if (get(m.render(), n => n.type === 'section', 'workstream').props['data-open'] !== String(open)) fire(find(m.render(), byAttr('data-action', 'toggle-ws')))
    return m.render()
  }

  test('collapsed, loading and failed-detail summary headers match the card-backed header exactly', () => {
    const want = { label: TOPIC, human: undefined, title: `${TOPIC} · ${W} · api`, aria: `${TOPIC} workstream, completed` }
    for (const open of [false, true]) expect(head(setOpen(legacy(), open))).toEqual(want)
    const row = { fallback_name: TOPIC }
    expect(head(setOpen(summary(row), false))).toEqual(want)
    expect(head(setOpen(summary(row), true))).toEqual(want)
    expect(head(setOpen(summary(row, { data: undefined, isLoading: false, isError: true }), true))).toEqual(want)
  })

  test('a served display_name wins over fallback_name and alone sets data-human-name', () => {
    const want = { label: 'Sidebar rewrite', human: 'true', title: `Sidebar rewrite · ${W} · api`, aria: 'Sidebar rewrite workstream, completed' }
    expect(head(setOpen(summary({ display_name: 'Sidebar rewrite', fallback_name: TOPIC }), false))).toEqual(want)
    expect(head(setOpen(legacy({ display_name: 'Sidebar rewrite' }), false))).toEqual(want)
  })

  test('omitted, null, non-string, blank or tainted fallback_name degrades to the slug label', () => {
    const slug = { label: 'sidebar-framing-inline-l', human: undefined, title: `${W} · api`, aria: 'sidebar-framing-inline-l workstream, completed' }
    for (const row of [{}, { fallback_name: null }, { fallback_name: 7 }, { fallback_name: '  ' }, { fallback_name: 'see holdout/x' }]) {
      expect(head(setOpen(summary(row), false))).toEqual(slug)
    }
  })
})

// --- Option A Inline Ledger (framing) and footer-less card rows ----------------------------------

describe('framing Inline Ledger', () => {
  const ledgerRows = (tree: unknown) => findAll(tree, byCls('fc-sb-lg-item')).map(h => [h.node.props['data-id'], normText(get(h.node, byCls('fc-sb-lg-name'))), normText(get(h.node, byCls('fc-sb-dur')))])
  const item = (tree: unknown, id: string) => get(tree, n => n.props['className'] === 'fc-sb-lg-item' && n.props['data-id'] === id, `ledger row ${id}`)
  const rowBtn = (tree: unknown, id: string) => get(item(tree, id), byAttr('data-action', 'toggle-card'))
  const kids = (n: HostNode): HostNode[] => [n.props['children']].flat(Infinity).filter((k): k is HostNode => typeof k === 'object' && k !== null && 'type' in k)

  test('Non-Arena framing is flat 1-line rows (newest first: Design, then Define) with no toggle or nested card rows', () => {
    const m = mountWith('feature', [
      c({ id: 'fd', phase: 'define', title: '[define] x', active_duration_seconds: 252, elapsed_seconds: 260 }),
      c({ id: 'fg', phase: 'design', status: 'running', title: '[design] x', at: 1, model: 'anthropic/claude-opus-4-6', active_duration_seconds: 154, elapsed_seconds: 161 }),
    ])
    const tree = m.render()
    expect(find(tree, byAttr('data-action', 'toggle-frame'))).toBeNull()
    expect(find(get(tree, byCls('fc-sb-frame')), byCls('fc-sb-card'))).toBeNull()
    expect(ledgerRows(tree)).toEqual([['fg', 'Design', '2m 34s'], ['fd', 'Define', '4m 12s']])
    expect(normText(get(item(tree, 'fg'), byCls('fc-sb-lg-model')))).toBe('claude-opus-4-6')
    expect(rowBtn(tree, 'fg').props['title']).toBe('Design · anthropic/claude-opus-4-6: running')
  })

  test('clicking a row toggles its Card Drawer underneath; Escape closes it', () => {
    const m = mountWith('feature', [c({ id: 'fd', phase: 'define', status: 'running', title: '[define] x' })])
    let tree = m.render()
    expect([rowBtn(tree, 'fd').props['aria-expanded'], find(item(tree, 'fd'), byCls('fc-sb-drawer'))]).toEqual(['false', null])
    fire(find(item(tree, 'fd'), byAttr('data-action', 'toggle-card')))
    tree = m.render()
    const drawer = get(item(tree, 'fd'), byCls('fc-sb-drawer'))
    expect([rowBtn(tree, 'fd').props['aria-expanded'], rowBtn(tree, 'fd').props['aria-controls'], drawer.props['id']]).toEqual(['true', 'fc-sb-card-fd', 'fc-sb-card-fd'])
    expect(findAll(drawer, n => n.type === 'dd').map(h => h.node.props['data-field'])).toEqual(expect.arrayContaining(['model', 'active', 'wall', 'card-id']))
    const ev = keydown(item(tree, 'fd'), 'Escape')
    tree = m.render()
    expect([ev.stopped, rowBtn(tree, 'fd').props['aria-expanded'], find(item(tree, 'fd'), byCls('fc-sb-drawer'))]).toEqual([true, 'false', null])
  })

  test('needs_input renders one inline callout with Reply in chat above the ledger', () => {
    const m = mountWith('feature', [c({ id: 'fq', phase: 'define', status: 'blocked', block_kind: 'needs_input', block_reason: 'Keep dead-letter rows 7d or 30d?', title: '[define] q' })])
    const frame = get(m.render(), byCls('fc-sb-frame'))
    const co = findAll(frame, hasCls('fc-sb-callout'))
    expect(co.length).toBe(1)
    expect(normText(get(must(co[0]).node, byAttr('data-action', 'reply-in-chat')))).toBe('Reply in chat')
    expect(get(item(frame, 'fq'), byAttr('data-action', 'toggle-card')).props['data-tone']).toBe('warn')
  })

  test('done framing above its Delivery Units stays flat inline: ledger rows directly in the frame, no fold toggle', () => {
    const m = mountWith('feature', [
      c({ id: 'fd', phase: 'define', title: '[define] x' }),
      c({ id: 'fg', phase: 'design', title: '[design] x', at: 1 }),
      c({ id: 'fi', phase: 'implement', title: '[implement] x', pr: pr(5), parents: ['fd'], at: 2 }),
    ])
    const tree = m.render()
    const frame = get(tree, byCls('fc-sb-frame'))
    expect([find(tree, byAttr('data-action', 'toggle-frame')), find(frame, byCls('fc-sb-frame-body')), frame.props['data-open']]).toEqual([null, null, undefined])
    expect(kids(frame).map(k => k.props['className'])).toEqual(['fc-sb-ledger'])
    expect(ledgerRows(frame).map(r => [r[0], r[1], get(item(frame, String(r[0])), byAttr('data-action', 'toggle-card')).props['data-tone']])).toEqual([['fg', 'Design', 'ok'], ['fd', 'Define', 'ok']])
    expect(find(tree, byCls('fc-sb-unit'))).not.toBeNull()
  })

  test('an Arena-only frame above Delivery Units renders its Arena ledger inline; loose shared cards stay outside', () => {
    const m = mountWith('feature', [
      c({ id: 'fa', phase: 'other', title: 'a', arena_id: 'ar_1', arena_role: 'candidate' }),
      c({ id: 'fx', phase: 'other', title: 'Loose x' }),
      c({ id: 'fi', phase: 'implement', title: '[implement] x', pr: pr(5), at: 2 }),
    ])
    const tree = m.render()
    const frame = get(tree, byCls('fc-sb-frame'))
    expect(find(tree, byAttr('data-action', 'toggle-frame'))).toBeNull()
    expect(kids(frame).map(k => k.props['className'])).toEqual(['fc-sb-ledger fc-sb-arena-ledger'])
    expect(findAll(frame, byCls('fc-sb-card'))).toEqual([])
    expect(findAll(tree, byCls('fc-sb-card')).map(h => h.node.props['data-id'])).toContain('fx')
  })

  test('the retired framing fold leaves no styles behind', () => {
    expect(['.fc-sb-frame-fold', '.fc-sb-frame-steps', '.fc-sb-frame-body'].filter(s => STYLES.includes(s))).toEqual([])
  })

  test('the ledger status pill has its own class, leaving the scope-filter .fc-sb-pill rule unique', () => {
    expect([STYLES.match(/\.fc-sb-pill \{/g)?.length, STYLES.includes('.fc-sb-lpill[data-tone="bad"]')]).toEqual([1, true])
  })

  test('framing styles: narrow-rail model hiding and no outer frame running cue', () => {
    expect(STYLES).toMatch(/@container fc-sb \(max-width: 275px\) \{\s*\.fc-sb-lg-model \{ display: none; \}/)
    expect(STYLES).not.toContain('.fc-sb-frame[data-running')
    expect(STYLES).toContain('.fc-sb-lg-item[data-role="judge"] { border-top: 1px dashed')
  })
})

describe('card rows without footer actions', () => {
  const topTail = (art: HostNode) => {
    const kids = get(art, byCls('fc-sb-card-top')).props['children']
    const list = (Array.isArray(kids) ? kids : [kids]).flat(2).filter(Boolean) as HostNode[]
    return list.at(-1)?.props['data-action'] ?? null
  }

  test('a row with no Publish, PR link or Reply in chat has no footer: its keyboard chevron ends the top row', () => {
    const m = mountWith('feature', [c({ id: 'ci', phase: 'implement', title: '[implement] x', pr: pr(7) }), c({ id: 'cd', phase: 'verify-diff', status: 'running', title: '[verify:diff] r', pr: pr(7), parents: ['ci'], at: 1 })])
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#7', 'code')
    const rows = findAll(get(unitByKey(tree, 'pr:acme/api#7'), byCls('fc-sb-detail')), n => n.type === 'article')
    expect(rows.length).toBeGreaterThan(0)
    for (const r of rows) {
      expect(find(r.node, byCls('fc-sb-card-foot'))).toBeNull()
      expect(topTail(r.node)).toBe('toggle-card')
      expect(String(get(r.node, byAttr('data-action', 'toggle-card')).props['aria-label'])).toStartWith('Show details for ')
    }
  })

  test('a row with a PR link keeps its footer, chevron last', () => {
    const m = mountWith('feature', [c({ id: 'pi', phase: 'implement', title: '[implement] x', pr: pr(8), change: { forge: 'github', change_id: 8, url: pr(8).url } }), c({ id: 'pd', phase: 'verify-diff', verdict: 'reject', title: '[verify:diff] r', pr: pr(8), parents: ['pi'], at: 1 }), c({ id: 'pi2', phase: 'implement', status: 'running', title: '[implement] y', pr: pr(8), parents: ['pd'], at: 2 })])
    const tree = expandDisclosures(m, selectStage(m, m.render(), 'pr:acme/api#8', 'history'), { cards: true })
    const art = get(tree, n => n.type === 'article' && n.props['data-id'] === 'pi')
    const foot = get(art, byCls('fc-sb-card-foot'))
    const kids = (foot.props['children'] as HostNode[]).filter(Boolean)
    expect([kids.some(k => k.props['data-action'] === 'open-change'), kids.at(-1)?.props['data-action'], topTail(art)]).toEqual([true, 'toggle-card', null])
  })
})

describe('Raster Scan running cue styles', () => {
  const css = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')

  test('a host-token 9.2px 3x3 grid whose dots step down to a quiet floor over 1.62s', () => {
    expect(css).toContain('--fc-mtx-dim: 0.24;')
    expect(css).toContain('.fc-mtx { display: inline-grid; grid-template-columns: repeat(3, 2.2px); grid-template-rows: repeat(3, 2.2px); gap: 1.3px; width: 9.2px; height: 9.2px; flex: none; color: var(--fc-tone, var(--fc-sb-run)); }')
    expect(css).toContain('.fc-mtx > i { display: block; width: 2.2px; height: 2.2px; border-radius: 0.65px; background: currentColor; animation: fc-mtx-scan 1.62s ease-out infinite; }')
    expect(css).toContain('@keyframes fc-mtx-scan { 0% { opacity: 1; } 24% { opacity: 0.5; } 46%, 100% { opacity: var(--fc-mtx-dim, 0.24); } }')
  })

  test('the dots light in serpentine order 1 2 3 6 5 4 7 8 9, 0.14s apart', () => {
    const delays = [...css.matchAll(/\.fc-mtx > i:nth-child\((\d)\) \{ animation-delay: ([\d.]+)s; \}/g)].map(m => [Number(m[1]), Number(m[2])])
    const order = [...delays].sort((a, b) => (a[1] ?? 0) - (b[1] ?? 0)).map(d => d[0])
    expect(order).toEqual([1, 2, 3, 6, 5, 4, 7, 8, 9])
    expect(delays.map(d => Math.round((d[1] ?? 0) * 100)).sort((a, b) => a - b)).toEqual([0, 14, 28, 42, 56, 70, 84, 98, 112])
  })

  test('reduced motion holds all nine dots steady; no sweep or breathing cue survives', () => {
    expect(css).toMatch(/@media \(prefers-reduced-motion: reduce\) \{[^@]*\.fc-sb \.fc-mtx > i \{ animation: none; opacity: 0\.85; \}/)
    expect(STYLES.match(/fc-vf-sweep|fc-sb-ws-sweep|fc-sb-sweep|fc-sb-breath/g)).toBeNull()
    expect(css).toContain('.fc-sb-dot[data-status="running"][data-calm="true"] { animation: none; border: 0; background: var(--fc-sb-run); box-shadow: none; }')
    // Non-phase controls keep their own motion.
    for (const kf of ['@keyframes fc-sb-rot', '@keyframes fc-sb-slide', '@keyframes fc-sb-pulse', '@keyframes fc-spin']) expect(css).toContain(kf)
  })
})
