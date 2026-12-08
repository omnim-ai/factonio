// Rendered sidebar spine layout (decision d_a7151adfb67f): stage detail strips hold only current-round
// cards, disclosure ids stay unique and injective, private-barrier strings and raw ids never
// render, unresolved panel consensus never reads passed, a running unit keeps one calm Raster Scan node,
// merged (post-rebase) units keep their verified checks, a pre-PR next unit stays its own unit,
// and display copy says Build / Code Check / Behavior Check. Pure derivations live in pure/*.test.ts.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted } from './harness'
import {
  DISCLOSURES, byAttr, byCls, env, expandDisclosures, find, findAll, fire, get, isCardNode, makeStorage, mountPane,
  must, normText, openDrawer, selectStage, text, unitByKey, unitNode,
} from './harness'

type Card = Record<string, unknown>
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const at = (s: number) => 1_800_000_000 + s
const c = (o: Card & { at?: number }): Card => ({ ...base, created_at: at(o.at ?? 0), ...o })
const pr = (n: number, repo = 'acme/api') => ({ repo, number: n, url: `https://github.com/${repo}/pull/${n}` })

function mount(cards: Card[], decisions: unknown[] = [], meta: Record<string, unknown> = {}): Mounted {
  const ids = [...new Set(cards.map(x => String(x['workstream'])))]
  const workstreams = Object.keys(meta).length > 0 ? Object.fromEntries(ids.map(t => [t, meta])) : undefined
  env.queryData = {
    cards: { data: workstreams ? { cards, workstreams } : { cards }, isLoading: false, isError: false },
    trail: { data: { decisions }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const prop = (n: HostNode, k: string): unknown => n.props[k]
const classes = (n: HostNode): string[] => String(n.props['className'] ?? '').split(' ')
const hasClass = (name: string) => (n: HostNode) => classes(n).includes(name)
const optText = (tree: unknown, pred: (n: HostNode) => boolean): string | null => {
  const hit = find(tree, pred)
  return hit === null ? null : normText(hit.node)
}

function unitsOf(tree: unknown) {
  return findAll(tree, byCls('fc-sb-unit')).map(u => ({
    key: prop(u.node, 'data-unit'),
    state: prop(u.node, 'data-state'),
    open: prop(u.node, 'data-open'),
    flow: find(u.node, byCls('fc-vf'))?.node.props['aria-label'] ?? null,
    stage: find(u.node, byCls('fc-sb-detail'))?.node.props['data-stage'] ?? null,
    cards: findAll(u.node, isCardNode).map(a => String(a.node.props['data-id'])),
  }))
}

function sectionsOf(tree: unknown) {
  return findAll(tree, n => n.type === 'section').map(h => ({
    node: h.node,
    workstream: String(prop(h.node, 'data-workstream')),
    state: prop(h.node, 'data-state'),
    expanded: find(h.node, byAttr('data-action', 'toggle-ws'))?.node.props['aria-expanded'],
  }))
}

function propStrings(props: Record<string, unknown>, out: string[]): void {
  for (const [k, v] of Object.entries(props)) {
    if (k === 'children') strings(v, out)
    else if (typeof v === 'string' || typeof v === 'number') out.push(`${k}=${String(v)}`)
  }
}

/** Every string a DOM serializer would emit: text nodes and `name=value` attributes. */
function strings(node: unknown, out: string[] = []): string[] {
  if (Array.isArray(node)) for (const n of node) strings(n, out)
  else if (typeof node === 'object' && node !== null) propStrings((node as HostNode).props, out)
  else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
  return out
}

const stringIds = (tree: unknown): string[] => findAll(tree, n => typeof n.props['id'] === 'string').map(h => String(h.node.props['id']))
const countOf = (xs: readonly string[], x: string) => xs.filter(y => y === x).length
const isPressedControl = (n: HostNode) => (n.props['aria-expanded'] === 'true' || n.props['aria-pressed'] === 'true') && Boolean(n.props['aria-controls'])

/** Open a detail strip on every unit so each unit's strip id is in the tree too. */
function openEveryUnit(m: Mounted, tree: unknown, stage = 'build'): unknown {
  const n = findAll(tree, byCls('fc-sb-unit')).length
  for (let i = 0; i < n; i++) tree = selectStage(m, tree, i, stage)
  return tree
}

describe('stage detail strips', () => {
  test('hold only current-round cards; earlier rounds live in round history', () => {
    const T = 'acme-api-spot'
    const p = pr(7)
    const m = mount([
      c({ id: 'i1', workstream: T, phase: 'implement', status: 'done', title: '[implement] i1', pr: p, at: 1 }),
      c({ id: 'd1', workstream: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] d1', pr: p, parents: ['i1'], at: 2 }),
      c({ id: 'b1', workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] b1', pr: p, parents: ['i1'], at: 3 }),
      c({ id: 'i2', workstream: T, phase: 'implement', status: 'running', title: '[implement] i2', pr: p, at: 4 }),
    ])
    let tree = m.render()
    const first = must(unitsOf(tree)[0])
    // A running unit stays calm: no detail strip opens by itself.
    expect(first.stage).toBeNull()
    expect(String(first.flow)).toContain('Build Running; Mechanical Verification Queued; Code Check Queued; Behavior Check Queued')
    const seen = new Set<string>()
    const stages: Record<string, unknown> = {}
    for (const s of ['build', 'code', 'behavior', 'gate']) {
      tree = selectStage(m, tree, 0, s)
      const u = must(unitsOf(tree)[0])
      for (const id of u.cards) seen.add(id)
      stages[s] = [u.stage, u.cards]
    }
    expect(stages).toEqual({ build: ['build', ['i2']], code: ['code', []], behavior: ['behavior', []], gate: ['gate', []] })
    tree = expandDisclosures(m, selectStage(m, tree, 0, 'history'))
    const unit = get(tree, byCls('fc-sb-unit'))
    const history = findAll(unit, byCls('fc-sb-rgroup')).map(g => [normText(get(g.node, n => n.type === 'h4')), findAll(g.node, isCardNode).map(r => String(r.node.props['data-id']))] as const)
    expect(history).toEqual([['Round 1', ['b1', 'd1', 'i1']]])
    for (const [, ids] of history) for (const id of ids) seen.add(id)
    expect([...seen].sort()).toEqual(['b1', 'd1', 'i1', 'i2'])
  })
})

describe('newest-first round history and stage cards', () => {
  test('round history lists the newest round first and the newest card first; labels, current marker and pipeline ARIA keep the chronology', () => {
    const T = 'acme-api-rounds'
    const p = pr(7)
    const m = mount([
      c({ id: 'i1', workstream: T, phase: 'implement', status: 'done', title: '[implement] i1', pr: p, at: 1 }),
      c({ id: 'd1', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify-diff] d1', pr: p, parents: ['i1'], at: 2 }),
      c({ id: 'b1', workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] b1', pr: p, parents: ['i1'], at: 3 }),
      c({ id: 'i2', workstream: T, phase: 'implement', status: 'done', title: '[implement] i2', pr: p, at: 4 }),
      c({ id: 'd2', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify-diff] d2', pr: p, parents: ['i2'], at: 5 }),
      c({ id: 'i3', workstream: T, phase: 'implement', status: 'done', title: '[implement] i3', pr: p, at: 6 }),
      c({ id: 'd3a', workstream: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] d3a', pr: p, parents: ['i3'], at: 7 }),
      c({ id: 'd3b', workstream: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] d3b', pr: p, parents: ['i3'], at: 8 }),
    ])
    let tree = selectStage(m, m.render(), 0, 'code')
    expect(must(unitsOf(tree)[0]).cards).toEqual(['d3b', 'd3a'])
    expect(String(must(unitsOf(tree)[0]).flow)).toContain('Retry 2')
    tree = expandDisclosures(m, selectStage(m, tree, 0, 'history'))
    const unit = get(tree, byCls('fc-sb-unit'))
    const history = findAll(unit, byCls('fc-sb-rgroup')).map(g => [prop(g.node, 'data-round'), normText(get(g.node, n => n.type === 'h4')), findAll(g.node, isCardNode).map(r => String(r.node.props['data-id']))])
    expect(history).toEqual([['1', 'Retry 1', ['d2', 'i2']], ['0', 'Round 1', ['b1', 'd1', 'i1']]])
    expect(normText(get(unit, byAttr('data-action', 'toggle-history')))).toBe('Round history · 2 retries')
  })
})

describe('disclosure ids', () => {
  test('are unique across initiatives and every pressed control names one id in its own section', () => {
    const p = pr(7)
    const ws = (T: string) => [
      c({ id: `${T}-i`, workstream: T, phase: 'implement', status: 'done', title: '[implement] i', pr: p, at: 1 }),
      c({ id: `${T}-d`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', pr: p, parents: [`${T}-i`], at: 2 }),
      c({ id: `${T}-b`, workstream: T, phase: 'verify-blackbox', status: 'running', title: '[verify-blackbox] b', pr: p, parents: [`${T}-i`], at: 3 }),
      c({ id: `${T}-l`, workstream: T, phase: 'implement', status: 'running', title: '[implement] l', local_target: { branch: 'feat/x' }, at: 4 }),
      c({ id: `${T}-ld`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] ld', parents: [`${T}-l`], at: 5 }),
    ]
    const m = mount([...ws('acme-api-one'), ...ws('acme-api-two')])
    const tree = openEveryUnit(m, expandDisclosures(m, m.render()))
    const ids = stringIds(tree)
    expect(ids.filter((id, i) => ids.indexOf(id) !== i)).toEqual([])
    const controls = sectionsOf(tree).flatMap(s => {
      const own = stringIds(s.node)
      return findAll(s.node, isPressedControl).map(h => {
        const id = String(h.node.props['aria-controls'])
        return [id, countOf(own, id), countOf(ids, id)]
      })
    })
    expect(controls.length).toBeGreaterThan(0)
    for (const [id, inSection, global] of controls) expect([id, inSection, global]).toEqual([id, 1, 1])
    expect(findAll(tree, byAttr('data-action', 'toggle-unit')).length).toBe(4)
    expect(findAll(tree, byCls('fc-sb-detail')).length).toBe(4)
  })

  test('stay injective for lossy-looking branch and workstream tuples', () => {
    const unitCards = (T: string, branch: string, n: number) => [
      c({ id: `inj${n}-l`, workstream: T, phase: 'implement', status: 'running', title: '[implement] l', local_target: { branch }, at: 2 * n }),
      c({ id: `inj${n}-d`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', parents: [`inj${n}-l`], at: 2 * n + 1 }),
    ]
    const framed = (T: string, n: number) => [c({ id: `inj${n}-def`, workstream: T, phase: 'define', status: 'done', title: '[define] Scope', at: 2 * n }), ...unitCards(T, 'feat/f', n + 50)]
    const units = [
      ['acme-same', 'feat/a'], ['acme-same', 'feat_a'], ['acme-same', 'feat-a'],
      ['acme-uni', 'feat/ü'], ['acme-uni', 'feat/é'], ['acme-uni', 'feat/😀'], ['acme-uni', 'feat/_fc_'],
      ['w', 'a-local:b'], ['w-local_a', 'b'],
    ] as const
    const cards = [...units.flatMap(([T, b], i) => unitCards(T, b, i + 1)), ...framed('fr.x', 20), ...framed('fr_x', 21), ...framed('fr-x', 22)]
    const m = mount(cards)
    const tree = openEveryUnit(m, expandDisclosures(m, m.render()))
    const ids = stringIds(tree)
    const buttons = findAll(tree, n => typeof n.props['aria-controls'] === 'string').map(h => h.node)
    expect([...new Set(ids.filter((id, i) => ids.indexOf(id) !== i))]).toEqual([])
    expect(findAll(tree, byAttr('data-action', 'toggle-unit')).length).toBe(12)
    expect(findAll(tree, byCls('fc-sb-detail')).length).toBe(12)
    expect([findAll(tree, byAttr('data-action', 'toggle-frame')).length, findAll(tree, byCls('fc-sb-lg-item')).length]).toEqual([0, 3])
    expect(buttons.filter(b => DISCLOSURES.includes(String(b.props['data-action'])) && b.props['aria-expanded'] === 'false')).toEqual([])
    const controls = buttons.filter(isPressedControl).map(b => String(b.props['aria-controls']))
    expect(controls.length).toBeGreaterThanOrEqual(12 + 12)
    for (const id of controls) expect([id, countOf(ids, id)]).toEqual([id, 1])
    expect(ids.filter(id => !/^[A-Za-z0-9_-]+$/.test(id))).toEqual([])
  })
})

describe('private barrier', () => {
  test('holdout strings never render in cards, callouts or drawers', () => {
    const T = 'acme-api-privacy'
    const m = mount([
      c({ id: 't_leak', workstream: T, phase: 'implement', status: 'blocked', block_kind: 'needs_input', title: '[implement] Port HOLDOUT/scenario-3 fixtures', block_reason: 'Should I read holdout/s3.md?', summary: 'Summary cites holdout/s3.md', last_error: 'Traceback: holdout/s3.md missing', local_target: { branch: 'feat/holdout-s3' }, verdict: 'holdout', last_outcome: 'holdout', at: 1 }),
      c({ id: 't_rej', workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] holdout run', summary: 'Failed holdout scenario 2', parents: ['t_leak'], at: 2 }),
      c({ id: 't_clean', workstream: T, phase: 'implement', status: 'blocked', block_kind: 'needs_input', title: '[implement] Clean title', block_reason: 'Clean question?', summary: 'Clean summary', at: 3 }),
    ], [
      { id: 'dl1', workstream: T, card_id: 't_rej', decision: 'verify_blackbox', phase: 'verify', result: 'reject', why: 'All 4 holdout checks failed', ts: '2026-11-29T23:00:00Z', evidence: {} },
      { id: 'dl2', workstream: T, card_id: 't_rej', decision: 'holdout_probe', phase: 'holdout', result: 'holdout', why: 'Clean why', ts: '2026-11-29T23:01:00Z', evidence: {} },
      { id: 'dl3', workstream: T, card_id: 't_clean', decision: 'verify_diff', phase: 'verify', result: 'pass', why: 'Clean why', ts: '2026-11-29T23:02:00Z', evidence: {} },
    ])
    const leaks = (t: unknown) => strings(t).filter(s => /holdout/i.test(s))
    let tree = m.render()
    expect(leaks(tree)).toEqual([])
    tree = expandDisclosures(m, tree, { cards: true })
    const art = (id: string) => get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`)
    const texts = (node: HostNode, cls: string) => findAll(node, byCls(cls)).map(h => normText(h.node))
    // One detail strip per unit: open each card's drawer and read it before revealing the next.
    const read = (id: string) => {
      const a = art(id)
      const h4 = get(a, n => n.type === 'h4')
      return {
        title: normText(h4), attr: h4.props['title'], callouts: texts(a, 'fc-sb-callout'),
        summary: optText(a, byAttr('data-field', 'summary')), why: texts(a, 'fc-sb-trail-why'), decisions: texts(a, 'fc-sb-trail-title'),
        drawer: find(a, n => n.type === 'dl') !== null,
      }
    }
    const seen = new Map<string, ReturnType<typeof read>>()
    for (const id of ['t_leak', 't_rej', 't_clean']) {
      tree = openDrawer(m, tree, id)
      expect([id, leaks(tree)]).toEqual([id, []])
      seen.set(id, read(id))
    }
    const leak = must(seen.get('t_leak'))
    const rej = must(seen.get('t_rej'))
    const clean = must(seen.get('t_clean'))
    expect([leak.drawer, rej.drawer, clean.drawer]).toEqual([true, true, true])
    expect(leak).toMatchObject({ title: 'build', attr: 'build', callouts: ['Needs reply Blocked', 'Error Details withheld'], summary: 'Details withheld' })
    expect(rej).toMatchObject({ title: 'behavior check', callouts: ['Rejected Details withheld'] })
    expect([...rej.why].sort()).toEqual(['Clean why'])
    expect(rej.decisions).toContain('Details withheld')
    expect(clean).toMatchObject({ title: 'Clean title', attr: '[implement] Clean title', callouts: ['Needs reply Clean question?'], summary: 'Clean summary', why: ['Clean why'] })
  })

  test('no raw t_* / vp_* / ar_* ids outside an open card drawer', () => {
    const T = 'acme-api-ids'
    const p = pr(41)
    const arena = { arena_id: 'ar_5c0ffee1', arena_target: 'design' }
    const m = mount([
      c({ id: 't_def01', workstream: T, phase: 'define', status: 'done', title: '[define] Scope', at: 1 }),
      c({ id: 't_arc01', workstream: T, phase: 'design', status: 'done', title: '[design] Candidate', ...arena, arena_role: 'candidate', arena_slot: 'c1-anthropic', arena_vendor: 'anthropic', at: 2 }),
      c({ id: 't_arc02', workstream: T, phase: 'design', status: 'done', title: '[design] Candidate', ...arena, arena_role: 'candidate', arena_slot: 'c2-openai', arena_vendor: 'openai', at: 3 }),
      c({ id: 't_arj01', workstream: T, phase: 'design', status: 'running', title: '[design] Judge', ...arena, arena_role: 'judge', arena_vendor: 'google', at: 4 }),
      c({ id: 't_imp01', workstream: T, phase: 'implement', status: 'done', title: '[implement] Feature', pr: p, parents: ['t_def01'], at: 5 }),
      c({ id: 't_vpa01', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'reject', panel_id: 'vp_9d1e2f', panel_vendor: 'google', title: '[verify-diff] lane google', summary: 'Drops an index', pr: p, parents: ['t_imp01'], at: 6 }),
      c({ id: 't_vpb01', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_9d1e2f', panel_vendor: 'openai', title: '[verify-diff] lane openai', pr: p, parents: ['t_imp01'], at: 7 }),
    ])
    const ID = /\b(?:vp|ar|t)_[a-z0-9_]+\b/gi
    const isDrawer = hasClass('fc-sb-drawer')
    // Visible text (textContent) plus hover / assistive labels, skipping open card drawers.
    const visible = (node: unknown, out: string[] = []): string[] => {
      if (Array.isArray(node)) for (const n of node) visible(n, out)
      else if (typeof node === 'object' && node !== null) visibleNode(node as HostNode, out)
      else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
      return out
    }
    const visibleNode = (n: HostNode, out: string[]) => {
      if (isDrawer(n)) return
      for (const k of ['title', 'aria-label']) if (typeof n.props[k] === 'string') out.push(String(n.props[k]))
      visible(n.props['children'], out)
    }
    const leaks = (tree: unknown) => [...new Set(visible(tree).join(' ').match(ID) ?? [])]
    let tree = expandDisclosures(m, m.render())
    for (let i = 0; i < 20; i++) {
      const h = find(tree, n => n.props['data-action'] === 'toggle-strip' && n.props['aria-expanded'] === 'false')
      if (h === null) break
      fire(h)
      tree = m.render()
    }
    // The arena renders as its Inline Ledger card (never a folded strip); every other strip is open.
    expect(find(tree, hasClass('fc-sb-arena-ledger'))).not.toBeNull()
    const strips = findAll(tree, byAttr('data-action', 'toggle-strip')).map(h => h.node.props['aria-expanded'])
    expect(strips.filter(s => s !== 'true')).toEqual([])
    expect(findAll(tree, isDrawer).length).toBe(0)
    expect(leaks(tree)).toEqual([])
    for (const id of ['t_vpa01', 't_arc01']) tree = openDrawer(m, tree, id)
    const drawerText = findAll(tree, isDrawer).map(d => text(d.node)).join(' ')
    const inDrawer = new Set(drawerText.match(ID) ?? [])
    for (const want of ['t_vpa01', 't_arc01', 'vp_9d1e2f', 'ar_5c0ffee1']) expect([want, inDrawer.has(want)]).toEqual([want, true])
    expect(leaks(tree)).toEqual([])
  })
})

// --- verification panels on the rendered unit ------------------------------------------------------

const lt = { repo: 'acme/api', branch: 'feat/panel', head_sha: 'b'.repeat(40) }
const unitWs = (T: string, kind: string) => {
  const tgt = kind === 'pr' ? { pr: pr(31) } : { local_target: lt }
  const lane = (s: string, vendor: string, n: number) => c({ id: `${T}-${s}`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: `vp_${kind}31`, panel_vendor: vendor, title: `[verify-diff] ${s}`, ...tgt, parents: [`${T}-i`], at: n })
  return [c({ id: `${T}-i`, workstream: T, phase: 'implement', status: 'done', title: '[implement] unit', ...tgt, at: 1 }), lane('a', 'anthropic', 2), lane('b', 'openai', 3)]
}
const consensus = (T: string, panel: string, lanes: string[], result: string, id = `pc-${T}`) =>
  ({ id, workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result, why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: panel, lanes } })
const rec = (T: string, kind: string, result: string) => consensus(T, `vp_${kind}31`, [`${T}-a`, `${T}-b`], result)

function gitOf(node: HostNode | undefined): unknown[] | null {
  const g = node === undefined ? null : find(node, byCls('fc-sb-git'))
  return g === null ? null : [g.node.props['data-git'], g.node.props['data-tone']]
}

function readUnitHead(sec: HostNode) {
  const head = find(sec, byCls('fc-sb-unit-head'))
  if (head === null) return null
  const badge = get(head.node, byCls('fc-sb-badge'))
  const unit = unitsOf(sec)[0]
  return {
    expanded: head.node.props['aria-expanded'], badge: normText(badge), badgeTone: badge.props['data-tone'], git: gitOf(head.node),
    state: get(sec, byCls('fc-sb-unit')).props['data-state'], flow: unit?.flow ?? null, stage: unit?.stage ?? null,
    marks: findAll(sec, byCls('fc-vf-mark')).map(h => [normText(h.node), h.node.props['data-tone']]),
  }
}

const readWs = (tree: unknown) => sectionsOf(tree).map(s => ({ workstream: s.workstream, wsState: s.state, wsExpanded: s.expanded, unit: readUnitHead(s.node) }))

/** Open only collapsed workstreams, so unit default (auto-collapse) state stays observable. */
function openWs(m: Mounted, tree: unknown): unknown {
  for (let i = 0; i < 20; i++) {
    const h = find(tree, n => n.props['data-action'] === 'toggle-ws' && n.props['aria-expanded'] === 'false')
    if (h === null) break
    fire(h)
    tree = m.render()
  }
  return tree
}

/** Select the Code stage on every open unit and read its panel strip (or flat inline footer). */
function panelsOf(m: Mounted, tree: unknown) {
  const n = findAll(tree, byCls('fc-sb-unit')).length
  for (let i = 0; i < n; i++) if (unitNode(tree, i)?.node.props['data-open'] === 'true') tree = selectStage(m, tree, i, 'code')
  return Object.fromEntries(sectionsOf(tree).map(s => [s.workstream, {
    panelStrip: find(s.node, x => classes(x).some(k => k === 'fc-sb-panel' || k === 'fc-sb-panel-foot')) !== null,
    panelIds: findAll(s.node, x => typeof x.props['data-panel'] === 'string').map(h => h.node.props['data-panel']),
  }]))
}

function mountPanelCase(name: string, rows: (T: string, k: string) => unknown[]) {
  const prT = `acme-api-pr-${name}`
  const locT = `acme-api-local-${name}`
  const m = mount([...unitWs(prT, 'pr'), ...unitWs(locT, 'local')], [...rows(prT, 'pr'), ...rows(locT, 'local')])
  const initial = readWs(m.render())
  const opened = readWs(openWs(m, m.render()))
  return { m, initial, opened, panels: panelsOf(m, m.render()) }
}

describe('panel consensus on the rendered unit', () => {
  test('flow reports a panel pass only with recorded consensus', () => {
    const T = 'acme-api-panel'
    const p = pr(12)
    const cards = [
      c({ id: 'pi', workstream: T, phase: 'implement', status: 'done', title: '[implement] pi', pr: p, at: 1 }),
      c({ id: 'pa', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_r', panel_vendor: 'anthropic', title: '[verify-diff] pa', pr: p, parents: ['pi'], at: 2 }),
      c({ id: 'pb', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', panel_id: 'vp_r', panel_vendor: 'openai', title: '[verify-diff] pb', pr: p, parents: ['pi'], at: 3 }),
    ]
    const flowLabel = (m: Mounted) => unitsOf(expandDisclosures(m, m.render())).map(u => u.flow).join(' | ')
    const unrecorded = flowLabel(mount(cards))
    expect(unrecorded).toContain('Code Check Queued')
    expect(unrecorded).not.toContain('Code Check Passed')
    expect(flowLabel(mount(cards, [{ ...consensus(T, 'vp_r', ['pa', 'pb'], 'pass', 'pc1'), why: 'Unanimous' }]))).toContain('Code Check Passed')
  })

  test('an unresolved panel never reads passed and keeps the unit open', () => {
    for (const [name, rows] of [['absent', () => []], ['unknown', (T: string, k: string) => [rec(T, k, 'maybe')]]] as const) {
      const r = mountPanelCase(name, rows)
      for (const ws of r.initial) {
        const u = must(ws.unit, ws.workstream)
        const flow = String(u.flow)
        expect([name, ws.workstream, ws.wsState, ws.wsExpanded]).toEqual([name, ws.workstream, 'active', 'true'])
        expect(u.state).not.toBe('done')
        expect([u.badge, must(u.git)[1], u.expanded]).toEqual(['Pending', 'muted', 'true'])
        expect(flow).toContain('Code Check Queued')
        expect(flow).not.toContain('Code Check Passed')
        expect(flow).toContain(ws.workstream.includes('-local-') ? 'Publish change Waiting' : 'Merge Gate Waiting')
        // Lane glyphs on the Code tile; the panel strip opens in the Code detail strip.
        expect(u.marks).toEqual([['claude-sonnet-4-5 ✓', 'ok'], ['claude-sonnet-4-5 ✓', 'ok']])
        expect(must(r.panels[ws.workstream]).panelStrip).toBe(true)
      }
    }
  })

  test('a recorded panel pass passes the header; the PR unit collapses, the local unit is ready to publish', () => {
    const r = mountPanelCase('pass', (T, k) => [rec(T, k, 'pass')])
    const by = Object.fromEntries(r.opened.map(ws => [ws.workstream, ws.unit]))
    const prU = must(by['acme-api-pr-pass'])
    expect([prU.state, prU.badge, prU.git, prU.expanded]).toEqual(['done', 'Passed', ['pr', 'ok'], 'false'])
    // Folded: the spine is not mounted, and the completed initiative starts collapsed.
    expect(prU.flow).toBeNull()
    expect(must(r.initial.find(ws => ws.workstream === 'acme-api-pr-pass')).wsExpanded).toBe('false')
    const loc = must(by['acme-api-local-pass'])
    // Ready to publish: the amber human-action tone on badge and branch icon, never green.
    expect([loc.state, loc.badge, loc.badgeTone, loc.git, loc.expanded]).toEqual(['human', 'Ready to publish', 'warn', ['branch', 'warn'], 'true'])
    expect(String(loc.flow)).toContain('Code Check Passed')
    expect(String(loc.flow)).toContain('Publish change Ready')
    // Nothing auto-opens: the Publish change detail strip opens only on an explicit stage click.
    expect(loc.stage).toBeNull()
    const tree = r.m.render()
    const locSec = must(sectionsOf(tree).find(s => s.workstream === 'acme-api-local-pass'))
    const selected = readWs(selectStage(r.m, tree, String(unitsOf(locSec.node)[0]?.key), 'gate'))
    expect(must(selected.find(ws => ws.workstream === 'acme-api-local-pass')?.unit).stage).toBe('gate')
  })

  describe('successive same-phase panels: only the newest (governing) panel counts', () => {
    const succWs = (T: string) => {
      const lane = (id: string, panel: string, verdict: string, vendor: string, n: number) => c({ id: `${T}-${id}`, workstream: T, phase: 'verify-diff', status: 'done', verdict, panel_id: panel, panel_vendor: vendor, title: `[verify-diff] ${id}`, pr: pr(61), parents: [`${T}-i`], at: n })
      const L = T.length
      return [
        c({ id: `${T}-i`, workstream: T, phase: 'implement', status: 'done', title: '[implement] unit', pr: pr(61), at: 1 }),
        lane('oa', `vp_old${L}`, 'reject', 'anthropic', 2), lane('ob', `vp_old${L}`, 'pass', 'openai', 3),
        lane('na', `vp_new${L}`, 'pass', 'anthropic', 4), lane('nb', `vp_new${L}`, 'pass', 'openai', 5),
      ]
    }
    const succRec = (T: string, which: string, result: string) =>
      consensus(T, `vp_${which}${T.length}`, which === 'old' ? [`${T}-oa`, `${T}-ob`] : [`${T}-na`, `${T}-nb`], result, `pc-${T}-${which}`)
    const run = (name: string, rows: (T: string) => unknown[]) => {
      const T = `acme-api-succ-${name}`
      const m = mount(succWs(T), rows(T))
      const initial = readWs(m.render())[0]
      const opened = readWs(openWs(m, m.render()))[0]
      return { initial, opened, panel: panelsOf(m, m.render())[T], newId: `vp_new${T.length}` }
    }

    test('a superseded panel never holds the rendered unit', () => {
      const cases: [string, (T: string) => unknown[]][] = [
        ['reject-pass', T => [succRec(T, 'old', 'reject'), succRec(T, 'new', 'pass')]],
        ['inconclusive-pass', T => [succRec(T, 'old', 'inconclusive'), succRec(T, 'new', 'pass')]],
        ['pending-pass', T => [succRec(T, 'new', 'pass')]],
      ]
      for (const [name, rows] of cases) {
        const r = run(name, rows)
        expect([name, r.initial?.wsState, r.initial?.wsExpanded]).toEqual([name, 'completed', 'false'])
        const u = must(r.opened?.unit)
        expect([name, u.state, u.badge, u.git, u.expanded]).toEqual([name, 'done', 'Passed', ['pr', 'ok'], 'false'])
      }
    })

    test('the governing panel still fails closed', () => {
      const cases: [string, (T: string) => unknown[], string, string][] = [
        ['reject-pending', T => [succRec(T, 'old', 'reject')], 'Pending', 'muted'],
        ['reject-reject', T => [succRec(T, 'old', 'reject'), succRec(T, 'new', 'reject')], 'Rejected', 'bad'],
      ]
      for (const [name, rows, badge, tone] of cases) {
        const r = run(name, rows)
        const ws = must(r.initial)
        const u = must(ws.unit)
        expect(ws.wsState).not.toBe('completed')
        expect(ws.wsExpanded).toBe('true')
        expect([name, u.badge, u.expanded, must(u.git)[1]]).toEqual([name, badge, 'true', tone])
        expect(u.state).not.toBe('done')
        // Neither a rejected nor a pending Code Check opens its detail strip by itself.
        expect([name, u.stage]).toEqual([name, null])
        // Once the Code stage is clicked open (`panelsOf`), the strip shows the governing panel only.
        expect(must(r.panel).panelIds).toEqual([r.newId])
      }
    })
  })
})

describe('calm running unit', () => {
  const T = 'acme-api-spin'
  const p = pr(81)
  const cards = [
    c({ id: 'si', workstream: T, phase: 'implement', status: 'done', title: '[implement] spin', pr: p, at: 1 }),
    c({ id: 'sd', workstream: T, phase: 'verify-diff', status: 'running', title: '[verify-diff] sd', pr: p, parents: ['si'], at: 2 }),
    c({ id: 'sb', workstream: T, phase: 'verify-blackbox', status: 'ready', title: '[verify-blackbox] sb', pr: p, parents: ['si'], at: 3 }),
  ]
  // Running cues: the Verify card's spine-node Raster Scan and its running cell's; never a sweep or a rotating spinner.
  const live = (node: HostNode) => ({
    sweeps: findAll(node, n => /sweep/.test(String(n.props['className'] ?? ''))).length,
    spins: findAll(node, n => /(?:^|\s)fc-(?:sb-|vf-)?spin(?:\s|$)/.test(String(n.props['className'] ?? ''))).length,
    runCells: findAll(node, n => n.props['className'] === 'fc-vf-cell' && n.props['data-tone'] === 'run').map(h => h.node.props['data-node']),
    nodes: findAll(node, byCls('fc-vf-node')).map(h => [h.anc.at(-1)?.props['data-node'], findAll(h.node, byCls('fc-mtx')).length]),
    scans: findAll(node, byCls('fc-mtx')).map(h => h.anc.findLast(a => a.props['data-node'] !== undefined)?.props['data-node']),
  })
  const unitView = (tree: unknown) => {
    const u = get(tree, byCls('fc-sb-unit'))
    const head = get(u, byCls('fc-sb-unit-head'))
    return { open: u.props['data-open'], unit: live(u), head: live(head), git: gitOf(head), badge: normText(get(head, byCls('fc-sb-badge'))) }
  }

  test('an expanded running unit scans on its Verify spine node and running Code cell, with no sweep or spinner', () => {
    const m = mount(cards)
    let tree = m.render()
    const e = unitView(tree)
    expect(e.open).toBe('true')
    // Only the Verify stage node and its running Code cell scan; nothing sweeps or rotates.
    expect(e.unit).toEqual({ sweeps: 0, spins: 0, runCells: ['code'], nodes: [['verify', 1]], scans: ['code', 'verify'] })
    expect([e.git, e.badge]).toEqual([['pr', 'run'], 'Verifying'])
    tree = selectStage(m, tree, 0, 'code')
    const dots = findAll(get(tree, byCls('fc-sb-detail')), byCls('fc-sb-dot')).map(h => [h.node.props['data-status'], h.node.props['data-calm'] ?? null, h.node.props['aria-label']])
    expect(dots).toContainEqual(['running', 'true', 'Status: running'])
  })

  test('a folded running unit reads running from its git icon and badge', () => {
    const m = mount(cards)
    fire(find(m.render(), byAttr('data-action', 'toggle-unit')))
    const f = unitView(m.render())
    expect(f.open).toBe('false')
    expect(f.unit).toEqual({ sweeps: 0, spins: 0, runCells: [], nodes: [], scans: [] })
    expect([f.git, f.badge]).toEqual([['pr', 'run'], 'Verifying'])
  })
})

describe('merged and passed units', () => {
  const T = 'acme-api-icons'
  const unit = (n: number, s: number) => [
    c({ id: `m${n}i`, workstream: T, phase: 'implement', status: 'done', title: `[implement] u${n}`, pr: pr(n), at: s }),
    c({ id: `m${n}d`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', pr: pr(n), parents: [`m${n}i`], at: s + 1 }),
    c({ id: `m${n}b`, workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'reject', title: '[verify-blackbox] b', pr: pr(n), parents: [`m${n}i`], at: s + 2 }),
    c({ id: `m${n}f`, workstream: T, phase: 'implement', status: 'done', title: '[implement] fix', pr: pr(n), at: s + 3 }),
    c({ id: `m${n}d2`, workstream: T, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d2', pr: pr(n), parents: [`m${n}f`], at: s + 4 }),
    c({ id: `m${n}b2`, workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] b2', pr: pr(n), parents: [`m${n}f`], at: s + 5 }),
  ]
  // PR #90 merged after a rebase-only implement card; PR #91 passed but unmerged.
  const cards = [...unit(90, 1), c({ id: 'm90r', workstream: T, phase: 'implement', status: 'done', title: '[implement] rebase', pr: pr(90), at: 9 }), ...unit(91, 20)]
  const merged = [{ id: 'mm90', workstream: T, decision: 'land_change', phase: 'merge', result: 'merged', why: 'PR #90 merged', ts: '2026-11-30T00:00:00Z', evidence: { change_id: 90, url: 'https://github.com/acme/api/pull/90' }, repo_slug: 'acme-api' }]
  const open = () => {
    const m = mount(cards, merged)
    return { m, tree: expandDisclosures(m, m.render()) }
  }
  const flowOf = (u: HostNode) => {
    const f = get(u, byCls('fc-vf'))
    const kids = [f.props['children']].flat(Infinity).filter((ch): ch is HostNode => typeof ch === 'object' && ch !== null)
    return {
      type: f.type, role: f.props['role'], retry: f.props['data-retry'] ?? null, held: f.props['data-held'] ?? null,
      nodes: findAll(f, n => typeof n.props['data-node'] === 'string').map(h => [h.node.props['data-node'], h.node.props['data-state'], h.node.props['data-tone']]),
      chip: optText(f, byCls('fc-vf-retry')),
      grid: kids.map(ch => ch.props['data-node'] ?? ch.props['className']),
      split: findAll(get(f, byCls('fc-vf-vf-grid')), n => typeof n.props['data-node'] === 'string').map(h => h.node.props['data-node']),
      cells: findAll(f, byCls('fc-vf-cell')).map(h => normText(get(h.node, byCls('t')))),
      checks: findAll(f, n => hasClass('fc-vf-checks')(n) && n.props['data-node'] === 'checks').length,
      gateCard: findAll(f, hasClass('fc-vf-gate')).length,
      labels: findAll(f, byCls('fc-vf-l')).map(h => normText(h.node)),
      subs: findAll(f, hasClass('fc-vf-sub')).map(h => normText(h.node)),
      gate: gitOf(get(f, byAttr('data-node', 'gate'))),
      svgs: findAll(f, n => n.type === 'svg').map(h => [h.node.props['className'], h.node.props['viewBox']]),
    }
  }
  const headGit = (tree: unknown, n: number) => gitOf(get(unitByKey(tree, `pr:acme/api#${n}`), byCls('fc-sb-unit-head')))

  test('merged states use the git-merge icon and a rebase-only merged unit keeps its verified checks', () => {
    const { tree } = open()
    expect(headGit(tree, 90)).toEqual(['merge', 'ok'])
    expect(headGit(tree, 91)).toEqual(['pr', 'ok'])
    const m90 = flowOf(unitByKey(tree, 'pr:acme/api#90'))
    // A rebase-only merged unit keeps its verified checks; Mechanical Verification always shows (Queued without a receipt).
    expect(m90.nodes).toEqual([['build', 'done', 'ok'], ['checks', undefined, 'wait'], ['verify', undefined, 'ok'], ['code', 'done', 'ok'], ['behavior', 'done', 'ok'], ['gate', 'merged', 'ok']])
    expect(m90.gate).toEqual(['merge', 'ok'])
    const p91 = flowOf(unitByKey(tree, 'pr:acme/api#91'))
    expect(p91.nodes[5]).toEqual(['gate', 'pending', 'wait'])
    expect(p91.gate).toEqual(['pr', 'muted'])
  })

  test('no barrier divider and the retry count lives only on the Build chip', () => {
    const { m, tree } = open()
    expect(strings(tree).filter(s => /barrier/i.test(s))).toEqual([])
    expect(findAll(tree, n => classes(n).some(k => k === 'fc-sb-round' || k === 'fc-sb-prround'))).toEqual([])
    for (const h of findAll(tree, byCls('fc-sb-unit-head'))) expect(normText(h.node)).not.toMatch(/\b\d+\/\d+\b|\u21bb/)
    const m90 = flowOf(unitByKey(tree, 'pr:acme/api#90'))
    expect([m90.chip, m90.retry]).toEqual(['↻ 2', 'muted'])
    expect(flowOf(unitByKey(tree, 'pr:acme/api#91')).chip).toBe('↻ 1')
    const hist = selectStage(m, tree, 'pr:acme/api#90', 'history')
    expect(findAll(hist, byCls('fc-sb-detail')).map(h => normText(get(h.node, byCls('fc-sb-detail-t'))))).toEqual(['Retry 2'])
  })

  test('the spine reads Build, then the unified Verify card, then the gate', () => {
    const { tree } = open()
    const f = flowOf(unitByKey(tree, 'pr:acme/api#91'))
    expect([f.type, f.role, f.retry, f.held]).toEqual(['div', 'group', 'muted', null])
    expect(f.grid).toEqual(['build', 'checks', 'verify', 'gate'])
    expect(f.split).toEqual(['code', 'behavior'])
    // Mechanical Verification always shows, Queued without a mechanical_verify receipt.
    expect(f.checks).toBe(1)
    // An open remote PR's Merge Gate is a live check-group card.
    expect(f.gateCard).toBe(1)
    expect(f.labels).toEqual(['Build', 'Mechanical Verification', 'AI Verification', 'Merge Gate'])
    expect(f.cells).toEqual(['Code', 'Behavior'])
    // The live gate card reads its pill (`Waiting`), never a one-line sub.
    expect(f.subs).toEqual([])
    expect(normText(get(get(unitByKey(tree, 'pr:acme/api#91'), hasClass('fc-vf-gate')), byCls('fc-vf-ck-pill')))).toBe('Waiting')
    expect(flowOf(unitByKey(tree, 'pr:acme/api#90')).labels).toEqual(['Build', 'Mechanical Verification', 'AI Verification', 'Merged'])
    // The spine's SVGs: the 12px check group icons of the (Queued) Mechanical Verification grid, the 12px
    // Code | Behavior cell icons, the 16px semantic Git icon on the gate stage and its CI | Reviews | Branch icons
    // (a quiet gate Waiting on CI keeps its static icons: no Raster Scan).
    expect(f.svgs).toEqual([...Array(4).fill(['fc-sb-i', '0 0 12 12']), ['fc-sb-git', '0 0 16 16'], ...Array(3).fill(['fc-sb-i', '0 0 12 12'])])
    expect(findAll(unitByKey(tree, 'pr:acme/api#91'), byCls('fc-mtx'))).toEqual([])
  })

  test('a pre-PR next unit renders as its own unit beside the merged previous unit', () => {
    const W = 'acme-api-boundary'
    const m = mount([
      c({ id: 'u2', workstream: W, phase: 'implement', status: 'done', unit: 'unit-2', title: '[implement] Unit 2', pr: pr(123), at: 1 }),
      c({ id: 'u2d', workstream: W, phase: 'verify-diff', status: 'done', verdict: 'pass', title: '[verify-diff] d', pr: pr(123), parents: ['u2'], at: 2 }),
      c({ id: 'u2b', workstream: W, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] b', pr: pr(123), parents: ['u2'], at: 3 }),
      c({ id: 'u3', workstream: W, phase: 'implement', status: 'running', unit: 'unit-3', title: '[implement] Unit 3', parents: ['u2'], at: 4 }),
    ], [], { max_retries: 3, merged_prs: [{ repo: 'acme/api', number: 123 }] })
    const units = unitsOf(expandDisclosures(m, m.render()))
    expect(units.map(u => [u.key, u.state])).toEqual([['card:u3', 'running'], ['pr:acme/api#123', 'merged']])
    expect(String(units[1]?.flow)).toContain('Merged')
    expect(String(units[0]?.flow)).toContain('Build Running')
  })
})

describe('display vocabulary', () => {
  test('sidebar surfaces say Build while wire slugs stay implement', () => {
    const T = 'acme-api-build'
    const p = pr(12)
    const cards = [
      c({ id: 'bi1', workstream: T, phase: 'implement', status: 'done', title: '[implement]', pr: p, at: 1 }),
      c({ id: 'bd1', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify-diff] Diff check', pr: p, parents: ['bi1'], at: 2 }),
      c({ id: 'bb1', workstream: T, phase: 'verify-blackbox', status: 'done', verdict: 'pass', title: '[verify-blackbox] BB', pr: p, parents: ['bi1'], at: 3 }),
      c({ id: 'bi2', workstream: T, phase: 'implement', status: 'running', title: '[implement]', pr: p, at: 4 }),
    ]
    const m = mount(cards)
    const tree = expandDisclosures(m, selectStage(m, expandDisclosures(m, m.render()), 0, 'build'))
    const unit = get(tree, byCls('fc-sb-unit'))
    const flow = get(unit, byCls('fc-vf'))
    const spot = get(unit, n => n.type === 'article' && n.props['data-id'] === 'bi2')
    const textNodes = (node: unknown, out: string[] = []): string[] => {
      if (Array.isArray(node)) for (const n of node) textNodes(n, out)
      else if (typeof node === 'object' && node !== null) labelText((node as HostNode).props, out)
      else if (node !== null && node !== undefined && typeof node !== 'boolean') out.push(String(node))
      return out
    }
    const labelText = (props: Record<string, unknown>, out: string[]) => {
      for (const k of ['title', 'aria-label', 'placeholder']) if (typeof props[k] === 'string') out.push(String(props[k]))
      textNodes(props['children'], out)
    }
    // An untitled unit shows its ref once.
    expect(normText(get(unit, byCls('fc-sb-unit-head')))).toBe('#12 Building')
    expect(findAll(unit, n => typeof n.props['aria-label'] === 'string' && String(n.props['aria-label']).startsWith('PR #12')).map(h => h.node.props['aria-label']))
      .toEqual(['PR #12, untitled, building, Retry 1'])
    expect(flow.props['aria-label']).toBe('Pipeline: Build Running; Mechanical Verification Queued; Code Check Queued; Behavior Check Queued; Merge Gate Waiting; Retry 1')
    const impl = get(flow, byAttr('data-node', 'build'))
    expect({ state: impl.props['data-state'], text: normText(impl) }).toEqual({ state: 'running', text: 'Build ↻ 1' })
    const histTree = expandDisclosures(m, selectStage(m, tree, 0, 'history'))
    const hist = Object.fromEntries(findAll(get(histTree, byCls('fc-sb-unit')), byCls('fc-sb-hrow')).map(h => [h.node.props['data-id'], {
      kind: normText(get(h.node, byCls('fc-sb-k'))), aria: get(h.node, n => typeof n.props['aria-label'] === 'string').props['aria-label'],
    }]))
    expect(hist['bi1']).toEqual({ kind: 'BUILD', aria: 'BUILD · Build. Show details' })
    // Detail rows drop the redundant phase pill.
    expect(findAll(spot, n => typeof n.props['data-phase'] === 'string').length).toBe(0)
    expect(normText(get(spot, n => n.type === 'h4'))).toBe('build')
    // Raw Kanban card titles (`[implement] ...`) are backend prose and stay verbatim in tooltips.
    expect(textNodes(tree).filter(t => !cards.some(k => k['title'] === t) && /\bimpl(ement(ing|ation|er)?)?\b/i.test(t))).toEqual([])
  })

  test('detail rows drop phase pills and name parallel checks Code Check / Behavior Check', () => {
    const T = 'omnim-ai-factonio-glossary'
    const p = pr(76, 'omnim-ai/factonio')
    const cards = [
      c({ id: 'gdef', workstream: T, phase: 'define', status: 'done', title: '[define] Glossary', at: 1 }),
      c({ id: 'gi1', workstream: T, phase: 'implement', status: 'done', title: '[implement] Glossary unit', pr: p, at: 2 }),
      c({ id: 'gd1', workstream: T, phase: 'verify-diff', status: 'done', verdict: 'reject', title: '[verify:diff] omnim-ai/factonio#76', pr: p, parents: ['gi1'], at: 3 }),
      c({ id: 'gi2', workstream: T, phase: 'implement', status: 'done', title: '[implement] Glossary unit', pr: p, at: 4 }),
      c({ id: 'gd2', workstream: T, phase: 'verify-diff', status: 'running', title: '[verify:diff] omnim-ai/factonio#76', pr: p, parents: ['gi2'], at: 5 }),
      c({ id: 'gb2', workstream: T, phase: 'verify-blackbox', status: 'running', title: '[verify:blackbox] omnim-ai/factonio#76', pr: p, parents: ['gi2'], at: 6 }),
    ]
    const m = mount(cards)
    let tree = expandDisclosures(m, m.render(), { cards: true })
    const row = (h: HostNode) => {
      const h4 = get(h, n => n.type === 'h4')
      return { id: h.props['data-id'], title: normText(h4), hover: h4.props['title'], tags: findAll(h, n => typeof n.props['data-phase'] === 'string').map(t => [t.node.props['data-phase'], normText(t.node)]) }
    }
    // Stage detail strips (the Signal Spine spotlight): the Code and Behavior tiles' current-round cards.
    const detail = (stage: string) => {
      tree = selectStage(m, tree, 0, stage)
      const d = get(tree, byCls('fc-sb-detail'))
      return { rows: findAll(d, n => n.type === 'article').map(h => row(h.node)), calm: findAll(d, byCls('fc-sb-dot')).map(h => h.node.props['data-calm'] ?? null) }
    }
    const code = detail('code')
    const behavior = detail('behavior')
    expect([...code.rows, ...behavior.rows]).toEqual([
      { id: 'gd2', title: 'Code Check', hover: '[verify:diff] omnim-ai/factonio#76', tags: [] },
      { id: 'gb2', title: 'Behavior Check', hover: '[verify:blackbox] omnim-ai/factonio#76', tags: [] },
    ])
    expect([...code.calm, ...behavior.calm]).toEqual(['true', 'true'])
    tree = expandDisclosures(m, selectStage(m, tree, 0, 'history'), { cards: true })
    const outside = Object.fromEntries(findAll(tree, n => n.type === 'article' && n.props['className'] === 'fc-sb-card' && !['gd2', 'gb2'].includes(String(n.props['data-id']))).map(h => [String(h.node.props['data-id']), row(h.node)]))
    // The framing Define is a 1-line ledger row; expanded round-history cards keep the phase pill and the raw title.
    expect(findAll(tree, byCls('fc-sb-lg-item')).map(h => [h.node.props['data-id'], normText(get(h.node, byCls('fc-sb-lg-name')))])).toEqual([['gdef', 'Define']])
    expect(outside['gdef']).toBeUndefined()
    expect(outside['gd1']?.tags).toEqual([['verify-diff', 'code check']])
    expect(outside['gd1']?.title).toBe('omnim-ai/factonio#76')
    expect(outside['gi1']?.tags).toEqual([['implement', 'build']])
    const m2 = mount(cards)
    const collapsed = expandDisclosures(m2, selectStage(m2, expandDisclosures(m2, m2.render()), 0, 'history'))
    const hist = Object.fromEntries(findAll(collapsed, byCls('fc-sb-hrow')).map(h => [h.node.props['data-id'], [
      normText(get(h.node, byCls('fc-sb-k'))), get(h.node, n => typeof n.props['aria-label'] === 'string').props['aria-label'],
    ]]))
    expect(hist['gd1']).toEqual(['CODE', 'CODE · omnim-ai/factonio#76 · reject · superseded. Show details'])
    expect(hist['gi1']?.[0]).toBe('BUILD')
  })
})
