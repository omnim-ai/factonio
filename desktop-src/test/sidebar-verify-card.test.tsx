// Rendered unified AI Verification card: Code | Behavior live inside one `.fc-vf-stage.fc-vf-verify` that
// mirrors the Mechanical Verification card (header + combined pill over a 2-column grid of clickable cells),
// and the spine rail / dots share one CSS geometry so every dot centre sits on the rail.
import { describe, expect, test } from 'bun:test'
import { STYLES } from '../styles/styles'
import type { HostNode, Mounted } from './harness'
import { byCls, env, expandDisclosures, find, findAll, fire, get, hasCls, makeStorage, mountPane, normText, unitByKey } from './harness'

const T = 'acme-api-verify'
const at = (s: number) => 1_800_000_000 + s
const TS = '2027-03-01T00:00:00Z'
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Record<string, unknown> & { at?: number }) => ({ ...base, tenant: T, status: 'done', created_at: at(o.at ?? 0), ...o })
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

function mount(): Mounted {
  env.queryData = {
    cards: { data: { cards: CARDS, workstreams: { [T]: { kind: 'feature', max_fix_rounds: 3, merged_prs: [], mechanical_verifications: GATES } } }, isLoading: false, isError: false },
    trail: { data: { decisions: [] }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const open = () => {
  const m = mount()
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
    title: normText(get(head, byCls('fc-vf-l'))),
    pill: [normText(pill), pill.props['data-tone']],
    cells: findAll(card, byCls('fc-vf-cell')).map(h => {
      const b = h.node
      return {
        type: b.type, stage: b.props['data-stage'], action: b.props['data-action'], state: b.props['data-state'], tone: b.props['data-tone'],
        pressed: b.props['aria-pressed'], label: b.props['aria-label'], icon: get(b, byCls('fc-sb-i')).props['data-icon'],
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

  test('running: the card runs with one sweep and a blue Running pill; only the running cell runs', () => {
    const v = verifyOf(unit(open().tree, 2))
    expect([v.tone, v.pill, v.running]).toEqual(['run', ['Running', 'run'], 'true'])
    expect(findAll(v.card, byCls('fc-vf-sweep-wrap')).length).toBe(1)
    expect(v.cells.map(x => [x.stage, x.tone, x.icon])).toEqual([['code', 'run', 'ring'], ['behavior', 'wait', 'ring']])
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
    expect([fast.pill, fast.cells.map(x => [x.state, x.icon, x.meta])]).toEqual([['Running', 'run'], [['running', 'ring', 'Running'], ['fast', 'bolt', 'Covered by Harness']]])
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

  test('host tokens only: no literal colors anywhere in the stylesheet', () => {
    expect(STYLES.match(/#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(/g)).toBeNull()
  })
})
