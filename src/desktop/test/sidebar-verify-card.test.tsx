// Rendered unified AI Verification card: Code | Behavior live inside one `.fc-vf-stage.fc-vf-verify` that
// mirrors the Mechanical Verification card (header + combined pill over a 2-column grid of clickable cells),
// and the spine rail / dots / running Raster Scan nodes share one CSS geometry so every centre sits on the rail.
import { describe, expect, test } from 'bun:test'
import { STYLES } from '../styles/styles'
import type { HostNode, Mounted, RestHandler } from './harness'
import { byAttr, byCls, deferred, env, expandDisclosures, find, findAll, fire, get, hasCls, makeStorage, mountPane, normText, selectStage, unitByKey } from './harness'

const T = 'acme-api-verify'
const at = (s: number) => 1_800_000_000 + s
const TS = '2027-03-01T00:00:00Z'
// A profile-default model renders no model row, so anatomy fixtures read their status words.
const base = { provider: 'custom', model: '(profile default)', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Record<string, unknown> & { at?: number }) => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const counts = (o: Record<string, number> = {}) => ({ harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 0, ci_pending: 0, gate_loosening_findings: 0, ...o })
const gate = (o: Record<string, unknown>) => ({
  decision_id: 'd_aaaaaaaaaaaa', ts: TS, repo: 'acme-api', target_mode: 'pr', branch: null, base_branch: 'main',
  head_sha: 'ABCDEF0123456789', status: 'pass', ok: true, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass',
  ci_gate: { policy: 'auto', required: false, status: 'skipped' }, gate_loosening: false, formal_in_sync: true,
  counts: counts(), blackbox_mode: null, ...o,
})

// One unit per Verify state: queued (1), running (2), passed (3), rejected (4), fast-path (5), held on a
// failing gate (6), held on pending CI (7) and inconclusive (8).
const impl = (n: number, at: number) => c({ id: `i${n}`, phase: 'implement', title: `[implement] u${n}`, pr: pr(n), at })
const vd = (n: number, at: number, o: Record<string, unknown> = {}) => c({ id: `d${n}`, phase: 'verify-diff', title: `[verify-diff] u${n}`, pr: pr(n), parents: [`i${n}`], at, ...o })
const vb = (n: number, at: number, o: Record<string, unknown> = {}) => c({ id: `b${n}`, phase: 'verify-blackbox', title: `[verify-blackbox] u${n}`, pr: pr(n), parents: [`i${n}`], at, ...o })
const CARDS = [
  impl(1, 1),
  impl(2, 2), vd(2, 3, { status: 'running' }), vb(2, 4, { status: 'ready' }),
  impl(3, 5), vd(3, 6, { verdict: 'pass' }), vb(3, 7, { verdict: 'pass' }),
  impl(4, 8), vd(4, 9, { verdict: 'reject' }), vb(4, 10, { verdict: 'pass' }),
  impl(5, 11), vd(5, 12, { status: 'running' }),
  impl(6, 13),
  impl(7, 14),
  impl(8, 15), vd(8, 16, { verdict: 'pass' }), vb(8, 17, { verdict: 'inconclusive' }),
]
const GATES = [
  gate({ pr_number: 5, blackbox_mode: 'mechanical_only' }),
  gate({ pr_number: 6, status: 'fail', mechanical_checks: 'fail', counts: counts({ harness_passed: 2 }) }),
  gate({ pr_number: 7, status: 'pending', ci_gate: { policy: 'auto', required: true, status: 'pending' }, counts: counts({ ci_passed: 4, ci_pending: 2 }) }),
]

function mount(meta: Record<string, unknown> = {}): Mounted {
  env.queryData = {
    cards: { data: { cards: CARDS, workstreams: { [T]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: GATES, ...meta } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const open = (meta: Record<string, unknown> = {}) => {
  const m = mount(meta)
  return { m, tree: expandDisclosures(m, m.render()) }
}

const unit = (tree: unknown, n: number) => unitByKey(tree, `pr:acme/api#${n}`)

function verifyOf(u: HostNode) {
  const card = get(u, hasCls('fc-vf-verify'), 'AI Verification card')
  const head = get(card, byCls('fc-vf-head'), 'Verify head')
  const pill = get(head, byCls('fc-vf-ck-pill'), 'Verify pill')
  const flow = get(u, byCls('fc-vf'), 'spine')
  return {
    card,
    cls: card.props['className'],
    node: card.props['data-node'],
    tone: card.props['data-tone'],
    running: card.props['data-running'] ?? null,
    held: flow.props['data-held'] ?? null,
    nodes: findAll(card, byCls('fc-vf-node')).filter(h => h.anc.at(-1) === card).map(h => findAll(h.node, byCls('fc-mtx')).length),
    title: normText(get(head, byCls('fc-vf-l'))),
    pill: [normText(pill), pill.props['data-tone']],
    cells: findAll(card, byCls('fc-vf-cell')).map(h => {
      const b = h.node
      return {
        type: b.type, stage: b.props['data-stage'], action: b.props['data-action'], state: b.props['data-state'], tone: b.props['data-tone'],
        pressed: b.props['aria-pressed'], label: b.props['aria-label'], icon: find(b, byCls('fc-mtx')) ? 'mtx' : get(b, byCls('fc-sb-i')).props['data-icon'],
        name: normText(get(b, byCls('t'))), meta: normText(get(b, byCls('fc-vf-cell-m'))),
      }
    }),
  }
}

describe('unified AI Verification card anatomy', () => {
  test('one bordered stage between Mechanical Verification and the gate, never a detached split', () => {
    const { tree } = open()
    const u = unit(tree, 1)
    const flow = get(u, byCls('fc-vf'))
    const top = (n: HostNode) => String(n.props['className'] ?? '').split(' ')[0] === 'fc-vf-stage'
    expect(findAll(flow, top).filter(h => !h.anc.some(top)).map(h => h.node.props['data-node'])).toEqual(['build', 'checks', 'verify', 'gate'])
    expect(findAll(tree, n => /fc-vf-(?:split|tile)/.test(String(n.props['className'] ?? '')))).toEqual([])
    const v = verifyOf(u)
    expect([v.cls, v.node, v.title]).toEqual(['fc-vf-stage fc-vf-verify', 'verify', 'AI Verification'])
    const grid = get(v.card, byCls('fc-vf-vf-grid'))
    expect([grid.props['role'], grid.props['aria-label']]).toEqual(['group', 'AI Verification'])
    expect(v.cells.map(x => [x.type, x.action, x.stage, x.name])).toEqual([['button', 'select-stage', 'code', 'Code'], ['button', 'select-stage', 'behavior', 'Behavior']])
  })

  test('queued: muted ring icons, Queued pill and readouts', () => {
    const v = verifyOf(unit(open().tree, 1))
    expect([v.tone, v.pill, v.running]).toEqual(['wait', ['Queued', 'wait'], null])
    expect(v.cells.map(x => [x.state, x.tone, x.icon, x.meta, x.label, x.pressed])).toEqual([
      ['pending', 'wait', 'ring', 'Queued', 'Code Check Queued', 'false'],
      ['pending', 'wait', 'ring', 'Queued', 'Behavior Check Queued', 'false'],
    ])
  })

  test('running: the card scans on its spine node with a blue Running pill; only the running cell scans', () => {
    const v = verifyOf(unit(open().tree, 2))
    expect([v.tone, v.pill, v.running, v.nodes]).toEqual(['run', ['Running', 'run'], 'true', [1]])
    expect(findAll(v.card, n => /sweep/.test(String(n.props['className'] ?? ''))).length).toBe(0)
    expect(v.cells.map(x => [x.stage, x.tone, x.icon])).toEqual([['code', 'run', 'mtx'], ['behavior', 'wait', 'ring']])
    // Queued and finished cards wear no spine node.
    expect([verifyOf(unit(open().tree, 1)).nodes, verifyOf(unit(open().tree, 3)).nodes]).toEqual([[], []])
  })

  test('passed, rejected, inconclusive and fast-path read fail-closed combined pills', () => {
    const { tree } = open()
    const passed = verifyOf(unit(tree, 3))
    expect([passed.pill, passed.cells.map(x => [x.icon, x.meta])]).toEqual([['Passed', 'ok'], [['check', 'Passed'], ['check', 'Passed']]])
    const rejected = verifyOf(unit(tree, 4))
    expect([rejected.pill, rejected.cells.map(x => [x.tone, x.icon, x.meta])]).toEqual([['Rejected', 'bad'], [['bad', 'x', 'Rejected'], ['ok', 'check', 'Passed']]])
    const warn = verifyOf(unit(tree, 8))
    expect([warn.pill, warn.cells.map(x => [x.tone, x.icon, x.meta])]).toEqual([['Inconclusive', 'warn'], [['ok', 'check', 'Passed'], ['warn', 'ring', 'Inconclusive']]])
    const fast = verifyOf(unit(tree, 5))
    expect([fast.pill, fast.cells.map(x => [x.state, x.icon, x.meta])]).toEqual([['Running', 'run'], [['running', 'mtx', 'Running'], ['fast', 'bolt', 'Covered by Harness']]])
    expect(fast.nodes).toEqual([1])
  })

  test('countersigned: the settled tone on the card, pill and covered cell, with the shield icon', () => {
    const evidence = { change_id: 4, repo: 'acme/api', head_sha: 'a'.repeat(40), verify_card_ids: ['d4'] }
    const countersign = { id: 'd_cs1', ts: TS, workstream: T, decision: 'countersign_rejection', phase: 'merge', result: 'countersigned', actor: 'human', why: 'accepted', is_superseded: false, evidence }
    const v = verifyOf(unit(open({ governing_trail: [countersign] }).tree, 4))
    expect([v.tone, v.pill]).toEqual(['muted', ['Countersigned', 'muted']])
    expect(v.cells.map(x => [x.state, x.tone, x.icon, x.meta])).toEqual([['countersigned', 'muted', 'shield', 'Countersigned'], ['done', 'ok', 'check', 'Passed']])
  })

  test('held: Held pill and dash icons, the spine tints the Verify dot by why they wait', () => {
    const { tree } = open()
    const fail = verifyOf(unit(tree, 6))
    expect([fail.held, fail.pill, fail.cells.map(x => [x.state, x.icon, x.meta])]).toEqual(['fail', ['Held', 'wait'], [['held', 'dash', 'Held'], ['held', 'dash', 'Held']]])
    expect(verifyOf(unit(tree, 7)).held).toBe('pending')
  })
})

describe('Verify cells select their own detail', () => {
  test('each cell toggles its Code / Behavior Check popover inline beneath the AI Verification card', () => {
    const m = mount()
    let tree = expandDisclosures(m, m.render())
    for (const stage of ['code', 'behavior']) {
      fire(find(unit(tree, 3), n => n.props['className'] === 'fc-vf-cell' && n.props['data-stage'] === stage))
      tree = m.render()
      const u = unit(tree, 3)
      const btn = get(u, n => n.props['className'] === 'fc-vf-cell' && n.props['data-stage'] === stage)
      const detail = get(u, byCls('fc-sb-detail'))
      expect([btn.props['aria-pressed'], btn.props['aria-controls'], detail.props['data-stage']]).toEqual(['true', detail.props['id'], stage])
      const flow = get(u, byCls('fc-vf'))
      const kids = [flow.props['children']].flat(Infinity).filter((ch): ch is HostNode => typeof ch === 'object' && ch !== null)
      const order = kids.map(k => k.props['data-node'] ?? `detail:${String(k.props['data-stage'])}`)
      expect(order).toEqual(['build', 'checks', 'verify', `detail:${stage}`, 'gate'])
      const other = get(u, n => n.props['className'] === 'fc-vf-cell' && n.props['data-stage'] !== stage)
      expect([other.props['aria-pressed'], other.props['aria-controls'] ?? null]).toEqual(['false', null])
    }
    fire(find(unit(tree, 3), n => n.props['className'] === 'fc-vf-cell' && n.props['data-stage'] === 'behavior'))
    tree = m.render()
    expect(find(unit(tree, 3), byCls('fc-sb-detail'))).toBeNull()
  })
})

// --- AI Verification lab rows -------------------------------------------------------------------------

// #20 standard running Code (openai/gpt-6.1-sol) + queued Behavior; #21 standard decided (a reject and a
// routed pass, prefixes stripped); #22 a high-Rigor unit with a Code and a Behavior Verification Panel (one
// legacy model-less lane); #23 tainted / absent models fall back to words; #24 is #21 in canonical phases.
const L = 'acme-api-labs'
const lc = (o: Record<string, unknown> & { at?: number }) => c({ workstream: L, ...o })
const gpt = { provider: 'openai', model: 'gpt-6.1-sol' }
const li = (n: number) => lc({ id: `li${n}`, phase: 'implement', title: `[implement] u${n}`, pr: pr(n), at: n * 10 })
const lv = (n: number, id: string, phase: string, o: Record<string, unknown>) => lc({ id, phase, title: `[${phase}] u${n} ${id}`, pr: pr(n), parents: [`li${n}`], at: n * 10 + 1, ...o })
const lane = (n: number, id: string, phase: string, panel: string, vendor: string, o: Record<string, unknown>) => lv(n, id, phase, { panel_id: panel, panel_vendor: vendor, ...o })
const LAB_CARDS = [
  li(20), lv(20, 'd20', 'verify-diff', { ...gpt, status: 'running', active_duration_seconds: 252, elapsed_seconds: 260 }), lv(20, 'b20', 'verify-blackbox', { ...gpt, status: 'ready', elapsed_seconds: 40 }),
  li(21), lv(21, 'd21', 'verify-diff', { vendor: 'google', provider: 'vertex', model: 'google/gemini-4-neon', verdict: 'reject', active_duration_seconds: 432 }), lv(21, 'b21', 'verify-blackbox', { provider: 'openrouter', model: 'anthropic/claude-opus-5', verdict: 'pass', active_duration_seconds: null, elapsed_seconds: 336 }),
  li(22),
  lane(22, 'd22a', 'verify-diff', 'vp_c22', 'anthropic', { provider: 'anthropic', model: 'claude-opus-5', verdict: 'pass', active_duration_seconds: 384 }),
  lane(22, 'd22o', 'verify-diff', 'vp_c22', 'openai', { ...gpt, status: 'running', active_duration_seconds: 252 }),
  lane(22, 'b22g', 'verify-blackbox', 'vp_b22', 'google', { provider: 'google', model: 'gemini-4-neon', verdict: 'inconclusive', active_duration_seconds: 185 }),
  lane(22, 'b22q', 'verify-blackbox', 'vp_b22', 'openai', { model: '(profile default)', status: 'ready', elapsed_seconds: 30 }),
  li(23), lv(23, 'd23', 'verify-diff', { vendor: 'anthropic', model: 'holdout/claude-opus-5', verdict: 'pass', active_duration_seconds: 60 }), lv(23, 'b23', 'verify-blackbox', { vendor: 'openai', provider: 'holdout', model: 'gpt-6.1-sol', status: 'running', active_duration_seconds: 75 }),
  li(24), lv(24, 'd24', 'verify-code', { vendor: 'google', provider: 'vertex', model: 'google/gemini-4-neon', verdict: 'reject', active_duration_seconds: 432 }), lv(24, 'b24', 'verify-behavior', { provider: 'openrouter', model: 'anthropic/claude-opus-5', verdict: 'pass', active_duration_seconds: null, elapsed_seconds: 336 }),
]

function mountLabs(): { m: Mounted; tree: unknown } {
  env.queryData = {
    cards: { data: { cards: LAB_CARDS, workstreams: { [L]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [] } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
  return { m, tree: expandDisclosures(m, m.render()) }
}

/** Each cell's `data-lanes` flag and its stacked rows as [model, mark, timer, status, title], or its status word. */
function labCells(tree: unknown, n: number) {
  const card = get(unit(tree, n), hasCls('fc-vf-verify'))
  return findAll(card, byCls('fc-vf-cell-m')).map(h => {
    const rows = findAll(h.node, byCls('fc-vf-mark')).map(r => [
      normText(get(r.node, byCls('fc-vf-mark-v'))), normText(get(r.node, byCls('fc-vf-mark-g'))),
      normText(find(r.node, byCls('fc-vf-cell-dur'))?.node) || null, r.node.props['data-status'] ?? null, r.node.props['title'] ?? null,
    ])
    return { lanes: h.node.props['data-lanes'] ?? null, view: rows.length ? rows : normText(h.node) }
  })
}

describe('AI Verification lab rows', () => {
  test('standard Rigor: an active or decided Verify Card reads `<model> <mark> <timer>` with the full model on hover; queued cells keep their word', () => {
    const { tree } = mountLabs()
    expect(labCells(tree, 20)).toEqual([{ lanes: 'true', view: [['gpt-6.1-sol', '…', '4m 12s', 'running', 'openai/gpt-6.1-sol']] }, { lanes: null, view: 'Queued' }])
    expect(labCells(tree, 21)).toEqual([
      { lanes: 'true', view: [['gemini-4-neon', '✕', '7m 12s', 'done', 'vertex/google/gemini-4-neon']] },
      { lanes: 'true', view: [['claude-opus-5', '✓', '5m 36s', 'done', 'openrouter/anthropic/claude-opus-5']] },
    ])
  })

  test('high Rigor: each panel lane stacks on its own row with its own timer; an unstarted lane omits it', () => {
    const { tree } = mountLabs()
    expect(labCells(tree, 22)).toEqual([
      { lanes: 'true', view: [['claude-opus-5', '✓', '6m 24s', 'done', 'anthropic/claude-opus-5'], ['gpt-6.1-sol', '…', '4m 12s', 'running', 'openai/gpt-6.1-sol']] },
      { lanes: 'true', view: [['gemini-4-neon', '?', '3m 5s', 'done', 'google/gemini-4-neon'], ['openai', '…', null, 'ready', null]] },
    ])
  })

  test('a tainted model or provider falls back to the status word and timer, never a vendor row', () => {
    const { tree } = mountLabs()
    expect(labCells(tree, 23)).toEqual([{ lanes: null, view: 'Passed 1m 0s' }, { lanes: null, view: 'Running 1m 15s' }])
    expect(normText(unit(tree, 23)).toLowerCase()).not.toContain('holdout')
    expect(findAll(unit(tree, 23), n => String(n.props['title'] ?? '').toLowerCase().includes('holdout'))).toEqual([])
  })

  test('canonical and legacy wire phases render identically', () => {
    const { tree } = mountLabs()
    expect(labCells(tree, 24)).toEqual(labCells(tree, 21))
  })

  test('the expanded Code / Behavior popover shows a short model chip; panel lanes keep theirs, Build has none', () => {
    const { m, tree: t0 } = mountLabs()
    const chips = (tree: unknown, id: string) => findAll(get(tree, n => n.type === 'article' && n.props['data-id'] === id, `card ${id}`), hasCls('fc-sb-vendor'))
      .map(h => [normText(h.node), h.node.props['data-verify-model'] ?? null, h.node.props['data-panel-vendor'] ?? null, h.node.props['data-panel-model'] ?? null, h.node.props['title']])
    let tree = expandDisclosures(m, selectStage(m, t0, 'pr:acme/api#20', 'code'))
    expect(chips(tree, 'd20')).toEqual([['gpt-6.1-sol', 'gpt-6.1-sol', null, null, 'openai/gpt-6.1-sol']])
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#22', 'code'))
    expect(chips(tree, 'd22a')).toEqual([['claude-opus-5', null, 'anthropic', 'claude-opus-5', 'anthropic/claude-opus-5']])
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#22', 'behavior'))
    expect(chips(tree, 'b22q')).toEqual([['openai', null, 'openai', null, 'Panel lane']])
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#23', 'code'))
    expect(chips(tree, 'd23')).toEqual([])
    tree = expandDisclosures(m, selectStage(m, tree, 'pr:acme/api#20', 'build'))
    expect(chips(tree, 'li20')).toEqual([])
    expect(findAll(tree, n => String(n.props['title'] ?? '').toLowerCase().includes('holdout'))).toEqual([])
  })
})

// --- styles ------------------------------------------------------------------------------------------

const CSS = STYLES.replace(/\/\*[\s\S]*?\*\//g, '')

function rule(selector: string): string {
  const bodies: string[] = []
  for (const [, sels = '', body = ''] of CSS.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (sels.split(',').some(s => s.trim() === selector)) bodies.push(body)
  }
  if (bodies.length === 0) throw new Error(`missing rule ${selector}`)
  return bodies.join(' ')
}

/** Every `@container fc-sb (max-width: Npx)` block, in stylesheet order, with its offset. */
function containers(px: number): { at: number; body: string }[] {
  const head = `@container fc-sb (max-width: ${px}px) {`
  const blocks: { at: number; body: string }[] = []
  for (let at = CSS.indexOf(head); at >= 0; at = CSS.indexOf(head, at + 1)) blocks.push({ at, body: CSS.slice(at, CSS.indexOf('\n}', at)) })
  if (blocks.length === 0) throw new Error(`missing container ${px}px`)
  return blocks
}

/** The joined bodies of the `@container fc-sb (max-width: Npx)` blocks. */
function container(px: number): string {
  return containers(px).map(b => b.body).join('\n')
}

describe('spine geometry and Verify styles', () => {
  test('the rail and every dot share one geometry centred on the rail', () => {
    const vf = rule('.fc-vf')
    for (const decl of ['--vf-pad: 16px', '--vf-stage-bw: 1px', '--vf-rail-x: 5.5px', '--vf-rail-w: 1px', '--vf-dot: 7px', '--vf-head-h: 28px', 'padding-left: var(--vf-pad)']) expect(vf).toContain(decl)
    expect(rule('.fc-vf::before')).toContain('left: calc(var(--vf-rail-x) - var(--vf-rail-w) / 2)')
    expect(rule('.fc-vf::before')).toContain('width: var(--vf-rail-w)')
    const dot = rule('.fc-vf-stage::before')
    expect(dot).toContain('left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-dot) / 2)')
    expect(dot).toContain('width: var(--vf-dot)')
    expect(rule('.fc-vf-stage')).toContain('border: var(--vf-stage-bw) solid')
    // Both two-section cards centre their dot on the header row.
    expect(rule('.fc-vf-verify::before')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-checks::before')).toContain('top: calc(var(--vf-head-h) / 2)')
    // Numeric check: dot centre minus rail centre is zero for the declared variables.
    const [pad, bw, railX, railW, dotW] = [16, 1, 5.5, 1, 7]
    const railCenter = railX - railW / 2 + railW / 2
    const dotCenter = pad + bw + (railX - pad - bw - dotW / 2) + dotW / 2
    expect(Math.abs(dotCenter - railCenter)).toBeLessThanOrEqual(0.5)
  })

  test('a running stage swaps its dot for a Raster Scan node centred on the rail over an opaque knockout', () => {
    expect(rule('.fc-vf')).toContain('--vf-node: 13px')
    const node = rule('.fc-vf-node')
    for (const decl of ['position: absolute', 'left: calc(var(--vf-rail-x) - var(--vf-pad) - var(--vf-stage-bw) - var(--vf-node) / 2)', 'top: 13px', 'width: var(--vf-node)', 'height: var(--vf-node)', 'background: var(--ui-bg-elevated, var(--ui-bg-sidebar))', 'place-items: center', 'transform: translateY(-50%)', 'pointer-events: none', 'z-index: 2']) expect(node).toContain(decl)
    expect(rule('.fc-vf-verify > .fc-vf-node')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-checks > .fc-vf-node')).toContain('top: calc(var(--vf-head-h) / 2)')
    expect(rule('.fc-vf-stage[data-running="true"]::before')).toContain('display: none')
    // Numeric check: the node centre (border-box aware: the stage's padding edge sits past its border) is on the rail.
    const [pad, bw, railX, railW, nodeW] = [16, 1, 5.5, 1, 13]
    const railCenter = railX - railW / 2 + railW / 2
    const nodeCenter = pad + bw + (railX - pad - bw - nodeW / 2) + nodeW / 2
    expect(Math.abs(nodeCenter - railCenter)).toBeLessThanOrEqual(0.5)
    // The 9.2px grid sits inside the 13px knockout so the rail breaks cleanly above and below it.
    expect(rule('.fc-mtx')).toContain('width: 9.2px; height: 9.2px')
  })

  test('a running stage wears a calm static border tint, never a background fill, before hover and selection', () => {
    const tint = rule('.fc-vf-stage[data-running="true"]')
    expect(tint).toContain('border-color: color-mix(in srgb, var(--fc-tone, var(--fc-sb-run)) 36%, var(--ui-stroke-secondary))')
    expect(tint).not.toMatch(/background|animation/)
    const at = CSS.indexOf('.fc-vf-stage[data-running="true"] { border-color')
    expect(at).toBeGreaterThanOrEqual(0)
    expect(CSS.indexOf('.fc-vf-stage:hover {')).toBeGreaterThan(at)
    expect(CSS.indexOf('.fc-vf-stage:has(> .fc-vf-btn[aria-pressed="true"])')).toBeGreaterThan(at)
  })

  test('an Outdated CI cell and row read amber warning, never neutral gray', () => {
    for (const sel of ['.fc-vf-ck[data-state="outdated"] > .v', '.fc-vf-ck[data-state="outdated"] .fc-sb-i', '.fc-vf-ck-row[data-state="outdated"] .fc-sb-i', '.fc-vf-ck-row[data-state="outdated"] .fc-vf-ck-row-val']) {
      expect(rule(sel)).toContain('color: var(--fc-sb-warn-text)')
      expect(rule(sel)).not.toContain('--ui-text-tertiary')
    }
    expect(rule('.fc-vf-ck[data-state="outdated"]')).toContain('var(--fc-sb-warn)')
  })

  test('the AI Verification card mirrors the Mechanical Verification card with uniform 1px borders', () => {
    for (const decl of ['flex-direction: column', 'padding: 0', 'gap: 0']) expect(rule('.fc-vf-verify')).toContain(decl)
    expect(rule('.fc-vf-head')).toContain('min-height: var(--vf-head-h)')
    const grid = rule('.fc-vf-vf-grid')
    for (const decl of ['grid-template-columns: repeat(2, minmax(0, 1fr))', 'border-top: 1px solid var(--ui-stroke-tertiary)']) expect(grid).toContain(decl)
    expect(rule('.fc-vf-cell + .fc-vf-cell')).toContain('border-left: 1px solid var(--ui-stroke-tertiary)')
    expect(rule('.fc-vf-cell')).toContain('border: 0')
    expect(rule('.fc-vf-cell-m')).toContain('tabular-nums')
    expect(rule('.fc-vf-stage[data-tone="wait"]:not(.fc-vf-checks):not(.fc-vf-verify)')).toContain('border-style: dashed')
    expect(rule('.fc-vf[data-held="fail"] .fc-vf-verify::before')).toContain('var(--dt-destructive)')
    expect(rule('.fc-vf[data-held="pending"] .fc-vf-verify::before')).toContain('var(--fc-sb-warn)')
    expect(rule('.fc-sb-detail[data-stage="code"]::after')).toContain('left: calc(25% - 4px)')
    expect(rule('.fc-sb-detail[data-stage="behavior"]::after')).toContain('left: calc(75% - 4px)')
    expect(STYLES).not.toMatch(/fc-vf-(?:split|tile|dot)\b/)
  })

  test('narrow panes stack the AI Verification grid; both stage headers always wrap', () => {
    const narrow = container(265)
    expect(narrow).toContain('.fc-vf-vf-grid { grid-template-columns: minmax(0, 1fr); }')
    expect(narrow).toContain('.fc-vf-cell + .fc-vf-cell { border-left: 0; border-top: 1px solid var(--ui-stroke-tertiary); }')
    expect(narrow).toContain('.fc-sb-detail[data-stage="code"]::after, .fc-sb-detail[data-stage="behavior"]::after { left: 20px; }')
    // The longer Mechanical / AI Verification labels wrap their timer and pill at every width, not only <= 300px.
    for (const head of ['.fc-vf-checks > .fc-vf-btn', '.fc-vf-head']) for (const decl of ['flex-wrap: wrap', 'row-gap: 3px']) expect(rule(head)).toContain(decl)
    expect(container(300)).toContain('.fc-vf-checks .fc-vf-meta { font-size: 10px; }')
    expect(container(300)).not.toContain('flex-wrap')
  })

  test('the narrow left-aligned caret override follows the equally specific desktop caret rules', () => {
    const narrowCaret = '.fc-sb-detail[data-stage="code"]::after, .fc-sb-detail[data-stage="behavior"]::after { left: 20px; }'
    const overrides = containers(265).filter(b => b.body.includes(narrowCaret))
    expect(overrides).toHaveLength(1)
    const desktop = [
      '.fc-sb-detail[data-stage="code"]::after { left: calc(25% - 4px); }',
      '.fc-sb-detail[data-stage="behavior"]::after { left: calc(75% - 4px); }',
    ].map(decl => {
      const at = CSS.indexOf(decl)
      expect(at).toBeGreaterThanOrEqual(0)
      expect(CSS.indexOf(decl, at + 1)).toBe(-1)
      return at
    })
    // Same specificity, so source order decides: the container override must come last to win.
    for (const at of desktop) expect(overrides[0]?.at ?? -1).toBeGreaterThan(at)
  })

  test('lab rows stack vertically at every width; the narrow override follows the base rule', () => {
    const lanes = rule('.fc-vf-cell-m[data-lanes="true"]')
    for (const decl of ['flex-direction: column', 'flex-wrap: nowrap', 'align-items: stretch', 'width: 100%']) expect(lanes).toContain(decl)
    for (const decl of ['display: flex', 'min-width: 0', 'white-space: nowrap']) expect(rule('.fc-vf-mark')).toContain(decl)
    expect(rule('.fc-vf-mark-v')).toContain('text-overflow: ellipsis')
    expect(rule('.fc-vf-mark > .fc-vf-cell-dur')).toContain('margin-left: auto')
    const narrow = '.fc-vf-cell-m[data-lanes="true"] { flex: 1 0 100%; justify-content: flex-start; }'
    const block = containers(265).find(b => b.body.includes(narrow))
    expect(block?.at ?? -1).toBeGreaterThan(CSS.indexOf('.fc-vf-cell-m[data-lanes="true"] { padding-left: 0'))
  })

  test('Countersigned reads settled: a solid spine dot, a warm-neutral pill, cell, lane mark and detail accent', () => {
    expect(rule('.fc-vf-stage[data-tone="muted"]::before')).toContain('background: var(--fc-sb-settled)')
    expect(rule('.fc-vf-ck-pill[data-tone="muted"]')).toContain('color: var(--fc-sb-settled-text)')
    expect(rule('.fc-vf-ck-pill[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 12%, transparent)')
    expect(rule('.fc-vf-cell[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent)')
    for (const sel of ['.fc-vf-cell[data-tone="muted"] .fc-sb-i', '.fc-vf-cell[data-tone="muted"] .v', '.fc-vf-mark[data-tone="muted"] b']) expect(rule(sel)).toContain('color: var(--fc-sb-settled-text)')
    expect(rule('.fc-sb-detail[data-tone="muted"]::before')).toContain('background: var(--fc-sb-settled)')
  })

  test('host tokens only: no literal colors anywhere in the stylesheet', () => {
    expect(STYLES.match(/#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(/g)).toBeNull()
  })
})

// --- Owner Countersign in the rejected / inconclusive check drawer ---------------------------------------

const CS = 'acme-api-cs'
const HEAD = 'c'.repeat(40)
const csPr = { ...pr(30), head_sha: HEAD }
const csCard = (o: Record<string, unknown> & { at?: number }) => c({ workstream: CS, pr: csPr, ...o })
const CS_CARDS = [
  csCard({ id: 'i30', phase: 'implement', title: '[implement] u30', at: 300 }),
  csCard({ id: 'd30', phase: 'verify-diff', title: '[verify-diff] u30', parents: ['i30'], verdict: 'reject', summary: 'Unsafe parser on retries', at: 301 }),
  csCard({ id: 'b30', phase: 'verify-blackbox', title: '[verify-blackbox] u30', parents: ['i30'], verdict: 'pass', at: 302 }),
]
const CS_ROW = { id: 'd_cs3000000001', ts: TS, workstream: CS, decision: 'countersign_rejection', phase: 'merge', result: 'countersigned', actor: 'human', why: 'Parser is behind a feature flag.', is_superseded: false, evidence: { change_id: 30, repo: 'acme/api', head_sha: HEAD, verify_card_ids: ['d30'] } }
type Rec = Record<string, unknown>
const HEAD2 = 'd'.repeat(40)
// The next verification round: a new head and new card ids.
const NEXT_PR = { ...csPr, head_sha: HEAD2 }
const NEXT_ROUND = [
  csCard({ id: 'i30new', phase: 'implement', title: '[implement] u30', pr: NEXT_PR, at: 400 }),
  csCard({ id: 'd30new', phase: 'verify-diff', title: '[verify-diff] u30', parents: ['i30new'], pr: NEXT_PR, verdict: 'reject', summary: 'Unsafe parser on retries', at: 401 }),
  csCard({ id: 'b30new', phase: 'verify-blackbox', title: '[verify-blackbox] u30', parents: ['i30new'], pr: NEXT_PR, verdict: 'pass', at: 402 }),
]

function csAnswer(cards: unknown[], meta: Rec) {
  return { data: { cards, workstreams: { [CS]: { mode: 'feature', max_retries: 3, merged_prs: [], mechanical_verifications: [], ...meta } } }, isLoading: false, isError: false }
}

function mountCs(rest: RestHandler, meta: Rec = {}, cards: unknown[] = CS_CARDS) {
  env.queryData = { cards: csAnswer(cards, meta), trail: { data: { decisions: [] }, isLoading: false, isError: false } }
  const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo', rest })
  return { m, tree: selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#30', 'code') }
}

const drawer = (tree: unknown) => get(unitByKey(tree, 'pr:acme/api#30'), byCls('fc-sb-detail'), 'check drawer')
const csBlock = (tree: unknown) => find(drawer(tree), hasCls('fc-sb-cs'))?.node ?? null
const act = (tree: unknown, a: string) => get(drawer(tree), byAttr('data-action', a), a)
const field = (tree: unknown, f: string) => get(drawer(tree), byAttr('data-field', f), f)
const typeIn = (n: HostNode, target: Rec) => (n.props['onChange'] as (e: { target: Rec }) => void)({ target })
const csPosts = (m: Mounted) => m.posts().filter(r => r.path === '/countersign').map(r => r.opts?.body as Rec)
const press = async (tree: unknown, a: string) => { await Promise.all(fire({ node: act(tree, a), anc: [] }).results) }

// Opens the form, types a rationale and accepts the risk.
function ready(rest: RestHandler, why = 'Parser is behind a feature flag.') {
  const { m, tree } = mountCs(rest)
  fire({ node: act(tree, 'countersign-open'), anc: [] })
  typeIn(field(m.render(), 'countersign-why'), { value: why })
  typeIn(field(m.render(), 'countersign-ack'), { checked: true })
  return { m, tree: m.render() }
}

const rejectWith = (status: number, body: unknown) => () => Promise.reject(new Error(`${status}: ${JSON.stringify(body)}`))

describe('owner Countersign action', () => {
  test('one Unit-level trigger in the rejected drawer opens the pinned inline confirmation', () => {
    const { m, tree } = mountCs(() => ({}))
    expect(normText(csBlock(tree))).toBe('Owner risk acceptance Countersign')
    expect(findAll(drawer(tree), byAttr('data-action', 'countersign-open')).length).toBe(1)
    fire({ node: act(tree, 'countersign-open'), anc: [] })
    const t1 = m.render()
    const form = get(drawer(t1), hasCls('fc-sb-confirm'))
    expect([form.props['role'], form.props['aria-label']]).toEqual(['group', 'Confirm countersign'])
    expect(normText(form)).toBe('Change #30 Head ccccccc Covers Code Check Rationale (required) I accept the remaining risk for head ccccccc . CI, reviews and Mechanical Verification still apply. Records an immutable owner decision: countersign_rejection Confirm countersign Cancel')
    expect(get(form, n => n.props['title'] === HEAD).props['className']).toBe('fc-sb-cs-fact')
    expect([field(t1, 'countersign-why').props['rows'], field(t1, 'countersign-why').props['maxLength']]).toEqual([3, 4000])
    expect(act(t1, 'countersign-confirm').props['disabled']).toBe(true)
    typeIn(field(t1, 'countersign-why'), { value: '   ' })
    typeIn(field(m.render(), 'countersign-ack'), { checked: true })
    expect(act(m.render(), 'countersign-confirm').props['disabled']).toBe(true)
    typeIn(field(m.render(), 'countersign-why'), { value: 'ok' })
    typeIn(field(m.render(), 'countersign-ack'), { checked: false })
    expect(act(m.render(), 'countersign-confirm').props['disabled']).toBe(true)
  })

  test('confirm posts the exact pinned body once and refetches cards, workstreams and trail', async () => {
    const gate = deferred<unknown>()
    const { m, tree } = ready(() => gate.promise)
    const first = fire({ node: act(tree, 'countersign-confirm'), anc: [] })
    const second = fire({ node: act(tree, 'countersign-confirm'), anc: [] })
    const busy = m.render()
    const btn = act(busy, 'countersign-confirm')
    expect([normText(btn), btn.props['disabled'], btn.props['aria-busy'], !!find(btn, hasCls('fc-spin'))]).toEqual(['Countersigning…', true, 'true', true])
    expect([field(busy, 'countersign-why').props['disabled'], act(busy, 'countersign-cancel').props['disabled'], get(drawer(busy), hasCls('fc-sb-confirm')).props['aria-busy']]).toEqual([true, true, 'true'])
    gate.resolve({ ok: true, countersign: { id: 'd_cs3000000001' }, reconciled: null })
    await Promise.all([...first.results, ...second.results])
    const bodies = csPosts(m)
    expect(bodies).toEqual([{ repo: 'acme/api', change_id: 30, expected_head_sha: HEAD, verify_card_ids: ['d30'], workstream: CS, why: 'Parser is behind a feature flag.', confirmed: true, idempotency_key: bodies[0]?.['idempotency_key'] }])
    expect(String(bodies[0]?.['idempotency_key'])).toMatch(/^dk_[0-9a-f-]{36}$/)
    expect(normText(csBlock(m.render()))).toBe('Rejection countersigned d_cs3000000001 logged to the Decision Trail.')
    expect(m.client.invalidated).toEqual(expect.arrayContaining(['factonio/cards', 'factonio/workstreams', 'factonio/trail']))
  })

  test('an out-of-band merge settles as reconciled', async () => {
    const { m, tree } = ready(() => ({ ok: true, countersign: { id: 'd_1' }, reconciled: { merged: true, land_change_id: 'd_2' } }))
    await press(tree, 'countersign-confirm')
    expect(normText(csBlock(m.render()))).toBe('Countersigned and reconciled as merged d_1 logged to the Decision Trail.')
  })

  test('a 409 keeps the rationale, names the expected set and retries with the same key until an edit or cancel', async () => {
    let answer: RestHandler = rejectWith(409, { detail: { ok: false, error: 'The failing set changed.', expected: { verify_card_ids: ['d30', 'b30'], panel_id: null } } })
    const { m, tree } = ready((path, o) => answer(path, o))
    await press(tree, 'countersign-confirm')
    let t = m.render()
    const banner = get(drawer(t), hasCls('fc-banner'))
    expect([banner.props['data-tone'], normText(banner)]).toEqual(['bad', 'Not recorded (409). The failing set changed. Your rationale is kept. Expected cards: d30, b30'])
    expect([field(t, 'countersign-why').props['value'], normText(act(t, 'countersign-confirm'))]).toEqual(['Parser is behind a feature flag.', 'Retry countersign'])
    answer = rejectWith(502, { detail: 'Forge read failed.' })
    await press(t, 'countersign-confirm')
    t = m.render()
    expect(normText(get(drawer(t), hasCls('fc-banner')))).toBe('Not recorded (502). Forge read failed. Your rationale is kept.')
    typeIn(field(t, 'countersign-why'), { value: 'Edited rationale.' })
    await press(m.render(), 'countersign-confirm')
    fire({ node: act(m.render(), 'countersign-cancel'), anc: [] })
    fire({ node: act(m.render(), 'countersign-open'), anc: [] })
    t = m.render()
    expect([field(t, 'countersign-why').props['value'], field(t, 'countersign-ack').props['checked']]).toEqual(['Edited rationale.', false])
    typeIn(field(t, 'countersign-ack'), { checked: true })
    await press(m.render(), 'countersign-confirm')
    const keys = csPosts(m).map(b => b['idempotency_key'])
    expect(keys.length).toBe(4)
    expect([keys[0] === keys[1], keys[1] === keys[2], keys[2] === keys[3]]).toEqual([true, false, false])
  })

  test('an older gateway (404 / 405) reads as an update notice and never retries by itself', async () => {
    for (const [status, detail] of [[404, 'Not Found'], [405, 'Method Not Allowed']] as const) {
      const { m, tree } = ready(rejectWith(status, { detail }))
      await press(tree, 'countersign-confirm')
      const t = m.render()
      const banner = get(drawer(t), hasCls('fc-banner'))
      expect([banner.props['data-tone'], normText(banner)]).toEqual(['warn', 'Update Factonio to countersign here. This gateway predates POST /countersign. Your rationale is kept; no automatic retry will run.'])
      expect([csPosts(m).length, normText(act(t, 'countersign-confirm')), field(t, 'countersign-why').props['value']]).toEqual([1, 'Confirm countersign', 'Parser is behind a feature flag.'])
    }
  })

  test('a network error is a real error; the draft survives a background refetch', async () => {
    const { m, tree } = ready(() => Promise.reject(new TypeError('fetch failed')))
    await press(tree, 'countersign-confirm')
    env.queryData = { ...env.queryData, cards: csAnswer(structuredClone(CS_CARDS), {}) }
    const t = m.render()
    expect(normText(get(drawer(t), hasCls('fc-banner')))).toBe('Not recorded. Factonio could not be reached. Your rationale is kept.')
    expect(field(t, 'countersign-why').props['value']).toBe('Parser is behind a feature flag.')
  })

  test('a refresh to a new head and failing set unchecks the acknowledgment, keeps the draft and rotates the key', async () => {
    let answer: RestHandler = rejectWith(502, { detail: 'Forge read failed.' })
    const { m, tree } = ready((path, o) => answer(path, o))
    await press(tree, 'countersign-confirm')
    expect(find(drawer(m.render()), hasCls('fc-banner'))).not.toBeNull()
    env.queryData = { ...env.queryData, cards: csAnswer(NEXT_ROUND, {}) }
    let t = m.render()
    expect([field(t, 'countersign-ack').props['checked'], act(t, 'countersign-confirm').props['disabled'], field(t, 'countersign-why').props['value']]).toEqual([false, true, 'Parser is behind a feature flag.'])
    expect([find(drawer(t), hasCls('fc-banner')), normText(get(drawer(t), hasCls('fc-sb-cs-facts')))]).toEqual([null, 'Change #30 Head ddddddd Covers Code Check'])
    typeIn(field(t, 'countersign-ack'), { checked: true })
    answer = () => ({ ok: true, countersign: { id: 'd_2' } })
    await press(m.render(), 'countersign-confirm')
    const [first, second] = csPosts(m)
    expect([second?.['expected_head_sha'], second?.['verify_card_ids'], second?.['why']]).toEqual([HEAD2, ['d30new'], 'Parser is behind a feature flag.'])
    expect(second?.['idempotency_key']).not.toBe(first?.['idempotency_key'])
  })

  test('an in-flight countersign stays pinned to the target it sent', async () => {
    const gate = deferred<unknown>()
    const { m, tree } = ready(() => gate.promise)
    const sent = fire({ node: act(tree, 'countersign-confirm'), anc: [] })
    env.queryData = { ...env.queryData, cards: csAnswer(NEXT_ROUND, {}) }
    const busy = m.render()
    expect([normText(get(drawer(busy), hasCls('fc-sb-cs-facts'))), field(busy, 'countersign-ack').props['checked']]).toEqual(['Change #30 Head ccccccc Covers Code Check', true])
    gate.resolve({ ok: true, countersign: { id: 'd_1' } })
    await Promise.all(sent.results)
    expect(csPosts(m).map(b => [b['expected_head_sha'], b['verify_card_ids']])).toEqual([[HEAD, ['d30']]])
  })

  test('a late old-target success after a newer rejected round shows the new target, not the old success', async () => {
    const gate = deferred<unknown>()
    let answer: RestHandler = () => gate.promise
    const { m, tree } = ready((path, o) => answer(path, o))
    const sent = fire({ node: act(tree, 'countersign-confirm'), anc: [] })
    env.queryData = { ...env.queryData, cards: csAnswer(NEXT_ROUND, {}) }
    gate.resolve({ ok: true, countersign: { id: 'd_old' } })
    await Promise.all(sent.results)
    let t = m.render()
    expect(normText(csBlock(t))).not.toContain('countersigned')
    expect([normText(get(drawer(t), hasCls('fc-sb-cs-facts'))), field(t, 'countersign-ack').props['checked'], act(t, 'countersign-confirm').props['disabled']]).toEqual(['Change #30 Head ddddddd Covers Code Check', false, true])
    typeIn(field(t, 'countersign-ack'), { checked: true })
    answer = () => ({ ok: true, countersign: { id: 'd_new' } })
    await press(m.render(), 'countersign-confirm')
    t = m.render()
    expect(normText(csBlock(t))).toBe('Rejection countersigned d_new logged to the Decision Trail.')
    expect(csPosts(m).map(b => b['expected_head_sha'])).toEqual([HEAD, HEAD2])
  })

  test('a completed success keeps its banner as its target settles; a later rejected round brings back a fresh action', async () => {
    const { m, tree } = ready(() => ({ ok: true, countersign: { id: 'd_cs3000000001' } }))
    await press(tree, 'countersign-confirm')
    env.queryData = { ...env.queryData, cards: csAnswer(CS_CARDS, { governing_trail: [CS_ROW] }) }
    expect(normText(csBlock(m.render()))).toBe('Rejection countersigned d_cs3000000001 logged to the Decision Trail.')
    env.queryData = { ...env.queryData, cards: csAnswer(NEXT_ROUND, { governing_trail: [CS_ROW] }) }
    const t = m.render()
    expect(normText(csBlock(t))).not.toContain('countersigned')
    expect([normText(get(drawer(t), hasCls('fc-sb-cs-facts'))), field(t, 'countersign-ack').props['checked']]).toEqual(['Change #30 Head ddddddd Covers Code Check', false])
  })

  test('a failed 503 stays replayable with its pinned target and key after a refresh shows the Unit countersigned', async () => {
    const countersigned = () => { env.queryData = { ...env.queryData, cards: csAnswer(CS_CARDS, { governing_trail: [CS_ROW] }) } }
    for (const end of ['cancel', 'replay'] as const) {
      let answer: RestHandler = rejectWith(503, { detail: 'Countersign recorded; reconciliation write failed.' })
      const { m, tree } = ready((path, o) => answer(path, o))
      await press(tree, 'countersign-confirm')
      countersigned()
      let t = m.render()
      expect(normText(get(drawer(t), hasCls('fc-banner')))).toBe('Not recorded (503). Countersign recorded; reconciliation write failed. Your rationale is kept.')
      expect([normText(get(drawer(t), hasCls('fc-sb-cs-facts'))), field(t, 'countersign-why').props['value'], field(t, 'countersign-ack').props['checked'], normText(act(t, 'countersign-confirm'))]).toEqual(['Change #30 Head ccccccc Covers Code Check', 'Parser is behind a feature flag.', true, 'Retry countersign'])
      if (end === 'cancel') {
        fire({ node: act(t, 'countersign-cancel'), anc: [] })
        t = m.render()
        expect([csBlock(t), find(drawer(t), byAttr('data-action', 'countersign-open'))]).toEqual([null, null])
        expect(csPosts(m).length).toBe(1)
        continue
      }
      answer = () => ({ ok: true, countersign: { id: 'd_cs3000000001' }, reconciled: null })
      await press(t, 'countersign-confirm')
      expect(normText(csBlock(m.render()))).toBe('Rejection countersigned d_cs3000000001 logged to the Decision Trail.')
      const [first, replay] = csPosts(m)
      expect([replay?.['idempotency_key'], replay?.['expected_head_sha'], replay?.['verify_card_ids']]).toEqual([first?.['idempotency_key'], HEAD, ['d30']])
    }
  })

  test('success invalidates the scoped summary-mode cards and trail at once', async () => {
    const summary = { workstreams: [{ workstream: CS, repo: 'acme/api', mode: 'feature', state: 'attention', card_count: 3, running_count: 0, units: [] }], counts: { unresolved_attention: 1, total_cards: 3 } }
    env.queryData = { workstreams: { data: summary, isLoading: false, isError: false }, 'workstream-cards': csAnswer(CS_CARDS, {}), 'workstream-trail': { data: { decisions: [] }, isLoading: false, isError: false } }
    const m = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo', rest: () => ({ ok: true, countersign: { id: 'd_1' } }) })
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#30', 'code')
    fire({ node: act(tree, 'countersign-open'), anc: [] })
    typeIn(field(m.render(), 'countersign-why'), { value: 'ok' })
    typeIn(field(m.render(), 'countersign-ack'), { checked: true })
    const scoped = env.queries.filter(q => q.enabled && ['workstream-cards', 'workstream-trail'].includes(String(q.key[1]))).map(q => q.key.join('/'))
    expect(new Set(scoped.map(k => k.split('/')[1]))).toEqual(new Set(['workstream-cards', 'workstream-trail']))
    await press(m.render(), 'countersign-confirm')
    expect(scoped.filter(k => !m.client.invalidated.some(prefix => k.startsWith(`${prefix}/`)))).toEqual([])
  })

  test('no trigger without a full head SHA or while Mechanical Verification blocks', () => {
    const headless = CS_CARDS.map(x => ({ ...x, pr: pr(30) }))
    const blocked = { mechanical_verifications: [gate({ pr_number: 30, status: 'fail', mechanical_checks: 'fail' })] }
    for (const [meta, cards] of [[{}, headless], [blocked, CS_CARDS]] as const) {
      const { tree } = mountCs(() => ({}), meta, [...cards])
      expect(find(tree, byAttr('data-action', 'countersign-open'))).toBeNull()
      expect(find(tree, hasCls('fc-sb-cs'))).toBeNull()
    }
  })
})

describe('Countersigned check drawer', () => {
  test('keeps the original finding calm and shows the read-only countersign record', () => {
    const { tree } = mountCs(() => ({}), { governing_trail: [CS_ROW] })
    const d = drawer(tree)
    expect(d.props['data-tone']).toBe('muted')
    const card = get(d, n => n.type === 'article' && n.props['data-id'] === 'd30')
    const callout = get(card, hasCls('fc-sb-callout'))
    expect([callout.props['data-tone'], callout.props['data-kind'], normText(callout)]).toEqual(['muted', 'finding', 'Original finding Unsafe parser on retries'])
    expect([card.props['data-attn'], get(card, byAttr('data-verdict', 'reject')).props['data-tone']]).toEqual(['false', undefined])
    const rec = get(d, byAttr('data-role', 'countersign-record'))
    expect(normText(rec)).toBe('Countersigned Owner (Desktop) Parser is behind a feature flag. Decision d_cs3000000001 Head ccccccc')
    expect(get(rec, n => n.props['title'] === HEAD).type).toBe('span')
    expect(findAll(rec, n => n.type === 'button')).toEqual([])
    expect(find(d, byAttr('data-action', 'countersign-open'))).toBeNull()
  })

  test('a CLI countersign that landed reads Owner (CLI) and Merged', () => {
    const { m } = mountCs(() => ({}), { governing_trail: [{ ...CS_ROW, actor: 'cli' }], merged_prs: [{ repo: 'acme/api', number: 30 }] })
    const t = selectStage(m, m.render(), 'pr:acme/api#30', 'code')
    expect(normText(get(drawer(t), byAttr('data-role', 'countersign-record')))).toBe('Countersigned Owner (CLI) Parser is behind a feature flag. Decision d_cs3000000001 Head ccccccc Merged')
  })

  test('countersign rows wrap at every width with host tokens only', () => {
    for (const sel of ['.fc-sb-cs-head', '.fc-sb-cs-facts', '.fc-sb-cs-meta', '.fc-sb-confirm-a', '.fc-sb-detail-f']) {
      for (const decl of ['flex-wrap: wrap', 'min-width: 0', 'overflow-wrap: anywhere']) expect(rule(sel)).toContain(decl)
    }
    expect(rule('.fc-sb-callout[data-tone="muted"]')).toContain('background: color-mix(in srgb, var(--fc-sb-settled) 9%, transparent)')
    expect(rule('.fc-sb-detail .fc-sb-callout[data-tone="muted"]')).toContain('border-left-color: var(--fc-sb-settled)')
    expect(rule('.fc-sb-cs-title')).toContain('color: var(--fc-sb-settled-text)')
  })
})
